"""Backend-neutral paint and karaoke color domain model."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional


ColorFillMode = Literal[
    "solid",
    "gradient_horizontal",
    "gradient_vertical",
    "gradient_radial",
    "split_vertical",
    "image",
    "material",
]
GradientSpace = Literal["line", "canvas", "glyph"]
GRADIENT_SPACES: tuple[GradientSpace, ...] = ("line", "canvas", "glyph")
GRADIENT_FILL_MODES: frozenset[str] = frozenset(
    {"gradient_horizontal", "gradient_vertical", "gradient_radial", "split_vertical"}
)
# Surface material kinds (Skia only) and their UI names, in menu order.
MATERIAL_KIND_LABELS: dict[str, str] = {
    "chrome": "流光镀铬",
    "iridescent": "全息镭射",
    "halftone": "半调网点",
    "sparkle": "星尘闪粉",
    "inverse_grunge": "反相斑驳",
    "liquid_glass": "液态玻璃",
    "frosted_glass": "磨砂玻璃",
    "crumpled_foil": "褶皱箔面",
    "satin": "丝绸缎面",
    "flowing_ice": "冰透流光",
    "water_surface": "水面波光",
    "lava_embers": "熔岩余烬",
}
MATERIAL_KINDS: tuple[str, ...] = tuple(MATERIAL_KIND_LABELS)
GLASS_MATERIAL_KINDS: frozenset[str] = frozenset({"liquid_glass", "frosted_glass"})
SHAPED_MATERIAL_KINDS: frozenset[str] = GLASS_MATERIAL_KINDS | {"flowing_ice", "water_surface"}
STATIC_MATERIAL_KINDS: frozenset[str] = frozenset({"inverse_grunge", "crumpled_foil"})
ColorStateKey = Literal["before", "after"]
ColorLayerKey = Literal["text", "stroke", "stroke2", "shadow", "glow"]


@dataclass
class GradientPath:
    """Editable HSV disk route; renderers consume only the baked stops."""

    points: list[tuple[float, float]] = field(default_factory=list)
    start_pct: float = 0
    end_pct: float = 100
    # Ordered (polyline vertex index, exact RGBA color), including both ends.
    anchors: list[tuple[int, str]] = field(default_factory=list)
    route_mode: Optional[str] = None
    # Stable creation numbers for interior anchors, independent of route order.
    waypoint_ids: list[int] = field(default_factory=list)


@dataclass
class PaintFill:
    """One fill shared by visual layers; colors are legacy hex or explicit linear(r,g,b,a)."""

    mode: ColorFillMode = "solid"
    color: str = "#FFFFFF"
    start_color: str = "#FFFFFF"
    end_color: str = "#FFFFFF"
    gradient_stops: list[tuple[float, str]] = field(default_factory=list)
    split_top_color: str = "#FFFFFF"
    split_bottom_color: str = "#FFFFFF"
    split_position_pct: float = 50
    # Hard-edged vertical color bands: each item marks where that color starts.
    # The final 100% endpoint repeats the last band color for editor/persistence.
    split_stops: list[tuple[float, str]] = field(default_factory=list)
    image_path: str = ""
    image_scale_pct: int = 100
    gradient_angle_deg: Optional[float] = None
    # 新画笔与旧工程缺字段时共用单字默认值。
    gradient_space: GradientSpace = "glyph"
    radial_center_x_pct: float = 50.0
    radial_center_y_pct: float = 50.0
    radial_radius_x_pct: float = 50.0
    radial_radius_y_pct: float = 50.0
    radial_rotation_deg: float = 0.0  # Clockwise, independent of inactive linear/split angles.
    material_kind: str = "chrome"
    material_speed_pct: int = 40
    material_scale_pct: int = 100
    material_size_pct: int = 100
    material_spot_color: Optional[str] = None  # None keeps the inverse-grunge marks automatic.
    gradient_path: Optional[GradientPath] = field(default=None, metadata={"render": False})


def effective_gradient_angle_deg(fill: PaintFill) -> float:
    """Return the effective linear/split angle in [0, 360), preserving legacy defaults."""
    if fill.gradient_angle_deg is not None:
        return float(fill.gradient_angle_deg) % 360.0
    return 0.0 if fill.mode == "gradient_horizontal" else 90.0


def _paint_fill(
    color: str,
    *,
    mode: ColorFillMode = "solid",
    end: Optional[str] = None,
) -> PaintFill:
    end_color = end or color
    return PaintFill(
        mode=mode,
        color=color,
        start_color=color,
        end_color=end_color,
        gradient_stops=[(0, color), (100, end_color)],
        split_top_color=color,
        split_bottom_color=end_color,
        split_stops=[(0, color), (50, end_color), (100, end_color)],
    )


@dataclass
class KaraokeColorState:
    """Colors for one karaoke state: before singing or after singing."""

    text: PaintFill = field(default_factory=lambda: _paint_fill("#FFFFFF"))
    stroke: PaintFill = field(default_factory=lambda: _paint_fill("#222222"))
    stroke2: PaintFill = field(default_factory=lambda: _paint_fill("#000000"))
    shadow: PaintFill = field(default_factory=lambda: _paint_fill("#000000"))
    glow: Optional[PaintFill] = None


@dataclass
class KaraokeColors:
    """NicoKara-style color matrix: before/after x visual layers."""

    before: KaraokeColorState = field(
        default_factory=lambda: KaraokeColorState(
            text=_paint_fill("#FFFFFF"),
            stroke=_paint_fill("#222222"),
            stroke2=_paint_fill("#000000"),
            shadow=_paint_fill("#000000"),
        )
    )
    after: KaraokeColorState = field(
        default_factory=lambda: KaraokeColorState(
            text=_paint_fill("#FF5A6F"),
            stroke=_paint_fill("#222222"),
            stroke2=_paint_fill("#000000"),
            shadow=_paint_fill("#000000"),
        )
    )
