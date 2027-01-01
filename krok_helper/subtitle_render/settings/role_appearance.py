"""Selective, one-time appearance copies between subtitle roles."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

from ..domain.models import (
    FONT_EMBOLDEN_FIELDS,
    GLOW_BEFORE_FIELDS,
    N3_FONT_INHERITANCE_FIELDS,
    RUBY_DECORATION_OVERRIDE_FIELDS,
    SHADOW_BEFORE_FIELDS,
    STROKE_SYNC_SLOTS,
    Style,
    SubtitleStyleScheme,
)
from ..engine.ruby.style_semantics import linked_outline_switches
from ..engine.style.style_semantics import style_for_role

# Colors include the two full paint matrices, including outline/glow/shadow
# paint. Their geometry is edited separately. Neither layout nor motion belongs here.
OUTLINE_FIELDS = frozenset(
    name for slots in STROKE_SYNC_SLOTS.values() for pair in slots.items() for name in pair
)
APPEARANCE_FIELDS = {
    "font": {
        "font_family", "font_family_latin", "latin_font_stretch_pct",
        "ruby_font_family", "ruby_font_family_latin", "ruby_latin_font_stretch_pct", "ruby_font_follow_main",
    },
    "size": {
        "font_size_px", "latin_font_size_px", "ruby_font_size_px", "ruby_font_size_pct",
        "ruby_latin_font_size_px", "ruby_latin_font_size_pct",
    },
    "weight": {
        "font_weight", "italic", "latin_font_weight", "latin_italic", "ruby_font_weight",
        "ruby_italic", "ruby_latin_font_weight", "ruby_latin_italic", *FONT_EMBOLDEN_FIELDS,
    },
    "stroke": OUTLINE_FIELDS,
    "colors": {
        "base_color", "fill_color", "fill_gradient_enabled", "fill_gradient_start_color",
        "fill_gradient_end_color", "fill_gradient_angle_deg", "stroke_color", "shadow_color",
        "karaoke_colors", "ruby_color", "ruby_colors_follow_main", "ruby_horizontal_gradient_with_main",
        "ruby_karaoke_colors",
    },
    "decoration": {
        "decoration_kind", "decoration_kind_before", "decoration_before_sync",
        "glow_radius_px", "glow_before_radius_px", "glow_after_radius_px", "glow_concentration_level",
        "glow_strength", *GLOW_BEFORE_FIELDS, "shadow_offset_x", "shadow_offset_y",
        "shadow_before_offset_x", "shadow_before_offset_y", "shadow_blur_px", "shadow_spread_px",
        *SHADOW_BEFORE_FIELDS, *RUBY_DECORATION_OVERRIDE_FIELDS,
    } - OUTLINE_FIELDS,
}
SCRIPT_GROUPS = frozenset({"font", "size", "weight", "stroke"})


def appearance_fields(groups: set[str], subjects: set[str], scripts: set[str]) -> set[str]:
    """Japanese and Latin share color, decoration and outline blur per subject."""
    if not scripts and groups & SCRIPT_GROUPS:
        return set()
    fields = set()
    for group in groups:
        for name in APPEARANCE_FIELDS[group]:
            subject = "ruby" if name.startswith("ruby_") else "main"
            if subject not in subjects:
                continue
            if group in SCRIPT_GROUPS and "blur" not in name and name != "ruby_font_follow_main":
                script = "latin" if "latin" in name else "japanese"
                if script not in scripts:
                    continue
            fields.add(name)
    return fields


def copy_appearance(
    style: Style,
    source: Style | SubtitleStyleScheme,
    target_name: str,
    fields: set[str],
) -> SubtitleStyleScheme:
    """Preserve the meaning of empty child slots on both sides of a partial copy."""
    target = style.custom_style_schemes[target_name]
    changes = {name: deepcopy(getattr(source, name)) for name in fields}
    if changes.get("ruby_colors_follow_main") is False:
        # Detaching the ruby palette must not reveal stale second outlines.
        for name, value in linked_outline_switches(style_for_role(style, target_name)).items():
            changes.setdefault(name, value)
    # One switch controls all child fonts. Empty slots on a global style
    # or an N3 scheme follow the parent slot within that same appearance.
    local = isinstance(source, Style) or source.n3_font_inheritance
    if local != target.n3_font_inheritance:
        children = set(N3_FONT_INHERITANCE_FIELDS)
        if children <= fields:
            changes["n3_font_inheritance"] = local
        elif local and any(changes[name] is None for name in children & fields):
            # Turning on local following must not change unselected slots.
            changes["n3_font_inheritance"] = True
            for name in children - changes.keys():
                if getattr(target, name) is None:
                    changes[name] = getattr(style, name)
        elif not local:
            # The target already follows its own parent. Resolve only copied
            # global references, so the rest of the target can keep following.
            for name in children & fields:
                if changes[name] is None:
                    changes[name] = getattr(style, name)
    return replace(target, **changes)
