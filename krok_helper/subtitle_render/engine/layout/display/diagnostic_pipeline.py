"""Backend-neutral editor timing diagnostics over measured display geometry.

The renderer supplies only measurement ports (collision bands, final display
lines and page translations). Every timing pass and diagnostic rule lives here
so Skia and the legacy Painter adapter report the same policy.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from krok_helper.messages import SourceMessage
from krok_helper.subtitle_render.domain.models import Style, style_for_track
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.engine.timing.timeline import (
    DisplayLine,
    compute_display_lines,
)
from ..line.style import auto_exit_reserve_ms, entry_animation_ms
from .diagnostics import (
    LayoutTimingDiagnostic,
    TimingCollisionAdjustment,
    build_force_bottom_diagnostics,
    build_page_shift_diagnostics,
    build_timing_window_diagnostics,
)
from .resolver import (
    AnimationGuardPorts,
    apply_animation_time_guard,
    display_line_compute_kwargs,
)
from .schedule import apply_constrained_page_sync
from .signal import (
    display_style_for_signal_window,
    signal_host_context,
    signal_host_lead_map,
    volume_prefixes,
)


@dataclass(frozen=True)
class DiagnosticGeometryPorts:
    """Renderer measurements bound to one canvas, track and effective style."""

    animation_guard: AnimationGuardPorts
    measure: Callable[[list[DisplayLine]], list]
    collision_pairs: Callable[[list[DisplayLine]], tuple[tuple[int, int], ...]]
    display_lines: Callable[[], list[DisplayLine]]
    page_offset_windows: Callable[[], dict[int, tuple]]


DiagnosticGeometryFactory = Callable[
    [int, int, TimingTrack, Style], DiagnosticGeometryPorts
]


def layout_timing_diagnostics(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    style: Style,
    geometry_for: DiagnosticGeometryFactory,
) -> list[LayoutTimingDiagnostic]:
    """Explain where the display timing passes moved or squeezed lines."""

    if not style.dual_line_layout:
        return []
    # 入口按轴解析（幂等兜底）：防重叠开关允许副轴覆盖，碰撞守卫与页偏移
    # 诊断必须按该轴生效样式判断；主轨 / 跟随副轨拿到原全局 style。
    style = style_for_track(style, track)
    # Every renderer consumes the layout plan built from this effective
    # signal-window style. Diagnostics must inspect the same display window.
    style = display_style_for_signal_window(style)
    collision_window_label = (
        SourceMessage("稳定主文字行盒")
        if style.allow_entry_exit_animation_overlap
        else SourceMessage("完整显示行盒")
    )
    logical_w = max(int(logical_w), 1)
    logical_h = max(int(logical_h), 1)
    base_kwargs = {
        **display_line_compute_kwargs(style),
        "sync_entry": False,
        "sync_ending": False,
        "auto_fill_section_time": False,
    }
    signal_heads = signal_host_context(track, style)
    if signal_heads is not None:
        base_kwargs["signal_head_indexes"] = signal_heads
        # 与渲染同一口径：逐行取实际挂载模块的信号提前量。
        base_kwargs["signal_lead_ms"] = signal_host_lead_map(track, style)
        base_kwargs["volume_prefixes_ms"] = volume_prefixes(track, style)
    ideal = compute_display_lines(
        track,
        **base_kwargs,
        adjust_same_position=False,
        dynamic_single_page_reflow=False,
        independent_line_entry=True,
    )
    synchronized = apply_constrained_page_sync(ideal, style)
    # 一份静态墨迹几何贯穿 ideal / guarded / final 三条派生线：几何与
    # 显示时间窗无关（key 是 track 行索引 + lane），重复测量纯属浪费。
    geometry = geometry_for(logical_w, logical_h, track, style)
    animation_candidate = apply_animation_time_guard(
        style,
        synchronized,
        geometry.animation_guard,
        enforce_inter_page_gap=False,
    )
    adjustments: list[TimingCollisionAdjustment] = []
    collision_guarded = apply_animation_time_guard(
        style,
        synchronized,
        geometry.animation_guard,
        enforce_inter_page_gap=not style.allow_inter_page_line_overlap,
        adjustments=adjustments,
    )
    final = geometry.display_lines()
    diagnostics = build_timing_window_diagnostics(
        track,
        style,
        ideal=ideal,
        synchronized=synchronized,
        animation_candidate=animation_candidate,
        final=final,
        adjustments=adjustments,
        entry_animation_ms_of=entry_animation_ms,
        auto_exit_reserve_ms_of=auto_exit_reserve_ms,
    )
    diagnostics.extend(
        build_force_bottom_diagnostics(
            track,
            style,
            collision_window_label=collision_window_label,
            before=collision_guarded,
            after=final,
            measured=geometry.measure(collision_guarded),
            collision_pairs=geometry.collision_pairs(collision_guarded),
        )
    )

    offset_windows = geometry.page_offset_windows()
    track_index_of = {id(line): index for index, line in enumerate(track.lines)}
    page_offsets: dict[tuple[int, int], float] = {}
    for item in final:
        track_index = track_index_of.get(id(item.line))
        if track_index is None:
            continue
        windows = offset_windows.get(track_index, ())
        offset = (
            float(windows[0][2] if style.vertical else windows[0][3])
            if windows
            else 0.0
        )
        page_offsets[(int(item.section_index), int(item.page_index))] = offset

    diagnostics.extend(
        build_page_shift_diagnostics(
            track,
            style,
            collision_window_label=collision_window_label,
            synchronized=synchronized,
            measured=geometry.measure(final),
            page_offsets=page_offsets,
        )
    )
    return diagnostics


__all__ = [
    "DiagnosticGeometryFactory",
    "DiagnosticGeometryPorts",
    "layout_timing_diagnostics",
]
