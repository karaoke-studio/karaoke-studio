"""Prepare direct-preview revisions without blocking the Qt host."""
from __future__ import annotations

from krok_helper.localization import localized_processing_message
from krok_helper.messages import exception_message
from krok_helper.subtitle_render.frontend.widgets.text import t

from functools import partial
from itertools import chain
from time import monotonic

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QGuiApplication

from krok_helper.subtitle_render.engine.text.font_preparation import iter_prepare_fonts
from krok_helper.subtitle_render.engine.visualizer.song_info import iter_prepare_song_info
from krok_helper.subtitle_render.native.skia_fonts import SkiaFontResourceMissingError
from krok_helper.subtitle_render.native.skia_scene import prepare_skia_scene_ir
from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsSession
from krok_helper.subtitle_render.engine.layout.plan.skia_cache import SkiaLayoutCache
from krok_helper.subtitle_render.native.skia_incremental import SkiaSceneCompiler, encode_preview_scene
from krok_helper.subtitle_render.native.skia_font_preparation import SkiaFontPreparationCache
from krok_helper.subtitle_render.native.skia_backend import is_scene_rejection
from krok_helper.subtitle_render.engine.render import skia_omission
from krok_helper.subtitle_render.engine.render.skia_omission import (
    OmissionState, SceneInputs, omission_summary,
)


class _CloseMetrics(QRunnable):
    def __init__(self, session, layout_cache):
        super().__init__()
        self.session = session
        self.layout_cache = layout_cache

    def run(self):
        self.session.close()
        self.layout_cache.clear()


def _release_metrics(holder, *_destroyed):
    worker = holder.pop('worker', None)
    if worker is not None:
        worker.close()
    session = holder.pop('session', None)
    layout_cache = holder.pop('layout_cache', None)
    if session is not None:
        # A superseded preparation may still hold the connection. Reap it on
        # the pool after its borrow finishes, never wait on the GUI thread.
        QThreadPool.globalInstance().start(_CloseMetrics(session, layout_cache))


class _SceneResult(QObject):
    finished = pyqtSignal(object, object, object, bool)


class _PrepareScene(QRunnable):
    def __init__(self, revision, track, style, options, metrics_session, layout_cache, compiler=None,
                 omission: OmissionState | SceneInputs | None = None, *, worker=None, fonts=None, accepted=None):
        super().__init__()
        self.omission = omission
        self.result = _SceneResult()
        self.revision = revision
        self.track = track
        self.style = style
        self.options = options
        self.metrics_session = metrics_session
        self.layout_cache = layout_cache
        self.compiler = compiler
        self.worker, self.fonts, self.accepted = worker, fonts, accepted

    def _prepare(self, track, style, options):
        if self.worker is not None:
            result = self.worker.compute(self.fonts, 'scene', track, style, options, self.accepted)
            if isinstance(result, Exception):
                raise result
            if result is not None:
                return result
        if self.compiler is None:
            ir = prepare_skia_scene_ir(track, style, metrics_session=self.metrics_session,
                                       layout_cache=self.layout_cache, **options)
        else:
            ir = self.compiler.prepare(track, style, full_compile=prepare_skia_scene_ir,
                metrics_session=self.metrics_session, layout_cache=self.layout_cache, **options)
        return encode_preview_scene(ir)

    def _prepare_with_omission(self):
        # Decode decoration assets on the preparation worker, away from the GUI.
        if isinstance(self.omission, SceneInputs):
            self.omission = OmissionState.start(self.omission)
        while True:
            inputs = self.omission.inputs
            try:
                return self._prepare(inputs.track, inputs.style, dict(self.options, extra_tracks=list(inputs.extras)))
            except Exception as exc:
                if not is_scene_rejection(exc) or not self.omission.advance(str(exc)):
                    raise

    def run(self):
        try:
            if self.omission is None:
                result = self._prepare(self.track, self.style, self.options)
            else:
                result = self._prepare_with_omission()
            data, self.resource_id, self.incremental = result
        except Exception as exc:
            self.result.finished.emit(
                self.revision,
                None,
                exception_message(exc) or type(exc).__name__,
                isinstance(exc, SkiaFontResourceMissingError),
            )
        else:
            self.result.finished.emit(self.revision, data, '', False)


def _only_visualizer_differs(old, new) -> bool:
    before, after = dict(old[2]), dict(new[2])
    shown = before.pop('audio_visualizer', None), after.pop('audio_visualizer', None)
    return None not in shown and shown[0] != shown[1] and old[0] is new[0] and old[1] == new[1] and before == after


class SkiaQuickScene(QObject):
    preparation_failed = pyqtSignal(str)
    # What Skia left out of the accepted scene because it cannot draw it (localized).
    omitted = pyqtSignal(str)

    def __init__(self, canvas, *, isolate=False):
        super().__init__(canvas)
        self._canvas = canvas
        self._revision = 0
        self._pending = None
        self._active_source = None
        self._requested = None  # the inputs being prepared, until the renderer answers
        self._held = None
        self._retried_missing_revision = -1
        self._running = None
        self._font_steps = None
        self._metrics_holder = {}
        self._isolate = isolate
        self._accepted = None
        self._fonts = SkiaFontPreparationCache()
        self._compiler = SkiaSceneCompiler()
        self._submitted = None
        self.omit_unsupported = skia_omission.OMIT_UNSUPPORTED_BY_DEFAULT
        self._omission: OmissionState | None = None
        self._carried_omission: OmissionState | None = None
        # Do not capture this QObject in its own destruction callback.
        self.destroyed.connect(partial(_release_metrics, self._metrics_holder))
        self._timer = QTimer(self)
        self._timer.setInterval(1)
        self._timer.timeout.connect(self._prepare_fonts)
        canvas.scene_prepared.connect(self._native_prepared)
        self._font_change_pending = False
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.fontDatabaseChanged.connect(self._font_database_changed)

    @pyqtSlot()
    def _font_database_changed(self) -> None:
        # Re-enumerating fonts can emit hundreds of changes in one GUI turn.
        if self._active_source is not None or self._requested is not None:
            self._font_change_pending = True
            self._timer.start()

    def set_scene(self, track, style, **options) -> int:
        inputs = (track, style, options)
        if self._requested is not None and _only_visualizer_differs(self._requested, inputs):
            # One of its numbers is being dragged. Every new revision drops the one being
            # prepared, which would freeze the picture: finish that one, then show the latest.
            self._held = inputs
            return self._revision
        # A newly requested scene already prepares against the current font database.
        self._font_change_pending = False
        self._requested = self._held = None
        self._revision += 1
        if not self._canvas.reserve_scene(self._revision):
            raise RuntimeError(t("Skia 预览场景版本必须递增"))
        self._requested = inputs
        self._pending = (self._revision, track, style, options)
        self._active_source = None
        self._font_steps = None
        self._timer.start()
        return self._revision

    def _prepare_again(self) -> None:
        """The latest inputs once more, under a new revision."""
        track, style, options = self._held or self._requested or self._active_source[1:]
        self._requested = None
        self.set_scene(track, style, **options)

    def _finish_request(self) -> None:
        held, self._requested, self._held = self._held, None, None
        if held is not None:
            track, style, options = held
            self.set_scene(track, style, **options)

    def clear(self) -> None:
        self._font_change_pending = False
        self._requested = self._held = None
        self._revision += 1
        self._pending = None
        self._active_source = None
        self._font_steps = None
        self._timer.stop()
        self._fonts.clear()
        self._compiler.clear()
        self._accepted = None
        self._submitted = None
        _release_metrics(self._metrics_holder)
        self._canvas.clear_scene(self._revision)

    def _prepare_fonts(self) -> None:
        if self._font_change_pending:
            # An accepted scene still holds the previous font resources. Rebuild
            # the most recent inputs, including any held visualizer edits.
            self._fonts.clear()
            self._compiler.clear()
            self._accepted = None
            self._prepare_again()
        if self._pending is None or self._running is not None:
            self._timer.stop()
            return
        revision, track, style, options = self._pending
        if self._font_steps is None:
            self._font_steps = chain(
                self._fonts.prepare(track, style, options.get('extra_tracks'), prepare_function=iter_prepare_fonts),
                iter_prepare_song_info((options.get('audio_visualizer') or {}).get('song_info'), style))
        deadline = monotonic() + 0.008
        while monotonic() < deadline:
            try:
                next(self._font_steps)
            except StopIteration:
                self._timer.stop()
                self._font_steps = None
                self._active_source = self._pending
                self._pending = None
                executable = options.get('executable')
                session = self._metrics_holder.get('session')
                if session is not None and str(session.executable_path) != str(executable):
                    _release_metrics(self._metrics_holder)
                    self._compiler.clear()
                    self._accepted = None
                    session = None
                if session is None:
                    session = SkiaTextMetricsSession(executable)
                    self._metrics_holder['session'] = session
                    self._metrics_holder['layout_cache'] = SkiaLayoutCache()
                omission = None
                if self.omit_unsupported:
                    omission = self._carried_omission or SceneInputs(
                        track, style, tuple(options.get('extra_tracks') or ()))
                self._carried_omission = None
                self._omission = None
                worker = fonts = None
                if self._isolate:
                    from krok_helper.subtitle_render.native.skia_preparation_worker import PreparationWorker, capture_fonts
                    worker = self._metrics_holder.get('worker')
                    if worker is None:
                        worker = self._metrics_holder['worker'] = PreparationWorker(executable)
                    fonts = capture_fonts(include_qt_names=True)
                task = _PrepareScene(revision, track, style, options, session,
                                     self._metrics_holder['layout_cache'], self._compiler, omission,
                                     worker=worker, fonts=fonts, accepted=self._accepted)
                self._running = task
                task.result.finished.connect(self._python_prepared, Qt.ConnectionType.QueuedConnection)
                QThreadPool.globalInstance().start(task)
                break

    def _python_prepared(self, revision, data, error: str, resource_missing: bool = False) -> None:
        task = self._running
        self._running = None
        if self._pending is not None:
            self._timer.start()
        if revision != self._revision:
            return
        if self._font_change_pending:
            # Prepared across a font database change: the queued re-preparation
            # supersedes this result, so its failure must not reach the host.
            self._timer.start()
            return
        fonts = getattr(task, 'fonts', None)
        if fonts is not None and self._active_source is not None:
            from krok_helper.subtitle_render.engine.text.font_capabilities import capabilities_generation
            if fonts.generation != capabilities_generation():
                # A font was installed/removed while the worker held the old
                # registry. Keep the last frame and prepare the current revision again.
                self._pending = self._active_source
                self._fonts.clear()
                self._compiler.clear()
                self._accepted = None
                self._timer.start()
                return
        if error:
            self._fonts.clear()
            if (
                resource_missing
                and self._retried_missing_revision != revision
                and self._active_source is not None
                and self._active_source[0] == revision
            ):
                self._retried_missing_revision = revision
                self._pending = self._active_source
                self._fonts.clear()
                self._compiler.clear()
                self._accepted = None
                self._font_steps = None
                self._timer.start()
                return
            self.preparation_failed.emit(localized_processing_message(error))
            self._finish_request()
        else:
            self._omission = task.omission
            self._submitted = (revision, getattr(task, 'resource_id', None), getattr(task, 'incremental', False))
            if not self._canvas.configure_scene(data, revision):
                self.preparation_failed.emit(t("Skia 预览场景配置已失效"))
                self._finish_request()

    def _native_prepared(self, revision, accepted: bool, error: str) -> None:
        # A queued font refresh supersedes this reply even before the revision advances.
        if revision != self._revision or self._font_change_pending:
            return
        submitted = self._submitted
        if accepted:
            if submitted is not None and submitted[0] == revision:
                self._compiler.synchronize(submitted[1])
                self._accepted = submitted[1]
            if self._omission is not None and self._omission.notices:
                self.omitted.emit(localized_processing_message(omission_summary(self._omission.notices)))
            self._finish_request()
        elif submitted is not None and submitted[0] == revision and submitted[2] and self._active_source is not None:
            # The base may have been superseded before native prepared it.
            # Retry once with a fresh full configuration and a new revision.
            self._compiler.clear()
            self._accepted = None
            self._prepare_again()
        elif (self._omission is not None and self._active_source is not None
              and self._omission.advance(str(error))):
            # The sidecar rejected what Python accepted: leave out one more
            # kind of element and prepare again under a new revision.
            self._carried_omission = self._omission
            self._prepare_again()
        else:
            self._fonts.clear()
            self.preparation_failed.emit(error)
            self._finish_request()
