from __future__ import annotations

import os
from dataclasses import dataclass

import pytest

from krok_helper.errors import ExportCancelled
from krok_helper.subtitle_render.engine.export import native_export as ne
from krok_helper.subtitle_render.domain.models import Style, TimingChar, TimingLine, TimingTrack


def _track() -> TimingTrack:
    return TimingTrack(lines=[TimingLine(chars=[TimingChar("a", 0)], end_ms=1000)])


def test_native_export_chunk_frames_respects_memory_target() -> None:
    # Each slot is 64 header bytes plus the frame, so two 100x100 RGBA frames need 80 128 bytes.
    assert ne.native_export_chunk_frames(width=100, height=100, total_frames=100, target_bytes=80_128) == 2
    assert ne.native_export_chunk_frames(width=100, height=100, total_frames=100, target_bytes=80_127) == 1
    assert ne.native_export_chunk_frames(width=100, height=100, total_frames=1, target_bytes=1) == 1


def test_native_export_chunk_frames_sizes_yuva_slots_by_their_planes() -> None:
    # 1080p: RGBA slot 8 294 464 bytes, YUVA 4:2:0 slot 5 184 064 bytes; default budget 128 MiB.
    assert ne.native_export_chunk_frames(width=1920, height=1080, total_frames=1000) == 16
    assert ne.native_export_chunk_frames(width=1920, height=1080, total_frames=1000, pixel_format="yuva420p") == 25
    assert ne._shared_frame_slot_bytes(1920, 1080, "yuva420p") == 64 + 1920 * 1080 * 5 // 2
    assert ne._shared_frame_slot_bytes(1920, 1080, "bgra8888_premultiplied") == 64 + 1920 * 1080 * 4


def test_native_export_chunk_bytes_override_cannot_exceed_the_sidecar_ring_limit(monkeypatch) -> None:
    monkeypatch.setenv("KROK_SUBTITLE_NATIVE_EXPORT_CHUNK_BYTES", str(1024 ** 3))
    slot = ne._shared_frame_slot_bytes(1920, 1080, "rgba8888")
    count = ne.native_export_chunk_frames(width=1920, height=1080, total_frames=1000)
    assert count == 256 * 1024 * 1024 // slot == 32
    assert ne._range_frames(None, workers=16, width=1920, height=1080, remaining=1000) == 32


@pytest.mark.parametrize(
    ("width", "height", "pixel_format", "message"),
    [
        (1919, 1080, "yuva420p", "even dimensions"),
        (1920, 1081, "yuva420p", "even dimensions"),
        (0, 1080, "rgba8888", "must be positive"),
        (1920, 1080, "rgb24", "unsupported"),
    ],
)
def test_shared_frame_slot_bytes_rejects_layouts_the_sidecar_refuses(width, height, pixel_format, message) -> None:
    with pytest.raises(ne.NativeRendererError, match=message):
        ne._shared_frame_slot_bytes(width, height, pixel_format)


def test_shared_frame_slot_bytes_rejects_a_single_frame_above_the_ring_limit() -> None:
    with pytest.raises(ne.NativeRendererError):
        ne._shared_frame_slot_bytes(8192, 8192, "rgba8888")


@pytest.mark.parametrize("pixel_format", ["rgba8888", "yuva420p"])
@pytest.mark.parametrize("size", [(2, 2), (1280, 720), (1920, 1080), (2560, 1440), (3840, 2160), (7680, 4320)])
@pytest.mark.parametrize("chunk_frames", [None, 1, 64, 120, 500])
def test_range_frames_always_fit_the_sidecar_range(pixel_format, size, chunk_frames) -> None:
    width, height = size
    slot = ne._shared_frame_slot_bytes(width, height, pixel_format)
    for workers in (1, 2, 8, 16):
        for remaining in (1, 7, 10_000):
            count = ne._range_frames(chunk_frames, workers=workers, width=width, height=height,
                                     remaining=remaining, pixel_format=pixel_format)
            # SkiaFrames::range accepts 1..120 frames in at most 256 MiB, headers included.
            assert 1 <= count <= min(remaining, 120)
            assert count * slot <= 256 * 1024 * 1024


def test_range_frames_grow_with_workers_within_the_chunk_ceiling() -> None:
    assert ne._range_frames(None, workers=16, width=1920, height=1080, remaining=10_000) == 30
    assert ne._range_frames(None, workers=16, width=1920, height=1080, remaining=10_000,
                            pixel_format="yuva420p") == 48
    assert ne._range_frames(None, workers=1, width=1920, height=1080, remaining=10_000,
                            pixel_format="yuva420p") == 25


def test_native_export_chunk_frames_ignores_invalid_env(monkeypatch) -> None:
    monkeypatch.setenv("KROK_SUBTITLE_NATIVE_EXPORT_CHUNK_BYTES", "bad")

    assert ne.native_export_chunk_frames(width=100, height=100, total_frames=100) == 64


@dataclass(frozen=True)
class _FakeSlot:
    width: int
    height: int
    stride: int
    payload: bytes
    frame_index: int = 0
    t_ms: int = 0
    pixel_format: str = "rgba8888"


def test_shared_slot_rgba_bytes_packs_strided_rows() -> None:
    slot = _FakeSlot(
        width=2,
        height=2,
        stride=12,
        payload=bytes(
            [
                1, 2, 3, 4, 5, 6, 7, 8, 99, 99, 99, 99,
                9, 10, 11, 12, 13, 14, 15, 16, 88, 88, 88, 88,
            ]
        ),
    )

    assert ne.shared_slot_rgba_bytes(slot) == bytes(
        [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]
    )


class _FakeRingReader:
    def __init__(self, event):
        self._event = event

    @classmethod
    def from_event(cls, event):
        return cls(event)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None

    def close(self):
        return None

    def read_frame(self, event):
        frame_index = int(event["frame_index"])
        return _FakeSlot(
            width=1,
            height=1,
            stride=4,
            payload=bytes([frame_index, frame_index, frame_index, 255]),
            frame_index=frame_index,
            t_ms=event["t_ms"],
        )


class _FakeNativeRendererProcess:
    instances = []

    def __init__(self, *args, **kwargs):
        self.configures = []
        self.ranges = []
        self.events = []
        self.cancels = []
        _FakeNativeRendererProcess.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None

    def configure(self, *args, **kwargs):
        self.configures.append((args, kwargs))
        return {"ok": True, "event": "configured"}

    def start_render_range(self, timestamps, *, generation, threads, shm_key=None, ring_slots=3,
                           queue_depth=1, pixel_format=None, memory_pressure=False):
        index = len(self.ranges)
        self.ranges.append(
            {
                "timestamps": list(timestamps),
                "generation": generation,
                "threads": threads,
                "shm_key": shm_key,
                "ring_slots": ring_slots,
                "queue_depth": queue_depth,
                "memory_pressure": memory_pressure,
                "pixel_format": pixel_format,
            }
        )
        for frame_index, t_ms in reversed(list(enumerate(timestamps))):
            self.events.append(
                {
                    "ok": True,
                    "event": "frame_ready",
                    "generation": generation,
                    "frame_index": frame_index,
                    "t_ms": int(t_ms),
                    "payload": "shared_memory",
                    "shm_key": shm_key,
                }
            )
        self.events.append(
            {
                "ok": True,
                "event": "range_done",
                "generation": generation,
                "frames": len(timestamps),
                "chunk": index,
            }
        )
        return {"ok": True, "event": "range_queued" if queue_depth > 1 else "range_started"}

    def read_event(self):
        return self.events.pop(0)

    def send_cancel_generation(self, generation):
        self.cancels.append(int(generation))


class _CroppedFakeNativeRendererProcess(_FakeNativeRendererProcess):
    export_viewport = {
        "top": 688,
        "width": 1920,
        "height": 392,
        "cropped": True,
    }


class _OddCropFakeNativeRendererProcess(_FakeNativeRendererProcess):
    export_viewport = {
        "top": 1,
        "width": 2,
        "height": 2,
        "cropped": True,
    }


def test_iter_native_rgba_frames_yields_ordered_bytes_across_chunks(monkeypatch) -> None:
    _FakeNativeRendererProcess.instances.clear()
    monkeypatch.setattr(ne, "SharedFrameRingReader", _FakeRingReader)

    frames = list(
        ne.iter_native_rgba_frames_at_times(
            _track(),
            Style(),
            [0, 500, 1000],
            width=1,
            height=1,
            fps=2,
            threads=2,
            chunk_frames=2,
            process_factory=_FakeNativeRendererProcess,
        )
    )

    assert frames == [
        (0, bytes([0, 0, 0, 255])),
        (500, bytes([1, 1, 1, 255])),
        (1000, bytes([0, 0, 0, 255])),
    ]
    process = _FakeNativeRendererProcess.instances[-1]
    assert process.ranges[0]["timestamps"] == [0, 500]
    assert process.ranges[0]["ring_slots"] == 2
    assert process.ranges[1]["timestamps"] == [1000]
    assert process.configures[0][1] == {"width": 1, "height": 1, "fps": 2}


def test_skia_export_logs_the_shared_memory_layout_once(monkeypatch) -> None:
    monkeypatch.setattr(ne, "SharedFrameRingReader", _FakeRingReader)
    logs = []
    frames = list(ne.iter_native_rgba_frames_at_times(
        _track(), Style(), [0, 17, 33, 50, 67], width=2, height=2, fps=60, chunk_frames=2, threads=2,
        process_factory=_FakeNativeRendererProcess, on_log=logs.append, pixel_format="yuva420p",
    ))
    assert len(frames) == 5
    layout = [message for message in logs if "共享内存" in str(message)]
    assert len(layout) == 1
    assert [item["pixel_format"] for item in _FakeNativeRendererProcess.instances[-1].ranges] == ["yuva420p"] * 3


def test_skia_export_rejects_odd_yuva_sizes_before_starting_the_sidecar(monkeypatch) -> None:
    _FakeNativeRendererProcess.instances.clear()
    with pytest.raises(ne.NativeRendererError, match="even dimensions"):
        list(ne.iter_native_rgba_frames_at_times(
            _track(), Style(), [0], width=3, height=2, fps=60,
            process_factory=_FakeNativeRendererProcess, pixel_format="yuva420p",
        ))
    assert _FakeNativeRendererProcess.instances == []


def test_skia_export_uses_cropped_viewport_for_all_rgba_ranges(monkeypatch) -> None:
    _CroppedFakeNativeRendererProcess.instances.clear()
    monkeypatch.setattr(ne, "SharedFrameRingReader", _FakeRingReader)

    frames = list(ne.iter_native_rgba_frames_at_times(
        _track(),
        Style(),
        list(range(50)),
        width=1920,
        height=1080,
        fps=60,
        threads=1,
        process_factory=_CroppedFakeNativeRendererProcess,
        export_crop=True,
    ))

    assert len(frames) == 50
    process = _CroppedFakeNativeRendererProcess.instances[-1]
    expected_slot = ne._shared_frame_slot_bytes(1920, 392, "rgba8888")
    expected_first_range = min(
        50,
        ne._NATIVE_MAX_RING_BYTES // expected_slot,
        ne._NATIVE_MAX_RANGE_FRAMES,
    )
    assert process.ranges[0]["ring_slots"] == expected_first_range
    assert all(
        item["ring_slots"] <= ne._NATIVE_MAX_RING_FRAMES
        for item in process.ranges
    )
    assert process.configures[0][1]["width"] == 1920
    assert process.configures[0][1]["height"] == 1080


def test_skia_export_cropped_yuva_capacity_uses_actual_frame_height() -> None:
    full = ne._range_frames(
        None,
        workers=16,
        width=1920,
        height=1080,
        remaining=10_000,
        pixel_format="yuva420p",
    )
    cropped = ne._range_frames(
        None,
        workers=16,
        width=1920,
        height=392,
        remaining=10_000,
        pixel_format="yuva420p",
    )

    assert cropped > full
    assert (
        cropped * ne._shared_frame_slot_bytes(1920, 392, "yuva420p")
        <= 256 * 1024 * 1024
    )
    assert cropped <= ne._NATIVE_MAX_RANGE_FRAMES


def test_skia_export_rejects_odd_cropped_yuva_viewport(monkeypatch) -> None:
    _OddCropFakeNativeRendererProcess.instances.clear()

    with pytest.raises(ne.NativeRendererError, match="even"):
        list(ne.iter_native_rgba_frames_at_times(
            _track(),
            Style(),
            [0],
            width=2,
            height=3,
            fps=60,
            process_factory=_OddCropFakeNativeRendererProcess,
            export_crop=True,
            pixel_format="yuva420p",
        ))


def test_saved_benchmark_workers_override_the_default_gpu_cap(monkeypatch, tmp_path) -> None:
    from krok_helper.subtitle_render.engine.export import worker_benchmark

    class Process(_FakeNativeRendererProcess):
        skia_info = {"execution_target": "gpu"}
        executable_path = tmp_path / "sidecar.exe"

    monkeypatch.setattr(ne, "SharedFrameRingReader", _FakeRingReader)
    monkeypatch.setattr(ne, "available_memory_bytes", lambda: 64 * 1024 ** 3)
    monkeypatch.setattr(worker_benchmark, "load_workers", lambda *_args: 10)
    frames = list(ne.iter_native_rgba_frames_at_times(
        _track(), Style(), [0, 17], width=1, height=1, fps=60,
        process_factory=Process, profile_context=("nvenc", "h264", 0, 1, 1, 60),
    ))
    assert len(frames) == 2
    assert Process.instances[-1].ranges[0]["threads"] == 10


@pytest.mark.parametrize(("target", "expected"), [("gpu", 3), ("raster", 10)])
def test_saved_benchmark_workers_start_within_current_memory_budget(monkeypatch, tmp_path, target, expected) -> None:
    from krok_helper.subtitle_render.engine.export import worker_benchmark

    class Process(_FakeNativeRendererProcess):
        skia_info = {"execution_target": target}
        executable_path = tmp_path / "sidecar.exe"

    monkeypatch.setattr(ne, "SharedFrameRingReader", _FakeRingReader)
    # Leave space for the two retained rings above the three session budgets.
    monkeypatch.setattr(ne, "available_memory_bytes", lambda: int(3.5 * 1024 ** 3) + ne._MIB)
    monkeypatch.setattr(worker_benchmark, "load_workers", lambda *_args: 10)
    frames = list(ne.iter_native_rgba_frames_at_times(
        _track(), Style(), [0, 17], width=1, height=1, fps=60,
        process_factory=Process, profile_context=("nvenc", "h264", 0, 1, 1, 60),
    ))
    assert len(frames) == 2
    assert Process.instances[-1].ranges[0]["threads"] == expected


def test_iter_native_rgba_frames_sends_cancel_when_cancelled_mid_range(monkeypatch) -> None:
    _FakeNativeRendererProcess.instances.clear()
    monkeypatch.setattr(ne, "SharedFrameRingReader", _FakeRingReader)
    calls = {"count": 0}

    def should_cancel() -> bool:
        calls["count"] += 1
        return calls["count"] >= 2

    with pytest.raises(ExportCancelled):
        list(
            ne.iter_native_rgba_frames_at_times(
                _track(),
                Style(),
                [0, 500],
                width=1,
                height=1,
                fps=2,
                threads=1,
                chunk_frames=2,
                should_cancel=should_cancel,
                process_factory=_FakeNativeRendererProcess,
            )
        )

    assert _FakeNativeRendererProcess.instances[-1].cancels == [1]


@pytest.mark.parametrize('invalid', ['timestamp', 'duplicate', 'index'])
def test_skia_export_rejects_inconsistent_frame_identity(monkeypatch, invalid):
    class Process(_FakeNativeRendererProcess):
        def start_render_range(self, *args, **kwargs):
            result = super().start_render_range(*args, **kwargs)
            if invalid == 'timestamp':
                self.events[0]['t_ms'] += 1
            elif invalid == 'duplicate':
                self.events.insert(1, dict(self.events[0]))
            else:
                self.events[0]['frame_index'] = 2
            return result

    monkeypatch.setattr(ne, 'SharedFrameRingReader', _FakeRingReader)
    with pytest.raises(ne.NativeRendererError, match='序号、时间或尺寸'):
        list(ne.iter_native_rgba_frames_at_times(_track(), Style(), [0, 17], width=1, height=1, fps=60,
                                                process_factory=Process, verify_frame_identity=True))


@pytest.mark.parametrize('interrupt', [False, True])
@pytest.mark.parametrize('pressure', [False, True])
def test_skia_export_reuses_mapping_and_detaches_before_shutdown(monkeypatch, interrupt, pressure):
    lifecycle = []
    # A busy test host may switch to one retained frame per batch.
    monkeypatch.setattr(ne, 'available_memory_bytes', lambda: (80 if pressure else 8192) * ne._MIB)

    class Process(_FakeNativeRendererProcess):
        def __exit__(self, *_exc):
            lifecycle.append('shutdown')

    class Reader(_FakeRingReader):
        def __init__(self, event):
            super().__init__(event)
            lifecycle.append('open')

        def close(self):
            lifecycle.append('close')

    monkeypatch.setattr(ne, 'SharedFrameRingReader', Reader)
    frames = ne.iter_native_rgba_frames_at_times(_track(), Style(), [0, 17, 33, 50, 67], width=1,
                                              height=1, fps=60, chunk_frames=3, process_factory=Process,
                                              verify_frame_identity=True, reuse_range_mapping=True)
    if interrupt:
        assert next(frames)[0] == 0
        assert lifecycle == ['open']
        frames.close()
        assert lifecycle == ['open', 'close', 'shutdown']
    else:
        assert [time_ms for time_ms, _ in frames] == [0, 17, 33, 50, 67]
        assert lifecycle == ['open', 'close'] * (5 if pressure else 2) + ['shutdown']
        first, second = Process.instances[-1].ranges[:2]
        # Adjacent ranges alternate between two retained mappings.
        assert first['shm_key'] != second['shm_key']
        assert first['generation'] != second['generation']


def test_skia_export_keeps_the_next_range_queued_while_consuming_one(monkeypatch) -> None:
    monkeypatch.setattr(ne, "SharedFrameRingReader", _FakeRingReader)
    frames = ne.iter_native_rgba_frames_at_times(_track(), Style(), [0, 17, 33, 50, 67, 83, 100], width=1,
                                              height=1, fps=60, chunk_frames=3, threads=2,
                                              process_factory=_FakeNativeRendererProcess,
                                              verify_frame_identity=True, reuse_range_mapping=True)
    started = []
    for _time_ms, _frame in frames:
        started.append(len(_FakeNativeRendererProcess.instances[-1].ranges))
    # The next range is queued while Python writes every frame of the current one;
    # a range's key is reused only after all of its frames were consumed.
    assert started == [2, 2, 2, 3, 3, 3, 3]
    ranges = _FakeNativeRendererProcess.instances[-1].ranges
    keys = [item["shm_key"] for item in ranges]
    assert keys[0] == keys[2] != keys[1]
    assert [item["queue_depth"] for item in ranges] == [1, 2, 2]


def test_skia_export_parks_events_of_the_queued_range(monkeypatch) -> None:
    class Process(_FakeNativeRendererProcess):
        def start_render_range(self, *args, **kwargs):
            result = super().start_render_range(*args, **kwargs)
            if len(self.ranges) == 2:
                # The queued range's frames interleave with the running range's tail.
                tail = [event for event in self.events if event["generation"] == 2]
                head = [event for event in self.events if event["generation"] == 1]
                self.events[:] = head[:1] + tail[:1] + head[1:] + tail[1:]
            return result

    monkeypatch.setattr(ne, "SharedFrameRingReader", _FakeRingReader)
    frames = list(ne.iter_native_rgba_frames_at_times(
        _track(), Style(), [0, 17, 33, 50], width=1, height=1, fps=60, chunk_frames=2, threads=1,
        process_factory=Process, verify_frame_identity=True))
    assert [time_ms for time_ms, _ in frames] == [0, 17, 33, 50]


def test_export_worker_bounds_follow_target_and_cores() -> None:
    assert ne.export_worker_bounds("gpu", 16) == (2, 4)
    assert ne.export_worker_bounds("raster", 16) == (4, 8)
    assert ne.export_worker_bounds("raster", 32) == (4, 12)
    # A 4-core/8-thread laptop keeps half of its threads for FFmpeg and the desktop.
    assert ne.export_worker_bounds("raster", 8) == (2, 4)
    assert ne.export_worker_bounds("raster", 4) == (1, 2)
    assert ne.export_worker_bounds(None, 2) == (1, 1)
    assert ne.export_worker_bounds("raster", 1) == (1, 1)


def test_export_threads_env_fixes_the_count(monkeypatch) -> None:
    monkeypatch.delenv("KROK_SUBTITLE_NATIVE_EXPORT_THREADS", raising=False)
    assert ne.native_export_threads() is None
    monkeypatch.setenv("KROK_SUBTITLE_NATIVE_EXPORT_THREADS", "6")
    assert ne.native_export_threads() == 6
    monkeypatch.setenv("KROK_SUBTITLE_NATIVE_EXPORT_THREADS", "bad")
    assert ne.native_export_threads() is None


def _feed(tuner, fps, *, wait_share=0.8, ranges=2, frames=12):
    messages = []
    for _ in range(ranges):
        seconds = frames / fps
        messages.append(tuner.observe(frames, seconds, seconds * wait_share))
    return [message for message in messages if message is not None]


def test_worker_tuner_grows_from_real_render_pressure_without_comparing_batch_fps() -> None:
    tuner = ne.ExportWorkerTuner(4, 10, warmup_s=0)
    assert _feed(tuner, 40, ranges=1) == []  # warm-up range is ignored
    assert len(_feed(tuner, 40)) == 1 and tuner.workers == 6
    _feed(tuner, 12, ranges=1)  # each batch can have different lyrics/cost
    assert len(_feed(tuner, 12)) == 1 and tuner.workers == 8
    _feed(tuner, 80, ranges=1)
    assert len(_feed(tuner, 80)) == 1 and tuner.workers == 10
    assert _feed(tuner, 20, ranges=5) == [] and tuner.workers == 10


def test_worker_tuner_sheds_workers_only_after_sustained_encoder_pressure() -> None:
    tuner = ne.ExportWorkerTuner(4, 8, warmup_s=0)
    _feed(tuner, 40, ranges=1)
    assert _feed(tuner, 40, wait_share=0.01, ranges=5) == []
    [message] = _feed(tuner, 40, wait_share=0.01, ranges=1)
    assert tuner.workers == 3 and "降至 3" in message
    _feed(tuner, 40, wait_share=0.01, ranges=1)  # skip changed range
    assert _feed(tuner, 40, wait_share=0.2, ranges=6) == []
    assert tuner.workers == 3


def test_worker_tuner_regrows_from_one_worker_without_memory_cooldown() -> None:
    # Render-bound NVENC exports often dip to the owner alone; waiting six
    # ranges there was measurably slower than 5.0.3.2.
    tuner = ne.ExportWorkerTuner(2, 4, warmup_s=0)
    _feed(tuner, 40, ranges=1)
    [message] = _feed(tuner, 40, wait_share=0.01, ranges=6)
    assert tuner.workers == 1 and "降至 1" in message
    _feed(tuner, 40, ranges=1)  # skip changed range
    [message] = _feed(tuner, 40, ranges=2)
    assert tuner.workers == 2 and "增至 2" in message


def test_worker_tuner_ignores_ranges_started_before_a_change() -> None:
    tuner = ne.ExportWorkerTuner(2, 4, warmup_s=0)
    tuner.observe(12, 0.3, 0.25, workers=2)  # warm-up
    tuner.observe(12, 0.3, 0.25, workers=2)
    assert tuner.observe(12, 0.3, 0.25, workers=2) is not None and tuner.workers == 3
    # The range already in flight still ran with two workers.
    assert tuner.observe(12, 0.1, 0.0, workers=2) is None
    tuner.observe(12, 1.0, 0.9, workers=3)  # first range with the new worker
    tuner.observe(12, 0.2, 0.15, workers=3)
    tuner.observe(12, 0.2, 0.15, workers=3)
    assert tuner.workers == 4  # 60 fps against 40 fps: kept, probing further


def test_worker_tuner_does_not_add_workers_when_encoder_bound() -> None:
    tuner = ne.ExportWorkerTuner(2, 4, warmup_s=0)
    _feed(tuner, 40, wait_share=0.2, ranges=1)
    assert _feed(tuner, 40, wait_share=0.2, ranges=6) == []
    assert tuner.workers == 2


def test_worker_tuner_waits_until_the_encoder_queues_have_filled() -> None:
    """The 1080p60 freeze log: 65 fps while FFmpeg buffered, 22 fps once it encoded."""
    tuner = ne.ExportWorkerTuner(4, 6)
    # Startup: FFmpeg swallows frames, so nearly all time is spent waiting on the renderer.
    assert _feed(tuner, 65, wait_share=0.9, ranges=15, frames=15) == []
    assert tuner.workers == 4
    # Steady state: the pipe blocks on the encoder, so rendering is rarely waited for.
    assert _feed(tuner, 22, wait_share=0.05, ranges=12, frames=15) != []
    assert tuner.workers == 3


def test_worker_tuner_adds_gpu_workers_only_while_memory_is_free() -> None:
    """The AMD iGPU log: workers grew to 4 while the machine ran out of memory."""
    free = [int(1.25 * 1024 ** 3)]
    tuner = ne.ExportWorkerTuner(2, 4, warmup_s=0, free_memory=lambda: free[0])
    _feed(tuner, 40, ranges=1)
    [message] = _feed(tuner, 40)
    assert tuner.workers == 2 and "1.2 GB" in str(message)
    assert _feed(tuner, 40, ranges=6) == [] and tuner.workers == 2  # reported once
    free[0] = 3 * 1024 ** 3
    [message] = _feed(tuner, 40)
    assert tuner.workers == 3 and "增至 3" in str(message)
    unknown = ne.ExportWorkerTuner(2, 4, warmup_s=0, free_memory=lambda: None)
    _feed(unknown, 40, ranges=1)
    assert len(_feed(unknown, 40)) == 1 and unknown.workers == 3


def test_available_memory_is_read_on_this_platform() -> None:
    free = ne.available_memory_bytes()
    assert free is None or free > 0


def test_worker_tuner_respects_fixed_count_and_sidecar_limit() -> None:
    fixed = ne.ExportWorkerTuner(3, 3, fixed=True)
    assert _feed(fixed, 40, ranges=6) == [] and fixed.workers == 3
    tuner = ne.ExportWorkerTuner(4, 12)
    assert tuner.limit(5) is None
    message = tuner.limit(2)
    assert tuner.workers == 2 and tuner.cap == 12 and "2" in message


@pytest.mark.parametrize("fixed", [False, True])
def test_worker_tuner_reduces_gpu_and_raster_workers_under_memory_pressure(fixed) -> None:
    free = [256 * 1024 ** 2]
    tuner = ne.ExportWorkerTuner(4, 4, fixed=fixed, warmup_s=0, free_memory=lambda: free[0])
    # A single low reading may be a passing spike.
    assert tuner.observe(12, 0.3, 0.24, workers=4) is None and tuner.workers == 4
    message = tuner.observe(12, 0.3, 0.24, workers=4)
    assert tuner.workers == 3 and "可用内存不足" in str(message) and "降至 3" in str(message)
    # Allow queued work and memory counters to settle between ordinary steps.
    for _ in range(ne._MEMORY_STEP_COOLDOWN_RANGES - 1):
        assert tuner.observe(12, 0.3, 0.24, workers=3) is None
    assert tuner.workers == 3
    message = tuner.observe(12, 0.3, 0.24, workers=3)
    assert tuner.workers == 2 and "降至 2" in str(message)
    # One worker is always retained, rather than failing the whole export.
    for _ in range(4 * ne._MEMORY_STEP_COOLDOWN_RANGES):
        tuner.observe(12, 0.3, 0.24, workers=tuner.workers)
    assert tuner.workers == 1


def test_memory_retirement_counts_only_ranges_with_the_current_worker_count() -> None:
    tuner = ne.ExportWorkerTuner(4, 4, fixed=True, warmup_s=0, free_memory=lambda: 256 * 1024 ** 2)
    tuner.observe(12, 0.3, 0.24, workers=4)
    tuner.observe(12, 0.3, 0.24, workers=4)
    assert tuner.workers == 3
    for _ in range(ne._MEMORY_STEP_COOLDOWN_RANGES + 4):
        # Ranges still running with 4 workers are not fresh readings.
        assert tuner.observe(12, 0.3, 0.24, workers=4) is None
    assert tuner.workers == 3


def test_a_passing_memory_dip_does_not_retire_workers() -> None:
    readings = iter([256 * 1024 ** 2, 8 * 1024 ** 3] * 6)
    tuner = ne.ExportWorkerTuner(4, 4, fixed=True, warmup_s=0, free_memory=lambda: next(readings))
    assert [tuner.observe(12, 0.3, 0.24, workers=4) for _ in range(12)] == [None] * 12
    assert tuner.workers == 4


def test_fixed_count_returns_after_memory_recovers() -> None:
    free = [256 * 1024 ** 2]
    tuner = ne.ExportWorkerTuner(4, 4, fixed=True, warmup_s=0, free_memory=lambda: free[0])
    tuner.observe(12, 0.3, 0.24, workers=4)
    tuner.observe(12, 0.3, 0.24, workers=4)
    assert tuner.workers == 3
    free[0] = 1024 ** 3  # above the shrink threshold, below the recovery level
    for _ in range(3 * ne._MEMORY_STEP_COOLDOWN_RANGES):
        assert tuner.observe(12, 0.3, 0.24, workers=tuner.workers) is None
    assert tuner.workers == 3
    free[0] = 8 * 1024 ** 3
    messages = [tuner.observe(12, 0.3, 0.24, workers=tuner.workers)
                for _ in range(3 * ne._MEMORY_STEP_COOLDOWN_RANGES)]
    recovered = [str(message) for message in messages if message is not None]
    assert tuner.workers == 4 and recovered == [recovered[0]] and "回到 4" in recovered[0]


def test_budgeted_saved_count_climbs_back_to_the_saved_value() -> None:
    tuner = ne.ExportWorkerTuner(2, 5, fixed=True, warmup_s=0, free_memory=lambda: 16 * 1024 ** 3)
    assert tuner.workers == 2
    for _ in range(4 * ne._MEMORY_STEP_COOLDOWN_RANGES):
        tuner.observe(12, 0.3, 0.24, workers=tuner.workers)
    assert tuner.workers == 5
    assert all(tuner.observe(12, 0.3, 0.24, workers=5) is None for _ in range(20)) and tuner.workers == 5


def test_raster_growth_uses_host_memory_only_and_low_memory_still_retires() -> None:
    free = [int(1.1 * 1024 ** 3)]  # would hold back GPU growth
    tuner = ne.ExportWorkerTuner(4, 10, warmup_s=0, free_memory=lambda: free[0],
                                 cost=ne._SessionCost(128 * ne._MIB, 0))
    _feed(tuner, 40, ranges=1)
    [message] = _feed(tuner, 40)
    assert tuner.workers == 6 and "增至 6" in str(message)
    free[0] = 256 * 1024 ** 2
    messages = [tuner.observe(12, 0.3, 0.24, workers=6) for _ in range(2)]
    assert tuner.workers == 5 and "降至 5" in str(messages[-1])


def test_saved_budget_accounts_for_the_target() -> None:
    gib = 1024 ** 3
    assert ne.budget_saved_workers(10, "gpu", lambda: int(3.5 * gib)) == 3
    assert ne.budget_saved_workers(10, "gpu", lambda: int(0.5 * gib)) == 1
    assert ne.budget_saved_workers(3, "gpu", lambda: 64 * gib) == 3
    assert ne.budget_saved_workers(10, "gpu", lambda: None) == 10
    assert ne.budget_saved_workers(10, "raster", lambda: int(1.1 * gib)) == 4


def test_worker_tuner_leaves_adequate_memory_and_explicit_benchmarks_unchanged() -> None:
    tuner = ne.ExportWorkerTuner(3, 3, fixed=True, warmup_s=0,
                                 free_memory=lambda: 8 * 1024 ** 3)
    assert _feed(tuner, 40, ranges=6) == [] and tuner.workers == 3


def test_iter_native_rgba_frames_at_times_uses_explicit_timestamps(monkeypatch) -> None:
    _FakeNativeRendererProcess.instances.clear()
    monkeypatch.setattr(ne, "SharedFrameRingReader", _FakeRingReader)

    frames = list(
        ne.iter_native_rgba_frames_at_times(
            _track(),
            Style(),
            [167, 500, 833],
            width=1,
            height=1,
            fps=60,
            threads=2,
            chunk_frames=3,
            process_factory=_FakeNativeRendererProcess,
        )
    )

    assert frames == [
        (167, bytes([0, 0, 0, 255])),
        (500, bytes([1, 1, 1, 255])),
        (833, bytes([2, 2, 2, 255])),
    ]
    process = _FakeNativeRendererProcess.instances[-1]
    assert process.ranges[0]["timestamps"] == [167, 500, 833]


def test_posix_ring_is_released_only_when_range_done_reaches_the_consumer(monkeypatch):
    """A slow writer must not lose the queued range's ring before attaching.

    Waiting for the next range's ``range_queued`` reads the queued range to
    its end; releasing on that read unlinked the ring on Linux/macOS before
    the consumer attached to it by name.
    """
    from collections import deque

    from krok_helper.subtitle_render.native import skia_backend, skia_ipc, skia_process
    from krok_helper.subtitle_render.native.skia_ipc import OwnedPosixRings

    key = "posix:/ks-" + "0" * 24
    monkeypatch.setattr(skia_ipc, "posix_ring_name", lambda value: value[6:] if value == key else None)
    script = deque([
        {"ok": True, "event": "range_started", "generation": 2, "shm_key": key},
        {"ok": True, "event": "frame_ready", "generation": 2, "shm_key": key, "frame_index": 0},
        {"ok": True, "event": "range_done", "generation": 2, "shm_key": key},
        {"ok": True, "event": "range_queued", "generation": 3, "shm_key": "posix:other"},
        {"ok": True, "event": "ring_released", "shm_key": key, "released": True},
    ])
    monkeypatch.setattr(skia_process.SkiaSidecarProcess, "_read_response_or_none",
                        lambda self, **_: script.popleft(), raising=False)

    class Running:
        def poll(self):
            return None

    process = object.__new__(skia_backend.SkiaRendererProcess)
    process._process = Running()
    process._event_backlog = deque()
    process.response_timeout_s = 1.0
    process._posix_rings = OwnedPosixRings()
    sent = []
    process._send = sent.append

    assert process._read_until_event("range_queued")["generation"] == 3
    assert sent == []  # range_done is only backlogged, not handed out yet
    assert [process.read_event()["event"] for _ in range(2)] == ["range_started", "frame_ready"]
    assert sent == []
    assert process.read_event()["event"] == "range_done"
    assert sent == [{"cmd": "release_frame_ring", "shm_key": key}]
    assert process._posix_rings._releasing == {key}


@pytest.mark.parametrize("threads", [None, 16])
@pytest.mark.parametrize("ram,video", [(1, 12), (32, 1), (None, 1), (1, None)])
def test_gpu_first_ranges_check_both_memory_limits(monkeypatch, threads, ram, video):
    class Process(_FakeNativeRendererProcess):
        skia_info = {"execution_target": "gpu", "adapter_name": "selected GPU"}

    closed = []

    def reader(name, resources):
        assert name == "selected GPU"
        resources.callback(closed.append, True)
        return lambda: video and video * 1024 ** 3

    monkeypatch.setattr(ne, "SharedFrameRingReader", _FakeRingReader)
    monkeypatch.setattr(ne, "video_memory_reader", reader)
    monkeypatch.setattr(ne, "available_memory_bytes", lambda: ram and ram * 1024 ** 3)
    list(ne.iter_native_rgba_frames_at_times(
        _track(), Style(), [0, 17, 34, 51], width=1, height=1, fps=60,
        threads=threads, chunk_frames=2, process_factory=Process,
    ))
    assert [r["threads"] for r in Process.instances[-1].ranges] == [1, 1]
    assert closed == [True]


@pytest.mark.parametrize("fixed,threshold", [(False, 2.5), (True, 2.75)])
def test_owner_to_two_workers_needs_two_sessions(fixed, threshold):
    free = int(threshold * 1024 ** 3) - 1
    tuner = ne.ExportWorkerTuner(1, 2, fixed=fixed, warmup_s=0, free_memory=lambda: free)
    _feed(tuner, 40, ranges=9)
    assert tuner.workers == 1
    free += 1
    _feed(tuner, 40, ranges=4)
    assert tuner.workers == 2


def test_windows_video_memory_tracks_selected_device_and_releases_query(monkeypatch):
    from contextlib import ExitStack
    from krok_helper.subtitle_render.engine.export import video_memory as vm

    gib = 1024 ** 3
    adapters = [("amd", "other", 8 * gib, "first"), ("nvidia", "chosen", 4 * gib, "second")]
    monkeypatch.setattr(vm, "_dxgi_adapters", lambda: adapters)
    closed = []

    class Counters:
        used = 3 * gib
        stale = {"stale"}

        def __init__(self):
            self.luids = {}

        def PdhOpenQueryW(self, _source, _user, query):
            query._obj.value = len(self.luids) + 1
            return 0

        def PdhCloseQuery(self, query):
            closed.append(self.luids[query.value])

        def PdhAddEnglishCounterW(self, query, path, _user, counter):
            self.luids[query.value] = path.split("(")[1].split("_phys_0")[0]
            counter._obj.value = query.value
            return 0

        def PdhCollectQueryData(self, query):
            return 0x800007D5 if self.luids[query.value] in self.stale else 0  # PDH_NO_DATA

        def PdhGetFormattedCounterValue(self, counter, fmt, kind, result):
            if self.luids[counter.value] in self.stale:
                return 0xC0000BC6
            result._obj.bytes = self.used
            return 0

    counters = Counters()
    monkeypatch.setattr(vm.ctypes, "WinDLL", lambda name: counters, raising=False)
    with ExitStack() as stack:
        assert vm._windows_reader("unknown", stack) is None
        read = vm._windows_reader("Chosen", stack)
        assert read() == gib
        counters.used = 5 * gib
        assert read() == 0
        assert closed == []
    assert closed == ["second"]

    # Hybrid laptops list the selected GPU again under LUIDs without data.
    closed.clear()
    counters.used = 3 * gib
    adapters[1:1] = [("nvidia", "chosen", 4 * gib, "stale")]
    adapters.append(("nvidia", "chosen", 4 * gib, "stale"))
    with ExitStack() as stack:
        read = vm._windows_reader("chosen", stack)
        assert read() == gib
        assert sorted(closed) == ["stale", "stale"]
    assert sorted(closed) == ["second", "stale", "stale"]

    # Two live devices with one name cannot be told apart.
    closed.clear()
    adapters.append(("nvidia", "chosen", 4 * gib, "third"))
    with ExitStack() as stack:
        assert vm._windows_reader("chosen", stack) is None
    assert sorted(closed) == ["second", "stale", "stale", "third"]

    # Small shared carve-outs keep the system RAM guard.
    closed.clear()
    adapters[:] = [("amd", "igpu", gib // 2, "carve")]
    with ExitStack() as stack:
        assert vm._windows_reader("igpu", stack) is None
    assert closed == []


def test_windows_nvidia_video_memory_uses_nvml_instead_of_pdh(monkeypatch):
    # NVML reads device-wide usage without a PDH query or DXGI name lookup.
    from contextlib import ExitStack
    from krok_helper.subtitle_render.engine.export import video_memory as vm

    gib = 1024 ** 3
    loaded, pdh_used, shut = [], [], []

    class Nvml:
        free = 6 * gib

        def nvmlInit_v2(self):
            return 0

        def nvmlShutdown(self):
            shut.append(True)

        def nvmlDeviceGetCount_v2(self, count):
            count._obj.value = 2
            return 0

        def nvmlDeviceGetHandleByIndex_v2(self, index, handle):
            handle._obj.value = index + 1
            return 0

        def nvmlDeviceGetName(self, handle, name, size):
            name.value = b"NVIDIA Laptop GPU" if handle.value == 2 else b"NVIDIA Other"
            return 0

        def nvmlDeviceGetMemoryInfo(self, handle, memory):
            assert handle.value == 2
            memory._obj.free = self.free
            return 0

    def load(path):
        loaded.append(path)
        return Nvml()

    monkeypatch.setattr(vm.sys, "platform", "win32")
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setattr(vm.ctypes, "CDLL", load)
    monkeypatch.setattr(vm, "_windows_reader", lambda *_: pdh_used.append(True))
    with ExitStack() as stack:
        read = vm.video_memory_reader("NVIDIA laptop GPU", stack)
        assert read() == 6 * gib
        assert shut == []
    assert shut == [True] and pdh_used == []
    assert loaded == [os.path.join(r"C:\Windows", "System32", "nvml.dll")]

    # A driver without NVML still gets the PDH counter.
    def missing(path):
        raise OSError("not found")

    monkeypatch.setattr(vm.ctypes, "CDLL", missing)
    with ExitStack() as stack:
        vm.video_memory_reader("NVIDIA laptop GPU", stack)
    assert pdh_used == [True]


@pytest.mark.parametrize("ram,video,expected", [(16, 6, 4), (16, 2, 2), (1, 12, 1), (16, None, 2)])
def test_auto_start_uses_dedicated_headroom(monkeypatch, ram, video, expected):
    class Process(_FakeNativeRendererProcess):
        skia_info = {"execution_target": "gpu", "adapter_name": "selected GPU"}

    monkeypatch.delenv("KROK_SUBTITLE_NATIVE_EXPORT_THREADS", raising=False)
    monkeypatch.setattr(ne, "SharedFrameRingReader", _FakeRingReader)
    monkeypatch.setattr(ne, "video_memory_reader", lambda *_: lambda: video and video * 1024 ** 3)
    monkeypatch.setattr(ne, "available_memory_bytes", lambda: ram * 1024 ** 3)
    list(ne.iter_native_rgba_frames_at_times(
        _track(), Style(), list(range(12)), width=1, height=1, fps=60, process_factory=Process,
    ))
    assert Process.instances[-1].ranges[0]["threads"] == expected


def test_dedicated_budget_charges_each_heap_only_for_its_share():
    gib = 1024 ** 3
    assert ne.budget_saved_workers(8, "gpu", lambda: 5 * gib, video=5 * gib) == 8
    assert ne.budget_saved_workers(8, "gpu", lambda: 5 * gib) == 4
    assert ne.budget_saved_workers(8, "gpu", lambda: 5 * gib, video=2 * gib) == 2


def test_video_pressure_retires_workers_while_one_gib_ram_alone_does_not():
    mib = 1024 ** 2
    video = 4096
    tuner = ne.ExportWorkerTuner(4, 4, fixed=True, free_memory=lambda: 1024 * mib,
                                 free_video=lambda: video * mib)
    _feed(tuner, 60, ranges=12)
    assert tuner.workers == 4
    video = 640
    _feed(tuner, 60, ranges=2)
    assert tuner.workers == 3
    video = 4096
    _feed(tuner, 60, ranges=12)
    assert tuner.workers == 3  # retain the extra recovery margin


@pytest.mark.parametrize("video", [True, False])
def test_emergency_bypasses_cooldown_and_a_stale_queued_count(video):
    free = 450 * ne._MIB
    tuner = ne.ExportWorkerTuner(4, 4, fixed=True, free_memory=lambda: 8 * 1024**3 if video else free,
                                 free_video=lambda: free if video else None)
    _feed(tuner, 60, ranges=2)
    assert tuner.workers == 3 and tuner.memory_pressure
    free = 80 * ne._MIB
    message = tuner.observe(10, .1, .1, workers=4)
    assert tuner.workers == 1 and tuner.emergency
    assert ("可用显存不足" if video else "系统可用内存不足") in message
    free = 8 * 1024**3
    tuner.observe(12, .9, .8)
    assert tuner.workers == 1 and tuner.memory_pressure
    tuner.observe(12, .1, .08)
    assert tuner.workers == 1 and not tuner.memory_pressure  # restore the rings first
    _feed(tuner, 60, ranges=1)
    assert tuner.workers == 2 and not tuner.memory_pressure


@pytest.mark.parametrize("fixed", [False, True])
@pytest.mark.parametrize("counter", ["ram", "video"])
def test_missing_counter_holds_recovery_until_a_budget_is_available(fixed, counter):
    free = dict(ram=16 * 1024**3, video=8 * 1024**3)
    tuner = ne.ExportWorkerTuner(4, 4, fixed=fixed, warmup_s=0,
                                 free_memory=lambda: free["ram"], free_video=lambda: free["video"])
    free[counter] = 100 * ne._MIB
    _feed(tuner, 60, ranges=1)
    assert tuner.workers == 1 and tuner.memory_pressure
    free[counter] = None
    _feed(tuner, 60, ranges=10)
    assert tuner.workers == 1 and tuner.memory_pressure
    _feed(tuner, 60, ranges=50)
    if counter == "video":
        assert tuner.workers == 4 and not tuner.memory_pressure
    else:
        assert tuner.workers == 1 and tuner.memory_pressure
    free[counter] = 8 * 1024**3
    _feed(tuner, 60, ranges=30)
    assert tuner.workers == 4 and not tuner.memory_pressure


def test_queued_pool_failure_does_not_lower_recovery_target():
    free = 100 * ne._MIB
    tuner = ne.ExportWorkerTuner(4, 4, fixed=True, free_memory=lambda: free)
    tuner.observe(12, .2, .1, workers=4)
    assert tuner.workers == 1
    assert tuner.limit(2, requested=4) is None
    assert tuner.workers == 1 and tuner.cap == 4
    free = 16 * 1024**3
    _feed(tuner, 60, ranges=60)
    assert tuner.workers == 4


@pytest.mark.parametrize("fixed", [True, False])
def test_pool_rebuild_is_retried_once_with_headroom(fixed):
    free = 800 * ne._MIB
    tuner = ne.ExportWorkerTuner(4, 4, fixed=fixed, warmup_s=0, free_memory=lambda: free)
    assert tuner.limit(1, requested=4)
    assert tuner.limit(1, requested=4) is None
    _feed(tuner, 60, ranges=30)
    assert tuner.workers == 1
    free = 12 * 1024**3
    _feed(tuner, 60, ranges=30)
    assert tuner.workers == 4
    tuner.limit(1, requested=4)
    _feed(tuner, 60, ranges=60)
    assert tuner.workers == tuner.cap == 1


def test_video_outage_charges_both_session_costs_to_ram():
    ram = 2 << 30
    tuner = ne.ExportWorkerTuner(1, 2, fixed=True, initial_memory=(ram, 4 << 30),
                                 free_memory=lambda: ram, free_video=lambda: None)
    tuner.observe(12, 5, 4)
    assert tuner.workers == 1  # one missing sample, even after a slow range
    _feed(tuner, 60, ranges=30)
    assert tuner.workers == 1  # enough for two host sessions, not their textures
    ram = 4 << 30
    _feed(tuner, 60, ranges=1)
    assert tuner.workers == 2


def test_counter_outage_still_allows_throughput_shrink():
    tuner = ne.ExportWorkerTuner(4, 4, warmup_s=0, initial_memory=(8 << 30, 4 << 30),
                                 free_memory=lambda: 8 << 30, free_video=lambda: None)
    _feed(tuner, 60, ranges=40, wait_share=0.01)
    assert tuner.workers == 1


def test_pressure_drains_queued_batch_and_reduces_ring_without_losing_frames(monkeypatch):
    class Process(_FakeNativeRendererProcess):
        skia_info = {"execution_target": "gpu"}

    readings = iter([12 * 1024**3, 80 * ne._MIB])
    monkeypatch.setattr(ne, "available_memory_bytes", lambda: next(readings, 80 * ne._MIB))
    monkeypatch.setattr(ne, "SharedFrameRingReader", _FakeRingReader)
    frames = list(ne.iter_native_rgba_frames_at_times(
        _track(), Style(), list(range(13)), width=1, height=1, fps=60,
        threads=4, chunk_frames=4, process_factory=Process,
    ))
    assert [time for time, _ in frames] == list(range(13))
    ranges = Process.instances[-1].ranges
    assert [r["threads"] for r in ranges[:2]] == [4, 4]
    assert len(ranges) == 7
    assert all(r["memory_pressure"] and r["threads"] == r["queue_depth"] == r["ring_slots"] == 1
               for r in ranges[2:])


def test_restore_requires_sustained_headroom_for_both_rings():
    mib = ne._MIB
    ram = 900 * mib
    tuner = ne.ExportWorkerTuner(1, 4, fixed=True, free_memory=lambda: ram,
                                 initial_memory=(ram, None), rings=440 * mib)
    _feed(tuner, 60, ranges=20)
    assert tuner.memory_pressure
    ram = 8192 * mib
    _feed(tuner, 100, ranges=20, frames=1)
    assert tuner.memory_pressure and tuner.workers == 1
    _feed(tuner, 60, ranges=6)
    assert not tuner.memory_pressure and tuner.workers == 2


def test_scene_cost_constrains_growth_without_charging_unrelated_startup_allocations():
    gib = 1024**3
    def cost(width, height, fmt, tracks):
        slot = ne._shared_frame_slot_bytes(width, height, fmt)
        return ne._SessionCost.for_scene(width, height, slot, Style(), tracks)
    hd = cost(1920, 1080, "rgba8888", 0)
    uhd = cost(3840, 2160, "rgba8888", 0)
    assert hd.device < uhd.device < cost(3840, 2160, "rgba8888", 2).device
    assert uhd.host > cost(3840, 2160, "yuva420p", 0).host
    assert ne.budget_saved_workers(4, "gpu", lambda: 8 * gib, 3 * gib, cost=hd) == 4
    assert ne.budget_saved_workers(4, "gpu", lambda: 8 * gib, 3 * gib, cost=uhd) == 3
    tuner = ne.ExportWorkerTuner(2, 4, warmup_s=0, free_memory=lambda: 8 * gib,
                                 free_video=lambda: 2 * gib, initial_memory=(9 * gib, 5 * gib))
    _feed(tuner, 60, ranges=8)
    assert tuner.workers == 4  # 1.25 GiB above the floor fits two more sessions
