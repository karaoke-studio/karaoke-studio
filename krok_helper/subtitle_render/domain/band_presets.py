"""Built-in presets for the per-line background strip (行背景带).

The shipped assets live under ``assets/subtitle_render/band_presets``. Their
metadata is shared by the property panel and native IR serializer.

静态预设是 PNG，动图预设是带 8 bit alpha 的循环 WebP，按视频时间播放。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

BAND_PRESET_DIR = (
    Path(__file__).resolve().parents[2] / "assets" / "subtitle_render" / "band_presets"
)

PRESET_SCHEME = "preset:"


@dataclass(frozen=True)
class BandPreset:
    """One shipped preset: slicing geometry plus recommended padding."""

    preset_id: str
    label: str
    file_name: str
    cap_left_px: int
    cap_right_px: int
    pad_top_px: int
    pad_bottom_px: int
    pad_left_px: int
    pad_right_px: int
    tintable: bool = False
    default_tint: str = ""
    # 独立谱线层（白色，运行时按 line_band_line_color 上色）；空 = 没有分层。
    lines_file_name: str = ""
    default_line_color: str = ""
    # 独立谱号层（白色，运行时按 line_band_clef_color 上色）。
    clef_file_name: str = ""
    default_clef_color: str = ""
    # 静态变体（不带中段动态音符）：与主素材同尺寸、同端点；空 = 没有变体。
    static_file_name: str = ""
    # 动态变体（只有中段动态音符，没有两端静态音符）。
    dynamic_only_file_name: str = ""
    # 无音符底板（全透明，只保留独立谱线/谱号层）。
    no_notes_file_name: str = ""
    # 预设自带的上色强度（100 = 满强度）。
    default_tint_strength_pct: int = 100
    # 预设默认填充方式：花纹类用 cover（裁切），避免平铺让中段变密。
    default_fill_mode: str = "three_slice"
    default_opacity_pct: int = 50
    # 字脚、两端有固定装饰的素材以正文为准，避免出现注音时整体放大。
    include_ruby: bool = True
    # 端景之间是一幅连续画面时，按行宽伸缩中段，避免截断后拼接。
    default_mid_mode: str = ""

    @property
    def path(self) -> Path:
        return BAND_PRESET_DIR / self.file_name

    @property
    def lines_path(self) -> Optional[Path]:
        if not self.lines_file_name:
            return None
        return BAND_PRESET_DIR / self.lines_file_name

    @property
    def clef_path(self) -> Optional[Path]:
        if not self.clef_file_name:
            return None
        return BAND_PRESET_DIR / self.clef_file_name

    @property
    def static_path(self) -> Optional[Path]:
        if not self.static_file_name:
            return None
        return BAND_PRESET_DIR / self.static_file_name

    @property
    def dynamic_only_path(self) -> Optional[Path]:
        if not self.dynamic_only_file_name:
            return None
        return BAND_PRESET_DIR / self.dynamic_only_file_name

    @property
    def no_notes_path(self) -> Optional[Path]:
        if not self.no_notes_file_name:
            return None
        return BAND_PRESET_DIR / self.no_notes_file_name

    @property
    def has_note_variants(self) -> bool:
        """是否带「两端静态音符 / 中间动态音符」两个内容变体（五线谱）。"""
        return bool(
            self.static_file_name
            or self.dynamic_only_file_name
            or self.no_notes_file_name
        )

    @property
    def image_spec(self) -> str:
        """Value stored in ``Style.line_band_image`` for this preset."""
        return PRESET_SCHEME + self.preset_id


BAND_PRESETS: tuple[BandPreset, ...] = (
    BandPreset("staff_scroll", "五线谱 · 卷轴", "staff_scroll.webp",
               190, 160, 26, 26, 110, 120,
               lines_file_name="staff_scroll_lines.png",
               default_line_color="#FFFFFF",
               clef_file_name="staff_scroll_clef.png",
               default_clef_color="#5FD8E6",
               static_file_name="staff_scroll_static.png",
               dynamic_only_file_name="staff_scroll_dynamic_only.webp",
               no_notes_file_name="staff_scroll_no_notes.png",
               default_opacity_pct=100),
    BandPreset("stars", "星火点阵", "stars.webp",
               120, 120, 14, 14, 54, 54, default_fill_mode="cover",
               default_opacity_pct=100),
    BandPreset("diagonal", "斜纹", "diagonal.png",
               96, 96, 10, 10, 42, 42, tintable=True, default_tint="#3EC6E0",
               default_tint_strength_pct=50, default_fill_mode="cover"),
    BandPreset("bubbles", "水泡", "bubbles.webp",
               160, 160, 18, 18, 78, 78, default_fill_mode="cover",
               default_opacity_pct=100),
    BandPreset("plain_round", "纯色圆角条", "plain_round.png",
               64, 64, 50, 50, 50, 50, tintable=True, default_tint="#2B3A55"),
    BandPreset("water_echo", "水镜回声", "water_echo.webp",
               96, 96, 0, 54, 96, 96, default_fill_mode="stretch",
               default_opacity_pct=100, include_ruby=False),
    BandPreset("aurora", "极光薄纱", "aurora.webp",
               140, 140, 24, 36, 150, 150, default_fill_mode="stretch",
               default_opacity_pct=100),
    BandPreset("blossom", "花枝摇曳", "blossom.webp",
               174, 174, 14, 22, 149, 149, default_opacity_pct=100, include_ruby=False,
               default_mid_mode="stretch"),
    BandPreset("ink_hills", "远山入画", "ink_hills.webp",
               178, 178, 22, 24, 142, 142, default_opacity_pct=100, include_ruby=False,
               default_mid_mode="stretch"),
    BandPreset("last_train", "末班电车", "last_train.webp",
               108, 108, 14, 31, 112, 112, default_fill_mode="stretch",
               default_opacity_pct=100, include_ruby=False),
    BandPreset("light_sticks", "应援灯海", "light_sticks.webp",
               96, 96, 0, 46, 103, 103, default_fill_mode="stretch",
               default_opacity_pct=100, include_ruby=False),
    BandPreset("sun_dust", "逆光浮尘", "sun_dust.webp",
               108, 108, 26, 26, 115, 115, default_fill_mode="stretch",
               default_opacity_pct=100),
)

_BY_ID = {preset.preset_id: preset for preset in BAND_PRESETS}


def band_preset(preset_id: str) -> Optional[BandPreset]:
    return _BY_ID.get(str(preset_id))


def preset_id_for_image(image: str) -> Optional[str]:
    """Return the preset id when ``image`` uses the ``preset:`` scheme."""
    if image and image.startswith(PRESET_SCHEME):
        return image[len(PRESET_SCHEME):]
    return None


def resolve_band_image(image: str) -> Optional[Path]:
    """Resolve ``Style.line_band_image`` into an existing file path."""
    if not image:
        return None
    preset = band_preset(preset_id_for_image(image) or "")
    if preset is not None:
        return preset.path if preset.path.is_file() else None
    path = Path(image)
    return path if path.is_file() else None


def resolve_band_static_image(image: str) -> Optional[Path]:
    """静态变体路径（不带中段动态音符，如五线谱）；没有变体返回 ``None``。"""
    preset = band_preset(preset_id_for_image(image) or "")
    if preset is None:
        return None
    static_path = preset.static_path
    return static_path if static_path is not None and static_path.is_file() else None


def resolve_band_dynamic_only_image(image: str) -> Optional[Path]:
    """动态变体路径（只有中段动态音符，无两端静态音符）。"""
    preset = band_preset(preset_id_for_image(image) or "")
    if preset is None:
        return None
    path = preset.dynamic_only_path
    return path if path is not None and path.is_file() else None


def resolve_band_no_notes_image(image: str) -> Optional[Path]:
    """无音符底板路径（全透明，只剩谱线/谱号层）。"""
    preset = band_preset(preset_id_for_image(image) or "")
    if preset is None:
        return None
    path = preset.no_notes_path
    return path if path is not None and path.is_file() else None


def resolve_band_render_image(
    image: str,
    *,
    dynamic_notes_enabled: bool = True,
    static_notes_enabled: bool = True,
) -> Optional[Path]:
    """渲染用素材：按「两端静态音符 / 中间动态音符」两个开关选预设变体。"""
    preset = band_preset(preset_id_for_image(image) or "")
    if preset is None:
        return resolve_band_image(image)
    if not dynamic_notes_enabled and not static_notes_enabled:
        for candidate in (
            resolve_band_no_notes_image(image),
            resolve_band_static_image(image),
        ):
            if candidate is not None:
                return candidate
        return resolve_band_image(image)
    if not dynamic_notes_enabled:
        return resolve_band_static_image(image) or resolve_band_image(image)
    if not static_notes_enabled:
        return resolve_band_dynamic_only_image(image) or resolve_band_image(image)
    return resolve_band_image(image)


def resolve_band_lines_image(image: str) -> Optional[Path]:
    """Resolve the preset's independent line layer (empty for uploads)."""
    preset = band_preset(preset_id_for_image(image) or "")
    if preset is None:
        return None
    lines_path = preset.lines_path
    return lines_path if lines_path is not None and lines_path.is_file() else None


def resolve_band_clef_image(image: str) -> Optional[Path]:
    """Resolve the preset's independent clef layer (empty for uploads)."""
    preset = band_preset(preset_id_for_image(image) or "")
    if preset is None:
        return None
    clef_path = preset.clef_path
    return clef_path if clef_path is not None and clef_path.is_file() else None


def default_clef_color_for(image: str) -> str:
    """Default clef colour for presets with a clef layer."""
    preset = band_preset(preset_id_for_image(image) or "")
    return preset.default_clef_color if preset is not None else ""


def default_tint_for(image: str) -> str:
    """Default user colour for a tintable preset (empty otherwise)."""
    preset = band_preset(preset_id_for_image(image) or "")
    return preset.default_tint if preset is not None else ""


def default_line_color_for(image: str) -> str:
    """Default staff-line colour for presets with a line layer."""
    preset = band_preset(preset_id_for_image(image) or "")
    return preset.default_line_color if preset is not None else ""


__all__ = [
    "BAND_PRESETS",
    "BAND_PRESET_DIR",
    "BandPreset",
    "PRESET_SCHEME",
    "band_preset",
    "default_line_color_for",
    "default_tint_for",
    "preset_id_for_image",
    "resolve_band_image",
    "resolve_band_render_image",
    "resolve_band_static_image",
    "resolve_band_dynamic_only_image",
    "resolve_band_no_notes_image",
    "default_clef_color_for",
    "resolve_band_clef_image",
    "resolve_band_lines_image",
]
