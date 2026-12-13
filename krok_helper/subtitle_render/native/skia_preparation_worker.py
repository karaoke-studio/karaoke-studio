"""Keep CPU-bound Skia compilation and editor measurements off the GUI's GIL.

Each owner has one serial worker. Only values cross the process boundary. The
Qt render surface, font discovery and acceptance of revisions stay in the host.
"""
from __future__ import annotations

import logging
from threading import Lock
from time import monotonic

from ..engine.text.prepared_fonts import PreparedFonts, current_fonts


def capture_fonts(*, include_qt_names=False) -> PreparedFonts | None:
    try:
        return _snapshot(include_qt_names)
    except Exception:
        logging.getLogger(__name__).warning("Cannot snapshot Skia fonts", exc_info=True)
        return None


def _snapshot(include_qt_names):
    from ..engine.text.font_capabilities import capabilities_generation, prepared_canonical_names
    from ..engine.text.font_weight import prepared_faces
    from ..engine.text.font_fallback import prepared_fallbacks
    from .skia_font_aliases import prepared_aliases

    generation = capabilities_generation()
    faces, errors = prepared_faces()
    aliases, missing = prepared_aliases()
    names, fallback = prepared_fallbacks()
    canonical = prepared_canonical_names()
    qt_names = {}
    if include_qt_names:
        # Only the preview's GUI prewarm calls this branch. The editor does
        # not serialize legacy per-character fallback hints.
        from ..n3.font_catalog import resolve_qt_font_family
        qt_names = {name: resolve_qt_font_family(name) for name in canonical}
    if generation != capabilities_generation():
        return None
    return PreparedFonts(generation, faces, errors, aliases, missing, canonical, names, fallback, qt_names)


class PreparationWorker:
    """Submit from a background task only. Never join a worker from Qt."""

    def __init__(self, executable=None):
        self._executable = executable
        self._executor = None
        self._closed = False
        self._lock = Lock()

    def measure(self, job, track, style, width, height):
        return self.compute(capture_fonts(), job, track, style, width, height)

    def compute(self, fonts, job, *args):
        from concurrent.futures import ProcessPoolExecutor
        from multiprocessing import get_context

        from ..engine.layout.layout_context import current_roll_shift_ms
        from ..engine.ruby.lower import snapshot_lower_romaji_options

        if fonts is None:
            return None
        context = get_context("spawn")
        reader = writer = None
        try:
            track, style, *options = args
            args = (track, snapshot_lower_romaji_options(style), *options)
            with self._lock:
                if self._closed:
                    return None
                if self._executor is None:
                    self._executor = ProcessPoolExecutor(
                        max_workers=1, mp_context=context, initializer=_initialize, initargs=(self._executable,))
                executor = self._executor
            # Spawn and wait outside the lock. Closing the view must never
            # wait for process startup, layout or a metrics RPC.
            if job in ('margins', 'timing'):
                reader, writer = context.Pipe(duplex=False)
            future = executor.submit(_compute, fonts, job, args, current_roll_shift_ms(), writer)
            if reader is not None:
                from ..engine.render_progress import report_render_progress
                while not future.done() or reader.poll():
                    if reader.poll(0.015):
                        report_render_progress(*reader.recv())
            return future.result()
        except Exception as exc:
            # Re-enter the same Skia path locally, including its normal font
            # retry, omission and localized error handling. Never drop an edit.
            from concurrent.futures.process import BrokenProcessPool
            if not self._closed:
                logging.getLogger(__name__).warning("Skia preparation worker unavailable", exc_info=True)
            if isinstance(exc, BrokenProcessPool):
                self.close()
            return None
        finally:
            if reader is not None:
                reader.close()
                writer.close()

    def close(self):
        with self._lock:
            self._closed = True
            executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)


def _initialize(executable):
    from krok_helper.worker_lifetime import watch_pool_parent
    watch_pool_parent()

    from ..engine.render_progress import mark_isolated_layout_thread
    from multiprocessing.util import Finalize
    from .skia_layout_diagnostics import SkiaEditorLayout, SkiaEditorMetrics
    from .skia_incremental import SkiaSceneCompiler
    from ..engine.layout.plan.skia_cache import SkiaLayoutCache

    global _metrics, _timeline, _diagnostics, _compiler, _cache
    mark_isolated_layout_thread()
    _metrics = SkiaEditorMetrics(executable)
    _timeline = SkiaEditorLayout(_metrics)
    _diagnostics = SkiaEditorLayout(_metrics)
    _compiler = SkiaSceneCompiler()
    _cache = SkiaLayoutCache()
    Finalize(None, _metrics.shutdown, exitpriority=10)


def _compute(fonts, job, args, shift, progress):
    from ..engine.layout.layout_context import layout_pass, roll_shift_scope
    from ..engine.render_progress import render_progress_scope
    from ..engine.layout.display.timeline_display import timeline_display_for_style
    last = 0.0

    def report(stage, done, total):
        nonlocal last
        now = monotonic()
        if done == total or now - last >= 0.04:
            progress.send((stage, done, total))
            last = now

    token = current_fonts.set(fonts)
    try:
        with roll_shift_scope(shift), layout_pass(), render_progress_scope(report if progress else None):
            if job == 'scene':
                return _scene(*args)
            track, style, width, height = args
            if job == 'timeline':
                return _timeline.timeline_display(
                    track, style, logical_w=width, logical_h=height, project=timeline_display_for_style)
            if job == 'margins':
                return _diagnostics.margin_warnings(track, style, width, height)
            if job == 'timing':
                return _diagnostics.timing_diagnostics(width, height, track, style)
            raise ValueError(job)
    finally:
        current_fonts.reset(token)
        if progress is not None:
            progress.close()


def _scene(track, style, options, accepted):
    from .skia_scene import prepare_skia_scene_ir
    from .skia_incremental import encode_preview_scene
    from .skia_backend import is_scene_rejection
    _compiler.synchronize(accepted)
    try:
        ir = _compiler.prepare(track, style, full_compile=prepare_skia_scene_ir,
                               metrics_session=_metrics.session(), layout_cache=_cache, **options)
    except Exception as exc:
        # The host owns the omission policy and advances it for this revision.
        if is_scene_rejection(exc):
            return exc
        raise
    return encode_preview_scene(ir)
