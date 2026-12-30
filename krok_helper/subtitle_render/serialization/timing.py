"""Persistence codec for subtitle timing, page-plan, animation, and guide values."""

from __future__ import annotations

import math
from typing import Optional

from krok_helper.subtitle_render.domain.effect_catalog import CELL_SINGING, CELL_TRANSITIONS
from krok_helper.subtitle_render.domain.role_effects import cell_values, line_cell_changes
from krok_helper.subtitle_render.domain.timing import (
    VISUAL_DIRECTION_DEFAULTS,
    VISUAL_EXIT_LABELS,
    ENTRY_CHARACTER_MOTION_LABELS,
    EXIT_CHARACTER_MOTION_LABELS,
    SING_FX_KINDS,
    ParticleSettings,
    extra_singing_particles,
    normalized_wind_direction,
    GuideSymbol,
    LineAnimationOverride,
    LinePostFilterOverride,
    SubtitleLoadingSettings,
    TrackPage,
    TrackPagePlan,
    TrackSection,
    post_filter_entry_from_dict,
    post_filter_entry_to_dict,
    post_filters_from_payload,
    post_filters_to_payload,
)


def subtitle_loading_settings_to_dict(
    settings: SubtitleLoadingSettings,
) -> dict[str, object]:
    return {
        "time_gap_section_enabled": bool(settings.time_gap_section_enabled),
        "section_gap_ms": max(int(settings.section_gap_ms), 0),
        "blank_line_section_enabled": bool(settings.blank_line_section_enabled),
        "blank_line_page_enabled": bool(settings.blank_line_page_enabled),
        "rows_per_page": max(1, min(int(settings.rows_per_page), 4)),
        "allocate_layout_by_actual_rows": bool(
            settings.allocate_layout_by_actual_rows
        ),
        "apply_sug_export_compensation": bool(settings.apply_sug_export_compensation),
        "keep_singer_label_text": bool(settings.keep_singer_label_text),
        "sug_singer_guide_each_line": bool(settings.sug_singer_guide_each_line),
    }


def subtitle_loading_settings_from_dict(value: object) -> SubtitleLoadingSettings:
    defaults = SubtitleLoadingSettings()
    if not isinstance(value, dict):
        return defaults
    try:
        gap = max(int(value.get("section_gap_ms", defaults.section_gap_ms)), 0)
    except (TypeError, ValueError):
        gap = defaults.section_gap_ms
    try:
        rows = max(1, min(int(value.get("rows_per_page", defaults.rows_per_page)), 4))
    except (TypeError, ValueError):
        rows = defaults.rows_per_page
    return SubtitleLoadingSettings(
        time_gap_section_enabled=bool(
            value.get("time_gap_section_enabled", defaults.time_gap_section_enabled)
        ),
        section_gap_ms=gap,
        blank_line_section_enabled=bool(
            value.get("blank_line_section_enabled", defaults.blank_line_section_enabled)
        ),
        blank_line_page_enabled=bool(
            value.get("blank_line_page_enabled", defaults.blank_line_page_enabled)
        ),
        rows_per_page=rows,
        allocate_layout_by_actual_rows=bool(
            value.get(
                "allocate_layout_by_actual_rows",
                defaults.allocate_layout_by_actual_rows,
            )
        ),
        apply_sug_export_compensation=bool(
            value.get(
                "apply_sug_export_compensation",
                defaults.apply_sug_export_compensation,
            )
        ),
        keep_singer_label_text=bool(
            value.get("keep_singer_label_text", defaults.keep_singer_label_text)
        ),
        sug_singer_guide_each_line=bool(
            value.get("sug_singer_guide_each_line", defaults.sug_singer_guide_each_line)
        ),
    )


def track_page_plan_to_dict(plan: Optional[TrackPagePlan]) -> Optional[dict[str, object]]:
    if plan is None:
        return None
    return {
        "sections": [
            {
                "pages": [
                    {
                        "line_count": max(1, min(int(page.line_count), 8)),
                        "layout_id": str(page.layout_id or "default"),
                    }
                    for page in section.pages
                    if int(page.line_count) > 0
                ]
            }
            for section in plan.sections
            if any(int(page.line_count) > 0 for page in section.pages)
        ]
    }


def track_page_plan_from_dict(value: object) -> Optional[TrackPagePlan]:
    if not isinstance(value, dict) or not isinstance(value.get("sections"), list):
        return None
    sections: list[TrackSection] = []
    for raw_section in value["sections"]:
        if not isinstance(raw_section, dict) or not isinstance(
            raw_section.get("pages"), list
        ):
            continue
        pages: list[TrackPage] = []
        for raw_page in raw_section["pages"]:
            if not isinstance(raw_page, dict):
                continue
            try:
                count = int(raw_page.get("line_count", 0))
            except (TypeError, ValueError):
                continue
            if count <= 0:
                continue
            pages.append(
                TrackPage(
                    line_count=max(1, min(count, 8)),
                    layout_id=str(raw_page.get("layout_id") or "default"),
                )
            )
        if pages:
            sections.append(TrackSection(pages=pages))
    return TrackPagePlan(sections=sections)


def line_post_filter_override_to_dict(override: Optional[LinePostFilterOverride]) -> Optional[dict]:
    """按行保存明确的关闭或整组滤镜；空值继续继承全局。

    ``filters`` 是权威键；同时把第一个启用的滤镜按旧格式镜像出来，旧版本
    打开新工程时至少保住这一个（读取端优先采用 ``filters``）。
    """
    if override is None:
        return None
    first = next((entry for entry in override.filters if entry.enabled), None)
    data: dict = {"filters": post_filters_to_payload(override.filters)}
    if first is None:
        data["kind"] = "none"
    else:
        legacy = post_filter_entry_to_dict(first)
        legacy.pop("enabled")
        data.update(legacy)
    return data


def line_post_filter_override_from_dict(value: object) -> Optional[LinePostFilterOverride]:
    """按全局目录校验稳定 ID；缺失和未知 ID 不会在旧工程里意外启用滤镜。"""
    if not isinstance(value, dict):
        return None
    if isinstance(value.get("filters"), list):
        return LinePostFilterOverride(filters=post_filters_from_payload(value["filters"]))
    kind = value.get("kind")
    if kind == "none":
        return LinePostFilterOverride()
    entry = post_filter_entry_from_dict(value)
    if entry is None:
        return None
    return LinePostFilterOverride(filters=(entry,))


def line_animation_override_to_dict(
    override: Optional[LineAnimationOverride],
) -> Optional[dict[str, object]]:
    if override is None:
        return None
    data: dict[str, object] = {
        "entry_anim": override.entry_anim,
        "entry_duration_ms": max(int(override.entry_duration_ms), 0),
        "exit_anim": override.exit_anim,
        "exit_duration_ms": max(int(override.exit_duration_ms), 0),
    }
    # inherit 不落盘：它不带信息，而且没用这个功能的项目重新保存后文件不该平白多
    # 出一个键（读回时缺键本来就按 inherit 处理）。
    for key, value in line_cell_changes(override).items():
        if value != getattr(LineAnimationOverride, key):
            data[key] = value
    if override.karaoke_anim != "inherit":
        karaoke = override.karaoke_anim
        legacy_scanline = karaoke in {
            "scanline", "utopia_scanline", "zoom_pulse_scanline",
        }
        if legacy_scanline:
            karaoke = {
                "scanline": "none",
                "utopia_scanline": "utopia",
                "zoom_pulse_scanline": "zoom_pulse",
            }[karaoke]
        data["karaoke_anim"] = karaoke
    for name, default in VISUAL_DIRECTION_DEFAULTS.items():
        direction = getattr(override, name)
        if direction is not None:
            data[name] = normalized_wind_direction(direction, default)
    if override.sing_fx != "inherit":
        data["sing_fx"] = override.sing_fx
        if override.sing_fx_extra:
            data["sing_fx_extra"] = list(override.sing_fx_extra)
        if override.particle_settings is not None:
            data["particle_settings"] = dict(vars(override.particle_settings))
    if override.karaoke_stroke_flash is not None:
        data["karaoke_stroke_flash"] = override.karaoke_stroke_flash
    # 新格式在改了唱字动画时显式落盘（含 None），以区分「显式继承」与
    # 旧格式缺键；纯入退场覆盖不写空键，避免旧测试/旧文件多出噪声。
    scanline_value = (
        True
        if (
            override.scanline_enabled is None
            and override.karaoke_anim
            in {"scanline", "utopia_scanline", "zoom_pulse_scanline"}
        )
        else override.scanline_enabled
    )
    if scanline_value is not None or override.karaoke_anim != "inherit":
        data["scanline_enabled"] = scanline_value
    return data


def line_animation_override_from_dict(value: object) -> Optional[LineAnimationOverride]:
    if not isinstance(value, dict):
        return None
    entry = value.get("entry_anim")
    exit_ = value.get("exit_anim")
    # 已移除的动画沿用全局样式的淡入淡出默认值，保留同一行的其他覆盖项。
    removed = ("spectrum_rebuild", "koi_swim")
    if entry in removed:
        entry = "fade"
    if exit_ in removed:
        exit_ = "fade"
    valid_entry = {
        *CELL_TRANSITIONS, *ENTRY_CHARACTER_MOTION_LABELS, *VISUAL_EXIT_LABELS,
        "inherit", "none", "fade", "slide_in", "rise", "pudding_bounce", "char_fade", "char_drip", "spin_flip", "utopia", "noise",
        "tracking_in", "wave_in", "stretch_in", "glow_in", "assemble_in", "sparkle", "ripple", "note", "heart", "petal", "snow", "snow_solid", "flame", "feather", "lightning", "random_zoom",
    }
    valid_exit = {
        *CELL_TRANSITIONS, *EXIT_CHARACTER_MOTION_LABELS, *VISUAL_EXIT_LABELS,
        "inherit", "none", "fade", "slide_out", "rise", "pudding_bounce", "char_fade", "char_drip", "spin_flip", "utopia", "noise",
        "scatter_out", "converge_out", "stretch_out", "glow_out", "dissolve_out", "sparkle", "ripple", "note", "heart", "petal", "snow", "snow_solid", "flame", "feather", "lightning", "random_zoom",
    }
    if entry not in valid_entry or exit_ not in valid_exit:
        return None

    def duration(key: str, fallback: int) -> int:
        try:
            return max(int(value.get(key, fallback)), 0)
        except (TypeError, ValueError):
            return fallback

    karaoke = value.get("karaoke_anim")
    if karaoke not in {
        "inherit", "none", "no_wipe", "utopia", "scanline", "utopia_scanline",
        "zoom_pulse", "zoom_pulse_scanline", "pudding_sing", *CELL_SINGING
    }:
        # 旧项目没有这一项，按继承处理——渲染结果与加这个字段之前一致。
        karaoke = "inherit"
    legacy_scanline = karaoke in {
        "scanline", "utopia_scanline", "zoom_pulse_scanline",
    }
    if legacy_scanline:
        karaoke = {
            "scanline": "none",
            "utopia_scanline": "utopia",
            "zoom_pulse_scanline": "zoom_pulse",
        }[karaoke]
    has_scanline_field = "scanline_enabled" in value
    scanline_override = value.get("scanline_enabled")
    if has_scanline_field:
        scanline_override = (
            scanline_override if isinstance(scanline_override, bool) else None
        )
    elif legacy_scanline:
        scanline_override = True
    elif karaoke != "inherit":
        # 旧逐行选择了非扫字线档位：显式关闭；若全局本来也没开扫字线，
        # project load 会改回继承，让以后打开总开关能正常生效。
        scanline_override = False
    else:
        scanline_override = None
    sing_fx = value.get("sing_fx")
    if not isinstance(sing_fx, str) or (sing_fx != "inherit" and sing_fx not in SING_FX_KINDS):
        sing_fx = "inherit"
    stroke_flash = value.get("karaoke_stroke_flash")
    if not isinstance(stroke_flash, bool):
        stroke_flash = None
    return LineAnimationOverride(
        entry_anim=entry,
        entry_duration_ms=duration("entry_duration_ms", 300),
        exit_anim=exit_,
        exit_duration_ms=duration("exit_duration_ms", 300),
        # 没有记录方向的旧歌词行，继续跟随各自的全局方向。
        **{
            name: normalized_wind_direction(value[name], default)
            for name, default in VISUAL_DIRECTION_DEFAULTS.items()
            if value.get(name) is not None
        },
        karaoke_anim=karaoke,
        sing_fx=sing_fx,
        sing_fx_extra=extra_singing_particles(value.get("sing_fx_extra"), sing_fx),
        particle_settings=ParticleSettings.from_dict(value.get("particle_settings")),
        karaoke_stroke_flash=stroke_flash,
        scanline_enabled=scanline_override,
        scanline_legacy=bool(not has_scanline_field and karaoke != "inherit"),
        **cell_values(value),
    )


def guide_symbol_to_dict(symbol: Optional[GuideSymbol]) -> Optional[dict[str, object]]:
    if symbol is None:
        return None
    data: dict[str, object] = {
        "name": symbol.name,
        "path_commands": [list(command) for command in symbol.path_commands],
        "units_per_em": max(int(symbol.units_per_em), 1),
        "advance_width": max(float(symbol.advance_width), 0.0),
        "duration_ms": max(int(symbol.duration_ms), 0),
        "count": max(int(symbol.count), 1),
        "role_label": symbol.role_label or None,
        "role_labels": [label or None for label in symbol.role_labels],
        "replacement_prefix": list(symbol.replacement_prefix),
    }
    if symbol.replacement_anchor:
        data["replacement_anchor"] = list(symbol.replacement_anchor)
    bitmap = symbol.kind != "vector" or symbol.bitmap_before_path
    if (bitmap or symbol.bitmap_zoom_percent != 100 or symbol.bitmap_margin_left_px
            or symbol.bitmap_margin_right_px or symbol.bitmap_margin_bottom_px):
        data.update(
            bitmap_zoom_percent=max(int(symbol.bitmap_zoom_percent), 1),
            bitmap_margin_left_px=int(symbol.bitmap_margin_left_px),
            bitmap_margin_right_px=int(symbol.bitmap_margin_right_px),
            bitmap_margin_bottom_px=int(symbol.bitmap_margin_bottom_px),
        )
    if bitmap:
        data.update(
            {
                "kind": symbol.kind,
                "bitmap_before_path": symbol.bitmap_before_path,
                "bitmap_after_path": symbol.bitmap_after_path,
                "bitmap_fix_size": bool(symbol.bitmap_fix_size),
                "bitmap_no_decor": bool(symbol.bitmap_no_decor),
                "bitmap_force_wipe_decor": bool(symbol.bitmap_force_wipe_decor),
                "prefix_timing": symbol.prefix_timing,
            }
        )
        if symbol.bitmap_after_transparent:
            data["bitmap_after_transparent"] = True
    elif symbol.prefix_timing != "pre_roll":
        data["prefix_timing"] = symbol.prefix_timing
    return data


def guide_symbol_from_dict(value: object) -> Optional[GuideSymbol]:
    if not isinstance(value, dict):
        return None
    kind = str(value.get("kind") or "vector")
    if kind not in {"vector", "bitmap"}:
        kind = "vector"
    raw_commands = value.get("path_commands")
    if not isinstance(raw_commands, list):
        if kind != "bitmap":
            return None
        raw_commands = []
    before_path = str(value.get("bitmap_before_path") or "").strip() or None
    after_path = str(value.get("bitmap_after_path") or "").strip() or None
    if kind == "bitmap" and before_path is None and after_path is None:
        return None
    commands: list[tuple[object, ...]] = []
    expected_lengths = {"M": 3, "L": 3, "C": 7, "Q": 5, "Z": 1}
    try:
        for raw in raw_commands:
            if not isinstance(raw, (list, tuple)) or not raw:
                return None
            command_kind = str(raw[0]).upper()
            if len(raw) != expected_lengths.get(command_kind, -1):
                return None
            values = [float(item) for item in raw[1:]]
            # NaN/∞ 会穿进渲染 IR 的 JSON（"illegal number"）并让两条后端
            # 的路径几何同时失效，反序列化阶段直接整符丢弃。
            if not all(math.isfinite(value) for value in values):
                return None
            commands.append((command_kind, *values))
        units_per_em = max(int(value.get("units_per_em", 1000)), 1)
        advance_width = max(float(value.get("advance_width", units_per_em)), 0.0)
        duration_ms = max(int(value.get("duration_ms", 1000)), 0)
        count = max(int(value.get("count", 1)), 1)
        zoom_percent = max(int(value.get("bitmap_zoom_percent", 100)), 1)
        margin_left = int(value.get("bitmap_margin_left_px", 0))
        margin_right = int(value.get("bitmap_margin_right_px", 0))
        margin_bottom = int(value.get("bitmap_margin_bottom_px", 0))
    except (TypeError, ValueError):
        return None
    if kind == "vector" and not commands:
        return None
    prefix_timing = str(value.get("prefix_timing") or "pre_roll")
    if prefix_timing not in {"pre_roll", "anchored"}:
        prefix_timing = "pre_roll"
    role = value.get("role_label")
    raw_role_labels = value.get("role_labels")
    role_labels = (
        tuple(str(label).strip() or None if label else None for label in raw_role_labels[:count])
        if isinstance(raw_role_labels, list)
        else ()
    )
    raw_replacement_prefix = value.get("replacement_prefix")
    replacement_prefix = (
        tuple(str(text) for text in raw_replacement_prefix if str(text))
        if isinstance(raw_replacement_prefix, list)
        else ()
    )
    raw_replacement_anchor = value.get("replacement_anchor")
    replacement_anchor = (
        tuple(str(text) for text in raw_replacement_anchor if str(text))
        if isinstance(raw_replacement_anchor, list)
        else ()
    )
    return GuideSymbol(
        name=str(value.get("name") or "导唱符"),
        path_commands=tuple(commands),
        units_per_em=units_per_em,
        advance_width=advance_width,
        duration_ms=duration_ms,
        count=count,
        role_label=str(role).strip() or None if role else None,
        role_labels=role_labels,
        replacement_prefix=replacement_prefix,
        replacement_anchor=replacement_anchor,
        kind=kind,  # type: ignore[arg-type]
        bitmap_before_path=before_path,
        bitmap_after_path=after_path,
        bitmap_zoom_percent=zoom_percent,
        bitmap_fix_size=bool(value.get("bitmap_fix_size", False)),
        bitmap_no_decor=bool(value.get("bitmap_no_decor", False)),
        bitmap_force_wipe_decor=bool(value.get("bitmap_force_wipe_decor", False)),
        bitmap_after_transparent=bool(value.get("bitmap_after_transparent", False)),
        bitmap_margin_left_px=margin_left,
        bitmap_margin_right_px=margin_right,
        bitmap_margin_bottom_px=margin_bottom,
        prefix_timing=prefix_timing,  # type: ignore[arg-type]
    )
