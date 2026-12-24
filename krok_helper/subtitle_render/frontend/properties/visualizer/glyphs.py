"""用图形代替文字的单选按钮：图形本身就说明了选项。"""
from __future__ import annotations

from math import cos, pi, sin

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PyQt6.QtWidgets import QAbstractButton, QHBoxLayout, QWidget

from ...widgets.theme import palette
from ..text import icon_tip

_BARS = .35, .75, 1.0, .6, .3


def _bars(painter, color, cap, dash=None) -> None:
    pen = QPen(color, 2.4, Qt.PenStyle.SolidLine, cap)
    if dash:
        pen.setDashPattern(dash)
    painter.setPen(pen)
    for index, height in enumerate(_BARS):
        x = (index - 2) * 4.4
        painter.drawLine(QPointF(x, 7), QPointF(x, 7 - 13 * height))


def _wave() -> QPainterPath:
    path = QPainterPath(QPointF(-10, 5))
    path.cubicTo(-6, 5, -6, -7, -2, -7)
    path.cubicTo(2, -7, 1, 3, 4, 3)
    path.cubicTo(7, 3, 7, -2, 10, -2)
    return path


def _spokes(painter, color, first: float, last: float, count: int, center: QPointF, radius: float) -> None:
    painter.setPen(QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for index in range(count):
        angle = first + (last - first) * index / max(count - 1, 1)
        reach = radius + (4.2 if index % 2 else 2.2)
        painter.drawLine(center + QPointF(cos(angle), sin(angle)) * radius,
                         center + QPointF(cos(angle), sin(angle)) * reach)


def _star(points: int, inner: float, size: float) -> QPolygonF:
    corners = []
    for index in range(points * 2):
        radius = size if index % 2 == 0 else size * inner
        angle = -pi / 2 + pi * index / points
        corners.append(QPointF(cos(angle) * radius, sin(angle) * radius))
    return QPolygonF(corners)


def _heart() -> QPainterPath:
    path = QPainterPath(QPointF(0, 7))
    path.cubicTo(-14, -1, -6, -11, 0, -4)
    path.cubicTo(6, -11, 14, -1, 0, 7)
    return path


def paint_glyph(painter: QPainter, name: str, color: QColor) -> None:
    """Draw around the origin, about 24 by 18."""
    round_cap, flat = Qt.PenCapStyle.RoundCap, Qt.PenCapStyle.FlatCap
    if name == "pill":
        _bars(painter, color, round_cap)
    elif name == "bar":
        _bars(painter, color, flat)
    elif name == "segment":
        _bars(painter, color, flat, (1.1, .55))
    elif name == "dots":
        _bars(painter, color, round_cap, (.01, 1.75))
    elif name in ("curve", "area"):
        path = _wave()
        if name == "area":
            path.lineTo(10, 8)
            path.lineTo(-10, 8)
            path.closeSubpath()
            painter.fillPath(path, color)
        else:
            painter.strokePath(path, QPen(color, 2, Qt.PenStyle.SolidLine, round_cap))
    elif name == "straight":
        painter.setPen(QPen(color, 1.8, Qt.PenStyle.SolidLine, round_cap))
        for index in range(9):
            height = 2 + 4 * abs(sin(index * 1.3))
            painter.drawLine(QPointF((index - 4) * 2.7, -height), QPointF((index - 4) * 2.7, height))
    elif name == "arch":
        _spokes(painter, color, pi, 2 * pi, 9, QPointF(0, 5), 7)
    elif name == "ring":
        _spokes(painter, color, 0, 2 * pi * 11 / 12, 12, QPointF(), 5)
    else:
        _paint_marker(painter, name, color)


def _paint_marker(painter, name, color) -> None:
    painter.setPen(QPen(color, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    if name == "none":
        painter.drawLine(QPointF(-10, 0), QPointF(10, 0))
        return
    painter.drawLine(QPointF(-11, 0), QPointF(11, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    if name == "flower":
        for index in range(5):
            angle = -pi / 2 + index * 2 * pi / 5
            painter.drawEllipse(QPointF(cos(angle) * 3.8, sin(angle) * 3.8), 2.9, 2.9)
    elif name == "dot":
        painter.drawEllipse(QPointF(), 5, 5)
    elif name == "diamond":
        painter.drawPolygon(QPolygonF([QPointF(0, -6.5), QPointF(6, 0), QPointF(0, 6.5), QPointF(-6, 0)]))
    elif name == "bar_mark":
        painter.drawRoundedRect(QRectF(-1.6, -7.5, 3.2, 15), 1, 1)
    elif name == "heart":
        painter.drawPath(_heart())
    elif name == "star":
        painter.drawPolygon(_star(5, .45, 7.5))


class _GlyphButton(QAbstractButton):
    def __init__(self, glyph: str, parent: QWidget) -> None:
        super().__init__(parent)
        self._glyph = glyph
        self.setCheckable(True)
        self.setFixedSize(38, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def enterEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        chosen = self.isChecked()
        edge = p.accent_primary if chosen or self.underMouse() or self.hasFocus() else p.secondary_button_border
        painter.setPen(QPen(QColor(edge), 1))
        painter.setBrush(QColor(p.accent_primary if chosen else p.secondary_button_bg))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 6, 6)
        painter.translate(QRectF(self.rect()).center())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        paint_glyph(painter, self._glyph, QColor(p.on_accent if chosen else p.secondary_button_text))
        painter.end()


class GlyphPills(QWidget):
    """``options``: value, glyph, name. The name is the tooltip."""

    changed = pyqtSignal(str)

    def __init__(self, options, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.buttons: dict[str, _GlyphButton] = {}
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        for value, glyph, name in options:
            button = self.buttons[value] = _GlyphButton(glyph, self)
            icon_tip(button, name)
            button.clicked.connect(lambda _checked=False, key=value: self._choose(key))
            row.addWidget(button)
        row.addStretch(1)
        self._current = ""

    def current(self) -> str:
        return self._current

    def set_current(self, value: str) -> None:
        self._current = value
        for key, button in self.buttons.items():
            button.setChecked(key == value)

    def _choose(self, value: str) -> None:
        changed = value != self._current
        self.set_current(value)
        if changed:
            self.changed.emit(value)


__all__ = ["GlyphPills", "paint_glyph"]
