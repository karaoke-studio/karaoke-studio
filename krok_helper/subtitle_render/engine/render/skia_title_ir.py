"""Adapt resolved project titles to the canonical Skia text input."""

from dataclasses import replace

from krok_helper.messages import SourceMessage
from ...domain.models import GuideSymbol, Style, SubtitleStyleScheme, TimingChar, TimingLine, TimingTrack, title_line_units
from ...domain.timing import LineAnimationOverride, visual_direction_field
from ...domain.paint import KaraokeColorState, KaraokeColors
from ...serialization.paint import paint_fill_from_dict
from ...serialization.timing import guide_symbol_from_dict
from ..guide.semantics import guide_symbol_is_bitmap
from ..layout.line.skia_geometry import local_line_geometry
from ..layout.line.skia_placement import LinePosition


def _title_row_box(line, runs, title):
    """Ascent and descent of the font slots actually drawn in this row."""
    ascent = descent = 0
    for cell, run, metrics, edge in zip(line.cells, line.run_indices, line.slot_metrics, line.edge_sizes, strict=True):
        if cell.get('bitmap_guide'):
            continue
        size = runs[run]['size']
        below = size * metrics['descent'] / max(metrics['ascent'] + metrics['descent'], 1)
        ascent = max(ascent, size - below + edge / 2)
        descent = max(descent, below + edge / 2)
    if ascent + descent == 0:
        # A bitmap-only row uses the base font box, as in the D2D title layout.
        size, edge = title['font_size_px'], title['stroke_width_px']
        metrics = line.baseline_metrics
        descent = int(size * metrics['descent'] / max(metrics['ascent'] + metrics['descent'], 1)) + edge // 2
        ascent = size + edge - descent
    return ascent, descent


def title_row_baselines(title, track, measured, height):
    """Anchor the whole title, then advance by the height of each preceding row."""
    # Empty rows have no measured glyphs but still reserve the base title box.
    blank_height = title['font_size_px'] + title['stroke_width_px']
    boxes = [(0, blank_height)] * len(title['resolved_role_labels'])
    for row, line in zip(track.lines, measured.lines, strict=True):
        boxes[row.track_line_index] = _title_row_box(line, measured.runs, title)
    gap = title['line_gap_px']
    block_height = sum(ascent + descent for ascent, descent in boxes) + gap * (len(boxes) - 1)
    if title['anchor'].startswith('top'):
        top = title['offset_y']
    elif title['anchor'].startswith('bottom'):
        top = height - title['offset_y'] - block_height
    else:
        top = (height - block_height) / 2
    baselines = []
    for ascent, descent in boxes:
        baselines.append(top + ascent)
        top += ascent + descent + gap
    return baselines


def position_title_row(title, local, item, line, width, baselines):
    style = item.layout_style
    roles = title['role_styles']
    spacings = [roles.get(char.role_label, title)['letter_spacing_px'] for char in item.render_line.chars]
    if any(spacing != style.letter_spacing_px for spacing in spacings):
        local = local_line_geometry(line, style, letter_spacings=spacings)
    row = item.line.track_line_index
    alignments = title.get('row_alignments') or ()
    offsets = title.get('row_offsets_x') or ()
    align = alignments[row] if row < len(alignments) else style.line_alignments[0]
    row_offset = offsets[row] if row < len(offsets) else 0
    half_edge = style.stroke_width_px / 2
    if align == 'left':
        x = style.horizontal_margin_px + half_edge
    elif align == 'right':
        x = width - style.horizontal_margin_px - half_edge - local.layout_width
    else:
        x = (width - local.layout_width) / 2
    offsets_y = title.get('row_offsets_y') or ()
    dy = offsets_y[row] if row < len(offsets_y) else 0
    return local, LinePosition(x + row_offset, baselines[row] + dy)


def _title_color(title):
    return KaraokeColorState(text=paint_fill_from_dict(title['fill']),
                             stroke=paint_fill_from_dict(title['stroke']),
                             stroke2=paint_fill_from_dict(title['stroke2']),
                             shadow=paint_fill_from_dict(title['shadow']),
                             glow=paint_fill_from_dict(title['glow']) if 'glow' in title else None)


def title_style(title):
    # Title paints compose as lyric paints do: gradient glows and painted
    # shadows beside bitmap guides use the same lyric layers.
    roles = title['role_styles']
    anchor = title['anchor']
    horizontal = anchor.rsplit('_', 1)[-1]
    state = _title_color(title)
    font_fields = ('font_family', 'font_family_latin', 'font_size_px', 'font_weight', 'italic',
                   'latin_font_size_px', 'latin_font_weight', 'latin_font_stretch_pct')
    decoration_fields = ('decoration_kind', 'glow_concentration_level', 'shadow_offset_x', 'shadow_offset_y')
    schemes = {}
    for label, appearance in roles.items():
        color = _title_color(appearance)
        role_fonts = {key: appearance[key] for key in font_fields}
        if role_fonts['font_family_latin'] is None:
            # A title role resolves its Latin glyphs against its own main face.
            role_fonts['font_family_latin'] = role_fonts['font_family']
        schemes[label] = SubtitleStyleScheme(**role_fonts,
                                            **{key: appearance[key] for key in decoration_fields},
                                            decoration_before_sync=True,
                                            glow_before_radius_px=appearance['glow_radius_px'],
                                            glow_after_radius_px=appearance['glow_radius_px'],
                                            shadow_blur_px=appearance.get('shadow_blur_px', 0),
                                            shadow_spread_px=appearance.get('shadow_spread_px', 0),
                                            stroke_width_px=appearance['stroke_width_px'],
                                            stroke2_width_px=appearance['stroke2_width_px'],
                                            stroke2_enabled=appearance['stroke2_width_px'] > 0,
                                            karaoke_colors=KaraokeColors(before=color, after=color))
    return Style(
        layout_semantics='n3_1074',
        **{key: title[key] for key in font_fields}, letter_spacing_px=title['letter_spacing_px'],
        # 布局域字符排版：Python 已在标题载荷里按引用布局解析；旧载荷缺键时
        # 回退 Style 默认值，保持既有渲染结果。
        space_width_percent=int(title.get('space_width_percent', Style.space_width_percent)),
        allow_biting=bool(title.get('allow_biting', Style.allow_biting)),
        stroke_width_px=title['stroke_width_px'], stroke2_width_px=title['stroke2_width_px'],
        stroke2_enabled=title['stroke2_width_px'] > 0, decoration_kind=title['decoration_kind'],
        decoration_before_sync=True, glow_radius_px=title['glow_radius_px'],
        glow_before_radius_px=title['glow_radius_px'], glow_after_radius_px=title['glow_radius_px'],
        glow_concentration_level=title['glow_concentration_level'],
        shadow_offset_x=title['shadow_offset_x'], shadow_offset_y=title['shadow_offset_y'],
        shadow_blur_px=title.get('shadow_blur_px', 0), shadow_spread_px=title.get('shadow_spread_px', 0),
        karaoke_colors=KaraokeColors(before=state, after=state),
        custom_style_schemes=schemes,
        dual_line_layout=False, smart_horizontal='none', line_horizontal_layout='asymmetric',
        line_alignments=[horizontal],
        line_y_position=anchor.split('_', 1)[0], line_y_margin_px=title['offset_y'],
        horizontal_margin_px=title['offset_x'],
        entry_anim='none', exit_anim='none', karaoke_anim='none', title_overlays=[],
        allow_inter_page_line_overlap=True, auto_fill_section_time=False,
    )


def title_rows(title):
    for text, labels in zip(title['text'].split('\n'), title['resolved_role_labels'], strict=True):
        yield list(zip(title_line_units(text), labels, strict=True))


def _title_guide(payload):
    if payload['kind'] == 'bitmap':
        return GuideSymbol(kind='bitmap', count=payload['count'], prefix_timing='anchored',
                           bitmap_before_path=payload['before_path'], bitmap_after_path=payload['after_path'],
                           bitmap_fix_size=payload['fix_size'], bitmap_zoom_percent=payload['zoom_percent'],
                           bitmap_no_decor=payload['no_decor'],
                           bitmap_after_transparent=payload.get('after_transparent', False),
                           bitmap_margin_left_px=payload['margin_left_px'],
                           bitmap_margin_right_px=payload['margin_right_px'],
                           bitmap_margin_bottom_px=payload['margin_bottom_px'])
    result = guide_symbol_from_dict(payload['vector_glyph'])
    if result is None:
        raise ValueError(SourceMessage('Skia 标题导唱符轮廓无效'))
    return result


def _title_lines(title, rows):
    prefixes = {row: guide for row, guide in title['guide_symbols'] if guide}
    replacements = {(row, column): guide for row, column, guide in title['inline_guide_symbols'] if guide}
    for row, cells in enumerate(rows):
        chars = []
        prefix = prefixes.get(row)
        if prefix:
            if not 1 <= prefix['count'] <= 64:
                raise ValueError(SourceMessage('Skia 标题的行首导唱符数量超限'))
            symbol = _title_guide(prefix)
            labels = prefix['role_labels']
            chars.extend(TimingChar('\uFFFC', row, role_label=labels[index] if index < len(labels) else None,
                                    vector_glyph=symbol) for index in range(prefix['count']))
        for column, (unit, label) in enumerate(cells):
            inline = replacements.get((row, column))
            if inline:
                chars.append(TimingChar('\uFFFC', row, role_label=label, vector_glyph=_title_guide(inline)))
            else:
                chars.append(TimingChar(unit, row, role_label=label))
        if chars:
            yield TimingLine(chars=chars, track_line_index=row, end_ms=row + 1,
                             display_start_override_ms=row, display_end_override_ms=row + 1)


# Fades and the crystal are drawn from one still picture of the title for all of its windows.
# Every other animation needs lines with a clock, exactly like lyrics.
_STILL_EFFECTS = {'fade', 'crystal_shatter'}
_EFFECT_FIELDS = tuple(name for name in Style.__dataclass_fields__
                       if name.startswith(('anim_fx_', 'fx_')) or name.endswith('_direction'))
_UTOPIA_LEAVE_MS = 750  # The renderer's length for one character, however long the exit is.
_UTOPIA_STAGGER_MS = 200


def _moves(title, windows):
    return any(title.get(field, 'fade') not in _STILL_EFFECTS and any(window[index] > 0 for window in windows)
               for field, index in (('entry_effect', 2), ('exit_effect', 3)))


def _joined_windows(windows):
    """Overlapping windows show the title once, from the first beginning to the last end."""
    joined = []
    for begin, end, enter, leave in sorted(windows):
        if joined and begin < joined[-1][1]:
            if end > joined[-1][1]:
                joined[-1][1], joined[-1][3] = end, leave
            continue
        joined.append([begin, end, enter, leave])
    return joined


def _still_guide(symbol):
    """The clock of a title only starts its exit, so an image must not switch to its sung state."""
    if not guide_symbol_is_bitmap(symbol):
        return symbol
    return replace(symbol, bitmap_after_path=symbol.bitmap_before_path, bitmap_after_transparent=False)


def _moving_lines(title, lines, windows):
    for begin, end, enter, leave in _joined_windows(windows):
        length = end - begin
        if enter + leave > length:
            enter = length * enter // (enter + leave)
            leave = length - enter
        effects = {'entry_anim': title['entry_effect'] if enter else 'none',
                   'exit_anim': title['exit_effect'] if leave else 'none'}
        directions = {visual_direction_field(effects[f'{side}_anim'], side == 'entry'): title.get(f'{side}_direction')
                      for side in ('entry', 'exit')}
        directions.pop(None, None)
        first = last = end - leave
        if effects['exit_anim'] == 'utopia':
            # Characters leave one after another, each when its successor's clock is over.
            leave = min(max(leave, _UTOPIA_LEAVE_MS + _UTOPIA_STAGGER_MS), length - enter)
            first = end - leave
            last = max(first, end - _UTOPIA_LEAVE_MS)
        animation = LineAnimationOverride(**effects, entry_duration_ms=enter, exit_duration_ms=leave,
                                          karaoke_anim='none', sing_fx='none', **directions)
        for line in lines:
            steps = max(len(line.chars) - 1, 1)
            clock = [first + (last - first) * index // steps for index in range(len(line.chars))]
            yield replace(
                line, end_ms=clock[-1], display_start_override_ms=begin, display_end_override_ms=end,
                animation_override=animation,
                chars=[replace(char, start_ms=start, vector_glyph=_still_guide(char.vector_glyph))
                       for char, start in zip(line.chars, (clock[0], *clock[:-1]), strict=True)])


def _moving_style(title, project):
    """Particles and directions look the way the project sets them up for lyrics."""
    style = title_style(title)
    schemes = dict(style.custom_style_schemes)
    role = project.anim_fx_role_name
    if role and role in project.custom_style_schemes:
        schemes.setdefault(role, project.custom_style_schemes[role])
    return replace(style, line_lead_in_ms=0, line_tail_ms=0, custom_style_schemes=schemes,
                   **{name: getattr(project, name) for name in _EFFECT_FIELDS})


def build_title_sources(titles, project, build_source, **kwargs):
    sources = []
    for title in titles:
        windows = [window for window in title['windows'] if window[0] < window[1]]
        if not windows:
            continue
        rows = list(title_rows(title))
        if len(rows) > 32:
            raise ValueError(SourceMessage('Skia 单个标题最多支持 32 行'))
        lines = list(_title_lines(title, rows))
        if _moves(title, windows):
            track = TimingTrack(lines=list(_moving_lines(title, lines, windows)))
            sources.append({'source': build_source(track, _moving_style(title, project), title={**title, 'timed': True},
                                                   **{**kwargs, 'roll_shift_ms': 0})})
            continue
        style = title_style(title)
        source = build_source(TimingTrack(lines=lines), style, title=title,
                              **{**kwargs, 'roll_shift_ms': 0})
        item = {'windows': windows, 'source': source}
        # 两端共享标题显示窗口；未启用冰晶的方向仍使用普通淡变。
        for field in ('entry_effect', 'exit_effect'):
            if title.get(field) == 'crystal_shatter':
                item[field] = 'crystal_shatter'
        sources.append(item)
    return sources
