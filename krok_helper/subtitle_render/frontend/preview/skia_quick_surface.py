"""Shared scene bindings for widget and native-window Skia canvases."""
from pathlib import Path
from PyQt6.QtCore import QByteArray, Qt, QUrl
from PyQt6.QtGui import QColor
from PyQt6.QtQuick import QQuickItem
from krok_helper.subtitle_render.domain.background import BackgroundSource, background_sequence_frame_path


class SkiaQuickSurface:
    def _bind_surface(self, root):
        self._root = root
        self._root.scenePrepared.connect(self.scene_prepared.emit)
        self._root.frameSubmitted.connect(self.frame_submitted.emit)
        self._root.graphicsReported.connect(self.graphics_reported.emit)
        self.renderer = self._root.findChild(QQuickItem, 'subtitleRenderer')
        self.video_output = self._root.findChild(QQuickItem, 'videoOutput')
        self._background = BackgroundSource()
        self._time_ms = 0

    def set_output_size(self, width: int, height: int) -> None:
        self._root.setProperty('outputWidth', max(1, width))
        self._root.setProperty('outputHeight', max(1, height))

    def set_subtitle_texture_size(self, width: int, height: int) -> None:
        # QQuickRhiItem expects physical pixels for a fixed color buffer.
        self.renderer.setProperty('fixedColorBufferWidth', max(1, width))
        self.renderer.setProperty('fixedColorBufferHeight', max(1, height))

    def set_background_source(self, source: BackgroundSource) -> None:
        self._background = source
        self._root.setProperty('backgroundKind', source.kind)
        color = QColor(source.color)
        self._root.setProperty('backgroundColor', color if color.isValid() else QColor(Qt.GlobalColor.black))
        self._root.setProperty('containImage', source.image_fit == 'contain')
        self._refresh_image()

    def _refresh_image(self) -> None:
        source = self._background
        if source.kind == 'image_sequence':
            path = background_sequence_frame_path(source, self._time_ms)
        else:
            path = Path(source.path) if source.kind == 'image' and source.path else None
        url = QUrl.fromLocalFile(str(path)) if path is not None else QUrl()
        if self._root.property('backgroundImage') != url:
            self._root.setProperty('backgroundImage', url)

    @property
    def has_timed_background(self) -> bool:
        return self._background.kind == 'image_sequence'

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
