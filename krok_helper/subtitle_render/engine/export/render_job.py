"""Stable input contract for subtitle video export."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from pathlib import Path

from krok_helper.subtitle_render.engine.export.encoder_select import (
    DEFAULT_CPU_PRESET,
    DEFAULT_QUALITY,
    DEFAULT_VIDEO_BITRATE_MBPS,
)
from krok_helper.subtitle_render.domain.audio_visualizer import AudioVisualizerConfig
from krok_helper.subtitle_render.domain.background import BackgroundSource
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.roll import RollSegmentConfig
from krok_helper.subtitle_render.domain.timing import TimingTrack


OUTPUT_FORMAT_MP4 = "mp4"
OUTPUT_FORMAT_PNG_TRANSPARENT = "png_transparent"
OUTPUT_FORMAT_PNG_COMPOSITED = "png_composited"
OUTPUT_FORMAT_MOV_TRANSPARENT = "mov_transparent"
OUTPUT_FORMAT_MOV_QTRLE = "mov_qtrle"
"""Export output formats selectable on the export page.

``mov_transparent`` is ProRes 4444 (best NLE alpha compatibility); ``mov_qtrle``
is QuickTime Animation (lossless, smaller, but many players don't composite its
straight alpha — import into an NLE to preview correctly).
"""

OUTPUT_FORMATS = (
    OUTPUT_FORMAT_MP4,
    OUTPUT_FORMAT_PNG_TRANSPARENT,
    OUTPUT_FORMAT_PNG_COMPOSITED,
    OUTPUT_FORMAT_MOV_TRANSPARENT,
    OUTPUT_FORMAT_MOV_QTRLE,
)


def is_png_sequence(output_format: str) -> bool:
    """Whether the format writes numbered PNG frames into ``output_path``."""

    return output_format in {
        OUTPUT_FORMAT_PNG_TRANSPARENT,
        OUTPUT_FORMAT_PNG_COMPOSITED,
    }


def format_has_alpha(output_format: str) -> bool:
    """Whether the exported frames keep an alpha (transparency) channel."""

    return output_format in {
        OUTPUT_FORMAT_PNG_TRANSPARENT,
        OUTPUT_FORMAT_MOV_TRANSPARENT,
        OUTPUT_FORMAT_MOV_QTRLE,
    }


def format_needs_background(output_format: str) -> bool:
    """Whether the format composites the subtitle layer over a background."""

    return output_format in {
        OUTPUT_FORMAT_MP4,
        OUTPUT_FORMAT_PNG_COMPOSITED,
    }


@dataclass(frozen=True)
class RenderJob:
    """All user-selected inputs required to render one subtitle video."""

    track: TimingTrack
    style: Style
    background_video_path: Path
    output_path: Path
    """MP4/MOV: the output file; PNG sequence: the frame folder itself."""
    background_source: BackgroundSource | None = None
    audio_path: Path | None = None
    width: int = 1920
    height: int = 1080
    fps: int | float = 60
    duration_ms: int | None = None
    include_audio: bool = True
    """MP4 与透明 MOV 携带音频（背景视频内嵌音轨或独立音频）；PNG 序列无音频。"""
    encoder_mode: str = "cpu"
    crf: float = DEFAULT_QUALITY
    preset: str = DEFAULT_CPU_PRESET
    codec: str = "h264"
    output_format: str = OUTPUT_FORMAT_MP4
    gpu_export_enabled: bool | None = None
    extra_tracks: tuple[TimingTrack, ...] = ()
    """Additional subtitle sources composited after the primary track."""
    bitrate_mbps: int = DEFAULT_VIDEO_BITRATE_MBPS
    """Average video bitrate in Mbps for VideoToolbox encoding."""
    encoding_parallelism: int = 0
    """Encoder-specific launch concurrency; 0 keeps its default."""
    rgb_composite: bool = False
    """MP4: blend subtitles in RGB before the 4:2:0 conversion (the earlier behaviour).

    By default MP4 blends directly in YUV 4:2:0, which encodes faster; only
    thin coloured edges differ slightly, and the file is 4:2:0 either way."""
    low_priority: bool = False
    """Run the Skia renderer and FFmpeg below normal priority (user choice).

    Keeps other programs responsive on a busy machine, but the export
    becomes much slower; normal priority is the default."""
    render_workers: int | None = None
    """Explicit Skia workers for a benchmark trial; ordinary exports use the saved profile."""
    pre_roll: "RollSegmentConfig | None" = None
    """前黑段配置（片头插入）；``None`` = 未启用。"""
    post_roll: "RollSegmentConfig | None" = None
    """后黑段配置（片尾追加）；``None`` = 未启用。"""
    main_media_end_ms: int | None = None
    """主背景素材时长（视频背景 = 视频时长；决定后黑接续点）。"""
    main_audio_end_ms: int | None = None
    """主背景独立音频时长（独立音频作为可听音源参与内容长度）。"""
    main_background_has_audio: bool = False
    """主背景视频是否内嵌音轨（独立音频未覆盖时供混音图使用；探针事实）。"""
    main_background_interlaced: bool = False
    """主背景视频是否为隔行扫描（field_order 为 tt/bb/tb/bt；探针事实）。"""
    main_background_source_fps: float | None = None
    """主背景视频原始帧率（隔行反交错决定单倍帧/倍帧模式；探针事实）。"""
    main_background_color_params: str = ""
    """主背景视频未标记的色彩参数按惯例补全后的 ``setparams`` 选项（MP4 用）。

    由 :func:`untagged_video_color_params` 按探针事实生成；空串表示不补，
    交给 BT.709 规整步骤按 FFmpeg 默认（BT.601）换算。"""
    main_background_gamut_filter: str = ""
    """主背景为广色域 SDR 视频时映射到 BT.709 色域的 ``colorspace`` 滤镜。

    由 :func:`wide_gamut_conversion_filter` 按探针事实生成；空串表示不转换。"""
    roll_shift_ms: int = 0
    """前黑开启且自动偏移时歌词展示层整体后移量（渲染器冻结值）。"""
    title_duration_ms: int | None = None
    """标题 tail 锚定时长（display 坐标的内容结束时刻；前黑后黑生效时由渲染器冻结）。"""
    export_start_ms: int = 0
    export_end_ms: int | None = None
    """Optional clip in complete display-timeline coordinates; end is exclusive."""
    audio_visualizer: AudioVisualizerConfig | None = None
    """音频可视化设置；``None`` 或未启用时不画可视化。"""
    audio_visualizer_ir: dict[str, Any] | None = field(default=None, compare=False, hash=False)
    """渲染器分析音频后冻结的可视化场景描述（:meth:`VisualizerScene.to_ir`）。"""
