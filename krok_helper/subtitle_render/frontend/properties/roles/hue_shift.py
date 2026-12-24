"""Turn all colors of the current gradient or split together, below its color bar."""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, QSignalBlocker, Qt
from PyQt6.QtGui import QColor, QConicalGradient, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QWidget
from qfluentwidgets import TransparentToggleToolButton, setCustomStyleSheet

from krok_helper.subtitle_render.domain.hue_shift import shift_gradient_hue

from ..controls.inputs import CanvasSliderSpinBox
from ..pages.timing import timing_spin
from ..text import caption, icon_tip


def _hue_ring_icon() -> QIcon:
    pixmap = QPixmap(48, 48)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    ring = QConicalGradient(QPointF(24, 24), 90)
    for step in range(7):
        ring.setColorAt(step / 6, QColor.fromHsvF(step % 6 / 6, 0.78, 0.94))
    painter.setPen(QPen(ring, 9))
    painter.drawEllipse(QRectF(8, 8, 32, 32))
    painter.end()
    return QIcon(pixmap)


class HueShiftRow(QWidget):
    """One angle for every stop, counted from the colors it started with.

    Dragging only repaints the color bar and the role sample. The project gets
    the result once, on release, so a drag is one undo step and does not
    reconfigure the renderer for every mouse move.
    """

    def __init__(self, host, *, split: bool, parent=None):
        super().__init__(parent)
        self.host, self.split = host, split
        self._base = None
        self._applied = None
        self._writing = self._dragging = False

        self.control = CanvasSliderSpinBox(timing_spin(-180, 180, suffix="°"))
        self.control.set_slider_range(-180, 180)
        self.control.setValue(0)
        slider = self.control._slider
        # The Fluent handle keeps its own presses, so the slider does not know
        # it is held and would write on every move.
        slider.handle.pressed.connect(lambda: slider.setSliderDown(True))
        slider.handle.released.connect(lambda: slider.setSliderDown(False))
        slider.valueChanged.connect(self._preview)
        self.control.valueChanged.connect(self._write)
        slider.sliderReleased.connect(self._end_preview)
        for widget in (slider, self.control._spin):
            icon_tip(widget, "色相")

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(caption(QLabel("色相")))
        row.addWidget(self.control, 1)
        self.hide()

    def make_button(self, parent) -> TransparentToggleToolButton:
        button = TransparentToggleToolButton(_hue_ring_icon(), parent)
        icon_tip(button, "调整色相")
        button.setFixedSize(30, 30)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        # The accent fill would swallow the ring's own red.
        checked = "TransparentToggleToolButton:checked {{ background: rgba({0}, {0}, {0}, {1}); border: none; }}"
        setCustomStyleSheet(button, checked.format(0, 0.12), checked.format(255, 0.18))
        button.toggled.connect(self._open)
        return button

    def _open(self, opened: bool) -> None:
        self.reset()
        self.setVisible(opened)

    def reset(self) -> None:
        """The current colors become the new zero."""
        self._base = self._applied = None
        with QSignalBlocker(self.control):
            self.control.setValue(0)

    def sync(self, slot, fill) -> None:
        """Any other edit, undo, or another color slot starts over from zero."""
        if self._base is not None and not self._writing and self._applied != (slot, fill):
            self.reset()

    def _current(self):
        return self.host._current_fill_slot(), self.host._current_paint_fill()

    def _changes(self, degrees: int) -> dict:
        if self._base is None:
            self._applied = self._current()
            self._base = self._applied[1]
        fill = self._base
        if self.split:
            stops, _ = shift_gradient_hue(self.host._fill_stops(fill, split=True), degrees)
            return {"split_stops": stops}
        stops, route = shift_gradient_hue(self.host._fill_stops(fill), degrees, fill.gradient_path)
        return {"gradient_stops": stops, "start_color": stops[0][1], "end_color": stops[-1][1],
                "gradient_path": route}

    def _preview(self, degrees: int) -> None:
        if self.control._slider.isSliderDown():
            self._dragging = True
            self.host._preview_current_fill(**self._changes(degrees))

    def _write(self, degrees: int) -> None:
        changes = self._changes(degrees)
        self._writing = True
        try:
            if self._dragging:
                self.host.styleEditBoundary.emit()
            self.host._update_current_fill(**changes)
            if self._dragging:
                self.host.styleEditBoundary.emit()
        finally:
            self._writing = False
        self._applied = self._current()

    def _end_preview(self) -> None:
        if self._dragging:
            self._dragging = False
            self.host._end_fill_preview()
