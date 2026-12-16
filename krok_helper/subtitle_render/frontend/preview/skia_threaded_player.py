"""Native Quick preview prototype; uses the shared scene compiler and transport."""

from krok_helper.subtitle_render.frontend.widgets.text import bind, property_text, t
from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import (
    QAbstractItemModel, QObject, QRect, QSize, QEvent, QMetaObject, Qt, QTimer, QUrl,
    pyqtSignal, pyqtSlot, pyqtProperty,
)
from PyQt6.QtGui import QCursor, QStandardItem, QStandardItemModel
from PyQt6.QtQuick import QQuickItem, QQuickView

from krok_helper.ui_kit import workbench_ui_fonts

from .skia_quick_surface import SkiaQuickSurface
from .skia_quick_scene import SkiaQuickScene
from .skia_quick_clock import SkiaQuickClock
from .playback import PlaybackController
from .transport_bar import TransportBar, copy_timecode, timecode_copy_choices
from .preview_quality import PREVIEW_QUALITY_OPTIONS, preview_quality_render_scale
from .. import SUBTITLE_RENDER_ASSET_DIR
from ...native.skia_process import resolve_skia_renderer_path, skia_qml_import_dir
from ...native.skia_backend import SkiaSelection
from ...domain.models import (
    POST_FILTER_CATEGORY_TABS, POST_FILTER_GROUPS, POST_FILTER_LABELS,
)
from ...domain.timing import quick_post_filter_stack

_FILTER_KINDS = ('none', *POST_FILTER_LABELS)


def _make_filter_model(parent):
    """按共享目录生成菜单行，分组名作为 Qt 角色供列表绘制标题。"""
    model = QStandardItemModel(parent)
    group_role = Qt.ItemDataRole.UserRole
    model.setItemRoleNames({**model.roleNames(), group_role: b'groupTitle'})
    off = QStandardItem(t("无滤镜"))
    off.setData('', group_role)
    model.appendRow(off)
    for title, members in POST_FILTER_GROUPS:
        for label in members.values():
            item = QStandardItem(property_text(label))
            item.setData(f'{property_text(title)} ({len(members)})', group_role)
            model.appendRow(item)
    return model


class _WindowEvents(QObject):
    """Observe lifecycle events without wrapping Qt's rendering event in Python."""
    def __init__(self, window):
        super().__init__(window)
        self.window = window

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Close and not self.window._closing:
            event.ignore()
            self.window.shutdown()
            return True
        if event.type() == QEvent.Type.LanguageChange and hasattr(self.window, "controls"):
            self.window.setTitle(t("字幕视频预览"))
            self.window.controls.retranslate_ui()
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            QTimer.singleShot(0, self.window._update_target)
        return False


class ThreadedPlayerControls(QObject):
    changed = pyqtSignal()
    languageChanged = pyqtSignal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.duration_ms = 1000
        self.title_text = '字幕视频预览'
        self.status_text = '等待字幕'
        self.busy = False
        self._resize_start = None
        self._filter_model = _make_filter_model(self)

    @pyqtProperty(QObject, constant=True)
    def uiFonts(self):
        return workbench_ui_fonts()

    @pyqtProperty("QVariantMap", notify=languageChanged)
    def captions(self):
        return {
            "filter": t("滤镜"), "quality": t("预览质量"), "volume": t("音量"),
            "live": t("实时预览"), "refresh": t("刷新预览 (F5)"),
            "liveHint": t("关闭后，修改字幕时保留当前画面。按 F5 或播放时刷新。"),
            "pending": t("预览待刷新"),
            "play": t("播放"), "pause": t("暂停"), "playHint": t("播放 / 暂停 (Space)"),
            "volumeHint": t("预览音量：{percent}%").replace("{percent}", "%1"),
            "qualities": [t(label) for _, label, _ in PREVIEW_QUALITY_OPTIONS],
            "copied": t("已复制"), "copyHint": t("单击复制时间，右键选择格式"),
            "minimize": t("最小化"), "maximize": t("最大化"),
            "restore": t("还原窗口"), "close": t("关闭窗口"),
        }

    def retranslate_ui(self):
        self.window.transport.retranslate_ui()
        group_role = Qt.ItemDataRole.UserRole
        self._filter_model.item(0).setText(t("无滤镜"))
        row = 1
        for title, members in POST_FILTER_GROUPS:
            for source in members.values():
                item = self._filter_model.item(row)
                item.setText(property_text(source))
                item.setData(f"{property_text(title)} ({len(members)})", group_role)
                row += 1
        self.languageChanged.emit()
        self.changed.emit()

    @pyqtProperty(int, notify=changed)
    def position(self): return self.window.transport.current_time_ms

    @pyqtProperty(int, notify=changed)
    def duration(self): return self._duration_value()

    def _duration_value(self): return self.duration_ms

    @pyqtProperty(bool, notify=changed)
    def playing(self): return self.window.transport.is_playing()

    @pyqtProperty(int, notify=changed)
    def volume(self): return self.window.transport._volume_slider.value()

    @pyqtProperty(int, notify=changed)
    def quality(self):
        return [key for key, _, _ in PREVIEW_QUALITY_OPTIONS].index(self.window.transport.preview_quality())

    @pyqtProperty(int, notify=changed)
    def filterIndex(self):
        style = self.window.style
        # 叠加多个滤镜时快捷菜单显示第一个启用的滤镜。
        first = next((entry.kind for entry in getattr(style, "post_filters", ()) if entry.enabled), "")
        return (_FILTER_KINDS.index(first)
            if style is not None and style.post_filter_enabled and first in _FILTER_KINDS else 0)

    @pyqtProperty('QStringList', notify=languageChanged)
    def filterLabels(self):
        """快捷菜单按工程目录的顺序显示滤镜，与索引使用相同的数据源。"""
        return [t('无滤镜'), *(property_text(label) for label in POST_FILTER_LABELS.values())]

    @pyqtProperty(QAbstractItemModel, constant=True)
    def filterModel(self):
        """每一行对应一个可选项，分组标题不会占用工程滤镜的索引。"""
        return self._filter_model

    @pyqtProperty('QVariantList', notify=languageChanged)
    def filterCategories(self):
        """分类页只浏览总目录中的连续区段，选择时按起始位置还原原滤镜。"""
        tabs = [{'label': t('全部'), 'title': t('全部'), 'first': 0, 'count': self._filter_model.rowCount()}]
        short_labels = dict(POST_FILTER_CATEGORY_TABS)
        first = 1  # 总目录第一项是“无滤镜”，只在“全部”页展示。
        for title, members in POST_FILTER_GROUPS:
            tabs.append({'label': property_text(short_labels[title]), 'title': property_text(title), 'first': first, 'count': len(members)})
            first += len(members)
        return tabs

    @pyqtProperty(str, notify=changed)
    def title(self): return self._title_value()

    def _title_value(self): return t(self.title_text)

    @pyqtProperty(str, notify=changed)
    def status(self): return t(self.status_text)

    @pyqtProperty(bool, notify=changed)
    def loading(self): return self.busy

    @pyqtProperty(bool, constant=True)
    def experimental(self): return self._experimental_value()

    def _experimental_value(self): return True

    @pyqtProperty(str, notify=changed)
    def backendText(self): return self._backend_text()

    def _backend_text(self): return ''

    @pyqtProperty(int, notify=changed)
    def backendWidth(self): return self._backend_width()

    def _backend_width(self): return 0

    @pyqtProperty(QUrl, notify=changed)
    def playIcon(self):
        return QUrl.fromLocalFile(str(SUBTITLE_RENDER_ASSET_DIR / ('pause.svg' if self.playing else 'play.svg')))

    @pyqtProperty(QUrl, constant=True)
    def minimizeIcon(self):
        return QUrl.fromLocalFile(str(SUBTITLE_RENDER_ASSET_DIR / 'window-minimize.svg'))

    @pyqtProperty(QUrl, notify=changed)
    def maximizeIcon(self):
        return QUrl.fromLocalFile(str(SUBTITLE_RENDER_ASSET_DIR / ('window-restore.svg' if self.expanded else 'window-maximize.svg')))

    @pyqtProperty(QUrl, constant=True)
    def closeIcon(self):
        return QUrl.fromLocalFile(str(SUBTITLE_RENDER_ASSET_DIR / 'window-close.svg'))

    @pyqtProperty(str, notify=changed)
    def qualityTooltip(self): return self.window.transport._preview_quality_combo.toolTip()

    @pyqtProperty(str, notify=changed)
    def fpsText(self): return self._fps_text()

    def _fps_text(self): return ''

    @pyqtProperty(bool, notify=changed)
    def expanded(self): return self._expanded_value()

    def _expanded_value(self): return self.window.visibility() == QQuickView.Visibility.FullScreen

    @pyqtSlot()
    def backendAction(self): pass

    @pyqtSlot(str, result=bool)
    def acceptsDrop(self, url): return False

    @pyqtSlot(str)
    def drop(self, url): pass

    @pyqtSlot()
    def toggle(self): self.window.transport.toggle_play()

    @pyqtSlot(int)
    def seek(self, value): self.window.transport.set_time(max(0, min(value, self.duration)))

    @pyqtSlot(int)
    def seekRelative(self, value): self.window.transport.seek_relative(value)

    @pyqtSlot(int)
    def setVolume(self, value): self.window.transport.set_volume(value)

    @pyqtSlot(str, int, result=str)
    def copyTime(self, fmt, ms): return copy_timecode(ms, fmt)

    @pyqtSlot(int, result='QVariantList')
    def timeCopyChoices(self, ms):
        """右键菜单在打开时取一次时间，之后播放推进也复制这一刻。"""
        return [{'format': fmt, 'text': text, 'ms': ms} for fmt, text in timecode_copy_choices(ms)]

    @pyqtSlot(int)
    def setQuality(self, index):
        if 0 <= index < len(PREVIEW_QUALITY_OPTIONS):
            quality = PREVIEW_QUALITY_OPTIONS[index][0]
            if quality != self.window.transport.preview_quality():
                self.window.transport.set_preview_quality(quality)
                self.window.transport.previewQualityChanged.emit(quality)

    @pyqtSlot(int)
    def setFilter(self, index):
        if self.window.style is not None and 0 <= index < len(_FILTER_KINDS):
            style = self.window.style
            if index == 0:
                self.window.set_style(replace(style, post_filter_enabled=False))
                return
            self.window.set_style(replace(style, post_filter_enabled=True,
                                          post_filters=quick_post_filter_stack(style.post_filters, _FILTER_KINDS[index])))

    @pyqtSlot()
    def fullscreen(self):
        method = 'showNormal' if self.window.visibility() == QQuickView.Visibility.FullScreen else 'showFullScreen'
        QMetaObject.invokeMethod(self.window, method, Qt.ConnectionType.QueuedConnection)

    @pyqtSlot()
    def leaveFullscreen(self):
        if self.window.visibility() == QQuickView.Visibility.FullScreen:
            QMetaObject.invokeMethod(self.window, 'showNormal', Qt.ConnectionType.QueuedConnection)

    @pyqtSlot()
    def minimize(self):
        QMetaObject.invokeMethod(self.window, 'showMinimized', Qt.ConnectionType.QueuedConnection)

    @pyqtSlot()
    def close(self): self.window.request_close()

    @pyqtSlot()
    def startMove(self): self.window.startSystemMove()

    @pyqtSlot(int)
    def beginResize(self, edges):
        self._resize_start = (edges, QCursor.pos(), QRect(self.window.geometry()))

    @pyqtSlot()
    def resizeToCursor(self):
        if self._resize_start is None: return
        edges, origin, initial = self._resize_start
        delta = QCursor.pos() - origin
        rect = QRect(initial)
        if edges & 1: rect.setLeft(min(rect.left()+delta.x(), rect.right()-self.window.minimumWidth()+1))
        if edges & 2: rect.setTop(min(rect.top()+delta.y(), rect.bottom()-self.window.minimumHeight()+1))
        if edges & 4: rect.setRight(max(rect.right()+delta.x(), rect.left()+self.window.minimumWidth()-1))
        if edges & 8: rect.setBottom(max(rect.bottom()+delta.y(), rect.top()+self.window.minimumHeight()-1))
        self.window.setGeometry(rect)

    @pyqtSlot()
    def endResize(self): self._resize_start = None


class SkiaThreadedPlayer(QQuickView, SkiaQuickSurface):
    scene_prepared = pyqtSignal(object, bool, str)
    scene_cleared = pyqtSignal()
    frame_submitted = pyqtSignal(object, object, int)
    graphics_reported = pyqtSignal(str, bool, bool)
    failed = pyqtSignal(str)

    def __init__(self, owner, *, executable=None):
        super().__init__()
        self.setFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        bind(self.setTitle, "字幕视频预览")
        self.setMinimumSize(QSize(640, 360))
        self.resize(960, 540)
        self.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        self.setPersistentGraphics(True)
        self.setPersistentSceneGraph(True)
        self._binary = Path(executable) if executable else resolve_skia_renderer_path()
        self._require_hardware = SkiaSelection.from_environment().require_hardware
        self.engine().addImportPath(str(skia_qml_import_dir(self._binary)))
        # Reuse the existing single-player transport/clock semantics. The hidden
        # widget holds state only; all visible controls belong to the Quick scene.
        self.transport = TransportBar(owner)
        self.transport.hide()
        self.player = PlaybackController(self)
        self.transport.attach_playback_controller(self.player)
        self.track = self.style = None
        self.extra_tracks = ()
        self._width, self._height = 1920, 1080
        self._target = None
        self._closing = False
        self._window_events = _WindowEvents(self)
        self.installEventFilter(self._window_events)
        self.controls = ThreadedPlayerControls(self)
        self.rootContext().setContextProperty('playerControls', self.controls)
        self.setSource(QUrl.fromLocalFile(str(Path(__file__).with_suffix('.qml'))))
        root = self.rootObject()
        if root is None:
            raise RuntimeError(t("无法加载预览窗口：")+'\n'.join(error.toString() for error in self.errors()))
        loader = root.findChild(QQuickItem, 'sceneLoader')
        if loader is None or loader.property('item') is None:
            raise RuntimeError(t("无法加载预览画布"))
        self._bind_surface(loader.property('item'))
        self.player.set_video_output(self.video_output)
        self.scene = SkiaQuickScene(self)
        self.clock = SkiaQuickClock(self, fps=60)
        self.transport.timeChanged.connect(self._time_changed)
        self.transport.seekRequested.connect(self.clock.seek)
        self.transport.playbackStateChanged.connect(self._playing_changed)
        self.transport.previewQualityChanged.connect(self._quality_changed)
        self.transport.previewVolumeChanged.connect(lambda _: self.controls.changed.emit())
        self.frame_submitted.connect(self._frame_ready)
        self.scene.preparation_failed.connect(self._failed)
        self.graphics_reported.connect(self._graphics)
        self.widthChanged.connect(self._update_target)
        self.heightChanged.connect(self._update_target)
        self.screenChanged.connect(lambda _: QTimer.singleShot(0, self._update_target))
        self.visibleChanged.connect(self._visible_changed)
        self.visibilityChanged.connect(self._on_visibility_changed)

    def set_source(self, track, style, *, width=1920, height=1080, duration_ms=None, extra_tracks=()):
        self.transport.pause()
        if track is not self.track: self.scene.clear()
        self.track, self.style, self.extra_tracks = track, style, tuple(extra_tracks)
        self._width, self._height = max(1, width), max(1, height)
        duration = duration_ms or max((line.end_ms for line in track.lines), default=1000)+3000
        self.controls.duration_ms = max(int(duration), 1000)
        self.transport.set_duration(self.controls.duration_ms)
        self.set_output_size(self._width, self._height)
        self._target = None
        self._update_target()

    def set_style(self, style):
        self.style = style
        self.controls.changed.emit()
        self._configure()

    def _update_target(self):
        scale = min(self.width()/self._width, max(self.height()-42,1)/self._height) * self.devicePixelRatio()
        dpr = preview_quality_render_scale(scale, self.transport.preview_quality())
        target = (self._width, self._height, dpr)
        if target != self._target:
            self._target = target
            self.set_subtitle_texture_size(round(self._width*dpr), round(self._height*dpr))
            self._configure()

    def _configure(self):
        if self._closing or self.track is None or self._target is None: return
        width, height, dpr = self._target
        self.controls.busy = True
        self.controls.status_text = '字幕准备中'
        self.controls.changed.emit()
        self.scene.set_scene(self.track, self.style, executable=self._binary, width=width, height=height,
            dpr=dpr, fps=60, duration_ms=self.controls.duration_ms, extra_tracks=self.extra_tracks)

    def _quality_changed(self, _quality):
        self.player.set_preview_quality(self.transport.preview_quality())
        self._update_target()
        self.controls.changed.emit()

    def _time_changed(self, value):
        self.clock.set_time(value)
        self.controls.changed.emit()

    def _playing_changed(self, playing):
        self.clock.set_playing(playing)
        self.controls.changed.emit()

    def _frame_ready(self, revision, generation, _time):
        self.transport.note_preview_frame_painted()
        if revision == self.scene._revision:
            self.controls.busy = False
            self.controls.status_text = 'Skia GPU'
            self.controls.changed.emit()

    def _graphics(self, backend, accepted, hardware):
        if not accepted or (self._require_hardware and not hardware):
            self._failed(t("预览图形接口不可用：{backend}", backend=backend))

    def _failed(self, error):
        self.controls.busy = False
        self.controls.status_text = error
        self.controls.changed.emit()
        self.failed.emit(error)

    def _visible_changed(self, visible):
        if not visible: self.transport.pause()

    def _on_visibility_changed(self, visibility):
        if visibility == QQuickView.Visibility.Minimized:
            self.transport.pause()
        self.controls.changed.emit()

    def request_close(self):
        self.shutdown()

    def shutdown(self):
        if self._closing: return
        self._closing = True
        self.transport.pause()
        self.scene.clear()
        self.player.shutdown()
        self.player.set_video_output(None)
        QMetaObject.invokeMethod(self, 'close', Qt.ConnectionType.QueuedConnection)
        self.transport.deleteLater()
