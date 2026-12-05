"""Skia sidecar frame source for subtitle export.

Python owns ffmpeg, progress and cleanup; the Skia sidecar renders full RGBA
frames for explicit timestamps into a shared-memory ring.
"""

from __future__ import annotations

import os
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
_DEFAULT_RING_SLOTS_CAP = 64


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


def native_export_threads() -> int:
    raw = os.environ.get("KROK_SUBTITLE_NATIVE_EXPORT_THREADS") or os.environ.get(
        "KROK_SUBTITLE_NATIVE_THREADS",
        "4",
    )
    try:
        return max(int(raw), 1)
    except ValueError:
        return 4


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
) -> Iterator[tuple[int, bytes | memoryview]]:
    """Yield RGBA frames for explicit timestamps. A borrowed frame expires on resume."""
    if borrow_rgba and (not reuse_range_mapping or not verify_frame_identity):
        raise ValueError("borrowed export frames require validated, retained range slots")
    timestamps_all = [int(t_ms) for t_ms in timestamps_ms]
    frame_total = len(timestamps_all)
    if frame_total <= 0:
        return
    worker_threads = native_export_threads() if threads is None else max(int(threads), 1)
    chunk_size = (
        native_export_chunk_frames(width=width, height=height, total_frames=frame_total)
        if chunk_frames is None
        else max(int(chunk_frames), 1)
    )
    generation = 1
    factory = process_factory
    # Windows Skia can keep the allocation when the next completed range has
    # the same geometry. Unix still chooses a fresh owned POSIX key in the
    # sidecar; the supplied string is only a hint there.
    range_key = f"krok-export-{os.getpid()}-{uuid.uuid4().hex}" if reuse_range_mapping else None
    with factory(renderer_path, response_timeout_s=5.0, close_timeout_s=1.0) as renderer:
        configure_kwargs = {"width": width, "height": height, "fps": fps}
        if extra_tracks:
            configure_kwargs["extra_tracks"] = extra_tracks
        if duration_ms is not None:
            configure_kwargs["duration_ms"] = max(int(duration_ms), 0)
        if roll_shift_ms:
            configure_kwargs["roll_shift_ms"] = int(roll_shift_ms)
        renderer.configure(track, style, **configure_kwargs)
        start_frame = 0
        while start_frame < frame_total:
            if should_cancel is not None and should_cancel():
                raise ExportCancelled("已停止导出。")
            count = min(chunk_size, frame_total - start_frame)
            timestamps = timestamps_all[start_frame : start_frame + count]
            shm_key = range_key or f"krok-export-{os.getpid()}-{uuid.uuid4().hex}"
            renderer.start_render_range(
                timestamps,
                generation=generation,
                threads=worker_threads,
                shm_key=shm_key,
                ring_slots=count,
            )
            pending: dict[int, bytes] = {}
            next_emit = 0
            range_done = False
            range_reader = None
            try:
                while not range_done:
                    if should_cancel is not None and should_cancel():
                        renderer.send_cancel_generation(generation)
                        raise ExportCancelled("已停止导出。")
                    event = renderer.read_event()
                    if not event.get("ok", False):
                        raise NativeRendererError(sidecar_diagnostic(str(event.get("error") or event)))
                    if int(event.get("generation", generation)) != generation:
                        continue
                    kind = event.get("event")
                    if kind == "frame_ready":
                        if reuse_range_mapping and range_reader is None:
                            # Skia retains every slot until range_done. Reuse
                            # its mapping across the range and detach before
                            # closing the sidecar on an interrupted export.
                            range_reader = SharedFrameRingReader.from_event(event)
                        if borrow_rgba:
                            # The owner emits in order, with one slot per
                            # frame. Consume the view before resuming.
                            if (event.get("frame_index") != next_emit or next_emit >= count
                                    or event.get("t_ms") != timestamps[next_emit]
                                    or event.get("width") != width or event.get("height") != height):
                                raise NativeRendererError(SourceMessage("Skia 导出共享帧的序号、时间或尺寸与请求不一致"))
                            assert range_reader is not None
                            with range_reader.borrow_packed_rgba_view(event) as frame:
                                yield timestamps[next_emit], frame
                            next_emit += 1
                            continue
                        if range_reader is not None:
                            slot = range_reader.read_frame(event)
                        else:
                            with SharedFrameRingReader.from_event(event) as reader:
                                slot = reader.read_frame(event)
                        frame_index = int(event.get("frame_index", slot.frame_index))
                        if verify_frame_identity and (
                            frame_index < next_emit or frame_index >= count or frame_index in pending
                            or slot.t_ms != timestamps[frame_index]
                            or slot.width != width or slot.height != height
                        ):
                            raise NativeRendererError(SourceMessage("Skia 导出共享帧的序号、时间或尺寸与请求不一致"))
                        pending[frame_index] = shared_slot_rgba_bytes(slot)
                        while next_emit in pending:
                            yield timestamps[next_emit], pending.pop(next_emit)
                            next_emit += 1
                    elif kind == "range_done":
                        range_done = True
                    elif kind == "generation_cancelled":
                        continue
                if next_emit != count:
                    raise NativeRendererError(
                        f"native export range ended before all frames were emitted: {next_emit}/{count}"
                    )
            finally:
                if range_reader is not None:
                    range_reader.close()
                generation += 1
            start_frame += count
