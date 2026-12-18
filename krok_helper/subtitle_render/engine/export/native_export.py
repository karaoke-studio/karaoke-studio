"""Skia sidecar frame source for subtitle export.

Python owns ffmpeg, progress and cleanup; the Skia sidecar renders full RGBA
frames for explicit timestamps into a shared-memory ring.
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass

from krok_helper.messages import SourceMessage
from krok_helper.errors import ExportCancelled
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.native.sidecar import (
    NativeRendererError,
    SharedFrameRingReader,
    SharedFrameSlot,
    SidecarProcess,
    sidecar_diagnostic,
)

from .frame_batch import (
    _NATIVE_MAX_RANGE_FRAMES,
    _NATIVE_MAX_RING_BYTES,
    _range_frames,
    _shared_frame_slot_bytes,
    native_export_chunk_frames as native_export_chunk_frames,
)
from .video_memory import video_memory_reader

_MAX_EXPORT_WORKERS = 16
_GPU_START_WORKERS = 2
_GPU_MAX_WORKERS = 4
_RASTER_MAX_WORKERS = 12
# 1080p60 measurements on a shared-memory GPU: roughly 0.45 GiB of
# host allocations and 0.45 GiB of textures per extra session. Charge both
# to RAM only when there is no separately measurable dedicated heap.
_MIB = 1024 ** 2
_RAM_FLOOR = 512 * _MIB
_VIDEO_FLOOR = 768 * _MIB
_SESSION_BYTES = 512 * _MIB
_RECOVERY_MARGIN = 256 * _MIB
# A single low reading can be a passing spike in another application.
_LOW_MEMORY_READINGS = 2
# Allow queued work and driver counters to settle before changing direction.
_MEMORY_STEP_COOLDOWN_RANGES = 6


@dataclass
class _SessionCost:
    host: int = _SESSION_BYTES
    device: int = _SESSION_BYTES

    @classmethod
    def for_scene(cls, width: int, height: int, slot: int, style: Style, extra_tracks: int):
        # Keep the measured 1080p minimum. Larger frames need readback,
        # conversion and zero buffers, plus render and two straight targets.
        rgba = width * height * 4
        extra = max(0, rgba - 1920 * 1080 * 4)
        layers = extra_tracks + int(style.decoration_kind != "none")
        return cls(_SESSION_BYTES + extra * 3 + max(0, slot - 1920 * 1080 * 4),
                   _SESSION_BYTES + extra * 3 + rgba * layers)


def _budget(ram: int | None, video: int | None, *, recovering: bool = False,
            cost: _SessionCost | None = None, rings: int = 0) -> tuple[int | None, int, bool]:
    """Return limiting free bytes, spare worker count and whether VRAM limits it.

    A negative count signals pressure even without a new allocation. A
    zero count means keep rendering with the sessions already allocated.
    """
    margin = _RECOVERY_MARGIN if recovering else 0
    cost = cost or _SessionCost()
    limits = []
    if ram is not None:
        host = cost.host + (cost.device if video is None else 0)
        limits.append(((ram - _RAM_FLOOR - margin - rings) // host, ram, False))
    if video is not None and cost.device:
        limits.append(((video - _VIDEO_FLOOR - margin) // cost.device, video, True))
    slots, free, is_video = min(limits, default=(_MAX_EXPORT_WORKERS, None, False))
    return free, slots, is_video


def _growth_blocked(free: int, is_video: bool) -> SourceMessage:
    return SourceMessage(
        "Skia 导出并行渲染：可用显存不足（剩余 {free} GB），暂不增加工作线程" if is_video else
        "Skia 导出并行渲染：系统可用内存不足（剩余 {free} GB），暂不增加工作线程",
        free=f"{free / 1024 ** 3:.1f}")


def available_memory_bytes() -> int | None:
    """Memory a new allocation can still get, or None when it cannot be read.

    On Windows the smaller of available physical memory and remaining commit:
    an export that ran out of commit had FFmpeg and Python fail to allocate
    while integrated-GPU textures silently failed and frames lost content.
    """
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class _Status(ctypes.Structure):
                _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            status = _Status()
            status.dwLength = ctypes.sizeof(status)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return int(min(status.ullAvailPhys, status.ullAvailPageFile))
        if sys.platform == "darwin":
            import psutil
            return int(psutil.virtual_memory().available)
        with open("/proc/meminfo", encoding="ascii") as meminfo:
            for line in meminfo:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (ImportError, OSError, ValueError, AttributeError):
        return None
    return None


def native_export_threads() -> int | None:
    """Fixed export worker count from the environment; None lets the export tune it."""
    raw = os.environ.get("KROK_SUBTITLE_NATIVE_EXPORT_THREADS", "").strip()
    if not raw:
        return None
    try:
        return min(max(int(raw), 1), _MAX_EXPORT_WORKERS)
    except ValueError:
        return None


def export_worker_bounds(execution_target: str | None, cpu_count: int | None = None) -> tuple[int, int]:
    """Return (start, cap) worker counts for one execution target.

    Raster workers share the CPU with FFmpeg's decoder, filters and encoder,
    which usually set the export speed. Half of the logical processors is the
    most they may take: on a 4-core/8-thread laptop six of them together with
    x264 left the desktop unresponsive and the machine had to be restarted.

    This cap is what keeps such machines usable; the export children stay at
    normal priority unless the user turns on low priority export. Below
    normal priority nearly halved the export speed on every machine tried,
    also with the export confined to 4 or 8 logical processors, while at
    normal priority under this cap a 60 Hz thread sharing those processors
    was never more than 50 ms late.
    """
    if execution_target == "gpu":
        return _GPU_START_WORKERS, _GPU_MAX_WORKERS
    cores = max(int(cpu_count or os.cpu_count() or 1), 1)
    cap = max(min(cores // 2, _RASTER_MAX_WORKERS), 1)
    return min(4, max(cap // 2, 1)), cap


def budget_saved_workers(requested: int, execution_target: str | None,
                         free_memory: Callable[[], int | None] | None = None,
                         video: int | None = None, *, cost: _SessionCost | None = None,
                         rings: int = 0) -> int:
    """At one thread the owner renders alone, without an extra GPU session."""
    count = max(int(requested), 1)
    if execution_target != "gpu" and cost is None:
        cost = _SessionCost(128 * _MIB, 0)
    _, slots, _ = _budget((free_memory or available_memory_bytes)(), video, cost=cost, rings=rings)
    return max(1, min(count, slots))


class ExportWorkerTuner:
    """Adjust active render workers from pressure in the real export stream.

    Waiting for sidecar frames means rendering is holding up the encoder;
    little waiting means more workers cannot raise the output rate. This does
    not compare adjacent lyric ranges as if they had equal rendering cost.

    FFmpeg takes frames without delay while its filter and encoder queues
    fill, so the first seconds of an export look render-bound even when the
    encoder is the slower side. Ranges are not judged until ``warmup_s`` of
    export time has passed.
    """

    WINDOW = 2
    GROW_WAIT_SHARE = 0.5
    SHRINK_WAIT_SHARE = 0.08
    SHRINK_WINDOWS = 3
    WARMUP_S = 5.0

    def __init__(self, start: int, cap: int, *, fixed: bool = False, warmup_s: float | None = None,
                 free_memory: Callable[[], int | None] | None = None,
                 free_video: Callable[[], int | None] | None = None,
                 cost: _SessionCost | None = None,
                 rings: int = 0,
                 initial_memory: tuple[int | None, int | None] = (None, None)) -> None:
        self.cap = max(int(cap), 1)
        self.workers = min(max(int(start), 1), self.cap)
        self.fixed = fixed
        self._free_memory = free_memory
        self._free_video = free_video
        self._memory_blocked = False
        # Whole-machine deltas include FFmpeg and unrelated applications.
        # Keep the scene estimate and recheck live headroom on every batch.
        self._cost = cost or _SessionCost()
        self._rings = rings
        ram, video = initial_memory
        self._seen_ram = ram is not None
        self._seen_video = video is not None
        self.emergency = self._critical(ram, video)
        self.memory_pressure = _budget(ram, video, cost=cost, rings=rings)[1] < 0
        self._pool_failed = False
        self._missing_video_seconds: float | None = None
        self._low_readings = 0
        self._stable_seconds = 0.0
        self._memory_cooldown = 0
        self._skip = 1  # the first range also pays for creating the workers
        self._warmup_left = max(float(self.WARMUP_S if warmup_s is None else warmup_s), 0.0)
        self._samples: list[tuple[int, float, float]] = []
        self._low_windows = 0

    @staticmethod
    def _critical(ram: int | None, video: int | None) -> bool:
        return ((ram is not None and ram < _RAM_FLOOR // 2)
                or (video is not None and video < _VIDEO_FLOOR // 2))

    def limit(self, available: int, *, requested: int | None = None) -> SourceMessage | None:
        """Lower the count to what the sidecar could actually run."""
        available = max(int(available), 1)
        if available >= (self.workers if requested is None else requested):
            return None
        # The already queued range reports the same failure. Count only a
        # fresh attempt after recovery against the single retry allowance.
        if not self.memory_pressure:
            if self._pool_failed:
                self.cap = min(self.cap, available)
            self._pool_failed = True
            self.memory_pressure = True
            self._stable_seconds = 0.0
        if available >= self.workers:
            return None
        before = self.workers
        self.workers = available
        self._low_windows = 0
        self._samples.clear()
        self._skip = 1
        return SourceMessage("Skia 导出并行渲染：只能启用 {count} 个工作线程（请求 {requested} 个），已按实际数量继续",
                             count=available, requested=before)

    def observe(self, frames: int, seconds: float, wait_seconds: float,
                workers: int | None = None) -> SourceMessage | None:
        """Record a finished range; ignore ranges launched before a change.

        Even a fixed/benchmark count yields to an actual memory shortage; only
        its throughput-based adjustment is disabled, not this safety valve.
        """
        if frames <= 0 or seconds <= 0:
            return None
        current = workers is None or workers == self.workers
        if self._memory_cooldown > 0:
            self._memory_cooldown -= 1
        ram = self._free_memory() if self._free_memory is not None else None
        video = self._free_video() if self._free_video else None
        self._seen_ram |= ram is not None
        self._seen_video |= video is not None
        # A sustained PDH/NVML outage uses the combined RAM budget from
        # startup without a counter. A single slow batch is not an outage.
        can_expand = not (self._seen_ram and ram is None)
        if self._seen_video and video is None:
            elapsed = self._missing_video_seconds
            self._missing_video_seconds = 0.0 if elapsed is None else elapsed + seconds
            can_expand = ram is not None and self._missing_video_seconds >= 3.0
        else:
            self._missing_video_seconds = None
        free, slots, is_video = _budget(ram, video, cost=self._cost)
        self.emergency = self._critical(ram, video)
        if slots < 0:
            self._stable_seconds = 0.0
            # Ranges still running with an earlier count say nothing new.
            if current:
                self._low_readings += 1
            if self.emergency or (current and self._low_readings >= _LOW_MEMORY_READINGS):
                self.memory_pressure = True
            if self.workers > 1 and (self.emergency or (
                    current and self._low_readings >= _LOW_MEMORY_READINGS and self._memory_cooldown == 0)):
                self.workers = 1 if self.emergency else self.workers - 1
                self._low_readings = 0
                self._memory_cooldown = _MEMORY_STEP_COOLDOWN_RANGES
                self._low_windows = 0
                self._samples.clear()
                self._skip = 1
                return SourceMessage(
                    "Skia 导出并行渲染：可用显存不足（剩余 {free} GB），工作线程降至 {count} 个" if is_video else
                    "Skia 导出并行渲染：系统可用内存不足（剩余 {free} GB），工作线程降至 {count} 个",
                    free=f"{free / 1024 ** 3:.1f}", count=self.workers,
                )
            # No throughput growth while memory is short.
            return None
        self._low_readings = 0
        if self.memory_pressure:
            # The low-memory queue holds just one small range. Restoring
            # both full rings must not bring us straight back below the floor.
            if (not current or not can_expand or free is None or
                    _budget(ram, video, cost=self._cost, rings=self._rings, recovering=True)[1] < 0):
                self._stable_seconds = 0.0
                return None
            # Six one-frame batches can pass in milliseconds. Require stable
            # headroom before expanding the queue and rebuilding devices.
            self._stable_seconds += seconds
            if self._stable_seconds < 1.0:
                return None
            self.memory_pressure = False
            self._memory_cooldown = 0
            return None
        if self.fixed:
            # At one thread the owner renders alone. Returning to two
            # requires creating both worker sessions (Skia selectWorkers).
            free, recovered, is_video = _budget(ram, video, recovering=True, cost=self._cost)
            needed = 2 if self.workers == 1 else 1
            if (free is not None and recovered >= needed and current
                    and can_expand and self.workers < self.cap and self._memory_cooldown == 0):
                self.workers += 1
                self._memory_cooldown = _MEMORY_STEP_COOLDOWN_RANGES
                return SourceMessage(
                    "Skia 导出并行渲染：可用显存已恢复（剩余 {free} GB），工作线程回到 {count} 个" if is_video else
                    "Skia 导出并行渲染：系统可用内存已恢复（剩余 {free} GB），工作线程回到 {count} 个",
                    free=f"{free / 1024 ** 3:.1f}", count=self.workers,
                )
            return None
        if self._warmup_left > 0:
            self._warmup_left -= seconds
            return None
        if workers is not None and workers != self.workers:
            return None
        if self._skip:
            self._skip -= 1
            return None
        self._samples.append((frames, seconds, min(max(wait_seconds, 0.0), seconds)))
        if len(self._samples) < self.WINDOW:
            return None
        total_frames = sum(item[0] for item in self._samples)
        total_seconds = sum(item[1] for item in self._samples)
        wait_share = sum(item[2] for item in self._samples) / total_seconds
        fps = total_frames / total_seconds
        self._samples.clear()
        if wait_share >= self.GROW_WAIT_SHARE:
            self._low_windows = 0
            if can_expand and self.workers < self.cap:
                grown = min(self.workers + min(2, max(self.workers // 2, 1)), self.cap)
                if self._memory_cooldown:
                    return None
                active = self.workers if self.workers > 1 else 0
                grown = min(grown, active + slots)
                if grown <= self.workers:
                    if self._memory_blocked:
                        return None
                    self._memory_blocked = True
                    return _growth_blocked(free, is_video)
                self._memory_blocked = False
                self.workers = grown
                self._skip = 1
                return SourceMessage("Skia 导出并行渲染：渲染跟不上编码（{fps} 帧/秒），工作线程增至 {count} 个",
                                     fps=f"{fps:.1f}", count=self.workers)
        elif wait_share <= self.SHRINK_WAIT_SHARE:
            self._low_windows += 1
            if self._low_windows >= self.SHRINK_WINDOWS and self.workers > 1:
                # No cooldown here: it only exists for memory steps. Holding
                # one worker for six ranges made render-bound GPU exports
                # slower than 5.0.3.2; growth already needs two full windows.
                self.workers -= 1
                self._low_windows = 0
                self._skip = 1
                return SourceMessage("Skia 导出并行渲染：渲染等待较少，工作线程降至 {count} 个",
                                     count=self.workers)
        else:
            self._low_windows = 0
        return None


def shared_slot_rgba_bytes(slot: SharedFrameSlot) -> bytes:
    """Return tightly packed RGBA (or planar YUVA 4:2:0) bytes for ffmpeg rawvideo stdin."""
    if slot.pixel_format == "yuva420p":
        expected = max(int(slot.width), 0) * max(int(slot.height), 0) * 5 // 2
        if len(slot.payload) < expected:
            raise NativeRendererError(f"shared frame payload is truncated: {len(slot.payload)} < {expected}")
        return bytes(slot.payload[:expected])
    row_bytes = max(int(slot.width), 0) * 4
    stride = int(slot.stride)
    height = max(int(slot.height), 0)
    if row_bytes <= 0 or height <= 0:
        return b""
    if stride == row_bytes:
        expected = row_bytes * height
        return bytes(slot.payload[:expected])
    if stride < row_bytes:
        raise NativeRendererError(f"shared frame stride is too small: {stride} < {row_bytes}")
    payload = bytes(slot.payload)
    expected = stride * height
    if len(payload) < expected:
        raise NativeRendererError(f"shared frame payload is truncated: {len(payload)} < {expected}")
    packed = bytearray(row_bytes * height)
    for y in range(height):
        src_start = y * stride
        dst_start = y * row_bytes
        packed[dst_start : dst_start + row_bytes] = payload[src_start : src_start + row_bytes]
    return bytes(packed)


class _Range:
    """One render_range request and the Python-side timing of its frames."""

    def __init__(self, start_frame: int, timestamps: list[int], generation: int, workers: int) -> None:
        self.start_frame = start_frame
        self.timestamps = timestamps
        self.count = len(timestamps)
        self.generation = generation
        self.workers = workers
        self.reported_workers: int | None = None
        self.reader: SharedFrameRingReader | None = None
        self.done = False
        self.followed = False
        self.next_emit = 0
        self.pending: dict[int, bytes] = {}
        self.wait_s = 0.0
        self.began_at: float | None = None
        # Events of this range read while an earlier range was being consumed.
        self.deferred: deque[dict] = deque()


def iter_native_rgba_frames_at_times(
    track: TimingTrack,
    style: Style,
    timestamps_ms: list[int],
    *,
    width: int,
    height: int,
    fps: int,
    duration_ms: int | None = None,
    roll_shift_ms: int = 0,
    renderer_path: str | os.PathLike[str] | None = None,
    threads: int | None = None,
    chunk_frames: int | None = None,
    should_cancel: Callable[[], bool] | None = None,
    process_factory: Callable[..., SidecarProcess],
    extra_tracks: list[TimingTrack] | None = None,
    verify_frame_identity: bool = False,
    reuse_range_mapping: bool = False,
    borrow_rgba: bool = False,
    on_log: Callable[[SourceMessage], None] | None = None,
    profile_context: tuple | None = None,
    pixel_format: str = "rgba8888",
    export_crop: bool = False,
    configured_renderer: SidecarProcess | None = None,
) -> Iterator[tuple[int, bytes | memoryview]]:
    """Yield RGBA frames for explicit timestamps. A borrowed frame expires on resume.

    ``pixel_format="yuva420p"`` makes the sidecar convert each frame to planar
    YUVA 4:2:0 (BT.709 limited) for an MP4 that blends in 4:2:0.

    ``threads`` (or ``KROK_SUBTITLE_NATIVE_EXPORT_THREADS``) fixes the number
    of sidecar render workers; otherwise it is tuned between ranges.
    """
    if borrow_rgba and (not reuse_range_mapping or not verify_frame_identity):
        raise ValueError("borrowed export frames require validated, retained range slots")
    timestamps_all = [int(t_ms) for t_ms in timestamps_ms]
    frame_total = len(timestamps_all)
    if frame_total <= 0:
        return
    fixed_workers = max(int(threads), 1) if threads is not None else native_export_threads()
    # Two keys alternate so the next range can render while Python still
    # writes the frames of the previous one. Windows Skia keeps each
    # allocation while its geometry stays the same; Unix still chooses a
    # fresh owned POSIX key in the sidecar, the string is only a hint there.
    process_tag = f"krok-export-{os.getpid()}-{uuid.uuid4().hex}"
    range_keys = (f"{process_tag}-a", f"{process_tag}-b") if reuse_range_mapping else None
    with ExitStack() as resources:
        if configured_renderer is None:
            renderer = resources.enter_context(process_factory(
                renderer_path, response_timeout_s=5.0, close_timeout_s=1.0
            ))
        else:
            renderer = configured_renderer
        configure_kwargs = {"width": width, "height": height, "fps": fps}
        if extra_tracks:
            configure_kwargs["extra_tracks"] = extra_tracks
        if duration_ms is not None:
            configure_kwargs["duration_ms"] = max(int(duration_ms), 0)
        if roll_shift_ms:
            configure_kwargs["roll_shift_ms"] = int(roll_shift_ms)
        if configured_renderer is None:
            if export_crop:
                configure_kwargs["export_crop"] = True
            renderer.configure(track, style, **configure_kwargs)
        viewport = getattr(renderer, "export_viewport", None)
        if export_crop and viewport:
            frame_width = int(viewport["width"])
            frame_height = int(viewport["height"])
        else:
            frame_width = width
            frame_height = height
        if pixel_format == "yuva420p":
            crop_top = int((viewport or {}).get("top", 0))
            if (
                frame_width % 2
                or frame_height % 2
                or crop_top % 2
            ):
                raise NativeRendererError(
                    "YUVA 4:2:0 frames need even dimensions "
                    "(including crop_top)"
                )
        # 在 native configure 完成后，使用最终实际输出尺寸计算共享槽容量。
        slot_bytes = _shared_frame_slot_bytes(frame_width, frame_height, pixel_format)

        def log(message: SourceMessage | None) -> None:
            if message is not None and on_log is not None:
                on_log(message)

        info = getattr(renderer, "skia_info", None) or {}
        target = info.get("execution_target")
        video_free = video_memory_reader(info.get("adapter_name"), resources) if target == "gpu" else None

        video = video_free() if video_free else None
        saved_workers = False
        if fixed_workers is None and profile_context is not None:
            from .worker_benchmark import load_workers
            fixed_workers = load_workers(info, renderer.executable_path, profile_context)
            saved_workers = fixed_workers is not None
        if fixed_workers is None:
            requested, cap = export_worker_bounds(target)
            # Avoid spending the entire warmup at two workers on short exports.
            if video is not None:
                requested = cap
        else:
            requested = cap = fixed_workers
        # Bound concurrency by a full batch, not by a short final tail.
        capacity = _range_frames(chunk_frames, workers=cap, width=frame_width, height=frame_height,
                                 remaining=_NATIVE_MAX_RANGE_FRAMES, pixel_format=pixel_format)
        cap = min(cap, capacity, _MAX_EXPORT_WORKERS)
        requested = min(requested, cap)
        ram = available_memory_bytes()
        cost = _SessionCost.for_scene(frame_width, frame_height, slot_bytes, style, len(extra_tracks or ()))
        if target != "gpu":
            # Raster owns a surface and CPU buffers without a device session.
            cost = _SessionCost(128 * _MIB + 3 * width * height * 4 + slot_bytes, 0)
        rings = min(frame_total, 2 * capacity) * slot_bytes
        start = budget_saved_workers(requested, target, lambda: ram, video, cost=cost, rings=rings)
        if start < requested:
            free, _, is_video = _budget(ram, video, cost=cost, rings=rings)
            log(_growth_blocked(free, is_video))
        if start != requested and fixed_workers is not None:
            if saved_workers:
                log(SourceMessage(
                    "Skia 导出并行渲染：测速保存的 {requested} 个工作线程超过当前内存预算，本次先启用 {count} 个",
                    requested=requested, count=start,
                ))
            else:
                log(SourceMessage(
                    "Skia 导出并行渲染：只能启用 {count} 个工作线程（请求 {requested} 个），已按实际数量继续",
                    count=start, requested=requested,
                ))
        tuner = ExportWorkerTuner(start, cap, fixed=fixed_workers is not None,
                                  free_memory=available_memory_bytes, free_video=video_free,
                                  cost=cost, rings=rings, initial_memory=(ram, video))
        if on_log is not None:
            on_log(SourceMessage("Skia 导出并行渲染：固定 {count} 个工作线程", count=tuner.workers) if tuner.fixed
                   else SourceMessage("Skia 导出并行渲染：起始 {count} 个工作线程，自动调整（上限 {cap} 个）",
                                      count=tuner.workers, cap=tuner.cap))

        generation = 0
        ranges_started = 0
        next_frame = 0
        # Ranges requested but not yet fully consumed, oldest first. Two stay
        # outstanding: the sidecar renders the next range while Python writes
        # this one, so no range boundary leaves the render workers idle.
        outstanding: deque[_Range] = deque()
        by_generation: dict[int, _Range] = {}

        def start_next() -> None:
            nonlocal generation, ranges_started, next_frame
            if next_frame >= frame_total:
                return
            generation += 1
            workers = tuner.workers
            remaining = frame_total - next_frame
            count = _range_frames(
                chunk_frames, workers=workers, width=frame_width, height=frame_height,
                remaining=remaining, pixel_format=pixel_format,
            )
            if tuner.memory_pressure:
                count = min(count, workers)
            # Logged once: later ranges change size with the worker count,
            # which the tuner already reports.
            if generation == 1:
                log(SourceMessage(
                    "Skia 导出共享内存：每帧 {slot} MiB（{format}），首批 {count} 帧",
                    slot=f"{slot_bytes / 1024 ** 2:.2f}", format=pixel_format, count=count,
                ))
            item = _Range(next_frame, timestamps_all[next_frame : next_frame + count], generation, workers)
            shm_key = (range_keys[ranges_started % 2] if range_keys is not None
                       else f"krok-export-{os.getpid()}-{uuid.uuid4().hex}")
            ranges_started += 1
            next_frame += count
            # The second range queues behind the running one; the sidecar
            # admits it because the range before it has already reported done.
            renderer.start_render_range(item.timestamps, generation=item.generation, threads=workers,
                                        shm_key=shm_key, ring_slots=count,
                                        queue_depth=2 if outstanding else 1,
                                        pixel_format=None if pixel_format == "rgba8888" else pixel_format,
                                        memory_pressure=tuner.memory_pressure)
            outstanding.append(item)
            by_generation[item.generation] = item

        def read(item: _Range) -> dict:
            """Return the next event of ``item``; park other ranges' events on them."""
            while True:
                if item.deferred:
                    event = item.deferred.popleft()
                else:
                    began = time.perf_counter()
                    event = renderer.read_event()
                    item.wait_s += time.perf_counter() - began
                if not event.get("ok", False):
                    raise NativeRendererError(sidecar_diagnostic(str(event.get("error") or event)))
                owner = int(event.get("generation", item.generation))
                if owner == item.generation:
                    return event
                other = by_generation.get(owner)
                if other is not None:
                    other.deferred.append(event)

        def finish(item: _Range) -> None:
            """Read range_done before the last frame is handed out."""
            if item.followed:
                return
            item.followed = True
            while not item.done:
                event = read(item)
                kind = event.get("event")
                if kind == "range_done":
                    item.done = True
                elif kind == "frame_ready":
                    raise NativeRendererError(SourceMessage("Skia 导出共享帧的序号、时间或尺寸与请求不一致"))
            # The sidecar runs min(workers, frames) and reports fewer when it
            # could not create or keep some of them.
            if item.reported_workers is not None and item.reported_workers < min(item.workers, item.count):
                log(tuner.limit(item.reported_workers, requested=item.workers))

        def cancel() -> None:
            for item in outstanding:
                renderer.send_cancel_generation(item.generation)
            raise ExportCancelled("已停止导出。")

        def fill_queue() -> None:
            depth = 1 if tuner.memory_pressure else 2
            while len(outstanding) < depth and next_frame < frame_total:
                start_next()

        fill_queue()
        try:
            while outstanding:
                current = outstanding[0]
                if current.began_at is None:
                    current.began_at = time.perf_counter()
                if should_cancel is not None and should_cancel():
                    cancel()
                while current.next_emit < current.count:
                    if should_cancel is not None and should_cancel():
                        cancel()
                    event = read(current)
                    kind = event.get("event")
                    if kind == "range_done":
                        raise NativeRendererError(
                            f"native export range ended before all frames were emitted: "
                            f"{current.next_emit}/{current.count}"
                        )
                    if kind != "frame_ready":
                        continue
                    reported = event.get("workers")
                    if isinstance(reported, int):
                        current.reported_workers = (reported if current.reported_workers is None
                                                    else min(current.reported_workers, reported))
                    if reuse_range_mapping and current.reader is None:
                        # Skia retains every slot until range_done. Reuse its
                        # mapping across the range and detach before closing
                        # the sidecar on an interrupted export.
                        current.reader = SharedFrameRingReader.from_event(event)
                    if borrow_rgba:
                        # The owner emits in order, with one slot per frame.
                        # Consume the view before resuming.
                        index = current.next_emit
                        if (event.get("frame_index") != index or index >= current.count
                                or event.get("t_ms") != current.timestamps[index]
                                or event.get("width") != frame_width or event.get("height") != frame_height):
                            raise NativeRendererError(SourceMessage("Skia 导出共享帧的序号、时间或尺寸与请求不一致"))
                        if index == current.count - 1:
                            finish(current)
                        assert current.reader is not None
                        with current.reader.borrow_packed_rgba_view(event) as frame:
                            yield current.timestamps[index], frame
                        current.next_emit += 1
                        continue
                    if current.reader is not None:
                        slot = current.reader.read_frame(event)
                    else:
                        with SharedFrameRingReader.from_event(event) as reader:
                            slot = reader.read_frame(event)
                    frame_index = int(event.get("frame_index", slot.frame_index))
                    if verify_frame_identity and (
                        frame_index < current.next_emit or frame_index >= current.count
                        or frame_index in current.pending
                        or slot.t_ms != current.timestamps[frame_index]
                        or slot.width != frame_width or slot.height != frame_height
                    ):
                        raise NativeRendererError(SourceMessage("Skia 导出共享帧的序号、时间或尺寸与请求不一致"))
                    current.pending[frame_index] = shared_slot_rgba_bytes(slot)
                    while current.next_emit in current.pending:
                        if current.next_emit == current.count - 1:
                            finish(current)
                        yield current.timestamps[current.next_emit], current.pending.pop(current.next_emit)
                        current.next_emit += 1
                finish(current)
                if current.reader is not None:
                    current.reader.close()
                    current.reader = None
                outstanding.popleft()
                del by_generation[current.generation]
                log(tuner.observe(current.count, time.perf_counter() - current.began_at, current.wait_s,
                                  workers=current.workers))
                # This range's key is free again: reuse it for the range after next.
                fill_queue()
        finally:
            for item in outstanding:
                if item.reader is not None:
                    item.reader.close()
