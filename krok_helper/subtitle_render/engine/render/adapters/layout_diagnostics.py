"""Bind layout diagnostic policies to Painter geometry ports."""

import krok_helper.subtitle_render.engine.painter as painter_impl
from krok_helper.subtitle_render.engine.layout.display.diagnostic_pipeline import (
    DiagnosticGeometryPorts,
    layout_timing_diagnostics,
)
from krok_helper.subtitle_render.engine.layout.display.diagnostics import (
    LayoutMarginBox,
    LayoutMarginPorts,
    LayoutMarginWarning,
    LayoutTimingDiagnostic,
    resolve_layout_margin_warnings,
)
from krok_helper.subtitle_render.engine.layout.line.style import style_for_line
from krok_helper.subtitle_render.engine.timing.timeline import DisplayLine
from krok_helper.subtitle_render.domain.models import Style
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


def painter_diagnostic_geometry(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    style: Style,
) -> DiagnosticGeometryPorts:
    """Bind Painter collision geometry for one diagnostic pass."""

    # One static ink cache spans every derived display line set in the pass.
    geometry_cache = painter_impl.CollisionGeometryCache()
    return DiagnosticGeometryPorts(
        animation_guard=painter_impl.animation_guard_ports_for_style(
            logical_w,
            logical_h,
            track,
            style,
            geometry_cache=geometry_cache,
        ),
        measure=lambda items: painter_impl.measure_collision_bands(
            logical_w,
            logical_h,
            track,
            style,
            items,
            geometry_cache=geometry_cache,
        ),
        collision_pairs=lambda items: painter_impl.pixel_collision_squeeze_pairs(
            logical_w,
            logical_h,
            track,
            style,
            items,
            geometry_cache=geometry_cache,
        ),
        display_lines=lambda: painter_impl.display_lines_for_style(
            track,
            style,
            logical_w=logical_w,
            logical_h=logical_h,
        ),
        page_offset_windows=lambda: (
            painter_impl.resolved_page_offset_windows_for_style(
                logical_w,
                logical_h,
                track,
                style,
            )
        ),
    )


def layout_timing_diagnostics_for_style(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    style: Style,
) -> list[LayoutTimingDiagnostic]:
    """Run the layout-owned diagnostic pipeline over Painter measurements."""

    return layout_timing_diagnostics(
        logical_w,
        logical_h,
        track,
        style,
        painter_diagnostic_geometry,
    )

__all__ = [
    "check_layout_margins",
    "painter_diagnostic_geometry",
    "display_windows_for_style",
    "timeline_display_for_style",
    "layout_timing_diagnostics_for_style",
]
