"""舞台底部的播放进度条：四个阶段各占一段，左右与下面演出轨的格子对齐。"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QSizePolicy, QWidget

from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.subtitle_render.frontend.widgets.theme import palette
from ..text import bind, t
from .effect_track import PHASES, phase_at, phase_x

_BAR_TOP = 9
_BAR_HEIGHT = 5
_KEY_STEP = .05


class StageProgress(QWidget):
    """点击或拖动移动播放位置；位置以阶段为单位，1.0 是入场结束，2.5 是演唱的正中。"""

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
        self._position: Optional[float] = None
        self._span = 0.0, float(len(PHASES))
        self._ready: list[tuple[float, float]] = []
        self._dragging = False
        self._keyboard_focus = False

    def position(self) -> Optional[float]:
        return self._position

    def is_dragging(self) -> bool:
        return self._dragging

    def ready_ranges(self) -> list[tuple[float, float]]:
        return self._ready

    def set_position(self, position: float, span: tuple[float, float]) -> None:
        """当前位置，以及正在循环的那一段。"""
        if (position, span) != (self._position, self._span):
            self._position, self._span = position, span
            self.update()

    def set_ready(self, ranges: list[tuple[float, float]]) -> None:
        """已经画好、可以直接播放的部分。"""
        if ranges != self._ready:
            self._ready = ranges
            self.update()

    # ------------------------------------------------------------------ 操作

    def _seek_to(self, event) -> None:
        if self._position is not None:
            self.seeked.emit(phase_at(self.width(), event.position().x()))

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
        end = float(len(PHASES))
        targets = {
            Qt.Key.Key_Left: (self._position or 0) - _KEY_STEP, Qt.Key.Key_Right: (self._position or 0) + _KEY_STEP,
            Qt.Key.Key_Home: 0.0, Qt.Key.Key_End: end,
        }
        target = targets.get(event.key())
        if target is None or self._position is None:
            super().keyPressEvent(event)
            return
        self._keyboard_focus = True
        self.seeked.emit(min(max(target, 0.0), end))

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
        super().focusInEvent(event)

    # ------------------------------------------------------------------ 绘制

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        width = self.width()
        segments = QPainterPath()
        for index in range(len(PHASES)):
            left = phase_x(width, index) + (1.5 if index else 0)
            right = phase_x(width, index + 1) - (1.5 if index + 1 < len(PHASES) else 0)
            segments.addRoundedRect(QRectF(left, _BAR_TOP, right - left, _BAR_HEIGHT), 2.5, 2.5)

        def fill(start: float, end: float, color: QColor) -> None:
            x = phase_x(width, start)
            painter.fillRect(QRectF(x, 0, max(phase_x(width, end) - x, 0), self.height()), color)

        # 从暗到亮：整条、正在循环的一段、已经画好的部分、已经播过的部分。
        painter.setClipPath(segments)
        fill(0, len(PHASES), QColor(255, 255, 255, 26))
        fill(*self._span, QColor(255, 255, 255, 30))
        for start, end in self._ready:
            fill(start, end, QColor(255, 255, 255, 62))
        if self._position is not None:
            fill(self._span[0], self._position, QColor(palette().accent_primary))
        painter.setClipping(False)

        font = QFont(self.font())
        font.setPixelSize(11)
        painter.setFont(windows_ui_font(font, device=self))
        current = -1 if self._position is None else min(int(self._position), len(PHASES) - 1)
        for index, (title, _weight) in enumerate(PHASES):
            left, right = phase_x(width, index), phase_x(width, index + 1)
            painter.setPen(QColor("#F2F5FA" if index == current else "#98A2B5"))
            painter.drawText(QRectF(left, _BAR_TOP + _BAR_HEIGHT + 3, right - left, 17),
                             Qt.AlignmentFlag.AlignCenter,
                             painter.fontMetrics().elidedText(t(title), Qt.TextElideMode.ElideRight,
                                                              max(int(right - left) - 4, 0)))
        if self._position is None:
            painter.end()
            return
        knob = QPointF(phase_x(width, self._position), _BAR_TOP + _BAR_HEIGHT / 2)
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
