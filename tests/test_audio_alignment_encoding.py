from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest

from krok_helper.alignment.page import format_alignment_output_spec
from krok_helper.audio_alignment import (
    ENCODE_MODE_HARDWARE,
    ENCODE_MODE_SOFTWARE,
    AlignedVideoOutput,
    WaveformData,
    _audio_encoding_options,
    _video_encoding_options,
    build_aligned_video_command,
)
from krok_helper.ffmpeg import SQUARE_PIXEL_SCALE


def test_hardware_encoding_uses_nvenc_for_h264_source() -> None:
    options = _video_encoding_options({"codec_name": "h264"}, ENCODE_MODE_HARDWARE)

    assert options[:2] == ["-c:v", "h264_nvenc"]


def test_hardware_encoding_defaults_to_h264_nvenc_for_unsupported_source_codec() -> None:
    options = _video_encoding_options({"codec_name": "vp9"}, ENCODE_MODE_HARDWARE)

    assert options[:2] == ["-c:v", "h264_nvenc"]
    assert "libx264" not in options


def test_software_encoding_keeps_cpu_encoder() -> None:
    options = _video_encoding_options({"codec_name": "h264"}, ENCODE_MODE_SOFTWARE)

    assert options[:2] == ["-c:v", "libx264"]


def test_mp4_output_transcodes_pcm_audio_to_aac() -> None:
    options = _audio_encoding_options(
        {"codec_name": "pcm_s24le", "sample_rate": "48000", "channels": 2},
        output_path=Path("aligned.mp4"),
    )

    assert options[:2] == ["-c:a", "aac"]
    assert "pcm_s24le" not in options
    assert options[2:] == ["-ar:a", "48000", "-ac:a", "2", "-b:a", "320k"]


def test_mp4_output_transcodes_flac_audio_to_aac() -> None:
    options = _audio_encoding_options({"codec_name": "flac"}, output_path=Path("aligned.mp4"))

    assert options == ["-c:a", "aac", "-b:a", "320k"]


def test_mkv_output_transcodes_lossless_audio_to_flac() -> None:
    options = _audio_encoding_options({"codec_name": "alac"}, output_path=Path("aligned.mkv"))

    assert options[:2] == ["-c:a", "flac"]


def test_lossy_audio_keeps_existing_encoder_choice() -> None:
    options = _audio_encoding_options(
        {"codec_name": "aac", "bit_rate": "256000"},
        output_path=Path("aligned.mp4"),
    )

    assert options == ["-c:a", "aac", "-b:a", "256000"]


def test_aligned_mp4_command_uses_aac_for_pcm_replacement_audio() -> None:
    command = build_aligned_video_command(
        "ffmpeg",
        Path("subtitle.mp4"),
        Path("voice.wav"),
        Path("aligned.mp4"),
        0,
        source_payload={
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "avg_frame_rate": "30000/1001",
                    "pix_fmt": "yuv420p",
                }
            ]
        },
        audio_payload={
            "streams": [
                {
                    "codec_type": "audio",
                    "codec_name": "pcm_s24le",
                    "sample_rate": "48000",
                    "channels": 2,
                }
            ]
        },
    )

    audio_codec_index = command.index("-c:a")
    assert command[audio_codec_index + 1] == "aac"
    assert command[audio_codec_index + 2 : audio_codec_index + 8] == [
        "-ar:a",
        "48000",
        "-ac:a",
        "2",
        "-b:a",
        "320k",
    ]


def _option(options: list[str], flag: str) -> str:
    return options[options.index(flag) + 1]


@pytest.mark.parametrize(
    ("source", "mode", "encoder", "flag", "value"),
    [
        ("h264", ENCODE_MODE_SOFTWARE, "libx264", "-crf", "18"),
        ("hevc", ENCODE_MODE_SOFTWARE, "libx265", "-crf", "23"),
        ("h264", ENCODE_MODE_HARDWARE, "h264_nvenc", "-qp", "18"),
    ],
)
def test_auto_quality_keeps_the_previous_defaults(source, mode, encoder, flag, value) -> None:
    options = _video_encoding_options({"codec_name": source}, mode)

    assert _option(options, "-c:v") == encoder
    assert _option(options, flag) == value


@pytest.mark.parametrize(
    ("mode", "video_format", "encoder", "flag"),
    [
        (ENCODE_MODE_SOFTWARE, "hevc", "libx265", "-crf"),
        (ENCODE_MODE_SOFTWARE, "h264", "libx264", "-crf"),
        (ENCODE_MODE_HARDWARE, "hevc", "hevc_nvenc", "-qp"),
    ],
)
def test_explicit_format_and_quality_override_the_source(mode, video_format, encoder, flag) -> None:
    options = _video_encoding_options(
        {"codec_name": "vp9", "profile": "Profile 0"}, mode, video_format=video_format, quality=26,
    )

    assert _option(options, "-c:v") == encoder
    assert _option(options, flag) == "26"
    assert "-profile:v" not in options


def test_h264_profile_is_copied_only_from_an_h264_source() -> None:
    from_h264 = _video_encoding_options({"codec_name": "h264", "profile": "High"})
    from_hevc = _video_encoding_options({"codec_name": "hevc", "profile": "Main 10"}, video_format="h264")

    assert _option(from_h264, "-profile:v") == "high"
    assert "-profile:v" not in from_hevc


def test_output_spec_normalizes_unknown_values() -> None:
    output = AlignedVideoOutput(resolution="999p", frame_rate="75", video_format="av1", quality=60, pad_color="pink")

    assert output == AlignedVideoOutput()


_SOURCE_PAYLOAD = {
    "streams": [
        {"codec_type": "video", "codec_name": "h264", "avg_frame_rate": "30000/1001", "pix_fmt": "yuv420p"},
        {"codec_type": "audio", "codec_name": "aac"},
    ]
}


def _filter_graph(output: AlignedVideoOutput) -> str:
    command = build_aligned_video_command(
        "ffmpeg", Path("subtitle.mp4"), Path("voice.wav"), Path("aligned.mp4"), 0,
        source_payload=_SOURCE_PAYLOAD, audio_payload=_SOURCE_PAYLOAD, output=output,
    )
    return command[command.index("-filter_complex") + 1], command


def test_source_output_keeps_size_and_frame_rate() -> None:
    graph, command = _filter_graph(AlignedVideoOutput())

    assert "scale=" not in graph and "pad=" not in graph
    assert "fps=fps=30000/1001" in graph
    assert _option(command, "-r") == "30000/1001"


def test_resolution_and_frame_rate_are_independent() -> None:
    graph, command = _filter_graph(AlignedVideoOutput(resolution="2160p", frame_rate="120", pad_color="white"))

    assert "scale=3840:2160:force_original_aspect_ratio=decrease" in graph
    assert "pad=3840:2160:(ow-iw)/2:(oh-ih)/2:color=white" in graph
    assert "fps=fps=120" in graph
    assert _option(command, "-r") == "120"

    graph, _ = _filter_graph(AlignedVideoOutput(frame_rate="60"))
    assert "scale=" not in graph and "fps=fps=60" in graph


def test_previous_1080p60_switch_builds_the_same_filter() -> None:
    graph, _ = _filter_graph(AlignedVideoOutput(resolution="1080p", frame_rate="60"))

    assert graph.startswith(
        f"[0:v:0]setpts=PTS-STARTPTS,{SQUARE_PIXEL_SCALE},"
        "scale=1920:1080:force_original_aspect_ratio=decrease,"
        "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps=fps=60[v]"
    )


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="本机无 ffmpeg，跳过实跑")
@pytest.mark.parametrize("offset", [0, 0.2])
@pytest.mark.parametrize("resolution, geometry", [
    ("720p", "1280x720 [SAR 1:1 DAR 16:9]"),
    ("source", "270x180 [SAR 32:27 DAR 16:9]"),
])
def test_non_square_pixel_video_keeps_its_display_shape(tmp_path, offset, resolution, geometry) -> None:
    """270×180、SAR 32:27 显示为 16:9：换分辨率要铺满画布，保持原样则连标记一起保留。"""
    video = tmp_path / "anamorphic.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=270x180:r=10:d=1",
         "-f", "lavfi", "-i", "sine=duration=1", "-vf", "setsar=32/27", "-pix_fmt", "yuv420p", str(video)],
        check=True,
    )
    payload = {"streams": [
        {"codec_type": "video", "codec_name": "h264", "avg_frame_rate": "10/1", "pix_fmt": "yuv420p"},
        {"codec_type": "audio", "codec_name": "aac"},
    ]}
    result = tmp_path / "out.mp4"
    subprocess.run(
        build_aligned_video_command(
            "ffmpeg", video, video, result, offset, source_payload=payload, audio_payload=payload,
            output=AlignedVideoOutput(resolution=resolution), output_duration_seconds=0.8,
        ),
        check=True, capture_output=True,
    )

    info = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(result)],
                          capture_output=True, text=True, encoding="utf-8").stderr
    assert geometry in info
    width, height = (int(part) for part in geometry.split(" ")[0].split("x"))
    pixels = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", "0.5", "-i", str(result), "-frames:v", "1",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True,
    ).stdout
    for x, y in ((1, 1), (width - 2, 1), (1, height - 2), (width - 2, height - 2)):
        assert pixels[(y * width + x) * 3] > 200, (x, y)


def _waveform(**video) -> WaveformData:
    return WaveformData(path=Path("subtitle.mp4"), duration=1.0, peaks_per_second=80, peaks=[], **video)


def test_export_summary_shows_source_and_target() -> None:
    source = _waveform(video_width=1280, video_height=720, video_fps=30000 / 1001, video_codec="h264")

    assert format_alignment_output_spec(source, AlignedVideoOutput(resolution="1080p", frame_rate="60")) == (
        "1280×720 · 29.97 fps → 1920×1080 · 60 fps · H.264"
    )
    assert format_alignment_output_spec(source, AlignedVideoOutput(video_format="hevc")) == (
        "1280×720 · 29.97 fps · H.265"
    )


def test_export_summary_is_hidden_without_video_geometry() -> None:
    assert format_alignment_output_spec(None, AlignedVideoOutput()) == ""
    assert format_alignment_output_spec(_waveform(), AlignedVideoOutput(resolution="1080p")) == ""


@pytest.mark.parametrize(
    ("hardware", "codec", "expected"),
    [
        ("nvenc", "h264", ["-c:v", "h264_nvenc", "-preset", "p1", "-rc", "constqp", "-qp", "18"]),
        ("qsv", "hevc", ["-c:v", "hevc_qsv", "-preset", "veryfast", "-global_quality", "18"]),
        ("mediafoundation", "h264", ["-c:v", "h264_mf", "-hw_encoding", "1",
                                     "-rate_control", "quality", "-quality", "76"]),
        ("amf", "h264", ["-c:v", "h264_amf", "-quality", "speed", "-rc", "cqp",
                         "-qp_i", "18", "-qp_p", "18", "-qp_b", "18"]),
        ("amf", "hevc", ["-c:v", "hevc_amf", "-quality", "speed", "-rc", "cqp", "-qp_i", "18", "-qp_p", "18"]),
    ],
)
def test_each_hardware_encoder_gets_its_own_options(hardware, codec, expected) -> None:
    options = _video_encoding_options(
        {"codec_name": "h264"}, ENCODE_MODE_HARDWARE, video_format=codec, hardware_encoder=hardware,
    )

    assert options == expected


def test_snapdragon_encoder_is_fed_nv12() -> None:
    output = AlignedVideoOutput(hardware_encoder="mediafoundation")
    command = build_aligned_video_command(
        "ffmpeg", Path("subtitle.mp4"), Path("voice.wav"), Path("aligned.mp4"), 0,
        source_payload=_SOURCE_PAYLOAD, audio_payload=_SOURCE_PAYLOAD, output=output,
        encode_mode=ENCODE_MODE_HARDWARE,
    )
    assert _option(command, "-pix_fmt") == "nv12"


@pytest.mark.parametrize(
    ("choice", "pixel_format", "encoder", "output_format"),
    [
        ("mediafoundation", "yuv420p10le", "libx265", "yuv420p10le"),
        ("auto", "yuv420p10le", "libx265", "yuv420p10le"),
        ("mediafoundation", "yuv444p", "libx265", "yuv444p"),
        ("mediafoundation", "yuv420p", "hevc_mf", "nv12"),
        ("nvenc", "yuv420p10le", "hevc_nvenc", "yuv420p10le"),
    ],
)
def test_snapdragon_export_never_lowers_the_source_pixel_format(
    monkeypatch, tmp_path, choice, pixel_format, encoder, output_format,
) -> None:
    from types import SimpleNamespace

    from krok_helper import audio_alignment
    from krok_helper.subtitle_render.engine.export import encoder_probe, encoder_select

    payload = {"streams": [
        {"codec_type": "video", "codec_name": "hevc", "avg_frame_rate": "60/1", "pix_fmt": pixel_format},
        {"codec_type": "audio", "codec_name": "aac"},
    ]}
    target, commands, logs = tmp_path / "aligned.mp4", [], []
    monkeypatch.setattr(audio_alignment, "find_tool", lambda name, _directory: name)
    monkeypatch.setattr(audio_alignment, "probe_media", lambda *_a: SimpleNamespace(video_streams=1, audio_streams=1))
    monkeypatch.setattr(audio_alignment, "_probe_payload", lambda *_a: payload)
    monkeypatch.setattr(encoder_probe, "present_gpus", lambda: ())
    monkeypatch.setattr(encoder_select, "auto_encoder_probes", lambda *_a, **_k: ([], True))
    monkeypatch.setattr(encoder_select, "resolve_encoder_mode", lambda *_a: encoder_select.ENCODER_MEDIAFOUNDATION)

    def run(command, *_args, **_kwargs) -> None:
        commands.append(command)
        target.write_bytes(b"video")

    monkeypatch.setattr(audio_alignment, "run_command", run)
    audio_alignment.export_aligned_video(
        tmp_path / "source.mp4", tmp_path / "voice.wav", target, 0.0, None, logs.append,
        encode_mode=ENCODE_MODE_HARDWARE, output=AlignedVideoOutput(hardware_encoder=choice),
    )

    assert len(commands) == 1
    assert _option(commands[0], "-c:v") == encoder
    assert _option(commands[0], "-pix_fmt") == output_format
    assert any(pixel_format in str(message) and "8-bit" in str(message) for message in logs) == (
        encoder == "libx265")


def test_unresolved_auto_falls_back_to_nvenc_options() -> None:
    options = _video_encoding_options({"codec_name": "vp9"}, ENCODE_MODE_HARDWARE, hardware_encoder="auto")

    assert options[:2] == ["-c:v", "h264_nvenc"]


def test_auto_follows_the_shared_gpu_order(monkeypatch) -> None:
    from krok_helper import audio_alignment
    from krok_helper.subtitle_render.engine.export import encoder_probe, encoder_select

    monkeypatch.setattr(encoder_probe, "present_gpus", lambda: ())
    monkeypatch.setattr(encoder_select, "auto_encoder_probes", lambda *_a, **_k: ([], True))
    monkeypatch.setattr(encoder_select, "resolve_encoder_mode", lambda *_a: encoder_select.ENCODER_QSV)
    assert audio_alignment.resolve_hardware_encoder("ffmpeg", "auto", "h264") == "qsv"

    monkeypatch.setattr(encoder_select, "resolve_encoder_mode", lambda *_a: encoder_select.ENCODER_CPU)
    assert audio_alignment.resolve_hardware_encoder("ffmpeg", "auto", "h264") is None
    assert audio_alignment.resolve_hardware_encoder("ffmpeg", "amf", "h264") == "amf"


@pytest.mark.parametrize("source_codec", ["vp9", "vp8", "av1", "mpeg4", None])
def test_software_encoding_turns_other_source_codecs_into_x264(source_codec) -> None:
    # libvpx-vp9 without speed options ran at about 0.16x realtime on 1080p60.
    options = _video_encoding_options({"codec_name": source_codec}, ENCODE_MODE_SOFTWARE)

    assert options[:2] == ["-c:v", "libx264"]
    assert options[-4:] == ["-preset", "veryfast", "-crf", "18"]


def test_the_spec_summary_names_the_codec_a_vp9_source_becomes() -> None:
    source = WaveformData(
        path=Path("clip.webm"), duration=10.0, peaks_per_second=100, peaks=[0.0],
        video_width=1920, video_height=1080, video_fps=60.0, video_codec="vp9",
    )

    assert format_alignment_output_spec(source, AlignedVideoOutput()).endswith("H.264")


def test_lossless_audio_with_a_pcm_bitrate_gets_the_fixed_aac_bitrate() -> None:
    options = _audio_encoding_options(
        {"codec_name": "pcm_s24le", "sample_rate": "48000", "channels": 2, "bit_rate": "2304000"},
        output_path=Path("aligned.mp4"),
    )

    assert options[options.index("-b:a") + 1] == "320k"


@pytest.mark.parametrize(
    ("source_profile", "expected"),
    [
        ("Main", "main"),
        ("High 10", "high10"),
        ("High 4:2:2", "high422"),
        ("High 4:2:2 Intra", "high422"),
        ("High 4:4:4 Predictive", "high444"),
        ("High 4:4:4 Intra", "high444"),
        ("CAVLC 4:4:4", "high444"),
    ],
)
def test_h264_profile_is_mapped_to_a_name_libx264_accepts(source_profile: str, expected: str) -> None:
    options = _video_encoding_options({"codec_name": "h264", "profile": source_profile})

    assert _option(options, "-profile:v") == expected


@pytest.mark.parametrize("source_profile", ["Baseline", "Constrained Baseline", "Extended", "unknown", ""])
def test_h264_profiles_libx264_cannot_reuse_are_left_to_the_encoder(source_profile: str) -> None:
    options = _video_encoding_options({"codec_name": "h264", "profile": source_profile})

    assert "-profile:v" not in options
