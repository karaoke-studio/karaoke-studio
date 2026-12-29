from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable

from krok_helper.errors import ExportCancelled, MissingMediaToolError, ProcessingError
from krok_helper.linux_environment import (
    external_subprocess_env,
    needs_linux_library_path_cleanup,
)
from krok_helper.macos_environment import macos_shell_path
from krok_helper.models import AudioStreamInfo, MediaInfo
from krok_helper.messages import SourceMessage
from krok_helper.types import Logger


# Expand non-square pixels (SAR != 1) to the size players show, matching
# ``krok_helper.models.square_pixel_size``. Square-pixel frames pass through.
# Follow the last scale/crop/pad with ``setsar=1`` so rounding leaves no residue.
SQUARE_PIXEL_SCALE = (
    "scale=w='if(gt(sar,1),2*round(iw*sar/2),iw)'"
    ":h='if(lt(sar,1),2*round(ih/sar/2),ih)'"
)


def _build_subprocess_kwargs() -> dict:
    if os.name != "nt":
        if needs_linux_library_path_cleanup():
            return {"env": external_subprocess_env()}
        return {}

    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return {
        "creationflags": subprocess.CREATE_NO_WINDOW,
        "startupinfo": startupinfo,
    }


def _tool_name_candidates(tool_name: str) -> tuple[str, ...]:
    if os.name == "nt" and not Path(tool_name).suffix:
        return tool_name, f"{tool_name}.exe"
    if os.name != "nt" and tool_name.lower().endswith(".exe"):
        # WSL can inherit a Windows ffmpeg.exe that cannot open Linux paths.
        return tool_name[:-4], tool_name
    return (tool_name,)


def _find_tool_in_dir(directory: Path, tool_name: str) -> str | None:
    for candidate_name in _tool_name_candidates(tool_name):
        for candidate in (directory / candidate_name, directory / "bin" / candidate_name):
            if candidate.is_file() and (os.name == "nt" or os.access(candidate, os.X_OK)):
                return str(candidate)
    return None


def find_tool(tool_name: str, ffmpeg_dir: Path | None = None) -> str:
    if ffmpeg_dir is not None:
        candidate = _find_tool_in_dir(ffmpeg_dir, tool_name)
        if candidate:
            return candidate

    for candidate_name in _tool_name_candidates(tool_name):
        resolved = shutil.which(candidate_name)
        if resolved:
            return resolved

    shell_path = macos_shell_path()
    if shell_path:
        for candidate_name in _tool_name_candidates(tool_name):
            resolved = shutil.which(candidate_name, path=shell_path)
            if resolved:
                return resolved

    raise MissingMediaToolError(tool_name)


def describe_tool_source(tool_path: str, ffmpeg_dir: Path | None = None) -> str:
    resolved = Path(tool_path).resolve()

    if ffmpeg_dir is not None:
        try:
            ffmpeg_dir_resolved = ffmpeg_dir.resolve()
            if resolved.is_relative_to(ffmpeg_dir_resolved):
                return SourceMessage("FFmpeg 来源: 所选目录 {folder}", folder=ffmpeg_dir_resolved)
        except Exception:
            pass

    return SourceMessage("FFmpeg 来源: 系统环境变量 PATH")


def _color_tag(value: object) -> str:
    """Normalize an ffprobe colour tag; a missing or unspecified tag is ``"unknown"``."""
    text = str(value or "").strip().lower()
    return "unknown" if text in {"", "n/a", "unknown", "unspecified", "reserved"} else text


def _sample_aspect(value: object) -> float | None:
    """Parse ffprobe's ``sample_aspect_ratio``; ``0:1`` and a missing tag mean unknown."""
    try:
        num, denom = (int(part) for part in str(value or "").split(":"))
    except ValueError:
        return None
    return num / denom if num > 0 and denom > 0 else None


def _video_duration(stream: dict) -> float | None:
    """Matroska 通常只在流标签中记录 HH:MM:SS.nnnnnnnnn。"""
    try:
        seconds = float(stream.get("duration") or 0)
        if seconds > 0 and math.isfinite(seconds):
            return seconds
    except (TypeError, ValueError, OverflowError):
        pass
    tags = stream.get("tags")
    if not isinstance(tags, dict):
        return None
    try:
        hours, minutes, tail = str(tags.get("DURATION", "")).split(":")
        seconds = int(hours) * 3600 + int(minutes) * 60 + float(tail)
    except (ValueError, OverflowError):
        return None
    return seconds if seconds > 0 and math.isfinite(seconds) else None


def probe_media(ffprobe_path: str, media_path: Path) -> MediaInfo:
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
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            **_build_subprocess_kwargs(),
        )
    except FileNotFoundError as exc:
        raise MissingMediaToolError("ffprobe") from exc
    if result.returncode != 0:
        raise ProcessingError(SourceMessage(
            "无法读取媒体信息: {name}\n{detail}",
            name=media_path.name, detail=result.stderr.strip(),
        ))

    # ffprobe 正常情况下输出合法 UTF-8 JSON，但遇到异常构建 / 损坏文件 / 非常规
    # 元数据时，stdout 可能是空、被截断或夹杂非 JSON 文本，json.loads 会抛
    # JSONDecodeError。统一兜成 ProcessingError，避免裸异常逃逸出调用处。
    try:
        payload = json.loads(result.stdout or "{}")
    except (json.JSONDecodeError, ValueError) as exc:
        raise ProcessingError(SourceMessage("无法解析媒体信息: {name}", name=media_path.name)) from exc
    if not isinstance(payload, dict):
        raise ProcessingError(SourceMessage("无法解析媒体信息: {name}", name=media_path.name))
    streams = payload.get("streams", [])
    format_info = payload.get("format", {})

    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    video_streams = [stream for stream in streams if stream.get("codec_type") == "video"]
    subtitle_streams = [stream for stream in streams if stream.get("codec_type") == "subtitle"]

    def _to_int(value: object) -> int | None:
        try:
            return int(value) if value not in (None, "N/A", "") else None
        except (TypeError, ValueError):
            return None

    duration_raw = format_info.get("duration")
    try:
        duration = float(duration_raw) if duration_raw not in (None, "N/A", "") else 0.0
    except (TypeError, ValueError):
        duration = 0.0

    def _audio_track(stream: dict) -> AudioStreamInfo:
        # sample_fmt 是解码后的存储格式，不能用它推断编码位深。
        depth = None
        for key in ("bits_per_raw_sample", "bits_per_sample"):
            bits = _to_int(stream.get(key))
            if bits and bits > 0:
                depth = bits
                break
        return AudioStreamInfo(
            codec=str(stream.get("codec_name") or "").strip().lower() or None,
            sample_rate=_to_int(stream.get("sample_rate")),
            bits_per_sample=depth,
            channels=_to_int(stream.get("channels")),
        )

    audio_tracks = tuple(_audio_track(stream) for stream in audio_streams)
    first_audio = audio_tracks[0] if audio_tracks else None

    video_duration = None
    video_width = None
    video_height = None
    video_sample_aspect = None
    video_fps = None
    video_codec = None
    video_field_order = None
    video_color_space = None
    video_color_range = None
    video_color_primaries = None
    video_color_transfer = None
    if video_streams:
        first_video = video_streams[0]
        video_duration = _video_duration(first_video)
        width_raw = first_video.get("width")
        height_raw = first_video.get("height")
        if width_raw not in (None, "N/A", ""):
            video_width = int(width_raw)
        if height_raw not in (None, "N/A", ""):
            video_height = int(height_raw)
        video_sample_aspect = _sample_aspect(first_video.get("sample_aspect_ratio"))
        video_codec = str(first_video.get("codec_name") or "").strip().lower() or None
        video_color_space = _color_tag(first_video.get("color_space"))
        video_color_range = _color_tag(first_video.get("color_range"))
        video_color_primaries = _color_tag(first_video.get("color_primaries"))
        video_color_transfer = _color_tag(first_video.get("color_transfer"))
        field_order_raw = first_video.get("field_order")
        if isinstance(field_order_raw, str):
            normalized_field_order = field_order_raw.strip().lower()
            if normalized_field_order and normalized_field_order != "n/a":
                video_field_order = normalized_field_order
        # ffprobe 给出 "avg_frame_rate" / "r_frame_rate" 形如 "60000/1001"。
        # 优先 avg（更贴近实际播放速率）；都失败时 fps 留 None。
        for key in ("avg_frame_rate", "r_frame_rate"):
            rate_raw = first_video.get(key)
            if not rate_raw or rate_raw in ("0/0", "N/A"):
                continue
            try:
                if "/" in rate_raw:
                    num, denom = rate_raw.split("/", 1)
                    denom_v = float(denom)
                    if denom_v == 0:
                        continue
                    video_fps = float(num) / denom_v
                else:
                    video_fps = float(rate_raw)
                break
            except (TypeError, ValueError):
                continue

    return MediaInfo(
        path=media_path,
        duration=duration,
        video_streams=len(video_streams),
        audio_streams=len(audio_streams),
        subtitle_streams=len(subtitle_streams),
        audio_tracks=audio_tracks,
        sample_rate=first_audio.sample_rate if first_audio else None,
        channels=first_audio.channels if first_audio else None,
        audio_bits_per_sample=first_audio.bits_per_sample if first_audio else None,
        video_duration=video_duration,
        video_width=video_width,
        video_height=video_height,
        video_sample_aspect=video_sample_aspect,
        video_fps=video_fps,
        video_codec=video_codec,
        video_field_order=video_field_order,
        video_color_space=video_color_space,
        video_color_range=video_color_range,
        video_color_primaries=video_color_primaries,
        video_color_transfer=video_color_transfer,
    )


def terminate_process(process: subprocess.Popen, *, timeout: float = 1.0) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=timeout)


def run_command(
    command: list[str],
    logger: Logger,
    *,
    should_cancel: Callable[[], bool] | None = None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None = None,
) -> None:
    logger(SourceMessage("执行命令:"))
    logger(" ".join(f'"{part}"' if " " in part else part for part in command))
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            **_build_subprocess_kwargs(),
        )
    except FileNotFoundError as exc:
        raise MissingMediaToolError("ffmpeg") from exc
    if on_process_started is not None:
        on_process_started(process)

    try:
        assert process.stdout is not None
        for raw_line in process.stdout:
            line = raw_line.strip()
            if line:
                logger(line)
            if should_cancel is not None and should_cancel() and process.poll() is None:
                terminate_process(process)

        return_code = process.wait()
    finally:
        if on_process_started is not None:
            on_process_started(None)

    if should_cancel is not None and should_cancel():
        raise ExportCancelled(SourceMessage("已停止导出。"))
    if return_code != 0:
        raise ProcessingError(SourceMessage("ffmpeg 执行失败，退出码: {code}", code=return_code))
