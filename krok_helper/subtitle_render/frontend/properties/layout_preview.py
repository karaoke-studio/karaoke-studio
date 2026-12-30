"""Isolated, static page samples for the layout canvas."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, QRect, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QImageReader, QPainter

from krok_helper.errors import MissingMediaToolError
from krok_helper.ffmpeg import SQUARE_PIXEL_SCALE, find_tool
from krok_helper.linux_environment import external_subprocess_env, needs_linux_library_path_cleanup

from ...domain.background import background_sequence_frame_path
from ...domain.timing import TimingTrack, TrackPage, TrackPagePlan, TrackSection
from ...engine.layout.line.style import line_layout_index
from ...engine.layout.page.pagination import renderable_page_map
from ...native.skia_thumbnails import ThumbnailClip, thumbnail_style


@dataclass(frozen=True)
class LayoutSource:
    track: TimingTrack | None = None
    time_ms: int = 0
    video: Path | None = None
    video_shift_ms: int = 0  # Background video time minus lyric time.
    ffmpeg_dir: Path | None = None
    layout_index: int = 0  # The layout being edited. Only its own lyrics are shown.


def uses_layout(track, style, index):
    return any(line.chars and not line.is_blank and line_layout_index(style, line) == index
               for line in track.lines)


def preview_pages(source, style, capacity):
    """The pages drawn with the layout being edited, and the one at the playhead."""
    if source.track is None:
        return [], 0
    track = source.track
    mapping = renderable_page_map(track, style, respect_page_plan=True)
    indices = {id(line): i for i, line in enumerate(track.lines)}
    pages = []
    current = 0
    for line in track.lines:
        page = mapping.get(id(line))
        if page and page[0][0] is line and line.chars:
            # Without a page plan the lines of one page may use different layouts.
            page = [member for member, _ in page if line_layout_index(style, member) == source.layout_index]
            # Shrinking the layout splits an authored page. Never hide a
            # trailing line from page navigation or the longest-line search.
            for start in range(0, len(page), capacity):
                chunk = page[start:start + capacity]
                if chunk[0].chars[0].start_ms <= source.time_ms:
                    current = len(pages)
                pages.append(tuple(indices[id(member)] for member in chunk))
    return pages, current


def page_clip(track, page, style, layout, size, max_px=1920):
    """Show every row together without changing the source clocks or page assignments."""
    indices = page[:len(layout.line_alignments)]
    remap = {old: i for i, old in enumerate(indices)}
    end = max((track.lines[i].end_ms or track.lines[i].chars[-1].start_ms) for i in indices) + 2000
    # Rows appear one millisecond apart, so each one can be cut out and dragged
    # by itself. A row cannot appear after its first syllable starts.
    last = len(indices) - 1
    split = all(track.lines[i].chars[0].start_ms >= last for i in indices)
    lines = [
        replace(track.lines[i], layout_index=0, track_line_index=remap[i], break_before="none",
                display_start_override_ms=last - remap[i] if split else 0,
                display_end_override_ms=end, animation_override=None)
        for i in indices
    ]
    readings = [replace(r, target_line_index=remap.get(r.target_line_index)) for r in track.rubies
                if r.target_line_index is None or r.target_line_index in remap]
    sample = TimingTrack(lines=lines, rubies=readings,
                         page_plan=TrackPagePlan([TrackSection([TrackPage(len(lines))])]))
    look = thumbnail_style(
        style, vertical=style.vertical, right_to_left=style.right_to_left,
        line_horizontal_layout="asymmetric", dual_line_layout=True,
        lower_ruby_enabled=style.lower_ruby_enabled,
        entry_anim="none", exit_anim="none", karaoke_anim="none",
        allow_inter_page_line_overlap=True, auto_fill_section_time=False,
    ).with_default_layout(layout)
    times = tuple(range(last + 1)) if split else (0,)
    return ThumbnailClip(sample, look, size, min(1., max_px / max(size)), times, end,
                         measure_rows=True, split_rows=split)


def page_video_ms(source, page):
    """Position in the background video where the first line of a page starts."""
    return max(0, source.track.lines[page[0]].chars[0].start_ms + source.video_shift_ms)


class VideoStill(QObject):
    """Decode single frames of the background video. Hiding the canvas also stops FFmpeg."""
    finished = pyqtSignal(bool)  # False when the video could not be read

    def __init__(self, source, parent, keep=3):
        super().__init__(parent)
        self.source = source
        self.keep = keep  # A decoded 1080p frame takes about 8 MB.
        self.frames = OrderedDict()
        self.pending = 0
        self.process = QProcess(self)
        self.process.finished.connect(self._read)
        self.process.errorOccurred.connect(self._error)
        self.timeout = QTimer(self, singleShot=True, interval=15000)
        self.timeout.timeout.connect(self.process.kill)

    def set_source(self, source):
        if source.video != self.source.video:
            self.stop()
            self.frames.clear()
        self.source = source

    def frame(self, ms):
        """Return the frame, a null image past the end of the video, or None while it decodes.

        Only one FFmpeg runs at a time. Ask again after ``finished``: paging
        quickly then skips every page except the one the user stopped at.
        """
        if ms in self.frames:
            self.frames.move_to_end(ms)
            return self.frames[ms]
        if self.process.state() == QProcess.ProcessState.NotRunning:
            self._start(ms)
        return None

    def _start(self, ms):
        try:
            program = find_tool("ffmpeg", self.source.ffmpeg_dir)
        except MissingMediaToolError:
            self.finished.emit(False)
            return
        if needs_linux_library_path_cleanup():
            env = QProcessEnvironment()
            for name, value in external_subprocess_env().items():
                env.insert(name, value)
            self.process.setProcessEnvironment(env)
        self.pending = ms
        self.process.start(program, ["-nostdin", "-v", "error", "-ss", f"{ms / 1000:.3f}",
                                     "-i", str(self.source.video), "-frames:v", "1", "-vf",
                                     f"{SQUARE_PIXEL_SCALE},scale=1920:1080:force_original_aspect_ratio=decrease",
                                     "-f", "image2pipe", "-vcodec", "png", "-"])
        self.timeout.start()

    def _error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.timeout.stop()
            self.finished.emit(False)

    def _read(self, code, status):
        self.timeout.stop()
        data = self.process.readAllStandardOutput()
        image = QImage.fromData(data)
        # Seeking past the end succeeds without any output.
        ok = status == QProcess.ExitStatus.NormalExit and code == 0 and (data.isEmpty() or not image.isNull())
        if ok:
            self.frames[self.pending] = image
            while len(self.frames) > self.keep:
                self.frames.popitem(last=False)
        self.finished.emit(ok)

    def stop(self):
        self.timeout.stop()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            blocked = self.blockSignals(True)
            self.process.kill()
            self.process.waitForFinished(1000)
            self.blockSignals(blocked)


def image_sample(source, image, output):
    """Fast path for placement alone. BackgroundStill handles filtered images asynchronously."""
    placement = source.image_placement
    cover = source.image_fit == "cover"
    if image is None or image.isNull():
        return placement.base_color, image, cover
    width, height = output
    ratio = min(1.0, 1280 / max(width, height))
    frame = QImage(max(1, round(width * ratio)), max(1, round(height * ratio)), QImage.Format.Format_RGB32)
    frame.fill(QColor(placement.base_color))
    painter = QPainter(frame)
    try:
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.scale(frame.width() / width, frame.height() / height)
        painter.setOpacity(placement.opacity)
        painter.drawImage(QRect(*placement.rect(width, height, image.width(), image.height(), cover=cover)), image)
    finally:
        painter.end()
    return placement.base_color, frame, False


class BackgroundStill(QObject):
    """What the background of the project shows at one moment, for canvases that draw on top of it."""

    ready = pyqtSignal()  # A frame of the video was decoded. Ask again.

    def __init__(self, parent):
        super().__init__(parent)
        self.source = None
        from ..preview.gif_frames import GifFrames
        from ..preview.image_effects import ImageEffectFrames

        self._gif = GifFrames(self, limit=1280)
        self._gif.ready.connect(self.ready)
        self._effects = ImageEffectFrames(self, limit=1280)
        self._effects.ready.connect(self.ready)
        self._video = VideoStill(LayoutSource(), self, keep=5)
        self._video.finished.connect(lambda ok: ok and self.ready.emit())
        self._images = {}
        self._sample = None

    def set_source(self, source, ffmpeg_dir=None):
        changed_media = (self.source is None or source is None
                         or (self.source.kind, self.source.path) != (source.kind, source.path))
        if changed_media or source.has_image_effects != self.source.has_image_effects:
            self._gif.clear()
        if changed_media or not source.has_image_effects:
            self._effects.clear()
        self.source = source
        video = Path(source.path) if source is not None and source.kind == "video" and source.path else None
        self._video.set_source(LayoutSource(video=video, ffmpeg_dir=ffmpeg_dir))

    def at(self, ms, output=(1920, 1080), *, playing=False):
        """``(color, image, cover)``, or ``None`` while the video frame is decoded."""
        source = self.source
        if source is None or ms < 0:
            return "black", None, False
        if source.kind == "solid" or not source.path:
            return source.color, None, False
        if source.kind == "video":
            image = self._video.frame(ms)
            return None if image is None else ("black", image, False)
        if source.has_image_effects:
            image = self._effects.at(source, ms, output, self._video.source.ffmpeg_dir, playing=playing)
            return None if image is None else (source.image_placement.base_color, image, False)
        if source.is_gif:
            image = self._gif.at(source.path, ms)
            if image is None:
                return None
        else:
            path = Path(source.path) if source.kind == "image" else background_sequence_frame_path(source, ms)
            image = self._still(path)
        key = image.cacheKey() if image is not None else None, source.image_fit, source.image_placement, output
        if self._sample is None or key != self._sample[0]:
            self._sample = key, image_sample(source, image, output)
        return self._sample[1]

    def _still(self, path):
        try:
            key = str(path), path.stat().st_mtime_ns
        except (OSError, AttributeError):
            return None
        if key not in self._images:
            reader = QImageReader(str(path))
            reader.setAutoTransform(True)
            size = reader.size()
            if size.width() > 1920:
                reader.setScaledSize(size * (1920 / size.width()))
            if len(self._images) > 4:
                self._images.clear()
            self._images[key] = reader.read()
        return self._images[key]

    def stop(self):
        self._gif.clear()
        self._effects.clear()
        self._video.stop()
