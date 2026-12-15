"""Small presentation controls shared by the download workspace."""

from PyQt6.QtCore import QEvent, QObject, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath
from PyQt6.QtWidgets import QGridLayout, QLabel, QSizePolicy, QWidget
from qfluentwidgets import PlainTextEdit, TableItemDelegate

from .download_task import TASK_STATUS_CANCELLED, TASK_STATUS_COMPLETED, TASK_STATUS_DOWNLOADING, TASK_STATUS_FAILED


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


class SelectableInfoLabel(QLabel):
    """Show the full value, wrapped, so a mouse drag selects and copies the real text."""

    def __init__(self):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        policy = self.sizePolicy()
        # Never let a long unbroken title widen the card.
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.setSizePolicy(policy)

    def set_value(self, text: str):
        self.setText(text)
        self.setAccessibleName(text)


class ComboTextFit(QObject):
    """Fit the closed Fluent button without shortening the menu or the item data."""

    def __init__(self, combo):
        super().__init__(combo)
        combo.installEventFilter(self)

    def refresh(self):
        combo = self.parent()
        text = combo.currentText()
        # Reserve the text inset and the drop-down arrow.
        width = max(0, combo.contentsRect().width() - 46)
        display = combo.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, width)
        combo.setText(display.replace("&", "&&"))

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() in (QEvent.Type.Resize, QEvent.Type.FontChange, QEvent.Type.Show):
            self.refresh()
        return False


class VideoCover(QLabel):
    def paintEvent(self, event):  # noqa: N802
        cover = self.pixmap()
        if cover is None or cover.isNull():
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 8, 8)
        painter.setClipPath(path)
        source = QRectF(cover.rect())
        size = source.size().scaled(QRectF(self.rect()).size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding)
        target = QRectF(0, 0, size.width(), size.height())
        target.moveCenter(QRectF(self.rect()).center())
        painter.drawPixmap(target, cover, source)


class VideoDetailBody(QWidget):
    """Let the form use the full card width when it won't fit beside the cover."""

    layoutChanged = pyqtSignal()

    def __init__(self, cover, metadata, options):
        super().__init__()
        self._cover = cover
        self._options = options
        options.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(18)
        self._grid.setVerticalSpacing(10)
        self._grid.setColumnStretch(1, 1)
        self._grid.addLayout(metadata, 0, 1)
        self._compact = None
        self.reflow()

    def reflow(self):
        # Base the breakpoint on the translated options. Never let a wide
        # minimumSizeHint prevent the scroll area's viewport from shrinking.
        form_width = max(540, self._options.minimumSizeHint().width())
        compact = self.width() < 224 + self._grid.horizontalSpacing() + form_width
        if compact == self._compact:
            return
        self._compact = compact
        width = 128 if compact else 224
        self._cover.setFixedSize(width, width * 9 // 16)
        self._grid.addWidget(self._cover, 0, 0, 1 if compact else 2, 1, Qt.AlignmentFlag.AlignTop)
        self._grid.addWidget(self._options, 1, 0 if compact else 1, 1, 2 if compact else 1)
        self.updateGeometry()
        self.layoutChanged.emit()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self.reflow()


class DownloadDelegate(TableItemDelegate):
    """Retain Fluent selection and hover painting, including during progress ticks."""

    detail_role = Qt.ItemDataRole.UserRole
    progress_role = Qt.ItemDataRole.UserRole + 1

    @staticmethod
    def status_colors(status, p):
        if status == TASK_STATUS_FAILED:
            return p.error_text, p.error_bg
        if status == TASK_STATUS_COMPLETED:
            return p.success_text, p.success_bg
        if status == TASK_STATUS_DOWNLOADING:
            return p.processing_text, p.processing_bg
        if status == TASK_STATUS_CANCELLED:
            return p.text_hint, None
        return p.text_secondary, p.input_bg

    def initStyleOption(self, option, index):  # noqa: N802
        super().initStyleOption(option, index)
        if index.column() in (0, 1, 4):
            option.text = ""

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if index.column() not in (0, 1, 4):
            return
        from krok_helper.theme_workbench import palette

        p = palette()
        painter.save()
        rect = option.rect.adjusted(10, 0, -10, 0)
        painter.setClipRect(rect)
        title = index.data() or ""
        detail = index.data(self.detail_role) or ""
        status = detail if index.column() == 0 else index.siblingAtColumn(0).data(self.detail_role)
        progress = index.data(self.progress_role)
        font = QFont(option.font)
        font.setPixelSize(14)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(p.text_primary))
        align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        if index.column() == 0:
            foreground, background = self.status_colors(status, p)
            font.setPixelSize(12)
            painter.setFont(font)
            metrics = painter.fontMetrics()
            badge = QRectF(0, 0, min(rect.width(), max(64, metrics.horizontalAdvance(title) + 16)), 24)
            badge.moveCenter(QRectF(rect).center())
            if background:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(background))
                painter.drawRoundedRect(badge, 7, 7)
            painter.setPen(QColor(foreground))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter,
                             metrics.elidedText(title, Qt.TextElideMode.ElideRight, rect.width() - 8))
        elif index.column() == 1:
            top = rect.adjusted(0, 0, 0, -21)
            painter.drawText(top, align, painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideMiddle, rect.width()))
            font.setWeight(QFont.Weight.Normal)
            font.setPixelSize(12)
            painter.setFont(font)
            painter.setPen(QColor(p.error_text if status == TASK_STATUS_FAILED else p.text_secondary))
            painter.drawText(rect.adjusted(0, 21, 0, 0), align,
                             painter.fontMetrics().elidedText(detail, Qt.TextElideMode.ElideRight, rect.width()))
        elif progress is not None:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            top = rect.adjusted(0, 0, 0, -14)
            painter.drawText(top, align, title)
            remaining = rect.width() - painter.fontMetrics().horizontalAdvance(title) - 10
            font.setWeight(QFont.Weight.Normal)
            font.setPixelSize(12)
            painter.setFont(font)
            painter.setPen(QColor(p.text_secondary))
            if painter.fontMetrics().horizontalAdvance(detail) <= remaining:
                painter.drawText(top, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, detail)
            bar = QRectF(rect.left(), rect.center().y() + 9, rect.width(), 6)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.progress_bg))
            painter.drawRoundedRect(bar, 3, 3)
            bar.setWidth(bar.width() * min(100, max(0, progress)) / 100)
            if bar.width() > 0:
                painter.setBrush(QColor(p.progress_chunk))
                painter.drawRoundedRect(bar, 3, 3)
        else:
            painter.setPen(QColor(p.success_text if status == TASK_STATUS_COMPLETED else p.text_hint))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, title)
        painter.restore()
