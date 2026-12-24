"""Background-source domain model and image-sequence path semantics."""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import isfinite
from pathlib import Path
import re
from typing import Literal, Optional

from krok_helper.subtitle_render.domain.frame_rate import frame_rate

# 图片序列「源帧率」预设档位：主流整数/NTSC 系 + 慢速档（0.5 = 每张 2 秒）。
IMAGE_SEQUENCE_FPS_PRESETS: tuple[int | float, ...] = (
    0.25,
    0.5,
    1,
    2,
    3,
    5,
    8,
    10,
    12,
    15,
    23.976,
    24,
    25,
    29.97,
    30,
    50,
    59.94,
    60,
    120,
)


SCENERY_COLORS = {
    "hanami": "#fff4e5", "wetland": "#10292e", "autumn": "#fff0d3", "alpine": "#14223f",
    "sunset": "#db7780", "city": "#161337", "cosmos": "#0e1031", "ink": "#f3f0e6",
    "synth": "#260d43", "ocean": "#063e59", "washi": "#142e4b", "paper": "#fff4de",
}
MOTION_KINDS = ("none", "sakura", "snow", "fireflies", "maple", "rain", "meteors", "lanterns", "bokeh", "aurora")


@dataclass(frozen=True)
class BackgroundMotion:
    kind: str = "none"
    density: int = 100
    speed: int = 100
    scenery: str = "none"

    @property
    def active(self) -> bool:
        return self.kind != "none" or self.scenery != "none"

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict):
            return cls()
        kind, scenery = value.get("kind"), value.get("scenery")
        if kind == "hanami":  # Early projects stored the branch and falling petals as one effect.
            kind, scenery = "sakura", "hanami"
        if kind not in MOTION_KINDS:
            kind = "none"
        if not isinstance(scenery, str) or scenery not in SCENERY_COLORS:
            scenery = "none"

        def percent(name):
            v = value.get(name)
            return min(200, max(20, v)) if type(v) is int else 100

        return cls(kind, percent("density"), percent("speed"), scenery)


@dataclass
class BackgroundSource:
    """Video, image, image-sequence, or solid subtitle background.

    Image-sequence ``path`` values may point at the first frame or an ffmpeg
    number pattern; ``source_fps`` controls frame selection. ``image_fit``
    applies only to image sources: ``cover`` preserves legacy crop-to-fill
    behavior while ``contain`` letterboxes. Video backgrounds always use the
    product's fixed contain semantics in preview and export.
    """

    kind: Literal["video", "image", "image_sequence", "solid"] = "solid"
    path: Optional[str] = None
    color: str = "#000000"
    source_fps: Optional[int | float] = None
    sequence_start_number: int = 0
    video_offset_ms: int = 0
    image_fit: Literal["cover", "contain"] = "cover"
    motion: BackgroundMotion = BackgroundMotion()

    @property
    def active_motion(self) -> BackgroundMotion | None:
        """Keep the design in the project while another medium replaces the solid background."""
        return self.motion if self.kind == "solid" and self.motion.active else None

    def with_motion(self, motion: BackgroundMotion) -> BackgroundSource:
        """Switch the recommended base colour with the scenery, keeping hand-picked tints."""
        if self.kind != "solid":
            return self
        color = self.color
        if self.motion.scenery != motion.scenery and color.lower() == SCENERY_COLORS.get(self.motion.scenery, "#000000"):
            color = SCENERY_COLORS.get(motion.scenery, "#000000")
        return replace(self, color=color, motion=motion)

    @property
    def is_gif(self) -> bool:
        return self.kind == "image" and bool(self.path) and Path(self.path).suffix.lower() == ".gif"


def normalize_sequence_fps(value: object, fallback: int | float = 60) -> int | float:
    """Coerce an image-sequence source fps to a positive finite ``int | float``.

    整数值返回 ``int``（旧工程的 24 序列化回仍是 24）；解析失败、非有限或
    不大于零时返回 ``fallback``。小数与 NTSC 系原样保留（0.5、23.976）。
    """
    try:
        fps = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    if not isfinite(fps) or fps <= 0:
        return fallback
    return int(fps) if fps.is_integer() else fps


def background_sequence_frame_index(source: BackgroundSource, t_ms: int) -> int:
    """Zero-based sequence frame index at ``t_ms``（不含起始编号）。

    用有理帧率做整数运算，浮点小数（0.5）与 1/30 这类经 ``float`` 存储的
    分数值都不会在切换边界上漂移。
    """
    rate = frame_rate(normalize_sequence_fps(source.source_fps, 60))
    return max(int(t_ms), 0) * rate.numerator // (1000 * rate.denominator)


def background_sequence_frame_path(
    source: BackgroundSource,
    t_ms: int,
) -> Optional[Path]:
    """Resolve the current image-sequence frame from an ffmpeg number pattern."""
    if source.kind != "image_sequence" or not source.path:
        return None
    index = background_sequence_frame_index(source, t_ms) + max(
        int(source.sequence_start_number), 0
    )
    raw = str(source.path)
    match = re.search(r"%0?(\d*)d", raw)
    if match:
        width = int(match.group(1) or 0)
        number = f"{index:0{width}d}" if width else str(index)
        return Path(raw[: match.start()] + number + raw[match.end() :])
    return Path(raw)


def count_image_sequence_frames(
    pattern: Path | str, start_number: int = 0, limit: int = 100_000
) -> int:
    """数出图片序列的实际帧数（``%0Nd`` 模式自起始编号起连续探到断号）。"""

    path = Path(pattern)
    match = re.search(r"%0?(\d*)d", path.name)
    if match is None:
        return 0
    width = int(match.group(1) or 0)
    prefix = path.name[: match.start()]
    suffix = path.name[match.end() :]
    count = 0
    index = max(int(start_number), 0)
    while count < max(int(limit), 1):
        stem = f"{index:0{width}d}" if width else str(index)
        if not (path.parent / f"{prefix}{stem}{suffix}").exists():
            break
        count += 1
        index += 1
    return count


def infer_image_sequence_pattern(path: Path) -> tuple[Path, int]:
    """Convert ``frame_0001.png`` to an ffmpeg pattern and start number."""
    match = re.search(r"(\d+)$", path.stem)
    if not match:
        return path, 0
    start = int(match.group(1))
    pattern = path.with_name(
        path.stem[: match.start()] + f"%0{len(match.group(1))}d" + path.suffix
    )
    return pattern, start


# Historical public alias retained by ``models`` and external callers.
Background = BackgroundSource
