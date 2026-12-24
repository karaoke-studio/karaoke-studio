"""Groups, places and appearances of title rows, shared by the renderer and the title editor."""

from __future__ import annotations

from dataclasses import dataclass, replace

from krok_helper.subtitle_render.domain.models import (
    TITLE_SCALE_RANGE,
    LyricsLayout,
    Style,
    TitleOverlay,
    title_anchor_fields,
)
from krok_helper.subtitle_render.domain.title_rows import (
    PLAIN_ROW,
    TITLE_ROW_LOOK_FIELDS,
    TitleRowStyle,
    title_group_starts,
)

from .title_semantics import (
    resolve_title_overlay,
    resolve_title_role_overlay,
    scale_title,
    title_layout,
)


@dataclass(frozen=True)
class TitleGroup:
    """Neighbouring rows that flow from one anchor. ``place`` is ``None`` for a pre-layout title."""

    start: int
    stop: int
    place: LyricsLayout | Style | None


def title_groups(style: Style, title: TitleOverlay, count: int) -> list[TitleGroup]:
    starts = title_group_starts(title.row_styles, count)
    return [
        TitleGroup(start, stop, title.row_styles[start].place if start else title_layout(style, title))
        for start, stop in zip(starts, [*starts[1:], count], strict=True)
    ]


def title_group_anchor(title: TitleOverlay, group: TitleGroup) -> dict:
    """Anchor, margins and line gap of a group. ``title`` is resolved."""
    if group.place is not None:
        return title_anchor_fields(group.place)
    return {name: getattr(title, name) for name in ("anchor", "align", "offset_x", "offset_y", "line_gap_px")}


def title_row_place(title: TitleOverlay, group: TitleGroup, row: int) -> tuple[str, int, int]:
    """Alignment and displacement of one row from the grid of its group."""
    item = title.row_styles.get(row, PLAIN_ROW)
    align, dx, dy = title.align, 0, 0
    if group.place is not None:
        sides = list(group.place.line_alignments) or ["left"]
        slot = min(row - group.start, len(sides) - 1)
        align = sides[slot]
        dx, dy = (int(values[slot]) if slot < len(values) else 0
                  for values in (group.place.line_offsets_x, group.place.line_offsets_y))
    if item.align is not None:
        align, dx = item.align, 0
    return align, dx + item.offset_x, dy + item.offset_y


def title_row_tops(groups, heights, gaps, height: float) -> list[float]:
    """Where every row box begins.

    ``groups`` holds ``(start, anchor, offset_y, line_gap)``; a gap of ``None``
    uses the line gap of the group.
    """
    tops: list[float] = []
    for index, (start, anchor, offset, line_gap) in enumerate(groups):
        stop = groups[index + 1][0] if index + 1 < len(groups) else len(heights)
        inner = [line_gap if gaps[row] is None else gaps[row] for row in range(start + 1, stop)]
        block = sum(heights[start:stop]) + sum(inner)
        if anchor.startswith("top"):
            top = offset
        elif anchor.startswith("bottom"):
            top = height - offset - block
        else:
            top = (height - block) / 2
        for row, gap in zip(range(start, stop), [*inner, 0], strict=True):
            tops.append(top)
            top += heights[row] + gap
    return tops


def unscaled_title(style: Style, title: TitleOverlay) -> TitleOverlay:
    """The resolved title in the pixels of its color scheme."""
    return resolve_title_overlay(style, replace(title, scale_pct=100))


def title_row_overlay(
    style: Style, base: TitleOverlay, row: TitleRowStyle, label: str | None = None, *, own: bool = True,
) -> TitleOverlay:
    """Appearance of the characters with ``label`` in one row, before scaling.

    ``base`` comes from :func:`unscaled_title`. A character set to a role of its
    own keeps that role (``own=False``) and only follows size and letter spacing.
    """
    look = resolve_title_role_overlay(style, base, label)
    changes = {}
    if own:
        changes.update({name: value for name in TITLE_ROW_LOOK_FIELDS
                        if (value := getattr(row, name)) is not None})
    if row.letter_spacing_px is not None:
        changes["letter_spacing_px"] = row.letter_spacing_px
    return replace(look, **changes)


def scaled_title_row(title: TitleOverlay, row: TitleRowStyle, look: TitleOverlay) -> TitleOverlay:
    percent = min(title.scale_pct * row.scale_pct / 100, TITLE_SCALE_RANGE[1])
    return scale_title(replace(look, scale_pct=percent), percent)


__all__ = ["TitleGroup", "scaled_title_row", "title_group_anchor", "title_groups", "title_row_overlay",
           "title_row_place", "title_row_tops", "unscaled_title"]
