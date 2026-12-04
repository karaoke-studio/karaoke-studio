"""Scanline colour and image-geometry rules shared by every renderer."""

from __future__ import annotations

from typing import Optional

from krok_helper.subtitle_render.domain.models import SCANLINE_GLOBAL_ROLE_KEY, Style
from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.engine.fx.metrics import (
    decoration_kind_for_state,
    glow_concentration_level,
    shadow_offset_x,
    shadow_offset_y,
)
from krok_helper.subtitle_render.engine.style.style_semantics import effective_karaoke_colors


def scanline_role_fill(style: Style) -> PaintFill | None:
    """Resolve the ``role``-mode fill: the named source's after-state text fill.

    Only the text fill is taken from the source; the whole glyph stack (stroke
    and second stroke included) is repainted with this one fill, matching the
    solid-colour mode's uniform-state structure. ``__global__`` resolves to
    the main style's own after-state text fill; other names must match a
    ``custom_style_schemes`` entry. Returns ``None`` unless the mode is active
    and the name resolves; callers fall back to the solid ``color``-mode
    paint in that case.
    """

    if style.scanline_mode != "role":
        return None
    name = str(style.scanline_role_name or "").strip()
    if not name:
        return None
    if name == SCANLINE_GLOBAL_ROLE_KEY:
        return effective_karaoke_colors(style).after.text
    scheme = style.custom_style_schemes.get(name)
    if scheme is None:
        return None
    return effective_karaoke_colors(scheme).after.text


# ---------------------------------------------------------------------------
# 取色：按扫字线颜色模式解析「配色态 + 几何来源样式」，再在锚点采样实色。
def _scanline_role_source(style: Style) -> Optional[Style]:
    """复用配色方案模式的来源样式（与 ``scanline_role_fill`` 同一解析口径）。"""

    name = str(style.scanline_role_name or "").strip()
    if not name:
        return None
    if name == SCANLINE_GLOBAL_ROLE_KEY:
        return style
    scheme = style.custom_style_schemes.get(name)
    if scheme is None:
        return None
    return scheme


# role 模式几何槽位：方案 None = 继承全局（与角色外观其余字段的语义
# 一致；方案里未写的槽位不回落成 0）。GPU IR 的物化值用同一张表。
_ROLE_GEOMETRY_FIELDS: tuple[str, ...] = (
    "stroke_width_px",
    "stroke2_enabled",
    "stroke2_width_px",
    "decoration_kind",
    "glow_radius_px",
    "glow_before_radius_px",
    "glow_after_radius_px",
    "glow_concentration_level",
    "glow_before_concentration_level",
    "shadow_offset_x",
    "shadow_offset_y",
    "font_size_px",
)


def _scanline_role_geometry_style(style: Style, source) -> Style:
    """把方案的非空几何槽位叠加到主样式上（None = 继承主样式）。

    ``source`` 为 None 或主样式本身时原样返回主样式。装饰/发光只消费
    after 态，before 槽位仅为保持字段完整。
    """

    if source is None or source is style:
        return style
    from dataclasses import replace as _replace

    merged = style
    for field_name in _ROLE_GEOMETRY_FIELDS:
        value = getattr(source, field_name, None)
        if value is not None:
            merged = _replace(merged, **{field_name: value})
    return merged


def scanline_image_role_geometry(style: Style) -> dict[str, float | str] | None:
    """物化 role 模式的装饰几何（GPU IR 下发用；CPU 渲染不经过这里）。

    返回 dict（键与 ``_scanline_role_source`` 解析出的来源几何一致：方案
    None 槽位继承全局）；``scanline_mode != "role"`` 或悬空引用返回 None
    （native 端沿用行样式几何）。
    """

    if str(getattr(style, "scanline_mode", "")) != "role":
        return None
    source = _scanline_role_source(style)
    if source is None:
        return None
    merged = _scanline_role_geometry_style(style, source)
    kind = decoration_kind_for_state(merged, after=True)
    glow_radius = 0
    if kind == "glow":
        concentration = glow_concentration_level(merged, after=True)
        if concentration >= 0:
            glow_radius = int(merged.glow_after_radius_px or 0)
    return {
        "stroke_width_px": float(merged.stroke_width_px or 0),
        "stroke2_width_px": float(
            (merged.stroke2_width_px or 0)
            if getattr(merged, "stroke2_enabled", False)
            else 0
        ),
        "font_size_px": float(merged.font_size_px or 0),
        "glow_radius_px": float(glow_radius),
        "shadow_offset_x_px": float(
            shadow_offset_x(merged, after=True) if kind == "shadow" else 0
        ),
        "shadow_offset_y_px": float(
            shadow_offset_y(merged, after=True) if kind == "shadow" else 0
        ),
        "decoration_kind": kind,
    }
