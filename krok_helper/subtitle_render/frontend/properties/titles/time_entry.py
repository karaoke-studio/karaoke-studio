"""The small field that opens on a time bar when one of its ends is double-clicked."""
from __future__ import annotations

from PyQt6.QtCore import QEvent, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget
from qfluentwidgets import BodyLabel, PrimaryPushButton

from ...widgets.theme import palette
from ..controls.inputs import TimecodeEdit
from ..text import bind, caption
from .segments import MAX_MS


class TimeEntry(QWidget):
    """Enter or the button confirms. Escape and a click elsewhere leave the time as it was."""

    confirmed = pyqtSignal(int)

    def __init__(self, parent):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 5, 6, 5)
        row.setSpacing(8)
        self.label = BodyLabel(self)
        self.edit = TimecodeEdit(0, MAX_MS, self)
        self.edit.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.edit.setFixedWidth(104)
        self.edit.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.ok = caption(PrimaryPushButton("确定", self))
        self.ok.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # A click on it must not look like leaving the field.
        row.addWidget(self.label)
        row.addWidget(self.edit)
        row.addWidget(self.ok)
        self.edit.returnPressed.connect(self._confirm)
        self.ok.clicked.connect(self._confirm)
        self.edit.installEventFilter(self)
        self.hide()

    def open(self, title: str, ms: int, at: QRectF) -> None:
        """Show ``ms`` under ``title``, as close to ``at`` as the parent has room for."""
        bind(self.label.setText, title)
        bind(self.edit.setAccessibleName, title)
        self.edit.setValue(ms)
        self.edit.submit_text(self.edit.text())
        self.adjustSize()
        room = self.parentWidget().rect()
        x, y = at.center().x() - self.width() / 2, at.center().y() - self.height() / 2
        self.move(round(max(min(x, room.width() - self.width() - 2), 2)),
                  round(max(min(y, room.height() - self.height()), 0)))
        self.show()
        self.raise_()
        self.edit.setFocus(Qt.FocusReason.PopupFocusReason)
        self.edit.selectAll()

    def _confirm(self) -> None:
        if self.isVisible() and self.edit.submit_text(self.edit.text()):
            self.hide()
            self.confirmed.emit(self.edit.value())

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() == QEvent.Type.FocusOut and event.reason() not in (
                Qt.FocusReason.PopupFocusReason, Qt.FocusReason.ActiveWindowFocusReason):
            self.hide()
        elif event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.hide()
            self.parentWidget().setFocus()
            return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event):  # noqa: N802
        event.accept()  # The bar below must not react.

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        event.accept()

    def paintEvent(self, event):  # noqa: N802, ARG002
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(p.input_border_focus), 1))
        painter.setBrush(QColor(p.card_bg))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 6, 6)


__all__ = ["TimeEntry"]
