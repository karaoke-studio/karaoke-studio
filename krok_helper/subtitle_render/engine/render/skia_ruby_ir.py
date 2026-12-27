"""Serialize final upper/lower ruby geometry and clocks from the canonical plan.

Source ownership, page placement and timing are resolved before this boundary.
"""
from strange_uta_game.backend.domain.graphemes import split_graphemes
from krok_helper.messages import SourceMessage
from ..text.font_slots import write_font_embolden
from krok_helper.subtitle_render.engine.layout.line.skia_geometry import positioned_cells
from krok_helper.subtitle_render.engine.ruby.skia_timing import prepare_ruby_wipe_timing, wipe_points_to_ir
from krok_helper.subtitle_render.engine.ruby.timing import is_utopia_group_marker
from krok_helper.subtitle_render.engine.ruby.skia_overlap import prepare_overlap_wipes
from ..role_effects import role_runs
from .skia_lower_ir import lower_appearance
from .skia_ruby_paint_ir import ruby_decoration_kinds, ruby_outlines
from ..guide.skia_bitmap import uses_inline_bitmap_guides
from krok_helper.subtitle_render.engine.ruby.skia_standalone_marks import starts_with_mark


def prepared_ruby_layout(prepared, *, width, height, dpr=1, lower_source_indices=None,
                         lower_gradients=False,
                         singing_lines=(), zoom_lines=(), fade_lines=(), spin_lines=(), drip_lines=(),
                         affine_lines=(), utopia_exit_lines=()):
    geometry, measured = prepared.geometry, prepared.measured
    ruby = geometry.ruby
    if ruby is None:
        raise ValueError(SourceMessage('Skia 最终注音布局缺少准备几何'))
    if lower_source_indices is None and any(group.target.lower for line in ruby.lines for group in line.rubies):
        raise ValueError(SourceMessage('Skia 下方注音最终绘制需要完整来源映射'))
    markers = any(is_utopia_group_marker(r) for r in geometry.track.rubies)
    # Ruby targets index the guide-expanded render cells, as in the GPU's line layout.
    timings = [prepare_ruby_wipe_timing(item.render_line, local, item.layout_style.ruby_main_progress_mode)
               for item, local in zip(prepared.plan.lines, ruby.lines, strict=True)]
    standalone_marks = any(starts_with_mark(unit) for timing in timings for c in timing.readings for unit in c.glyph_units)
    unit_projection = standalone_marks or any(c.units != tuple(split_graphemes(g.target.effective.reading)) or c.glyph_units != c.units
        for local, timing in zip(ruby.lines, timings, strict=True)
        for g, c in zip(local.rubies, timing.readings, strict=True))
    fonts = dict(measured.fonts)
    for key, resource in ruby.measured.fonts.items():
        if key in fonts and fonts[key] != resource:
            raise ValueError(SourceMessage('Skia 注音字体资源身份冲突'))
        fonts[key] = resource
    run_offset = len(measured.runs)
    lines = []
    has_outlines, has_shadow, has_glow = False, False, False
    outline_gradients = set()
    has_lower_glow = False
    has_lower_shadow = False
    has_lower_shadow_gradient = False
    has_lower_shadow_image = False
    has_lower_outline_gradient = False
    has_lower_glow_gradient = False
    has_lower_gradient = False
    has_static_lower_gradient = False
    has_static_lower_image = False
    inline_bitmaps = uses_inline_bitmap_guides(prepared.plan.lines)
    for line_index, (item, local, timing) in enumerate(zip(prepared.plan.lines, ruby.lines, timings, strict=True)):
        position = geometry.position(item, width, height)
        singing = line_index in singing_lines
        zoom = line_index in zoom_lines
        reverse = item.line.wipe_reverse
        if reverse and (local.rubies or any(curve is not None for curve in timing.main)):
            raise ValueError(SourceMessage('Skia 反向走字行不能携带注音组或注音分段时钟（现有 GPU 省略该行注音）'))
        # The GPU adjusts every main/annotation endpoint (skia_overlap).
        rtl = item.layout_style.right_to_left
        overlap = prepare_overlap_wipes(local, measured.lines[item.track_index], timing,
                                        dpr=dpr, reverse=reverse, right_to_left=rtl)
        cells = positioned_cells(local.main, position)
        for index, (cell, curve) in enumerate(zip(cells, timing.main, strict=True)):
            cell['wipe_end_position'] = overlap[0][index]
            if curve is not None:
                cell['wipe_points'] = wipe_points_to_ir(curve)
        has_roles = any(role_runs(item.render_line, item.layout_style))
        groups = []
        for group_index, (group, clock) in enumerate(zip(local.rubies, timing.readings, strict=True)):
            if clock.glyph_units != group.glyph_units:
                raise ValueError(SourceMessage('Skia 注音计时单元与已测量字形不一致'))
            if len(clock.units) != len(group.cells):
                raise ValueError(SourceMessage('Skia 注音最终时钟与已测量字形数量不一致'))
            if not clock.units:
                continue
            indices = group.target.indices
            style_cell = next((i for i in indices if item.render_line.chars[i].role_label), indices[0])
            # Upper outline gradients span the reading's own ink on any line.
            outlines, gradients = ruby_outlines(group.target.style)
            if not group.target.lower:
                outline_gradients.update(gradients)
            # The existing GPU floors a half-width in reference pixels, then
            # uses that integer directly in the physical annotation clip.
            wipe_pad = (outlines.get('stroke', {}).get('width', 0) // 2) / dpr
            units = []
            for unit_index, (cell, text, interval) in enumerate(zip(group.cells, clock.units, clock.intervals, strict=True)):
                units.append({**cell, 'run_index': cell['run_index']+run_offset, 'text': text,
                    'interval_ms': list(interval), 'baseline_y': cell['baseline_y']+position.baseline_y,
                    **{key: cell[key]+position.offset_x for key in ('origin_x', 'wipe_left', 'wipe_right')}})
                write_font_embolden(units[-1], group.target.style, clock.glyph_units[unit_index], ruby=True)
                units[-1]['wipe_end_position'] = overlap[1][group_index][unit_index]
                ink = cell['metrics']['ink']
                if wipe_pad and ink[2] > ink[0] and ink[3] > ink[1]:
                    units[-1]['wipe_left'] -= wipe_pad
                    units[-1]['wipe_right'] += wipe_pad
                if singing:
                    units[-1]['utopia_layout_left'] = cell['layout_left'] + position.offset_x
                if zoom:
                    units[-1]['utopia_layout_right'] = cell['layout_right'] + position.offset_x
                if line_index in drip_lines:
                    units[-1]['drip_layout_right'] = cell['layout_right'] + position.offset_x
                if line_index in affine_lines:
                    units[-1]['affine_pivot_x'] = position.offset_x + (cell['layout_left'] + cell['layout_right']) / 2
                if unit_projection:
                    units[-1]['glyph_text'] = clock.glyph_units[unit_index]
            serialized = {'style_cell': style_cell, 'units': units}
            if has_roles:
                serialized['role_span'] = [indices[0], indices[-1]]
            if singing and item.animation_style.karaoke_anim == 'pudding_sing' and not group.target.lower:
                # A whole reading follows the current base character, including
                # when a single character has several shorter reading clocks.
                serialized['pudding_span'] = [indices[0], indices[-1]]
            if line_index in fade_lines or line_index in spin_lines:
                serialized['fade_owner'] = indices[0]
            if line_index in utopia_exit_lines:
                serialized['utopia_exit_owner'] = indices[-1]
                serialized['utopia_exit_first'] = indices[0]
            if line_index in spin_lines:
                if group.zoom_center_offset is None:
                    raise ValueError(SourceMessage('Skia 注音翻转缺少规范字体轴心'))
                # The run's layout span; RTL readings list their rightmost unit first.
                center_x = (min(cell['layout_left'] for cell in group.cells)
                            + max(cell['layout_right'] for cell in group.cells)) / 2
                serialized['spin_pivot'] = [position.offset_x + center_x,
                    position.baseline_y + group.baseline_offset + group.zoom_center_offset]
            if line_index in affine_lines:
                if group.zoom_center_offset is None:
                    raise ValueError(SourceMessage('Skia 注音几何退场缺少规范字体轴心'))
                serialized['affine_pivot_y'] = position.baseline_y + group.baseline_offset + group.zoom_center_offset
            if zoom:
                if group.zoom_center_offset is None:
                    raise ValueError(SourceMessage('Skia 注音整字放大缺少规范字体轴心'))
                serialized['zoom_pivot_y'] = position.baseline_y + group.baseline_offset + group.zoom_center_offset
            if outlines:
                serialized['outlines'] = outlines
                has_outlines = True
            if group.target.lower:
                serialized.update(lower=True, source_index=lower_source_indices[group.target.annotation_index])
                serialized.update(lower_appearance(group.target.style, legacy_vertical_gradient=lower_gradients))
                has_lower_gradient |= 'fill_gradient' in serialized
                has_static_lower_gradient |= 'static_fill_gradient' in serialized
                has_static_lower_image |= 'static_fill_image' in serialized
                has_lower_glow = has_lower_glow or 'lower_glow' in serialized
                has_lower_shadow = has_lower_shadow or 'lower_shadow' in serialized
                has_lower_shadow_gradient |= 'lower_shadow_gradient' in serialized
                has_lower_shadow_image |= 'lower_shadow_image' in serialized
                has_lower_outline_gradient |= 'lower_outline_gradient' in serialized
                has_lower_glow_gradient |= 'lower_glow_gradient' in serialized
            else:
                decorations = ruby_decoration_kinds(group.target.style)
                has_shadow = has_shadow or bool({'shadow', 'both'} & set(decorations))
                has_glow = has_glow or bool({'glow', 'both'} & set(decorations))
            groups.append(serialized)
        line = {'cells': cells, 'ruby_groups': groups}
        if singing:
            line['utopia_origin_x'] = position.offset_x
        lines.append(line)
    return {'version': 2, 'wipe_schema': 1, 'ruby_schema': 1, 'metrics_identity': ruby.identity,
            **({'ruby_marker_schema': 1} if markers else {}),
            **({'ruby_unit_schema': 1} if unit_projection else {}),
            **({'standalone_mark_schema': 1} if standalone_marks else {}),
            'overlap_schema': 1,
            **({'lower_ruby_schema': 1} if lower_source_indices is not None else {}),
            **({'lower_ruby_fill_gradient_schema': 1} if has_lower_gradient else {}),
            **({'lower_ruby_static_gradient_schema': 1} if has_static_lower_gradient else {}),
            **({'lower_ruby_static_image_schema': 1} if has_static_lower_image else {}),
            **({'ruby_solid_outline_schema': 1} if has_outlines else {}),
            **({'ruby_outline_gradient_schema': 1} if outline_gradients else {}),
            **({'ruby_horizontal_outline_schema': 1} if 'gradient_horizontal' in outline_gradients else {}),
            **({'ruby_shadow_schema': 1} if has_shadow else {}),
            **({'ruby_glow_schema': 1} if has_glow else {}),
            **({'lower_ruby_glow_schema': 1} if has_lower_glow else {}),
            **({'lower_ruby_shadow_schema': 1} if has_lower_shadow else {}),
            **({'lower_ruby_shadow_gradient_schema': 1} if has_lower_shadow_gradient else {}),
            **({'lower_ruby_shadow_image_schema': 1} if has_lower_shadow_image else {}),
            **({'lower_ruby_outline_gradient_schema': 1} if has_lower_outline_gradient else {}),
            **({'lower_ruby_glow_gradient_schema': 1} if has_lower_glow_gradient else {}),
            'fonts': fonts, 'runs': [*measured.runs, *ruby.measured.runs], 'lines': lines}
