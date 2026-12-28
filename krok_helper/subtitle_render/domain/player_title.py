"""Portable appearance of the player text. No lyrics, guide symbols, images or project roles."""
from __future__ import annotations

from dataclasses import replace
import json
from math import isfinite

from .models import KaraokeColors, SubtitleStyleScheme, TITLE_SCHEME_NAME
from ..serialization.paint import karaoke_color_state_from_dict, karaoke_color_state_to_dict

# Only the main text is used by the player. Resolve inherited values on capture.
_FIELDS = (
    "font_family", "font_family_latin", "font_size_px", "latin_font_size_px", "font_weight",
    "latin_font_weight", "latin_font_stretch_pct", "italic", "latin_italic", "letter_spacing_px",
    "stroke_blur_px", "stroke2_blur_px",
    "stroke_width_px", "stroke2_enabled", "stroke2_width_px", "latin_stroke_width_px",
    "latin_stroke2_enabled", "latin_stroke2_width_px", "decoration_kind", "decoration_kind_before",
    "shadow_offset_x", "shadow_offset_y", "shadow_before_offset_x", "shadow_before_offset_y",
    "shadow_blur_px", "shadow_spread_px", "shadow_before_blur_px", "shadow_before_spread_px",
    "glow_radius_px", "glow_before_radius_px",
    "glow_concentration_level", "glow_before_concentration_level", "glow_strength", "glow_before_strength",
)


def title_appearance(merged, colors):
    props = {name: getattr(merged, name) for name in _FIELDS if getattr(merged, name) is not None}
    return clean_player_title({**props, "paints": _paints(colors)})


def _paints(colors):
    data = karaoke_color_state_to_dict(colors)
    for fill in data.values():
        fill.pop("image_path", None)
        if fill["mode"] == "image":
            fill["mode"] = "solid"
    # Gradient stops are tuples in memory and arrays on disk.
    return json.loads(json.dumps(data, allow_nan=False))


def clean_player_title(data):
    """Only accept visual fields. In particular, never resolve files named by a shared style."""
    if not isinstance(data, dict) or not isinstance(data.get("paints"), dict):
        return None
    try:
        props = {"paints": _paints(karaoke_color_state_from_dict(data["paints"]))}
        for name in _FIELDS:
            value = data.get(name)
            if value is None:
                continue
            if name.startswith("font_family"):
                if not isinstance(value, str) or len(value) > 256 or not value.isprintable():
                    return None
            elif name.startswith("decoration_kind"):
                if value not in ("none", "shadow", "glow", "both"):
                    return None
            elif name.endswith(("enabled", "italic")):
                if type(value) is not bool:
                    return None
            elif name in ("glow_strength", "glow_before_strength"):
                if type(value) not in (int, float) or not isfinite(value) or not 0 <= value <= 100:
                    return None
            elif type(value) is not int or not -4096 <= value <= 4096:
                return None
            elif name.endswith(("size_px", "stretch_pct")) and value <= 0:
                return None
            props[name] = value
        return props
    except (AttributeError, ValueError, TypeError, OverflowError):
        return None


def player_title_style(style, data):
    """A private role for this one overlay, leaving all project roles untouched."""
    if not data:
        return style
    colors = karaoke_color_state_from_dict(data["paints"])
    scheme = SubtitleStyleScheme(**{key: data[key] for key in _FIELDS if key in data},
                                 karaoke_colors=KaraokeColors(before=colors, after=colors))
    return replace(style, custom_style_schemes={**style.custom_style_schemes, TITLE_SCHEME_NAME: scheme})
