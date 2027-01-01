"""Gestures shared by the expanded radial preview and its stop strip."""

from dataclasses import replace

import pytest
from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QColor, QKeyEvent, QNativeGestureEvent, QPointingDevice
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from krok_helper.subtitle_render.domain.paint import KaraokeColorState, PaintFill
from krok_helper.subtitle_render.frontend.properties import radial_gradient_dialog as radial
from krok_helper.subtitle_render.frontend.widgets import trackpad

LEFT = Qt.MouseButton.LeftButton
KEY = Qt.Key
STOPS = [(0, "#E2E3E9"), (48.339844, "#9FA2AA"), (100, "#5D6067")]


@pytest.fixture
def editor(qapp):
    fill = PaintFill(
        mode="gradient_radial", gradient_stops=STOPS, radial_center_x_pct=33.2,
        radial_center_y_pct=43.3, radial_radius_x_pct=68.7, radial_radius_y_pct=61.6,
        radial_rotation_deg=87.2,
    )
    dialog = radial.RadialGradientDialog()
    dialog.set_target(KaraokeColorState(text=fill), "text")
    dialog.show()
    dialog.mode_pill._buttons["color"].click()
    qapp.processEvents()
    edits = []
    dialog.fillEdited.connect(edits.append)
    yield dialog, dialog.pad, dialog.stops_editor, edits
    dialog.close()


def drag(pad, start, end):
    QTest.mousePress(pad, LEFT, pos=start.toPoint())
    QTest.mouseMove(pad, ((start + end) / 2).toPoint())
    QTest.mouseMove(pad, end.toPoint())
    QTest.mouseRelease(pad, LEFT, pos=end.toPoint())


def test_rotated_canvas_projection_selection_and_strip(editor):
    dialog, pad, strip, edits = editor
    geometry = pad.geometry_values()
    axis = pad.axis()
    for local in (QPointF(.6, .8), QPointF(-.8, -.6), QPointF(0, 1)):
        assert axis.fraction(axis.transform.map(local)) == pytest.approx(1.)
    point = axis.transform.map(QPointF(-.3, -.4))
    QTest.mouseClick(pad, LEFT, pos=point.toPoint())
    assert strip.selected_stop[0] == pytest.approx(50., abs=1)
    pad.finish_click()
    assert len(edits) == 1
    assert len(strip.stops) == 4
    assert strip.stops == edits[-1]["gradient_stops"]
    assert strip.stops[1] == STOPS[1]
    QTest.keyClick(pad, KEY.Key_Delete)
    dialog.flush_edits()
    assert strip.stops == STOPS
    QTest.keyClick(pad, KEY.Key_C)
    assert not pad.color_mode
    QTest.mouseClick(strip, LEFT, pos=strip._marker_center(STOPS[1][0]).toPoint())
    assert pad.color_mode and strip.selected_index == 1
    assert pad.geometry_values() == geometry and pad.rotation_deg == 87.2


def test_color_hover_cursors_follow_theme_without_editing(editor):
    from krok_helper.theme_workbench import ThemeMode, _sync_fluent_theme, theme

    _, pad, strip, edits = editor
    strip.select_stop(1)
    fraction = strip.selected_stop[0] / 100

    def hover(point):
        QTest.mouseMove(pad, point.toPoint())
        return pad.cursor()

    original = theme.mode
    rotations = []
    try:
        for mode in (ThemeMode.LIGHT, ThemeMode.DARK):
            theme.mode = mode
            _sync_fluent_theme(theme.is_dark)
            axis = pad.axis()
            assert hover(axis.center).shape() == Qt.CursorShape.OpenHandCursor
            assert hover(axis.center + axis.vector * .25).shape() == Qt.CursorShape.CrossCursor
            assert hover(axis.center - axis.vector * fraction).shape() == Qt.CursorShape.OpenHandCursor
            assert hover(QPointF(4, 4)).shape() == Qt.CursorShape.PointingHandCursor
            icon = hover(axis.handle).pixmap().toImage()
            assert not icon.isNull()
            rotations.append(icon)
        assert rotations[0] != rotations[1]
        assert strip.stops == STOPS and not edits
    finally:
        theme.mode = original
        _sync_fluent_theme(theme.is_dark)


def test_drag_marker_ring_and_direction_are_separate_edits(editor):
    dialog, pad, strip, edits = editor
    axis = pad.axis()
    geometry = pad.geometry_values()
    drag(pad, axis.center + axis.vector * .4834, axis.center + axis.vector * .70)
    assert strip.selected_stop[0] == pytest.approx(70., abs=1)
    assert len(edits) == 1
    point = axis.center - axis.vector * .7
    assert pad._color_hit(point, axis) == ("ring", 1)
    QTest.mouseMove(pad, point.toPoint())
    assert pad.cursor().shape() == Qt.CursorShape.OpenHandCursor
    drag(pad, point, axis.center - axis.vector * .36)
    assert strip.selected_stop[0] == pytest.approx(36., abs=1.5)
    assert len(edits) == 2
    drag(pad, axis.handle, axis.center + QPointF(0, -110))
    assert pad.axis().vector.y() < 0 and len(edits) == 2
    assert pad.geometry_values() == geometry and pad.rotation_deg == 87.2
    assert dialog.stop_position_spin.value() == pytest.approx(strip.selected_stop[0], abs=.001)
    assert pad._stops == strip.stops
    assert all("radial_rotation_deg" not in edit for edit in edits)


def test_overlapping_handles_endpoints_and_outside_never_move_geometry(editor):
    dialog, pad, strip, edits = editor
    axis = pad.axis()
    before = pad.geometry_values()
    for p, index in ((axis.center, 0), (axis.center + axis.vector, 2),
                     (axis.transform.map(QPointF(.88, .56)), 2)):
        drag(pad, p, axis.center + axis.vector * .38)
        assert strip.selected_index == index
        assert not dialog.stop_position_spin.isEnabled()
        QTest.keyClick(pad, KEY.Key_Delete)
        assert strip.stops == STOPS
    assert not edits and pad.geometry_values() == before
    close = [(0, "#000000"), (50, "#FF0000"), (50, "#00FF00"), (51, "#0000FF"), (100, "#FFFFFF")]
    dialog.set_target(KaraokeColorState(text=replace(dialog._fill, gradient_stops=close)), "text")
    for i, (_, point) in enumerate(axis.markers(close)):
        QTest.mouseClick(pad, LEFT, pos=point.toPoint())
        assert strip.selected_index == i
    assert not edits and strip.stops == close


@pytest.mark.parametrize("accepted", [False, True])
def test_double_click_live_preview_is_transactional(editor, monkeypatch, accepted):
    dialog, pad, strip, edits = editor

    def choose(current, parent, title, *, preview):
        preview("#FFA044")
        assert not edits and pad._stops == strip.stops
        assert strip.selected_stop[1] == "#FFA044"
        return QColor("#FFAA00") if accepted else QColor()

    monkeypatch.setattr(radial, "_select_color", choose)
    point = pad.axis().transform.map(QPointF(.4, .6)).toPoint()
    QTest.mouseClick(pad, LEFT, pos=point)
    QTest.mouseDClick(pad, LEFT, pos=point)
    QTest.mouseRelease(pad, LEFT, pos=point)
    assert not pad._pending_click.isActive()
    if accepted:
        assert len(edits) == 1 and len(strip.stops) == 4
        assert strip.selected_stop[1] == "#FFAA00"
    else:
        assert not edits and strip.stops == STOPS
    assert pad._stops == strip.stops


def test_momentary_shape_locks_until_release_and_escape_cancels(editor):
    dialog, pad, strip, edits = editor
    axis = pad.axis()
    p = axis.center.toPoint()
    end = p + QPointF(20, 18).toPoint()
    before = pad.geometry_values()
    QTest.keyPress(pad, KEY.Key_Alt)
    assert not pad.color_mode
    QTest.mousePress(pad, LEFT, pos=p)
    QTest.keyRelease(pad, KEY.Key_Alt)
    QTest.mouseMove(pad, end)
    assert not pad.color_mode and pad.geometry_values() != before
    QTest.keyClick(pad, KEY.Key_Escape)
    QTest.mouseRelease(pad, LEFT, pos=end)
    assert pad.color_mode and pad.geometry_values() == before
    QTest.mousePress(pad, LEFT, pos=(axis.center + axis.vector * .4834).toPoint())
    QTest.mouseMove(pad, end)
    assert strip.stops != STOPS and not edits
    QTest.keyClick(pad, KEY.Key_Escape)
    QTest.mouseRelease(pad, LEFT, pos=end)
    assert strip.stops == STOPS and not edits and dialog.isVisible()
    QTest.keyPress(pad, KEY.Key_Space)
    assert pad._hidden
    QTest.keyRelease(pad, KEY.Key_Space)
    assert not pad._hidden


@pytest.mark.parametrize("mode", ["shape", "color"])
def test_pinch_leaves_the_view_alone_during_a_drag(editor, monkeypatch, mode):
    dialog, pad, _, _ = editor
    monkeypatch.setattr(trackpad.sys, "platform", "darwin")
    dialog.mode_pill._buttons[mode].click()
    point = QPointF(pad.rect().center())

    def pinch():
        QApplication.sendEvent(pad, QNativeGestureEvent(
            Qt.NativeGestureType.ZoomNativeGesture, QPointingDevice.primaryPointingDevice(), 2,
            point, point, pad.mapToGlobal(point), .25, QPointF()))

    QTest.mousePress(pad, LEFT, pos=point.toPoint())
    assert pad.dragging
    pinch()
    assert pad.view_zoom == 1
    QTest.mouseRelease(pad, LEFT, pos=point.toPoint())
    pinch()
    assert pad.view_zoom == 1.25


def test_overlay_zoom_and_colour_shortcuts(editor):
    dialog, pad, strip, edits = editor
    dialog.guides_combo.setCurrentIndex(dialog.guides_combo.findData("all"))
    pad.zoom_view(1.2)
    axis = pad.axis()
    point = axis.center - axis.vector * .4834
    assert pad._color_hit(point, axis) == ("ring", 1)
    dialog.guides_combo.setCurrentIndex(dialog.guides_combo.findData("off"))
    assert pad._color_hit(point, axis)[0] != "ring"
    QTest.keyClick(pad, KEY.Key_G)
    QTest.keyClick(pad, KEY.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert pad.color_mode
    QTest.keyClick(pad, KEY.Key_C)
    pad.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, KEY.Key_C, Qt.KeyboardModifier.NoModifier, "c", True))
    assert not pad.color_mode
    QTest.keyClick(pad, KEY.Key_C)
    assert pad.color_mode and pad.view_zoom == 1.2
    QTest.mouseClick(pad, LEFT, pos=(axis.center + axis.vector * .4834).toPoint())
    assert not edits and strip.selected_index == 1
    QTest.keyClick(pad, KEY.Key_Left)
    assert strip.selected_stop[0] == pytest.approx(48.239844)
    QTest.keyClick(pad, KEY.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    assert strip.selected_stop[0] == pytest.approx(49.239844)
    dialog.flush_edits()
    assert edits[-1]["gradient_stops"] == strip.stops


def test_role_change_discards_provisional_click(editor):
    dialog, pad, strip, edits = editor
    point = pad.axis().transform.map(QPointF(.4, .6)).toPoint()
    QTest.mouseClick(pad, LEFT, pos=point)
    assert len(strip.stops) == 4
    dialog.set_target(KaraokeColorState(stroke=dialog._fill), "stroke")
    pad.finish_click()
    assert strip.stops == STOPS and not edits


def test_dragging_nearby_strip_stops_keeps_both_and_can_be_cancelled(editor):
    dialog, pad, strip, edits = editor
    stops = [*STOPS[:2], (54, "#FF8844"), STOPS[-1]]
    dialog.set_target(KaraokeColorState(text=replace(dialog._fill, gradient_stops=stops)), "text")
    start = strip._marker_center(54)
    QTest.mousePress(strip, LEFT, pos=start.toPoint())
    QTest.mouseMove(strip, strip._marker_center(80).toPoint())
    assert strip.stops != stops and pad._stops == strip.stops
    QTest.keyClick(strip, KEY.Key_Escape)
    QTest.mouseRelease(strip, LEFT, pos=start.toPoint())
    assert not edits and strip.stops == stops
    drag(strip, start, strip._marker_center(48.5))
    assert len(edits) == 1 and len(strip.stops) == 4
    assert strip.selected_stop[1] == "#FF8844"
    assert strip.stops == pad._stops
    assert STOPS[1] in strip.stops


def test_consecutive_drags_undo_individually_in_host(qapp):
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow

    win = SubtitleRenderWindow(embedded=False)
    panel = win._property_panel
    panel._update_current_fill(mode="gradient_radial", gradient_stops=STOPS)
    panel._radial_expand_btn.click()
    dialog = panel._radial_gradient_dialog
    dialog.mode_pill._buttons["color"].click()
    qapp.processEvents()
    win._clear_undo_history()
    pad = dialog.pad
    axis = pad.axis()
    drag(pad, axis.center + axis.vector * .4834, axis.center + axis.vector * .66)
    first = panel._current_paint_fill().gradient_stops
    drag(pad, axis.center + axis.vector * .66, axis.center + axis.vector * .28)
    second = panel._current_paint_fill().gradient_stops
    assert len(win._undo_stack) == 2 and second != first
    win._undo_edit()
    assert dialog.stops_editor.stops == first
    win._undo_edit()
    assert dialog.stops_editor.stops == STOPS
    win._redo_edit()
    assert dialog.stops_editor.stops == first
    dialog.close()
    win.close()
