"""Layout editor arithmetic. All distances are logical output pixels."""
from __future__ import annotations

from dataclasses import replace

from PyQt6.QtCore import QRectF

from ...domain.models import LyricsLayout
from ...engine.layout.page.skia_smart_horizontal import smart_horizontal_shift

LIMIT = 16384
ALIGN = ("left", "center", "right")


def bounded(value):
    return min(LIMIT, max(-LIMIT, round(value)))


def offsets(values, count):
    return (list(values) + [0] * count)[:count]


def row_specs(layout):
    count = len(layout.line_alignments)
    return list(zip(layout.line_alignments, offsets(layout.line_offsets_x, count),
                    offsets(layout.line_offsets_y, count), strict=True))


def resize_rows(layout, remove=None):
    """Keep both offsets paired with the same alignment in either editor."""
    align = list(layout.line_alignments)
    count = len(align)
    x = offsets(layout.line_offsets_x, count)
    y = offsets(layout.line_offsets_y, count) if layout.line_offsets_y else []
    if remove is None:
        if count >= 8:
            return layout
        index = 0 if layout.line_y_position == "bottom" else count
        align.insert(index, align[0 if index == 0 else -1])
        x.insert(index, 0)
        if y:
            y.insert(index, 0)
    else:
        if count <= 1:
            return layout
        del align[remove], x[remove]
        if y:
            del y[remove]
    return replace(layout, line_alignments=align, line_offsets_x=x, line_offsets_y=y)


def realign(layout, index, align):
    values = list(layout.line_alignments)
    values[index] = align
    x = offsets(layout.line_offsets_x, len(values))
    x[index] = 0
    return replace(layout, line_alignments=values, line_offsets_x=x)


def row_boxes(layout: LyricsLayout, size, font, vertical, measured=()):
    """Predict row frames during a drag, using the last page's measured sizes.

    Without measured lyrics the rows are where the alignment and margins put
    them. SmartHorizon moves rows by the width of real lyrics, and never titles.
    """
    w, h = size
    n = len(layout.line_alignments)
    m, edge = layout.horizontal_margin_px, layout.line_y_margin_px
    anchor = layout.line_y_position
    gap = layout.line_gap_px
    sizes = {row.slot: row for row in measured}
    ratios = (.58, .46, .53, .42, .5, .44, .55, .47)
    lengths = [sizes[i].rect[3 if vertical else 2] if i in sizes else
               max(20, (h if vertical else w) - 100) * ratios[i % len(ratios)] for i in range(n)]
    maxima = {a: max((lengths[i] for i, v in enumerate(layout.line_alignments)
                      if v == a and (not sizes or i in sizes)), default=0) for a in ALIGN}
    height = measured[0].rect[3] if measured and not vertical else font
    block = height * n + gap * (n - 1)
    extra = measured[0].extra if measured else 0
    y0 = {"top": edge + extra, "bottom": h - edge - block,
          "center": (h - block + (extra if n == 1 else 0)) / 2}[anchor]
    boxes, shifts = [], []
    for i, (align, dx, dy) in enumerate(row_specs(layout)):
        length = lengths[i]
        if vertical:
            allowance = sizes[i].extra if i in sizes else 0
            x = w - edge - allowance - font - i * max(font + gap + allowance, 1)
            y = {"top": edge, "bottom": h - edge - length, "center": max(0, (h - length) / 2)}[anchor]
            boxes.append(QRectF(x + dx, y + dy, font, length))
            shifts.append(0)
            continue
        x = {"left": m, "center": (w - length) / 2, "right": w - m - length}[align]
        shift = 0
        if len(sizes) == 1 and i in sizes and layout.smart_horizontal != "none":
            shift = (w - length) / 2 - x
        elif sizes:
            shift = smart_horizontal_shift(
                layout.smart_horizontal, width=w, own_width=length, own_font=font,
                alignment=align, margin=m, maxima=maxima, page_head_font=font)
        boxes.append(QRectF(x + shift + dx, y0 + i * (height + gap) + dy, length, height))
        shifts.append(shift)
    return boxes, shifts


def move_rows(layout, selection, dx, dy, boxes, size, *, vertical=False, snap=0):
    """Apply a displacement from the beginning of a gesture, never cumulatively."""
    w, h = size
    n = len(boxes)
    x = offsets(layout.line_offsets_x, n)
    y = offsets(layout.line_offsets_y, n)
    guide = None
    if dx:
        if snap and len(selection) == 1 and not vertical:
            i = next(iter(selection))
            box = boxes[i]
            m = layout.horizontal_margin_px
            edges = (box.left(), box.center().x(), box.right())
            targets = (m, w / 2, w - m)
            candidates = [(abs(a + dx - b), k) for k, (a, b) in enumerate(zip(edges, targets))]
            distance, k = min(candidates)
            if distance <= snap:
                layout = realign(layout, i, ALIGN[k])
                x = list(layout.line_offsets_x)
                dx, guide = 0, targets[k]
            else:
                matches = [(b - a - dx, b) for j, other in enumerate(boxes) if j != i
                           for a, b in zip(edges, (other.left(), other.center().x(), other.right()))]
                if matches:
                    correction, target = min(matches, key=lambda pair: abs(pair[0]))
                    if abs(correction) <= snap:
                        dx, guide = dx + correction, target
        for i in selection:
            x[i] = bounded(x[i] + dx)
        layout = replace(layout, line_offsets_x=x)
    if not dy:
        return layout, guide
    if layout.line_offsets_y:
        for i in selection:
            y[i] = bounded(y[i] + dy)
        return replace(layout, line_offsets_y=y), guide

    position = layout.line_y_position
    margin = layout.line_y_margin_px
    gap = layout.line_gap_px
    if vertical:
        # Vertical flow shares the top/bottom margin with the right column edge.
        if position == "center":
            position, margin = "top", round(boxes[0].top())
        margin = bounded(margin + (dy if position == "top" else -dy))
        x = [bounded(v + margin - layout.line_y_margin_px) for v in x]
        return replace(layout, line_y_position=position, line_y_margin_px=margin, line_offsets_x=x), guide

    if position == "center":
        position, margin = "bottom", h - boxes[-1].bottom()
    if len(selection) == 1 and n > 1:
        # A uniform grid has two degrees of freedom. Hold the farther end fixed.
        i = next(iter(selection))
        pivot = n - 1 if i < n / 2 else 0
        delta = bounded(gap + dy / (i - pivot)) - gap
        gap += delta
        margin += -pivot * delta if position == "top" else -(n - 1 - pivot) * delta
    else:
        margin += dy if position == "top" else -dy
    return replace(layout, line_y_position=position, line_y_margin_px=bounded(margin),
                   line_gap_px=gap), guide
