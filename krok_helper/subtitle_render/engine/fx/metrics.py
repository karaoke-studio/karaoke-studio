"""Glow, shadow and decoration metrics derived purely from style values."""

from __future__ import annotations

from krok_helper.subtitle_render.domain.models import (
    DecorationKind,
    Style,
    glow_level_for_phase,
)
from krok_helper.subtitle_render.engine.ruby import ruby_scale, scaled_px


def glow_concentration_level(style: Style, *, after: bool = True) -> int:
    return glow_level_for_phase(style, after=after)


def shadow_offset_x(style: Style, *, after: bool) -> int:
    if after or style.decoration_before_sync:
        return int(style.shadow_offset_x)
    value = (
        style.shadow_before_offset_x
        if style.shadow_before_offset_x is not None
        else style.shadow_offset_x
    )
    return int(value)


def shadow_offset_y(style: Style, *, after: bool) -> int:
    if after or style.decoration_before_sync:
        return int(style.shadow_offset_y)
    value = (
        style.shadow_before_offset_y
        if style.shadow_before_offset_y is not None
        else style.shadow_offset_y
    )
    return int(value)


def decoration_kind_for_state(style: Style, *, after: bool) -> DecorationKind:
    """Resolve the effective decoration kind for one karaoke state.

    A glow whose width or concentration resolves to zero is treated as
    ``none``: the old renderers still painted a 1 px halo for width 0, which
    users saw as an unwanted decoration instead of "no decoration".
    """
    if after:
        kind = style.decoration_kind
    elif style.decoration_before_sync:
        kind = style.decoration_kind
    else:
        kind = style.decoration_kind_before or style.decoration_kind
    if kind not in {"none", "shadow", "glow", "both"}:
        return "none"
    if kind in {"glow", "both"}:
        concentration = glow_concentration_level(style, after=after)
        width = (
            style.glow_after_radius_px
            if after
            else style.glow_before_radius_px
        )
        if concentration < 0 or max(int(width), 0) <= 0:
            return "shadow" if kind == "both" else "none"
    return kind


def glow_radius(style: Style, *, after: bool) -> int:
    if glow_concentration_level(style, after=after) < 0:
        return 0
    value = style.glow_after_radius_px if after else style.glow_before_radius_px
    return max(int(value), 0)


def _ruby_glow_width(style: Style, *, after: bool) -> int:
    value = (
        style.ruby_glow_after_radius_px
        if after
        else style.ruby_glow_before_radius_px
    )
    if value is None and style.ruby_glow_radius_px is not None:
        value = style.ruby_glow_radius_px
    if value is None and not after and style.ruby_glow_after_radius_px is not None:
        # 旧工程只存走字后侧或只在新版单侧设值时，未设的一侧继续沿用
        # 共享半径语义，而不是突然回退到主文字半径。
        value = style.ruby_glow_after_radius_px
    if value is not None:
        return max(int(value), 0)
    # An explicit ruby concentration can keep its glow when the main level is off.
    radius = style.glow_after_radius_px if after else style.glow_before_radius_px
    return scaled_px(max(0, int(radius)), ruby_scale(style))


def ruby_glow_radius(style: Style, *, after: bool) -> int:
    if ruby_glow_concentration_level(style, after=after) < 0:
        return 0
    return _ruby_glow_width(style, after=after)


def ruby_glow_concentration_level(style: Style, *, after: bool = True) -> int:
    return glow_level_for_phase(style, after=after, ruby=True)


def scaled_glow_radius(style: Style, scale: float, *, after: bool) -> int:
    return scaled_px(glow_radius(style, after=after), scale)
