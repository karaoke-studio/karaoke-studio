from __future__ import annotations

import array
import json
import os
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from krok_helper.audio_loudness import NO_GAIN, TRACK_AUDIO, TRACK_VIDEO, GainPlan, describe_plan, gain_filters
from krok_helper.errors import ExportCancelled, ProcessingError
from krok_helper.messages import SourceMessage, exception_message
from krok_helper.ffmpeg import _build_subprocess_kwargs, find_tool, probe_media, run_command
from krok_helper.types import Logger


WAVEFORM_SAMPLE_RATE = 8_000
WAVEFORM_PEAKS_PER_SECOND = 80
AUTO_ALIGN_SEARCH_SECONDS = 6.0
ALIGNED_VIDEO_EXTENSION = ".mp4"
DEFAULT_ALIGNED_VIDEO_NAME_TEMPLATE = "{video_name}_aligned"
DEFAULT_ALIGNED_AUDIO_NAME_TEMPLATE = "{audio_name}_aligned"
ENCODE_MODE_SOFTWARE = "software"
ENCODE_MODE_HARDWARE = "hardware"
LEAD_FILL_BLACK = "black"
LEAD_FILL_WHITE = "white"
LEAD_FILL_FREEZE = "freeze"
# 对齐视频的输出规格。「保持原样」以外的分辨率一律是 16:9 画布：等比缩放完整
# 放入，余下补边（与字幕渲染背景的 contain 语义一致），不做裁切。
OUTPUT_SOURCE = "source"
OUTPUT_RESOLUTIONS: dict[str, tuple[int, int]] = {
    "720p": (1280, 720),
    "1080p": (1920, 1080),
    "1440p": (2560, 1440),
    "2160p": (3840, 2160),
}
OUTPUT_FRAME_RATES = ("30", "60", "120")
VIDEO_FORMAT_H264 = "h264"
VIDEO_FORMAT_HEVC = "hevc"
VIDEO_FORMATS = (VIDEO_FORMAT_H264, VIDEO_FORMAT_HEVC)
VIDEO_FORMAT_LABELS = {VIDEO_FORMAT_H264: "H.264", VIDEO_FORMAT_HEVC: "H.265"}
# -1 表示按编码器取默认质量值：libx264 / NVENC 为 18，libx265 为 23。
VIDEO_QUALITY_AUTO = -1
VIDEO_QUALITY_MAX = 51
DEFAULT_SOFTWARE_QUALITY = {"libx264": 18, "libx265": 23}
DEFAULT_HARDWARE_QUALITY = 18
PAD_COLOR_BLACK = "black"
PAD_COLOR_WHITE = "white"
PAD_COLORS = (PAD_COLOR_BLACK, PAD_COLOR_WHITE)
# 硬编(GPU)用哪个编码器。「自动」在导出时按显卡挑：独立显卡（NVIDIA → 独立
# Intel Arc → AMD）优先，没有时用核显（Intel QSV / AMD AMF），与字幕视频导出的
# 自动硬编同一套检测与试编码缓存。
HW_ENCODER_AUTO = "auto"
HW_ENCODER_NVENC = "nvenc"
HW_ENCODER_QSV = "qsv"
HW_ENCODER_AMF = "amf"
HW_ENCODER_VIDEOTOOLBOX = "videotoolbox"
HW_ENCODERS = (HW_ENCODER_AUTO, HW_ENCODER_NVENC, HW_ENCODER_QSV, HW_ENCODER_AMF, HW_ENCODER_VIDEOTOOLBOX)
HW_ENCODER_LABELS = {
    HW_ENCODER_NVENC: "NVIDIA NVENC",
    HW_ENCODER_QSV: "Intel QSV",
    HW_ENCODER_AMF: "AMD AMF",
    HW_ENCODER_VIDEOTOOLBOX: "Apple VideoToolbox",
}
_HW_ENCODER_NAMES = {
    HW_ENCODER_NVENC: {"h264": "h264_nvenc", "hevc": "hevc_nvenc"},
    HW_ENCODER_QSV: {"h264": "h264_qsv", "hevc": "hevc_qsv"},
    HW_ENCODER_AMF: {"h264": "h264_amf", "hevc": "hevc_amf"},
    HW_ENCODER_VIDEOTOOLBOX: {"h264": "h264_videotoolbox", "hevc": "hevc_videotoolbox"},
}
# 软编只用 x264 / x265。VP9、VP8、AV1、MPEG-4 等源一律转 H.264：libvpx-vp9 不带
# 速度参数时 1080p60 只有约 0.16 倍速（30 s 素材要 3 分钟，x264 只要 8 s），
# 硬编路径本来也是这样转的。
COMMON_VIDEO_ENCODERS = {
    "h264": "libx264",
    "hevc": "libx265",
}
COMMON_AUDIO_ENCODERS = {
    "aac": "aac",
    "alac": "alac",
    "flac": "flac",
    "mp3": "libmp3lame",
    "opus": "libopus",
    "vorbis": "libvorbis",
    "pcm_s16le": "pcm_s16le",
    "pcm_s24le": "pcm_s24le",
    "pcm_s32le": "pcm_s32le",
}
MP4_COMPATIBLE_EXTENSIONS = {".mp4", ".m4v", ".mov"}
MATROSKA_EXTENSIONS = {".mkv"}
AAC_BITRATE_FOR_LOSSLESS_MP4 = "320k"
LOSSLESS_AUDIO_CODECS = {
    "alac",
    "ape",
    "flac",
    "ipcm",
    "lpcm",
    "mlp",
    "s302m",
    "tta",
    "truehd",
    "wavpack",
    "wv",
}


def _lead_fill_label(mode: str) -> str:
    if mode == LEAD_FILL_WHITE:
        return "前白"
    if mode == LEAD_FILL_FREEZE:
        return "首帧定格"
    return "前黑"


@dataclass(frozen=True)
class AlignedVideoOutput:
    """对齐视频的输出规格与编码参数；非法值一律退回「保持原样 / 自动」。"""

    resolution: str = OUTPUT_SOURCE
    frame_rate: str = OUTPUT_SOURCE
    video_format: str = OUTPUT_SOURCE
    quality: int = VIDEO_QUALITY_AUTO
    pad_color: str = PAD_COLOR_BLACK
    hardware_encoder: str = HW_ENCODER_AUTO

    def __post_init__(self) -> None:
        if self.resolution not in OUTPUT_RESOLUTIONS:
            object.__setattr__(self, "resolution", OUTPUT_SOURCE)
        if self.frame_rate not in OUTPUT_FRAME_RATES:
            object.__setattr__(self, "frame_rate", OUTPUT_SOURCE)
        if self.video_format not in VIDEO_FORMATS:
            object.__setattr__(self, "video_format", OUTPUT_SOURCE)
        try:
            quality = int(self.quality)
        except (TypeError, ValueError):
            quality = VIDEO_QUALITY_AUTO
        if not 0 <= quality <= VIDEO_QUALITY_MAX:
            quality = VIDEO_QUALITY_AUTO
        object.__setattr__(self, "quality", quality)
        if self.pad_color not in PAD_COLORS:
            object.__setattr__(self, "pad_color", PAD_COLOR_BLACK)
        if self.hardware_encoder not in HW_ENCODERS:
            object.__setattr__(self, "hardware_encoder", HW_ENCODER_AUTO)

    @property
    def canvas_size(self) -> tuple[int, int] | None:
        return OUTPUT_RESOLUTIONS.get(self.resolution)


@dataclass
class WaveformData:
    path: Path
    duration: float
    peaks_per_second: int
    peaks: list[float]
    # 只有带视频流的素材才有值；对齐页用它在导出卡上写「源规格 → 输出规格」。
    video_width: int | None = None
    video_height: int | None = None
    video_fps: float | None = None
    video_codec: str | None = None


@dataclass
class AutoAlignResult:
    target_offset_seconds: float
    media_offset_seconds: float
    confidence: float
    score: float
    second_score: float
    overlap_seconds: float
    search_seconds: float


@dataclass
class AlignmentPreviewProcess:
    ffmpeg_process: subprocess.Popen
    ffplay_process: subprocess.Popen

    def is_running(self) -> bool:
        return self.ffplay_process.poll() is None

    def stop(self) -> None:
        for process in (self.ffplay_process, self.ffmpeg_process):
            if process.poll() is not None:
                continue
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)


def format_offset(seconds: float) -> str:
    sign = "+" if seconds >= 0 else "-"
    return f"{sign}{abs(seconds):.3f}s"


def default_aligned_video_path(video_path: Path) -> Path:
    stem = DEFAULT_ALIGNED_VIDEO_NAME_TEMPLATE.format(video_name=video_path.stem)
    return video_path.with_name(f"{stem}{ALIGNED_VIDEO_EXTENSION}")


def default_aligned_audio_path(audio_path: Path) -> Path:
    stem = DEFAULT_ALIGNED_AUDIO_NAME_TEMPLATE.format(audio_name=audio_path.stem)
    return audio_path.with_name(f"{stem}.wav")


def _build_waveform_command(ffmpeg_path: str, media_path: Path) -> list[str]:
    return [
        ffmpeg_path,
        "-hide_banner",
        "-v",
        "error",
        "-i",
        str(media_path),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        str(WAVEFORM_SAMPLE_RATE),
        "-f",
        "s16le",
        "pipe:1",
    ]


def _format_seconds_for_ffmpeg(seconds: float) -> str:
    text = f"{max(0.0, seconds):.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _preview_input_args(media_path: Path, timeline_offset: float, preview_start: float) -> tuple[list[str], float]:
    source_start = max(0.0, preview_start - timeline_offset)
    preview_delay = max(0.0, timeline_offset - preview_start)
    args: list[str] = []
    if source_start > 0.001:
        args.extend(["-ss", _format_seconds_for_ffmpeg(source_start)])
    args.extend(["-i", str(media_path)])
    return args, preview_delay


def _preview_filter(input_index: int, preview_delay: float, label: str, extra: list[str] | None = None) -> str:
    filters = [f"[{input_index}:a:0]asetpts=PTS-STARTPTS"]
    if preview_delay > 0.001:
        delay_ms = max(0, int(round(preview_delay * 1000)))
        filters.append(f"adelay={delay_ms}:all=1")
    filters.extend(extra or [])
    return ",".join(filters) + f"[{label}]"


def _probe_payload(ffprobe_path: str, media_path: Path) -> dict:
    command = [
        ffprobe_path,
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(media_path),
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        **_build_subprocess_kwargs(),
    )
    if result.returncode != 0:
        raise ProcessingError(SourceMessage(
            "无法读取媒体参数: {name}\n{stderr}",
            name=media_path.name, stderr=result.stderr.strip(),
        ))
    return json.loads(result.stdout or "{}")


def _first_video_stream(payload: dict) -> dict:
    for stream in payload.get("streams", []):
        if stream.get("codec_type") == "video":
            return stream
    raise ProcessingError(SourceMessage("源视频里没有检测到视频流。"))


def _audio_streams(payload: dict) -> list[dict]:
    return [stream for stream in payload.get("streams", []) if stream.get("codec_type") == "audio"]


def _subtitle_streams(payload: dict) -> list[dict]:
    return [stream for stream in payload.get("streams", []) if stream.get("codec_type") == "subtitle"]


def _stream_count(payload: dict, codec_type: str) -> int:
    return sum(1 for stream in payload.get("streams", []) if stream.get("codec_type") == codec_type)


def _duration_from_payload(payload: dict) -> float | None:
    format_info = payload.get("format", {})
    raw_duration = format_info.get("duration")
    if raw_duration not in (None, "", "N/A"):
        try:
            duration = float(raw_duration)
            if duration > 0:
                return duration
        except (TypeError, ValueError):
            pass

    durations: list[float] = []
    for stream in payload.get("streams", []):
        raw_stream_duration = stream.get("duration")
        if raw_stream_duration in (None, "", "N/A"):
            continue
        try:
            duration = float(raw_stream_duration)
        except (TypeError, ValueError):
            continue
        if duration > 0:
            durations.append(duration)

    if durations:
        return max(durations)
    return None


def _parse_fraction(raw_value: str | None, fallback: str = "30") -> str:
    if not raw_value or raw_value == "0/0":
        return fallback
    return raw_value


def _channel_layout(audio_stream: dict) -> str:
    layout = str(audio_stream.get("channel_layout") or "").strip()
    if layout and layout != "unknown":
        return layout

    channels_raw = audio_stream.get("channels")
    try:
        channels = int(channels_raw)
    except (TypeError, ValueError):
        channels = 2
    if channels == 1:
        return "mono"
    if channels == 2:
        return "stereo"
    return f"{channels}c"


def target_video_codec(source_codec: str | None, video_format: str = OUTPUT_SOURCE) -> str:
    """导出用的编码格式：显式选择优先；「跟随」只保留 H.264 / H.265，其余转 H.264。"""
    if video_format in VIDEO_FORMATS:
        return video_format
    codec = str(source_codec or "").lower()
    return codec if codec in VIDEO_FORMATS else VIDEO_FORMAT_H264


def _target_video_codec(video_stream: dict, video_format: str = OUTPUT_SOURCE) -> str:
    return target_video_codec(video_stream.get("codec_name"), video_format)


# ffprobe 报的 H.264 profile 名 → libx264 的 -profile:v 取值。libx264 只认这几个名字，
# 「High 4:4:4 Predictive」这类原样去空格后（high4:4:4predictive）会让编码器打不开。
# Intra / CAVLC 变体归到同色度采样的档次；Baseline 不沿用（会关掉 B 帧等工具），
# Extended 等 libx264 不支持的档次也不传，交给 libx264 按像素格式自选。
_X264_PROFILES = {
    "main": "main",
    "high": "high",
    "high10": "high10",
    "high10intra": "high10",
    "high4:2:2": "high422",
    "high4:2:2intra": "high422",
    "high4:4:4": "high444",
    "high4:4:4predictive": "high444",
    "high4:4:4intra": "high444",
    "cavlc4:4:4": "high444",
    "cavlc4:4:4intra": "high444",
}


def _x264_profile(source_profile: object) -> str | None:
    key = str(source_profile or "").strip().lower().replace(" ", "")
    return _X264_PROFILES.get(key)


def _video_encoding_options(
    video_stream: dict,
    encode_mode: str = ENCODE_MODE_SOFTWARE,
    *,
    video_format: str = OUTPUT_SOURCE,
    quality: int = VIDEO_QUALITY_AUTO,
    hardware_encoder: str = HW_ENCODER_NVENC,
) -> list[str]:
    source_codec = str(video_stream.get("codec_name") or "h264")
    video_codec = _target_video_codec(video_stream, video_format)
    if encode_mode == ENCODE_MODE_HARDWARE:
        return _hardware_encoding_options(video_codec, hardware_encoder, quality)

    video_encoder = COMMON_VIDEO_ENCODERS[video_codec]
    options = ["-c:v", video_encoder]

    if video_encoder == "libx264":
        # 源的 profile 只对同为 H.264 的源有意义：H.265 的 "Main 10"、VP9 的
        # "Profile 0" 交给 libx264 会直接报错。
        profile = _x264_profile(video_stream.get("profile")) if source_codec == "h264" else None
        if profile:
            options.extend(["-profile:v", profile])
    crf = quality if quality >= 0 else DEFAULT_SOFTWARE_QUALITY[video_encoder]
    options.extend(["-preset", "veryfast", "-crf", str(crf)])

    return options


def _hardware_encoding_options(video_codec: str, hardware_encoder: str, quality: int) -> list[str]:
    """一个具体硬件编码器的参数；「自动」还没解析时按 NVENC 处理（旧版行为）。

    都取各编码器最快的一档：对齐导出图的是快，画质靠固定量化参数保证。
    """
    if hardware_encoder not in _HW_ENCODER_NAMES:
        hardware_encoder = HW_ENCODER_NVENC
    codec = video_codec if video_codec in VIDEO_FORMATS else VIDEO_FORMAT_H264
    encoder = _HW_ENCODER_NAMES[hardware_encoder][codec]
    qp = str(quality if quality >= 0 else DEFAULT_HARDWARE_QUALITY)
    if hardware_encoder == HW_ENCODER_QSV:
        # QSV 的 ICQ 只接受 1-51；0 会让 FFmpeg 不走 ICQ。
        return ["-c:v", encoder, "-preset", "veryfast", "-global_quality", str(max(1, int(qp)))]
    if hardware_encoder == HW_ENCODER_AMF:
        options = ["-c:v", encoder, "-quality", "speed", "-rc", "cqp", "-qp_i", qp, "-qp_p", qp]
        if codec == VIDEO_FORMAT_H264:  # hevc_amf 没有 B 帧，也就没有 -qp_b
            options.extend(["-qp_b", qp])
        return options
    if hardware_encoder == HW_ENCODER_VIDEOTOOLBOX:
        # VideoToolbox 没有固定量化参数模式，-q:v 只在 Apple 芯片上可用；按质量值
        # 线性映射到 1-100（越大越好），与其他编码器「越小越清晰」同向。
        level = 100 - round(int(qp) * 99 / VIDEO_QUALITY_MAX)
        return ["-c:v", encoder, "-allow_sw", "0", "-q:v", str(max(1, min(100, level)))]
    return ["-c:v", encoder, "-preset", "p1", "-rc", "constqp", "-qp", qp]


def resolve_hardware_encoder(ffmpeg_path: str, choice: str, video_codec: str) -> str | None:
    """把用户的选择解析成具体编码器；「自动」找不到可用的硬件编码器时返回 None。

    「自动」会在首次使用时跑一次试编码（约一秒，结果缓存到磁盘），只能在后台线程调用。
    """
    if choice in _HW_ENCODER_NAMES:
        return choice
    from krok_helper.subtitle_render.engine.export import encoder_probe, encoder_select

    codec = video_codec if video_codec in VIDEO_FORMATS else VIDEO_FORMAT_H264
    encoder_probe.present_gpus()  # 先认出独立显卡，自动顺序才会把它排在核显前面
    encoder_select.auto_encoder_probes(ffmpeg_path, codec, run=True)
    mode = encoder_select.resolve_encoder_mode(ffmpeg_path, encoder_select.ENCODER_AUTO, codec)
    return {
        encoder_select.ENCODER_NVENC: HW_ENCODER_NVENC,
        encoder_select.ENCODER_QSV: HW_ENCODER_QSV,
        encoder_select.ENCODER_AMF_CQP: HW_ENCODER_AMF,
        encoder_select.ENCODER_AMF_QVBR: HW_ENCODER_AMF,
        encoder_select.ENCODER_VIDEOTOOLBOX: HW_ENCODER_VIDEOTOOLBOX,
    }.get(mode)


def describe_output_spec(output: AlignedVideoOutput) -> tuple[str, str]:
    """把输出规格写成 ``("1920×1080", "60")``；保持原样的那一项为空串。"""
    size = output.canvas_size
    size_text = f"{size[0]}×{size[1]}" if size is not None else ""
    fps_text = output.frame_rate if output.frame_rate in OUTPUT_FRAME_RATES else ""
    return size_text, fps_text


def _is_lossless_audio_codec(audio_codec: str) -> bool:
    return audio_codec.startswith("pcm_") or audio_codec in LOSSLESS_AUDIO_CODECS


def _select_audio_encoder(audio_stream: dict, output_path: Path | None = None) -> str:
    audio_codec = str(audio_stream.get("codec_name") or "aac").lower()
    output_suffix = output_path.suffix.lower() if output_path is not None else ""

    if _is_lossless_audio_codec(audio_codec):
        if output_suffix in MP4_COMPATIBLE_EXTENSIONS:
            return "aac"
        if output_suffix in MATROSKA_EXTENSIONS:
            return "flac"

    return COMMON_AUDIO_ENCODERS.get(audio_codec, "aac")


def _audio_encoding_options(
    audio_stream: dict,
    stream_index: int | None = None,
    output_path: Path | None = None,
) -> list[str]:
    audio_encoder = _select_audio_encoder(audio_stream, output_path)
    suffix = "" if stream_index is None else f":a:{stream_index}"
    options = [f"-c:a{suffix}", audio_encoder]
    source_audio_codec = str(audio_stream.get("codec_name") or "aac").lower()

    sample_rate = audio_stream.get("sample_rate")
    if sample_rate:
        options.extend([f"-ar:a{suffix}", str(sample_rate)])
    channels = audio_stream.get("channels")
    if channels:
        options.extend([f"-ac:a{suffix}", str(channels)])
    bit_rate = audio_stream.get("bit_rate")
    # 无损源（WAV/FLAC…）的 bit_rate 是 PCM 码率（24 bit 双声道 48 kHz 就有 2304 kb/s），
    # 照抄给 AAC 只会被 FFmpeg 截到上限；先按无损转 MP4 的固定码率处理。
    if (
        audio_encoder == "aac"
        and output_path is not None
        and output_path.suffix.lower() in MP4_COMPATIBLE_EXTENSIONS
        and _is_lossless_audio_codec(source_audio_codec)
    ):
        options.extend([f"-b:a{suffix}", AAC_BITRATE_FOR_LOSSLESS_MP4])
    elif bit_rate and audio_encoder in {"aac", "libmp3lame", "libopus", "libvorbis"}:
        options.extend([f"-b:a{suffix}", str(bit_rate)])

    return options


def _samples_from_pcm(raw: bytes) -> array.array:
    samples = array.array("h")
    if raw:
        samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def _build_peaks(samples: array.array, window_size: int) -> list[float]:
    peaks: list[float] = []
    max_sample = 32768.0
    for start in range(0, len(samples), window_size):
        window = samples[start : start + window_size]
        peak = max((abs(value) for value in window), default=0)
        peaks.append(min(1.0, peak / max_sample))
    return peaks


def _smooth_values(values: list[float], radius: int = 2) -> list[float]:
    if not values:
        return []
    smoothed: list[float] = []
    for index in range(len(values)):
        start = max(0, index - radius)
        end = min(len(values), index + radius + 1)
        smoothed.append(sum(values[start:end]) / max(1, end - start))
    return smoothed


def _normalize_envelope(values: list[float]) -> list[float]:
    smoothed = _smooth_values(values)
    if not smoothed:
        return []

    mean = sum(smoothed) / len(smoothed)
    centered = [value - mean for value in smoothed]
    energy = sum(value * value for value in centered)
    if energy <= 1e-9:
        return []
    scale = energy ** 0.5
    return [value / scale for value in centered]


def _correlation_score(reference: list[float], target: list[float], offset_steps: int) -> tuple[float, int]:
    reference_start = max(0, offset_steps)
    target_start = max(0, -offset_steps)
    overlap = min(len(reference) - reference_start, len(target) - target_start)
    if overlap <= 0:
        return -1.0, 0

    score = 0.0
    for index in range(overlap):
        score += reference[reference_start + index] * target[target_start + index]
    return score, overlap


def _slice_waveform_peaks(
    waveform: WaveformData,
    start_seconds: float,
) -> tuple[list[float], float]:
    start_seconds = max(0.0, start_seconds)
    if start_seconds >= waveform.duration:
        return [], 0.0

    start_index = max(0, int(start_seconds * waveform.peaks_per_second))
    sliced = waveform.peaks[start_index:]
    duration = max(0.0, waveform.duration - start_seconds)
    return sliced, duration


def estimate_waveform_alignment(
    video_waveform: WaveformData,
    audio_waveform: WaveformData,
    *,
    target_track: str,
    search_seconds: float = AUTO_ALIGN_SEARCH_SECONDS,
    video_start_seconds: float = 0.0,
    audio_start_seconds: float = 0.0,
) -> AutoAlignResult:
    if not video_waveform.peaks or not audio_waveform.peaks:
        raise ProcessingError(SourceMessage("没有可用于自动对齐的波形数据。"))

    peaks_per_second = min(video_waveform.peaks_per_second, audio_waveform.peaks_per_second)
    if peaks_per_second <= 0:
        raise ProcessingError(SourceMessage("波形分辨率无效，无法自动对齐。"))
    if video_waveform.peaks_per_second != audio_waveform.peaks_per_second:
        raise ProcessingError(SourceMessage("两条波形的分辨率不一致，无法自动对齐。"))

    sliced_video_peaks, sliced_video_duration = _slice_waveform_peaks(video_waveform, video_start_seconds)
    sliced_audio_peaks, sliced_audio_duration = _slice_waveform_peaks(audio_waveform, audio_start_seconds)
    reference = _normalize_envelope(sliced_audio_peaks)
    target = _normalize_envelope(sliced_video_peaks)
    if not reference or not target:
        raise ProcessingError(SourceMessage("波形能量变化太少，无法自动对齐。"))

    max_offset_steps = max(1, int(round(search_seconds * peaks_per_second)))
    min_overlap_steps = max(
        1,
        int(round(min(10.0, min(sliced_video_duration, sliced_audio_duration) * 0.25) * peaks_per_second)),
    )
    best_offset_steps = 0
    best_score = -1.0
    second_score = -1.0
    best_overlap = 0
    exclusion_steps = max(1, int(round(0.5 * peaks_per_second)))

    for offset_steps in range(-max_offset_steps, max_offset_steps + 1):
        score, overlap = _correlation_score(reference, target, offset_steps)
        if overlap < min_overlap_steps:
            continue
        if score > best_score:
            if abs(offset_steps - best_offset_steps) > exclusion_steps:
                second_score = best_score
            best_score = score
            best_offset_steps = offset_steps
            best_overlap = overlap
        elif abs(offset_steps - best_offset_steps) > exclusion_steps and score > second_score:
            second_score = score

    if best_score <= -1.0 or best_overlap <= 0:
        raise ProcessingError(SourceMessage("未能在搜索范围内找到可靠的自动对齐位置。"))

    delta_media_offset_seconds = best_offset_steps / peaks_per_second
    current_media_offset_seconds = audio_start_seconds - video_start_seconds
    media_offset_seconds = current_media_offset_seconds + delta_media_offset_seconds
    target_offset_seconds = media_offset_seconds if target_track == "video" else -media_offset_seconds
    separation = max(0.0, best_score - max(second_score, 0.0))
    confidence = max(0.0, min(1.0, best_score * 0.75 + separation * 0.5))

    return AutoAlignResult(
        target_offset_seconds=target_offset_seconds,
        media_offset_seconds=media_offset_seconds,
        confidence=confidence,
        score=best_score,
        second_score=max(second_score, 0.0),
        overlap_seconds=best_overlap / peaks_per_second,
        search_seconds=search_seconds,
    )


def extract_waveform(
    media_path: Path,
    ffmpeg_dir: Path | None,
    logger: Logger,
    *,
    label: str,
) -> WaveformData:
    ffmpeg_path = find_tool("ffmpeg.exe", ffmpeg_dir)
    ffprobe_path = find_tool("ffprobe.exe", ffmpeg_dir)
    info = probe_media(ffprobe_path, media_path)
    if info.audio_streams == 0:
        raise ProcessingError(SourceMessage("{label} 里没有检测到音频流。", label=label))

    logger(SourceMessage("正在生成 {label} 波形: {name}", label=label, name=media_path.name))
    result = subprocess.run(
        _build_waveform_command(ffmpeg_path, media_path),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        **_build_subprocess_kwargs(),
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise ProcessingError(SourceMessage(
            "{label} 波形生成失败: {name}\n{stderr}",
            label=label, name=media_path.name, stderr=stderr,
        ))

    samples = _samples_from_pcm(result.stdout)
    if not samples:
        raise ProcessingError(SourceMessage("{label} 没有可用于绘制波形的音频采样。", label=label))

    window_size = max(1, WAVEFORM_SAMPLE_RATE // WAVEFORM_PEAKS_PER_SECOND)
    peaks = _build_peaks(samples, window_size)
    duration = info.duration or (len(samples) / WAVEFORM_SAMPLE_RATE)
    logger(SourceMessage(
        "{label} 波形完成: {count} 个峰值点，时长 {duration:.3f}s",
        label=label, count=len(peaks), duration=duration,
    ))
    return WaveformData(
        path=media_path,
        duration=duration,
        peaks_per_second=WAVEFORM_PEAKS_PER_SECOND,
        peaks=peaks,
        video_width=info.video_width,
        video_height=info.video_height,
        video_fps=info.video_fps,
        video_codec=info.video_codec,
    )


def _raise_if_export_cancelled(should_cancel: Callable[[], bool] | None) -> None:
    if should_cancel is not None and should_cancel():
        raise ExportCancelled(SourceMessage("已停止导出。"))


def _remove_incomplete_output(output_path: Path, logger: Logger) -> None:
    if not output_path.exists():
        return
    try:
        output_path.unlink()
        logger(SourceMessage("已清理未完成的输出文件: {output_path}", output_path=output_path))
    except OSError as exc:
        logger(SourceMessage(
            "清理未完成的输出文件失败: {output_path} ({exc})",
            output_path=output_path, exc=exception_message(exc),
        ))


def export_aligned_audio(
    audio_path: Path,
    output_path: Path,
    offset_seconds: float,
    ffmpeg_dir: Path | None,
    logger: Logger,
    *,
    should_cancel: Callable[[], bool] | None = None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None = None,
    gain_plan: GainPlan = NO_GAIN,
) -> Path:
    _raise_if_export_cancelled(should_cancel)
    ffmpeg_path = find_tool("ffmpeg.exe", ffmpeg_dir)
    ffprobe_path = find_tool("ffprobe.exe", ffmpeg_dir)
    media_info = probe_media(ffprobe_path, audio_path)
    source_payload = _probe_payload(ffprobe_path, audio_path)
    if media_info.audio_streams == 0:
        raise ProcessingError(SourceMessage("原唱音源里没有检测到音频流: {name}", name=audio_path.name))

    if output_path.suffix.lower() != ".wav":
        output_path = output_path.with_suffix(".wav")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    logger(SourceMessage("导出对齐音频: {name}", name=output_path.name))
    logger(SourceMessage("原唱音源偏移: {offset}", offset=format_offset(offset_seconds)))
    if offset_seconds < 0:
        logger(SourceMessage("处理方式: 裁掉原唱音源开头 {seconds:.3f}s", seconds=abs(offset_seconds)))
    elif offset_seconds > 0:
        logger(SourceMessage("处理方式: 给原唱音源前面补 {offset_seconds:.3f}s 静音", offset_seconds=offset_seconds))
    else:
        logger(SourceMessage("处理方式: 不改变时间轴，仅按目标格式重新封装"))
    logger(SourceMessage("音频格式: 导出 WAV PCM，保留未压缩音频形态"))
    loudness_message = describe_plan(gain_plan)
    if loudness_message is not None:
        logger(loudness_message)

    try:
        run_command(
            build_aligned_audio_command(
                ffmpeg_path=ffmpeg_path,
                audio_path=audio_path,
                output_path=output_path,
                offset_seconds=offset_seconds,
                source_payload=source_payload,
                gain_plan=gain_plan,
            ),
            logger,
            should_cancel=should_cancel,
            on_process_started=on_process_started,
        )
    except ExportCancelled:
        _remove_incomplete_output(output_path, logger)
        raise
    except ProcessingError as exc:
        raise ProcessingError(SourceMessage(
            "导出对齐音频失败: {name}\n{exc}",
            name=output_path.name, exc=exception_message(exc),
        )) from exc

    if not output_path.is_file() or os.path.getsize(output_path) == 0:
        raise ProcessingError(SourceMessage("导出失败，未生成有效文件: {output_path}", output_path=output_path))

    logger(SourceMessage("对齐音频导出完成: {output_path}", output_path=output_path))
    return output_path


def build_aligned_audio_command(
    ffmpeg_path: str,
    audio_path: Path,
    output_path: Path,
    offset_seconds: float,
    *,
    source_payload: dict | None = None,
    gain_plan: GainPlan = NO_GAIN,
) -> list[str]:
    if output_path.suffix.lower() != ".wav":
        output_path = output_path.with_suffix(".wav")

    command = [ffmpeg_path, "-y", "-hide_banner"]
    if offset_seconds < 0:
        command.extend(["-ss", f"{abs(offset_seconds):.6f}"])

    command.extend(
        [
            "-i",
            str(audio_path),
            "-map",
            "0:a:0",
            "-vn",
            "-sn",
            "-dn",
        ]
    )

    audio_filters: list[str] = []
    if offset_seconds > 0:
        delay_ms = max(0, int(round(offset_seconds * 1000)))
        audio_filters.append(f"adelay={delay_ms}:all=1")
    loudness_filters = gain_filters(gain_plan) if gain_plan.adjusted_track == TRACK_AUDIO else []
    audio_filters.extend(loudness_filters)

    audio_streams = _audio_streams(source_payload) if source_payload is not None else []
    first_audio_stream = audio_streams[0] if audio_streams else {}
    source_codec = str(first_audio_stream.get("codec_name") or "").lower()
    sample_format = str(first_audio_stream.get("sample_fmt") or "").lower()
    sample_bits = str(
        first_audio_stream.get("bits_per_raw_sample")
        or first_audio_stream.get("bits_per_sample")
        or ""
    ).lower()
    pcm_codec = "pcm_s16le"
    if "dbl" in sample_format or "pcm_f64" in source_codec or sample_bits == "64":
        pcm_codec = "pcm_f64le"
    elif "flt" in sample_format or "pcm_f32" in source_codec:
        pcm_codec = "pcm_f32le"
    elif sample_bits == "24" or "s24" in sample_format:
        pcm_codec = "pcm_s24le"
    elif sample_bits == "32" or "s32" in sample_format:
        pcm_codec = "pcm_s32le"
    elif sample_bits == "8" or "u8" in sample_format:
        pcm_codec = "pcm_u8"
    if loudness_filters and pcm_codec in {"pcm_s16le", "pcm_u8"}:
        # 增益在浮点里算，回到 16/8 bit 时加三角抖动，避免截断失真。
        sample_fmt = "s16" if pcm_codec == "pcm_s16le" else "u8"
        audio_filters.append(f"aresample=osf={sample_fmt}:dither_method=triangular")
    if audio_filters:
        command.extend(["-af", ",".join(audio_filters)])
    command.extend(["-c:a", pcm_codec])

    sample_rate = first_audio_stream.get("sample_rate")
    if sample_rate:
        command.extend(["-ar", str(sample_rate)])
    channels = first_audio_stream.get("channels")
    if channels:
        command.extend(["-ac", str(channels)])

    command.extend(["-f", "wav"])
    command.append(str(output_path))
    return command


def export_aligned_video_v2(
    video_path: Path,
    audio_path: Path,
    output_path: Path,
    offset_seconds: float,
    ffmpeg_dir: Path | None,
    logger: Logger,
    *,
    should_cancel: Callable[[], bool] | None = None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None = None,
    encode_mode: str = ENCODE_MODE_SOFTWARE,
    lead_fill_color: str = LEAD_FILL_BLACK,
    output: AlignedVideoOutput | None = None,
    output_duration_seconds: float | None = None,
    use_source_video_audio: bool = False,
    gain_plan: GainPlan = NO_GAIN,
) -> Path:
    _raise_if_export_cancelled(should_cancel)
    output = output or AlignedVideoOutput()
    if encode_mode not in {ENCODE_MODE_SOFTWARE, ENCODE_MODE_HARDWARE}:
        encode_mode = ENCODE_MODE_SOFTWARE

    ffmpeg_path = find_tool("ffmpeg.exe", ffmpeg_dir)
    ffprobe_path = find_tool("ffprobe.exe", ffmpeg_dir)
    video_info = probe_media(ffprobe_path, video_path)
    source_payload = _probe_payload(ffprobe_path, video_path)
    audio_info = probe_media(ffprobe_path, audio_path)
    audio_payload = _probe_payload(ffprobe_path, audio_path)
    if video_info.video_streams == 0:
        raise ProcessingError(SourceMessage(
            "Subtitle video has no video stream: {name}",
            name=video_path.name,
        ))
    if audio_info.audio_streams == 0:
        raise ProcessingError(SourceMessage("Source audio has no audio stream: {name}", name=audio_path.name))
    if use_source_video_audio and video_info.audio_streams == 0:
        raise ProcessingError(SourceMessage(
            "Source video has no audio stream to keep: {name}",
            name=video_path.name,
        ))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    _raise_if_export_cancelled(should_cancel)

    logger(SourceMessage("Export aligned video: {name}", name=output_path.name))
    logger(SourceMessage("Subtitle video offset: {offset}", offset=format_offset(offset_seconds)))
    if use_source_video_audio:
        logger(SourceMessage("Keep audio track from trimmed subtitle video"))
    else:
        logger(SourceMessage("Replace audio track with: {name}", name=audio_path.name))
    loudness_message = describe_plan(gain_plan)
    if loudness_message is not None:
        logger(loudness_message)
    if offset_seconds > 0:
        logger(SourceMessage(
            "Lead-in fill mode: {mode}",
            mode=SourceMessage(_lead_fill_label(lead_fill_color)),
        ))
    size_text, fps_text = describe_output_spec(output)
    if size_text:
        logger(SourceMessage(
            "视频输出: 缩放到 {size}，比例不同时补{pad}",
            size=size_text, pad=SourceMessage("黑边" if output.pad_color == PAD_COLOR_BLACK else "白边"),
        ))
    if fps_text:
        logger(SourceMessage("视频输出: 帧率转换为 {fps} fps", fps=fps_text))
    if output_duration_seconds is not None:
        logger(SourceMessage(
            "视频尾部裁剪: 输出时长限制为 {output_duration_seconds:.3f}s",
            output_duration_seconds=output_duration_seconds,
        ))
    if offset_seconds < 0:
        logger(SourceMessage("处理方式: 裁掉字幕视频开头 {seconds:.3f}s，并重编码导出", seconds=abs(offset_seconds)))
    elif offset_seconds > 0:
        logger(SourceMessage(
            "处理方式: 给字幕视频前面补 {offset_seconds:.3f}s {lead_fill_color} 前导画面，并重编码导出",
            offset_seconds=offset_seconds, lead_fill_color=lead_fill_color,
        ))
    else:
        logger(SourceMessage("处理方式: 不改时间轴，直接重编码导出视频"))

    video_stream = _first_video_stream(source_payload)
    video_codec = _target_video_codec(video_stream, output.video_format)
    frame_rate = output.frame_rate if output.frame_rate in OUTPUT_FRAME_RATES else _parse_fraction(
        video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate")
    )
    audio_streams = _audio_streams(audio_payload)
    source_video_audio_streams = _audio_streams(source_payload)
    output_audio_streams = source_video_audio_streams if use_source_video_audio else audio_streams
    audio_codec = str(output_audio_streams[0].get("codec_name") or "aac") if output_audio_streams else "none"
    if encode_mode == ENCODE_MODE_HARDWARE:
        hardware_encoder = resolve_hardware_encoder(ffmpeg_path, output.hardware_encoder, video_codec)
        if hardware_encoder is None:
            logger(SourceMessage("没有检测到可用的硬件编码器，改用软编"))
            encode_mode = ENCODE_MODE_SOFTWARE
        else:
            logger(SourceMessage(
                "硬件编码器: {encoder}{auto}",
                encoder=HW_ENCODER_LABELS[hardware_encoder],
                auto=SourceMessage("（自动选择）") if output.hardware_encoder == HW_ENCODER_AUTO else "",
            ))
            output = replace(output, hardware_encoder=hardware_encoder)
    encode_label = "硬编快速" if encode_mode == ENCODE_MODE_HARDWARE else "软编省空间"
    logger(SourceMessage(
        "重编码策略: 使用滤镜处理时间轴，编码模式={encode_label}，video={video_codec}, fps={frame_rate}, audio={audio_codec}",
        encode_label=SourceMessage(encode_label), video_codec=video_codec, frame_rate=frame_rate,
        audio_codec=audio_codec,
    ))

    command = build_aligned_video_command(
        ffmpeg_path=ffmpeg_path,
        video_path=video_path,
        audio_path=audio_path,
        output_path=output_path,
        offset_seconds=offset_seconds,
        source_payload=source_payload,
        audio_payload=audio_payload,
        encode_mode=encode_mode,
        lead_fill_color=lead_fill_color,
        output=output,
        output_duration_seconds=output_duration_seconds,
        use_source_video_audio=use_source_video_audio,
        gain_plan=gain_plan,
    )
    try:
        run_command(
            command,
            logger,
            should_cancel=should_cancel,
            on_process_started=on_process_started,
        )
    except ProcessingError as exc:
        if encode_mode == ENCODE_MODE_HARDWARE:
            logger(SourceMessage("硬编失败，自动改用软编重试: {exc}", exc=exception_message(exc)))
            fallback_command = build_aligned_video_command(
                ffmpeg_path=ffmpeg_path,
                video_path=video_path,
                audio_path=audio_path,
                output_path=output_path,
                offset_seconds=offset_seconds,
                source_payload=source_payload,
                audio_payload=audio_payload,
                encode_mode=ENCODE_MODE_SOFTWARE,
                lead_fill_color=lead_fill_color,
                output=output,
                output_duration_seconds=output_duration_seconds,
                use_source_video_audio=use_source_video_audio,
                gain_plan=gain_plan,
            )
            try:
                run_command(
                    fallback_command,
                    logger,
                    should_cancel=should_cancel,
                    on_process_started=on_process_started,
                )
            except ProcessingError as fallback_exc:
                raise ProcessingError(
                    SourceMessage("导出对齐视频失败: {name}\n{exc}", name=output_path.name, exc=exception_message(fallback_exc))
                ) from fallback_exc
        else:
            raise ProcessingError(SourceMessage(
                "导出对齐视频失败: {name}\n{exc}",
                name=output_path.name, exc=exception_message(exc),
            )) from exc

    if not output_path.is_file() or os.path.getsize(output_path) == 0:
        raise ProcessingError(SourceMessage("导出失败，未生成有效文件: {output_path}", output_path=output_path))

    logger(SourceMessage("对齐视频导出完成: {output_path}", output_path=output_path))
    return output_path


def build_alignment_preview_command(
    ffmpeg_path: str,
    video_path: Path,
    audio_path: Path,
    offset_seconds: float,
    *,
    target_track: str,
    preview_start_seconds: float = 0.0,
    gain_plan: GainPlan = NO_GAIN,
    solo_track: str | None = None,
) -> list[str]:
    """两条音轨混在一起试听；``solo_track`` 为 ``"video"`` / ``"audio"`` 时只放那一条。

    ``gain_plan`` 只作用在它的 ``adjusted_track`` 上，与导出同口径。
    """
    preview_start_seconds = max(0.0, preview_start_seconds)
    video_offset = offset_seconds if target_track == "video" else 0.0
    audio_offset = offset_seconds if target_track == "audio" else 0.0
    video_args, video_delay = _preview_input_args(video_path, video_offset, preview_start_seconds)
    audio_args, audio_delay = _preview_input_args(audio_path, audio_offset, preview_start_seconds)
    filters = gain_filters(gain_plan)
    video_extra = filters if gain_plan.adjusted_track == TRACK_VIDEO else []
    audio_extra = filters if gain_plan.adjusted_track == TRACK_AUDIO else []
    if solo_track == TRACK_VIDEO:
        input_args = video_args
        # 单放时音量与两轨混合的整体音量相当（amix 先按输入数平分，再乘 0.5）。
        filter_graph = _preview_filter(0, video_delay, "solo", video_extra) + ";[solo]volume=0.5[out]"
    elif solo_track == TRACK_AUDIO:
        input_args = audio_args
        filter_graph = _preview_filter(0, audio_delay, "solo", audio_extra) + ";[solo]volume=0.5[out]"
    else:
        input_args = [*video_args, *audio_args]
        filter_graph = ";".join(
            [
                _preview_filter(0, video_delay, "video_preview", video_extra),
                _preview_filter(1, audio_delay, "audio_preview", audio_extra),
                "[video_preview][audio_preview]amix=inputs=2:duration=longest:dropout_transition=0,volume=0.5[out]",
            ]
        )

    return [
        ffmpeg_path,
        "-hide_banner",
        "-v",
        "error",
        *input_args,
        "-filter_complex",
        filter_graph,
        "-map",
        "[out]",
        "-vn",
        "-sn",
        "-dn",
        "-f",
        "wav",
        "pipe:1",
    ]


def start_alignment_preview(
    video_path: Path,
    audio_path: Path,
    offset_seconds: float,
    ffmpeg_dir: Path | None,
    logger: Logger,
    *,
    target_track: str,
    preview_start_seconds: float = 0.0,
) -> AlignmentPreviewProcess:
    ffmpeg_path = find_tool("ffmpeg.exe", ffmpeg_dir)
    ffplay_path = find_tool("ffplay.exe", ffmpeg_dir)
    moving_label = "字幕视频音轨" if target_track == "video" else "原唱音源"
    logger(SourceMessage(
        "播放预览: 从 {preview_start_seconds:.3f}s 开始，{moving_label}偏移 {offset}",
        preview_start_seconds=preview_start_seconds, moving_label=SourceMessage(moving_label),
        offset=format_offset(offset_seconds),
    ))
    logger(SourceMessage("预览混音: 字幕视频音轨 + 原唱音源"))

    ffmpeg_command = build_alignment_preview_command(
        ffmpeg_path=ffmpeg_path,
        video_path=video_path,
        audio_path=audio_path,
        offset_seconds=offset_seconds,
        target_track=target_track,
        preview_start_seconds=preview_start_seconds,
    )
    ffplay_command = [
        ffplay_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nodisp",
        "-autoexit",
        "-i",
        "pipe:0",
    ]

    ffmpeg_process = subprocess.Popen(
        ffmpeg_command,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        **_build_subprocess_kwargs(),
    )
    assert ffmpeg_process.stdout is not None
    try:
        ffplay_process = subprocess.Popen(
            ffplay_command,
            stdin=ffmpeg_process.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **_build_subprocess_kwargs(),
        )
    except Exception:
        ffmpeg_process.terminate()
        raise
    finally:
        ffmpeg_process.stdout.close()

    return AlignmentPreviewProcess(
        ffmpeg_process=ffmpeg_process,
        ffplay_process=ffplay_process,
    )


def build_aligned_video_command(
    ffmpeg_path: str,
    video_path: Path,
    audio_path: Path,
    output_path: Path,
    offset_seconds: float,
    *,
    source_payload: dict | None = None,
    audio_payload: dict | None = None,
    encode_mode: str = ENCODE_MODE_SOFTWARE,
    lead_fill_color: str = LEAD_FILL_BLACK,
    output: AlignedVideoOutput | None = None,
    output_duration_seconds: float | None = None,
    use_source_video_audio: bool = False,
    gain_plan: GainPlan = NO_GAIN,
) -> list[str]:
    output = output or AlignedVideoOutput()
    command = [
        ffmpeg_path,
        "-y",
        "-hide_banner",
    ]
    if output_duration_seconds is not None:
        output_duration_seconds = max(0.001, output_duration_seconds)
    if offset_seconds < 0:
        command.extend(["-ss", f"{abs(offset_seconds):.6f}"])

    video_stream = _first_video_stream(source_payload) if source_payload is not None else {}
    audio_source_payload = source_payload if use_source_video_audio else audio_payload
    audio_streams = _audio_streams(audio_source_payload) if audio_source_payload is not None else []
    first_audio_stream = audio_streams[0] if audio_streams else {}
    frame_rate = _parse_fraction(video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate"))
    target_frame_rate = output.frame_rate if output.frame_rate in OUTPUT_FRAME_RATES else frame_rate
    pixel_format = str(video_stream.get("pix_fmt") or "yuv420p")

    subtitle_input_index = 0
    if offset_seconds > 0:
        subtitle_input_index = 1
        command.extend(
            [
                "-i",
                str(video_path),
                "-itsoffset",
                f"{offset_seconds:.6f}",
                "-i",
                str(video_path),
            ]
        )
        if lead_fill_color == LEAD_FILL_FREEZE:
            video_filter = (
                f"[0:v:0]tpad=start_duration={offset_seconds:.6f}:start_mode=clone,"
                "setpts=PTS-STARTPTS"
            )
        else:
            video_filter = (
                f"[0:v:0]tpad=start_duration={offset_seconds:.6f}:start_mode=add:color={lead_fill_color},"
                "setpts=PTS-STARTPTS"
            )
    else:
        command.extend(["-i", str(video_path)])
        video_filter = "[0:v:0]setpts=PTS-STARTPTS"
    if not use_source_video_audio:
        command.extend(["-i", str(audio_path)])

    canvas = output.canvas_size
    if canvas is not None:
        width, height = canvas
        video_filter += (
            f",scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color={output.pad_color}"
        )
    video_filter += f",fps=fps={target_frame_rate}[v]"
    filters = [video_filter]
    maps = ["-map", "[v]"]
    output_track = TRACK_VIDEO if use_source_video_audio else TRACK_AUDIO
    loudness_filters = gain_filters(gain_plan) if gain_plan.adjusted_track == output_track else []
    if use_source_video_audio:
        audio_input_index = 0
        audio_filter = f"[{audio_input_index}:a:0]asetpts=PTS-STARTPTS"
        if offset_seconds > 0:
            delay_ms = max(0, int(round(offset_seconds * 1000)))
            audio_filter += f",adelay={delay_ms}:all=1"
    else:
        audio_input_index = subtitle_input_index + 1
        audio_filter = f"[{audio_input_index}:a:0]asetpts=PTS-STARTPTS"
    for loudness_filter in loudness_filters:
        audio_filter += f",{loudness_filter}"
    audio_filter += "[a]"
    filters.append(audio_filter)
    maps.extend(["-map", "[a]"])

    command.extend(
        [
            "-filter_complex",
            ";".join(filters),
        ]
    )
    if output_duration_seconds is not None:
        command.extend(["-t", f"{output_duration_seconds:.6f}"])
    command.extend(
        [
            *maps,
            "-map",
            f"{subtitle_input_index}:s?",
            "-map",
            f"{subtitle_input_index}:d?",
            "-map",
            f"{subtitle_input_index}:t?",
            "-map_metadata",
            "0",
        ]
    )
    command.extend(_video_encoding_options(
        video_stream, encode_mode, video_format=output.video_format, quality=output.quality,
        hardware_encoder=output.hardware_encoder,
    ))
    command.extend(["-pix_fmt", pixel_format, "-r", target_frame_rate])
    command.extend(_audio_encoding_options(first_audio_stream, output_path=output_path))
    command.extend(["-c:s", "copy", "-c:d", "copy", "-c:t", "copy", str(output_path)])
    return command


def export_aligned_video(
    video_path: Path,
    audio_path: Path,
    output_path: Path,
    offset_seconds: float,
    ffmpeg_dir: Path | None,
    logger: Logger,
    *,
    should_cancel: Callable[[], bool] | None = None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None = None,
    encode_mode: str = ENCODE_MODE_SOFTWARE,
    lead_fill_color: str = LEAD_FILL_BLACK,
    output: AlignedVideoOutput | None = None,
    output_duration_seconds: float | None = None,
    use_source_video_audio: bool = False,
    gain_plan: GainPlan = NO_GAIN,
) -> Path:
    return export_aligned_video_v2(
        video_path=video_path,
        audio_path=audio_path,
        output_path=output_path,
        offset_seconds=offset_seconds,
        ffmpeg_dir=ffmpeg_dir,
        logger=logger,
        should_cancel=should_cancel,
        on_process_started=on_process_started,
        encode_mode=encode_mode,
        lead_fill_color=lead_fill_color,
        output=output,
        output_duration_seconds=output_duration_seconds,
        use_source_video_audio=use_source_video_audio,
        gain_plan=gain_plan,
    )
