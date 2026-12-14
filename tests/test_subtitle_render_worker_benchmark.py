from __future__ import annotations

from pathlib import Path
from dataclasses import replace

import pytest

from krok_helper.errors import ExportCancelled
from krok_helper.subtitle_render.domain.models import Style, TimingChar, TimingLine, TimingTrack
from krok_helper.subtitle_render.engine.export import worker_benchmark as bench
from krok_helper.subtitle_render.engine.export.render_job import RenderJob


def _job(tmp_path: Path) -> RenderJob:
    track = TimingTrack(lines=[
        TimingLine(chars=[TimingChar("a", 1000)], end_ms=2000),
        TimingLine(chars=[TimingChar("b", 7000)], end_ms=8000),
        TimingLine(chars=[TimingChar("c", 12000)], end_ms=13000),
    ])
    return RenderJob(track=track, style=Style(), background_video_path=tmp_path / "background.mp4",
                     output_path=tmp_path / "output.mp4", duration_ms=20000, width=320, height=180, fps=30)


def test_sample_range_uses_a_lyric_active_clip(tmp_path):
    assert bench.sample_range(_job(tmp_path)) == (3667, 13667)


def test_profile_is_local_to_device_encoder_and_binary(tmp_path, monkeypatch):
    binary = tmp_path / "sidecar.exe"
    binary.write_bytes(b"sidecar")
    monkeypatch.setattr(bench, "_profile_path", lambda: tmp_path / "workers.json")
    info = {"execution_target": "gpu", "api": "vulkan", "adapter_name": "GPU", "driver": "1"}
    context = ("nvenc", "h264", 0, 1920, 1080, 60)
    assert bench.load_workers(info, binary, context) is None
    bench.save_workers(info, binary, context, 8)
    assert bench.load_workers(info, binary, context) == 8
    assert bench.load_workers({**info, "driver": "2"}, binary, context) is None
    assert bench.load_workers(info, binary, ("cpu", *context[1:])) is None
    binary.write_bytes(b"new sidecar")
    assert bench.load_workers(info, binary, context) is None


class _FakeRenderer:
    skia_info = {"execution_target": "gpu", "api": "vulkan", "adapter_name": "GPU", "driver": "1"}

    def __init__(self, *_args, **_kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def configure(self, *_args, **_kwargs):
        pass


def test_benchmark_uses_same_clip_and_saves_only_completed_winner(tmp_path, monkeypatch):
    binary = tmp_path / "sidecar.exe"
    binary.write_bytes(b"sidecar")
    monkeypatch.setattr(bench, "resolve_skia_renderer_path", lambda: binary)
    monkeypatch.setattr(bench, "SkiaRendererProcess", _FakeRenderer)
    monkeypatch.setattr(bench, "CANDIDATES", (1, 2, 3))
    monkeypatch.setattr(bench, "_profile_path", lambda: tmp_path / "workers.json")
    clock = [0.0]
    calls = []
    monkeypatch.setattr(bench.time, "perf_counter", lambda: clock[0])

    def render(job, **_kwargs):
        calls.append(job)
        clock[0] += {1: 10.0, 2: 6.0, 3: 7.0}[job.render_workers]
        job.output_path.write_bytes(b"video")

    job = _job(tmp_path)
    winner, scores = bench.benchmark_export_workers(job, render=render)
    assert winner == 2
    assert scores == {1: 10.0, 2: 6.0, 3: 7.0}
    assert len(calls) == 6
    assert {(call.export_start_ms, call.export_end_ms) for call in calls} == {(3667, 13667)}
    assert all(call.include_audio is False and call.output_path != job.output_path for call in calls)
    assert bench.load_workers(_FakeRenderer.skia_info, binary, bench.profile_context(job)) == 2

    with pytest.raises(ExportCancelled):
        bench.benchmark_export_workers(job, render=render, should_cancel=lambda: True)
    assert bench.load_workers(_FakeRenderer.skia_info, binary, bench.profile_context(job)) == 2


@pytest.mark.parametrize("reason", ["memory", "video", "sidecar", "repeat"])
def test_trial_that_lost_workers_scores_nothing(tmp_path, monkeypatch, reason):
    from krok_helper.messages import SourceMessage

    binary = tmp_path / "sidecar.exe"
    binary.write_bytes(b"sidecar")
    monkeypatch.setattr(bench, "resolve_skia_renderer_path", lambda: binary)
    monkeypatch.setattr(bench, "SkiaRendererProcess", _FakeRenderer)
    monkeypatch.setattr(bench, "CANDIDATES", (1, 2, 3))
    monkeypatch.setattr(bench, "_profile_path", lambda: tmp_path / "workers.json")
    clock = [0.0]
    monkeypatch.setattr(bench.time, "perf_counter", lambda: clock[0])

    attempts = []

    def render(job, *, logger, **_kwargs):
        clock[0] += {1: 10.0, 2: 8.0, 3: 4.0}[job.render_workers]
        attempts.append(job.render_workers)
        if job.render_workers == 3 and (reason == "sidecar" or attempts.count(3) == 2):
            logger(SourceMessage("Skia 导出并行渲染：只能启用 {count} 个工作线程（请求 {requested} 个），已按实际数量继续",
                                 count=2, requested=3))
        elif job.render_workers == 3 and reason in ("memory", "video"):
            # Fast only because it ended up running with fewer workers.
            logger(SourceMessage("Skia 导出并行渲染：可用显存不足（剩余 {free} GB），工作线程降至 {count} 个"
                                 if reason == "video" else
                                 "Skia 导出并行渲染：系统可用内存不足（剩余 {free} GB），工作线程降至 {count} 个",
                                 free="1.0", count=2))
        job.output_path.write_bytes(b"video")

    winner, scores = bench.benchmark_export_workers(_job(tmp_path), render=render)
    assert winner == 2 and set(scores) == {1, 2}


@pytest.mark.parametrize("rgb,limit", [(True, 7), (False, 12)])
def test_4k_benchmark_never_scores_more_workers_than_retained_slots(tmp_path, monkeypatch, rgb, limit):
    monkeypatch.delenv("KROK_SUBTITLE_NATIVE_EXPORT_CHUNK_BYTES", raising=False)
    monkeypatch.setattr(bench, "resolve_skia_renderer_path", lambda: tmp_path / "renderer")
    monkeypatch.setattr(bench, "SkiaRendererProcess", _FakeRenderer)
    monkeypatch.setattr(bench, "save_workers", lambda *args: None)
    job = replace(_job(tmp_path), width=3840, height=2160, rgb_composite=rgb)
    calls = []
    _, scores = bench.benchmark_export_workers(job, render=lambda job, **kw: calls.append(job.render_workers))
    assert max(calls) == limit
    assert set(scores) == set(range(1, limit + 1))


def test_unavailable_high_worker_count_does_not_discard_valid_scores(tmp_path, monkeypatch):
    binary = tmp_path / "sidecar.exe"
    binary.write_bytes(b"sidecar")
    monkeypatch.setattr(bench, "resolve_skia_renderer_path", lambda: binary)
    monkeypatch.setattr(bench, "SkiaRendererProcess", _FakeRenderer)
    monkeypatch.setattr(bench, "CANDIDATES", (1, 2, 16))
    monkeypatch.setattr(bench, "_profile_path", lambda: tmp_path / "workers.json")
    progress = []
    clock = [0.0]
    monkeypatch.setattr(bench.time, "perf_counter", lambda: clock[0])

    def render(job, **_kwargs):
        if job.render_workers == 16:
            raise RuntimeError("cannot create GPU worker")
        clock[0] += {1: 5.0, 2: 8.0}[job.render_workers]
        job.output_path.write_bytes(b"video")

    winner, scores = bench.benchmark_export_workers(
        _job(tmp_path), render=render, on_progress=lambda *args: progress.append(args))
    assert winner == 1
    assert set(scores) == {1, 2}
    assert any(workers == 16 and seconds == 0 for _, _, workers, seconds in progress)
