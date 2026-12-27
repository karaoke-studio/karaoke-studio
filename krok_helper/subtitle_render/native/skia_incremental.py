"""Direct draw-state updates against an acknowledged immutable native geometry.

No full IR is built or diffed on the update path. Unsupported edits retain the
canonical compiler. A candidate becomes reusable only after native acceptance.
"""
from copy import deepcopy
from dataclasses import dataclass, fields, is_dataclass
import json
from threading import RLock
from uuid import uuid4

from ..domain.models import Style, SubtitleStyleScheme, style_for_track
from ..domain.timing import GuideSymbol, TimingTrack
from ..domain.paint import PaintFill
from ..domain.color import linear_rgba
from ..domain.gradient_path import rgba
from ..engine.layout.layout_context import layout_pass
from ..engine.layout.display.section_edges import section_edge_context
from ..engine.layout.line.style import style_for_line
from ..engine.style.style_semantics import (
    effective_karaoke_colors, effective_ruby_karaoke_colors, style_for_role_in_layout,
)
from ..engine.ruby.lower_semantics import lower_style
from ..engine.text.font_capabilities import capabilities_generation
from ..engine.value_signature import value_signature
from .skia_fonts import SkiaFontResolver

_COLORS = frozenset({'base_color', 'fill_color', 'stroke_color', 'shadow_color', 'ruby_color'})
_ENTRY = {'none', 'fade', 'slide_in', 'rise'}
_EXIT = {'none', 'fade', 'slide_out', 'rise'}


def encode_preview_scene(ir):
    data = json.dumps(ir, ensure_ascii=False, allow_nan=False).encode('utf-8')
    return data, ir.get('skia_resource_id'), bool(ir.get('skia_update'))


def _key(tracks, style, options):
    return (capabilities_generation(), _signature((tracks, style), colors=True, animations=True),
            value_signature({k: v for k, v in options.items()
                if k not in {'metrics_session', 'layout_cache', 'extra_tracks', 'missing_fallbacks', 'on_layout',
                             'audio_visualizer'}}))


def _signature(value, *, colors=False, animations=False):
    if isinstance(value, GuideSymbol):
        return value  # Immutable SVG command tuples can be very large.
    if isinstance(value, PaintFill) and value.mode == 'solid' and colors:
        return ('solid',)  # All other solid-fill slots are editor state.
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return tuple((key, _signature(item, colors=colors, animations=animations))
                     for key, item in sorted(value.items(), key=lambda pair: str(pair[0])))
    if isinstance(value, (list, tuple)):
        return tuple(_signature(item, colors=colors, animations=animations) for item in value)
    if is_dataclass(value):
        result = []
        for item in fields(value):
            if not item.metadata.get('render', True):
                continue
            entry = getattr(value, item.name)
            if colors and isinstance(value, (Style, SubtitleStyleScheme)) and item.name in _COLORS:
                continue
            if animations and item.name in {'entry_anim', 'exit_anim'}:
                entry = 'none' if entry == 'none' else 'active'
            result.append((item.name, _signature(entry, colors=colors, animations=animations)))
        return type(value).__name__, tuple(result)
    return value_signature(value)


def _palettes(tracks, style, duration):
    from ..engine.render.render_ir import titles_to_ir
    from ..engine.render.skia_title_ir import title_style
    looks = []
    for track in tracks:
        effective = style_for_track(style, track)
        section_edge_context(track, effective)
        for line in track.lines:
            appearance = style_for_line(effective, line)
            readings = bool(track.rubies) or appearance.lower_ruby_enabled
            looks.append((appearance, readings))
            for role in sorted({char.role_label for char in line.chars if char.role_label}):
                looks.append((style_for_role_in_layout(appearance, role), readings))
    for title in titles_to_ir(tracks[0], style, duration_ms=duration):
        look = title_style(title)
        looks.append((look, False))
        looks.extend((style_for_role_in_layout(look, role), False) for role in sorted(look.custom_style_schemes))
    result = []
    for look, readings in looks:
        sources = [look, lower_style(look)] if look.lower_ruby_enabled else [look]
        for source in sources:
            palettes = [effective_karaoke_colors(source)]
            if readings:
                palettes.append(effective_ruby_karaoke_colors(source))
            for palette in palettes:
                for state in (palette.before, palette.after):
                    for name in ('text', 'stroke', 'stroke2', 'shadow', 'glow'):
                        paint = getattr(state, name) or state.shadow
                        if paint.mode != 'solid' or linear_rgba(paint.color) is not None:
                            return None
                        r, g, b, a = rgba(paint.color)
                        result.append((a << 24) | (r << 16) | (g << 8) | b)
    return tuple(result)


_SONG_INFO_PLACE = ('offset_y', 'scale')


def _visualizer_update(base, wanted):
    """``(True, description)`` when ``wanted`` needs no new fonts or word shapes."""
    # A placed song name is compiled with the other titles. Its timing and
    # character roles must change in that layer even when the clock is unchanged.
    def title_inputs(scene):
        info = (scene or {}).get('song_info') or {}
        if info.get('role_title'):
            return info, scene['start_ms'], scene['end_ms']

    if title_inputs(base.visualizer) != title_inputs(wanted):
        return False, None
    if wanted is None:
        return True, None
    info = wanted.get('song_info')
    if not info:
        return True, wanted
    known = (base.visualizer or {}).get('song_info')
    if not known or any(known.get(key) != info.get(key) for key in {*known, *info} - {*_SONG_INFO_PLACE}):
        return False, None
    return True, {**wanted, 'song_info': {**base.compiled_song_info, **{key: info[key] for key in _SONG_INFO_PLACE if key in info}}}


@dataclass(frozen=True)
class _Base:
    resource_id: str
    key: object
    color_key: object
    palettes: tuple | None
    resources: tuple
    bindings: tuple
    color_supported: bool
    animation_sensitive: bool
    visualizer: dict | None = None  # As the caller described it, before its words were compiled.
    compiled_song_info: dict | None = None


class SkiaSceneCompiler:
    def __init__(self):
        self._lock = RLock()
        self._base = None
        self._candidate = None

    def clear(self):
        with self._lock:
            self._base = self._candidate = None

    def accept(self, resource_id):
        with self._lock:
            if self._candidate is not None and self._candidate.resource_id == resource_id:
                self._base, self._candidate = self._candidate, None

    def synchronize(self, resource_id):
        """Only patch a base the host still has, including after a local retry."""
        with self._lock:
            self.accept(resource_id)
            if self._base is None or self._base.resource_id != resource_id:
                self.clear()

    def prepare(self, track, style, *, full_compile, force_full=False, **options):
        from ..engine.ruby.lower import snapshot_lower_romaji_options
        if not isinstance(track, TimingTrack) or not isinstance(style, Style):
            return full_compile(track, style, **options)
        style = snapshot_lower_romaji_options(style)
        # An editor needs the measured boxes even on a paint-only change.
        force_full = force_full or any(options.get(name) is not None for name in ('on_layout', 'title_row_view'))
        tracks = (track, *(options.get('extra_tracks') or ()))
        # The signature is immutable even when the GUI later edits its models.
        with layout_pass():
            key = _key(tracks, style, options)
            color_key = _signature(style, animations=True)
            with self._lock:
                base = self._base
            if base is not None and base.key == key and not force_full:
                update = self._update(base, tracks, style, color_key, options.get('duration_ms'),
                                      options.get('audio_visualizer'))
                if update is not None:
                    # Preserve the established per-preparation content check;
                    # metadata and same-size/mtime replacements are insufficient.
                    resolver = SkiaFontResolver()
                    if (resolver.validate_cached_resources(base.resources)
                            and key == _key(tracks, style, options)
                            and color_key == _signature(style, animations=True)):
                        return update
        snapshot = {}
        ir = full_compile(track, style, resource_snapshot=snapshot, **options)
        if 'skia_layout' not in ir or 'track' not in ir:
            return ir
        resource_id = uuid4().hex
        ir['skia_resource_id'] = resource_id
        ir['skia_resource_fonts'] = list(snapshot.get('resources', ()))
        bindings = []
        color_supported = True
        animation_sensitive = False
        all_sources = (ir, *ir.get('skia_extra_sources', ()),
                       *(title['source'] for title in ir.get('skia_titles', ())))
        for source in all_sources:
            animation_sensitive |= any(feature in source.get('required_features', ())
                for feature in ('p06_ruby_role_glow', 'p07_role_singing_glow'))
            # A particle follows its role's sung colour at scene preparation.
            # A palette-only patch would leave that resolved colour stale.
            if any(fx.get("follow_color") for row in source['skia_layout'].get('lines', ())
                   for fx in row.get('role_effects', ())):
                color_supported = False
            if source['style'].get('line_band_enabled'):
                color_supported = False
            for line in source['track']['lines']:
                if line.get('scanline') or line.get('fx_bursts') or line.get('signal_head'):
                    color_supported = False
                if any(char.get('vector_glyph_id') or char.get('bitmap_guide')
                       or char.get('metrics', {}).get('vector_glyph_id')
                       or char.get('metrics', {}).get('bitmap_guide') for char in line.get('chars', ())):
                    color_supported = False
        for title in reversed(ir.get('skia_titles', ())):
            bindings.extend((-1, index, 'none', 'none', 0, 0)
                            for index, _ in enumerate(title['source']['track']['lines']))
        for source_index, source in enumerate((ir, *ir.get('skia_extra_sources', ()))):
            for index, line in enumerate(source['track']['lines']):
                bindings.append((source_index, index, line['entry_anim'], line['exit_anim'],
                                 line['entry_duration_ms'], line['exit_duration_ms']))
        with layout_pass():
            palettes = _palettes(tracks, style, options.get('duration_ms'))
            stable = key == _key(tracks, style, options)
        candidate = (_Base(resource_id, key, color_key, palettes, tuple(snapshot.get('resources', ())),
                           tuple(bindings), color_supported, animation_sensitive,
                           deepcopy(options.get('audio_visualizer')),
                           (ir.get('audio_visualizer') or {}).get('song_info'))
                     if snapshot.get('primary', False) and stable else None)
        with self._lock:
            self._candidate = candidate
        return ir

    def _update(self, base, tracks, style, color_key, duration, visualizer=None):
        if visualizer != base.visualizer:
            return self._update_visualizer(base, tracks, style, color_key, visualizer)
        colors = {}
        if base.color_key != color_key:
            if ((visualizer or {}).get('song_info') or {}).get('role_title'):
                return None  # The temporary title is outside the project's palette table.
            if not base.color_supported:
                return None
            palettes = _palettes(tracks, style, duration)
            if palettes is None or base.palettes is None or len(palettes) != len(base.palettes):
                return None
            for old, new in zip(base.palettes, palettes, strict=True):
                if old >> 24 != new >> 24 or colors.setdefault(old, new) != new:
                    return None  # Alpha/protection and ambiguous shared colours use full compilation.
        animations = []
        appearances = []
        for track in tracks:
            effective = style_for_track(style, track)
            section_edge_context(track, effective)
            appearances.append([style_for_line(effective, line) for line in track.lines])
        for source, index, old_entry, old_exit, in_ms, out_ms in base.bindings:
            entry, exit = (('none', 'none') if source < 0 else
                           (appearances[source][index].entry_anim, appearances[source][index].exit_anim))
            if old_entry not in _ENTRY or old_exit not in _EXIT or entry not in _ENTRY or exit not in _EXIT:
                return None
            if base.animation_sensitive and (old_entry != entry or old_exit != exit):
                return None
            if (old_entry == 'none') != (entry == 'none') or (old_exit == 'none') != (exit == 'none'):
                return None
            animations.append([entry if in_ms > 0 and old_entry != 'none' else 'none',
                               exit if out_ms > 0 and old_exit != 'none' else 'none'])
        return {'skia_update': True, 'skia_resource_id': base.resource_id,
                'colors': [[old, new] for old, new in colors.items() if old != new], 'animations': animations}

    def _update_visualizer(self, base, tracks, style, color_key, visualizer):
        """Only the layer under the subtitles changed: every line stays as the base has it.

        The message deliberately has no line state. A sidecar that does not know this
        update rejects it, and the caller then sends the whole scene.
        """
        if base.color_key != color_key:
            return None
        appearances = []
        for track in tracks:
            effective = style_for_track(style, track)
            section_edge_context(track, effective)
            appearances.append([style_for_line(effective, line) for line in track.lines])
        for source, index, entry, exit, _in_ms, _out_ms in base.bindings:
            if source >= 0 and (appearances[source][index].entry_anim, appearances[source][index].exit_anim) != (entry, exit):
                return None
        reusable, description = _visualizer_update(base, visualizer)
        if not reusable:
            return None
        return {'skia_update': True, 'skia_resource_id': base.resource_id, 'audio_visualizer': description}
