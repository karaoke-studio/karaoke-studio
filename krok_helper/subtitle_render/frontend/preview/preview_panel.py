"""中央预览面板：空态拖入背景素材，加载字幕后承载字幕预览画布
（:class:`~.preview_graphics.PreviewGraphicsView`）。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import pyqtSignal as Signal
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QWidget
from qfluentwidgets import FluentIcon as FIF

from krok_helper.subtitle_render.domain.background import BackgroundSource
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.frontend.preview.preview_quality import normalize_preview_quality
from krok_helper.subtitle_render.frontend.widgets.drop_panel import DropPanel


class PreviewPanel(DropPanel):
    """预览面板：空态拖入视频 / populated 后显示 :class:`PreviewGraphicsView`。"""

    gpuFallback = Signal(str)
    skiaFallback = Signal(str)
    skiaOmitted = Signal(str)
    gpuPreviewChanged = Signal(bool)
    """用 GPU 还是 CPU 渲染预览；其他小预览跟着换。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(
            extensions={
                ".mp4", ".mkv", ".mov", ".webm", ".avi", ".flv",
                ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff", ".gif",
                ".yurika",
                ".n3proj",
            },
            empty_title="拖入背景素材",
            empty_hint="拖入视频、图片、GIF、Yurika 工程（.yurika）\n或 N3 项目（.n3proj），也可用下方按钮选择图片序列 / 纯色 / 音频可视化\n\n（仅加载字幕也可直接预览）",
            empty_icon=FIF.MOVIE,
            parent=parent,
        )
        # 延迟 import：QGraphicsVideoItem 依赖 QtMultimediaWidgets。
        from krok_helper.subtitle_render.frontend.preview.preview_graphics import (
            PreviewGraphicsView,
        )
        self._canvas = PreviewGraphicsView()
        gpu_fallback = getattr(self._canvas, "gpuFallback", None)
        if gpu_fallback is not None:
            gpu_fallback.connect(self.gpuFallback.emit)
        skia_fallback = getattr(self._canvas, "skiaFallback", None)
        if skia_fallback is not None:
            skia_fallback.connect(self.skiaFallback.emit)
            skia_fallback.connect(lambda _reason: self.gpuPreviewChanged.emit(False))
        skia_omitted = getattr(self._canvas, "skiaOmitted", None)
        if skia_omitted is not None:
            skia_omitted.connect(self.skiaOmitted.emit)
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

    def set_audio_visualizer(self, scene: object) -> None:
        setter = getattr(self._canvas, "set_audio_visualizer", None)
        if setter is not None:
            setter(scene)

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
        self.gpuPreviewChanged.emit(bool(enabled))
        return setter(bool(enabled)) is not False

    def current_subtitle_frame(self) -> QImage | None:
        getter = getattr(self._canvas, "current_subtitle_frame", None)
        return getter() if getter is not None else None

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
    def canvas(self) -> QWidget:
        return self._canvas
