"""Isolated, static page samples for the layout canvas."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, pyqtSignal
from PyQt6.QtGui import QImage

from krok_helper.errors import MissingMediaToolError
from krok_helper.ffmpeg import find_tool
from krok_helper.linux_environment import external_subprocess_env, needs_linux_library_path_cleanup

from ...domain.timing import TimingTrack, TrackPage, TrackPagePlan, TrackSection
from ...engine.layout.page.pagination import renderable_page_map
from ...native.skia_thumbnails import ThumbnailClip, thumbnail_style


@dataclass(frozen=True)
class LayoutSource:
    track: TimingTrack | None = None
    time_ms: int = 0
    video: Path | None = None
    video_ms: int = 0
    ffmpeg_dir: Path | None = None


def preview_pages(source, style, capacity):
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
            # Shrinking the layout splits an authored page. Never hide a
            # trailing line from page navigation or the longest-line search.
            for start in range(0, len(page), capacity):
                chunk = page[start:start + capacity]
                if chunk[0][0].chars[0].start_ms <= source.time_ms:
                    current = len(pages)
                pages.append(tuple(indices[id(member)] for member, _ in chunk))
    return pages, current


def page_clip(track, page, style, layout, size):
    """Show every row together without changing the source clocks or page assignments."""
    indices = page[:len(layout.line_alignments)]
    remap = {old: i for i, old in enumerate(indices)}
    end = max((track.lines[i].end_ms or track.lines[i].chars[-1].start_ms) for i in indices) + 2000
    lines = [
        replace(track.lines[i], layout_index=0, track_line_index=remap[i], break_before="none",
                display_start_override_ms=0, display_end_override_ms=end, animation_override=None)
        for i in indices
    ]
    readings = [replace(r, target_line_index=remap.get(r.target_line_index)) for r in track.rubies
                if r.target_line_index is None or r.target_line_index in remap]
    sample = TimingTrack(lines=lines, rubies=readings,
                         page_plan=TrackPagePlan([TrackSection([TrackPage(len(lines))])]))
    look = thumbnail_style(
        style, vertical=style.vertical, right_to_left=style.right_to_left,
        line_horizontal_layout="asymmetric", dual_line_layout=True,
        lower_ruby_enabled=style.lower_ruby_enabled, timing_offset_ms=0,
        entry_anim="none", exit_anim="none", karaoke_anim="none",
        allow_inter_page_line_overlap=True, auto_fill_section_time=False,
    ).with_default_layout(layout)
    return ThumbnailClip(sample, look, size, min(1., 1920 / max(size)), (0,), end, measure_rows=True)


class VideoStill(QObject):
    """Decode the playhead frame once. Cancelling the dialog also stops FFmpeg."""
    finished = pyqtSignal(object)

    def __init__(self, source, parent):
        super().__init__(parent)
        self.source = source
        self.process = QProcess(self)
        self.process.finished.connect(self._read)
        self.process.errorOccurred.connect(self._error)
        self.timeout = QTimer(self, singleShot=True, interval=15000)
        self.timeout.timeout.connect(self.process.kill)

    def start(self):
        if self.process.state() != QProcess.ProcessState.NotRunning:
            return
        try:
            program = find_tool("ffmpeg", self.source.ffmpeg_dir)
        except MissingMediaToolError:
            self.finished.emit(None)
            return
        if needs_linux_library_path_cleanup():
            env = QProcessEnvironment()
            for name, value in external_subprocess_env().items():
                env.insert(name, value)
            self.process.setProcessEnvironment(env)
        self.process.start(program, ["-nostdin", "-v", "error", "-ss", f"{self.source.video_ms / 1000:.3f}",
                                     "-i", str(self.source.video), "-frames:v", "1", "-vf",
                                     "scale=1920:1080:force_original_aspect_ratio=decrease",
                                     "-f", "image2pipe", "-vcodec", "png", "-"])
        self.timeout.start()

    def _error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.timeout.stop()
            self.finished.emit(None)

    def _read(self):
        self.timeout.stop()
        image = QImage.fromData(self.process.readAllStandardOutput())
        self.finished.emit(None if image.isNull() else image)

    def close(self):
        self.timeout.stop()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1000)
