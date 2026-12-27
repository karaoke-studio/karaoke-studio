from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Callable, Sequence

from krok_helper import ensure_sug_src_path

DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_DONOTROUND = 1

os.environ["QFLUENT_WIDGETS_NO_PROMOTION"] = "1"


def _schedule_hard_process_exit(delay_seconds: float = 2.0) -> None:
    """Guarantee updater handoff even if Qt or a worker prevents normal teardown."""

    timer = threading.Timer(delay_seconds, lambda: os._exit(0))
    timer.daemon = True
    timer.start()

from PyQt6.QtCore import (
    QEvent,
    QRect,
    QSize,
    QTimer,
    Qt,
)
from PyQt6.QtGui import QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QDoubleSpinBox,
    QLabel,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ComboBox as QComboBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    LineEdit as QLineEdit,
    PlainTextEdit as QPlainTextEdit,
    PushButton as QPushButton,
    ToolButton,
    TransparentToolButton,
)

from krok_helper.qfluent_compat import (
    apply_qfluent_menu_lifetime_patch,
    apply_qfluent_icon_cache,
    apply_qfluent_stylesheet_cache,
    apply_qfluent_popup_dwm_patch,
    apply_qfluent_tooltip_parent_patch,
    ask_fluent_confirm,
    show_fluent_error,
    show_fluent_info,
    show_fluent_warning,
)
from strange_uta_game.frontend.dialog_policy import install_frameless_native_sibling_guard
from krok_helper.alignment import AlignmentHandoffDialog
from krok_helper.alignment.page import AlignmentPage
from krok_helper.global_settings.page import SettingsDialogs, set_update_status
from krok_helper.bilibili_publish.page import BilibiliPublishPage
from krok_helper.hires.page import DropZoneCard, HiResPage
from krok_helper.lyrics_search.page import LyricsSearchPage, TimingLyrics
from krok_helper.localization import (
    LocalizedText, apply_language, language_options, localized_processing_message, normalize_language, tr,
)
from krok_helper.config import (
    APP_LOGO_PATH,
    APP_TITLE,
    APP_VERSION,
    APP_WINDOW_TITLE,
    WINDOW_HEIGHT,
    WINDOW_MIN_HEIGHT,
    WINDOW_MIN_WIDTH,
    WINDOW_WIDTH,
    normalize_ui_font_family,
)
from krok_helper.errors import ProcessingError
from krok_helper.ffmpeg import find_tool, probe_media
from krok_helper.pipeline import (
    DEFAULT_OFF_NAME_TEMPLATE,
    DEFAULT_ON_NAME_TEMPLATE,
    OUTPUT_NAME_MODE_FIXED,
    OUTPUT_NAME_MODE_TEMPLATE,
    OUTPUT_NAME_MODE_VIDEO_NAME,
    validate_output_name_template,
)
from krok_helper.settings import (
    AppSettings,
    consume_corruption_backup,
    get_settings_path,
    load_app_settings,
    migrate_strange_uta_game_settings,
    read_app_settings_namespace,
    read_timing_collection,
    save_app_settings,
    sync_baseline_field,
    settings_io_transaction,
    write_app_settings_namespace,
)
from krok_helper.background import BackgroundTask
from krok_helper.media_formats import (
    HIRES_AUDIO_EXTENSIONS,
    format_media_duration,
)
from krok_helper.sug_compat import (
    apply_sug_compat_patches, fit_embedded_editor_toolbar, fit_inline_values, may_have_timing_recovery,
    preserve_transport_on_language_change,
)
from krok_helper.workflow_bar import (
    WORKFLOW_STEPS,
    WorkflowStepper,
)
from krok_helper.workflow import (
    WORKFLOW_BILIBILI_PUBLISH,
    WORKFLOW_HIRES_MIX,
    WORKFLOW_LYRICS_SEARCH,
    WORKFLOW_LYRICS_TIMING,
    WORKFLOW_SUBTITLE_RENDER,
    WORKFLOW_VIDEO_DOWNLOAD,
    WORKFLOW_WAVEFORM_ALIGN,
)
from krok_helper.ui_motion import PageTransition
from krok_helper.ui_kit import (
    CardWidget,
    ElidedLabel,
    configure_korean_font_fallback,
    workbench_ui_fonts,
)
from krok_helper.updater import CheckResult, UpdateChecker, ensure_updater_settings
from krok_helper.updater.dialogs import WorkbenchUpdateDialog
from krok_helper.updater.progress_text import error_detail, localized_update_text
from krok_helper.updater.settings import UpdaterSettings
from krok_helper.video_download import VideoDownloadPage

apply_qfluent_stylesheet_cache()
apply_qfluent_icon_cache()
apply_qfluent_menu_lifetime_patch()
apply_qfluent_popup_dwm_patch()
apply_qfluent_tooltip_parent_patch()


def _shell_text(source: str, /, **values) -> LocalizedText:
    return LocalizedText("Shell", source, **values)


from krok_helper.subtitle_render.frontend.render_text import project_status_text as _subtitle_status_text
from krok_helper.project_folder import current_project_folder


def _with_project_folder_note(message: LocalizedText) -> LocalizedText:
    """重新开始的确认文字：有作品文件夹时补一句它也会被关闭。"""
    active = current_project_folder().active_dir()
    if active is None:
        return message
    note = _shell_text("作品文件夹「{name}」也会关闭，里面的文件不受影响。", name=active.name)
    return _shell_text("{message}\n\n{note}", message=message, note=note)


class KrokHelperSettingsBridge:
    """Bridge StrangeUtaGame config into krok-helper's settings namespace."""

    _EXTRA_FIELDS = {
        "dictionary": "lyrics_timing_dictionary",
        "singers": "lyrics_timing_singers",
        "network": "lyrics_timing_network_dictionary",
    }

    def __init__(self, app_settings: AppSettings, save_callback: Callable[[], object]) -> None:
        self._app_settings = app_settings
        self._save_callback = save_callback

    def load(self) -> dict:
        # A fresh parse of just this namespace; no full AppSettings, no extra copy.
        config = read_app_settings_namespace("lyrics_timing")
        self._fill_sparse_shortcut_defaults(config)
        self.inject_host_managed_settings(config)
        self._app_settings.lyrics_timing = config
        sync_baseline_field(self._app_settings, "lyrics_timing")
        return deepcopy(self._app_settings.lyrics_timing)

    def save(self, data: dict) -> None:
        config = deepcopy(data)
        self.inject_host_managed_settings(config)
        write_app_settings_namespace("lyrics_timing", config)
        self._app_settings.lyrics_timing = config
        # 宿主的整份写盘不该再把这一段当成"自己的改动"端出去。
        sync_baseline_field(self._app_settings, "lyrics_timing")

    def save_partial(self, changes: dict[str, object]) -> None:
        # SUG emits partial saves during construction. Avoid serializing the
        # entire host twice, and keep competing namespace writers atomic.
        with settings_io_transaction():
            original = read_app_settings_namespace("lyrics_timing")
            config = deepcopy(original)
            for path, value in changes.items():
                self._set_nested(config, path, value)
            self.inject_host_managed_settings(config)
            if config != original:
                write_app_settings_namespace("lyrics_timing", config)
        self._app_settings.lyrics_timing = deepcopy(config)
        sync_baseline_field(self._app_settings, "lyrics_timing")

    def load_extra(self, key: str, default):
        field_name = self._EXTRA_FIELDS.get(key)
        if field_name is None:
            return deepcopy(default)
        setattr(self._app_settings, field_name, read_timing_collection(field_name))
        sync_baseline_field(self._app_settings, field_name)
        return deepcopy(getattr(self._app_settings, field_name, default))

    def save_extra(self, key: str, data) -> None:
        field_name = self._EXTRA_FIELDS.get(key)
        if field_name is None:
            return
        snapshot = deepcopy(data)
        write_app_settings_namespace(field_name, snapshot)
        setattr(self._app_settings, field_name, snapshot)
        sync_baseline_field(self._app_settings, field_name)

    @staticmethod
    def _set_nested(target: dict, path: str, value: object) -> None:
        cursor = target
        keys = [key for key in str(path).split(".") if key]
        if not keys:
            return
        for key in keys[:-1]:
            child = cursor.get(key)
            if not isinstance(child, dict):
                child = {}
                cursor[key] = child
            cursor = child
        cursor[keys[-1]] = deepcopy(value)

    @staticmethod
    def _fill_sparse_shortcut_defaults(config: dict) -> None:
        """Preserve mode-specific empty bindings in migrated sparse settings."""
        shortcuts = config.setdefault("shortcuts", {})
        if not isinstance(shortcuts, dict):
            return
        edit_mode = shortcuts.setdefault("edit_mode", {})
        if not isinstance(edit_mode, dict):
            return
        # SUG <= 1.5.1 falls back a missing edit-mode value to the timing-mode
        # default (Backspace -> delete_timestamp).  An explicit empty binding
        # is semantically different from a missing value and must survive the
        # host's sparse settings migration.
        edit_mode.setdefault("delete_timestamp", "")

    def inject_host_managed_settings(self, config: dict) -> None:
        """Overlay settings owned by the workbench onto SUG's namespace.

        These values deliberately do not use the copy already stored below
        ``lyrics_timing``.  That copy may be stale during initial construction
        or after SUG saves an old settings snapshot.
        """
        ffmpeg_path = _resolve_sug_ffmpeg_path(self._app_settings.ffmpeg_dir)
        self._set_nested(config, "tools.ffmpeg_path", ffmpeg_path)
        self._set_nested(config, "ui.interface_font", self._app_settings.ui_font_family)

        proxy = UpdaterSettings.load(self._app_settings)
        self._set_nested(config, "updater.proxy.mode", proxy.proxy_mode)
        self._set_nested(config, "updater.proxy.manual_url", proxy.proxy_manual_url)


def _resolve_sug_ffmpeg_path(ffmpeg_dir_text: str) -> str:
    ffmpeg_dir = Path(ffmpeg_dir_text).expanduser() if ffmpeg_dir_text.strip() else None
    try:
        return find_tool("ffmpeg", ffmpeg_dir)
    except ProcessingError:
        if os.name == "nt":
            try:
                return find_tool("ffmpeg.exe", ffmpeg_dir)
            except ProcessingError:
                pass
    return "ffmpeg"


TASKBAR_LOGO_PATH = Path(__file__).resolve().parent / "assets" / "logo" / "logo2.png"


def load_app_icon(*, rounded: bool = False) -> QIcon | None:
    if not APP_LOGO_PATH.exists():
        return None
    if rounded:
        from PyQt6.QtCore import QRectF
        from PyQt6.QtGui import QBrush, QPainter, QPixmap

        source = QPixmap(str(APP_LOGO_PATH))
        if source.isNull():
            return None
        # 在原始分辨率上裁圆角，标题栏按各屏幕的缩放比例取图。
        icon = QPixmap(source.size())
        icon.fill(Qt.GlobalColor.transparent)
        radius = min(source.width(), source.height()) * 0.28
        with QPainter(icon) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(source))
            painter.drawRoundedRect(QRectF(icon.rect()), radius, radius)
        return QIcon(icon)
    icon = QIcon(str(APP_LOGO_PATH))
    return None if icon.isNull() else icon


def load_taskbar_icon() -> QIcon | None:
    if TASKBAR_LOGO_PATH.exists():
        icon = QIcon(str(TASKBAR_LOGO_PATH))
        if not icon.isNull():
            return icon
    return load_app_icon()


def _supports_native_fullscreen() -> bool:
    """只有 macOS 的 Cocoa 全屏是用户主动进入、也能从系统界面退出的全屏。"""
    return sys.platform == "darwin" and QApplication.platformName() == "cocoa"


def _valid_window_geometry(value: object) -> tuple[int, int, int, int] | None:
    """校验持久化的主窗口几何 ``[x, y, width, height]``，无效返回 ``None``。

    x / y 允许负值（显示器摆在主屏左侧/上方时坐标为负），宽高必须为正。
    """
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if any(isinstance(item, bool) or not isinstance(item, int) for item in value):
        return None
    x, y, width, height = value
    if width <= 0 or height <= 0:
        return None
    return x, y, width, height


class KrokHelperQtApp(QMainWindow):
    """工作台主窗口（外壳）。

    只负责壳的事：工作流步条与换页、主题、快捷键作用域、崩溃恢复、更新检查，
    以及把各页产物在步骤之间转交。

    四个页面都是独立对象（``align_page`` / ``lyrics_page`` / ``hires_page``
    与 ``_settings_dialogs``），本类同时实现它们各自的宿主契约 ——
    ``AlignmentHost`` / ``LyricsSearchHost`` / ``HiResHost`` / ``SettingsHost``，
    页面只能透过这些接口回头找外壳。
    """
    def __init__(
        self, startup_progress: Callable[[int, str], None] | None = None,
        *, defer_pages: bool = False, startup_settings: AppSettings | None = None,
    ) -> None:
        # Also cover direct construction by embedding hosts and GUI tests.
        # This must precede the window's native handle/title-bar creation.
        install_frameless_native_sibling_guard(QApplication.instance())
        super().__init__()
        configure_korean_font_fallback()
        # 启动进度回调（cli.run_gui 注入，驱动 splash 的「阶段 + 百分比」展示）。
        # 必须在任何里程碑上报之前就位。
        self._startup_progress = startup_progress
        self._defer_pages = defer_pages
        self._page_loader = None
        self._ai_timing_host = None
        self.settings = startup_settings if startup_settings is not None else load_app_settings()
        self.settings.ui_language = apply_language(self.settings.ui_language)
        workbench_ui_fonts().set_family(self.settings.ui_font_family)
        self._language_timer = QTimer(self)
        self._language_timer.setSingleShot(True)
        self._language_timer.timeout.connect(self._apply_pending_language)
        self._pending_language = self.settings.ui_language
        self._language_waiting_for: QDialog | None = None
        self._report_startup(32, "正在初始化工作台")
        # 取走「上次 load 是否检测到 settings.json 损坏」的状态。要在 super().__init__
        # 之后、`self.show()` 之前留住；真正弹窗在主窗口显示后再触发，避免和 splash
        # / 初始化对话框打架。
        self._settings_corruption_backup: Path | None = consume_corruption_backup()
        lyrics_timing_migrated = self.settings.lyrics_timing_migrated_v1
        if migrate_strange_uta_game_settings(self.settings) or (
            self.settings.lyrics_timing_migrated_v1 != lyrics_timing_migrated
        ):
            save_app_settings(self.settings)
        # 软件构造期间统一清一遍预览临时目录（音频合成整体预览 + 字幕视频
        # 代理缓存），不等用户用到对应功能才清；删不掉的文件下次启动再试。
        # 同时回收历史上散落在 %TEMP% 顶层的旧缓存目录（krok_merge_preview /
        # KaraokeStudioPreviewCache），全部收敛到 LinKLyrics 统一根下。
        self._report_startup(33, "正在清理预览临时文件")
        from krok_helper.app_paths import purge_legacy_temp_dirs
        from krok_helper.audio_processing.merge.page import purge_stale_preview_files
        from krok_helper.audio_processing.pitch.page import purge_stale_pitch_previews
        from krok_helper.subtitle_render.frontend.preview.preview_media import (
            purge_preview_cache,
        )

        purge_stale_preview_files()
        purge_stale_pitch_previews()
        purge_preview_cache()
        purge_legacy_temp_dirs()
        self._update_checker: UpdateChecker | None = None
        self._update_launch_worker = None
        self._update_progress_win = None
        self._force_quitting_for_update = False
        self._update_exit_prepared = False
        self.active_module = WORKFLOW_VIDEO_DOWNLOAD
        self._loading_settings_into_ui = True
        #: 设置是否已经灌进界面。为假时 :meth:`_save_all_settings` 只落盘不收集。
        self._settings_loaded = False

        self.output_name_mode_value = OUTPUT_NAME_MODE_FIXED
        self.on_name_template_value = DEFAULT_ON_NAME_TEMPLATE
        self.off_name_template_value = DEFAULT_OFF_NAME_TEMPLATE
        self.ffmpeg_dir_text = ""
        self._media_duration_cache: dict[Path, str] = {}
        self._restoring_from_maximized = False
        self._startup_geometry_applied = False
        # 最近一次窗口化（非最大化/全屏/最小化）几何 [x, y, width, height]。
        # 启动恢复后由 move/resize 事件实时维护，供退出最大化与下次启动复用。
        self._last_normal_geometry: list[int] = []
        # _track_normal_geometry 的采样是否已排队（QTimer.singleShot(0)）。
        # 同一批事件里 resize/move 反复来只排一次，settle 后统一落值。
        self._normal_geometry_capture_pending = False
        self._macos_fullscreen_transition = False
        self._macos_fullscreen_observers: list[object] = []
        self._settings_dialogs = SettingsDialogs(host=self, parent=self)

        # 主题：``apply_settings_theme`` 已在 ``cli.run_gui`` 启动期把
        # qfluentwidgets Theme + QApplication palette settle 到目标模式
        # （依据 ``settings.ui_theme``）。这里只需按当前 ``palette`` 同步
        # 品牌色 + QSS；运行时主题切换走 ``_on_theme_changed`` 回调。
        from krok_helper.theme_workbench import theme
        theme.changing.connect(self._prepare_theme)
        theme.changed.connect(self._on_theme_changed)

        self.setWindowTitle(APP_WINDOW_TITLE)
        app_icon = load_app_icon(rounded=True)
        if app_icon is not None:
            self.setWindowIcon(app_icon)
        self._title_bar = None
        if QApplication.platformName() == "windows":
            from krok_helper.workbench_titlebar import NativeDialogCaptions, WorkbenchTitleBar

            self._title_bar = WorkbenchTitleBar(self)
            NativeDialogCaptions(self)
            self.setMenuWidget(self._title_bar)
        self.resize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.setMinimumSize(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)

        self._apply_styles()
        # 作品文件夹要在各页构造前装好：页面在构造期就会读它、连它的 changed。
        from krok_helper.project_folder import install_project_folder

        self.project_folder = install_project_folder(
            self.settings, lambda: save_app_settings(self.settings)
        )
        self._build_ui()
        self._report_startup(95, "正在应用用户设置")
        self._load_settings_into_ui()
        self._report_startup(97, "正在绑定快捷键")
        self._bind_shortcuts()
        self._startup_progress = None

        QTimer.singleShot(800, self._check_lyrics_timing_crash_recovery)
        QTimer.singleShot(1200, self._check_subtitle_render_crash_recovery)
        QTimer.singleShot(1500, self._notify_settings_corruption_if_any)
        QTimer.singleShot(2500, self._check_for_workbench_update_on_startup)

    def _report_startup(self, percent: int, stage: str) -> None:
        """向启动 splash 上报进度；回调失败绝不阻塞工作台启动。"""

        callback = self._startup_progress
        if callback is None:
            return
        try:
            callback(percent, stage)
        except Exception:
            logging.getLogger(__name__).debug("报告启动进度失败", exc_info=True)


    # ── HiResHost 实现 ───────────────────────────────────────────
    # 这几个是「页面 → 外壳」的公开接口（见 krok_helper.hires.page.HiResHost）。
    # 其余还是 mixin 的页面仍直接用下划线私有方法，等它们各自对象化时一并收口。

    def track_background_task(self, task: BackgroundTask) -> BackgroundTask:
        task.finished.connect(task.deleteLater)
        return task

    # ── AlignmentHost 实现 ───────────────────────────────────────

    def set_panel_enabled(self, panel, enabled: bool) -> None:
        self._set_panel_enabled(panel, enabled)

    def build_media_info(self, path: Path | None, label: str) -> str:
        return self._build_media_info(path, label)

    def focused_widget_is_text_input(self) -> bool:
        return self._focused_widget_is_text_input()

    # ── SettingsHost 实现 ────────────────────────────────────────

    def sync_ffmpeg_labels(self) -> None:
        self._sync_ffmpeg_labels()

    def sync_lyrics_timing_host_paths(self) -> None:
        self._sync_lyrics_timing_host_paths()
        self._sync_ai_separation_timeout()

    def reload_lyrics_timing_settings(self) -> bool:
        return self._reload_lyrics_timing_settings()

    def start_workbench_update_check(
        self,
        *,
        manual: bool,
        updater_settings=None,
        status_label=None,
        trigger_button=None,
    ) -> None:
        self._start_workbench_update_check(
            manual=manual,
            updater_settings=updater_settings,
            status_label=status_label,
            trigger_button=trigger_button,
        )

    def build_alignment_settings_fragment(self, parent=None):
        """全局设置里「波形对齐」那一页的内容，向对齐页要。"""
        if getattr(self, "_page_loader", None) is not None and not hasattr(self, "align_page"):
            self._page_loader.ensure(WORKFLOW_WAVEFORM_ALIGN)
        return self.align_page.build_settings_fragment(parent)

    def collect_page_settings(self) -> None:
        """写盘前把各页当前的设置收进 settings —— 收谁归外壳管。"""
        for page in self._workflow_pages():
            page.collect_settings()

    # ── LyricsSearchHost 实现 ────────────────────────────────────

    def install_single_click_combo_behavior(self, combo) -> None:
        self._install_single_click_combo_behavior(combo)

    def import_current_lyrics_to_timing(self) -> None:
        self._import_current_lyrics_to_timing()

    def resolve_ffmpeg_dir(self) -> Path | None:
        return self._resolve_ffmpeg_dir()

    def resolve_output_name_mode(self) -> str:
        return self._resolve_output_name_mode()

    def resolve_output_name_templates(self, *, require_valid: bool = False) -> tuple[str, str]:
        return self._resolve_output_name_templates(require_valid=require_valid)

    def notify_handoff(self, title: str, content: str) -> None:
        self._notify_handoff(title, content)

    def open_settings_window(self, context: str) -> None:
        self._settings_dialogs.open_page_settings(context)

    # ── 工作流转交入口（WorkflowHost）：素材落在 Hi-Res 页 ──────────

    def _hires_destination(self):
        loader = getattr(self, "_page_loader", None)
        if loader is not None:
            loader.ensure(WORKFLOW_HIRES_MIX)
        return self.hires_page

    def set_video_path(
        self,
        path: Path,
        *,
        pre_roll_ms: int | None = None,
        post_roll_ms: int | None = None,
        pre_roll_audio_path: str | None = None,
        post_roll_audio_path: str | None = None,
    ) -> None:
        KrokHelperQtApp._hires_destination(self).set_video_path(
            path,
            pre_roll_ms=pre_roll_ms,
            post_roll_ms=post_roll_ms,
            pre_roll_audio_path=pre_roll_audio_path,
            post_roll_audio_path=post_roll_audio_path,
        )

    def set_on_vocal_path(self, path: Path) -> None:
        KrokHelperQtApp._hires_destination(self).set_on_vocal_path(path)

    def set_off_vocal_path(self, path: Path) -> None:
        KrokHelperQtApp._hires_destination(self).set_off_vocal_path(path)

    def add_off_vocal_paths(self, paths: Sequence[Path]) -> list[Path]:
        return KrokHelperQtApp._hires_destination(self).add_off_vocal_paths(paths)

    def accept_separated_accompaniment(self, paths: Sequence[Path]) -> list[Path]:
        return KrokHelperQtApp._hires_destination(self).accept_separated_accompaniment(paths)

    def accept_source_as_on_vocal(self, path: Path) -> bool:
        return KrokHelperQtApp._hires_destination(self).accept_source_as_on_vocal(path)

    # ── 工作流转交入口：素材落在字幕渲染页 ──────────────────────

    def when_subtitle_ready(self, action: Callable[[], None]) -> None:
        if self._page_loader is not None and WORKFLOW_SUBTITLE_RENDER not in self.module_pages:
            self._page_loader.request(WORKFLOW_SUBTITLE_RENDER, action)
        else:
            action()

    def set_subtitle_background_video(self, path: Path) -> bool:
        """把视频放进第 5 步字幕渲染的背景素材；返回是否真的放进去了。

        对齐页的转交入口。渲染页拒收（ffprobe 读不出、没有视频流）时它自己
        会弹提示，这里只把结果如实回给调用方，免得转交提示瞎报「已放入」。
        """
        loader = getattr(self, "_page_loader", None)
        if loader is not None:
            loader.ensure(WORKFLOW_SUBTITLE_RENDER)
        render_page = getattr(self, "subtitle_render_page", None)
        load_video = getattr(render_page, "load_video", None)
        if not callable(load_video):
            return False
        try:
            return load_video(Path(path)) is not None
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).exception("交接背景视频给字幕渲染失败")
            return False

    def _workflow_pages(self) -> list:
        """已经建好的工作流页面。

        外壳跟页面打交道就走这一条（重绘、收设置、查后台任务），不再按方法名
        去 ``getattr`` —— 名字对不上时那种写法是静默空转，出过事。
        """
        pages = []
        for name in ("align_page", "lyrics_page", "hires_page", "publish_page"):
            page = getattr(self, name, None)
            if page is not None:
                pages.append(page)
        return pages

    def _running_background_tasks(self) -> list[BackgroundTask]:
        tasks: list[BackgroundTask] = []
        # 每个页面自己持有后台任务，关窗前挨个问。
        tasks_by_page = (page.running_tasks() for page in self._workflow_pages())
        for running in tasks_by_page:
            tasks.extend(running)
        return tasks

    def _active_update_task_labels(self, *, include_publish: bool = True) -> list[str]:
        """Updates must wait for publishing, but restarting steps 1–6 can run alongside it."""

        labels: list[str] = []
        settings_dialogs = getattr(self, "_settings_dialogs", None)
        if settings_dialogs is not None and settings_dialogs.media_tools_busy():
            labels.append(_shell_text("FFmpeg 安装或检测中"))
        for fallback_label, attr_name in (
            ("波形对齐－后台任务运行中", "align_page"),
            ("歌词检索－后台任务运行中", "lyrics_page"),
            ("Hi-Res 混流－后台任务运行中", "hires_page"),
            ("B 站投稿－上传中", "publish_page"),
            ("视频下载", "video_download_page"),
            ("音频分离", "audio_separation_page"),
            ("音频合成", "audio_merge_page"),
            ("升降调", "audio_pitch_page"),
            ("字幕视频生成", "subtitle_render_page"),
        ):
            if attr_name == "publish_page" and not include_publish:
                continue
            page = getattr(self, attr_name, None)
            blocking_labels = getattr(page, "update_blocking_labels", None) if page is not None else None
            if callable(blocking_labels):
                try:
                    labels.extend(blocking_labels())
                    continue
                except Exception:
                    logging.getLogger(__name__).warning(
                        "读取%s具体任务状态失败", fallback_label, exc_info=True
                    )
            is_busy = getattr(page, "is_busy", None) if page is not None else None
            if callable(is_busy):
                try:
                    if is_busy():
                        labels.append(_shell_text(fallback_label))
                except Exception:
                    logging.getLogger(__name__).warning(
                        "检查%s任务状态失败", fallback_label, exc_info=True
                    )

        timing_page = getattr(self, "lyrics_timing_page", None)
        editor = getattr(timing_page, "editorInterface", None)
        ai_dialog = getattr(editor, "_ai_timing_dialog", None)
        ai_thread = getattr(ai_dialog, "_thread", None)
        try:
            if ai_dialog is not None and (
                bool(getattr(ai_dialog, "_busy", False))
                or (ai_thread is not None and ai_thread.isRunning())
            ):
                labels.append(_shell_text("歌词打轴－AI 打轴中"))
        except (AttributeError, RuntimeError):
            pass

        store = getattr(timing_page, "_store", None)
        for thread_name in ("_save_thread", "_bg_save_thread"):
            thread = getattr(store, thread_name, None)
            try:
                if thread is not None and thread.isRunning():
                    labels.append(_shell_text("歌词打轴－项目保存中"))
                    break
            except RuntimeError:
                pass
        return list(dict.fromkeys(labels))

    def nativeEvent(self, event_type, message):  # noqa: N802
        bar = getattr(self, "_title_bar", None)
        return bar.native_event(message) if bar is not None else (False, 0)

    def showEvent(self, event) -> None:  # noqa: N802
        self._sync_titlebar()
        self._install_macos_fullscreen_observers()
        if not self._startup_geometry_applied:
            self._startup_geometry_applied = True
            QTimer.singleShot(0, self._apply_startup_window_geometry)
            if self._page_loader is not None:
                self._page_loader.start()
        super().showEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        # 工作台切换明暗和系统更新配色都会刷新窗口调色板。
        if event.type() == QEvent.Type.PaletteChange:
            self._sync_titlebar()
        # Cocoa restores native geometry; forcing it here also undoes live resizing.
        if event.type() == QEvent.Type.WindowStateChange and not (
            sys.platform == "darwin" and QApplication.platformName() == "cocoa"
        ):
            if self._title_bar is not None:
                self._title_bar.update_state()
            old_state = event.oldState() if hasattr(event, "oldState") else Qt.WindowState.WindowNoState
            current_state = self.windowState()
            was_large = bool(
                old_state & (Qt.WindowState.WindowMaximized | Qt.WindowState.WindowFullScreen)
            )
            is_large = bool(
                current_state & (Qt.WindowState.WindowMaximized | Qt.WindowState.WindowFullScreen)
            )
            if was_large and not is_large and not self._restoring_from_maximized:
                self._restoring_from_maximized = True
                QTimer.singleShot(0, self._restore_windowed_geometry_centered)
        super().changeEvent(event)

    def _install_macos_fullscreen_observers(self) -> None:
        if (
            sys.platform != "darwin"
            or QApplication.platformName() != "cocoa"
            or self._macos_fullscreen_observers
        ):
            return
        observers = self._macos_fullscreen_observers
        try:
            from ctypes import c_void_p
            import AppKit
            import objc

            native_window = objc.objc_object(c_void_p=c_void_p(int(self.winId()))).window()
            if native_window is None:
                raise RuntimeError("主窗口尚未创建 NSWindow")
            center = AppKit.NSNotificationCenter.defaultCenter()

            def remove_observers(*_args) -> None:
                for observer in observers:
                    center.removeObserver_(observer)
                observers.clear()

            for name, callback in (
                (AppKit.NSWindowWillEnterFullScreenNotification, self._begin_macos_fullscreen_transition),
                (AppKit.NSWindowWillExitFullScreenNotification, self._begin_macos_fullscreen_transition),
                (AppKit.NSWindowDidEnterFullScreenNotification, self._end_macos_fullscreen_transition),
                (AppKit.NSWindowDidExitFullScreenNotification, self._end_macos_fullscreen_transition),
            ):
                observers.append(center.addObserverForName_object_queue_usingBlock_(
                    name, native_window, None, callback
                ))
            self.destroyed.connect(remove_observers)
        except Exception:
            if observers:
                remove_observers()
            logging.getLogger(__name__).exception("无法监听 macOS 全屏状态")

    def _begin_macos_fullscreen_transition(self, _notification) -> None:
        self._commit_normal_geometry()
        self._macos_fullscreen_transition = True

    def _end_macos_fullscreen_transition(self, _notification) -> None:
        # Qt receives the same native notification; sample after its state update.
        QTimer.singleShot(0, self._finish_macos_fullscreen_transition)

    def _finish_macos_fullscreen_transition(self) -> None:
        self._macos_fullscreen_transition = False
        self._track_normal_geometry()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._track_normal_geometry()
        page = getattr(self, "lyrics_page", None)
        if page is not None:
            page.refresh_layout_direction()

    def moveEvent(self, event) -> None:  # noqa: N802
        super().moveEvent(event)
        self._track_normal_geometry()

    def _track_normal_geometry(self) -> None:
        """窗口化状态下实时记住当前几何，供退出最大化与下次启动恢复。

        Windows 上进入最大化/全屏时，带全屏矩形的 resize/move 事件会**先于**
        WindowStateChange 送达（2026-11 真机探针实测：PostMessage SC_MAXIMIZE
        后事件顺序是 resize → move → changeEvent）。若在这里同步采样，
        ``windowState()`` 还没翻转，最大化的全屏矩形会被当成窗口化几何记进
        ``_last_normal_geometry``，之后每次退出最大化都恢复成满屏大小并随
        设置持久化 —— 表现为「最大化再还原，窗口越还原越大」。因此采样不
        在事件当场落值，而是排一个 ``QTimer.singleShot(0)`` 延后到本批原生
        事件 settle 之后（与 changeEvent 排恢复走同一套时序），由
        :meth:`_commit_normal_geometry` 按落值时刻重判守卫条件。

        最大化/全屏/最小化期间的 move/resize 反映的是系统摆放，不是用户的
        窗口化几何，一律跳过；``_restoring_from_maximized`` 期间（我们正在
        显式恢复几何）也跳过，避免中间态覆盖要恢复的目标矩形 —— 恢复方法
        自己负责在落位后更新 ``_last_normal_geometry``。
        """
        if not getattr(self, "_startup_geometry_applied", False):
            return
        if self._restoring_from_maximized or self._macos_fullscreen_transition:
            return
        if not self._normal_geometry_capture_pending:
            self._normal_geometry_capture_pending = True
            QTimer.singleShot(0, self._commit_normal_geometry)

    def _commit_normal_geometry(self) -> None:
        """settle 之后的几何采样：守卫条件在落值时刻重判一遍。

        排队期间窗口可能已被同一批事件带进最大化/全屏/最小化（这正是当年
        同步采样出错的原因），或恢复流程已接管几何；此时一律不落值。
        """
        self._normal_geometry_capture_pending = False
        if not getattr(self, "_startup_geometry_applied", False):
            return
        if self._restoring_from_maximized or self._macos_fullscreen_transition:
            return
        state = self.windowState()
        if state & (
            Qt.WindowState.WindowMaximized
            | Qt.WindowState.WindowFullScreen
            | Qt.WindowState.WindowMinimized
        ):
            return
        geo = self.geometry()
        if geo.isValid() and geo.width() > 0 and geo.height() > 0:
            self._last_normal_geometry = [geo.x(), geo.y(), geo.width(), geo.height()]

    def _apply_startup_window_geometry(self) -> None:
        """首帧显示后应用窗口几何：优先恢复上次记住的，否则默认尺寸居中。"""
        if self._apply_window_geometry_from_settings():
            return
        self._restore_windowed_geometry_centered()

    def _apply_window_geometry_from_settings(self) -> bool:
        """按持久化设置恢复主窗口几何与最大化/全屏状态。

        Returns:
            True 表示几何恢复成功；False（无记录/记录脱屏）时调用方回落默认居中。
        """
        geo = _valid_window_geometry(getattr(self.settings, "window_geometry", None))
        if geo is None:
            return False
        clamped = self._clamp_geometry_to_screen(*geo)
        if clamped is None:
            return False
        x, y, width, height = clamped
        self.setGeometry(x, y, width, height)
        self._last_normal_geometry = [x, y, width, height]
        state = self.windowState()
        # 只有 macOS 有真正的全屏。其他平台记下的全屏是 Qt 自行标记的
        # （见 workbench_titlebar.is_expanded），旧版本还会因此藏起标题栏，
        # 恢复它会让用户每次启动都卡在退不出的全屏里。
        if self.settings.window_fullscreen and _supports_native_fullscreen():
            state |= Qt.WindowState.WindowFullScreen
        if self.settings.window_maximized:
            state |= Qt.WindowState.WindowMaximized
        if state != self.windowState():
            # 先摆好窗口化几何再进入最大化/全屏：Qt 会把上面的矩形记作
            # normalGeometry，用户退出最大化时回到它而不是默认尺寸。
            self.setWindowState(state)
        return True

    def _clamp_geometry_to_screen(
        self, x: int, y: int, width: int, height: int
    ) -> tuple[int, int, int, int] | None:
        """把窗口几何夹进重叠面积最大的屏幕可用区，返回修正后的矩形。

        显示器布局可能在两次启动之间变化（拔掉副屏、改缩放），完全脱屏的
        记录返回 ``None``，由调用方回落默认居中。位置夹取保证至少留出可抓
        拖的标题区，不会出现"窗口挂在屏幕边缘外拖不回来"。
        """
        screens = [screen for screen in QApplication.screens() if screen is not None]
        if not screens:
            primary = QApplication.primaryScreen()
            screens = [primary] if primary is not None else []
        if not screens:
            return None
        rect = QRect(x, y, width, height)
        best = None
        best_area = 0
        for candidate in screens:
            available = candidate.availableGeometry()
            overlap = available.intersected(rect)
            area = max(0, overlap.width()) * max(0, overlap.height())
            if area > best_area:
                best = available
                best_area = area
        if best is None or best_area <= 0 or best.width() <= 0 or best.height() <= 0:
            return None

        min_width = min(WINDOW_MIN_WIDTH, best.width())
        min_height = min(WINDOW_MIN_HEIGHT, best.height())
        if min_width <= 0 or min_height <= 0:
            return None
        self.setMinimumSize(min_width, min_height)
        width = max(min_width, min(width, best.width()))
        height = max(min_height, min(height, best.height()))
        x = min(max(x, best.x() - width + 96), best.x() + best.width() - 96)
        y = min(max(y, best.y()), best.y() + best.height() - 32)
        return x, y, width, height

    def _restore_windowed_geometry_centered(self) -> None:
        """回到窗口化几何：有记住的矩形就恢复它，否则按默认尺寸居中。

        非 Cocoa 平台退出最大化/全屏也走这里（见 :meth:`changeEvent`）。落点必须由我们
        显式 ``setGeometry`` 而不是信 Qt 自己恢复 —— 后者曾出现恢复后窗口
        落到屏幕右侧的问题（c2a8fe85）。两条路都会重新夹一遍当前屏幕
        可用区，会话中显示器布局同样可能变化。
        """
        try:
            remembered = _valid_window_geometry(self._last_normal_geometry)
            if remembered is not None:
                clamped = self._clamp_geometry_to_screen(*remembered)
                if clamped is not None:
                    x, y, width, height = clamped
                    self.setGeometry(x, y, width, height)
                    self._last_normal_geometry = [x, y, width, height]
                    return
            self._restore_default_windowed_geometry_centered()
        finally:
            self._restoring_from_maximized = False

    def _restore_default_windowed_geometry_centered(self) -> None:
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        safe_rect = available.adjusted(48, 72, -48, -88)
        if safe_rect.width() <= 0 or safe_rect.height() <= 0:
            safe_rect = available.adjusted(24, 24, -24, -48)

        min_width = min(WINDOW_MIN_WIDTH, safe_rect.width())
        min_height = min(WINDOW_MIN_HEIGHT, safe_rect.height())
        if min_width > 0 and min_height > 0:
            self.setMinimumSize(min_width, min_height)

        target_width = min(
            WINDOW_WIDTH,
            safe_rect.width(),
        )
        target_height = min(
            WINDOW_HEIGHT,
            safe_rect.height(),
        )
        target_width = max(min_width, target_width)
        target_height = max(min_height, target_height)
        left = safe_rect.x() + max(0, (safe_rect.width() - target_width) // 2)
        top = safe_rect.y() + max(0, (safe_rect.height() - target_height) // 2)
        self.setGeometry(left, top, target_width, target_height)
        self._last_normal_geometry = [left, top, target_width, target_height]

    def _sync_titlebar(self) -> None:
        from krok_helper.theme_workbench import sync_shell_titlebar

        if getattr(self, "_title_bar", None) is not None:
            self._title_bar.sync_contrast()
        sync_shell_titlebar(self)

    def _prepare_theme(self) -> None:
        """在 Fluent 刷新之前同步外壳选择器和局部配色。"""
        from krok_helper.theme_workbench import theme

        self.setProperty("workbenchDark", theme.is_dark)

    def _on_theme_changed(self) -> None:
        from krok_helper.theme_workbench import schedule_theme_refresh
        schedule_theme_refresh(self, self._apply_theme_refresh)

    def _apply_theme_refresh(self) -> None:
        try:
            from krok_helper.theme_workbench import refresh_page_when_visible

            for page in self._workflow_pages():
                refresh_page_when_visible(page)
        except Exception:
            logging.getLogger(__name__).warning("主题切换刷新失败", exc_info=True)

    def _apply_styles(self) -> None:
        from krok_helper.theme_workbench import build_shell_qss, install_shell_palette, theme
        install_shell_palette()
        self.setProperty("workbenchDark", theme.is_dark)
        self.setStyleSheet(build_shell_qss())

    def _build_ui(self) -> None:
        self._report_startup(34, "正在构建工作台框架")
        central = QWidget()
        central.setObjectName("AppRoot")
        shell = QVBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(12)

        self.workflow_stepper = WorkflowStepper(WORKFLOW_STEPS, self)
        self.workflow_stepper.stepClicked.connect(self._handle_workflow_step_clicked)
        self.workflow_stepper.setStepVisible(
            WORKFLOW_BILIBILI_PUBLISH, bool(self.settings.show_bilibili_publish)
        )

        self.workflow_bar = CardWidget(radius=10, padding=(12, 8, 12, 8), spacing=0)
        self.workflow_bar.setObjectName("WorkflowBar")
        self.workflow_bar.setFixedHeight(80)
        self._workflow_bar_layout = self.workflow_bar.createHBoxLayout()
        self._workflow_bar_layout.setContentsMargins(10, 8, 10, 8)
        self._workflow_bar_layout.setSpacing(10)
        self._workflow_bar_layout.addWidget(self.workflow_stepper, 1)

        from krok_helper.project_folder_ui import ProjectFolderChip

        self.project_folder_chip = ProjectFolderChip(self.workflow_bar)
        self._workflow_bar_layout.addWidget(self.project_folder_chip, 0, Qt.AlignmentFlag.AlignVCenter)

        self.workflow_reset_button = TransparentToolButton(FIF.ROTATE)
        self.workflow_reset_button.setObjectName("WorkflowResetButton")
        self.workflow_reset_button.setFixedSize(48, 48)
        self.workflow_reset_button.setIconSize(QSize(18, 18))
        self.workflow_reset_button.clicked.connect(self._reset_workflow)
        self._workflow_bar_layout.addWidget(self.workflow_reset_button, 0, Qt.AlignmentFlag.AlignVCenter)

        # 折叠/展开按钮：紧凑模式 ↔ 完整模式的开关，状态持久化到 settings.workflow_compact
        self.workflow_compact_button = TransparentToolButton(FIF.UP)
        self.workflow_compact_button.setObjectName("WorkflowCompactButton")
        self.workflow_compact_button.setFixedSize(48, 48)
        self.workflow_compact_button.setIconSize(QSize(16, 16))
        self.workflow_compact_button.clicked.connect(self._toggle_workflow_compact)
        self._workflow_bar_layout.addWidget(self.workflow_compact_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.language_button = ToolButton(FIF.LANGUAGE)
        self.language_button.setObjectName("InterfaceLanguageButton")
        self.language_button.setFixedSize(48, 48)
        self.language_button.clicked.connect(self._open_language_menu)
        self._workflow_bar_layout.addWidget(self.language_button, 0, Qt.AlignmentFlag.AlignVCenter)
        # 界面语言统一在全局设置中切换，隐藏右上角快捷按钮。
        self.language_button.hide()

        from krok_helper.theme_workbench import style_settings_button

        self.global_settings_button = TransparentToolButton(FIF.SETTING)
        self.global_settings_button.setObjectName("GlobalSettingsButton")
        style_settings_button(self.global_settings_button)
        self._refresh_workflow_tool_labels()
        self.global_settings_button.setFixedSize(48, 48)
        self.global_settings_button.setIconSize(QSize(20, 20))
        self.global_settings_button.clicked.connect(self._settings_dialogs.open_global_settings)
        self._workflow_bar_layout.addWidget(self.global_settings_button, 0, Qt.AlignmentFlag.AlignVCenter)

        workflow_bar_container = QWidget()
        workflow_bar_shell = QVBoxLayout(workflow_bar_container)
        workflow_bar_shell.setContentsMargins(24, 0 if self._title_bar else 8, 24, 0)
        workflow_bar_shell.setSpacing(0)
        workflow_bar_shell.addWidget(self.workflow_bar)

        self.page_stack = QStackedWidget()
        self.page_stack.setObjectName("PageStack")
        self.page_stack.installEventFilter(self)
        page_stack_container = QWidget()
        self._page_stack_container_layout = QVBoxLayout(page_stack_container)
        self._page_stack_normal_margins = (24, 0, 24, 16)
        self._page_stack_flush_margins = (0, 0, 0, 16)
        self._page_stack_container_layout.setContentsMargins(*self._page_stack_normal_margins)
        self._page_stack_container_layout.setSpacing(0)
        self._page_stack_container_layout.addWidget(self.page_stack)
        self._page_transition = PageTransition(self.page_stack)

        # Attach the empty shell before any page exists. Building ~4k widgets under
        # an orphan page stack and reparenting them into the styled main window
        # afterwards re-polishes the whole tree (about 1.3s of startup).
        shell.addWidget(workflow_bar_container)
        shell.addWidget(page_stack_container, 1)
        self.setCentralWidget(central)

        self._report_startup(38, "正在加载视频下载模块")
        self.video_download_page = VideoDownloadPage(self.settings, self._save_all_settings, self)
        self.module_pages = {WORKFLOW_VIDEO_DOWNLOAD: self.video_download_page}
        self.page_stack.addWidget(self.video_download_page)
        self.lyrics_timing_settings_bridge = KrokHelperSettingsBridge(self.settings, self._save_all_settings)
        # Other pages can query SUG settings (e.g. compensation) before the editor exists.
        from strange_uta_game.frontend.settings.app_settings import AppSettings as TimingSettings

        TimingSettings.set_default_provider(self.lyrics_timing_settings_bridge)
        # 第 7 步隐藏时不随第 1 步换号去重载账号、重启上传；记下来，重新显示时再补。
        self._publish_account_change_pending = False
        self.video_download_page.bilibiliAccountChanged.connect(self._forward_download_account_change)
        self._sync_lyrics_timing_host_paths()
        if self._defer_pages:
            from krok_helper.workflow_loading import WorkflowLoader
            from qfluentwidgets import IndeterminateProgressBar

            self._register_fonts()
            self._loading_bar = IndeterminateProgressBar(self.page_stack, start=False)
            self._loading_bar.hide()
            self._loading_bar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self._page_loader = WorkflowLoader(self, {
                WORKFLOW_LYRICS_SEARCH: self._build_lyrics_page,
                WORKFLOW_HIRES_MIX: self._build_hires_page,
                WORKFLOW_WAVEFORM_ALIGN: self._build_audio_page,
                WORKFLOW_LYRICS_TIMING: self._build_timing_page,
                WORKFLOW_SUBTITLE_RENDER: self._build_subtitle_page,
                WORKFLOW_BILIBILI_PUBLISH: self._build_publish_page,
            })
        else:
            # Embedders expect every page to be available before __init__ returns.
            for build in (self._build_audio_page, self._build_lyrics_page, self._build_timing_page):
                for _ in build():
                    pass
            self._register_fonts()
            for build in (self._build_subtitle_page, self._build_hires_page, self._build_publish_page):
                for _ in build():
                    pass
            self._report_startup(92, "正在组装工作流页面")

        self.statusBar().hide()
        self._apply_workflow_compact(bool(self.settings.workflow_compact))
        self._show_module(WORKFLOW_VIDEO_DOWNLOAD)

    def _install_page(self, module_id, page):
        # Preserve workflow order even when the pages finish out of order.
        index = 0
        for step in WORKFLOW_STEPS:
            if step.module_id == module_id:
                break
            index += step.module_id in self.module_pages
        self.page_stack.insertWidget(index, page)
        self.module_pages[module_id] = page

    def _indicate_loading(self, module):
        bar = self._loading_bar
        self.workflow_reset_button.setEnabled(not self._page_loader.pending)
        # A background handoff (e.g. alignment → subtitle + Hi-Res) must
        # not select a different step, even temporarily.
        self.workflow_stepper.setCurrentModule(self._page_loader.target or self.active_module)
        if not module:
            bar.stop()
            bar.hide()
            return
        self._page_transition.stop()
        bar.resize(self.page_stack.width(), bar.height())
        bar.raise_()
        bar.show()
        bar.start()

    def _page_load_error(self, error):
        show_fluent_error(self, localized_processing_message(error))

    def _can_prewarm(self, module, idle_seconds):
        if not self.isVisible() or self._page_transition.isVisible():
            return False
        # Avoid competing with playback, waveform editing and rendering.
        if self.active_module == WORKFLOW_WAVEFORM_ALIGN:
            if idle_seconds < 2 or self.audio_merge_page.playback_active():
                return False
            if self.audio_pitch_page.playback_active():
                return False
            if self.align_page.preview_active() or self.audio_separation_page.is_busy():
                return False
        elif self.active_module == WORKFLOW_LYRICS_TIMING:
            service = getattr(self.lyrics_timing_page, "_timing_service", None)
            if idle_seconds < 2 or (service is not None and service.is_playing()):
                return False
            if module == WORKFLOW_LYRICS_TIMING:
                return True
        elif self.active_module == WORKFLOW_SUBTITLE_RENDER:
            return (module == WORKFLOW_SUBTITLE_RENDER and idle_seconds >= 1.2
                    and self.subtitle_render_page.can_prepare_optional_controls())
        elif self.active_module == WORKFLOW_BILIBILI_PUBLISH:
            return False
        # Give users time to start working with the page they just chose.
        # The download screen can still warm the rest of the workflow.
        if self.active_module != WORKFLOW_VIDEO_DOWNLOAD:
            return idle_seconds >= 8
        return idle_seconds >= (3.5 if module == WORKFLOW_LYRICS_TIMING else 1.2)

    def _build_lyrics_page(self):
        self._report_startup(50, "正在加载歌词检索模块")
        yield
        self.lyrics_page = LyricsSearchPage(host=self, parent=self.page_stack)
        if self._settings_loaded:
            self.lyrics_page.restore_preferences()
        self._install_page(WORKFLOW_LYRICS_SEARCH, self.lyrics_page)

    def _prepare_page(self, page):
        """Publish only complete widgets, even when shutdown interrupts a build."""
        language = self.settings.ui_language
        try:
            yield from page.prepare_layout()
            if language != self.settings.ui_language:
                page.retranslate_ui()
        except BaseException:
            page.deleteLater()
            raise
        return page

    def _build_hires_page(self):
        self._report_startup(88, "正在加载 Hi-Res 混流模块")
        yield
        self.hires_page = yield from self._prepare_page(
            HiResPage(host=self, parent=self.page_stack, defer_layout=True)
        )
        if self._settings_loaded:
            self.hires_page.set_ffmpeg_dir_text(self.ffmpeg_dir_text)
        self._install_page(WORKFLOW_HIRES_MIX, self.hires_page)

    def _build_audio_page(self):
        self._report_startup(42, "正在加载波形对齐模块")
        self.align_page = yield from self._prepare_page(
            AlignmentPage(host=self, parent=self.page_stack, defer_layout=True)
        )
        if self._settings_loaded:
            self.align_page.load_settings()
            self.align_page.sync_shortcut_scope(False)
        yield
        # 第 2 步「音视频处理」= Pivot 容器（波形对齐 / 音频分离），模块 ID 不变。
        from krok_helper.audio_processing import AudioProcessingPage

        self._ensure_separation_page()
        yield
        from krok_helper.audio_processing.merge import MergePage

        self.audio_merge_page = yield from self._prepare_page(MergePage(
            self, self.settings, self._save_all_settings, parent=self.page_stack, defer_layout=True,
        ))
        yield
        from krok_helper.audio_processing.pitch import PitchPage

        self.audio_pitch_page = yield from self._prepare_page(PitchPage(
            self, self.settings, self._save_all_settings, parent=self.page_stack, defer_layout=True,
        ))
        yield
        self.audio_processing_page = AudioProcessingPage(
            self.align_page,
            self.audio_separation_page,
            self.settings,
            parent=self.page_stack,
            merge_page=self.audio_merge_page,
            pitch_page=self.audio_pitch_page,
        )
        self._install_page(WORKFLOW_WAVEFORM_ALIGN, self.audio_processing_page)
        if self._settings_loaded:
            self._sync_workflow_shortcut_scope()

    def _ensure_separation_page(self):
        # AI timing only needs the shared separation backend. Do not construct
        # the waveform and mix editors just to reach the timing editor.
        if hasattr(self, "audio_separation_page"):
            return
        from krok_helper.audio_processing import AudioSeparationPage

        self._report_startup(46, "正在加载音频处理模块")
        self.audio_separation_page = AudioSeparationPage(
            self.settings,
            self._save_all_settings,
            parent=self.page_stack,
            workflow_context=self,
        )

    def _build_timing_page(self):
        if not hasattr(self, "audio_separation_page"):
            self._ensure_separation_page()
            yield
        ensure_sug_src_path()
        if self._page_loader is not None:
            # Import the audio libraries, exporters and AI models before the
            # editor pulls them in. No widgets or service instances here.
            from concurrent.futures import ThreadPoolExecutor

            def import_backend():
                from strange_uta_game.backend import application  # noqa: F401

            pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="TimingImport")
            try:
                work = pool.submit(import_backend)
                yield work
                work.result()
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
        apply_sug_compat_patches()
        yield
        from strange_uta_game.frontend.main_window import MainWindow as LyricsTimingMainWindow

        from krok_helper.project_folder import lyrics_timing_dir_provider
        self._report_startup(54, "正在初始化 AI 打轴服务")
        self._ai_timing_host = self._build_ai_timing_host()
        self._sync_ai_separation_timeout()
        yield
        self._report_startup(58, "正在加载歌词打轴模块")
        self.lyrics_timing_page = yield from LyricsTimingMainWindow.prepare_embedding(
            parent=self.page_stack,
            settings_provider=self.lyrics_timing_settings_bridge,
            ai_timing_host=self._ai_timing_host,
            host_dir_provider=lyrics_timing_dir_provider,
            background_audio=self._page_loader is not None,
        )
        self._timing_settings_primed = False
        self.project_folder.folder_switched.connect(self.lyrics_timing_page.notify_host_dirs_changed)
        if sys.platform == "darwin":
            from krok_helper.audio_processing.separation.studio_ai import install_editor_adapter

            install_editor_adapter(self.lyrics_timing_page.editorInterface)
        try:
            self.lyrics_timing_page.export_to_next_requested.connect(
                self._export_lyrics_timing_to_next
            )
        except Exception:
            logging.getLogger(__name__).warning(
                "连接歌词打轴模块的下一步导出入口失败", exc_info=True
            )
        # Re-enable timeline zoom that SUG disables in embedded mode;
        # the host does not provide a replacement zoom control.
        try:
            editor = self.lyrics_timing_page.editorInterface
            timeline = getattr(editor, "timeline", None)
            if timeline is not None and hasattr(timeline, "set_zoom_enabled"):
                timeline.set_zoom_enabled(True)
        except Exception:
            pass
        fit_embedded_editor_toolbar(self.lyrics_timing_page.editorInterface.toolbar)
        transport = self.lyrics_timing_page.editorInterface.transport
        preserve_transport_on_language_change(transport)
        fit_inline_values(transport.lbl_speed_value, self.lyrics_timing_page.editorInterface.timeline.zoom_label)
        # The pinned transport forces monospace through local QSS, which wins
        # over the application's font even when the user selects a family.
        transport.lbl_time.setStyleSheet("font-size: 12px;")
        workbench_ui_fonts().bind_fixed(transport.lbl_time)
        # The pinned SUG exposes its ProjectStore on the editor window. A title
        # change is a notification only; the translated title is never parsed.
        self.lyrics_timing_page.windowTitleChanged.connect(self._refresh_timing_step_status)

        self._install_page(WORKFLOW_LYRICS_TIMING, self.lyrics_timing_page)
        if self._page_loader is not None:
            self._page_loader.prepare_controls_when_idle(
                WORKFLOW_LYRICS_TIMING,
                self.lyrics_timing_page.settingInterface.prepare_embedded_tabs(),
            )

    def _register_fonts(self):
        # Qt 6 的 Windows 字体库只登记「当前 locale + en-US」名字的族：名字表里
        # 只有 ja-JP 等其它 locale 的字体（典型是旧日文字体）整族不可见，字体
        # 列表、CPU 与 GPU 都会静默回退。这里把它们补注册成应用字体——注册后
        # Qt 会建真实引擎，渲染链路（含 GPU 内容寻址快照）与系统字体完全一致。
        # 必须排在下面 SUG 字体缓存预热之前，快照才会包含补进来的族。
        try:
            from krok_helper.subtitle_render.n3.system_font_inventory import (
                register_missing_system_fonts,
            )

            self._report_startup(60, "正在检查系统字体")
            font_report = register_missing_system_fonts()
            if font_report.registered:
                # A saved family with localized names may only now be visible to Qt.
                if self.settings.ui_font_family:
                    workbench_ui_fonts().set_family(self.settings.ui_font_family)
                logging.getLogger(__name__).info(
                    "已补注册系统字体：%s", "、".join(font_report.registered)
                )
        except Exception:
            logging.getLogger(__name__).warning("系统字体补注册失败", exc_info=True)
        # EMBEDDING §8：SUG 字体缓存后台预热（幂等）。embedded 构造路径不会
        # 自行预热，宿主补调一次，把字体枚举成本从首次打开字体选择器挪到
        # 启动空闲期。
        try:
            from strange_uta_game.frontend import font_cache as sug_font_cache

            sug_font_cache.prewarm_async()
        except Exception:
            logging.getLogger(__name__).warning("SUG 字体缓存预热调度失败", exc_info=True)

    def _build_subtitle_page(self):
        from krok_helper.subtitle_render import (
            preload_subtitle_dependencies,
            prepare_embedded_subtitle_render,
        )
        from krok_helper.subtitle_render.settings.bridge import (
            KrokHelperSubtitleRenderSettingsBridge,
        )

        # Give SUG's background alias scan time to populate its cache. An
        # early synchronous lookup can otherwise scan the same files again.
        yield from preload_subtitle_dependencies()
        self._report_startup(66, "正在预热字幕字体")
        try:
            from krok_helper.subtitle_render.engine.text.font_preparation import (
                iter_prepare_fonts,
            )
            from krok_helper.subtitle_render.n3.font_catalog import (
                get_n3_font_catalog,
                n3_font_families,
            )
            from krok_helper.subtitle_render.settings.factory_style import factory_style

            # Registration must finish first: fontDatabaseChanged invalidates
            # these caches. Keep all Qt font work on the GUI thread.
            n3_font_families()
            for _ in iter_prepare_fonts(None, factory_style(get_n3_font_catalog()), []):
                self._report_startup(66, "正在预热字幕字体")
                yield
        except Exception:
            logging.getLogger(__name__).warning("启动字体预热失败", exc_info=True)
        self._report_startup(70, "正在加载字幕渲染模块")
        self.subtitle_render_settings_bridge = KrokHelperSubtitleRenderSettingsBridge(
            self.settings, self._save_all_settings
        )
        language = self.settings.ui_language
        self.subtitle_render_page = yield from prepare_embedded_subtitle_render(
            parent=self.page_stack,
            settings_provider=self.subtitle_render_settings_bridge,
            workflow_context=self,
            background=self._page_loader is not None,
        )
        if language != self.settings.ui_language:
            self.subtitle_render_page.retranslate_ui()
        try:
            self.subtitle_render_page.connect_project_state_changed(
                self._on_subtitle_project_state_changed
            )
            self._on_subtitle_project_state_changed(
                self.subtitle_render_page.project_state()
            )
        except Exception:
            pass
        self._install_page(WORKFLOW_SUBTITLE_RENDER, self.subtitle_render_page)
        if self._page_loader is not None:
            self._page_loader.prepare_controls_when_idle(
                WORKFLOW_SUBTITLE_RENDER, self.subtitle_render_page.prepare_optional_controls(),
            )

    def _build_publish_page(self):
        yield
        self.publish_page = yield from self._prepare_page(
            BilibiliPublishPage(host=self, parent=self.page_stack, defer_layout=True)
        )
        self._install_page(WORKFLOW_BILIBILI_PUBLISH, self.publish_page)

    def _show_module(self, module_id: str) -> None:
        if module_id == WORKFLOW_BILIBILI_PUBLISH and not self.is_publish_module_visible():
            return
        loader = getattr(self, "_page_loader", None)
        if module_id not in self.module_pages:
            if loader is not None and module_id in loader.builders:
                loader.navigate(module_id)
            return
        if loader is not None and loader.target is not None:
            loader.navigate(None)
        previous_module = self.active_module
        module_changed = previous_module != module_id
        page = self.module_pages[module_id]
        transition = getattr(self, "_page_transition", None)
        loading = getattr(self, "_loading_bar", None)
        outgoing = None
        if (module_changed and previous_module and transition is not None
                and (loading is None or loading.isHidden())):
            outgoing = transition.capture(page)
        if module_changed and previous_module == WORKFLOW_LYRICS_TIMING:
            self._notify_lyrics_timing_host_visibility(False)
        # 离开波形对齐页就把预览停掉。这一段原先查的是外壳自己的
        # ``align_preview_process`` —— 页面搬走之后它恒为 None，条件永远不成立，
        # 切到别的步骤后 ffplay 会一直响。
        align_page = getattr(self, "align_page", None)
        if (
            previous_module == WORKFLOW_WAVEFORM_ALIGN
            and module_id != WORKFLOW_WAVEFORM_ALIGN
            and align_page is not None
        ):
            align_page.stop_preview()
        self.active_module = module_id
        if module_changed and loader is not None:
            loader.note_navigation()
        self._sync_page_stack_margins(module_id)
        self.page_stack.setCurrentWidget(page)
        self.workflow_stepper.setCurrentModule(module_id)
        self._sync_workflow_shortcut_scope()
        if module_changed and module_id == WORKFLOW_LYRICS_TIMING:
            self._notify_lyrics_timing_host_visibility(True)
        if module_changed and {previous_module, module_id} == {
            WORKFLOW_LYRICS_TIMING, WORKFLOW_SUBTITLE_RENDER
        }:
            try:
                KrokHelperQtApp._sync_lyric_focus(self, module_id)
            except Exception:
                logging.getLogger(__name__).exception("切换页面时同步歌词焦点失败")
        # play 会立即截取滑入画面，先让目标页完成切轴和滚动，避免动画结束时再跳一次。
        if outgoing is not None and self.active_module == module_id:
            transition.play(outgoing)

    def _sync_lyric_focus(self, target: str) -> None:
        timing = getattr(self, "lyrics_timing_page", None)
        render = getattr(self, "subtitle_render_page", None)
        store = getattr(timing, "_store", None)
        project = getattr(store, "project", None)
        saved = getattr(store, "save_path", None)
        if render is None or project is None or not saved:
            return
        path = Path(saved)
        if path.suffix.lower() != ".sug":
            return

        # 直接读取当前工程，避免切页时导出快照、提交编辑或重新解析文件。
        if target == WORKFLOW_SUBTITLE_RENDER:
            focus = timing.current_lyric_focus()
            if focus is None:
                return
            axis, row = focus
            if not 0 <= axis < len(project.tracks):
                return
            track = project.tracks[axis]
            if 0 <= row < len(track.sentences):
                render.jump_to_sug_line(path, (project.id, track.id, track.sentences[row].id))
            return

        identity = render.current_sug_focus(path)
        if identity is None or identity[0] != project.id:
            return
        for axis, track in enumerate(project.tracks):
            if track.id == identity[1]:
                for row, sentence in enumerate(track.sentences):
                    if sentence.id == identity[2]:
                        timing.jump_to_lyric_line(axis, row)
                        return
                return

    def _notify_lyrics_timing_host_visibility(self, visible: bool) -> None:
        """Forward the host workflow visibility lifecycle to embedded SUG."""
        timing_page = getattr(self, "lyrics_timing_page", None)
        callback = getattr(timing_page, "on_host_visibility_changed", None)
        if not callable(callback):
            return
        try:
            callback(bool(visible))
        except Exception:
            logging.getLogger(__name__).warning(
                "通知歌词打轴模块宿主可见性失败: visible=%s",
                visible,
                exc_info=True,
            )

    def _notify_handoff(self, title: str, content: str) -> None:
        """转交产物时右下角提示一条。

        各条转交链路都只放素材、不跳页面，界面上因此没有任何动静 —— 用户点完
        「交给下一步」会怀疑到底有没有生效。这条提示就是唯一的反馈。

        提示本身不属于转交流程，弹不出来（窗口正在关、Fluent 内部状态异常）
        也不该把素材投放一起带崩，所以整体兜底。

        **挂在 ``page_stack`` 上，不要挂主窗口或 centralWidget**：实测那两处
        InfoBar 的滑入动画不推进（``slideAni`` 一直停在 currentTime=0），提示
        条就卡在起始位置 —— 也就是窗口右边缘之外 —— 用户什么也看不到。挂
        ``page_stack`` 动画正常，位置也更合理：贴在内容区右下角。
        """
        self._show_handoff_toast(title, content)

    def _show_handoff_toast(self, title: str, content: str) -> None:
        host = getattr(self, "page_stack", None) or self
        try:
            bar = InfoBar.success(
                title=title,
                content=content,
                parent=host,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=3000,
            )
            # 保险：Fluent 的滑入动画在本工作台里时灵时不灵（换页刚跑完那一小段
            # 尤其明显，实测能拖到两秒后才推进第一帧），期间提示条一直停在起始
            # 位置 —— 也就是内容区右边缘之外，等于没弹。这里直接把它摆到动画
            # 自己算好的终点：动画真跑起来也是走到同一个位置，不冲突，多条并存
            # 时的堆叠偏移也由库算好了。
            ani = bar.property("slideAni")
            if ani is not None and ani.endValue() is not None:
                bar.move(ani.endValue())
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).debug("转交提示弹出失败", exc_info=True)

    # ── PublishHost / PublishVideoSink 实现 ──────────────────────

    def bilibili_cookie_manager(self):
        """第 1 步扫码登录的 B 站 Cookie；第 7 步选用“第 1 步下载账号”时使用。"""
        return self.video_download_page.cookie_manager

    def open_bilibili_login(self) -> None:
        self._show_module(WORKFLOW_VIDEO_DOWNLOAD)

    def is_publish_module_visible(self) -> bool:
        """第 7 步 B 站投稿是否在工作流栏显示（全局设置「界面」页的开关，默认关）。"""
        return bool(self.settings.show_bilibili_publish)

    def set_bilibili_publish_visible(self, visible: bool) -> None:
        """切换第 7 步的显示并立即保存。隐藏不打断进行中的上传，关窗/更新前仍会询问。"""
        visible = bool(visible)
        if visible == self.is_publish_module_visible():
            return
        self.settings.show_bilibili_publish = visible
        try:
            latest = load_app_settings()
            latest.show_bilibili_publish = visible
            save_app_settings(latest)
            sync_baseline_field(self.settings, "show_bilibili_publish")
        except OSError:
            logging.getLogger(__name__).warning("保存 B 站投稿模块显示设置失败", exc_info=True)
        self.workflow_stepper.setStepVisible(WORKFLOW_BILIBILI_PUBLISH, visible)
        if not visible and self.active_module == WORKFLOW_BILIBILI_PUBLISH:
            self._show_module(WORKFLOW_HIRES_MIX)
        loader = getattr(self, "_page_loader", None)
        if loader is not None:
            if visible:
                loader.start()
            elif loader.target == WORKFLOW_BILIBILI_PUBLISH:
                loader.navigate(None)
        if visible and self._publish_account_change_pending and hasattr(self, "publish_page"):
            self._publish_account_change_pending = False
            self.publish_page.on_download_account_changed()

    def _forward_download_account_change(self) -> None:
        """第 1 步登录/退出 B 站：第 7 步显示时照常转告，隐藏时只记一笔。"""
        if not hasattr(self, "publish_page"):
            return  # A later constructor reads the current account directly.
        if self.is_publish_module_visible():
            self.publish_page.on_download_account_changed()
        else:
            self._publish_account_change_pending = True

    def accept_publish_videos(self, paths: Sequence[Path]) -> int:
        """第 6 步混流好的成片放进第 7 步投稿（按顺序替换为分P，已填的投稿信息保留），并切到第 7 步。"""
        if not self.is_publish_module_visible():
            return 0
        loader = getattr(self, "_page_loader", None)
        if loader is not None:
            loader.ensure(WORKFLOW_BILIBILI_PUBLISH)
        if self.publish_page.is_busy():
            show_fluent_info(
                self,
                tr("Workflow", "B 站投稿正在提交中，请等待当前投稿完成后再送入新视频。"),
                title=tr("Workflow", "暂时无法新建投稿"),
            )
            return 0
        added = self.publish_page.add_videos(paths, hires=True, new_submission=True)
        if added:
            self._show_module(WORKFLOW_BILIBILI_PUBLISH)
            self._notify_handoff(
                tr("Workflow", "成片已交给下一步"),
                tr("Workflow", "{count} 个视频已放入第 7 步 B 站投稿。").format(count=added),
            )
        return added

    def accept_subtitle_video(
        self,
        path: Path,
        *,
        pre_roll_ms: int | None = None,
        post_roll_ms: int | None = None,
        pre_roll_audio_path: str | None = None,
        post_roll_audio_path: str | None = None,
    ) -> None:
        """第 5 步渲染好的成片放进第 6 步的视频卡，并切到第 6 步。

        **这条链路是要跳页的**，与另外几条（对齐、分离）刻意不同：渲染完成
        意味着这一版成片已经定稿，下一步就是混流；而分离/对齐往往还要在原地
        接着处理下一首，跳走反而打断。
        """
        try:
            self.set_video_path(
                path,
                pre_roll_ms=pre_roll_ms,
                post_roll_ms=post_roll_ms,
                pre_roll_audio_path=pre_roll_audio_path,
                post_roll_audio_path=post_roll_audio_path,
            )
        except TypeError:
            # 外部宿主/旧兼容层可能仍只实现单参 set_video_path。
            self.set_video_path(path)
        self._show_module(WORKFLOW_HIRES_MIX)
        self._notify_handoff(
            tr("Workflow", "成片已交给下一步"),
            tr("Workflow", "「{name}」已放入第 6 步 Hi-Res 混流的视频卡。").format(name=path.name),
        )

    def _export_lyrics_timing_to_next(self) -> None:
        """确保 SUG 项目落盘后，从该文件加载字幕并切换到第 5 步。

        未保存的修改先经 SUG 异步保存（``_save_lyrics_timing_then_export``
        等 ``project_save_finished`` 后重入本方法），保存期间 UI 不阻塞、
        也不会提前切页；切换后媒体加载由渲染页后台探测完成。
        """
        from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import fluent_choice

        timing_page = getattr(self, "lyrics_timing_page", None)
        render_page = getattr(self, "subtitle_render_page", None)
        loader = getattr(self, "_page_loader", None)
        if timing_page is None or (render_page is None and loader is None):
            show_fluent_warning(
                self, _shell_text("下一步模块尚未准备好，请稍后重试。"), title=_shell_text("无法进入下一步"),
            )
            return

        if getattr(self, "_lyrics_timing_export_waiting_for_save", False):
            return
        if getattr(self, "_lyrics_timing_import_waiting_for_save", False):
            show_fluent_info(self, _shell_text("正在保存当前打轴项目，请等待保存完成后再试。"))
            return
        if getattr(self, "_lyrics_tracks_pending", False) or (
            KrokHelperQtApp._lyrics_timing_is_parsing_lyrics(timing_page)
        ):
            show_fluent_info(self, _shell_text("打轴模块正在解析歌词，请稍后再试。"))
            return
        if KrokHelperQtApp._lyrics_timing_is_analyzing_rubies(timing_page):
            show_fluent_info(self, _shell_text("打轴模块正在分析注音，请稍后再试。"))
            return

        try:
            payload = timing_page.export_to_next_payload()
        except Exception as exc:
            logging.getLogger(__name__).exception("读取歌词打轴项目失败")
            show_fluent_error(
                self, _shell_text("无法读取当前打轴项目：\n{error}", error=exc), title=_shell_text("进入下一步失败"),
            )
            return
        if not isinstance(payload, dict) or payload.get("project") is None:
            show_fluent_warning(
                self, _shell_text("当前没有可导出的打轴项目。"), title=_shell_text("无法进入下一步"),
            )
            return

        source_value = payload.get("source_path")
        source_path = Path(str(source_value)) if source_value else None
        source_is_saved_sug = bool(
            source_path is not None
            and source_path.suffix.lower() == ".sug"
            and source_path.is_file()
        )
        dirty_checker = getattr(timing_page, "has_unsaved_changes", None)
        try:
            has_unsaved_changes = bool(
                callable(dirty_checker) and dirty_checker()
            )
        except Exception:
            logging.getLogger(__name__).warning(
                "检查歌词打轴项目保存状态失败", exc_info=True
            )
            has_unsaved_changes = True
        if has_unsaved_changes:
            choice = fluent_choice(
                self,
                _shell_text("保存打轴项目"),
                _shell_text("当前项目包含未保存的修改。保存到 .sug 文件后再进入下一步吗？"),
                (_shell_text("保存并进入下一步"), _shell_text("取消")),
                default=0,
            )
            if choice != 0:
                return
        if has_unsaved_changes or not source_is_saved_sug:
            self._save_lyrics_timing_then_export(
                timing_page,
                force_save_as=not source_is_saved_sug,
            )
            return

        if render_page is None:
            # Recheck the saved project on completion in case the user edited it.
            loader.request(WORKFLOW_SUBTITLE_RENDER, self._export_lyrics_timing_to_next)
            return
        disposition = self._resolve_workflow_subtitle_disposition(
            render_page, source_path
        )
        if disposition is None or disposition[0] is None:
            return
        _, should_load_media = disposition

        # SUG 保存的是用户最初选择的媒体；视频直接作为第 5 步背景，纯音频
        # 则作为独立音轨。原始媒体不可用时再回退到当前播放音频。
        media_value = payload.get("media_path")
        media_path = Path(str(media_value)) if media_value else None
        handoff_media: tuple[Path, bool] | None = None
        if media_path is not None and media_path.is_file():
            handoff_media = (media_path, payload.get("media_kind") == "video")
        else:
            audio_value = payload.get("audio_path")
            audio_path = Path(str(audio_value)) if audio_value else None
            if audio_path is not None and audio_path.is_file():
                handoff_media = (audio_path, False)

        # 走到这里保存已完成（脏路径经 _save_lyrics_timing_then_export 等到
        # project_save_finished 才会重入本方法），立即进入第 5 步；媒体加载
        # 交给页面后台执行（ffprobe 探测起子进程是这条链上唯一的同步重活），
        # 避免切换瞬间在 UI 线程上卡顿。选择「新建字幕轨道」时保留当前工程
        # 的媒体上下文，不接管打轴侧的媒体。
        self._show_module(WORKFLOW_SUBTITLE_RENDER)
        if handoff_media is not None and should_load_media:
            render_page.load_media_async(
                handoff_media[0], as_video=handoff_media[1]
            )

    def _resolve_workflow_subtitle_disposition(
        self,
        render_page: object,
        source_path: Path,
    ) -> tuple[object, bool] | None:
        """决定交接 SUG 在第 5 步的安置方式。

        工程已载入主字幕且不是同一文件时先问用户：新建视频渲染项目 /
        直接导入 / 新建字幕轨道；用户取消时返回 ``None`` 由调用方中止
        交接。返回 ``(track, 是否接管媒体)``。
        """
        from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import (
            fluent_choice,
        )

        checker = getattr(render_page, "has_project_conflicting_sug", None)
        needs_choice = False
        if callable(checker):
            try:
                needs_choice = bool(checker(source_path))
            except Exception:
                logging.getLogger(__name__).warning(
                    "检查第 5 步字幕项目状态失败", exc_info=True
                )
        if not needs_choice:
            return render_page.load_or_reload_sug(source_path), True

        project_name = _shell_text("当前项目")
        state_provider = getattr(render_page, "project_state", None)
        if callable(state_provider):
            try:
                project_name = str(state_provider().display_name)
            except Exception:
                logging.getLogger(__name__).debug(
                    "读取第 5 步项目显示名失败", exc_info=True
                )
        choice = fluent_choice(
            self,
            _shell_text("第 5 步已有打开的项目"),
            _shell_text(
                "第 5 步已打开其他项目「{project_name}」。\n"
                "如何导入「{filename}」的全部歌词轴和分组？\n\n"
                "· 新建视频渲染项目会先询问是否保存当前项目。\n"
                "· 直接导入会替换主字幕及其分轴，保留当前样式。\n"
                "· 新建字幕轨道会全部添加为副字幕源，保留主字幕和媒体。",
                project_name=project_name,
                filename=source_path.name,
            ),
            (_shell_text("新建视频渲染项目"), _shell_text("直接导入"), _shell_text("新建字幕轨道"), _shell_text("取消")),
            default=0,
        )
        if choice == 0:
            return render_page.new_project_from_sug(source_path), True
        if choice == 2:
            return render_page.add_sug_as_extra_source(source_path), False
        if choice == 1:
            return render_page.load_or_reload_sug(source_path), True
        return None

    def _save_lyrics_timing_then_export(
        self,
        timing_page: object,
        *,
        force_save_as: bool = False,
    ) -> None:
        """等待 SUG 异步保存成功后重新执行下一步导出。"""
        if getattr(self, "_lyrics_timing_export_waiting_for_save", False):
            return
        finished_signal = getattr(timing_page, "project_save_finished", None)
        failed_signal = getattr(timing_page, "project_save_failed", None)
        if force_save_as:
            trigger_save = lambda: self._trigger_lyrics_timing_save_as(timing_page)
        else:
            trigger_save = getattr(timing_page, "trigger_save", None)
        if (
            finished_signal is None
            or failed_signal is None
            or not callable(trigger_save)
        ):
            detail = (
                _shell_text("歌词打轴模块不支持另存为当前项目，请重启应用后重试。")
                if force_save_as
                else _shell_text("歌词打轴模块不支持保存完成通知，请重启应用后重试。")
            )
            show_fluent_error(
                self, detail, title=_shell_text("无法保存项目"),
            )
            return

        self._lyrics_timing_export_waiting_for_save = True

        def disconnect_callbacks() -> None:
            self._lyrics_timing_export_waiting_for_save = False
            for signal, callback in (
                (finished_signal, on_saved),
                (failed_signal, on_failed),
            ):
                try:
                    signal.disconnect(callback)
                except (TypeError, RuntimeError):
                    pass

        def on_saved(_path: str) -> None:
            disconnect_callbacks()
            QTimer.singleShot(0, self._export_lyrics_timing_to_next)

        def on_failed(message: str) -> None:
            disconnect_callbacks()
            show_fluent_error(self, message, title=_shell_text("保存项目失败"))

        finished_signal.connect(on_saved)
        failed_signal.connect(on_failed)
        try:
            started = bool(trigger_save())
        except Exception as exc:
            disconnect_callbacks()
            logging.getLogger(__name__).exception("发起歌词打轴项目保存失败")
            show_fluent_error(self, localized_processing_message(exc), title=_shell_text("保存项目失败"))
            return
        if not started:
            # 未命名项目关闭了“另存为”对话框，或保存任务未能启动。
            disconnect_callbacks()

    @staticmethod
    def _trigger_lyrics_timing_save_as(timing_page: object) -> bool:
        """请求 SUG 另存为；兼容当前尚未公开 trigger_save_as 的嵌入接口。"""
        public_trigger = getattr(timing_page, "trigger_save_as", None)
        if callable(public_trigger):
            return bool(public_trigger())

        editor = getattr(timing_page, "editorInterface", None)
        private_trigger = getattr(editor, "_on_save_as", None)
        store = getattr(timing_page, "_store", None)
        started_signal = getattr(store, "save_started", None)
        if not callable(private_trigger) or started_signal is None:
            return False

        started = False

        def on_started(_path: str) -> None:
            nonlocal started
            started = True

        started_signal.connect(on_started)
        try:
            private_trigger()
        finally:
            try:
                started_signal.disconnect(on_started)
            except (TypeError, RuntimeError):
                pass
        return started

    def _refresh_timing_step_status(self) -> None:
        if not hasattr(self, "lyrics_timing_page"):
            return
        store = self.lyrics_timing_page._store
        if store.project is None:
            self.workflow_stepper.setStepStatus(WORKFLOW_LYRICS_TIMING, None)
            return
        path = store.save_path
        name = Path(path).name if path and not store.is_temp_save_path(path) else tr("Workflow", "未命名")
        status = f"{name} · {tr('Workflow', '未保存')}" if store.dirty else name
        self.workflow_stepper.setStepStatus(WORKFLOW_LYRICS_TIMING, status, dirty=store.dirty)

    def _on_subtitle_project_state_changed(self, state: object) -> None:
        """Mirror the explicit subtitle project state to workflow step 5."""
        stepper = getattr(self, "workflow_stepper", None)
        if stepper is None:
            return
        if not state.has_project:
            stepper.setStepStatus(WORKFLOW_SUBTITLE_RENDER, None)
            return
        stepper.setStepStatus(WORKFLOW_SUBTITLE_RENDER, _subtitle_status_text(state), dirty=state.dirty)

    def open_project_file(self, project_path: Path) -> None:
        """Open a project path received from the command line or Windows shell."""
        suffix = project_path.suffix.lower()
        if suffix == ".sug":
            self.open_lyrics_timing_project(project_path)
            return
        if suffix == ".yurika":
            self.open_subtitle_render_project(project_path)
            return
        show_fluent_error(
            self,
            _shell_text("不支持的项目文件：\n{path}\n\n支持 .sug 和 .yurika 项目。", path=project_path),
        )

    def open_lyrics_timing_project(self, project_path: Path) -> None:
        project_path = project_path.expanduser()
        if project_path.suffix.lower() != ".sug":
            show_fluent_error(self, _shell_text("不支持的项目文件:\n{path}", path=project_path))
            return
        if not project_path.is_file():
            show_fluent_error(self, _shell_text("项目文件不存在:\n{path}", path=project_path))
            return

        lyrics_timing_page = getattr(self, "lyrics_timing_page", None)
        loader = getattr(self, "_page_loader", None)
        if lyrics_timing_page is None and loader is not None:
            loader.request(WORKFLOW_LYRICS_TIMING, lambda: self.open_lyrics_timing_project(project_path))
            return
        if lyrics_timing_page is None or not hasattr(lyrics_timing_page, "open_initial_project"):
            show_fluent_error(self, _shell_text("打轴模块尚未准备好，无法打开 .sug 项目。"))
            return

        self._show_module(WORKFLOW_LYRICS_TIMING)
        lyrics_timing_page.open_initial_project(str(project_path))

    def open_subtitle_render_project(self, project_path: Path) -> None:
        project_path = project_path.expanduser()
        if project_path.suffix.lower() != ".yurika":
            show_fluent_error(self, _shell_text("不支持的项目文件:\n{path}", path=project_path))
            return
        if not project_path.is_file():
            show_fluent_error(self, _shell_text("项目文件不存在:\n{path}", path=project_path))
            return

        subtitle_render_page = getattr(self, "subtitle_render_page", None)
        loader = getattr(self, "_page_loader", None)
        if subtitle_render_page is None and loader is not None:
            loader.request(WORKFLOW_SUBTITLE_RENDER, lambda: self.open_subtitle_render_project(project_path))
            return
        if subtitle_render_page is None or not hasattr(
            subtitle_render_page, "open_initial_project"
        ):
            show_fluent_error(
                self,
                _shell_text("字幕渲染模块尚未准备好，无法打开 .yurika 项目。"),
            )
            return

        self._show_module(WORKFLOW_SUBTITLE_RENDER)
        subtitle_render_page.open_initial_project(project_path)

    def _sync_page_stack_margins(self, module_id: str) -> None:
        layout = getattr(self, "_page_stack_container_layout", None)
        if layout is None:
            return
        flush_modules = {WORKFLOW_LYRICS_TIMING, WORKFLOW_SUBTITLE_RENDER}
        margins = (
            self._page_stack_flush_margins
            if module_id in flush_modules
            else self._page_stack_normal_margins
        )
        layout.setContentsMargins(*margins)

    def _handle_workflow_step_clicked(self, index: int) -> None:
        self._show_module(self.workflow_stepper.moduleIdAt(index))

    def _reset_workflow(self) -> None:
        """Start a new local project, leaving Bilibili drafts and uploads intact."""
        running = self._active_update_task_labels(include_publish=False)
        if running:
            show_fluent_info(
                self,
                _shell_text("请等待以下任务结束后再重新开始：\n{tasks}",
                            tasks="\n".join(f"• {label}" for label in running)),
                title=_shell_text("暂时无法重新开始"),
            )
            return

        timing = getattr(self, "lyrics_timing_page", None)
        subtitle = getattr(self, "subtitle_render_page", None)
        projects = tuple(page for page in (timing, subtitle) if page is not None)
        try:
            has_unsaved = any(page.has_unsaved_changes() for page in projects)
        except Exception:
            logging.getLogger(__name__).warning("检查项目未保存状态失败", exc_info=True)
            show_fluent_error(self, _shell_text("无法确认项目的保存状态，请稍后重试。"))
            return
        if has_unsaved:
            if not self._confirm_unsaved_projects(None, purpose="reset"):
                return
        elif not ask_fluent_confirm(
            self,
            _with_project_folder_note(
                _shell_text("清空前 6 步的当前素材与结果，并新建打轴和字幕项目？已生成的文件、设置和 B 站投稿草稿会保留，上传会继续。")
            ),
            title=_shell_text("重新开始前 6 步"),
            yes_text="重新开始",
        ):
            return

        # A queued task may have started while the modal confirmation was open.
        running = self._active_update_task_labels(include_publish=False)
        if running:
            show_fluent_info(
                self,
                _shell_text("请等待以下任务结束后再重新开始：\n{tasks}",
                            tasks="\n".join(f"• {label}" for label in running)),
                title=_shell_text("暂时无法重新开始"),
            )
            return

        try:
            # Project resets come first: ordinary pages must stay intact if a
            # project could not be replaced after the save/discard decision.
            if subtitle is not None and not subtitle.reset_workflow_state():
                raise RuntimeError("Yurika did not create a new project")
            if timing is not None:
                editor = timing.editorInterface
                store = timing._store
                previous_project = store.project
                editor._on_new_project()
                if store.project is previous_project:
                    raise RuntimeError("SUG did not create a new project")
                timing.switchTo(editor)
            for name in (
                "video_download_page", "align_page", "audio_separation_page",
                "audio_merge_page", "audio_pitch_page", "lyrics_page", "hires_page",
            ):
                page = getattr(self, name, None)
                if page is not None:
                    page.reset_workflow_state()
            # 新的一轮不再沿用上一首的作品文件夹；文件夹里的文件原样保留。
            current_project_folder().clear()
            self._show_module(WORKFLOW_VIDEO_DOWNLOAD)
        except Exception:
            logging.getLogger(__name__).exception("重新开始工作流失败")
            show_fluent_error(self, _shell_text("重新开始未能完成，请检查当前页面状态后重试。"))

    def _toggle_workflow_compact(self) -> None:
        new_state = not bool(self.settings.workflow_compact)
        self._apply_workflow_compact(new_state)
        self.settings.workflow_compact = new_state
        try:
            self._save_all_settings()
        except Exception:
            import logging
            logging.getLogger(__name__).warning("保存 workflow_compact 失败", exc_info=True)

    def _open_language_menu(self) -> None:
        from qfluentwidgets import Action, CheckableMenu

        from krok_helper.theme_workbench import palette

        menu = CheckableMenu(parent=self.language_button)
        p = palette()
        menu.view.setStyleSheet(
            f"#checkableListWidget {{ background: {p.card_bg}; color: {p.text_primary}; }}"
        )
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        for code, label in language_options():
            action = Action(label, menu)
            action.setCheckable(True)
            action.setChecked(code == self.settings.ui_language)
            action.setData(code)
            action.triggered.connect(lambda _checked, key=code: self.set_ui_language(key))
            menu.addAction(action)
        menu.exec(self.language_button.mapToGlobal(self.language_button.rect().bottomLeft()))

    def set_ui_font_family(self, family: str) -> None:
        family = normalize_ui_font_family(family)
        workbench_ui_fonts().set_family(family)
        if family == self.settings.ui_font_family:
            return
        self.settings.ui_font_family = family
        # Update only SUG's interface preference. Reloading its settings here
        # would discard edits pending in an open SUG settings panel.
        if hasattr(self, "lyrics_timing_page"):
            timing_settings = self.lyrics_timing_page.settingInterface.get_settings()
        else:
            from strange_uta_game.frontend.settings.app_settings import AppSettings as TimingSettings
            timing_settings = TimingSettings(provider=self.lyrics_timing_settings_bridge)
            self._timing_settings_primed = True
        timing_settings.set("ui.interface_font", family)
        self._settings_dialogs.ui_font_family_changed.emit(family)
        try:
            latest = load_app_settings()
            latest.ui_font_family = family
            save_app_settings(latest)
            sync_baseline_field(self.settings, "ui_font_family")
        except OSError:
            logging.getLogger(__name__).warning("保存界面字体失败", exc_info=True)

    def set_ui_language(self, code: str) -> None:
        self._pending_language = normalize_language(code)
        self._language_timer.start(0)

    def _apply_pending_language(self) -> None:
        choice = self._pending_language
        if choice == self.settings.ui_language:
            return
        from strange_uta_game.frontend.editor.line_detail_dialog import LineDetailDialog

        # This editor parses its pause-point cells in the language they were
        # displayed in. Some dialog policies let it stay open alongside the host.
        detail = next((w for w in QApplication.topLevelWidgets()
                       if isinstance(w, LineDetailDialog) and w.isVisible()), None)
        if detail is not None:
            if self._language_waiting_for is not detail:
                self._language_waiting_for = detail
                detail.finished.connect(
                    self._resume_language_change, type=Qt.ConnectionType.SingleShotConnection
                )
            return
        self.settings.ui_language = apply_language(choice)
        try:
            latest = load_app_settings()
            latest.ui_language = self.settings.ui_language
            save_app_settings(latest)
            sync_baseline_field(self.settings, "ui_language")
        except OSError:
            logging.getLogger(__name__).warning("保存界面语言失败", exc_info=True)
        self._refresh_workflow_tool_labels()
        if self._title_bar is not None:
            self._title_bar.update_state()
        self.workflow_stepper.retranslate_ui()
        self._refresh_timing_step_status()
        if hasattr(self, "subtitle_render_page"):
            self._on_subtitle_project_state_changed(self.subtitle_render_page.project_state())
        for name in (
            "video_download_page", "audio_processing_page", "align_page",
            "audio_separation_page", "audio_merge_page", "audio_pitch_page", "lyrics_page",
            "subtitle_render_page", "hires_page", "publish_page",
        ):
            page = getattr(self, name, None)
            if page is not None:
                page.retranslate_ui()
        self._settings_dialogs.retranslate_ui()

    def _resume_language_change(self, _result: int) -> None:
        self._language_waiting_for = None
        self._language_timer.start(0)

    def _refresh_workflow_tool_labels(self) -> None:
        compact_label = "展开工作流栏" if self.workflow_stepper.isCompact() else "折叠工作流栏"
        buttons = [
            (self.workflow_compact_button, compact_label),
            (self.language_button, "界面语言"),
            (self.global_settings_button, "全局设置"),
        ]
        if hasattr(self, "workflow_reset_button"):
            buttons.insert(0, (self.workflow_reset_button, "重新开始前 6 步"))
        for button, source in buttons:
            label = tr("Workflow", source)
            button.setToolTip(label)
            button.setAccessibleName(label)

    def _apply_workflow_compact(self, compact: bool) -> None:
        # 紧凑模式：bar 高度 80 → 44；同时收紧 bar 内边距、缩小右上角两个 48px 工具按钮，
        # 否则 48 高的按钮会撑爆 44 高的 bar。stepper 自己负责步条内部缩小。
        if not hasattr(self, "workflow_stepper"):
            return
        self.workflow_stepper.setCompact(compact)
        self.workflow_bar.setFixedHeight(44 if compact else 80)
        if hasattr(self, "_workflow_bar_layout") and self._workflow_bar_layout is not None:
            if compact:
                self._workflow_bar_layout.setContentsMargins(8, 4, 8, 4)
                self._workflow_bar_layout.setSpacing(6)
            else:
                self._workflow_bar_layout.setContentsMargins(10, 8, 10, 8)
                self._workflow_bar_layout.setSpacing(10)
        button_size = 32 if compact else 48
        icon_size = QSize(14, 14) if compact else QSize(18, 18)
        if hasattr(self, "global_settings_button"):
            self.global_settings_button.setFixedSize(button_size, button_size)
            self.global_settings_button.setIconSize(icon_size)
        if hasattr(self, "workflow_reset_button"):
            self.workflow_reset_button.setFixedSize(button_size, button_size)
            self.workflow_reset_button.setIconSize(icon_size)
        if hasattr(self, "language_button"):
            self.language_button.setFixedSize(button_size, button_size)
            self.language_button.setIconSize(icon_size)
        if hasattr(self, "workflow_compact_button"):
            self.workflow_compact_button.setFixedSize(button_size, button_size)
            self.workflow_compact_button.setIconSize(icon_size)
            self.workflow_compact_button.setIcon(FIF.DOWN if compact else FIF.UP)
            self._refresh_workflow_tool_labels()

    def _save_all_settings(self) -> Path:
        """把界面上的值收进 ``settings`` 并落盘。

        **界面还没灌过设置时只落盘、不收集**：``_build_ui`` 期间任何一个页面都可能
        叫到这里（音频分离页建后端时就会），那时界面上全是默认值，一收集就把用户
        上次的配置整份冲掉 —— 而 ``_load_settings_into_ui`` 排在 ``_build_ui``
        后面，随后那次"加载"读到的已经是被自己冲掉的那份。

        这一段照样落盘：页面在构造期间写进 ``settings`` 的东西（比如分离页的
        ``pymss`` 命名空间）该存还是要存，只是不能拿空界面去覆盖别人的字段。
        """
        if self._settings_loaded:
            self.settings.output_name_mode = self.output_name_mode_value
            self.settings.on_name_template = self.on_name_template_value
            self.settings.off_name_template = self.off_name_template_value
            self.settings.ffmpeg_dir = self.ffmpeg_dir_text
            self.collect_page_settings()
        self._sync_lyrics_timing_host_paths()
        self._capture_window_geometry_into_settings()
        return save_app_settings(self.settings)

    def _capture_window_geometry_into_settings(self) -> None:
        """把当前窗口几何与最大化/全屏状态写进 settings，供下次启动恢复。

        挂在 :meth:`_save_all_settings` 上而不是 ``closeEvent``：页面构建期
        也会走到保存路径，那时窗口还没显示、几何是默认值，采了会把刚加载的
        持久化几何冲掉 —— 所以用 ``_startup_geometry_applied`` 把首帧显示前
        的保存全部跳过。同时这也让更新强退（不走 ``closeEvent``）能带上几何。
        """
        if not self._startup_geometry_applied or self._macos_fullscreen_transition:
            return
        state = self.windowState()
        geo = _valid_window_geometry(self._last_normal_geometry)
        if geo is None and not state & (
            Qt.WindowState.WindowMaximized
            | Qt.WindowState.WindowFullScreen
            | Qt.WindowState.WindowMinimized
        ):
            # 兜底：move/resize 事件尚未跑过时直接读当前几何（仅窗口化态可靠）。
            live = self.geometry()
            geo = _valid_window_geometry((live.x(), live.y(), live.width(), live.height()))
        if geo is None:
            return
        self.settings.window_geometry = [geo[0], geo[1], geo[2], geo[3]]
        self.settings.window_maximized = bool(state & Qt.WindowState.WindowMaximized)
        self.settings.window_fullscreen = _supports_native_fullscreen() and bool(
            state & Qt.WindowState.WindowFullScreen
        )

    def _bind_shortcuts(self) -> None:
        # Ctrl+S 是跨模块的（对齐导出 / 打轴保存），留在外壳；
        # 其余三个只在波形对齐页有意义，由页面自己绑。
        self.shortcut_export = QShortcut(QKeySequence("Ctrl+S"), self)
        self.shortcut_export.activated.connect(self._handle_export_or_save_shortcut)
        # Alt+Enter 切换最大化；小键盘回车是另一个键，一起绑上。
        from krok_helper.workbench_titlebar import toggle_maximized

        self.shortcuts_toggle_maximized = []
        for sequence in ("Alt+Return", "Alt+Enter"):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(lambda: toggle_maximized(self))
            self.shortcuts_toggle_maximized.append(shortcut)
        self._sync_workflow_shortcut_scope()

    def _sync_workflow_shortcut_scope(self) -> None:
        if not hasattr(self, "shortcut_export"):
            return
        align_active = self.active_module == WORKFLOW_WAVEFORM_ALIGN
        timing_active = self.active_module == WORKFLOW_LYRICS_TIMING
        align_page = getattr(self, "align_page", None)
        if align_page is not None:
            align_page.sync_shortcut_scope(align_active)
        self.shortcut_export.setEnabled(align_active or timing_active)

    def _focused_widget_is_text_input(self) -> bool:
        widget = QApplication.focusWidget()
        return isinstance(widget, (QLineEdit, QPlainTextEdit, QComboBox, QDoubleSpinBox))

    def _handle_export_or_save_shortcut(self) -> None:
        if self.active_module == WORKFLOW_LYRICS_TIMING:
            lyrics_timing_page = getattr(self, "lyrics_timing_page", None)
            if lyrics_timing_page is not None and hasattr(lyrics_timing_page, "trigger_save"):
                lyrics_timing_page.trigger_save()
            return
        if self.active_module != WORKFLOW_WAVEFORM_ALIGN or self._focused_widget_is_text_input():
            return
        align_page = getattr(self, "align_page", None)
        if align_page is not None:
            align_page.trigger_export()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if (
            watched is getattr(self, "page_stack", None)
            and event.type() == QEvent.Type.Resize
        ):
            bar = getattr(self, "_loading_bar", None)
            if bar is not None:
                bar.resize(event.size().width(), bar.height())
        return super().eventFilter(watched, event)


    @staticmethod
    def _lyrics_timing_has_data(timing_page: object) -> bool:
        """判断嵌入的 SUG 打轴模块当前是否已有数据。

        满足任一条件即视为有数据：
        - 存在未保存修改（``has_unsaved_changes()`` 为真）
        - 当前项目已有歌词行
        - 已打开或保存过正式的 ``.sug`` 项目文件
        - 已加载音频或原始媒体文件
        """
        dirty_checker = getattr(timing_page, "has_unsaved_changes", None)
        if callable(dirty_checker):
            try:
                if dirty_checker():
                    return True
            except Exception:
                logging.getLogger(__name__).warning(
                    "检查歌词打轴模块未保存状态失败", exc_info=True
                )
                return True

        store = getattr(timing_page, "_store", None)
        editor = getattr(timing_page, "editorInterface", None)
        project = getattr(store, "project", None)
        if project is None:
            project = getattr(editor, "_project", None)
        tracks = getattr(project, "tracks", None) or ()
        if len(tracks) > 1 or any(t.axis_groups or t.sentences for t in tracks):
            return True
        if project is not None and bool(getattr(project, "sentences", None)):
            return True

        if store is not None:
            save_path = getattr(store, "save_path", None)
            if save_path:
                is_temp = getattr(store, "is_temp_save_path", None)
                try:
                    if not (callable(is_temp) and is_temp()):
                        return True
                except Exception:
                    return True
            if getattr(store, "audio_path", None) or getattr(
                store, "original_media_path", None
            ):
                return True

        if editor is not None and getattr(editor, "_audio_file_path", None):
            return True

        return False

    @staticmethod
    def _lyrics_timing_is_parsing_lyrics(timing_page: object) -> bool:
        editor = getattr(timing_page, "editorInterface", None)
        file_loader = getattr(editor, "_file_loader", None)
        return getattr(file_loader, "_lyric_thread", None) is not None

    @staticmethod
    def _lyrics_timing_is_analyzing_rubies(timing_page: object) -> bool:
        """The host import starts SUG's automatic ruby analysis in the background."""
        editor = getattr(timing_page, "editorInterface", None)
        checker = getattr(editor, "is_ruby_analysis_in_progress", None)
        if not callable(checker):
            return False
        try:
            return bool(checker())
        except Exception:
            logging.getLogger(__name__).warning("检查注音分析状态失败", exc_info=True)
            return False

    def _finish_import_lyrics_to_timing(
        self, timing_page: object, lyrics: TimingLyrics, *, mode: str = "create"
    ) -> None:
        if callable(getattr(timing_page, "import_lyric_tracks", None)):
            main, translation = lyrics.original, lyrics.translation
            kwargs = {}
            if main is None and mode != "append":
                # SUG requires a main track when creating or replacing a project.
                main, translation = translation, None
                kwargs["main_name"] = "中文翻译"
            signal = timing_page.lyric_tracks_import_finished

            def finished(success, message, _track_ids):
                signal.disconnect(finished)
                self._lyrics_tracks_pending = False
                if success:
                    self._show_module(WORKFLOW_LYRICS_TIMING)
                else:
                    show_fluent_error(self, _shell_text("导入到打轴失败：\n{error}", error=message))

            self._lyrics_tracks_pending = True
            signal.connect(finished)
            try:
                accepted = timing_page.import_lyric_tracks(
                    main=main, translation=translation, mode=mode, **kwargs
                )
            except Exception as exc:
                finished(False, str(exc), [])
                return
            if not accepted:
                finished(False, timing_page.last_lyric_tracks_import_error, [])
            return
        try:
            imported = bool(timing_page.import_lyrics_from_text(lyrics.original or lyrics.translation))
        except Exception as exc:
            show_fluent_error(self, _shell_text("导入到打轴失败：\n{error}", error=exc))
            return
        if not imported:
            return
        self._show_module(WORKFLOW_LYRICS_TIMING)

    def _create_fresh_lyrics_timing_project_and_import(
        self, timing_page: object, lyrics: TimingLyrics
    ) -> None:
        """新建干净的 SUG 空项目，再导入歌词并切到打轴页。"""
        editor = getattr(timing_page, "editorInterface", None)
        file_loader = getattr(editor, "_file_loader", None)
        create_fresh = getattr(file_loader, "create_fresh_project", None)
        if callable(create_fresh):
            try:
                create_fresh(inherit_audio=False)
            except Exception as exc:
                logging.getLogger(__name__).exception("新建歌词打轴项目失败")
                show_fluent_error(self, _shell_text("新建打轴项目失败：\n{error}", error=exc))
                return
        else:
            store = getattr(timing_page, "_store", None)
            load_project = getattr(store, "load_project", None)
            if not callable(load_project):
                show_fluent_error(
                    self, _shell_text("打轴模块不支持新建空项目，无法继续导入。")
                )
                return
            try:
                from strange_uta_game.backend.application import ProjectService

                load_project(ProjectService().create_project(), audio_path=None)
            except Exception as exc:
                logging.getLogger(__name__).exception("新建歌词打轴项目失败")
                show_fluent_error(self, _shell_text("新建打轴项目失败：\n{error}", error=exc))
                return

        KrokHelperQtApp._finish_import_lyrics_to_timing(
            self, timing_page, lyrics
        )

    def _save_lyrics_timing_then_import_fresh(
        self, timing_page: object, lyrics: TimingLyrics
    ) -> None:
        """先异步保存当前 SUG 项目，保存成功后新建空项目并导入歌词。"""
        if getattr(self, "_lyrics_timing_import_waiting_for_save", False):
            return

        finished_signal = getattr(timing_page, "project_save_finished", None)
        failed_signal = getattr(timing_page, "project_save_failed", None)
        trigger_save = getattr(timing_page, "trigger_save", None)
        if (
            finished_signal is None
            or failed_signal is None
            or not callable(trigger_save)
        ):
            show_fluent_error(
                self, _shell_text("歌词打轴模块不支持保存完成通知，无法在保存后新建项目。"), title=_shell_text("无法保存项目"),
            )
            return

        # 极端情况：用户仅加载了音频/视频而尚未创建 Project 对象时，
        # 先补建继承该音频的 Project，使 trigger_save() 可以正常弹出保存框。
        store = getattr(timing_page, "_store", None)
        if store is not None and getattr(store, "project", None) is None:
            editor = getattr(timing_page, "editorInterface", None)
            file_loader = getattr(editor, "_file_loader", None)
            create_fresh = getattr(file_loader, "create_fresh_project", None)
            if callable(create_fresh):
                has_audio = bool(
                    getattr(store, "audio_path", None)
                    or getattr(store, "original_media_path", None)
                    or getattr(editor, "_audio_file_path", None)
                )
                if has_audio and editor is not None:
                    editor._preserve_audio_on_project_load = True
                try:
                    create_fresh(inherit_audio=has_audio)
                except Exception as exc:
                    if editor is not None:
                        editor._preserve_audio_on_project_load = False
                    logging.getLogger(__name__).exception("准备待保存打轴项目失败")
                    show_fluent_error(self, localized_processing_message(exc), title=_shell_text("保存项目失败"))
                    return

        self._lyrics_timing_import_waiting_for_save = True

        def disconnect_callbacks() -> None:
            self._lyrics_timing_import_waiting_for_save = False
            for signal, callback in (
                (finished_signal, on_saved),
                (failed_signal, on_failed),
            ):
                try:
                    signal.disconnect(callback)
                except (TypeError, RuntimeError):
                    pass

        def on_saved(_path: str) -> None:
            disconnect_callbacks()
            QTimer.singleShot(
                0,
                lambda: KrokHelperQtApp._create_fresh_lyrics_timing_project_and_import(
                    self, timing_page, lyrics
                ),
            )

        def on_failed(message: str) -> None:
            disconnect_callbacks()
            show_fluent_error(self, message, title=_shell_text("保存项目失败"))

        finished_signal.connect(on_saved)
        failed_signal.connect(on_failed)
        try:
            started = bool(trigger_save())
        except Exception as exc:
            disconnect_callbacks()
            logging.getLogger(__name__).exception("发起歌词打轴项目保存失败")
            show_fluent_error(self, localized_processing_message(exc), title=_shell_text("保存项目失败"))
            return
        if not started:
            # 未命名项目取消了「保存」对话框，或当前已有保存任务在进行中。
            disconnect_callbacks()

    def _import_current_lyrics_to_timing(self, lyrics: TimingLyrics | None = None) -> None:
        """把歌词检索页选中的那条交给第 4 步打轴。

        在检索页冻结当前筛选结果，分轴导入时保留原文、译文各自的时间。
        已有打轴工程时可保存后新建、覆盖或追加。
        """
        from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import fluent_choice

        if getattr(self, "_lyrics_timing_import_waiting_for_save", False) or getattr(
            self, "_lyrics_timing_export_waiting_for_save", False
        ):
            show_fluent_info(self, _shell_text("正在保存当前打轴项目，请等待保存完成后再试。"))
            return
        if getattr(self, "_lyrics_tracks_pending", False):
            show_fluent_info(self, _shell_text("打轴模块正在解析歌词，请稍后再试。"))
            return
        if lyrics is None:
            lyrics = self.lyrics_page.tracks_for_timing()
            if lyrics is None:
                return
            if lyrics.original and lyrics.translation:
                choice = fluent_choice(
                    self, _shell_text("导入歌词"),
                    _shell_text("这首歌有中文译文。要将原文和译文分别导入两条歌词轴吗？"),
                    (_shell_text("原文和译文分轴"), _shell_text("仅当前预览"), _shell_text("取消")),
                )
                if choice == 1:
                    lyrics = lyrics.preview_only()
                elif choice != 0:
                    return
        lyrics_timing_page = getattr(self, "lyrics_timing_page", None)
        loader = getattr(self, "_page_loader", None)
        if lyrics_timing_page is None and loader is not None:
            loader.request(
                WORKFLOW_LYRICS_TIMING, lambda: self._import_current_lyrics_to_timing(lyrics)
            )
            return
        batch = callable(getattr(lyrics_timing_page, "import_lyric_tracks", None))
        if not batch and (
            (lyrics.original and lyrics.translation)
            or not hasattr(lyrics_timing_page, "import_lyrics_from_text")
        ):
            show_fluent_error(self, _shell_text("打轴模块尚未准备好，无法导入歌词。"))
            return
        if KrokHelperQtApp._lyrics_timing_is_parsing_lyrics(lyrics_timing_page):
            show_fluent_info(self, _shell_text("打轴模块正在解析歌词，请稍后再试。"))
            return
        if KrokHelperQtApp._lyrics_timing_is_analyzing_rubies(lyrics_timing_page):
            show_fluent_info(self, _shell_text("打轴模块正在分析注音，请稍后再试。"))
            return

        mode = "create"
        if KrokHelperQtApp._lyrics_timing_has_data(lyrics_timing_page):
            buttons = [_shell_text("保存后新建项目"), _shell_text("直接覆盖")]
            if batch:
                buttons.append(_shell_text("追加为新轴"))
            buttons.append(_shell_text("取消"))

            choice = fluent_choice(
                self,
                _shell_text("打轴模块已有数据"),
                _shell_text("保存后新建项目会先保存当前工程。直接覆盖会替换所有歌词轴和分组。追加为新轴会保留现有内容。")
                if batch else _shell_text(
                    "歌词打轴模块当前已有项目数据，继续导入将影响现有内容。\n"
                    "请选择处理方式：\n\n"
                    "· 保存后新建项目：先保存当前打轴项目，再新建空项目并导入新歌词\n"
                    "· 直接覆盖：不保存当前项目，直接用新歌词覆盖当前歌词内容\n"
                    "· 取消：中止本次导入，保留现有内容"
                ),
                tuple(buttons),
                default=0,
            )
            if choice == 0:
                KrokHelperQtApp._save_lyrics_timing_then_import_fresh(
                    self, lyrics_timing_page, lyrics
                )
                return
            if choice == 1:
                mode = "replace"
            elif batch and choice == 2:
                # Media may already be loaded before SUG has created a project.
                store = getattr(lyrics_timing_page, "_store", None)
                mode = "create" if store is not None and store.project is None else "append"
            else:
                return

        KrokHelperQtApp._finish_import_lyrics_to_timing(
            self, lyrics_timing_page, lyrics, mode=mode
        )

    def _set_panel_enabled(self, panel: QWidget, enabled: bool):
        for w in panel.findChildren(QWidget):
            w.setEnabled(enabled)

    def _load_settings_into_ui(self) -> None:
        self._loading_settings_into_ui = True
        # 收集方向在这之前一律禁止，见 :meth:`_save_all_settings`。
        self._settings_loaded = False
        self.set_ffmpeg_dir(Path(self.settings.ffmpeg_dir) if self.settings.ffmpeg_dir.strip() else None)
        self.set_output_name_mode(self.settings.output_name_mode)
        self.set_output_name_templates(self.settings.on_name_template, self.settings.off_name_template)
        align_page = getattr(self, "align_page", None)
        if align_page is not None:
            align_page.load_settings()
        lyrics_page = getattr(self, "lyrics_page", None)
        if lyrics_page is not None:
            lyrics_page.restore_preferences()
        self._loading_settings_into_ui = False
        self._settings_loaded = True

    def _install_single_click_combo_behavior(self, combo: QComboBox) -> None:
        popup_view = getattr(combo, "view", None)
        if not callable(popup_view):
            return
        view = popup_view()
        if view is None:
            return
        view.pressed.connect(lambda index, combo=combo: self._handle_combo_popup_pressed(combo, index.row()))

    def _handle_combo_popup_pressed(self, combo: QComboBox, row: int) -> None:
        if row < 0 or row >= combo.count():
            return
        combo.setCurrentIndex(row)
        hide_popup = getattr(combo, "hidePopup", None)
        if callable(hide_popup):
            hide_popup()

    def _sync_ffmpeg_labels(self) -> None:
        page = getattr(self, "hires_page", None)
        if page is not None:
            page.set_ffmpeg_dir_text(self.ffmpeg_dir_text)
        align_page = getattr(self, "align_page", None)
        if align_page is not None:
            align_page.refresh_media_info()

    def set_ffmpeg_dir(self, path: Path | None) -> None:
        self.ffmpeg_dir_text = str(path) if path is not None else ""
        self.settings.ffmpeg_dir = self.ffmpeg_dir_text
        self._sync_ffmpeg_labels()
        self._sync_lyrics_timing_host_paths()

    def _notify_settings_corruption_if_any(self) -> None:
        """启动后若检测到上次 settings.json 损坏，弹一个红框告知用户。

        ``load_app_settings`` 在解析失败时会把坏文件备份成 ``settings.json.corrupt-<ts>``
        并把路径记到 :func:`consume_corruption_backup`；这里把它取出来展示，让
        v3.0.x 那种「全空配置」事故不再被用户默默吃掉。
        """
        backup = getattr(self, "_settings_corruption_backup", None)
        if backup is None:
            return
        self._settings_corruption_backup = None
        # Fluent 对话框没有 informativeText 那一层，正文直接拼在一起。
        show_fluent_warning(
            self,
            _shell_text(
                "检测到上次的配置文件 settings.json 损坏，已使用默认值重建。\n\n"
                "原文件已备份到：\n{backup}\n\n"
                "打轴模块的设置 / 词典 / 演唱者 / 网络词典缓存如丢失，可在「全局设置 → 工具 → 打轴模块数据导入」从原 StrangeUtaGame 目录或备份中恢复。",
                backup=backup,
            ),
        )

    def _check_lyrics_timing_crash_recovery(self) -> None:
        """启动时让嵌入的歌词打轴模块检查闪退恢复文件。

        若发现待恢复的临时文件，先切到歌词打轴模块（让用户看到上下文），
        再弹出"是否恢复"对话框。用户拒绝时停留在该模块，由用户自行返回。
        """
        page = getattr(self, "lyrics_timing_page", None)
        loader = getattr(self, "_page_loader", None)
        if page is None and loader is not None and not loader.closed:
            try:
                pending = may_have_timing_recovery(self.settings.lyrics_timing)
            except Exception:
                logging.getLogger(__name__).warning("检查恢复目录失败", exc_info=True)
                pending = True
            if pending:
                loader.request(WORKFLOW_LYRICS_TIMING, self._check_lyrics_timing_crash_recovery)
            return
        if page is None or not hasattr(page, "check_crash_recovery"):
            return
        try:
            has_pending = bool(
                hasattr(page, "has_pending_crash_recovery")
                and page.has_pending_crash_recovery()
            )
        except Exception:
            return
        if not has_pending:
            return
        self._show_module(WORKFLOW_LYRICS_TIMING)
        try:
            page.check_crash_recovery(dialog_parent=self)
        except Exception:
            pass

    def _check_subtitle_render_crash_recovery(self) -> None:
        """Let the embedded subtitle module handle pending recovery snapshots."""
        page = getattr(self, "subtitle_render_page", None)
        loader = getattr(self, "_page_loader", None)
        if page is None and loader is not None and not loader.closed:
            try:
                root = get_settings_path().parent / "subtitle_render_recovery"
                if not root.is_dir():
                    return
                from krok_helper.subtitle_render.project.recovery import ProjectRecoveryPolicy
                pending = ProjectRecoveryPolicy(root).scan().requires_attention
            except Exception:
                logging.getLogger(__name__).warning("检查恢复目录失败", exc_info=True)
                pending = True
            if pending:
                loader.request(WORKFLOW_SUBTITLE_RENDER, self._check_subtitle_render_crash_recovery)
            return
        if page is None or not hasattr(page, "check_crash_recovery"):
            return
        try:
            has_pending = bool(
                hasattr(page, "has_pending_crash_recovery")
                and page.has_pending_crash_recovery()
            )
        except Exception:
            logging.getLogger(__name__).warning(
                "检查字幕项目恢复数据失败", exc_info=True
            )
            return
        if not has_pending:
            return
        self._show_module(WORKFLOW_SUBTITLE_RENDER)
        try:
            page.check_crash_recovery(dialog_parent=self)
        except Exception:
            logging.getLogger(__name__).warning(
                "处理字幕项目恢复数据失败", exc_info=True
            )

    def _sync_ai_separation_timeout(self) -> None:
        from strange_uta_game.backend.application.ai_timing import separation

        seconds = self.settings.ai_separation_timeout_minutes * 60
        if self._ai_timing_host is not None:
            self._ai_timing_host.stall_timeout_s = seconds
        # 第 2 步未配置时走内置分离。当前 SUG 只提供进程级的无输出时限。
        separation._STALL_KILL_S = seconds

    def _build_ai_timing_host(self):
        """构建注入 SUG「AI 打轴」的宿主能力（阶段 G 嵌入契约）。

        失败时返回 None——SUG 回落 standalone 默认配置，绝不阻塞工作台启动。
        """
        try:
            from krok_helper.audio_processing.separation.ai_timing_host import (
                KaraokeAiTimingHost,
            )

            separation_page = getattr(self, "audio_separation_page", None)
            if getattr(separation_page, "backend", None) is None:
                return None

            def _open_separation_page():
                # SUG AI 打轴引导「去音频分离」：切到第 2 步并选中分离页签
                if not hasattr(self, "audio_processing_page"):
                    self._page_loader.request(WORKFLOW_WAVEFORM_ALIGN, _open_separation_page)
                    return
                self._show_module(WORKFLOW_WAVEFORM_ALIGN)
                wrapper = getattr(self, "audio_processing_page", None)
                switch_tab = getattr(wrapper, "switch_tab", None)
                if callable(switch_tab):
                    from krok_helper.audio_processing.page import TAB_SEPARATION

                    switch_tab(TAB_SEPARATION)

            # 传 getter 而非实例：PyMSS/MSST 模式切换会整体替换后端对象
            cache_root = get_settings_path().parent / "lyrics_timing_cache"
            return KaraokeAiTimingHost(
                lambda: separation_page.backend,
                cache_root,
                page=separation_page,
                navigate=_open_separation_page,
            )
        except Exception:
            logging.getLogger(__name__).warning(
                "构建 AI 打轴宿主能力失败，SUG 将使用独立默认配置", exc_info=True
            )
            return None

    def _sync_lyrics_timing_host_paths(self) -> None:
        """Inject host-managed runtime settings into the embedded timing module."""
        cache_dir = get_settings_path().parent / "lyrics_timing_cache"
        os.environ["SUG_CACHE_DIR"] = str(cache_dir)
        os.environ["SUG_LOGS_DIR"] = str(get_settings_path().parent / "lyrics_timing_logs")

        bridge = getattr(self, "lyrics_timing_settings_bridge", None)
        if bridge is None:
            bridge = KrokHelperSettingsBridge(self.settings, self._save_all_settings)
        bridge.inject_host_managed_settings(self.settings.lyrics_timing)

        timing_page = getattr(self, "lyrics_timing_page", None)
        setting_interface = getattr(timing_page, "settingInterface", None)
        settings = setting_interface.get_settings() if setting_interface is not None else None
        if settings is None and getattr(self, "_timing_settings_primed", False):
            from strange_uta_game.frontend.settings.app_settings import AppSettings as TimingSettings
            settings = TimingSettings(provider=bridge)
        if settings is not None:
            settings.reload()

    def _reload_lyrics_timing_settings(self) -> bool:
        """Reload imported SUG data without rebuilding the embedded timing page."""
        timing_page = getattr(self, "lyrics_timing_page", None)
        if timing_page is None and getattr(self, "_page_loader", None) is not None:
            self._sync_lyrics_timing_host_paths()
            return True
        setting_interface = getattr(timing_page, "settingInterface", None)
        reload_from_disk = getattr(setting_interface, "reload_from_disk", None)
        store = getattr(timing_page, "_store", None)
        notify = getattr(store, "notify", None)
        if not callable(reload_from_disk) or not callable(notify):
            return False

        try:
            reload_from_disk()
            settings_changed = getattr(setting_interface, "settings_changed", None)
            emit = getattr(settings_changed, "emit", None)
            if callable(emit):
                emit()
            notify("settings")
            return True
        except Exception:
            logging.getLogger(__name__).warning(
                "导入 SUG 配置后热刷新失败，将在重启后生效", exc_info=True
            )
            return False

    def set_output_name_mode(self, mode: str) -> None:
        if mode == OUTPUT_NAME_MODE_VIDEO_NAME:
            mode = OUTPUT_NAME_MODE_TEMPLATE
            self.set_output_name_templates(DEFAULT_ON_NAME_TEMPLATE, DEFAULT_OFF_NAME_TEMPLATE)
        if mode not in {OUTPUT_NAME_MODE_FIXED, OUTPUT_NAME_MODE_TEMPLATE}:
            raise ProcessingError(_shell_text("不支持的输出命名模式: {mode}", mode=mode))
        self.output_name_mode_value = mode

    def set_output_name_templates(self, on_template: str, off_template: str) -> None:
        self.on_name_template_value = on_template
        self.off_name_template_value = off_template

    def _build_media_info(self, path: Path | None, label: str) -> str:
        if path is None:
            return f"{label}: {tr('Workflow', '时长未知')}"
        cache_key = path.expanduser()
        cached_duration = self._media_duration_cache.get(cache_key)
        if cached_duration is not None:
            return f"{label}: {cached_duration}"
        try:
            ffprobe_path = find_tool("ffprobe.exe", self._resolve_ffmpeg_dir())
            info = probe_media(ffprobe_path, path)
        except Exception as exc:  # noqa: BLE001
            from krok_helper.media_tools import report_missing_tool

            report_missing_tool(exc)
            return f"{label}: {tr('Workflow', '时长未知')}"
        duration_text = format_media_duration(info.duration)
        self._media_duration_cache[cache_key] = duration_text
        return f"{label}: {duration_text}"

    def _check_for_workbench_update_on_startup(self) -> None:
        settings = ensure_updater_settings(self.settings)
        self._start_workbench_update_check(manual=False, updater_settings=settings)

    def _start_workbench_update_check(
        self,
        *,
        manual: bool,
        updater_settings: UpdaterSettings | None = None,
        status_label: QLabel | None = None,
        trigger_button: QPushButton | None = None,
    ) -> None:
        settings = updater_settings or UpdaterSettings.load(self.settings)
        if not manual and (not settings.enabled or not settings.check_on_startup):
            return
        if self._update_checker is not None:
            return
        if status_label is not None:
            set_update_status(status_label, "正在检查更新…")
        if trigger_button is not None:
            trigger_button.setEnabled(False)
        checker = UpdateChecker(settings, manual=manual, parent=self)
        self._update_checker = checker

        def finish(result: object) -> None:
            if self._update_checker is checker:
                self._update_checker = None
            # The settings dialog may have closed while the request was in flight.
            from PyQt6 import sip

            if trigger_button is not None and not sip.isdeleted(trigger_button):
                trigger_button.setEnabled(True)
            live_label = status_label if status_label is not None and not sip.isdeleted(status_label) else None
            self._handle_workbench_update_result(
                result,
                manual=manual,
                checker_settings=settings,
                status_label=live_label,
            )

        checker.finished.connect(finish)
        checker.start()

    def _handle_workbench_update_result(
        self,
        result: object,
        *,
        manual: bool,
        checker_settings: UpdaterSettings,
        status_label: QLabel | None = None,
    ) -> None:
        if not isinstance(result, CheckResult):
            if manual:
                show_fluent_error(self, _shell_text("检查更新失败：返回结果无效。"))
            return
        # 手动检查可以使用设置页里的草稿；检查结束只记录检测结果。
        if result.ok and not result.skipped_due_to_cooldown:
            saved = UpdaterSettings.load(self.settings)
            saved.last_check_at = checker_settings.last_check_at
            saved.last_seen_version = checker_settings.last_seen_version
            saved.save(self.settings)
        if result.skipped_due_to_cooldown:
            if status_label is not None:
                set_update_status(status_label, "当前版本 v{version}", version=APP_VERSION)
            return
        if not result.ok:
            if status_label is not None:
                set_update_status(status_label, "检查更新失败。")
            if manual:
                details = "\n".join(
                    f"[{'OK' if not err else 'FAIL'}] {source} - {url}\n{localized_update_text(err)}"
                    for source, url, err in result.attempts
                )
                error = localized_update_text(result.error)
                show_fluent_error(self, f"{error}\n\n{details}" if details else error)
            return
        if not result.has_update or result.release is None:
            if status_label is not None:
                remote = result.release.version if result.release is not None else APP_VERSION
                set_update_status(status_label, "已是最新版本。当前 v{version}，远端 v{remote}。", version=APP_VERSION, remote=remote)
            elif manual:
                show_fluent_info(self, _shell_text("当前已经是最新版本：v{version}", version=APP_VERSION))
            return
        if status_label is not None:
            set_update_status(status_label, "发现新版本 v{version}", version=result.release.version)
        self._show_workbench_update_dialog(result, checker_settings)

    def _show_workbench_update_dialog(self, result: CheckResult, settings: UpdaterSettings) -> None:
        release = result.release
        if release is None:
            return
        dialog = WorkbenchUpdateDialog(
            release,
            local_version=APP_VERSION,
            source_order=settings.source_order,
            download_candidates=result.download_candidates,
            all_releases=result.all_releases,
            parent=self,
        )
        dialog.exec()

        if dialog.user_choice == "skip":
            saved = UpdaterSettings.load(self.settings)
            saved.skipped_version = release.version
            saved.save(self.settings)
            return
        if dialog.user_choice not in ("update", "manual"):
            return
        if dialog.remember_source:
            saved = UpdaterSettings.load(self.settings)
            saved.source_order = dialog.source_order
            saved.save(self.settings)
            self._settings_dialogs.source_order_saved.emit(saved.source_order)
        if dialog.user_choice == "manual":
            return

        # 仅移动所选来源，保留检查阶段的原始 URL、校验值和代理节点内部顺序。
        launch_settings = replace(settings, source_order=dialog.source_order)
        candidates = sorted(result.download_candidates, key=lambda item: item[0] != dialog.source_order[0])
        if candidates:
            first_source, first_url = candidates[0]
            result = replace(result, download_candidates=candidates, primary_source=first_source, primary_url=first_url)
        self._launch_workbench_updater(result, launch_settings)

    def _launch_workbench_updater(self, result: CheckResult, settings: UpdaterSettings | None = None) -> None:
        active_labels = self._active_update_task_labels()
        if active_labels:
            show_fluent_info(
                self,
                _shell_text("以下任务仍在运行，请等待完成或取消后再更新：\n{tasks}",
                           tasks=_shell_text("、").join(active_labels)),
            )
            return
        if not result.release or not result.download_candidates:
            show_fluent_error(self, _shell_text("缺少更新下载信息，请到项目发布页手动下载。"))
            return
        settings = settings or UpdaterSettings.load(self.settings)
        if sys.platform == "darwin":
            self._launch_macos_updater(result, settings)
            return
        try:
            from krok_helper.updater import installer
            from krok_helper.updater.progress_window import UpdateProgressWindow
            from krok_helper.updater.worker import LaunchUpdaterWorker
        except Exception as exc:  # noqa: BLE001
            show_fluent_error(self, _shell_text("无法加载更新器：\n{error}", error=exc))
            return
        if not installer.is_updater_available():
            show_fluent_info(self, _shell_text("缺少 Updater.exe。请到项目发布页手动下载最新版本。"))
            return
        from krok_helper.network import resolve_proxy

        info, _proxies = resolve_proxy(settings.proxy_mode, settings.proxy_manual_url)
        proxy_url = info.url if info is not None and info.is_valid else ""
        plan = installer.LaunchPlan(
            app_dir=installer.find_app_dir(),
            app_exe_name=installer.find_app_exe_name(),
            target_version=result.release.version,
            target_tag=result.release.tag,
            asset_name=result.primary_asset_name,
            download_urls=[(source, url) for source, url in result.download_candidates],
            proxy_url=proxy_url,
            # GitHub API 的 asset digest：让 Updater 的全量兜底校验不依赖
            # 运行时再拉 .sha256 旁车文件（代理不稳时可能拉取失败）。
            expected_sha256=result.primary_sha256,
            locale=self.settings.ui_language,
            ui_font_families=tuple(QApplication.font().families()),
        )

        # launch_updater 内部的 Updater.exe 自更新会发起网络下载（数秒到数十秒），
        # 放到后台线程执行，主线程用进度窗给用户反馈并支持取消。
        progress_win = UpdateProgressWindow(self)
        progress_win.show()
        worker = LaunchUpdaterWorker(plan, parent=self)
        self._update_launch_worker = worker  # 防 GC
        self._update_progress_win = progress_win  # 防 GC

        worker.progress.connect(progress_win.update_from_text, Qt.ConnectionType.QueuedConnection)
        progress_win.cancelled.connect(worker.request_cancel)

        def _on_launch_done(launch_result: object) -> None:
            self._update_launch_worker = None
            self._update_progress_win = None
            progress_win.finish()
            lr = launch_result
            if getattr(lr, "reason", "") == "用户取消更新":
                return
            if not getattr(lr, "launched", False):
                reason = localized_update_text(getattr(lr, "reason", _shell_text("未知错误")))
                show_fluent_error(
                    self, _shell_text("无法启动 Updater：\n{reason}", reason=reason)
                )
                return
            self.request_force_quit()

        worker.done.connect(_on_launch_done, Qt.ConnectionType.QueuedConnection)
        worker.start()

    def _launch_macos_updater(self, result: CheckResult, settings: UpdaterSettings | None = None) -> None:
        if getattr(self, "_macos_updater", None) is not None:
            return
        try:
            from krok_helper.updater.macos_controller import MacUpdateController

            controller = MacUpdateController(
                self,
                can_install=lambda: not self._active_update_task_labels(),
                prepare_relaunch=self._prepare_macos_update_relaunch,
                verify_recovery=lambda: KrokHelperQtApp._verify_macos_update_recovery(self),
            )
            self._macos_updater = controller

            def finished(error: str) -> None:
                self._macos_updater = None
                if error:
                    show_fluent_error(self, error)

            controller.finished.connect(finished)
            # 清单和差分包单独生成 URL，需要沿用本次全量包的选源设置。
            controller.start(result, settings or UpdaterSettings.load(self.settings))
        except Exception as exc:
            self._macos_updater = None
            error = localized_update_text(error_detail(exc))
            show_fluent_error(self, _shell_text("无法启动 macOS 更新器：\n{error}", error=error))

    def _verify_macos_update_recovery(self) -> None:
        """Require fresh recovery writes before accepting installation.

        The application-modal progress window prevents further user edits until
        handoff. SUG's best-effort flush hides errors, so use its raising parser
        API without modifying submodule sources.
        """
        page = getattr(self, "lyrics_timing_page", None)
        store = getattr(page, "_store", None)
        if store is not None and store.dirty:
            from strange_uta_game.backend.infrastructure.persistence.sug_io import SugProjectParser

            for thread in (store._save_thread, store._bg_save_thread):
                if thread is not None and thread.isRunning() and not thread.wait(3000):
                    raise ProcessingError(_shell_text("歌词打轴项目仍在保存，请稍后重试更新。"))
            try:
                SugProjectParser.save(
                    store.project, str(store.get_temp_path()),
                    nicokara_tags=store._get_nicokara_tags_for_save(),
                    media_path=store.get_saveable_media_path(),
                )
            except Exception as exc:
                raise ProcessingError(_shell_text("无法保存歌词打轴恢复数据：{error}", error=exc)) from exc
        subtitle = getattr(self, "subtitle_render_page", None)
        if subtitle is not None and not subtitle.flush_unsaved():
            raise ProcessingError(_shell_text("无法保存字幕项目恢复数据，请检查磁盘空间和写入权限。"))

    def _prepare_macos_update_relaunch(self) -> None:
        """Sparkle owns termination; only persist and stop resources here."""
        self._force_quitting_for_update = True
        self._prepare_force_quit_for_update()

    def _resolve_output_name_mode(self) -> str:
        if self.output_name_mode_value not in {OUTPUT_NAME_MODE_FIXED, OUTPUT_NAME_MODE_TEMPLATE}:
            raise ProcessingError(_shell_text("输出命名模式无效，请重新选择。"))
        return self.output_name_mode_value

    def _resolve_output_name_templates(self, *, require_valid: bool) -> tuple[str, str]:
        on_template = self.on_name_template_value or DEFAULT_ON_NAME_TEMPLATE
        off_template = self.off_name_template_value or DEFAULT_OFF_NAME_TEMPLATE
        if require_valid:
            on_template = validate_output_name_template(on_template, _shell_text("原唱"))
            off_template = validate_output_name_template(off_template, _shell_text("伴奏"))
        return on_template, off_template

    def _resolve_ffmpeg_dir(self) -> Path | None:
        if not self.ffmpeg_dir_text.strip():
            return None
        path = Path(self.ffmpeg_dir_text).expanduser()
        if not path.is_dir():
            raise ProcessingError(_shell_text("所选 ffmpeg 目录无效，请重新选择。"))
        return path

    def request_force_quit(self) -> None:
        """Release embedded resources, then guarantee process exit for Updater."""

        if getattr(self, "_force_quitting_for_update", False):
            return
        self._force_quitting_for_update = True

        try:
            self.close()
        except Exception:
            pass
        # Use a Python timer rather than a QTimer: QApplication.quit() can stop
        # the Qt event loop while a non-Qt worker still keeps the process alive.
        # Schedule only after closeEvent has synchronously flushed recovery data
        # and released BASS resources.
        _schedule_hard_process_exit()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _prepare_force_quit_for_update(self) -> None:
        """Persist recoverable state and release SUG/BASS before updater handoff."""

        if getattr(self, "_update_exit_prepared", False):
            return
        self._update_exit_prepared = True
        settings_dialogs = getattr(self, "_settings_dialogs", None)
        if settings_dialogs is not None:
            settings_dialogs.flush_theme_save()

        align_page = getattr(self, "align_page", None)
        if align_page is not None:
            align_page.stop_preview()
        KrokHelperQtApp._shutdown_audio_merge(self)
        if not self._shutdown_audio_separation(timeout_ms=3000):
            logging.getLogger(__name__).warning(
                "更新强制退出前停止 PyMSS 服务失败"
            )
        try:
            self._save_all_settings()
        except Exception:
            pass

        for attr_name in ("lyrics_timing_page", "subtitle_render_page"):
            page = getattr(self, attr_name, None)
            flush_unsaved = getattr(page, "flush_unsaved", None) if page is not None else None
            if flush_unsaved is not None:
                try:
                    flush_unsaved()
                except Exception:
                    logging.getLogger(__name__).warning(
                        "强制退出前保存 %s 恢复数据失败", attr_name, exc_info=True
                    )

        # 更新不会逐个关闭页面，复用普通退出的登录和字幕资源收尾。
        KrokHelperQtApp._release_embedded_page_workers(self)

        # Update handoff has no save/discard decision: flush_unsaved() wrote the
        # only recoverable copy. Normal close cleanup would delete that copy.
        lyrics_page = getattr(self, "lyrics_timing_page", None)
        if lyrics_page is not None:
            KrokHelperQtApp._release_lyrics_timing_resources(lyrics_page)

    def closeEvent(self, event) -> None:  # noqa: N802
        settings_dialogs = getattr(self, "_settings_dialogs", None)
        if settings_dialogs is not None and settings_dialogs.media_tools_busy():
            show_fluent_info(self, _shell_text("FFmpeg 安装或检测仍在运行，请等待完成后再退出。"))
            event.ignore()
            return
        if getattr(self, "_force_quitting_for_update", False):
            self._prepare_force_quit_for_update()
            super().closeEvent(event)
            return
        subtitle_page = getattr(self, "subtitle_render_page", None)
        subtitle_busy = False
        audio_separation_page = getattr(self, "audio_separation_page", None)
        audio_separation_busy = False
        try:
            subtitle_busy = bool(
                subtitle_page is not None
                and hasattr(subtitle_page, "is_busy")
                and subtitle_page.is_busy()
            )
        except Exception:
            subtitle_busy = False
        try:
            audio_separation_busy = bool(
                audio_separation_page is not None
                and hasattr(audio_separation_page, "is_busy")
                and audio_separation_page.is_busy()
            )
        except Exception:
            audio_separation_busy = False
        if self._running_background_tasks() or subtitle_busy:
            show_fluent_info(self, _shell_text("当前后台任务仍在运行，请等待完成后再关闭窗口。"))
            event.ignore()
            return
        if audio_separation_busy and not ask_fluent_confirm(
            self,
            _shell_text("音频分离任务仍在运行。现在退出会停止当前任务并关闭工作台启动的 PyMSS 服务，外部服务中的请求可能仍会继续。是否停止任务并退出？"),
            yes_text=_shell_text("停止任务并退出"),
        ):
            event.ignore()
            return
        align_page = getattr(self, "align_page", None)
        if align_page is not None:
            align_page.stop_preview()
        if not self._shutdown_project_modules(event):
            return
        if not self._shutdown_audio_separation():
            show_fluent_warning(
                self,
                _shell_text("PyMSS 服务未能正常停止，请稍后重试或先在音频分离页面停止服务。"),
            )
            event.ignore()
            return
        if settings_dialogs is not None:
            settings_dialogs.flush_theme_save()
        try:
            self._save_all_settings()
        except Exception:
            pass
        self._release_embedded_page_workers()
        super().closeEvent(event)

    def _release_embedded_page_workers(self) -> None:
        """Release embedded-page background workers before Qt destroys parents.

        Embedded pages are plain child widgets: the main window's ``close()`` never
        delivers ``closeEvent`` to them, so their own teardown hooks must be called
        from the host or live QThreads/QMediaPlayers get destroyed while running.
        """
        loader = getattr(self, "_page_loader", None)
        if loader is not None:
            loader.stop()
        download_page = getattr(self, "video_download_page", None)
        shutdown_login = getattr(download_page, "shutdown_login", None)
        if callable(shutdown_login):
            shutdown_login()
        subtitle_page = getattr(self, "subtitle_render_page", None)
        shutdown = (
            getattr(subtitle_page, "shutdown_for_host_exit", None)
            if subtitle_page is not None
            else None
        )
        if callable(shutdown):
            try:
                shutdown()
            except Exception:
                logging.getLogger(__name__).warning(
                    "字幕视频生成页收尾失败", exc_info=True
                )

    def _shutdown_audio_separation(self, *, timeout_ms: int = 5000) -> bool:
        """Stop the managed PyMSS backend without touching external services."""
        page = getattr(self, "audio_separation_page", None)
        shutdown = getattr(page, "shutdown", None) if page is not None else None
        if not callable(shutdown):
            return True
        try:
            result = shutdown(timeout_ms=timeout_ms)
            return result is not False
        except Exception:
            logging.getLogger(__name__).warning(
                "停止 PyMSS 服务失败", exc_info=True
            )
            return False

    def _shutdown_project_modules(self, event) -> bool:
        """Confirm all dirty embedded projects, then release module resources."""
        if not KrokHelperQtApp._confirm_unsaved_projects(self, event):
            return False
        KrokHelperQtApp._finalize_lyrics_timing_shutdown(self)
        KrokHelperQtApp._shutdown_audio_merge(self)
        return True

    def _shutdown_audio_merge(self) -> None:
        """音频合成页与升降调页受控收尾：停播放、清预览临时文件。"""
        for name in ("audio_merge_page", "audio_pitch_page"):
            page = getattr(self, name, None)
            if page is None:
                continue
            try:
                page.shutdown()
            except Exception:
                logging.getLogger(__name__).warning("%s 收尾失败", name, exc_info=True)

    def _confirm_unsaved_projects(self, event, pages=None, *, purpose: str = "exit") -> bool:
        from krok_helper.subtitle_render.contracts import SubtitleProjectState

        candidates = pages or (
            (_shell_text("歌词打轴"), getattr(self, "lyrics_timing_page", None)),
            (_shell_text("字幕视频生成"), getattr(self, "subtitle_render_page", None)),
        )
        dirty_pages: list[tuple[str, object]] = []
        for label, page in candidates:
            if page is None:
                continue
            try:
                state_factory = getattr(page, "project_state", None)
                state = state_factory() if callable(state_factory) else None
                if state is not None and hasattr(state, "dirty"):
                    dirty = bool(state.dirty)
                    status_factory = getattr(state, "status_text", None)
                    if isinstance(state, SubtitleProjectState):
                        status = _subtitle_status_text(state) if state.has_project else None
                    else:
                        status = status_factory() if callable(status_factory) else None
                    if status:
                        label = _shell_text("{label}（{status}）", label=label, status=status)
                else:
                    dirty = bool(
                        hasattr(page, "has_unsaved_changes")
                        and page.has_unsaved_changes()
                    )
            except Exception:
                try:
                    dirty = bool(
                        hasattr(page, "has_unsaved_changes")
                        and page.has_unsaved_changes()
                    )
                except Exception:
                    dirty = False
            if dirty:
                dirty_pages.append((label, page))

        if not dirty_pages:
            return True

        from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import fluent_choice

        question = (
            _with_project_folder_note(
                _shell_text("重新开始将清空前 6 步的当前素材与结果，并新建打轴和字幕项目。已生成的文件、设置和 B 站投稿草稿会保留，上传会继续。\n\n以下项目有未保存的更改：\n\n{projects}\n\n要如何处理这些更改？",
                            projects="\n".join(f"• {label}" for label, _page in dirty_pages))
            )
            if purpose == "reset"
            else _shell_text("以下项目有未保存的更改：\n\n{projects}\n\n是否在退出前全部保存？",
                             projects="\n".join(f"• {label}" for label, _page in dirty_pages))
        )
        choice = fluent_choice(
            self,
            _shell_text("未保存的更改"),
            question,
            (
                (_shell_text("保存并重新开始"), _shell_text("放弃并重新开始"), _shell_text("取消"))
                if purpose == "reset"
                else (_shell_text("全部保存"), _shell_text("全部放弃"), _shell_text("取消"))
            ),
            default=0,
        )

        if choice not in (0, 1):
            if event is not None:
                event.ignore()
            return False

        if choice == 1:
            for _label, page in dirty_pages:
                discard = getattr(page, "discard_unsaved", None)
                if callable(discard):
                    try:
                        discard()
                    except Exception:
                        logging.getLogger(__name__).warning(
                            "放弃嵌入项目更改失败", exc_info=True
                        )
                        if purpose == "reset":
                            return False
                else:
                    # SUG's current embedding contract has no public discard API.
                    # Clear its dirty flag before the child closeEvent runs;
                    # otherwise embedded closeEvent would recreate a recovery file
                    # after the user explicitly chose to discard the changes.
                    store = getattr(page, "_store", None)
                    if store is not None and hasattr(store, "_dirty"):
                        try:
                            store._dirty = False
                        except Exception:
                            logging.getLogger(__name__).warning(
                                "清除歌词打轴未保存状态失败", exc_info=True
                            )
                            if purpose == "reset":
                                return False
            if purpose == "reset":
                try:
                    remaining = any(page.has_unsaved_changes() for _label, page in dirty_pages)
                except Exception:
                    logging.getLogger(__name__).warning("检查放弃后的项目状态失败", exc_info=True)
                    remaining = True
                if remaining:
                    show_fluent_error(self, _shell_text("无法确认项目的保存状态，请稍后重试。"))
                    return False
            return True

        for label, page in dirty_pages:
            if not KrokHelperQtApp._save_project_page_for_close(self, label, page):
                if event is not None:
                    event.ignore()
                return False
        return True

    def _save_project_page_for_close(self, label: str, page: object) -> bool:
        """Save one embedded page and wait for SUG's asynchronous save result."""
        trigger_save = getattr(page, "trigger_save", None)
        if not callable(trigger_save):
            show_fluent_error(self, _shell_text("{label}模块无法保存当前项目。", label=label))
            return False

        store = getattr(page, "_store", None)
        started_signal = getattr(store, "save_started", None) if store is not None else None
        finished_signal = getattr(store, "save_finished", None) if store is not None else None
        error_signal = getattr(store, "save_error", None) if store is not None else None
        supports_async_wait = all(
            signal is not None
            for signal in (started_signal, finished_signal, error_signal)
        )

        state = {"started": False, "finished": False, "error": None, "timeout": False}

        def on_started(_path: str) -> None:
            state["started"] = True

        def on_finished(_path: str) -> None:
            state["finished"] = True

        def on_error(error: str) -> None:
            state["error"] = error

        if supports_async_wait:
            started_signal.connect(on_started)
            finished_signal.connect(on_finished)
            error_signal.connect(on_error)

        try:
            result = trigger_save()
            if result is False:
                return False

            if supports_async_wait and state["started"] and not (
                state["finished"] or state["error"]
            ):
                deadline = time.monotonic() + 120.0
                while not (state["finished"] or state["error"]):
                    if time.monotonic() >= deadline:
                        state["timeout"] = True
                        break
                    QApplication.processEvents()
                    time.sleep(0.01)

            if state["timeout"]:
                show_fluent_error(
                    self,
                    _shell_text("等待{label}项目保存完成超时，工作台将保持打开。", label=label),
                )
                return False
            if state["error"]:
                return False

            try:
                return not bool(
                    hasattr(page, "has_unsaved_changes")
                    and page.has_unsaved_changes()
                )
            except Exception:
                return bool(state["finished"] or result is True)
        except Exception as exc:
            show_fluent_error(self, _shell_text("{label}项目保存失败：\n{error}", label=label, error=exc))
            return False
        finally:
            if supports_async_wait:
                for signal, slot in (
                    (started_signal, on_started),
                    (finished_signal, on_finished),
                    (error_signal, on_error),
                ):
                    try:
                        signal.disconnect(slot)
                    except (TypeError, RuntimeError):
                        pass

    def _shutdown_lyrics_timing(self, event) -> bool:
        """Compatibility wrapper retained for existing host integration tests."""
        page = getattr(self, "lyrics_timing_page", None)
        if page is None:
            return True
        if not KrokHelperQtApp._confirm_unsaved_projects(
            self, event, ((_shell_text("歌词打轴"), page),)
        ):
            return False
        KrokHelperQtApp._finalize_lyrics_timing_shutdown(self)
        return True

    def _finalize_lyrics_timing_shutdown(self) -> None:
        """Clean SUG recovery files only after save/discard has been resolved."""
        page = getattr(self, "lyrics_timing_page", None)
        if page is None:
            return
        store = getattr(page, "_store", None)
        cleanup = getattr(store, "cleanup_temp_files", None) if store is not None else None
        if cleanup is not None:
            try:
                cleanup()
            except Exception:
                pass
        KrokHelperQtApp._release_lyrics_timing_resources(page)

    @staticmethod
    def _release_lyrics_timing_resources(page) -> None:
        if getattr(page, "_krok_helper_resources_released", False):
            return
        try:
            setattr(page, "_krok_helper_resources_released", True)
        except Exception:
            pass

        editor = getattr(page, "editorInterface", None)
        release_editor = getattr(editor, "release_resources", None) if editor is not None else None
        if release_editor is not None:
            try:
                release_editor()
                return
            except Exception:
                pass

        timing_service = getattr(page, "_timing_service", None)
        release_timing = getattr(timing_service, "release", None) if timing_service is not None else None
        if release_timing is not None:
            try:
                release_timing()
                return
            except Exception:
                pass

        audio_engine = getattr(page, "_audio_engine", None)
        release_engine = getattr(audio_engine, "release", None) if audio_engine is not None else None
        if release_engine is not None:
            try:
                release_engine()
            except Exception:
                pass


_GLOBAL_EXCEPTHOOK_INSTALLED = False


def _install_global_excepthook() -> None:
    """把 GUI 线程上未捕获的异常转成可见的错误弹窗，而不是让 PySide6 直接
    abort 进程（表现为闪退）。Qt 槽函数里抛出的 Python 异常无法穿过 C++ 事件
    循环，默认会终止程序；这里兜底成对话框 + 标准 excepthook 打印。"""
    global _GLOBAL_EXCEPTHOOK_INSTALLED
    if _GLOBAL_EXCEPTHOOK_INSTALLED:
        return
    previous_hook = sys.excepthook

    def hook(exc_type, exc_value, exc_tb):
        if not getattr(previous_hook, "_karaoke_studio_logging_hook", False):
            logging.getLogger(__name__).critical(
                "GUI 事件处理发生未捕获异常",
                exc_info=(exc_type, exc_value, exc_tb),
            )
        try:
            previous_hook(exc_type, exc_value, exc_tb)
        except Exception:
            pass
        try:
            app = QApplication.instance()
            if app is not None:
                for widget in app.topLevelWidgets():
                    if not isinstance(widget, KrokHelperQtApp):
                        continue
                    page = getattr(widget, "subtitle_render_page", None)
                    flush_unsaved = getattr(page, "flush_unsaved", None)
                    if callable(flush_unsaved):
                        try:
                            flush_unsaved()
                        except Exception:
                            logging.getLogger(__name__).warning(
                                "未处理异常后写字幕恢复数据失败", exc_info=True
                            )
                show_fluent_error(
                    None,
                    _shell_text("发生未处理的错误，操作已中断：\n\n{kind}: {error}", kind=exc_type.__name__, error=exc_value),
                )
        except Exception:
            pass

    sys.excepthook = hook
    _GLOBAL_EXCEPTHOOK_INSTALLED = True
