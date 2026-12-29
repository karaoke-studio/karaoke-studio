"""Build ffmpeg commands from the stable subtitle render-job contract."""

from __future__ import annotations

from math import isfinite
import re
from pathlib import Path

from PyQt6.QtGui import QColor

from krok_helper.messages import SourceMessage
from krok_helper.errors import ProcessingError
from krok_helper.ffmpeg import SQUARE_PIXEL_SCALE
from krok_helper.subtitle_render.engine.export.export_range import resolve_export_range
from krok_helper.subtitle_render.domain.background import (
    BackgroundSource,
    normalize_sequence_fps,
)
from krok_helper.subtitle_render.domain.frame_rate import frame_rate_text
from krok_helper.subtitle_render.domain.roll import (
    ROLL_FILL_ORIGINAL,
    ROLL_FILL_STRETCH,
    ROLL_FILL_TILE,
    ROLL_MAIN_TRANSITION_CROSSFADE,
    ROLL_MAIN_TRANSITION_WHITE,
    ROLL_TILE_MAX_CELLS,
    RollSegmentConfig,
    RollTimelinePlan,
    roll_dip_half_ms,
)
from krok_helper.subtitle_render.engine.export.encoder_select import (
    ENCODER_ADRENO_TERMUXVA,
    ENCODER_MAIL_TERMUXVA,
    encoder_pixel_format,
    is_termuxva_mode,
    resolve_encoder_mode,
    video_encoder_options,
)
from krok_helper.subtitle_render.engine.export.render_job import (
    OUTPUT_FORMAT_MP4,
    OUTPUT_FORMAT_MOV_QTRLE,
    OUTPUT_FORMAT_MOV_TRANSPARENT,
    RenderJob,
    format_has_alpha,
    format_needs_background,
    is_png_sequence,
)
from krok_helper.subtitle_render.engine.export.render_job_policy import (
    resolve_duration_ms,
    resolve_roll_timeline,
    resolved_background,
    validate_render_job,
)


_PREVIEW_FPS = 2
_PREVIEW_WIDTH = 640
_PREVIEW_MIN_WIDTH = 320
_MP4_COLOR_PARAMS = "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709"
# Convert a background frame to the MP4's limited BT.709 YUV. A frame that is
# already tagged that way passes through the scale filter without conversion.
_MP4_BT709_CONVERSION = f"scale=iw:ih:out_color_matrix=bt709:out_range=tv,format=yuv420p,{_MP4_COLOR_PARAMS}"


def _solid_input_graph(job: RenderJob, color: QColor, seconds: float) -> str:
    """The lavfi colour source of a solid background or roll segment.

    For MP4 it draws RGB inside the input graph: by default the input settles
    on BT.601 YUV before the filter graph sees it, and converting that matrix
    to BT.709 loses a few levels. From RGB the conversion is exact.
    """

    graph = f"color=c={color.name()}:s={job.width}x{job.height}:r={frame_rate_text(job.fps)}:d={seconds:.6f}"
    return graph + (",format=rgb24" if job.output_format == OUTPUT_FORMAT_MP4 else "")


# Termux VAAPI 模式固定的编码输入像素格式。与简单转码的
# ``-vf "format=nv12,hwupload"`` 等价，只是被拼进 filter_complex。
_TERMUXVA_FORMAT = "nv12"


def ffmpeg_sequence_pattern(path: str) -> str:
    """Escape literal ``%`` in an image-sequence path, keeping the number pattern.

    image2 expands the input path with snprintf semantics, so a literal ``%`` in
    a directory name (e.g. ``100%Love``) is consumed as a bogus conversion and
    the input fails to open.  ``%d`` / ``%04d`` stay untouched; everything else
    becomes ``%%``, which snprintf renders back as ``%``.
    """

    return re.sub(r"%(?!0?\d*d)", "%%", path)


def resolved_preview_width(output_width: int, requested_width: int | None) -> int:
    requested = _PREVIEW_WIDTH if requested_width is None else int(requested_width)
    return min(max(int(output_width), 1), max(_PREVIEW_MIN_WIDTH, requested))


def sequence_output_pattern(sequence_dir: Path) -> str:
    """Build the image2 output pattern ``<dir>/<name>_%06d.png`` (1-based).

    The frames live *inside* ``sequence_dir`` and are prefixed with the folder
    name, e.g. ``out/名称/名称_000001.png``.  Unlike
    :func:`ffmpeg_sequence_pattern` this escapes every literal ``%`` in the
    path — the ``%06d`` placeholder is appended afterwards and must stay the
    only conversion in the pattern.
    """

    folder = re.sub("%", "%%", sequence_dir.as_posix())
    name = re.sub("%", "%%", sequence_dir.name)
    return f"{folder}/{name}_%06d.png"


def transparent_background_chain(job: RenderJob, duration_seconds: float) -> str:
    """Fully transparent full-canvas base for alpha-preserving exports.

    Alpha formats (transparent PNG sequence / QuickTime Animation MOV) skip the
    background input entirely; the subtitle layer is overlaid onto this source
    so the same overlay graph serves every format.
    """

    return (
        f"color=c=black@0.0:s={job.width}x{job.height}:r={frame_rate_text(job.fps)}"
        f":d={duration_seconds:.6f}[bg];"
    )


def background_resample_filter(job: RenderJob, kind: str) -> str:
    """画布帧率重采样滤镜串；图片序列用 ``round=up`` 对齐预览选帧边界。

    ``fps`` 滤镜默认 ``round=near`` 会把源帧起点映射到最近的输出 tick，
    小数源帧率（29.97@60）下导出比预览的向下取整早一帧换图；``round=up``
    让源帧 k 首现于 ``ceil(k·r_o/r_s)`` tick，与预览
    ``background_sequence_frame_index`` 的 ``floor(i·r_s/r_o)`` 完全一致，
    整除边界（0.5@60 的 tick 120）不变。主背景 GIF 按同样规则对齐帧的开始时间。
    """
    rate = frame_rate_text(job.fps)
    return f"fps={rate}:round=up" if kind in {"image_sequence", "gif"} else f"fps={rate}"


def still_image_input_args(job: RenderJob, path: str) -> list[str]:
    """一图流静态图输入：只读一帧，由 :func:`still_image_hold_filter` 复用。

    旧写法 ``-loop 1 -framerate R`` 让 image2 每个输出帧都重新读文件、解码
    并重新缩放裁剪；大图（如 4000x3000 JPG）在 60fps 下仅背景就跑不满实时，
    CPU 编码时整体导出被拖到十几 fps。``-framerate`` 保留，用于让时间基恰为
    1/R，使 ``setpts=N`` 给出与旧写法逐帧一致的时间戳。
    """

    return ["-framerate", frame_rate_text(job.fps), "-i", str(path)]


def still_image_hold_filter() -> str:
    """把已缩放好的单帧无限复用（帧引用，不重复解码/缩放）。

    放在缩放/裁剪/填充之后、``fps`` 重采样之前；下游 ``trim`` 截到目标时长。
    """

    return "loop=loop=-1:size=1,setpts=N,"


def _is_still_image(source: BackgroundSource) -> bool:
    # 多帧动图在 renderer 中已展开为 .ffconcat；GIF 保留自身循环语义。
    return source.kind == "image" and Path(str(source.path)).suffix.lower() not in {
        ".ffconcat",
        ".gif",
    }


def deinterlace_video_filter(
    *,
    source_fps: float | None = None,
    target_fps: int | float | None = None,
) -> str:
    """Return an FFmpeg ``bwdif`` filter for an interlaced video source.

    仅在已确认源视频为隔行扫描时插入。导出目标帧率显著高于源帧率
    （如 29.97i 源以 59.94/60fps 导出）时用 ``mode=1``（每场出一帧）
    还原完整时间流畅度；否则用 ``mode=0``（每帧出一帧）省算力。
    ``parity=-1`` 自动尊重帧场序，``deint=1`` 对混合流里的逐行帧无损透传。
    """
    mode = 0
    if source_fps is not None and target_fps is not None:
        try:
            src = float(source_fps)
            dst = float(target_fps)
        except (TypeError, ValueError):
            src, dst = 0.0, 0.0
        if isfinite(src) and isfinite(dst) and src > 0 and dst >= src * 1.5:
            mode = 1
    return f"bwdif=mode={mode}:parity=-1:deint=1"


def _main_video_deinterlace_prefix(job: RenderJob, source: BackgroundSource) -> str:
    if source.kind != "video" or not job.main_background_interlaced:
        return ""
    return (
        deinterlace_video_filter(
            source_fps=job.main_background_source_fps,
            target_fps=job.fps,
        )
        + ","
    )


def untagged_video_color_params(
    width: int | None, height: int | None, color_space: str | None, color_range: str | None,
) -> str:
    """Complete an untagged video's colour tags for the MP4 BT.709 normalization.

    Players treat untagged HD video (width >= 1280 or height > 576) as BT.709,
    so the export does too; it then passes through without a per-frame matrix
    conversion. Untagged SD keeps FFmpeg's BT.601 default and is converted.
    An unknown range is limited, which is also FFmpeg's default. ``None``
    (not probed) adds nothing.
    """

    params = []
    if color_space == "unknown" and ((width or 0) >= 1280 or (height or 0) > 576):
        params.append("colorspace=bt709")
    if color_range == "unknown":
        params.append("range=tv")
    return ":".join(params)


# Primaries wider than BT.709 that colour-managed players map to the display.
_WIDE_GAMUT_PRIMARIES = frozenset({"bt2020", "smpte431", "smpte432"})
# SDR transfer curves the colorspace filter can linearize. PQ/HLG (HDR) and
# anything else are left as they are.
_GAMUT_TRANSFERS = frozenset({
    "bt709", "bt470m", "bt470bg", "gamma22", "gamma28", "smpte170m", "smpte240m",
    "linear", "iec61966-2-1", "iec61966-2-4", "bt2020-10", "bt2020-12",
})
_GAMUT_MATRICES = frozenset({"bt709", "fcc", "bt470bg", "smpte170m", "smpte240m", "bt2020nc"})


def wide_gamut_conversion_filter(
    width: int | None,
    height: int | None,
    color_space: str | None,
    color_range: str | None,
    primaries: str | None,
    transfer: str | None,
) -> str:
    """Map an SDR wide-gamut video (BT.2020, P3) to the BT.709 gamut.

    Every background ends up tagged BT.709, and a converted matrix alone keeps
    BT.2020 primaries in the pixels, so the result looks washed out next to a
    colour-managed player. Only SDR wide-gamut sources are converted: BT.709,
    BT.601 and untagged primaries, HDR transfers and unknown tags all return
    ``""`` and keep the previous filter graph. Untagged matrix, range and
    transfer follow :func:`untagged_video_color_params` (HD BT.709, SD BT.601,
    limited range, BT.709 curve).
    """

    if primaries not in _WIDE_GAMUT_PRIMARIES:
        return ""
    transfer = "bt709" if transfer == "unknown" else transfer
    if transfer not in _GAMUT_TRANSFERS:
        return ""
    if color_space == "unknown":
        hd = (width or 0) >= 1280 or (height or 0) > 576
        color_space = "bt709" if hd else "smpte170m"
    if color_space not in _GAMUT_MATRICES:
        return ""
    color_range = color_range if color_range in {"tv", "pc"} else "tv"
    return (
        f"colorspace=all=bt709:iprimaries={primaries}:itrc={transfer}"
        f":ispace={color_space}:irange={color_range}"
    )


def _main_source_prefix(job: RenderJob, source: BackgroundSource) -> str:
    """Filters for the main background straight after it is decoded."""

    mp4 = job.output_format == OUTPUT_FORMAT_MP4
    tags = (f"setparams={job.main_background_color_params},"
            if mp4 and source.kind == "video" and job.main_background_color_params else "")
    gamut = (f"{job.main_background_gamut_filter},"
             if source.kind == "video" and job.main_background_gamut_filter
             and format_needs_background(job.output_format) else "")
    square = f"{SQUARE_PIXEL_SCALE}," if source.kind == "video" else ""
    return tags + _main_video_deinterlace_prefix(job, source) + gamut + square


def still_background_hold(job: RenderJob, kind: str) -> str:
    """Hold one prepared frame of a still image or solid colour for the whole background.

    MP4 converts that frame to limited BT.709 once, before the hold, so the
    final normalization passes every held frame through. Other formats keep
    the still image hold and draw a solid colour frame by frame as before.
    """

    if job.output_format != OUTPUT_FORMAT_MP4:
        return still_image_hold_filter() if kind == "image" else ""
    first = "trim=end_frame=1," if kind == "solid" else ""
    return f"{first}{_MP4_BT709_CONVERSION},{still_image_hold_filter()}"


def _main_background_scale(job: RenderJob, source: BackgroundSource) -> str:
    """Prepare the main canvas once, before still-frame hold and roll transitions."""
    size = f"{job.width}:{job.height}"
    if source.kind in {"image", "image_sequence"}:
        placement = source.image_placement
        box_w, box_h = placement.fit_size(job.width, job.height)
        fit = "increase" if source.image_fit == "cover" else "decrease"
        color = QColor(placement.base_color).name()
        alpha = f"colorchannelmixer=aa={placement.opacity}," if placement.opacity_pct != 100 else ""
        # Derive the matte from the same timestamps as the foreground, even
        # for variable-delay GIFs. RGB overlay keeps odd-pixel offsets exact.
        # Premultiply before resampling, like Qt. Even at 100% opacity, RGB from
        # transparent pixels must not bleed into adjacent nontransparent pixels.
        return (
            "split[matte_src][picture_src];"
            f"[matte_src]scale={size}:flags=neighbor,format=rgb24,setsar=1,"
            f"drawbox=color={color}:t=fill[matte];"
            f"[picture_src]format=gbrap,{alpha}premultiply=inplace=1,"
            f"scale={box_w}:{box_h}:force_original_aspect_ratio={fit}:flags=bilinear,format=gbrap,setsar=1[picture];"
            f"[matte][picture]overlay=x=floor((W-w)/2)+{placement.offset_x_px}:"
            f"y=floor((H-h)/2)+{placement.offset_y_px}:format=rgb:alpha=premultiplied:shortest=1,format=rgb24"
        )
    return (f"{_main_source_prefix(job, source)}scale={size}:force_original_aspect_ratio=decrease,"
            f"pad={size}:(ow-iw)/2:(oh-ih)/2:color=black")


def background_scale_chain(job: RenderJob, duration_seconds: float) -> str:
    """Build the background scaling chain with preview-equivalent semantics."""

    if not format_needs_background(job.output_format):
        return transparent_background_chain(job, duration_seconds)
    source = resolved_background(job)
    # Extend a finished video with black frames rather than repeating its last
    # frame. Trim afterwards so longer videos keep the requested duration.
    tail = "tpad=stop_mode=add:stop=-1:color=black," if source.kind == "video" else ""
    resample = background_resample_filter(job, "gif" if source.is_gif else source.kind)
    hold = still_background_hold(job, source.kind) if source.kind == "solid" or _is_still_image(source) else ""
    return (
        f"[1:v:0]{_main_background_scale(job, source)},setsar=1,"
        f"{hold}{resample},{tail}trim=duration={duration_seconds:.6f},setpts=PTS-STARTPTS[bg];"
    )


# ---------------------------------------------------------------------------
# 前黑/后黑：分段背景滤镜图与混音图
# ---------------------------------------------------------------------------

def _roll_xfade(style: str) -> str:
    # 仅交叉溶解还走 xfade；黑场/白场已改为剪切点两侧的 fade+concat。
    return "fade"


def _seconds(ms: float) -> str:
    return f"{max(float(ms), 0.0) / 1000.0:.6f}"


def _fade(direction: str, color: str, start_ms: float, duration_ms: float) -> str:
    if duration_ms <= 0:
        return ""
    return (
        f",fade=t={direction}:st={_seconds(start_ms)}"
        f":d={_seconds(duration_ms)}:color={color}"
    )


def roll_segment_input_args(
    config: RollSegmentConfig, job: RenderJob, segment_seconds: float
) -> list[str]:
    """Return the ffmpeg input arguments for one roll-segment source.

    与 :func:`background_input_args` 同构，但固体色直接限定段长；动图
    （GIF/WebP）按一图流语义循环播放、由 ``fps`` 滤镜换算到画布帧率。
    """

    source = config.normalized().source
    if source.kind == "solid":
        color = QColor(source.color)
        if not color.isValid():
            raise ProcessingError(SourceMessage("前黑/后黑背景颜色无效: {color}", color=source.color))
        return ["-f", "lavfi", "-i", _solid_input_graph(job, color, max(segment_seconds, 0.001))]
    if source.kind == "image":
        suffix = Path(str(source.path)).suffix.lower()
        if suffix == ".ffconcat":
            return ["-safe", "0", "-f", "concat", "-i", str(source.path)]
        if suffix == ".gif":
            # GIF 自带循环：保留循环、trim 截到段长（一图流动图语义）。
            return ["-ignore_loop", "0", "-i", str(source.path)]
        return still_image_input_args(job, str(source.path))
    if source.kind == "image_sequence":
        fps = normalize_sequence_fps(source.source_fps, job.fps)
        return [
            "-stream_loop",
            "-1",
            "-framerate",
            frame_rate_text(fps),
            "-start_number",
            str(max(int(source.sequence_start_number), 0)),
            "-i",
            ffmpeg_sequence_pattern(str(source.path)),
        ]
    return ["-i", str(source.path)]


def _roll_tile_chain(in_label: str, out_label: str, job: RenderJob, config: RollSegmentConfig) -> str:
    """平铺：同一帧 split 成 cols×rows 网格后裁到画布（左上锚定）。

    行列数来自探针缓存的素材尺寸（未知时调用方回退自适应大小）。位置
    表达式只引用 wN/hN（各输入同尺寸），与预览 drawTiledPixmap 自 (0,0)
    铺起的语义一致，画布边缘由 crop 裁掉。
    """

    cols, rows = _roll_tile_counts(config, job)
    count = cols * rows
    if count == 1:
        return f"[{in_label}]crop={job.width}:{job.height}:0:0,setsar=1[{out_label}];"
    split_labels = [f"{out_label}t{i}" for i in range(count)]
    positions = []
    for index in range(count):
        row, col = divmod(index, cols)
        x_terms = [f"w{i}" for i in range(row * cols, row * cols + col)]
        y_terms = [f"h{i}" for i in range(0, row * cols, cols)]
        positions.append(f"{'+'.join(x_terms) or '0'}_{'+'.join(y_terms) or '0'}")
    layout = "|".join(positions)
    inputs = "".join(f"[{label}]" for label in split_labels)
    return (
        f"[{in_label}]split={count}{inputs};"
        f"{inputs}xstack=inputs={count}:layout={layout}[{in_label}x];"
        f"[{in_label}x]crop={job.width}:{job.height}:0:0,setsar=1[{out_label}];"
    )


def _roll_tile_counts(config: RollSegmentConfig, job: RenderJob) -> tuple[int, int]:
    normalized = config.normalized()
    width = int(normalized.source_width or 0)
    height = int(normalized.source_height or 0)
    if width <= 0 or height <= 0:
        return 1, 1
    cols = max(-(-job.width // width), 1)
    rows = max(-(-job.height // height), 1)
    if cols * rows > ROLL_TILE_MAX_CELLS:
        return 1, 1
    return cols, rows


def _roll_fill_chain(in_label: str, out_label: str, job: RenderJob, config: RollSegmentConfig) -> str:
    """按填充风格把段素材变换到画布（与预览 roll_fill_dest_rect 同口径）。"""

    normalized = config.normalized()
    fill = normalized.fill
    source = normalized.source
    if source.kind == "solid":
        # 固体色输入本身就是画布尺寸，任何填充等价。
        return f"[{in_label}]null[{out_label}];"
    # The canvas always has square pixels, or the exported video would inherit
    # the source's pixel aspect and stretch the subtitles with it.
    if fill == ROLL_FILL_STRETCH:
        chain = f"scale={job.width}:{job.height}"
    elif fill == ROLL_FILL_ORIGINAL:
        chain = (
            f"crop=w='min(iw,{job.width})':h='min(ih,{job.height})'"
            f":x='(iw-out_w)/2':y='(ih-out_h)/2',"
            f"pad={job.width}:{job.height}:(ow-iw)/2:(oh-ih)/2:color=black"
        )
    elif fill == ROLL_FILL_TILE and (
        int(normalized.source_width or 0) > 0
        and int(normalized.source_height or 0) > 0
        and (
            -(-job.width // int(normalized.source_width))
            * -(-job.height // int(normalized.source_height))
            <= ROLL_TILE_MAX_CELLS
        )
    ):
        return _roll_tile_chain(in_label, out_label, job, config)
    else:  # fit / 平铺无尺寸缓存：等比完整放入 + 黑边（contain）
        chain = (
            f"scale={job.width}:{job.height}:force_original_aspect_ratio=decrease,"
            f"pad={job.width}:{job.height}:(ow-iw)/2:(oh-ih)/2:color=black"
        )
    return f"[{in_label}]{chain},setsar=1[{out_label}];"


def _roll_segment_chain(
    in_label: str,
    out_label: str,
    job: RenderJob,
    config: RollSegmentConfig,
    segment_ms: int,
    *,
    prepend_clone_ms: int = 0,
    self_fade_in: bool = False,
    self_fade_out: bool = False,
    head_fade_ms: float = 0,
    head_fade_color: str = "black",
    tail_fade_ms: float = 0,
    tail_fade_color: str = "black",
) -> str:
    """单段链：填充 → 画布帧率 → 冻结帧头/黑帧尾延长 → trim 到段长 → 过渡。

    ``prepend_clone_ms``：交叉溶解时入段需要在前段末尾提前播放，克隆首帧
    V ms 保证过渡完成后内容恰好从段起点开始。黑场/白场过渡采用 Adobe
    Premiere 式「剪切点两侧各半」的淡入淡出，不使用克隆帧。

    ``head_fade_ms`` / ``tail_fade_ms``：与相邻段相接的黑/白场淡入淡出；
    只改画面，音频时间轴不动。
    """

    normalized = config.normalized()
    source = normalized.source
    fill_in_label = in_label
    video_prefix = ""
    if source.kind == "video":
        deint = f"{deinterlace_video_filter()}," if normalized.source_interlaced else ""
        fill_in_label = f"{in_label.replace(':', '_')}d"
        video_prefix = f"[{in_label}]{deint}{SQUARE_PIXEL_SCALE}[{fill_in_label}];"
    graph = video_prefix + _roll_fill_chain(fill_in_label, f"{in_label}f", job, config)
    still = _is_still_image(source) or source.kind == "solid"
    hold = still_background_hold(job, source.kind) if still else ""
    chain = f"{hold}{background_resample_filter(job, source.kind)},format=yuv420p"
    if prepend_clone_ms > 0:
        chain += f",tpad=start_mode=clone:start_duration={_seconds(prepend_clone_ms)}"
    if source.kind == "video":
        # 段素材比设定时长短时冻结最后一帧补足（过渡窗口内不露黑底）；
        # 主背景视频仍维持既有「播完续黑帧」哲学，不受影响。
        chain += ",tpad=stop_mode=clone:stop=-1"
    chain += f",trim=duration={_seconds(segment_ms + prepend_clone_ms)},setpts=PTS-STARTPTS"
    chain += _fade("in", head_fade_color, 0, head_fade_ms)
    self_ms = min(normalized.self_transition_ms, segment_ms)
    if self_ms > 0 and normalized.self_transition_style != "none":
        color = "white" if normalized.self_transition_style == "white" else "black"
        if self_fade_in:
            chain += _fade("in", color, 0, self_ms)
        if self_fade_out:
            chain += _fade(
                "out", color,
                max(segment_ms + prepend_clone_ms - self_ms, 0), self_ms,
            )
    chain += _fade(
        "out", tail_fade_color,
        max(segment_ms + prepend_clone_ms - tail_fade_ms, 0),
        tail_fade_ms,
    )
    # Restore CFR metadata after setpts/tpad before a downstream xfade.
    chain += f",fps={frame_rate_text(job.fps)}"
    graph += f"[{in_label}f]{chain}[{out_label}];"
    return graph


def _roll_main_chain(
    in_label: str,
    out_label: str,
    job: RenderJob,
    main_ms: int,
    *,
    prepend_clone_ms: int = 0,
    head_fade_ms: float = 0,
    head_fade_color: str = "black",
    tail_fade_ms: float = 0,
    tail_fade_color: str = "black",
) -> str:
    """主段链：沿用主背景既有 cover/contain 语义 + 黑帧尾延长到主段长。"""

    source = resolved_background(job)
    scale = _main_background_scale(job, source)
    hold = still_background_hold(job, source.kind) if source.kind == "solid" or _is_still_image(source) else ""
    resample = background_resample_filter(job, "gif" if source.is_gif else source.kind)
    chain = f"{scale},setsar=1,{hold}{resample},format=yuv420p"
    if prepend_clone_ms > 0:
        chain += f",tpad=start_mode=clone:start_duration={_seconds(prepend_clone_ms)}"
    if source.kind == "video":
        chain += ",tpad=stop_mode=add:stop=-1:color=black"
    chain += f",trim=duration={_seconds(main_ms + prepend_clone_ms)},setpts=PTS-STARTPTS"
    chain += _fade("in", head_fade_color, prepend_clone_ms, head_fade_ms)
    chain += _fade(
        "out", tail_fade_color,
        max(prepend_clone_ms + main_ms - tail_fade_ms, 0),
        tail_fade_ms,
    )
    chain += f",fps={frame_rate_text(job.fps)}"
    return f"[{in_label}]{chain}[{out_label}];"


def _transition_color(style: str) -> str:
    return "white" if style == ROLL_MAIN_TRANSITION_WHITE else "black"


def roll_background_graph(
    job: RenderJob, plan: RollTimelinePlan, duration_seconds: float
) -> tuple[str, list[list[str]]]:
    """构建产出 ``[bg]`` 的前黑/主段/后黑拼接滤镜图与各输入参数。

    返回 ``(滤镜图（以分号结尾、产出 [bg]）， 按输入顺序的参数列表)``。
    主背景恒为首个背景输入（沿用输入 #1 约定），其后为前黑、后黑素材。

    黑场/白场过渡按 Adobe Premiere 的 Dip to Black / Dip to White 口径：过渡
    分居剪切点两侧，出场段在剪切点前半个窗口淡到过渡色、入场段在剪切点后
    半个窗口从过渡色淡入；两段都保持自己的内容连续播放，不冻结帧，总时长
    不变。交叉溶解仍沿用重叠窗口 + 冻结首帧的 xfade。

    ``concat`` 拼出的段必须紧跟 ``fps=工程帧率`` 重新采样：concat 输出的时间基
    是 1/1000000、帧率元数据也不可靠，直接喂给 ``xfade`` 会因 timebase/帧率
    不匹配在滤镜配置阶段报 Invalid argument（成片零帧、导出失败）；喂给末尾
    ``tpad=stop_mode=add:stop=-1`` 时还可能补出 PTS 不前进的帧，``trim`` 永远
    裁不到目标时长（无限补帧）。黑/白场与交叉溶解混用（前黑黑场 + 后黑交叉
    溶解等）正是最常踩到的组合。
    """

    background = resolved_background(job)
    background_args = background_input_args(background, job, plan.total_ms / 1000.0)
    input_arg_lists: list[list[str]] = [background_args]
    graph_parts: list[str] = []

    main_ms = max(plan.main_end_ms - plan.pre_ms, 0)
    pre_style = plan.pre.main_transition_style
    post_style = plan.post.main_transition_style

    if main_ms <= 0:
        # 没有主段内容（纯前黑/后黑工程）：两段直接相邻，过渡窗口被
        # roll_dip_half_ms 钳到 0，与预览 alpha 口径一致。
        if plan.has_pre:
            graph_parts.append(
                _roll_segment_chain(
                    f"{len(input_arg_lists) + 1}:v:0",
                    "rollpre",
                    job,
                    plan.pre,
                    plan.pre_ms,
                    self_fade_in=True,
                )
            )
            input_arg_lists.append(
                roll_segment_input_args(plan.pre, job, plan.pre_ms / 1000.0)
            )
        if plan.has_post:
            graph_parts.append(
                _roll_segment_chain(
                    f"{len(input_arg_lists) + 1}:v:0",
                    "rollpost",
                    job,
                    plan.post,
                    plan.post_ms,
                    self_fade_out=True,
                )
            )
            input_arg_lists.append(
                roll_segment_input_args(plan.post, job, plan.post_ms / 1000.0)
            )
        if plan.has_pre and plan.has_post:
            graph_parts.append(
                "[rollpre][rollpost]concat=n=2:v=1:a=0"
                f",fps={frame_rate_text(job.fps)}[rollall];"
            )
        elif plan.has_pre:
            graph_parts.append("[rollpre]null[rollall];")
        elif plan.has_post:
            graph_parts.append("[rollpost]null[rollall];")
        graph_parts.append(
            f"[rollall]tpad=stop_mode=add:stop=-1:color=black,"
            f"trim=duration={max(duration_seconds, 0.001):.6f},setpts=PTS-STARTPTS[bg];"
        )
        return "".join(graph_parts), input_arg_lists

    pre_v = (
        min(plan.pre.main_transition_ms, plan.pre_ms, main_ms)
        if plan.has_pre
        else 0
    )
    post_v = (
        min(plan.post.main_transition_ms, main_ms, plan.post_ms)
        if plan.has_post
        else 0
    )
    pre_half = (
        roll_dip_half_ms(
            pre_style, plan.pre.main_transition_ms, plan.pre_ms, main_ms,
            main_ms=main_ms,
        )
        if plan.has_pre
        else 0.0
    )
    post_half = (
        roll_dip_half_ms(
            post_style, plan.post.main_transition_ms, main_ms, plan.post_ms,
            main_ms=main_ms,
        )
        if plan.has_post
        else 0.0
    )
    if pre_half + post_half > main_ms and pre_half + post_half > 0:
        scale = main_ms / (pre_half + post_half) if main_ms > 0 else 0.0
        pre_half *= scale
        post_half *= scale
    if (
        plan.has_post
        and post_style == ROLL_MAIN_TRANSITION_CROSSFADE
        and pre_half > 0
    ):
        # 与 roll_layer_alphas 同一钳制：前黑 dip 淡入占用的主段开头不再
        # 给后黑 crossfade，避免预览/导出窗口重叠。
        post_v = min(post_v, max(main_ms - pre_half, 0.0))
    pre_cross = plan.has_pre and pre_style == ROLL_MAIN_TRANSITION_CROSSFADE and pre_v > 0
    post_cross = plan.has_post and post_style == ROLL_MAIN_TRANSITION_CROSSFADE and post_v > 0

    # 前黑段。
    if plan.has_pre:
        # 输入编号：字幕管道 #0、主背景 #1，段素材从 #2 起依次追加。
        graph_parts.append(
            _roll_segment_chain(
                f"{len(input_arg_lists) + 1}:v:0",
                "rollpre",
                job,
                plan.pre,
                plan.pre_ms,
                self_fade_in=True,
                tail_fade_ms=pre_half,
                tail_fade_color=_transition_color(pre_style),
            )
        )
        input_arg_lists.append(
            roll_segment_input_args(plan.pre, job, plan.pre_ms / 1000.0)
        )

    # 主段：交叉溶解克隆首帧提前量；黑/白场走剪切点两侧淡入淡出。
    graph_parts.append(
        _roll_main_chain(
            "1:v:0",
            "rollmain",
            job,
            main_ms,
            prepend_clone_ms=pre_v if pre_cross else 0,
            head_fade_ms=pre_half,
            head_fade_color=_transition_color(pre_style),
            tail_fade_ms=post_half,
            tail_fade_color=_transition_color(post_style),
        )
    )

    # 前黑 → 主段拼接。
    if plan.has_pre and pre_cross:
        graph_parts.append(
            f"[rollpre][rollmain]xfade=transition={_roll_xfade(pre_style)}"
            f":duration={_seconds(pre_v)}:offset={_seconds(plan.pre_ms - pre_v)}[rollpm];"
        )
    elif plan.has_pre:
        graph_parts.append(
            "[rollpre][rollmain]concat=n=2:v=1:a=0"
            f",fps={frame_rate_text(job.fps)}[rollpm];"
        )
    else:
        graph_parts.append("[rollmain]null[rollpm];")

    # 后黑段。
    if plan.has_post:
        graph_parts.append(
            _roll_segment_chain(
                f"{len(input_arg_lists) + 1}:v:0",
                "rollpost",
                job,
                plan.post,
                plan.post_ms,
                prepend_clone_ms=post_v if post_cross else 0,
                head_fade_ms=post_half,
                head_fade_color=_transition_color(post_style),
                self_fade_out=True,
            )
        )
        input_arg_lists.append(
            roll_segment_input_args(plan.post, job, plan.post_ms / 1000.0)
        )
        if post_cross:
            graph_parts.append(
                f"[rollpm]trim=duration={_seconds(plan.main_end_ms)},setpts=PTS-STARTPTS,"
                f"fps={frame_rate_text(job.fps)}[rollpmt];"
                f"[rollpmt][rollpost]xfade=transition={_roll_xfade(post_style)}"
                f":duration={_seconds(post_v)}:offset={_seconds(plan.main_end_ms - post_v)}[rollall];"
            )
        else:
            graph_parts.append(
                f"[rollpm]trim=duration={_seconds(plan.main_end_ms)},setpts=PTS-STARTPTS[rollpmt];"
                "[rollpmt][rollpost]concat=n=2:v=1:a=0"
                f",fps={frame_rate_text(job.fps)}[rollall];"
            )
    else:
        graph_parts.append("[rollpm]null[rollall];")

    graph_parts.append(
        f"[rollall]tpad=stop_mode=add:stop=-1:color=black,"
        f"trim=duration={max(duration_seconds, 0.001):.6f},setpts=PTS-STARTPTS[bg];"
    )
    return "".join(graph_parts), input_arg_lists


def background_graph(
    job: RenderJob, duration_seconds: float, plan: RollTimelinePlan | None = None
) -> tuple[str, list[list[str]]]:
    """产出 ``[bg]`` 的滤镜段与背景输入参数（前黑/后黑不活跃时与历史图一致）。"""

    if not format_needs_background(job.output_format):
        graph, inputs = transparent_background_chain(job, duration_seconds), []
    elif plan is not None and plan.active:
        graph, inputs = roll_background_graph(job, plan, duration_seconds)
    else:
        graph, inputs = background_scale_chain(job, duration_seconds), [
            background_input_args(resolved_background(job), job, duration_seconds)
        ]
    if job.export_start_ms or job.export_end_ms is not None:
        selected = resolve_export_range(
            resolve_duration_ms(job), job.fps, job.export_start_ms, job.export_end_ms,
        )
        # Trim after the complete background timeline (including roll transitions
        # and frame-rate conversion), before compositing the selected subtitles.
        graph = graph.replace("[bg];", "[bgfull];")
        graph += (f"[bgfull]trim=start_frame={selected.start}:end_frame={selected.stop},"
                  "setpts=PTS-STARTPTS[bg];")
    if job.output_format == OUTPUT_FORMAT_MP4:
        # Normalize the matrix and range of every background variant (including
        # roll segments) to the subtitle pipe's limited BT.709 YUV target.
        # Primaries and transfer remain the SDR BT.709 output assumption.
        graph = graph.replace("[bg];", "[bgraw];")
        graph += f"[bgraw]{_MP4_BT709_CONVERSION}[bg];"
    return graph, inputs


def _roll_audio_chain(index: int, label: str, start_ms: int, segment_seconds: float) -> str:
    chain = (
        f"[{index}:a:0]atrim=duration={max(segment_seconds, 0.001):.6f},"
        "asetpts=PTS-STARTPTS,"
        "aformat=sample_rates=48000:channel_layouts=stereo"
    )
    if start_ms > 0:
        chain += f",adelay={int(start_ms)}:all=1"
    chain += ",apad"
    return chain + f"[{label}];"


def roll_audio_plan(
    job: RenderJob, plan: RollTimelinePlan
) -> tuple[list[str], list[list[str]]]:
    """前黑/主段/后黑按段起止对齐的音频滤镜图与额外音频输入。

    返回 ``(滤镜图列表（产出 [aout]）， 音频专用输入参数列表)``。段间互不
    重叠，``amix normalize=0`` 直接求和即原样拼接；各段独立截断到自身段长
    （用户手动时长直接截音频）。主音频源沿用既有选择：独立音频优先，否则
    主背景视频内嵌音轨（透明格式没有背景画面输入时补一条仅音频输入）。
    """

    background = resolved_background(job)
    main_ms = max(plan.main_end_ms - plan.pre_ms, 0)
    needs_background = format_needs_background(job.output_format)

    # 输入编号约定与 roll_background_graph 一致：字幕管道 #0，主背景（含背景
    # 格式才有）#1，前黑/后黑素材随后；音频专用输入再往后排。透明格式没有
    # 任何背景画面输入，段音频一律走专用音频输入。
    visual_main = 1 if needs_background else None
    visual_pre = 2 if (plan.has_pre and needs_background) else None
    visual_post = (
        2 + (1 if plan.has_pre else 0) if (plan.has_post and needs_background) else None
    )
    # 音频专用输入排在全部视觉输入（含字幕管道 #0）之后；透明格式没有任何
    # 背景画面输入，从 #1 起就是音频专用。
    next_index = 1 + (1 if needs_background else 0) + (
        1 if (plan.has_pre and needs_background) else 0
    ) + (1 if (plan.has_post and needs_background) else 0)

    extra_inputs: list[list[str]] = []
    chains: list[str] = []
    labels: list[str] = []

    def _add(index: int, path_args: list[str] | None, start_ms: int, segment_ms: int) -> None:
        nonlocal next_index
        if path_args is not None:
            index = next_index
            next_index += 1
            extra_inputs.append(path_args)
        label = f"a{len(labels)}"
        chains.append(_roll_audio_chain(index, label, start_ms, segment_ms / 1000.0))
        labels.append(label)

    def _video_audio_args(path: str, *, offset_ms: int = 0) -> list[str]:
        args: list[str] = []
        if offset_ms:
            args.extend(["-ss", f"{offset_ms / 1000.0:.6f}"])
        args.extend(["-i", path])
        return args

    # 前黑音频：独立音频取代素材声音；否则视频素材内嵌音轨。
    if plan.has_pre:
        pre = plan.pre
        if pre.audio_path:
            _add(-1, ["-i", pre.audio_path], 0, plan.pre_ms)
        elif pre.source.kind == "video" and pre.source_has_audio:
            if visual_pre is not None:
                _add(visual_pre, None, 0, plan.pre_ms)
            else:
                _add(-1, _video_audio_args(str(pre.source.path)), 0, plan.pre_ms)

    # 主段音频：独立音频优先，否则主背景视频内嵌音轨。
    if job.audio_path is not None:
        _add(-1, ["-i", str(job.audio_path)], plan.pre_ms, main_ms)
    elif background.kind == "video" and job.main_background_has_audio:
        if visual_main is not None:
            _add(visual_main, None, plan.pre_ms, main_ms)
        else:
            _add(
                -1,
                _video_audio_args(
                    str(background.path), offset_ms=int(background.video_offset_ms or 0)
                ),
                plan.pre_ms,
                main_ms,
            )

    # 后黑音频同前黑。
    if plan.has_post:
        post = plan.post
        if post.audio_path:
            _add(-1, ["-i", post.audio_path], plan.main_end_ms, plan.post_ms)
        elif post.source.kind == "video" and post.source_has_audio:
            if visual_post is not None:
                _add(visual_post, None, plan.main_end_ms, plan.post_ms)
            else:
                _add(
                    -1,
                    _video_audio_args(str(post.source.path)),
                    plan.main_end_ms,
                    plan.post_ms,
                )

    if not labels:
        return [], []
    if len(labels) == 1:
        return [chains[0].replace(f"[{labels[0]}];", "[aout];")], extra_inputs
    return [
        *chains,
        f"{''.join(f'[{label}]' for label in labels)}"
        f"amix=inputs={len(labels)}:duration=longest:normalize=0[aout];",
    ], extra_inputs


def background_input_args(
    source: BackgroundSource, job: RenderJob, duration_seconds: float
) -> list[str]:
    """Return arguments for the background, which always occupies input #1."""

    if source.kind == "solid":
        color = QColor(source.color)
        if not color.isValid():
            raise ProcessingError(SourceMessage("背景颜色无效: {color}", color=source.color))
        return ["-f", "lavfi", "-i", _solid_input_graph(job, color, duration_seconds)]
    if source.is_gif:
        # Repeat a complete cycle even for GIFs authored to play just once.
        return ["-stream_loop", "-1", "-ignore_loop", "1", "-trans_color", "0", "-i", str(source.path)]
    if source.kind == "image":
        return still_image_input_args(job, str(source.path))
    if source.kind == "image_sequence":
        fps = normalize_sequence_fps(source.source_fps, job.fps)
        return [
            "-stream_loop",
            "-1",
            "-framerate",
            frame_rate_text(fps),
            "-start_number",
            str(max(int(source.sequence_start_number), 0)),
            "-i",
            ffmpeg_sequence_pattern(str(source.path)),
        ]
    args: list[str] = []
    if source.video_offset_ms:
        args.extend(["-ss", f"{source.video_offset_ms / 1000.0:.6f}"])
    args.extend(["-i", str(source.path)])
    return args


def _termuxva_prefix_and_device(mode: str) -> tuple[list[str], str | None]:
    """TermuxVA 模式的环境变量前缀与 ``-vaapi_device`` 参数值。

    Adreno 走 kgsl 后端（DRM 渲染节点 ``/dev/kgsl-3d0``），Mali 走 llvmpipe
    软件后端（X11 display ``:0``）。两者都用 termuxva 的 libva 驱动，区别
    只在 GPU 后端相关环境变量。
    """

    if mode == ENCODER_ADRENO_TERMUXVA:
        return (
            [
                "env",
                "MESA_LOADER_DRIVER_OVERRIDE=kgsl",
                "LIBVA_DRIVER_NAME=termuxva",
                "TERMUX_VA_BRIDGE=1",
                "TERMUX_VA_GPU_BACKEND=kgsl",
                "LD_PRELOAD=/usr/lib/aarch64-linux-gnu/libtva_drm_shim_wayland.so",
                "TERMUX_VA_X11_DRI3=1",
                "DISPLAY=:0",
            ],
            "/dev/kgsl-3d0",
        )
    if mode == ENCODER_MAIL_TERMUXVA:
        return (
            [
                "env",
                "MESA_LOADER_DRIVER_OVERRIDE=llvmpipe",
                "LIBVA_DRIVER_NAME=termuxva",
                "TERMUX_VA_BRIDGE=1",
                "TERMUX_VA_GPU_BACKEND=sw",
                "DISPLAY=:0",
            ],
            ":0",
        )
    return [], None


def overlay_format(job: RenderJob) -> str:
    """MP4 blends in 4:2:0 unless RGB blending was asked for; other formats keep RGB/alpha."""
    if job.output_format == OUTPUT_FORMAT_MP4 and not job.rgb_composite:
        # The output is yuv420p anyway: blending there skips an RGB round trip
        # per frame. Only chroma at thin coloured edges changes slightly.
        return "yuv420"
    return "auto"


def subtitle_pipe_format(job: RenderJob) -> str:
    """Pixel format of the subtitle rawvideo pipe: 4:2:0 blending takes YUVA directly."""
    return "yuva420p" if overlay_format(job) == "yuv420" else "rgba"


def build_render_command(
    ffmpeg_path: str,
    job: RenderJob,
    *,
    duration_ms: int | None = None,
    preview_image_path: Path | None = None,
    preview_width: int | None = None,
) -> list[str]:
    """Build the ffmpeg command used by the subtitle export executor."""

    validate_render_job(job)
    vaapi_mode = is_termuxva_mode(job.encoder_mode)
    if vaapi_mode and job.output_format != OUTPUT_FORMAT_MP4:
        # VAAPI 编码器只能封进 MP4；透明 MOV / qtrle / PNG 序列都不是合法目标。
        raise ProcessingError(SourceMessage("TermuxVA 编码仅支持 MP4 输出"))
    duration = resolve_duration_ms(job) if duration_ms is None else duration_ms
    duration_seconds = max(duration / 1000.0, 0.001)
    selected = (
        resolve_export_range(duration, job.fps, job.export_start_ms, job.export_end_ms)
        if job.export_start_ms or job.export_end_ms is not None else None
    )
    output_seconds = selected.duration_seconds if selected else duration_seconds
    roll_plan = resolve_roll_timeline(job)
    pipe_w, pipe_h = job.width, job.height
    mp4 = job.output_format == OUTPUT_FORMAT_MP4
    # Rawvideo carries no matrix metadata. Tag the sidecar's YUVA before
    # overlay negotiates its inputs, or FFmpeg can convert it as BT.601.
    subtitle_filter = _MP4_COLOR_PARAMS if subtitle_pipe_format(job) == "yuva420p" else "format=rgba"
    filter_graph = (
        background_graph(job, duration_seconds, roll_plan)[0]
        + f"[0:v:0]{subtitle_filter},setpts=PTS-STARTPTS[ov];"
        + f"[bg][ov]overlay=0:0:format={overlay_format(job)}"
        + ("[vraw]" if mp4 else "[v]")
    )
    if mp4:
        # The YUV pipe and background are both BT.709 limited before overlay.
        # Tag the filtered frame too: output-only -colorspace can leave H.264's
        # matrix unspecified when overlay has dropped the input frame metadata.
        filter_graph += (
            ";[vraw]"
            + ("scale=iw:ih:out_color_matrix=bt709:out_range=tv,"
               if job.rgb_composite else "")
            + f"format=yuv420p,{_MP4_COLOR_PARAMS}[v]"
        )
    video_label = "[v]"
    if preview_image_path is not None:
        preview_width = resolved_preview_width(job.width, preview_width)
        if format_has_alpha(job.output_format):
            # 透明格式的 [v] 是无背景的透明字幕层，而 jpg 预览承载不了 alpha
            # （直接编码会变成「黑底白字」，看起来像渲染失败）。给预览支路垫
            # 一层中灰底，明确表达「这是透明字幕层、画面里没有背景」。
            filter_graph += (
                ";[v]split=2[venc][vpin];"
                f"color=c=0x3F444C:s={job.width}x{job.height}:r={frame_rate_text(job.fps)}"
                f":d={output_seconds:.9f}[vpbg];"
                "[vpbg][vpin]overlay=0:0:format=auto[vpcomp];"
                f"[vpcomp]fps={_PREVIEW_FPS},scale={preview_width}:-2[vprev]"
            )
        else:
            filter_graph += (
                ";[v]split=2[venc][vpin];"
                f"[vpin]fps={_PREVIEW_FPS},scale={preview_width}:-2[vprev]"
            )
        video_label = "[venc]"
    if vaapi_mode:
        # 方案 A：背景/overlay 仍在 CPU，只在编码前上传到 VAAPI 设备。
        # 等价于简单转码里的 -vf "format=nv12,hwupload"，但本项目已有
        # -filter_complex，同一输出流不能再挂 -vf，故拼在图末尾。
        filter_graph += f";{video_label}format={_TERMUXVA_FORMAT},hwupload[vout]"
        video_label = "[vout]"
    needs_background = format_needs_background(job.output_format)

    vaapi_prefix, vaapi_device = _termuxva_prefix_and_device(job.encoder_mode)
    command = [
        *vaapi_prefix,
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "warning",
        # 机器可读心跳：每 ~0.5s 一行 key=value，交给导出看门狗判断
        # “在慢跑”还是“真停了”。-nostats 关掉 \r 刷屏的统计行。
        "-progress",
        "pipe:2",
        "-nostats",
    ]
    if vaapi_device is not None:
        command.extend(["-vaapi_device", vaapi_device])
    command.extend(
        [
            "-f",
            "rawvideo",
            "-pix_fmt",
            subtitle_pipe_format(job),
            "-s:v",
            f"{pipe_w}x{pipe_h}",
            "-r",
            frame_rate_text(job.fps),
            "-i",
            "pipe:0",
        ]
    )
    audio_input_index: int | None = None
    roll_audio_active = (
        roll_plan.active and job.include_audio and not is_png_sequence(job.output_format)
    )
    if roll_plan.active and needs_background:
        # 前黑/后黑生效：主背景、段素材按序占满背景输入位，音频进混音图。
        _, background_input_lists = background_graph(job, duration_seconds, roll_plan)
        for input_args in background_input_lists:
            command.extend(input_args)
    elif needs_background:
        command.extend(
            background_input_args(
                resolved_background(job), job, duration_seconds
            )
        )
    if roll_audio_active:
        audio_chains, audio_inputs = roll_audio_plan(job, roll_plan)
        for input_args in audio_inputs:
            command.extend(input_args)
        if audio_chains:
            filter_graph += ";" + "".join(audio_chains).rstrip(";")
            if selected:
                filter_graph = filter_graph.replace("[aout]", "[afull]")
                filter_graph += (
                    f";[afull]apad,atrim=start={selected.start_seconds:.9f}"
                    f":duration={output_seconds:.9f},asetpts=PTS-STARTPTS[aout]"
                )
    elif job.include_audio and not is_png_sequence(job.output_format):
        # MP4 与透明 MOV 都携带音频；PNG 序列的 image2 输出装不下音频。
        if job.audio_path is not None:
            # 独立音频：含背景格式排在输入 2；透明格式没有背景输入，排 1。
            audio_input_index = 2 if needs_background else 1
            command.extend(["-i", str(job.audio_path)])
        else:
            background = resolved_background(job)
            if background.kind == "video":
                if needs_background:
                    audio_input_index = 1
                else:
                    # 透明 MOV 不解码背景画面，但音频与 MP4 同源：把背景视频
                    # 作为「仅音频」输入（视频流未被引用，不参与解码）。
                    audio_input_index = 1
                    if background.video_offset_ms:
                        command.extend(
                            ["-ss", f"{background.video_offset_ms / 1000.0:.6f}"]
                        )
                    command.extend(["-i", str(background.path)])
    command.extend(["-filter_complex", filter_graph, "-map", video_label])
    roll_audio_mapped = False
    if roll_audio_active:
        # 混音图产出 [aout]；无任何可用段音频时回落既有 -map 口径。
        if "[aout]" in filter_graph:
            command.extend(["-map", "[aout]"])
            roll_audio_mapped = True
        else:
            audio_input_index = None
    if audio_input_index is not None:
        command.extend(["-map", f"{audio_input_index}:a:0?"])
        # Keep the audio timeline as long as the rendered video. apad emits
        # silence after EOF; the output -t bounds both streams to the job.
        audio_filter = "apad"
        if selected:
            audio_filter += (f",atrim=start={selected.start_seconds:.9f}"
                             f":duration={output_seconds:.9f},asetpts=PTS-STARTPTS")
        command.extend(["-af", audio_filter])
    has_output_audio = audio_input_index is not None or roll_audio_mapped
    command.extend(
        ["-t", f"{output_seconds:.9f}" if selected else f"{duration_seconds:.6f}",
         "-r", frame_rate_text(job.fps), "-fps_mode", "cfr"]
    )
    if job.output_format == OUTPUT_FORMAT_MP4:
        command.extend(
            video_encoder_options(
                ffmpeg_path,
                job.encoder_mode,
                crf=job.crf,
                preset=job.preset,
                codec=job.codec,
                bitrate_mbps=job.bitrate_mbps,
                encoding_parallelism=job.encoding_parallelism,
            )
        )
        # VAAPI 编码器的输入格式由滤镜图里的 format=nv12,hwupload 决定，
        # 不接受（也不应该）再传 -pix_fmt。
        if not vaapi_mode:
            mode = resolve_encoder_mode(ffmpeg_path, job.encoder_mode, job.codec)
            command.extend(["-pix_fmt", encoder_pixel_format(mode)])
        command.extend([
            "-color_range", "tv",
            "-colorspace", "bt709",
            "-color_primaries", "bt709",
            "-color_trc", "bt709",
        ])
        if has_output_audio:
            command.extend(["-c:a", "aac", "-b:a", "192k"])
        command.extend(["-movflags", "+faststart", str(job.output_path)])
    elif job.output_format == OUTPUT_FORMAT_MOV_TRANSPARENT:
        # ProRes 4444：NLE（PR/AE/达芬奇）对 4444 的 alpha 解释最成熟可靠，
        # 是透明 MOV 的默认推荐。prores_ks 仅 4444/4444 XQ 两档支持 alpha，
        # 这里固定 4444 + yuva444p10le。追求无损/小体积用 QuickTime 动画档。
        command.extend(
            [
                "-c:v",
                "prores_ks",
                "-profile:v",
                "4444",
                "-pix_fmt",
                "yuva444p10le",
            ]
        )
        if has_output_audio:
            # ProRes 素材惯例配 PCM，避免个别工具对 MOV 内 AAC 的兼容问题。
            command.extend(["-c:a", "pcm_s16le"])
        command.extend([str(job.output_path)])
    elif job.output_format == OUTPUT_FORMAT_MOV_QTRLE:
        # QuickTime Animation：无损真 alpha、行程编码对大面积透明的字幕层
        # 体积友好。注意多数播放器不合成它的 straight alpha（显示为黑底），
        # 导入 PR/AE 等剪辑软件才是正确的预览方式。
        command.extend(["-c:v", "qtrle", "-pix_fmt", "rgba"])
        if has_output_audio:
            command.extend(["-c:a", "pcm_s16le"])
        command.extend([str(job.output_path)])
    else:
        assert is_png_sequence(job.output_format)
        command.extend(
            [
                "-c:v",
                "png",
                "-pix_fmt",
                "rgba" if format_has_alpha(job.output_format) else "rgb24",
                "-start_number",
                "1",
                "-f",
                "image2",
                sequence_output_pattern(job.output_path),
            ]
        )
    if preview_image_path is not None:
        command.extend(
            [
                "-map",
                "[vprev]",
                "-f",
                "image2",
                "-update",
                "1",
                "-atomic_writing",
                "1",
                "-q:v",
                "2",
                str(preview_image_path),
            ]
        )
    return command
