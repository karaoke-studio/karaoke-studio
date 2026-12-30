"""Preview the same image-only filter graph used for the main export background."""

from __future__ import annotations

import logging
from collections import OrderedDict
from pathlib import Path

from PyQt6.QtCore import QElapsedTimer, QObject, QProcess, QProcessEnvironment, QTimer, pyqtSignal
from PyQt6.QtGui import QImage

from krok_helper.errors import MissingMediaToolError
from krok_helper.ffmpeg import find_tool
from krok_helper.linux_environment import external_subprocess_env, needs_linux_library_path_cleanup
from krok_helper.media_tools import report_missing_tool
from krok_helper.settings import read_ffmpeg_directory

from ...domain.background import BackgroundSource
from ...engine.background_image import image_background_filter
from .gif_frames import GifFrames

_CACHE_BYTES = 48 * 1024 * 1024
_MOTION_STEP_MS = 40  # Live preview only. Paused frames and seeks use the exact playhead.


class ImageEffectFrames(QObject):
    """One frame in flight. On completion the caller asks again at the latest playhead.

    Stills go straight to FFmpeg. For GIFs and sequences keep the filter alive
    and send only the frames selected by the preview clock, including seeks.
    """

    ready = pyqtSignal()

    def __init__(self, parent, *, limit=0):
        super().__init__(parent)
        self._limit = limit
        self._frames = GifFrames(self)
        self._frames.ready.connect(self.ready)
        self._process = None
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._stop_or_fail)
        self._pending = self._last = self._stream = None
        self._next_ms = None
        self._step_ms = _MOTION_STEP_MS
        self._work = QElapsedTimer()
        self._work_ms = 0
        self._cache = OrderedDict()
        self._program = None

    def clear(self):
        self._frames.clear()
        self._stop()
        self._work_ms = 0
        self._last = self._program = None
        self._cache.clear()

    def _stop(self):
        self._timer.stop()
        self._pending = None
        self._next_ms = None
        self._work.invalidate()
        process, self._process = self._process, None
        if process is not None:
            process.kill()
            process.deleteLater()

    def _motion_time(self, ms: int, playing: bool) -> int:
        ms = max(0, int(ms))
        if not playing or self._next_ms is None:
            return ms
        # A late first frame must not force another cold start. Catch up in
        # sequence, re-anchoring when a seek or sustained overload gets ahead.
        previous = self._next_ms - self._step_ms
        if previous <= ms < self._next_ms:
            return previous
        if self._next_ms <= ms <= self._next_ms + (450 if self._work_ms else 1000):
            return self._next_ms
        return ms

    def at(self, source: BackgroundSource, ms: int, output: tuple[int, int],
           ffmpeg_dir: Path | None = None, *, playing: bool = False) -> QImage | None:
        if not source.path:
            return QImage()
        moment = self._motion_time(ms, playing) if source.has_image_animation else None
        if source.is_gif:
            image = self._frames.at(source.path, ms if moment is None else moment, exact=moment is not None)
        elif source.kind == "image_sequence":
            image = self._frames.sequence_at(source, ms)
        else:
            image = None
        timed = source.is_gif or source.kind == "image_sequence"
        if timed and (image is None or image.isNull()):
            return image
        canvas = source.kind, source.path, tuple(output)
        spec = canvas, source.image_fit, source.image_placement, ffmpeg_dir
        key = (spec, self._frames.frame_id if timed else None, moment)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        if self._pending is None:
            self._start(source, output, ffmpeg_dir, image, key, moment)
        if moment is not None and not playing:
            return None
        if self._last:
            previous = self._last[0]
            # Keep showing completed frames during a continuous drag. Samples
            # used for automatic colours must wait for the exact settings.
            if previous == spec or (not self._limit and previous[0] == canvas):
                return self._cache[self._last]
        return None

    def _remember(self, key, image):
        if self._last and self._last[0] != key[0]:
            self._cache.clear()
        self._last = key
        self._cache[key] = image
        # Short loops should replay without filtering every frame again.
        capacity = min(12, max(1, _CACHE_BYTES // max(1, image.sizeInBytes())))
        while len(self._cache) > capacity:
            self._cache.popitem(last=False)

    def _start(self, source, output, ffmpeg_dir, image, key, moment):
        width, height = output
        scale = min(1., self._limit / max(output)) if self._limit else 1.
        self._size = max(1, round(width * scale)), max(1, round(height * scale))
        stream = (key[0], image.size() if image is not None else None)
        if (self._process is None or self._stream != stream or self._next_ms != moment
                or (image is None and moment is None)):
            self._stop()
            # Leave room for GUI uploads on slower machines. This changes
            # sampling frequency, never the speed or phase of the animation.
            self._step_ms = max(_MOTION_STEP_MS, min(400, round(self._work_ms * 1.4)))
            if not self._program or self._program[0] != ffmpeg_dir:
                try:
                    self._program = ffmpeg_dir, find_tool("ffmpeg", ffmpeg_dir or read_ffmpeg_directory())
                except MissingMediaToolError as error:
                    report_missing_tool(error)
                    self._remember(key, QImage())
                    return
            self._process = process = QProcess(self)
            self._stream = stream
            if needs_linux_library_path_cleanup():
                env = QProcessEnvironment()
                for name, value in external_subprocess_env().items():
                    env.insert(name, value)
                process.setProcessEnvironment(env)
            process.readyReadStandardOutput.connect(self._read)
            process.finished.connect(self._finished)
            process.errorOccurred.connect(self._error)
        elif moment is not None:
            self._work.start()
        self._pending = key
        self._next_ms = moment + self._step_ms if moment is not None else None
        self._timer.start(15000)
        if self._process.state() == QProcess.ProcessState.NotRunning:
            self._process.start(self._program[1], self._arguments(source, output, image, moment))
        if self._process is not None:
            if image is not None:
                frame = image.convertToFormat(QImage.Format.Format_RGBA8888)
                self._process.write(frame.constBits().asstring(frame.sizeInBytes()))
            elif moment is not None:
                # One whole frame must also satisfy the demuxer's initial 32-byte probe.
                self._process.write(bytes(8 * 8))

    def _arguments(self, source, output, image, moment):
        ticks = image is None and moment is not None
        clock = f"(({moment}+{{frame}}*{self._step_ms})/1000)" if moment is not None else "0"
        graph = image_background_filter(source, *output, still_ticks=ticks, clock=clock)
        if self._size != tuple(output):
            graph += f",scale={self._size[0]}:{self._size[1]}:flags=area"
        args = ["-nostdin", "-v", "error", "-threads", "1"]
        if moment is not None:
            args += ["-filter_complex_threads" if ticks else "-filter_threads", "6"]
        if ticks:
            args += ["-framerate", "25", "-i", str(source.path)]
        if ticks or image is not None:
            # Don't buffer a second frame: the playhead can stay paused indefinitely.
            size = "8x8" if ticks else f"{image.width()}x{image.height()}"
            args += ["-probesize", "32", "-analyzeduration", "1", "-f", "rawvideo",
                     "-pix_fmt", "gray" if ticks else "rgba", "-s", size, "-i", "pipe:0"]
        else:
            args += ["-i", str(source.path), "-frames:v", "1"]
        return args + ["-filter_complex" if ticks else "-vf", graph, "-threads", "1",
                       "-f", "rawvideo", "-pix_fmt", "rgb24", "-flush_packets", "1", "pipe:1"]

    def _read(self):
        if self.sender() is not self._process or self._pending is None:
            return
        width, height = self._size
        if self._process.bytesAvailable() < width * height * 3:
            return
        data = self._process.read(width * height * 3)
        self._remember(self._pending, QImage(data, width, height, width * 3, QImage.Format.Format_RGB888).copy())
        if self._work.isValid():
            elapsed = self._work.elapsed()
            self._work_ms = (self._work_ms * 2 + elapsed) / 3 if self._work_ms else elapsed
            self._work.invalidate()
        self._pending = None
        self._timer.start(2000)  # Release a paused animation's process.
        self.ready.emit()

    def _error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._finished()

    def _finished(self):
        if self.sender() is self._process:
            self._stop_or_fail()

    def _stop_or_fail(self):
        pending = self._pending
        if pending:
            diagnostic = bytes(self._process.readAllStandardError()).decode(errors="replace")
            logging.getLogger(__name__).warning("Background image filter failed: %s",
                                                diagnostic or self._process.errorString())
            self._remember(pending, QImage())
        self._stop()
        if pending:
            self.ready.emit()
