"""QGraphicsScene-based subtitle preview path.

The background video is handled by ``QGraphicsVideoItem`` and the subtitles by
a transparent ``QGraphicsItem`` on top. The subtitle item shows frames from the
Skia worker, or steps aside for the Skia quick view when it is active.
"""

from __future__ import annotations

from krok_helper.subtitle_render.frontend.widgets.text import t

from dataclasses import replace
from itertools import chain
import logging
import os
import time
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import (
    QEvent,
    QRectF,
    QSize,
    QSizeF,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFontMetrics,
    QImage,
    QPainter,
    QPen,
    QPixmap,
    QTransform,
)
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtMultimediaWidgets import QGraphicsVideoItem
from PyQt6.QtWidgets import (
    QGraphicsItem,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QWidget,
)

from krok_helper.qt_audio import follow_default_audio_output
from krok_helper.subtitle_render.frontend.preview.media_player import PreviewMediaPlayer
from krok_helper.subtitle_render.frontend.preview.preview_options import gpu_preview_enabled
from krok_helper.subtitle_render.frontend.preview.preview_quality import (
    DEFAULT_PREVIEW_QUALITY,
    normalize_preview_quality,
    preview_quality_render_scale,
)
from krok_helper.subtitle_render.frontend.preview.skia_async import SkiaAsyncSubtitleRenderer
from krok_helper.subtitle_render.native.skia_backend import SkiaSelection
from krok_helper.subtitle_render.frontend.preview.preview_media import (
    decode_background_image,
    protect_preview_source,
    qt_playback_source,
    unprotect_preview_source,
)
from krok_helper.subtitle_render.frontend.preview.roll_preview import RollPreviewController
from krok_helper.subtitle_render.domain.roll import RollTimelinePlan, roll_layer_alphas
from krok_helper.subtitle_render.frontend.widgets.theme import palette, stage_bg, themed
from krok_helper.subtitle_render.domain.background import (
    BackgroundSource,
    background_sequence_frame_path,
)
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.domain.models import Style


_log = logging.getLogger(__name__)

_VIDEO_SEEK_TOLERANCE_MS = 80
"""Small playback drift allowed before forcing the preview video position."""

_ASYNC_PLAYBACK_STALE_TOLERANCE_MS = 120
"""Late subtitle frames accepted while video playback is advancing."""

_ASYNC_PAUSED_STALE_TOLERANCE_MS = 9
"""暂停态收帧容差（≥ 半个 60fps 帧间隔 8.3ms）。

GPU 预览渲染器把请求时刻吸附到 60fps 帧键网格后按吸附值回帧（最大偏
半格），画布侧的媒体原始毫秒与回帧时间戳不可能严格相等。暂停态若仍要求
严格相等，当前位帧会被全部丢弃，「字幕渲染中」徽标等不到收帧而无限计时。
相邻帧键至少相隔一个帧间隔（16.7ms），容差取 9ms 不会误收邻键过期帧。
"""

_VIDEO_EDGE_OVERSCAN_PX = 4
"""旧 cover 视频铺满时代的防边缘细缝外扩；视频改 contain 加黑边后不再使用。"""
"""Small scene-space bleed to cover native video edge underdraw while playing."""

_RESIZE_RENDER_DEBOUNCE_MS = 150
"""Keep the previous subtitle frame visible until an interactive resize settles."""

_RENDER_BUSY_DELAY_S = 0.25
"""请求派发后持续无新帧到达超过该时长才显示徽标，避免快速渲染时闪烁。"""

_RENDER_BUSY_POLL_MS = 120
"""徽标可见性/文本的轮询周期。"""

_RENDER_DURATION_HISTORY_MAX = 5
"""参与「预计还需」估算的最近慢渲染耗时样本数（取中位数，抗单次抖动）。"""

_RENDER_PROGRESS_STALL_S = 1.0
"""进度事件停驻超过该时长视为进入无刻度等待（sidecar 场景构建/首帧实现），
徽标撤掉冻结的百分比，只显示阶段无关的倒计时。"""



class _RenderBusyBadge(QWidget):
    """预览画布角落的「字幕渲染」徽标：半透明 pill + 阶段/百分比文本。

    纯覆盖层：不拦截鼠标（穿透到预览区），主题无关（舞台区恒为深色）。
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._text = ""
        self.setVisible(False)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_status(self, text: str) -> None:
        if text != self._text:
            self._text = text
            self.updateGeometry()
            self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        metrics = QFontMetrics(self.font())
        return QSize(metrics.horizontalAdvance(self._text) + 30, metrics.height() + 14)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(14, 16, 22, 210))
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.drawRoundedRect(rect, self.height() / 2.0, self.height() / 2.0)
        painter.setPen(QColor("#E8EAF0"))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._text)


class SubtitleGraphicsItem(QGraphicsItem):
    """Transparent subtitle layer placed above the video item.

    It only blits the latest frame rendered by the Skia worker; nothing is
    rasterized on the GUI thread.
    """

    def __init__(
        self,
        width: int,
        height: int,
        parent: Optional[QGraphicsItem] = None,
        on_painted: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._width = max(int(width), 1)
        self._height = max(int(height), 1)
        self._track: Optional[TimingTrack] = None
        self._extra_tracks: list[TimingTrack] = []
        self._style: Style = Style()
        self._on_painted = on_painted
        self._async_image: Optional[QImage] = None

    # ------------------------------------------------------------------ Qt API

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(0, 0, self._width, self._height)

    def paint(self, painter: QPainter, option, widget: Optional[QWidget] = None) -> None:  # noqa: N802, ARG002
        # 同一帧可能因视频区重绘被重复 blit；新帧计数在 set_async_image。
        if self._async_image is not None and not self._async_image.isNull():
            painter.drawImage(0, 0, self._async_image)

    def set_async_image(self, image: QImage) -> None:
        """GUI 线程：收到 worker 渲染好的帧 → 存最新 + 触发一次廉价 blit 重绘。"""
        self._async_image = image
        # worker 产出一帧新字幕 = 一次真实的字幕预览渲染（FPS 的真实来源，不含重 blit）。
        if self._on_painted is not None:
            self._on_painted()
        self.update()

    def clear_async_image(self) -> None:
        if self._async_image is None:
            return
        self._async_image = None
        self.update()

    # ------------------------------------------------------------------ public

    def set_track(self, track: Optional[TimingTrack]) -> None:
        self._track = track

    def set_extra_tracks(self, tracks: list[TimingTrack]) -> None:
        self._extra_tracks = list(tracks)

    def set_style(self, style: Style) -> None:
        self._style = style

    def set_output_size(self, width: int, height: int) -> None:
        w = max(int(width), 1)
        h = max(int(height), 1)
        if (w, h) == (self._width, self._height):
            return
        self.prepareGeometryChange()
        self._width = w
        self._height = h
        self.update()


class PreviewGraphicsView(QGraphicsView):
    """Graphics View preview with native video plus the Skia subtitle layer."""

    framePainted = Signal()
    previewPendingChanged = Signal(bool)
    gpuFallback = Signal(str)
    skiaFallback = Signal(str)
    skiaOmitted = Signal(str)
    """Skia 省略了画不出的内容时 emit 已本地化的说明。"""
    renderBackendChanged = Signal(str)
    """实际渲染后端翻转或渲染器切换时 emit 用户可见标签（GPU / CPU）。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("PreviewGraphicsView")
        self._live_preview = True
        self._preview_pending = False
        self._target_pending = False
        self._quick_preview = None
        self._quick_canvas_factory = None
        self._quick_preview_enabled = False
        self._quick_preview_fps = 60
        self._font_preparation_timer = None
        self.destroyed.connect(lambda: self._stop_async_renderer())
        self.setMinimumHeight(240)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        # QGraphicsView 默认 acceptDrops=True，会吞掉拖拽事件，导致预览被填充后无法
        # 再往播放区拖入新视频。关掉它（连同 viewport），让拖拽冒泡到外层 DropPanel。
        self.setAcceptDrops(False)
        self.viewport().setAcceptDrops(False)

        self._output_w = 1920
        self._output_h = 1080

        scene = QGraphicsScene(self)
        scene.setSceneRect(0, 0, self._output_w, self._output_h)
        self.setScene(scene)
        self._scene = scene

        self._background_source = BackgroundSource()

        # 视图外框、视图背景、场景背景三者全部用同一个舞台底色——否则视频四周会露出
        # 一圈深浅不一的细黑边（场景底色 #101010 与外框 stage_bg 撞色）。随主题刷新。
        def _stage_style() -> str:
            color = stage_bg()
            scene.setBackgroundBrush(QBrush(QColor(color)))
            self.setBackgroundBrush(QBrush(QColor(color)))
            return (
                f"#PreviewGraphicsView {{ background: {color}; "
                "border: 0; border-radius: 0; }"
            )

        themed(self, _stage_style)

        self._video_item = QGraphicsVideoItem()
        # contain 语义：等比缩小完整放入 item，不足处露出下方纯黑底矩形
        # （与导出 pad=...:color=black 严格一致）。视频素材与输出画面比例
        # 不同时只加黑边，不做铺满裁切。
        self._video_item.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
        # 前黑/后黑分段背景层 z：前黑 0 / 主段 1 / 后黑 2 / 白闪 3（见
        # RollPreviewController），字幕恒 10。
        self._video_item.setZValue(1)
        scene.addItem(self._video_item)
        self._fit_video_item_to_scene()

        # 背景底矩形：画布最底层的着色层，与导出的图层顺序一一对应——
        # 图片底色与图片透明度分开，前后黑转场仍控制整个主段。
        # 不用场景底色承载纯色：实测 view 的 QSS background 会整体盖住
        # scene backgroundBrush，纯色永远显示不出来。
        self._letterbox_rect = QGraphicsRectItem()
        self._letterbox_rect.setPen(QPen(Qt.PenStyle.NoPen))
        self._letterbox_rect.setZValue(-1)
        scene.addItem(self._letterbox_rect)
        self._main_backdrop = QGraphicsRectItem()
        self._main_backdrop.setPen(QPen(Qt.PenStyle.NoPen))
        self._main_backdrop.setZValue(0.5)
        scene.addItem(self._main_backdrop)
        self._update_letterbox_rect()

        self._image_item = QGraphicsPixmapItem()
        self._image_item.setZValue(1)
        self._image_item.setVisible(False)
        scene.addItem(self._image_item)

        from PyQt6.QtWidgets import QGraphicsItemGroup, QGraphicsOpacityEffect
        self._main_background_group = QGraphicsItemGroup()
        scene.addItem(self._main_background_group)
        self._main_background_group.setZValue(1)
        self._main_background_opacity = QGraphicsOpacityEffect()
        self._main_background_opacity.setOpacity(1.0)
        self._main_background_group.setGraphicsEffect(self._main_background_opacity)
        for item in (self._main_backdrop, self._video_item, self._image_item):
            self._main_background_group.addToGroup(item)

        self._subtitle_item = SubtitleGraphicsItem(
            self._output_w,
            self._output_h,
            on_painted=self.framePainted.emit,
        )
        self._subtitle_item.setZValue(10)
        scene.addItem(self._subtitle_item)

        # 前黑/后黑分段背景（含过渡透明度与段音频）；plan 未激活时零成本。
        self._roll_preview = RollPreviewController(scene, self)
        self._roll_plan: Optional[RollTimelinePlan] = None

        self._video_path: Optional[Path] = None
        from .gif_frames import GifFrames
        from .image_effects import ImageEffectFrames

        self._background_frame_key = None
        self._gif = GifFrames(self)
        self._gif.ready.connect(self._refresh_background_image)
        self._effects = ImageEffectFrames(self)
        self._effects.ready.connect(self._refresh_background_image)
        self._background_pixmap_cache: dict[Path, QPixmap] = {}
        # 背景图解码走注入的后台加载器（QImage 可在工作线程解码，QPixmap 只在
        # GUI 线程由 QImage 转换）。未注入时退回同步解码。
        self._image_loader: Optional[Callable[[Path, Callable[[object], None]], None]] = None
        self._background_image_generation: int = 0
        self._background_image_inflight: Optional[Path] = None
        self._video_playing: bool = False
        self._t_ms: int = 0
        self._duration_ms: int = 0
        self._audio_visualizer: Optional[dict] = None
        self._visualizer_only_track = TimingTrack()
        self._preview_quality = DEFAULT_PREVIEW_QUALITY

        self._resize_render_timer = QTimer(self)
        self._resize_render_timer.setSingleShot(True)
        self._resize_render_timer.setInterval(_RESIZE_RENDER_DEBOUNCE_MS)
        self._resize_render_timer.timeout.connect(self._refresh_async_target)
        self._video_player: Optional[QMediaPlayer] = None
        self._video_audio_out: Optional[QAudioOutput] = None
        # 单播放器统一：use_external_player 后视频由共享 controller 驱动，
        # 本视图不再自建/seek 视频 player；set_time 只驱动字幕层。None → 旧自建路径不变。
        self._external_player = None

        # 字幕在 Skia worker 里栅格化，GUI 线程只 blit。
        self._async_renderer: Optional[SkiaAsyncSubtitleRenderer] = None
        # 最近一次 set_style 附带的局部重排 scope（None = 全量），
        # 供 _refresh_async_state 透传给 worker 的 configure。
        self._style_relayout_scope: Optional[str] = None
        # 渲染忙碌徽标状态：_render_pending_since 记录「最近一次派发请求后尚未
        # 收到可接受新帧」这一连续无帧区间的起点（播放期每次 tick 都派发请求，
        # 但帧正常到达时区间被频繁闭合，时长永远低于显示阈值 → 不闪烁；worker
        # 卡住/整轨重排时区间持续增长 → 徽标出现并跟随进度事件更新文本）。
        self._render_busy_badge = _RenderBusyBadge(self)
        self._render_pending_since: Optional[float] = None
        self._render_progress_percent: Optional[int] = None
        self._render_progress_label: Optional[str] = None
        self._render_progress_at: Optional[float] = None
        self._render_duration_history: list[float] = []
        self._render_busy_timer = QTimer(self)
        self._render_busy_timer.setInterval(_RENDER_BUSY_POLL_MS)
        self._render_busy_timer.timeout.connect(self._update_render_busy_badge)
        gpu = gpu_preview_enabled()
        _log.info("初始化预览渲染器: renderer=SkiaAsyncSubtitleRenderer gpu_preview=%s", gpu)
        self._start_async_renderer(gpu)

    def _start_async_renderer(self, gpu_enabled: bool) -> None:
        self._async_renderer = SkiaAsyncSubtitleRenderer(
            self._output_w, self._output_h, self, gpu_enabled=gpu_enabled
        )
        self._connect_async_frame_signal()
        self._connect_render_progress_signal()
        self._connect_backend_mode_signal()
        self._connect_skia_error_signal()
        self._refresh_async_target()

    # ------------------------------------------------------------------ Qt API

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if self.uses_skia_quick_preview:
            self._quick_preview.resize()
        self._fit_scene_to_view()
        self._layout_render_badge()
        # fitInView immediately scales the scene, including the last completed
        # subtitle image.  Defer the expensive sharp rerender until the drag
        # settles instead of rebuilding the native scene for every mouse move.
        self._resize_render_timer.start()

    def event(self, ev):  # noqa: N802
        # 窗口被拖到缩放比例（DPR）不同的显示器时不会触发 resizeEvent，
        # 若不刷新渲染目标，字幕层会按旧物理分辨率渲染再被拉伸 → 整体发虚。
        if ev.type() == QEvent.Type.DevicePixelRatioChange:
            self._fit_scene_to_view()
            self._resize_render_timer.stop()
            self._refresh_async_target()
        return super().event(ev)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._fit_scene_to_view()
        self._resize_render_timer.stop()
        self._refresh_async_target()

    def hideEvent(self, event):  # noqa: N802
        super().hideEvent(event)
        self._resize_render_timer.stop()

    def closeEvent(self, event):  # noqa: N802
        self._effects.clear()
        if self.uses_skia_quick_preview:
            self._quick_preview.deactivate()
        self._stop_async_renderer()
        super().closeEvent(event)

    # ------------------------------------------------------------------ public

    def set_track(self, track: Optional[TimingTrack]) -> None:
        self._subtitle_item.set_track(track)
        if track is None:
            # 空轨的请求不会有帧回来，直接闭合忙碌区间，避免徽标悬死。
            self._note_frame_delivered()
        self._subtitle_changed()

    def set_extra_tracks(self, tracks: list[TimingTrack]) -> None:
        """副字幕源（N3 多歌词文件）：与主轨同帧叠绘。"""
        self._subtitle_item.set_extra_tracks(tracks)
        self._subtitle_changed()

    def set_style(self, style: Style, *, relayout_scope: str | None = None) -> None:
        """样式变化后重渲当前帧。

        所有属性编辑统一发送完整场景并重建布局计划，包括角色配色和
        注音覆盖，避免局部更新残留旧逐字符/注音派生数据。
        """
        self._subtitle_item.set_style(style)
        # Scope is only an optimization hint. Even paint edits can change role
        # appearance and derived per-character/ruby state; do not retain any
        # part of the previous scene when applying property-card edits.
        self._style_relayout_scope = None
        self._subtitle_changed()

    def set_duration(self, duration_ms: int) -> None:
        normalized = max(int(duration_ms), 0)
        if normalized == self._duration_ms:
            return
        self._duration_ms = normalized
        self._subtitle_changed()

    def set_audio_visualizer(self, scene: Optional[dict]) -> None:
        """音频可视化场景描述（:meth:`VisualizerScene.to_ir`）；None = 不画。"""
        if scene == self._audio_visualizer:
            return
        appears_or_goes = scene is None or self._audio_visualizer is None
        self._audio_visualizer = scene
        if appears_or_goes:
            self._subtitle_changed()
        elif not self._defer_subtitles():
            # The shown picture stays until the next one is ready; clearing it for every
            # step of a dragged number would make the preview flash.
            self._submit_subtitles()

    @property
    def preview_pending(self) -> bool:
        return self._preview_pending

    def set_live_preview(self, enabled: bool) -> None:
        self._live_preview = enabled
        if enabled:
            self.refresh_pending_preview()

    def _defer_subtitles(self) -> bool:
        # Store the latest inputs, but keep the displayed image and avoid both
        # font preparation and scene submission until the user asks for them.
        if self._live_preview or self._video_playing or self._track is None:
            return False
        if not self._preview_pending:
            self._cancel_font_preparation()
            self._note_frame_delivered()
            self._preview_pending = True
            self.previewPendingChanged.emit(True)
        return True

    def _subtitle_changed(self) -> None:
        if self._defer_subtitles():
            return
        self._subtitle_item.clear_async_image()
        self._submit_subtitles()

    def refresh_pending_preview(self) -> None:
        if self._preview_pending:
            self._submit_subtitles()

    def _submit_subtitles(self) -> None:
        if self._preview_pending:
            self._preview_pending = False
            self.previewPendingChanged.emit(False)
        if self._target_pending:
            self._target_pending = False
            self._refresh_async_target(submitting=True)
        self._refresh_async_state()

    def _set_quick_preview_enabled(self, enabled: bool) -> None:
        if self._quick_preview is None:
            return
        self._quick_preview_enabled = enabled
        self._update_quick_preview()
        self._refresh_async_target()
        if not self._preview_pending:
            self._refresh_async_state()

    def set_gpu_preview_enabled(self, enabled: bool) -> bool:
        """Switch the Skia worker between its GPU and Raster targets at runtime."""
        renderer = self._async_renderer
        if renderer is not None and renderer.selection == SkiaSelection.from_environment(gpu_enabled=enabled):
            return True
        self._stop_async_renderer()
        _log.info("预览渲染器切换: Skia gpu=%s", enabled)
        self._start_async_renderer(enabled)
        self._ensure_quick_preview()
        self._update_quick_preview()
        self._async_renderer.set_playing(self._video_playing)
        # The target set while starting went to the worker; once the direct
        # preview is active again it needs its own target to produce frames.
        self._refresh_async_target()
        if not self._preview_pending:
            self._refresh_async_state()
        self.renderBackendChanged.emit(self.render_backend_label())
        return True

    def set_preview_quality(self, quality: object) -> None:
        """Update the preview-only subtitle raster target without restarting video."""
        normalized = normalize_preview_quality(quality)
        if normalized == self._preview_quality:
            return
        self._preview_quality = normalized
        if self._external_player is not None and hasattr(
            self._external_player, "set_preview_quality"
        ):
            self._external_player.set_preview_quality(normalized)
        self._resize_render_timer.stop()
        self._refresh_async_target()

    def _connect_skia_error_signal(self) -> None:
        signal = getattr(self._async_renderer, "renderError", None)
        if signal is not None:
            signal.connect(self._on_skia_error, Qt.ConnectionType.QueuedConnection)

    def _on_skia_error(self, reason: str) -> None:
        if self.sender() is not None and self.sender() is not self._async_renderer:
            return
        self._note_frame_delivered()
        raw_reason = str(reason)
        # Skia 是唯一的字幕渲染器：GPU 启动或运行失败时改用 Skia Raster，
        # 其他错误原样告知用户。
        selection = getattr(self._async_renderer, "selection", None)
        target = getattr(selection, "target", "gpu")
        unsupported = getattr(reason, "unsupported_scene", False)
        switched_to_raster = False
        if target == "gpu" and not unsupported:
            _log.warning("Skia GPU 预览出错，改用 Skia Raster: reason=%s", raw_reason)
            switched_to_raster = self.set_gpu_preview_enabled(False)
        else:
            _log.warning("Skia 预览出错: target=%s reason=%s", target, raw_reason)
        if switched_to_raster:
            reason = t("Skia GPU 预览启动或运行失败，已改用 Skia CPU（Raster）渲染。原因：") + raw_reason
        else:
            reason = t("Skia 无法渲染当前工程的字幕，原因：") + raw_reason
        self.renderBackendChanged.emit(self.render_backend_label())
        if switched_to_raster:
            skia_fallback = getattr(self, "skiaFallback", None)
            if skia_fallback is not None:
                skia_fallback.emit(reason)
        self.gpuFallback.emit(reason)

    def _connect_backend_mode_signal(self) -> None:
        signal = getattr(self._async_renderer, "backendModeChanged", None)
        if signal is not None:
            signal.connect(
                self._on_render_backend_mode_changed,
                Qt.ConnectionType.QueuedConnection,
            )

    def _on_render_backend_mode_changed(self, mode: str) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._async_renderer:
            # 重建渲染器（如切换 GPU/Raster）后，旧实例仍在事件队列里的迟到信号不得污染新状态。
            return
        self.renderBackendChanged.emit(self.render_backend_label())

    def render_backend_label(self) -> str:
        """当前实际渲染后端的用户可见标签，以 Skia 渲染器最近一次确认的为准。"""
        if self.uses_skia_quick_preview:
            return 'Skia GPU 直画' if self._quick_preview.established else 'Skia 直画准备中'
        renderer = self._async_renderer
        if renderer is None:
            return "Skia"
        return renderer.backend_label

    def _connect_render_progress_signal(self) -> None:
        signal = getattr(self._async_renderer, "renderProgress", None)
        if signal is not None:
            signal.connect(
                self._on_render_progress, Qt.ConnectionType.QueuedConnection
            )
        omitted = getattr(self._async_renderer, "omitted", None)
        if omitted is not None:
            omitted.connect(self.skiaOmitted.emit, Qt.ConnectionType.QueuedConnection)

    def set_roll_plan(self, plan: Optional[RollTimelinePlan]) -> None:
        """设置前黑/后黑展示时间线；None = 关闭（图层与播放器全部释放）。"""
        if self._roll_plan == plan:
            return
        self._roll_plan = plan
        self._roll_preview.set_plan(plan)
        self._apply_roll_layer_alphas()
        if self._update_quick_preview():
            self._refresh_async_target()
        self._subtitle_changed()

    def set_roll_preview_volume(self, percent: int) -> None:
        self._roll_preview.set_volume(max(0, min(100, int(percent))) / 100.0)

    def set_roll_preview_quality(self, quality: object = "high") -> None:
        self._roll_preview.set_preview_quality(quality)

    def roll_audio_display_position(self, t_ms: int):
        """传输条跨段时钟锚定源（前黑/后黑段音频的 display 位置）。"""
        return self._roll_preview.audio_display_position(t_ms)

    def _apply_roll_layer_alphas(self) -> None:
        """把主段层透明度应用到主背景图层（前黑/后黑段层由控制器自理）。"""
        if self._roll_plan is None or not self._roll_plan.active:
            self._main_background_group.setVisible(True)
            self._main_background_opacity.setEnabled(False)
            self._main_background_opacity.setOpacity(1.0)
            return
        alphas = roll_layer_alphas(self._roll_plan, self._t_ms)
        self._main_background_group.setVisible(alphas.main_alpha > 0.001)
        self._main_background_opacity.setEnabled(0.001 < alphas.main_alpha < 1.0)
        self._main_background_opacity.setOpacity(alphas.main_alpha)

    def set_time(self, t_ms: int) -> None:
        self._t_ms = t_ms
        if self._background_source.has_timed_image and not self.uses_skia_quick_preview:
            self._refresh_background_image()
        if self._async_renderer is not None and not self._preview_pending:
            self._note_render_requested()
            self._request_prepared_frame(t_ms)
        self._sync_video_position(force=not self._video_playing)
        if self._roll_plan is not None and self._roll_plan.active:
            self._roll_preview.set_time(t_ms, self._video_playing)
            self._apply_roll_layer_alphas()

    def _request_prepared_frame(self, t_ms: int) -> None:
        if self.uses_skia_quick_preview:
            self._quick_preview.clock.set_time(t_ms)
            return
        if getattr(self, "_font_preparation_timer", None) is None and self._async_renderer is not None:
            self._async_renderer.request(t_ms)

    def seek(self, t_ms: int) -> None:
        if self.uses_skia_quick_preview and not self._preview_pending:
            self._quick_preview.clock.seek(t_ms)

    def set_preview_fps(self, fps: float) -> None:
        self._quick_preview_fps = fps
        if self._quick_preview is not None:
            self._quick_preview.clock.set_frame_rate(fps)

    def _cancel_font_preparation(self) -> None:
        timer = getattr(self, "_font_preparation_timer", None)
        if timer is not None:
            self._font_preparation_timer = None
            from PyQt6 import sip
            if not sip.isdeleted(timer):
                timer.stop()
                timer.deleteLater()

    def _scene_visualizer(self):
        from ...engine.visualizer.scene import with_background_motion

        roll = self._roll_plan
        if roll is not None and roll.active:
            return with_background_motion(self._audio_visualizer, self._background_source,
                                          start_ms=roll.pre_ms, end_ms=roll.main_end_ms)
        return with_background_motion(self._audio_visualizer, self._background_source)

    def _refresh_async_state(self) -> None:
        self._cancel_font_preparation()
        if self.uses_skia_quick_preview:
            self._quick_preview.set_source(self._track, self._style, self._subtitle_item._extra_tracks, self._duration_ms,
                                           self._scene_visualizer())
            self._note_render_requested()
            self._request_prepared_frame(self._t_ms)
            return
        renderer = self._async_renderer
        if renderer is None:
            return
        from krok_helper.subtitle_render.engine.text.font_preparation import iter_prepare_fonts
        from krok_helper.subtitle_render.engine.visualizer.song_info import iter_prepare_song_info
        steps = chain(
            renderer.font_preparation_cache.prepare(
                self._track, self._style, self._subtitle_item._extra_tracks,
                prepare_function=iter_prepare_fonts),
            iter_prepare_song_info((getattr(self, "_audio_visualizer", None) or {}).get("song_info"), self._style))
        timer = QTimer(self)
        timer.setInterval(1)
        self._font_preparation_timer = timer
        self._note_render_requested()

        def advance() -> None:
            if self._async_renderer is not renderer or self._font_preparation_timer is not timer:
                timer.stop()
                return
            try:
                next(steps)
            except StopIteration:
                self._cancel_font_preparation()
                self._commit_async_state()

        timer.timeout.connect(advance)
        # Warm-cache edits stay immediate. Cold work yields after a small
        # budget, without pumping nested events or reentering state changes.
        deadline = time.monotonic() + 0.008
        while self._font_preparation_timer is timer and time.monotonic() < deadline:
            advance()
        if self._font_preparation_timer is timer:
            timer.start()

    def _commit_async_state(self) -> None:
        if self._async_renderer is None:
            return
        roll_shift = (
            self._roll_plan.lyric_shift_ms
            if self._roll_plan is not None and self._roll_plan.active
            else 0
        )
        self._async_renderer.set_state(
            self._track,
            self._style,
            self._subtitle_item._extra_tracks,  # noqa: SLF001
            duration_ms=self._duration_ms,
            relayout_scope=self._style_relayout_scope,
            roll_shift_ms=roll_shift,
            audio_visualizer=self._scene_visualizer(),
        )
        self._note_render_requested()
        self._request_prepared_frame(self._t_ms)

    def _note_render_requested(self) -> None:
        """记一次请求派发：无帧区间的第一格（连续派发不重置区间起点）。"""
        if self._async_renderer is None or self._track is None:
            return
        if self._render_pending_since is None:
            self._render_pending_since = time.monotonic()
            self._render_progress_percent = None
            self._render_progress_label = None
            self._render_progress_at = None
        if not self._render_busy_timer.isActive():
            self._render_busy_timer.start()

    def _note_frame_delivered(self) -> None:
        """可接受的新帧到达：闭合无帧区间并隐藏徽标。"""
        since = self._render_pending_since
        if since is not None:
            duration = time.monotonic() - since
            if duration >= _RENDER_BUSY_DELAY_S:
                # 只采「徽标可见级别」的慢渲染样本：快速渲染（播放稳态）会把
                # 预估拉低到毫无参考价值。
                self._render_duration_history.append(duration)
                del self._render_duration_history[:-_RENDER_DURATION_HISTORY_MAX]
        self._render_pending_since = None
        self._render_progress_percent = None
        self._render_progress_label = None
        self._render_progress_at = None
        self._render_busy_badge.setVisible(False)
        self._render_busy_timer.stop()

    def _on_render_progress(self, percent: int, label: str) -> None:
        if self._render_pending_since is None:
            return
        self._render_progress_percent = int(percent)
        self._render_progress_label = label
        self._render_progress_at = time.monotonic()
        if self._render_busy_badge.isVisible():
            self._update_render_busy_badge()

    def _render_eta_remaining(self, elapsed: float) -> Optional[float]:
        """按本会话历史慢渲染时长的中位数预估剩余时间；无样本或已超出为 None。"""
        history = self._render_duration_history
        if not history:
            return None
        remaining = sorted(history)[len(history) // 2] - elapsed
        return remaining if remaining > 0.05 else None

    def _update_render_busy_badge(self) -> None:
        since = self._render_pending_since
        if since is None:
            self._render_busy_badge.setVisible(False)
            self._render_busy_timer.stop()
            return
        now = time.monotonic()
        elapsed = now - since
        if elapsed < _RENDER_BUSY_DELAY_S and not self._render_busy_badge.isVisible():
            return
        # 进度事件停驻超阈值 = 进入无 Python 刻度的等待段（sidecar 场景构建 /
        # 首帧实现）：撤掉冻结的百分比，但保留阶段名，让用户看得出卡在哪一段。
        stalled = (
            self._render_progress_percent is not None
            and self._render_progress_at is not None
            and now - self._render_progress_at > _RENDER_PROGRESS_STALL_S
        )
        if stalled:
            label = self._render_progress_label
            text = t("字幕渲染 · {label}中", label=t(label)) if label else t("字幕渲染")
        else:
            text = (t("字幕渲染 · {label} {percent}%", label=t(self._render_progress_label or ""),
                      percent=self._render_progress_percent) if self._render_progress_percent is not None
                    else t("字幕渲染中"))
        # 尾缀优先「预计还需」（按历史慢渲染时长估算），超出预估或尚无样本时
        # 退回走字耗时——保证任何场景下都有在推进的可信反馈。
        remaining = self._render_eta_remaining(elapsed)
        if remaining is not None:
            suffix = t("预计还需 {remaining:.1f}s", remaining=remaining)
        else:
            suffix = f"{elapsed:.1f}s"
        self._render_busy_badge.set_status(f"{text} · {suffix}")
        self._render_busy_badge.setVisible(True)
        self._layout_render_badge()

    def _layout_render_badge(self) -> None:
        badge = self._render_busy_badge
        hint = badge.sizeHint()
        badge.resize(hint)
        badge.move(max(self.width() - hint.width() - 12, 0), 12)
        badge.raise_()

    def _async_frame_tolerance(self) -> int:
        """收帧容差：播放中容忍迟到帧；暂停下只容忍帧键吸附偏移（见常量注释）。"""
        if self._video_playing:
            return _ASYNC_PLAYBACK_STALE_TOLERANCE_MS
        return _ASYNC_PAUSED_STALE_TOLERANCE_MS

    def _connect_async_frame_signal(self) -> None:
        renderer = self._async_renderer

        def deliver_frame(image: QImage, t_ms: int) -> None:
            # An image queued by a retired worker can still match the current time.
            if self._async_renderer is renderer:
                self._on_async_frame(image, t_ms)

        renderer.frame_ready.connect(
            deliver_frame,
            Qt.ConnectionType.QueuedConnection,
        )

    def _on_async_frame(self, image: QImage, t_ms: int) -> None:
        if self._preview_pending:
            return
        if getattr(self, "uses_skia_quick_preview", False) or getattr(self, "_font_preparation_timer", None) is not None:
            return
        if int(t_ms) != int(self._t_ms):
            tolerance = self._async_frame_tolerance()
            if tolerance <= 0 or abs(int(t_ms) - int(self._t_ms)) > tolerance:
                return
        self._note_frame_delivered()
        self._subtitle_item.set_async_image(image)

    def set_output_size(self, width: int, height: int) -> None:
        w = max(int(width), 1)
        h = max(int(height), 1)
        if (w, h) == (self._output_w, self._output_h):
            # 尺寸数值没变也要保证 roll 的纯色/白闪矩形已初始化（首次就是
            # 默认 1920x1080 时不能依赖下面的“尺寸变化”分支）。
            self._roll_preview.set_output_size(w, h)
            return
        self._output_w = w
        self._output_h = h
        self._scene.setSceneRect(0, 0, w, h)
        self._fit_video_item_to_scene()
        self._update_letterbox_rect()
        self._refresh_background_image()
        self._subtitle_item.set_output_size(w, h)
        self._roll_preview.set_output_size(w, h)
        self._fit_scene_to_view()
        self._defer_subtitles()
        self._refresh_async_target()

    def _fit_video_item_to_scene(self) -> None:
        # contain：视频帧等比完整放入输出画布，四周露出纯黑 letterbox，
        # 与导出的 scale=decrease + pad=color=black 完全一致。
        self._video_item.setPos(0, 0)
        self._video_item.setSize(QSizeF(self._output_w, self._output_h))

    def _update_letterbox_rect(self) -> None:
        """同步主段底色。视频黑边与片头片尾的黑底独立。"""
        source = self._background_source
        color = QColor(0, 0, 0)
        if source.kind == "solid":
            solid = QColor(source.color)
            if solid.isValid():
                color = solid
        elif source.kind in {"image", "image_sequence"}:
            color = QColor(source.image_placement.base_color)
        self._letterbox_rect.setBrush(QBrush(QColor(0, 0, 0)))
        self._main_backdrop.setBrush(QBrush(color))
        self._main_backdrop.setRect(QRectF(0, 0, self._output_w, self._output_h))
        self._letterbox_rect.setRect(QRectF(0, 0, self._output_w, self._output_h))
        self._letterbox_rect.setVisible(True)
        # QGraphicsItemGroup 的 boundingRect 是缓存值，子树尺寸变化
        # prepareGeometryChange 也不会重算；只有 remove/add 会重新收集子项。
        group = getattr(self, "_main_background_group", None)
        if group is not None:
            children = (self._main_backdrop, self._video_item, self._image_item)
            for item in children:
                group.removeFromGroup(item)
            for item in children:
                group.addToGroup(item)

    def _fit_scene_to_view(self) -> None:
        self.fitInView(
            self._scene.sceneRect(),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        )

    def current_subtitle_frame(self) -> QImage | None:
        """Return the already rendered transparent layer; never request a new frame."""
        return self._subtitle_item._async_image

    def _display_device_scale(self) -> float:
        """DPR × scene→viewport 缩放，即视频矩形在屏幕上的物理口径（未做质量钳制）。"""
        # DPR-aware 渲染（af1ad4e）：worker 直接按 viewport 设备倍率（DPR × scene→viewport
        # 缩放）栅格化，GUI 等倍 blit，省掉 1920×1080→viewport device 的 smooth-scale。
        # KROK_SUBTITLE_PREVIEW_DPR_AWARE=0 回退到旧路径（worker 渲 logical、GUI 缩放），用于 A/B。
        if os.environ.get("KROK_SUBTITLE_PREVIEW_DPR_AWARE", "1").strip().lower() in (
            "0",
            "false",
            "no",
            "off",
        ):
            return 1.0
        viewport = self.viewport()
        dpr = (
            viewport.devicePixelRatioF()
            if viewport is not None
            else self.devicePixelRatioF()
        )
        scene_scale = abs(self.transform().m11()) or 1.0
        # 按显示物理分辨率栅格化即可：文字直接在目标尺寸光栅化比
        # 高分辨率渲染再缩小更锐（实测边缘梯度更高）。预览清晰度的上限
        # 是窗口像素数——想看 1:1 细节请把预览窗口拉大 / 最大化。
        return max(float(dpr or 1.0) * float(scene_scale), 0.01)

    def _scene_device_pixel_ratio(self) -> float:
        return preview_quality_render_scale(
            self._display_device_scale(), self._preview_quality
        )

    def _refresh_async_target(self, *, submitting: bool = False) -> None:
        if self._preview_pending:
            self._target_pending = True
            return
        raster_scale = self._scene_device_pixel_ratio()
        self._roll_preview.source.set_render_scale(raster_scale)
        if self.uses_skia_quick_preview:
            dpr = min(raster_scale, 8, 8192 / max(self._output_w, self._output_h))
            self._quick_preview.set_target(
                self._output_w, self._output_h, max(0.1, dpr), reconfigure=not submitting
            )
            return
        if self._async_renderer is None:
            return
        self._async_renderer.set_render_target(
            self._output_w,
            self._output_h,
            raster_scale,
        )
        if submitting:
            return
        self._note_render_requested()
        self._request_prepared_frame(self._t_ms)

    def _stop_async_renderer(self) -> None:
        self._cancel_font_preparation()
        renderer = self._async_renderer
        if renderer is None:
            return
        signal = getattr(renderer, "backendModeChanged", None)
        if signal is not None:
            try:
                signal.disconnect(self._on_render_backend_mode_changed)
            except TypeError:
                pass
        self._async_renderer = None
        renderer.stop()

    def use_external_player(self, controller) -> None:
        """单播放器统一：视频输出接到共享 controller，本视图不再自建/驱动视频 player。"""
        self._external_player = controller
        controller.set_video_output(self._video_item)
        if hasattr(controller, "set_preview_quality"):
            controller.set_preview_quality(self._preview_quality)
        self._ensure_quick_preview()
        if self._update_quick_preview():
            self._refresh_async_target()
            if not self._preview_pending:
                self._refresh_async_state()

    def _ensure_quick_preview(self) -> None:
        from krok_helper.subtitle_render.native.backend_selection import skia_direct_preview_requested

        if (self._external_player is not None
                and skia_direct_preview_requested() and self._quick_preview is None
                and getattr(getattr(self._async_renderer, 'selection', None), 'target', None) == 'gpu'):
            try:
                from .skia_quick_preview import SkiaQuickPreview

                self._quick_preview = SkiaQuickPreview(self.viewport(), canvas_factory=self._quick_canvas_factory)
            except (ImportError, RuntimeError) as error:
                self.gpuFallback.emit(str(error))
                return
            self._quick_preview_enabled = True
            self._quick_preview.clock.set_frame_rate(self._quick_preview_fps)
            self._quick_preview.frame_painted.connect(self._on_quick_frame)
            self._quick_preview.failed.connect(self._on_quick_failure, Qt.ConnectionType.QueuedConnection)
            self._quick_preview.omitted.connect(self.skiaOmitted.emit, Qt.ConnectionType.QueuedConnection)
            self._quick_preview.established_changed.connect(self._on_quick_established)

    def _update_quick_preview(self) -> bool:
        quick = self._quick_preview
        if quick is None:
            return False
        selection = getattr(self._async_renderer, 'selection', None)
        active = bool(self._quick_preview_enabled and selection and selection.target == 'gpu'
                      and (self._roll_plan is None or not self._roll_plan.active))
        if active == quick.active:
            return False
        if active:
            self._effects.clear()
            self._subtitle_item.clear_async_image()
            quick.activate(self._external_player, self._background_source, require_hardware=selection.require_hardware)
            quick.clock.set_playing(self._video_playing)
        else:
            quick.deactivate()
            self._external_player.set_video_output(self._video_item)
            self._refresh_background_image()
        self.renderBackendChanged.emit(self.render_backend_label())
        return True

    def _on_quick_frame(self, _time_ms: int) -> None:
        self._note_frame_delivered()
        self.framePainted.emit()

    def _on_quick_established(self) -> None:
        self.renderBackendChanged.emit(self.render_backend_label())

    @property
    def uses_skia_quick_preview(self) -> bool:
        return self._quick_preview is not None and self._quick_preview.active

    @property
    def skia_quick_target_established(self) -> bool:
        return self.uses_skia_quick_preview and self._quick_preview.established

    def _on_quick_failure(self, reason: str) -> None:
        if self._quick_preview.active:
            self._set_quick_preview_enabled(False)
            self.gpuFallback.emit(reason)

    def set_video_source(self, path: Optional[Path]) -> None:
        if path != self._video_path:
            unprotect_preview_source(self._video_path)
            protect_preview_source(path)
        if self._external_player is not None:
            # 视频由共享 controller 驱动；本视图只记录路径，不创建/操作自己的 player。
            self._video_path = path
            return
        if self._video_player is not None:
            self._video_player.pause()
        self._video_path = path
        if path is None:
            if self._video_player is not None:
                self._video_player.setSource(QUrl())
            return
        if not path.is_file():
            return
        playback_path = qt_playback_source(path)
        player = self._ensure_video_player()
        player.setSource(QUrl.fromLocalFile(str(playback_path)))
        offset = (
            self._roll_plan.pre_ms
            if self._roll_plan is not None and self._roll_plan.active
            else 0
        )
        player.setPosition(max(self._t_ms - offset, 0))
        if self._video_playing:
            player.play()

    def set_background_source(self, source: BackgroundSource) -> None:
        old = self._background_source
        if old != source and replace(old, motion=source.motion, media_motion=source.media_motion) == source:
            # Changing a particle setting must not rewind the video or restart GIF decoding.
            self._background_source = source
            self._subtitle_changed()
            return
        changed_media = (source.kind, source.path) != (old.kind, old.path)
        if changed_media or not source.has_image_effects:
            self._effects.clear()
            self._background_frame_key = None
        if changed_media or source.has_image_effects != old.has_image_effects:
            self._gif.clear()
        if changed_media:
            if source.has_image_effects or old.has_image_effects:
                self._image_item.setPixmap(QPixmap())
            # Slider drags can arrive faster than a single decode. Keep a pending
            # frame for the same file and apply the latest placement when it lands.
            self._background_image_generation += 1
            self._background_image_inflight = None
        self._background_source = source
        if self.uses_skia_quick_preview:
            self._quick_preview.set_background(source)
        self._video_item.setVisible(source.kind == "video")
        self._image_item.setVisible(source.kind in {"image", "image_sequence"})
        self._update_letterbox_rect()
        self._scene.setBackgroundBrush(QBrush(QColor(stage_bg())))
        self.set_video_source(Path(source.path) if source.kind == "video" and source.path else None)
        if not self.uses_skia_quick_preview:
            self._refresh_background_image()
        if old.active_motion != source.active_motion:
            self._subtitle_changed()
        #setBackgroundBrush 不会自动调度重绘：切换背景后显式失效背景层。
        self._scene.invalidate(
            self._scene.sceneRect(),
            QGraphicsScene.SceneLayer.BackgroundLayer,
        )

    def set_image_loader(
        self,
        loader: Optional[Callable[[Path, Callable[[object], None]], None]],
    ) -> None:
        """Inject the off-thread background image decoder (``None`` = decode inline)."""
        self._image_loader = loader

    def seed_background_image(self, path: Path, image: object) -> None:
        """Accept a worker-decoded frame so switching backgrounds never re-decodes."""
        if not isinstance(image, QImage) or image.isNull():
            return
        key = Path(path)
        self._background_pixmap_cache[key] = QPixmap.fromImage(image)
        if self._background_image_inflight == key:
            self._background_image_inflight = None
        if self._current_background_path() == key:
            self._refresh_background_image()

    def _current_background_path(self) -> Optional[Path]:
        source = self._background_source
        if source.kind == "image" and source.path:
            return Path(source.path)
        if source.kind == "image_sequence" and source.path:
            offset = (
                self._roll_plan.pre_ms
                if self._roll_plan is not None and self._roll_plan.active
                else 0
            )
            return background_sequence_frame_path(source, max(self._t_ms - offset, 0))
        return None

    def _request_background_image(self, path: Optional[Path]) -> Optional[QPixmap]:
        if path is None:
            return None
        cached = self._background_pixmap_cache.get(path)
        if cached is not None:
            return cached
        loader = self._image_loader
        if loader is None:
            return None
        if self._background_image_inflight is not None:
            # latest-wins：上一帧仍在解码，丢弃中间帧（播放推进时避免堆积）。
            return None
        self._background_image_inflight = path
        generation = self._background_image_generation

        def ready(image: object) -> None:
            if self._background_image_inflight == path:
                self._background_image_inflight = None
            if generation != self._background_image_generation:
                return
            if not isinstance(image, QImage) or image.isNull():
                if self._current_background_path() == path:
                    self._image_item.setPixmap(QPixmap())
                return
            self._background_pixmap_cache[path] = QPixmap.fromImage(image)
            while len(self._background_pixmap_cache) > 8:
                self._background_pixmap_cache.pop(
                    next(iter(self._background_pixmap_cache))
                )
            # latest-wins：无论完成的是不是当前帧，都重算一次当前帧（未命中则
            # 立刻补请求），暂停/seek 后画面才能追平最新位置。
            self._refresh_background_image()

        loader(path, ready)
        return None

    def _refresh_background_image(self) -> None:
        source = self._background_source
        if source.kind not in {"image", "image_sequence"} or not source.path:
            self._image_item.setPixmap(QPixmap())
            return
        if source.has_image_effects:
            if self.uses_skia_quick_preview:
                return
            start = self._roll_plan.pre_ms if self._roll_plan and self._roll_plan.active else 0
            frame = self._effects.at(source, max(0, self._t_ms - start), (self._output_w, self._output_h),
                                     playing=self._video_playing)
            if frame is not None and frame.cacheKey() != self._background_frame_key:
                self._background_frame_key = frame.cacheKey()
                # The filter already applied the fit, offsets, opacity and matte.
                self._image_item.setTransform(QTransform())
                self._image_item.setPos(0, 0)
                self._image_item.setOpacity(1)
                self._image_item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
                self._image_item.setPixmap(QPixmap.fromImage(frame))
            return
        path = self._current_background_path()
        if source.is_gif:
            if self.uses_skia_quick_preview:
                return
            start = self._roll_plan.pre_ms if self._roll_plan and self._roll_plan.active else 0
            image = self._gif.at(path, self._t_ms - start)
            key = (image.cacheKey() if image is not None else None, self._output_w, self._output_h, source.image_fit)
            if key == self._background_frame_key:
                return
            self._background_frame_key = key
            pixmap = QPixmap.fromImage(image) if image is not None else self._background_pixmap_cache.get(path, QPixmap())
        else:
            pixmap = self._request_background_image(path)
        if pixmap is None:
            if self._image_loader is not None:
                # 首帧仍在后台解码：保留当前画面（切换来源时清空）。
                return
            pixmap = QPixmap.fromImage(decode_background_image(path)) if path is not None else QPixmap()
            if path is not None and not pixmap.isNull():
                self._background_pixmap_cache[path] = pixmap
                while len(self._background_pixmap_cache) > 8:
                    self._background_pixmap_cache.pop(next(iter(self._background_pixmap_cache)))
        if pixmap.isNull():
            self._image_item.setPixmap(QPixmap())
            return
        placement = source.image_placement
        x, y, w, h = placement.rect(
            self._output_w, self._output_h, pixmap.width(), pixmap.height(), cover=source.image_fit == "cover",
        )
        self._image_item.setOpacity(placement.opacity)
        self._image_item.setPos(x, y)
        # A zoomed panorama can be many times wider than the canvas. Let the
        # scene draw the visible part without allocating a full-size pixmap.
        if placement.scale_pct != 100 or w * h > 2 * self._output_w * self._output_h:
            self._image_item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
            self._image_item.setPixmap(pixmap)
            self._image_item.setTransform(QTransform.fromScale(w / pixmap.width(), h / pixmap.height()))
        else:
            self._image_item.setTransform(QTransform())
            self._image_item.setPixmap(pixmap.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                                                     Qt.TransformationMode.SmoothTransformation))

    def set_playing(self, playing: bool) -> None:
        if playing:
            self.refresh_pending_preview()
        self._video_playing = playing
        if self.uses_skia_quick_preview:
            self._quick_preview.clock.set_playing(playing)
        elif not playing and self._background_source.has_image_animation:
            self._refresh_background_image()
        if self._roll_plan is not None and self._roll_plan.active:
            self._roll_preview.set_playing(playing)
        if self._async_renderer is not None:
            self._async_renderer.set_playing(playing)
        if not playing and not self._preview_pending and self._async_renderer is not None and self._track is not None:
            # 暂停后当前位帧可能再无来源：GPU 播放路径的当前帧依赖前瞻缓存
            # 命中，投机批次又在暂停时被渲染器丢弃。补发一帧当前位请求（命中
            # 缓存直接回帧，否则现渲染），让「字幕渲染中」徽标的无帧区间能
            # 正常闭合，而不是无限计时。
            self._note_render_requested()
            self._request_prepared_frame(self._t_ms)
        if self._external_player is not None:
            # 播放由 TransportBar 驱动共享 controller；本视图不操作播放器。
            return
        if self._video_path is None or self._video_player is None:
            return
        if playing:
            self._sync_video_position(force=True)
            self._video_player.play()
        else:
            self._video_player.pause()
            self._sync_video_position(force=True)

    @property
    def has_video_source(self) -> bool:
        return self._video_path is not None

    @property
    def current_time_ms(self) -> int:
        return self._t_ms

    # ------------------------------------------------------------------ compat shim

    @property
    def _track(self) -> Optional[TimingTrack]:
        track = self._subtitle_item._track  # noqa: SLF001
        background = getattr(self, "_background_source", None)
        if track is None and (getattr(self, "_audio_visualizer", None) is not None
                              or background is not None and background.active_motion):
            # 未加载字幕时也预览音频可视化：用一条固定的空轨（同一对象，直画预览不会反复清场）。
            return self._visualizer_only_track
        return track

    @_track.setter
    def _track(self, track: Optional[TimingTrack]) -> None:
        self.set_track(track)

    @property
    def _style(self) -> Style:
        return self._subtitle_item._style  # noqa: SLF001

    @_style.setter
    def _style(self, style: Style) -> None:
        self.set_style(style)

    @property
    def _output_width(self) -> int:
        return self._output_w

    @_output_width.setter
    def _output_width(self, width: int) -> None:
        self.set_output_size(width, self._output_h)

    @property
    def _output_height(self) -> int:
        return self._output_h

    @_output_height.setter
    def _output_height(self, height: int) -> None:
        self.set_output_size(self._output_w, height)

    # ------------------------------------------------------------------ internal

    def _sync_video_position(self, *, force: bool = False) -> None:
        player = self._external_player or self._video_player
        video_duration = getattr(player, "video_duration", None)
        if callable(video_duration):
            duration = int(video_duration())
        else:
            duration = int(getattr(player, "duration", lambda: 0)())
        offset = (
            self._roll_plan.pre_ms
            if self._roll_plan is not None and self._roll_plan.active
            else 0
        )
        # display 坐标比媒体时长多一个前黑偏移：不能用 _t_ms 直接和 duration 比，
        # 否则主视频会提前 pre_ms 被隐藏（导出仍播到 main_end）。
        media_t = max(self._t_ms - offset, 0)
        self._video_item.setVisible(
            self._background_source.kind == "video"
            and not (duration > 0 and media_t >= duration)
        )
        if self._external_player is not None:
            # 视频 seek 由 TransportBar→controller 统一驱动，本视图不再各自 seek。
            return
        if self._video_path is None or self._video_player is None:
            return
        current = self._video_player.position()
        if force or abs(current - media_t) > _VIDEO_SEEK_TOLERANCE_MS:
            self._video_player.setPosition(media_t)

    def _ensure_video_player(self) -> QMediaPlayer:
        if self._video_player is not None:
            return self._video_player
        self._video_player = PreviewMediaPlayer(self)
        self._video_player.setVideoOutput(self._video_item)
        self._video_audio_out = QAudioOutput(self)
        follow_default_audio_output(self._video_audio_out)
        self._video_audio_out.setVolume(0.0)
        self._video_player.setAudioOutput(self._video_audio_out)
        return self._video_player
