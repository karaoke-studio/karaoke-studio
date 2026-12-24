"""Rows of a title that are placed or sized on their own."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable
from dataclasses import dataclass, fields, replace
from typing import Any, Optional

_LIMIT_PX = 16384
_SCALE_RANGE = (5, 1000)


@dataclass
class TitleRowStyle:
    """标题某一行单独的设置，``None`` 跟随标题。字体和颜色由角色决定，不在这里。"""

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


_PIXELS = ("offset_x", "offset_y", "gap_px", "letter_spacing_px")
_RANGES = {
    "offset_x": (-_LIMIT_PX, _LIMIT_PX), "offset_y": (-_LIMIT_PX, _LIMIT_PX), "gap_px": (-_LIMIT_PX, _LIMIT_PX),
    "letter_spacing_px": (-1000, 1000), "scale_pct": _SCALE_RANGE,
}
PLAIN_ROW = TitleRowStyle()

Rows = dict[int, TitleRowStyle]


def title_row_has_look(row: TitleRowStyle) -> bool:
    """这一行的字和标题里的其他字画出来不一样。"""
    return row.scale_pct != 100 or row.letter_spacing_px is not None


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


def scale_title_rows(rows: Rows, pixels: Callable, place: Callable) -> Rows:
    """换算像素值；``place`` 换算一组的位置。"""
    def scaled(row: TitleRowStyle) -> TitleRowStyle:
        changes = {name: pixels(getattr(row, name)) for name in _PIXELS if getattr(row, name) is not None}
        if row.place is not None:
            changes["place"] = place(row.place)
        return replace(row, **changes)

    return {index: scaled(row) for index, row in rows.items()}


def title_rows_to_list(rows: Rows, place_to_dict: Callable) -> list:
    """只写与标题不同的字段。"""
    def value(name, item):
        return place_to_dict(item) if name == "place" else item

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
        if name == "place":
            if isinstance(value, dict):
                changes[name] = place_from_dict(value)
        elif name in _RANGES:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                low, high = _RANGES[name]
                changes[name] = int(min(max(value, low), high))
        elif name == "align" and value in ("left", "center", "right"):
            changes[name] = value
    return TitleRowStyle(**changes)


__all__ = [
    "PLAIN_ROW", "TitleRowStyle", "migrate_title_rows", "pick_title_rows", "scale_title_rows", "tidy_title_rows",
    "title_group_starts", "title_row_has_look", "title_rows_from_list", "title_rows_to_list",
]
