"""Building blocks of the step 7 page, styled like the other workbench cards.

Colours are read from :func:`krok_helper.theme_workbench.palette` at paint or
restyle time so every piece follows light and dark themes.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Iterable, Sequence

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FlowLayout,
    FluentIcon as FIF,
    IconWidget,
    LineEdit,
    ProgressBar,
    PushButton,
    StrongBodyLabel,
    ToolButton,
    TransparentPushButton,
    TransparentToolButton,
)

from krok_helper.localization import bind_text, tr

from .models import (
    ARCHIVE_KIND_PRIVATE,
    ARCHIVE_KIND_PUBLISHED,
    ARCHIVE_KIND_REJECTED,
    ARCHIVE_KIND_REVIEWING,
    ARCHIVE_KIND_SCHEDULED,
    TAG_MAX_COUNT,
    TITLE_MAX_LENGTH,
    ArchiveSummary,
)

CONTEXT = "Publish"

BILIBILI_BLUE = "#00A1D6"
COLOR_VIDEO = "#2F6BFF"
COLOR_COVER = "#F04452"
COLOR_INFO = "#7C5CFF"
COLOR_DESC = "#2e9e5b"
COLOR_SETTINGS = "#c07f1a"
_PART_BADGE_COLORS = ("#2F6BFF", "#F04452", "#2e9e5b", "#c07f1a", "#7C5CFF")
KIND_COLORS = {
    ARCHIVE_KIND_PUBLISHED: "#2e9e5b",
    ARCHIVE_KIND_SCHEDULED: "#2F6BFF",
    ARCHIVE_KIND_REVIEWING: "#c07f1a",
    ARCHIVE_KIND_REJECTED: "#d64545",
    ARCHIVE_KIND_PRIVATE: "#7a8599",
}
JOINT_COLOR = "#7C5CFF"
TAG_SEPARATORS = ("，", "、", ";", "；", "\n", ",")


def _t(source: str, **values) -> str:
    text = tr(CONTEXT, source)
    return text.format(**values) if values else text


def palette():
    from krok_helper.theme_workbench import palette as _palette

    return _palette()


def themed(widget: QWidget, factory) -> None:
    """Self-drawn QSS that follows the theme; Fluent must not overwrite it."""

    from krok_helper.theme_workbench import detach_fluent_qss, themed as _themed

    detach_fluent_qss(widget)
    _themed(widget, factory)


def detach_fluent(*widgets: QWidget) -> None:
    """For labels whose colour is set by hand on every render."""

    from krok_helper.theme_workbench import detach_fluent_qss

    detach_fluent_qss(*widgets)


def tint(color: str, alpha: float) -> str:
    c = QColor(color)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha:.2f})"


def split_tags(text: str) -> list[str]:
    for separator in TAG_SEPARATORS:
        text = text.replace(separator, ",")
    return [part.strip() for part in text.split(",") if part.strip()]


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def format_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def format_time(timestamp: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp)) if timestamp else ""


def card_header(source: str, icon: FIF, color: str, parent: QWidget) -> QHBoxLayout:
    """Card title row as on the merge page: coloured icon + bold title, room on the right."""

    header = QHBoxLayout()
    header.setContentsMargins(0, 0, 0, 0)
    header.setSpacing(8)
    icon_widget = IconWidget(icon.icon(color=QColor(color)), parent)
    icon_widget.setFixedSize(20, 20)
    header.addWidget(icon_widget, 0, Qt.AlignmentFlag.AlignVCenter)
    title = StrongBodyLabel(parent)
    bind_text(title.setText, CONTEXT, source)
    header.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
    header.addStretch(1)
    return header


def caption(source: str, parent: QWidget | None = None, **values) -> CaptionLabel:
    label = CaptionLabel(parent)
    label.setWordWrap(True)
    bind_text(label.setText, CONTEXT, source, **values)
    themed(label, lambda: f"color: {palette().text_hint}; background: transparent;")
    return label


def field_label(source: str, parent: QWidget | None = None) -> BodyLabel:
    label = BodyLabel(parent)
    bind_text(label.setText, CONTEXT, source)
    themed(label, lambda: f"color: {palette().text_secondary}; background: transparent;")
    return label


class _Clickable:
    """Mixin: emit ``clicked`` on a left press and show a hover state."""

    def _init_clickable(self) -> None:
        self._hovered = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self._restyle()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._restyle()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled() and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


def _dropped_files(mime, extensions: Iterable[str]) -> list[Path]:
    allowed = {ext.lower() for ext in extensions}
    files = []
    for url in mime.urls() if mime.hasUrls() else []:
        path = Path(url.toLocalFile())
        if url.isLocalFile() and path.is_file() and path.suffix.lower() in allowed:
            files.append(path)
    return files


class VideoDropZone(_Clickable, QFrame):
    """Click to browse or drop videos; slims down to one line once there are parts."""

    clicked = Signal()
    filesDropped = Signal(list)

    def __init__(self, extensions: Iterable[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PublishDropZone")
        self._extensions = tuple(extensions)
        self._dragging = False
        self._compact = False
        self._init_clickable()
        self.setAcceptDrops(True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 8, 12, 8)
        outer.setSpacing(0)

        self._full = QWidget(self)
        full = QVBoxLayout(self._full)
        full.setContentsMargins(0, 10, 0, 10)
        full.setSpacing(6)
        self._icon = IconWidget(FIF.VIDEO.icon(), self._full)
        self._icon.setFixedSize(28, 28)
        self._label = BodyLabel(self._full)
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint = caption("每个视频是一个分P，添加后可以调整顺序和分P标题。", self._full)
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        full.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignHCenter)
        full.addWidget(self._label)
        full.addWidget(self._hint)

        self._slim = QWidget(self)
        slim = QHBoxLayout(self._slim)
        slim.setContentsMargins(0, 0, 0, 0)
        slim.setSpacing(8)
        self._slim_icon = IconWidget(FIF.ADD.icon(), self._slim)
        self._slim_icon.setFixedSize(14, 14)
        self._slim_label = BodyLabel(self._slim)
        slim.addStretch(1)
        slim.addWidget(self._slim_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        slim.addWidget(self._slim_label, 0, Qt.AlignmentFlag.AlignVCenter)
        slim.addStretch(1)

        for child in (self._full, self._slim, self._icon, self._label, self._hint, self._slim_icon, self._slim_label):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        outer.addWidget(self._full)
        outer.addWidget(self._slim)
        self._apply_layout()
        themed(self, self._qss)

    def set_compact(self, compact: bool) -> None:
        if compact != self._compact:
            self._compact = compact
            self._apply_layout()
            self._restyle()

    def refresh_text(self) -> None:
        accent = QColor(palette().accent_primary)
        emphasis = f"color: {accent.name()}; background: transparent;"
        if self._dragging:
            self._label.setText(_t("松开即可添加视频"))
            self._slim_label.setText(_t("松开即可添加视频"))
            self._icon.setIcon(FIF.DOWNLOAD.icon(color=accent))
            self._label.setStyleSheet(emphasis)
        else:
            self._label.setText(_t("点击选择视频，或拖拽视频到此处"))
            self._slim_label.setText(_t("继续拖入视频，或点击添加更多分P"))
            self._icon.setIcon(FIF.VIDEO.icon())
            self._label.setStyleSheet("background: transparent;")
        self._slim_icon.setIcon(FIF.ADD.icon(color=accent))
        self._slim_label.setStyleSheet(emphasis)

    def _apply_layout(self) -> None:
        self._full.setVisible(not self._compact)
        self._slim.setVisible(self._compact)
        self.setFixedHeight(40 if self._compact else 132)
        self.refresh_text()

    def _qss(self) -> str:
        p = palette()
        if self._dragging:
            border, style, background = p.accent_primary, "2px dashed", tint(p.accent_primary, 0.14)
        elif self._hovered:
            border, style, background = p.accent_primary, "1px dashed", tint(p.accent_primary, 0.05)
        else:
            border, style, background = p.input_border_hover, "1px dashed", "transparent"
        return f"#PublishDropZone {{ border: {style} {border}; border-radius: 8px; background: {background}; }}"

    def _restyle(self) -> None:
        self.setStyleSheet(self._qss())
        self.refresh_text()

    def _set_dragging(self, dragging: bool) -> None:
        if dragging != self._dragging:
            self._dragging = dragging
            self._restyle()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if _dropped_files(event.mimeData(), self._extensions):
            event.acceptProposedAction()
            self._set_dragging(True)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._set_dragging(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        self._set_dragging(False)
        files = _dropped_files(event.mimeData(), self._extensions)
        if files:
            event.acceptProposedAction()
            self.filesDropped.emit(files)


class PartRow(QFrame):
    """One 分P: badge, editable title, file info and reorder/remove buttons."""

    titleEdited = Signal(str)
    moveUpRequested = Signal()
    moveDownRequested = Signal()
    removeRequested = Signal()
    retryRequested = Signal()

    def __init__(self, title: str, detail: str, tooltip: str, uploaded: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PublishPartRow")
        self._index = self._total = 0
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 8, 8)
        layout.setSpacing(10)

        self.badge = QLabel(self)
        self.badge.setFixedSize(30, 22)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)

        column = QVBoxLayout()
        column.setSpacing(4)
        self.title_edit = LineEdit(self)
        self.title_edit.setText(title)
        self.title_edit.setMaxLength(TITLE_MAX_LENGTH)
        self.title_edit.setClearButtonEnabled(False)
        self.title_edit.textEdited.connect(lambda text: self.titleEdited.emit(text.strip()))
        column.addWidget(self.title_edit)
        info = QHBoxLayout()
        info.setSpacing(6)
        icon = IconWidget((FIF.CLOUD if uploaded else FIF.VIDEO).icon(), self)
        icon.setFixedSize(14, 14)
        info.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.detail_label = CaptionLabel(detail, self)
        self.detail_label.setToolTip(tooltip)
        themed(self.detail_label, lambda: f"color: {palette().text_hint}; background: transparent;")
        info.addWidget(self.detail_label, 1)
        column.addLayout(info)
        self.progress_host = QWidget(self)
        progress_row = QHBoxLayout(self.progress_host)
        progress_row.setContentsMargins(0, 2, 0, 0)
        progress_row.setSpacing(8)
        self.progress = ProgressBar(self.progress_host)
        self.progress.setRange(0, 1000)
        progress_row.addWidget(self.progress, 1, Qt.AlignmentFlag.AlignVCenter)
        self.progress_label = CaptionLabel(self.progress_host)  # coloured by set_progress
        progress_row.addWidget(self.progress_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.retry_button = TransparentToolButton(FIF.SYNC, self.progress_host)
        self.retry_button.setFixedSize(24, 24)
        bind_text(self.retry_button.setToolTip, CONTEXT, "重新上传")
        self.retry_button.clicked.connect(self.retryRequested.emit)
        self.retry_button.hide()
        progress_row.addWidget(self.retry_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.progress_host.hide()
        column.addWidget(self.progress_host)
        layout.addLayout(column, 1)

        self.up_button = TransparentToolButton(FIF.UP, self)
        self.down_button = TransparentToolButton(FIF.DOWN, self)
        self.remove_button = TransparentToolButton(FIF.DELETE, self)
        for button, source, signal in (
            (self.up_button, "上移", self.moveUpRequested),
            (self.down_button, "下移", self.moveDownRequested),
            (self.remove_button, "移除", self.removeRequested),
        ):
            button.setFixedSize(30, 30)
            bind_text(button.setToolTip, CONTEXT, source)
            button.clicked.connect(signal.emit)
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        themed(self, lambda: (
            f"#PublishPartRow {{ background: {palette().table_header_bg}; border: 1px solid {palette().card_border};"
            " border-radius: 8px; }"
        ))

    def set_index(self, index: int, total: int) -> None:
        self.badge.setText(f"P{index + 1}")
        color = _PART_BADGE_COLORS[index % len(_PART_BADGE_COLORS)]
        self.badge.setStyleSheet(
            f"background: {color}; color: #FFFFFF; border-radius: 11px; font-weight: 600; border: none;"
        )
        self._index, self._total = index, total
        self.set_editable(True)

    def set_editable(self, editable: bool) -> None:
        """Lock the title and buttons during an upload; the progress bar stays lit."""

        self.title_edit.setEnabled(editable)
        self.up_button.setEnabled(editable and self._index > 0)
        self.down_button.setEnabled(editable and self._index < self._total - 1)
        self.remove_button.setEnabled(editable)

    def set_progress(self, fraction: float | None, text: str = "", *, failed: bool = False,
                     detail: str = "") -> None:
        """Show upload progress under the file info; ``None`` hides it, ``failed`` offers a retry."""

        self.progress_host.setVisible(fraction is not None)
        if fraction is None:
            return
        self.progress.setValue(int(max(0.0, min(1.0, fraction)) * 1000))
        self.progress.setError(failed)
        self.progress_label.setText(text)
        self.progress_label.setToolTip(detail)
        color = "#d64545" if failed else palette().text_secondary
        self.progress_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.retry_button.setVisible(failed)


class CoverView(_Clickable, QWidget):
    """16:10 cover preview with rounded corners; click to choose, drop an image to use it."""

    clicked = Signal()
    imageDropped = Signal(object)

    IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".bmp")

    def __init__(self, parent: QWidget | None = None, *, size: QSize = QSize(336, 210)) -> None:
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._note = ""
        self._dragging = False
        self._init_clickable()
        self.setAcceptDrops(True)
        self.setFixedSize(size)

    def set_image(self, data: bytes, note: str = "") -> None:
        pixmap = QPixmap()
        self._pixmap = pixmap if data and pixmap.loadFromData(data) else QPixmap()
        self._note = note
        self.update()

    def has_image(self) -> bool:
        return not self._pixmap.isNull()

    def _restyle(self) -> None:
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = palette()
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect, 8, 8)
        painter.fillPath(path, QColor(p.preview_bg))
        if not self._pixmap.isNull():
            painter.save()
            painter.setClipPath(path)
            scaled = self._pixmap.scaled(
                rect.size().toSize(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            painter.drawPixmap(
                QPointF(rect.x() + (rect.width() - scaled.width()) / 2, rect.y() + (rect.height() - scaled.height()) / 2),
                scaled,
            )
            if self._hovered or self._dragging:
                painter.fillPath(path, QColor(0, 0, 0, 90))
                painter.setPen(QColor("#FFFFFF"))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter,
                                 _t("松开即可使用这张图片") if self._dragging else _t("点击更换封面"))
            painter.restore()
            border = QColor(p.accent_primary) if self._dragging else QColor(p.card_border)
            painter.setPen(QPen(border, 2 if self._dragging else 1))
            painter.drawPath(path)
        else:
            accent = QColor(p.accent_primary)
            border = accent if (self._hovered or self._dragging) else QColor(p.input_border_hover)
            pen = QPen(border, 2 if self._dragging else 1)
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            if self._dragging or self._hovered:
                painter.fillPath(path, QColor(accent.red(), accent.green(), accent.blue(), 22))
            painter.drawPath(path)
            icon_size = 32
            icon_rect = QRectF(rect.center().x() - icon_size / 2, rect.center().y() - 38, icon_size, icon_size)
            FIF.PHOTO.icon(color=accent if (self._hovered or self._dragging) else QColor(p.text_hint)).paint(
                painter, icon_rect.toRect()
            )
            painter.setPen(QColor(p.text_primary))
            title_rect = QRectF(rect.x(), rect.center().y() + 2, rect.width(), 22)
            painter.drawText(title_rect, Qt.AlignmentFlag.AlignCenter,
                             _t("松开即可使用这张图片") if self._dragging else _t("点击选择封面，或拖入图片"))
            painter.setPen(QColor(p.text_hint))
            small = QFont(painter.font())
            small.setPointSizeF(max(7.5, small.pointSizeF() - 1.5))
            painter.setFont(small)
            painter.drawText(QRectF(rect.x(), rect.center().y() + 24, rect.width(), 20), Qt.AlignmentFlag.AlignCenter,
                             _t("支持 JPG、PNG、WebP"))
        if self._note:
            font = QFont(painter.font())
            font.setPointSizeF(8.5)
            painter.setFont(font)
            width = painter.fontMetrics().horizontalAdvance(self._note) + 16
            badge = QRectF(rect.x() + 8, rect.bottom() - 30, width, 22)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 150))
            painter.drawRoundedRect(badge, 11, 11)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, self._note)
        painter.end()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if _dropped_files(event.mimeData(), self.IMAGE_EXTENSIONS):
            event.acceptProposedAction()
            self._dragging = True
            self.update()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._dragging = False
        self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        self._dragging = False
        self.update()
        files = _dropped_files(event.mimeData(), self.IMAGE_EXTENSIONS)
        if files:
            event.acceptProposedAction()
            self.imageDropped.emit(files[0])


class _Chip(QFrame):
    removed = Signal(str)

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PublishTagChip")
        self.text = text
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 2, 2, 2)
        layout.setSpacing(0)
        label = QLabel(text, self)
        layout.addWidget(label)
        close = TransparentToolButton(FIF.CLOSE, self)
        close.setFixedSize(22, 22)
        close.setIconSize(QSize(9, 9))
        bind_text(close.setToolTip, CONTEXT, "移除")
        close.clicked.connect(lambda: self.removed.emit(self.text))
        layout.addWidget(close)
        themed(self, lambda: (
            f"#PublishTagChip {{ background: {tint(palette().accent_primary, 0.10)};"
            f" border: 1px solid {tint(palette().accent_primary, 0.30)}; border-radius: 13px; }}"
            f"#PublishTagChip QLabel {{ color: {palette().accent_hover}; background: transparent; }}"
        ))


class TagEditor(QWidget):
    """Tags as removable chips; type and press Enter (or a comma) to add one."""

    tagsChanged = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tags: list[str] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.input = LineEdit(self)
        self.input.returnPressed.connect(self._commit_input)
        self.input.textEdited.connect(self._on_text_edited)
        row.addWidget(self.input, 1)
        self.counter = CaptionLabel(self)
        row.addWidget(self.counter, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(row)
        self._chips_host = QWidget(self)
        self._chips = FlowLayout(self._chips_host, needAni=False)
        self._chips.setContentsMargins(0, 0, 0, 0)
        self._chips.setHorizontalSpacing(6)
        self._chips.setVerticalSpacing(6)
        layout.addWidget(self._chips_host)
        self._render()

    def tags(self) -> list[str]:
        """Committed chips plus whatever is still typed in the box."""

        tags = list(self._tags)
        for tag in split_tags(self.input.text()):
            if tag not in tags:
                tags.append(tag)
        return tags

    def set_tags(self, tags: Sequence[str]) -> None:
        self._tags = []
        for tag in tags:
            tag = tag.strip()
            if tag and tag not in self._tags:
                self._tags.append(tag)
        self.input.clear()
        self._render()
        self.tagsChanged.emit()

    def add_tag(self, tag: str) -> bool:
        tag = tag.strip()
        if not tag or tag in self._tags or len(self._tags) >= TAG_MAX_COUNT:
            return False
        self._tags.append(tag)
        self._render()
        self.tagsChanged.emit()
        return True

    def clear(self) -> None:
        self.set_tags([])

    def retranslate(self) -> None:
        self._render()

    def _remove(self, tag: str) -> None:
        if tag in self._tags:
            self._tags.remove(tag)
            self._render()
            self.tagsChanged.emit()

    def _on_text_edited(self, text: str) -> None:
        if any(separator in text for separator in TAG_SEPARATORS):
            parts = split_tags(text)
            trailing = "" if text.rstrip().endswith(TAG_SEPARATORS) else (parts.pop() if parts else "")
            for tag in parts:
                self.add_tag(tag)
            self.input.setText(trailing)

    def _commit_input(self) -> None:
        for tag in split_tags(self.input.text()):
            self.add_tag(tag)
        self.input.clear()

    def _render(self) -> None:
        self._chips.takeAllWidgets()
        for tag in self._tags:
            chip = _Chip(tag, self._chips_host)
            chip.removed.connect(self._remove)
            self._chips.addWidget(chip)
        self._chips_host.setVisible(bool(self._tags))
        full = len(self._tags) >= TAG_MAX_COUNT
        self.input.setEnabled(not full)
        self.input.setPlaceholderText(
            _t("已达到 {limit} 个标签上限", limit=TAG_MAX_COUNT) if full else _t("输入标签，按回车或逗号添加")
        )
        self.counter.setText(f"{len(self._tags)}/{TAG_MAX_COUNT}")
        self.counter.setStyleSheet(f"color: {palette().text_hint}; background: transparent;")


class SuggestedTagButton(QPushButton):
    def __init__(self, tag: str, parent: QWidget | None = None) -> None:
        super().__init__(f"+ {tag}", parent)
        self.tag = tag
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        themed(self, lambda: (
            "QPushButton {"
            f" background: transparent; border: 1px dashed {palette().input_border_hover};"
            f" border-radius: 12px; padding: 3px 10px; color: {palette().text_secondary};"
            "}"
            f"QPushButton:hover {{ border-color: {palette().accent_primary}; color: {palette().accent_primary};"
            f" background: {tint(palette().accent_primary, 0.06)}; }}"
        ))


class _FilterChip(QAbstractButton):
    """One status filter: colour dot, label and a count pill, drawn by hand."""

    _HEIGHT = 34

    def __init__(self, source: str, color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.source = source
        self.color = color
        self.count: int | None = None
        self._hover = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(self._HEIGHT)
        self.retranslate()

    def retranslate(self) -> None:
        self.setText(_t(self.source))
        self.updateGeometry()
        self.update()

    def set_count(self, count: int | None) -> None:
        self.count = count
        self.updateGeometry()
        self.update()

    def _fonts(self) -> tuple[QFont, QFont]:
        label = QFont(self.font())
        label.setPixelSize(14)
        label.setWeight(QFont.Weight.DemiBold if self.isChecked() else QFont.Weight.Normal)
        small = QFont(self.font())
        small.setPixelSize(12)
        small.setWeight(QFont.Weight.DemiBold)
        return label, small

    def _count_text(self) -> str:
        return "" if self.count is None else (f"{self.count:,}" if self.count < 100_000 else "99,999+")

    def sizeHint(self) -> QSize:  # noqa: N802
        label, small = self._fonts()
        bold = QFont(label)
        bold.setWeight(QFont.Weight.DemiBold)
        width = 14 + (14 if self.color else 0) + QFontMetrics(bold).horizontalAdvance(self.text()) + 14
        if self._count_text():
            width += 8 + QFontMetrics(small).horizontalAdvance(self._count_text()) + 14
        return QSize(width, self._HEIGHT)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        colors = palette()
        accent = QColor(colors.accent_primary)
        checked = self.isChecked()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = rect.height() / 2
        if checked:
            fill = QColor(accent)
            fill.setAlphaF(0.10)
            border = QColor(accent)
            border.setAlphaF(0.55)
        else:
            fill = QColor(colors.table_row_hover) if self._hover else QColor(colors.card_bg)
            border = QColor(colors.input_border_hover if self._hover else colors.card_border)
        if not self.isEnabled():
            fill.setAlphaF(fill.alphaF() * 0.5)
        painter.setPen(QPen(border, 1))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, radius, radius)

        x = 14.0
        if self.color:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(self.color))
            painter.drawEllipse(QPointF(x + 3.5, rect.center().y()), 3.5, 3.5)
            x += 14
        label, small = self._fonts()
        painter.setFont(label)
        text_color = accent if checked else QColor(colors.text_primary if self._hover else colors.text_secondary)
        if not self.isEnabled():
            text_color = QColor(colors.text_disabled)
        painter.setPen(text_color)
        text_width = QFontMetrics(label).horizontalAdvance(self.text())
        painter.drawText(QRectF(x, 0, text_width + 2, self.height()), Qt.AlignmentFlag.AlignVCenter, self.text())
        x += text_width + 8
        count = self._count_text()
        if count:
            painter.setFont(small)
            pill_width = QFontMetrics(small).horizontalAdvance(count) + 12
            pill = QRectF(x, rect.center().y() - 9, pill_width, 18)
            if checked:
                pill_fill, pill_text = accent, QColor("#ffffff")
            else:
                pill_fill = QColor(colors.text_secondary)
                pill_fill.setAlphaF(0.12)
                pill_text = QColor(colors.text_secondary)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(pill_fill)
            painter.drawRoundedRect(pill, 9, 9)
            painter.setPen(pill_text)
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, count)
        painter.end()


class StatusFilterBar(QWidget):
    """Mutually exclusive status filters with per-status counts."""

    currentChanged = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.chips: dict[str, _FilterChip] = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(8)

    def addItem(self, key: str, source: str, color: str = "") -> _FilterChip:  # noqa: N802
        chip = _FilterChip(source, color, self)
        chip.clicked.connect(lambda _checked=False, key=key: self.currentChanged.emit(key))
        self._group.addButton(chip)
        self._layout.addWidget(chip)
        self.chips[key] = chip
        return chip

    def setCurrentItem(self, key: str) -> None:  # noqa: N802
        if key in self.chips:
            self.chips[key].setChecked(True)
            for chip in self.chips.values():
                chip.updateGeometry()
                chip.update()

    def currentItem(self) -> str:  # noqa: N802
        return next((key for key, chip in self.chips.items() if chip.isChecked()), "")

    def set_count(self, key: str, count: int | None) -> None:
        if key in self.chips:
            self.chips[key].set_count(count)

    def retranslate(self) -> None:
        for chip in self.chips.values():
            chip.retranslate()


class OptionRow(QWidget):
    """A settings-card style row: icon, title and hint on the left, a control on the right."""

    def __init__(self, icon: FIF, title: str, hint: str, control: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.control = control
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(12)
        icon_widget = IconWidget(icon, self)
        icon_widget.setFixedSize(18, 18)
        layout.addWidget(icon_widget, 0, Qt.AlignmentFlag.AlignVCenter)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        self.title_label = BodyLabel(self)
        bind_text(self.title_label.setText, CONTEXT, title)
        texts.addWidget(self.title_label)
        self.hint_label = caption(hint, self) if hint else None
        if self.hint_label is not None:
            texts.addWidget(self.hint_label)
        layout.addLayout(texts, 1)
        layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)


class Divider(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(1)
        themed(self, lambda: f"background: {palette().card_border}; border: none;")


class StatusBadge(QLabel):
    """Rounded pill in a status colour."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = KIND_COLORS[ARCHIVE_KIND_PUBLISHED]
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def set_badge(self, text: str, color: str) -> None:
        self._color = color
        self.setText(text)
        self.setStyleSheet(
            f"background: {tint(color, 0.12)}; color: {color}; border-radius: 9px;"
            " padding: 1px 8px; font-size: 8.5pt; font-weight: 600;"
        )


_SCALED_THUMBNAILS: dict[tuple, QPixmap] = {}


class ArchiveThumbnail(QWidget):
    """Cover cropped to 16:10 with rounded corners and the duration in the corner."""

    def __init__(self, duration: int, parent: QWidget | None = None, *, size: QSize = QSize(160, 100),
                 icon: FIF = FIF.VIDEO) -> None:
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._icon = icon
        self._duration = format_duration(duration) if duration else ""
        self._scaled = QPixmap()
        self.setFixedSize(size)

    def set_duration(self, duration: int) -> None:
        self._duration = format_duration(duration) if duration else ""
        self.update()

    def set_image(self, data: bytes) -> None:
        """Show ``data``; empty data goes back to the placeholder."""

        ratio = self.devicePixelRatioF()
        key = (hash(data), self.width(), self.height(), ratio)
        cached = _SCALED_THUMBNAILS.get(key) if data else None
        if cached is None:
            pixmap = QPixmap()
            if data and not pixmap.loadFromData(data):
                return
            # Scale once rather than on every repaint, and remember it: lists show the same
            # covers again on every filter or page switch.
            cached = pixmap.scaled(self.size() * ratio, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                   Qt.TransformationMode.SmoothTransformation) if not pixmap.isNull() else pixmap
            cached.setDevicePixelRatio(ratio)
            if data:
                if len(_SCALED_THUMBNAILS) >= 400:
                    _SCALED_THUMBNAILS.pop(next(iter(_SCALED_THUMBNAILS)))
                _SCALED_THUMBNAILS[key] = cached
        self._pixmap = self._scaled = cached
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = palette()
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(rect, 6, 6)
        painter.setClipPath(path)
        painter.fillPath(path, QColor(p.preview_bg))
        if self._pixmap.isNull():
            self._icon.icon(color=QColor(p.text_disabled)).paint(
                painter, QRectF(rect.center().x() - 14, rect.center().y() - 14, 28, 28).toRect()
            )
        else:
            scaled = self._scaled
            ratio = scaled.devicePixelRatio() or 1.0
            width, height = scaled.width() / ratio, scaled.height() / ratio
            painter.drawPixmap(QPointF((self.width() - width) / 2, (self.height() - height) / 2), scaled)
        if self._duration:
            font = QFont(painter.font())
            font.setPointSizeF(8)
            painter.setFont(font)
            width = painter.fontMetrics().horizontalAdvance(self._duration) + 10
            badge = QRectF(rect.right() - width - 5, rect.bottom() - 21, width, 16)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 160))
            painter.drawRoundedRect(badge, 4, 4)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, self._duration)
        painter.end()


class _Stat(QWidget):
    def __init__(self, icon: FIF, value: int, tooltip: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        icon_widget = IconWidget(icon, self)
        icon_widget.setFixedSize(13, 13)
        layout.addWidget(icon_widget, 0, Qt.AlignmentFlag.AlignVCenter)
        self.label = CaptionLabel(f"{value:,}", self)
        themed(self.label, lambda: f"color: {palette().text_hint}; background: transparent;")
        layout.addWidget(self.label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.setToolTip(tooltip)

    def set_value(self, value: int) -> None:
        self.label.setText(f"{value:,}")


class ArchiveRow(QFrame):
    """One archive in the list: cover, title, status, numbers and actions."""

    editRequested = Signal()
    openRequested = Signal()
    deleteRequested = Signal()

    def __init__(self, archive: ArchiveSummary, editable: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.archive = archive
        self.setObjectName("PublishArchiveRow")
        self._hovered = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(14)

        self.thumbnail = ArchiveThumbnail(archive.duration, self)
        layout.addWidget(self.thumbnail, 0, Qt.AlignmentFlag.AlignVCenter)

        column = QVBoxLayout()
        column.setSpacing(6)
        self.title_label = StrongBodyLabel(archive.title, self)
        self.title_label.setWordWrap(True)
        self.title_label.setToolTip(archive.title)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        column.addWidget(self.title_label)

        meta = QHBoxLayout()
        meta.setSpacing(8)
        self.status_badge = StatusBadge(self)
        meta.addWidget(self.status_badge)
        self.joint_badge = StatusBadge(self)
        self.joint_badge.setVisible(archive.is_joint)
        meta.addWidget(self.joint_badge)
        self.time_label = CaptionLabel(self)
        themed(self.time_label, lambda: f"color: {palette().text_hint}; background: transparent;")
        meta.addWidget(self.time_label)
        meta.addStretch(1)
        column.addLayout(meta)

        self.reason_label = CaptionLabel(archive.reject_reason, self)
        self.reason_label.setWordWrap(True)
        self.reason_label.setStyleSheet(f"color: {KIND_COLORS[ARCHIVE_KIND_REJECTED]}; background: transparent;")
        self.reason_label.setVisible(bool(archive.reject_reason))
        column.addWidget(self.reason_label)

        stats = QHBoxLayout()
        stats.setSpacing(16)
        self._stats = [
            (FIF.PLAY, archive.views, "播放"),
            (FIF.CHAT, archive.danmaku, "弹幕"),
            (FIF.MESSAGE, archive.replies, "评论"),
            (FIF.HEART, archive.likes, "点赞"),
        ]
        self._stat_widgets = []
        for icon, value, source in self._stats:
            widget = _Stat(icon, value, _t(source), self)
            self._stat_widgets.append((widget, source))
            stats.addWidget(widget)
        stats.addStretch(1)
        column.addLayout(stats)
        column.addStretch(1)
        layout.addLayout(column, 1)

        actions = QVBoxLayout()
        actions.setSpacing(6)
        self.edit_button = PushButton(FIF.EDIT, "", self)
        self.edit_button.setEnabled(editable)
        self.edit_button.clicked.connect(self.editRequested.emit)
        self.open_button = PushButton(FIF.LINK, "", self)
        self.open_button.setEnabled(bool(archive.bvid))
        self.open_button.clicked.connect(self.openRequested.emit)
        self.delete_button = TransparentPushButton(FIF.DELETE, "", self)
        self.delete_button.setEnabled(editable)
        self.delete_button.clicked.connect(self.deleteRequested.emit)
        actions.addWidget(self.edit_button)
        actions.addWidget(self.open_button)
        actions.addWidget(self.delete_button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self._editable = editable
        self.retranslate()
        self._restyle()

    def retranslate(self) -> None:
        archive = self.archive
        desc = archive.state_desc.strip()
        # The list sometimes gives only the numeric state ("-50"); fall back to our own label then.
        state = desc if desc and not desc.lstrip("-").isdigit() else {
            ARCHIVE_KIND_PUBLISHED: _t("已通过"),
            ARCHIVE_KIND_PRIVATE: _t("仅自己可见"),
            ARCHIVE_KIND_SCHEDULED: _t("定时发布"),
            ARCHIVE_KIND_REVIEWING: _t("审核中"),
            ARCHIVE_KIND_REJECTED: _t("未通过"),
        }[archive.kind]
        self.status_badge.set_badge(state, KIND_COLORS[archive.kind])
        self.joint_badge.set_badge(_t("联合投稿"), JOINT_COLOR)
        if archive.kind == ARCHIVE_KIND_SCHEDULED and archive.dtime:
            when = _t("定时 {time}", time=format_time(archive.dtime))
        elif archive.ptime:
            when = _t("发布于 {time}", time=format_time(archive.ptime))
        else:
            when = ""
        self.time_label.setText(" · ".join(part for part in (when, archive.bvid) if part))
        for widget, source in self._stat_widgets:
            widget.setToolTip(_t(source))
        self.edit_button.setText(_t("修改"))
        self.open_button.setText(_t("打开"))
        self.open_button.setToolTip(_t("在浏览器中打开"))
        self.delete_button.setText(_t("删除"))
        self.edit_button.setToolTip("" if self._editable else _t("这是别人发起的联合投稿，只有发起人能修改。"))

    def set_archive(self, archive: ArchiveSummary, editable: bool) -> None:
        """Show another archive in this row; lists reuse their rows instead of rebuilding them."""

        self.archive = archive
        self._editable = editable
        self.thumbnail.set_duration(archive.duration)
        self.title_label.setText(archive.title)
        self.title_label.setToolTip(archive.title)
        self.joint_badge.setVisible(archive.is_joint)
        self.reason_label.setText(archive.reject_reason)
        self.reason_label.setVisible(bool(archive.reject_reason))
        for (widget, _source), value in zip(self._stat_widgets, (archive.views, archive.danmaku,
                                                                archive.replies, archive.likes)):
            widget.set_value(value)
        self.edit_button.setEnabled(editable)
        self.open_button.setEnabled(bool(archive.bvid))
        self.delete_button.setEnabled(editable)
        self.retranslate()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self._restyle()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._restyle()
        super().leaveEvent(event)

    def _restyle(self) -> None:
        p = palette()
        background = p.table_row_hover if self._hovered else p.card_bg
        border = p.secondary_button_hover_border if self._hovered else p.card_border
        self.setStyleSheet(
            f"#PublishArchiveRow {{ background: {background}; border: 1px solid {border}; border-radius: 10px; }}"
        )


class EmptyState(QWidget):
    """Centered icon in a circle, a title and a hint, as on the download page."""

    def __init__(self, icon: FIF, title: str, hint: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon = icon
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 24, 0, 24)
        layout.setSpacing(8)
        layout.addStretch(1)
        self.icon_widget = IconWidget(icon, self)
        self.icon_widget.setFixedSize(40, 40)
        self.circle = QFrame(self)
        self.circle.setFixedSize(84, 84)
        circle_layout = QVBoxLayout(self.circle)
        circle_layout.setContentsMargins(0, 0, 0, 0)
        circle_layout.addWidget(self.icon_widget, 0, Qt.AlignmentFlag.AlignCenter)
        themed(self.circle, lambda: (
            f"QFrame {{ background: {palette().preview_bg}; border: 1px solid {palette().card_border};"
            " border-radius: 42px; }"
        ))
        layout.addWidget(self.circle, 0, Qt.AlignmentFlag.AlignHCenter)
        self.title_label = StrongBodyLabel(self)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title_label)
        self.hint_label = CaptionLabel(self)
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint_label.setWordWrap(True)
        themed(self.hint_label, lambda: f"color: {palette().text_hint}; background: transparent;")
        layout.addWidget(self.hint_label)
        layout.addStretch(1)
        self.set_text(title, hint)

    def set_text(self, title: str, hint: str = "", **values) -> None:
        bind_text(self.title_label.setText, CONTEXT, title, **values)
        if hint:
            bind_text(self.hint_label.setText, CONTEXT, hint, **values)
        else:
            self.hint_label.setText("")


class AvatarLabel(QWidget):
    """Round avatar; falls back to the first letter of the name on Bilibili blue."""

    def __init__(self, size: int = 34, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._pixmap = QPixmap()
        self._letter = ""

    def set_avatar(self, name: str, data: bytes = b"") -> None:
        pixmap = QPixmap()
        self._pixmap = pixmap if data and pixmap.loadFromData(data) else QPixmap()
        self._letter = name[:1].upper()
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        path = QPainterPath()
        path.addEllipse(rect)
        painter.setClipPath(path)
        if not self._pixmap.isNull():
            scaled = self._pixmap.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                         Qt.TransformationMode.SmoothTransformation)
            painter.drawPixmap(0, 0, scaled)
        else:
            painter.fillPath(path, QColor(BILIBILI_BLUE if self._letter else palette().text_disabled))
            painter.setPen(QColor("#FFFFFF"))
            font = QFont(painter.font())
            font.setBold(True)
            font.setPointSizeF(11)
            painter.setFont(font)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._letter or "B")
        painter.end()


def image_to_jpeg(image, max_width: int = 1920) -> bytes:
    """Encode a QImage as JPEG for upload, scaled down to ``max_width``."""

    from PyQt6.QtCore import QBuffer, QByteArray, QIODevice
    from PyQt6.QtGui import QImage

    if image.width() > max_width:
        image = image.scaledToWidth(max_width, Qt.TransformationMode.SmoothTransformation)
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.convertToFormat(QImage.Format.Format_RGB888).save(buffer, "JPEG", 92)
    buffer.close()
    return bytes(data)


def crop_to_aspect(data: bytes, width: int, height: int) -> bytes:
    """Centre-crop an encoded image to ``width:height`` and return it as JPEG; b"" if unreadable."""

    from PyQt6.QtGui import QImage

    image = QImage()
    if not data or not image.loadFromData(data):
        return b""
    target = width / height
    if image.width() / image.height() > target:
        crop_width = round(image.height() * target)
        image = image.copy((image.width() - crop_width) // 2, 0, crop_width, image.height())
    else:
        crop_height = round(image.width() / target)
        image = image.copy(0, (image.height() - crop_height) // 2, image.width(), crop_height)
    return image_to_jpeg(image)


class CollectionCard(QFrame):
    """A collection in the left-hand list: cover, title and episode count; click to select."""

    clicked = Signal()

    def __init__(self, collection, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.collection = collection
        self.setObjectName("PublishCollectionCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hovered = False
        self._selected = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 10, 12, 10)
        layout.setSpacing(12)
        self.thumbnail = ArchiveThumbnail(0, self, size=QSize(104, 65), icon=FIF.LIBRARY)
        layout.addWidget(self.thumbnail, 0, Qt.AlignmentFlag.AlignVCenter)
        column = QVBoxLayout()
        column.setSpacing(4)
        self.title_label = StrongBodyLabel(collection.title, self)
        self.title_label.setWordWrap(True)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        column.addWidget(self.title_label)
        meta = QHBoxLayout()
        meta.setSpacing(6)
        self.state_badge = StatusBadge(self)
        meta.addWidget(self.state_badge)
        self.meta_label = CaptionLabel(self)
        themed(self.meta_label, lambda: f"color: {palette().text_hint}; background: transparent;")
        meta.addWidget(self.meta_label)
        meta.addStretch(1)
        column.addLayout(meta)
        column.addStretch(1)
        layout.addLayout(column, 1)
        self.retranslate()
        self._restyle()

    def retranslate(self) -> None:
        collection = self.collection
        self.meta_label.setText(_t("{count} 个视频", count=collection.episode_count))
        if collection.state < 0:
            self.state_badge.set_badge(_t("未通过") if collection.reject_reason else _t("审核中"),
                                       KIND_COLORS[ARCHIVE_KIND_REJECTED if collection.reject_reason else ARCHIVE_KIND_REVIEWING])
        elif collection.is_end:
            self.state_badge.set_badge(_t("已完结"), KIND_COLORS[ARCHIVE_KIND_PRIVATE])
        else:
            self.state_badge.set_badge(_t("连载中"), KIND_COLORS[ARCHIVE_KIND_PUBLISHED])

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._restyle()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self._restyle()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._restyle()
        super().leaveEvent(event)

    def _restyle(self) -> None:
        p = palette()
        if self._selected:
            background, border = tint(p.accent_primary, 0.08), tint(p.accent_primary, 0.55)
        else:
            background = p.table_row_hover if self._hovered else p.card_bg
            border = p.secondary_button_hover_border if self._hovered else p.card_border
        self.setStyleSheet(
            f"#PublishCollectionCard {{ background: {background}; border: 1px solid {border}; border-radius: 10px; }}"
        )


class EpisodeRow(QFrame):
    """One archive inside a collection: position, titles and move/remove actions."""

    moveUpRequested = Signal()
    moveDownRequested = Signal()
    removeRequested = Signal()
    openRequested = Signal()

    def __init__(self, episode, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.episode = episode
        self.setObjectName("PublishEpisodeRow")
        # Never squeeze a row below its natural height: while a long collection is filled in
        # batches the scroll area would otherwise compress every row and stretch them back later.
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        themed(self, lambda: (
            f"#PublishEpisodeRow {{ background: {palette().card_bg}; border: 1px solid {palette().card_border};"
            " border-radius: 8px; }"
            f"#PublishEpisodeRow:hover {{ background: {palette().table_row_hover}; }}"
        ))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 6, 6)
        layout.setSpacing(10)
        self.index_label = QLabel(self)
        self.index_label.setFixedWidth(38)
        self.index_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        themed(self.index_label, lambda: (
            f"color: {palette().text_secondary}; background: {palette().table_header_bg}; border-radius: 6px;"
            " padding: 3px 0; font-weight: 600;"
        ))
        layout.addWidget(self.index_label, 0, Qt.AlignmentFlag.AlignVCenter)
        column = QVBoxLayout()
        column.setSpacing(1)
        self.title_label = BodyLabel(self)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        column.addWidget(self.title_label)
        self.detail_label = CaptionLabel(self)
        themed(self.detail_label, lambda: f"color: {palette().text_hint}; background: transparent;")
        column.addWidget(self.detail_label)
        layout.addLayout(column, 1)
        self.open_button = TransparentToolButton(FIF.LINK, self)
        self.up_button = TransparentToolButton(FIF.UP, self)
        self.down_button = TransparentToolButton(FIF.DOWN, self)
        self.remove_button = TransparentToolButton(FIF.DELETE, self)
        for button, signal in ((self.open_button, self.openRequested), (self.up_button, self.moveUpRequested),
                               (self.down_button, self.moveDownRequested), (self.remove_button, self.removeRequested)):
            button.setFixedSize(30, 30)
            button.clicked.connect(signal.emit)
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.set_episode(episode)
        self.retranslate()

    def set_episode(self, episode) -> None:
        """Show another episode in this row; the panel reuses rows instead of rebuilding them."""

        self.episode = episode
        title = episode.archive_title or episode.title
        self.title_label.setText(title)
        self.title_label.setToolTip(title)
        self.detail_label.setText(" · ".join(
            part for part in (episode.bvid, episode.title if episode.title != title else "") if part))

    def retranslate(self) -> None:
        self.open_button.setToolTip(_t("在浏览器中打开"))
        self.up_button.setToolTip(_t("上移"))
        self.down_button.setToolTip(_t("下移"))
        self.remove_button.setToolTip(_t("移出合集"))

    def set_index(self, index: int, total: int) -> None:
        self.index_label.setText(str(index + 1))
        self.up_button.setEnabled(index > 0)
        self.down_button.setEnabled(index < total - 1)
