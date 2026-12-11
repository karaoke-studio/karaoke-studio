"""The submit/edit pipeline behind step 7, independent of Qt.

Order: check the draft, upload new video files, upload the cover, submit or
edit, then add the archive to a collection (合集). Uploading takes minutes, so
everything that can be rejected locally is checked before the first byte.
"""

from __future__ import annotations

import copy
import os
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from krok_helper.messages import SourceMessage

from .api import CreatorApi, SubmitResult
from .models import ArchiveDraft, DraftError, ScheduleWindow, VideoPart
from .upload import UposUploader

STAGE_UPLOAD = "upload"
STAGE_COVER = "cover"
STAGE_SUBMIT = "submit"
STAGE_SEASON = "season"

COVER_MAX_WIDTH = 1920


@dataclass
class PartSource:
    """One 分P: either an already submitted part (edit) or a local file to upload.

    ``uploaded`` is set once the page has uploaded the file in the background;
    submitting then reuses it instead of uploading again. ``replaces`` is the submitted
    part a local file takes the place of, kept so the edit can restore it; the file goes
    up as a new video, as when the creator center replaces one.
    """

    title: str
    path: Path | None = None
    existing: VideoPart | None = None
    uploaded: VideoPart | None = None
    replaces: VideoPart | None = None

    @property
    def size(self) -> int:
        return self.path.stat().st_size if self.path is not None else 0


@dataclass
class PublishPlan:
    draft: ArchiveDraft
    parts: list[PartSource]
    cover_image: bytes = b""
    cover_mime: str = "image/jpeg"
    cover43_image: bytes = b""
    season_section_id: int = 0
    schedule: ScheduleWindow | None = None


@dataclass(frozen=True)
class PublishProgress:
    stage: str
    part_index: int = 0
    part_count: int = 0
    sent: int = 0
    total: int = 0
    # Bytes of the current part only; ``sent``/``total`` count all new parts.
    part_sent: int = 0
    part_size: int = 0


@dataclass
class PublishOutcome:
    result: SubmitResult
    edited: bool
    warnings: list[str] = field(default_factory=list)


def check_plan(plan: PublishPlan) -> None:
    """Reject what the creator center would reject, before anything is uploaded."""

    if not plan.parts:
        raise DraftError(SourceMessage("请至少添加一个视频。"))
    for part in plan.parts:
        if part.existing is None and part.uploaded is None and (part.path is None or not part.path.is_file()):
            raise DraftError(SourceMessage("找不到视频文件：{path}", path=str(part.path or "")))
    if not plan.cover_image and not plan.draft.cover:
        raise DraftError(SourceMessage("请设置封面。"))
    if plan.draft.aid and plan.draft.staffs:
        raise DraftError(SourceMessage("暂不支持在应用内修改联合投稿，请在 B 站创作中心网页修改。"))
    probe = copy.copy(plan.draft)
    probe.videos = [VideoPart(filename="pending", title=part.title) for part in plan.parts]
    probe.validate(plan.schedule)


def check_staff_rule(api: CreatorApi, draft: ArchiveDraft) -> None:
    """Ask Bilibili afresh whether this joint submission is still open, before anything is sent.

    The activities that unlock joint submissions change over time, and the page may have
    read them days ago: an activity that has since dropped out would reject the whole archive.
    """

    if draft.aid or not draft.staff_members:
        return
    rule = api.staff_config(strict=True).rule_for(draft.tid, draft.mission_id)
    if rule is None:
        raise DraftError(SourceMessage(
            "B 站目前不允许本稿件发起联合投稿：所选活动可能已结束或不支持联合投稿。请换成支持的活动，或移除合作成员。"))
    if len(draft.staff_members) > rule.max_staff:
        raise DraftError(SourceMessage("合作成员不能超过 {limit} 位。", limit=rule.max_staff))


def run_publish(
    api: CreatorApi,
    plan: PublishPlan,
    *,
    cancel: threading.Event | None = None,
    progress: Callable[[PublishProgress], None] | None = None,
) -> PublishOutcome:
    cancel = cancel or threading.Event()
    report = progress or (lambda _progress: None)
    check_plan(plan)
    check_staff_rule(api, plan.draft)

    uploads = [part for part in plan.parts if part.existing is None and part.uploaded is None]
    total = sum(part.size for part in uploads)
    done = 0
    videos: list[VideoPart] = []
    for part in plan.parts:
        ready = part.existing if part.existing is not None else part.uploaded
        if ready is not None:
            video = copy.copy(ready)
            video.title = part.title
            videos.append(video)
            continue
        index = uploads.index(part)
        base = done

        def on_bytes(sent: int, _size: int, *, base=base, index=index) -> None:
            report(PublishProgress(STAGE_UPLOAD, index, len(uploads), base + sent, total, sent, part.size))

        report(PublishProgress(STAGE_UPLOAD, index, len(uploads), base, total, 0, part.size))
        uploaded = UposUploader(api.session, cancel_event=cancel, progress=on_bytes).upload(part.path)
        uploaded.title = part.title
        videos.append(uploaded)
        done += part.size

    draft = copy.copy(plan.draft)
    draft.videos = videos
    if plan.cover_image:
        report(PublishProgress(STAGE_COVER))
        draft.cover = api.upload_cover(plan.cover_image, plan.cover_mime)
    if plan.cover43_image:
        report(PublishProgress(STAGE_COVER))
        draft.cover43 = api.upload_cover(plan.cover43_image)

    report(PublishProgress(STAGE_SUBMIT))
    edited = bool(draft.aid)
    result = api.edit(draft, plan.schedule) if edited else api.submit(draft, plan.schedule)

    outcome = PublishOutcome(result=result, edited=edited)
    if plan.season_section_id and result.aid:
        report(PublishProgress(STAGE_SEASON))
        try:
            api.add_to_season(plan.season_section_id, result.aid, draft.title)
        except Exception as exc:  # noqa: BLE001 - the archive itself is already submitted
            outcome.warnings.append(SourceMessage("稿件已提交，但加入合集失败：{error}", error=exc))
    return outcome


def grab_video_frame(video: Path, seconds: float, ffmpeg_dir: Path | None = None, *, height: int = 0) -> bytes:
    """One frame of ``video`` at ``seconds``: a full-size JPEG for the cover, or a ``height`` px tall
    thumbnail (PNG, sharpened: a tenfold reduction otherwise looks soft)."""

    from krok_helper.ffmpeg import _build_subprocess_kwargs, find_tool

    # Thumbnails come at their final pixel height, scaled once with Lanczos so they stay crisp.
    scale = (f"scale=-2:{height}:flags=lanczos,unsharp=3:3:1.0" if height
             else f"scale='min({COVER_MAX_WIDTH},iw)':-2")
    output = ["-vcodec", "png"] if height else ["-vcodec", "mjpeg", "-q:v", "2"]
    command = [
        find_tool("ffmpeg", ffmpeg_dir), "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, seconds):.3f}", "-i", str(video), "-frames:v", "1",
        "-vf", scale, "-f", "image2pipe", *output, "-",
    ]
    completed = subprocess.run(command, capture_output=True, timeout=60, **_build_subprocess_kwargs())
    if completed.returncode != 0 or not completed.stdout:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(SourceMessage("无法从视频截取封面：{detail}", detail=detail or completed.returncode))
    return completed.stdout


def video_frame_rate(video: Path, ffmpeg_dir: Path | None = None) -> float:
    """Frames per second of ``video``'s first video stream (0 when ffprobe cannot tell)."""

    from krok_helper.ffmpeg import _build_subprocess_kwargs, find_tool

    command = [
        find_tool("ffprobe", ffmpeg_dir), "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=avg_frame_rate", "-of", "default=noprint_wrappers=1:nokey=1", str(video),
    ]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=30, **_build_subprocess_kwargs())
    text = completed.stdout.strip().splitlines()[0] if completed.stdout.strip() else ""
    try:
        numerator, _, denominator = text.partition("/")
        rate = float(numerator) / float(denominator or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0
    return rate if 0 < rate <= 1000 else 0.0


def video_duration(video: Path, ffmpeg_dir: Path | None = None) -> float:
    """Length of ``video`` in seconds (0 when ffprobe cannot tell)."""

    from krok_helper.ffmpeg import _build_subprocess_kwargs, find_tool

    command = [
        find_tool("ffprobe", ffmpeg_dir), "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(video),
    ]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=30, **_build_subprocess_kwargs())
    try:
        return max(0.0, float(completed.stdout.strip()))
    except ValueError:
        return 0.0


PREVIEW_FRAME_BUDGET = 1200  # frames kept for scrubbing the cover timeline
PREVIEW_MAX_RATE = 4.0  # frames per second of video, at most
PREVIEW_FULL_DECODE_LIMIT = 600.0  # longer videos are sampled from keyframes only, which is far quicker


def preview_frame_rate(duration: float) -> float:
    """Frames per second of video that :func:`stream_video_previews` delivers."""

    return min(PREVIEW_MAX_RATE, PREVIEW_FRAME_BUDGET / duration) if duration > 0 else 0.0


def start_video_previews(video: Path, duration: float, folder: Path, ffmpeg_dir: Path | None = None,
                         *, height: int = 360) -> subprocess.Popen | None:
    """Start writing small JPEG frames of ``video`` into ``folder`` at :func:`preview_frame_rate`,
    in order: :func:`preview_frame_path` ``(folder, i)`` is the frame at ``i / rate`` seconds.

    ffmpeg writes the files itself and runs below normal priority: no Python thread reads its output
    (one that did kept taking the GIL from the UI thread), and decoding never crowds out the UI.
    Returns the running process (``None`` for an empty video); kill it to stop early."""

    from krok_helper.ffmpeg import _build_subprocess_kwargs, find_tool

    rate = preview_frame_rate(duration)
    if rate <= 0:
        return None
    command = [find_tool("ffmpeg", ffmpeg_dir), "-hide_banner", "-loglevel", "error", "-nostdin"]
    if duration > PREVIEW_FULL_DECODE_LIMIT:
        command += ["-skip_frame", "nokey"]  # between keyframes the nearest earlier one stands in
    command += [
        "-i", str(video), "-an", "-sn", "-vf", f"fps={rate:.6f},scale=-2:{height}",
        "-q:v", "4", "-start_number", "0", str(folder / "%06d.jpg"),
    ]
    kwargs = _build_subprocess_kwargs()
    if os.name == "nt":
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, **kwargs)
    if os.name != "nt":
        try:
            os.setpriority(os.PRIO_PROCESS, process.pid, 10)
        except (AttributeError, OSError):
            pass
    return process


def preview_frame_path(folder: Path, index: int) -> Path:
    return folder / f"{index:06d}.jpg"


def grab_video_thumbnails(video: Path, duration: float, count: int, ffmpeg_dir: Path | None = None,
                          *, height: int = 90) -> list[bytes]:
    """``count`` small frames spread evenly over ``video`` for the cover timeline; b"" where one fails."""

    from concurrent.futures import ThreadPoolExecutor

    def grab(seconds: float) -> bytes:
        try:
            return grab_video_frame(video, seconds, ffmpeg_dir, height=height)
        except Exception:  # noqa: BLE001 - one missing thumbnail must not hide the rest
            return b""

    times = [(index + 0.5) * duration / count for index in range(count)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(grab, times))
