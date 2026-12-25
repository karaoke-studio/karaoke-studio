"""One title in large, row by row. Rows are picked with the mouse and dragged together."""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, QSizeF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QPen
from PyQt6.QtWidgets import QSizePolicy

from krok_helper.qt_cursor import move_cursor

from ...widgets.theme import palette
from ..distance_labels import DistanceEditor, label_box, paint_label
from ..text import t
from . import placement
from .canvas import _HANDLE, SNAP, TitlePicture
from .label_places import arrange
from .measures import Measure, changed, measures

_MARK = 12  # From the end of a row to the mark of its gap, clear of the size handle.
_ARROWS = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0), Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}


def _union(boxes) -> QRectF:
    found = QRectF()
    for box in boxes:
        found = found.united(box)
    return found


def _corner(box: QRectF, at: tuple[int, int]) -> QPointF:
    """A corner of the box, or the middle of its width or height where ``at`` has 0."""
    return QPointF(box.center().x() + at[0] * box.width() / 2, box.center().y() + at[1] * box.height() / 2)


def _nearest(start: QPointF, end: QPointF, point: QPointF) -> QPointF:
    """The point of a level or upright line that is next to ``point``."""
    return QPointF(min(max(point.x(), min(start.x(), end.x())), max(start.x(), end.x())),
                   min(max(point.y(), min(start.y(), end.y())), max(start.y(), end.y())))


class TitleRowCanvas(TitlePicture):
    picked = pyqtSignal(object)  # The rows that are selected now.
    titlePicked = pyqtSignal(int)
    drafted = pyqtSignal(object)  # ``TitleRows`` while the mouse moves.
    edited = pyqtSignal(object)  # ``TitleRows`` after a gesture.
    textRequested = pyqtSignal(int)

    def __init__(self, size, parent=None):
        super().__init__(size, parent)
        self.view = self.drawn = None  # The rows as they are, and as they were in the picture.
        self.rows: set[int] = set()
        self.others = []  # (index, sprite, layout) of the other titles in drawing order.
        self.current = -1
        self.guides = self.snap = True
        self._draft = None
        self._band = None
        self._hover = None
        self.room = (62, 26)  # A number that does not fit between a row and the edge goes outside.
        self._labels: list[tuple[Measure, QRectF]] = []  # As they were painted.
        self._way = None  # The groups with gaps at the other end, and whether the size gives way to the distances.
        self._typed: Measure | None = None
        self.number = DistanceEditor(self)
        self.number.editingFinished.connect(self._finish_number)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(220)

    # ------------------------------------------------------------------ data

    def show_rows(self, view, rows, *, current, faint):
        if self._drag is not None and view.title != self._drag["view"].title:
            self.cancel_drag()
        if current != self.current or view.size != self.output:
            self.drawn, self.sprites, self.others = None, {}, []
            self.number.hide()
        self.view, self.rows, self.current, self.faint, self.output = view, set(rows), current, faint, view.size
        self.update()

    def set_picture(self, drawn, sprites, others):
        self.drawn, self.sprites, self.others = drawn, sprites, others
        self.update()

    # ------------------------------------------------------------------ geometry

    def _carried(self, row, area=False) -> QRectF | None:
        """The row where it belongs now, although the picture may be older."""
        sprite, view = self.sprites.get(row), self._draft or self.view
        if sprite is None or row not in view.shown or row not in self.drawn.shown:
            return None
        return view.carried(self.drawn, row, sprite.ink, sprite.area if area else sprite.ink)

    def inks(self, rows=None) -> dict[int, QRectF]:
        found = {row: self._carried(row) for row in self.sprites if rows is None or row in rows}
        return {row: ink for row, ink in found.items() if ink is not None}

    def _held(self, view) -> tuple[int, int]:
        """The edges the selected rows hang from: -1 for left and top, 1 for right and bottom, 0 for the middle."""
        rows = [row for row in view.shown if row in self.rows]
        sides = {view.spot(row)[0] for row in rows}
        side = sides.pop() if len(sides) == 1 else "center"
        return ({"left": -1, "right": 1}.get(side, 0),
                {"top": -1, "bottom": 1}.get(view.place(rows[0]).line_y_position, 0))

    def _corners(self) -> dict[tuple[int, int], QPointF]:
        """Handles for the size. The first one is where the rows grow without a change of their margins."""
        ink = _union(self.inks(self.rows).values())
        if ink.isEmpty():
            return {}
        box, screen = self._to_screen(ink).adjusted(-3, -3, 3, 3), self.screen()[0]
        held = self._held(self._draft or self.view)
        x, y = (-side or 1 for side in held)
        # Text may go on outside the picture. Its handles stay at the edge.
        return {corner: QPointF(min(max(_corner(box, corner).x(), screen.left()), screen.right()),
                                min(max(_corner(box, corner).y(), screen.top()), screen.bottom()))
                for corner in ((x, y), (x, -y), (-x, y), (-x, -y))}

    def _handle(self) -> QPointF | None:
        return next(iter(self._corners().values()), None)

    def _hit(self, point: QPointF):
        """A corner, a number or a row."""
        corners = self._corners()
        if corners:
            box = self._to_screen(_union(self.inks(self.rows).values()))
            # The middle of a small row is still there to move it.
            reach = min(12, .3 * min(box.width(), box.height())) if box.contains(point) else 12
            near = min(corners, key=lambda corner: (point - corners[corner]).manhattanLength())
            if (point - corners[near]).manhattanLength() <= max(reach, 5):
                return near
        for measure, box in reversed(self._labels):
            if box.contains(point):
                return measure
        inks = self.inks()
        for row in (*(row for row in inks if row in self.rows), *reversed([row for row in inks if row not in self.rows])):
            if self._to_screen(inks[row]).adjusted(-5, -4, 5, 4).contains(point):
                return row
        return None

    def _other(self, point: QPointF) -> int | None:
        return next((index for index, sprite, _ in reversed(self.others)
                     if sprite is not None and self._to_screen(sprite.ink).contains(point)), None)

    # ------------------------------------------------------------------ painting

    def _paint_titles(self, painter):
        for index, sprite, _ in self.others:
            if index < self.current and sprite is not None:
                painter.drawImage(self._to_screen(sprite.area), sprite.image)
        painter.setOpacity(.4 if self.faint else 1)
        for row, sprite in self.sprites.items():
            area = self._carried(row, area=True)
            if area is not None:
                painter.drawImage(self._to_screen(area), sprite.image)
        painter.setOpacity(1)
        for index, sprite, _ in self.others:
            if index > self.current and sprite is not None:
                painter.drawImage(self._to_screen(sprite.area), sprite.image)

    def _paint_guides(self, painter, p, rect, scale):
        if self.guides:
            self._paint_margins(painter, rect, scale)
            middle = rect.center()
            painter.drawLine(QPointF(middle.x(), rect.top()), QPointF(middle.x(), rect.bottom()))
            painter.drawLine(QPointF(rect.left(), middle.y()), QPointF(rect.right(), middle.y()))
            view = self._draft or self.view
            if view is not None and len(view.groups) > 1:
                painter.setPen(QPen(QColor(255, 255, 255, 130), 1, Qt.PenStyle.DotLine))
                for group in view.groups:
                    box = _union(self.inks(range(group.start, group.stop)).values())
                    if not box.isEmpty():
                        painter.drawRect(self._to_screen(box).adjusted(-7, -7, 7, 7))
        super()._paint_guides(painter, p, rect, scale)

    def _paint_frame(self, painter, p):
        if self.view is None:
            return
        view = self._draft or self.view
        band = self._band is not None and self._drag is not None
        rows = self._drag["found"] if band else self.rows
        inks = self.inks(rows)
        boxes = [box for first, last, _ in view.runs(rows)
                 if not (box := _union(ink for row, ink in inks.items() if first <= row <= last)).isEmpty()]
        for box in boxes:
            self._paint_box(painter, p, self._to_screen(box).adjusted(-3, -3, 3, 3))
        if len(boxes) > 1 and not band:
            painter.setPen(QPen(QColor(p.accent_primary), 1, Qt.PenStyle.DashLine))
            painter.drawRect(self._to_screen(_union(boxes)).adjusted(-3, -3, 3, 3))
        if self._hover in self.sprites and self._hover not in rows and self._drag is None:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(p.accent_primary), 1, Qt.PenStyle.DashLine))
            painter.drawRect(self._to_screen(self._carried(self._hover)).adjusted(-3, -3, 3, 3))
        if band:
            fill = QColor(p.accent_primary)
            fill.setAlpha(40)
            painter.setBrush(fill)
            painter.setPen(QPen(QColor(p.accent_primary), 1))
            painter.drawRect(self._band)
            return
        if self._draft is not None and self._drag["label"]:
            self._paint_label(painter, self._to_screen(_union(inks.values())).adjusted(-3, -3, 3, 3), self._drag["label"])

    def _paint_measures(self, painter, rect, scale):
        self._labels = []
        view = self._draft or self.view
        if self._band is None and view is not None:
            corners = self._corners()
            height = self._to_screen(_union(self.inks(self.rows).values())).height()
            for handle in corners.values():
                self._paint_handle(painter, palette(), handle, min(_HANDLE, max(3, height / 6)))
        if not self.guides or view is None or not self.sprites or self._band is not None:
            return
        painter.setFont(self._font(12))
        handle = self._handle()
        found = [measure for measure in measures(view, self.rows) if measure.kind != "size" or handle is not None]
        ends = [None if measure.start is None else tuple(
            self._to_screen(QRectF(at, QSizeF())).topLeft() for at in (measure.start, measure.end)) for measure in found]
        boxes = self._places(view, found, [label_box(painter, QPointF(), measure.text) for measure in found],
                             ends, handle, rect)
        for measure, points, box in zip(found, ends, boxes, strict=True):
            self._labels.append((measure, box))
            if measure.kind == "gap":
                painter.setPen(QPen(measure.color, 1))
                self._paint_gap(painter, *points, box, measure.value * scale / 2)
            elif measure.kind != "size":
                painter.setPen(QPen(measure.color, 1, Qt.PenStyle.SolidLine if measure.own else Qt.PenStyle.DotLine))
                painter.drawLine(*points)
                near = _nearest(*points, box.center())
                if not box.contains(near):
                    painter.drawLine(near, box.center())
        for measure, box in self._labels:
            paint_label(painter, box, measure.text, measure.color)

    @staticmethod
    def _paint_gap(painter, start, end, box, half):
        """A small mark at the ends of two rows, as high as the space between them."""
        right = box.center().x() > (start.x() + end.x()) / 2
        # The text may go on outside the picture. The mark stays beside the number.
        x = min(end.x() + _MARK, box.left() - 8) if right else max(start.x() - _MARK, box.right() + 8)
        x, y, top, bottom = (round(value) + .5 for value in (x, start.y(), start.y() - half, start.y() + half))  # Sharp.
        level = y if abs(box.center().y() - y) < 2 else box.center().y()
        painter.drawLine(QPointF(x, y), QPointF(box.left() if right else box.right(), level))
        painter.drawLine(QPointF(x, top), QPointF(x, bottom))
        for y in (top, bottom):
            painter.drawLine(QPointF(x - 4, y), QPointF(x + 4, y))

    def _places(self, view, found, sizes, ends, handle, rect) -> list[QRectF]:
        """Boxes for all numbers. Where it is crowded, gaps go to the other end of their rows."""
        inks = (*self.inks().values(), *(sprite.ink for _, sprite, _ in self.others if sprite is not None))
        texts = [self._to_screen(ink).intersected(rect).adjusted(2, 2, -2, -2) for ink in inks]
        texts += [QRectF(at.x() - _HANDLE, at.y() - _HANDLE, 2 * _HANDLE, 2 * _HANDLE) for at in self._corners().values()]
        area = QRectF(self.rect())
        groups = [view.group(min(measure.rows)).start if measure.kind == "gap" else None for measure in found]

        def arranged(turned, size_last):
            order = sorted(range(len(found)), key=lambda i: size_last and found[i].kind == "size")
            places = arrange([(sizes[i], self._centers(
                view, found[i], sizes[i], ends[i], handle, rect, groups[i] in turned)) for i in order], texts, area)
            boxes = dict(zip(order, places.boxes))
            return places.cost, [boxes[i] for i in range(len(found))]

        def better(ways):
            # A small gain is not worth numbers that change places.
            return min(ways, key=lambda way: arranged(*way)[0] + 8 * (len(way[0]) + way[1]))

        if self._drag is None or self._way is None:  # They keep their side while the mouse moves.
            way = (frozenset(), False)
            if arranged(*way)[0] > 8:
                for group in dict.fromkeys(group for group in groups if group is not None):
                    way = better([way, (way[0], True), (way[0] | {group}, False), (way[0] | {group}, True)])
                way = better([way, (way[0], not way[1])])
            self._way = way
        return arranged(*self._way)[1]

    def _centers(self, view, measure, size, ends, handle, rect, turned) -> list[QPointF]:
        """Where a number may go, best place first."""
        width, height = size.width(), size.height()
        if measure.kind == "size":
            middle = self._to_screen(_union(self.inks(self.rows).values())).center()
            x, y = (1 if handle.x() > middle.x() else -1), (1 if handle.y() > middle.y() else -1)
            aside, half = _MARK + 2 + width / 2, height / 2
            return [handle + QPointF(x * dx, y * dy) for dx, dy in (
                (aside, -half - 8), (aside, 0), (aside, half + 4), (aside, half + 12),
                (0, half + _MARK), (-aside, half + _MARK))]
        start, end = ends
        if measure.kind == "gap":
            away = _MARK + 6 + width / 2
            if (view.spot(min(measure.rows))[0] == "right") != turned:
                return [QPointF(max(start.x(), rect.left()) - away, start.y())]
            return [QPointF(min(end.x(), rect.right()) + away, start.y())]
        along = QPointF(0, height + 4) if measure.upright else QPointF(width + 8, 0)
        if measure.kind in ("right", "bottom"):
            along = -along
        if measure.value * self.screen()[1] < along.manhattanLength():
            return [start - along / 2]
        return [(start + end) / 2, start + along / 2, end - along * .75, start - along / 2]

    # ------------------------------------------------------------------ numbers

    def _finish_number(self):
        if self.number.isHidden() or self._typed is None:
            return
        self.number.hide()
        self.setFocus()
        if self.number.changed:
            self.view = changed(self.view, self._typed, self.number.value())
            self.edited.emit(self.view)
        self.update()

    # ------------------------------------------------------------------ mouse

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self.view is None:
            return
        point, modifiers = event.position(), event.modifiers()
        hit = self._hit(point)
        if isinstance(hit, Measure) and hit.kind == "size":
            hit = next(iter(self._corners()))  # Its number is dragged like the handle beside it.
        toggle = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        extend = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        if hit is None:
            other = None if toggle or extend else self._other(point)
            if other is not None:
                self.titlePicked.emit(other)
                return
            self._band = QRectF(point, point)
            self._drag = {"kind": "band", "start": point, "view": self.view, "found": set(),
                          "base": set(self.rows) if toggle or extend else set()}
            return
        if isinstance(hit, Measure):
            kind = "gap" if hit.kind == "gap" else "move"
            self._drag = {"kind": kind, "start": point, "view": self.view, "rows": set(hit.rows), "measure": hit,
                          "ink": _union(self.inks(hit.rows).values()), "single": None, "label": ""}
            return
        single = None
        if isinstance(hit, int):
            if toggle:
                rows = self.rows ^ {hit}
                self.picked.emit(rows or {hit})
                return
            if extend:
                start = min(self.rows, key=lambda row: abs(row - hit), default=hit)
                self.picked.emit(self.rows | set(range(min(start, hit), max(start, hit) + 1)))
                return
            if hit not in self.rows:
                self.picked.emit({hit})
            elif len(self.rows) > 1:
                single = hit  # A click without a drag picks this one row.
        ink = _union(self.inks(self.rows).values())
        self._drag = {"kind": "move" if isinstance(hit, int) else "size", "corner": hit, "start": point, "view": self.view,
                      "rows": set(self.rows), "measure": None, "ink": ink, "single": single, "label": ""}

    def mouseMoveEvent(self, event):  # noqa: N802
        point = event.position()
        if self._drag is None:
            hit = self._hit(point) if self.view is not None else None
            if isinstance(hit, Measure) and hit.kind == "size":
                hit = next(iter(self._corners()))
            if isinstance(hit, tuple):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor if hit[0] == hit[1] else Qt.CursorShape.SizeBDiagCursor)
            elif isinstance(hit, Measure):
                self.setCursor(Qt.CursorShape.SizeVerCursor if hit.upright else Qt.CursorShape.SizeHorCursor)
            else:
                over = hit is not None or self.view is not None and self._other(point) is not None
                self.setCursor(Qt.CursorShape.ArrowCursor if not over else
                               move_cursor() if hit in self.rows else Qt.CursorShape.PointingHandCursor)
            hover = hit if isinstance(hit, int) else None
            if hover != self._hover:
                self._hover = hover
                self.update()
            return
        drag = self._drag
        if drag["kind"] == "band":
            self._band = QRectF(drag["start"], point).normalized()
            drag["found"] = drag["base"] | {row for row, ink in self.inks().items()
                                            if self._to_screen(ink).intersects(self._band)}
        elif self._draft is not None or (point - drag["start"]).manhattanLength() >= 3:
            {"size": self._resize, "gap": self._spread, "move": self._move}[drag["kind"]](point, event.modifiers())
            self.drafted.emit(self._draft)
        self.update()

    def _resize(self, point, _modifiers):
        drag = self._drag
        view, ink, corner = drag["view"], drag["ink"], drag["corner"]
        # The opposite corner stays, or the middle of rows that are centered.
        held = self._held(view)
        keep = tuple(-way if side else 0 for way, side in zip(corner, held))
        start = self._to_screen(QRectF(_corner(ink, corner), QSizeF())).topLeft()
        factor = max(self._size_factor(start + point - drag["start"], start, _corner(ink, keep)), 0)
        self._draft = view.resize(self.rows, factor)
        if view.one_group(self.rows) is not None:
            # At the edge they hang from, the margin makes up for it. Rows inside a group stay in line.
            gone = _corner(ink, keep) - _corner(_union(self.inks(self.rows).values()), keep)
            dx, dy = (round(way) if side == at else 0 for way, side, at in zip((gone.x(), gone.y()), corner, held))
            if dx or dy:
                self._draft = self._draft.move(self.rows, dx, dy)
        sizes = set(self._draft.scales(self.rows))
        if len(sizes) > 1:
            drag["label"] = f"× {factor:.2f}"
        else:  # The number at the handle follows the mouse.
            drag["label"] = "" if self.guides else f"{sizes.pop()} %"

    def _spread(self, point, _modifiers):
        drag = self._drag
        view, measure = drag["view"], drag["measure"]
        delta = round((point.y() - drag["start"].y()) / self.screen()[1])
        if view.place(min(measure.rows)).line_y_position == "bottom":
            delta = -delta  # The rows above move.
        self._draft = changed(view, measure, round(measure.value) + delta)

    def _move(self, point, modifiers):
        drag = self._drag
        view, ink, rows, measure = drag["view"], drag["ink"], drag["rows"], drag["measure"]
        width, height = self.output
        dx, dy = self._limited(point - drag["start"], ink, modifiers)
        if measure is not None:
            dx, dy = (0, dy) if measure.upright else (dx, 0)
        self._guides = (None, None)
        if self.snap and not modifiers & Qt.KeyboardModifier.AltModifier:
            self._draft, draft = None, self._draft
            others = [(box, view.virtual({row})) for row, box in self.inks().items() if row not in rows]
            self._draft = draft
            others += [(sprite.ink, layout) for _, sprite, layout in self.others if sprite is not None]
            x, y, guide_x, guide_y = placement.snap(ink, view.virtual(rows), dx, dy, self.output, others,
                                                    SNAP / self.screen()[1])
            if measure is None or not measure.upright:
                dx, self._guides = x, (guide_x, None)
            if measure is None or measure.upright:
                dy, self._guides = y, (self._guides[0], guide_y)
        dx, dy = round(dx), round(dy)
        self._draft = view.move(
            rows, dx, dy,
            middle_x=self._guides[0] == width / 2 and round(ink.center().x() + dx) == round(width / 2),
            middle_y=self._guides[1] == height / 2 and round(ink.center().y() + dy) == round(height / 2))
        lifted = view.lifted(rows, dy)
        if self.guides:  # The numbers on the picture follow the mouse.
            drag["label"] = str(t("单独成组")) if lifted else ""
            return
        if len(self._draft.whole(rows)) > 1:
            x, y = dx, dy
        else:
            x, y = (self._draft.distance(rows, axis) for axis in "xy")
        drag["label"] = str(t("左右 {x} px · 上下 {y} px · 单独成组" if lifted else "左右 {x} px · 上下 {y} px", x=x, y=y))

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self._drag is None or event.button() != Qt.MouseButton.LeftButton:
            return
        drag, draft = self._drag, self._draft
        self._stop()
        if drag["kind"] == "band":
            self.picked.emit(drag["found"] or set(self.view.shown))
        elif draft is not None:
            self.view = draft  # Stays where it was dropped until the project answers.
            self.edited.emit(draft)
        elif drag["single"] is not None:
            self.picked.emit({drag["single"]})
        self.update()

    def _stop(self):
        self._drag = self._draft = self._band = None
        self._guides = (None, None)

    def cancel_drag(self):
        if self._drag is None:
            return
        moved = self._draft is not None
        self._stop()
        if moved:
            self.drafted.emit(self.view)
        self.update()

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        hit = self._hit(event.position()) if self.view is not None else None
        if isinstance(hit, Measure):
            self.cancel_drag()
            self._typed = hit
            box = next(box for measure, box in self._labels if measure is hit)
            limits = {"limits": self.view.scale_range(hit.rows)} if hit.kind == "size" else {}
            self.number.open_at(box, hit.value, hit.unit, **limits)
        elif isinstance(hit, int):
            self.cancel_drag()
            self.textRequested.emit(hit)

    def leaveEvent(self, event):  # noqa: N802
        self._hover = None
        self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key.Key_Escape and not self.number.isHidden():
            self.number.hide()  # Drops the number: only a visible editor applies it.
            self.setFocus()
        elif event.key() == Qt.Key.Key_Escape and self._drag is not None:
            self.cancel_drag()
        elif self.view is None or self._drag is not None:
            super().keyPressEvent(event)
        elif event.matches(QKeySequence.StandardKey.SelectAll):
            self.picked.emit(set(self.view.shown))
        elif event.key() in _ARROWS and self.rows:
            step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            dx, dy = (value * step for value in _ARROWS[event.key()])
            self.view = self.view.move(self.rows, dx, dy)
            self.edited.emit(self.view)
        else:
            super().keyPressEvent(event)


__all__ = ["TitleRowCanvas"]
