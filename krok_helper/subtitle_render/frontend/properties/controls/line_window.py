"""The time one lyric line is on screen, as a bar whose two ends can be dragged."""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import QEvent, QRect, QRectF, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractSlider,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from ..text import bind, caption

#: Both sides of the bar share one scale. It grows when a value reaches its end.
_SCALES = (3_000, 5_000, 10_000)
_DRAG_STEP = 50
_EDGE_WIDTH = 16
_TRACK = (8, 22)  # y, height


class WindowEdge(QAbstractSlider):
    """One end of the bar; its value is the distance from the sung part in ms."""

    editRequested = Signal()
    enabledChanged = Signal(bool)

    def __init__(self, direction: int, bar: LineWindowBar) -> None:
        super().__init__(bar)
        self._bar = bar
        self._direction = direction  # -1 grows to the left, 1 to the right.
        self._grab: tuple[float, int] | None = None
        self.setOrientation(Qt.Orientation.Horizontal)
        self.setRange(0, _SCALES[-1])
        # A drag shows its value right away but changes the project on release.
        self.setTracking(False)
        self.setFixedSize(_EDGE_WIDTH, 38)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        bind(self.setToolTip, "拖动调整，松开后生效。\n"
             "方向键每次 10 ms，按住 Shift 每次 100 ms；双击或按回车输入精确值。")

    def _finish(self, *, cancel: bool = False) -> None:
        self._grab = None
        if cancel:
            self.setSliderPosition(self.value())
        self.setSliderDown(False)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._grab = event.globalPosition().x(), self.sliderPosition()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._grab is None:
            return
        start, value = self._grab
        distance = (event.globalPosition().x() - start) * self._direction
        # A click must not round a value that was typed in exactly.
        if not self.isSliderDown() and abs(distance) < 3:
            return
        self.setSliderDown(True)
        value += distance * self._bar.ms_per_pixel()
        value = round(value / _DRAG_STEP) * _DRAG_STEP
        self.setSliderPosition(min(value, self._bar.scale_ms))

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._grab is not None:
            self._finish()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._finish()
            self.editRequested.emit()

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()  # The page scrolls.

    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        steps = {
            Qt.Key.Key_Left: -self._direction, Qt.Key.Key_Right: self._direction,
            Qt.Key.Key_Up: 1, Qt.Key.Key_Down: -1,
        }.get(key)
        if steps is not None:
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                steps *= 10
            self.setSliderDown(True)
            self.setSliderPosition(self.sliderPosition() + steps * 10)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.editRequested.emit()
        elif key == Qt.Key.Key_Escape and self.isSliderDown():
            self._finish(cancel=True)
        else:
            event.ignore()

    def keyReleaseEvent(self, event) -> None:  # noqa: N802
        # Holding an arrow key is one change, like a drag.
        if self._grab is None and not event.isAutoRepeat():
            self._finish()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._finish()
        super().focusOutEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.Type.EnabledChange:
            self.enabledChanged.emit(self.isEnabled())
        super().changeEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(p.accent_primary if self.isEnabled() else p.text_disabled)
        active = self.isEnabled() and (self.underMouse() or self.isSliderDown())
        grip = QRectF(self.width() / 2 - 4, 6, 8, self.height() - 12)
        painter.setPen(QPen(color, 2))
        painter.setBrush(color if active else QColor(p.card_bg))
        painter.drawRoundedRect(grip, 4, 4)
        if self.hasFocus():
            painter.setPen(QPen(QColor(p.text_primary), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(grip.adjusted(-3, -3, 3, 3), 6, 6)
        painter.end()


class LineWindowBar(QWidget):
    """Track with the sung part fixed in the middle and an edge on each side."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.scale_ms = _SCALES[0]
        self.setFixedHeight(56)
        self._sung = caption(QLabel("演唱", self))
        self._sung.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lead = WindowEdge(-1, self)
        self.tail = WindowEdge(1, self)
        for edge in (self.lead, self.tail):
            edge.sliderMoved.connect(self._place)
            edge.valueChanged.connect(self._place)
            edge.enabledChanged.connect(self._restyle)
        themed(self._sung, self._sung_qss)

    def _sung_qss(self) -> str:
        p = palette()
        fill = p.accent_primary if self.lead.isEnabled() else p.text_disabled
        return f"background: {fill}; color: {p.on_accent}; font-size: 9.5pt; font-weight: 600;"

    def _restyle(self, *_args) -> None:
        self._sung.setStyleSheet(self._sung_qss())
        self.update()

    def _sung_rect(self) -> QRect:
        width = round(max(72, min(180, self.width() * .26)))
        return QRect((self.width() - width) // 2, _TRACK[0], width, _TRACK[1])

    def ms_per_pixel(self) -> float:
        return self.scale_ms / max(1, self._sung_rect().left() - _EDGE_WIDTH / 2)

    def _place(self, *_args) -> None:
        edges = self.lead, self.tail
        # Changing the scale during a drag would move the edge away from the mouse.
        if not any(edge.isSliderDown() for edge in edges):
            longest = max(edge.value() for edge in edges)
            self.scale_ms = next((scale for scale in _SCALES if longest < scale), _SCALES[-1])
        sung = self._sung_rect()
        self._sung.setGeometry(sung)
        for edge, origin, direction in ((self.lead, sung.left(), -1), (self.tail, sung.right() + 1, 1)):
            # Arrow keys can go past the end of the scale.
            shown = min(edge.sliderPosition(), self.scale_ms)
            x = origin + direction * shown / self.ms_per_pixel()
            edge.move(round(x - _EDGE_WIDTH / 2), 0)
            edge.update()
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place()

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        margin = _EDGE_WIDTH / 2
        top, height = _TRACK
        painter.setBrush(QColor(p.progress_bg))
        painter.drawRoundedRect(QRectF(margin, top, self.width() - 2 * margin, height), 5, 5)
        window = QColor(p.accent_primary if self.lead.isEnabled() else p.text_disabled)
        window.setAlpha(80)
        painter.setBrush(window)
        left, right = self.lead.x() + margin, self.tail.x() + margin
        painter.drawRect(QRectF(left, top, right - left, height))

        # The scale counts away from the sung part on both sides.
        font = QFont(self.font())
        font.setPointSizeF(8)
        painter.setFont(font)
        sung = self._sung_rect()
        step = 2_000 if self.scale_ms > 5_000 else 1_000
        for ms in range(step, self.scale_ms + 1, step):
            for x in (sung.left() - ms / self.ms_per_pixel(), sung.right() + 1 + ms / self.ms_per_pixel()):
                painter.setPen(QPen(QColor(p.input_border_hover), 1))
                painter.drawLine(round(x), top + height + 5, round(x), top + height + 9)
                painter.setPen(QColor(p.text_secondary))
                label = QRectF(x - 20, top + height + 10, 40, 16)
                # The outermost numbers stay inside the bar.
                label.moveLeft(max(0, min(label.left(), self.width() - label.width())))
                align = (
                    Qt.AlignmentFlag.AlignLeft if x < 20
                    else Qt.AlignmentFlag.AlignRight if x > self.width() - 20
                    else Qt.AlignmentFlag.AlignHCenter
                )
                painter.drawText(label, align, f"{ms // 1000} s")
        painter.end()


class _EdgeValue(QWidget):
    """Name and number of an edge. Clicking the number edits it in place."""

    def __init__(self, title: str, edge: WindowEdge, editor: Any) -> None:
        super().__init__()
        self._edge = edge
        self._before = 0
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.label = caption(QLabel(title))
        themed(self.label, lambda: f"color: {palette().text_primary}; font-size: 9.5pt;")
        self.button = QToolButton()
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        bind(self.button.setToolTip, "点击输入精确值")
        themed(self.button, lambda: (
            f"QToolButton {{ border: 1px solid transparent; border-radius: 5px; padding: 3px 6px;"
            f" color: {palette().text_primary}; font-size: 10.5pt; font-weight: 600; }}"
            f"QToolButton:hover {{ background: {palette().secondary_button_hover_bg};"
            f" border-color: {palette().input_border}; }}"
            f"QToolButton:disabled {{ color: {palette().text_disabled}; }}"
        ))
        self.editor = editor
        # The spin box keeps lowering its minimum to fit the text; its hint decides here.
        editor.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        editor.setMaximumWidth(112)
        editor.hide()
        self.setFixedHeight(editor.maximumHeight())  # The row keeps its height while editing.
        for widget in (self.label, self.button, editor):
            row.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        for name in (edge.setAccessibleName, self.button.setAccessibleName, editor.setAccessibleName):
            bind(name, title)

        edge.sliderMoved.connect(self._show_value)
        edge.valueChanged.connect(self._show_value)
        edge.editRequested.connect(self.edit)
        edge.enabledChanged.connect(self._set_editable)
        self.button.clicked.connect(self.edit)
        editor.valueChanged.connect(edge.setValue)
        editor.editingFinished.connect(self._close)
        editor.installEventFilter(self)
        self._show_value()

    def _show_value(self, *_args) -> None:
        self.button.setText(f"{self._edge.sliderPosition()} ms")

    def _set_editable(self, enabled: bool) -> None:
        self.button.setEnabled(enabled)
        if not enabled:
            self.editor.hide()
            self.button.show()

    def edit(self) -> None:
        self._before = self._edge.value()
        self.editor.blockSignals(True)
        self.editor.setValue(self._before)
        self.editor.blockSignals(False)
        self.button.hide()
        self.editor.show()
        self.editor.setFocus()
        self.editor.selectAll()

    def _close(self) -> None:
        if self.editor.isHidden():
            return
        if self.editor.hasFocus():
            self._edge.setFocus()  # Finishing with a key goes on from the edge.
        self.editor.hide()
        self.button.show()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.editor.setValue(self._before)
            self._close()
            return True
        return super().eventFilter(watched, event)


class LineWindowEditor(QWidget):
    """The bar with the name and exact value of each end above it."""

    def __init__(self, spin_factory: Callable[..., Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._middle: QWidget | None = None
        self._wide: bool | None = None
        grid = self._grid = QGridLayout(self)
        grid.setContentsMargins(0, 2, 0, 0)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(0)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)
        bar = LineWindowBar()
        self.lead, self.tail = bar.lead, bar.tail
        self.lead_value, self.tail_value = (
            _EdgeValue(title, edge, spin_factory(edge.minimum(), edge.maximum(), suffix=" ms"))
            for title, edge in (("提前入场", bar.lead), ("延迟退场", bar.tail))
        )
        center = Qt.AlignmentFlag.AlignVCenter
        grid.addWidget(self.lead_value, 0, 0, Qt.AlignmentFlag.AlignLeft | center)
        grid.addWidget(self.tail_value, 0, 2, Qt.AlignmentFlag.AlignRight | center)
        grid.addWidget(bar, 1, 0, 1, 3)

    def set_middle(self, row: QWidget) -> None:
        """Show ``row`` between the two values, or below the bar when it is narrow."""
        self._middle = row
        self._place_middle()

    def _place_middle(self) -> None:
        if self._middle is None:
            return
        # The number boxes count even while closed, so editing moves nothing.
        side = max(
            value.label.sizeHint().width() + value.editor.maximumWidth()
            for value in (self.lead_value, self.tail_value)
        )
        needed = 2 * (side + 2 * self._grid.horizontalSpacing()) + self._middle.sizeHint().width()
        wide = self.width() >= needed
        if wide != self._wide:
            self._wide = wide
            self._grid.removeWidget(self._middle)
            if wide:
                self._grid.addWidget(self._middle, 0, 1)
            else:
                self._grid.addWidget(self._middle, 2, 0, 1, 3)

    def event(self, event) -> bool:
        if event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            self._place_middle()
        return super().event(event)
