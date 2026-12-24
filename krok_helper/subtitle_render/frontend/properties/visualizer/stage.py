"""画面和它的几个按钮；四个元件的标签。"""
from __future__ import annotations

import time

from PyQt6.QtCore import QEvent, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon as FIF

from ....domain.visualizer_elements import VISUALIZER_ELEMENTS
from ...widgets.theme import palette, themed
from ..controls.layout import ResponsiveFieldGrid
from ..controls.widgets import ToggleSwitch
from ..text import bind, caption, icon_tip
from ..titles.settings import tool_button
from .canvas import ElementCanvas
from .clips import FRAME_MS, LOOP_START_MS, STILL_MS
from .settings import ELEMENT_NAMES

_TOOLS = 34
_SHORTEST = 120


class VisualizerStage(QWidget):
    """The canvas above its tools. It hides what scrolls below it."""

    undoRequested = pyqtSignal()
    redoRequested = pyqtSignal()
    lyricsToggled = pyqtSignal(bool)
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
        row.addWidget(tool_button(FIF.LEFT_ARROW, "撤销", self.undoRequested.emit, tools))
        row.addWidget(tool_button(FIF.RIGHT_ARROW, "重做", self.redoRequested.emit, tools))
        sample = caption(QLabel("示例节奏", tools))
        themed(sample, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        bind(sample.setToolTip, "这里用示例节奏预览排版，主预览和导出使用实际音频。")
        row.addWidget(sample)
        row.addStretch(1)
        label = caption(QLabel("显示歌词", tools))
        themed(label, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        row.addWidget(label)
        self.lyrics = ToggleSwitch(tools)
        self.lyrics.setChecked(True)
        bind(self.lyrics.setAccessibleName, "显示歌词")
        self.lyrics.toggled.connect(self.lyricsToggled)
        row.addWidget(self.lyrics)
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

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._chosen = False
        self.setFixedHeight(36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        bind(self.setAccessibleName, ELEMENT_NAMES[name])
        row = QHBoxLayout(self)
        row.setContentsMargins(11, 0, 8, 0)
        row.setSpacing(6)
        self.label = caption(QLabel(ELEMENT_NAMES[name], self))
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        themed(self.label, self._label_qss)
        row.addWidget(self.label, 1)
        self.switch = ToggleSwitch(self)
        bind(self.switch.setToolTip, "在画面上显示")
        bind(self.switch.setAccessibleName, ELEMENT_NAMES[name])
        row.addWidget(self.switch)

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
            self.clicked.emit()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.clicked.emit()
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


class ElementTabs(ResponsiveFieldGrid):
    picked = pyqtSignal(str)
    toggled = pyqtSignal(str, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, min_column_width=118, max_columns=4)
        self.tabs: dict[str, ElementTab] = {}
        self._syncing = False
        for name in VISUALIZER_ELEMENTS:
            tab = self.tabs[name] = ElementTab(name, self)
            tab.clicked.connect(lambda key=name: self.picked.emit(key))
            tab.switch.toggled.connect(lambda on, key=name: self._syncing or self.toggled.emit(key, bool(on)))
            self.add_widget(tab)

    def _target_columns(self) -> int:
        # With four switches a two-by-two grid leaves room for long translations.
        fit = super()._target_columns()
        if fit == 4 and any(tab.label.fontMetrics().horizontalAdvance(tab.label.text()) + 65
                            > (self.width() - 24) / 4 for tab in self.tabs.values()):
            return 2
        return 2 if fit == 3 else fit

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            QTimer.singleShot(0, self.refresh_layout)

    def show_elements(self, current: str, elements) -> None:
        self._syncing = True
        for name, tab in self.tabs.items():
            tab.set_chosen(name == current)
            tab.switch.setChecked(getattr(elements, name).enabled)
        self._syncing = False


__all__ = ["ElementTab", "ElementTabs", "VisualizerStage"]
