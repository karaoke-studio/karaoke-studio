"""Deterministic visual extents shared by renderers and style previews."""

from __future__ import annotations

import math
from dataclasses import replace

from PyQt6.QtGui import QFontMetrics

from krok_helper.subtitle_render.domain.models import (
    DecorationKind,
    Style,
    TitleOverlay,
    normalize_glow_concentration_level,
)
from krok_helper.subtitle_render.engine.ruby import (
    ruby_font_size,
    ruby_scale,
    ruby_stroke2_width,
    ruby_stroke_width,
    scaled_px,
    scaled_signed_px,
)
from krok_helper.subtitle_render.engine.text import n3_char_box_descent
from krok_helper.subtitle_render.engine.fx.metrics import (  # noqa: F401 - moved to a backend-neutral module
    _ruby_glow_width,
    decoration_kind_for_state,
    glow_concentration_level,
    glow_radius,
    ruby_glow_concentration_level,
    ruby_glow_radius,
    scaled_glow_radius,
    shadow_offset_x,
    shadow_offset_y,
)


def main_stroke2_width(style: Style) -> int:
    return max(int(style.stroke2_width_px), 0) if style.stroke2_enabled else 0


def visual_stroke_extent(stroke_width: int, stroke2_width: int) -> int:
    return math.ceil((max(stroke_width, 0) + max(stroke2_width, 0)) / 2)


def visual_text_padding(style: Style) -> int:
    return visual_stroke_extent(style.stroke_width_px, main_stroke2_width(style))


def ruby_stroke_extent(style: Style) -> int:
    return visual_stroke_extent(
        ruby_stroke_width(style),
        ruby_stroke2_width(style),
    )


def ruby_vertical_extra(
    style: Style,
    ruby_metrics: QFontMetrics,
    *,
    font_size_px: int | None = None,
) -> int:
    """Return the height reserved above main text for ruby."""
    del ruby_metrics
    effective_size = (
        ruby_font_size(style)
        if font_size_px is None
        else max(int(font_size_px), 1)
    )
    return max(
        int(
            round(
                int(style.ruby_gap_px)
                + effective_size
                + max(ruby_stroke_width(style), 0)
            )
        ),
        0,
    )


def ruby_baseline_y(
    main_baseline_y: int,
    main_box_ascent: float,
    ruby_metrics: QFontMetrics,
    style: Style,
    *,
    font_size_px: int | None = None,
) -> int:
    """Resolve the N3 ruby baseline above the main text box."""
    main_top = main_baseline_y - main_box_ascent
    effective_size = (
        ruby_font_size(style)
        if font_size_px is None
        else max(int(font_size_px), 1)
    )
    return int(
        round(
            main_top
            - int(style.ruby_gap_px)
            - n3_char_box_descent(
                ruby_metrics,
                effective_size,
                ruby_stroke_width(style),
            )
        )
    )


def stroke_pen_width(stroke_width: int) -> int:
    return max(stroke_width, 0)


def stroke2_pen_width(stroke_width: int, stroke2_width: int) -> int:
    return max(stroke_width, 0) + max(stroke2_width, 0)


def glow_pen_width(stroke_width: int, stroke2_width: int, glow_radius: int) -> int:
    if glow_radius <= 0:
        return 0
    base_width = (
        stroke2_pen_width(stroke_width, stroke2_width)
        if stroke2_width > 0
        else stroke_pen_width(stroke_width)
    )
    return max(1, base_width + glow_radius)


def glow_extent(stroke_width: int, stroke2_width: int, glow_radius: int) -> int:
    if glow_radius <= 0:
        return 0
    return math.ceil(
        glow_pen_width(stroke_width, stroke2_width, glow_radius) / 2
        + glow_radius * 3
    )


def glow_blur_radii(radius: int, concentration_level: int) -> tuple[int, ...]:
    """N3 ``DrawOneLineDecorBlurMulti`` radii for low/medium/high density."""
    radius = max(int(radius), 0)
    level = normalize_glow_concentration_level(concentration_level)
    if radius == 0 or level < 0:
        return ()
    passes = level + 1
    return tuple(radius - (index * radius // passes) for index in range(passes))


def ruby_decoration_kind(style: Style, *, after: bool = True) -> DecorationKind:
    if after or style.decoration_before_sync:
        value = style.ruby_decoration_kind
    else:
        value = style.ruby_decoration_kind_before
        if value is None:
            value = style.ruby_decoration_kind
    if value not in {"none", "shadow", "glow", "both"}:
        value = decoration_kind_for_state(style, after=after)
    if value in {"glow", "both"}:
        concentration = ruby_glow_concentration_level(style, after=after)
        width = _ruby_glow_width(style, after=after)
        if concentration < 0 or width <= 0:
            return "shadow" if value == "both" else "none"
    return value  # type: ignore[return-value]


def ruby_shadow_dx(style: Style, *, after: bool = True) -> int:
    if ruby_decoration_kind(style, after=after) not in {"shadow", "both"}:
        return 0
    if after or style.decoration_before_sync:
        value = style.ruby_shadow_offset_x
    else:
        value = style.ruby_shadow_before_offset_x
        if value is None:
            value = style.ruby_shadow_offset_x
    if value is not None:
        return int(value)
    return scaled_signed_px(shadow_offset_x(style, after=after), ruby_scale(style))


def ruby_shadow_dy(style: Style, *, after: bool = True) -> int:
    if ruby_decoration_kind(style, after=after) not in {"shadow", "both"}:
        return 0
    if after or style.decoration_before_sync:
        value = style.ruby_shadow_offset_y
    else:
        value = style.ruby_shadow_before_offset_y
        if value is None:
            value = style.ruby_shadow_offset_y
    if value is not None:
        return int(value)
    return scaled_signed_px(shadow_offset_y(style, after=after), ruby_scale(style))


def ruby_paint_style(style: Style, *, after: bool = True) -> Style:
    decoration = ruby_decoration_kind(style, after=after)
    concentration = ruby_glow_concentration_level(style, after=after)
    if (
        decoration == style.decoration_kind
        and concentration == style.glow_concentration_level
    ):
        return style
    return replace(
        style,
        decoration_kind=decoration,
        glow_concentration_level=concentration,
    )


def style_for_state(style: Style, *, after: bool) -> Style:
    """Project a style onto one karaoke state's decoration parameters.

    Renderers consume a single ``Style`` per painted layer.  Projecting the
    before/after decoration slots (kind, concentration, shadow offsets and the
    effective ruby overrides) onto the legacy shared fields keeps every
    existing paint primitive unchanged while making all four colour cards
    truly independent.
    """
    from krok_helper.subtitle_render.engine.layout.layout_context import _LAYOUT_PASS
    cache = getattr(_LAYOUT_PASS, "state_styles", None)
    key = (id(style), bool(after))
    if cache is not None and key in cache:
        return cache[key][1]
    kind = decoration_kind_for_state(style, after=after)
    concentration = glow_concentration_level(style, after=after)
    shadow_x = shadow_offset_x(style, after=after)
    shadow_y = shadow_offset_y(style, after=after)
    ruby_kind = ruby_decoration_kind(style, after=after)
    ruby_concentration = ruby_glow_concentration_level(style, after=after)
    ruby_shadow_x = ruby_shadow_dx(style, after=after)
    ruby_shadow_y = ruby_shadow_dy(style, after=after)
    changes: dict[str, object] = {}
    if style.decoration_kind != kind:
        changes["decoration_kind"] = kind
    if style.decoration_kind_before != kind:
        changes["decoration_kind_before"] = kind
    if style.glow_concentration_level != concentration:
        changes["glow_concentration_level"] = concentration
    if style.glow_before_concentration_level != concentration:
        changes["glow_before_concentration_level"] = concentration
    if style.shadow_offset_x != shadow_x:
        changes["shadow_offset_x"] = shadow_x
    if style.shadow_offset_y != shadow_y:
        changes["shadow_offset_y"] = shadow_y
    if style.shadow_before_offset_x != shadow_x:
        changes["shadow_before_offset_x"] = shadow_x
    if style.shadow_before_offset_y != shadow_y:
        changes["shadow_before_offset_y"] = shadow_y
    if style.ruby_decoration_kind != ruby_kind:
        changes["ruby_decoration_kind"] = ruby_kind
    if style.ruby_decoration_kind_before != ruby_kind:
        changes["ruby_decoration_kind_before"] = ruby_kind
    if style.ruby_glow_concentration_level != ruby_concentration:
        changes["ruby_glow_concentration_level"] = ruby_concentration
    if style.ruby_glow_before_concentration_level != ruby_concentration:
        changes["ruby_glow_before_concentration_level"] = ruby_concentration
    if style.ruby_shadow_offset_x != ruby_shadow_x:
        changes["ruby_shadow_offset_x"] = ruby_shadow_x
    if style.ruby_shadow_offset_y != ruby_shadow_y:
        changes["ruby_shadow_offset_y"] = ruby_shadow_y
    if style.ruby_shadow_before_offset_x != ruby_shadow_x:
        changes["ruby_shadow_before_offset_x"] = ruby_shadow_x
    if style.ruby_shadow_before_offset_y != ruby_shadow_y:
        changes["ruby_shadow_before_offset_y"] = ruby_shadow_y
    result = replace(style, **changes) if changes else style
    if cache is not None:
        # Retain the input as well: projected temporary styles may otherwise
        # be collected and have their identities reused within the same frame.
        cache[key] = (style, result)
    return result


def text_visual_padding(style: Style, *, after: bool) -> int:
    stroke2_width = main_stroke2_width(style)
    pad = visual_stroke_extent(style.stroke_width_px, stroke2_width)
    if decoration_kind_for_state(style, after=after) in {"glow", "both"}:
        pad = max(
            pad,
            glow_extent(
                style.stroke_width_px,
                stroke2_width,
                glow_radius(style, after=after),
            ),
        )
    if decoration_kind_for_state(style, after=after) in {"shadow", "both"}:
        pad += abs(shadow_offset_y(style, after=after)) + max(style.shadow_blur_px, 0) + max(style.shadow_spread_px, 0)
    return max(pad, 2)


def ruby_visual_padding(style: Style, *, after: bool) -> int:
    stroke_width = ruby_stroke_width(style)
    stroke2_width = ruby_stroke2_width(style)
    pad = visual_stroke_extent(stroke_width, stroke2_width)
    if ruby_decoration_kind(style, after=after) in {"glow", "both"}:
        pad = max(
            pad,
            glow_extent(
                stroke_width,
                stroke2_width,
                ruby_glow_radius(style, after=after),
            ),
        )
    if ruby_decoration_kind(style, after=after) in {"shadow", "both"}:
        blur = style.ruby_shadow_blur_px
        spread = style.ruby_shadow_spread_px
        pad += (abs(ruby_shadow_dy(style, after=after))
                + max(int(blur) if blur is not None else scaled_px(style.shadow_blur_px, ruby_scale(style)), 0)
                + max(int(spread) if spread is not None else scaled_px(style.shadow_spread_px, ruby_scale(style)), 0))
    return max(pad, 2)


def title_visual_padding(title: TitleOverlay) -> int:
    pad = visual_stroke_extent(title.stroke_width_px, title.stroke2_width_px)
    if title.decoration_kind in {"glow", "both"}:
        pad = max(
            pad,
            glow_extent(
                title.stroke_width_px,
                title.stroke2_width_px,
                max(int(title.glow_radius_px), 0),
            ),
        )
    if title.decoration_kind in {"shadow", "both"}:
        pad += (
            abs(title.shadow_offset_y)
            + max(int(title.shadow_blur_px), 0)
            + max(int(title.shadow_spread_px), 0)
        )
    return max(pad, 2)


