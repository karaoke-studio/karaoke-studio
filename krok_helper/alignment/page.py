"""波形对齐页（工作流第 2 步「音视频处理 → 波形对齐」）的全部界面与流程。

页面是独立对象：自己建界面、自己持有三个后台任务和预览进程，与外壳的往来
只经构造时注入的 ``host``。它需要外壳提供什么，全写在下面的 :class:`AlignmentHost`
里 —— 那是一份真接口，不是"现状清单"，接口之外的东西页面拿不到。

边界由三条测试钉住：
* ``tests/test_alignment_page_boundary.py`` —— 除 ``_host`` 外什么都不摸，且能用
  假 host 独立构造；
* ``tests/test_host_call_sites.py`` —— 每一处 ``self._host.xxx(...)`` 的调用形状都
  对得上契约（漏参数不会等到点下按钮才发现）；
* ``tests/test_page_state_initialized.py`` —— 会读的属性构造完就得在（初始化留在
  外壳、读写在页面，这种分家过一次）。
"""

from __future__ import annotations

import math
import subprocess
import time
from pathlib import Path
from typing import Callable, Protocol, runtime_checkable

from PyQt6.QtCore import QEvent, QTimer, Qt, pyqtSlot as Slot
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    DoubleSpinBox as QDoubleSpinBox,
    BodyLabel,
    CheckBox as QCheckBox,
    ComboBox,
    FluentIcon as FIF,
    PlainTextEdit as QPlainTextEdit,
    RadioButton as QRadioButton,
    Slider as QSlider,
    StrongBodyLabel,
    ToolButton,
    TransparentToolButton,
)

from krok_helper.ui_motion import (
    ActionButton as QPushButton,
    PrimaryActionButton as PrimaryPushButton,
    RevealSection,
    SegmentButton,
    SegmentGroup,
    TaskProgressBar,
    TaskStatusLabel,
)
from krok_helper.alignment.text import bind_text, text as _t
from krok_helper.localization import add_choice, localized_processing_message, refresh_bound_text
from krok_helper.qfluent_compat import show_fluent_error, show_fluent_info, vertical_scroll_area
from krok_helper.project_folder import current_project_folder
from krok_helper.alignment import export_naming
from krok_helper.alignment.drop_card import AlignmentDropCard
from krok_helper.alignment.handoff_dialog import AlignmentHandoffDialog
from krok_helper.alignment.loudness_card import (
    MEASURE_FAILED,
    MEASURE_READY,
    MEASURE_RUNNING,
    LoudnessCard,
)
from krok_helper.alignment.waveform_view import WaveformView
from krok_helper.audio_alignment import (
    DEFAULT_ALIGNED_AUDIO_NAME_TEMPLATE,
    DEFAULT_ALIGNED_VIDEO_NAME_TEMPLATE,
    ENCODE_MODE_HARDWARE,
    ENCODE_MODE_SOFTWARE,
    HW_ENCODER_AUTO,
    LEAD_FILL_BLACK,
    LEAD_FILL_FREEZE,
    LEAD_FILL_WHITE,
    OUTPUT_FRAME_RATES,
    OUTPUT_RESOLUTIONS,
    OUTPUT_SOURCE,
    PAD_COLOR_BLACK,
    VIDEO_FORMAT_LABELS,
    VIDEO_QUALITY_AUTO,
    AlignedVideoOutput,
    AlignmentPreviewProcess,
    AutoAlignResult,
    WaveformData,
    build_alignment_preview_command,
    estimate_waveform_alignment,
    export_aligned_audio,
    export_aligned_video,
    extract_waveform,
    format_offset,
    target_video_codec,
)
from krok_helper.audio_loudness import LoudnessStats, measure_loudness
from krok_helper.background import BackgroundTask
from krok_helper.errors import ProcessingError
from krok_helper.ffmpeg import _build_subprocess_kwargs, find_tool, terminate_process
from krok_helper.media_formats import (
    ALIGN_AUDIO_EXTENSIONS,
    VIDEO_EXTENSIONS,
    format_media_duration,
)
from krok_helper.settings import (
    ALIGN_OUTPUT_DIR_CUSTOM,
    ALIGN_OUTPUT_DIR_SOURCE_VIDEO,
    ALIGN_TARGET_AUDIO,
    ALIGN_TARGET_VIDEO,
    save_app_settings,
)
from krok_helper.theme_workbench import detach_fluent_qss
from krok_helper.ui_kit import CardWidget, build_app_ui_font, foreground_icon, workbench_ui_fonts
from krok_helper.windows import open_in_explorer
from krok_helper.workflow import WORKFLOW_WAVEFORM_ALIGN

# 作品文件夹记录「本作品手动选过的输出目录」时用的键。
ALIGNMENT_OUTPUT_KEY = "alignment"

__all__ = ["AlignmentHost", "AlignmentPage"]


def _bind_status(label: QLabel, source: str, role: str | None = None, **values) -> None:
    bind_text(label, source, **values)
    if isinstance(label, TaskStatusLabel):
        label.set_role(role)


def _format_fps(fps: float) -> str:
    return f"{fps:.3f}".rstrip("0").rstrip(".")


def format_alignment_output_spec(source: WaveformData | None, output: AlignedVideoOutput) -> str:
    """导出卡上的「1280×720 · 29.97 fps → 1920×1080 · 60 fps · H.264」。

    源规格未知（还没生成波形、素材没有视频流）时返回空串，导出卡不显示这一行。
    输出与源完全一致时只写一份规格。
    """
    if source is None or not source.video_width or not source.video_height:
        return ""
    source_size = f"{source.video_width}×{source.video_height}"
    source_fps = _format_fps(source.video_fps) if source.video_fps else ""
    canvas = output.canvas_size
    target_size = f"{canvas[0]}×{canvas[1]}" if canvas is not None else source_size
    target_fps = output.frame_rate if output.frame_rate != OUTPUT_SOURCE else source_fps
    codec_label = VIDEO_FORMAT_LABELS[target_video_codec(source.video_codec, output.video_format)]

    def spec(size: str, fps: str) -> str:
        return f"{size} · {fps} fps" if fps else size

    before = spec(source_size, source_fps)
    after = spec(target_size, target_fps)
    parts = [after] if after == before else [f"{before} → {after}"]
    parts.append(codec_label)
    return " · ".join(parts)


@runtime_checkable
class AlignmentHost(Protocol):
    """波形对齐页需要外壳提供的全部能力。五个页面里最后一份宿主契约。"""

    #: 应用配置对象。
    settings: object

    #: 当前在哪一步 —— 快捷键只在本页前台时才该响应。
    active_module: str

    def track_background_task(self, task: BackgroundTask) -> BackgroundTask:
        """登记后台任务，让外壳在关窗/强退时统一收尾。"""
        ...

    def resolve_ffmpeg_dir(self) -> Path | None: ...

    def build_media_info(self, path: Path | None, label: str) -> str:
        """素材信息文案（带时长/分辨率），Hi-Res 页也在用，所以留在外壳。

        清空素材后这里会拿到 ``None``，返回「时长未知」而不是炸。
        """
        ...

    def set_panel_enabled(self, panel, enabled: bool) -> None:
        """忙碌时把整块面板禁用。"""
        ...

    def focused_widget_is_text_input(self) -> bool:
        """焦点在输入框里就别抢按键。"""
        ...

    def notify_handoff(self, title: str, content: str) -> None: ...

    def open_settings_window(self, context: str) -> None: ...

    def set_on_vocal_path(self, path: Path) -> None:
        """把原唱交给第 6 步 Hi-Res 混流。"""
        ...

    def when_subtitle_ready(self, action: Callable[[], None]) -> None:
        ...

    def set_subtitle_background_video(self, path: Path) -> bool:
        """把视频交给第 5 步字幕渲染当背景素材；返回是否真的放进去了。

        必须走外壳：字幕渲染页挂在工作台上，对齐页手里没有它。
        """
        ...


class AlignmentPage(QWidget):
    """波形对齐页 —— 独立控件，与外壳的往来只经 :class:`AlignmentHost`。"""

    def __init__(
        self, *, host: AlignmentHost, parent: QWidget | None = None, defer_layout: bool = False,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._init_alignment_state()
        if not defer_layout:
            for _ in self.prepare_layout():
                pass

    def prepare_layout(self):
        """Keep the page private until all controls and bindings are ready."""
        yield from self._build_ui()
        self._bind_alignment_shortcuts()

    # ── 外壳会调的公开入口 ────────────────────────────────────────

    def load_settings(self) -> None:
        self._load_alignment_settings()

    def retranslate_ui(self) -> None:
        refresh_bound_text(self)
        self.align_video_zone.detail_label.refresh_text()
        self.align_audio_zone.detail_label.refresh_text()
        self._refresh_alignment_material_inputs()
        self._refresh_alignment_export_panels()
        self._refresh_align_trim_status(self.waveform_view.trim_end_seconds)
        self._refresh_toolbar_direction()
        self.waveform_view.invalidate_layer()

    def collect_settings(self) -> None:
        """把本页的设置全部写进 settings 对象（不落盘）。

        命名模板和界面上那几个开关原先要外壳分两次调（``collect`` +
        ``update_preferences_from_ui``），现在归成一个入口。
        """
        self._collect_alignment_settings()
        self._update_alignment_preferences_from_ui()

    def sync_shortcut_scope(self, active: bool) -> None:
        """只有本页在前台时那三个快捷键才该响应。"""
        for name in ("shortcut_space", "shortcut_auto", "shortcut_drag_mode"):
            shortcut = getattr(self, name, None)
            if shortcut is not None:
                shortcut.setEnabled(active)

    def running_tasks(self) -> list[BackgroundTask]:
        tasks = (self.align_analysis_task, self.align_auto_task, self.align_export_task, self.align_loudness_task)
        return [t for t in tasks if t is not None and t.isRunning()]

    def preview_active(self) -> bool:
        return self.align_preview_process is not None and self.align_preview_process.is_running()

    def is_busy(self) -> bool:
        return bool(self.running_tasks())

    def update_blocking_labels(self) -> list[str]:
        candidates = (
            (self.align_analysis_task, "波形对齐－音频分析中"),
            (self.align_auto_task, "波形对齐－自动对齐中"),
            (self.align_export_task, "波形对齐－导出处理中"),
            (self.align_loudness_task, "波形对齐－响度测量中"),
        )
        return [_t(label) for task, label in candidates if task is not None and task.isRunning()]

    def _register_task(self, slot: str, task: BackgroundTask) -> BackgroundTask:
        """把任务放进本页的槽位，并登记到外壳去统一收尾。

        三个槽位归页面自己（对象化之前是外壳按属性名代管的），所以清槽也在这边。
        清之前认一下身份：旧任务的 finished 晚到时不能把新任务的槽位抹掉。
        """
        setattr(self, slot, task)
        task.finished.connect(lambda slot=slot, task=task: self._forget_task(slot, task))
        return self._host.track_background_task(task)

    def _forget_task(self, slot: str, task: BackgroundTask) -> None:
        if getattr(self, slot, None) is task:
            setattr(self, slot, None)

    def refresh_media_info(self) -> None:
        self._refresh_media_info_labels()

    def trigger_export(self) -> None:
        """走一次导出（Ctrl+S 用）。

        跟 :meth:`stop_preview` 同一笔账：外壳原先直接调自己身上的
        ``_start_aligned_export``，方法跟着页面搬走之后，在对齐页按 Ctrl+S 就是
        AttributeError。导出本身的前置检查在 ``_start_aligned_export`` 里。
        """
        self._start_aligned_export()

    def stop_preview(self) -> None:
        """停掉正在播放的对齐预览（离开本页、关窗、强退更新前都要叫一次）。

        外壳原先是直接调 ``self._stop_alignment_preview()`` 的 —— 那是它自己身上
        的方法，跟着页面搬走之后就成了空调用，预览会在切页之后继续响。
        """
        self._stop_alignment_preview(log_message=False)

    def rerender_after_theme_change(self) -> None:
        self.align_status_label.set_role(self.align_status_label.role)
        self._refresh_alignment_material_inputs()
        self._apply_alignment_mode_styles()
        self._refresh_alignment_export_panels()
        head_mode = getattr(self, "_head_mode_current", None)
        if head_mode is not None:
            self._update_head_mode_buttons(head_mode)

    # ── 设置对话框要的那一小段（原先它直接改本页属性）───────────

    def name_templates(self) -> tuple[str, str]:
        return self.align_video_name_template_value, self.align_audio_name_template_value

    def set_name_templates(self, video_template: str, audio_template: str) -> None:
        self.align_video_name_template_value = video_template
        self.align_audio_name_template_value = audio_template

    def output_dir_settings(self) -> tuple[str, str]:
        return self.align_output_dir_mode_value, self.align_output_custom_dir_text

    def video_encoding_settings(self) -> tuple[str, int, str, str]:
        return (
            self.align_video_format_value,
            self.align_video_quality_value,
            self.align_pad_color_value,
            self.align_hardware_encoder_value,
        )

    def set_video_encoding_settings(
        self, video_format: str, quality: int, pad_color: str, hardware_encoder: str = HW_ENCODER_AUTO,
    ) -> None:
        normalized = AlignedVideoOutput(
            video_format=video_format, quality=quality, pad_color=pad_color, hardware_encoder=hardware_encoder,
        )
        self.align_video_format_value = normalized.video_format
        self.align_video_quality_value = normalized.quality
        self.align_pad_color_value = normalized.pad_color
        self.align_hardware_encoder_value = normalized.hardware_encoder
        self._refresh_alignment_export_panels()

    def current_video_path(self):
        zone = getattr(self, "align_video_zone", None)
        return getattr(zone, "path", None)

    def build_settings_fragment(self, parent=None) -> QWidget:
        """全局设置「波形对齐」页里那两块面板 —— 界面归提供设置的这一页。"""
        from krok_helper.alignment.settings_fragment import AlignmentSettingsFragment

        return AlignmentSettingsFragment(self, parent=parent)

    def validate_name_template(self, template: str, label: str, *, allowed_fields, extensions) -> str:
        return self._validate_alignment_name_template(
            template, label, allowed_fields=allowed_fields, extensions=extensions
        )

    def eventFilter(self, watched, event):  # noqa: N802
        """将波形区的滚动和原生捏合手势路由到画布。

        过滤器是本页装在自己的滚动区上的，接收端也必须在本页 —— 留在外壳的话
        滚轮缩放会静默失效（歌词页的浮动按钮就栽过这一次）。
        """
        if watched is getattr(self, "align_scroll_viewport", None) and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self._refresh_toolbar_direction()
        if watched is getattr(self, "align_export_card", None) and event.type() in (
            QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.LayoutRequest,
        ):
            self._refresh_export_layout()
        if watched in getattr(self, "_align_control_bodies", ()) and event.type() in (
            QEvent.Type.Show, QEvent.Type.LayoutRequest,
        ):
            self._sync_align_control_body_height()
        if event.type() in (QEvent.Type.Wheel, QEvent.Type.NativeGesture) and self._should_route_alignment_wheel(watched, event):
            if event.type() == QEvent.Type.Wheel:
                self.waveform_view.wheelEvent(event)
            else:
                self.waveform_view.handle_native_gesture(event)
            if event.isAccepted():
                return True
            return False
        return super().eventFilter(watched, event)

    def _sync_align_control_body_height(self) -> None:
        """三种正文（占位 / 对齐视频选项 / 原唱偏移）等高，切换对齐目标时卡片不跳动。

        高度不能只在构建时量一次：样式套上、字体或界面语言变化后控件会变高，
        固定的旧值会把最后一行（「音轨」复选框）的下边切掉。正文的布局在
        子控件尺寸变化时会发 LayoutRequest，这里随之重算。
        """
        height = max(widget.sizeHint().height() for widget in self._align_control_bodies)
        for widget in self._align_control_bodies:
            if widget.minimumHeight() != height or widget.maximumHeight() != height:
                widget.setFixedHeight(height)

    def _refresh_toolbar_direction(self) -> None:
        if hasattr(self, "align_toolbar_layout"):
            self._fit_row(self.align_toolbar_layout, self.align_scroll_area.viewport().width())

    @staticmethod
    def _fit_row(layout: QHBoxLayout, width: int) -> None:
        margins = layout.contentsMargins()
        needed = sum(layout.itemAt(i).minimumSize().width() for i in range(layout.count()))
        needed += margins.left() + margins.right() + (layout.count() - 1) * layout.spacing()
        direction = (QHBoxLayout.Direction.TopToBottom if width < needed
                     else QHBoxLayout.Direction.LeftToRight)
        if layout.direction() != direction:
            layout.setDirection(direction)

    def _refresh_export_layout(self) -> None:
        """优先让时长和操作并排，窄窗口或长译文下将操作移到下一行。"""
        layout = self.align_export_card.layout()
        self._fit_row(self._export_actions, layout.contentsRect().width())
        self._fit_row(layout, self.align_export_card.contentsRect().width())

    _ZOOM_SLIDER_MIN = 1
    _ZOOM_SLIDER_MAX = 800
    _ZOOM_MIN_PPS = 0.5
    _ZOOM_MAX_PPS = 1200.0

    def _slider_to_pps(self, slider_val: int) -> float:
        """Map slider [1, 800] to pixels_per_second [0.5, 1200] on a log scale.
        Each equal slider step produces an equal ratio change, so zoom feels
        natural across the whole range."""
        t = (slider_val - self._ZOOM_SLIDER_MIN) / (self._ZOOM_SLIDER_MAX - self._ZOOM_SLIDER_MIN)
        return self._ZOOM_MIN_PPS * ((self._ZOOM_MAX_PPS / self._ZOOM_MIN_PPS) ** t)

    def _pps_to_slider(self, pps: float) -> int:
        pps = max(self._ZOOM_MIN_PPS, min(self._ZOOM_MAX_PPS, pps))
        if pps <= self._ZOOM_MIN_PPS:
            return self._ZOOM_SLIDER_MIN
        t = math.log(pps / self._ZOOM_MIN_PPS) / math.log(self._ZOOM_MAX_PPS / self._ZOOM_MIN_PPS)
        return self._ZOOM_SLIDER_MIN + int(round(t * (self._ZOOM_SLIDER_MAX - self._ZOOM_SLIDER_MIN)))

    def _update_head_mode_buttons(self, selected_key: str | None) -> None:
        self._head_mode_current = selected_key  # 主题切换时由 _on_theme_changed 用到
        from krok_helper.theme_workbench import palette as _wb_pal
        p = _wb_pal()
        # 选中：品牌色实心；未选中：壳色 + 边框；禁用：壳色 + 灰文字
        # 浅深主题区别只在背景/边框/常规文字；强调红色一致。
        button_map = {
            "crop": getattr(self, "align_head_btn_crop", None),
            "black": getattr(self, "align_head_btn_black", None),
            "white": getattr(self, "align_head_btn_white", None),
            "freeze": getattr(self, "align_head_btn_freeze", None),
        }
        selected_style = (
            "QPushButton {"
            f" background: {p.accent_primary};"
            f" color: {p.on_accent};"
            " border: none;"
            " border-radius: 6px;"
            " padding: 6px 12px;"
            "}"
        )
        unselected_style = (
            "QPushButton {"
            f" background: {p.input_bg};"
            f" color: {p.text_primary};"
            f" border: 1px solid {p.input_border};"
            " border-radius: 6px;"
            " padding: 6px 12px;"
            "}"
            "QPushButton:hover {"
            f" background: {p.accent_subtle_bg};"
            f" border: 1px solid {p.accent_primary};"
            f" color: {p.accent_primary};"
            "}"
        )
        disabled_style = (
            "QPushButton {"
            f" background: {p.input_bg};"
            f" color: {p.text_disabled};"
            f" border: 1px solid {p.input_border};"
            " border-radius: 6px;"
            " padding: 6px 12px;"
            "}"
        )
        for key, button in button_map.items():
            if button is None:
                continue
            if not button.isEnabled():
                button.setStyleSheet(disabled_style)
                button.setFont(build_app_ui_font(point_size=10.5, bold=False))
            else:
                is_selected = bool(selected_key and key == selected_key)
                button.setStyleSheet(selected_style if is_selected else unselected_style)
                button.setFont(build_app_ui_font(point_size=10.5, bold=is_selected))

    def _init_alignment_state(self) -> None:
        """波形对齐页的全部实例状态。

        单独一个方法，是为了让「外壳」和「对齐页」的边界看得见：这些属性
        将来要跟着页面一起搬进 ``krok_helper.alignment``，届时这里改成调
        页面对象的同名入口即可，``__init__`` 不必再跟着动。
        """
        #: 对齐预览的轮询定时器 —— 只服务本页，以前建在外壳 __init__ 里。
        self.preview_timer = QTimer(self)
        self.preview_timer.setInterval(300)
        self.preview_timer.timeout.connect(self._poll_alignment_preview)
        self.align_analysis_task: BackgroundTask | None = None
        self.align_auto_task: BackgroundTask | None = None
        self.align_export_task: BackgroundTask | None = None
        self.align_loudness_task: BackgroundTask | None = None
        self._align_loudness_request: tuple[Path, Path] | None = None
        #: 响度测量结果按（路径 → (mtime_ns, size), 结果）缓存：换回同一素材不必重测。
        self._align_loudness_cache: dict[Path, tuple[tuple[int, int], LoudnessStats]] = {}
        #: 调响度时正在试听就重启预览；拖滑块会连发，合并成一次。
        self._align_loudness_preview_timer = QTimer(self)
        self._align_loudness_preview_timer.setSingleShot(True)
        self._align_loudness_preview_timer.setInterval(250)
        self._align_loudness_preview_timer.timeout.connect(lambda: self._restart_preview_after_loudness_change())
        self.align_preview_process = None
        self.align_preview_started_at = 0.0
        self.align_preview_start_seconds = 0.0
        #: 播放头被程序改动时先别重启预览 —— 自动对齐落定那一下会连改好几次偏移。
        #: 这一项当初漏在外壳的 __init__ 里没跟着搬（读写它的代码都在本页），
        #: 于是自动对齐一跑完就 AttributeError。
        self._suppress_preview_seek_restart = False
        self._align_export_cancel_requested = False
        self._align_export_process: subprocess.Popen | None = None
        self._align_export_expected_outputs: list[Path] = []
        self._align_export_completed_outputs: list[Path] = []
        self._align_export_handoff_context: tuple[bool, Path, Path, str] | None = None
        self._alignment_handoff_dialog: AlignmentHandoffDialog | None = None
        self._alignment_handoff_payload: tuple[bool, Path, Path | None, Path | None] | None = None
        self.align_video_name_template_value = DEFAULT_ALIGNED_VIDEO_NAME_TEMPLATE
        self.align_audio_name_template_value = DEFAULT_ALIGNED_AUDIO_NAME_TEMPLATE
        self.align_output_dir_mode_value = ALIGN_OUTPUT_DIR_SOURCE_VIDEO
        self.align_output_custom_dir_text = ""
        #: 编码细节归「波形对齐设置」对话框；侧栏只放分辨率与帧率两个下拉框。
        self.align_video_format_value = OUTPUT_SOURCE
        self.align_video_quality_value = VIDEO_QUALITY_AUTO
        self.align_pad_color_value = PAD_COLOR_BLACK
        self.align_hardware_encoder_value = HW_ENCODER_AUTO
        self._align_lead_fill_selection = LEAD_FILL_BLACK
        self._align_encode_selection = (
            self._host.settings.align_encode_mode
            if self._host.settings.align_encode_mode in {ENCODE_MODE_SOFTWARE, ENCODE_MODE_HARDWARE}
            else ENCODE_MODE_SOFTWARE
        )
        #: 正在把设置灌进控件 —— 期间控件变化不该回写，否则会把偏好覆盖成中间态。
        #: 以前读的是外壳的 ``_loading_settings_into_ui``，那是整机加载的旗，
        #: 本页只关心自己恢复设置的那一小段。
        #:
        #: **一开始就是 True**：``_build_ui`` 里 ``setChecked`` 会触发
        #: ``_on_alignment_target_changed`` → ``_persist_alignment_preferences``，
        #: 那时 :meth:`load_settings` 还没跑过，页面上全是默认值，一存就把用户
        #: 上次的导出目录/编码方式原样冲掉（外壳的 ``_build_ui`` 在
        #: ``_load_settings_into_ui`` 之前）。加载过一次才允许回写。
        self._restoring_alignment_settings = True
        self.align_control_panel: QWidget | None = None
        self.align_open_output_button: QPushButton | None = None
        self.align_clear_button: QPushButton | None = None
        self.align_jump_to_end_button: QPushButton | None = None
        self.align_reset_view_button: QPushButton | None = None

    def _bind_alignment_shortcuts(self) -> None:
        """波形对齐页独有的快捷键。

        启用/禁用由 :meth:`_sync_workflow_shortcut_scope` 按当前模块统一切换 ——
        快捷键挂在主窗口上是全局的，不按模块关掉的话，在别的页面按空格会误触
        对齐页的播放。
        """
        self.shortcut_space = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        self.shortcut_space.activated.connect(self._handle_align_space_shortcut)
        self.shortcut_auto = QShortcut(QKeySequence("Ctrl+D"), self)
        self.shortcut_auto.activated.connect(self._handle_align_auto_shortcut)
        self.shortcut_drag_mode = QShortcut(QKeySequence("Alt+V"), self)
        self.shortcut_drag_mode.activated.connect(self._handle_align_drag_mode_shortcut)

    def _handle_align_space_shortcut(self) -> None:
        if self._host.active_module != WORKFLOW_WAVEFORM_ALIGN or self._host.focused_widget_is_text_input():
            return
        if self.align_preview_process is not None and self.align_preview_process.is_running():
            self._stop_alignment_preview()
            return
        if self.waveform_view.video_waveform is not None and self.waveform_view.audio_waveform is not None:
            self._start_alignment_preview()
        else:
            self._start_alignment_analysis()

    def _handle_align_auto_shortcut(self) -> None:
        if self._host.active_module != WORKFLOW_WAVEFORM_ALIGN or self._host.focused_widget_is_text_input():
            return
        self._auto_align_waveforms()

    def _handle_align_drag_mode_shortcut(self) -> None:
        if self._host.active_module != WORKFLOW_WAVEFORM_ALIGN or self._host.focused_widget_is_text_input():
            return
        if self.align_drag_pan_radio.isChecked():
            self.align_drag_offset_radio.setChecked(True)
        else:
            self.align_drag_pan_radio.setChecked(True)
        if hasattr(self, "align_drag_mode_button"):
            is_pan = self.align_drag_pan_radio.isChecked()
            bind_text(self.align_drag_mode_button, "当前：平移视图，Alt+V 切换为移动偏移" if is_pan
                      else "当前：移动偏移，Alt+V 切换为平移视图", setter="setToolTip")

    def _should_route_alignment_wheel(self, watched, event) -> bool:
        if not hasattr(self, "waveform_view"):
            return False
        waveform_view = self.waveform_view
        if not waveform_view.isVisible() or not waveform_view.isEnabled():
            return False
        if waveform_view.video_waveform is None or waveform_view.audio_waveform is None:
            return False
        watched_widgets = (
            waveform_view,
            getattr(self, "align_waveform_stage", None),
            getattr(self, "align_scroll_area", None),
            getattr(self, "align_scroll_viewport", None),
        )
        if not any(watched is widget for widget in watched_widgets if widget is not None):
            return False
        if waveform_view.owns_navigation_sequence(event.type()):
            return True
        if hasattr(event, "globalPosition"):
            global_pos = event.globalPosition().toPoint()
        else:
            local_pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            global_pos = watched.mapToGlobal(local_pos)
        return waveform_view.rect().contains(waveform_view.mapFromGlobal(global_pos))

    def _sync_alignment_zoom_slider(self) -> None:
        if hasattr(self, "align_zoom_slider"):
            self.align_zoom_slider.blockSignals(True)
            self.align_zoom_slider.setValue(self._pps_to_slider(self.waveform_view.pixels_per_second))
            self.align_zoom_slider.blockSignals(False)

    def _build_ui(self):
        from PyQt6.QtCore import QSize

        class AlignmentExportProxyButton(PrimaryPushButton):
            def __init__(self, owner: "KrokHelperQtApp") -> None:
                super().__init__(owner)
                self._owner = owner
                self.hide()

            def setEnabled(self, enabled: bool) -> None:
                super().setEnabled(enabled)
                self._owner._sync_alignment_export_buttons()

        scroll = vertical_scroll_area(self)
        self.align_scroll_area = scroll
        scroll.installEventFilter(self)

        content = QWidget(scroll.viewport())
        # Both layouts grow downwards. Resizing the sidebar should not invalidate
        # the unchanged waveform at the top left on every animation frame.
        content.setAttribute(Qt.WidgetAttribute.WA_StaticContents)
        shell = QVBoxLayout(content)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(14)

        self.waveform_view = WaveformView()
        self.waveform_view.playheadChanged.connect(self._handle_playhead_changed)
        self.waveform_view.offsetChanged.connect(self._handle_waveform_offset_changed)
        self.waveform_view.trimChanged.connect(self._refresh_align_trim_status)
        self._last_fill_mode = None
        self._pending_offset_finalized_seconds = 0.0
        self._offset_finalize_timer = QTimer(self)
        self._offset_finalize_timer.setSingleShot(True)
        self._offset_finalize_timer.setInterval(50)
        self._offset_finalize_timer.timeout.connect(
            lambda: self._on_offset_finalized(self._pending_offset_finalized_seconds)
        )
        self.waveform_view.offsetChanged.connect(
            lambda seconds: (
                setattr(self, "_pending_offset_finalized_seconds", float(seconds)),
                self._offset_finalize_timer.start(),
            )
        )
        self._align_volume_refresh_timer = QTimer(self)
        self._align_volume_refresh_timer.setSingleShot(True)
        self._align_volume_refresh_timer.setInterval(120)
        self._align_volume_refresh_timer.timeout.connect(self._apply_alignment_preview_volume)
        self.waveform_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.waveform_view.zoomChanged.connect(self._sync_alignment_zoom_slider)
        # A 24px ruler and two 128px tracks. Extra height belongs to the log.
        self.waveform_view.setFixedHeight(280)
        self.wave_view = self.waveform_view

        self.align_export_button = AlignmentExportProxyButton(self)
        self.align_export_button.clicked.connect(self._start_aligned_export)
        self.align_export_button.setEnabled(False)

        self._align_nudge_step = 0.01

        self.align_video_zone = AlignmentDropCard(
            media_label="字幕视频",
            title="选择字幕视频",
            hint="支持 mkv / mp4 / mov / avi",
            extensions=VIDEO_EXTENSIONS,
            icon=FIF.VIDEO,
            theme="red",
        )
        self.align_video_zone.browseRequested.connect(self._choose_align_video)
        self.align_video_zone.pathChanged.connect(self.set_align_video_path)
        self.align_video_zone.durationTextChanged.connect(self._on_align_duration_text_changed)
        self.align_video_info_label = self.align_video_zone.detail_label

        self.align_audio_zone = AlignmentDropCard(
            media_label="原唱音源",
            title="选择原唱音频",
            hint="支持 flac / wav / mp3 / m4a / aac / ape / alac / mkv / mp4",
            extensions=ALIGN_AUDIO_EXTENSIONS,
            icon=FIF.MUSIC,
            theme="blue",
        )
        self.align_audio_zone.browseRequested.connect(self._choose_align_audio)
        self.align_audio_zone.pathChanged.connect(self.set_align_audio_path)
        self.align_audio_zone.durationTextChanged.connect(self._on_align_duration_text_changed)
        self.align_audio_info_label = self.align_audio_zone.detail_label

        def clear_align_video_only() -> None:
            self.align_video_zone.clear_path()
            self._invalidate_alignment_waveforms()

        def clear_align_audio_only() -> None:
            self.align_audio_zone.clear_path()
            self._invalidate_alignment_waveforms()

        self.align_video_zone.removeRequested.connect(clear_align_video_only)
        self.align_audio_zone.removeRequested.connect(clear_align_audio_only)

        clear_button = bind_text(QPushButton(), "清空")
        clear_button.clicked.connect(self._clear_alignment_inputs)
        clear_button.setMinimumHeight(36)
        clear_button.setMinimumWidth(84)
        clear_button_policy = clear_button.sizePolicy()
        clear_button_policy.setRetainSizeWhenHidden(True)
        clear_button.setSizePolicy(clear_button_policy)

        self.align_stop_export_button = bind_text(QPushButton(), "停止导出")
        self.align_stop_export_button.setIcon(foreground_icon(FIF.CLOSE.icon()))
        self.align_stop_export_button.clicked.connect(self._stop_alignment_export)
        self.align_stop_export_button.setEnabled(False)
        self.align_stop_export_button.setMinimumHeight(36)

        open_output_button = bind_text(QPushButton(), "打开输出目录")
        open_output_button.setIcon(foreground_icon(FIF.FOLDER.icon()))
        open_output_button.clicked.connect(self._open_align_output_dir)
        open_output_button.setMinimumHeight(36)

        self.align_open_output_button = open_output_button
        self.align_clear_button = clear_button

        self.align_material_card = CardWidget(radius=10, padding=(16, 14, 16, 14), spacing=12)
        material_layout = self.align_material_card.createVBoxLayout()
        material_header = QHBoxLayout()
        material_header.setContentsMargins(0, 0, 0, 0)
        material_header.setSpacing(10)
        material_title = bind_text(QLabel(), "素材输入")
        material_title.setObjectName("PanelTitle")
        self.align_material_status_label = QLabel(_t("① 先导入素材"))
        self.align_material_status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # 初始 idle 样式由 ``_refresh_alignment_material_inputs`` 在构造完成后
        # 第一次调用时自动应用；主题切换也走同一函数（见 __init__ 末尾的
        # ``theme.changed.connect``）。这里只设字体。
        self.align_material_status_label.setFont(build_app_ui_font(point_size=10.5, bold=True))
        self.align_material_settings_button = ToolButton(FIF.SETTING)
        self.align_material_settings_button.setObjectName("AlignMaterialSettingsButton")
        bind_text(self.align_material_settings_button, "波形对齐设置", setter="setToolTip")
        self.align_material_settings_button.setFixedSize(30, 30)
        self.align_material_settings_button.setIconSize(QSize(16, 16))
        self.align_material_settings_button.clicked.connect(lambda: self._host.open_settings_window("align"))

        material_header.addWidget(material_title)
        material_header.addWidget(self.align_material_status_label)
        material_header.addStretch(1)
        material_header.addWidget(self.align_clear_button)
        material_header.addSpacing(2)
        material_header.addWidget(self.align_material_settings_button, 0, Qt.AlignmentFlag.AlignVCenter)
        material_layout.addLayout(material_header)

        self.align_material_body = QWidget()
        self.align_material_body.setStyleSheet("background: transparent; border: 0;")
        material_body_layout = QHBoxLayout(self.align_material_body)
        material_body_layout.setContentsMargins(0, 0, 0, 0)
        material_body_layout.setSpacing(14)
        material_body_layout.addWidget(self.align_video_zone, 1)
        material_body_layout.addWidget(self.align_audio_zone, 1)
        material_layout.addWidget(self.align_material_body)
        shell.addWidget(self.align_material_card)
        yield

        shell.addWidget(self._build_waveform_toolbar())
        yield

        main_row = QWidget()
        main_row.setAttribute(Qt.WidgetAttribute.WA_StaticContents)
        main_row.setMinimumWidth(0)
        main_row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        main_layout = QHBoxLayout(main_row)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(12)

        self.align_waveform_card = CardWidget(radius=10, padding=(16, 16, 16, 16), spacing=8)
        self.align_waveform_card.setMinimumWidth(0)
        self.align_waveform_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        waveform_grid = QGridLayout(self.align_waveform_card)
        waveform_grid.setContentsMargins(16, 16, 16, 16)
        waveform_grid.setVerticalSpacing(8)
        waveform_grid.setHorizontalSpacing(0)
        waveform_grid.setRowStretch(0, 0)
        waveform_grid.setRowStretch(1, 1)
        waveform_grid.setRowStretch(2, 0)
        waveform_header = bind_text(QLabel(), "波形工作区")
        waveform_header.setObjectName("PanelTitle")
        waveform_grid.addWidget(waveform_header, 0, 0, alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        waveform_stage = QFrame(self.align_waveform_card)
        waveform_stage.setObjectName("AlignWaveformStage")
        waveform_stage.setMinimumWidth(0)
        waveform_stage.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        waveform_stage.setStyleSheet("QFrame#AlignWaveformStage { background: transparent; border: 0; }")
        self.align_waveform_stage = waveform_stage
        waveform_stage.installEventFilter(self)
        self.waveform_view.installEventFilter(self)
        self.align_scroll_viewport = scroll.viewport()
        self.align_scroll_viewport.installEventFilter(self)
        stage_grid = QGridLayout(waveform_stage)
        stage_grid.setContentsMargins(0, 0, 0, 0)
        stage_grid.setSpacing(0)
        stage_grid.addWidget(self.waveform_view, 0, 0)
        self.align_waveform_placeholder = QLabel(
            _t("导入字幕视频与原唱音源后，点击「生成波形」即可在此查看对齐视图")
        )
        self.align_waveform_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.align_waveform_placeholder.setWordWrap(True)
        self.align_waveform_placeholder.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        from krok_helper.theme_workbench import palette as _wb_pal, themed as _wb_th
        _wb_th(self.align_waveform_placeholder, lambda: f"color: {_wb_pal().text_secondary}; font-size: 12pt;")
        stage_grid.addWidget(self.align_waveform_placeholder, 0, 0, alignment=Qt.AlignmentFlag.AlignCenter)
        self.align_drag_mode_button = ToolButton(waveform_stage)
        self.align_drag_mode_button.setIcon(foreground_icon(FIF.MOVE.icon()))
        bind_text(self.align_drag_mode_button, "切换拖动模式 (Alt+V)", setter="setToolTip")
        self.align_drag_mode_button.clicked.connect(self._handle_align_drag_mode_shortcut)
        self.align_drag_mode_button.setFixedSize(34, 34)
        stage_grid.addWidget(
            self.align_drag_mode_button,
            0,
            0,
            alignment=Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight,
        )
        self.align_nudge_panel = QFrame(self.align_waveform_card)
        self.align_nudge_panel.setObjectName("AlignNudgePanel")
        nudge_layout = QHBoxLayout(self.align_nudge_panel)
        nudge_layout.setContentsMargins(8, 8, 8, 8)
        nudge_layout.setSpacing(8)
        for text, delta in (("-0.1", -0.1), ("-0.01", -0.01), ("归零", None), ("+0.01", 0.01), ("+0.1", 0.1)):
            button = bind_text(QPushButton(), text) if delta is None else QPushButton(text)
            button.setMinimumHeight(30)
            if delta is None:
                button.clicked.connect(lambda _checked=False: self.waveform_view.set_offset(0.0))
            else:
                button.clicked.connect(lambda _checked=False, value=delta: self.waveform_view.nudge_offset(value))
            nudge_layout.addWidget(button)
        waveform_grid.addWidget(waveform_stage, 1, 0)
        waveform_grid.addWidget(self.align_nudge_panel, 2, 0, alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        workspace = QVBoxLayout()
        workspace.setSpacing(12)
        workspace.addWidget(self.align_waveform_card)
        main_layout.addLayout(workspace, 1)
        yield

        right_sidebar = yield from self._build_adjustment_panels()
        workspace.addWidget(self.align_export_card)
        self.align_control_panel = right_sidebar
        right_sidebar.setFixedWidth(380)
        main_layout.addWidget(right_sidebar, 0)
        main_layout.setStretch(0, 1)
        main_layout.setStretch(1, 0)
        shell.addWidget(main_row, 1)
        yield

        self.align_log_panel = CardWidget(radius=10, padding=(14, 12, 14, 12), spacing=0)
        log_layout = self.align_log_panel.createVBoxLayout()
        log_header = QHBoxLayout()
        log_header.setContentsMargins(0, 0, 0, 0)
        log_header.setSpacing(10)
        self.align_log_toggle_button = bind_text(QPushButton(), "▾  对齐日志")
        detach_fluent_qss(self.align_log_toggle_button)
        self.align_log_toggle_button.setFlat(True)
        from krok_helper.theme_workbench import palette as _wb_pal2, themed as _wb_th2
        _wb_th2(self.align_log_toggle_button, lambda: (
            f"text-align: left; font-weight: 700; color: {_wb_pal2().panel_title};"
            " border: 0; background: transparent;"
        ))
        clear_log_button = bind_text(QPushButton(), "清空日志")
        clear_log_button.setIcon(foreground_icon(FIF.DELETE.icon()))
        policy = clear_log_button.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        clear_log_button.setSizePolicy(policy)
        self.align_clear_log_button = clear_log_button
        log_header.addWidget(self.align_log_toggle_button, 1)
        log_header.addWidget(clear_log_button)
        log_layout.addLayout(log_header)
        self.align_log = QPlainTextEdit()
        self.align_log.setObjectName("LogText")
        workbench_ui_fonts().bind_fixed(self.align_log)
        self.align_log.setReadOnly(True)
        self.align_log.setMinimumHeight(120)
        self.log_text = self.align_log
        clear_log_button.clicked.connect(self.align_log.clear)
        self.align_log_container = RevealSection(self.align_log, duration=180)
        self.align_log_container.layout().setContentsMargins(0, 8, 0, 0)
        _wb_th2(self.align_log_container, lambda: f"background: {_wb_pal2().card_bg}; border: 0;")
        log_layout.addWidget(self.align_log_container)
        log_index = workspace.count()
        workspace.addWidget(self.align_log_panel, 1)
        workspace.addStretch()

        def settle_log() -> None:
            expanded = self.align_log_container.expanded
            workspace.setStretch(log_index, int(expanded))
            workspace.setStretch(log_index + 1, int(not expanded))

        self.align_log_container.settled.connect(settle_log)

        def toggle_log() -> None:
            expanded = not self.align_log_container.expanded
            self.align_clear_log_button.setVisible(expanded)
            # Let the spacer absorb the free space until the log can stretch again.
            workspace.setStretch(log_index, 0)
            workspace.setStretch(log_index + 1, 1)
            header = self.align_log_panel.height()
            if not self.align_log_container.isHidden():
                header -= self.align_log_container.height()
            available = workspace.geometry().bottom() - self.align_log_panel.y() + 1 - header
            self.align_log_container.set_expanded(
                expanded, animate=True, full_height=max(self.align_log_container.sizeHint().height(), available),
            )
            bind_text(self.align_log_toggle_button, "▾  对齐日志" if expanded else "▸  对齐日志")

        self.align_log_toggle_button.clicked.connect(toggle_log)

        self._refresh_alignment_material_inputs()
        self._on_alignment_target_changed()
        self._refresh_alignment_preview_controls()
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(scroll)

    def _build_waveform_toolbar(self) -> QWidget:
        from PyQt6.QtCore import QSize

        from krok_helper.theme_workbench import style_primary_button

        toolbar_card = CardWidget(radius=10, padding=(14, 12, 14, 12), spacing=10)
        toolbar_card.setMinimumWidth(0)
        toolbar_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.align_toolbar_layout = toolbar_card.createHBoxLayout()
        layout = QHBoxLayout()
        layout.setSpacing(6)
        self.align_toolbar_layout.addLayout(layout)

        self.align_analyze_button = bind_text(QPushButton(), "生成波形")
        self.align_analyze_button.setIcon(foreground_icon(FIF.MUSIC.icon()))
        self.align_analyze_button.clicked.connect(self._start_alignment_analysis)
        bind_text(self.align_analyze_button, "生成波形 (空格)", setter="setToolTip")
        self.align_auto_button = bind_text(PrimaryPushButton(), "自动对齐")
        style_primary_button(self.align_auto_button)
        self.align_auto_button.setIcon(FIF.SYNC)
        self.align_auto_button.clicked.connect(self._auto_align_waveforms)
        bind_text(self.align_auto_button, "自动对齐 (Ctrl+D)", setter="setToolTip")
        self.btn_auto_align = self.align_auto_button
        self.align_preview_button = bind_text(QPushButton(), "播放")
        self.align_preview_button.setIcon(foreground_icon(FIF.PLAY.icon()))
        self.align_preview_button.clicked.connect(self._toggle_alignment_preview)
        bind_text(self.align_preview_button, "播放 (空格)", setter="setToolTip")

        toolbar_button_specs = (
            (self.align_analyze_button, 108),
            (self.align_auto_button, 118),
            (self.align_preview_button, 86),
        )
        for button, minimum_width in toolbar_button_specs:
            button.setMinimumHeight(36)
            button.setMaximumHeight(36)
            button.setMinimumWidth(minimum_width)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.setIconSize(QSize(16, 16))
            layout.addWidget(button)

        self.align_drag_offset_radio = bind_text(QRadioButton(), "移动字幕视频")
        self.align_drag_pan_radio = bind_text(QRadioButton(), "平移视图")
        self.align_drag_offset_radio.setChecked(True)
        self.align_drag_group = QButtonGroup(self)
        self.align_drag_group.setExclusive(True)
        self.align_drag_group.addButton(self.align_drag_offset_radio)
        self.align_drag_group.addButton(self.align_drag_pan_radio)
        self.align_drag_offset_radio.toggled.connect(
            lambda checked: self.waveform_view.set_drag_mode("offset" if checked else "pan")
        )
        self.rb_drag_move = self.align_drag_offset_radio
        self.rb_drag_pan = self.align_drag_pan_radio
        self.align_drag_offset_radio.hide()
        self.align_drag_pan_radio.hide()

        volume_button = TransparentToolButton(toolbar_card)
        volume_button.setIcon(foreground_icon(FIF.VOLUME.icon()))
        volume_button.setIconSize(QSize(18, 18))
        volume_button.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(volume_button)

        self.align_volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.align_volume_slider.setRange(0, 100)
        self.align_volume_slider.setValue(50)
        self.align_volume_slider.setMinimumWidth(36)
        self.align_volume_slider.setMaximumWidth(100)
        self.align_volume_slider.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.align_volume_slider.valueChanged.connect(self._queue_alignment_preview_volume_refresh)
        layout.addWidget(self.align_volume_slider)
        layout.addStretch(1)

        layout = QHBoxLayout()
        layout.setSpacing(6)
        self.align_toolbar_layout.addLayout(layout, 1)
        self.align_reset_view_button = bind_text(QPushButton(), "回到开头")
        self.align_reset_view_button.setIcon(foreground_icon(FIF.SKIP_BACK.icon()))
        self.align_reset_view_button.setMinimumHeight(36)
        self.align_reset_view_button.setMaximumHeight(36)
        self.align_reset_view_button.setMinimumWidth(104)
        self.align_reset_view_button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.align_reset_view_button.setIconSize(QSize(16, 16))
        self.align_reset_view_button.clicked.connect(self._reset_alignment_waveform_view)
        layout.addWidget(self.align_reset_view_button)

        self.align_jump_to_end_button = bind_text(QPushButton(), "跳到末尾")
        self.align_jump_to_end_button.setIcon(foreground_icon(FIF.SKIP_FORWARD.icon()))
        self.align_jump_to_end_button.setMinimumHeight(36)
        self.align_jump_to_end_button.setMaximumHeight(36)
        self.align_jump_to_end_button.setMinimumWidth(104)
        self.align_jump_to_end_button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.align_jump_to_end_button.setIconSize(QSize(16, 16))
        self.align_jump_to_end_button.clicked.connect(self.waveform_view.jump_to_end)
        layout.addWidget(self.align_jump_to_end_button)

        zoom_out = TransparentToolButton(toolbar_card)
        zoom_out.setIcon(foreground_icon(FIF.ZOOM_OUT.icon()))
        zoom_out.setIconSize(QSize(18, 18))
        zoom_out.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(zoom_out)

        self.align_zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.align_zoom_slider.setRange(self._ZOOM_SLIDER_MIN, self._ZOOM_SLIDER_MAX)
        self.align_zoom_slider.setValue(self._pps_to_slider(120.0))
        self.align_zoom_slider.valueChanged.connect(lambda value: self.waveform_view.set_zoom(self._slider_to_pps(value)))
        self.align_zoom_slider.setMinimumWidth(36)
        self.align_zoom_slider.setMaximumWidth(110)
        self.align_zoom_slider.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.align_zoom_slider)

        zoom_in = TransparentToolButton(toolbar_card)
        zoom_in.setIcon(foreground_icon(FIF.ZOOM_IN.icon()))
        zoom_in.setIconSize(QSize(18, 18))
        zoom_in.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(zoom_in)

        self.align_progress = TaskProgressBar()
        self.align_progress.setRange(0, 1)
        self.align_progress.setValue(0)
        self.align_progress.setMinimumWidth(40)
        self.align_progress.setMaximumWidth(120)
        self.align_progress.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.align_progress.setTextVisible(False)
        layout.addWidget(self.align_progress)

        self.align_status_label = bind_text(TaskStatusLabel(), "准备生成波形")
        self.align_status_label.setWordWrap(True)
        self.align_status_label.setMinimumWidth(210)
        self.align_status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.align_status_label.setFont(build_app_ui_font(point_size=10.5))
        layout.addWidget(self.align_status_label, 1)
        return toolbar_card

    def _build_adjustment_panels(self):
        wrapper = QWidget()
        wrapper.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        wrapper.setStyleSheet("background: transparent; border: 0;")
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        self.align_control_card = CardWidget(radius=10, padding=(16, 16, 16, 16), spacing=12)
        self.align_control_card.setObjectName("AlignControlCard")
        from krok_helper.theme_workbench import palette as _wb_pal3, themed as _wb_th3
        _wb_th3(self.align_control_card, lambda: (
            "QFrame#AlignControlCard {{"
            " background: {bg}; border: 1px solid {border}; {edge} border-radius: 10px;"
            "}}"
            "QFrame#AlignControlCard QLabel {{ background: transparent; border: 0; }}"
            "QFrame#AlignControlCard QCheckBox {{ background: transparent; }}"
        ).format(bg=_wb_pal3().card_bg, border=_wb_pal3().card_border, edge=_wb_pal3().raised_edge_qss))
        self.subtitle_adjust_card = self.align_control_card
        self.SubtitleAdjust = self.align_control_card
        self.original_adjust_card = self.align_control_card
        self.OriginalAdjust = self.align_control_card
        control_layout = self.align_control_card.createVBoxLayout()
        control_layout.setSpacing(12)
        control_layout.addWidget(bind_text(StrongBodyLabel(), "对齐控制"))

        segment = QWidget()
        segment.setObjectName("AlignTargetSegment")
        segment.setMinimumHeight(36)
        _wb_th3(segment, lambda: (
            "QWidget#AlignTargetSegment {{"
            " background: {bg};"
            " border: 1px solid {border};"
            " border-radius: 8px;"
            "}}"
        ).format(bg=_wb_pal3().input_bg, border=_wb_pal3().input_border))
        segment_layout = QHBoxLayout(segment)
        segment_layout.setContentsMargins(3, 3, 3, 3)
        segment_layout.setSpacing(0)
        self.align_target_video_radio = bind_text(QRadioButton(), "对齐字幕视频")
        self.align_target_audio_radio = bind_text(QRadioButton(), "对齐原唱音频")
        self.align_target_video_radio.setChecked(True)
        self.align_target_group = QButtonGroup(self)
        self.align_target_group.setExclusive(True)
        self.align_target_group.addButton(self.align_target_video_radio)
        self.align_target_group.addButton(self.align_target_audio_radio)
        self.align_target_video_radio.toggled.connect(self._on_alignment_target_changed)
        self.align_target_audio_radio.toggled.connect(self._on_alignment_target_changed)
        self.rb_adjust_subtitle = self.align_target_video_radio
        self.rb_adjust_original = self.align_target_audio_radio
        self.align_target_video_radio.hide()
        self.align_target_audio_radio.hide()
        targets = SegmentGroup(segment)
        self.align_target_video_button = bind_text(SegmentButton(targets, variant="red"), "对齐字幕视频")
        self.align_target_audio_button = bind_text(SegmentButton(targets, variant="blue"), "对齐原唱音频")
        self.align_target_video_button.clicked.connect(lambda _checked=False: self.align_target_video_radio.setChecked(True))
        self.align_target_audio_button.clicked.connect(lambda _checked=False: self.align_target_audio_radio.setChecked(True))
        segment_layout.addWidget(self.align_target_video_button, 1)
        segment_layout.addWidget(self.align_target_audio_button, 1)
        control_layout.addWidget(segment)

        self.align_control_placeholder = QFrame()
        self.align_control_placeholder.setObjectName("AlignControlPlaceholder")
        self.align_control_placeholder.setStyleSheet(
            "QFrame#AlignControlPlaceholder { background: transparent; border: 0; }"
            "ToolButton { background: transparent; border: 0; }"
        )
        placeholder_layout = QHBoxLayout(self.align_control_placeholder)
        placeholder_layout.setContentsMargins(18, 20, 18, 20)
        placeholder_layout.setSpacing(12)
        placeholder_icon = ToolButton(self.align_control_placeholder)
        placeholder_icon.setIcon(foreground_icon(FIF.SETTING.icon()))
        placeholder_icon.setEnabled(False)
        placeholder_layout.addWidget(placeholder_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        placeholder_label = bind_text(BodyLabel(), "请先导入素材并生成波形")
        placeholder_label.setWordWrap(True)
        from krok_helper.theme_workbench import palette as _wb_pal, themed as _wb_th
        _wb_th(placeholder_label, lambda: f"color: {_wb_pal().text_disabled};")
        placeholder_layout.addWidget(placeholder_label, 1, Qt.AlignmentFlag.AlignVCenter)
        control_layout.addWidget(self.align_control_placeholder)
        yield

        self.align_video_options_widget = QWidget()
        self.align_video_options_widget.setStyleSheet("background: transparent; border: 0;")
        video_layout = QVBoxLayout(self.align_video_options_widget)
        video_layout.setContentsMargins(0, 0, 0, 0)
        video_layout.setSpacing(12)

        self.align_lead_trim_radio = bind_text(QRadioButton(), "裁剪")
        self.align_lead_fill_black_radio = bind_text(QRadioButton(), "补黑")
        self.align_lead_fill_white_radio = bind_text(QRadioButton(), "补白")
        self.align_lead_fill_freeze_radio = bind_text(QRadioButton(), "首帧定格")
        self.align_lead_fill_black_radio.setChecked(True)
        self.align_lead_fill_group = QButtonGroup(self)
        self.align_lead_fill_group.setExclusive(True)
        for radio in (
            self.align_lead_trim_radio,
            self.align_lead_fill_black_radio,
            self.align_lead_fill_white_radio,
            self.align_lead_fill_freeze_radio,
        ):
            self.align_lead_fill_group.addButton(radio)

        self.align_lead_row_widget = QWidget()
        self.align_lead_row_widget.setStyleSheet("background: transparent; border: 0;")
        lead_row = QHBoxLayout(self.align_lead_row_widget)
        lead_row.setContentsMargins(0, 0, 0, 0)
        lead_row.setSpacing(10)
        lead_row.addWidget(bind_text(BodyLabel(), "片头："))
        self.align_head_btn_crop = bind_text(QPushButton(), "裁剪")
        self.align_head_btn_black = bind_text(QPushButton(), "补黑")
        self.align_head_btn_white = bind_text(QPushButton(), "补白")
        self.align_head_btn_freeze = bind_text(QPushButton(), "首帧定格")

        def select_head_mode(key: str, radio: QRadioButton) -> None:
            if key == "black":
                self._last_fill_mode = LEAD_FILL_BLACK
            elif key == "white":
                self._last_fill_mode = LEAD_FILL_WHITE
            elif key == "freeze":
                self._last_fill_mode = LEAD_FILL_FREEZE
            radio.setChecked(True)
            self._update_head_mode_buttons(key)
            self._refresh_alignment_export_panels()

        for button, key, radio in (
            (self.align_head_btn_crop, "crop", self.align_lead_trim_radio),
            (self.align_head_btn_black, "black", self.align_lead_fill_black_radio),
            (self.align_head_btn_white, "white", self.align_lead_fill_white_radio),
            (self.align_head_btn_freeze, "freeze", self.align_lead_fill_freeze_radio),
        ):
            button.clicked.connect(lambda _checked=False, k=key, r=radio: select_head_mode(k, r))
            lead_row.addWidget(button, 1)
        video_layout.addWidget(self.align_lead_row_widget)
        yield

        self.align_head_trim_row_widget = QWidget()
        self.align_head_trim_row_widget.setStyleSheet("background: transparent; border: 0;")
        self.align_lead_trim_seconds_spin = QDoubleSpinBox()
        self.align_lead_trim_seconds_spin.setDecimals(3)
        self.align_lead_trim_seconds_spin.setRange(0.0, 99999.0)
        self.align_lead_trim_seconds_spin.setEnabled(False)
        self.spin_head_trim = self.align_lead_trim_seconds_spin
        self.align_head_trim_row_widget.hide()

        self.align_trim_none_radio = bind_text(QRadioButton(), "不处理")
        self.align_trim_to_audio_radio = bind_text(QRadioButton(), "裁到音频末尾")
        self.align_trim_none_radio.setChecked(True)
        self.rb_tail_none = self.align_trim_none_radio
        self.rb_tail_trim = self.align_trim_to_audio_radio
        self.align_trim_mode_group = QButtonGroup(self)
        self.align_trim_mode_group.setExclusive(True)
        self.align_trim_mode_group.addButton(self.align_trim_none_radio)
        self.align_trim_mode_group.addButton(self.align_trim_to_audio_radio)
        tail_row = QHBoxLayout()
        tail_row.setContentsMargins(0, 0, 0, 0)
        tail_row.setSpacing(14)
        tail_row.addWidget(bind_text(BodyLabel(), "片尾："))
        tail_row.addWidget(self.align_trim_none_radio)
        tail_row.addWidget(self.align_trim_to_audio_radio)
        tail_row.addStretch(1)
        video_layout.addLayout(tail_row)
        self.align_trim_label = BodyLabel(_t("未设置"))
        from krok_helper.theme_workbench import palette as _wb_pal, themed as _wb_th
        _wb_th(self.align_trim_label, lambda: f"color: {_wb_pal().text_secondary};")
        self.align_trim_mark_button = bind_text(QPushButton(), "设置尾裁点")
        self.align_trim_clear_button = bind_text(QPushButton(), "清除尾裁点")
        self.align_trim_mark_button.setMinimumHeight(32)
        self.align_trim_clear_button.setMinimumHeight(32)
        self.align_trim_mark_button.clicked.connect(
            lambda: self.waveform_view.set_trim_end(self.waveform_view.playhead_seconds)
        )
        self.align_trim_clear_button.clicked.connect(self.waveform_view.clear_trim_end)
        tail_action_row = QHBoxLayout()
        tail_action_row.setContentsMargins(0, 0, 0, 0)
        tail_action_row.setSpacing(8)
        tail_action_row.addWidget(self.align_trim_mark_button)
        tail_action_row.addWidget(self.align_trim_clear_button)
        tail_action_row.addWidget(self.align_trim_label, 1)
        video_layout.addLayout(tail_action_row)
        self.chk_auto_trim = self.align_trim_to_audio_radio
        self.align_trim_none_radio.toggled.connect(
            lambda _checked: self._refresh_align_trim_status(self.waveform_view.trim_end_seconds)
        )
        self.align_trim_none_radio.toggled.connect(lambda _checked: self._refresh_alignment_export_panels())
        self.align_trim_to_audio_radio.toggled.connect(
            lambda _checked: self._refresh_align_trim_status(self.waveform_view.trim_end_seconds)
        )
        self.align_trim_to_audio_radio.toggled.connect(lambda _checked: self._refresh_alignment_export_panels())

        encode_row = QHBoxLayout()
        encode_row.setContentsMargins(0, 0, 0, 0)
        encode_row.setSpacing(14)
        encode_row.addWidget(bind_text(BodyLabel(), "编码："))
        self.align_encode_software_radio = bind_text(QRadioButton(), "软编(CPU)")
        self.align_encode_hardware_radio = bind_text(QRadioButton(), "硬编(GPU)")
        self.align_encode_software_radio.setChecked(True)
        bind_text(
            self.align_encode_hardware_radio,
            "用显卡编码，速度快很多。具体用哪个编码器在「波形对齐设置」里选，默认按本机显卡自动选择。",
            setter="setToolTip",
        )
        self.rb_codec_cpu = self.align_encode_software_radio
        self.rb_codec_gpu = self.align_encode_hardware_radio
        self.align_encode_group = QButtonGroup(self)
        self.align_encode_group.setExclusive(True)
        self.align_encode_group.addButton(self.align_encode_software_radio)
        self.align_encode_group.addButton(self.align_encode_hardware_radio)
        self.align_encode_software_radio.toggled.connect(
            lambda checked: self._handle_alignment_encode_mode_toggled(ENCODE_MODE_SOFTWARE, checked)
        )
        self.align_encode_hardware_radio.toggled.connect(
            lambda checked: self._handle_alignment_encode_mode_toggled(ENCODE_MODE_HARDWARE, checked)
        )
        self.align_encode_row_widget = QWidget()
        self.align_encode_row_widget.setStyleSheet("background: transparent; border: 0;")
        encode_inner = QHBoxLayout(self.align_encode_row_widget)
        encode_inner.setContentsMargins(0, 0, 0, 0)
        encode_inner.setSpacing(14)
        encode_inner.addWidget(self.align_encode_software_radio)
        encode_inner.addWidget(self.align_encode_hardware_radio)
        encode_inner.addStretch(1)
        encode_row.addWidget(self.align_encode_row_widget, 1)
        video_layout.addLayout(encode_row)

        # 输出规格：分辨率与帧率分成两个下拉框，避免「1080p60」这类组合项越加越多。
        # 编码格式、质量值、补边颜色不常改，放在「波形对齐设置」对话框里。
        output_row = QHBoxLayout()
        output_row.setContentsMargins(0, 0, 0, 0)
        output_row.setSpacing(8)
        output_row.addWidget(bind_text(BodyLabel(), "输出："))
        self.align_output_resolution_combo = ComboBox()
        add_choice(self.align_output_resolution_combo, "Alignment", "原分辨率", userData=OUTPUT_SOURCE)
        for key in OUTPUT_RESOLUTIONS:
            self.align_output_resolution_combo.addItem("4K" if key == "2160p" else key, userData=key)
        self.align_output_frame_rate_combo = ComboBox()
        add_choice(self.align_output_frame_rate_combo, "Alignment", "原帧率", userData=OUTPUT_SOURCE)
        for key in OUTPUT_FRAME_RATES:
            self.align_output_frame_rate_combo.addItem(f"{key} fps", userData=key)
        from krok_helper.theme_workbench import style_combo_box

        for combo in (self.align_output_resolution_combo, self.align_output_frame_rate_combo):
            style_combo_box(combo)
            combo.setMinimumWidth(0)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            combo.currentIndexChanged.connect(self._handle_alignment_output_changed)
            output_row.addWidget(combo, 1)
        video_layout.addLayout(output_row)

        audio_row = QHBoxLayout()
        audio_row.setContentsMargins(0, 0, 0, 0)
        audio_row.setSpacing(14)
        audio_row.addWidget(bind_text(BodyLabel(), "音轨："))
        self.align_use_video_audio_check = bind_text(QCheckBox(), "保留字幕视频音轨")
        self.chk_keep_audio = self.align_use_video_audio_check
        self.align_use_video_audio_card = self.align_use_video_audio_check
        self.align_encode_software_card = self.align_encode_software_radio
        self.align_encode_hardware_card = self.align_encode_hardware_radio
        self.align_use_video_audio_check.toggled.connect(self._persist_alignment_preferences)
        self.align_use_video_audio_check.toggled.connect(lambda _checked: self._sync_alignment_loudness_target())
        audio_row.addWidget(self.align_use_video_audio_check)
        audio_row.addStretch(1)
        video_layout.addLayout(audio_row)
        control_layout.addWidget(self.align_video_options_widget)
        yield

        self.align_audio_offset_widget = QFrame()
        self.align_audio_offset_widget.setObjectName("AlignAudioOffsetPanel")
        _wb_th3(self.align_audio_offset_widget, lambda: (
            "QFrame#AlignAudioOffsetPanel {{"
            " background: transparent; border: 1px solid {border}; border-radius: 8px;"
            "}}"
        ).format(border=_wb_pal3().card_border))
        audio_offset_layout = QVBoxLayout(self.align_audio_offset_widget)
        audio_offset_layout.setContentsMargins(20, 26, 20, 26)
        audio_offset_layout.setSpacing(12)
        audio_offset_title = bind_text(BodyLabel(), "原唱音源偏移")
        audio_offset_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        from krok_helper.theme_workbench import palette as _wb_pal, themed as _wb_th
        _wb_th(audio_offset_title, lambda: f"color: {_wb_pal().text_primary}; font-size: 13pt; background: transparent; border: 0;")
        self.align_offset_label = QLabel("+0.000s")
        self.label_offset = self.align_offset_label
        self.align_offset_label.setMinimumWidth(0)
        self.align_offset_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.align_offset_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # 数字偏移 —— 蓝色强调（深色下用稍亮变体）
        _wb_th3(self.align_offset_label, lambda: (
            'color: {color}; font-size: 24pt;'
            ' background: transparent; border: 0;'
        ).format(color="#6FA3FF" if _wb_pal3().is_dark else "#2F6BFF"))
        self.align_offset_label.setFont(build_app_ui_font(point_size=24, bold=True))
        audio_offset_layout.addStretch(1)
        audio_offset_layout.addWidget(audio_offset_title)
        audio_offset_layout.addWidget(self.align_offset_label)
        audio_offset_layout.addStretch(1)
        control_layout.addWidget(self.align_audio_offset_widget)
        yield
        self.align_audio_offset_widget.hide()

        self._align_control_bodies = (
            self.align_control_placeholder,
            self.align_video_options_widget,
            self.align_audio_offset_widget,
        )
        for body_widget in self._align_control_bodies:
            body_widget.installEventFilter(self)
        self._sync_align_control_body_height()

        layout.addWidget(self.align_control_card, 0)

        self.align_loudness_card = LoudnessCard()
        self.align_loudness_card.planChanged.connect(self._on_alignment_loudness_plan_changed)
        self.align_loudness_card.previewSoloChanged.connect(self._on_alignment_loudness_plan_changed)
        self.align_loudness_card.preferencesChanged.connect(self._persist_alignment_preferences)
        layout.addWidget(self.align_loudness_card, 0)
        layout.addStretch(1)

        self._build_export_card()
        self.waveform_view.trimChanged.connect(lambda _value: self._refresh_alignment_export_panels())
        self._update_head_mode_buttons("black")
        self._handle_waveform_offset_changed(self.waveform_view.offset_seconds)
        return wrapper

    def _build_export_card(self) -> None:
        from krok_helper.theme_workbench import palette, themed

        self.align_export_card = CardWidget(radius=10, padding=(16, 12, 16, 12), spacing=12)
        self.align_export_card.setObjectName("AlignExportCard")
        # Let the waveform determine the column width before measuring the two rows.
        self.align_export_card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        themed(self.align_export_card, lambda: (
            "QFrame#AlignExportCard {{"
            " background: {bg}; border: 1px solid {border}; {edge} border-radius: 10px;"
            "}}"
            "QFrame#AlignExportCard QLabel {{ background: transparent; border: 0; }}"
        ).format(bg=palette().card_bg, border=palette().card_border, edge=palette().raised_edge_qss))
        export_layout = self.align_export_card.createHBoxLayout()
        summary = QVBoxLayout()
        summary.setSpacing(2)
        durations = QHBoxLayout()
        durations.setSpacing(8)
        self.align_export_duration_label = QLabel(_t("预计时长 —:—（时长未知）"))
        self.align_export_origin_label = BodyLabel(_t("(原始 时长未知)"))
        durations.addWidget(self.align_export_duration_label)
        durations.addWidget(self.align_export_origin_label)
        durations.addStretch(1)
        summary.addLayout(durations)
        self.align_export_spec_label = BodyLabel("")
        self.align_export_spec_label.setWordWrap(True)
        detach_fluent_qss(self.align_export_origin_label, self.align_export_spec_label)
        for label in (self.align_export_origin_label, self.align_export_spec_label):
            themed(label, lambda: f"color: {palette().text_secondary}; background: transparent; border: 0;")
        self.align_export_spec_label.hide()
        summary.addWidget(self.align_export_spec_label)
        export_layout.addLayout(summary, 1)
        self.align_mode_export_button = PrimaryPushButton(_t("导出对齐视频  Ctrl+S"))
        detach_fluent_qss(self.align_mode_export_button)
        self.align_mode_export_button.setFont(build_app_ui_font(point_size=11, bold=True))
        self.align_mode_export_button.setMinimumHeight(36)
        self.align_mode_export_button.clicked.connect(
            lambda: self._trigger_alignment_export(
                ALIGN_TARGET_VIDEO if self._is_align_video_target() else ALIGN_TARGET_AUDIO
            )
        )
        self.ExportVideoBtn = self.align_mode_export_button
        self.btn_export_video = self.align_mode_export_button
        self.ExportWAVBtn = self.align_mode_export_button
        self.btn_export_wav = self.align_mode_export_button
        secondary_actions = QHBoxLayout()
        secondary_actions.setSpacing(12)
        secondary_actions.addWidget(self.align_open_output_button)
        secondary_actions.addWidget(self.align_stop_export_button)
        self._export_actions = QHBoxLayout()
        self._export_actions.setSpacing(12)
        self._export_actions.addLayout(secondary_actions)
        self._export_actions.addWidget(self.align_mode_export_button)
        export_layout.addLayout(self._export_actions)
        self.align_export_card.installEventFilter(self)
        self.align_video_export_duration_label = QLabel(_t("时长未知"))
        self.align_video_export_origin_label = BodyLabel(_t("(原始时长: 时长未知)"))
        self.align_audio_export_duration_label = QLabel(_t("时长未知"))
        self.align_audio_export_origin_label = BodyLabel(_t("(原始时长: 时长未知)"))
        self.label_export_video_duration = self.align_video_export_duration_label
        self.label_export_video_src_duration = self.align_video_export_origin_label
        self.label_export_wav_duration = self.align_audio_export_duration_label
        self.label_export_wav_src_duration = self.align_audio_export_origin_label

    def _on_offset_finalized(self, seconds: float) -> None:
        if not hasattr(self, "align_target_video_radio") or not self.align_target_video_radio.isChecked():
            return
        if not hasattr(self, "align_lead_trim_radio"):
            return

        if seconds < 0:
            if self.align_lead_fill_white_radio.isChecked():
                self._last_fill_mode = LEAD_FILL_WHITE
            elif self.align_lead_fill_freeze_radio.isChecked():
                self._last_fill_mode = LEAD_FILL_FREEZE
            elif self.align_lead_fill_black_radio.isChecked():
                self._last_fill_mode = LEAD_FILL_BLACK

            self.align_lead_trim_radio.setEnabled(True)
            self.align_lead_fill_black_radio.setEnabled(False)
            self.align_lead_fill_white_radio.setEnabled(False)
            self.align_lead_fill_freeze_radio.setEnabled(False)
            if hasattr(self, "align_head_btn_crop"):
                self.align_head_btn_crop.setEnabled(True)
            if hasattr(self, "align_head_btn_black"):
                self.align_head_btn_black.setEnabled(False)
            if hasattr(self, "align_head_btn_white"):
                self.align_head_btn_white.setEnabled(False)
            if hasattr(self, "align_head_btn_freeze"):
                self.align_head_btn_freeze.setEnabled(False)
            self.align_lead_trim_radio.setChecked(True)
            self._update_head_mode_buttons("crop")
            return

        self.align_lead_trim_radio.setEnabled(False)
        self.align_lead_fill_black_radio.setEnabled(True)
        self.align_lead_fill_white_radio.setEnabled(True)
        self.align_lead_fill_freeze_radio.setEnabled(True)
        if hasattr(self, "align_head_btn_crop"):
            self.align_head_btn_crop.setEnabled(False)
        if hasattr(self, "align_head_btn_black"):
            self.align_head_btn_black.setEnabled(True)
        if hasattr(self, "align_head_btn_white"):
            self.align_head_btn_white.setEnabled(True)
        if hasattr(self, "align_head_btn_freeze"):
            self.align_head_btn_freeze.setEnabled(True)

        if self._last_fill_mode == LEAD_FILL_WHITE:
            self.align_lead_fill_white_radio.setChecked(True)
            self._update_head_mode_buttons("white")
        elif self._last_fill_mode == LEAD_FILL_FREEZE:
            self.align_lead_fill_freeze_radio.setChecked(True)
            self._update_head_mode_buttons("freeze")
        else:
            self.align_lead_fill_black_radio.setChecked(True)
            self._update_head_mode_buttons("black")

    def _set_alignment_nudge_step(self, seconds: float) -> None:
        """记下微调步长。

        原本后面还有一段给「小步/大步」两个按钮上色的代码，但那两个控件是早期
        布局的遗留、全仓从未创建，被 ``hasattr`` 守卫挡着恒不执行，已一并删除。
        """
        self._align_nudge_step = seconds

    def _trigger_alignment_export(self, target: str) -> None:
        if target == ALIGN_TARGET_VIDEO:
            self.align_target_video_radio.setChecked(True)
        else:
            self.align_target_audio_radio.setChecked(True)
        if self.align_export_button.isEnabled():
            self.align_export_button.click()

    def _sync_alignment_export_buttons(self) -> None:
        base_enabled = bool(getattr(self, "align_export_button", None) and self.align_export_button.isEnabled())
        is_video_target = bool(getattr(self, "align_target_video_radio", None) and self.align_target_video_radio.isChecked())
        if hasattr(self, "align_mode_export_button"):
            self.align_mode_export_button.setEnabled(base_enabled)
            self.align_mode_export_button.setText(
                _t("导出对齐视频  Ctrl+S") if is_video_target else _t("导出对齐 WAV  Ctrl+S")
            )
        video_enabled = base_enabled and is_video_target
        wav_enabled = base_enabled and not is_video_target
        if hasattr(self, "ExportVideoBtn") and self.ExportVideoBtn is not getattr(self, "align_mode_export_button", None):
            self.ExportVideoBtn.setEnabled(video_enabled)
        if hasattr(self, "btn_export_video") and self.btn_export_video is not getattr(self, "align_mode_export_button", None):
            self.btn_export_video.setEnabled(video_enabled)
        if hasattr(self, "ExportWAVBtn") and self.ExportWAVBtn is not getattr(self, "align_mode_export_button", None):
            self.ExportWAVBtn.setEnabled(wav_enabled)
        if hasattr(self, "btn_export_wav") and self.btn_export_wav is not getattr(self, "align_mode_export_button", None):
            self.btn_export_wav.setEnabled(wav_enabled)

    def _reset_alignment_waveform_view(self) -> None:
        self.waveform_view.reset_view()
        self._sync_alignment_zoom_slider()

    def _on_alignment_target_changed(self, checked: bool = True) -> None:
        # Both radios emit toggled. Reset the waveform once, on the incoming target.
        if not checked:
            return
        target_track = ALIGN_TARGET_VIDEO if self.align_target_video_radio.isChecked() else ALIGN_TARGET_AUDIO
        if hasattr(self, "preview_timer"):
            self._stop_alignment_preview(log_message=False)
        self.waveform_view.set_target_track(target_track)
        self._refresh_align_target_ui()
        is_subtitle_target = self.rb_adjust_subtitle.isChecked()
        if self.subtitle_adjust_card is not self.original_adjust_card:
            self._host.set_panel_enabled(self.subtitle_adjust_card, is_subtitle_target)
            self._host.set_panel_enabled(self.original_adjust_card, not is_subtitle_target)
        if not is_subtitle_target and hasattr(self, "align_lead_trim_radio"):
            self.align_lead_trim_radio.setChecked(False)
            if hasattr(self, "align_head_trim_row_widget"):
                self.align_head_trim_row_widget.setVisible(False)
            self.align_lead_trim_seconds_spin.setEnabled(False)
        self._sync_alignment_loudness_target()
        self._persist_alignment_preferences()

    def _alignment_accent_color(self) -> str:
        from krok_helper.theme_workbench import drop_card_palette

        return drop_card_palette("red" if self._is_align_video_target() else "blue").accent

    def _apply_alignment_mode_styles(self) -> None:
        if not hasattr(self, "align_target_video_radio"):
            return
        from krok_helper.theme_workbench import palette as _wb_pal
        p = _wb_pal()
        accent = self._alignment_accent_color()
        on_accent = "#15171C" if p.is_dark else "#FFFFFF"
        # 各组件的"非品牌部分"按主题分浅深
        btn_dis_bg   = p.progress_bg
        btn_dis_text = p.text_disabled
        nudge_bg     = p.card_bg
        nudge_border = p.card_border
        nudge_border_rgba = (
            "rgba(255, 255, 255, 0.08)" if p.is_dark else "rgba(229, 231, 235, 0.75)"
        )
        if hasattr(self, "align_target_video_button"):
            self.align_target_video_button.setChecked(self.align_target_video_radio.isChecked())
            self.align_target_audio_button.setChecked(self.align_target_audio_radio.isChecked())
            self.align_target_video_button.setFont(
                build_app_ui_font(point_size=10.5, bold=self.align_target_video_button.isChecked())
            )
            self.align_target_audio_button.setFont(
                build_app_ui_font(point_size=10.5, bold=self.align_target_audio_button.isChecked())
            )
        button_style = f"""
        QPushButton {{
            background: {accent};
            color: {on_accent};
            border: 0;
            border-radius: 8px;
            padding: 7px 14px;
            font-size: 11pt;
        }}
        QPushButton:disabled {{
            background: {btn_dis_bg};
            color: {btn_dis_text};
        }}
        """
        if hasattr(self, "align_mode_export_button"):
            self.align_mode_export_button.setStyleSheet(button_style)
            self.align_mode_export_button.setFont(build_app_ui_font(point_size=11, bold=True))
        if hasattr(self, "align_offset_label"):
            self.align_offset_label.setText(format_offset(self.waveform_view.offset_seconds))
            self.align_offset_label.setStyleSheet(
                f'color: {accent}; font-size: 24pt; background: transparent; border: 0;'
            )
            self.align_offset_label.setFont(build_app_ui_font(point_size=24, bold=True))
        if hasattr(self, "align_nudge_panel"):
            self.align_nudge_panel.setStyleSheet(
                f"""
                QFrame#AlignNudgePanel {{
                    background: {nudge_bg};
                    border: 1px solid {nudge_border_rgba};
                    border-radius: 10px;
                }}
                QPushButton {{
                    background: {nudge_bg};
                    border: 1px solid {nudge_border};
                    border-radius: 7px;
                    padding: 5px 12px;
                }}
                QPushButton:hover {{
                    border-color: {accent};
                    color: {accent};
                }}
                """
            )

    def _on_align_duration_text_changed(self) -> None:
        """素材卡片的时长文案变了 —— 导出面板跟着刷新。

        构建期卡片就会写一次初始文案，那时导出面板还没建出来，因此保留
        原先"面板存在才刷新"的判断（原来写在卡片内部的 ``hasattr``）。
        """
        if hasattr(self, "align_video_export_duration_label"):
            self._refresh_alignment_export_panels()

    def _refresh_alignment_export_panels(self) -> None:
        video_waveform = self.waveform_view.video_waveform
        audio_waveform = self.waveform_view.audio_waveform

        video_duration_seconds = None
        if video_waveform is None:
            video_duration_text = _t("时长未知")
            video_origin_text = _t("时长未知")
        else:
            video_origin_text = format_media_duration(video_waveform.duration)
            video_duration_seconds = max(0.0, video_waveform.duration + self.waveform_view.offset_seconds)
            trim_duration = self._compute_video_trim_duration()
            if trim_duration is not None:
                video_duration_seconds = trim_duration
            video_duration_text = format_media_duration(video_duration_seconds)

        audio_duration_seconds = None
        if audio_waveform is None:
            audio_duration_text = _t("时长未知")
            audio_origin_text = _t("时长未知")
        else:
            audio_origin_text = format_media_duration(audio_waveform.duration)
            audio_duration_seconds = max(0.0, audio_waveform.duration + self.waveform_view.offset_seconds)
            audio_duration_text = format_media_duration(audio_duration_seconds)

        self.align_video_export_duration_label.setText(video_duration_text)
        self.align_video_export_origin_label.setText(_t("(原始时长: {original})", original=video_origin_text))
        self.align_audio_export_duration_label.setText(audio_duration_text)
        self.align_audio_export_origin_label.setText(_t("(原始时长: {original})", original=audio_origin_text))
        if hasattr(self, "align_export_duration_label"):
            is_video_target = self._is_align_video_target()
            duration_text = video_duration_text if is_video_target else audio_duration_text
            origin_text = video_origin_text if is_video_target else audio_origin_text
            from krok_helper.theme_workbench import palette as _wb_pal
            p = _wb_pal()
            export_seconds = video_duration_seconds if is_video_target else audio_duration_seconds
            if export_seconds is None or export_seconds <= 0:
                self.align_export_duration_label.setText(_t("预计时长 —:—（时长未知）"))
                duration_style = (
                    f'color: {p.text_secondary}; font-size: 13pt;'
                    ' font-weight: 500; background: transparent; border: 0;'
                )
                self.align_export_origin_label.setText("")
            else:
                self.align_export_duration_label.setText(_t("预计时长 {duration}", duration=duration_text))
                duration_style = (
                    f'color: {p.text_primary}; font-size: 14pt;'
                    ' font-weight: 600; background: transparent; border: 0;'
                )
                self.align_export_origin_label.setText(_t("(原始 {original})", original=origin_text))
            if self.align_export_duration_label.styleSheet() != duration_style:
                self.align_export_duration_label.setStyleSheet(duration_style)
            self._refresh_alignment_export_spec(video_waveform if is_video_target else None)
            self._sync_alignment_export_buttons()

    def _refresh_alignment_export_spec(self, video_waveform: WaveformData | None) -> None:
        label = getattr(self, "align_export_spec_label", None)
        if label is None:
            return
        text = format_alignment_output_spec(video_waveform, self._current_alignment_output())
        label.setText(text)
        label.setVisible(bool(text))

    def _current_alignment_output(self) -> AlignedVideoOutput:
        resolution = OUTPUT_SOURCE
        frame_rate = OUTPUT_SOURCE
        if hasattr(self, "align_output_resolution_combo"):
            resolution = self.align_output_resolution_combo.currentData() or OUTPUT_SOURCE
            frame_rate = self.align_output_frame_rate_combo.currentData() or OUTPUT_SOURCE
        return AlignedVideoOutput(
            resolution=resolution,
            frame_rate=frame_rate,
            video_format=self.align_video_format_value,
            quality=self.align_video_quality_value,
            pad_color=self.align_pad_color_value,
            hardware_encoder=self.align_hardware_encoder_value,
        )

    def _handle_alignment_output_changed(self, *_args) -> None:
        self._refresh_alignment_export_panels()
        self._persist_alignment_preferences()

    def _persist_alignment_preferences(self, *_args) -> None:
        if self._restoring_alignment_settings:
            return
        self._update_alignment_preferences_from_ui()
        save_app_settings(self._host.settings)

    def _handle_alignment_encode_mode_toggled(self, encode_mode: str, checked: bool) -> None:
        if not checked:
            return
        self._align_encode_selection = (
            encode_mode if encode_mode in {ENCODE_MODE_SOFTWARE, ENCODE_MODE_HARDWARE} else ENCODE_MODE_SOFTWARE
        )
        self._persist_alignment_preferences()

    def _current_alignment_encode_mode(self) -> str:
        if hasattr(self, "align_encode_software_radio") and self.align_encode_software_radio.isChecked():
            self._align_encode_selection = ENCODE_MODE_SOFTWARE
            return ENCODE_MODE_SOFTWARE
        if hasattr(self, "align_encode_hardware_radio") and self.align_encode_hardware_radio.isChecked():
            self._align_encode_selection = ENCODE_MODE_HARDWARE
            return ENCODE_MODE_HARDWARE
        return (
            self._align_encode_selection
            if self._align_encode_selection in {ENCODE_MODE_SOFTWARE, ENCODE_MODE_HARDWARE}
            else ENCODE_MODE_SOFTWARE
        )

    def _load_alignment_settings(self) -> None:
        """settings -> 对齐页（读方向）。与 :meth:`_collect_alignment_settings` 成对。

        灌值期间举旗：控件被 setChecked 会发信号，那时回写会把用户设置覆盖成
        中间态。以前读的是外壳的 ``_loading_settings_into_ui``（整机加载旗），
        本页只关心自己这一小段。
        """
        self._restoring_alignment_settings = True
        try:
            self.align_video_name_template_value = self._host.settings.align_video_name_template or DEFAULT_ALIGNED_VIDEO_NAME_TEMPLATE
            self.align_audio_name_template_value = self._host.settings.align_audio_name_template or DEFAULT_ALIGNED_AUDIO_NAME_TEMPLATE
            self.align_output_dir_mode_value = (
                self._host.settings.align_output_dir_mode
                if self._host.settings.align_output_dir_mode in {ALIGN_OUTPUT_DIR_SOURCE_VIDEO, ALIGN_OUTPUT_DIR_CUSTOM}
                else ALIGN_OUTPUT_DIR_SOURCE_VIDEO
            )
            self.align_output_custom_dir_text = self._host.settings.align_output_custom_dir.strip()
            if self._host.settings.align_target == ALIGN_TARGET_AUDIO:
                self.align_target_audio_radio.setChecked(True)
            else:
                self.align_target_video_radio.setChecked(True)
            self._align_encode_selection = (
                self._host.settings.align_encode_mode
                if self._host.settings.align_encode_mode in {ENCODE_MODE_SOFTWARE, ENCODE_MODE_HARDWARE}
                else ENCODE_MODE_SOFTWARE
            )
            if self._align_encode_selection == ENCODE_MODE_HARDWARE:
                self.align_encode_hardware_radio.setChecked(True)
            else:
                self.align_encode_software_radio.setChecked(True)
            settings = self._host.settings
            output = AlignedVideoOutput(
                resolution=getattr(settings, "align_output_resolution", OUTPUT_SOURCE),
                frame_rate=getattr(settings, "align_output_frame_rate", OUTPUT_SOURCE),
                video_format=getattr(settings, "align_video_format", OUTPUT_SOURCE),
                quality=getattr(settings, "align_video_quality", VIDEO_QUALITY_AUTO),
                pad_color=getattr(settings, "align_pad_color", PAD_COLOR_BLACK),
                hardware_encoder=getattr(settings, "align_hardware_encoder", HW_ENCODER_AUTO),
            )
            self.align_output_resolution_combo.setCurrentIndex(
                max(0, self.align_output_resolution_combo.findData(output.resolution))
            )
            self.align_output_frame_rate_combo.setCurrentIndex(
                max(0, self.align_output_frame_rate_combo.findData(output.frame_rate))
            )
            self.align_video_format_value = output.video_format
            self.align_video_quality_value = output.quality
            self.align_pad_color_value = output.pad_color
            self.align_hardware_encoder_value = output.hardware_encoder
            self.align_use_video_audio_check.setChecked(bool(self._host.settings.align_export_use_video_audio))
            self.align_loudness_card.set_mode(getattr(settings, "align_loudness_mode", "off"))
            self.align_loudness_card.set_allow_limiter(bool(getattr(settings, "align_loudness_allow_limiter", False)))
            self._sync_alignment_loudness_target()
        finally:
            self._restoring_alignment_settings = False

    def _collect_alignment_settings(self) -> None:
        """对齐页 -> settings（写方向，命名模板部分）。

        控件当前值那部分在 :meth:`_update_alignment_preferences_from_ui`，
        它只在「不是正在把设置灌进界面」时才跑 —— 灌的过程中控件是中间态，
        回写会把用户设置盖成半成品。这里的模板值不读控件，所以无条件写。
        """
        self._host.settings.align_video_name_template = self.align_video_name_template_value
        self._host.settings.align_audio_name_template = self.align_audio_name_template_value

    def _update_alignment_preferences_from_ui(self) -> None:
        if hasattr(self, "align_target_video_radio"):
            self._host.settings.align_target = (
                ALIGN_TARGET_VIDEO if self.align_target_video_radio.isChecked() else ALIGN_TARGET_AUDIO
            )
        self._host.settings.align_encode_mode = self._current_alignment_encode_mode()
        output = self._current_alignment_output()
        self._host.settings.align_output_resolution = output.resolution
        self._host.settings.align_output_frame_rate = output.frame_rate
        self._host.settings.align_video_format = output.video_format
        self._host.settings.align_video_quality = output.quality
        self._host.settings.align_pad_color = output.pad_color
        self._host.settings.align_hardware_encoder = output.hardware_encoder
        if hasattr(self, "align_use_video_audio_check"):
            self._host.settings.align_export_use_video_audio = self.align_use_video_audio_check.isChecked()
        if hasattr(self, "align_loudness_card"):
            self._host.settings.align_loudness_mode = self.align_loudness_card.mode()
            self._host.settings.align_loudness_allow_limiter = self.align_loudness_card.allow_limiter()
        self._host.settings.align_output_dir_mode = self.align_output_dir_mode_value
        self._host.settings.align_output_custom_dir = self.align_output_custom_dir_text

    def set_align_video_path(self, path: Path) -> None:
        self.align_video_zone.set_path(path)
        self.align_video_info_label.setText(self._host.build_media_info(path, "字幕视频"))
        self._invalidate_alignment_waveforms()
        self._refresh_alignment_material_inputs()

    def set_align_audio_path(self, path: Path) -> None:
        self.align_audio_zone.set_path(path)
        self.align_audio_info_label.setText(self._host.build_media_info(path, "原唱音源"))
        self._invalidate_alignment_waveforms()
        self._refresh_alignment_material_inputs()

    def set_output_dir_settings(self, mode: str, custom_dir: str) -> None:
        """写回导出位置。不合法抛 ``ProcessingError``。

        "选了指定目录却没选/选了个不存在的目录"这条校验原先在全局设置对话框里，
        跟着设置片段一起收回本页 —— 判断自己的取值是否合法本来就该自己说了算。
        """
        if mode not in {ALIGN_OUTPUT_DIR_SOURCE_VIDEO, ALIGN_OUTPUT_DIR_CUSTOM}:
            raise ProcessingError(_t("对齐输出位置无效，请重新选择。"))
        custom_dir = custom_dir.strip()
        if mode == ALIGN_OUTPUT_DIR_CUSTOM:
            if not custom_dir:
                raise ProcessingError(_t("请选择对齐导出的保存目录。"))
            if not Path(custom_dir).expanduser().is_dir():
                raise ProcessingError(_t("所选对齐导出目录无效，请重新选择。"))
        self.align_output_dir_mode_value = mode
        self.align_output_custom_dir_text = custom_dir

    def _choose_align_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, _t("选择用于对齐的字幕视频"), current_project_folder().dialog_start_dir(self.align_video_zone.path), _t("视频文件 (*.mkv *.mp4 *.mov *.avi);;所有文件 (*.*)"))
        if path:
            self.set_align_video_path(Path(path))

    def _choose_align_audio(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, _t("选择需要对齐的原唱音源"), current_project_folder().dialog_start_dir(self.align_audio_zone.path), _t("音频或 MP4 文件 (*.flac *.wav *.mp3 *.m4a *.aac *.ape *.alac *.mkv *.mp4);;所有文件 (*.*)"))
        if path:
            self.set_align_audio_path(Path(path))

    def _refresh_media_info_labels(self) -> None:
        self.align_video_info_label.setText(self._host.build_media_info(self.align_video_zone.path, "字幕视频"))
        self.align_audio_info_label.setText(self._host.build_media_info(self.align_audio_zone.path, "原唱音源"))
        if hasattr(self, "align_material_status_label"):
            self._refresh_alignment_material_inputs()

    def _refresh_alignment_material_inputs(self) -> None:
        if not hasattr(self, "align_material_status_label"):
            return
        from krok_helper.theme_workbench import palette as _wb_pal
        p = _wb_pal()
        has_video = self.align_video_zone.path is not None
        has_audio = self.align_audio_zone.path is not None
        count = int(has_video) + int(has_audio)
        self.align_video_zone.set_balanced_height(None)
        self.align_audio_zone.set_balanced_height(None)
        if count == 0:
            status_text = _t("① 先导入素材")
            # 警示徽章按主题切色板
            if p.is_dark:
                status_style = "background: #4A1A22; color: #FF9CAB; border: 1px solid #6A2530;"
            else:
                status_style = "background: #FFF1F2; color: #F04452; border: 1px solid #FFD1D8;"
            self.align_video_zone.set_display_mode("empty")
            self.align_audio_zone.set_display_mode("empty")
            self._align_empty_material_card_height = max(
                self.align_video_zone.sizeHint().height(),
                self.align_audio_zone.sizeHint().height(),
            )
        elif count == 1:
            missing = _t("原唱音频") if has_video else _t("字幕视频")
            status_text = _t("● 已导入 1/2 · 还差{missing}", missing=missing)
            status_style = f"background: transparent; color: {p.text_primary}; border: 0;"
            self.align_video_zone.set_display_mode("ready" if has_video else "empty", missing_text=_t("还需导入字幕视频"))
            self.align_audio_zone.set_display_mode("ready" if has_audio else "empty", missing_text=_t("还需导入原唱音频"))
        else:
            status_text = _t("已导入 2/2")
            status_style = f"background: transparent; color: {p.text_secondary}; border: 0;"
            self.align_video_zone.set_display_mode("chip")
            self.align_audio_zone.set_display_mode("chip")
        if count == 1:
            balanced_height = getattr(
                self,
                "_align_empty_material_card_height",
                max(self.align_video_zone.sizeHint().height(), self.align_audio_zone.sizeHint().height()),
            )
            self.align_video_zone.set_balanced_height(balanced_height)
            self.align_audio_zone.set_balanced_height(balanced_height)
        self.align_material_status_label.setText(status_text)
        self.align_material_status_label.setStyleSheet(
            f"{status_style} border-radius: 7px; padding: 2px 10px;"
        )
        self.align_material_status_label.setFont(build_app_ui_font(point_size=10.5, bold=True))
        if self.align_clear_button is not None:
            self.align_clear_button.setVisible(count >= 1)
        if hasattr(self, "align_waveform_placeholder"):
            if count == 1:
                self.align_waveform_placeholder.setText(
                    _t("再导入{missing}后，点击「生成波形」即可在此查看对齐视图", missing=_t('原唱音频') if has_video else _t('字幕视频'))
                )
            else:
                self.align_waveform_placeholder.setText(
                    _t("导入字幕视频与原唱音源后，点击「生成波形」即可在此查看对齐视图")
                )

    def _resolve_alignment_name_templates(self, *, require_valid: bool) -> tuple[str, str]:
        video_template = self.align_video_name_template_value or DEFAULT_ALIGNED_VIDEO_NAME_TEMPLATE
        audio_template = self.align_audio_name_template_value or DEFAULT_ALIGNED_AUDIO_NAME_TEMPLATE
        if require_valid:
            video_template = self._validate_alignment_name_template(
                video_template,
                _t("对齐后视频"),
                allowed_fields={"video_name"},
                extensions=(".mp4", ".mkv"),
            )
            audio_template = self._validate_alignment_name_template(
                audio_template,
                _t("对齐后音频"),
                allowed_fields={"audio_name", "video_name"},
                extensions=(".wav",),
            )
        return video_template, audio_template

    def _validate_alignment_name_template(
        self,
        template: str,
        label: str,
        *,
        allowed_fields: set[str],
        extensions: tuple[str, ...],
    ) -> str:
        return export_naming.validate_name_template(
            template,
            label,
            allowed_fields=allowed_fields,
            extensions=extensions,
        )

    def _append_align_log(self, message: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        self.align_log.appendPlainText(f"[{timestamp}] {message}")

    def _validate_alignment_inputs(self) -> tuple[Path, Path, Path | None]:
        video_path = self.align_video_zone.path
        audio_path = self.align_audio_zone.path
        ffmpeg_dir = self._host.resolve_ffmpeg_dir()
        if video_path is None or not video_path.is_file():
            raise ProcessingError(_t("请先选择有效的字幕视频。"))
        if audio_path is None or not audio_path.is_file():
            raise ProcessingError(_t("请先选择有效的原唱音源。"))
        return video_path, audio_path, ffmpeg_dir

    def _has_complete_alignment_inputs(self) -> bool:
        video_path = self.align_video_zone.path
        audio_path = self.align_audio_zone.path
        return (
            video_path is not None
            and audio_path is not None
            and video_path.is_file()
            and audio_path.is_file()
        )

    def _invalidate_alignment_waveforms(self) -> None:
        self._stop_alignment_preview(log_message=False)
        self.waveform_view.clear()
        if hasattr(self, "align_loudness_card"):
            self.align_loudness_card.reset_for_new_material()
        _bind_status(self.align_status_label, "准备生成波形")
        if hasattr(self, "align_waveform_placeholder"):
            self.align_waveform_placeholder.show()
        if hasattr(self, "align_nudge_panel"):
            self.align_nudge_panel.hide()
        self._refresh_alignment_material_inputs()
        self._refresh_align_target_ui()
        self._refresh_alignment_preview_controls()

    def _start_alignment_analysis(self) -> None:
        if self.align_analysis_task is not None and self.align_analysis_task.isRunning():
            show_fluent_info(self, _t("当前波形任务还在处理中，请稍等。"))
            return
        try:
            video_path, audio_path, ffmpeg_dir = self._validate_alignment_inputs()
        except ProcessingError as exc:
            show_fluent_error(self, localized_processing_message(exc))
            return

        self.align_log.clear()
        self.align_analyze_button.setEnabled(False)
        self.align_export_button.setEnabled(False)
        self.align_auto_button.setEnabled(False)
        self.align_preview_button.setEnabled(False)
        self.align_progress.setRange(0, 0)
        _bind_status(self.align_status_label, "生成波形中…", "processing")

        def runner(logger: Callable[[str], None]) -> tuple[WaveformData, WaveformData]:
            video_waveform = extract_waveform(video_path, ffmpeg_dir, logger, label=_t("字幕视频音轨"))
            audio_waveform = extract_waveform(audio_path, ffmpeg_dir, logger, label=_t("原唱音源"))
            return video_waveform, audio_waveform

        task = self._register_task("align_analysis_task", BackgroundTask(runner))
        task.log_message.connect(self._append_align_log)
        task.task_succeeded.connect(self._finish_alignment_analysis_success)
        task.task_failed.connect(self._finish_alignment_analysis_failure)
        task.start()

    def _finish_alignment_analysis_success(self, payload: object) -> None:
        self.align_progress.setRange(0, 1)
        self.align_progress.setValue(1)
        self.align_analyze_button.setEnabled(True)
        if not isinstance(payload, tuple) or len(payload) != 2:
            self._finish_alignment_analysis_failure(_t("波形结果无效。"))
            return
        video_waveform, audio_waveform = payload
        self.waveform_view.set_waveforms(video_waveform=video_waveform, audio_waveform=audio_waveform)
        self.align_video_info_label.setText(_t("字幕视频: {duration}", duration=format_media_duration(video_waveform.duration)))
        self.align_audio_info_label.setText(_t("原唱音源: {duration}", duration=format_media_duration(audio_waveform.duration)))
        _bind_status(self.align_status_label, "波形已生成", "success")
        self._sync_alignment_zoom_slider()
        self._refresh_alignment_material_inputs()
        self._refresh_align_target_ui()
        self._refresh_alignment_preview_controls()
        self._start_alignment_loudness_measurement(video_waveform.path, audio_waveform.path)

    def _finish_alignment_analysis_failure(self, message: str) -> None:
        self.align_progress.setRange(0, 1)
        self.align_progress.setValue(0)
        self.align_analyze_button.setEnabled(True)
        _bind_status(self.align_status_label, "波形生成失败", "error")
        self._append_align_log(_t("波形生成失败: {message}", message=message))
        self._refresh_alignment_preview_controls()
        show_fluent_error(self, message)

    # ---- loudness -------------------------------------------------------------

    def _measure_alignment_loudness(
        self, path: Path, ffmpeg_dir: Path | None, logger: Callable[[str], None], *, label: str,
    ) -> LoudnessStats:
        """测一条音轨的响度（有缓存）。在后台线程里调用。"""
        try:
            stat = path.stat()
            key = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            key = None
        cached = self._align_loudness_cache.get(path)
        if key is not None and cached is not None and cached[0] == key:
            return cached[1]
        stats = measure_loudness(path, ffmpeg_dir, logger, label=label)
        if key is not None:
            self._align_loudness_cache[path] = (key, stats)
        return stats

    def _start_alignment_loudness_measurement(self, video_path: Path, audio_path: Path) -> None:
        # 还在跑的旧任务不必等：它的结果会因路径不符被丢弃。
        self._align_loudness_request = (video_path, audio_path)
        ffmpeg_dir = self._host.resolve_ffmpeg_dir()
        self.align_loudness_card.set_measurement(None, None, state=MEASURE_RUNNING)
        video_label, audio_label = _t("字幕视频音轨"), _t("原唱音源")

        def runner(logger: Callable[[str], None]) -> tuple[Path, Path, LoudnessStats, LoudnessStats]:
            video_stats = self._measure_alignment_loudness(video_path, ffmpeg_dir, logger, label=video_label)
            audio_stats = self._measure_alignment_loudness(audio_path, ffmpeg_dir, logger, label=audio_label)
            return video_path, audio_path, video_stats, audio_stats

        task = BackgroundTask(runner)
        task.log_message.connect(self._append_align_log)
        task.task_succeeded.connect(self._finish_alignment_loudness_success)
        task.task_failed.connect(self._finish_alignment_loudness_failure)
        self._register_task("align_loudness_task", task)
        task.start()

    def _loudness_paths_current(self, video_path: Path, audio_path: Path) -> bool:
        video_waveform = self.waveform_view.video_waveform
        audio_waveform = self.waveform_view.audio_waveform
        return (
            video_waveform is not None
            and audio_waveform is not None
            and video_waveform.path == video_path
            and audio_waveform.path == audio_path
        )

    @Slot(object)
    def _finish_alignment_loudness_success(self, payload: object) -> None:
        if not isinstance(payload, tuple) or len(payload) != 4:
            return
        video_path, audio_path, video_stats, audio_stats = payload
        if not self._loudness_paths_current(video_path, audio_path):
            return
        self.align_loudness_card.set_measurement(video_stats, audio_stats, state=MEASURE_READY)

    @Slot(str)
    def _finish_alignment_loudness_failure(self, message: str) -> None:
        # 失败信号不带路径：并行的旧任务失败时，只认最近一次请求且素材未变的结果。
        request = self._align_loudness_request
        if request is None or not self._loudness_paths_current(*request):
            return
        if self.align_loudness_task is not None and self.align_loudness_task is not self.sender():
            return
        self._append_align_log(_t("响度测量失败: {message}", message=message))
        self.align_loudness_card.set_measurement(None, None, state=MEASURE_FAILED, message=message)

    def _sync_alignment_loudness_target(self) -> None:
        if not hasattr(self, "align_loudness_card"):
            return
        is_video_target = self._is_align_video_target()
        self.align_loudness_card.set_target(
            video_target=is_video_target,
            keep_video_audio=is_video_target and self.align_use_video_audio_check.isChecked(),
        )

    def _on_alignment_loudness_plan_changed(self) -> None:
        if self.align_preview_process is not None and self.align_preview_process.is_running():
            self._align_loudness_preview_timer.start()

    def _restart_preview_after_loudness_change(self) -> None:
        if self.align_preview_process is not None and self.align_preview_process.is_running():
            self._restart_alignment_preview_from_playhead()

    def _auto_align_waveforms(self) -> None:
        if self.align_auto_task is not None and self.align_auto_task.isRunning():
            show_fluent_info(self, _t("当前自动对齐任务还在处理中，请稍等。"))
            return
        if self.waveform_view.video_waveform is None or self.waveform_view.audio_waveform is None:
            show_fluent_error(self, _t("请先生成波形。"))
            return

        video_start_seconds, audio_start_seconds = self.waveform_view.source_starts()
        target_track = ALIGN_TARGET_VIDEO if self._is_align_video_target() else ALIGN_TARGET_AUDIO
        self._stop_alignment_preview(log_message=False)
        self.align_analyze_button.setEnabled(False)
        self.align_auto_button.setEnabled(False)
        self.align_export_button.setEnabled(False)
        self.align_preview_button.setEnabled(False)
        self.align_progress.setRange(0, 0)
        _bind_status(self.align_status_label, "自动对齐中…", "processing")
        self._append_align_log(
            _t("自动对齐分析从当前视图左边界开始: 视频 {video_start_seconds:.3f}s，音频 {audio_start_seconds:.3f}s", video_start_seconds=video_start_seconds, audio_start_seconds=audio_start_seconds)
        )

        def runner(_logger: Callable[[str], None]) -> AutoAlignResult:
            return estimate_waveform_alignment(
                self.waveform_view.video_waveform,
                self.waveform_view.audio_waveform,
                target_track=target_track,
                video_start_seconds=video_start_seconds,
                audio_start_seconds=audio_start_seconds,
            )

        task = self._register_task("align_auto_task", BackgroundTask(runner))
        task.task_succeeded.connect(self._finish_auto_align_success)
        task.task_failed.connect(self._finish_auto_align_failure)
        task.start()

    def _finish_auto_align_success(self, payload: object) -> None:
        self.align_progress.setRange(0, 1)
        self.align_progress.setValue(1)
        self.align_analyze_button.setEnabled(True)
        if not isinstance(payload, AutoAlignResult):
            self._finish_auto_align_failure(_t("自动对齐结果无效。"))
            return
        self.waveform_view.set_offset(payload.target_offset_seconds)
        self.waveform_view.set_playhead(max(0.0, payload.media_offset_seconds), keep_visible=True)
        confidence_percent = int(round(payload.confidence * 100))
        _bind_status(self.align_status_label, "自动对齐完成，置信度 {confidence_percent}%", "success", confidence_percent=confidence_percent)
        target_label = _t("字幕视频") if self._is_align_video_target() else _t("原唱音源")
        self._append_align_log(
            _t(
                "自动对齐完成: 移动{target_label} {target_offset}，媒体相对偏移 {media_offset}，置信度 {confidence_percent}%",
                target_label=target_label,
                target_offset=format_offset(payload.target_offset_seconds),
                media_offset=format_offset(payload.media_offset_seconds),
                confidence_percent=confidence_percent,
            )
        )
        self._append_align_log(
            _t(
                "自动对齐评分: score={score:.3f}, second={second_score:.3f}, overlap={overlap_seconds:.2f}s, search=±{search_seconds:.0f}s",
                score=payload.score,
                second_score=payload.second_score,
                overlap_seconds=payload.overlap_seconds,
                search_seconds=payload.search_seconds,
            )
        )
        if payload.confidence < 0.55:
            self._append_align_log(_t("自动对齐置信度偏低，建议先试听预览再确认。"))
        self._refresh_alignment_preview_controls()

    def _finish_auto_align_failure(self, message: str) -> None:
        self.align_progress.setRange(0, 1)
        self.align_progress.setValue(0)
        self.align_analyze_button.setEnabled(True)
        _bind_status(self.align_status_label, "自动对齐失败", "error")
        self._refresh_alignment_preview_controls()
        show_fluent_error(self, message)

    def _handle_align_target_changed(self) -> None:
        target_track = ALIGN_TARGET_VIDEO if self.align_target_video_radio.isChecked() else ALIGN_TARGET_AUDIO
        self._stop_alignment_preview(log_message=False)
        self.waveform_view.set_target_track(target_track)
        self._refresh_align_target_ui()

    def _refresh_align_target_ui(self) -> None:
        is_video_target = self._is_align_video_target()
        has_waveforms = self.waveform_view.video_waveform is not None and self.waveform_view.audio_waveform is not None
        bind_text(self.align_drag_offset_radio, "移动字幕视频" if is_video_target else "移动原唱音源")
        bind_text(self.align_export_button, "导出对齐视频" if is_video_target else "导出对齐音频")
        self.align_output_resolution_combo.setEnabled(has_waveforms and is_video_target)
        self.align_output_frame_rate_combo.setEnabled(has_waveforms and is_video_target)
        self.align_use_video_audio_check.setEnabled(has_waveforms and is_video_target)
        self.align_use_video_audio_card.setEnabled(has_waveforms and is_video_target)
        self._sync_align_tail_trim_controls()
        if has_waveforms and is_video_target:
            self.align_lead_row_widget.setEnabled(True)
            self.align_encode_row_widget.setEnabled(True)
            self.align_encode_software_card.setEnabled(True)
            self.align_encode_hardware_card.setEnabled(True)
            if self._align_lead_fill_selection == LEAD_FILL_WHITE:
                self.align_lead_fill_white_radio.setChecked(True)
            elif self._align_lead_fill_selection == LEAD_FILL_FREEZE:
                self.align_lead_fill_freeze_radio.setChecked(True)
            else:
                self.align_lead_fill_black_radio.setChecked(True)
            if self._align_encode_selection == ENCODE_MODE_HARDWARE:
                self.align_encode_hardware_radio.setChecked(True)
            else:
                self.align_encode_software_radio.setChecked(True)
            self._on_offset_finalized(self.waveform_view.offset_seconds)
        else:
            if self.align_lead_fill_white_radio.isChecked():
                self._align_lead_fill_selection = LEAD_FILL_WHITE
            elif self.align_lead_fill_freeze_radio.isChecked():
                self._align_lead_fill_selection = LEAD_FILL_FREEZE
            else:
                self._align_lead_fill_selection = LEAD_FILL_BLACK
            self.align_lead_fill_group.setExclusive(False)
            self.align_lead_trim_radio.setChecked(False)
            self.align_lead_fill_black_radio.setChecked(False)
            self.align_lead_fill_white_radio.setChecked(False)
            self.align_lead_fill_freeze_radio.setChecked(False)
            self.align_lead_fill_group.setExclusive(True)

            self.align_encode_group.setExclusive(False)
            self.align_encode_software_radio.setChecked(False)
            self.align_encode_hardware_radio.setChecked(False)
            self.align_encode_group.setExclusive(True)

            self.align_lead_row_widget.setEnabled(False)
            self.align_encode_row_widget.setEnabled(False)
            self.align_encode_software_card.setEnabled(False)
            self.align_encode_hardware_card.setEnabled(False)
            self.align_head_btn_crop.setEnabled(False)
            self.align_head_btn_black.setEnabled(False)
            self.align_head_btn_white.setEnabled(False)
            self.align_head_btn_freeze.setEnabled(False)
            self._update_head_mode_buttons(None)
        if self.align_control_panel is not None:
            self.align_control_panel.setEnabled(has_waveforms)
            self.align_waveform_card.setEnabled(has_waveforms)
        self.waveform_view.setEnabled(has_waveforms)
        if hasattr(self, "align_control_placeholder"):
            self.align_control_placeholder.setVisible(not has_waveforms)
        if hasattr(self, "align_video_options_widget"):
            self.align_video_options_widget.setVisible(has_waveforms and is_video_target)
        if hasattr(self, "align_audio_offset_widget"):
            self.align_audio_offset_widget.setVisible(has_waveforms and not is_video_target)
        if hasattr(self, "align_waveform_placeholder"):
            self.align_waveform_placeholder.setVisible(not has_waveforms)
        if hasattr(self, "align_nudge_panel"):
            self.align_nudge_panel.setVisible(has_waveforms)
        if hasattr(self, "align_drag_mode_button"):
            self.align_drag_mode_button.setEnabled(has_waveforms)
        self._handle_waveform_offset_changed(self.waveform_view.offset_seconds)
        self._apply_alignment_mode_styles()

    def _handle_waveform_offset_changed(self, seconds: float) -> None:
        self.align_offset_label.setText(format_offset(seconds))
        self._refresh_align_trim_status(self.waveform_view.trim_end_seconds)
        self._refresh_alignment_export_panels()

    def _handle_playhead_changed(self, seconds: float) -> None:
        if (
            not self._suppress_preview_seek_restart
            and self.align_preview_process is not None
            and self.align_preview_process.is_running()
        ):
            self._restart_alignment_preview_from_playhead()

    def _restart_alignment_preview_from_playhead(self) -> None:
        self._start_alignment_preview()

    def _toggle_alignment_preview(self) -> None:
        if self.align_preview_process is not None and self.align_preview_process.is_running():
            self._stop_alignment_preview()
        else:
            self._start_alignment_preview()

    def _refresh_align_trim_status(self, trim_seconds: object) -> None:
        if not self._is_align_video_target():
            self.align_trim_label.setText(_t("仅在导出字幕视频时生效"))
            return

        manual_trim = trim_seconds if isinstance(trim_seconds, float) else self.waveform_view.trim_end_seconds
        parts: list[str] = []
        if manual_trim is not None:
            parts.append(_t("手动尾裁到 {manual_trim:.3f}s", manual_trim=manual_trim))
        if self.align_trim_to_audio_radio.isChecked():
            auto_trim = self._compute_video_trim_duration()
            if auto_trim is not None and self.waveform_view.audio_waveform is not None:
                parts.append(_t("自动最多保留到音频末尾 {duration:.3f}s", duration=self.waveform_view.audio_waveform.duration))
            else:
                parts.append(_t("自动尾裁已开启"))
        self.align_trim_label.setText("；".join(parts) if parts else _t("未设置"))
        self._sync_align_tail_trim_controls()

    def _sync_align_tail_trim_controls(self) -> None:
        if not hasattr(self, "align_trim_mark_button"):
            return
        has_waveforms = self.waveform_view.video_waveform is not None and self.waveform_view.audio_waveform is not None
        is_video_target = self._is_align_video_target()
        base_enabled = has_waveforms and is_video_target
        has_manual_trim = self.waveform_view.trim_end_seconds is not None
        auto_trim_enabled = self.align_trim_to_audio_radio.isChecked()
        self.align_trim_none_radio.setEnabled(base_enabled)
        self.align_trim_to_audio_radio.setEnabled(base_enabled and not has_manual_trim)
        self.align_trim_mark_button.setEnabled(base_enabled and not auto_trim_enabled)
        self.align_trim_clear_button.setEnabled(base_enabled and not auto_trim_enabled and has_manual_trim)

    def _compute_video_trim_duration(self) -> float | None:
        if not self._is_align_video_target():
            return None
        if self.waveform_view.video_waveform is None:
            return None
        base_duration = max(0.0, self.waveform_view.video_waveform.duration + self.waveform_view.offset_seconds)
        if base_duration <= 0:
            return None
        candidates = [base_duration]
        if self.waveform_view.trim_end_seconds is not None:
            candidates.append(self.waveform_view.trim_end_seconds)
        if self.align_trim_to_audio_radio.isChecked() and self.waveform_view.audio_waveform is not None:
            candidates.append(self.waveform_view.audio_waveform.duration)
        trim_duration = min(candidates)
        if trim_duration < base_duration - 0.001:
            return max(0.001, trim_duration)
        return None

    def _refresh_alignment_preview_controls(self) -> None:
        has_inputs = self._has_complete_alignment_inputs()
        has_any_inputs = self.align_video_zone.path is not None or self.align_audio_zone.path is not None
        has_waveforms = self.waveform_view.video_waveform is not None and self.waveform_view.audio_waveform is not None
        is_playing = self.align_preview_process is not None and self.align_preview_process.is_running()
        is_exporting = self._is_align_export_running()
        is_busy = (
            (self.align_analysis_task is not None and self.align_analysis_task.isRunning())
            or (self.align_auto_task is not None and self.align_auto_task.isRunning())
            or is_exporting
        )
        self.align_analyze_button.setEnabled(has_inputs and not is_playing and not is_busy)
        self.align_auto_button.setEnabled(has_waveforms and not is_playing and not is_busy)
        self.align_preview_button.setEnabled(is_playing or (has_waveforms and not is_busy))
        if is_playing:
            bind_text(self.align_preview_button, "停止")
            self.align_preview_button.setIcon(foreground_icon(FIF.PAUSE.icon()))
            bind_text(self.align_preview_button, "停止 (空格)", setter="setToolTip")
        else:
            bind_text(self.align_preview_button, "播放")
            self.align_preview_button.setIcon(foreground_icon(FIF.PLAY.icon()))
            bind_text(self.align_preview_button, "播放 (空格)", setter="setToolTip")
        self.align_export_button.setEnabled(has_waveforms and not is_playing and not is_busy)
        self.align_stop_export_button.setEnabled(is_exporting)
        if self.align_open_output_button is not None:
            self.align_open_output_button.setEnabled(has_waveforms)
        if self.align_clear_button is not None:
            self.align_clear_button.setEnabled(has_any_inputs and not is_busy)
        if self.align_jump_to_end_button is not None:
            self.align_jump_to_end_button.setEnabled(has_waveforms)
        if self.align_reset_view_button is not None:
            self.align_reset_view_button.setEnabled(has_waveforms)
        self.align_zoom_slider.setEnabled(has_waveforms)
        if hasattr(self, "align_volume_slider"):
            self.align_volume_slider.setEnabled(has_waveforms)
        if not has_inputs and not is_busy and not is_playing:
            if self.align_video_zone.path is None and self.align_audio_zone.path is not None:
                _bind_status(self.align_status_label, "还需导入字幕视频后即可生成波形")
            elif self.align_video_zone.path is not None and self.align_audio_zone.path is None:
                _bind_status(self.align_status_label, "还需导入原唱音频后即可生成波形")
            elif self.waveform_view.video_waveform is None and self.waveform_view.audio_waveform is None:
                _bind_status(self.align_status_label, "准备生成波形")
        self._sync_alignment_export_buttons()

    def _queue_alignment_preview_volume_refresh(self, _value: int) -> None:
        if hasattr(self, "_align_volume_refresh_timer"):
            self._align_volume_refresh_timer.start()

    def _apply_alignment_preview_volume(self) -> None:
        if self.align_preview_process is not None and self.align_preview_process.is_running():
            self._restart_alignment_preview_from_playhead()

    def _is_align_export_running(self) -> bool:
        return self.align_export_task is not None and self.align_export_task.isRunning()

    def _register_align_export_process(self, process: subprocess.Popen | None) -> None:
        self._align_export_process = process

    def _cleanup_incomplete_align_exports(self) -> None:
        completed = set(self._align_export_completed_outputs)
        for path in self._align_export_expected_outputs:
            if path in completed or not path.exists():
                continue
            try:
                path.unlink()
                self._append_align_log(_t("已清理未完成的输出文件: {path}", path=path))
            except OSError as exc:
                self._append_align_log(_t("清理未完成的输出文件失败: {path} ({exc})", path=path, exc=exc))

    def _reset_align_export_state(self) -> None:
        self._align_export_cancel_requested = False
        self._align_export_process = None
        self._align_export_expected_outputs = []
        self._align_export_completed_outputs = []
        self._align_export_handoff_context = None

    def _stop_alignment_export(self) -> None:
        if not self._is_align_export_running():
            return
        if not self._align_export_cancel_requested:
            self._align_export_cancel_requested = True
            _bind_status(self.align_status_label, "正在停止导出…")
            self._append_align_log(_t("正在停止导出…"))
        process = self._align_export_process
        if process is not None:
            terminate_process(process)

    def _is_align_video_target(self) -> bool:
        return self.align_target_video_radio.isChecked()

    def _start_alignment_preview(self) -> None:
        if self.waveform_view.video_waveform is None or self.waveform_view.audio_waveform is None:
            show_fluent_error(self, _t("请先生成波形并完成对齐。"))
            return
        try:
            video_path, audio_path, ffmpeg_dir = self._validate_alignment_inputs()
        except ProcessingError as exc:
            show_fluent_error(self, localized_processing_message(exc))
            return

        self._stop_alignment_preview(log_message=False)
        target_track = ALIGN_TARGET_VIDEO if self._is_align_video_target() else ALIGN_TARGET_AUDIO
        preview_start_seconds = self.waveform_view.playhead_seconds
        volume_percent = self.align_volume_slider.value() if hasattr(self, "align_volume_slider") else 50
        try:
            ffmpeg_path = find_tool("ffmpeg.exe", ffmpeg_dir)
            ffplay_path = find_tool("ffplay.exe", ffmpeg_dir)
            ffmpeg_command = build_alignment_preview_command(
                ffmpeg_path=ffmpeg_path,
                video_path=video_path,
                audio_path=audio_path,
                offset_seconds=self.waveform_view.offset_seconds,
                target_track=target_track,
                preview_start_seconds=preview_start_seconds,
                gain_plan=self.align_loudness_card.gain_plan(),
                solo_track=self.align_loudness_card.preview_solo(),
            )
            ffplay_command = [
                ffplay_path,
                "-hide_banner",
                "-loglevel",
                "error",
                "-nodisp",
                "-autoexit",
                "-volume",
                str(max(0, min(100, int(volume_percent)))),
                "-i",
                "pipe:0",
            ]
            ffmpeg_process = subprocess.Popen(
                ffmpeg_command,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                **_build_subprocess_kwargs(),
            )
            assert ffmpeg_process.stdout is not None
            try:
                ffplay_process = subprocess.Popen(
                    ffplay_command,
                    stdin=ffmpeg_process.stdout,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **_build_subprocess_kwargs(),
                )
            except Exception:
                ffmpeg_process.terminate()
                raise
            finally:
                ffmpeg_process.stdout.close()
            self._append_align_log(_t("预览音量: {volume}%", volume=int(volume_percent)))
            self.align_preview_process = AlignmentPreviewProcess(
                ffmpeg_process=ffmpeg_process,
                ffplay_process=ffplay_process,
            )
        except Exception as exc:  # noqa: BLE001
            self.align_preview_process = None
            self._append_align_log(_t("播放预览失败: {exc}", exc=exc))
            show_fluent_error(self, _t("播放预览失败:\n{exc}", exc=exc))
            self._refresh_alignment_preview_controls()
            return

        self.align_preview_started_at = time.monotonic()
        self.align_preview_start_seconds = preview_start_seconds
        _bind_status(self.align_status_label, "正在播放预览", "processing")
        self.preview_timer.start()
        self._refresh_alignment_preview_controls()

    def _stop_alignment_preview(self, *, log_message: bool = True) -> None:
        process = self.align_preview_process
        if process is not None:
            process.stop()
            self.align_preview_process = None
            if log_message:
                self._append_align_log(_t("播放预览已停止"))
        self.preview_timer.stop()
        self.align_preview_started_at = 0.0
        self.align_preview_start_seconds = 0.0
        self._refresh_alignment_preview_controls()

    def _poll_alignment_preview(self) -> None:
        process = self.align_preview_process
        if process is None:
            self.preview_timer.stop()
            self._refresh_alignment_preview_controls()
            return
        if process.is_running():
            elapsed = time.monotonic() - self.align_preview_started_at
            self._suppress_preview_seek_restart = True
            try:
                self.waveform_view.set_playhead(self.align_preview_start_seconds + elapsed, keep_visible=True)
            finally:
                self._suppress_preview_seek_restart = False
            return
        self.preview_timer.stop()
        self.align_preview_process = None
        self.align_preview_started_at = 0.0
        self.align_preview_start_seconds = 0.0
        _bind_status(self.align_status_label, "预览播放结束")
        self._append_align_log(_t("播放预览结束"))
        self._refresh_alignment_preview_controls()

    def _resolve_alignment_output_dir(self, video_path: Path) -> Path:
        custom_dir = (
            self.align_output_custom_dir_text
            if self.align_output_dir_mode_value == ALIGN_OUTPUT_DIR_CUSTOM
            else None
        )
        original = export_naming.resolve_output_dir(video_path, custom_dir=custom_dir)
        return current_project_folder().output_dir(ALIGNMENT_OUTPUT_KEY, original) or original

    def _render_alignment_output_path(
        self,
        *,
        video_path: Path,
        audio_path: Path,
        is_video_target: bool,
    ) -> Path:
        video_template, audio_template = self._resolve_alignment_name_templates(require_valid=True)
        return export_naming.render_output_path(
            template=video_template if is_video_target else audio_template,
            video_path=video_path,
            audio_path=audio_path,
            extension=".mp4" if is_video_target else ".wav",
            label=_t("对齐后视频") if is_video_target else _t("对齐后音频"),
            output_dir=self._resolve_alignment_output_dir(video_path),
        )

    def _start_aligned_export(self) -> None:
        if self.align_export_task is not None and self.align_export_task.isRunning():
            show_fluent_info(self, _t("当前导出任务还在处理中，请稍等。"))
            return
        if self.waveform_view.video_waveform is None or self.waveform_view.audio_waveform is None:
            show_fluent_error(self, _t("请先生成波形并完成对齐。"))
            return
        try:
            video_path, audio_path, ffmpeg_dir = self._validate_alignment_inputs()
            is_video_target = self._is_align_video_target()
            initial_path = self._render_alignment_output_path(
                video_path=video_path,
                audio_path=audio_path,
                is_video_target=is_video_target,
            )
            output_kind = _t("对齐视频") if is_video_target else _t("对齐音频")
            if is_video_target:
                output_path_text, _ = QFileDialog.getSaveFileName(
                    self,
                    _t("导出对齐视频"),
                    str(initial_path),
                    _t("MP4 视频 (*.mp4);;Matroska 视频 (*.mkv);;所有文件 (*.*)"),
                )
            else:
                output_path_text, _ = QFileDialog.getSaveFileName(
                    self,
                    _t("导出对齐音频"),
                    str(initial_path),
                    _t("WAV 音频 (*.wav);;所有文件 (*.*)"),
                )
        except ProcessingError as exc:
            show_fluent_error(self, localized_processing_message(exc))
            return

        if not output_path_text:
            return
        output_path = Path(output_path_text).expanduser()
        if output_path.parent != initial_path.parent:
            current_project_folder().remember_manual_output(ALIGNMENT_OUTPUT_KEY, output_path.parent)
        offset_seconds = self.waveform_view.offset_seconds
        encode_mode = self._current_alignment_encode_mode()
        if self.align_lead_fill_white_radio.isChecked():
            lead_fill_color = LEAD_FILL_WHITE
        elif self.align_lead_fill_freeze_radio.isChecked():
            lead_fill_color = LEAD_FILL_FREEZE
        else:
            lead_fill_color = LEAD_FILL_BLACK
        video_output = self._current_alignment_output()
        use_source_video_audio = self.align_use_video_audio_check.isChecked() if is_video_target else False
        video_trim_duration = self._compute_video_trim_duration() if is_video_target else None
        loudness_card = self.align_loudness_card
        loudness_card.set_target(video_target=is_video_target, keep_video_audio=use_source_video_audio)
        gain_plan = loudness_card.gain_plan()
        loudness_inputs_missing = loudness_card.needs_measurement()
        # 在界面线程里定格当前的模式与手动值；补测时在后台线程按它重算增益。
        loudness_planner = loudness_card.planner()
        self._align_export_cancel_requested = False
        self._align_export_process = None
        self._align_export_expected_outputs = [output_path]
        self._align_export_completed_outputs = []
        self._align_export_handoff_context = (
            is_video_target,
            video_path,
            audio_path,
            output_kind,
        )

        self._stop_alignment_preview(log_message=False)
        self.align_analyze_button.setEnabled(False)
        self.align_auto_button.setEnabled(False)
        self.align_export_button.setEnabled(False)
        self.align_preview_button.setEnabled(False)
        self.align_progress.setRange(0, 0)
        _bind_status(self.align_status_label, "导出中…", "processing")

        def runner(logger: Callable[[str], None]) -> list[Path]:
            outputs: list[Path] = []
            plan = gain_plan
            if loudness_inputs_missing:
                # 测量还没跑完（或失败过）：导出前补测，避免手动增益在不知道峰值时直接削波。
                plan = loudness_planner(
                    self._measure_alignment_loudness(video_path, ffmpeg_dir, logger, label=_t("字幕视频音轨")),
                    self._measure_alignment_loudness(audio_path, ffmpeg_dir, logger, label=_t("原唱音源")),
                )
            if is_video_target:
                outputs.append(
                    export_aligned_video(
                        video_path=video_path,
                        audio_path=audio_path,
                        output_path=output_path,
                        offset_seconds=offset_seconds,
                        ffmpeg_dir=ffmpeg_dir,
                        logger=logger,
                        should_cancel=lambda: self._align_export_cancel_requested,
                        on_process_started=self._register_align_export_process,
                        encode_mode=encode_mode,
                        lead_fill_color=lead_fill_color,
                        output=video_output,
                        output_duration_seconds=video_trim_duration,
                        use_source_video_audio=use_source_video_audio,
                        gain_plan=plan,
                    )
                )
                self._align_export_completed_outputs.append(outputs[-1])
            else:
                outputs.append(
                    export_aligned_audio(
                        audio_path=audio_path,
                        output_path=output_path,
                        offset_seconds=offset_seconds,
                        ffmpeg_dir=ffmpeg_dir,
                        logger=logger,
                        should_cancel=lambda: self._align_export_cancel_requested,
                        on_process_started=self._register_align_export_process,
                        gain_plan=plan,
                    )
                )
                self._align_export_completed_outputs.append(outputs[-1])
            return outputs

        task = self._register_task("align_export_task", BackgroundTask(runner))
        task.log_message.connect(self._append_align_log)
        # Connect to bound QObject methods so Qt queues completion back to this
        # window's GUI thread. A lambda runs in BackgroundTask's worker thread
        # and would make the modal handoff dialog visible but unresponsive.
        task.task_succeeded.connect(self._finish_aligned_export_success)
        task.task_failed.connect(self._finish_aligned_export_failure)
        task.start()
        self._refresh_alignment_preview_controls()

    @Slot(object)
    def _finish_aligned_export_success(self, output_paths: object) -> None:
        context = self._align_export_handoff_context
        if context is None:
            self._finish_aligned_export(True, "", output_paths, _t("对齐文件"))
            return
        is_video_target, video_path, audio_path, output_kind = context
        self._finish_aligned_export(
            True,
            "",
            output_paths,
            output_kind,
            is_video_target=is_video_target,
            source_video_path=video_path,
            source_audio_path=audio_path,
        )

    @Slot(str)
    def _finish_aligned_export_failure(self, message: str) -> None:
        context = self._align_export_handoff_context
        output_kind = context[3] if context is not None else _t("对齐文件")
        self._finish_aligned_export(False, message, None, output_kind)

    def _finish_aligned_export(
        self,
        success: bool,
        message: str,
        output_paths: object,
        output_kind: str,
        *,
        is_video_target: bool | None = None,
        source_video_path: Path | None = None,
        source_audio_path: Path | None = None,
    ) -> None:
        was_cancelled = self._align_export_cancel_requested
        self._align_export_process = None
        self.align_progress.setRange(0, 1)
        self.align_progress.setValue(1 if success and not was_cancelled else 0)
        self.align_analyze_button.setEnabled(True)
        if was_cancelled:
            self._cleanup_incomplete_align_exports()
            _bind_status(self.align_status_label, "导出已停止")
            self._refresh_alignment_preview_controls()
            self._reset_align_export_state()
            self._append_align_log(_t("导出任务已终止，未完成的输出文件已清理。"))
            return
        _bind_status(self.align_status_label, "导出完成" if success else "导出失败", "success" if success else "error")
        self._refresh_alignment_preview_controls()
        self._reset_align_export_state()
        if success and isinstance(output_paths, list):
            exported_paths = [Path(path) for path in output_paths]
            if not exported_paths:
                return
            resolved_target = (
                self._is_align_video_target()
                if is_video_target is None
                else is_video_target
            )
            self._offer_alignment_handoff(
                is_video_target=resolved_target,
                output_path=exported_paths[-1],
                source_video_path=(
                    source_video_path
                    if source_video_path is not None
                    else getattr(getattr(self, "align_video_zone", None), "path", None)
                ),
                source_audio_path=(
                    source_audio_path
                    if source_audio_path is not None
                    else getattr(getattr(self, "align_audio_zone", None), "path", None)
                ),
            )
            return
        self._append_align_log(_t("导出失败: {message}", message=message))
        show_fluent_error(self, message)

    def _offer_alignment_handoff(
        self,
        *,
        is_video_target: bool,
        output_path: Path,
        source_video_path: Path | None,
        source_audio_path: Path | None,
    ) -> None:
        dialog = AlignmentHandoffDialog(
            is_video_target=is_video_target,
            output_path=output_path,
            parent=self,
        )
        self._alignment_handoff_dialog = dialog
        self._alignment_handoff_payload = (
            is_video_target,
            output_path,
            source_video_path,
            source_audio_path,
        )
        dialog.accepted.connect(self._apply_alignment_handoff)
        dialog.finished.connect(self._clear_alignment_handoff_dialog)
        # Keep this confirmation modeless. The previous full-window Fluent
        # mask disabled the workbench (including its title-bar close button)
        # and could then fail to receive input itself on Windows.
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    @Slot()
    def _apply_alignment_handoff(self) -> None:
        dialog = self._alignment_handoff_dialog
        payload = self._alignment_handoff_payload
        if dialog is None or payload is None:
            return
        is_video_target, output_path, source_video_path, source_audio_path = payload
        send_to_subtitle, send_to_hires = dialog.selections()

        if send_to_subtitle:
            background_path = output_path if is_video_target else source_video_path
            if background_path is not None:
                path = Path(background_path)

                def deliver_background():
                    if self._host.set_subtitle_background_video(path):
                        self._host.notify_handoff(
                            _t("背景素材已交给字幕渲染"),
                            _t("「{name}」已放入第 5 步字幕视频生成。", name=path.name),
                        )

                if hasattr(self._host, "when_subtitle_ready"):
                    self._host.when_subtitle_ready(deliver_background)
                else:
                    deliver_background()

        if send_to_hires:
            vocal_path = source_audio_path if is_video_target else output_path
            if vocal_path is not None:
                self._host.set_on_vocal_path(Path(vocal_path))
                self._host.notify_handoff(
                    _t("原唱音源已交给 Hi-Res"),
                    _t("「{name}」已放入第 6 步 Hi-Res 混流的原唱卡。", name=Path(vocal_path).name),
                )

    @Slot(int)
    def _clear_alignment_handoff_dialog(self, _result: int) -> None:
        self._alignment_handoff_dialog = None
        self._alignment_handoff_payload = None

    def _clear_alignment_inputs(self) -> None:
        if (
            (self.align_analysis_task is not None and self.align_analysis_task.isRunning())
            or (self.align_auto_task is not None and self.align_auto_task.isRunning())
            or (self.align_export_task is not None and self.align_export_task.isRunning())
        ):
            show_fluent_info(self, _t("当前对齐任务还在处理中，请稍等。"))
            return
        self._stop_alignment_preview(log_message=False)
        self.align_video_zone.clear_path()
        self.align_audio_zone.clear_path()
        self.align_log.clear()
        self.waveform_view.clear()
        self._refresh_media_info_labels()
        self._refresh_align_target_ui()
        self._refresh_alignment_preview_controls()
        _bind_status(self.align_status_label, "准备生成波形")

    def reset_workflow_state(self) -> None:
        if self.is_busy():
            raise RuntimeError("waveform alignment is busy")
        self._clear_alignment_inputs()

    def _open_align_output_dir(self) -> None:
        video_path = self.align_video_zone.path
        source_path = video_path or self.align_audio_zone.path
        if source_path is None:
            show_fluent_info(self, _t("请先选择文件。"))
            return
        try:
            output_dir = self._resolve_alignment_output_dir(video_path) if video_path is not None else source_path.parent
        except ProcessingError as exc:
            show_fluent_error(self, localized_processing_message(exc))
            return
        output_dir.mkdir(parents=True, exist_ok=True)
        open_in_explorer(output_dir)
