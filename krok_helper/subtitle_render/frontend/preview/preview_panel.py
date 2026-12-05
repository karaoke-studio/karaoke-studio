"""中央预览面板：空态拖入背景素材，加载字幕后承载字幕预览画布。

:class:`PreviewPanel` 与渲染后端无关：画布默认是
:class:`~.preview_graphics.PreviewGraphicsView`，只有
``KROK_SUBTITLE_PREVIEW=raster`` 时才延迟导入旧的 :class:`~.preview_view.PreviewCanvas`。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import pyqtSignal as Signal
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QWidget

from krok_helper.subtitle_render.domain.background import BackgroundSource
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.frontend.preview.preview_quality import normalize_preview_quality
from krok_helper.subtitle_render.frontend.widgets.drop_panel import DropPanel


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
    skiaOmitted = Signal(str)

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
            # Legacy hand-painted canvas; retires with the Painter renderer.
            from krok_helper.subtitle_render.frontend.preview.preview_view import PreviewCanvas

            self._canvas = PreviewCanvas()
        gpu_fallback = getattr(self._canvas, "gpuFallback", None)
        if gpu_fallback is not None:
            gpu_fallback.connect(self.gpuFallback.emit)
        skia_fallback = getattr(self._canvas, "skiaFallback", None)
        if skia_fallback is not None:
            skia_fallback.connect(self.skiaFallback.emit)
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
    def canvas(self) -> QWidget:
        return self._canvas
