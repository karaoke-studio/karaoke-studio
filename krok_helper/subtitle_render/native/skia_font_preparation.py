"""GUI-only discovery inputs for Skia's explicit physical fallback resources.

This deliberately collects a superset of font/text pairs. It does not choose
ruby targets, allocate time, or compute layout. The canonical compiler retains
those responsibilities and only reads the prepared resource table on workers.
"""
from collections import defaultdict

from krok_helper.subtitle_render.domain.models import style_for_track
from krok_helper.subtitle_render.engine.layout.line.style import style_for_line
from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role_in_layout
from krok_helper.subtitle_render.engine.text.font_slots import font_style_for_cell
from krok_helper.subtitle_render.engine.ruby.style_semantics import font_style_for_ruby_cell
from krok_helper.subtitle_render.engine.ruby.lower_semantics import lower_style
from krok_helper.subtitle_render.engine.ruby.skia_timing import ruby_unit_clock
from krok_helper.subtitle_render.engine.ruby.skia_reference import MAIN_REFERENCE, UPPER_REFERENCE, LOWER_REFERENCE


def _font_track_key(track):
    """Inputs used by fallback_requests, title expansion and face prewarming.

    Retain ruby data in full because its visual units depend on authored
    grouping and intervals. Body glyphs only need their text, role and whether
    they are vector symbols. Never use this key for actual layout.
    """
    from ..engine.value_signature import value_signature
    lines = tuple(
        (line.track_line_index, line.layout_index, line.singer_id, value_signature(line.lower_rubies),
         tuple((char.text, char.role_label, char.vector_glyph is not None) for char in line.chars))
        for line in track.lines
    )
    return lines, value_signature(track.rubies), value_signature(track.meta), value_signature(track.display_timing)


class SkiaFontPreparationCache:
    """One GUI owner's completed discovery, never a substitute for byte checks."""
    def __init__(self):
        self._key = None

    def clear(self):
        self._key = None

    @staticmethod
    def key(track, style, extra_tracks=()):
        from ..domain.models import Style
        from ..domain.timing import TimingTrack
        from krok_helper.subtitle_render.engine.layout.layout_context import layout_pass
        from krok_helper.subtitle_render.engine.layout.plan.skia_cache import _style_geometry_signature
        from krok_helper.subtitle_render.engine.text.font_capabilities import capabilities_generation
        if not isinstance(track, TimingTrack) or not isinstance(style, Style):
            return None
        with layout_pass():
            return (capabilities_generation(), _style_geometry_signature(style, font_discovery=True),
                    tuple(_font_track_key(source) for source in (track, *(extra_tracks or ()))))

    def matches(self, key):
        return key is not None and key == self._key

    def completed(self, key):
        self._key = key

    def prepare(self, track, style, extra_tracks=(), *, prepare_function, **options):
        key = self.key(track, style, extra_tracks)
        if self.matches(key):
            return
        yield from prepare_function(track, style, extra_tracks, **options)
        # A library/model change between timer callbacks invalidates earlier
        # steps. Do not mark a partially refreshed discovery as complete.
        after = self.key(track, style, extra_tracks)
        if after == key:
            self.completed(after)
        else:
            self.clear()


def fallback_requests(track, style):
    buckets = defaultdict(set)
    role_styles = {}

    def role_style(appearance, role):
        # Retain the parent as well as its derived styles: a temporary line
        # style's id must not alias a later line after garbage collection.
        _, roles = role_styles.setdefault(id(appearance), (appearance, {}))
        if role not in roles:
            roles[role] = style_for_role_in_layout(appearance, role)
        return roles[role]

    def add(appearance, text):
        if text:
            buckets[appearance.font_family, appearance.font_weight, appearance.italic].add(text)

    # Lower romanization is emitted as individual visual units. Keep resource
    # discovery independent of target/clock selection, including long vowels.
    latin_units = LOWER_REFERENCE + LOWER_REFERENCE.upper() + "0123456789'-āīūēōâîûêô"
    track_style = style_for_track(style, track)
    owned, unowned = defaultdict(list), []
    for ruby in track.rubies:
        units = ruby_unit_clock(ruby, 0).glyph_units
        (unowned if ruby.target_line_index is None else owned[ruby.target_line_index]).extend(units)
    for index, line in enumerate(track.lines):
        appearance = style_for_line(track_style, line)
        # measure_track 总是先解析每行基线样式 appearance（即便所有字符都有角色），
        # 必须在 GUI 线程一并预热其主字体/回退决策。
        add(appearance, MAIN_REFERENCE)
        roles = {char.role_label for char in line.chars} | {None}
        for char in line.chars:
            effective_role = role_style(appearance, char.role_label)
            if char.vector_glyph is not None:
                add(effective_role, MAIN_REFERENCE)
            selected, _ = font_style_for_cell(effective_role, char.text)
            add(selected, char.text)
        readings = [*unowned, *owned[line.track_line_index if line.track_line_index is not None else index]]
        if appearance.lower_ruby_enabled:
            lower_readings = (
                [*readings, *latin_units] if line.lower_rubies is None else
                [unit for ruby in line.lower_rubies for unit in ruby_unit_clock(ruby, 0).glyph_units]
            )
        for role in roles:
            effective = role_style(appearance, role)
            for unit in readings:
                selected, _ = font_style_for_ruby_cell(effective, unit)
                add(selected, unit)
            if appearance.lower_ruby_enabled:
                lower = lower_style(effective)
                for unit in lower_readings:
                    selected, _ = font_style_for_ruby_cell(lower, unit)
                    add(selected, unit)
                add(effective, MAIN_REFERENCE)
                add(font_style_for_ruby_cell(effective, '')[0], UPPER_REFERENCE)
                add(font_style_for_ruby_cell(lower, 'a')[0], LOWER_REFERENCE)
    return buckets


def scene_fallback_requests(track, style, extra_tracks=()):
    from krok_helper.subtitle_render.engine.layout.layout_context import layout_pass
    # Complete this pure collection before yielding back to the GUI. Never
    # retain a layout-pass memo across timer callbacks or user edits.
    with layout_pass():
        return _scene_fallback_requests(track, style, extra_tracks)


def _scene_fallback_requests(track, style, extra_tracks):
    from krok_helper.subtitle_render.engine.render.render_ir import titles_to_ir
    from krok_helper.subtitle_render.engine.render.skia_title_ir import title_style, title_rows
    requests = fallback_requests(track, style)
    for source in extra_tracks or ():
        for slot, texts in fallback_requests(source, style).items():
            requests[slot].update(texts)
    for title in titles_to_ir(track, style):
        appearance = title_style(title)
        requests[appearance.font_family, appearance.font_weight, appearance.italic].add(MAIN_REFERENCE)
        for row in title_rows(title):
            for unit, role in row:
                slot, _ = font_style_for_cell(style_for_role_in_layout(appearance, role), unit)
                requests[slot.font_family, slot.font_weight, slot.italic].add(unit)
    return requests


def iter_prepare_skia_fallbacks(track, style, extra_tracks=()):
    yield from iter_prepare_font_requests(scene_fallback_requests(track, style, extra_tracks))


def iter_prepare_font_requests(requests):
    """Prepare ``{(family, weight, italic): texts}`` on the GUI thread, one face per step."""
    from krok_helper.subtitle_render.engine.text.font_fallback import prewarm_fallback, grapheme_clusters
    from ..engine.text.font_slots import body_symbol_family
    from .skia_font_aliases import gui_font_instance, prepare_safe_system_fallback
    prepare_safe_system_fallback(400, False)
    symbol_requests = set()
    for (family, weight, italic), texts in requests.items():
        instance = gui_font_instance(family, weight, italic)  # Includes verified localized aliases.
        prepare_safe_system_fallback(weight, italic)
        for text in texts:
            if symbol := body_symbol_family(text):
                symbol_requests.add((symbol, weight, italic))
        texts = texts | {unit for text in texts for unit in grapheme_clusters(text)}
        prewarm_fallback(instance.family, weight, italic, sorted(texts))
        yield
    for symbol, weight, italic in sorted(symbol_requests):
        gui_font_instance(symbol, weight, italic)
        yield
