"""Prepare canonical geometry and feed the existing shared page/layout policy.

Ruby is supported at this preparation boundary. The product IR entry controls
which drawing profiles may consume the prepared geometry and clocks.
"""
from dataclasses import dataclass

from ..layout_context import layout_pass
from ..display.section_edges import section_edge_context
from ..display.skia_collision import SkiaCollisionGeometry
from ..display.skia_schedule import display_lines
from ..line.style import style_for_line
from ...role_effects import with_decoration_context
from ...ruby.skia_geometry import prepare_ruby_geometry
from ...ruby.skia_vertical import PreparedVerticalReadings, prepare_vertical_readings
from ..line.skia_vertical import validate_vertical_columns
from ...text.skia_metrics import MeasuredTrack, measure_track
from ...text.skia_batch import font_snapshot
from .model import TrackLayoutPlan
from .page_offsets import PageOffsetResolvers, resolve_page_offset_windows
from .semantic import LayoutPlanResolvers, build_track_layout_plan
from dataclasses import replace
from krok_helper.subtitle_render.engine.guide.semantics import render_line_with_guide_symbols


@dataclass(frozen=True)
class PreparedSkiaLayout:
    plan: TrackLayoutPlan
    measured: MeasuredTrack
    geometry: SkiaCollisionGeometry
    vertical_readings: PreparedVerticalReadings | None = None


def prepare_skia_layout(track, style, *, measure, resolve_font, dpr=1, cache=None, **plan_kwargs):
    with layout_pass(), font_snapshot(resolve_font):
        track = with_decoration_context(track, style)
        section_edge_context(track, style)
        styles = [style_for_line(style, line) for line in track.lines]
        validate_vertical_columns(style, styles)
        # Measure the same guide-expanded lines the shared plan lays out.
        rendered = replace(track, lines=[render_line_with_guide_symbols(line) for line in track.lines])
        cache_key = cache.key(track, style, styles, resolve_font, dpr, plan_kwargs) if cache is not None else None
        if cache is not None:
            cached = cache.get(cache_key, track, style, styles, rendered, resolve_font)
            if cached is not None:
                return cached
        measured = measure_track(rendered, style, styles, measure=measure, resolve_font=resolve_font)
        ruby = (prepare_ruby_geometry(track, style, styles, measured, rendered_lines=rendered.lines,
                                      measure=measure, resolve_font=resolve_font)
                if not style.vertical and (track.rubies or any(s.lower_ruby_enabled for s in styles)) else None)
        vertical_readings = (prepare_vertical_readings(track, style, styles, measured, dpr=dpr,
                                                       rendered_lines=rendered.lines,
                                                       resolve_font=resolve_font, measure=measure)
                             if style.vertical and track.rubies else None)
        geometry = SkiaCollisionGeometry(track, style, styles, measured, ruby_geometry=ruby,
                                         vertical_readings=vertical_readings)

        def display(source, appearance, **size):
            return display_lines(source, appearance, geometry, **size)

        def offsets(width, height, source, appearance):
            return resolve_page_offset_windows(width, height, source, appearance,
                PageOffsetResolvers(display, geometry.page_lines), metrics_identity=geometry.identity)

        # These closures are unique to one preparation and own its complete
        # measurement snapshot. A process-wide identity cache cannot hit them.
        ports = LayoutPlanResolvers(display, offsets, measured.snapshot.resolve_intervals, geometry.identity,
                                    respect_page_plan=True, retain_plan=False)
        plan = build_track_layout_plan(track, style, ports, **plan_kwargs)
        geometry.set_lanes(plan.lines)
        result = PreparedSkiaLayout(plan, measured, geometry, vertical_readings)
        if cache is not None:
            cache.put(cache_key, result, resolve_font)
        return result
