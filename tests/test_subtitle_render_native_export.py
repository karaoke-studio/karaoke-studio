from __future__ import annotations

from dataclasses import dataclass

import pytest

from krok_helper.errors import ExportCancelled
from krok_helper.subtitle_render.engine.export import native_export as ne
from krok_helper.subtitle_render.domain.models import Style, TimingChar, TimingLine, TimingTrack


def _track() -> TimingTrack:
    return TimingTrack(lines=[TimingLine(chars=[TimingChar("a", 0)], end_ms=1000)])


def test_native_export_chunk_frames_respects_memory_target() -> None:
    assert ne.native_export_chunk_frames(width=100, height=100, total_frames=100, target_bytes=80_000) == 2
    assert ne.native_export_chunk_frames(width=100, height=100, total_frames=1, target_bytes=1) == 1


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

    def start_render_range(self, timestamps, *, generation, threads, shm_key=None, ring_slots=3):
        index = len(self.ranges)
        self.ranges.append(
            {
                "timestamps": list(timestamps),
                "generation": generation,
                "threads": threads,
                "shm_key": shm_key,
                "ring_slots": ring_slots,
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
        return {"ok": True, "event": "range_started"}

    def read_event(self):
        return self.events.pop(0)

    def send_cancel_generation(self, generation):
        self.cancels.append(int(generation))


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
def test_skia_export_reuses_mapping_and_detaches_before_shutdown(monkeypatch, interrupt):
    lifecycle = []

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
        assert lifecycle == ['open', 'close', 'open', 'close', 'shutdown']
        first, second = Process.instances[-1].ranges
        assert first['shm_key'] == second['shm_key']
        assert first['generation'] != second['generation']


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
