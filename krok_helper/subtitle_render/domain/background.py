"""Background-source domain model and image-sequence path semantics."""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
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


IMAGE_SCALE_MIN = 10
IMAGE_SCALE_MAX = 300
IMAGE_OFFSET_LIMIT = 16384
IMAGE_BLUR_MAX = 100
IMAGE_BREATH_MAX = 12
IMAGE_DRIFT_MAX = 10
# 100% retains the existing light intensity. At 160% the peak alpha is still only 35%.
IMAGE_LIGHT_FLOW_MAX = 160


@dataclass(frozen=True)
class ImagePlacement:
    """Image-only adjustments. Offsets and Gaussian sigma are in output pixels."""

    scale_pct: int = 100
    opacity_pct: int = 100
    offset_x_px: int = 0
    offset_y_px: int = 0
    base_color: str = "#000000"
    rotation_deg: int = 0
    blur_px: int = 0
    frost_pct: int = 0
    brightness_pct: int = 0
    contrast_pct: int = 100
    saturation_pct: int = 100
    vignette_pct: int = 0
    vignette_range_pct: int = 70
    overlay_pct: int = 0
    overlay_color: str = "#000000"
    gradient_pct: int = 0
    gradient_color: str = "#000000"
    gradient_direction: Literal["up", "down", "left", "right"] = "down"
    gradient_range_pct: int = 60
    bloom_pct: int = 0
    grain_pct: int = 0
    light_leak_pct: int = 0
    breath_pct: int = 0
    drift_pct: int = 0
    light_flow_pct: int = 0

    @property
    def animated(self) -> bool:
        return bool(self.breath_pct or self.drift_pct or self.light_flow_pct)

    @property
    def has_atmosphere(self) -> bool:
        return bool(self.bloom_pct or self.grain_pct or self.light_leak_pct)

    def for_source(self, kind: str) -> ImagePlacement:
        """Sequences retain their existing adjustments but never use still/GIF-only effects."""
        if kind == "image" or not (self.animated or self.has_atmosphere):
            return self
        return replace(self, bloom_pct=0, grain_pct=0, light_leak_pct=0,
                       breath_pct=0, drift_pct=0, light_flow_pct=0)

    @property
    def has_color_effects(self) -> bool:
        # Choosing a colour, range or direction alone must not alter the picture.
        return bool(self.brightness_pct or self.contrast_pct != 100 or self.saturation_pct != 100
                    or self.vignette_pct or self.overlay_pct or self.gradient_pct)

    @property
    def has_effects(self) -> bool:
        return bool(self.rotation_deg or self.blur_px or self.frost_pct or self.has_color_effects
                    or self.has_atmosphere or self.animated)

    def with_preset(self, key: str, *, kind: str = "image") -> ImagePlacement:
        """Style and motion can be mixed in either order. Original resets both."""
        if key in IMAGE_MOTION_PRESETS:
            return self.with_animation_from(IMAGE_MOTION_PRESETS[key]) if kind == "image" else self
        styles = IMAGE_EFFECT_PRESETS if kind == "image" else IMAGE_SEQUENCE_PRESETS
        styled = replace(
            styles[key],
            scale_pct=self.scale_pct, rotation_deg=self.rotation_deg,
            offset_x_px=self.offset_x_px, offset_y_px=self.offset_y_px,
            opacity_pct=self.opacity_pct, base_color=self.base_color,
        )
        if kind == "image" and key != "original":
            return styled.with_animation_from(self)
        return styled

    def with_animation_from(self, other: ImagePlacement) -> ImagePlacement:
        return replace(self, breath_pct=other.breath_pct, drift_pct=other.drift_pct,
                       light_flow_pct=other.light_flow_pct)

    @property
    def motion_preset_key(self) -> str | None:
        motion = ImagePlacement().with_animation_from(self)
        return next((key for key, value in IMAGE_MOTION_PRESETS.items() if value == motion), None)

    def preset_for_source(self, kind: str) -> str | None:
        # The saved values are authoritative, including after a manual edit.
        return next((key for key in IMAGE_EFFECT_PRESETS if self.with_preset(key, kind=kind) == self), None)

    @property
    def preset_key(self) -> str | None:
        return self.preset_for_source("image")

    @classmethod
    def from_dict(cls, value: object) -> ImagePlacement:
        if not isinstance(value, dict):
            return cls()

        def number(key, low, high, default):
            raw = value.get(key)
            return max(low, min(high, raw)) if type(raw) is int else default

        def color(key):
            raw = value.get(key)
            return raw if isinstance(raw, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", raw) else "#000000"

        direction = value.get("gradient_direction")
        return cls(
            scale_pct=number("scale_pct", IMAGE_SCALE_MIN, IMAGE_SCALE_MAX, 100),
            opacity_pct=number("opacity_pct", 0, 100, 100),
            offset_x_px=number("offset_x_px", -IMAGE_OFFSET_LIMIT, IMAGE_OFFSET_LIMIT, 0),
            offset_y_px=number("offset_y_px", -IMAGE_OFFSET_LIMIT, IMAGE_OFFSET_LIMIT, 0),
            base_color=color("base_color"),
            rotation_deg=number("rotation_deg", -180, 180, 0),
            blur_px=number("blur_px", 0, IMAGE_BLUR_MAX, 0),
            frost_pct=number("frost_pct", 0, 100, 0),
            brightness_pct=number("brightness_pct", -100, 100, 0),
            contrast_pct=number("contrast_pct", 0, 200, 100),
            saturation_pct=number("saturation_pct", 0, 200, 100),
            vignette_pct=number("vignette_pct", 0, 100, 0),
            vignette_range_pct=number("vignette_range_pct", 1, 100, 70),
            overlay_pct=number("overlay_pct", 0, 100, 0),
            overlay_color=color("overlay_color"),
            gradient_pct=number("gradient_pct", 0, 100, 0),
            gradient_color=color("gradient_color"),
            gradient_direction=direction if direction in ("up", "down", "left", "right") else "down",
            gradient_range_pct=number("gradient_range_pct", 1, 100, 60),
            bloom_pct=number("bloom_pct", 0, 100, 0),
            grain_pct=number("grain_pct", 0, 100, 0),
            light_leak_pct=number("light_leak_pct", 0, 100, 0),
            breath_pct=number("breath_pct", 0, IMAGE_BREATH_MAX, 0),
            drift_pct=number("drift_pct", 0, IMAGE_DRIFT_MAX, 0),
            light_flow_pct=number("light_flow_pct", 0, IMAGE_LIGHT_FLOW_MAX, 0),
        )

    def to_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self) if getattr(self, f.name) != f.default}

    @property
    def opacity(self) -> float:
        return self.opacity_pct / 100

    def fit_size(self, width: int, height: int) -> tuple[int, int]:
        """The same integer fit box for Qt and FFmpeg, before any cropping."""
        return max(1, round(width * self.scale_pct / 100)), max(1, round(height * self.scale_pct / 100))

    def rect(self, width: int, height: int, image_width: int, image_height: int, *,
             cover: bool) -> tuple[int, int, int, int]:
        """Fit, then zoom around the center and translate. Clip only at the canvas edge."""
        fit = max if cover else min
        box_w, box_h = self.fit_size(width, height)
        # FFmpeg force_original_aspect_ratio rounds the fitted edge half up.
        w = max(1, fit(box_w, int(box_h * image_width / image_height + 0.5)))
        h = max(1, fit(box_h, int(box_w * image_height / image_width + 0.5)))
        return (width - w) // 2 + self.offset_x_px, (height - h) // 2 + self.offset_y_px, w, h


# Only ordinary image settings are saved. Changing a recipe in a later version
# must never restyle an existing project.
IMAGE_SEQUENCE_PRESETS = {
    "original": ImagePlacement(),
    "album": ImagePlacement(
        blur_px=28, brightness_pct=-28, contrast_pct=90, saturation_pct=110,
        vignette_pct=46, vignette_range_pct=95, gradient_pct=30,
    ),
    "frosted": ImagePlacement(
        blur_px=14, frost_pct=65, contrast_pct=92, saturation_pct=82,
        overlay_color="#e8f4ff", overlay_pct=22,
    ),
    "cinema": ImagePlacement(
        brightness_pct=-7, contrast_pct=118, saturation_pct=68, frost_pct=9,
        vignette_pct=55, vignette_range_pct=90, overlay_color="#123445", overlay_pct=9,
    ),
    "dream": ImagePlacement(
        blur_px=4, brightness_pct=8, contrast_pct=90, saturation_pct=115,
        overlay_color="#ffe2bf", overlay_pct=13,
        gradient_color="#ffc5df", gradient_pct=16, gradient_direction="up", gradient_range_pct=75,
    ),
    "mono": ImagePlacement(saturation_pct=0, contrast_pct=124, brightness_pct=-8, vignette_pct=24),
}

# The image/GIF inspector also has atmosphere and camera controls. Numbered
# sequences keep their original recipes, with no hidden effect parameters.
IMAGE_EFFECT_PRESETS = {
    "original": IMAGE_SEQUENCE_PRESETS["original"],
    "album": replace(IMAGE_SEQUENCE_PRESETS["album"], bloom_pct=22, gradient_pct=36),
    "frosted": replace(IMAGE_SEQUENCE_PRESETS["frosted"], bloom_pct=28, frost_pct=52, overlay_pct=18),
    "cinema": replace(IMAGE_SEQUENCE_PRESETS["cinema"], frost_pct=0, grain_pct=23),
    "dream": replace(IMAGE_SEQUENCE_PRESETS["dream"], blur_px=2, bloom_pct=55, light_leak_pct=26),
    "mono": replace(IMAGE_SEQUENCE_PRESETS["mono"], grain_pct=28),
}

IMAGE_MOTION_PRESETS = {
    "still": ImagePlacement(),
    "breathe": ImagePlacement(breath_pct=3),
    "zoom": ImagePlacement(breath_pct=9),
    "pan": ImagePlacement(drift_pct=7),
    "warm_light": ImagePlacement(light_flow_pct=115),
    "wander": ImagePlacement(breath_pct=5, drift_pct=4, light_flow_pct=70),
}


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
    media_motion: BackgroundMotion = BackgroundMotion()
    image_placement: ImagePlacement = ImagePlacement()
    sequence_frame_count: int = 0  # Derived on import and reload, never persisted.

    @property
    def selected_motion(self) -> BackgroundMotion:
        # Old media projects can have a dormant solid design, including scenery.
        if self.kind == "solid":
            return self.motion
        return replace(self.media_motion, scenery="none") if self.media_motion.scenery != "none" else self.media_motion

    @property
    def active_motion(self) -> BackgroundMotion | None:
        motion = self.selected_motion
        return motion if motion.active else None

    def with_motion(self, motion: BackgroundMotion) -> BackgroundSource:
        """Switch the recommended base colour with the scenery, keeping hand-picked tints."""
        if self.kind != "solid":
            motion = replace(motion, scenery="none")
            return self if motion == self.media_motion else replace(self, media_motion=motion)
        color = self.color
        if self.motion.scenery != motion.scenery and color.lower() == SCENERY_COLORS.get(self.motion.scenery, "#000000"):
            color = SCENERY_COLORS.get(motion.scenery, "#000000")
        return replace(self, color=color, motion=motion)

    @property
    def is_gif(self) -> bool:
        return self.kind == "image" and bool(self.path) and Path(self.path).suffix.lower() == ".gif"

    @property
    def has_image_effects(self) -> bool:
        return self.kind in {"image", "image_sequence"} and self.image_placement.for_source(self.kind).has_effects

    @property
    def has_image_animation(self) -> bool:
        return self.kind == "image" and self.image_placement.animated

    @property
    def has_timed_image(self) -> bool:
        return self.kind == "image_sequence" or self.is_gif or self.has_image_animation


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
    index = background_sequence_frame_index(source, t_ms)
    if source.sequence_frame_count > 0:
        index %= source.sequence_frame_count  # FFmpeg loops the main sequence with -stream_loop -1.
    index += max(int(source.sequence_start_number), 0)
    raw = str(source.path)
    match = re.search(r"%0?(\d*)d", raw)
    if match:
        width = int(match.group(1) or 0)
        number = f"{index:0{width}d}" if width else str(index)
        return Path(raw[: match.start()] + number + raw[match.end() :])
    return Path(raw)


def count_image_sequence_frames(
    pattern: Path | str, start_number: int = 0, limit: int | None = 100_000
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
    while limit is None or count < max(int(limit), 1):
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
