"""Opt-in, end-to-end Skia export worker benchmark and local results."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Callable

from krok_helper.app_paths import get_settings_path
from krok_helper.errors import ExportCancelled
from krok_helper.subtitle_render.domain.timing import timing_line_start_ms
from krok_helper.subtitle_render.engine.export.export_command import subtitle_pipe_format
from krok_helper.subtitle_render.engine.export.frame_batch import _range_frames
from krok_helper.subtitle_render.engine.export.render_job import RenderJob, OUTPUT_FORMAT_MP4
from krok_helper.subtitle_render.engine.timing.timeline import track_duration_ms
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess, SkiaSelection
from krok_helper.subtitle_render.native.skia_process import resolve_skia_renderer_path

PROFILE_NAME = "skia_export_workers.json"
PROFILE_VERSION = 2
MAX_WORKERS = 16  # sidecar protocol limit
CANDIDATES = tuple(range(1, MAX_WORKERS + 1))


def profile_context(job: RenderJob) -> tuple:
    return (job.encoder_mode, job.codec, job.encoding_parallelism, job.preset,
            job.crf, job.bitrate_mbps, job.width, job.height, job.fps, job.rgb_composite)


def profile_key(info: dict, renderer_path: Path, context: tuple) -> str:
    """Include the actual backend, device, driver and sidecar build."""
    stat = Path(renderer_path).stat()
    identity = (PROFILE_VERSION, os.cpu_count(), info.get("execution_target"),
                info.get("api"), info.get("adapter_name"), info.get("driver"),
                stat.st_size, stat.st_mtime_ns, context)
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def _profile_path() -> Path:
    return get_settings_path().parent / PROFILE_NAME


def load_workers(info: dict, renderer_path: Path, context: tuple) -> int | None:
    try:
        records = json.loads(_profile_path().read_text(encoding="utf-8"))
        value = records.get(profile_key(info, renderer_path, context))
        return value if type(value) is int and 1 <= value <= MAX_WORKERS else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def save_workers(info: dict, renderer_path: Path, context: tuple, workers: int) -> None:
    if not 1 <= workers <= MAX_WORKERS:
        raise ValueError("invalid Skia worker count")
    path = _profile_path()
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(records, dict):
            records = {}
    except (OSError, ValueError, TypeError):
        records = {}
    records[profile_key(info, renderer_path, context)] = workers
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        pending.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def sample_range(job: RenderJob, duration_ms: int = 10000) -> tuple[int, int]:
    """Select a lyric-active fixed clip on the complete export timeline."""
    total = int(job.duration_ms or track_duration_ms(job.track))
    end_limit = min(int(job.export_end_ms or total), total)
    start_limit = max(int(job.export_start_ms), 0)
    if end_limit - start_limit < 1000:
        raise ValueError("工程可导出时长不足 1 秒")
    span = min(duration_ms, end_limit - start_limit)
    starts = sorted(timing_line_start_ms(line) + int(job.roll_shift_ms or 0)
                    for track in (job.track, *job.extra_tracks) for line in track.lines if line.chars)
    center = starts[len(starts) // 2] if starts else (start_limit + end_limit) // 2
    start = max(start_limit, min(center - span // 3, end_limit - span))
    return start, start + span


def benchmark_export_workers(
    job: RenderJob, *, render: Callable[..., object], ffmpeg_dir: Path | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int, int, float], None] | None = None,
) -> tuple[int, dict[int, float]]:
    """Render the same clip with every candidate; save only a completed result.

    The measured time includes Skia, background compositing, the selected
    encoder and its fixed parallelism. No trial writes into the user's export
    directory and no normal export performs a benchmark.
    """
    if job.output_format != OUTPUT_FORMAT_MP4:
        raise ValueError("请先选择 MP4 格式进行渲染线程测速")
    start, end = sample_range(job)
    # A worker needs its own retained slot. A short last batch is fine,
    # but at least one full batch must be able to use the requested count.
    capacity = _range_frames(
        None, workers=MAX_WORKERS, width=job.width, height=job.height,
        remaining=max(1, (end - start) * job.fps // 1000),
        pixel_format="yuva420p" if subtitle_pipe_format(job) == "yuva420p" else "rgba8888",
    )
    candidates = [count for count in CANDIDATES if count <= capacity]
    renderer_path = resolve_skia_renderer_path()
    enabled = job.gpu_export_enabled
    if enabled is None:
        enabled = os.environ.get("KROK_SUBTITLE_GPU_EXPORT", "1").lower() not in {"0", "false", "off", "no"}
    with SkiaRendererProcess(renderer_path, selection=SkiaSelection.from_environment(gpu_enabled=bool(enabled))) as renderer:
        configure = {"width": job.width, "height": job.height, "fps": job.fps,
                     "extra_tracks": list(job.extra_tracks)}
        if job.duration_ms is not None:
            configure["duration_ms"] = job.duration_ms
        if job.roll_shift_ms:
            configure["roll_shift_ms"] = job.roll_shift_ms
        renderer.configure(job.track, job.style, **configure)
        info = dict(renderer.skia_info)
    scores: dict[int, list[float]] = {}
    failures: dict[int, str] = {}
    with tempfile.TemporaryDirectory(prefix="krok_skia_benchmark_") as directory:
        def trial(workers: int, index: int, count: int) -> None:
            if should_cancel is not None and should_cancel():
                raise ExportCancelled("测速已取消")
            output = Path(directory) / f"trial_{index:02d}.mp4"
            clip = replace(job, output_path=output, export_start_ms=start,
                           export_end_ms=end, include_audio=False, render_workers=workers)
            began = time.perf_counter()
            try:
                messages = []
                render(clip, ffmpeg_dir=ffmpeg_dir, should_cancel=should_cancel,
                       logger=messages.append)
                if any("使用 Skia Raster 从头重新导出" in str(message)
                       or "自动切换 CPU 编码" in str(message) for message in messages):
                    raise RuntimeError("测速期间渲染或编码设备回退")
                # The time would belong to fewer workers than this trial names.
                if any(
                    "Skia 导出并行渲染：只能启用" in str(message)
                    or "工作线程降至" in str(message)
                    for message in messages
                ):
                    raise RuntimeError("测速期间可用内存不足，工作线程被减少")
                elapsed = time.perf_counter() - began
                scores.setdefault(workers, []).append(elapsed)
                if on_progress is not None:
                    on_progress(index, count, workers, elapsed)
            except ExportCancelled:
                raise
            except Exception as exc:  # an unsupported high worker count must not discard lower scores
                # A failed repeat must invalidate the earlier winning score.
                scores.pop(workers, None)
                failures[workers] = str(exc)
                if on_progress is not None:
                    on_progress(index, count, workers, 0.0)
            finally:
                output.unlink(missing_ok=True)

        for index, workers in enumerate(candidates, 1):
            trial(workers, index, len(candidates) + min(3, len(candidates)))
        if not scores:
            raise RuntimeError("渲染线程测速全部失败：" + next(iter(failures.values())))
        finalists = sorted(scores, key=lambda count: scores[count][0])[:3]
        for index, workers in enumerate(reversed(finalists), len(candidates) + 1):
            trial(workers, index, len(candidates) + len(finalists))
    if not scores:
        raise RuntimeError("渲染线程测速全部失败：" + next(iter(failures.values())))
    averaged = {workers: sum(times) / len(times) for workers, times in scores.items()}
    # Prefer the lower count when speeds are effectively tied.
    fastest = min(averaged.values())
    winner = min(workers for workers, seconds in averaged.items() if seconds <= fastest * 1.03)
    if should_cancel is not None and should_cancel():
        raise ExportCancelled("测速已取消")
    save_workers(info, renderer_path, profile_context(job), winner)
    return winner, averaged
