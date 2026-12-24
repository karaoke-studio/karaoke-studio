"""One title in large, row by row. Rows are picked with the mouse and dragged together."""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QPen
from PyQt6.QtWidgets import QSizePolicy

from ..text import t
from . import placement
from .canvas import SNAP, TitlePicture

_ARROWS = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0), Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}


def _union(boxes) -> QRectF:
    found = QRectF()
    for box in boxes:
        found = found.united(box)
    return found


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
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(220)

    # ------------------------------------------------------------------ data

    def show_rows(self, view, rows, *, current, faint):
        if self._drag is not None and view.title != self._drag["view"].title:
            self.cancel_drag()
        if current != self.current or view.size != self.output:
            self.drawn, self.sprites, self.others = None, {}, []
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

    def _fixed_point(self, view, ink: QRectF) -> QPointF:
        """The point that stays in place when the size of the selected rows changes."""
        rows = [row for row in view.shown if row in self.rows]
        sides = {view.spot(row)[0] for row in rows}
        side = sides.pop() if len(sides) == 1 else "center"
        x = {"left": ink.left(), "right": ink.right()}.get(side, ink.center().x())
        y = {"top": ink.top(), "bottom": ink.bottom()}.get(view.place(rows[0]).line_y_position, ink.center().y())
        return QPointF(x, y)

    def _handle(self) -> QPointF | None:
        ink = _union(self.inks(self.rows).values())
        view = self._draft or self.view
        return None if ink.isEmpty() else self._corner_away_from(self._fixed_point(view, ink), ink)

    def _hit(self, point: QPointF):
        handle = self._handle()
        if handle is not None and (point - handle).manhattanLength() <= 12:
            return "size"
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
        handle = self._handle()
        if handle is None:
            return
        self._paint_handle(painter, p, handle)
        if self._draft is not None:
            self._paint_label(painter, self._to_screen(_union(inks.values())).adjusted(-3, -3, 3, 3), self._drag["label"])

    # ------------------------------------------------------------------ mouse

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self.view is None:
            return
        point, modifiers = event.position(), event.modifiers()
        hit = self._hit(point)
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
        single = None
        if hit != "size":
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
        self._drag = {"kind": "size" if hit == "size" else "move", "start": point, "view": self.view,
                      "ink": ink, "single": single, "label": ""}

    def mouseMoveEvent(self, event):  # noqa: N802
        point = event.position()
        if self._drag is None:
            hit = self._hit(point) if self.view is not None else None
            if hit == "size":
                self.setCursor(self._size_cursor(self._handle(), _union(self.inks(self.rows).values())))
            else:
                over = hit is not None or self.view is not None and self._other(point) is not None
                self.setCursor(Qt.CursorShape.ArrowCursor if not over else
                               Qt.CursorShape.SizeAllCursor if hit in self.rows else Qt.CursorShape.PointingHandCursor)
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
            (self._resize if drag["kind"] == "size" else self._move)(point, event.modifiers())
            self.drafted.emit(self._draft)
        self.update()

    def _resize(self, point, _modifiers):
        drag = self._drag
        view = drag["view"]
        factor = max(self._size_factor(point, drag["start"], self._fixed_point(view, drag["ink"])), 0)
        self._draft = view.resize(self.rows, factor)
        sizes = {self._draft.scale({row}) for row in self.rows} if not view.all(self.rows) else {self._draft.title.scale_pct}
        drag["label"] = f"{sizes.pop()}%" if len(sizes) == 1 else f"× {factor:.2f}"

    def _move(self, point, modifiers):
        drag = self._drag
        view, ink = drag["view"], drag["ink"]
        width, height = self.output
        dx, dy = self._limited(point - drag["start"], ink, modifiers)
        self._guides = (None, None)
        if self.snap and not modifiers & Qt.KeyboardModifier.AltModifier:
            self._draft, draft = None, self._draft
            others = [(box, view.virtual({row})) for row, box in self.inks().items() if row not in self.rows]
            self._draft = draft
            others += [(sprite.ink, layout) for _, sprite, layout in self.others if sprite is not None]
            dx, dy, *guides = placement.snap(ink, view.virtual(self.rows), dx, dy, self.output, others,
                                             SNAP / self.screen()[1])
            self._guides = tuple(guides)
        dx, dy = round(dx), round(dy)
        self._draft = view.move(
            self.rows, dx, dy,
            middle_x=self._guides[0] == width / 2 and round(ink.center().x() + dx) == round(width / 2),
            middle_y=self._guides[1] == height / 2 and round(ink.center().y() + dy) == round(height / 2))
        if len(self._draft.whole(self.rows)) > 1:
            x, y = dx, dy
        else:
            x, y = (self._draft.distance(self.rows, axis) for axis in "xy")
        text = "左右 {x} px · 上下 {y} px"
        if view.lifted(self.rows, dy):
            text = "左右 {x} px · 上下 {y} px · 单独成组"
        drag["label"] = str(t(text, x=x, y=y))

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
        if isinstance(hit, int):
            self.cancel_drag()
            self.textRequested.emit(hit)

    def leaveEvent(self, event):  # noqa: N802
        self._hover = None
        self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key.Key_Escape and self._drag is not None:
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
