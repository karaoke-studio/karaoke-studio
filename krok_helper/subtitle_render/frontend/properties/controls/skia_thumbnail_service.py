"""Skia Raster thumbnails for property-panel previews.

One application-wide service owns a raster Skia sidecar on a worker thread and
caches the frame loops it rendered. Canvases describe a clip (sample project,
canvas, timestamps) under a hashable key; ``SkiaThumbnailSlot`` requests it,
repaints its widget when the frames arrive and hands out the frame for the
current loop time. Animated canvases wait for the complete loop before playback.

Font discovery runs on the GUI thread in small timer steps before a clip is
queued, the same contract the Skia preview follows.
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Hashable
from itertools import chain
import logging
import threading
import time
from typing import Optional

from PyQt6.QtCore import QCoreApplication, QObject, QRectF, QTimer, pyqtSignal
from PyQt6.QtGui import QImage, QPainter

from krok_helper.subtitle_render.native.backend_selection import skia_sidecar_available

_log = logging.getLogger(__name__)

_FRAME_BUDGET_BYTES = 96 * 1024 * 1024
_MAX_PENDING = 4
_FONT_STEP_BUDGET_S = 0.008
_IDLE_CLOSE_S = 30.0


class SkiaThumbnailService(QObject):
    """Render thumbnail clips off the GUI thread and keep the recent ones."""

    clipReady = pyqtSignal(object)
    clipFailed = pyqtSignal(object)
    _retryRequested = pyqtSignal(object, object)

    def __init__(self, parent: Optional[QObject] = None, *, renderer_factory: Optional[Callable] = None) -> None:
        super().__init__(parent)
        self._renderer_factory = renderer_factory
        self._condition = threading.Condition()
        self._pending: OrderedDict[Hashable, object] = OrderedDict()
        self._rendering: Optional[Hashable] = None
        self._frames: OrderedDict[Hashable, object] = OrderedDict()
        self._frame_bytes = 0
        self._failed: dict[Hashable, str] = {}
        self._retried: set[Hashable] = set()
        self._thread: Optional[threading.Thread] = None
        self._stopped = False
        self._style_provider: Optional[Callable] = None
        self._prepared_fonts: set[Hashable] = set()
        self._font_queue: OrderedDict[Hashable, object] = OrderedDict()
        self._font_steps = None
        self._font_steps_key: Optional[Hashable] = None
        self._font_timer = QTimer(self)
        self._font_timer.setInterval(0)
        self._font_timer.timeout.connect(self._advance_fonts)
        self._retryRequested.connect(self._retry)

    # ------------------------------------------------------------------ policy

    @staticmethod
    def enabled() -> bool:
        """Thumbnails render with Skia Raster whenever its sidecar is present."""
        return skia_sidecar_available()

    def set_style_provider(self, provider: Optional[Callable]) -> None:
        """Previews without their own style draw with the project's current style."""
        self._style_provider = provider

    def project_style(self):
        from krok_helper.subtitle_render.domain.models import Style

        style = self._style_provider() if self._style_provider is not None else None
        return style if isinstance(style, Style) else Style()

    # ------------------------------------------------------------------ cache

    def frames(self, key: Hashable):
        """The cached ``ThumbnailLoop`` for ``key``, if rendered."""
        with self._condition:
            entry = self._frames.get(key)
            if entry is not None:
                self._frames.move_to_end(key)
            return entry

    def failure(self, key: Hashable) -> Optional[str]:
        with self._condition:
            return self._failed.get(key)

    def request(self, key: Hashable, clip) -> None:
        """Queue ``clip`` unless it is cached, failed or already queued."""
        with self._condition:
            if self._stopped or key in self._frames or key in self._failed or key == self._rendering:
                return
            if key in self._pending:
                self._pending.move_to_end(key)
                return
        if key in self._font_queue:
            self._font_queue.move_to_end(key)
            return
        self._font_queue[key] = clip
        while len(self._font_queue) > _MAX_PENDING:
            dropped, _ = self._font_queue.popitem(last=False)
            self.clipFailed.emit(dropped)
        if not self._font_timer.isActive():
            self._font_timer.start()

    # ------------------------------------------------------------------ GUI-thread fonts

    @staticmethod
    def _font_key(clip) -> Hashable:
        from krok_helper.subtitle_render.engine.text.font_capabilities import capabilities_generation
        from krok_helper.subtitle_render.engine.value_signature import value_signature

        text = tuple(char.text for line in clip.track.lines for char in line.chars)
        readings = tuple(ruby.reading for ruby in clip.track.rubies)
        song = (clip.audio_visualizer or {}).get("song_info")
        lower = tuple(value_signature(line.lower_rubies) for line in clip.track.lines)
        return capabilities_generation(), value_signature(clip.style), text, readings, lower, value_signature(song)

    def _advance_fonts(self) -> None:
        from krok_helper.subtitle_render.engine.visualizer.song_info import iter_prepare_song_info
        from krok_helper.subtitle_render.native.skia_font_preparation import iter_prepare_skia_fallbacks

        deadline = time.monotonic() + _FONT_STEP_BUDGET_S
        while time.monotonic() < deadline:
            if self._font_steps is None:
                if not self._font_queue:
                    self._font_timer.stop()
                    return
                key, clip = next(reversed(self._font_queue.items()))
                font_key = self._font_key(clip)
                if font_key in self._prepared_fonts:
                    del self._font_queue[key]
                    self._enqueue(key, clip)
                    continue
                self._font_steps = chain(
                    iter_prepare_skia_fallbacks(clip.track, clip.style, ()),
                    iter_prepare_song_info((clip.audio_visualizer or {}).get("song_info"), clip.style))
                self._font_steps_key = font_key
            try:
                next(self._font_steps)
            except StopIteration:
                self._finish_font_steps()
            except Exception:  # noqa: BLE001 - discovery failure: Skia reports the missing font
                _log.warning("Skia 缩略图字体准备失败", exc_info=True)
                self._finish_font_steps()

    def _finish_font_steps(self) -> None:
        # A failed discovery still ends this attempt; the renderer reports a missing decision.
        if len(self._prepared_fonts) > 64:
            self._prepared_fonts.clear()
        self._prepared_fonts.add(self._font_steps_key)
        self._font_steps = None
        self._font_steps_key = None

    def _retry(self, key: Hashable, clip) -> None:
        self._prepared_fonts.clear()
        self.request(key, clip)

    def _enqueue(self, key: Hashable, clip) -> None:
        dropped = None
        with self._condition:
            if self._stopped or key == self._rendering or key in self._frames:
                return
            self._pending[key] = clip
            self._pending.move_to_end(key)
            if len(self._pending) > _MAX_PENDING:
                dropped, _ = self._pending.popitem(last=False)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="SkiaThumbnailWorker", daemon=True)
                self._thread.start()
            self._condition.notify_all()
        if dropped is not None:
            self.clipFailed.emit(dropped)

    # ------------------------------------------------------------------ worker

    def _make_renderer(self):
        if self._renderer_factory is not None:
            return self._renderer_factory()
        from krok_helper.subtitle_render.native.skia_thumbnails import SkiaThumbnailRenderer

        return SkiaThumbnailRenderer()

    def _run(self) -> None:
        renderer = None
        try:
            while True:
                with self._condition:
                    idle_since = time.monotonic()
                    while not self._pending and not self._stopped:
                        if renderer is not None and time.monotonic() - idle_since > _IDLE_CLOSE_S:
                            break
                        self._condition.wait(timeout=1.0)
                    if self._stopped:
                        return
                    if not self._pending:
                        item = None
                    else:
                        # The newest request is what the user is looking at.
                        item = self._pending.popitem(last=True)
                        self._rendering = item[0]
                if item is None:
                    renderer.close()
                    renderer = None
                    continue
                key, clip = item
                if renderer is None:
                    renderer = self._make_renderer()
                try:
                    self._render_one(renderer, key, clip)
                finally:
                    with self._condition:
                        self._rendering = None
        finally:
            if renderer is not None:
                renderer.close()

    def _render_one(self, renderer, key: Hashable, clip) -> None:
        from krok_helper.subtitle_render.native.skia_fonts import SkiaFontNotPreparedError

        try:
            loop = renderer.render(clip)
        except SkiaFontNotPreparedError as exc:
            with self._condition:
                self._rendering = None  # Allow the GUI thread to resubmit after preparing fonts.
                retry = key not in self._retried and not self._stopped
                self._retried.add(key)
                if not retry:
                    self._failed[key] = str(exc)
            if retry:
                # The font library changed after preparation: prepare again.
                self._retryRequested.emit(key, clip)
            else:
                self.clipFailed.emit(key)
            return
        except Exception as exc:  # noqa: BLE001 - report renderer failures to the canvas
            _log.warning("Skia 缩略图无法渲染: %s", exc)
            with self._condition:
                self._failed[key] = str(exc) or type(exc).__name__
            self.clipFailed.emit(key)
            return
        with self._condition:
            if self._stopped:
                return
            self._retried.discard(key)
            self._frames[key] = loop
            self._frame_bytes += loop.nbytes
            while self._frame_bytes > _FRAME_BUDGET_BYTES and len(self._frames) > 1:
                _old_key, old = self._frames.popitem(last=False)
                self._frame_bytes -= old.nbytes
        self.clipReady.emit(key)

    def shutdown(self) -> None:
        self._font_timer.stop()
        self._font_queue.clear()
        self._font_steps = None
        with self._condition:
            self._stopped = True
            self._pending.clear()
            thread, self._thread = self._thread, None
            self._condition.notify_all()
        if thread is not None:
            thread.join(timeout=3.0)


_SERVICE: Optional[SkiaThumbnailService] = None


def skia_thumbnail_service() -> SkiaThumbnailService:
    """The application's thumbnail service, shut down with the application."""
    global _SERVICE
    if _SERVICE is None:
        app = QCoreApplication.instance()
        _SERVICE = SkiaThumbnailService(app)
        if app is not None:
            app.aboutToQuit.connect(_SERVICE.shutdown)
    return _SERVICE


class SkiaThumbnailSlot(QObject):
    """The Skia clip one canvas currently shows."""

    settled = pyqtSignal()

    def __init__(self, widget, service: Optional[SkiaThumbnailService] = None, *,
                 on_change: Optional[Callable[[], None]] = None) -> None:
        super().__init__(widget)
        self._widget = widget
        self._service = service
        self._on_change = on_change
        self._key: Optional[Hashable] = None
        self._entry = None
        self._requested_at: Optional[float] = None
        self._connected = False

    @property
    def service(self) -> SkiaThumbnailService:
        if self._service is None:
            self._service = skia_thumbnail_service()
        return self._service

    @property
    def key(self) -> Optional[Hashable]:
        return self._key

    def show(self, key: Optional[Hashable], build_clip: Callable[[], object]) -> None:
        """Show ``key``; ``build_clip`` runs only when the clip must be rendered."""
        self.clear()
        if key is None or not self.service.enabled():
            return
        if not self._connected:
            self.service.clipReady.connect(self._on_clip_event)
            self.service.clipFailed.connect(self._on_clip_event)
            self._connected = True
        self._key = key
        self._entry = self.service.frames(key)
        if self._entry is None and self.service.failure(key) is None:
            self._requested_at = time.monotonic()
            self.service.request(key, build_clip())

    def clear(self) -> None:
        self._key = None
        self._entry = None
        self._requested_at = None

    @property
    def loading(self) -> bool:
        return self._requested_at is not None

    @property
    def elapsed_seconds(self) -> float:
        return time.monotonic() - self._requested_at if self._requested_at is not None else 0.0

    @property
    def active(self) -> bool:
        """Skia owns this canvas: frames are ready or still rendering."""
        return self.ready or self.loading

    @property
    def ready(self) -> bool:
        return self._entry is not None

    @property
    def loop(self):
        """Frames with their original canvas coordinates for registered overlays."""
        return self._entry

    @property
    def rows(self):
        return self._entry.rows if self._entry is not None else ()

    def frame(self, t_ms: float) -> Optional[QImage]:
        """The cropped frame at or just before ``t_ms`` (the first one before it)."""
        return None if self._entry is None else self._entry.frame_at(t_ms)

    def paint(self, painter: QPainter, target: QRectF, t_ms: float, opacity: float = 1.0) -> bool:
        """Draw the frame for ``t_ms`` into the canvas rectangle it was rendered for."""
        loop = self._entry
        if loop is None:
            return False
        image = loop.frame_at(t_ms)
        sx = target.width() / max(loop.pixel_size[0], 1)
        sy = target.height() / max(loop.pixel_size[1], 1)
        painter.save()
        painter.setOpacity(painter.opacity() * opacity)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(QRectF(target.x() + loop.origin[0] * sx, target.y() + loop.origin[1] * sy,
                                 image.width() * sx, image.height() * sy), image)
        painter.restore()
        return True

    def _on_clip_event(self, key) -> None:
        if key != self._key or not self.loading:
            return
        self._requested_at = None
        self._entry = self.service.frames(key)
        self.settled.emit()
        if self._on_change is not None:
            self._on_change()
        self._widget.update()


__all__ = ["SkiaThumbnailService", "SkiaThumbnailSlot", "skia_thumbnail_service"]
