from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


INTERLACED_FIELD_ORDERS: frozenset[str] = frozenset({"tt", "bb", "tb", "bt"})


def is_interlaced_field_order(field_order: str | None) -> bool:
    """Return True only when ffprobe reports an explicit interlaced field order."""
    return str(field_order or "").strip().lower() in INTERLACED_FIELD_ORDERS


def square_pixel_size(width: int, height: int, sample_aspect: float | None) -> tuple[int, int]:
    """Size of a video frame once its non-square pixels are expanded for display.

    The short axis grows, so no detail is lost; Qt sizes its frames the same
    way. ``krok_helper.ffmpeg.SQUARE_PIXEL_SCALE`` is the FFmpeg counterpart.
    """
    if not sample_aspect or sample_aspect == 1:
        return width, height
    if sample_aspect > 1:
        return int(width * sample_aspect / 2 + 0.5) * 2, height
    return width, int(height / sample_aspect / 2 + 0.5) * 2


@dataclass(frozen=True)
class AudioStreamInfo:
    codec: str | None
    sample_rate: int | None
    bits_per_sample: int | None
    channels: int | None


@dataclass
class MediaInfo:
    path: Path
    duration: float
    video_streams: int
    audio_streams: int
    subtitle_streams: int
    sample_rate: int | None = None
    channels: int | None = None
    # 主视频流的几何参数（仅当 video_streams > 0 时有值）。subtitle_render 等
    # 下游模块用来决定渲染分辨率 / 帧率默认值。
    video_width: int | None = None
    video_height: int | None = None
    # 像素宽高比（SAR）。非方形像素视频（如 1080×720、SAR 32:27，显示为 16:9）的
    # 存储尺寸与显示尺寸不同；None 表示未标记，按方形像素处理。
    video_sample_aspect: float | None = None
    video_fps: float | None = None
    video_codec: str | None = None
    video_field_order: str | None = None
    # 主视频流的色彩矩阵与范围（ffprobe color_space / color_range）。有视频流但
    # 未标记时为 "unknown"；None 表示没有视频流。
    video_color_space: str | None = None
    video_color_range: str | None = None
    # 主视频流的原色与传输特性（ffprobe color_primaries / color_transfer），取值规则同上。
    video_color_primaries: str | None = None
    video_color_transfer: str | None = None
    # 首条音轨的实际位深。解码后的 sample_fmt 可能使用更宽的容器。
    audio_bits_per_sample: int | None = None
    # 容器可能因旧音轨较长而超出画面时长。
    video_duration: float | None = None
    # 按封装顺序保留每条音轨的编码规格，单轨调用方仍可直接读取上面的首轨字段。
    audio_tracks: tuple[AudioStreamInfo, ...] = ()

    @property
    def display_size(self) -> tuple[int, int]:
        """视频的实际显示尺寸；没有视频流时为 ``(0, 0)``。"""
        return square_pixel_size(
            self.video_width or 0, self.video_height or 0, self.video_sample_aspect
        )

    @property
    def is_interlaced(self) -> bool:
        return is_interlaced_field_order(self.video_field_order)
