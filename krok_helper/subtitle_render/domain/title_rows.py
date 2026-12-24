"""Rows of a title that are placed, sized or coloured on their own."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable
from dataclasses import dataclass, fields, replace
from typing import Any, Optional

from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.serialization.paint import paint_fill_from_dict, paint_fill_to_dict

_LIMIT_PX = 16384
_SCALE_RANGE = (5, 1000)


@dataclass
class TitleRowStyle:
    """标题某一行单独的设置，``None`` 跟随标题。

    描边、发光和阴影的像素值与配色方案同一口径：都是缩放之前的值，会随标题
    大小和这一行的大小一起缩放。
    """

    place: Optional[Any] = None
    """从这一行起另成一组，放在自己的位置（``LyricsLayout``），直到下一个有位置的行。"""

    align: Optional[str] = None
    offset_x: int = 0
    offset_y: int = 0
    gap_px: Optional[int] = None
    """与同一组里上一行的距离；``None`` 用这一组的行距。"""

    scale_pct: int = 100
    """相对标题大小。"""

    letter_spacing_px: Optional[int] = None
    font_family: Optional[str] = None
    font_family_latin: Optional[str] = None
    font_weight: Optional[int] = None
    italic: Optional[bool] = None
    fill: Optional[PaintFill] = None
    stroke: Optional[PaintFill] = None
    stroke_width_px: Optional[int] = None
    stroke2: Optional[PaintFill] = None
    stroke2_width_px: Optional[int] = None
    decoration_kind: Optional[str] = None
    glow: Optional[PaintFill] = None
    glow_radius_px: Optional[int] = None
    glow_concentration_level: Optional[int] = None
    shadow: Optional[PaintFill] = None
    shadow_offset_x: Optional[int] = None
    shadow_offset_y: Optional[int] = None
    shadow_blur_px: Optional[int] = None


TITLE_ROW_LOOK_FIELDS = (
    "font_family", "font_family_latin", "font_weight", "italic", "fill", "stroke", "stroke_width_px",
    "stroke2", "stroke2_width_px", "decoration_kind", "glow", "glow_radius_px", "glow_concentration_level",
    "shadow", "shadow_offset_x", "shadow_offset_y", "shadow_blur_px",
)
"""盖在这一行所用配色上的字段，与 ``TitleOverlay`` 同名。"""

_LAYOUT_PX = ("offset_x", "offset_y", "gap_px", "letter_spacing_px")
_VISUAL_PX = ("stroke_width_px", "stroke2_width_px", "glow_radius_px",
              "shadow_offset_x", "shadow_offset_y", "shadow_blur_px")
_PAINTS = ("fill", "stroke", "stroke2", "glow", "shadow")
_RANGES = {
    "offset_x": (-_LIMIT_PX, _LIMIT_PX), "offset_y": (-_LIMIT_PX, _LIMIT_PX), "gap_px": (-_LIMIT_PX, _LIMIT_PX),
    "letter_spacing_px": (-1000, 1000), "scale_pct": _SCALE_RANGE, "font_weight": (1, 999),
    "stroke_width_px": (0, 1000), "stroke2_width_px": (0, 1000), "glow_radius_px": (0, 1000),
    "glow_concentration_level": (-1, 2), "shadow_offset_x": (-1000, 1000), "shadow_offset_y": (-1000, 1000),
    "shadow_blur_px": (0, 1024),
}
_CHOICES = {"align": ("left", "center", "right"), "decoration_kind": ("none", "shadow", "glow", "both")}
PLAIN_ROW = TitleRowStyle()

Rows = dict[int, TitleRowStyle]


def title_row_has_look(row: TitleRowStyle) -> bool:
    """这一行的字和标题里的其他字画出来不一样。"""
    return (row.scale_pct != 100 or row.letter_spacing_px is not None
            or any(getattr(row, name) is not None for name in TITLE_ROW_LOOK_FIELDS))


def title_group_starts(rows: Rows, count: int) -> list[int]:
    """每一组的第一行。第一组用标题自己的位置，其余各组用首行的 ``place``。"""
    return [0, *sorted(row for row, item in rows.items() if 0 < row < count and item.place is not None)]


def tidy_title_rows(rows: Rows, count: int) -> Rows:
    return {row: item for row, item in sorted(rows.items()) if 0 <= row < count and item != PLAIN_ROW}


def pick_title_rows(rows: Rows, sources: Iterable[Optional[int]], count: int) -> Rows:
    """按 ``sources`` 重排各行的设置：新的第 n 行来自旧的第几行，``None`` 是新增的行。

    分组跟着组里剩下的行走，删掉一组的第一行不会让其余各行回到上一组。新增的行
    与它上面那一行同组、同设置。
    """
    sources = list(sources)
    starts = title_group_starts(rows, count)
    before = next((source for source in sources if source is not None), None)
    group = 0
    picked: Rows = {}
    for row, source in enumerate(sources):
        if source is not None:
            before = source
        if before is None:
            break
        owner = bisect_right(starts, before) - 1
        place = rows[starts[owner]].place if owner != group else rows[0].place if row == 0 and 0 in rows else None
        group = owner
        picked[row] = replace(rows.get(before, PLAIN_ROW), place=place)
    return tidy_title_rows(picked, len(sources))


def migrate_title_rows(old_text: str, rows: Rows, new_text: str) -> Rows:
    """标题文字改动后，每行的设置跟着原来的行走。"""
    if not rows:
        return rows
    old, new = str(old_text).split("\n"), str(new_text).split("\n")
    shorter = min(len(old), len(new))
    head = next((i for i in range(shorter) if old[i] != new[i]), shorter)
    tail = next((i for i in range(shorter - head) if old[-1 - i] != new[-1 - i]), shorter - head)
    changed = [head + i if head + i < len(old) - tail else None for i in range(len(new) - head - tail)]
    return pick_title_rows(rows, [*range(head), *changed, *range(len(old) - tail, len(old))], len(old))


def scale_title_rows(
    rows: Rows, *, layout: Callable | None = None, visual: Callable | None = None, place: Callable | None = None,
) -> Rows:
    """换算像素值；``layout`` 管位置和间距，``visual`` 管描边、发光和阴影。"""
    def scaled(row: TitleRowStyle) -> TitleRowStyle:
        changes = {name: convert(getattr(row, name))
                   for names, convert in ((_LAYOUT_PX, layout), (_VISUAL_PX, visual)) if convert is not None
                   for name in names if getattr(row, name) is not None}
        if place is not None and row.place is not None:
            changes["place"] = place(row.place)
        return replace(row, **changes)

    return {index: scaled(row) for index, row in rows.items()}


def title_rows_to_list(rows: Rows, place_to_dict: Callable) -> list:
    """只写与标题不同的字段。"""
    def value(name, item):
        return place_to_dict(item) if name == "place" else paint_fill_to_dict(item) if name in _PAINTS else item

    return [[int(row), {field.name: value(field.name, getattr(item, field.name)) for field in fields(item)
                        if getattr(item, field.name) != getattr(PLAIN_ROW, field.name)}]
            for row, item in sorted(rows.items()) if item != PLAIN_ROW]


def title_rows_from_list(payload: object, count: int, place_from_dict: Callable) -> Rows:
    rows: Rows = {}
    for entry in payload if isinstance(payload, list) else ():
        if (isinstance(entry, (list, tuple)) and len(entry) == 2 and isinstance(entry[0], int)
                and isinstance(entry[1], dict)):
            rows[entry[0]] = _row_from_dict(entry[1], place_from_dict)
    return tidy_title_rows(rows, count)


def _row_from_dict(payload: dict, place_from_dict: Callable) -> TitleRowStyle:
    changes: dict[str, Any] = {}
    for name, value in payload.items():
        if name in _PAINTS or name == "place":
            if isinstance(value, dict):
                changes[name] = place_from_dict(value) if name == "place" else paint_fill_from_dict(value)
        elif name in _RANGES:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                low, high = _RANGES[name]
                changes[name] = int(min(max(value, low), high))
        elif name in _CHOICES:
            if value in _CHOICES[name]:
                changes[name] = value
        elif name in ("font_family", "font_family_latin"):
            if isinstance(value, str) and value.strip():
                changes[name] = value
        elif name == "italic" and value is not None:
            changes[name] = bool(value)
    return TitleRowStyle(**changes)


__all__ = [
    "PLAIN_ROW", "TITLE_ROW_LOOK_FIELDS", "TitleRowStyle", "migrate_title_rows", "pick_title_rows",
    "scale_title_rows", "tidy_title_rows", "title_group_starts", "title_row_has_look", "title_rows_from_list",
    "title_rows_to_list",
]
