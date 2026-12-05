"""旧的手画式字幕画布（``KROK_SUBTITLE_PREVIEW=raster`` 时启用）。

- :class:`PreviewCanvas`：``paintEvent`` 调 Painter 的 :func:`paint_frame_to_painter`
  把当前时间的活跃行画到 widget 上；随旧渲染器一起退役
- :class:`PreviewPanel` 已移到 :mod:`.preview_panel`（与渲染后端无关）
- :class:`TransportBar`：播放条，定义在 :mod:`.transport_bar`（与渲染后端无关，
  Skia 预览直接从那里导入），这里只为旧导入路径转出

后续 A8/B7 之后接入 ``QMediaPlayer.setVideoSink`` 把视频帧画到画布底层。
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import (
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import (
    QColor,
    QImage,
    QPainter,
    QPixmap,
)
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PyQt6.QtWidgets import QWidget

from krok_helper.qt_audio import follow_default_audio_output
from krok_helper.subtitle_render.engine.painter import paint_frame_to_painter
from krok_helper.subtitle_render.frontend.preview.preview_quality import (
    DEFAULT_PREVIEW_QUALITY,
    normalize_preview_quality,
)
from krok_helper.subtitle_render.frontend.preview.preview_media import (
    decode_background_image,
    protect_preview_source,
    qt_playback_source,
    unprotect_preview_source,
)
from krok_helper.subtitle_render.frontend.preview.roll_preview import (
    RollSegmentFrameSource,
)
from krok_helper.subtitle_render.frontend.widgets.theme import stage_bg, themed
from krok_helper.subtitle_render.domain.background import (
    BackgroundSource,
    background_sequence_frame_path,
)
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.frontend.preview.transport_bar import (  # noqa: F401 - re-exported
    _AUDIO_CLOCK_DEADBAND_MS,
    _AUDIO_CLOCK_GAIN,
    _AUDIO_CLOCK_RESYNC_MS,
    _DEFAULT_PREVIEW_FPS,
    _FPS_REFRESH_MS,
    _TICK_INTERVAL_MS,
    _TRANSPORT_ICON_DIR,
    PlayerProgressSlider,
    TransportBar,
    _audio_clock_anchor_correction,
    _audio_clock_enabled,
    _is_real_media_file,
    _transport_icon,
)


PREVIEW_BG = QColor("#101010")
"""模块历史导出：外部如有引用仍可用；背景黑边现在一律纯黑对齐导出。"""
"""画布默认深色背景（A7 接入视频后这里换成视频帧）。"""

_VIDEO_SEEK_TOLERANCE_MS = 80
"""视频预览播放器允许的轻微漂移，超过后按播放条时间校正。"""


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
