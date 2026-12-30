"""示例画面和可拖动的图层列表。"""
from __future__ import annotations

import time
from pathlib import Path

from PyQt6.QtCore import QEvent, QRectF, QSignalBlocker, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QImageReader, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon as FIF

from krok_helper.ui_kit import ElidedLabel

from ....domain.visualizer_elements import ImageElement
from ...widgets.theme import palette, themed
from ..controls.widgets import IconLabel, ToggleSwitch, style_pills, subgroup_label
from ..text import bind, caption, icon_tip
from ..titles.settings import MODES, small_button, tool_button
from .canvas import ElementCanvas
from .clips import FRAME_MS, LOOP_START_MS, STILL_MS
from .settings import ELEMENT_NAMES

_TOOLS = 34
_SHORTEST = 120


class VisualizerStage(QWidget):
    """The canvas above its tools. It hides what scrolls below it."""

    expandRequested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.canvas = ElementCanvas(parent=self)
        bind(self.canvas.setAccessibleDescription, "这里用示例节奏预览排版，主预览和导出使用实际音频。")
        column.addWidget(self.canvas, 1)
        tools = QWidget(self)
        tools.setFixedHeight(_TOOLS)
        row = QHBoxLayout(tools)
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(4)
        self.play = tool_button(FIF.PAUSE, "暂停", self._toggle, tools)
        row.addWidget(self.play)
        sample = caption(QLabel("示例节奏", tools))
        themed(sample, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        bind(sample.setToolTip, "这里用示例节奏预览排版，主预览和导出使用实际音频。")
        row.addWidget(sample)
        row.addStretch(1)
        self.expand = tool_button(FIF.FULL_SCREEN, "放大编辑", self.expandRequested.emit, tools)
        row.addWidget(self.expand)
        column.addWidget(tools)
        self._playing = True
        self._started = time.monotonic()
        self._frames = QTimer(self, interval=FRAME_MS)
        self._frames.timeout.connect(self._advance)
        self.canvas.set_time(STILL_MS)

    def height_for(self, width: int, tallest: int) -> int:
        across, down = self.canvas.output
        return max(min(round(width * down / across), tallest), _SHORTEST) + _TOOLS

    @property
    def playing(self) -> bool:
        return self._playing

    def _toggle(self) -> None:
        self._playing = not self._playing
        self.play.setIcon(FIF.PAUSE if self._playing else FIF.PLAY)
        icon_tip(self.play, "暂停" if self._playing else "播放")
        self._follow()

    def _follow(self) -> None:
        if self._playing and self.isVisible():
            self._started = time.monotonic() - (self.canvas.time_ms - LOOP_START_MS) / 1000
            self._frames.start()
        else:
            self._frames.stop()

    def _advance(self) -> None:
        self.canvas.set_time(LOOP_START_MS + (time.monotonic() - self._started) * 1000)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._follow()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._follow()

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(palette().panel_bg))
        painter.end()


class ElementTab(QWidget):
    clicked = pyqtSignal()
    dragging = pyqtSignal(str, object)
    dropped = pyqtSignal(str, int)

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self._press = None
        self._path = None
        self._chosen = False
        self.setFixedHeight(38)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(4)
        self.handle = IconLabel(FIF.MENU.qicon(), 14, self)
        self.handle.setFixedWidth(14)
        self.handle.setCursor(Qt.CursorShape.SizeVerCursor)
        icon_tip(self.handle, "拖动排序，也可按 Alt+↑/↓ 移动图层")
        row.addWidget(self.handle)
        if name in ELEMENT_NAMES:
            self.label = caption(QLabel(ELEMENT_NAMES[name], self))
            bind(self.setAccessibleName, ELEMENT_NAMES[name])
        else:
            self.icon = IconLabel(FIF.PHOTO.qicon(), 18, self)
            self.icon.setFixedSize(26, 26)
            row.addWidget(self.icon)
            self.label = ElidedLabel(parent=self)
            self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        themed(self.label, self._label_qss)
        row.addWidget(self.label, 1)
        self.timing = small_button("全程显示", lambda: parent.timingRequested.emit(name), self)
        self.timing.setIcon(FIF.STOP_WATCH.qicon())
        self.timing.setCheckable(True)
        self.timing.toggled.connect(lambda checked: self.timing.setIcon(FIF.STOP_WATCH.qicon(reverse=checked)))
        icon_tip(self.timing, "时间设置")
        style_pills(self.timing)
        row.addWidget(self.timing)
        if name not in ELEMENT_NAMES:
            self.delete = tool_button(FIF.DELETE, "删除图片图层", lambda: parent.deleteRequested.emit(name), self)
            row.addWidget(self.delete)
        self.switch = ToggleSwitch(self)
        bind(self.switch.setToolTip, "在画面上显示")
        if name in ELEMENT_NAMES:
            bind(self.switch.setAccessibleName, ELEMENT_NAMES[name])
        row.addWidget(self.switch)

    def show_part(self, part, mode, editing):
        with QSignalBlocker(self.switch):
            self.switch.setChecked(part.enabled)
        bind(self.timing.setText, next(text for text, key in MODES if key == mode))
        self.timing.setChecked(editing)
        if isinstance(part, ImageElement) and part.path != self._path:
            self._path = part.path
            filename = Path(part.path).name
            self.setAccessibleName(filename)
            self.switch.setAccessibleName(filename)
            self.label.setText(filename)
            self.setToolTip(part.path)
            reader = QImageReader(part.path)
            reader.setAutoTransform(True)
            size = reader.size()
            self.icon.clear()
            if not size.isEmpty() and max(size.width(), size.height()) <= 16384:
                reader.setScaledSize(size.scaled(QSize(26, 26), Qt.AspectRatioMode.KeepAspectRatio))
                image = reader.read()
                if not image.isNull():
                    self.icon.setPixmap(QPixmap.fromImage(image))

    def _label_qss(self) -> str:
        p = palette()
        return (f"color: {p.text_primary if self._chosen else p.text_secondary}; font-size: 9.5pt;"
                f" font-weight: {600 if self._chosen else 400};")

    def set_chosen(self, chosen: bool) -> None:
        if chosen != self._chosen:
            self._chosen = chosen
            self.label.setStyleSheet(self._label_qss())
            self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.globalPosition().toPoint()
            self._grab_offset = event.position().toPoint().y() - self.rect().center().y()
            self.setFocus()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._press is not None:
            point = event.globalPosition().toPoint()
            if (point - self._press).manhattanLength() >= QApplication.startDragDistance():
                point.setY(point.y() - self._grab_offset)
                self.dragging.emit(self.name, point)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._press is not None and event.button() == Qt.MouseButton.LeftButton:
            self._press = None
            self.dropped.emit(self.name, 0)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.clicked.emit()
        elif event.modifiers() & Qt.KeyboardModifier.AltModifier and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.dropped.emit(self.name, -1 if event.key() == Qt.Key.Key_Up else 1)
        else:
            super().keyPressEvent(event)

    def event(self, event) -> bool:
        if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.update()
        return super().event(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        active = self._chosen or self.underMouse() or self.hasFocus()
        painter.setPen(QPen(QColor(p.accent_primary if active else p.card_border), 1.6 if self._chosen else 1))
        painter.setBrush(QColor(p.card_bg))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 7, 7)
        painter.end()


class ElementTabs(QWidget):
    picked = pyqtSignal(str)
    toggled = pyqtSignal(str, bool)
    moved = pyqtSignal(str, int)
    timingRequested = pyqtSignal(str)
    deleteRequested = pyqtSignal(str)
    insertRequested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tabs: dict[str, ElementTab] = {}
        self._order = ()
        self._target = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        layout.addWidget(subgroup_label("图层顺序（上层在前）"))
        self.rows = QVBoxLayout()
        self.rows.setSpacing(4)
        layout.addLayout(self.rows)
        self.insert = small_button("＋ 插入图片", self.insertRequested.emit, self)
        style_pills(self.insert)
        layout.addWidget(self.insert)
        self._line = QWidget(self)
        self._line.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        themed(self._line, lambda: f"background: {palette().accent_primary};")
        self._line.hide()

    def _drag(self, name, point):
        y = self.mapFromGlobal(point).y()
        area = self.parentWidget()
        while area and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area and area.viewport().rect().contains(area.viewport().mapFromGlobal(point)):
            area.ensureVisible(0, area.widget().mapFromGlobal(point).y(), 0, 32)
        # Swap when the dragged row's center crosses halfway into its neighbor's position.
        target = min(self._order, key=lambda k: abs(self.tabs[k].geometry().center().y() - y))
        self._target = self._order.index(target)
        box = self.tabs[target].geometry()
        top = box.bottom() + 2 if self._target > self._order.index(name) else box.top() - 3
        self._line.setGeometry(4, top, self.width() - 8, 2)
        self._line.raise_()
        self._line.show()

    def _drop(self, name, step):
        index = self._order.index(name)
        target = index + step if step else self._target
        self._target = None
        self._line.hide()
        if target is None or target == index or not 0 <= target < len(self._order):
            self.picked.emit(name)
        else:
            self.moved.emit(name, target)

    def show_elements(self, current: str, elements, editing=False) -> None:
        for name in self.tabs.keys() - set(elements.order):
            tab = self.tabs.pop(name)
            self.rows.removeWidget(tab)
            tab.hide()
            tab.deleteLater()
        for index, name in enumerate(elements.order):
            if name not in self.tabs:
                tab = self.tabs[name] = ElementTab(name, self)
                tab.clicked.connect(lambda key=name: self.picked.emit(key))
                tab.switch.toggled.connect(lambda on, key=name: self.toggled.emit(key, bool(on)))
                tab.dragging.connect(self._drag)
                tab.dropped.connect(self._drop)
            tab = self.tabs[name]
            if self.rows.indexOf(tab) != index:
                self.rows.insertWidget(index, tab)
            tab.set_chosen(name == current)
            tab.show_part(elements.part(name), elements.timing(name).show_mode, editing and name == current)
        self._order = elements.order


__all__ = ["ElementTab", "ElementTabs", "VisualizerStage"]
