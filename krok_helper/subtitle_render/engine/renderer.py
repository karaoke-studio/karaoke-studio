"""ffmpeg rawvideo pipe renderer for subtitle videos.

A8 MVP renders a transparent subtitle overlay with QPainter and lets ffmpeg
compose it over the background video.  Audio is copied from the background video
when present.
"""

from __future__ import annotations

import csv
import json
import logging
import math
import os
import platform
import statistics
import subprocess
import threading
import time
import uuid
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Callable

import numpy as np
from PyQt6.QtGui import QColor, QImage, QPainter

from krok_helper.messages import SourceMessage, exception_message
from krok_helper.errors import ExportCancelled, ProcessingError
from krok_helper.subtitle_render.domain.frame_rate import frame_count, frame_timestamp, frame_rate
from krok_helper.subtitle_render.engine.export.export_range import resolve_export_range
from krok_helper.ffmpeg import _build_subprocess_kwargs, find_tool, terminate_process
from krok_helper.subtitle_render.engine.export.encoder_select import (
    ENCODER_VIDEOTOOLBOX,
    resolve_encoder_mode,
    resolved_encoder_label,
)
from krok_helper.subtitle_render.engine.export.export_command import (
    background_input_args as _background_input_args,
    background_scale_chain as _background_scale_chain,
    bands_filter_graph as _bands_filter_graph,
    build_render_command,
    deinterlace_video_filter as _deinterlace_video_filter,
    resolved_preview_width as _resolved_preview_width,
)
from krok_helper.subtitle_render.engine.export.io_paths import is_remote_path
from krok_helper.subtitle_render.engine.export.native_export import (
    GPU_RESTART_RECOVERY_FRAMES,
    gpu_export_error_is_restartable,
    gpu_export_packed_enabled,
    gpu_max_restarts_per_export,
    gpu_restart_budget,
    iter_gpu_rgba_frames,
    iter_native_rgba_frames,
    iter_native_rgba_frames_at_times,
)
from krok_helper.subtitle_render.engine.export.progress_watchdog import (
    active_export_monitor,
    parse_ffmpeg_progress_line,
)
from krok_helper.subtitle_render.engine.export.parallel_schedule import (
    _available_system_memory_bytes,
    _resolve_chunk_size,
    _resolve_effective_worker_count,
    _resolve_pending_memory_budget,
    _resolve_pending_window,
    _resolve_stall_timeout_s,
    _resolve_worker_count,
)
from krok_helper.subtitle_render.engine.export.render_job import (
    OUTPUT_FORMAT_MP4,
    OUTPUT_FORMAT_MOV_QTRLE,
    OUTPUT_FORMAT_MOV_TRANSPARENT,
    OUTPUT_FORMAT_PNG_COMPOSITED,
    OUTPUT_FORMAT_PNG_TRANSPARENT,
    RenderJob,
    format_needs_background,
    is_png_sequence,
)
from krok_helper.subtitle_render.engine.export.render_job_policy import (
    is_same_path as _is_same_path,
    job_input_paths as _job_input_paths,
    job_tracks as _job_tracks,
    resolve_duration_ms as _resolve_duration_ms,
    resolve_roll_timeline as _resolve_roll_plan,
    resolved_background as _resolved_background,
    validate_render_job as _validate_job,
)
from krok_helper.subtitle_render.engine.render.render_bands import (
    merge_intervals as _merge_intervals,
    packed_offsets as _packed_offsets,
)
from krok_helper.subtitle_render.engine.render.core.animator import max_line_animation_excursion
from krok_helper.subtitle_render.engine.layout.display.section_edges import (
    apply_section_edge_animation,
    section_edge_line_flags,
)
from krok_helper.subtitle_render.engine.painter import (
    frame_content_intervals,
    frame_vertical_bounds,
    frame_has_content,
    paint_frame,
    paint_frame_to_painter,
)
from krok_helper.subtitle_render.sources.guide_symbols import guide_symbol_path
from krok_helper.subtitle_render.domain.timing import (
    TimingTrack,
    guide_symbol_role_labels,
    timing_line_start_ms,
)
from krok_helper.subtitle_render.domain.models import (
    TITLE_SCHEME_NAME,
    Style,
    style_for_track,
    style_with_line_animation,
)
from krok_helper.subtitle_render.native.backend import NativeRendererError, resolve_native_renderer_path
from krok_helper.subtitle_render.native.protocol import (
    gpu_unsupported_feature_labels,
    gpu_unsupported_features,
)

# A2 条带渲染：只把字幕所在窄条喂给 ffmpeg pipe，省每帧 8MB 拷贝 / pipe 带宽。
# 条带 = 整段渲染里所有可见内容纵向范围的并集（单条覆盖，方案 A）。可用环境变量
# KROK_SUBTITLE_RENDER_STRIP=0 关闭退回整帧。
_STRIP_MARGIN_PX = 8  # 基础安全边（1080p 基准，随输出高度等比放大）
_STRIP_MIN_GAIN_RATIO = 0.85  # 并集 ≥ 全高的此比例则不值当，退回整帧
_STRIP_MAX_SAMPLES = 200  # 纵向并集预扫的最大采样帧数


def _export_error_summary(error: BaseException, limit: int) -> str:
    """Keep backend message fields available when the GUI displays export retries."""
    message = exception_message(error)
    if isinstance(message, SourceMessage):
        if len(message) <= limit:
            return message
        return SourceMessage("{reason:.{width}s}...", reason=message, width=limit - 3)
    summary = " ".join(message.split())
    return summary if len(summary) <= limit else summary[:limit - 3] + "..."


def _referenced_style_sources(style: Style, tracks: list[TimingTrack]) -> list[object]:
    """聚合当前工程实际生效的字号来源：全局样式 + 被引用的方案。

    歌手方案只保留 tracks 里出现的 ``singer_id``；行内配色只保留任一字符
    ``role_label`` 引用到的名字（标签跨行延续时，延续源头的字符必带标签）；
    标题方案只在对应条目 ``enabled`` 时计入（含条目 ``scheme_name`` 引用的
    自定义方案与逐字角色标签）。N3 导入或编辑遗留的未使用超大字号方案不应
    把安全边撑到数千像素、让整个 4K 导出退回全帧。
    """
    sources: list[object] = [style]
    used_singers = {
        line.singer_id
        for track in tracks
        for line in track.lines
        if getattr(line, "singer_id", None) is not None
    }
    for singer_id, scheme in (getattr(style, "singer_style_overrides", None) or {}).items():
        if singer_id in used_singers:
            sources.append(scheme)
    used_roles: set[str] = set()
    for track in tracks:
        for line in track.lines:
            for char in line.chars:
                if getattr(char, "role_label", None):
                    used_roles.add(char.role_label)
            # 行首导唱符自带角色标签（Painter 写入虚拟字符并按对应方案字号
            # 绘制）；行内导唱符沿用被替换字符的标签，由上面的扫描覆盖。
            if line.guide_symbol is not None:
                for label in guide_symbol_role_labels(line.guide_symbol):
                    if label:
                        used_roles.add(label)
    title_scheme_names: set[str] = set()
    for title in getattr(style, "title_overlays", None) or ():
        if not bool(getattr(title, "enabled", False)):
            continue
        # 基础外观（scheme_name 缺失或被删时回落内置「标题」方案）。
        title_scheme_names.add(TITLE_SCHEME_NAME)
        scheme_name = getattr(title, "scheme_name", None)
        if scheme_name:
            title_scheme_names.add(scheme_name)
        for row in getattr(title, "char_role_labels", None) or ():
            for label in row:
                if label:
                    used_roles.add(label)
    for name, scheme in (getattr(style, "custom_style_schemes", None) or {}).items():
        if name in used_roles or name in title_scheme_names:
            sources.append(scheme)
    return sources


def _max_project_font_size(style: Style, tracks: list[TimingTrack]) -> float:
    """工程内实际可能出现的最大主/拉丁/注音字号（像素）。

    全局样式自身的 ``latin_font_size_px`` / ``ruby_font_size_px`` /
    ``ruby_latin_font_size_px``，以及被引用方案（歌手 / 行内配色 / 标题）的
    同名字段，都可把字形放大到远超全局主字号；utopia 放大 / rise 行程按
    字形尺寸缩放，安全边必须按全项目最大字号估算，否则大字号字符会被裁。
    """
    sizes: list[float] = []
    for source in _referenced_style_sources(style, tracks):
        for field_name in (
            "font_size_px",
            "latin_font_size_px",
            "ruby_font_size_px",
            "ruby_latin_font_size_px",
        ):
            value = getattr(source, field_name, None)
            if value:
                sizes.append(float(value))
    return max(sizes) if sizes else 0.0


def _max_guide_span_em(tracks: list[TimingTrack]) -> float:
    """行内矢量导唱符的最大 utopia 旋转包络（em 单位）。

    位图导唱符走独立渲染路径（不进 utopia 旋转）；矢量导唱符是行内虚拟
    字符，会进入 utopia 旋转/缩放。包络按「旋转枢轴到路径四角的最大距离
    ×2」估算：枢轴取 advance box 水平中心（``advance_width/2``，SVG 可远宽
    于轮廓本身，枢轴距离主导）、竖直方向按基线保守估计（轮廓可整体悬离
    基线，位置主导）——项目反序列化对 advance 与路径坐标均无上限。
    """
    span_em = 0.0
    seen: set[int] = set()
    for track in tracks:
        for line in track.lines:
            guides = [line.guide_symbol, *(line.inline_guide_symbols or {}).values()]
            for guide in guides:
                if guide is None or id(guide) in seen:
                    continue
                seen.add(id(guide))
                if getattr(guide, "kind", "vector") != "vector":
                    continue
                if not getattr(guide, "path_commands", None):
                    continue
                rect = guide_symbol_path(guide).boundingRect()
                if rect.isEmpty():
                    continue
                units = max(int(getattr(guide, "units_per_em", 1) or 1), 1)
                advance_em = max(
                    float(getattr(guide, "advance_width", 0.0) or 0.0) / units, 0.0
                )
                pivot_x = advance_em / 2.0
                radius_em = max(
                    math.hypot(x / units - pivot_x, y / units)
                    for x in (rect.left(), rect.right())
                    for y in (rect.top(), rect.bottom())
                )
                span_em = max(span_em, 2.0 * radius_em)
    return span_em


def _strip_safety_margin(job: RenderJob) -> int | None:
    """条带/多带的纵向安全边：基础边随分辨率缩放 + 动画纵向行程上界。

    预扫并集按采样时刻取值，动画峰值（utopia 弹跳、rise 抬升等）可能落在
    采样间隙之间；把行程上界并进安全边后，条带对任意帧都不会裁掉可见像素
    （越出画布的部分在整帧路径同样被画布裁掉，因此 clamp 到画布即无损）。
    行级动画覆盖（N3 逐行动画）逐行解析后取最大值；字号按全项目最大
    （含被引用的角色方案 / 行内配色 / 注音）估算；utopia 的字形放大量
    额外计入矢量导唱符的旋转对角线跨度（SVG 轮廓可远宽于 1em）。

    返回 ``None`` 表示存在无可靠纵向上界的动画（char_drip / spin_flip 的
    逐字剪切随首帧 ``tan`` 发散，且行内混合字号使字形宽度不可由样式字号
    约束），条带/多带优化必须禁用、退回整帧渲染。
    """
    margin = max(_STRIP_MARGIN_PX, _STRIP_MARGIN_PX * job.height / 1080.0)
    tracks = _job_tracks(job)
    font_px = _max_project_font_size(job.style, tracks)
    glyph_span_em = max(1.5, _max_guide_span_em(tracks) * 1.3)  # 1.3 = utopia intro 放大
    styles: list[Style] = [job.style]
    for track in tracks:
        heads, tails = section_edge_line_flags(track, job.style) or (
            frozenset(),
            frozenset(),
        )
        for index, line in enumerate(track.lines):
            # 段首页/段尾页替换与行级覆盖（N3 逐行动画）都在逐行解析后取最大值。
            candidate = apply_section_edge_animation(
                job.style, index in heads, index in tails
            )
            styles.append(style_with_line_animation(candidate, line))
    for candidate in styles:
        excursion = max_line_animation_excursion(
            candidate, job.height, font_size_px=font_px, glyph_span_em=glyph_span_em
        )
        if excursion is None:
            return None
        margin = max(margin, excursion)
    return int(math.ceil(margin))

# A3 多进程导出：offscreen worker 池并行渲帧，主进程按序喂 ffmpeg。
# KROK_SUBTITLE_RENDER_WORKERS=N 指定自动模式进程数（1=关闭，走单进程）。worker
# 不强制 offscreen——继承父进程 QT_QPA_PLATFORM，保证字体与预览/单进程一致。
from krok_helper.types import Logger


def render_subtitle_video(
    job: RenderJob,
    *,
    ffmpeg_dir: Path | None = None,
    logger: Logger | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    preview_image_path: Path | None = None,
    preview_width: int | None = None,
) -> Path:
    """Render with project-clock animation frames shared by CPU and GPU export."""
    from bisect import bisect_right
    from tempfile import TemporaryDirectory
    from PyQt6.QtGui import QImageReader

    _validate_job(job)
    with TemporaryDirectory(prefix="krok-roll-") as temp:
        changes = {}
        for name in ("pre_roll", "post_roll"):
            config = getattr(job, name)
            if config is None or not config.enabled or config.duration_ms <= 0:
                continue
            source = config.source
            if source.kind != "image" or not source.path:
                continue
            reader = QImageReader(str(source.path))
            if reader.imageCount() <= 1:
                continue
            folder = Path(temp) / name
            folder.mkdir()
            ends, paths = [], []
            elapsed = 0
            while reader.canRead():
                if should_cancel is not None and should_cancel():
                    raise ExportCancelled("导出已取消。")
                frame = reader.read()
                if frame.isNull():
                    break
                path = folder / f"{len(paths)}.png"
                if not frame.save(str(path)):
                    raise ProcessingError(SourceMessage("无法准备前黑/后黑动图帧。"))
                paths.append(path.name)
                elapsed += max(reader.nextImageDelay(), 1)
                ends.append(elapsed)
            if not paths:
                raise ProcessingError(SourceMessage("无法读取前黑/后黑动图。"))
            manifest = folder / "frames.ffconcat"
            with manifest.open("w", encoding="utf-8") as stream:
                stream.write("ffconcat version 1.0\n")
                for index in range(_frame_count(config.duration_ms, job.fps)):
                    frame_index = bisect_right(ends, (index * 1000 / job.fps) % elapsed)
                    stream.write(f"file '{paths[frame_index]}'\noption framerate {job.fps}\nduration {1 / job.fps:.12f}\n")
                stream.write(f"file '{paths[frame_index]}'\noption framerate {job.fps}\n")
            changes[name] = replace(config, source=replace(source, path=str(manifest)))
        return _render_subtitle_video_prepared(
            replace(job, **changes), ffmpeg_dir=ffmpeg_dir, logger=logger,
            should_cancel=should_cancel, on_process_started=on_process_started,
            on_progress=on_progress, preview_image_path=preview_image_path,
            preview_width=preview_width,
        )


def _render_subtitle_video_prepared(
    job: RenderJob,
    *,
    ffmpeg_dir: Path | None = None,
    logger: Logger | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    preview_image_path: Path | None = None,
    preview_width: int | None = None,
) -> Path:
    """Render ``job`` to MP4 using a transparent rawvideo subtitle pipe."""
    from krok_helper.subtitle_render.engine.ruby.lower import snapshot_lower_romaji_options
    resolved_style = snapshot_lower_romaji_options(job.style)
    if resolved_style is not job.style:
        job = replace(job, style=resolved_style)
    logger = logger or (lambda _message: None)
    _validate_job(job)
    source_job = job
    ffmpeg_path = find_tool("ffmpeg.exe", ffmpeg_dir)

    roll_plan = _resolve_roll_plan(job)
    duration_ms = _resolve_duration_ms(job)
    # Freeze the resolved project/media duration into the job so every CPU,
    # multiprocessing and GPU path anchors title tail timing to the same clock.
    # 前黑/后黑生效时同步冻结歌词展示偏移、标题锚定时长与主段时长，保证
    # build_render_command 里重复 resolve_roll_timeline 得到同一份时间线。
    freeze_kwargs: dict[str, object] = {"duration_ms": duration_ms}
    if roll_plan is not None and roll_plan.active:
        freeze_kwargs.update(
            {
                "roll_shift_ms": roll_plan.lyric_shift_ms,
                "title_duration_ms": roll_plan.content_end_ms,
                "main_media_end_ms": roll_plan.main_end_ms - roll_plan.pre_ms,
            }
        )
    job = replace(job, **freeze_kwargs)
    total_frames = resolve_export_range(
        duration_ms, job.fps, job.export_start_ms, job.export_end_ms,
    ).count
    from krok_helper.subtitle_render.native.backend import skia_requested
    skia_active = skia_requested(job.use_skia_backend)
    if skia_active:
        from krok_helper.subtitle_render.native.skia_backend import SkiaGpuDeviceError, resolve_skia_renderer_path
    native_export_requested = skia_active or _native_export_requested(job)
    native_renderer_path = (resolve_skia_renderer_path() if skia_active else resolve_native_renderer_path()) if native_export_requested else None
    native_export_active = native_renderer_path is not None
    if native_export_requested and native_renderer_path is None:
        logger(SourceMessage("native 导出 sidecar 未找到，已回退到 Python 渲染器"))
    gpu_export_requested = not skia_active and _gpu_export_requested(job)
    gpu_renderer_path = resolve_native_renderer_path() if gpu_export_requested else None
    gpu_fallback_reasons = (
        gpu_unsupported_features(job.track, job.style, list(job.extra_tracks))
        if gpu_export_requested
        else ()
    )
    gpu_export_active = (
        gpu_export_requested
        and gpu_renderer_path is not None
        and not gpu_fallback_reasons
    )
    gpu_packed_active = gpu_export_active and gpu_export_packed_enabled()
    if gpu_export_requested and gpu_renderer_path is None:
        logger(SourceMessage("GPU 字幕渲染器未找到，已回退到 Painter 导出"))
    elif gpu_fallback_reasons:
        features = gpu_unsupported_feature_labels(gpu_fallback_reasons)
        logger(SourceMessage(
            "当前工程包含 GPU 尚不识别的功能，已回退到 Painter 导出：{features}",
            features=SourceMessage.join_parts("{left}, {right}", map(SourceMessage, features)),
        ))

    monitor = active_export_monitor()
    if monitor is not None:
        io_is_remote = is_remote_path(job.output_path) or any(
            is_remote_path(path) for path in _job_input_paths(job)
        )
        monitor.configure(
            total_frames=total_frames,
            fps=job.fps,
            output_path=job.output_path,
            io_is_remote=io_is_remote,
        )
        if gpu_export_active:
            monitor.set_stage(SourceMessage("GPU 准备"), SourceMessage("启动 Direct2D sidecar"))
        else:
            monitor.set_stage(SourceMessage("准备"))

    # A2：预扫字幕纵向范围只渲染窄条（取消 / 关闭 / 无收益时退回整帧）。
    # 优先方案 B（多条分离带），不适用时退回方案 A（单条并集）。
    cancelled = should_cancel is not None and should_cancel()
    strip: tuple[int, int] | None = None
    bands: list[tuple[int, int]] | None = None
    if (
        _strip_enabled()
        and not cancelled
        and not native_export_active
        and (not gpu_export_active or gpu_packed_active)
    ):
        # 条带/多带预扫与歌曲时长成正比、可能耗时数十秒，让用户知道在等什么。
        if monitor is not None:
            monitor.set_stage(SourceMessage("预扫字幕范围"))
        logger(SourceMessage("准备：预扫字幕渲染范围（条带渲染优化用）…"))
        if _bands_enabled():
            bands = _compute_content_bands(
                job, duration_ms, should_cancel=should_cancel, logger=logger
            )
        if bands is None:
            strip = _compute_subtitle_strip(
                job, duration_ms, should_cancel=should_cancel, logger=logger
            )

    if bands is not None:
        packed_h = sum(height for _top, height in bands)
        logger(SourceMessage(
            "多带渲染: {count} 条 打包高={packed_h}（全高 {height}）{bands}",
            count=len(bands), packed_h=packed_h, height=job.height, bands=bands
        ))
        command = build_render_command(
            ffmpeg_path, job, duration_ms=duration_ms, bands=bands,
            preview_image_path=preview_image_path,
            preview_width=preview_width,
        )
    else:
        strip_top, render_h = strip if strip is not None else (0, job.height)
        if strip is not None:
            logger(SourceMessage(
                "条带渲染: y={strip_top} 高={render_h}（全高 {height}）",
                strip_top=strip_top, render_h=render_h, height=job.height
            ))
        command = build_render_command(
            ffmpeg_path, job, duration_ms=duration_ms, strip=strip,
            preview_image_path=preview_image_path,
            preview_width=preview_width,
        )

    if is_png_sequence(job.output_format):
        # PNG 序列独占一个子文件夹；非空目录已在 validate_render_job 拦下。
        job.output_path.mkdir(parents=True, exist_ok=True)
    else:
        job.output_path.parent.mkdir(parents=True, exist_ok=True)
    action_label = (
        SourceMessage("导出字幕 PNG 序列") if is_png_sequence(job.output_format) else SourceMessage("导出字幕视频")
    )
    logger(SourceMessage("{action_label}: {name}", action_label=action_label, name=job.output_path.name))
    if job.output_format == OUTPUT_FORMAT_MP4:
        mode = resolve_encoder_mode(ffmpeg_path, job.encoder_mode, job.codec)
        quality_label = (
            SourceMessage("平均码率 {bitrate_mbps} Mbps", bitrate_mbps=job.bitrate_mbps)
            if mode == ENCODER_VIDEOTOOLBOX else SourceMessage("质量值 {crf}", crf=job.crf)
        )
        params_tail = SourceMessage("{encoder} / {quality}", encoder=resolved_encoder_label(ffmpeg_path, mode, job.codec),
                                    quality=quality_label)
    else:
        params_tail = SourceMessage(_output_format_label(job.output_format))
    logger(
        SourceMessage(
            "输出参数: {width}x{height} / {fps}fps / {seconds:.3f}s / {params_tail}",
            width=job.width, height=job.height, fps=job.fps, seconds=duration_ms / 1000,
            params_tail=params_tail
        )
    )
    if (
        format_needs_background(job.output_format)
        and _resolved_background(job).kind == "video"
        and job.main_background_interlaced
    ):
        logger(
            SourceMessage(
                "反交错处理: 检测到隔行背景视频，自动启用 {filter_name}",
                filter_name=_deinterlace_video_filter(source_fps=job.main_background_source_fps,
                target_fps=job.fps)
            )
        )
    logger("执行命令:")
    logger(" ".join(f'"{part}"' if " " in part else part for part in command))

    if monitor is not None:
        monitor.set_stage(SourceMessage("启动 ffmpeg"))
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **_build_subprocess_kwargs(),
    )
    if on_process_started is not None:
        on_process_started(process)
    if monitor is not None:
        monitor.set_ffmpeg_process(
            process,
            hardware_encoder=any(part in _HW_ENCODER_NAMES for part in command),
        )

    # ffmpeg can emit recurring decoder warnings while it is still consuming
    # rawvideo from stdin.  Drain its merged stdout/stderr concurrently;
    # otherwise the small Windows pipe buffer can fill and deadlock both sides
    # before all subtitle frames have been written.
    ffmpeg_output_tail: deque[str] = deque(maxlen=80)
    output_drain_thread = threading.Thread(
        target=_drain_process_output,
        args=(process, logger, ffmpeg_output_tail, monitor),
        name="subtitle-ffmpeg-output",
        daemon=True,
    )
    output_drain_thread.start()

    return_code: int | None = None
    hw_encoder_pipe_failure = False
    retry_skia_raster_reason: str | None = None
    try:
        assert process.stdin is not None
        # 预扫（条带/多带）阶段可被取消，但取消后原实现仍会走完 Popen 并拉起
        # 渲染 worker 池 / GPU configure，等写帧器第一轮检查才退出——多进程
        # 池与 sidecar 场景构建在这里白烧数十秒。进写帧器前先就地退出。
        if should_cancel is not None and should_cancel():
            raise ExportCancelled("已停止导出。")
        # A3：帧数够多时多进程并行渲染（offscreen worker 池），主进程按序喂 ffmpeg；
        # 否则走单进程。两条路径逐帧逻辑一致（A4 缓冲复用 + 空帧短路 + A2 条带/多带）。
        worker_count = _resolve_worker_count(total_frames, job.render_workers)
        if gpu_export_active:
            logger(SourceMessage(
                "GPU 字幕导出: {gpu_renderer_path}（Direct2D 条带回读）",
                gpu_renderer_path=gpu_renderer_path
            ))
            if monitor is not None:
                monitor.set_stage(SourceMessage("GPU 渲染"))
            _write_frames_gpu(
                process,
                job,
                total_frames,
                gpu_renderer_path,
                should_cancel,
                on_progress,
                logger,
                strip if gpu_packed_active else None,
                bands if gpu_packed_active else None,
            )
        elif native_export_active:
            logger(SourceMessage("native 导出: {native_renderer_path}", native_renderer_path=native_renderer_path))
            if monitor is not None:
                monitor.set_stage(SourceMessage("native 渲染"))
            _write_frames_native(
                process, job, total_frames, native_renderer_path,
                should_cancel, on_progress, logger,
            )
        elif worker_count > 1:
            logger(SourceMessage("多进程导出: {worker_count} 个 worker", worker_count=worker_count))
            if monitor is not None:
                monitor.set_stage(SourceMessage("多进程渲染"), SourceMessage(
                    "{worker_count} 个 worker",
                    worker_count=worker_count
                ))
            if bands is not None:
                _write_frames_multiprocess_bands(
                    process, job, bands, packed_h, total_frames,
                    worker_count, should_cancel, on_progress, logger=logger,
                )
            else:
                _write_frames_multiprocess(
                    process, job, strip_top, render_h, total_frames,
                    worker_count, should_cancel, on_progress, logger=logger,
                )
        elif bands is not None:
            logger(SourceMessage(
                "单进程多带渲染: {count} 条带 / 共 {total_frames} 帧",
                count=len(bands), total_frames=total_frames
            ))
            if monitor is not None:
                monitor.set_stage(SourceMessage("帧渲染"))
            _write_frames_single_bands(
                process, job, bands, packed_h, total_frames,
                should_cancel, on_progress,
            )
        else:
            logger(SourceMessage("单进程渲染: 共 {total_frames} 帧", total_frames=total_frames))
            if monitor is not None:
                monitor.set_stage(SourceMessage("帧渲染"))
            _write_frames_single(
                process, job, strip_top, render_h, total_frames,
                should_cancel, on_progress,
            )
        process.stdin.close()
        if monitor is not None:
            monitor.set_stage(SourceMessage("编码收尾"))
        # 帧全部写完后 ffmpeg 还要编码落盘（慢编码器如 ProRes 的收尾可达
        # 数十秒且进度条已满格），明确告知用户在等什么。
        logger(SourceMessage("帧已全部提交，等待编码器完成编码与写盘…"))
        return_code = process.wait()
        output_drain_thread.join()
    except ExportCancelled:
        terminate_process(process)
        _remove_incomplete_output(job, logger)
        raise
    except ProcessingError:
        # 帧生产阶段的停滞 / worker 异常退出（如 _drain_pending_head）也要走完整
        # 清理：终止 ffmpeg、删半成品，否则 ffmpeg 会一直等 stdin 并锁住输出文件。
        terminate_process(process)
        _remove_incomplete_output(job, logger)
        raise
    except NativeRendererError as exc:
        terminate_process(process)
        _remove_incomplete_output(job, logger)
        if should_cancel is not None and should_cancel():
            # 取消时 sidecar 可能被 abort，协议层抛的是 NativeRendererError；
            # 对用户必须仍然是「已停止」而不是「导出失败」。
            raise ExportCancelled("已停止导出。") from exc
        if gpu_export_active:
            reason = _export_error_summary(exc, 300)
            logger(
                SourceMessage(
                    "GPU 字幕导出失败，已自动回退到 CPU Painter 从头渲染（进度会重新从 0 开始计数，导出仍会正常完成），原因：{reason}",
                    reason=reason
                )
            )
            if monitor is not None:
                monitor.clear_stall_action()
                monitor.note_retry(SourceMessage("GPU 回退 CPU"))
            return render_subtitle_video(
                replace(job, gpu_export_enabled=False),
                ffmpeg_dir=ffmpeg_dir,
                logger=logger,
                should_cancel=should_cancel,
                on_process_started=on_process_started,
                on_progress=on_progress,
                preview_image_path=preview_image_path,
                preview_width=preview_width,
            )
        if skia_active and isinstance(exc, SkiaGpuDeviceError) and exc.raster_allowed:
            logging.getLogger(__name__).warning(
                "Skia GPU 导出设备故障，准备切换 Skia Raster 重试: err=%s",
                exc,
                exc_info=True,
            )
            retry_skia_raster_reason = exception_message(exc)
        elif skia_active:
            # 用户选定的口径：Skia 不支持或失败时自动回退旧渲染器从头导出
            # （Windows 走 D2D GPU，其余平台走 CPU Painter）。
            logging.getLogger(__name__).warning(
                "Skia 字幕导出失败，准备回退旧渲染器重头导出: err_type=%s err=%s",
                type(exc).__name__,
                exc,
                exc_info=True,
            )
            reason = _export_error_summary(exc, 300)
            logger(
                SourceMessage("Skia 字幕导出失败，已自动回退到旧渲染器从头渲染（进度会重新从 0 开始计数，导出仍会正常完成），原因：{reason}", reason=reason)
            )
            if monitor is not None:
                monitor.clear_stall_action()
                monitor.note_retry(SourceMessage("Skia 回退旧渲染器"))
            return render_subtitle_video(
                replace(job, use_skia_backend=False),
                ffmpeg_dir=ffmpeg_dir,
                logger=logger,
                should_cancel=should_cancel,
                on_process_started=on_process_started,
                on_progress=on_progress,
                preview_image_path=preview_image_path,
                preview_width=preview_width,
            )
        else:
            raise ProcessingError(SourceMessage("native 字幕渲染器导出失败: {exc}", exc=exc)) from exc
    except (BrokenPipeError, OSError) as exc:
        terminate_process(process)
        _remove_incomplete_output(job, logger)
        if should_cancel is not None and should_cancel():
            raise ExportCancelled("已停止导出。") from exc
        # 硬编初始化失败通常在第一批 rawvideo 写入时就关闭管道，
        # 比最终 return_code 更早到达。等日志线程读完后判断；
        # CPU 重试放在 finally 之后，避免新旧 ffmpeg 进程重叠。
        output_drain_thread.join(timeout=1.0)
        if (
            monitor is not None
            and monitor.stall_action == "restart_cpu"
            and any(part in _HW_ENCODER_NAMES for part in command)
        ):
            # 看门狗检测到「写管道阻塞 + ffmpeg 进度计数长时间不动」，
            # 已终止硬编进程；下面按硬编失败路径切 CPU 重来。
            hw_encoder_pipe_failure = True
        elif _should_retry_encoder_with_cpu(command, ffmpeg_output_tail):
            hw_encoder_pipe_failure = True
        else:
            raise ProcessingError(
                SourceMessage("ffmpeg 管道写入失败: {exc}{hint}", exc=exc, hint=_ffmpeg_failure_hint(ffmpeg_output_tail))
            ) from exc
    except Exception:
        # 其余帧生产异常（如进度回调抛 RuntimeError / Qt 对象竞态）同样不得
        # 泄漏 ffmpeg：终止进程、删半成品后原样上抛。放在各具体分支之后，
        # 不影响 ExportCancelled / NativeRendererError（GPU→CPU 回退）等既有路径。
        terminate_process(process)
        _remove_incomplete_output(job, logger)
        raise
    finally:
        if process.poll() is not None and output_drain_thread.is_alive():
            output_drain_thread.join(timeout=1.0)
        if on_process_started is not None:
            on_process_started(None)

    if should_cancel is not None and should_cancel():
        _remove_incomplete_output(job, logger)
        raise ExportCancelled("已停止导出。")
    if retry_skia_raster_reason is not None:
        logger(SourceMessage(
            "Skia GPU 导出设备故障，使用 Skia Raster 从头重新导出。原因：{retry_skia_raster_reason}",
            retry_skia_raster_reason=retry_skia_raster_reason
        ))
        if monitor is not None:
            monitor.clear_stall_action()
            monitor.note_retry(SourceMessage("Skia GPU 回退 Raster"))
        return _render_subtitle_video_prepared(
            replace(source_job, gpu_export_enabled=False), ffmpeg_dir=ffmpeg_dir, logger=logger,
            should_cancel=should_cancel, on_process_started=on_process_started, on_progress=on_progress,
            preview_image_path=preview_image_path, preview_width=preview_width,
        )
    retry_hw_encoder_with_cpu = hw_encoder_pipe_failure or (
        monitor is not None
        and monitor.stall_action == "restart_cpu"
        and return_code is not None
        and return_code != 0
    ) or (
        return_code is not None
        and return_code != 0
        and _should_retry_encoder_with_cpu(command, ffmpeg_output_tail)
    )
    if retry_hw_encoder_with_cpu:
        _remove_incomplete_output(job, logger)
        if monitor is not None and monitor.stall_action == "restart_cpu":
            logger(
                SourceMessage("硬件编码器长时间没有消费新帧（看门狗判定停滞），已自动切换 CPU 编码，从头重试（进度会重新从 0 开始计数）")
            )
            monitor.note_retry(SourceMessage("硬件编码器停滞 → CPU"))
        else:
            logger(
                SourceMessage("硬件编码器初始化失败或资源不足，已自动切换 CPU 编码，从头重试（进度会重新从 0 开始计数）")
            )
            if monitor is not None:
                monitor.note_retry(SourceMessage("硬件编码器初始化失败 → CPU"))
        if monitor is not None:
            monitor.clear_stall_action()
        return render_subtitle_video(
            replace(job, encoder_mode="cpu"),
            ffmpeg_dir=ffmpeg_dir,
            logger=logger,
            should_cancel=should_cancel,
            on_process_started=on_process_started,
            on_progress=on_progress,
            preview_image_path=preview_image_path,
            preview_width=preview_width,
        )
    if return_code is None:
        raise ProcessingError(SourceMessage("ffmpeg 管道异常关闭，未取得退出码"))
    if return_code != 0:
        _remove_incomplete_output(job, logger)
        raise ProcessingError(
            SourceMessage(
                "ffmpeg 执行失败，退出码: {return_code}{hint}",
                return_code=return_code, hint=_ffmpeg_failure_hint(ffmpeg_output_tail)
            )
        )
    if is_png_sequence(job.output_format):
        frame_count = _sequence_frame_count(job)
        if frame_count <= 0:
            # ffmpeg 退出码为 0 却一帧没落（如 pattern 目录被外部清空）：
            # 与其他失败路径一致地清掉空目录再报错。
            _remove_incomplete_output(job, logger)
            raise ProcessingError(SourceMessage("导出失败，未生成 PNG 序列帧: {output_path}", output_path=job.output_path))
        logger(SourceMessage(
            "字幕 PNG 序列导出完成: {output_path}（{frame_count} 帧）",
            output_path=job.output_path, frame_count=frame_count
        ))
    else:
        if not job.output_path.is_file() or os.path.getsize(job.output_path) == 0:
            raise ProcessingError(SourceMessage("导出失败，未生成有效文件: {output_path}", output_path=job.output_path))
        logger(SourceMessage("字幕视频导出完成: {output_path}", output_path=job.output_path))
    if monitor is not None:
        monitor.set_stage(SourceMessage("完成"))
        monitor.mark_finished()
    return job.output_path


def _export_start_frame(job: RenderJob) -> int:
    return round(job.export_start_ms * frame_rate(job.fps) / 1000)


def _frame_count(duration_ms: int, fps: int | float) -> int:
    return frame_count(duration_ms, fps)


def _image_bytes(image: QImage) -> bytes:
    """Copy ``image`` 的原始 RGBA 像素为 ``bytes``（喂给 ffmpeg pipe）。"""
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    return bytes(bits)


def _strip_enabled() -> bool:
    return os.environ.get("KROK_SUBTITLE_RENDER_STRIP", "1").strip().lower() not in (
        "0", "false", "no", "off",
    )


def _native_export_enabled() -> bool:
    return False


def _native_export_requested(job: RenderJob) -> bool:
    # Keep the job field for project-file compatibility, but never activate the
    # sidecar until its layout matches the Python renderer again.
    return False


def _gpu_export_enabled() -> bool:
    default = "1" if os.name == "nt" else "0"
    return os.environ.get("KROK_SUBTITLE_GPU_EXPORT", default).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _gpu_export_requested(job: RenderJob) -> bool:
    if os.name != "nt":
        return False
    if job.gpu_export_enabled is not None:
        return bool(job.gpu_export_enabled)
    return _gpu_export_enabled()


def _gpu_force_warp() -> bool:
    return os.environ.get("KROK_SUBTITLE_GPU_FORCE_WARP", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _gpu_export_worker_count(*, force_warp: bool) -> int:
    if force_warp:
        return 1
    raw = os.environ.get("KROK_SUBTITLE_GPU_EXPORT_WORKERS")
    if raw is not None:
        try:
            return max(1, min(int(raw), 4))
        except ValueError:
            pass
    # GPU workers still need CPU threads to submit Direct2D work and consume
    # readbacks.  The worker pool itself supports eight threads, but the shared
    # frame transport has four slots, so export concurrency must stay within
    # four to prevent slot aliasing.  Avoid needless contention on low-core
    # systems.  The GPU
    # configure preflight applies the independent VRAM/budget limit afterward.
    logical_cpus = max(int(os.cpu_count() or 1), 1)
    return max(1, min(logical_cpus // 2, 4))


def _gpu_export_diagnostics_enabled() -> bool:
    return os.environ.get("KROK_SUBTITLE_GPU_EXPORT_DIAGNOSTICS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _paint_overlay_strip(
    buffer: QImage,
    track: TimingTrack,
    style: Style,
    t_ms: int,
    *,
    logical_w: int,
    logical_h: int,
    strip_top: int,
    transparent: QColor,
    extra_tracks: tuple[TimingTrack, ...] = (),
    duration_ms: int | None = None,
    roll_shift_ms: int = 0,
) -> None:
    """把整帧字幕布局画进只有条带高的 ``buffer``。

    布局仍按整帧逻辑尺寸（``logical_h`` = 全高）计算，画笔整体上移 ``strip_top``，
    于是只有 ``[strip_top, strip_top + buffer 高)`` 这条会落进 buffer。``strip_top=0``
    且 buffer 高=全高时即等价于整帧渲染。
    """
    # Noise is anchored in canvas pixels and its downward echoes can sample
    # source pixels above the strip. Render then crop, as the packed-band path
    # does, so changing export strip boundaries never changes the effect.
    noise_enabled = "noise" in {
        style.entry_anim, style.exit_anim, style.section_head_anim, style.section_tail_anim,
    } or any(
        line.animation_override is not None
        and "noise" in {line.animation_override.entry_anim, line.animation_override.exit_anim}
        for source in (track, *extra_tracks) for line in source.lines
    )
    if noise_enabled:
        _paint_overlay_bands(
            buffer, track, style, t_ms, logical_w=logical_w, logical_h=logical_h,
            bands=[(strip_top, buffer.height())], transparent=transparent,
            extra_tracks=extra_tracks, duration_ms=duration_ms, roll_shift_ms=roll_shift_ms,
        )
        return
    buffer.fill(transparent)
    painter = QPainter(buffer)
    try:
        if strip_top:
            painter.translate(0, -strip_top)
        paint_frame_to_painter(
            painter,
            logical_w,
            logical_h,
            track,
            t_ms,
            style,
            list(extra_tracks or ()),
            duration_ms=duration_ms,
            roll_shift_ms=roll_shift_ms,
        )
    finally:
        painter.end()



def _paint_duration_ms(job: RenderJob) -> int:
    """标题 tail 锚定时长：前黑后黑生效时为内容结束（display 坐标，不含后黑）。"""

    if job.title_duration_ms is not None and job.title_duration_ms > 0:
        return int(job.title_duration_ms)
    return int(job.duration_ms or 0)


def _job_roll_shift_ms(job: RenderJob) -> int:
    """歌词展示层整体后移量（前黑自动偏移；0 = 无前黑/关闭偏移）。"""

    return int(job.roll_shift_ms or 0)


def _strip_sample_times(
    tracks: list[TimingTrack], style: Style, duration_ms: int, total_frames: int, roll_shift_ms: int = 0
) -> list[int]:
    """纵向并集预扫的采样时刻：均匀网格 + 每轨每行起止（含 lead-in/tail 动画极值）。

    lead-in / tail 按轨解析（副轴时间 overrides 不被全局值漏采）。"""
    times: set[int] = set()
    grid = min(total_frames, _STRIP_MAX_SAMPLES)
    for i in range(grid):
        times.add(int(round(i * duration_ms / max(grid - 1, 1))))
    for track in tracks:
        track_style = style_for_track(style, track)
        lead = max(getattr(track_style, "line_lead_in_ms", 0) or 0, 0)
        tail = max(getattr(track_style, "line_tail_ms", 0) or 0, 0)
        for line in track.lines:
            if not line.chars:
                continue
            start = timing_line_start_ms(line)
            end = line.end_ms or start
            for tt in (start - lead, start, end, end + tail):
                times.add(tt + roll_shift_ms)
    return sorted(t for t in times if 0 <= t <= duration_ms)


def _content_row_bounds(image: QImage) -> tuple[int, int] | None:
    """返回 ``image`` 里 alpha>0 的最上 / 最下行；全透明返回 ``None``。"""
    width = image.width()
    height = image.height()
    bpl = image.bytesPerLine()
    ptr = image.constBits()
    ptr.setsize(image.sizeInBytes())
    arr = np.frombuffer(ptr, dtype=np.uint8, count=bpl * height).reshape(height, bpl)
    alpha = arr[:, 3 : width * 4 : 4]  # Format_RGBA8888：每像素第 4 字节为 A
    rows = np.nonzero(alpha.any(axis=1))[0]
    if rows.size == 0:
        return None
    return int(rows[0]), int(rows[-1])


def _compute_subtitle_strip(
    job: RenderJob,
    duration_ms: int,
    *,
    should_cancel: Callable[[], bool] | None = None,
    logger: Logger | None = None,
) -> tuple[int, int] | None:
    """预扫整段，求所有可见字幕内容的纵向并集 ``(y_top, height)``。

    单条覆盖（方案 A）：有几行 / 几个来源 / 带不带信号注音，都由实际渲染像素的并集
    决定，不假设固定行数。并集 ≥ 全高 ``_STRIP_MIN_GAIN_RATIO`` 或全空时返回 ``None``
    退回整帧。yuv420p 友好：top 下取偶、height 上取偶。
    """
    margin = _strip_safety_margin(job)
    if margin is None:
        if logger is not None:
            logger(
                SourceMessage("检测到 char_drip / spin_flip 逐字剪切动画，纵向包络无可靠上界，条带渲染已禁用（改用整帧，剪切轨迹不会被裁）")
            )
        return None
    width, height = job.width, job.height
    total_frames = _frame_count(duration_ms, job.fps)
    times = _strip_sample_times(_job_tracks(job), job.style, duration_ms, total_frames, _job_roll_shift_ms(job))
    if not times:
        return None
    total_samples = len(times)
    last_bucket = -1
    monitor = active_export_monitor()
    if monitor is not None:
        monitor.set_stage(SourceMessage("预扫字幕范围"))

    extras = list(job.extra_tracks)
    scratch: QImage | None = None
    transparent = QColor(0, 0, 0, 0)
    top = height
    bottom = -1
    for index, t_ms in enumerate(times):
        if should_cancel is not None and should_cancel():
            return None
        if monitor is not None:
            monitor.set_prescan(index + 1, total_samples)
        if logger is not None:
            percent = index * 100 // total_samples
            bucket = percent // 10
            if bucket != last_bucket:
                last_bucket = bucket
                logger(SourceMessage(
                    "预扫字幕渲染范围（单条带）… {index}/{total_samples}（{percent}%）",
                    index=index, total_samples=total_samples, percent=percent
                ))
        if not frame_has_content(
            job.track,
            t_ms,
            job.style,
            extras,
            duration_ms=_paint_duration_ms(job),
            logical_w=width,
            logical_h=height,
            roll_shift_ms=_job_roll_shift_ms(job),
        ):
            continue
        bounds = frame_vertical_bounds(
            width,
            height,
            job.track,
            t_ms,
            job.style,
            extras,
            duration_ms=_paint_duration_ms(job),
            roll_shift_ms=_job_roll_shift_ms(job),
        )
        if bounds is None:
            if scratch is None:
                scratch = QImage(width, height, QImage.Format.Format_RGBA8888)
            scratch.fill(transparent)
            paint_frame(
                scratch,
                job.track,
                t_ms,
                job.style,
                extras,
                duration_ms=_paint_duration_ms(job),
                roll_shift_ms=_job_roll_shift_ms(job),
            )
            bounds = _content_row_bounds(scratch)
        if bounds is None:
            continue
        top = min(top, bounds[0])
        bottom = max(bottom, bounds[1])

    if bottom < top:
        return None  # 整段无可见内容

    top = max(0, top - margin)
    bottom = min(height - 1, bottom + margin)
    top -= top % 2  # 下取偶
    strip_h = bottom - top + 1
    if strip_h % 2:
        strip_h += 1
    strip_h = min(strip_h, height - top)
    if strip_h >= height * _STRIP_MIN_GAIN_RATIO:
        return None  # 并集太高，省不了多少，退回整帧
    return top, strip_h


# ---------------------------------------------------------------------------
# A2 方案 B：多条分离带（顶部标题 + 底部歌词等互不相交的内容块各开一条）
# ---------------------------------------------------------------------------
# 单条并集（方案 A）在内容劈成相隔很远的两块时会退化成近全高、不省。方案 B 把
# 互不相交的内容块拆成多条，竖向打包进**同一条** rawvideo pipe（省去多输入/多
# pipe 的复杂度），再用 ffmpeg split/crop/overlay 还原到各自原始 y。
_BAND_MERGE_GAP_PX = 64  # 相邻内容块间隔 ≤ 此值则并成一条（拆开不值当）


def _bands_enabled() -> bool:
    return os.environ.get("KROK_SUBTITLE_RENDER_BANDS", "1").strip().lower() not in (
        "0", "false", "no", "off",
    )


def _compute_content_bands(
    job: RenderJob,
    duration_ms: int,
    *,
    should_cancel: Callable[[], bool] | None = None,
    logger: Logger | None = None,
) -> list[tuple[int, int]] | None:
    """预扫整段，求互不相交的内容块 → 多条 ``(y_top, height)``（方案 B）。

    用 :func:`frame_content_intervals` 拿每帧的逐源（歌词+信号 / 标题）分段区间，
    跨帧汇总后按 ``_BAND_MERGE_GAP_PX`` 合并成不相交带；任一帧落在未迁移路径
    （竖排 / viewport 旋转 / 逐字 transition）→ 返回 ``None`` 让上层退回方案 A / 整帧。
    少于 2 条或打包高度省不下来时也返回 ``None``（交给方案 A 单条）。
    """
    margin = _strip_safety_margin(job)
    if margin is None:
        if logger is not None:
            logger(
                SourceMessage("检测到 char_drip / spin_flip 逐字剪切动画，纵向包络无可靠上界，多带渲染已禁用（改用整帧，剪切轨迹不会被裁）")
            )
        return None
    width, height = job.width, job.height
    total_frames = _frame_count(duration_ms, job.fps)
    times = _strip_sample_times(_job_tracks(job), job.style, duration_ms, total_frames, _job_roll_shift_ms(job))
    if not times:
        return None
    total_samples = len(times)
    last_bucket = -1
    monitor = active_export_monitor()
    if monitor is not None:
        monitor.set_stage(SourceMessage("预扫字幕范围"))

    extras = list(job.extra_tracks)
    collected: list[tuple[int, int]] = []
    for index, t_ms in enumerate(times):
        if should_cancel is not None and should_cancel():
            return None
        if monitor is not None:
            monitor.set_prescan(index + 1, total_samples)
        if logger is not None:
            percent = index * 100 // total_samples
            bucket = percent // 10
            if bucket != last_bucket:
                last_bucket = bucket
                logger(SourceMessage(
                    "预扫字幕渲染范围（多带）… {index}/{total_samples}（{percent}%）",
                    index=index, total_samples=total_samples, percent=percent
                ))
        if not frame_has_content(
            job.track,
            t_ms,
            job.style,
            extras,
            duration_ms=_paint_duration_ms(job),
            logical_w=width,
            logical_h=height,
            roll_shift_ms=_job_roll_shift_ms(job),
        ):
            continue
        intervals = frame_content_intervals(
            width,
            height,
            job.track,
            t_ms,
            job.style,
            extras,
            duration_ms=_paint_duration_ms(job),
            roll_shift_ms=_job_roll_shift_ms(job),
        )
        if intervals is None:
            return None  # 未迁移路径，方案 B 无法保证不漏像素
        collected.extend(intervals)
    if not collected:
        return None

    merged = _merge_intervals(collected, _BAND_MERGE_GAP_PX)
    padded = [
        (max(0, top - margin), min(height - 1, bottom + margin))
        for top, bottom in merged
    ]
    remerged = _merge_intervals(padded, 0)  # 加边后可能首尾相接，再并一次
    bands: list[tuple[int, int]] = []
    for top, bottom in remerged:
        top -= top % 2  # 下取偶
        band_h = bottom - top + 1
        if band_h % 2:
            band_h += 1
        band_h = min(band_h, height - top)
        bands.append((top, band_h))

    if len(bands) < 2:
        return None  # 单块 → 方案 A 单条更简单
    packed_h = sum(band_h for _top, band_h in bands)
    if packed_h >= height * _STRIP_MIN_GAIN_RATIO:
        return None  # 打包后省不了多少，退回方案 A / 整帧
    return bands


# 方案 B 的整帧 scratch（按尺寸缓存，避免逐帧分配；线程本地，兼容多进程 worker）。
_BAND_SCRATCH_LOCAL = threading.local()


def _band_full_frame_scratch(width: int, height: int, fmt: QImage.Format) -> QImage:
    """Return a reusable full-canvas scratch image for band slicing."""

    cache = getattr(_BAND_SCRATCH_LOCAL, "image", None)
    if (
        cache is None
        or cache.width() != width
        or cache.height() != height
        or cache.format() != fmt
    ):
        cache = QImage(width, height, fmt)
        _BAND_SCRATCH_LOCAL.image = cache
    return cache


def _paint_overlay_bands(
    buffer: QImage,
    track: TimingTrack,
    style: Style,
    t_ms: int,
    *,
    logical_w: int,
    logical_h: int,
    bands: list[tuple[int, int]],
    transparent: QColor,
    extra_tracks: tuple[TimingTrack, ...] = (),
    duration_ms: int | None = None,
    roll_shift_ms: int = 0,
) -> None:
    """把整帧字幕布局画进竖向打包的 ``buffer``（高 = 各 band 高之和）。

    渲染方式与整帧路径完全一致：先把整帧画进全尺寸 scratch，再把各 band 的
    原始行区间逐段拷进对应槽位 ``[packed_off, packed_off + height)``。此前
    的实现在同一 painter 上逐带 clip+translate 复用 ``paint_frame_to_painter``，
    跨带共享的布局/碰撞缓存会让个别装饰层落到错误行位（「强制顶底(N3)」
    关闭时贴底行出现幻影墨迹，2026-09），违反预览与导出严格一致的口径；
    先渲后切按构造保证 band 输出恒等于整帧渲染的对应行，同时省掉每带一次
    的全量绘制（N 带场景每帧只画一遍）。
    """
    buffer.fill(transparent)
    scratch = _band_full_frame_scratch(logical_w, logical_h, buffer.format())
    scratch.fill(transparent)
    paint_frame(
        scratch, track, t_ms, style, list(extra_tracks),
        duration_ms=duration_ms, roll_shift_ms=roll_shift_ms,
    )
    offsets = _packed_offsets(bands)
    # 按行区间做内存拷贝而非 drawImage：Qt 栅格化在两个 RGBA8888 图之间
    # 复制会走一遍预乘/反预乘往返，alpha=1 的抗锯齿边缘像素 RGB 会掉 1 级，
    # 破坏与整帧路径的逐位一致。
    scratch_bits = scratch.constBits()
    scratch_bits.setsize(scratch.sizeInBytes())
    buffer_bits = buffer.bits()
    buffer_bits.setsize(buffer.sizeInBytes())
    src = np.frombuffer(scratch_bits, dtype=np.uint8)
    dst = np.frombuffer(buffer_bits, dtype=np.uint8)
    s_bpl = scratch.bytesPerLine()
    b_bpl = buffer.bytesPerLine()
    for (band_top, band_h), packed_off in zip(bands, offsets):
        if s_bpl == b_bpl:
            dst[packed_off * b_bpl : (packed_off + band_h) * b_bpl] = src[
                band_top * s_bpl : (band_top + band_h) * s_bpl
            ]
        else:
            row_bytes = min(s_bpl, b_bpl)
            for r in range(band_h):
                dst[(packed_off + r) * b_bpl : (packed_off + r) * b_bpl + row_bytes] = src[
                    (band_top + r) * s_bpl : (band_top + r) * s_bpl + row_bytes
                ]


def _frame_bytes_bands(
    job: RenderJob,
    t_ms: int,
    bands: list[tuple[int, int]],
    transparent: QColor,
    buffer: QImage,
    empty_frame: bytes,
) -> bytes:
    """渲染一帧为打包 RGBA 字节：有内容画进复用 ``buffer``，否则返回预存全透明帧。"""
    if frame_has_content(
        job.track,
        t_ms,
        job.style,
        list(job.extra_tracks),
        duration_ms=_paint_duration_ms(job),
        logical_w=job.width,
        logical_h=job.height,
        roll_shift_ms=_job_roll_shift_ms(job),
    ):
        _paint_overlay_bands(
            buffer, job.track, job.style, t_ms,
            logical_w=job.width, logical_h=job.height,
            bands=bands, transparent=transparent,
            extra_tracks=job.extra_tracks,
            duration_ms=_paint_duration_ms(job),
            roll_shift_ms=_job_roll_shift_ms(job),
        )
        return _image_bytes(buffer)
    return empty_frame


# ---------------------------------------------------------------------------
# 帧写出：单进程 / 多进程（A3）
# ---------------------------------------------------------------------------


def _frame_bytes(
    job: RenderJob,
    t_ms: int,
    strip_top: int,
    transparent: QColor,
    buffer: QImage,
    empty_frame: bytes,
) -> bytes:
    """渲染一帧为 RGBA 字节：有内容则画进（复用的）``buffer``，否则返回预存全透明帧。"""
    if frame_has_content(
        job.track,
        t_ms,
        job.style,
        list(job.extra_tracks),
        duration_ms=_paint_duration_ms(job),
        logical_w=job.width,
        logical_h=job.height,
        roll_shift_ms=_job_roll_shift_ms(job),
    ):
        _paint_overlay_strip(
            buffer, job.track, job.style, t_ms,
            logical_w=job.width, logical_h=job.height,
            strip_top=strip_top, transparent=transparent,
            extra_tracks=job.extra_tracks,
            duration_ms=_paint_duration_ms(job),
            roll_shift_ms=_job_roll_shift_ms(job),
        )
        return _image_bytes(buffer)
    return empty_frame


def _write_frames_native(
    process: subprocess.Popen,
    job: RenderJob,
    total_frames: int,
    renderer_path: Path,
    should_cancel: Callable[[], bool] | None,
    on_progress: Callable[[int, int], None] | None,
    logger: Logger | None = None,
) -> None:
    """Write full-frame RGBA frames rendered by the native sidecar."""
    monitor = active_export_monitor()
    written = 0
    from functools import partial
    from krok_helper.subtitle_render.native.backend import skia_requested
    options = dict(width=job.width, height=job.height, fps=job.fps,
                   duration_ms=_paint_duration_ms(job), roll_shift_ms=_job_roll_shift_ms(job),
                   renderer_path=renderer_path, should_cancel=should_cancel)
    skia_active = skia_requested(job.use_skia_backend)
    if skia_active:
        from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess, SkiaSelection
        enabled = job.gpu_export_enabled
        if enabled is None:
            enabled = os.environ.get("KROK_SUBTITLE_GPU_EXPORT", "1").lower() not in {"0", "false", "off", "no"}
        factory = partial(SkiaRendererProcess, selection=SkiaSelection.from_environment(gpu_enabled=bool(enabled)), on_backend_info=logger)
        timestamps = [frame_timestamp(_export_start_frame(job) + index, job.fps) for index in range(total_frames)]
        frames_at_times = iter_native_rgba_frames_at_times(job.track, job.style, timestamps, process_factory=factory,
                                                          extra_tracks=list(job.extra_tracks), verify_frame_identity=True,
                                                          reuse_range_mapping=True, borrow_rgba=True,
                                                          **options)
        frames = (frame for _, frame in frames_at_times)
    else:
        frames = iter_native_rgba_frames(job.track, job.style, total_frames=total_frames,
                                         start_frame=_export_start_frame(job), **options)
    try:
        for frame in frames:
            if should_cancel is not None and should_cancel():
                raise ExportCancelled("已停止导出。")
            if monitor is not None:
                monitor.begin_write(written)
            try:
                process.stdin.write(frame)
            finally:
                if monitor is not None:
                    monitor.end_write(written)
            written += 1
            if monitor is not None:
                monitor.frame_written(written, total_frames)
            if on_progress is not None:
                on_progress(written, total_frames)
    finally:
        if skia_active:
            frames_at_times.close()


def _write_frames_gpu(
    process: subprocess.Popen,
    job: RenderJob,
    total_frames: int,
    renderer_path: Path,
    should_cancel: Callable[[], bool] | None,
    on_progress: Callable[[int, int], None] | None,
    logger: Logger,
    crop: tuple[int, int] | None = None,
    bands: list[tuple[int, int]] | None = None,
) -> None:
    """Write Direct2D band-readback frames to the existing ffmpeg pipe.

    Every ``GPU_RESTART_RECOVERY_FRAMES`` consecutive healthy frames restore
    one restart allowance; a sidecar failure resets the streak.
    """
    monitor = active_export_monitor()
    written = 0
    base_written = 0
    restart_attempts = 0
    consecutive_healthy_frames = 0
    budget = gpu_restart_budget()
    max_restarts_per_export = gpu_max_restarts_per_export()
    last_prepare_bucket = -1
    force_warp = _gpu_force_warp()
    packed_rgba = gpu_export_packed_enabled()
    worker_count = _gpu_export_worker_count(force_warp=force_warp)
    logger(SourceMessage(
        "GPU 字幕导出流水线: {workers} 个 worker{packing}", workers=worker_count,
        packing=SourceMessage("（packed RGBA）") if packed_rgba else "",
    ))
    diagnostics_enabled = _gpu_export_diagnostics_enabled()
    export_run_id = uuid.uuid4().hex
    export_started = time.perf_counter()
    ffmpeg_wait_seconds = 0.0
    gpu_diagnostics: dict[str, object] = {}
    frame_diagnostics_by_index: dict[int, dict[str, object]] = {}

    def on_prepare_progress(done: int, total: int) -> None:
        nonlocal last_prepare_bucket
        percent = 100 if total <= 0 else min(100, max(0, done * 100 // total))
        bucket = percent // 5
        if bucket == last_prepare_bucket:
            return
        last_prepare_bucket = bucket
        logger(SourceMessage("正在准备 GPU 字幕资源… {done}/{total}（{percent}%）", done=done, total=total, percent=percent))

    def on_diagnostics(values: dict[str, object]) -> None:
        gpu_diagnostics.update(values)

    def on_frame_diagnostics(values: dict[str, object]) -> None:
        local_index = int(values.get("frame_index", -1) or 0)
        row = dict(values)
        row["frame_index"] = base_written + local_index
        frame_diagnostics_by_index[base_written + local_index] = row

    def notify_repair(message: str) -> None:
        # 有 monitor 时它本身就是日志 sink（emit_log），不能再 logger() 一次，
        # 否则导出日志/状态栏会出现两条同样的修复消息。
        if monitor is not None:
            monitor.note_repair(message)
        else:
            logger(message)

    retry_in_progress = False
    last_stall_frame: int | None = None
    same_frame_stalls = 0
    while written < total_frames:
        base_written = written
        remaining = total_frames - written
        start_frame = _export_start_frame(job) + written
        # 重启后重新打印准备进度；原先的预扫/准备/流水线进度行保持不动。
        last_prepare_bucket = -1
        try:
            for frame in iter_gpu_rgba_frames(
                job.track,
                job.style,
                width=job.width,
                height=job.height,
                fps=job.fps,
                total_frames=remaining,
                duration_ms=_paint_duration_ms(job),
                roll_shift_ms=_job_roll_shift_ms(job),
                start_frame=start_frame,
                renderer_path=renderer_path,
                extra_tracks=list(job.extra_tracks),
                force_warp=force_warp,
                worker_count=worker_count,
                packed_rgba=packed_rgba,
                crop=crop,
                bands=bands,
                should_cancel=should_cancel,
                on_prepare_progress=on_prepare_progress,
                on_diagnostics=on_diagnostics if diagnostics_enabled else None,
                on_frame_diagnostics=(
                    on_frame_diagnostics if diagnostics_enabled else None
                ),
                logger=logger,
            ):
                if should_cancel is not None and should_cancel():
                    raise ExportCancelled("已停止导出。")
                # 先按「sidecar 已交出一帧」累计，再写管道：额度恢复衡量的是
                # GPU 进程是否持续健康，不把 ffmpeg 写盘慢/阻塞算到 GPU 头上。
                consecutive_healthy_frames += 1
                if consecutive_healthy_frames >= GPU_RESTART_RECOVERY_FRAMES:
                    consecutive_healthy_frames = 0
                    before_reward = budget.remaining
                    restored = budget.reward_healthy_streak()
                    if restored > before_reward:
                        notify_repair(
                            f"GPU 已连续渲染 {GPU_RESTART_RECOVERY_FRAMES} 帧正常，"
                            f"重启额度恢复为 {restored}/{budget.max_retries}"
                        )
                write_started = time.perf_counter()
                if monitor is not None:
                    monitor.begin_write(written)
                try:
                    process.stdin.write(frame)
                finally:
                    if monitor is not None:
                        monitor.end_write(written)
                stdin_block_ms = (time.perf_counter() - write_started) * 1000.0
                ffmpeg_wait_seconds += stdin_block_ms / 1000.0
                if diagnostics_enabled and written in frame_diagnostics_by_index:
                    frame_diagnostics_by_index[written]["stdin_block_ms"] = (
                        stdin_block_ms
                    )
                written += 1
                retry_in_progress = False
                if monitor is not None:
                    monitor.frame_written(written, total_frames)
                if on_progress is not None:
                    on_progress(written, total_frames)
            if written < total_frames:
                raise NativeRendererError(
                    SourceMessage("GPU 渲染器提前结束：只写入了 {written}/{total_frames} 帧", written=written, total_frames=total_frames)
                )
            break
        except ExportCancelled:
            if retry_in_progress:
                # 取消打断的是“还没真正开始的续渲”，不该永久吃掉一次额度。
                budget.refund()
            raise
        except NativeRendererError as exc:
            # 本次失效打断连续健康帧计数；重启后从 0 重新累计 30 帧。
            consecutive_healthy_frames = 0
            if should_cancel is not None and should_cancel():
                if retry_in_progress:
                    budget.refund()
                raise ExportCancelled("已停止导出。") from exc
            if not gpu_export_error_is_restartable(exc):
                raise
            if last_stall_frame == written:
                same_frame_stalls += 1
            else:
                last_stall_frame = written
                same_frame_stalls = 1
            if same_frame_stalls >= 3:
                message = (
                    SourceMessage(
                        "GPU 渲染进程在同一帧（第 {written} 帧）连续 {same_frame_stalls} 次停滞，判定为确定性失败，回退 CPU Painter 从头渲染",
                        written=written, same_frame_stalls=same_frame_stalls
                    )
                )
                notify_repair(message)
                raise
            if budget.max_retries <= 0:
                message = (
                    SourceMessage("GPU 重启额度为 0（已禁用），GPU 渲染进程失效后直接回退 CPU Painter 从头渲染")
                )
                notify_repair(message)
                raise
            if restart_attempts >= max_restarts_per_export:
                # 30 帧一次的额度恢复不能让单次导出无限续命：周期性失效的
                # sidecar 会在“30 帧→崩溃→再 30 帧”里一直重启下去。
                message = (
                    SourceMessage(
                        "本单 GPU 渲染进程重启已达 {max_restarts_per_export} 次上限，回退 CPU Painter 从头渲染",
                        max_restarts_per_export=max_restarts_per_export
                    )
                )
                notify_repair(message)
                raise NativeRendererError(message) from exc
            if not budget.consume():
                message = (
                    SourceMessage(
                        "GPU 渲染进程连续失效，{max_retries} 次重启额度已用完，回退 CPU Painter 从头渲染",
                        max_retries=budget.max_retries
                    )
                )
                notify_repair(message)
                raise
            retry_in_progress = True
            if should_cancel is not None and should_cancel():
                budget.refund()
                raise ExportCancelled("已停止导出。")
            restart_attempts += 1
            reason = _export_error_summary(exc, 200)
            logger(
                SourceMessage(
                    "GPU 渲染进程停滞/失效（{reason}），正在重启 GPU 进程并继续：第 {restart_attempts} 次重试，已写 {written}/{total_frames} 帧，从第 {written} 帧继续（剩余重启额度 {remaining}/{max_retries}）",
                    reason=reason, restart_attempts=restart_attempts, written=written,
                    total_frames=total_frames, remaining=budget.remaining,
                    max_retries=budget.max_retries
                )
            )
            if monitor is not None:
                monitor.note_sidecar_restart(
                    restart_attempts, written, total_frames, reason
                )

    if restart_attempts:
        logger(SourceMessage("GPU 渲染进程重启后已恢复并完成（本单共重试 {restart_attempts} 次）", restart_attempts=restart_attempts))
    if diagnostics_enabled:
        local_usage_mb = int(
            gpu_diagnostics.get("local_video_memory_usage_bytes", 0) or 0
        ) / (1024 * 1024)
        local_budget_mb = int(
            gpu_diagnostics.get("local_video_memory_budget_bytes", 0) or 0
        ) / (1024 * 1024)
        logger(
            SourceMessage(
                "GPU 导出诊断: ffmpeg 管道等待 {ffmpeg_wait_seconds:.3f}s；本地显存 {local_usage_mb:.1f}/{local_budget_mb:.1f} MiB",
                ffmpeg_wait_seconds=ffmpeg_wait_seconds, local_usage_mb=local_usage_mb,
                local_budget_mb=local_budget_mb
            )
        )
        try:
            _persist_gpu_export_diagnostics(
                job,
                export_run_id=export_run_id,
                total_wall_ms=(time.perf_counter() - export_started) * 1000.0,
                worker_count=worker_count,
                force_warp=force_warp,
                gpu_diagnostics=gpu_diagnostics,
                frame_diagnostics=[
                    frame_diagnostics_by_index[index]
                    for index in sorted(frame_diagnostics_by_index)
                ],
                crop=crop,
                bands=bands,
                logger=logger,
            )
        except (OSError, TypeError, ValueError) as exc:
            # 诊断落盘失败不能把已经渲完的导出判失败。
            logger(SourceMessage("GPU 导出诊断写入失败，已忽略: {exc}", exc=exc))


def _persist_gpu_export_diagnostics(
    job: RenderJob,
    *,
    export_run_id: str,
    total_wall_ms: float,
    worker_count: int,
    force_warp: bool,
    gpu_diagnostics: dict[str, object],
    frame_diagnostics: list[dict[str, object]],
    crop: tuple[int, int] | None,
    bands: list[tuple[int, int]] | None,
    logger: Logger,
) -> None:
    raw_dir = os.environ.get("KROK_SUBTITLE_GPU_EXPORT_DIAGNOSTICS_DIR", "").strip()
    if not raw_dir:
        return
    output_dir = Path(raw_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / f"{export_run_id}-frames.csv"
    json_path = output_dir / f"{export_run_id}-summary.json"
    if frame_diagnostics:
        fieldnames: list[str] = []
        for row in frame_diagnostics:
            for key in row:
                if key not in fieldnames:
                    fieldnames.append(key)
        with csv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(frame_diagnostics)

    aggregates: dict[str, dict[str, float]] = {}
    numeric_fields = {
        key
        for row in frame_diagnostics
        for key, value in row.items()
        if isinstance(value, (int, float)) and key not in {"frame_index", "t_ms"}
    }
    for field in sorted(numeric_fields):
        values = [float(row[field]) for row in frame_diagnostics if field in row]
        if not values:
            continue
        ordered = sorted(values)
        p95_index = min(len(ordered) - 1, int(len(ordered) * 0.95))
        aggregates[field] = {
            "mean": statistics.fmean(values),
            "p50": statistics.median(values),
            "p95": ordered[p95_index],
            "min": min(values),
            "max": max(values),
        }
    summary = {
        "export_run_id": export_run_id,
        "git_commit": _git_commit_for_diagnostics(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "width": job.width,
        "height": job.height,
        "fps": job.fps,
        "duration_ms": job.duration_ms,
        "encoder_mode": job.encoder_mode,
        "codec": job.codec,
        "preset": job.preset,
        "crf": job.crf,
        "background_kind": _resolved_background(job).kind,
        "preview_enabled": False,
        "worker_count": worker_count,
        "force_warp": force_warp,
        "crop": list(crop) if crop is not None else None,
        "bands": [list(band) for band in bands] if bands is not None else None,
        "frames": len(frame_diagnostics),
        "total_wall_ms": total_wall_ms,
        "gpu": gpu_diagnostics,
        "aggregates": aggregates,
        "frame_csv": str(csv_path),
    }
    json_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    logger(SourceMessage("GPU 导出诊断已写入: {json_path}", json_path=json_path))


def _git_commit_for_diagnostics() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parents[3],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _write_frames_single(
    process: subprocess.Popen,
    job: RenderJob,
    strip_top: int,
    render_h: int,
    total_frames: int,
    should_cancel: Callable[[], bool] | None,
    on_progress: Callable[[int, int], None] | None,
) -> None:
    """单进程逐帧渲染并按序写入 ffmpeg stdin。"""
    monitor = active_export_monitor()
    buffer = QImage(job.width, render_h, QImage.Format.Format_RGBA8888)
    transparent = QColor(0, 0, 0, 0)
    empty_frame = bytes(job.width * render_h * 4)
    for index in range(total_frames):
        if should_cancel is not None and should_cancel():
            terminate_process(process)
            raise ExportCancelled("已停止导出。")
        t_ms = frame_timestamp(_export_start_frame(job) + index, job.fps)
        if monitor is not None:
            monitor.begin_frame(index)
        frame = _frame_bytes(job, t_ms, strip_top, transparent, buffer, empty_frame)
        if monitor is not None:
            monitor.end_frame(index)
            monitor.begin_write(index)
        try:
            process.stdin.write(frame)
        finally:
            if monitor is not None:
                monitor.end_write(index)
        if monitor is not None:
            monitor.frame_written(index + 1, total_frames)
        if on_progress is not None:
            on_progress(index + 1, total_frames)


# 改用 apply_async + 有界在飞窗口：同时未消费的 chunk 结果条数与字节数都封顶。
_MULTIPROC_POLL_INTERVAL_S = 0.5  # 等待结果的单次轮询时长（期间响应取消）
# worker 逐帧共享心跳的存活判据下限：单帧再重也不至于 3 分钟渲不出来，
# 避免按旧「chunk 字节数」公式在超慢机器上误杀。
_MULTIPROC_MIN_LIVENESS_GRACE_S = 180.0


def _multiprocess_liveness_grace_s(chunk_frames: int, frame_bytes: int) -> float:
    """Per-chunk liveness grace; an explicit env override wins over the floor.

    The 180s floor protects slow machines from the old byte-based formula, but
    support/debug must still be able to set a tighter
    ``KROK_SUBTITLE_RENDER_STALL_TIMEOUT_S`` intentionally.
    """

    base = _resolve_stall_timeout_s(chunk_frames, frame_bytes)
    raw = os.environ.get("KROK_SUBTITLE_RENDER_STALL_TIMEOUT_S", "").strip()
    if raw:
        try:
            if float(raw) > 0:
                return base
        except ValueError:
            pass
    return max(base, _MULTIPROC_MIN_LIVENESS_GRACE_S)


def _shared_counter_value(counter) -> int:
    """Read a multiprocessing shared counter without ever blocking on its lock.

    计数器只用于“还在推进”的存活判断，不是精确帧账本；锁无关读取即使偶发
    读到更新中的值也只影响一拍心跳。绝不能在 worker 被系统杀死后卡在
    ``get_lock()``（那会让导出线程永久挂住、取消也观察不到）。
    """

    if counter is None:
        return 0
    try:
        return max(int(counter.value), 0)
    except Exception:  # noqa: BLE001 - diagnostics must never abort an export
        return 0


def _drain_pending_head(
    pending: "deque",
    stall_timeout_s: float,
    *,
    should_cancel: Callable[[], bool] | None = None,
    monitor=None,
    progress_counter=None,
) -> bytes:
    """按序取队头 chunk 结果；等待期间以短轮询响应取消，并维护存活判据。

    单次 ``AsyncResult.get`` 长阻塞期间既无法取消也探测不到停滞，这里每
    ``_MULTIPROC_POLL_INTERVAL_S`` 秒醒来一次：用户停止导出立即抛
    ``ExportCancelled``；有 worker 共享心跳时按「多久没有新帧」判停滞
    （慢机器渲一帧很久也不会被误杀），没有心跳时退回旧的绝对截止时间。
    """
    import multiprocessing as mp

    result = pending.popleft()
    poll_s = _MULTIPROC_POLL_INTERVAL_S
    grace_s = max(stall_timeout_s, poll_s)
    now = time.monotonic()
    deadline = now + grace_s
    last_progress = now
    last_count = _shared_counter_value(progress_counter)
    while True:
        try:
            return result.get(timeout=poll_s)
        except mp.TimeoutError:
            pass
        except (ExportCancelled, ProcessingError):
            raise
        except Exception as exc:
            # worker 内的 MemoryError / MaybeEncodingError / 渲染异常原样冒泡会
            # 绕过外层 ffmpeg 清理分支（不是 ProcessingError/OSError），统一
            # 包装后再抛。
            raise ProcessingError(
                SourceMessage(
                    "渲染 worker 异常（{error_type}: {exc}），导出中止；可尝试调低导出分辨率或在环境变量 KROK_SUBTITLE_RENDER_WORKERS 中减少进程数",
                    error_type=type(exc).__name__, exc=exc
                )
            ) from exc
        if should_cancel is not None and should_cancel():
            raise ExportCancelled("已停止导出。")
        now = time.monotonic()
        if progress_counter is None:
            if now >= deadline:
                raise ProcessingError(
                    SourceMessage(
                        "渲染 worker 超过 {stall_timeout_s:.0f}s 无响应（可能被系统因内存不足终止），导出中止；可尝试调低导出分辨率或在环境变量 KROK_SUBTITLE_RENDER_WORKERS 中减少进程数",
                        stall_timeout_s=stall_timeout_s
                    )
                )
            continue
        # worker 每渲一帧就推进共享计数——这是真正的存活心跳，不是总时长。
        count = _shared_counter_value(progress_counter)
        if count != last_count:
            last_count = count
            last_progress = now
        if monitor is not None:
            monitor.set_rendered_frames(count)
            monitor.set_stage(
                SourceMessage("等待渲染 worker"),
                SourceMessage("已渲染 {count} 帧，最近推进 {seconds:.0f}s 前", count=count, seconds=now - last_progress),
            )
        if now - last_progress >= grace_s:
            raise ProcessingError(
                SourceMessage(
                    "渲染 worker 已 {seconds:.0f}s 没有渲出新帧（最近进度：{count} 帧；可能被系统因内存不足终止或卡在某个特效），导出中止；可尝试调低导出分辨率或在环境变量 KROK_SUBTITLE_RENDER_WORKERS 中减少进程数",
                    seconds=now - last_progress, count=count
                )
            )


def _iter_ordered_pool_results(
    pool,
    task_fn,
    tasks,
    *,
    window: int,
    stall_timeout_s: float,
    should_cancel: Callable[[], bool] | None = None,
    monitor=None,
    progress_counter=None,
):
    """apply_async 按序产出 chunk 结果，同时在飞条数不超过 ``window``。

    严格按提交顺序 ``.get()`` 队头结果以保序；窗口堵满时暂停派发新任务，
    从而把主进程内已完成未消费结果的内存峰值钉在 window×chunk 字节内。
    """
    pending: deque = deque()
    try:
        for task in tasks:
            while len(pending) >= window:
                yield _drain_pending_head(
                    pending,
                    stall_timeout_s,
                    should_cancel=should_cancel,
                    monitor=monitor,
                    progress_counter=progress_counter,
                )
            pending.append(pool.apply_async(task_fn, (task,)))
        while pending:
            yield _drain_pending_head(
                pending,
                stall_timeout_s,
                should_cancel=should_cancel,
                monitor=monitor,
                progress_counter=progress_counter,
            )
    finally:
        # 提前退出（取消 / 异常）时丢弃剩余句柄；池由调用方 terminate。
        pending.clear()


# worker 进程内的渲染上下文（spawn 后由 _render_worker_init 一次性建立）。
_W_CTX: dict = {}


def _render_worker_init(
    job: RenderJob,
    strip_top: int,
    render_h: int,
    progress_counter=None,
) -> None:
    """worker 初始化：建本进程 QApplication（继承父 QT_QPA_PLATFORM，字体一致）+ 复用缓冲。"""
    from PyQt6.QtWidgets import QApplication

    _W_CTX["app"] = QApplication.instance() or QApplication([])
    _W_CTX["job"] = job
    _W_CTX["strip_top"] = strip_top
    _W_CTX["buffer"] = QImage(job.width, render_h, QImage.Format.Format_RGBA8888)
    _W_CTX["transparent"] = QColor(0, 0, 0, 0)
    _W_CTX["empty_frame"] = bytes(job.width * render_h * 4)
    _W_CTX["progress_counter"] = progress_counter


def _render_worker_chunk(task: tuple[int, int]) -> bytes:
    """渲染连续一段帧 ``[start, start+count)`` 为拼接的 RGBA 字节。"""
    start, count = task
    job = _W_CTX["job"]
    strip_top = _W_CTX["strip_top"]
    buffer = _W_CTX["buffer"]
    transparent = _W_CTX["transparent"]
    empty_frame = _W_CTX["empty_frame"]
    counter = _W_CTX.get("progress_counter")
    out = bytearray()
    for index in range(start, start + count):
        t_ms = frame_timestamp(_export_start_frame(job) + index, job.fps)
        out += _frame_bytes(job, t_ms, strip_top, transparent, buffer, empty_frame)
        if counter is not None:
            # 逐帧心跳：父进程据此判断「还在渲」而不是按总时长拍脑袋超时。
            # 锁无关递增（只用于存活信号，偶发丢一拍不影响判断）。
            counter.value += 1
    return bytes(out)


def _write_frames_multiprocess(
    process: subprocess.Popen,
    job: RenderJob,
    strip_top: int,
    render_h: int,
    total_frames: int,
    worker_count: int,
    should_cancel: Callable[[], bool] | None,
    on_progress: Callable[[int, int], None] | None,
    logger: Logger | None = None,
) -> None:
    """多进程并行渲染：worker 池各渲一段，主进程按序收回并写入 ffmpeg stdin。

    apply_async + 有界在飞窗口保序消费（替代 imap 的无界结果积压），4K 下
    已完成未消费的 chunk 结果内存峰值封顶在 _MULTIPROC_MAX_PENDING_BYTES；
    单帧巨大时按预算降低实际 worker 数（不放大窗口）。取消 / 异常时
    terminate 整池；停滞判据用 worker 逐帧推进的共享计数（心跳），不是
    固定总时长。
    """
    import multiprocessing as mp

    monitor = active_export_monitor()
    chunk = _resolve_chunk_size(job, render_h, total_frames, worker_count)
    tasks = [(start, min(chunk, total_frames - start)) for start in range(0, total_frames, chunk)]
    frame_bytes = job.width * render_h * 4
    available_memory = _available_system_memory_bytes()
    pending_budget = _resolve_pending_memory_budget(available_memory)
    effective_workers = _resolve_effective_worker_count(
        worker_count,
        chunk,
        frame_bytes,
        available_memory_bytes=available_memory,
        pending_budget_bytes=pending_budget,
    )
    if effective_workers < worker_count and logger is not None:
        logger(
            SourceMessage(
                "内存预算限制：渲染进程数从 {worker_count} 降至 {effective_workers}（在飞结果预算 {budget_mb:.0f} MiB）",
                worker_count=worker_count, effective_workers=effective_workers,
                budget_mb=pending_budget / 1048576
            )
        )
    window = _resolve_pending_window(
        effective_workers,
        chunk,
        frame_bytes,
        pending_budget_bytes=pending_budget,
    )
    stall_timeout_s = _multiprocess_liveness_grace_s(chunk, frame_bytes)
    ctx = mp.get_context("spawn")
    progress_counter = ctx.Value("q", 0, lock=False)
    pool = ctx.Pool(
        effective_workers,
        initializer=_render_worker_init,
        initargs=(job, strip_top, render_h, progress_counter),
    )
    written = 0
    try:
        results = _iter_ordered_pool_results(
            pool,
            _render_worker_chunk,
            tasks,
            window=window,
            stall_timeout_s=stall_timeout_s,
            should_cancel=should_cancel,
            monitor=monitor,
            progress_counter=progress_counter,
        )
        # 不用 zip：CPython 的 zip 会复用结果元组，旧 blob 在生成器推进补交
        # 任务期间仍被元组持有；手动配对 + del 让已完成结果的存活峰值严格
        # 等于 window×chunk。
        task_iter = iter(tasks)
        for blob in results:
            _start, count = next(task_iter)
            try:
                if should_cancel is not None and should_cancel():
                    terminate_process(process)
                    raise ExportCancelled("已停止导出。")
                if monitor is not None:
                    monitor.set_stage(SourceMessage("多进程渲染"))
                    monitor.begin_write(written)
                try:
                    process.stdin.write(blob)
                finally:
                    if monitor is not None:
                        monitor.end_write(written)
                written += count
                if monitor is not None:
                    monitor.frame_written(written, total_frames)
                if on_progress is not None:
                    on_progress(written, total_frames)
            finally:
                # 写入/进度回调（可能抛异常）结束后都立即释放消费者侧引用，
                # 下一次 next() 补交任务时存活峰值严格等于 window×chunk
                del blob
    finally:
        # 无论正常完成 / 取消 / 异常，都强制收掉 workers（可能仍有在飞任务）。
        pool.terminate()
        pool.join()


def _write_frames_single_bands(
    process: subprocess.Popen,
    job: RenderJob,
    bands: list[tuple[int, int]],
    packed_h: int,
    total_frames: int,
    should_cancel: Callable[[], bool] | None,
    on_progress: Callable[[int, int], None] | None,
) -> None:
    """单进程逐帧渲染（方案 B 打包多带）并按序写入 ffmpeg stdin。"""
    monitor = active_export_monitor()
    buffer = QImage(job.width, packed_h, QImage.Format.Format_RGBA8888)
    transparent = QColor(0, 0, 0, 0)
    empty_frame = bytes(job.width * packed_h * 4)
    for index in range(total_frames):
        if should_cancel is not None and should_cancel():
            terminate_process(process)
            raise ExportCancelled("已停止导出。")
        t_ms = frame_timestamp(_export_start_frame(job) + index, job.fps)
        if monitor is not None:
            monitor.begin_frame(index)
        frame = _frame_bytes_bands(
            job, t_ms, bands, transparent, buffer, empty_frame
        )
        if monitor is not None:
            monitor.end_frame(index)
            monitor.begin_write(index)
        try:
            process.stdin.write(frame)
        finally:
            if monitor is not None:
                monitor.end_write(index)
        if monitor is not None:
            monitor.frame_written(index + 1, total_frames)
        if on_progress is not None:
            on_progress(index + 1, total_frames)


# worker 进程内的多带渲染上下文（spawn 后由 _render_worker_init_bands 建立）。
_WB_CTX: dict = {}


def _render_worker_init_bands(
    job: RenderJob,
    bands: list[tuple[int, int]],
    packed_h: int,
    progress_counter=None,
) -> None:
    from PyQt6.QtWidgets import QApplication

    _WB_CTX["app"] = QApplication.instance() or QApplication([])
    _WB_CTX["job"] = job
    _WB_CTX["bands"] = bands
    _WB_CTX["buffer"] = QImage(job.width, packed_h, QImage.Format.Format_RGBA8888)
    _WB_CTX["transparent"] = QColor(0, 0, 0, 0)
    _WB_CTX["empty_frame"] = bytes(job.width * packed_h * 4)
    _WB_CTX["progress_counter"] = progress_counter


def _render_worker_chunk_bands(task: tuple[int, int]) -> bytes:
    start, count = task
    job = _WB_CTX["job"]
    bands = _WB_CTX["bands"]
    buffer = _WB_CTX["buffer"]
    transparent = _WB_CTX["transparent"]
    empty_frame = _WB_CTX["empty_frame"]
    counter = _WB_CTX.get("progress_counter")
    out = bytearray()
    for index in range(start, start + count):
        t_ms = frame_timestamp(_export_start_frame(job) + index, job.fps)
        out += _frame_bytes_bands(job, t_ms, bands, transparent, buffer, empty_frame)
        if counter is not None:
            counter.value += 1
    return bytes(out)


def _write_frames_multiprocess_bands(
    process: subprocess.Popen,
    job: RenderJob,
    bands: list[tuple[int, int]],
    packed_h: int,
    total_frames: int,
    worker_count: int,
    should_cancel: Callable[[], bool] | None,
    on_progress: Callable[[int, int], None] | None,
    logger: Logger | None = None,
) -> None:
    """多进程并行渲染（方案 B 打包多带），主进程按序收回写入 ffmpeg stdin。

    与 _write_frames_multiprocess 相同的有界在飞窗口 + 预算内降 worker +
    逐帧心跳存活判据。"""
    import multiprocessing as mp

    monitor = active_export_monitor()
    chunk = _resolve_chunk_size(job, packed_h, total_frames, worker_count)
    tasks = [(start, min(chunk, total_frames - start)) for start in range(0, total_frames, chunk)]
    frame_bytes = job.width * packed_h * 4
    available_memory = _available_system_memory_bytes()
    pending_budget = _resolve_pending_memory_budget(available_memory)
    effective_workers = _resolve_effective_worker_count(
        worker_count,
        chunk,
        frame_bytes,
        available_memory_bytes=available_memory,
        pending_budget_bytes=pending_budget,
    )
    if effective_workers < worker_count and logger is not None:
        logger(
            SourceMessage(
                "内存预算限制：渲染进程数从 {worker_count} 降至 {effective_workers}（在飞结果预算 {budget_mb:.0f} MiB）",
                worker_count=worker_count, effective_workers=effective_workers,
                budget_mb=pending_budget / 1048576
            )
        )
    window = _resolve_pending_window(
        effective_workers,
        chunk,
        frame_bytes,
        pending_budget_bytes=pending_budget,
    )
    stall_timeout_s = _multiprocess_liveness_grace_s(chunk, frame_bytes)
    ctx = mp.get_context("spawn")
    progress_counter = ctx.Value("q", 0, lock=False)
    pool = ctx.Pool(
        effective_workers,
        initializer=_render_worker_init_bands,
        initargs=(job, bands, packed_h, progress_counter),
    )
    written = 0
    try:
        results = _iter_ordered_pool_results(
            pool,
            _render_worker_chunk_bands,
            tasks,
            window=window,
            stall_timeout_s=stall_timeout_s,
            should_cancel=should_cancel,
            monitor=monitor,
            progress_counter=progress_counter,
        )
        # 同 _write_frames_multiprocess：手动配对 + del，避免 zip 元组在生成器
        # 推进期间持有旧 blob。
        task_iter = iter(tasks)
        for blob in results:
            _start, count = next(task_iter)
            try:
                if should_cancel is not None and should_cancel():
                    terminate_process(process)
                    raise ExportCancelled("已停止导出。")
                if monitor is not None:
                    monitor.set_stage(SourceMessage("多进程多带渲染"))
                    monitor.begin_write(written)
                try:
                    process.stdin.write(blob)
                finally:
                    if monitor is not None:
                        monitor.end_write(written)
                written += count
                if monitor is not None:
                    monitor.frame_written(written, total_frames)
                if on_progress is not None:
                    on_progress(written, total_frames)
            finally:
                # 写入/进度回调（可能抛异常）结束后都立即释放消费者侧引用，
                # 下一次 next() 补交任务时存活峰值严格等于 window×chunk
                del blob
    finally:
        pool.terminate()
        pool.join()


def _render_overlay_frame(
    track: TimingTrack,
    style: Style,
    t_ms: int,
    width: int,
    height: int,
) -> bytes:
    image = QImage(width, height, QImage.Format.Format_RGBA8888)
    image.fill(QColor(0, 0, 0, 0))
    paint_frame(image, track, t_ms, style)
    return _image_bytes(image)


def _drain_process_output(
    process: subprocess.Popen,
    logger: Logger,
    output_tail: deque[str] | None = None,
    monitor=None,
) -> None:
    if process.stdout is None:
        return
    for raw in process.stdout:
        if isinstance(raw, bytes):
            line = raw.decode("utf-8", errors="replace").strip()
        else:
            line = str(raw).strip()
        if not line:
            continue
        parsed = parse_ffmpeg_progress_line(line)
        if parsed is not None:
            # -progress 是机器心跳，不进 UI/日志、也不进失败提示尾巴；
            # 由看门狗按批次汇总成可读状态。遥测钩子异常绝不能把排水线程
            # 弄死（否则 ffmpeg 的 stderr 管道填满会把导出卡死）。
            if monitor is not None:
                try:
                    monitor.observe_ffmpeg_progress(*parsed)
                except Exception:  # noqa: BLE001 - telemetry only
                    pass
            continue
        if output_tail is not None:
            output_tail.append(line)
        logger(line)


# 硬件编码器初始化失败自动回退 CPU 的适配范围：auto 模式按 ffmpeg -encoders
# 名单选硬编，不验证能否真正初始化（无 N 卡 / 驱动过旧 / 会话占满都会在写
# 第一批帧时断管退出），各硬编后端允许换 CPU 重试一次。
_HW_ENCODER_NAMES = frozenset(
    {
        "h264_nvenc",
        "hevc_nvenc",
        "h264_qsv",
        "hevc_qsv",
        "h264_amf",
        "hevc_amf",
        "h264_videotoolbox",
        "hevc_videotoolbox",
    }
)


def _should_retry_encoder_with_cpu(
    command: list[str], output_tail: deque[str],
) -> bool:
    """硬编初始化/会话/显存类错误用 CPU 编码重试一次。

    输出目录不可写、输入损坏、磁盘满等与硬编无关的失败不重试，
    避免长视频在必然失败时白跑第二遍；CPU 命令（libx264/libx265）
    不含硬编编码器名，也不会重试。
    """

    if not any(part in _HW_ENCODER_NAMES for part in command):
        return False
    output = "\n".join(output_tail).lower()
    markers = (
        "amf_",
        "createcomponent",
        "no capable devices",
        # NVENC：无驱动 / 驱动过旧 / 无 N 卡 / 会话占满
        "cannot load nvcuda",
        "minimum required nvidia driver",
        "openencodesessionex",
        "initializeencoder failed",
        "no nvidia devices",
        # QSV：运行时建不起 MFX 会话（-encoders 名单存在 ≠ 核显可用）
        "mfx session",
        # VideoToolbox: busy/unsupported hardware, or an x86 FFmpeg on ARM.
        "cannot create compression session",
        "hardware encoder may be busy",
        "error setting bitrate property",
        "unknown encoder",
        "out of memory",
        "cannot allocate memory",
        "failed to initialise",
        "failed to initialize",
        "error while opening encoder",
        "error initializing output stream",
        "device removed",
    )
    return any(marker in output for marker in markers)


_FFMPEG_FAILURE_HINTS: tuple[tuple[str, str], ...] = (
    ("no space left", "磁盘空间不足，请清理后重试"),
    ("disk full", "磁盘空间不足，请清理后重试"),
    (
        "permission denied",
        "输出文件或素材无写入权限/正被其他程序占用（如播放器、杀毒软件），关闭后重试",
    ),
    ("read-only file system", "输出位置是只读的，请更换输出文件夹"),
    ("input/output error", "磁盘读写错误，请检查磁盘状态"),
    (
        "no such file or directory",
        "素材或输出路径在导出过程中失效（被移动、删除或改名）",
    ),
    ("invalid data found", "输入素材读取失败或已损坏"),
    ("cannot allocate memory", "内存不足，请关闭其他程序或减少并行 worker 后重试"),
)


def _ffmpeg_failure_hint(output_tail: deque[str]) -> str:
    """从 ffmpeg 输出尾部识别常见失败原因，翻译成一句中文解释。

    这些失败最终都表现为断管或非零退出码，光看通用报错无法定位；ffmpeg 的
    stderr 已由排水线程收进 ``output_tail``。命中已知标记给翻译；未命中时
    附上原始输出的最后几行，一个字都不输出则明确指出「被强制终止」——
    这两种形态（裸 errno 32）是最难排查的，不能再让用户对着空提示猜。
    """

    output = "\n".join(output_tail).lower()
    for marker, hint in _FFMPEG_FAILURE_HINTS:
        if marker in output:
            return f"（疑似原因：{hint}）"
    tail_lines = [line.strip() for line in output_tail if line.strip()]
    if tail_lines:
        quoted = " | ".join(line[-160:] for line in tail_lines[-3:])
        return f"（ffmpeg 原始输出末尾：{quoted}）"
    return (
        "（ffmpeg 未输出任何错误信息就退出了：常见于系统内存耗尽时进程被强制"
        "终止，或被杀毒软件拦截；可关闭其他程序、调低导出分辨率或减少并行"
        " worker 后重试）"
    )


def _output_format_label(output_format: str) -> str:
    if output_format == OUTPUT_FORMAT_PNG_TRANSPARENT:
        return "PNG 序列（透明字幕）"
    if output_format == OUTPUT_FORMAT_PNG_COMPOSITED:
        return "PNG 序列（含背景）"
    if output_format == OUTPUT_FORMAT_MOV_TRANSPARENT:
        return "ProRes 4444（透明）"
    if output_format == OUTPUT_FORMAT_MOV_QTRLE:
        return "QuickTime 动画（透明）"
    return "MP4"


def _sequence_frame_count(job: RenderJob) -> int:
    """Count this sequence's frames (``<名称>_*.png``) in the output folder."""

    directory = job.output_path
    if not directory.is_dir():
        return 0
    prefix = f"{directory.name}_"
    return sum(
        1
        for entry in directory.iterdir()
        if entry.name.startswith(prefix) and entry.name.endswith(".png")
    )


def _unlink_with_retry(path: Path, *, attempts: int = 4, delay_s: float = 0.3) -> bool:
    """删除文件，容忍 Windows 杀软扫描刚写完的帧文件造成的短暂句柄占用。

    取消导出后立刻清理半成品时，杀毒软件可能正在扫描刚落盘的 PNG/MOV，
    ``unlink`` 会以 ``PermissionError`` 失败；重试几次即可通过，全部失败才
    返回 ``False``（调用方记日志，用户可稍后手动删除）。
    """

    for attempt in range(attempts):
        try:
            path.unlink(missing_ok=True)
            return True
        except PermissionError:
            if attempt == attempts - 1:
                return False
            time.sleep(delay_s)
    return False


def _remove_incomplete_sequence(job: RenderJob, logger: Logger) -> None:
    """删掉这次 PNG 序列导出留下的半成品帧；目录里的其他文件一律不碰。

    只按本序列 ``<名称>_*.png`` 的帧名模式删除（导出目录要么是本次新建的、
    要么已通过非空拦截，不会混入素材），删完后目录已空则顺手移除目录本身。
    """

    directory = job.output_path
    prefix = f"{directory.name}_"
    removed = 0
    try:
        for entry in list(directory.iterdir()):
            if not entry.name.startswith(prefix) or not entry.name.endswith(".png"):
                continue
            if _unlink_with_retry(entry):
                removed += 1
            else:
                logger(SourceMessage("清理未完成的 PNG 序列帧失败（文件被占用）: {entry}", entry=entry))
    except OSError as exc:
        logger(SourceMessage("清理未完成的 PNG 序列帧失败: {directory} ({exc})", directory=directory, exc=exc))
        return
    logger(SourceMessage("已清理未完成的 PNG 序列输出: {directory}（{removed} 帧）", directory=directory, removed=removed))
    try:
        directory.rmdir()
    except OSError:
        # 目录里还剩用户自己的文件（或删除竞态），保留目录即可。
        pass


def _remove_incomplete_output(job: RenderJob, logger: Logger) -> None:
    """删掉这次导出留下的半成品；素材文件一律不碰。

    导出名和背景视频同名时 ``output_path`` 指的就是用户的源素材：ffmpeg 会拒绝
    「输出即输入」并原样留下文件，这里若照删不误，用户丢的是源视频。正常流程有
    :func:`ensure_output_is_not_input` 提前拦截，这里是最后一道闸。
    """

    output_path = job.output_path
    if not output_path.exists():
        return
    if is_png_sequence(job.output_format):
        _remove_incomplete_sequence(job, logger)
        return
    for source in _job_input_paths(job):
        if _is_same_path(output_path, source):
            logger(SourceMessage("输出路径就是素材本身，已跳过清理以免删除源文件: {output_path}", output_path=output_path))
            return
    try:
        if _unlink_with_retry(output_path):
            logger(SourceMessage("已清理未完成的输出文件: {output_path}", output_path=output_path))
        else:
            logger(SourceMessage("清理未完成的输出文件失败（文件被占用，稍后可手动删除）: {output_path}", output_path=output_path))
    except OSError as exc:
        logger(SourceMessage("清理未完成的输出文件失败: {output_path} ({exc})", output_path=output_path, exc=exc))
