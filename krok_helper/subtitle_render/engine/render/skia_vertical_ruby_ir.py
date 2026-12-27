"""Final vertical ruby positions and clips over the shared upper-reading clocks."""
import hashlib

from krok_helper.messages import SourceMessage
from ..text.font_slots import write_font_embolden
from ..layout.line.skia_vertical import (
    vertical_cells, vertical_glyph_rotates, vertical_glyph_shift, vertical_line_box,
)
from ..ruby.skia_timing import wipe_points_to_ir
from ..ruby.style_semantics import ruby_font_size
from .skia_ruby_paint_ir import ruby_decoration_kinds, ruby_outlines


def _reading_units(reading, clock, ruby_column, reading_top, span_height, run_offset, font_size, wipe_pad,
                   *, singing_scale):
    ascent = float(reading.baseline_metrics['ascent'])
    font_height = ascent + float(reading.baseline_metrics['descent'])
    units = []
    cell_height = span_height / len(reading.cells)
    for index, (layout, metrics, run, interval) in enumerate(zip(
            reading.unit_layouts, reading.cells, reading.run_indices, clock.intervals, strict=True)):
        name, cell_width, glyph_offset, *_ = layout
        left, ink_top, right, ink_bottom = metrics['ink']
        if right <= left or ink_bottom <= ink_top:
            raise ValueError(SourceMessage('Skia 竖排注音需要有墨迹的矢量字形'))
        shift = vertical_glyph_shift(name)
        x = ruby_column + glyph_offset - cell_width / 2 + font_size * shift
        cell_top = reading_top + index * span_height / len(reading.cells)
        baseline = cell_top + ascent - font_height * shift
        source_text = clock.units[index]
        unit = {'text': source_text, 'metrics': metrics, 'run_index': run_offset + run,
                'origin_x': x, 'baseline_y': baseline, 'wipe_left': x + left - wipe_pad,
                'wipe_right': x + right + wipe_pad,
                'wipe_top': baseline + ink_top, 'wipe_bottom': baseline + ink_bottom,
                'wipe_end_position': 1.0, 'interval_ms': list(interval)}
        if source_text != name:
            unit['glyph_text'] = name
        if vertical_glyph_rotates(name):
            pivot_y = baseline - ascent + font_height / 2
            unit['vertical_rotation_pivot'] = [ruby_column, pivot_y]
            unit['wipe_top'] = pivot_y + x + left - ruby_column
            unit['wipe_bottom'] = pivot_y + x + right - ruby_column
        if singing_scale:
            unit['vertical_singing_pivot'] = [ruby_column, cell_top + cell_height / 2]
        units.append(unit)
    return units


def vertical_ruby_layout(prepared, *, width, height, dpr, singing_tracks):
    geometry, measured = prepared.geometry, prepared.measured
    readings = prepared.vertical_readings
    ruby = readings.measured
    outlined = False
    outline_gradients = set()
    singing_shadow = False
    decorations = set()
    fonts = dict(measured.fonts)
    for key, font in ruby.fonts.items():
        if key in fonts and fonts[key] != font:
            raise ValueError(SourceMessage('Skia 注音字体资源身份冲突'))
        fonts[key] = font

    lines = []
    for item in prepared.plan.lines:
        main = measured.lines[item.track_index]
        local = geometry.locals[item.track_index]
        main_clocks, groups = readings.entries[item.track_index]
        style = item.layout_style
        singing_scale = item.track_index in singing_tracks
        allowance = readings.allowances[item.track_index]
        cells = vertical_cells(local, main, item, width=width, height=height, ruby_allowance=allowance,
                               singing_scale=singing_scale)
        for cell, curve in zip(cells, main_clocks, strict=True):
            if curve is not None:
                cell['wipe_points'] = wipe_points_to_ir(curve)
        column, top, height_per_cell, _ = vertical_line_box(item, main, len(cells), width, height, allowance)
        ruby_groups = []
        for target, clock, reading_index in groups:
            first, end = min(target.indices), max(target.indices) + 1
            ruby_column = column + style.font_size_px / 2 + style.ruby_gap_px + ruby_font_size(target.style) / 2
            outlines, gradients = ruby_outlines(target.style)
            outline_gradients.update(gradients)
            decoration = set(ruby_decoration_kinds(target.style)) & {'shadow', 'glow', 'both'}
            singing_shadow |= singing_scale and bool({'shadow', 'both'} & decoration)
            decorations.update(kind for kind in ('shadow', 'glow')
                               if kind in decoration or 'both' in decoration)
            wipe_pad = (outlines.get('stroke', {}).get('width', 0) // 2) / dpr
            units = _reading_units(ruby.readings[reading_index], clock, ruby_column, top + first * height_per_cell,
                                   (end - first) * height_per_cell, len(measured.runs),
                                   ruby_font_size(target.style), wipe_pad, singing_scale=singing_scale)
            for unit in units:
                write_font_embolden(unit, target.style, unit.get('glyph_text', unit['text']), ruby=True)
            group = {'style_cell': first, 'units': units}
            if outlines:
                group['outlines'] = outlines
                outlined = True
            if gradients:
                # Like the GPU, a vertical reading's paint spans its owner cells.
                group['vertical_paint_span'] = [top + first * height_per_cell, top + end * height_per_cell]
            if len(groups) > 1:
                group['span_end_cell'] = end
            ruby_groups.append(group)
        ordered = sorted(ruby_groups, key=lambda group: group['style_cell'])
        overlaps = any(
            previous['span_end_cell'] > current['style_cell']
            or max(unit['wipe_bottom'] for unit in previous['units'])
                > min(unit['wipe_top'] for unit in current['units'])
            for previous, current in zip(ordered, ordered[1:]))
        final = {'cells': cells, 'text_flow': 'vertical', 'ruby_groups': ruby_groups if overlaps else ordered}
        if overlaps:
            final['vertical_overlapping_ruby'] = True
        if style.dual_line_layout:
            final['vertical_lane'] = item.lane
        lines.append(final)

    result = {'lines': lines, 'fonts': fonts, 'runs': [*measured.runs, *ruby.runs],
              'metrics_identity': hashlib.sha256(f'{measured.identity}:{ruby.identity}'.encode()).hexdigest(),
              'ruby_schema': 1, 'vertical_ruby_schema': readings.version}
    if readings.shifted:
        result['vertical_ruby_shift_schema'] = 1
    if readings.rotated:
        result['vertical_ruby_rotation_schema'] = 1
    if readings.authored_units:
        result['ruby_unit_schema'] = 1
    if outlined:
        result['ruby_solid_outline_schema'] = 1
    if outline_gradients:
        result['ruby_outline_gradient_schema'] = 1
    if 'gradient_horizontal' in outline_gradients:
        result['ruby_horizontal_outline_schema'] = 1
    result.update({f'ruby_{kind}_schema': 1 for kind in decorations})
    return result, singing_shadow
