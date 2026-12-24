"""Validation and derived values for the subtitle export job contract."""

from __future__ import annotations

import os
from math import isfinite
from pathlib import Path

from krok_helper.messages import SourceMessage
from krok_helper.errors import ProcessingError
from krok_helper.subtitle_render.domain.background import BackgroundSource
from krok_helper.subtitle_render.engine.export.encoder_select import (
    CPU_PRESETS,
    ENCODER_AMF,
    ENCODER_MODES,
    MAX_ENCODING_PARALLELISM,
    VIDEO_CODECS,
)
from krok_helper.subtitle_render.engine.export.render_job import (
    OUTPUT_FORMATS,
    OUTPUT_FORMAT_MP4,
    RenderJob,
    format_needs_background,
    is_png_sequence,
)
from krok_helper.subtitle_render.engine.timing.timeline import track_duration_ms
from krok_helper.subtitle_render.domain.roll import (
    RollSegmentConfig,
    RollTimelinePlan,
    build_roll_timeline,
    effective_roll_ms,
)
from krok_helper.subtitle_render.domain.timing import TimingTrack


def job_tracks(job: RenderJob) -> list[TimingTrack]:
    """Return the primary and additional tracks in compositing order."""

    return [job.track, *job.extra_tracks]


def resolved_background(job: RenderJob) -> BackgroundSource:
    """Resolve legacy video-path input into the current background contract."""

    if job.background_source is not None:
        return job.background_source
    if job.background_video_path is not None:
        return BackgroundSource(kind="video", path=str(job.background_video_path))
    return BackgroundSource(kind="solid", color="#000000")


def job_input_paths(job: RenderJob) -> list[Path]:
    """导出过程中会被读取的素材路径（背景素材 + 独立音频 + 前黑/后黑素材）。"""

    paths: list[Path] = []
    background = resolved_background(job)
    if background.kind in {"video", "image", "image_sequence"} and background.path:
        paths.append(Path(background.path))
    if job.audio_path is not None:
        paths.append(Path(job.audio_path))
    for config in (job.pre_roll, job.post_roll):
        if config is None:
            continue
        source = config.normalized().source
        if source.kind in {"video", "image", "image_sequence"} and source.path:
            paths.append(Path(source.path))
        if config.normalized().audio_path:
            paths.append(Path(config.normalized().audio_path))
    return paths


def _validate_roll_segment(config: RollSegmentConfig, label: str) -> None:
    """前黑/后黑素材前置校验（只在段生效时拦截，关闭态允许残缺路径）。"""

    if effective_roll_ms(config) <= 0:
        return
    normalized = config.normalized()
    source = normalized.source
    if source.kind == "image_sequence":
        if not (Path(source.path).exists() or Path(source.path).parent.exists()):
            raise ProcessingError(SourceMessage("{label}图片序列不存在: {path}", label=label, path=source.path))
    elif source.kind != "solid":
        if not source.path or not Path(source.path).is_file():
            raise ProcessingError(SourceMessage("{label}素材不存在: {path}", label=label, path=source.path))
    if normalized.audio_path and not Path(normalized.audio_path).is_file():
        raise ProcessingError(SourceMessage(
            "{label}独立音频不存在: {audio_path}",
            label=label, audio_path=normalized.audio_path
        ))


def resolve_roll_timeline(job: RenderJob) -> RollTimelinePlan:
    """从 job 推导前黑/后黑展示时间线（纯函数，可重复调用结果一致）。

    ``job.duration_ms``（UI 全量口径 = max(字幕轴, 主素材, 独立音频)）在视频
    背景、且未显式提供 ``main_media_end_ms`` 时充当主段时长锚点。
    """

    background = resolved_background(job)
    tracks = job_tracks(job)
    track_end = max((track_duration_ms(track) for track in tracks), default=0)
    content_anchor = (
        int(job.duration_ms) if job.duration_ms and int(job.duration_ms) > 0 else None
    )
    media_end = job.main_media_end_ms
    if background.kind == "video":
        media_end = media_end if media_end and media_end > 0 else content_anchor
    audio_end = job.main_audio_end_ms
    return build_roll_timeline(
        job.pre_roll,
        job.post_roll,
        track_end_ms=track_end,
        main_media_end_ms=media_end,
        main_audio_end_ms=audio_end,
        background_kind=background.kind,
    )


def is_same_path(left: Path, right: Path) -> bool:
    """两个路径是否指向同一个文件（Windows 大小写不敏感、可能走短名/链接）。"""

    try:
        return os.path.samefile(left, right)
    except OSError:
        # 导出前输出文件通常还不存在，samefile 拿不到 inode，退回归一化比较。
        return os.path.normcase(os.path.abspath(left)) == os.path.normcase(
            os.path.abspath(right)
        )


def ensure_output_is_not_input(job: RenderJob) -> None:
    """导出目标不许压在素材本身上。

    ffmpeg 自己会拒绝「输出即输入」并直接退出（源文件原样留着），但紧接着的
    失败清理会把这个路径当成半成品删掉 —— 删掉的其实是用户的源视频。所以在
    任何东西跑起来之前就拦下来。
    """

    output = Path(job.output_path)
    for source in job_input_paths(job):
        if is_same_path(output, source):
            raise ProcessingError(
                SourceMessage("导出文件不能覆盖素材本身（{source}），请换一个导出文件名，或者换个输出文件夹。", source=source)
            )


_WINDOWS_ILLEGAL_NAME_CHARS = '<>:"/\\|?*'
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_WINDOWS_MAX_PATH = 260


def _validate_windows_output_name(name: str, sample_path: Path) -> None:
    """Windows 侧输出名/路径长度检查（单文件与 PNG 序列目录共用）。"""

    if os.name != "nt":
        return
    illegal = sorted(
        {
            ch
            for ch in name
            if ch in _WINDOWS_ILLEGAL_NAME_CHARS or ord(ch) < 0x20
        }
    )
    if illegal:
        raise ProcessingError(
            SourceMessage("导出文件名包含 Windows 不允许的字符：{characters}，请换一个文件名。", characters=' '.join(illegal))
        )
    if name.split(".", 1)[0].strip().upper() in _WINDOWS_RESERVED_NAMES:
        raise ProcessingError(SourceMessage("「{name}」是 Windows 保留设备名，请换一个导出文件名。", name=name))
    if len(str(sample_path)) >= _WINDOWS_MAX_PATH:
        raise ProcessingError(
            SourceMessage(
                "输出路径过长（{length} 字符，Windows 上限约 {limit}），请缩短输出文件夹层级或文件名。",
                length=len(str(sample_path)), limit=_WINDOWS_MAX_PATH
            )
        )


def validate_output_target(output_path: Path, *, output_name: str | None = None) -> None:
    """输出侧前置校验：非法文件名 / 保留名 / 已存在同名目录 / 超长路径。

    这些情况 ffmpeg 都要等到创建输出文件那一刻才失败，用户看到的是断管或
    裸退出码；在这里提前用中文拦下。``output_name`` 传入用户原始输入
    （拼 ``.mp4`` 之前）以捕获 ``/``、``\\`` 这类会被 Path 静默并入路径的字符；
    缺省时从 ``output_path`` 反推文件名（引擎侧兜底）。
    """

    name = (output_name if output_name is not None else output_path.stem).strip()
    if not name:
        raise ProcessingError(SourceMessage("请填写导出文件名。"))
    if output_path.is_dir():
        raise ProcessingError(
            SourceMessage("输出位置已存在同名文件夹，请换一个导出文件名：{output_path}", output_path=output_path)
        )
    _validate_windows_output_name(name, output_path)


def validate_sequence_output_target(
    sequence_dir: Path, *, output_name: str | None = None
) -> None:
    """PNG 序列输出目录的前置校验：非法名 / 保留名 / 超长路径 / 已存在且非空。

    序列必须独占一个子文件夹：目录已存在且非空时提前拦下，否则重名导出会与
    旧帧混在一起（旧导出多出来的帧不会被覆盖，下游会当成新序列的一部分）。
    路径长度按最长的一帧 ``<名称>_000001.png`` 校验。
    """

    name = (output_name if output_name is not None else sequence_dir.name).strip()
    if not name:
        raise ProcessingError(SourceMessage("请填写导出文件名。"))
    if sequence_dir.exists() and not sequence_dir.is_dir():
        raise ProcessingError(
            SourceMessage("输出位置已存在同名文件，请换一个导出名称：{sequence_dir}", sequence_dir=sequence_dir)
        )
    if sequence_dir.is_dir() and any(sequence_dir.iterdir()):
        raise ProcessingError(
            SourceMessage("PNG 序列文件夹已存在且不是空的，为避免新旧帧混杂请换一个导出名称：{sequence_dir}", sequence_dir=sequence_dir)
        )
    _validate_windows_output_name(name, sequence_dir / f"{name}_000001.png")


def validate_render_job(job: RenderJob) -> None:
    """Reject invalid jobs before ffmpeg or a frame renderer is started."""

    if job.output_format not in OUTPUT_FORMATS:
        raise ProcessingError(SourceMessage("不支持的输出格式: {output_format}", output_format=job.output_format))
    visualizer_only = job.audio_visualizer is not None and job.audio_visualizer.enabled
    if not visualizer_only and all(track.char_count <= 0 for track in job_tracks(job)):
        raise ProcessingError(SourceMessage("请先加载有效的字幕文件。"))
    background = resolved_background(job)
    if format_needs_background(job.output_format):
        # 透明格式（PNG 序列/QuickTime 动画）不带背景，背景相关校验一并跳过。
        if background.kind == "video" and job.audio_path is not None:
            raise ProcessingError(SourceMessage("视频背景不支持独立音频，请使用视频内嵌音轨。"))
        if background.kind in {"video", "image", "image_sequence"}:
            if not background.path:
                raise ProcessingError(SourceMessage("请先选择背景素材。"))
            path = Path(background.path)
            if background.kind != "image_sequence" and not path.is_file():
                raise ProcessingError(SourceMessage("背景素材不存在: {path}", path=path))
            if background.kind == "image_sequence" and not (
                path.exists() or path.parent.exists()
            ):
                raise ProcessingError(SourceMessage("背景图片序列不存在: {path}", path=path))
    if job.audio_path is not None and not job.audio_path.is_file():
        raise ProcessingError(SourceMessage("独立音频不存在: {audio_path}", audio_path=job.audio_path))
    if (
        not format_needs_background(job.output_format)
        and job.include_audio
        and job.audio_path is None
        and background.kind == "video"
    ):
        # 透明 MOV 会把背景视频当「仅音频」输入用，文件必须存在。
        if not background.path or not Path(background.path).is_file():
            raise ProcessingError(SourceMessage("背景素材不存在: {path}", path=background.path))
    if job.width <= 0 or job.height <= 0:
        raise ProcessingError(SourceMessage("输出分辨率无效。"))
    if job.width % 2 != 0 or job.height % 2 != 0:
        raise ProcessingError(
            SourceMessage(
                "输出宽度和高度必须是偶数（当前 {width}×{height}）：H.264/H.265 编码的 yuv420p 像素格式不支持奇数尺寸。",
                width=job.width, height=job.height
            )
        )
    if not isfinite(job.fps) or job.fps <= 0:
        raise ProcessingError(SourceMessage("输出 fps 无效。"))
    if job.output_format == OUTPUT_FORMAT_MP4:
        # 编码器相关字段只在 MP4 输出时参与导出；其余格式由 ffmpeg 内置的
        # png / qtrle 编码器固定，字段值只是 UI 残留状态。
        # 旧工程/旧偏好可能仍保存 legacy "amf"，导出时按 CQP 归一处理。
        if job.encoder_mode not in ENCODER_MODES and job.encoder_mode != ENCODER_AMF:
            raise ProcessingError(SourceMessage("不支持的编码器: {encoder_mode}", encoder_mode=job.encoder_mode))
        if job.codec not in VIDEO_CODECS:
            raise ProcessingError(SourceMessage("不支持的视频编码: {codec}", codec=job.codec))
        if not 0 <= job.crf <= 51:
            raise ProcessingError(SourceMessage("CRF 必须在 0 到 51 之间。"))
        if not 1 <= job.bitrate_mbps <= 2000:
            raise ProcessingError(SourceMessage("平均码率必须在 1 到 2000 Mbps 之间。"))
        if job.preset not in CPU_PRESETS:
            raise ProcessingError(SourceMessage("不支持的 CPU preset: {preset}", preset=job.preset))
        if type(job.encoding_parallelism) is not int or not 0 <= job.encoding_parallelism <= MAX_ENCODING_PARALLELISM:
            raise ProcessingError(SourceMessage("编码并行度必须在 0 到 64 之间。"))
    if not str(job.output_path).strip():
        raise ProcessingError(SourceMessage("请先选择输出路径。"))
    if is_png_sequence(job.output_format):
        validate_sequence_output_target(job.output_path)
    else:
        validate_output_target(job.output_path)
    ensure_output_is_not_input(job)
    if job.pre_roll is not None:
        _validate_roll_segment(job.pre_roll, SourceMessage("前黑"))
    if job.post_roll is not None:
        _validate_roll_segment(job.post_roll, SourceMessage("后黑"))
    if job.export_start_ms or job.export_end_ms is not None:
        from .export_range import resolve_export_range
        resolve_export_range(resolve_duration_ms(job), job.fps, job.export_start_ms, job.export_end_ms)


def resolve_duration_ms(job: RenderJob) -> int:
    """Resolve the explicit or track-derived export duration.

    前黑/后黑生效时返回整体时间线时长（max(前黑+字幕轴, 前黑+主段+后黑)）。
    """

    roll_plan = resolve_roll_timeline(job)
    if roll_plan.active:
        if roll_plan.total_ms <= 0:
            raise ProcessingError(SourceMessage("字幕时长无效，无法导出。"))
        return roll_plan.total_ms
    if job.duration_ms is not None and job.duration_ms > 0:
        return job.duration_ms
    duration = max(track_duration_ms(track) for track in job_tracks(job))
    if duration <= 0:
        raise ProcessingError(SourceMessage("字幕时长无效，无法导出。"))
    return duration
