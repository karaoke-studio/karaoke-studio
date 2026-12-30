"""Building blocks of the step 7 page, styled like the other workbench cards.

Colours are read from :func:`krok_helper.theme_workbench.palette` at paint or
restyle time so every piece follows light and dark themes.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Iterable, Sequence

from PyQt6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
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
    ListWidget,
    ScrollArea,
    PushButton,
    SearchLineEdit,
    StrongBodyLabel,
    TimePicker,
    ToolButton,
    TransparentPushButton,
    TransparentToolButton,
)
from qfluentwidgets.components.date_time.picker_base import PickerPanel
from strange_uta_game.frontend.fluent_widgets import ThemedMenuLineEdit

from krok_helper.qfluent_compat import vertical_scroll_area
from krok_helper.localization import bind_text, refresh_bound_text, tr
from krok_helper.ui_motion import TaskProgressBar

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

COLOR_VIDEO = "#2F6BFF"
COLOR_COVER = "#F04452"
COLOR_INFO = "#7C5CFF"
COLOR_DESC = "#2e9e5b"
COLOR_SETTINGS = "#c07f1a"
_PART_BADGE_COLORS = ("#2F6BFF", "#F04452", "#2e9e5b", "#c07f1a", "#7C5CFF")
TAG_SEPARATORS = ("，", "、", ";", "；", "\n", ",")


def publish_scroll(widget: QWidget, *, opaque: bool = False) -> ScrollArea:
    scroll = vertical_scroll_area()
    scroll.viewport().setAutoFillBackground(False)
    # The episode drag view needs WA_OpaquePaintEvent, which a stylesheet would clear.
    if not opaque:
        widget.setObjectName(widget.objectName() or f"PublishScroll{id(widget)}")
        widget.setStyleSheet(f"#{widget.objectName()} {{ background: transparent; }}")
    scroll.setWidget(widget)
    return scroll


SHADOW_SPREAD = 12
_SHADOW_EVENTS = frozenset((QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide))


def card_shadow_pixmap(size: QSize, ratio: float) -> QPixmap:
    """The soft shadow ``apply_card_shadow`` gives a card, painted once into a pixmap.

    Stacked rounded rectangles, each a little larger, fade from alpha 12 at the
    card's edge to nothing ``SHADOW_SPREAD`` pixels out, offset 2 px downwards.
    """

    spread = SHADOW_SPREAD
    pixmap = QPixmap(QSize(size.width() + 2 * spread, size.height() + 2 * spread) * ratio)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    card = QRectF(spread, spread + 2, size.width(), size.height())
    for step in range(spread, 0, -1):
        painter.setBrush(QColor(16, 24, 40, 1))
        painter.drawRoundedRect(card.adjusted(-step, -step, step, step), 8 + step, 8 + step)
    painter.end()
    return pixmap


class CardShadows(QObject):
    """Cached shadows that ``host`` paints under its child cards.

    A ``QGraphicsDropShadowEffect`` renders the card with all its children off screen and
    blurs it on every repaint, so a scrolled page of such cards repainted at ~30 ms a frame.
    Call ``paint`` from the host's ``paintEvent``; the host repaints when a card moves,
    resizes, shows or hides, since the shadow lies outside the card.
    """

    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self._host = host
        self._cards: list[QWidget] = []
        self._cache: dict[int, tuple[QSize, float, QPixmap]] = {}

    def add(self, card: QWidget) -> None:
        self._cards.append(card)
        card.installEventFilter(self)
        card.destroyed.connect(lambda *_: self._forget(card))
        self._host.update()

    def _forget(self, card: QWidget) -> None:
        self._cards = [known for known in self._cards if known is not card]
        self._cache.pop(id(card), None)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() in _SHADOW_EVENTS:
            self._host.update()
        return False

    def paint(self, painter: QPainter, exposed: QRect) -> None:
        ratio = self._host.devicePixelRatioF()
        spread = SHADOW_SPREAD
        for card in self._cards:
            if not card.isVisibleTo(self._host):
                continue
            rect = card.geometry()
            if not rect.adjusted(-spread, -spread, spread, spread).intersects(exposed):
                continue
            cached = self._cache.get(id(card))
            if cached is None or cached[0] != rect.size() or cached[1] != ratio:
                cached = self._cache[id(card)] = (rect.size(), ratio, card_shadow_pixmap(rect.size(), ratio))
            painter.drawPixmap(rect.x() - spread, rect.y() - spread, cached[2])


class CardShadowBody(QWidget):
    """A scroll body that paints cached shadows under the cards given to ``add_card_shadow``."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.card_shadows = CardShadows(self)

    def add_card_shadow(self, card: QWidget) -> None:
        self.card_shadows.add(card)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        self.card_shadows.paint(painter, event.rect())
        painter.end()


def picker_list(parent: QWidget, name: str) -> ListWidget:
    view = ListWidget(parent)
    view.setObjectName(name)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return view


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
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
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
    """One 分P: badge, editable title, file info and replace/reorder/remove buttons.

    ``replacing`` marks a local file standing in for an already submitted part; the row then
    offers to restore the original. Dropping one video file onto the row asks to replace it.
    """

    titleEdited = Signal(str)
    moveUpRequested = Signal()
    moveDownRequested = Signal()
    removeRequested = Signal()
    retryRequested = Signal()
    replaceRequested = Signal()
    restoreRequested = Signal()
    videoDropped = Signal(object)

    def __init__(self, title: str, detail: str, tooltip: str, uploaded: bool, parent: QWidget | None = None,
                 *, replacing: bool = False, extensions: Iterable[str] = ()) -> None:
        super().__init__(parent)
        self.setObjectName("PublishPartRow")
        self._index = self._total = 0
        self._detail = detail
        self._extensions = tuple(extensions)
        self._dragging = False
        self._editable = True
        self.setAcceptDrops(bool(self._extensions))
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
        self.title_edit.setAcceptDrops(False)  # let file drops anywhere on the row reach PartRow
        self.title_edit.setText(title)
        self.title_edit.setMaxLength(TITLE_MAX_LENGTH)
        self.title_edit.setClearButtonEnabled(False)
        self.title_edit.textEdited.connect(lambda text: self.titleEdited.emit(text.strip()))
        column.addWidget(self.title_edit)
        info = QHBoxLayout()
        info.setSpacing(6)
        icon = IconWidget(FIF.CLOUD if uploaded else FIF.VIDEO, self)
        icon.setFixedSize(14, 14)
        info.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.detail_label = CaptionLabel(detail, self)
        self.detail_label.setToolTip(tooltip)
        themed(self.detail_label, self._detail_qss)
        info.addWidget(self.detail_label, 1)
        column.addLayout(info)
        self.progress_host = QWidget(self)
        progress_row = QHBoxLayout(self.progress_host)
        progress_row.setContentsMargins(0, 2, 0, 0)
        progress_row.setSpacing(8)
        self.progress = TaskProgressBar(self.progress_host)
        self.progress.setRange(0, 1000)
        progress_row.addWidget(self.progress, 1, Qt.AlignmentFlag.AlignVCenter)
        self.progress_label = CaptionLabel(self.progress_host)
        detach_fluent(self.progress_label)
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

        self.restore_button = TransparentToolButton(FIF.RETURN, self)
        self.restore_button.setVisible(replacing)
        self.replace_button = TransparentToolButton(FIF.FOLDER, self)
        self.up_button = TransparentToolButton(FIF.UP, self)
        self.down_button = TransparentToolButton(FIF.DOWN, self)
        self.remove_button = TransparentToolButton(FIF.DELETE, self)
        for button, source, signal in (
            (self.restore_button, "恢复原视频", self.restoreRequested),
            (self.replace_button, "替换视频，或将视频拖到此分P", self.replaceRequested),
            (self.up_button, "上移", self.moveUpRequested),
            (self.down_button, "下移", self.moveDownRequested),
            (self.remove_button, "移除", self.removeRequested),
        ):
            button.setFixedSize(30, 30)
            bind_text(button.setToolTip, CONTEXT, source)
            button.clicked.connect(signal.emit)
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        themed(self, self._qss)

    def _qss(self) -> str:
        p = palette()
        if self._dragging:
            return (
                f"#PublishPartRow {{ background: {tint(p.accent_primary, 0.14)};"
                f" border: 2px dashed {p.accent_primary}; border-radius: 8px; }}"
            )
        return (
            f"#PublishPartRow {{ background: {p.table_header_bg}; border: 1px solid {p.card_border};"
            " border-radius: 8px; }"
        )

    def _detail_qss(self) -> str:
        color = palette().accent_primary if self._dragging else palette().text_hint
        return f"color: {color}; background: transparent;"

    def _set_dragging(self, dragging: bool) -> None:
        if dragging != self._dragging:
            self._dragging = dragging
            self.setStyleSheet(self._qss())
            self.detail_label.setStyleSheet(self._detail_qss())
            self.detail_label.setText(_t("松开即可替换此分P视频") if dragging else self._detail)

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

        self._editable = editable
        if not editable:
            self._set_dragging(False)
        self.title_edit.setEnabled(editable)
        self.restore_button.setEnabled(editable)
        self.replace_button.setEnabled(editable)
        self.up_button.setEnabled(editable and self._index > 0)
        self.down_button.setEnabled(editable and self._index < self._total - 1)
        self.remove_button.setEnabled(editable)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._editable and len(_dropped_files(event.mimeData(), self._extensions)) == 1:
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
        if self._editable and len(files) == 1:
            event.acceptProposedAction()
            self.videoDropped.emit(files[0])
        else:
            event.ignore()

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
        color = palette().error_text if failed else palette().text_secondary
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
        self._scaled: tuple[QSize, float, QPixmap] | None = None
        self._note = ""
        self._dragging = False
        self._init_clickable()
        self.setAcceptDrops(True)
        self.setFixedSize(size)

    def set_image(self, data: bytes, note: str = "") -> None:
        pixmap = QPixmap()
        self._pixmap = pixmap if data and pixmap.loadFromData(data) else QPixmap()
        self._scaled = None
        self._note = note
        self.update()

    def _restyle(self) -> None:
        self.update()

    def _scaled_pixmap(self, size: QSize) -> QPixmap:
        """The image fitted into ``size`` at device pixels, scaled once rather than on every paint."""

        ratio = self.devicePixelRatioF()
        cached = self._scaled
        if cached is None or cached[0] != size or cached[1] != ratio:
            scaled = self._pixmap.scaled(
                size * ratio, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            scaled.setDevicePixelRatio(ratio)
            cached = self._scaled = (size, ratio, scaled)
        return cached[2]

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
            scaled = self._scaled_pixmap(rect.size().toSize())
            size = scaled.deviceIndependentSize()
            painter.drawPixmap(
                QPointF(rect.x() + (rect.width() - size.width()) / 2, rect.y() + (rect.height() - size.height()) / 2),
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


class _InlineTagFlowLayout(QLayout):
    """Flow layout for the tag input box; the trailing line edit stretches to fill its row."""

    def __init__(self, parent: QWidget | None = None, *, h_spacing: int = 6, v_spacing: int = 5) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self._min_stretch_width = 130
        self._stretch_widget: QWidget | None = None

    def set_stretch_widget(self, widget: QWidget | None) -> None:
        self._stretch_widget = widget

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        margins = self.contentsMargins()
        line_h = 23
        for item in self._items:
            if item.widget() is None or not item.widget().isHidden():
                line_h = max(line_h, item.sizeHint().height())
        return QSize(margins.left() + margins.right() + self._min_stretch_width,
                     margins.top() + margins.bottom() + line_h)

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0
        row_items: list[tuple[QLayoutItem, int, int, int]] = []

        def flush_row() -> None:
            if test_only:
                return
            for item, ix, iw, ih in row_items:
                iy = y + max(0, (line_height - ih) // 2)
                item.setGeometry(QRect(ix, iy, iw, ih))

        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            hint = item.sizeHint()
            ih = max(23, hint.height())
            if widget is self._stretch_widget:
                remaining = effective.right() - x + 1
                if x > effective.x() and remaining < self._min_stretch_width:
                    flush_row()
                    row_items.clear()
                    x = effective.x()
                    y += line_height + self._v_spacing
                    line_height = 0
                    remaining = effective.width()
                iw = max(self._min_stretch_width, remaining)
                line_height = max(line_height, ih)
                row_items.append((item, x, iw, ih))
                x += iw + self._h_spacing
            else:
                iw = min(hint.width(), effective.width()) if effective.width() > 0 else hint.width()
                if x > effective.x() and x + iw - 1 > effective.right():
                    flush_row()
                    row_items.clear()
                    x = effective.x()
                    y += line_height + self._v_spacing
                    line_height = 0
                line_height = max(line_height, ih)
                row_items.append((item, x, iw, ih))
                x += iw + self._h_spacing

        flush_row()
        total_height = (y - rect.y()) + max(23, line_height) + margins.bottom()
        return max(33, total_height)


class _SelectedTagPill(QFrame):
    """Inline selected tag pill inside the tag input box (``[ tag × ]``)."""

    removed = Signal(str)

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PublishSelectedTagPill")
        self.text = text
        self.setFixedHeight(23)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 3, 0)
        layout.setSpacing(2)

        label = QLabel(text, self)
        label.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.close_button = QPushButton(self)
        self.close_button.setObjectName("PublishSelectedTagClose")
        self.close_button.setFixedSize(16, 16)
        self.close_button.setIconSize(QSize(8, 8))
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setFlat(True)
        self.close_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_button.setToolTip(_t("移除"))
        self.close_button.clicked.connect(lambda: self.removed.emit(self.text))
        layout.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.restyle()
        themed(self, self._qss)

    def _qss(self) -> str:
        p = palette()
        return (
            f"#PublishSelectedTagPill {{ background: {p.accent_primary}; border: none; border-radius: 5px; }}"
            f"#PublishSelectedTagPill QLabel {{ color: {p.on_accent}; background: transparent; font-size: 12px; }}"
            "#PublishSelectedTagClose { background: transparent; border: none; border-radius: 8px; padding: 0; }"
            f"#PublishSelectedTagClose:hover {{ background: {tint(p.on_accent, 0.18)}; }}"
        )

    def restyle(self) -> None:
        self.close_button.setIcon(FIF.CLOSE.icon(color=QColor(palette().on_accent)))
        self.close_button.setToolTip(_t("移除"))
        self.setStyleSheet(self._qss())


class _TagLineEdit(ThemedMenuLineEdit):
    """Borderless text input living inline after the selected tag pills."""

    backspaceOnEmpty = Signal()
    focusChanged = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PublishTagInlineInput")
        self.setFrame(False)
        self.setFixedHeight(23)
        themed(self, lambda: (
            f"#PublishTagInlineInput {{ background: transparent; border: none; padding: 0 4px;"
            f" color: {palette().text_primary}; font-size: 14px; }}"
        ))

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Backspace and not self.text():
            self.backspaceOnEmpty.emit()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        super().focusInEvent(event)
        self.focusChanged.emit(True)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self.focusChanged.emit(False)


class _TagInputBox(QFrame):
    """Fluent-styled input container holding selected tag pills inline before the text input."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PublishTagInputBox")
        self._focused = False
        self.setMinimumHeight(33)
        self.setCursor(Qt.CursorShape.IBeamCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.flow = _InlineTagFlowLayout(self, h_spacing=6, v_spacing=4)
        self.flow.setContentsMargins(6, 4, 6, 4)
        self.input = _TagLineEdit(self)
        self.input.focusChanged.connect(self._set_focused)
        self.flow.set_stretch_widget(self.input)
        self.flow.addWidget(self.input)
        themed(self, self._qss)

    def _set_focused(self, focused: bool) -> None:
        if focused != self._focused:
            self._focused = focused
            self.setStyleSheet(self._qss())

    def _qss(self) -> str:
        p = palette()
        if self._focused:
            return (
                f"#PublishTagInputBox {{ background: {p.input_bg}; border: 1px solid {p.input_border};"
                f" border-bottom: 2px solid {p.accent_primary}; border-radius: 5px; }}"
            )
        return (
            f"#PublishTagInputBox {{ background: {p.input_bg}; border: 1px solid {p.input_border};"
            f" border-bottom: 1px solid {p.input_border_hover}; border-radius: 5px; }}"
            f"#PublishTagInputBox:hover {{ border-color: {p.input_border_hover}; }}"
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.input.setFocus()
        super().mousePressEvent(event)

    def restyle(self) -> None:
        self.setStyleSheet(self._qss())


class _PinToggleButton(QAbstractButton):
    """Crisp custom-painted thumbtack button with unmistakable pinned vs unpinned states.

    Pinned: upright, filled thumbtack inside a solid high-contrast circular badge.
    Unpinned: tilted outline thumbtack with no badge fill.
    """

    def __init__(self, *, selected: bool = False, pinned: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._chip_selected = selected
        self._hovered = False
        self.setCheckable(True)
        self.setChecked(pinned)
        self.setFixedSize(20, 20)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_chip_selected(self, selected: bool) -> None:
        self._chip_selected = selected
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = palette()
        pinned = self.isChecked()
        accent = QColor(p.accent_primary)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QPointF(self.width() / 2.0, self.height() / 2.0)

        if pinned:
            badge_bg = QColor(p.on_accent) if self._chip_selected else QColor(accent)
            if self._hovered:
                if self._chip_selected:
                    badge_bg.setAlpha(235)
                else:
                    badge_bg = QColor(p.accent_hover)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(badge_bg)
            painter.drawEllipse(center, 9.0, 9.0)

            pin_color = accent if self._chip_selected else QColor(p.on_accent)
            painter.translate(center)
            # Upright filled thumbtack: cap + waist + flare + needle
            head = QPainterPath()
            head.moveTo(-3.2, -4.6)
            head.lineTo(3.2, -4.6)
            head.lineTo(3.2, -3.2)
            head.lineTo(2.0, -3.2)
            head.lineTo(2.4, 0.2)
            head.lineTo(3.8, 1.4)
            head.lineTo(-3.8, 1.4)
            head.lineTo(-2.4, 0.2)
            head.lineTo(-2.0, -3.2)
            head.lineTo(-3.2, -3.2)
            head.closeSubpath()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(pin_color)
            painter.drawPath(head)
            pen = QPen(pin_color, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(0.0, 1.2), QPointF(0.0, 5.2))
        else:
            if self._hovered:
                hover_bg = QColor(p.on_accent if self._chip_selected else p.accent_primary)
                hover_bg.setAlpha(45 if self._chip_selected else 26)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(hover_bg)
                painter.drawEllipse(center, 9.0, 9.0)
            outline = accent if self._hovered else QColor(p.text_hint)
            if self._chip_selected:
                outline = QColor(p.on_accent)
                outline.setAlpha(220 if self._hovered else 155)
            painter.translate(center)
            painter.rotate(38.0)
            pen = QPen(outline, 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            body = QPainterPath()
            body.moveTo(-2.8, -4.4)
            body.lineTo(2.8, -4.4)
            body.moveTo(-1.8, -4.4)
            body.lineTo(-2.2, 0.0)
            body.lineTo(-3.4, 1.3)
            body.lineTo(3.4, 1.3)
            body.lineTo(2.2, 0.0)
            body.lineTo(1.8, -4.4)
            painter.drawPath(body)
            painter.drawLine(QPointF(0.0, 1.4), QPointF(0.0, 5.0))
        painter.end()


class _PoolTagChip(QFrame):
    """Selectable + pinnable tag pill in the bar below the input box.

    Clicking the chip toggles whether the tag is selected (imported into this
    upload); clicking the left pin icon toggles persistence across restarts.
    """

    toggled = Signal(str)
    pinToggled = Signal(str, bool)
    dismissed = Signal(str)

    def __init__(
        self,
        text: str,
        *,
        selected: bool = False,
        pinned: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("PublishTagChip")
        self.text = text
        self.selected = selected
        self.pinned = pinned
        self.setFixedHeight(28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QHBoxLayout(self)
        show_dismiss = not pinned and not selected
        layout.setContentsMargins(4, 2, 4 if show_dismiss else 10, 2)
        layout.setSpacing(5)

        self.pin_button = _PinToggleButton(selected=selected, pinned=pinned, parent=self)
        self.pin_button.clicked.connect(self._on_pin_clicked)
        layout.addWidget(self.pin_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.label = QLabel(text, self)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.dismiss_button: QPushButton | None = None
        if show_dismiss:
            btn = QPushButton(self)
            btn.setObjectName("PublishTagDismissButton")
            btn.setFixedSize(16, 16)
            btn.setIconSize(QSize(8, 8))
            btn.setFlat(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda: self.dismissed.emit(self.text))
            layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            self.dismiss_button = btn

        self.restyle()
        themed(self, self._qss)

    def _on_pin_clicked(self, checked: bool) -> None:
        self.pinned = bool(checked)
        self.restyle()
        self.pinToggled.emit(self.text, self.pinned)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(pos):
            hit_pin = self.pin_button.geometry().contains(pos)
            hit_dismiss = self.dismiss_button is not None and self.dismiss_button.geometry().contains(pos)
            if not hit_pin and not hit_dismiss:
                self.toggled.emit(self.text)
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def _qss(self) -> str:
        p = palette()
        if self.selected:
            return (
                f"#PublishTagChip {{ background: {p.accent_primary};"
                f" border: 1px solid {p.accent_primary}; border-radius: 6px; }}"
                f"#PublishTagChip:hover {{ background: {p.accent_hover}; border-color: {p.accent_hover}; }}"
                f"#PublishTagChip QLabel {{ color: {p.on_accent}; background: transparent; font-size: 13px; }}"
            )
        if self.pinned:
            return (
                f"#PublishTagChip {{ background: {tint(p.accent_primary, 0.06)};"
                f" border: 1px solid {tint(p.accent_primary, 0.42)}; border-radius: 6px; }}"
                f"#PublishTagChip:hover {{ border-color: {p.accent_primary}; background: {tint(p.accent_primary, 0.12)}; }}"
                f"#PublishTagChip QLabel {{ color: {p.text_primary}; background: transparent; font-size: 13px; }}"
            )
        return (
            f"#PublishTagChip {{ background: {p.table_header_bg};"
            f" border: 1px dashed {p.card_border}; border-radius: 6px; }}"
            f"#PublishTagChip:hover {{ border-color: {p.accent_primary}; background: {tint(p.accent_primary, 0.06)}; }}"
            f"#PublishTagChip QLabel {{ color: {p.text_secondary}; background: transparent; font-size: 13px; }}"
            "#PublishTagDismissButton { background: transparent; border: none; border-radius: 8px; padding: 0; }"
            f"#PublishTagDismissButton:hover {{ background: {tint(p.text_hint, 0.18)}; }}"
        )

    def restyle(self) -> None:
        p = palette()
        self.pin_button.set_chip_selected(self.selected)
        self.pin_button.setToolTip(_t("已钉住，点击取消钉住") if self.pinned else _t("钉住标签，下次自动保留"))
        if self.dismiss_button is not None:
            self.dismiss_button.setIcon(FIF.CLOSE.icon(color=QColor(p.text_hint)))
            self.dismiss_button.setToolTip(_t("移除"))
        self.setToolTip(_t("点击取消选择") if self.selected else _t("点击导入到本次投稿"))
        self.setStyleSheet(self._qss())


class TagEditor(QWidget):
    """Bilibili-style inline tag input box + selectable/pinnable tag bar below."""

    tagsChanged = Signal()
    pinnedTagsChanged = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tags: list[str] = []  # selected tags imported into this upload
        self._pinned: list[str] = []  # persisted pinned tags
        self._pool_order: list[str] = []  # stable display order in the bottom tag bar
        self._selected_pills: list[_SelectedTagPill] = []
        self._chip_widgets: list[_PoolTagChip] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.input_box = _TagInputBox(self)
        self.input = self.input_box.input
        self.input.returnPressed.connect(self._commit_input)
        self.input.textEdited.connect(self._on_text_edited)
        self.input.backspaceOnEmpty.connect(self._remove_last_selected)
        row.addWidget(self.input_box, 1)

        self.counter = CaptionLabel(self)
        self.counter.setFixedHeight(33)
        self.counter.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        detach_fluent(self.counter)
        row.addWidget(self.counter, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(row)

        self._chips_host = QWidget(self)
        self._chips = FlowLayout(self._chips_host, needAni=False)
        self._chips.setContentsMargins(0, 0, 0, 0)
        self._chips.setHorizontalSpacing(6)
        self._chips.setVerticalSpacing(6)
        layout.addWidget(self._chips_host)
        self._render()

    def tags(self) -> list[str]:
        """Selected tags plus whatever is still typed in the box."""

        tags = list(self._tags)
        for tag in split_tags(self.input.text()):
            if tag not in tags:
                tags.append(tag)
        return tags

    def pinned_tags(self) -> list[str]:
        return list(self._pinned)

    def pool_tags(self) -> list[str]:
        """All tags shown in the bottom selector bar in stable order."""

        pool: list[str] = []
        for tag in (*self._pool_order, *self._pinned, *self._tags):
            if tag and tag not in pool:
                pool.append(tag)
        return pool

    def _ensure_in_pool(self, tag: str) -> None:
        if tag and tag not in self._pool_order:
            self._pool_order.append(tag)

    def set_pinned_tags(self, tags: Sequence[str], *, apply_to_current: bool = False) -> None:
        cleaned: list[str] = []
        for tag in tags:
            text = str(tag).strip()
            if text and text not in cleaned:
                cleaned.append(text)
                if len(cleaned) >= TAG_MAX_COUNT:
                    break
        self._pinned = cleaned
        for tag in self._pinned:
            self._ensure_in_pool(tag)
        changed = False
        if apply_to_current:
            for tag in self._pinned:
                if tag not in self._tags and len(self._tags) < TAG_MAX_COUNT:
                    self._tags.append(tag)
                    changed = True
        self._render()
        if changed:
            self.tagsChanged.emit()

    def toggle_select(self, tag: str) -> bool:
        """Toggle whether ``tag`` is imported into this upload. Returns the new selected state."""

        tag = tag.strip()
        if not tag:
            return False
        self._ensure_in_pool(tag)
        if tag in self._tags:
            self._tags.remove(tag)
            self._render()
            self.tagsChanged.emit()
            return False
        if len(self._tags) >= TAG_MAX_COUNT:
            return False
        self._tags.append(tag)
        self._render()
        self.tagsChanged.emit()
        return True

    def toggle_pin(self, tag: str, pinned: bool) -> None:
        """Toggle persistence for ``tag`` without deleting it from the current tag bar."""

        tag = tag.strip()
        if not tag:
            return
        self._ensure_in_pool(tag)
        if pinned:
            if tag not in self._pinned:
                if len(self._pinned) >= TAG_MAX_COUNT:
                    self._render()
                    return
                self._pinned.append(tag)
        elif tag in self._pinned:
            self._pinned.remove(tag)
        else:
            return
        self._render()
        self.pinnedTagsChanged.emit(list(self._pinned))

    def set_tags(self, tags: Sequence[str]) -> None:
        self._tags = []
        self._pool_order = list(self._pinned)
        for tag in tags:
            tag = tag.strip()
            if tag and tag not in self._tags and len(self._tags) < TAG_MAX_COUNT:
                self._tags.append(tag)
                self._ensure_in_pool(tag)
        self.input.clear()
        self._render()
        self.tagsChanged.emit()

    def reset_for_new_compose(self) -> None:
        """Clear selected and temporary tags while keeping pinned tags unselected in the bar."""

        self._tags = []
        self._pool_order = list(self._pinned)
        self.input.clear()
        self._render()
        self.tagsChanged.emit()

    def add_tag(self, tag: str) -> bool:
        tag = tag.strip()
        if not tag or tag in self._tags or len(self._tags) >= TAG_MAX_COUNT:
            return False
        self._tags.append(tag)
        self._ensure_in_pool(tag)
        self._render()
        self.tagsChanged.emit()
        return True

    def clear(self) -> None:
        self.set_tags([])

    def retranslate(self) -> None:
        self._render()

    def restyle(self) -> None:
        self.input_box.restyle()
        for pill in self._selected_pills:
            pill.restyle()
        for chip in self._chip_widgets:
            chip.restyle()
        self.counter.setStyleSheet(f"color: {palette().text_hint}; background: transparent;")

    def _dismiss_from_pool(self, tag: str) -> None:
        if tag in self._pinned or tag in self._tags:
            return
        if tag in self._pool_order:
            self._pool_order.remove(tag)
            self._render()

    def _deselect_from_box(self, tag: str) -> None:
        if tag in self._tags:
            self._tags.remove(tag)
            if tag not in self._pinned and tag in self._pool_order:
                self._pool_order.remove(tag)
            self._render()
            self.tagsChanged.emit()

    def _remove_last_selected(self) -> None:
        if self._tags:
            self._deselect_from_box(self._tags[-1])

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
        # 1. Inline selected pills inside the top input box
        flow = self.input_box.flow
        while flow.count():
            item = flow.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None and widget is not self.input:
                widget.hide()
                widget.deleteLater()
        self._selected_pills = []
        for tag in self._tags:
            pill = _SelectedTagPill(tag, self.input_box)
            pill.removed.connect(self._deselect_from_box)
            flow.addWidget(pill)
            self._selected_pills.append(pill)
        flow.addWidget(self.input)
        flow.invalidate()
        self.input_box.updateGeometry()

        # 2. Bottom selectable + pinnable tag bar
        for old in self._chip_widgets:
            old.hide()
        self._chips.takeAllWidgets()
        self._chip_widgets = []
        selected_set = set(self._tags)
        pinned_set = set(self._pinned)
        pool = self.pool_tags()
        for tag in pool:
            chip = _PoolTagChip(
                tag,
                selected=tag in selected_set,
                pinned=tag in pinned_set,
                parent=self._chips_host,
            )
            chip.toggled.connect(self.toggle_select)
            chip.pinToggled.connect(self.toggle_pin)
            chip.dismissed.connect(self._dismiss_from_pool)
            self._chips.addWidget(chip)
            self._chip_widgets.append(chip)
        self._chips_host.setVisible(bool(pool))

        full = len(self._tags) >= TAG_MAX_COUNT
        self.input.setEnabled(not full)
        self.input.setPlaceholderText(
            _t("已达到 {limit} 个标签上限", limit=TAG_MAX_COUNT) if full else _t("输入标签，按回车或逗号添加")
        )
        self.counter.setText(f"{len(self._tags)}/{TAG_MAX_COUNT}")
        self.counter.setStyleSheet(f"color: {palette().text_hint}; background: transparent;")


class AutoConfirmTimePicker(TimePicker):
    """TimePicker whose popup applies the scrolled time when dismissed by clicking outside.

    Clicking ✓ confirms as usual; clicking × or pressing Esc cancels without applying;
    clicking anywhere outside the popup commits the currently scrolled time.
    """

    def _showPanel(self) -> None:  # noqa: N802
        panel = PickerPanel(self)
        for column in self.columns:
            if column.isVisible():
                panel.addColumn(column.items(), column.width(), column.align())

        panel.setValue(self.panelInitialValue())
        panel.setResetEnabled(self.isRestEnabled())
        panel.setScrollButtonRepeatEnabled(self._isScrollButtonRepeatEnabled)
        panel.setSelectedBackgroundColor(
            self.lightSelectedBackgroundColor, self.darkSelectedBackgroundColor
        )

        resolved = False

        def mark_resolved(*_args) -> None:
            nonlocal resolved
            resolved = True

        panel.yesButton.clicked.connect(mark_resolved)
        panel.cancelButton.clicked.connect(mark_resolved)
        panel.resetButton.clicked.connect(mark_resolved)
        panel.confirmed.connect(mark_resolved)
        panel.confirmed.connect(self._onConfirmed)
        panel.resetted.connect(self.reset)
        panel.columnValueChanged.connect(
            lambda i, v: self._onColumnValueChanged(panel, i, v)
        )

        class _DismissFilter(QObject):
            def eventFilter(self, obj, event) -> bool:  # noqa: N802
                nonlocal resolved
                if obj is panel:
                    if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                        resolved = True
                    elif event.type() in (QEvent.Type.Hide, QEvent.Type.Close) and not resolved:
                        resolved = True
                        if panel.listWidgets and all(w.currentItem() is not None for w in panel.listWidgets):
                            panel.confirmed.emit(panel.value())
                return False

        dismiss_filter = _DismissFilter(panel)
        panel.installEventFilter(dismiss_filter)
        panel._krok_dismiss_filter = dismiss_filter
        self._active_panel = panel

        w = panel.vBoxLayout.sizeHint().width() - self.width()
        panel.exec(self.mapToGlobal(QPoint(-w // 2, -37 * 4)))


class SuggestedTagButton(QPushButton):
    def __init__(self, tag: str, *, selected: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(tag, parent)
        self.tag = tag
        self.selected = selected
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(28)
        themed(self, self._qss)

    def _qss(self) -> str:
        p = palette()
        if self.selected:
            return (
                "QPushButton {"
                f" background: {p.accent_primary}; border: 1px solid {p.accent_primary};"
                f" border-radius: 6px; padding: 0 11px; color: {p.on_accent}; font-size: 13px;"
                "}"
                f"QPushButton:hover {{ background: {p.accent_hover}; border-color: {p.accent_hover}; }}"
            )
        return (
            "QPushButton {"
            f" background: {p.table_header_bg}; border: 1px solid {p.card_border};"
            f" border-radius: 6px; padding: 0 11px; color: {p.text_secondary}; font-size: 13px;"
            "}"
            f"QPushButton:hover {{ border-color: {p.accent_primary}; color: {p.accent_primary};"
            f" background: {tint(p.accent_primary, 0.06)}; }}"
        )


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
                pill_fill, pill_text = accent, QColor(colors.on_accent)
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


class ArchiveSearchBox(SearchLineEdit):
    """Debounce typing, but apply Enter, the search button and clearing immediately."""

    keywordChanged = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.keyword = ""
        self.revision = 0
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.setInterval(350)
        self._delay.timeout.connect(self._apply)
        self.textChanged.connect(self._changed)
        self.returnPressed.connect(self._apply)
        self.searchSignal.connect(self._apply)
        bind_text(self.setPlaceholderText, CONTEXT, "搜索稿件标题或 BV 号")
        bind_text(self.setAccessibleName, CONTEXT, "搜索稿件标题或 BV 号")
        bind_text(self.searchButton.setAccessibleName, CONTEXT, "搜索稿件")
        bind_text(self.clearButton.setAccessibleName, CONTEXT, "清除搜索")

    def keyPressEvent(self, event) -> None:  # noqa: N802
        super().keyPressEvent(event)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()  # searching must not also click a picker's default button

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            refresh_bound_text(self)

    def _changed(self, text: str) -> None:
        if text.strip():
            self._delay.start()
        else:
            self._apply()

    def _apply(self) -> None:
        self._delay.stop()
        keyword = self.text().strip()
        if keyword != self.keyword:
            self.keyword = keyword
            self.revision += 1
            self.keywordChanged.emit()

    def reset_search(self) -> None:
        """Forget the previous account's search without requesting a page."""
        self._delay.stop()
        self.keyword = ""
        self.clear()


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
        self._kind = ARCHIVE_KIND_PUBLISHED
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        themed(self, self._qss)

    def set_badge(self, text: str, kind: str) -> None:
        self.setText(text)
        if self._kind != kind:
            self._kind = kind
            self.setStyleSheet(self._qss())

    def _qss(self) -> str:
        p = palette()
        fg, bg = {
            ARCHIVE_KIND_PUBLISHED: (p.success_text, p.success_bg),
            ARCHIVE_KIND_SCHEDULED: (p.processing_text, p.processing_bg),
            ARCHIVE_KIND_REVIEWING: (p.warning_text, p.warning_bg),
            ARCHIVE_KIND_REJECTED: (p.error_text, p.error_bg),
            ARCHIVE_KIND_PRIVATE: (p.text_secondary, p.progress_bg),
            "joint": ("#CEBAFF", "#382D52") if p.is_dark else ("#6036AC", "#F1EBFF"),
        }[self._kind]
        return (
            f"background: {bg}; color: {fg}; border-radius: 9px;"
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


class _ArchiveCover(ArchiveThumbnail):
    """Only management covers link to the video. Picker thumbnails stay passive."""

    def __init__(self, duration: int, parent: QWidget) -> None:
        super().__init__(duration, parent)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.openable = False

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not self.openable or not self.underMouse():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 145) if not self._pixmap.isNull() else QColor("#42464D"))
        center = self.rect().center()
        painter.drawEllipse(center, 20, 20)
        FIF.PLAY.icon(color=QColor("white")).paint(painter, QRect(center - QPoint(9, 9), QSize(18, 18)))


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
    templateRequested = Signal()

    def __init__(self, archive: ArchiveSummary, editable: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.archive = archive
        self.setObjectName("PublishArchiveRow")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(14)

        # Match the 100px stack of the three action buttons so the cover fills the row cleanly.
        self.thumbnail = _ArchiveCover(archive.duration, self)
        layout.addWidget(self.thumbnail, 0, Qt.AlignmentFlag.AlignVCenter)

        column = QVBoxLayout()
        column.setSpacing(4)
        self.title_label = StrongBodyLabel(self)
        detach_fluent(self.title_label)
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.title_label.setText(archive.title)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.title_label.setWordWrap(True)
        self.title_label.setToolTip(archive.title)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        column.addWidget(self.title_label)
        column.addStretch(1)  # status and time sit midway between the title and the numbers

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
        link = QHBoxLayout()
        link.setSpacing(2)
        self.bvid_label = CaptionLabel(self)
        self.bvid_label.setTextFormat(Qt.TextFormat.PlainText)
        self.bvid_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        themed(self.bvid_label, lambda: (
            f"CaptionLabel {{ color: {palette().text_hint}; background: transparent; }}"
            f"CaptionLabel:hover {{ color: {palette().result_accent_text}; }}"
        ))
        link.addWidget(self.bvid_label)
        self.link_button = TransparentToolButton(FIF.LINK, self)
        self.link_button.setFixedSize(22, 22)
        self.link_button.setIconSize(QSize(13, 13))
        self.link_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.link_button.clicked.connect(self._open)
        link.addWidget(self.link_button)
        meta.addLayout(link)
        meta.addStretch(1)
        column.addLayout(meta)

        self.reason_label = CaptionLabel(archive.reject_reason, self)
        self.reason_label.setWordWrap(True)
        themed(self.reason_label, lambda: f"color: {palette().error_text}; background: transparent;")
        self.reason_label.setVisible(bool(archive.reject_reason))
        column.addWidget(self.reason_label)
        column.addStretch(1)  # and the numbers line up with the bottom of the cover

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
        layout.addLayout(column, 1)

        actions = QVBoxLayout()
        actions.setSpacing(4)
        actions.addStretch(1)
        self.edit_button = PushButton(FIF.EDIT, "", self)
        self.edit_button.setEnabled(editable)
        self.edit_button.clicked.connect(self.editRequested.emit)
        self.template_button = TransparentPushButton(FIF.COPY, "", self)
        self.template_button.setEnabled(editable)
        self.template_button.clicked.connect(self.templateRequested.emit)
        self.delete_button = TransparentPushButton(FIF.DELETE, "", self)
        self.delete_button.setEnabled(editable)
        self.delete_button.clicked.connect(self.deleteRequested.emit)
        actions.addWidget(self.edit_button)
        actions.addWidget(self.template_button)
        actions.addWidget(self.delete_button)
        actions.addStretch(1)
        layout.addLayout(actions)

        # Let QLabel handle selection. Only the BV number doubles as a text link.
        self._selectable = [self.title_label, self.bvid_label, self.time_label, self.reason_label,
                            *(widget.label for widget, _source in self._stat_widgets)]
        for label in self._selectable:
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            label.setCursor(Qt.CursorShape.IBeamCursor)
        for target in (self.bvid_label, self.thumbnail):
            target.installEventFilter(self)
        self._press: tuple[QWidget, QPointF] | None = None
        self._quiet_until = 0.0
        self._pending_open = QTimer(self)
        self._pending_open.setSingleShot(True)
        self._pending_open.timeout.connect(self._open)

        self._editable = editable
        self._sync_openable()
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
        self.status_badge.set_badge(state, archive.kind)
        self.joint_badge.set_badge(_t("联合投稿"), "joint")
        if archive.kind == ARCHIVE_KIND_SCHEDULED and archive.dtime:
            when = _t("定时 {time}", time=format_time(archive.dtime))
        elif archive.ptime:
            when = _t("发布于 {time}", time=format_time(archive.ptime))
        else:
            when = ""
        self.time_label.setText(when)
        self.time_label.setVisible(bool(when))
        self.bvid_label.setText(archive.bvid)
        hint = _t("在浏览器中打开") if archive.bvid else ""
        self.link_button.setAccessibleName(hint)
        for target in (self.thumbnail, self.bvid_label, self.link_button):
            target.setToolTip(hint)
        for widget, source in self._stat_widgets:
            widget.setToolTip(_t(source))
        self.edit_button.setText(_t("修改"))
        self.delete_button.setText(_t("删除"))
        self.template_button.setText(_t("用作模板"))
        self.template_button.setToolTip(_t("用这个稿件的标题、分区、标签、简介和发布设置新建投稿；已添加的视频和封面会保留。"))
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
        self.template_button.setEnabled(editable)
        self.delete_button.setEnabled(editable)
        self._pending_open.stop()
        self._sync_openable()
        self.retranslate()

    def _sync_openable(self) -> None:
        self._press = None
        self._quiet_until = 0.0
        enabled = bool(self.archive.bvid)
        self.bvid_label.setVisible(enabled)
        self.link_button.setVisible(enabled)
        self.bvid_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.thumbnail.openable = enabled
        self.thumbnail.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
        self.thumbnail.update()

    def _open(self) -> None:
        self._pending_open.stop()
        if self.archive.bvid:
            self.openRequested.emit()

    def _on_link(self, target: QWidget, point: QPointF) -> bool:
        return bool(self.archive.bvid) and target.rect().contains(point.toPoint())

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        kind = event.type()
        if watched is self.bvid_label and kind in (QEvent.Type.Enter, QEvent.Type.Leave):
            font = watched.font()
            font.setUnderline(kind == QEvent.Type.Enter)
            watched.setFont(font)

        if kind == QEvent.Type.MouseButtonDblClick:
            self._pending_open.stop()
            self._press = None
            self._quiet_until = time.monotonic() + QApplication.doubleClickInterval() / 1000
        elif kind == QEvent.Type.MouseButtonPress:
            self._pending_open.stop()
            self._press = None
            if event.button() == Qt.MouseButton.LeftButton and self._on_link(watched, event.position()):
                if watched is self.thumbnail or not any(label.hasSelectedText() for label in self._selectable):
                    self._press = watched, event.globalPosition()
        elif kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            press, self._press = self._press, None
            if (press and press[0] is watched and self._on_link(watched, event.position())
                    and (event.globalPosition() - press[1]).manhattanLength() < QApplication.startDragDistance()):
                if watched is self.thumbnail:
                    self._open()
                elif not watched.hasSelectedText() and time.monotonic() >= self._quiet_until:
                    self._pending_open.start(QApplication.doubleClickInterval())
        return False

    def hideEvent(self, event) -> None:  # noqa: N802
        self._pending_open.stop()
        self._press = None
        super().hideEvent(event)

    def _restyle(self) -> None:
        p = palette()
        self.title_label.setStyleSheet(f"color: {p.text_primary}; background: transparent;")
        self.setStyleSheet(
            f"#PublishArchiveRow {{ background: {p.card_bg}; border: 1px solid {p.card_border}; border-radius: 10px; }}"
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
                                       ARCHIVE_KIND_REJECTED if collection.reject_reason else ARCHIVE_KIND_REVIEWING)
        elif collection.is_end:
            self.state_badge.set_badge(_t("已完结"), ARCHIVE_KIND_PRIVATE)
        else:
            self.state_badge.set_badge(_t("连载中"), ARCHIVE_KIND_PUBLISHED)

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
