"""Prepare direct-preview revisions without blocking the Qt host."""
from __future__ import annotations

import json
from time import monotonic

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, pyqtSignal

from krok_helper.subtitle_render.engine.text.font_preparation import iter_prepare_fonts
from krok_helper.subtitle_render.native.skia_fonts import SkiaFontResourceMissingError
from krok_helper.subtitle_render.native.skia_scene import prepare_skia_scene_ir
from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsSession


class _CloseMetrics(QRunnable):
    def __init__(self, session):
        super().__init__()
        self.session = session

    def run(self):
        self.session.close()


def _release_metrics(holder):
    session = holder.pop('session', None)
    if session is not None:
        # A superseded preparation may still hold the connection. Reap it on
        # the pool after its borrow finishes, never wait on the GUI thread.
        QThreadPool.globalInstance().start(_CloseMetrics(session))


class _SceneResult(QObject):
    finished = pyqtSignal(object, object, str, bool)


class _PrepareScene(QRunnable):
    def __init__(self, revision, track, style, options, metrics_session):
        super().__init__()
        self.result = _SceneResult()
        self.revision = revision
        self.track = track
        self.style = style
        self.options = options
        self.metrics_session = metrics_session

    def run(self):
        try:
            ir = prepare_skia_scene_ir(self.track, self.style, metrics_session=self.metrics_session, **self.options)
            data = json.dumps(ir, ensure_ascii=False, allow_nan=False).encode('utf-8')
        except Exception as exc:
            self.result.finished.emit(
                self.revision,
                None,
                str(exc) or type(exc).__name__,
                isinstance(exc, SkiaFontResourceMissingError),
            )
        else:
            self.result.finished.emit(self.revision, data, '', False)


class SkiaQuickScene(QObject):
    preparation_failed = pyqtSignal(str)

    def __init__(self, canvas):
        super().__init__(canvas)
        self._canvas = canvas
        self._revision = 0
        self._pending = None
        self._active_source = None
        self._retried_missing_revision = -1
        self._running = None
        self._font_steps = None
        self._metrics_holder = {}
        # Do not capture this QObject in its own destruction callback.
        self.destroyed.connect(lambda _=None, holder=self._metrics_holder: _release_metrics(holder))
        self._timer = QTimer(self)
        self._timer.setInterval(1)
        self._timer.timeout.connect(self._prepare_fonts)
        canvas.scene_prepared.connect(self._native_prepared)

    def set_scene(self, track, style, **options) -> int:
        self._revision += 1
        if not self._canvas.reserve_scene(self._revision):
            raise RuntimeError('Skia 预览场景版本必须递增')
        self._pending = (self._revision, track, style, options)
        self._active_source = None
        self._font_steps = None
        self._timer.start()
        return self._revision

    def clear(self) -> None:
        self._revision += 1
        self._pending = None
        self._active_source = None
        self._font_steps = None
        self._timer.stop()
        _release_metrics(self._metrics_holder)
        self._canvas.clear_scene(self._revision)

    def _prepare_fonts(self) -> None:
        if self._pending is None or self._running is not None:
            self._timer.stop()
            return
        revision, track, style, options = self._pending
        if self._font_steps is None:
            self._font_steps = iter_prepare_fonts(track, style, options.get('extra_tracks'))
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
                    session = None
                if session is None:
                    session = SkiaTextMetricsSession(executable)
                    self._metrics_holder['session'] = session
                task = _PrepareScene(revision, track, style, options, session)
                self._running = task
                task.result.finished.connect(self._python_prepared, Qt.ConnectionType.QueuedConnection)
                QThreadPool.globalInstance().start(task)
                break

    def _python_prepared(self, revision, data, error: str, resource_missing: bool = False) -> None:
        self._running = None
        if self._pending is not None:
            self._timer.start()
        if revision != self._revision:
            return
        if error:
            if (
                resource_missing
                and self._retried_missing_revision != revision
                and self._active_source is not None
                and self._active_source[0] == revision
            ):
                self._retried_missing_revision = revision
                self._pending = self._active_source
                self._font_steps = None
                self._timer.start()
                return
            self.preparation_failed.emit(error)
        elif not self._canvas.configure_scene(data, revision):
            self.preparation_failed.emit('Skia 预览场景配置已失效')

    def _native_prepared(self, revision, accepted: bool, error: str) -> None:
        if revision == self._revision and not accepted:
            self.preparation_failed.emit(error)
