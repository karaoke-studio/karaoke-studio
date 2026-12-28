"""Editor layout measurements from Skia's canonical geometry.

One owner (the subtitle editor window) keeps a CPU metrics session and a layout
cache, prepares the same ``SkiaCollisionGeometry`` the Skia IR uses, and runs
the shared timeline and diagnostic policies over it. Workers only read font
decisions the GUI thread prepared through ``font_preparation_steps``.

Anything Skia cannot prepare raises (``NativeRendererError``, ``ValueError``);
the caller then keeps the authored timing and skips the layout diagnostics.
"""
from dataclasses import replace
import threading

from krok_helper.subtitle_render.domain.models import effective_karaoke_animation, style_for_track
from krok_helper.subtitle_render.engine.layout.display.diagnostic_pipeline import layout_timing_diagnostics
from krok_helper.subtitle_render.engine.layout.display.diagnostics import resolve_layout_margin_warnings
from krok_helper.subtitle_render.engine.layout.display.skia_diagnostics import (
    skia_diagnostic_geometry, skia_display_lines, skia_margin_ports, skia_utopia_windows,
)
from krok_helper.subtitle_render.engine.layout.line.style import style_for_line
from krok_helper.subtitle_render.engine.layout.line.skia_vertical import use_vertical_line_styles
from krok_helper.subtitle_render.engine.layout.plan.skia_cache import SkiaLayoutCache
from krok_helper.subtitle_render.engine.layout.plan.skia_plan import prepare_skia_layout
from krok_helper.subtitle_render.engine.render.linear_paints import linear_paint_style
from krok_helper.subtitle_render.engine.role_effects import with_decoration_context
from .sidecar import NativeRendererError
from .skia_font_preparation import SkiaFontPreparationCache, iter_prepare_skia_fallbacks
from .skia_fonts import SkiaFontResolver
from .skia_text import SkiaTextMetricsSession


def skia_editor_source(track, style):
    """Apply the per-source projections the Skia scene compiler applies.

    Line order is preserved, so indices into the returned track address the
    same lyrics as the caller's track.
    """
    from ..engine.ruby.lower import snapshot_lower_romaji_options
    style = linear_paint_style(style_for_track(style, track))
    if style.vertical:
        track = use_vertical_line_styles(track)
        if style.lower_ruby_enabled or style.right_to_left:
            style = replace(style, lower_ruby_enabled=False, right_to_left=False)
    # Geometry indexes lines by identity. Add decoration context before the
    # editor and layout preparation start sharing these lines.
    return with_decoration_context(track, style), snapshot_lower_romaji_options(style)


class SkiaEditorMetrics:
    """One editor's CPU metrics session and GUI-thread font preparation."""

    def __init__(self, executable=None, *, worker=None):
        self._executable = executable
        self._session = None
        self._session_lock = threading.Lock()
        self._fonts = SkiaFontPreparationCache()
        self.worker = worker

    def session(self):
        with self._session_lock:
            if self._session is None or self._session.closed:
                self._session = SkiaTextMetricsSession(self._executable)
            return self._session

    def fonts_ready(self, tracks, style) -> bool:
        tracks = list(tracks)
        return not tracks or self._fonts.matches(self._fonts.key(tracks[0], style, tuple(tracks[1:])))

    def font_preparation_steps(self, tracks, style):
        """GUI thread generator; one step per font slot, as the preview prepares."""
        tracks = list(tracks)
        if not tracks:
            return
        main, extras = tracks[0], tuple(tracks[1:])
        key = self._fonts.key(main, style, extras)
        if self._fonts.matches(key):
            return
        try:
            yield from iter_prepare_skia_fallbacks(main, style, extras)
        finally:
            # A failed or cancelled discovery still ends this attempt. Workers
            # missing a decision report with the legacy measurements instead of
            # re-entering preparation forever; a font library change bumps the
            # key's generation and prepares again.
            self._fonts.completed(key)

    def shutdown(self):
        """Interrupt any worker RPC without waiting for its lock."""
        if self.worker is not None:
            self.worker.close()
        with self._session_lock:
            session, self._session = self._session, None
        if session is not None:
            session.abort()


class SkiaEditorLayout:
    """Skia measurements for one editor consumer (windows or diagnostics).

    Each consumer owns its layout cache and lock because prepared geometry
    caches lanes and boxes; consumers share the metrics session.
    """

    def __init__(self, metrics: SkiaEditorMetrics):
        self._metrics = metrics
        self._cache = SkiaLayoutCache()
        self._cache_session = None
        self._lock = threading.RLock()

    def _isolated(self, job, track, style, width, height):
        worker = getattr(self._metrics, "worker", None)
        if worker is None or threading.current_thread() is threading.main_thread():
            return None
        return worker.measure(job, track, style, width, height)

    def _geometry(self, track, style, logical_w, logical_h):
        return self._prepared(track, style, logical_w, logical_h).geometry

    def _prepared(self, track, style, logical_w, logical_h):
        from .skia_scene import _is_recoverable_skia_font_error

        attempts = (SkiaFontResolver(), SkiaFontResolver(allow_notdef_fallback=True),
                    SkiaFontResolver(allow_notdef_fallback=True, force_safe_fallback=True))
        for index, resolver in enumerate(attempts):
            try:
                session = self._metrics.session()
                if session is not self._cache_session:
                    self._cache, self._cache_session = SkiaLayoutCache(), session
                with session.borrow() as metrics, resolver.snapshot():
                    return prepare_skia_layout(
                        track, style, measure=metrics.measure, resolve_font=resolver,
                        cache=self._cache, logical_w=logical_w, logical_h=logical_h)
            except (NativeRendererError, ValueError, OSError) as exc:
                if index + 1 < len(attempts) and _is_recoverable_skia_font_error(exc):
                    continue
                raise

    def timeline_display(self, track, style, *, logical_w, logical_h, project):
        """Return ``project(track, style, display_lines=...)`` measured with Skia.

        ``project`` is the shared timeline projection; geometry is only prepared
        when it asks for display lines (multi-row layouts) or when Utopia lines
        have readings, whose cell windows then come from Skia's wipe clocks.
        """
        from ..engine.layout.display.timeline_display import timeline_display_for_style
        if project is timeline_display_for_style:
            result = self._isolated('timeline', track, style, logical_w, logical_h)
            if result is not None:
                return result
        source_track, source_style = skia_editor_source(track, style)
        with self._lock:
            def display_lines(line_track, line_style, *, logical_w=None, logical_h=None):
                geometry = self._geometry(source_track, source_style, logical_w, logical_h)
                return skia_display_lines(geometry)(line_track, line_style, logical_w=logical_w, logical_h=logical_h)

            display = project(source_track, source_style, display_lines=display_lines,
                              logical_w=logical_w, logical_h=logical_h)
            windows = {}
            if source_track.rubies and any(
                    effective_karaoke_animation(style_for_line(source_style, line)) == "utopia"
                    for line in source_track.lines):
                windows = skia_utopia_windows(
                    self._prepared(source_track, source_style, logical_w, logical_h))
            return replace(display, utopia_windows=windows)

    def margin_warnings(self, track, style, logical_w, logical_h):
        result = self._isolated('margins', track, style, logical_w, logical_h)
        if result is not None:
            return result
        source_track, source_style = skia_editor_source(track, style)
        if source_style.vertical or not source_track.lines:
            return []
        with self._lock:
            geometry = self._geometry(source_track, source_style, logical_w, logical_h)
            return resolve_layout_margin_warnings(
                source_track, source_style, logical_w, ports=skia_margin_ports(geometry, logical_h))

    def timing_diagnostics(self, logical_w, logical_h, track, style):
        result = self._isolated('timing', track, style, logical_w, logical_h)
        if result is not None:
            return result
        source_track, source_style = skia_editor_source(track, style)
        if not source_style.dual_line_layout:
            return []
        with self._lock:
            geometry = self._geometry(source_track, source_style, logical_w, logical_h)
            return layout_timing_diagnostics(
                logical_w, logical_h, source_track, source_style, skia_diagnostic_geometry(geometry))


__all__ = ["SkiaEditorLayout", "SkiaEditorMetrics", "skia_editor_source"]
