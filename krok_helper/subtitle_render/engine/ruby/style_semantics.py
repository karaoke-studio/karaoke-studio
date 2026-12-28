"""Pure ruby font-slot, outline and role inheritance; no font discovery."""
from dataclasses import replace
from krok_helper.subtitle_render.domain.models import (
    STROKE2_SWITCH_SLOTS, STROKE_GEOMETRY_SLOTS, Style, before_stroke_style,
    effective_ruby_font_size_px, effective_ruby_latin_font_size_px,
)
from krok_helper.subtitle_render.domain.timing import TimingLine
from krok_helper.subtitle_render.engine.layout.layout_context import cache_style_variant
from krok_helper.subtitle_render.engine.text.font_slots import is_n3_latin_text
from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role_in_layout


def font_style_for_ruby_cell(style: Style, text: str) -> tuple[Style, float]:
    """Mirror the GPU ruby slots, including their distinct Latin inheritance.

    Follow-main ruby inherits the main Japanese weight, even for Latin units.
    An unset independent ruby Latin family prefers main Latin before ruby main.
    """
    return _ruby_font_slot(style, is_n3_latin_text(text))


@cache_style_variant
def _ruby_font_slot(style: Style, latin: bool) -> tuple[Style, float]:
    follow = ruby_uses_main_font(style)
    family = style.font_family if follow else style.ruby_font_family or style.font_family
    weight = (style.ruby_font_weight if not follow and style.ruby_font_weight is not None
              and int(style.ruby_font_weight) > 0 else style.font_weight)
    size, italic, stretch = ruby_font_size(style), ruby_italic_value(style), 1.0
    if latin:
        family = (style.font_family_latin or style.font_family) if follow else (
            style.ruby_font_family_latin or style.font_family_latin
            or style.ruby_font_family or style.font_family)
        if not follow and style.ruby_latin_font_weight is not None and int(style.ruby_latin_font_weight) > 0:
            weight = style.ruby_latin_font_weight
        latin_size = effective_ruby_latin_font_size_px(style)
        if latin_size is not None:
            size = latin_size
        italic = ruby_latin_italic_value(style)
        value = (style.ruby_latin_font_stretch_pct if style.ruby_latin_font_stretch_pct is not None
                 else style.latin_font_stretch_pct)
        stretch = max(50, min(200, int(value))) / 100
    return replace(style, font_family=family, font_size_px=max(size, 1),
                   font_weight=int(weight), italic=italic), stretch


def ruby_uses_main_font(style: Style) -> bool:
    """Return whether an untouched ruby font slot still follows main text."""
    return bool(style.ruby_font_follow_main) and all(
        value is None
        for value in (
            style.ruby_font_family,
            style.ruby_font_family_latin,
            style.ruby_font_weight,
            style.ruby_latin_font_size_px,
            style.ruby_latin_font_weight,
        )
    ) and int(style.ruby_font_size_px) == 45 and not int(style.ruby_font_size_pct or 0) \
        and not int(style.ruby_latin_font_size_pct or 0)


def ruby_font_size(style: Style) -> int:
    return effective_ruby_font_size_px(style)


def ruby_italic_value(style: Style) -> bool:
    """注音·日文槽斜体的生效值：``None`` = 跟随主文字（与描边 2 同链）。"""
    value = style.ruby_italic
    return bool(style.italic if value is None else value)


def ruby_latin_italic_value(style: Style) -> bool:
    """注音·英数槽斜体的生效值：``None`` = 跟随注音·日文槽的生效值。"""
    value = style.ruby_latin_italic
    return bool(ruby_italic_value(style) if value is None else value)


def ruby_scale(style: Style) -> float:
    return ruby_font_size(style) / max(style.font_size_px, 1)


def scaled_px(value: int, scale: float) -> int:
    if value <= 0:
        return 0
    return max(1, int(round(value * scale)))


def scaled_signed_px(value: int, scale: float) -> int:
    if value == 0:
        return 0
    sign = 1 if value > 0 else -1
    return sign * max(1, int(round(abs(value) * scale)))


def stroke_blur(style: Style, layer: str, *, ruby: bool = False) -> int:
    """Unspecified ruby softening scales with its font like shadow blur."""
    width = getattr(style, f"{layer}_blur_px")
    if not ruby:
        return width
    override = getattr(style, f"ruby_{layer}_blur_px")
    return scaled_px(width, ruby_scale(style)) if override is None else override


def ruby_stroke_width(style: Style) -> int:
    if style.ruby_stroke_width_px is not None:
        return max(int(style.ruby_stroke_width_px), 0)
    return scaled_px(style.stroke_width_px, ruby_scale(style))


def ruby_stroke2_enabled(style: Style, *, latin: bool = False) -> bool:
    if style.ruby_colors_follow_main:
        if latin and style.latin_stroke2_enabled is not None:
            return style.latin_stroke2_enabled
        return style.stroke2_enabled
    if latin and style.ruby_latin_stroke2_enabled is not None:
        return style.ruby_latin_stroke2_enabled
    return style.stroke2_enabled if style.ruby_stroke2_enabled is None else style.ruby_stroke2_enabled


def linked_outline_switches(style: Style) -> dict[str, bool]:
    """Freeze the visible switches when a reading stops sharing body paints."""
    if not style.ruby_colors_follow_main:
        return {}
    switches = {
        "ruby_stroke2_enabled": ruby_stroke2_enabled(style),
        "ruby_latin_stroke2_enabled": ruby_stroke2_enabled(style, latin=True),
    }
    if style.stroke2_before_enabled is not None:
        before = before_stroke_style(style)
        switches["ruby_stroke2_before_enabled"] = ruby_stroke2_enabled(before)
        switches["ruby_latin_stroke2_before_enabled"] = ruby_stroke2_enabled(before, latin=True)
    return switches


def ruby_stroke2_width_value(style: Style) -> int:
    """Return the inherited second-outline width before applying its switch."""
    if style.ruby_stroke2_width_px is not None:
        return max(int(style.ruby_stroke2_width_px), 0)
    return scaled_px(style.stroke2_width_px, ruby_scale(style))


def ruby_stroke2_width(style: Style) -> int:
    return ruby_stroke2_width_value(style) if ruby_stroke2_enabled(style) else 0


def ruby_latin_inherited_widths(style: Style) -> tuple[int, int]:
    if not style.ruby_latin_font_size_pct:
        return ruby_stroke_width(style), ruby_stroke2_width_value(style)
    scale = effective_ruby_latin_font_size_px(style) / max(style.font_size_px, 1)
    return (
        scaled_px(style.latin_stroke_width_px or style.stroke_width_px, scale),
        scaled_px(style.latin_stroke2_width_px or style.stroke2_width_px, scale),
    )


def _stroke_values(style: Style) -> dict[str, int | bool]:
    """Resolve switches separately so an enabled child can inherit a disabled parent's width."""
    latin = ruby_latin_inherited_widths(style)
    return {
        "stroke2_enabled": style.stroke2_enabled,
        "latin_stroke2_enabled": (style.stroke2_enabled if style.latin_stroke2_enabled is None
                                  else style.latin_stroke2_enabled),
        "ruby_stroke2_enabled": ruby_stroke2_enabled(style),
        "ruby_latin_stroke2_enabled": ruby_stroke2_enabled(style, latin=True),
        "stroke_width_px": style.stroke_width_px,
        "stroke2_width_px": style.stroke2_width_px,
        "latin_stroke_width_px": style.latin_stroke_width_px or style.stroke_width_px,
        "latin_stroke2_width_px": style.latin_stroke2_width_px or style.stroke2_width_px,
        "ruby_stroke_width_px": ruby_stroke_width(style),
        "ruby_stroke2_width_px": ruby_stroke2_width_value(style),
        "ruby_latin_stroke_width_px": style.ruby_latin_stroke_width_px or latin[0],
        "ruby_latin_stroke2_width_px": style.ruby_latin_stroke2_width_px or latin[1],
    }


def phase_stroke_values(style: Style) -> tuple[dict[str, int | bool], dict[str, int | bool]]:
    unsung = before_stroke_style(style)
    after = _stroke_values(style)
    before = after if unsung is style else _stroke_values(unsung)
    return before, after


def stroke_width_envelope(style: Style, *, inherited_from=None) -> dict[str, int | bool | None]:
    """Reserve the largest widths and include each layer enabled in either phase."""
    before, after = phase_stroke_values(style)
    values = {}
    for slots in STROKE_GEOMETRY_SLOTS.values():
        for name, unsung in slots.items():
            # Following both phases also follows the parent's maximum. Keep
            # that link unless an inherited global override would take over.
            follow = getattr(style, name) is None and getattr(style, unsung) is None
            if follow and (inherited_from is None or inherited_from[name] is None):
                values[name] = None
            else:
                values[name] = max(before[name], after[name])
    # Hidden widths stay editable, but must not pad the visible phase.
    # An independent lower reading can still use a hidden parent's width.
    separate_lower = style.lower_ruby_enabled and not style.lower_ruby_follow_upper and style.lower_ruby_style
    if style.stroke2_before_enabled is not None and style.stroke2_before_width_px is not None and not separate_lower:
        for switch in STROKE2_SWITCH_SLOTS:
            width = switch.removesuffix("enabled") + "width_px"
            values[width] = max(before[width] if before[switch] else 0, after[width] if after[switch] else 0)
    return values


def ruby_script_stroke_style(style: Style, reading: str) -> Style:
    """Materialize the reading script's outlines into common ruby fields."""
    if not is_n3_latin_text(reading):
        return style
    width, width2 = ruby_latin_inherited_widths(style)
    enabled = ruby_stroke2_enabled(style, latin=True)
    if (style.ruby_latin_stroke_width_px or 0) > 0:
        width = style.ruby_latin_stroke_width_px
    if (style.ruby_latin_stroke2_width_px or 0) > 0:
        width2 = style.ruby_latin_stroke2_width_px
    return replace(
        style,
        ruby_stroke_width_px=width,
        stroke2_enabled=enabled if style.ruby_colors_follow_main else style.stroke2_enabled,
        ruby_stroke2_enabled=enabled,
        ruby_stroke2_width_px=width2 if enabled else 0,
    )


def ruby_style_for_target_indices(
    style: Style,
    line: TimingLine,
    indices: list[int],
) -> Style:
    """Resolve the first role-specific style covered by a ruby target."""
    for index in indices:
        if 0 <= index < len(line.chars):
            role_label = line.chars[index].role_label
            if role_label:
                return style_for_role_in_layout(style, role_label)
    return style
