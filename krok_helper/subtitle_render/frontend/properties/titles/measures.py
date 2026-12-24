"""Size, row gaps and the way to the edges of the picture, as the title editor writes them on its canvas."""
from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QPointF, QRectF

from ..distance_labels import AMBER, CYAN, WHITE, label_text
from ..layout_edit import bounded
from . import placement
from .rows import TitleRows

_STEPS = {"left": (1, 0), "right": (-1, 0), "top": (0, 1), "bottom": (0, -1)}


@dataclass(frozen=True)
class Measure:
    """One number. Changing it moves ``rows``, or changes their size or the gap above them."""

    kind: str  # "size", "gap", or the edge of the picture it is measured from.
    rows: frozenset[int]
    value: float | None  # ``None`` while the rows differ.
    own: bool  # The settings hold this number. Others follow from them.
    start: QPointF | None = None  # At the edge of the picture, or in the middle of a gap at the left end of its rows.
    end: QPointF | None = None

    @property
    def upright(self) -> bool:
        return self.kind not in ("left", "right")

    @property
    def unit(self) -> str:
        return " %" if self.kind == "size" else " px"

    @property
    def text(self) -> str:
        return label_text(self.value, self.unit)

    @property
    def color(self):
        return AMBER if self.value is not None and self.value < 0 else CYAN if self.own else WHITE


def measures(view: TitleRows, rows) -> list[Measure]:
    """What is worth knowing about the selected rows: gaps, their size, then the edges."""
    sizes = set(view.scales(rows))
    size = Measure("size", frozenset(rows), sizes.pop() if len(sizes) == 1 else None, True)
    if not view.sized:
        return [size]
    runs = list(view.runs(rows))
    gaps, edges = [], []
    for first, last, whole in runs:
        own = view.visible(view.group(first))
        run = [row for row in own if first <= row <= last]
        gaps += _gaps(view, own, run, whole)
        sides = _anchors(view, first) if whole else {}
        if len(runs) == 1:
            # Inside a group the next row is nearer than the edge.
            sides = {side: sides.get(side, False) for side in _STEPS
                     if not (side == "top" and run[0] != own[0] or side == "bottom" and run[-1] != own[-1])}
        edges += [_edge(view, run, side, of_place) for side, of_place in sides.items()]
    return [*gaps, size, *edges]


def _gaps(view, own, run, whole):
    above = dict(zip(own[1:], own))
    inner = [row for row in run if row in above]

    def strip(row) -> QRectF:
        upper, lower = view.frame(above[row]), view.frame(row)
        left, right = min(upper.left(), lower.left()), max(upper.right(), lower.right())
        return QRectF(left, upper.bottom(), right - left, lower.top() - upper.bottom())

    def gap(row, over) -> Measure:
        free = strip(row)
        middle = free.center().y()
        return Measure("gap", frozenset(over), free.height(), round(free.height()) == view.gaps({row})[0],
                       QPointF(free.left(), middle), QPointF(free.right(), middle))

    # One number for all rows as long as they have the same gap.
    if len({(view.gaps({row})[0], round(strip(row).height())) for row in inner}) == 1:
        found = [gap(inner[0], own if whole else inner)]
    else:
        found = [gap(row, [row]) for row in inner]
    after = own.index(run[-1]) + 1
    return found + ([gap(own[after], [own[after]])] if after < len(own) else [])


def _anchors(view, first) -> dict[str, bool]:
    """The edges that the margins of a group are measured from."""
    place = view.place(first)
    return {side: True for side in (placement.horizontal(place), place.line_y_position) if side in _STEPS}


def _edge(view, run, side, of_place) -> Measure:
    width, height = view.size
    frames = [view.frame(row) for row in run]
    middle = len(frames) / 2 - .5
    if side in ("left", "right"):
        # Starts at the row that comes closest, so the line ends at its text.
        near = min(range(len(frames)), key=lambda i: (
            round(frames[i].left() if side == "left" else -frames[i].right()), abs(i - middle)))
        frame, y = frames[near], frames[near].center().y()
        start, x = (0, frame.left()) if side == "left" else (width, frame.right())
        return Measure(side, frozenset(run), abs(x - start) if 0 <= x <= width else -abs(x - start), of_place,
                       QPointF(start, y), QPointF(x, y))
    frame = frames[0] if side == "top" else frames[-1]
    start, y = (0, frame.top()) if side == "top" else (height, frame.bottom())
    return Measure(side, frozenset(run), y if side == "top" else height - y, of_place,
                   QPointF(frame.center().x(), start), QPointF(frame.center().x(), y))


def changed(view: TitleRows, measure: Measure, value: int) -> TitleRows:
    """``measure`` has another value."""
    if measure.kind == "size":
        return view.set_scale(measure.rows, value)
    delta = value - round(measure.value)
    if measure.kind == "gap":
        return view.set_gap(measure.rows, bounded(view.gaps(measure.rows)[0] + delta))
    dx, dy = _STEPS[measure.kind]
    return view.move(measure.rows, dx * delta, dy * delta)


__all__ = ["Measure", "changed", "measures"]
