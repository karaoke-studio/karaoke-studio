"""Qt-independent controllers behind the subtitle property-panel facade."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Callable, Optional
from uuid import uuid4

from krok_helper.subtitle_render.domain.effect_catalog import effect_options
from krok_helper.subtitle_render.domain.models import (
    DecorationKind,
    HORIZONTAL_ALIGNS,
    LYRICS_LAYOUT_CHAR_FIELDS,
    LYRICS_LAYOUT_FIELDS,
    HorizontalAlign,
    LineHorizontalLayout,
    LineYPosition,
    LyricsLayout,
    FONT_EMBOLDEN_FIELDS,
    LAYER_BEFORE_FIELDS,
    STROKE_BLUR_FIELDS,
    N3_FONT_INHERITANCE_FIELDS,
    RUBY_DECORATION_OVERRIDE_FIELDS,
    SCANLINE_SHAPE_KINDS,
    SCANLINE_SHAPE_FIELDS,
    scanline_shape_setting,
    Style,
    StylePreset,
    SubtitleStyleScheme,
    TITLE_SCHEME_NAME,
    TITLE_SHOW_MODES,
    TitleOverlay,
    VIEWPORT_ALIGNS,
    ViewportAlign,
    builtin_preset_layout_ids,
    clamp_particle_speed_pct,
    clamp_pudding_speed_pct,
    clamp_pudding_strength_pct,
    clamp_zoom_pulse_peak_pct,
    migrate_title_char_role_labels,
    migrate_title_guide_symbols,
    new_title_id,
    normalize_glow_concentration_level,
    normalize_glow_strength,
    normalize_scanline_image_layers,
    normalize_section_duration_ms,
    rescale_scheme_font_sizes,
    resolve_lit_bpm_timing,
    with_title_rows,
)
from krok_helper.subtitle_render.domain.role_effects import RoleEffects
from krok_helper.subtitle_render.domain.title_rows import migrate_title_rows
from krok_helper.subtitle_render.domain.timing import (
    EntryAnimation,
    ExitAnimation,
    KaraokeAnimation,
)
from krok_helper.subtitle_render.domain.paint import (
    KaraokeColors,
    KaraokeColorState,
    PaintFill,
)
from krok_helper.subtitle_render.engine.style.style_semantics import (
    materialize_independent_layout,
    materialize_independent_scheme,
)
from krok_helper.subtitle_render.engine.style.title_semantics import (
    title_timing_changes,
)


SCHEME_ONLY_FIELDS = frozenset({"n3_font_inheritance"})

# 软件预设布局 id（与 models.builtin_preset_layout_ids 同源）。
_BUILTIN_LAYOUT_PRESET_IDS = builtin_preset_layout_ids()

SCHEME_FIELDS = frozenset(
    {
        *FONT_EMBOLDEN_FIELDS,
        *LAYER_BEFORE_FIELDS,
        *STROKE_BLUR_FIELDS,
        "font_family",
        "font_family_latin",
        "font_size_px",
        "latin_font_size_px",
        "latin_font_weight",
        "latin_font_stretch_pct",
        "latin_stroke_width_px",
        "latin_stroke2_enabled",
        "latin_stroke2_width_px",
        "letter_spacing_px",
        "space_width_percent",
        "allow_biting",
        "font_weight",
        "italic",
        "latin_italic",
        "ruby_italic",
        "ruby_latin_italic",
        "affects_ruby_anchor",
        "base_color",
        "fill_color",
        "fill_gradient_enabled",
        "fill_gradient_start_color",
        "fill_gradient_end_color",
        "fill_gradient_angle_deg",
        "stroke_color",
        "stroke_width_px",
        "stroke2_enabled",
        "stroke2_width_px",
        "decoration_kind",
        "decoration_kind_before",
        "decoration_before_sync",
        "glow_radius_px",
        "glow_before_radius_px",
        "glow_after_radius_px",
        "glow_concentration_level",
        "glow_strength",
        "shadow_color",
        "shadow_offset_x",
        "shadow_offset_y",
        "shadow_before_offset_x",
        "shadow_before_offset_y",
        "shadow_blur_px",
        "shadow_spread_px",
        "ruby_font_size_px",
        "ruby_font_size_pct",
        "ruby_font_family",
        "ruby_font_family_latin",
        "ruby_font_weight",
        "ruby_latin_font_size_px",
        "ruby_latin_font_size_pct",
        "ruby_latin_font_weight",
        "ruby_latin_font_stretch_pct",
        "ruby_font_follow_main",
        "ruby_color",
        "ruby_gap_px",
        "ruby_stroke_width_px",
        "ruby_stroke2_enabled",
        "ruby_stroke2_width_px",
        "ruby_latin_stroke_width_px",
        "ruby_latin_stroke2_enabled",
        "ruby_latin_stroke2_width_px",
        "ruby_decoration_kind",
        "ruby_decoration_kind_before",
        "ruby_glow_radius_px",
        "ruby_glow_before_radius_px",
        "ruby_glow_after_radius_px",
        "ruby_glow_concentration_level",
        "ruby_shadow_offset_x",
        "ruby_shadow_offset_y",
        "ruby_shadow_before_offset_x",
        "ruby_shadow_before_offset_y",
        "ruby_shadow_blur_px",
        "ruby_shadow_spread_px",
        "ruby_colors_follow_main",
        "ruby_horizontal_gradient_with_main",
        "karaoke_colors",
        "ruby_karaoke_colors",
    }
)


#: 样式方案里**属于布局域**的字段（自 v3 起：字间距 / 空格宽度 / 文字咬合 /
#: 注音与正文间距都绑在 ``LyricsLayout`` 上，方案只按旧数据兼容性保留槽位）。
#:
#: 这些槽位必须在「应用预设 / 导入预设为角色」时丢弃，不能写回目标样式：
#: 目标若是「全局默认」，就等于同时改掉默认布局和所有继承全局的布局（出厂
#: 1/3~8 行布局全是继承），用户会看到布局的字符排版被预设里存下的旧值（常
#: 是默认值）悄悄盖掉；目标若是角色，方案里又会存下一份与布局无关的死值。
LAYOUT_OWNED_SCHEME_FIELDS: frozenset[str] = frozenset(
    LYRICS_LAYOUT_CHAR_FIELDS
) & SCHEME_FIELDS


def copy_preset_appearance(
    scheme: SubtitleStyleScheme, target: SubtitleStyleScheme | None = None,
) -> SubtitleStyleScheme:
    """预设只复制外观。动效和图片留在当前工程，覆盖已有角色时沿用它自己的动效。"""
    return deepcopy(replace(scheme, role_effects=target.role_effects if target else None))


def strip_layout_owned_fields(
    scheme: SubtitleStyleScheme,
) -> SubtitleStyleScheme:
    """清空方案里布局域持有的字符排版槽位（``None`` = 不表态）。"""

    cleared = {
        name: None
        for name in LAYOUT_OWNED_SCHEME_FIELDS
        if getattr(scheme, name) is not None
    }
    return replace(scheme, **cleared) if cleared else scheme


@dataclass(frozen=True)
class StyleUpdateResult:
    """One normalized property edit and the fields the UI must resync."""

    style: Style
    changed_fields: frozenset[str]


class PropertyStyleController:
    """Route normalized property edits into global or role-specific style state."""

    @staticmethod
    def value(style: Style, role_name: str | None, field_name: str):
        """Resolve one effective property value through role inheritance."""
        if role_name is not None:
            scheme = style.custom_style_schemes.get(role_name)
            if (
                field_name == "karaoke_colors"
                and scheme is not None
                and scheme.karaoke_colors is None
                and scheme_has_legacy_color_values(scheme)
            ):
                return None
            if scheme is not None:
                if field_name in RUBY_DECORATION_OVERRIDE_FIELDS or field_name in LAYER_BEFORE_FIELDS:
                    return getattr(scheme, field_name)
                if field_name == "ruby_karaoke_colors":
                    return None if scheme.ruby_colors_follow_main else scheme.ruby_karaoke_colors
            value = getattr(scheme, field_name, None) if scheme is not None else None
            if (
                scheme is not None
                and scheme.n3_font_inheritance
                and field_name in N3_FONT_INHERITANCE_FIELDS
            ):
                return value
            if value is not None:
                return value
        return getattr(style, field_name)

    @staticmethod
    def own_value(style: Style, role_name: str | None, field_name: str):
        """Return the selected scheme's stored value without inheritance."""
        if role_name is None:
            return getattr(style, field_name)
        scheme = style.custom_style_schemes.get(role_name)
        return getattr(scheme, field_name, None) if scheme is not None else None

    def current_karaoke_colors(
        self,
        style: Style,
        role_name: str | None,
    ) -> KaraokeColors:
        """Return a detached color matrix, migrating legacy fields on demand."""
        value = self.value(style, role_name, "karaoke_colors")
        if isinstance(value, KaraokeColors):
            return deepcopy(value)
        return self._legacy_colors(style, role_name)

    def snapshot(
        self,
        style: Style,
        role_name: str | None,
    ) -> SubtitleStyleScheme:
        """Detach the selected effective scheme without materializing inheritance.

        Layout-owned character typography (字间距 / 空格宽度 / 咬合 / 注音间距)
        is **not** part of a scheme since v3: it stays on the active layout and
        is only inherited by layouts that leave the slot empty.  Capturing it
        here would copy the global value into every new role / preset and let a
        later preset application masquerade as a layout edit.
        """
        values = {
            field: deepcopy(
                self.own_value(style, role_name, field)
                if field in N3_FONT_INHERITANCE_FIELDS
                else self.value(style, role_name, field)
            )
            for field in SCHEME_FIELDS
            if field not in LAYOUT_OWNED_SCHEME_FIELDS
        }
        values["decoration_kind"] = normalize_decoration_kind(
            values["decoration_kind"]
        )
        if values.get("decoration_kind_before") is not None:
            values["decoration_kind_before"] = normalize_decoration_kind(
                values["decoration_kind_before"]
            )
        values["glow_radius_px"] = int(values["glow_before_radius_px"])
        values["karaoke_colors"] = self.current_karaoke_colors(style, role_name)
        current = (
            style.custom_style_schemes.get(role_name)
            if role_name is not None
            else None
        )
        values["n3_font_inheritance"] = bool(
            current is not None and current.n3_font_inheritance
        )
        return SubtitleStyleScheme(**values)

    @staticmethod
    def changes_from_scheme(scheme: SubtitleStyleScheme) -> dict[str, object]:
        """Project a reusable scheme onto the editable global style fields.

        N3 schemes store their child-slot fallback as ``None`` (the scheme is
        ``n3_font_inheritance``).  When such a scheme is applied to the global
        target there is no scheme-internal parent left, so those ``None`` values
        must be written through explicitly: otherwise the global keeps its
        previous value (factory defaults are often the opposite: ruby stroke2
        defaults to on) and the font card shows the old state instead of
        "follow main".  For ordinary schemes ``None`` still means "leave the
        global value alone" and is omitted.

        Layout-owned character typography is always omitted（见
        :data:`LAYOUT_OWNED_SCHEME_FIELDS`）：预设应用到「全局默认」时写进去
        会连带改掉默认布局和所有继承全局的布局，正是「应用预设后布局字符排版
        被改回默认值」的根因。
        """
        changes: dict[str, object] = {}
        for field in SCHEME_FIELDS:
            if field in LAYOUT_OWNED_SCHEME_FIELDS:
                continue
            value = getattr(scheme, field)
            if value is not None:
                changes[field] = value
            elif field in LAYER_BEFORE_FIELDS or (scheme.n3_font_inheritance and field in N3_FONT_INHERITANCE_FIELDS):
                changes[field] = None
        if scheme.ruby_colors_follow_main is True:
            changes["ruby_karaoke_colors"] = None
        # A preset's empty effect slots derive from its main text, even on the global card.
        changes.update({key: getattr(scheme, key) for key in RUBY_DECORATION_OVERRIDE_FIELDS})
        return changes

    def _legacy_colors(
        self,
        style: Style,
        role_name: str | None,
    ) -> KaraokeColors:
        stroke = _solid_fill(str(self.value(style, role_name, "stroke_color")))
        shadow = _solid_fill(str(self.value(style, role_name, "shadow_color")))
        before = KaraokeColorState(
            text=_solid_fill(str(self.value(style, role_name, "base_color"))),
            stroke=stroke,
            stroke2=_solid_fill("#000000"),
            shadow=shadow,
        )
        after = KaraokeColorState(
            text=self._legacy_after_text_fill(style, role_name),
            stroke=deepcopy(stroke),
            stroke2=_solid_fill("#000000"),
            shadow=deepcopy(shadow),
        )
        return KaraokeColors(before=before, after=after)

    def _legacy_after_text_fill(
        self,
        style: Style,
        role_name: str | None,
    ) -> PaintFill:
        fill_color = str(self.value(style, role_name, "fill_color"))
        if not bool(self.value(style, role_name, "fill_gradient_enabled")):
            return _solid_fill(fill_color)
        start = str(self.value(style, role_name, "fill_gradient_start_color"))
        end = str(self.value(style, role_name, "fill_gradient_end_color"))
        angle = int(self.value(style, role_name, "fill_gradient_angle_deg"))
        return PaintFill(
            mode="gradient_vertical" if angle in {90, 270} else "gradient_horizontal",
            color=fill_color,
            start_color=start,
            end_color=end,
            gradient_stops=[(0, start), (100, end)],
            split_top_color=start,
            split_bottom_color=end,
        )

    def update(
        self,
        style: Style,
        changes: dict[str, object],
        *,
        role_name: str | None = None,
        force_global: bool = False,
        scheme_factory: Callable[[], SubtitleStyleScheme] | None = None,
    ) -> StyleUpdateResult:
        normalized = dict(changes)
        if (
            not force_global
            and normalized
            and set(normalized).issubset(SCHEME_FIELDS | SCHEME_ONLY_FIELDS)
            and role_name is not None
        ):
            schemes = dict(style.custom_style_schemes)
            scheme = schemes.get(role_name)
            if scheme is None:
                if scheme_factory is None:
                    raise ValueError("scheme_factory is required for a missing role scheme")
                scheme = scheme_factory()
            schemes[role_name] = materialize_independent_scheme(
                style, replace(scheme, **normalized)
            )
            normalized = {"custom_style_schemes": schemes}

        if SCHEME_ONLY_FIELDS.intersection(normalized):
            normalized = {
                key: value
                for key, value in normalized.items()
                if key not in SCHEME_ONLY_FIELDS
            }
        normalized = normalize_style_changes(normalized)
        updated = resolve_lit_bpm_timing(replace(style, **normalized))
        if updated.signals_duration_ms != style.signals_duration_ms:
            normalized["signals_duration_ms"] = updated.signals_duration_ms
        return StyleUpdateResult(
            style=updated,
            changed_fields=frozenset(normalized),
        )


def normalize_style_changes(changes: dict[str, object]) -> dict[str, object]:
    """Normalize untrusted UI values using the panel's historical fallbacks."""
    normalized = dict(changes)
    if "line_y_position" in normalized:
        normalized["line_y_position"] = normalize_line_position(
            normalized["line_y_position"]
        )
    if "line_horizontal_layout" in normalized:
        normalized["line_horizontal_layout"] = normalize_horizontal_layout(
            normalized["line_horizontal_layout"]
        )
    for align_field in ("row1_align", "row2_align"):
        if align_field in normalized:
            normalized[align_field] = normalize_horizontal_align(
                normalized[align_field]
            )
    if "viewport_align" in normalized:
        normalized["viewport_align"] = normalize_viewport_align(
            normalized["viewport_align"]
        )
    if "section_ending_mode" in normalized:
        normalized["section_ending_mode"] = (
            normalized["section_ending_mode"]
            if normalized["section_ending_mode"] in {"hold", "clear"}
            else "hold"
        )
    if "decoration_kind" in normalized:
        normalized["decoration_kind"] = normalize_decoration_kind(
            normalized["decoration_kind"]
        )
    if "decoration_kind_before" in normalized:
        normalized["decoration_kind_before"] = (
            None
            if normalized["decoration_kind_before"] is None
            else normalize_decoration_kind(normalized["decoration_kind_before"])
        )
    if "ruby_decoration_kind" in normalized:
        normalized["ruby_decoration_kind"] = (
            None
            if normalized["ruby_decoration_kind"] is None
            else normalize_decoration_kind(normalized["ruby_decoration_kind"])
        )
    if "ruby_decoration_kind_before" in normalized:
        normalized["ruby_decoration_kind_before"] = (
            None
            if normalized["ruby_decoration_kind_before"] is None
            else normalize_decoration_kind(normalized["ruby_decoration_kind_before"])
        )
    for field_name in (
        "glow_before_concentration_level",
        "ruby_glow_before_concentration_level",
    ):
        if field_name in normalized:
            normalized[field_name] = (
                None
                if normalized[field_name] is None
                else normalize_glow_concentration_level(normalized[field_name])
            )
    for field_name in ("glow_strength", "glow_before_strength"):
        if normalized.get(field_name) is not None:
            normalized[field_name] = normalize_glow_strength(normalized[field_name])
    if "entry_anim" in normalized:
        normalized["entry_anim"] = normalize_entry_animation(
            normalized["entry_anim"]
        )
    if "exit_anim" in normalized:
        normalized["exit_anim"] = normalize_exit_animation(
            normalized["exit_anim"]
        )
    if "karaoke_anim" in normalized:
        normalized["karaoke_anim"] = normalize_karaoke_animation(
            normalized["karaoke_anim"]
        )
    if "reverse_karaoke_anim" in normalized:
        normalized["reverse_karaoke_anim"] = normalize_karaoke_animation(
            normalized["reverse_karaoke_anim"]
        )
    if "scanline_enabled" in normalized:
        normalized["scanline_enabled"] = bool(normalized["scanline_enabled"])
    if "scanline_reverse_enabled" in normalized:
        normalized["scanline_reverse_enabled"] = bool(
            normalized["scanline_reverse_enabled"]
        )
    if "scanline_forward_enabled" in normalized:
        normalized["scanline_forward_enabled"] = bool(
            normalized["scanline_forward_enabled"]
        )
    if "scanline_mode" in normalized:
        normalized["scanline_mode"] = normalize_scanline_mode(
            normalized["scanline_mode"]
        )
    if "scanline_effect" in normalized:
        normalized["scanline_effect"] = normalize_scanline_effect(
            normalized["scanline_effect"]
        )
    for key in SCANLINE_SHAPE_FIELDS:
        if key in normalized:
            normalized[key] = scanline_shape_setting(key, normalized[key])
    if "scanline_shape" in normalized:
        normalized["scanline_shape"] = normalize_scanline_shape(
            normalized["scanline_shape"]
        )
    if "scanline_image_path" in normalized:
        normalized["scanline_image_path"] = (
            str(normalized["scanline_image_path"])
            if isinstance(normalized["scanline_image_path"], str)
            else ""
        )
    if "scanline_image_band_enabled" in normalized:
        normalized["scanline_image_band_enabled"] = bool(
            normalized["scanline_image_band_enabled"]
        )
    for _offset_field in ("scanline_image_offset_x_px",
                          "scanline_image_offset_y_px"):
        if _offset_field in normalized:
            try:
                _offset = int(normalized[_offset_field])
            except (TypeError, ValueError):
                _offset = 0
            normalized[_offset_field] = max(-2000, min(2000, _offset))
    if "scanline_image_color_layers" in normalized:
        normalized["scanline_image_color_layers"] = (
            normalize_scanline_image_layers(
                normalized["scanline_image_color_layers"]
            )
        )
    for _pct_field, _lo, _hi in (
        ("scanline_image_scale_pct", 10, 400),
        ("scanline_image_tint_strength_pct", 0, 100),
    ):
        if _pct_field in normalized:
            try:
                _pct = int(normalized[_pct_field])
            except (TypeError, ValueError):
                _pct = 100 if "scale" in _pct_field else 50
            normalized[_pct_field] = max(_lo, min(_hi, _pct))
    if "fx_particle_color_mode" in normalized:
        normalized["fx_particle_color_mode"] = normalize_particle_color_mode(
            normalized["fx_particle_color_mode"]
        )
    if "fx_particle_color_layers" in normalized:
        normalized["fx_particle_color_layers"] = normalize_particle_color_layers(
            normalized["fx_particle_color_layers"]
        )
    if "anim_fx_color_mode" in normalized:
        normalized["anim_fx_color_mode"] = normalize_anim_particle_color_mode(
            normalized["anim_fx_color_mode"]
        )
    if "anim_fx_color_layers" in normalized:
        normalized["anim_fx_color_layers"] = normalize_particle_color_layers(
            normalized["anim_fx_color_layers"]
        )
    if "anim_fx_size_em" in normalized:
        try:
            anim_size = float(normalized["anim_fx_size_em"])
        except (TypeError, ValueError):
            anim_size = 0.40
        normalized["anim_fx_size_em"] = min(max(anim_size, 0.05), 2.0)
    for speed_field in (
        "fx_particle_speed_pct",
        "anim_fx_speed_pct",
        "scanline_effect_speed_pct",
    ):
        if speed_field in normalized:
            normalized[speed_field] = clamp_particle_speed_pct(
                normalized[speed_field]
            )
    if "pudding_strength_pct" in normalized:
        normalized["pudding_strength_pct"] = clamp_pudding_strength_pct(normalized["pudding_strength_pct"])
    if "pudding_speed_pct" in normalized:
        normalized["pudding_speed_pct"] = clamp_pudding_speed_pct(normalized["pudding_speed_pct"])
    if "zoom_pulse_peak_pct" in normalized:
        normalized["zoom_pulse_peak_pct"] = clamp_zoom_pulse_peak_pct(
            normalized["zoom_pulse_peak_pct"]
        )
    if "scanline_effect_color_mode" in normalized:
        normalized["scanline_effect_color_mode"] = (
            normalize_scanline_particle_color_mode(
                normalized["scanline_effect_color_mode"]
            )
        )
    if "scanline_effect_color_layers" in normalized:
        normalized["scanline_effect_color_layers"] = (
            normalize_particle_color_layers(
                normalized["scanline_effect_color_layers"]
            )
        )
    if "fx_apply_to_entry_exit" in normalized:
        normalized["fx_apply_to_entry_exit"] = bool(
            normalized["fx_apply_to_entry_exit"]
        )
    if "section_edge_anim_enabled" in normalized:
        normalized["section_edge_anim_enabled"] = bool(
            normalized["section_edge_anim_enabled"]
        )
    if "decoration_before_sync" in normalized:
        normalized["decoration_before_sync"] = bool(
            normalized["decoration_before_sync"]
        )
    if "section_edge_both_animations" in normalized:
        normalized["section_edge_both_animations"] = bool(
            normalized["section_edge_both_animations"]
        )
    for name in ("section_head_duration_ms", "section_tail_duration_ms"):
        if name in normalized:
            normalized[name] = normalize_section_duration_ms(normalized[name])
    if "section_head_anim" in normalized:
        normalized["section_head_anim"] = normalize_entry_animation(
            normalized["section_head_anim"]
        )
    if "section_tail_anim" in normalized:
        normalized["section_tail_anim"] = normalize_exit_animation(
            normalized["section_tail_anim"]
        )
    if "lit_style" in normalized:
        normalized["lit_style"] = normalize_lit_style(normalized["lit_style"])
    if "lit_transition_mode" in normalized:
        normalized["lit_transition_mode"] = normalize_lit_transition_mode(
            normalized["lit_transition_mode"]
        )
    return normalized


def scheme_has_legacy_color_values(scheme: SubtitleStyleScheme) -> bool:
    """Return whether a pre-matrix scheme still owns legacy color fields."""
    return any(
        getattr(scheme, field) is not None
        for field in (
            "base_color",
            "fill_color",
            "fill_gradient_enabled",
            "fill_gradient_start_color",
            "fill_gradient_end_color",
            "fill_gradient_angle_deg",
            "stroke_color",
            "shadow_color",
        )
    )


def _solid_fill(color: str) -> PaintFill:
    return PaintFill(
        mode="solid",
        color=color,
        start_color=color,
        end_color=color,
        gradient_stops=[(0, color), (100, color)],
        split_top_color=color,
        split_bottom_color=color,
    )


def normalize_line_position(value: object) -> LineYPosition:
    if value in {"top", "center", "bottom"}:
        return value  # type: ignore[return-value]
    return "bottom"


def normalize_horizontal_layout(value: object) -> LineHorizontalLayout:
    if value in {"asymmetric", "center", "per_row"}:
        return value  # type: ignore[return-value]
    return "asymmetric"


def normalize_horizontal_align(value: object) -> HorizontalAlign:
    if value in HORIZONTAL_ALIGNS:
        return value  # type: ignore[return-value]
    return "left"


def normalize_viewport_align(value: object) -> ViewportAlign:
    if value in VIEWPORT_ALIGNS:
        return value  # type: ignore[return-value]
    return "center"


def normalize_decoration_kind(value: object) -> DecorationKind:
    if value in {"none", "shadow", "glow", "both"}:
        return value  # type: ignore[return-value]
    return "shadow"


# 下拉菜单和写回校验共用各自方向的目录，包含折叠在主项下面的原始效果 ID。
_ENTRY_ANIMATION_IDS = frozenset(key for _, key in effect_options("entry"))
_EXIT_ANIMATION_IDS = frozenset(key for _, key in effect_options("exit"))


def normalize_entry_animation(value: object) -> EntryAnimation:
    """校验全局和段首的入场动画，未知值沿用无动画。"""
    if isinstance(value, str) and value in _ENTRY_ANIMATION_IDS:
        return value  # type: ignore[return-value]
    return "none"


def normalize_exit_animation(value: object) -> ExitAnimation:
    """校验全局和段尾的退场动画，按退场目录保留原有效果。"""
    if isinstance(value, str) and value in _EXIT_ANIMATION_IDS:
        return value  # type: ignore[return-value]
    return "none"


def normalize_karaoke_animation(value: object) -> KaraokeAnimation:
    if value in {
        "inherit", "none", "no_wipe", "utopia", "scanline", "utopia_scanline",
        "zoom_pulse", "zoom_pulse_scanline", "pudding_sing"
    }:
        return value  # type: ignore[return-value]
    return "inherit"


def normalize_scanline_mode(value: object) -> str:
    if value in {
        "default", "color", "brighten", "follow_before", "follow_after", "role",
    }:
        return str(value)
    return "color"


def normalize_scanline_effect(value: object) -> str:
    if value in {
        "none", "sakura", "feather", "snow", "snow_solid", "star", "note",
    }:
        return str(value)
    return "none"


def normalize_scanline_shape(value: object) -> str:
    if isinstance(value, str) and value in SCANLINE_SHAPE_KINDS:
        return str(value)
    return "band"


def normalize_particle_color_mode(value: object) -> str:
    if value in {
        "color", "sakura", "follow_mix", "follow_before", "follow_after", "role",
    }:
        return str(value)
    return "color"


def normalize_anim_particle_color_mode(value: object) -> str:
    """入退场粒子颜色模式：无主题色档，非法值回退默认「默认颜色」。"""

    if value in {
        "color", "sakura", "follow_mix", "follow_before", "follow_after", "role",
    }:
        return str(value)
    return "sakura"


def normalize_scanline_particle_color_mode(value: object) -> str:
    if value in {
        "theme", "color", "sakura", "follow_mix", "follow_before",
        "follow_after", "role",
    }:
        return str(value)
    return "theme"


def normalize_particle_color_layers(value: object) -> str:
    if value in {"solid", "stroke", "decor", "all"}:
        return str(value)
    return "solid"


def normalize_lit_style(value: object):
    if value in {
        "volume", "circle", "square", "rounded", "image", "star",
        "note8", "note16", "notepair",
    }:
        return value
    return "volume"


def normalize_lit_transition_mode(value: object) -> str:
    if value in {"none", "fade", "slide"}:
        return str(value)
    return "fade"


class RoleSchemeController:
    """Own the project role registry and ensure every role has a style scheme."""

    def __init__(self) -> None:
        self._names: list[str] = []

    @property
    def names(self) -> list[str]:
        return list(self._names)

    def replace(self, role_names: list[str]) -> None:
        """Replace roles using the panel's historical normalization semantics."""
        self._names = [str(name) for name in role_names if name]

    def merge(self, role_names: list[str]) -> None:
        """Append trimmed, non-empty roles without removing earlier entries."""
        seen = set(self._names)
        for value in role_names:
            name = str(value or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            self._names.append(name)

    def add(self, name: str) -> None:
        if name and name not in self._names:
            self._names.append(name)

    def rename(self, old: str, new: str) -> None:
        self._names = [new if name == old else name for name in self._names]

    def remove(self, name: str) -> None:
        self._names = [candidate for candidate in self._names if candidate != name]

    def rename_changes(
        self,
        style: Style,
        old: str,
        new: str,
        fallback: SubtitleStyleScheme,
    ) -> dict[str, object]:
        """Rename one project role and its detached style scheme together."""
        schemes = dict(style.custom_style_schemes)
        scheme = schemes.pop(old, fallback)
        schemes[new] = scheme
        self.rename(old, new)
        return {"custom_style_schemes": schemes}

    def delete_changes(self, style: Style, name: str) -> dict[str, object]:
        """Delete one project role without touching the reusable preset library."""
        schemes = dict(style.custom_style_schemes)
        schemes.pop(name, None)
        self.remove(name)
        return {"custom_style_schemes": schemes}

    def add_scheme_changes(
        self,
        style: Style,
        name: str,
        scheme: SubtitleStyleScheme,
    ) -> tuple[dict[str, object], str]:
        """Add a uniquely named project role initialized from a detached scheme.

        Uniqueness follows the **role registry** rather than the scheme table:
        a scheme left behind by a previously deleted role is an orphan with no
        owner, so re-creating the same name adopts and overwrites it. Requiring
        uniqueness across schemes would silently turn that name into
        ``名字 2`` and make the deleted role impossible to recreate verbatim.
        """
        schemes = dict(style.custom_style_schemes)
        resolved = name
        suffix = 2
        # 标题条目的基础配色引用也是按名字查表：同名的孤儿方案如果正被
        # 某个标题用作 scheme_name，就不能拿来当新角色的初始化目标，否则
        # 新建角色会顺手改掉标题外观。
        reserved = (
            set(self._names)
            | {TITLE_SCHEME_NAME}
            | {title.scheme_name for title in style.title_overlays if title.scheme_name}
        )
        while resolved in reserved:
            resolved = f"{name} {suffix}"
            suffix += 1
        schemes[resolved] = materialize_independent_scheme(style, deepcopy(scheme))
        self.add(resolved)
        return {"custom_style_schemes": schemes}, resolved

    @staticmethod
    def effect_changes(style: Style, name: str, effects: RoleEffects | None) -> dict[str, object]:
        """特效页有自己的目标角色，不切换字体页的编辑对象，也不补齐其他样式。"""
        scheme = style.custom_style_schemes[name]
        schemes = dict(style.custom_style_schemes)
        schemes[name] = replace(scheme, role_effects=effects)
        return {"custom_style_schemes": schemes}

    @staticmethod
    def _preset_appearance(
        style: Style, name: str, scheme: SubtitleStyleScheme,
    ) -> SubtitleStyleScheme:
        appearance = copy_preset_appearance(scheme, style.custom_style_schemes.get(name))
        return materialize_independent_scheme(style, strip_layout_owned_fields(appearance))

    def import_preset_changes(
        self,
        style: Style,
        presets: list[StylePreset],
        *,
        reserved_name: str,
        overwrite: frozenset[str] | set[str] = frozenset(),
    ) -> dict[str, object]:
        """Import preset copies as new roles.

        Existing project roles are kept unless named in ``overwrite``; those get
        the preset's scheme under the same name, so lyric references to the
        role stay valid.

        导入的是**角色方案**（字体 / 配色 / 描边）：预设里残留的布局域字符排版
        槽位要清掉，否则新角色会带上一份与布局无关的死值（既不会生效，也会
        在之后作为预设再保存时继续传播）。
        """
        role_names = self.names
        schemes = dict(style.custom_style_schemes)
        for preset in presets:
            name = str(preset.name).strip()
            if not name or name == reserved_name:
                continue
            if name in role_names:
                if name not in overwrite:
                    continue
            else:
                role_names.append(name)
            schemes[name] = self._preset_appearance(style, name, preset.scheme)
        self.replace(role_names)
        return {"custom_style_schemes": schemes}

    def apply_scheme_changes(
        self,
        style: Style,
        name: str,
        scheme: SubtitleStyleScheme,
    ) -> dict[str, object]:
        """Replace one role's project scheme with a detached preset copy."""
        schemes = dict(style.custom_style_schemes)
        schemes[name] = self._preset_appearance(style, name, scheme)
        self.add(name)
        return {"custom_style_schemes": schemes}

    def ensure_style_schemes(
        self,
        style: Style,
        presets: dict[str, StylePreset],
        fallback: Callable[[int], SubtitleStyleScheme],
    ) -> tuple[Style, bool]:
        """Return a style containing one scheme for every registered role."""
        schemes = dict(style.custom_style_schemes)
        changed = False
        for index, name in enumerate(self._names):
            if name in schemes:
                continue
            matches = [preset for preset in presets.values() if preset.name == name]
            if len(matches) == 1:
                # 预设库存的是基准高度下的值，物化进工程时换算到工程输出高度。
                schemes[name] = strip_layout_owned_fields(
                    rescale_scheme_font_sizes(
                        deepcopy(matches[0].scheme),
                        matches[0].reference_height,
                        style.font_reference_height,
                    )
                )
            else:
                schemes[name] = fallback(index)
            schemes[name] = materialize_independent_scheme(style, schemes[name])
            changed = True
        if not changed:
            return style, False
        return replace(style, custom_style_schemes=schemes), True


class LayoutCatalogController:
    """Perform layout-catalog model edits without knowing about panel widgets."""

    @staticmethod
    def source(style: Style, index: int):
        return style.default_layout if index <= 0 else style.layouts[index - 1]

    def resolved_values(self, style: Style, index: int) -> dict:
        source = self.source(style, index)
        values = {}
        for name in LYRICS_LAYOUT_FIELDS:
            value = getattr(source, name)
            if value is None:
                value = getattr(style, name)
            values[name] = deepcopy(value)
        return values

    @staticmethod
    def field_changes(style: Style, index: int, changes: dict) -> dict:
        if index <= 0:
            return dict(changes)
        layouts = list(style.layouts)
        layouts[index - 1] = replace(layouts[index - 1], **changes)
        return {"layouts": layouts}

    def add_changes(self, style: Style, source_index: int) -> tuple[dict, int]:
        values = self.resolved_values(style, source_index)
        existing = {layout.name for layout in style.layouts}
        number = len(style.layouts) + 1
        name = f"布局 {number}"
        while name in existing:
            number += 1
            name = f"布局 {number}"
        layouts = list(style.layouts) + [LyricsLayout(name=name, layout_id=f"layout-{uuid4().hex}", **values)]
        return {"layouts": layouts}, len(layouts)

    @staticmethod
    def rename_changes(style: Style, index: int, name: str) -> dict:
        layouts = list(style.layouts)
        layouts[index - 1] = replace(layouts[index - 1], name=name)
        return {"layouts": layouts}

    @staticmethod
    def delete_changes(style: Style, index: int) -> dict:
        layouts = list(style.layouts)
        removed = layouts[index - 1]
        del layouts[index - 1]
        changes: dict = {"layouts": layouts}
        # 软件预设（title-default / builtin-N）删除后记入隐藏清单，否则
        # ``ensure_page_layout_defaults`` 在下一次样式往返时会把它们补回来。
        removed_id = str(removed.layout_id or "").strip()
        if removed_id in _BUILTIN_LAYOUT_PRESET_IDS:
            hidden = {
                str(value) for value in style.hidden_builtin_layout_ids
            }
            hidden.add(removed_id)
            changes["hidden_builtin_layout_ids"] = sorted(hidden)
        overlays: list[TitleOverlay] = []
        overlays_changed = False
        for title in style.title_overlays:
            if title.layout_index is None:
                overlays.append(title)
                continue
            title_index = int(title.layout_index)
            if title_index == index:
                overlays.append(replace(title, layout_index=0))
                overlays_changed = True
            elif title_index > index:
                overlays.append(replace(title, layout_index=title_index - 1))
                overlays_changed = True
            else:
                overlays.append(title)
        if overlays_changed:
            changes["title_overlays"] = overlays
        return changes

    @staticmethod
    def import_changes(style: Style, layout: LyricsLayout) -> tuple[dict, int]:
        """把一条布局库预设载入当前工程目录，返回 (changes, 选中 index)。

        同名条目替换内容但**保留工程侧 ``layout_id``**——页面计划
        （``page_plan``）与标题引用按 id / index 落位，换内容不换身份才能
        不打断引用。异名追加时 id 冲突（或留空）改发新 id；载入的出厂
        预设同时移出工程隐藏清单（恢复被删预设的同一条路径）。
        """

        incoming = deepcopy(layout)
        name = str(incoming.name or "").strip() or "布局"
        layouts = list(style.layouts)
        matched = next(
            (
                position
                for position, existing in enumerate(layouts)
                if existing.name == name
            ),
            None,
        )
        if matched is not None:
            kept_id = str(layouts[matched].layout_id or "").strip()
            placed_id = kept_id or str(incoming.layout_id or "").strip()
            layouts[matched] = replace(incoming, name=name, layout_id=placed_id)
            selected = matched + 1
        else:
            used_ids = {str(existing.layout_id or "") for existing in layouts}
            placed_id = str(incoming.layout_id or "").strip()
            # 空 / 保留 id（``default`` 是 Style 自身）/ 已占用 → 改发新 id。
            # 改发后落位 id 不再是出厂 id，下方也不动隐藏清单——否则 ensure
            # 会把工程里仍隐藏的同 id 出厂预设补种回来。
            if not placed_id or placed_id == "default" or placed_id in used_ids:
                placed_id = f"layout-{uuid4().hex}"
            layouts.append(replace(incoming, name=name, layout_id=placed_id))
            selected = len(layouts)
        layouts[selected - 1] = materialize_independent_layout(
            style, layouts[selected - 1]
        )
        changes: dict = {"layouts": layouts}
        removed_hidden = [
            value
            for value in style.hidden_builtin_layout_ids
            if value != placed_id
        ]
        if (
            placed_id in _BUILTIN_LAYOUT_PRESET_IDS
            and len(removed_hidden) != len(style.hidden_builtin_layout_ids)
        ):
            changes["hidden_builtin_layout_ids"] = removed_hidden
        return changes, selected


class TitleOverlaysController:
    """Apply per-entry title-overlay edits, preserving per-character role labels."""

    @staticmethod
    def current(style: Style, index: int = 0) -> TitleOverlay:
        overlays = style.title_overlays
        if 0 <= index < len(overlays):
            return overlays[index]
        return TitleOverlay()

    @staticmethod
    def next_entry_name(overlays: list[TitleOverlay]) -> str:
        """生成不与现有条目重名的「标题 N」。"""
        existing = {str(overlay.name).strip() for overlay in overlays}
        number = len(overlays) + 1
        name = f"标题 {number}"
        while name in existing:
            number += 1
            name = f"标题 {number}"
        return name

    def update(self, style: Style, index: int, changes: dict) -> Style:
        overlays = list(style.title_overlays)
        if not 0 <= index < len(overlays):
            return style
        title = overlays[index]
        normalized = dict(changes)
        if "name" in normalized:
            name = str(normalized["name"]).strip()
            normalized["name"] = name or title.name
        if "text_template" in normalized:
            new_text = str(normalized["text_template"])
            normalized["text_template"] = new_text
            normalized["char_role_labels"] = migrate_title_char_role_labels(
                title.text_template,
                title.char_role_labels,
                new_text,
            )
            # 导唱符与角色标签同一套字符对位迁移：改字后只有在新旧文字里
            # 都存活的字符保得住自己的图片 / 行前符号。
            normalized["guide_symbols"], normalized["inline_guide_symbols"] = (
                migrate_title_guide_symbols(
                    title.text_template,
                    title.guide_symbols,
                    title.inline_guide_symbols,
                    new_text,
                )
            )
            if title.row_styles:
                rows = migrate_title_rows(title.text_template, title.row_styles, new_text)
                title = with_title_rows(replace(title, text_template=new_text), rows)
        if (
            "show_mode" in normalized
            and normalized["show_mode"] not in TITLE_SHOW_MODES
        ):
            normalized["show_mode"] = "whole"
        overlays[index] = replace(title, **normalized)
        return replace(style, title_overlays=overlays)

    def add_changes(
        self, style: Style, defaults: Optional[TitleOverlay] = None
    ) -> tuple[dict, int]:
        overlays = list(style.title_overlays)
        # 新条目默认独立；默认值来源若带了某条目的标识，不能沿用（会重号）。
        entry = replace(
            defaults if defaults is not None else TitleOverlay(),
            name=self.next_entry_name(overlays),
            title_id="",
            time_source_id=None,
        )
        overlays.append(entry)
        return {"title_overlays": overlays}, len(overlays) - 1

    def delete_changes(self, style: Style, index: int) -> dict:
        overlays = list(style.title_overlays)
        if 0 <= index < len(overlays):
            removed = overlays.pop(index)
            if removed.title_id:
                # 直接跟随被删条目的标题：先把当前生效的时间固化回自身再
                # 解除引用，删除前后画面不变；间接跟随者仍跟随这些条目。
                overlays = [
                    replace(
                        overlay,
                        **title_timing_changes(style, overlay),
                        time_source_id=None,
                    )
                    if overlay.time_source_id == removed.title_id
                    else overlay
                    for overlay in overlays
                ]
        return {"title_overlays": overlays}

    @staticmethod
    def time_source_candidates(style: Style, index: int) -> list[int]:
        """可作为第 ``index`` 条时间来源的条目下标（排除自身与会成环的条目）。"""
        overlays = style.title_overlays
        if not 0 <= index < len(overlays):
            return []
        target = overlays[index]
        result: list[int] = []
        for candidate_index, candidate in enumerate(overlays):
            if candidate_index == index:
                continue
            if target.title_id and _follows(style, candidate, target.title_id):
                continue
            result.append(candidate_index)
        return result

    @staticmethod
    def time_source_index(style: Style, index: int) -> Optional[int]:
        """第 ``index`` 条直接跟随的条目下标；独立或引用悬空时为 ``None``。"""
        overlays = style.title_overlays
        if not 0 <= index < len(overlays):
            return None
        source_id = overlays[index].time_source_id
        if not source_id:
            return None
        for candidate_index, candidate in enumerate(overlays):
            if candidate.title_id == source_id and candidate_index != index:
                return candidate_index
        return None

    def set_time_source(
        self, style: Style, index: int, source_index: Optional[int]
    ) -> Style:
        """让第 ``index`` 条跟随 ``source_index`` 的出入场时间（``None`` = 独立）。

        取消跟随时把当前生效的时间固化回本条目，接着在同步过的值上编辑；
        来源还没有标识时在这里分配。会成环的选择被忽略。
        """
        overlays = list(style.title_overlays)
        if not 0 <= index < len(overlays):
            return style
        title = overlays[index]
        if source_index is None:
            if not title.time_source_id:
                return style
            overlays[index] = replace(
                title, **title_timing_changes(style, title), time_source_id=None
            )
            return replace(style, title_overlays=overlays)
        if source_index not in self.time_source_candidates(style, index):
            return style
        source = overlays[source_index]
        if not source.title_id:
            source = replace(source, title_id=new_title_id())
            overlays[source_index] = source
        if not title.title_id:
            # 目标也补标识，后续排除「跟随自己的条目」不依赖下标。
            title = replace(title, title_id=new_title_id())
        overlays[index] = replace(title, time_source_id=source.title_id)
        return replace(style, title_overlays=overlays)


def _follows(style: Style, overlay: TitleOverlay, title_id: str) -> bool:
    """``overlay`` 是否（直接或间接）跟随 ``title_id`` 的出入场时间。"""
    by_id = {item.title_id: item for item in style.title_overlays if item.title_id}
    current = overlay
    seen: set[int] = {id(overlay)}
    while current.time_source_id:
        if current.time_source_id == title_id:
            return True
        current = by_id.get(current.time_source_id)
        if current is None or id(current) in seen:
            return False
        seen.add(id(current))
    return False
