"""Small presentation controls shared by the download workspace."""

from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter
from PyQt6.QtWidgets import QLabel, QSizePolicy
from qfluentwidgets import PlainTextEdit, TableItemDelegate


class LinkInput(PlainTextEdit):
    submitted = pyqtSignal()

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.insertPlainText("\n")
            else:
                self.submitted.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class PreviewLabel(QLabel):
    """Keep the original title/path available after resizing."""

    def __init__(self, *, middle=False):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._mode = Qt.TextElideMode.ElideMiddle if middle else Qt.TextElideMode.ElideRight
        self._value = ""

    def set_value(self, text: str):
        self._value = text
        self.setToolTip(text)
        self.setAccessibleName(text)
        self._fit()

    def _fit(self):
        self.setText(self.fontMetrics().elidedText(self._value, self._mode, self.contentsRect().width()))

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._fit()


class DownloadDelegate(TableItemDelegate):
    """Retain Fluent selection and hover painting, including during progress ticks."""

    detail_role = Qt.ItemDataRole.UserRole
    progress_role = Qt.ItemDataRole.UserRole + 1

    def initStyleOption(self, option, index):  # noqa: N802
        super().initStyleOption(option, index)
        if index.column() in (1, 4):
            option.text = ""

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if index.column() not in (1, 4):
            return
        from krok_helper.theme_workbench import palette

        p = palette()
        painter.save()
        rect = option.rect.adjusted(10, 0, -10, 0)
        painter.setClipRect(rect)
        title = index.data() or ""
        detail = index.data(self.detail_role) or ""
        progress = index.data(self.progress_role)
        font = QFont(option.font)
        font.setPixelSize(14)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(p.text_primary))
        align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        if index.column() == 1:
            top = rect.adjusted(0, 0, 0, -21)
            painter.drawText(top, align, painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, rect.width()))
            font.setWeight(QFont.Weight.Normal)
            font.setPixelSize(12)
            painter.setFont(font)
            painter.setPen(QColor(p.text_secondary))
            painter.drawText(rect.adjusted(0, 21, 0, 0), align,
                             painter.fontMetrics().elidedText(detail, Qt.TextElideMode.ElideRight, rect.width()))
        elif progress is not None:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            top = rect.adjusted(0, 0, 0, -14)
            painter.drawText(top, align, title)
            font.setWeight(QFont.Weight.Normal)
            font.setPixelSize(12)
            painter.setFont(font)
            painter.setPen(QColor(p.text_secondary))
            if painter.fontMetrics().horizontalAdvance(title + "    " + detail) < rect.width():
                painter.drawText(top, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, detail)
            bar = QRectF(rect.left(), rect.center().y() + 9, rect.width(), 4)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.input_border))
            painter.drawRoundedRect(bar, 2, 2)
            bar.setWidth(bar.width() * min(100, max(0, progress)) / 100)
            painter.setBrush(QColor(p.accent_primary))
            painter.drawRoundedRect(bar, 2, 2)
        else:
            painter.setPen(QColor(p.text_secondary))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, title)
        painter.restore()
