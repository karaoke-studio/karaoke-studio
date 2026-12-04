"""Editor diagnostic ports over one prepared Skia layout.

The geometry is the same ``SkiaCollisionGeometry`` the Skia IR consumes, so
margin warnings, timing diagnostics and timeline windows describe what Skia
actually draws. Callers must pass the exact track and style the geometry was
prepared for; line identity maps display lines back to measured lines.
"""
from .diagnostic_pipeline import DiagnosticGeometryPorts
from .diagnostics import LayoutMarginBox, LayoutMarginPorts
from .resolver import (
    AnimationGuardPorts, collision_squeeze_pairs, retime_measured_collision_bands,
)
from .skia_schedule import display_lines
from ..line.style import entry_animation_ms, exit_animation_ms, style_for_line
from ..plan.page_offsets import PageOffsetResolvers, resolve_page_offset_windows


def skia_display_lines(geometry):
    """``DisplayLinesResolver`` bound to one prepared geometry."""
    def resolve(track, style, *, logical_w=None, logical_h=None):
        return display_lines(track, style, geometry, logical_w=logical_w, logical_h=logical_h)
    return resolve


def skia_page_offset_windows(geometry, logical_w, logical_h, track, style):
    def display(source, appearance, **size):
        return display_lines(source, appearance, geometry, **size)
    return resolve_page_offset_windows(logical_w, logical_h, track, style,
        PageOffsetResolvers(display, geometry.page_lines), metrics_identity=geometry.identity)


def skia_diagnostic_geometry(geometry):
    """``DiagnosticGeometryFactory`` measuring with Skia canonical geometry."""
    def bind(logical_w, logical_h, track, style):
        def measure(items, time_window=None):
            return geometry.measure(logical_w, logical_h, items, time_window=time_window)
        guard = AnimationGuardPorts(
            lambda line: entry_animation_ms(style, line),
            lambda line: exit_animation_ms(style, line),
            measure, lambda measured, items, indices, window: retime_measured_collision_bands(
                measured, items, style, indices, time_window=window),
        )
        return DiagnosticGeometryPorts(
            animation_guard=guard,
            measure=measure,
            collision_pairs=lambda items: collision_squeeze_pairs(measure(items)),
            display_lines=lambda: display_lines(track, style, geometry, logical_w=logical_w, logical_h=logical_h),
            page_offset_windows=lambda: skia_page_offset_windows(geometry, logical_w, logical_h, track, style),
        )
    return bind


def skia_margin_ports(geometry, logical_h):
    """Margin policy ports; the line box is Skia's placed advance box."""
    def resolve(track, style, width):
        items = display_lines(track, style, geometry, logical_w=width, logical_h=logical_h)
        # SmartHorizon shifts depend on every same-page line's final lane.
        geometry.set_lanes(items)
        return items

    def measure_line(track, style, display_line, width):
        left, right = geometry.horizontal_extent(display_line, width, logical_h)
        margin = style_for_line(style, display_line.line).horizontal_margin_px
        return LayoutMarginBox(left=left, right=right, margin_left=margin, margin_right=margin)

    return LayoutMarginPorts(resolve_display_lines=resolve, measure_line=measure_line)


__all__ = [
    "skia_diagnostic_geometry", "skia_display_lines", "skia_margin_ports", "skia_page_offset_windows",
]
