"""字幕视频渲染主窗口（Sayatoo 风格 + 顶部工作区导航 + 拖拽加载）。

照搬 SUG（lyrics_timing/.../frontend/main_window.py）的双模式骨架：

- ``SubtitleRenderWindow(embedded=False)`` — 默认 standalone
- ``SubtitleRenderWindow.for_embedding(parent, settings_provider, workflow_context)``
  — 嵌入工作台

UI 顶层结构（工作区导航居中放在项目命令栏）：

  ┌──────────────────────────────────────────────────────┐
  │  项目命令栏             [预览] [导出]                 │
  │  ┌─────────┬──────────────┬──────────────┐          │
  │  │ 左·歌词 │ 中·预览       │ 右·属性 tab │          │
  │  │(拖.sug/.lrc) + transport│              │          │
  │  ├─────────┴──────────────┴──────────────┤          │
  │  │ 底·字幕轨道                            │          │
  │  └─────────────────────────────────────────┘          │
  └──────────────────────────────────────────────────────┘

三个素材区均接受拖拽 + 点击浏览（详见 :mod:`drop_panel`）。
"""

from __future__ import annotations

from functools import wraps
from copy import deepcopy
from dataclasses import asdict, dataclass, fields as dataclass_fields, replace
from itertools import chain
from math import isfinite
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from ..settings.save_runtime import AppPreferenceSaveRuntime, value_snapshot
import time
from typing import Any, Callable, Collection, Optional, TYPE_CHECKING

if TYPE_CHECKING:  # 只为类型标注，运行时不引入宿主包，保持模块可独立运行
    from krok_helper.workflow_host import SubtitleVideoSink

from PyQt6.QtCore import (
    QEventLoop,
    QThread,
    QTimer,
    QUrl,
    Qt,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import (
    QColor,
    QDesktopServices,
    QImage,
    QKeySequence,
    QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QDialog,
    QHBoxLayout,
    QLabel,
    QSplitter,
    QStackedWidget,
    QToolTip,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    DropDownPushButton,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    RoundMenu,
    TitleLabel,
)

from krok_helper.background_throttle import UiActivityGuard, ui_active
from krok_helper.errors import ProcessingError
from krok_helper.messages import exception_message
from krok_helper.localization import LocalizedText, bind_text, localized_processing_message, refresh_bound_text
from .render_text import RenderProgressTip, file_filter, progress_text, project_status_text, render_text, show_status
from .properties.property_panel import retranslate_properties
from .properties.titles.board import TitleContext
from krok_helper.ffmpeg import find_tool, probe_media
from krok_helper.models import MediaInfo
from krok_helper.notifications import play_completion_sound
from krok_helper.qfluent_compat import (
    apply_qfluent_menu_lifetime_patch,
    apply_qfluent_tooltip_parent_patch,
)
from krok_helper.project_folder import current_project_folder
from krok_helper.settings import (
    get_settings_path, load_app_settings, read_ffmpeg_directory, read_nvenc_ffmpeg_directory,
    read_timing_collection, save_app_settings,
)
from krok_helper.subtitle_render.domain.background import (
    BackgroundMotion,
    BackgroundSource,
    ImagePlacement,
    background_sequence_frame_path,
    count_image_sequence_frames,
    infer_image_sequence_pattern,
    normalize_sequence_fps,
)
from krok_helper.subtitle_render.domain.roll import (
    RollSegmentConfig,
    build_roll_timeline,
    effective_roll_ms,
    roll_config_with_defaults,
    roll_defaults_from_dict,
    roll_audio_source_path,
    roll_segment_has_audio,
    shift_style_title_overlays,
)
from krok_helper.subtitle_render.engine.export.encoder_select import (
    CODEC_H264,
    CODEC_HEVC,
    CPU_PRESETS,
    DEFAULT_CPU_PRESET,
    DEFAULT_QUALITY,
    DEFAULT_VIDEO_BITRATE_MBPS,
    ENCODER_AUTO,
    ENCODER_CPU,
    ENCODER_NVENC,
    ENCODER_QSV,
    auto_encoder_probes,
    ffmpeg_path_for_encoder,
    migrate_encoding_defaults,
    normalize_encoder_mode,
    normalize_quality,
    normalize_encoding_parallelism,
    normalize_video_bitrate_mbps,
    probe_encoder_mode,
    probe_kind,
    resolve_encoder_mode,
    unused_gpu_reminder,
)
from krok_helper.subtitle_render.engine.export import encoder_probe
from krok_helper.subtitle_render.engine.layout.page.assignment import (
    apply_layout_to_page,
    assign_layout_to_all,
    auto_assign_layouts_by_page,
)
from krok_helper.subtitle_render.engine.layout.display.diagnostics import (
    LayoutMarginWarning,
    LayoutTimingDiagnostic,
    layout_pass,
)
from krok_helper.subtitle_render.engine.layout.line_locator import line_locators
from krok_helper.subtitle_render.engine.layout.display.schedule import single_line_display_windows
from krok_helper.subtitle_render.engine.layout.display.timeline_display import (
    TimelineDisplay,
    timeline_display_for_style as project_timeline_display,
)
from krok_helper.subtitle_render.engine.render_progress import (
    render_progress_scope,
    yield_to_gui,
)
from krok_helper.subtitle_render.engine.value_signature import (
    line_band_layout_fields,
    lyric_layout_style_signature,
    value_signature,
)
from krok_helper.subtitle_render.frontend.preview.preview_progress import (
    LAYOUT_STAGE_SPANS,
    RENDER_STAGE_LABELS,
    render_progress_reporter,
)
from krok_helper.subtitle_render.engine.style.title_semantics import (
    drop_hidden_title_rows,
    freeze_title_text,
    resolve_title_text,
    title_template_rows,
)
from krok_helper.subtitle_render.engine.layout.page.plan import (
    build_legacy_page_plan,
    build_page_plan,
    delete_boundary,
    insert_boundary,
    move_page_boundary,
    normalize_page_plan,
    page_plan_has_manual_changes,
    project_page_plan_to_legacy_fields,
    reflow_pages_for_layout_capacity,
    resolve_page_plan,
)
from krok_helper.subtitle_render.engine.export.render_job import (
    OUTPUT_FORMAT_MP4,
    RenderJob,
)
from krok_helper.subtitle_render.sources.guide_symbols import GuideSymbolImportError
from krok_helper.subtitle_render.frontend.workflow.background_tasks import (
    _AudioVisualizerPrepareWorker,
    _WorkerBenchmarkWorker,
    _MediaProbeWorker,
    _N3ImportWorker,
    _RollMediaLoadWorker,
    _RollRefreshWorker,
)
from krok_helper.subtitle_render.frontend.workflow.export_runtime import (
    ExportRuntimeCallbacks,
    ExportRuntimeController,
    ExportRuntimeHandles,
)
from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import (
    fluent_choice,
    fluent_error,
    fluent_get_fps,
    fluent_info,
    fluent_question,
    fluent_warning,
)
from krok_helper.subtitle_render.frontend.dialogs.workspace_dialogs import (
    GuideSymbolSettingsDialog as _GuideSymbolSettingsDialog,
    LayoutIssue as _LayoutIssue,
    LayoutIssuesDialog as _LayoutIssuesDialog,
    SubtitleLoadingSettingsDialog as _SubtitleLoadingSettingsDialog,
    TimingIssue as _TimingIssue,
    layout_issue_icon as _layout_issue_icon,
)
from krok_helper.subtitle_render.frontend.widgets.font_loading import font_list_loading_overlay
from krok_helper.subtitle_render.frontend.properties.color_controls import (
    _select_color,
)
from krok_helper.subtitle_render.frontend.dialogs.guide_replacement import (
    GuideBitmapSettingsDialog,
    GuidePrefixMatch,
    GuidePrefixReplaceDialog,
    import_guide_image,
    choose_guide_role_scheme,
    guide_symbol_from_bitmap_dialog,
    last_bitmap_settings,
    remember_bitmap_settings,
    replacement_symbol_for_match,
)
from krok_helper.subtitle_render.frontend.workflow.import_controller import (
    N3ProjectImportController,
)
from krok_helper.subtitle_render.frontend.workflow.export_controller import (
    ExportJobController,
    ExportJobInputs,
)
from krok_helper.subtitle_render.frontend.workflow.export_view import (
    EXPORT_DIR_CUSTOM,
    EXPORT_DIR_SOURCE_VIDEO,
    EXPORT_FORMAT_CHOICES,
    EXPORT_FORMAT_SUFFIX_LABELS,
    EXPORT_PREVIEW_DEFAULT_WIDTH as _EXPORT_PREVIEW_DEFAULT_WIDTH,
    EXPORT_PREVIEW_MIN_WIDTH as _EXPORT_PREVIEW_MIN_WIDTH,
    ExportLocationDialog as _ExportLocationDialog,
    ExportMonitorView as _ExportMonitorView,
    ExportWorkspaceView,
    export_preview_width as _export_preview_width,
    format_elapsed_seconds as _format_elapsed_seconds,
    format_eta_seconds as _format_eta_seconds,
    format_warning_lines as _format_warning_lines,
    nearest_existing_directory,
    physical_preview_size as _physical_preview_size,
    scaled_preview_pixmap as _scaled_preview_pixmap,
    sync_export_preset_enabled,
    sync_export_quality_controls,
)
from krok_helper.subtitle_render.engine.export.io_paths import is_remote_path
from krok_helper.subtitle_render.engine.export.export_command import (
    untagged_video_color_params,
    wide_gamut_conversion_filter,
)
from krok_helper.subtitle_render.frontend.editor.edit_history import (
    redo_edit,
    undo_edit,
)
from krok_helper.subtitle_render.frontend.preview.playback import (
    PlaybackController,
    unified_player_enabled,
)
from krok_helper.subtitle_render.frontend.preview.player_window import (
    AspectRatioBox as _AspectRatioBox,
    PreviewPlayerWindow,
    WindowEdgeGrip as _WindowEdgeGrip,
    fit_size_to_aspect,
)
from krok_helper.subtitle_render.frontend.preview.workspace import (
    PreviewWorkspaceView,
)
from krok_helper.subtitle_render.frontend.preview.preview_media import decode_background_image
from krok_helper.subtitle_render.frontend.preview.preview_panel import PreviewPanel
from krok_helper.subtitle_render.frontend.preview.transport_bar import TransportBar
from krok_helper.subtitle_render.frontend.preview.roll_audition import RollAudition
from krok_helper.subtitle_render.frontend.preview.roll_preview import (
    remember_roll_preview_frame,
)
from krok_helper.subtitle_render.frontend.preview.preview_options import (
    gpu_preview_enabled,
)
from krok_helper.subtitle_render.frontend.preview.preview_quality import (
    DEFAULT_PREVIEW_QUALITY,
    normalize_preview_quality,
)
from krok_helper.subtitle_render.frontend.preview.preview_controller import (
    PreviewDurationController,
    PreviewPreferenceController,
    PreviewWindowController,
)
from krok_helper.subtitle_render.frontend.project.project_commands import (
    ProjectCommandController,
    ProjectSaveAction,
    project_file_is_present,
    project_location_unavailable,
)
from krok_helper.subtitle_render.frontend.project.project_autosave import (
    ProjectAutoSaveRuntime,
    RecoverySaveRequest,
)
from krok_helper.subtitle_render.frontend.project.project_recovery import (
    ProjectRecoveryController,
)
from krok_helper.subtitle_render.frontend.dialogs.roll_defaults import (
    RollDefaultsDialog as _RollDefaultsDialog,
)
from krok_helper.subtitle_render.frontend.project.project_settings import (
    AutoSaveSettingsDialog as _AutoSaveSettingsDialog,
)
from krok_helper.subtitle_render.frontend.project.recent_projects import (
    RecentProjectsController,
)
from krok_helper.subtitle_render.frontend.project.source_watch import (
    SourceReadout,
    SourceReloadDisposition,
    SourceReloadPreparation,
    SubtitleSourceWatchRuntime,
    WatchedSubtitleState as _WatchedSubtitleState,
    normalized_source_path,
    read_sug_source,
    read_track_source,
    subtitle_source_digest,
    subtitle_source_key,
)
from krok_helper.subtitle_render.frontend.project.line_group_import import prepare_line_group_import
from krok_helper.subtitle_render.frontend.project.tasks import (
    ProjectIoGuard,
    ProjectTaskCanceled,
    ProjectTaskRunner,
    ProjectTaskScope,
    ProjectTaskTimeout,
)
from krok_helper.subtitle_render.project.load import (
    ProjectLoadPlan,
    apply_track_project_data,
)
from krok_helper.subtitle_render.settings.screen import (
    ScreenSettings,
    SCREEN_FPS_OPTIONS,
    match_screen_preset_key,
    match_canvas_size_key,
    screen_settings_from_dict,
    screen_settings_to_dict,
    resolve_source_screen,
    SOURCE_SCREEN_MODES,
)
from krok_helper.subtitle_render.frontend.widgets.workspace_switcher import WorkspaceSwitcher
from krok_helper.subtitle_render.domain.line_effects import LineEffects
from krok_helper.subtitle_render.domain.timing import (
    VISUAL_DIRECTION_DEFAULTS,
    assign_role_to_track_rows,
    remap_track_role_labels,
    GuideSymbol,
    SourceLineGroup,
    SubtitleLoadingSettings,
    TimingLine,
    TimingTrack,
    guide_symbol_has_visual,
    guide_symbol_replaces_prefix,
    guide_symbol_replacement_count,
    guide_symbol_role_labels,
    guide_symbol_with_role_labels,
    timing_line_start_ms,
)
from krok_helper.subtitle_render.serialization.timing import (
    guide_symbol_to_dict,
    line_animation_override_to_dict,
    subtitle_loading_settings_from_dict,
    subtitle_loading_settings_to_dict,
)
from krok_helper.subtitle_render.domain.models import (
    SCANLINE_SHAPE_FIELDS,
    SHADOW_BEFORE_FIELDS, STROKE_BLUR_FIELDS, STROKE_BEFORE_BLUR_FIELDS,
    assign_role_to_title_rows,
    DEFAULT_EXPORT_NAME_TEMPLATE,
    DEFAULT_OUTPUT_NAME_SUFFIX,
    PROJECT_FILE_SUFFIX,
    StylePreset,
    SubtitleStyleScheme,
    Style,
    TITLE_LAYOUT_NAME,
    TITLE_SCHEME_NAME,
    TitleOverlay,
    ensure_page_layout_defaults,
    layout_capacity,
    layout_display_name,
    layout_id_for_index,
    migrate_spacing_bindings_to_used_layouts,
    normalize_title_char_role_labels,
    remap_appearance_role_references,
    remap_particle_role_reference,
    remap_scanline_role_reference,
    remap_title_char_role_labels,
    rescale_font_sizes,
    rescale_layout_sizes,
    rescale_scheme_font_sizes,
    style_for_track,
    style_from_dict,
    style_to_dict,
    title_line_units,
    title_uniform_role_label,
    TRACK_TIMING_FIELDS,
)
from krok_helper.subtitle_render.n3.font_catalog import (
    get_n3_font_catalog,
    missing_style_font_references,
    normalize_style_font_families,
)
from krok_helper.subtitle_render.settings.factory_style import factory_style
from krok_helper.subtitle_render.settings.layout_presets import (
    DANGLING_TITLE_LAYOUT_INDEX,
    LayoutPreset,
    default_layout_presets,
    layout_order_from_settings,
    layout_presets_from_dict as _layout_presets_from_dict,
    layout_presets_to_dict as _layout_presets_to_dict,
    make_layout_id,
    rescale_preset_layout,
    style_for_new_project,
)
from krok_helper.subtitle_render.settings.property_controllers import (
    LayoutCatalogController,
)
from krok_helper.subtitle_render.settings.preferences import (
    AppOutputPreferenceValues,
    AppPreferenceSaveInput,
    EffectViewPreferences,
    LoadedAppPreferences,
    BUILTIN_SCHEME_STYLE_FIELDS as _BUILTIN_SCHEME_STYLE_FIELDS,
    DEFAULT_AUTO_SAVE_INTERVAL_MINUTES,
    DEFAULT_PREVIEW_SPLITTER_RATIO,
    DEFAULT_PROJECT_BACKUP_COUNT,
    DISCARDED_BACKUP_RETENTION_DAYS,
    LAYOUT_DEFAULT_STYLE_FIELDS as _LAYOUT_DEFAULT_STYLE_FIELDS,
    LAYOUT_DEFAULT_VALUE_FIELDS as _LAYOUT_DEFAULT_VALUE_FIELDS,
    PARTICLE_MODULE_STYLE_FIELDS as _PARTICLE_MODULE_STYLE_FIELDS,
    SIGNAL_MODULE_STYLE_FIELDS as _SIGNAL_MODULE_STYLE_FIELDS,
    load_app_preferences,
    prepare_app_preferences,
    merge_style_preset_library,
    style_presets_from_dict as _style_presets_from_dict,
    style_presets_to_dict as _style_presets_to_dict,
)
from krok_helper.subtitle_render.project.controller import (
    SubtitleProjectController,
)
from krok_helper.subtitle_render.project.recovery import ProjectRecoveryPolicy
from krok_helper.subtitle_render.project.resources import (
    find_missing_project_resources,
)
from krok_helper.subtitle_render.project.recent import RecentProjectPolicy
from krok_helper.subtitle_render.engine.timing.timeline import track_duration_ms
from krok_helper.subtitle_render.engine.timing.auto_chorus import (
    DEFAULT_CHORUS_BEGIN_CHARS,
    DEFAULT_CHORUS_END_CHARS,
    apply_chorus_roles,
    pick_chorus_role,
)
from krok_helper.subtitle_render.frontend.dialogs.auto_chorus_dialog import AutoChorusDialog
from krok_helper.subtitle_render.n3.project_import import (
    N3_PROJECT_FILE_SUFFIX,
)
from krok_helper.subtitle_render.project.store import (
    PROJECT_SCHEMA_VERSION,
    ProjectFileRevision,
    RecoveryCandidate,
    project_output_payload,
    save_discarded_project_backup,
    save_recovery_project,
)
from krok_helper.subtitle_render.sources.loader import (
    SubtitleSourceLoader,
    SugAxisTrack,
    SugReloadTracks,
    SugSnapshot,
)
from krok_helper.subtitle_render.sources.line_groups import (
    SourceLineGroupChanged,
    detect_source_line_groups,
    select_source_line_group,
    source_line_group_from_dict,
)
from krok_helper.subtitle_render.sources.reload import (
    apply_reloaded_tracks,
    merge_reloaded_track,
)
from krok_helper.subtitle_render.sources.sug_axes import (
    AxisSlotState,
    plan_single_axis_reload,
    plan_split_axis_reload,
    combine_axis_reload_plans,
)
from krok_helper.subtitle_render.project.session import (
    ExtraSubtitleSource,
    reconcile_sug_sources,
    SubtitleProjectDocument,
    SubtitleProjectSession,
    SubtitleProjectState,
    SubtitleTrackMutation,
)
from krok_helper.subtitle_render.settings.effect_presets import (
    EFFECT_PRESET_ASSET_DIRNAME,
    EFFECT_PRESETS_SETTINGS_KEY,
    ROLE_EFFECT_PRESET_ASSET_DIRNAME,
    ROLE_EFFECT_PRESETS_SETTINGS_KEY,
    SettingsEffectPresetLibrary,
)
from krok_helper.subtitle_render.settings.store import SubtitleRenderSettingsStore
from krok_helper.subtitle_render.settings.player_styles import PLAYER_STYLES_SETTINGS_KEY, PlayerStyles
from krok_helper.subtitle_render.settings.spectrum_styles import SPECTRUM_STYLES_SETTINGS_KEY, SpectrumStyles
from krok_helper.subtitle_render.settings.title_templates import (
    SettingsTitleTemplates,
    TITLE_TEMPLATES_SETTINGS_KEY,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed, themed_container

apply_qfluent_menu_lifetime_patch()
apply_qfluent_tooltip_parent_patch()

# 作品文件夹记录「本作品手动选过的输出目录」时用的键。
SUBTITLE_EXPORT_OUTPUT_KEY = "subtitle_render"
SUBTITLE_FILTER = "SUG、LRC 等字幕文件 (*.sug *.lrc *.kra);;所有文件 (*.*)"

_UNDO_STACK_LIMIT = 200
"""撤销栈上限（字幕轨道显示/隐藏时间编辑）。"""
_PREVIEW_STYLE_REFRESH_MS = 95
"""预览重刷的纯尾沿防抖窗口：属性面板连打停止后过这么久才渲一帧。"""
_MARGIN_CHECK_DELAY_MS = 400
_ENCODER_PROBE_DELAY_MS = 4_000
"""Background hardware-encoder trial encodes start once startup work has settled."""
VIDEO_FILTER = "视频文件 (*.mp4 *.mkv *.mov *.webm *.avi *.flv);;所有文件 (*.*)"


IMAGE_FILTER = "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff);;所有文件 (*.*)"
BACKGROUND_IMAGE_FILTER = IMAGE_FILTER.replace("*.tiff)", "*.tiff *.gif)")
AUDIO_FILTER = "音频文件 (*.wav *.flac *.mp3 *.m4a *.aac *.ogg *.opus);;所有文件 (*.*)"
BACKGROUND_MEDIA_FILTER = (
    "背景素材 (*.mp4 *.mkv *.mov *.webm *.avi *.flv *.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff *.gif);;"
    + VIDEO_FILTER + ";;" + BACKGROUND_IMAGE_FILTER
)
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff", ".gif"}
PROJECT_FILTER = (
    f"字幕渲染项目 (*{PROJECT_FILE_SUFFIX} *{N3_PROJECT_FILE_SUFFIX});;"
    f"Yurika 项目 (*{PROJECT_FILE_SUFFIX});;"
    f"NicoKaraMaker3 项目 (*{N3_PROJECT_FILE_SUFFIX});;"
    "所有文件 (*.*)"
)
AUTO_SAVE_DEBOUNCE_MS = 2_000
_PERSISTED_STATE_SAVE_DEBOUNCE_MS = 1_500
"""应用级偏好落盘的空闲窗口：编辑停手后才写 settings.json。"""
AUTO_SAVE_THREAD_WAIT_MS = 3_000
# Version 3/2 (2026-12-05): GPU off now means Skia Raster everywhere. Before,
# a stored False on macOS/Linux meant the Painter renderer, so those reset.
GPU_PREVIEW_DEFAULT_VERSION = 3
GPU_EXPORT_DEFAULT_VERSION = 2
_GPU_DEFAULT_WINDOWS_KEEP = {GPU_PREVIEW_DEFAULT_VERSION: 2, GPU_EXPORT_DEFAULT_VERSION: 1}


def _gpu_default_outdated(stored: int, current: int) -> bool:
    """Whether a stored GPU toggle predates ``current`` and must take the default."""
    if stored >= current:
        return False
    # Windows choices already meant GPU or not; only reset ones older than that.
    return not (sys.platform == "win32" and stored >= _GPU_DEFAULT_WINDOWS_KEEP.get(current, current))
_RECENT_PROJECTS_SETTINGS_KEY = "recent_projects"
_MAX_RECENT_PROJECTS = 10
"""0 = 自动（最多 8）；其余值为用户显式选择的渲染进程数。"""


def _local_disk_free_gb(directory: Path) -> float | None:
    """Free space for the export footer, or ``None`` for network locations."""

    if is_remote_path(directory):
        return None
    try:
        probe = directory if directory.exists() else Path(directory.anchor or ".")
        return shutil.disk_usage(probe).free / 1024**3
    except OSError:
        return None


def _pump_paint_events() -> None:
    """Repaint the export status before a long GUI-thread preparation step."""

    app = QApplication.instance()
    if app is None:
        return
    # 不用 ExcludeUserInputEvents：Qt6 下同一标志也会压住定时器/窗口刷新
    # （Qt6 下 ExcludeUserInputEvents 连定时器一起压住），而这里要的正是重绘。
    app.processEvents()


def _tracks_window_async_refresh_supported() -> bool:
    """拖入/装配路径（``_sync_tracks_view``）的轨道窗口重算平台开关。

    样式修改路径早已全平台走 :meth:`_refresh_tracks_view_windows_async`；
    拖入 ``.sug`` 的装配路径原先在 GUI 线程同步整轨排版，大工程（≥300
    内容句）一次拖入就把 UI 线程卡 6-95s，Windows 直接标注「未响应」
    （2026-10 探针：1200 句串烧同步卡 95s，异步化后剩解析耗时）。本开
    关把该路径也切到既有后台重算。

    macOS 暂走同步旧路径：后台线程整轨排版在 mac 的 Qt 字体栈上未做真
    机验证，mac 构建也刚落地，不在未验证平台上引入新的线程行为。真机
    验证后把本函数改为恒 ``True`` 即全平台异步，调用点无需再动。
    """
    return sys.platform == "win32"



#: Sentinel returned by :meth:`SubtitleRenderWindow._run_cancelable_io` when the
#: user cancelled a standalone import (as opposed to a parse failure / None).
_IO_CANCELED = object()

#: 外部字幕源重载/监视同步的兜底时限：网络盘 hang 住时也要让在途标志落回，
#: 否则 _source_reload_suspended 会永久为真（外部源从此不再热重载）。
_SOURCE_RELOAD_TIMEOUT_S = 300.0
_WATCH_SYNC_TIMEOUT_S = 120.0
_BACKGROUND_IMAGE_TIMEOUT_S = 120.0


@dataclass(frozen=True)
class _PreparedProject:
    plan: ProjectLoadPlan
    sug_snapshots: dict[Path, SugSnapshot]


class _ProjectAssemblySuperseded(Exception):
    """A newer project action took over while assembly stages were running."""


#: 关窗时等待后台 QThread 的上限。超时的线程刻意保留引用（不析构），
#: 因为 Qt 6 在 QThread 尚在运行时析构会 qFatal。
_SHUTDOWN_THREAD_WAIT_MS = 1500
#: Cadence for advancing the loading-tooltip animation between heavy GUI
#: sub-steps (the tooltip's own rotate timer is 50 ms).
_LOAD_ANIMATION_INTERVAL_S = 0.045
_DETACHED_THREADS: list[QThread] = []


def _detach_thread(thread: QThread) -> None:
    """Keep a still-running QThread alive so Qt never aborts during teardown."""
    if thread in _DETACHED_THREADS:
        return
    logging.getLogger(__name__).warning(
        "后台线程未在关窗时限内结束，已接管其生命周期: %r", thread
    )
    try:
        # 父对象随窗口销毁时会删掉仍在运行的 QThread -> qFatal；先解除父子关系，
        # 再把引用交给模块级列表，线程结束后由自身 finished->deleteLater 收尾。
        thread.setParent(None)
    except RuntimeError:
        return
    _DETACHED_THREADS.append(thread)


def _resolve_compensation_ms(apply_compensation: bool) -> int:
    """Settings 读取留在 GUI 线程：worker 不碰 settings.py 的全局缓存。"""
    return _sug_software_compensation_ms() if apply_compensation else 0


#: Process-wide runner for call sites without a window handle (tests, standalone
#: helpers).  Windows own their own :class:`ProjectTaskRunner` so it can be shut
#: down (and its waiters released) with them.
_DEFAULT_TASK_RUNNER: Optional[ProjectTaskRunner] = None


def process_task_runner() -> ProjectTaskRunner:
    """Return the process-wide task runner, creating it on first use."""
    global _DEFAULT_TASK_RUNNER
    if _DEFAULT_TASK_RUNNER is None:
        _DEFAULT_TASK_RUNNER = ProjectTaskRunner()
    return _DEFAULT_TASK_RUNNER


def _run_project_io(work: Callable[[], Any], *, label: str = "") -> Any:
    """Run non-Qt project work off-thread, preserving the caller's error contract.

    Window call sites use :meth:`SubtitleRenderWindow._run_project_io`, which
    shares the window's task runner and cancellation scope.  This module-level
    entry exists for owners that only need the off-thread guarantee (source-watch
    helpers, tests).  Cancellation raises :class:`ProjectTaskCanceled`.
    """
    return process_task_runner().run_blocking(work, label=label)


def _suspend_source_reload(method):
    """Keep watcher callbacks outside a complete project identity transaction."""
    @wraps(method)
    def guarded(self, *args, **kwargs):
        depth = getattr(self, "_source_reload_suspend_depth", 0)
        self._source_reload_suspend_depth = depth + 1
        try:
            return method(self, *args, **kwargs)
        finally:
            self._source_reload_suspend_depth = depth
            if not depth:
                resume = getattr(self, "_resume_source_reloads", None)
                if resume is not None:
                    resume()
    return guarded


def _run_project_steps(
    steps,
    progress_cb=None,
    guard: Optional[ProjectIoGuard] = None,
    scope: Optional[ProjectTaskScope] = None,
) -> None:
    """Apply Qt-only stages on successive event-loop turns, under the shared guard.

    Progress is reported through ``progress_cb`` (the window's project-load
    ``StateToolTip``); the guard only tracks nested operations and their
    cancellation scopes, so no extra progress window is created.  ``scope`` is
    checked before every stage so a cancel between stages aborts the assembly
    even when no worker is currently running.
    """
    owner = guard if guard is not None else ProjectIoGuard()
    owns_guard = guard is None
    loop = QEventLoop()
    errors: list[BaseException] = []
    timer = QTimer()
    timer.setInterval(1)

    def advance() -> None:
        # Stop before entering a stage: it may start its own worker event loop.
        timer.stop()
        if scope is not None and scope.canceled:
            errors.append(ProjectTaskCanceled())
            loop.quit()
            return
        try:
            progress = next(steps)
            if progress_cb is not None and progress is not None:
                progress_cb(*progress)
        except StopIteration:
            loop.quit()
        except BaseException as exc:
            errors.append(exc)
            loop.quit()
        else:
            timer.start()

    timer.timeout.connect(advance)
    owner.begin(render_text("正在恢复工程界面，请稍候…"), scope)
    # 关窗/宿主强退时守卫会 quit 这个 loop，装配不会把进程挂住。
    owner.register_stage_loop(loop)
    aborted = False
    timer.start()
    try:
        loop.exec()
    finally:
        owner.unregister_stage_loop(loop)
        # 被 quit 而不是 StopIteration 退出（关窗/代际接管）：不能当作装配成功。
        aborted = owner.closed or (scope is not None and scope.canceled)
        timer.stop()
        timer.deleteLater()
        steps.close()
        owner.end()
        if owns_guard:
            owner.close_now()
    if errors:
        raise errors[0]
    if aborted:
        raise ProjectTaskCanceled()



#: 标题里跟着"用户习惯"走的字段。除条目名、标题文字、逐字角色、自定义
#: 时间段的时间（逐曲）和字体/颜色/锚点（渲染时由 ``scheme_name`` +
#: ``layout_index`` 推导的解析结果）之外，剩下的全部记忆 —— 改一次就该一直
#: 沿用，每开一个新项目重设一遍 300 → 250、「自定义」→「全程显示」很烦。
#: 尾段那两项是 ``Optional``：``None`` 表示"跟随开头"，原样记住即可。
_TITLE_PREFERENCE_FIELDS = (
    "enabled",
    "layout_index",
    "scheme_name",
    "fade_in_ms",
    "fade_out_ms",
    "tail_fade_in_ms",
    "tail_fade_out_ms",
    "show_mode",
    "head_offset_ms",
    "duration_ms",
    "tail_offset_ms",
    "tail_duration_ms",
    "scale_pct",
)

#: 上面那几项里，纯粹的时长字段（``enabled`` / ``layout_index`` 另有存取方式）。
#: 自定义时间段的淡入淡出编辑也写回这份习惯（见 ``_edited_window_fades``），
#: 新建时间段直接沿用。
_TITLE_FADE_FIELDS = (
    "fade_in_ms",
    "fade_out_ms",
    "tail_fade_in_ms",
    "tail_fade_out_ms",
)

#: 显示时段的字段（模式 + 时间偏移 + 显示时长）；自定义时间段的**时间**是
#: 逐曲的，不记——新建条目/时间段时按工程时长现铺（淡入淡出除外，见上）。
_TITLE_TIMING_FIELDS = (
    "show_mode",
    "head_offset_ms",
    "duration_ms",
    "tail_offset_ms",
    "tail_duration_ms",
)


def _edited_title_index(previous: Style, current: Style) -> Optional[int]:
    """差分定位「正在编辑的那个标题条目」。

    首个值不同的下标。增加、复制或删除条目返回 ``None``——那不是在编辑标题
    属性：新条目的时段和位置来自所选用途，被移位条目的值也不是刚改的。
    """
    previous_overlays = previous.title_overlays
    current_overlays = current.title_overlays
    if len(current_overlays) != len(previous_overlays):
        return None
    for index, (before, after) in enumerate(
        zip(previous_overlays, current_overlays)
    ):
        if before != after:
            return index
    return None


def _edited_window_fades(
    previous_title: TitleOverlay, current_title: TitleOverlay
) -> dict[str, int]:
    """自定义时间段里发生变化的淡入淡出（写回用户习惯用）。

    逐窗口比较淡入/淡出（新增的窗口视为用户刚设的值一并采纳）；时间
    （开始/结束）逐曲，不参与。返回只含变化字段的 ``{字段名: 新值}``，
    没有变化时为空 dict。
    """
    changed: dict[str, int] = {}
    for before, after in zip(
        previous_title.custom_windows, current_title.custom_windows
    ):
        if before.fade_in_ms != after.fade_in_ms:
            changed["fade_in_ms"] = max(int(after.fade_in_ms), 0)
        if before.fade_out_ms != after.fade_out_ms:
            changed["fade_out_ms"] = max(int(after.fade_out_ms), 0)
    for after in current_title.custom_windows[len(previous_title.custom_windows):]:
        changed["fade_in_ms"] = max(int(after.fade_in_ms), 0)
        changed["fade_out_ms"] = max(int(after.fade_out_ms), 0)
    return changed


# 纯上色字段：只决定用什么颜色画，不影响字形几何、行宽或演唱时间。
# 只列这些，其余一律当几何字段——将来 Style 加了新字段而忘了归类，判定会保守地
# 认为「不是纯上色」，从而照常重算，不会漏掉该更新的东西。
_PAINT_ONLY_STYLE_FIELDS: frozenset[str] = frozenset({
    "glow_concentration_sync", "glow_before_strength",
    *SHADOW_BEFORE_FIELDS, *STROKE_BLUR_FIELDS, *STROKE_BEFORE_BLUR_FIELDS,
    "base_color", "fill_color", "fill_gradient_enabled", "fill_gradient_start_color",
    "fill_gradient_end_color", "fill_gradient_angle_deg", "stroke_color", "shadow_color",
    "karaoke_colors", "ruby_color", "ruby_karaoke_colors",
    "lit_fill_color", "lit_image_path",
    "lit_stroke_color", "volume_fill_color", "volume_stroke_color",
    "volume_overlay_fill_color", "volume_overlay_stroke_color",
    # 指示灯/音量柱的纯绘制参数（大小/柱宽/闪烁/过渡/对齐/外观模式等）：
    # 灯组是行首叠加层，只在渲染期消费（render/elements/signal.py），碰撞
    # 包络也只测纯主字形 path（_display_line_horizontal_ink_rect），不反向
    # 影响排版。参与排版的只有时序字段——lit_enabled / volume_enabled
    # （lit_signal_active 决定段首行是否有信号窗口）与 duration /
    # waiting_time / time_offset（signal_lead_in_ms 决定窗口提前量）——
    # 它们刻意留在集合外，改这些仍走全量重排。
    "lit_style", "lit_number", "lit_size", "lit_appearance_mode",
    "lit_auto_size_ratio_pct", "lit_offset_x", "lit_offset_y",
    "lit_tracking", "lit_stroke_width", "lit_stroke_soften", "lit_opacity_pct",
    "lit_edge_brightness_pct", "lit_shadow", "lit_transition_mode",
    "lit_transition_ratio_pct", "lit_transition_angle_deg", "lit_transition_distance",
    "volume_appearance_mode", "volume_auto_size_ratio_pct",
    "volume_auto_column_ratio_pct", "volume_size", "volume_offset_x",
    "volume_offset_y", "volume_column_width", "volume_column_count",
    "volume_column_spacing", "volume_align", "volume_ratio", "volume_stroke_width",
    "volume_opacity_pct", "volume_flash_times", "volume_flash_duration_ratio",
    "volume_transition_ratio_pct",
    # 行背景带默认只参与绘制。计入行宽时还要比较 line_band_layout_fields。
    "line_band_enabled", "line_band_image", "line_band_fill_mode",
    "line_band_dynamic_notes_enabled",
    "line_band_static_notes_enabled",
    "line_band_cap_left_px", "line_band_cap_right_px", "line_band_mid_mode",
    "line_band_pad_top_px", "line_band_pad_bottom_px",
    "line_band_pad_left_px", "line_band_pad_right_px",
    "line_band_include_ruby", "line_band_offset_y_px", "line_band_scale_pct",
    "line_band_opacity_pct", "line_band_tint", "line_band_tint_strength_pct",
    "line_band_line_color", "line_band_clef_color", "line_band_edge_kind",
    "line_band_edge_color",
    "line_band_shadow_enabled", "line_band_shadow_color",
    "line_band_shadow_size_px",
    "line_band_shadow_spread_pct",
    "line_band_shadow_distance_px",
    "line_band_shadow_angle_deg",    "line_band_stroke_enabled", "line_band_stroke_color",
    "line_band_stroke_size_px",
    "line_band_stroke_position",
    "line_band_glow_enabled", "line_band_glow_color",
    "line_band_glow_size_px",
    "line_band_glow_spread_pct",
    "line_band_glow_range_pct",
    "line_band_edge_size_px", "line_band_edge_offset_x_px",
    "line_band_edge_offset_y_px", "line_band_edge_opacity_pct",
    "decoration_before_sync",
})
_PAINT_ONLY_SCHEME_FIELDS: frozenset[str] = frozenset({
    *SHADOW_BEFORE_FIELDS, *STROKE_BLUR_FIELDS, *STROKE_BEFORE_BLUR_FIELDS,
    "base_color", "fill_color", "fill_gradient_enabled", "fill_gradient_start_color",
    "fill_gradient_end_color", "fill_gradient_angle_deg", "stroke_color", "shadow_color",
    "ruby_color", "karaoke_colors", "ruby_karaoke_colors",
    "ruby_horizontal_gradient_with_main",
    # 装饰（阴影/发光）参数只影响绘制：跨页避让的碰撞包络按纯主字形
    # path 测量（``_display_line_horizontal_ink_rect`` ——Ruby、描边、
    # 阴影、发光全部刻意排除），装饰参数不是布局输入。
    "decoration_kind", "shadow_offset_x", "shadow_offset_y", "shadow_blur_px", "shadow_spread_px",
    "decoration_kind_before", "decoration_before_sync",
    "shadow_before_offset_x", "shadow_before_offset_y",
    "glow_radius_px", "glow_before_radius_px", "glow_after_radius_px",
    "glow_concentration_level", "glow_before_concentration_level",
    "glow_concentration_sync", "glow_strength", "glow_before_strength",
    "ruby_decoration_kind", "ruby_shadow_offset_x", "ruby_shadow_offset_y",
    "ruby_shadow_blur_px", "ruby_shadow_spread_px",
    "ruby_decoration_kind_before", "ruby_shadow_before_offset_x",
    "ruby_shadow_before_offset_y",
    "ruby_glow_radius_px", "ruby_glow_before_radius_px", "ruby_glow_after_radius_px",
    "ruby_glow_concentration_level", "ruby_glow_before_concentration_level",
})


_NON_PAINT_STYLE_FIELDS = tuple(
    field.name for field in dataclass_fields(Style)
    if field.compare and field.name not in _PAINT_ONLY_STYLE_FIELDS and field.name != "custom_style_schemes"
)
_NON_PAINT_SCHEME_FIELDS = tuple(
    field.name for field in dataclass_fields(SubtitleStyleScheme)
    if field.compare and field.name not in _PAINT_ONLY_SCHEME_FIELDS
)


def _paint_only_style_delta(previous: Style, current: Style) -> bool:
    """Compare all non-paint fields without cloning both complete role libraries."""
    if any(getattr(previous, name) != getattr(current, name) for name in _NON_PAINT_STYLE_FIELDS):
        return False
    band_fields = line_band_layout_fields(previous) | line_band_layout_fields(current)
    if any(getattr(previous, name) != getattr(current, name) for name in band_fields):
        return False
    before, after = previous.custom_style_schemes, current.custom_style_schemes
    if before is after:
        return True
    if before.keys() != after.keys():
        return False
    for name, scheme in after.items():
        original = before[name]
        if original is not scheme and any(
            getattr(original, key) != getattr(scheme, key) for key in _NON_PAINT_SCHEME_FIELDS
        ):
            return False
    return True


# 渲染专属动画字段：不进入显示窗口 / 分页 / 排版的任何输入（调度只读出入场
# 动画与时长/保护时间，见 display/schedule.py 与 layout/line/style.py）。
# 改这些字段时余白检查、轨道窗口重算与布局计划重建都可以跳过。
_RENDER_ONLY_ANIM_STYLE_FIELDS: frozenset[str] = frozenset({
    "karaoke_anim",
    "reverse_karaoke_anim",
    "scanline_enabled",
    "scanline_reverse_enabled",
    "scanline_forward_enabled",
    "scanline_width_px",
    "scanline_mode",
    "scanline_color",
    "scanline_role_name",
    "scanline_brightness_pct",
    "scanline_glow_px",
    "scanline_blend_mode",
    "wipe_feather_px",
    "post_filter_enabled",
    "post_filters",
    *VISUAL_DIRECTION_DEFAULTS,
    "scanline_effect",
    "scanline_effect_size_pct",
    "scanline_effect_count",
    "scanline_effect_speed_pct",
    "scanline_effect_life_mode",
    "scanline_effect_life_min_ms",
    "scanline_effect_life_max_ms",
    "scanline_shape",
    *SCANLINE_SHAPE_FIELDS,
    "scanline_effect_color_mode",
    "scanline_effect_color",
    "scanline_effect_color2",
    "scanline_effect_color_layers",
    "scanline_effect_role_name",
    "fx_particle_color_mode",
    "fx_particle_role_name",
    "fx_apply_to_entry_exit",
    "anim_fx_size_em",
    "anim_fx_color",
    "anim_fx_color2",
    "anim_fx_color_mode",
    "anim_fx_color_layers",
    "anim_fx_role_name",
    # 粒子物理参数（数量/尺寸/双色槽）与三段装饰档（entry_fx/exit_fx/
    # sing_fx）、描边闪光、放大曲线：纯绘制参数（值签名已剔除，IR 里随
    # 行 fx_bursts 下发），改这些走 paint 差分而不必全量重排。
    "fx_particle_size_em",
    "fx_particle_count",
    "fx_particle_speed_pct",
    "fx_particle_above_text",
    "fx_particle_life_mode",
    "fx_particle_life_min_ms",
    "fx_particle_life_max_ms",
    "fx_particle_color",
    "fx_particle_color2",
    "fx_particle_color_layers",
    "anim_fx_speed_pct",
    "entry_fx",
    "exit_fx",
    "sing_fx",
    "karaoke_stroke_flash",
    "stroke_flash_strength_pct",
    "stroke_flash_color",
    "zoom_pulse_curve_level",
    "zoom_pulse_peak_pct",
    "pudding_strength_pct",
    "pudding_speed_pct",
})
# 出入场动画「类型」字段：类型本身只在跨 ``none`` 边界时改变显示窗口（动画
# 时间守卫按类型 != none 扩窗），其余组合（fade→slide 等）窗口不动——用逐行
# 有效时长精确判定，而不是一刀切重算。时长字段刻意不在其中：改时长通常真的
# 会移动显示窗口。
_ANIM_TYPE_STYLE_FIELDS: frozenset[str] = frozenset({
    "entry_anim",
    "exit_anim",
    "section_head_anim",
    "section_tail_anim",
    "section_edge_anim_enabled",
    "section_edge_both_animations",
})


def _style_delta_only_in(
    previous: Style,
    current: Style,
    fields: frozenset[str],
) -> bool:
    """``current`` 与 ``previous`` 的差异是否完全落在给定字段集合内。

    集合之外的所有 Style 字段（含标题 / 布局 / 方案表等嵌套结构）必须逐一
    相等；漏列字段只会让判定更保守。
    """

    if previous.custom_style_schemes != current.custom_style_schemes:
        return False
    for item in dataclass_fields(Style):
        if item.name in fields:
            continue
        if getattr(previous, item.name) != getattr(current, item.name):
            return False
    return True


def _animation_windows_unchanged(
    previous: Style,
    current: Style,
    tracks: tuple[TimingTrack, ...],
) -> bool:
    """逐行比较出入场动画的有效时长，判定显示窗口是否可能移动。

    显示窗口只依赖 :func:`entry_animation_ms` / :func:`exit_animation_ms`
    （逐行解析覆盖 / 段边缘替换 / 类型 != none），两者全等时调度求解器的
    输入完全一致，窗口、分页与余白结论都不会变。
    """

    from krok_helper.subtitle_render.engine.layout.display.section_edges import (
        section_edge_context,
    )
    from krok_helper.subtitle_render.engine.layout.layout_context import layout_pass
    from krok_helper.subtitle_render.engine.layout.line.style import (
        entry_animation_ms,
        exit_animation_ms,
    )

    with layout_pass():
        for track in tracks:
            section_edge_context(track, previous)
            section_edge_context(track, current)
            for line in track.lines:
                if entry_animation_ms(previous, line) != entry_animation_ms(
                    current, line
                ):
                    return False
                if exit_animation_ms(previous, line) != exit_animation_ms(
                    current, line
                ):
                    return False
    return True






def _sug_software_compensation_ms() -> int:
    """打轴模块（SUG）「设置 → 导出 → 软件导出补偿」的当前值（毫秒）。

    SUG 只在导出（除 ``.sug`` 外的所有格式）时把它叠加到时间戳上，所以
    ``.sug`` 本体不含此补偿；KS 直读 ``.sug`` 时取该值即可复刻一次 SUG
    导出的结果。宿主把 SUG 设置树整体持久化在 ``AppSettings.lyrics_timing``
    （嵌套 dict，``export.software_compensation_ms`` 对应
    ``["export"]["software_compensation_ms"]``）。
    """

    try:
        sug_settings = read_timing_collection("lyrics_timing")
    except Exception:  # noqa: BLE001 — 设置读取失败按无补偿处理
        return 0
    export = (
        sug_settings.get("export") if isinstance(sug_settings, dict) else None
    )
    value = (
        export.get("software_compensation_ms")
        if isinstance(export, dict)
        else None
    )
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


@dataclass(frozen=True)
class _TrackRefreshSnapshot:
    """撤销加载设置时，逐字编辑必须与产生它的源解析结果一起恢复。"""

    track: TimingTrack
    source_baseline: TimingTrack | None
    watch_baseline: TimingTrack | None


@dataclass(frozen=True)
class _StartupPreferences:
    data: dict
    loaded: LoadedAppPreferences
    baselines: tuple[dict, list]
    snapshots: dict
    host_data: dict | None
    host_baseline: dict | None


class SubtitleRenderWindow(QWidget):
    """字幕视频渲染模块主 widget。"""

    projectStateChanged = Signal(object)
    _tracksViewWindowsReady = Signal(int, object)
    _layoutIssuesReady = Signal(int, object)
    _layoutCheckProgress = Signal(int, str)
    _encoderProbeFinished = Signal()
    _embedded: bool = False

    # Project-document compatibility facade. The existing frontend and tests
    # can keep using their established private names while content ownership
    # moves out of the QWidget.
    @property
    def _timing_track(self) -> Optional[TimingTrack]:
        return self._project_document.timing_track

    @_timing_track.setter
    def _timing_track(self, value: Optional[TimingTrack]) -> None:
        self._project_document.timing_track = value

    @property
    def _extra_sources(self) -> list[ExtraSubtitleSource]:
        return self._project_document.extra_sources

    @_extra_sources.setter
    def _extra_sources(self, value: list[ExtraSubtitleSource]) -> None:
        self._project_document.extra_sources = list(value)

    @property
    def _subtitle_path(self) -> Optional[Path]:
        return self._project_document.subtitle_path

    @_subtitle_path.setter
    def _subtitle_path(self, value: Optional[Path]) -> None:
        self._project_document.subtitle_path = value

    @property
    def _video_path(self) -> Optional[Path]:
        return self._project_document.video_path

    @_video_path.setter
    def _video_path(self, value: Optional[Path]) -> None:
        self._project_document.video_path = value
        self._refresh_layout_canvas()

    @property
    def _video_info(self) -> Optional[MediaInfo]:
        return self._project_document.video_info

    @_video_info.setter
    def _video_info(self, value: Optional[MediaInfo]) -> None:
        self._project_document.video_info = value

    @property
    def _background_source(self) -> Optional[BackgroundSource]:
        return self._project_document.background_source

    @_background_source.setter
    def _background_source(self, value: Optional[BackgroundSource]) -> None:
        self._project_document.background_source = value

    @property
    def _audio_path(self) -> Optional[Path]:
        return self._project_document.audio_path

    @_audio_path.setter
    def _audio_path(self, value: Optional[Path]) -> None:
        self._project_document.audio_path = value

    @property
    def _pre_roll(self) -> Optional[RollSegmentConfig]:
        return self._project_document.pre_roll

    @_pre_roll.setter
    def _pre_roll(self, value: Optional[RollSegmentConfig]) -> None:
        self._project_document.pre_roll = value

    @property
    def _post_roll(self) -> Optional[RollSegmentConfig]:
        return self._project_document.post_roll

    @_post_roll.setter
    def _post_roll(self, value: Optional[RollSegmentConfig]) -> None:
        self._project_document.post_roll = value

    @property
    def _audio_info(self) -> Optional[MediaInfo]:
        return self._project_document.audio_info

    @_audio_info.setter
    def _audio_info(self, value: Optional[MediaInfo]) -> None:
        self._project_document.audio_info = value

    @property
    def _style(self) -> Style:
        return self._project_document.style

    @_style.setter
    def _style(self, value: Style) -> None:
        self._project_document.style = value

    # Compatibility facade for existing frontend code and tests. Mutable
    # lifecycle state has one owner (``_project_session``); these names remain
    # available while callers migrate to explicit session operations.
    @property
    def _project_path(self) -> Optional[Path]:
        return self._project_session.path

    @_project_path.setter
    def _project_path(self, value: Optional[Path]) -> None:
        self._project_session.path = value

    @property
    def _project_dirty(self) -> bool:
        return self._project_session.dirty

    @_project_dirty.setter
    def _project_dirty(self, value: bool) -> None:
        self._project_session.dirty = bool(value)

    @property
    def _project_saving(self) -> bool:
        return self._project_session.saving

    @_project_saving.setter
    def _project_saving(self, value: bool) -> None:
        self._project_session.saving = bool(value)

    @property
    def _project_save_error(self) -> Optional[str]:
        return self._project_session.save_error

    @_project_save_error.setter
    def _project_save_error(self, value: Optional[str]) -> None:
        self._project_session.save_error = value

    @property
    def _project_generation(self) -> int:
        return self._project_session.generation

    @_project_generation.setter
    def _project_generation(self, value: int) -> None:
        self._project_session.generation = int(value)

    @property
    def _project_revision(self) -> int:
        return self._project_session.revision

    @_project_revision.setter
    def _project_revision(self, value: int) -> None:
        self._project_session.revision = int(value)

    @property
    def _saved_revision(self) -> int:
        return self._project_session.saved_revision

    @_saved_revision.setter
    def _saved_revision(self, value: int) -> None:
        self._project_session.saved_revision = int(value)

    @property
    def _project_disk_revision(self) -> Optional[ProjectFileRevision]:
        return self._project_session.disk_revision

    @_project_disk_revision.setter
    def _project_disk_revision(self, value: Optional[ProjectFileRevision]) -> None:
        self._project_session.disk_revision = value

    @property
    def _missing_resources(self) -> tuple[tuple[str, Path], ...]:
        return self._project_session.missing_resources

    @_missing_resources.setter
    def _missing_resources(self, value: tuple[tuple[str, Path], ...]) -> None:
        self._project_session.missing_resources = tuple(value)

    @property
    def _unresolved_resource_labels(self) -> set[str]:
        return self._project_session.unresolved_resource_labels

    @_unresolved_resource_labels.setter
    def _unresolved_resource_labels(self, value: set[str]) -> None:
        self._project_session.unresolved_resource_labels = set(value)

    @property
    def _missing_resource_source_data(self) -> Optional[dict]:
        return self._project_session.missing_resource_source_data

    @_missing_resource_source_data.setter
    def _missing_resource_source_data(self, value: Optional[dict]) -> None:
        self._project_session.missing_resource_source_data = value

    @property
    def _auto_save_thread(self) -> Optional[QThread]:
        """Compatibility view of the extracted auto-save runtime thread."""
        return self._auto_save_runtime.thread

    @property
    def _auto_save_pending(self) -> bool:
        return self._auto_save_runtime.pending

    @_auto_save_pending.setter
    def _auto_save_pending(self, value: bool) -> None:
        self._auto_save_runtime.pending = bool(value)

    @property
    def _auto_save_timer(self) -> QTimer:
        """Compatibility view of the extracted debounce timer."""
        return self._auto_save_runtime.debounce_timer

    @property
    def _periodic_auto_save_timer(self) -> QTimer:
        """Compatibility view of the extracted periodic timer."""
        return self._auto_save_runtime.periodic_timer

    @property
    def _recent_project_paths(self) -> list[str]:
        """Compatibility view of the extracted recent-project state."""
        return self._recent_projects_controller.paths

    @_recent_project_paths.setter
    def _recent_project_paths(self, value: list[str]) -> None:
        self._recent_projects_controller.paths = list(value)

    @property
    def _preview_window_requested(self) -> bool:
        """Compatibility view of the extracted preview-window request state."""
        return self._preview_window_controller.requested

    @_preview_window_requested.setter
    def _preview_window_requested(self, value: bool) -> None:
        self._preview_window_controller.requested = bool(value)

    @property
    def _preview_reposition_on_next_show(self) -> bool:
        return self._preview_window_controller.reposition_on_next_show

    @_preview_reposition_on_next_show.setter
    def _preview_reposition_on_next_show(self, value: bool) -> None:
        self._preview_window_controller.reposition_on_next_show = bool(value)

    @property
    def _source_watcher(self):
        """Compatibility view of the extracted QFileSystemWatcher."""
        return self._source_watch_runtime.watcher

    @property
    def _source_watch_states(self) -> dict[str, _WatchedSubtitleState]:
        """Compatibility view of externally watched source baselines."""
        return self._source_watch_runtime.states

    def __init__(
        self,
        embedded: bool = False,
        settings_provider: Optional[Any] = None,
        workflow_context: "SubtitleVideoSink | None" = None,
        parent: Optional[QWidget] = None,
        *,
        defer_layout: bool = False,
        prepared_preferences: _StartupPreferences | None = None,
    ) -> None:
        super().__init__(parent)
        self._playback: Optional[PlaybackController] = None
        self._embedded = embedded
        self._settings_provider = settings_provider
        self._settings_store = SubtitleRenderSettingsStore(settings_provider)
        self._project_controller = SubtitleProjectController()
        self._subtitle_source_loader = SubtitleSourceLoader()
        self._n3_import_controller = N3ProjectImportController()
        self._export_job_controller = ExportJobController()
        self._export_runtime_controller = ExportRuntimeController()
        self._preview_duration_controller = PreviewDurationController()
        self._preview_window_controller = PreviewWindowController()
        self._project_command_controller = ProjectCommandController(
            PROJECT_FILTER,
            PROJECT_FILE_SUFFIX,
        )
        self._recovery_policy = ProjectRecoveryPolicy(self._recovery_root())
        self._project_recovery_controller = ProjectRecoveryController(
            self._recovery_policy
        )
        self._auto_save_runtime = ProjectAutoSaveRuntime(
            self,
            debounce_ms=AUTO_SAVE_DEBOUNCE_MS,
        )
        self._auto_save_runtime.saved.connect(self._on_recovery_auto_save_success)
        self._auto_save_runtime.failed.connect(self._on_recovery_auto_save_failure)
        self._auto_save_runtime.rerunRequested.connect(
            self._on_recovery_auto_save_rerun_requested
        )
        self._auto_save_runtime.saveRequested.connect(
            self._start_recovery_auto_save
        )
        self._workflow_context = workflow_context

        self._project_document = SubtitleProjectDocument()
        # 特效页「选中的行」正在编辑的内容：字幕源序号、行号、歌词行对象。
        self._effect_lines: tuple[int, tuple, tuple] = (0, (), ())
        # 字幕轨道编辑的撤销/重做栈：兼容显示窗口四元组与逐行特效批量命令。
        self._undo_stack: list[tuple] = []
        self._redo_stack: list[tuple] = []
        # 正在执行撤销/重做恢复：期间触发的样式回流（如为恢复出的角色名
        # 自动补建配色方案）属于修复性副作用，不得入栈、也不得清空 redo。
        self._in_history_restore = False
        # 副字幕源（N3 多歌词文件，如コーラス轨）与主字幕同帧叠绘。
        self._active_source_index = 0
        """歌词列表当前显示的源：0 = 主字幕，k >= 1 = ``_extra_sources[k-1]``。"""
        self._active_title_index: Optional[int] = None
        """歌词列表当前显示的标题条目（``title_overlays`` 下标）；``None`` = 非
        标题源。字幕源下拉在副字幕源之后为**每个**标题条目各列一行。"""
        self._audio_menu_actions: list[Action] = []
        self._app_default_style: Style = Style()
        self._subtitle_loading_defaults = SubtitleLoadingSettings()
        self._style_presets: dict[str, StylePreset] = {}
        self._style_presets_baseline: dict[str, StylePreset] = {}
        # 布局预设库（应用级，纯手动管理）：新建工程目录物化与布局库对话框
        # 的唯一数据源；启动装载时经一次性迁移从旧隐形库转入（如有）。
        self._layout_presets: list[LayoutPreset] = default_layout_presets()
        # 布局库是多实例共享的：保存时靠这份基线区分「自己改的」和「别的
        # 实例加的」，只提交自己的增量（与样式预设库同口径）。
        self._layout_presets_baseline: list[LayoutPreset] = deepcopy(
            default_layout_presets()
        )
        #: 已显式保存为「全局默认布局」、待跨实例清空接线规则的行数档位。
        self._layout_rows_cleared_for_default: set[int] = set()
        #: 已显式指定的「行数 → 预设 id」默认布局（与旧值相同也必须生效）。
        self._layout_rows_asserted: dict[int, str] = {}
        # 记忆的新建工程标题布局名：可指向仅存在于布局预设库的布局（index
        # 空间解析不到），物化新建工程时按名在预设库里解析。
        self._new_project_title_layout_name: Optional[str] = None
        #: 「自动识别和声」的上次选择（app 级偏好，随 subtitle_render 命名空间落盘）。
        self._auto_chorus_role = ""
        self._auto_chorus_begin_chars = DEFAULT_CHORUS_BEGIN_CHARS
        self._auto_chorus_end_chars = DEFAULT_CHORUS_END_CHARS
        self._auto_chorus_overwrite = False
        #: 新歌词源落位后是否按上面的记忆参数自动识别括号和声（不弹窗）。
        self._auto_chorus_auto_apply = True
        self._screen_settings: ScreenSettings = ScreenSettings()
        self._selected_scheme_key = "global"
        self._layout_assignment_preference: Optional[dict[str, object]] = None
        self._export_dir_mode = EXPORT_DIR_SOURCE_VIDEO
        self._export_custom_dir = ""
        self._export_name_template = DEFAULT_EXPORT_NAME_TEMPLATE
        self._project_session = SubtitleProjectSession()
        self._recent_project_policy = RecentProjectPolicy(
            project_suffix=PROJECT_FILE_SUFFIX,
            limit=_MAX_RECENT_PROJECTS,
        )
        self._recent_projects_controller = RecentProjectsController(
            self._recent_project_policy,
            self._settings_store,
            settings_key=_RECENT_PROJECTS_SETTINGS_KEY,
        )
        self._last_logged_project_state: Optional[tuple[object, ...]] = None
        # 每个窗口一个后台执行器 + 一个共享的取消守卫：读工程 / 解析字幕 /
        # ffprobe / watch 摘要 / 图片解码全部走这里，GUI 线程只做 Qt 装配。
        # 进度只走本页既有的 StateToolTip / InfoBar，不再弹任何进度窗口。
        self._project_io = ProjectTaskRunner(
            self, guard=ProjectIoGuard(self, parent_window=self)
        )
        self._io_scope: Optional[ProjectTaskScope] = None
        self._io_scope_owner: Optional[str] = None
        self._project_load_tooltip: Optional[RenderProgressTip] = None
        self._project_load_progress_token: Optional[object] = None
        self._project_load_progress = (0, render_text("准备中…"))
        self._project_deferred_load_progress_token: Optional[object] = None
        self._loading_project = False
        self._syncing_screen_controls = False
        self._auto_save_enabled = True
        self._auto_save_interval_minutes = DEFAULT_AUTO_SAVE_INTERVAL_MINUTES
        self._project_backup_count = DEFAULT_PROJECT_BACKUP_COUNT
        self._handoff_probe_thread: Optional[QThread] = None
        self._n3_import_thread: Optional[QThread] = None
        self._n3_import_worker: Optional[_N3ImportWorker] = None
        self._n3_import_path: Optional[Path] = None
        self._n3_import_tooltip: Optional[RenderProgressTip] = None
        self._n3_import_tooltip_timer = QTimer(self)
        self._n3_import_tooltip_timer.setSingleShot(True)
        self._n3_import_tooltip_timer.setInterval(400)
        self._n3_import_tooltip_timer.timeout.connect(self._show_n3_import_tooltip)
        self._handoff_probe_worker: Optional[_MediaProbeWorker] = None
        # 前黑/后黑联动重算的代数与在途后台任务（结果过期即丢弃）。
        self._roll_refresh_generation: int = 0
        self._roll_refresh_tasks: list = []
        # 音频可视化的后台分析：代数与在途任务，规则同上。
        self._audio_visualizer_generation: int = 0
        self._audio_visualizer_tasks: list = []
        # 素材探测/图片读取/预览代理预热也在后台线程，避免加载大素材卡 UI。
        self._roll_media_load_generation: int = 0
        self._roll_media_metadata_generation: int = 0
        self._roll_media_load_tasks: list = []
        self._roll_media_generations: dict[str, int] = {}
        self._roll_media_metadata_generations: dict[str, int] = {}
        self._roll_media_tooltips: dict = {}
        # 前黑/后黑新建段默认值（app 级偏好，随 settings.json 落盘）。
        self._roll_defaults: dict = roll_defaults_from_dict(None)
        self._last_auto_save_error = ""
        self._render_thread: Optional[QThread] = None
        self._render_runtime: Optional[ExportRuntimeHandles] = None
        self._render_worker: Optional[Any] = None
        self._benchmark_active = False
        self._export_start_pending = False
        self._export_clip_range = None
        self._export_clip_dialog = None
        self._watch_primary_subtitle_source = False
        # 主字幕槽位上一次接受的源解析（.sug 分轴重载合并本地编辑用）。
        self._primary_source_baseline: Optional[TimingTrack] = None
        # watch 同步与外部源重载都是异步的：在途时合并请求，完成后补跑一次。
        self._watch_sync_inflight = False
        self._watch_sync_rerun = False
        self._source_reload_inflight: set[str] = set()
        self._source_watch_runtime = SubtitleSourceWatchRuntime(
            self,
            reload_suspended=self._source_reload_suspended,
        )
        self._source_watch_runtime.fileChanged.connect(
            self._on_subtitle_source_file_changed
        )
        self._source_watch_runtime.directoryChanged.connect(
            self._on_subtitle_source_directory_changed
        )
        self._source_watch_runtime.pendingReady.connect(
            self._process_subtitle_source_changes
        )
        self._tracks_window_refresh_timer = QTimer(self)
        self._tracks_window_refresh_timer.setSingleShot(True)
        self._tracks_window_refresh_timer.setInterval(120)
        self._tracks_window_refresh_timer.timeout.connect(
            self._refresh_tracks_view_windows_async
        )
        # 整轨显示窗口重算（真实工程实测约 600ms）挪到后台线程，结果经队列信号回
        # GUI 线程。代号用于丢弃过期结果：连续调参时只有最后一次算得的窗口才作数。
        self._tracks_window_generation = 0
        self._tracks_window_worker_busy = False
        self._tracks_window_rerun_pending = False
        self._tracksViewWindowsReady.connect(
            self._on_tracks_view_windows_ready, Qt.ConnectionType.QueuedConnection
        )
        self._project_deferred_loads: list[tuple[str, object]] = []
        self._project_deferred_load_generation = 0
        self._defer_project_assets = False
        self._project_deferred_load_timer = QTimer(self)
        self._project_deferred_load_timer.setSingleShot(True)
        self._project_deferred_load_timer.timeout.connect(
            self._process_project_deferred_load
        )
        self._closing_window = False
        self._suppress_next_render_command_log = False
        # 左右余白检查：属性面板每个 SpinBox tick 都会触发样式变更，
        # 用单发定时器合并成一次检查，提示只在结果变化时弹出。
        self._margin_check_timer = QTimer(self)
        self._margin_check_timer.setSingleShot(True)
        self._margin_check_timer.setInterval(_MARGIN_CHECK_DELAY_MS)
        self._margin_check_timer.timeout.connect(self._check_layout_margins)
        # 余白检查的整轨排版同样重（真实工程上百毫秒到几百毫秒），挪后台线程；
        # 代号守卫 + 忙时补跑与轨道窗口重算同一套模式。进度提示用 StateToolTip
        # 懒显示：检查 600ms 内完成就不弹，避免连续调参时提示闪烁。
        self._margin_check_generation = 0
        self._margin_check_busy = False
        self._margin_check_rerun_pending = False
        self._margin_check_waiting_for_tracks = False
        self._layout_check_tooltip: Optional[RenderProgressTip] = None
        self._layout_check_tooltip_timer = QTimer(self)
        self._layout_check_tooltip_timer.setSingleShot(True)
        self._layout_check_tooltip_timer.setInterval(600)
        self._layout_check_tooltip_timer.timeout.connect(
            self._show_layout_check_tooltip
        )
        self._layoutIssuesReady.connect(
            self._on_layout_issues_ready, Qt.ConnectionType.QueuedConnection
        )
        self._layoutCheckProgress.connect(
            self._on_layout_check_progress, Qt.ConnectionType.QueuedConnection
        )
        self._encoderProbeFinished.connect(
            self._on_encoder_probe_finished, Qt.ConnectionType.QueuedConnection
        )
        # 预览 / 歌词面板的重刷防抖（纯尾沿）：连打期间（滚轮、逐键、拖色、
        # 字体下拉连选）完全不渲，停手 ``_PREVIEW_STYLE_REFRESH_MS`` 后渲最后
        # 一版——每次都整帧重渲会卡住界面线程。离散动作（撤销/重做/加载）不走
        # 这里，直接 ``_apply_preview_style_now`` 即时生效。触发时应用**当时**
        # 的 ``self._style``，撤销后的过期触发只会把当前样式再刷一遍，无害。
        self._preview_style_refresh_timer = QTimer(self)
        self._preview_style_refresh_timer.setSingleShot(True)
        self._preview_style_refresh_timer.setInterval(
            _PREVIEW_STYLE_REFRESH_MS
        )
        self._preview_style_refresh_timer.timeout.connect(
            self._apply_preview_style_now
        )
        self._last_margin_warning_key = ""
        self._active_error_info_bars: dict[str, InfoBar] = {}
        self._layout_issues: list[_LayoutIssue | _TimingIssue] = []
        # 逐轨诊断缓存：key 为 (track 内容签名, 样式布局签名, 画面宽高)，
        # 纯绘制字段调整时直接复用上次结果，跳过整条测量链路。
        self._layout_issue_cache: dict[int, tuple[tuple, object]] = {}
        # Skia 渲染时，轨道显示窗口与诊断按 Skia 规范几何测量；字体决策须先在
        # GUI 线程逐步准备，后台线程只读结果。
        self._skia_editor_metrics = None
        self._skia_editor_layouts: dict[str, object] = {}
        self._skia_editor_fallback_reasons: set[str] = set()
        self._skia_font_steps = None
        self._skia_font_resumes: list[Callable[[], None]] = []
        self._skia_font_timer = QTimer(self)
        self._skia_font_timer.setInterval(0)
        self._skia_font_timer.timeout.connect(self._advance_skia_editor_fonts)
        # 属性面板缩略图按工程当前样式由 Skia Raster 出帧。
        from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_service import (
            skia_thumbnail_service,
        )

        skia_thumbnail_service().set_style_provider(lambda: getattr(self, "_style", None))
        # 区分「从未跑过诊断」与「跑过且无问题」：对话框路径据此决定
        # 是先补一次后台检查还是直接展示空结果。
        self._layout_issues_ready = False
        self._layout_issues_dialog: Optional[_LayoutIssuesDialog] = None
        # 歌词 / 属性面板分割比例：默认 4:6，用户拖动后记忆。拖动过程中
        # splitterMoved 连续触发，用单发定时器合并成一次落盘。
        self._preview_splitter_ratio = 0.4
        self._splitter_save_timer = QTimer(self)
        self._splitter_save_timer.setSingleShot(True)
        self._splitter_save_timer.setInterval(400)
        self._splitter_save_timer.timeout.connect(self._save_persisted_state)
        # 应用级偏好落盘：一次 _save_persisted_state 要读一遍 settings.json、把整份
        # AppSettings 重新序列化再原子写回。属性面板每提交一次样式都同步走一趟磁盘，
        # 编辑手感直接被拖垮。改成脏标记 + 空闲定时器，真正的写在停手后 / 隐藏 /
        # 关闭 / 退出时发生。
        self._persisted_state_dirty = False
        self._preference_save_runtime = AppPreferenceSaveRuntime(
            self._settings_store, self,
            initial_snapshots=prepared_preferences.snapshots if prepared_preferences else None,
        )
        self._preference_save_runtime.completed.connect(self._on_preference_save_completed)
        self._persisted_state_save_timer = QTimer(self)
        self._persisted_state_save_timer.setSingleShot(True)
        self._persisted_state_save_timer.setInterval(_PERSISTED_STATE_SAVE_DEBOUNCE_MS)
        self._persisted_state_save_timer.timeout.connect(
            self._flush_persisted_state_save
        )
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._flush_persisted_state_save)
            app.aboutToQuit.connect(self._preference_save_runtime.shutdown)
        # Keep a single, coherent startup snapshot through all layout steps.
        # Later edits and refreshes must always go back to the settings store.
        if prepared_preferences is None:
            self._initial_settings = self._load_subtitle_settings()
            self._load_persisted_state(self._initial_settings)
            self._preference_save_runtime.prime_libraries(
                style_presets=self._style_presets,
                style_presets_baseline=self._style_presets_baseline,
                layout_presets=self._layout_presets,
                layout_presets_baseline=self._layout_presets_baseline,
            )
        else:
            self._initial_settings = prepared_preferences.data
            self._load_persisted_state(self._initial_settings, prepared_preferences)
        self._recent_project_paths = self._load_recent_projects(self._initial_settings)
        self._apply_auto_save_timer_config()

        themed_container(
            self,
            lambda selector, p: f"SubtitleRenderWindow{selector} {{ background: {p.shell_bg}; }}",
        )

        if not defer_layout:
            for _ in self.prepare_layout():
                pass

    def prepare_layout(self, *, defer_editors=False):
        """Complete a hidden embedded page before exposing it to the host."""
        yield from self._init_layout(defer_editors=defer_editors)
        self._init_shortcuts()
        retranslate_properties(self._property_panel)

    def prepare_optional_controls(self):
        yield from self._property_panel.prepare_optional_controls()

    def can_prepare_optional_controls(self) -> bool:
        return not (self._loading_project or self._io_scope is not None
                    or self.is_busy() or self._transport_bar.is_playing())

    def retranslate_ui(self) -> None:
        """Update the workspace in place, including open menus and active exports."""
        refresh_bound_text(self._project_bar)
        recent = self._recent_projects_menu
        title = render_text("最近打开的项目")
        if recent.title() != title:
            parent = recent.parentMenu
            parent.removeMenu(recent)
            recent.setTitle(title)
            parent.insertMenu(self._save_project_action, recent)
        self._rebuild_recent_projects_menu()
        self._refresh_project_title()
        self._video_settings_panel.retranslate_empty_state()
        retranslate_properties(self._property_panel)
        self._lyrics_panel.retranslate_ui()
        self._preview_window.retranslate_ui()
        refresh_bound_text(self._tracks_view)
        self._tracks_view.update()
        self._export_tab.retranslate_ui()
        for tip in self.findChildren(RenderProgressTip, options=Qt.FindChildOption.FindDirectChildrenOnly):
            tip.retranslate_ui()
        for label in (self._export_status_label, self._export_eta_label, self._export_format_label):
            if hasattr(label, "_render_status_message"):
                show_status(label, label._render_status_message)
        self._refresh_export_format_label()

    def _sync_preview_workspace_geometry(self) -> None:
        """主窗口移动或缩放时，仅更新折叠条和等待默认定位的预览窗。"""
        if not hasattr(self, "_preview_window"):
            return
        preview = self._preview_window
        if preview.is_collapsed() or (
            self._preview_window_controller.reposition_on_next_show and not preview.isVisible()
        ):
            preview.apply_workspace_geometry()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._sync_preview_workspace_geometry()

    def moveEvent(self, event):  # noqa: N802
        super().moveEvent(event)
        self._sync_preview_workspace_geometry()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, self._sync_preview_window_visibility)

    def hideEvent(self, event):  # noqa: N802
        self._hide_preview_window_for_context()
        # 切走工作区 = 一次自然的空闲点，把欠着的偏好写掉。
        self._flush_persisted_state_save()
        super().hideEvent(event)

    def closeEvent(self, event):  # noqa: N802
        self.shutdown_for_host_exit()
        super().closeEvent(event)

    def shutdown_for_host_exit(self) -> None:
        """Idempotently release preview workers before the host exits for update."""

        if getattr(self, "_host_exit_shutdown", False):
            return
        self._host_exit_shutdown = True
        self._closing_window = True
        clip_dialog = getattr(self, "_export_clip_dialog", None)
        if clip_dialog is not None:
            clip_dialog.reject()
        if hasattr(self, "_property_panel"):
            self._property_panel.cancel_lit_bpm_detection()
        runtime = self._current_export_runtime()
        if runtime is not None and runtime.preparing:
            self._export_runtime_controller.cancel(runtime)
            # The cancelled worker does no rendering. Explicit quit avoids
            # waiting for its queued GUI-thread quit connection during close.
            runtime.thread.quit()
            runtime.thread.wait()
        self._roll_refresh_generation += 1
        for thread, worker in self._roll_refresh_tasks:
            thread.quit()
            # 有界等待：ffprobe/预览代理转码无法被 quit 打断，无界 wait 会把
            # 关窗（含更新强退）永久卡在 GUI 线程。
            if not thread.wait(_SHUTDOWN_THREAD_WAIT_MS):
                _detach_thread(thread)
        self._roll_refresh_tasks.clear()
        self._roll_media_load_generation += 1
        self._roll_media_generations.clear()
        for tooltip in self._roll_media_tooltips.values():
            tooltip.close()
            tooltip.deleteLater()
        self._roll_media_tooltips.clear()
        for thread, worker in self._roll_media_load_tasks:
            thread.quit()
            if not thread.wait(_SHUTDOWN_THREAD_WAIT_MS):
                _detach_thread(thread)
        self._roll_media_load_tasks.clear()
        self._audio_visualizer_generation += 1
        for thread, worker in self._audio_visualizer_tasks:
            thread.quit()
            # 首次分析一首歌要数秒且无法被 quit 打断，超时同样转为接管。
            if not thread.wait(_SHUTDOWN_THREAD_WAIT_MS):
                _detach_thread(thread)
        self._audio_visualizer_tasks.clear()
        self._shutdown_background_import_threads()
        if hasattr(self, "_preview_panel"):
            self._preview_panel.set_roll_plan(None)
        self._clear_project_deferred_loads(finish_progress=False)
        self._clear_project_load_progress()
        # 余白检查的定时器/提示也要在关窗前收掉：否则 shutdown 后 600ms 的
        # 定时器仍会在已关闭窗口上创建并 show StateToolTip。
        self._margin_check_timer.stop()
        self._layout_check_tooltip_timer.stop()
        self._dismiss_layout_check_tooltip()
        self._shutdown_skia_editor_measurements()
        self._dismiss_error_info_bars()
        if hasattr(self, "_source_watch_runtime"):
            # 先把 QFileSystemWatcher 摘掉，避免关窗后排队事件回调到已销毁对象。
            self._source_watch_runtime.shutdown()
        if hasattr(self, "_project_io"):
            self._project_io.shutdown()
        self._flush_persisted_state_save()
        self._stop_auto_save_runtime(wait=True)
        if self._playback is not None:
            self._playback.shutdown()
        if self._layout_issues_dialog is not None:
            self._layout_issues_dialog.close()
            self._layout_issues_dialog = None
        if hasattr(self, "_preview_window"):
            self._preview_window.shutdown()
            self._preview_window.close()

    def _shutdown_background_import_threads(self) -> None:
        """Stop the N3/handoff QThreads before Qt destroys the window.

        A QThread whose run() is still executing when its wrapper is destroyed
        aborts the process (Qt 6.11 ``qFatal``), so a thread that does not finish
        within the bounded wait is deliberately kept alive instead of deleted.
        """
        for attr_thread, attr_worker in (
            ("_n3_import_thread", "_n3_import_worker"),
            ("_handoff_probe_thread", "_handoff_probe_worker"),
        ):
            thread = getattr(self, attr_thread, None)
            if thread is None:
                continue
            # 先断开结果回调：迟到的进度/结果不得再碰已关闭的窗口。
            setattr(self, attr_worker, None)
            setattr(self, attr_thread, None)
            try:
                thread.quit()
                if not thread.wait(_SHUTDOWN_THREAD_WAIT_MS):
                    _detach_thread(thread)
            except RuntimeError:
                continue
        self._n3_import_tooltip_timer.stop()
        self._dismiss_n3_import_tooltip()

    # ------------------------------------------------------------------ layout

    def _init_layout(self, *, defer_editors=False):
        # 主布局：共用项目命令栏 + 内容区。工作区导航放在命令栏正中间，
        # 不再单独占用字幕轨道下方的高度。
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # QStackedWidget 承载各页内容
        self._stack = QStackedWidget(self)
        self._preview_tab = yield from self._make_preview_tab(defer_editors=defer_editors)
        yield
        self._export_tab = self._make_export_tab()
        yield
        self._stack.addWidget(self._preview_tab)
        self._stack.addWidget(self._export_tab)
        self._stack.currentChanged.connect(self._on_workspace_tab_changed)

        self._project_bar = self._make_project_bar()
        # Compatibility aliases: the command bar is now shared by both pages.
        self._preview_project_bar = self._project_bar
        self._export_project_bar = self._project_bar
        root.addWidget(self._project_bar)
        root.addWidget(self._stack, 1)

        # Restoring output preferences can synchronously emit a GPU fallback.
        # Install its controller and handlers before activating any backend.
        yield
        self._connect_preview_preferences()
        yield
        persisted = self._initial_settings
        del self._initial_settings
        output = persisted.get("output") if isinstance(persisted.get("output"), dict) else {}
        self._apply_output_settings(output)
        self._remember_local_export_defaults()
        self._set_export_screen_controls(self._screen_settings)
        self._sync_preview_output_size()
        self._connect_project_output_signals()
        self._export_width_spin.valueChanged.connect(self._sync_preview_output_size)
        self._export_height_spin.valueChanged.connect(self._sync_preview_output_size)
        self._export_width_spin.valueChanged.connect(self._on_export_screen_changed)
        self._export_height_spin.valueChanged.connect(self._on_export_screen_changed)
        self._export_fps_combo.currentIndexChanged.connect(self._on_export_screen_changed)
        self._export_controls.size_preset_combo.currentIndexChanged.connect(
            self._on_export_screen_changed
        )
        self._export_controls.fps_spin.valueChanged.connect(self._on_export_screen_changed)
        self._export_width_spin.valueChanged.connect(self._refresh_export_format_label)
        self._export_height_spin.valueChanged.connect(self._refresh_export_format_label)
        self._export_fps_combo.currentIndexChanged.connect(
            self._refresh_export_format_label
        )
        self._refresh_export_format_label()
        self._sync_source_screen_options()

        self._bottom_navigation.setCurrentItem("preview")
        self._stack.setCurrentIndex(0)
        self._refresh_project_title()

    def _connect_preview_preferences(self) -> None:
        """Make preview preference callbacks ready before restoring backend settings."""
        self._preview_preference_controller = PreviewPreferenceController(
            preview_panel=self._preview_panel,
            gpu_checkbox=self._gpu_preview_check,
            local_output_preferences=self._local_output_preferences,
            save_persisted_state=self._save_persisted_state,
            warn_gpu_fallback=self._show_gpu_preview_fallback,
        )
        self._transport_bar.previewQualityChanged.connect(self._on_preview_quality_changed)
        self._preview_window.livePreviewChanged.connect(self._save_persisted_state)
        self._preview_window.previewRefreshRequested.connect(self._flush_preview_style)
        self._preview_panel.gpuPreviewChanged.connect(self._property_panel.set_gpu_preview_enabled)
        self._preview_panel.gpuFallback.connect(self._on_gpu_preview_fallback)
        self._preview_panel.skiaFallback.connect(self._on_skia_preview_fallback)
        self._preview_panel.skiaOmitted.connect(self._on_skia_preview_omitted)
        # Attaching the player can create the native Quick surface immediately.
        # Its diagnostics need the export toggles and controller above to exist.
        if unified_player_enabled():
            controller = PlaybackController(self)
            if self._preview_panel.use_external_player(controller):
                self._playback = controller
                self._transport_bar.attach_playback_controller(controller)

    def _connect_project_output_signals(self) -> None:
        """Connect user-editable project output fields after initial state loading."""
        self._export_encoder_combo.currentIndexChanged.connect(
            self._on_output_settings_changed
        )
        self._export_codec_combo.currentIndexChanged.connect(
            self._on_output_settings_changed
        )
        self._export_preset_combo.currentIndexChanged.connect(
            self._on_output_settings_changed
        )
        self._export_crf_spin.valueChanged.connect(self._on_output_settings_changed)
        self._export_bitrate_spin.valueChanged.connect(self._on_output_settings_changed)
        self._export_parallelism_spin.valueChanged.connect(self._on_output_settings_changed)
        self._export_name_edit.textEdited.connect(self._on_output_settings_changed)
        self._gpu_preview_check.toggled.connect(self._on_gpu_preview_changed)
        self._preview_window.gpuPreviewRequested.connect(
            self._preview_preference_controller.retry_gpu_enabled
        )
        self._gpu_export_check.toggled.connect(self._on_gpu_export_changed)
        self._rgb_composite_check.toggled.connect(self._on_gpu_export_changed)
        self._low_priority_export_check.toggled.connect(self._on_gpu_export_changed)

    def _switch_tab(self, key: str) -> None:
        idx = 0 if key == "preview" else 1
        self._stack.setCurrentIndex(idx)
        self._bottom_navigation.setCurrentItem(key)

    def _on_workspace_tab_changed(self, _index: int) -> None:
        self._sync_playback_shortcut_scope()
        self._sync_preview_window_visibility()

    def _playback_shortcuts_allowed(self) -> bool:
        return bool(
            hasattr(self, "_stack")
            and hasattr(self, "_preview_tab")
            and self._stack.currentWidget() is self._preview_tab
        )

    def _sync_playback_shortcut_scope(self) -> None:
        if hasattr(self, "_space_shortcut"):
            self._space_shortcut.setEnabled(self._playback_shortcuts_allowed())
            self._refresh_shortcut.setEnabled(self._playback_shortcuts_allowed())

    def _toggle_playback_from_shortcut(self) -> None:
        if not self._playback_shortcuts_allowed():
            return
        self._transport_bar.toggle_play()

    def _preview_window_context_allowed(self) -> bool:
        return self._preview_window_controller.context_allowed(
            host_visible=not self._closing_window and self.isVisible(),
            preview_tab_active=self._stack.currentWidget() is self._preview_tab,
            exporting=self._render_thread is not None,
        )

    def _hide_preview_window_for_context(self) -> None:
        """Pause and hide without treating the action as a user close."""
        if hasattr(self, "_property_panel"):
            self._property_panel.set_role_sample_context_allowed(False)
        if not hasattr(self, "_preview_window"):
            return
        self._preview_window_controller.hide(
            self._preview_window,
            self._transport_bar,
        )

    def _sync_preview_window_visibility(self) -> None:
        """Keep the top-level preview inside the preview-tab lifecycle."""
        if not hasattr(self, "_preview_window"):
            return
        # 视频与样字共用编辑页/工作流/导出条件，各自保留用户是否主动打开过窗口。
        allowed = self._preview_window_context_allowed()
        if hasattr(self, "_property_panel"):
            self._property_panel.set_role_sample_context_allowed(allowed)
        self._preview_window_controller.sync(
            self._preview_window,
            self._transport_bar,
            context_allowed=allowed,
        )

    def _request_preview_window(self) -> None:
        self._preview_window_controller.request(
            self._preview_window,
            self._transport_bar,
            context_allowed=self._preview_window_context_allowed(),
        )

    def _on_preview_window_user_closed(self) -> None:
        if self._closing_window:
            return
        self._roll_audition.stop()
        # Closing the floating window must not lose the playhead: remember the
        # paused position so the next "预览窗口" open resumes there.
        self._preview_window_controller.remember_position(self._transport_bar)
        self._preview_window_controller.user_closed()

    # ----------------------------------------------------------- 项目文件（A11）

    def _make_project_bar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("SrProjectBar")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        themed_container(bar, lambda selector, p: f"""
            #SrProjectBar{selector} {{
                margin: 0 24px;
                background: {p.workflow_bar_brush};
                border: 1px solid {p.card_border};
                {p.raised_edge_qss}
                border-radius: 10px;
            }}
        """)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(32, 6, 32, 6)
        layout.setSpacing(8)

        left = QWidget(bar)
        left.setObjectName("SrProjectBarLeft")
        left_layout = QHBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)
        self._project_bar_left = left

        # 「文件管理 ▾」单个下拉，菜单含 新建/打开/保存/另存为（仿 SUG，省横向空间）。
        self._file_menu_btn = DropDownPushButton(FIF.FOLDER, "文件管理")
        bind_text(self._file_menu_btn.setText, "RenderWindow", "文件管理")
        self._file_menu_btn.setFixedHeight(30)
        menu = RoundMenu(parent=self._file_menu_btn)
        menu.addAction(Action(FIF.ADD, "新建", triggered=self._new_project))
        menu.addAction(Action(FIF.FOLDER, "打开", triggered=self._open_project))
        self._recent_projects_menu = RoundMenu(render_text("最近打开的项目"), menu)
        self._recent_projects_menu.setIcon(FIF.HISTORY)
        self._rebuild_recent_projects_menu()
        menu.addMenu(self._recent_projects_menu)
        self._save_project_action = Action(FIF.SAVE, "保存", triggered=self._save_project)
        self._save_project_as_action = Action(
            FIF.SAVE_AS, "另存为", triggered=self._save_project_as
        )
        menu.addAction(self._save_project_action)
        menu.addAction(self._save_project_as_action)
        menu.addSeparator()
        menu.addAction(
            Action(FIF.HISTORY, "保存与备份设置…", triggered=self._open_auto_save_settings)
        )
        menu.addAction(
            Action(FIF.EDIT, "前黑/后黑默认值…", triggered=self._open_roll_defaults)
        )
        menu.addAction(
            Action(FIF.FOLDER, "打开备份目录", triggered=self._open_project_backup_directory)
        )
        menu.addAction(
            Action("刷新素材状态", triggered=self._refresh_missing_resource_status)
        )
        menu.addSeparator()
        menu.addAction(Action(FIF.DOWNLOAD, "导入 N3 项目", triggered=self._import_n3_project))
        menu.addSeparator()
        menu.addAction(
            Action(FIF.BROOM, "恢复默认偏好…", triggered=self._reset_app_preferences)
        )
        self._file_menu_btn.setMenu(menu)
        left_layout.addWidget(self._file_menu_btn)

        self._background_menu_btn = DropDownPushButton(FIF.MOVIE, "添加背景素材")
        bind_text(self._background_menu_btn.setText, "RenderWindow", "添加背景素材")
        self._background_menu_btn.setFixedHeight(30)
        background_menu = RoundMenu(parent=self._background_menu_btn)
        background_menu.addAction(Action("背景视频…", triggered=self._browse_video))
        background_menu.addAction(Action("图片或 GIF…", triggered=self._browse_background_image))
        background_menu.addAction(Action("图片序列首帧…", triggered=self._browse_background_sequence))
        background_menu.addAction(Action("纯色背景…", triggered=self._choose_solid_background))
        background_menu.addSeparator()
        audio_action = Action("独立音频…", triggered=self._browse_audio)
        background_menu.addAction(audio_action)
        self._audio_menu_actions.append(audio_action)
        self._background_menu_btn.setMenu(background_menu)
        for command_menu in (menu, background_menu):
            for action in command_menu.actions():
                if action.text() and not action.isSeparator():
                    action.setParent(command_menu)
                    bind_text(action.setText, "RenderWindow", action.text())
        left_layout.addWidget(self._background_menu_btn)

        # 项目名：超长用 … 截断（完整名放 tooltip）。
        self._project_name_label = QLabel("")
        self._project_name_label.setMaximumWidth(260)
        themed(
            self._project_name_label,
            lambda: f"color: {palette().text_secondary}; font-size: 9.5pt;",
        )
        left_layout.addWidget(self._project_name_label)

        layout.addWidget(left)
        layout.addStretch(1)

        self._bottom_navigation = WorkspaceSwitcher(bar)
        self._nav_btns: dict[str, QWidget] = {}
        for key, text, icon in [
            ("preview", "预览", FIF.VIEW),
            ("export", "导出", FIF.VIDEO),
        ]:
            btn = self._bottom_navigation.addItem(
                key,
                text,
                onClick=lambda _checked=False, k=key: self._switch_tab(k),
                icon=icon,
            )
            self._nav_btns[key] = btn
            bind_text(btn.setText, "RenderWindow", text)
        layout.addWidget(self._bottom_navigation)
        layout.addStretch(1)

        # Match the left controls on the right so navigation is centered in the
        # entire command bar, not just in the remaining horizontal space.
        self._project_bar_right_balance = QWidget(bar)
        self._project_bar_right_balance.setFixedWidth(left.sizeHint().width())
        layout.addWidget(self._project_bar_right_balance)
        return bar

    def _load_recent_projects(self, data=None) -> list[str]:
        """Load valid native projects and prune stale or duplicate entries."""
        return self._recent_projects_controller.load(data)

    def _persist_recent_projects(self, paths: list[str]) -> None:
        """Persist only the recent-project field within the module namespace."""
        self._recent_projects_controller.persist(paths)

    def _rebuild_recent_projects_menu(self) -> None:
        """Refresh only the recent-project submenu and keep its parents intact."""
        self._recent_projects_controller.rebuild_menu(
            self._recent_projects_menu,
            open_recent=self._open_recent_project,
            clear_recent=self._clear_recent_projects,
        )

    def _set_recent_projects(self, paths: list[str]) -> None:
        """Update paths and rebuild only the recent-project submenu when changed."""
        rebuild = (
            self._rebuild_recent_projects_menu
            if hasattr(self, "_recent_projects_menu")
            else lambda: None
        )
        self._recent_projects_controller.set_paths(paths, rebuild=rebuild)

    def _record_recent_project(self, path: Path | str) -> None:
        """Move one successfully opened native project to the front."""
        self._recent_projects_controller.record(
            path,
            rebuild=self._rebuild_recent_projects_menu,
        )

    def _clear_recent_projects(self, _checked: bool = False) -> None:
        self._recent_projects_controller.clear(
            rebuild=self._rebuild_recent_projects_menu,
        )

    def _open_recent_project(self, file_path: str) -> None:
        self._recent_projects_controller.open(
            file_path,
            parent=self,
            run_io=self._run_project_io,
            show_warning=fluent_warning,
            open_project=self._open_project_path,
        )

    def _balance_project_bar(self) -> None:
        if not hasattr(self, "_project_bar_left"):
            return
        self._project_bar_left.layout().invalidate()
        self._project_bar_right_balance.setFixedWidth(
            self._project_bar_left.sizeHint().width()
        )

    def _show_preview_window(self) -> None:
        if not hasattr(self, "_preview_window"):
            return
        self._request_preview_window()
        self._preview_window_controller.activate_visible(self._preview_window)

    def _refresh_project_title(self) -> None:
        if not hasattr(self, "_project_name_label"):
            return
        state = self.project_state()
        full = project_status_text(state)
        metrics = self._project_name_label.fontMetrics()
        elided = metrics.elidedText(
            full, Qt.TextElideMode.ElideRight, self._project_name_label.maximumWidth()
        )
        self._project_name_label.setText(elided)
        self._project_name_label.setToolTip(full if elided != full else "")
        self._balance_project_bar()
        if hasattr(self, "_save_project_action"):
            idle = not state.saving and not state.exporting
            self._save_project_action.setEnabled(
                bool(state.has_project and state.dirty and idle)
            )
            self._save_project_as_action.setEnabled(bool(state.has_project and idle))
        diagnostic_state = (
            state.has_project,
            state.path is not None,
            state.dirty,
            state.saving,
            state.save_error is not None,
            state.exporting,
            state.recovery_path is not None,
            len(state.missing_resources),
        )
        if diagnostic_state != self._last_logged_project_state:
            logging.getLogger(__name__).info(
                "字幕项目状态变化: has_project=%s named=%s dirty=%s "
                "saving=%s save_failed=%s exporting=%s recovery=%s missing=%d",
                *diagnostic_state,
            )
            self._last_logged_project_state = diagnostic_state
        self.projectStateChanged.emit(state)

    def project_state(self) -> SubtitleProjectState:
        """Return a stable project-state snapshot for the host application."""
        path = self._project_path
        has_project = bool(
            path is not None
            or self._project_dirty
            or self._timing_track is not None
            or self._background_source is not None
            or self._audio_path is not None
            or self._extra_sources
        )
        recovery_path = self._recovery_path() if self._project_dirty else None
        return self._project_session.snapshot(
            has_project=has_project,
            exporting=self._render_thread is not None,
            recovery_path=(
                recovery_path
                if recovery_path is not None and recovery_path.is_file()
                else None
            ),
        )

    def connect_project_state_changed(self, callback: Callable[[object], Any]) -> None:
        """Subscribe the host without leaking the concrete Qt signal contract."""
        self.projectStateChanged.connect(callback)

    def has_unsaved_changes(self) -> bool:
        """Public embedding API used by the host close coordinator."""
        return self.project_state().dirty

    def trigger_save(self) -> bool:
        """Public embedding API; return False when saving fails or is cancelled."""
        return self._save_project()

    def discard_unsaved(self) -> None:
        """Acknowledge that the current dirty state is intentionally discarded."""
        self._auto_save_timer.stop()
        self._auto_save_pending = False
        self._wait_for_recovery_worker()
        if self._project_dirty:
            try:
                backup = save_discarded_project_backup(
                    self._backup_root(),
                    self._current_project_data(),
                    source_project_path=self._project_path,
                    retention_days=DISCARDED_BACKUP_RETENTION_DAYS,
                )
                logging.getLogger(__name__).info(
                    "已保留字幕项目已放弃修改备份: named=%s",
                    self._project_path is not None,
                )
            except (OSError, TypeError, ValueError) as exc:
                logging.getLogger(__name__).warning(
                    "保留字幕项目已放弃修改备份失败: %s", exc
                )
                self._show_error_info_bar(
                    render_text("紧急备份失败"),
                    localized_processing_message(exc),
                    dedup_key="emergency-backup-failed",
                )
        self._set_project_dirty(False)
        self._cleanup_recovery_file()

    def is_busy(self) -> bool:
        """Return whether a render export is still running."""
        return self._render_thread is not None

    def update_blocking_labels(self) -> list[str]:
        return [render_text("字幕视频生成－视频导出中")] if self.is_busy() else []

    def _set_project_dirty(self, dirty: bool) -> None:
        self._project_session.set_dirty(dirty)
        if dirty:
            self._schedule_recovery_auto_save()
        elif hasattr(self, "_auto_save_timer"):
            self._auto_save_timer.stop()
        self._refresh_project_title()

    def _refresh_layout_canvas(self) -> None:
        """布局页画布和特效舞台显示当前字幕源的歌词；它们会合并多次通知，隐藏时不读取。"""
        if hasattr(self, "_property_panel"):
            self._property_panel.refresh_layout_source()

    def _mark_project_dirty(self) -> None:
        self._refresh_layout_canvas()
        if self._loading_project:
            return
        was_dirty, had_save_error = self._project_session.mark_dirty()
        self._schedule_recovery_auto_save()
        if not was_dirty or had_save_error:
            self._refresh_project_title()

    def _begin_project_generation(self) -> None:
        """Invalidate recovery jobs belonging to the previously loaded project."""
        if hasattr(self, "_roll_audition"):
            self._roll_audition.stop()
        self._project_session.begin_generation()
        self._project_missing_fonts = {}
        if hasattr(self, "_property_panel"):
            self._property_panel.set_project_generation(self._project_generation)
        self._project_deferred_loads = []
        self._roll_media_load_generation += 1  # 丢弃上一工程在途的素材读取结果
        self._roll_media_generations.clear()
        for tooltip in self._roll_media_tooltips.values():
            tooltip.close()
            tooltip.deleteLater()
        self._roll_media_tooltips.clear()
        if hasattr(self, "_project_deferred_load_timer"):
            self._project_deferred_load_timer.stop()
        self._auto_save_pending = False
        if hasattr(self, "_auto_save_timer"):
            self._auto_save_timer.stop()

    def _open_roll_defaults(self) -> None:
        """app 级「前黑/后黑默认值」：只影响之后新建的段。"""
        dialog = _RollDefaultsDialog(self._roll_defaults, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._roll_defaults = dialog.selection()
        self._property_panel.set_roll_defaults(self._roll_defaults)
        self._property_panel.set_rolls_state(self._pre_roll, self._post_roll)
        self._save_persisted_state()
        InfoBar.success(
            title=render_text("前黑/后黑默认值已更新"),
            content=render_text("之后新建的前黑/后黑将使用这些默认值；当前工程段保持不变。"),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2500,
        )

    def _open_auto_save_settings(self) -> None:
        dialog = _AutoSaveSettingsDialog(
            self._auto_save_enabled,
            self._auto_save_interval_minutes,
            self._project_backup_count,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        enabled, interval, backup_count = dialog.selection()
        self._configure_auto_save(
            enabled, interval, backup_count=backup_count, persist=True
        )
        InfoBar.success(
            title=render_text("自动保存设置已更新"),
            content=(
                render_text("已启用，每 {interval} 分钟保存一次恢复快照；手动保存保留 {backup_count} 份历史备份。", interval=interval, backup_count=backup_count)
                if enabled
                else render_text("已关闭自动保存；手动保存保留 {backup_count} 份历史备份。", backup_count=backup_count)
            ),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2500,
        )

    def _configure_auto_save(
        self,
        enabled: bool,
        interval_minutes: int,
        *,
        backup_count: Optional[int] = None,
        persist: bool,
    ) -> None:
        self._auto_save_enabled = bool(enabled)
        self._auto_save_interval_minutes = max(1, min(60, int(interval_minutes)))
        if backup_count is not None:
            self._project_backup_count = max(1, min(20, int(backup_count)))
        self._apply_auto_save_timer_config()
        if persist:
            self._save_persisted_state()
        if self._auto_save_enabled and self._project_dirty:
            self._schedule_recovery_auto_save()

    def _apply_auto_save_timer_config(self) -> None:
        self._auto_save_runtime.configure(
            enabled=self._auto_save_enabled,
            interval_ms=self._auto_save_interval_minutes * 60 * 1000,
        )

    def _schedule_recovery_auto_save(self) -> None:
        self._auto_save_runtime.schedule(
            enabled=self._auto_save_enabled and not self._loading_project
        )

    def _recovery_payload_snapshot(self) -> tuple[dict, int]:
        snapshot = self._recovery_policy.capture(
            self._current_project_data,
            project_path=self._project_path,
            generation=self._project_generation,
            revision=self._project_revision,
        )
        return snapshot.payload, snapshot.snapshot_id

    def _start_recovery_auto_save(self) -> None:
        if not self._auto_save_enabled or not self._project_dirty or self._loading_project:
            return
        payload, snapshot_id = self._recovery_payload_snapshot()
        self._auto_save_runtime.start(
            RecoverySaveRequest(
                path=self._recovery_path(),
                payload=payload,
                generation=self._project_generation,
                revision=self._project_revision,
                snapshot_id=snapshot_id,
            )
        )

    def _on_recovery_auto_save_success(
        self,
        path: Path,
        generation: int,
        revision: int,
        snapshot_id: int,
        _written: bool,
    ) -> None:
        self._last_auto_save_error = ""
        if generation != self._project_generation or revision <= self._saved_revision:
            self._cleanup_recovery_snapshot(path, snapshot_id)
            return
        self._refresh_project_title()

    def _on_recovery_auto_save_failure(
        self,
        _path: Path,
        generation: int,
        _revision: int,
        _snapshot_id: int,
        error: str,
    ) -> None:
        logging.getLogger(__name__).warning("字幕项目自动保存失败: %s", error)
        if generation != self._project_generation or error == self._last_auto_save_error:
            return
        self._last_auto_save_error = error
        self._show_error_info_bar(
            render_text("自动保存失败"),
            error,
            dedup_key="auto-save-failed",
        )

    def _on_recovery_auto_save_rerun_requested(self) -> None:
        if self._project_dirty and self._auto_save_enabled:
            QTimer.singleShot(0, self._start_recovery_auto_save)

    def _stop_auto_save_runtime(self, *, wait: bool) -> None:
        self._auto_save_runtime.stop_scheduling()
        if wait:
            self._wait_for_recovery_worker()

    def _wait_for_recovery_worker(self) -> bool:
        if self._auto_save_runtime.wait(AUTO_SAVE_THREAD_WAIT_MS):
            return True
        logging.getLogger(__name__).warning("等待字幕项目自动保存线程退出超时")
        # 仍在运行的 QThread 不能随窗口父链一起销毁（Qt 会 abort）：交给
        # runtime 接管其生命周期，跑完后自己 deleteLater。
        try:
            self._auto_save_runtime.detach_running_thread()
        except Exception:  # noqa: BLE001 — 收尾失败也不阻塞关闭
            logging.getLogger(__name__).warning(
                "接管自动保存线程失败", exc_info=True
            )
        return False

    @staticmethod
    def _cleanup_recovery_snapshot(path: Path, snapshot_id: int) -> None:
        ProjectRecoveryPolicy.cleanup_snapshot(path, snapshot_id)

    def _current_project_data(self) -> dict:
        if hasattr(self, "_export_width_spin"):
            self._flush_export_spin_edits()
        payload = self._project_document.to_project_data(
            screen=screen_settings_to_dict(self._screen_settings),
            selected_scheme_key=self._selected_scheme_key,
            output=project_output_payload(
                encoder_mode=str(self._export_encoder_combo.currentData() or ENCODER_CPU),
                crf=self._export_crf_spin.value(),
                bitrate_mbps=self._export_bitrate_spin.value(),
                encoding_parallelism=self._export_parallelism_spin.value(),
                preset=str(self._export_preset_combo.currentData() or DEFAULT_CPU_PRESET),
                codec=self._export_codec_value(),
                output_path=self._export_output_text(),
                clip_range=getattr(self, "_export_clip_range", None),
            ),
        )
        return self._merge_unresolved_resource_references(payload)

    def _merge_unresolved_resource_references(self, payload: dict) -> dict:
        """Keep skipped missing paths in the project without loading or dirtying them."""
        return self._project_session.merge_unresolved_resource_references(payload)

    @_suspend_source_reload
    def _apply_project_data(
        self,
        data: dict | _PreparedProject,
        *,
        defer_assets: bool = False,
        generation: Optional[int] = None,
        token: object = None,
    ) -> bool:
        """Apply one project payload; ``False`` means a newer action superseded it.

        ``generation``/``token`` belong to the action that started the load.  They
        are captured *before* the (nested event loop) file read, so a takeover that
        completes during that read is detected instead of being applied as ours.
        """
        if generation is None:
            generation = self._project_generation
        if token is None:
            token = self._project_load_progress_token
        if getattr(self, "_closing_window", False):
            raise ProjectTaskCanceled()
        if generation != self._project_generation:
            return False
        previous_loading = self._loading_project
        self._loading_project = True
        self._tracks_window_refresh_timer.stop()
        # 上一轮装配的延迟素材队列绝不允许跨代残留：残留会让
        # _source_reload_suspended 永远为真（外部字幕源从此不再自动重载）。
        self._clear_project_deferred_loads(finish_progress=False)
        self._defer_project_assets = bool(defer_assets)
        applied = False
        try:
            applied = self._apply_project_data_inner(data, generation, token)
        finally:
            self._loading_project = previous_loading
            self._defer_project_assets = False
        if applied and self._timing_track is not None:
            if not previous_loading and not self._project_deferred_loads:
                self._preview_window.refresh_preview()
            # 平台开关与拖入路径同款（见 _tracks_window_async_refresh_supported）：
            # 工程打开/恢复装配尾部的整轨窗口重算同样不该占 GUI 线程——恢复
            # 大工程时它与余白检查、GPU configure 并行竞争会饿死事件循环
            # （4.3.6/4.3.7 均有「打开/恢复工程未响应」报障，2026-10 探针定位
            # 为同族）。macOS 仍走同步旧路径，与拖入路径的预留口径一致。
            if defer_assets or _tracks_window_async_refresh_supported():
                self._tracks_window_refresh_timer.start(250)
            else:
                self._refresh_tracks_view_windows()
        return applied

    def _apply_project_data_inner(
        self,
        data: dict | _PreparedProject,
        generation: int,
        token: object,
    ) -> bool:
        try:
            _run_project_steps(
                self._project_data_steps(data, generation, token),
                self._progress_reporter(token),
                self._project_io.guard,
                self._io_scope,
            )
        except _ProjectAssemblySuperseded:
            return False
        return True

    def _assert_project_generation(self, generation: int) -> None:
        """Abort a staged assembly as soon as a newer project action took over."""
        if getattr(self, "_closing_window", False):
            raise ProjectTaskCanceled()
        if generation != self._project_generation:
            raise _ProjectAssemblySuperseded()

    def _prepare_project_data(self, data: dict, generation: int) -> _PreparedProject:
        """Validate and confirm source changes before replacing the current project."""
        def prepare():
            snapshot = deepcopy(data) if isinstance(data, dict) else {}
            sug_snapshots, removed = reconcile_sug_sources(snapshot)
            return _PreparedProject(ProjectLoadPlan.from_data(snapshot), sug_snapshots), removed

        prepared, removed = self._run_project_io(
            prepare, label=render_text("解析工程数据")
        )
        self._assert_project_generation(generation)
        if removed:
            if not fluent_question(
                self, render_text("字幕源结构已变化"),
                render_text("以下 SUG 字幕源已移除，无法恢复其本地设置。继续打开工程吗？\n{names}",
                            names="\n".join(removed)),
                yes_text=render_text("载入新字幕"), no_text=render_text("取消"), default_cancel=True,
            ):
                raise _ProjectAssemblySuperseded()
            self._assert_project_generation(generation)
        return prepared

    def _project_data_steps(self, data: dict | _PreparedProject, generation: int, token: object):
        prepared = data if isinstance(data, _PreparedProject) else self._prepare_project_data(data, generation)
        plan = prepared.plan
        sug_snapshots = prepared.sug_snapshots
        self._assert_project_generation(generation)
        self._project_document.remember_project_data_snapshot(plan.source_data)
        # 项目内容整体替换，旧的样式/轨道撤销记录全部失效
        self._clear_undo_history()
        # 上一个工程的导出预览帧、进度与状态也随之作废（新建/打开/导入/恢复同口径）。
        self._reset_export_run_display()
        yield 15, render_text("恢复样式与字体")
        # 1) 样式 / 屏幕 / 配色方案
        self._assert_project_generation(generation)
        self._screen_settings = plan.screen
        # 字体目录冷构建可达秒级且必须留在主线程——先给出可见占位再读取
        with font_list_loading_overlay(self):
            catalog = get_n3_font_catalog()
        # overlay 内部会 processEvents：挂载完成后重新校验代际再写样式。
        self._assert_project_generation(generation)
        # 本机没有的字体保留工程里的原名：渲染时临时替代，装上字体即可恢复，
        # 不把替代字体写进工程。缺了哪些在工程装配完成后一次提示。
        self._style, _font_names_changed = normalize_style_font_families(
            plan.style, catalog, keep_missing=True
        )
        saved_style = plan.source_data.get("style")
        self._project_missing_fonts = missing_style_font_references(
            self._style, catalog,
            saved_style=saved_style if isinstance(saved_style, dict) else {},
            audio_visualizer=plan.audio_visualizer,
        )
        # 布局目录随工程自包含：打开 .yurika / N3 导入不再自动把工程里的
        # 布局积累进布局预设库（2026-10 口径，入库只经手动「保存到布局库」）。
        # 自定义角色导航在工程装配末尾才齐全。保留待选的业务键，避免提前回填落到全局默认。
        selected_key = (
            plan.selected_scheme_key
            if plan.selected_scheme_key is not None
            else self._selected_scheme_key
        )
        self._property_panel.set_style(self._style)
        self._property_panel.mark_style_relayout_full()
        self._preview_panel.set_style(self._style)
        self._lyrics_panel.set_style(self._style)
        self._set_export_screen_controls(self._screen_settings)
        self._sync_preview_output_size()
        self._pump_load_events()
        yield 30, render_text("恢复导出设置")
        # 2) 导出参数
        self._assert_project_generation(generation)
        self._apply_output_settings(plan.output)
        self._pump_load_events()
        yield 40, render_text("加载主字幕")
        # 3) 素材（存在才加载；缺失静默跳过，不阻塞打开）
        self._assert_project_generation(generation)
        if plan.subtitle_path is not None and (
            plan.subtitle_path in sug_snapshots
            or self._run_project_io(
                lambda: plan.subtitle_path.is_file(), label=render_text("检查字幕文件")
            )
        ):
            # 检查/解析都是嵌套 I/O：进入加载和返回后都要校验代际。
            self._assert_project_generation(generation)
            self._pump_load_events()
            self.load_subtitle_source(
                plan.subtitle_path,
                sug_axis_singer_ids=plan.subtitle_sug_axis_singer_ids,
                sug_axis_name=plan.subtitle_sug_axis_name,
                sug_source_id=plan.subtitle_sug_source_id,
                sug_snapshot=sug_snapshots.get(plan.subtitle_path),
                sug_singer_guide_each_line=self._saved_loading_settings(
                    plan.source_data
                ).sug_singer_guide_each_line,
                source_line_group=source_line_group_from_dict(
                    plan.source_data.get("source_line_group")
                ),
                generation=generation,
                refresh_lyrics_panel=False,
            )
            self._assert_project_generation(generation)
            if self._timing_track is not None:
                applied_track_state = apply_track_project_data(
                    self._timing_track,
                    self._style,
                    plan.source_data,
                )
                self._warn_unmatched_hidden_lines(
                    render_text("主字幕"), applied_track_state.unmatched_hidden_lines
                )
            else:
                applied_track_state = None
            if (
                applied_track_state is not None
                and applied_track_state.char_role_labels_changed
            ):
                # 角色标注被工程数据改写：只更新角色选项/属性面板；表格由下方
                # 唯一一次带让出的重建统一刷新（避免同一 track 建两遍）。
                self._lyrics_panel.set_role_options(self._merged_role_options())
                self._property_panel.set_roles(self._content_role_options())
            guide_mismatches = (
                applied_track_state.guide_symbol_mismatches
                if applied_track_state is not None
                else ()
            )
            if guide_mismatches:
                rows = "、".join(str(row + 1) for row in guide_mismatches[:12])
                suffix = "…" if len(guide_mismatches) > 12 else ""
                fluent_warning(
                    self,
                    render_text("部分导唱符替换未应用"),
                    render_text("源字幕的行首标记已经变化，以下歌词行保持原文：{rows}{suffix}", rows=rows, suffix=suffix),
                )
            self._lyrics_panel.set_track(
                self._timing_track, yield_cb=self._pump_load_events
            )
            self._preview_panel.set_track(self._timing_track)
            self._pump_load_events()
            self._refresh_tracks_view_windows()
        # 字幕解析/加载是嵌套 I/O：返回后必须重新校验代际，旧 stage 不得继续
        # 把素材装进已经被新动作接管（甚至已清空）的会话。
        self._assert_project_generation(generation)
        self._pump_load_events()
        yield 65, render_text("恢复字幕布局")
        # 旧工程（schema < v3）与 N3 导入产物：空格宽度/字间距从方案域迁移到
        # 布局域。轨道可能缺失（无字幕源），此时按空行统计退化为全局值绑定。
        self._assert_project_generation(generation)
        migrated = self._style
        if plan.schema_version < 4:
            migrated = migrate_spacing_bindings_to_used_layouts(
                migrated,
                self._timing_track.lines if self._timing_track is not None else (),
            )
        if plan.schema_version < PROJECT_SCHEMA_VERSION:
            from krok_helper.subtitle_render.engine.style.style_semantics import (
                materialize_independent_styles,
            )
            migrated = materialize_independent_styles(migrated)
        if migrated != self._style:
            self._style = migrated
            self._property_panel.set_style(self._style)
            self._property_panel.mark_style_relayout_full()
            self._preview_panel.set_style(self._style)
            self._lyrics_panel.set_style(self._style)
            self._mark_project_dirty()
        yield 75, render_text("安排素材加载")
        self._assert_project_generation(generation)
        self._pump_load_events()
        if self._defer_project_assets:
            self._queue_project_deferred_loads(plan, generation, token, sug_snapshots)
        else:
            self._apply_extra_subtitle_sources(
                plan.extra_subtitle_sources, generation=generation, sug_snapshots=sug_snapshots
            )
            self._pump_load_events()
            if plan.background is not None:
                self._load_background_payload(
                    plan.background, generation=generation
                )
            elif plan.fallback_video_path is not None:
                if self._run_project_io(
                    lambda: plan.fallback_video_path.is_file(), label=render_text("检查背景视频")
                ):
                    self._assert_project_generation(generation)
                    self.load_video(
                        plan.fallback_video_path, generation=generation
                    )
            audio = plan.audio_path
            if audio is not None:
                if self._run_project_io(lambda: audio.is_file(), label=render_text("检查独立音频")):
                    self._assert_project_generation(generation)
                    if audio != self._video_path:
                        self.load_audio(audio, generation=generation)
        yield 85, render_text("恢复前后黑与角色")
        self._assert_project_generation(generation)
        self._pump_load_events()
        # 前黑/后黑配置只在工程打开时整体替换（加载态不发信号/不平移标题）。
        self._pre_roll = plan.pre_roll
        self._post_roll = plan.post_roll
        self._project_document.audio_visualizer = plan.audio_visualizer
        self._property_panel.set_audio_visualizer_state(plan.audio_visualizer)
        self._property_panel.set_rolls_state(self._pre_roll, self._post_roll)
        self._roll_refresh_generation += 1  # 丢弃装载前在途的异步结果
        roll_plan = self._current_roll_plan()
        self._preview_panel.set_roll_plan(roll_plan if roll_plan.active else None)
        self._transport_bar.set_roll_plan(roll_plan if roll_plan.active else None)
        self._tracks_view.set_timing_display_offset(roll_plan.lyric_shift_ms)
        self._refresh_audio_visualizer()
        # Project/N3 role payloads are authoritative.  Populate missing role
        # schemes only after those payloads have replaced source-LRC markers;
        # otherwise a transient ``【アクア】`` marker can auto-create an unrelated
        # palette before FontIndex=0 clears it back to the global N3 scheme.
        self._apply_project_role_options(plan.project_role_names)
        self._assert_project_generation(generation)
        self._property_panel.set_current_scheme_key(selected_key)
        self._selected_scheme_key = self._property_panel.current_scheme_key()

    def _apply_project_role_options(self, project_roles: object) -> None:
        """恢复工程保存的角色顺序，再追加歌词或标题中新发现的角色。"""
        content_roles = self._content_role_options()
        saved_order = []
        if isinstance(project_roles, list):
            # 忽略已无方案也未被内容引用的旧名字，避免载入时意外复活已删除的角色。
            available = set(content_roles).union(self._style.custom_style_schemes)
            for value in project_roles:
                name = str(value or "").strip()
                if name and name != TITLE_SCHEME_NAME and name in available:
                    saved_order.append(name)
        self._property_panel.set_roles(list(dict.fromkeys(saved_order + content_roles)))
        self._pump_load_events()
        self._apply_project_role_names(self._property_panel.role_names)
        self._lyrics_panel.set_role_options(self._merged_role_options())

    def _on_role_references_remapped(self, old: str, new: object) -> None:
        """记录角色改名 / 删除，交给随后的 ``_apply_style`` 与样式合成一步撤销。

        面板在写样式之前发这个信号，所以这里只登记；真正的改写发生在
        ``_apply_style`` 里，那条路径已经有「样式 + 轨道」的组合撤销条目。
        """

        name = str(old or "").strip()
        if not name:
            return
        target = None if new is None else str(new or "").strip() or None
        if target == name:
            return
        self._pending_role_remap = {name: target}

    def _consume_pending_role_remap(
        self,
    ) -> Optional[dict[str, Optional[str]]]:
        mapping = getattr(self, "_pending_role_remap", None)
        self._pending_role_remap = None
        return mapping or None

    def _apply_project_role_names(self, role_names: list[str]) -> None:
        """Mirror the UI role registry into project-owned document state."""
        self._project_document.role_names = [str(name) for name in role_names if name]

    def _on_role_order_changed(self, role_names: list[str]) -> None:
        """确认排序后同步工程与歌词菜单；歌词按角色名绑定，只需刷新选项。"""
        if role_names == self._project_document.role_names:
            return
        self._apply_project_role_names(role_names)
        self._lyrics_panel.set_role_options(self._merged_role_options())
        self._mark_project_dirty()

    def _queue_project_deferred_loads(
        self,
        plan: ProjectLoadPlan,
        generation: int,
        token: object,
        sug_snapshots: dict[Path, SugSnapshot],
    ) -> None:
        # deferred_assets() 会 stat 背景视频（网络盘可达秒级）：一并离线程。
        assets = self._run_project_io(
            lambda: [(asset.kind, asset.payload) for asset in plan.deferred_assets()],
            label=render_text("检查工程素材"),
        )
        # 这段 I/O 期间可能已被新装配接管：绝不改写新工程的队列/token。
        self._assert_project_generation(generation)
        # 只在本次装配队列中保留快照。副轴即便延迟加载，也与主轴来自同一次读盘。
        self._project_deferred_loads = [
            (kind, (payload, sug_snapshots) if kind == "extra_subtitle_sources" else payload)
            for kind, payload in assets
        ]
        self._project_deferred_load_generation = generation
        self._project_deferred_load_total = len(self._project_deferred_loads)
        self._project_deferred_load_progress_token = (
            token if self._project_deferred_loads else None
        )
        if self._project_deferred_loads:
            self._project_deferred_load_timer.start(500)

    def _clear_project_deferred_loads(
        self,
        *,
        finish_progress: bool,
        message: str | None = None,
        expected_generation: Optional[int] = None,
    ) -> None:
        """Drop the deferred queue in *every* termination path.

        A queue left non-empty keeps ``_source_reload_suspended`` true forever
        (external subtitle sources would never reload again) and, with the shared
        progress token, would keep a stale loading tooltip alive.  When
        ``expected_generation`` is given, a queue that already belongs to a newer
        generation is left untouched.
        """
        if (
            expected_generation is not None
            and self._project_deferred_load_generation != expected_generation
        ):
            return
        self._project_deferred_load_timer.stop()
        self._project_deferred_loads = []
        self._project_deferred_load_total = 0
        token = self._project_deferred_load_progress_token
        self._project_deferred_load_progress_token = None
        self._resume_source_reloads()
        if finish_progress:
            self._finish_project_load_progress(message, token)
        # 加载期间的轨道窗口重算被推迟过：队列排空/加载收尾时补一次。
        if (
            getattr(self, "_tracks_window_rerun_pending", False)
            and not self._loading_project
            and not getattr(self, "_closing_window", False)
        ):
            self._tracks_window_rerun_pending = False
            self._refresh_tracks_view_windows_async()

    @_suspend_source_reload
    def _process_project_deferred_load(self) -> None:
        queue_generation = self._project_deferred_load_generation
        queue_token = self._project_deferred_load_progress_token
        if (
            not self._project_deferred_loads
            or queue_generation != self._project_generation
        ):
            self._clear_project_deferred_loads(
                finish_progress=True, expected_generation=queue_generation
            )
            return
        kind, payload = self._project_deferred_loads.pop(0)
        total = max(1, getattr(self, "_project_deferred_load_total", 1))
        completed = total - len(self._project_deferred_loads) - 1
        labels = {
            "background": render_text("加载背景"),
            "video": render_text("加载视频"),
            "audio": render_text("加载音频"),
            "extra_subtitle_sources": render_text("加载副字幕"),
        }
        progress_token = queue_token
        self._on_project_load_progress(
            progress_token,
            90 + int(9 * completed / total),
            labels.get(kind, render_text("加载附加素材")),
        )
        was_loading = self._loading_project
        self._loading_project = True
        refresh_tracks = False
        try:
            if kind == "background" and isinstance(payload, dict):
                self._assert_project_generation(queue_generation)
                self._load_background_payload(payload, generation=queue_generation)
            elif kind == "video" and isinstance(payload, Path):
                if self._run_project_io(
                    lambda: payload.is_file(), label=render_text("检查背景视频")
                ):
                    self._assert_project_generation(queue_generation)
                    self.load_video(payload, generation=queue_generation)
            elif kind == "audio" and isinstance(payload, Path):
                if self._run_project_io(
                    lambda: payload.is_file(), label=render_text("检查独立音频")
                ):
                    self._assert_project_generation(queue_generation)
                    if payload != self._video_path:
                        self.load_audio(payload, generation=queue_generation)
            elif kind == "extra_subtitle_sources":
                extras, sug_snapshots = payload
                self._apply_extra_subtitle_sources(
                    extras, generation=queue_generation, sug_snapshots=sug_snapshots
                )
                refresh_tracks = True
        except ProjectTaskTimeout:
            # 超时不是取消：提示超时并清掉本队列（不能用「已取消」成功态）。
            self._notify_io_timeout()
            self._clear_project_deferred_loads(
                finish_progress=False, expected_generation=queue_generation
            )
            self._clear_project_load_progress(queue_token)
            return
        except ProjectTaskCanceled:
            self._clear_project_deferred_loads(
                finish_progress=True,
                message=render_text("已取消加载素材"),
                expected_generation=queue_generation,
            )
            return
        except _ProjectAssemblySuperseded:
            # 队列已被新代际接管：新队列归新会话所有，这里什么都不清。
            return
        except BaseException:
            # 队列绝不能留在半截（见 _clear_project_deferred_loads 注释）。
            self._clear_project_deferred_loads(
                finish_progress=True,
                message=render_text("素材加载中断"),
                expected_generation=queue_generation,
            )
            raise
        finally:
            self._loading_project = was_loading
        self._pump_load_events()
        if refresh_tracks and self._timing_track is not None:
            # 整轨窗口重算是秒级 GUI 活；延迟阶段不能再同步阻塞它，按平台路由。
            if _tracks_window_async_refresh_supported():
                self._tracks_view.set_style(self._style)
                self._refresh_tracks_view_windows_async()
            else:
                self._refresh_tracks_view_windows()
        # 嵌套 I/O 返回后按「本队列自己的代际」校验：全局字段可能已被新队列改写。
        if (
            self._project_deferred_load_generation != queue_generation
            or queue_generation != self._project_generation
        ):
            return
        if self._project_deferred_loads:
            self._project_deferred_load_timer.start(120)
        else:
            self._preview_window.refresh_preview()
            self._clear_project_deferred_loads(
                finish_progress=True, expected_generation=queue_generation
            )

    def _apply_output_settings(self, output: dict) -> None:
        output = migrate_encoding_defaults(output)
        clip_range = output.get("clip_range")
        self._export_clip_range = (
            tuple(clip_range) if isinstance(clip_range, (list, tuple))
            and len(clip_range) == 2 and all(type(t) is int for t in clip_range)
            and 0 <= clip_range[0] < clip_range[1] else None
        )
        directory_mode = output.get("directory_mode")
        custom_directory = output.get("custom_directory")
        if directory_mode in {EXPORT_DIR_SOURCE_VIDEO, EXPORT_DIR_CUSTOM}:
            if directory_mode != EXPORT_DIR_CUSTOM or (
                isinstance(custom_directory, str) and custom_directory.strip()
            ):
                self._export_dir_mode = str(directory_mode)
                self._export_custom_dir = str(custom_directory or "").strip()
        name_template = output.get("name_template")
        if isinstance(name_template, str) and name_template.strip():
            self._export_name_template = name_template.strip()
        encoder = output.get("encoder_mode")
        if encoder is not None:
            idx = self._export_encoder_combo.findData(
                normalize_encoder_mode(str(encoder))
            )
            if idx >= 0:
                self._export_encoder_combo.setCurrentIndex(idx)
        preset = output.get("preset")
        if isinstance(preset, str):
            p_idx = self._export_preset_combo.findData(preset)
            if p_idx >= 0:
                self._export_preset_combo.setCurrentIndex(p_idx)
        crf = output.get("crf")
        if isinstance(crf, (int, float)) and not isinstance(crf, bool):
            self._export_crf_spin.setValue(float(crf))
        self._export_bitrate_spin.setValue(
            normalize_video_bitrate_mbps(output.get("bitrate_mbps"))
        )
        self._export_parallelism_spin.setValue(
            normalize_encoding_parallelism(output.get("encoding_parallelism"))
        )
        codec = output.get("codec")
        if isinstance(codec, str):
            c_idx = self._export_codec_combo.findData(codec)
            if c_idx >= 0:
                self._export_codec_combo.setCurrentIndex(c_idx)
        output_format = output.get("output_format")
        if isinstance(output_format, str):
            f_idx = self._export_format_combo.findData(output_format)
            if f_idx >= 0:
                self._export_format_combo.setCurrentIndex(f_idx)
        try:
            gpu_default_version = int(
                output.get("gpu_preview_default_version", 0) or 0
            )
        except (TypeError, ValueError):
            gpu_default_version = 0
        gpu_env_override = os.environ.get("KROK_SUBTITLE_GPU_PREVIEW")
        if gpu_env_override is not None or _gpu_default_outdated(
            gpu_default_version, GPU_PREVIEW_DEFAULT_VERSION
        ):
            gpu_preview_on = gpu_preview_enabled()
        else:
            gpu_preview_on = bool(output.get("gpu_preview_enabled", True))
        try:
            gpu_export_default_version = int(
                output.get("gpu_export_default_version", 0) or 0
            )
        except (TypeError, ValueError):
            gpu_export_default_version = 0
        if _gpu_default_outdated(gpu_export_default_version, GPU_EXPORT_DEFAULT_VERSION):
            gpu_export_enabled = True
        else:
            gpu_export_enabled = bool(output.get("gpu_export_enabled", True))
        # GPU preferences are local application settings and are intentionally
        # absent from project files. Loading a project must not reset them.
        if not self._loading_project:
            preview_quality = normalize_preview_quality(
                output.get("preview_quality", DEFAULT_PREVIEW_QUALITY)
            )
            self._transport_bar.set_preview_quality(preview_quality)
            self._preview_panel.set_preview_quality(preview_quality)
            self._preview_window.set_live_preview(bool(output.get("live_preview", True)))
            self._gpu_preview_check.setChecked(gpu_preview_on)
            self._preview_panel.set_gpu_preview_enabled(gpu_preview_on)
            self._gpu_export_check.setChecked(gpu_export_enabled)
            self._rgb_composite_check.setChecked(bool(output.get("rgb_composite", False)))
            self._low_priority_export_check.setChecked(bool(output.get("low_priority_export", False)))
        if self._loading_project:
            # Project output names are authoritative.  Forget the previous
            # project's auto-generated name before its media starts loading.
            self._export_name_edit.clear()
            self._export_auto_name = ""
        out_path = output.get("output_path")
        if isinstance(out_path, str) and out_path.strip():
            path = Path(out_path.strip())
            self._export_name_edit.setText(path.stem)
        self._sync_export_directory()

    def _reset_export_settings_for_new_project(self) -> None:
        """Restore the last local export choices for a newly created project."""
        local_output = self._local_output_preferences
        controls = (
            self._export_encoder_combo,
            self._export_codec_combo,
            self._export_preset_combo,
            self._export_crf_spin,
            self._export_bitrate_spin,
            self._export_parallelism_spin,
            self._export_name_edit,
        )
        previous_signal_states = [control.blockSignals(True) for control in controls]
        try:
            encoder = normalize_encoder_mode(
                str(local_output.get("encoder_mode", ENCODER_CPU))
            )
            self._export_encoder_combo.setCurrentIndex(
                max(self._export_encoder_combo.findData(encoder), 0)
            )
            codec = local_output.get("codec", CODEC_H264)
            self._export_codec_combo.setCurrentIndex(
                max(self._export_codec_combo.findData(codec), 0)
            )
            preset = local_output.get("preset", DEFAULT_CPU_PRESET)
            preset_index = self._export_preset_combo.findData(preset)
            if preset_index < 0:
                preset_index = self._export_preset_combo.findData(DEFAULT_CPU_PRESET)
            self._export_preset_combo.setCurrentIndex(
                max(preset_index, 0)
            )
            self._export_crf_spin.setValue(
                normalize_quality(local_output.get("crf", DEFAULT_QUALITY))
            )
            self._export_bitrate_spin.setValue(
                normalize_video_bitrate_mbps(local_output.get("bitrate_mbps"))
            )
            self._export_parallelism_spin.setValue(
                normalize_encoding_parallelism(local_output.get("encoding_parallelism"))
            )
            name = self._default_export_name()
            self._export_name_edit.setText(name)
            self._export_auto_name = name
        finally:
            for control, was_blocked in zip(controls, previous_signal_states):
                control.blockSignals(was_blocked)
        # Directory mode/custom path is an app preference, not project state.
        self._sync_export_directory()
        self._update_export_encoder_controls()
        self._refresh_export_format_label()

    def _reset_export_run_display(self) -> None:
        """Forget the previous project's export frame, progress and status."""
        if self.is_busy() or getattr(self, "_benchmark_active", False):
            return
        self._export_preview_activity.set_desired(False)
        self._export_pending_progress = None
        self._export_pending_log = None
        self._export_preview_mtime_ns = 0
        self._cleanup_export_preview_dir()
        self._export_monitor_view.clear_frame()
        self._export_progress.setPaused(False)
        self._export_progress.setError(False)
        self._export_progress.setRange(0, 1)
        self._export_progress.setValue(0)
        show_status(self._export_status_label, "")
        show_status(self._export_eta_label, "")

    def _confirm_discard_changes(self) -> bool:
        """有未保存改动时弹确认；返回 True 表示可以继续（已处理）。"""
        return self._project_command_controller.confirm_discard(
            self,
            dirty=self._project_dirty,
            choose=fluent_choice,
            save=self._save_project,
            discard=self.discard_unsaved,
        )

    def _new_project(self) -> bool:
        if not self._confirm_discard_changes():
            return False
        # 新建工程不启动进度提示，也必须收掉上一轮加载残留的提示（否则它会
        # 一直停在「加载附加素材 90%」并被本次装配的进度串写）。
        self._clear_project_load_progress()
        self._clear_project_deferred_loads(finish_progress=False)
        self._begin_project_generation()
        self._clear_loaded_media()
        # 布局目录从预设库物化（勾选默认加载的条目），不再整库带入；
        # 标题引用按记忆的布局名（可为预设库名）解析，行数默认映射沿用
        # 应用级选择。
        try:
            applied = self._apply_project_data(
                {
                    "style": style_to_dict(
                        style_for_new_project(
                            self._app_default_style,
                            self._layout_presets,
                            title_layout_name=self._new_project_title_layout_name,
                        )
                    ),
                    "screen": screen_settings_to_dict(ScreenSettings()),
                    "selected_scheme_key": "global",
                }
            )
        except ProjectTaskTimeout:
            # 超时不是用户取消：装配可能已套了半份内容，收口到 coherent 空状态。
            self._notify_io_timeout()
            self._abort_project_open(
                Path("(新建工程)"),
                title=render_text("新建工程超时"),
                content=render_text("读取/初始化超时，已清空未命名工程。"),
                is_error=True,
            )
            return False
        except ProjectTaskCanceled:
            # 新建工程没有进度/取消 UI；只在关窗等边缘路径出现，干净退出即可。
            return False
        if applied is False:
            return False
        self._reset_export_settings_for_new_project()
        self._project_session.adopt_project_identity(
            path=None,
            disk_revision=None,
        )
        self._set_project_dirty(False)
        return True

    def reset_workflow_state(self) -> bool:
        """Start an empty project after the host has resolved unsaved changes."""
        if self.is_busy():
            return False
        return self._new_project()

    def _clear_loaded_media(self) -> None:
        """清空已加载的字幕 / 视频 / 音频，把各面板复位到空态（新建项目用）。"""
        previous_loading = self._loading_project
        self._loading_project = True
        try:
            self._project_document.clear_loaded_media()
            self._export_clip_range = None
            self._pre_roll = None
            self._post_roll = None
            self._project_document.audio_visualizer = None
            self._property_panel.set_audio_visualizer_state(None)
            self._refresh_audio_visualizer()
            self._roll_refresh_generation += 1  # 丢弃在途异步结果
            self._preview_panel.set_roll_plan(None)
            self._transport_bar.set_roll_plan(None)
            self._tracks_view.set_timing_display_offset(0)
            self._property_panel.set_rolls_state(None, None)
            self._active_source_index = 0
            self._active_title_index = None
            self._clear_undo_history()
            self._watch_primary_subtitle_source = False
            self._property_panel.set_n3_template_lyrics_directory(None)
            self._sync_audio_action_enabled()
            # 歌词列表回空态
            self._lyrics_panel.set_track(None)
            self._lyrics_panel.set_role_options([])
            self._lyrics_panel.set_sources([], 0)
            self._preview_panel.set_extra_tracks([])
            # 预览回空态：清字幕 + 视频 + 取消 populated
            self._preview_panel.set_track(None)
            self._preview_panel.set_video_source(None)
            self._preview_panel.set_populated(False)
            self._video_settings_panel.set_populated(False)
            # 角色注册表不在这里清：它是方案表的镜像，set_roles([]) 会被面板
            # 按当前（旧工程）方案表重新填满，只多发一次 rolesChanged；调用方
            # 紧接着的 _apply_project_data → _apply_project_role_options 会按
            # 新工程的方案表重建它。
            # 播放条 + 字幕轨道复位
            self._preview_window_controller.forget_position()
            self._transport_bar.set_audio_source(None)
            self._transport_bar.set_time(0)
            self._transport_bar.set_duration(0)
            self._tracks_view.set_tracks([])
            self._tracks_view.set_duration(0)
            self._tracks_view.set_time(0)
            self._set_layout_issues([])
            self._last_margin_warning_key = ""
            self._layout_issue_cache.clear()
        finally:
            self._loading_project = previous_loading
            self._sync_subtitle_source_watcher()

    def open_initial_project(self, project_path: Path | str) -> bool:
        """Open a project supplied by the host application at startup."""
        return self._open_project_path(
            Path(project_path).expanduser(),
            confirm_discard=False,
        )

    def _open_project(self) -> None:
        if not self._confirm_discard_changes():
            return
        path = self._project_command_controller.choose_open_path(
            self,
            current_project_path=self._project_path,
            initial_directory=self._initial_file_dialog_directory(),
            choose_file=QFileDialog.getOpenFileName,
        )
        if path is None:
            return
        self._remember_initial_file_directory(path)
        self._open_project_path(path, confirm_discard=False)

    # ------------------------------------------------------------------ project progress
    #
    # One token per user-visible load owns the StateToolTip.  Stage callbacks are
    # bound to that token, so an assembly that was superseded (new project, N3
    # import, recovery restore) can never write into another load's tooltip, and
    # every termination path (success / error / cancel / superseded) goes through
    # exactly one of _finish / _clear.

    def _progress_reporter(self, token: object):
        if token is None:
            return None

        def report(percent: int, message: str) -> None:
            self._on_project_load_progress(token, percent, message)

        return report

    def _on_project_load_progress(
        self,
        token: object,
        percent: int,
        message: str,
    ) -> None:
        if token is None or token is not self._project_load_progress_token:
            return
        tooltip = self._project_load_tooltip
        if tooltip is None:
            return
        previous, _ = self._project_load_progress
        percent = max(previous, min(100, int(percent)))
        self._project_load_progress = (percent, message)
        try:
            tooltip.setContent(progress_text(message, percent))
        except RuntimeError:  # tooltip already destroyed
            self._project_load_tooltip = None
            self._project_load_progress_token = None
            return
        if percent >= 100:
            self._finish_project_load_progress()

    def _start_project_load_progress(
        self,
        title: str | None = None,
        label: str | None = None,
    ) -> object:
        """Open a fresh progress tooltip and return its ownership token."""
        title = render_text("正在加载工程") if title is None else title
        label = render_text("读取工程文件") if label is None else label
        self._clear_project_load_progress()
        token = object()
        self._project_load_progress_token = token
        self._project_load_progress = (0, label)
        tooltip = RenderProgressTip(title, progress_text(label, 0), self)
        # 用户点掉提示只关 UI，不改变装配本身；同时断开 token，避免继续写它。
        tooltip.closedSignal.connect(
            lambda: self._forget_project_load_tooltip(tooltip)
        )
        tooltip.move(tooltip.getSuitablePos())
        tooltip.show()
        self._project_load_tooltip = tooltip
        return token

    def _forget_project_load_tooltip(self, tooltip: RenderProgressTip) -> None:
        if self._project_load_tooltip is tooltip:
            self._project_load_tooltip = None
            self._project_load_progress_token = None

    def _finish_project_load_progress(
        self,
        message: str | None = None,
        token: object = None,
    ) -> None:
        """Mark the load described by ``token`` as done (stale tokens are ignored)."""
        message = render_text("工程加载完成") if message is None else message
        if token is not None and token is not self._project_load_progress_token:
            return
        tooltip = self._project_load_tooltip
        self._project_load_tooltip = None
        self._project_load_progress_token = None
        if tooltip is None:
            return
        try:
            tooltip.setContent(progress_text(message, 100))
            tooltip.setState(True)
        except RuntimeError:  # already destroyed
            return

    def _clear_project_load_progress(self, token: object = None) -> None:
        """Drop the tooltip without a completion state (error / cancel / superseded)."""
        if token is not None and token is not self._project_load_progress_token:
            return
        tooltip = self._project_load_tooltip
        self._project_load_tooltip = None
        self._project_load_progress_token = None
        self._project_load_progress = (0, render_text("准备中…"))
        if tooltip is None:
            return
        try:
            tooltip.close()
            tooltip.deleteLater()
        except RuntimeError:  # already destroyed
            return

    # ------------------------------------------------------------------ io helpers

    def _run_project_io(self, work: Callable[[], Any], *, label: str = "") -> Any:
        """Run heavy project work off the GUI thread through the window runner."""
        runner = getattr(self, "_project_io", None)
        if runner is None:  # 构造早期 / 已销毁：退回同步执行
            return work()
        if getattr(self, "_closing_window", False):
            raise ProjectTaskCanceled()
        return runner.run_blocking(work, label=label, scope=self._io_scope)

    def _begin_io_scope(self, owner: str) -> tuple[ProjectTaskScope, bool]:
        """Start (or join) the cancellation scope of one user action.

        Returns ``(scope, created)``; only the creator may end it, so a nested
        operation can never disarm the outer action's cancel button.
        """
        scope = self._io_scope
        if scope is not None:
            return scope, False
        scope = ProjectTaskScope()
        self._io_scope = scope
        self._io_scope_owner = owner
        return scope, True

    def _end_io_scope(self, scope: ProjectTaskScope, created: bool) -> None:
        if created and self._io_scope is scope:
            self._io_scope = None
            self._io_scope_owner = None

    def _pump_load_events(self) -> None:
        """Keep the loading-tooltip animation alive during heavy GUI sub-steps.

        The tooltip's rotate animation is driven by a 50 ms ``QTimer`` on the GUI
        thread.  A stage that runs hundreds of milliseconds of pure QWidget work
        (panel rebuild, table fill) starves that timer and makes the load look
        frozen ("假异步").  Running a full ``processEvents`` per sub-step would
        also dispatch unrelated timers and measurably slow the load, so this
        advances just the progress tooltip's own animation at its native cadence
        and repaints that one widget synchronously.  Cheap enough to call from
        inside large fill loops.
        """
        now = time.monotonic()
        if now - getattr(self, "_load_animation_pumped_at", 0.0) < (
            _LOAD_ANIMATION_INTERVAL_S
        ):
            return
        self._load_animation_pumped_at = now
        tooltips = [
            getattr(self, "_project_load_tooltip", None),
            getattr(self, "_n3_import_tooltip", None),
            getattr(self, "_layout_check_tooltip", None),
        ]
        tooltips.extend(
            getattr(self, "_roll_media_tooltips", {}).values()
        )
        for tooltip in tooltips:
            if tooltip is None:
                continue
            timer = getattr(tooltip, "rotateTimer", None)
            try:
                if timer is not None and timer.isActive():
                    timer.timeout.emit()
                else:
                    self._warn_missing_tooltip_animation()
                tooltip.repaint()
            except RuntimeError:  # widget already destroyed
                continue

    def _warn_missing_tooltip_animation(self) -> None:
        """One-shot diagnostic when qfluentwidgets no longer exposes rotateTimer."""
        if getattr(self, "_load_animation_warned", False):
            return
        self._load_animation_warned = True
        logging.getLogger(__name__).warning(
            "StateToolTip 缺少 rotateTimer：加载进度动画退化为静态重绘"
        )

    def _run_cancelable_io(self, work: Callable[[], Any], *, label: str, owner: str):
        """Run one user-initiated import; a local cancel returns ``_IO_CANCELED``.

        When a project-level scope is already active the cancel belongs to that
        outer action, so it is re-raised instead of being swallowed here.
        """
        scope, created = self._begin_io_scope(owner)
        try:
            return self._run_project_io(work, label=label)
        except ProjectTaskTimeout:
            if not created:
                raise
            self._notify_io_timeout()
            return _IO_CANCELED
        except ProjectTaskCanceled:
            if not created:
                raise
            self._notify_io_canceled()
            return _IO_CANCELED
        finally:
            self._end_io_scope(scope, created)

    def _notify_io_canceled(self) -> None:
        InfoBar.info(
            title=render_text("已取消加载"),
            content=render_text("已停止读取，当前内容保持不变。"),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2500,
        )

    def _notify_io_timeout(self) -> None:
        self._show_error_info_bar(
            render_text("加载超时"),
            render_text("读取/解析超时（磁盘或外置工具无响应），已中止本次操作。"),
            dedup_key="io-timeout",
        )

    def _abort_project_open(
        self,
        path: Path,
        *,
        title: str | None = None,
        content: str = "",
        is_error: bool = False,
    ) -> None:
        """Return to a coherent empty project after a cancelled/superseded open."""
        title = render_text("已取消打开项目") if title is None else title
        # 旧工程在途的前/后黑素材回调按代际丢弃：取消也要推进代际。
        self._begin_project_generation()
        self._clear_project_deferred_loads(finish_progress=False)
        self._clear_project_load_progress()
        # 装配可能已套用了半份样式/素材：整体清回空态，别让取消后的未命名工程
        # 悄悄带着半截内容让用户保存。
        self._clear_loaded_media()
        self._reset_aborted_assembly_state()
        self._project_session.adopt_project_identity(
            path=None,
            disk_revision=None,
        )
        self._set_project_dirty(False)
        message = content or render_text("已停止加载：\n{path}", path=path)
        if is_error:
            self._show_error_info_bar(
                title,
                message,
                dedup_key=f"project-open-abort:{title}:{path}",
            )
            return
        InfoBar.warning(
            title=title,
            content=message,
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=3500,
        )

    def _reset_aborted_assembly_state(self) -> None:
        """Drop style/screen/export values a cancelled assembly may have applied."""
        try:
            from krok_helper.subtitle_render.engine.style.style_semantics import (
                materialize_independent_styles,
            )
            self._style = materialize_independent_styles(
                ensure_page_layout_defaults(factory_style(get_n3_font_catalog()))
            )
            self._property_panel.set_style(self._style)
            self._property_panel.mark_style_relayout_full()
            self._preview_panel.set_style(self._style)
            self._lyrics_panel.set_style(self._style)
            self._screen_settings = ScreenSettings()
            self._set_export_screen_controls(self._screen_settings)
            self._sync_preview_output_size()
            self._reset_export_settings_for_new_project()
        except Exception:  # noqa: BLE001 — 收口尽力而为，不能再抛进取消路径
            logging.getLogger(__name__).warning(
                "取消装载后复位样式/导出设置失败", exc_info=True
            )

    @_suspend_source_reload
    def _open_project_path(
        self,
        path: Path,
        *,
        confirm_discard: bool = True,
    ) -> bool:
        """Open a ``.yurika`` project selected from the menu or dropped。

        ``.n3proj`` 在这里改道走 N3 导入：它是个 zip，按 ``.yurika`` 的路子读会
        撞上一句谁也看不懂的 ``'utf-8' codec can't decode byte 0x.. ``。拖进来时
        本来就是按扩展名分流的，从「打开」菜单或命令行进来的却不是 —— 同一个文件
        两条路两种结果。
        """
        path = Path(path)
        if path.suffix.lower() == N3_PROJECT_FILE_SUFFIX:
            return self._import_n3_project_path(path, confirm_discard=confirm_discard)
        if confirm_discard and not self._confirm_discard_changes():
            return False
        # 读取成功前不动现有会话：失败/超时要让用户原来的工程原样保留。
        scope, created = self._begin_io_scope("project-open")
        token = self._start_project_load_progress()
        attempt_generation = self._project_generation
        phase = {"mutating": False}
        try:
            return self._open_project_path_scoped(
                path, token, attempt_generation, phase
            )
        except ProjectTaskTimeout:
            if phase["mutating"] and self._project_generation == attempt_generation:
                # 装配已经开始且仍是我们的会话：收口到 coherent 空状态。
                self._abort_project_open(
                    path,
                    title=render_text("加载工程超时"),
                    content=render_text("读取或解析超时，已停止加载：\n{path}", path=path),
                    is_error=True,
                )
            elif phase["mutating"]:
                # 代际已变（新动作接管）：绝不清空新会话，只收掉本轮提示。
                self._clear_project_load_progress(token)
            elif self._project_generation == attempt_generation:
                self._clear_project_load_progress(token)
                self._show_error_info_bar(
                    render_text("加载工程超时"),
                    render_text("读取工程文件超时，当前工程保持不变：\n{path}", path=path),
                    dedup_key=f"project-open-timeout:{path}",
                )
            return False
        except ProjectTaskCanceled:
            if phase["mutating"] and self._project_generation == attempt_generation:
                # 装配已开始：与超时一样收口到 coherent 空状态。
                self._abort_project_open(path)
            elif not phase["mutating"]:
                # 还停留在读取阶段：旧工程原样保留，只提示已取消。
                self._notify_io_canceled()
            else:
                self._clear_project_load_progress(token)
            return False
        finally:
            self._end_io_scope(scope, created)
            # 只有当延迟队列属于本轮加载时才由这里收尾；否则归队列自己的 token。
            if self._project_deferred_load_progress_token is not token:
                self._clear_project_load_progress(token)

    def _open_project_path_scoped(
        self,
        path: Path,
        token: object,
        attempt_generation: int,
        phase: dict,
    ) -> bool:
        try:
            loaded = self._run_project_io(
                lambda: self._project_controller.open(path), label=render_text("读取工程文件")
            )
            if attempt_generation != self._project_generation:
                return False
            prepared = self._prepare_project_data(loaded.data, attempt_generation)
        except _ProjectAssemblySuperseded:
            return False
        except (OSError, ValueError) as exc:
            fluent_error(
                self,
                render_text("打开项目失败"),
                render_text("无法读取项目文件：\n{path}\n\n{exc}", path=path, exc=exc),
                copyable=True,
            )
            return False
        # 读取期间可能已有更新的工程动作接管：先校验，再动任何会话状态。
        if attempt_generation != self._project_generation:
            return False
        data = loaded.data
        missing_resources = loaded.missing_resources
        # 读取成功：这一刻才推进代际、丢弃上一轮延迟素材链并清空旧媒体。
        self._clear_project_deferred_loads(finish_progress=False)
        self._begin_project_generation()
        generation = self._project_generation
        phase["mutating"] = True
        self._clear_loaded_media()
        if (
            self._apply_project_data(
                prepared,
                defer_assets=True,
                generation=generation,
                token=token,
            )
            is False
        ):
            # 装配期间被更新的工程动作接管：不覆盖新会话的身份/进度。
            return False
        if generation != self._project_generation:
            return False
        self._pump_load_events()
        self._project_session.adopt_project_identity(
            path=path,
            disk_revision=loaded.revision,
            missing_resources=missing_resources,
            source_data=data,
            source_snapshot=self._project_document.preserved_project_data,
        )
        self._set_project_dirty(False)
        self._record_recent_project(path)
        self._on_project_load_progress(
            token,
            90 if self._project_deferred_loads else 100,
            render_text("加载附加素材") if self._project_deferred_loads else render_text("工程加载完成"),
        )
        if missing_resources:
            fluent_warning(
                self,
                render_text("项目已打开，但部分素材未找到"),
                render_text("以下素材路径无效，已跳过加载：\n\n")
                + "\n".join(
                    f"• {label}：{path}" for label, path in missing_resources
                ),
                copyable=True,
            )
        self._report_missing_project_fonts()
        return True

    @staticmethod
    def _missing_project_resources(data: dict) -> list[tuple[str, Path]]:
        """Collect missing project assets without blocking project loading."""
        return find_missing_project_resources(data)

    def _resolve_unresolved_resource_labels(self, labels: set[str]) -> None:
        """Drop unresolved references replaced explicitly by the user."""
        changed = self._project_session.resolve_missing_resource_labels(labels)
        if changed and not self._loading_project:
            self._refresh_project_title()

    def _refresh_missing_resource_status(self, _checked: bool = False) -> None:
        """Refresh availability only; never load assets or mark project dirty."""
        if not self._missing_resources:
            InfoBar.info(
                title=render_text("素材状态"),
                content=render_text("当前项目没有已知的缺失素材。"),
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=2500,
            )
            return
        current = self._missing_resources
        source = self._missing_resource_source_data

        def still_missing_rows():
            if isinstance(source, dict):
                return {
                    (label, str(path))
                    for label, path in find_missing_project_resources(source)
                }
            return {(label, str(path)) for label, path in current if not path.is_file()}

        try:
            still_missing = self._run_cancelable_io(
                still_missing_rows, label=render_text("检查素材状态"), owner="resource-status"
            )
        except ProjectTaskCanceled:
            raise
        if still_missing is _IO_CANCELED:
            return
        remaining = tuple(
            item for item in current if (item[0], str(item[1])) in still_missing
        )
        recovered_count = len(current) - len(remaining)
        self._missing_resources = remaining
        self._refresh_project_title()
        InfoBar.success(
            title=render_text("素材状态已刷新"),
            content=(
                render_text("已恢复 {recovered_count} 项素材路径，项目内容未自动修改。", recovered_count=recovered_count)
                if recovered_count
                else render_text("仍有 {count} 项素材缺失。", count=len(remaining))
            ),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=3500,
        )

    def _open_project_backup_directory(self, _checked: bool = False) -> None:
        directory = self._backup_root()
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            fluent_error(
                self,
                render_text("无法打开备份目录"),
                f"{directory}\n\n{exc}",
                copyable=True,
            )
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
            fluent_error(
                self,
                render_text("无法打开备份目录"),
                str(directory),
                copyable=True,
            )

    def _import_n3_project(self) -> None:
        """导入 NicoKaraMaker3 项目（.n3proj）：素材 / 字体配色 / 布局 / 标题 / 输出。"""
        if not self._confirm_discard_changes():
            return
        path = self._n3_import_controller.choose_path(
            self,
            current_project_path=self._project_path,
            initial_directory=self._initial_file_dialog_directory(),
            choose_file=QFileDialog.getOpenFileName,
        )
        if path is None:
            return
        self._remember_initial_file_directory(path)
        self._import_n3_project_path(path, confirm_discard=False)

    def _import_n3_project_path(
        self,
        path: Path,
        *,
        confirm_discard: bool = True,
    ) -> bool:
        """Import an N3 project selected from the menu or dropped onto a panel.

        读取与字幕源 ``.sug`` 重建放到后台线程执行，前台经 StateToolTip 报
        进度；完成后回 UI 线程套用工程。返回 True 表示导入已启动（不是已
        完成）。
        """
        path = Path(path)
        if confirm_discard and not self._confirm_discard_changes():
            return False
        if self._n3_import_worker is not None:
            InfoBar.info(
                title=render_text("正在导入 N3 项目"),
                content=render_text("请等待当前导入完成后再试。"),
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=2500,
            )
            return False
        worker = _N3ImportWorker(path, self._n3_import_controller.load)
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progressChanged.connect(self._on_n3_import_progress)
        worker.succeeded.connect(self._on_n3_import_succeeded)
        worker.failed.connect(self._on_n3_import_failed)
        # 线程收尾：run 返回后退出事件循环，对象随线程销毁。
        worker.succeeded.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._n3_import_worker = worker
        self._n3_import_thread = thread
        self._n3_import_path = path
        self._n3_import_generation = self._project_generation
        self._n3_import_tooltip: Optional[RenderProgressTip] = None
        # 短导入（<400ms）不打扰用户；仍在跑才弹 StateToolTip。
        self._n3_import_tooltip_timer.start()
        thread.start()
        return True

    def _on_n3_import_progress(self, percent: int, message: str) -> None:
        if self._n3_import_worker is None or getattr(self, "_closing_window", False):
            return
        if self._n3_import_tooltip is not None:
            self._n3_import_tooltip.setContent(progress_text(message, percent))

    def _show_n3_import_tooltip(self) -> None:
        if self._n3_import_worker is None or self._n3_import_tooltip is not None:
            return
        tooltip = RenderProgressTip(render_text("正在导入 N3 项目"), render_text("准备中…"), self)
        tooltip.move(tooltip.getSuitablePos())
        tooltip.show()
        self._n3_import_tooltip = tooltip

    def _dismiss_n3_import_tooltip(self) -> None:
        tooltip = self._n3_import_tooltip
        self._n3_import_tooltip = None
        if tooltip is not None:
            tooltip.close()

    def _on_n3_import_succeeded(self, worker: "_N3ImportWorker", result) -> None:
        if self._n3_import_worker is not worker:
            return  # 过期结果（新的导入已开始），丢弃
        if getattr(self, "_closing_window", False):
            return  # 关窗收尾中：迟到的装配不再碰窗口
        path = self._n3_import_path
        generation = getattr(self, "_n3_import_generation", None)
        self._n3_import_worker = None
        self._n3_import_thread = None
        self._n3_import_path = None
        self._n3_import_tooltip_timer.stop()
        self._dismiss_n3_import_tooltip()
        if generation is not None and generation != self._project_generation:
            # 导入期间用户已经打开/恢复了别的工程：丢弃这份旧结果，不能覆盖。
            InfoBar.info(
                title=render_text("已忽略过期的 N3 导入"),
                content=render_text("导入期间已切换到其他工程，本次导入已丢弃：\n{path}", path=path),
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=4000,
            )
            return
        self._finish_n3_import(result, path, generation=generation)

    def _on_n3_import_failed(self, worker: "_N3ImportWorker", message: str) -> None:
        if self._n3_import_worker is not worker:
            return
        if getattr(self, "_closing_window", False):
            return
        path = self._n3_import_path
        generation = getattr(self, "_n3_import_generation", None)
        self._n3_import_worker = None
        self._n3_import_thread = None
        self._n3_import_path = None
        self._n3_import_tooltip_timer.stop()
        self._dismiss_n3_import_tooltip()
        if generation is not None and generation != self._project_generation:
            return  # 过期失败也不再打扰用户
        fluent_error(
            self,
            render_text("导入失败"),
            render_text("无法读取 NicoKaraMaker3 项目文件：\n{path}\n\n{message}", path=path, message=localized_processing_message(message)),
        )

    def _finish_n3_import(
        self, result, path: Path, *, generation: Optional[int] = None
    ) -> None:
        """后台导入完成后在 UI 线程套用工程（同步，供完成回调与测试复用）。"""
        if generation is not None and generation != self._project_generation:
            return
        # 先停掉上一轮加载的延迟素材链并推进代际，避免旧队列/旧回调串写。
        self._clear_project_deferred_loads(finish_progress=False)
        self._begin_project_generation()
        attempt_generation = self._project_generation
        phase = {"mutating": False}
        scope, created = self._begin_io_scope("n3-import")
        token = self._start_project_load_progress(render_text("正在导入 N3 项目"), render_text("套用工程设置"))
        try:
            self._finish_n3_import_scoped(
                result, path, token, attempt_generation, phase
            )
        except ProjectTaskTimeout:
            if phase["mutating"] and self._project_generation == attempt_generation:
                self._abort_project_open(
                    path,
                    title=render_text("导入 N3 项目超时"),
                    content=render_text("读取或解析超时，已停止导入：\n{path}", path=path),
                    is_error=True,
                )
            elif self._project_generation == attempt_generation:
                self._clear_project_deferred_loads(
                    finish_progress=False, expected_generation=attempt_generation
                )
                self._clear_project_load_progress(token)
                self._show_error_info_bar(
                    render_text("导入 N3 项目超时"),
                    render_text("读取或解析超时，已停止导入：\n{path}", path=path),
                    dedup_key=f"n3-import-timeout:{path}",
                )
            # 代际已变：旧导入的超时不得碰新会话的队列/进度/提示。
        except ProjectTaskCanceled:
            if self._project_generation == attempt_generation:
                self._clear_project_deferred_loads(finish_progress=False)
                self._abort_project_open(
                    path,
                    title=render_text("已取消导入 N3 项目"),
                    content=render_text("已停止导入，当前项目已清空。"),
                )
        finally:
            self._end_io_scope(scope, created)
            if not self._project_deferred_loads:
                self._clear_project_load_progress(token)

    def _finish_n3_import_scoped(
        self, result, path: Path, token: object, generation: int, phase: dict
    ) -> None:
        previous_loading = self._loading_project
        self._loading_project = True
        phase["mutating"] = True
        try:
            self._clear_loaded_media()
            applied = self._apply_project_data(
                result.project_data, generation=generation, token=token
            )
        finally:
            self._loading_project = previous_loading
        if applied is False:
            return
        if generation != self._project_generation:
            return
        # Opening a saved .yurika project must preserve its explicit canvas,
        # but a direct N3 import uses the referenced video's actual dimensions.
        # N3 visual fields are already absolute target pixels, so rebase their
        # reference heights before changing the canvas instead of scaling the
        # values a second time (for example, 180 px must stay 180 px at 4K).
        if self._video_info is not None:
            video_height = self._video_info.display_size[1]
            if video_height > 0:
                self._style = self._n3_import_controller.rebase_style_for_video(
                    self._style,
                    video_height,
                )
                self._property_panel.set_style(self._style)
                self._property_panel.mark_style_relayout_full()
                self._preview_panel.set_style(self._style)
                self._lyrics_panel.set_style(self._style)
            self._screen_settings = replace(
                self._screen_settings, resolution_mode="source"
            )
            self._sync_output_size_to_video(self._video_info)
        self._preview_window.refresh_preview()
        # 导入的是外来工程：保存时必须另存为 .yurika，因此视为未命名 + 有改动。
        missing_resources = self._run_project_io(
            lambda: self._missing_project_resources(result.project_data),
            label=render_text("检查工程素材"),
        )
        if generation != self._project_generation:
            return
        self._pump_load_events()
        self._project_session.adopt_project_identity(
            path=None,
            disk_revision=None,
            missing_resources=missing_resources,
            source_data=result.project_data,
            source_snapshot=self._project_document.preserved_project_data,
        )
        self._set_project_dirty(True)
        self._on_project_load_progress(token, 100, render_text("工程加载完成"))
        if result.warnings:
            fluent_info(
                self,
                render_text("导入完成（部分设置需注意）"),
                render_text("已导入 N3 项目，以下内容请检查：\n\n")
                + "\n".join(f"• {localized_processing_message(warning)}" for warning in result.warnings),
                copyable=True,
            )
        else:
            InfoBar.success(
                title=render_text("N3 项目导入完成"),
                content=path.name,
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=2500,
            )
        self._report_missing_project_fonts()

    def _save_project(self) -> bool:
        if self._project_path is None:
            return self._save_project_as()
        return self._write_project(self._project_path, allow_relocate=True)

    def _save_project_as(self) -> bool:
        path = self._project_command_controller.choose_save_path(
            self,
            current_project_path=self._project_path,
            subtitle_path=self._subtitle_path,
            video_path=self._video_path,
            project_folder=current_project_folder().active_dir(),
            choose_file=QFileDialog.getSaveFileName,
        )
        if path is None:
            return False
        return self._write_project(path)

    def _write_project(self, path: Path, *, allow_relocate: bool = False) -> bool:
        """把工程写到 ``path``；``allow_relocate`` 时位置不可用就引导另存。

        ``allow_relocate`` 只给「保存当前工程」用：原位置（盘符、网络共享、
        目录）不可用时直接报错会让导出前的保存走进死路——用户点了「保存并
        导出」，工程却怎么也建不出来。磁盘满、文件被占用这类换个位置也救不
        了的失败照旧只报错；另选位置本身是用户刚挑的路径，失败也不再二次弹
        窗（否则会形成弹窗循环）。
        """
        path = Path(path)
        preflight = self._project_command_controller.preflight_save(
            self,
            path=path,
            current_project_path=self._project_path,
            known_disk_revision=self._project_disk_revision,
            inspect=self._project_controller.inspect,
            choose=fluent_choice,
        )
        if preflight.action == ProjectSaveAction.INSPECTION_FAILED:
            self._project_session.record_save_inspection_failure(preflight.error)
            self._refresh_project_title()
            fluent_error(
                self,
                render_text("无法检查项目文件"),
                render_text("保存前无法确认文件是否被外部修改：\n{path}\n\n{error}", path=path, error=localized_processing_message(preflight.error)),
                copyable=True,
            )
            return False
        if preflight.action == ProjectSaveAction.SAVE_AS:
            return self._save_project_as()
        if preflight.action != ProjectSaveAction.CONTINUE:
            return False
        # Ctrl+S 不会移走输入焦点，先把标题文字计入本次保存的工程版本。
        self._property_panel.flush_title_text()
        previous_recovery_path = self._recovery_path()
        self._recovery_policy.invalidate(previous_recovery_path, delete=False)
        self._auto_save_timer.stop()
        self._auto_save_pending = False
        self._wait_for_recovery_worker()
        revision_at_save = self._project_session.begin_save()
        self._refresh_project_title()
        backup_errors: list[OSError] = []
        try:
            saved_disk_revision = self._project_controller.save(
                path,
                self._current_project_data(),
                backup_root=self._backup_root(),
                backup_count=self._project_backup_count,
                on_backup_error=backup_errors.append,
            )
        except (OSError, TypeError, ValueError) as exc:
            self._project_session.fail_save(localized_processing_message(exc))
            self._refresh_project_title()
            self._schedule_recovery_auto_save()
            logging.getLogger(__name__).warning(
                "字幕项目保存失败: named=%s error_type=%s",
                self._project_path is not None,
                type(exc).__name__,
            )
            if allow_relocate and project_location_unavailable(exc):
                # 原工程位置不可写（磁盘拔除、网络共享断开、目录被删）时不要
                # 只剩一个 WinError：给用户换个位置把工程存下来，导出才能继续。
                if fluent_question(
                    self,
                    render_text("工程保存位置不可用"),
                    render_text("无法写入项目文件：\n{path}\n\n{exc}\n\n该位置可能已被删除、磁盘未连接或网络共享已断开。是否另选位置保存工程？", path=path, exc=exc),
                    yes_text=render_text("另选位置保存"),
                    no_text=render_text("取消"),
                    default_cancel=True,
                ):
                    return self._save_project_as()
            fluent_error(
                self,
                render_text("保存项目失败"),
                render_text("无法写入项目文件：\n{path}\n\n{exc}", path=path, exc=exc),
                copyable=True,
            )
            return False
        self._project_session.complete_save(
            path=path,
            disk_revision=saved_disk_revision,
            saved_revision=revision_at_save,
        )
        self._set_project_dirty(False)
        self._record_recent_project(path)
        self._cleanup_recovery_file(previous_recovery_path)
        self._cleanup_recovery_file()
        InfoBar.success(
            title=render_text("项目已保存"),
            content=str(path),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2500,
        )
        if backup_errors:
            InfoBar.warning(
                title=render_text("旧版本备份失败"),
                content=render_text("工程已保存，但保存前的版本没有备份成功：\n{error}", error=localized_processing_message(backup_errors[0])),
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=8000,
            )
        return True

    def _make_preview_tab(self, *, defer_editors=False):
        page = PreviewWorkspaceView(
            parent=self._stack,
            defer_controls=True,
            defer_editors=defer_editors,
            owner=self,
            style=self._style,
            style_presets=self._style_presets,
            output_width=self._screen_settings.width,
            output_height=self._screen_settings.height,
            preview_fps=self._screen_settings.fps,
            splitter_ratio=self._preview_splitter_ratio,
            background_extensions={
                ".mp4",
                ".mkv",
                ".mov",
                ".webm",
                ".avi",
                ".flv",
                *IMAGE_EXTENSIONS,
                PROJECT_FILE_SUFFIX,
                N3_PROJECT_FILE_SUFFIX,
            },
        )
        yield from page.prepare_controls()
        page.layoutIssuesRequested.connect(self._show_layout_issues)
        page.previewWindowRequested.connect(self._show_preview_window)
        page.backgroundVideoRequested.connect(self._browse_video)
        page.backgroundImageRequested.connect(self._browse_background_image)
        page.backgroundSequenceRequested.connect(
            self._browse_background_sequence
        )
        page.solidBackgroundRequested.connect(self._choose_solid_background)
        page.audioVisualizerRequested.connect(self._choose_audio_visualizer)

        controls = page.controls
        # Compatibility aliases keep the coordinator stable while the view
        # becomes the unique owner of preview workspace construction.
        self._preview_body_splitter = controls.body_splitter
        self._preview_splitter = controls.workspace_splitter
        self._preview_window = controls.preview_window
        self._preview_panel = controls.preview_panel
        # 大图解码（含图片序列逐帧）走窗口的后台执行器，预览线程只做合成。
        self._preview_panel.set_image_loader(self._start_background_image_decode)
        self._transport_bar = controls.transport_bar
        self._lyrics_panel = controls.lyrics_panel
        self._property_panel = controls.property_panel
        self._property_panel.set_effect_view(self._effect_view)
        self._property_panel.effectViewChanged.connect(self._on_effect_view_changed)
        self._property_panel.set_layout_order(self._layout_order)
        self._lyrics_panel.set_layout_order(self._layout_order)
        self._property_panel.set_roll_defaults(self._roll_defaults)
        self._property_panel.set_rolls_state(self._pre_roll, self._post_roll)
        # 非模态确认框打开期间允许切换工程；面板按代号丢弃过期操作。
        self._property_panel.set_project_generation(self._project_generation)
        self._layout_issues_button = controls.layout_issues_button
        self._show_preview_btn = controls.show_preview_button
        self._video_settings_panel = controls.video_settings_panel
        self._tracks_view = controls.tracks_view

        self._preview_window.userClosed.connect(
            self._on_preview_window_user_closed
        )
        self._preview_panel.pathDropped.connect(self._load_dropped_background)
        self._preview_panel.browseRequested.connect(self._browse_background_media)

        self._lyrics_panel.pathDropped.connect(self._load_dropped_subtitle)
        self._lyrics_panel.browseRequested.connect(self._browse_subtitle)
        self._lyrics_panel.roleChanged.connect(self._on_lyrics_role_changed)
        self._lyrics_panel.roleChangeRequested.connect(
            self._on_lyrics_roles_changed
        )
        self._lyrics_panel.charRolesChanged.connect(
            self._on_lyrics_char_roles_changed
        )
        self._lyrics_panel.guideCharRolesChanged.connect(
            self._on_guide_char_roles_changed
        )
        self._lyrics_panel.inlineCharEditChanged.connect(
            self._on_inline_char_edit_changed
        )
        self._lyrics_panel.guideSymbolImportRequested.connect(
            self._on_guide_symbol_import_requested
        )
        self._lyrics_panel.guideSymbolRemoveRequested.connect(
            self._on_guide_symbol_remove_requested
        )
        self._lyrics_panel.autoChorusRequested.connect(
            self._on_auto_chorus_requested
        )
        self._lyrics_panel.guidePrefixReplaceRequested.connect(
            self._on_guide_prefix_replace_requested
        )
        self._lyrics_panel.titleEditRequested.connect(
            self._freeze_title_template_for_character_edit
        )
        self._lyrics_panel.lineSelectionChanged.connect(self._sync_effect_lines)
        self._lyrics_panel.lineEffectsRequested.connect(self._show_line_effects)
        self._lyrics_panel.lineEffectsResetRequested.connect(self._reset_line_effects)
        self._lyrics_panel.lineVisibilityRequested.connect(self._on_line_visibility_requested)
        self._lyrics_panel.wipeReverseRequested.connect(
            self._on_wipe_reverse_requested
        )
        self._lyrics_panel.volumeHostRequested.connect(
            self._on_volume_host_requested
        )
        self._lyrics_panel.litHostRequested.connect(
            self._on_lit_host_requested
        )
        self._lyrics_panel.rowClicked.connect(self._on_lyrics_row_clicked)
        self._lyrics_panel.layoutChangeRequested.connect(
            self._on_layout_change_requested
        )
        self._lyrics_panel.sourceSelected.connect(self._on_source_selected)
        self._lyrics_panel.sourceAddRequested.connect(
            self._on_source_add_requested
        )
        self._lyrics_panel.sourceRemoveRequested.connect(
            self._on_source_remove_requested
        )
        self._lyrics_panel.sourceReplaceRequested.connect(
            self._on_source_replace_requested
        )
        self._lyrics_panel.sourceRefreshRequested.connect(
            self._on_source_refresh_requested
        )
        self._lyrics_panel.sourceSettingsRequested.connect(
            self._on_source_settings_requested
        )
        self._lyrics_panel.pageBoundaryRequested.connect(
            self._on_page_boundary_requested
        )
        self._lyrics_panel.pageMoveRequested.connect(
            self._on_page_move_requested
        )

        self._transport_bar.timeChanged.connect(self._preview_panel.set_time)
        self._transport_bar.seekRequested.connect(self._preview_panel.seek)
        # 前黑/后黑段音频作为跨段时钟锚定源（无段音频时回退墙钟/主媒体）。
        self._transport_bar.set_roll_audio_position_provider(
            lambda t_ms: self._preview_panel.roll_audio_display_position(t_ms)
        )
        self._transport_bar.playbackStateChanged.connect(
            self._preview_panel.set_playing
        )
        # 段音频走独立播放器，预览音量滑块要同步过去（新建/重建段沿用该值）。
        self._transport_bar.previewVolumeChanged.connect(
            self._preview_panel.set_roll_preview_volume
        )
        self._preview_panel.canvas.framePainted.connect(
            self._transport_bar.note_preview_frame_painted
        )

        # Preserve the existing optional unified-player runtime ownership.

        self._property_panel.styleChanged.connect(self._apply_style)
        self._property_panel.styleEditBoundary.connect(self._finish_style_edit)
        self._property_panel.undoRequested.connect(self._undo_edit)
        self._property_panel.redoRequested.connect(self._redo_edit)
        self._property_panel.projectSaveRequested.connect(self._save_project)
        self._property_panel.previewRefreshRequested.connect(self._preview_window.refresh_preview)
        self._property_panel.set_lit_bpm_source_provider(self._lit_bpm_source)
        self._property_panel.set_spectrum_styles(SpectrumStyles(self._settings_store))
        self._property_panel.set_player_styles(PlayerStyles(self._settings_store))
        self._property_panel.trackTimingChanged.connect(self._on_track_timing_changed)
        self._property_panel.set_visualizer_context_provider(self._visualizer_context)
        self._property_panel.set_title_providers(
            context_provider=self._title_context,
            blank_provider=self._new_title_entry_defaults,
            fades_provider=self._remembered_title_window_fades,
            templates=SettingsTitleTemplates(self._settings_store),
        )
        self._property_panel.titleSelected.connect(self._follow_selected_title)
        self._property_panel.titleRowRequested.connect(self._on_title_row_requested)
        self._property_panel.set_layout_source_provider(self._layout_editor_source)
        self._property_panel.set_layout_usage_provider(
            self._layout_usage_summary
        )
        self._property_panel.rolesChanged.connect(
            self._apply_project_role_names
        )
        self._property_panel.roleOrderChanged.connect(self._on_role_order_changed)
        self._property_panel.layoutOrderChanged.connect(self._on_layout_order_changed)
        self._property_panel.roleReferencesRemapped.connect(
            self._on_role_references_remapped
        )
        self._property_panel.presetSchemesChanged.connect(
            self._apply_style_presets
        )
        self._property_panel.presetOrderChanged.connect(self._apply_style_preset_order)
        self._property_panel.presetLibraryClosed.connect(self._flush_persisted_state_save)
        self._property_panel.presetLibraryOpening.connect(
            self._reload_style_presets_from_disk
        )
        self._property_panel.set_preset_group_suggestion_provider(
            self._suggested_preset_group
        )
        self._property_panel.set_effect_preset_library(
            SettingsEffectPresetLibrary(
                self._settings_store,
                get_settings_path().parent / EFFECT_PRESET_ASSET_DIRNAME,
            ),
            role_library=SettingsEffectPresetLibrary(
                self._settings_store,
                get_settings_path().parent / ROLE_EFFECT_PRESET_ASSET_DIRNAME,
                key=ROLE_EFFECT_PRESETS_SETTINGS_KEY,
            ),
        )
        self._property_panel.set_effect_override_counter(self._effect_override_counts)
        self._property_panel.lineEffectsEdited.connect(self._on_line_effects_edited)
        self._property_panel.defaultSchemeSaveRequested.connect(
            self._save_builtin_scheme_default
        )
        self._property_panel.defaultLayoutSaveRequested.connect(
            self._save_layout_default
        )
        self._property_panel.layoutLibraryRequested.connect(
            self._open_layout_library_dialog
        )
        self._property_panel.schemeSelectionChanged.connect(
            self._on_scheme_selection_changed
        )
        self._property_panel.layoutAssignAllRequested.connect(
            self._on_layout_assign_all
        )
        self._property_panel.layoutAutoAssignRequested.connect(
            self._on_layout_auto_assign
        )
        self._property_panel.layoutDeleted.connect(self._on_layout_deleted)
        self._property_panel.backgroundBrowseRequested.connect(
            self._on_panel_background_browse
        )
        self._property_panel.backgroundClearRequested.connect(
            self._on_panel_background_clear
        )
        self._property_panel.backgroundSolidColorChanged.connect(
            self._on_panel_solid_color
        )
        self._property_panel.backgroundMotionChanged.connect(self._on_panel_background_motion)
        self._property_panel.imagePlacementChanged.connect(self._on_panel_image_placement)
        self._property_panel.backgroundPreviewRequested.connect(self._preview_panel.set_background_source)
        self._property_panel.imageFitChanged.connect(
            self._on_panel_image_fit_changed
        )
        self._property_panel.audioBrowseRequested.connect(self._browse_audio)
        self._property_panel.audioClearRequested.connect(self._clear_audio)
        self._property_panel.audioVisualizerChanged.connect(self._on_panel_audio_visualizer_changed)
        self._property_panel.audioVisualizerRecolored.connect(self._on_audio_visualizer_recolored)
        self._property_panel.audioVisualizerCoverBrowseRequested.connect(self._browse_audio_visualizer_cover)
        self._roll_audition = RollAudition(self._transport_bar, self)
        self._property_panel.set_roll_context(self._roll_editor_context, self._roll_audition)
        self._property_panel.rollPreviewRequested.connect(self._preview_roll_transition)
        self._property_panel.rollDefaultsRequested.connect(self._open_roll_defaults)
        self._property_panel.rollSequenceFpsRequested.connect(self._edit_roll_sequence_fps)
        # Let the Fluent popup finish mouseReleaseEvent before the native file
        # dialog's nested event loop can delete its WA_DeleteOnClose list view.
        self._property_panel.rollBrowseRequested.connect(
            self._on_roll_browse, Qt.ConnectionType.QueuedConnection
        )
        self._property_panel.rollAudioBrowseRequested.connect(self._on_roll_audio_browse)
        self._property_panel.rollAudioClearRequested.connect(self._on_roll_audio_clear)
        self._property_panel.rollSolidColorDialogRequested.connect(
            self._on_roll_solid_color_dialog
        )
        self._property_panel.rollConfigChanged.connect(self._on_roll_config_changed)
        self._property_panel.screenSizeChanged.connect(
            self._on_panel_screen_size_changed
        )

        # Applying persisted selections can emit the same signals as a user
        # action, so retain the original project-loading guard.
        was_loading_project = self._loading_project
        self._loading_project = True
        try:
            self._property_panel.set_current_scheme_key(
                self._selected_scheme_key
            )
            self._selected_scheme_key = (
                self._property_panel.current_scheme_key()
            )
            self._sync_background_panel_state()
        finally:
            self._loading_project = was_loading_project

        self._video_settings_panel.pathDropped.connect(
            self._load_dropped_background
        )
        self._video_settings_panel.browseRequested.connect(
            self._browse_background_media
        )
        self._preview_splitter.splitterMoved.connect(
            self._on_preview_splitter_moved
        )
        self._tracks_view.seekRequested.connect(self._transport_bar.set_time)
        self._tracks_view.lineSelected.connect(self._on_timeline_line_selected)
        self._tracks_view.displayWindowEdited.connect(
            self._on_display_window_edited
        )
        self._tracks_view.wipeReverseEdited.connect(
            self._on_wipe_reverse_edited
        )
        self._tracks_view.volumeHostEdited.connect(
            self._on_volume_host_edited
        )
        self._tracks_view.volumeDurationEdited.connect(
            self._on_volume_duration_edited
        )
        self._tracks_view.litHostEdited.connect(
            self._on_lit_host_edited
        )
        self._transport_bar.timeChanged.connect(self._tracks_view.set_time)
        self._transport_bar.timeChanged.connect(self._lyrics_panel.set_time)
        return page
    def _init_shortcuts(self) -> None:
        # 空格键播放 / 暂停（窗口范围内有效，避免误伤未来的文本输入）
        self._space_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        self._space_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._space_shortcut.activated.connect(self._toggle_playback_from_shortcut)
        self._refresh_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F5), self)
        self._refresh_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._refresh_shortcut.setAutoRepeat(False)
        self._refresh_shortcut.activated.connect(self._preview_window.refresh_preview)
        self._sync_playback_shortcut_scope()

        # 项目文件快捷键。作用域限制在本模块内（WidgetWithChildrenShortcut），
        # 嵌入工作台时不会和宿主的全局快捷键打架。
        self._project_shortcuts = []
        for seq, handler in (
            (QKeySequence.StandardKey.New, self._new_project),
            (QKeySequence.StandardKey.Open, self._open_project),
            (QKeySequence.StandardKey.Save, self._save_project),
            (QKeySequence.StandardKey.SaveAs, self._save_project_as),
            # 撤销/重做：样式（字体/布局等）与字幕轨道编辑（Ctrl+Z / Ctrl+Y；
            # 另补 Ctrl+Shift+Z，StandardKey.Redo 在 Windows 上只映射 Ctrl+Y）
            (QKeySequence.StandardKey.Undo, self._undo_edit),
            (QKeySequence.StandardKey.Redo, self._redo_edit),
            ("Ctrl+Shift+Z", self._redo_edit),
        ):
            shortcut = QShortcut(QKeySequence(seq), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(handler)
            self._project_shortcuts.append(shortcut)

    def _make_export_tab(self) -> QWidget:
        self._note_retired_skia_preference()
        # Skia is the only renderer: the GPU toggles pick Skia GPU or Skia
        # Raster on every platform.
        page = ExportWorkspaceView(
            parent=self._stack,
            fps_options=SCREEN_FPS_OPTIONS,
            gpu_preview_checked=gpu_preview_enabled(),
        )
        page.locationSettingsRequested.connect(
            self._open_export_location_settings
        )
        page.directoryEditingFinished.connect(
            self._on_export_directory_edited
        )
        page.browseRequested.connect(self._browse_export_output)
        page.encoderChanged.connect(self._update_export_encoder_controls)
        page.codecChanged.connect(self._update_export_encoder_controls)
        page.codecChanged.connect(self._refresh_export_format_label)
        page.formatChanged.connect(self._on_export_format_changed)
        page.startRequested.connect(self._start_render_export)
        page.clipRequested.connect(self._open_export_clip_dialog)
        page.benchmarkRequested.connect(self._start_worker_benchmark)
        page.stopRequested.connect(self._stop_render_export)

        controls = page.controls
        # Compatibility aliases keep the surrounding coordinator stable while
        # the view becomes the unique owner of widget construction.
        self._export_controls = controls
        self._export_theme_labels = controls.theme_labels
        self._export_settings_col = controls.settings_col
        self._export_location_settings_button = controls.location_settings_button
        self._export_dir_edit = controls.directory_edit
        current_project_folder().changed.connect(self._sync_export_directory)
        self._export_browse_button = controls.browse_button
        self._export_name_edit = controls.name_edit
        self._export_format_combo = controls.format_combo
        self._export_name_suffix_label = controls.name_suffix_label
        self._export_width_spin = controls.width_spin
        self._export_height_spin = controls.height_spin
        self._export_fps_combo = controls.fps_combo
        self._export_encoder_combo = controls.encoder_combo
        self._export_codec_combo = controls.codec_combo
        self._export_preset_combo = controls.preset_combo
        self._export_crf_spin = controls.crf_spin
        self._export_bitrate_spin = controls.bitrate_spin
        self._export_parallelism_spin = controls.encoding_parallelism_spin
        self._gpu_preview_check = controls.gpu_preview_check
        self._gpu_export_check = controls.gpu_export_check
        self._rgb_composite_check = controls.rgb_composite_check
        self._low_priority_export_check = controls.low_priority_check
        self._export_monitor_card = controls.monitor_card
        self._export_monitor_layout = controls.monitor_layout
        self._export_eta_label = controls.eta_label
        self._export_monitor_header = controls.monitor_header
        self._export_monitor_view = controls.monitor_view
        self._export_monitor_frame = controls.monitor_frame
        # Do not resize the card while its parent layout is placing children.
        controls.monitor_frame.widthChanged.connect(
            lambda: self._sync_export_monitor_card_size(
                self._export_width_spin.value(), self._export_height_spin.value()
            ),
            Qt.ConnectionType.QueuedConnection,
        )
        self._export_format_label = controls.format_label
        self._export_progress = controls.progress
        self._export_status_label = controls.status_label
        self._export_start_button = controls.start_button
        self._export_clip_button = controls.clip_button
        self._export_benchmark_button = controls.benchmark_button
        self._export_stop_button = controls.stop_button
        self._export_auto_name = ""
        # 本次导出实际使用的输出格式；完成弹窗据此决定是否提供「进入下一步」。
        self._export_active_output_format = OUTPUT_FORMAT_MP4

        # Keep export runtime ownership and visibility semantics unchanged.
        self._export_preview_timer = QTimer(self)
        self._export_preview_timer.setInterval(500)
        self._export_preview_timer.timeout.connect(self._poll_export_preview)
        self._export_preview_guard = UiActivityGuard(self)
        self._export_preview_activity = self._export_preview_guard.manage(
            self._export_preview_timer, on_resume=self._poll_export_preview
        )
        self._export_preview_guard.on_visibility(self._flush_pending_export_progress)
        self._export_pending_progress: Optional[tuple[int, int]] = None
        self._export_pending_log: Optional[str] = None
        self._export_preview_dir: Optional[Path] = None
        self._export_preview_file: Optional[Path] = None
        self._export_preview_mtime_ns = 0
        self._export_started_monotonic = 0.0

        self._export_encoder_hint_label = controls.encoder_hint_label
        # Trial encodes wait until startup has settled; see _start_encoder_probes.
        self._encoder_probes_started = False
        self._encoder_probe_running = False
        self._encoder_probes_tried: set[tuple[str, str, str, str]] = set()
        QTimer.singleShot(_ENCODER_PROBE_DELAY_MS, self._start_encoder_probes)
        self._update_export_encoder_controls()
        return page

    def _update_export_encoder_controls(self) -> None:
        mode = str(self._export_encoder_combo.currentData() or ENCODER_CPU)
        selected = normalize_encoder_mode(mode)
        ffmpeg_path: Optional[str] = None
        if selected == ENCODER_AUTO or probe_kind(selected) is not None:
            try:
                ffmpeg_path = find_tool("ffmpeg.exe", self._resolve_ffmpeg_dir())
                if self._export_format_value() == OUTPUT_FORMAT_MP4:
                    # Selecting a compatible copy can leave this codec's result
                    # unknown even though the primary's old-driver answer is cached.
                    # Let the existing background probe finish that exact codec.
                    if selected in (ENCODER_AUTO, ENCODER_NVENC):
                        primary = probe_encoder_mode(ffmpeg_path, ENCODER_NVENC, self._export_codec_value(), run=False)
                        if primary is not None and primary.status == encoder_probe.STATUS_DRIVER_TOO_OLD:
                            self._request_encoder_probe(ffmpeg_path, self._export_codec_value(), selected)
                    ffmpeg_path = ffmpeg_path_for_encoder(
                        ffmpeg_path, selected, self._export_codec_value(),
                        nvenc_ffmpeg_dir=self._resolve_nvenc_ffmpeg_dir(), run=False,
                    )
                if selected == ENCODER_AUTO:
                    mode = resolve_encoder_mode(ffmpeg_path, selected, self._export_codec_value())
            except ProcessingError as exc:
                if selected == ENCODER_AUTO:
                    from krok_helper.media_tools import report_missing_tool

                    report_missing_tool(exc)
                    mode = ENCODER_CPU
                ffmpeg_path = None
        self._sync_encoder_hint(selected, ffmpeg_path)
        sync_export_quality_controls(self._export_controls, mode)
        if self._export_format_value() != OUTPUT_FORMAT_MP4:
            self._export_parallelism_spin.setEnabled(False)
        sync_export_preset_enabled(
            self._export_encoder_combo,
            self._export_preset_combo,
        )
        if self._export_format_value() != OUTPUT_FORMAT_MP4:
            self._export_preset_combo.setEnabled(False)

    def _sync_encoder_hint(self, selected: str, ffmpeg_path: Optional[str]) -> None:
        """Explain, under the encoder, why a hardware encoder cannot run here.

        Uses only cached trial-encode results; an unknown answer starts a
        background trial encode and the hint follows when it finishes.
        """
        label = getattr(self, "_export_encoder_hint_label", None)
        if label is None:
            return
        lines: Optional[tuple[LocalizedText, LocalizedText]] = None
        codec = self._export_codec_value()
        if ffmpeg_path is not None and self._export_format_value() == OUTPUT_FORMAT_MP4:
            if selected == ENCODER_AUTO:
                probes, complete = auto_encoder_probes(ffmpeg_path, codec, run=False)
                if not complete:
                    self._request_encoder_probe(ffmpeg_path, codec, selected)
                # GPU detection also waits for startup to settle.
                reminder = (
                    unused_gpu_reminder(ffmpeg_path, codec)
                    if getattr(self, "_encoder_probes_started", False) else None
                )
                if reminder is not None:
                    # A GPU in this machine goes unused: name it and say why.
                    head, reason = reminder.messages
                    lines = (
                        LocalizedText("RenderWorkflow", head[0], **head[1]),
                        LocalizedText("RenderWorkflow", reason[0], **reason[1]),
                    )
                else:
                    # Auto quietly moves past encoders whose GPU is not in this machine.
                    for mode, probe in probes:
                        problem = encoder_probe.encoder_problem(probe, codec)
                        if problem is not None and probe.status != encoder_probe.STATUS_NO_DEVICE:
                            lines = (
                                LocalizedText("RenderWorkflow", problem[0], **problem[1]),
                                LocalizedText(
                                    "RenderWorkflow", "自动硬编会跳过 {encoder}。",
                                    encoder=encoder_probe.KIND_LABELS[probe_kind(mode)],
                                ),
                            )
                            break
            elif probe_kind(selected) is not None:
                probe = probe_encoder_mode(ffmpeg_path, selected, codec, run=False)
                if probe is None:
                    self._request_encoder_probe(ffmpeg_path, codec, selected)
                problem = encoder_probe.encoder_problem(probe, codec)
                if problem is not None:
                    lines = (
                        LocalizedText("RenderWorkflow", problem[0], **problem[1]),
                        LocalizedText(
                            "RenderWorkflow", "选 {encoder} 导出时会自动改用 CPU 编码。",
                            encoder=encoder_probe.KIND_LABELS[probe_kind(selected)],
                        ),
                    )
        if lines is None:
            label.hide()
            return
        bind_text(label.setText, "RenderWorkflow", "{problem}\n{action}", problem=lines[0], action=lines[1])
        label.show()

    def _start_encoder_probes(self) -> None:
        self._encoder_probes_started = True
        # GPU detection (DXGI, 10-20 ms once) puts the main GPU's encoder
        # first in auto's order, so it waits until startup has settled.
        encoder_probe.present_gpus()
        self._update_export_encoder_controls()

    def _request_encoder_probe(self, ffmpeg_path: str, codec: str, selected: str) -> None:
        """Run the trial encodes ``selected`` needs once, off the GUI thread."""
        nvenc_ffmpeg_dir = self._resolve_nvenc_ffmpeg_dir()
        attempt = (ffmpeg_path, codec, selected, str(nvenc_ffmpeg_dir or ""))
        if (
            not encoder_probe.PROBES_ENABLED
            or not self._encoder_probes_started
            or self._encoder_probe_running
            or attempt in self._encoder_probes_tried
        ):
            return
        self._encoder_probes_tried.add(attempt)
        self._encoder_probe_running = True

        def run() -> None:
            try:
                selected_path = ffmpeg_path_for_encoder(
                    ffmpeg_path, selected, codec, nvenc_ffmpeg_dir=nvenc_ffmpeg_dir, run=True,
                )
                if selected == ENCODER_AUTO:
                    auto_encoder_probes(selected_path, codec, run=True)
                else:
                    probe_encoder_mode(selected_path, selected, codec, run=True)
            except Exception:
                logging.getLogger(__name__).debug("硬件编码器试编码失败", exc_info=True)
            finally:
                try:
                    self._encoderProbeFinished.emit()
                except RuntimeError:
                    pass  # The window was destroyed while FFmpeg ran.

        threading.Thread(target=run, name="nvenc-probe", daemon=True).start()

    def _on_encoder_probe_finished(self) -> None:
        self._encoder_probe_running = False
        self._update_export_encoder_controls()

    def _export_format_value(self) -> str:
        return str(self._export_format_combo.currentData() or OUTPUT_FORMAT_MP4)

    def _on_export_format_changed(self) -> None:
        output_format = self._export_format_value()
        self._export_name_suffix_label.setText(
            EXPORT_FORMAT_SUFFIX_LABELS.get(output_format, ".mp4")
        )
        # 非 MP4 输出由 ffmpeg 内置的 png / qtrle 编码器承担，
        # 编码器/编码/preset/CRF 不参与；渲染进程与 GPU 开关仍然有效。
        uses_encoder_options = output_format == OUTPUT_FORMAT_MP4
        self._export_encoder_combo.setEnabled(uses_encoder_options)
        self._export_codec_combo.setEnabled(uses_encoder_options)
        self._export_preset_combo.setEnabled(uses_encoder_options)
        self._export_crf_spin.setEnabled(uses_encoder_options)
        self._export_bitrate_spin.setEnabled(uses_encoder_options)
        self._update_export_encoder_controls()
        self._refresh_export_format_label()

    # ------------------------------------------------------------------ browse fallback

    def _initial_file_dialog_directory(self, current: Optional[Path] = None) -> str:
        if current is not None:
            return str(current.parent)
        folder = current_project_folder().active_dir()
        if folder is not None:
            return str(folder)
        if self._project_path is not None or self._background_source is not None:
            return ""
        remembered = self._last_initial_file_directory
        return nearest_existing_directory(remembered) if remembered else ""

    def _remember_initial_file_directory(self, path: Path) -> None:
        directory = str(path.parent)
        if directory != self._last_initial_file_directory:
            self._last_initial_file_directory = directory
            self._schedule_persisted_state_save()

    def _browse_subtitle(self) -> None:
        start_dir = self._initial_file_dialog_directory(self._subtitle_path)
        path_str, _ = QFileDialog.getOpenFileName(
            self, render_text("选择 SUG、LRC 等字幕文件"), start_dir, file_filter(SUBTITLE_FILTER)
        )
        if path_str:
            self._remember_initial_file_directory(Path(path_str))
            self.load_subtitle_source(Path(path_str))

    def _browse_video(self) -> None:
        start_dir = self._initial_file_dialog_directory(self._video_path)
        path_str, _ = QFileDialog.getOpenFileName(
            self, render_text("选择背景视频"), start_dir, file_filter(VIDEO_FILTER)
        )
        if path_str:
            self._remember_initial_file_directory(Path(path_str))
            self.load_video(Path(path_str))

    def _browse_background_media(self) -> None:
        current = (
            Path(self._background_source.path)
            if self._background_source is not None and self._background_source.path
            else self._video_path
        )
        start_dir = self._initial_file_dialog_directory(current)
        path_str, _ = QFileDialog.getOpenFileName(
            self, render_text("选择背景视频、图片或 GIF"), start_dir, file_filter(BACKGROUND_MEDIA_FILTER)
        )
        if path_str:
            self._remember_initial_file_directory(Path(path_str))
            self._load_dropped_background(Path(path_str))

    def _load_dropped_background(self, path: Path) -> None:
        suffix = path.suffix.lower()
        if suffix == PROJECT_FILE_SUFFIX:
            self._open_project_path(path)
            return
        if suffix == N3_PROJECT_FILE_SUFFIX:
            self._import_n3_project_path(path)
            return
        if suffix in IMAGE_EXTENSIONS:
            self.load_background_image(path)
        else:
            self.load_video(path)

    def _load_dropped_subtitle(self, path: Path) -> None:
        suffix = path.suffix.lower()
        if suffix == PROJECT_FILE_SUFFIX:
            self._open_project_path(path)
            return
        if suffix == N3_PROJECT_FILE_SUFFIX:
            self._import_n3_project_path(path)
            return
        # 拖入 = 替换当前选中的那一轨，与「替换」按钮同一条路径。选中「标题」时
        # 没有可替换的歌词文件，回落到主字幕（也是空态首次载入走的那条）。
        if self._timing_track is not None and not self._title_source_active:
            self._replace_source_file(self._active_source_index, path)
            return
        self.load_subtitle_source(path)

    def _on_panel_background_browse(self, kind: str) -> None:
        """「背景/音频」卡片点击 → 打开对应素材选择（与旧空态按钮同一组）。"""
        handlers = {
            "video": self._browse_video,
            "image": self._browse_background_image,
            "image_sequence": self._browse_background_sequence,
            "solid": self._choose_solid_background,
        }
        handler = handlers.get(kind)
        if handler is not None:
            handler()

    def _on_panel_background_clear(self) -> None:
        self._set_non_video_background(BackgroundSource(), keep_motion=False)

    def _on_panel_background_motion(self, motion: BackgroundMotion) -> None:
        source = self._background_source or BackgroundSource()
        updated = source.with_motion(motion)
        if updated == source:
            return
        if self._background_source is None:
            self._set_non_video_background(updated)
            return
        self._apply_background_options(updated)
        self._refresh_audio_visualizer()

    def _on_panel_solid_color(self, color: str) -> None:
        """「背景/音频」纯色 ColorButton 的色值输入 / 取色 / 选色结果。"""
        qcolor = QColor(color)
        if qcolor.isValid():
            self.set_solid_background(qcolor.name())

    def _on_panel_image_fit_changed(self, fit: str) -> None:
        """只改图片类背景的适配方式，预览即时生效。"""
        source = self._background_source
        if source is None or source.kind not in {"image", "image_sequence"}:
            return
        if fit not in {"cover", "contain"} or source.image_fit == fit:
            return
        self._apply_background_options(replace(source, image_fit=fit))

    def _on_panel_image_placement(self, placement: ImagePlacement) -> None:
        source = self._background_source
        if source and source.kind in {"image", "image_sequence"} and source.image_placement != placement:
            self._apply_background_options(replace(source, image_placement=placement))

    def _apply_background_options(self, updated: BackgroundSource) -> None:
        self._background_source = updated
        self._preview_panel.set_background_source(updated)
        self._property_panel.set_background_state(updated)
        self._follow_visualizer_background()
        self._mark_project_dirty()

    # ------------------------------------------------------------------ 前黑/后黑

    def _roll_editor_context(self):
        from .properties.pages.rolls import RollContext

        starts = []
        for track in self._all_tracks():
            first = min((line.chars[0].start_ms for line in track.lines
                         if line.chars and not line.is_blank), default=None)
            if first is not None:
                starts.append(first + style_for_track(self._style, track).timing_offset_ms)
        first = min(starts, default=None)
        plan = self._current_roll_plan()
        at_risk = sum(
            (title.show_mode in ("head", "head_tail") and title.head_offset_ms < plan.pre_ms)
            or (title.show_mode == "custom" and any(
                window.begin_ms < plan.pre_ms for window in title.custom_windows
            ))
            for title in self._style.title_overlays
        ) if plan.has_pre else 0
        return RollContext(
            plan, self._background_source or BackgroundSource(),
            self._resolve_ffmpeg_dir(), first, bool(self._undo_stack), bool(self._redo_stack),
            at_risk,
        )

    def _preview_roll_transition(self, segment: str, edge: str) -> None:
        if self._roll_audition.key == (segment, edge):
            self._roll_audition.stop()
            return
        if not self._preview_window_context_allowed():
            return
        self._flush_preview_style()
        self._refresh_transport_duration()
        self._show_preview_window()
        self._roll_audition.start(self._current_roll_plan(), segment, edge)

    def _current_roll_plan(self):
        """按当前工程状态推导前黑/后黑展示时间线（预览/导出/时长共用）。"""

        track_end = max(
            (track_duration_ms(track) for track in self._all_tracks()), default=0
        )
        background = self._background_source or BackgroundSource()
        video_end = None
        if background.kind == "video" and self._video_info is not None:
            if self._video_info.duration > 0:
                video_end = int(round(self._video_info.duration * 1000))
        audio_end = None
        if self._audio_info is not None and self._audio_info.duration > 0:
            audio_end = int(round(self._audio_info.duration * 1000))
        return build_roll_timeline(
            self._pre_roll,
            self._post_roll,
            track_end_ms=track_end,
            main_media_end_ms=video_end,
            main_audio_end_ms=audio_end,
            background_kind=background.kind,
        )

    def _export_includes_audio(self) -> bool:
        """导出是否带音轨：主音频存在，或任一前黑/后黑段能提供音频。"""
        if self._audio_info is not None and self._audio_info.audio_streams > 0:
            return True
        return any(
            config is not None and roll_segment_has_audio(config)
            for config in (self._pre_roll, self._post_roll)
        )

    def _refresh_roll_state(self) -> None:
        """开关/修改前黑后黑后的联动刷新：重算在后台线程（异步任务）。

        展示时间线推导与轨道块重建是 O(全轴行数×字符) 的纯计算，放到
        worker 线程执行；开关/输入回调立即返回，GUI 线程只在结果回到时
        做控件赋值级别的应用。连点/连改时按代数丢弃过期结果。
        """
        if not hasattr(self, "_preview_panel"):
            return
        self._roll_refresh_generation += 1
        generation = self._roll_refresh_generation
        named_tracks, tracks_style = self._tracks_view.snapshot_lane_inputs()
        background = self._background_source or BackgroundSource()
        video_end = None
        if background.kind == "video" and self._video_info is not None:
            if self._video_info.duration > 0:
                video_end = int(round(self._video_info.duration * 1000))
        audio_end = None
        if self._audio_info is not None and self._audio_info.duration > 0:
            audio_end = int(round(self._audio_info.duration * 1000))
        thread = QThread(self)
        worker = _RollRefreshWorker(
            generation,
            pre=self._pre_roll,
            post=self._post_roll,
            named_tracks=named_tracks,
            tracks_style=tracks_style,
            main_media_end_ms=video_end,
            main_audio_end_ms=audio_end,
            background_kind=background.kind,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_roll_refresh_done)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(lambda task=thread: self._forget_roll_refresh_task(task))
        thread.finished.connect(thread.deleteLater)
        worker.done.connect(thread.quit)
        thread.start()
        # 成对持有引用：QObject 无父且丢掉 Python 引用会被 PyQt 回收，
        # worker 会在运行中被析构（_MediaProbeWorker 模式同理显式持有）。
        # 先 start 再登记并清理已结束的旧任务（start 前查 isRunning 会把
        # 刚登记的新任务误当已结束清掉）。
        self._roll_refresh_tasks.append((thread, worker))

    def _forget_roll_refresh_task(self, thread) -> None:
        self._roll_refresh_tasks = [
            pair for pair in self._roll_refresh_tasks if pair[0] is not thread
        ]

    def _on_roll_refresh_done(self, result: object) -> None:
        """后台重算结果回到 GUI 线程：应用时间线/轨道块/时长/面板回填。"""
        generation = int(getattr(result, "generation", -1))
        if generation != self._roll_refresh_generation:
            return  # 已有更新的请求，丢弃过期结果
        plan = getattr(result, "plan", None)
        lanes = getattr(result, "lanes", None)
        if plan is None or plan != self._current_roll_plan():
            # worker 侧计算失败（极端并发）→ 同步回退，保证状态一定落地。
            self._apply_roll_state_now()
            return
        active = plan if plan.active else None
        self._preview_panel.set_roll_plan(active)
        self._transport_bar.set_roll_plan(active)
        # 轨道视图按成片 display 坐标显示：直接安装后台算好的块。
        self._tracks_view.set_timing_display_offset(plan.lyric_shift_ms, lanes=lanes)
        self._refresh_transport_duration()
        self._roll_audition.refresh(plan)

    def _apply_roll_state_now(self) -> None:
        """同步应用联动状态（worker 失败的回退路径；语义与异步应用一致）。"""
        plan = self._current_roll_plan()
        active = plan if plan.active else None
        self._preview_panel.set_roll_plan(active)
        self._transport_bar.set_roll_plan(active)
        # 轨道视图按成片 display 坐标显示（块/把手/余量输入自动换算回源）。
        self._tracks_view.set_timing_display_offset(plan.lyric_shift_ms)
        self._refresh_transport_duration()
        self._property_panel.set_rolls_state(self._pre_roll, self._post_roll)
        self._roll_audition.refresh(plan)

    def _commit_roll_config(self, segment: str, updated: RollSegmentConfig) -> None:
        """整份段配置落地：与逐字段编辑同一语义（含前黑标题平移与时长联动）。"""

        previous = self._pre_roll if segment == "pre" else self._post_roll
        config = self._roll_config_for(segment)
        if updated == config:
            return
        before = after = None
        if segment == "pre":
            old_ms = effective_roll_ms(config)
            new_ms = effective_roll_ms(updated)
            delta = new_ms - old_ms
            if delta != 0:
                shifted, clamped = shift_style_title_overlays(self._style, delta)
                if shifted is not self._style:
                    before = deepcopy(self._style.title_overlays)
                    after = deepcopy(shifted.title_overlays)
                if clamped > 0:
                    InfoBar.warning(
                        title=render_text("前黑时长已变化"),
                        content=(
                            render_text("{clamped} 个标题的显示时间随前黑平移时落入负值，已自动钳回到 0。", clamped=clamped)
                        ),
                        parent=self,
                        position=InfoBarPosition.BOTTOM_RIGHT,
                        duration=5000,
                    )
        self._undo_stack.append(("roll", segment, (previous, before), (updated, after)))
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._install_roll(segment, updated, after)

    def _install_roll(self, segment, config, titles) -> None:
        if segment == "pre":
            self._pre_roll = config
        else:
            self._post_roll = config
        if titles is not None:
            # The shift may clamp a window at zero. Restore the exact snapshot,
            # never a reverse delta or a second, independent style undo step.
            restoring = self._in_history_restore
            self._in_history_restore = True
            try:
                self._apply_style(replace(self._style, title_overlays=deepcopy(titles)))
            finally:
                self._in_history_restore = restoring
        self._property_panel.set_rolls_state(self._pre_roll, self._post_roll)
        self._refresh_roll_state()
        self._mark_project_dirty()

    def _cancel_roll_load(self, segment: str) -> None:
        self._roll_media_generations.pop(segment, None)
        self._roll_media_metadata_generations.pop(segment, None)
        tooltip = self._roll_media_tooltips.pop(segment, None)
        if tooltip is not None:
            tooltip.close()
            tooltip.deleteLater()

    def _restore_roll(self, segment, config, titles) -> bool:
        self._cancel_roll_load(segment)
        self._install_roll(segment, config, titles)
        return True

    def _on_roll_config_changed(self, segment: str, changes: dict) -> None:
        """前黑/后黑参数变化（属性页逐字段信号）。"""

        config = self._roll_config_for(segment)
        source = config.source
        fields = {
            key: value
            for key, value in changes.items()
            if key not in {"source_kind", "solid_color"}
        }
        if "source_kind" in changes:
            kind = str(changes["source_kind"])
            # File-backed kinds are committed only after a successful probe.
            if kind == "solid":
                self._cancel_roll_load(segment)
                source = BackgroundSource(kind="solid", color=source.color)
                fields.update(source_duration_ms=0, source_width=0, source_height=0,
                              source_has_audio=False, source_interlaced=False)
        if "solid_color" in changes:
            source = replace(source, color=str(changes["solid_color"]))
        self._commit_roll_config(segment, replace(config, source=source, **fields).normalized())

    def _roll_config_for(self, segment: str) -> RollSegmentConfig:
        existing = self._pre_roll if segment == "pre" else self._post_roll
        return existing or roll_config_with_defaults(self._roll_defaults)

    def _edit_roll_sequence_fps(self, segment: str) -> None:
        source = self._roll_config_for(segment).source
        first = background_sequence_frame_path(source, 0)
        if first is None:
            return
        fps, ok = fluent_get_fps(
            self,
            render_text("{label}图片序列帧率", label=render_text("前黑" if segment == "pre" else "后黑")),
            render_text("源帧率（每秒图片数），可输小数或分数：0.5 = 每张 2 秒，1/30 = 每张 30 秒"),
            value=normalize_sequence_fps(source.source_fps),
        )
        if ok and fps != source.source_fps:
            self._start_roll_media_load(segment, "image_sequence", first, source_fps=fps)

    def _on_roll_browse(self, segment: str, kind: str) -> None:
        if self._closing_window:
            return
        label = render_text("前黑") if segment == "pre" else render_text("后黑")
        current = self._roll_config_for(segment)
        start_dir = current_project_folder().dialog_start_dir(current.source.path or None)
        sequence_fps = None
        if kind == "video":
            path_str, _ = QFileDialog.getOpenFileName(
                self, render_text("选择{label}视频", label=label), start_dir, file_filter(VIDEO_FILTER)
            )
        elif kind == "image_sequence":
            path_str, _ = QFileDialog.getOpenFileName(
                self, render_text("选择{label}图片序列首帧", label=label), start_dir, file_filter(IMAGE_FILTER)
            )
            if not path_str:
                return
            # 与主背景同款筛选式帧率弹窗：默认带回当前段已设帧率，否则工程帧率。
            sequence_fps, ok = fluent_get_fps(
                self,
                render_text("{label}图片序列帧率", label=label),
                render_text("源帧率（每秒图片数），可输小数或分数：0.5 = 每张 2 秒，1/30 = 每张 30 秒"),
                value=(
                    normalize_sequence_fps(current.source.source_fps)
                    if current.source.kind == "image_sequence"
                    and current.source.source_fps
                    else normalize_sequence_fps(self._export_fps_value())
                ),
            )
            if not ok:
                return
        elif kind == "image":
            path_str, _ = QFileDialog.getOpenFileName(
                self, render_text("选择{label}一图流图片", label=label), start_dir, file_filter(IMAGE_FILTER)
            )
        else:
            return
        if not path_str:
            return
        self._start_roll_media_load(
            segment, kind, Path(path_str), source_fps=sequence_fps
        )

    def _start_roll_media_load(
        self, segment: str, kind: str, path: Path, *, source_fps: int | float | None = None
    ) -> None:
        """在后台线程读取素材（ffprobe/首帧/帧数）并准备普通预览源。"""

        try:
            ffprobe_path = self._resolve_ffprobe_path()
        except ProcessingError as exc:
            fluent_error(self, render_text("无法加载素材"), localized_processing_message(exc))
            if kind == "video":
                return
            # Still images and numbered sequences do not require ffprobe.
            ffprobe_path = ""

        self._roll_media_load_generation += 1
        generation = self._roll_media_load_generation
        self._roll_media_generations[segment] = generation
        self._roll_media_metadata_generations.pop(segment, None)
        self._roll_media_metadata_generation = 0
        previous = self._roll_media_tooltips.pop(segment, None)
        if previous is not None:
            previous.close()
            previous.deleteLater()
        from qfluentwidgets import ProgressBar, IndeterminateProgressBar
        tooltip = RenderProgressTip(
            render_text("正在加载前黑素材" if segment == "pre" else "正在加载后黑素材"),
            render_text("读取素材信息…"), self,
        )
        tooltip.setFixedSize(max(tooltip.width(), 320), 72)
        tooltip.closeButton.move(tooltip.width() - 24, 19)
        tooltip.progressBar = ProgressBar(tooltip)
        tooltip.progressBar.setGeometry(12, 55, tooltip.width() - 24, 5)
        tooltip.progressBar.setRange(0, 100)
        tooltip.progressBar.hide()
        tooltip.busyBar = IndeterminateProgressBar(tooltip)
        tooltip.busyBar.setGeometry(12, 55, tooltip.width() - 24, 5)
        tooltip.busyBar.start()
        tooltip.move(tooltip.getSuitablePos())
        tooltip.show()
        # Match the label contrast even when the host styles the tooltip with
        # the accent background (the default progress accent would disappear).
        foreground = tooltip.contentLabel.palette().color(tooltip.contentLabel.foregroundRole())
        tooltip.progressBar.setCustomBarColor(foreground, foreground)
        tooltip.busyBar.setCustomBarColor(foreground, foreground)
        tooltip.raise_()
        self._roll_media_tooltips[segment] = tooltip

        thread = QThread(self)
        worker = _RollMediaLoadWorker(
            generation,
            segment,
            kind,
            path,
            ffprobe_path=ffprobe_path,
            preview_fps=self._export_fps_value(),
            preview_quality=self._transport_bar.preview_quality(),
            sequence_fps=source_fps,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.stageChanged.connect(
            lambda text, seg=segment, gen=generation: self._on_roll_media_stage(gen, seg, text)
        )
        worker.progressChanged.connect(self._on_roll_media_progress)
        worker.metadataReady.connect(self._on_roll_media_metadata)
        worker.done.connect(self._on_roll_media_loaded)
        thread.finished.connect(
            lambda task=thread: self._forget_roll_media_load_task(task)
        )
        thread.start()
        self._roll_media_load_tasks.append((thread, worker))

    def _on_roll_media_stage(self, generation: int, segment: str, text: str) -> None:
        if generation != self._roll_media_generations.get(segment):
            return
        tooltip = self._roll_media_tooltips.get(segment)
        if tooltip is not None:
            tooltip.setContent(LocalizedText("RenderWorkflow", text))

    def _on_roll_media_progress(self, generation: int, segment: str, percent: int) -> None:
        if generation != self._roll_media_generations.get(segment):
            return
        tooltip = self._roll_media_tooltips.get(segment)
        if tooltip is not None:
            tooltip.busyBar.stop()
            tooltip.busyBar.hide()
            tooltip.progressBar.show()
            tooltip.progressBar.setRange(0, 100)
            tooltip.progressBar.setValue(percent)
            tooltip.setContent(render_text("正在准备预览… {percent}%", percent=percent))

    def _forget_roll_media_load_task(self, thread) -> None:
        self._roll_media_load_tasks = [
            pair for pair in self._roll_media_load_tasks if pair[0] is not thread
        ]

    def _on_roll_media_metadata(self, result: object) -> None:
        """元数据先回面板/时间映射；预览源准备仍在后台继续。"""

        generation = int(getattr(result, "generation", -1))
        segment = str(getattr(result, "segment", ""))
        if generation != self._roll_media_generations.get(segment):
            return
        if generation == self._roll_media_metadata_generations.get(segment):
            return
        source = getattr(result, "source", None)
        if source is None:
            return
        preview_frame = getattr(result, "preview_frame", None)
        preview_frame_path = getattr(result, "preview_frame_path", None)
        if preview_frame is not None and preview_frame_path is not None:
            remember_roll_preview_frame(preview_frame_path, preview_frame)
        self._apply_roll_source(
            segment,
            source,
            source_duration_ms=int(getattr(result, "source_duration_ms", 0) or 0),
            source_has_audio=bool(getattr(result, "source_has_audio", False)),
            source_interlaced=bool(getattr(result, "source_interlaced", False)),
            source_width=int(getattr(result, "source_width", 0) or 0),
            source_height=int(getattr(result, "source_height", 0) or 0),
        )
        self._roll_media_metadata_generation = generation
        self._roll_media_metadata_generations[segment] = generation

    def _on_roll_media_loaded(self, result: object) -> None:
        """后台素材读取结果回到 GUI：应用源参数，提示改由面板回填。"""

        segment = str(getattr(result, "segment", ""))
        if getattr(result, "generation", -1) != self._roll_media_generations.get(segment):
            return  # 已有更新的素材选择，丢弃过期结果
        error = str(getattr(result, "error", "") or "")
        tooltip = self._roll_media_tooltips.pop(segment, None)
        if tooltip is not None:
            tooltip.busyBar.stop()
            tooltip.busyBar.hide()
            tooltip.progressBar.show()
            tooltip.progressBar.setRange(0, 100)
            tooltip.progressBar.setValue(100 if not error else 0)
            tooltip.setContent(render_text("加载失败") if error else render_text("预览素材已就绪"))
            tooltip.setState(True)
        if error:
            label = render_text("前黑") if segment == "pre" else render_text("后黑")
            fluent_warning(self, render_text("加载{label}素材失败", label=label), error)
            return
        source = getattr(result, "source", None)
        if source is None:
            return
        generation = int(getattr(result, "generation", -1))
        if generation != self._roll_media_metadata_generations.get(segment):
            self._apply_roll_source(
                segment,
                source,
                source_duration_ms=int(getattr(result, "source_duration_ms", 0) or 0),
                source_has_audio=bool(getattr(result, "source_has_audio", False)),
                source_interlaced=bool(getattr(result, "source_interlaced", False)),
                source_width=int(getattr(result, "source_width", 0) or 0),
                source_height=int(getattr(result, "source_height", 0) or 0),
            )
            self._roll_media_metadata_generation = generation
        self._roll_media_metadata_generations[segment] = generation

    def _apply_roll_source(
        self,
        segment: str,
        source: BackgroundSource,
        *,
        source_duration_ms: int,
        source_has_audio: bool,
        source_interlaced: bool = False,
        source_width: int,
        source_height: int,
    ) -> None:
        """选择新素材：整体替换素材（探针事实），**不改用户填写的持续时长**。"""

        config = self._roll_config_for(segment)
        self._commit_roll_config(
            segment,
            replace(
                config,
                source=source,
                source_duration_ms=max(source_duration_ms, 0),
                source_has_audio=source_has_audio,
                source_interlaced=bool(source_interlaced),
                source_width=max(source_width, 0),
                source_height=max(source_height, 0),
            ).normalized(),
        )

    def _on_roll_audio_browse(self, segment: str) -> None:
        label = render_text("前黑") if segment == "pre" else render_text("后黑")
        current = self._roll_config_for(segment)
        start_dir = current_project_folder().dialog_start_dir(current.audio_path or None)
        path_str, _ = QFileDialog.getOpenFileName(
            self, render_text("选择{label}独立音频", label=label), start_dir, file_filter(AUDIO_FILTER)
        )
        if not path_str:
            return
        info = self._probe(Path(path_str), render_text("{label}独立音频", label=label))
        if info is None or info.audio_streams <= 0:
            return
        self._commit_roll_config(
            segment,
            replace(self._roll_config_for(segment), audio_path=path_str).normalized(),
        )

    def _on_roll_audio_clear(self, segment: str) -> None:
        if not self._roll_config_for(segment).audio_path:
            return
        self._commit_roll_config(
            segment,
            replace(self._roll_config_for(segment), audio_path=None).normalized(),
        )

    def _on_roll_solid_color_dialog(self, segment: str) -> None:
        current = self._roll_config_for(segment)
        color = _select_color(
            QColor(current.source.color or "#000000"), self, render_text("选择前黑/后黑背景颜色")
        )
        if not color.isValid():
            return
        # 背景只收不透明色：name() 丢掉调色板滑条上的 alpha 是有意的。
        self._commit_roll_config(
            segment,
            replace(
                current,
                source=replace(current.source, color=color.name()),
            ).normalized(),
        )

    def _clear_audio(self) -> None:
        """移除独立音频；视频背景有内嵌音轨时恢复使用视频原声。"""
        if self._audio_path is None and self._audio_info is None:
            self._sync_background_panel_state()
            return
        self._audio_path = None
        self._audio_info = None
        if (
            self._background_source is not None
            and self._background_source.kind == "video"
            and self._video_path is not None
            and self._video_info is not None
            and self._video_info.audio_streams > 0
        ):
            self._audio_path = self._video_path
            self._audio_info = self._video_info
        self._sync_playback_sources()
        self._refresh_transport_duration()
        self._sync_audio_action_enabled()
        self._sync_background_panel_state()
        self._mark_project_dirty()

    def _on_panel_screen_size_changed(self) -> None:
        """面板宽/高/帧率 → 导出页 spin（触发既有联动）与预览同步。"""
        width, height, fps = self._property_panel.screen_size()
        resolution_mode, fps_mode = self._property_panel.screen_modes()
        settings = ScreenSettings(
            preset_key=match_screen_preset_key(width, height, self._screen_settings.par),
            par=self._screen_settings.par,
            width=width,
            height=height,
            fps=fps,
            resolution_mode=resolution_mode,
            fps_mode=fps_mode,
        )
        self._set_export_screen_controls(settings)
        self._sync_preview_output_size()
        self._on_export_screen_changed()

    def _sync_background_panel_state(self) -> None:
        """把当前背景源 / 独立音频状态回填到「背景/音频」卡片。"""
        self._sync_source_screen_options()
        if not hasattr(self, "_property_panel"):
            return
        self._property_panel.set_media_info(self._video_info, self._audio_info, self._resolve_ffmpeg_dir())
        self._property_panel.set_background_state(
            self._background_source or BackgroundSource()
        )
        self._property_panel.set_audio_state(self._audio_path)
        self._property_panel.refresh_lit_bpm_source()
        self._follow_visualizer_background()

    def _lit_bpm_source(self):
        source = self._background_source
        audio = self._audio_path
        if source is not None and source.kind == "video":
            video = Path(source.path) if source.path else None
            path = audio if audio is not None and audio != video else video
        else:
            path = audio
        if path is None:
            return None
        return (
            # Reading the settings and searching PATH are only necessary
            # if the user actually requests tempo detection.
            path, self._resolve_ffmpeg_dir,
            id(self._project_document),
        )

    def _browse_background_image(self) -> None:
        current = Path(self._background_source.path) if self._background_source and self._background_source.path else None
        start_dir = self._initial_file_dialog_directory(current)
        path_str, _ = QFileDialog.getOpenFileName(
            self, render_text("选择背景图片或 GIF"), start_dir, file_filter(BACKGROUND_IMAGE_FILTER)
        )
        if path_str:
            self._remember_initial_file_directory(Path(path_str))
            self.load_background_image(Path(path_str))

    def _browse_background_sequence(self) -> None:
        current = Path(self._background_source.path) if self._background_source and self._background_source.path else None
        start_dir = self._initial_file_dialog_directory(current)
        path_str, _ = QFileDialog.getOpenFileName(self, render_text("选择图片序列首帧"), start_dir, file_filter(IMAGE_FILTER))
        if path_str:
            self._remember_initial_file_directory(Path(path_str))
            fps, ok = fluent_get_fps(
                self,
                render_text("图片序列帧率"),
                render_text("源帧率（每秒图片数），可输小数或分数：0.5 = 每张 2 秒，1/30 = 每张 30 秒"),
                value=(
                    normalize_sequence_fps(
                        self._background_source.source_fps
                        or self._screen_settings.fps
                    )
                    if self._background_source is not None
                    else self._screen_settings.fps
                ),
            )
            if ok:
                self.load_background_sequence(Path(path_str), fps)

    def _choose_solid_background(self) -> None:
        initial = self._background_source.color if self._background_source else "#000000"
        color = _select_color(QColor(initial), self, render_text("选择纯色背景"))
        if color.isValid():
            # 背景只收不透明色：name() 丢掉调色板滑条上的 alpha 是有意的。
            self.set_solid_background(color.name())

    def _choose_audio_visualizer(self) -> None:
        """空态快捷入口：以默认背景进入「背景/音频」页并开启音频可视化。"""
        if self._background_source is None:
            self._set_non_video_background(BackgroundSource())
        else:
            self._video_settings_panel.set_populated(True)
        self._property_panel.show_audio_visualizer()

    def _on_panel_audio_visualizer_changed(self, config) -> None:
        previous = self._project_document.audio_visualizer
        if config == previous:
            return
        if self._timing_track is not None:
            from krok_helper.subtitle_render.domain.audio_visualizer import with_song_details

            meta = self._timing_track.meta
            filled = with_song_details(previous, config, meta.title, meta.artist)
            if filled != config:
                config = filled
                self._property_panel.set_audio_visualizer_state(config)
        self._record_visualizer_undo(previous, config)
        self._apply_audio_visualizer(config)

    def _on_audio_visualizer_recolored(self, config) -> None:
        """颜色跟着背景变了：换背景本身不可撤销，这一步也不单独记。"""
        if self._project_document.audio_visualizer is not None:
            self._apply_audio_visualizer(config)

    def _apply_audio_visualizer(self, config) -> None:
        self._project_document.audio_visualizer = config
        self._mark_project_dirty()
        self._refresh_audio_visualizer()

    def _follow_visualizer_background(self) -> None:
        """工程里存的颜色就是当时背景的颜色，打开工程时不用重算。"""
        if not self._loading_project:
            self._property_panel.follow_visualizer_background()

    def _record_visualizer_undo(self, previous, current) -> None:
        def snapshot(config):
            if not config:
                return {}
            data = asdict(config)
            # Keep consecutive adjustments to different layers separate in the undo stack.
            parts = data["elements"]
            parts["images"] = {p["key"]: p for p in parts["images"]}
            parts["timings"] = dict(parts["timings"])
            return data

        changed = frozenset(self._style_diff_paths(snapshot(previous), snapshot(current), depth=5))
        now = time.monotonic()
        top = self._undo_stack[-1] if self._undo_stack else None
        if ("elements.order" not in changed and top is not None and top[0] == "visualizer" and top[3] == changed
                and now - top[4] <= self._STYLE_UNDO_MERGE_WINDOW_S):
            # 长按方向键、连点数值是同一步。
            if top[1] == current:
                self._undo_stack.pop()
            else:
                self._undo_stack[-1] = "visualizer", top[1], current, changed, now
        else:
            self._undo_stack.append(("visualizer", previous, current, changed, now))
            del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()

    def _restore_visualizer(self, config) -> bool:
        self._property_panel.set_audio_visualizer_state(config)
        self._apply_audio_visualizer(config)
        self._follow_visualizer_background()
        return True

    def _browse_audio_visualizer_cover(self) -> None:
        from krok_helper.subtitle_render.domain.audio_visualizer import new_visualizer_config

        screen = self._screen_settings
        config = self._project_document.audio_visualizer or new_visualizer_config(screen.width / screen.height)
        start_dir = self._initial_file_dialog_directory(Path(config.cover_image) if config.cover_image else None)
        path_str, _ = QFileDialog.getOpenFileName(
            self, render_text("选择音频可视化封面图片"), start_dir, file_filter(IMAGE_FILTER)
        )
        if not path_str:
            return
        self._remember_initial_file_directory(Path(path_str))
        updated = replace(config, cover_image=str(Path(path_str))).normalized()
        self._property_panel.set_audio_visualizer_state(updated)
        self._on_panel_audio_visualizer_changed(updated)

    def _browse_audio(self) -> None:
        start_dir = self._initial_file_dialog_directory(self._audio_path)
        path_str, _ = QFileDialog.getOpenFileName(self, render_text("选择独立音频"), start_dir, file_filter(AUDIO_FILTER))
        if path_str:
            self._remember_initial_file_directory(Path(path_str))
            self.load_audio(Path(path_str))

    def _browse_export_output(self) -> None:
        raw = self._export_dir_edit.text().strip() or str(self._default_export_dir())
        path_str = QFileDialog.getExistingDirectory(
            self, render_text("选择输出文件夹"), nearest_existing_directory(raw)
        )
        if path_str:
            self._apply_chosen_export_directory(path_str)

    def _on_export_directory_edited(self) -> None:
        directory = self._export_dir_edit.text().strip()
        if directory and directory != str(self._resolved_export_dir()):
            self._apply_chosen_export_directory(directory)

    def _apply_chosen_export_directory(self, directory: str) -> None:
        """作品文件夹接管时只记作本作品的手动选择，否则写回导出位置设置。"""
        folder = current_project_folder()
        if folder.controls_output(SUBTITLE_EXPORT_OUTPUT_KEY):
            folder.remember_manual_output(SUBTITLE_EXPORT_OUTPUT_KEY, directory)
            self._sync_export_directory()
            return
        self._set_export_directory_settings(EXPORT_DIR_CUSTOM, directory, persist=True)

    def _open_export_location_settings(self) -> None:
        dialog = _ExportLocationDialog(
            self._export_dir_mode,
            self._export_custom_dir,
            self._default_export_dir(),
            self,
            name_template=self._export_name_template,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        mode, custom_dir = dialog.selection()
        template_changed = dialog.name_template() != self._export_name_template
        self._export_name_template = dialog.name_template()
        self._set_export_directory_settings(mode, custom_dir, persist=True)
        if template_changed:
            # 只重刷「还是自动生成」的那份文件名；用户手填过的不动。
            current = self._normalized_export_name()
            if not current or current == self._export_auto_name:
                name = self._default_export_name()
                self._export_name_edit.setText(name)
                self._export_auto_name = name
        InfoBar.success(
            title=render_text("导出设置已保存"),
            content=(
                render_text("将保存在指定目录。")
                if mode == EXPORT_DIR_CUSTOM
                else render_text("将保存在字幕视频所在目录。")
            ),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2500,
        )

    # ------------------------------------------------------------------ public

    def load_subtitle_source(
        self,
        path: Path,
        *,
        sug_axis_singer_ids: Optional[Collection[str]] = None,
        sug_axis_name: Optional[str] = None,
        sug_source_id: tuple[str, str, str | None] | None = None,
        sug_snapshot: SugSnapshot | None = None,
        sug_singer_guide_each_line: bool | None = None,
        source_line_group: Optional[SourceLineGroup] = None,
        generation: Optional[int] = None,
        refresh_lyrics_panel: bool = True,
    ) -> Optional[TimingTrack]:
        """加载 SUG、Nicokara LRC 或 KRA 字幕源文件。

        工程打开时按 ``sug_source_id`` 从同一份 ``sug_snapshot`` 还原各轴。
        旧工程没有 ID 时保留原有歌手过滤与名称快照。``generation`` 由工程
        装配传入：解析 I/O 返回后先校验代际，旧解析不得写进新会话。
        ``refresh_lyrics_panel=False`` 供工程装配使用：表格由装配在
        ``apply_track_project_data`` 之后统一重建一次，避免同一轨道建两遍。
        """
        suffix = path.suffix.lower()
        if suffix == ".sug":
            return self.load_from_sug(
                path,
                axis_singer_ids=sug_axis_singer_ids,
                axis_name=sug_axis_name,
                source_id=sug_source_id,
                snapshot=sug_snapshot,
                singer_guide_each_line=sug_singer_guide_each_line,
                generation=generation,
                refresh_lyrics_panel=refresh_lyrics_panel,
            )
        return self._load_single_track_source(
            path,
            source_line_group=source_line_group,
            generation=generation,
            refresh_lyrics_panel=refresh_lyrics_panel,
        )

    def _assert_assembly_generation(self, generation: Optional[int]) -> None:
        if generation is not None:
            self._assert_project_generation(generation)

    def load_from_lrc(
        self,
        path: Path,
        *,
        generation: Optional[int] = None,
        refresh_lyrics_panel: bool = True,
    ) -> Optional[TimingTrack]:
        """加载 Nicokara 逐字 LRC 文件。返回解析结果（失败返回 None 并弹错）。"""
        return self._load_single_track_source(
            path,
            generation=generation,
            refresh_lyrics_panel=refresh_lyrics_panel,
        )

    def _load_single_track_source(
        self,
        path: Path,
        *,
        source_line_group: Optional[SourceLineGroup] = None,
        generation: Optional[int] = None,
        refresh_lyrics_panel: bool = True,
    ) -> Optional[TimingTrack]:
        """Load a single-track source through the same route used by reloads."""
        keep_labels = self._subtitle_loading_defaults.keep_singer_label_text
        try:
            track = self._run_cancelable_io(
                lambda: self._subtitle_source_loader.load_file(
                    Path(path),
                    keep_singer_label_text=keep_labels,
                ),
                label=render_text("解析字幕文件"),
                owner="subtitle-import",
            )
        except ProjectTaskCanceled:
            raise
        except Exception as exc:  # noqa: BLE001 — 暴露给用户的统一错误处理
            fluent_error(
                self,
                render_text("加载字幕失败"),
                render_text("无法解析字幕文件：\n{path}\n\n错误：{exc}", path=path, exc=exc),
            )
            return None
        if track is _IO_CANCELED:
            return None
        # 解析是嵌套 I/O：返回后先校验代际，再写会话状态。
        self._assert_assembly_generation(generation)
        whole_track = track
        if source_line_group is not None:
            try:
                track = self._run_project_io(
                    lambda: select_source_line_group(whole_track, source_line_group),
                    label=render_text("恢复字幕分轨"),
                )
            except ValueError as exc:
                fluent_error(self, render_text("恢复字幕分轨失败"), localized_processing_message(exc))
                return None
            self._assert_assembly_generation(generation)
        elif not self._loading_project and path.suffix.lower() in {".lrc", ".kra"}:
            groups = detect_source_line_groups(track)
            if groups:
                choice_generation = self._project_generation
                choice = fluent_choice(
                    self,
                    render_text("检测到跨行时间回退"),
                    render_text("「{name}」包含 {count} 组重新开始的时间序列。\n这可能是分开记录的不同声部，也可能是打轴错误。\n按段分轨后，各组独立分页；第二组使用独立显示区域。\n保留单轨会沿用原有的解析、分页和布局。", name=path.name, count=len(groups)),
                    [render_text("按段分轨"), render_text("保留单轨"), render_text("取消")],
                    default=1,
                )
                self._assert_assembly_generation(generation)
                if self._project_generation != choice_generation:
                    return None
                if choice not in (0, 1):
                    return None
                if choice == 0:
                    return self._import_source_line_groups(
                        path, groups,
                        generation=choice_generation, refresh_lyrics_panel=refresh_lyrics_panel,
                    )
        self._apply_timing_track(
            track,
            path,
            watch_source=True,
            generation=generation,
            refresh_lyrics_panel=refresh_lyrics_panel,
        )
        if source_line_group is not None:
            self._set_subtitle_source_baseline(path, whole_track)
        if not self._loading_project:
            self._preview_window.refresh_preview()
        return track

    @_suspend_source_reload
    def _import_source_line_groups(
        self, path: Path, groups: tuple[SourceLineGroup, ...],
        *, generation: Optional[int], refresh_lyrics_panel: bool,
    ) -> Optional[TimingTrack]:
        style_snapshot = deepcopy(self._style)
        settings = self._subtitle_loading_defaults
        loader = self._subtitle_source_loader

        def prepare():
            # The user may leave the choice open while the tagging editor saves
            # another revision. Apply only a stable, freshly read source.
            readout = read_track_source(
                path, "",
                lambda source_path: loader.load_file(
                    source_path, keep_singer_label_text=settings.keep_singer_label_text
                ),
                force_parse=True,
            )
            if readout.error is not None:
                raise readout.error
            if readout.candidate is None:
                raise ValueError(render_text("字幕文件已被删除或移动，请重新导入。"))
            return readout.candidate, prepare_line_group_import(
                readout.candidate, groups, style_snapshot, settings
            )

        try:
            source, prepared = self._run_project_io(prepare, label=render_text("准备字幕分轨"))
        except (ValueError, OSError) as exc:
            fluent_error(self, render_text("字幕分轨失败"), localized_processing_message(exc))
            return None
        self._assert_assembly_generation(generation)
        primary = prepared.tracks[0]
        self._apply_timing_track(
            primary, path, watch_source=True, generation=generation,
            refresh_lyrics_panel=refresh_lyrics_panel,
        )
        for index, track in enumerate(prepared.tracks[1:], 2):
            self._extra_sources.append(ExtraSubtitleSource(
                name=f"{path.stem} · 时间分组 {index}", path=path, track=track,
            ))
        self._set_subtitle_source_baseline(path, source)
        # Import establishes one coherent baseline. A style-only undo here
        # would remove layouts that the newly created tracks still reference.
        was_restoring = self._in_history_restore
        self._in_history_restore = True
        try:
            self._apply_style(replace(
                self._style, layouts=[*self._style.layouts, *prepared.layouts]
            ))
        finally:
            self._in_history_restore = was_restoring
        for track in prepared.tracks[1:]:
            self._apply_imported_role_preset_choices(track.role_options)
        self._property_panel.merge_roles(self._content_role_options())
        self._refresh_source_ui()
        self._refresh_lyrics_panel_source()
        self._sync_extra_tracks_to_preview()
        self._refresh_transport_duration()
        self._sync_subtitle_source_watcher()
        self._mark_project_dirty()
        if not self._loading_project:
            self._preview_window.refresh_preview()
        return primary

    @_suspend_source_reload
    def load_from_sug(
        self,
        path: Path,
        *,
        axis_singer_ids: Optional[Collection[str]] = None,
        axis_name: Optional[str] = None,
        source_id: tuple[str, str, str | None] | None = None,
        snapshot: SugSnapshot | None = None,
        singer_guide_each_line: bool | None = None,
        new_project: bool = False,
        generation: Optional[int] = None,
        refresh_lyrics_panel: bool = True,
    ) -> Optional[TimingTrack]:
        """加载 SUG 项目文件，直接读取打轴数据而不导出中间 LRC。

        直接导入时展开所有编辑轴和各自的分组，工程主输出占主字幕槽位。
        重开工程时按持久化的来源 ID 恢复槽位，旧工程沿用歌手过滤快照。
        """
        initial_generation = self._project_generation
        axes: Optional[list[SugAxisTrack]] = None
        persisted_filter: Optional[frozenset[str]] = None
        if singer_guide_each_line is None:
            singer_guide_each_line = self._subtitle_loading_defaults.sug_singer_guide_each_line
        try:
            if self._loading_project:
                if axis_singer_ids is not None:
                    persisted_filter = frozenset(
                        str(value) for value in axis_singer_ids
                    )
                compensation = self._sug_compensation_value()
                track = self._run_project_io(
                    lambda: self._subtitle_source_loader.load_sug(
                        path,
                        software_compensation_ms=compensation,
                        singer_guide_each_line=singer_guide_each_line,
                        singer_filter=persisted_filter,
                        snapshot=snapshot,
                        source_id=source_id,
                    ),
                    label=render_text("解析 SUG 字幕"),
                )
            else:
                # 解析与分组拆分都不碰 Qt，放到工作线程；用户可取消。
                compensation = self._sug_compensation_value()
                axes = self._run_cancelable_io(
                    lambda: self._subtitle_source_loader.load_sug_axes(
                        path,
                        software_compensation_ms=compensation,
                        singer_guide_each_line=singer_guide_each_line,
                    ),
                    label=render_text("解析 SUG 字幕"),
                    owner="subtitle-import",
                )
                if axes is _IO_CANCELED:
                    return None
                track = axes[0].track
        except ProjectTaskCanceled:
            raise
        except Exception as exc:  # noqa: BLE001 — 暴露给用户的统一错误处理
            fluent_error(
                self, render_text("加载字幕失败"), render_text("无法解析 SUG 项目：\n{path}\n\n错误：{exc}", path=path, exc=exc)
            )
            return None
        # 先解析所有输出，失败或取消不能丢掉当前工程。
        self._assert_assembly_generation(generation)
        if initial_generation != self._project_generation:
            return None
        if new_project:
            if not self._new_project():
                return None
            generation = self._project_generation
        self._apply_timing_track(
            track,
            path,
            watch_source=True,
            generation=generation,
            refresh_lyrics_panel=refresh_lyrics_panel,
        )
        if axes is not None:
            self._install_sug_axis_tracks(path, axes, generation=generation)
            if generation is not None and generation != self._project_generation:
                return track
            if len(axes) > 1:
                primary_name = axes[0].name
                InfoBar.success(
                    title=render_text("已载入 SUG 字幕轴"),
                    content=(
                        render_text("「{name}」共 {count} 个字幕源。主字幕使用「{primary_name}」，其余已添加为副字幕源。", name=path.name, count=len(axes), primary_name=primary_name)
                    ),
                    parent=self,
                    position=InfoBarPosition.BOTTOM_RIGHT,
                    duration=4000,
                )
        else:
            self._project_document.subtitle_axis_singer_ids = persisted_filter
            # 旧工程快照没有分组名 key；None 必须先判型再 strip，否则会变成
            # 字面量 "None" 显示在下拉里。
            name_text = axis_name if isinstance(axis_name, str) else ""
            self._project_document.subtitle_axis_name = (
                (name_text.strip() or None) if persisted_filter is not None else None
            )
        if not self._loading_project:
            self._preview_window.refresh_preview()
        return track

    def _install_sug_axis_tracks(
        self,
        path: Path,
        axes: list[SugAxisTrack],
        *,
        append: bool = False,
        replace_extra: int | None = None,
        snapshot: bool = False,
        generation: Optional[int] = None,
    ) -> None:
        """把新解析的 SUG 轴集合装配为「主字幕 + 副字幕源」。

        主分组占主字幕（``_apply_timing_track`` 已完成主轨道装配），其余分
        组各成一个副字幕源；同路径的旧轴源整体替换，其他路径的副源保留。
        """
        # 副轴轨道此刻尚未发布给任何面板，深拷贝放工作线程不会与 GUI 竞态。
        secondary = axes if append else axes[1:]
        secondary_baselines = self._run_project_io(
            lambda: [deepcopy(axis.track) for axis in secondary],
            label=render_text("复制字幕基线"),
        )
        # 深拷贝是嵌套 I/O：返回后先校验代际，再写轴身份/副源列表。
        self._assert_assembly_generation(generation)
        primary_axis = axes[0]
        if append:
            self._set_subtitle_source_baseline(path, primary_axis.track)
        else:
            self._project_document.subtitle_axis_singer_ids = (
                primary_axis.singer_ids if primary_axis.is_split else None
            )
            self._project_document.subtitle_axis_name = (
                primary_axis.name if primary_axis.is_split else None
            )
        key = self._subtitle_source_key(path)
        kept = [
            source
            for source in self._extra_sources
            if self._subtitle_source_key(source.path) != key
        ]
        insert_at = len(kept) if replace_extra is None else replace_extra
        replaced = kept.pop(replace_extra) if replace_extra is not None else None
        if replaced is not None:
            self._clear_undo_history()
        if append:
            self._active_source_index = insert_at + 1
            self._active_title_index = None
        for index, axis in enumerate(secondary):
            track = axis.track
            source_baseline = secondary_baselines[index]
            self._pump_load_events()
            track.loading_settings_mode = "global"
            track.loading_settings = None
            track.loading_settings_snapshot = self._subtitle_loading_defaults
            track.page_plan = build_page_plan(
                track, self._subtitle_loading_defaults, self._style
            )
            project_page_plan_to_legacy_fields(track, self._style)
            self._apply_remembered_layout_assignment(track)
            name = axis.name if axis.is_split else path.stem
            if replaced is not None and not axis.is_split and replaced.name != replaced.path.stem:
                name = replaced.name
            kept.insert(
                insert_at + index,
                ExtraSubtitleSource(
                    name=name,
                    path=path,
                    snapshot=snapshot,
                    track=track,
                    sug_axis_singer_ids=axis.singer_ids if axis.is_split else None,
                    source_baseline=source_baseline,
                )
            )
        self._extra_sources = kept
        if append:
            self._refresh_lyrics_panel_source()
        # _apply_timing_track 里的下拉刷新跑在本方法之前，那时分组副源还没装进
        # _extra_sources；不补刷新的话下拉里只剩「主字幕 + 标题条目」，分组名
        # 永远不出现，看起来就像分组被当成了标题。
        self._refresh_source_ui()
        # _apply_timing_track 只物化了主轴的角色配色预设；仅出现在副轴的角色
        # （如和声组）在这里补齐（幂等，已有方案的角色会被跳过）。
        self._apply_imported_role_preset_choices(self._content_role_options())
        self._property_panel.merge_roles(self._content_role_options())
        self._lyrics_panel.set_role_options(self._merged_role_options())
        self._sync_extra_tracks_to_preview()
        self._refresh_transport_duration()
        self._margin_check_timer.start()
        self._sync_subtitle_source_watcher()
        self._mark_project_dirty()

    def load_or_reload_sug(self, path: Path) -> Optional[TimingTrack]:
        """工作流第 4→5 步交接入口：同一路径的已监视主字幕源走增量合并，否则整体重载。"""
        key = self._subtitle_source_key(Path(path))
        if (
            self._watch_primary_subtitle_source
            and self._subtitle_path is not None
            and self._timing_track is not None
            and self._subtitle_source_key(self._subtitle_path) == key
            and self._source_watch_runtime.state(key) is not None
        ):
            return self._timing_track if self._reload_workflow_sug(key) else None
        return self.load_from_sug(path)

    def has_project_conflicting_sug(self, path: Path) -> bool:
        """工作流交接询问条件：工程已载入主字幕，且主字幕源不是该 SUG 同一文件。"""
        key = self._subtitle_source_key(Path(path))
        return bool(
            self._timing_track is not None
            and self._subtitle_path is not None
            and self._subtitle_source_key(self._subtitle_path) != key
        )

    def new_project_from_sug(self, path: Path) -> Optional[TimingTrack]:
        """确认新 SUG 可用后，再询问是否保存当前工程并新建。"""
        return self.load_from_sug(path, new_project=True)

    def _reload_workflow_sug(self, key: str) -> bool:
        """交接只接受成功读取的结果，绝不把读取失败前的旧轨道当成新内容。"""
        try:
            return self._reload_external_subtitle_source_blocking(key)
        except ProjectTaskTimeout:
            self._show_error_info_bar(
                render_text("字幕源更新超时"),
                render_text("外部字幕源仍在更新，已取消本次交接，请稍后重试。"),
                dedup_key="subtitle-source-timeout",
            )
            return False
        except ProjectTaskCanceled:
            return False

    @_suspend_source_reload
    def add_sug_as_extra_source(self, path: Path) -> Optional[TimingTrack]:
        """保留主字幕，把 SUG 的全部输出作为独立副源加入。"""
        if self._timing_track is None:
            fluent_info(
                self, render_text("无法新建字幕轨道"), render_text("当前项目没有主字幕，请先导入主字幕。")
            )
            return None
        if path.suffix.lower() != ".sug":
            return self._add_plain_extra_source(path)
        return self._load_sug_extras(path)

    def _load_sug_extras(self, path: Path, *, replace_extra: int | None = None) -> Optional[TimingTrack]:
        key = self._subtitle_source_key(path)
        if self._subtitle_path and self._subtitle_source_key(self._subtitle_path) == key:
            return self.load_or_reload_sug(path)
        if any(self._subtitle_source_key(s.path) == key for s in self._extra_sources):
            if not self._reload_workflow_sug(key):
                return None
            return next(
                (s.track for s in self._extra_sources if self._subtitle_source_key(s.path) == key),
                None,
            )
        generation = self._project_generation
        compensation = self._sug_compensation_value()
        each_line = self._subtitle_loading_defaults.sug_singer_guide_each_line
        try:
            axes = self._run_cancelable_io(
                lambda: self._subtitle_source_loader.load_sug_axes(
                    path,
                    software_compensation_ms=compensation,
                    singer_guide_each_line=each_line,
                ),
                label=render_text("解析字幕文件"),
                owner="subtitle-import",
            )
        except ProjectTaskCanceled:
            raise
        except Exception as exc:  # noqa: BLE001 — 统一错误弹窗
            fluent_error(
                self, render_text("加载字幕失败"), render_text("无法解析字幕文件：\n{path}\n\n错误：{exc}", path=path, exc=exc)
            )
            return None
        if axes is _IO_CANCELED:
            return None
        if generation != self._project_generation:
            return None
        self._install_sug_axis_tracks(
            path, axes, append=True, replace_extra=replace_extra, generation=generation
        )
        return axes[0].track

    @_suspend_source_reload
    def load_from_sug_project(
        self,
        project: object,
        source_path: Optional[Path] = None,
        *,
        nicokara_tags: Optional[dict] = None,
    ) -> Optional[TimingTrack]:
        """加载嵌入式 SUG 当前项目对象，供主工作流第 4 步 → 第 5 步接线使用。"""
        # 纯内存对象转换，但大工程也要秒级：与文件路径同口径离线程执行。
        generation = self._project_generation
        compensation = self._sug_compensation_value()
        each_line = self._subtitle_loading_defaults.sug_singer_guide_each_line
        base_dir = source_path.parent if source_path is not None else None
        try:
            track = self._run_cancelable_io(
                lambda: self._subtitle_source_loader.load_sug_project(
                    project,
                    nicokara_tags=nicokara_tags,
                    software_compensation_ms=compensation,
                    base_dir=base_dir,
                    singer_guide_each_line=each_line,
                    expand_axes=True,
                ),
                label=render_text("读取打轴项目"),
                owner="subtitle-import",
            )
        except ProjectTaskCanceled:
            raise
        except Exception as exc:  # noqa: BLE001
            fluent_error(
                self, render_text("加载字幕失败"), render_text("无法读取打轴项目：\n{exc}", exc=exc)
            )
            return None
        if track is _IO_CANCELED or generation != self._project_generation:
            return None
        # In-memory workflow handoff is intentionally not coupled to the SUG
        # editor.  Only files explicitly imported from disk are watched.
        axes = track if isinstance(track, list) else None
        if axes:
            track = axes[0].track
        self._apply_timing_track(track, source_path, watch_source=False, generation=generation)
        if axes:
            self._install_sug_axis_tracks(source_path or Path(), axes, snapshot=True, generation=generation)
        self._preview_window.refresh_preview()
        return track

    def _apply_timing_track(
        self,
        track: TimingTrack,
        source_path: Optional[Path],
        *,
        watch_source: bool = False,
        generation: Optional[int] = None,
        refresh_lyrics_panel: bool = True,
    ) -> None:
        # 解析 I/O 已由调用方校验过；再兜一次，防止直接调用绕过。
        self._assert_assembly_generation(generation)
        self._watch_primary_subtitle_source = bool(watch_source and source_path)
        if self._watch_primary_subtitle_source and source_path is not None:
            self._set_subtitle_source_baseline(source_path, track)
        # 主字幕换了内容来源：旧的 .sug 轴身份与基线作废（SUG 路径随后会重新
        # 写入各自的值）。
        self._project_document.subtitle_axis_singer_ids = None
        self._project_document.subtitle_axis_name = None
        if (
            self._timing_track is not None
            and self._timing_track.source_line_group is not None
            and self._subtitle_path is not None
        ):
            old_key = self._subtitle_source_key(self._subtitle_path)
            self._extra_sources = [
                source for source in self._extra_sources
                if source.track.source_line_group is None
                or self._subtitle_source_key(source.path) != old_key
            ]
        # 旧主轴的分组副轴随主轴绑定，一并移除（.sug 分轴路径随后会按新分组
        # 计划重建）；普通（整份）副源是用户独立添加的，保留。
        old_key = self._subtitle_source_key(self._subtitle_path) if self._subtitle_path else None
        self._extra_sources = [
            source
            for source in self._extra_sources
            if source.sug_axis_singer_ids is None
            or (not source.snapshot and self._subtitle_source_key(source.path) != old_key)
        ]
        # Deep-copy the pristine baseline *before* the track is published to the
        # panels: doing it off-thread afterwards would race with GUI mutations.
        self._primary_source_baseline = self._run_project_io(
            lambda: deepcopy(track), label=render_text("复制字幕基线")
        )
        # 深拷贝是嵌套 I/O：返回后先校验代际再发布轨道，旧解析不得进新会话。
        self._assert_assembly_generation(generation)
        self._timing_track = track
        self._subtitle_path = source_path
        if not self._loading_project:
            track.loading_settings_mode = "global"
            track.loading_settings = None
            track.loading_settings_snapshot = self._subtitle_loading_defaults
            track.page_plan = build_page_plan(
                track, self._subtitle_loading_defaults, self._style
            )
            project_page_plan_to_legacy_fields(track, self._style)
            self._apply_remembered_layout_assignment(track)
            self._resolve_unresolved_resource_labels({"主字幕"})
        self._property_panel.set_n3_template_lyrics_directory(
            source_path.parent if source_path is not None else None
        )
        # 「跟随字体」大小推导基准随主轨内容变化：换轨/开工程在这里重推，
        # 后续角色标注编辑走 _refresh_after_role_labels_changed 等漏斗。
        self._property_panel.set_auto_appearance_track(track)
        self._active_source_index = 0
        self._active_title_index = None
        # 换字幕源后旧的行索引全部失效
        self._clear_undo_history()
        self._pump_load_events()
        self._refresh_source_ui()
        # 大列表逐行建 item 会占住 GUI 线程：按批把事件循环还给进度动画。
        if refresh_lyrics_panel:
            self._lyrics_panel.set_track(track, yield_cb=self._pump_load_events)
        if not self._loading_project:
            self._apply_imported_role_preset_choices(track.role_options)
            self._property_panel.merge_roles(
                self._content_role_options(), sole_role=track.sole_role
            )
            self._lyrics_panel.set_role_options(self._merged_role_options())
        self._property_panel.set_current_scheme_key(self._selected_scheme_key)
        self._selected_scheme_key = self._property_panel.current_scheme_key()
        self._pump_load_events()
        self._preview_panel.set_track(track)
        self._sync_tracks_view()
        self._pump_load_events()
        self._refresh_transport_duration()
        # A new subtitle source resets the playhead to the start.
        self._preview_window_controller.forget_position()
        self._transport_bar.set_time(0)
        self._prefill_export_output()
        self._margin_check_timer.start()
        self._sync_subtitle_source_watcher()
        self._mark_project_dirty()
        if not self._loading_project:
            # 普通导入（拖入/浏览/工作流交接）按记忆参数自动识别括号和声；打开
            # 工程时角色是持久化数据，不走这里。_clear_undo_history 在前，自动
            # 识别照常入撤销栈，Ctrl+Z 可以整体回退。
            self._auto_apply_chorus_on_import(track)

    @staticmethod
    def _subtitle_source_key(path: Path) -> str:
        return subtitle_source_key(path)

    def _set_subtitle_source_baseline(self, path: Path, track: TimingTrack) -> None:
        self._source_watch_runtime.register_baseline(path, track)

    def _referenced_subtitle_sources(self) -> dict[str, tuple[Path, TimingTrack]]:
        # 只做字符串归一化（不 resolve）：watch 事件回调在 GUI 线程，不能碰盘。
        referenced: dict[str, tuple[Path, TimingTrack]] = {}
        if (
            self._watch_primary_subtitle_source
            and self._subtitle_path is not None
            and self._timing_track is not None
        ):
            path = normalized_source_path(self._subtitle_path)
            referenced[self._subtitle_source_key(path)] = (
                path,
                self._timing_track,
            )
        for source in self._extra_sources:
            if source.snapshot:
                continue
            path = normalized_source_path(source.path)
            referenced.setdefault(self._subtitle_source_key(path), (path, source.track))
        return referenced

    def _resume_source_reloads(self) -> None:
        """Re-arm the watcher after leaving any suspended state."""
        runtime = getattr(self, "_source_watch_runtime", None)
        if runtime is None:
            return
        if runtime.pending_keys and not self._source_reload_suspended():
            runtime.start_pending(0)

    def _sync_subtitle_source_watcher(self) -> None:
        """Reconcile baselines + Qt watches; disk checks run off the GUI thread."""
        if getattr(self, "_watch_sync_inflight", False):
            self._watch_sync_rerun = True
            return
        referenced = self._referenced_subtitle_sources()
        self._source_watch_runtime.retain_states(referenced)
        for key, (path, track) in referenced.items():
            if self._source_watch_runtime.state(key) is None:
                self._source_watch_runtime.register_baseline(path, track)
        entries = self._source_watch_runtime.watch_entries()
        self._watch_sync_inflight = True

        def work():
            return SubtitleSourceWatchRuntime.prepare_watch_sync(entries)

        def finish(plan) -> None:
            self._watch_sync_inflight = False
            self._source_watch_runtime.apply_watch_sync(plan)
            if self._watch_sync_rerun:
                self._watch_sync_rerun = False
                self._sync_subtitle_source_watcher()
            else:
                self._resume_source_reloads()

        def failed(exc: BaseException) -> None:
            self._watch_sync_inflight = False
            self._watch_sync_rerun = False
            logging.getLogger(__name__).warning(
                "字幕源监视同步失败: %s", exc, exc_info=exc
            )
            # 失败也要让挂起的改动继续：否则 pending 会一直等一个不会来的回调。
            self._resume_source_reloads()

        if self._project_io.submit(
            work, on_done=finish, on_error=failed, timeout_s=_WATCH_SYNC_TIMEOUT_S
        ) is None:
            failed(RuntimeError("执行器已关闭"))

    def _on_subtitle_source_file_changed(self, path_text: str) -> None:
        key = self._subtitle_source_key(Path(path_text))
        state = self._source_watch_runtime.state(key)
        if state is None:
            # 未知路径（原子替换后的新文件 / 旧 watch 残留）：重算监视表。
            self._sync_subtitle_source_watcher()
            return
        # 只排队真正变化的那个源；挂起期间的改动由 _resume_source_reloads 补跑。
        self._queue_subtitle_source_reload(key)
        if self._source_reload_suspended():
            return
        # Editors may replace a file atomically, which removes Qt's file watch.
        self._sync_subtitle_source_watcher()

    def _on_subtitle_source_directory_changed(self, path_text: str) -> None:
        directory_key = self._subtitle_source_key(Path(path_text))
        matched = [
            key
            for key, state in self._source_watch_runtime.states.items()
            if self._subtitle_source_key(state.path.parent) == directory_key
        ]
        for key in matched:
            self._queue_subtitle_source_reload(key, force_parse=False)
        if self._source_reload_suspended():
            return
        self._sync_subtitle_source_watcher()

    def _queue_subtitle_source_reload(self, key: str, *, force_parse: bool = True) -> None:
        self._source_watch_runtime.queue(key, force_parse=force_parse)

    def _source_reload_suspended(self) -> bool:
        return bool(
            getattr(self, "_closing_window", False)
            or getattr(self, "_source_reload_suspend_depth", 0)
            or self._loading_project
            or self._project_deferred_loads
            or getattr(self, "_watch_sync_inflight", False)
            or getattr(self, "_source_reload_inflight", set())
            or self._render_thread is not None
        )

    def _source_reload_deferred(self) -> bool:
        """Whether a finished reload must wait (project transaction / export).

        Deliberately excludes the in-flight bookkeeping flags: the earlier apply
        step starts a watch sync, and treating that as "suspended" would requeue
        every finished reload into an endless loop.
        """
        return bool(
            getattr(self, "_closing_window", False)
            or getattr(self, "_source_reload_suspend_depth", 0)
            or self._loading_project
            or self._project_deferred_loads
            or self._render_thread is not None
        )

    def _process_subtitle_source_changes(self) -> None:
        if self._source_reload_suspended():
            # 保持 pending 即可：离开挂起态的一方调用 _resume_source_reloads。
            # 不再每 50ms 唤醒一次（整个导出期间原本会空转上千次）。
            return
        self._consume_subtitle_source_changes()

    @_suspend_source_reload
    def _consume_subtitle_source_changes(self) -> None:
        for key in self._source_watch_runtime.take_pending():
            self._reload_external_subtitle_source(key)
        # Atomic file replacement drops its Qt watch; re-arm after deferred events.
        self._sync_subtitle_source_watcher()

    def _reload_external_subtitle_source(self, key: str) -> None:
        """Start an off-thread read of one externally changed source."""
        self._start_external_source_reload(key, blocking=False)

    def _reload_external_subtitle_source_blocking(self, key: str) -> bool:
        """Reload synchronously for callers that need the merged track back.

        The read/parse still runs on a worker thread; only the *result* is
        awaited here (workflow handoff returns the updated track to the host).
        """
        # 已有异步重载在途时先等它落定，否则宿主会拿到过期轨道。
        if not self._wait_for_source_reload(key):
            raise ProjectTaskTimeout(render_text("等待字幕源更新超时"))
        return bool(self._start_external_source_reload(key, blocking=True))

    def _wait_for_source_reload(
        self, key: str, timeout_s: float = _SOURCE_RELOAD_TIMEOUT_S + 5.0
    ) -> bool:
        """Pump the event loop until ``key`` leaves the in-flight set.

        Returns ``False`` when the wait timed out or the window is closing, so the
        caller never mistakes an unfinished reload for a fresh track.
        """
        if key not in self._source_reload_inflight:
            return True
        loop = QEventLoop()
        poll = QTimer()
        poll.setInterval(10)

        def check() -> None:
            if key not in self._source_reload_inflight:
                loop.quit()

        poll.timeout.connect(check)
        poll.start()
        guard_timer = QTimer()
        guard_timer.setSingleShot(True)
        guard_timer.timeout.connect(loop.quit)
        guard_timer.start(int(timeout_s * 1000))
        guard = getattr(self, "_project_io", None)
        if guard is not None:
            guard.guard.register_stage_loop(loop)
        try:
            loop.exec()
        finally:
            if guard is not None:
                guard.guard.unregister_stage_loop(loop)
            poll.stop()
            poll.deleteLater()
            guard_timer.stop()
            guard_timer.deleteLater()
        return (
            key not in self._source_reload_inflight
            and not getattr(self, "_closing_window", False)
        )

    def _start_external_source_reload(self, key: str, *, blocking: bool) -> bool | None:
        if key in self._source_reload_inflight:
            # 上一次读取还没回来：留在 pending，完成后由 _resume_source_reloads 重排。
            self._queue_subtitle_source_reload(key)
            return
        state = self._source_watch_runtime.state(key)
        if state is None:
            return
        if self._source_key_is_sug(key):
            return self._start_sug_source_reload(key, state, blocking=blocking)
        primary_track = None
        if (
            self._watch_primary_subtitle_source
            and self._subtitle_path is not None
            and self._timing_track is not None
            and self._subtitle_source_key(self._subtitle_path) == key
        ):
            primary_track = self._timing_track
        # 与手动刷新同口径：按所属轨道的加载设置决定是否应用 .sug 导出偏移。
        # 同一路径被多个源引用时沿用现有「单次解析」语义，取首个所属轨道。
        owner_track = primary_track
        if owner_track is None:
            owner_track = next(
                (
                    source.track
                    for source in self._extra_sources
                    if self._subtitle_source_key(source.path) == key
                ),
                None,
            )
        compensation_enabled = self._sug_compensation_enabled_for_track(owner_track)
        keep_labels = self._keep_singer_label_text_for_track(owner_track)
        path = state.path
        compensation_ms = _resolve_compensation_ms(compensation_enabled)
        seen_digest = state.seen_digest
        force_parse = state.digest_pending or not seen_digest
        loader = self._subtitle_source_loader
        generation = self._project_generation
        self._source_reload_inflight.add(key)

        def work():
            return read_track_source(
                path,
                seen_digest,
                lambda source_path: loader.load_file(
                    source_path,
                    software_compensation_ms=compensation_ms,
                    keep_singer_label_text=keep_labels,
                ),
                force_parse=force_parse,
            )

        def stale() -> bool:
            # 读取期间换了工程/换了主字幕/窗口在关：结果属于旧会话，绝不合并。
            return (
                generation != self._project_generation
                or getattr(self, "_closing_window", False)
                or key not in self._source_watch_runtime.states
            )

        def apply(readout) -> bool:
            if stale():
                return False
            preparation = self._source_watch_runtime.accept_readout(
                key,
                readout,
                primary_track=primary_track,
                extra_tracks=(
                    (index, source.track)
                    for index, source in enumerate(self._extra_sources)
                    if self._subtitle_source_key(source.path) == key
                ),
                style=self._style,
            )
            self._apply_external_track_reload(preparation, generation=generation)
            return preparation is not None and preparation.disposition in (
                SourceReloadDisposition.READY,
                SourceReloadDisposition.UNCHANGED,
                SourceReloadDisposition.DUPLICATE,
            ) and not stale()

        if blocking:
            try:
                readout = self._run_project_io(work, label=render_text("读取字幕更新"))
            except BaseException:
                self._source_reload_inflight.discard(key)
                if not getattr(self, "_closing_window", False):
                    # 失败也要把这次改动留在 pending（有界重试），不要吞掉。
                    self._source_watch_runtime.retry(key)
                self._resume_source_reloads()
                raise
            self._source_reload_inflight.discard(key)
            try:
                return apply(readout)
            finally:
                self._resume_source_reloads()

        def finish(readout) -> None:
            self._source_reload_inflight.discard(key)
            try:
                if self._source_reload_deferred() and not stale():
                    # 装配/导出/另一次重载仍在进行：结果留到恢复后再读一次。
                    self._queue_subtitle_source_reload(key)
                    return
                apply(readout)
            finally:
                self._resume_source_reloads()

        def failed(exc: BaseException) -> None:
            self._source_reload_inflight.discard(key)
            logging.getLogger(__name__).warning(
                "外部字幕源读取失败: path=%s error=%s", path, exc, exc_info=exc
            )
            if not getattr(self, "_closing_window", False):
                # 有界重试：最多 5 次，避免「一次失败 = 这次改动永远丢掉」。
                self._source_watch_runtime.retry(key)
            self._resume_source_reloads()

        if self._project_io.submit(
            work,
            on_done=finish,
            on_error=failed,
            timeout_s=_SOURCE_RELOAD_TIMEOUT_S,
        ) is None:
            failed(RuntimeError("执行器已关闭"))

    @_suspend_source_reload
    def _apply_external_track_reload(
        self,
        preparation: Optional[SourceReloadPreparation],
        *,
        generation: Optional[int] = None,
    ) -> None:
        if generation is None:
            generation = self._project_generation
        if preparation is None:
            return
        path = preparation.path
        disposition = preparation.disposition
        if disposition == SourceReloadDisposition.MISSING:
            if preparation.notify:
                self._show_error_info_bar(
                    render_text("字幕源不可用"),
                    render_text("外部字幕文件已被删除或移动，当前内容将继续保留：\n{path}", path=path),
                    dedup_key=f"subtitle-source-missing:{path}",
                )
            return
        if disposition == SourceReloadDisposition.RETRYING:
            return
        if disposition == SourceReloadDisposition.FAILED:
            logging.getLogger(__name__).warning(
                "外部字幕源重新解析失败: path=%s error=%s",
                path,
                preparation.error,
            )
            self._show_error_info_bar(
                render_text("字幕源更新失败"),
                render_text("无法读取更新后的字幕文件，已保留当前内容：\n{path}", path=path)
                + (f"\n{preparation.error}" if isinstance(preparation.error, SourceLineGroupChanged) else ""),
                dedup_key=f"subtitle-source-failed:{path}",
            )
            return
        if disposition in {
            SourceReloadDisposition.DUPLICATE,
            SourceReloadDisposition.UNCHANGED,
        }:
            self._sync_subtitle_source_watcher()
            return

        prepared = preparation.prepared
        if prepared is None or prepared.candidate is None or prepared.plan is None:
            return
        plan = prepared.plan
        if plan.conflicts:
            details = "\n".join(f"• {localized_processing_message(item)}" for item in plan.conflicts[:8])
            suffix = render_text("\n• 还有其他冲突……") if len(plan.conflicts) > 8 else ""
            accepted = fluent_question(
                self,
                render_text("字幕源结构已变化"),
                render_text("更新后的歌词结构与当前项目不同，以下设置无法自动迁移：\n{details}{suffix}\n\n是否仍然载入新字幕？", details=details, suffix=suffix),
                yes_text=render_text("载入新字幕"),
                no_text=render_text("保留当前内容"),
                default_cancel=True,
            )
            if not accepted:
                self._source_watch_runtime.ignore_prepared(preparation)
                self._sync_subtitle_source_watcher()
                return
            # 模态确认期间可能已有新工程接管：返回后重新校验再写入。
            if generation != self._project_generation:
                return

        if generation != self._project_generation:
            return
        for track in apply_reloaded_tracks(self._project_document, plan):
            track.page_plan = build_legacy_page_plan(track, self._style)
            project_page_plan_to_legacy_fields(track, self._style)

        if plan.structure_changed:
            self._clear_undo_history()
        if generation != self._project_generation:
            return
        self._source_watch_runtime.accept_prepared(preparation)
        self._refresh_source_ui()
        self._refresh_lyrics_panel_source()
        self._property_panel.merge_roles(self._content_role_options())
        self._lyrics_panel.set_role_options(self._merged_role_options())
        if self._timing_track is not None:
            self._preview_panel.set_track(self._timing_track)
        self._sync_extra_tracks_to_preview()
        self._refresh_transport_duration()
        self._margin_check_timer.start()
        self._mark_project_dirty()
        InfoBar.success(
            title=render_text("字幕源已更新"),
            content=(
                render_text("已自动载入 {name} 的最新时间轴。", name=path.name)
                if plan.timing_only
                else render_text("已自动载入 {name} 的最新内容。", name=path.name)
            ),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=3000,
        )
        self._sync_subtitle_source_watcher()

    def _source_key_is_sug(self, key: str) -> bool:
        """该源键当前引用的文件是否是 ``.sug``（主字幕或任一副源）。"""
        paths: list[Path] = []
        if self._subtitle_path is not None:
            paths.append(self._subtitle_path)
        paths.extend(source.path for source in self._extra_sources)
        return any(
            self._subtitle_source_key(path) == key and path.suffix.lower() == ".sug"
            for path in paths
        )

    def _sug_reload_slots(self, key: str) -> dict[int, AxisSlotState]:
        """主字幕用 -1，其他键为副字幕源下标。读取前和应用时分别取当前状态。"""
        slots = {}
        if (
            self._watch_primary_subtitle_source
            and self._subtitle_path is not None
            and self._timing_track is not None
            and self._subtitle_source_key(self._subtitle_path) == key
        ):
            slots[-1] = AxisSlotState(
                track=self._timing_track,
                baseline=self._primary_source_baseline,
                name=self._project_document.subtitle_axis_name,
                singer_ids=self._project_document.subtitle_axis_singer_ids,
            )
        for index, source in enumerate(self._extra_sources):
            if not source.snapshot and self._subtitle_source_key(source.path) == key:
                slots[index] = AxisSlotState(
                    track=source.track,
                    baseline=source.source_baseline,
                    name=source.name if source.sug_axis_singer_ids is not None else None,
                    singer_ids=source.sug_axis_singer_ids,
                )
        return slots

    def _start_sug_source_reload(
        self, key: str, state: _WatchedSubtitleState, *, blocking: bool = False
    ) -> bool | None:
        """Read an externally changed ``.sug`` (all axes) off the GUI thread."""
        slots = self._sug_reload_slots(key)
        owner_track = next((slot.track for slot in slots.values()), None)
        compensation_ms = (
            _sug_software_compensation_ms()
            if self._sug_compensation_enabled_for_track(owner_track)
            else 0
        )
        path = state.path
        seen_digest = state.seen_digest
        force_parse = state.digest_pending or not seen_digest
        loader = self._subtitle_source_loader
        # 旧工程没有 SUG 输出 ID，保存的是每个字幕源的歌手筛选条件。
        # None 表示整份字幕，空集合仍然是有效的筛选条件。
        each_line = self._subtitle_loading_defaults.sug_singer_guide_each_line
        guide_overrides = {}
        guides_by_filter = {}
        for slot in slots.values():
            enabled = self._effective_loading_settings(slot.track).sug_singer_guide_each_line
            if slot.source_id is None:
                guides_by_filter[slot.singer_ids] = enabled
            elif enabled != each_line:
                guide_overrides[slot.source_id] = enabled
        generation = self._project_generation
        self._source_reload_inflight.add(key)

        def work():
            return read_sug_source(
                path,
                seen_digest,
                lambda source_path: loader.load_sug_reload_tracks(
                    source_path,
                    software_compensation_ms=compensation_ms,
                    singer_guide_each_line=each_line,
                    guide_overrides=guide_overrides,
                    guides_by_filter=guides_by_filter,
                ),
                force_parse=force_parse,
            )

        def stale() -> bool:
            return (
                generation != self._project_generation
                or getattr(self, "_closing_window", False)
                or key not in self._source_watch_runtime.states
            )

        def apply(readout) -> bool:
            if stale():
                return False
            preparation = self._source_watch_runtime.accept_readout(
                key,
                readout,
                primary_track=None,
                extra_tracks=(),
            )
            if blocking and preparation and preparation.disposition == SourceReloadDisposition.RETRYING:
                # 文件监视器可继续重试，本次工作流交接需立即报告失败。
                preparation = replace(preparation, disposition=SourceReloadDisposition.FAILED)
            self._apply_sug_axis_source_readout(
                preparation, readout, generation=generation
            )
            return preparation is not None and preparation.disposition in (
                SourceReloadDisposition.READY,
                SourceReloadDisposition.UNCHANGED,
                SourceReloadDisposition.DUPLICATE,
            ) and not stale()

        if blocking:
            try:
                readout = self._run_project_io(work, label=render_text("读取 SUG 更新"))
            except BaseException:
                self._source_reload_inflight.discard(key)
                if not getattr(self, "_closing_window", False):
                    self._source_watch_runtime.retry(key)
                self._resume_source_reloads()
                raise
            self._source_reload_inflight.discard(key)
            try:
                return apply(readout)
            finally:
                self._resume_source_reloads()

        def finish(readout) -> None:
            self._source_reload_inflight.discard(key)
            try:
                if self._source_reload_deferred() and not stale():
                    self._queue_subtitle_source_reload(key)
                    return
                apply(readout)
            finally:
                self._resume_source_reloads()

        def failed(exc: BaseException) -> None:
            self._source_reload_inflight.discard(key)
            logging.getLogger(__name__).warning(
                "外部 SUG 字幕源读取失败: path=%s error=%s", path, exc, exc_info=exc
            )
            if not getattr(self, "_closing_window", False):
                self._source_watch_runtime.retry(key)
            self._resume_source_reloads()

        if self._project_io.submit(
            work,
            on_done=finish,
            on_error=failed,
            timeout_s=_SOURCE_RELOAD_TIMEOUT_S,
        ) is None:
            failed(RuntimeError("执行器已关闭"))

    @_suspend_source_reload
    def _apply_sug_axis_source_readout(
        self,
        preparation: Optional[SourceReloadPreparation],
        readout: SourceReadout,
        *,
        generation: Optional[int] = None,
    ) -> None:
        if generation is None:
            generation = self._project_generation
        if preparation is None:
            return
        path = preparation.path
        disposition = preparation.disposition
        if disposition == SourceReloadDisposition.MISSING:
            if preparation.notify:
                self._show_error_info_bar(
                    render_text("字幕源不可用"),
                    render_text("外部字幕文件已被删除或移动，当前内容将继续保留：\n{path}", path=path),
                    dedup_key=f"subtitle-source-missing:{path}",
                )
            return
        if disposition == SourceReloadDisposition.RETRYING:
            return
        if disposition == SourceReloadDisposition.FAILED:
            logging.getLogger(__name__).warning(
                "外部 SUG 字幕源重新解析失败: path=%s error=%s",
                path,
                preparation.error,
            )
            self._show_error_info_bar(
                render_text("字幕源更新失败"),
                render_text("无法读取更新后的 SUG 项目，已保留当前内容：\n{path}", path=path),
                dedup_key=f"subtitle-source-failed:{path}",
            )
            return
        if disposition == SourceReloadDisposition.DUPLICATE:
            self._sync_subtitle_source_watcher()
            return
        # UNCHANGED 只说明主轴解析相同：其他分组仍可能变化，交给协调计划的
        # no-op 判定统一处理。
        tracks = readout.payload
        if isinstance(tracks, SugReloadTracks):
            self._apply_sug_axis_reload(preparation, tracks, generation=generation)

    def _apply_sug_axis_reload(
        self,
        preparation: SourceReloadPreparation,
        tracks: SugReloadTracks,
        *,
        generation: Optional[int] = None,
    ) -> None:
        """按新解析的轴集合协调主槽位与轴副源（结构变化时整体重装）。"""
        if generation is None:
            generation = self._project_generation
        if generation != self._project_generation:
            return
        key = preparation.key
        path = preparation.path
        axes = tracks.axes
        file_split = axes[0].is_split
        slots = self._sug_reload_slots(key)
        # SUG 分组被删除时，已绑定输出 ID 的工程仍应跟随它变回单轴。
        # 对于没有输出 ID 的旧工程，单轴上的歌手筛选由工程决定。
        match_outputs = file_split or any(slot.source_id is not None for slot in slots.values())
        # 读取期间若又挂接了同文件的新筛选，重新读取后一次性应用。
        if any(
            slot.source_id is None
            and (not match_outputs or slot.singer_ids is None)
            and slot.singer_ids not in tracks.by_filter
            for slot in slots.values()
        ):
            self._queue_subtitle_source_reload(key)
            return

        primary_slot = slots.pop(-1, None)
        primary_split = primary_slot is not None and primary_slot.singer_ids is not None
        axis_extra_slots = []
        plain_extra_slots = []
        for index, slot in slots.items():
            if slot.singer_ids is not None or slot.source_id is not None:
                axis_extra_slots.append((index, slot))
            else:
                plain_extra_slots.append((index, slot))

        if match_outputs:
            plan = plan_split_axis_reload(
                primary=primary_slot,
                primary_axis=axes[0],
                axis_extra_slots=axis_extra_slots,
                axes=axes,
                style=self._style,
            )
            primary_candidate = axes[0].track
            if plain_extra_slots:
                plan = combine_axis_reload_plans(
                    plan,
                    plan_single_axis_reload(
                        primary=None,
                        candidates=tracks.by_filter,
                        extra_slots=plain_extra_slots,
                        style=self._style,
                    ),
                )
        else:
            plan = plan_single_axis_reload(
                primary=primary_slot,
                candidates=tracks.by_filter,
                extra_slots=list(slots.items()),
                style=self._style,
            )
            primary_candidate = tracks.by_filter[primary_slot.singer_ids] if primary_slot else None

        output_order = {
            axis.track.sug_source_id: i for i, axis in enumerate(axes)
            if axis.track.sug_source_id is not None
        }
        current_order = [output_order[slot.source_id] for _, slot in axis_extra_slots
                         if slot.source_id in output_order]
        reordered = current_order != sorted(current_order)
        if not plan.changed and not reordered:
            self._source_watch_runtime.accept_prepared(preparation)
            self._sync_subtitle_source_watcher()
            return
        if plan.conflicts:
            details = "\n".join(f"• {localized_processing_message(item)}" for item in plan.conflicts[:8])
            suffix = render_text("\n• 还有其他冲突……") if len(plan.conflicts) > 8 else ""
            accepted = fluent_question(
                self,
                render_text("字幕源结构已变化"),
                render_text("更新后的歌词结构与当前项目不同，以下设置无法自动迁移：\n{details}{suffix}\n\n是否仍然载入新字幕？", details=details, suffix=suffix),
                yes_text=render_text("载入新字幕"),
                no_text=render_text("保留当前内容"),
                default_cancel=True,
            )
            if not accepted:
                self._source_watch_runtime.ignore_prepared(preparation)
                self._sync_subtitle_source_watcher()
                return
            # 模态确认期间可能已有新工程接管：返回后重新校验再写入。
            if generation != self._project_generation:
                return

        if generation != self._project_generation:
            return
        active = self._active_track()
        active_path = self._source_path_for_track_index(self._active_source_index)
        active_id = (
            active.sug_source_id
            if active and active_path and self._subtitle_source_key(active_path) == key
            else None
        )
        merged_tracks: list[TimingTrack] = []
        if plan.primary_merge is not None and primary_slot is not None:
            self._project_document.replace_track(0, plan.primary_merge.track)
            merged_tracks.append(plan.primary_merge.track)
        for update in plan.extra_updates:
            self._project_document.replace_track(update.index + 1, update.merge.track)
            merged_tracks.append(update.merge.track)
        # 各轴基线推进到本次接受的新解析（本地编辑已迁移进 merge 结果）；
        # 必须在移除失效副源之前做，删除会移动列表下标。
        if primary_slot is not None:
            self._primary_source_baseline = deepcopy(primary_candidate)
        # 用户在 .sug 里调整过分组（主分组换人、副组成员变化或改名）时，持久化
        # 的轴过滤与分组名同步成文件里的最新分组，工程保存/重开不会退回旧分组。
        # （未分轴时保持 None 语义，不能用空集合污染快照。）
        if primary_slot is not None and match_outputs:
            self._project_document.subtitle_axis_singer_ids = axes[0].singer_ids if file_split else None
            self._project_document.subtitle_axis_name = axes[0].name if file_split else None
        for update in plan.extra_updates:
            source = self._extra_sources[update.index]
            source.source_baseline = deepcopy(update.candidate)
            source.sug_axis_singer_ids = update.singer_ids
            if update.name:
                source.name = update.name if file_split else path.stem
        for index in sorted(plan.removed_extra_indices, reverse=True):
            del self._extra_sources[index]
        for addition in plan.extra_additions:
            track = addition.track
            source_baseline = deepcopy(addition.baseline or track)
            if addition.baseline is None:
                track.loading_settings_mode = "global"
                track.loading_settings = None
                track.loading_settings_snapshot = self._subtitle_loading_defaults
                track.page_plan = build_page_plan(
                    track, self._subtitle_loading_defaults, self._style
                )
                project_page_plan_to_legacy_fields(track, self._style)
                self._apply_remembered_layout_assignment(track)
            else:
                merged_tracks.append(track)
            self._extra_sources.append(
                ExtraSubtitleSource(
                    name=addition.name if file_split else path.stem,
                    path=path,
                    track=track,
                    sug_axis_singer_ids=addition.singer_ids,
                    source_baseline=source_baseline,
                )
            )
        if plan.extra_additions:
            self._apply_imported_role_preset_choices(self._content_role_options())
        for track in merged_tracks:
            track.page_plan = build_legacy_page_plan(track, self._style)
            project_page_plan_to_legacy_fields(track, self._style)
        self._active_source_index = min(
            self._active_source_index, len(self._extra_sources)
        )
        if plan.structure_changed or reordered:
            indices = [i for i, source in enumerate(self._extra_sources)
                       if self._subtitle_source_key(source.path) == key
                       and source.track.sug_source_id in output_order]
            ordered = sorted((self._extra_sources[i] for i in indices),
                             key=lambda s: output_order[s.track.sug_source_id])
            for i, source in zip(indices, ordered):
                self._extra_sources[i] = source
            for i, track in enumerate(self._all_tracks()):
                if track is active or (
                    active_id and track.sug_source_id == active_id
                    and self._source_path_for_track_index(i) == active_path
                ):
                    self._active_source_index = i
                    break
            self._clear_undo_history()
        self._source_watch_runtime.accept_prepared(preparation)
        self._refresh_source_ui()
        self._refresh_lyrics_panel_source()
        self._property_panel.merge_roles(self._content_role_options())
        self._lyrics_panel.set_role_options(self._merged_role_options())
        if self._timing_track is not None:
            self._preview_panel.set_track(self._timing_track)
        self._sync_extra_tracks_to_preview()
        self._refresh_transport_duration()
        self._margin_check_timer.start()
        self._mark_project_dirty()
        InfoBar.success(
            title=render_text("字幕源已更新"),
            content=(
                render_text("「{name}」已重新分轴，共 {count} 个字幕源。", name=path.name, count=len(axes))
                if primary_slot is not None and file_split and not primary_split
                else render_text("已自动载入 {name} 的最新时间轴。", name=path.name)
                if plan.timing_only
                else render_text("已自动载入 {name} 的最新内容。", name=path.name)
            ),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=3000,
        )
        self._sync_subtitle_source_watcher()

    def _apply_imported_role_preset_choices(self, role_names: list[str]) -> None:
        """Resolve cross-group preset collisions before roles are materialized."""

        from krok_helper.subtitle_render.engine.style.style_semantics import (
            materialize_independent_scheme,
        )

        selected = self._property_panel.choose_role_presets_for_import(role_names)
        if not selected:
            return
        schemes = dict(self._style.custom_style_schemes)
        changed = False
        for role_name, scheme in selected.items():
            if role_name in schemes:
                continue
            schemes[role_name] = materialize_independent_scheme(
                self._style, deepcopy(scheme)
            )
            changed = True
        if not changed:
            return
        style = replace(self._style, custom_style_schemes=schemes)
        self._property_panel.set_style(style)
        self._apply_style(style)

    def load_video(
        self,
        path: Path,
        info: Optional[MediaInfo] = None,
        *,
        generation: Optional[int] = None,
    ) -> Optional[MediaInfo]:
        """加载背景视频，调用 ffprobe 读取分辨率 / 帧率 / 时长。

        视频如果含音频流，会自动用作播放音轨——用户不需要再单独选音频。
        ``info`` 传入预探测结果时跳过内部 ffprobe（工作流交接的后台探测
        路径）；为 ``None`` 时同步探测并维持原有的错误弹窗行为。
        """
        if info is None:
            try:
                info = self._probe(path, render_text("视频"))
            except ProjectTaskCanceled:
                if self._io_scope is not None:
                    raise
                return None
            # 探测是嵌套 I/O：返回后先校验代际再写媒体状态。
            self._assert_assembly_generation(generation)
        if info is None:
            return None
        if info.video_streams == 0:
            fluent_warning(self, render_text("背景视频不可用"), render_text("该文件不含视频流：\n{path}", path=path))
            return None
        old_video = self._video_path
        kept_independent_audio = (
            self._audio_path is not None and self._audio_path != old_video
        )
        self._video_path = path
        self._video_info = info
        if not self._loading_project:
            self._sync_output_size_to_video(info)
        previous = self._background_source
        base = previous if previous and not self._loading_project else BackgroundSource()
        self._background_source = BackgroundSource(kind="video", path=str(path), color=base.color,
                                                   motion=base.motion, media_motion=base.media_motion)
        # Export state belongs to the loaded media model, not to the floating
        # preview window.  Keep it in sync before touching preview widgets: a
        # preview show/layout failure must not leave the export page pointing
        # at the previous video.
        self._prefill_export_output(force_name=not self._loading_project)
        if not self._loading_project:
            self._resolve_unresolved_resource_labels(
                {"背景视频", "背景图片", "背景图片序列", "独立音频"}
            )
        self._preview_panel.set_background_source(self._background_source)
        self._video_settings_panel.set_populated(True)
        self._preview_window.set_media_title(path)
        # A new media timeline starts at 0; the previous playhead must not be
        # re-applied when the preview window is shown again.
        self._preview_window_controller.forget_position()
        self._request_preview_window()
        if not kept_independent_audio:
            # 没有独立音频时沿用视频自带音轨；静音视频则回到无声。
            if info.audio_streams > 0:
                self._audio_path = path
                self._audio_info = info
            else:
                self._audio_path = None
                self._audio_info = None
        self._sync_playback_sources()
        self._sync_audio_action_enabled()
        self._sync_background_panel_state()
        self._refresh_transport_duration()
        self._mark_project_dirty()
        return info

    def _sync_output_size_to_video(self, info: MediaInfo) -> None:
        """Re-evaluate source modes; fixed/custom project settings stay intact."""
        old_size = (self._screen_settings.width, self._screen_settings.height)
        self._set_export_screen_controls(self._screen_settings, video_info=info)
        self._on_export_screen_changed(video_info=info)
        width, height = self._screen_settings.width, self._screen_settings.height
        if (width, height) != old_size:
            InfoBar.info(
                title=render_text("输出尺寸已跟随背景视频"),
                content=render_text("宽度和高度已改为 {width}×{height}；如需其他尺寸请在导出页选择「自定义」。", width=width, height=height),
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=3500,
            )

    def load_background_image(self, path: Path) -> bool:
        try:
            image = self._decode_background_image_offline(Path(path))
        except ProjectTaskCanceled:
            if self._io_scope is not None:
                raise
            return False
        if image is None:
            fluent_warning(self, render_text("背景图片不可用"), render_text("无法读取图片：\n{path}", path=path))
            return False
        source = BackgroundSource(kind="image", path=str(path))
        self._preview_panel.seed_background_image(Path(path), image)
        self._set_non_video_background(source)
        return True

    def load_background_sequence(
        self, first_frame: Path, source_fps: int | float = 60
    ) -> bool:
        pattern, start_number = infer_image_sequence_pattern(first_frame)
        if pattern == first_frame:
            fluent_warning(
                self,
                render_text("图片序列命名无效"),
                render_text("首帧文件名需要以连续编号结尾，例如 frame_0001.png。"),
            )
            return False
        source = BackgroundSource(
            kind="image_sequence",
            path=str(pattern),
            source_fps=normalize_sequence_fps(source_fps),
            sequence_start_number=start_number,
        )
        first_path = background_sequence_frame_path(source, 0) or Path(first_frame)
        try:
            image = self._decode_background_image_offline(Path(first_path))
            if image is not None:
                source = self._with_sequence_length(source)
        except ProjectTaskCanceled:
            if self._io_scope is not None:
                raise
            return False
        if image is None:
            fluent_warning(self, render_text("图片序列不可用"), render_text("无法读取首帧：\n{first_frame}", first_frame=first_frame))
            return False
        self._preview_panel.seed_background_image(Path(first_path), image)
        self._set_non_video_background(source)
        return True

    def _with_sequence_length(self, source: BackgroundSource) -> BackgroundSource:
        count = self._run_project_io(
            lambda: count_image_sequence_frames(source.path, source.sequence_start_number, limit=None),
            label=render_text("读取背景图片"),
        )
        return replace(source, sequence_frame_count=count)

    def _decode_background_image_offline(self, path: Path) -> Optional[QImage]:
        """Decode one background frame on a worker thread (``None`` = unreadable)."""
        try:
            image = self._run_project_io(
                lambda: decode_background_image(path), label=render_text("读取背景图片")
            )
        except ProjectTaskCanceled:
            raise
        except Exception:  # noqa: BLE001 — 损坏/占用按不可用处理
            return None
        if not isinstance(image, QImage) or image.isNull():
            return None
        return image

    def _start_background_image_decode(
        self,
        path: Path,
        callback: Callable[[object], None],
    ) -> None:
        """Off-thread decode entry injected into the preview canvases."""
        runner = getattr(self, "_project_io", None)
        if runner is None:
            callback(decode_background_image(Path(path)))
            return

        def failed(exc: BaseException) -> None:
            logging.getLogger(__name__).debug(
                "背景图片解码失败: path=%s error=%s", path, exc
            )
            # 失败也要回一次 None，画布才会清掉上一张图/解除挂起标记。
            callback(None)

        if runner.submit(
            lambda: decode_background_image(Path(path)),
            on_done=callback,
            on_error=failed,
            timeout_s=_BACKGROUND_IMAGE_TIMEOUT_S,
        ) is None:
            callback(None)

    def set_solid_background(self, color: str) -> None:
        self._set_non_video_background(BackgroundSource(kind="solid", color=color))

    def _set_non_video_background(self, source: BackgroundSource, *, keep_motion: bool = True) -> None:
        if keep_motion and not self._loading_project and self._background_source is not None:
            previous = self._background_source
            source = replace(source, motion=previous.motion, media_motion=previous.media_motion,
                             color=source.color if source.kind == "solid" else previous.color)
        old_video = self._video_path
        old_background = self._background_source
        old_was_video = old_background is not None and old_background.kind == "video"
        self._video_path = None
        self._video_info = None
        if self._audio_path == old_video:
            self._audio_path = None
            self._audio_info = None
        self._background_source = source
        # As with video backgrounds, resolve export state from the model before
        # preview-window work so the two pages cannot diverge on a UI failure.
        self._prefill_export_output()
        if not self._loading_project:
            self._resolve_unresolved_resource_labels(
                {"背景视频", "背景图片", "背景图片序列"}
            )
        self._preview_panel.set_background_source(source)
        self._video_settings_panel.set_populated(True)
        if old_was_video:
            self._sync_playback_sources()
        self._sync_audio_action_enabled()
        self._sync_background_panel_state()
        if source.path:
            self._preview_window.set_media_title(Path(source.path))
        self._request_preview_window()
        self._refresh_transport_duration()
        self._mark_project_dirty()

    def _load_background_payload(
        self, payload: dict, *, generation: Optional[int] = None
    ) -> None:
        kind = str(payload.get("kind") or "solid")
        path = Path(str(payload.get("path"))) if payload.get("path") else None
        raw_fit = str(payload.get("image_fit") or "cover")
        source = BackgroundSource(
            kind=kind if kind in {"video", "image", "image_sequence", "solid"} else "solid",
            path=str(path) if path is not None else None,
            color=str(payload.get("color") or "#000000"),
            source_fps=(
                normalize_sequence_fps(payload["source_fps"])
                if payload.get("source_fps")
                else None
            ),
            sequence_start_number=max(int(payload.get("sequence_start_number") or 0), 0),
            video_offset_ms=int(payload.get("video_offset_ms") or 0),
            image_fit=raw_fit if raw_fit in {"cover", "contain"} else "cover",
            motion=BackgroundMotion.from_dict(payload.get("motion")),
            media_motion=replace(BackgroundMotion.from_dict(payload.get("media_motion")), scenery="none"),
            image_placement=ImagePlacement.from_dict(payload.get("image_placement")).for_source(kind),
        )
        if kind == "video" and path is not None:
            if self._run_project_io(
                lambda: path.is_file(), label=render_text("检查背景视频")
            ):
                # is_file/probe 都是嵌套 I/O：写媒体状态前先校验代际。
                self._assert_assembly_generation(generation)
                self.load_video(path, generation=generation)
                self._assert_assembly_generation(generation)
                self._background_source = source
                self._preview_panel.set_background_source(source)
                self._sync_background_panel_state()
        elif kind == "image" and path is not None:
            if self._run_project_io(
                lambda: path.is_file(), label=render_text("检查背景图片")
            ):
                self._assert_assembly_generation(generation)
                self._set_non_video_background(source, keep_motion=False)
        elif kind == "image_sequence" and path is not None:
            source = self._with_sequence_length(source)
            self._assert_assembly_generation(generation)
            self._set_non_video_background(source, keep_motion=False)
        elif kind == "solid":
            self._set_non_video_background(source, keep_motion=False)

    def load_audio(
        self,
        path: Path,
        info: Optional[MediaInfo] = None,
        *,
        generation: Optional[int] = None,
    ) -> Optional[MediaInfo]:
        """加载独立音轨；用于非视频背景，或覆盖视频背景的音轨。

        视频背景使用独立音频时画面保持播放但静音，只播放这段新音频。
        ``info`` 传入预探测结果时跳过内部 ffprobe（工作流交接的后台
        探测路径）；为 ``None`` 时同步探测并维持原有的错误弹窗行为。
        """
        if info is None:
            try:
                info = self._probe(path, render_text("音频"))
            except ProjectTaskCanceled:
                if self._io_scope is not None:
                    raise
                return None
            self._assert_assembly_generation(generation)
        if info is None:
            return None
        if info.audio_streams == 0:
            fluent_warning(self, render_text("音频不可用"), render_text("该文件不含音频流：\n{path}", path=path))
            return None
        self._audio_path = path
        if not self._loading_project:
            self._resolve_unresolved_resource_labels({"独立音频"})
        self._audio_info = info
        # New audio resets the transport to 0; drop the old resume point.
        self._preview_window_controller.forget_position()
        self._sync_playback_sources()
        self._refresh_transport_duration()
        self._sync_background_panel_state()
        self._mark_project_dirty()
        return info

    def load_media_async(self, path: Path, *, as_video: bool) -> None:
        """工作流「进入下一步」交接入口：后台探测媒体后加载，不阻塞 UI。

        保存完成切到本页后由宿主调用。ffprobe 子进程在 Windows 上启动要
        上百毫秒，是交接链上仅剩的同步重活，这里把探测放到后台线程，
        完成后回 UI 线程调用 :meth:`load_video` / :meth:`load_audio` 并
        携带预探测结果，避免二次探测。探测失败回退为同步加载，沿用
        ``_probe`` 的错误弹窗语义。
        """
        try:
            ffprobe_path = self._resolve_ffprobe_path()
        except ProcessingError as exc:
            fluent_error(self, render_text("无法加载媒体"), localized_processing_message(exc))
            return
        thread = QThread(self)
        worker = _MediaProbeWorker(ffprobe_path, path, as_video)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.probed.connect(self._on_handoff_media_probed)
        # worker.run 结束即 quit，线程对象随之销毁：否则 QThread 在运行中析构。
        worker.probed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._handoff_probe_worker = worker
        self._handoff_probe_thread = thread
        thread.start()

    def _on_handoff_media_probed(
        self, worker: "_MediaProbeWorker", info: Optional[MediaInfo]
    ) -> None:
        if self._handoff_probe_worker is not worker:
            return  # 已有更新的交接请求，丢弃过期探测结果
        self._handoff_probe_worker = None
        self._handoff_probe_thread = None
        if getattr(self, "_closing_window", False):
            return
        if info is None:
            if worker.as_video:
                self.load_video(worker.media_path)
            else:
                self.load_audio(worker.media_path)
            return
        if worker.as_video:
            self.load_video(worker.media_path, info=info)
        else:
            self.load_audio(worker.media_path, info=info)

    def _sync_audio_action_enabled(self) -> None:
        for action in self._audio_menu_actions:
            action.setEnabled(True)

    def _sync_playback_sources(self) -> None:
        """把当前背景画面与可听音频交给播放条（独立音频优先于视频内嵌音轨）。"""
        background = self._background_source
        video_path = (
            self._video_path
            if background is not None and background.kind == "video"
            else None
        )
        self._transport_bar.set_playback_sources(
            video_path=video_path,
            audio_path=self._audio_path,
            video_interlaced=bool(
                self._video_info is not None and self._video_info.is_interlaced
            ),
        )

    @property
    def timing_track(self) -> Optional[TimingTrack]:
        return self._timing_track

    @property
    def video_info(self) -> Optional[MediaInfo]:
        return self._video_info

    @property
    def audio_info(self) -> Optional[MediaInfo]:
        return self._audio_info

    # ------------------------------------------------------------------ helpers

    def _probe(self, path: Path, label: str) -> Optional[MediaInfo]:
        # ffprobe 是外置子进程（杀软/冷盘下可达几十秒）：工具路径在 GUI 线程
        # 解析（只读设置），子进程在 worker 里跑；用户取消 -> 干净的 None。
        try:
            ffprobe_path = self._resolve_ffprobe_path()
            result = self._run_cancelable_io(
                lambda: probe_media(ffprobe_path, path),
                label=render_text("探测{label}", label=label),
                owner="media-probe",
            )
        except ProjectTaskCanceled:
            raise
        except ProcessingError as exc:
            fluent_error(self, render_text("加载{label}失败", label=label), localized_processing_message(exc))
            return None
        except Exception as exc:  # noqa: BLE001
            fluent_error(
                self,
                render_text("加载{label}失败", label=label),
                render_text("无法读取媒体信息：\n{path}\n\n错误：{exc}", path=path, exc=exc),
            )
            return None
        if result is _IO_CANCELED:
            return None
        return result

    def _resolve_ffprobe_path(self) -> str:
        return find_tool("ffprobe", self._resolve_ffmpeg_dir())

    def _refresh_transport_duration(self) -> None:
        roll_plan = self._current_roll_plan()
        active = roll_plan if roll_plan.active else None
        # 段视频沿用普通背景的预览源准备口径；项目帧率变化不重建预览素材。
        self._preview_panel.set_roll_preview_quality(
            self._transport_bar.preview_quality()
        )
        self._preview_panel.set_roll_plan(active)
        self._transport_bar.set_roll_plan(active)
        self._preview_duration_controller.refresh(
            tracks=self._all_tracks(),
            video_info=self._video_info,
            audio_info=self._audio_info,
            tracks_view=self._tracks_view,
            preview_panel=self._preview_panel,
            transport_bar=self._transport_bar,
            roll_plan=roll_plan if roll_plan.active else None,
        )
        self._refresh_audio_visualizer()
        self._property_panel.refresh_roll_context()

    def _refresh_audio_visualizer(self) -> None:
        """按当前设置、音频与前黑时间线准备预览用的音频可视化（后台分析）。"""
        if not hasattr(self, "_preview_panel") or getattr(self, "_closing_window", False):
            return
        from krok_helper.subtitle_render.engine.visualizer.scene import (
            IMPLEMENTED_PRESETS,
            config_for_background,
            visualizer_audio_path,
        )

        config = config_for_background(
            self._project_document.audio_visualizer, self._background_source, self._video_path
        )
        audio = None
        if (self._audio_path is not None and config is not None and config.enabled
                and config.normalized().preset in IMPLEMENTED_PRESETS):
            separate_audio = self._audio_path if self._audio_path != self._video_path else None
            audio = visualizer_audio_path(self._background_source, self._video_path, separate_audio)
        if audio is None:
            self._audio_visualizer_request = self._audio_visualizer_running = None
            self._audio_visualizer_generation = getattr(self, "_audio_visualizer_generation", 0) + 1
            self._preview_panel.set_audio_visualizer(None)
            return
        roll_plan = self._current_roll_plan()
        start_ms = roll_plan.pre_ms if roll_plan.active else 0
        # Use the same ceiling as export, including when the decoder reports a longer tail.
        end_ms = roll_plan.main_end_ms if roll_plan.active else self._current_export_duration_ms() or None
        request = (config.normalized(), str(audio), start_ms, end_ms)
        if request == getattr(self, "_audio_visualizer_request", None):
            return
        analysis = (str(audio), config.analysis_params())
        if analysis == getattr(self, "_audio_visualizer_running", None):
            # 同一首歌的分析还在进行（例如正在拖动位置）：等它完成后再按最新设置准备，
            # 不为每一步各开一个线程。
            self._audio_visualizer_waiting = True
            return
        self._audio_visualizer_running, self._audio_visualizer_waiting = analysis, False
        self._audio_visualizer_request = request
        self._audio_visualizer_generation = getattr(self, "_audio_visualizer_generation", 0) + 1
        thread = QThread(self)
        worker = _AudioVisualizerPrepareWorker(
            self._audio_visualizer_generation, config=config, audio_path=audio, start_ms=start_ms, end_ms=end_ms,
            ffmpeg_dir=self._resolve_ffmpeg_dir(),
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_audio_visualizer_prepared)
        worker.done.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(lambda task=thread: self._forget_audio_visualizer_task(task))
        thread.start()
        # 无父 worker 需要显式持有引用，否则会在运行中被回收（同前黑重算任务）。
        tasks = getattr(self, "_audio_visualizer_tasks", [])
        tasks.append((thread, worker))
        self._audio_visualizer_tasks = tasks

    def _forget_audio_visualizer_task(self, thread) -> None:
        self._audio_visualizer_tasks = [
            pair for pair in getattr(self, "_audio_visualizer_tasks", []) if pair[0] is not thread
        ]

    def _on_audio_visualizer_prepared(self, generation: int, scene: object, error: object) -> None:
        if generation != getattr(self, "_audio_visualizer_generation", 0):
            return  # 设置或音频已变，丢弃过期结果
        self._audio_visualizer_running = None
        waiting = getattr(self, "_audio_visualizer_waiting", False)
        self._audio_visualizer_waiting = False
        if waiting and error is not None:  # 旧设置的错误不必报告，最新设置会自己得出结果
            self._audio_visualizer_request = None
            self._refresh_audio_visualizer()
            return
        if error is not None:
            self._audio_visualizer_request = None
            self._preview_panel.set_audio_visualizer(None)
            InfoBar.warning(
                title=render_text("音频可视化"),
                content=localized_processing_message(error),
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=6000,
            )
            return
        self._preview_panel.set_audio_visualizer(scene)
        if waiting:
            self._refresh_audio_visualizer()

    def _apply_style(self, style: Style) -> None:
        previous = self._style
        style = ensure_page_layout_defaults(style)
        paint_only = previous is not style and _paint_only_style_delta(previous, style)
        # 渲染专属动画（唱字档位 / 扫字线参数）与「窗口不动」的出入场类型切换：
        # 不进余白检查、不重算轨道把手，布局计划按签名复用（唱字/扫字线字段
        # 已从歌词布局签名剔除，逐行动画样式由 rebind 刷新进 IR）。
        anim_lightweight = previous is not style and (
            _style_delta_only_in(
                previous, style, _RENDER_ONLY_ANIM_STYLE_FIELDS
            )
            or (
                _style_delta_only_in(previous, style, _ANIM_TYPE_STYLE_FIELDS)
                and _animation_windows_unchanged(
                    previous, style, tuple(self._all_tracks())
                )
            )
        )
        old_capacities = {
            "default": max(len(previous.line_alignments), 1),
            **{
                layout.layout_id: max(len(layout.line_alignments), 1)
                for layout in previous.layouts
                if layout.layout_id
            },
        }
        new_ids = {
            "default",
            *(layout.layout_id for layout in style.layouts if layout.layout_id),
        }
        shrunk = [
            layout_id
            for layout_id, old_capacity in old_capacities.items()
            if layout_id in new_ids
            and layout_capacity(style, layout_id) < old_capacity
        ]
        self._style = style
        affected_pages = 0
        added_pages = 0
        track_indices: tuple[int, ...] = ()
        tracks_before: tuple[TimingTrack, ...] = ()
        role_remap = self._consume_pending_role_remap()
        role_remap_applied = False
        song_change = ()
        if role_remap is not None:
            from krok_helper.subtitle_render.domain.audio_visualizer import remap_song_roles

            visualizer = getattr(getattr(self, "_project_document", None), "audio_visualizer", None)
            if visualizer is not None:
                remapped = remap_song_roles(visualizer, role_remap)
                if remapped is not visualizer:
                    song_change = (visualizer, remapped)
                    self._property_panel.set_audio_visualizer_state(remapped)
                    self._apply_audio_visualizer(remapped)
                    role_remap_applied = True
            # 角色改名 / 删除必须连同内容里的引用一起改，否则那些句子会指向
            # 一个已经不在方案表里的名字：渲染回落默认，名字却仍被
            # ``role_options`` 反推出来，界面上就多出一个幽灵角色。
            tracks = self._all_tracks()
            track_indices = tuple(range(len(tracks)))
            tracks_before = tuple(deepcopy(track) for track in tracks)
            for track in tracks:
                if remap_track_role_labels(track, role_remap):
                    role_remap_applied = True
            remapped_overlays: list[TitleOverlay] = []
            overlays_remap_changed = False
            for title in style.title_overlays:
                remapped_title = remap_title_char_role_labels(title, role_remap)
                title_changed = remapped_title is not None
                if remapped_title is None:
                    remapped_title = title
                scheme_name = remapped_title.scheme_name
                if scheme_name is not None and scheme_name in role_remap:
                    # 方案改名/删除连带标题条目的基础配色引用（删除 → None
                    # 回落内置「标题」方案）。
                    remapped_title = replace(
                        remapped_title,
                        scheme_name=role_remap.get(scheme_name),
                    )
                    title_changed = True
                remapped_overlays.append(remapped_title)
                overlays_remap_changed |= title_changed
            if overlays_remap_changed:
                style = replace(style, title_overlays=remapped_overlays)
                self._style = style
                role_remap_applied = True
            scanline_style = remap_scanline_role_reference(style, role_remap)
            if scanline_style is not None:
                # 扫字线「复用角色配色」按名字引用角色：改名连带改写，删除
                # 连模式一起回退「单独颜色」（见 remap_scanline_role_reference）。
                style = scanline_style
                self._style = style
                role_remap_applied = True
            appearance_style = remap_appearance_role_references(
                style, role_remap
            )
            if appearance_style is not None:
                # 指示灯/音量柱「复用配色方案」同一条维护链：改名连带改写；
                # 删除保留悬空引用（下拉展示幽灵条目，渲染回退 auto 口径）。
                style = appearance_style
                self._style = style
                role_remap_applied = True
            particle_style = remap_particle_role_reference(style, role_remap)
            if particle_style is not None:
                # 粒子颜色「复用配色方案」与扫字线同一条维护链：改名连带改写，
                # 删除连模式一起回退「单独颜色」。
                style = particle_style
                self._style = style
                role_remap_applied = True
            if not role_remap_applied:
                track_indices = ()
                tracks_before = ()
        if shrunk:
            # 只有缩容重排会改轨道，也只有那条路径需要轨道撤销快照。全轨深拷贝
            # 是 O(全部行×全部字符)，绝不能挂在每次样式微调的必经路径上。
            tracks = self._all_tracks()
            if not track_indices:
                track_indices = tuple(range(len(tracks)))
                tracks_before = tuple(deepcopy(track) for track in tracks)
            for layout_id in shrunk:
                for track in tracks:
                    affected, added = reflow_pages_for_layout_capacity(
                        track, style, layout_id
                    )
                    affected_pages += affected
                    added_pages += added
        self._property_panel.set_style(style)
        if paint_only or anim_lightweight:
            # 颜色/填充与渲染专属动画不参与歌词排版；让后台按完整布局签名
            # 复用整轨计划。签名仍是正确性闸门，连续调节中若夹入字体/布局
            # 变化，面板会把 scope 复位为 None，自动回落全量重排。
            self._property_panel.mark_style_relayout_scope("paint")
        elif previous is not style:
            # 其余样式编辑都是布局输入变化（字号/边距/行数/对齐……）：
            # 轨道内容未变、字符文本与时间不变——行级摆放字段随 layout
            # 差分载荷原位更新，闸门放宽布局签名（P6）。
            self._property_panel.mark_style_relayout_scope("layout")
        self._remember_style_preferences(previous, style)
        self._refresh_preview_style_soon()
        # Lightweight animation edits skip the display-window task below, but
        # timeline character blocks must still receive the new effective style.
        if paint_only or anim_lightweight:
            self._tracks_view.set_style(style)
        # 角色在属性面板中新建 / 重命名 / 删除时，同步逐字符编辑器的可选项。
        self._lyrics_panel.set_role_options(self._merged_role_options())
        if role_remap_applied and not self._title_source_active:
            # 改名 / 删除会把轨道里的角色标签就地改写，但歌词表的角色列只在
            # set_track / 行刷新时重写文字。不补这一步，被删角色会一直留在
            # 「角色」列里（色点窄刷新只重画图标，不碰文字）。
            self._lyrics_panel.refresh_role_labels()
        # 标题条目数 / 名称变化（增删、改名、撤销重做）才需要刷新字幕源下拉；
        # 启用开关不再增删下拉行（禁用条目仍可选中编辑逐字角色）。
        if self._title_source_names(previous) != self._title_source_names(style):
            self._clamp_active_title_index()
            self._refresh_source_ui()
        if self._title_source_active:
            self._refresh_lyrics_panel_source()
        # 提前入场/延迟退场等布局参数会改行显示窗口 → 同步轨道把手数据。
        # 但纯改配色既不会移动显示窗口，也不会改变余白告警（两者只依赖时间轴、
        # 布局和字体）。这两项在真实工程上要各花几百毫秒的界面线程时间——实测
        # 一条 41 行 + 一条 15 行、共 172 条注音的曲目，轨道窗口重算 599ms、
        # 余白检查 118ms——是改色时窗口卡住的主因，纯上色时直接跳过。
        # 渲染专属动画（唱字档位 / 扫字线参数 / 窗口不动的出入场类型切换）同理。
        if not (paint_only or anim_lightweight):
            self._schedule_tracks_view_window_refresh()
            self._margin_check_timer.start()
        self._schedule_persisted_state_save()
        self._mark_project_dirty()
        # 调用方预先改写过 self._style 的路径（如导出高度重算）不入撤销栈；
        # 撤销/重做恢复期间的样式回流（补建配色方案等修复性副作用）同样不入栈。
        if previous is not style and not self._in_history_restore:
            if affected_pages or role_remap_applied:
                tracks_after = tuple(
                    deepcopy(track) for track in self._all_tracks()
                )
                self._undo_stack.append(
                    (
                        "style_tracks",
                        style_to_dict(previous),
                        style_to_dict(style),
                        track_indices,
                        tracks_before,
                        tracks_after,
                        *song_change,
                    )
                )
                del self._undo_stack[:-_UNDO_STACK_LIMIT]
                self._redo_stack.clear()
            else:
                self._record_style_undo(previous, style)
        if affected_pages:
            InfoBar.warning(
                title=render_text("布局行数已缩小"),
                content=(
                    render_text("{affected_pages} 个引用页面已按新容量自动重排", affected_pages=affected_pages)
                    + (render_text("，新增 {added_pages} 页", added_pages=added_pages) if added_pages else "")
                    + "。"
                ),
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=5000,
            )

    _STYLE_UNDO_MERGE_WINDOW_S = 1.2
    """同一批字段的连续样式微调（spin 连点 / 文本逐字输入）合并为一条撤销记录。"""

    @staticmethod
    def _style_diff_paths(old: object, new: object, prefix: str = "", depth: int = 3) -> set[str]:
        """两份样式快照的差异路径（如 ``custom_style_schemes.标题.font_size_px``）。

        只下钻 dict（层数受限），列表等按叶子整体比较——签名用于「同一控件的
        连续微调」合并判定，精确到字段即可。
        """
        if not (isinstance(old, dict) and isinstance(new, dict) and depth > 0):
            return {prefix} if old != new else set()
        paths: set[str] = set()
        for key in set(old) | set(new):
            if old.get(key) == new.get(key):
                continue
            child_prefix = f"{prefix}.{key}" if prefix else str(key)
            paths |= SubtitleRenderWindow._style_diff_paths(
                old.get(key), new.get(key), child_prefix, depth - 1
            )
        return paths

    def _finish_style_edit(self) -> None:
        """A completed gesture must not merge with the next adjustment."""
        if self._undo_stack and self._undo_stack[-1][0] == "style":
            self._undo_stack[-1] = (*self._undo_stack[-1][:4], float("-inf"))

    def _record_style_undo(self, previous: Style, current: Style) -> None:
        """字体/布局等属性面板编辑入撤销栈（Ctrl+Z / Ctrl+Y）。"""
        old_payload = style_to_dict(previous)
        new_payload = style_to_dict(current)
        if old_payload == new_payload:
            return
        changed = frozenset(self._style_diff_paths(old_payload, new_payload))
        now = time.monotonic()
        top = self._undo_stack[-1] if self._undo_stack else None
        if (
            top is not None
            and top[0] == "style"
            and self._style_change_paths_mergeable(top[3], changed)
            and now - top[4] <= self._STYLE_UNDO_MERGE_WINDOW_S
        ):
            # 合并：保留最早的旧值，滚动更新新值与时间戳。
            if top[1] == new_payload:
                self._undo_stack.pop()
            else:
                self._undo_stack[-1] = ("style", top[1], new_payload, changed, now)
        else:
            self._undo_stack.append(("style", old_payload, new_payload, changed, now))
            del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()

    def _restore_style(self, payload: object) -> bool:
        """把撤销/重做快照套回全局样式（不再录制新的撤销记录）。"""
        if not isinstance(payload, dict):
            return False
        style = style_from_dict(payload)
        previous = self._style
        # 撤销/重做会把方案表整体换回旧快照，但角色注册表不在快照里。
        # 按方案表键差补删注册项：新建撤销后不留幽灵角色，删除撤销后
        # 导航 / 歌词角色下拉也能重新看到恢复出来的角色。
        current_schemes = set(previous.custom_style_schemes)
        restored_schemes = set(style.custom_style_schemes)
        self._property_panel.apply_role_registry_delta(
            added=[
                name
                for name in style.custom_style_schemes
                if name in restored_schemes - current_schemes
                and name != TITLE_SCHEME_NAME
            ],
            removed=[
                name
                for name in previous.custom_style_schemes
                if name in current_schemes - restored_schemes
                and name != TITLE_SCHEME_NAME
            ],
        )
        self._style = style
        self._remember_style_preferences(previous, style)
        self._property_panel.set_style(style)
        self._selected_scheme_key = self._property_panel.current_scheme_key()
        self._lyrics_panel.set_role_options(self._merged_role_options())
        # 撤销/重做属于外部灌入：显式 sticky FULL，防抖窗口内后续局部
        # mark 不得把它掩盖成局部刷新。
        self._property_panel.mark_style_relayout_full()
        # 撤销/重做是离散动作：停掉防抖计时器后即时重刷，不给过期触发留窗口。
        self._apply_preview_style_now()
        self._clamp_active_title_index()
        self._refresh_source_ui()
        if self._title_source_active:
            self._refresh_lyrics_panel_source()
        # 轨道把手窗口重算挪后台：撤销/重做是高频交互，冷缓存时整轨排版
        # ~180ms 全在界面线程（把手本来就是晚到几百毫秒也无感的展示件）。
        self._refresh_tracks_view_windows_async()
        self._margin_check_timer.start()
        self._schedule_persisted_state_save()
        self._mark_project_dirty()
        return True

    def _restore_style_and_tracks(
        self, style_payload: object, indices: object, tracks: object
    ) -> bool:
        if (
            not isinstance(style_payload, dict)
            or not isinstance(indices, tuple)
            or not isinstance(tracks, tuple)
            or len(indices) != len(tracks)
            or any(
                not isinstance(index, int) or not isinstance(track, TimingTrack)
                for index, track in zip(indices, tracks)
            )
        ):
            return False
        if any(self._track_by_index(index) is None for index in indices):
            return False
        if not self._restore_style(style_payload):
            return False
        for index, track in zip(indices, tracks):
            self._set_track_by_index(index, deepcopy(track))
        self._refresh_after_track_structure_changed()
        return True

    @staticmethod
    def _display_override_rows(track: Optional[TimingTrack]) -> Optional[list]:
        """采集逐行显示/隐藏覆盖：与 ``track.lines`` 对齐，无覆盖的行为 None。"""
        if track is None:
            return None
        rows = [
            (
                [line.display_start_override_ms, line.display_end_override_ms]
                if line.display_start_override_ms is not None
                or line.display_end_override_ms is not None
                else None
            )
            for line in track.lines
        ]
        return rows if any(row is not None for row in rows) else None

    @staticmethod
    def _animation_override_rows(track: Optional[TimingTrack]) -> Optional[list]:
        """采集逐行动画覆盖；全部继承全局时不写项目字段。"""
        if track is None:
            return None
        rows = [line_animation_override_to_dict(line.animation_override) for line in track.lines]
        return rows if any(row is not None for row in rows) else None

    @staticmethod
    def _guide_symbol_rows(track: Optional[TimingTrack]) -> Optional[list]:
        if track is None:
            return None
        rows = [guide_symbol_to_dict(line.guide_symbol) for line in track.lines]
        return rows if any(row is not None for row in rows) else None

    @staticmethod
    def _inline_guide_symbol_rows(track: Optional[TimingTrack]) -> Optional[list]:
        if track is None:
            return None
        rows = [
            {
                str(index): guide_symbol_to_dict(symbol)
                for index, symbol in sorted(line.inline_guide_symbols.items())
                if 0 <= index < len(line.chars) and guide_symbol_has_visual(symbol)
            }
            or None
            for line in track.lines
        ]
        return rows if any(row is not None for row in rows) else None

    # ------------------------------------------------------- 副字幕源（N3 多歌词文件）

    def _warn_unmatched_hidden_lines(self, name: str, count: int) -> None:
        if count:
            fluent_warning(
                self,
                render_text("部分隐藏设置未应用"),
                render_text(
                    "「{name}」中有 {count} 句隐藏字幕无法唯一匹配，已跳过这些设置。",
                    name=name, count=count,
                ),
            )

    def _apply_extra_subtitle_sources(
        self,
        payload: object,
        *,
        generation: Optional[int] = None,
        sug_snapshots: dict[Path, SugSnapshot] | None = None,
    ) -> None:
        """从项目快照 / N3 导入恢复副字幕源（含每行布局与逐字角色）。

        解析与基线深拷贝是这条链上的重活：整批交给工作线程，GUI 只做装配。
        """
        specs = self._extra_source_load_specs(payload)
        loaded = (
            self._run_project_io(
                lambda: self._load_extra_source_tracks(specs, sug_snapshots or {}),
                label=render_text("加载副字幕"),
            )
            if specs
            else []
        )
        # 解析是嵌套 I/O：返回后先校验代际，再清空/写入副源列表。
        if generation is not None:
            self._assert_project_generation(generation)
        self._extra_sources = []
        self._active_source_index = 0
        self._active_title_index = None
        for spec, track, source_baseline in loaded:
            path = spec["path"]
            item = spec["item"]
            self._pump_load_events()
            # 主字幕路径的 watch 基线已在加载主字幕时设置；这里只给独立
            # 路径的副源建立基线，避免后写的副源覆盖主槽位的键。
            if not (
                self._subtitle_path is not None
                and self._subtitle_source_key(path)
                == self._subtitle_source_key(self._subtitle_path)
            ):
                self._set_subtitle_source_baseline(
                    path, source_baseline if track.source_line_group is not None else track
                )
            applied = apply_track_project_data(track, self._style, item)
            name = str(item.get("name") or "").strip() or path.stem
            self._warn_unmatched_hidden_lines(name, applied.unmatched_hidden_lines)
            self._extra_sources.append(
                ExtraSubtitleSource(
                    name=name,
                    path=path,
                    track=track,
                    sug_axis_singer_ids=spec["axis_singer_ids"],
                    source_baseline=source_baseline,
                )
            )
        # 延迟装配副字幕时，用户可能已调整过顺序；只追加新角色，再刷新歌词菜单。
        self._property_panel.merge_roles(self._content_role_options())
        self._refresh_source_ui()
        if (
            not self._title_source_active
            and self._active_source_index == 0
            and getattr(self._lyrics_panel, "_track", None) is self._timing_track
        ):
            # 活动源仍是主字幕、表格已经是同一 track（装配在副源之前统一建过）：
            # 不再整表重建，只刷新角色下拉。
            self._lyrics_panel.set_role_options(self._merged_role_options())
        else:
            self._refresh_lyrics_panel_source(yield_cb=self._pump_load_events)
        self._sync_extra_tracks_to_preview()
        self._refresh_transport_duration()
        self._sync_subtitle_source_watcher()

    def _extra_source_load_specs(self, payload: object) -> list[dict]:
        """Collect per-source load settings on the GUI thread (pure data only)."""
        specs: list[dict] = []
        if not isinstance(payload, list):
            return specs
        for item in payload:
            if not isinstance(item, dict):
                continue
            path_text = str(item.get("path") or "").strip()
            if not path_text:
                continue
            settings = self._saved_loading_settings(item)
            axis_ids_raw = item.get("sug_axis_singer_ids")
            axis_singer_ids = (
                frozenset(
                    str(value).strip()
                    for value in axis_ids_raw
                    if str(value).strip()
                )
                if isinstance(axis_ids_raw, list)
                else None
            )
            specs.append(
                {
                    "path": Path(path_text),
                    "item": item,
                    "settings": settings,
                    "software_compensation_ms": _resolve_compensation_ms(
                        settings.apply_sug_export_compensation
                    ),
                    "axis_singer_ids": axis_singer_ids,
                }
            )
        return specs

    def _load_extra_source_tracks(
        self, specs: list[dict], sug_snapshots: dict[Path, SugSnapshot]
    ) -> list[tuple]:
        """Parse every extra source off the GUI thread; bad sources are skipped."""
        loaded: list[tuple] = []
        for spec in specs:
            path = spec["path"]
            try:
                snapshot = sug_snapshots.get(path)
                if snapshot is None and not path.is_file():
                    continue
                source_id = spec["item"].get("sug_source_id")
                if path.suffix.lower() == ".sug":
                    track = self._subtitle_source_loader.load_sug(
                        path,
                        software_compensation_ms=spec["software_compensation_ms"],
                        singer_filter=spec["axis_singer_ids"],
                        singer_guide_each_line=spec["settings"].sug_singer_guide_each_line,
                        source_id=tuple(source_id) if source_id is not None else None,
                        snapshot=snapshot,
                    )
                else:
                    track = self._subtitle_source_loader.load_file(
                        path,
                        software_compensation_ms=spec["software_compensation_ms"],
                        keep_singer_label_text=spec["settings"].keep_singer_label_text,
                    )
            except Exception:  # noqa: BLE001 — 单个副源坏了不阻塞项目打开
                continue
            whole_track = track
            try:
                track = select_source_line_group(
                    track, source_line_group_from_dict(spec["item"].get("source_line_group"))
                )
            except ValueError as exc:
                raise ValueError(render_text("无法恢复副字幕分轨「{name}」：{exc}", name=path.name, exc=exc)) from exc
            loaded.append((spec, track, deepcopy(whole_track)))
        return loaded

    def _all_tracks(self) -> list[TimingTrack]:
        return self._project_document.tracks()

    def _extra_track_list(self) -> list[TimingTrack]:
        return [source.track for source in self._extra_sources]

    def _active_track(self) -> Optional[TimingTrack]:
        """歌词列表当前显示的 track（0 = 主字幕）。"""
        index = max(int(self._active_source_index), 0)
        return self._project_document.track_at(index) or self._timing_track

    @property
    def _title_source_active(self) -> bool:
        """歌词列表当前是否显示某个标题条目（只读，写 ``_active_title_index``）。"""
        return self._active_title_index is not None

    @staticmethod
    def _title_source_names(style: Style) -> list[str]:
        """标题条目在字幕源下拉里的显示名（识别结构变化的签名）。"""
        return [overlay.name or render_text("标题") for overlay in style.title_overlays]

    def _clamp_active_title_index(self) -> None:
        """条目被删除 / 撤销后修正越界的活动标题下标。"""
        if self._active_title_index is None:
            return
        if not 0 <= self._active_title_index < len(self._style.title_overlays):
            self._active_title_index = None

    def _active_title_overlay(self) -> Optional[TitleOverlay]:
        index = self._active_title_index
        overlays = self._style.title_overlays
        if index is None or not 0 <= index < len(overlays):
            return None
        return overlays[index]

    def _visualizer_context(self) -> TitleContext:
        context = self._title_context(include_lyrics=False)
        if self._audio_info is not None and self._audio_info.duration > 0:
            # Video or lyrics can outlive the song. Layer intervals use the audio clock.
            end = context.lead_in_ms + round(self._audio_info.duration * 1000)
            return replace(context, duration_ms=min(context.duration_ms or end, end))
        return context

    def _title_context(self, *, include_lyrics: bool = True) -> TitleContext:
        """标题页显示的歌词、时长和背景；时间都换到标题的时间轴上。"""
        plan = self._current_roll_plan()
        return TitleContext(
            track=self._timing_track if include_lyrics else None,
            duration_ms=self._title_content_duration_ms(),
            lyrics=self._lyric_spans(plan.lyric_shift_ms) if include_lyrics else (),
            playhead_ms=self._transport_bar.current_time_ms,
            background=self._background_source,
            lead_in_ms=plan.pre_ms,
            ffmpeg_dir=self._resolve_ffmpeg_dir(),
        )

    def _lyric_spans(self, shift_ms: int) -> tuple[tuple[int, int], ...]:
        """各字幕轨每行从入场动画开始到退场动画结束的时间，与字幕轨道的把手同源。"""
        measured = self._tracks_view.source_display_windows()
        spans = []
        for index, track in enumerate(self._all_tracks()):
            style = style_for_track(self._style, track)
            windows = measured[index] if index < len(measured) else {}
            # 刚打开工程时排版还没算完，先用不避让的显示时段，算完会再刷新一次。
            windows = windows or single_line_display_windows(track, style)
            shift = shift_ms + style.timing_offset_ms
            spans.extend((max(begin + shift, 0), end + shift) for begin, end in windows.values())
        return tuple(spans)

    def _refresh_preview_style_soon(self) -> None:
        """纯尾沿防抖：每次样式变化只重置计时器，停手后才渲最后一版。"""
        self._preview_style_refresh_timer.start()

    def _flush_preview_style(self) -> None:
        self._property_panel.flush_title_text()
        if self._preview_style_refresh_timer.isActive():
            self._apply_preview_style_now()

    def _apply_preview_style_now(self) -> None:
        self._preview_style_refresh_timer.stop()
        # 标题条目编辑走局部重排（歌词布局计划按签名复用）；其余全量。
        relayout_scope = self._property_panel.take_style_relayout_scope()
        self._preview_panel.set_style(self._style, relayout_scope=relayout_scope)
        self._lyrics_panel.set_style(self._style)

    def _title_content_duration_ms(self) -> int:
        """标题自定义窗口默认结束时间的时长口径（与预览/导出一致）。"""
        roll_plan = self._current_roll_plan()
        if roll_plan.active:
            return int(roll_plan.content_end_ms)
        return self._preview_duration_controller.resolve_duration_ms(
            self._all_tracks(),
            video_info=self._video_info,
            audio_info=self._audio_info,
        )

    def _project_title_layout_reference(self, name: str) -> dict:
        """按名把标题布局引用解析进当前工程目录（与新建工程物化同口径）。

        找不到时先回落目录里的出厂「タイトル左上」；连它都不在则回落稳定
        悬空引用（渲染与标题下拉按既有口径回退出厂外观）——不往目录里补种
        条目，也不留会被新增布局接管的悬空正数。
        """

        for position, layout in enumerate(self._style.layouts, start=1):
            if layout.name == name:
                return {"layout_index": position}
        for position, layout in enumerate(self._style.layouts, start=1):
            if layout.name == TITLE_LAYOUT_NAME:
                return {"layout_index": position}
        return {"layout_index": DANGLING_TITLE_LAYOUT_INDEX}

    def _new_title_entry_defaults(self) -> TitleOverlay:
        """新增标题条目套用应用偏好（启用/布局/淡入淡出/显示时段）。

        布局引用按**名字**解析到当前工程目录：偏好的 index 基于冻结旧库，
        直接复制会指错条目（或指到 index 0 的全局默认布局）。
        """
        base = replace(
            TitleOverlay(),
            **{
                field: value
                for field in _TITLE_PREFERENCE_FIELDS
                if (value := getattr(
                    self._preferred_title_for_preferences(self._app_default_style),
                    field,
                )) is not None
            }
        )
        preferred = self._preferred_title_for_preferences(self._app_default_style)
        if preferred.own_layout is not None:
            own_layout = rescale_preset_layout(
                preferred.own_layout,
                self._app_default_style.layout_reference_height,
                self._style.layout_reference_height,
            )
            return replace(base, layout_index=None, own_layout=own_layout)
        name = self._new_project_title_layout_name
        if not name and 1 <= int(preferred.layout_index or 0) <= len(
            self._app_default_style.layouts
        ):
            name = self._app_default_style.layouts[
                int(preferred.layout_index) - 1
            ].name
        if not name:
            return base
        return replace(base, **self._project_title_layout_reference(name))

    def _remembered_title_window_fades(self) -> tuple[int, int]:
        """新建自定义时间段的默认淡入淡出（应用偏好记忆的标题淡入淡出）。"""
        preferred = self._preferred_title_for_preferences(self._app_default_style)
        return int(preferred.fade_in_ms), int(preferred.fade_out_ms)

    def _sync_title_scheme_reference(self, title: TitleOverlay) -> TitleOverlay:
        """整条标题被同一个逐字角色覆盖时，把配色引用同步成那个角色。

        标题的基础配色引用只对「没有逐字角色」的单元格生效。逐字角色把每个
        单元格都占满之后，旧引用对颜色已经完全不起作用——卡片还显示它，
        用户就会在那个方案上改配色/装饰却看不到任何变化（卡片状态与渲染
        结果脱节）。这里按实际生效的名字回写，卡片、`编辑配色` 跳转和渲染
        结果重新指向同一个方案。
        """
        label = title_uniform_role_label(
            title.text_template, title.char_role_labels
        )
        if not label or label == TITLE_SCHEME_NAME:
            return title
        if label not in self._style.custom_style_schemes:
            return title
        if title.scheme_name == label:
            return title
        return replace(title, scheme_name=label)

    def _replace_active_title_overlay(self, title: TitleOverlay) -> None:
        index = self._active_title_index
        if index is None or not 0 <= index < len(self._style.title_overlays):
            return
        overlays = list(self._style.title_overlays)
        overlays[index] = self._sync_title_scheme_reference(title)
        self._property_panel.set_style(
            replace(self._style, title_overlays=overlays),
            emit=True,
        )
        # 标题条目替换属于仅标题变化：走 "titles" 局部重排。
        self._property_panel.mark_style_relayout_scope("titles")

    def _title_source_start(self) -> Optional[int]:
        """字幕源下拉里第一个标题条目的下标；无主字幕时不显示标题源。"""
        if self._timing_track is None:
            return None
        return len(self._extra_sources) + 1

    def _primary_axis_group_name(self) -> Optional[str]:
        """主字幕槽位对应的 SUG 主分组名；未分轴 / 未知返回 ``None``。"""
        name = str(self._project_document.subtitle_axis_name or "").strip()
        return name or None

    def _primary_source_label(self) -> str:
        """主字幕在字幕源下拉 / 时间卡片里的显示名：分轴时附上主分组名。"""
        name = self._primary_axis_group_name()
        return render_text("主字幕（{name}）", name=name) if name else render_text("主字幕")

    def _refresh_source_ui(self) -> None:
        """刷新歌词面板的字幕源下拉；无主字幕时隐藏。"""
        self._refresh_layout_canvas()
        self._push_timing_context()
        if self._timing_track is None:
            self._active_source_index = 0
            self._active_title_index = None
            self._lyrics_panel.set_sources([], 0)
            return
        names = [self._primary_source_label()] + [
            source.name for source in self._extra_sources
        ]
        names.extend(self._title_source_names(self._style))
        self._active_source_index = max(
            0, min(self._active_source_index, len(self._extra_sources))
        )
        active_index = self._active_source_index
        start = self._title_source_start()
        if (
            self._active_title_index is not None
            and start is not None
            and 0 <= self._active_title_index < len(self._style.title_overlays)
        ):
            active_index = start + self._active_title_index
        replaceable_indices = {0}
        removable_indices: set[int] = set()
        for index, source in enumerate(self._extra_sources, start=1):
            # 分组副轴绑定在主字幕的 .sug 分组计划上：不能单独换文件，也
            # 不单独移除（随主轴替换或 .sug 分组变化整体增删）。
            if source.sug_axis_singer_ids is None:
                replaceable_indices.add(index)
                removable_indices.add(index)
            elif self._is_appended_sug(source):
                removable_indices.add(index)
        self._lyrics_panel.set_sources(
            names,
            active_index,
            removable_indices=removable_indices,
            replaceable_indices=replaceable_indices,
        )

    def _push_timing_context(self) -> None:
        """把字幕轴上下文推给时间卡片（主字幕 + 副源；标题轴不进）。"""

        follows: list[bool] = [True]
        override_views: list[dict | None] = [None]
        for source in self._extra_sources:
            timing = source.track.display_timing
            follows.append(bool(timing.follow_main))
            override_views.append(
                dict(timing.overrides) if timing.overrides else None
            )
        self._property_panel.set_timing_context(
            [self._primary_source_label()]
            + [source.name for source in self._extra_sources],
            follows,
            override_views,
        )

    def _on_track_timing_changed(self, scope_index: int, changes: dict) -> None:
        """时间卡片按轴编辑落地：写副轴 display_timing，快照进撤销。"""

        index = int(scope_index)
        if index <= 0 or index > len(self._extra_sources):
            return
        timing_fields = dict(changes)

        def apply(target: TimingTrack) -> None:
            timing = target.display_timing
            if "__follow_main__" in timing_fields:
                follow = bool(timing_fields["__follow_main__"])
                timing.overrides.clear()
                if follow:
                    timing.follow_main = True
                else:
                    # 关闭跟随：快照主轴当前时间卡片值，数值连续可接着改。
                    timing.follow_main = False
                    timing.overrides.update(
                        {
                            field: getattr(self._style, field)
                            for field in TRACK_TIMING_FIELDS
                        }
                    )
                return
            timing.overrides.update(
                {
                    field: value
                    for field, value in timing_fields.items()
                    if field in TRACK_TIMING_FIELDS
                }
            )

        mutation = self._project_document.mutate_track(index, apply)
        if mutation is not None and mutation.changed:
            self._record_track_mutation(mutation)
        self._push_timing_context()
        self._sync_extra_tracks_to_preview()
        self._refresh_tracks_view_windows()
        self._refresh_preview_style_soon()
        self._mark_project_dirty()

    def _refresh_lyrics_panel_source(self, *, yield_cb=None) -> None:
        """把当前选中源的行喂给歌词列表。"""
        self._refresh_layout_canvas()
        if self._title_source_active:
            title = self._active_title_overlay()
            if title is not None and self._timing_track is not None:
                title = drop_hidden_title_rows(title, self._timing_track)
                title = replace(
                    title,
                    text_template=resolve_title_text(title, self._timing_track),
                )
            self._lyrics_panel.set_title(title)
        else:
            self._lyrics_panel.set_track(self._active_track(), yield_cb=yield_cb)
        self._lyrics_panel.set_role_options(self._merged_role_options())

    def _sync_extra_tracks_to_preview(self) -> None:
        self._preview_panel.set_extra_tracks(self._extra_track_list())
        self._sync_tracks_view()

    def _sync_tracks_view(self) -> None:
        """把主 + 副字幕源喂给底部字幕轨道（T1 = 主字幕）。"""
        if self._timing_track is None:
            self._tracks_view.set_tracks([])
            return
        # T1 恒标注「主字幕」（轨道名列宽有限，分组名在下拉/时间卡片里展示）。
        named = [(render_text("主字幕"), self._timing_track)]
        named.extend((source.name, source.track) for source in self._extra_sources)
        self._tracks_view.set_tracks(named)
        # 拖入/装配路径的整轨窗口重算按平台路由（见开关 docstring）；把手数据
        # 本就允许延迟到达，set_tracks 已清空旧窗口，异步结果迟到期间只是
        # 把手暂不可见，GUI 线程保持响应。
        if _tracks_window_async_refresh_supported():
            self._refresh_tracks_view_windows_async()
        else:
            self._refresh_tracks_view_windows()

    def _skia_editor_measurements(self, consumer: str):
        """Skia measurements for ``consumer``; ``None`` once the window closes.

        ``consumer`` is ``"windows"`` or ``"diagnostics"``: each keeps its own
        layout cache and lock so the two background passes never share mutable
        geometry; both reuse one metrics session.
        """
        if getattr(self, "_closing_window", False):
            return None
        if self._skia_editor_metrics is None:
            from krok_helper.subtitle_render.native.skia_layout_diagnostics import (
                SkiaEditorLayout,
                SkiaEditorMetrics,
            )
            from krok_helper.subtitle_render.native.skia_preparation_worker import PreparationWorker

            worker = PreparationWorker() if self._workflow_context is not None else None
            self._skia_editor_metrics = SkiaEditorMetrics(worker=worker)
            self._skia_editor_layouts = {
                name: SkiaEditorLayout(self._skia_editor_metrics)
                for name in ("windows", "diagnostics")
            }
        return self._skia_editor_layouts[consumer]

    def _skia_editor_fonts_pending(
        self, tracks: list, style: Style, resume: Callable[[], None]
    ) -> bool:
        """Prepare Skia font decisions on the GUI thread before workers read them.

        Returns ``True`` while preparation runs; ``resume`` reruns the caller
        once it ends. Warm caches finish in the first timer tick.
        """
        metrics = self._skia_editor_metrics
        if metrics is None:
            return False
        try:
            if metrics.fonts_ready(tracks, style):
                return False
        except Exception:  # noqa: BLE001 — 准备失败由后台测量自行报告
            logging.getLogger(__name__).exception("检查 Skia 编辑器字体准备状态失败")
            return False
        if resume not in self._skia_font_resumes:
            self._skia_font_resumes.append(resume)
        if self._skia_font_steps is None:
            self._skia_font_steps = metrics.font_preparation_steps(tracks, style)
            self._skia_font_timer.start()
        return True

    def _advance_skia_editor_fonts(self) -> None:
        steps = self._skia_font_steps
        if steps is None:
            self._skia_font_timer.stop()
            return
        # Cold discovery yields after a small budget so the GUI stays responsive.
        deadline = time.monotonic() + 0.008
        try:
            while time.monotonic() < deadline:
                next(steps)
            return
        except StopIteration:
            pass
        except Exception:  # noqa: BLE001 — 准备失败由后台测量自行报告
            logging.getLogger(__name__).exception("Skia 编辑器字体准备失败")
        self._skia_font_timer.stop()
        self._skia_font_steps = None
        resumes, self._skia_font_resumes = self._skia_font_resumes, []
        if getattr(self, "_closing_window", False):
            return
        for resume in resumes:
            resume()

    def _shutdown_skia_editor_measurements(self) -> None:
        self._skia_font_timer.stop()
        steps, self._skia_font_steps = self._skia_font_steps, None
        if steps is not None:
            steps.close()
        self._skia_font_resumes.clear()
        if self._skia_editor_metrics is not None:
            self._skia_editor_metrics.shutdown()

    def _note_skia_editor_fallback(self, error: Exception) -> None:
        """Log once per reason that Skia could not measure for the editor."""
        reason = f"{type(error).__name__}: {error}"
        if reason in self._skia_editor_fallback_reasons:
            return
        self._skia_editor_fallback_reasons.add(reason)
        from krok_helper.subtitle_render.native.sidecar import NativeRendererError

        logging.getLogger(__name__).warning(
            "Skia 无法测量当前字幕，轨道窗口退回歌词原始起止，并跳过排版诊断：%s",
            error,
            exc_info=not isinstance(error, (NativeRendererError, ValueError)),
        )

    def _timeline_display(
        self,
        skia: object | None,
        track: TimingTrack,
        style: Style,
        logical_w: int,
        logical_h: int,
    ):
        """Display windows and row badges as Skia measures them.

        Without a Skia measurement the blocks keep the lyrics' source times.
        """
        if skia is not None:
            try:
                return skia.timeline_display(
                    track,
                    style,
                    logical_w=logical_w,
                    logical_h=logical_h,
                    project=project_timeline_display,
                )
            except Exception as exc:  # noqa: BLE001 — 测量失败只记日志
                self._note_skia_editor_fallback(exc)
        return TimelineDisplay(windows={}, rows={})

    def _on_editor_measurement_backend_changed(self) -> None:
        """Remeasure track windows and diagnostics with the newly active renderer."""
        if self._timing_track is None:
            return
        self._schedule_tracks_view_window_refresh()
        self._margin_check_timer.start()

    def _refresh_tracks_view_windows(self) -> None:
        """按当前样式重算各轨行显示窗口，推给字幕轨道（把手条数据源）。

        这条和余白检查一样跑在 GUI 线程上，且要对每条轨道整轨排版。放进
        ``layout_pass`` 让它享受与 IR 构建同一套整轨缓存，否则同样的分页和逐行
        样式会在这里重算一遍。
        """
        if self._timing_track is None or self._loading_project:
            return
        self._tracks_view.set_style(self._style)
        # GUI 线程可直接做字体发现，不需要预先准备。
        skia = self._skia_editor_measurements("windows")
        with layout_pass():
            windows = [
                self._timeline_display(
                    skia,
                    track,
                    self._style,
                    self._screen_settings.width,
                    self._screen_settings.height,
                )
                for track in self._all_tracks()
            ]
        self._tracks_view.set_display_windows(windows)
        self._property_panel.refresh_title_context()

    def _refresh_tracks_view_windows_async(self) -> None:
        """与 ``_refresh_tracks_view_windows`` 同样的结果，只是不在 GUI 线程上算。

        排版本身要跑整轨，真实工程一次约 600ms；放在 GUI 线程上就意味着用户每改
        一次样式，界面都要僵这么久。轨道把手上的窗口本来就是 debounce 之后才更新
        的，晚几百毫秒到达不影响任何东西——但期间界面可以照常用。

        与渲染 IR 的后台构建一样直接读取实时的 track/style 对象；同一时刻只跑一
        个，跑的过程中又来了新请求就在结束后补跑一次，过期结果按代号丢弃。
        """
        if self._timing_track is None:
            return
        if self._loading_project:
            # 装配/deferred 嵌套等待期间不能开算：记待跑，加载收尾统一补一次，
            # 否则延迟素材阶段的结果会被丢弃、底部轨道把手退回行起止。
            self._tracks_window_rerun_pending = True
            return
        # 轨道字符块的样式更新与显示窗口重算解耦：busy 时早退不能顺带跳过
        # set_style（纯 karaoke_anim 修改可能被判为轻量动画而不触发窗口
        # 重算，块上的有效动画档不能因此滞后）。
        self._tracks_view.set_style(style_snapshot := self._style)
        if self._tracks_window_worker_busy:
            self._tracks_window_rerun_pending = True
            return
        tracks = list(self._all_tracks())
        style = style_snapshot
        skia = self._skia_editor_measurements("windows")
        if skia is not None and self._skia_editor_fonts_pending(
            tracks, style, self._refresh_tracks_view_windows_async
        ):
            return
        # 新的一次计算会覆盖此前的待跑请求。
        self._tracks_window_rerun_pending = False
        self._tracks_window_generation += 1
        generation = self._tracks_window_generation
        logical_w = self._screen_settings.width
        logical_h = self._screen_settings.height

        def compute() -> None:
            try:
                with layout_pass():
                    windows = []
                    for track in tracks:
                        yield_to_gui()
                        windows.append(
                            self._timeline_display(
                                skia, track, style, logical_w, logical_h
                            )
                        )
            except Exception:
                # 后台重算失败不该拖垮窗口：把手保持上一版数据即可。
                logging.getLogger(__name__).exception(
                    "字幕轨道显示窗口后台重算失败"
                )
                windows = None
            try:
                self._tracksViewWindowsReady.emit(generation, windows)
            except (RuntimeError, AttributeError):
                # 窗口已销毁（关闭 / 退出 / 测试清理），后台结果无处可送。
                pass

        self._tracks_window_worker_busy = True
        threading.Thread(
            target=compute, name="tracks-window-refresh", daemon=True
        ).start()

    def _on_tracks_view_windows_ready(self, generation: int, windows: object) -> None:
        self._tracks_window_worker_busy = False
        if self._tracks_window_rerun_pending:
            self._tracks_window_rerun_pending = False
            self._refresh_tracks_view_windows_async()
            return
        if self._margin_check_waiting_for_tracks:
            # 轨道窗口重算让位后释放等待中的余白检查（错峰，见 _check_layout_margins）。
            self._margin_check_waiting_for_tracks = False
            self._margin_check_timer.start(0)
        if generation != self._tracks_window_generation or windows is None:
            return
        if self._timing_track is None:
            return
        # 加载期间的 stale 窗口已由 generation 过滤；当前代际的结果直接应用，
        # 不能因 _loading_project 丢弃（deferred 的 ffprobe 嵌套等待就会撞上）。
        self._tracks_view.set_display_windows(windows)
        self._property_panel.refresh_title_context()

    def _schedule_tracks_view_window_refresh(self) -> None:
        if self._timing_track is None or self._loading_project:
            return
        self._tracks_window_refresh_timer.start()

    def _on_display_window_edited(
        self, track_index: int, line_index: int, old_values: object, new_values: object
    ) -> None:
        """字幕轨道拖动把手改了某句显示/隐藏时间：入撤销栈 + 刷新预览 + 标脏。"""
        self._undo_stack.append((track_index, line_index, old_values, new_values))
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_display_edit(track_index)

    # ------------------------------------------------------------------
    # 逐行特效：特效页切到「选中的行」后，读写歌词列表里选中的那几行。
    # ------------------------------------------------------------------

    def _sync_effect_lines(self) -> None:
        """把选中的歌词行交给特效页；选区、字幕源或行上的设置变了都要重送。"""
        self._property_panel.flush_line_effects()
        rows = tuple(self._lyrics_panel.selected_lyric_rows())
        track_index = max(int(self._active_source_index), 0)
        track = self._track_by_index(track_index)
        if track is None or any(row >= len(track.lines) for row in rows):
            rows = ()
        lines = tuple(track.lines[row] for row in rows) if rows else ()
        self._effect_lines = track_index, rows, lines
        self._property_panel.set_effect_lines(
            rows, tuple(LineEffects.of(line) for line in lines), track if rows else None)

    def _show_line_effects(self, rows: list) -> None:
        self._lyrics_panel.select_rows(rows)
        self._sync_effect_lines()
        self._property_panel.show_line_effects()

    def _on_line_effects_edited(self, effects: tuple, control: str) -> None:
        """``effects`` 与上次交给特效页的行一一对应。"""
        track_index, rows, lines = self._effect_lines
        track = self._track_by_index(track_index)
        # 换源或重排行以后，不能把旧行号用到新内容上。
        if track is None or len(effects) != len(rows) or any(
            row >= len(track.lines) or track.lines[row] is not line for row, line in zip(rows, lines)
        ):
            self._sync_effect_lines()
            return
        self._apply_line_effects(track_index, rows, tuple(effects), control)

    def _reset_line_effects(self, rows: list) -> None:
        """右键「所选行恢复全局特效」。"""
        track_index = max(int(self._active_source_index), 0)
        track = self._track_by_index(track_index)
        if track is None:
            return
        rows = tuple(sorted({int(row) for row in rows if 0 <= int(row) < len(track.lines)}))
        self._apply_line_effects(
            track_index, rows, tuple(LineEffects.of(track.lines[row]).following() for row in rows))

    def _apply_line_effects(
        self, track_index: int, rows: tuple, effects: tuple, control: str = ""
    ) -> None:
        """写回、入撤销栈并刷新。连续调同一个控件时合并成一步撤销。"""
        track = self._track_by_index(track_index)
        if track is None or not rows:
            return
        old = tuple(LineEffects.of(track.lines[row]) for row in rows)
        if old == effects:
            return
        for row, value in zip(rows, effects):
            value.write_to(track.lines[row])
        now = time.monotonic()
        top = self._undo_stack[-1] if self._undo_stack else None
        merged = bool(
            control and top is not None and top[0] == "line_effects"
            and top[1:3] == (track_index, rows) and top[4] == old and top[5] == control
            and now - top[6] <= self._STYLE_UNDO_MERGE_WINDOW_S
        )
        if merged:
            self._undo_stack.pop()
            old = top[3]
        if old != effects:
            self._undo_stack.append(("line_effects", track_index, rows, old, effects, control, now))
            del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_line_effects(track_index, rows)
        # 拖动滑块期间只在第一次改动时跳转。
        if not merged:
            self._show_edited_line(track, rows[0])

    def _restore_line_effects(self, track_index: int, rows: tuple, effects: tuple) -> bool:
        track = self._track_by_index(track_index)
        if track is None or any(not 0 <= row < len(track.lines) for row in rows):
            return False
        for row, value in zip(rows, effects):
            value.write_to(track.lines[row])
        self._refresh_line_effects(track_index, rows)
        return True

    def _refresh_line_effects(self, track_index: int, rows: tuple) -> None:
        self._refresh_after_display_edit(track_index)
        if track_index == max(int(self._active_source_index), 0):
            self._lyrics_panel.refresh_row_effects(rows)

    def _show_edited_line(self, track: TimingTrack, row: int) -> None:
        """预览停在别处时跳到改动的行；已经能看到这一行就不打断播放。"""
        if not (hasattr(self, "_style") and hasattr(self, "_transport_bar")):
            return
        window = self._timeline_display(
            self._skia_editor_measurements("windows"), track, self._style,
            self._screen_settings.width, self._screen_settings.height,
        ).windows.get(row)
        if window is not None and not window[0] <= self._transport_bar.current_time_ms <= window[1]:
            self._transport_bar.set_time(max(window[0], 0))

    def _on_wipe_reverse_edited(
        self, track_index: int, line_index: int, old_values: object, new_values: object
    ) -> None:
        """字幕轨道右键切换反向走字：入撤销栈 + 刷新预览 + 标脏。"""
        if self._track_by_index(track_index) is None:
            return
        self._undo_stack.append(
            ("wipe_reverse", track_index, (int(line_index),), (old_values,), (new_values,))
        )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_display_edit(track_index)
        if track_index == self._active_source_index:
            self._lyrics_panel.refresh_row_effect(int(line_index))

    def _on_line_visibility_requested(self, rows: list, hidden: bool) -> None:
        track_index = self._active_source_index
        track = self._track_by_index(track_index)
        if self._title_source_active or track is None:
            return
        changed = tuple(
            row for row in dict.fromkeys(rows)
            if 0 <= row < len(track.lines)
            and (line := track.lines[row]).chars and not line.is_blank
            and line.hidden != hidden
        )
        if not changed:
            return
        # Only changed rows are recorded, so even a mixed selection has one old value.
        self._undo_stack.append(("line_visibility", track_index, changed, not hidden, hidden))
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._restore_line_visibility(track_index, changed, hidden)

    def _restore_line_visibility(self, track_index: int, rows: tuple, hidden: bool) -> bool:
        track = self._track_by_index(track_index)
        if track is None or any(not 0 <= row < len(track.lines) for row in rows):
            return False
        for row in rows:
            track.lines[row].hidden = hidden
        if track_index == self._active_source_index and not self._title_source_active:
            self._lyrics_panel.refresh_line_visibility()
        self._refresh_after_display_edit(track_index)
        return True

    def _on_wipe_reverse_requested(self, rows: list, value: bool) -> None:
        """歌词列表右键批量切换反向走字：应用、入撤销栈并立即刷新预览。"""
        track_index = self._active_source_index
        track = self._track_by_index(track_index)
        if track is None:
            return
        valid_rows = sorted({int(row) for row in rows if 0 <= int(row) < len(track.lines)})
        if not valid_rows:
            return
        old_values = tuple(
            (line.wipe_reverse_override, bool(line.wipe_reverse))
            for line in (track.lines[row] for row in valid_rows)
        )
        new_values = tuple((bool(value), bool(value)) for _row in valid_rows)
        if old_values == new_values:
            return
        for row in valid_rows:
            track.lines[row].wipe_reverse = bool(value)
            track.lines[row].wipe_reverse_override = bool(value)
        self._undo_stack.append(
            ("wipe_reverse", track_index, tuple(valid_rows), old_values, new_values)
        )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_display_edit(track_index)
        for row in valid_rows:
            self._lyrics_panel.refresh_row_effect(row)

    # ------------------------------------------------------------------
    # 挂载行开关（音量柱/指示灯特效）：三态覆盖 None/True/False，
    # None = 默认段首模式。轨道块右键单行、歌词列表右键批量。
    # ------------------------------------------------------------------

    def _on_volume_host_edited(
        self, track_index: int, line_index: int, old_value: object, new_value: object
    ) -> None:
        """字幕轨道右键设置音量柱特效挂载行：入撤销栈 + 刷新预览 + 标脏。"""
        self._register_head_override_edit(
            "volume_host", track_index, (int(line_index),), (old_value,), (new_value,)
        )

    def _on_volume_duration_edited(
        self, track_index: int, line_index: int, old_value: object, new_value: object
    ) -> None:
        """字幕轨道拖动或双击修改音量柱逐行时长：入撤销栈 + 刷新预览 + 标脏。"""
        if self._track_by_index(track_index) is None:
            return
        self._undo_stack.append(
            ("volume_duration", track_index, (int(line_index),), (old_value,), (new_value,))
        )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_display_edit(track_index)

    def _restore_volume_duration_rows(
        self, track_index: int, rows: object, values: object
    ) -> bool:
        track = self._track_by_index(track_index)
        if track is None or not isinstance(rows, tuple) or not isinstance(values, tuple):
            return False
        if len(rows) != len(values) or any(not 0 <= row < len(track.lines) for row in rows):
            return False
        for row, value in zip(rows, values):
            track.lines[row].volume_duration_override_ms = (
                None if value is None else max(0, min(int(value), 60_000))
            )
        self._refresh_after_display_edit(track_index)
        return True

    def _on_lit_host_edited(
        self, track_index: int, line_index: int, old_value: object, new_value: object
    ) -> None:
        """字幕轨道右键设置指示灯特效挂载行：入撤销栈 + 刷新预览 + 标脏。"""
        self._register_head_override_edit(
            "lit_host", track_index, (int(line_index),), (old_value,), (new_value,)
        )

    def _on_volume_host_requested(self, rows: list, value: object) -> None:
        """歌词列表右键批量设置音量柱特效挂载行。"""
        self._apply_head_override_rows(
            "volume_host", "volume_head_override", rows, value
        )

    def _on_lit_host_requested(self, rows: list, value: object) -> None:
        """歌词列表右键批量设置指示灯特效挂载行。"""
        self._apply_head_override_rows("lit_host", "lit_head_override", rows, value)

    def _apply_head_override_rows(
        self, kind: str, field_name: str, rows: list, value: object
    ) -> None:
        track_index = self._active_source_index
        track = self._track_by_index(track_index)
        if track is None:
            return
        valid_rows = sorted({int(row) for row in rows if 0 <= int(row) < len(track.lines)})
        if not valid_rows:
            return
        old_values = tuple(
            getattr(track.lines[row], field_name, None) for row in valid_rows
        )
        new_values = tuple(value for _row in valid_rows)
        if old_values == new_values:
            return
        for row in valid_rows:
            setattr(track.lines[row], field_name, value)
        self._register_head_override_edit(
            kind, track_index, tuple(valid_rows), old_values, new_values
        )

    def _register_head_override_edit(
        self,
        kind: str,
        track_index: int,
        rows: tuple,
        old_values: tuple,
        new_values: tuple,
    ) -> None:
        if self._track_by_index(track_index) is None:
            return
        self._undo_stack.append((kind, track_index, rows, old_values, new_values))
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_display_edit(track_index)
        if track_index == self._active_source_index:
            for row in rows:
                self._lyrics_panel.refresh_row_effect(int(row))

    def _restore_volume_host_rows(
        self, track_index: int, rows: object, values: object
    ) -> bool:
        return self._restore_head_override_rows(
            track_index, rows, values, "volume_head_override"
        )

    def _restore_lit_host_rows(
        self, track_index: int, rows: object, values: object
    ) -> bool:
        return self._restore_head_override_rows(
            track_index, rows, values, "lit_head_override"
        )

    def _restore_head_override_rows(
        self, track_index: int, rows: object, values: object, field_name: str
    ) -> bool:
        track = self._track_by_index(track_index)
        if track is None or not isinstance(rows, tuple) or not isinstance(values, tuple):
            return False
        if len(rows) != len(values) or any(not 0 <= row < len(track.lines) for row in rows):
            return False
        for row, value in zip(rows, values):
            setattr(
                track.lines[row],
                field_name,
                value if isinstance(value, bool) else None,
            )
        self._refresh_after_display_edit(track_index)
        if track_index == self._active_source_index:
            for row in rows:
                self._lyrics_panel.refresh_row_effect(row)
        return True

    def _refresh_after_display_edit(self, track_index: int) -> None:
        # 覆盖值已直接写在 TimingLine 上；track 是原地修改的，
        # 预览（含异步渲染 worker）不会自己发现——重新喂一次。
        if track_index == 0 and self._timing_track is not None:
            self._preview_panel.set_track(self._timing_track)
        elif track_index > 0:
            # 不走 _sync_extra_tracks_to_preview：它会重建轨道视图、丢掉选中态
            self._preview_panel.set_extra_tracks(self._extra_track_list())
        # 反向走字等行级标记会进轨道块快照，原地重建（保留视口与选中态）
        self._tracks_view.refresh_tracks()
        self._sync_effect_lines()
        self._schedule_tracks_view_window_refresh()
        self._margin_check_timer.start()
        self._mark_project_dirty()

    def _track_by_index(self, track_index: int) -> Optional[TimingTrack]:
        return self._project_document.track_at(track_index)

    def _restore_display_override(
        self, track_index: int, line_index: int, values: object
    ) -> bool:
        track = self._track_by_index(track_index)
        if (
            track is None
            or not isinstance(values, tuple)
            or not 0 <= line_index < len(track.lines)
        ):
            return False
        start, end = values
        line = track.lines[line_index]
        line.display_start_override_ms = start
        line.display_end_override_ms = end
        self._refresh_after_display_edit(track_index)
        return True

    def _restore_wipe_reverse_rows(
        self, track_index: int, rows: object, values: object
    ) -> bool:
        track = self._track_by_index(track_index)
        if track is None or not isinstance(rows, tuple) or not isinstance(values, tuple):
            return False
        if len(rows) != len(values) or any(not 0 <= row < len(track.lines) for row in rows):
            return False
        for row, value in zip(rows, values):
            if not isinstance(value, tuple) or len(value) != 2:
                return False
            override, effective = value
            line = track.lines[row]
            line.wipe_reverse_override = override if isinstance(override, bool) else None
            line.wipe_reverse = bool(effective)
        self._refresh_after_display_edit(track_index)
        if track_index == self._active_source_index:
            for row in rows:
                self._lyrics_panel.refresh_row_effect(row)
        return True

    def _restore_guide_symbols(
        self, track_index: int, rows: object, values: object
    ) -> bool:
        track = self._track_by_index(track_index)
        if track is None or not isinstance(rows, tuple) or not isinstance(values, tuple):
            return False
        if len(rows) != len(values) or any(not 0 <= row < len(track.lines) for row in rows):
            return False
        for row, value in zip(rows, values):
            track.lines[row].guide_symbol = value
        # 导唱符本身也按名字挂角色：恢复出的符号若带标签，同样要物化登记
        # （目前的生产方导入的是不带标签的新符号，这里是与其余恢复处理器
        # 一致的加固）。
        restored_labels = {
            label
            for value in values
            if value is not None
            for label in guide_symbol_role_labels(value)
            if label
        }
        if restored_labels:
            self._materialize_role_schemes(restored_labels)
        if track_index == self._active_source_index:
            self._refresh_after_guide_symbols_changed(rows)
        else:
            self._sync_extra_tracks_to_preview()
            self._mark_project_dirty()
        return True

    def _restore_guide_char_roles(
        self, track_index: int, row: int, value: object
    ) -> bool:
        track = self._track_by_index(track_index)
        if (
            track is None
            or not 0 <= row < len(track.lines)
            or not isinstance(value, tuple)
            or len(value) != 2
        ):
            return False
        symbol, labels = value
        line = track.lines[row]
        if not isinstance(labels, tuple) or len(labels) != len(line.chars):
            return False
        line.guide_symbol = symbol
        for char, label in zip(line.chars, labels):
            char.role_label = label
        # 恢复出的角色名重新物化入方案表并登记进下拉（方案还在时幂等）。
        restored_labels = {label for label in labels if label}
        if symbol is not None:
            restored_labels.update(
                label for label in guide_symbol_role_labels(symbol) if label
            )
        self._materialize_role_schemes(restored_labels)
        if track_index == self._active_source_index:
            self._refresh_after_guide_symbols_changed((row,))
        else:
            self._sync_extra_tracks_to_preview()
            self._mark_project_dirty()
        return True

    def _restore_inline_char_edit(
        self, track_index: int, row: int, value: object
    ) -> bool:
        track = self._track_by_index(track_index)
        if (
            track is None
            or not 0 <= row < len(track.lines)
            or not isinstance(value, tuple)
            or len(value) != 3
        ):
            return False
        symbol, labels, inline_values = value
        line = track.lines[row]
        if (
            not isinstance(labels, tuple)
            or len(labels) != len(line.chars)
            or not isinstance(inline_values, tuple)
        ):
            return False
        inline_symbols: dict[int, GuideSymbol] = {}
        for item in inline_values:
            if (
                not isinstance(item, tuple)
                or len(item) != 2
                or not isinstance(item[0], int)
                or not 0 <= item[0] < len(line.chars)
                or not guide_symbol_has_visual(item[1])
            ):
                return False
            inline_symbols[item[0]] = item[1]
        line.guide_symbol = symbol
        line.inline_guide_symbols = inline_symbols
        for char, label in zip(line.chars, labels):
            char.role_label = label
        # 恢复出的角色名重新物化入方案表并登记进下拉（方案还在时幂等）。
        self._materialize_role_schemes({label for label in labels if label})
        if track_index == self._active_source_index:
            self._refresh_after_guide_symbols_changed((row,))
        else:
            self._sync_extra_tracks_to_preview()
            self._mark_project_dirty()
        return True

    def _restore_guide_replacement_rows(
        self, track_index: int, rows: object, values: object
    ) -> bool:
        track = self._track_by_index(track_index)
        if (
            track is None
            or not isinstance(rows, tuple)
            or not isinstance(values, tuple)
            or len(rows) != len(values)
            or any(not 0 <= row < len(track.lines) for row in rows)
        ):
            return False
        restored: list[tuple[object, dict[int, GuideSymbol]]] = []
        for row, value in zip(rows, values):
            if not isinstance(value, tuple) or len(value) != 2:
                return False
            guide, inline_values = value
            if guide is not None and not isinstance(guide, GuideSymbol):
                return False
            if not isinstance(inline_values, tuple):
                return False
            inline_symbols: dict[int, GuideSymbol] = {}
            for item in inline_values:
                if (
                    not isinstance(item, tuple)
                    or len(item) != 2
                    or not isinstance(item[0], int)
                    or not 0 <= item[0] < len(track.lines[row].chars)
                    or not guide_symbol_has_visual(item[1])
                ):
                    return False
                inline_symbols[item[0]] = item[1]
            restored.append((guide, inline_symbols))
        for row, (guide, inline_symbols) in zip(rows, restored):
            track.lines[row].guide_symbol = guide
            track.lines[row].inline_guide_symbols = inline_symbols
        if track_index == self._active_source_index:
            self._refresh_after_guide_symbols_changed(rows)
        else:
            self._sync_extra_tracks_to_preview()
            self._mark_project_dirty()
        return True

    def _restore_inline_role_rows(
        self, track_index: int, rows: object, values: object
    ) -> bool:
        track = self._track_by_index(track_index)
        if track is None or not isinstance(rows, tuple) or not isinstance(values, tuple):
            return False
        if len(rows) != len(values) or any(not 0 <= row < len(track.lines) for row in rows):
            return False
        restored_labels: set[str] = set()
        for row, value in zip(rows, values):
            if not isinstance(value, tuple) or len(value) != 2:
                return False
            symbol, labels = value
            if not isinstance(labels, tuple) or len(labels) != len(track.lines[row].chars):
                return False
            track.lines[row].guide_symbol = symbol
            for char, label in zip(track.lines[row].chars, labels):
                char.role_label = label
            restored_labels.update(label for label in labels if label)
            if symbol is not None:
                restored_labels.update(
                    label for label in guide_symbol_role_labels(symbol) if label
                )
        # 恢复出的角色名重新物化入方案表并登记进下拉（方案还在时幂等）。
        self._materialize_role_schemes(restored_labels)
        if track_index == self._active_source_index:
            self._refresh_after_guide_symbols_changed(rows)
        else:
            self._sync_extra_tracks_to_preview()
            self._mark_project_dirty()
        return True

    def _undo_edit(self) -> None:
        """Ctrl+Z：撤销最近一次样式（字体/布局等）、轨道时间或逐行特效编辑。"""
        self._in_history_restore = True
        try:
            undo_edit(self._undo_stack, self._redo_stack, self)
        finally:
            self._in_history_restore = False
        self._property_panel.refresh_roll_context()

    def _redo_edit(self) -> None:
        """Ctrl+Y / Ctrl+Shift+Z：重做被撤销的样式或字幕轨道编辑。"""
        self._in_history_restore = True
        try:
            redo_edit(self._undo_stack, self._redo_stack, self)
        finally:
            self._in_history_restore = False
        self._property_panel.refresh_roll_context()

    def _clear_undo_history(self) -> None:
        self._undo_stack.clear()
        self._redo_stack.clear()

    def _effective_loading_settings(self, track: TimingTrack) -> SubtitleLoadingSettings:
        if track.loading_settings_mode == "custom" and track.loading_settings is not None:
            return track.loading_settings
        return self._subtitle_loading_defaults

    def _keep_singer_label_text_for_track(
        self, track: Optional[TimingTrack]
    ) -> bool:
        """该轨道重新解析 ``.lrc`` 时是否连 @Emoji 触发标签也保留文本。"""
        if track is None:
            return self._subtitle_loading_defaults.keep_singer_label_text
        return self._effective_loading_settings(track).keep_singer_label_text

    def _sug_compensation_enabled_for_track(
        self, track: Optional[TimingTrack]
    ) -> bool:
        """该轨道重新解析 ``.sug`` 时是否应用软件导出补偿（跟随其加载设置）。"""
        if track is None:
            return self._subtitle_loading_defaults.apply_sug_export_compensation
        return (
            self._effective_loading_settings(track).apply_sug_export_compensation
        )

    def _sug_compensation_value(self) -> int:
        """按全局加载设置解析 ``.sug`` 读取时使用的软件导出补偿值。"""
        if not self._subtitle_loading_defaults.apply_sug_export_compensation:
            return 0
        return _sug_software_compensation_ms()

    def _saved_loading_settings(self, data: dict) -> SubtitleLoadingSettings:
        """加载工程时先确定各字幕源的解析方式，再按字符位置恢复本地编辑。"""
        if data.get("loading_settings_mode") == "custom":
            return subtitle_loading_settings_from_dict(data.get("loading_settings"))
        return self._subtitle_loading_defaults

    def _source_path_for_track_index(self, track_index: int) -> Optional[Path]:
        if track_index == 0:
            return self._subtitle_path
        if 1 <= track_index <= len(self._extra_sources):
            return self._extra_sources[track_index - 1].path
        return None

    def _sug_axis_filter_for_track_index(
        self, track_index: int
    ) -> Optional[frozenset[str]]:
        """该槽位若是 SUG 分轴，返回其分组歌手集合；普通槽位返回 ``None``。"""
        if track_index == 0:
            return self._project_document.subtitle_axis_singer_ids
        if 1 <= track_index <= len(self._extra_sources):
            return self._extra_sources[track_index - 1].sug_axis_singer_ids
        return None

    def _set_track_by_index(self, track_index: int, track: TimingTrack) -> bool:
        return self._project_document.replace_track(track_index, track)

    def _refresh_after_track_structure_changed(self) -> None:
        self._refresh_source_ui()
        self._refresh_lyrics_panel_source()
        if self._timing_track is not None:
            self._preview_panel.set_track(self._timing_track)
        self._sync_extra_tracks_to_preview()
        # 窗口重算与撤销/重做同口径：后台线程，代号守卫丢弃过期结果。
        self._refresh_tracks_view_windows_async()
        self._refresh_transport_duration()
        self._margin_check_timer.start()
        self._mark_project_dirty()

    def _restore_track_snapshot(self, track_index: int, value: object) -> bool:
        if not isinstance(value, TimingTrack):
            return False
        old = self._track_by_index(track_index)
        if not self._set_track_by_index(track_index, deepcopy(value)):
            return False
        self._refresh_after_track_structure_changed()
        if old is not None:
            self._property_panel.refollow_lyric_lines(
                old, self._track_by_index(track_index)
            )
        return True

    def _source_baseline_for_track_index(self, index: int) -> TimingTrack | None:
        if index == 0:
            return self._primary_source_baseline
        return self._extra_sources[index - 1].source_baseline

    def _track_refresh_snapshot(self, index: int) -> _TrackRefreshSnapshot:
        track = self._track_by_index(index)
        assert track is not None
        path = self._source_path_for_track_index(index)
        state = None
        if path is not None and self._sug_axis_filter_for_track_index(index) is None:
            state = self._source_watch_runtime.state(self._subtitle_source_key(path))
        # 基线只整份替换，不会原地编辑。历史可以共享它们，只复制可编辑轨道。
        return _TrackRefreshSnapshot(
            deepcopy(track), self._source_baseline_for_track_index(index),
            state.baseline if state is not None else None,
        )

    def _restore_tracks_snapshot(self, indices: object, values: object) -> bool:
        if not isinstance(indices, tuple) or not isinstance(values, tuple):
            return False
        if len(indices) != len(values):
            return False
        if any(
            not isinstance(index, int) or self._track_by_index(index) is None
            or not isinstance(value, _TrackRefreshSnapshot)
            for index, value in zip(indices, values)
        ):
            return False
        for index, value in zip(indices, values):
            if not self._set_track_by_index(index, deepcopy(value.track)):
                return False
            if index == 0:
                self._primary_source_baseline = value.source_baseline
            else:
                self._extra_sources[index - 1].source_baseline = value.source_baseline
            path = self._source_path_for_track_index(index)
            if path is not None and value.watch_baseline is not None:
                state = self._source_watch_runtime.state(self._subtitle_source_key(path))
                if state is not None:
                    # 撤销编辑不回退磁盘文件的监视状态或已读摘要。
                    state.baseline = value.watch_baseline
        self._refresh_after_track_structure_changed()
        return True

    def _record_track_snapshot(
        self, track_index: int, before: TimingTrack, after: TimingTrack
    ) -> None:
        self._undo_stack.append(
            ("track_snapshot", int(track_index), deepcopy(before), deepcopy(after))
        )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()

    def _record_track_mutation(self, mutation: SubtitleTrackMutation) -> None:
        self._record_track_snapshot(
            mutation.track_index,
            mutation.before,
            mutation.after,
        )

    def _on_page_boundary_requested(self, action: str, track_line_index: int) -> None:
        track = self._active_track()
        if track is None or self._title_source_active:
            return
        operation = {
            "insert_page": ("page", True),
            "delete_page": ("page", False),
            "insert_section": ("paragraph", True),
            "delete_section": ("paragraph", False),
        }.get(str(action))
        if operation is None:
            return
        kind, inserting = operation
        mutation = self._project_document.mutate_track(
            self._active_source_index,
            lambda target: (
                insert_boundary(
                    target, self._style, int(track_line_index), kind=kind
                )
                if inserting
                else delete_boundary(
                    target, self._style, int(track_line_index), kind=kind
                )
            ),
        )
        if mutation is None or not mutation.result:
            fluent_info(
                self,
                render_text("无法修改边界"),
                render_text("当前位置没有可修改的边界，或合并后的页面超过 8 行。"),
            )
            return
        if mutation.changed:
            self._record_track_mutation(mutation)
        self._refresh_after_track_structure_changed()

    def _on_page_move_requested(
        self, section_index: int, page_index: int, direction: int
    ) -> None:
        track = self._active_track()
        if track is None or self._title_source_active:
            return
        mutation = self._project_document.mutate_track(
            self._active_source_index,
            lambda target: move_page_boundary(
                target,
                self._style,
                int(section_index),
                int(page_index),
                direction=int(direction),
            ),
        )
        if mutation is None or not mutation.result:
            fluent_info(
                self,
                render_text("无法移动歌词行"),
                render_text("目标页面已经达到 8 行、相邻页面不存在，或当前行不是可移动的分页边界行。"),
            )
            return
        if mutation.changed:
            self._record_track_mutation(mutation)
        self._refresh_after_track_structure_changed()

    def _build_refreshed_track(
        self,
        track_index: int,
        settings: SubtitleLoadingSettings,
        *,
        mode: str,
        preserve_page_structure: bool = False,
    ) -> tuple[TimingTrack, Optional[TimingTrack], tuple[str, ...]]:
        current = self._track_by_index(track_index)
        if current is None:
            raise ValueError(render_text("字幕源不存在"))
        path = self._source_path_for_track_index(track_index)
        singer_filter = self._sug_axis_filter_for_track_index(track_index)
        compensation_ms = _resolve_compensation_ms(
            settings.apply_sug_export_compensation
        )
        parsed_source: Optional[TimingTrack] = None
        if path is not None and self._run_project_io(
            lambda: path.is_file(), label=render_text("检查字幕文件")
        ):
            # 解析整份 .sug/.lrc 是这条路径唯一的磁盘重活：交给工作线程，
            # 合并计划仍在 GUI 线程按当前（可能在编辑中的）轨道计算。
            parsed_source = self._run_project_io(
                lambda: self._parse_track_for_slot(
                    path,
                    software_compensation_ms=compensation_ms,
                    keep_singer_label_text=settings.keep_singer_label_text,
                    sug_singer_guide_each_line=settings.sug_singer_guide_each_line,
                    singer_filter=singer_filter,
                    source_id=current.sug_source_id,
                ),
                label=render_text("解析字幕文件"),
            )
            # 同一个 SUG 可同时被筛选源和整份源引用。与热重载一样，按槽位迁移编辑。
            baseline = None
            if path.suffix.lower() == ".sug":
                baseline = self._source_baseline_for_track_index(track_index)
            if baseline is None:
                state = self._source_watch_runtime.state(
                    self._subtitle_source_key(path)
                )
                baseline = state.baseline if state is not None else current
            merge = merge_reloaded_track(
                current,
                baseline,
                parsed_source,
                preserve_page_structure=preserve_page_structure,
                style=self._style,
            )
            refreshed = merge.track
            conflicts = merge.conflicts
        else:
            refreshed = deepcopy(current)
            if not preserve_page_structure:
                for line in refreshed.lines:
                    line.layout_index = 0
                    line.break_before = "none"
            conflicts = ()
        refreshed.loading_settings_mode = (
            mode if mode in {"global", "custom"} else current.loading_settings_mode
        )
        refreshed.loading_settings = settings if refreshed.loading_settings_mode == "custom" else None
        refreshed.loading_settings_snapshot = settings
        if preserve_page_structure and current.page_plan is not None:
            # 保留手工分页 / 分段 / 逐页布局：只按刷新后的行数修复越界页，
            # 多出的行按默认行数布局补页。
            refreshed.page_plan = normalize_page_plan(
                refreshed, self._style, current.page_plan
            )
        else:
            refreshed.page_plan = build_page_plan(refreshed, settings, self._style)
        project_page_plan_to_legacy_fields(refreshed, self._style)
        return refreshed, parsed_source, conflicts

    @_suspend_source_reload
    def _refresh_track_indices(
        self,
        indices: list[int],
        settings_by_index: dict[int, tuple[str, SubtitleLoadingSettings]],
    ) -> bool:
        indices = list(dict.fromkeys(int(index) for index in indices))
        tracks = [
            self._track_by_index(index)
            for index in indices
        ]
        if not indices or any(track is None for track in tracks):
            return False
        manual_count = sum(
            1
            for track in tracks
            if track is not None
            and page_plan_has_manual_changes(track, self._style)
        )
        self._last_refresh_preserved_manual = False
        if manual_count:
            choice = fluent_choice(
                self,
                render_text("刷新包含手工结构的字幕源"),
                render_text("{manual_count} 个字幕源包含手工分页、分段或逐页布局。可以保留这些手工结构、只刷新歌词内容与时间，也可以按加载设置全部重新生成；两种刷新都会尽量保留角色、特效、导唱符和显示时间。", manual_count=manual_count),
                (render_text("保留手工结构"), render_text("全部重新生成"), render_text("取消")),
                default=2,
            )
            if choice not in (0, 1):
                return False
            self._last_refresh_preserved_manual = choice == 0
        prepared: list[tuple[int, TimingTrack, Optional[TimingTrack]]] = []
        conflicts: list[str] = []
        try:
            for index in indices:
                mode, settings = settings_by_index[index]
                refreshed, parsed, merge_conflicts = self._build_refreshed_track(
                    index,
                    settings,
                    mode=mode,
                    preserve_page_structure=self._last_refresh_preserved_manual,
                )
                prepared.append((index, refreshed, parsed))
                conflicts.extend(merge_conflicts)
        except ProjectTaskCanceled:
            return False
        except Exception as exc:  # noqa: BLE001 - transactional refresh
            fluent_error(
                self,
                render_text("刷新字幕失败"),
                render_text("无法重新读取字幕，当前项目未作任何更改。\n\n错误：{exc}", exc=exc),
            )
            return False
        if conflicts:
            details = "\n".join(f"• {localized_processing_message(item)}" for item in dict.fromkeys(conflicts))
            if not fluent_question(
                self,
                render_text("部分设置无法匹配"),
                render_text("{details}\n\n是否继续使用能够可靠匹配的设置？", details=details),
                yes_text=render_text("继续刷新"),
                no_text=render_text("取消"),
                default_cancel=True,
            ):
                return False

        before = tuple(self._track_refresh_snapshot(index) for index in indices)
        for index, refreshed, parsed in prepared:
            self._set_track_by_index(index, refreshed)
            path = self._source_path_for_track_index(index)
            if path is None or parsed is None:
                continue
            # 整份 SUG 副源也要推进自己的基线，才能在下次热重载时匹配新增行。
            if index == 0:
                self._primary_source_baseline = deepcopy(parsed)
            elif path.suffix.lower() == ".sug":
                self._extra_sources[index - 1].source_baseline = deepcopy(parsed)
            if self._sug_axis_filter_for_track_index(index) is None:
                self._set_subtitle_source_baseline(path, parsed)
        after = tuple(self._track_refresh_snapshot(index) for index in indices)
        self._undo_stack.append(("tracks_snapshot", tuple(indices), before, after))
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_track_structure_changed()
        return True

    def _on_source_refresh_requested(self) -> None:
        track = self._active_track()
        if track is None or self._title_source_active:
            return
        settings = self._effective_loading_settings(track)
        if self._refresh_track_indices(
            [self._active_source_index],
            {
                self._active_source_index: (
                    track.loading_settings_mode,
                    settings,
                )
            },
        ):
            if getattr(self, "_last_refresh_preserved_manual", False):
                content = (
                    render_text("已重新读取字幕并刷新歌词内容与时间；"
                    "手工分页、分段和逐页布局已保留。")
                )
            else:
                content = render_text("已按保存的加载设置重新读取字幕，并生成段落、页面和按行数布局。")
            InfoBar.success(
                title=render_text("字幕已刷新"),
                content=content,
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=3000,
            )

    def _on_source_settings_requested(self, anchor: object) -> None:
        track = self._active_track()
        if track is None or self._title_source_active:
            return
        dialog = _SubtitleLoadingSettingsDialog(
            mode=track.loading_settings_mode,
            effective=self._effective_loading_settings(track),
            global_defaults=self._subtitle_loading_defaults,
            anchor=anchor if isinstance(anchor, QWidget) else None,
            parent=self,
        )
        # 加载设置里嵌的「自动识别和声…」入口：与歌词列表右键菜单同一条路径。
        # AutoChorusDialog 的 parent 是主窗口，嵌套 exec 与右键菜单场景同构。
        dialog.autoChorusRequested.connect(self._on_auto_chorus_requested)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        mode, settings = dialog.result_value()
        if mode == "global":
            affected = [
                index
                for index, item in enumerate(self._all_tracks())
                if item.loading_settings_mode == "global"
                or index == self._active_source_index
            ]
            settings_map = {
                index: ("global", settings) for index in affected
            }
            if not self._refresh_track_indices(affected, settings_map):
                return
            self._subtitle_loading_defaults = settings
        else:
            if not self._refresh_track_indices(
                [self._active_source_index],
                {self._active_source_index: ("custom", settings)},
            ):
                return
        self._save_persisted_state()

    def _on_source_selected(self, index: int) -> None:
        index = max(int(index), 0)
        start = self._title_source_start()
        title_count = len(self._style.title_overlays)
        if start is not None and start <= index < start + title_count:
            self._active_title_index = index - start
        else:
            self._active_title_index = None
            self._active_source_index = min(index, len(self._extra_sources))
        self._refresh_lyrics_panel_source()
        if self._active_title_index is not None:
            self._property_panel.select_title(self._active_title_index)

    def _show_title_source(self, index: int) -> bool:
        """让歌词列表显示这个标题；没有主字幕时不能显示标题。"""
        if self._title_source_start() is None or not 0 <= index < len(self._style.title_overlays):
            return False
        if index != self._active_title_index:
            self._active_title_index = index
            self._refresh_source_ui()
            self._refresh_lyrics_panel_source()
        return True

    def _follow_selected_title(self, index: int) -> None:
        """歌词列表正在显示标题时，跟着标题页换到选中的那个。"""
        if self._title_source_active:
            self._show_title_source(index)

    def _on_title_row_requested(self, index: int, row: int, action: str) -> None:
        """标题页的逐字样式和导唱符，用歌词列表里同一套窗口。"""
        if not self._show_title_source(index):
            fluent_info(self, render_text("先加载主字幕"), render_text("请先加载主字幕文件，再设置逐字样式和导唱符。"))
            return
        shown = title_template_rows(self._style.title_overlays[index], self._timing_track)
        if row not in shown:
            return
        row = shown.index(row)
        if action == "chars":
            self._lyrics_panel.edit_char_roles(row)
        elif action == "guide":
            self._import_title_guide_symbols([row])
        elif action == "unguide":
            self._on_guide_symbol_remove_requested([row])

    def _on_source_add_requested(self) -> None:
        if self._timing_track is None:
            fluent_info(self, render_text("先加载主字幕"), render_text("请先加载主字幕文件，再添加副字幕源。"))
            return
        start_dir = current_project_folder().dialog_start_dir(self._subtitle_path)
        path_str, _ = QFileDialog.getOpenFileName(
            self, render_text("添加副字幕源（与主字幕同时显示）"), start_dir, file_filter(SUBTITLE_FILTER)
        )
        if not path_str:
            return
        self.add_sug_as_extra_source(Path(path_str))

    def _add_plain_extra_source(self, path: Path) -> Optional[TimingTrack]:
        try:
            track = self._run_cancelable_io(
                lambda: self._parse_track_for_slot(
                    path,
                    software_compensation_ms=_resolve_compensation_ms(
                        self._subtitle_loading_defaults.apply_sug_export_compensation
                    ),
                    keep_singer_label_text=(
                        self._subtitle_loading_defaults.keep_singer_label_text
                    ),
                ),
                label=render_text("解析副字幕文件"),
                owner="subtitle-import",
            )
        except ProjectTaskCanceled:
            raise
        except Exception as exc:  # noqa: BLE001 — 统一错误弹窗
            fluent_error(
                self, render_text("加载字幕失败"), render_text("无法解析字幕文件：\n{path}\n\n错误：{exc}", path=path, exc=exc)
            )
            return
        if track is _IO_CANCELED:
            return
        track.loading_settings_mode = "global"
        track.loading_settings_snapshot = self._subtitle_loading_defaults
        track.page_plan = build_page_plan(
            track, self._subtitle_loading_defaults, self._style
        )
        project_page_plan_to_legacy_fields(track, self._style)
        self._apply_remembered_layout_assignment(track)
        self._apply_imported_role_preset_choices(track.role_options)
        self._set_subtitle_source_baseline(path, track)
        self._extra_sources.append(
            ExtraSubtitleSource(name=path.stem, path=path, track=track)
        )
        self._active_source_index = len(self._extra_sources)
        self._refresh_source_ui()
        self._refresh_lyrics_panel_source()
        self._property_panel.merge_roles(self._content_role_options())
        self._lyrics_panel.set_role_options(self._merged_role_options())
        self._sync_extra_tracks_to_preview()
        self._refresh_transport_duration()
        self._margin_check_timer.start()
        self._sync_subtitle_source_watcher()
        self._mark_project_dirty()
        return track

    def _load_timing_track_file(
        self,
        path: Path,
        *,
        apply_sug_export_compensation: bool = True,
        keep_singer_label_text: bool = False,
        software_compensation_ms: Optional[int] = None,
    ) -> TimingTrack:
        """按需解析字幕文件；``.sug`` 的软件导出补偿开关与 ``.lrc`` 的
        「保留歌词中【xxx】演唱者名」开关由调用方的加载设置决定。

        ``software_compensation_ms`` 允许调用方传入在 GUI 线程解析好的补偿值，
        这样 worker 线程不必再读 settings.py 的全局缓存。
        """
        compensation = (
            int(software_compensation_ms)
            if software_compensation_ms is not None
            else (
                _sug_software_compensation_ms()
                if apply_sug_export_compensation
                else 0
            )
        )
        return self._subtitle_source_loader.load_file(
            path,
            software_compensation_ms=compensation,
            keep_singer_label_text=keep_singer_label_text,
        )

    def _parse_track_for_slot(
        self,
        path: Path,
        *,
        software_compensation_ms: int,
        keep_singer_label_text: bool,
        sug_singer_guide_each_line: bool = False,
        singer_filter: Optional[frozenset[str]] = None,
        source_id: tuple[str, str, str | None] | None = None,
    ) -> TimingTrack:
        """Pure parse used from worker threads (no window state is touched)."""
        if Path(path).suffix.lower() == ".sug":
            return self._subtitle_source_loader.load_sug(
                Path(path),
                software_compensation_ms=int(software_compensation_ms),
                singer_filter=singer_filter,
                singer_guide_each_line=sug_singer_guide_each_line,
                source_id=source_id,
            )
        return self._load_timing_track_file(
            Path(path),
            keep_singer_label_text=keep_singer_label_text,
            software_compensation_ms=int(software_compensation_ms),
        )

    def _is_appended_sug(self, source: ExtraSubtitleSource) -> bool:
        return bool(
            source.track.sug_source_id and not source.snapshot
            and self._subtitle_path is not None
            and self._subtitle_source_key(source.path) != self._subtitle_source_key(self._subtitle_path)
        )

    def _on_source_remove_requested(self, index: int) -> None:
        extra_index = int(index) - 1
        if not 0 <= extra_index < len(self._extra_sources):
            return
        source = self._extra_sources[extra_index]
        remove_file = source.sug_axis_singer_ids is not None and self._is_appended_sug(source)
        if source.sug_axis_singer_ids is not None and not remove_file:
            # 分组副轴随主轴绑定，不单独移除（拖入/其他入口统一拦截）。
            fluent_info(
                self,
                render_text("分组副轴不能单独移除"),
                render_text("该副字幕源来自主字幕 .sug 的分组拆分，随主轴绑定。"
                "请在打轴侧调整分组，或替换主字幕的歌词文件。"),
            )
            return
        confirmed = fluent_question(
            self,
            render_text("移除副字幕源"),
            render_text("确定移除「{file}」的全部副字幕源？歌词文件会保留。", file=source.path.name)
            if remove_file else render_text("确定移除副字幕源「{name}」？\n（不会删除歌词文件本身）", name=source.name),
            yes_text=render_text("移除"),
            no_text=render_text("取消"),
            default_cancel=True,
        )
        if not confirmed:
            return
        if remove_file:
            key = self._subtitle_source_key(source.path)
            self._extra_sources = [
                s for s in self._extra_sources
                if not s.track.sug_source_id or self._subtitle_source_key(s.path) != key
            ]
        else:
            del self._extra_sources[extra_index]
        self._active_source_index = 0
        # 副字幕源序号整体前移，撤销记录里的轨道序号失效
        self._clear_undo_history()
        self._refresh_source_ui()
        self._refresh_lyrics_panel_source()
        self._sync_extra_tracks_to_preview()
        self._refresh_transport_duration()
        self._margin_check_timer.start()
        self._sync_subtitle_source_watcher()
        self._mark_project_dirty()

    def _on_source_replace_requested(self, index: int) -> None:
        """换掉某个源的歌词文件：0 = 主字幕，k >= 1 = 第 k 个副字幕源。"""
        track_index = int(index)
        if self._timing_track is None or not 0 <= track_index <= len(self._extra_sources):
            return
        current = self._source_path_for_track_index(track_index)
        start_dir = current_project_folder().dialog_start_dir(current)
        name = render_text("主字幕") if track_index == 0 else self._extra_sources[track_index - 1].name
        path_str, _ = QFileDialog.getOpenFileName(
            self, render_text("替换「{name}」的歌词文件", name=name), start_dir, file_filter(SUBTITLE_FILTER)
        )
        if not path_str:
            return
        self._replace_source_file(track_index, Path(path_str))

    @_suspend_source_reload
    def _replace_source_file(self, track_index: int, path: Path) -> None:
        """把 ``track_index`` 指向的源换成 ``path``。主字幕走既有的整体加载路径。"""
        if track_index <= 0:
            if path.suffix.lower() == ".sug":
                self.load_or_reload_sug(path)
            else:
                self.load_subtitle_source(path)
            return
        extra_index = track_index - 1
        if not 0 <= extra_index < len(self._extra_sources):
            return
        if self._extra_sources[extra_index].sug_axis_singer_ids is not None:
            # 分组副轴与主字幕共用同一个 .sug 的分组计划，单独换文件会脱离
            # 主轴绑定（拖入也走这里，统一拦截）。
            fluent_info(
                self,
                render_text("分组副轴不能单独换文件"),
                render_text("该副字幕源来自主字幕 .sug 的分组拆分，随主轴绑定。"
                "如需更换，请替换主字幕的歌词文件或先移除该副轴。"),
            )
            return
        if path.suffix.lower() == ".sug":
            self._load_sug_extras(path, replace_extra=extra_index)
            return
        try:
            track = self._run_cancelable_io(
                lambda: self._parse_track_for_slot(
                    path,
                    software_compensation_ms=_resolve_compensation_ms(
                        self._subtitle_loading_defaults.apply_sug_export_compensation
                    ),
                    keep_singer_label_text=(
                        self._subtitle_loading_defaults.keep_singer_label_text
                    ),
                ),
                label=render_text("解析字幕文件"),
                owner="subtitle-import",
            )
        except ProjectTaskCanceled:
            raise
        except Exception as exc:  # noqa: BLE001 — 统一错误弹窗
            fluent_error(
                self, render_text("加载字幕失败"), render_text("无法解析字幕文件：\n{path}\n\n错误：{exc}", path=path, exc=exc)
            )
            return
        if track is _IO_CANCELED:
            return
        # 与「添加副字幕源」同口径：新文件按全局加载设置重新分段分页。
        track.loading_settings_mode = "global"
        track.loading_settings = None
        track.loading_settings_snapshot = self._subtitle_loading_defaults
        track.page_plan = build_page_plan(
            track, self._subtitle_loading_defaults, self._style
        )
        project_page_plan_to_legacy_fields(track, self._style)
        self._apply_remembered_layout_assignment(track)
        self._apply_imported_role_preset_choices(track.role_options)
        self._set_subtitle_source_baseline(path, track)
        source = self._extra_sources[extra_index]
        renamed = source.name == source.path.stem
        source.path = path
        source.track = track
        source.source_baseline = None
        source.snapshot = False
        # 名字是用户可见标识：只在它还是旧文件名（没被改过）时跟着新文件走。
        if renamed:
            source.name = path.stem
        self._active_source_index = track_index
        self._active_title_index = None
        # 换文件后旧的行索引全部失效
        self._clear_undo_history()
        self._refresh_source_ui()
        self._refresh_lyrics_panel_source()
        self._property_panel.merge_roles(self._content_role_options())
        self._lyrics_panel.set_role_options(self._merged_role_options())
        self._sync_extra_tracks_to_preview()
        self._refresh_transport_duration()
        self._margin_check_timer.start()
        self._sync_subtitle_source_watcher()
        self._mark_project_dirty()

    def _rescale_layout_for_height(self, new_height: int) -> None:
        """按 N3 SizeAndRatio 语义重算字体与布局像素字段。"""
        rescaled = rescale_layout_sizes(self._style, new_height)
        rescaled = rescale_font_sizes(rescaled, new_height)
        if rescaled is self._style:
            return
        self._style = rescaled
        # 高度缩放只改变字体视觉尺寸和布局像素字段；避免把时间、动画、
        # 灯号等数百个无关控件全量重灌。_apply_style 的等值回流随后走快路径。
        self._property_panel.set_rescaled_style(self._style)
        self._apply_style(self._style)

    def _on_layout_change_requested(self, rows: list, layout_index: int) -> None:
        """歌词列表右键应用布局：对每个选中行按页联动写入（作用于当前选中源）。"""
        if self._title_source_active:
            title = self._active_title_overlay()
            if title is None:
                return
            index = max(0, min(int(layout_index), len(self._style.layouts)))
            if title.own_layout is None and int(title.layout_index or 0) == index:
                return
            self._replace_active_title_overlay(replace(title, layout_index=index, own_layout=None))
            return
        track = self._active_track()
        if track is None:
            return
        def apply_selected_pages(target: TimingTrack) -> set[int]:
            changed: set[int] = set()
            for row in rows:
                if isinstance(row, int) and 0 <= row < len(target.lines):
                    changed.update(
                        apply_layout_to_page(
                            target, self._style, row, int(layout_index)
                        )
                    )
            return changed

        mutation = self._project_document.mutate_track(
            self._active_source_index,
            apply_selected_pages,
        )
        if mutation is not None and mutation.changed:
            self._record_track_mutation(mutation)
            self._refresh_after_layout_assignment()
            track = self._active_track()
            self._property_panel.follow_lyric_lines(
                [track.lines[row] for row in rows if 0 <= row < len(track.lines)]
            )

    def _on_layout_assign_all(self, layout_index: int) -> None:
        track = self._active_track()
        if track is None:
            return
        if track.page_plan is not None:
            resolved = resolve_page_plan(track, self._style)
            layout_id = layout_id_for_index(self._style, int(layout_index))
            capacity = layout_capacity(self._style, layout_id)
            max_rows = max(
                (page.line_count for page in resolved.pages),
                default=0,
            )
            if capacity < max_rows:
                fluent_warning(
                    self,
                    render_text("布局无法应用到全部页"),
                    render_text("当前布局只能容纳 {capacity} 行，但字幕中存在 {max_rows} 行页面。请改用更大布局，或先调整分页。", capacity=capacity, max_rows=max_rows),
                )
                return
        mutation = self._project_document.mutate_track(
            self._active_source_index,
            lambda target: assign_layout_to_all(
                target, int(layout_index), self._style
            ),
        )
        if mutation is not None and mutation.changed:
            self._record_track_mutation(mutation)
            self._refresh_after_layout_assignment()

    def _on_layout_auto_assign(self) -> None:
        track = self._active_track()
        if track is None:
            return
        self._layout_assignment_preference = {"mode": "auto"}
        self._schedule_persisted_state_save()
        mutation = self._project_document.mutate_track(
            self._active_source_index,
            lambda target: auto_assign_layouts_by_page(target, self._style),
        )
        if mutation is not None and mutation.changed:
            self._record_track_mutation(mutation)
            self._refresh_after_layout_assignment()

    def _layout_editor_source(self, layout_index: int):
        from .properties.layout_preview import LayoutSource, uses_layout

        # 当前字幕没有歌词用这个布局时，改看用到它的另一条字幕。
        track = active = self._active_track()
        if active is not None and not uses_layout(active, self._style, layout_index):
            track = next((other for other in self._all_tracks()
                          if uses_layout(other, self._style, layout_index)), active)
        plan = self._current_roll_plan()
        shift = plan.lyric_shift_ms + style_for_track(self._style, track).timing_offset_ms
        return LayoutSource(
            track=track,
            time_ms=self._transport_bar.current_time_ms - shift,
            video=self._video_path,
            video_shift_ms=shift - plan.pre_ms,
            ffmpeg_dir=self._resolve_ffmpeg_dir(),
        )

    def _layout_usage_summary(self) -> dict[str, tuple[int, int]]:
        """当前工程各布局的在用量（布局名 → (页面数, 歌词行数)）。

        有 ``page_plan`` 的源按页统计（权威页级引用）；无 ``page_plan`` 的
        旧源按行统计——两类口径分开报，不能把行数当页数。
        """

        pages_by_id: dict[str, int] = {}
        lines_by_index: dict[int, int] = {}
        for track in self._all_tracks():
            plan = track.page_plan
            if plan is not None:
                for section in plan.sections:
                    for page in section.pages:
                        layout_id = page.layout_id or "default"
                        pages_by_id[layout_id] = pages_by_id.get(layout_id, 0) + 1
            else:
                for line in track.lines:
                    index = int(getattr(line, "layout_index", 0) or 0)
                    if index >= 0 and not line.is_blank and line.chars:
                        lines_by_index[index] = lines_by_index.get(index, 0) + 1
        summary: dict[str, tuple[int, int]] = {}
        for layout in (self._style.default_layout, *self._style.layouts):
            pages = pages_by_id.get(str(layout.layout_id or ""), 0)
            if pages:
                summary[layout.name] = (pages, 0)
        for index, lines in lines_by_index.items():
            if 0 <= index <= len(self._style.layouts):
                name = self._style.layouts[index - 1].name if index else self._style.default_layout.name
                pages, known_lines = summary.get(name, (0, 0))
                summary[name] = (pages, known_lines + lines)
        return summary

    @staticmethod
    def _format_layout_usage(usage: tuple[int, int]) -> str:
        pages, lines = usage
        parts = []
        if pages:
            parts.append(render_text("{pages} 个页面", pages=pages))
        if lines:
            parts.append(render_text("{lines} 行歌词", lines=lines))
        return "、".join(parts)

    def _on_layout_deleted(
        self,
        deleted_index: int,
        deleted_name: str = "",
        deleted_layout_id: str = "",
    ) -> None:
        """布局被删除后修正歌词行引用（全部字幕源）：被删的回默认，其后的序号前移。

        工程内删除与布局预设库解耦（2026-10 口径）：库中条目保留，库的
        删除只在布局库管理对话框里做。
        """
        track_indices = tuple(range(len(self._all_tracks())))

        def _affected_usage(tracks) -> tuple[int, int]:
            pages = 0
            lines = 0
            for track in tracks:
                plan = track.page_plan
                if plan is not None:
                    pages += sum(
                        1
                        for page in getattr(plan, "pages", ())
                        if str(getattr(page, "layout_id", ""))
                        == deleted_layout_id
                    )
                else:
                    lines += sum(
                        1
                        for line in track.lines
                        if int(getattr(line, "layout_index", 0) or 0)
                        == deleted_index
                    )
            return pages, lines

        affected_usage = self._format_layout_usage(
            _affected_usage(self._all_tracks())
        )

        def repair_layout_references(tracks: tuple[TimingTrack, ...]) -> None:
            for track in tracks:
                if track.page_plan is not None:
                    track.page_plan = normalize_page_plan(track, self._style)
                    project_page_plan_to_legacy_fields(track, self._style)
                    continue
                for line in track.lines:
                    index = int(getattr(line, "layout_index", 0) or 0)
                    if index == deleted_index:
                        line.layout_index = 0
                    elif index > deleted_index:
                        line.layout_index = index - 1

        mutation = self._project_document.mutate_tracks(
            track_indices,
            repair_layout_references,
        )
        if mutation is not None and mutation.changed:
            top = self._undo_stack[-1] if self._undo_stack else None
            if top is not None and top[0] == "style":
                self._undo_stack[-1] = (
                    "style_tracks",
                    top[1],
                    top[2],
                    mutation.track_indices,
                    mutation.before,
                    mutation.after,
                )
            InfoBar.warning(
                title=render_text("已替换被删除的布局"),
                content=(
                    render_text("当前工程正在使用该布局（{affected_usage}），已改用能够容纳当前行数的项目布局。", affected_usage=affected_usage)
                    if affected_usage
                    else render_text("引用该布局的页面已改用能够容纳当前行数的项目布局。")
                ),
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=5000,
            )
            self._refresh_after_layout_assignment()

    def _refresh_after_layout_assignment(self) -> None:
        # track 是就地修改的，set_style 只为触发预览/列表重绘；副轨需重喂 worker。
        self._preview_panel.set_style(self._style)
        self._lyrics_panel.set_style(self._style)
        # 布局写在 track 上而不是 Style 上，``set_style`` 比对签名后会直接返回，
        # 「布局」列刷不到 —— 得单独叫一次。
        self._lyrics_panel.refresh_layout_assignments()
        self._sync_extra_tracks_to_preview()
        self._margin_check_timer.start()
        self._mark_project_dirty()

    def _format_layout_issue_lines(self, warnings: list) -> str:
        """余白警告 →「S1 P2 T1（第 3 行）、…」；测量结果没带定位时按当前轨道补。

        后台测量已带定位（与诊断缓存同源）；手搓 / 旧结果缺定位时才现算，
        常规路径不重复做分页解析。
        """

        if not warnings or all(warning.location for warning in warnings):
            return _format_warning_lines(warnings)
        issues = self._with_issue_locations(
            [
                _LayoutIssue(track_index=0, source_name="", warning=warning)
                for warning in warnings
            ]
        )
        return _format_warning_lines([issue.warning for issue in issues])

    def _collect_layout_issues(
        self,
        *,
        tracks: list | None = None,
        style: object | None = None,
        logical_w: int | None = None,
        logical_h: int | None = None,
        skia: object | None = None,
    ) -> list[_LayoutIssue | _TimingIssue]:
        """Collect margin, timing and page-placement diagnostics.

        ``skia`` measures with Skia's canonical geometry (what Skia draws);
        ``None`` or a Skia failure reports no layout issues for that track.

        参数可显式传入供后台线程使用（线程里不能读实时 self 状态，快照在
        调度时捕获）；缺省按 GUI 线程当前状态取（诊断对话框路径）。
        """
        if tracks is None:
            tracks = self._all_tracks()
        if style is None:
            style = self._style
        if logical_w is None:
            logical_w = self._screen_settings.width
        if logical_h is None:
            logical_h = self._screen_settings.height
        source_names = [render_text("主字幕"), *(source.name for source in self._extra_sources)]
        issues: list[_LayoutIssue | _TimingIssue] = []
        for track_index, track in enumerate(tracks):
            yield_to_gui()
            source_name = (
                source_names[track_index]
                if track_index < len(source_names)
                else render_text("字幕源 {track_index}", track_index=track_index + 1)
            )
            # 诊断结果只由 (track 内容, 样式的布局相关字段, 画面宽高) 决定。
            # 按输入签名逐轨缓存后，纯绘制字段（配色/发光/装饰等白名单项）
            # 的调整不再重跑整条测量链路——引擎缓存 key 用的同一份签名口径。
            cache_key = (
                value_signature(track),
                lyric_layout_style_signature(style),
                logical_w,
                logical_h,
                skia is not None,
            )
            cached = self._layout_issue_cache.get(track_index)
            if cached is None or cached[0] != cache_key:
                measured = ([], [])
                if skia is not None:
                    try:
                        measured = (
                            skia.margin_warnings(track, style, logical_w, logical_h),
                            skia.timing_diagnostics(logical_w, logical_h, track, style),
                        )
                    except Exception as exc:  # noqa: BLE001 — 测量失败只记日志
                        self._note_skia_editor_fallback(exc)
                warnings, diagnostics = measured
                self._layout_issue_cache[track_index] = (
                    cache_key,
                    (warnings, diagnostics),
                )
            else:
                warnings, diagnostics = cached[1]
            issues.extend(
                _LayoutIssue(
                    track_index=track_index,
                    source_name=source_name,
                    warning=warning,
                )
                for warning in warnings
                if 0 <= warning.line_index < len(track.lines)
            )
            issues.extend(
                _TimingIssue(
                    track_index=track_index,
                    source_name=source_name,
                    diagnostic=diagnostic,
                )
                for diagnostic in diagnostics
                if diagnostic.line_indices
                and all(
                    0 <= line_index < len(track.lines)
                    for line_index in diagnostic.line_indices
                )
            )
        return issues

    def _with_issue_locations(
        self, issues: list[_LayoutIssue | _TimingIssue]
    ) -> list[_LayoutIssue | _TimingIssue]:
        """补齐余白条目缺失的 S/P/T 定位（常规测量已自带，此处是兜底）。"""

        track = self._track_by_index(0)
        if track is None:
            return issues
        needs_fill = any(
            isinstance(issue, _LayoutIssue) and not issue.warning.location
            for issue in issues
        )
        if not needs_fill:
            return issues
        locators = line_locators(track, self._style)
        resolved: list[_LayoutIssue | _TimingIssue] = []
        for issue in issues:
            if isinstance(issue, _LayoutIssue) and not issue.warning.location:
                locator = locators.get(issue.warning.line_index)
                if locator is not None:
                    issue = replace(
                        issue,
                        warning=replace(issue.warning, location=locator.label()),
                    )
            resolved.append(issue)
        return resolved

    def _set_layout_issues(
        self, issues: list[_LayoutIssue | _TimingIssue]
    ) -> None:
        issues = self._with_issue_locations(issues)
        self._layout_issues = list(issues)
        self._layout_issues_ready = True
        if hasattr(self, "_layout_issues_button"):
            count = len(issues)
            bind_text(
                self._layout_issues_button.setToolTip, "RenderWindow",
                "当前字幕诊断（{count} 条）" if count else "当前字幕没有诊断信息", count=count,
            )
            bind_text(
                self._layout_issues_button.setAccessibleName, "RenderWindow",
                "当前字幕诊断，{count} 条" if count else "当前字幕没有诊断信息", count=count,
            )
            self._layout_issues_button.setVisible(bool(issues))
        if self._layout_issues_dialog is not None:
            self._layout_issues_dialog.set_issues(self._layout_issues)

    def _show_layout_issues(self) -> None:
        """Open or focus the persistent list of current lyrics problems.

        直接展示后台检查维护的结果，不再在 GUI 线程同步重算（多字幕源
        工程一次全量诊断要几百毫秒，会把界面冻住）；展示的同时补一次
        后台刷新，对话框开着时结果回来会自动更新。
        """
        if not self._layout_issues_ready:
            self._check_layout_margins()
        if self._layout_issues_ready and not self._layout_issues:
            fluent_info(
                self,
                render_text("当前字幕诊断"),
                render_text("没有发现歌词溢出、时间压缩或页面避让问题。"),
            )
            return
        if self._layout_issues_dialog is None:
            dialog = _LayoutIssuesDialog(self._layout_issues, self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.issueActivated.connect(self._jump_to_layout_issue)
            dialog.destroyed.connect(self._on_layout_issues_dialog_destroyed)
            self._layout_issues_dialog = dialog
        else:
            self._layout_issues_dialog.set_issues(self._layout_issues)
        self._layout_issues_dialog.show()
        self._layout_issues_dialog.raise_()
        self._layout_issues_dialog.activateWindow()
        if self._layout_issues_ready:
            self._check_layout_margins()

    def _on_layout_issues_dialog_destroyed(self, _object: object = None) -> None:
        self._layout_issues_dialog = None

    def _jump_to_layout_issue(self, track_index: int, line_index: int) -> None:
        """Switch source, select its row, seek, and reveal the preview window."""
        track = self._track_by_index(track_index)
        if track is None or not 0 <= line_index < len(track.lines):
            return
        self._active_title_index = None
        self._active_source_index = max(
            0,
            min(int(track_index), len(self._extra_sources)),
        )
        self._refresh_source_ui()
        self._refresh_lyrics_panel_source()
        self._lyrics_panel.select_row(line_index)
        self._on_lyrics_row_clicked(line_index)
        self._show_preview_window()

    def _check_layout_margins(self) -> None:
        """N3 式左右余白检查（全部字幕源）：溢出画面 → Warning；侵入余白 → Information。

        整轨排版重（真实工程上百毫秒到几百毫秒），放在 GUI 线程上会让每次
        调字号/描边宽都僵一次。挪后台线程计算，结果经队列信号回来；连续
        调参时只有最后一次算得的结果作数，跑的过程中又来新请求就补跑一次。
        """
        # QTimer.start(0) also changes the interval used by later start()
        # calls. Only the check released by the timeline should run immediately.
        if self._margin_check_timer.interval() == 0:
            self._margin_check_timer.setInterval(_MARGIN_CHECK_DELAY_MS)
        if not self._all_tracks():
            self._set_layout_issues([])
            self._last_margin_warning_key = ""
            self._layout_issue_cache.clear()
            return
        if self._margin_check_busy:
            self._margin_check_rerun_pending = True
            return
        if self._tracks_window_worker_busy:
            # 错峰：余白检查与轨道窗口重算、GPU configure 各自都是整轨排版，
            # 三路并行时 GIL 竞争会饿死 GUI 线程的事件循环（2026-10 打开/
            # 恢复工程「未响应」家族：py-spy 现场为 PyGILState_Ensure 等
            # GIL）。等轨道窗口重算完成（_on_tracks_view_windows_ready）再
            # 启动本检查，把并发排版降为串行 + GPU 一路。
            self._margin_check_waiting_for_tracks = True
            return
        tracks = list(self._all_tracks())
        style = self._style
        skia = self._skia_editor_measurements("diagnostics")
        if skia is not None and self._skia_editor_fonts_pending(
            tracks, style, self._check_layout_margins
        ):
            return
        self._margin_check_generation += 1
        generation = self._margin_check_generation
        logical_w = self._screen_settings.width
        logical_h = self._screen_settings.height

        def compute() -> None:
            try:
                with layout_pass(), render_progress_scope(
                    render_progress_reporter(
                        LAYOUT_STAGE_SPANS,
                        self._layoutCheckProgress.emit,
                    )
                ):
                    issues = self._collect_layout_issues(
                        tracks=tracks,
                        style=style,
                        logical_w=logical_w,
                        logical_h=logical_h,
                        skia=skia,
                    )
            except Exception:  # noqa: BLE001 — 检查失败不影响正常编辑
                logging.getLogger(__name__).exception("字幕余白检查后台计算失败")
                issues = None
            try:
                self._layoutIssuesReady.emit(generation, issues)
            except RuntimeError:
                # 窗口已销毁（测试清理 / 退出），后台结果无处可送。
                pass

        self._margin_check_busy = True
        self._layout_check_tooltip_timer.start()
        threading.Thread(
            target=compute, name="layout-margin-check", daemon=True
        ).start()

    def _on_layout_issues_ready(
        self, generation: int, issues: object
    ) -> None:
        if getattr(self, "_closing_window", False):
            return
        self._margin_check_busy = False
        self._dismiss_layout_check_tooltip()
        if self._margin_check_rerun_pending:
            self._margin_check_rerun_pending = False
            self._check_layout_margins()
            return
        if generation != self._margin_check_generation or issues is None:
            return
        self._set_layout_issues(issues)
        overflow = [
            issue.warning
            for issue in issues
            if isinstance(issue, _LayoutIssue)
            if issue.warning.level == "overflow"
        ]
        margin = [
            issue.warning
            for issue in issues
            if isinstance(issue, _LayoutIssue)
            if issue.warning.level == "margin"
        ]
        key = "|".join(
            (
                f"{issue.track_index}:{issue.warning.line_index}:{issue.warning.level}"
                if isinstance(issue, _LayoutIssue)
                else f"{issue.track_index}:{issue.diagnostic.kind}:"
                f"{','.join(map(str, issue.diagnostic.line_indices))}:"
                f"{issue.diagnostic.summary}"
            )
            for issue in issues
        )
        if key == self._last_margin_warning_key:
            return
        self._last_margin_warning_key = key
        if overflow:
            InfoBar.warning(
                title=render_text("字幕溢出画面"),
                content=render_text("{layout_issue_lines}超出画面范围，请调小字号或缩短该行。", layout_issue_lines=self._format_layout_issue_lines(overflow)),
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=5000,
            )
        elif margin:
            InfoBar.info(
                title=render_text("左右余白无法确保"),
                content=render_text("{layout_issue_lines}侵入左右余白。", layout_issue_lines=self._format_layout_issue_lines(margin)),
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=4000,
            )

    def _show_layout_check_tooltip(self) -> None:
        """检查仍在跑才弹进度提示；短检查（<600ms）不打扰用户。"""
        if getattr(self, "_closing_window", False):
            return
        if not self._margin_check_busy or self._layout_check_tooltip is not None:
            return
        tooltip = RenderProgressTip(render_text("正在检查字幕布局"), render_text("准备中…"), self)
        tooltip.move(tooltip.getSuitablePos())
        tooltip.show()
        self._layout_check_tooltip = tooltip

    def _on_layout_check_progress(self, percent: int, stage: str) -> None:
        if self._layout_check_tooltip is not None:
            self._layout_check_tooltip.setContent(
                progress_text(LocalizedText("RenderEditor", RENDER_STAGE_LABELS.get(stage, stage)), percent)
            )

    def _dismiss_layout_check_tooltip(self) -> None:
        self._layout_check_tooltip_timer.stop()
        tooltip = self._layout_check_tooltip
        self._layout_check_tooltip = None
        if tooltip is not None:
            tooltip.setState(True)
            tooltip.hide()
            tooltip.deleteLater()

    def _apply_style_presets(self, presets: dict) -> None:
        self._style_presets = _style_presets_from_dict(presets)
        if hasattr(self, "_lyrics_panel") and self._lyrics_panel is not None:
            self._lyrics_panel.set_role_options(self._merged_role_options())
        self._save_persisted_state()

    def _apply_style_preset_order(self, order: list[str]) -> None:
        """Reorder existing objects; defer serialization and disk IO until idle."""
        if len(order) != len(self._style_presets) or set(order) != set(self._style_presets):
            return
        if order == list(self._style_presets):
            return
        self._style_presets = {preset_id: self._style_presets[preset_id] for preset_id in order}
        self._schedule_persisted_state_save()

    def _on_export_screen_changed(self, *_args, video_info=None) -> None:
        if (
            self._syncing_screen_controls
            or self._export_controls.size_preset_controller.applying_preset
        ):
            return
        # 画面尺寸（宽/高/帧率）与随之重算的样式快照一起入撤销栈：
        # 误触改动可以用 Ctrl+Z 整体撤回（_rescale_layout_for_height 本身
        # 不入样式撤销栈，快照在这里统一补）。
        old_screen = screen_settings_to_dict(self._screen_settings)
        old_style = style_to_dict(self._style)
        fps_data = self._export_fps_combo.currentData()
        settings = ScreenSettings(
            preset_key="custom",
            par=self._screen_settings.par,
            width=self._export_width_spin.value(),
            height=self._export_height_spin.value(),
            fps=self._export_fps_value(),
            resolution_mode=str(self._export_controls.size_preset_combo.currentData()),
            fps_mode=str(fps_data) if isinstance(fps_data, str) else "fixed",
        )
        try:
            source = video_info if video_info is not None else self._video_info
            if source is not None:
                settings = resolve_source_screen(settings, source)
            else:
                # Empty-state controls show usable values, while untouched axes
                # retain the default to follow a video when one is loaded.
                old = self._screen_settings
                if (
                    old.resolution_mode in SOURCE_SCREEN_MODES
                    and settings.resolution_mode == match_canvas_size_key(old.width, old.height)
                    and (settings.width, settings.height) == (old.width, old.height)
                ):
                    settings = replace(settings, resolution_mode=old.resolution_mode)
                fallback_fps_mode = "fixed" if old.fps in SCREEN_FPS_OPTIONS else "custom"
                if (
                    old.fps_mode in SOURCE_SCREEN_MODES
                    and settings.fps_mode == fallback_fps_mode
                    and settings.fps == old.fps
                ):
                    settings = replace(settings, fps_mode=old.fps_mode)
        except ValueError as exc:
            self._set_export_screen_controls(self._screen_settings)
            fluent_warning(self, render_text("画面配置不可用"), localized_processing_message(exc))
            return
        self._screen_settings = replace(
            settings,
            preset_key=match_screen_preset_key(
                settings.width, settings.height, settings.par,
            ),
        )
        self._set_export_screen_controls(self._screen_settings, video_info=source)
        self._reflow_player(old_screen["width"], old_screen["height"])
        self._sync_preview_output_size()
        self._refresh_export_format_label()
        self._transport_bar.set_preview_fps(self._screen_settings.fps)
        self._rescale_layout_for_height(self._screen_settings.height)
        self._margin_check_timer.start()
        self._schedule_persisted_state_save()
        self._mark_project_dirty()
        self._record_screen_undo(old_screen, old_style)

    def _reflow_player(self, old_width: int, old_height: int) -> None:
        """只随用户改画幅（含撤销）重排完整的内置场景。打开工程或手动摆过的元件保留原位。"""
        settings = self._screen_settings
        if self._loading_project or old_width * settings.height == settings.width * old_height:
            return
        config = self._project_document.audio_visualizer
        if config is None:
            return
        from krok_helper.subtitle_render.domain.player_scenes import player_elements, player_scene_of

        key = player_scene_of(config.elements, old_width / old_height)
        if key:
            elements = player_elements(key, settings.width / settings.height, config.elements)
            if elements != config.elements:
                self._restore_visualizer(replace(config, elements=elements))

    def _record_screen_undo(self, old_screen: dict, old_style: dict) -> None:
        """画面尺寸 + 高度重算样式入撤销栈；连续微调按 1.2s 窗口合并。"""
        new_screen = screen_settings_to_dict(self._screen_settings)
        new_style = style_to_dict(self._style)
        if old_screen == new_screen and old_style == new_style:
            return
        now = time.monotonic()
        top = self._undo_stack[-1] if self._undo_stack else None
        if (
            top is not None
            and top[0] == "screen"
            and now - top[5] <= self._STYLE_UNDO_MERGE_WINDOW_S
        ):
            # 合并：保留最早的旧快照，滚动更新新值与时间戳。
            if top[1] == new_screen and top[2] == new_style:
                self._undo_stack.pop()
            else:
                self._undo_stack[-1] = (
                    "screen", top[1], top[2], new_screen, new_style, now,
                )
        else:
            self._undo_stack.append(
                ("screen", old_screen, old_style, new_screen, new_style, now)
            )
            del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()

    def _restore_screen(self, screen_payload: object, style_payload: object) -> bool:
        """撤销/重做时整体恢复画面尺寸与配套样式（不再录制新的撤销记录）。"""
        if not isinstance(screen_payload, dict):
            return False
        settings = screen_settings_from_dict(screen_payload)
        before = self._screen_settings
        self._screen_settings = settings
        self._set_export_screen_controls(settings)
        self._reflow_player(before.width, before.height)
        self._sync_preview_output_size()
        self._refresh_export_format_label()
        self._transport_bar.set_preview_fps(settings.fps)
        self._margin_check_timer.start()
        self._schedule_persisted_state_save()
        self._mark_project_dirty()
        return self._restore_style(style_payload)

    def _set_export_screen_controls(
        self, settings: ScreenSettings, *, video_info: Optional[MediaInfo] = None
    ) -> None:
        self._syncing_screen_controls = True
        try:
            info = video_info if video_info is not None else self._video_info
            size_available = bool(info and info.video_width and info.video_height)
            fps_available = bool(info and info.video_fps and isfinite(info.video_fps) and info.video_fps > 0)
            resolution_mode = settings.resolution_mode
            fps_mode = settings.fps_mode
            if resolution_mode in SOURCE_SCREEN_MODES and not size_available:
                resolution_mode = match_canvas_size_key(settings.width, settings.height)
            if fps_mode in SOURCE_SCREEN_MODES and not fps_available:
                fps_mode = "fixed" if settings.fps in SCREEN_FPS_OPTIONS else "custom"
            self._export_width_spin.setValue(settings.width)
            self._export_height_spin.setValue(settings.height)
            self._set_export_fps_value(settings.fps)
            controls = self._export_controls
            for combo, available in (
                (controls.size_preset_combo, size_available),
                (self._export_fps_combo, fps_available),
            ):
                for key in SOURCE_SCREEN_MODES:
                    combo.setItemEnabled(combo.findData(key), available)
            controls.size_preset_controller.set_mode(resolution_mode)
            fps_key = settings.fps if fps_mode == "fixed" else fps_mode
            index = self._export_fps_combo.findData(fps_key)
            self._export_fps_combo.setCurrentIndex(
                index if index >= 0 else self._export_fps_combo.findData("custom")
            )
            self._export_width_spin.setEnabled(resolution_mode == "custom")
            self._export_height_spin.setEnabled(resolution_mode == "custom")
            controls.fps_spin.setEnabled(self._export_fps_combo.currentData() == "custom")
        finally:
            self._syncing_screen_controls = False
        if hasattr(self, "_property_panel"):
            self._property_panel.set_output_size(settings.width, settings.height)
            self._property_panel.set_screen_size(
                settings.width, settings.height, settings.fps,
                resolution_mode=resolution_mode, fps_mode=fps_mode,
                size_available=size_available, fps_available=fps_available,
            )

    def _flush_export_spin_edits(self) -> None:
        """提交宽/高输入框里尚未失焦的键盘编辑（导出 / 保存前兜底）。

        宽/高是纯输入框（ExportSizeEdit），键入中的文本要等回车或失焦
        才生效；窗口级快捷键（如 Ctrl+S）不会移走焦点，这里手动收敛一次。
        只提交完整且在范围内的文本，半成品（清空、暂时越界）保持原样，
        留给用户继续输入或失焦时回退——与属性面板数值字段的既定语义一致。
        """
        self._export_width_spin.flush_editing()
        self._export_height_spin.flush_editing()
        self._export_controls.fps_spin.interpretText()
        if hasattr(self, "_property_panel"):
            self._property_panel.flush_screen_edits()

    def _export_fps_value(self) -> int | float:
        data = self._export_fps_combo.currentData()
        if data in SCREEN_FPS_OPTIONS:
            return int(data)
        if data in SOURCE_SCREEN_MODES:
            # Retain the full-precision rate; the spin box is only its display.
            return self._screen_settings.fps
        value = self._export_controls.fps_spin.value()
        if value == round(self._screen_settings.fps, self._export_controls.fps_spin.decimals()):
            return self._screen_settings.fps
        return int(value) if value.is_integer() else value

    def _set_export_fps_value(self, fps: int | float) -> None:
        spin = self._export_controls.fps_spin
        blocked = spin.blockSignals(True)
        spin.setMinimum(0.01)
        spin.setMaximum(max(1000, fps))
        spin.setValue(fps)
        spin.blockSignals(blocked)
        index = self._export_fps_combo.findData(fps)
        self._export_fps_combo.setCurrentIndex(
            index if index >= 0 else self._export_fps_combo.findData("custom")
        )

    def _sync_source_screen_options(self) -> None:
        if hasattr(self, "_export_controls"):
            self._set_export_screen_controls(self._screen_settings)

    def _on_output_settings_changed(self) -> None:
        if self._loading_project:
            return
        self._remember_local_export_defaults()
        self._schedule_persisted_state_save()
        self._mark_project_dirty()

    def _remember_local_export_defaults(self) -> None:
        self._local_output_preferences.update(
            {
                "encoder_mode": str(
                    self._export_encoder_combo.currentData() or ENCODER_CPU
                ),
                "codec": self._export_codec_value(),
                "preset": str(
                    self._export_preset_combo.currentData() or DEFAULT_CPU_PRESET
                ),
                "crf": normalize_quality(self._export_crf_spin.value()),
                "bitrate_mbps": int(self._export_bitrate_spin.value()),
                "encoding_parallelism": int(self._export_parallelism_spin.value()),
            }
        )

    def _note_retired_skia_preference(self) -> None:
        """Remember whether this user had turned Skia off; the switch is gone.

        The next save drops ``use_skia_backend``; the first export of the
        session logs one line saying subtitles now always use Skia.
        """
        self._retired_skia_preference_notice = False
        try:
            data = self._initial_settings
            output = data.get("output") if isinstance(data.get("output"), dict) else {}
        except Exception:
            return
        if output.get("use_skia_backend") is False:
            logging.getLogger(__name__).info("旧偏好 use_skia_backend=False 已不再生效，字幕统一使用 Skia")
            self._retired_skia_preference_notice = True

    def _on_skia_preview_fallback(self, _reason: str = "") -> None:
        """Skia GPU 预览失败后已改用 Skia Raster：同步取消勾选 GPU 预览。

        只影响本次运行：保存时仍写回用户原来的 GPU 预览选择，避免一次
        偶发的设备故障把 GPU 预览永久关掉。用户手动切换后以手动选择为准。
        """
        if hasattr(self, "_gpu_preview_check") and self._gpu_preview_check.isChecked():
            self._gpu_preview_runtime_fallback = True
            previous = self._gpu_preview_check.blockSignals(True)
            try:
                self._gpu_preview_check.setChecked(False)
            finally:
                self._gpu_preview_check.blockSignals(previous)
        self._on_editor_measurement_backend_changed()

    def _on_gpu_preview_changed(self, enabled: bool) -> None:
        """Apply and persist the experimental subtitle-preview backend."""
        self._gpu_preview_runtime_fallback = False
        self._preview_preference_controller.apply_gpu_enabled(enabled)

    def _on_preview_quality_changed(self, quality: str) -> None:
        """Apply and persist a local preview-only raster quality preference."""
        self._preview_preference_controller.apply_quality(quality)
        self._preview_panel.set_roll_preview_quality(quality)

    def _on_gpu_export_changed(self, _enabled: bool) -> None:
        """Persist GPU subtitle export independently from encoder selection."""
        self._save_persisted_state()

    def _dismiss_error_info_bars(self) -> None:
        """关窗/退出时收起仍在显示的常驻错误提示条。"""
        active_bars = getattr(self, "_active_error_info_bars", None)
        if not active_bars:
            return
        bars = list(active_bars.values())
        active_bars.clear()
        for bar in bars:
            try:
                bar.close()
                bar.hide()
            except RuntimeError:
                pass

    def _show_error_info_bar(
        self,
        title: str,
        content: str,
        *,
        dedup_key: Optional[str] = None,
    ) -> Optional[InfoBar]:
        """在右下角展示常驻错误提示，必须由用户点击右上角 × 关闭。

        同 ``dedup_key``（默认按 ``(title, content)``）尚未关闭的旧提示会被先关掉再展示
        最新一条，避免同类错误反复触发时在右下角无限堆叠。
        """
        text = str(content)
        key = dedup_key if dedup_key is not None else f"{title}\0{text}"
        active_bars = getattr(self, "_active_error_info_bars", None)
        if active_bars is None:
            active_bars = {}
            self._active_error_info_bars = active_bars
        previous = active_bars.pop(key, None)
        if previous is not None:
            try:
                previous.close()
                previous.hide()
            except RuntimeError:
                pass

        bar = InfoBar.error(
            title=title,
            content=text,
            orient=Qt.Orientation.Vertical,
            isClosable=True,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=-1,
            parent=self,
        )
        if bar is None:
            return None

        # 允许用户选中复制错误细节（如 Skia stderr / 文件路径），方便排查或反馈。
        content_label = getattr(bar, "contentLabel", None)
        if content_label is not None and hasattr(content_label, "setTextInteractionFlags"):
            content_label.setTextInteractionFlags(
                content_label.textInteractionFlags()
                | Qt.TextInteractionFlag.TextSelectableByMouse
            )
        # 保险：与工作台其他 InfoBar 保持一致，避免滑入动画不推进时停在视口外。
        ani = bar.property("slideAni") if hasattr(bar, "property") else None
        if ani is not None and ani.endValue() is not None:
            bar.move(ani.endValue())

        active_bars[key] = bar

        def _release(_obj=None, bar_key=key, target=bar) -> None:
            if active_bars.get(bar_key) is target:
                active_bars.pop(bar_key, None)

        closed_signal = getattr(bar, "closedSignal", None)
        if closed_signal is not None:
            closed_signal.connect(_release)
        destroyed_signal = getattr(bar, "destroyed", None)
        if destroyed_signal is not None:
            destroyed_signal.connect(_release)
        return bar

    def _on_skia_preview_omitted(self, message: str) -> None:
        # Every reconfigure repeats the same omission; tell the user once per change.
        if message == getattr(self, "_last_skia_omission", None):
            return
        self._last_skia_omission = message
        logging.getLogger(__name__).warning("界面提示[Skia 字幕渲染]: %s", message)
        InfoBar.warning(
            title=render_text("Skia 字幕渲染"),
            content=message,
            orient=Qt.Orientation.Vertical,
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=8000,
        )

    _FONT_USE_PARTS = {
        ("main", False): "主文字（日文）", ("main", True): "主文字（英数）",
        ("ruby", False): "注音（日文）", ("ruby", True): "注音（英数）",
        ("title", False): "标题（日文）", ("title", True): "标题（英数）",
    }

    def _font_use_text(self, use: tuple) -> str:
        owner, name, part, latin = use
        where = render_text(self._FONT_USE_PARTS[part, bool(latin)])
        if owner == "info":
            return render_text("音频可视化的歌曲信息")
        if owner == "player":
            return render_text("播放器场景的{part}", part=where)
        if owner == "lower":
            return render_text("下层{part}", part=where)
        if owner == "role":
            return render_text("角色「{role}」的{part}", role=name, part=where)
        if owner == "singer":
            return render_text("演唱者 {index} 的{part}", index=name, part=where)
        if owner == "title":
            return render_text("标题「{title}」的{part}", title=name, part=where)
        return render_text("默认样式的{part}", part=where)

    def _report_missing_project_fonts(self) -> None:
        """工程装配完成后，一次列出样式里引用了、本机却没有的字体及其所在样式。"""
        missing, self._project_missing_fonts = getattr(self, "_project_missing_fonts", None), {}
        if not missing:
            return
        rows = []
        for family, uses in sorted(missing.items()):
            rows.append(render_text("• 「{src}」", src=family))
            shown = "、".join(self._font_use_text(use) for use in uses[:6])
            rows.append(
                render_text("└ 用于：{uses} 等 {count} 处", uses=shown, count=len(uses)) if len(uses) > 6
                else render_text("└ 用于：{uses}", uses=shown)
            )
        message = render_text(
            "以下工程字体本机未安装，已改用系统字体显示：\n{rows}\n"
            "安装后点字体栏的「重新载入系统字体」恢复。", rows="\n".join(rows),
        )
        logging.getLogger(__name__).warning("界面提示[工程字体缺失]: %s", message)
        fluent_warning(self, render_text("项目已打开，但部分字体未安装"), message, copyable=True)

    def _on_gpu_preview_fallback(self, message: str) -> None:
        self._preview_preference_controller.report_gpu_fallback(message)

    def _show_gpu_preview_fallback(self, message: str) -> None:
        # 错误细节常带 sidecar 诊断（stderr 尾巴等），常驻显示直到用户手动关闭。
        title = render_text("Skia 字幕渲染")
        logging.getLogger(__name__).warning("界面提示[%s]: %s", title, message)
        self._show_error_info_bar(
            title,
            str(message),
            dedup_key=f"gpu-preview-fallback:{title}",
        )

    def _on_scheme_selection_changed(self, key: str) -> None:
        self._selected_scheme_key = key
        self._schedule_persisted_state_save()
        self._mark_project_dirty()

    def _merged_role_options(self) -> list[str]:
        """返回属性面板当前可分配角色，供歌词列表与逐字符编辑器使用。

        预设库只是可复用模板，不代表当前项目里的角色；但用户通过预设库
        “导入为项目角色”的方案已经进入属性面板角色导航，必须在首次分配前
        同步到左侧歌词表格。``role_names`` 是方案表的镜像（见面板
        ``_reconcile_registry_with_schemes``），内容反推只用来兜住尚未物化的
        名字——正常流程下两者一致，并集只是防御。
        """
        if hasattr(self, "_property_panel"):
            options = self._property_panel.role_names
            seen = set(options)
            for name in self._content_role_options():
                if name not in seen:
                    seen.add(name)
                    options.append(name)
            return options
        return self._content_role_options()

    def _content_role_options(self) -> list[str]:
        """歌词与标题实际引用的角色名；不混入历史预设。"""
        options: list[str] = []
        seen: set[str] = set()
        for track in self._all_tracks():
            for name in track.role_options:
                if name and name != TITLE_SCHEME_NAME and name not in seen:
                    seen.add(name)
                    options.append(name)
        for title in self._style.title_overlays:
            # 按渲染/编辑同一套矩阵读取：原始数据里超出当前文字的残留格子
            # 不算项目角色，否则删掉的角色会被反推回来。
            for row in normalize_title_char_role_labels(
                title.text_template, title.char_role_labels
            ):
                for label in row:
                    name = str(label or "").strip()
                    if name and name != TITLE_SCHEME_NAME and name not in seen:
                        seen.add(name)
                        options.append(name)
            # 标题的行前 / 行内导唱符同样按名字引用角色（改名 / 删除的改写
            # 链也覆盖它们），这里漏扫会让只挂在导唱符上的角色对「出现的
            # 角色必须入方案表」的统计不可见。
            for symbol in (
                *title.guide_symbols.values(),
                *title.inline_guide_symbols.values(),
            ):
                for label in guide_symbol_role_labels(symbol):
                    name = str(label or "").strip()
                    if name and name != TITLE_SCHEME_NAME and name not in seen:
                        seen.add(name)
                        options.append(name)
        return options

    def _freeze_title_template_for_character_edit(self) -> None:
        """逐字编辑前固定实际展示文字，使编辑与写回使用相同的行和单元格。"""
        title = self._active_title_overlay()
        if title is None or self._timing_track is None:
            return
        resolved = resolve_title_text(title, self._timing_track)
        # Even literal titles can change here: combining marks join their base.
        # Freeze the same text the picker used so its label indices still match.
        if resolved == title.text_template:
            return
        if not resolved:
            InfoBar.warning(
                title=render_text("标题为空"),
                content=render_text("请先在标题页输入文字，再进行逐字符角色分配。"),
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=3000,
            )
            return
        self._replace_active_title_overlay(freeze_title_text(title, self._timing_track))
        InfoBar.info(
            title=render_text("标题文字已固定"),
            content=render_text("已固定为当前显示的文字，可逐字符分配角色。"),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2500,
        )

    def _title_template_rows(self, title: TitleOverlay, rows: list[int]) -> list[int]:
        """歌词列表只列显示出来的标题行；写回模板前换成模板行号。"""
        if self._timing_track is None:
            return rows
        shown = title_template_rows(title, self._timing_track)
        return [shown[int(row)] for row in rows if 0 <= int(row) < len(shown)]

    def _on_lyrics_role_changed(self, row: int, role_name: str) -> None:
        """用户修改了某句歌词的角色时，将角色名写入该行所有字素（当前选中源）。"""
        if self._title_source_active:
            self._on_lyrics_roles_changed([row], role_name)
            return
        track = self._active_track()
        if track is None:
            return
        if row < 0 or row >= len(track.lines):
            return
        label = role_name.strip() if role_name else None
        self._set_line_role_labels(
            track, row, [label for _ch in track.lines[row].chars]
        )

    def _on_lyrics_roles_changed(self, rows: list[int], role_name: str) -> None:
        """把一个角色方案批量覆盖到所选歌词行，并作为一条命令撤销/重做。"""
        if self._title_source_active:
            # 整行覆盖不展开 {title} / {artist}：整行角色本来就与字符数无关。
            title = self._active_title_overlay()
            if title is None:
                return
            assignment = assign_role_to_title_rows(
                title, self._title_template_rows(title, rows), role_name
            )
            if assignment is None:
                return
            if assignment.role_label:
                self._materialize_role_schemes({assignment.role_label})
            self._replace_active_title_overlay(assignment.title)
            return
        track_index = self._active_source_index
        track = self._track_by_index(track_index)
        if track is None:
            return
        assignment = assign_role_to_track_rows(track, rows, role_name)
        if assignment is None:
            return
        if assignment.role_label:
            self._materialize_role_schemes({assignment.role_label})
        self._undo_stack.append(
            (
                (
                    "inline_roles_batch"
                    if assignment.includes_guide_symbols
                    else "char_roles_batch"
                ),
                track_index,
                assignment.rows,
                assignment.old_values,
                assignment.new_values,
            )
        )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_role_labels_changed(assignment.rows)

    def _on_lyrics_char_roles_changed(self, row: int, labels: list) -> None:
        """行内逐字符角色编辑器确定后写回（当前选中源）。"""
        if self._title_source_active:
            self._set_title_role_labels(row, labels)
            return
        track = self._active_track()
        if track is None:
            return
        if row < 0 or row >= len(track.lines):
            return
        line = track.lines[row]
        if len(labels) != len(line.chars):
            return
        normalized = [str(label).strip() or None if label else None for label in labels]
        self._set_line_role_labels(track, row, normalized)

    def _on_guide_symbol_import_requested(self, rows: list[int]) -> None:
        if self._title_source_active:
            self._import_title_guide_symbols(rows)
            return
        track = self._active_track()
        if track is None:
            return
        valid_rows = tuple(
            sorted(
                {
                    int(row)
                    for row in rows
                    if 0 <= int(row) < len(track.lines)
                    and track.lines[int(row)].chars
                    and not track.lines[int(row)].is_blank
                }
            )
        )
        if not valid_rows:
            return
        start_dir = str(self._subtitle_path.parent) if self._subtitle_path else ""
        # 先在图片导唱符设置里选定走字前/后图片（自选槽位）与选项，再走
        # 共用的数量/间隔设置；走字前选 SVG 时保持原有矢量替换流程。
        bitmap_dialog = GuideBitmapSettingsDialog(
            start_dir=start_dir, parent=self
        )
        if bitmap_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        current = track.lines[valid_rows[0]].guide_symbol
        settings_dialog = _GuideSymbolSettingsDialog(
            count=current.count if current is not None else 1,
            interval_ms=current.duration_ms if current is not None else 1000,
            parent=self,
        )
        if settings_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        count, duration_ms = settings_dialog.settings()
        symbol = guide_symbol_from_bitmap_dialog(
            bitmap_dialog, duration_ms=duration_ms, count=count
        )
        if symbol is None:
            return
        old_values = tuple(track.lines[row].guide_symbol for row in valid_rows)
        new_values = tuple(symbol for _row in valid_rows)
        if old_values == new_values:
            return
        for row in valid_rows:
            track.lines[row].guide_symbol = symbol
        self._undo_stack.append(
            ("guide_symbols", self._active_source_index, valid_rows, old_values, new_values)
        )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_guide_symbols_changed(valid_rows)

    @staticmethod
    def _style_change_paths_mergeable(
        previous: frozenset[str], current: frozenset[str]
    ) -> bool:
        """Treat a newly materialized mapping and its leaf edit as one action."""
        if previous == current:
            return True
        if len(previous) != 1 or len(current) != 1:
            return False
        old_path = next(iter(previous))
        new_path = next(iter(current))
        return old_path.startswith(new_path + ".") or new_path.startswith(old_path + ".")

    def _on_auto_chorus_requested(self) -> None:
        """右键「自动识别和声…」：整个歌词源按括号分配角色。"""
        track = self._active_track()
        if track is None or self._title_source_active:
            return
        role_options = self._content_role_options()
        dialog = AutoChorusDialog(
            role_options=role_options,
            selected_role=(
                self._auto_chorus_role
                if self._auto_chorus_role in role_options
                else pick_chorus_role(role_options) if role_options else ""
            ),
            begin_chars=self._auto_chorus_begin_chars,
            end_chars=self._auto_chorus_end_chars,
            overwrite=self._auto_chorus_overwrite,
            auto_apply=self._auto_chorus_auto_apply,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        role = dialog.selected_role().strip() or pick_chorus_role(role_options)
        self._auto_chorus_role = role
        self._auto_chorus_begin_chars = dialog.begin_chars()
        self._auto_chorus_end_chars = dialog.end_chars()
        self._auto_chorus_overwrite = dialog.overwrite()
        self._auto_chorus_auto_apply = dialog.auto_apply()
        self._schedule_persisted_state_save()

        changed_rows = self._apply_auto_chorus_roles(
            track,
            role=role,
            begin_chars=self._auto_chorus_begin_chars,
            end_chars=self._auto_chorus_end_chars,
            overwrite=self._auto_chorus_overwrite,
        )
        if not changed_rows:
            fluent_info(
                self,
                render_text("没有找到和声"),
                render_text("整个歌词源里没有成对的起止字符，或者括号里的字符都已经分配过角色。"),
            )
            return
        InfoBar.success(
            title=render_text("已识别和声"),
            content=render_text("{count} 行的括号内容已分配到「{role}」。", count=len(changed_rows), role=role),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2500,
        )

    def _apply_auto_chorus_roles(
        self,
        track: TimingTrack,
        *,
        role: str,
        begin_chars: str,
        end_chars: str,
        overwrite: bool,
    ) -> tuple[int, ...]:
        """整源写回；**整批只入一条撤销**，否则撤销要按几十次。

        不动 ``line.guide_symbol``：导唱符是行首的引导标记，不属于括号里的和声段。
        """
        track_index = self._active_source_index
        rows: list[int] = []
        old_values: list[tuple] = []
        new_values: list[tuple] = []
        for row, line in enumerate(track.lines):
            if line.is_blank or not line.chars:
                continue
            current = [ch.role_label for ch in line.chars]
            updated = apply_chorus_roles(
                [ch.text for ch in line.chars],
                current,
                role,
                begin_chars=begin_chars,
                end_chars=end_chars,
                overwrite=overwrite,
            )
            if tuple(updated) == tuple(current):
                continue
            rows.append(row)
            old_values.append(tuple(current))
            new_values.append(tuple(updated))
        if not rows:
            return ()
        for row, labels in zip(rows, new_values):
            for ch, label in zip(track.lines[row].chars, labels):
                ch.role_label = label
        # 全新的角色名靠 _materialize_role_schemes → merge_roles →
        # _ensure_role_schemes 建出配色方案（不建 painter 解析不到、颜色不会
        # 变）。它会另外留一条 style 撤销记录（"新建了一个配色方案"本来就该
        # 能单独撤销），排在角色那条前面，所以第一次撤销撤的仍然是角色分配。
        # merge 只增不减：暂时没有字符引用的角色（配色方案还在）不会被清出下拉。
        self._materialize_role_schemes({role})
        self._undo_stack.append(
            (
                "char_roles_batch",
                track_index,
                tuple(rows),
                tuple(old_values),
                tuple(new_values),
            )
        )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_role_labels_changed(tuple(rows))
        return tuple(rows)

    def _auto_apply_chorus_on_import(self, track: Optional[TimingTrack]) -> None:
        """新歌词源落位后按记忆参数自动识别括号和声（弹窗里可关）。

        只在普通导入路径调用（``_loading_project`` 由调用点排除）：打开
        .yurika / .n3proj 工程时角色是持久化的创作数据，不走这里。
        """
        if not self._auto_chorus_auto_apply or self._title_source_active:
            return
        if track is None or not (
            self._auto_chorus_begin_chars and self._auto_chorus_end_chars
        ):
            return
        role_options = self._content_role_options()
        role = (
            self._auto_chorus_role
            if self._auto_chorus_role in role_options
            else pick_chorus_role(role_options)
        )
        changed_rows = self._apply_auto_chorus_roles(
            track,
            role=role,
            begin_chars=self._auto_chorus_begin_chars,
            end_chars=self._auto_chorus_end_chars,
            overwrite=self._auto_chorus_overwrite,
        )
        if not changed_rows:
            # 没有括号的源每次导入都弹提示只会变成噪音。
            return
        InfoBar.success(
            title=render_text("已自动识别和声"),
            content=(
                render_text("导入时按括号把 {count} 行内容分配到「{role}」。可在「加载字幕设置 → 自动识别和声…」里调整。", count=len(changed_rows), role=role)
            ),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2500,
        )

    def _import_title_guide_symbols(self, rows: list[int]) -> None:
        """标题条目的「导入图片导唱符…」：写进该条目的逐行行前导唱符。

        与歌词共用同一组设置对话框；标题永不走字，位图恒取「走字前」一侧，
        ``interval``（走字节奏）不生效仅保留在数据里。写回走
        ``_replace_active_title_overlay``，撤销 / 刷新与标题逐字角色同路。
        """
        self._freeze_title_template_for_character_edit()
        title = self._active_title_overlay()
        if title is None or self._timing_track is None:
            return
        lines = title.text_template.split("\n")
        valid_rows = tuple(
            sorted(
                {
                    int(row)
                    for row in rows
                    if 0 <= int(row) < len(lines) and lines[int(row)].strip()
                }
            )
        )
        if not valid_rows:
            return
        start_dir = str(self._subtitle_path.parent) if self._subtitle_path else ""
        bitmap_dialog = GuideBitmapSettingsDialog(start_dir=start_dir, parent=self)
        if bitmap_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        current = title.guide_symbols.get(valid_rows[0])
        settings_dialog = _GuideSymbolSettingsDialog(
            count=current.count if current is not None else 1,
            interval_ms=current.duration_ms if current is not None else 1000,
            parent=self,
        )
        if settings_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        count, duration_ms = settings_dialog.settings()
        symbol = guide_symbol_from_bitmap_dialog(
            bitmap_dialog, duration_ms=duration_ms, count=count
        )
        if symbol is None:
            return
        old_values = tuple(title.guide_symbols.get(row) for row in valid_rows)
        new_values = tuple(symbol for _row in valid_rows)
        if old_values == new_values:
            return
        symbols = dict(title.guide_symbols)
        for row in valid_rows:
            symbols[row] = symbol
        self._replace_active_title_overlay(replace(title, guide_symbols=symbols))

    def _on_guide_prefix_replace_requested(self) -> None:
        track = self._active_track()
        if track is None or self._title_source_active:
            return
        start_dir = str(self._subtitle_path.parent) if self._subtitle_path else ""
        dialog = GuidePrefixReplaceDialog(
            track,
            start_dir=start_dir,
            role_options_provider=self._guide_role_scheme_options,
            parent=self,
        )

        def source_is_current() -> bool:
            if self._title_source_active or self._active_track() is not track:
                fluent_warning(
                    dialog, render_text("字幕源已切换"),
                    render_text("请切回打开此窗口时的字幕源后再应用；如果原字幕源已移除，请关闭窗口并重新打开。"),
                )
                return False
            return True

        def apply_replacements() -> None:
            if source_is_current():
                self._apply_guide_prefix_replacements(dialog, track)

        def apply_role(matches: object, role_name: str) -> None:
            if source_is_current():
                self._on_guide_matches_role_scheme_requested(matches, role_name)

        dialog.applyRequested.connect(apply_replacements)
        dialog.roleSchemeApplyRequested.connect(apply_role)
        try:
            dialog.exec()
        finally:
            try:
                dialog.deleteLater()
            except RuntimeError:
                pass  # Parent destruction may already have ended the nested loop.

    def _apply_guide_prefix_replacements(
        self, dialog: GuidePrefixReplaceDialog, track: TimingTrack,
    ) -> None:
        # Apply is independent of dialog acceptance, so preview and undo update
        # immediately while the user keeps editing the same selection.
        self._schedule_persisted_state_save()
        before_path = dialog.before_path()
        after_path = dialog.after_path()
        selected = dialog.selected_matches()
        if (before_path is None and after_path is None) or not selected:
            return
        try:
            base_symbol = import_guide_image(before_path, after_path, dialog.bitmap_options())
        except GuideSymbolImportError as exc:
            fluent_error(dialog, render_text("无法导入导唱符"), localized_processing_message(exc))
            return

        candidate_rows = tuple(
            sorted({match.row for match in selected if 0 <= match.row < len(track.lines)})
        )
        old_by_row = {
            row: (
                track.lines[row].guide_symbol,
                tuple(sorted(track.lines[row].inline_guide_symbols.items())),
            )
            for row in candidate_rows
        }
        applied_rows: set[int] = set()
        applied_matches: list[GuidePrefixMatch] = []
        for match in selected:
            if not 0 <= match.row < len(track.lines):
                continue
            line = track.lines[match.row]
            start = int(match.start_index)
            end = start + int(match.count)
            if (
                start < 0
                or end > len(line.chars)
                or tuple(char.text for char in line.chars[start:end]) != match.prefix
            ):
                continue
            # 行首标记替换默认走 line.guide_symbol；但该槽位可能已被「不占字符」的
            # 行前导唱符占着（@Emoji 小头像就是这种），直接赋值会把它顶掉。这种行
            # 改用行内替换：小头像照旧画在行首，SVG 顶掉的仍是那几个真实字符。
            use_prefix_slot = match.is_prefix and (
                line.guide_symbol is None
                or guide_symbol_replaces_prefix(line.guide_symbol)
            )
            if use_prefix_slot:
                symbol = replacement_symbol_for_match(base_symbol, line, match)
                if symbol is None:
                    continue
                line.guide_symbol = symbol
            else:
                line.inline_guide_symbols = dict(line.inline_guide_symbols)
                for index in range(start, end):
                    line.inline_guide_symbols[index] = base_symbol
            applied_rows.add(match.row)
            applied_matches.append(match)

        if not applied_rows:
            fluent_warning(
                dialog,
                render_text("没有可替换项"),
                render_text("候选歌词在窗口打开后已发生变化，无法确认原标记位置。请重新检测后再试。"),
            )
            return
        row_tuple = tuple(sorted(applied_rows))
        old_tuple = tuple(old_by_row[row] for row in row_tuple)
        new_tuple = tuple(
            (
                track.lines[row].guide_symbol,
                tuple(sorted(track.lines[row].inline_guide_symbols.items())),
            )
            for row in row_tuple
        )
        if new_tuple != old_tuple:
            self._undo_stack.append(
                (
                    "guide_replacements",
                    self._active_source_index,
                    row_tuple,
                    old_tuple,
                    new_tuple,
                )
            )
            del self._undo_stack[:-_UNDO_STACK_LIMIT]
            self._redo_stack.clear()
            self._refresh_after_guide_symbols_changed(row_tuple)
        dialog.refresh_matches(preserve_selection=True)
        session = self._project_session
        if session.suppress_guide_role_prompt:
            return
        generation = session.generation

        def remember_prompt_choice(checked: bool) -> None:
            if self._project_session is session and session.generation == generation:
                session.suppress_guide_role_prompt = checked

        role_name = choose_guide_role_scheme(
            self._guide_role_scheme_options(),
            prompt=render_text("是否将刚刚批量替换的导唱符统一应用为以下角色方案？"),
            cancel_text=render_text("暂不应用"),
            on_do_not_prompt=remember_prompt_choice,
            parent=dialog,
        )
        if role_name:
            # The role picker is modeless too: the user may switch sources
            # while it is open. Never apply to whichever track became active.
            if (
                self._project_session is session and session.generation == generation
                and not self._title_source_active and self._active_track() is track
            ):
                self._apply_guide_match_role_scheme(applied_matches, role_name)
            else:
                fluent_warning(dialog, render_text("字幕源已切换"), render_text("角色方案尚未应用，请切回原字幕源后重试。"))

    def _guide_role_scheme_options(self) -> list[str]:
        """Return project role schemes in navigation order, excluding title."""
        options = self._merged_role_options()
        seen = set(options)
        for name in self._style.custom_style_schemes:
            if name == TITLE_SCHEME_NAME or name in seen:
                continue
            seen.add(name)
            options.append(name)
        return options

    def _on_guide_matches_role_scheme_requested(
        self, matches: object, role_name: str
    ) -> None:
        if isinstance(matches, (list, tuple)):
            self._apply_guide_match_role_scheme(list(matches), role_name)

    def _apply_guide_match_role_scheme(
        self, matches: list[object], role_name: str
    ) -> bool:
        """Apply one role only to selected marker spans and attached guides."""
        track = self._active_track()
        label = str(role_name or "").strip()
        if track is None or self._title_source_active or not label:
            return False

        matches_by_row: dict[int, list[GuidePrefixMatch]] = {}
        for value in matches:
            if not isinstance(value, GuidePrefixMatch):
                continue
            row = int(value.row)
            start = int(value.start_index)
            end = start + int(value.count)
            if (
                not 0 <= row < len(track.lines)
                or start < 0
                or end > len(track.lines[row].chars)
                or tuple(
                    char.text for char in track.lines[row].chars[start:end]
                )
                != value.prefix
            ):
                continue
            matches_by_row.setdefault(row, []).append(value)
        if not matches_by_row:
            return False

        rows = tuple(sorted(matches_by_row))
        old_by_row = {
            row: (
                track.lines[row].guide_symbol,
                tuple(char.role_label for char in track.lines[row].chars),
            )
            for row in rows
        }
        for row in rows:
            line = track.lines[row]
            prefix_selected = False
            for match in matches_by_row[row]:
                start = int(match.start_index)
                end = start + int(match.count)
                for char in line.chars[start:end]:
                    char.role_label = label
                prefix_selected |= match.is_prefix
            # 只有替代了这段标记的导唱符才跟着改角色；行前小头像/插入式导唱符不
            # 属于所选标记跨度，别把它一起染色。
            if prefix_selected and guide_symbol_replaces_prefix(line.guide_symbol):
                line.guide_symbol = guide_symbol_with_role_labels(
                    line.guide_symbol,
                    [label] * max(int(line.guide_symbol.count), 1),
                )

        changed_rows = tuple(
            row
            for row in rows
            if old_by_row[row]
            != (
                track.lines[row].guide_symbol,
                tuple(char.role_label for char in track.lines[row].chars),
            )
        )
        if not changed_rows:
            return False
        old_values = tuple(old_by_row[row] for row in changed_rows)
        new_values = tuple(
            (
                track.lines[row].guide_symbol,
                tuple(char.role_label for char in track.lines[row].chars),
            )
            for row in changed_rows
        )
        self._materialize_role_schemes({label})
        self._undo_stack.append(
            (
                "inline_roles_batch",
                self._active_source_index,
                changed_rows,
                old_values,
                new_values,
            )
        )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_guide_symbols_changed(changed_rows)
        return True

    def _on_guide_symbol_remove_requested(self, rows: list[int]) -> None:
        if self._title_source_active:
            title = self._active_title_overlay()
            if title is None:
                return
            valid_rows = tuple(
                sorted(
                    {
                        row
                        for row in self._title_template_rows(title, rows)
                        if title.guide_symbols.get(row) is not None
                    }
                )
            )
            if not valid_rows:
                return
            symbols = dict(title.guide_symbols)
            for row in valid_rows:
                symbols.pop(row, None)
            self._replace_active_title_overlay(
                replace(title, guide_symbols=symbols)
            )
            return
        track = self._active_track()
        if track is None:
            return
        valid_rows = tuple(
            sorted(
                {
                    int(row)
                    for row in rows
                    if 0 <= int(row) < len(track.lines)
                    and track.lines[int(row)].guide_symbol is not None
                }
            )
        )
        if not valid_rows:
            return
        old_values = tuple(track.lines[row].guide_symbol for row in valid_rows)
        new_values = tuple(None for _row in valid_rows)
        for row in valid_rows:
            track.lines[row].guide_symbol = None
        self._undo_stack.append(
            ("guide_symbols", self._active_source_index, valid_rows, old_values, new_values)
        )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_guide_symbols_changed(valid_rows)

    def _on_guide_char_roles_changed(
        self, row: int, guide_labels: object, labels: list
    ) -> None:
        if self._title_source_active:
            self._set_title_guide_char_roles(row, guide_labels, labels)
            return
        track = self._active_track()
        if track is None or not 0 <= row < len(track.lines):
            return
        line = track.lines[row]
        symbol = line.guide_symbol
        replacement_count = guide_symbol_replacement_count(line)
        visible_chars = line.chars[replacement_count:]
        if (
            symbol is None
            or len(labels) != len(visible_chars)
            or not isinstance(guide_labels, list)
            or len(guide_labels) != max(int(symbol.count), 1)
        ):
            return
        normalized_guides = [
            str(label).strip() or None if label else None
            for label in guide_labels
        ]
        normalized = [str(label).strip() or None if label else None for label in labels]
        old_value = (symbol, tuple(ch.role_label for ch in line.chars))
        new_symbol = guide_symbol_with_role_labels(symbol, normalized_guides)
        new_char_labels = tuple(
            [*normalized_guides[:replacement_count], *normalized]
            if replacement_count
            else normalized
        )
        new_value = (new_symbol, new_char_labels)
        if old_value == new_value:
            return
        line.guide_symbol = new_symbol
        for char, label in zip(line.chars, new_char_labels):
            char.role_label = label
        self._materialize_role_schemes(
            {label for label in [*normalized_guides, *normalized] if label}
        )
        self._undo_stack.append(
            ("guide_char_roles", self._active_source_index, row, old_value, new_value)
        )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_guide_symbols_changed((row,))

    def _on_inline_char_edit_changed(
        self, row: int, guide_labels: object, labels: list, vector_symbols: object
    ) -> None:
        """Commit guide replacements selected in the per-character role dialog."""
        if self._title_source_active:
            self._apply_title_inline_char_edit(row, guide_labels, labels, vector_symbols)
            return
        track = self._active_track()
        if track is None or not 0 <= row < len(track.lines):
            return
        line = track.lines[row]
        symbol = line.guide_symbol
        replacement_count = guide_symbol_replacement_count(line)
        if (
            guide_labels is None
            and symbol is not None
            and replacement_count > 0
            and len(labels) == len(line.chars)
            and isinstance(vector_symbols, list)
            and len(vector_symbols) == len(line.chars)
        ):
            # 全序列模式：行首标记替换的芯片也在编辑范围内（可再替换 / 还原）。
            self._apply_full_sequence_inline_edit(
                row, line, symbol, replacement_count, labels, vector_symbols
            )
            return
        visible_chars = line.chars[replacement_count:]
        if (
            len(labels) != len(visible_chars)
            or not isinstance(vector_symbols, list)
            or len(vector_symbols) != len(visible_chars)
        ):
            return
        if symbol is None:
            if guide_labels is not None:
                return
            normalized_guides: list[Optional[str]] = []
            new_symbol = None
        else:
            if (
                not isinstance(guide_labels, list)
                or len(guide_labels) != max(int(symbol.count), 1)
            ):
                return
            normalized_guides = [
                str(label).strip() or None if label else None
                for label in guide_labels
            ]
            new_symbol = guide_symbol_with_role_labels(symbol, normalized_guides)
        normalized = [
            str(label).strip() or None if label else None for label in labels
        ]
        inline_symbols: dict[int, GuideSymbol] = {}
        for offset, vector_symbol in enumerate(vector_symbols):
            if vector_symbol is None:
                continue
            if not guide_symbol_has_visual(vector_symbol):
                return
            inline_symbols[replacement_count + offset] = vector_symbol
        new_char_labels = tuple(
            [*normalized_guides[:replacement_count], *normalized]
            if replacement_count
            else normalized
        )
        old_value = (
            symbol,
            tuple(char.role_label for char in line.chars),
            tuple(sorted(line.inline_guide_symbols.items())),
        )
        new_value = (
            new_symbol,
            new_char_labels,
            tuple(sorted(inline_symbols.items())),
        )
        if old_value == new_value:
            return
        line.guide_symbol = new_symbol
        line.inline_guide_symbols = inline_symbols
        for char, label in zip(line.chars, new_char_labels):
            char.role_label = label
        self._materialize_role_schemes(
            {label for label in [*normalized_guides, *normalized] if label}
        )
        self._undo_stack.append(
            ("inline_char_edit", self._active_source_index, row, old_value, new_value)
        )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_guide_symbols_changed((row,))

    def _apply_full_sequence_inline_edit(
        self,
        row: int,
        line: TimingLine,
        symbol: GuideSymbol,
        replacement_count: int,
        labels: list,
        vector_symbols: list,
    ) -> None:
        """应用全序列逐字编辑（行首标记替换的芯片可再替换 / 还原）。

        替换区全部芯片仍等于行级导唱符时保留该导唱符（角色随标签更新）；
        任一芯片被替换或还原时拆成逐字符行内替换：还原的字符回到原文本，
        保留的芯片把原导唱符对象原样存为该字符的行内符号，视觉不变。
        """
        normalized = [
            str(label).strip() or None if label else None for label in labels
        ]
        if len(normalized) != len(line.chars) or len(vector_symbols) != len(line.chars):
            return
        for value in vector_symbols:
            if value is not None and not guide_symbol_has_visual(value):
                return
        guide_intact = all(
            value == symbol for value in vector_symbols[:replacement_count]
        )
        old_value = (
            symbol,
            tuple(ch.role_label for ch in line.chars),
            tuple(sorted(line.inline_guide_symbols.items())),
        )
        if guide_intact:
            new_symbol = guide_symbol_with_role_labels(
                symbol, normalized[:replacement_count]
            )
            new_inline = {
                replacement_count + offset: value
                for offset, value in enumerate(vector_symbols[replacement_count:])
                if value is not None
            }
        else:
            new_symbol = None
            new_inline = {
                index: value
                for index, value in enumerate(vector_symbols)
                if value is not None
            }
        new_value = (
            new_symbol,
            tuple(normalized),
            tuple(sorted(new_inline.items())),
        )
        if old_value == new_value:
            return
        line.guide_symbol = new_symbol
        line.inline_guide_symbols = new_inline
        for char, label in zip(line.chars, normalized):
            char.role_label = label
        self._materialize_role_schemes({label for label in normalized if label})
        self._undo_stack.append(
            ("inline_char_edit", self._active_source_index, row, old_value, new_value)
        )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_guide_symbols_changed((row,))

    def _refresh_after_guide_symbols_changed(self, rows: tuple[int, ...]) -> None:
        track = self._active_track()
        if track is None:
            return
        self._lyrics_panel.set_track(track)
        self._lyrics_panel.set_role_options(self._merged_role_options())
        # 导唱符编辑会连带逐字角色标签，「跟随字体」推导基准可能翻转，
        # 面板 auto 档回显同源重算。
        self._property_panel.set_auto_appearance_track(self._timing_track)
        if self._active_source_index == 0:
            self._preview_panel.set_track(track)
        else:
            self._sync_extra_tracks_to_preview()
        self._margin_check_timer.start()
        self._mark_project_dirty()

    def _set_title_role_labels(self, row: int, labels: list) -> None:
        """写回活动标题条目某行逐字符角色，作为 Style 修改进入统一撤销栈。"""
        title = self._active_title_overlay()
        if title is None:
            return
        rows = self._title_label_matrix(title)
        lines = title.text_template.split("\n")
        if not 0 <= row < len(lines) or len(labels) != len(
            title_line_units(lines[row])
        ):
            return
        normalized = [str(label).strip() or None if label else None for label in labels]
        if rows[row] == normalized:
            return
        rows[row] = normalized
        self._materialize_role_schemes({label for label in normalized if label})
        self._replace_active_title_overlay(
            replace(title, char_role_labels=rows),
        )

    @staticmethod
    def _title_label_matrix(title: TitleOverlay) -> list[list]:
        """按当前模板文字补齐到等长的角色标签矩阵（行数不足补 None）。

        长度基是渲染单元格（``title_line_units``）：组合记号并入基字，
        与编辑器表格、渲染路径同基。
        """
        rows = [list(values) for values in title.char_role_labels]
        lines = title.text_template.split("\n")
        while len(rows) < len(lines):
            rows.append([None] * len(title_line_units(lines[len(rows)])))
        return rows

    def _set_title_guide_char_roles(
        self, row: int, guide_labels: object, labels: list
    ) -> None:
        """标题模式：逐字符编辑器只改角色（导唱符芯片标签 + 正文标签）。"""
        title = self._active_title_overlay()
        if title is None:
            return
        lines = title.text_template.split("\n")
        symbol = title.guide_symbols.get(row)
        if symbol is None or not 0 <= row < len(lines):
            return
        if (
            not isinstance(guide_labels, list)
            or len(guide_labels) != max(int(symbol.count), 1)
            or len(labels) != len(title_line_units(lines[row]))
        ):
            return
        normalized_guides = [
            str(label).strip() or None if label else None for label in guide_labels
        ]
        normalized = [str(label).strip() or None if label else None for label in labels]
        rows = self._title_label_matrix(title)
        if (
            rows[row] == normalized
            and list(guide_symbol_role_labels(symbol)) == normalized_guides
        ):
            return
        rows[row] = normalized
        symbols = dict(title.guide_symbols)
        symbols[row] = guide_symbol_with_role_labels(symbol, normalized_guides)
        self._materialize_role_schemes(
            {label for label in [*normalized_guides, *normalized] if label}
        )
        self._replace_active_title_overlay(
            replace(
                title,
                guide_symbols=symbols,
                char_role_labels=rows,
            ),
        )

    def _apply_title_inline_char_edit(
        self, row: int, guide_labels: object, labels: list, vector_symbols: object
    ) -> None:
        """标题模式：逐字符编辑器写回行内图片替换 / 还原与角色。

        标题条目的行前导唱符没有行首标记替换语义（无 ``replacement_prefix``），
        只走「行前保护前缀 + 正文逐字符」这条简单路径。
        """
        title = self._active_title_overlay()
        if title is None:
            return
        lines = title.text_template.split("\n")
        if not 0 <= row < len(lines):
            return
        symbol = title.guide_symbols.get(row)
        if symbol is None:
            if guide_labels is not None:
                return
            normalized_guides: list[Optional[str]] = []
            new_symbol = None
        else:
            if (
                not isinstance(guide_labels, list)
                or len(guide_labels) != max(int(symbol.count), 1)
            ):
                return
            normalized_guides = [
                str(label).strip() or None if label else None for label in guide_labels
            ]
            new_symbol = guide_symbol_with_role_labels(symbol, normalized_guides)
        if (
            len(labels) != len(title_line_units(lines[row]))
            or not isinstance(vector_symbols, list)
            or len(vector_symbols) != len(title_line_units(lines[row]))
        ):
            return
        normalized = [str(label).strip() or None if label else None for label in labels]
        new_inline: dict[tuple[int, int], GuideSymbol] = {}
        for index, value in enumerate(vector_symbols):
            if value is None:
                continue
            if not guide_symbol_has_visual(value):
                return
            new_inline[(row, index)] = value
        rows = self._title_label_matrix(title)
        if (
            rows[row] == normalized
            and symbol == new_symbol
            and {
                key: value
                for key, value in title.inline_guide_symbols.items()
                if key[0] == row
            }
            == new_inline
        ):
            return
        rows[row] = normalized
        symbols = dict(title.guide_symbols)
        if new_symbol is None:
            symbols.pop(row, None)
        else:
            symbols[row] = new_symbol
        merged_inline = {
            key: value
            for key, value in title.inline_guide_symbols.items()
            if key[0] != row
        }
        merged_inline.update(new_inline)
        self._materialize_role_schemes(
            {label for label in [*normalized_guides, *normalized] if label}
        )
        self._replace_active_title_overlay(
            replace(
                title,
                guide_symbols=symbols,
                inline_guide_symbols=merged_inline,
                char_role_labels=rows,
            ),
        )

    def _set_line_role_labels(
        self, track: TimingTrack, row: int, labels: list[Optional[str]]
    ) -> None:
        """逐字符写回角色标签：物化方案 + 入撤销栈 + 刷新（整行/逐字共用）。"""
        line = track.lines[row]
        old_labels = tuple(ch.role_label for ch in line.chars)
        new_labels = tuple(labels)
        old_symbol = line.guide_symbol
        new_symbol = (
            guide_symbol_with_role_labels(
                old_symbol,
                [labels[0] if labels else None] * max(int(old_symbol.count), 1),
            )
            if old_symbol is not None
            else None
        )
        if new_labels == old_labels and new_symbol == old_symbol:
            return
        for ch, label in zip(line.chars, labels):
            ch.role_label = label
        line.guide_symbol = new_symbol
        self._materialize_role_schemes({label for label in labels if label})
        if old_symbol is not None:
            self._undo_stack.append(
                (
                    "guide_char_roles",
                    self._active_source_index,
                    row,
                    (old_symbol, old_labels),
                    (new_symbol, new_labels),
                )
            )
        else:
            self._undo_stack.append(
                ("char_roles", self._active_source_index, row, old_labels, new_labels)
            )
        del self._undo_stack[:-_UNDO_STACK_LIMIT]
        self._redo_stack.clear()
        self._refresh_after_role_labels_changed(row)

    def _materialize_role_schemes(self, labels: set[str]) -> None:
        """把出现的角色名物化进方案表并登记进角色下拉。

        预设库命中的深拷贝预设；全新名字（对话框「＋新建」）交给
        ``merge_roles`` → ``_ensure_role_schemes`` 按当前面板值自动建。
        不物化 painter 就解析不到，改了角色毫无视觉变化。
        方案表是角色全集的唯一事实源：名字只要出现（正文 / 导唱符 / 标题 /
        撤销恢复）就必须有方案并进下拉，与当前是否加载了字幕源无关。
        """
        missing = [label for label in labels if label not in self._style.custom_style_schemes]
        if missing:
            from_presets: dict[str, SubtitleStyleScheme] = {}
            for label in missing:
                matches = [
                    preset
                    for preset in self._style_presets.values()
                    if preset.name == label
                ]
                if len(matches) == 1:
                    # 预设库存的是基准高度下的值，物化进工程时换算到工程输出高度。
                    from krok_helper.subtitle_render.engine.style.style_semantics import (
                        materialize_independent_scheme,
                    )
                    from_presets[label] = materialize_independent_scheme(
                        self._style,
                        rescale_scheme_font_sizes(
                            matches[0].scheme,
                            matches[0].reference_height,
                            self._style.font_reference_height,
                        ),
                    )
            if from_presets:
                schemes = dict(self._style.custom_style_schemes)
                schemes.update(from_presets)
                self._style = replace(self._style, custom_style_schemes=schemes)
                self._property_panel.set_style(self._style)
                self._property_panel.mark_style_relayout_full()
                self._preview_panel.set_style(self._style)
                self._lyrics_panel.set_style(self._style)
                self._schedule_persisted_state_save()
        # 无条件登记：merge → ensure 给无方案的名字自动建方案（styleChanged
        # 回流 _apply_style），面板随后的 reconcile 把方案表全量镜像进下拉
        # （含上面预设物化出的键）。标题写回发生在这之后，新标签要显式带上。
        content_roles = self._content_role_options()
        self._property_panel.merge_roles(
            content_roles
            + [label for label in labels if label and label not in content_roles]
        )
        self._lyrics_panel.set_role_options(self._merged_role_options())

    def _refresh_after_role_labels_changed(self, rows: int | tuple[int, ...]) -> None:
        # track 是就地修改的，预览（含异步渲染 worker）不会自己发现——
        # 重新喂一次让当前帧立即按新角色配色重渲染。
        if self._active_source_index == 0 and self._timing_track is not None:
            self._preview_panel.set_track(self._timing_track)
        else:
            self._sync_extra_tracks_to_preview()
        # 角色分布变了，「跟随字体」的推导基准（主轨信号宿主行最高频首
        # 角色方案）可能翻转——面板 auto 档回显跟着重算（副轨编辑对主轨
        # 基准无影响，重推幂等）。
        self._property_panel.set_auto_appearance_track(self._timing_track)
        affected_rows = (rows,) if isinstance(rows, int) else rows
        for row in affected_rows:
            self._lyrics_panel.refresh_row_role(row)
        self._mark_project_dirty()

    def _restore_char_roles(
        self, track_index: int, row: int, labels: object
    ) -> bool:
        """撤销/重做：直接写回整行角色标签（不经信号，不再入栈）。"""
        track = self._track_by_index(track_index)
        if (
            track is None
            or not isinstance(labels, tuple)
            or not 0 <= row < len(track.lines)
            or len(labels) != len(track.lines[row].chars)
        ):
            return False
        for ch, label in zip(track.lines[row].chars, labels):
            ch.role_label = label
        # 恢复出的角色名重新物化入方案表并登记进下拉（方案还在时幂等）。
        self._materialize_role_schemes({label for label in labels if label})
        if track_index == 0 and self._timing_track is not None:
            self._preview_panel.set_track(self._timing_track)
        else:
            self._sync_extra_tracks_to_preview()
        if track_index == self._active_source_index:
            self._lyrics_panel.refresh_row_role(row)
        self._property_panel.set_auto_appearance_track(self._timing_track)
        self._mark_project_dirty()
        return True

    def _restore_char_role_rows(
        self, track_index: int, rows: object, values: object
    ) -> bool:
        """撤销/重做一次批量整行角色覆盖。"""
        track = self._track_by_index(track_index)
        if (
            track is None
            or not isinstance(rows, tuple)
            or not isinstance(values, tuple)
            or len(rows) != len(values)
        ):
            return False
        for row, labels in zip(rows, values):
            if (
                not isinstance(row, int)
                or not isinstance(labels, tuple)
                or not 0 <= row < len(track.lines)
                or len(labels) != len(track.lines[row].chars)
            ):
                return False
        restored_labels: set[str] = set()
        for row, labels in zip(rows, values):
            for ch, label in zip(track.lines[row].chars, labels):
                ch.role_label = label
            restored_labels.update(label for label in labels if label)
        # 恢复出的角色名重新物化入方案表并登记进下拉（方案还在时幂等）。
        self._materialize_role_schemes(restored_labels)
        if track_index == 0 and self._timing_track is not None:
            self._preview_panel.set_track(self._timing_track)
        else:
            self._sync_extra_tracks_to_preview()
        if track_index == self._active_source_index:
            for row in rows:
                self._lyrics_panel.refresh_row_role(row)
        self._property_panel.set_auto_appearance_track(self._timing_track)
        self._mark_project_dirty()
        return True

    def _linked_sug_track(self, index: int, key: str) -> TimingTrack | None:
        path = self._source_path_for_track_index(index)
        if path is None or self._subtitle_source_key(path) != key:
            return None
        if index == 0:
            return self._timing_track if self._watch_primary_subtitle_source else None
        source = self._extra_sources[index - 1]
        return None if source.snapshot else source.track

    def current_sug_focus(self, path: Path) -> tuple[str, str, str] | None:
        if self._title_source_active:
            return None
        track = self._linked_sug_track(self._active_source_index, self._subtitle_source_key(path))
        row = self._lyrics_panel.current_lyric_row()
        if track is None or row is None or not 0 <= row < len(track.lines):
            return None
        return track.lines[row].sug_line_id

    def jump_to_sug_line(self, path: Path, identity: tuple[str, str, str]) -> bool:
        """混合演唱的同一句可能出现在多个分组，优先保留当前分组。"""
        key = self._subtitle_source_key(path)
        indices = range(len(self._extra_sources) + 1)
        for index in sorted(indices, key=lambda i: i != self._active_source_index):
            track = self._linked_sug_track(index, key)
            if track is None:
                continue
            for row, line in enumerate(track.lines):
                if line.sug_line_id == identity:
                    if not self._select_lyric_row(index, row):
                        return False
                    self._on_lyrics_row_clicked(row)
                    return True
        return False

    def _on_lyrics_row_clicked(self, row: int) -> None:
        """点击歌词列表某行 → 预览跳转、底部轨道选中该句块并带回视口，布局页翻到该页。"""
        if self._title_source_active:
            return
        track = self._active_track()
        if track is None:
            return
        if row < 0 or row >= len(track.lines):
            return
        line = track.lines[row]
        if line.is_blank or not line.chars:
            return
        start_ms = timing_line_start_ms(line)
        self._transport_bar.set_time(start_ms)
        self._tracks_view.select_line(
            max(int(self._active_source_index), 0), row
        )
        self._property_panel.follow_lyric_lines([line])

    def _on_timeline_line_selected(self, track_index: int, line_index: int) -> None:
        """点击底部字幕轨道的句子块 → 歌词列表切到对应源并选中、滚动到该行。

        预览跳转由轨道自己的 ``seekRequested`` 负责（定位到点击的字符起始），
        这里只联动歌词列表和布局页；源未变化时不重建面板，连点同轨句子保持轻量。
        """
        track = self._track_by_index(track_index)
        if track is None or not 0 <= line_index < len(track.lines):
            return
        self._select_lyric_row(track_index, line_index)
        self._property_panel.follow_lyric_lines([track.lines[line_index]])

    def _select_lyric_row(self, track_index: int, line_index: int) -> bool:
        if self._title_source_active or self._active_source_index != track_index:
            self._active_title_index = None
            self._active_source_index = max(
                0, min(int(track_index), len(self._extra_sources))
            )
            self._refresh_source_ui()
            self._refresh_lyrics_panel_source()
        return self._lyrics_panel.select_row(line_index)

    @staticmethod
    def _layout_name_for_index(style: Style, index: object) -> Optional[str]:
        try:
            resolved = int(index)
        except (TypeError, ValueError):
            resolved = 0
        if 1 <= resolved <= len(style.layouts):
            return style.layouts[resolved - 1].name
        return None

    @staticmethod
    def _layout_index_for_name(style: Style, name: object) -> int:
        if not isinstance(name, str) or not name:
            return 0
        return next(
            (
                index
                for index, layout in enumerate(style.layouts, start=1)
                if layout.name == name
            ),
            0,
        )

    @staticmethod
    def _preferred_title_for_preferences(style: Style) -> TitleOverlay:
        """应用偏好记忆的标题条目：首个启用条目，否则首条。"""
        overlays = style.title_overlays
        for overlay in overlays:
            if overlay.enabled:
                return overlay
        return overlays[0] if overlays else TitleOverlay()

    def _remember_style_preferences(self, previous: Style, current: Style) -> None:
        """Copy user-edited title habits into new-project defaults.

        标题记忆的是「正在编辑的那个条目」的属性：按前后样式差分定位被改
        条目（改哪条记哪条），而不是固定采样首个启用条目 —— 多标题并存时
        二者会指向不同条目。纯删除条目不算编辑属性，不触发记忆，避免被
        移位条目的属性意外覆盖已有习惯。落盘本身有停手防抖
        （``_PERSISTED_STATE_SAVE_DEBOUNCE_MS``），连续输入只在停手后写盘。

        布局参数不自动进软件默认：布局目录与预设库彻底解耦（打开工程、
        N3 导入、手动新建都不自动入库），默认布局标量也只留在工程里——
        两者都要经「保存为软件默认布局」显式落库（见 ``_save_layout_default``）。
        """

        # 音量柱/指示灯与标题习惯同口径：只记这次真的改过的字段。这些字段
        # 已并入 ``APP_STYLE_EXPLICIT_DEFAULT_FIELDS``，随手打开/关闭别的
        # 工程不会经 merge_common_style_preferences 把习惯冲回那个工程的
        # 值。``*_role_name`` 照记悬空引用：新工程没有该角色时按既有语义
        # 回退（UI 幽灵条目 + auto 档装饰）。
        signal_changes = {
            name: getattr(current, name)
            for name in _SIGNAL_MODULE_STYLE_FIELDS
            if getattr(previous, name) != getattr(current, name)
        }
        if signal_changes:
            self._app_default_style = replace(
                self._app_default_style, **signal_changes
            )

        # 粒子「取色层级」同口径（2026-10 用户口径：偏好记忆）：跨工程
        # 沿用口味，打开旧工程不回退。
        particle_changes = {
            name: getattr(current, name)
            for name in _PARTICLE_MODULE_STYLE_FIELDS
            if getattr(previous, name) != getattr(current, name)
        }
        if particle_changes:
            self._app_default_style = replace(
                self._app_default_style, **particle_changes
            )

        layout_changed = any(
            getattr(previous, field_name) != getattr(current, field_name)
            for field_name in _LAYOUT_DEFAULT_STYLE_FIELDS
        )

        def _title_preference_signature(title: TitleOverlay) -> tuple:
            return (
                bool(title.enabled),
                int(title.layout_index or 0),
                title.own_layout,
                title.scale_pct,
                title.scheme_name,
                *(getattr(title, name) for name in _TITLE_FADE_FIELDS),
                *(getattr(title, name) for name in _TITLE_TIMING_FIELDS),
                # 自定义时间段的淡入淡出也是习惯（时间逐曲，不进签名）。
                tuple(
                    (int(item.fade_in_ms), int(item.fade_out_ms))
                    for item in title.custom_windows
                ),
            )

        edited_index = _edited_title_index(previous, current)
        if edited_index is not None:
            previous_title = (
                previous.title_overlays[edited_index]
                if edited_index < len(previous.title_overlays)
                else TitleOverlay()
            )
            current_title = current.title_overlays[edited_index]
            # 按用途或模板添加的标题自带位置和时间，改它们不影响下一个空白标题。
            title_preference_changed = not current_title.purpose and _title_preference_signature(
                previous_title
            ) != _title_preference_signature(current_title)
        else:
            # 未编辑标题（或纯删除条目）：下方分支只在 title_preference_changed
            # 为真时才读取 current_title，这里置空即可。
            previous_title = current_title = None
            title_preference_changed = False
        app_title = self._preferred_title_for_preferences(self._app_default_style)
        remembered_layout_name = self._layout_name_for_index(
            self._app_default_style, app_title.layout_index
        )
        if layout_changed or title_preference_changed:
            # 标题习惯的布局名独立于旧库 index 记忆：名字可指向仅存在于布局
            # 预设库的布局（工程内新建、手动入库后），物化新建工程时按名在
            # 预设库里解析；index 只在旧库（升级迁移时冻结的那份）内解析，
            # 解析不到时按既有缺省回落出厂标题布局。
            source_title = current_title if title_preference_changed else app_title
            own_layout = source_title.own_layout
            if title_preference_changed and own_layout is not None:
                # 单独设置的位置按像素保存，换算到应用默认样式的基准高度。
                own_layout = rescale_preset_layout(
                    own_layout, current.layout_reference_height, self._app_default_style.layout_reference_height,
                )
            # 位置单独设置时没有布局名可记，原来记住的名字保持不变。
            names_layout = title_preference_changed and own_layout is None
            layout_name = (
                self._layout_name_for_index(current, current_title.layout_index)
                if names_layout
                else remembered_layout_name
            )
            if (
                names_layout
                and layout_name is None
                and int(current_title.layout_index or 0) < 0
            ):
                # 稳定悬空引用 = 「出厂标题布局」：记忆名要记成它的名字，
                # 不能记成 None（None 表示用户显式选了「全局默认布局」）。
                layout_name = TITLE_LAYOUT_NAME
            if names_layout:
                self._new_project_title_layout_name = layout_name or None
            app_layout_index = self._layout_index_for_name(
                self._app_default_style, layout_name
            )
            # 淡入淡出只记"这次真的改过的"：无关编辑（改模式、删窗口）不把
            # 习惯冲回条目旧值。四档字段与自定义时间段共用同一份习惯——
            # 后者的编辑经由 _edited_window_fades 写回同名字段。
            fade_fields = {
                name: getattr(app_title, name) for name in _TITLE_FADE_FIELDS
            }
            if title_preference_changed:
                fade_fields.update(
                    {
                        name: getattr(current_title, name)
                        for name in _TITLE_FADE_FIELDS
                        if getattr(previous_title, name)
                        != getattr(current_title, name)
                    }
                )
                fade_fields.update(
                    _edited_window_fades(previous_title, current_title)
                )
            self._app_default_style = replace(
                self._app_default_style,
                title_overlays=[
                    replace(
                        TitleOverlay(),
                        enabled=(
                            bool(current_title.enabled)
                            if title_preference_changed
                            else bool(app_title.enabled)
                        ),
                        layout_index=None if own_layout is not None else app_layout_index,
                        own_layout=own_layout,
                        scale_pct=source_title.scale_pct,
                        scheme_name=source_title.scheme_name,
                        **fade_fields,
                        **{
                            name: getattr(source_title, name)
                            for name in _TITLE_TIMING_FIELDS
                        },
                    )
                ],
            )

    def _apply_remembered_layout_assignment(self, track: TimingTrack) -> None:
        preference = self._layout_assignment_preference
        if not isinstance(preference, dict):
            return
        mode = preference.get("mode")
        if mode == "auto":
            auto_assign_layouts_by_page(track, self._style)

    def _reset_app_preferences(self) -> None:
        """「文件管理 → 恢复默认偏好…」：应用级习惯记忆与工作区样式回出厂。

        等价于清空 settings.json 的 ``subtitle_render`` 命名空间（保留最近打开
        列表与样式预设库）后按空配置重新装载。样式预设库是跨工程积累的
        **内容库**而不是习惯，原样保留；布局预设库随重置回出厂全集（用户
        2026-10 口径：出厂预设可经「恢复默认设置」找回）；按行数记住的
        「软件默认布局」指向随其他样式习惯一起回出厂。当前工程的通用样式
        同步回默认（否则下一次保存会把旧习惯原样写回记忆），但标题文字、
        角色配色等逐曲内容与已加载素材不动。
        """
        if not fluent_question(
            self,
            render_text("恢复默认偏好"),
            render_text("将把字幕视频生成模块记住的偏好恢复为出厂默认，包括：\n"
            "· 新建工程的默认样式与标题习惯（淡入淡出、显示时段等），以及"
            "音量柱/指示灯的开关与参数习惯\n"
            "· 按行数记住的「软件默认布局」选择与当前配色方案选择\n"
            "· 布局预设库（恢复为出厂预设，自定义条目将被移除）\n"
            "· 自动和声、「批量识别导唱标记」等对话框的上次设置\n"
            "· 输出偏好（GPU 预览 / 导出、输出目录、命名模板、编码器设置）\n"
            "· 自动保存与备份设置\n"
            "当前工程的通用样式与标题外观/显示时段习惯也会回到默认（标题"
            "文字、时间段等逐曲内容保留，可作为未保存改动放弃）；自定义样式"
            "预设库与特效预设库保留，最近打开的项目列表保持不变。"),
            yes_text=render_text("恢复默认"),
            no_text=render_text("取消"),
            default_cancel=True,
        ):
            return
        # 待落盘的防抖先停掉：重置过程分多步，中途触发保存会把半新半旧的
        # 状态写盘；收尾的 _save_persisted_state 统一补一次完整投影。
        self._preference_save_runtime.drain()
        self._persisted_state_save_timer.stop()
        self._persisted_state_dirty = False
        self._splitter_save_timer.stop()
        current = self._load_subtitle_settings()
        # 布局预设库回出厂全集 + 全默认加载；迁移闸门置真，重置不回放
        # 升级迁移（缺键 + 闸门为真 = 出厂库，见 load_app_preferences）。
        factory_layout_presets = _layout_presets_to_dict(default_layout_presets())
        preserved = {
            key: value
            for key, value in current.items()
            # 预设库是多实例共享的内容库，与最近打开列表一样不随偏好重置走。
            if key in {
                _RECENT_PROJECTS_SETTINGS_KEY, "style_presets", EFFECT_PRESETS_SETTINGS_KEY,
                ROLE_EFFECT_PRESETS_SETTINGS_KEY,
                TITLE_TEMPLATES_SETTINGS_KEY, SPECTRUM_STYLES_SETTINGS_KEY, PLAYER_STYLES_SETTINGS_KEY,
            }
        }
        preserved["layout_presets"] = factory_layout_presets
        preserved["layout_presets_migrated"] = True
        try:
            self._settings_store.save(preserved)
        except Exception:
            logging.getLogger(__name__).warning(
                "清空字幕渲染模块设置失败", exc_info=True
            )
            fluent_warning(
                self, render_text("恢复默认偏好"), render_text("写入设置文件失败，本次未能恢复默认。")
            )
            return
        # 与启动装载走同一入口，只带恢复出厂的布局预设库，其余字段全部
        # 缺席 → 出厂值，今后新增的偏好字段也自动覆盖。
        loaded = load_app_preferences(
            {
                "layout_presets": factory_layout_presets,
                "layout_presets_migrated": True,
            },
            chorus_begin_default=DEFAULT_CHORUS_BEGIN_CHARS,
            chorus_end_default=DEFAULT_CHORUS_END_CHARS,
            font_catalog=get_n3_font_catalog(),
        )
        self._app_default_style = loaded.app_default_style
        self._layout_presets = loaded.layout_presets
        self._layout_presets_baseline = deepcopy(loaded.layout_presets)
        self._restore_layout_order({})
        self._new_project_title_layout_name = loaded.title_layout_name
        # 工作区样式一并回默认（按当前画布高度重缩放，与启动装载同口径）：
        # 面板上看到的通用样式（动画/走字/时间/配色/字体）就是出厂值。不改
        # 它的话，收尾保存会经 merge_common_style_preferences 把旧习惯原样
        # 写回记忆，重置形同虚设。逐曲内容不跟着走：标题条目保留文字、名称、
        # 启用态与自定义时间段，角色方案、歌手覆盖与出厂布局隐藏标记留在
        # 工程里；标题的**习惯字段**（配色/布局引用、淡入淡出、显示时段）
        # 与其余样式一起回出厂——它们是习惯不是逐曲内容，重置后卡片上就
        # 应该显示出厂值。
        project_seed = rescale_font_sizes(
            rescale_layout_sizes(
                deepcopy(self._app_default_style),
                self._screen_settings.height,
            ),
            self._screen_settings.height,
        )
        app_title = (self._app_default_style.title_overlays or [TitleOverlay()])[0]
        title_habits = {
            name: getattr(app_title, name)
            for name in (*_TITLE_FADE_FIELDS, *_TITLE_TIMING_FIELDS, "own_layout", "scale_pct")
        }
        # 工程布局目录保留后，标题习惯的布局引用（index 基于冻结旧库）
        # 按名重定位到工程目录，与新增标题条目同口径。
        reset_title_name = loaded.title_layout_name
        if not reset_title_name:
            app_title_index = int(app_title.layout_index or 0)
            if 1 <= app_title_index <= len(self._app_default_style.layouts):
                reset_title_name = self._app_default_style.layouts[
                    app_title_index - 1
                ].name
        title_layout_changes = (
            self._project_title_layout_reference(reset_title_name)
            if reset_title_name
            else {}
        )
        self._style = replace(
            project_seed,
            title_overlays=[
                replace(
                    overlay,
                    scheme_name=app_title.scheme_name,
                    **title_habits,
                    **{
                        # 单独设置位置的标题没有布局引用，重置后要补上一个。
                        "layout_index": app_title.layout_index if overlay.layout_index is None else overlay.layout_index,
                        **title_layout_changes,
                    },
                )
                for overlay in deepcopy(self._style.title_overlays)
            ],
            custom_style_schemes=deepcopy(self._style.custom_style_schemes),
            singer_style_overrides=deepcopy(self._style.singer_style_overrides),
            # 工程布局目录是逐曲内容：重置只回出厂「习惯」，不清工程的
            # 自定义布局——否则工程内页面/标题的引用会失去目标。保留的
            # 布局先按工程原参考高度换算到种子高度（种子按当前画布重新
            # 生成），否则几何参数被新基准重新解释、实际尺寸漂移。
            layouts=rescale_layout_sizes(
                deepcopy(self._style),
                project_seed.layout_reference_height,
            ).layouts,
            hidden_builtin_layout_ids=deepcopy(self._style.hidden_builtin_layout_ids),
        )
        # 灌入复位样式/方案与工程装载同类：不是用户编辑。临时置
        # ``_loading_project``，避免方案切换信号（schemeSelectionChanged →
        # _on_scheme_selection_changed）把无工程的干净工作区标脏。
        was_loading_project = self._loading_project
        self._loading_project = True
        try:
            self._property_panel.set_style(self._style)
            self._property_panel.mark_style_relayout_full()
            self._preview_panel.set_style(self._style)
            self._lyrics_panel.set_style(self._style)
            self._clamp_active_title_index()
            self._refresh_preview_style_soon()
        finally:
            self._loading_project = was_loading_project
        if self._project_session.path is not None:
            # 已打开的工程被重置了通用样式，按未保存改动提示；无工程时的
            # 工作区只是习惯种子——记忆已随重置落盘，之后新建工程自然从
            # 新默认播种，标脏只会带来多余的保存询问。
            self._mark_project_dirty()
        self._layout_assignment_preference = loaded.layout_assignment
        self._subtitle_loading_defaults = loaded.subtitle_loading_defaults
        self._auto_chorus_role = loaded.auto_chorus_role
        self._auto_chorus_begin_chars = loaded.auto_chorus_begin_chars
        self._auto_chorus_end_chars = loaded.auto_chorus_end_chars
        self._auto_chorus_overwrite = loaded.auto_chorus_overwrite
        self._auto_chorus_auto_apply = loaded.auto_chorus_auto_apply
        # 当前配色方案选择也回「全局」：与工程装载同路径推给面板再读回，
        # 面板不接受的键由它自己钳回合法值；同样在装载态下推送，方案切换
        # 信号不把工程标脏。
        self._selected_scheme_key = loaded.selected_scheme_key
        if hasattr(self, "_property_panel"):
            was_loading_project = self._loading_project
            self._loading_project = True
            try:
                self._property_panel.set_current_scheme_key(self._selected_scheme_key)
                self._selected_scheme_key = self._property_panel.current_scheme_key()
            finally:
                self._loading_project = was_loading_project
        self._preview_splitter_ratio = loaded.preview_splitter_ratio
        self._effect_view = loaded.effect_view
        if hasattr(self, "_property_panel"):
            self._property_panel.set_effect_view(self._effect_view)
        self._auto_save_enabled = loaded.auto_save_enabled
        self._auto_save_interval_minutes = loaded.auto_save_interval_minutes
        self._project_backup_count = loaded.project_backup_count
        self._apply_auto_save_timer_config()
        remember_bitmap_settings({})
        self._local_output_preferences = {}
        self._export_dir_mode = EXPORT_DIR_SOURCE_VIDEO
        self._export_custom_dir = ""
        self._export_name_template = DEFAULT_EXPORT_NAME_TEMPLATE
        self._reset_output_widgets_to_factory()
        self._roll_defaults = roll_defaults_from_dict(None)
        if hasattr(self, "_property_panel"):
            self._property_panel.set_roll_defaults(self._roll_defaults)
            self._property_panel.set_rolls_state(self._pre_roll, self._post_roll)
        self._save_persisted_state()
        InfoBar.success(
            title=render_text("已恢复默认偏好"),
            content=render_text("记忆偏好与当前工程样式已回到出厂默认；标题文字等逐曲内容保留。"),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2500,
        )

    def _reset_output_widgets_to_factory(self) -> None:
        """把输出相关控件拨回与「空配置首次启动」一致的出厂值。

        信号一律阻断：编码器 / 编码 / 质量等控件在线上会把改动当成用户编辑
        （记偏好 + 标脏当前工程），重置偏好不应该弄脏工程。
        """
        controls = (
            self._export_encoder_combo,
            self._export_codec_combo,
            self._export_preset_combo,
            self._export_crf_spin,
            self._export_bitrate_spin,
            self._export_parallelism_spin,
            self._export_format_combo,
        )
        blocked = [control.blockSignals(True) for control in controls]
        try:
            self._export_encoder_combo.setCurrentIndex(
                max(self._export_encoder_combo.findData(ENCODER_CPU), 0)
            )
            self._export_codec_combo.setCurrentIndex(
                max(self._export_codec_combo.findData(CODEC_H264), 0)
            )
            preset_index = self._export_preset_combo.findData(DEFAULT_CPU_PRESET)
            self._export_preset_combo.setCurrentIndex(max(preset_index, 0))
            self._export_crf_spin.setValue(DEFAULT_QUALITY)
            self._export_bitrate_spin.setValue(DEFAULT_VIDEO_BITRATE_MBPS)
            self._export_parallelism_spin.setValue(0)
            format_index = self._export_format_combo.findData(OUTPUT_FORMAT_MP4)
            if format_index >= 0:
                self._export_format_combo.setCurrentIndex(format_index)
        finally:
            for control, was_blocked in zip(controls, blocked):
                control.blockSignals(was_blocked)
        self._update_export_encoder_controls()
        self._refresh_export_format_label()
        self._sync_export_directory()
        quality = normalize_preview_quality(DEFAULT_PREVIEW_QUALITY)
        self._transport_bar.set_preview_quality(quality)
        self._preview_panel.set_preview_quality(quality)
        self._preview_window.set_live_preview(True)
        # GPU 两个开关的出厂值与 _apply_output_settings 读空配置的分支一致；
        # 静默置位 + 直接下发给面板，同样不走用户点击的 apply 路径。
        gpu_preview_factory = gpu_preview_enabled()
        gpu_export_factory = True
        blocked_preview = self._gpu_preview_check.blockSignals(True)
        try:
            self._gpu_preview_check.setChecked(gpu_preview_factory)
        finally:
            self._gpu_preview_check.blockSignals(blocked_preview)
        blocked_export = self._gpu_export_check.blockSignals(True)
        try:
            self._gpu_export_check.setChecked(gpu_export_factory)
        finally:
            self._gpu_export_check.blockSignals(blocked_export)
        blocked_composite = self._rgb_composite_check.blockSignals(True)
        try:
            self._rgb_composite_check.setChecked(False)
        finally:
            self._rgb_composite_check.blockSignals(blocked_composite)
        blocked_priority = self._low_priority_export_check.blockSignals(True)
        try:
            self._low_priority_export_check.setChecked(False)
        finally:
            self._low_priority_export_check.blockSignals(blocked_priority)
        self._preview_panel.set_gpu_preview_enabled(gpu_preview_factory)
        ratio = DEFAULT_PREVIEW_SPLITTER_RATIO
        self._preview_splitter.setSizes(
            [round(ratio * 10_000), round((1.0 - ratio) * 10_000)]
        )

    @staticmethod
    def _preset_baselines(data):
        # Compare against the original on-disk libraries. The loaded versions
        # may contain migrated layouts or normalized fonts that must be saved.
        layouts = data.get("layout_presets")
        return (
            _style_presets_from_dict(data.get("style_presets")),
            _layout_presets_from_dict(layouts) if isinstance(layouts, list) else [],
        )

    @staticmethod
    def _preference_options():
        return dict(
            chorus_begin_default=DEFAULT_CHORUS_BEGIN_CHARS,
            chorus_end_default=DEFAULT_CHORUS_END_CHARS,
            font_catalog=get_n3_font_catalog(),
        )

    @staticmethod
    def prepare_preferences(settings_provider):
        """Only the isolated settings data and font snapshot reach the worker."""
        from concurrent.futures import ThreadPoolExecutor

        store = SubtitleRenderSettingsStore(settings_provider)
        backend = store.background_backend()
        options = SubtitleRenderWindow._preference_options()
        # Custom providers without an explicit worker port stay GUI-affine.
        raw = {}
        if backend is None:
            try:
                raw = store.load()
            except Exception:
                pass

        def decode():
            data = raw
            host_data = host_baseline = None
            if backend is not None:
                try:
                    data = backend.load()
                except Exception:
                    data = {}
                else:
                    host_data = value_snapshot(data)
                    host_baseline = value_snapshot(data)
            loaded = load_app_preferences(
                {**data, "screen": screen_settings_to_dict(ScreenSettings())}, **options
            )
            baselines = SubtitleRenderWindow._preset_baselines(data)
            snapshots = value_snapshot(dict(
                style_presets=loaded.style_presets,
                style_presets_baseline=baselines[0],
                layout_presets=loaded.layout_presets,
                layout_presets_baseline=baselines[1],
            ))
            return _StartupPreferences(data, loaded, baselines, snapshots, host_data, host_baseline)

        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="SubtitlePreferences")
        try:
            future = pool.submit(decode)
            yield future
            result = future.result()
            if result.host_data is not None:
                store.accept_background_result(result)
            return result
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _load_persisted_state(self, raw_settings=None, prepared=None) -> None:
        if raw_settings is None:
            raw_settings = self._load_subtitle_settings()
        self._restore_layout_order(raw_settings)
        remembered = raw_settings.get("last_initial_file_directory")
        self._last_initial_file_directory = remembered if isinstance(remembered, str) else ""
        self._roll_defaults = roll_defaults_from_dict(
            raw_settings.get("roll_defaults")
        )
        if hasattr(self, "_property_panel"):
            self._property_panel.set_roll_defaults(self._roll_defaults)
            self._property_panel.set_rolls_state(
                self._pre_roll, self._post_roll
            )
        # Fresh workspaces use 1080p/60 until a video is available. Resolve the
        # style at that height once; opened projects restore their own canvas.
        if prepared is None:
            loaded = load_app_preferences(
                {**raw_settings, "screen": screen_settings_to_dict(ScreenSettings())},
                **self._preference_options(),
            )
            baselines = self._preset_baselines(raw_settings)
        else:
            loaded, baselines = prepared.loaded, prepared.baselines
        self._subtitle_loading_defaults = loaded.subtitle_loading_defaults
        self._local_output_preferences = migrate_encoding_defaults(loaded.output)
        # 旧偏好里的 legacy "amf" 在此归一为 CQP，后续读写都只用新值。
        encoder_pref = self._local_output_preferences.get("encoder_mode")
        if encoder_pref is not None:
            self._local_output_preferences["encoder_mode"] = normalize_encoder_mode(
                str(encoder_pref)
            )
        self._app_default_style = loaded.app_default_style
        self._style = loaded.project_style
        self._layout_assignment_preference = loaded.layout_assignment
        self._auto_chorus_role = loaded.auto_chorus_role
        self._auto_chorus_begin_chars = loaded.auto_chorus_begin_chars
        self._auto_chorus_end_chars = loaded.auto_chorus_end_chars
        self._auto_chorus_overwrite = loaded.auto_chorus_overwrite
        self._auto_chorus_auto_apply = loaded.auto_chorus_auto_apply
        # 「批量识别导唱标记」对话框的上次设置：导入歌单/开窗前先重置成磁盘口径，
        # 两个导唱符对话框的预填都以这份记忆为准。
        remember_bitmap_settings({})
        remember_bitmap_settings(loaded.guide_replacement)
        self._style_presets = loaded.style_presets
        self._layout_presets = loaded.layout_presets
        self._new_project_title_layout_name = loaded.title_layout_name
        self._style_presets_baseline, self._layout_presets_baseline = baselines
        self._screen_settings = loaded.screen
        self._selected_scheme_key = loaded.selected_scheme_key
        self._preview_splitter_ratio = loaded.preview_splitter_ratio
        self._effect_view = loaded.effect_view
        if hasattr(self, "_property_panel"):
            self._property_panel.set_effect_view(self._effect_view)
        self._auto_save_enabled = loaded.auto_save_enabled
        self._auto_save_interval_minutes = loaded.auto_save_interval_minutes
        self._project_backup_count = loaded.project_backup_count
        if loaded.changed:
            self._save_persisted_state()

    def _on_effect_view_changed(self, view: EffectViewPreferences) -> None:
        self._effect_view = view
        self._schedule_persisted_state_save()

    def _on_preview_splitter_moved(self, _pos: int, _index: int) -> None:
        sizes = self._preview_splitter.sizes()
        total = sum(sizes)
        if total <= 0:
            return
        self._preview_splitter_ratio = sizes[0] / total
        self._splitter_save_timer.start()

    def _schedule_persisted_state_save(self) -> None:
        """标脏并推迟落盘，供属性面板等高频编辑路径调用。

        真正的写发生在停手 ``_PERSISTED_STATE_SAVE_DEBOUNCE_MS`` 之后，或在
        隐藏 / 关闭 / 退出时由 :meth:`_flush_persisted_state_save` 补齐。
        """
        self._persisted_state_dirty = True
        self._preference_save_runtime.invalidate()
        self._persisted_state_save_timer.start()

    def _flush_persisted_state_save(self) -> None:
        """有待落盘的偏好就立刻写一次，否则什么都不做。"""
        self._persisted_state_save_timer.stop()
        if self._persisted_state_dirty:
            self._save_persisted_state()
        if self._closing_window:
            self._splitter_save_timer.stop()
            self._preference_save_runtime.shutdown()

    def _save_persisted_state(self) -> None:
        self._persisted_state_save_timer.stop()
        self._persisted_state_dirty = False
        if hasattr(self, "_export_width_spin"):
            self._flush_export_spin_edits()
        output_values = None
        if hasattr(self, "_gpu_export_check"):
            local_output = self._local_output_preferences
            output_values = AppOutputPreferenceValues(
                gpu_preview_enabled=(
                    self._gpu_preview_check.isChecked()
                    or getattr(self, "_gpu_preview_runtime_fallback", False)
                ),
                gpu_preview_default_version=GPU_PREVIEW_DEFAULT_VERSION,
                preview_quality=self._transport_bar.preview_quality(),
                live_preview=self._preview_window.live_preview(),
                gpu_export_enabled=self._gpu_export_check.isChecked(),
                gpu_export_default_version=GPU_EXPORT_DEFAULT_VERSION,
                directory_mode=self._export_dir_mode,
                custom_directory=self._export_custom_dir,
                name_template=self._export_name_template,
                encoder_mode=str(local_output.get("encoder_mode") or ENCODER_CPU),
                codec=str(local_output.get("codec") or CODEC_H264),
                preset=str(local_output.get("preset") or DEFAULT_CPU_PRESET),
                crf=local_output.get("crf", DEFAULT_QUALITY),
                bitrate_mbps=local_output.get("bitrate_mbps", DEFAULT_VIDEO_BITRATE_MBPS),
                encoding_parallelism=local_output.get("encoding_parallelism", 0),
                rgb_composite=self._rgb_composite_check.isChecked(),
                low_priority_export=self._low_priority_export_check.isChecked(),
                output_format=self._export_format_value(),
            )
        save_input = AppPreferenceSaveInput(
            app_default_style=self._app_default_style,
            project_style=self._style,
            layout_assignment=self._layout_assignment_preference,
            subtitle_loading_defaults=subtitle_loading_settings_to_dict(
                self._subtitle_loading_defaults
            ),
            style_presets=self._style_presets,
            style_presets_baseline=self._style_presets_baseline,
            layout_presets=self._layout_presets,
            layout_presets_baseline=self._layout_presets_baseline,
            layout_order=self._layout_order if self._layout_order_dirty else None,
            cleared_layout_rows=tuple(
                sorted(self._layout_rows_cleared_for_default)
            ),
            asserted_layout_rows=dict(self._layout_rows_asserted),
            title_layout_name=self._new_project_title_layout_name,
            screen=screen_settings_to_dict(self._screen_settings),
            auto_chorus_role=self._auto_chorus_role,
            auto_chorus_begin_chars=self._auto_chorus_begin_chars,
            auto_chorus_end_chars=self._auto_chorus_end_chars,
            auto_chorus_overwrite=self._auto_chorus_overwrite,
            auto_chorus_auto_apply=self._auto_chorus_auto_apply,
            guide_replacement=last_bitmap_settings(),
            selected_scheme_key=self._selected_scheme_key,
            preview_splitter_ratio=self._preview_splitter_ratio,
            effect_view=self._effect_view,
            auto_save_enabled=self._auto_save_enabled,
            auto_save_interval_minutes=self._auto_save_interval_minutes,
            project_backup_count=self._project_backup_count,
            last_initial_file_directory=self._last_initial_file_directory,
            output=output_values,
        )
        self._preference_save_runtime.submit(save_input, dict(self._roll_defaults), prepare=prepare_app_preferences)

    def _on_preference_save_completed(self, revision, snapshot, result, error) -> None:
        current = revision == self._preference_save_runtime.revision
        if error is not None:
            logging.getLogger(__name__).warning('保存字幕渲染模块设置失败: %s', error)
            if current:
                self._persisted_state_dirty = True
                if not self._closing_window:
                    self._persisted_state_save_timer.start()
            return
        if not current:
            # Keep the new local edits, but advance their delta origin to the
            # local library that actually committed. Remote-only merged rows
            # have not been shown here yet and must not become local deletions.
            if result.local_style_baseline is not None:
                self._style_presets_baseline = result.local_style_baseline
            if result.local_layout_baseline is not None:
                self._layout_presets_baseline = result.local_layout_baseline
            return
        prepared = result.prepared
        self._app_default_style = prepared.app_default_style
        self._new_project_title_layout_name = result.title_layout_name
        self._restore_layout_order(prepared.data)
        # 本次显式清除 / 显式声明的行数接线已经落盘，下次保存不必重复。
        self._layout_rows_cleared_for_default.clear()
        self._layout_rows_asserted.clear()
        # 合并结果就是此刻盘上的内容：采纳它，本实例才能看到别的实例新增的预设，
        # 下一次保存的增量也才是相对这份新基线算的。
        merged = prepared.style_presets
        if merged is not None:
            changed = merged != self._style_presets or list(merged) != list(self._style_presets)
            self._style_presets = merged
            self._style_presets_baseline = result.style_baseline
            if changed and hasattr(self, '_property_panel'):
                self._property_panel.set_preset_schemes(merged)
        if prepared.layout_presets is not None:
            self._layout_presets = prepared.layout_presets
            self._layout_presets_baseline = result.layout_baseline

    def _effect_override_counts(self) -> dict[str, int]:
        """Lines (all tracks) whose per-line settings shadow a global effect block.

        ``animation`` counts the preset block; the entries after it name the
        single effects on the track of the effects page. ``karaoke_anim``,
        ``sing_fx`` and ``flash`` split the singing effect into its parts.
        """
        tracks = [self._timing_track, *(source.track for source in self._extra_sources)]
        counts = dict.fromkeys((
            "animation", "entry", "exit", "sing", "karaoke_anim", "sing_fx", "flash", "scanline",
            "post_filter", "volume", "lit",
        ), 0)
        for track in tracks:
            for line in getattr(track, "lines", None) or ():
                override = line.animation_override
                if override is not None:
                    counts["animation"] += 1
                    counts["entry"] += override.entry_anim != "inherit"
                    counts["exit"] += override.exit_anim != "inherit"
                    counts["sing"] += (
                        override.karaoke_anim != "inherit" or override.sing_fx != "inherit"
                        or override.karaoke_stroke_flash is not None or override.wave_pct is not None
                        or override.wipe_shine_pct is not None)
                    if override.image_path is not None:
                        counts["image"] = counts.get("image", 0) + 1
                    counts["karaoke_anim"] += override.karaoke_anim != "inherit"
                    if override.karaoke_anim in ("pudding_sing", "zoom_pulse"):
                        counts[override.karaoke_anim] = counts.get(override.karaoke_anim, 0) + 1
                    counts["sing_fx"] += override.sing_fx != "inherit"
                    counts["flash"] += override.karaoke_stroke_flash is not None
                    counts["scanline"] += override.scanline_enabled is not None
                counts["post_filter"] += line.post_filter_override is not None
                counts["volume"] += (
                    line.volume_head_override is not None
                    or line.volume_duration_override_ms is not None
                )
                counts["lit"] += line.lit_head_override is not None
        return counts

    def _suggested_preset_group(self) -> str:
        """Default preset group for saving all roles: the project's file name.

        An unsaved project falls back to the primary subtitle source's name.
        """
        for path in (self._project_path, getattr(self, "_subtitle_path", None)):
            if path is not None:
                stem = Path(path).stem.strip()
                if stem:
                    return stem
        return ""

    def _reload_style_presets_from_disk(self) -> None:
        """Pick up preset-library edits made by other running instances.

        The library is application-level shared state, so another instance may
        have added or changed presets since this one started.  Re-reading before
        the library opens keeps the list current without a restart; the baseline
        moves with it so this instance still only submits its own deltas.
        """

        rows = self._load_subtitle_settings().get("style_presets")
        loaded = _style_presets_from_dict(rows)
        merged = _style_presets_from_dict(merge_style_preset_library(
            rows, self._style_presets, self._style_presets_baseline,
        ))
        self._style_presets_baseline = deepcopy(loaded)
        self._style_presets = merged
        if hasattr(self, "_property_panel"):
            self._property_panel.set_preset_schemes(merged)

    def _save_builtin_scheme_default(self, key: str) -> None:
        target_reference = max(int(self._app_default_style.font_reference_height), 1)
        source_style = rescale_font_sizes(deepcopy(self._style), target_reference)
        if key == "global":
            changes = {
                field_name: deepcopy(getattr(source_style, field_name))
                for field_name in _BUILTIN_SCHEME_STYLE_FIELDS
            }
            self._app_default_style = replace(self._app_default_style, **changes)
            target = render_text("全局默认")
        elif key == f"custom:{TITLE_SCHEME_NAME}":
            scheme = source_style.custom_style_schemes.get(TITLE_SCHEME_NAME)
            if scheme is None:
                return
            schemes = dict(self._app_default_style.custom_style_schemes)
            schemes[TITLE_SCHEME_NAME] = deepcopy(scheme)
            self._app_default_style = replace(
                self._app_default_style,
                custom_style_schemes=schemes,
            )
            target = render_text("标题")
        else:
            return
        self._save_persisted_state()
        InfoBar.success(
            title=render_text("已保存软件默认值"),
            content=render_text("新建项目时将使用当前“{target}”方案。", target=target),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2500,
        )

    def _restore_layout_order(self, settings: dict) -> None:
        self._layout_order = layout_order_from_settings(settings)
        self._layout_order_dirty = False
        if hasattr(self, "_property_panel"):
            self._property_panel.set_layout_order(self._layout_order)
            self._lyrics_panel.set_layout_order(self._layout_order)

    def _on_layout_order_changed(self, order: list[str]) -> None:
        self._layout_order = tuple(order)
        self._layout_order_dirty = True
        self._lyrics_panel.set_layout_order(self._layout_order)
        self._schedule_persisted_state_save()

    def _open_layout_library_dialog(self) -> None:
        """布局预设库对话框：浏览 / 整理库，或把库中布局载入当前工程。

        对话框不回调宿主改库（库的写入只有布局页「保存到布局库」与对话框
        内的即时编辑两条，后者经信号送回）；因此不需要保存宿主引用或回灌。
        """

        from krok_helper.subtitle_render.frontend.properties.layout_library_dialog import (
            LayoutLibraryDialog,
        )

        # 库是多实例共享的：打开前先重读磁盘，拿到别的实例的新增/删除。
        self._reload_layout_presets_from_disk()
        dialog = LayoutLibraryDialog(
            presets=self._layout_presets,
            layout_order=self._layout_order,
            project_layout_names={layout.name for layout in self._style.layouts},
            library_reference_height=self._app_default_style.layout_reference_height,
            project_usage=self._layout_usage_summary(),
            parent=self,
        )
        dialog.layoutPresetsChanged.connect(self._adopt_layout_presets)
        dialog.layoutImportRequested.connect(self._import_layout_presets)
        dialog.exec()

    def _reload_layout_presets_from_disk(self) -> None:
        """Pick up layout-library edits made by other running instances.

        与 :meth:`_reload_style_presets_from_disk` 同口径：磁盘行为准，但
        本实例未落盘的编辑（对话框即时生效、防抖未触发）叠加其上不被冲掉；
        基线随磁盘前移，下一次保存仍只提交自己的增量。
        """

        settings = self._load_subtitle_settings()
        if not self._layout_order_dirty:
            self._restore_layout_order(settings)
        raw = settings.get("layout_presets")
        loaded = (
            _layout_presets_from_dict(raw) if isinstance(raw, list) else []
        )
        baseline_by_id = {
            str(preset.layout.layout_id or ""): preset
            for preset in self._layout_presets_baseline
        }
        current_by_id = {
            str(preset.layout.layout_id or ""): preset
            for preset in self._layout_presets
        }
        # 本实例未落盘的编辑（对话框即时生效、防抖未触发）叠加其上。
        unsaved = {
            preset_id: preset
            for preset_id, preset in current_by_id.items()
            if baseline_by_id.get(preset_id) != preset
        }
        removed = {
            preset_id
            for preset_id in baseline_by_id
            if preset_id not in current_by_id
        }
        self._layout_presets_baseline = deepcopy(loaded)
        merged_by_id = {
            str(preset.layout.layout_id or ""): preset
            for preset in loaded
            if str(preset.layout.layout_id or "") not in removed
        }
        merged_by_id.update(deepcopy(unsaved))
        new_presets = list(merged_by_id.values())
        self._sync_remembered_title_layout_name(self._layout_presets, new_presets)
        self._layout_presets = new_presets

    def _remembered_title_name_after_merge(
        self, previous: list, current: list
    ) -> Optional[str]:
        """库内重命名后，新建工程标题记忆名的**投影值**（纯函数，不写盘）。

        跟随的是**身份**（``layout_id``）而不是名字：名字只是显示字段，
        恢复出厂/并发入库都可能让同名条目换人。先找名字在原库里的持有者，
        再按 id 取它在现库的名字；持有者被删时才保留原名字（物化按既有
        口径回退）。
        """

        remembered = self._new_project_title_layout_name
        if not remembered:
            return remembered
        previous_owner = next(
            (
                str(preset.layout.layout_id or "")
                for preset in previous
                if preset.layout.name == remembered
            ),
            None,
        )
        if previous_owner is None:
            return remembered
        for preset in current:
            if str(preset.layout.layout_id or "") == previous_owner:
                return preset.layout.name
        return remembered

    def _sync_remembered_title_layout_name(
        self, previous: list, current: list
    ) -> None:
        """库内重命名后跟随新名（交互路径用；写盘走下一次保存）。"""

        renamed = self._remembered_title_name_after_merge(previous, current)
        if renamed != self._new_project_title_layout_name:
            self._new_project_title_layout_name = renamed
            self._schedule_persisted_state_save()

    def _adopt_layout_presets(self, presets: list) -> None:
        """对话框编辑回写：更新内存并经防抖落盘。"""
        self._sync_remembered_title_layout_name(self._layout_presets, presets)
        self._layout_presets = list(presets)
        self._schedule_persisted_state_save()

    def _import_layout_presets(self, presets: list) -> None:
        """把选中的布局库预设批量载入当前工程目录。

        逐条合并（同名替换保工程侧 id / 异名追加），全部换算到当前工程
        参考高度；页面布局引用不变，指派仍走布局列或「应用到全部页」。
        """

        if not presets:
            return
        project_height = max(int(self._style.layout_reference_height), 1)
        style = self._style
        names: list[str] = []
        selected_index = 0
        for preset in presets:
            layout = rescale_preset_layout(
                preset.layout, preset.reference_height, project_height
            )
            changes, selected_index = LayoutCatalogController.import_changes(
                style, layout
            )
            style = replace(style, **changes)
            names.append(layout.name)
        self._apply_style(style)
        self._property_panel.select_layout_index(selected_index)
        InfoBar.success(
            title=render_text("已载入到当前工程"),
            content=(
                (
                    render_text("布局“{names}”已加入当前工程", names=names[0])
                    if len(names) == 1
                    else render_text("已载入 {count} 个布局：", count=len(names))
                    + "、".join(f"“{name}”" for name in names[:4])
                    + ("…" if len(names) > 4 else "")
                )
                + render_text("；页面布局引用不受影响，可在布局列或「应用到全部页」中指派。")
            ),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2500,
        )

    #: 兼容单条调用（内部/测试仍可能按单条传）。
    def _import_layout_preset(self, preset) -> None:
        self._import_layout_presets([preset])

    def _save_layout_default(self, index: int) -> None:
        """保存到布局库：index 0 保存应用默认布局标量，index>0 入布局预设库。

        入库条目按名 upsert 并勾选默认加载（显式保存 = 用户要求新建工程默认
        可用，可在布局库对话框里调整）。index>0 的「按行数默认」随预设条目
        存储（``default_for_rows``）——应用样式上的旧布局目录是升级迁移时
        冻结的，挂在那里的映射会在下次装载时被 ensure 当悬空清掉。
        """

        if not 0 <= int(index) <= len(self._style.layouts):
            return
        target_reference = max(int(self._app_default_style.layout_reference_height), 1)
        source_style = rescale_layout_sizes(deepcopy(self._style), target_reference)
        if index == 0:
            changes = {
                field_name: deepcopy(getattr(source_style, field_name))
                for field_name in _LAYOUT_DEFAULT_VALUE_FIELDS
            }
            self._app_default_style = replace(self._app_default_style, **changes)
            target = layout_display_name(self._style, "default")
            rows = max(1, min(len(source_style.line_alignments), 8))
            # index 0 的目标是恒有效的 "default"（Style 自身），可继续挂在
            # 应用级行数映射上；同时清掉预设条目上的同行数接线——物化时
            # 预设接线会覆盖应用映射，不清除的话这次保存不生效。
            mapping = dict(self._app_default_style.default_layout_by_row_count)
            mapping[rows] = "default"
            self._app_default_style = replace(
                self._app_default_style, default_layout_by_row_count=mapping
            )
            self._layout_presets = [
                replace(preset, default_for_rows=None)
                if preset.default_for_rows == rows
                else preset
                for preset in self._layout_presets
            ]
            # 别的实例可能在本实例不知情时给同一行数接了线：记下来，让保存
            # 时的增量合并也清空该档位，否则物化时它仍会盖掉全局默认。
            self._layout_rows_cleared_for_default.add(rows)
            self._layout_rows_asserted.pop(rows, None)
        else:
            saved_layout = deepcopy(source_style.layouts[index - 1])
            presets = list(self._layout_presets)
            matched = next(
                (
                    position
                    for position, preset in enumerate(presets)
                    if preset.layout.name == saved_layout.name
                ),
                None,
            )
            target = saved_layout.name
            rows = max(1, min(len(saved_layout.line_alignments), 8))
            # 同行数的旧接线让位（一个行数只有一条默认）。
            presets = [
                replace(preset, default_for_rows=None)
                if preset.default_for_rows == rows
                and preset.layout.name != saved_layout.name
                else preset
                for preset in presets
            ]
            if matched is None:
                # 追加：身份校验统一走 ``make_layout_id``——空 id、保留 id
                # ``default``（全局默认布局）、库内已占用的 id 一律改发新 id。
                used_ids = {
                    str(preset.layout.layout_id or "") for preset in presets
                }
                saved_layout = replace(
                    saved_layout,
                    layout_id=make_layout_id(saved_layout.layout_id, used_ids),
                )
                placed_id = str(saved_layout.layout_id or "")
                presets.append(
                    LayoutPreset(
                        layout=saved_layout,
                        default_load=True,
                        default_for_rows=rows,
                        reference_height=target_reference,
                    )
                )
            else:
                # 同名替换：保留库条目的 layout_id（多实例增量合并的身份键）；
                # 库里若存着非法身份（旧数据/手改 JSON）顺手修好。
                used_ids = {
                    str(preset.layout.layout_id or "")
                    for position, preset in enumerate(presets)
                    if position != matched
                }
                kept_id = make_layout_id(
                    presets[matched].layout.layout_id, used_ids
                )
                saved_layout = replace(saved_layout, layout_id=kept_id)
                placed_id = str(kept_id or "")
                presets[matched] = LayoutPreset(
                    layout=saved_layout,
                    default_load=True,
                    default_for_rows=rows,
                    reference_height=target_reference,
                )
            # 显式声明：合并时无条件让该档位指向这个预设（值可能和旧基线
            # 完全相同，不能靠差异判断），同时撤销同档位的全局默认清除。
            if placed_id:
                self._layout_rows_asserted[rows] = placed_id
                self._layout_rows_cleared_for_default.discard(rows)
            self._layout_presets = presets
        self._save_persisted_state()
        if index == 0:
            InfoBar.success(
                title=render_text("已保存软件默认布局"),
                content=(
                    render_text("新建工程中 {rows} 行页面将默认使用布局“{target}”；当前工程不受影响（未在布局库中新增条目）。", rows=rows, target=target)
                ),
                parent=self,
                position=InfoBarPosition.BOTTOM_RIGHT,
                duration=2500,
            )
            return
        InfoBar.success(
            title=render_text("已保存到布局库"),
            content=(
                render_text("布局“{target}”已存入布局库并设为默认加载；以后新建项目中 {rows} 行页面将默认使用它。默认加载可随时在布局库中调整；当前工程不受影响。", target=target, rows=rows)
            ),
            parent=self,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2500,
        )

    def _load_subtitle_settings(self) -> dict:
        try:
            return self._settings_store.load()
        except Exception:
            return {}

    def _sync_preview_output_size(self) -> None:
        width = self._export_width_spin.value()
        height = self._export_height_spin.value()
        self._preview_panel.set_output_size(width, height)
        if hasattr(self, "_preview_window"):
            self._preview_window.set_output_size(width, height)
        if hasattr(self, "_export_monitor_frame"):
            self._export_monitor_frame.set_aspect_ratio(width, height)
            self._sync_export_monitor_card_size(width, height)

    def _sync_export_monitor_card_size(self, width: int, height: int) -> None:
        if width <= 0 or height <= 0 or not hasattr(self, "_export_monitor_card"):
            return
        settings_height = max(self._export_settings_col.sizeHint().height(), 1)
        margins = self._export_monitor_layout.contentsMargins()
        spacing = max(self._export_monitor_layout.spacing(), 0)
        chrome_height = (
            margins.top()
            + margins.bottom()
            + self._export_monitor_header.sizeHint().height()
            + self._export_format_label.sizeHint().height()
            + spacing * 2
        )
        max_frame_height = max(settings_height - chrome_height, 1)
        target_width = max(
            int(round(max_frame_height * width / height)) + margins.left() + margins.right(), 1
        )
        self._export_monitor_card.setMaximumWidth(target_width)
        frame_width = max(self._export_monitor_frame.width(), 1)
        frame_height = min(max_frame_height, max(int(round(frame_width * height / width)), 1))
        self._export_monitor_card.setFixedHeight(frame_height + chrome_height)

    def _export_output_base(self) -> Optional[Path]:
        """默认输出目录 / 文件名的来源素材：视频 > 背景素材 > 字幕文件。"""
        background_path = (
            Path(self._background_source.path)
            if self._background_source is not None and self._background_source.path
            else None
        )
        return self._video_path or background_path or self._subtitle_path

    def _default_export_dir(self) -> Path:
        base = self._export_output_base()
        return base.parent if base is not None else Path.cwd()

    def _own_export_dir(self) -> Path:
        """导出位置设置给出的目录（全局设置，不含作品文件夹）。"""
        if self._export_dir_mode == EXPORT_DIR_CUSTOM and self._export_custom_dir:
            return Path(self._export_custom_dir).expanduser()
        return self._default_export_dir()

    def _resolved_export_dir(self) -> Path:
        """实际导出目录：作品文件夹接管时为作品文件夹，否则按导出位置设置。"""
        original = self._own_export_dir()
        return current_project_folder().output_dir(SUBTITLE_EXPORT_OUTPUT_KEY, original) or original

    def _sync_export_directory(self) -> None:
        if hasattr(self, "_export_dir_edit"):
            self._export_dir_edit.setText(str(self._resolved_export_dir()))
            from krok_helper.project_folder_ui import output_override_hint

            hint = output_override_hint(SUBTITLE_EXPORT_OUTPUT_KEY, self._own_export_dir())
            self._export_dir_edit.setToolTip(hint or "")

    def _set_export_directory_settings(
        self,
        mode: str,
        custom_dir: str,
        *,
        persist: bool,
    ) -> None:
        if mode not in {EXPORT_DIR_SOURCE_VIDEO, EXPORT_DIR_CUSTOM}:
            raise ValueError(f"unsupported export directory mode: {mode}")
        custom_dir = str(custom_dir or "").strip()
        if mode == EXPORT_DIR_CUSTOM and not custom_dir:
            raise ValueError("custom export directory is required")
        self._export_dir_mode = mode
        self._export_custom_dir = custom_dir
        self._sync_export_directory()
        if persist:
            self._save_persisted_state()

    def _export_name_template_values(self) -> dict[str, str]:
        """模板占位符取值。

        ``source_name`` 在什么素材都没有时退回 ``subtitle_render``——这是改成模板
        之前就有的兜底，缺了它默认名会变成孤零零的 ``_yurika出力``。另外两个是用户
        显式选的占位符，素材没到位就留空。
        """
        base = self._export_output_base()
        return {
            "source_name": base.stem if base is not None else "subtitle_render",
            "video_name": self._video_path.stem if self._video_path is not None else "",
            "subtitle_name": (
                self._subtitle_path.stem if self._subtitle_path is not None else ""
            ),
        }

    def _default_export_name(self) -> str:
        """按命名模板生成默认文件名；模板出问题时退回内置默认，不打断导出。"""
        from krok_helper.pipeline import render_name_template

        values = self._export_name_template_values()
        for template in (self._export_name_template, DEFAULT_EXPORT_NAME_TEMPLATE):
            try:
                rendered = render_name_template(template, render_text("导出文件名"), values)
            except Exception:
                continue
            if rendered:
                return rendered
        return f"subtitle_render{DEFAULT_OUTPUT_NAME_SUFFIX}"

    def _normalized_export_name(self) -> str:
        """文件名输入框内容（用户手滑带上 .mp4 时剥掉，扩展名由拼装统一补）。"""
        name = self._export_name_edit.text().strip()
        if name.lower().endswith(".mp4"):
            name = name[:-4].strip()
        return name

    def _export_output_text(self) -> str:
        """当前输出全路径文本；目录或文件名为空时返回空串（存项目用）。"""
        directory = self._export_dir_edit.text().strip()
        name = self._normalized_export_name()
        if not directory or not name:
            return ""
        return str(Path(directory) / f"{name}.mp4")

    def _prefill_export_output(self, *, force_name: bool = False) -> None:
        """Prefill output location/name, optionally rebasing the name to new media."""
        self._sync_export_directory()
        current = self._export_name_edit.text().strip()
        if force_name or not current or current == self._export_auto_name:
            name = self._default_export_name()
            self._export_name_edit.setText(name)
            self._export_auto_name = name

    def _resolve_ffmpeg_dir(self) -> Optional[Path]:
        try:
            return read_ffmpeg_directory()
        except Exception:
            return None

    def _resolve_nvenc_ffmpeg_dir(self) -> Optional[Path]:
        try:
            return read_nvenc_ffmpeg_directory()
        except Exception:
            return None

    def _build_render_job(self) -> RenderJob:
        if hasattr(self, "_export_width_spin"):
            self._flush_export_spin_edits()
        if self._video_info is not None:
            try:
                resolved = resolve_source_screen(self._screen_settings, self._video_info)
            except ValueError as exc:
                raise ProcessingError(exception_message(exc)) from exc
            if resolved != self._screen_settings:
                self._on_export_screen_changed()
        directory = self._export_dir_edit.text().strip()
        name = self._normalized_export_name()
        default_name = self._default_export_name() if not name else ""
        result = self._export_job_controller.build(
            ExportJobInputs(
                track=self._timing_track,
                style=self._style,
                background_video_path=self._video_path,
                background_source=self._background_source,
                audio_path=(
                    self._audio_path
                    if self._audio_path is not None
                    and self._audio_path != self._video_path
                    else None
                ),
                output_directory=directory,
                output_name=name,
                default_output_name=default_name,
                extra_tracks=tuple(self._extra_track_list()),
                width=self._export_width_spin.value(),
                height=self._export_height_spin.value(),
                fps=self._export_fps_value(),
                duration_ms=self._current_export_duration_ms(),
                include_audio=self._export_includes_audio(),
                encoder_mode=str(
                    self._export_encoder_combo.currentData() or ENCODER_CPU
                ),
                crf=self._export_crf_spin.value(),
                bitrate_mbps=self._export_bitrate_spin.value(),
                encoding_parallelism=self._export_parallelism_spin.value(),
                preset=str(self._export_preset_combo.currentData() or DEFAULT_CPU_PRESET),
                codec=self._export_codec_value(),
                gpu_export_enabled=self._gpu_export_check.isChecked(),
                rgb_composite=self._rgb_composite_check.isChecked(),
                low_priority=self._low_priority_export_check.isChecked(),
                output_format=self._export_format_value(),
                pre_roll=self._pre_roll,
                post_roll=self._post_roll,
                main_media_end_ms=(
                    int(round(self._video_info.duration * 1000))
                    if self._video_info is not None and self._video_info.duration > 0
                    else None
                ),
                main_audio_end_ms=(
                    int(round(self._audio_info.duration * 1000))
                    if self._audio_info is not None and self._audio_info.duration > 0
                    else None
                ),
                main_background_has_audio=bool(
                    self._video_info is not None and self._video_info.audio_streams > 0
                ),
                main_background_interlaced=bool(
                    self._video_info is not None and self._video_info.is_interlaced
                ),
                main_background_source_fps=(
                    self._video_info.video_fps
                    if self._video_info is not None
                    else None
                ),
                main_background_color_params=(
                    untagged_video_color_params(
                        self._video_info.video_width,
                        self._video_info.video_height,
                        self._video_info.video_color_space,
                        self._video_info.video_color_range,
                    )
                    if self._video_info is not None
                    else ""
                ),
                main_background_gamut_filter=(
                    wide_gamut_conversion_filter(
                        self._video_info.video_width,
                        self._video_info.video_height,
                        self._video_info.video_color_space,
                        self._video_info.video_color_range,
                        self._video_info.video_color_primaries,
                        self._video_info.video_color_transfer,
                    )
                    if self._video_info is not None
                    else ""
                ),
                audio_visualizer=self._project_document.audio_visualizer,
            )
        )
        if result.used_default_name:
            self._export_name_edit.setText(result.output_name)
            self._export_auto_name = result.output_name
        return result.job

    def _current_export_duration_ms(self) -> int:
        roll_plan = self._current_roll_plan()
        return self._export_job_controller.resolve_duration_ms(
            self._all_tracks(),
            video_info=self._video_info,
            audio_info=self._audio_info,
            roll_plan=roll_plan if roll_plan.active else None,
        )

    def _confirm_project_saved_before_export(self) -> bool:
        """导出前先把工程落盘；返回 ``False`` 表示用户取消了这次导出。

        成片一旦导出，用户回头多半要照着同一版工程改字幕或配色。这里不给
        「不保存直接导出」那条路：要么存，要么这次不导。
        """
        path = self._project_path
        present = path is not None and project_file_is_present(path)
        if present and not self._project_dirty:
            return True
        if path is None:
            detail = render_text("当前项目还没有保存成工程文件（{PROJECT_FILE_SUFFIX}）。", PROJECT_FILE_SUFFIX=PROJECT_FILE_SUFFIX)
        elif not present:
            # 保存过 ≠ 文件还在：被外部删除或随移动盘拔走后，只剩内存里的路径。
            detail = render_text("当前项目的工程文件已不在原位置（{path}）。", path=path)
        else:
            detail = render_text("当前项目有未保存的改动。")
        if not fluent_question(
            self,
            render_text("导出前先保存项目"),
            render_text("{detail}\n保存后导出的成片才有对应的工程可以回头再改。", detail=detail),
            yes_text=render_text("保存并导出"),
            no_text=render_text("取消导出"),
            default_cancel=True,
        ):
            return False
        return self._save_project()

    def _open_export_clip_dialog(self) -> None:
        from .dialogs.export_clip import ExportClipDialog
        from ..engine.export.render_job_policy import validate_render_job

        if self._export_clip_dialog is not None:
            self._export_clip_dialog.raise_()
            self._export_clip_dialog.activateWindow()
            return
        if self._export_start_pending or self._export_runtime_controller.is_active(self._current_export_runtime()):
            return
        try:
            job = self._build_render_job()
            validate_render_job(job)
        except ProcessingError as exc:
            fluent_error(self, render_text("无法导出片段"), localized_processing_message(exc))
            return
        self._transport_bar.pause()
        generation = self._project_generation
        revision = self._project_session.revision
        dialog = ExportClipDialog(
            job, position_ms=self._transport_bar.current_time_ms,
            previous_range=self._export_clip_range,
            gpu_preview=self._gpu_preview_check.isChecked(),
            ffmpeg_dir=self._resolve_ffmpeg_dir(), nvenc_ffmpeg_dir=self._resolve_nvenc_ffmpeg_dir(), parent=self,
        )
        self._export_clip_dialog = dialog
        # All export entry points share the existing reentrancy guard. The
        # dialog remains modeless so the workbench's native preview stays live.
        self._export_start_button.setEnabled(False)
        self._export_clip_button.setEnabled(False)
        selected_job = None
        try:
            if dialog.exec():
                if generation != self._project_generation:
                    fluent_info(self, render_text("工程已切换"), render_text("请在当前工程重新选择导出片段。"))
                elif revision != self._project_session.revision:
                    fluent_info(self, render_text("工程内容已变化"), render_text("请重新打开「导出片段」，确认最新工程的画面与范围。"))
                else:
                    selected_job = dialog.selected_job()
                    if self._export_clip_range != dialog.range_ms:
                        self._export_clip_range = dialog.range_ms
                        self._mark_project_dirty()
        finally:
            dialog.shutdown()
            dialog.deleteLater()
            self._export_clip_dialog = None
            self._export_start_button.setEnabled(True)
            self._export_clip_button.setEnabled(True)
        if selected_job is not None and not self._closing_window:
            self._start_render_export(selected_job)

    def _start_worker_benchmark(self) -> None:
        """Benchmark the open project and current export settings on demand."""
        if self._export_start_pending or self._render_thread is not None or getattr(self, "_export_clip_dialog", None) is not None:
            return
        self._export_start_pending = True
        try:
            job = self._build_render_job()
            if job.output_format != OUTPUT_FORMAT_MP4:
                fluent_info(self, render_text("渲染线程测速"), render_text("请先选择 MP4 格式。"))
                return
        except (ProcessingError, ValueError) as exc:
            fluent_error(self, render_text("无法测速"), localized_processing_message(exc))
            return
        finally:
            self._export_start_pending = False

        from ..engine.text.font_preparation import iter_prepare_fonts
        from ..engine.visualizer.scene import song_info
        from ..engine.visualizer.song_info import iter_prepare_song_info
        self._benchmark_active = True
        self._export_start_button.setEnabled(False)
        self._export_clip_button.setEnabled(False)
        self._export_benchmark_button.setEnabled(False)
        self._export_stop_button.setEnabled(True)
        self._export_progress.setError(False)
        self._export_progress.setPaused(False)
        self._export_progress.setRange(0, 0)
        self._export_progress.setValue(0)
        show_status(self._export_status_label, render_text("正在准备渲染线程测速…"))
        thread = QThread(self)
        worker = _WorkerBenchmarkWorker(job, self._resolve_ffmpeg_dir(), self._resolve_nvenc_ffmpeg_dir())
        worker.moveToThread(thread)
        worker.progressChanged.connect(self._on_worker_benchmark_progress)
        worker.finished.connect(self._finish_worker_benchmark)
        worker.cancelled.connect(self._cancel_worker_benchmark)
        worker.failed.connect(self._fail_worker_benchmark)
        for signal in (worker.finished, worker.cancelled, worker.failed):
            signal.connect(thread.quit)
        thread.started.connect(worker.run)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._clear_render_thread)
        thread.finished.connect(thread.deleteLater)
        self._render_thread = thread
        self._render_worker = worker
        runtime = ExportRuntimeHandles(thread=thread, worker=worker)
        self._render_runtime = runtime
        steps = chain(iter_prepare_fonts(job.track, job.style, list(job.extra_tracks)),
                      iter_prepare_song_info(song_info(job.audio_visualizer), job.style))
        timer = QTimer(self)
        timer.setInterval(1)
        runtime.preparation_timer = timer
        runtime.preparing = True

        def advance() -> None:
            try:
                next(steps)
            except StopIteration:
                timer.stop()
                timer.deleteLater()
                runtime.preparation_timer = None
                runtime.preparing = False
                thread.start()
            except Exception as exc:  # noqa: BLE001
                timer.stop()
                timer.deleteLater()
                runtime.preparation_timer = None
                runtime.preparing = False
                self._fail_worker_benchmark(str(exception_message(exc)))
                worker.deleteLater()
                thread.deleteLater()
                self._clear_render_thread()

        timer.timeout.connect(advance)
        timer.start()
        self._refresh_project_title()

    def _on_worker_benchmark_progress(self, done: int, total: int, workers: int, seconds: float) -> None:
        self._export_progress.setRange(0, total)
        self._export_progress.setValue(done)
        if seconds <= 0:
            show_status(self._export_status_label, render_text(
                "渲染线程测速 {done}/{total}：{workers} 线程不可用，继续测试",
                done=done, total=total, workers=workers))
            return
        show_status(self._export_status_label, render_text(
            "渲染线程测速 {done}/{total}：{workers} 线程，{seconds:.1f} 秒",
            done=done, total=total, workers=workers, seconds=seconds))

    def _finish_worker_benchmark(self, workers: int, scores: dict[int, float]) -> None:
        self._benchmark_active = False
        self._export_progress.setValue(self._export_progress.maximum())
        show_status(self._export_status_label, render_text("测速完成：已记住 {workers} 个 Skia 渲染线程", workers=workers))
        self._reset_worker_benchmark_buttons()
        fluent_info(self, render_text("渲染线程测速完成"), render_text(
            "本机最合适的渲染线程数：{workers}。后续相同设备和导出设置会直接使用。",
            workers=workers))

    def _cancel_worker_benchmark(self) -> None:
        self._benchmark_active = False
        self._export_progress.setPaused(True)
        show_status(self._export_status_label, render_text("渲染线程测速已停止，未更新结果。"))
        self._reset_worker_benchmark_buttons()

    def _fail_worker_benchmark(self, message: str) -> None:
        self._benchmark_active = False
        self._export_progress.setError(True)
        show_status(self._export_status_label, render_text("渲染线程测速失败"))
        self._reset_worker_benchmark_buttons()
        fluent_error(self, render_text("渲染线程测速失败"), localized_processing_message(message))

    def _reset_worker_benchmark_buttons(self) -> None:
        self._export_start_button.setEnabled(True)
        self._export_clip_button.setEnabled(True)
        self._export_benchmark_button.setEnabled(True)
        self._export_stop_button.setEnabled(False)

    def _start_render_export(self, clip_job: RenderJob | None = None) -> None:
        if getattr(self, "_export_clip_dialog", None) is not None:
            return
        if self._export_start_pending:
            return
        if self._export_runtime_controller.is_active(
            self._current_export_runtime()
        ):
            fluent_info(self, render_text("导出中"), render_text("当前导出任务还在处理中，请稍等。"))
            return
        # 「保存并导出」确认框是非模态嵌套事件循环，期间主窗口仍可交互，而
        # _render_thread 要到 prepare 之后才赋值，is_active 拦不住确认框期间的
        # 第二次「开始导出」。进入时先禁用按钮并上闩锁；未走到启动的返回路径
        # （构建失败、用户取消保存、链路异常）就地恢复按钮，真正启动后由
        # success/cancelled/failed 三个 finish 回调恢复。
        self._export_start_pending = True
        self._export_start_button.setEnabled(False)
        self._export_benchmark_button.setEnabled(False)
        if hasattr(self, "_export_clip_button"):
            self._export_clip_button.setEnabled(False)
        # 导出前置检查/字体预热都在 GUI 线程；先把状态画出来再干活，
        # 否则用户点完「开始导出」会看到窗口原样不动，误判成卡死。
        previous_status = getattr(self._export_status_label, "_render_status_message", self._export_status_label.text())
        show_status(self._export_status_label, render_text("正在检查导出设置…"))
        self._export_stop_button.setEnabled(False)
        _pump_paint_events()
        launching = False
        try:
            try:
                job = clip_job if clip_job is not None else self._build_render_job()
                if clip_job is not None:
                    from ..engine.export.render_job_policy import validate_render_job
                    validate_render_job(job)
            except ProcessingError as exc:
                fluent_error(self, render_text("无法导出"), localized_processing_message(exc))
                return
            self._export_active_output_format = job.output_format
            self._export_active_clip = clip_job is not None
            # 先校验再问保存：素材都没齐时不该先把用户拖进另存为对话框。
            if not self._confirm_project_saved_before_export():
                return
            launching = True
        finally:
            self._export_start_pending = False
            if not launching:
                self._export_start_button.setEnabled(True)
                self._export_benchmark_button.setEnabled(True)
                if hasattr(self, "_export_clip_button"):
                    self._export_clip_button.setEnabled(True)
                # 早退（构建失败 / 用户取消保存）不能把「正在检查」永久留在
                # 页脚；恢复点击前的状态文案。
                show_status(self._export_status_label, previous_status)

        self._export_progress.setPaused(False)
        self._export_progress.setError(False)
        self._export_progress.setRange(0, 0)
        show_status(self._export_status_label, render_text("正在准备导出…"))
        _pump_paint_events()
        # 导出预览：临时目录承接 ffmpeg 持续覆盖写入的合成帧
        self._cleanup_export_preview_dir()
        try:
            self._export_preview_dir = Path(tempfile.mkdtemp(prefix="krok_export_preview_"))
            self._export_preview_file = self._export_preview_dir / "frame.jpg"
        except OSError:
            self._export_preview_dir = None
            self._export_preview_file = None
        self._export_preview_mtime_ns = 0
        self._export_monitor_view.clear_frame()
        show_status(self._export_eta_label, render_text("正在准备…"))
        show_status(self._export_format_label, self._export_format_text(job))
        self._export_started_monotonic = time.monotonic()
        self._export_preview_activity.set_desired(True)

        preview_width = _export_preview_width(
            self._export_monitor_view.size(),
            float(self._export_monitor_view.devicePixelRatioF()),
            job.width,
            job.height,
        )
        # prepare_fonts() 必须在 GUI 线程做字体能力预热；工程字体多时会有
        # 几秒空档，先明确告诉用户在预热而不是卡死（导出线程尚未启动，
        # 这时心跳还没开始）。
        show_status(self._export_status_label, render_text("正在预热字体与渲染环境…"))
        _pump_paint_events()
        runtime = self._export_runtime_controller.prepare(
            parent=self,
            job=job,
            ffmpeg_dir=self._resolve_ffmpeg_dir(),
            preview_image_path=self._export_preview_file,
            preview_width=preview_width,
            nvenc_ffmpeg_dir=self._resolve_nvenc_ffmpeg_dir(),
            callbacks=ExportRuntimeCallbacks(
                progress=self._on_render_progress,
                log=self._on_render_log,
                success=self._finish_render_success,
                cancelled=self._finish_render_cancelled,
                failed=self._finish_render_failure,
                thread_finished=self._clear_render_thread,
            ),
        )
        self._render_thread = runtime.thread
        self._render_worker = runtime.worker
        self._render_runtime = runtime
        if getattr(self, "_retired_skia_preference_notice", False):
            self._retired_skia_preference_notice = False
            self._on_render_log(render_text(
                "旧版「使用 Skia 后端」开关已移除，字幕预览和导出统一使用 Skia 渲染。"))
        self._sync_preview_window_visibility()
        self._export_runtime_controller.start(runtime)
        # 线程真正起来后才允许「停止导出」：准备阶段泵事件时按钮若已启用，
        # 用户点了会在 _render_thread 赋值之前被静默忽略。
        self._export_stop_button.setEnabled(True)
        self._refresh_project_title()

    def _stop_render_export(self) -> None:
        runtime = self._current_export_runtime()
        if runtime is None or not self._export_runtime_controller.is_active(
            runtime
        ):
            return
        if self._benchmark_active:
            if fluent_question(self, render_text("停止测速"), render_text("确定停止当前渲染线程测速吗？"),
                               yes_text=render_text("停止测速"), no_text=render_text("继续测速"), default_cancel=True):
                self._export_runtime_controller.cancel(runtime)
                self._export_stop_button.setEnabled(False)
            return
        confirmed = fluent_question(
            self,
            render_text("停止导出"),
            render_text("确定要停止当前导出吗？\n未完成文件将被清理。"),
            yes_text=render_text("停止导出"),
            no_text=render_text("继续导出"),
            default_cancel=True,
        )
        if not confirmed:
            return
        # 确认框是非模态嵌套事件循环，期间主窗口仍可交互，导出也可能已经
        # success/cancelled/failed 收尾（按钮与文案已被 finish 回调重写）。
        # 此刻再按下闩锁会把「正在停止导出…」永久留在界面上——没有任何
        # 回调会再改它。复查运行状态，已结束就原样返回。
        if not self._export_runtime_controller.is_active(runtime):
            return
        self._export_stop_button.setEnabled(False)
        show_status(self._export_status_label, render_text("正在停止导出…"))
        self._export_runtime_controller.cancel(runtime)

    def _current_export_runtime(self) -> Optional[ExportRuntimeHandles]:
        if self._render_thread is None or self._render_worker is None:
            return None
        runtime = getattr(self, "_render_runtime", None)
        if runtime is not None and runtime.thread is self._render_thread:
            return runtime
        return ExportRuntimeHandles(
            thread=self._render_thread,
            worker=self._render_worker,
        )

    def _on_render_progress(self, done: int, total: int) -> None:
        if not ui_active(self):
            # 导出 worker 全速推进；隐藏期间只留最新一帧数据，
            # 恢复可见（on_visibility 回调）时再落到 UI。
            self._export_pending_progress = (done, total)
            return
        self._apply_render_progress(done, total)

    def _apply_render_progress(self, done: int, total: int) -> None:
        self._export_progress.setRange(0, max(total, 1))
        self._export_progress.setValue(done)
        show_status(self._export_status_label, render_text("正在导出… {done}/{total} 帧", done=done, total=total))
        elapsed = time.monotonic() - self._export_started_monotonic
        if done > 0 and elapsed >= 1.0:
            rate = done / elapsed
            remaining = max(total - done, 0) / max(rate, 1e-6)
            show_status(
                self._export_eta_label,
                render_text("剩余约 {eta_seconds} · {rate:.0f} 帧/秒", eta_seconds=_format_eta_seconds(remaining), rate=rate)
            )

    def _flush_pending_export_progress(self) -> None:
        """恢复可见（或仍可见时的冗余调用）时重放隐藏期间攒下的导出状态。"""
        if not ui_active(self):
            return
        progress = self._export_pending_progress
        if progress is not None:
            self._export_pending_progress = None
            self._apply_render_progress(*progress)
        log = self._export_pending_log
        if log is not None:
            self._export_pending_log = None
            show_status(self._export_status_label, log)

    def _on_render_log(self, message: str) -> None:
        if message == "执行命令:":
            self._suppress_next_render_command_log = True
            return
        if self._suppress_next_render_command_log:
            self._suppress_next_render_command_log = False
            return
        if "Late SEI is not implemented" in message or (
            "If you want to help, upload a sample of this file" in message
            and "ffmpeg-devel" in message
        ):
            return
        if not ui_active(self):
            # 日志是低频事件（秒级一条），隐藏期直接落 UI 没有绘制成本；
            # 只缓存不上屏的话，长「准备」阶段（预扫/GPU 预热）在恢复可见前
            # 会一直停留在「正在准备导出…」，用户无从得知当前阶段。
            # pending 仍照旧记录，保持恢复可见时的重放语义。
            self._export_pending_log = message
            show_status(self._export_status_label, message)
            return
        show_status(self._export_status_label, message)

    def _export_codec_value(self) -> str:
        return str(self._export_codec_combo.currentData() or CODEC_H264)

    @staticmethod
    def _codec_display(codec: str) -> str:
        return "H.265 (HEVC)" if codec == CODEC_HEVC else "H.264 (AVC)"

    def _refresh_export_format_label(self) -> None:
        # 导出进行中标签由 _export_format_text 的完整信息占据，不在此覆盖
        if not self._export_start_button.isEnabled():
            return
        directory_text = self._export_dir_edit.text().strip()
        directory = Path(directory_text).expanduser() if directory_text else None
        show_status(
            self._export_format_label,
            self._export_format_values_text(
                codec=self._export_codec_value(),
                width=self._export_width_spin.value(),
                height=self._export_height_spin.value(),
                fps=self._export_fps_value(),
                output_directory=directory,
                output_format=self._export_format_value(),
            )
        )

    def _export_format_text(self, job: RenderJob) -> str:
        return self._export_format_values_text(
            codec=job.codec,
            width=job.width,
            height=job.height,
            fps=job.fps,
            output_directory=job.output_path.parent,
            output_format=job.output_format,
        )

    def _export_format_values_text(
        self,
        *,
        codec: str,
        width: int,
        height: int,
        fps: int | float,
        output_directory: Optional[Path],
        output_format: str = OUTPUT_FORMAT_MP4,
    ) -> str:
        if output_format == OUTPUT_FORMAT_MP4:
            format_name = f"MP4 · {self._codec_display(codec)}"
        else:
            format_name = LocalizedText(
                "RenderWorkflow", dict(EXPORT_FORMAT_CHOICES).get(output_format, output_format)
            )
        free_gb = _local_disk_free_gb(output_directory) if output_directory is not None else None
        space = render_text(" · 磁盘可用 {free_gb:.0f} GB", free_gb=free_gb) if free_gb is not None else ""
        return render_text(
            "输出格式: {format_name} · {width}×{height} @ {fps:g}fps{space}",
            format_name=format_name, width=width, height=height, fps=fps, space=space,
        )

    def _poll_export_preview(self) -> None:
        path = self._export_preview_file
        if path is None:
            return
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            return
        if mtime_ns == self._export_preview_mtime_ns:
            return
        image = QImage(str(path))
        if image.isNull():
            return  # 极少数情况下文件尚未写完，下个周期再试
        self._export_preview_mtime_ns = mtime_ns
        self._export_monitor_view.set_frame(image)

    def _stop_export_preview_polling(self) -> None:
        self._export_preview_activity.set_desired(False)
        # 任务收尾：三个 finish 路径都会重写导出 UI 终态，
        # 攒下的隐藏期进度不能在之后恢复可见时被重放。
        self._export_pending_progress = None
        self._export_pending_log = None
        self._poll_export_preview()  # 收尾再读一次，保住最后写入的帧

    def _cleanup_export_preview_dir(self) -> None:
        directory = self._export_preview_dir
        self._export_preview_dir = None
        self._export_preview_file = None
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)

    def _finish_render_success(self, output_path: Path) -> None:
        self._stop_export_preview_polling()
        elapsed = (
            time.monotonic() - self._export_started_monotonic
            if self._export_started_monotonic > 0
            else 0.0
        )
        elapsed_text = _format_elapsed_seconds(elapsed)
        show_status(self._export_eta_label, render_text("已完成"))
        self._export_progress.setRange(0, 1)
        self._export_progress.setValue(1)
        show_status(self._export_status_label, render_text("导出完成: {output_path}", output_path=output_path))
        self._export_start_button.setEnabled(True)
        self._export_benchmark_button.setEnabled(True)
        if hasattr(self, "_export_clip_button"):
            self._export_clip_button.setEnabled(True)
        self._export_stop_button.setEnabled(False)
        play_completion_sound()
        # PNG 序列 / 透明 MOV 不是可交接到第 6 步混流的成片，完成弹窗只保留
        # 「打开文件夹」；只有 MP4 导出才询问「进入下一步」。
        if self._export_active_output_format != OUTPUT_FORMAT_MP4 or getattr(self, "_export_active_clip", False):
            fluent_choice(
                self,
                render_text("导出完成"),
                (
                    render_text("字幕已成功导出：\n{output_path}\n\n本次导出耗时：{elapsed_text}", output_path=output_path, elapsed_text=elapsed_text)
                ),
                (render_text("打开文件夹"), render_text("关闭")),
                default=1,
                sticky={0: lambda: self._open_export_folder(output_path)},
            )
            return
        choice = fluent_choice(
            self,
            render_text("视频导出完成"),
            (
                render_text("视频已成功导出：\n{output_path}\n\n本次导出耗时：{elapsed_text}\n\n是否自动进入下一步？", output_path=output_path, elapsed_text=elapsed_text)
            ),
            (render_text("打开文件夹"), render_text("进入下一步"), render_text("取消")),
            default=1,
            # 「打开文件夹」保持弹窗不关，方便检查完成片后再决定下一步。
            sticky={0: lambda: self._open_export_folder(output_path)},
        )
        if choice == 1:
            from krok_helper.workflow_host import SubtitleVideoSink

            host = self._workflow_context
            if host is None:
                # 字幕渲染模块被单独拉起来跑，没有下一步可交。
                return
            if not isinstance(host, SubtitleVideoSink):
                # 宿主改了方法名的话，以前这里静默什么也不做。
                logging.getLogger(__name__).warning(
                    "工作台宿主缺少 accept_subtitle_video，成片无法转交下一步"
                )
                return
            handoff = self.subtitle_export_roll_handoff()
            try:
                host.accept_subtitle_video(output_path, **handoff)
            except TypeError:
                # 兼容只实现旧单参契约的外部宿主；此时其 Hi-Res 需手动填时长。
                host.accept_subtitle_video(output_path)

    def subtitle_export_timing(self) -> tuple[int, int]:
        """当前成片的前黑/后黑实际时长（毫秒），供第 6 步 Hi-Res 对齐音频。"""

        plan = self._current_roll_plan()
        if not plan.active:
            return 0, 0
        pre_ms = max(int(plan.pre_ms), 0)
        # 后黑关闭时，字幕尾可能让 total_ms 超过 main_end_ms；那段仍属于主背景，
        # 不能当成后黑音频切片，否则会把主歌尾部误判成片尾声。
        post_ms = (
            max(int(plan.total_ms) - int(plan.main_end_ms), 0)
            if int(plan.post_ms) > 0
            else 0
        )
        return pre_ms, post_ms

    def subtitle_export_roll_handoff(self) -> dict:
        """成片交给 Hi-Res 的 time line + 前后黑原始音频源。"""

        plan = self._current_roll_plan()
        if not plan.active:
            return {
                "pre_roll_ms": 0,
                "post_roll_ms": 0,
                "pre_roll_audio_path": None,
                "post_roll_audio_path": None,
            }
        pre_ms, post_ms = self.subtitle_export_timing()

        def _source(config) -> str | None:
            if not roll_segment_has_audio(config):
                return None
            path = roll_audio_source_path(config)
            if path is None:
                return None
            try:
                return str(path) if Path(path).is_file() else None
            except OSError:
                return None

        return {
            "pre_roll_ms": pre_ms,
            "post_roll_ms": post_ms,
            "pre_roll_audio_path": _source(plan.pre) if plan.has_pre else None,
            "post_roll_audio_path": _source(plan.post) if plan.has_post else None,
        }

    def _open_export_folder(self, output_path: Path) -> None:
        # PNG 序列的 output_path 是文件夹本身，直接打开该文件夹。
        if output_path.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(output_path)))
            return
        # Windows 下用资源管理器直接选中导出文件，其余平台退回打开所在目录。
        if sys.platform == "win32" and output_path.exists():
            subprocess.Popen(["explorer", "/select,", str(output_path)])
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(output_path.parent)))

    def _finish_render_cancelled(self, message: str) -> None:
        self._stop_export_preview_polling()
        show_status(self._export_eta_label, render_text("已停止"))
        # 保留已完成的进度并转入「暂停」黄色态；若仍是忙碌态才重置。
        if self._export_progress.maximum() <= 0:
            self._export_progress.setRange(0, 1)
            self._export_progress.setValue(0)
        self._export_progress.setPaused(True)
        show_status(self._export_status_label, render_text("导出已停止，未完成文件已清理。") if message else render_text("导出已停止。"))
        self._export_start_button.setEnabled(True)
        self._export_benchmark_button.setEnabled(True)
        if hasattr(self, "_export_clip_button"):
            self._export_clip_button.setEnabled(True)
        self._export_stop_button.setEnabled(False)

    def _finish_render_failure(self, message: str) -> None:
        self._stop_export_preview_polling()
        show_status(self._export_eta_label, "")
        if self._export_progress.maximum() <= 0:
            self._export_progress.setRange(0, 1)
            self._export_progress.setValue(0)
        self._export_progress.setError(True)
        show_status(self._export_status_label, render_text("导出失败"))
        self._export_start_button.setEnabled(True)
        self._export_benchmark_button.setEnabled(True)
        if hasattr(self, "_export_clip_button"):
            self._export_clip_button.setEnabled(True)
        self._export_stop_button.setEnabled(False)
        fluent_error(self, render_text("导出失败"), localized_processing_message(message))

    def _clear_render_thread(self) -> None:
        self._render_runtime = None
        self._render_thread = None
        self._render_worker = None
        self._cleanup_export_preview_dir()
        self._refresh_project_title()
        self._sync_preview_window_visibility()
        self._source_watch_runtime.start_pending(0)

    # ------------------------------------------------------------------ embed

    @staticmethod
    def for_embedding(
        parent: Optional[QWidget] = None,
        settings_provider: Optional[Any] = None,
        workflow_context: "SubtitleVideoSink | None" = None,
    ) -> "SubtitleRenderWindow":
        """创建嵌入工作台用的实例。"""
        instance = SubtitleRenderWindow(
            embedded=True,
            settings_provider=settings_provider,
            workflow_context=workflow_context,
            parent=parent,
        )
        return instance

    def flush_unsaved(self) -> bool:
        """Persist the latest dirty snapshot with a bounded forced-exit wait."""
        if not self._project_dirty:
            return True
        self._auto_save_timer.stop()
        self._auto_save_pending = False
        self._wait_for_recovery_worker()
        recovery_path = self._recovery_path()
        payload, _snapshot_id = self._recovery_payload_snapshot()
        errors: list[Exception] = []

        def write_snapshot() -> None:
            try:
                if not save_recovery_project(recovery_path, payload):
                    errors.append(ValueError(render_text("恢复快照未写入")))
            except (OSError, TypeError, ValueError) as exc:
                errors.append(exc)

        thread = threading.Thread(target=write_snapshot, daemon=True)
        thread.start()
        thread.join(AUTO_SAVE_THREAD_WAIT_MS / 1000)
        if thread.is_alive():
            logging.getLogger(__name__).warning(
                "强制退出前写字幕恢复快照超时，保留上一次完整快照"
            )
            return False
        if errors:
            logging.getLogger(__name__).warning(
                "强制退出前写字幕恢复快照失败: %s", errors[0]
            )
            return False
        self._refresh_project_title()
        return True

    def has_pending_crash_recovery(self) -> bool:
        return self._project_recovery_controller.has_pending()

    def check_crash_recovery(self, dialog_parent: Optional[QWidget] = None) -> bool:
        """Prompt for valid and corrupt recovery files; return True if restored."""
        parent = dialog_parent or self
        return self._project_recovery_controller.check(
            parent,
            choose=fluent_choice,
            show_error=fluent_error,
            restore=self._restore_recovery_candidate,
            discard_backup_root=self._backup_root(),
        )

    @_suspend_source_reload
    def _restore_recovery_candidate(self, candidate: RecoveryCandidate) -> bool:
        # 读取前捕获代际：读期间完成的其它工程动作会让本次恢复过期。
        attempt_generation = self._project_generation
        scope, created = self._begin_io_scope("recovery-restore")
        try:
            try:
                loaded = self._run_project_io(
                    lambda: self._project_controller.open_recovery(candidate),
                    label=render_text("读取恢复文件"),
                )
                prepared = self._prepare_project_data(loaded.data, attempt_generation)
            except _ProjectAssemblySuperseded:
                return False
            except (OSError, ValueError) as exc:
                fluent_error(
                    self,
                    render_text("恢复字幕项目失败"),
                    render_text("无法读取恢复文件：\n{path}\n\n{exc}", path=candidate.path, exc=exc),
                )
                return False
            except ProjectTaskCanceled:
                return False
            if attempt_generation != self._project_generation:
                InfoBar.info(
                    title=render_text("已忽略过期的恢复"),
                    content=render_text("恢复期间已切换到其他工程，本次恢复已丢弃。"),
                    parent=self,
                    position=InfoBarPosition.BOTTOM_RIGHT,
                    duration=4000,
                )
                return False
            return self._schedule_recovery_assembly(
                candidate, loaded, attempt_generation, prepared
            )
        finally:
            self._end_io_scope(scope, created)

    def _schedule_recovery_assembly(
        self, candidate: RecoveryCandidate, loaded, recovered_from_generation: int,
        prepared: _PreparedProject,
    ) -> bool:
        data = loaded.data
        missing_resources = loaded.missing_resources
        # 装配延后到恢复对话框的嵌套事件循环退出之后（QTimer.singleShot(0)
        # 落回主循环再执行）。本方法作为 restore 回调运行在 fluent_choice 的
        # 嵌套循环里：就地同步装配（含 .sug 解析与 ffprobe 的十几秒级等待）
        # 会与该循环就地处理的排队事件（自动保存、文件 watcher、SUG 侧恢复
        # 弹窗等）重入，是「点确定后未响应」的接线雷区（2026-10 定位）。
        # 延迟装配中的解析和媒体探测统一在后台执行。
        # 等待段泵事件允许用户输入：期间再开新工程/丢弃改动会推进代际，
        # 过期装配按代际放弃，避免旧数据覆盖新会话。
        assembly_generation = recovered_from_generation

        def apply_loaded_recovery() -> None:
            if self._project_generation != assembly_generation:
                return
            self._clear_project_deferred_loads(finish_progress=False)
            self._begin_project_generation()
            attempt_generation = self._project_generation
            scope, created = self._begin_io_scope("recovery-assembly")
            token = self._start_project_load_progress(
                render_text("正在恢复字幕项目"), render_text("套用工程设置")
            )
            try:
                self._clear_loaded_media()
                if (
                    self._apply_project_data(
                        prepared, generation=attempt_generation, token=token
                    )
                    is False
                ):
                    return
                if attempt_generation != self._project_generation:
                    return
                self._pump_load_events()
                self._project_session.adopt_project_identity(
                    path=loaded.source_project_path,
                    disk_revision=loaded.source_disk_revision,
                    missing_resources=missing_resources,
                    source_data=data,
                    source_snapshot=self._project_document.preserved_project_data,
                )
                self._set_project_dirty(True)
                self._on_project_load_progress(token, 100, render_text("工程加载完成"))
                if missing_resources:
                    fluent_warning(
                        self,
                        render_text("项目已恢复，但部分素材未找到"),
                        render_text("以下素材路径无效，已跳过加载：\n\n")
                        + "\n".join(
                            f"• {label}：{path}" for label, path in missing_resources
                        ),
                        copyable=True,
                    )
                self._report_missing_project_fonts()
                InfoBar.success(
                    title=render_text("字幕项目已恢复"),
                    content=render_text("恢复内容尚未写入正式项目，请及时保存。"),
                    parent=self,
                    position=InfoBarPosition.BOTTOM_RIGHT,
                    duration=5000,
                )
            except ProjectTaskCanceled:
                # 装配已推进代际并清空旧媒体：按「空工程」收口，别留下半截
                # 状态继续顶着旧工程的路径与磁盘版本。
                if self._project_generation == attempt_generation:
                    self._abort_project_open(
                        candidate.path,
                        title=render_text("已取消恢复项目"),
                        content=render_text("已停止恢复，当前项目已清空。"),
                    )
            finally:
                self._end_io_scope(scope, created)
                if not self._project_deferred_loads:
                    self._clear_project_load_progress(token)

        QTimer.singleShot(0, apply_loaded_recovery)
        return True

        QTimer.singleShot(0, apply_loaded_recovery)
        return True

    @staticmethod
    def _recovery_root() -> Path:
        return get_settings_path().parent / "subtitle_render_recovery"

    @staticmethod
    def _backup_root() -> Path:
        return get_settings_path().parent / "subtitle_render_backups"

    def _recovery_path(self) -> Path:
        return self._recovery_policy.path_for(self._project_path)

    def _cleanup_recovery_file(self, path: Optional[Path] = None) -> None:
        target = path or self._recovery_path()
        self._recovery_policy.invalidate(target)
