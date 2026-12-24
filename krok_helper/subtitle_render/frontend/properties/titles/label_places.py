"""Places for the numbers on the title canvas: never on each other, and off the text if there is room."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations

from PyQt6.QtCore import QPointF, QRectF

from ..distance_labels import kept_inside

_APART = 24  # From the middle of one number to the middle of the next, where they had to make way.
_ON_TEXT, _LATER_CHOICE = 60, 3  # What counts as badly as moving a number this many pixels.


@dataclass(frozen=True)
class Places:
    boxes: list[QRectF]
    cost: float


def _touching(box: QRectF, others) -> bool:
    return any(box.intersects(other) for other in others)


def _column(boxes: list[QRectF], area: QRectF) -> list[QRectF]:
    """Numbers one below the other, each as close as possible to where it wants to be."""
    order = sorted(range(len(boxes)), key=lambda i: boxes[i].center().y())
    half = boxes[0].height() / 2 + 2
    low, high = area.top() + half, area.bottom() - half
    step = min(_APART, (high - low) / max(len(boxes) - 1, 1))
    # Neighbours that would come too close move as one block, by the same amount in both directions.
    blocks: list[list[float]] = []
    for place, i in enumerate(order):
        blocks.append([boxes[i].center().y() - place * step, 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            (first, count), (second, more) = blocks[-2:]
            blocks[-2:] = [[(first * count + second * more) / (count + more), count + more]]
    tops = [value for value, count in blocks for _ in range(count)]
    limit = high - (len(boxes) - 1) * step
    settled = [QRectF(box) for box in boxes]
    for place, i in enumerate(order):
        settled[i].moveCenter(QPointF(boxes[i].center().x(), min(max(tops[place], low), limit) + place * step))
    return settled


def apart(boxes: list[QRectF], area: QRectF) -> list[QRectF]:
    """The same boxes, moved up or down until none lies on another."""
    settled, groups = list(boxes), [[i] for i in range(len(boxes))]
    while True:
        pair = next(((a, b) for a, b in combinations(groups, 2)
                     if any(_touching(settled[i].adjusted(0, -1, 0, 1), (settled[j] for j in b)) for i in a)), None)
        if pair is None:
            return settled
        together = pair[0] + pair[1]
        groups = [group for group in groups if group not in pair] + [together]
        for i, box in zip(together, _column([boxes[i] for i in together], area), strict=True):
            settled[i] = box


def arrange(choices, texts, area: QRectF) -> Places:
    """``choices`` holds the size of every number and where its middle may go, best place first."""
    wanted, cost = [], 0.
    for size, centers in choices:
        options = []
        for center in centers:
            box = QRectF(size)
            box.moveCenter(center)
            options.append(kept_inside(box, area))
        readable = [box for box in options if not _touching(box, texts)] or options
        box = next((box for box in readable if not _touching(box, wanted)), readable[0])
        cost += _LATER_CHOICE * options.index(box)
        wanted.append(box)
    boxes = apart(wanted, area)
    for before, after in zip(wanted, boxes, strict=True):
        cost += abs(after.center().y() - before.center().y()) + _ON_TEXT * _touching(after, texts)
    return Places(boxes, cost)


__all__ = ["Places", "apart", "arrange"]
