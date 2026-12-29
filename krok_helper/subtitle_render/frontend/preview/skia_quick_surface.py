"""Shared scene bindings for widget and native-window Skia canvases."""
from pathlib import Path

from PyQt6.QtCore import QByteArray, QRectF, Qt, QUrl
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtQuick import QQuickImageProvider, QQuickItem

from krok_helper.subtitle_render.domain.background import BackgroundSource, background_sequence_frame_path

from .gif_frames import GifFrames


class _GifProvider(QQuickImageProvider):
    """The worker already decoded this frame. QML only needs to upload it."""

    def __init__(self):
        super().__init__(QQuickImageProvider.ImageType.Image)
        self.frame = QImage()

    def requestImage(self, _id, _requested_size):
        return self.frame, self.frame.size()


class SkiaQuickSurface:
    def _bind_surface(self, root):
        self._root = root
        self._root.scenePrepared.connect(self.scene_prepared.emit)
        self._root.frameSubmitted.connect(self.frame_submitted.emit)
        self._root.graphicsReported.connect(self.graphics_reported.emit)
        self.renderer = self._root.findChild(QQuickItem, 'subtitleRenderer')
        self.video_output = self._root.findChild(QQuickItem, 'videoOutput')
        self._gif = GifFrames(self)
        self._gif.ready.connect(self._refresh_image)
        self._gif_provider = _GifProvider()
        self.engine().addImageProvider('lin-k-gif', self._gif_provider)
        self._background = BackgroundSource()
        self._time_ms = 0
        self._root.imageSizeChanged.connect(self._position_image)

    def set_output_size(self, width: int, height: int) -> None:
        self._root.setProperty('outputWidth', max(1, width))
        self._root.setProperty('outputHeight', max(1, height))
        self._position_image()

    def _position_image(self):
        size = self._root.property('imageSize')
        if size.isEmpty():
            return
        source = self._background
        rect = source.image_placement.rect(
            self._root.property('outputWidth'), self._root.property('outputHeight'),
            size.width(), size.height(), cover=source.image_fit == 'cover',
        )
        self._root.setProperty('imageRect', QRectF(*rect))

    def set_subtitle_texture_size(self, width: int, height: int, dpr: float = 1.0) -> None:
        # 与 RenderConfig::physicalWidth/Height 的 std::lround 一致。半像素若取偶数，
        # 例如 792.5 被舍到 792，Qt 会把 793 像素的字幕再缩放一次，细绒和泡膜会发虚。
        self.renderer.setProperty('fixedColorBufferWidth', max(1, int(width * dpr + 0.5)))
        self.renderer.setProperty('fixedColorBufferHeight', max(1, int(height * dpr + 0.5)))

    def set_background_source(self, source: BackgroundSource) -> None:
        if (source.kind, source.path) != (self._background.kind, self._background.path):
            self._gif.clear()
            self._gif_provider.frame = QImage()
        self._background = source
        self._root.setProperty('backgroundKind', 'gif' if source.is_gif else source.kind)
        color = QColor(source.color if source.kind == 'solid' else source.image_placement.base_color)
        self._root.setProperty('backgroundColor', color if color.isValid() else QColor(Qt.GlobalColor.black))
        self._root.setProperty('imageOpacity', source.image_placement.opacity)
        self._refresh_image()
        self._position_image()

    def _refresh_image(self) -> None:
        source = self._background
        if source.is_gif:
            image = self._gif.at(source.path, self._time_ms)
            if image is None or image.isNull():
                self._root.setProperty('backgroundImage', QUrl())
            elif self._gif_provider.frame.cacheKey() != image.cacheKey():
                self._gif_provider.frame = image
                self._root.setProperty('backgroundImage', QUrl(f'image://lin-k-gif/{image.cacheKey()}'))
            return
        if source.kind == 'image_sequence':
            path = background_sequence_frame_path(source, self._time_ms)
        else:
            path = Path(source.path) if source.kind == 'image' and source.path else None
        url = QUrl.fromLocalFile(str(path)) if path is not None else QUrl()
        if self._root.property('backgroundImage') != url:
            self._root.setProperty('backgroundImage', url)

    @property
    def has_timed_background(self) -> bool:
        return self._background.kind == 'image_sequence' or self._background.is_gif

    def set_background_time(self, time_ms: int) -> None:
        if self._time_ms != time_ms:
            self._time_ms = time_ms
            if self.has_timed_background:
                self._refresh_image()

    def configure_scene(self, data: bytes, revision: int) -> bool:
        return bool(self._root.configureSubtitle(QByteArray(data), revision))

    def reserve_scene(self, revision: int) -> bool:
        return bool(self._root.reserveSubtitle(revision))

    def clear_scene(self, revision: int) -> bool:
        cleared = bool(self._root.clearSubtitle(revision))
        if cleared:
            self.scene_cleared.emit()
        return cleared

    def request_frame(self, revision: int, generation: int, time_ms: int) -> bool:
        accepted = self._root.requestSubtitleFrame(revision, generation, time_ms)
        if accepted:
            self.set_background_time(time_ms)
        return bool(accepted)
