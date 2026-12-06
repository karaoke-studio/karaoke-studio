"""Skia sidecar frame source for subtitle export.

Python owns ffmpeg, progress and cleanup; the Skia sidecar renders full RGBA
frames for explicit timestamps into a shared-memory ring.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Callable, Iterator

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

_DEFAULT_TARGET_CHUNK_BYTES = 128 * 1024 * 1024
_MAX_CHUNK_BYTES = 240 * 1024 * 1024  # the sidecar refuses rings above 256 MiB
_DEFAULT_RING_SLOTS_CAP = 64
_FRAMES_PER_WORKER = 3
_MAX_EXPORT_WORKERS = 16
_GPU_START_WORKERS = 2
_GPU_MAX_WORKERS = 4
_RASTER_MAX_WORKERS = 12
_LARGE_EXPORT_PIXELS = 1920 * 1080


def native_export_chunk_frames(
    *,
    width: int,
    height: int,
    total_frames: int,
    target_bytes: int | None = None,
) -> int:
    """Choose a range size that keeps the shared-memory ring bounded."""
    frame_bytes = max(int(width), 1) * max(int(height), 1) * 4
    try:
        raw_target = (
            int(target_bytes)
            if target_bytes is not None
            else int(os.environ.get("KROK_SUBTITLE_NATIVE_EXPORT_CHUNK_BYTES", _DEFAULT_TARGET_CHUNK_BYTES))
        )
    except ValueError:
        raw_target = _DEFAULT_TARGET_CHUNK_BYTES
    by_bytes = max(raw_target, frame_bytes) // frame_bytes
    capped = min(max(int(by_bytes), 1), _DEFAULT_RING_SLOTS_CAP)
    return max(1, min(capped, max(int(total_frames), 1)))


def native_export_threads() -> int | None:
    """Fixed export worker count from the environment; None lets the export tune it."""
    raw = os.environ.get("KROK_SUBTITLE_NATIVE_EXPORT_THREADS", "").strip()
    if not raw:
        return None
    try:
        return min(max(int(raw), 1), _MAX_EXPORT_WORKERS)
    except ValueError:
        return None


def export_worker_bounds(
    execution_target: str | None,
    cpu_count: int | None = None,
    *,
    width: int = 0,
    height: int = 0,
) -> tuple[int, int]:
    """Return (start, cap) worker counts for one execution target."""
    large_export = max(int(width), 0) * max(int(height), 0) >= _LARGE_EXPORT_PIXELS
    if execution_target == "gpu":
        return _GPU_START_WORKERS + int(large_export), _GPU_MAX_WORKERS
    cores = max(int(cpu_count or os.cpu_count() or 1), 1)
    cap = max(min(cores - 2, _RASTER_MAX_WORKERS), 1)
    start_ceiling = 8 if large_export else 4
    return min(max(min(start_ceiling, cores // 2), 1), cap), cap


class ExportWorkerTuner:
    """Choose the sidecar's export worker count from measured range throughput.

    A range is render-bound when Python spends most of it waiting for frames.
    Then one worker is added; the count stays only if two measured ranges
    deliver at least ``gain`` more frames per second than the two before it.
    Otherwise it reverts and waits ``cooldown`` windows before probing again.
    An encoder-bound export (Python busy writing the pipe) never adds workers.
    """

    WINDOW = 2
    WAIT_SHARE = 0.5

    def __init__(self, start: int, cap: int, *, fixed: bool = False, gain: float = 0.05, cooldown: int = 8) -> None:
        self.cap = max(int(cap), 1)
        self.workers = min(max(int(start), 1), self.cap)
        self.fixed = fixed
        self.gain = gain
        self.cooldown = cooldown
        self._skip = 1  # the first range also pays for creating the workers
        self._samples: list[tuple[int, float, float]] = []
        self._baseline: float | None = None
        self._probing_from: int | None = None
        self._rest = 0

    def limit(self, available: int) -> SourceMessage | None:
        """Lower the count to what the sidecar could actually run."""
        available = max(int(available), 1)
        if available >= self.workers:
            return None
        before = self.workers
        self.workers = self.cap = available
        self._probing_from = None
        self._baseline = None
        self._samples.clear()
        self._skip = 1
        return SourceMessage("Skia 导出并行渲染：只能启用 {count} 个工作线程（请求 {requested} 个），已按实际数量继续",
                             count=available, requested=before)

    def observe(self, frames: int, seconds: float, wait_seconds: float,
                workers: int | None = None) -> SourceMessage | None:
        """Record one finished range; return a log line when the count changes.

        ``workers`` is the count the range ran with. The next range is already
        in flight when a range finishes, so ranges started before the latest
        change are ignored.
        """
        if self.fixed or frames <= 0 or seconds <= 0:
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
        if self._probing_from is not None:
            before, baseline = self._probing_from, self._baseline or 0.0
            self._probing_from = None
            if fps < baseline * (1.0 + self.gain):
                self.workers = before
                self._baseline = None
                self._rest = self.cooldown
                return SourceMessage(
                    "Skia 导出并行渲染：{tried} 个工作线程未明显提速（{fps} → {new_fps} 帧/秒），恢复为 {count} 个",
                    tried=before + 1, fps=f"{baseline:.1f}", new_fps=f"{fps:.1f}", count=before)
        self._baseline = fps
        if self._rest:
            self._rest -= 1
            return None
        if wait_share < self.WAIT_SHARE or self.workers >= self.cap:
            return None
        self._probing_from = self.workers
        self.workers += 1
        self._skip = 1
        return SourceMessage("Skia 导出并行渲染：渲染跟不上编码（{fps} 帧/秒），工作线程增至 {count} 个",
                             fps=f"{fps:.1f}", count=self.workers)


def shared_slot_rgba_bytes(slot: SharedFrameSlot) -> bytes:
    """Return tightly packed RGBA bytes suitable for ffmpeg rawvideo stdin."""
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


def _range_frames(chunk_frames: int | None, *, workers: int, width: int, height: int, remaining: int) -> int:
    if chunk_frames is not None:
        return max(1, min(int(chunk_frames), remaining))
    base = native_export_chunk_frames(width=width, height=height, total_frames=remaining)
    if os.environ.get("KROK_SUBTITLE_NATIVE_EXPORT_CHUNK_BYTES"):
        return base
    # Several frames per worker keep the pool busy until the range's tail.
    frame_bytes = max(int(width), 1) * max(int(height), 1) * 4
    ceiling = max(min(_MAX_CHUNK_BYTES // frame_bytes, _DEFAULT_RING_SLOTS_CAP), 1)
    return max(1, min(max(base, _FRAMES_PER_WORKER * workers), ceiling, remaining))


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
) -> Iterator[tuple[int, bytes | memoryview]]:
    """Yield RGBA frames for explicit timestamps. A borrowed frame expires on resume.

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
    # writes the last frame of the previous one. Windows Skia keeps each
    # allocation while its geometry stays the same; Unix still chooses a
    # fresh owned POSIX key in the sidecar, the string is only a hint there.
    process_tag = f"krok-export-{os.getpid()}-{uuid.uuid4().hex}"
    range_keys = (f"{process_tag}-a", f"{process_tag}-b") if reuse_range_mapping else None
    with process_factory(renderer_path, response_timeout_s=5.0, close_timeout_s=1.0) as renderer:
        configure_kwargs = {"width": width, "height": height, "fps": fps}
        if extra_tracks:
            configure_kwargs["extra_tracks"] = extra_tracks
        if duration_ms is not None:
            configure_kwargs["duration_ms"] = max(int(duration_ms), 0)
        if roll_shift_ms:
            configure_kwargs["roll_shift_ms"] = int(roll_shift_ms)
        renderer.configure(track, style, **configure_kwargs)
        if fixed_workers is not None:
            tuner = ExportWorkerTuner(fixed_workers, fixed_workers, fixed=True)
        else:
            target = (getattr(renderer, "skia_info", None) or {}).get("execution_target")
            tuner = ExportWorkerTuner(*export_worker_bounds(target, width=width, height=height))
        if on_log is not None:
            on_log(SourceMessage("Skia 导出并行渲染：固定 {count} 个工作线程", count=tuner.workers) if tuner.fixed
                   else SourceMessage("Skia 导出并行渲染：起始 {count} 个工作线程，自动调整（上限 {cap} 个）",
                                      count=tuner.workers, cap=tuner.cap))

        def log(message: SourceMessage | None) -> None:
            if message is not None and on_log is not None:
                on_log(message)

        generation = 0
        ranges_started = 0

        def start_range(start_frame: int) -> _Range:
            nonlocal generation, ranges_started
            generation += 1
            workers = tuner.workers
            count = _range_frames(chunk_frames, workers=workers, width=width, height=height,
                                  remaining=frame_total - start_frame)
            item = _Range(start_frame, timestamps_all[start_frame : start_frame + count], generation, workers)
            shm_key = (range_keys[ranges_started % 2] if range_keys is not None
                       else f"krok-export-{os.getpid()}-{uuid.uuid4().hex}")
            ranges_started += 1
            renderer.start_render_range(item.timestamps, generation=item.generation, threads=workers,
                                        shm_key=shm_key, ring_slots=count)
            return item

        def read(item: _Range) -> dict:
            began = time.perf_counter()
            event = renderer.read_event()
            item.wait_s += time.perf_counter() - began
            if not event.get("ok", False):
                raise NativeRendererError(sidecar_diagnostic(str(event.get("error") or event)))
            return event

        def finish(item: _Range) -> _Range | None:
            """Read range_done and start the next range before the last frame is consumed."""
            if item.followed:
                return None
            item.followed = True
            while not item.done:
                event = read(item)
                if int(event.get("generation", item.generation)) != item.generation:
                    continue
                kind = event.get("event")
                if kind == "range_done":
                    item.done = True
                elif kind == "frame_ready":
                    raise NativeRendererError(SourceMessage("Skia 导出共享帧的序号、时间或尺寸与请求不一致"))
            # The sidecar runs min(workers, frames) and reports fewer when it
            # could not create or keep some of them.
            if item.reported_workers is not None and item.reported_workers < min(item.workers, item.count):
                log(tuner.limit(item.reported_workers))
            next_start = item.start_frame + item.count
            return start_range(next_start) if next_start < frame_total else None

        def cancel(*items: _Range | None) -> None:
            for item in items:
                if item is not None:
                    renderer.send_cancel_generation(item.generation)
            raise ExportCancelled("已停止导出。")

        current: _Range | None = start_range(0)
        upcoming: _Range | None = None
        try:
            while current is not None:
                if current.began_at is None:
                    current.began_at = time.perf_counter()
                if should_cancel is not None and should_cancel():
                    cancel(current)
                while current.next_emit < current.count:
                    if should_cancel is not None and should_cancel():
                        cancel(current, upcoming)
                    event = read(current)
                    if int(event.get("generation", current.generation)) != current.generation:
                        continue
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
                                or event.get("width") != width or event.get("height") != height):
                            raise NativeRendererError(SourceMessage("Skia 导出共享帧的序号、时间或尺寸与请求不一致"))
                        if index == current.count - 1:
                            upcoming = finish(current)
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
                        or slot.width != width or slot.height != height
                    ):
                        raise NativeRendererError(SourceMessage("Skia 导出共享帧的序号、时间或尺寸与请求不一致"))
                    current.pending[frame_index] = shared_slot_rgba_bytes(slot)
                    while current.next_emit in current.pending:
                        if current.next_emit == current.count - 1:
                            upcoming = finish(current)
                        yield current.timestamps[current.next_emit], current.pending.pop(current.next_emit)
                        current.next_emit += 1
                if not current.followed:
                    upcoming = finish(current)
                if current.reader is not None:
                    current.reader.close()
                    current.reader = None
                log(tuner.observe(current.count, time.perf_counter() - current.began_at, current.wait_s,
                                  workers=current.workers))
                current, upcoming = upcoming, None
        finally:
            for item in (current, upcoming):
                if item is not None and item.reader is not None:
                    item.reader.close()
