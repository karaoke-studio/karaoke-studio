"""Small previews of the actual background and sound, loaded only on the media page."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import QElapsedTimer, QProcess, QProcessEnvironment, QRectF, QSizeF, Qt, QTimer
from PyQt6.QtGui import QColor, QImage, QImageReader, QPainter, QPainterPath
from PyQt6.QtWidgets import QSizePolicy, QWidget

from krok_helper.errors import MissingMediaToolError
from krok_helper.ffmpeg import find_tool
from krok_helper.linux_environment import external_subprocess_env, needs_linux_library_path_cleanup

from ....domain.background import background_sequence_frame_path
from ...widgets.theme import palette
from ..layout_preview import BackgroundStill
from ..text import bind
from .skia_thumbnail_service import SkiaThumbnailSlot


class MotionSample(SkiaThumbnailSlot):
    """The media card and placement board share one small clip, independent of the song."""
    PERIOD = 4000

    def set_source(self, source, size):
        motion = source.active_motion if source is not None else None
        if motion is None:
            self.clear()
            return
        aspect = size[0] / max(size[1], 1)
        width = max(1, min(480, round(320 * aspect)))
        pixels = width, max(1, round(width / aspect))
        key = "background motion", motion, pixels
        if self.key == key:
            return

        def build():
            from ....domain.models import Style
            from ....domain.timing import TimingTrack
            from ....engine.visualizer.scene import with_background_motion
            from ....native.skia_thumbnails import ThumbnailClip

            return ThumbnailClip(track=TimingTrack(), style=Style(), logical_size=pixels, dpr=1,
                                 times_ms=(0,) if motion.kind == "none" else tuple(range(0, self.PERIOD, 80)),
                                 duration_ms=self.PERIOD,
                                 audio_visualizer=with_background_motion(None, source))

        self.show(key, build)


class BackgroundSample(QWidget):
    """The first picture in the source, using the project's fit and output aspect."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(128, 78)
        self._motion = MotionSample(self)
        self._frames = BackgroundStill(self)
        self._frames.ready.connect(self._read)
        self._source = self._ffmpeg_dir = None
        self._picture = ("black", None, False)
        self._sample_size = 1920, 1080
        self._output = QSizeF(*self._sample_size)
        self._moment = 0
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._read)
        bind(self.setAccessibleName, "背景预览")

    def set_output(self, width, height):
        if self._output == QSizeF(width, height):
            return
        self._output = QSizeF(width, height)
        self._configure_sample()
        self._picture = ("black", None, False)
        if self.isVisible():
            self._read()
        self.update()

    def set_source(self, source, ffmpeg_dir=None, duration=0):
        self._timer.stop()
        self._source = source
        self._ffmpeg_dir = ffmpeg_dir
        self._configure_sample()
        self._moment = min(3000, round(duration * 100)) if source.kind == "video" else 0
        self._picture = ("black", None, False)
        if self.isVisible():
            self._read()
        self.update()

    def _configure_sample(self):
        source = self._source
        if source is None:
            return
        width, height = int(self._output.width()), int(self._output.height())
        self._sample_size = width, height
        if source.has_image_animation and max(width, height) > 512:
            # Only the 128 px thumbnail. Keep distances in proportion without
            # running a second full-resolution animation alongside the player.
            ratio = 512 / max(width, height)
            self._sample_size = max(1, round(width * ratio)), max(1, round(height * ratio))
            p = source.image_placement
            source = replace(source, image_placement=replace(
                p, blur_px=round(p.blur_px * ratio), offset_x_px=round(p.offset_x_px * ratio),
                offset_y_px=round(p.offset_y_px * ratio)))
        self._frames.set_source(source, self._ffmpeg_dir)

    def _read(self):
        if not self.isVisible():
            return
        source = self._frames.source
        self._motion.set_source(source, (self._output.width(), self._output.height()))
        if source and (source.is_gif or source.has_image_animation or source.selected_motion.kind != "none"):
            if not self._timer.isActive():
                self._clock.start()
                self._timer.start()
            if source.is_gif or source.has_image_animation:
                self._moment = self._clock.elapsed()
            elif self._motion.ready and self._picture[1] is not None:
                self.update()
                return
        picture = self._frames.at(self._moment, self._sample_size, playing=True)
        if picture is not None:
            self._picture = picture
            self.update()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._read()

    def hideEvent(self, event):  # noqa: N802
        self._timer.stop()
        self._frames.stop()
        self._motion.clear()
        super().hideEvent(event)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        frame = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(frame, 6, 6)
        painter.setClipPath(clip)
        painter.fillRect(frame, QColor(palette().panel_bg))
        area = QRectF(frame)
        area.setSize(self._output.scaled(frame.size(), Qt.AspectRatioMode.KeepAspectRatio))
        area.moveCenter(frame.center())
        painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
        color, image, cover = self._picture
        painter.fillRect(area, QColor(color))
        if image is not None and not image.isNull():
            mode = Qt.AspectRatioMode.KeepAspectRatioByExpanding if cover else Qt.AspectRatioMode.KeepAspectRatio
            target = QRectF(area)
            target.setSize(QSizeF(image.size()).scaled(area.size(), mode))
            target.moveCenter(area.center())
            painter.drawImage(target, image)
        if self._motion.ready:
            moment = self._clock.elapsed() % self._motion.PERIOD if self._clock.isValid() else 0
            self._motion.paint(painter, area, moment)
        painter.end()


def source_details(source, info):
    if source.kind == "solid":
        return source.color.upper()
    parts = ["GIF"] if source.is_gif else []
    fps = source.source_fps
    if source.kind == "video":
        if info is None:
            return ""
        width, height = info.display_size
        fps = info.video_fps
    else:
        path = background_sequence_frame_path(source, 0) if source.kind == "image_sequence" else source.path
        reader = QImageReader(str(path))
        size = reader.size()
        width, height = size.width(), size.height()
        if reader.transformation().value & 4:  # Quarter turn in the image metadata.
            width, height = height, width
    if width > 0 and height > 0:
        parts.append(f"{width} × {height}")
    if fps:
        parts.append(f"{fps:g} fps")
    if source.kind == "video" and info.duration > 0:
        parts.append(duration_label(info.duration))
    return "   ·   ".join(parts)


def duration_label(seconds):
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}:{rest:02d}"


class AudioSample(QWidget):
    """A silent waveform. FFmpeg decodes in another process and returns one small image."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedHeight(44)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        bind(self.setAccessibleName, "音频波形")
        self._key = None
        self._image = QImage()
        self._process = QProcess(self)
        self._process.finished.connect(self._read)
        self._process.errorOccurred.connect(self._failed)
        self._timeout = QTimer(self, singleShot=True, interval=30000)
        self._timeout.timeout.connect(self._process.kill)
        self._failed_key = None
        self.hide()

    def set_source(self, path, ffmpeg_dir):
        key = (Path(path), ffmpeg_dir) if path else None
        if key == self._key:
            return
        self._stop()
        self._key = key
        self._image = QImage()
        self.setVisible(key is not None and key != self._failed_key)
        self._start()
        self.update()

    def _start(self):
        if not self.isVisible() or not self._key or not self._image.isNull() or self._key == self._failed_key:
            return
        if self._process.state() != QProcess.ProcessState.NotRunning:
            return
        path, ffmpeg_dir = self._key
        if not path.is_file():
            self._failed()
            return
        try:
            program = find_tool("ffmpeg", ffmpeg_dir)
        except MissingMediaToolError:
            self._failed()
            return
        if needs_linux_library_path_cleanup():
            env = QProcessEnvironment()
            for key, value in external_subprocess_env().items():
                env.insert(key, value)
            self._process.setProcessEnvironment(env)
        self._process.start(program, [
            "-nostdin", "-v", "error", "-threads", "1", "-i", str(path), "-filter_complex_threads", "1",
            "-filter_complex", "[0:a:0]aformat=channel_layouts=mono,aresample=8000,"
            "showwavespic=s=1024x88:colors=white:scale=sqrt:filter=peak[wave]",
            "-map", "[wave]", "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "-",
        ])
        self._timeout.start()

    def _failed(self, *_args):
        self._timeout.stop()
        self._failed_key = self._key
        self.hide()

    def _read(self, code, status):
        self._timeout.stop()
        self._image = QImage.fromData(self._process.readAllStandardOutput())
        if code or self._image.isNull():
            self._failed()
        else:
            self.update()

    def _stop(self):
        self._timeout.stop()
        if self._process.state() != QProcess.ProcessState.NotRunning:
            self._process.blockSignals(True)
            self._process.kill()
            self._process.waitForFinished(1000)
            self._process.readAllStandardOutput()
            self._process.blockSignals(False)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._start()

    def hideEvent(self, event):  # noqa: N802
        self._stop()
        super().hideEvent(event)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        tint = QColor(palette().accent_primary)
        tint.setAlpha(25)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tint)
        painter.drawRoundedRect(self.rect(), 5, 5)
        if not self._image.isNull():
            wave = self._image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
            mask = QPainter(wave)
            mask.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            mask.fillRect(wave.rect(), QColor(palette().accent_primary))
            mask.end()
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(self.rect().adjusted(5, 2, -5, -2), wave)
        painter.end()
