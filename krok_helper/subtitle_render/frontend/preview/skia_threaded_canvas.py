"""Native Quick surface for the workbench's existing preview/transport owner."""

from krok_helper.subtitle_render.frontend.widgets.text import t
from pathlib import Path
from PyQt6.QtCore import QMetaObject, QPoint, QUrl, Qt, QTimer, pyqtProperty, pyqtSignal, pyqtSlot
from PyQt6.QtQuick import QQuickItem, QQuickView
from PyQt6.QtWidgets import QWidget

from .skia_quick_surface import SkiaQuickSurface
from .skia_threaded_player import ThreadedPlayerControls


class WorkbenchPlayerControls(ThreadedPlayerControls):
    previewChanged = pyqtSignal()

    def __init__(self, window):
        super().__init__(window)
        self.status_text = 'Skia GPU'
        self._toggle_maximized_pending = False
        self._collapse_pending = False
        window.host._live_preview_check.toggled.connect(self.previewChanged)
        window.host.preview_panel.canvas.previewPendingChanged.connect(self.previewChanged)

    @pyqtProperty(bool, notify=previewChanged)
    def livePreview(self):
        return self.window.host.live_preview()

    @pyqtProperty(bool, notify=previewChanged)
    def previewPending(self):
        return self.window.host.preview_panel.canvas.preview_pending

    @pyqtSlot()
    def toggleLivePreview(self):
        self.window.host._live_preview_check.click()

    @pyqtSlot()
    def refreshPreview(self):
        self.window.host.refresh_preview()

    # Keep the QML properties and their notify signal in the base metaobject.
    # Redeclaring only some properties/signals in a subclass leaves inherited
    # bindings listening to a different signal even when Python getters work.
    def _experimental_value(self): return False

    def _duration_value(self): return self.window.transport._slider.maximum()

    def _title_value(self): return self.window.host._media_title

    def _backend_text(self): return self.window.host._backend_label.text()

    def _backend_width(self): return self.window.host._backend_label.width()

    def _fps_text(self): return self.window.transport._fps_label.text()

    def _expanded_value(self): return self.window.host._is_expanded()

    @pyqtSlot()
    def backendAction(self): self.window.host._confirm_gpu_preview()

    @pyqtSlot()
    def fullscreen(self):
        # Do not enter a native resize/render synchronization while a QML
        # callback is on the Python stack; also coalesce same-tick double clicks.
        if self._toggle_maximized_pending:
            return
        self._toggle_maximized_pending = True
        def run():
            self._toggle_maximized_pending = False
            self.window.host._toggle_maximized()
        QTimer.singleShot(0, run)

    @pyqtSlot()
    def leaveFullscreen(self):
        if self._toggle_maximized_pending or not self.window.host._is_expanded():
            return
        self._toggle_maximized_pending = True
        def run():
            self._toggle_maximized_pending = False
            self.window.host._restore_windowed()
        QTimer.singleShot(0, run)

    @pyqtSlot()
    def minimize(self):
        if self._collapse_pending:
            return
        self._collapse_pending = True
        def run():
            self._collapse_pending = False
            self.window.host._collapse_window()
        QTimer.singleShot(0, run)

    @pyqtSlot()
    def close(self):
        QMetaObject.invokeMethod(self.window.host, 'close', Qt.ConnectionType.QueuedConnection)

    @pyqtSlot()
    def startMove(self):
        handle = self.window.host.windowHandle()
        if handle is not None and not self.expanded:
            handle.startSystemMove()

    @pyqtSlot(int)
    def beginResize(self, edges):
        if not self.expanded:
            from PyQt6.QtCore import QRect
            from PyQt6.QtGui import QCursor
            self._resize_start = (edges, QCursor.pos(), QRect(self.window.host.geometry()))

    @pyqtSlot()
    def resizeToCursor(self):
        if self._resize_start is None: return
        from PyQt6.QtCore import QRect
        from PyQt6.QtGui import QCursor
        host = self.window.host
        edges, origin, initial = self._resize_start
        delta = QCursor.pos() - origin
        rect = QRect(initial)
        if edges & 1: rect.setLeft(min(rect.left()+delta.x(), rect.right()-host.minimumWidth()+1))
        if edges & 2: rect.setTop(min(rect.top()+delta.y(), rect.bottom()-host.minimumHeight()+1))
        if edges & 4: rect.setRight(max(rect.right()+delta.x(), rect.left()+host.minimumWidth()-1))
        if edges & 8: rect.setBottom(max(rect.bottom()+delta.y(), rect.top()+host.minimumHeight()-1))
        host.setGeometry(rect)

    @pyqtSlot(str, result=bool)
    def acceptsDrop(self, url):
        source = QUrl(url)
        return source.isLocalFile() and self.window.host.preview_panel.accepts(Path(source.toLocalFile()))

    @pyqtSlot(str)
    def drop(self, url):
        if self.acceptsDrop(url):
            self.window.host.preview_panel.pathDropped.emit(Path(QUrl(url).toLocalFile()))


class SkiaThreadedCanvas(QQuickView, SkiaQuickSurface):
    scene_prepared = pyqtSignal(object, bool, str)
    scene_cleared = pyqtSignal()
    frame_submitted = pyqtSignal(object, object, int)
    graphics_reported = pyqtSignal(str, bool, bool)

    def __init__(self, qml_directory, host):
        super().__init__()
        self.host = host
        self.transport = host.transport_bar
        self.style = None
        self.active = False
        self._reserved_revision = None
        self.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        self.setPersistentGraphics(True)
        self.setPersistentSceneGraph(True)
        self.engine().addImportPath(str(qml_directory))
        self.controls = WorkbenchPlayerControls(self)
        self.rootContext().setContextProperty('playerControls', self.controls)
        qml_errors = []
        def collect_qml_errors(errors):
            qml_errors.extend(error.toString() for error in errors)
        self.engine().warnings.connect(collect_qml_errors)
        self.setSource(QUrl.fromLocalFile(str(Path(__file__).with_name('skia_threaded_player.qml'))))
        self.engine().warnings.disconnect(collect_qml_errors)
        root = self.rootObject()
        if root is None:
            errors = '\n'.join(error.toString() for error in self.errors())
            raise RuntimeError(t("无法加载预览窗口\n{errors}", errors=errors))
        loader = root.findChild(QQuickItem, 'sceneLoader')
        if loader is None or loader.property('item') is None:
            details = '\n'.join(qml_errors) or t("请检查预览模块：{qml_directory}", qml_directory=Path(qml_directory) / 'Krok/SubtitleSkia')
            self.deleteLater()
            raise RuntimeError(t("无法加载预览画布\n{details}", details=details))
        self._bind_surface(loader.property('item'))
        # Only native Quick content is visible in this container. There are no
        # QWidget overlays and no QQuickWidget to disable threaded rendering.
        self.container = QWidget.createWindowContainer(self, host)
        self.container.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.container.hide()
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(250)
        self._status_timer.timeout.connect(self._refresh_controls)
        self.visibleChanged.connect(self._visibility_changed)
        self.frame_submitted.connect(self._frame_ready)
        for signal in (self.transport.timeChanged, self.transport.playbackStateChanged,
                       self.transport.previewVolumeChanged, self.transport.controlsChanged):
            signal.connect(self.controls.changed)
        self.resize_surface()

    def set_active(self, active):
        self.active = active
        self.host._sync_threaded_surface()
        if not active:
            self.host._layout_edge_grips()
            self.host.show_controls()

    def resize_surface(self):
        self.container.setGeometry(self.host.rect())
        viewport = self.host.preview_panel.canvas.viewport()
        origin = viewport.mapTo(self.host, QPoint())
        root = self.rootObject()
        for key, value in (('canvasX', origin.x()), ('canvasY', origin.y()),
                           ('canvasWidth', viewport.width()), ('canvasHeight', viewport.height()),
                           ('canvasBorder', self.host.preview_panel._panel_style_spec()[0])):
            root.setProperty(key, value)

    def _visibility_changed(self, visible):
        if visible:
            # Closing destroys the native child. On Windows it can be recreated
            # at the new workspace size without a resize event, leaving both
            # Quick's content item and the SizeRootObjectToView pane stale.
            size = self.size().toSizeF()
            for item in (self.contentItem(), self.rootObject()):
                if item.size() != size:
                    item.setSize(size)
            self._status_timer.start()
            self.controls.changed.emit()
        else:
            self._status_timer.stop()

    def _refresh_controls(self):
        self.transport._refresh_fps_label()
        badge = self.host.preview_panel.canvas._render_busy_badge
        self.controls.busy = badge.isVisible()
        self.controls.status_text = badge._text if self.controls.busy else 'Skia GPU'
        self.controls.changed.emit()

    def reserve_scene(self, revision):
        accepted = super().reserve_scene(revision)
        if accepted:
            self._reserved_revision = revision
        return accepted

    def clear_scene(self, revision):
        self._reserved_revision = None
        self.controls.busy = False
        self.controls.changed.emit()
        return super().clear_scene(revision)

    def _frame_ready(self, revision, _generation, _time_ms):
        if revision == self._reserved_revision:
            self.controls.busy = False
            self.controls.status_text = 'Skia GPU'
            self.controls.changed.emit()
