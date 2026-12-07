"""Tests for subtitle render video encoder selection."""

from __future__ import annotations

import pytest

from krok_helper.subtitle_render.engine.export import encoder_select as enc


def test_auto_encoder_uses_available_hardware(monkeypatch):
    monkeypatch.setattr(enc, "_available_encoders", lambda _ffmpeg_path: frozenset({"h264_qsv"}))

    options = enc.video_encoder_options("ffmpeg", "auto", crf=21, preset="slow")

    assert options[:2] == ["-c:v", "h264_qsv"]
    assert "-global_quality" in options


def test_auto_encoder_falls_back_to_cpu(monkeypatch):
    monkeypatch.setattr(enc, "_available_encoders", lambda _ffmpeg_path: frozenset())

    options = enc.video_encoder_options("ffmpeg", "auto", crf=21, preset="slow")

    assert options == ["-c:v", "libx264", "-preset", "slow", "-crf", "21"]


def test_encoding_parallelism_maps_to_the_selected_encoder(monkeypatch):
    cpu = enc.video_encoder_options("ffmpeg", "cpu", crf=18, preset="medium", encoding_parallelism=8)
    nvenc = enc.video_encoder_options("ffmpeg", "nvenc", crf=18, preset="medium", encoding_parallelism=8)
    qsv = enc.video_encoder_options("ffmpeg", "qsv", crf=18, preset="medium", encoding_parallelism=8)
    amf = enc.video_encoder_options("ffmpeg", "amf_cqp", crf=18, preset="medium", encoding_parallelism=8)
    assert cpu[-2:] == ["-threads", "8"]
    assert nvenc[-2:] == ["-surfaces", "8"]
    assert qsv[-2:] == ["-async_depth", "8"]
    assert "-threads" not in amf and "-surfaces" not in amf and "-async_depth" not in amf
    monkeypatch.setattr(enc, "_available_encoders", lambda _path: frozenset({"h264_nvenc"}))
    auto = enc.video_encoder_options("ffmpeg", "auto", crf=18, preset="medium", encoding_parallelism=8)
    assert auto[-2:] == ["-surfaces", "8"]
    assert enc.normalize_encoding_parallelism(64) == 64
    assert enc.normalize_encoding_parallelism(True) == 0
    assert enc.normalize_encoding_parallelism(65) == 0


def test_encoder_options_clamp_crf_and_normalize_bad_values():
    options = enc.video_encoder_options("ffmpeg", "bad", crf=99, preset="turbo")

    assert options == ["-c:v", "libx264", "-preset", "faster", "-x264-params", "subme=2", "-crf", "51"]


def test_qsv_translates_ui_zero_to_lowest_valid_icq_value():
    options = enc.video_encoder_options("ffmpeg", "qsv", crf=0, preset="medium")

    assert options == ["-c:v", "h264_qsv", "-global_quality", "1"]


def test_hevc_cpu_uses_libx265_with_hvc1_tag():
    options = enc.video_encoder_options("ffmpeg", "cpu", crf=20, preset="medium", codec="hevc")

    assert options == [
        "-c:v", "libx265", "-preset", "medium", "-crf", "20", "-tag:v", "hvc1",
    ]


def test_hevc_hardware_encoders_map_names():
    nvenc = enc.video_encoder_options("ffmpeg", "nvenc", crf=20, preset="medium", codec="hevc")
    assert nvenc[:2] == ["-c:v", "hevc_nvenc"]
    assert nvenc[-2:] == ["-tag:v", "hvc1"]

    qsv = enc.video_encoder_options("ffmpeg", "qsv", crf=20, preset="medium", codec="hevc")
    assert qsv[:2] == ["-c:v", "hevc_qsv"]

    amf = enc.video_encoder_options(
        "ffmpeg", "amf_qvbr", crf=20, preset="medium", codec="hevc"
    )
    assert amf[:2] == ["-c:v", "hevc_amf"]
    assert amf[amf.index("-rc") + 1] == "qvbr"
    assert amf[amf.index("-qvbr_quality_level") + 1] == "24"
    assert not any(option.startswith("-qp_") for option in amf)


def test_amf_cqp_passes_ui_quality_through_as_fixed_qp():
    options = enc.video_encoder_options(
        "ffmpeg", "amf_cqp", crf=18, preset="medium", codec="h264"
    )
    assert options == [
        "-c:v", "h264_amf",
        "-quality", "balanced",
        "-rc", "cqp",
        "-qp_i", "18",
        "-qp_p", "18",
        "-qp_b", "18",
    ]

    hevc = enc.video_encoder_options(
        "ffmpeg", "amf_cqp", crf=18, preset="medium", codec="hevc"
    )
    # hevc_amf 无 B 帧，没有 -qp_b 选项
    assert hevc == [
        "-c:v", "hevc_amf",
        "-quality", "balanced",
        "-rc", "cqp",
        "-qp_i", "18",
        "-qp_p", "18",
        "-tag:v", "hvc1",
    ]


def test_amf_cqp_zero_passes_through_without_clamping():
    options = enc.video_encoder_options(
        "ffmpeg", "amf_cqp", crf=0, preset="medium", codec="hevc"
    )
    assert options[options.index("-qp_i") + 1] == "0"
    assert options[options.index("-qp_p") + 1] == "0"


def test_legacy_amf_mode_normalizes_to_cqp():
    assert enc.normalize_encoder_mode("amf") == "amf_cqp"
    assert enc.normalize_encoder_mode("amf_cqp") == "amf_cqp"
    assert enc.normalize_encoder_mode("amf_qvbr") == "amf_qvbr"
    assert enc.normalize_encoder_mode("bad") == "cpu"

    legacy = enc.video_encoder_options("ffmpeg", "amf", crf=18, preset="medium")
    canonical = enc.video_encoder_options(
        "ffmpeg", "amf_cqp", crf=18, preset="medium"
    )
    assert legacy == canonical


def test_auto_hardware_resolution_prefers_amf_cqp(monkeypatch):
    monkeypatch.setattr(
        enc, "_available_encoders", lambda _ffmpeg_path: frozenset({"h264_amf"})
    )

    options = enc.video_encoder_options("ffmpeg", "auto", crf=21, preset="medium")

    assert options[:2] == ["-c:v", "h264_amf"]
    assert options[options.index("-rc") + 1] == "cqp"


def test_amf_quality_reverses_the_ui_crf_scale_for_qvbr():
    assert enc.amf_qvbr_quality_level(0) == 51
    assert enc.amf_qvbr_quality_level(18) == 26
    assert enc.amf_qvbr_quality_level(51) == 1
    assert enc.amf_qvbr_quality_level(-10) == 51
    assert enc.amf_qvbr_quality_level(99) == 1

    options = enc.video_encoder_options(
        "ffmpeg", "amf_qvbr", crf=18, preset="medium", codec="h264"
    )
    assert options == [
        "-c:v", "h264_amf",
        "-quality", "balanced",
        "-rc", "qvbr",
        "-qvbr_quality_level", "26",
    ]


def test_auto_hevc_picks_hevc_hardware_and_falls_back_to_x265(monkeypatch):
    monkeypatch.setattr(
        enc, "_available_encoders", lambda _ffmpeg_path: frozenset({"hevc_nvenc"})
    )
    options = enc.video_encoder_options("ffmpeg", "auto", crf=21, preset="slow", codec="hevc")
    assert options[:2] == ["-c:v", "hevc_nvenc"]

    monkeypatch.setattr(enc, "_available_encoders", lambda _ffmpeg_path: frozenset())
    fallback = enc.video_encoder_options("ffmpeg", "auto", crf=21, preset="slow", codec="hevc")
    assert fallback[:2] == ["-c:v", "libx265"]


def test_normalize_video_codec_falls_back_to_h264():
    assert enc.normalize_video_codec("hevc") == "hevc"
    assert enc.normalize_video_codec("av1") == "h264"


@pytest.mark.parametrize("codec", ["h264", "hevc"])
def test_auto_videotoolbox_uses_bitrate_and_reports_encoder(monkeypatch, codec):
    """仅当前格式支持 VideoToolbox 时，使用码率参数并返回编码器名称；另一格式回退 CPU。"""
    monkeypatch.setattr(
        enc, "_available_encoders", lambda _: frozenset({f"{codec}_videotoolbox"})
    )
    options = enc.video_encoder_options(
        "ffmpeg", "auto", crf=18, preset="slow", codec=codec, bitrate_mbps=32,
    )
    assert options == [
        "-c:v", f"{codec}_videotoolbox", "-allow_sw", "0", "-b:v", "32000000",
        *(["-tag:v", "hvc1"] if codec == "hevc" else []),
    ]
    assert enc.resolved_encoder_label("ffmpeg", "auto", codec) == (
        f"Apple VideoToolbox({codec}_videotoolbox)"
    )
    other_codec = "hevc" if codec == "h264" else "h264"
    assert enc.resolve_encoder_mode("ffmpeg", "auto", other_codec) == "cpu"


@pytest.mark.parametrize("hardware,expected", [
    ("h264_nvenc", "nvenc"), ("h264_qsv", "qsv"), ("h264_amf", "amf_cqp"),
])
def test_videotoolbox_preserves_existing_auto_priority(monkeypatch, hardware, expected):
    """NVENC、QSV 或 AMF 与 VideoToolbox 同时可用时，自动选择前者。"""
    monkeypatch.setattr(
        enc, "_available_encoders", lambda _: frozenset({hardware, "h264_videotoolbox"})
    )
    assert enc.resolve_encoder_mode("ffmpeg", "auto") == expected


@pytest.mark.parametrize("codec", ["h264", "hevc"])
def test_explicit_videotoolbox_bitrate_is_independent_of_quality(codec):
    """质量值为 0 或 51 时，VideoToolbox 均使用指定的平均码率。"""
    for crf in (0, 51):
        options = enc.video_encoder_options(
            "ffmpeg", "videotoolbox", crf=crf, preset="medium", codec=codec,
            bitrate_mbps=25,
        )
        assert options == [
            "-c:v", f"{codec}_videotoolbox", "-allow_sw", "0", "-b:v", "25000000",
            *(["-tag:v", "hvc1"] if codec == "hevc" else []),
        ]


def test_software_encoding_defaults_to_tuned_faster_at_quality_16_5():
    assert enc.DEFAULT_CPU_PRESET == "faster_tuned"
    assert enc.DEFAULT_QUALITY == 16.5
    assert enc.normalize_cpu_preset("turbo") == "faster_tuned"
    assert enc.normalize_cpu_preset("slow") == "slow"
    assert enc.CPU_PRESETS.index("faster_tuned") == enc.CPU_PRESETS.index("faster") - 1


def test_tuned_faster_adds_subme_2_for_x264_only():
    h264 = enc.video_encoder_options("ffmpeg", "cpu", crf=16.5, preset="faster_tuned")
    assert h264 == ["-c:v", "libx264", "-preset", "faster", "-x264-params", "subme=2", "-crf", "16.5"]
    hevc = enc.video_encoder_options("ffmpeg", "cpu", crf=16.5, preset="faster_tuned", codec="hevc")
    assert hevc == ["-c:v", "libx265", "-preset", "faster", "-crf", "16.5", "-tag:v", "hvc1"]
    plain = enc.video_encoder_options("ffmpeg", "cpu", crf=17.0, preset="faster")
    assert plain == ["-c:v", "libx264", "-preset", "faster", "-crf", "17"]


def test_decimal_quality_rounds_half_up_only_for_integer_encoders():
    nvenc = enc.video_encoder_options("ffmpeg", "nvenc", crf=16.5, preset="faster_tuned")
    assert nvenc[nvenc.index("-cq") + 1] == "22"
    top = enc.video_encoder_options("ffmpeg", "nvenc", crf=50, preset="faster_tuned")
    assert top[top.index("-cq") + 1] == "51"
    qsv = enc.video_encoder_options("ffmpeg", "qsv", crf=16.5, preset="faster_tuned")
    assert qsv[qsv.index("-global_quality") + 1] == "17"
    amf = enc.video_encoder_options("ffmpeg", "amf_cqp", crf=16.5, preset="faster_tuned")
    assert amf[amf.index("-qp_i") + 1] == "17"
    assert amf[amf.index("-qp_b") + 1] == "17"
    assert enc.amf_qvbr_quality_level(16.5) == round(51 - 16.5 * 25 / 18)


def test_quality_values_normalize_to_one_decimal():
    assert enc.normalize_quality(16.54) == 16.5
    assert enc.normalize_quality(99) == enc.DEFAULT_QUALITY
    assert enc.normalize_quality(True) == enc.DEFAULT_QUALITY
    assert enc.normalize_quality("17") == enc.DEFAULT_QUALITY
    assert enc.stored_quality(17.0) == 17 and type(enc.stored_quality(17.0)) is int
    assert enc.stored_quality(16.5) == 16.5
    assert enc.format_quality(17.0) == "17"


def test_migrate_encoding_defaults_moves_only_old_default_values():
    assert enc.migrate_encoding_defaults({"preset": "medium", "crf": 18}) == {
        "preset": "faster_tuned", "crf": 16.5, "encoding_default_version": 3,
    }
    assert enc.migrate_encoding_defaults({"preset": "slow", "crf": 18})["preset"] == "slow"
    assert enc.migrate_encoding_defaults({"preset": "medium", "crf": 23})["crf"] == 23
    # Before version 2, faster/17 were the user's own choices.
    assert enc.migrate_encoding_defaults({"preset": "faster", "crf": 17}) == {
        "preset": "faster", "crf": 17, "encoding_default_version": 3,
    }
    # Version 2 saved faster/17 as its defaults.
    assert enc.migrate_encoding_defaults(
        {"preset": "faster", "crf": 17, "encoding_default_version": 2}
    ) == {"preset": "faster_tuned", "crf": 16.5, "encoding_default_version": 3}
    assert enc.migrate_encoding_defaults(
        {"preset": "medium", "crf": 18, "encoding_default_version": 2}
    )["preset"] == "medium"
    current = {"preset": "faster", "crf": 17, "encoding_default_version": 3}
    assert enc.migrate_encoding_defaults(current) == current
    assert enc.migrate_encoding_defaults({"encoding_default_version": "x", "crf": 18})["crf"] == 16.5
