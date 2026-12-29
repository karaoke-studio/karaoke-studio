from __future__ import annotations

import math
import os
import re
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from string import Formatter
from tempfile import TemporaryDirectory
from typing import Callable, Sequence

from krok_helper.config import DURATION_WARNING_SECONDS, MIN_HIRES_BITS, MIN_HIRES_SAMPLE_RATE
from krok_helper.errors import ExportCancelled, ProcessingError
from krok_helper.messages import SourceMessage, exception_message
from krok_helper.ffmpeg import describe_tool_source, find_tool, probe_media, run_command
from krok_helper.models import MediaInfo
from krok_helper.types import Logger


OUTPUT_NAME_MODE_FIXED = "fixed"
OUTPUT_NAME_MODE_TEMPLATE = "template"
OUTPUT_NAME_MODE_VIDEO_NAME = "video_name"
DEFAULT_ON_NAME_TEMPLATE = "{video_name}_on"
DEFAULT_OFF_NAME_TEMPLATE = "{video_name}_off"
DEFAULT_MULTI_NAME_TEMPLATE = "{video_name}_multi"
MULTI_FORMATS = ("mkv", "mp4")
#: 模板可用的占位符。``audio_name`` 是这一条音频自己的文件名（不含扩展名），
#: 放多条伴奏时用它区分各自的输出。
SUPPORTED_TEMPLATE_FIELDS = {"video_name", "audio_name"}
WINDOWS_INVALID_FILENAME_CHARS = '<>:"/\\|?*'
FORMATTER = Formatter()
_KEY_SUFFIX = re.compile(r"(_[+-]\d{1,2}key)(?: \(\d+\))?$")


@dataclass(frozen=True)
class AudioTrack:
    path: Path
    title: str
    is_default: bool = False


def flac_track_title(name: str, info: MediaInfo) -> str:
    """只使用最终编码文件里可核实的规格，s32 不代表 FLAC 一定是 32 位。"""
    specs = []
    if info.audio_bits_per_sample:
        specs.append(f"{info.audio_bits_per_sample}bit")
    if info.sample_rate:
        specs.append(f"{info.sample_rate}Hz")
    suffix = " " + "/".join(specs) if specs else ""
    return f"{name} (FLAC{suffix})"


def validate_hires_tracks(info: MediaInfo, expected: int) -> None:
    """校验封装后的每条音轨。无法确认规格的成片也不能作为 Hi-Res 交付。"""
    if len(info.audio_tracks) != expected:
        raise ProcessingError(SourceMessage(
            "Hi-Res 音轨数量不符，应有 {expected} 条，实际检测到 {actual} 条。",
            expected=expected, actual=len(info.audio_tracks),
        ))
    for index, track in enumerate(info.audio_tracks, 1):
        if (
            track.codec != "flac" or track.channels != 2
            or (track.sample_rate or 0) < MIN_HIRES_SAMPLE_RATE
            or (track.bits_per_sample or 0) < MIN_HIRES_BITS
        ):
            unknown = SourceMessage("未知")
            raise ProcessingError(SourceMessage(
                "第 {index} 条音轨未通过 Hi-Res 校验。需要立体声 FLAC，至少 {min_bits} bit、{min_rate} Hz。"
                "检测结果为 {codec}，{channels} 声道，{bits} bit，{rate} Hz。",
                index=index, min_bits=MIN_HIRES_BITS, min_rate=MIN_HIRES_SAMPLE_RATE,
                codec=track.codec.upper() if track.codec else unknown,
                channels=track.channels or unknown, bits=track.bits_per_sample or unknown,
                rate=track.sample_rate or unknown,
            ))


def key_suffix(semitones: int) -> str:
    """升降调音频的文件名后缀，例如 ``_+2key``。"""
    return f"_{semitones:+d}key"


def audio_key_suffix(audio_path: Path | None) -> str:
    """音频文件名末尾的升降调后缀，没有则为空串。重名时追加的 `` (2)`` 不算在内。"""
    match = _KEY_SUFFIX.search(audio_path.stem) if audio_path is not None else None
    return match.group(1) if match else ""


def _with_key_suffix(stem: str, audio_path: Path | None) -> str:
    """让不同调的视频各有各的名字，否则后生成的会覆盖先生成的。"""
    suffix = audio_key_suffix(audio_path)
    return stem if suffix in stem else f"{stem}{suffix}"


def format_duration(seconds: float) -> str:
    seconds = max(0, seconds)
    whole = int(seconds)
    milliseconds = int(round((seconds - whole) * 1000))
    minutes, sec = divmod(whole, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{sec:02d}.{milliseconds:03d}"
    return f"{minutes:02d}:{sec:02d}.{milliseconds:03d}"


def log_media_summary(logger: Logger, label: str, info: MediaInfo) -> None:
    parts = [
        SourceMessage("{label}: {name}", label=label, name=info.path.name),
        SourceMessage("时长 {duration}", duration=format_duration(info.duration)),
        SourceMessage("视频流 {count}", count=info.video_streams),
        SourceMessage("音频流 {count}", count=info.audio_streams),
        SourceMessage("字幕流 {count}", count=info.subtitle_streams),
    ]
    if info.sample_rate:
        parts.append(SourceMessage("采样率 {rate}Hz", rate=info.sample_rate))
    if info.channels:
        parts.append(SourceMessage("声道 {count}", count=info.channels))
    logger(SourceMessage.join_parts("{left} | {right}", parts))


def warn_duration_mismatch(
    logger: Logger,
    video_info: MediaInfo,
    audio_info: MediaInfo,
    label: str,
) -> None:
    delta = abs(video_info.duration - audio_info.duration)
    if delta > DURATION_WARNING_SECONDS:
        logger(SourceMessage(
            "警告: {label} 与字幕视频的时长相差 {delta:.2f} 秒，程序会继续处理，但建议你确认素材是否对齐。",
            label=label, delta=delta,
        ))


def log_audio_format_mismatch(
    logger: Logger,
    on_vocal_info: MediaInfo | None,
    off_vocal_info: MediaInfo | None,
) -> None:
    if on_vocal_info is None or off_vocal_info is None:
        return

    if on_vocal_info.path.suffix.lower() == off_vocal_info.path.suffix.lower():
        return

    logger(SourceMessage("检测到原唱和伴奏的文件格式不一致，将先分别标准化为临时 FLAC，再进行封装。"))


def validate_output_name_template(
    template: str,
    label: str,
    allowed_fields: set[str] | None = None,
) -> str:
    """校验一条输出命名模板并返回规范化后的字符串。

    ``allowed_fields`` 让不同模块用各自的占位符词表（Hi-Res 用 video_name /
    audio_name，字幕渲染用素材名等），校验规则本身只此一份。
    """
    allowed = SUPPORTED_TEMPLATE_FIELDS if allowed_fields is None else allowed_fields
    normalized = template.strip()
    if normalized.lower().endswith(".mkv"):
        normalized = normalized[:-4].rstrip()

    if not normalized:
        raise ProcessingError(SourceMessage("{label} 输出模板不能为空。", label=label))

    # 模板里的字面字符最终会进入文件名，必须覆盖 Windows 不允许的全部字符
    # （\ / : * ? " < > |），而不仅仅是路径分隔符。占位符用的 {}/ 不在此列。
    invalid_chars = sorted({char for char in normalized if char in WINDOWS_INVALID_FILENAME_CHARS})
    if invalid_chars:
        joined = " ".join(invalid_chars)
        raise ProcessingError(SourceMessage("{label} 输出模板包含非法字符: {joined}", label=label, joined=joined))

    # FORMATTER.parse 在遇到不配对的大括号（如 ``on{vocal``、``a}b``）时会抛
    # ValueError。这类异常必须转成 ProcessingError，否则会从只捕获
    # ProcessingError 的调用处（保存设置 / 开始生成）逃逸，进而在 Qt 槽函数里
    # 触发未捕获异常导致程序闪退。
    try:
        fields = list(FORMATTER.parse(normalized))
    except ValueError as exc:
        raise ProcessingError(
            SourceMessage("{label} 输出模板的大括号不配对，请检查 {{video_name}} 是否写完整。", label=label)
        ) from exc

    for _, field_name, _, _ in fields:
        if field_name and field_name not in allowed:
            supported = "、".join(f"{{{name}}}" for name in sorted(allowed))
            raise ProcessingError(
                SourceMessage("{label} 输出模板包含不支持的占位符: {field_name}。当前支持 {supported}。", label=label, field_name=field_name, supported=supported)
            )

    return normalized


def template_uses_audio_name(template: str) -> bool:
    """模板里是否写了 ``{audio_name}``。"""
    try:
        fields = list(FORMATTER.parse(template or ""))
    except ValueError:
        return False
    return any(field_name == "audio_name" for _, field_name, _, _ in fields)


def render_name_template(template: str, label: str, values: dict[str, str]) -> str:
    """按给定的占位符取值渲染模板，并做与输出文件名一致的合法性校验。"""
    normalized = validate_output_name_template(template, label, set(values))
    try:
        rendered = normalized.format(**values).strip()
    except Exception as exc:  # noqa: BLE001
        raise ProcessingError(SourceMessage(
            "{label} 输出模板无法生成文件名: {exc}",
            label=label, exc=exception_message(exc),
        )) from exc
    return sanitize_output_stem(rendered, label)


def render_output_stem(
    template: str,
    video_path: Path,
    label: str,
    audio_path: Path | None = None,
) -> str:
    normalized = validate_output_name_template(template, label)
    try:
        rendered = normalized.format(
            video_name=video_path.stem,
            audio_name=audio_path.stem if audio_path is not None else "",
        ).strip()
    except Exception as exc:  # noqa: BLE001
        raise ProcessingError(SourceMessage(
            "{label} 输出模板无法生成文件名: {exc}",
            label=label, exc=exception_message(exc),
        )) from exc

    rendered = rendered.rstrip(". ")
    if not rendered:
        raise ProcessingError(SourceMessage("{label} 输出模板生成的文件名为空。", label=label))

    invalid_chars = sorted({char for char in rendered if char in WINDOWS_INVALID_FILENAME_CHARS})
    if invalid_chars:
        joined = " ".join(invalid_chars)
        raise ProcessingError(SourceMessage("{label} 输出文件名包含非法字符: {joined}", label=label, joined=joined))

    return rendered


def build_audio_normalization_command(
    ffmpeg_path: str,
    audio_path: Path,
    output_path: Path,
    sample_rate: int,
) -> list[str]:
    return [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-i",
        str(audio_path),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-c:a",
        "flac",
        "-compression_level",
        "12",
        "-ar",
        str(sample_rate),
        "-sample_fmt",
        "s32",
        "-ac",
        "2",
        str(output_path),
    ]


def build_mux_command(
    ffmpeg_path: str,
    video_path: Path,
    audio_path: Path,
    output_path: Path,
    audio_title: str,
) -> list[str]:
    return build_tracks_mux_command(
        ffmpeg_path, video_path, [AudioTrack(audio_path, audio_title)], output_path
    )


def build_tracks_mux_command(
    ffmpeg_path: str,
    video_path: Path,
    tracks: Sequence[AudioTrack],
    output_path: Path,
) -> list[str]:
    command = [ffmpeg_path, "-y", "-hide_banner", "-i", str(video_path)]
    for track in tracks:
        command.extend(["-i", str(track.path)])
    mp4 = output_path.suffix.lower() == ".mp4"
    if mp4:
        # 只保留主画面，排除封面、独立字幕、附件和原音轨。
        command.extend(["-map", "0:V:0"])
    else:
        # 复制视频、字幕和附件。MOV 的 tmcd 时间码属于 data，Matroska 不接受。
        command.extend(["-map", "0", "-map", "-0:a", "-map", "-0:d"])
    for index in range(1, len(tracks) + 1):
        command.extend(["-map", f"{index}:a:0"])
    if mp4:
        command.extend([
            "-c:v", "copy", "-c:a", "aac", "-profile:a", "aac_low",
            "-b:a", "320k", "-ar:a", "48000", "-ac:a", "2",
            "-movflags", "+faststart", "-write_tmcd", "0",
        ])
    else:
        command.extend(["-c", "copy"])
    # 只清除容器标签。未指定范围的 -map_metadata -1 在部分 FFmpeg 版本上
    # 还会丢掉附件的 filename/mimetype，导致 Matroska 写入头部失败。
    command.extend(["-map_metadata:g", "-1:g"])
    for index, track in enumerate(tracks):
        command.extend([f"-metadata:s:a:{index}", f"title={track.title}"])
        if mp4:
            command.extend([f"-metadata:s:a:{index}", f"handler_name={track.title}"])
        if len(tracks) > 1:
            command.extend([f"-disposition:a:{index}", "default" if track.is_default else "0"])
    command.append(str(output_path))
    return command


def build_align_audio_command(
    ffmpeg_path: str,
    video_path: Path,
    audio_path: Path,
    output_path: Path,
    *,
    pre_roll_ms: int,
    post_roll_ms: int,
    video_duration_ms: int,
    audio_duration_ms: int,
    video_has_audio: bool,
    fit_video: bool = False,
    sample_rate: int = 48_000,
    pre_audio_path: Path | None = None,
    post_audio_path: Path | None = None,
) -> list[str]:
    """Pad/align one separated stem to the final subtitle video.

    前黑/后黑的音轨从成片自身的音轨里切出，主歌/伴奏只放在中间主段，
    这样 Hi-Res 不会丢掉片头片尾音效，也不会把主歌混两遍。
    """
    pre_s = max(int(pre_roll_ms), 0) / 1000.0
    post_s = max(int(post_roll_ms), 0) / 1000.0
    video_s = max(int(video_duration_ms), 0) / 1000.0
    audio_s = max(int(audio_duration_ms), 0) / 1000.0
    if video_s <= 0:
        video_s = 0.001
    if audio_s <= 0:
        audio_s = 0.001
    pre_s = min(pre_s, video_s)
    post_s = min(post_s, max(video_s - pre_s, 0.0))

    filters: list[str] = []
    labels: list[str] = []
    has_rolls = pre_s > 0.001 or post_s > 0.001
    sample_rate = max(int(sample_rate), 1)
    command_inputs: list[str] = ["-i", str(video_path), "-i", str(audio_path)]
    pre_audio_index: int | None = None
    post_audio_index: int | None = None
    if pre_audio_path is not None and Path(pre_audio_path).is_file():
        pre_audio_index = len(command_inputs) // 2
        command_inputs.extend(["-i", str(pre_audio_path)])
    if post_audio_path is not None and Path(post_audio_path).is_file():
        post_audio_index = len(command_inputs) // 2
        command_inputs.extend(["-i", str(post_audio_path)])
    normalize = (
        f"aresample={sample_rate},"
        f"aformat=sample_fmts=fltp:sample_rates={sample_rate}:"
        "channel_layouts=stereo"
    )
    def _segment_source(
        index: int | None,
        duration_s: float,
        *,
        main_stem: bool = False,
        start_s: float | None = None,
    ) -> str:
        if main_stem:
            source = "[1:a:0]"
        elif index is not None:
            source = f"[{index}:a:0]"
        elif video_has_audio:
            source = "[0:a:0]"
        else:
            source = f"anullsrc=r={sample_rate}:cl=stereo,"
        if start_s is not None:
            # 无显式音频路径时，后黑必须从成片音轨尾部取；先补到成片
            # 全长再按起止裁，避免把片头音频当成片尾。
            source = (
                f"{source}apad=whole_dur={video_s:.6f},"
                f"atrim=start={start_s:.6f}:end={start_s + duration_s:.6f},"
                "asetpts=PTS-STARTPTS"
            )
        else:
            source = (
                f"{source}atrim=duration={duration_s:.6f},"
                "asetpts=PTS-STARTPTS"
            )
        return (
            f"{source},apad=whole_dur={duration_s:.6f},"
            f"atrim=start=0:end={duration_s:.6f},"
            f"{normalize},asetpts=PTS-STARTPTS"
        )

    if has_rolls:
        target_s = video_s
        main_s = max(video_s - pre_s - post_s, 0.001)
        if pre_s > 0.001:
            filters.append(_segment_source(pre_audio_index, pre_s) + "[roll_pre]")
            labels.append("[roll_pre]")
        # 主歌不再用 adelay：前黑音频/静音已经占住 pre_s，concat 后自然
        # 从 pre_s 开始；adelay 会把静音也算进主段长度，挤掉后黑音频。
        filters.append(
            _segment_source(None, main_s, main_stem=True) + "[main_song]"
        )
        labels.append("[main_song]")
        if post_s > 0.001:
            filters.append(
                _segment_source(
                    post_audio_index,
                    post_s,
                    start_s=(
                        video_s - post_s
                        if post_audio_index is None and video_has_audio
                        else None
                    ),
                )
                + "[roll_post]"
            )
            labels.append("[roll_post]")
        if len(labels) > 1:
            filters.append(
                "".join(labels) + f"concat=n={len(labels)}:v=0:a=1[joined]"
            )
            source = "[joined]"
        else:
            source = labels[0]
        filters.append(
            f"{source}apad=whole_dur={target_s:.6f},"
            f"atrim=start=0:end={target_s:.6f}[aout]"
        )
    else:
        target_s = video_s if fit_video else max(video_s, audio_s)
        filters.append(
            "[1:a:0]"
            f"apad=whole_dur={target_s:.6f},"
            f"atrim=start=0:end={target_s:.6f}[aout]"
        )

    return [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        *command_inputs,
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[aout]",
        "-vn",
        "-c:a",
        "flac",
        "-compression_level",
        "8",
        "-sample_fmt",
        "s32",
        "-ac",
        "2",
        str(output_path),
    ]


def align_audio_for_video(
    ffmpeg_path: str,
    logger: Logger,
    video_info: MediaInfo,
    audio_info: MediaInfo,
    audio_path: Path,
    output_path: Path,
    label: str,
    *,
    pre_roll_ms: int,
    post_roll_ms: int,
    fit_video: bool = False,
    pre_audio_path: Path | None = None,
    post_audio_path: Path | None = None,
    sample_rate_floor: int = 0,
    should_cancel: Callable[[], bool] | None = None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None = None,
) -> Path:
    if should_cancel is not None and should_cancel():
        raise ExportCancelled(SourceMessage("生成已取消。"))
    target_sample_rate = max(
        audio_info.sample_rate or 0,
        MIN_HIRES_SAMPLE_RATE,
        int(sample_rate_floor or 0),
    )
    command = build_align_audio_command(
        ffmpeg_path=ffmpeg_path,
        video_path=video_info.path,
        audio_path=audio_path,
        output_path=output_path,
        pre_roll_ms=pre_roll_ms,
        post_roll_ms=post_roll_ms,
        video_duration_ms=int(round(video_info.duration * 1000)),
        audio_duration_ms=int(round(audio_info.duration * 1000)),
        video_has_audio=video_info.audio_streams > 0,
        fit_video=fit_video,
        sample_rate=target_sample_rate,
        pre_audio_path=pre_audio_path,
        post_audio_path=post_audio_path,
    )
    logger(SourceMessage(
        "对齐 {label} 到成片时间轴: 前黑 {intro_ms}ms / 后黑 {outro_ms}ms",
        label=label, intro_ms=max(int(pre_roll_ms), 0), outro_ms=max(int(post_roll_ms), 0),
    ))
    try:
        run_command(
            command,
            logger,
            should_cancel=should_cancel,
            on_process_started=on_process_started,
        )
    except ExportCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - 保留原有错误提示口径
        raise ProcessingError(SourceMessage(
            "{label}时间轴对齐失败: {exc}",
            label=label, exc=exception_message(exc),
        )) from exc
    return output_path


def normalize_audio(
    ffmpeg_path: str,
    logger: Logger,
    audio_info: MediaInfo,
    output_path: Path,
    label: str,
    *,
    sample_rate_floor: int = 0,
    should_cancel: Callable[[], bool] | None = None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None = None,
) -> int:
    if should_cancel is not None and should_cancel():
        raise ExportCancelled(SourceMessage("生成已取消。"))
    target_sample_rate = max(
        audio_info.sample_rate or 0,
        MIN_HIRES_SAMPLE_RATE,
        int(sample_rate_floor or 0),
    )
    logger(SourceMessage(
        "开始预处理 {label}，转换为立体声 FLAC（{target_sample_rate} Hz）。",
        label=label, target_sample_rate=target_sample_rate,
    ))

    command = build_audio_normalization_command(
        ffmpeg_path=ffmpeg_path,
        audio_path=audio_info.path,
        output_path=output_path,
        sample_rate=target_sample_rate,
    )
    try:
        run_command(command, logger, should_cancel=should_cancel, on_process_started=on_process_started)
    except ExportCancelled:
        raise
    except ProcessingError as exc:
        raise ProcessingError(SourceMessage(
            "{label} 预处理失败: {name}\n{exc}",
            label=label, name=audio_info.path.name, exc=exception_message(exc),
        )) from exc

    if should_cancel is not None and should_cancel():
        raise ExportCancelled(SourceMessage("生成已取消。"))
    logger(SourceMessage("{label} 预处理完成: {name}", label=label, name=output_path.name))
    return target_sample_rate


def mux_output(
    ffmpeg_path: str,
    logger: Logger,
    video_info: MediaInfo,
    tracks: Sequence[AudioTrack],
    output_path: Path,
    label: str,
    *,
    ffprobe_path: str = "ffprobe",
    should_cancel: Callable[[], bool] | None = None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None = None,
) -> Path:
    if should_cancel is not None and should_cancel():
        raise ExportCancelled(SourceMessage("生成已取消。"))
    logger(SourceMessage("开始封装 {label}: 写入标准化音频流", label=label))

    mp4 = output_path.suffix.lower() == ".mp4"
    unsupported_codec = None

    def log_mp4(line: str) -> None:
        nonlocal unsupported_codec
        # 以当前 FFmpeg 的封装能力为准，不限制可直接复制的视频编码列表。
        match = re.search(r"Could not find tag for codec (\S+) in stream #0\b", line)
        if match:
            unsupported_codec = match.group(1)
        logger(line)

    # 在输出目录同一文件系统中完成封装。取消、失败时丢弃临时文件，保留已有成片。
    try:
        with TemporaryDirectory(dir=output_path.parent, prefix=".krok-mux-") as staging:
            staged = Path(staging) / f"output{output_path.suffix}"
            command = build_tracks_mux_command(ffmpeg_path, video_info.path, tracks, staged)
            run_command(
                command, log_mp4 if mp4 else logger,
                should_cancel=should_cancel, on_process_started=on_process_started,
            )
            if not mp4:
                if should_cancel is not None and should_cancel():
                    raise ExportCancelled(SourceMessage("生成已取消。"))
                validate_hires_tracks(probe_media(ffprobe_path, staged), len(tracks))
                logger(SourceMessage("Hi-Res 校验通过，共 {count} 条音轨。", count=len(tracks)))
            if should_cancel is not None and should_cancel():
                raise ExportCancelled(SourceMessage("生成已取消。"))
            staged.replace(output_path)
    except ExportCancelled:
        raise
    except (OSError, ProcessingError) as exc:
        if unsupported_codec:
            raise ProcessingError(SourceMessage(
                "视频编码 {codec} 无法直接封装进 MP4。请改选多音轨 MKV，或使用 H.264 视频。",
                codec=unsupported_codec,
            )) from exc
        raise ProcessingError(SourceMessage(
            "{label} 封装失败: {name}\n{exc}",
            label=label, name=output_path.name, exc=exception_message(exc),
        )) from exc

    logger(SourceMessage("生成完成: {name}", name=output_path.name))
    return output_path


def prepare_audio_track(
    ffmpeg_path: str,
    ffprobe_path: str,
    logger: Logger,
    video_info: MediaInfo,
    audio_info: MediaInfo,
    temp_audio_path: Path,
    track: AudioTrack,
    *,
    fit_video: bool,
    for_mp4: bool = False,
    pre_roll_ms: int,
    post_roll_ms: int,
    pre_audio_path: Path | None,
    post_audio_path: Path | None,
    sample_rate_floor: int,
    should_cancel: Callable[[], bool] | None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None,
) -> AudioTrack:
    normalize_audio(
        ffmpeg_path, logger, audio_info, temp_audio_path, track.title,
        sample_rate_floor=sample_rate_floor,
        should_cancel=should_cancel,
        on_process_started=on_process_started,
    )
    aligned = temp_audio_path.with_suffix(".aligned.flac")
    align_audio_for_video(
        ffmpeg_path, logger, video_info, audio_info, temp_audio_path, aligned, track.title,
        fit_video=fit_video,
        pre_roll_ms=pre_roll_ms,
        post_roll_ms=post_roll_ms,
        pre_audio_path=pre_audio_path,
        post_audio_path=post_audio_path,
        sample_rate_floor=sample_rate_floor,
        should_cancel=should_cancel,
        on_process_started=on_process_started,
    )
    temp_audio_path.unlink()
    if should_cancel is not None and should_cancel():
        raise ExportCancelled(SourceMessage("生成已取消。"))
    # MP4 在封装时才编码 AAC，音轨名称不附加中间 FLAC 的规格。
    title = track.title
    if not for_mp4:
        info = probe_media(ffprobe_path, aligned)
        title = flac_track_title(track.title if fit_video else "Hi-Res Audio", info)
    logger(SourceMessage("音轨已就绪：{title}", title=title))
    return AudioTrack(aligned, title, track.is_default)


def resolve_output_dir(video_path: Path, output_dir: Path | None = None) -> Path:
    return output_dir if output_dir is not None else video_path.parent


def resolve_output_paths(
    video_path: Path,
    output_dir: Path,
    output_name_mode: str,
    on_name_template: str | None = None,
    off_name_template: str | None = None,
    *,
    include_on: bool = True,
    include_off: bool = True,
    on_audio_path: Path | None = None,
    off_audio_path: Path | None = None,
) -> tuple[Path | None, Path | None]:
    if not include_on and not include_off:
        raise ProcessingError(SourceMessage("至少需要生成原唱或伴奏中的一个输出文件。"))
    if output_name_mode == OUTPUT_NAME_MODE_FIXED:
        return (
            output_dir / f"{_with_key_suffix('on_vocal', on_audio_path)}.mkv" if include_on else None,
            output_dir / f"{_with_key_suffix('off_vocal', off_audio_path)}.mkv" if include_off else None,
        )

    if output_name_mode == OUTPUT_NAME_MODE_VIDEO_NAME:
        on_name_template = DEFAULT_ON_NAME_TEMPLATE
        off_name_template = DEFAULT_OFF_NAME_TEMPLATE
        output_name_mode = OUTPUT_NAME_MODE_TEMPLATE

    if output_name_mode == OUTPUT_NAME_MODE_TEMPLATE:
        on_output: Path | None = None
        off_output: Path | None = None

        if include_on:
            on_template = on_name_template or DEFAULT_ON_NAME_TEMPLATE
            on_stem = render_output_stem(on_template, video_path, SourceMessage("原唱"), on_audio_path)
            on_output = output_dir / f"{_with_key_suffix(on_stem, on_audio_path)}.mkv"

        if include_off:
            off_template = off_name_template or DEFAULT_OFF_NAME_TEMPLATE
            off_stem = render_output_stem(off_template, video_path, SourceMessage("伴奏"), off_audio_path)
            off_output = output_dir / f"{_with_key_suffix(off_stem, off_audio_path)}.mkv"

        return on_output, off_output

    raise ProcessingError(SourceMessage("不支持的输出命名模式: {output_name_mode}", output_name_mode=output_name_mode))


def resolve_off_output_paths(
    video_path: Path,
    output_dir: Path,
    output_name_mode: str,
    off_name_template: str | None,
    off_vocal_paths: Sequence[Path],
) -> list[Path]:
    """一条伴奏对应一个输出文件。

    只放一条时沿用原来的命名（模板 / 固定名），免得改变已有用户的输出习惯，只有升降调
    音频会带上调号；放了多条才需要区分，此时用 ``{video_name}_{伴奏文件名}``——伴奏
    文件名本身就说明了这是哪一条，比在模板结果后面再堆一截更好认。
    """
    if not off_vocal_paths:
        return []

    template = off_name_template
    if output_name_mode == OUTPUT_NAME_MODE_VIDEO_NAME:
        template = DEFAULT_OFF_NAME_TEMPLATE
    elif output_name_mode == OUTPUT_NAME_MODE_TEMPLATE:
        template = template or DEFAULT_OFF_NAME_TEMPLATE
    else:
        template = None  # 固定名模式没有模板可用

    single = len(off_vocal_paths) == 1
    uses_audio = bool(template) and template_uses_audio_name(template)

    # 只有一条、且模板没用到 {audio_name} 时，命名跟以前完全一样。
    if single and not uses_audio:
        _, off_output = resolve_output_paths(
            video_path,
            output_dir,
            output_name_mode,
            off_name_template=off_name_template,
            include_on=False,
            include_off=True,
            off_audio_path=off_vocal_paths[0],
        )
        assert off_output is not None
        return [off_output]

    outputs: list[Path] = []
    taken: set[str] = set()
    for audio_path in off_vocal_paths:
        if template is None:
            # 固定名模式：off_vocal 区分不了多条，只能退回视频名 + 音频名。
            stem = sanitize_output_stem(f"{video_path.stem}_{audio_path.stem}", SourceMessage("伴奏"))
        else:
            stem = render_output_stem(template, video_path, SourceMessage("伴奏"), audio_path)
            if not uses_audio:
                # 模板里没写 {audio_name}，多条会重名，末尾补上音频名。
                stem = sanitize_output_stem(f"{stem}_{audio_path.stem}", SourceMessage("伴奏"))
        # 不同目录下的同名伴奏仍会撞车，补一个序号而不是互相覆盖。
        candidate, index = stem, 2
        while candidate.lower() in taken:
            candidate = f"{stem}_{index}"
            index += 1
        taken.add(candidate.lower())
        outputs.append(output_dir / f"{candidate}.mkv")
    return outputs


def _same_path(left: Path, right: Path) -> bool:
    try:
        if left.exists() and right.exists():
            # samefile 能识别 8.3 短名、硬链接和指向同一文件的链接。
            return left.samefile(right)
    except OSError:
        pass
    return os.path.normcase(str(left.resolve())) == os.path.normcase(str(right.resolve()))


def ensure_outputs_do_not_overwrite_inputs(
    outputs: Sequence[tuple[Path, str]],
    inputs: Sequence[Path | None],
) -> None:
    """输出与任一输入同路径时提前报错。

    ffmpeg 不会原地改写正在读取的文件，只会以 EINVAL 退出（Windows 上显示为
    4294967274），用户看不出原因。典型场景：固定名模式下把上次生成的
    ``off_vocal.mkv`` 又当作字幕视频放进来，输出目录也没换。
    """
    for output_path, label in outputs:
        for input_path in inputs:
            if input_path is not None and _same_path(output_path, Path(input_path)):
                raise ProcessingError(SourceMessage(
                    "{label}输出文件与输入文件是同一个文件：{path}\n"
                    "请更换输出目录或输出命名方式，或给输入文件改名后再试。",
                    label=label, path=output_path,
                ))


def sanitize_output_stem(stem: str, label: str) -> str:
    """按输出文件名的规则校验一个已经拼好的名字（不经过模板）。"""
    cleaned = stem.strip().rstrip(". ")
    if not cleaned:
        raise ProcessingError(SourceMessage("{label} 输出文件名为空。", label=label))
    invalid_chars = sorted({char for char in cleaned if char in WINDOWS_INVALID_FILENAME_CHARS})
    if invalid_chars:
        joined = " ".join(invalid_chars)
        raise ProcessingError(SourceMessage("{label} 输出文件名包含非法字符: {joined}", label=label, joined=joined))
    return cleaned


def suggested_track_titles(
    vocal: Path | None, backing: Sequence[Path],
) -> dict[Path, SourceMessage]:
    """用源文件定位音轨，翻页、排序、改名时默认轨都跟着同一份音源。"""
    titles = {}
    if vocal is not None:
        titles[vocal] = SourceMessage("原唱")
    for index, path in enumerate(backing, 1):
        titles[path] = (
            SourceMessage("伴奏") if len(backing) == 1
            else SourceMessage("伴奏 {index} · {name}", index=index, name=path.stem)
        )
    return titles


def strip_multi_output_extension(template: str) -> str:
    """MKV 和 MP4 共用一个多音轨模板，扩展名由导出方式决定。"""
    template = template.strip()
    return template[:-4].rstrip() if template.lower().endswith((".mkv", ".mp4")) else template


def resolve_multi_output_path(
    video_path: Path, output_dir: Path, template: str, multi_format: str = "mkv",
) -> Path:
    if multi_format not in MULTI_FORMATS:
        raise ProcessingError(SourceMessage("多音轨导出格式只支持 MKV 或 MP4。"))
    stem = render_name_template(
        strip_multi_output_extension(template), SourceMessage("多音轨"), {"video_name": video_path.stem},
    )
    return output_dir / f"{stem}.{multi_format}"


def run_pipeline(
    video_path: Path,
    on_vocal_path: Path | None,
    off_vocal_path: Path | None = None,
    output_dir: Path | None = None,
    ffmpeg_dir: Path | None = None,
    output_name_mode: str = OUTPUT_NAME_MODE_VIDEO_NAME,
    on_name_template: str | None = None,
    off_name_template: str | None = None,
    logger: Logger = lambda _message: None,
    should_cancel: Callable[[], bool] | None = None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None = None,
    *,
    off_vocal_paths: Sequence[Path] | None = None,
    multi_tracks: Sequence[AudioTrack] | None = None,
    multi_format: str = "mkv",
    multi_name_template: str = DEFAULT_MULTI_NAME_TEMPLATE,
    pre_roll_ms: int = 0,
    post_roll_ms: int = 0,
    pre_audio_path: Path | None = None,
    post_audio_path: Path | None = None,
) -> list[Path]:
    """把字幕视频和音频混流成 Hi-Res MKV 或多音轨兼容播放 MP4。

    ``off_vocal_paths`` 可以给多条伴奏，每条各出一个视频；``off_vocal_path`` 是它的
    单条写法，两者只能给一个。原唱始终最多一条。传入 multi_tracks 时，
    按给定顺序将全部音源写入一个文件，各音源仍独立做预处理。
    """
    if off_vocal_paths is not None and off_vocal_path is not None:
        raise ProcessingError(SourceMessage("off_vocal_path 与 off_vocal_paths 只能提供一个。"))
    off_paths: list[Path] = (
        list(off_vocal_paths)
        if off_vocal_paths is not None
        else ([off_vocal_path] if off_vocal_path is not None else [])
    )
    if multi_tracks is None and multi_format != "mkv":
        raise ProcessingError(SourceMessage("分别导出只支持 MKV。"))
    if multi_tracks is not None:
        multi_tracks = tuple(multi_tracks)
        sources = ([on_vocal_path] if on_vocal_path is not None else []) + off_paths
        if len(multi_tracks) < 2:
            raise ProcessingError(SourceMessage("多音轨导出至少需要两条音频。"))
        if (
            len(multi_tracks) != len(sources)
            or len(set(sources)) != len(sources)
            or {track.path for track in multi_tracks} != set(sources)
        ):
            raise ProcessingError(SourceMessage("音轨列表与所选音频不一致，请检查音轨设置。"))
        if sum(track.is_default for track in multi_tracks) != 1:
            raise ProcessingError(SourceMessage("请选择一条默认音轨。"))
        if any(not track.title.strip() or "\0" in track.title for track in multi_tracks):
            raise ProcessingError(SourceMessage("请填写有效的音轨名称。"))
    ffmpeg_path = find_tool("ffmpeg.exe", ffmpeg_dir)
    ffprobe_path = find_tool("ffprobe.exe", ffmpeg_dir)

    logger(f"FFmpeg: {ffmpeg_path}")
    logger(f"FFprobe: {ffprobe_path}")
    logger(describe_tool_source(ffmpeg_path, ffmpeg_dir))
    logger(SourceMessage("正在分析输入文件..."))
    if should_cancel is not None and should_cancel():
        raise ExportCancelled(SourceMessage("生成已取消。"))

    if on_vocal_path is None and not off_paths:
        raise ProcessingError(SourceMessage("至少需要提供原唱音频或伴奏音频中的一个。"))

    video_info = probe_media(ffprobe_path, video_path)
    on_vocal_info = probe_media(ffprobe_path, on_vocal_path) if on_vocal_path is not None else None
    off_vocal_infos = [probe_media(ffprobe_path, path) for path in off_paths]

    if video_info.video_streams == 0:
        raise ProcessingError(SourceMessage("字幕视频里没有检测到视频流。"))
    if multi_tracks is not None:
        duration = video_info.video_duration or video_info.duration
        if not math.isfinite(duration) or duration <= 0:
            raise ProcessingError(SourceMessage("无法确定画面时长，不能对齐多条音轨。"))
        video_info = replace(video_info, duration=duration)
    if on_vocal_info is not None and on_vocal_info.audio_streams == 0:
        raise ProcessingError(SourceMessage("原唱无损文件里没有检测到音频流。"))
    for info in off_vocal_infos:
        if info.audio_streams == 0:
            raise ProcessingError(SourceMessage("伴奏无损文件里没有检测到音频流：{name}", name=info.path.name))

    roll_sample_rate_floor = 0

    def _validate_roll_audio(path: Path | None, label: str) -> Path | None:
        nonlocal roll_sample_rate_floor
        if path is None:
            return None
        if not Path(path).is_file():
            raise ProcessingError(SourceMessage("{label}原始音频文件不存在：{path}", label=label, path=path))
        try:
            info = probe_media(ffprobe_path, path)
        except Exception as exc:  # noqa: BLE001 - 显式路径必须可用
            raise ProcessingError(SourceMessage(
                "{label}原始音频读取失败：{path}\n{exc}",
                label=label, path=path, exc=exception_message(exc),
            )) from exc
        if info.audio_streams == 0:
            raise ProcessingError(SourceMessage("{label}原始音频没有音频流：{path}", label=label, path=path))
        roll_sample_rate_floor = max(
            roll_sample_rate_floor, int(info.sample_rate or 0)
        )
        logger(SourceMessage(
            "{label}原始音频: {name} / {rate}Hz",
            label=label, name=path.name, rate=info.sample_rate or SourceMessage("未知"),
        ))
        return path

    pre_audio_path = (
        _validate_roll_audio(pre_audio_path, SourceMessage("前黑")) if pre_roll_ms > 0 else None
    )
    post_audio_path = (
        _validate_roll_audio(post_audio_path, SourceMessage("后黑")) if post_roll_ms > 0 else None
    )

    log_media_summary(logger, SourceMessage("字幕视频"), video_info)
    if pre_roll_ms > 0 or post_roll_ms > 0:
        logger(SourceMessage(
            "前黑/后黑时间轴: 前 {intro_ms}ms / 后 {outro_ms}ms；Hi-Res 将保留片头片尾音频",
            intro_ms=max(int(pre_roll_ms), 0), outro_ms=max(int(post_roll_ms), 0),
        ))
    if on_vocal_info is not None:
        log_media_summary(logger, SourceMessage("原唱无损"), on_vocal_info)
    for info in off_vocal_infos:
        log_media_summary(logger, SourceMessage("伴奏无损"), info)
    for info in off_vocal_infos:
        log_audio_format_mismatch(logger, on_vocal_info, info)

    if should_cancel is not None and should_cancel():
        raise ExportCancelled(SourceMessage("生成已取消。"))

    output_dir = resolve_output_dir(video_path, output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    infos = {info.path: info for info in off_vocal_infos}
    if on_vocal_info is not None:
        infos[on_vocal_info.path] = on_vocal_info

    # 一个任务对应一个输出文件。
    jobs: list[tuple[Path, str, tuple[AudioTrack, ...]]] = []
    if multi_tracks is not None:
        output = resolve_multi_output_path(video_path, output_dir, multi_name_template, multi_format)
        if multi_format == "mp4":
            logger(SourceMessage(
                "MP4 兼容播放模式使用 AAC-LC 立体声，每轨目标 320 kbps、48 kHz，不提供 Hi-Res。"
                "仅复制主视频，独立字幕和附件不会保留。"
            ))
        jobs.append((output, SourceMessage("多音轨"), multi_tracks))
        main_duration = max(0, video_info.duration - (pre_roll_ms + post_roll_ms) / 1000)
        for track in multi_tracks:
            delta = infos[track.path].duration - main_duration
            if delta >= 0.001:
                logger(SourceMessage(
                    "提示：{name} 超出视频主段，将裁去末尾 {seconds:.3f} 秒。",
                    name=track.path.name, seconds=delta,
                ))
    else:
        if on_vocal_info is not None:
            warn_duration_mismatch(logger, video_info, on_vocal_info, SourceMessage("原唱无损"))
            on_output, _ = resolve_output_paths(
                video_path, output_dir, output_name_mode, on_name_template=on_name_template,
                include_off=False, on_audio_path=on_vocal_path,
            )
            assert on_output is not None
            jobs.append((on_output, SourceMessage("原唱"), (AudioTrack(on_vocal_info.path, "On Vocal"),)))
        off_outputs = resolve_off_output_paths(
            video_path, output_dir, output_name_mode, off_name_template, off_paths
        )
        for index, (info, output) in enumerate(zip(off_vocal_infos, off_outputs), 1):
            warn_duration_mismatch(logger, video_info, info, SourceMessage("伴奏无损"))
            title = "Off Vocal" if len(off_outputs) == 1 else f"Off Vocal {index}"
            jobs.append((output, SourceMessage("伴奏"), (AudioTrack(info.path, title),)))
        logger(SourceMessage("输出命名模式: {output_name_mode}", output_name_mode=output_name_mode))

    logger(SourceMessage("目标文件名: {names}", names=" / ".join(path.name for path, _, _ in jobs)))
    ensure_outputs_do_not_overwrite_inputs(
        [(path, label) for path, label, _ in jobs],
        [video_path, on_vocal_path, *off_paths, pre_audio_path, post_audio_path],
    )

    outputs: list[Path] = []
    for job_index, (output, label, tracks) in enumerate(jobs, 1):
        if len(off_paths) > 1 and multi_tracks is None and tracks[0].path != on_vocal_path:
            logger(SourceMessage(
                "伴奏 {index}/{total}: {name}",
                index=job_index - int(on_vocal_path is not None), total=len(off_paths), name=tracks[0].path.name,
            ))
        with TemporaryDirectory(prefix="krok-helper-") as temp_dir_raw:
            prepared = []
            for index, track in enumerate(tracks, 1):
                if len(tracks) > 1:
                    logger(SourceMessage(
                        "正在处理音轨 {index}/{total}：{name}",
                        index=index, total=len(tracks), name=track.title,
                    ))
                prepared.append(prepare_audio_track(
                    ffmpeg_path, ffprobe_path, logger, video_info, infos[track.path],
                    Path(temp_dir_raw) / f"track-{index}.flac", track,
                    fit_video=multi_tracks is not None,
                    for_mp4=multi_format == "mp4",
                    pre_roll_ms=pre_roll_ms,
                    post_roll_ms=post_roll_ms,
                    pre_audio_path=pre_audio_path,
                    post_audio_path=post_audio_path,
                    sample_rate_floor=roll_sample_rate_floor,
                    should_cancel=should_cancel,
                    on_process_started=on_process_started,
                ))
            outputs.append(mux_output(
                ffmpeg_path, logger, video_info, prepared, output, label,
                ffprobe_path=ffprobe_path,
                should_cancel=should_cancel, on_process_started=on_process_started,
            ))

    if should_cancel is not None and should_cancel():
        raise ExportCancelled(SourceMessage("生成已取消。"))
    logger(SourceMessage("输出目录: {output_dir}", output_dir=output_dir))
    logger(SourceMessage("全部处理完成。"))
    return outputs
