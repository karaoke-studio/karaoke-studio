"""中央预览区（视频拖入 + 字幕实时渲染画布 + 时间码 / 播放滑块）。

A4 / A7：

- :class:`PreviewPanel`：DropPanel 接受视频；同时也是字幕画布容器，加载字幕
  即翻到 "populated" 状态（DropPanel 双态用 :meth:`set_track` 主动切换）
- :class:`PreviewCanvas`：``paintEvent`` 调 :func:`paint_frame` 把当前时间
  的活跃行画到 widget 上
- :class:`TransportBar`：播放 / 暂停按钮 + 时间码 + ``QSlider``。播放时优先
  走 ``QMediaPlayer``（已加载音频时），否则退化为 ``QTimer`` 视觉 tick；emit
  :pyattr:`timeChanged` 同步给画布

后续 A8/B7 之后接入 ``QMediaPlayer.setVideoSink`` 把视频帧画到画布底层。
"""

from __future__ import annotations

from krok_helper.subtitle_render.frontend.widgets.text import bind, caption, choice, t
from krok_helper.localization import refresh_bound_text

import os
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import (
    QElapsedTimer,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import (
    QColor,
    QIcon,
    QImage,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
)
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QSlider,
    QToolButton,
    QWidget,
)

from krok_helper.background_throttle import UiActivityGuard
from krok_helper.qt_audio import follow_default_audio_output
from krok_helper.ui_kit import workbench_ui_fonts
from krok_helper.subtitle_render.engine.painter import paint_frame_to_painter
from krok_helper.subtitle_render.frontend import SUBTITLE_RENDER_ASSET_DIR
from krok_helper.subtitle_render.frontend.widgets.drop_panel import DropPanel
from krok_helper.subtitle_render.frontend.preview.preview_quality import (
    DEFAULT_PREVIEW_QUALITY,
    PREVIEW_QUALITY_OPTIONS,
    normalize_preview_quality,
)
from krok_helper.subtitle_render.frontend.preview.preview_media import (
    protect_preview_source,
    qt_playback_source,
    unprotect_preview_source,
)
from krok_helper.subtitle_render.frontend.preview.roll_preview import (
    RollSegmentFrameSource,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, stage_bg, themed
from krok_helper.subtitle_render.domain.background import (
    BackgroundSource,
    background_sequence_frame_path,
)
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.domain.models import Style


PREVIEW_BG = QColor("#101010")
"""模块历史导出：外部如有引用仍可用；背景黑边现在一律纯黑对齐导出。"""
"""画布默认深色背景（A7 接入视频后这里换成视频帧）。"""

_DEFAULT_PREVIEW_FPS = 60
_TICK_INTERVAL_MS = int(1000 / _DEFAULT_PREVIEW_FPS)
"""默认 tick / 位置轮询间隔（~60Hz，对齐主流显示器 vsync）。

历史上这里曾是 8ms（120Hz）来追求"丝滑"，但实测：

- Qt 的 ``QWidget.update()`` 会自动 coalesce 到下一次 paintEvent，超过 vsync
  的额外 tick 全部被合并丢弃——重绘并不会变快
- 但 Python 端 ``elapsed → setValue → valueChanged → timeChanged → set_time``
  那条 signal-slot 链每次 tick 都要完整走一遍；125Hz 比 60Hz 多一倍纯
  Python 开销，挤占了 paintEvent 自己的时间
- 现在固定 16ms：保证 60Hz 时间精度（卡拉ok 填色单帧间隔），同时把时钟
  路径的 Python 开销直接砍半

无音频路径与有音频路径共用此常量。有音频路径下 QMediaPlayer 本身的
``positionChanged`` 粒度约 100ms，所以仍然需要这一档高频轮询配 elapsed
时钟做插值；只是不再过度采样。"""

_VIDEO_SEEK_TOLERANCE_MS = 80
"""视频预览播放器允许的轻微漂移，超过后按播放条时间校正。"""

# 音频锚定时钟（KROK_SUBTITLE_AUDIO_CLOCK，默认开，=0 回退纯墙钟）：播放时把墙钟插值出来的
# UI 时间周期性向 QMediaPlayer.position()（音频真实播放位置）收敛，使字幕/视频跟随**音频**
# 而非自走墙钟——根治「字幕跑在音频前 / 音画失步」（§10 诉求 #3）。当未来统一成单播放器时，
# 这套收敛逻辑原样复用（只是 position 来自那个唯一播放器）。
_AUDIO_CLOCK_RESYNC_MS = 250
"""偏差 > 此值（如卡顿 / seek 后）→ 直接吸附到音频位置。"""
_AUDIO_CLOCK_DEADBAND_MS = 30
"""偏差 ≤ 此值视为正常抖动，不纠（避免来回纠偏自激抖动）。"""
_AUDIO_CLOCK_GAIN = 0.1
"""中等偏差按比例缓慢收敛（每 tick 纠 10%），不产生可见跳变。"""

_FPS_REFRESH_MS = 500
"""FPS 读数刷新周期：固定节奏更新，避免「按 paint 事件更新」导致的忽高(>100)忽低(<10)。
读数语义 = **字幕预览渲染帧率**（新字幕帧/秒，不含视频重绘触发的同帧重 blit）。"""

_TRANSPORT_ICON_DIR = SUBTITLE_RENDER_ASSET_DIR


def _transport_icon(*, playing: bool) -> QIcon:
    """Load the app-owned white SVG used by the video transport overlay."""
    name = "pause.svg" if playing else "play.svg"
    return QIcon(str(_TRANSPORT_ICON_DIR / name))


def _audio_clock_enabled() -> bool:
    return os.environ.get("KROK_SUBTITLE_AUDIO_CLOCK", "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _audio_clock_anchor_correction(target_ms: int, audio_pos_ms: int) -> int:
    """让墙钟外推时间向音频真实位置收敛时，应施加到锚点的校正量（ms）。

    纯函数（便于无 Qt 单测）。``drift = 音频位置 − 当前墙钟外推时间``：
    - ``|drift| ≤ deadband``：返回 0（正常抖动不纠）；
    - ``|drift| > resync``：返回整个 drift（大偏差直接吸附，如卡顿 / seek 后）；
    - 其间：返回 drift 的一个小比例（缓慢收敛，无可见跳变）。

    常见的「字幕跑在音频前」= 墙钟比音频快 → ``drift < 0`` 小负值 → 轻微回拉，平滑消除。
    """
    drift = audio_pos_ms - target_ms
    if abs(drift) <= _AUDIO_CLOCK_DEADBAND_MS:
        return 0
    if abs(drift) > _AUDIO_CLOCK_RESYNC_MS:
        return drift
    return int(drift * _AUDIO_CLOCK_GAIN)


def decode_background_image(path: Path) -> QImage:
    """Decode one background frame (worker-thread safe; ``QImage`` is a value type)."""
    image = QImage(str(path))
    if image.isNull():
        return image
    return image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)


class PreviewCanvas(QWidget):
    """字幕预览画布：原地 ``paint_frame`` 重绘当前时刻活跃行。"""

    framePainted = Signal()
    """预览字幕层完成一次实际 paint，用于统计实时 FPS。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(240)
        self._track: Optional[TimingTrack] = None
        self._extra_tracks: list[TimingTrack] = []
        self._style: Style = Style()
        self._t_ms: int = 0
        self._duration_ms: int = 0
        self._video_path: Optional[Path] = None
        self._background_source = BackgroundSource()
        self._background_image_cache: dict[Path, QImage] = {}
        # 背景图片解码（大 PNG/JPEG 可达数百毫秒）走注入的后台加载器；命中缓存
        # 前先保持上一帧，回调到了再换图。
        self._image_loader: Optional[Callable[[Path, Callable[[object], None]], None]] = None
        self._background_image_generation: int = 0
        # latest-wins：同一时刻只允许一帧在途解码，播放推进时丢弃中间帧。
        self._background_image_inflight: Optional[Path] = None
        self._video_image: Optional[QImage] = None
        self._scaled_video_image: Optional[QImage] = None
        self._scaled_video_key: Optional[tuple[int, int, int, int]] = None
        self._video_playing: bool = False
        self._video_sink: Optional[QVideoSink] = None
        self._video_player: Optional[QMediaPlayer] = None
        self._video_audio_out: Optional[QAudioOutput] = None
        self._output_width: int = 1920
        self._output_height: int = 1080
        self._preview_quality = DEFAULT_PREVIEW_QUALITY
        self._roll_plan: object = None
        self._roll_shift_ms: int = 0
        self._roll_offset_ms: int = 0
        # 段帧/音频源与 graphics 预览共用（同一填充几何与过渡透明度口径）。
        self._roll_source = RollSegmentFrameSource(self)
        self._roll_source.frame_changed.connect(lambda: self.update())

        themed(
            self,
            lambda: (
                f"PreviewCanvas {{ background: {stage_bg()}; "
                "border: 0; "
                "border-radius: 0; }"
            ),
        )

    # ------------------------------------------------------------------ public

    def set_track(self, track: Optional[TimingTrack]) -> None:
        self._track = track
        self.update()

    def set_extra_tracks(self, tracks: list[TimingTrack]) -> None:
        self._extra_tracks = list(tracks)
        self.update()

    def set_style(self, style: Style, *, relayout_scope: str | None = None) -> None:  # noqa: ARG001
        self._style = style
        self.update()

    def set_output_size(self, width: int, height: int) -> None:
        self._output_width = max(int(width), 1)
        self._output_height = max(int(height), 1)
        self._roll_source.set_output_size(width, height)
        self.update()

    def set_preview_quality(self, quality: object) -> None:
        """Keep the raster fallback API-compatible with the graphics preview."""
        self._preview_quality = normalize_preview_quality(quality)

    def set_time(self, t_ms: int) -> None:
        if t_ms == self._t_ms:
            return
        self._t_ms = t_ms
        self._roll_source.set_time(t_ms, self._video_playing)
        self._sync_video_position(force=not self._video_playing)
        self.update()

    def set_duration(self, duration_ms: int) -> None:
        self._duration_ms = max(int(duration_ms), 0)
        self.update()

    def set_roll_plan(self, plan: object) -> None:
        """raster 回退画布的前黑/后黑支持：与 graphics 预览共用段帧源。

        段背景（视频/动图/序列/纯色）与过渡透明度用同一套填充几何与
        ``roll_layer_alphas`` 口径渲染，与导出严格一致。
        """
        if self._roll_plan == plan:
            return
        self._roll_plan = plan
        self._roll_shift_ms = int(getattr(plan, "lyric_shift_ms", 0) or 0)
        self._roll_offset_ms = int(getattr(plan, "pre_ms", 0) or 0)
        self._roll_source.set_plan(plan)
        # 暂停在正片中时切换前黑：主播放器要按新偏移重新定位（否则停在
        # display 坐标上，首帧落在错误画面）。set_time 同值会早退，这里显式同步。
        self._sync_video_position(force=True)
        self.update()

    def set_roll_playing(self, playing: bool) -> None:
        self._roll_source.set_playing(playing)

    def set_roll_preview_volume(self, percent: int) -> None:
        self._roll_source.set_volume(max(0, min(100, int(percent))) / 100.0)

    def set_roll_preview_quality(self, quality: object = "high") -> None:
        self._roll_source.set_preview_quality(quality)

    def roll_audio_display_position(self, t_ms: int):
        return self._roll_source.audio_display_position(t_ms)

    def _roll_main_alpha(self) -> float:
        if self._roll_plan is None or not getattr(self._roll_plan, "active", False):
            return 1.0
        return self._roll_source.alphas_at(self._t_ms).main_alpha

    def _paint_roll_layers(self, painter, *, pre_pass: bool) -> None:
        """画前黑/后黑段层与白闪层（层序：前黑 → 主背景 → 后黑 → 白闪）。

        段层直接用与 graphics 预览/导出同一口径的填充几何与
        ``roll_layer_alphas`` 透明度，画到输出目标矩形。
        """
        if self._roll_plan is None or not getattr(self._roll_plan, "active", False):
            return
        source = self._roll_source
        alphas = source.alphas_at(self._t_ms)
        x, y, w, h = self._fit_output_rect(max(self.width(), 1), max(self.height(), 1))
        target = QRectF(float(x), float(y), float(w), float(h))
        segments = (
            ((source.pre, alphas.pre_alpha),)
            if pre_pass
            else ((source.post, alphas.post_alpha),)
        )
        for segment, alpha in segments:
            if segment is None or alpha <= 0.001:
                continue
            painter.setOpacity(max(0.0, min(1.0, alpha)))
            if segment.source_kind == "solid":
                painter.fillRect(target, source.solid_color(segment))
            else:
                pixmap = source.layer_pixmap(segment)
                if pixmap is not None and not pixmap.isNull():
                    painter.drawPixmap(
                        target,
                        pixmap,
                        QRectF(0.0, 0.0, pixmap.width(), pixmap.height()),
                    )
            painter.setOpacity(1.0)
        if not pre_pass and alphas.flash_alpha > 0.001:
            painter.setOpacity(max(0.0, min(1.0, alphas.flash_alpha)))
            painter.fillRect(target, QColor(255, 255, 255))
            painter.setOpacity(1.0)


    @property
    def current_time_ms(self) -> int:
        return self._t_ms

    def set_video_source(self, path: Optional[Path]) -> None:
        """Load / clear the background video used by the preview canvas."""
        if self._video_player is not None:
            self._video_player.pause()
        if path != self._video_path:
            unprotect_preview_source(self._video_path)
            protect_preview_source(path)
        self._video_path = path
        self._video_image = None
        self._scaled_video_image = None
        self._scaled_video_key = None
        if path is None:
            if self._video_player is not None:
                self._video_player.setSource(QUrl())
            self.update()
            return
        if not path.is_file():
            self.update()
            return
        playback_path = qt_playback_source(path)
        player = self._ensure_video_player()
        player.setSource(QUrl.fromLocalFile(str(playback_path)))
        # display 坐标 → 媒体坐标（前黑开启时可能尚未进入主视频）。
        player.setPosition(max(self._t_ms - self._roll_offset_ms, 0))
        if self._video_playing:
            player.play()
        self.update()

    def set_background_source(self, source: BackgroundSource) -> None:
        self._background_source = source
        # 缓存按路径键控且有条数上限：换背景不清空（seed 过的首帧得以复用，
        # 切回上一张图也免二次解码）；只作废上一来源的在途解码请求。
        self._background_image_generation += 1
        self._background_image_inflight = None
        self.set_video_source(Path(source.path) if source.kind == "video" and source.path else None)
        if source.kind in {"image", "image_sequence"}:
            image_path = (
                background_sequence_frame_path(
                    source, max(self._t_ms - self._roll_offset_ms, 0)
                )
                if source.kind == "image_sequence"
                else Path(source.path) if source.path else None
            )
            image = self._request_background_image(image_path)
            self._video_image = (
                image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
                if image is not None and not image.isNull()
                else None
            )
        self.update()

    def set_image_loader(
        self,
        loader: Optional[Callable[[Path, Callable[[object], None]], None]],
    ) -> None:
        """Inject the off-thread background image decoder (``None`` = decode inline)."""
        self._image_loader = loader

    def seed_background_image(self, path: Path, image: Optional[QImage]) -> None:
        """Store an already-decoded background frame so the preview need not decode twice."""
        if image is None or image.isNull():
            return
        key = Path(path)
        self._store_background_image(key, image)
        if self._background_image_inflight == key:
            self._background_image_inflight = None
        current = self._current_background_image_path()
        if current is not None and current == key:
            self._video_image = image
            self._scaled_video_image = None
            self._scaled_video_key = None
            self.update()

    def _current_background_image_path(self) -> Optional[Path]:
        source = self._background_source
        if source.kind == "image":
            return Path(source.path) if source.path else None
        if source.kind == "image_sequence":
            return background_sequence_frame_path(
                source, max(self._t_ms - self._roll_offset_ms, 0)
            )
        return None

    def _request_background_image(self, path: Optional[Path]) -> Optional[QImage]:
        """Return the cached decode, or schedule it off-thread and return ``None``."""
        if path is None:
            return None
        cached = self._background_image_cache.get(path)
        if cached is not None:
            return cached
        loader = self._image_loader
        if loader is None:
            # 没有注入后台加载器（单测 / 独立嵌入）：退回同步解码。
            return self._load_background_image(path)
        if self._background_image_inflight is not None:
            # 上一帧仍在解码：丢弃中间帧，等它落地后按当时的最新帧再请求。
            return None
        self._background_image_inflight = path
        generation = self._background_image_generation

        def ready(image: object) -> None:
            if self._background_image_inflight == path:
                self._background_image_inflight = None
            self._on_background_image_ready(path, image, generation)
            # latest-wins：等待期间播放/seek 又换了帧时，立刻补请求当前帧，
            # 否则暂停后画面会停在旧帧直到下一次 set_time。
            if generation != self._background_image_generation:
                return
            current = self._current_background_image_path()
            if current is not None and current != path:
                self._request_background_image(current)

        loader(path, ready)
        return None

    def _on_background_image_ready(
        self,
        path: Path,
        image: object,
        generation: int,
    ) -> None:
        if generation != self._background_image_generation:
            return
        if not isinstance(image, QImage) or image.isNull():
            # 解码失败：当前帧确实指向这张图时清空，别把上一张图当成结果。
            if self._current_background_image_path() == path:
                self._video_image = None
                self._scaled_video_image = None
                self._scaled_video_key = None
                self.update()
            return
        self._store_background_image(path, image)
        if self._current_background_image_path() == path:
            self._video_image = image
            self._scaled_video_image = None
            self._scaled_video_key = None
            self.update()

    def _store_background_image(self, path: Path, image: QImage) -> None:
        self._background_image_cache[path] = image
        while len(self._background_image_cache) > 8:
            self._background_image_cache.pop(next(iter(self._background_image_cache)))

    def set_playing(self, playing: bool) -> None:
        """Mirror the transport state into the silent video preview player."""
        self._video_playing = playing
        self._roll_source.set_playing(playing)
        if self._video_path is None:
            return
        if playing:
            self._sync_video_position(force=True)
            if self._video_player is not None:
                self._video_player.play()
        else:
            if self._video_player is not None:
                self._video_player.pause()
            self._sync_video_position(force=True)

    @property
    def has_video_source(self) -> bool:
        return self._video_path is not None

    @property
    def current_video_frame(self) -> Optional[QImage]:
        return self._video_image

    # ------------------------------------------------------------------ paint

    def paintEvent(self, event):  # noqa: N802 — Qt API
        dpr = self.devicePixelRatioF() or 1.0
        logical_w = max(self.width(), 1)
        logical_h = max(self.height(), 1)
        painter = QPainter(self)
        try:
            solid = QColor(self._background_source.color)
            painter.fillRect(
                self.rect(),
                # 非 solid 背景时画布底是纯黑：视频/图片 contain 后的黑边与
                # 导出 pad=...:color=black 严格一致（solid 才用背景色）。
                QColor(0, 0, 0),
            )
            self._paint_roll_layers(painter, pre_pass=True)
            main_alpha = self._roll_main_alpha()
            if main_alpha <= 0.001:
                target = None
            elif main_alpha >= 1.0:
                painter.fillRect(self.rect(), solid if self._background_source.kind == "solid" and solid.isValid() else QColor(0, 0, 0))
                target = self._paint_background_video(painter, logical_w, logical_h, dpr)
            else:
                main_layer = QPixmap(self.size())
                main_layer.fill(solid if self._background_source.kind == "solid" and solid.isValid() else QColor(0, 0, 0))
                main_painter = QPainter(main_layer)
                try:
                    target = self._paint_background_video(main_painter, logical_w, logical_h, dpr)
                finally:
                    main_painter.end()
                painter.setOpacity(main_alpha)
                painter.drawPixmap(0, 0, main_layer)
                painter.setOpacity(1.0)
            self._paint_roll_layers(painter, pre_pass=False)
            if target is None:
                target = self._fit_output_rect(logical_w, logical_h)
            x, y, target_w, target_h = target
            painter.save()
            try:
                painter.setClipRect(QRectF(x, y, target_w, target_h))
                painter.translate(x, y)
                painter.scale(
                    target_w / self._output_width,
                    target_h / self._output_height,
                )
                self._paint_subtitles(painter)
            finally:
                painter.restore()
        finally:
            painter.end()
        self.framePainted.emit()

    def _paint_subtitles(self, painter: QPainter) -> None:
        paint_frame_to_painter(
            painter,
            self._output_width,
            self._output_height,
            self._track,
            self._t_ms,
            self._style,
            self._extra_tracks,
            duration_ms=self._duration_ms,
            roll_shift_ms=self._roll_shift_ms,
        )

    # ------------------------------------------------------------------ video

    def _on_video_frame_changed(self, frame) -> None:
        if not frame.isValid():
            return
        image = frame.toImage()
        if image.isNull():
            return
        self._video_image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        self._scaled_video_image = None
        self._scaled_video_key = None
        self.update()

    def _sync_video_position(self, *, force: bool = False) -> None:
        if self._background_source.kind == "image_sequence":
            image_path = background_sequence_frame_path(self._background_source, max(self._t_ms - self._roll_offset_ms, 0))
            image = self._request_background_image(image_path)
            if image is None:
                # 该帧仍在后台解码：保留上一帧，回调到了再换（不闪烁）。
                return
            self._video_image = (
                image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
                if not image.isNull() else None
            )
            self._scaled_video_image = None
            self._scaled_video_key = None
            return
        if self._video_path is None or self._video_player is None:
            return
        media_t = max(self._t_ms - self._roll_offset_ms, 0)
        current = self._video_player.position()
        if force or abs(current - media_t) > _VIDEO_SEEK_TOLERANCE_MS:
            self._video_player.setPosition(media_t)

    def _load_background_image(self, path: Optional[Path]) -> QImage:
        if path is None:
            return QImage()
        cached = self._background_image_cache.get(path)
        if cached is not None:
            return cached
        image = decode_background_image(path)
        if image.isNull():
            return image
        self._store_background_image(path, image)
        return image

    def _ensure_video_player(self) -> QMediaPlayer:
        if self._video_player is not None:
            return self._video_player
        self._video_sink = QVideoSink(self)
        self._video_sink.videoFrameChanged.connect(self._on_video_frame_changed)
        self._video_player = QMediaPlayer(self)
        self._video_player.setVideoSink(self._video_sink)
        self._video_audio_out = QAudioOutput(self)
        follow_default_audio_output(self._video_audio_out)
        self._video_audio_out.setVolume(0.0)
        self._video_player.setAudioOutput(self._video_audio_out)
        return self._video_player

    def _scaled_background_video(
        self,
        logical_w: int,
        logical_h: int,
        dpr: float,
    ) -> Optional[QImage]:
        media_t = max(self._t_ms - self._roll_offset_ms, 0)
        if (
            self._video_path is not None
            and self._video_player is not None
            and self._video_player.duration() > 0
            and media_t >= self._video_player.duration()
        ):
            return None
        if self._video_image is None or self._video_image.isNull():
            return None
        canvas_x, canvas_y, canvas_w, canvas_h = self._fit_output_rect(
            logical_w, logical_h
        )
        phys_w = max(int(round(canvas_w * dpr)), 1)
        phys_h = max(int(round(canvas_h * dpr)), 1)
        # 缓存 DPR-aware 视频帧：物理尺寸 = 逻辑 × dpr。
        # 直接按物理像素缩放视频帧 → 物理分辨率渲染 → 不糊；最后用物理坐标
        # 绘制（painter.drawImage 在 dpr-aware image 上默认是逻辑坐标系，
        # 这里把 frame 自身也 setDevicePixelRatio 同步，绘制时就按逻辑落点）。
        # 视频固定 contain（等比完整放入）；图片/图片序列按 image_fit 选
        # 铺满（cover，等比放大裁掉超出）或黑边（contain）——与主预览、
        # 导出同一套语义。
        source = self._background_source
        cover = source.kind in {"image", "image_sequence"} and source.image_fit == "cover"
        aspect = (
            Qt.AspectRatioMode.KeepAspectRatioByExpanding
            if cover
            else Qt.AspectRatioMode.KeepAspectRatio
        )
        dpr_key = int(round(dpr * 1000))
        cache_key = (
            int(self._video_image.cacheKey()),
            phys_w,
            phys_h,
            dpr_key,
        )
        frame = self._scaled_video_image
        if frame is None or self._scaled_video_key != cache_key:
            frame = self._video_image.scaled(
                QSize(phys_w, phys_h),
                aspect,
                Qt.TransformationMode.SmoothTransformation,
            )
            frame.setDevicePixelRatio(dpr)
            self._scaled_video_image = frame
            self._scaled_video_key = cache_key
        return frame

    def _paint_background_video(
        self,
        painter: QPainter,
        logical_w: int,
        logical_h: int,
        dpr: float,
    ) -> Optional[tuple[int, int, int, int]]:
        frame = self._scaled_background_video(logical_w, logical_h, dpr)
        if frame is None:
            return None
        # 背景绘制与字幕共用同一个输出画布区域；cover 时帧向四周溢出，
        # 由调用方的 clip 裁回画布。
        canvas_x, canvas_y, canvas_w, canvas_h = self._fit_output_rect(
            logical_w, logical_h
        )
        logical_frame_w = int(round(frame.width() / dpr))
        logical_frame_h = int(round(frame.height() / dpr))
        x = canvas_x + (canvas_w - logical_frame_w) // 2
        y = canvas_y + (canvas_h - logical_frame_h) // 2
        painter.drawImage(x, y, frame)
        return (canvas_x, canvas_y, canvas_w, canvas_h)

    def _fit_output_rect(self, logical_w: int, logical_h: int) -> tuple[int, int, int, int]:
        output_aspect = self._output_width / self._output_height
        widget_aspect = logical_w / logical_h
        if widget_aspect >= output_aspect:
            target_h = logical_h
            target_w = int(round(target_h * output_aspect))
        else:
            target_w = logical_w
            target_h = int(round(target_w / output_aspect))
        x = (logical_w - target_w) // 2
        y = (logical_h - target_h) // 2
        return (x, y, max(target_w, 1), max(target_h, 1))


def _use_graphics_preview() -> bool:
    """默认走档2 ``QGraphicsView`` 路径——vsync 对齐 + 视频走 Qt 原生 GPU。

    设环境变量 ``KROK_SUBTITLE_PREVIEW=raster`` 可强制回退到旧版手画式
    :class:`PreviewCanvas`，便于 A/B 对比或回退。
    """
    return os.environ.get("KROK_SUBTITLE_PREVIEW", "graphics").lower() != "raster"


class PreviewPanel(DropPanel):
    """预览面板：空态拖入视频 / populated 后显示画布。

    内部 canvas 默认是 :class:`PreviewGraphicsView`（档2 QGraphicsView 路径）。
    """

    gpuFallback = Signal(str)
    skiaFallback = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(
            extensions={
                ".mp4", ".mkv", ".mov", ".webm", ".avi", ".flv",
                ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff",
                ".yurika",
                ".n3proj",
            },
            empty_title="拖入背景素材",
            empty_hint="拖入视频、静态图片、Yurika 工程（.yurika）\n或 N3 项目（.n3proj），也可用下方按钮选择图片序列 / 纯色\n\n（仅加载字幕也可直接预览）",
            empty_icon="🎬",
            parent=parent,
        )
        if _use_graphics_preview():
            # 延迟 import：QGraphicsVideoItem 依赖 QtMultimediaWidgets，
            # 测试 raster 路径时不需要加载。
            from krok_helper.subtitle_render.frontend.preview.preview_graphics import (
                PreviewGraphicsView,
            )
            self._canvas = PreviewGraphicsView()
        else:
            self._canvas = PreviewCanvas()
        gpu_fallback = getattr(self._canvas, "gpuFallback", None)
        if gpu_fallback is not None:
            gpu_fallback.connect(self.gpuFallback.emit)
        skia_fallback = getattr(self._canvas, "skiaFallback", None)
        if skia_fallback is not None:
            skia_fallback.connect(self.skiaFallback.emit)
        self.set_content(self._canvas)

    # ------------------------------------------------------------------ public

    def set_track(self, track: Optional[TimingTrack]) -> None:
        """加载字幕后调：切到 populated 状态并把 track 喂给画布。"""
        self._canvas.set_track(track)
        if track is not None and track.lines:
            self.set_populated(True)

    def set_extra_tracks(self, tracks: list[TimingTrack]) -> None:
        """副字幕源（N3 多歌词文件）：与主轨同帧叠绘；raster 旧画布不支持时忽略。"""
        setter = getattr(self._canvas, "set_extra_tracks", None)
        if setter is not None:
            setter(list(tracks))

    def set_time(self, t_ms: int) -> None:
        self._canvas.set_time(t_ms)

    def seek(self, t_ms: int) -> None:
        if (seek := getattr(self._canvas, 'seek', None)) is not None:
            seek(t_ms)

    def set_preview_fps(self, fps: float) -> None:
        if (setter := getattr(self._canvas, 'set_preview_fps', None)) is not None:
            setter(fps)

    def set_duration(self, duration_ms: int) -> None:
        setter = getattr(self._canvas, "set_duration", None)
        if setter is not None:
            setter(duration_ms)

    def set_roll_plan(self, plan: object) -> None:
        setter = getattr(self._canvas, "set_roll_plan", None)
        if setter is not None:
            setter(plan)

    def set_roll_preview_volume(self, percent: int) -> None:
        setter = getattr(self._canvas, "set_roll_preview_volume", None)
        if setter is not None:
            setter(percent)

    def set_roll_preview_quality(self, quality: object = "high") -> None:
        setter = getattr(self._canvas, "set_roll_preview_quality", None)
        if setter is not None:
            setter(quality)

    def roll_audio_display_position(self, t_ms: int):
        getter = getattr(self._canvas, "roll_audio_display_position", None)
        return getter(t_ms) if getter is not None else None

    def set_style(self, style: Style, *, relayout_scope: str | None = None) -> None:
        """样式变化；``relayout_scope`` 见画布 ``set_style``（None = 全量重排）。"""
        try:
            self._canvas.set_style(style, relayout_scope=relayout_scope)
        except TypeError:
            self._canvas.set_style(style)

    def set_gpu_preview_enabled(self, enabled: bool) -> bool:
        setter = getattr(self._canvas, "set_gpu_preview_enabled", None)
        if setter is None:
            return False
        return setter(bool(enabled)) is not False

    def set_skia_backend_enabled(self, enabled: bool, *, gpu_enabled: bool) -> bool:
        setter = getattr(self._canvas, "set_skia_backend_enabled", None)
        if setter is None:
            return False
        setter(enabled, gpu_enabled=gpu_enabled)
        return True

    def current_subtitle_frame(self) -> QImage | None:
        getter = getattr(self._canvas, "current_subtitle_frame", None)
        return getter() if getter is not None else None

    def set_native_preview_mode(self, enabled: bool) -> bool:
        """G6↔G5 热切换转发（canvas 实现）；画布不支持时返回 False。"""
        setter = getattr(self._canvas, "set_native_preview_mode", None)
        if setter is None:
            return False
        return setter(bool(enabled))

    @property
    def uses_native_preview(self) -> bool:
        """当前渲染器是否处于 G6 直画模式（主窗口模式上报用）。

        主窗口曾直接读 `_preview_panel._async_renderer`——该属性在面板上
        不存在，模式上报永远误报 G5（2026-10 用户按控制台判断「无法切换
        到 G6」，实际切换是成功的）。
        """
        renderer = getattr(self._canvas, "_async_renderer", None)
        return bool(renderer and getattr(renderer, "uses_native_preview", False))

    @property
    def native_target_established(self) -> bool:
        renderer = getattr(self._canvas, "_async_renderer", None)
        return bool(
            renderer and getattr(renderer, "native_target_established", False)
        )

    @property
    def uses_skia_quick_preview(self) -> bool:
        return bool(getattr(self._canvas, 'uses_skia_quick_preview', False))

    @property
    def skia_quick_target_established(self) -> bool:
        return bool(getattr(self._canvas, 'skia_quick_target_established', False))

    def set_preview_quality(self, quality: object) -> None:
        setter = getattr(self._canvas, "set_preview_quality", None)
        if setter is not None:
            setter(normalize_preview_quality(quality))

    def set_output_size(self, width: int, height: int) -> None:
        self._canvas.set_output_size(width, height)

    def set_video_source(self, path: Optional[Path]) -> None:
        self._canvas.set_video_source(path)
        if path is not None:
            self.set_populated(True)

    def set_background_source(self, source: BackgroundSource) -> None:
        setter = getattr(self._canvas, "set_background_source", None)
        if setter is not None:
            setter(source)
        else:
            self.set_video_source(Path(source.path) if source.kind == "video" and source.path else None)
        self.set_populated(True)

    def set_image_loader(
        self,
        loader: Optional[Callable[[Path, Callable[[object], None]], None]],
    ) -> None:
        """Forward the off-thread background image decoder to the active canvas."""
        setter = getattr(self._canvas, "set_image_loader", None)
        if setter is not None:
            setter(loader)

    def seed_background_image(self, path: Path, image: object) -> None:
        """Hand a worker-decoded frame to the canvas so it is not decoded twice."""
        setter = getattr(self._canvas, "seed_background_image", None)
        if setter is not None:
            setter(path, image)

    def set_playing(self, playing: bool) -> None:
        self._canvas.set_playing(playing)

    def use_external_player(self, controller) -> bool:
        """单播放器统一：把画布视频输出接到共享 controller。返回是否成功接上。

        当前仅 graphics 画布支持；raster 回退暂不支持（返回 False，调用方据此回退旧路径）。
        """
        canvas = self._canvas
        if hasattr(canvas, "use_external_player"):
            canvas.use_external_player(controller)
            return True
        return False

    @property
    def canvas(self) -> PreviewCanvas:
        return self._canvas


class PlayerProgressSlider(QSlider):
    """播放器风格进度条：细圆角轨道 + 圆形拖点，避免默认方形 handle。"""

    def __init__(self, orientation: Qt.Orientation, parent: Optional[QWidget] = None) -> None:
        super().__init__(orientation, parent)
        self.setMouseTracking(True)
        self.setFixedHeight(24)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(360, 24)

    def paintEvent(self, event):  # noqa: N802
        if self.orientation() != Qt.Orientation.Horizontal:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        margin = 7.0
        track_h = 3.5
        y = self.height() / 2.0
        track_w = max(1.0, self.width() - margin * 2)
        minimum = self.minimum()
        span = max(1, self.maximum() - minimum)
        ratio = max(0.0, min(1.0, (self.value() - minimum) / span))

        base = QRectF(margin, y - track_h / 2.0, track_w, track_h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 105))
        painter.drawRoundedRect(base, track_h / 2.0, track_h / 2.0)

        if ratio > 0:
            played = QRectF(margin, y - track_h / 2.0, track_w * ratio, track_h)
            painter.setBrush(QColor("#5AA9FF"))
            painter.drawRoundedRect(played, track_h / 2.0, track_h / 2.0)

        x = margin + track_w * ratio
        painter.setBrush(QColor(0, 0, 0, 80))
        painter.drawEllipse(QRectF(x - 7.5, y - 7.5, 15.0, 15.0))
        painter.setBrush(QColor("#FFFFFF"))
        painter.setPen(QPen(QColor("#5AA9FF"), 2.0))
        painter.drawEllipse(QRectF(x - 5.5, y - 5.5, 11.0, 11.0))

    def mousePressEvent(self, event: QMouseEvent):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._set_value_from_x(event.position().x())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent):  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._set_value_from_x(event.position().x())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def _set_value_from_x(self, x: float) -> None:
        margin = 7.0
        track_w = max(1.0, self.width() - margin * 2)
        ratio = max(0.0, min(1.0, (x - margin) / track_w))
        self.setValue(int(round(self.minimum() + (self.maximum() - self.minimum()) * ratio)))


class TransportBar(QWidget):
    """播放控件 + 时间码 + 进度条。

    播放路径：
    - **有音频** → ``QMediaPlayer`` 推音频流，``positionChanged`` 反馈滑块位置
    - **无音频** → 内部 ``QTimer`` 视觉 tick，根据 ``QElapsedTimer`` 累加时间

    任意一条路径推进 → 同步刷新滑块 → emit :pyattr:`timeChanged`，画布订阅
    重绘。用户拖滑块也走同一条路径回写到 player / 重置 tick 锚点。
    """

    timeChanged = Signal(int)
    """滑块拖动 / 程序设值 / 播放推进时 emit 当前时间（毫秒）。"""
    seekRequested = Signal(int)
    """只有显式 seek 才会开启新的媒体时间代次。"""

    playbackStateChanged = Signal(bool)
    previewFrameRateChanged = Signal(float)
    """播放 / 暂停状态变化时 emit，供视频预览层同步静音视频播放器。"""

    previewQualityChanged = Signal(str)
    """用户切换预览质量时 emit 稳定的 low / medium / high 键。"""

    previewVolumeChanged = Signal(int)
    """预览音量变化时 emit 0-100（前黑/后黑段音频跟随同一音量）。"""

    controlsChanged = Signal()
    """Programmatic changes to the presentation state (no user-edit signal)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("TransportBar")
        self.setFixedHeight(44)
        themed(
            self,
            lambda: (
                f"#TransportBar {{ background: transparent; "
                f"border-top: 1px solid {palette().card_border}; }}"
            ),
        )

        # ── 子控件 ─────────────────────────────────────────────────
        self._play_btn = QToolButton(self)
        self._play_btn.setIcon(_transport_icon(playing=False))
        self._play_btn.setIconSize(QSize(24, 24))
        bind(self._play_btn.setAccessibleName, "播放")
        bind(self._play_btn.setToolTip, "播放 / 暂停 (Space)")
        self._play_btn.setFixedSize(32, 32)
        self._play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        themed(
            self._play_btn,
            lambda: (
                """
                QToolButton {
                    background: transparent;
                    border: 0;
                    border-radius: 16px;
                }
                QToolButton:hover {
                    background: rgba(255, 255, 255, 40);
                }
                QToolButton:pressed {
                    background: rgba(255, 255, 255, 64);
                }
                """
            ),
        )
        self._play_btn.clicked.connect(self.toggle_play)

        self._slider = PlayerProgressSlider(Qt.Orientation.Horizontal, self)
        self._slider.setMinimum(0)
        self._slider.setMaximum(60_000)
        self._slider.setValue(0)
        self._slider.setSingleStep(50)
        self._slider.setPageStep(1000)
        self._slider.valueChanged.connect(self._on_slider_changed)

        self._timecode = QLabel("00:00.00", self)
        workbench_ui_fonts().bind_fixed(self._timecode)
        themed(
            self._timecode,
            lambda: (
                f"color: {palette().text_primary}; "
                f"font-size: 10pt;"
            ),
        )
        self._timecode.setFixedWidth(80)
        self._timecode.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self._fps_label = QLabel("FPS --", self)
        workbench_ui_fonts().bind_fixed(self._fps_label)
        themed(
            self._fps_label,
            lambda: (
                f"color: {palette().text_secondary}; "
                f"font-size: 9.5pt;"
            ),
        )
        self._fps_label.setFixedWidth(58)
        self._fps_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self._preview_quality_label = caption(QLabel("预览质量", self))
        self._preview_quality_label.setFixedWidth(56)
        self._preview_quality_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._preview_quality_label.setStyleSheet(
            f"color: {palette().text_secondary}; font-size: 9pt;"
        )

        self._preview_quality_combo = QComboBox(self)
        bind(self._preview_quality_combo.setAccessibleName, "预览质量")
        self._preview_quality_combo.setFixedWidth(108)
        self._preview_quality_combo.setMinimumHeight(28)
        for key, label, _scale in PREVIEW_QUALITY_OPTIONS:
            choice(self._preview_quality_combo, label, userData=key)
        self.set_preview_quality(DEFAULT_PREVIEW_QUALITY)
        self._preview_quality_combo.currentIndexChanged.connect(
            self._on_preview_quality_changed
        )

        self._volume_label = caption(QLabel("音量", self))
        bind(self._volume_label.setToolTip, "预览音量")
        themed(
            self._volume_label,
            lambda: f"color: {palette().text_secondary}; font-size: 9pt;",
        )
        self._volume_label.setFixedWidth(28)
        self._volume_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # 复用自绘播放轨道，避免 Windows 原生 QSlider 在深色悬浮栏上
        # 绘制一块白色的控件底板。
        self._volume_slider = PlayerProgressSlider(Qt.Orientation.Horizontal, self)
        self._volume_slider.setObjectName("PreviewVolumeSlider")
        bind(self._volume_slider.setAccessibleName, "预览音量")
        self._volume_slider.setRange(0, 100)
        self._volume_slider.setValue(100)
        self._volume_slider.setFixedWidth(64)
        bind(self._volume_slider.setToolTip, "预览音量：100%")
        self._volume_slider.valueChanged.connect(self._on_volume_changed)

        # ── 布局 ───────────────────────────────────────────────────
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(10)
        layout.addWidget(self._play_btn)
        layout.addWidget(self._slider, 1)
        layout.addWidget(self._timecode)
        layout.addWidget(self._fps_label)
        layout.addWidget(self._preview_quality_label)
        layout.addWidget(self._preview_quality_combo)
        layout.addWidget(self._volume_label)
        layout.addWidget(self._volume_slider)

        # ── 音频播放（QMediaPlayer，真实非空音频文件才懒创建） ────────
        self._player: Optional[QMediaPlayer] = None
        self._audio_out: Optional[QAudioOutput] = None
        self._has_audio = False
        # 单播放器统一（步骤2，§10.9）：attach_playback_controller 后用共享 controller
        # 取代自建音频 player（同一个播放器同时驱动音视频）。controller=None → 旧路径完全不变。
        self._controller = None

        # ── 无音频时的视觉 tick ─────────────────────────────────────
        self._preview_fps = _DEFAULT_PREVIEW_FPS
        self._tick_timer = QTimer(self)
        self._tick_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._tick_timer.setInterval(_TICK_INTERVAL_MS)
        self._tick_timer.timeout.connect(self._on_tick)
        self._tick_anchor_ms: int = 0
        self._tick_anchor_real = QElapsedTimer()

        # ── 有音频时的预览主时钟 ─────────────────────────────────
        # QMediaPlayer.position()/positionChanged 在 Windows 后端上经常只有几十
        # ms 甚至 100ms 粒度。字幕填色要稳定接近预览帧率，所以播放期用
        # QElapsedTimer 推进 UI 时间，QMediaPlayer 只负责音频输出。
        self._position_poll_timer = QTimer(self)
        self._position_poll_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._position_poll_timer.setInterval(_TICK_INTERVAL_MS)
        self._position_poll_timer.timeout.connect(self._on_audio_clock_tick)

        # 抑制 player ↔ slider 反馈环
        self._suppress_seek: bool = False
        self._playing_state: bool = False
        # 前黑/后黑：主媒体 display 偏移（0 = 未启用）。
        self._roll_offset_ms: int = 0
        # 跨段音频锚定源：display t → 段音频 display 位置（None = 无）。
        self._roll_audio_position_provider = None
        # FPS = 字幕预览渲染帧率。计数来自「新字幕帧」（异步 worker 产出 / 同步新 t 重栅），
        # 固定 _FPS_REFRESH_MS 周期刷新读数（不再按 paint 事件刷新 → 不忽高忽低）。
        self._fps_timer = QElapsedTimer()
        self._fps_window_frames = 0
        self._fps_timer.start()
        self._fps_update_timer = QTimer(self)
        self._fps_update_timer.setInterval(_FPS_REFRESH_MS)
        self._fps_update_timer.timeout.connect(self._refresh_fps_label)
        self._fps_update_timer.start()
        # FPS 读数是纯 UI 文本：页面切走/窗口最小化时停，恢复时立即补一次
        self._ui_guard = UiActivityGuard(self)
        self._ui_guard.manage(self._fps_update_timer, on_resume=self._refresh_fps_label)

    # ------------------------------------------------------------------ public API

    def set_duration(self, ms: int) -> None:
        """设置时间轴总长（毫秒），决定滑块最大值。"""
        ms = max(ms, 1000)
        self._slider.setMaximum(ms)
        self.controlsChanged.emit()

    def set_roll_plan(self, plan: object) -> None:
        """前黑/后黑时间线：主媒体按 display = 媒体位置 + 前黑偏移 映射。

        前黑区间（媒体头之前）与后黑尾段走视觉时钟（QElapsedTimer tick），
        与既有「媒体早于时间轴结束」的 tail 机制同一思路；若该段配了音频，
        ``_roll_audio_position_provider`` 提供的段播放器位置作为锚定源收敛
        （跨段音画锁相，与主媒体音频时钟同一 deadband/收敛参数）。
        """
        offset = int(getattr(plan, "pre_ms", 0) or 0)
        if offset == self._roll_offset_ms:
            return
        self._roll_offset_ms = offset
        self._on_slider_changed(self.current_time_ms)

    def _media_head_active(self) -> bool:
        """当前 display 时刻落在前黑区间（主媒体尚未开始）。"""
        if self._roll_offset_ms <= 0:
            return False
        player = self._controller if self._use_controller() else self._player
        if player is None:
            return False
        return self.current_time_ms < self._roll_offset_ms

    def _media_display_offset(self) -> int:
        return self._roll_offset_ms

    def set_roll_audio_position_provider(self, provider) -> None:
        """注入段音频锚定源（``fn(display_ms) -> display 位置或 None``）。"""
        self._roll_audio_position_provider = provider

    def set_preview_fps(self, fps: int | float) -> None:
        """设置预览播放时钟帧率；预览定时器只控制刷新请求频率。"""
        normalized = max(float(fps), 0.001)
        self._preview_fps = normalized
        interval = max(1, int(1000 / normalized))
        self._tick_timer.setInterval(interval)
        self._position_poll_timer.setInterval(interval)
        self.previewFrameRateChanged.emit(normalized)

    def set_preview_quality(self, quality: object) -> None:
        """Select a preview-quality tier without emitting a user-change signal."""
        normalized = normalize_preview_quality(quality)
        index = self._preview_quality_combo.findData(normalized)
        blocked = self._preview_quality_combo.blockSignals(True)
        try:
            self._preview_quality_combo.setCurrentIndex(index if index >= 0 else 0)
        finally:
            self._preview_quality_combo.blockSignals(blocked)
        self._update_preview_quality_tooltip()
        self.controlsChanged.emit()

    def preview_quality(self) -> str:
        return normalize_preview_quality(self._preview_quality_combo.currentData())

    def set_time(self, ms: int) -> None:
        """程序设置当前时间，会触发 :pyattr:`timeChanged`。"""
        ms = max(0, min(ms, self._slider.maximum()))
        if ms == self._slider.value():
            self._update_timecode(ms)
            return
        self._slider.setValue(ms)  # 触发 valueChanged → timeChanged

    def attach_playback_controller(self, controller) -> None:
        """单播放器统一（步骤2）：用共享 PlaybackController 取代自建音频 player。

        attach 后 set_audio_source / play / pause / seek / 时钟都走 controller（同一个
        播放器同时驱动音视频）；不 attach（controller=None）时旧的自建音频 player 路径完全不变。
        """
        self._controller = controller
        if controller is not None and hasattr(controller, "set_volume"):
            controller.set_volume(self._volume_slider.value() / 100.0)

    def set_volume(self, percent: int) -> None:
        """设置预览音量（0–100），并同步到当前播放路径。"""
        self._volume_slider.setValue(max(0, min(100, int(percent))))

    def _use_controller(self) -> bool:
        return self._controller is not None and self._controller.has_media()

    def set_audio_source(
        self,
        path: Optional[Path],
        *,
        interlaced: bool = False,
    ) -> None:
        """喂音频文件给播放器；``None`` 清空。attach controller 后交给共享 controller。"""
        was_playing = self.is_playing()
        self.pause()
        if self._controller is not None:
            if interlaced:
                self._controller.set_media(path, interlaced=True)
            else:
                self._controller.set_media(path)
            if was_playing and self._controller.has_media():
                self.play()
            return
        if path is None:
            if self._player is not None:
                self._player.setSource(QUrl())
            self._has_audio = False
            return
        if not _is_real_media_file(path):
            if self._player is not None:
                self._player.setSource(QUrl())
            self._has_audio = False
            return
        playback_path = (
            qt_playback_source(path, interlaced=True)
            if interlaced
            else qt_playback_source(path)
        )
        player = self._ensure_audio_player()
        player.setSource(QUrl.fromLocalFile(str(playback_path)))
        self._has_audio = True
        # 切音源后回到 0 而不是续播旧位置
        player.setPosition(0)
        if was_playing:
            self.play()

    def play(self) -> None:
        """开始播放。有音频用 ``QMediaPlayer``；无音频走视觉 tick。"""
        if self._playback_is_at_end():
            self.set_time(0)
        self._tick_anchor_ms = self._slider.value()
        self._tick_anchor_real.start()
        if self._media_tail_active() or self._media_head_active():
            self._tick_timer.start()
            self._update_play_button(True)
            return
        if self._use_controller():
            # Slider edits already seek. On resume the media clock is the
            # authority; the last UI tick may trail it by a few milliseconds.
            if _audio_clock_enabled():
                self._tick_anchor_ms = self._controller.position() + self._roll_offset_ms
            self._controller.play()
            self._position_poll_timer.start()
        elif self._has_audio:
            player = self._ensure_audio_player()
            if _audio_clock_enabled():
                self._tick_anchor_ms = int(player.position()) + self._roll_offset_ms
            player.play()
            self._position_poll_timer.start()
        else:
            self._tick_timer.start()
        self._update_play_button(True)

    def pause(self) -> None:
        """暂停。"""
        if self._use_controller():
            self._controller.pause()
        elif self._has_audio and self._player is not None:
            self._player.pause()
        self._tick_timer.stop()
        self._position_poll_timer.stop()
        self._update_play_button(False)

    def stop(self) -> None:
        """停止播放并将时间轴复位到起点。"""
        if self._use_controller():
            self._controller.stop()
        elif self._has_audio and self._player is not None:
            self._player.stop()
        self._tick_timer.stop()
        self._position_poll_timer.stop()
        self._update_play_button(False)
        self.set_time(0)

    def toggle_play(self) -> None:
        if self.is_playing():
            self.pause()
        else:
            self.play()

    def seek_relative(self, delta_ms: int) -> None:
        """以当前时间为基准前后跳转，并自动限制在时间轴范围内。"""
        self.set_time(self.current_time_ms + int(delta_ms))

    def retranslate_ui(self) -> None:
        refresh_bound_text(self)
        self._update_preview_quality_tooltip()

    def is_playing(self) -> bool:
        if self._tick_timer.isActive():
            return True
        if self._use_controller():
            return self._controller.is_playing()
        if self._has_audio and self._player is not None:
            if not hasattr(self._player, "playbackState"):
                return False
            return (
                self._player.playbackState()
                == QMediaPlayer.PlaybackState.PlayingState
            )
        return self._tick_timer.isActive()

    def _playback_is_at_end(self) -> bool:
        """Return whether a new play action should restart from the beginning."""
        if self.current_time_ms >= self._slider.maximum():
            return True

        player = None
        if self._use_controller():
            player = getattr(self._controller, "media_player", None)
        elif self._has_audio:
            player = self._player
        if player is None:
            return False

        try:
            duration = int(player.duration())
            if duration > 0:
                if duration < self._slider.maximum():
                    return False
                return int(player.position()) >= duration - 1
            return player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia
        except (AttributeError, RuntimeError, TypeError):
            return False

    @property
    def current_time_ms(self) -> int:
        return self._slider.value()

    def note_preview_frame_painted(self) -> None:
        """记一次「新字幕帧」渲染（读数在 _refresh_fps_label 按固定周期统计，不在此刷新）。"""
        self._fps_window_frames += 1

    def _refresh_fps_label(self) -> None:
        """固定周期刷新 FPS 读数 = 字幕预览渲染帧率（新字幕帧/秒）。暂停 / 无渲染时显示 --。"""
        elapsed = self._fps_timer.elapsed()
        frames = self._fps_window_frames
        self._fps_window_frames = 0
        self._fps_timer.restart()
        if not self.is_playing() or frames <= 0 or elapsed <= 0:
            self._fps_label.setText("FPS --")
            return
        fps = frames * 1000.0 / elapsed
        self._fps_label.setText(f"FPS {fps:02.0f}")

    # ------------------------------------------------------------------ events

    def _on_slider_changed(self, value: int) -> None:
        self._update_timecode(value)
        if not self._suppress_seek:
            self.seekRequested.emit(value)
        self.timeChanged.emit(value)
        if self._suppress_seek:
            return
        # 用户拖动 / 外部 set_time → 同步给 player / tick 锚点
        media_position = max(value - self._roll_offset_ms, 0)
        if self._use_controller():
            self._controller.seek(media_position)
        elif self._has_audio and self._player is not None:
            self._player.setPosition(media_position)
        if self._tick_timer.isActive() or self._position_poll_timer.isActive():
            self._tick_anchor_ms = value
            self._tick_anchor_real.restart()
            if self._media_head_active() or self._media_tail_active():
                if self._use_controller():
                    self._controller.pause()
                elif self._has_audio and self._player is not None:
                    self._player.pause()
                self._position_poll_timer.stop()
                self._tick_timer.start()
                return
            if (
                self._tick_timer.isActive()
                and not self._media_tail_active()
                and not self._media_head_active()
            ):
                if self._use_controller():
                    self._tick_timer.stop()
                    self._controller.play()
                    self._position_poll_timer.start()
                elif self._has_audio and self._player is not None:
                    self._tick_timer.stop()
                    self._player.play()
                    self._position_poll_timer.start()

    def _on_player_position(self, ms: int) -> None:
        if not self._has_audio:
            return
        if self._position_poll_timer.isActive():
            return
        # 前黑区：主媒体被钳在 0 播放/定位，播放器回报的 0 不能把播放头
        # 推回前黑末尾（否则在头区暂停拖动会被瞬间弹到正片起点）。
        if self._roll_offset_ms > 0 and self.current_time_ms < self._roll_offset_ms:
            return
        # 反馈到滑块，但抑制下游回写 player（避免循环 seek）
        self._set_slider_silently(ms + self._roll_offset_ms)

    def _on_player_state_changed(self, state) -> None:
        if state == QMediaPlayer.PlaybackState.StoppedState and self._has_audio:
            if self._playing_state and self._media_tail_active():
                return
            # 音频自然结束 → 停轮询 + 复位按钮
            self._position_poll_timer.stop()
            self._update_play_button(False)

    def _on_volume_changed(self, percent: int) -> None:
        volume = max(0, min(100, int(percent))) / 100.0
        bind(self._volume_slider.setToolTip, "预览音量：{percent}%", percent=int(percent))
        if self._controller is not None and hasattr(self._controller, "set_volume"):
            self._controller.set_volume(volume)
        if self._audio_out is not None:
            self._audio_out.setVolume(volume)
        # 前黑/后黑段音频走独立播放器，同样跟随预览音量。
        self.previewVolumeChanged.emit(int(percent))

    def _on_preview_quality_changed(self, _index: int) -> None:
        self._update_preview_quality_tooltip()
        self.previewQualityChanged.emit(self.preview_quality())

    def _update_preview_quality_tooltip(self) -> None:
        quality = self.preview_quality()
        scale = next(
            (scale for key, _label, scale in PREVIEW_QUALITY_OPTIONS if key == quality),
            1.0,
        )
        video_hint = {
            "low": t("视频预览使用最高 540p 代理"),
            "medium": t("视频预览使用最高 1080p 代理"),
            "high": t("视频预览保留源分辨率"),
        }[quality]
        tooltip = (
            t("预览质量：字幕最多按工程分辨率的 {scale:g} 倍渲染；{video_hint}；只影响交互预览，不影响视频导出。", scale=scale, video_hint=video_hint)
        )
        self._preview_quality_label.setToolTip(tooltip)
        self._preview_quality_combo.setToolTip(tooltip)

    def _on_audio_clock_tick(self) -> None:
        if self._media_tail_active() or self._media_head_active():
            # 用户把播放头拖回前黑区间 / 越过媒体尾：主媒体停走，视觉时钟接管。
            self._position_poll_timer.stop()
            if self._use_controller():
                self._controller.pause()
            elif self._has_audio and self._player is not None:
                self._player.pause()
            self._tick_anchor_ms = self.current_time_ms
            self._tick_anchor_real.restart()
            self._tick_timer.start()
            return
        if self._use_controller():
            audio_pos_source = self._controller.position() + self._roll_offset_ms
        elif self._player is not None and self._has_audio:
            audio_pos_source = self._player.position() + self._roll_offset_ms
        else:
            return
        elapsed = self._tick_anchor_real.elapsed()
        target = self._tick_anchor_ms + int(elapsed)
        # 向音频真实播放位置收敛（默认开）：字幕/视频跟随音频，不自走墙钟 → 不会跑在音频前。
        if _audio_clock_enabled():
            audio_pos = audio_pos_source
            if audio_pos > 0:
                correction = _audio_clock_anchor_correction(target, audio_pos)
                if correction:
                    self._tick_anchor_ms += correction
                    target += correction
        if target >= self._slider.maximum():
            target = self._slider.maximum()
            self._set_slider_silently(target)
            self.pause()
            return
        self._set_slider_silently(target)

    def _media_tail_active(self) -> bool:
        player = self._controller if self._use_controller() else self._player
        if player is None:
            return False
        duration = int(getattr(player, "duration", lambda: 0)())
        media_end_display = duration + self._roll_offset_ms
        return (
            0 < media_end_display < self._slider.maximum()
            and (
                self.current_time_ms >= media_end_display
                or int(player.position()) >= duration - 1
            )
        )

    def _on_tick(self) -> None:
        elapsed = self._tick_anchor_real.elapsed()
        target = self._tick_anchor_ms + int(elapsed)
        if target >= self._slider.maximum():
            target = self._slider.maximum()
            self._set_slider_silently(target)
            self.pause()
            return
        # 前黑/后黑段配了音频时，用段播放器位置收敛视觉时钟（跨段锁相）。
        if self._roll_audio_position_provider is not None and _audio_clock_enabled():
            segment_audio_pos = None
            try:
                segment_audio_pos = self._roll_audio_position_provider(target)
            except Exception:  # noqa: BLE001 - 锚定源异常不阻断播放
                segment_audio_pos = None
            if segment_audio_pos is not None and segment_audio_pos > 0:
                correction = _audio_clock_anchor_correction(target, segment_audio_pos)
                if correction:
                    self._tick_anchor_ms += correction
                    target += correction
        # 视觉时钟跨过前黑边界：主媒体可以从 (target - 前黑) 精确接续。
        if (
            self._roll_offset_ms > 0
            and target >= self._roll_offset_ms
            and not self._media_tail_active()
            and (self._use_controller() or (self._has_audio and self._player is not None))
        ):
            self._set_slider_silently(target)
            if self._use_controller():
                self._controller.seek(target - self._roll_offset_ms)
                self._controller.play()
                self._tick_timer.stop()
                self._tick_anchor_ms = target
                self._position_poll_timer.start()
                return
            if self._player is not None:
                self._player.setPosition(target - self._roll_offset_ms)
                self._player.play()
                self._tick_timer.stop()
                self._tick_anchor_ms = target
                self._position_poll_timer.start()
                return
        self._set_slider_silently(target)

    # ------------------------------------------------------------------ helpers

    def _set_slider_silently(self, ms: int) -> None:
        """更新滑块位置但不让 _on_slider_changed 反向 seek 来源。"""
        self._suppress_seek = True
        try:
            self._slider.setValue(ms)
        finally:
            self._suppress_seek = False

    def _update_timecode(self, ms: int) -> None:
        total_cs = ms // 10
        minutes = total_cs // 6000
        seconds = (total_cs % 6000) // 100
        centiseconds = total_cs % 100
        self._timecode.setText(f"{minutes:02d}:{seconds:02d}.{centiseconds:02d}")

    def _update_play_button(self, playing: bool) -> None:
        if playing != self._playing_state:
            self._playing_state = playing
            self.playbackStateChanged.emit(playing)
        self._play_btn.setIcon(_transport_icon(playing=playing))
        bind(self._play_btn.setAccessibleName, "暂停" if playing else "播放")

    def _ensure_audio_player(self) -> QMediaPlayer:
        if self._player is not None:
            return self._player
        self._player = QMediaPlayer(self)
        self._audio_out = QAudioOutput(self)
        follow_default_audio_output(self._audio_out)
        self._audio_out.setVolume(self._volume_slider.value() / 100.0)
        self._player.setAudioOutput(self._audio_out)
        self._player.positionChanged.connect(self._on_player_position)
        self._player.playbackStateChanged.connect(self._on_player_state_changed)
        return self._player


def _is_real_media_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False
