"""NVENC trial encode: classification, on-disk cache and its effect on exports."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from types import SimpleNamespace

import pytest

from krok_helper.subtitle_render.engine import renderer
from krok_helper.subtitle_render.engine.export import encoder_probe as probe
from krok_helper.subtitle_render.engine.export import encoder_select as enc

# What FFmpeg prints when it was built against a newer NVENC API than the driver offers.
DRIVER_TOO_OLD = (
    "[h264_nvenc @ 000001] Driver does not support the required nvenc API version. Required: 13.1 Found: 13.0\n"
    "[h264_nvenc @ 000001] The minimum required Nvidia driver for nvenc is 610.0 or newer\n"
    "[vost#0:0/h264_nvenc @ 000002] Error while opening encoder - maybe incorrect parameters such as bit_rate\n"
)


@pytest.fixture
def ffmpeg(tmp_path, monkeypatch):
    """A stand-in FFmpeg binary whose trial encodes are counted, never run."""
    binary = tmp_path / "ffmpeg.exe"
    binary.write_bytes(b"ffmpeg")
    monkeypatch.setattr(probe, "PROBES_ENABLED", True)
    monkeypatch.setattr(probe, "nvidia_driver_version", lambda: "581.80")
    runs: list[list[str]] = []
    outcome = {"output": "", "code": 0}

    def fake_run(command, **_kwargs):
        runs.append(command)
        return SimpleNamespace(stdout=outcome["output"], returncode=outcome["code"])

    monkeypatch.setattr(probe.subprocess, "run", fake_run)
    return SimpleNamespace(path=str(binary), runs=runs, outcome=outcome)


@pytest.mark.parametrize("windows,nvidia", [
    ("32.0.15.8180", "581.80"),
    ("31.0.15.3623", "536.23"),
    ("27.21.14.5671", "456.71"),
    ("bogus", None),
])
def test_windows_driver_version_converts_to_nvidia_numbering(windows, nvidia):
    assert probe.windows_to_nvidia_version(windows) == nvidia


def test_driver_too_old_reports_required_and_api_versions():
    result = probe.classify_output(DRIVER_TOO_OLD, 1)
    assert result.status == probe.STATUS_DRIVER_TOO_OLD
    assert (result.required_driver, result.required_api, result.found_api) == ("610.0", "13.1", "13.0")
    assert result.definitely_unusable


@pytest.mark.parametrize("output,status", [
    ("[h264_nvenc @ 0] Cannot load nvcuda.dll\n", probe.STATUS_NO_DEVICE),
    ("[hevc_nvenc @ 0] No capable devices found\n", probe.STATUS_NO_DEVICE),
    ("[hevc_nvenc @ 0] Codec not supported\n", probe.STATUS_CODEC_UNSUPPORTED),
    ("", probe.STATUS_OK),
    # Busy encoder sessions may pass next time: not a definite answer.
    ("[h264_nvenc @ 0] OpenEncodeSessionEx failed: out of memory (10)\n", probe.STATUS_FAILED),
])
def test_trial_encode_outcomes_are_classified(output, status):
    result = probe.classify_output(output, 0 if status == probe.STATUS_OK else 1)
    assert result.status == status
    assert result.definitely_unusable == (status not in (probe.STATUS_OK, probe.STATUS_FAILED))


def test_definite_result_is_cached_on_disk_until_the_driver_changes(ffmpeg, monkeypatch):
    ffmpeg.outcome.update(output=DRIVER_TOO_OLD, code=1)
    first = probe.probe_nvenc(ffmpeg.path, "h264")
    assert first.status == probe.STATUS_DRIVER_TOO_OLD
    assert first.driver_version == "581.80"
    assert "h264_nvenc" in ffmpeg.runs[0]

    # A new run of the app reads the stored answer without running FFmpeg.
    probe.clear_memory_cache()
    assert probe.probe_nvenc(ffmpeg.path, "h264") == first
    assert len(ffmpeg.runs) == 1

    # A driver update asks FFmpeg again.
    monkeypatch.setattr(probe, "nvidia_driver_version", lambda: "610.10")
    ffmpeg.outcome.update(output="", code=0)
    assert probe.probe_nvenc(ffmpeg.path, "h264").usable
    assert len(ffmpeg.runs) == 2


def test_uncertain_failure_is_not_stored(ffmpeg):
    ffmpeg.outcome.update(output="OpenEncodeSessionEx failed: out of memory (10)", code=1)
    assert probe.probe_nvenc(ffmpeg.path, "h264").status == probe.STATUS_FAILED
    probe.clear_memory_cache()
    assert probe.cached_nvenc_probe(ffmpeg.path, "h264") is None


def test_timeout_counts_as_uncertain(ffmpeg, monkeypatch):
    def hang(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))

    monkeypatch.setattr(probe.subprocess, "run", hang)
    assert probe.probe_nvenc(ffmpeg.path, "h264").status == probe.STATUS_FAILED


def test_disabled_probes_never_run_ffmpeg(ffmpeg, monkeypatch):
    monkeypatch.setattr(probe, "PROBES_ENABLED", False)
    assert probe.probe_nvenc(ffmpeg.path, "h264") is None
    assert ffmpeg.runs == []


def test_problem_text_names_both_driver_versions():
    result = replace(probe.classify_output(DRIVER_TOO_OLD, 1), driver_version="581.80")
    template, fields = probe.nvenc_problem(result, "h264")
    assert template == probe.NVENC_DRIVER_TOO_OLD
    assert fields == {"required": "610.0", "current": "581.80"}
    assert probe.nvenc_problem(probe.NvencProbe(probe.STATUS_OK), "h264") is None
    assert probe.nvenc_problem(probe.NvencProbe(probe.STATUS_FAILED), "h264") is None


def test_auto_skips_nvenc_that_cannot_run(ffmpeg, monkeypatch):
    monkeypatch.setattr(enc, "_available_encoders", lambda _path: frozenset({"h264_nvenc", "h264_qsv"}))
    assert enc.resolve_encoder_mode(ffmpeg.path, "auto") == enc.ENCODER_NVENC

    ffmpeg.outcome.update(output=DRIVER_TOO_OLD, code=1)
    probe.probe_nvenc(ffmpeg.path, "h264")
    assert enc.resolve_encoder_mode(ffmpeg.path, "auto") == enc.ENCODER_QSV
    # An explicit choice stays as chosen; the export decides what to do with it.
    assert enc.resolve_encoder_mode(ffmpeg.path, "nvenc") == enc.ENCODER_NVENC


def _job(**changes):
    return SimpleNamespace(**{"output_format": "mp4", "encoder_mode": "nvenc", "codec": "h264", **changes})


def test_export_with_unusable_nvenc_switches_to_cpu_up_front(ffmpeg, monkeypatch):
    monkeypatch.setattr(renderer, "nvenc_listed", lambda *_args: True)
    monkeypatch.setattr(renderer, "replace", lambda job, **changes: SimpleNamespace(**{**vars(job), **changes}))
    ffmpeg.outcome.update(output=DRIVER_TOO_OLD, code=1)
    logs: list[str] = []

    job = renderer._preflight_nvenc(_job(), ffmpeg.path, logs.append)

    assert job.encoder_mode == "cpu"
    assert "610.0" in logs[0] and "581.80" in logs[0]
    assert logs[1] == "已改用 CPU 编码导出。"


def test_export_with_auto_and_no_nvidia_gpu_stays_quiet(ffmpeg, monkeypatch):
    monkeypatch.setattr(renderer, "nvenc_listed", lambda *_args: True)
    ffmpeg.outcome.update(output="Cannot load nvcuda.dll", code=1)
    logs: list[str] = []
    job = _job(encoder_mode="auto")

    assert renderer._preflight_nvenc(job, ffmpeg.path, logs.append) is job
    assert logs == []


def test_export_without_nvenc_in_ffmpeg_runs_no_trial(ffmpeg, monkeypatch):
    monkeypatch.setattr(renderer, "nvenc_listed", lambda *_args: False)
    job = _job()
    assert renderer._preflight_nvenc(job, ffmpeg.path, lambda _message: None) is job
    assert ffmpeg.runs == []
