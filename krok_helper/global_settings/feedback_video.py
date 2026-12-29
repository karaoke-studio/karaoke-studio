"""Prepare size-bounded MP4 copies locally, before requesting a verification token."""

from __future__ import annotations

import math
from pathlib import Path
from tempfile import TemporaryDirectory

from PyQt6.QtCore import QObject, QThreadPool, pyqtSignal

from krok_helper.errors import ExportCancelled, MissingMediaToolError
from krok_helper.ffmpeg import find_tool, probe_media, run_command

from .feedback_upload import (
    MAX_BYTES,
    MAX_VIDEO_BYTES,
    Attachment,
    UploadBatch,
    UploadError,
)


def _video_options(ratio, kbps):
    # Quality targets vary continuously with how much smaller the copy must be.
    # Keep UI text and fast interactions intact on modest reductions.
    crf = min(24, round(11 + 5 * math.log2(max(1, ratio))))
    options = ["-crf", str(crf)]
    if ratio <= 2:
        return options + ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]

    # More demanding reductions: choose a ceiling by available bits per second.
    # Scale after autorotation, without upscaling small or portrait recordings.
    fps = 60 if ratio <= 4 and kbps >= 5000 else 30
    for minimum, height in ((16000, 2160), (6000, 1440), (2500, 1080), (900, 720), (350, 480), (0, 360)):
        if kbps >= minimum:
            break
    width = height * 16 // 9
    scale = (
        f"scale=w='min(iw,if(gte(iw,ih),{width},{height}))':"
        f"h='min(ih,if(gte(iw,ih),{height},{width}))':"
        "force_original_aspect_ratio=decrease:force_divisible_by=2"
    )
    return options + ["-vf", scale, "-fpsmax", str(fps)]


def _encode(ffmpeg, ffprobe, source, target, budget, stopped, progress):
    info = probe_media(ffprobe, source)
    seconds = info.duration
    if not info.video_streams or not math.isfinite(seconds) or seconds <= 0:
        raise UploadError("compression_failed")

    # Reserve room for the MP4 container and encoder variability. Enforce the
    # limit on the complete result, never with -fs (which cuts off the clip).
    total_kbps = int(budget * 8 * 0.94 / seconds / 1000)
    audio_kbps = 0
    if info.audio_streams:
        audio_kbps = 160 if total_kbps >= 2000 else 96 if total_kbps >= 600 else 48
    video_kbps = min(400_000, total_kbps - audio_kbps)
    original_size = source.stat().st_size

    def on_line(line):
        if line.startswith("out_time_us="):
            value = line.partition("=")[2]
            if value.isdecimal():
                progress(min(99, int(int(value) / (seconds * 10_000))))

    for attempt in range(2):
        if stopped.is_set():
            raise UploadError("cancelled")
        if video_kbps < 96:
            raise UploadError("compression_limit")
        ratio = original_size / budget
        buffer_kbits = max(1, min(2 * video_kbps, int(budget * 8 * 0.035 / 1000)))
        audio = ["-map", "0:a:0", "-c:a", "aac", "-b:a", f"{audio_kbps}k", "-ac", "2"] if audio_kbps else []
        command = [
            ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-xerror", "-y",
            "-progress", "pipe:1", "-nostats", "-protocol_whitelist", "file", "-i", str(source),
            "-map", "0:V:0", *audio, "-map_metadata", "-1", "-map_chapters", "-1",
            "-c:v", "libx264", "-preset", "veryfast", "-threads:v", "4", "-pix_fmt", "yuv420p",
            *_video_options(ratio * (1.5 if attempt else 1), video_kbps),
            "-maxrate", f"{video_kbps}k", "-bufsize", f"{buffer_kbits}k",
            "-movflags", "+faststart", str(target),
        ]
        run_command(command, on_line, should_cancel=stopped.is_set)
        if stopped.is_set():
            raise UploadError("cancelled")
        size = target.stat().st_size
        if size <= budget:
            result = probe_media(ffprobe, target)
            if (not result.video_streams or not math.isfinite(result.duration) or result.duration <= 0
                    or result.duration + 0.5 < seconds or (info.audio_streams and not result.audio_streams)):
                raise UploadError("compression_failed")
            return
        video_kbps = int(video_kbps * budget / size * 0.8)
    raise UploadError("compression_limit")


def _prepare(batch: UploadBatch, directory: Path | None, progress):
    ffmpeg = find_tool("ffmpeg.exe", directory)
    ffprobe = find_tool("ffprobe.exe", directory)
    files = list(batch.files)
    indexes = [i for i, file in enumerate(files) if file.needs_compression]
    remaining = MAX_BYTES - sum(f.size for f in files if not f.needs_compression)
    batch.temporary = TemporaryDirectory(prefix="lin-k-feedback-", ignore_cleanup_errors=True)
    for position, index in enumerate(indexes):
        if batch.stopped.is_set():
            raise UploadError("cancelled")
        batch.current = index
        source = files[index]
        if Attachment.inspect(source.path, allow_large_video=True) != source:
            raise UploadError("attachment_changed")
        budget = min(MAX_VIDEO_BYTES, remaining // (len(indexes) - position))
        target = Path(batch.temporary.name) / f"{index}.mp4"
        progress(batch, index, 0)
        _encode(ffmpeg, ffprobe, source.path, target, budget, batch.stopped,
                lambda value, i=index: progress(batch, i, value))
        if Attachment.inspect(source.path, allow_large_video=True) != source:
            raise UploadError("attachment_changed")
        files[index] = Attachment.inspect(target)
        remaining -= files[index].size
        progress(batch, index, 100)
    if remaining < 0:
        raise UploadError("compression_limit")
    batch.current = None
    batch.files = tuple(files)


class VideoCompressor(QObject):
    progress = pyqtSignal(object, int, int)
    finished = pyqtSignal(object, str)

    def start(self, batch: UploadBatch, directory: Path | None):
        def run():
            error = ""
            try:
                with batch.lock:
                    _prepare(batch, directory, self.progress.emit)
            except MissingMediaToolError:
                error = "compression_tools"
            except ExportCancelled:
                error = "cancelled"
            except UploadError as exc:
                error = str(exc)
            except Exception:  # noqa: BLE001 - Do not expose video paths or tool diagnostics.
                error = "compression_failed"
            try:
                self.finished.emit(batch, error)
            except RuntimeError:
                batch.clear_copies()  # The dialog was destroyed during shutdown.

        QThreadPool.globalInstance().start(run)
