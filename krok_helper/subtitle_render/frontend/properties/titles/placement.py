"""Position arithmetic for one title. All distances are output pixels."""
from __future__ import annotations

from dataclasses import replace

from PyQt6.QtCore import QRectF

from ....domain.models import LyricsLayout
from ..layout_edit import ALIGN, bounded, offsets

VERTICAL = ("top", "center", "bottom")


def safe_margin(height: int) -> int:
    return max(round(50 * height / 1080), 1)


def corner(size, vertical: str, horizontal: str, gap: int) -> LyricsLayout:
    margin = safe_margin(size[1])
    return LyricsLayout(line_y_position=vertical, line_y_margin_px=margin, line_gap_px=gap,
                        horizontal_margin_px=margin, line_alignments=[horizontal])


def horizontal(layout: LyricsLayout) -> str | None:
    """The alignment every row shares, or ``None``."""
    sides = set(layout.line_alignments)
    return sides.pop() if len(sides) == 1 else None


def set_anchor(layout: LyricsLayout, vertical: str, side: str, size) -> LyricsLayout:
    """Move to one of nine places. A margin left over from a long drag starts again."""
    default = safe_margin(size[1])
    x, y = layout.horizontal_margin_px, layout.line_y_margin_px
    return replace(
        layout, line_y_position=vertical, line_alignments=[side], line_offsets_x=[], line_offsets_y=[],
        horizontal_margin_px=x if 0 <= x <= size[0] / 5 else default,
        line_y_margin_px=y if 0 <= y <= size[1] / 5 else default,
    )


def distance_x(layout: LyricsLayout) -> int:
    """The margin, or how far a centered title is from the middle."""
    if horizontal(layout) == "center":
        return offsets(layout.line_offsets_x, 1)[0]
    return layout.horizontal_margin_px


def distance_y(layout: LyricsLayout) -> int:
    if layout.line_y_position == "center":
        return offsets(layout.line_offsets_y, 1)[0]
    return layout.line_y_margin_px


def set_distance_x(layout: LyricsLayout, value: int) -> LyricsLayout:
    if horizontal(layout) != "center":
        return replace(layout, horizontal_margin_px=bounded(value))
    return _shift(layout, "line_offsets_x", value - distance_x(layout))


def set_distance_y(layout: LyricsLayout, value: int) -> LyricsLayout:
    if layout.line_y_position != "center":
        return replace(layout, line_y_margin_px=bounded(value))
    return _shift(layout, "line_offsets_y", value - distance_y(layout))


def _shift(layout, field, delta):
    values = [bounded(value + delta) for value in offsets(getattr(layout, field), len(layout.line_alignments))]
    return replace(layout, **{field: values if any(values) else []})


def move(layout: LyricsLayout, dx: int, dy: int) -> LyricsLayout:
    """Shift the whole title and keep its corner."""
    side = horizontal(layout)
    if dx and side in ("left", "right"):
        layout = replace(layout, horizontal_margin_px=bounded(
            layout.horizontal_margin_px + (dx if side == "left" else -dx)))
    elif dx:
        layout = _shift(layout, "line_offsets_x", dx)
    if dy and layout.line_y_position != "center":
        layout = replace(layout, line_y_margin_px=bounded(
            layout.line_y_margin_px + (dy if layout.line_y_position == "top" else -dy)))
    elif dy:
        layout = _shift(layout, "line_offsets_y", dy)
    return layout


def settle(layout: LyricsLayout, *, middle_x: bool, middle_y: bool, single_row: bool) -> LyricsLayout:
    """A title dropped on a center line stays there when its text or size changes."""
    if middle_x and single_row:
        layout = replace(layout, line_alignments=["center"], line_offsets_x=[])
    if middle_y:
        layout = replace(layout, line_y_position="center", line_offsets_y=[])
    return layout


def snap(ink: QRectF, layout: LyricsLayout, dx: float, dy: float, size, others, threshold: float):
    """Pull a drag onto the margins, the center lines and the edges of other titles.

    ``others`` holds ``(ink, layout)`` of the titles shown at the same time.
    Returns the corrected displacement and the guide positions, or ``None``.
    """
    width, height = size
    margin = safe_margin(height)
    side = horizontal(layout)
    moved = ink.translated(dx, dy)
    x = [(width / 2 - moved.center().x(), width / 2)]
    y = [(height / 2 - moved.center().y(), height / 2)]
    # The distance of the glyphs from the margin differs by font. Compare the
    # margins themselves, so two titles in one corner get the same number.
    if side in ("left", "right"):
        sign = 1 if side == "left" else -1
        value = layout.horizontal_margin_px + sign * dx
        same = [other.horizontal_margin_px for _, other in others if horizontal(other) == side]
        for target in (margin, *same):
            x.append((sign * (target - value), target if sign > 0 else width - target))
    else:
        x += [(margin - moved.left(), margin), (width - margin - moved.right(), width - margin)]
    if layout.line_y_position != "center":
        sign = 1 if layout.line_y_position == "top" else -1
        value = layout.line_y_margin_px + sign * dy
        same = [other.line_y_margin_px for _, other in others if other.line_y_position == layout.line_y_position]
        for target in (margin, *same):
            y.append((sign * (target - value), target if sign > 0 else height - target))
    else:
        y += [(margin - moved.top(), margin), (height - margin - moved.bottom(), height - margin)]
    for box, _ in others:
        x += [(b - a, b) for a, b in zip((moved.left(), moved.center().x(), moved.right()),
                                         (box.left(), box.center().x(), box.right()))]
        y += [(b - a, b) for a, b in ((moved.top(), box.top()), (moved.bottom(), box.bottom()),
                                      (moved.top(), box.bottom()), (moved.bottom(), box.top()))]
    correction_x, guide_x = min(x, key=lambda pair: abs(pair[0]))
    correction_y, guide_y = min(y, key=lambda pair: abs(pair[0]))
    if abs(correction_x) > threshold:
        correction_x, guide_x = 0, None
    if abs(correction_y) > threshold:
        correction_y, guide_y = 0, None
    return dx + correction_x, dy + correction_y, guide_x, guide_y


__all__ = ["ALIGN", "VERTICAL", "corner", "distance_x", "distance_y", "horizontal", "move",
           "safe_margin", "set_anchor", "set_distance_x", "set_distance_y", "settle", "snap"]
