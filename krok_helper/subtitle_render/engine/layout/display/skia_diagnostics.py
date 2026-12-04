"""Editor diagnostic ports over one prepared Skia layout.

The geometry is the same ``SkiaCollisionGeometry`` the Skia IR consumes, so
margin warnings, timing diagnostics and timeline windows describe what Skia
actually draws. Callers must pass the exact track and style the geometry was
prepared for; line identity maps display lines back to measured lines.
"""
from krok_helper.subtitle_render.domain.models import effective_karaoke_animation
from krok_helper.subtitle_render.engine.guide.semantics import render_line_with_guide_symbols
from krok_helper.subtitle_render.engine.ruby.skia_timing import prepare_ruby_target_timing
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


def utopia_timing_key(line):
    """Authored timing a measured Utopia window was derived from."""
    return (tuple((c.text, c.start_ms, c.pause_release_ms) for c in line.chars), line.end_ms)


def skia_utopia_windows(prepared):
    """Utopia main-text windows Skia draws under readings, in authored cells.

    Returns ``{line_index: (utopia_timing_key(line), windows)}`` for Utopia
    lines with at least one reading-driven cell. Each window is the start and
    end of that cell's final wipe curve, or ``None`` where the cell keeps its
    authored interval. ``prepared`` is a ``PreparedSkiaLayout``.
    """
    geometry = prepared.geometry
    track, styles = geometry.track, geometry.styles
    if prepared.vertical_readings is not None:
        mains = [main for main, _groups in prepared.vertical_readings.entries]
    elif geometry.ruby is not None:
        # Ruby targets index the guide-expanded render cells.
        mains = [
            prepare_ruby_target_timing(
                render_line_with_guide_symbols(line), (g.target for g in local.rubies),
                look.ruby_main_progress_mode,
            ).main
            for line, local, look in zip(track.lines, geometry.ruby.lines, styles, strict=True)
        ]
    else:
        return {}
    result = {}
    for index, (line, look, main) in enumerate(zip(track.lines, styles, mains, strict=True)):
        if not line.chars or effective_karaoke_animation(look) != "utopia":
            continue
        authored = main[len(main) - len(line.chars):]
        windows = tuple(
            None if curve is None else (curve[0][0], max(curve[0][0], curve[-1][0]))
            for curve in authored
        )
        if any(window is not None for window in windows):
            result[index] = (utopia_timing_key(line), windows)
    return result


__all__ = [
    "skia_utopia_windows", "utopia_timing_key",
    "skia_diagnostic_geometry", "skia_display_lines", "skia_margin_ports", "skia_page_offset_windows",
]
