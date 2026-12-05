"""QGraphicsScene-based subtitle preview path.

The background video is handled by ``QGraphicsVideoItem`` and the subtitles by
a transparent ``QGraphicsItem`` on top. The subtitle item shows frames from the
Skia worker (or, when the Skia quick view is active, steps aside for it). The
synchronous QPainter layer and the D2D/Painter workers remain only as the
legacy fallback and retire with the legacy renderer.
"""

from __future__ import annotations

from krok_helper.subtitle_render.frontend.widgets.text import t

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
# Legacy renderers: the synchronous Painter layer and the D2D/Painter workers.
# They retire together with the legacy renderer; Skia needs none of them.
from krok_helper.subtitle_render.engine.painter import frame_vertical_bounds, paint_frame_to_painter
from krok_helper.subtitle_render.frontend.preview.preview_async import (
    AsyncSubtitleRenderer,
    GpuAsyncSubtitleRenderer,
    NativeAsyncSubtitleRenderer,
    native_preview_enabled,
)
from krok_helper.subtitle_render.frontend.preview import preview_options
from krok_helper.subtitle_render.frontend.preview.preview_options import (
    async_preview_enabled,
    gpu_preview_enabled,
)
from krok_helper.subtitle_render.frontend.preview.preview_quality import (
    DEFAULT_PREVIEW_QUALITY,
    normalize_preview_quality,
    preview_quality_render_scale,
    preview_render_target_size,
)
from krok_helper.subtitle_render.frontend.preview.preview_media import (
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

_RENDER_SIDECAR_STAGE_FRESH_S = 3.0
"""sidecar 心跳阶段快照的新鲜期：超过视为该阶段已结束/无活跃任务。"""

_RENDER_SIDECAR_STAGE_LABELS = {
    "scene": "场景构建",
    "realize": "字形烘焙",
    "d2d-realize": "字形模具烘焙",
    "d2d-widen": "描边展开",
    "d2d-protected": "描边保护展开",
    "range": "逐帧渲染",
}
"""sidecar 看门狗心跳的阶段名 → 徽标中文标签（idle 不展示：无任务状态
不该顶掉 Python 侧的进度文本）。"""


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
    """Transparent subtitle layer placed above the video item."""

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
        self._t_ms: int = 0
        self._duration_ms: int = 0
        self._on_painted = on_painted
        # 异步预览（§9 A4 解耦）：开启后 paint() 只 blit worker 渲染好的位图。
        self._async_mode: bool = False
        self._async_image: Optional[QImage] = None
        # FPS 只统计「新字幕帧」：同步路径按 t 去重（过滤视频区重绘触发的同 t 重栅），
        # 异步路径在 set_async_image（worker 产出新帧）处计数，不计每次 blit 重绘。
        self._last_painted_t: Optional[int] = None

    # ------------------------------------------------------------------ Qt API

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(0, 0, self._width, self._height)

    def paint(self, painter: QPainter, option, widget: Optional[QWidget] = None) -> None:  # noqa: N802, ARG002
        if self._async_mode:
            # 异步路径：只 blit worker 渲染好的最新位图（廉价），不在 GUI 线程栅格化。
            # 不在此计 FPS：同一帧可能因视频区重绘被重复 blit；新帧计数在 set_async_image。
            if self._async_image is not None and not self._async_image.isNull():
                painter.drawImage(0, 0, self._async_image)
            return
        if self._track is None:
            return
        self._paint_subtitles(painter)
        # 同步路径：仅当时间推进（新内容）才计为一次字幕渲染，过滤视频重绘触发的同 t 重栅。
        if self._on_painted is not None and self._t_ms != self._last_painted_t:
            self._last_painted_t = self._t_ms
            self._on_painted()

    def set_async_mode(self, enabled: bool) -> None:
        self._async_mode = bool(enabled)

    def set_async_image(self, image: QImage) -> None:
        """GUI 线程：收到 worker 渲染好的帧 → 存最新 + 触发一次廉价 blit 重绘。"""
        self._async_image = image
        # worker 产出一帧新字幕 = 一次真实的字幕预览渲染（FPS 的真实来源，不含重 blit）。
        if self._on_painted is not None:
            self._on_painted()
        self.update()

    def clear_async_image(self) -> None:
        if self._async_image is None:
            # G6 到点呈现每拍都会清一次（_on_native_frame_presented）——空图
            # 时也无条件 update() 会让视口按呈现节拍整块重绘（含底下视频项
            # 区域），弱合成器上表现为频闪（2026-10 低配机报告）。无图可清
            # 即零操作；真有 CPU 残留图时才清并触发一次重绘。
            return
        self._async_image = None
        self.update()

    # ------------------------------------------------------------------ public

    def set_track(self, track: Optional[TimingTrack]) -> None:
        self._track = track
        self.update()

    def set_extra_tracks(self, tracks: list[TimingTrack]) -> None:
        self._extra_tracks = list(tracks)
        self.update()

    def set_style(self, style: Style) -> None:
        self._style = style
        self.update()

    def set_duration(self, duration_ms: int) -> None:
        self._duration_ms = max(int(duration_ms), 0)
        self.update()

    def set_time(self, t_ms: int) -> None:
        if t_ms == self._t_ms:
            return
        if self._async_mode:
            # 异步模式下不在 GUI 线程算脏区/栅格化；由 view 投递 worker，帧到达时再 blit。
            self._t_ms = t_ms
            return
        old_dirty = self._dirty_rect_for_time(self._t_ms)
        self._t_ms = t_ms
        new_dirty = self._dirty_rect_for_time(self._t_ms)
        if old_dirty is None or new_dirty is None:
            self.update()
        else:
            self.update(old_dirty.united(new_dirty).adjusted(0, -2, 0, 2))

    def set_output_size(self, width: int, height: int) -> None:
        w = max(int(width), 1)
        h = max(int(height), 1)
        if (w, h) == (self._width, self._height):
            return
        self.prepareGeometryChange()
        self._width = w
        self._height = h
        self.update()

    @property
    def current_time_ms(self) -> int:
        return self._t_ms

    def _dirty_rect_for_time(self, t_ms: int) -> QRectF | None:
        bounds = frame_vertical_bounds(
            self._width,
            self._height,
            self._track,
            t_ms,
            self._style,
            self._extra_tracks,
            duration_ms=self._duration_ms,
            roll_shift_ms=getattr(self, "_roll_shift_ms", 0),
        )
        if bounds is None:
            return None
        top, bottom = bounds
        top = max(0, min(top, self._height - 1))
        bottom = max(top, min(bottom, self._height - 1))
        return QRectF(0.0, float(top), float(self._width), float(bottom - top + 1))

    def _paint_subtitles(self, painter: QPainter) -> None:
        paint_frame_to_painter(
            painter,
            self._width,
            self._height,
            self._track,
            self._t_ms,
            self._style,
            self._extra_tracks,
            duration_ms=self._duration_ms,
            roll_shift_ms=getattr(self, "_roll_shift_ms", 0),
        )


class PreviewGraphicsView(QGraphicsView):
    """Graphics View preview with native video plus a QPainter subtitle layer."""

    framePainted = Signal()
    gpuFallback = Signal(str)
    skiaFallback = Signal(str)
    skiaOmitted = Signal(str)
    """Skia 省略了画不出的内容时 emit 已本地化的说明。"""
    renderBackendChanged = Signal(str)
    """实际渲染后端翻转或渲染器切换时 emit 用户可见标签（GPU / CPU）。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("PreviewGraphicsView")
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
        # solid 背景时填背景色本身，其余背景（视频/图片 contain 后四周、
        # 无背景时）填纯黑（导出 pad=...:color=black 的预览对应物）。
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
        self._background_pixmap_cache: dict[Path, QPixmap] = {}
        # 背景图解码走注入的后台加载器（QImage 可在工作线程解码，QPixmap 只在
        # GUI 线程由 QImage 转换）。未注入时退回同步解码。
        self._image_loader: Optional[Callable[[Path, Callable[[object], None]], None]] = None
        self._background_image_generation: int = 0
        self._background_image_inflight: Optional[Path] = None
        self._video_playing: bool = False
        self._t_ms: int = 0
        self._duration_ms: int = 0
        self._preview_quality = DEFAULT_PREVIEW_QUALITY
        # G6 直画几何跟随：画布自身 moveEvent 只反映「相对父级」的移动；
        # 面板被 AspectRatioBox 居中平移时画布相对位置不变、但对顶层窗口
        # 的绝对位置变了（2026-10 用户实测高度变化字幕偏移）。用自监视
        # 过滤器盯整条祖先链的 Move/Resize，并随重挂父级（预览窗弹出/
        # 收回）重装。
        self._native_geometry_targets: list[QWidget] = []
        self.installEventFilter(self)
        self._retarget_native_geometry_watch()

        self._resize_render_timer = QTimer(self)
        self._resize_render_timer.setSingleShot(True)
        self._resize_render_timer.setInterval(_RESIZE_RENDER_DEBOUNCE_MS)
        self._resize_render_timer.timeout.connect(self._refresh_async_target)
        self._video_player: Optional[QMediaPlayer] = None
        self._video_audio_out: Optional[QAudioOutput] = None
        # 单播放器统一（步骤2，§10.9）：use_external_player 后视频由共享 controller 驱动，
        # 本视图不再自建/seek 视频 player；set_time 只驱动字幕层。None → 旧自建路径不变。
        self._external_player = None

        # 把字幕栅格化搬到工作线程，GUI 线程只 blit → 主呈现循环不再被
        # 单帧 14ms paint 阻塞（§9 A4 解耦）。默认开，env KROK_SUBTITLE_ASYNC_PREVIEW=0 回退。
        self._async_renderer: Optional[AsyncSubtitleRenderer] = None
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
        from krok_helper.subtitle_render.native.backend_selection import skia_requested
        skia = self._use_skia_backend = skia_requested()
        if async_preview_enabled() or skia:
            if skia:
                from .skia_async import SkiaAsyncSubtitleRenderer
                renderer_cls = lambda w, h, parent: SkiaAsyncSubtitleRenderer(w, h, parent, gpu_enabled=gpu_preview_enabled())
                init_label = "SkiaAsyncSubtitleRenderer"
            elif gpu_preview_enabled():
                renderer_cls = GpuAsyncSubtitleRenderer
                init_label = "GpuAsyncSubtitleRenderer"
            elif native_preview_enabled():
                renderer_cls = NativeAsyncSubtitleRenderer
                init_label = "NativeAsyncSubtitleRenderer"
            else:
                renderer_cls = AsyncSubtitleRenderer
                init_label = "AsyncSubtitleRenderer"
            _log.info(
                "初始化预览渲染器: renderer=%s skia=%s gpu_preview=%s",
                init_label,
                skia,
                gpu_preview_enabled(),
            )
            self._async_renderer = renderer_cls(self._output_w, self._output_h, self)
            self._connect_async_frame_signal()
            self._connect_render_progress_signal()
            self._connect_native_preview_signal()
            self._connect_gpu_fallback_signal()
            self._connect_backend_mode_signal()
            self._connect_skia_error_signal()
            self._subtitle_item.set_async_mode(True)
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

    def moveEvent(self, event):  # noqa: N802
        super().moveEvent(event)
        self._sync_native_geometry_now()

    def _sync_native_geometry_now(self) -> None:
        """native 模式下立即重算 DComp 子窗口几何。

        高度变化常只平移画布（尺寸不变，resizeEvent 不触发）；几何同步
        只是元组替换（廉价），不等待与重渲绑定的去抖（2026-10 用户实测
        拖拽停稳后 y 向也不更新——去抖期间到来的 Move 若被节流吞掉，
        最后一次几何就永远停在旧值）。
        """
        renderer = self._async_renderer
        if renderer is None or not getattr(
            renderer, "uses_native_preview", False
        ):
            return
        if not self.isVisible():
            return
        self._sync_native_child_window(self._display_device_scale())

    def _retarget_native_geometry_watch(self) -> None:
        for target in self._native_geometry_targets:
            target.removeEventFilter(self)
        self._native_geometry_targets = []
        ancestor = self.parentWidget()
        while ancestor is not None:
            ancestor.installEventFilter(self)
            self._native_geometry_targets.append(ancestor)
            ancestor = ancestor.parentWidget()

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() in (
            QEvent.Type.Move,
            QEvent.Type.Resize,
            QEvent.Type.ParentChange,
        ):
            if watched is self:
                # 重挂父级（嵌入页 ↔ 悬浮播放窗）：重装祖先链过滤器。
                self._retarget_native_geometry_watch()
            if getattr(self._async_renderer, "uses_native_preview", False):
                # 几何立即同步；完整重渲（目标尺寸变化时才需要）走去抖。
                self._sync_native_geometry_now()
                self._resize_render_timer.start()
        return super().eventFilter(watched, event)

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
        # 视图隐藏（切标签页/关悬浮播放窗）时必须撤掉 DComp 子窗口：
        # 它挂在顶层窗口 HWND 上，不随视口一起隐藏，残留的话会一直浮在
        # 其他 UI 上。showEvent → _refresh_async_target 会重新建立。
        renderer = self._async_renderer
        if renderer is not None and getattr(renderer, "uses_native_preview", False):
            renderer.clear_native_target()
        self._resize_render_timer.stop()

    def closeEvent(self, event):  # noqa: N802
        if self.uses_skia_quick_preview:
            self._quick_preview.deactivate()
        self._stop_async_renderer()
        super().closeEvent(event)

    # ------------------------------------------------------------------ public

    def set_track(self, track: Optional[TimingTrack]) -> None:
        self._subtitle_item.set_track(track)
        self._subtitle_item.clear_async_image()
        if track is None:
            # 空轨的请求不会有帧回来，直接闭合忙碌区间，避免徽标悬死。
            self._note_frame_delivered()
        self._refresh_async_state()

    def set_extra_tracks(self, tracks: list[TimingTrack]) -> None:
        """副字幕源（N3 多歌词文件）：与主轨同帧叠绘。"""
        self._subtitle_item.set_extra_tracks(tracks)
        self._subtitle_item.clear_async_image()
        self._refresh_async_state()

    def set_style(self, style: Style, *, relayout_scope: str | None = None) -> None:
        """样式变化后重渲当前帧。

        所有属性编辑统一发送完整场景并重建布局计划，包括角色配色和
        注音覆盖，避免局部更新残留旧逐字符/注音派生数据。
        """
        self._subtitle_item.set_style(style)
        self._subtitle_item.clear_async_image()
        # Scope is only an optimization hint. Even paint edits can change role
        # appearance and derived per-character/ruby state; do not retain any
        # part of the previous scene when applying property-card edits.
        self._style_relayout_scope = None
        self._refresh_async_state()

    def set_duration(self, duration_ms: int) -> None:
        normalized = max(int(duration_ms), 0)
        if normalized == self._duration_ms:
            return
        self._duration_ms = normalized
        self._subtitle_item.set_duration(normalized)
        self._subtitle_item.clear_async_image()
        self._refresh_async_state()

    def set_native_preview_mode(self, enabled: bool) -> bool:
        """G6↔G5 热切换（不重建渲染器/sidecar）。返回 False 走完整重建。"""
        if self._quick_preview is not None:
            self._quick_preview_enabled = enabled
            self._update_quick_preview()
            self._refresh_async_target()
            self._refresh_async_state()
            return True
        renderer = self._async_renderer
        if not isinstance(renderer, GpuAsyncSubtitleRenderer):
            return False
        if not renderer.set_native_mode(enabled):
            return False
        # 渲染目标口径随模式变化（G6 用未钳制的屏幕物理口径）。
        self._native_cpu_fallback_active = False
        self._refresh_async_target()
        self._sync_native_subtitle_visibility()
        return True

    def set_skia_backend_enabled(self, enabled: bool, *, gpu_enabled: bool) -> None:
        self._use_skia_backend = enabled
        self._subtitle_item.clear_async_image()
        self._native_cpu_fallback_active = False
        self.set_gpu_preview_enabled(gpu_enabled)

    def set_gpu_preview_enabled(self, enabled: bool) -> bool:
        """Switch the subtitle worker between GPU and Painter at runtime."""
        if enabled and not preview_options.gpu_preview_supported(use_skia_backend=self._use_skia_backend):
            return False
        skia = self._use_skia_backend
        if skia:
            from krok_helper.subtitle_render.native.skia_backend import SkiaSelection
            from .skia_async import SkiaAsyncSubtitleRenderer
            target_cls = SkiaAsyncSubtitleRenderer
        else:
            target_cls = GpuAsyncSubtitleRenderer if enabled else AsyncSubtitleRenderer
        if type(self._async_renderer) is target_cls:
            if not skia or self._async_renderer.selection == SkiaSelection.from_environment(gpu_enabled=enabled):
                return True
        previous_cls = type(self._async_renderer).__name__ if self._async_renderer is not None else "None"
        self._stop_async_renderer()
        if not skia and not enabled and not async_preview_enabled():
            self._update_quick_preview()
            self._subtitle_item.set_async_mode(False)
            self._subtitle_item.set_time(self._t_ms)
            # 同步 QPainter 模式（async 全关）后端确定是 CPU，也必须通知 UI。
            _log.info("预览渲染器切换: %s -> SyncPainter (skia=%s gpu=%s)", previous_cls, skia, enabled)
            self.renderBackendChanged.emit(self.render_backend_label())
            return True
        _log.info("预览渲染器切换: %s -> %s (skia=%s gpu=%s)", previous_cls, target_cls.__name__, skia, enabled)
        self._async_renderer = target_cls(self._output_w, self._output_h, self, **({"gpu_enabled": enabled} if skia else {}))
        self._connect_async_frame_signal()
        self._connect_render_progress_signal()
        self._connect_native_preview_signal()
        self._connect_gpu_fallback_signal()
        self._connect_backend_mode_signal()
        self._connect_skia_error_signal()
        self._subtitle_item.set_async_mode(True)
        self._ensure_quick_preview()
        self._update_quick_preview()
        self._sync_native_subtitle_visibility()
        if hasattr(self._async_renderer, "set_playing"):
            self._async_renderer.set_playing(self._video_playing)
        self._refresh_async_target()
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

    def _connect_gpu_fallback_signal(self) -> None:
        signal = getattr(self._async_renderer, "fallback_occurred", None)
        if signal is not None:
            signal.connect(
                self._on_gpu_fallback, Qt.ConnectionType.QueuedConnection
            )

    def _connect_skia_error_signal(self) -> None:
        signal = getattr(self._async_renderer, "renderError", None)
        if signal is not None:
            signal.connect(self._on_skia_error, Qt.ConnectionType.QueuedConnection)

    def _on_skia_error(self, reason: str) -> None:
        if self.sender() is not None and self.sender() is not self._async_renderer:
            return
        self._note_frame_delivered()
        raw_reason = str(reason)
        was_skia = bool(self._use_skia_backend)
        if was_skia:
            # Skia 不支持当前工程（或 sidecar 故障）：预览自动改用旧渲染器，
            # Windows 保持 GPU（D2D），其他平台回到 CPU Painter。
            selection = getattr(self._async_renderer, "selection", None)
            target = getattr(selection, "target", "gpu")
            gpu = os.name == "nt" and target == "gpu"
            _log.warning(
                "Skia 预览出错，自动切换旧渲染器: target=%s fallback_gpu=%s reason=%s",
                target,
                gpu,
                raw_reason,
            )
            self.set_skia_backend_enabled(False, gpu_enabled=gpu)
            # Older renderers deliver an untyped Chinese reason.
            if getattr(reason, "unsupported_scene", "暂不支持" in raw_reason or "无法配置" in raw_reason):
                reason = (
                    t("Skia 暂不支持当前工程，预览已自动改用旧渲染器，导出也会自动回退。重新勾选「使用 Skia 后端」可再次尝试。原因：") + raw_reason
                )
            else:
                reason = (
                    t("Skia 预览后端启动或运行失败，预览已自动改用旧渲染器。如频繁出现请检查安全软件是否拦截了渲染进程，重新勾选「使用 Skia 后端」可再次尝试。原因：") + raw_reason
                )
        else:
            _log.warning("收到 Skia 预览错误通知（当前未启用 Skia）: reason=%s", raw_reason)
        self.renderBackendChanged.emit(self.render_backend_label())
        if was_skia:
            skia_fallback = getattr(self, "skiaFallback", None)
            if skia_fallback is not None:
                skia_fallback.emit(reason)
        self.gpuFallback.emit(reason)

    def _on_gpu_fallback(self, reason: str) -> None:
        if self.sender() is not None and self.sender() is not self._async_renderer:
            return
        # GPU 整帧回落后字幕由 CPU 图接管：Qt 字幕项要重新显示。
        self._native_cpu_fallback_active = True
        self._sync_native_subtitle_visibility()
        self.gpuFallback.emit(reason)

    def _sync_native_subtitle_visibility(self) -> None:
        """G6 直画时 DComp 子窗口是唯一字幕层：Qt 字幕项必须隐藏。

        两份字幕叠加时文字几乎重合、不易察觉，但行背景带的端点会因两套
        字体度量差出十几 px——表现为「左侧的谱号/装饰出现两遍」。
        """
        renderer = self._async_renderer
        native = bool(getattr(renderer, "uses_native_preview", False))
        fallback = bool(getattr(self, "_native_cpu_fallback_active", False))
        if native and not fallback:
            self._subtitle_item.clear_async_image()
            self._subtitle_item.setVisible(False)
            return
        self._subtitle_item.setVisible(True)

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
            # 渲染器热切换后，旧渲染器仍在事件队列里的迟到信号不得污染新状态。
            return
        self.renderBackendChanged.emit(self.render_backend_label())

    def render_backend_label(self) -> str:
        """当前实际渲染后端的用户可见标签（GPU / CPU）。

        以渲染器最近一次确认的实际出帧后端为准（GPU 渲染器可能因 sidecar
        故障或功能不支持逐帧回退 Painter）；尚无帧定论时按渲染器选择展示。
        """
        if self.uses_skia_quick_preview:
            return 'Skia GPU 直画' if self._quick_preview.established else 'Skia 直画准备中'
        renderer = self._async_renderer
        if renderer is None:
            return "CPU"
        if hasattr(renderer, "backend_label"):
            return renderer.backend_label
        mode = getattr(renderer, "current_backend_mode", None)
        if mode is not None:
            return "CPU" if mode == "cpu" else "GPU"
        if isinstance(
            renderer, (GpuAsyncSubtitleRenderer, NativeAsyncSubtitleRenderer)
        ):
            return "GPU"
        return "CPU"

    def _connect_render_progress_signal(self) -> None:
        signal = getattr(self._async_renderer, "renderProgress", None)
        if signal is not None:
            signal.connect(
                self._on_render_progress, Qt.ConnectionType.QueuedConnection
            )
        omitted = getattr(self._async_renderer, "omitted", None)
        if omitted is not None:
            omitted.connect(self.skiaOmitted.emit, Qt.ConnectionType.QueuedConnection)

    def _connect_native_preview_signal(self) -> None:
        signal = getattr(self._async_renderer, "frame_presented", None)
        if signal is not None:
            signal.connect(
                self._on_native_frame_presented,
                Qt.ConnectionType.QueuedConnection,
            )

    def set_roll_plan(self, plan: Optional[RollTimelinePlan]) -> None:
        """设置前黑/后黑展示时间线；None = 关闭（图层与播放器全部释放）。"""
        if self._roll_plan == plan:
            return
        self._roll_plan = plan
        self._subtitle_item._roll_shift_ms = plan.lyric_shift_ms if plan else 0
        self._subtitle_item.update()
        self._roll_preview.set_plan(plan)
        self._apply_roll_layer_alphas()
        if self._update_quick_preview():
            self._refresh_async_target()
        self._refresh_async_state()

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
        if self._background_source.kind == "image_sequence" and not self.uses_skia_quick_preview:
            self._refresh_background_image()
        if self._async_renderer is not None:
            self._note_render_requested()
            self._request_prepared_frame(t_ms)
        else:
            self._subtitle_item.set_time(t_ms)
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
        if self.uses_skia_quick_preview:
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

    def _refresh_async_state(self) -> None:
        self._cancel_font_preparation()
        if self.uses_skia_quick_preview:
            self._quick_preview.set_source(self._track, self._style, self._subtitle_item._extra_tracks, self._duration_ms)
            self._note_render_requested()
            self._request_prepared_frame(self._t_ms)
            return
        renderer = self._async_renderer
        if renderer is None:
            return
        if not getattr(renderer, "supports_font_preparation_steps", False):
            self._commit_async_state()
            return
        from krok_helper.subtitle_render.engine.text.font_preparation import iter_prepare_fonts
        font_cache = getattr(renderer, 'font_preparation_cache', None)
        if font_cache is None:
            steps = iter_prepare_fonts(self._track, self._style, self._subtitle_item._extra_tracks,
                                       use_skia_backend=self._use_skia_backend)
        else:
            steps = font_cache.prepare(self._track, self._style, self._subtitle_item._extra_tracks,
                use_skia_backend=self._use_skia_backend, prepare_function=iter_prepare_fonts)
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
        try:
            self._async_renderer.set_state(
                self._track,
                self._style,
                self._subtitle_item._extra_tracks,  # noqa: SLF001
                duration_ms=self._duration_ms,
                relayout_scope=self._style_relayout_scope,
                roll_shift_ms=roll_shift,
            )
        except TypeError:
            # Compatibility with third-party/older preview workers that only
            # implement the original two-argument embedding contract.
            self._async_renderer.set_state(self._track, self._style)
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

    def _sidecar_stage_text(self, now: float) -> Optional[str]:
        """sidecar 心跳阶段文本（忙碌徽标用）；无新鲜阶段返回 None。

        快照来自 GPU 预览 worker 的 progress_snapshot()（backend 管道线程
        整体替换发布，GUI 线程无锁读）。D2D 大任务（描边展开/字形模具
        烘焙）期间 Python 侧进度停驻，这正是「卡在哪一段」的地面真相；
        idle 心跳不展示——空闲不该顶掉 Python 侧的进度文本。
        """
        renderer = self._async_renderer
        snapshot_getter = getattr(renderer, "progress_snapshot", None)
        if not callable(snapshot_getter):
            return None
        try:
            snapshot = snapshot_getter()
        except Exception:  # noqa: BLE001 - 徽标轮询绝不向 GUI 抛错
            return None
        if not isinstance(snapshot, dict):
            return None
        phase = str(snapshot.get("phase", ""))
        label = _RENDER_SIDECAR_STAGE_LABELS.get(phase)
        if label is None:
            return None
        at = float(snapshot.get("at", 0.0) or 0.0)
        if now - at > _RENDER_SIDECAR_STAGE_FRESH_S:
            return None
        done = int(snapshot.get("done", 0) or 0)
        total = int(snapshot.get("total", 0) or 0)
        if total > 0:
            return t("字幕渲染 · {label}中 {done}/{total}", label=t(label), done=done, total=total)
        return t("字幕渲染 · {label}中", label=t(label))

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
        # sidecar 心跳阶段（地面真相）优先：D2D 大任务期间 Python 侧进度
        # 必然停驻，旧的 stalled 分支只剩阶段无关倒计时——现在能精确到
        # 「描边展开中 / 字形模具烘焙中 128/598」。
        sidecar_stage = self._sidecar_stage_text(now)
        # 进度事件停驻超阈值 = 进入无 Python 刻度的等待段（sidecar 场景构建 /
        # 首帧实现）：撤掉冻结的百分比，但保留阶段名，让用户看得出卡在哪一段。
        stalled = (
            self._render_progress_percent is not None
            and self._render_progress_at is not None
            and now - self._render_progress_at > _RENDER_PROGRESS_STALL_S
        )
        if sidecar_stage is not None:
            text = sidecar_stage
        elif stalled:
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
        if getattr(self, "uses_skia_quick_preview", False) or getattr(self, "_font_preparation_timer", None) is not None:
            return
        if (getattr(self._async_renderer, "uses_native_preview", False)
                and image.text("preview_backend") != "cpu"):
            return
        accepts_image = getattr(self._async_renderer, "accepts_realization_image", None)
        if accepts_image is not None and not accepts_image(image):
            return
        if int(t_ms) != int(self._t_ms):
            tolerance = self._async_frame_tolerance()
            if tolerance <= 0 or abs(int(t_ms) - int(self._t_ms)) > tolerance:
                return
        self._note_frame_delivered()
        self._subtitle_item.set_async_image(image)

    def _on_native_frame_presented(self, t_ms: int) -> None:
        if not getattr(self._async_renderer, "uses_native_preview", False):
            return
        # G6 下 DComp 子窗口是唯一的字幕层：任何成功 present 都要立刻清掉
        # Qt 侧可能残留的异步图。此前 t 不匹配的早退路径不清图，旧 QImage
        # 会与直画层双绘（两份字幕/错位叠加）。
        self._subtitle_item.clear_async_image()
        if int(t_ms) != int(self._t_ms):
            tolerance = self._async_frame_tolerance()
            if tolerance <= 0 or abs(int(t_ms) - int(self._t_ms)) > tolerance:
                return
        self._note_frame_delivered()
        self.framePainted.emit()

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
        self._refresh_async_target()

    def _fit_video_item_to_scene(self) -> None:
        # contain：视频帧等比完整放入输出画布，四周露出纯黑 letterbox，
        # 与导出的 scale=decrease + pad=color=black 完全一致。
        self._video_item.setPos(0, 0)
        self._video_item.setSize(QSizeF(self._output_w, self._output_h))

    def _update_letterbox_rect(self) -> None:
        """同步背景底矩形：solid 填背景色，其余填纯黑（导出 pad black 的对应物）。"""
        source = self._background_source
        color = QColor(0, 0, 0)
        if source.kind == "solid":
            solid = QColor(source.color)
            if solid.isValid():
                color = solid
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
        """DPR × scene→viewport 缩放，即视频矩形在屏幕上的物理口径。

        未做质量钳制；G6 直画用它作为渲染目标尺度，保证纹理与屏幕矩形
        逐像素对应（present 走 1:1 拷贝）。质量钳制只应作用于 G5/CPU 的
        栅格分辨率，见 :meth:`_scene_device_pixel_ratio`。
        """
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

    def _refresh_async_target(self) -> None:
        raster_scale = self._scene_device_pixel_ratio()
        self._roll_preview.source.set_render_scale(raster_scale)
        if self.uses_skia_quick_preview:
            dpr = min(raster_scale, 8, 8192 / max(self._output_w, self._output_h))
            self._quick_preview.set_target(self._output_w, self._output_h, max(0.1, dpr))
            return
        if self._async_renderer is None:
            return
        native_mode = getattr(self._async_renderer, "uses_native_preview", False)
        render_dpr = self._display_device_scale() if native_mode else (
            self._scene_device_pixel_ratio()
        )
        self._async_renderer.set_render_target(
            self._output_w,
            self._output_h,
            render_dpr,
        )
        if native_mode:
            self._sync_native_child_window(render_dpr)
        self._note_render_requested()
        self._request_prepared_frame(self._t_ms)

    def _sync_native_child_window(self, render_dpr: float) -> None:
        """按屏幕上的可见视频矩形更新 DComp 子窗口几何。

        坐标链：场景 → 视口（mapFromScene）→ 顶层窗口客户区（mapTo）→
        物理像素（× 顶层 DPR）。子窗口挂在**顶层** HWND 上而不是视口的
        原生 HWND——视口一旦 WA_NativeWindow，悬浮播放窗的标题栏/传输条
        （画在顶层 backing store 里的兄弟控件）就会被原生子窗口整体压住；
        挂顶层后子窗口只覆盖视频矩形，透明像素直接透出底下的 UI。

        ``fitInView`` 是 KeepAspectRatioByExpanding，映射矩形可能超出视口
        （视口更宽时上下溢出）；超出的部分用户本来看不见，子窗口必须裁掉，
        否则字幕会画到视口相邻的 UI 上。裁剪后纹理与窗口不再同源起点，
        通过 src_x/src_y 告诉 sidecar 从渲染纹理的哪个物理像素开始 1:1 拷贝。
        """
        window = self.window()
        viewport = self.viewport()
        if window is None or viewport is None or not self.isVisible():
            self._async_renderer.clear_native_target()
            return
        physical_w, physical_h, _ = preview_render_target_size(
            self._output_w,
            self._output_h,
            render_dpr,
        )
        dpr = max(float(window.devicePixelRatioF() or 1.0), 0.01)
        mapped_scene = self.mapFromScene(self._scene.sceneRect()).boundingRect()
        viewport_rect = QRectF(viewport.rect())
        visible = QRectF(
            max(mapped_scene.left(), viewport_rect.left()),
            max(mapped_scene.top(), viewport_rect.top()),
            0.0,
            0.0,
        )
        visible.setRight(min(mapped_scene.right(), viewport_rect.right()))
        visible.setBottom(min(mapped_scene.bottom(), viewport_rect.bottom()))
        if visible.width() < 1.0 or visible.height() < 1.0:
            self._async_renderer.clear_native_target()
            return
        top_left = self.mapTo(window, visible.topLeft().toPoint())
        win_x = int(round(top_left.x() * dpr))
        win_y = int(round(top_left.y() * dpr))
        win_w = min(max(int(round(visible.width() * dpr)), 1), physical_w)
        win_h = min(max(int(round(visible.height() * dpr)), 1), physical_h)
        src_x = min(
            max(int(round((visible.left() - mapped_scene.left()) * dpr)), 0),
            max(physical_w - win_w, 0),
        )
        src_y = min(
            max(int(round((visible.top() - mapped_scene.top()) * dpr)), 0),
            max(physical_h - win_h, 0),
        )
        self._async_renderer.set_native_target(
            int(window.winId()),
            win_x,
            win_y,
            win_w,
            win_h,
            src_x,
            src_y,
        )
        if os.environ.get("KROK_G6_GEOM_DEBUG", "0").strip().lower() in (
            "1",
            "true",
        ):
            print(
                f"[G6 geom] hwnd={int(window.winId())} win=({win_x},{win_y},"
                f"{win_w}x{win_h}) src=({src_x},{src_y}) "
                f"visible=({visible.left():.0f},{visible.top():.0f},"
                f"{visible.width():.0f}x{visible.height():.0f})",
                flush=True,
            )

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
                # 未连接过（Painter 恒 CPU，从不发射）。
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
            self._refresh_async_state()

    def _ensure_quick_preview(self) -> None:
        from krok_helper.subtitle_render.native.backend_selection import skia_direct_preview_requested

        if (self._external_player is not None and self._use_skia_backend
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
            self.set_native_preview_mode(False)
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
        self._background_source = source
        if self.uses_skia_quick_preview:
            self._quick_preview.set_background(source)
        # 缓存按路径键控且有条数上限：换背景不清空（seed 过的首帧得以复用）；
        # 只作废上一来源的在途解码请求。
        self._background_image_generation += 1
        self._background_image_inflight = None
        self._video_item.setVisible(source.kind == "video")
        self._image_item.setVisible(source.kind in {"image", "image_sequence"})
        self._update_letterbox_rect()
        self._scene.setBackgroundBrush(QBrush(QColor(stage_bg())))
        self.set_video_source(Path(source.path) if source.kind == "video" and source.path else None)
        if not self.uses_skia_quick_preview:
            self._refresh_background_image()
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
        path = self._current_background_path()
        pixmap = self._request_background_image(path)
        if pixmap is None:
            if self._image_loader is not None:
                # 首帧仍在后台解码：保留当前画面（切换来源时清空）。
                return
            pixmap = QPixmap(str(path)) if path is not None else QPixmap()
            if path is not None and not pixmap.isNull():
                self._background_pixmap_cache[path] = pixmap
                while len(self._background_pixmap_cache) > 8:
                    self._background_pixmap_cache.pop(next(iter(self._background_pixmap_cache)))
        if pixmap.isNull():
            self._image_item.setPixmap(QPixmap())
            return
        # 铺满（cover）= 等比放大裁掉超出（旧工程观感）；黑边（contain）= 等比
        # 完整放入、四周露出纯黑底（与导出 scale=decrease + pad black 一致）。
        aspect = (
            Qt.AspectRatioMode.KeepAspectRatioByExpanding
            if source.image_fit == "cover"
            else Qt.AspectRatioMode.KeepAspectRatio
        )
        scaled = pixmap.scaled(
            self._output_w,
            self._output_h,
            aspect,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._image_item.setPixmap(scaled)
        self._image_item.setPos(
            (self._output_w - scaled.width()) / 2,
            (self._output_h - scaled.height()) / 2,
        )

    def set_playing(self, playing: bool) -> None:
        self._video_playing = playing
        if self.uses_skia_quick_preview:
            self._quick_preview.clock.set_playing(playing)
        if self._roll_plan is not None and self._roll_plan.active:
            self._roll_preview.set_playing(playing)
        if self._async_renderer is not None and hasattr(self._async_renderer, "set_playing"):
            self._async_renderer.set_playing(playing)
        if not playing and self._async_renderer is not None and self._track is not None:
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
        return self._subtitle_item._track  # noqa: SLF001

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

    @property
    def current_video_frame(self):
        return None

    # ------------------------------------------------------------------ internal

    def _sync_video_position(self, *, force: bool = False) -> None:
        player = self._external_player or self._video_player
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
        self._video_player = QMediaPlayer(self)
        self._video_player.setVideoOutput(self._video_item)
        self._video_audio_out = QAudioOutput(self)
        follow_default_audio_output(self._video_audio_out)
        self._video_audio_out.setVolume(0.0)
        self._video_player.setAudioOutput(self._video_audio_out)
        return self._video_player
