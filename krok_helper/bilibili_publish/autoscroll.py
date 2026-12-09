"""Browser-style middle-button scrolling for the publish page's lists.

Hold the middle button and move the mouse up or down: the list scrolls faster the further the
pointer is from where the button went down, and stops when the button is released. A quick
middle click without moving keeps scrolling until the next click, Esc or wheel, as in browsers.
"""

from __future__ import annotations

import time
import weakref

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QCursor, QGuiApplication, QPainter, QPainterPath
from PyQt6.QtWidgets import QAbstractScrollArea, QApplication, QWidget

DEAD_ZONE = 10  # px around the anchor where the list stays still
SPEED = 8.0  # px/s of scrolling per px of distance past the dead zone
MAX_SPEED = 12_000.0
CLICK_TIME = 0.3  # a shorter middle press that barely moved toggles sticky scrolling
CLICK_MOVE = 6
_INPUT_EVENTS = frozenset((
    QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick,
    QEvent.Type.Wheel, QEvent.Type.KeyPress,
))


class _Anchor(QWidget):
    """The round marker with up/down arrows shown where the middle button went down."""

    SIZE = 28

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(self.SIZE, self.SIZE)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(0, 0, 0, 90))
        painter.setBrush(QColor(255, 255, 255, 235))
        painter.drawEllipse(QRectF(0.5, 0.5, self.SIZE - 1, self.SIZE - 1))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(60, 60, 60))
        middle = self.SIZE / 2
        for direction in (-1, 1):
            tip = middle + direction * 9
            base = middle + direction * 4
            arrow = QPainterPath(QPointF(middle, tip))
            arrow.lineTo(middle - 4, base)
            arrow.lineTo(middle + 4, base)
            arrow.closeSubpath()
            painter.drawPath(arrow)
        painter.drawEllipse(QPointF(middle, middle), 1.6, 1.6)
        painter.end()


class _AutoScroller(QObject):
    """One application event filter serving every registered scroll area."""

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._areas: list[weakref.ref[QAbstractScrollArea]] = []
        self._area: QAbstractScrollArea | None = None
        self._anchor = QPoint()
        self._pressed_at = 0.0
        self._sticky = False
        self._moved = False
        self._carry = 0.0
        self._last_tick = 0.0
        self._marker: _Anchor | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._tick)
        app.installEventFilter(self)

    @property
    def active(self) -> bool:
        return self._area is not None

    def _live_areas(self) -> list[QAbstractScrollArea]:
        """Registered areas still alive; a page torn down leaves Python wrappers of deleted widgets."""

        self._areas = [ref for ref in self._areas if ref() is not None and not sip.isdeleted(ref())]
        return [ref() for ref in self._areas]

    def register(self, area: QAbstractScrollArea) -> None:
        if all(live is not area for live in self._live_areas()):
            self._areas.append(weakref.ref(area))

    def _area_for(self, widget: QObject) -> QAbstractScrollArea | None:
        if not isinstance(widget, QWidget):
            return None
        for area in self._live_areas():
            if not area.isVisible():
                continue
            viewport = area.viewport()
            if widget is viewport or viewport.isAncestorOf(widget):
                bar = area.verticalScrollBar()
                return area if bar.maximum() > bar.minimum() else None
        return None

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        kind = event.type()
        if self._area is not None and kind in _INPUT_EVENTS:
            return self._input_while_active(event)
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.MiddleButton:
            area = self._area_for(watched)
            if area is not None:
                self.start(area, event.globalPosition().toPoint())
                return True
        return False

    def _input_while_active(self, event: QEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.MiddleButton:
            quick = time.monotonic() - self._pressed_at < CLICK_TIME and not self._moved
            if self._sticky or not quick:
                self.stop()
            else:
                self._sticky = True  # a plain middle click: keep scrolling until the next click
            return True
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            self.stop()
            return True  # the click that ends scrolling does nothing else, as in browsers
        if kind == QEvent.Type.MouseButtonRelease:
            return True
        if kind == QEvent.Type.KeyPress and event.key() != Qt.Key.Key_Escape:
            return False
        self.stop()  # Esc or the wheel
        return kind == QEvent.Type.KeyPress

    def start(self, area: QAbstractScrollArea, anchor: QPoint) -> None:
        self.stop()
        self._area = area
        self._anchor = anchor
        self._pressed_at = self._last_tick = time.monotonic()
        self._sticky = self._moved = False
        self._carry = 0.0
        window = area.window()
        self._marker = _Anchor(window)
        self._marker.move(window.mapFromGlobal(anchor) - QPoint(_Anchor.SIZE // 2, _Anchor.SIZE // 2))
        self._marker.show()
        self._marker.raise_()
        QGuiApplication.setOverrideCursor(Qt.CursorShape.SizeVerCursor)
        self._timer.start()

    def stop(self) -> None:
        if self._area is None:
            return
        self._area = None
        self._timer.stop()
        if self._marker is not None and not sip.isdeleted(self._marker):
            self._marker.hide()
            self._marker.deleteLater()
            self._marker = None
        QGuiApplication.restoreOverrideCursor()

    def _cursor(self) -> QPoint:
        return QCursor.pos()

    def _tick(self) -> None:
        area = self._area
        if area is None:
            return
        if sip.isdeleted(area):
            self.stop()
            return
        held = bool(QGuiApplication.mouseButtons() & Qt.MouseButton.MiddleButton)
        if not area.isVisible() or QApplication.activeWindow() is not area.window() or (
                not self._sticky and not held and self._pressed_at + CLICK_TIME < time.monotonic()):
            self.stop()  # e.g. the button was released outside the window
            return
        now = time.monotonic()
        elapsed, self._last_tick = now - self._last_tick, now
        offset = self._cursor().y() - self._anchor.y()
        if abs(offset) > CLICK_MOVE:
            self._moved = True
        distance = abs(offset) - DEAD_ZONE
        if distance <= 0:
            self._carry = 0.0
            return
        speed = min(MAX_SPEED, distance * SPEED)
        self._carry += speed * elapsed * (1 if offset > 0 else -1)
        step = int(self._carry)
        if step:
            self._carry -= step
            bar = area.verticalScrollBar()
            bar.setValue(bar.value() + step)


_SCROLLER: _AutoScroller | None = None


def _scroller() -> _AutoScroller | None:
    global _SCROLLER
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return None
    if _SCROLLER is None or _SCROLLER.parent() is not app:
        _SCROLLER = _AutoScroller(app)
    return _SCROLLER


def enable_middle_button_scrolling(area: QAbstractScrollArea) -> QAbstractScrollArea:
    """Let ``area`` scroll browser-style while the middle button is held; returns ``area``."""

    scroller = _scroller()
    if scroller is not None:
        scroller.register(area)
    return area
