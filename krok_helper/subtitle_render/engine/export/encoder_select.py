"""Video encoder selection for subtitle MP4 export."""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from krok_helper.ffmpeg import _build_subprocess_kwargs, _find_tool_in_dir
from krok_helper.media_tools import managed_nvenc_ffmpeg_directory
from krok_helper.subtitle_render.engine.export import encoder_probe
from krok_helper.subtitle_render.engine.export.encoder_probe import EncoderProbe

EncoderMode = Literal[
    "cpu",
    "auto",
    "nvenc",
    "qsv",
    "amf_qvbr",
    "amf_cqp",
    "videotoolbox",
    "mediafoundation",
    "adreno_termuxva",
    "mail_termuxva",
]
VideoCodec = Literal["h264", "hevc"]

ENCODER_CPU = "cpu"
ENCODER_AUTO = "auto"
ENCODER_NVENC = "nvenc"
ENCODER_QSV = "qsv"
ENCODER_VIDEOTOOLBOX = "videotoolbox"
# Windows Media Foundation：骁龙电脑上 FFmpeg 唯一能用的硬件编码入口。
ENCODER_MEDIAFOUNDATION = "mediafoundation"
ENCODER_AMF_QVBR = "amf_qvbr"
ENCODER_AMF_CQP = "amf_cqp"
# 4.3.x 及更早版本保存的旧值。QVBR 仅在用户显式选择时生效（含 legacy
# 归一与 auto 解析），因此该旧值归一到 CQP。
ENCODER_AMF = "amf"
# Termux 上的 VAAPI 硬编：Adreno 走 kgsl 后端，Mali 走 llvmpipe 软件后端。
# 两者共用 h264_vaapi / hevc_vaapi，区别仅在环境变量与 -vaapi_device。
ENCODER_ADRENO_TERMUXVA = "adreno_termuxva"
ENCODER_MAIL_TERMUXVA = "mail_termuxva"
ENCODER_MODES: set[str] = {
    ENCODER_CPU,
    ENCODER_AUTO,
    ENCODER_NVENC,
    ENCODER_QSV,
    ENCODER_VIDEOTOOLBOX,
    ENCODER_MEDIAFOUNDATION,
    ENCODER_AMF_QVBR,
    ENCODER_AMF_CQP,
    ENCODER_ADRENO_TERMUXVA,
    ENCODER_MAIL_TERMUXVA,
}

CODEC_H264 = "h264"
CODEC_HEVC = "hevc"
VIDEO_CODECS: set[str] = {CODEC_H264, CODEC_HEVC}
DEFAULT_VIDEO_BITRATE_MBPS = 10
MAX_ENCODING_PARALLELISM = 64


def normalize_encoding_parallelism(value: object) -> int:
    """0 keeps the selected encoder's own concurrency defaults."""
    return value if type(value) is int and 0 <= value <= MAX_ENCODING_PARALLELISM else 0

# Termux VAAPI 的质量→码率映射端点（Mbps）。UI 仍沿用 1-51 的 CRF 刻度，
# 但在该模式下反向映射：crf 1 → 100 Mbps，crf 51 → 1 Mbps。
_TERMUXVA_MAX_BITRATE_MBPS = 100
_TERMUXVA_MIN_BITRATE_MBPS = 1

# (codec, mode) → ffmpeg 编码器名。auto 解析成具体硬编模式后再查表。
_CODEC_ENCODER_NAMES: dict[str, dict[str, str]] = {
    CODEC_H264: {
        ENCODER_CPU: "libx264",
        ENCODER_NVENC: "h264_nvenc",
        ENCODER_QSV: "h264_qsv",
        ENCODER_VIDEOTOOLBOX: "h264_videotoolbox",
        ENCODER_MEDIAFOUNDATION: "h264_mf",
        ENCODER_AMF_QVBR: "h264_amf",
        ENCODER_AMF_CQP: "h264_amf",
        ENCODER_ADRENO_TERMUXVA: "h264_vaapi",
        ENCODER_MAIL_TERMUXVA: "h264_vaapi",
    },
    CODEC_HEVC: {
        ENCODER_CPU: "libx265",
        ENCODER_NVENC: "hevc_nvenc",
        ENCODER_QSV: "hevc_qsv",
        ENCODER_VIDEOTOOLBOX: "hevc_videotoolbox",
        ENCODER_MEDIAFOUNDATION: "hevc_mf",
        ENCODER_AMF_QVBR: "hevc_amf",
        ENCODER_AMF_CQP: "hevc_amf",
        ENCODER_ADRENO_TERMUXVA: "hevc_vaapi",
        ENCODER_MAIL_TERMUXVA: "hevc_vaapi",
    },
}

# x264 ``faster`` with the sub-pixel refinement of ``veryfast`` (subme=2).
# On the benchmark projects it encodes ~25% faster than plain ``faster``; at
# quality 16.5 it matches faster/17 on PSNR, SSIM and VMAF for 1-2% more size.
# x265's ``faster`` already uses subme=2, so HEVC maps to plain ``faster``.
TUNED_FASTER_PRESET = "faster_tuned"
CPU_PRESET_LABELS: dict[str, str] = {TUNED_FASTER_PRESET: "faster（快速优化）"}
"""Display text for presets that are not plain x264 preset names."""

DEFAULT_CPU_PRESET = TUNED_FASTER_PRESET
NVENC_QUALITY_OFFSET = 5.5
"""Added to the shared quality value for NVENC ``-cq``.

The same number gives NVENC far higher quality (and size) than x264/x265.
Measured against faster_tuned/x265 faster at 16.5, NVENC p4/p5 matched at
+5.5 on a video background and needed +9.5 to +13 on calmer content. At
+5.5 NVENC stayed at or above the CPU encoders on PSNR and VMAF everywhere
(SSIM within 0.0005 on the video background), and above them on calmer
content, where its files remain larger.
"""
DEFAULT_QUALITY = 16.5
# Version 2 (2026-12-07) moved the defaults from medium/18 to faster/17;
# version 3 (same day, before release) to faster_tuned/16.5. Settings and
# projects saved earlier still holding the previous defaults follow.
ENCODING_DEFAULT_VERSION = 3
_PREVIOUS_DEFAULTS: dict[int, tuple[str, float]] = {2: ("faster", 17)}
_ORIGINAL_DEFAULTS = ("medium", 18)

CPU_PRESETS: tuple[str, ...] = (
    "ultrafast",
    "superfast",
    "veryfast",
    TUNED_FASTER_PRESET,
    "faster",
    "fast",
    "medium",
    "slow",
    "slower",
    "veryslow",
)


def normalize_encoder_mode(mode: str) -> str:
    """Return a supported encoder mode, migrating legacy values, falling back to CPU."""
    if mode == ENCODER_AMF:
        return ENCODER_AMF_CQP
    return mode if mode in ENCODER_MODES else ENCODER_CPU


def normalize_video_codec(codec: str) -> str:
    """Return a supported video codec, falling back to H.264."""
    return codec if codec in VIDEO_CODECS else CODEC_H264


def normalize_cpu_preset(preset: str) -> str:
    """Return a supported x264/x265 preset, falling back to the default."""
    return preset if preset in CPU_PRESETS else DEFAULT_CPU_PRESET


def normalize_quality(value: object, default: float = DEFAULT_QUALITY) -> float:
    """Return a stored quality value (0-51, one decimal), else ``default``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    if not math.isfinite(value):
        return default
    quality = round(float(value), 1)
    return quality if 0 <= quality <= 51 else default


def stored_quality(value: object) -> int | float:
    """Quality for JSON: whole values stay integers, as older versions wrote."""
    quality = normalize_quality(value)
    return int(quality) if quality.is_integer() else quality


def format_quality(value: float) -> str:
    """Quality as ffmpeg and logs show it: ``16.5``, ``17``."""
    return f"{round(float(value), 1):g}"


def whole_quality(value: float) -> int:
    """Quality for encoders that take only integers (half rounds up)."""
    return int(math.floor(float(value) + 0.5))


def migrate_encoding_defaults(output: dict) -> dict:
    """Move output settings saved under earlier defaults to the current ones.

    Only values equal to the defaults of the version that saved them change;
    settings saved by this version carry ``encoding_default_version`` and stay
    as chosen.
    """
    try:
        version = int(output.get("encoding_default_version", 0) or 0)
    except (TypeError, ValueError):
        version = 0
    if version >= ENCODING_DEFAULT_VERSION:
        return output
    old_preset, old_quality = _PREVIOUS_DEFAULTS.get(version, _ORIGINAL_DEFAULTS)
    migrated = dict(output)
    if migrated.get("preset") == old_preset:
        migrated["preset"] = DEFAULT_CPU_PRESET
    crf = migrated.get("crf")
    if not isinstance(crf, bool) and crf == old_quality:
        migrated["crf"] = DEFAULT_QUALITY
    migrated["encoding_default_version"] = ENCODING_DEFAULT_VERSION
    return migrated


def normalize_video_bitrate_mbps(value: object) -> int:
    """Restore a valid average bitrate, using the default for old preferences."""
    return value if isinstance(value, int) and 1 <= value <= 2000 else DEFAULT_VIDEO_BITRATE_MBPS


def is_termuxva_mode(mode: str) -> bool:
    """True for the Termux VAAPI modes (Adreno / Mali software)."""
    return normalize_encoder_mode(mode) in (
        ENCODER_ADRENO_TERMUXVA,
        ENCODER_MAIL_TERMUXVA,
    )


def resolve_encoder_mode(ffmpeg_path: str, mode: str, codec: str = CODEC_H264) -> str:
    """Resolve automatic selection using the available encoders for this codec."""
    selected = normalize_encoder_mode(mode)
    if selected == ENCODER_AUTO:
        return _best_available_hardware_encoder(ffmpeg_path, codec) or ENCODER_CPU
    return selected


def amf_qvbr_quality_level(crf: float) -> int:
    """Map UI quality to the inverse AMF QVBR scale (UI 18 -> QVBR 26)."""
    normalized_crf = max(0.0, min(51.0, float(crf)))
    if normalized_crf <= 18:
        # Preserve the highest-quality endpoint while anchoring the app's
        # visually-near-lossless default in AMF's practical QVBR range.
        return round(51 - normalized_crf * 25 / 18)
    return round(26 - (normalized_crf - 18) * 25 / 33)


def mediafoundation_quality_level(crf: float) -> int:
    """Map UI quality to Media Foundation's 0-100 scale, where higher is better.

    Measured on a Snapdragon X Plus with 1080p60 visualizer exports: level 78
    matches x264 faster_tuned and x265 faster at 16.5 on SSIM. H.264 files are
    about twice as large there, HEVC about one and a half times.
    """
    return round(100 - max(0.0, min(51.0, float(crf))) * 4 / 3)


def encoder_pixel_format(mode: str) -> str:
    """MP4 input format: the Snapdragon encoder refuses planar 4:2:0."""
    return "nv12" if normalize_encoder_mode(mode) == ENCODER_MEDIAFOUNDATION else "yuv420p"


def termuxva_bitrate_mbps(crf: float) -> int:
    """Map the UI quality slider (CRF 1-51) to VAAPI average bitrate.

    The scale is inverted: lower CRF = higher quality = higher bitrate.
    crf=1 → 100 Mbps, crf=51 → 1 Mbps, linear in between. The 0 endpoint
    (which the UI normally never reaches for CRF) is clamped to 1.
    """
    normalized = max(1.0, min(51.0, float(crf)))
    return round(
        _TERMUXVA_MAX_BITRATE_MBPS
        - (normalized - 1)
        * (_TERMUXVA_MAX_BITRATE_MBPS - _TERMUXVA_MIN_BITRATE_MBPS)
        / 50
    )


def video_encoder_options(
    ffmpeg_path: str,
    mode: str,
    *,
    crf: float,
    preset: str,
    codec: str = CODEC_H264,
    bitrate_mbps: int = DEFAULT_VIDEO_BITRATE_MBPS,
    encoding_parallelism: int = 0,
) -> list[str]:
    """Build ffmpeg video encoder options for the selected mode/codec."""
    selected = resolve_encoder_mode(ffmpeg_path, mode, codec)
    codec = normalize_video_codec(codec)

    names = _CODEC_ENCODER_NAMES[codec]
    crf = max(0.0, min(51.0, round(float(crf), 1)))
    # x264/x265 and NVENC take decimal quality; QSV and AMF CQP only integers.
    crf_text = format_quality(crf)
    crf_whole = whole_quality(crf)
    # MP4 里 HEVC 打 hvc1 tag（默认 hev1 在 Apple 系播放器上不识别）
    hevc_tag = ["-tag:v", "hvc1"] if codec == CODEC_HEVC else []
    if selected == ENCODER_VIDEOTOOLBOX:
        return [
            "-c:v", names[ENCODER_VIDEOTOOLBOX], "-allow_sw", "0",
            "-b:v", str(normalize_video_bitrate_mbps(bitrate_mbps) * 1_000_000),
            *hevc_tag,
        ]
    if selected == ENCODER_NVENC:
        # p5 over p4: 4-7% smaller files with slightly higher quality at the
        # same -cq; the export pipeline, not NVENC, limits the speed.
        return ["-c:v", names[ENCODER_NVENC], "-preset", "p5", "-cq", format_quality(min(51.0, crf + NVENC_QUALITY_OFFSET)),
                *(["-surfaces", str(encoding_parallelism)] if encoding_parallelism > 0 else []), *hevc_tag]
    if selected == ENCODER_QSV:
        # QSV ICQ accepts 1-51. A zero value disables ICQ selection in FFmpeg,
        # so preserve the shared UI range while translating only this endpoint.
        return ["-c:v", names[ENCODER_QSV], "-global_quality", str(max(1, crf_whole)),
                *(["-async_depth", str(encoding_parallelism)] if encoding_parallelism > 0 else []), *hevc_tag]
    if selected == ENCODER_MEDIAFOUNDATION:
        # 不加 -hw_encoding 1 时会悄悄退回微软的软件编码器。
        return ["-c:v", names[ENCODER_MEDIAFOUNDATION], "-hw_encoding", "1", "-rate_control", "quality",
                "-quality", str(mediafoundation_quality_level(crf)), *hevc_tag]
    if selected in (ENCODER_ADRENO_TERMUXVA, ENCODER_MAIL_TERMUXVA):
        # VAAPI 的 h264_vaapi / hevc_vaapi 在 VBR 下由 -b:v 决定平均码率；
        # UI 仍用 CRF 刻度，这里反向映射到 1-100 Mbps（crf 1 → 100M，
        # crf 51 → 1M）。不传 -pix_fmt：输入格式由滤镜图里的
        # format=nv12,hwupload 决定，由 export_command 负责拼接。
        return [
            "-c:v", names[selected],
            "-b:v", f"{termuxva_bitrate_mbps(crf)}M",
            *hevc_tag,
        ]
    if selected == ENCODER_AMF_CQP:
        # CQP 与 N3 的 AMD/AMF 导出同构：质量值直通为固定量化参数，
        # 码率是编码结果而非输入，不传 -b:v/-maxrate。hevc_amf 无 B 帧，
        # 没有 -qp_b 选项。
        options = [
            "-c:v",
            names[ENCODER_AMF_CQP],
            "-quality",
            "balanced",
            "-rc",
            "cqp",
            "-qp_i",
            str(crf_whole),
            "-qp_p",
            str(crf_whole),
        ]
        if codec == CODEC_H264:
            options.extend(["-qp_b", str(crf_whole)])
        return [*options, *hevc_tag]
    if selected == ENCODER_AMF_QVBR:
        return [
            "-c:v",
            names[ENCODER_AMF_QVBR],
            "-quality",
            "balanced",
            "-rc",
            "qvbr",
            "-qvbr_quality_level",
            str(amf_qvbr_quality_level(crf)),
            *hevc_tag,
        ]

    preset = normalize_cpu_preset(preset)
    tuned = preset == TUNED_FASTER_PRESET
    return [
        "-c:v",
        names[ENCODER_CPU],
        "-preset",
        "faster" if tuned else preset,
        *(["-x264-params", "subme=2"] if tuned and codec == CODEC_H264 else []),
        "-crf",
        crf_text,
        *(["-threads", str(encoding_parallelism)] if encoding_parallelism > 0 else []),
        *hevc_tag,
    ]


def resolved_encoder_label(ffmpeg_path: str, mode: str, codec: str = CODEC_H264) -> str:
    """Human-readable encoder label for status logs."""
    selected = resolve_encoder_mode(ffmpeg_path, mode, codec)
    codec = normalize_video_codec(codec)
    names = _CODEC_ENCODER_NAMES[codec]
    encoder_name = names.get(selected, names[ENCODER_CPU])
    base = {
        ENCODER_NVENC: "NVIDIA NVENC",
        ENCODER_QSV: "Intel QSV",
        ENCODER_VIDEOTOOLBOX: "Apple VideoToolbox",
        ENCODER_MEDIAFOUNDATION: "Snapdragon Media Foundation",
        ENCODER_AMF_QVBR: "AMD AMF(QVBR)",
        ENCODER_AMF_CQP: "AMD AMF(CQP)",
        ENCODER_ADRENO_TERMUXVA: "Adreno TermuxVA",
        ENCODER_MAIL_TERMUXVA: "Mali TermuxVA",
    }.get(selected)
    if base is None:
        return f"CPU({encoder_name})"
    return f"{base}({encoder_name})"


_PROBE_KINDS: dict[str, str] = {
    ENCODER_NVENC: encoder_probe.KIND_NVENC,
    ENCODER_QSV: encoder_probe.KIND_QSV,
    ENCODER_AMF_QVBR: encoder_probe.KIND_AMF,
    ENCODER_AMF_CQP: encoder_probe.KIND_AMF,
    ENCODER_MEDIAFOUNDATION: encoder_probe.KIND_MEDIAFOUNDATION,
}
# auto 模式解析到 A 卡时走 CQP；QVBR 必须用户显式选择。
# Termux VAAPI 模式依赖 Termux 专有环境变量与设备名，auto 不自动落。
# Media Foundation 只在认出骁龙显卡时由 _main_gpu 排到最前，其他电脑不会自动用它。
_AUTO_HARDWARE_ORDER = (ENCODER_NVENC, ENCODER_QSV, ENCODER_AMF_CQP, ENCODER_VIDEOTOOLBOX)


def probe_kind(mode: str) -> str | None:
    """The trial-encode kind that checks ``mode``, or None when it is not probed."""
    return _PROBE_KINDS.get(normalize_encoder_mode(mode))


def encoder_listed(ffmpeg_path: str, mode: str, codec: str = CODEC_H264) -> bool:
    """True when this FFmpeg was built with ``mode``'s encoder (not that it runs)."""
    name = _CODEC_ENCODER_NAMES[normalize_video_codec(codec)].get(normalize_encoder_mode(mode))
    return name is not None and name in _available_encoders(ffmpeg_path)


def probe_encoder_mode(
    ffmpeg_path: str, mode: str, codec: str = CODEC_H264, *, run: bool, retry_failed: bool = False,
) -> EncoderProbe | None:
    """Trial-encode result for ``mode``; ``run`` allows FFmpeg on a cache miss.

    With ``run`` this may block for about a second, so keep it off the GUI
    thread. None means unknown: not probed, not listed, or not run yet.
    """
    kind = probe_kind(mode)
    if kind is None:
        return None
    codec = normalize_video_codec(codec)
    probe = encoder_probe.cached_probe(ffmpeg_path, kind, codec)
    retry_transient = retry_failed and probe is not None and probe.status == encoder_probe.STATUS_FAILED
    if (probe is None or retry_transient) and run and encoder_probe.PROBES_ENABLED and encoder_listed(ffmpeg_path, mode, codec):
        probe = encoder_probe.run_probe(ffmpeg_path, kind, codec, retry_failed=retry_failed)
    return probe


def ffmpeg_path_for_encoder(
    ffmpeg_path: str,
    mode: str,
    codec: str = CODEC_H264,
    *,
    nvenc_ffmpeg_dir: str | Path | None = None,
    run: bool = False,
) -> str:
    """Use an optional compatible FFmpeg only for NVENC on an old driver.

    Both binaries must pass the existing real trial-encode path. Cached answers
    are sufficient for GUI calls; a cache miss stays on the primary binary.
    """
    selected = normalize_encoder_mode(mode)
    if selected not in (ENCODER_AUTO, ENCODER_NVENC):
        return ffmpeg_path
    # No preference means the app-managed package installed by the original
    # one-click FFmpeg setup. An explicit directory remains a developer/user
    # override, while an empty string deliberately disables the compatibility copy.
    if nvenc_ffmpeg_dir is None:
        directory_path = managed_nvenc_ffmpeg_directory()
    else:
        directory = str(nvenc_ffmpeg_dir).strip()
        if not directory:
            return ffmpeg_path
        directory_path = Path(directory).expanduser()
    if directory_path is None:
        return ffmpeg_path
    directory = str(directory_path)
    codec = normalize_video_codec(codec)
    primary = probe_encoder_mode(ffmpeg_path, ENCODER_NVENC, codec, run=run)
    if primary is None or primary.status != encoder_probe.STATUS_DRIVER_TOO_OLD:
        return ffmpeg_path
    compatible = _find_tool_in_dir(Path(directory).expanduser(), "ffmpeg.exe")
    if compatible is None:
        return ffmpeg_path
    try:
        same_binary = os.path.samefile(ffmpeg_path, compatible)
    except OSError:
        same_binary = os.path.normcase(os.path.abspath(ffmpeg_path)) == os.path.normcase(os.path.abspath(compatible))
    if same_binary:
        return ffmpeg_path
    result = probe_encoder_mode(compatible, ENCODER_NVENC, codec, run=run)
    return compatible if result is not None and result.usable else ffmpeg_path


def auto_encoder_probes(
    ffmpeg_path: str, codec: str = CODEC_H264, *, run: bool
) -> tuple[list[tuple[str, EncoderProbe]], bool]:
    """Walk the auto order the way resolution will: (probed encoders, complete).

    Stops at the first listed encoder that is not known to fail. ``complete``
    is False when that walk reached an encoder with no result yet.
    """
    codec = normalize_video_codec(codec)
    probes: list[tuple[str, EncoderProbe]] = []
    for mode in _auto_order():
        if not encoder_listed(ffmpeg_path, mode, codec):
            continue
        if probe_kind(mode) is None:
            break
        probe = probe_encoder_mode(ffmpeg_path, mode, codec, run=run)
        if probe is None:
            return probes, False
        probes.append((mode, probe))
        if not probe.definitely_unusable:
            break
    return probes, True


Message = tuple[str, dict[str, str]]
# Discrete Arc cards (A770, B580); Core Ultra iGPUs are "Arc(TM) Graphics" or "Arc(TM) 140V".
_DISCRETE_ARC = re.compile(r"\bArc\(TM\)\s+[AB]\d{3}\b", re.I)


@dataclass(frozen=True)
class UnusedGpuReminder:
    """A GPU this machine has whose encoder automatic encoding does not use."""

    kind: str
    messages: tuple[Message, Message]


def _main_gpu(gpus: tuple[tuple[str, str], ...]) -> tuple[str, str] | None:
    """(encoder mode, GPU name) users expect auto to encode on, or None.

    An NVIDIA card is always the add-in GPU; a discrete Arc comes next. AMD
    covers both a Radeon card beside an Intel iGPU and a Ryzen APU on its own.
    An Intel iGPU alone sets no expectation: QSV is simply its encoder.
    """
    for vendor, mode, accept in (
        (encoder_probe.VENDOR_NVIDIA, ENCODER_NVENC, lambda _name: True),
        (encoder_probe.VENDOR_INTEL, ENCODER_QSV, lambda name: bool(_DISCRETE_ARC.search(name))),
        (encoder_probe.VENDOR_AMD, ENCODER_AMF_CQP, lambda _name: True),
        (encoder_probe.VENDOR_QUALCOMM, ENCODER_MEDIAFOUNDATION, lambda _name: True),
    ):
        for gpu_vendor, name in gpus:
            if gpu_vendor == vendor and accept(name):
                return mode, name
    return None


def _auto_order() -> tuple[str, ...]:
    """Auto's encoder order: the main GPU's encoder first, once GPUs are known.

    Without this an Intel iGPU's QSV beat a Radeon card's AMF. GPUs are only
    read once detected (off the GUI thread or after startup), never here.
    """
    gpus = encoder_probe.known_present_gpus()
    main = _main_gpu(gpus) if gpus else None
    if main is None:
        return _AUTO_HARDWARE_ORDER
    return (main[0], *(mode for mode in _AUTO_HARDWARE_ORDER if mode != main[0]))


def unused_gpu_reminder(ffmpeg_path: str, codec: str = CODEC_H264) -> UnusedGpuReminder | None:
    """Explain why auto does not encode on this machine's main GPU, or None.

    Uses cached trial encodes only; None while the answer is not known yet.
    """
    codec = normalize_video_codec(codec)
    # Detect first: the GPUs also decide the order auto walks.
    main = _main_gpu(encoder_probe.present_gpus())
    if main is None or not auto_encoder_probes(ffmpeg_path, codec, run=False)[1]:
        return None
    mode, gpu = main
    kind = probe_kind(mode)
    actual = _best_available_hardware_encoder(ffmpeg_path, codec)
    if actual is not None and probe_kind(actual) == kind:
        return None
    encoder = encoder_probe.KIND_LABELS[kind]
    if actual is None:
        head: Message = (encoder_probe.GPU_UNUSED_CPU, {"gpu": gpu})
    else:
        actual_label = encoder_probe.KIND_LABELS.get(probe_kind(actual) or "", "Apple VideoToolbox")
        head = (encoder_probe.GPU_UNUSED, {"gpu": gpu, "encoder": actual_label})
    reason: Message = (encoder_probe.GPU_ENCODER_CHOOSE, {"encoder": encoder})
    if not encoder_listed(ffmpeg_path, mode, codec):
        reason = (encoder_probe.GPU_ENCODER_NOT_IN_FFMPEG, {"encoder": encoder})
    else:
        probe = probe_encoder_mode(ffmpeg_path, mode, codec, run=False)
        if probe is not None and probe.status == encoder_probe.STATUS_NO_DEVICE:
            reason = (encoder_probe.GPU_ENCODER_NO_DEVICE, {"encoder": encoder})
        else:
            # Driver too old or codec unsupported. Untried can only mean the
            # GPUs were detected after auto chose, which the next update fixes.
            reason = encoder_probe.encoder_problem(probe, codec) or reason
    return UnusedGpuReminder(kind, (head, reason))


def _best_available_hardware_encoder(ffmpeg_path: str, codec: str = CODEC_H264) -> str | None:
    codec = normalize_video_codec(codec)
    for mode in _auto_order():
        if not encoder_listed(ffmpeg_path, mode, codec):
            continue
        # Listed is not usable: skip an encoder once a trial encode showed it
        # cannot run here (no such GPU, or a driver too old for this FFmpeg).
        kind = probe_kind(mode)
        if kind is not None and encoder_probe.definitely_unusable(ffmpeg_path, kind, codec):
            continue
        return mode
    return None


def _available_encoders(ffmpeg_path: str) -> frozenset[str]:
    try:
        path = ffmpeg_path if os.path.dirname(ffmpeg_path) else shutil.which(ffmpeg_path) or ffmpeg_path
        stat = os.stat(path)
        return _encoder_list(path, stat.st_mtime_ns, stat.st_size, stat.st_ino)
    except (OSError, subprocess.SubprocessError, ValueError):
        return frozenset()


@lru_cache(maxsize=8)
def _encoder_list(ffmpeg_path: str, mtime_ns: int, size: int, inode: int) -> frozenset[str]:
    # Exceptions leave no cache entry, so a timeout or failed install can recover.
    completed = subprocess.run(
        [ffmpeg_path, "-hide_banner", "-encoders"],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5,
        **_build_subprocess_kwargs(),
    )
    completed.check_returncode()
    if not completed.stdout.strip():
        raise ValueError("empty encoder list")
    return frozenset(
        token
        for line in completed.stdout.splitlines()
        for token in line.split()
        if token.startswith(("h264_", "hevc_")) or token in ("libx264", "libx265")
    )
