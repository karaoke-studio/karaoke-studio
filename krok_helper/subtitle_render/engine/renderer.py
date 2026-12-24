"""ffmpeg rawvideo pipe renderer for subtitle videos.

The Skia sidecar renders transparent subtitle frames and ffmpeg composes them
over the background. Audio is copied from the background video when present.
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from collections import deque
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Callable

from krok_helper.messages import SourceMessage, exception_message
from krok_helper.errors import ExportCancelled, ProcessingError
from krok_helper.subtitle_render.domain.frame_rate import frame_count, frame_timestamp, frame_rate
from krok_helper.subtitle_render.engine.export.export_range import resolve_export_range
from krok_helper.ffmpeg import _build_subprocess_kwargs, find_tool, terminate_process
from krok_helper.process_priority import lower_process_priority
from krok_helper.subtitle_render.engine.export.encoder_probe import (
    KIND_LABELS,
    STATUS_NO_DEVICE,
    encoder_problem,
)
from krok_helper.subtitle_render.engine.export import encoder_probe
from krok_helper.subtitle_render.engine.export.encoder_select import (
    ENCODER_AUTO,
    ENCODER_CPU,
    ENCODER_VIDEOTOOLBOX,
    auto_encoder_probes,
    ffmpeg_path_for_encoder,
    format_quality,
    normalize_encoder_mode,
    normalize_video_codec,
    probe_encoder_mode,
    probe_kind,
    resolve_encoder_mode,
    unused_gpu_reminder,
    resolved_encoder_label,
)
from krok_helper.subtitle_render.engine.export.export_command import (
    build_render_command,
    subtitle_pipe_format,
    deinterlace_video_filter as _deinterlace_video_filter,
)
from krok_helper.subtitle_render.engine.export.io_paths import is_remote_path
from krok_helper.subtitle_render.engine.export.native_export import iter_native_rgba_frames_at_times
from krok_helper.subtitle_render.engine.export.worker_benchmark import profile_context
from krok_helper.subtitle_render.engine.export.progress_watchdog import (
    active_export_monitor,
    parse_ffmpeg_progress_line,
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
    resolve_duration_ms as _resolve_duration_ms,
    resolve_roll_timeline as _resolve_roll_plan,
    resolved_background as _resolved_background,
    validate_render_job as _validate_job,
)
from krok_helper.subtitle_render.native.sidecar import NativeRendererError
from krok_helper.subtitle_render.native.skia_backend import (
    SkiaGpuDeviceError,
    SkiaRendererProcess,
    SkiaSelection,
    resolve_skia_renderer_path,
)
from krok_helper.types import Logger


def _export_error_summary(error: BaseException, limit: int) -> str:
    """Keep backend message fields available when the GUI displays export retries."""
    message = exception_message(error)
    if isinstance(message, SourceMessage):
        if len(message) <= limit:
            return message
        return SourceMessage("{reason:.{width}s}...", reason=message, width=limit - 3)
    summary = " ".join(message.split())
    return summary if len(summary) <= limit else summary[:limit - 3] + "..."


def render_subtitle_video(
    job: RenderJob,
    *,
    ffmpeg_dir: Path | None = None,
    nvenc_ffmpeg_dir: Path | None = None,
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
            replace(job, **changes), ffmpeg_dir=ffmpeg_dir, nvenc_ffmpeg_dir=nvenc_ffmpeg_dir, logger=logger,
            should_cancel=should_cancel, on_process_started=on_process_started,
            on_progress=on_progress, preview_image_path=preview_image_path,
            preview_width=preview_width,
        )


def _preflight_hardware_encoder(job: RenderJob, ffmpeg_path: str, logger: Logger) -> RenderJob:
    """Check NVENC, QSV or AMF with a trial encode before an MP4 export uses it.

    Automatic selection then skips encoders that cannot run; an explicit
    choice that cannot run switches to CPU encoding up front, with FFmpeg's
    reason in the log, instead of failing on the first frames and starting over.
    """
    if job.output_format != OUTPUT_FORMAT_MP4:
        return job
    mode = normalize_encoder_mode(job.encoder_mode)
    codec = normalize_video_codec(job.codec)
    if mode == ENCODER_AUTO:
        # Known GPUs put the main GPU's encoder first in auto's order.
        encoder_probe.present_gpus()
        probes, _complete = auto_encoder_probes(ffmpeg_path, codec, run=True)
        # The machine has a GPU that auto does not encode on: say so and why.
        reminder = unused_gpu_reminder(ffmpeg_path, codec)
        if reminder is not None:
            for template, fields in reminder.messages:
                logger(SourceMessage(template, **fields))
        for skipped, probe in probes:
            problem = encoder_problem(probe, codec)
            # A missing GPU is nothing to report: auto simply moves on.
            if problem is None or probe.status == STATUS_NO_DEVICE:
                continue
            if reminder is not None and probe.kind == reminder.kind:
                continue
            template, fields = problem
            logger(SourceMessage(template, **fields))
            logger(SourceMessage("自动硬编已跳过 {encoder}。", encoder=KIND_LABELS[probe_kind(skipped)]))
        return job
    problem = encoder_problem(probe_encoder_mode(ffmpeg_path, mode, codec, run=True), codec)
    if problem is None:
        return job
    template, fields = problem
    logger(SourceMessage(template, **fields))
    logger(SourceMessage("已改用 CPU 编码导出。"))
    return replace(job, encoder_mode=ENCODER_CPU)


def _render_subtitle_video_prepared(
    job: RenderJob,
    *,
    ffmpeg_dir: Path | None = None,
    nvenc_ffmpeg_dir: Path | None = None,
    logger: Logger | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_process_started: Callable[[subprocess.Popen | None], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    preview_image_path: Path | None = None,
    preview_width: int | None = None,
) -> Path:
    """Render ``job`` through the Skia sidecar into the ffmpeg rawvideo pipe."""
    from krok_helper.subtitle_render.engine.ruby.lower import snapshot_lower_romaji_options
    resolved_style = snapshot_lower_romaji_options(job.style)
    if resolved_style is not job.style:
        job = replace(job, style=resolved_style)
    logger = logger or (lambda _message: None)
    _validate_job(job)
    ffmpeg_path = find_tool("ffmpeg.exe", ffmpeg_dir)
    if job.output_format == OUTPUT_FORMAT_MP4:
        compatible_path = ffmpeg_path_for_encoder(
            ffmpeg_path, job.encoder_mode, job.codec, nvenc_ffmpeg_dir=nvenc_ffmpeg_dir, run=True,
        )
        if compatible_path != ffmpeg_path:
            logger(SourceMessage("主 FFmpeg 的 NVENC 与本机驱动不兼容，已改用兼容版本：{path}", path=compatible_path))
            ffmpeg_path = compatible_path
    job = _preflight_hardware_encoder(job, ffmpeg_path, logger)
    source_job = job

    roll_plan = _resolve_roll_plan(job)
    duration_ms = _resolve_duration_ms(job)
    # Freeze the resolved project/media duration into the job so the Skia
    # scene and the ffmpeg command anchor title tail timing to the same clock.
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
    freeze_kwargs["audio_visualizer_ir"] = _prepare_visualizer_ir(job, ffmpeg_path, duration_ms, roll_plan, logger)
    job = replace(job, **freeze_kwargs)
    total_frames = resolve_export_range(
        duration_ms, job.fps, job.export_start_ms, job.export_end_ms,
    ).count
    try:
        renderer_path = resolve_skia_renderer_path()
    except NativeRendererError as exc:
        raise ProcessingError(
            SourceMessage("Skia 字幕导出失败：{reason}", reason=_export_error_summary(exc, 300))
        ) from exc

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
        monitor.set_stage(SourceMessage("准备"))

    command = build_render_command(
        ffmpeg_path, job, duration_ms=duration_ms,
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
            if mode == ENCODER_VIDEOTOOLBOX else SourceMessage("质量值 {crf}", crf=format_quality(job.crf))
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
    if job.low_priority:
        lower_process_priority(process)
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
        # 启动 ffmpeg 期间已被取消时就地退出，不再拉起 Skia sidecar 构建场景。
        if should_cancel is not None and should_cancel():
            raise ExportCancelled("已停止导出。")
        logger(SourceMessage("Skia 导出: {renderer_path}", renderer_path=renderer_path))
        if monitor is not None:
            monitor.set_stage(SourceMessage("Skia 渲染"))
        _write_frames_skia(
            process, job, total_frames, renderer_path,
            should_cancel, on_progress, logger,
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
        if isinstance(exc, SkiaGpuDeviceError) and exc.raster_allowed:
            logging.getLogger(__name__).warning(
                "Skia GPU 导出设备故障，准备切换 Skia Raster 重试: err=%s",
                exc,
                exc_info=True,
            )
            retry_skia_raster_reason = exception_message(exc)
        else:
            # 不支持的特效已在场景层省略，走到这里的是真实错误，直接报给用户。
            logging.getLogger(__name__).warning(
                "Skia 字幕导出失败: err_type=%s err=%s",
                type(exc).__name__,
                exc,
                exc_info=True,
            )
            raise ProcessingError(
                SourceMessage("Skia 字幕导出失败：{reason}", reason=_export_error_summary(exc, 300))
            ) from exc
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
        # 不影响 ExportCancelled / NativeRendererError（GPU→Raster 重试）等既有路径。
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
            replace(source_job, gpu_export_enabled=False), ffmpeg_dir=ffmpeg_dir, nvenc_ffmpeg_dir=nvenc_ffmpeg_dir,
            logger=logger, should_cancel=should_cancel, on_process_started=on_process_started, on_progress=on_progress,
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
            nvenc_ffmpeg_dir=nvenc_ffmpeg_dir,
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


def _paint_duration_ms(job: RenderJob) -> int:
    """标题 tail 锚定时长：前黑后黑生效时为内容结束（display 坐标，不含后黑）。"""

    if job.title_duration_ms is not None and job.title_duration_ms > 0:
        return int(job.title_duration_ms)
    return int(job.duration_ms or 0)


def _prepare_visualizer_ir(job: RenderJob, ffmpeg_path, duration_ms: int, roll_plan, logger) -> dict | None:
    """分析可视化所用音频（命中缓存时很快），返回随场景发送的描述。"""
    from krok_helper.subtitle_render.engine.visualizer.scene import (
        with_background_motion,
        config_for_background,
        prepare_visualizer_scene,
        visualizer_audio_path,
    )

    active_roll = roll_plan is not None and roll_plan.active
    start_ms = roll_plan.pre_ms if active_roll else 0
    end_ms = roll_plan.main_end_ms if active_roll else duration_ms
    background = job.background_source if format_needs_background(job.output_format) else None
    config = job.audio_visualizer
    if config is None or not config.enabled:
        return with_background_motion(None, background, start_ms=start_ms, end_ms=end_ms)
    config = config_for_background(config, job.background_source, job.background_video_path)
    audio = visualizer_audio_path(job.background_source, job.background_video_path, job.audio_path)
    logger(SourceMessage("分析音频可视化特征……"))
    scene = prepare_visualizer_scene(config, audio, start_ms=start_ms, end_ms=end_ms, ffmpeg_path=Path(ffmpeg_path))
    return with_background_motion(scene.to_ir() if scene is not None else None, background,
                                  start_ms=start_ms, end_ms=end_ms)


def _job_roll_shift_ms(job: RenderJob) -> int:
    """歌词展示层整体后移量（前黑自动偏移；0 = 无前黑/关闭偏移）。"""

    return int(job.roll_shift_ms or 0)


def _write_frames_skia(
    process: subprocess.Popen,
    job: RenderJob,
    total_frames: int,
    renderer_path: Path,
    should_cancel: Callable[[], bool] | None,
    on_progress: Callable[[int, int], None] | None,
    logger: Logger | None = None,
) -> None:
    """Write full frames rendered by the Skia sidecar (RGBA, or YUVA 4:2:0 for 4:2:0 blending)."""
    monitor = active_export_monitor()
    written = 0
    enabled = job.gpu_export_enabled
    if enabled is None:
        enabled = os.environ.get("KROK_SUBTITLE_GPU_EXPORT", "1").lower() not in {"0", "false", "off", "no"}
    factory = partial(SkiaRendererProcess, selection=SkiaSelection.from_environment(gpu_enabled=bool(enabled)),
                      on_backend_info=logger, low_priority=job.low_priority)
    timestamps = [frame_timestamp(_export_start_frame(job) + index, job.fps) for index in range(total_frames)]
    frames_at_times = iter_native_rgba_frames_at_times(
        job.track, job.style, timestamps, process_factory=factory,
        extra_tracks=list(job.extra_tracks), verify_frame_identity=True,
        reuse_range_mapping=True, borrow_rgba=True,
        width=job.width, height=job.height, fps=job.fps,
        duration_ms=_paint_duration_ms(job), roll_shift_ms=_job_roll_shift_ms(job),
        audio_visualizer=job.audio_visualizer_ir,
        renderer_path=renderer_path, should_cancel=should_cancel, on_log=logger,
        threads=job.render_workers,
        profile_context=profile_context(job),
        pixel_format="yuva420p" if subtitle_pipe_format(job) == "yuva420p" else "rgba8888",
    )
    frames = (frame for _, frame in frames_at_times)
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
        frames_at_times.close()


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
        "h264_mf",
        "hevc_mf",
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
