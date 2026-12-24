"""Mac trackpad gestures on the canvases of the property panel."""

import pytest
from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt
from PyQt6.QtGui import QNativeGestureEvent, QPointingDevice, QWheelEvent
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

from krok_helper.subtitle_render.domain.models import LyricsLayout, Style
from krok_helper.subtitle_render.frontend.properties.layout_stage import LayoutStage
from krok_helper.subtitle_render.frontend.properties.roles.canvas import RoleCanvas
from krok_helper.subtitle_render.frontend.properties.roles.fills import RadialGradientPad
from krok_helper.subtitle_render.frontend.widgets import trackpad


@pytest.fixture
def root(qtbot, monkeypatch):
    monkeypatch.setattr(trackpad.sys, "platform", "darwin")
    widget = QWidget()
    qtbot.addWidget(widget)
    return widget


def _stage(root, enlarged):
    stage = LayoutStage(LyricsLayout(line_alignments=["left", "right"]), Style(), (1920, 1080), root)
    stage.set_enlarged(enlarged)
    stage.canvas.resize(900, 600)
    return stage.canvas, lambda: stage.canvas.viewport()[0]


def _pad(root):
    pad = RadialGradientPad(root, expanded=True)
    pad.resize(600, 500)
    return pad, pad._box_rect


def _role(root):
    canvas = RoleCanvas(root, QPushButton(root))
    canvas.resize(600, 250)

    def picture():
        rect = QRectF(0, 0, 100 * canvas.zoom, 100 * canvas.zoom)
        rect.moveCenter(canvas.area(1).center() + canvas.pan)
        return rect

    return canvas, picture


def _scroll(widget, pixels, phase=Qt.ScrollPhase.ScrollUpdate, modifiers=Qt.KeyboardModifier.NoModifier):
    pos = QPointF(widget.rect().center())
    event = QWheelEvent(pos, widget.mapToGlobal(pos), QPoint(*pixels), QPoint(*pixels) * 2,
                        Qt.MouseButton.NoButton, modifiers, phase, False)
    QApplication.sendEvent(widget, event)
    return event.isAccepted()


@pytest.mark.parametrize("make", [lambda root: _stage(root, False), _pad, _role], ids=["layout", "gradient", "role"])
def test_pinch_zooms_about_the_pointer(root, make):
    canvas, picture = make(root)
    pointer = QPointF(canvas.width() * .8, canvas.height() * .7)

    def under_pointer():
        rect = picture()
        return (pointer.x() - rect.x()) / rect.width(), (pointer.y() - rect.y()) / rect.height()

    before, width = under_pointer(), picture().width()
    for step in (.25, .2):
        QApplication.sendEvent(canvas, QNativeGestureEvent(
            Qt.NativeGestureType.ZoomNativeGesture, QPointingDevice.primaryPointingDevice(), 2,
            pointer, pointer, canvas.mapToGlobal(pointer), step, QPointF()))
    assert picture().width() == pytest.approx(width * 1.5)
    assert under_pointer() == pytest.approx(before)


@pytest.mark.parametrize("make", [lambda root: _stage(root, True), _pad], ids=["layout", "gradient"])
def test_two_fingers_pan_in_a_window_without_losing_the_picture(root, make):
    canvas, picture = make(root)
    start = picture()
    assert _scroll(canvas, (30, -12))
    assert picture().topLeft() == start.topLeft() + QPointF(30, -12)
    assert picture().size() == start.size()
    for flick in ((9000, 9000), (-9000, -9000)):
        _scroll(canvas, flick, Qt.ScrollPhase.ScrollMomentum)
        assert picture().intersects(QRectF(canvas.rect()))


@pytest.mark.parametrize("make", [lambda root: _stage(root, False), _role], ids=["layout", "role"])
def test_two_fingers_still_scroll_the_page_around_an_inline_canvas(root, make):
    canvas, picture = make(root)
    start = picture()
    assert not _scroll(canvas, (0, -40))
    assert picture() == start


def test_role_zoom_depends_on_the_distance_scrolled_not_on_the_number_of_events(root):
    zooms = []
    for steps in ([60], [0] + [3] * 20 + [0]):
        canvas, _ = _role(root)
        for pixels in steps:
            _scroll(canvas, (0, pixels), modifiers=Qt.KeyboardModifier.ControlModifier)
        zooms.append(canvas.zoom)
    assert zooms == pytest.approx([1.15, 1.15])
