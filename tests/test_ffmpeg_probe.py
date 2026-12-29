"""``probe_media`` 解析 ffprobe JSON 输出的覆盖测试。

通过 monkeypatch ``subprocess.run`` 注入预制 JSON，避免依赖系统 ffprobe。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from krok_helper import ffmpeg as ffmpeg_mod
from krok_helper.errors import ProcessingError


class _FakeCompleted:
    def __init__(self, stdout: str, returncode: int = 0, stderr: str = ""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


def _patch_ffprobe(monkeypatch, payload, returncode: int = 0, stderr: str = ""):
    text = json.dumps(payload)
    monkeypatch.setattr(
        ffmpeg_mod.subprocess,
        "run",
        lambda *args, **kwargs: _FakeCompleted(text, returncode, stderr),
    )


def test_probe_media_extracts_video_dims_and_fps(monkeypatch, tmp_path):
    _patch_ffprobe(
        monkeypatch,
        {
            "format": {"duration": "12.345"},
            "streams": [
                {
                    "codec_type": "video",
                    "width": 1920,
                    "height": 1080,
                    "avg_frame_rate": "60000/1001",
                    "r_frame_rate": "60/1",
                },
                {
                    "codec_type": "audio",
                    "sample_rate": "48000",
                    "channels": 2,
                },
            ],
        },
    )

    info = ffmpeg_mod.probe_media("ffprobe", tmp_path / "demo.mp4")
    assert info.video_streams == 1
    assert info.audio_streams == 1
    assert info.video_width == 1920
    assert info.video_height == 1080
    assert info.video_fps == pytest.approx(60000 / 1001)
    assert info.sample_rate == 48000
    assert info.channels == 2
    assert info.duration == pytest.approx(12.345)


@pytest.mark.parametrize(("raw", "bits", "expected"), [
    ("24", 0, 24), ("32", 24, 32), ("N/A", 16, 16), (0, 24, 24), (None, 0, None),
])
def test_audio_depth_uses_encoded_bits_not_sample_format(monkeypatch, tmp_path, raw, bits, expected):
    _patch_ffprobe(monkeypatch, {"streams": [{
        "codec_type": "audio", "sample_fmt": "s32", "bits_per_raw_sample": raw,
        "bits_per_sample": bits,
    }]})
    assert ffmpeg_mod.probe_media("ffprobe", tmp_path / "track.flac").audio_bits_per_sample == expected


def test_probe_keeps_each_audio_tracks_own_specs_in_order(monkeypatch, tmp_path):
    from krok_helper.models import AudioStreamInfo

    _patch_ffprobe(monkeypatch, {"streams": [
        {"codec_type": "audio", "codec_name": "flac", "sample_rate": "96000",
         "bits_per_raw_sample": "24", "channels": 2},
        {"codec_type": "subtitle"},
        {"codec_type": "audio", "codec_name": "flac", "sample_rate": "44100",
         "bits_per_sample": 16, "channels": 1},
        {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000",
         "bits_per_sample": 0, "sample_fmt": "fltp", "channels": 2},
    ]})
    info = ffmpeg_mod.probe_media("ffprobe", tmp_path / "test.mkv")
    assert (info.audio_streams, info.sample_rate, info.audio_bits_per_sample, info.channels) == (3, 96000, 24, 2)
    assert info.audio_tracks == (
        AudioStreamInfo("flac", 96000, 24, 2),
        AudioStreamInfo("flac", 44100, 16, 1),
        AudioStreamInfo("aac", 48000, None, 2),
    )


@pytest.mark.parametrize("duration", ["1.25", "N/A", None])
def test_video_duration_excludes_longer_old_audio(monkeypatch, tmp_path, duration):
    _patch_ffprobe(monkeypatch, {
        "format": {"duration": "3.50"},
        "streams": [{"codec_type": "video", "duration": duration,
                     "tags": {"DURATION": "00:00:01.250000000"}}],
    })
    info = ffmpeg_mod.probe_media("ffprobe", tmp_path / "v.mkv")
    assert info.duration == 3.5
    assert info.video_duration == 1.25


def test_probe_media_falls_back_to_r_frame_rate(monkeypatch, tmp_path):
    _patch_ffprobe(
        monkeypatch,
        {
            "format": {"duration": "60"},
            "streams": [
                {
                    "codec_type": "video",
                    "width": 1280,
                    "height": 720,
                    "avg_frame_rate": "0/0",
                    "r_frame_rate": "30/1",
                }
            ],
        },
    )

    info = ffmpeg_mod.probe_media("ffprobe", tmp_path / "demo.mp4")
    assert info.video_fps == pytest.approx(30.0)


def test_probe_media_handles_missing_video_fields(monkeypatch, tmp_path):
    # 仅音频 → 视频字段保持 None
    _patch_ffprobe(
        monkeypatch,
        {
            "format": {"duration": "180"},
            "streams": [{"codec_type": "audio", "sample_rate": "44100", "channels": 2}],
        },
    )

    info = ffmpeg_mod.probe_media("ffprobe", tmp_path / "song.flac")
    assert info.video_streams == 0
    assert info.video_width is None
    assert info.video_height is None
    assert info.video_fps is None


def test_probe_media_raises_on_ffprobe_error(monkeypatch, tmp_path):
    _patch_ffprobe(monkeypatch, {}, returncode=1, stderr="Invalid data")
    with pytest.raises(ProcessingError):
        ffmpeg_mod.probe_media("ffprobe", tmp_path / "broken.mp4")


def test_probe_media_tolerates_na_video_fps(monkeypatch, tmp_path):
    _patch_ffprobe(
        monkeypatch,
        {
            "format": {"duration": "1"},
            "streams": [
                {
                    "codec_type": "video",
                    "width": 640,
                    "height": 480,
                    "avg_frame_rate": "N/A",
                    "r_frame_rate": "N/A",
                }
            ],
        },
    )

    info = ffmpeg_mod.probe_media("ffprobe", tmp_path / "demo.mp4")
    assert info.video_width == 640
    assert info.video_height == 480
    assert info.video_fps is None
    assert info.video_field_order is None
    assert info.is_interlaced is False


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        ({"color_space": "bt709", "color_range": "tv"}, ("bt709", "tv")),
        ({"color_space": "unknown", "color_range": "unknown"}, ("unknown", "unknown")),
        ({}, ("unknown", "unknown")),
        ({"color_space": "SMPTE170M", "color_range": "pc"}, ("smpte170m", "pc")),
    ],
)
def test_probe_media_extracts_video_colour_tags(monkeypatch, tmp_path, tags, expected):
    stream = {"codec_type": "video", "width": 1920, "height": 1080, "r_frame_rate": "60/1", **tags}
    _patch_ffprobe(monkeypatch, {"format": {"duration": "10.0"}, "streams": [stream]})

    info = ffmpeg_mod.probe_media("ffprobe", tmp_path / "demo.mp4")
    assert (info.video_color_space, info.video_color_range) == expected


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        ({"color_primaries": "bt2020", "color_transfer": "bt2020-10"}, ("bt2020", "bt2020-10")),
        ({"color_primaries": "SMPTE432", "color_transfer": "smpte2084"}, ("smpte432", "smpte2084")),
        ({}, ("unknown", "unknown")),
    ],
)
def test_probe_media_extracts_video_primaries_and_transfer(monkeypatch, tmp_path, tags, expected):
    stream = {"codec_type": "video", "width": 1920, "height": 1080, "r_frame_rate": "60/1", **tags}
    _patch_ffprobe(monkeypatch, {"format": {"duration": "10.0"}, "streams": [stream]})

    info = ffmpeg_mod.probe_media("ffprobe", tmp_path / "demo.mp4")
    assert (info.video_color_primaries, info.video_color_transfer) == expected


@pytest.mark.parametrize(
    ("field_order", "expected_order", "expected_interlaced"),
    [
        ("tt", "tt", True),
        ("bb", "bb", True),
        ("tb", "tb", True),
        ("bt", "bt", True),
        ("progressive", "progressive", False),
        ("unknown", "unknown", False),
        ("N/A", None, False),
        (None, None, False),
    ],
)
def test_probe_media_extracts_field_order_and_interlaced_flag(
    monkeypatch, tmp_path, field_order, expected_order, expected_interlaced
):
    stream: dict[str, object] = {
        "codec_type": "video",
        "width": 1920,
        "height": 1080,
        "r_frame_rate": "30000/1001",
    }
    if field_order is not None:
        stream["field_order"] = field_order
    _patch_ffprobe(
        monkeypatch,
        {"format": {"duration": "10.0"}, "streams": [stream]},
    )

    info = ffmpeg_mod.probe_media("ffprobe", tmp_path / "demo.mp4")
    assert info.video_field_order == expected_order
    assert info.is_interlaced is expected_interlaced


@pytest.mark.parametrize("tag, sample_aspect, display_size", [
    ("32:27", 32 / 27, (1280, 720)),
    ("1:1", 1.0, (1080, 720)),
    ("0:1", None, (1080, 720)),
    ("N/A", None, (1080, 720)),
    (None, None, (1080, 720)),
])
def test_probe_media_extracts_sample_aspect(monkeypatch, tmp_path, tag, sample_aspect, display_size):
    stream = {"codec_type": "video", "width": 1080, "height": 720}
    if tag is not None:
        stream["sample_aspect_ratio"] = tag
    _patch_ffprobe(monkeypatch, {"format": {}, "streams": [stream]})

    info = ffmpeg_mod.probe_media("ffprobe", tmp_path / "demo.mp4")
    assert info.video_sample_aspect == sample_aspect
    assert info.display_size == display_size
