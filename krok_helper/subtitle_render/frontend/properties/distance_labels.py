"""The numbers written on the layout and title canvases, and the box to type one."""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QSpinBox, QWidget

from .layout_edit import LIMIT

CYAN = QColor("#62d8ef")  # A number of the settings.
WHITE = QColor("#e9edf6")  # Follows from the settings.
AMBER = QColor("#ffae58")  # Out of the picture, or overlapping.


MIXED = "—"  # Several rows have different numbers.


def label_text(value: float | None, unit: str = " px") -> str:
    return MIXED if value is None else f"{round(value)}{unit}"


def label_box(painter: QPainter, center: QPointF, text: str) -> QRectF:
    box = QRectF(0, 0, max(48, painter.fontMetrics().horizontalAdvance(text) + 14), 22)
    box.moveCenter(center)
    return box


def kept_inside(box: QRectF, area: QRectF) -> QRectF:
    box = QRectF(box)
    box.moveLeft(max(area.left() + 2, min(box.left(), area.right() - box.width() - 2)))
    box.moveTop(max(area.top() + 2, min(box.top(), area.bottom() - box.height() - 2)))
    return box


def paint_label(painter: QPainter, box: QRectF, text: str, color: QColor) -> None:
    painter.setPen(QPen(color, .8))
    painter.setBrush(QColor("#192232"))
    painter.drawRoundedRect(box, 5, 5)
    painter.setPen(color)
    painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)


class DistanceEditor(QSpinBox):
    """Opens over a label that was double-clicked."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._before = 0
        self.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.setFixedSize(108, 32)
        self.hide()

    @property
    def changed(self) -> bool:
        return self.value() != self._before

    def open_at(self, box: QRectF, value: float | None, unit: str = " px", limits=(-LIMIT, LIMIT)) -> None:
        low, high = limits
        # Below the lowest number, so leaving it as it is does not make the rows alike.
        self._before = low - 1 if value is None else round(value)
        self.setSpecialValueText(MIXED if value is None else "")
        self.setRange(min(low, self._before), high)
        self.setSuffix(unit)
        self.setValue(self._before)
        around = self.parentWidget().size() - self.size()
        self.move(max(0, min(int(box.left()), around.width())), max(0, min(int(box.top()), around.height())))
        self.show()
        self.setFocus()
        self.selectAll()


__all__ = ["AMBER", "CYAN", "WHITE", "DistanceEditor", "kept_inside", "label_box", "label_text", "paint_label"]
