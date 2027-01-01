"""Color editor interactions, RGBA fidelity and shared-dialog lifecycle."""

import math
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QContextMenuEvent, QDragEnterEvent, QDropEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QColorDialog, QDialog, QLabel, QSpinBox, QWidget

from krok_helper.subtitle_render.frontend.properties import color_controls as colors
from krok_helper.subtitle_render.frontend.properties.color_picker_widgets import (
    HueSaturationPlane, HueSaturationWheel,
)
from krok_helper.workspace_switcher import WorkspaceSwitcher
from krok_helper.subtitle_render.settings.store import SubtitleRenderSettingsStore


@pytest.fixture
def qapp():
    return QApplication.instance()


@pytest.fixture
def dialog(qapp):
    colors.clear_recent_colors()
    colors.clear_custom_colors()
    widget = colors._ColorDialog(QColor("#804093E9"))
    widget.show()
    qapp.processEvents()
    yield widget
    widget.close()
    colors.clear_recent_colors()
    colors.clear_custom_colors()


def rgba(color):
    return color.name(QColor.NameFormat.HexArgb).upper()


def switch_picker(dialog, mode):
    QTest.mouseClick(dialog._picker_mode_switch._items[mode], Qt.MouseButton.LeftButton)
    assert dialog._picker_mode_switch.currentRouteKey() == mode


def test_picker_defaults_to_wheel_and_reuses_workspace_tab_style(dialog):
    assert isinstance(dialog._picker_mode_switch, WorkspaceSwitcher)
    assert [item.accessibleName() for item in dialog._picker_mode_switch._items.values()] == ["色盘", "调色板"]
    assert dialog._picker_mode_switch.currentRouteKey() == "wheel"
    assert dialog._picker_stack.currentWidget() is dialog._color_wheel
    assert dialog._color_wheel.isVisible()
    assert not dialog._color_plane.isVisible()
    assert isinstance(dialog._color_plane, HueSaturationPlane)


def test_detail_modes_default_simple_and_remember_choice_independently(dialog, qapp):
    assert isinstance(dialog._detail_mode_switch, WorkspaceSwitcher)
    assert dialog._detail_mode_switch.currentRouteKey() == "simple"
    assert [i.accessibleName() for i in dialog._detail_mode_switch._items.values()] == ["简约", "专业"]
    assert dialog._pro_channels.isHidden()
    switch_picker(dialog, "palette")
    before = rgba(dialog.currentColor())
    changes = []
    dialog.currentColorChanged.connect(changes.append)
    dialog._detail_mode_switch.setCurrentItem("pro")
    assert dialog._pro_channels.isVisible()
    assert dialog._value_slider.isHidden() and dialog._alpha_slider.isHidden()
    assert rgba(dialog.currentColor()) == before
    assert changes == []
    saved = SubtitleRenderSettingsStore().load()
    assert saved["color_picker_mode"] == "palette"
    assert saved["color_picker_detail_mode"] == "pro"
    dialog.reject()
    reopened = colors._ColorDialog(QColor(before))
    reopened.show()
    qapp.processEvents()
    assert reopened._pro_channels.isVisible()
    assert reopened._picker_stack.currentWidget() is reopened._color_plane
    reopened.close()


@pytest.mark.parametrize("channel,value", [("red", 128), ("green", 17), ("blue", 249)])
def test_pro_rgb_channels_change_only_requested_byte_and_sync_other_controls(dialog, channel, value):
    dialog._detail_mode_switch.setCurrentItem("pro")
    before = dialog.currentColor().getRgb()
    dialog._pro_channels.spins[channel].setValue(value)
    expected = list(before)
    expected[{"red": 0, "green": 1, "blue": 2}[channel]] = value
    assert dialog.currentColor().getRgb() == tuple(expected)
    assert dialog._hex_edit.text() == rgba(dialog.currentColor())
    assert dialog._color_wheel.hue == pytest.approx(dialog._hue)
    for c, byte in zip(("red", "green", "blue"), expected):
        assert dialog._pro_channels.spins[c].value() == byte


def use_normalized_channels(dialog):
    dialog._detail_mode_switch.setCurrentItem("pro")
    QTest.mouseClick(dialog._pro_channels._numeric_mode_switch._items["normalized"], Qt.MouseButton.LeftButton)
    assert dialog._pro_channels._numeric_mode_switch.currentRouteKey() == "normalized"
    return dialog._pro_channels


def test_ue_linear_rgb_hsv_hdr_and_exposure_preserve_the_authored_value(dialog):
    from krok_helper.subtitle_render.domain.color import linear_rgba
    dialog.setCurrentColor(QColor('#808080'))
    before = dialog.current_color_value()
    dialog._detail_mode_switch.setCurrentItem('pro')
    controls = dialog._pro_channels
    controls._numeric_mode_switch.setCurrentItem('linear')
    assert controls.spins['red'].value() == .216
    assert all(spin.decimals() == 3 for spin in controls.spins.values())
    assert dialog.current_color_value() == before
    dialog.set_color_value('linear(1,0.045,0,0.5)')
    assert controls.spins['hue'].value() == pytest.approx(2.7)
    controls.spins['red'].setValue(10)
    assert linear_rgba(dialog.current_color_value()) == (10, .045, 0, .5)
    assert controls.spins['hue'].value() == pytest.approx(.27)
    assert controls.spins['pro_value'].value() == 10
    controls.editFinished.emit()
    assert controls.spins['red'].value() == 10
    value = dialog.current_color_value()
    dialog._exposure_spin.setValue(-4)
    assert dialog.current_color_value() == value
    for mode in ('standard', 'normalized', 'linear'):
        controls._numeric_mode_switch.setCurrentItem(mode)
        assert dialog.current_color_value() == value
    dialog.accept()
    selected = dialog.selectedColor()
    assert colors.selected_color_value(selected) == value
    dialog.remember_selected_color(selected)
    reopened = colors._ColorDialog(colors.editing_color(value))
    assert reopened.current_color_value() == value
    assert colors.selected_color_value(colors.recent_colors()[0]) == value
    reopened._recent_list.tiles[0].click()
    assert reopened.current_color_value() == value
    reopened.close()


def test_ue_linear_black_retains_hue_and_hdr_edits_emit_with_same_sdr_preview(dialog):
    dialog._pro_channels._numeric_mode_switch.setCurrentItem('linear')
    dialog.set_color_value('linear(0,0,0,1)')
    for channel, value in [('hue', 210), ('saturation', .8), ('pro_value', 2)]:
        dialog._pro_channels.spins[channel].setValue(value)
    assert dialog._pro_channels.spins['hue'].value() == pytest.approx(210)
    dialog.set_color_value('linear(2,0,0,1)')
    changes = []
    dialog.colorValueChanged.connect(changes.append)
    dialog._pro_channels.spins['red'].setValue(3)
    assert changes == ['linear(3.0,0.0,0.0,1.0)']


def test_srgb_edits_of_linear_colors_preserve_unedited_hdr_channels_and_alpha(dialog):
    from krok_helper.subtitle_render.domain.color import linear_rgba, srgb_to_linear
    dialog.set_color_value('linear(10,5,0,0.5)')
    dialog._pro_channels._numeric_mode_switch.setCurrentItem('standard')
    dialog._pro_channels.spins['blue'].setValue(128)
    assert linear_rgba(dialog.current_color_value()) == pytest.approx((10, 5, srgb_to_linear(128/255), .5))
    dialog._pro_channels._numeric_mode_switch.setCurrentItem('normalized')
    dialog._pro_channels.spins['pro_alpha'].setValue(.25)
    assert linear_rgba(dialog.current_color_value()) == pytest.approx((10, 5, srgb_to_linear(128/255), .25))


def test_property_paint_picker_commits_linear_value_instead_of_its_display_hex(qapp, monkeypatch):
    from krok_helper.subtitle_render.frontend.properties import property_panel as pp
    from krok_helper.subtitle_render.domain.models import Style
    panel = pp.PropertyPanel()
    panel.set_style(Style())
    value = 'linear(10.0,0.045,0.0,0.5)'
    monkeypatch.setattr(pp, '_select_color', lambda *args: colors.editing_color(value))
    panel._choose_paint_color('color')
    assert panel._current_paint_fill().color == value
    assert panel._paint_solid_btn.color == value
    panel.close()


@pytest.mark.parametrize("value", ["#00123456", "#804093E9", "#FFFFFFFF", "#00000000"])
def test_numeric_range_switch_preserves_color_hsv_and_pending_hex(dialog, value):
    dialog.setCurrentColor(QColor(value))
    if dialog._value == 0:
        dialog._set_pro_channel("hue", 213.4)
    before = dialog.currentColor().getRgbF()
    state = dialog._hue, dialog._saturation, dialog._value
    dialog._hex_edit.setText("#12ZZ")
    dialog._edit_hex("#12ZZ")
    changes = []
    dialog.currentColorChanged.connect(changes.append)
    controls = use_normalized_channels(dialog)
    for mode in ("standard", "normalized", "standard", "normalized"):
        controls._numeric_mode_switch.setCurrentItem(mode)
        assert dialog.currentColor().getRgbF() == before
        assert (dialog._hue, dialog._saturation, dialog._value) == state
        assert dialog._hex_edit.text() == "#12ZZ"
        assert not dialog._ok_button.isEnabled()
    assert changes == []
    for spin in controls.spins.values():
        assert (spin.minimum(), spin.maximum(), spin.decimals(), spin.suffix()) == (0, 1, 3, "")
        assert spin.singleStep() == .001
    for channel, byte in zip(("red", "green", "blue", "pro_alpha"), dialog.currentColor().getRgb()):
        assert controls.spins[channel].value() == round(byte / 255, 3)


@pytest.mark.parametrize("channel,index", [("red", 0), ("green", 1), ("blue", 2), ("pro_alpha", 3)])
@pytest.mark.parametrize("value,byte", [(0, 0), (.123, 31), (0.5, 128), (1, 255)])
def test_normalized_rgba_input_changes_only_requested_component(dialog, channel, index, value, byte):
    controls = use_normalized_channels(dialog)
    expected = list(dialog.currentColor().getRgb())
    expected[index] = byte
    controls.spins[channel].setValue(value)
    assert dialog.currentColor().getRgb() == tuple(expected)
    actual = dialog.currentColor().getRgbF()[index]
    assert actual == pytest.approx(value, abs=1 / 65535)
    assert controls.sliders[channel].value == (round(actual * 1000) if index == 3 else byte)
    controls._numeric_mode_switch.setCurrentItem("standard")
    assert controls.spins[channel].value() == (round(actual * 100, 1) if index == 3 else byte)


@pytest.mark.parametrize("channel,index", [("red", 0), ("green", 1), ("blue", 2), ("pro_alpha", 3)])
def test_normalized_input_retains_float_after_blur_sync_and_range_switch(dialog, qapp, channel, index):
    controls = use_normalized_channels(dialog)
    spin = controls.spins[channel]
    before = dialog.currentColor().getRgbF()
    QTest.mouseClick(spin.lineEdit(), Qt.MouseButton.LeftButton)
    qapp.processEvents()
    QTest.keyClicks(spin, "0.3")
    QTest.keyClick(spin, Qt.Key.Key_Tab)
    qapp.processEvents()
    assert spin.value() == .3
    assert dialog.currentColor().getRgbF()[index] == pytest.approx(.3, abs=1 / 65535)
    for other_index in range(4):
        if other_index != index:
            assert dialog.currentColor().getRgbF()[other_index] == before[other_index]
    for mode in ("standard", "normalized"):
        controls._numeric_mode_switch.setCurrentItem(mode)
    dialog._sync_controls()
    assert spin.value() == .3
    # The hex view is quantized, but accepting must return the editing color.
    dialog.accept()
    assert dialog.selectedColor().getRgbF()[index] == pytest.approx(.3, abs=1 / 65535)


def test_normalized_float_edits_emit_changes_within_same_byte_and_preserve_other_channels(dialog):
    controls = use_normalized_channels(dialog)
    controls.spins["red"].setValue(.3)
    before = dialog.currentColor()
    changes = []
    dialog.currentColorChanged.connect(changes.append)
    controls.spins["red"].setValue(.301)
    assert dialog.currentColor().red() == before.red()
    assert len(changes) == 1
    assert changes[0].redF() == pytest.approx(.301, abs=1 / 65535)
    controls.spins["green"].setValue(.3)
    controls.spins["pro_alpha"].setValue(.3)
    dialog._sync_controls()
    assert controls.spins["red"].value() == .301
    assert controls.spins["green"].value() == .3
    assert controls.spins["pro_alpha"].value() == .3


def test_normalized_hsv_retains_black_state_and_sliders_keep_conventional_scale(dialog):
    dialog.setCurrentColor(QColor("#80FF0000"))
    controls = use_normalized_channels(dialog)
    controls.spins["hue"].setValue(.6)
    controls.spins["saturation"].setValue(.7)
    controls.spins["pro_value"].setValue(0)
    controls._numeric_mode_switch.setCurrentItem("standard")
    assert controls.spins["hue"].value() == 216
    assert controls.spins["saturation"].value() == 70
    controls._numeric_mode_switch.setCurrentItem("normalized")
    controls.sliders["pro_value"]._set_value(1000)
    assert dialog._hue == pytest.approx(216)
    assert dialog._saturation == pytest.approx(.7)
    assert controls.spins["pro_value"].value() == 1
    assert dialog.currentColor() == QColor.fromHsvF(.6, .7, 1, 128 / 255)
    controls.spins["hue"].setValue(1)
    assert dialog._hue == 0
    assert controls.spins["hue"].value() == 0
    controls.sliders["hue"]._set_value(3599)
    assert dialog._hue == pytest.approx(359.9)
    assert controls.spins["hue"].value() == 1


def test_numeric_range_remembered_independently_without_overwriting_settings(dialog):
    store = SubtitleRenderSettingsStore()
    initial = {"color_picker_mode": "palette", "recent_colors": ["#80112233"], "future": {"k": 3}}
    store.save(initial)
    controls = use_normalized_channels(dialog)
    saved = store.load()
    assert saved.pop("color_picker_numeric_mode") == "normalized"
    assert saved.pop("color_picker_detail_mode") == "pro"
    assert saved == initial
    dialog._detail_mode_switch.setCurrentItem("simple")
    assert controls.isHidden()
    reopened = colors._ColorDialog(QColor("#804093E9"))
    assert reopened._detail_mode_switch.currentRouteKey() == "simple"
    assert reopened._pro_channels._numeric_mode_switch.currentRouteKey() == "normalized"
    reopened._detail_mode_switch.setCurrentItem("pro")
    assert reopened._pro_channels.spins["red"].value() == .251
    reopened.close()


@pytest.mark.parametrize("saved", [None, [], "invalid"])
def test_invalid_numeric_range_defaults_to_standard(dialog, saved):
    SubtitleRenderSettingsStore().save({"color_picker_numeric_mode": saved})
    dialog.set_initial_color(QColor("#123456"))
    controls = dialog._pro_channels
    assert controls._numeric_mode_switch.currentRouteKey() == "standard"
    assert controls.spins["red"].maximum() == 255
    assert controls.spins["hue"].suffix() == "°"


def test_pro_hsv_sliders_and_numbers_share_latent_black_state(dialog):
    dialog._detail_mode_switch.setCurrentItem("pro")
    controls = dialog._pro_channels
    controls.spins["hue"].setValue(213.4)
    controls.spins["saturation"].setValue(71)
    controls.spins["pro_value"].setValue(0)
    assert dialog.currentColor().value() == 0
    assert dialog._hue == pytest.approx(213.4)
    assert controls.spins["saturation"].value() == 71
    dialog._detail_mode_switch.setCurrentItem("simple")
    dialog._detail_mode_switch.setCurrentItem("pro")
    controls.sliders["pro_value"]._set_value(1000)
    assert dialog.currentColor().value() == 255
    assert dialog.currentColor().alpha() == 128
    assert dialog._hue == pytest.approx(213.4)
    assert dialog._saturation == pytest.approx(.71)
    controls.sliders["hue"]._set_value(3599)
    assert dialog._hue == pytest.approx(359.9)


def test_pro_alpha_preserves_rgb_and_typing_does_not_move_cursor(dialog):
    dialog._detail_mode_switch.setCurrentItem("pro")
    spin = dialog._pro_channels.spins["pro_alpha"]
    before = dialog.currentColor().getRgb()[:3]
    spin.setFocus()
    spin.selectAll()
    QTest.keyClicks(spin, "50.0")
    assert spin.value() == 50
    assert dialog.currentColor().alpha() == 128
    assert dialog.currentColor().getRgb()[:3] == before
    QTest.keyClick(spin, Qt.Key.Key_Tab)
    assert spin.value() == 50.2
    dialog._pro_channels.sliders["pro_alpha"]._set_value(0)
    assert dialog.currentColor().alpha() == 0
    assert dialog.currentColor().getRgb()[:3] == before


def test_switching_detail_mode_keeps_invalid_hex_and_exact_transparent_rgb(dialog, qapp):
    dialog.setCurrentColor(QColor("#00123456"))
    dialog._hex_edit.setFocus()
    dialog._hex_edit.selectAll()
    QTest.keyClicks(dialog._hex_edit, "#12ZZ")
    for mode in ("pro", "simple", "pro"):
        dialog._detail_mode_switch.setCurrentItem(mode)
        qapp.processEvents()
        assert dialog._hex_edit.text() == "#12ZZ"
        assert rgba(dialog.currentColor()) == "#00123456"
        assert not dialog._ok_button.isEnabled()


def test_pro_mode_saves_without_overwriting_other_preferences(dialog):
    store = SubtitleRenderSettingsStore()
    initial = {"color_picker_mode": "palette", "recent_colors": ["#80112233"], "future": {"k": 3}}
    store.save(initial)
    dialog._detail_mode_switch.setCurrentItem("pro")
    saved = store.load()
    assert saved.pop("color_picker_detail_mode") == "pro"
    assert saved == initial


@pytest.mark.parametrize("saved", [None, [], "invalid"])
def test_invalid_detail_mode_defaults_to_simple(dialog, saved):
    SubtitleRenderSettingsStore().save({"color_picker_detail_mode": saved})
    dialog.set_initial_color(QColor("#123456"))
    assert dialog._detail_mode_switch.currentRouteKey() == "simple"


@pytest.mark.parametrize("mode", ["wheel", "palette"])
@pytest.mark.parametrize("numeric_mode", ["standard", "normalized"])
def test_pro_controls_fit_small_window_and_rgb_can_be_typed(dialog, qapp, mode, numeric_mode):
    dialog._detail_mode_switch.setCurrentItem("pro")
    dialog._pro_channels._numeric_mode_switch.setCurrentItem(numeric_mode)
    switch_picker(dialog, mode)
    dialog.resize(700, 480)
    qapp.processEvents()
    for control in (dialog._picker_stack, dialog._hex_edit, dialog._screen_button,
                    dialog._ok_button, dialog._pro_channels._numeric_mode_switch,
                    *dialog._pro_channels.spins.values()):
        assert control.visibleRegion().boundingRect().height() == control.height()
    spin = dialog._pro_channels.spins["red"]
    assert spin.lineEdit().width() > 50
    spin.setFocus()
    spin.selectAll()
    QTest.keyClicks(spin, "0.502" if numeric_mode == "normalized" else "128")
    assert spin.value() == (0.502 if numeric_mode == "normalized" else 128)
    assert dialog.currentColor().red() == 128
    assert dialog.currentColor().alpha() == 128


@pytest.mark.parametrize("numeric_mode", ["standard", "normalized"])
@pytest.mark.parametrize("channel", ["red", "green", "blue", "pro_alpha", "hue", "saturation", "pro_value"])
def test_channel_single_click_selects_value_even_when_already_focused(dialog, qapp, numeric_mode, channel):
    dialog._detail_mode_switch.setCurrentItem("pro")
    dialog._pro_channels._numeric_mode_switch.setCurrentItem(numeric_mode)
    spin = dialog._pro_channels.spins[channel]
    editor = spin.lineEdit()
    before = dialog.currentColor().getRgbF()
    for _ in range(2):
        QTest.mouseClick(editor, Qt.MouseButton.LeftButton, pos=editor.rect().center())
        qapp.processEvents()
        assert editor.selectedText() == spin.cleanText()
        assert dialog.currentColor().getRgbF() == before
        QTest.keyClick(editor, Qt.Key.Key_Right)
        assert not editor.hasSelectedText()


@pytest.mark.parametrize("numeric_mode,text,value", [("standard", "128", 128), ("normalized", "0.502", .502)])
def test_channel_click_allows_replacement_and_keyboard_step(dialog, qapp, numeric_mode, text, value):
    dialog._detail_mode_switch.setCurrentItem("pro")
    dialog._pro_channels._numeric_mode_switch.setCurrentItem(numeric_mode)
    spin = dialog._pro_channels.spins["red"]
    QTest.mouseClick(spin.lineEdit(), Qt.MouseButton.LeftButton)
    qapp.processEvents()
    QTest.keyClicks(spin, text)
    assert spin.value() == value
    assert dialog.currentColor().red() == 128
    QTest.keyClick(spin, Qt.Key.Key_Up)
    assert spin.value() == pytest.approx(value + spin.singleStep())


def test_pro_rgba_and_hsv_span_full_width_below_picker_and_history(dialog, qapp):
    dialog._detail_mode_switch.setCurrentItem("pro")
    qapp.processEvents()
    channels = dialog._pro_channels
    empty_geometry = channels.geometry()
    dialog.set_recent_colors([QColor(index * 12, 80, 200) for index in range(20)])
    qapp.processEvents()
    assert channels.geometry() == empty_geometry
    assert channels.width() == dialog.width() - 32
    top = channels.mapTo(dialog, QPoint()).y()
    for upper in (dialog._picker_stack, dialog._recent_list):
        assert upper.mapTo(dialog, QPoint(0, upper.height())).y() <= top
    red, hue = channels.sliders["red"], channels.sliders["hue"]
    assert abs(red.width() - hue.width()) <= 1
    assert red.mapTo(dialog, QPoint()).x() < dialog.width() / 2
    assert hue.mapTo(dialog, QPoint()).x() > dialog.width() / 2
    for channel in ("red", "green", "blue", "pro_alpha"):
        assert channels.spins[channel].mapTo(dialog, QPoint()).x() < dialog.width() / 2
    assert channels.spins["hue"].mapTo(dialog, QPoint()).x() > dialog._recent_list.mapTo(dialog, QPoint()).x()


@pytest.mark.parametrize("value", ["#00000000", "#00123456", "#FFFFFFFF", "#804093E9", "#01010203", "#FEFEDCBA"])
def test_switching_picker_preserves_exact_rgba_and_emits_no_color_change(dialog, value):
    dialog.setCurrentColor(QColor(value))
    changes = []
    dialog.currentColorChanged.connect(changes.append)
    state = (dialog._hue, dialog._saturation, dialog._value)
    for mode in ("palette", "wheel", "palette", "wheel"):
        switch_picker(dialog, mode)
        assert rgba(dialog.currentColor()) == value
        assert (dialog._hue, dialog._saturation, dialog._value) == state
        expected = dialog._color_plane if mode == "palette" else dialog._color_wheel
        assert dialog._picker_stack.currentWidget() is expected
        assert expected.isVisible()
    assert changes == []


def test_old_palette_mouse_keyboard_and_dragging_still_work(dialog):
    switch_picker(dialog, "palette")
    plane = dialog._color_plane
    rect = plane.surface_rect()
    QTest.mouseClick(plane, Qt.MouseButton.LeftButton,
        pos=QPoint(round(rect.left() + rect.width() / 3), round(rect.top())))
    assert dialog.currentColor().green() == 233
    assert dialog.currentColor().red() <= 5
    assert dialog.currentColor().alpha() == 128
    hue = dialog._hue
    QTest.keyClick(plane, Qt.Key.Key_Right)
    assert dialog._hue == pytest.approx(hue + 1)
    QTest.keyClick(plane, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert dialog._saturation == pytest.approx(0.9)
    switch_picker(dialog, "wheel")
    assert dialog._color_wheel.hue == pytest.approx(dialog._hue)
    assert dialog._color_wheel.saturation == pytest.approx(0.9)
    switch_picker(dialog, "palette")
    QTest.mousePress(plane, Qt.MouseButton.LeftButton, pos=rect.topLeft().toPoint())
    QTest.mouseMove(plane, rect.bottomRight().toPoint())
    QTest.mouseRelease(plane, Qt.MouseButton.LeftButton, pos=rect.bottomRight().toPoint())
    assert dialog.currentColor().saturation() == 0


def test_picker_modes_share_latent_hue_and_saturation_while_black(dialog):
    dialog._set_hue_saturation(213.4, 0.71)
    dialog._set_value(0)
    for mode in ("palette", "wheel"):
        switch_picker(dialog, mode)
        assert dialog.currentColor().value() == 0
        surface = dialog._picker_stack.currentWidget()
        assert surface.hue == pytest.approx(213.4)
        assert surface.saturation == pytest.approx(0.71)
    dialog._set_value(255)
    assert dialog.currentColor().value() == 255
    assert dialog.currentColor().alpha() == 128


def test_switching_picker_keeps_unfinished_hex_input_and_dialog_size(dialog, qapp):
    dialog._hex_edit.setFocus()
    dialog._hex_edit.selectAll()
    QTest.keyClicks(dialog._hex_edit, "#12ZZ")
    assert not dialog._ok_button.isEnabled()
    before = dialog.size()
    for mode in ("palette", "wheel"):
        switch_picker(dialog, mode)
        qapp.processEvents()
        assert dialog._hex_edit.text() == "#12ZZ"
        assert not dialog._ok_button.isEnabled()
        assert dialog.size() == before


def test_picker_mode_is_saved_immediately_and_restored_after_cancel_and_reopen(dialog, qapp):
    switch_picker(dialog, "palette")
    assert SubtitleRenderSettingsStore().load()["color_picker_mode"] == "palette"
    dialog.reject()
    fresh = colors._ColorDialog(QColor("#20123456"))
    try:
        assert fresh._picker_mode_switch.currentRouteKey() == "palette"
        assert fresh._picker_stack.currentWidget() is fresh._color_plane
        assert rgba(fresh.currentColor()) == "#20123456"
        fresh.show()
        qapp.processEvents()
        switch_picker(fresh, "wheel")
        assert SubtitleRenderSettingsStore().load()["color_picker_mode"] == "wheel"
        dialog.set_initial_color(QColor("#FF456789"))
        assert dialog._picker_mode_switch.currentRouteKey() == "wheel"
    finally:
        fresh.close()
        fresh.deleteLater()


def test_picker_mode_survives_a_new_application_process(dialog, monkeypatch):
    switch_picker(dialog, "palette")
    dialog._detail_mode_switch.setCurrentItem("pro")
    # python -c doesn't inherit the tests directory that pytest adds to sys.path.
    tests_dir = Path(__file__).resolve().parent
    monkeypatch.setenv("PYTHONPATH", str(tests_dir), prepend=os.pathsep)
    child = subprocess.run([sys.executable, "-c", """
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QColor
from pytest import MonkeyPatch
from qt_offscreen import isolate_macos_window_effects
app = QApplication([])
from krok_helper.subtitle_render.frontend.properties.color_controls import _ColorDialog
with MonkeyPatch.context() as patch:
    isolate_macos_window_effects(app, patch)
    dialog = _ColorDialog(QColor('#123456'))
    print('picker_mode=' + dialog._picker_mode_switch.currentRouteKey())
    print('detail_mode=' + dialog._detail_mode_switch.currentRouteKey())
    dialog.close()
    dialog.deleteLater()
    app.processEvents()
"""], cwd=tests_dir.parent, capture_output=True, text=True, timeout=30)
    assert child.returncode == 0, child.stderr
    assert "picker_mode=palette" in child.stdout
    assert "detail_mode=pro" in child.stdout


def test_picker_mode_save_preserves_recent_colors_presets_and_output(dialog):
    store = SubtitleRenderSettingsStore()
    before = {"recent_colors": ["#80112233"], "style_presets": [{"name": "preset", "future": 1}],
              "output": {"codec": "h264", "future": True}, "future_settings": {"value": [1, 2]}}
    store.save(before)
    switch_picker(dialog, "palette")
    saved = store.load()
    assert saved.pop("color_picker_mode") == "palette"
    assert saved == before


@pytest.mark.parametrize("saved", [None, "unknown", ["palette"]])
def test_invalid_picker_preference_falls_back_to_wheel(dialog, saved):
    SubtitleRenderSettingsStore().save({"color_picker_mode": saved})
    dialog.set_initial_color(QColor("#804093E9"))
    assert dialog._picker_mode_switch.currentRouteKey() == "wheel"
    assert dialog._picker_stack.currentWidget() is dialog._color_wheel
    assert rgba(dialog.currentColor()) == "#804093E9"


@pytest.mark.parametrize("value", ["#00000000", "#00123456", "#FFFFFFFF", "#804093E9", "#01010203", "#FEFEDCBA"])
def test_dialog_load_and_alpha_only_edits_keep_exact_rgb(dialog, value):
    dialog.setCurrentColor(QColor(value))
    assert rgba(dialog.currentColor()) == value
    dialog._set_current_alpha(73)
    assert rgba(dialog.currentColor()) == "#49" + value[3:]
    assert dialog._alpha_slider.alpha == 73
    assert dialog._hex_edit.text() == "#49" + value[3:]


def test_dialog_uses_painted_surfaces_and_chinese_fluent_controls(dialog):
    assert not isinstance(dialog, QColorDialog)
    assert isinstance(dialog._color_wheel, HueSaturationWheel)
    assert dialog.findChildren(QColorDialog) == []
    label_texts = {
        label.text() for label in dialog.findChildren(QLabel)
        if not dialog.titleBar.isAncestorOf(label)
    }
    assert {"最近使用", "原色", "新色"} <= label_texts
    assert label_texts.isdisjoint({"选择颜色", "色相 / 饱和度", "颜色对比", "常用颜色", "明度", "不透明度", "色号"})
    assert dialog.findChildren(QSpinBox) == []
    assert not any(label.text().endswith("%") for label in dialog.findChildren(QLabel))
    assert dialog._original_swatch.height() == dialog._current_swatch.height() == 24
    assert dialog._original_swatch.width() >= dialog._original_swatch.height() * 4
    assert dialog._original_swatch.mapTo(dialog, QPoint()).y() == dialog._current_swatch.mapTo(dialog, QPoint()).y()
    assert dialog._original_swatch.mapTo(dialog, QPoint()).x() < dialog._current_swatch.mapTo(dialog, QPoint()).x()
    for caption, swatch in (("原色", dialog._original_swatch), ("新色", dialog._current_swatch)):
        label = next(label for label in dialog.findChildren(QLabel) if label.text() == caption)
        assert label.mapTo(dialog, QPoint()).y() < swatch.mapTo(dialog, QPoint()).y()
        assert label.mapTo(dialog, QPoint()).x() == swatch.mapTo(dialog, QPoint()).x()
    assert dialog._delete_recent_button.text() == "删除当前色"
    assert not hasattr(dialog, "_save_recent_button")
    assert dialog._ok_button.text() == "确定"
    assert dialog._cancel_button.text() == "取消"
    assert dialog._screen_button.text() == "从屏幕取色"
    assert all("?" not in label.text() for label in dialog.findChildren(QLabel))
    for widget in (dialog._color_wheel, dialog._alpha_slider, dialog._hex_edit, dialog._recent_list):
        assert widget.isVisible()
        assert dialog.rect().contains(widget.mapTo(dialog, widget.rect().bottomRight()))


def _assert_custom_title_bar(dialog):
    assert dialog.titleBar.isVisible()
    if sys.platform != "darwin":
        assert dialog.windowFlags() & Qt.WindowType.FramelessWindowHint


@pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("QT_QPA_PLATFORM") != "cocoa",
    reason="macOS 原生标题栏需要显式设置 QT_QPA_PLATFORM=cocoa",
)
def test_color_dialog_hides_native_macos_buttons_on_reopen(dialog, qapp):
    assert qapp.platformName() == "cocoa"
    assert not dialog.isSystemButtonVisible()
    dialog.close()
    dialog.show()
    qapp.processEvents()
    assert not dialog.isSystemButtonVisible()


def test_color_dialog_has_a_real_fluent_window_without_a_mask(dialog):
    from qfluentwidgets import FluentTitleBar, MaskDialogBase
    from qframelesswindow import FramelessDialog

    assert isinstance(dialog, FramelessDialog)
    assert isinstance(dialog.titleBar, FluentTitleBar)
    assert not isinstance(dialog, MaskDialogBase)
    assert dialog.isWindow()
    _assert_custom_title_bar(dialog)
    assert not dialog.titleBar.minBtn.isVisible()
    assert not dialog.titleBar.maxBtn.isVisible()
    assert dialog._color_wheel.mapTo(dialog, QPoint()).y() >= dialog.titleBar.height()
    dialog.setWindowTitle("选择描边颜色")
    assert dialog.titleBar.titleLabel.text() == "选择描边颜色"
    dialog.resize(dialog.width() + 80, dialog.height() + 40)
    assert dialog.titleBar.width() == dialog.width()
    assert dialog.titleBar.canDrag(QPoint(180, 16))
    assert not dialog.titleBar.canDrag(dialog.titleBar.closeBtn.geometry().center())


def test_titlebar_close_rejects_the_dialog_without_recording_a_color(dialog):
    dialog.setCurrentColor(QColor("#60123456"))
    QTimer.singleShot(10, dialog.titleBar.closeBtn.click)
    assert dialog.exec() == QDialog.DialogCode.Rejected
    assert not dialog.selectedColor().isValid()
    assert colors.recent_colors() == []


def test_reopening_after_mouse_close_clears_pressed_state_and_allows_dragging(dialog, qapp):
    from qframelesswindow.titlebar.title_bar_buttons import TitleBarButtonState

    for _ in range(3):
        # click() skips the library's mousePressEvent and cannot reproduce this.
        QTest.mouseClick(dialog.titleBar.closeBtn, Qt.MouseButton.LeftButton)
        assert not dialog.isVisible()
        dialog.show()
        qapp.processEvents()
        assert dialog.titleBar.closeBtn._state == TitleBarButtonState.NORMAL
        assert not dialog.titleBar.closeBtn.isPressed()
        assert not dialog.titleBar.closeBtn.isDown()
        assert dialog.titleBar.canDrag(QPoint(180, 16))


def test_active_close_press_still_blocks_drag_and_hiding_clears_it(dialog, qapp):
    button = dialog.titleBar.closeBtn
    QTest.mousePress(button, Qt.MouseButton.LeftButton)
    assert button.isPressed() and button.isDown()
    assert not dialog.titleBar.canDrag(QPoint(180, 16))
    dialog.hide()
    assert not button.isPressed() and not button.isDown()
    dialog.show()
    qapp.processEvents()
    assert dialog.titleBar.canDrag(QPoint(180, 16))


def test_titlebar_drag_dispatch_works_immediately_after_mouse_close(dialog, qapp, monkeypatch):
    import importlib
    import sys
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QMouseEvent

    method = dialog.titleBar.mouseMoveEvent if sys.platform == "win32" else dialog.titleBar.mousePressEvent
    module = importlib.import_module(method.__func__.__module__)
    moves = []
    monkeypatch.setattr(module, "startSystemMove", lambda window, point: moves.append((window, point)))
    QTest.mouseClick(dialog.titleBar.closeBtn, Qt.MouseButton.LeftButton)
    dialog.show()
    qapp.processEvents()
    local = QPoint(180, 16)
    global_pos = dialog.titleBar.mapToGlobal(local)
    event_type = QEvent.Type.MouseMove if sys.platform == "win32" else QEvent.Type.MouseButtonPress
    event = QMouseEvent(event_type, QPointF(local), QPointF(global_pos),
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier)
    method(event)
    assert moves == [(dialog, global_pos)]


def test_shared_fluent_dialog_can_be_reowned_and_reopened(qapp):
    first, second = QWidget(), QWidget()
    first.show()
    second.show()
    colors.clear_recent_colors()
    try:
        for host in (first, second):
            def close_dialog():
                dialog = colors._shared_color_dialog
                try:
                    assert dialog.parentWidget() is None
                    assert dialog.windowHandle().transientParent() is host.windowHandle()
                    _assert_custom_title_bar(dialog)
                    assert dialog.titleBar.canDrag(QPoint(180, 16))
                    QTest.mouseClick(dialog.titleBar.closeBtn, Qt.MouseButton.LeftButton)
                    assert not dialog.isVisible()
                finally:
                    if dialog.isVisible():
                        dialog.reject()

            QTimer.singleShot(20, close_dialog)
            result = colors._select_color(QColor("#804093E9"), host, "选择颜色")
            assert not result.isValid()
            assert colors._shared_color_dialog.parentWidget() is None
            assert colors._shared_color_dialog.windowHandle().transientParent() is None
    finally:
        first.close()
        second.close()
        colors.clear_recent_colors()


def test_changing_color_owner_does_not_reparent_or_recreate_native_window(dialog, qapp):
    from PyQt6.QtCore import QEvent, QObject

    class ParentChanges(QObject):
        def __init__(self):
            super().__init__()
            self.count = 0

        def eventFilter(self, watched, event):
            if event.type() == QEvent.Type.ParentChange:
                self.count += 1
            return False

    owner = QWidget()
    owner.show()
    observer = ParentChanges()
    dialog.installEventFilter(observer)
    handle = dialog.windowHandle()
    native_id = int(dialog.winId())
    try:
        colors._adopt_color_dialog_owner(dialog, owner)
        assert dialog.windowHandle().transientParent() is owner.windowHandle()
        colors._release_color_dialog_owner(dialog)
        assert dialog.windowHandle().transientParent() is None
        assert dialog.windowHandle() is handle
        assert int(dialog.winId()) == native_id
        assert observer.count == 0
    finally:
        dialog.removeEventFilter(observer)
        owner.close()


def test_wheel_mouse_keyboard_and_black_recovery_preserve_chosen_hue(dialog):
    plane = dialog._color_wheel
    rect = plane.surface_rect()
    radius = rect.width() / 2
    green = rect.center() + QPointF(-radius / 2, -radius * math.sqrt(3) / 2)
    QTest.mouseClick(plane, Qt.MouseButton.LeftButton, pos=green.toPoint())
    assert dialog.currentColor().green() == 233  # The wheel preserves the current value.
    assert dialog.currentColor().red() <= 5  # Integer mouse coordinates round the hue slightly.
    assert dialog.currentColor().alpha() == 128
    hue = dialog._hue
    saturation = dialog._saturation
    QTest.keyClick(plane, Qt.Key.Key_Right)
    assert dialog._hue == pytest.approx(hue + 1)
    QTest.keyClick(plane, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert dialog._saturation == pytest.approx(saturation - 0.1)

    # Value down to black, change the hue there, then return to full brightness.
    QTest.keyClick(dialog._value_slider, Qt.Key.Key_Home)
    assert dialog.currentColor().value() == 0
    QTest.keyClick(plane, Qt.Key.Key_Right)
    remembered = dialog._hue
    QTest.keyClick(dialog._value_slider, Qt.Key.Key_End)
    assert dialog._hue == remembered
    assert dialog.currentColor().value() == 255
    assert dialog.currentColor().alpha() == 128


def test_alpha_slider_endpoints_and_keyboard_keep_rgb(dialog):
    slider = dialog._alpha_slider
    rect = slider.surface_rect()
    QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=rect.topLeft().toPoint())
    assert rgba(dialog.currentColor()) == "#004093E9"
    QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=rect.topRight().toPoint())
    assert rgba(dialog.currentColor()) == "#FF4093E9"
    QTest.keyClick(slider, Qt.Key.Key_Left)
    assert rgba(dialog.currentColor()) == "#FE4093E9"
    QTest.keyClick(slider, Qt.Key.Key_Home)
    assert dialog._alpha_slider.alpha == 0


def test_hex_edits_update_alpha_and_preview_without_rounding(dialog):
    dialog._hex_edit.setFocus()
    dialog._hex_edit.selectAll()
    QTest.keyClicks(dialog._hex_edit, "#20123456")
    assert rgba(dialog.currentColor()) == "#20123456"
    assert dialog._alpha_slider.alpha == 32
    assert dialog._hex_edit.text() == "#20123456"
    assert rgba(dialog._current_swatch.color) == "#20123456"


def test_invalid_hex_cannot_be_accepted_and_enter_does_not_dismiss(dialog):
    dialog._hex_edit.setFocus()
    dialog._hex_edit.selectAll()
    QTest.keyClicks(dialog._hex_edit, "#12ZZ")
    assert not dialog._ok_button.isEnabled()
    dialog.accept()
    assert dialog.isVisible()
    assert not dialog.selectedColor().isValid()
    dialog._hex_edit.selectAll()
    QTest.keyClicks(dialog._hex_edit, "#ABCDEF")
    QTest.keyClick(dialog._hex_edit, Qt.Key.Key_Return)
    assert dialog.isVisible()
    assert colors.recent_colors() == []
    assert rgba(dialog.currentColor()) == "#FFABCDEF"
    dialog._ok_button.click()
    assert rgba(dialog.selectedColor()) == "#FFABCDEF"


def test_color_sliders_use_the_full_editor_width(dialog):
    for slider in (dialog._value_slider, dialog._alpha_slider):
        assert slider.width() == dialog._hex_edit.width()
        assert slider.mapTo(dialog, QPoint()).x() == dialog._hex_edit.mapTo(dialog, QPoint()).x()


def test_dragging_wheel_and_alpha_tracks_the_cursor(dialog):
    plane = dialog._color_wheel
    rect = plane.surface_rect()
    QTest.mousePress(plane, Qt.MouseButton.LeftButton, pos=QPoint(round(rect.right()), round(rect.center().y())))
    QTest.mouseMove(plane, rect.center().toPoint())
    QTest.mouseRelease(plane, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())
    assert dialog.currentColor().saturation() == 0
    slider = dialog._alpha_slider
    rect = slider.surface_rect()
    QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=rect.topLeft().toPoint())
    QTest.mouseMove(slider, rect.topRight().toPoint())
    QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=rect.topRight().toPoint())
    assert dialog.currentColor().alpha() == 255


@pytest.mark.parametrize("hue, rgb", [
    (0, "#FF0000"), (60, "#FFFF00"), (120, "#00FF00"),
    (180, "#00FFFF"), (240, "#0000FF"), (300, "#FF00FF"),
])
def test_wheel_uses_standard_hsv_hue_angles(dialog, hue, rgb):
    wheel = dialog._color_wheel
    rect = wheel.surface_rect()
    angle = math.radians(hue)
    wheel._pick(rect.center() + QPointF(math.cos(angle), -math.sin(angle)) * (rect.width() / 2))
    assert wheel.hue == pytest.approx(hue)
    assert wheel.saturation == pytest.approx(1)
    # Only HS changes: the existing V and alpha remain independent.
    selected = dialog.currentColor()
    selected.setHsvF(selected.hsvHueF(), selected.hsvSaturationF(), 1)
    assert selected.name().upper() == rgb


def test_wheel_center_preserves_hue_and_drag_outside_clamps_to_rim(dialog):
    wheel = dialog._color_wheel
    wheel.set_color(213.5, 0.8)
    wheel._pick(wheel.surface_rect().center())
    assert wheel.hue == pytest.approx(213.5)
    assert wheel.saturation == 0
    rect = wheel.surface_rect()
    QTest.mousePress(wheel, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())
    outside = QPoint(wheel.width() + 40, round(rect.center().y()))
    QTest.mouseMove(wheel, outside)
    QTest.mouseRelease(wheel, Qt.MouseButton.LeftButton, pos=outside)
    assert wheel.hue == pytest.approx(0)
    assert wheel.saturation == 1


def test_odd_wheel_size_allows_mouse_to_reach_gray_and_red(qapp):
    wheel = HueSaturationWheel()
    wheel.resize(403, 401)
    wheel.set_color(227.5, 0.7)
    for y in (200, 201):
        QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=QPoint(201, y))
        assert wheel.saturation == 0
        assert wheel.hue == 227.5
    QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=QPoint(302, 201))
    assert wheel.hue == 0
    wheel.deleteLater()


def test_wheel_corners_do_not_change_color_and_circle_stays_round(dialog, qapp):
    wheel = dialog._color_wheel
    before = rgba(dialog.currentColor())
    surface = wheel.surface_image()
    assert surface.devicePixelRatio() == wheel.devicePixelRatioF()
    assert surface.pixelColor(0, 0).alpha() == 0
    QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=QPoint(1, 1))
    assert rgba(dialog.currentColor()) == before
    dialog.resize(dialog.width() + 120, dialog.height() + 30)
    qapp.processEvents()
    rect = wheel.surface_rect()
    assert rect.width() == rect.height()
    assert rect.center() == QPointF(wheel.width() / 2, wheel.height() / 2)
    assert wheel.surface_image() is not surface


def test_wheel_hue_wraps_and_handle_matches_fractional_hue(dialog):
    wheel = dialog._color_wheel
    wheel.set_color(359.75, 0.7)
    assert wheel.hue == 359.75
    QTest.keyClick(wheel, Qt.Key.Key_Right)
    assert wheel.hue == pytest.approx(0.75)
    point = wheel.handle_position()
    wheel._pick(point)
    assert wheel.hue == pytest.approx(0.75)
    assert wheel.saturation == pytest.approx(0.7)


@pytest.mark.parametrize("hue, saturation", [(0, 1), (60, 0.9), (120, 0.7),
    (180, 0.8), (240, 0.5), (300, 0.9), (33.5, 0.65), (359.5, 0.85)])
def test_wheel_painted_colors_agree_with_hsv_selection(dialog, hue, saturation):
    wheel = dialog._color_wheel
    image = wheel.surface_image()
    wheel.set_color(hue, saturation)
    assert wheel.surface_image() is image, "selection must reuse the cached disk"
    logical = wheel.handle_position() - wheel.surface_rect().topLeft()
    x, y = int(logical.x() * image.devicePixelRatio()), int(logical.y() * image.devicePixelRatio())
    x, y = min(x, image.width() - 2), min(y, image.height() - 2)
    actual = image.pixelColor(x, y)
    rect = wheel.surface_rect()
    dx = (x + 0.5) / image.devicePixelRatio() - rect.width() / 2
    dy = rect.height() / 2 - (y + 0.5) / image.devicePixelRatio()
    expected = QColor.fromHsvF((math.degrees(math.atan2(dy, dx)) % 360) / 360,
        min(math.hypot(dx, dy) / (rect.width() / 2), 1), 1)
    assert max(abs(a - b) for a, b in zip(actual.getRgb()[:3], expected.getRgb()[:3])) <= 3


def test_theme_switch_updates_dialog_and_keeps_current_rgba(dialog, qapp):
    from krok_helper.theme_workbench import (
        THEME_REFRESH_DELAY_MS, ThemeMode, _sync_fluent_theme, palette, theme,
    )

    previous_mode = theme.mode
    try:
        for mode, dark in ((ThemeMode.DARK, True), (ThemeMode.LIGHT, False)):
            theme.mode = mode
            _sync_fluent_theme(dark)
            # The host queues local styles until the next event loop turn.
            for _ in range(10):
                QTest.qWait(THEME_REFRESH_DELAY_MS // 2)
                if palette().panel_bg in dialog.styleSheet():
                    break
            assert palette().panel_bg in dialog.styleSheet()
            assert rgba(dialog.currentColor()) == "#804093E9"
            assert not dialog.grab().isNull()
    finally:
        theme.mode = previous_mode
        _sync_fluent_theme(theme.is_dark)
        qapp.processEvents()


def test_original_bar_restores_full_rgba_and_resets_between_opens(dialog):
    dialog.setCurrentColor(QColor("#20EF4444"))
    dialog._original_swatch.click()
    assert rgba(dialog.currentColor()) == "#804093E9"
    dialog.set_initial_color(QColor("#20665544"))
    dialog.setCurrentColor(QColor("#FFFFFF"))
    dialog._original_swatch.click()
    assert rgba(dialog.currentColor()) == "#20665544"
    assert not dialog.selectedColor().isValid()


def test_recent_colors_restore_alpha_and_hide_empty_rows(dialog):
    for value in ("#80445566", "#FFFFFF", "#60112233"):
        colors.record_recent_color(QColor(value))
    dialog.set_recent_colors(colors.recent_colors())
    assert [rgba(c) for c in colors.recent_colors()] == ["#60112233", "#FFFFFFFF", "#80445566"]
    tiles = dialog._recent_list.tiles
    assert tiles[1].isEnabled()
    assert tiles[1].isVisible()
    assert not tiles[3].isVisible()
    QTest.keyClick(dialog._alpha_slider, Qt.Key.Key_End)
    tiles[2].click()
    assert rgba(dialog.currentColor()) == "#80445566"
    assert dialog._alpha_slider.alpha == 128
    assert len(colors.recent_colors()) == 3  # Previewing history does not reorder it.
    assert tiles[2].isChecked()
    assert dialog._delete_recent_button.isEnabled()


def test_delete_recent_color_matches_rgba_and_keeps_the_preview(dialog):
    for value in ("#FF445566", "#80445566", "#123456"):
        colors.record_recent_color(QColor(value))
    dialog.set_recent_colors(colors.recent_colors())
    assert not dialog._delete_recent_button.isEnabled()
    dialog._recent_list.tiles[1].click()
    assert rgba(dialog._recent_list.selected_color) == "#80445566"
    dialog._delete_recent_button.click()
    assert [rgba(c) for c in colors.recent_colors()] == ["#FF123456", "#FF445566"]
    assert rgba(dialog.currentColor()) == "#80445566"
    assert not dialog._delete_recent_button.isEnabled()
    assert not any(tile.isChecked() for tile in dialog._recent_list.tiles)
    dialog._recent_list.tiles[1].click()
    assert dialog._delete_recent_button.isEnabled()
    dialog._delete_recent_button.click()
    dialog._recent_list.tiles[0].click()
    dialog._delete_recent_button.click()
    assert colors.recent_colors() == []
    assert dialog._recent_list._empty_hint.isVisible()
    assert all(not tile.isVisible() for tile in dialog._recent_list.tiles)


def test_editing_a_recent_color_clears_selection_without_deleting_another_entry(dialog):
    colors.record_recent_color(QColor("#80445566"))
    colors.record_recent_color(QColor("#FF445566"))
    dialog.set_recent_colors(colors.recent_colors())
    dialog._recent_list.tiles[1].click()
    QTest.keyClick(dialog._alpha_slider, Qt.Key.Key_PageDown)
    assert not dialog._delete_recent_button.isEnabled()
    dialog._delete_current_color()
    assert [rgba(c) for c in colors.recent_colors()] == ["#FF445566", "#80445566"]


@pytest.mark.parametrize("accept", [True, False])
def test_deleting_a_recent_color_stays_deleted_after_dialog_closes(qapp, monkeypatch, accept):
    colors.clear_recent_colors()
    colors.record_recent_color(QColor("#80112233"))
    host = QWidget()

    def fake_exec(self):
        self.show()
        self._recent_list.tiles[0].click()
        self._delete_recent_button.click()
        self.accept() if accept else self.reject()
        return self.result()

    monkeypatch.setattr(colors._ColorDialog, "exec", fake_exec)
    try:
        result = colors._select_color(QColor("#000000"), host, "选择颜色")
        assert result.isValid() == accept
        assert colors.recent_colors() == []
        if accept:
            assert rgba(result) == "#80112233"
        # A later session using the color again may legitimately remember it.
        dialog = colors._shared_color_dialog
        dialog.set_initial_color(QColor("#80112233"))
        dialog.remember_selected_color(QColor("#80112233"))
        assert [rgba(c) for c in colors.recent_colors()] == ["#80112233"]
    finally:
        host.close()
        colors.clear_recent_colors()


@pytest.mark.parametrize("name", ["_color_wheel", "_value_slider", "_alpha_slider"])
def test_focusing_color_handles_does_not_add_a_colored_outer_ring(dialog, qapp, name):
    widget = getattr(dialog, name)
    dialog._hex_edit.setFocus()
    qapp.processEvents()
    unfocused = widget.grab().toImage()
    widget.setFocus()
    qapp.processEvents()
    assert widget.hasFocus()
    assert widget.grab().toImage() == unfocused


def test_recent_history_uses_compact_grid_and_caps_at_20(dialog, qapp):
    for index in range(24):
        colors.record_recent_color(QColor(index, index, index, 128))
    dialog.set_recent_colors(colors.recent_colors())
    visible = [rgba(tile.color) for tile in dialog._recent_list.tiles]
    assert visible == [rgba(QColor(index, index, index, 128)) for index in range(23, 3, -1)]
    assert len(colors.recent_colors()) == 20
    qapp.processEvents()
    recent = dialog._recent_list
    scrollbar = recent.verticalScrollBar()
    assert scrollbar.maximum() == 0
    last = recent.tiles[-1]
    assert 24 <= last.width() < 80 and last.height() == 36
    assert recent.viewport().rect().contains(last.mapTo(recent.viewport(), last.rect().center()))
    assert recent.tiles[0].y() == recent.tiles[3].y()
    assert recent.tiles[4].y() > recent.tiles[0].y()
    recent.ensureWidgetVisible(last)
    qapp.processEvents()
    assert recent.viewport().rect().contains(last.mapTo(recent.viewport(), last.rect().center()))
    QTest.mouseClick(last, Qt.MouseButton.LeftButton)
    assert rgba(dialog.currentColor()) == rgba(last.color)
    chosen = rgba(dialog.currentColor())
    dialog._delete_recent_button.click()
    qapp.processEvents()
    assert scrollbar.value() == 0
    assert chosen not in [rgba(c) for c in colors.recent_colors()]
    assert not dialog._delete_recent_button.isEnabled()
    colors.record_recent_color(QColor())
    assert len(colors.recent_colors()) == 19


def test_recent_list_shows_empty_hint_and_expands_when_dialog_is_taller(dialog, qapp):
    recent = dialog._recent_list
    assert recent._empty_hint.isVisible()
    assert all(not tile.isVisible() for tile in recent.tiles)
    old_height = recent.height()
    dialog.resize(dialog.width(), dialog.height() + 100)
    qapp.processEvents()
    assert recent.height() >= old_height + 90
    colors.record_recent_color(dialog.currentColor())
    dialog.set_recent_colors(colors.recent_colors())
    assert not recent._empty_hint.isVisible()
    assert recent.tiles[0].isVisible()
    assert dialog._screen_button.mapTo(dialog, QPoint()).y() > dialog._hex_edit.mapTo(dialog, QPoint()).y()


@pytest.mark.parametrize("use_text", [True, False])
def test_drop_into_history_retains_rgba_and_refreshes_swatches(dialog, use_text):
    mime = QMimeData()
    if use_text:
        mime.setText("#20ABCDEF")
    else:
        mime.setColorData(QColor("#20ABCDEF"))
    enter = QDragEnterEvent(QPoint(4, 4), Qt.DropAction.CopyAction, mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    dialog._recent_list.dragEnterEvent(enter)
    assert enter.isAccepted()
    drop = QDropEvent(QPointF(4, 4), Qt.DropAction.CopyAction, mime,
                     Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    dialog._recent_list.dropEvent(drop)
    assert drop.isAccepted()
    assert rgba(dialog._recent_list.tiles[0].color) == "#20ABCDEF"
    dialog.reject()
    assert [rgba(c) for c in colors.recent_colors()] == ["#20ABCDEF"]


def test_dropping_on_scroll_viewport_reaches_the_history_list(dialog, qapp):
    mime = QMimeData()
    mime.setText("#40123456")
    viewport = dialog._recent_list.viewport()
    enter = QDragEnterEvent(QPoint(5, 5), Qt.DropAction.CopyAction, mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    qapp.sendEvent(viewport, enter)
    assert enter.isAccepted()
    drop = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime,
                     Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    qapp.sendEvent(viewport, drop)
    assert drop.isAccepted()
    assert rgba(dialog._recent_list.tiles[0].color) == "#40123456"


def test_embedded_singer_reuses_picker_for_solid_and_split_without_overwriting_edits(qapp, monkeypatch):
    from krok_helper.sug_compat import _patch_embedded_controls
    from strange_uta_game.frontend.singer.singer_interface import SingerEditDialog

    _patch_embedded_controls()
    singer = SingerEditDialog()
    singer.show()
    colors.prewarm_color_dialog()
    picker = colors._shared_color_dialog
    opened = []
    results = iter([True, False, True, True])

    def choose(self):
        assert self is picker
        assert self._rgb_only
        assert self.windowHandle().transientParent() == singer.windowHandle()
        opened.append(self.currentColor().name())
        self.setCurrentColor(QColor("#80224466"))
        if len(opened) == 4:
            singer._split_colors.clear()
        if next(results):
            self.accept()
        else:
            self.reject()
        return self.result()

    monkeypatch.setattr(colors._ColorDialog, "exec", choose)
    monkeypatch.setattr(picker, "remember_selected_color", lambda color: None)
    original = singer._color
    singer._on_pick_solid()
    assert singer._color == "#224466"
    singer._rb_split.setChecked(True)
    singer._split_colors = ["#112233", "#445566"]
    singer._on_pick_split_color(1)
    assert singer._split_colors == ["#112233", "#445566"]
    singer._on_pick_split_color(2)
    assert singer._split_colors == ["#112233", "#224466"]
    singer._on_pick_split_color(1)
    assert singer._split_colors == []
    assert opened == [original.lower(), "#112233", "#445566", "#112233"]
    singer.close()


def test_shared_dialog_accept_cancel_owner_and_original_reset(qapp, monkeypatch):
    host = QWidget()
    host.show()
    colors.clear_recent_colors()
    colors.record_recent_color(QColor("#80112233"))
    opened = []
    actions = iter([True, False])

    def fake_exec(self):
        opened.append((self.windowHandle().transientParent(), rgba(self._original_swatch.color)))
        self.show()
        self._recent_list.tiles[0].click()
        if next(actions):
            self.accept()
        else:
            self.setCurrentColor(QColor("#999999"))
            self.reject()
        return self.result()

    monkeypatch.setattr(colors._ColorDialog, "exec", fake_exec)
    try:
        picked = colors._select_color(QColor("#40AABBCC"), host, "选择描边颜色")
        assert rgba(picked) == "#80112233"
        picked = colors._select_color(QColor("#50DDEEFF"), host, "选择背景颜色")
        assert not picked.isValid()
        assert opened == [(host.windowHandle(), "#40AABBCC"), (host.windowHandle(), "#50DDEEFF")]
        assert colors._shared_color_dialog.parentWidget() is None
        assert colors._shared_color_dialog.windowTitle() == "选择背景颜色"
        assert [rgba(c) for c in colors.recent_colors()] == ["#80112233"]
    finally:
        host.close()
        colors.clear_recent_colors()


def test_theme_picker_and_subtitle_picker_share_window_but_keep_rgb_and_linear_separate(qapp, monkeypatch):
    from krok_helper.ui_kit import select_color

    host = QWidget()
    store = SubtitleRenderSettingsStore()
    hdr = "linear(2.0,0.25,0.0,0.5)"
    store.save({"color_picker_numeric_mode": "linear", "color_picker_detail_mode": "pro",
                "recent_colors": ["#80234567", "#FF234567"], "custom_colors": [hdr]})
    colors.prewarm_color_dialog()
    dialog = colors._shared_color_dialog
    controls = dialog._pro_channels
    reads = []
    load = dialog._picker_settings.load
    monkeypatch.setattr(dialog._picker_settings, "load", lambda: reads.append(True) or load())

    def pick_rgb():
        dialog.show()
        qapp.processEvents()
        assert len(reads) == 1
        assert dialog.current_color_value() == "#112233"
        assert controls._numeric_mode == "standard"
        assert controls._linear_button.isHidden()
        assert all(w.isHidden() for w in controls._alpha_widgets)
        assert dialog._exposure_spin.isHidden() and dialog._linear_hint.isHidden()
        controls._numeric_mode_switch.setCurrentItem("normalized")
        dialog._detail_mode_switch.setCurrentItem("simple")
        assert dialog._alpha_slider.isHidden() and dialog._value_slider.isVisible()
        dialog._detail_mode_switch.setCurrentItem("pro")
        for invalid in ("#8123", "#80112233"):
            dialog._hex_edit.setText(invalid)
            dialog._edit_hex(invalid)
            assert not dialog._ok_button.isEnabled()
        dialog._edit_hex("#abc")
        assert dialog.current_color_value() == "#AABBCC"
        dialog._recent_list.tiles[0].click()
        assert dialog.current_color_value() == "#234567"
        assert rgba(dialog._recent_list.selected_color) == "#80234567"
        dialog._custom_grid.tiles[0].click()
        assert dialog.currentColor().name() == colors.display_color(hdr).name()
        assert dialog.currentColor().alpha() == 255
        assert dialog._linear is None
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(dialog, "exec", pick_rgb)
    picked = select_color(QColor("#33112233"), host, "自选颜色", rgb_only=True)
    assert picked.alpha() == 255
    assert colors.selected_color_value(picked).startswith("#ff")
    saved = store.load()
    assert saved["color_picker_numeric_mode"] == "linear"
    assert saved["color_picker_rgb_numeric_mode"] == "normalized"
    assert saved["custom_colors"] == [hdr]
    assert "#80234567" in saved["recent_colors"]

    def pick_subtitle():
        dialog.show()
        qapp.processEvents()
        assert controls._numeric_mode == "linear"
        assert controls._linear_button.isVisible()
        assert all(w.isVisible() for w in controls._alpha_widgets)
        assert dialog._exposure_spin.isVisible()
        assert dialog.current_color_value() == hdr
        dialog._detail_mode_switch.setCurrentItem("simple")
        assert dialog._alpha_slider.isVisible()
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(dialog, "exec", pick_subtitle)
    selected = colors._select_color(colors.editing_color(hdr), host, "选择颜色")
    assert colors.selected_color_value(selected) == hdr
    assert dialog.windowHandle().transientParent() is None
    host.close()


def test_picker_keeps_active_edit_and_cancels_when_settings_close(qapp):
    from krok_helper.ui_kit import select_color

    owner = QDialog()
    owner.show()
    second = QWidget()
    colors.prewarm_color_dialog()
    picker = colors._shared_color_dialog
    observed = []

    def edit():
        picker.setCurrentColor(QColor("#13579b"))
        nested = select_color(QColor("#80ffffff"), second, "选择颜色")
        observed.append((nested.isValid(), picker.current_color_value(), picker.windowTitle(),
                         picker.windowHandle().transientParent() == owner.windowHandle()))
        owner.close()
        if picker.isVisible():
            picker.accept()

    QTimer.singleShot(50, edit)
    result = select_color(QColor("#123456"), owner, "自选颜色", rgb_only=True)
    assert observed == [(False, "#13579B", "自选颜色", True)]
    assert not result.isValid()
    assert picker.windowHandle().transientParent() is None
    second.close()


def test_escape_cancels_real_dialog_without_committing_history(dialog):
    QTimer.singleShot(10, lambda: QTest.keyClick(dialog, Qt.Key.Key_Escape))
    assert dialog.exec() == QDialog.DialogCode.Rejected
    assert not dialog.selectedColor().isValid()
    assert colors.recent_colors() == []


def test_screen_picker_hover_cancel_and_confirm(dialog, monkeypatch):
    class FakePicker(QWidget):
        colorPicked = pyqtSignal(QColor)
        colorHovered = pyqtSignal(QColor)
        finished = pyqtSignal()

        def start(self):
            pass

        def cancel(self):
            self.finished.emit()
            self.deleteLater()

    monkeypatch.setattr(colors, "ScreenColorPicker", FakePicker)
    dialog._screen_button.click()
    picker = dialog._screen_picker
    assert picker.parentWidget() is dialog
    picker.colorHovered.emit(QColor("#123456"))
    assert rgba(dialog.currentColor()) == "#FF123456"
    picker.cancel()
    assert rgba(dialog.currentColor()) == "#804093E9"
    assert colors.recent_colors() == []
    dialog._screen_button.click()
    picker = dialog._screen_picker
    colors.record_recent_color(QColor("#ABCDEF"))  # ScreenColorPicker records on confirmation.
    picker.colorPicked.emit(QColor("#ABCDEF"))
    picker.cancel()
    assert rgba(dialog.currentColor()) == "#FFABCDEF"
    assert rgba(dialog._recent_list.tiles[0].color) == "#FFABCDEF"


def test_reject_while_picking_cleans_up_overlay(dialog, monkeypatch):
    monkeypatch.setattr(colors.ScreenColorPicker, "start", lambda self: None)
    dialog._screen_button.click()
    picker = dialog._screen_picker
    dialog.reject()
    assert dialog._screen_picker is None
    assert not picker._active
    assert not picker._hover_timer.isActive()


def _custom_values(dialog):
    return [tile.property("colorValue") or None for tile in dialog._custom_grid.tiles]


def test_custom_colors_start_as_clickable_plus_slots_under_the_history(dialog, qapp):
    grid = dialog._custom_grid
    assert len(grid.tiles) == 8
    assert colors.custom_colors() == [None] * 8
    for tile in grid.tiles:
        assert tile.isVisible() and tile.isEnabled() and not tile.color.isValid()
        assert tile.accessibleName() == "保存当前颜色"
    caption = dialog._custom_caption
    assert caption.text() == "自定义颜色"
    y = lambda widget: widget.mapTo(dialog, QPoint()).y()
    assert y(dialog._recent_list) < y(caption) < y(grid.tiles[0]) < y(dialog._delete_recent_button)
    # Same tile size and column edges as the recent history grid.
    colors.record_recent_color(QColor("#123456"))
    dialog.set_recent_colors(colors.recent_colors())
    qapp.processEvents()
    recent, saved = dialog._recent_list.tiles[0], grid.tiles[0]
    assert saved.height() == recent.height() == 36
    assert saved.width() == recent.width()
    assert saved.mapTo(dialog, QPoint()).x() == recent.mapTo(dialog, QPoint()).x()
    assert grid.tiles[4].y() > grid.tiles[0].y() == grid.tiles[3].y()


@pytest.mark.parametrize("mode", ["simple", "pro"])
def test_custom_colors_fit_in_both_detail_modes(dialog, qapp, mode):
    dialog._detail_mode_switch.setCurrentItem(mode)
    qapp.processEvents()
    for tile in dialog._custom_grid.tiles:
        assert tile.isVisible()
        assert dialog.rect().contains(tile.mapTo(dialog, tile.rect().bottomRight()))
    assert (dialog._custom_grid.tiles[-1].mapTo(dialog, QPoint()).y()
            < dialog._delete_recent_button.mapTo(dialog, QPoint()).y())


def test_saving_a_custom_color_keeps_alpha_and_picking_restores_it(dialog, qapp):
    grid = dialog._custom_grid
    dialog.setCurrentColor(QColor("#60112233"))
    changes = []
    dialog.currentColorChanged.connect(changes.append)
    QTest.mouseClick(grid.tiles[0], Qt.MouseButton.LeftButton)
    assert colors.custom_colors()[0] == "#60112233"
    assert changes == []  # Saving does not change or accept the color.
    assert colors.recent_colors() == []
    assert rgba(grid.tiles[0].color) == "#60112233"
    assert grid.tiles[0].isChecked()
    assert grid.tiles[0].accessibleName() == "自定义颜色 #60112233"
    dialog.setCurrentColor(QColor("#FF445566"))
    assert not grid.tiles[0].isChecked()
    QTest.mouseClick(grid.tiles[0], Qt.MouseButton.LeftButton)
    assert rgba(dialog.currentColor()) == "#60112233"
    assert dialog._alpha_slider.alpha == 0x60
    assert colors.custom_colors()[0] == "#60112233"  # Picking does not move or resave it.
    assert colors.custom_colors()[1:] == [None] * 7


def test_custom_colors_persist_beside_history_and_across_dialogs(dialog, qapp):
    before = SubtitleRenderSettingsStore().load()
    before.update(recent_colors=["#80112233"], future={"k": 3})
    SubtitleRenderSettingsStore().save(before)
    dialog.set_color_value("linear(1.5, 0.25, 0, 0.5)")
    dialog._custom_grid.tiles[2].click()
    dialog.setCurrentColor(QColor("#20ABCDEF"))
    dialog._custom_grid.tiles[5].click()
    saved = SubtitleRenderSettingsStore().load()
    assert saved["recent_colors"] == ["#80112233"] and saved["future"] == {"k": 3}
    assert saved["custom_colors"][2].startswith("linear(")
    assert saved["custom_colors"][5] == "#20ABCDEF"
    reopened = colors._ColorDialog(QColor("#FFFFFF"))
    try:
        values = _custom_values(reopened)
        assert values[2].startswith("linear(") and values[5] == "#20ABCDEF"
        assert values.count(None) == 6
        reopened._custom_grid.tiles[2].click()
        assert reopened.current_color_value() == saved["custom_colors"][2]
    finally:
        reopened.close()


def test_saving_an_already_saved_color_does_not_duplicate_it(dialog):
    dialog.setCurrentColor(QColor("#80445566"))
    dialog._custom_grid.tiles[0].click()
    dialog._custom_grid.tiles[3].click()
    assert colors.custom_colors() == ["#80445566"] + [None] * 7
    assert dialog._custom_grid.tiles[0].isChecked()
    assert not dialog._custom_grid.tiles[3].color.isValid()
    # Same RGB with another alpha is a different color.
    dialog.setCurrentColor(QColor("#FF445566"))
    dialog._custom_grid.tiles[3].click()
    assert colors.custom_colors()[3] == "#FF445566"


def test_custom_color_menu_replaces_and_removes_a_slot(dialog, monkeypatch):
    grid = dialog._custom_grid
    for index, value in enumerate(("#11223344", "#FF556677")):
        dialog.setCurrentColor(QColor(value))
        grid.tiles[index].click()
    chosen = {}

    def fake_exec(menu, position):
        chosen["texts"] = [action.text() for action in menu.menuActions()]
        next(a for a in menu.menuActions() if a.text() == chosen["pick"]).trigger()

    monkeypatch.setattr(colors.RoundMenu, "exec", fake_exec)
    dialog.setCurrentColor(QColor("#40ABCDEF"))
    chosen["pick"] = "替换为当前色"
    grid._show_menu(0, QPoint())
    assert chosen["texts"] == ["替换为当前色", "删除"]
    assert colors.custom_colors()[:2] == ["#40ABCDEF", "#FF556677"]
    assert rgba(dialog.currentColor()) == "#40ABCDEF"
    chosen["pick"] = "删除"
    grid._show_menu(1, QPoint())
    assert colors.custom_colors() == ["#40ABCDEF"] + [None] * 7
    assert not grid.tiles[1].color.isValid() and grid.tiles[1].isEnabled()
    # Delete on a focused saved slot removes it; on a "+" slot it does nothing.
    grid.tiles[0].setFocus()
    QTest.keyClick(grid.tiles[0], Qt.Key.Key_Delete)
    assert colors.custom_colors() == [None] * 8
    QTest.keyClick(grid.tiles[0], Qt.Key.Key_Delete)
    assert colors.custom_colors() == [None] * 8
    assert rgba(dialog.currentColor()) == "#40ABCDEF"


def test_empty_custom_slots_have_no_context_menu(dialog, monkeypatch):
    shown = []
    monkeypatch.setattr(colors.RoundMenu, "exec", lambda menu, position: shown.append(menu))
    tile = dialog._custom_grid.tiles[0]
    QApplication.sendEvent(tile, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(4, 4)))
    assert shown == []
    dialog._custom_grid.tiles[0].click()
    QApplication.sendEvent(tile, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(4, 4)))
    assert len(shown) == 1


def test_full_custom_slots_pick_on_click_and_still_allow_replacement(dialog):
    grid = dialog._custom_grid
    values = [f"#FF{index:02X}2040" for index in range(8)]
    for index, value in enumerate(values):
        dialog.setCurrentColor(QColor(value))
        grid.tiles[index].click()
    assert colors.custom_colors() == values
    assert all(tile.color.isValid() for tile in grid.tiles)
    dialog.setCurrentColor(QColor("#80FEDCBA"))
    grid.tiles[7].click()  # No free slot: a click picks rather than overwriting.
    assert rgba(dialog.currentColor()) == values[7]
    assert colors.custom_colors() == values
    dialog.setCurrentColor(QColor("#80FEDCBA"))
    grid.replaceRequested.emit(4)
    assert colors.custom_colors() == values[:4] + ["#80FEDCBA"] + values[5:]


def test_delete_current_color_only_edits_the_history(dialog):
    colors.record_recent_color(QColor("#80445566"))
    dialog.set_recent_colors(colors.recent_colors())
    dialog._recent_list.tiles[0].click()
    dialog._custom_grid.tiles[0].click()
    assert dialog._custom_grid.tiles[0].isChecked() and dialog._recent_list.tiles[0].isChecked()
    dialog._delete_recent_button.click()
    assert colors.recent_colors() == []
    assert colors.custom_colors()[0] == "#80445566"
    assert dialog._custom_grid.tiles[0].isChecked()


def test_custom_color_store_ignores_stale_removals_and_bad_rows(tmp_path):
    from krok_helper.subtitle_render.settings.recent_colors import CustomColorStore

    settings = SubtitleRenderSettingsStore()
    data = settings.load()
    data["custom_colors"] = ["#123456", "bad", "#ff123456", None, 7, "#80ABCDEF"]
    settings.save(data)
    store = CustomColorStore(settings)
    # Short RGB is opaque ARGB; invalid rows and duplicates become empty slots.
    assert store.load() == ["#FF123456", None, None, None, None, "#80ABCDEF", None, None]
    store.remove(0, "#80ABCDEF")
    assert store.load()[0] == "#FF123456"
    store.remove(0, "#123456")
    assert store.load()[0] is None
    assert store.store(8, "#123456") is None and store.store(0, "nope") is None
    assert store.store(1, "#80abcdef") == 5
    store.clear()
    assert store.load() == [None] * 8
