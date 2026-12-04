"""Glow, shadow and decoration metrics derived purely from style values."""

from __future__ import annotations

from krok_helper.subtitle_render.domain.models import (
    DecorationKind,
    Style,
    normalize_glow_concentration_level,
)
from krok_helper.subtitle_render.engine.ruby import ruby_scale, scaled_px


def glow_concentration_level(style: Style, *, after: bool = True) -> int:
    """Return the glow concentration for one karaoke state.

    ``after=False`` reads the before-state override; ``None`` keeps the old
    shared value (and therefore the legacy appearance).  The editor's
    "同步" switch forces the before state onto the after value.
    """
    if after or style.decoration_before_sync:
        value = style.glow_concentration_level
    else:
        value = (
            style.glow_before_concentration_level
            if style.glow_before_concentration_level is not None
            else style.glow_concentration_level
        )
    return normalize_glow_concentration_level(value)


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
    return scaled_glow_radius(style, ruby_scale(style), after=after)


def ruby_glow_radius(style: Style, *, after: bool) -> int:
    if ruby_glow_concentration_level(style, after=after) < 0:
        return 0
    return _ruby_glow_width(style, after=after)


def ruby_glow_concentration_level(style: Style, *, after: bool = True) -> int:
    if after or style.decoration_before_sync:
        value = style.ruby_glow_concentration_level
    else:
        value = style.ruby_glow_before_concentration_level
        if value is None:
            value = style.ruby_glow_concentration_level
    if value is None:
        return glow_concentration_level(style, after=after)
    return normalize_glow_concentration_level(value)


def scaled_glow_radius(style: Style, scale: float, *, after: bool) -> int:
    return scaled_px(glow_radius(style, after=after), scale)
