"""Step 7: submit the finished video to Bilibili and manage existing archives."""

from __future__ import annotations

import copy
import threading
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence, runtime_checkable

from PyQt6.QtCore import QBuffer, QByteArray, QDateTime, QIODevice, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDateTimeEdit,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CheckBox,
    ComboBox,
    DoubleSpinBox,
    FlowLayout,
    LineEdit,
    PlainTextEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SegmentedWidget,
    TableWidget,
    TransparentPushButton,
)

from krok_helper.background import BackgroundTask
from krok_helper.localization import add_choice, bind_text, localized_processing_message, refresh_bound_text, tr
from krok_helper.media_formats import VIDEO_EXTENSIONS
from krok_helper.notifications import play_completion_sound
from krok_helper.qfluent_compat import show_fluent_error, show_fluent_info
from krok_helper.ui_kit import CardWidget, apply_card_shadow

from .api import (
    ARCHIVE_STATUS_ALL,
    ARCHIVE_STATUS_IN_REVIEW,
    ARCHIVE_STATUS_PUBLISHED,
    ARCHIVE_STATUS_REJECTED,
    Account,
    CreatorApi,
    Partition,
    SeasonSection,
)
from .models import (
    COPYRIGHT_ORIGINAL,
    COPYRIGHT_REPRINT,
    TITLE_MAX_LENGTH,
    ArchiveDraft,
    ArchivePage,
    ArchiveSummary,
    ScheduleWindow,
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
    grab_video_frame,
    run_publish,
)
from .session import CreatorSession

__all__ = ["BilibiliPublishPage", "PublishHost"]

CONTEXT = "Publish"
ARCHIVE_PAGE_SIZE = 20
COVER_PREVIEW_SIZE = (256, 160)


def _t(source: str, **values) -> str:
    text = tr(CONTEXT, source)
    return text.format(**values) if values else text


@runtime_checkable
class PublishHost(Protocol):
    """What step 7 needs from the workbench shell."""

    def track_background_task(self, task: BackgroundTask) -> BackgroundTask: ...

    def resolve_ffmpeg_dir(self) -> Path | None: ...

    def bilibili_cookie_manager(self): ...

    def open_bilibili_login(self) -> None: ...


class PublishTask(BackgroundTask):
    progress = Signal(object)


@dataclass
class _Metadata:
    account: Account
    partitions: list[Partition]
    sections: list[SeasonSection]
    schedule: ScheduleWindow | None


def _image_to_jpeg(image: QImage, max_width: int = 1920) -> bytes:
    if image.width() > max_width:
        image = image.scaledToWidth(max_width, Qt.TransformationMode.SmoothTransformation)
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.convertToFormat(QImage.Format.Format_RGB888).save(buffer, "JPEG", 92)
    buffer.close()
    return bytes(data)


def _split_tags(text: str) -> list[str]:
    for separator in ("，", "、", ";", "；", "\n"):
        text = text.replace(separator, ",")
    return [part.strip() for part in text.split(",") if part.strip()]


class BilibiliPublishPage(QWidget):
    def __init__(self, host: PublishHost, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self._tasks: list[BackgroundTask] = []
        self._publish_task: PublishTask | None = None
        self._cancel = threading.Event()
        self._metadata: _Metadata | None = None
        self._metadata_loading = False
        self._parts: list[PartSource] = []
        self._cover_image = b""
        self._cover_preview_bytes = b""
        self._cover_url = ""
        self._editing: ArchiveDraft | None = None
        self._editing_bvid = ""
        self._pending_tid = 0
        self._pending_section = 0
        self._archive_page = 1
        self._archive_total = 0
        self._archives: list[ArchiveSummary] = []
        self._status_source = ("", {})
        self._build_ui()
        self._set_status("")
        self._render_account()

    # -- shell contract ------------------------------------------------------

    def retranslate_ui(self) -> None:
        refresh_bound_text(self)
        self._refresh_title_counter()
        self._render_account()
        self._render_archive_rows()
        self._render_parts()
        self._render_cover()
        self._set_status(self._status_source[0], **self._status_source[1])

    def is_busy(self) -> bool:
        return self._publish_task is not None and self._publish_task.isRunning()

    def running_tasks(self) -> list[BackgroundTask]:
        return [task for task in self._tasks if task.isRunning()]

    def update_blocking_labels(self) -> list[str]:
        return [_t("B 站投稿－上传中")] if self.is_busy() else []

    def collect_settings(self) -> None:
        """Nothing persisted yet; present so the shell can treat pages alike."""

    def rerender_after_theme_change(self) -> None:
        self._render_cover()

    def reset_workflow_state(self) -> None:
        if self.is_busy():
            raise RuntimeError("Bilibili upload is busy")
        self._clear_form()

    def add_videos(self, paths: Sequence[Path], *, hires: bool = False) -> int:
        """Hand finished videos over from step 6 as 分P of a new submission."""

        if self.is_busy():
            return 0
        if self._editing is not None:
            self._leave_edit_mode()
        known = {part.path for part in self._parts}
        added = 0
        for path in (Path(item) for item in paths):
            if path.is_file() and path not in known:
                self._parts.append(PartSource(title=path.stem[:TITLE_MAX_LENGTH], path=path))
                added += 1
        if added:
            if not self.title_edit.text().strip() and self._parts:
                self.title_edit.setText(self._parts[0].path.stem[:TITLE_MAX_LENGTH])
            if hires:
                self.lossless_check.setChecked(True)
            self._render_parts()
            self.mode_switch.setCurrentItem("compose")
            self.stack.setCurrentWidget(self.compose_page)
        return added

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._metadata is None and not self._metadata_loading:
            self._load_metadata()

    # -- ui ------------------------------------------------------------------

    def _build_ui(self) -> None:
        from krok_helper.theme_workbench import palette, themed

        shell = QVBoxLayout(self)
        shell.setContentsMargins(20, 20, 20, 20)
        shell.setSpacing(14)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        title = QLabel()
        title.setObjectName("PageTitle")
        bind_text(title.setText, CONTEXT, "B 站投稿")
        desc = QLabel()
        desc.setWordWrap(True)
        bind_text(desc.setText, CONTEXT, "上传成片并提交稿件，也可以查看和修改已有稿件。使用第 1 步扫码登录的 B 站账号。")
        themed(desc, lambda: f"color: {palette().text_secondary}; font-size: 10.5pt;")
        titles.addWidget(title)
        titles.addWidget(desc)
        header.addLayout(titles, 1)
        self.account_label = QLabel()
        themed(self.account_label, lambda: f"color: {palette().text_secondary}; font-size: 10.5pt;")
        self.login_button = PushButton()
        bind_text(self.login_button.setText, CONTEXT, "去第 1 步登录")
        self.login_button.clicked.connect(self._host.open_bilibili_login)
        self.refresh_account_button = TransparentPushButton()
        bind_text(self.refresh_account_button.setText, CONTEXT, "刷新")
        self.refresh_account_button.clicked.connect(self._load_metadata)
        header.addWidget(self.account_label, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.login_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.refresh_account_button, 0, Qt.AlignmentFlag.AlignVCenter)
        shell.addLayout(header)

        self.mode_switch = SegmentedWidget(self)
        self.stack = QStackedWidget(self)
        self.compose_page = self._build_compose_page()
        self.manage_page = self._build_manage_page()
        self.stack.addWidget(self.compose_page)
        self.stack.addWidget(self.manage_page)
        self.mode_switch.addItem("compose", _t("新建投稿"), lambda: self._switch_mode("compose"))
        self.mode_switch.addItem("manage", _t("稿件管理"), lambda: self._switch_mode("manage"))
        for key, source in (("compose", "新建投稿"), ("manage", "稿件管理")):
            item = self.mode_switch.items[key]
            bind_text(item.setText, CONTEXT, source)
        self.mode_switch.setCurrentItem("compose")
        switch_row = QHBoxLayout()
        switch_row.addWidget(self.mode_switch, 0)
        switch_row.addStretch(1)
        shell.addLayout(switch_row)
        shell.addWidget(self.stack, 1)

    def _section_label(self, source: str) -> QLabel:
        from krok_helper.theme_workbench import palette, themed

        label = QLabel()
        bind_text(label.setText, CONTEXT, source)
        themed(label, lambda: f"font-size: 10.5pt; color: {palette().text_secondary};")
        return label

    def _build_compose_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)

        self.edit_banner = CardWidget(radius=8, padding=(14, 8, 14, 8), spacing=10)
        banner_layout = self.edit_banner.createHBoxLayout()
        self.edit_banner_label = QLabel()
        self.leave_edit_button = PushButton()
        bind_text(self.leave_edit_button.setText, CONTEXT, "退出修改")
        self.leave_edit_button.clicked.connect(self._leave_edit_mode)
        banner_layout.addWidget(self.edit_banner_label, 1)
        banner_layout.addWidget(self.leave_edit_button)
        self.edit_banner.hide()
        outer.addWidget(self.edit_banner)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: 0; }")
        scroll.viewport().setAutoFillBackground(False)
        body = QWidget()
        body.setObjectName("PublishFormBody")
        body.setStyleSheet("#PublishFormBody { background: transparent; }")
        columns = QHBoxLayout(body)
        columns.setContentsMargins(0, 0, 6, 0)
        columns.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(14)
        right = QVBoxLayout()
        right.setSpacing(14)
        columns.addLayout(left, 5)
        columns.addLayout(right, 6)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        # Videos (分P)
        videos_card = CardWidget(radius=10, padding=(16, 14, 16, 14), spacing=10)
        apply_card_shadow(videos_card)
        videos_layout = videos_card.createVBoxLayout()
        videos_layout.addWidget(self._section_label("视频（分P）"))
        self.parts_table = TableWidget()
        self.parts_table.setColumnCount(2)
        self.parts_table.verticalHeader().hide()
        self.parts_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.parts_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.parts_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.parts_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.parts_table.setMinimumHeight(150)
        self.parts_table.itemChanged.connect(self._on_part_title_edited)
        videos_layout.addWidget(self.parts_table)
        part_buttons = QHBoxLayout()
        self.add_video_button = PushButton()
        bind_text(self.add_video_button.setText, CONTEXT, "添加视频…")
        self.add_video_button.clicked.connect(self._choose_videos)
        self.remove_video_button = PushButton()
        bind_text(self.remove_video_button.setText, CONTEXT, "移除")
        self.remove_video_button.clicked.connect(self._remove_part)
        self.part_up_button = PushButton()
        bind_text(self.part_up_button.setText, CONTEXT, "上移")
        self.part_up_button.clicked.connect(lambda: self._move_part(-1))
        self.part_down_button = PushButton()
        bind_text(self.part_down_button.setText, CONTEXT, "下移")
        self.part_down_button.clicked.connect(lambda: self._move_part(1))
        for button in (self.add_video_button, self.remove_video_button, self.part_up_button, self.part_down_button):
            part_buttons.addWidget(button)
        part_buttons.addStretch(1)
        videos_layout.addLayout(part_buttons)
        left.addWidget(videos_card)

        # Cover
        cover_card = CardWidget(radius=10, padding=(16, 14, 16, 14), spacing=10)
        apply_card_shadow(cover_card)
        cover_layout = cover_card.createVBoxLayout()
        cover_layout.addWidget(self._section_label("封面"))
        self.cover_preview = QLabel()
        self.cover_preview.setFixedSize(*COVER_PREVIEW_SIZE)
        self.cover_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cover_layout.addWidget(self.cover_preview)
        cover_buttons = QHBoxLayout()
        self.choose_cover_button = PushButton()
        bind_text(self.choose_cover_button.setText, CONTEXT, "选择图片…")
        self.choose_cover_button.clicked.connect(self._choose_cover)
        self.grab_cover_button = PushButton()
        bind_text(self.grab_cover_button.setText, CONTEXT, "从第一个视频截取")
        self.grab_cover_button.clicked.connect(self._grab_cover)
        self.grab_seconds = DoubleSpinBox()
        self.grab_seconds.setRange(0, 36000)
        self.grab_seconds.setDecimals(1)
        self.grab_seconds.setValue(3.0)
        self.grab_seconds.setSuffix(" s")
        cover_buttons.addWidget(self.choose_cover_button)
        cover_buttons.addWidget(self.grab_cover_button)
        cover_buttons.addWidget(self.grab_seconds)
        cover_buttons.addStretch(1)
        cover_layout.addLayout(cover_buttons)
        left.addWidget(cover_card)
        left.addStretch(1)

        # Archive information
        info_card = CardWidget(radius=10, padding=(16, 14, 16, 14), spacing=10)
        apply_card_shadow(info_card)
        grid: QGridLayout = info_card.createGridLayout()
        grid.setColumnStretch(1, 1)
        row = 0

        self.title_edit = LineEdit()
        self.title_edit.setMaxLength(TITLE_MAX_LENGTH)
        self.title_edit.textChanged.connect(self._refresh_title_counter)
        self.title_counter = QLabel()
        title_row = QHBoxLayout()
        title_row.addWidget(self.title_edit, 1)
        title_row.addWidget(self.title_counter)
        grid.addWidget(self._section_label("标题"), row, 0)
        grid.addLayout(title_row, row, 1)
        row += 1

        self.copyright_combo = ComboBox()
        add_choice(self.copyright_combo, CONTEXT, "自制", userData=COPYRIGHT_ORIGINAL)
        add_choice(self.copyright_combo, CONTEXT, "转载", userData=COPYRIGHT_REPRINT)
        self.copyright_combo.currentIndexChanged.connect(self._refresh_copyright_fields)
        self.source_edit = LineEdit()
        bind_text(self.source_edit.setPlaceholderText, CONTEXT, "转载来源（必填）")
        copyright_row = QHBoxLayout()
        copyright_row.addWidget(self.copyright_combo)
        copyright_row.addWidget(self.source_edit, 1)
        grid.addWidget(self._section_label("类型"), row, 0)
        grid.addLayout(copyright_row, row, 1)
        row += 1

        self.partition_combo = ComboBox()
        self.partition_combo.setMaxVisibleItems(16)
        grid.addWidget(self._section_label("分区"), row, 0)
        grid.addWidget(self.partition_combo, row, 1)
        row += 1

        self.tags_edit = LineEdit()
        bind_text(self.tags_edit.setPlaceholderText, CONTEXT, "用逗号分隔，最多 10 个")
        self.recommend_button = PushButton()
        bind_text(self.recommend_button.setText, CONTEXT, "推荐标签")
        self.recommend_button.clicked.connect(self._load_recommended_tags)
        tags_row = QHBoxLayout()
        tags_row.addWidget(self.tags_edit, 1)
        tags_row.addWidget(self.recommend_button)
        grid.addWidget(self._section_label("标签"), row, 0)
        grid.addLayout(tags_row, row, 1)
        row += 1
        self.recommend_host = QWidget()
        self.recommend_layout = FlowLayout(self.recommend_host, needAni=False)
        self.recommend_layout.setContentsMargins(0, 0, 0, 0)
        self.recommend_layout.setHorizontalSpacing(6)
        self.recommend_layout.setVerticalSpacing(6)
        grid.addWidget(self.recommend_host, row, 1)
        row += 1

        self.desc_edit = PlainTextEdit()
        self.desc_edit.setMinimumHeight(110)
        grid.addWidget(self._section_label("简介"), row, 0, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(self.desc_edit, row, 1)
        row += 1

        self.dynamic_edit = LineEdit()
        bind_text(self.dynamic_edit.setPlaceholderText, CONTEXT, "选填，发布时同步到粉丝动态")
        grid.addWidget(self._section_label("粉丝动态"), row, 0)
        grid.addWidget(self.dynamic_edit, row, 1)
        row += 1

        self.schedule_check = CheckBox()
        bind_text(self.schedule_check.setText, CONTEXT, "定时发布")
        self.schedule_edit = QDateTimeEdit()
        self.schedule_edit.setCalendarPopup(True)
        self.schedule_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.schedule_edit.setEnabled(False)
        self.schedule_check.toggled.connect(self.schedule_edit.setEnabled)
        schedule_row = QHBoxLayout()
        schedule_row.addWidget(self.schedule_check)
        schedule_row.addWidget(self.schedule_edit)
        schedule_row.addStretch(1)
        grid.addWidget(self._section_label("发布时间"), row, 0)
        grid.addLayout(schedule_row, row, 1)
        row += 1

        self.season_combo = ComboBox()
        grid.addWidget(self._section_label("合集"), row, 0)
        grid.addWidget(self.season_combo, row, 1)
        row += 1

        options = QWidget()
        options_layout = FlowLayout(options, needAni=False)
        options_layout.setContentsMargins(0, 0, 0, 0)
        options_layout.setHorizontalSpacing(16)
        self.no_reprint_check = CheckBox()
        bind_text(self.no_reprint_check.setText, CONTEXT, "未经作者授权禁止转载")
        self.no_reprint_check.setChecked(True)
        self.lossless_check = CheckBox()
        bind_text(self.lossless_check.setText, CONTEXT, "Hi-Res 无损音质")
        self.only_self_check = CheckBox()
        bind_text(self.only_self_check.setText, CONTEXT, "仅自己可见")
        self.close_danmu_check = CheckBox()
        bind_text(self.close_danmu_check.setText, CONTEXT, "关闭弹幕")
        self.close_reply_check = CheckBox()
        bind_text(self.close_reply_check.setText, CONTEXT, "关闭评论")
        for check in (self.no_reprint_check, self.lossless_check, self.only_self_check,
                      self.close_danmu_check, self.close_reply_check):
            options_layout.addWidget(check)
        grid.addWidget(self._section_label("选项"), row, 0, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(options, row, 1)
        right.addWidget(info_card)
        right.addStretch(1)

        # Action bar
        actions = CardWidget(radius=10, padding=(16, 10, 16, 10), spacing=10)
        actions_layout = actions.createHBoxLayout()
        self.status_label = QLabel()
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.progress = ProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFixedWidth(220)
        self.progress.hide()
        self.cancel_button = PushButton()
        bind_text(self.cancel_button.setText, CONTEXT, "取消")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel_publish)
        self.submit_button = PrimaryPushButton()
        bind_text(self.submit_button.setText, CONTEXT, "投稿")
        self.submit_button.clicked.connect(self._start_publish)
        actions_layout.addWidget(self.status_label, 1)
        actions_layout.addWidget(self.progress)
        actions_layout.addWidget(self.cancel_button)
        actions_layout.addWidget(self.submit_button)
        outer.addWidget(actions)

        self._refresh_copyright_fields()
        self._refresh_title_counter()
        self._render_parts()
        self._render_cover()
        self._render_choices()
        return page

    def _build_manage_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        toolbar = QHBoxLayout()
        self.status_filter = ComboBox()
        for source, status in (("全部", ARCHIVE_STATUS_ALL), ("已通过", ARCHIVE_STATUS_PUBLISHED),
                               ("审核中", ARCHIVE_STATUS_IN_REVIEW), ("未通过", ARCHIVE_STATUS_REJECTED)):
            add_choice(self.status_filter, CONTEXT, source, userData=status)
        self.status_filter.currentIndexChanged.connect(lambda _index: self._load_archives(1))
        self.reload_archives_button = PushButton()
        bind_text(self.reload_archives_button.setText, CONTEXT, "刷新")
        self.reload_archives_button.clicked.connect(lambda: self._load_archives(self._archive_page))
        self.prev_page_button = PushButton()
        bind_text(self.prev_page_button.setText, CONTEXT, "上一页")
        self.prev_page_button.clicked.connect(lambda: self._load_archives(self._archive_page - 1))
        self.next_page_button = PushButton()
        bind_text(self.next_page_button.setText, CONTEXT, "下一页")
        self.next_page_button.clicked.connect(lambda: self._load_archives(self._archive_page + 1))
        self.page_label = QLabel()
        toolbar.addWidget(self.status_filter)
        toolbar.addWidget(self.reload_archives_button)
        toolbar.addStretch(1)
        toolbar.addWidget(self.prev_page_button)
        toolbar.addWidget(self.page_label)
        toolbar.addWidget(self.next_page_button)
        layout.addLayout(toolbar)

        self.archive_table = TableWidget()
        self.archive_table.setColumnCount(4)
        self.archive_table.verticalHeader().hide()
        self.archive_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.archive_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.archive_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.archive_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.archive_table.itemSelectionChanged.connect(self._refresh_archive_buttons)
        self.archive_table.itemDoubleClicked.connect(lambda _item: self._open_selected_archive())
        layout.addWidget(self.archive_table, 1)

        bottom = QHBoxLayout()
        self.archive_hint = QLabel()
        self.archive_hint.setWordWrap(True)
        self.open_archive_button = PushButton()
        bind_text(self.open_archive_button.setText, CONTEXT, "在浏览器中打开")
        self.open_archive_button.clicked.connect(self._open_selected_archive)
        self.edit_archive_button = PrimaryPushButton()
        bind_text(self.edit_archive_button.setText, CONTEXT, "修改稿件")
        self.edit_archive_button.clicked.connect(self._edit_selected_archive)
        bottom.addWidget(self.archive_hint, 1)
        bottom.addWidget(self.open_archive_button)
        bottom.addWidget(self.edit_archive_button)
        layout.addLayout(bottom)
        self._render_archive_rows()
        return page

    # -- background work -----------------------------------------------------

    def _session(self) -> CreatorSession:
        return CreatorSession.from_cookie_manager(self._host.bilibili_cookie_manager())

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

    def _load_metadata(self) -> None:
        if self._metadata_loading:
            return
        self._metadata_loading = True
        self._render_account()

        def runner(_log):
            api = CreatorApi(self._session())
            account = api.account()
            pre = api.archive_pre()
            try:
                sections = api.season_sections()
            except Exception:  # noqa: BLE001 - collections are optional
                sections = []
            return _Metadata(account, api.partitions(pre), sections, api.schedule_window(pre))

        def failed(message: str) -> None:
            self._metadata_loading = False
            self._metadata = None
            self._render_account(error=message)

        self._run(runner, self._on_metadata_loaded, failed)

    def _on_metadata_loaded(self, metadata: _Metadata) -> None:
        self._metadata_loading = False
        self._metadata = metadata
        self._render_account()
        self._render_choices()
        if not self._archives:
            self._load_archives(1)

    def _render_account(self, error: str = "") -> None:
        metadata = self._metadata
        if metadata is not None:
            self.account_label.setText(_t("已登录：{name}", name=metadata.account.name))
            self.login_button.hide()
        elif self._metadata_loading:
            self.account_label.setText(_t("正在读取 B 站账号…"))
            self.login_button.hide()
        else:
            self.account_label.setText(error or _t("未登录 B 站"))
            self.login_button.show()
        logged_in = metadata is not None
        self.submit_button.setEnabled(logged_in and not self.is_busy())
        self.reload_archives_button.setEnabled(logged_in)

    def _render_choices(self) -> None:
        metadata = self._metadata
        current_tid = self.partition_combo.currentData() or self._pending_tid
        self.partition_combo.clear()
        add_choice(self.partition_combo, CONTEXT, "请选择分区", userData=0)
        for partition in (metadata.partitions if metadata else []):
            self.partition_combo.addItem(f"{partition.parent_name} › {partition.name}", userData=partition.tid)
        self._select_data(self.partition_combo, current_tid)

        current_section = self.season_combo.currentData() or self._pending_section
        self.season_combo.clear()
        add_choice(self.season_combo, CONTEXT, "不加入合集", userData=0)
        for section in (metadata.sections if metadata else []):
            label = section.season_title if section.section_title in ("", "正片") else (
                f"{section.season_title} › {section.section_title}")
            self.season_combo.addItem(label, userData=section.section_id)
        self._select_data(self.season_combo, current_section)

        schedule = metadata.schedule if metadata else None
        if schedule is not None:
            self.schedule_edit.setMinimumDateTime(QDateTime.fromSecsSinceEpoch(schedule.earliest))
            self.schedule_edit.setMaximumDateTime(QDateTime.fromSecsSinceEpoch(schedule.latest))
            if not self.schedule_check.isChecked():
                self.schedule_edit.setDateTime(QDateTime.fromSecsSinceEpoch(schedule.earliest + 3600))

    @staticmethod
    def _select_data(combo: ComboBox, value: Any) -> None:
        for index in range(combo.count()):
            if combo.itemData(index) == value:
                combo.setCurrentIndex(index)
                return
        combo.setCurrentIndex(0)

    # -- parts ---------------------------------------------------------------

    def _render_parts(self) -> None:
        table = self.parts_table
        table.blockSignals(True)
        table.setHorizontalHeaderLabels([_t("分P标题"), _t("文件")])
        table.setRowCount(len(self._parts))
        for row, part in enumerate(self._parts):
            title = QTableWidgetItem(part.title)
            source = QTableWidgetItem(
                part.path.name if part.path is not None else _t("已上传（{name}）", name=part.existing.filename)
            )
            source.setFlags(source.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if part.path is not None:
                source.setToolTip(str(part.path))
            table.setItem(row, 0, title)
            table.setItem(row, 1, source)
        table.blockSignals(False)

    def _on_part_title_edited(self, item: QTableWidgetItem) -> None:
        if item.column() == 0 and 0 <= item.row() < len(self._parts):
            self._parts[item.row()].title = item.text().strip()[:TITLE_MAX_LENGTH]

    def _choose_videos(self) -> None:
        patterns = " ".join(f"*{ext}" for ext in sorted(VIDEO_EXTENSIONS))
        paths, _ = QFileDialog.getOpenFileNames(self, _t("选择视频"), "", f"{_t('视频文件')} ({patterns})")
        if paths:
            self.add_videos([Path(path) for path in paths])

    def _selected_part(self) -> int:
        rows = self.parts_table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _remove_part(self) -> None:
        row = self._selected_part()
        if 0 <= row < len(self._parts):
            del self._parts[row]
            self._render_parts()

    def _move_part(self, offset: int) -> None:
        row = self._selected_part()
        target = row + offset
        if 0 <= row < len(self._parts) and 0 <= target < len(self._parts):
            self._parts[row], self._parts[target] = self._parts[target], self._parts[row]
            self._render_parts()
            self.parts_table.selectRow(target)

    # -- cover ---------------------------------------------------------------

    def _render_cover(self) -> None:
        from krok_helper.theme_workbench import palette

        pal = palette()
        self.cover_preview.setStyleSheet(
            f"border: 1px dashed {pal.input_border}; border-radius: 6px; color: {pal.text_secondary};"
        )
        pixmap = QPixmap()
        if self._cover_preview_bytes and pixmap.loadFromData(self._cover_preview_bytes):
            self.cover_preview.setPixmap(pixmap.scaled(
                *COVER_PREVIEW_SIZE, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        elif self._cover_url:
            self.cover_preview.setText(_t("沿用现有封面"))
        else:
            self.cover_preview.setText(_t("未设置封面"))

    def _choose_cover(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, _t("选择封面"), "", f"{_t('图片')} (*.jpg *.jpeg *.png *.webp *.bmp)")
        if not path:
            return
        image = QImage(path)
        if image.isNull():
            show_fluent_error(self, _t("无法读取这张图片。"))
            return
        self._set_cover(_image_to_jpeg(image))

    def _grab_cover(self) -> None:
        video = next((part.path for part in self._parts if part.path is not None), None)
        if video is None:
            show_fluent_info(self, _t("请先添加一个本地视频。"))
            return
        seconds = self.grab_seconds.value()
        ffmpeg_dir = self._host.resolve_ffmpeg_dir()
        self.grab_cover_button.setEnabled(False)

        def done(image: bytes) -> None:
            self.grab_cover_button.setEnabled(True)
            self._set_cover(image)

        def failed(message: str) -> None:
            self.grab_cover_button.setEnabled(True)
            show_fluent_error(self, message)

        self._run(lambda _log: grab_video_frame(video, seconds, ffmpeg_dir), done, failed)

    # -- form ----------------------------------------------------------------

    def _refresh_title_counter(self) -> None:
        self.title_counter.setText(f"{len(self.title_edit.text())}/{TITLE_MAX_LENGTH}")

    def _refresh_copyright_fields(self) -> None:
        reprint = self.copyright_combo.currentData() == COPYRIGHT_REPRINT
        self.source_edit.setVisible(reprint)
        self.no_reprint_check.setEnabled(not reprint)

    def _load_recommended_tags(self) -> None:
        tid = int(self.partition_combo.currentData() or 0)
        title = self.title_edit.text().strip()
        if not tid or not title:
            show_fluent_info(self, _t("请先填写标题并选择分区。"))
            return
        desc = self.desc_edit.toPlainText()
        self.recommend_button.setEnabled(False)

        def done(tags: list[str]) -> None:
            self.recommend_button.setEnabled(True)
            self._render_recommended_tags(tags)

        def failed(message: str) -> None:
            self.recommend_button.setEnabled(True)
            show_fluent_error(self, message)

        self._run(lambda _log: CreatorApi(self._session()).recommend_tags(tid, title, desc=desc), done, failed)

    def _render_recommended_tags(self, tags: list[str]) -> None:
        while self.recommend_layout.count():
            widget = self.recommend_layout.takeAt(0)
            if widget is not None:
                widget.deleteLater()
        for tag in tags[:20]:
            button = TransparentPushButton(f"+ {tag}")
            button.clicked.connect(lambda _checked=False, tag=tag: self._add_tag(tag))
            self.recommend_layout.addWidget(button)

    def _add_tag(self, tag: str) -> None:
        tags = _split_tags(self.tags_edit.text())
        if tag not in tags:
            tags.append(tag)
        self.tags_edit.setText(", ".join(tags))

    def _build_plan(self) -> PublishPlan:
        draft = copy.deepcopy(self._editing) if self._editing is not None else ArchiveDraft(title="", tid=0)
        draft.title = self.title_edit.text().strip()
        draft.tid = int(self.partition_combo.currentData() or 0)
        draft.tags = _split_tags(self.tags_edit.text())
        draft.desc = self.desc_edit.toPlainText()
        draft.dynamic = self.dynamic_edit.text().strip()
        draft.copyright = int(self.copyright_combo.currentData() or COPYRIGHT_ORIGINAL)
        draft.source = self.source_edit.text().strip()
        draft.no_reprint = int(self.no_reprint_check.isChecked() and draft.copyright == COPYRIGHT_ORIGINAL)
        draft.lossless_music = int(self.lossless_check.isChecked())
        draft.is_only_self = int(self.only_self_check.isChecked())
        draft.dtime = self.schedule_edit.dateTime().toSecsSinceEpoch() if self.schedule_check.isChecked() else None
        if self._editing is None:
            draft.up_close_danmu = self.close_danmu_check.isChecked()
            draft.up_close_reply = self.close_reply_check.isChecked()
        if self._cover_url and not self._cover_image:
            draft.cover = self._cover_url
        return PublishPlan(
            draft=draft,
            parts=[copy.copy(part) for part in self._parts],
            cover_image=self._cover_image,
            season_section_id=int(self.season_combo.currentData() or 0) if self._editing is None else 0,
            schedule=self._metadata.schedule if self._metadata else None,
        )

    def _clear_form(self) -> None:
        self._editing = None
        self._editing_bvid = ""
        self._parts = []
        self.title_edit.clear()
        self.tags_edit.clear()
        self.desc_edit.clear()
        self.dynamic_edit.clear()
        self.source_edit.clear()
        self.copyright_combo.setCurrentIndex(0)
        self.partition_combo.setCurrentIndex(0)
        self.season_combo.setCurrentIndex(0)
        self.schedule_check.setChecked(False)
        for check in (self.lossless_check, self.only_self_check, self.close_danmu_check, self.close_reply_check):
            check.setChecked(False)
        self.no_reprint_check.setChecked(True)
        self._render_recommended_tags([])
        self._set_cover(b"")
        self._render_parts()
        self._apply_edit_mode()
        self.progress.setValue(0)
        self._set_status("")

    # -- publishing ----------------------------------------------------------

    def _set_status(self, source: str, **values) -> None:
        self._status_source = (source, values)
        self.status_label.setText(_t(source, **values) if source else "")

    def _start_publish(self) -> None:
        if self.is_busy():
            return
        plan = self._build_plan()
        try:
            check_plan(plan)
        except Exception as exc:  # noqa: BLE001 - shown to the user as is
            show_fluent_info(self, localized_processing_message(exc))
            return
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
        self.cancel_button.setEnabled(busy)
        self.submit_button.setEnabled(not busy and self._metadata is not None)
        for widget in (self.add_video_button, self.remove_video_button, self.part_up_button,
                       self.part_down_button, self.leave_edit_button, self.edit_archive_button):
            widget.setEnabled(not busy)
        self.parts_table.setEnabled(not busy)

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

    def _cancel_publish(self) -> None:
        self._cancel.set()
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
        self._load_archives(1)

    def _on_publish_failed(self, message: str) -> None:
        self._publish_task = None
        self._set_busy(False)
        self.progress.setValue(0)
        if self._cancel.is_set():
            self._set_status("已取消上传")
            return
        self._set_status("投稿失败")
        show_fluent_error(self, message)

    # -- archive management --------------------------------------------------

    def _switch_mode(self, key: str) -> None:
        self.stack.setCurrentWidget(self.compose_page if key == "compose" else self.manage_page)
        if key == "manage" and not self._archives and self._metadata is not None:
            self._load_archives(1)

    def _load_archives(self, page: int) -> None:
        if self._metadata is None:
            return
        page = max(1, page)
        status = self.status_filter.currentData() or ARCHIVE_STATUS_ALL
        self.reload_archives_button.setEnabled(False)

        def done(result: ArchivePage) -> None:
            self.reload_archives_button.setEnabled(True)
            self._archive_page = result.page
            self._archive_total = result.total
            self._archives = list(result.items)
            self._render_archive_rows()

        def failed(message: str) -> None:
            self.reload_archives_button.setEnabled(True)
            show_fluent_error(self, message)

        self._run(lambda _log: CreatorApi(self._session()).archives(status, page, ARCHIVE_PAGE_SIZE), done, failed)

    def _render_archive_rows(self) -> None:
        table = self.archive_table
        table.setHorizontalHeaderLabels([_t("标题"), _t("状态"), _t("发布时间"), "BV"])
        table.setRowCount(len(self._archives))
        mid = self._metadata.account.mid if self._metadata else 0
        for row, archive in enumerate(self._archives):
            title = archive.title if archive.editable_by(mid) else _t("{title}（合作）", title=archive.title)
            state = archive.state_desc
            if archive.reject_reason:
                state = f"{state}：{archive.reject_reason}"
            when = archive.dtime or archive.ptime
            cells = [title, state, time.strftime("%Y-%m-%d %H:%M", time.localtime(when)) if when else "", archive.bvid]
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                table.setItem(row, column, item)
        pages = max(1, -(-self._archive_total // ARCHIVE_PAGE_SIZE))
        self.page_label.setText(_t("第 {page}/{pages} 页，共 {total} 个", page=self._archive_page, pages=pages,
                                   total=self._archive_total))
        self.prev_page_button.setEnabled(self._archive_page > 1)
        self.next_page_button.setEnabled(self._archive_page < pages)
        self._refresh_archive_buttons()

    def _selected_archive(self) -> ArchiveSummary | None:
        rows = self.archive_table.selectionModel().selectedRows()
        if not rows or rows[0].row() >= len(self._archives):
            return None
        return self._archives[rows[0].row()]

    def _refresh_archive_buttons(self) -> None:
        archive = self._selected_archive()
        mid = self._metadata.account.mid if self._metadata else 0
        self.open_archive_button.setEnabled(archive is not None and bool(archive.bvid))
        editable = archive is not None and archive.editable_by(mid) and not self.is_busy()
        self.edit_archive_button.setEnabled(editable)
        if archive is not None and not archive.editable_by(mid):
            self.archive_hint.setText(_t("这是别人发起的联合投稿，只有发起人能修改。"))
        else:
            self.archive_hint.setText("")

    def _open_selected_archive(self) -> None:
        archive = self._selected_archive()
        if archive is not None and archive.bvid:
            webbrowser.open(f"https://www.bilibili.com/video/{archive.bvid}")

    def _edit_selected_archive(self) -> None:
        archive = self._selected_archive()
        if archive is None or self.is_busy():
            return
        bvid = archive.bvid
        self.edit_archive_button.setEnabled(False)

        def runner(_log):
            api = CreatorApi(self._session())
            draft = api.load_draft(bvid=bvid)
            cover = b""
            if draft.cover:
                try:
                    cover = api.session.request("GET", draft.cover, timeout=20).content
                except Exception:  # noqa: BLE001 - the preview is optional
                    cover = b""
            return draft, cover

        def done(result) -> None:
            self._refresh_archive_buttons()
            draft, cover = result
            if draft.staffs:
                show_fluent_info(self, _t("暂不支持在应用内修改联合投稿，请在 B 站创作中心网页修改。"))
                return
            self._enter_edit_mode(bvid, draft, cover)

        def failed(message: str) -> None:
            self._refresh_archive_buttons()
            show_fluent_error(self, message)

        self._run(runner, done, failed)

    def _enter_edit_mode(self, bvid: str, draft: ArchiveDraft, cover: bytes) -> None:
        self._clear_form()
        self._editing = draft
        self._editing_bvid = bvid
        self._parts = [PartSource(title=video.title, existing=video) for video in draft.videos]
        self.title_edit.setText(draft.title)
        self._pending_tid = draft.tid
        self._select_data(self.partition_combo, draft.tid)
        self.tags_edit.setText(", ".join(draft.tags))
        self.desc_edit.setPlainText(draft.desc)
        self.dynamic_edit.setText(draft.dynamic)
        self._select_data(self.copyright_combo, draft.copyright)
        self.source_edit.setText(draft.source)
        self.no_reprint_check.setChecked(bool(draft.no_reprint))
        self.lossless_check.setChecked(bool(draft.lossless_music))
        self.only_self_check.setChecked(bool(draft.is_only_self))
        if draft.dtime:
            self.schedule_check.setChecked(True)
            self.schedule_edit.setDateTime(QDateTime.fromSecsSinceEpoch(draft.dtime))
        # The existing cover is only previewed; unless replaced, its URL is sent back.
        self._cover_image = b""
        self._cover_preview_bytes = cover
        self._cover_url = draft.cover
        self._render_cover()
        self._render_parts()
        self._apply_edit_mode()
        self.mode_switch.setCurrentItem("compose")
        self.stack.setCurrentWidget(self.compose_page)

    def _set_cover(self, image: bytes) -> None:
        """A newly chosen cover; it replaces an edited archive's existing cover URL."""

        self._cover_image = image
        self._cover_preview_bytes = image
        if image or self._editing is None:
            self._cover_url = ""
        self._render_cover()

    def _leave_edit_mode(self) -> None:
        if self.is_busy():
            return
        self._clear_form()

    def _apply_edit_mode(self) -> None:
        editing = self._editing is not None
        self.edit_banner.setVisible(editing)
        if editing:
            bind_text(self.edit_banner_label.setText, CONTEXT, "正在修改稿件 {bvid}", bvid=self._editing_bvid)
            bind_text(self.submit_button.setText, CONTEXT, "保存修改")
        else:
            bind_text(self.submit_button.setText, CONTEXT, "投稿")
        # Their current state is not in the edit view; leave them untouched.
        self.close_danmu_check.setVisible(not editing)
        self.close_reply_check.setVisible(not editing)
        self.season_combo.setEnabled(not editing)
