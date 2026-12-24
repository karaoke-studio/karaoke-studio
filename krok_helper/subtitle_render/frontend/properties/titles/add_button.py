"""A primary button with a small arrow inside it that opens the other choices."""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QAbstractButton
from qfluentwidgets import PrimaryDropDownPushButton

from ...widgets.theme import palette

_ARROW = 24  # Fits the room the drop-down style keeps free on the right.
_GAP = 3


class _Arrow(QAbstractButton):
    """Only the arrow is visible until the mouse or the keyboard gets here."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def paintEvent(self, event):  # noqa: N802, ARG002
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = QColor("#000000" if palette().is_dark else "#FFFFFF")  # What the button writes its text in.
        active = self.underMouse() or self.hasFocus() or self.isDown()
        if active:
            fill = QColor(ink)
            fill.setAlpha(52 if self.isDown() else 34)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(QRectF(self.rect()), 5, 5)
        ink.setAlpha(255 if active else 175)
        painter.setPen(QPen(ink, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        x, y = self.width() / 2, self.height() / 2 + .5
        painter.drawPolyline([QPointF(x - 3.5, y - 1.75), QPointF(x, y + 1.75), QPointF(x + 3.5, y - 1.75)])


class AddButton(PrimaryDropDownPushButton):
    """A click adds the usual thing. ``arrow`` is the button for the rest."""

    def _postInit(self):  # noqa: N802
        super()._postInit()
        self.arrow = _Arrow(self)

    def _drawDropDownIcon(self, painter, rect):  # noqa: N802
        """``arrow`` draws itself."""

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self.arrow.setGeometry(self.width() - _ARROW - _GAP, _GAP, _ARROW, self.height() - 2 * _GAP)


__all__ = ["AddButton"]
