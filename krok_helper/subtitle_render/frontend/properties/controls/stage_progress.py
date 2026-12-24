"""舞台底部的播放进度条：四个阶段按实际时长各占一段，播放时匀速前进。"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QSizePolicy, QWidget

from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.subtitle_render.frontend.widgets.theme import palette
from ..text import bind, t
from .effect_track import PHASES

_MARGIN = 10
_BAR_TOP = 9
_BAR_HEIGHT = 5
_KEY_STEP_MS = 100
_LABEL_GAP = 6


class StageProgress(QWidget):
    """点击或拖动移动播放位置。时间都以毫秒计，``bounds`` 是四个阶段的五个分界点。"""

    HEIGHT = 38
    seeked = pyqtSignal(float)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        bind(self.setAccessibleName, "播放进度")
        self._bounds: tuple[float, ...] = tuple(range(len(PHASES) + 1))
        self._position: Optional[float] = None
        self._span = 0.0, 0.0
        self._ready: list[tuple[float, float]] = []
        self._dragging = False
        self._keyboard_focus = False

    def position(self) -> Optional[float]:
        return self._position

    def is_dragging(self) -> bool:
        return self._dragging

    def ready_ranges(self) -> list[tuple[float, float]]:
        return self._ready

    def set_position(self, position: float, span: tuple[float, float], bounds: tuple[float, ...]) -> None:
        """当前位置、正在循环的那一段，以及各阶段的分界点。"""
        if (position, span, bounds) != (self._position, self._span, self._bounds):
            self._position, self._span, self._bounds = position, span, bounds
            self.update()

    def x_at(self, ms: float) -> float:
        first, last = self._bounds[0], self._bounds[-1]
        share = min(max((ms - first) / (last - first), 0.0), 1.0)
        return _MARGIN + (self.width() - 2 * _MARGIN) * share

    def ms_at(self, x: float) -> float:
        first, last = self._bounds[0], self._bounds[-1]
        share = min(max((x - _MARGIN) / max(self.width() - 2 * _MARGIN, 1), 0.0), 1.0)
        return first + (last - first) * share

    def label_boxes(self) -> dict[int, QRectF]:
        """阶段名称的位置：居中写在各自那段下面，段太短写不下时略微错开，仍放不下的不写。"""
        metrics = self._label_metrics()
        boxes: dict[int, QRectF] = {}
        spans = [(self.x_at(start), self.x_at(end)) for start, end in zip(self._bounds, self._bounds[1:])]
        # 长的段先放，短的段再找空位。
        for index in sorted(range(len(PHASES)), key=lambda i: spans[i][0] - spans[i][1]):
            left, right = spans[index]
            width = metrics.horizontalAdvance(t(PHASES[index][0])) + 2.0
            low = max([box.right() + _LABEL_GAP for i, box in boxes.items() if i < index], default=2.0)
            high = min([box.left() - _LABEL_GAP for i, box in boxes.items() if i > index], default=self.width() - 2.0)
            x = min(max((left + right - width) / 2, low), high - width)
            if x >= low and x < right and x + width > left:
                boxes[index] = QRectF(x, _BAR_TOP + _BAR_HEIGHT + 3, width, 17)
        return boxes

    def _label_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(11)
        return windows_ui_font(font, device=self)

    def _label_metrics(self) -> QFontMetricsF:
        return QFontMetricsF(self._label_font())

    def set_ready(self, ranges: list[tuple[float, float]]) -> None:
        """已经画好、可以直接播放的部分。"""
        if ranges != self._ready:
            self._ready = ranges
            self.update()

    # ------------------------------------------------------------------ 操作

    def _seek_to(self, event) -> None:
        if self._position is not None:
            self.seeked.emit(self.ms_at(event.position().x()))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._keyboard_focus = False
            self._seek_to(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            self._seek_to(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        start, end = self._bounds[0], self._bounds[-1]
        targets = {
            Qt.Key.Key_Left: (self._position or 0) - _KEY_STEP_MS,
            Qt.Key.Key_Right: (self._position or 0) + _KEY_STEP_MS,
            Qt.Key.Key_Home: start, Qt.Key.Key_End: end,
        }
        target = targets.get(event.key())
        if target is None or self._position is None:
            super().keyPressEvent(event)
            return
        self._keyboard_focus = True
        self.seeked.emit(min(max(target, start), end))

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
        super().focusInEvent(event)

    # ------------------------------------------------------------------ 绘制

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        if self._position is None:
            painter.end()
            return
        segments = QPainterPath()
        for index, (start, end) in enumerate(zip(self._bounds, self._bounds[1:])):
            left = self.x_at(start) + (1.5 if index else 0)
            right = self.x_at(end) - (1.5 if index + 1 < len(PHASES) else 0)
            segments.addRoundedRect(QRectF(left, _BAR_TOP, max(right - left, 1), _BAR_HEIGHT), 2.5, 2.5)

        def fill(start: float, end: float, color: QColor) -> None:
            x = self.x_at(start)
            painter.fillRect(QRectF(x, 0, max(self.x_at(end) - x, 0), self.height()), color)

        # 从暗到亮：整条、正在循环的一段、已经画好的部分、已经播过的部分。
        painter.setClipPath(segments)
        fill(self._bounds[0], self._bounds[-1], QColor(255, 255, 255, 26))
        fill(*self._span, QColor(255, 255, 255, 30))
        for start, end in self._ready:
            fill(start, end, QColor(255, 255, 255, 62))
        fill(self._span[0], self._position, QColor(palette().accent_primary))
        painter.setClipping(False)

        painter.setFont(self._label_font())
        current = min(sum(self._position >= bound for bound in self._bounds[1:]), len(PHASES) - 1)
        for index, box in self.label_boxes().items():
            painter.setPen(QColor("#F2F5FA" if index == current else "#98A2B5"))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, t(PHASES[index][0]))
        knob = QPointF(self.x_at(self._position), _BAR_TOP + _BAR_HEIGHT / 2)
        if self.hasFocus() and self._keyboard_focus:
            painter.setPen(QPen(QColor("#FFFFFF"), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(knob, 8.5, 8.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#FFFFFF"))
        radius = 6.5 if self._dragging or self.underMouse() else 5.5
        painter.drawEllipse(knob, radius, radius)
        painter.end()


__all__ = ["StageProgress"]
