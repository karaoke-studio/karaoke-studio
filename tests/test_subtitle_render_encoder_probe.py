"""Hardware-encoder trial encodes: classification, on-disk cache and their effect on exports."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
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
# Recorded on a Ryzen 9 6900HX (Radeon iGPU) + RTX 3070 Ti laptop with FFmpeg N-116756.
QSV_WITHOUT_INTEL = (
    "[h264_qsv @ 00000295956c2f00] Error creating a MFX session: -9.\n"
    "[h264_qsv @ 00000295956c2f00] The current mfx implementation is not supported, try next mfx implementation.\n"
    "[h264_qsv @ 00000295956c2f00] Error creating a MFX session: -9.\n"
    "[vost#0:0/h264_qsv @ 00000295956a71c0] Error while opening encoder - maybe incorrect parameters\n"
)
AMF_WITHOUT_AMD = (
    "[AVHWDeviceContext @ 0] DLL amfrt64.dll failed to open\n"
    "[h264_amf @ 0] Failed to create  hardware device context (AMF) : Unknown error occurred\n"
)
ALL_HARDWARE = frozenset({"h264_nvenc", "h264_qsv", "h264_amf"})


@pytest.fixture
def ffmpeg(tmp_path, monkeypatch):
    """A stand-in FFmpeg binary whose trial encodes are counted, never run."""
    binary = tmp_path / "ffmpeg.exe"
    binary.write_bytes(b"ffmpeg")
    monkeypatch.setattr(probe, "PROBES_ENABLED", True)
    adapters = [("NVIDIA", "32.0.15.8180")]
    monkeypatch.setattr(probe, "display_adapters", lambda: list(adapters))
    monkeypatch.setattr(probe, "nvidia_driver_version", lambda: "581.80")
    runs: list[list[str]] = []
    outcome = {"output": "", "code": 0}
    # Per-encoder outcomes, by encoder name, override ``outcome``.
    outcomes: dict[str, tuple[str, int]] = {}

    def fake_run(command, **_kwargs):
        runs.append(command)
        encoder = command[command.index("-c:v") + 1]
        output, code = outcomes.get(encoder, (outcome["output"], outcome["code"]))
        return SimpleNamespace(stdout=output, returncode=code)

    monkeypatch.setattr(probe.subprocess, "run", fake_run)
    return SimpleNamespace(path=str(binary), runs=runs, outcome=outcome, outcomes=outcomes, adapters=adapters)


def _encoders(runs):
    return [command[command.index("-c:v") + 1] for command in runs]


@pytest.mark.parametrize("windows,nvidia", [
    ("32.0.15.8180", "581.80"),
    ("31.0.15.3623", "536.23"),
    ("27.21.14.5671", "456.71"),
    ("bogus", None),
])
def test_windows_driver_version_converts_to_nvidia_numbering(windows, nvidia):
    assert probe.windows_to_nvidia_version(windows) == nvidia


def test_driver_too_old_reports_required_and_api_versions():
    result = probe.classify_output(probe.KIND_NVENC, DRIVER_TOO_OLD, 1)
    assert result.status == probe.STATUS_DRIVER_TOO_OLD
    assert (result.required_driver, result.required_api, result.found_api) == ("610.0", "13.1", "13.0")
    assert result.definitely_unusable


@pytest.mark.parametrize("kind,output,status", [
    (probe.KIND_NVENC, "[h264_nvenc @ 0] Cannot load nvcuda.dll\n", probe.STATUS_NO_DEVICE),
    (probe.KIND_NVENC, "[hevc_nvenc @ 0] No capable devices found\n", probe.STATUS_NO_DEVICE),
    (probe.KIND_NVENC, "[hevc_nvenc @ 0] Codec not supported\n", probe.STATUS_CODEC_UNSUPPORTED),
    (probe.KIND_NVENC, "", probe.STATUS_OK),
    # Busy encoder sessions may pass next time: not a definite answer.
    (probe.KIND_NVENC, "[h264_nvenc @ 0] OpenEncodeSessionEx failed: out of memory (10)\n", probe.STATUS_FAILED),
    (probe.KIND_QSV, QSV_WITHOUT_INTEL, probe.STATUS_NO_DEVICE),
    # Media SDK builds report the missing runtime through MFXInitEx.
    (probe.KIND_QSV, "[h264_qsv @ 0] Error initializing an internal MFX session: unsupported (-3)\n",
     probe.STATUS_NO_DEVICE),
    (probe.KIND_QSV, "[hevc_qsv @ 0] Current codec type is unsupported\n", probe.STATUS_CODEC_UNSUPPORTED),
    (probe.KIND_QSV, "[h264_qsv @ 0] Error initializing the encoder: device failed (-17)\n", probe.STATUS_FAILED),
    (probe.KIND_QSV, "", probe.STATUS_OK),
    (probe.KIND_AMF, AMF_WITHOUT_AMD, probe.STATUS_NO_DEVICE),
    (probe.KIND_AMF, "[h264_amf @ 0] CreateContext() failed with error 3\n", probe.STATUS_NO_DEVICE),
    (probe.KIND_AMF, "[hevc_amf @ 0] CreateComponent(AMFVideoEncoder_HEVC) failed with error 4\n",
     probe.STATUS_CODEC_UNSUPPORTED),
    (probe.KIND_AMF, "[h264_amf @ 0] Encoder failed to submit surface\n", probe.STATUS_FAILED),
    (probe.KIND_AMF, "", probe.STATUS_OK),
])
def test_trial_encode_outcomes_are_classified(kind, output, status):
    result = probe.classify_output(kind, output, 0 if status == probe.STATUS_OK else 1)
    assert (result.kind, result.status) == (kind, status)
    assert result.definitely_unusable == (status not in (probe.STATUS_OK, probe.STATUS_FAILED))


def test_definite_result_is_cached_on_disk_until_a_driver_changes(ffmpeg, monkeypatch):
    ffmpeg.outcome.update(output=DRIVER_TOO_OLD, code=1)
    first = probe.run_probe(ffmpeg.path, probe.KIND_NVENC, "h264")
    assert first.status == probe.STATUS_DRIVER_TOO_OLD
    assert first.driver_version == "581.80"
    assert _encoders(ffmpeg.runs) == ["h264_nvenc"]

    # A new run of the app reads the stored answer without running FFmpeg.
    probe.clear_memory_cache()
    assert probe.run_probe(ffmpeg.path, probe.KIND_NVENC, "h264") == first
    assert len(ffmpeg.runs) == 1

    # Any display driver update (here a new GPU) asks FFmpeg again.
    ffmpeg.adapters.append(("Advanced Micro Devices, Inc.", "31.0.14084.6002"))
    ffmpeg.outcome.update(output="", code=0)
    assert probe.run_probe(ffmpeg.path, probe.KIND_NVENC, "h264").usable
    assert len(ffmpeg.runs) == 2


def test_results_are_kept_apart_per_encoder(ffmpeg):
    ffmpeg.outcomes["h264_qsv"] = (QSV_WITHOUT_INTEL, 1)
    assert probe.run_probe(ffmpeg.path, probe.KIND_QSV, "h264").status == probe.STATUS_NO_DEVICE
    assert probe.run_probe(ffmpeg.path, probe.KIND_AMF, "h264").usable
    probe.clear_memory_cache()
    assert probe.cached_probe(ffmpeg.path, probe.KIND_QSV, "h264").status == probe.STATUS_NO_DEVICE
    assert probe.cached_probe(ffmpeg.path, probe.KIND_AMF, "h264").usable
    assert probe.cached_probe(ffmpeg.path, probe.KIND_NVENC, "h264") is None


def test_uncertain_failure_is_not_stored(ffmpeg):
    ffmpeg.outcome.update(output="OpenEncodeSessionEx failed: out of memory (10)", code=1)
    assert probe.run_probe(ffmpeg.path, probe.KIND_NVENC, "h264").status == probe.STATUS_FAILED
    probe.clear_memory_cache()
    assert probe.cached_probe(ffmpeg.path, probe.KIND_NVENC, "h264") is None


def test_timeout_counts_as_uncertain(ffmpeg, monkeypatch):
    def hang(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))

    monkeypatch.setattr(probe.subprocess, "run", hang)
    assert probe.run_probe(ffmpeg.path, probe.KIND_QSV, "h264").status == probe.STATUS_FAILED


def test_explicit_retry_reruns_only_a_transient_failure(ffmpeg, monkeypatch):
    monkeypatch.setattr(enc, "_available_encoders", lambda _path: frozenset({"h264_nvenc"}))
    ffmpeg.outcome.update(output="OpenEncodeSessionEx failed: out of memory (10)", code=1)
    assert enc.probe_encoder_mode(ffmpeg.path, enc.ENCODER_NVENC, run=True).status == probe.STATUS_FAILED
    assert enc.probe_encoder_mode(ffmpeg.path, enc.ENCODER_NVENC, run=True).status == probe.STATUS_FAILED
    assert len(ffmpeg.runs) == 1

    ffmpeg.outcome.update(output="", code=0)
    assert enc.probe_encoder_mode(ffmpeg.path, enc.ENCODER_NVENC, run=True).status == probe.STATUS_FAILED
    assert enc.probe_encoder_mode(ffmpeg.path, enc.ENCODER_NVENC, run=True, retry_failed=True).usable
    assert enc.probe_encoder_mode(ffmpeg.path, enc.ENCODER_NVENC, run=True, retry_failed=True).usable
    assert len(ffmpeg.runs) == 2


def test_disabled_probes_never_run_ffmpeg(ffmpeg, monkeypatch):
    monkeypatch.setattr(probe, "PROBES_ENABLED", False)
    assert probe.run_probe(ffmpeg.path, probe.KIND_NVENC, "h264") is None
    assert ffmpeg.runs == []


def test_problem_text_names_both_driver_versions():
    result = replace(probe.classify_output(probe.KIND_NVENC, DRIVER_TOO_OLD, 1), driver_version="581.80")
    template, fields = probe.encoder_problem(result, "h264")
    assert template == probe.NVENC_DRIVER_TOO_OLD
    assert fields == {"required": "610.0", "current": "581.80"}
    assert probe.encoder_problem(probe.EncoderProbe(probe.KIND_NVENC, probe.STATUS_OK), "h264") is None
    assert probe.encoder_problem(probe.EncoderProbe(probe.KIND_QSV, probe.STATUS_FAILED), "h264") is None


def test_problem_text_follows_the_encoder():
    no_amd = probe.EncoderProbe(probe.KIND_AMF, probe.STATUS_NO_DEVICE)
    assert probe.encoder_problem(no_amd) == (probe.AMF_NO_DEVICE, {})
    hevc = probe.EncoderProbe(probe.KIND_QSV, probe.STATUS_CODEC_UNSUPPORTED)
    assert probe.encoder_problem(hevc, "hevc") == (probe.QSV_CODEC_UNSUPPORTED, {"codec": "H.265 (HEVC)"})


def test_auto_skips_nvenc_that_cannot_run(ffmpeg, monkeypatch):
    monkeypatch.setattr(enc, "_available_encoders", lambda _path: frozenset({"h264_nvenc", "h264_qsv"}))
    assert enc.resolve_encoder_mode(ffmpeg.path, "auto") == enc.ENCODER_NVENC

    ffmpeg.outcome.update(output=DRIVER_TOO_OLD, code=1)
    probe.run_probe(ffmpeg.path, probe.KIND_NVENC, "h264")
    assert enc.resolve_encoder_mode(ffmpeg.path, "auto") == enc.ENCODER_QSV
    # An explicit choice stays as chosen; the export decides what to do with it.
    assert enc.resolve_encoder_mode(ffmpeg.path, "nvenc") == enc.ENCODER_NVENC


def test_auto_on_an_amd_only_machine_reaches_amf(ffmpeg, monkeypatch):
    """AMD GPU, no NVIDIA, no Intel iGPU: auto used to stop at an unusable QSV."""
    monkeypatch.setattr(enc, "_available_encoders", lambda _path: ALL_HARDWARE)
    ffmpeg.outcomes["h264_nvenc"] = ("[h264_nvenc @ 0] Cannot load nvcuda.dll\n", 1)
    ffmpeg.outcomes["h264_qsv"] = (QSV_WITHOUT_INTEL, 1)

    probes, complete = enc.auto_encoder_probes(ffmpeg.path, "h264", run=False)
    assert (probes, complete) == ([], False)

    probes, complete = enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)
    assert complete
    assert [mode for mode, _ in probes] == [enc.ENCODER_NVENC, enc.ENCODER_QSV, enc.ENCODER_AMF_CQP]
    assert _encoders(ffmpeg.runs) == ["h264_nvenc", "h264_qsv", "h264_amf"]
    assert enc.resolve_encoder_mode(ffmpeg.path, "auto") == enc.ENCODER_AMF_CQP

    # Known answers: the walk needs no FFmpeg next time.
    assert enc.auto_encoder_probes(ffmpeg.path, "h264", run=False)[1]
    enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)
    assert len(ffmpeg.runs) == 3


def test_auto_stops_probing_at_the_first_usable_encoder(ffmpeg, monkeypatch):
    monkeypatch.setattr(enc, "_available_encoders", lambda _path: ALL_HARDWARE)
    probes, complete = enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)
    assert complete and [mode for mode, _ in probes] == [enc.ENCODER_NVENC]
    assert _encoders(ffmpeg.runs) == ["h264_nvenc"]


def test_auto_falls_back_to_cpu_when_no_hardware_encoder_runs(ffmpeg, monkeypatch):
    monkeypatch.setattr(enc, "_available_encoders", lambda _path: ALL_HARDWARE | {"libx264"})
    ffmpeg.outcomes["h264_nvenc"] = ("[h264_nvenc @ 0] Cannot load nvcuda.dll\n", 1)
    ffmpeg.outcomes["h264_qsv"] = (QSV_WITHOUT_INTEL, 1)
    ffmpeg.outcomes["h264_amf"] = (AMF_WITHOUT_AMD, 1)
    enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)
    assert enc.resolve_encoder_mode(ffmpeg.path, "auto") == enc.ENCODER_CPU


def _job(**changes):
    return SimpleNamespace(**{"output_format": "mp4", "encoder_mode": "nvenc", "codec": "h264", **changes})


@pytest.fixture
def listed(monkeypatch):
    """FFmpeg lists every hardware encoder; return the set to change it."""
    encoders = set(ALL_HARDWARE)
    monkeypatch.setattr(enc, "_available_encoders", lambda _path: frozenset(encoders))
    monkeypatch.setattr(renderer, "replace", lambda job, **changes: SimpleNamespace(**{**vars(job), **changes}))
    return encoders


def test_export_with_unusable_nvenc_switches_to_cpu_up_front(ffmpeg, listed):
    ffmpeg.outcome.update(output=DRIVER_TOO_OLD, code=1)
    logs: list[str] = []

    job = renderer._preflight_hardware_encoder(_job(), ffmpeg.path, logs.append)

    assert job.encoder_mode == "cpu"
    assert "610.0" in logs[0] and "581.80" in logs[0]
    assert logs[1] == "已改用 CPU 编码导出。"


@pytest.mark.parametrize("mode,encoder,output,expected", [
    ("qsv", "h264_qsv", QSV_WITHOUT_INTEL, probe.QSV_NO_DEVICE),
    ("amf_qvbr", "h264_amf", AMF_WITHOUT_AMD, probe.AMF_NO_DEVICE),
    ("amf_cqp", "h264_amf", AMF_WITHOUT_AMD, probe.AMF_NO_DEVICE),
    # Settings from 4.3.x and earlier still say "amf".
    ("amf", "h264_amf", AMF_WITHOUT_AMD, probe.AMF_NO_DEVICE),
])
def test_export_with_unusable_qsv_or_amf_switches_to_cpu(ffmpeg, listed, mode, encoder, output, expected):
    ffmpeg.outcomes[encoder] = (output, 1)
    logs: list[str] = []

    job = renderer._preflight_hardware_encoder(_job(encoder_mode=mode), ffmpeg.path, logs.append)

    assert job.encoder_mode == "cpu"
    assert logs == [expected, "已改用 CPU 编码导出。"]
    assert _encoders(ffmpeg.runs) == [encoder]


def test_export_with_auto_and_missing_gpus_stays_quiet(ffmpeg, listed):
    ffmpeg.outcomes["h264_nvenc"] = ("Cannot load nvcuda.dll", 1)
    ffmpeg.outcomes["h264_qsv"] = (QSV_WITHOUT_INTEL, 1)
    logs: list[str] = []
    job = _job(encoder_mode="auto")

    assert renderer._preflight_hardware_encoder(job, ffmpeg.path, logs.append) is job
    assert logs == []
    assert _encoders(ffmpeg.runs) == ["h264_nvenc", "h264_qsv", "h264_amf"]
    assert enc.resolve_encoder_mode(ffmpeg.path, "auto") == enc.ENCODER_AMF_CQP


def test_export_with_auto_names_a_skipped_encoder_with_a_real_problem(ffmpeg, listed):
    ffmpeg.outcomes["h264_nvenc"] = (DRIVER_TOO_OLD, 1)
    logs: list[str] = []

    renderer._preflight_hardware_encoder(_job(encoder_mode="auto"), ffmpeg.path, logs.append)

    assert "610.0" in logs[0]
    assert logs[1] == "自动硬编已跳过 NVENC。"
    assert _encoders(ffmpeg.runs) == ["h264_nvenc", "h264_qsv"]


def test_export_with_an_encoder_ffmpeg_lacks_runs_no_trial(ffmpeg, listed):
    listed.clear()
    job = _job()
    assert renderer._preflight_hardware_encoder(job, ffmpeg.path, lambda _message: None) is job
    job = _job(encoder_mode="auto")
    assert renderer._preflight_hardware_encoder(job, ffmpeg.path, lambda _message: None) is job
    assert ffmpeg.runs == []


def test_cpu_and_non_mp4_exports_run_no_trial(ffmpeg, listed):
    for job in (_job(encoder_mode="cpu"), _job(output_format="mov_prores")):
        assert renderer._preflight_hardware_encoder(job, ffmpeg.path, lambda _message: None) is job
    assert ffmpeg.runs == []


GTX_1060 = (probe.VENDOR_NVIDIA, "NVIDIA GeForce GTX 1060 6GB")
UHD_770 = (probe.VENDOR_INTEL, "Intel(R) UHD Graphics 770")
RX_6600 = (probe.VENDOR_AMD, "AMD Radeon RX 6600")
RYZEN_APU = (probe.VENDOR_AMD, "AMD Radeon(TM) Graphics")


@pytest.mark.parametrize("gpus,expected", [
    ((RYZEN_APU, (probe.VENDOR_NVIDIA, "NVIDIA GeForce RTX 3070 Ti Laptop GPU")),
     (enc.ENCODER_NVENC, "NVIDIA GeForce RTX 3070 Ti Laptop GPU")),
    ((UHD_770, RX_6600), (enc.ENCODER_AMF_CQP, "AMD Radeon RX 6600")),
    ((RYZEN_APU,), (enc.ENCODER_AMF_CQP, "AMD Radeon(TM) Graphics")),
    ((RYZEN_APU, (probe.VENDOR_INTEL, "Intel(R) Arc(TM) B580 Graphics")),
     (enc.ENCODER_QSV, "Intel(R) Arc(TM) B580 Graphics")),
    # Intel iGPUs alone, Core Ultra "Arc" iGPUs included, expect nothing.
    ((UHD_770,), None),
    (((probe.VENDOR_INTEL, "Intel(R) Arc(TM) Graphics"),), None),
    ((), None),
])
def test_main_gpu_is_the_one_users_expect_auto_to_use(gpus, expected):
    assert enc._main_gpu(gpus) == expected


@pytest.fixture
def machine(ffmpeg, monkeypatch):
    """FFmpeg lists every hardware encoder; set ``gpus`` to the machine's GPUs."""
    state = SimpleNamespace(gpus=(), encoders=set(ALL_HARDWARE))
    monkeypatch.setattr(probe, "present_gpus", lambda: state.gpus)
    monkeypatch.setattr(probe, "known_present_gpus", lambda: state.gpus)
    monkeypatch.setattr(enc, "_available_encoders", lambda _path: frozenset(state.encoders))
    return state


NO_NVIDIA = ("[h264_nvenc @ 0] Cannot load nvcuda.dll\n", 1)


def test_gtx_1060_with_an_old_driver_and_no_igpu_falls_to_cpu(ffmpeg, machine):
    """The i5-12400F + GTX 1060 report: NVENC needs a newer driver than the card can take."""
    machine.gpus = (GTX_1060,)
    ffmpeg.outcomes.update({
        "h264_nvenc": (DRIVER_TOO_OLD, 1), "h264_qsv": (QSV_WITHOUT_INTEL, 1), "h264_amf": (AMF_WITHOUT_AMD, 1),
    })
    enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)

    reminder = enc.unused_gpu_reminder(ffmpeg.path, "h264")

    assert reminder.kind == probe.KIND_NVENC
    head, reason = reminder.messages
    assert head == (probe.GPU_UNUSED_CPU, {"gpu": "NVIDIA GeForce GTX 1060 6GB"})
    assert reason == (probe.NVENC_DRIVER_TOO_OLD, {"required": "610.0", "current": "581.80"})


def test_nvidia_card_ffmpeg_cannot_reach_falls_to_the_igpu(ffmpeg, machine):
    machine.gpus = (UHD_770, GTX_1060)
    ffmpeg.outcomes["h264_nvenc"] = NO_NVIDIA
    enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)

    head, reason = enc.unused_gpu_reminder(ffmpeg.path, "h264").messages

    assert head == (probe.GPU_UNUSED, {"gpu": "NVIDIA GeForce GTX 1060 6GB", "encoder": "Intel QSV"})
    assert reason == (probe.GPU_ENCODER_NO_DEVICE, {"encoder": "NVENC"})


def test_radeon_card_beside_an_intel_igpu_comes_first(ffmpeg, machine):
    """Intel iGPU + Radeon card: auto used to stop at the iGPU's QSV."""
    machine.gpus = (UHD_770, RX_6600)
    machine.encoders.discard("h264_nvenc")

    probes, complete = enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)

    assert complete and [mode for mode, _ in probes] == [enc.ENCODER_AMF_CQP]
    assert _encoders(ffmpeg.runs) == ["h264_amf"]
    assert enc.resolve_encoder_mode(ffmpeg.path, "auto") == enc.ENCODER_AMF_CQP
    assert enc.unused_gpu_reminder(ffmpeg.path, "h264") is None


def test_radeon_card_that_cannot_encode_falls_to_the_igpu(ffmpeg, machine):
    machine.gpus = (UHD_770, RX_6600)
    machine.encoders.discard("h264_nvenc")
    ffmpeg.outcomes["h264_amf"] = ("[h264_amf @ 0] CreateContext() failed with error 3\n", 1)
    enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)

    assert _encoders(ffmpeg.runs) == ["h264_amf", "h264_qsv"]
    assert enc.resolve_encoder_mode(ffmpeg.path, "auto") == enc.ENCODER_QSV
    head, reason = enc.unused_gpu_reminder(ffmpeg.path, "h264").messages
    assert head == (probe.GPU_UNUSED, {"gpu": "AMD Radeon RX 6600", "encoder": "Intel QSV"})
    assert reason == (probe.GPU_ENCODER_NO_DEVICE, {"encoder": "AMD AMF"})


def test_order_stays_put_until_gpus_are_detected(ffmpeg, machine, monkeypatch):
    """The GUI reads GPUs only after startup; until then auto keeps its usual order."""
    machine.gpus = (UHD_770, RX_6600)
    monkeypatch.setattr(probe, "known_present_gpus", lambda: None)
    assert enc._auto_order() == enc._AUTO_HARDWARE_ORDER
    monkeypatch.setattr(probe, "known_present_gpus", lambda: machine.gpus)
    assert enc._auto_order()[0] == enc.ENCODER_AMF_CQP


def test_ffmpeg_without_the_cards_encoder_is_named(ffmpeg, machine):
    machine.gpus = (UHD_770, GTX_1060)
    machine.encoders.discard("h264_nvenc")
    enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)

    reason = enc.unused_gpu_reminder(ffmpeg.path, "h264").messages[1]

    assert reason == (probe.GPU_ENCODER_NOT_IN_FFMPEG, {"encoder": "NVENC"})


def test_no_reminder_when_auto_uses_the_main_gpu_or_answers_are_pending(ffmpeg, machine):
    machine.gpus = (UHD_770, GTX_1060)
    assert enc.unused_gpu_reminder(ffmpeg.path, "h264") is None  # nothing probed yet
    enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)
    assert enc.unused_gpu_reminder(ffmpeg.path, "h264") is None
    # An Intel iGPU alone: QSV is what users expect.
    machine.gpus = (UHD_770,)
    ffmpeg.outcomes["h264_nvenc"] = NO_NVIDIA
    probe.clear_memory_cache()
    ffmpeg.adapters.append(("Intel Corporation", "31.0.101.5186"))
    enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)
    assert enc.resolve_encoder_mode(ffmpeg.path, "auto") == enc.ENCODER_QSV
    assert enc.unused_gpu_reminder(ffmpeg.path, "h264") is None


def test_export_log_names_the_unused_gpu_once(ffmpeg, machine, listed):
    machine.gpus = (GTX_1060,)
    ffmpeg.outcomes.update({
        "h264_nvenc": (DRIVER_TOO_OLD, 1), "h264_qsv": (QSV_WITHOUT_INTEL, 1), "h264_amf": (AMF_WITHOUT_AMD, 1),
    })
    logs: list[str] = []

    renderer._preflight_hardware_encoder(_job(encoder_mode="auto"), ffmpeg.path, logs.append)

    assert logs[0] == "检测到 NVIDIA GeForce GTX 1060 6GB，但自动硬编没有用它，改用了 CPU 编码。"
    assert "610.0" in logs[1] and "581.80" in logs[1]
    assert len(logs) == 2


def test_compatible_nvenc_ffmpeg_is_not_touched_while_primary_works(monkeypatch):
    monkeypatch.setattr(enc, "probe_encoder_mode", lambda *_args, **_kwargs: probe.EncoderProbe(probe.KIND_NVENC, probe.STATUS_OK))

    def unexpected_lookup(*_args):
        raise AssertionError("a working primary FFmpeg must not inspect the compatibility directory")

    monkeypatch.setattr(enc, "_find_tool_in_dir", unexpected_lookup)
    for mode in (enc.ENCODER_AUTO, enc.ENCODER_NVENC):
        assert enc.ffmpeg_path_for_encoder("primary", mode, nvenc_ffmpeg_dir="compatible", run=True) == "primary"


def test_compatible_nvenc_ffmpeg_is_used_only_after_old_driver_is_proven(monkeypatch):
    calls = []

    def trial(path, mode, codec, *, run):
        calls.append((path, mode, codec, run))
        status = probe.STATUS_DRIVER_TOO_OLD if path == "primary" else probe.STATUS_OK
        return probe.EncoderProbe(probe.KIND_NVENC, status)

    monkeypatch.setattr(enc, "probe_encoder_mode", trial)
    monkeypatch.setattr(enc, "_find_tool_in_dir", lambda *_args: "compatible")
    for mode in (enc.ENCODER_AUTO, enc.ENCODER_NVENC):
        assert enc.ffmpeg_path_for_encoder(
            "primary", mode, "hevc", nvenc_ffmpeg_dir="legacy", run=True,
        ) == "compatible"
    assert calls == [
        ("primary", enc.ENCODER_NVENC, "hevc", True),
        ("compatible", enc.ENCODER_NVENC, "hevc", True),
    ] * 2


def test_compatible_nvenc_ffmpeg_needs_a_real_usable_result(monkeypatch):
    old = probe.EncoderProbe(probe.KIND_NVENC, probe.STATUS_DRIVER_TOO_OLD)
    monkeypatch.setattr(enc, "_find_tool_in_dir", lambda *_args: "compatible")
    for compatible in (
        None,
        probe.EncoderProbe(probe.KIND_NVENC, probe.STATUS_FAILED),
        old,
    ):
        monkeypatch.setattr(
            enc, "probe_encoder_mode",
            lambda path, *_args, **_kwargs: old if path == "primary" else compatible,
        )
        assert enc.ffmpeg_path_for_encoder(
            "primary", "nvenc", nvenc_ffmpeg_dir="legacy", run=True,
        ) == "primary"


def test_compatible_nvenc_ffmpeg_cached_miss_does_not_run_on_gui(monkeypatch):
    old = probe.EncoderProbe(probe.KIND_NVENC, probe.STATUS_DRIVER_TOO_OLD)
    calls = []

    def trial(path, _mode, _codec, *, run):
        calls.append((path, run))
        return old if path == "primary" else None

    monkeypatch.setattr(enc, "probe_encoder_mode", trial)
    monkeypatch.setattr(enc, "_find_tool_in_dir", lambda *_args: "compatible")
    assert enc.ffmpeg_path_for_encoder("primary", "auto", nvenc_ffmpeg_dir="legacy", run=False) == "primary"
    assert calls == [("primary", False), ("compatible", False)]


def test_missing_or_identical_compatible_ffmpeg_keeps_primary(monkeypatch):
    old = probe.EncoderProbe(probe.KIND_NVENC, probe.STATUS_DRIVER_TOO_OLD)
    monkeypatch.setattr(enc, "probe_encoder_mode", lambda *_args, **_kwargs: old)
    monkeypatch.setattr(enc, "_find_tool_in_dir", lambda *_args: None)
    assert enc.ffmpeg_path_for_encoder("primary", "nvenc", nvenc_ffmpeg_dir="missing", run=True) == "primary"
    monkeypatch.setattr(enc, "_find_tool_in_dir", lambda *_args: "primary")
    assert enc.ffmpeg_path_for_encoder("primary", "auto", nvenc_ffmpeg_dir="same", run=True) == "primary"


def test_compatible_nvenc_ffmpeg_defaults_to_the_managed_package(monkeypatch):
    old = probe.EncoderProbe(probe.KIND_NVENC, probe.STATUS_DRIVER_TOO_OLD)
    good = probe.EncoderProbe(probe.KIND_NVENC, probe.STATUS_OK)
    monkeypatch.setattr(enc, "managed_nvenc_ffmpeg_directory", lambda: Path("managed-tools"))
    monkeypatch.setattr(enc, "_find_tool_in_dir", lambda directory, _tool: "managed-ffmpeg" if directory == Path("managed-tools") else None)
    monkeypatch.setattr(enc, "probe_encoder_mode", lambda path, *_args, **_kwargs: old if path == "primary" else good)
    assert enc.ffmpeg_path_for_encoder("primary", "auto", run=True) == "managed-ffmpeg"


def test_empty_compatible_directory_never_falls_back_to_path(monkeypatch, tmp_path):
    old = probe.EncoderProbe(probe.KIND_NVENC, probe.STATUS_DRIVER_TOO_OLD)
    monkeypatch.setattr(enc, "probe_encoder_mode", lambda *_args, **_kwargs: old)
    monkeypatch.setattr("krok_helper.ffmpeg.shutil.which", lambda *_args, **_kwargs: pytest.fail("PATH fallback is forbidden"))
    assert enc.ffmpeg_path_for_encoder(
        "primary", "auto", nvenc_ffmpeg_dir=tmp_path / "empty", run=True,
    ) == "primary"


def test_compatible_nvenc_directory_does_not_change_other_encoders(monkeypatch):
    monkeypatch.setattr(enc, "probe_encoder_mode", lambda *_args, **_kwargs: pytest.fail("unexpected trial"))
    for mode in (enc.ENCODER_CPU, enc.ENCODER_QSV, enc.ENCODER_AMF_CQP):
        assert enc.ffmpeg_path_for_encoder("primary", mode, nvenc_ffmpeg_dir="legacy", run=True) == "primary"


@pytest.mark.parametrize("failure", ["timeout", "nonzero", "empty"])
def test_encoder_listing_retries_failures_and_notices_replaced_binary(tmp_path, monkeypatch, failure):
    path = tmp_path / "ffmpeg.exe"
    path.write_bytes(b"old")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            if failure == "timeout":
                raise subprocess.TimeoutExpired(command, 5)
            return subprocess.CompletedProcess(command, int(failure == "nonzero"), "")
        codec = "h264_nvenc" if path.read_bytes() == b"old" else "h264_qsv"
        return subprocess.CompletedProcess(command, 0, " V..... " + codec)

    monkeypatch.setattr(enc.subprocess, "run", run)
    assert not enc.encoder_listed(str(path), "nvenc")
    assert enc.encoder_listed(str(path), "nvenc")
    assert enc.encoder_listed(str(path), "nvenc")
    assert len(calls) == 2
    path.write_bytes(b"new build")
    assert enc.encoder_listed(str(path), "qsv")
    assert not enc.encoder_listed(str(path), "nvenc")
    assert len(calls) == 3


ADRENO = (probe.VENDOR_QUALCOMM, "Qualcomm(R) Adreno(TM) X1-45 GPU")
WITH_MF = ALL_HARDWARE | {"h264_mf", "hevc_mf"}


def test_snapdragon_gpu_makes_auto_use_media_foundation(ffmpeg, machine):
    machine.gpus = (ADRENO,)
    machine.encoders = set(WITH_MF)

    probes, complete = enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)

    assert complete and [mode for mode, _ in probes] == [enc.ENCODER_MEDIAFOUNDATION]
    trial = ffmpeg.runs[0]
    # The Snapdragon encoder refuses yuv420p; without the flag Windows may encode on the CPU.
    assert trial[trial.index("-pix_fmt") + 1] == "nv12"
    assert trial[trial.index("-hw_encoding") + 1] == "1"
    assert enc.resolve_encoder_mode(ffmpeg.path, "auto") == enc.ENCODER_MEDIAFOUNDATION
    assert enc.unused_gpu_reminder(ffmpeg.path, "h264") is None


@pytest.mark.parametrize("gpus", [(), (UHD_770,), (GTX_1060,), (RX_6600,)])
def test_auto_never_uses_media_foundation_without_a_snapdragon_gpu(ffmpeg, machine, gpus):
    machine.gpus = gpus
    machine.encoders = set(WITH_MF)
    ffmpeg.outcomes.update({
        "h264_nvenc": NO_NVIDIA, "h264_qsv": (QSV_WITHOUT_INTEL, 1), "h264_amf": (AMF_WITHOUT_AMD, 1),
    })
    enc.auto_encoder_probes(ffmpeg.path, "h264", run=True)
    assert "h264_mf" not in _encoders(ffmpeg.runs)
    assert enc.resolve_encoder_mode(ffmpeg.path, "auto") == enc.ENCODER_CPU


def test_media_foundation_without_hardware_switches_to_cpu(ffmpeg, listed):
    listed.add("h264_mf")
    ffmpeg.outcomes["h264_mf"] = ("[h264_mf @ 0] could not find any MFT for the given media type\n", 1)
    logs = []
    job = renderer._preflight_hardware_encoder(_job(encoder_mode="mediafoundation"), ffmpeg.path, logs.append)
    assert job.encoder_mode == "cpu"
    assert logs == [probe.MEDIAFOUNDATION_NO_DEVICE, "已改用 CPU 编码导出。"]


def test_media_foundation_quality_follows_the_shared_scale():
    options = enc.video_encoder_options("ffmpeg", "mediafoundation", crf=16.5, preset="medium", codec="hevc")
    assert options == ["-c:v", "hevc_mf", "-hw_encoding", "1", "-rate_control", "quality", "-quality", "78",
                       "-tag:v", "hvc1"]
    assert [enc.mediafoundation_quality_level(crf) for crf in (0, 51)] == [100, 32]
    assert enc.encoder_pixel_format("mediafoundation") == "nv12"
    assert enc.encoder_pixel_format("nvenc") == "yuv420p"


def test_export_knows_every_hardware_encoder_it_can_select():
    """The stall watchdog and the CPU retry only act on encoders in this list."""
    names = {name for kind in probe.KINDS for name in probe._ENCODERS[kind].values()}
    assert names <= renderer._HW_ENCODER_NAMES
