from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


INTERLACED_FIELD_ORDERS: frozenset[str] = frozenset({"tt", "bb", "tb", "bt"})


def is_interlaced_field_order(field_order: str | None) -> bool:
    """Return True only when ffprobe reports an explicit interlaced field order."""
    return str(field_order or "").strip().lower() in INTERLACED_FIELD_ORDERS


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

    @property
    def is_interlaced(self) -> bool:
        return is_interlaced_field_order(self.video_field_order)
