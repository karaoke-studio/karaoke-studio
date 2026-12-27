"""升降调的 FFmpeg 命令构建与执行。

变调用 FFmpeg 的 ``rubberband`` 滤镜。它自 FFmpeg 3.0 起提供，但属于可选组件，
有的构建不带（例如 Homebrew 默认的 ``ffmpeg``），导出前用
:func:`rubberband_available` 检查。

不要换成 pedalboard 的 ``time_stretch``：它的高质量模式按单个数值传半音数时，时间轴
会线性漂移，降 3 个半音每分钟约偏 100ms，字幕会越来越对不上。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Callable

from krok_helper.audio_processing.merge.commands import unique_output_path
from krok_helper.errors import ExportCancelled, ProcessingError
from krok_helper.ffmpeg import _build_subprocess_kwargs, find_tool, probe_media, run_command
from krok_helper.messages import SourceMessage, exception_message
from krok_helper.pipeline import key_suffix
from krok_helper.types import Logger

MAX_SEMITONES = 6
#: 可选的半音数。±6 已覆盖全部 12 个调。
SEMITONE_CHOICES = tuple(n for n in range(-MAX_SEMITONES, MAX_SEMITONES + 1) if n)
SUPPORTED_OUTPUT_FORMATS = ("wav", "flac")
PREVIEW_SECONDS = 15.0

#: ``RubberBandOptionEngineFiner``：R3 高质量引擎，需要 librubberband 3.0 以上。滤镜没有
#: 对应的具名选项，但各选项按位或后原样传给库，所以从 ``window`` 的数值传进去。更旧的库
#: 没有这个引擎，按默认的 R2 引擎处理。
_ENGINE_FINER = 0x20000000
#: 变调会抬高峰值（实测最多约 +2.7dB），不限幅的话转成整数采样时会削波。
_PEAK_LIMIT = 0.98
_LIMITER_ATTACK_MS = 5.0
#: 引擎的固定时间偏移与半音数成正比，用节拍音轨在 44.1/48/96kHz 上标定，误差 2ms 以内。
_OFFSET_MS_PER_SEMITONE = -2.4


def rubberband_available(ffmpeg_path: str) -> bool:
    """当前 FFmpeg 是否带 ``rubberband`` 滤镜。滤镜不存在时 FFmpeg 的退出码也是 0。"""
    try:
        result = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-h", "filter=rubberband"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=30,
            **_build_subprocess_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "Filter rubberband" in result.stdout


def pitch_offset_ms(semitones: int) -> float:
    """变调加限幅后，声音比原来晚多少毫秒（负数为提前）。"""
    return _LIMITER_ATTACK_MS + _OFFSET_MS_PER_SEMITONE * semitones


def build_pitch_filter(semitones: int, *, keep_formant: bool, channels: int) -> str:
    """构建 filter_complex，输出标签为 ``[out]``。

    输出须与素材逐采样等长，字幕才不用重新对齐。容器里的时长不够可靠（裸 AAC 是按码率
    估的），所以让原始音轨也走到最后，由 ``amerge`` 在它结束时收尾，再丢掉它的声道。
    """
    layout = "mono" if channels == 1 else "stereo"
    kept = "c0=c0" if channels == 1 else "c0=c0|c1=c1"
    pitch = 2 ** (semitones / 12)
    formant = ":formant=preserved" if keep_formant else ""
    offset = pitch_offset_ms(semitones)
    if offset >= 0:
        align = f"atrim=start={offset / 1000:.6f},asetpts=PTS-STARTPTS"
    else:
        align = f"adelay={-offset:.3f}|{-offset:.3f}"
    return (
        f"[0:a:0]aformat=channel_layouts={layout},asplit=2[dry][length];"
        f"[dry]rubberband=pitch={pitch:.12f}:pitchq=quality:channels=together:window={_ENGINE_FINER}{formant},"
        f"alimiter=limit={_PEAK_LIMIT}:attack={_LIMITER_ATTACK_MS:g}:release=50:level=0,"
        f"{align},apad[wet];"
        f"[wet][length]amerge=inputs=2,pan={layout}|{kept}[out]"
    )


def build_pitch_command(
    *,
    ffmpeg_path: str,
    source: Path,
    output_path: Path,
    semitones: int,
    keep_formant: bool = False,
    channels: int = 2,
    start_seconds: float = 0.0,
    length_seconds: float | None = None,
) -> list[str]:
    if semitones not in SEMITONE_CHOICES:
        raise ProcessingError(SourceMessage("不支持的升降调半音数: {semitones}", semitones=semitones))
    output_format = output_path.suffix.lower().lstrip(".")
    if output_format not in SUPPORTED_OUTPUT_FORMATS:
        raise ProcessingError(SourceMessage("升降调只支持输出 WAV 或 FLAC，无法输出: {name}", name=output_path.name))
    command = [ffmpeg_path, "-hide_banner", "-v", "error", "-nostdin", "-y"]
    if start_seconds > 0:
        command.extend(["-ss", f"{start_seconds:.3f}"])
    if length_seconds is not None:
        command.extend(["-t", f"{length_seconds:.3f}"])
    command.extend(["-i", str(source)])
    command.extend(["-filter_complex", build_pitch_filter(semitones, keep_formant=keep_formant, channels=channels)])
    command.extend(["-map", "[out]", "-c:a", "pcm_s24le" if output_format == "wav" else "flac", str(output_path)])
    return command


def pitch_output_path(folder: Path, source: Path, semitones: int, output_format: str) -> Path:
    return unique_output_path(folder, f"{source.stem}{key_suffix(semitones)}.{output_format}")


def run_pitch_shift(
    source: Path,
    output_path: Path,
    semitones: int,
    ffmpeg_dir: Path | None,
    logger: Logger,
    *,
    keep_formant: bool = False,
    preview_start: float | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None = None,
) -> Path:
    """升降调并写出一个文件。给了 ``preview_start`` 时只处理从该秒开始的一小段。"""
    ffmpeg_path = find_tool("ffmpeg.exe", ffmpeg_dir)
    if not rubberband_available(ffmpeg_path):
        raise ProcessingError(SourceMessage("当前 FFmpeg 不带 rubberband 滤镜，无法升降调。请换用带此滤镜的 FFmpeg。"))
    info = probe_media(find_tool("ffprobe.exe", ffmpeg_dir), source)
    if info.audio_streams == 0:
        raise ProcessingError(SourceMessage("素材里没有检测到音频流：{name}", name=source.name))
    if should_cancel is not None and should_cancel():
        raise ExportCancelled(SourceMessage("已停止导出。"))
    start = 0.0
    if preview_start is not None:
        # 起点超过歌曲末尾时退回最后一段，而不是导出空文件。
        start = min(max(preview_start, 0.0), max(info.duration - PREVIEW_SECONDS, 0.0))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    logger(SourceMessage("开始升降调: {name}，{semitones} 个半音", name=source.name, semitones=f"{semitones:+d}"))
    command = build_pitch_command(
        ffmpeg_path=ffmpeg_path,
        source=source,
        output_path=output_path,
        semitones=semitones,
        keep_formant=keep_formant,
        channels=info.channels or 2,
        start_seconds=start,
        length_seconds=None if preview_start is None else PREVIEW_SECONDS,
    )
    try:
        run_command(command, logger, should_cancel=should_cancel, on_process_started=on_process_started)
        if not output_path.is_file() or os.path.getsize(output_path) == 0:
            raise ProcessingError(SourceMessage("未生成有效文件: {path}", path=output_path))
    except ExportCancelled:
        _remove_incomplete(output_path)
        raise
    except ProcessingError as exc:
        _remove_incomplete(output_path)
        raise ProcessingError(SourceMessage(
            "升降调失败: {name}\n{exc}", name=output_path.name, exc=exception_message(exc),
        )) from exc
    logger(SourceMessage("升降调完成: {path}", path=output_path))
    return output_path


def _remove_incomplete(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
