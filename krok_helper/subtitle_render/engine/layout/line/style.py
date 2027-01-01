"""Frame-independent style semantics for one subtitle timing line."""

from __future__ import annotations

from dataclasses import replace
from typing import Callable, Literal

from krok_helper.subtitle_render.domain.effect_catalog import supports_role_override
from krok_helper.subtitle_render.engine.guide.semantics import render_line_with_guide_symbols
from krok_helper.subtitle_render.engine.role_effects import role_duration_ms
from krok_helper.subtitle_render.engine.layout.layout_context import _LAYOUT_PASS
from krok_helper.subtitle_render.engine.layout.display.section_edges import (
    apply_section_edge_animation,
    line_section_edge_flags,
)
from krok_helper.subtitle_render.engine.style.style_semantics import style_scheme_changes
from krok_helper.subtitle_render.domain.models import (
    LYRICS_LAYOUT_FIELDS,
    SCANLINE_GLOBAL_ROLE_KEY,
    Style,
    style_with_line_animation,
)
from krok_helper.subtitle_render.domain.timing import (
    TimingLine,
    timing_line_start_ms,
)


def line_start_ms(line: TimingLine) -> int:
    return timing_line_start_ms(line)


def line_end_ms(line: TimingLine) -> int:
    if line.end_ms is not None:
        return line.end_ms
    return line.chars[-1].start_ms + 1000 if line.chars else 0


def lane_count(style: Style) -> int:
    """Return the configured page row count; single-line mode always uses one."""
    if not style.dual_line_layout:
        return 1
    return max(len(style.line_alignments), 1)


def line_layout_index(style: Style, line: TimingLine) -> int:
    """The layout a line is drawn with. One that no longer exists means the default, 0."""
    index = int(getattr(line, "layout_index", 0) or 0)
    return index if 0 < index <= len(style.layouts) else 0


def layout_style_for_line(style: Style, line: TimingLine) -> Style:
    """Apply the layout definition referenced by one line to the base style."""
    index = line_layout_index(style, line)
    if not index:
        return style
    layout = style.layouts[index - 1]
    changes = {
        name: value
        for name in LYRICS_LAYOUT_FIELDS
        if (value := getattr(layout, name)) is not None
    }
    return replace(style, **changes)


def row_count_resolver(
    style: Style,
) -> Callable[[TimingLine], int] | None:
    """Build the timeline callback for per-layout page row counts."""
    if not style.layouts:
        return None
    return lambda line: lane_count(layout_style_for_line(style, line))


def bottom_align_resolver(
    style: Style,
) -> Callable[[TimingLine], bool] | None:
    if style.vertical:
        return None
    return lambda line: layout_style_for_line(style, line).line_y_position == "bottom"


def vertical_position_resolver(
    style: Style,
) -> Callable[[TimingLine], str] | None:
    if style.vertical:
        return None
    return lambda line: layout_style_for_line(style, line).line_y_position


def force_top_bottom_resolver(
    style: Style,
) -> Callable[[TimingLine], bool] | None:
    """单行底部页的「强制顶底(N3)」开关解析（页取页首行布局）。"""
    if style.vertical:
        return None
    return lambda line: layout_style_for_line(style, line).force_top_bottom_n3


def line_transition_ms(look: Style, line: TimingLine, phase: Literal["entry", "exit"]) -> int:
    """按最长的生效时长为一整行留位，各角色依然按自己的速度播放。"""
    kind = look.entry_anim if phase == "entry" else look.exit_anim
    duration = max(int(look.entry_lead_ms if phase == "entry" else look.exit_fade_ms), 0)
    inherited = 0 if kind == "none" else duration
    if look.vertical or not look.custom_style_schemes:
        return inherited
    override = line.animation_override
    if override and getattr(override, f"{phase}_anim") != "inherit":
        return inherited
    rendered = render_line_with_guide_symbols(line) if line.guide_symbol or line.inline_guide_symbols else line
    names = {char.role_label for char in rendered.chars if char.text.strip()}
    # 指定的音量柱配色角色可能不在正文里，只有实际挂载柱组的行需要为它留时间。
    hosts = getattr(_LAYOUT_PASS, "volume_hosts", None)
    if look.volume_enabled and (line.volume_head_override or (hosts and id(line) in hosts)):
        if look.volume_appearance_mode == "role":
            name = (look.volume_role_name or "").strip()
            if name in look.custom_style_schemes or name == SCANLINE_GLOBAL_ROLE_KEY:
                names.add(name)
        elif look.volume_appearance_mode == "custom":
            names.add(None)
    if not names:
        return inherited
    # 在整行上合成的转场始终需要自己的窗口。
    longest = 0 if supports_role_override(phase, kind) else inherited
    for name in names:
        scheme = look.custom_style_schemes.get(name) if name else None
        fx = scheme.role_effects if scheme else None
        if fx is None or getattr(fx, phase) == "inherit":
            longest = max(longest, inherited)
        else:
            longest = max(longest, role_duration_ms(look, fx, phase))
    return longest


def has_line_transition(look: Style, line: TimingLine, phase: Literal["entry", "exit"]) -> bool:
    return line_transition_ms(look, line, phase) > 0


def auto_entry_reserve_ms(style: Style, line: TimingLine) -> int:
    """Return the automatic pre-wipe reserve for this line's entry animation."""

    line_style = style_for_line(style, line)
    duration = entry_animation_ms(style, line)
    return min(duration, max(int(line_style.entry_anim_protect_ms), 0))


def auto_entry_reserve_resolver(style: Style) -> Callable[[TimingLine], int]:
    return lambda line: auto_entry_reserve_ms(style, line)


def auto_exit_reserve_ms(style: Style, line: TimingLine) -> int:
    """Keep a short automatic exit visible; explicit shorter values win."""

    line_style = style_for_line(style, line)
    duration = exit_animation_ms(style, line)
    return min(duration, max(int(line_style.exit_anim_protect_ms), 0))


def auto_exit_reserve_resolver(style: Style) -> Callable[[TimingLine], int]:
    return lambda line: auto_exit_reserve_ms(style, line)


def entry_animation_ms(style: Style, line: TimingLine) -> int:
    return line_transition_ms(style_for_line(style, line), line, "entry")


def entry_animation_resolver(style: Style) -> Callable[[TimingLine], int]:
    return lambda line: entry_animation_ms(style, line)


def exit_animation_ms(style: Style, line: TimingLine) -> int:
    return line_transition_ms(style_for_line(style, line), line, "exit")


def exit_animation_resolver(style: Style) -> Callable[[TimingLine], int]:
    return lambda line: exit_animation_ms(style, line)


def style_for_line(style: Style, line: TimingLine) -> Style:
    """Resolve layout, singer and animation overrides for one timing line."""
    cache = getattr(_LAYOUT_PASS, "line_styles", None)
    if cache is None:
        return _style_for_line_uncached(style, line)
    override = line.animation_override
    cache_key = (
        id(style),
        int(getattr(line, "layout_index", 0) or 0),
        line.singer_id,
        # 绘制样式缓存按滤镜整组区分，相邻行即使布局相同也能独立控制参数。
        line.post_filter_override,
        # LineAnimationOverride 是冻结值对象，包含各阶段参数和图片覆盖。
        override,
        # 反向走字可独立覆盖唱字特效；其余条件相同的正向/反向行不能共用样式缓存。
        bool(line.wipe_reverse),
        # 段首页/段尾页标记：同一 layout/歌手/覆盖组合下，处于段边缘页与
        # 不在的两行会解析出不同入退场动画，键里不带标记就会串缓存。
        line_section_edge_flags(line),
    )
    hit = cache.get(cache_key)
    if hit is not None:
        return hit
    resolved = _style_for_line_uncached(style, line)
    cache[cache_key] = resolved
    # The cache key contains id(style), so retain the owner for the pass.
    _LAYOUT_PASS.styles.append(style)
    return resolved


def look_style_for_line(style: Style, line: TimingLine) -> Style:
    """Layout and singer look of one line, before any animation is replaced."""
    layout_style = layout_style_for_line(style, line)
    if line.singer_id is not None:
        scheme = style.singer_style_overrides.get(line.singer_id)
        if scheme is not None:
            changes = style_scheme_changes(scheme)
            if changes:
                style = replace(style, **changes)
    return replace(
        style,
        **{name: getattr(layout_style, name) for name in LYRICS_LAYOUT_FIELDS},
    )


def _style_for_line_uncached(style: Style, line: TimingLine) -> Style:
    style = look_style_for_line(style, line)
    # 段边缘页替换先套（按各页一侧/两侧规则），手动逐行覆盖最后套——
    # 用户显式改过的行优先。
    style = apply_section_edge_animation(style, *line_section_edge_flags(line))
    return style_with_line_animation(style, line)


def style_for_line_display_window(
    style: Style,
    line: TimingLine,
    display_start_ms: int | None,
    display_end_ms: int | None,
    *, volume_prefix_ms: int = 0,
) -> Style:
    """Clamp line animation durations to its resolved display margins."""
    return clamp_line_animation_durations(
        style_for_line(style, line), line, display_start_ms, display_end_ms, volume_prefix_ms=volume_prefix_ms
    )


def clamp_line_animation_durations(
    line_style: Style,
    line: TimingLine,
    display_start_ms: int | None,
    display_end_ms: int | None,
    *, volume_prefix_ms: int = 0,
) -> Style:
    """渲染和时间轴提示共用有效时长，输入为已应用段首尾及逐行覆盖的样式。"""
    start = line_start_ms(line) if display_start_ms is None else int(display_start_ms)
    end = line_end_ms(line) if display_end_ms is None else int(display_end_ms)
    # Keep the authored entry animation anchored to singing whenever the
    # display start is manually overridden or squeezed into (or closer than
    # the authored animation to) the countdown, so the entry animation never
    # collapses to zero.
    sing_start = line_start_ms(line)
    countdown_start = sing_start - max(int(volume_prefix_ms), 0)
    entry_lead = max(int(line_style.entry_lead_ms), 0)
    entry_anchor = (
        countdown_start
        if (
            line.display_start_override_ms is None
            and volume_prefix_ms > 0
            and start <= countdown_start - entry_lead
        )
        else sing_start
    )
    entry_available = max(entry_anchor - start, 0)
    exit_available = max(end - line_end_ms(line), 0)
    return replace(
        line_style,
        entry_lead_ms=min(entry_lead, entry_available),
        exit_fade_ms=min(max(int(line_style.exit_fade_ms), 0), exit_available),
    )


__all__ = [
    "has_line_transition",
    "auto_entry_reserve_ms",
    "auto_entry_reserve_resolver",
    "auto_exit_reserve_ms",
    "auto_exit_reserve_resolver",
    "bottom_align_resolver",
    "clamp_line_animation_durations",
    "entry_animation_ms",
    "entry_animation_resolver",
    "exit_animation_ms",
    "exit_animation_resolver",
    "lane_count",
    "layout_style_for_line",
    "line_layout_index",
    "force_top_bottom_resolver",
    "line_end_ms",
    "line_start_ms",
    "row_count_resolver",
    "style_for_line",
    "style_for_line_display_window",
    "vertical_position_resolver",
]
