"""Canonical cell placement shared by final IR and collision measurements."""
from dataclasses import dataclass
import math
from krok_helper.messages import SourceMessage
from .skia_placement import place_horizontal_line
from ...text.cell_positions import char_left_positions


@dataclass(frozen=True)
class LocalLineGeometry:
    cells: tuple
    ink: tuple | None
    layout_width: float
    visual_anchor: tuple[float, float] | None = None


def outlined_cell_x(cell, radius):
    left, top, right, bottom = cell['metrics']['ink']
    if left < right and top < bottom:
        x = cell['origin_x']
        return x + left - radius, x + right + radius
    return None


def local_line_geometry(measured, style, *, char_gaps=None, letter_spacings=None):
    cursor = 0
    cells, ink_boxes = [], []
    lefts = None
    if char_gaps is not None:
        if len(char_gaps) != len(measured.cells):
            raise ValueError(SourceMessage('Skia 注音间距与正文单元数量不一致'))
        lefts = char_left_positions(measured.widths, 0, False, style.letter_spacing_px,
            char_gaps=char_gaps, n3_no_backtracking=style.layout_semantics == 'n3_1074')
    for i, (metrics, width, offset) in enumerate(zip(measured.cells, measured.widths, measured.offsets, strict=True)):
        if lefts is not None:
            cursor = lefts[i]
        x = cursor + offset
        ink = metrics['ink']
        visible = ink[2] > ink[0] and ink[3] > ink[1]
        wipe_pad = measured.edge_sizes[i] // 2
        if visible:
            ink_boxes.append((x + ink[0], ink[1], x + ink[2], ink[3]))
        cells.append({'metrics': metrics, 'run_index': measured.run_indices[i], 'origin_x': x,
                      'wipe_left': x + ink[0] - wipe_pad if visible else cursor,
                      'wipe_right': x + ink[2] + wipe_pad if visible else cursor + width})
        if width > 0:
            spacing = style.letter_spacing_px if letter_spacings is None else letter_spacings[i]
            cursor += (max(width + spacing, 0)
                       if lefts is None and i + 1 < len(measured.cells) else width)
    if style.right_to_left:
        # D2D prepares each unmirrored glyph in logical order, then moves its
        # complete cell box to width-oldRight. Glyph bearings stay unchanged.
        ink_boxes = []
        for index, cell in enumerate(cells):
            left = cell['origin_x'] - measured.offsets[index]
            shift = cursor - (left + measured.widths[index]) - left
            cell.update({key: cell[key] + shift for key in ('origin_x', 'wipe_left', 'wipe_right')})
            bounds = cell['metrics']['ink']
            if bounds[2] > bounds[0] and bounds[3] > bounds[1]:
                ink_boxes.append((cell['origin_x']+bounds[0], bounds[1],
                                  cell['origin_x']+bounds[2], bounds[3]))
    ink = (min(b[0] for b in ink_boxes), min(b[1] for b in ink_boxes),
           max(b[2] for b in ink_boxes), max(b[3] for b in ink_boxes)) if ink_boxes else None
    visual_anchor = None
    # Legacy alignment uses visible ink. Keep the authored margins in that
    # span, otherwise centering cancels part of a leading guide's X offset.
    # Collision detection and wipe clips still use the actual translated ink.
    legacy_margins = style.layout_semantics == 'legacy' and any(
        'vector_layout' in cell['metrics'] for cell in cells)
    if not style.vertical and (style.include_ruby_in_line_width or legacy_margins):
        boxes = []
        for index, cell in enumerate(cells):
            metrics = cell['metrics']
            radius = measured.ink_outline_radii[index] if style.include_ruby_in_line_width else 0
            if (box := outlined_cell_x(cell, radius)) is not None:
                if layout := metrics.get('vector_layout'):
                    left = box[0] - layout['margin_left_px']
                    box = left, max(left, box[1] + layout['margin_right_px'])
                boxes.append(box)
            if style.include_ruby_in_line_width and (metrics.get('bitmap_guide') or 'vector_glyph_id' in metrics):
                # A guide reserves its complete advance, including authored image margins.
                left = cell['origin_x']
                boxes.append((left, left + measured.widths[index]))
        if boxes:
            visual_anchor = min(box[0] for box in boxes), max(box[1] for box in boxes)
    if getattr(measured, 'role_padding', None) and not style.vertical:
        anchor = visual_anchor or ((ink[0], ink[2]) if ink and style.layout_semantics == 'legacy' else (0, cursor))
        for index in measured.role_padding:
            left = cells[index]['origin_x'] - measured.offsets[index]
            anchor = min(left, anchor[0]), max(left + measured.widths[index], anchor[1])
        visual_anchor = anchor
    return LocalLineGeometry(tuple(cells), ink, cursor, visual_anchor)


def line_position(item, measured, local, width, height, *, inline_width=0):
    return place_horizontal_line(item, measured.baseline_metrics, width=width, height=height,
        ink_left=local.ink[0] if local.ink else 0,
        ink_right=local.ink[2] if local.ink else max(local.layout_width, 1), layout_width=local.layout_width,
        row_frame=measured.row_frame, inline_width=inline_width, anchor=local.visual_anchor)


def positioned_cells(local, position):
    return [{**cell, 'baseline_y': position.baseline_y,
             **{key: cell[key] + position.offset_x for key in ('origin_x', 'wipe_left', 'wipe_right')}}
            for cell in local.cells]


def write_horizontal_pivots(cells, measured):
    """Project canonical cell spans and the font's vertical center in scene coordinates."""
    for i, (cell, offset, run) in enumerate(zip(
            cells, measured.offsets, measured.slot_metrics, strict=True)):
        left, right = measured.text_range(i, cell['origin_x'] - offset)
        cell.update(layout_left=left, layout_right=right,
                    pivot_y=cell['baseline_y'] + (float(run['descent']) - float(run['ascent'])) / 2)


def role_image_rect(run, cells, readings):
    """Static image slot in local (baseline zero) or placed line coordinates."""
    size = run.image_size
    gap = run.image_gap
    part = cells[run.first:run.last + 1]
    left = min(c['wipe_left'] for c in part)
    right = max(c['wipe_right'] for c in part)
    top = min(c.get('baseline_y', 0) + c['metrics']['ink'][1] for c in part)
    bottom = max(c.get('baseline_y', 0) + c['metrics']['ink'][3] for c in part)
    if run.effect.image_position == 'above':
        for owner, units in readings:
            if run.first <= owner <= run.last:
                for unit in units:
                    top = min(top, unit['baseline_y'] + unit['metrics']['ink'][1])
        x, y = (left + right - size) / 2, top - gap - size
    else:
        before = run.effect.image_position == 'before'
        x = left - gap - size if before != run.look.right_to_left else right + gap
        y = (top + bottom - size) / 2
    return [x, y, x + size, y + size]


def collision_bounds(local, position, *, images=()):
    """Reserve the static image slots without changing text anchors or following animation."""
    if local.ink is None:
        return None
    left, top, right, bottom = local.ink
    for x0, y0, x1, y1 in images:
        left, top = min(left, x0), min(top, y0)
        right, bottom = max(right, x1), max(bottom, y1)
    return (math.floor(left + position.offset_x), math.floor(top + position.baseline_y),
            math.ceil(right + position.offset_x), math.ceil(bottom + position.baseline_y))
