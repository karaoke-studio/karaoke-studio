"""Edits of single title rows. Rows are counted in the text as it was typed."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from functools import cached_property

from PyQt6.QtCore import QRectF

from ....domain.models import TITLE_SCALE_RANGE, LyricsLayout, title_row_role, with_title_rows
from ....domain.title_rows import PLAIN_ROW
from ....engine.style.title_rows import (
    scaled_title_row,
    title_group_anchor,
    title_groups,
    title_row_overlay,
    title_row_place,
    title_row_tops,
    unscaled_title,
)
from ....engine.style.title_semantics import (
    resolve_title_overlay,
    resolve_title_text,
    title_place,
    title_template_rows,
)
from ..layout_edit import bounded
from . import placement

ROW_SCALE_RANGE = (10, TITLE_SCALE_RANGE[1])
_NOT_MOVED = {"align": None, "offset_x": 0, "offset_y": 0}


class TitleRows:
    """One title and where its rows are. Every edit returns a new one and leaves this as it was.

    ``sizes`` are those of the visible rows in the last picture. Until there is
    one, the font sizes tell nearly the same heights.
    """

    def __init__(self, style, title, track, size, sizes=()):
        self.style, self.title, self.track, self.size = style, title, track, size
        self.count = title.text_template.count("\n") + 1
        self.shown = title_template_rows(title, track)
        self.texts = dict(zip(self.shown, resolve_title_text(title, track).split("\n")))
        self._sizes = tuple(sizes)
        self.resolved = resolve_title_overlay(style, title)
        self.groups = title_groups(style, title, self.count)

    def _with(self, title) -> TitleRows:
        return self.follow(self.style, title, self.track, self.size)

    def follow(self, style, title, track, size) -> TitleRows:
        """The same measured rows for a title that was changed since."""
        after = TitleRows(style, title, track, size)
        if size == self.size and self.sized and len(self.shown) == len(after.shown):
            factors = [after.percent(new) / self.percent(old) for old, new in zip(self.shown, after.shown)]
            after._sizes = tuple((width * factor, height * factor)
                                 for (width, height), factor in zip(self._sizes, factors))
        return after

    def measured(self, sizes) -> TitleRows:
        return TitleRows(self.style, self.title, self.track, self.size, sizes)

    @property
    def sized(self) -> bool:
        return len(self._sizes) == len(self.shown)

    # ------------------------------------------------------------------ reading

    def item(self, row):
        return self.title.row_styles.get(row, PLAIN_ROW)

    def percent(self, row) -> float:
        return min(self.title.scale_pct * self.item(row).scale_pct / 100, TITLE_SCALE_RANGE[1])

    def group(self, row):
        return next(group for group in reversed(self.groups) if group.start <= row)

    def visible(self, group) -> list[int]:
        return [row for row in self.shown if group.start <= row < group.stop]

    def whole(self, rows) -> list:
        """The groups whose every visible row is in ``rows``."""
        return [group for group in self.groups if (own := self.visible(group)) and set(own) <= set(rows)]

    def all(self, rows) -> bool:
        return set(self.shown) <= set(rows)

    def one_group(self, rows):
        """The group that ``rows`` are exactly, or ``None``."""
        whole = self.whole(rows)
        return whole[0] if len(whole) == 1 and set(rows) & set(self.shown) <= set(self.visible(whole[0])) else None

    def complete(self, rows) -> set[int]:
        """Blank rows cannot be clicked. They come along with the rows around them."""
        found = set(rows) & set(self.shown)
        for group in self.groups:
            own = self.visible(group)
            picked = [row for row in own if row in found]
            if not picked:
                continue
            every = all(row in found for row in own if self.texts[row].strip())
            found |= {row for row in own if not self.texts[row].strip() and (every or picked[0] < row < picked[-1])}
        return found

    def together(self, rows) -> bool:
        """The rows follow each other, so they can stand on their own."""
        seen = [row for row in self.shown if row in rows]
        return bool(seen) and seen == [row for row in self.shown if seen[0] <= row <= seen[-1]]

    def place(self, row) -> LyricsLayout:
        """A copy of the place of the group with ``row``."""
        start = self.group(row).start
        return deepcopy(self.item(start).place) if start else title_place(self.style, self.title)

    def spot(self, row) -> tuple[str, int, int]:
        """Alignment and displacement of a row from the grid of its group."""
        return title_row_place(self.resolved, self.group(row), row)

    def role(self, row) -> str | None:
        """The role that covers a whole row."""
        labels = self.title.char_role_labels
        return title_row_role(labels[row]) if row < len(labels) else None

    def look(self, row):
        """What a row looks like, in the pixels of its color scheme."""
        return title_row_overlay(self.style, self._base, self.item(row), self.role(row))

    @cached_property
    def _base(self):
        return unscaled_title(self.style, self.title)

    @cached_property
    def heights(self) -> dict[int, float]:
        if self.sized:
            return {row: height for row, (_, height) in zip(self.shown, self._sizes)}
        looks = {row: scaled_title_row(self.title, self.item(row), self.look(row)) for row in self.shown}
        return {row: look.font_size_px + look.stroke_width_px for row, look in looks.items()}

    @cached_property
    def tops(self) -> dict[int, float]:
        """Where the rows begin before they are displaced."""
        groups, start = [], 0
        for group in self.groups:
            rows = self.visible(group)
            if rows:
                anchor = title_group_anchor(self.resolved, group)
                groups.append((start, anchor["anchor"], anchor["offset_y"], anchor["line_gap_px"]))
                start += len(rows)
        return dict(zip(self.shown, title_row_tops(
            groups, [self.heights[row] for row in self.shown], [self.item(row).gap_px for row in self.shown],
            self.size[1])))

    def _origin(self, row) -> tuple[str, float, float]:
        """The point a row hangs from."""
        side, dx, dy = self.spot(row)
        margin = title_group_anchor(self.resolved, self.group(row))["offset_x"]
        x = {"left": margin, "right": self.size[0] - margin}.get(side, self.size[0] / 2)
        return side, x + dx, self.tops[row] + dy

    def frame(self, row) -> QRectF:
        """The box of a measured row that margins and gaps count from. Glyphs may be smaller."""
        side, x, y = self._origin(row)
        width, height = self._sizes[self.shown.index(row)]
        return QRectF(x - {"left": 0, "right": width}.get(side, width / 2), y, width, height)

    def carried(self, before: TitleRows, row: int, ink: QRectF, box: QRectF) -> QRectF:
        """Where a box from a picture of ``before`` is now. ``ink`` is the row in that picture."""
        factor = self.percent(row) / before.percent(row)
        side, x, y = self._origin(row)
        old_side, old_x, old_y = before._origin(row)
        if side != old_side:
            old_x = {"left": ink.left(), "right": ink.right()}.get(side, ink.center().x())
        return QRectF(x + (box.left() - old_x) * factor, y + (box.top() - old_y) * factor,
                      box.width() * factor, box.height() * factor)

    # ------------------------------------------------------------------ groups

    def _put(self, places=(), **changes) -> TitleRows:
        """Give rows a place (or take it away with ``None``) and change ``{row: fields}``."""
        rows = dict(self.title.row_styles)
        for row, place in dict(places).items():
            rows[row] = replace(rows.get(row, PLAIN_ROW), place=place)
        for row, fields in changes.get("rows", {}).items():
            rows[row] = replace(rows.get(row, PLAIN_ROW), **fields)
        return self._with(with_title_rows(self.title, rows))

    def _part(self, group, first, stop) -> LyricsLayout:
        """The place that keeps rows ``first`` to ``stop`` of a group where they are."""
        place = _slots(self.place(group.start), first - group.start, stop - first)
        rows = self.visible(group)
        part = [row for row in rows if first <= row < stop]
        if not part:
            return place
        if place.line_y_position == "bottom":
            if part[-1] != rows[-1]:
                below = self.size[1] - self.tops[part[-1]] - self.heights[part[-1]]
                place = replace(place, line_y_margin_px=bounded(below))
        elif place.line_y_position == "center" and part != rows or part[0] != rows[0]:
            place = replace(place, line_y_position="top", line_y_margin_px=bounded(self.tops[part[0]]))
        return place

    def isolate(self, first, last) -> TitleRows:
        """Rows ``first`` to ``last`` become a group. Nothing moves on the screen."""
        before, after = self.group(first), self.group(last)
        places = {row: None for row in range(first + 1, last + 1) if self.item(row).place is not None}
        if first > before.start:
            places[before.start] = self._part(before, before.start, first)
        places[first] = self._part(before, first, max(last + 1, first + 1) if last < before.stop else before.stop)
        if last + 1 < after.stop:
            places[last + 1] = self._part(after, last + 1, after.stop)
        return self._put(places)._settled(first)

    def _settled(self, row) -> TitleRows:
        """A displacement all rows of a group share belongs to the group."""
        group = self.group(row)
        spots = [self.spot(row) for row in self.visible(group)]
        if not spots:
            return self
        place, clear = self.place(row), {}
        if len({spot[:2] for spot in spots}) == 1:
            align, dx, _ = spots[0]
            place = placement.move(replace(place, line_alignments=[align], line_offsets_x=[]), dx, 0)
            clear |= {"align": None, "offset_x": 0}
        if len({dy for _, _, dy in spots}) == 1:
            place = placement.move(replace(place, line_offsets_y=[]), 0, spots[0][2])
            clear["offset_y"] = 0
        return self._put({group.start: place}, rows={row: clear for row in range(group.start, group.stop)})

    def merge(self, row) -> TitleRows:
        """The group with ``row`` flows on from the group above again."""
        group = self.group(row)
        return self if not group.start else self._put(
            {group.start: None}, rows=dict.fromkeys(range(group.start, group.stop), _NOT_MOVED))

    # ------------------------------------------------------------------ place

    def runs(self, rows):
        """Neighbouring selected rows, one group at a time, and whether that is all of the group."""
        for group in self.groups:
            own = self.visible(group)
            picked = [row for row in own if row in rows]
            if picked and picked == own:
                yield group.start, group.stop - 1, True
                continue
            while picked:
                run = [row for i, row in enumerate(picked) if own.index(row) == own.index(picked[0]) + i]
                yield run[0], run[-1], False
                picked = picked[len(run):]

    def leaves(self, first, last, dy) -> bool:
        """Rows dragged more than their own height out of line become a group."""
        return abs(self.item(first).offset_y + dy) > max(
            self.heights[row] for row in self.shown if first <= row <= last)

    def lifted(self, rows, dy) -> bool:
        return any(not whole and self.leaves(first, last, dy) for first, last, whole in self.runs(rows))

    def move(self, rows, dx, dy, *, middle_x=False, middle_y=False) -> TitleRows:
        """``middle_x`` and ``middle_y``: the rows were dropped on a center line."""
        view = self
        for first, last, whole in list(self.runs(rows)):
            single = sum(first <= row <= last for row in self.shown) == 1
            if whole or self.leaves(first, last, dy):
                if not whole:
                    view = view.isolate(first, last)
                place = placement.settle(placement.move(view.place(first), dx, dy),
                                         middle_x=middle_x, middle_y=middle_y, single_row=single)
                view = view._put({first: place})
                if middle_x and single:
                    view = view._put(rows={first: {"align": None, "offset_x": 0}})
                continue
            changes = {}
            for row in range(first, last + 1):
                item = view.item(row)
                changes[row] = {"offset_y": bounded(item.offset_y + dy),
                                **({"align": "center", "offset_x": 0} if middle_x and single
                                   else {"offset_x": bounded(item.offset_x + dx)})}
            view = view._put(rows=changes)
        return view

    def corner(self, rows, vertical, side) -> TitleRows:
        """Put the rows in one of nine places, away from the rest of the title."""
        picked = [row for row in self.shown if row in rows]
        if not picked:
            return self
        if self.all(rows):
            first, last = 0, self.count - 1
        else:
            first, last = picked[0], picked[-1]
        group = self.one_group(rows)
        if group is not None and not group.start:
            place = placement.set_anchor(self.place(first), vertical, side, self.size)
            return self._put({0: place}, rows=dict.fromkeys(range(group.stop), _NOT_MOVED))
        place = self.place(first)
        if group is None and not self.all(rows) and (
                place.line_y_position, placement.horizontal(place)) == (vertical, side):
            return self._put(rows=dict.fromkeys(range(first, last + 1), _NOT_MOVED))
        x, y = self._margins()
        view = self.isolate(first, last)
        place = replace(placement.set_anchor(view.place(first), vertical, side, self.size),
                        horizontal_margin_px=x, line_y_margin_px=y)
        return view._put({first: place}, rows=dict.fromkeys(range(first, last + 1), _NOT_MOVED))

    def _margins(self) -> tuple[int, int]:
        """A group that is new in its corner is as far from the edges as the first one."""
        place = placement.set_anchor(self.place(0), "top", "left", self.size)
        return place.horizontal_margin_px, place.line_y_margin_px

    def align(self, rows, side) -> TitleRows:
        view = self
        for first, last, whole in list(self.runs(rows)):
            changes = {"align": None if whole else side, "offset_x": 0}
            if whole:
                place = view.place(first)
                x = place.horizontal_margin_px
                fits = 0 <= x <= self.size[0] / 5
                view = view._put({first: replace(
                    place, line_alignments=[side], line_offsets_x=[],
                    horizontal_margin_px=x if fits else placement.safe_margin(self.size[1]))})
            view = view._put(rows=dict.fromkeys(range(first, last + 1), changes))
        return view

    def set_distance(self, rows, axis, value) -> TitleRows:
        """The margin of a whole group, or how far the rows are from where they would be."""
        group = self.one_group(rows)
        if group is None:
            return self._put(rows={row: {f"offset_{axis}": value} for row in rows})
        change = placement.set_distance_x if axis == "x" else placement.set_distance_y
        return self._put({group.start: change(self.place(group.start), value)})

    def distance(self, rows, axis) -> int:
        group = self.one_group(rows)
        if group is None:
            return getattr(self.item(min(rows)), f"offset_{axis}")
        return (placement.distance_x if axis == "x" else placement.distance_y)(self.place(group.start))

    def spaced(self, rows) -> bool:
        """Some of the rows have a row above them in their group."""
        return any(row in rows for group in self.groups for row in self.visible(group)[1:])

    def gaps(self, rows) -> list[int]:
        """The distances to the row above, of the selected rows that have one."""
        found = []
        for group in self.groups:
            for row in self.visible(group)[1:]:
                if row in rows:
                    gap = self.item(row).gap_px
                    found.append(self.place(row).line_gap_px if gap is None else gap)
        return found or [self.place(min(rows)).line_gap_px]

    def set_gap(self, rows, value) -> TitleRows:
        view = self
        for group in self.groups:
            own = self.visible(group)
            if own and set(own) <= set(rows):
                view = view._put({group.start: replace(view.place(group.start), line_gap_px=value)},
                                 rows=dict.fromkeys(range(group.start, group.stop), {"gap_px": None}))
            else:
                view = view._put(rows={row: {"gap_px": value} for row in own[1:] if row in rows})
        return view

    # ------------------------------------------------------------------ size and look

    def scale(self, rows) -> int:
        return self.title.scale_pct if self.all(rows) else self.item(min(rows)).scale_pct

    def scales(self, rows) -> list[int]:
        """The size of the title, or of each of its rows in relation to it."""
        return [self.title.scale_pct] if self.all(rows) else [
            self.item(row).scale_pct for row in self.shown if row in rows]

    def scale_range(self, rows) -> tuple[int, int]:
        return TITLE_SCALE_RANGE if self.all(rows) else ROW_SCALE_RANGE

    def set_scale(self, rows, percent) -> TitleRows:
        if self.all(rows):
            return self._with(replace(self.title, scale_pct=percent))
        return self._put(rows=dict.fromkeys(rows, {"scale_pct": percent}))

    def resize(self, rows, factor) -> TitleRows:
        """Every row keeps its size in relation to the others."""
        if self.all(rows):
            return self.set_scale(rows, _within(self.title.scale_pct * factor, TITLE_SCALE_RANGE))
        return self._put(rows={row: {"scale_pct": _within(self.item(row).scale_pct * factor, ROW_SCALE_RANGE)}
                               for row in rows})

    def spacings(self, rows) -> list[int]:
        return [self.look(row).letter_spacing_px for row in self.shown if row in rows]

    def set_spacing(self, rows, value) -> TitleRows:
        """Rows set to what the title has follow the title again."""
        plain = self._put(rows=dict.fromkeys(rows, {"letter_spacing_px": None}))
        return self._put(rows={row: {"letter_spacing_px": value if plain.look(row).letter_spacing_px != value else None}
                               for row in rows})

    def virtual(self, rows) -> LyricsLayout:
        """The margins the rows have in common, for snapping them to other margins."""
        group = self.one_group(rows)
        picked = [row for row in self.shown if row in rows]
        margins = set()
        for row in picked:
            place = replace(self.place(row), line_alignments=[self.spot(row)[0]], line_offsets_x=[])
            margins.add((self.spot(row)[0], placement.move(place, self.spot(row)[1], 0).horizontal_margin_px))
        side, margin = margins.pop() if len(margins) == 1 else (None, 0)
        place = self.place(picked[0])
        return replace(
            place, line_alignments=[side] if side else ["left", "right"], line_offsets_x=[], line_offsets_y=[],
            horizontal_margin_px=margin, line_y_position=place.line_y_position if group is not None else "center")


def _within(value, limits) -> int:
    return min(max(round(value), limits[0]), limits[1])


def _slots(place: LyricsLayout, skip: int, count: int) -> LyricsLayout:
    """Alignments and offsets of the rows from ``skip`` on. The last slot stands for all further rows."""
    sides = list(place.line_alignments) or ["left"]
    pick = [min(skip + i, len(sides) - 1) for i in range(max(count, 1))]
    x, y = (list(values) + [0] * len(sides) for values in (place.line_offsets_x, place.line_offsets_y))
    slots = [(sides[i], x[i], y[i]) for i in pick]
    while len(slots) > 1 and slots[-1] == slots[-2]:
        slots.pop()
    sides, x, y = (list(values) for values in zip(*slots, strict=True))
    return replace(place, line_alignments=sides, line_offsets_x=x if any(x) else [], line_offsets_y=y if any(y) else [])


__all__ = ["ROW_SCALE_RANGE", "TitleRows"]
