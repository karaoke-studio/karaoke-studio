"""Bind layout diagnostic policies to Painter geometry and scheduling ports."""

import krok_helper.subtitle_render.engine.painter as painter_impl
from krok_helper.messages import SourceMessage
from krok_helper.subtitle_render.engine.layout.display.schedule import (
    apply_constrained_page_sync,
)
from krok_helper.subtitle_render.engine.layout.display.resolver import (
    apply_animation_time_guard,
    display_line_compute_kwargs,
)
from krok_helper.subtitle_render.engine.layout.display.diagnostics import (
    LayoutMarginBox,
    LayoutMarginPorts,
    LayoutMarginWarning,
    LayoutTimingDiagnostic,
    TimingCollisionAdjustment,
    build_force_bottom_diagnostics,
    build_page_shift_diagnostics,
    build_timing_window_diagnostics,
    resolve_layout_margin_warnings,
)
from krok_helper.subtitle_render.engine.layout.line.style import (
    auto_exit_reserve_ms,
    entry_animation_ms,
    style_for_line,
)
from krok_helper.subtitle_render.engine.layout.display.signal import (
    display_style_for_signal_window,
    signal_host_context,
    signal_host_lead_map,
)
from krok_helper.subtitle_render.engine.timing.timeline import DisplayLine
from krok_helper.subtitle_render.domain.models import Style, style_for_track
from krok_helper.subtitle_render.domain.timing import TimingTrack
from .timeline_projection import (
    TimelineDisplay,
    timeline_display_for_style as resolve_timeline_display,
)


display_windows_for_style = painter_impl.display_windows_for_style


def timeline_display_for_style(
    track: TimingTrack,
    style: Style,
    *,
    logical_w: int | None = None,
    logical_h: int | None = None,
) -> TimelineDisplay:
    """Bind the editor projection to the same resolver as preview/export."""
    return resolve_timeline_display(
        track,
        style,
        display_lines=painter_impl.display_lines_for_style,
        logical_w=logical_w,
        logical_h=logical_h,
    )


def check_layout_margins(
    track: TimingTrack,
    style: Style,
    img_w: int,
) -> list[LayoutMarginWarning]:
    """Bind Painter measurement operations to the layout-owned margin policy."""

    def measure_line(
        source_track: TimingTrack,
        source_style: Style,
        display_line: DisplayLine,
        width: int,
    ) -> LayoutMarginBox:
        line_style = style_for_line(source_style, display_line.line)
        left, right = painter_impl.measure_display_line_horizontal_bounds(
            source_track,
            source_style,
            display_line,
            width,
        )
        return LayoutMarginBox(
            left=left,
            right=right,
            margin_left=line_style.horizontal_margin_px,
            margin_right=line_style.horizontal_margin_px,
        )

    ports = LayoutMarginPorts(
        resolve_display_lines=lambda source_track, source_style, width: (
            painter_impl.display_lines_for_style(
                source_track,
                source_style,
                logical_w=width,
            )
        ),
        measure_line=measure_line,
    )
    return resolve_layout_margin_warnings(track, style, img_w, ports=ports)


def layout_timing_diagnostics_for_style(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    style: Style,
) -> list[LayoutTimingDiagnostic]:
    """Bind Painter measurements to layout-owned diagnostic policies."""

    if not style.dual_line_layout:
        return []
    # 入口按轴解析（幂等兜底）：防重叠开关允许副轴覆盖，碰撞守卫与页偏移
    # 诊断必须按该轴生效样式判断；主轨 / 跟随副轨拿到原全局 style。
    style = style_for_track(style, track)
    # CPU and GPU both consume the layout plan built from this effective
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
    ideal = painter_impl.compute_display_lines(
        track,
        **base_kwargs,
        adjust_same_position=False,
        dynamic_single_page_reflow=False,
        independent_line_entry=True,
    )
    synchronized = apply_constrained_page_sync(ideal, style)
    # 一份静态墨迹几何贯穿 ideal / guarded / final 三条派生线：几何与
    # 显示时间窗无关（key 是 track 行索引 + lane），重复测量纯属浪费。
    geometry_cache = painter_impl.CollisionGeometryCache()
    animation_ports = painter_impl.animation_guard_ports_for_style(
        logical_w,
        logical_h,
        track,
        style,
        geometry_cache=geometry_cache,
    )
    animation_candidate = apply_animation_time_guard(
        style,
        synchronized,
        animation_ports,
        enforce_inter_page_gap=False,
    )
    adjustments: list[TimingCollisionAdjustment] = []
    collision_guarded = apply_animation_time_guard(
        style,
        synchronized,
        animation_ports,
        enforce_inter_page_gap=not style.allow_inter_page_line_overlap,
        adjustments=adjustments,
    )
    final = painter_impl.display_lines_for_style(
        track,
        style,
        logical_w=logical_w,
        logical_h=logical_h,
    )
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
    guarded_measurements = painter_impl.measure_collision_bands(
        logical_w,
        logical_h,
        track,
        style,
        collision_guarded,
        geometry_cache=geometry_cache,
    )
    diagnostics.extend(
        build_force_bottom_diagnostics(
            track,
            style,
            collision_window_label=collision_window_label,
            before=collision_guarded,
            after=final,
            measured=guarded_measurements,
            collision_pairs=painter_impl.pixel_collision_squeeze_pairs(
                logical_w,
                logical_h,
                track,
                style,
                collision_guarded,
                geometry_cache=geometry_cache,
            ),
        )
    )

    offset_windows = painter_impl.resolved_page_offset_windows_for_style(
        logical_w,
        logical_h,
        track,
        style,
    )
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

    measured = painter_impl.measure_collision_bands(
        logical_w,
        logical_h,
        track,
        style,
        final,
        geometry_cache=geometry_cache,
    )
    diagnostics.extend(
        build_page_shift_diagnostics(
            track,
            style,
            collision_window_label=collision_window_label,
            synchronized=synchronized,
            measured=measured,
            page_offsets=page_offsets,
        )
    )
    return diagnostics

__all__ = [
    "check_layout_margins",
    "display_windows_for_style",
    "timeline_display_for_style",
    "layout_timing_diagnostics_for_style",
]
