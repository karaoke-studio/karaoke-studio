"""Step 7: submit the finished video to Bilibili and manage existing archives."""

from __future__ import annotations

import copy
import logging
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Collection, Protocol, Sequence, runtime_checkable

from PyQt6.QtCore import QDateTime, QObject, QPoint, QSize, QTime, QTimer, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QImage, QTextCursor
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CalendarPicker,
    CaptionLabel,
    ComboBox,
    FlowLayout,
    FluentIcon as FIF,
    IconWidget,
    LineEdit,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    RadioButton,
    RoundMenu,
    StrongBodyLabel,
    SwitchButton,
    TimePicker,
    ToolButton,
    TransparentPushButton,
    TransparentToolButton,
)

from krok_helper.background import BackgroundTask
from krok_helper.localization import bind_text, localized_processing_message, refresh_bound_text, tr
from krok_helper.media_formats import VIDEO_EXTENSIONS
from krok_helper.notifications import play_completion_sound
from krok_helper.project_folder import current_project_folder
from krok_helper.qfluent_compat import (
    apply_qfluent_popup_dwm_patch,
    ask_fluent_confirm,
    show_fluent_error,
    show_fluent_info,
)
from krok_helper.settings import AppSettings, sync_baseline_field, write_app_settings_namespace
from krok_helper.ui_kit import CardWidget, ControlBar, apply_card_shadow
from krok_helper.workspace_switcher import WorkspaceSwitcher
from krok_helper.ui_motion import TaskProgressBar

from .api import (
    ARCHIVE_MANAGER_URL,
    ARCHIVE_STATUS_ALL,
    ARCHIVE_STATUS_IN_REVIEW,
    ARCHIVE_STATUS_PUBLISHED,
    ARCHIVE_STATUS_REJECTED,
    Account,
    CollectionEpisode,
    CreatorApi,
    HumanType,
    MentionUser,
    Partition,
    SeasonSection,
    StaffConfig,
    StaffRule,
    Topic,
)
from .autoscroll import enable_middle_button_scrolling
from .models import (
    COPYRIGHT_ORIGINAL,
    COPYRIGHT_REPRINT,
    DEFAULT_TID,
    TITLE_MAX_LENGTH,
    ArchiveDraft,
    ArchivePage,
    ArchiveSummary,
    ScheduleWindow,
    StaffMember,
    VideoPart,
)
from .pagination import Pagination
from .account import PublishLoginDialog, publish_cookie_manager
from .presets import (
    ACCOUNT_SOURCE_DOWNLOAD,
    ACCOUNT_SOURCE_OWN,
    DescTemplate,
    PublishPreferences,
    PublishTemplatesDialog,
    TitleTemplate,
    render_template,
    today_date_text,
)
from .publish import (
    STAGE_COVER,
    STAGE_SEASON,
    STAGE_SUBMIT,
    PartSource,
    PublishOutcome,
    PublishPlan,
    PublishProgress,
    check_plan,
    run_publish,
)
from .collection_panel import CollectionsPanel
from .upload import UposUploader
from .cover_editor import RATIO_HOME, RATIO_WIDE, CoverEditorDialog, CoverLayout
from .mention_edit import MentionTextEdit
from .archive_picker import (
    PICKER_PAGE_SIZE,
    REUSE_COPYRIGHT,
    REUSE_DESC,
    REUSE_DYNAMIC,
    REUSE_PARTITION,
    REUSE_SETTINGS,
    REUSE_TAGS,
    REUSE_TITLE,
    REUSE_TOPIC,
    ArchivePickerDialog,
    ArchiveReuseDialog,
    ReuseField,
    preview_text,
)
from .staff_picker import StaffPickerDialog, StaffRow
from .topic_picker import TopicPickerDialog
from .session import CreatorSession
from .widgets import (
    COLOR_COVER,
    COLOR_DESC,
    COLOR_INFO,
    COLOR_SETTINGS,
    COLOR_VIDEO,
    ArchiveRow,
    ArchiveSearchBox,
    AutoConfirmTimePicker,
    AvatarLabel,
    CoverView,
    Divider,
    EmptyState,
    OptionRow,
    PartRow,
    StatusFilterBar,
    SuggestedTagButton,
    TagEditor,
    VideoDropZone,
    caption,
    detach_fluent,
    card_header,
    field_label,
    format_size,
    crop_to_aspect,
    format_time,
    image_to_jpeg,
    palette,
    split_tags,
    themed,
    tint,
)

__all__ = ["BilibiliPublishPage", "PublishHost"]

CONTEXT = "Publish"
ARCHIVE_PAGE_SIZE = 20
DESC_MAX_LENGTH = 2000
THUMBNAIL_SUFFIX = "@320w_200h_1c.jpg"
AVATAR_SUFFIX = "@96w_96h_1c.jpg"
STATUS_FILTERS = (
    ("全部", ARCHIVE_STATUS_ALL, "", ""),
    ("已通过", ARCHIVE_STATUS_PUBLISHED, "pubed", "#2e9e5b"),
    ("审核中", ARCHIVE_STATUS_IN_REVIEW, "is_pubing", "#c07f1a"),
    ("未通过", ARCHIVE_STATUS_REJECTED, "not_pubed", "#d64545"),
)
_STATUS_TONES = {
    "info": (FIF.INFO, None),
    "busy": (FIF.SYNC, None),
    "done": (FIF.COMPLETED, "#2e9e5b"),
    "error": (FIF.CLOSE, "#d64545"),
}


def _t(source: str, **values) -> str:
    text = tr(CONTEXT, source)
    return text.format(**values) if values else text


@runtime_checkable
class PublishHost(Protocol):
    """What step 7 needs from the workbench shell."""

    def track_background_task(self, task: BackgroundTask) -> BackgroundTask: ...

    def resolve_ffmpeg_dir(self) -> Path | None: ...

    def bilibili_cookie_manager(self):
        """Step 1's (download) cookies, used when the user picks that account here."""

    def open_bilibili_login(self) -> None:
        """Show step 1, to sign in the account step 7 shares with it."""


class PublishTask(BackgroundTask):
    progress = Signal(object)


class _UploadRelay(QObject):
    """Carries byte counts from upload threads to the GUI thread."""

    progress = Signal(object, int)


@dataclass(eq=False)
class _PartUpload:
    """Background upload of one local 分P, started as soon as the video is added."""

    part: PartSource
    status: str = "queued"  # queued, uploading, done, failed
    sent: int = 0
    error: str = ""
    cancel: threading.Event = field(default_factory=threading.Event)
    clock: tuple[float, int] | None = None
    speed: int = 0


@dataclass
class _Metadata:
    account: Account
    partitions: list[Partition]
    sections: list[SeasonSection]
    schedule: ScheduleWindow | None
    avatar: bytes = b""
    # Non-empty in the new partition mode: one flat list replaces the two-level choice.
    human_types: list[HumanType] = field(default_factory=list)
    staff: StaffConfig | None = None
    # The account's watermark setting, which a new submission starts from.
    watermark: bool = False


def _image_to_jpeg(image: QImage, max_width: int = 1920) -> bytes:
    return image_to_jpeg(image, max_width)


def _split_tags(text: str) -> list[str]:
    return split_tags(text)


def _fetch(session: CreatorSession, url: str) -> bytes:
    try:
        return session.request("GET", url, timeout=20).content
    except Exception:  # noqa: BLE001 - pictures are decoration only
        return b""


def _transparent_scroll(widget: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setStyleSheet("QScrollArea { background: transparent; border: 0; }")
    scroll.viewport().setAutoFillBackground(False)
    widget.setStyleSheet(f"#{widget.objectName()} {{ background: transparent; }}")
    scroll.setWidget(widget)
    return enable_middle_button_scrolling(scroll)


def _card(spacing: int = 12) -> tuple[CardWidget, QVBoxLayout]:
    card = CardWidget(radius=10, padding=(18, 16, 18, 16), spacing=spacing)
    apply_card_shadow(card)
    return card, card.createVBoxLayout()


PROGRESS_INTERVAL = 0.1  # seconds between upload progress repaints


class BilibiliPublishPage(QWidget):
    def __init__(
        self, host: PublishHost, parent: QWidget | None = None, *, defer_layout: bool = False,
    ) -> None:
        super().__init__(parent)
        apply_qfluent_popup_dwm_patch()
        self._host = host
        self._tasks: list[BackgroundTask] = []
        self._publish_task: PublishTask | None = None
        self._cancel = threading.Event()
        self._metadata: _Metadata | None = None
        self._metadata_loading = False
        self._metadata_error = ""
        self._parts: list[PartSource] = []
        self._part_rows: list[PartRow] = []
        self._cover_image = b""
        self._cover_preview_bytes = b""
        self._cover_url = ""
        # The 4:3 home-page cover follows the main cover (centre crop) until one is chosen for it.
        self._cover43_image = b""
        self._cover43_preview_bytes = b""
        self._cover43_url = ""
        self._cover_layout: CoverLayout | None = None
        self._editing: ArchiveDraft | None = None
        self._editing_bvid = ""
        self._edit_request = 0
        self._topic: Topic | None = None
        self._staff: list[StaffMember] = []
        self._staff_faces: dict[int, bytes] = {}
        self._staff_rows: list[StaffRow] = []
        self._pending_tid = 0
        self._pending_human_type = 0
        self._uploads: list[_PartUpload] = []
        self._submit_waiting = False
        self._upload_relay = _UploadRelay(self)
        self._upload_relay.progress.connect(self._on_upload_progress)
        self._pending_section = 0
        self._archive_page = 1
        self._archive_total = 0
        self._archive_counts: dict[str, int] = {}
        self._archive_status = ARCHIVE_STATUS_ALL
        self._archives: list[ArchiveSummary] = []
        self._archive_rows: list[ArchiveRow] = []
        self._spare_archive_rows: list[ArchiveRow] = []
        self._archives_loading = False
        self._archive_error = ""
        # Only cache pages for the current keyword. Switching filters shows them while refreshing.
        self._archive_cache: dict[tuple[str, int], ArchivePage] = {}
        self._archive_request = 0
        self._thumbnails: dict[str, bytes] = {}
        self._suggested_tags: list[str] = []
        self._status_source: tuple[str, dict] = ("", {})
        self._prefs: PublishPreferences = self._load_prefs()
        # Step 7's own sign-in, apart from step 1's (see ``account.py``).
        self._own_cookies = publish_cookie_manager()
        # Step 1 changed account while a submission was running: follow it once that ends.
        self._download_account_pending = False
        self._restoring_partition = False
        self._auto_filled_title: str | None = None
        # The watermark switch follows the account's setting until it is chosen for this submission.
        self._watermark_chosen = False
        self._setting_watermark = False
        self._state_generation = 0
        if not defer_layout:
            for _ in self.prepare_layout():
                pass

    def prepare_layout(self):
        yield from self._build_ui()
        self._apply_persisted_compose_defaults()
        self._refresh_template_buttons()
        self._set_status("")
        self._render_account()

    # -- shell contract ------------------------------------------------------

    def retranslate_ui(self) -> None:
        refresh_bound_text(self)
        self._refresh_title_counter()
        self._refresh_desc_counter()
        self._refresh_template_buttons()
        self._render_account()
        self._render_choices()
        self._render_status_filter()
        self._render_archive_rows()
        self._render_parts()
        self._render_cover()
        self._render_schedule_hint()
        self._render_staff()
        self.tag_editor.retranslate()
        self.drop_zone.refresh_text()
        self.collections_panel.retranslate()
        self._set_status(self._status_source[0], **self._status_source[1])

    def is_busy(self) -> bool:
        """Submitting, or waiting for background uploads to finish before submitting."""

        return self._submit_waiting or (self._publish_task is not None and self._publish_task.isRunning())

    def is_uploading(self) -> bool:
        return any(upload.status == "uploading" for upload in self._uploads)

    def running_tasks(self) -> list[BackgroundTask]:
        return [task for task in self._tasks if task.isRunning()]

    def update_blocking_labels(self) -> list[str]:
        if self.is_busy() or self.is_uploading() or self.collections_panel.is_busy():
            return [_t("B 站投稿－上传中")]
        return []

    def collect_settings(self) -> None:
        settings = getattr(self._host, "settings", None)
        if settings is not None:
            setattr(settings, "bilibili_publish", self._prefs.to_dict())

    def rerender_after_theme_change(self) -> None:
        self._render_cover()
        self._refresh_title_counter()
        self._refresh_desc_counter()
        self._render_account()
        self.tag_editor.restyle()
        self._render_suggested_tags()
        self.drop_zone.refresh_text()
        self._render_upload_states()
        for card in self.collections_panel._cards:
            card._restyle()
        for row in (*self._archive_rows, *self._spare_archive_rows):
            row._restyle()
        self._set_status(self._status_source[0], **self._status_source[1])
        self.update()

    def reset_workflow_state(self) -> None:
        if self.is_busy() or self.is_uploading() or self.collections_panel.is_busy():
            raise RuntimeError("Bilibili upload is busy")
        self._state_generation += 1
        self._metadata = None
        self._metadata_loading = False
        self._metadata_error = ""
        self._archive_status = ARCHIVE_STATUS_ALL
        self._reset_archive_list()
        self.status_filter.setCurrentItem(ARCHIVE_STATUS_ALL)
        self.collections_panel.reset_workflow_state()
        self._clear_form(restore_defaults=True)
        self._show_compose()
        self._render_account()
        self._render_choices()
        self._render_schedule_hint()
        self._render_status_filter()
        self._render_archive_rows()
        self._manage_scroll.verticalScrollBar().setValue(0)

    def add_videos(
        self,
        paths: Sequence[Path],
        *,
        hires: bool = False,
        new_submission: bool | None = None,
    ) -> int:
        """Hand finished videos over from step 6 as 分P of a new submission."""

        if self.is_busy():
            return 0
        valid = [Path(item) for item in paths if Path(item).is_file()]
        if not valid:
            return 0
        start_new = hires if new_submission is None else new_submission
        if start_new:
            if self._editing is not None:
                self._clear_form()  # the edited archive's details are not this submission's
            else:
                self._replace_draft_videos()
        elif self._editing is not None:
            self._leave_edit_mode()
        added = self._append_videos(valid)
        if added and hires:
            self.lossless_switch.setChecked(True)
        if added:
            self._show_compose()
        return added

    def _replace_draft_videos(self) -> None:
        """Drop the draft's 分P but keep what the user already filled in.

        Users often fill in the submission before mixing finishes; the handed-over
        videos replace the old 分P list (and their uploads), not the details.
        """

        old_names = {part.path.stem[:TITLE_MAX_LENGTH] for part in self._parts if part.path is not None}
        if self.title_edit.text() in old_names:
            self.title_edit.clear()  # the title only repeated an old video's file name
        self._parts = []
        self._render_parts()
        self.progress.setValue(0)
        self._set_status("")

    def on_download_account_changed(self) -> None:
        """Step 1 signed in or out: reload when step 7 shares its account."""

        if not self._uses_download_account():
            return
        if self.is_busy() or self.collections_panel.is_busy():
            # The running submission keeps the session it started with.
            self._download_account_pending = True
            return
        self._on_account_changed()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._download_account_pending:
            self.on_download_account_changed()
        if self._metadata is None and not self._metadata_loading:
            self._load_metadata()

    # -- ui ------------------------------------------------------------------

    def _build_ui(self):
        shell = QVBoxLayout(self)
        shell.setContentsMargins(20, 14, 20, 16)
        shell.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(12)
        self.mode_switch = WorkspaceSwitcher(self)
        self.entry_widgets = (self.mode_switch,)
        for key, source, icon in (("compose", "新建投稿", FIF.SEND), ("manage", "稿件管理", FIF.LIBRARY),
                                  ("collections", "合集管理", FIF.ALBUM)):
            button = self.mode_switch.addItem(
                key, _t(source), onClick=lambda _checked=False, k=key: self._switch_mode(k), icon=icon
            )
            bind_text(button.setText, CONTEXT, source)
        self.mode_switch.setCurrentItem("compose")
        top.addWidget(self.mode_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        top.addWidget(self._build_account_chip(), 0, Qt.AlignmentFlag.AlignVCenter)
        shell.addLayout(top)

        self.stack = QStackedWidget(self)
        yield
        self.compose_page = yield from self._build_compose_page()
        self.stack.addWidget(self.compose_page)
        yield
        self.manage_page = self._build_manage_page()
        self.stack.addWidget(self.manage_page)
        yield
        self.collections_panel = CollectionsPanel(self)
        self.collections_panel.collectionsChanged.connect(self._on_collections_changed)
        self.collections_panel.editArchiveRequested.connect(self._edit_archive)
        self.stack.addWidget(self.collections_panel)
        shell.addWidget(self.stack, 1)

    def _build_account_chip(self) -> QWidget:
        chip = QFrame(self)
        chip.setObjectName("PublishAccountChip")
        themed(chip, lambda: (
            f"#PublishAccountChip {{ background: {palette().card_bg}; border: 1px solid {palette().card_border};"
            " border-radius: 21px; }"
        ))
        layout = QHBoxLayout(chip)
        layout.setContentsMargins(5, 4, 8, 4)
        layout.setSpacing(9)
        self.avatar = AvatarLabel(32, chip)
        layout.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignVCenter)
        texts = QVBoxLayout()
        texts.setSpacing(0)
        self.account_name = StrongBodyLabel(chip)
        self.account_status = CaptionLabel(chip)
        texts.addWidget(self.account_name)
        texts.addWidget(self.account_status)
        layout.addLayout(texts)
        self.login_button = PrimaryPushButton(FIF.QRCODE, "", chip)
        self.login_button.clicked.connect(self._on_login_clicked)
        layout.addWidget(self.login_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.account_menu_button = TransparentToolButton(FIF.PEOPLE, chip)
        self.account_menu_button.setFixedSize(30, 30)
        bind_text(self.account_menu_button.setToolTip, CONTEXT, "切换投稿账号")
        self.account_menu_button.clicked.connect(self._show_account_menu)
        layout.addWidget(self.account_menu_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.refresh_account_button = TransparentToolButton(FIF.SYNC, chip)
        self.refresh_account_button.setFixedSize(30, 30)
        bind_text(self.refresh_account_button.setToolTip, CONTEXT, "刷新账号与稿件")
        self.refresh_account_button.clicked.connect(self._refresh_everything)
        layout.addWidget(self.refresh_account_button, 0, Qt.AlignmentFlag.AlignVCenter)
        return chip

    def _build_compose_page(self):
        page = QWidget(self.stack)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)
        outer.addWidget(self._build_edit_banner())

        body = QWidget()
        body.setObjectName("PublishComposeBody")
        columns = QHBoxLayout(body)
        columns.setContentsMargins(0, 0, 8, 4)
        columns.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(14)
        right = QVBoxLayout()
        right.setSpacing(14)
        columns.addLayout(left, 5)
        columns.addLayout(right, 6)

        # Attach the scroll body before populating the cards. Reparenting a
        # complete form would repolish every Fluent input in a single turn.
        self._compose_scroll = _transparent_scroll(body)
        outer.addWidget(self._compose_scroll, 1)
        left.addWidget(self._build_videos_card())
        left.addWidget(self._build_cover_card())
        left.addStretch(1)
        yield
        right.addWidget(self._build_info_card())
        yield
        right.addWidget(self._build_desc_card())
        right.addWidget(self._build_settings_card())
        right.addStretch(1)
        yield
        outer.addWidget(self._build_action_bar())

        detach_fluent(self.title_counter, self.desc_counter, self.account_status)
        self._set_copyright(COPYRIGHT_ORIGINAL)
        self._refresh_title_counter()
        self._refresh_desc_counter()
        self._render_parts()
        self._render_cover()
        self._render_choices()
        self._render_schedule_hint()
        self._apply_edit_mode()
        return page

    def _build_edit_banner(self) -> QWidget:
        self.edit_banner = QFrame()
        self.edit_banner.setObjectName("PublishEditBanner")
        layout = QHBoxLayout(self.edit_banner)
        layout.setContentsMargins(16, 10, 12, 10)
        layout.setSpacing(12)
        icon = IconWidget(FIF.EDIT, self.edit_banner)

        def banner_style() -> str:
            accent = palette().accent_primary
            icon.setIcon(FIF.EDIT.icon(color=QColor(accent)))
            return (
                f"#PublishEditBanner {{ background: {tint(accent, 0.08)};"
                f" border: 1px solid {tint(accent, 0.35)}; border-radius: 10px; }}"
            )

        themed(self.edit_banner, banner_style)
        icon.setFixedSize(20, 20)
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.edit_banner_label = StrongBodyLabel(self.edit_banner)
        texts.addWidget(self.edit_banner_label)
        texts.addWidget(caption("已上传的分P会保留；新加入的视频会作为新分P上传。保存后稿件重新进入审核。", self.edit_banner))
        layout.addLayout(texts, 1)
        self.open_editing_button = TransparentPushButton(FIF.LINK, "", self.edit_banner)
        bind_text(self.open_editing_button.setText, CONTEXT, "在浏览器中打开")
        self.open_editing_button.clicked.connect(self._open_editing_archive)
        layout.addWidget(self.open_editing_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.leave_edit_button = PushButton(FIF.CLOSE, "", self.edit_banner)
        bind_text(self.leave_edit_button.setText, CONTEXT, "退出修改")
        self.leave_edit_button.clicked.connect(self._leave_edit_mode)
        layout.addWidget(self.leave_edit_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.edit_banner.hide()
        return self.edit_banner

    def _build_videos_card(self) -> QWidget:
        card, layout = _card(10)
        header = card_header("视频（分P）", FIF.VIDEO, COLOR_VIDEO, card)
        self.parts_count_label = CaptionLabel(card)
        themed(self.parts_count_label, lambda: f"color: {palette().text_hint}; background: transparent;")
        header.addWidget(self.parts_count_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.add_video_button = ToolButton(FIF.ADD, card)
        bind_text(self.add_video_button.setToolTip, CONTEXT, "添加视频")
        self.add_video_button.clicked.connect(self._choose_videos)
        header.addWidget(self.add_video_button)
        layout.addLayout(header)
        self.parts_host = QWidget(card)
        self.parts_layout = QVBoxLayout(self.parts_host)
        self.parts_layout.setContentsMargins(0, 0, 0, 0)
        self.parts_layout.setSpacing(8)
        layout.addWidget(self.parts_host)
        self.drop_zone = VideoDropZone(VIDEO_EXTENSIONS, card)
        self.drop_zone.clicked.connect(self._choose_videos)
        self.drop_zone.filesDropped.connect(self._append_videos)
        layout.addWidget(self.drop_zone)
        return card

    def _build_cover_card(self) -> QWidget:
        card, layout = _card(10)
        layout.addLayout(card_header("封面", FIF.PHOTO, COLOR_COVER, card))
        row = QHBoxLayout()
        row.setSpacing(14)
        self.cover43_view = CoverView(card, size=QSize(240, 180))
        self.cover_view = CoverView(card, size=QSize(320, 180))
        for view, source in ((self.cover43_view, "首页推荐封面（4:3）"), (self.cover_view, "个人空间封面（16:9）")):
            view.clicked.connect(self._open_cover_editor)
            view.imageDropped.connect(self._load_cover_file)
            column = QVBoxLayout()
            column.setSpacing(6)
            label = CaptionLabel(card)
            bind_text(label.setText, CONTEXT, source)
            themed(label, lambda: f"color: {palette().text_secondary}; background: transparent;")
            column.addWidget(label)
            column.addWidget(view)
            row.addLayout(column)
        row.addStretch(1)
        layout.addLayout(row)
        buttons = QHBoxLayout()
        self.edit_cover_button = PushButton(FIF.EDIT, "", card)
        bind_text(self.edit_cover_button.setText, CONTEXT, "设置封面")
        self.edit_cover_button.clicked.connect(self._open_cover_editor)
        buttons.addWidget(self.edit_cover_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        layout.addWidget(caption(
            "两种比例都会展示给观众。点击封面可以在视频时间轴上选取画面或上传图片，并分别调整两种比例的取景。", card))
        return card

    def _build_info_card(self) -> QWidget:
        card, layout = _card(12)
        header = card_header("基本信息", FIF.DOCUMENT, COLOR_INFO, card)
        self.reuse_archive_button = TransparentPushButton(FIF.HISTORY, "", card)
        bind_text(self.reuse_archive_button.setText, CONTEXT, "复用历史稿件")
        bind_text(self.reuse_archive_button.setToolTip, CONTEXT,
                  "选择以前的稿件，用它的标题、分区、标签、简介和发布设置填写投稿")
        self.reuse_archive_button.clicked.connect(self._pick_archive_template)
        self.reuse_archive_button.setEnabled(False)
        header.addWidget(self.reuse_archive_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.title_template_button = TransparentPushButton(FIF.EDIT, "", card)
        bind_text(self.title_template_button.setText, CONTEXT, "标题模板")
        self.title_template_button.clicked.connect(self._on_title_template_clicked)
        self.title_template_menu_button = TransparentToolButton(FIF.CHEVRON_DOWN_MED, card)
        self.title_template_menu_button.setFixedSize(28, 28)
        self.title_template_menu_button.setIconSize(QSize(11, 11))
        bind_text(self.title_template_menu_button.setToolTip, CONTEXT, "选择或管理标题模板")
        self.title_template_menu_button.clicked.connect(self._show_title_template_menu)
        header.addWidget(self.title_template_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.title_template_menu_button, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(12)
        grid.setColumnStretch(1, 1)
        row = 0

        self.title_edit = LineEdit(card)
        self.title_edit.setMaxLength(TITLE_MAX_LENGTH)
        bind_text(self.title_edit.setPlaceholderText, CONTEXT, "填写稿件标题")
        self.title_edit.textChanged.connect(self._refresh_title_counter)
        self.title_edit.textEdited.connect(self._on_title_manually_edited)
        self.title_counter = CaptionLabel(card)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        title_row.addWidget(self.title_edit, 1, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(self.title_counter, 0, Qt.AlignmentFlag.AlignVCenter)
        self.title_field_label = field_label("标题", card)
        self.title_field_label.setFixedHeight(self.title_edit.height() or 33)
        grid.addWidget(self.title_field_label, row, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        grid.addLayout(title_row, row, 1)
        row += 1

        self.original_radio = RadioButton(card)
        bind_text(self.original_radio.setText, CONTEXT, "自制")
        self.reprint_radio = RadioButton(card)
        bind_text(self.reprint_radio.setText, CONTEXT, "转载")
        self.original_radio.toggled.connect(lambda _checked: self._refresh_copyright_fields())
        self.reprint_radio.toggled.connect(lambda _checked: self._refresh_copyright_fields())
        type_row = QHBoxLayout()
        type_row.setContentsMargins(0, 0, 0, 0)
        type_row.setSpacing(24)
        type_row.addWidget(self.original_radio, 0, Qt.AlignmentFlag.AlignVCenter)
        type_row.addWidget(self.reprint_radio, 0, Qt.AlignmentFlag.AlignVCenter)
        type_row.addStretch(1)
        self.type_field_label = field_label("类型", card)
        self.type_field_label.setFixedHeight(max(24, self.original_radio.sizeHint().height()))
        grid.addWidget(self.type_field_label, row, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        grid.addLayout(type_row, row, 1)
        row += 1
        self.source_edit = LineEdit(card)
        bind_text(self.source_edit.setPlaceholderText, CONTEXT, "转载来源（必填），例如原视频链接")
        grid.addWidget(self.source_edit, row, 1)
        row += 1

        self.partition_parent_combo = ComboBox(card)
        self.partition_parent_combo.setMaxVisibleItems(16)
        self.partition_parent_combo.currentIndexChanged.connect(self._on_partition_parent_changed)
        self.partition_combo = ComboBox(card)
        self.partition_combo.setMaxVisibleItems(16)
        self.partition_combo.currentIndexChanged.connect(self._on_partition_child_changed)
        partition_row = QHBoxLayout()
        partition_row.setContentsMargins(0, 0, 0, 0)
        partition_row.setSpacing(10)
        partition_row.addWidget(self.partition_parent_combo, 1, Qt.AlignmentFlag.AlignVCenter)
        partition_row.addWidget(self.partition_combo, 1, Qt.AlignmentFlag.AlignVCenter)
        self.partition_field_label = field_label("分区", card)
        self.partition_field_label.setFixedHeight(max(32, self.partition_parent_combo.sizeHint().height()))
        grid.addWidget(self.partition_field_label, row, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        grid.addLayout(partition_row, row, 1)
        row += 1

        self.tag_editor = TagEditor(card)
        self.tag_editor.tagsChanged.connect(self._render_suggested_tags)
        self.tag_editor.pinnedTagsChanged.connect(self._on_pinned_tags_changed)
        self.tag_field_label = field_label("标签", card)
        self.tag_field_label.setFixedHeight(33)
        grid.addWidget(self.tag_field_label, row, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        grid.addWidget(self.tag_editor, row, 1)
        row += 1

        suggest = QVBoxLayout()
        suggest.setSpacing(6)
        suggest_header = QHBoxLayout()
        suggest_header.setSpacing(6)
        suggest_header.addWidget(caption("根据标题和分区推荐，点击即可添加。", card), 1)
        self.recommend_button = TransparentPushButton(FIF.TAG, "", card)
        bind_text(self.recommend_button.setText, CONTEXT, "获取推荐标签")
        self.recommend_button.clicked.connect(self._load_recommended_tags)
        suggest_header.addWidget(self.recommend_button)
        suggest.addLayout(suggest_header)
        self.recommend_host = QWidget(card)
        self.recommend_layout = FlowLayout(self.recommend_host, needAni=False)
        self.recommend_layout.setContentsMargins(0, 0, 0, 0)
        self.recommend_layout.setHorizontalSpacing(6)
        self.recommend_layout.setVerticalSpacing(6)
        self.recommend_host.hide()
        suggest.addWidget(self.recommend_host)
        grid.addLayout(suggest, row, 1)
        row += 1

        topic_row = QHBoxLayout()
        topic_row.setContentsMargins(0, 0, 0, 0)
        topic_row.setSpacing(8)
        self.topic_button = PushButton(FIF.FLAG, "", card)
        self.topic_button.clicked.connect(self._choose_topic)
        topic_row.addWidget(self.topic_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.topic_clear_button = TransparentToolButton(FIF.CLOSE, card)
        self.topic_clear_button.setFixedSize(28, 28)
        self.topic_clear_button.setIconSize(QSize(10, 10))
        bind_text(self.topic_clear_button.setToolTip, CONTEXT, "不参与话题")
        self.topic_clear_button.clicked.connect(lambda: self._set_topic(None))
        topic_row.addWidget(self.topic_clear_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.topic_hint = caption("", card)
        topic_row.addWidget(self.topic_hint, 1, Qt.AlignmentFlag.AlignVCenter)
        self.topic_field_label = field_label("话题", card)
        self.topic_field_label.setFixedHeight(33)
        grid.addWidget(self.topic_field_label, row, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        grid.addLayout(topic_row, row, 1)
        layout.addLayout(grid)
        self._render_topic()
        return card

    def _build_desc_card(self) -> QWidget:
        card, layout = _card(10)
        header = card_header("简介与动态", FIF.MESSAGE, COLOR_DESC, card)
        self.desc_template_button = TransparentPushButton(FIF.DOCUMENT, "", card)
        bind_text(self.desc_template_button.setText, CONTEXT, "填入模板")
        self.desc_template_button.clicked.connect(self._on_desc_template_clicked)
        self.desc_template_menu_button = TransparentToolButton(FIF.CHEVRON_DOWN_MED, card)
        self.desc_template_menu_button.setFixedSize(28, 28)
        self.desc_template_menu_button.setIconSize(QSize(11, 11))
        bind_text(self.desc_template_menu_button.setToolTip, CONTEXT, "选择或管理简介与动态模板")
        self.desc_template_menu_button.clicked.connect(self._show_desc_template_menu)
        header.addWidget(self.desc_template_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.desc_template_menu_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.mention_button = TransparentPushButton(FIF.PEOPLE, "", card)
        bind_text(self.mention_button.setText, CONTEXT, "@ 用户")
        bind_text(self.mention_button.setToolTip, CONTEXT, "在简介里 @ 其他 B 站用户：输入 @ 和名字后从列表中选择")
        self.mention_button.clicked.connect(lambda: self.desc_edit.begin_mention())
        header.addWidget(self.mention_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addSpacing(4)
        self.desc_counter = CaptionLabel(card)
        header.addWidget(self.desc_counter, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header)
        self.desc_edit = MentionTextEdit(card)
        self.desc_edit.setMinimumHeight(130)
        bind_text(self.desc_edit.setPlaceholderText, CONTEXT,
                  "介绍一下这个视频，例如原曲、歌词来源和制作说明；输入 @ 可以提及其他用户")
        self.desc_edit.textChanged.connect(self._refresh_desc_counter)
        self.desc_edit.mentionSearch.connect(self._search_mentions)
        self.desc_edit.knownMentionsChanged.connect(self._on_mention_picked)
        self.desc_edit.avatarsNeeded.connect(self._fetch_mention_avatars)
        self.desc_edit.set_known_mentions(self._prefs.known_mentions)
        layout.addWidget(self.desc_edit)
        layout.addWidget(field_label("粉丝动态", card))
        self.dynamic_edit = LineEdit(card)
        bind_text(self.dynamic_edit.setPlaceholderText, CONTEXT, "选填，发布时同步到粉丝动态")
        layout.addWidget(self.dynamic_edit)
        return card

    def _build_settings_card(self) -> QWidget:
        card, layout = _card(0)
        layout.addLayout(card_header("发布设置", FIF.SETTING, COLOR_SETTINGS, card))
        layout.addSpacing(6)

        def switch() -> SwitchButton:
            button = SwitchButton(card)
            button.setOnText("")
            button.setOffText("")
            return button

        self.schedule_switch = switch()
        self.schedule_switch.checkedChanged.connect(self._refresh_schedule_fields)
        self.schedule_row = OptionRow(FIF.DATE_TIME, "定时发布", "登录后显示可选的时间范围", self.schedule_switch, card)
        layout.addWidget(self.schedule_row)
        self.schedule_pickers = QWidget(card)
        pickers = QHBoxLayout(self.schedule_pickers)
        pickers.setContentsMargins(30, 0, 0, 8)
        pickers.setSpacing(8)
        self.schedule_date = CalendarPicker(self.schedule_pickers)
        self.schedule_date.setDateFormat(Qt.DateFormat.ISODate)
        self.schedule_time = AutoConfirmTimePicker(self.schedule_pickers)
        pickers.addWidget(self.schedule_date)
        pickers.addWidget(self.schedule_time)
        pickers.addStretch(1)
        layout.addWidget(self.schedule_pickers)

        self.season_combo = ComboBox(card)
        self.season_combo.setMinimumWidth(220)
        self.season_row = OptionRow(FIF.LIBRARY, "加入合集", "提交后自动把稿件加入所选合集", self.season_combo, card)
        self.no_reprint_switch = switch()
        self.no_reprint_switch.setChecked(True)
        self.no_reprint_row = OptionRow(
            FIF.CERTIFICATE, "未经作者授权禁止转载", "仅自制稿件可以设置", self.no_reprint_switch, card
        )
        self.watermark_switch = switch()
        self.watermark_switch.checkedChanged.connect(self._on_watermark_toggled)
        self.watermark_row = OptionRow(
            FIF.FINGERPRINT, "添加水印", "仅对本次上传的视频生效，位置沿用创作中心的水印设置",
            self.watermark_switch, card,
        )
        self.lossless_switch = switch()
        self.lossless_row = OptionRow(
            FIF.MUSIC, "Hi-Res 无损音质", "成片带无损音轨时开启，例如第 6 步 Hi-Res 混流的输出", self.lossless_switch, card
        )
        self.only_self_switch = switch()
        self.only_self_row = OptionRow(FIF.HIDE, "仅自己可见", "", self.only_self_switch, card)
        self.close_danmu_switch = switch()
        self.close_danmu_row = OptionRow(FIF.CHAT, "关闭弹幕", "", self.close_danmu_switch, card)
        self.close_reply_switch = switch()
        self.close_reply_row = OptionRow(FIF.MESSAGE, "关闭评论", "", self.close_reply_switch, card)
        self.staff_add_button = PushButton(FIF.ADD, "", card)
        bind_text(self.staff_add_button.setText, CONTEXT, "添加合作成员")
        self.staff_add_button.clicked.connect(self._add_staff)
        self.staff_row = OptionRow(FIF.PEOPLE, "联合投稿", "登录后显示联合投稿资格", self.staff_add_button, card)
        self.staff_list = QWidget(card)
        self.staff_list_layout = QVBoxLayout(self.staff_list)
        self.staff_list_layout.setContentsMargins(0, 0, 0, 8)
        self.staff_list_layout.setSpacing(4)
        self.staff_list.hide()
        self._option_dividers: dict[QWidget, Divider] = {}
        for row in (self.season_row, self.no_reprint_row, self.watermark_row, self.lossless_row, self.only_self_row,
                    self.close_danmu_row, self.close_reply_row, self.staff_row):
            divider = Divider(card)
            self._option_dividers[row] = divider
            layout.addWidget(divider)
            layout.addWidget(row)
        layout.addWidget(self.staff_list)
        self._refresh_schedule_fields()
        return card

    def _build_action_bar(self) -> QWidget:
        bar = ControlBar()
        layout = bar.createHBoxLayout()
        layout.setSpacing(12)
        self.status_icon = IconWidget(FIF.INFO, bar)
        self.status_icon.setFixedSize(16, 16)
        layout.addWidget(self.status_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.status_label = BodyLabel(bar)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.status_label, 1)
        self.progress = TaskProgressBar(bar)
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFixedWidth(240)
        self.progress.hide()
        layout.addWidget(self.progress, 0, Qt.AlignmentFlag.AlignVCenter)
        self.cancel_button = PushButton(FIF.CLOSE, "", bar)
        bind_text(self.cancel_button.setText, CONTEXT, "取消投稿")
        self.cancel_button.clicked.connect(self._cancel_publish)
        self.cancel_button.hide()
        layout.addWidget(self.cancel_button)
        self.submit_button = PrimaryPushButton(FIF.SEND, "", bar)
        self.submit_button.setMinimumWidth(150)
        self.submit_button.clicked.connect(self._start_publish)
        layout.addWidget(self.submit_button)
        bar.apply_button_metrics(self.cancel_button, self.submit_button)
        return bar

    def _build_manage_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.status_filter = StatusFilterBar(page)
        for source, status, _count_key, color in STATUS_FILTERS:
            self.status_filter.addItem(status, source, color)
        self.status_filter.setCurrentItem(ARCHIVE_STATUS_ALL)
        self.status_filter.currentChanged.connect(self._select_status)
        toolbar.addWidget(self.status_filter, 0, Qt.AlignmentFlag.AlignVCenter)
        toolbar.addStretch(1)
        self.archive_search = ArchiveSearchBox(page)
        self.archive_search.setFixedWidth(280)
        self.archive_search.keywordChanged.connect(self._search_archives)
        toolbar.addWidget(self.archive_search)
        self.reload_archives_button = ToolButton(FIF.SYNC, page)
        bind_text(self.reload_archives_button.setToolTip, CONTEXT, "刷新")
        self.reload_archives_button.clicked.connect(lambda: self._load_archives(self._archive_page))
        toolbar.addWidget(self.reload_archives_button)
        layout.addLayout(toolbar)

        self.archive_body = QWidget()
        self.archive_body.setObjectName("PublishArchiveBody")
        self.archive_list = QVBoxLayout(self.archive_body)
        self.archive_list.setContentsMargins(0, 0, 8, 4)
        self.archive_list.setSpacing(10)
        self.archive_empty = EmptyState(FIF.LIBRARY, "还没有稿件", "", self.archive_body)
        self.archive_list.addWidget(self.archive_empty)
        self.archive_list.addStretch(1)
        self._manage_scroll = _transparent_scroll(self.archive_body)
        layout.addWidget(self._manage_scroll, 1)
        self.pagination = Pagination(page)
        self.pagination.pageRequested.connect(self._load_archives)
        layout.addWidget(self.pagination, 0, Qt.AlignmentFlag.AlignHCenter)
        self._render_status_filter()
        self._render_archive_rows()
        return page

    # -- background work -----------------------------------------------------

    def _cookie_manager(self):
        if self._prefs.account_source == ACCOUNT_SOURCE_DOWNLOAD:
            return self._host.bilibili_cookie_manager()
        return self._own_cookies

    def _session(self) -> CreatorSession:
        return CreatorSession.from_cookie_manager(self._cookie_manager())

    def _run(self, runner: Callable[..., Any], on_success: Callable[[Any], None],
             on_failure: Callable[[str], None] | None = None, *, task_class=BackgroundTask) -> BackgroundTask:
        task = task_class(runner)
        self._tasks.append(task)
        task.task_succeeded.connect(on_success)
        task.task_failed.connect(on_failure or self._show_error)
        task.finished.connect(lambda task=task: self._tasks.remove(task) if task in self._tasks else None)
        self._host.track_background_task(task)
        task.start()
        return task

    def _show_error(self, message: str) -> None:
        show_fluent_error(self, message)

    # -- account and metadata -------------------------------------------------

    def _refresh_everything(self) -> None:
        self._load_metadata(reload_archives=True)

    def _uses_download_account(self) -> bool:
        return self._prefs.account_source == ACCOUNT_SOURCE_DOWNLOAD

    def _on_login_clicked(self) -> None:
        if self._uses_download_account():
            self._host.open_bilibili_login()
        else:
            self._sign_in_own_account()

    def _account_switch_blocked(self) -> bool:
        if self.is_busy() or self.collections_panel.is_busy():
            show_fluent_info(self, _t("正在投稿或保存合集，完成后再切换账号。"))
            return True
        return False

    def _build_account_menu(self) -> RoundMenu:
        menu = RoundMenu(parent=self)
        for source, label in ((ACCOUNT_SOURCE_OWN, "使用投稿专用账号"),
                              (ACCOUNT_SOURCE_DOWNLOAD, "使用第 1 步下载账号")):
            chosen = self._prefs.account_source == source
            action = Action(FIF.ACCEPT if chosen else FIF.PEOPLE, _t(label), menu)
            action.setCheckable(True)
            action.setChecked(chosen)
            action.triggered.connect(lambda _c=False, s=source: self._choose_account_source(s))
            menu.addAction(action)
        menu.addSeparator()
        sign_in = Action(FIF.QRCODE, _t("扫码登录投稿账号…"), menu)
        sign_in.triggered.connect(lambda _c=False: self._sign_in_own_account())
        menu.addAction(sign_in)
        sign_out = Action(FIF.CLOSE, _t("退出投稿账号"), menu)
        sign_out.setEnabled(self._own_cookies.has_cookie())
        sign_out.triggered.connect(lambda _c=False: self._sign_out_own_account())
        menu.addAction(sign_out)
        return menu

    def _show_account_menu(self) -> None:
        menu = self._build_account_menu()
        anchor = self.account_menu_button
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))

    def _choose_account_source(self, source: str) -> None:
        if source == self._prefs.account_source or self._account_switch_blocked():
            return
        self._prefs.account_source = source
        self._save_prefs()
        self._on_account_changed()

    def _sign_in_own_account(self) -> None:
        if self._account_switch_blocked():
            return
        dialog = PublishLoginDialog(self, self._own_cookies)
        signed_in = bool(dialog.exec())
        dialog.deleteLater()
        if not signed_in or self._account_switch_blocked():
            return
        self._prefs.account_source = ACCOUNT_SOURCE_OWN
        self._save_prefs()
        self._on_account_changed()

    def _sign_out_own_account(self) -> None:
        if self._account_switch_blocked():
            return
        try:
            self._own_cookies.clear_cookie()
        except OSError as exc:
            show_fluent_error(self, str(exc))
            return
        if not self._uses_download_account():
            self._on_account_changed()
        show_fluent_info(self, _t("已退出投稿账号。"))

    def _on_account_changed(self) -> None:
        """Forget everything the previous account loaded, then load the new one."""

        self._download_account_pending = False
        self._state_generation += 1
        self._metadata = None
        self._metadata_loading = False
        self._metadata_error = ""
        self._reset_archive_list()
        self.collections_panel.reset_workflow_state()
        if self._editing is not None:
            # The archive being edited belongs to the previous account.
            self._clear_form()
        self._restart_uploads()
        self._render_account()
        self._render_choices()
        self._render_staff()
        self._render_schedule_hint()
        self._render_status_filter()
        self._render_archive_rows()
        if self.isVisible():  # otherwise showing the page loads it
            self._load_metadata()

    def _load_metadata(self, *, reload_archives: bool = False) -> None:
        if self._metadata_loading:
            return
        manager = self._cookie_manager()
        if manager is not None and not manager.has_cookie():
            # Never signed in (or signed out): say so instead of reporting a failed read.
            self._metadata = None
            self._metadata_error = ""
            self._render_account()
            self._render_archive_rows()
            self.collections_panel.on_account_changed()
            return
        generation = self._state_generation
        self._metadata_loading = True
        self._metadata_error = ""
        self._render_account()

        def runner(_log):
            session = self._session()
            api = CreatorApi(session)
            account = api.account()
            pre = api.archive_pre()
            try:
                sections = api.season_sections()
            except Exception:  # noqa: BLE001 - collections are optional
                sections = []
            avatar = _fetch(session, account.face + AVATAR_SUFFIX) if account.face else b""
            return _Metadata(account, api.partitions(pre), sections, api.schedule_window(pre), avatar,
                             api.human_types(pre), api.staff_config(pre), api.watermark_default(pre))

        def failed(message: str) -> None:
            if generation != self._state_generation:
                return
            self._metadata_loading = False
            self._metadata = None
            self._metadata_error = message
            self._render_account()
            self._render_archive_rows()
            self.collections_panel.on_account_changed()

        def done(metadata: _Metadata) -> None:
            if generation != self._state_generation:
                return
            self._on_metadata_loaded(metadata)
            if reload_archives:
                self._load_archives(self._archive_page)

        self._run(runner, done, failed)

    def _on_metadata_loaded(self, metadata: _Metadata) -> None:
        self._metadata_loading = False
        self._metadata = metadata
        self._render_account()
        self._render_choices()
        self._render_staff()
        self._render_schedule_hint()
        self._refresh_watermark_row()
        self.collections_panel.on_account_changed()
        if not self._archives:
            self._load_archives(1)
        self._pump_uploads()
        self._render_upload_states()

    def _on_collections_changed(self, collections: list) -> None:
        """Keep 「加入合集」 in step with changes made on the 合集管理 tab."""

        if self._metadata is None:
            return
        self._metadata.sections = [
            SeasonSection(collection.id, collection.title, section.id, section.title)
            for collection in collections
            for section in collection.sections
        ]
        self._render_choices()

    def _refresh_reuse_button(self) -> None:
        self.reuse_archive_button.setVisible(self._editing is None)
        self.reuse_archive_button.setEnabled(self._metadata is not None and not self.is_busy())

    def _pick_archive_template(self) -> None:
        """「复用历史稿件」: choose one of your archives and fill the form from it."""

        if self._metadata is None or self.is_busy() or self._editing is not None:
            return

        def fetch_covers(urls: list[str]) -> dict[str, bytes]:
            session = self._session()
            with ThreadPoolExecutor(max_workers=6) as pool:
                return dict(zip(urls, pool.map(lambda url: _fetch(session, url + THUMBNAIL_SUFFIX), urls)))

        dialog = ArchivePickerDialog(
            self,
            load=lambda page, keyword: CreatorApi(self._session()).archives(
                ARCHIVE_STATUS_ALL, page, PICKER_PAGE_SIZE, coop=False, keyword=keyword),
            fetch_covers=fetch_covers, run=self._run, own_mid=self._account_mid(), covers=self._thumbnails,
        )
        chosen = dialog.result_archive if dialog.exec() else None
        dialog.deleteLater()
        if chosen is not None:
            self._use_archive_as_template(chosen)

    def _render_account(self) -> None:
        self._refresh_reuse_button()
        metadata = self._metadata
        download = self._uses_download_account()
        if metadata is not None:
            self.avatar.set_avatar(metadata.account.name, metadata.avatar)
            self.account_name.setText(metadata.account.name)
            self.account_status.setText(_t("已登录 · 与第 1 步共用") if download else _t("已登录 · 投稿专用"))
            color = "#2e9e5b"
        elif self._metadata_loading:
            self.avatar.set_avatar("")
            self.account_name.setText(_t("B 站账号"))
            self.account_status.setText(_t("正在读取 B 站账号…"))
            color = palette().text_hint
        else:
            self.avatar.set_avatar("")
            self.account_name.setText(_t("未登录 B 站"))
            if self._metadata_error:
                self.account_status.setText(_t("读取失败，请刷新或重新登录"))
            elif download:
                self.account_status.setText(_t("第 1 步尚未登录 B 站"))
            else:
                self.account_status.setText(_t("扫码登录后即可投稿"))
            color = "#d64545"
        self.account_status.setStyleSheet(f"color: {color}; background: transparent;")
        self.account_status.setToolTip(self._metadata_error)
        self.login_button.setText(_t("去第 1 步登录") if download else _t("扫码登录"))
        self.login_button.setVisible(metadata is None and not self._metadata_loading)
        logged_in = metadata is not None
        self.submit_button.setEnabled(logged_in and not self.is_busy())
        self.archive_search.setEnabled(logged_in)
        self.reload_archives_button.setEnabled(logged_in and not self._archives_loading)

    def _human_mode(self) -> bool:
        return bool(self._metadata and self._metadata.human_types)

    def _current_tid(self) -> int:
        """The old two-level partition: chosen by the user, or kept/defaulted in the new mode."""

        if self._human_mode():
            return self._editing.tid if self._editing is not None and self._editing.tid else DEFAULT_TID
        return int(self.partition_combo.currentData() or 0)

    def _render_choices(self) -> None:
        metadata = self._metadata
        if self._human_mode():
            self._render_human_types()
        else:
            self._render_two_level_partitions()

        current_section = int(self.season_combo.currentData() or 0) or self._pending_section
        self.season_combo.clear()
        self.season_combo.addItem(_t("不加入合集"), userData=0)
        for section in (metadata.sections if metadata else []):
            label = section.season_title if section.section_title in ("", "正片") else (
                f"{section.season_title} › {section.section_title}")
            self.season_combo.addItem(label, userData=section.section_id)
        self._select_data(self.season_combo, current_section)

        schedule = metadata.schedule if metadata else None
        if schedule is not None and not self.schedule_switch.isChecked():
            self._set_schedule_time(schedule.earliest + 3600)

    def _render_human_types(self) -> None:
        current = self.partition_parent_combo.currentData()
        current = current if isinstance(current, int) and current else self._pending_human_type
        if not current and self._editing is None:
            current = self._prefs.last_human_type
        self._restoring_partition = True
        try:
            self.partition_parent_combo.blockSignals(True)
            self.partition_parent_combo.clear()
            self.partition_parent_combo.addItem(_t("请选择分区"), userData=0)
            for human_type in self._metadata.human_types:
                self.partition_parent_combo.addItem(human_type.name, userData=human_type.id)
            self._select_data(self.partition_parent_combo, current)
            self.partition_parent_combo.blockSignals(False)
            self.partition_combo.hide()
        finally:
            self._restoring_partition = False

    def _render_two_level_partitions(self) -> None:
        metadata = self._metadata
        current_tid = int(self.partition_combo.currentData() or 0) or self._pending_tid
        if not current_tid and self._editing is None:
            current_tid = self._prefs.last_tid
        parents: list[str] = []
        for partition in (metadata.partitions if metadata else []):
            if partition.parent_name not in parents:
                parents.append(partition.parent_name)
        self._restoring_partition = True
        try:
            self.partition_parent_combo.blockSignals(True)
            self.partition_parent_combo.clear()
            self.partition_parent_combo.addItem(_t("选择主分区"), userData="")
            for name in parents:
                self.partition_parent_combo.addItem(name, userData=name)
            self.partition_parent_combo.blockSignals(False)
            self.partition_combo.show()
            self._select_partition(current_tid)
        finally:
            self._restoring_partition = False

    def _on_partition_parent_changed(self, _index: int) -> None:
        self._render_staff()  # roles depend on the partition
        if self._human_mode():
            if self._editing is None and not self._restoring_partition:
                human_type = int(self.partition_parent_combo.currentData() or 0)
                if human_type > 0 and human_type != self._prefs.last_human_type:
                    self._prefs.last_human_type = human_type
                    self._save_prefs()
            return
        self._render_child_partitions()

    def _on_partition_child_changed(self, _index: int) -> None:
        self._render_staff()
        if self._human_mode() or self._editing is not None or self._restoring_partition:
            return
        tid = int(self.partition_combo.currentData() or 0)
        if tid > 0 and tid != self._prefs.last_tid:
            self._prefs.last_tid = tid
            self._save_prefs()

    def _render_child_partitions(self, tid: int = 0) -> None:
        if self._human_mode():
            return
        parent = self.partition_parent_combo.currentData() or ""
        partitions = [p for p in (self._metadata.partitions if self._metadata else []) if p.parent_name == parent]
        self.partition_combo.blockSignals(True)
        self.partition_combo.clear()
        self.partition_combo.addItem(_t("选择子分区") if parent else _t("请先选择主分区"), userData=0)
        for partition in partitions:
            self.partition_combo.addItem(partition.name, userData=partition.tid)
        self.partition_combo.setEnabled(bool(parent))
        self._select_data(self.partition_combo, tid)
        self.partition_combo.blockSignals(False)

    def _select_partition(self, tid: int) -> None:
        if self._human_mode():
            self.partition_parent_combo.blockSignals(True)
            self._select_data(self.partition_parent_combo, self._pending_human_type)
            self.partition_parent_combo.blockSignals(False)
            return
        partitions = self._metadata.partitions if self._metadata else []
        partition = next((p for p in partitions if p.tid == tid), None)
        self.partition_parent_combo.blockSignals(True)
        self._select_data(self.partition_parent_combo, partition.parent_name if partition else "")
        self.partition_parent_combo.blockSignals(False)
        self._render_child_partitions(tid)

    def _restore_remembered_partition(self) -> None:
        self._restoring_partition = True
        try:
            if self._human_mode():
                self.partition_parent_combo.blockSignals(True)
                self._select_data(self.partition_parent_combo, self._prefs.last_human_type)
                self.partition_parent_combo.blockSignals(False)
            else:
                self._select_partition(self._prefs.last_tid)
        finally:
            self._restoring_partition = False

    def _render_schedule_hint(self) -> None:
        schedule = self._metadata.schedule if self._metadata else None
        label = self.schedule_row.hint_label
        if schedule is None:
            bind_text(label.setText, CONTEXT, "登录后显示可选的时间范围")
        else:
            bind_text(label.setText, CONTEXT, "可选 {start} 至 {end} 之间的时间",
                      start=format_time(schedule.earliest), end=format_time(schedule.latest))

    @staticmethod
    def _select_data(combo: ComboBox, value: Any) -> None:
        for index in range(combo.count()):
            if combo.itemData(index) == value:
                combo.setCurrentIndex(index)
                return
        combo.setCurrentIndex(0)

    # -- parts ---------------------------------------------------------------

    def _append_videos(self, paths: Sequence[Path]) -> int:
        if self.is_busy():
            return 0
        known = {part.path for part in self._parts}
        added = 0
        for path in (Path(item) for item in paths):
            if path.is_file() and path not in known:
                self._parts.append(PartSource(title=path.stem[:TITLE_MAX_LENGTH], path=path))
                known.add(path)
                added += 1
        if added:
            if not self._maybe_auto_fill_title():
                first = next((part.path for part in self._parts if part.path is not None), None)
                if not self.title_edit.text().strip() and first is not None:
                    self.title_edit.setText(first.stem[:TITLE_MAX_LENGTH])
            self._render_parts()
            if not self._status_source[0]:
                self._set_status("")
        return added

    def _render_parts(self) -> None:
        self._refresh_watermark_row()  # an edit may set it only while it adds videos
        for row in self._part_rows:
            self.parts_layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._part_rows = []
        busy = self.is_busy()
        for index, part in enumerate(self._parts):
            if part.path is not None:
                try:
                    detail = f"{part.path.name} · {format_size(part.path.stat().st_size)}"
                except OSError:
                    detail = part.path.name
                tooltip = str(part.path)
                if part.replaces is not None:
                    detail = f"{detail} · {_t('将替换原视频')}"
            else:
                detail = _t("已上传，保留原视频")
                tooltip = part.existing.filename if part.existing else ""
            row = PartRow(part.title, detail, tooltip, part.path is None, self.parts_host,
                          replacing=part.replaces is not None, extensions=VIDEO_EXTENSIONS)
            row.set_index(index, len(self._parts))
            row.titleEdited.connect(lambda text, i=index: self._set_part_title(i, text))
            row.replaceRequested.connect(lambda i=index: self._choose_replacement(i))
            row.videoDropped.connect(
                lambda path, i=index: QTimer.singleShot(0, lambda p=path, idx=i: self._replace_part(idx, p))
            )
            row.restoreRequested.connect(lambda i=index: self._restore_part(i))
            row.moveUpRequested.connect(lambda i=index: self._move_part(i, -1))
            row.moveDownRequested.connect(lambda i=index: self._move_part(i, 1))
            row.removeRequested.connect(lambda i=index: self._remove_part(i))
            row.retryRequested.connect(lambda part=part: self._retry_upload(part))
            row.set_editable(not busy)
            self.parts_layout.addWidget(row)
            self._part_rows.append(row)
        self.parts_host.setVisible(bool(self._parts))
        self.drop_zone.set_compact(bool(self._parts))
        self.parts_count_label.setText(_t("{count} 个分P", count=len(self._parts)) if self._parts else "")
        self._sync_uploads()

    def _set_part_title(self, index: int, title: str) -> None:
        if 0 <= index < len(self._parts):
            self._parts[index].title = title[:TITLE_MAX_LENGTH]

    def _choose_videos(self) -> None:
        patterns = " ".join(f"*{ext}" for ext in sorted(VIDEO_EXTENSIONS))
        current = next((part.path for part in reversed(self._parts) if part.path is not None), None)
        start = current_project_folder().dialog_start_dir(current)
        paths, _ = QFileDialog.getOpenFileNames(self, _t("选择视频"), start, f"{_t('视频文件')} ({patterns})")
        if paths:
            self._append_videos([Path(path) for path in paths])

    def _choose_replacement(self, index: int) -> None:
        if not 0 <= index < len(self._parts) or self.is_busy():
            return
        patterns = " ".join(f"*{ext}" for ext in sorted(VIDEO_EXTENSIONS))
        current = self._parts[index].path or next(
            (part.path for part in reversed(self._parts) if part.path is not None), None)
        start = current_project_folder().dialog_start_dir(current)
        path, _ = QFileDialog.getOpenFileName(self, _t("选择用来替换的视频"), start, f"{_t('视频文件')} ({patterns})")
        if path:
            self._replace_part(index, Path(path))

    def _replace_part(self, index: int, path: Path) -> bool:
        """Put ``path`` in place of 分P ``index``, keeping its position and title."""

        if not 0 <= index < len(self._parts) or self.is_busy() or not path.is_file():
            return False
        part = self._parts[index]
        if path == part.path:
            return False
        if any(other.path == path for other in self._parts if other is not part):
            show_fluent_info(self, _t("这个视频已经在分P列表里了。"))
            return False
        if part.existing is not None and not ask_fluent_confirm(
            self,
            _t("替换后，P{number} 会作为新视频上传：原视频的弹幕不会迁移过来，个性化配置需要重新设置，"
               "新视频的稿件趋势分析次日生效。确定替换吗？", number=index + 1),
            yes_text=_t("替换"),
        ):
            return False
        title = part.title
        if part.path is not None and title == part.path.stem[:TITLE_MAX_LENGTH]:
            title = path.stem[:TITLE_MAX_LENGTH]  # the title only repeated the old file's name
        self._parts[index] = PartSource(title=title, path=path, replaces=part.existing or part.replaces)
        self._render_parts()
        return True

    def _restore_part(self, index: int) -> None:
        """Drop the replacement of 分P ``index`` and keep its submitted video."""

        if 0 <= index < len(self._parts) and not self.is_busy():
            part = self._parts[index]
            if part.replaces is not None:
                self._parts[index] = PartSource(title=part.title, existing=part.replaces)
                self._render_parts()

    def _remove_part(self, index: int) -> None:
        if 0 <= index < len(self._parts) and not self.is_busy():
            del self._parts[index]
            self._render_parts()

    def _move_part(self, index: int, offset: int) -> None:
        target = index + offset
        if 0 <= index < len(self._parts) and 0 <= target < len(self._parts) and not self.is_busy():
            self._parts[index], self._parts[target] = self._parts[target], self._parts[index]
            self._render_parts()

    # -- cover ---------------------------------------------------------------

    def _render_cover(self) -> None:
        kept = _t("沿用现有封面")
        self.cover_view.set_image(self._cover_preview_bytes,
                                  kept if (self._cover_url and not self._cover_image) else "")
        self.cover43_view.set_image(self._cover43_preview_bytes,
                                    kept if (self._cover43_url and not self._cover43_image) else "")

    def _open_cover_editor(self) -> None:
        if self.is_busy():
            return
        layout = copy.deepcopy(self._cover_layout)
        if layout is None:
            layout = CoverLayout(source=self._cover_preview_bytes)
        # 「双比例同步改动」 is the user's standing choice, not part of one cover.
        layout.synced = self._prefs.cover_synced
        video = next((part.path for part in self._parts if part.path is not None), None)
        dialog = CoverEditorDialog(
            self, layout=layout, video=video,
            ffmpeg_dir=self._host.resolve_ffmpeg_dir(), run=self._run,
        )
        accepted = dialog.exec()
        synced = dialog.layout_state.synced
        if synced != self._prefs.cover_synced:
            self._prefs.cover_synced = synced
            self._save_prefs()
        if self._cover_layout is not None:
            self._cover_layout.synced = synced
        if accepted and dialog.changed:
            self._apply_cover_layout(dialog.layout_state)
        dialog.deleteLater()

    def _apply_cover_layout(self, layout: CoverLayout) -> None:
        """Crop both ratios from ``layout``; they replace an edited archive's existing covers."""

        crops = layout.crops()
        if not crops[RATIO_WIDE]:
            show_fluent_error(self, _t("无法读取这张图片。"))
            return
        self._cover_layout = layout
        self._cover_image = self._cover_preview_bytes = crops[RATIO_WIDE]
        self._cover43_image = self._cover43_preview_bytes = crops[RATIO_HOME]
        self._cover_url = self._cover43_url = ""
        self._render_cover()

    def _load_cover_file(self, path: Path) -> None:
        image = QImage(str(path))
        if image.isNull():
            show_fluent_error(self, _t("无法读取这张图片。"))
            return
        self._set_cover(_image_to_jpeg(image))

    def _set_cover(self, image: bytes) -> None:
        """Use ``image`` as the cover source with the current framing; b"" clears the cover."""

        if image:
            base = self._cover_layout or CoverLayout(source=b"", synced=self._prefs.cover_synced)
            self._apply_cover_layout(base.with_source(image, None))
            return
        self._cover_layout = None
        self._cover_image = self._cover_preview_bytes = b""
        self._cover_url = ""
        self._cover43_image = self._cover43_preview_bytes = b""
        self._cover43_url = ""
        self._render_cover()

    # -- form ----------------------------------------------------------------

    def _copyright(self) -> int:
        return COPYRIGHT_REPRINT if self.reprint_radio.isChecked() else COPYRIGHT_ORIGINAL

    def _set_copyright(self, value: int) -> None:
        (self.reprint_radio if value == COPYRIGHT_REPRINT else self.original_radio).setChecked(True)
        self._refresh_copyright_fields()

    def _refresh_copyright_fields(self) -> None:
        reprint = self._copyright() == COPYRIGHT_REPRINT
        self.source_edit.setVisible(reprint)
        self.no_reprint_switch.setEnabled(not reprint)
        self._refresh_watermark_row()
        self._render_staff()

    def _on_watermark_toggled(self, _checked: bool) -> None:
        if not self._setting_watermark:
            self._watermark_chosen = True

    def _set_watermark(self, on: bool) -> None:
        self._setting_watermark = True
        try:
            self.watermark_switch.setChecked(bool(on))
        finally:
            self._setting_watermark = False

    def _refresh_watermark_row(self) -> None:
        """As on the upload page: original uploads only, and an edit sets it only for the videos it adds.

        A new submission starts from the account's setting; an edit without new videos
        shows, and sends back, the archive's own state.
        """

        visible = self._copyright() == COPYRIGHT_ORIGINAL
        self.watermark_row.setVisible(visible)
        self._option_dividers[self.watermark_row].setVisible(visible)
        editing = self._editing
        locked = editing is not None and not any(part.path is not None for part in self._parts)
        self.watermark_switch.setEnabled(not locked)
        if locked:
            self._set_watermark(bool(editing.watermark))
            self._watermark_chosen = False
        elif editing is None and not self._watermark_chosen:
            self._set_watermark(self._metadata.watermark if self._metadata is not None else False)

    def _refresh_title_counter(self) -> None:
        self.title_counter.setText(f"{len(self.title_edit.text())}/{TITLE_MAX_LENGTH}")
        self.title_counter.setStyleSheet(f"color: {palette().text_hint}; background: transparent;")

    def _refresh_desc_counter(self) -> None:
        length = len(self.desc_edit.toPlainText())
        self.desc_counter.setText(f"{length}/{DESC_MAX_LENGTH}")
        color = "#d64545" if length > DESC_MAX_LENGTH else palette().text_hint
        self.desc_counter.setStyleSheet(f"color: {color}; background: transparent;")

    def _refresh_schedule_fields(self, *_args) -> None:
        self.schedule_pickers.setVisible(self.schedule_switch.isChecked())

    def _schedule_timestamp(self) -> int | None:
        if not self.schedule_switch.isChecked():
            return None
        date = self.schedule_date.getDate()
        when = self.schedule_time.getTime()
        if not date.isValid():
            return None
        return QDateTime(date, when if when.isValid() else QTime(0, 0)).toSecsSinceEpoch()

    def _set_schedule_time(self, timestamp: int) -> None:
        moment = QDateTime.fromSecsSinceEpoch(int(timestamp))
        self.schedule_date.setDate(moment.date())
        self.schedule_time.setTime(QTime(moment.time().hour(), moment.time().minute()))

    def _load_recommended_tags(self) -> None:
        tid = self._current_tid()
        title = self.title_edit.text().strip()
        if not tid or not title:
            show_fluent_info(self, _t("请先填写标题并选择分区。"))
            return
        desc = self.desc_edit.toPlainText()
        generation = self._state_generation
        self.recommend_button.setEnabled(False)

        def done(tags: list[str]) -> None:
            if generation != self._state_generation:
                return
            self.recommend_button.setEnabled(True)
            self._suggested_tags = list(tags[:20])
            self._render_suggested_tags()

        def failed(message: str) -> None:
            if generation != self._state_generation:
                return
            self.recommend_button.setEnabled(True)
            show_fluent_error(self, message)

        self._run(lambda _log: CreatorApi(self._session()).recommend_tags(tid, title, desc=desc), done, failed)

    def _render_suggested_tags(self) -> None:
        for child in self.recommend_host.findChildren(SuggestedTagButton):
            child.hide()
        self.recommend_layout.takeAllWidgets()
        chosen = set(self.tag_editor.tags())
        for tag in self._suggested_tags:
            button = SuggestedTagButton(tag, selected=tag in chosen, parent=self.recommend_host)
            button.clicked.connect(lambda _checked=False, tag=tag: self.tag_editor.toggle_select(tag))
            self.recommend_layout.addWidget(button)
        self.recommend_host.setVisible(bool(self._suggested_tags))

    # -- topics (话题 / 活动) ----------------------------------------------------

    @staticmethod
    def _topic_of(draft: ArchiveDraft) -> Topic | None:
        if not draft.topic_id:
            return None
        return Topic(draft.topic_id, draft.topic_name or str(draft.topic_id), mission_id=draft.mission_id)

    def _set_topic(self, topic: Topic | None) -> None:
        self._topic = topic
        self._render_topic()
        self._render_staff()  # an activity may open joint submissions for this archive

    def _render_topic(self) -> None:
        topic = self._topic
        if topic is None:
            self.topic_button.setText(_t("选择话题或活动"))
            self.topic_hint.setText(_t("参加 B 站活动需要在这里选择活动话题，只写进标签不算参加。"))
        else:
            self.topic_button.setText(f"#{topic.name}")
            self.topic_hint.setText(
                _t("活动：{detail}", detail=topic.activity_detail or topic.activity or topic.name)
                if topic.is_activity else _t("话题名会作为第一个标签一起提交。"))
        self.topic_clear_button.setVisible(topic is not None)

    def _choose_topic(self) -> None:
        if self.is_busy():
            return
        if self._metadata is None:
            show_fluent_info(self, _t("请先登录 B 站。"))
            return
        tid = self._current_tid()
        title = self.title_edit.text().strip()
        config = self._staff_config()
        dialog = TopicPickerDialog(
            self, current=self._topic,
            recommend=lambda: CreatorApi(self._session()).recommend_topics(tid, title),
            search=lambda keyword: CreatorApi(self._session()).search_topics(keyword),
            run=self._run,
            # Only worth marking when the account needs an activity for joint submissions.
            staff_unlocks=(lambda topic: config.unlocks(tid, topic.mission_id))
            if config is not None and config.may_unlock and self._editing is None else None,
        )
        if dialog.exec():
            self._set_topic(dialog.result_topic)
        dialog.deleteLater()

    # -- joint submission (联合投稿) -------------------------------------------

    def _staff_config(self) -> StaffConfig | None:
        return self._metadata.staff if self._metadata is not None else None

    def _staff_rule(self) -> StaffRule | None:
        """The joint submission the form's partition and activity allow; ``None`` for none."""

        config = self._staff_config()
        if config is None:
            return None
        topic = self._topic
        return config.rule_for(self._current_tid(), topic.mission_id if topic is not None else 0)

    def _staff_titles(self) -> tuple[str, ...]:
        rule = self._staff_rule()
        if rule is not None:
            return rule.titles
        config = self._staff_config()
        return config.titles_for(self._current_tid()) if config is not None else ()

    def _staff_blocker(self) -> str:
        """Why the collaborators added cannot be submitted as they stand; empty when they can."""

        if self._editing is not None or not self._staff:
            return ""
        rule = self._staff_rule()
        if rule is None:
            return _t("所选分区或活动不支持联合投稿，请换成带「可联合投稿」标记的活动，或移除合作成员。")
        if len(self._staff) > rule.max_staff:
            return _t("合作成员不能超过 {limit} 位。", limit=rule.max_staff)
        return ""

    def _render_staff(self) -> None:
        if not hasattr(self, "staff_row"):
            return  # partition and copyright signals fire while the cards are still being built
        config = self._staff_config()
        rule = self._staff_rule()
        reprint = self._copyright() == COPYRIGHT_REPRINT
        if config is None:
            hint = _t("登录后显示联合投稿资格")
        elif reprint:
            hint = _t("联合投稿仅支持自制稿件。")
        elif rule is not None:
            hint = _t("已添加 {count}/{limit} 位，对方在 B 站确认后显示。", count=len(self._staff),
                      limit=rule.max_staff)
            if rule.via_activity:
                hint = f"{hint} {_t('本稿件通过所选活动获得联合投稿资格。')}"
            if config.notice:
                hint = f"{hint} {config.notice}"
        elif self._staff:
            hint = self._staff_blocker()
        elif config.may_unlock:
            hint = _t("在「话题」中选择带「可联合投稿」标记的活动后，可以为本稿件添加合作成员。")
            if config.notice:
                hint = f"{hint} {config.notice}"
        else:
            hint = config.notice or _t("当前账号暂时不能发起联合投稿（需要权益等级 Lv3 或参与指定活动）。")
        if self.staff_row.hint_label is not None:
            self.staff_row.hint_label.setText(hint)
        full = rule is not None and len(self._staff) >= rule.max_staff
        self.staff_add_button.setEnabled(rule is not None and not reprint and not full and not self.is_busy())
        for row in self._staff_rows:
            self.staff_list_layout.removeWidget(row)
            row.deleteLater()
        self._staff_rows = []
        titles = self._staff_titles()
        for member in self._staff:
            row = StaffRow(member, self._staff_faces.get(member.mid, b""), titles, self.staff_list)
            row.titleChanged.connect(lambda title, mid=member.mid: self._set_staff_title(mid, title))
            row.removeRequested.connect(lambda mid=member.mid: self._remove_staff(mid))
            row.setEnabled(not self.is_busy())
            self.staff_list_layout.addWidget(row)
            self._staff_rows.append(row)
        self.staff_list.setVisible(self._editing is None and bool(self._staff))

    def _add_staff(self) -> None:
        rule = self._staff_rule()
        if self.is_busy() or rule is None:
            return
        dialog = StaffPickerDialog(
            self, titles=self._staff_titles(),
            search=lambda keyword: CreatorApi(self._session()).find_staff(keyword),
            fetch_avatars=self._lookup_avatars, run=self._run,
            own_mid=self._account_mid(), taken=[member.mid for member in self._staff],
        )
        if dialog.exec() and dialog.result_member is not None:
            member = dialog.result_member
            if all(existing.mid != member.mid for existing in self._staff) and len(self._staff) < rule.max_staff:
                self._staff.append(member)
                if dialog.result_face:
                    self._staff_faces[member.mid] = dialog.result_face
            self._render_staff()
        dialog.deleteLater()

    def _remove_staff(self, mid: int) -> None:
        self._staff = [member for member in self._staff if member.mid != mid]
        self._render_staff()

    def _set_staff_title(self, mid: int, title: str) -> None:
        self._staff = [StaffMember(member.mid, title, member.name) if member.mid == mid else member
                       for member in self._staff]

    # -- @ mentions ----------------------------------------------------------

    def _search_mentions(self, keyword: str) -> None:
        if self._metadata is None:
            return
        generation = self._state_generation

        def done(users: list[MentionUser]) -> None:
            if generation == self._state_generation:
                self.desc_edit.show_mention_results(keyword, users)

        # A failed lookup only leaves the popup closed; the user can type the name as plain text.
        self._run(lambda _log: self._lookup_mentions(keyword), done, lambda _message: None)

    def _lookup_mentions(self, keyword: str) -> list[MentionUser]:
        """Background work: users matching ``keyword`` for an @."""

        return CreatorApi(self._session()).search_mentions(keyword)

    def _lookup_avatars(self, users: list[MentionUser]) -> dict[str, bytes]:
        """Background work: the faces of ``users`` (uid → image); missing ones stay empty."""

        session = self._session()
        urls = [user.face.replace("http://", "https://", 1) + AVATAR_SUFFIX for user in users]
        with ThreadPoolExecutor(max_workers=6) as pool:
            return dict(zip((user.uid for user in users), pool.map(lambda url: _fetch(session, url), urls)))

    def _fetch_mention_avatars(self, users: list[MentionUser]) -> None:
        generation = self._state_generation

        def done(faces: dict[str, bytes]) -> None:
            if generation == self._state_generation:
                self.desc_edit.set_avatars(faces)

        # Pictures are decoration only.
        self._run(lambda _log: self._lookup_avatars(users), done, lambda _message: None)

    def _on_mention_picked(self) -> None:
        if self._prefs.remember_mentions(self.desc_edit.mentions()):
            self._save_prefs()

    # -- archive as template -------------------------------------------------

    def _use_archive_as_template(self, archive: ArchiveSummary) -> None:
        """Load ``archive`` and let the user tick which of its fields fill a new submission."""

        if self.is_busy() or not archive.editable_by(self._account_mid()):
            return
        bvid = archive.bvid
        generation = self._state_generation
        row = next((r for r in self._archive_rows if r.archive is archive), None)
        if row is not None:
            row.template_button.setEnabled(False)

        def restore() -> None:
            if row is not None and row in self._archive_rows:
                row.template_button.setEnabled(not self.is_busy())

        def done(draft: ArchiveDraft) -> None:
            if generation != self._state_generation:
                return
            restore()
            if self.is_busy():
                return
            self._choose_reuse_fields(draft)

        def failed(message: str) -> None:
            if generation != self._state_generation:
                return
            restore()
            show_fluent_error(self, message)

        self._run(lambda _log: CreatorApi(self._session()).load_draft(bvid=bvid), done, failed)

    def _choose_reuse_fields(self, draft: ArchiveDraft) -> None:
        fields = self._reuse_fields(draft)
        generation = self._state_generation
        dialog = ArchiveReuseDialog(self, title=draft.title, fields=fields,
                                    skipped=set(self._prefs.reuse_skipped_fields))
        chosen = dialog.selected_fields if dialog.exec() else None
        dialog.deleteLater()
        if chosen is None or generation != self._state_generation or self.is_busy():
            return
        # Remember what was left unticked; fields this archive did not offer keep their last choice.
        offered = {field.key for field in fields}
        skipped = [key for key in self._prefs.reuse_skipped_fields if key not in offered]
        skipped += [field.key for field in fields if field.key not in chosen]
        if skipped != self._prefs.reuse_skipped_fields:
            self._prefs.reuse_skipped_fields = skipped
            self._save_prefs()
        self._apply_template(draft, chosen)

    def _reuse_fields(self, draft: ArchiveDraft) -> list[ReuseField]:
        """The fields ``draft`` can fill in, with its values; empty ones are left out, as on the upload page."""

        fields: list[ReuseField] = []

        def add(key: str, label: str, value: str) -> None:
            if value:
                fields.append(ReuseField(key, _t(label), value))

        add(REUSE_TITLE, "标题", draft.title)
        if draft.copyright == COPYRIGHT_REPRINT:
            copyright_text = " · ".join(part for part in (_t("转载"), draft.source) if part)
        else:
            copyright_text = " · ".join([_t("自制")] + ([_t("未经作者授权禁止转载")] if draft.no_reprint else []))
        add(REUSE_COPYRIGHT, "类型", copyright_text)
        add(REUSE_PARTITION, "分区", self._partition_text(draft))
        add(REUSE_TAGS, "标签", " · ".join(draft.tags))
        topic = self._topic_of(draft)
        # An activity may well have ended since; only a plain topic carries over.
        add(REUSE_TOPIC, "话题", f"#{topic.name}" if topic is not None and not topic.is_activity else "")
        add(REUSE_DESC, "简介", preview_text(draft.desc))
        add(REUSE_DYNAMIC, "粉丝动态", preview_text(draft.dynamic))
        enabled = [name for name, on in (
            ("添加水印", draft.watermark and draft.copyright == COPYRIGHT_ORIGINAL),
            ("Hi-Res 无损音质", draft.lossless_music), ("仅自己可见", draft.is_only_self),
            ("关闭弹幕", draft.up_close_danmu), ("关闭评论", draft.up_close_reply),
        ) if on]
        add(REUSE_SETTINGS, "发布设置", " · ".join(_t(name) for name in enabled) or _t("均未开启"))
        return fields

    def _partition_text(self, draft: ArchiveDraft) -> str:
        """The archive's partition as the form names it; empty when the form cannot select it."""

        metadata = self._metadata
        if metadata is None:
            return ""
        if self._human_mode():
            human_type = int(draft.extra.get("human_type2") or 0)
            return next((item.name for item in metadata.human_types if item.id == human_type), "")
        partition = next((p for p in metadata.partitions if p.tid == draft.tid), None)
        return f"{partition.parent_name} · {partition.name}" if partition is not None else ""

    def _apply_template(self, draft: ArchiveDraft, fields: Collection[str]) -> None:
        """Fill the form's ``fields`` from ``draft``; the rest of the form stays as it is."""

        fields = set(fields)
        if self._editing is not None:
            self._clear_form()  # the edited archive's own videos are not this submission's
        if REUSE_TITLE in fields:
            self._auto_filled_title = None
            self.title_edit.setText(draft.title)
        if REUSE_COPYRIGHT in fields:
            self._set_copyright(draft.copyright)
            self.source_edit.setText(draft.source)
            self.no_reprint_switch.setChecked(bool(draft.no_reprint))
        if REUSE_PARTITION in fields:
            self._pending_tid = draft.tid
            self._pending_human_type = int(draft.extra.get("human_type2") or 0)
            self._restoring_partition = True
            try:
                self._select_partition(draft.tid)
            finally:
                self._restoring_partition = False
        if REUSE_TAGS in fields:
            self.tag_editor.set_tags(draft.tags)
            self._suggested_tags = []
            self._render_suggested_tags()
        if REUSE_TOPIC in fields:
            topic = self._topic_of(draft)
            self._set_topic(topic if topic is not None and not topic.is_activity else None)
        if REUSE_DESC in fields:
            self.desc_edit.remember_mentions(draft.mentions)
            self.desc_edit.setPlainText(draft.desc)
            if self._prefs.remember_mentions(draft.mentions):
                self._save_prefs()
        if REUSE_DYNAMIC in fields:
            self.dynamic_edit.setText(draft.dynamic)
        if REUSE_SETTINGS in fields:
            if draft.watermark is not None:
                self._set_watermark(bool(draft.watermark))
                self._watermark_chosen = True
            self.lossless_switch.setChecked(bool(draft.lossless_music))
            self.only_self_switch.setChecked(bool(draft.is_only_self))
            for switch, value in ((self.close_reply_switch, draft.up_close_reply),
                                  (self.close_danmu_switch, draft.up_close_danmu)):
                if value is not None:
                    switch.setChecked(bool(value))
        self._set_status("已填入稿件「{title}」的设置，添加视频后即可投稿。", tone="info", title=draft.title)
        self._show_compose()
        self._compose_scroll.verticalScrollBar().setValue(0)

    def _build_plan(self) -> PublishPlan:
        draft = copy.deepcopy(self._editing) if self._editing is not None else ArchiveDraft(title="", tid=0)
        draft.title = self.title_edit.text().strip()
        draft.tid = self._current_tid()
        if self._human_mode():
            draft.extra["human_type2"] = int(self.partition_parent_combo.currentData() or 0)
        draft.tags = self.tag_editor.tags()
        draft.desc = self.desc_edit.toPlainText()
        draft.mentions = self.desc_edit.mentions()
        topic = self._topic
        draft.topic_id = topic.id if topic is not None else 0
        draft.topic_name = topic.name if topic is not None else ""
        draft.mission_id = topic.mission_id if topic is not None else 0
        if self._editing is None:
            draft.staff_members = list(self._staff)
        draft.dynamic = self.dynamic_edit.text().strip()
        draft.copyright = self._copyright()
        draft.source = self.source_edit.text().strip() if draft.copyright == COPYRIGHT_REPRINT else ""
        draft.no_reprint = int(self.no_reprint_switch.isChecked() and draft.copyright == COPYRIGHT_ORIGINAL)
        draft.lossless_music = int(self.lossless_switch.isChecked())
        if self._editing is None or any(part.path is not None for part in self._parts):
            # Reposts send 0 (see ``ArchiveDraft.to_payload``); an edit without new videos sends the archive's own.
            draft.watermark = int(self.watermark_switch.isChecked())
        draft.is_only_self = int(self.only_self_switch.isChecked())
        draft.dtime = self._schedule_timestamp()
        if self._editing is None:
            draft.up_close_danmu = self.close_danmu_switch.isChecked()
            draft.up_close_reply = self.close_reply_switch.isChecked()
        if self._cover_url and not self._cover_image:
            draft.cover = self._cover_url
        draft.cover43 = self._cover43_url if not self._cover43_image else ""
        return PublishPlan(
            draft=draft,
            parts=[copy.copy(part) for part in self._parts],
            cover_image=self._cover_image,
            cover43_image=self._cover43_image,
            season_section_id=int(self.season_combo.currentData() or 0) if self._editing is None else 0,
            schedule=self._metadata.schedule if self._metadata else None,
        )

    def _clear_form(self, *, restore_defaults: bool = True) -> None:
        self._editing = None
        self._editing_bvid = ""
        self._pending_tid = 0
        self._pending_human_type = 0
        self._pending_section = 0
        self._auto_filled_title = None
        self._watermark_chosen = False
        self._parts = []
        self.title_edit.clear()
        if restore_defaults:
            self.tag_editor.reset_for_new_compose()
        else:
            self.tag_editor.clear()
        self.desc_edit.clear()
        self.desc_edit.set_known_mentions(self._prefs.known_mentions)
        self._set_topic(None)
        self._staff = []
        self._render_staff()
        self.dynamic_edit.clear()
        self.source_edit.clear()
        self._set_copyright(COPYRIGHT_ORIGINAL)
        if restore_defaults:
            self._restore_remembered_partition()
        else:
            self._restoring_partition = True
            try:
                self._select_partition(0)
            finally:
                self._restoring_partition = False
        self.season_combo.setCurrentIndex(0)
        self.schedule_switch.setChecked(False)
        schedule = self._metadata.schedule if self._metadata else None
        if schedule is not None:
            self._set_schedule_time(schedule.earliest + 3600)
        for switch in (self.lossless_switch, self.only_self_switch, self.close_danmu_switch, self.close_reply_switch):
            switch.setChecked(False)
        self.no_reprint_switch.setChecked(True)
        self.recommend_button.setEnabled(True)
        self._suggested_tags = []
        self._render_suggested_tags()
        self._set_cover(b"")
        self._render_parts()
        self._apply_edit_mode()
        if restore_defaults:
            self._maybe_auto_fill_title()
        self.progress.setValue(0)
        self._set_status("")
        self._compose_scroll.verticalScrollBar().setValue(0)

    # -- preferences and templates -------------------------------------------

    def _load_prefs(self) -> PublishPreferences:
        settings = getattr(self._host, "settings", None)
        raw = getattr(settings, "bilibili_publish", None) if settings is not None else None
        return PublishPreferences.from_dict(raw)

    def _save_prefs(self) -> None:
        data = self._prefs.to_dict()
        settings = getattr(self._host, "settings", None)
        if settings is None:
            return
        setattr(settings, "bilibili_publish", copy.deepcopy(data))
        if isinstance(settings, AppSettings):
            try:
                write_app_settings_namespace("bilibili_publish", copy.deepcopy(data))
                sync_baseline_field(settings, "bilibili_publish")
            except OSError:
                logging.getLogger(__name__).warning("保存 B 站投稿偏好失败", exc_info=True)

    def _apply_persisted_compose_defaults(self) -> None:
        self.tag_editor.set_pinned_tags(self._prefs.pinned_tags, apply_to_current=False)
        self._maybe_auto_fill_title()

    def _on_pinned_tags_changed(self, pinned: list[str]) -> None:
        self._prefs.pinned_tags = list(pinned)
        self._save_prefs()

    def _on_title_manually_edited(self, text: str) -> None:
        if self._auto_filled_title is not None and text != self._auto_filled_title:
            self._auto_filled_title = None

    def _template_context(self) -> dict[str, str]:
        first = next((part.path for part in self._parts if part.path is not None), None)
        parts_lines = [
            f"P{index + 1} {part.title or (part.path.stem if part.path else '')}".strip()
            for index, part in enumerate(self._parts)
        ]
        return {
            "filename": first.stem if first is not None else "",
            "title": self.title_edit.text().strip(),
            "parts": "\n".join(parts_lines),
            "date": today_date_text(),
        }

    def _render_title_template(self, template: TitleTemplate) -> str:
        ctx = self._template_context()
        return render_template(template.template, {"filename": ctx["filename"], "date": ctx["date"]})[:TITLE_MAX_LENGTH]

    def _maybe_auto_fill_title(self, *, force_if_auto: bool = True) -> bool:
        if self._editing is not None or not self._prefs.auto_fill_title:
            return False
        template = self._prefs.default_title_template()
        if template is None:
            return False
        current = self.title_edit.text()
        can_replace = not current.strip() or (
            force_if_auto and self._auto_filled_title is not None and current == self._auto_filled_title
        )
        if not can_replace:
            return False
        rendered = self._render_title_template(template)
        self.title_edit.setText(rendered)
        self._auto_filled_title = rendered
        return True

    @staticmethod
    def _set_line_edit_undoable(edit: LineEdit, text: str) -> None:
        if edit.text() == text:
            return
        edit.selectAll()
        if text:
            edit.insert(text)
        else:
            edit.backspace()

    @staticmethod
    def _set_plain_text_undoable(edit: PlainTextEdit, text: str) -> None:
        if edit.toPlainText() == text:
            return
        cursor = edit.textCursor()
        cursor.beginEditBlock()
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.insertText(text)
        cursor.endEditBlock()
        edit.setTextCursor(cursor)

    def _apply_title_template(self, template: TitleTemplate) -> None:
        rendered = self._render_title_template(template)
        self._set_line_edit_undoable(self.title_edit, rendered)
        self._auto_filled_title = rendered if self._editing is None else None

    def _apply_desc_template(self, template: DescTemplate) -> None:
        ctx = self._template_context()
        if template.desc:
            rendered_desc = render_template(template.desc, ctx)
            self.desc_edit.remember_mentions(template.mentions)
            self._set_plain_text_undoable(self.desc_edit, rendered_desc)
        if template.dynamic:
            rendered_dynamic = render_template(template.dynamic, ctx)
            self._set_line_edit_undoable(self.dynamic_edit, rendered_dynamic)

    def _refresh_template_buttons(self) -> None:
        default_title = self._prefs.default_title_template()
        if default_title is not None:
            if self._prefs.auto_fill_title:
                self.title_template_button.setToolTip(
                    _t("一键填入标题模板「{name}」（添加视频时自动套用）", name=default_title.name)
                )
            else:
                self.title_template_button.setToolTip(_t("一键填入标题模板「{name}」", name=default_title.name))
        else:
            self.title_template_button.setToolTip(_t("设置标题模板（支持添加视频时自动填入）"))

        default_desc = self._prefs.default_desc_template()
        if default_desc is not None:
            self.desc_template_button.setToolTip(_t("一键填入模板「{name}」", name=default_desc.name))
        else:
            self.desc_template_button.setToolTip(_t("设置并一键填入简介与动态模板"))

    def _on_title_template_clicked(self) -> None:
        template = self._prefs.default_title_template()
        if template is None:
            self._open_templates_dialog(initial_tab="title")
        else:
            self._apply_title_template(template)

    def _on_desc_template_clicked(self) -> None:
        template = self._prefs.default_desc_template()
        if template is None:
            self._open_templates_dialog(initial_tab="desc")
        else:
            self._apply_desc_template(template)

    def _toggle_auto_fill_title(self, checked: bool) -> None:
        self._prefs.auto_fill_title = bool(checked)
        self._save_prefs()
        self._refresh_template_buttons()
        if checked:
            self._maybe_auto_fill_title()

    def _build_title_template_menu(self) -> RoundMenu:
        menu = RoundMenu(parent=self)
        default_id = self._prefs.default_title_template_id
        for tpl in self._prefs.title_templates:
            label = f"{tpl.name} · {_t('默认')}" if tpl.id == default_id else tpl.name
            action = Action(FIF.EDIT, label, menu)
            action.triggered.connect(lambda _c=False, t=tpl: self._apply_title_template(t))
            menu.addAction(action)
        if self._prefs.title_templates:
            menu.addSeparator()
        auto_action = Action(
            FIF.ACCEPT if self._prefs.auto_fill_title else FIF.REMOVE,
            _t("自动填入默认标题模板"),
            menu,
        )
        auto_action.setCheckable(True)
        auto_action.setChecked(self._prefs.auto_fill_title)
        auto_action.triggered.connect(lambda checked=False: self._toggle_auto_fill_title(bool(checked)))
        menu.addAction(auto_action)
        save_current = Action(FIF.SAVE, _t("将当前标题保存为模板…"), menu)
        save_current.triggered.connect(
            lambda _c=False: self._open_templates_dialog(initial_tab="title", draft_title=self.title_edit.text())
        )
        menu.addAction(save_current)
        manage = Action(FIF.SETTING, _t("管理标题模板…"), menu)
        manage.triggered.connect(lambda _c=False: self._open_templates_dialog(initial_tab="title"))
        menu.addAction(manage)
        return menu

    def _show_title_template_menu(self) -> None:
        menu = self._build_title_template_menu()
        anchor = self.title_template_menu_button
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))

    def _build_desc_template_menu(self) -> RoundMenu:
        menu = RoundMenu(parent=self)
        default_id = self._prefs.default_desc_template_id
        for tpl in self._prefs.desc_templates:
            label = f"{tpl.name} · {_t('默认')}" if tpl.id == default_id else tpl.name
            action = Action(FIF.DOCUMENT, label, menu)
            action.triggered.connect(lambda _c=False, t=tpl: self._apply_desc_template(t))
            menu.addAction(action)
        if self._prefs.desc_templates:
            menu.addSeparator()
        save_current = Action(FIF.SAVE, _t("将当前简介与动态保存为模板…"), menu)
        save_current.triggered.connect(
            lambda _c=False: self._open_templates_dialog(
                initial_tab="desc",
                draft_desc=(self.desc_edit.toPlainText(), self.dynamic_edit.text()),
                draft_mentions=self.desc_edit.mentions(),
            )
        )
        menu.addAction(save_current)
        manage = Action(FIF.SETTING, _t("管理简介与动态模板…"), menu)
        manage.triggered.connect(lambda _c=False: self._open_templates_dialog(initial_tab="desc"))
        menu.addAction(manage)
        return menu

    def _show_desc_template_menu(self) -> None:
        menu = self._build_desc_template_menu()
        anchor = self.desc_template_menu_button
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))

    def _open_templates_dialog(
        self,
        *,
        initial_tab: str = "title",
        draft_title: str | None = None,
        draft_desc: tuple[str, str] | None = None,
        draft_mentions: dict[str, str] | None = None,
    ) -> None:
        ctx = self._template_context()
        dialog = PublishTemplatesDialog(
            self,
            self._prefs,
            initial_tab=initial_tab,
            sample_filename=ctx["filename"],
            sample_title=ctx["title"],
            draft_title=draft_title,
            draft_desc=draft_desc,
            draft_mentions=draft_mentions,
            search_mentions=self._lookup_mentions if self._metadata is not None else None,
            fetch_avatars=self._lookup_avatars,
            run=self._run,
        )
        accepted = dialog.exec()
        if accepted:
            self._prefs = dialog.result_prefs
            self._save_prefs()
            # Users picked in the dialog link in this description too.
            self.desc_edit.remember_mentions(self._prefs.known_mentions)
            self._refresh_template_buttons()
            self._maybe_auto_fill_title()
        dialog.deleteLater()

    # -- publishing ----------------------------------------------------------

    def _set_status(self, source: str, *, tone: str = "", **values) -> None:
        self._status_source = (source, dict(values, tone=tone) if tone else dict(values))
        if source:
            text = _t(source, **values)
            tone = tone or "busy"
        else:
            if self._editing is not None:
                text = _t("修改完成后点击「保存修改」。")
            elif self._parts:
                text = _t("已添加 {count} 个分P，填写信息后即可投稿。", count=len(self._parts))
            else:
                text = _t("添加视频并填写稿件信息后即可投稿。")
            tone = "info"
        icon, color = _STATUS_TONES[tone]
        if color is None:
            color = palette().accent_primary if tone == "busy" else palette().text_hint
        self.status_icon.setIcon(icon.icon(color=QColor(color)))
        self.status_label.setText(text)

    def _start_publish(self) -> None:
        if self.is_busy():
            return
        plan = self._build_plan()
        try:
            check_plan(plan)
        except Exception as exc:  # noqa: BLE001 - shown to the user as is
            show_fluent_info(self, localized_processing_message(exc))
            return
        blocker = self._staff_blocker()
        if blocker:
            show_fluent_info(self, blocker)
            return
        if self._editing is None:
            changed = False
            if self._human_mode():
                human_type = int(plan.draft.extra.get("human_type2") or 0)
                if human_type > 0 and human_type != self._prefs.last_human_type:
                    self._prefs.last_human_type = human_type
                    changed = True
            elif plan.draft.tid > 0 and plan.draft.tid != self._prefs.last_tid:
                self._prefs.last_tid = plan.draft.tid
                changed = True
            if changed:
                self._save_prefs()
        pending = [upload for upload in self._uploads if upload.part.uploaded is None]
        if not pending:
            self._launch_publish(plan)
            return
        # Videos still uploading: lock the form and submit as soon as the last one is done.
        for upload in pending:
            if upload.status == "failed":
                upload.status = "queued"
        self._submit_waiting = True
        self._set_busy(True)
        self._pump_uploads()
        self._render_upload_states()
        self._show_wait_progress()

    def _launch_publish(self, plan: PublishPlan) -> None:
        self._cancel = threading.Event()
        cancel = self._cancel
        task_holder: dict[str, PublishTask] = {}

        def runner(_log):
            api = CreatorApi(self._session())
            return run_publish(api, plan, cancel=cancel, progress=task_holder["task"].progress.emit)

        task = PublishTask(runner)
        task_holder["task"] = task
        task.progress.connect(self._on_publish_progress)
        self._publish_task = task
        self._tasks.append(task)
        task.task_succeeded.connect(self._on_publish_done)
        task.task_failed.connect(self._on_publish_failed)
        task.finished.connect(lambda: self._tasks.remove(task) if task in self._tasks else None)
        self._host.track_background_task(task)
        self._set_busy(True)
        self._set_status("正在准备上传…")
        task.start()

    def _set_busy(self, busy: bool) -> None:
        self.progress.setVisible(busy)
        self.cancel_button.setVisible(busy)
        self.cancel_button.setEnabled(busy)
        self.submit_button.setEnabled(not busy and self._metadata is not None)
        for widget in (self.add_video_button, self.drop_zone, self.leave_edit_button):
            widget.setEnabled(not busy)
        for row in self._part_rows:
            row.set_editable(not busy)
        self._render_upload_states()
        mid = self._account_mid()
        for row in self._archive_rows:
            row.edit_button.setEnabled(not busy and row.archive.editable_by(mid))
        self._render_staff()
        self._refresh_reuse_button()
        if not busy and self._download_account_pending:
            QTimer.singleShot(0, self.on_download_account_changed)

    def _on_publish_progress(self, progress: PublishProgress) -> None:
        if progress.stage == STAGE_COVER:
            self._set_status("正在上传封面…")
        elif progress.stage == STAGE_SUBMIT:
            self.progress.setValue(1000)
            self._set_status("正在提交稿件…")
        elif progress.stage == STAGE_SEASON:
            self._set_status("正在加入合集…")
        else:
            fraction = progress.sent / progress.total if progress.total else 0
            self.progress.setValue(int(fraction * 1000))
            self._set_status(
                "正在上传第 {index}/{count} 个视频：{percent}%",
                index=progress.part_index + 1, count=progress.part_count, percent=int(fraction * 100),
            )

    # -- background uploads ----------------------------------------------------

    def _upload_for(self, part: PartSource) -> _PartUpload | None:
        return next((upload for upload in self._uploads if upload.part is part), None)

    def _sync_uploads(self) -> None:
        """Queue newly added videos and stop the uploads of removed ones."""

        for upload in list(self._uploads):
            if not any(part is upload.part for part in self._parts):
                upload.cancel.set()
                self._uploads.remove(upload)
        for part in self._parts:
            if part.path is not None and part.uploaded is None and self._upload_for(part) is None:
                self._uploads.append(_PartUpload(part))
        self._pump_uploads()
        self._render_upload_states()

    def _pump_uploads(self) -> None:
        """Upload one video at a time, in 分P order, once signed in."""

        if self._metadata is None or self.is_uploading():
            return
        for part in self._parts:
            upload = self._upload_for(part)
            if upload is not None and upload.status == "queued":
                self._start_upload(upload)
                return

    def _start_upload(self, upload: _PartUpload) -> None:
        upload.status, upload.sent, upload.error, upload.clock, upload.speed = "uploading", 0, "", None, 0
        upload.cancel = threading.Event()
        cancel, path, relay = upload.cancel, upload.part.path, self._upload_relay
        last_report = [0.0]

        def report(sent: int, size: int) -> None:
            # Every read reports progress, hundreds of times a second; each report repaints the
            # part rows. Passing them all on piled up queued repaints until the UI stalled for
            # seconds (worst while something else, like the cover dialog's decoding, used the CPU).
            now = time.monotonic()
            if sent >= size or now - last_report[0] >= PROGRESS_INTERVAL:
                last_report[0] = now
                relay.progress.emit(upload, sent)

        def runner(_log):
            uploader = UposUploader(self._session(), cancel_event=cancel, progress=report)
            return uploader.upload(path)

        self._run(runner, lambda video: self._on_upload_done(upload, video),
                  lambda message: self._on_upload_failed(upload, message))

    def _on_upload_progress(self, upload: _PartUpload, sent: int) -> None:
        upload.sent = sent
        now = time.monotonic()
        if upload.clock is None:
            upload.clock = (now, sent)
        elif now - upload.clock[0] >= 1.5:
            upload.speed = int((sent - upload.clock[1]) / (now - upload.clock[0]))
            upload.clock = (now, sent)
        self._render_upload_states()
        self._show_wait_progress()

    def _on_upload_done(self, upload: _PartUpload, video: VideoPart) -> None:
        if upload not in self._uploads:
            return
        upload.status = "done"
        upload.part.uploaded = video
        self._pump_uploads()
        self._render_upload_states()
        if self._submit_waiting and all(item.part.uploaded is not None for item in self._uploads):
            self._submit_waiting = False
            self._launch_publish(self._build_plan())

    def _on_upload_failed(self, upload: _PartUpload, message: str) -> None:
        if upload not in self._uploads or upload.cancel.is_set():
            self._pump_uploads()
            return
        upload.status, upload.error = "failed", message
        self._pump_uploads()
        self._render_upload_states()
        if self._submit_waiting:
            self._submit_waiting = False
            self._set_busy(False)
            self._set_status("投稿失败", tone="error")
            show_fluent_error(self, _t("有分P上传失败，重新上传后再投稿。") + "\n" + message)

    def _restart_uploads(self) -> None:
        """Upload the local videos again: the previous account's uploads cannot be submitted."""

        for upload in self._uploads:
            upload.cancel.set()
        self._uploads = []
        for part in self._parts:
            if part.path is not None:
                part.uploaded = None
        self._sync_uploads()

    def _retry_upload(self, part: PartSource) -> None:
        upload = self._upload_for(part)
        if upload is not None and upload.status == "failed":
            upload.status = "queued"
            self._pump_uploads()
            self._render_upload_states()

    def _render_upload_states(self) -> None:
        for row, part in zip(self._part_rows, self._parts):
            upload = self._upload_for(part)
            if part.path is None:
                row.set_progress(None)
            elif part.uploaded is not None:
                row.set_progress(1.0, _t("已上传"))
            elif upload is None:
                row.set_progress(None)
            elif upload.status == "failed":
                row.set_progress(upload.sent / part.size if part.size else 0.0, _t("上传失败"),
                                 failed=True, detail=upload.error)
            elif upload.status == "uploading":
                size = part.size
                fraction = upload.sent / size if size else 0.0
                text = f"{int(fraction * 100)}%  ·  {format_size(upload.sent)} / {format_size(size)}"
                if upload.speed > 0:
                    text += f"  ·  {format_size(upload.speed)}/s"
                row.set_progress(fraction, text)
            else:
                row.set_progress(0.0, _t("等待上传") if self._metadata is not None else _t("登录后开始上传"))

    def _show_wait_progress(self) -> None:
        if not self._submit_waiting:
            return
        total = sum(upload.part.size for upload in self._uploads) or 1
        sent = sum(upload.part.size if upload.part.uploaded is not None else upload.sent for upload in self._uploads)
        self.progress.setValue(int(sent / total * 1000))
        self._set_status("视频上传完成后自动投稿：{percent}%", percent=int(sent * 100 / total))

    def _cancel_publish(self) -> None:
        if self._submit_waiting:
            # Only the automatic submit is called off; the videos keep uploading.
            self._submit_waiting = False
            self._set_busy(False)
            self._set_status("已取消投稿", tone="info")
            return
        self._cancel.set()
        self.cancel_button.setEnabled(False)
        self._set_status("正在取消…")

    def _on_publish_done(self, outcome: PublishOutcome) -> None:
        self._publish_task = None
        self._set_busy(False)
        play_completion_sound()
        bvid = outcome.result.bvid or self._editing_bvid
        lines = [_t("稿件已修改，等待审核。") if outcome.edited else _t("投稿成功，等待审核。")]
        if bvid:
            lines.append(f"https://www.bilibili.com/video/{bvid}")
        lines.extend(localized_processing_message(warning) for warning in outcome.warnings)
        show_fluent_info(self, "\n".join(lines))
        self._clear_form()
        self._set_status("稿件已修改，等待审核。" if outcome.edited else "投稿成功，等待审核。", tone="done")
        self._load_archives(1)

    def _on_publish_failed(self, message: str) -> None:
        self._publish_task = None
        self._set_busy(False)
        self.progress.setValue(0)
        if self._cancel.is_set():
            self._set_status("已取消上传", tone="info")
            return
        self._set_status("投稿失败", tone="error")
        show_fluent_error(self, message)

    # -- archive management --------------------------------------------------

    def _show_compose(self) -> None:
        self.mode_switch.setCurrentItem("compose")
        self.stack.setCurrentWidget(self.compose_page)

    def _switch_mode(self, key: str) -> None:
        self.stack.setCurrentWidget(
            {"compose": self.compose_page, "manage": self.manage_page}.get(key, self.collections_panel)
        )
        if key == "collections":
            self.collections_panel.ensure_loaded()
        if key == "manage" and not self._archives and self._metadata is not None and not self._archives_loading:
            self._load_archives(1)

    def _account_mid(self) -> int:
        return self._metadata.account.mid if self._metadata else 0

    def _select_status(self, status: str) -> None:
        if status != self._archive_status:
            self._archive_status = status
            self._load_archives(1)

    def _reset_archive_list(self) -> None:
        self.archive_search.reset_search()
        self._thumbnails.clear()
        self._archives_loading = False
        self._clear_archive_results()

    def _clear_archive_results(self) -> None:
        self._archive_cache.clear()
        self._archive_error = ""
        self._archive_counts = {}
        self._archive_total = 0
        self._archive_page = 1
        self._archives = []

    def _search_archives(self) -> None:
        self._clear_archive_results()
        self._render_status_filter()
        self._load_archives(1)

    def _render_status_filter(self) -> None:
        counts = self._archive_counts
        self.status_filter.retranslate()
        for _source, status, count_key, _color in STATUS_FILTERS:
            count = (sum(counts.values()) if not count_key else counts.get(count_key)) if counts else None
            self.status_filter.set_count(status, count)

    def _load_archives(self, page: int) -> None:
        if self._metadata is None:
            return
        generation = self._state_generation
        page = max(1, page)
        status = self._archive_status
        keyword = self.archive_search.keyword
        self._archive_request += 1
        request = self._archive_request
        self.reload_archives_button.setEnabled(False)
        self._archives_loading = True
        self._archive_error = ""
        cached = self._archive_cache.get((status, page))
        if cached is not None:
            self._show_archive_page(cached)
        else:
            # Keep the current rows on screen until the new page arrives; only the paging updates.
            self._render_archive_paging()
            if not self._archives:
                self._render_archive_rows()

        def done(result: ArchivePage) -> None:
            if generation != self._state_generation or request != self._archive_request:
                return
            self._archive_cache[status, page] = result
            self._archives_loading = False
            self.reload_archives_button.setEnabled(True)
            self._show_archive_page(result)

        def failed(message: str) -> None:
            if generation != self._state_generation or request != self._archive_request:
                return
            self._archives_loading = False
            self.reload_archives_button.setEnabled(True)
            self._archive_error = message
            self._render_archive_rows()
            if self._archives or not keyword:
                show_fluent_error(self, message)

        self._run(lambda _log: CreatorApi(self._session()).archives(status, page, ARCHIVE_PAGE_SIZE,
                                                                   keyword=keyword), done, failed)

    def _show_archive_page(self, result: ArchivePage) -> None:
        self._archive_page = result.page
        self._archive_total = result.total
        if result.counts:
            self._archive_counts = dict(result.counts)
        self._archives = list(result.items)
        self._render_status_filter()
        self._render_archive_rows()
        self._load_thumbnails()

    def _render_archive_rows(self) -> None:
        """Show ``self._archives``, reusing row widgets: building a row costs several ms."""

        mid = self._account_mid()
        busy = self.is_busy()
        keep = min(len(self._archive_rows), len(self._archives))
        for row in self._archive_rows[keep:]:
            row.hide()
            self._spare_archive_rows.append(row)
        self._archive_rows = self._archive_rows[:keep]
        for index, archive in enumerate(self._archives):
            editable = archive.editable_by(mid)
            if index < keep:
                row = self._archive_rows[index]
                row.set_archive(archive, editable)
            else:
                row = self._spare_archive_rows.pop() if self._spare_archive_rows else self._new_archive_row(archive)
                row.set_archive(archive, editable)
                self.archive_list.removeWidget(row)
                self.archive_list.insertWidget(index, row)
                row.show()
                self._archive_rows.append(row)
            row.edit_button.setEnabled(editable and not busy)
            row.template_button.setEnabled(editable and not busy)
            row.thumbnail.set_image(self._thumbnails.get(archive.cover, b""))

        if self._archives:
            self.archive_empty.hide()
        else:
            self.archive_empty.show()
            if self._metadata is None:
                self.archive_empty.set_text("登录后查看稿件", "登录 B 站后，这里会列出你的投稿。")
            elif self._archives_loading:
                self.archive_empty.set_text("正在加载稿件…")
            elif self._archive_error:
                self.archive_empty.set_text("读取失败，请刷新或重新登录", "加载稿件失败：{message}", message=self._archive_error)
            elif self.archive_search.keyword:
                self.archive_empty.set_text("没有找到匹配的稿件", "试试其他关键词或切换稿件状态。")
            else:
                self.archive_empty.set_text("还没有稿件", "这个分类下暂时没有稿件。")
        self._render_archive_paging()

    def _new_archive_row(self, archive: ArchiveSummary) -> ArchiveRow:
        row = ArchiveRow(archive, False, self.archive_body)
        row.editRequested.connect(lambda r=row: self._edit_archive(r.archive))
        row.openRequested.connect(lambda r=row: self._open_archive(r.archive))
        row.deleteRequested.connect(lambda r=row: self._delete_archive(r.archive))
        row.templateRequested.connect(lambda r=row: self._use_archive_as_template(r.archive))
        return row

    def _render_archive_paging(self) -> None:
        pages = max(1, -(-self._archive_total // ARCHIVE_PAGE_SIZE))
        self.pagination.set_pages(self._archive_page, pages)

    def _load_thumbnails(self) -> None:
        wanted = [a.cover for a in self._archives if a.cover and a.cover not in self._thumbnails]
        if not wanted:
            return
        generation = self._state_generation

        def runner(_log):
            session = self._session()
            with ThreadPoolExecutor(max_workers=6) as pool:
                return dict(zip(wanted, pool.map(lambda url: _fetch(session, url + THUMBNAIL_SUFFIX), wanted)))

        def done(images: dict[str, bytes]) -> None:
            if generation != self._state_generation:
                return
            self._thumbnails.update({url: data for url, data in images.items() if data})
            for row in self._archive_rows:
                if images.get(row.archive.cover):
                    row.thumbnail.set_image(images[row.archive.cover])

        self._run(runner, done, lambda _message: None)

    def _delete_archive(self, archive: ArchiveSummary) -> None:
        """B 站 only deletes after a captcha the user solves, so the deletion itself happens on the web."""

        text = _t(
            "B 站删除稿件前要求完成人机验证（有时还要短信验证码），只能在创作中心网页操作。"
            "点击下方按钮会复制 BV 号 {bvid} 并打开稿件管理页，在搜索框粘贴后即可找到并删除。删除后无法恢复。",
            bvid=archive.bvid,
        )
        if not ask_fluent_confirm(self, text, yes_text=_t("复制 BV 号并打开网页")):
            return
        QApplication.clipboard().setText(archive.bvid)
        webbrowser.open(ARCHIVE_MANAGER_URL)

    def _open_archive(self, archive: ArchiveSummary) -> None:
        if archive.bvid:
            webbrowser.open(f"https://www.bilibili.com/video/{archive.bvid}")

    def _open_editing_archive(self) -> None:
        if self._editing_bvid:
            webbrowser.open(f"https://www.bilibili.com/video/{self._editing_bvid}")

    def _edit_archive(self, archive: ArchiveSummary | CollectionEpisode) -> None:
        mid = self._account_mid()
        if self.is_busy() or not mid or not (archive.bvid or archive.aid):
            return
        # The archive list includes other creators' joint uploads. Collection episodes
        # have no owner field, so load the signed-in creator's editable view directly.
        if isinstance(archive, ArchiveSummary) and not archive.editable_by(mid):
            return
        self._edit_request += 1
        request = self._edit_request
        bvid = archive.bvid
        generation = self._state_generation
        row = next((r for r in self._archive_rows if r.archive is archive), None)
        if row is not None:
            row.edit_button.setEnabled(False)

        def still_current() -> bool:
            if generation != self._state_generation:
                return False
            if row is not None and row in self._archive_rows and row.archive is archive:
                row.edit_button.setEnabled(not self.is_busy())
            return request == self._edit_request and not self.is_busy() and self._account_mid() == mid

        def runner(_log):
            api = CreatorApi(self._session())
            draft = api.load_draft(bvid=bvid) if bvid else api.load_draft(aid=archive.aid)
            cover = _fetch(api.session, draft.cover) if draft.cover else b""
            cover43 = _fetch(api.session, draft.cover43) if draft.cover43 else b""
            return draft, cover, cover43

        def done(result) -> None:
            if not still_current():
                return
            draft, cover, cover43 = result
            if draft.staffs:
                show_fluent_info(self, _t("暂不支持在应用内修改联合投稿，请在 B 站创作中心网页修改。"))
                return
            if not draft.aid or (archive.aid and draft.aid != archive.aid):
                show_fluent_error(self, _t("无法读取该稿件的编辑信息。"))
                return
            self._enter_edit_mode(bvid or f"av{archive.aid}", draft, cover, cover43)

        def failed(message: str) -> None:
            if still_current():
                show_fluent_error(self, message)

        self._run(runner, done, failed)

    def _enter_edit_mode(self, bvid: str, draft: ArchiveDraft, cover: bytes, cover43: bytes = b"") -> None:
        self._clear_form(restore_defaults=False)
        self._editing = draft
        self._editing_bvid = bvid
        self._auto_filled_title = None
        self._parts = [PartSource(title=video.title, existing=video) for video in draft.videos]
        self.title_edit.setText(draft.title)
        self._pending_tid = draft.tid
        self._pending_human_type = int(draft.extra.get("human_type2") or 0)
        self._restoring_partition = True
        try:
            self._select_partition(draft.tid)
        finally:
            self._restoring_partition = False
        self.tag_editor.set_tags(draft.tags)
        self.desc_edit.remember_mentions(draft.mentions)
        self.desc_edit.setPlainText(draft.desc)
        self._set_topic(self._topic_of(draft))
        self.dynamic_edit.setText(draft.dynamic)
        self._set_copyright(draft.copyright)
        self.source_edit.setText(draft.source)
        self.no_reprint_switch.setChecked(bool(draft.no_reprint))
        self.lossless_switch.setChecked(bool(draft.lossless_music))
        self.only_self_switch.setChecked(bool(draft.is_only_self))
        if draft.dtime:
            self.schedule_switch.setChecked(True)
            self._set_schedule_time(draft.dtime)
        # The existing cover is only previewed; unless replaced, its URL is sent back.
        self._cover_image = b""
        self._cover_preview_bytes = cover
        self._cover_url = draft.cover
        # Without its own 4:3 cover Bilibili crops one from the 16:9 cover; preview that crop.
        self._cover_layout = None
        self._cover43_image = b""
        self._cover43_url = draft.cover43
        self._cover43_preview_bytes = cover43 if draft.cover43 else crop_to_aspect(cover, 4, 3)
        self._render_cover()
        self._render_parts()
        self._apply_edit_mode()
        self._set_status("")
        self._show_compose()

    def _leave_edit_mode(self) -> None:
        if self.is_busy():
            return
        self._clear_form()

    def _apply_edit_mode(self) -> None:
        editing = self._editing is not None
        self.edit_banner.setVisible(editing)
        self._refresh_reuse_button()
        if editing:
            bind_text(self.edit_banner_label.setText, CONTEXT, "正在修改稿件 {bvid}", bvid=self._editing_bvid)
            bind_text(self.submit_button.setText, CONTEXT, "保存修改")
        else:
            bind_text(self.submit_button.setText, CONTEXT, "投稿")
        # Their current state is not in the edit view; leave them untouched.
        for row in (self.close_danmu_row, self.close_reply_row, self.season_row, self.staff_row):
            row.setVisible(not editing)
            self._option_dividers[row].setVisible(not editing)
        self.staff_list.setVisible(not editing and bool(self._staff))
