"""Pure authored lane alignment/offset selection shared by layout adapters."""
from __future__ import annotations
from krok_helper.subtitle_render.domain.models import Style


def short_page_row_offset(position: str, capacity: int, line_count: int) -> int:
    """Rows a page with fewer lines than its layout moves down on the row grid.

    A lone bottom line keeps its natural first row. Forcing it to the bottom is
    a show-time decision (N3 ForceBottom), not part of the static page.
    """
    spare = max(int(capacity) - int(line_count), 0)
    if position == "bottom":
        return 0 if line_count == 1 else spare
    if position == "center":
        return (spare + 1) // 2
    return 0


def lane_slot(
    style: Style,
    lane: int | None,
    page_line_count: int | None = None,
) -> int:
    """Resolve the alignment/offset slot of a line drawn on grid row ``lane``.

    Paging already moves the rows of a short page to the bottom or centre of
    its layout, so the slot is the row itself: two lines at the bottom of a
    [left, center, right] layout sit on rows 1 and 2 and use center + right.
    A lone bottom line is the exception. It keeps the last slot even when a
    collision lifts it by one row (N3 ForceBottom).
    """
    alignments = style.line_alignments or ["left"]
    count = len(alignments)
    index = 0 if lane is None else max(int(lane), 0)
    # An unforced single-line page keeps its natural T1 row. Its horizontal
    # alignment and offset must use that same row rather than the bottom slot.
    natural_single = (
        page_line_count == 1 and style.dual_line_layout
        and not style.vertical and not style.force_top_bottom_n3
    )
    if (
        page_line_count == 1
        and style.line_y_position == "bottom"
        and not natural_single
    ):
        index = count - 1
    return min(index, count - 1)


def lane_alignment(
    style: Style, lane: int | None, page_line_count: int | None = None,
) -> str:
    return (style.line_alignments or ["left"])[lane_slot(style, lane, page_line_count)]


def lane_offset_x(
    style: Style, lane: int | None, page_line_count: int | None = None,
) -> int:
    index = lane_slot(style, lane, page_line_count)
    return int(style.line_offsets_x[index]) if index < len(style.line_offsets_x) else 0


def lane_offset_y(
    style: Style, lane: int | None, page_line_count: int | None = None,
) -> int:
    index = lane_slot(style, lane, page_line_count)
    return int(style.line_offsets_y[index]) if index < len(style.line_offsets_y) else 0


def row_layout_params(style: Style, lane: int | None) -> tuple[str, int, int]:
    if lane == 1:
        return style.row2_align, style.row2_offset_x, style.row2_offset_y
    return style.row1_align, style.row1_offset_x, style.row1_offset_y


