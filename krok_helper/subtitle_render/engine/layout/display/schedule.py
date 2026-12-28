"""Projection of resolved subtitle display windows into stable schedules."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from krok_helper.subtitle_render.engine.layout.layout_context import (
    current_roll_shift_ms,
)
from typing import Protocol

from krok_helper.subtitle_render.engine.layout.line.style import (
    line_transition_ms,
    line_end_ms,
    line_start_ms,
    style_for_line,
    style_for_line_display_window,
)
from krok_helper.subtitle_render.engine.layout.display.signal import (
    signal_host_lead_map,
    volume_prefixes,
)
from krok_helper.subtitle_render.engine.guide.semantics import render_line_with_guide_symbols
from krok_helper.subtitle_render.engine.role_effects import role_runs
from krok_helper.subtitle_render.engine.layout.page.placement import (
    LineVisualBand,
    bands_share_layout_axis,
)
from krok_helper.subtitle_render.engine.timing.timeline import (
    DisplayLine,
    apply_display_overrides,
)
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import TimingTrack


DisplayWindows = dict[int, tuple[int, int]]
DisplaySchedule = dict[int, tuple[int, int, int]]
SyncCollisionBands = dict[int, tuple[LineVisualBand, float]]
"""Per-line static ink geometry keyed by position in the display-line list."""


def collision_time_window_name(style: Style) -> str:
    """Return the collision window convention this style's guard runs on."""

    return "stable" if style.allow_entry_exit_animation_overlap else "display"


def display_line_static_collision_window(
    display_line: DisplayLine,
    style: Style,
) -> tuple[int, int]:
    """Return the non-animation interval used for page collisions."""

    line_style = style_for_line_display_window(
        style,
        display_line.line,
        display_line.display_start_ms,
        display_line.display_end_ms,
        volume_prefix_ms=display_line.volume_prefix_ms,
    )
    start = int(display_line.display_start_ms)
    end = int(display_line.display_end_ms)
    line = display_line.line
    entry = line_transition_ms(line_style, line, "entry")
    exit_ms = line_transition_ms(line_style, line, "exit")
    start += min(entry, max(line_start_ms(line) - start, 0))
    end -= min(exit_ms, max(end - line_end_ms(line), 0))
    return start, max(start, end)


def display_line_collision_time_window(
    display_line: DisplayLine,
    style: Style,
    *,
    time_window: str,
) -> tuple[int, int]:
    """Resolve the selected full-display or stable collision interval."""

    if time_window == "display":
        start = int(display_line.display_start_ms)
        end = int(display_line.display_end_ms)
        return start, max(start, end)
    if time_window != "stable":
        raise ValueError(f"Unsupported collision time window: {time_window}")
    return display_line_static_collision_window(display_line, style)


class DisplayLinesResolver(Protocol):
    def __call__(
        self,
        track: TimingTrack,
        style: Style,
        *,
        logical_w: int | None = None,
        logical_h: int | None = None,
    ) -> list[DisplayLine]: ...


@dataclass(frozen=True)
class DisplayScheduleResolvers:
    """Capabilities required to project a style's resolved display lines."""

    display_lines: DisplayLinesResolver


def uses_page_schedule(track: TimingTrack, style: Style) -> bool:
    """旧单行模式下，带装饰的单行分页也需要按页避让。"""
    if style.dual_line_layout:
        return True
    if style.vertical or style.allow_inter_page_line_overlap or track.page_plan is None:
        return False
    pages = [page for section in track.page_plan.sections for page in section.pages]
    if len(pages) < 2 or any(page.line_count != 1 for page in pages):
        return False
    return any(
        run.effect.image_path
        for line in track.lines if not line.is_blank
        for run in role_runs(render_line_with_guide_symbols(line), style_for_line(style, line))
    )

def single_line_display_windows(
    track: TimingTrack,
    style: Style,
) -> DisplayWindows:
    """Resolve display windows for renderable lines in single-line mode."""
    windows: DisplayWindows = {}
    lead = max(style.line_lead_in_ms, 0)
    tail = max(style.line_tail_ms, 0)
    # 宿主行并集 + 逐行提前量（特效行开关下两模块宿主行可不同）。
    signal_leads = signal_host_lead_map(track, style)
    prefixes = volume_prefixes(track, style)
    for index, line in enumerate(track.lines):
        if line.is_blank or not line.chars:
            continue
        line_lead = (
            max(lead + prefixes.get(index, 0), signal_leads.get(index, 0))
            if signal_leads is not None
            else lead
        )
        # 前黑开启时显示坐标 0 = track -偏移；入场窗口允许伸进前黑区间。
        display_start = max(
            line_start_ms(line) - line_lead, -current_roll_shift_ms()
        )
        display_end = line_end_ms(line) + tail
        windows[index] = apply_display_overrides(line, display_start, display_end)
    return windows


def display_windows_from_items(
    track: TimingTrack,
    items: Iterable[DisplayLine],
) -> DisplayWindows:
    """Project resolved dual-line items to source-line display windows."""
    index_of = {id(line): index for index, line in enumerate(track.lines)}
    return {
        index_of[id(item.line)]: (
            int(item.display_start_ms),
            int(item.display_end_ms),
        )
        for item in items
        if id(item.line) in index_of
    }


def display_schedule_from_items(
    track: TimingTrack,
    items: Iterable[DisplayLine],
) -> DisplaySchedule:
    """Project resolved dual-line items to source-line lane/window schedules."""
    index_of = {id(line): index for index, line in enumerate(track.lines)}
    schedule: DisplaySchedule = {}
    for item in items:
        if id(item.line) not in index_of:
            continue
        end = int(item.display_end_ms)
        if item.takeover_end_ms is not None:
            # 「吃掉走字时长」的渲染期顶掉：手工消失时刻保持原值，仅在
            # 渲染调度处截断可见终点。CPU 布局计划与 GPU IR 都经由本投影，
            # 两条后端自动一致；轨道视图（display_windows_from_items）
            # 不读本字段，时间数据与编辑器不受影响。
            end = min(end, int(item.takeover_end_ms))
        schedule[index_of[id(item.line)]] = (
            int(item.lane),
            int(item.display_start_ms),
            end,
        )
    return schedule


def single_line_display_schedule(
    track: TimingTrack,
    style: Style,
) -> DisplaySchedule:
    return {
        index: (0, start, end)
        for index, (start, end) in single_line_display_windows(track, style).items()
    }


def single_visible_display_line(
    track: TimingTrack,
    t_ms: int,
    style: Style,
) -> DisplayLine | None:
    """Select the live line, or the latest lead/tail line, in single-line mode."""

    best_live: DisplayLine | None = None
    best_lead_or_tail: DisplayLine | None = None
    lead = max(style.line_lead_in_ms, 0)
    tail = max(style.line_tail_ms, 0)
    # 宿主行并集 + 逐行提前量（特效行开关下两模块宿主行可不同）。
    signal_leads = signal_host_lead_map(track, style)
    prefixes = volume_prefixes(track, style)
    for index, line in enumerate(track.lines):
        if line.is_blank or not line.chars:
            continue
        line_lead = (
            max(lead + prefixes.get(index, 0), signal_leads.get(index, 0))
            if signal_leads is not None
            else lead
        )
        sing_start = line_start_ms(line)
        sing_end = line_end_ms(line)
        display_start = max(sing_start - line_lead, -current_roll_shift_ms())
        display_end = sing_end + tail
        display_start, display_end = apply_display_overrides(
            line,
            display_start,
            display_end,
        )
        display_line = DisplayLine(
            line=line,
            lane=0,
            display_start_ms=display_start,
            display_end_ms=display_end,
            volume_prefix_ms=prefixes.get(index, 0),
        )
        if sing_start <= t_ms < sing_end:
            if best_live is None or sing_start >= line_start_ms(best_live.line):
                best_live = display_line
        elif display_start <= t_ms < display_end:
            if (
                best_lead_or_tail is None
                or sing_start >= line_start_ms(best_lead_or_tail.line)
            ):
                best_lead_or_tail = display_line
    return best_live or best_lead_or_tail


def resolve_display_windows(
    track: TimingTrack,
    style: Style,
    resolvers: DisplayScheduleResolvers,
    *,
    logical_w: int | None = None,
    logical_h: int | None = None,
) -> DisplayWindows:
    """Project either dual-line resolution or single-line authored windows."""

    if not uses_page_schedule(track, style):
        return single_line_display_windows(track, style)
    items = resolvers.display_lines(
        track,
        style,
        logical_w=logical_w,
        logical_h=logical_h,
    )
    return display_windows_from_items(track, items)


def resolve_display_schedule(
    track: TimingTrack,
    style: Style,
    resolvers: DisplayScheduleResolvers,
    *,
    logical_w: int | None = None,
    logical_h: int | None = None,
) -> DisplaySchedule:
    """Project line lanes and windows without knowing the render backend."""

    if not uses_page_schedule(track, style):
        return single_line_display_schedule(track, style)
    items = resolvers.display_lines(
        track,
        style,
        logical_w=logical_w,
        logical_h=logical_h,
    )
    return display_schedule_from_items(track, items)


def resolve_visible_display_lines(
    track: TimingTrack,
    t_ms: int,
    style: Style,
    resolvers: DisplayScheduleResolvers,
    *,
    logical_w: int | None = None,
    logical_h: int | None = None,
) -> list[DisplayLine]:
    """Return visible display lines through one single/dual-line boundary."""

    if not uses_page_schedule(track, style):
        display_line = single_visible_display_line(track, t_ms, style)
        return [] if display_line is None else [display_line]
    return [
        item
        for item in resolvers.display_lines(
            track,
            style,
            logical_w=logical_w,
            logical_h=logical_h,
        )
        if item.display_start_ms <= t_ms < item.display_end_ms
    ]


def extend_page_display_boundary(
    display_lines: list[DisplayLine],
    indices: tuple[int, ...],
    *,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> list[DisplayLine]:
    """Extend automatic page members toward a shared display boundary."""

    changed = list(display_lines)
    for index in indices:
        item = changed[index]
        changed[index] = replace(
            item,
            display_start_ms=(
                item.display_start_ms
                if start_ms is None
                else min(int(item.display_start_ms), int(start_ms))
            ),
            display_end_ms=(
                item.display_end_ms
                if end_ms is None
                else max(int(item.display_end_ms), int(end_ms))
            ),
        )
    return changed


def _entry_floor_ms(
    resolved: list[DisplayLine],
    index: int,
    page_id: tuple[int, int],
    style: Style,
    collision_bands: SyncCollisionBands | None,
    time_window: str,
) -> int | None:
    """Earliest entry for one line that leaves every earlier page untouched.

    Synchronization may only spend room that is already free.  The floor is the
    same separation the collision guard would demand -- an earlier page's
    resolved exit plus ``IntervalTime`` at a shared visual row -- so a page
    that cannot reach its shared entry instant stops here instead of buying the
    difference from the previous line's exit.  与守卫同一「严格视觉行」口径：
    布局轴墨迹带相叠即同轨；行位号（lane）仅在无实测几何时作回退判据。
    """

    incoming = resolved[index]
    lane_gap = max(int(style.line_lane_gap_ms), 0)

    def band_of(position: int) -> LineVisualBand | None:
        if collision_bands is None:
            return None
        entry = collision_bands.get(position)
        return None if entry is None else entry[0]

    incoming_band = band_of(index)
    floor: int | None = None
    for other_index in range(index):
        other = resolved[other_index]
        if (int(other.section_index), int(other.page_index)) == page_id:
            continue
        other_band = band_of(other_index)
        if incoming_band is not None and other_band is not None:
            if not bands_share_layout_axis(incoming_band, other_band):
                # 不同视觉行：画面不可能相撞，不构成提前下界。
                continue
        elif int(other.lane) != int(incoming.lane):
            # 无实测几何时只有同行位是已知冲突；多假设会压制合法同步。
            continue
        candidate = (
            int(
                display_line_collision_time_window(
                    other, style, time_window=time_window
                )[1]
            )
            + lane_gap
        )
        if floor is None or candidate > floor:
            floor = candidate
    if floor is None:
        return None
    # The floor is expressed in collision-window time; shift it back onto the
    # display window the caller actually writes.
    collision_start = int(
        display_line_collision_time_window(
            incoming, style, time_window=time_window
        )[0]
    )
    return floor - (collision_start - int(incoming.display_start_ms))


def apply_constrained_page_sync(
    display_lines: list[DisplayLine],
    style: Style,
    *,
    collision_bands: SyncCollisionBands | None = None,
    enforce_inter_page_gap: bool = True,
) -> list[DisplayLine]:
    """Apply configured entry/ending synchronization within section bounds.

    Each automatic line extends toward its page's shared boundary as far as the
    neighbouring pages allow.  Entry synchronization is clamped up front against
    the earlier pages' resolved exits, so a page that cannot reach the shared
    instant simply stops at that limit; it never hands the collision guard an
    overdraft to settle out of a neighbour's window.  Ending synchronization
    stays guard-mediated: the extended line is itself the outgoing side there,
    so the guard already rolls its own grant back before touching anything else.
    """

    if not display_lines or not (style.sync_entry or style.sync_ending):
        return display_lines
    baseline = list(display_lines)
    page_order: list[tuple[int, int]] = []
    page_indices: dict[tuple[int, int], list[int]] = {}
    for index, item in enumerate(baseline):
        page_id = (int(item.section_index), int(item.page_index))
        if page_id not in page_indices:
            page_order.append(page_id)
            page_indices[page_id] = []
        page_indices[page_id].append(index)

    resolved = list(baseline)
    constrain_entry = bool(enforce_inter_page_gap) and not bool(
        style.allow_inter_page_line_overlap
    )
    time_window = collision_time_window_name(style)
    first_page_by_section: dict[int, tuple[int, int]] = {}
    last_page_by_section: dict[int, tuple[int, int]] = {}
    for page_id in page_order:
        section_index = page_id[0]
        first_page_by_section.setdefault(section_index, page_id)
        last_page_by_section[section_index] = page_id
    for page_id in page_order:
        indices = tuple(page_indices[page_id])
        sync_entry_here = style.sync_entry and (
            style.sync_each_page
            or first_page_by_section.get(page_id[0]) == page_id
        )
        sync_ending_here = style.sync_ending and (
            style.sync_each_page
            or last_page_by_section.get(page_id[0]) == page_id
        )
        if sync_entry_here:
            automatic = tuple(
                index
                for index in indices
                if resolved[index].line.display_start_override_ms is None
            )
            if automatic:
                page_target = min(
                    int(resolved[index].display_start_ms) for index in indices
                )
                for index in automatic:
                    floor = (
                        None
                        if not constrain_entry
                        else _entry_floor_ms(
                            resolved,
                            index,
                            page_id,
                            style,
                            collision_bands,
                            time_window,
                        )
                    )
                    resolved = extend_page_display_boundary(
                        resolved,
                        (index,),
                        start_ms=(
                            page_target
                            if floor is None
                            else max(page_target, floor)
                        ),
                    )

        if sync_ending_here:
            automatic = tuple(
                index
                for index in indices
                if resolved[index].line.display_end_override_ms is None
            )
            if automatic:
                page_target = max(
                    int(resolved[index].display_end_ms) for index in indices
                )
                resolved = extend_page_display_boundary(
                    resolved,
                    automatic,
                    end_ms=page_target,
                )
    return resolved


__all__ = [
    "DisplaySchedule",
    "SyncCollisionBands",
    "DisplayScheduleResolvers",
    "DisplayWindows",
    "apply_constrained_page_sync",
    "collision_time_window_name",
    "display_line_collision_time_window",
    "display_line_static_collision_window",
    "display_schedule_from_items",
    "display_windows_from_items",
    "extend_page_display_boundary",
    "resolve_display_schedule",
    "resolve_visible_display_lines",
    "resolve_display_windows",
    "single_line_display_schedule",
    "single_line_display_windows",
    "single_visible_display_line",
    "uses_page_schedule",
]
