"""出厂「全局默认」外观，以及老用户从旧出厂外观过渡过来的一次性迁移。

``Style()`` 的字段默认值同时是旧工程缺字段时的读取基线和 N3 导入的底稿，
改动它会让已保存的工程变样。出厂外观因此单独放在这里，只用于新安装、
恢复默认偏好，以及从未改过全局默认的老用户。
"""

from __future__ import annotations

import colorsys
from copy import deepcopy
from dataclasses import replace
from functools import lru_cache
from typing import Any, Optional

from krok_helper.subtitle_render.domain.gradient_path import (
    anchor_route,
    color_hex,
    replace_path_stops,
    rgba,
)
from krok_helper.subtitle_render.domain.models import (
    STYLE_APPEARANCE_FIELDS,
    Style,
    rescale_font_sizes,
)
from krok_helper.subtitle_render.domain.paint import (
    KaraokeColors,
    KaraokeColorState,
    PaintFill,
)
from krok_helper.subtitle_render.n3.font_catalog import n3_default_font_families


FACTORY_APPEARANCE_KEY = "factory_appearance_version"
FACTORY_APPEARANCE_VERSION = 1
"""设置里记录的出厂外观版本；与默认样式一起落盘，保证迁移只做一次。"""

FACTORY_FONT_FAMILY = "UD デジタル 教科書体 NK-B"
_FACTORY_FONT_CANDIDATES = (
    FACTORY_FONT_FAMILY,
    "Noto Sans JP",
    # Windows
    "Yu Gothic",
    "Meiryo",
    "BIZ UDGothic",
    "MS Gothic",
    # macOS
    "Hiragino Sans",
    "Hiragino Kaku Gothic ProN",
    # Linux
    "Noto Sans CJK JP",
    "Source Han Sans JP",
    "IPAexGothic",
)
"""缺少 UD 教科书体时依次尝试的黑体，避免落到通用兜底的明朝体或宋体。"""

_SUNG_TEXT = ("#FF7A99", "#FF4873", "#F02E63")
_SUNG_OUTLINE = "#A81543"
_UNSUNG_TEXT = ("#FFFFFF", "#A3BEFF")
_UNSUNG_OUTLINE = "#24398C"
_SUNG_SHADOW = "#73101830"
_UNSUNG_SHADOW = "#4D101830"
_TRANSPARENT = "#00000000"

_ROLE_COLORS = (
    "#00A6FF",
    "#FFCC00",
    "#22C55E",
    "#A855F7",
    "#F97316",
    "#14B8A6",
    "#EC4899",
)
"""自动新建角色依次使用的颜色；不含粉红，它是默认样式走字后的颜色。"""

_LEGACY_FONT_FAMILIES = ("UD デジタル 教科書体 N-B", "UD Digi Kyokasho N-B")
_LEGACY_SHADOW_OFFSETS = (5, 10)  # 4.3.2 起由 10 改为 5。


def _solid(color: str) -> PaintFill:
    return PaintFill(color=color, start_color=color, end_color=color)


def _path_gradient(*colors: str) -> PaintFill:
    """与「勾勒渐变」对话框写出的数据相同，用户可以接着编辑。"""
    route = anchor_route(list(colors))
    route.waypoint_ids = list(range(1, len(colors) - 1))
    return PaintFill(
        mode="gradient_vertical",
        color=colors[len(colors) // 2],
        start_color=colors[0],
        end_color=colors[-1],
        gradient_stops=replace_path_stops([(0, colors[0]), (100, colors[-1])], route),
        gradient_path=route,
    )


def _shade(color: str, lightness: float, saturation_scale: float = 1.0) -> str:
    red, green, blue, _alpha = rgba(color)
    hue, _old, saturation = colorsys.rgb_to_hls(red / 255, green / 255, blue / 255)
    channels = colorsys.hls_to_rgb(
        hue, min(max(lightness, 0.0), 1.0), saturation * saturation_scale
    )
    return color_hex((*(round(channel * 255) for channel in channels), 255))


def _contrast_with_white(color: str) -> float:
    def linear(channel: int) -> float:
        value = channel / 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue, _alpha = rgba(color)
    return 1.05 / (0.2126 * linear(red) + 0.7152 * linear(green) + 0.0722 * linear(blue) + 0.05)


def _role_outline(color: str) -> str:
    """角色走字前的描边：尽量鲜亮的角色色，浅色（黄、青等）压深到能托住白字。"""
    lightness = 0.52
    outline = _shade(color, lightness, 0.8)
    while lightness > 0.1 and _contrast_with_white(outline) < 3.4:
        lightness -= 0.005
        outline = _shade(color, lightness, 0.8)
    return outline


def _state(text: PaintFill, stroke: str, stroke2: str, shadow: str) -> KaraokeColorState:
    return KaraokeColorState(
        text=text,
        stroke=_solid(stroke),
        stroke2=_solid(stroke2),
        shadow=_solid(shadow),
        glow=_solid(shadow),
    )


@lru_cache(maxsize=1)
def _factory_colors() -> KaraokeColors:
    """深蓝描边浅蓝字唱成粉红；走字前外层描边透明，避免两层叠成粗黑边。"""
    return KaraokeColors(
        before=_state(
            _path_gradient(*_UNSUNG_TEXT), _UNSUNG_OUTLINE, _TRANSPARENT, _UNSUNG_SHADOW
        ),
        after=_state(_path_gradient(*_SUNG_TEXT), "#FFFFFF", _SUNG_OUTLINE, _SUNG_SHADOW),
    )


@lru_cache(maxsize=len(_ROLE_COLORS))
def _role_colors(color: str) -> KaraokeColors:
    """多角色配色：唱之前就要能认出是谁，所以走字前的描边也用角色色。"""
    red, green, blue, _alpha = rgba(color)
    lightness = colorsys.rgb_to_hls(red / 255, green / 255, blue / 255)[1]
    return KaraokeColors(
        before=_state(
            _path_gradient("#FFFFFF", _shade(color, 0.89)),
            _role_outline(color), _TRANSPARENT, _UNSUNG_SHADOW,
        ),
        after=_state(
            _path_gradient(
                _shade(color, lightness + 0.10), color, _shade(color, lightness - 0.08)
            ),
            "#FFFFFF", _shade(color, lightness * 0.58), _SUNG_SHADOW,
        ),
    )


def factory_font_family(catalog: Any = None) -> str:
    """按本机已装字体选出厂字体；都没有时保留首选名，交给通用兜底处理。"""
    if catalog is not None:
        for candidate in _FACTORY_FONT_CANDIDATES:
            installed = catalog.canonicalize(candidate)
            if installed is not None:
                return installed
    return FACTORY_FONT_FAMILY


def with_factory_appearance(style: Style, catalog: Any = None) -> Style:
    """只替换外观字段；布局、时间、动画和标题方案保持原样。"""
    colors = deepcopy(_factory_colors())
    reference = replace(
        Style(),
        font_family=factory_font_family(catalog),
        font_weight=700,
        base_color=colors.before.text.start_color,
        fill_color=_SUNG_TEXT[1],
        fill_gradient_start_color=_SUNG_TEXT[0],
        fill_gradient_end_color=_SUNG_TEXT[-1],
        stroke_color=colors.before.stroke.color,
        shadow_color=_SUNG_SHADOW,
        stroke_width_px=12,
        stroke2_enabled=True,
        stroke2_width_px=4,
        shadow_offset_x=3,
        shadow_offset_y=4,
        shadow_blur_px=6,
        # 注音按主文字比例：字号由百分比决定，两层描边留空即跟着主文字缩放，
        # 与面板上勾选「按主文字比例」写出的数据一致。
        ruby_font_size_px=42,
        ruby_font_size_pct=42,
        ruby_stroke_width_px=None,
        ruby_stroke2_width_px=None,
        ruby_color=_SUNG_TEXT[1],
        karaoke_colors=colors,
    )
    scaled = rescale_font_sizes(reference, style.font_reference_height)
    return replace(
        style,
        **{name: getattr(scaled, name) for name in STYLE_APPEARANCE_FIELDS},
    )


def factory_style(catalog: Any = None) -> Style:
    """全新安装时的应用默认样式。"""
    return with_factory_appearance(Style(), catalog)


def _legacy_font_families(catalog: Any) -> set[str]:
    names = set(_LEGACY_FONT_FAMILIES)
    if catalog is None:
        return names
    installed = {catalog.canonicalize(name) for name in _LEGACY_FONT_FAMILIES} - {None}
    if installed or not catalog.authoritative:  # 非 Windows 的旧版从不改写字体名。
        return names | installed
    # 没装教科书体的电脑，旧版启动时会把默认字体换成通用兜底字体并存盘；
    # 装了的电脑上出现这些字体，则是用户自己选的。
    return names | n3_default_font_families(catalog)


def is_untouched_legacy_default(style: Style, catalog: Any = None) -> bool:
    """外观是否仍与某个历史版本的出厂默认完全相同。"""
    if style.font_family not in _legacy_font_families(catalog):
        return False
    if style.ruby_stroke2_enabled not in (True, None):  # 4.2.6.8–4.2.7.1 出厂为空。
        return False
    if str(style.fill_gradient_angle_deg) not in ("0", "0.0"):  # 设置文件里存的是字符串。
        return False
    ignored = {"font_family", "ruby_stroke2_enabled", "fill_gradient_angle_deg"}
    for offset in _LEGACY_SHADOW_OFFSETS:
        legacy = rescale_font_sizes(
            replace(Style(), shadow_offset_x=offset, shadow_offset_y=offset),
            style.font_reference_height,
        )
        if all(
            getattr(style, name) == getattr(legacy, name)
            for name in STYLE_APPEARANCE_FIELDS
            if name not in ignored
        ):
            return True
    return False


def adopt_factory_appearance(
    style: Style, settings: dict, catalog: Any = None
) -> tuple[Style, bool]:
    """给新安装和沿用旧出厂外观的用户换上新外观，返回样式与是否需要落盘。

    改过任意一项外观的用户保持原样。标记随默认样式一起保存，之后再手动
    调回旧外观也不会被重新替换。
    """
    version = settings.get(FACTORY_APPEARANCE_KEY)
    pending = not (isinstance(version, int) and version >= FACTORY_APPEARANCE_VERSION)
    fresh = not isinstance(settings.get("style"), dict)
    if fresh or (pending and is_untouched_legacy_default(style, catalog)):
        style = with_factory_appearance(style, catalog)
    return style, pending


def _same_paint(left: PaintFill, right: PaintFill) -> bool:
    def key(fill: PaintFill) -> tuple:
        # 纯色读回时会补上用不到的色标，只比较实际生效的部分。
        stops = () if fill.mode == "solid" else fill.gradient_stops
        return (
            fill.mode,
            fill.color.upper(),
            tuple((round(float(pos), 3), color.upper()) for pos, color in stops),
        )

    return key(left) == key(right)


def auto_role_colors(
    colors: Optional[KaraokeColors], index: int, *, only_role: bool
) -> Optional[KaraokeColors]:
    """自动新建角色的配色；基底的已唱颜色被用户改过时返回 ``None``。

    全曲只有一个角色时不需要区分，沿用出厂默认；否则换成第 ``index`` 个
    角色色。基底可能是另一个自动角色，所以两种来源都算没改过；用户单独
    改过的描边、阴影等保持不变。
    """
    known = [_factory_colors(), *(_role_colors(color) for color in _ROLE_COLORS)]
    if colors is None or not any(_same_paint(colors.after.text, item.after.text) for item in known):
        return None
    target = (
        _factory_colors() if only_role
        else _role_colors(_ROLE_COLORS[index % len(_ROLE_COLORS)])
    )
    result = deepcopy(colors)
    for side in ("before", "after"):
        for name in ("text", "stroke", "stroke2", "shadow", "glow"):
            current = getattr(getattr(colors, side), name)
            if current is not None and any(
                _same_paint(current, getattr(getattr(item, side), name)) for item in known
            ):
                setattr(
                    getattr(result, side), name,
                    deepcopy(getattr(getattr(target, side), name)),
                )
    return result
