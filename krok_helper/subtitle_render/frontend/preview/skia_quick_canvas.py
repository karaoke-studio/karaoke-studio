"""Opaque Qt Quick canvas for direct Skia preview and external video output."""
from __future__ import annotations

from krok_helper.subtitle_render.frontend.widgets.text import t

from pathlib import Path

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtQuickWidgets import QQuickWidget

from .skia_quick_surface import SkiaQuickSurface


class SkiaQuickCanvas(QQuickWidget, SkiaQuickSurface):
    scene_prepared = pyqtSignal(object, bool, str)
    scene_cleared = pyqtSignal()
    frame_submitted = pyqtSignal(object, object, int)
    graphics_reported = pyqtSignal(str, bool, bool)

    def __init__(self, qml_directory: Path, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
        self.engine().addImportPath(str(qml_directory))
        self.setSource(QUrl.fromLocalFile(str(Path(__file__).with_suffix('.qml'))))
        self._root = self.rootObject()
        if self._root is None:
            errors = '\n'.join(error.toString() for error in self.errors())
            raise RuntimeError(t("无法加载 Skia 直画预览\n{errors}", errors=errors))
        self._bind_surface(self._root)
