"""The video frame with titles on it. Drag the selected title to place it."""
from __future__ import annotations

from PyQt6.QtCore import QEvent, QPointF, QRectF, QSizeF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QSizePolicy, QWidget
from strange_uta_game.frontend.middle_autoscroll import exclude_from_middle_autoscroll

from krok_helper.qt_cursor import move_cursor
from krok_helper.qt_ui_font import windows_ui_font

from ....domain.models import TITLE_SCALE_RANGE
from ...widgets.theme import palette, stage_bg
from ..text import bind, t
from . import placement

_HANDLE = 5
SNAP = 7  # Screen pixels.


class TitlePicture(QWidget):
    """The video frame, a message over it and what every title canvas draws alike."""

    def __init__(self, size, parent=None):
        super().__init__(parent)
        self.output = size
        self.sprites = {}
        self.faint = False  # The selected title is switched off.
        self.room = (0, 0)  # Kept free on each side of the screen.
        self.background: QColor = QColor("black")
        self.image = None
        self.cover = False
        self.message = ""
        self._drag = None
        self._guides = (None, None)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumWidth(220)
        exclude_from_middle_autoscroll(self)
        bind(self.setAccessibleName, "标题画面")

    def set_background(self, color, image=None, cover=False):
        self.background, self.image, self.cover = QColor(color), image, cover
        self.update()

    def set_message(self, text):
        if text != self.message:
            self.message = text
            self.update()

    def screen(self) -> tuple[QRectF, float]:
        width, height = self.output
        scale = max(min((self.width() - 2 * self.room[0]) / width, (self.height() - 2 * self.room[1]) / height), .01)
        rect = QRectF(0, 0, width * scale, height * scale)
        rect.moveCenter(QRectF(self.rect()).center())
        return rect, scale

    def _to_screen(self, box: QRectF) -> QRectF:
        rect, scale = self.screen()
        return QRectF(rect.left() + box.left() * scale, rect.top() + box.top() * scale,
                      box.width() * scale, box.height() * scale)

    def _corner_away_from(self, fixed: QPointF, ink: QRectF) -> QPointF:
        """The corner of ``ink`` that moves when the size changes, on the screen."""
        box = self._to_screen(ink)
        return QPointF(box.left() if fixed.x() > ink.center().x() + .5 else box.right(),
                       box.top() if fixed.y() > ink.center().y() + .5 else box.bottom())

    def _size_cursor(self, handle: QPointF, ink: QRectF):
        middle = self._to_screen(ink).center()
        falling = (handle.x() > middle.x()) == (handle.y() > middle.y())
        return Qt.CursorShape.SizeFDiagCursor if falling else Qt.CursorShape.SizeBDiagCursor

    def _size_factor(self, point: QPointF, start: QPointF, fixed: QPointF) -> float:
        fixed = self._to_screen(QRectF(fixed, QSizeF())).topLeft()
        old, new = start - fixed, point - fixed
        length = old.x() ** 2 + old.y() ** 2
        # Only movement along the diagonal counts, so the size never jumps.
        return (old.x() * new.x() + old.y() * new.y()) / max(length, 1)

    def _limited(self, delta: QPointF, ink: QRectF, modifiers) -> tuple[float, float]:
        """A mouse movement in output pixels. The middle of ``ink`` stays in the picture."""
        scale = self.screen()[1]
        dx, dy = delta.x() / scale, delta.y() / scale
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            dx, dy = (dx, 0) if abs(dx) >= abs(dy) else (0, dy)
        width, height = self.output
        return (min(max(dx, -ink.center().x()), width - ink.center().x()),
                min(max(dy, -ink.center().y()), height - ink.center().y()))

    # ------------------------------------------------------------------ painting

    def paintEvent(self, event):  # noqa: N802, ARG002
        p = palette()
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor(stage_bg()))
        rect, scale = self.screen()
        painter.save()
        painter.setClipRect(rect)
        painter.fillRect(rect, self.background)
        self._paint_background(painter, rect)
        self._paint_titles(painter)
        painter.setOpacity(1)
        self._paint_guides(painter, p, rect, scale)
        self._paint_frame(painter, p)
        painter.restore()
        self._paint_measures(painter, rect, scale)
        if self.message:
            painter.setFont(self._font(12))
            box = QRectF(painter.fontMetrics().boundingRect(
                rect.adjusted(16, 8, -16, -8).toRect(),
                int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), self.message)).adjusted(-10, -5, 10, 5)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 170))
            painter.drawRoundedRect(box, 5, 5)
            painter.setPen(QColor("#e9edf6"))
            painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), self.message)
        painter.end()

    def _paint_background(self, painter, rect):
        if self.image is not None and not self.image.isNull():
            mode = (Qt.AspectRatioMode.KeepAspectRatioByExpanding if self.cover
                    else Qt.AspectRatioMode.KeepAspectRatio)
            fitted = QRectF(QPointF(), QSizeF(self.image.size()).scaled(rect.size(), mode))
            fitted.moveCenter(rect.center())
            painter.drawImage(fitted, self.image)

    def _paint_titles(self, painter):
        raise NotImplementedError

    def _paint_frame(self, painter, p):
        raise NotImplementedError

    def _paint_measures(self, painter, rect, scale):
        """Numbers may lie outside the screen."""

    def _font(self, pixels):
        font = QFont(self.font())
        font.setPixelSize(pixels)
        return windows_ui_font(font, device=self)

    def _paint_margins(self, painter, rect, scale):
        margin = placement.safe_margin(self.output[1]) * scale
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 90), 1, Qt.PenStyle.DashLine))
        painter.drawRect(rect.adjusted(margin, margin, -margin, -margin))

    def _paint_guides(self, painter, p, rect, scale):
        if self._drag is None:
            return
        self._paint_margins(painter, rect, scale)
        painter.setPen(QPen(QColor(p.accent_primary), 1.4))
        x, y = self._guides
        if x is not None:
            painter.drawLine(QPointF(rect.left() + x * scale, rect.top()), QPointF(rect.left() + x * scale, rect.bottom()))
        if y is not None:
            painter.drawLine(QPointF(rect.left(), rect.top() + y * scale), QPointF(rect.right(), rect.top() + y * scale))

    def _paint_box(self, painter, p, box: QRectF):
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # A dark line under the colored one keeps the frame visible on any picture.
        for pen in (QPen(QColor(0, 0, 0, 120), 3), QPen(QColor(p.accent_primary), 1.4)):
            painter.setPen(pen)
            painter.drawRect(box)

    def _paint_handle(self, painter, p, handle: QPointF, radius: float = _HANDLE):
        painter.setPen(QPen(QColor(p.accent_primary), 1.4))
        painter.setBrush(QColor("white"))
        painter.drawEllipse(handle, radius, radius)

    def _paint_label(self, painter, box: QRectF, text: str):
        painter.setFont(self._font(11))
        label = QRectF(0, 0, painter.fontMetrics().horizontalAdvance(text) + 12, 19)
        screen = self.screen()[0]
        label.moveCenter(QPointF(box.center().x(), box.top() - 13 if box.top() - 24 > screen.top() else box.bottom() + 13))
        label.moveLeft(min(max(label.left(), screen.left() + 2), screen.right() - label.width() - 2))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 190))
        painter.drawRoundedRect(label, 4, 4)
        painter.setPen(QColor("white"))
        painter.drawText(label, Qt.AlignmentFlag.AlignCenter, text)

    # ------------------------------------------------------------------ events

    def cancel_drag(self):
        raise NotImplementedError

    def hideEvent(self, event):  # noqa: N802
        self.cancel_drag()
        super().hideEvent(event)

    def changeEvent(self, event):  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            self.update()


class TitleCanvas(TitlePicture):
    picked = pyqtSignal(int)
    moved = pyqtSignal(object, bool)  # layout, end of gesture
    scaled = pyqtSignal(int, bool)
    textRequested = pyqtSignal()

    def __init__(self, size=(1920, 1080), parent=None):
        super().__init__(size, parent)
        self.current = -1
        self.layouts = {}
        self.scale_pct = 100
        self.single_row = True
        self.pending = None  # (dx, dy, factor) of the selected title since its picture was drawn.
        self.shift = (0, 0)  # How far the last ``moved`` went.
        self._draft = None
        self.height_limit = 420
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._fit()

    # ------------------------------------------------------------------ data

    def set_output(self, size):
        if size != self.output:
            self.output = size
            self.sprites = {}
            self._fit()
            self.update()

    def show_titles(self, current, layouts, *, scale_pct, single_row, faint):
        """Follow the model. A finished drag stays where it was dropped until it is drawn again."""
        if current != self.current:
            self.cancel_drag()
            self.pending = None
        self.current, self.layouts = current, layouts
        self.scale_pct, self.single_row, self.faint = scale_pct, single_row, faint
        self.update()

    def set_sprites(self, sprites):
        self.sprites = sprites
        if self._drag is None:
            self.pending = None
        self.update()

    # ------------------------------------------------------------------ geometry

    def _fit(self):
        width, height = self.output
        self.setFixedHeight(max(120, min(round(self.width() * height / width), self.height_limit)))

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._fit()

    def _fixed_point(self, ink: QRectF) -> QPointF:
        """The point that stays in place when the size changes."""
        layout = self.layouts.get(self.current)
        side = placement.horizontal(layout) if layout is not None else "left"
        x = {"left": ink.left(), "right": ink.right()}.get(side, ink.center().x())
        y = {"top": ink.top(), "bottom": ink.bottom()}.get(
            layout.line_y_position if layout is not None else "top", ink.center().y())
        return QPointF(x, y)

    def _adjusted(self, index, box: QRectF) -> QRectF:
        if index != self.current or self.pending is None or self.sprites.get(index) is None:
            return box
        dx, dy, factor = self.pending
        fixed = self._fixed_point(self.sprites[index].ink)
        return QRectF(fixed.x() + (box.left() - fixed.x()) * factor + dx,
                      fixed.y() + (box.top() - fixed.y()) * factor + dy,
                      box.width() * factor, box.height() * factor)

    def ink(self, index) -> QRectF | None:
        """The visible part of a title in output pixels, where it is drawn now."""
        sprite = self.sprites.get(index)
        return None if sprite is None else self._adjusted(index, sprite.ink)

    def _handle(self) -> QPointF | None:
        """The corner farthest from the fixed point changes the size."""
        ink = self.ink(self.current)
        if ink is None:
            return None
        return self._corner_away_from(self._fixed_point(ink), ink)

    def _hit(self, point: QPointF):
        handle = self._handle()
        if handle is not None and (point - handle).manhattanLength() <= 12:
            return "size"
        for index in (self.current, *reversed(self.sprites)):
            ink = self.ink(index)
            if ink is not None and self._to_screen(ink).adjusted(-6, -6, 6, 6).contains(point):
                return index
        return None

    # ------------------------------------------------------------------ painting

    def _paint_titles(self, painter):
        for index, sprite in self.sprites.items():
            if sprite is not None:
                painter.setOpacity(.4 if index == self.current and self.faint else 1)
                painter.drawImage(self._to_screen(self._adjusted(index, sprite.area)), sprite.image)

    def _paint_frame(self, painter, p):
        ink = self.ink(self.current)
        if ink is None:
            return
        box = self._to_screen(ink).adjusted(-3, -3, 3, 3)
        self._paint_box(painter, p, box)
        self._paint_handle(painter, p, self._handle())
        if self._drag is None:
            return
        if self._drag[0] == "size":
            text = f"{self._draft or self.scale_pct}%"
        else:
            layout = self._draft or self.layouts.get(self.current)
            text = t("左右 {x} px · 上下 {y} px", x=placement.distance_x(layout), y=placement.distance_y(layout))
        self._paint_label(painter, box, text)

    # ------------------------------------------------------------------ mouse

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        hit = self._hit(event.position())
        if hit is None:
            return
        if isinstance(hit, int) and hit != self.current:
            self.picked.emit(hit)
        if self.current not in self.layouts or self.ink(self.current) is None:
            return
        self._drag = ("size" if hit == "size" else "move", event.position(), self.layouts[self.current],
                      self.ink(self.current), self.pending or (0, 0, 1), self.scale_pct)
        self._draft = None
        self.update()

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._drag is None:
            hit = self._hit(event.position())
            if hit == "size":
                self.setCursor(self._size_cursor(self._handle(), self.ink(self.current)))
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor if hit is None else move_cursor())
            return
        kind, start, layout, ink, before, percent = self._drag
        delta = event.position() - start
        if self._draft is None and delta.manhattanLength() < 3:
            return
        if kind == "size":
            self._resize(event.position(), start, ink, before, percent)
        else:
            self._move(delta, layout, ink, before, event.modifiers())
        self.update()

    def _resize(self, point, start, ink, before, percent):
        factor = self._size_factor(point, start, self._fixed_point(ink))
        value = min(max(round(percent * factor), TITLE_SCALE_RANGE[0]), TITLE_SCALE_RANGE[1])
        self._draft = value
        self.pending = before[0], before[1], before[2] * value / percent
        self.scaled.emit(value, False)

    def _move(self, delta, layout, ink, before, modifiers):
        width, height = self.output
        dx, dy = self._limited(delta, ink, modifiers)
        self._guides = (None, None)
        if not modifiers & Qt.KeyboardModifier.AltModifier:
            others = [(self.ink(i), self.layouts[i]) for i in self.sprites
                      if i != self.current and i in self.layouts and self.ink(i) is not None]
            dx, dy, *guides = placement.snap(ink, layout, dx, dy, self.output, others, SNAP / self.screen()[1])
            self._guides = tuple(guides)
        self.shift = dx, dy = round(dx), round(dy)
        draft = placement.move(layout, dx, dy)
        self._draft = placement.settle(
            draft, middle_x=self._guides[0] == width / 2 and round(ink.center().x() + dx) == round(width / 2),
            middle_y=self._guides[1] == height / 2 and round(ink.center().y() + dy) == round(height / 2),
            single_row=self.single_row)
        self.pending = before[0] + dx, before[1] + dy, before[2]
        self.moved.emit(self._draft, False)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self._drag is None or event.button() != Qt.MouseButton.LeftButton:
            return
        kind, draft = self._drag[0], self._draft
        self._drag = self._draft = None
        self._guides = (None, None)
        if draft is not None:
            (self.scaled if kind == "size" else self.moved).emit(draft, True)
        self.update()

    def cancel_drag(self):
        if self._drag is None:
            return
        kind, _, layout, _, before, percent = self._drag
        moved = self._draft is not None
        self._drag = self._draft = None
        self._guides = (None, None)
        self.pending = before if before != (0, 0, 1) else None
        if moved:
            (self.scaled if kind == "size" else self.moved).emit(percent if kind == "size" else layout, False)
        self.update()

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        if self._hit(event.position()) == self.current:
            self.cancel_drag()
            self.textRequested.emit()

    def keyPressEvent(self, event):  # noqa: N802
        key = Qt.Key
        steps = {key.Key_Left: (-1, 0), key.Key_Right: (1, 0), key.Key_Up: (0, -1), key.Key_Down: (0, 1)}
        if event.key() == key.Key_Escape and self._drag is not None:
            self.cancel_drag()
        elif event.key() in steps and self.current in self.layouts:
            step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            self.shift = dx, dy = tuple(value * step for value in steps[event.key()])
            before = self.pending or (0, 0, 1)
            self.pending = before[0] + dx, before[1] + dy, before[2]
            self.moved.emit(placement.move(self.layouts[self.current], dx, dy), True)
        else:
            super().keyPressEvent(event)


__all__ = ["TitleCanvas", "TitlePicture"]
