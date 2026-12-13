from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QObject, QRectF, QSize, QSignalBlocker, QThread, Qt, QTimer, QUrl, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QDesktopServices, QFont, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidgetItem,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    LineEdit,
    RoundMenu,
    Action,
    ScrollArea as FluentScrollArea,
    SubtitleLabel,
    TableWidget,
    Theme,
    ToolButton,
    ToolTipPosition,
    TransparentToolButton,
)
from krok_helper.ui_motion import ActionButton as PushButton, PrimaryActionButton as PrimaryPushButton
from krok_helper.messages import SourceMessage, exception_message
from krok_helper.background_throttle import UiActivityGuard, ui_active
from krok_helper.localization import LocalizedText, bind_text, bound_widget, refresh_bound_text, tr
from krok_helper.qfluent_compat import (
    ask_fluent_confirm,
    exec_modeless_dialog,
    install_fluent_tooltip,
    resolve_fluent_dialog_parent,
    show_fluent_info,
)
from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.ui_kit import StyledComboBox
from krok_helper.project_folder import current_project_folder
from krok_helper.windows import open_in_explorer


log = logging.getLogger(__name__)

from .download_widgets import ComboTextFit, DownloadDelegate, LinkInput, PreviewLabel, VideoCover, VideoDetailBody
from .bilibili_auth import BilibiliQrLoginService, QrLoginStatus, QrLoginTicket
from .cookie_manager import BilibiliAccountProfile, CookieManager
from .download_task import (
    DEFAULT_TIMEOUT,
    DownloadOptions,
    AudioTrackOption,
    DownloadTask,
    FormatOption,
    NAMING_RULE_CUSTOM,
    NAMING_RULE_TITLE,
    NAMING_RULE_TITLE_UPLOADER,
    SOURCE_BILIBILI,
    SOURCE_YOUTUBE,
    TASK_STATUS_CANCELLED,
    TASK_STATUS_COMPLETED,
    TASK_STATUS_DOWNLOADING,
    TASK_STATUS_FAILED,
    TASK_STATUS_WAITING,
    TIMEOUT_CHOICES,
    VideoInfo,
)
from .format_parser import apply_audio_track, format_bytes
from .video_logic import (
    classify_existing_task,
    find_existing_task_for_info,
    find_matching_format,
    select_default_format,
    video_identity_keys,
)
from .ytdlp_service import DownloadCancelledError, VideoDownloadError, YtDlpService


# 作品文件夹记录「本作品手动选过的输出目录」时用的键。
DOWNLOAD_OUTPUT_KEY = "download"


def _t(source: str, /, **values) -> str:
    text = tr("Download", source)
    return text.format(**values) if values else text


def _download_message(message: str) -> LocalizedText:
    if isinstance(message, SourceMessage):
        return message.format_with(lambda source, /, **fields: LocalizedText("DownloadError", source, **fields))
    return LocalizedText("DownloadError", message)


def _caption(widget):
    return bound_widget(widget, "Download")


def _file_size(size: int | None, *, estimated: bool = False) -> str:
    display = format_bytes(size)
    return _t("约 {size}", size=display) if estimated and display != "-" else display


def _resolution_label(value: str) -> str:
    return value.format_with(_t) if isinstance(value, SourceMessage) else value


def _format_label(option: FormatOption) -> str:
    # FormatParser owns these labels. Provider IDs, quality descriptions and
    # codec names remain the original metadata.
    if option.format_label == "最佳质量":
        return _t("最佳质量")
    if option.format_label.endswith(" + 音频"):
        container = option.format_label.removesuffix(" + 音频")
        return _t("{format} + 音频", format=_t("视频") if container == "视频" else container)
    return _t("默认") if option.format_label == "默认" else option.format_label


def _create_delete_button(tooltip: str) -> ToolButton:
    """纯图标的删除按钮。

    必须是 ``ToolButton`` —— ``PushButton(icon, "")`` 会按"图标 + 文字"整体居中，
    文字为空时仍占位，图标于是被挤得偏右（两个垃圾桶看起来歪的就是这个原因）。
    """
    button = TransparentToolButton(FIF.DELETE)
    button.setFixedSize(30, 30)
    bind_text(button.setToolTip, "Download", tooltip)
    bind_text(button.setAccessibleName, "Download", tooltip)
    install_fluent_tooltip(button, 300, ToolTipPosition.TOP)
    from qfluentwidgets import setCustomStyleSheet
    from krok_helper.theme_workbench import color_scheme

    def hover(p):
        return f"TransparentToolButton:enabled:hover {{ background: {p.error_bg}; }}"

    colors = color_scheme()
    setCustomStyleSheet(button, hover(colors.light_palette), hover(colors.dark_palette))
    return button


DEFAULT_CUSTOM_TEMPLATE = "{title}"
CONCURRENT_COUNT_OPTIONS = ("1", "2", "3", "4", "5")
TIMEOUT_OPTIONS = tuple(str(value) for value in TIMEOUT_CHOICES)
RETRY_COUNT_OPTIONS = ("1", "2", "3", "4", "5")
# 「视频信息与下载设置」折叠后仅保留标题栏；另外两个面板严格复用此高度。
VIDEO_INFO_COLLAPSED_HEIGHT = 64
DEFAULT_MAIN_SPLITTER_SIZES = (320, 1100)
SPLITTER_SAVE_DELAY_MS = 300
DOWNLOAD_TABLE_ROW_HEIGHT = 62
DOWNLOAD_TABLE_ACTION_COLUMN = 6
DOWNLOAD_PROGRESS_REFRESH_MS = 100
TASK_SWITCH_TITLE_PIXELS = 420
PLATFORM_STATUS_LOGGED_IN = "#22c55e"
PLATFORM_STATUS_LOGGED_OUT = "#f43f5e"
PLATFORM_STATUS_PENDING = "#b45309"
DOWNLOAD_TABLE_FIXED_WIDTHS = {0: 114, 4: 178, 6: 134}
TASK_FILTERS = ("全部任务", TASK_STATUS_WAITING, TASK_STATUS_DOWNLOADING, TASK_STATUS_COMPLETED,
                TASK_STATUS_FAILED, TASK_STATUS_CANCELLED)


def _tool(icon, source: str) -> ToolButton:
    button = ToolButton(icon)
    button.setFixedSize(32, 32)
    bind_text(button.setToolTip, "Download", source)
    bind_text(button.setAccessibleName, "Download", source)
    return button


def format_duration(seconds: float | None) -> str:
    if seconds is None or seconds <= 0:
        return "-"
    total_seconds = int(round(seconds))
    minutes, remain = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{remain:02d}"
    return f"{minutes}:{remain:02d}"


def format_speed(speed: float | int | None) -> str:
    if not speed or speed <= 0:
        return ""
    return f"{format_bytes(int(speed))}/s"


class PanelCard(QFrame):
    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        surface: str = "structure",
        radius: int = 12,
        padding: tuple[int, int, int, int] = (16, 16, 16, 16),
        spacing: int = 12,
    ) -> None:
        super().__init__(parent)
        if surface not in {"structure", "work"}:
            raise ValueError(f"Unknown panel surface: {surface}")
        self._padding = padding
        self._spacing = spacing
        self.setObjectName("PanelCard")
        self.setProperty("surfaceRole", surface)
        from krok_helper.theme_workbench import themed_container

        themed_container(self, lambda selector, p: self._panel_qss(surface, radius, selector, p))
        if surface == "work":
            from krok_helper.ui_kit import apply_card_shadow

            apply_card_shadow(self, alpha=16, blur_radius=18, y_offset=3)

    @staticmethod
    def _panel_qss(surface: str, radius: int, selector: str, p) -> str:
        structural = surface == "structure"
        background = p.structural_panel_bg if structural else p.panel_bg
        border = p.structural_panel_border if structural else p.panel_border
        edges = p.structural_edge_qss if structural else p.work_panel_edge_qss
        return f"""
            QFrame#PanelCard{selector} {{
                background: {background};
                border: 1px solid {border};
                {edges}
                border-radius: {radius}px;
            }}
        """

    def create_vbox(self) -> QVBoxLayout:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*self._padding)
        layout.setSpacing(self._spacing)
        return layout

    def create_hbox(self) -> QHBoxLayout:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(*self._padding)
        layout.setSpacing(self._spacing)
        return layout

    def create_grid(self) -> QGridLayout:
        layout = QGridLayout(self)
        layout.setContentsMargins(*self._padding)
        layout.setHorizontalSpacing(self._spacing)
        layout.setVerticalSpacing(self._spacing)
        return layout


class ClickableFrame(QFrame):
    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("QFrame { background: transparent; border: 0; }")

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class AdaptiveStackedWidget(QStackedWidget):
    def sizeHint(self):  # noqa: N802
        current = self.currentWidget()
        if current is not None:
            return current.sizeHint()
        return super().sizeHint()

    def minimumSizeHint(self):  # noqa: N802
        current = self.currentWidget()
        if current is not None:
            return current.minimumSizeHint()
        return super().minimumSizeHint()

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        super().setCurrentIndex(index)
        self.updateGeometry()


class ExpandablePanelCard(PanelCard):
    def __init__(
        self,
        title: str,
        parent: QWidget | None = None,
        *,
        expanded: bool = True,
        radius: int = 12,
        padding: tuple[int, int, int, int] = (16, 16, 16, 16),
        spacing: int = 12,
    ) -> None:
        super().__init__(parent, surface="work", radius=radius, padding=padding, spacing=spacing)
        self._expanded = expanded

        outer_layout = self.create_vbox()
        outer_layout.setSpacing(0)

        self.header = ClickableFrame(self)
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)

        self.title_label = QLabel(title)
        self.title_label.setProperty("panelTitle", True)
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        header_layout.addWidget(self.title_label, 1)

        self.toggle_button = TransparentToolButton(self.header)
        self.toggle_button.setFixedSize(28, 28)
        header_layout.addWidget(self.toggle_button, 0, Qt.AlignmentFlag.AlignRight)

        self.content_widget = QWidget(self)
        self.content_widget.setStyleSheet("background: transparent; border: 0;")
        self.content_widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.content_layout = QVBoxLayout(self.content_widget)
        self.content_layout.setContentsMargins(0, 12, 0, 0)
        self.content_layout.setSpacing(spacing)

        outer_layout.addWidget(self.header)
        outer_layout.addWidget(self.content_widget)

        self.header.clicked.connect(self.toggle_expanded)
        self.toggle_button.clicked.connect(self.toggle_expanded)
        self.set_expanded(expanded)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self.content_widget.setVisible(expanded)
        icon = FIF.CHEVRON_DOWN_MED if expanded else FIF.CHEVRON_RIGHT_MED
        self.toggle_button.setIcon(icon)

    def toggle_expanded(self) -> None:
        self.set_expanded(not self._expanded)


class QrPlaceholder(QLabel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(210, 210)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pixmap = QPixmap()
        self._placeholder_icons = {False: FIF.QRCODE.icon(Theme.LIGHT), True: FIF.QRCODE.icon(Theme.DARK)}
        self._message = "正在准备二维码…"
        self._login_url = ""

    def set_qr_image(self, image_bytes: bytes, login_url: str) -> None:
        self._login_url = login_url
        if image_bytes and self._pixmap.loadFromData(image_bytes):
            self.update()
            return
        self._pixmap = QPixmap()
        self._message = "二维码生成失败，点击在浏览器中打开"
        self.update()

    def set_message(self, message: str, login_url: str = "") -> None:
        if login_url:
            self._login_url = login_url
        self._message = message or "请点击刷新状态重新生成二维码"
        self._pixmap = QPixmap()
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._login_url
            and self.rect().contains(event.position().toPoint())
        ):
            QDesktopServices.openUrl(QUrl(self._login_url))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        from krok_helper.theme_workbench import palette

        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        p = palette()
        # 仅真实二维码保留白底和静区，检查登录时不亮起整块白色占位图。
        painter.setPen(QPen(QColor(p.input_border), 1))
        painter.setBrush(QColor(p.input_bg if self._pixmap.isNull() else "#FFFFFF"))
        painter.drawRoundedRect(rect, 18, 18)

        if not self._pixmap.isNull():
            qr_rect = rect.adjusted(16, 16, -16, -16)
            scaled = self._pixmap.scaled(
                qr_rect.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            target_x = int(qr_rect.center().x() - scaled.width() / 2)
            target_y = int(qr_rect.center().y() - scaled.height() / 2)
            painter.drawPixmap(target_x, target_y, scaled)
            return

        painter.setOpacity(0.45)
        self._placeholder_icons[p.is_dark].paint(painter, rect.adjusted(70, 47, -70, -93))
        painter.setOpacity(1)

        painter.setPen(QColor(p.text_secondary))
        font = QFont(self.font())
        font.setPointSize(10)
        painter.setFont(windows_ui_font(font, device=self))
        painter.drawText(rect.adjusted(12, 124, -12, -8),
                         Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, _t(self._message))


class AvatarLabel(QLabel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(72, 72)
        self._pixmap = QPixmap()
        self._fallback_text = "B"

    def set_avatar(self, image_bytes: bytes, fallback_text: str) -> None:
        self._fallback_text = (fallback_text or "B").strip()[:1].upper() or "B"
        self._pixmap = QPixmap()
        if image_bytes:
            self._pixmap.loadFromData(image_bytes)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor("#dbeafe"), 1))
        painter.setBrush(QColor("#eff6ff"))
        painter.drawEllipse(rect)

        if not self._pixmap.isNull():
            scaled = self._pixmap.scaled(
                rect.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.setClipPath(self._build_clip_path(rect))
            painter.drawPixmap(
                int(rect.center().x() - scaled.width() / 2),
                int(rect.center().y() - scaled.height() / 2),
                scaled,
            )
            painter.setClipping(False)
            return

        painter.setPen(QColor("#2563eb"))
        font = self.font()
        font.setPointSize(24)
        font.setBold(True)
        painter.setFont(windows_ui_font(font))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._fallback_text)

    def _build_clip_path(self, rect):
        from PyQt6.QtGui import QPainterPath

        path = QPainterPath()
        path.addEllipse(QRectF(rect))
        return path


class MiniAvatarLabel(QLabel):
    def __init__(self, text: str, color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(30, 30)
        self._text = text
        self._color = color
        self._pixmap = QPixmap()

    def set_avatar(self, image_bytes: bytes, fallback_text: str, color: str = "#38bdf8") -> None:
        self._text = (fallback_text or "B").strip()[:1].upper() or "B"
        self._color = color
        self._pixmap = QPixmap()
        if image_bytes:
            self._pixmap.loadFromData(image_bytes)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._color))
        painter.drawEllipse(rect)

        if not self._pixmap.isNull():
            scaled = self._pixmap.scaled(
                rect.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            from PyQt6.QtGui import QPainterPath

            path = QPainterPath()
            path.addEllipse(QRectF(rect))
            painter.setClipPath(path)
            painter.drawPixmap(
                int(rect.center().x() - scaled.width() / 2),
                int(rect.center().y() - scaled.height() / 2),
                scaled,
            )
            painter.setClipping(False)
            return

        painter.setPen(QColor("white"))
        font = self.font()
        font.setPointSize(10)
        font.setBold(True)
        painter.setFont(windows_ui_font(font))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._text)


@dataclass(slots=True)
class ParsedBatch:
    infos: list[VideoInfo]
    errors: list[str]
    groups: list["ParsedVideoGroup"] | None = None
    failed_urls: tuple[str, ...] = ()


@dataclass(slots=True)
class ParsedVideoGroup:
    source_url: str
    infos: list[VideoInfo]


class ParseLinksWorker(QThread):
    batchFinished = Signal(object)

    def __init__(
        self,
        urls: list[str],
        cookie_files_by_source: dict[str, str],
        app_settings=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._urls = urls
        self._cookie_files_by_source = cookie_files_by_source
        self._service = YtDlpService(app_settings=app_settings)

    def run(self) -> None:  # noqa: D401
        log.info("开始解析视频链接 count=%s", len(self._urls))
        infos: list[VideoInfo] = []
        groups: list[ParsedVideoGroup] = []
        errors: list[str] = []
        failed_urls = []
        for url in self._urls:
            source = "unknown"
            try:
                source = self._service.detect_source(url)
                cookie_file = self._cookie_files_by_source.get(source, "")
                parsed_infos = self._service.extract_infos(url, cookie_file)
            except Exception as exc:  # noqa: BLE001
                log.exception("视频链接解析失败 source=%s", source)
                failed_urls.append(url)
                errors.append(LocalizedText("Download", "{url}：{error}", url=url,
                                            error=_download_message(exception_message(exc))))
                continue
            infos.extend(parsed_infos)
            groups.append(ParsedVideoGroup(source_url=url, infos=parsed_infos))
        log.info("视频链接解析结束 videos=%s errors=%s", len(infos), len(errors))
        self.batchFinished.emit(ParsedBatch(infos=infos, errors=errors, groups=groups, failed_urls=tuple(failed_urls)))


class DownloadWorker(QThread):
    progressChanged = Signal(str, object)
    taskSucceeded = Signal(str)
    taskFailed = Signal(str, object)
    taskCancelled = Signal(str)

    def __init__(self, task: DownloadTask, options: DownloadOptions, app_settings=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._task = task
        self._options = options
        self._service = YtDlpService(app_settings=app_settings)

    def run(self) -> None:  # noqa: D401
        if self._task.cancel_requested:
            log.info("下载任务开始前已取消 task_id=%s", self._task.task_id)
            self.taskCancelled.emit(self._task.task_id)
            return
        log.info(
            "下载任务开始 task_id=%s source=%s title=%r save_dir=%s",
            self._task.task_id,
            self._task.source,
            self._task.title,
            self._options.save_dir,
        )
        try:
            self._service.download(
                self._task,
                self._options,
                lambda payload: self.progressChanged.emit(self._task.task_id, payload),
            )
        except DownloadCancelledError:
            log.info("下载任务已取消 task_id=%s", self._task.task_id)
            self.taskCancelled.emit(self._task.task_id)
            return
        except Exception as exc:  # noqa: BLE001
            log.exception("下载任务失败 task_id=%s", self._task.task_id)
            self.taskFailed.emit(self._task.task_id, exception_message(exc))
            return
        log.info("下载任务完成 task_id=%s output=%s", self._task.task_id, self._task.local_file)
        self.taskSucceeded.emit(self._task.task_id)


class CookieImportWorker(QThread):
    importSucceeded = Signal(str)
    importFailed = Signal(object)

    def __init__(self, cookie_manager: CookieManager, platform: str, browser: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cookie_manager = cookie_manager
        self._platform = platform
        self._browser = browser

    def run(self) -> None:  # noqa: D401
        log.info("开始从浏览器导入 Cookie platform=%s browser=%s", self._platform, self._browser)
        try:
            path = self._cookie_manager.import_from_browser(self._platform, self._browser)
        except Exception as exc:  # noqa: BLE001
            log.exception("从浏览器导入 Cookie 失败 platform=%s browser=%s", self._platform, self._browser)
            self.importFailed.emit(exception_message(exc))
            return
        log.info("从浏览器导入 Cookie 完成 platform=%s path=%s", self._platform, path)
        self.importSucceeded.emit(str(path))


class YtDlpUpdateWorker(QThread):
    updateSucceeded = Signal(str, object)
    updateFailed = Signal(object)

    def __init__(self, app_settings=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._app_settings = app_settings

    def run(self) -> None:  # noqa: D401
        service = YtDlpService(app_settings=self._app_settings)
        log.info("开始检查并更新 yt-dlp")
        try:
            before_version = service.get_ytdlp_version()
            update_output = service.update_ytdlp()
            after_version = service.get_ytdlp_version()
            latest_version = service.get_latest_ytdlp_version()
        except Exception as exc:  # noqa: BLE001
            log.exception("yt-dlp 更新失败")
            self.updateFailed.emit(exception_message(exc))
            return
        if service.normalize_version(after_version) != service.normalize_version(latest_version):
            log.warning(
                "yt-dlp 更新后版本仍不匹配 current=%s latest=%s",
                after_version,
                latest_version,
            )
            self.updateFailed.emit(
                SourceMessage(
                    "yt-dlp 更新命令已执行，但当前实际使用的版本仍不是最新版：{active}，最新版 {latest}。\n请检查 PATH 中的 yt-dlp 是否来自另一个 Python 环境。",
                    active=after_version, latest=latest_version,
                )
            )
            return
        version_text = after_version if before_version == after_version else f"{before_version} → {after_version}"
        log.info("yt-dlp 更新完成 version=%s", version_text)
        self.updateSucceeded.emit(version_text, update_output)


class BilibiliQrLoginWorker(QObject):
    """扫码网络请求可阻塞于 DNS，页面仅持有结果信号，不持有网络 QThread。"""

    resultReady = Signal(object)

    def __init__(self, cookie_manager: CookieManager, parent: QWidget) -> None:
        super().__init__(parent)
        self._cookie_manager = cookie_manager
        self._cancelled = threading.Event()
        self._delivery_lock = threading.Lock()
        parent.destroyed.connect(self.stop)

    def start(self) -> None:
        threading.Thread(target=self._run, name="krok-bilibili-qr-login", daemon=True).start()

    def stop(self) -> None:
        # 锁只保护投递，不覆盖网络 I/O。返回后，后台线程不会再访问 Qt 对象。
        with self._delivery_lock:
            self._cancelled.set()

    def _post(self, result: object) -> None:
        with self._delivery_lock:
            if not self._cancelled.is_set():
                self.resultReady.emit(result)

    def _run(self) -> None:
        """复用后台登录探测的守护线程模式；所有界面更新和 Cookie 落盘都交回主线程。"""
        try:
            service = BilibiliQrLoginService(self._cookie_manager)
            ticket = service.request_qr_ticket()
            self._post(ticket)
            while not self._cancelled.is_set():
                status = service.poll_login(ticket.qrcode_key, save_cookies=False)
                if status.success:
                    self._post(service)
                    break
                self._post(status)
                if status.code == 86038 or self._cancelled.wait(1.8):
                    break
        except Exception as exc:  # noqa: BLE001
            log.exception("哔哩哔哩扫码登录失败")
            self._post(str(exc))
        finally:
            self._post(None)


@dataclass(frozen=True)
class BilibiliLoginCheck:
    profile: BilibiliAccountProfile | None
    logged_in: bool


def probe_bilibili_login(cookie_manager: CookieManager) -> BilibiliLoginCheck:
    """Network-bound; never call on the GUI thread (DNS ignores urllib timeouts)."""
    profile = cookie_manager.get_account_profile()
    if profile is not None:
        return BilibiliLoginCheck(profile, True)
    return BilibiliLoginCheck(None, cookie_manager.check_login_status())


class VideoDownloadPage(QWidget):
    settingsChanged = Signal()
    # The saved Bilibili cookies now belong to another account, or to none (QR sign-in, sign-out).
    bilibiliAccountChanged = Signal()
    _bilibiliLoginChecked = Signal(int, object)

    def __init__(self, settings, save_settings: Callable[[], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self._save_settings = save_settings
        self.cookie_manager = CookieManager(getattr(settings, "video_download_cookie_path", ""), app_settings=settings)
        from .youtube_login_controller import YouTubeLoginController
        self._youtube_login = YouTubeLoginController(self.cookie_manager, self)
        self._youtube_login.succeeded.connect(self._handle_youtube_cookie_import_succeeded)
        self._youtube_login.failed.connect(self._handle_youtube_cookie_import_failed)
        self._youtube_login.busyChanged.connect(self._youtube_login_busy_changed)
        self._parse_worker: ParseLinksWorker | None = None
        self._cookie_import_worker: CookieImportWorker | None = None
        self._ytdlp_update_worker: YtDlpUpdateWorker | None = None
        self._qr_login_worker: BilibiliQrLoginWorker | None = None
        self._login_shut_down = False
        self._running_workers: dict[str, DownloadWorker] = {}
        self._tasks: list[DownloadTask] = []
        self._task_index: dict[str, DownloadTask] = {}
        self._current_task_id = ""
        self._format_options: list[FormatOption] = []
        self._format_table_updating = False
        self._per_video_controls_updating = False
        self._selection_syncing = False
        self._action_widget_state: dict[int, tuple[str, str]] = {}
        self._task_switcher_signature: tuple = ()
        self._progress_refresh_pending = False
        self._progress_refresh_timer = QTimer(self)
        self._progress_refresh_timer.setInterval(DOWNLOAD_PROGRESS_REFRESH_MS)
        self._progress_refresh_timer.setSingleShot(True)
        self._progress_refresh_timer.timeout.connect(self._flush_progress_refresh)
        # 页面隐藏（切走/最小化）期间下载 worker 全速推进，表格重绘只攒
        # pending，恢复可见时补一次。
        self._ui_guard = UiActivityGuard(self)
        self._ui_guard.on_visibility(self._flush_hidden_progress_refresh)
        self._bilibili_profile: BilibiliAccountProfile | None = None
        self._youtube_profile: BilibiliAccountProfile | None = None
        self._recent_bilibili_login_deadline = 0.0
        # Login probes run on a daemon thread: a stalled DNS lookup used to
        # block page construction and hang app startup on the splash screen.
        # Requests made in the same event-loop turn share one probe; a cookie
        # reset bumps the generation so in-flight results are dropped.
        self._bilibili_check_generation = 0
        self._bilibili_check_queued: list[Callable[[BilibiliLoginCheck], None]] = []
        self._bilibili_check_inflight: list[Callable[[BilibiliLoginCheck], None]] | None = None
        self._bilibili_check_scheduled = False
        self._bilibiliLoginChecked.connect(self._deliver_bilibili_login_check)
        self._panel_cards: dict[str, QWidget] = {}
        self._panel_contents: dict[str, tuple[QWidget, ...]] = {}
        self._panel_collapse_buttons: dict[str, ToolButton] = {}
        self._panel_last_expanded_sizes: dict[str, int] = {}
        self._collapsed_panels: set[str] = set()
        self._splitter_sizes_restored = False
        self._splitter_save_timer = QTimer(self)
        self._splitter_save_timer.setSingleShot(True)
        self._splitter_save_timer.setInterval(SPLITTER_SAVE_DELAY_MS)
        self._splitter_save_timer.timeout.connect(self._flush_splitter_settings)

        self._parse_status_source = ""
        self._input_parsed = False
        self._submitted_input = None
        self._failed_urls: list[str] = []
        self._naming_service = YtDlpService(app_settings=settings)
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._fit_workspace)
        self._parse_status_values = {}
        self._parse_tooltip_errors: list[str] = []
        self._open_dialogs: dict[QWidget, str] = {}
        self._build_ui()
        self._translate_controls()
        self.main_splitter.splitterMoved.connect(
            lambda _position, _index: self._remember_splitter_sizes("main")
        )
        self.content_splitter.splitterMoved.connect(
            lambda _position, _index: self._remember_splitter_sizes("content")
        )
        self._load_settings()
        self._set_cookie_status_display("检查中…", PLATFORM_STATUS_PENDING)
        self.qr_placeholder.set_message("正在检查登录状态…")
        self._refresh_cookie_status()
        self._refresh_youtube_cookie_status()
        self._ensure_qr_login()
        self._refresh_preview()
        self._refresh_download_table()
        from krok_helper.theme_workbench import theme
        theme.changed.connect(self._refresh_task_colors)

    def _refresh_task_colors(self) -> None:
        if self._tasks:
            self.download_table.viewport().update()
            self._refresh_task_switcher()

    def _set_parse_status(self, source: str, **values) -> None:
        self._parse_status_source = source
        self._parse_status_values = values
        self._render_parse_status()
        self.parse_status_label.setToolTip(self.parse_status_label.text())

    def _render_parse_status(self) -> None:
        if not self._parse_status_source:
            self.parse_status_label.clear()
            return
        self.parse_status_label.setText(_t(
            self._parse_status_source,
            **{key: value() if callable(value) else value for key, value in self._parse_status_values.items()},
        ))

    def _translate_controls(self) -> None:
        refresh_bound_text(self)
        self.download_table.setHorizontalHeaderLabels(
            [_t(source) for source in ("状态", "标题", "来源", "分辨率", "进度", "大小", "操作")]
        )
        self.format_table.setHorizontalHeaderLabels(
            [_t(source) for source in ("选择", "格式", "分辨率", "视频编码", "音频编码", "大小")]
        )
        with QSignalBlocker(self.naming_rule_combo):
            for index in range(self.naming_rule_combo.count()):
                self.naming_rule_combo.setItemText(index, _t(self.naming_rule_combo.itemData(index)))
        with QSignalBlocker(self.youtube_login_mode):
            for index, source in enumerate(("默认登录模式", "Firefox 兼容模式")):
                self.youtube_login_mode.setItemText(index, _t(source))
        self._refresh_panel_collapse_buttons()
        self._render_parse_status()
        self._refresh_parse_button()
        self._refresh_preferences()
        self.project_folder_panel.refresh()
        self.detail_body.reflow()
        self._layout_timer.start(0)

    def _refresh_parse_error_tooltip(self) -> None:
        self.parse_status_label.setToolTip("\n".join(
            message.render() if isinstance(message, LocalizedText) else message
            for message in self._parse_tooltip_errors
        ))

    def retranslate_ui(self) -> None:
        self._translate_controls()
        if self._parse_tooltip_errors:
            self._refresh_parse_error_tooltip()
        else:
            self.parse_status_label.setToolTip(self.parse_status_label.text())
        self._refresh_account_status_rows()
        self.cookie_status_text_label.setText(_t(self._cookie_status_source, **self._cookie_status_values))
        youtube_status = self._youtube_profile.nickname if self._youtube_profile else "未登录"
        self.youtube_status_text_label.setText(_t(youtube_status))
        if not (self._bilibili_profile and self._bilibili_profile.nickname):
            self.account_name_label.setText(_t("Bilibili 用户"))
        self.qr_placeholder.update()
        self._task_switcher_signature = ()
        self._action_widget_state.clear()
        task = self._current_task()
        if task and task.info:
            if task.selected_format:
                self.info_value_labels["resolution"].setText(_resolution_label(task.selected_format.resolution))
            self.info_value_labels["filesize"].setText(self._task_filesize_text(task))
            if not task.info.thumbnail_bytes:
                self.thumbnail_label.setText(_t("暂无封面"))
        self._refresh_format_table()
        self._update_filename_preview()
        self._refresh_download_table()
        for dialog, title in self._open_dialogs.items():
            dialog.setWindowTitle(_t(title))
            refresh_bound_text(dialog)

    def _exec_dialog(self, dialog: QDialog, title: str) -> int:
        self._open_dialogs[dialog] = title
        dialog.setWindowTitle(_t(title))
        try:
            return exec_modeless_dialog(dialog)
        finally:
            del self._open_dialogs[dialog]

    def _build_ui(self) -> None:
        from krok_helper.theme_workbench import themed_container

        themed_container(self, self._page_qss)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.entry_widgets: list[QLabel] = []
        left_panel = self._build_left_panel()
        center_panel = self._build_center_panel()

        left_panel.setMinimumWidth(240)
        center_panel.setMinimumWidth(620)

        self.main_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._configure_splitter(self.main_splitter)
        self.main_splitter.addWidget(left_panel)
        self.main_splitter.addWidget(center_panel)
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setSizes(list(DEFAULT_MAIN_SPLITTER_SIZES))
        root.addWidget(self.main_splitter, 1)

    @staticmethod
    def _configure_splitter(splitter: QSplitter) -> None:
        """Configure a visible live-resizing divider."""
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(12)
        splitter.setOpaqueResize(True)
        splitter.setStyleSheet(
            "QSplitter::handle { background: transparent; }"
            "QSplitter::handle:hover { background: rgba(244, 63, 94, 0.18); border-radius: 4px; }"
            "QSplitter::handle:pressed { background: rgba(244, 63, 94, 0.30); border-radius: 4px; }"
        )

    @staticmethod
    def _page_qss(selector: str, p) -> str:
        scope = f"VideoDownloadPage{selector}"
        return f"""
            {scope} QLabel[panelTitle="true"] {{
                background: transparent;
                border: 0;
                color: {p.panel_title};
                font-size: 12.5pt;
                font-weight: 600;
            }}
            {scope} QLabel[sectionTitle="true"] {{
                background: transparent;
                border: 0;
                color: {p.text_primary};
                font-size: 11pt;
                font-weight: 600;
            }}
            {scope} QLabel[hint="true"] {{
                background: transparent;
                border: 0;
                color: {p.text_secondary};
                font-size: 10pt;
            }}
            {scope} QLabel, {scope} CaptionLabel, {scope} BodyLabel {{
                background: transparent;
                border: 0;
                color: {p.text_primary};
                font-weight: 400;
            }}
            {scope} #VideoDetails QLabel {{
                color: {p.text_primary}; font-size: 14px;
            }}
            {scope} #VideoDetails QLabel#VideoTitle {{
                font-size: 16px; font-weight: 600;
            }}
            {scope} #VideoDetails QLabel[hint="true"] {{
                color: {p.text_secondary}; font-size: 13px;
            }}
            {scope} #VideoDetails QFrame#VideoOutput {{
                border: 0; border-top: 1px solid {p.panel_border};
            }}
            {scope} QLabel#VideoCover {{
                border-radius: 8px; background: {p.preview_bg}; color: {p.text_secondary};
            }}
            {scope} TableWidget {{
                background: {p.table_bg};
                border: 1px solid {p.table_border};
                border-radius: 10px;
                gridline-color: transparent;
                color: {p.text_primary};
            }}
            {scope} TableWidget::item {{
                padding: 8px 10px;
                border-bottom: 1px solid {p.table_row_border};
            }}
            {scope} TableWidget::item:hover {{
                background: {p.table_row_hover};
            }}
            {scope} QHeaderView::section {{
                background: {p.table_header_bg};
                color: {p.table_header_text};
                border: 0;
                border-right: 1px solid {p.header_separator};
                border-bottom: 1px solid {p.header_separator};
                padding: 8px;
                font-weight: 700;
            }}
        """

    def _build_left_panel(self) -> QWidget:
        panel = QWidget(self)
        panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(12)

        layout.addWidget(self._build_project_folder_card(panel), 0)
        layout.addWidget(self._build_account_card(panel), 0)
        layout.addWidget(self._build_account_status_card(panel), 0)

        settings = PanelCard(panel)
        prefs = settings.create_vbox()
        prefs.addWidget(self._create_panel_title("下载偏好"))
        prefs.addWidget(_caption(CaptionLabel("保存到")))
        self.destination_label = PreviewLabel(middle=True)
        prefs.addWidget(self.destination_label)
        row = QHBoxLayout()
        row.addWidget(_caption(BodyLabel("并发下载")), 1)
        self.concurrent_combo = StyledComboBox()
        self.concurrent_combo.addItems(CONCURRENT_COUNT_OPTIONS)
        self.concurrent_combo.setFixedWidth(70)
        bind_text(self.concurrent_combo.setAccessibleName, "Download", "并发下载")
        self.concurrent_combo.currentIndexChanged.connect(self._change_concurrency)
        row.addWidget(self.concurrent_combo)
        prefs.addLayout(row)
        self.download_settings_button = _caption(PushButton(FIF.SETTING, "下载设置"))
        self.download_settings_button.clicked.connect(self._open_download_settings_dialog)
        prefs.addWidget(self.download_settings_button)
        layout.addWidget(settings)
        layout.addStretch(1)
        current_project_folder().changed.connect(self._refresh_preferences)
        self._refresh_preferences()
        scroll = FluentScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.enableTransparentBackground()
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(panel)
        return scroll

    def _refresh_preferences(self) -> None:
        destination = self._effective_save_dir()
        self.destination_label.set_value(destination or _t("请先选择保存路径。"))
        if hasattr(self, "open_folder_button"):
            self.open_folder_button.setEnabled(bool(destination))
        with QSignalBlocker(self.concurrent_combo):
            self.concurrent_combo.setCurrentText(str(self._settings_int_value("video_download_concurrent_count", 3)))

    def _change_concurrency(self) -> None:
        self.settings.video_download_concurrent_count = self._combo_int_value(self.concurrent_combo, 3)
        self._persist_settings()

    def _build_center_panel(self) -> QWidget:
        from krok_helper.theme_workbench import style_inset_edit, style_primary_button

        panel = QWidget(self)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.content_splitter = QSplitter(Qt.Orientation.Vertical, panel)
        self._configure_splitter(self.content_splitter)

        input_card = PanelCard(panel, surface="work", padding=(16, 10, 16, 12), spacing=6)
        input_layout = input_card.create_vbox()
        header = QHBoxLayout()
        header.addWidget(self._create_panel_title("视频链接"))
        self.parse_status_label = CaptionLabel()
        self.parse_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.parse_status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.parse_status_label.setProperty("hint", True)
        header.addSpacing(8)
        header.addWidget(self.parse_status_label, 1)
        self.retry_parse_button = _caption(PushButton("重试失败链接"))
        self.retry_parse_button.clicked.connect(lambda: self._parse_links(self._failed_urls))
        self.retry_parse_button.hide()
        header.addWidget(self.retry_parse_button)
        input_collapse_button = self._create_panel_collapse_button("input")
        header.addWidget(input_collapse_button)
        input_layout.addLayout(header)
        input_row = QHBoxLayout()
        self.link_input = LinkInput()
        style_inset_edit(self.link_input)
        bind_text(self.link_input.setPlaceholderText, "Download", "粘贴 YouTube、Bilibili 链接或 BV 号，每行一个")
        bind_text(self.link_input.setToolTip, "Download", "Enter 解析，Shift + Enter 换行")
        bind_text(self.link_input.setAccessibleName, "Download", "视频链接")
        self.link_input.setMinimumHeight(38)
        self.link_input.setLineWrapMode(LinkInput.LineWrapMode.NoWrap)
        self.link_input.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.link_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.link_input.submitted.connect(self._start_parse)
        self.link_input.textChanged.connect(self._input_changed)
        input_row.addWidget(self.link_input, 1)
        self.clear_input_button = _tool(FIF.CLOSE, "清空")
        self.clear_input_button.clicked.connect(self.link_input.clear)
        input_row.addWidget(self.clear_input_button)
        self.parse_button = PrimaryPushButton(FIF.LINK, _t("解析"))
        style_primary_button(self.parse_button)
        self.parse_button.clicked.connect(self._start_parse)
        input_row.addWidget(self.parse_button)
        input_layout.addLayout(input_row)

        info_card = PanelCard(panel, surface="work", padding=(16, 12, 16, 14), spacing=10)
        info_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        info_layout = info_card.create_vbox()
        info_title_row = QHBoxLayout()
        info_title_row.setContentsMargins(0, 0, 0, 0)
        info_title_row.setSpacing(6)
        info_title_row.addWidget(self._create_panel_title("视频详情"), 1)
        self.task_switch_row = self._build_task_switch_row(info_card)
        self.task_switch_row.hide()
        info_title_row.addWidget(self.task_switch_row)
        info_title_row.addSpacing(6)
        self.delete_current_task_button = _create_delete_button("从列表删除当前视频")
        self.delete_current_task_button.clicked.connect(self._delete_current_task)
        info_title_row.addWidget(self.delete_current_task_button, 0)
        info_collapse_button = self._create_panel_collapse_button("info")
        info_title_row.addWidget(info_collapse_button, 0)
        for button in (self.prev_task_button, self.next_task_button,
                       self.delete_current_task_button, info_collapse_button):
            button.setFixedSize(30, 30)
            button.setIconSize(QSize(14, 14))
        info_layout.addLayout(info_title_row)

        self.video_details_stack = AdaptiveStackedWidget(info_card)
        self.video_details_stack.setStyleSheet("QStackedWidget {background: transparent; border: 0;}")
        self.video_details_stack.addWidget(self._build_video_empty_state(info_card))
        self.video_details_stack.addWidget(self._build_video_details_state(info_card))
        # Keep the splitter draggable even when the expanded options need vertical scrolling.
        self.video_details_scroll = FluentScrollArea(info_card)
        self.video_details_scroll.setWidgetResizable(True)
        self.video_details_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.video_details_scroll.enableTransparentBackground()
        self.video_details_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.video_details_scroll.setWidget(self.video_details_stack)
        info_layout.addWidget(self.video_details_scroll, 1)

        download_card = PanelCard(panel, surface="work")
        download_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        download_layout = download_card.create_vbox()
        download_title_row = QHBoxLayout()
        download_title_row.setContentsMargins(0, 0, 0, 0)
        download_title_row.setSpacing(8)
        download_title_row.addWidget(self._create_panel_title("下载列表"), 1)
        self.task_filter = StyledComboBox()
        self.task_filter.setMinimumWidth(150)
        bind_text(self.task_filter.setToolTip, "Download", "按状态筛选列表，底部操作针对全部任务")
        bind_text(self.task_filter.setAccessibleName, "Download", "筛选任务")
        for status in TASK_FILTERS:
            self.task_filter.addItem(_t(status), userData=status)
        self.task_filter.currentIndexChanged.connect(self._change_filter)
        download_title_row.addWidget(self.task_filter)
        self.more_button = _tool(FIF.MORE, "更多操作")
        self.more_button.clicked.connect(self._show_download_menu)
        download_title_row.addWidget(self.more_button)
        download_collapse_button = self._create_panel_collapse_button("download")
        download_title_row.addWidget(download_collapse_button, 0)
        download_layout.addLayout(download_title_row)

        self.download_table = TableWidget()
        self.download_table.setItemDelegate(DownloadDelegate(self.download_table))
        self.download_table.setColumnCount(7)
        self.download_table.setHorizontalHeaderLabels(["状态", "标题", "来源", "分辨率", "进度", "大小", "操作"])
        self.download_table.verticalHeader().hide()
        self.download_table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        self.download_table.setSelectionBehavior(TableWidget.SelectionBehavior.SelectRows)
        self.download_table.setSelectionMode(TableWidget.SelectionMode.SingleSelection)
        self.download_table.setWordWrap(False)
        self.download_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.download_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        download_header = self.download_table.horizontalHeader()
        download_header.setStretchLastSection(False)
        download_header.setMinimumSectionSize(44)
        download_header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        download_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in (2, 3, 5):
            self.download_table.hideColumn(column)
        download_header.hide()
        for column, width in DOWNLOAD_TABLE_FIXED_WIDTHS.items():
            self.download_table.setColumnWidth(column, width)
        self.download_table.itemSelectionChanged.connect(self._handle_task_selection_changed)
        # The delegate puts metadata on the second line, so there is no separate header.
        self.download_table.setMinimumHeight(DOWNLOAD_TABLE_ROW_HEIGHT + 2 * self.download_table.frameWidth())
        self.empty_queue = QLabel()
        self.empty_queue.setObjectName("DownloadEmpty")
        from krok_helper.theme_workbench import themed_container
        themed_container(self.empty_queue, lambda selector, p: (
            f"#DownloadEmpty{selector} {{ color: {p.text_secondary}; background: {p.input_bg};"
            f" border: 1px solid {p.input_border}; border-radius: 10px; }}"
        ))
        self.empty_queue.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_queue.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        QVBoxLayout(self.download_table.viewport()).addWidget(self.empty_queue)
        download_layout.addWidget(self.download_table, 1)
        action_row = QHBoxLayout()
        self.download_hint_label = CaptionLabel()
        self.download_hint_label.setProperty("hint", True)
        self.download_hint_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        action_row.addWidget(self.download_hint_label, 1)
        self.open_folder_button = _caption(PushButton(FIF.FOLDER, "打开文件夹"))
        self.open_folder_button.clicked.connect(self._open_save_folder)
        action_row.addWidget(self.open_folder_button)
        self.start_all_button = PrimaryPushButton(FIF.DOWNLOAD, _t("全部开始"))
        style_primary_button(self.start_all_button)
        self.start_all_button.clicked.connect(self._start_all_downloads)
        self.cancel_all_button = _caption(PushButton(FIF.CANCEL, "全部取消"))
        self.cancel_all_button.clicked.connect(self._cancel_all_downloads)
        action_row.addWidget(self.cancel_all_button)
        action_row.addWidget(self.start_all_button)
        download_layout.addLayout(action_row)

        self.content_splitter.addWidget(input_card)
        self.content_splitter.addWidget(info_card)
        self.content_splitter.addWidget(download_card)
        self.content_splitter.setStretchFactor(0, 1)
        self.content_splitter.setStretchFactor(1, 2)
        self.content_splitter.setStretchFactor(2, 2)
        # 首次显示后会按卡片的真实 minimumSizeHint 应用紧凑默认高度。
        self.content_splitter.setSizes([1, 1, 1])
        self._register_collapsible_panel(
            "input",
            input_card,
            (self.link_input, self.parse_button, self.clear_input_button, self.parse_status_label),
            input_collapse_button,
        )
        self._register_collapsible_panel(
            "info",
            info_card,
            # 隐藏滚动容器而不是内层 stack：折叠的 64px 里不该再给滚动区留最小高度。
            (self.video_details_scroll, self.task_switch_row),
            info_collapse_button,
        )
        self._register_collapsible_panel(
            "download",
            download_card,
            (
                self.download_table,
                self.download_hint_label,
                self.start_all_button,
                self.open_folder_button,
                self.cancel_all_button,
            ),
            download_collapse_button,
        )
        self._refresh_panel_collapse_buttons()
        layout.addWidget(self.content_splitter, 1)
        return panel

    @staticmethod
    def _saved_splitter_sizes(value: object, expected_count: int) -> list[int] | None:
        if not isinstance(value, (list, tuple)) or len(value) != expected_count:
            return None
        if any(isinstance(item, bool) or not isinstance(item, int) or item < 0 for item in value):
            return None
        sizes = [int(item) for item in value]
        return sizes if sum(sizes) > 0 else None

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._splitter_sizes_restored:
            return
        self._splitter_sizes_restored = True
        # 等页面得到最终可用尺寸后再恢复，否则构造期的临时尺寸会按比例缩放保存值。
        QTimer.singleShot(0, self._restore_splitter_sizes)

    def _restore_splitter_sizes(self) -> None:
        main_sizes = self._saved_splitter_sizes(
            getattr(self.settings, "video_download_main_splitter_sizes", None), 2
        )
        content_sizes = self._saved_splitter_sizes(
            getattr(self.settings, "video_download_content_splitter_sizes", None), 3
        )
        self.main_splitter.setSizes(main_sizes or list(DEFAULT_MAIN_SPLITTER_SIZES))
        self.content_splitter.setSizes(
            content_sizes or self._compact_default_content_sizes()
        )

    def _compact_default_content_sizes(self) -> list[int]:
        minimums = [self.content_splitter.widget(i).minimumSizeHint().height() for i in range(3)]
        available = sum(self.content_splitter.sizes())
        lines = min(5, self.link_input.blockCount())
        if self._input_parsed:
            lines = min(lines, 2)
        extra = (lines - 1) * self.link_input.fontMetrics().lineSpacing()
        top, middle, bottom = minimums
        if self.video_details_stack.currentIndex() == 1:
            details = self.video_details_stack.minimumSizeHint().height()
            chrome = middle - self.video_details_scroll.minimumSizeHint().height()
            middle = max(middle, min(available - top - bottom, chrome + details + 6))
        top += max(0, min(extra, available - top - middle - bottom))
        return [top, middle, max(bottom, available - top - middle)]

    def _fit_workspace(self) -> None:
        if not self._splitter_sizes_restored or self._collapsed_panels:
            return
        if self._saved_splitter_sizes(getattr(self.settings, "video_download_content_splitter_sizes", None), 3):
            return
        self.content_splitter.setSizes(self._compact_default_content_sizes())

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if self._splitter_sizes_restored:
            self._layout_timer.start(0)

    def _remember_splitter_sizes(self, splitter_name: str) -> None:
        if splitter_name == "main":
            self.settings.video_download_main_splitter_sizes = self.main_splitter.sizes()
        elif splitter_name == "content":
            # 折叠状态是临时视图状态；不要用 64px 的折叠高度覆盖用户拖好的展开高度。
            if self._collapsed_panels:
                return
            self.settings.video_download_content_splitter_sizes = self.content_splitter.sizes()
        else:
            return
        self._splitter_save_timer.start()

    def _flush_splitter_settings(self) -> None:
        try:
            self._save_settings()
            self.settingsChanged.emit()
        except Exception:
            log.warning("保存视频下载页区域尺寸失败", exc_info=True)

    def _create_panel_collapse_button(self, panel_key: str) -> ToolButton:
        button = TransparentToolButton(FIF.CHEVRON_DOWN_MED)
        button.setFixedSize(30, 30)
        button.setToolTip("折叠面板")
        button.clicked.connect(lambda _checked=False, key=panel_key: self._toggle_panel_collapsed(key))
        return button

    def _register_collapsible_panel(
        self,
        panel_key: str,
        card: QWidget,
        contents: tuple[QWidget, ...],
        button: ToolButton,
    ) -> None:
        self._panel_cards[panel_key] = card
        self._panel_contents[panel_key] = contents
        self._panel_collapse_buttons[panel_key] = button

    def _sync_task_switch_row_visibility(self) -> None:
        """「第 N 个 …」导航行跟着视频信息的空/非空状态走。"""
        row = getattr(self, "task_switch_row", None)
        if row is None:
            return
        has_details = self.video_details_stack.currentIndex() == 1
        self.delete_current_task_button.setVisible(has_details)
        row.setVisible(has_details and len(self._tasks) > 1 and "info" not in self._collapsed_panels)

    def _expanded_min_height(self, panel_key: str) -> int:
        """展开状态下这张卡片最少需要多高 —— 由它自己的布局说了算。

        原先是三个手写的常数（145 / 260 / 180），全都**小于**布局的真实最小值
        （176 / 352 / 218）。``QSplitter`` 认显式的 ``minimumHeight``，于是可以把
        卡片压到比内容还矮：提示文字被压进输入框、右侧按钮挤没、卡片里的东西
        互相重叠、下载表格整个看不见。数字不该手写。
        """
        card = self._panel_cards.get(panel_key)
        if card is not None:
            return max(card.minimumSizeHint().height(), VIDEO_INFO_COLLAPSED_HEIGHT)
        return VIDEO_INFO_COLLAPSED_HEIGHT

    def _toggle_panel_collapsed(self, panel_key: str) -> None:
        if panel_key not in self._panel_cards:
            return
        if panel_key in self._collapsed_panels:
            self._expand_panel(panel_key)
            return
        if len(self._collapsed_panels) >= len(self._panel_cards) - 1:
            return
        self._collapse_panel(panel_key)

    def _collapse_panel(self, panel_key: str) -> None:
        card = self._panel_cards[panel_key]
        panel_index = self.content_splitter.indexOf(card)
        sizes = self.content_splitter.sizes()
        self._panel_last_expanded_sizes[panel_key] = max(
            self._expanded_min_height(panel_key),
            sizes[panel_index],
        )
        for content in self._panel_contents[panel_key]:
            content.hide()
        card.setMinimumHeight(0)
        card.setFixedHeight(VIDEO_INFO_COLLAPSED_HEIGHT)
        self._collapsed_panels.add(panel_key)
        sizes[panel_index] = VIDEO_INFO_COLLAPSED_HEIGHT
        self.content_splitter.setSizes(sizes)
        self._refresh_panel_collapse_buttons()

    def _expand_panel(self, panel_key: str) -> None:
        card = self._panel_cards[panel_key]
        panel_index = self.content_splitter.indexOf(card)
        # 把折叠时压上的硬下限/上限撤掉，重新交给布局的 minimumSizeHint 把关。
        card.setMinimumHeight(0)
        card.setMaximumHeight(16777215)
        for content in self._panel_contents[panel_key]:
            content.show()
        # 展开是无差别 show 的，但导航行只在"有视频信息"时才该出现。
        self._collapsed_panels.discard(panel_key)
        self._sync_task_switch_row_visibility()
        self._refresh_download_actions()
        self._layout_timer.start(0)
        sizes = self.content_splitter.sizes()
        sizes[panel_index] = self._panel_last_expanded_sizes.get(
            panel_key,
            self._expanded_min_height(panel_key),
        )
        self.content_splitter.setSizes(sizes)
        self._refresh_panel_collapse_buttons()

    def _refresh_panel_collapse_buttons(self) -> None:
        expanded_count = len(self._panel_cards) - len(self._collapsed_panels)
        for panel_key, button in self._panel_collapse_buttons.items():
            collapsed = panel_key in self._collapsed_panels
            can_toggle = collapsed or expanded_count > 1
            button.setIcon(FIF.CHEVRON_RIGHT_MED if collapsed else FIF.CHEVRON_DOWN_MED)
            button.setEnabled(can_toggle)
            button.setToolTip(_t(
                "展开面板"
                if collapsed
                else ("至少保留一个面板展开" if expanded_count == 1 else "折叠面板")
            ))
            button.setAccessibleName(button.toolTip())

    def _build_video_empty_state(self, parent: QWidget) -> QWidget:
        from krok_helper.theme_workbench import themed_container

        empty = QWidget(parent)
        empty.setObjectName("VideoEmpty")
        themed_container(empty, self._empty_state_qss)
        layout = QVBoxLayout(empty)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addStretch(1)

        title = _caption(QLabel("输入链接或 BV 号并点击解析"))
        title.setObjectName("EmptyTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint = _caption(QLabel("解析后将在这里显示视频信息与每个视频独立的下载设置"))
        hint.setObjectName("EmptyHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addStretch(1)
        return empty

    @staticmethod
    def _empty_state_qss(selector: str, p) -> str:
        scope = f"#VideoEmpty{selector}"
        return f"""
            {scope} #EmptyTitle {{ color: {p.secondary_button_text}; font-size: 13pt; font-weight: 700; }}
            {scope} #EmptyHint {{ color: {p.text_hint}; font-size: 12px; }}
        """

    def _build_task_switch_row(self, parent: QWidget) -> QWidget:
        """Show just the position when closed, and the video titles in the menu."""
        row_widget = QWidget(parent)
        switch_row = QHBoxLayout(row_widget)
        switch_row.setContentsMargins(0, 0, 0, 0)
        switch_row.setSpacing(4)
        self.prev_task_button = _tool(FIF.LEFT_ARROW, "上一个视频")
        self.prev_task_button.clicked.connect(lambda: self._move_task_selection(-1))
        self.task_switch_combo = StyledComboBox()
        bind_text(self.task_switch_combo.setAccessibleName, "Download", "选择视频")
        self.task_switch_combo.setMinimumWidth(80)
        self.task_switch_combo.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.task_switch_combo.setFixedHeight(30)
        self.task_switch_combo.currentIndexChanged.connect(self._handle_task_switch_combo_changed)
        self._install_single_click_combo_behavior(self.task_switch_combo)
        self.next_task_button = _tool(FIF.RIGHT_ARROW, "下一个视频")
        self.next_task_button.clicked.connect(lambda: self._move_task_selection(1))
        switch_row.addWidget(self.prev_task_button, 0)
        switch_row.addWidget(self.task_switch_combo)
        switch_row.addWidget(self.next_task_button, 0)
        return row_widget

    def _build_video_details_state(self, parent: QWidget) -> QWidget:
        details = QWidget(parent)
        layout = QVBoxLayout(details)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.thumbnail_label = VideoCover()
        self.thumbnail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumbnail_label.setObjectName("VideoCover")

        metadata = QVBoxLayout()
        metadata.setSpacing(4)
        metadata.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        title = PreviewLabel(middle=True)
        title.setObjectName("VideoTitle")
        metadata.addWidget(title)
        line = QHBoxLayout()
        line.setSpacing(14)
        self.info_value_labels = {"title": title}
        for key in ("uploader", "duration", "resolution", "filesize"):
            label = PreviewLabel() if key == "uploader" else QLabel()
            label.setProperty("hint", True)
            self.info_value_labels[key] = label
            line.addWidget(label, int(key == "uploader"))
        metadata.addLayout(line)

        options = QWidget()
        choices = QGridLayout(options)
        choices.setContentsMargins(0, 0, 0, 0)
        choices.setHorizontalSpacing(12)
        choices.setVerticalSpacing(8)
        choices.setColumnStretch(1, 1)
        choices.addWidget(_caption(QLabel("画质")), 0, 0)
        self.format_combo = ComboBox()
        self._format_fit = ComboTextFit(self.format_combo)
        self.format_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        bind_text(self.format_combo.setAccessibleName, "Download", "画质")
        self.format_combo.currentIndexChanged.connect(self._handle_format_combo_changed)
        self._install_single_click_combo_behavior(self.format_combo)
        choices.addWidget(self.format_combo, 0, 1)

        self.audio_track_label = _caption(QLabel("音轨"))
        self.audio_track_combo = ComboBox()
        self._audio_fit = ComboTextFit(self.audio_track_combo)
        self.audio_track_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        bind_text(self.audio_track_combo.setAccessibleName, "Download", "音轨")
        self.audio_track_combo.currentIndexChanged.connect(self._handle_audio_track_combo_changed)
        self._install_single_click_combo_behavior(self.audio_track_combo)
        choices.addWidget(self.audio_track_label, 1, 0)
        choices.addWidget(self.audio_track_combo, 1, 1)

        naming = QHBoxLayout()
        naming.setSpacing(16)
        choices.addWidget(_caption(QLabel("文件命名")), 2, 0)
        self.naming_rule_combo = StyledComboBox()
        bind_text(self.naming_rule_combo.setAccessibleName, "Download", "文件命名")
        for rule in (NAMING_RULE_TITLE, NAMING_RULE_TITLE_UPLOADER, NAMING_RULE_CUSTOM):
            self.naming_rule_combo.addItem(_t(rule), userData=rule)
        self._install_single_click_combo_behavior(self.naming_rule_combo)
        self.naming_rule_combo.currentIndexChanged.connect(self._handle_per_video_settings_changed)
        self.naming_rule_combo.setMinimumWidth(152)
        naming.addWidget(self.naming_rule_combo)
        self.per_video_merge_checkbox = _caption(CheckBox("合并音视频"))
        self.per_video_thumbnail_checkbox = _caption(CheckBox("下载封面"))
        self.per_video_merge_checkbox.stateChanged.connect(self._handle_per_video_settings_changed)
        self.per_video_thumbnail_checkbox.stateChanged.connect(self._handle_per_video_settings_changed)
        naming.addWidget(self.per_video_merge_checkbox)
        naming.addWidget(self.per_video_thumbnail_checkbox)
        naming.addStretch(1)
        choices.addLayout(naming, 2, 1)
        for combo in (self.format_combo, self.audio_track_combo, self.naming_rule_combo):
            combo.setMinimumHeight(34)
        self.detail_body = VideoDetailBody(self.thumbnail_label, metadata, options)
        self.detail_body.layoutChanged.connect(lambda: self._layout_timer.start(0))
        layout.addWidget(self.detail_body)
        details.setObjectName("VideoDetails")

        self.custom_template_edit = LineEdit()
        bind_text(self.custom_template_edit.setAccessibleName, "Download", "自定义模板")
        self.custom_template_edit.setPlaceholderText("{title} - {uploader}")
        self.custom_template_edit.textChanged.connect(self._handle_per_video_settings_changed)
        layout.addWidget(self.custom_template_edit)

        output = QFrame()
        output.setObjectName("VideoOutput")
        output_row = QHBoxLayout(output)
        output_row.setContentsMargins(0, 7, 0, 0)
        output_row.setSpacing(20)
        self.filename_preview = PreviewLabel(middle=True)
        self.filename_preview.setProperty("hint", True)
        output_row.addWidget(self.filename_preview, 1)
        self.format_hint_label = QLabel()
        self.format_hint_label.setProperty("hint", True)
        self.format_hint_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        output_row.addWidget(self.format_hint_label)
        layout.addWidget(output)
        self.audio_track_hint = _caption(QLabel("当前清晰度自带音频，无法切换音轨。"))
        self.audio_track_hint.setProperty("hint", True)
        self.audio_track_hint.setWordWrap(True)
        self.audio_track_hint.hide()
        layout.addWidget(self.audio_track_hint)
        layout.addStretch(1)

        self.format_summary_widget = QWidget(details)
        self.format_summary_widget.hide()
        self.format_value_labels = {
            "format": QLabel("-"),
            "resolution": QLabel("-"),
            "video_codec": QLabel("-"),
            "audio_codec": QLabel("-"),
            "filesize": QLabel("-"),
        }
        self.format_table = TableWidget()
        self.format_table.hide()
        self.format_table.setColumnCount(6)
        self.format_table.setHorizontalHeaderLabels(["选择", "格式", "分辨率", "视频编码", "音频编码", "大小"])
        self.format_table.verticalHeader().hide()
        self.format_table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        self.format_table.setSelectionBehavior(TableWidget.SelectionBehavior.SelectRows)
        self.format_table.setSelectionMode(TableWidget.SelectionMode.SingleSelection)
        self.format_table.itemChanged.connect(self._handle_format_item_changed)
        self.format_table.cellClicked.connect(self._handle_format_cell_clicked)
        return details

    def _build_project_folder_card(self, parent: QWidget) -> QWidget:
        from krok_helper.project_folder_ui import ProjectFolderPanel

        card = PanelCard(parent, padding=(16, 16, 16, 14), spacing=10)
        layout = card.create_vbox()
        layout.addWidget(self._create_panel_title("作品文件夹"))
        self.project_folder_panel = ProjectFolderPanel(self._suggested_project_folder_name, card)
        layout.addWidget(self.project_folder_panel)
        return card

    def _suggested_project_folder_name(self) -> str:
        """新建作品文件夹时预填的名称：当前解析出的视频标题。"""
        task = self._current_task()
        return task.info.title if task is not None and task.info is not None else ""

    def _build_account_card(self, parent: QWidget) -> QWidget:
        account_card = PanelCard(parent, padding=(16, 16, 16, 14))
        account_layout = account_card.create_vbox()
        account_layout.addWidget(self._create_panel_title("账号"))

        self.account_segment_row = QWidget(account_card)
        self.account_segment_row.setObjectName("AccountSegmentRow")
        from krok_helper.theme_workbench import themed_container

        themed_container(self.account_segment_row, self._account_segment_row_qss)
        segment_layout = QHBoxLayout(self.account_segment_row)
        segment_layout.setContentsMargins(3, 3, 3, 3)
        segment_layout.setSpacing(2)
        self.bilibili_segment = self._create_account_segment("Bilibili")
        self.youtube_segment = self._create_account_segment("YouTube")
        self.bilibili_segment.clicked.connect(lambda: self._switch_account_platform(SOURCE_BILIBILI))
        self.youtube_segment.clicked.connect(lambda: self._switch_account_platform(SOURCE_YOUTUBE))
        segment_layout.addWidget(self.bilibili_segment, 1)
        segment_layout.addWidget(self.youtube_segment, 1)
        account_layout.addWidget(self.account_segment_row)

        self.account_stack = AdaptiveStackedWidget(account_card)
        self.account_stack.setStyleSheet("background: transparent; border: 0;")
        self.account_stack.addWidget(self._build_bilibili_account_panel(account_card))
        self.account_stack.addWidget(self._build_youtube_account_panel(account_card))
        account_layout.addWidget(self.account_stack)
        self._switch_account_platform(SOURCE_BILIBILI)
        return account_card

    @staticmethod
    def _account_segment_row_qss(selector: str, p) -> str:
        row = f"#AccountSegmentRow{selector}"
        segment = f"{row} #AccountSegment"
        return f"""
            {row} {{
                background: {p.input_bg}; border: 1px solid {p.input_border}; border-radius: 8px;
                {p.inset_edge_qss}
            }}
            {segment} {{ background: transparent; border: 0; border-radius: 6px; }}
            {segment}:hover {{ background: {p.input_hover_bg}; }}
            {segment}[selected="true"] {{
                background: {p.global_settings_hover_bg};
                border: 1px solid {p.global_settings_hover_border};
            }}
            {segment} QLabel {{ color: {p.text_secondary}; font-size: 14px; font-weight: 400; }}
            {segment}[selected="true"] QLabel {{ color: {p.panel_title}; font-weight: 600; }}
        """

    def _create_account_segment(self, title: str) -> ClickableFrame:
        segment = ClickableFrame()
        segment.setObjectName("AccountSegment")
        segment.setFixedHeight(30)
        segment.setStyleSheet("")
        layout = QHBoxLayout(segment)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addStretch(1)
        title_label = QLabel(title)
        dot = QFrame(segment)
        dot.setFixedSize(10, 10)
        dot.setStyleSheet(f"background: {PLATFORM_STATUS_LOGGED_OUT}; border-radius: 5px;")
        layout.addWidget(title_label, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addStretch(1)
        segment.status_dot = dot  # type: ignore[attr-defined]
        segment.title_label = title_label  # type: ignore[attr-defined]
        return segment

    def _build_bilibili_account_panel(self, parent: QWidget) -> QWidget:
        panel = QWidget(parent)
        panel.setStyleSheet("background: transparent; border: 0;")
        cookie_layout = QVBoxLayout(panel)
        cookie_layout.setContentsMargins(0, 8, 0, 0)
        cookie_layout.setSpacing(10)

        self.qr_wrapper = QWidget(panel)
        self.qr_wrapper.setStyleSheet("background: transparent; border: 0;")
        qr_layout = QVBoxLayout(self.qr_wrapper)
        qr_layout.setContentsMargins(0, 0, 0, 0)
        qr_layout.setSpacing(10)
        self.qr_placeholder = QrPlaceholder()
        qr_layout.addWidget(self.qr_placeholder, 0, Qt.AlignmentFlag.AlignHCenter)
        cookie_layout.addWidget(self.qr_wrapper)

        self.account_profile_widget = QWidget(panel)
        self.account_profile_widget.setObjectName("AccountProfileWidget")
        from krok_helper.theme_workbench import palette as _wb_pal, themed as _wb_th

        _wb_th(self.account_profile_widget, lambda: f"""
            QWidget#AccountProfileWidget {{
                background: {_wb_pal().preview_bg};
                border: 0;
                border-radius: 10px;
            }}
            QWidget#AccountProfileWidget QLabel,
            QWidget#AccountProfileWidget BodyLabel,
            QWidget#AccountProfileWidget CaptionLabel {{
                background: transparent;
                border: 0;
            }}
        """)
        account_layout = QVBoxLayout(self.account_profile_widget)
        account_layout.setContentsMargins(16, 16, 16, 16)
        account_layout.setSpacing(8)
        self.account_avatar_label = AvatarLabel()
        self.account_name_label = BodyLabel("Bilibili 用户")
        self.account_name_label.setTextFormat(Qt.TextFormat.PlainText)
        self.account_name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        from krok_helper.theme_workbench import palette as _wb_pal, themed as _wb_th
        _wb_th(self.account_name_label, lambda: f"color: {_wb_pal().text_primary}; font-size: 12pt; font-weight: 400;")
        self.account_hint_label = _caption(CaptionLabel("当前已登录 Bilibili 账号"))
        self.account_hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.account_hint_label.setStyleSheet("color: #64748b;")
        account_layout.addWidget(self.account_avatar_label, 0, Qt.AlignmentFlag.AlignHCenter)
        account_layout.addWidget(self.account_name_label, 0, Qt.AlignmentFlag.AlignHCenter)
        account_layout.addWidget(self.account_hint_label, 0, Qt.AlignmentFlag.AlignHCenter)
        self.account_profile_widget.hide()
        cookie_layout.addWidget(self.account_profile_widget)

        status_row = QWidget(panel)
        status_row.setStyleSheet("background: transparent; border: 0;")
        status_row_layout = QHBoxLayout(status_row)
        status_row_layout.setContentsMargins(0, 0, 0, 0)
        status_row_layout.setSpacing(8)
        status_row_layout.addStretch(1)
        self.cookie_status_dot = QFrame(status_row)
        self.cookie_status_dot.setFixedSize(10, 10)
        self.cookie_status_dot.setStyleSheet(f"background: {PLATFORM_STATUS_LOGGED_OUT}; border-radius: 5px;")
        status_row_layout.addWidget(self.cookie_status_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.cookie_status_text_label = BodyLabel("未登录")
        self.cookie_status_text_label.setStyleSheet(f"color: {PLATFORM_STATUS_LOGGED_OUT}; font-weight: 400;")
        status_row_layout.addWidget(self.cookie_status_text_label, 0, Qt.AlignmentFlag.AlignVCenter)
        status_row_layout.addStretch(1)
        cookie_layout.addWidget(status_row)

        cookie_button_row = QHBoxLayout()
        cookie_button_row.setContentsMargins(0, 0, 0, 0)
        cookie_button_row.setSpacing(8)
        self.refresh_cookie_button = _caption(PushButton(FIF.SYNC, "刷新状态"))
        self.logout_cookie_button = _caption(PushButton("退出登录"))
        self.refresh_cookie_button.clicked.connect(self._handle_refresh_cookie_clicked)
        self.logout_cookie_button.clicked.connect(self._handle_logout_cookie_clicked)
        cookie_button_row.addStretch(1)
        cookie_button_row.addWidget(self.refresh_cookie_button, 0)
        cookie_button_row.addWidget(self.logout_cookie_button, 0)
        cookie_button_row.addStretch(1)
        cookie_layout.addLayout(cookie_button_row)
        return panel

    def _build_youtube_account_panel(self, parent: QWidget) -> QWidget:
        panel = QWidget(parent)
        panel.setStyleSheet("background: transparent; border: 0;")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(10)

        title = _caption(BodyLabel("登录 YouTube"))
        from krok_helper.theme_workbench import palette as _wb_pal, themed as _wb_th
        _wb_th(title, lambda: f"color: {_wb_pal().text_primary}; font-weight: 700;")
        layout.addWidget(title, 0, Qt.AlignmentFlag.AlignLeft)

        steps = QWidget(panel)
        steps.setStyleSheet("background: transparent; border: 0;")
        steps_layout = QVBoxLayout(steps)
        steps_layout.setContentsMargins(0, 0, 0, 0)
        steps_layout.setSpacing(5)
        for text in ("点击登录，在弹出的网页中完成账号验证。", "也可导入任意浏览器导出的 cookies.txt 文件。"):
            step_label = _caption(CaptionLabel(text))
            step_label.setWordWrap(True)
            step_label.setStyleSheet("color: #64748b;")
            steps_layout.addWidget(step_label)
        layout.addWidget(steps)

        inline_status_row = QWidget(panel)
        inline_status_row.setStyleSheet("background: transparent; border: 0;")
        inline_status_layout = QHBoxLayout(inline_status_row)
        inline_status_layout.setContentsMargins(0, 0, 0, 0)
        inline_status_layout.setSpacing(8)
        inline_status_layout.addStretch(1)
        self.youtube_status_dot = QFrame(inline_status_row)
        self.youtube_status_dot.setFixedSize(10, 10)
        self.youtube_status_dot.setStyleSheet(f"background: {PLATFORM_STATUS_LOGGED_OUT}; border-radius: 5px;")
        self.youtube_status_text_label = BodyLabel("未登录")
        self.youtube_status_text_label.setStyleSheet(f"color: {PLATFORM_STATUS_LOGGED_OUT}; font-weight: 400;")
        inline_status_layout.addWidget(self.youtube_status_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        inline_status_layout.addWidget(self.youtube_status_text_label, 0, Qt.AlignmentFlag.AlignVCenter)
        inline_status_layout.addStretch(1)
        layout.addWidget(inline_status_row)

        self.youtube_login_mode = StyledComboBox()
        self.youtube_login_mode.addItems(["默认登录模式", "Firefox 兼容模式"])
        bind_text(self.youtube_login_mode.setToolTip, "Download", "默认模式无法登录时，可切换 Firefox 兼容模式；无需安装 Firefox。")
        layout.addWidget(self.youtube_login_mode)
        self.youtube_login_button = _caption(PrimaryPushButton("登录 YouTube"))
        self.youtube_login_button.clicked.connect(self._handle_youtube_login_clicked)
        layout.addWidget(self.youtube_login_button)
        self.import_youtube_cookie_button = _caption(PushButton(FIF.DOWNLOAD, "导入 Cookie 文件"))
        bind_text(self.import_youtube_cookie_button.setToolTip, "Download", "支持任何浏览器导出的 Netscape 格式 cookies.txt 文件。")
        self.import_youtube_cookie_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.import_youtube_cookie_button.clicked.connect(self._handle_import_youtube_cookie_clicked)
        layout.addWidget(self.import_youtube_cookie_button)

        button_row = QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.setSpacing(8)
        self.refresh_youtube_cookie_button = _caption(PushButton(FIF.SYNC, "刷新状态"))
        self.logout_youtube_cookie_button = _caption(PushButton("退出登录"))
        bind_text(self.logout_youtube_cookie_button.setToolTip, "Download", "关闭登录窗口并清除本地 YouTube 登录状态。")
        self.refresh_youtube_cookie_button.clicked.connect(self._refresh_youtube_cookie_status)
        self.logout_youtube_cookie_button.clicked.connect(self._handle_logout_youtube_cookie_clicked)
        button_row.addStretch(1)
        button_row.addWidget(self.refresh_youtube_cookie_button, 0)
        button_row.addWidget(self.logout_youtube_cookie_button, 0)
        button_row.addStretch(1)
        layout.addLayout(button_row)
        return panel

    def _build_account_status_card(self, parent: QWidget) -> QWidget:
        card = PanelCard(parent, padding=(16, 16, 16, 16), spacing=10)
        layout = card.create_vbox()
        layout.addWidget(self._create_panel_title("账号状态"))

        status_box = QFrame(card)
        status_box.setObjectName("AccountStatusBox")
        from krok_helper.theme_workbench import palette as _wb_pal, themed as _wb_th

        _wb_th(status_box, lambda: f"""
            QFrame#AccountStatusBox {{
                background: transparent;
                border: 0;
                border-radius: 8px;
            }}
            QFrame[accountRow="true"] {{
                background: transparent;
                border: 0;
            }}
        """)
        status_layout = QVBoxLayout(status_box)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(0)
        self.bilibili_status_row = self._create_account_status_row("Bilibili", SOURCE_BILIBILI)
        divider = QFrame(status_box)
        divider.setFixedHeight(1)
        _wb_th(divider, lambda: f"background: {_wb_pal().input_border}; border: 0;")
        self.youtube_status_row = self._create_account_status_row("YouTube", SOURCE_YOUTUBE)
        status_layout.addWidget(self.bilibili_status_row)
        status_layout.addWidget(divider)
        status_layout.addWidget(self.youtube_status_row)
        layout.addWidget(status_box)
        return card

    def _create_account_status_row(self, title: str, platform: str) -> ClickableFrame:
        row = ClickableFrame()
        row.setProperty("accountRow", True)
        row.setFixedHeight(46)
        row.clicked.connect(lambda platform=platform: self._switch_account_platform(platform))
        layout = QHBoxLayout(row)
        layout.setContentsMargins(10, 0, 10, 0)
        layout.setSpacing(8)

        icon = MiniAvatarLabel("B" if platform == SOURCE_BILIBILI else "▶", "#38bdf8" if platform == SOURCE_BILIBILI else "#ef4444")
        name_label = BodyLabel(title)
        from krok_helper.theme_workbench import palette as _wb_pal, themed as _wb_th
        _wb_th(name_label, lambda: f"color: {_wb_pal().text_primary};")
        dot = QFrame(row)
        dot.setFixedSize(10, 10)
        dot.setStyleSheet(f"background: {PLATFORM_STATUS_LOGGED_OUT}; border-radius: 5px;")
        status_label = BodyLabel("未登录")
        status_label.setStyleSheet(f"color: {PLATFORM_STATUS_LOGGED_OUT}; font-weight: 400;")

        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(name_label, 1, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(status_label, 0, Qt.AlignmentFlag.AlignVCenter)

        row.platform_icon = icon  # type: ignore[attr-defined]
        row.status_dot = dot  # type: ignore[attr-defined]
        row.status_label = status_label  # type: ignore[attr-defined]
        return row

    def _install_single_click_combo_behavior(self, combo: ComboBox) -> None:
        popup_view = getattr(combo, "view", None)
        if not callable(popup_view):
            return
        view = popup_view()
        if view is None:
            return
        view.pressed.connect(lambda index, combo=combo: self._handle_combo_popup_pressed(combo, index.row()))

    def _handle_combo_popup_pressed(self, combo: ComboBox, row: int) -> None:
        if row < 0 or row >= combo.count():
            return
        combo.setCurrentIndex(row)
        hide_popup = getattr(combo, "hidePopup", None)
        if callable(hide_popup):
            hide_popup()

    def _create_panel_title(self, text: str) -> QLabel:
        label = _caption(QLabel(text))
        label.setProperty("panelTitle", True)
        self.entry_widgets.append(label)
        return label

    def _create_section_title(self, text: str) -> QLabel:
        label = _caption(QLabel(text))
        label.setProperty("sectionTitle", True)
        return label

    def _set_combo_text_or_default(self, combo: ComboBox, value: str, fallback: str) -> None:
        target = value if value in [combo.itemText(index) for index in range(combo.count())] else fallback
        combo.setCurrentText(target)

    def _combo_int_value(self, combo: ComboBox, fallback: int) -> int:
        try:
            return int(combo.currentText() or fallback)
        except (TypeError, ValueError):
            return fallback

    def _settings_int_value(self, name: str, fallback: int) -> int:
        try:
            return int(getattr(self.settings, name, fallback) or fallback)
        except (TypeError, ValueError):
            return fallback

    def _load_settings(self) -> None:
        self._set_source(getattr(self.settings, "video_download_source", SOURCE_YOUTUBE))

    def _set_source(self, source: str) -> None:
        self.settings.video_download_source = source
        self._persist_settings(save=False)

    def _switch_account_platform(self, platform: str) -> None:
        if not hasattr(self, "account_stack"):
            return
        index = 1 if platform == SOURCE_YOUTUBE else 0
        self.account_stack.setCurrentIndex(index)
        for i, segment in enumerate((self.bilibili_segment, self.youtube_segment)):
            selected = i == index
            if segment.property("selected") == selected:
                continue
            segment.setProperty("selected", selected)
            # Only an actual selection change needs the property selector rerun.
            for widget in (segment, segment.title_label):
                style = widget.style()
                style.unpolish(widget)
                style.polish(widget)
                widget.update()

    def _set_platform_dot(self, widget: QWidget, color: str) -> None:
        widget.setStyleSheet(f"background: {color}; border-radius: 5px;")

    def _refresh_account_status_rows(self) -> None:
        if hasattr(self, "bilibili_segment"):
            bili_logged_in = self._bilibili_profile is not None
            bili_color = PLATFORM_STATUS_LOGGED_IN if bili_logged_in else PLATFORM_STATUS_LOGGED_OUT
            self._set_platform_dot(self.bilibili_segment.status_dot, bili_color)  # type: ignore[attr-defined]
            self._set_platform_dot(self.bilibili_status_row.status_dot, bili_color)  # type: ignore[attr-defined]
            self.bilibili_status_row.status_label.setText(  # type: ignore[attr-defined]
                _t("已登录" if self._bilibili_profile else "未登录")
            )
            self.bilibili_status_row.status_label.setStyleSheet(  # type: ignore[attr-defined]
                f"color: {bili_color}; font-weight: 400;"
            )
            self.bilibili_status_row.platform_icon.set_avatar(  # type: ignore[attr-defined]
                self._bilibili_profile.avatar_bytes if self._bilibili_profile else b"",
                self._bilibili_profile.nickname if self._bilibili_profile else "B",
                "#38bdf8",
            )

        if hasattr(self, "youtube_segment"):
            yt_logged_in = self._youtube_profile is not None
            yt_color = (PLATFORM_STATUS_LOGGED_IN if self._youtube_profile.nickname == "已验证" else PLATFORM_STATUS_PENDING) if yt_logged_in else PLATFORM_STATUS_LOGGED_OUT
            self._set_platform_dot(self.youtube_segment.status_dot, yt_color)  # type: ignore[attr-defined]
            self._set_platform_dot(self.youtube_status_row.status_dot, yt_color)  # type: ignore[attr-defined]
            self.youtube_status_row.status_label.setText(  # type: ignore[attr-defined]
                _t(self._youtube_profile.nickname if self._youtube_profile else "未登录")
            )
            self.youtube_status_row.status_label.setStyleSheet(  # type: ignore[attr-defined]
                f"color: {yt_color}; font-weight: 400;"
            )

    def _set_cookie_status_display(self, text: str, color: str, **values) -> None:
        self._cookie_status_source, self._cookie_status_values = text, values
        self.cookie_status_text_label.setText(_t(text, **values))
        self.cookie_status_text_label.setStyleSheet(f"color: {color}; font-weight: 400;")
        self.cookie_status_dot.setStyleSheet(f"background: {color}; border-radius: 5px;")
        self._refresh_account_status_rows()

    def _apply_account_profile(self, profile: BilibiliAccountProfile | None) -> None:
        if profile is None:
            self._bilibili_profile = None
            self.account_profile_widget.hide()
            self.qr_wrapper.show()
            self.logout_cookie_button.setEnabled(False)
            self._refresh_account_status_rows()
            return

        self._bilibili_profile = profile
        self.account_avatar_label.set_avatar(profile.avatar_bytes, profile.nickname)
        self.account_name_label.setText(profile.nickname or _t("Bilibili 用户"))
        self.account_profile_widget.show()
        self.qr_wrapper.hide()
        self.logout_cookie_button.setEnabled(True)
        self._refresh_account_status_rows()

    def _clear_account_profile(self) -> None:
        self._bilibili_profile = None
        self.account_avatar_label.set_avatar(b"", "B")
        self.account_name_label.setText(_t("Bilibili 用户"))
        self.account_profile_widget.hide()
        self.qr_wrapper.show()
        self.logout_cookie_button.setEnabled(False)
        self._refresh_account_status_rows()

    def _handle_refresh_cookie_clicked(self) -> None:
        def apply(result: BilibiliLoginCheck) -> None:
            self._apply_cookie_status(result.profile)
            if not result.logged_in:
                self._start_qr_login_unless_logged_in(None, force_restart=True)

        self._check_bilibili_login(apply)

    def _handle_logout_cookie_clicked(self) -> None:
        self._stop_qr_login()
        self.cookie_manager.clear_cookie()
        # Results of probes started with the old cookie must not log us back in.
        self._bilibili_check_generation += 1
        self._recent_bilibili_login_deadline = 0.0
        self._clear_account_profile()
        self._set_cookie_status_display("未登录", PLATFORM_STATUS_LOGGED_OUT)
        self.qr_placeholder.set_message("已退出登录，正在生成新的二维码…")
        self._set_parse_status("已退出 Bilibili 登录，并清空本地 Cookie。")
        self.bilibiliAccountChanged.emit()
        self._start_qr_login_unless_logged_in(None, force_restart=True)

    def _check_bilibili_login(self, on_result: Callable[[BilibiliLoginCheck], None]) -> None:
        if self._login_shut_down:
            return
        self._bilibili_check_queued.append(on_result)
        if self._bilibili_check_inflight is None and not self._bilibili_check_scheduled:
            self._bilibili_check_scheduled = True
            QTimer.singleShot(0, self._start_bilibili_login_probe)

    def _start_bilibili_login_probe(self) -> None:
        self._bilibili_check_scheduled = False
        if self._bilibili_check_inflight is not None or not self._bilibili_check_queued:
            return
        self._bilibili_check_inflight = self._bilibili_check_queued
        self._bilibili_check_queued = []
        generation = self._bilibili_check_generation
        cookie_manager = self.cookie_manager
        notify = self._bilibiliLoginChecked

        def run() -> None:
            try:
                result = probe_bilibili_login(cookie_manager)
            except Exception:  # noqa: BLE001
                log.exception("检查哔哩哔哩登录状态失败")
                result = BilibiliLoginCheck(None, False)
            try:
                notify.emit(generation, result)
            except (RuntimeError, AttributeError):
                # The page was destroyed meanwhile; PyQt reports a deleted
                # sender as either error depending on teardown timing.
                pass

        threading.Thread(target=run, name="krok-bilibili-login-check", daemon=True).start()

    def _deliver_bilibili_login_check(self, generation: int, result: object) -> None:
        callbacks = self._bilibili_check_inflight or []
        self._bilibili_check_inflight = None
        if generation == self._bilibili_check_generation and isinstance(result, BilibiliLoginCheck):
            for callback in callbacks:
                callback(result)
        # Requests made while the probe ran may depend on newer cookie state.
        if self._bilibili_check_queued and not self._bilibili_check_scheduled:
            self._bilibili_check_scheduled = True
            QTimer.singleShot(0, self._start_bilibili_login_probe)

    def _refresh_youtube_cookie_status(self) -> None:
        self._youtube_profile = self.cookie_manager.get_profile(SOURCE_YOUTUBE)
        logged_in = self._youtube_profile is not None
        color = (PLATFORM_STATUS_LOGGED_IN if self._youtube_profile.nickname == "已验证" else PLATFORM_STATUS_PENDING) if logged_in else PLATFORM_STATUS_LOGGED_OUT
        text = self._youtube_profile.nickname if self._youtube_profile else "未登录"
        if hasattr(self, "youtube_status_text_label"):
            self.youtube_status_text_label.setText(_t(text))
            self.youtube_status_text_label.setStyleSheet(f"color: {color}; font-weight: 400;")
            self.youtube_status_dot.setStyleSheet(f"background: {color}; border-radius: 5px;")
            busy = self._youtube_login.is_running()
            self.logout_youtube_cookie_button.setEnabled(self.cookie_manager.has_cookie(SOURCE_YOUTUBE) or busy)
            self.logout_youtube_cookie_button.setText(_t("退出登录"))
        self._refresh_account_status_rows()

    def _handle_youtube_login_clicked(self) -> None:
        mode = "firefox" if self.youtube_login_mode.currentIndex() == 1 else "default"
        try:
            self._youtube_login.start(mode)
        except (OSError, ValueError):
            self._set_parse_status("无法打开登录窗口，请检查设置或改用 Cookie 文件导入。")

    def _youtube_login_busy_changed(self, busy: bool) -> None:
        self.youtube_login_button.setEnabled(not busy)
        self.youtube_login_mode.setEnabled(not busy)
        self.import_youtube_cookie_button.setEnabled(not busy)
        self._refresh_youtube_cookie_status()
        self._set_parse_status("请在登录窗口中完成登录。" if busy else "登录窗口已关闭。")

    def _handle_import_youtube_cookie_clicked(self) -> None:
        if self._youtube_login.is_running():
            return
        filename, _ = QFileDialog.getOpenFileName(self, _t("导入 YouTube Cookie"), "", _t("Cookie 文件 (*.txt);;所有文件 (*)"))
        if not filename:
            return
        try:
            path = self.cookie_manager.import_youtube_cookie_file(Path(filename))
        except (OSError, ValueError):
            self._set_parse_status("导入失败：请选择含有效 YouTube 登录 Cookie 的 Netscape 文件，原有状态已保留。")
            return
        self._handle_youtube_cookie_import_succeeded(str(path))

    def _handle_youtube_cookie_import_succeeded(self, cookie_path: str) -> None:
        status = self.cookie_manager.youtube_cookie_status()
        self._set_parse_status("YouTube Cookie {status}，请重新解析视频后下载。", status=lambda: _t(status))
        self._refresh_youtube_cookie_status()

    def _handle_youtube_cookie_import_failed(self, message: str) -> None:
        self._set_parse_status("YouTube Cookie 导入失败：{message}", message=lambda: _download_message(message))
        self._refresh_youtube_cookie_status()

    def _handle_cookie_import_worker_finished(self) -> None:
        self.import_youtube_cookie_button.setEnabled(True)
        self._cookie_import_worker = None

    def _handle_logout_youtube_cookie_clicked(self) -> None:
        self._youtube_login.cancel()
        self.cookie_manager.clear(SOURCE_YOUTUBE)
        self._set_parse_status("已退出 YouTube 登录，并清空本地 Cookie。")
        self._refresh_youtube_cookie_status()

    def shutdown_youtube_login(self) -> None:
        self._youtube_login.cancel()

    def shutdown_login(self) -> None:
        """工作台交接或关窗时一并撤销自动扫码和未返回的登录探测。"""
        if self._login_shut_down:
            return
        self._login_shut_down = True
        self._bilibili_check_generation += 1
        self._bilibili_check_queued.clear()
        self._stop_qr_login()
        self.shutdown_youtube_login()

    def _stop_qr_login(self) -> None:
        worker, self._qr_login_worker = self._qr_login_worker, None
        if worker is not None:
            worker.stop()
            worker.deleteLater()

    def closeEvent(self, event) -> None:
        self.shutdown_login()
        super().closeEvent(event)

    def _ensure_qr_login(self, force_restart: bool = False) -> None:
        self._check_bilibili_login(
            lambda result: self._start_qr_login_unless_logged_in(result.profile, force_restart)
        )

    def _start_qr_login_unless_logged_in(
        self, profile: BilibiliAccountProfile | None, force_restart: bool = False
    ) -> None:
        if self._login_shut_down:
            return
        if profile is not None:
            self._apply_account_profile(profile)
            self.qr_placeholder.set_message("当前已登录，如需重新扫码可点击刷新状态")
            return

        self._clear_account_profile()
        if self._qr_login_worker is not None:
            if not force_restart:
                return
            self._stop_qr_login()

        self.qr_placeholder.set_message("正在生成二维码…")
        self._qr_login_worker = BilibiliQrLoginWorker(self.cookie_manager, self)
        self._qr_login_worker.resultReady.connect(self._handle_qr_result, Qt.ConnectionType.QueuedConnection)
        self._qr_login_worker.start()

    def _handle_qr_result(self, result: object) -> None:
        """已排队的结果可能属于已注销或已刷新的一轮，只有当前会话能更改帐号。"""
        if self._qr_login_worker is None or self.sender() is not self._qr_login_worker:
            return
        if isinstance(result, QrLoginTicket):
            self._handle_qr_ready(result.image_bytes, result.login_url)
            self._handle_qr_status_changed({"code": 86101, "message": "请使用哔哩哔哩 App 扫码"})
        elif isinstance(result, QrLoginStatus):
            self._handle_qr_status_changed({"code": result.code, "message": result.message, "success": result.success})
        elif isinstance(result, BilibiliQrLoginService):
            try:
                path = result.save_login_cookies()
            except OSError as exc:
                self._handle_qr_login_failed(str(exc))
            else:
                self._handle_qr_login_succeeded(str(path))
        elif isinstance(result, str):
            self._handle_qr_login_failed(result)
        elif result is None:
            self._stop_qr_login()
            self._handle_qr_worker_finished()

    def _handle_qr_ready(self, image_bytes: bytes, login_url: str) -> None:
        self.qr_placeholder.set_qr_image(image_bytes, login_url)

    def _handle_qr_status_changed(self, status_payload: object) -> None:
        if isinstance(status_payload, dict):
            raw_code = status_payload.get("code")
            try:
                status_code = int(raw_code) if raw_code not in (None, "") else -1
            except (TypeError, ValueError):
                status_code = -1
            message = str(status_payload.get("message") or "")
        else:
            status_code = -1
            message = str(status_payload or "")

        if self._bilibili_profile is not None and status_code in (86090, 86101):
            return
        if status_code == 86090 or "确认" in message:
            self._set_cookie_status_display("等待确认", PLATFORM_STATUS_PENDING)
            self.qr_placeholder.set_message("已扫码，请在手机上确认登录")
            return
        if status_code == 86038 or "过期" in message:
            self._set_cookie_status_display("二维码已过期", PLATFORM_STATUS_PENDING)
            self.qr_placeholder.set_message("二维码已过期，点击刷新状态重新生成")
            return
        if status_code == 0 or "成功" in message:
            self._set_cookie_status_display("已登录", PLATFORM_STATUS_LOGGED_IN)
            self.qr_placeholder.set_message("登录成功，正在同步账号信息…")
            return
        if status_code == 86101:
            self._set_cookie_status_display("待扫码", PLATFORM_STATUS_LOGGED_OUT)
            return
        if message:
            self._set_cookie_status_display("状态码 {code}", PLATFORM_STATUS_PENDING, code=status_code)
            self.qr_placeholder.set_message(message)
            return
        self._set_cookie_status_display("未登录", PLATFORM_STATUS_LOGGED_OUT)

    def _handle_qr_login_succeeded(self, cookie_path: str) -> None:
        self._recent_bilibili_login_deadline = time.monotonic() + 10.0
        self._set_cookie_status_display("已登录", PLATFORM_STATUS_LOGGED_IN)
        self.qr_placeholder.set_message("登录成功，正在同步账号信息…")
        self._set_parse_status("扫码登录成功，Cookie 已保存到 {path}。", path=cookie_path or self.cookie_manager.resolved_cookie_path())
        self._refresh_cookie_status_with_retry(remaining=6)
        self.bilibiliAccountChanged.emit()

    def _handle_qr_login_failed(self, message: str) -> None:
        self._clear_account_profile()
        self.qr_placeholder.set_message("二维码加载失败，点击二维码可在浏览器中打开登录页")
        self._set_parse_status("Bilibili 扫码登录失败：{message}", message=lambda: _download_message(message))

    def _handle_qr_worker_finished(self) -> None:
        if (
            self._bilibili_profile is not None
            or self.cookie_manager.has_cookie()
            or time.monotonic() < self._recent_bilibili_login_deadline
        ):
            self._refresh_cookie_status()

    def _refresh_cookie_status(self) -> None:
        self._check_bilibili_login(lambda result: self._apply_cookie_status(result.profile))

    def _apply_cookie_status(self, profile: BilibiliAccountProfile | None) -> None:
        if profile is not None:
            self._apply_account_profile(profile)
            self._set_cookie_status_display("已登录", PLATFORM_STATUS_LOGGED_IN)
            self._recent_bilibili_login_deadline = 0.0
            return

        if self.cookie_manager.has_cookie() and time.monotonic() < self._recent_bilibili_login_deadline:
            self._clear_account_profile()
            self.qr_placeholder.set_message("登录成功，正在同步账号信息…")
            self._set_cookie_status_display("已登录", PLATFORM_STATUS_LOGGED_IN)
            return

        self._clear_account_profile()
        if self.cookie_manager.has_cookie():
            self._set_cookie_status_display("Cookie 无效", PLATFORM_STATUS_PENDING)
            return
        self._set_cookie_status_display("未登录", PLATFORM_STATUS_LOGGED_OUT)

    def _refresh_cookie_status_with_retry(self, remaining: int) -> None:
        def apply(result: BilibiliLoginCheck) -> None:
            self._apply_cookie_status(result.profile)
            if remaining > 0 and result.profile is None:
                QTimer.singleShot(1000, lambda: self._refresh_cookie_status_with_retry(remaining - 1))

        self._check_bilibili_login(apply)

    def _choose_save_dir_for(self, target: LineEdit) -> None:
        directory = QFileDialog.getExistingDirectory(self, _t("选择保存路径"), target.text().strip() or str(Path.home()))
        if not directory:
            return
        target.setText(directory)

    def _set_current_ytdlp_version(self, label: QLabel) -> None:
        try:
            version = YtDlpService(app_settings=self.settings).get_ytdlp_version()
        except Exception as exc:  # noqa: BLE001
            bind_text(label.setText, "Download", "未检测到：{error}", error=str(exc))
        else:
            bind_text(label.setText, "Download", "{version}", version=version)

    def _set_aria2c_hint(self, label: QLabel) -> None:
        try:
            path = YtDlpService(app_settings=self.settings).find_aria2c()
        except Exception:  # noqa: BLE001
            path = ""
        if path:
            bind_text(label.setText, "Download", "已检测到 aria2c：{path}", path=path)
        else:
            bind_text(label.setText, "Download", "未检测到 aria2c，将自动退回 HTTP 分块下载（较慢但同样抗断流）。")

    def _safe_set_widget_enabled(self, widget: QWidget, enabled: bool) -> None:
        try:
            widget.setEnabled(enabled)
        except RuntimeError:
            pass

    def _start_ytdlp_update(self, version_label: QLabel, update_button: PushButton) -> None:
        if self._ytdlp_update_worker is not None and self._ytdlp_update_worker.isRunning():
            self._set_parse_status("yt-dlp 正在更新，请稍候。")
            return

        update_button.setEnabled(False)
        bind_text(version_label.setText, "Download", "正在更新 yt-dlp…")
        self._set_parse_status("正在更新 yt-dlp，请稍候。")
        worker = YtDlpUpdateWorker(self.settings, self)
        self._ytdlp_update_worker = worker
        worker.updateSucceeded.connect(
            lambda version, output: self._handle_ytdlp_update_succeeded(version_label, version, output)
        )
        worker.updateFailed.connect(lambda message: self._handle_ytdlp_update_failed(version_label, message))
        worker.finished.connect(lambda: self._safe_set_widget_enabled(update_button, True))
        worker.finished.connect(self._handle_ytdlp_update_worker_finished)
        worker.start()

    def _handle_ytdlp_update_succeeded(self, version_label: QLabel, version_text: str, output: str) -> None:
        try:
            bind_text(version_label.setText, "Download", "{version}", version=version_text)
        except RuntimeError:  # the settings dialog closed while the update ran
            pass
        self._set_parse_status("yt-dlp 更新完成。")
        if output:
            self._parse_tooltip_errors = [_download_message(output)]
            self._refresh_parse_error_tooltip()

    def _handle_ytdlp_update_failed(self, version_label: QLabel, message: str) -> None:
        try:
            self._set_current_ytdlp_version(version_label)
        except RuntimeError:  # the settings dialog closed while the update ran
            pass
        self._set_parse_status("yt-dlp 更新失败：{message}", message=lambda: _download_message(message))

    def _handle_ytdlp_update_worker_finished(self) -> None:
        self._ytdlp_update_worker = None

    def _sync_naming_rule_edit_visibility(self, naming_rule_combo: ComboBox, custom_template_edit: LineEdit) -> None:
        custom_template_edit.setVisible(naming_rule_combo.currentData() == NAMING_RULE_CUSTOM)

    def _open_download_settings_dialog(self) -> None:
        dialog = QDialog(resolve_fluent_dialog_parent(self))
        dialog.setMinimumWidth(560)
        parent_window = resolve_fluent_dialog_parent(self)
        if parent_window is not None:
            dialog.setWindowIcon(parent_window.windowIcon())

        form_layout = QVBoxLayout(dialog)
        form_layout.setContentsMargins(24, 24, 24, 20)
        form_layout.setSpacing(12)
        form_layout.addWidget(_caption(SubtitleLabel("下载设置")))
        form_layout.addWidget(_caption(CaptionLabel("保存路径")))

        save_path_row = QHBoxLayout()
        save_path_row.setContentsMargins(0, 0, 0, 0)
        save_path_row.setSpacing(8)
        save_dir_edit = LineEdit()
        save_dir_edit.setText(getattr(self.settings, "video_download_save_dir", "") or str(Path.home() / "Downloads"))
        browse_button = ToolButton(FIF.FOLDER)
        browse_button.setFixedSize(38, 38)
        browse_button.clicked.connect(lambda: self._choose_save_dir_for(save_dir_edit))
        save_path_row.addWidget(save_dir_edit, 1)
        save_path_row.addWidget(browse_button, 0)
        form_layout.addLayout(save_path_row)
        from krok_helper.project_folder_ui import output_override_hint

        folder_hint = output_override_hint(DOWNLOAD_OUTPUT_KEY, self._own_save_dir())
        if folder_hint:
            folder_hint_label = CaptionLabel()
            folder_hint_label.setWordWrap(True)
            bind_text(folder_hint_label.setText, "ProjectFolder", folder_hint)
            form_layout.addWidget(folder_hint_label)

        form_layout.addWidget(self._create_section_title("并发下载"))
        concurrent_combo = StyledComboBox()
        concurrent_combo.setMinimumHeight(40)
        concurrent_combo.addItems(CONCURRENT_COUNT_OPTIONS)
        self._set_combo_text_or_default(
            concurrent_combo,
            str(self._settings_int_value("video_download_concurrent_count", 3)),
            "3",
        )
        self._install_single_click_combo_behavior(concurrent_combo)
        form_layout.addWidget(concurrent_combo)

        form_layout.addWidget(self._create_section_title("网络设置"))
        form_layout.addWidget(_caption(CaptionLabel("超时时间（秒）")))
        timeout_combo = StyledComboBox()
        timeout_combo.setMinimumHeight(40)
        timeout_combo.addItems(TIMEOUT_OPTIONS)
        self._set_combo_text_or_default(timeout_combo, str(self._settings_int_value("video_download_timeout", DEFAULT_TIMEOUT)), str(DEFAULT_TIMEOUT))
        self._install_single_click_combo_behavior(timeout_combo)
        form_layout.addWidget(timeout_combo)

        form_layout.addWidget(_caption(CaptionLabel("重试次数")))
        retry_combo = StyledComboBox()
        retry_combo.setMinimumHeight(40)
        retry_combo.addItems(RETRY_COUNT_OPTIONS)
        self._set_combo_text_or_default(retry_combo, str(self._settings_int_value("video_download_retry_count", 3)), "3")
        self._install_single_click_combo_behavior(retry_combo)
        form_layout.addWidget(retry_combo)

        aria2c_checkbox = _caption(CheckBox("B 站使用多线程下载（aria2c）"))
        aria2c_checkbox.setChecked(bool(getattr(self.settings, "video_download_use_aria2c", True)))
        aria2c_hint = CaptionLabel()
        aria2c_hint.setWordWrap(True)
        self._set_aria2c_hint(aria2c_hint)
        aria2c_hint.setStyleSheet("color: #64748b;")
        form_layout.addWidget(aria2c_checkbox)
        form_layout.addWidget(aria2c_hint)

        form_layout.addWidget(self._create_section_title("yt-dlp"))
        ytdlp_row = QHBoxLayout()
        ytdlp_row.setContentsMargins(0, 0, 0, 0)
        ytdlp_row.setSpacing(8)
        ytdlp_version_label = CaptionLabel()
        ytdlp_version_label.setWordWrap(True)
        self._set_current_ytdlp_version(ytdlp_version_label)
        ytdlp_version_label.setStyleSheet("color: #64748b;")
        ytdlp_update_button = _caption(PushButton(FIF.UPDATE, "更新 yt-dlp"))
        ytdlp_update_button.clicked.connect(lambda: self._start_ytdlp_update(ytdlp_version_label, ytdlp_update_button))
        ytdlp_row.addWidget(ytdlp_version_label, 1, Qt.AlignmentFlag.AlignVCenter)
        ytdlp_row.addWidget(ytdlp_update_button, 0)
        form_layout.addLayout(ytdlp_row)

        button_row = QHBoxLayout()
        button_row.setSpacing(12)
        save_button = _caption(PrimaryPushButton("保存", dialog))
        cancel_button = _caption(PushButton("取消", dialog))
        save_button.clicked.connect(dialog.accept)
        cancel_button.clicked.connect(dialog.reject)
        button_row.addWidget(save_button, 1)
        button_row.addWidget(cancel_button, 1)
        form_layout.addSpacing(4)
        form_layout.addLayout(button_row)

        if not self._exec_dialog(dialog, "下载设置"):
            return
        self.settings.video_download_save_dir = save_dir_edit.text().strip() or str(Path.home() / "Downloads")
        self.settings.video_download_concurrent_count = self._combo_int_value(concurrent_combo, 3)
        self.settings.video_download_timeout = self._combo_int_value(timeout_combo, DEFAULT_TIMEOUT)
        self.settings.video_download_retry_count = self._combo_int_value(retry_combo, 3)
        self.settings.video_download_use_aria2c = bool(aria2c_checkbox.isChecked())
        self._persist_settings()
        self._refresh_preferences()

    def _persist_settings(self, *args, save: bool = True) -> None:
        del args
        if not hasattr(self.settings, "video_download_merge_video_audio"):
            self.settings.video_download_merge_video_audio = True
        if not hasattr(self.settings, "video_download_download_thumbnail"):
            self.settings.video_download_download_thumbnail = False
        self.settings.video_download_download_subtitle = False
        if not getattr(self.settings, "video_download_save_dir", ""):
            self.settings.video_download_save_dir = str(Path.home() / "Downloads")
        if not getattr(self.settings, "video_download_naming_rule", ""):
            self.settings.video_download_naming_rule = NAMING_RULE_TITLE
        if not getattr(self.settings, "video_download_custom_template", ""):
            self.settings.video_download_custom_template = DEFAULT_CUSTOM_TEMPLATE
        self.settings.video_download_concurrent_count = self._settings_int_value("video_download_concurrent_count", 3)
        self.settings.video_download_timeout = self._settings_int_value("video_download_timeout", DEFAULT_TIMEOUT)
        self.settings.video_download_retry_count = self._settings_int_value("video_download_retry_count", 3)
        self.settings.video_download_use_aria2c = bool(getattr(self.settings, "video_download_use_aria2c", True))
        self.settings.video_download_cookie_path = ""
        if save:
            self._save_settings()
            self.settingsChanged.emit()

    def _input_changed(self) -> None:
        self._input_parsed = False
        if not self._parse_worker:
            self._set_parse_status("")
            self._parse_tooltip_errors = []
            self._refresh_parse_error_tooltip()
            self.retry_parse_button.hide()
        self._refresh_parse_button()
        self._layout_timer.start(0)

    def _refresh_parse_button(self) -> None:
        count = sum(bool(line.strip()) for line in self.link_input.toPlainText().splitlines())
        if self._parse_worker is not None:
            text = _t("解析中…")
        else:
            text = _t("解析 {count} 条", count=count) if count > 1 else _t("解析")
        self.parse_button.setText(text)
        self.clear_input_button.setEnabled(bool(self.link_input.toPlainText()))

    def _start_parse(self) -> None:
        urls = [line.strip() for line in self.link_input.toPlainText().splitlines() if line.strip()]
        self._parse_links(urls)

    def _parse_links(self, urls: list[str]) -> None:
        if self._parse_worker is not None:
            self._set_parse_status("正在解析，请稍候。")
            return
        if not urls:
            self._set_parse_status("请输入至少一个视频链接或 BV 号。")
            return

        cookie_files_by_source = {
            SOURCE_BILIBILI: self.cookie_manager.get_cookie_path(SOURCE_BILIBILI)
            or str(self.cookie_manager.resolved_cookie_path(SOURCE_BILIBILI)),
            SOURCE_YOUTUBE: self.cookie_manager.get_cookie_path(SOURCE_YOUTUBE)
            or str(self.cookie_manager.resolved_cookie_path(SOURCE_YOUTUBE)),
        }
        self.retry_parse_button.hide()
        self.parse_button.setEnabled(False)
        self._set_parse_status("正在解析 {count} 个链接…", count=len(urls))
        self._submitted_input = self.link_input.toPlainText()
        self._parse_worker = ParseLinksWorker(urls, cookie_files_by_source, self.settings, self)
        self._parse_worker.batchFinished.connect(self._handle_parse_finished)
        self._parse_worker.finished.connect(self._handle_parse_worker_finished)
        self._refresh_parse_button()
        self._parse_worker.start()

    def _handle_parse_finished(self, batch: ParsedBatch) -> None:
        parsed_count = 0
        first_new_task_id = ""
        existing_count = 0
        first_existing_task_id = ""
        selected_infos = self._select_infos_from_parsed_batch(batch)
        for info in selected_infos:
            existing = self._find_existing_task_for_info(info)
            if existing is not None:
                if classify_existing_task(existing) == "update":
                    previous_option_id = existing.selected_format.option_id if existing.selected_format else ""
                    existing.url = info.url
                    existing.info = info
                    existing.title = info.title
                    existing.source = info.source
                    existing.available_formats = list(info.formats)
                    existing.selected_format = self._find_matching_format(existing.available_formats, previous_option_id)
                    if existing.selected_format is None:
                        existing.selected_format = self._select_default_format(info.formats)
                    self._apply_task_audio_track(existing, existing.selected_audio_track_id)
                    existing.filesize = self._preferred_task_filesize(existing)
                existing_count += 1
                if not first_existing_task_id:
                    first_existing_task_id = existing.task_id
                continue

            task = self._create_download_task(info)
            self._tasks.append(task)
            self._task_index[task.task_id] = task
            parsed_count += 1
            if not first_new_task_id:
                first_new_task_id = task.task_id

        if first_new_task_id:
            self._current_task_id = first_new_task_id
        elif first_existing_task_id:
            self._current_task_id = first_existing_task_id
        elif selected_infos and not self._current_task_id:
            self._current_task_id = self._tasks[0].task_id

        if selected_infos:
            first_source = selected_infos[0].source
            if first_source in (SOURCE_YOUTUBE, SOURCE_BILIBILI):
                self._set_source(first_source)

        counts = (
            ("成功解析 {count} 个链接", parsed_count),
            ("{count} 个视频已存在，未重复添加", existing_count),
            ("{count} 个分 P 未添加", len(batch.infos) - len(selected_infos)),
            ("{count} 个链接失败", len(batch.errors)),
        )
        if any(count for _, count in counts):
            self._set_parse_status("{summary}", summary=lambda: _t("，").join(
                _t(source, count=count) for source, count in counts if count
            ))
        else:
            self._set_parse_status("没有可用的解析结果。")
        if selected_infos:
            self.task_filter.setCurrentIndex(0)
        self._input_parsed = not batch.errors and self._submitted_input == self.link_input.toPlainText()
        self._failed_urls = list(batch.failed_urls)
        self.retry_parse_button.setVisible(bool(self._failed_urls))
        self._parse_tooltip_errors = batch.errors
        if batch.errors:
            self._refresh_parse_error_tooltip()
            from krok_helper.media_tools_ui import offer_media_tools

            offer_media_tools(self, "\n".join(batch.errors))
        self._refresh_preview()
        self._refresh_download_table()

    def _select_infos_from_parsed_batch(self, batch: ParsedBatch) -> list[VideoInfo]:
        groups = batch.groups or [ParsedVideoGroup(source_url="", infos=[info]) for info in batch.infos]
        selected: list[VideoInfo] = []
        for group in groups:
            if len(group.infos) > 1 and group.infos[0].source == SOURCE_BILIBILI:
                chosen = self._choose_bilibili_parts(group.infos)
                selected.extend(chosen)
                continue
            selected.extend(group.infos)
        return selected

    def _choose_bilibili_parts(self, infos: list[VideoInfo]) -> list[VideoInfo]:
        dialog = QDialog(resolve_fluent_dialog_parent(self))
        dialog.setMinimumWidth(700)
        parent_window = resolve_fluent_dialog_parent(self)
        if parent_window is not None:
            dialog.setWindowIcon(parent_window.windowIcon())

        shell = QVBoxLayout(dialog)
        shell.setContentsMargins(24, 24, 24, 20)
        shell.setSpacing(12)
        shell.addWidget(_caption(SubtitleLabel("选择要添加到下载列表的分 P")))

        hint = _caption(CaptionLabel("检测到这是一个 Bilibili 多分 P 视频。勾选需要下载的分 P 后再添加到下载列表。"))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #64748b;")
        shell.addWidget(hint)

        scroll_area = QScrollArea(dialog)
        scroll_area.setWidgetResizable(True)
        scroll_area.setStyleSheet("QScrollArea { background: transparent; border: 1px solid #e5e7eb; border-radius: 8px; }")
        content = QWidget(scroll_area)
        content.setStyleSheet("background: transparent; border: 0;")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(10, 10, 10, 10)
        content_layout.setSpacing(8)

        checkboxes: list[CheckBox] = []
        for index, info in enumerate(infos, start=1):
            checkbox = CheckBox(f"P{index}. {info.title or _t('未命名视频')}")
            checkbox.setChecked(index == 1)
            checkbox.setToolTip(info.webpage_url or info.url)
            content_layout.addWidget(checkbox)
            checkboxes.append(checkbox)
        content_layout.addStretch(1)
        scroll_area.setWidget(content)
        scroll_area.setMinimumHeight(260)
        shell.addWidget(scroll_area, 1)

        tool_row = QHBoxLayout()
        tool_row.setContentsMargins(0, 0, 0, 0)
        select_all_button = _caption(PushButton("全选"))
        clear_button = _caption(PushButton("全不选"))
        select_all_button.clicked.connect(lambda: [checkbox.setChecked(True) for checkbox in checkboxes])
        clear_button.clicked.connect(lambda: [checkbox.setChecked(False) for checkbox in checkboxes])
        tool_row.addWidget(select_all_button)
        tool_row.addWidget(clear_button)
        tool_row.addStretch(1)
        shell.addLayout(tool_row)

        button_row = QHBoxLayout()
        button_row.setSpacing(12)
        add_button = _caption(PrimaryPushButton("添加选中分 P", dialog))
        cancel_button = _caption(PushButton("取消", dialog))
        add_button.clicked.connect(dialog.accept)
        cancel_button.clicked.connect(dialog.reject)
        button_row.addWidget(add_button, 1)
        button_row.addWidget(cancel_button, 1)
        shell.addSpacing(4)
        shell.addLayout(button_row)

        if not self._exec_dialog(dialog, "选择 Bilibili 分 P"):
            return []
        return [info for info, checkbox in zip(infos, checkboxes, strict=False) if checkbox.isChecked()]

    def _handle_parse_worker_finished(self) -> None:
        self.parse_button.setEnabled(True)
        worker, self._parse_worker = self._parse_worker, None
        if worker is not None:
            worker.deleteLater()
        self._refresh_parse_button()

    def _select_default_format(self, formats: list[FormatOption]) -> FormatOption | None:
        return select_default_format(formats)

    def _find_matching_format(self, formats: list[FormatOption], option_id: str) -> FormatOption | None:
        return find_matching_format(formats, option_id)

    def _find_existing_task_for_info(self, info: VideoInfo) -> DownloadTask | None:
        return find_existing_task_for_info(self._tasks, info)

    def _video_identity_keys(self, *urls: str) -> set[str]:
        return video_identity_keys(*urls)

    def _preferred_task_filesize(self, task: DownloadTask) -> int | None:
        if task.status == TASK_STATUS_COMPLETED and task.filesize:
            return task.filesize
        if task.selected_format:
            return task.selected_format.filesize
        if task.info and task.info.filesize:
            return task.info.filesize
        return task.filesize

    def _task_filesize_text(self, task: DownloadTask) -> str:
        size = self._preferred_task_filesize(task)
        estimated = bool(task.selected_format and task.selected_format.filesize_is_estimate)
        if task.status == TASK_STATUS_COMPLETED:
            estimated = False
        elif size is None and task.downloaded_bytes > 0:
            size = task.filesize
            estimated = True
        return _file_size(size, estimated=estimated)

    def _create_download_task(
        self,
        info: VideoInfo,
        selected_option_id: str = "",
        selected_audio_track_id: str = "",
    ) -> DownloadTask:
        available_formats = list(info.formats)
        selected_format = self._find_matching_format(available_formats, selected_option_id)
        if selected_format is None:
            selected_format = self._select_default_format(available_formats)
        naming_rule = getattr(self.settings, "video_download_naming_rule", NAMING_RULE_TITLE) or NAMING_RULE_TITLE
        if naming_rule not in (NAMING_RULE_TITLE, NAMING_RULE_TITLE_UPLOADER, NAMING_RULE_CUSTOM):
            naming_rule = NAMING_RULE_TITLE
        task = DownloadTask(
            task_id=uuid.uuid4().hex,
            url=info.url,
            title=info.title,
            source=info.source,
            selected_format=selected_format,
            filesize=info.filesize,
            info=info,
            available_formats=available_formats,
            naming_rule=naming_rule,
            custom_template=(
                getattr(self.settings, "video_download_custom_template", DEFAULT_CUSTOM_TEMPLATE)
                or DEFAULT_CUSTOM_TEMPLATE
            ),
            merge_video_audio=bool(getattr(self.settings, "video_download_merge_video_audio", True)),
            download_thumbnail=bool(getattr(self.settings, "video_download_download_thumbnail", False)),
        )
        if selected_audio_track_id:
            self._apply_task_audio_track(task, selected_audio_track_id)
        task.filesize = self._preferred_task_filesize(task)
        return task

    @staticmethod
    def _find_audio_track(info: VideoInfo | None, track_id: str) -> AudioTrackOption | None:
        tracks = info.audio_tracks if info else []
        for track in tracks:
            if track.track_id == track_id:
                return track
        return None

    def _apply_task_audio_track(self, task: DownloadTask, track_id: str) -> None:
        """把任务的全部可选清晰度换成指定音轨；找不到该音轨时回到默认（原声）。"""
        info = task.info
        if info is None:
            return
        track = self._find_audio_track(info, track_id)
        if track is None or track.is_default:
            task.selected_audio_track_id = ""
            formats = list(info.formats)
        else:
            task.selected_audio_track_id = track.track_id
            formats = [apply_audio_track(option, track) for option in info.formats]
        previous_option_id = task.selected_format.option_id if task.selected_format else ""
        task.available_formats = formats
        task.selected_format = self._find_matching_format(formats, previous_option_id) or self._select_default_format(
            formats
        )

    def _duplicate_completed_task_for_format(
        self,
        task: DownloadTask,
        option: FormatOption,
        audio_track_id: str | None = None,
    ) -> DownloadTask | None:
        if task.info is None:
            return None
        duplicated = self._create_download_task(
            task.info,
            selected_option_id=option.option_id,
            selected_audio_track_id=task.selected_audio_track_id if audio_track_id is None else audio_track_id,
        )
        duplicated.source = task.source
        duplicated.title = task.title
        duplicated.settings_confirmed = True
        self._tasks.append(duplicated)
        self._task_index[duplicated.task_id] = duplicated
        self.task_filter.setCurrentIndex(0)
        self._current_task_id = duplicated.task_id
        return duplicated

    def _current_task_row(self) -> int:
        if not self._current_task_id:
            return -1
        for row, task in enumerate(self._tasks):
            if task.task_id == self._current_task_id:
                return row
        return -1

    def _status_dot_icon(self, color: str) -> QIcon:
        pixmap = QPixmap(12, 12)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(1, 1, 10, 10)
        painter.end()
        return QIcon(pixmap)

    def _refresh_task_switcher(self) -> None:
        if not hasattr(self, "task_switch_combo"):
            return
        from krok_helper.theme_workbench import palette

        self._selection_syncing = True
        p = palette()
        signature = tuple(
            (task.task_id, task.title or _t("未命名视频"), DownloadDelegate.status_colors(task.status, p)[0])
            for task in self._tasks
        )
        if signature != self._task_switcher_signature:
            self._task_switcher_signature = signature
            self.task_switch_combo.clear()
            for row, (_, title, color) in enumerate(signature):
                self.task_switch_combo.addItem(self._task_switcher_text(row, title), self._status_dot_icon(color))
        current_row = self._current_task_row()
        if current_row >= 0:
            self.task_switch_combo.setCurrentIndex(current_row)
        self.task_switch_combo.setText(f"{current_row + 1} / {len(self._tasks)}")
        self.task_switch_combo.setToolTip(self._tasks[current_row].title if current_row >= 0 else "")
        self.prev_task_button.setEnabled(current_row > 0)
        self.next_task_button.setEnabled(0 <= current_row < len(self._tasks) - 1)
        self._selection_syncing = False

    def _task_switcher_text(self, row: int, title: str) -> str:
        prefix = f"{row + 1}  ·  "
        elided_title = self.task_switch_combo.fontMetrics().elidedText(
            title,
            Qt.TextElideMode.ElideMiddle,
            TASK_SWITCH_TITLE_PIXELS,
        )
        return f"{prefix}{elided_title}"

    def _move_task_selection(self, delta: int) -> None:
        current_row = self._current_task_row()
        target_row = current_row + delta
        if target_row < 0 or target_row >= len(self._tasks):
            return
        if self.download_table.isRowHidden(target_row):
            self.task_filter.setCurrentIndex(0)
        self.download_table.selectRow(target_row)

    def _handle_task_switch_combo_changed(self, index: int) -> None:
        if self._selection_syncing or index < 0 or index >= len(self._tasks):
            return
        if self.download_table.isRowHidden(index):
            self.task_filter.setCurrentIndex(0)
        self.download_table.selectRow(index)

    def _sync_per_video_controls(self, task: DownloadTask | None) -> None:
        if not hasattr(self, "naming_rule_combo"):
            return
        self._per_video_controls_updating = True
        if task is None:
            self.naming_rule_combo.setCurrentIndex(0)
            self.custom_template_edit.setText(DEFAULT_CUSTOM_TEMPLATE)
            self.per_video_merge_checkbox.setChecked(
                bool(getattr(self.settings, "video_download_merge_video_audio", True))
            )
            self.per_video_thumbnail_checkbox.setChecked(
                bool(getattr(self.settings, "video_download_download_thumbnail", False))
            )
        else:
            self.naming_rule_combo.setCurrentIndex(max(0, self.naming_rule_combo.findData(task.naming_rule)))
            self.custom_template_edit.setText(task.custom_template or DEFAULT_CUSTOM_TEMPLATE)
            self.per_video_merge_checkbox.setChecked(bool(task.merge_video_audio))
            self.per_video_thumbnail_checkbox.setChecked(bool(task.download_thumbnail))
        self._sync_custom_template_visibility()
        self._update_filename_preview()
        self._sync_editable_options(task)
        self._per_video_controls_updating = False

    def _sync_editable_options(self, task: DownloadTask | None) -> None:
        editable = not task or task.status not in (TASK_STATUS_DOWNLOADING, TASK_STATUS_COMPLETED)
        for control in (self.custom_template_edit, self.naming_rule_combo, self.per_video_merge_checkbox,
                        self.per_video_thumbnail_checkbox):
            control.setEnabled(editable)

    def _sync_custom_template_visibility(self) -> None:
        is_custom = self.naming_rule_combo.currentData() == NAMING_RULE_CUSTOM
        self.custom_template_edit.setVisible(is_custom)
        self._layout_timer.start(0)

    def _update_filename_preview(self) -> None:
        task = self._current_task()
        if not task:
            return
        if task.status == TASK_STATUS_COMPLETED and task.local_file:
            self.filename_preview.set_value(task.local_file.name)
            return
        options = DownloadOptions(save_dir="", naming_rule=task.naming_rule, custom_template=task.custom_template,
                                  merge_video_audio=task.merge_video_audio)
        try:
            stem = self._naming_service.output_stem(task, options)
        except VideoDownloadError as exc:
            self.filename_preview.set_value(str(_download_message(exception_message(exc))))
            return
        fmt = task.selected_format
        if fmt and fmt.requires_merge and not task.merge_video_audio:
            text = _t("分轨文件名前缀：{name}", name=stem)
        else:
            ext = "mp4" if fmt and fmt.requires_merge else (fmt.ext if fmt else "")
            text = _t("预计文件名：{name}", name=stem + (f".{ext}" if ext else ""))
        self.filename_preview.set_value(text)


    def _handle_per_video_settings_changed(self, *args) -> None:
        del args
        if self._per_video_controls_updating:
            return
        # 两个勾选框记在设置里：它们本身是逐任务的，但用户的习惯是固定的，
        # 每加一个视频都要重勾一遍很烦。放在取任务之前，是为了没有当前任务时
        # 勾一下也照样记住。
        self._remember_per_video_toggles()
        task = self._current_task()
        if task is None:
            return
        task.naming_rule = self.naming_rule_combo.currentData() or NAMING_RULE_TITLE
        task.custom_template = self.custom_template_edit.text().strip() or DEFAULT_CUSTOM_TEMPLATE
        task.merge_video_audio = self.per_video_merge_checkbox.isChecked()
        task.download_thumbnail = self.per_video_thumbnail_checkbox.isChecked()
        task.settings_confirmed = True
        self._sync_custom_template_visibility()
        self._update_filename_preview()
        self._refresh_task_switcher()

    def _remember_per_video_toggles(self) -> None:
        """把「自动合并音视频」「下载封面」的当前勾选状态存进设置。"""
        merge = self.per_video_merge_checkbox.isChecked()
        thumbnail = self.per_video_thumbnail_checkbox.isChecked()
        if (
            bool(getattr(self.settings, "video_download_merge_video_audio", True)) == merge
            and bool(getattr(self.settings, "video_download_download_thumbnail", False)) == thumbnail
        ):
            return  # 没变就别写盘
        self.settings.video_download_merge_video_audio = merge
        self.settings.video_download_download_thumbnail = thumbnail
        self._persist_settings()

    def _refresh_preview(self) -> None:
        task = self._current_task()
        if task is None or task.info is None:
            self.video_details_stack.setCurrentIndex(0)
            self._layout_timer.start(0)
            self.task_switch_row.hide()
            self.delete_current_task_button.hide()
            self.thumbnail_label.setText(_t("暂无视频信息"))
            self.thumbnail_label.setPixmap(QPixmap())
            for label in self.info_value_labels.values():
                label.setText("-")
            self._format_options = []
            self._refresh_format_table()
            self._sync_per_video_controls(None)
            self._refresh_task_switcher()
            return

        self.video_details_stack.setCurrentIndex(1)
        if getattr(self, "_preview_task_id", None) != task.task_id:
            self.video_details_scroll.verticalScrollBar().setValue(0)
            self._preview_task_id = task.task_id
        self._sync_task_switch_row_visibility()
        info = task.info
        pixmap = QPixmap()
        if info.thumbnail_bytes and pixmap.loadFromData(info.thumbnail_bytes):
            self.thumbnail_label.setPixmap(pixmap)
        else:
            self.thumbnail_label.setText(_t("暂无封面"))

        selected_format = task.selected_format
        resolution = _resolution_label(selected_format.resolution) if selected_format else (f"{info.height}p" if info.height else "-")
        size_text = self._task_filesize_text(task)
        self.info_value_labels["title"].set_value(info.title or "-")
        self.info_value_labels["uploader"].set_value(f"{task.source}  ·  {info.uploader or '-'}")
        self.info_value_labels["duration"].setText(format_duration(info.duration))
        self.info_value_labels["resolution"].setText(resolution)
        self.info_value_labels["filesize"].setText(size_text)

        self._format_options = list(task.available_formats)
        self._refresh_format_table()
        self._sync_per_video_controls(task)
        self._refresh_task_switcher()

    def _refresh_format_table(self) -> None:
        self._format_table_updating = True
        self.format_table.setRowCount(0)
        self.format_combo.clear()
        self.format_combo.setEnabled(False)

        task = self._current_task()
        if task is None or not self._format_options:
            self._set_format_summary(None)
            self.format_hint_label.setText(_t("请先解析视频链接。"))
            self.audio_track_hint.hide()
            self._refresh_audio_track_combo(None)
            self._format_table_updating = False
            return

        self.format_table.setRowCount(len(self._format_options))
        selected_index = 0
        for row, option in enumerate(self._format_options):
            choose_item = QTableWidgetItem(_t("推荐") if option.is_recommended else "")
            choose_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
            )
            is_selected = bool(task.selected_format and task.selected_format.option_id == option.option_id)
            choose_item.setCheckState(Qt.CheckState.Checked if is_selected else Qt.CheckState.Unchecked)
            self.format_table.setItem(row, 0, choose_item)
            self.format_table.setItem(row, 1, QTableWidgetItem(_format_label(option)))
            self.format_table.setItem(row, 2, QTableWidgetItem(_resolution_label(option.resolution)))
            self.format_table.setItem(row, 3, QTableWidgetItem(option.video_codec))
            self.format_table.setItem(row, 4, QTableWidgetItem(option.audio_codec))
            self.format_table.setItem(row, 5, QTableWidgetItem(_file_size(option.filesize, estimated=option.filesize_is_estimate)))
            self.format_combo.addItem(self._format_option_text(option))
            if is_selected:
                selected_index = row

        self.format_combo.setCurrentIndex(selected_index)
        self._format_fit.refresh()
        self.format_combo.setToolTip(self.format_combo.currentText())
        self.format_combo.setEnabled(task.status != TASK_STATUS_DOWNLOADING)
        self._set_format_summary(self._format_options[selected_index])
        hint = (
            _t("下载中，清晰度已锁定。") if task.status == TASK_STATUS_DOWNLOADING else
            _t("{count} 种可选格式", count=len(self._format_options))
        )
        selected = self._format_options[selected_index]
        self.audio_track_hint.setVisible(self._has_audio_track_choice(task) and not selected.requires_merge)
        self.format_hint_label.setText(hint)
        self._refresh_audio_track_combo(task)
        self._format_table_updating = False

    @staticmethod
    def _has_audio_track_choice(task: DownloadTask | None) -> bool:
        return bool(task and task.info and len(task.info.audio_tracks) > 1)

    def _audio_track_text(self, track: AudioTrackOption) -> str:
        name = track.name or track.language or _t("默认音轨")
        if track.language and track.language.casefold() != name.casefold():
            name = f"{name} [{track.language}]"
        if track.is_original:
            return _t("{name}（原声）", name=name)
        if track.is_default:
            return _t("{name}（默认）", name=name)
        return name

    def _refresh_audio_track_combo(self, task: DownloadTask | None) -> None:
        visible = self._has_audio_track_choice(task)
        self.audio_track_label.setVisible(visible)
        self.audio_track_combo.setVisible(visible)
        with QSignalBlocker(self.audio_track_combo):
            self.audio_track_combo.clear()
            if not visible:
                self.audio_track_combo.setEnabled(False)
                return
            selected_index = 0
            for index, track in enumerate(task.info.audio_tracks):
                self.audio_track_combo.addItem(self._audio_track_text(track))
                if track.track_id == task.selected_audio_track_id:
                    selected_index = index
            self.audio_track_combo.setCurrentIndex(selected_index)
        self._audio_fit.refresh()
        explanation = _t("此视频有多条音轨（如多语言配音），选择要下载的一条；默认为原声。")
        self.audio_track_combo.setToolTip(f"{self.audio_track_combo.currentText()}\n{explanation}")
        self.audio_track_combo.setEnabled(
            task.status != TASK_STATUS_DOWNLOADING
            and bool(task.selected_format and task.selected_format.requires_merge)
        )

    def _handle_audio_track_combo_changed(self, index: int) -> None:
        task = self._current_task()
        if task is None or task.info is None or task.status == TASK_STATUS_DOWNLOADING:
            return
        tracks = task.info.audio_tracks
        if index < 0 or index >= len(tracks):
            return
        track = tracks[index]
        current_id = task.selected_audio_track_id or tracks[0].track_id
        if track.track_id == current_id:
            return
        if task.status == TASK_STATUS_COMPLETED:
            if task.selected_format is None:
                return
            duplicated = self._duplicate_completed_task_for_format(task, task.selected_format, track.track_id)
            if duplicated is not None:
                self._set_parse_status("已基于 {title} 新建一个下载任务，可继续选择清晰度后开始下载。", title=task.title)
                self._refresh_preview()
                self._refresh_download_table()
            return
        self._apply_task_audio_track(task, track.track_id)
        task.filesize = self._preferred_task_filesize(task)
        task.settings_confirmed = True
        self._refresh_preview()
        self._refresh_download_table()

    def _handle_format_cell_clicked(self, row: int, column: int) -> None:
        if column != 0 or row < 0 or row >= len(self._format_options):
            return
        self.format_combo.setCurrentIndex(row)

    def _handle_format_item_changed(self, item: QTableWidgetItem) -> None:
        if self._format_table_updating or item.column() != 0 or item.checkState() != Qt.CheckState.Checked:
            return
        self.format_combo.setCurrentIndex(item.row())

    def _handle_format_combo_changed(self, index: int) -> None:
        if self._format_table_updating or index < 0 or index >= len(self._format_options):
            return

        task = self._current_task()
        if task is None or task.status == TASK_STATUS_DOWNLOADING:
            return

        option = self._format_options[index]
        if task.selected_format and task.selected_format.option_id == option.option_id:
            return
        if task.status == TASK_STATUS_COMPLETED:
            duplicated = self._duplicate_completed_task_for_format(task, option)
            if duplicated is not None:
                self._set_parse_status("已基于 {title} 新建一个下载任务，可继续选择清晰度后开始下载。", title=task.title)
                self._refresh_preview()
                self._refresh_download_table()
            return

        self._format_table_updating = True
        for row in range(len(self._format_options)):
            row_item = self.format_table.item(row, 0)
            if row_item is None:
                continue
            row_item.setCheckState(Qt.CheckState.Checked if row == index else Qt.CheckState.Unchecked)
        self._format_table_updating = False

        task.selected_format = option
        task.filesize = self._preferred_task_filesize(task)
        task.settings_confirmed = True
        self._set_format_summary(option)
        self._refresh_preview()
        self._refresh_download_table()

    def _format_option_text(self, option: FormatOption) -> str:
        codecs = " / ".join(part for part in (option.video_codec, option.audio_codec) if part and part != "-")
        resolution = _resolution_label(option.resolution) or _t("未知清晰度")
        if option.is_recommended:
            resolution = _t("{resolution}（推荐）", resolution=resolution)
        parts = [resolution, _format_label(option) or _t("默认格式")]
        if codecs:
            parts.append(codecs)
        size_text = _file_size(option.filesize, estimated=option.filesize_is_estimate)
        if size_text != "-":
            parts.append(size_text)
        text = " | ".join(parts)
        return text

    def _set_format_summary(self, option: FormatOption | None) -> None:
        if option is None:
            for label in self.format_value_labels.values():
                label.setText("-")
            return

        format_text = _format_label(option) or "-"
        if option.is_recommended:
            format_text = _t("推荐 | {format}", format=format_text)
        self.format_value_labels["format"].setText(format_text)
        self.format_value_labels["resolution"].setText(_resolution_label(option.resolution) or "-")
        self.format_value_labels["video_codec"].setText(option.video_codec or "-")
        self.format_value_labels["audio_codec"].setText(option.audio_codec or "-")
        self.format_value_labels["filesize"].setText(_file_size(option.filesize, estimated=option.filesize_is_estimate))

    def _refresh_download_table(self) -> None:
        """Rebuild the whole table: row count, every cell, action widgets and selection.

        Progress ticks must not come through here — they use
        :meth:`_schedule_progress_refresh`, which only rewrites the cells whose
        text actually changed.
        """
        self._progress_refresh_pending = False
        with QSignalBlocker(self.download_table):
            self.download_table.setRowCount(len(self._tasks))
        self.download_hint_label.setText(self._download_list_hint())

        for row in [row for row in self._action_widget_state if row >= len(self._tasks)]:
            self._action_widget_state.pop(row, None)

        for row, task in enumerate(self._tasks):
            self._write_task_row(row, task)
            self.download_table.setRowHeight(row, DOWNLOAD_TABLE_ROW_HEIGHT)

        self._apply_filter()
        self._sync_table_selection()
        self._sync_task_switch_row_visibility()
        self._refresh_download_actions()
        self._refresh_task_switcher()

    def _download_list_hint(self) -> str:
        """Return the task count and a breakdown of terminal task states."""
        total = len(self._tasks)
        if total == 0:
            return _t("暂无下载任务。")

        completed = sum(task.status == TASK_STATUS_COMPLETED for task in self._tasks)
        failed = sum(task.status == TASK_STATUS_FAILED for task in self._tasks)
        cancelled = sum(task.status == TASK_STATUS_CANCELLED for task in self._tasks)
        finished = completed + failed + cancelled
        if completed == total:
            return _t("共 {total} 个任务。全部完成", total=total)

        details = [_t("成功 {count}", count=completed), _t("失败 {count}", count=failed)]
        if cancelled:
            details.append(_t("取消 {count}", count=cancelled))
        return _t("共 {total} 个任务。已结束 {finished}/{total}（{details}）", total=total, finished=finished, details=_t("，").join(details))

    def _write_task_row(self, row: int, task: DownloadTask) -> None:
        resolution = _resolution_label(task.selected_format.resolution) if task.selected_format else "-"
        if task.status == TASK_STATUS_COMPLETED:
            progress_text = "100%"
        elif task.progress_merge_active:
            progress_text = _t("合并中")
        else:
            progress_text = f"{task.progress:.0f}%"
        title_text = task.title or "-"
        progress_tooltip = " / ".join(part for part in (_t(task.progress_phase_name), _t(task.speed_text)) if part)

        center = Qt.AlignmentFlag.AlignCenter
        self._write_task_cell(row, 0, _t(task.status), center, _download_message(task.error_message))
        status = self.download_table.item(row, 0)
        if status.data(Qt.ItemDataRole.UserRole) != task.status:
            status.setData(Qt.ItemDataRole.UserRole, task.status)
        self._write_task_cell(
            row,
            1,
            title_text,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            title_text,
        )
        self._write_task_cell(row, 2, _t(task.source), center)
        self._write_task_cell(row, 3, resolution, center, resolution)
        if task.status in (TASK_STATUS_CANCELLED, TASK_STATUS_FAILED, TASK_STATUS_WAITING):
            progress_text = "—"
        self._write_task_cell(row, 4, progress_text, center, progress_tooltip)
        self._write_task_cell(row, 5, self._task_filesize_text(task), center)
        title = self.download_table.item(row, 1)
        detail = "  ·  ".join(part for part in (
            _t(task.source), resolution, task.selected_format.ext.upper() if task.selected_format else "",
            self._task_filesize_text(task),
        ) if part and part != "-")
        if task.status == TASK_STATUS_FAILED and task.error_message:
            detail = str(_download_message(task.error_message)).replace("\n", " ")
        progress = self.download_table.item(row, 4)
        active = task.status == TASK_STATUS_DOWNLOADING
        for item, role, value in (
            (title, DownloadDelegate.detail_role, detail),
            (progress, DownloadDelegate.detail_role, _t(task.speed_text) if active else ""),
            (progress, DownloadDelegate.progress_role, task.progress if active else None),
        ):
            if item.data(role) != value:
                item.setData(role, value)
        self._sync_task_action_widget(row, task)

    def _write_task_cell(
        self,
        row: int,
        column: int,
        text: str,
        alignment: Qt.AlignmentFlag,
        tooltip: str = "",
    ) -> None:
        """Update a cell in place, so unchanged cells never trigger a repaint."""
        item = self.download_table.item(row, column)
        if item is None:
            item = QTableWidgetItem()
            item.setTextAlignment(int(alignment))
            self.download_table.setItem(row, column, item)
        if item.text() != text:
            item.setText(text)
        if item.toolTip() != tooltip:
            item.setToolTip(tooltip)

    def _sync_task_action_widget(self, row: int, task: DownloadTask) -> None:
        """Rebuild the 操作 cell only when the buttons it needs actually change.

        Recreating it on every progress tick made the 取消 button blink, because
        ``setCellWidget`` destroys the old widget and the replacement is only
        shown and laid out on the next event-loop pass.
        """
        signature = (task.task_id, task.status)
        cached = self._action_widget_state.get(row)
        if cached == signature and self.download_table.cellWidget(row, DOWNLOAD_TABLE_ACTION_COLUMN) is not None:
            return
        previous = self.download_table.cellWidget(row, DOWNLOAD_TABLE_ACTION_COLUMN)
        if previous is not None:
            previous.hide()
        self._action_widget_state[row] = signature
        self.download_table.setCellWidget(
            row,
            DOWNLOAD_TABLE_ACTION_COLUMN,
            self._build_task_action_button(task),
        )

    def _sync_table_selection(self) -> None:
        if not self._current_task_id:
            return
        row = next(
            (index for index, task in enumerate(self._tasks) if task.task_id == self._current_task_id),
            -1,
        )
        if row < 0:
            return
        if {index.row() for index in self.download_table.selectedIndexes()} == {row}:
            return
        self._selection_syncing = True
        self.download_table.selectRow(row)
        self._selection_syncing = False

    def _schedule_progress_refresh(self) -> None:
        """Coalesce yt-dlp progress ticks into at most one repaint per interval."""
        if not ui_active(self):
            self._progress_refresh_pending = True
            return
        if self._progress_refresh_timer.isActive():
            self._progress_refresh_pending = True
            return
        self._repaint_task_progress()
        self._progress_refresh_timer.start()

    def _flush_progress_refresh(self) -> None:
        if not self._progress_refresh_pending:
            return
        if not ui_active(self):
            return  # 保持 pending，等恢复可见；不再自续期定时器
        self._progress_refresh_pending = False
        self._repaint_task_progress()
        self._progress_refresh_timer.start()

    def _flush_hidden_progress_refresh(self) -> None:
        """恢复可见时补一次隐藏期间攒下的表格刷新。"""
        if ui_active(self) and self._progress_refresh_pending:
            self._progress_refresh_pending = False
            self._repaint_task_progress()

    def _repaint_task_progress(self) -> None:
        if self.download_table.rowCount() != len(self._tasks):
            self._refresh_download_table()
            return
        for row, task in enumerate(self._tasks):
            self._write_task_row(row, task)

    def _change_filter(self) -> None:
        self._apply_filter()
        current = self._current_task_row()
        if current >= 0 and self.download_table.isRowHidden(current):
            for row in range(self.download_table.rowCount()):
                if not self.download_table.isRowHidden(row):
                    self.download_table.selectRow(row)
                    break

    def _apply_filter(self) -> None:
        status = self.task_filter.currentData()
        visible = 0
        with QSignalBlocker(self.download_table):
            for row, task in enumerate(self._tasks):
                hidden = self.task_filter.currentIndex() > 0 and status != task.status
                self.download_table.setRowHidden(row, hidden)
                visible += int(not hidden)
        self.empty_queue.setText(_t("没有符合筛选条件的任务" if self._tasks else "解析后，视频会添加到这里"))
        self.empty_queue.setVisible(not visible)

    def _show_download_menu(self) -> None:
        menu = RoundMenu(parent=self)
        current = self._current_task()
        if current and any(t is not current and t.status == TASK_STATUS_WAITING for t in self._tasks):
            menu.addAction(Action(FIF.COPY, _t("应用到待下载任务"), triggered=self._apply_options_to_waiting))
        if any(t.status == TASK_STATUS_COMPLETED for t in self._tasks):
            menu.addAction(Action(FIF.DELETE, _t("清空已完成"), triggered=self._clear_completed))
        if any(t.status == TASK_STATUS_WAITING for t in self._tasks) and not self._running_workers:
            menu.addAction(Action(FIF.CANCEL, _t("全部取消"), triggered=self._cancel_all_downloads))
        menu.addAction(Action(FIF.DELETE, _t("清空列表"), triggered=self._clear_task_list))
        menu.exec(self.more_button.mapToGlobal(self.more_button.rect().bottomLeft()))
        menu.closedSignal.connect(menu.deleteLater)

    def _apply_options_to_waiting(self) -> None:
        current = self._current_task()
        if not current:
            return
        count = 0
        for task in self._tasks:
            if task is current or task.status != TASK_STATUS_WAITING:
                continue
            task.naming_rule = current.naming_rule
            task.custom_template = current.custom_template
            task.merge_video_audio = current.merge_video_audio
            task.download_thumbnail = current.download_thumbnail
            task.settings_confirmed = True
            count += 1
        self._set_parse_status("已将命名、合并和封面选项应用到其他 {count} 个待下载任务。", count=count)

    def _clear_completed(self) -> None:
        self._tasks = [task for task in self._tasks if task.status != TASK_STATUS_COMPLETED]
        self._task_index = {task.task_id: task for task in self._tasks}
        if self._current_task_id not in self._task_index:
            self._current_task_id = self._tasks[0].task_id if self._tasks else ""
        self._refresh_preview()
        self._refresh_download_table()

    def _refresh_download_actions(self) -> None:
        has_tasks = bool(self._tasks)
        counts = Counter(task.status for task in self._tasks)
        with QSignalBlocker(self.task_filter):
            if not has_tasks:
                self.task_filter.setCurrentIndex(0)
            for i, status in enumerate(TASK_FILTERS):
                count = len(self._tasks) if i == 0 else counts[status]
                self.task_filter.setItemText(i, f"{_t(status)}  ({count})")
        self.task_filter.setEnabled(has_tasks)
        self.more_button.setEnabled(has_tasks)
        self.open_folder_button.setEnabled(bool(self._effective_save_dir()))
        waiting = counts[TASK_STATUS_WAITING]
        failed = counts[TASK_STATUS_FAILED]
        cancelled = counts[TASK_STATUS_CANCELLED]
        active = counts[TASK_STATUS_DOWNLOADING] > 0
        if waiting:
            text = _t("开始下载 ({count})", count=waiting)
        elif failed:
            text = _t("重试失败任务 ({count})", count=failed)
        else:
            text = _t("重新下载 ({count})", count=cancelled) if cancelled else _t("全部开始")
        self.start_all_button.setText(text)
        expanded = "download" not in self._collapsed_panels
        self.cancel_all_button.setVisible(expanded and active)
        self.start_all_button.setEnabled(not self._running_workers and bool(waiting or failed or cancelled))
        self.start_all_button.setVisible(expanded and not active and bool(waiting or failed or cancelled))
        self.download_hint_label.setToolTip(self.download_hint_label.text())
        task = self._current_task()
        self._sync_editable_options(task)
        should_enable = bool(task and task.status != TASK_STATUS_DOWNLOADING and self._format_options)
        if self.format_combo.isEnabled() != should_enable:
            self._refresh_format_table()

    def _build_task_action_button(self, task: DownloadTask) -> QWidget:
        container = QWidget()
        container.setStyleSheet("background: transparent; border: 0;")
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(6)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        button = PushButton(_t("取消" if task.status in (TASK_STATUS_WAITING, TASK_STATUS_DOWNLOADING) else "重试"))
        button.setProperty("compact", True)
        button.setFixedSize(82, 30)
        if task.status == TASK_STATUS_COMPLETED:
            button.setText(_t("打开"))
            button.clicked.connect(lambda: self._open_task_file(task.task_id))
        elif task.status in (TASK_STATUS_WAITING, TASK_STATUS_DOWNLOADING):
            button.clicked.connect(lambda: self._cancel_task(task.task_id))
        else:
            button.clicked.connect(lambda: self._retry_task(task.task_id))
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)

        delete_button = _create_delete_button("从列表删除此视频")
        delete_button.clicked.connect(lambda: self._delete_task(task.task_id))
        layout.addWidget(delete_button, 0, Qt.AlignmentFlag.AlignCenter)
        return container

    def _reset_task_progress_tracking(self, task: DownloadTask) -> None:
        task.progress = 0.0
        task.speed_text = ""
        task.downloaded_bytes = 0
        task.filesize = self._preferred_task_filesize(task)
        requires_merge = bool(task.selected_format and task.selected_format.requires_merge)
        # 不勾选「自动合并音视频」时分轨下载：两个下载阶段，但没有合并阶段。
        merge_expected = requires_merge and bool(task.merge_video_audio)
        download_phase_count = 2 if requires_merge else 1
        task.progress_total_phases = download_phase_count + (1 if merge_expected else 0)
        task.progress_phase_index = 0
        task.progress_phase_bytes = 0
        task.progress_phase_name = "正在下载视频…" if requires_merge else ""
        task.progress_phase_source_name = ""
        task.progress_phase_totals = [0] * download_phase_count
        task.progress_phase_downloaded = [0] * download_phase_count
        task.progress_merge_active = False
        task.speed_samples.clear()

    def _update_task_download_phase(self, task: DownloadTask, payload: dict) -> None:
        self._ensure_progress_phase_storage(task)
        status = str(payload.get("status") or "")
        if status == "merging":
            self._enter_merge_phase(task)
            return

        filename = str(payload.get("filename") or "")
        downloaded_bytes = int(payload.get("downloaded_bytes") or 0)
        total_bytes = int(payload.get("total_bytes") or payload.get("total_bytes_estimate") or 0)
        fragment_index = int(payload.get("fragment_index") or 0)
        fragment_count = int(payload.get("fragment_count") or 0)
        download_phase_count = len(task.progress_phase_downloaded)
        phase_index = min(task.progress_phase_index, download_phase_count - 1)

        if self._should_advance_download_phase(task, filename, downloaded_bytes):
            self._lock_current_download_phase(task)
            task.progress_phase_index = min(task.progress_phase_index + 1, download_phase_count - 1)
            task.progress_phase_bytes = 0
            task.progress_phase_source_name = filename
            self._set_download_phase_label(task)
            phase_index = task.progress_phase_index
        elif filename and not task.progress_phase_source_name:
            task.progress_phase_source_name = filename

        if total_bytes > 0:
            task.progress_phase_totals[phase_index] = max(task.progress_phase_totals[phase_index], total_bytes)
        elif fragment_count > 0:
            task.progress_phase_totals[phase_index] = max(task.progress_phase_totals[phase_index], fragment_count)

        if downloaded_bytes > 0:
            task.progress_phase_downloaded[phase_index] = max(
                task.progress_phase_downloaded[phase_index],
                downloaded_bytes,
            )
        elif fragment_count > 0 and fragment_index > 0:
            task.progress_phase_downloaded[phase_index] = max(
                task.progress_phase_downloaded[phase_index],
                fragment_index,
            )

        if status == "finished":
            self._lock_current_download_phase(task)

        task.progress_phase_bytes = task.progress_phase_downloaded[phase_index]

    def _ensure_progress_phase_storage(self, task: DownloadTask) -> None:
        requires_merge = task.progress_total_phases > 1
        expected_download_phases = 2 if requires_merge else 1
        if len(task.progress_phase_totals) != expected_download_phases:
            task.progress_phase_totals = [0] * expected_download_phases
        if len(task.progress_phase_downloaded) != expected_download_phases:
            task.progress_phase_downloaded = [0] * expected_download_phases

    def _should_advance_download_phase(self, task: DownloadTask, filename: str, downloaded_bytes: int) -> bool:
        download_phase_count = len(task.progress_phase_downloaded)
        if task.progress_phase_index >= download_phase_count - 1:
            return False
        if filename and task.progress_phase_source_name and filename != task.progress_phase_source_name:
            return True

        previous_downloaded = task.progress_phase_downloaded[task.progress_phase_index]
        previous_total = task.progress_phase_totals[task.progress_phase_index]
        if previous_downloaded <= 0 or downloaded_bytes <= 0:
            return False
        if downloaded_bytes >= max(1, int(previous_downloaded * 0.25)):
            return False
        if previous_total > 0:
            return previous_downloaded >= int(previous_total * 0.8)
        return previous_downloaded > 10 * 1024 * 1024

    def _lock_current_download_phase(self, task: DownloadTask) -> None:
        if not task.progress_phase_downloaded:
            return
        phase_index = min(task.progress_phase_index, len(task.progress_phase_downloaded) - 1)
        phase_total = max(task.progress_phase_totals[phase_index], task.progress_phase_downloaded[phase_index])
        task.progress_phase_totals[phase_index] = phase_total
        task.progress_phase_downloaded[phase_index] = phase_total

    def _set_download_phase_label(self, task: DownloadTask) -> None:
        if task.progress_total_phases <= 1:
            task.progress_phase_name = ""
        elif task.progress_phase_index == 0:
            task.progress_phase_name = "正在下载视频…"
        else:
            task.progress_phase_name = "正在下载音频…"

    def _enter_merge_phase(self, task: DownloadTask) -> None:
        for index in range(len(task.progress_phase_downloaded)):
            phase_total = max(task.progress_phase_totals[index], task.progress_phase_downloaded[index])
            task.progress_phase_totals[index] = phase_total
            task.progress_phase_downloaded[index] = phase_total
        task.progress_merge_active = True
        task.progress_phase_index = max(0, task.progress_total_phases - 1)
        task.progress_phase_bytes = 0
        task.progress_phase_name = "正在合并…"

    def _compose_task_progress(self, task: DownloadTask) -> float:
        self._ensure_progress_phase_storage(task)
        download_total = self._estimated_download_total(task)
        if download_total <= 0:
            return max(0.0, min(99.0, task.progress))
        merge_weight = self._merge_progress_weight(task, download_total)
        cumulative_downloaded = self._cumulative_downloaded_bytes(task)
        if task.progress_merge_active:
            cumulative_downloaded = download_total
        overall_progress = cumulative_downloaded * 100 / (download_total + merge_weight)
        return max(0.0, min(99.0, overall_progress))

    def _estimated_download_total(self, task: DownloadTask) -> int:
        totals = task.progress_phase_totals
        downloaded = task.progress_phase_downloaded
        known_total = sum(total for total in totals if total > 0)
        unknown_indexes = [index for index, total in enumerate(totals) if total <= 0]
        if not unknown_indexes:
            return known_total

        selected_total = task.filesize or (task.selected_format.filesize if task.selected_format else 0) or 0
        remaining_from_selected = max(0, selected_total - known_total)
        if remaining_from_selected > 0:
            return known_total + remaining_from_selected

        first_basis = totals[0] if totals and totals[0] > 0 else (downloaded[0] if downloaded else 0)
        future_estimate = max(1, int(first_basis * 0.3)) if first_basis > 0 else 0
        return known_total + future_estimate * len(unknown_indexes)

    def _merge_progress_weight(self, task: DownloadTask, download_total: int) -> int:
        if task.progress_total_phases <= len(task.progress_phase_totals):
            return 0
        return max(1, int(download_total * 0.05))

    def _cumulative_downloaded_bytes(self, task: DownloadTask) -> int:
        if not task.progress_phase_downloaded:
            return task.downloaded_bytes
        current_index = min(task.progress_phase_index, len(task.progress_phase_downloaded) - 1)
        completed = sum(task.progress_phase_totals[:current_index])
        return completed + task.progress_phase_downloaded[current_index]

    def _update_task_speed_text(self, task: DownloadTask, payload: dict) -> None:
        if task.progress_merge_active:
            task.speed_text = "正在合并…"
            return
        now = time.monotonic()
        cumulative_bytes = self._cumulative_downloaded_bytes(task)
        reported_speed = payload.get("speed")
        if reported_speed is not None and reported_speed > 0:
            task.speed_text = format_speed(reported_speed)
            task.speed_samples.clear()
            task.speed_samples.append((now, cumulative_bytes))
            return
        task.speed_samples.append((now, cumulative_bytes))
        while len(task.speed_samples) > 2 and now - task.speed_samples[1][0] >= 2:
            task.speed_samples.popleft()
        if len(task.speed_samples) >= 2:
            first_time, first_bytes = task.speed_samples[0]
            elapsed = now - first_time
            if elapsed > 0 and cumulative_bytes >= first_bytes:
                task.speed_text = format_speed((cumulative_bytes - first_bytes) / elapsed)
                return
        task.speed_text = format_speed(payload.get("speed"))

    def _handle_task_selection_changed(self) -> None:
        if self._selection_syncing:
            return
        rows = sorted({index.row() for index in self.download_table.selectedIndexes()})
        if not rows:
            return
        row = rows[0]
        if row >= len(self._tasks):
            return
        self._current_task_id = self._tasks[row].task_id
        self._refresh_preview()

    def _build_download_options(self, task: DownloadTask | None = None) -> DownloadOptions:
        self._persist_settings()
        source = task.source if task is not None else SOURCE_BILIBILI
        cookie_file = self.cookie_manager.get_cookie_path(source) or str(self.cookie_manager.resolved_cookie_path(source))
        naming_rule = (task.naming_rule if task is not None else None) or NAMING_RULE_TITLE
        if naming_rule not in (NAMING_RULE_TITLE, NAMING_RULE_TITLE_UPLOADER, NAMING_RULE_CUSTOM):
            naming_rule = NAMING_RULE_TITLE
        return DownloadOptions(
            save_dir=self._effective_save_dir(),
            naming_rule=naming_rule,
            custom_template=(task.custom_template if task is not None else None) or DEFAULT_CUSTOM_TEMPLATE,
            merge_video_audio=bool(task.merge_video_audio if task is not None else True),
            download_thumbnail=bool(task.download_thumbnail if task is not None else False),
            download_subtitle=False,
            concurrent_count=self._settings_int_value("video_download_concurrent_count", 3),
            timeout=self._settings_int_value("video_download_timeout", DEFAULT_TIMEOUT),
            retry_count=self._settings_int_value("video_download_retry_count", 3),
            cookie_file=cookie_file,
            use_aria2c=bool(getattr(self.settings, "video_download_use_aria2c", True)),
        )

    def _start_all_downloads(self) -> None:
        if not self._tasks:
            self._set_parse_status("请先解析视频链接。")
            return

        if not self._effective_save_dir().strip():
            self._set_parse_status("请先选择保存路径。")
            return

        if self._running_workers:
            return
        if not any(t.status == TASK_STATUS_WAITING for t in self._tasks):
            retry = (TASK_STATUS_FAILED if any(t.status == TASK_STATUS_FAILED for t in self._tasks)
                     else TASK_STATUS_CANCELLED)
            for task in self._tasks:
                if task.status == retry:
                    task.status = TASK_STATUS_WAITING
                    self._reset_task_progress_tracking(task)
                    task.error_message = ""
        self.task_filter.setCurrentIndex(0)

        self._start_pending_downloads()

    def _start_pending_downloads(self) -> None:
        concurrent_count = self._settings_int_value("video_download_concurrent_count", 3)
        while len(self._running_workers) < concurrent_count:
            task = next((item for item in self._tasks if item.status == TASK_STATUS_WAITING), None)
            if task is None:
                break
            if task.selected_format is None and task.available_formats:
                task.selected_format = task.available_formats[0]
            if task.selected_format is None:
                task.status = TASK_STATUS_FAILED
                task.error_message = "没有可用格式，请重新解析。"
                continue

            task.cancel_requested = False
            task.status = TASK_STATUS_DOWNLOADING
            self._reset_task_progress_tracking(task)
            options = self._build_download_options(task)
            worker = DownloadWorker(task, options, self.settings, self)
            worker.progressChanged.connect(self._handle_download_progress)
            worker.taskSucceeded.connect(self._handle_download_success)
            worker.taskFailed.connect(self._handle_download_failed)
            worker.taskCancelled.connect(self._handle_download_cancelled)
            worker.finished.connect(lambda task_id=task.task_id: self._cleanup_worker(task_id))
            self._running_workers[task.task_id] = worker
            worker.start()

        self._refresh_download_table()

    def _handle_download_progress(self, task_id: str, payload: dict) -> None:
        task = self._task_index.get(task_id)
        if task is None:
            return
        if payload.get("status") == "retrying":
            self._reset_task_progress_tracking(task)
            task.speed_text = "正在自动重试并续传…"
            self._schedule_progress_refresh()
            return
        self._update_task_download_phase(task, payload)
        task.downloaded_bytes = self._cumulative_downloaded_bytes(task)
        preferred_filesize = self._preferred_task_filesize(task)
        learned_total = self._estimated_download_total(task)
        if preferred_filesize is None and learned_total > 0:
            task.filesize = learned_total
        task.progress = max(task.progress, self._compose_task_progress(task))
        self._update_task_speed_text(task, payload)
        self._schedule_progress_refresh()

    def _handle_download_success(self, task_id: str) -> None:
        task = self._task_index.get(task_id)
        if task is None:
            return
        task.status = TASK_STATUS_COMPLETED
        task.progress = 100.0
        task.speed_text = ""
        task.speed_samples.clear()
        if task.local_file and task.local_file.exists():
            try:
                task.filesize = task.local_file.stat().st_size
            except OSError:
                task.filesize = self._preferred_task_filesize(task)
        self._set_parse_status("下载完成：{title}", title=task.title)
        if task is self._current_task():
            self._refresh_preview()
        self._refresh_download_table()

    def _handle_download_failed(self, task_id: str, message: str) -> None:
        task = self._task_index.get(task_id)
        if task is None:
            return
        task.status = TASK_STATUS_FAILED
        task.speed_text = ""
        task.speed_samples.clear()
        task.error_message = message
        self._set_parse_status("下载失败：{title}，{message}", title=task.title,
                               message=lambda: _download_message(message))
        self._refresh_download_table()
        from krok_helper.media_tools_ui import offer_media_tools

        offer_media_tools(self, message)

    def _handle_download_cancelled(self, task_id: str) -> None:
        task = self._task_index.get(task_id)
        if task is None:
            return
        task.status = TASK_STATUS_CANCELLED
        task.speed_text = ""
        task.speed_samples.clear()
        task.progress = 0.0
        self._set_parse_status("已取消：{title}", title=task.title)
        self._refresh_download_table()

    def _cleanup_worker(self, task_id: str) -> None:
        worker = self._running_workers.pop(task_id, None)
        if worker is not None:
            worker.deleteLater()
            # Terminal signals run before finished, while the worker still occupies its slot.
            if any(t.status == TASK_STATUS_WAITING for t in self._tasks):
                self._start_pending_downloads()
            else:
                self._refresh_download_actions()

    def _cancel_task(self, task_id: str) -> None:
        task = self._task_index.get(task_id)
        if task is None:
            return
        task.cancel_requested = True
        if task.status in (TASK_STATUS_WAITING, TASK_STATUS_DOWNLOADING):
            task.status = TASK_STATUS_CANCELLED
            task.speed_text = ""
            task.speed_samples.clear()
            self._set_parse_status("已取消：{title}", title=task.title)
            self._refresh_download_table()

    def _delete_current_task(self) -> None:
        task = self._current_task()
        if task is None:
            return
        self._delete_task(task.task_id)

    def _delete_task(self, task_id: str) -> None:
        task = self._task_index.get(task_id)
        if task is None:
            return
        if task.status == TASK_STATUS_DOWNLOADING:
            confirmed = ask_fluent_confirm(
                self,
                _t("该视频正在下载，删除会取消下载并清理临时文件。确定要删除吗？"),
                title=_t("删除下载任务"),
                yes_text=_t("删除"),
            )
            if not confirmed:
                return
            task.cancel_requested = True

        row = next((index for index, item in enumerate(self._tasks) if item.task_id == task_id), -1)
        if row < 0:
            return

        was_current = self._current_task_id == task_id
        self._tasks.pop(row)
        self._task_index.pop(task_id, None)
        if was_current:
            if self._tasks:
                next_row = min(row, len(self._tasks) - 1)
                self._current_task_id = self._tasks[next_row].task_id
            else:
                self._current_task_id = ""
        self._set_parse_status("已从下载列表删除：{title}", title=task.title)
        self._refresh_preview()
        self._refresh_download_table()

    def _retry_task(self, task_id: str) -> None:
        task = self._task_index.get(task_id)
        if task is None or task_id in self._running_workers:
            return
        task.cancel_requested = False
        task.status = TASK_STATUS_WAITING
        self._reset_task_progress_tracking(task)
        task.error_message = ""
        self._start_pending_downloads()

    def _cancel_all_downloads(self) -> None:
        for task in self._tasks:
            task.cancel_requested = True
            if task.status == TASK_STATUS_WAITING:
                task.status = TASK_STATUS_CANCELLED
        self._refresh_download_table()
        self._set_parse_status("已发送取消请求。")

    def _own_save_dir(self) -> str:
        """下载设置里的保存路径（全局设置，不含作品文件夹）。"""
        return getattr(self.settings, "video_download_save_dir", "") or str(Path.home() / "Downloads")

    def _effective_save_dir(self) -> str:
        """实际保存位置：作品文件夹接管时为作品文件夹，否则为下载设置里的保存路径。"""
        path = current_project_folder().output_dir(DOWNLOAD_OUTPUT_KEY, self._own_save_dir())
        return str(path) if path is not None else ""

    def _open_save_folder(self) -> None:
        open_in_explorer(Path(self._effective_save_dir()))

    def _open_task_file(self, task_id: str) -> None:
        task = self._task_index.get(task_id)
        if task is None:
            return
        if task.local_file and task.local_file.exists():
            open_in_explorer(task.local_file.parent)
            return
        self._open_save_folder()

    def _clear_task_list(self) -> None:
        if self._running_workers:
            show_fluent_info(self, _t("当前还有下载任务在进行中，请先取消。"), title=_t("视频下载"))
            return
        self._tasks.clear()
        self._task_index.clear()
        self._current_task_id = ""
        self._refresh_preview()
        self._refresh_download_table()
        self._set_parse_status("已清空下载列表。")

    def reset_workflow_state(self) -> None:
        """Clear this session's input and task list without touching downloads or settings."""
        if self.is_busy():
            raise RuntimeError("video download is busy")
        self.link_input.clear()
        self._clear_task_list()

    def _current_task(self) -> DownloadTask | None:
        return self._task_index.get(self._current_task_id)

    def is_busy(self) -> bool:
        """Return whether user-started work must finish before an app update.

        The Bilibili QR worker is deliberately excluded.  It starts automatically
        when the page is constructed and may poll until the QR code expires, even
        when the user has not started any video-download operation.  Treating it
        as busy therefore blocks a startup update for a long time for logged-out
        users, although exiting the app can safely end that login-only polling.
        """

        workers = [
            self._parse_worker,
            self._cookie_import_worker,
            self._ytdlp_update_worker,
            *self._running_workers.values(),
        ]
        for worker in workers:
            try:
                if worker is not None and worker.isRunning():
                    return True
            except RuntimeError:
                continue
        return False

    def update_blocking_labels(self) -> list[str]:
        """Describe user-started work that blocks handing off to Updater."""

        candidates = (
            (self._parse_worker, "视频下载－视频解析中"),
            (self._cookie_import_worker, "视频下载－Cookie 导入中"),
            (self._ytdlp_update_worker, "视频下载－yt-dlp 更新中"),
        )
        labels: list[str] = []
        for worker, label in candidates:
            try:
                if worker is not None and worker.isRunning():
                    labels.append(_t(label))
            except RuntimeError:
                continue
        try:
            if any(worker.isRunning() for worker in self._running_workers.values()):
                labels.append(_t("视频下载－文件下载中"))
        except RuntimeError:
            pass
        return labels
