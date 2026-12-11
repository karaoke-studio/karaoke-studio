from __future__ import annotations

from pathlib import Path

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
        "[0:v:0]setpts=PTS-STARTPTS,scale=1920:1080:force_original_aspect_ratio=decrease,"
        "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black,fps=fps=60[v]"
    )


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
