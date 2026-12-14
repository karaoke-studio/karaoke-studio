"""Focused contracts for role color-page composition."""

from pathlib import Path

import pytest

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QToolButton, QWidget

from krok_helper.subtitle_render.frontend.properties.roles.color import (
    RoleColorPropertyPageBuilder,
)


class _AnchoredAction(QToolButton):
    def __init__(self, _panel, _first, _second, parent=None) -> None:
        super().__init__(parent)


class _Host:
    def __init__(self) -> None:
        self.fill_updates = []
        self.decoration_updates = []

    def _on_color_subject_changed(self):
        pass

    def _on_color_target_combo_changed(self):
        pass

    def _on_color_state_tab_changed(self, _state):
        pass

    def _on_color_subject_tab_changed(self, _subject):
        pass

    def _swap_karaoke_color_states(self):
        pass

    def _on_color_layer_pill_changed(self, _layer):
        pass

    def _update_current_fill(self, **changes):
        self.fill_updates.append(changes)

    def _update_shared_decoration(self, **changes):
        self.decoration_updates.append(changes)

    def _on_decoration_sync_toggled(self, _checked):
        pass

    def _make_solid_fill_page(self):
        return QWidget()

    def _make_gradient_fill_page(self):
        return QWidget()

    def _make_split_fill_page(self):
        return QWidget()

    def _make_image_fill_page(self):
        return QWidget()

    def _make_material_fill_page(self):
        return QWidget()

    def _on_ruby_colors_follow_main_toggled(self, _checked):
        pass

    def _apply_main_colors_to_ruby(self):
        pass

    def _set_ruby_color_controls_visible(self, _visible):
        pass


def _builder(host: _Host) -> RoleColorPropertyPageBuilder:
    return RoleColorPropertyPageBuilder(
        host,
        anchored_action_factory=_AnchoredAction,
        color_state_swap_icon=Path("missing.svg"),
        fill_mode_icons_provider=dict,
    )


def test_role_color_builder_preserves_tabs_layers_and_editor_order(qapp) -> None:
    host = _Host()
    section = _builder(host).make_section()

    assert section.header.text() == "颜色"
    assert host._color_state_combo.currentData() == "after"
    assert host._color_subject_combo.count() == 2
    assert host._color_layer_combo.count() == 5
    assert host._color_layer_pill.current() == "text"
    assert host._fill_mode_combo.count() == 7
    assert host._fill_mode_pill.current() == "solid"
    assert list(host._fill_mode_pill._buttons.keys()) == [
        "solid",
        "gradient_linear",
        "gradient_radial",
        "split_vertical",
        "image",
        "material",
    ]
    assert host._fill_editor_stack.count() == 5
    assert host._decoration_type_combo.count() == 3
    assert host._shadow_enabled_check.text() == "阴影"
    assert host._glow_enabled_check.text() == "发光"
    assert host._ruby_colors_follow_main_check.isChecked()


def test_role_color_builder_routes_fill_and_decoration_controls(qapp) -> None:
    host = _Host()
    _section = _builder(host).make_section()  # Keep the Qt parent alive through the edits.

    host._fill_mode_combo.setCurrentIndex(1)
    host._shadow_x_spin.setValue(4)
    host._glow_before_radius_spin.setValue(8)

    assert host.fill_updates == [{"mode": "gradient_horizontal"}]
    assert host.decoration_updates == [
        {"shadow_offset_x": 4},
        {"glow_before_radius_px": 8},
    ]


def test_gradient_upgrade_paint_serialization_roundtrip_and_legacy_omission() -> None:
    from krok_helper.subtitle_render.domain.paint import (
        PaintFill,
        effective_gradient_angle_deg,
    )
    from krok_helper.subtitle_render.serialization.paint import (
        paint_fill_from_dict,
        paint_fill_to_dict,
    )

    legacy = PaintFill(mode="gradient_vertical", start_color="#FF0000", end_color="#0000FF")
    legacy_payload = paint_fill_to_dict(legacy)
    assert "gradient_angle_deg" not in legacy_payload
    assert legacy.gradient_space == legacy_payload["gradient_space"] == "glyph"
    # 模拟完全省略范围的老工程，同时验证三个已保存的合法值。
    del legacy_payload["gradient_space"]
    assert paint_fill_from_dict(legacy_payload).gradient_space == "glyph"
    for scope in ("glyph", "line", "canvas"):
        restored = paint_fill_from_dict({**legacy_payload, "gradient_space": scope})
        assert paint_fill_to_dict(restored)["gradient_space"] == scope
    assert "radial_center_x_pct" not in legacy_payload
    assert effective_gradient_angle_deg(legacy) == 90.0
    assert effective_gradient_angle_deg(PaintFill(mode="gradient_horizontal")) == 0.0

    angled = PaintFill(
        mode="gradient_vertical",
        start_color="#FF0000",
        end_color="#00FF00",
        gradient_angle_deg=135.0,
        gradient_space="glyph",
    )
    restored_angled = paint_fill_from_dict(paint_fill_to_dict(angled), fallback="#FFFFFF")
    assert restored_angled.gradient_angle_deg == 135.0
    assert restored_angled.gradient_space == "glyph"
    assert effective_gradient_angle_deg(restored_angled) == 135.0

    radial = PaintFill(
        mode="gradient_radial",
        start_color="#FFFFFF",
        end_color="#112233",
        gradient_space="canvas",
        radial_center_x_pct=30.0,
        radial_center_y_pct=70.0,
        radial_radius_x_pct=120.0,
        radial_radius_y_pct=45.0,
    )
    restored_radial = paint_fill_from_dict(paint_fill_to_dict(radial), fallback="#FFFFFF")
    assert restored_radial.mode == "gradient_radial"
    assert restored_radial.gradient_space == "canvas"
    assert restored_radial.radial_center_x_pct == 30.0
    assert restored_radial.radial_center_y_pct == 70.0
    assert restored_radial.radial_radius_x_pct == 120.0
    assert restored_radial.radial_radius_y_pct == 45.0


def test_property_panel_gradient_angle_radial_space_controls(qapp) -> None:
    from krok_helper.subtitle_render.frontend.properties.property_panel import (
        PropertyPanel,
    )

    panel = PropertyPanel()
    panel._fill_mode_pill._buttons["gradient_linear"].click()
    assert panel._fill_mode_pill.current() == "gradient_linear"
    assert panel._gradient_linear_options_row.isHidden() is False
    assert panel._gradient_radial_options_grid.isHidden() is True
    assert [
        panel._gradient_space_combo.itemData(i)
        for i in range(panel._gradient_space_combo.count())
    ] == ["line", "glyph"]
    assert panel._gradient_angle_h_btn.width() >= 30
    assert panel._gradient_angle_v_btn.width() >= 30

    panel._gradient_angle_spin.setValue(45.0)
    panel._gradient_space_combo.setCurrentIndex(
        panel._gradient_space_combo.findData("glyph")
    )
    fill = panel._current_paint_fill()
    assert fill.gradient_angle_deg == 45.0
    assert fill.gradient_space == "glyph"

    panel._gradient_angle_h_btn.click()
    fill = panel._current_paint_fill()
    assert fill.mode == "gradient_horizontal"
    assert fill.gradient_angle_deg is None
    assert panel._fill_mode_pill.current() == "gradient_linear"

    panel._fill_mode_pill._buttons["gradient_radial"].click()
    assert panel._gradient_linear_options_row.isHidden() is True
    assert panel._gradient_radial_options_grid.isHidden() is False
    assert not hasattr(panel, "_radial_center_x_spin")
    assert [
        panel._radial_space_combo.itemData(i)
        for i in range(panel._radial_space_combo.count())
    ] == ["line", "glyph"]
    panel._radial_pad.geometryChanged.emit(25.0, 35.0, 80.0, 110.0)
    panel._radial_space_combo.setCurrentIndex(
        panel._radial_space_combo.findData("glyph")
    )
    fill = panel._current_paint_fill()
    assert fill.mode == "gradient_radial"
    assert fill.radial_center_x_pct == 25.0
    assert fill.radial_center_y_pct == 35.0
    assert fill.radial_radius_x_pct == 80.0
    assert fill.radial_radius_y_pct == 110.0
    assert fill.gradient_space == "glyph"

    # Out-of-box center (-25%, 125%) and large radius (180%) auto-fit all handles inside the pad.
    panel._radial_pad.resize(260, 104)
    panel._radial_pad.set_geometry_values(-25.0, 125.0, 180.0, 150.0)
    pad_rect = panel._radial_pad._pad_rect()
    for pt in (
        panel._radial_pad._center_point(),
        panel._radial_pad._rx_handle_point(),
        panel._radial_pad._ry_handle_point(),
    ):
        assert pad_rect.contains(pt)

    panel._radial_reset_btn.click()
    fill = panel._current_paint_fill()
    assert (
        fill.radial_center_x_pct,
        fill.radial_center_y_pct,
        fill.radial_radius_x_pct,
        fill.radial_radius_y_pct,
    ) == (50.0, 50.0, 50.0, 50.0)

    panel._fill_mode_pill._buttons["split_vertical"].click()
    assert [
        panel._split_space_combo.itemData(i)
        for i in range(panel._split_space_combo.count())
    ] == ["line", "glyph"]
    panel._split_angle_spin.setValue(30.0)
    panel._split_space_combo.setCurrentIndex(
        panel._split_space_combo.findData("glyph")
    )
    fill = panel._current_paint_fill()
    assert fill.mode == "split_vertical"
    assert fill.gradient_angle_deg == 30.0
    assert fill.gradient_space == "glyph"

    panel.close()
    panel.deleteLater()


def test_surface_material_serialization_property_panel_and_preview(qapp, skia_clips) -> None:
    from dataclasses import replace
    from krok_helper.subtitle_render.domain.paint import MATERIAL_KINDS, PaintFill
    from krok_helper.subtitle_render.serialization.paint import (
        paint_fill_from_dict,
        paint_fill_to_dict,
    )
    from krok_helper.subtitle_render.frontend.properties.controls.effect_preview import (
        MATERIAL_META,
        SingingEffectPreviewCanvas,
    )
    from krok_helper.subtitle_render.frontend.properties.property_panel import (
        PropertyPanel,
    )

    solid_payload = paint_fill_to_dict(PaintFill(mode="solid", color="#112233"))
    assert "material_kind" not in solid_payload
    assert "material_speed_pct" not in solid_payload
    assert "material_scale_pct" not in solid_payload

    mat = PaintFill(
        mode="material",
        color="#FFCC66",
        gradient_space="glyph",
        material_kind="sparkle",
        material_speed_pct=135,
        material_scale_pct=210,
    )
    payload = paint_fill_to_dict(mat)
    assert payload["mode"] == "material"
    assert payload["material_kind"] == "sparkle"
    restored = paint_fill_from_dict(payload, fallback="#FFFFFF")
    assert restored.mode == mat.mode
    assert restored.color == mat.color
    assert restored.gradient_space == mat.gradient_space
    assert restored.material_kind == mat.material_kind
    assert restored.material_speed_pct == mat.material_speed_pct
    assert restored.material_scale_pct == mat.material_scale_pct

    clamped = paint_fill_from_dict(
        {
            "mode": "material",
            "color": "#FFFFFF",
            "material_kind": "unknown_kind",
            "material_speed_pct": 999,
            "material_scale_pct": 1,
        },
        fallback="#FFFFFF",
    )
    assert clamped.material_kind == "chrome"
    assert clamped.material_speed_pct == 200
    assert clamped.material_scale_pct == 25

    panel = PropertyPanel()
    panel._fill_mode_pill._buttons["material"].click()
    assert panel._fill_mode_pill.current() == "material"
    assert panel._fill_editor_stack.currentIndex() == 4
    assert [
        panel._paint_material_kind_combo.itemData(i)
        for i in range(panel._paint_material_kind_combo.count())
    ] == list(MATERIAL_KINDS)
    assert [
        panel._paint_material_space_combo.itemData(i)
        for i in range(panel._paint_material_space_combo.count())
    ] == ["line", "glyph"]

    panel._paint_material_kind_combo.setCurrentIndex(
        panel._paint_material_kind_combo.findData("iridescent")
    )
    panel._paint_material_space_combo.setCurrentIndex(
        panel._paint_material_space_combo.findData("glyph")
    )
    panel._paint_material_speed_control.setValue(95)
    panel._paint_material_scale_control.setValue(160)
    fill = panel._current_paint_fill()
    assert fill.mode == "material"
    assert fill.material_kind == "iridescent"
    assert fill.gradient_space == "glyph"
    assert fill.material_speed_pct == 95
    assert fill.material_scale_pct == 160

    panel._paint_material_kind_combo.setCurrentIndex(panel._paint_material_kind_combo.findData("inverse_grunge"))
    assert panel._current_paint_fill().material_kind == "inverse_grunge"
    assert panel._paint_material_speed_field.isHidden()
    assert not panel._paint_material_size_field.isHidden()
    assert panel._paint_material_size_control.value() == 100
    panel._paint_material_size_control.setValue(180)
    panel._paint_material_scale_control.setValue(45)
    assert panel._current_paint_fill().material_size_pct == 180
    assert panel._current_paint_fill().material_scale_pct == 45
    assert not panel._paint_material_spot_field.isHidden()
    assert panel._paint_material_spot_auto.isChecked()
    main_index = panel._paint_material_grid.indexOf(panel._paint_material_color_field)
    spot_index = panel._paint_material_grid.indexOf(panel._paint_material_spot_field)
    assert panel._paint_material_grid.getItemPosition(main_index) == (1, 0, 1, 1)
    assert panel._paint_material_grid.getItemPosition(spot_index) == (1, 1, 1, 1)
    panel._paint_material_spot_color_btn.colorEntered.emit("#123456")
    assert panel._current_paint_fill().material_spot_color == "#123456"
    assert not panel._paint_material_spot_auto.isChecked()
    panel._update_current_fill(color="#FF7C12")
    assert panel._paint_material_spot_color_btn.color == "#123456"
    panel._paint_material_spot_auto.setChecked(True)
    assert panel._current_paint_fill().material_spot_color is None
    assert panel._paint_material_spot_color_btn.color.upper() == "#0083ED"

    for kind in ("crumpled_foil", "satin", "flowing_ice", "lava_embers", "water_surface"):
        panel._paint_material_kind_combo.setCurrentIndex(panel._paint_material_kind_combo.findData(kind))
        assert panel._current_paint_fill().material_kind == kind
        assert panel._paint_material_speed_field.isHidden() == (kind in {"crumpled_foil"})
        assert panel._paint_material_size_field.isHidden()
        assert panel._paint_material_spot_field.isHidden()
        assert panel._paint_material_grid.getItemPosition(
            panel._paint_material_grid.indexOf(panel._paint_material_color_field)) == (1, 0, 1, 2)

    synced_fill = PaintFill(
        mode="material",
        color="#88EEFF",
        gradient_space="line",
        material_kind="halftone",
        material_speed_pct=25,
        material_scale_pct=140,
    )
    panel.set_style(
        replace(
            panel.subtitle_style,
            karaoke_colors=replace(
                panel.subtitle_style.karaoke_colors,
                after=replace(panel.subtitle_style.karaoke_colors.after, text=synced_fill),
            ),
        )
    )
    assert panel._fill_mode_pill.current() == "material"
    assert panel._paint_material_kind_combo.currentData() == "halftone"
    assert panel._paint_material_space_combo.currentData() == "line"
    assert panel._paint_material_speed_control.value() == 25
    assert panel._paint_material_scale_control.value() == 140
    assert panel._paint_material_speed_control.isEnabled()
    assert not panel._paint_material_speed_field.isHidden()
    assert panel._paint_material_size_field.isHidden()
    assert panel._paint_material_spot_field.isHidden()

    # The live hover demo asks Skia for a distinct clip per material kind.
    assert set(MATERIAL_META) == set(MATERIAL_KINDS)
    frames = []
    preview_canvas = SingingEffectPreviewCanvas("material", "chrome", style=panel.subtitle_style)
    for kind in MATERIAL_KINDS:
        preview_canvas.set_effect("material", kind)
        img = skia_clips(preview_canvas)
        assert img is not None
        frames.append(img)
    for i in range(len(frames)):
        for j in range(i + 1, len(frames)):
            assert frames[i] != frames[j]

    preview_canvas.close()
    preview_canvas.deleteLater()

    panel.close()
    panel.deleteLater()


def test_radial_gradient_dialog_edits_the_panel_slot_both_ways(qapp) -> None:
    from krok_helper.subtitle_render.frontend.properties.property_panel import (
        PropertyPanel,
    )

    panel = PropertyPanel()
    panel._fill_mode_pill._buttons["gradient_radial"].click()
    panel._radial_expand_btn.click()
    dialog = panel._radial_gradient_dialog
    assert dialog.isVisible() and dialog.pad.isEnabled()
    assert dialog.pad.height() > panel._radial_pad.height()

    dialog.center_x_spin.setValue(15.0)
    dialog.center_x_spin.editingFinished.emit()
    assert panel._current_paint_fill().radial_center_x_pct == 15.0
    assert panel._radial_pad.geometry_values()[0] == 15.0

    dialog.lock_check.setChecked(True)
    dialog.radius_x_spin.setValue(70.0)
    dialog.radius_x_spin.editingFinished.emit()
    fill = panel._current_paint_fill()
    assert (fill.radial_radius_x_pct, fill.radial_radius_y_pct) == (70.0, 70.0)

    dialog.pad.geometryChanged.emit(20.0, 30.0, 40.0, 60.0)
    dialog.flush_edits()
    fill = panel._current_paint_fill()
    assert (
        fill.radial_center_x_pct,
        fill.radial_center_y_pct,
        fill.radial_radius_x_pct,
        fill.radial_radius_y_pct,
    ) == (20.0, 30.0, 40.0, 60.0)

    panel._radial_pad.geometryChanged.emit(10.0, 11.0, 12.0, 13.0)
    assert dialog.pad.geometry_values() == (10.0, 11.0, 12.0, 13.0)
    assert dialog.center_y_spin.value() == 11.0

    dialog.space_combo.setCurrentIndex(dialog.space_combo.findData("line"))
    assert panel._current_paint_fill().gradient_space == "line"
    assert panel._radial_space_combo.currentData() == "line"

    dialog.stops_editor.set_selected_color("#123456")
    dialog.flush_edits()
    stops = panel._current_paint_fill().gradient_stops
    assert stops[0] == (0, "#123456")
    assert panel._gradient_editor.stops == list(stops)

    # A non-radial slot keeps the window open but read-only, and edits nothing.
    panel._fill_mode_pill._buttons["gradient_linear"].click()
    assert not dialog.pad.isEnabled() and not dialog.status_label.isHidden()
    before = panel._current_paint_fill()
    dialog.pad.geometryChanged.emit(90.0, 90.0, 90.0, 90.0)
    assert panel._current_paint_fill() == before

    panel._radial_expand_btn.click()
    assert panel._radial_gradient_dialog is dialog
    dialog.close()
    assert panel._radial_gradient_dialog is None
    panel.close()


def test_radial_gradient_dialog_previews_the_roles_own_outline(qapp) -> None:
    from krok_helper.subtitle_render.domain.timing import (
        GuideSymbol,
        TimingChar,
        TimingLine,
        TimingTrack,
    )
    from krok_helper.subtitle_render.frontend.properties.property_panel import (
        PropertyPanel,
    )

    key = GuideSymbol(
        path_commands=(("M", 0, -900), ("L", 300, -900), ("L", 300, 0), ("L", 0, 0), ("Z",)),
        role_label="导唱2",
    )
    track = TimingTrack(lines=[
        TimingLine(chars=[TimingChar("あ", 0), TimingChar("い", 100)]),
        TimingLine(chars=[TimingChar("う", 200, role_label="导唱2")], guide_symbol=key),
    ])
    panel = PropertyPanel()
    panel.set_auto_appearance_track(track)
    panel._fill_mode_pill._buttons["gradient_radial"].click()

    sample = panel._radial_preview_sample()
    assert (sample.glyph_text, sample.line_text, sample.guide_symbol) == ("あ", "あい", None)
    panel._current_scheme_key = lambda: "custom:导唱2"
    sample = panel._radial_preview_sample()
    assert sample.guide_symbol is key and sample.line_text == "う"

    panel._radial_expand_btn.click()
    dialog = panel._radial_gradient_dialog
    dialog.resize(640, 720)
    qapp.processEvents()
    # Single-glyph scope previews the tall key itself, unstretched (plus outline pad).
    box = dialog.pad._box_rect()
    pad = sample.outline_pad_em * 200.0
    assert abs(box.width() / box.height() - 60.0 / (180.0 + 2 * pad)) < 0.01
    # A typed sample overrides the track; whole-line scope uses all of it.
    dialog.source_combo.setCurrentIndex(dialog.source_combo.findData("text"))
    assert not dialog.sample_field.isHidden()
    dialog.sample_edit.setText("WIDE")
    dialog.space_combo.setCurrentIndex(dialog.space_combo.findData("line"))
    box = dialog.pad._box_rect()
    assert box.width() > box.height()
    dialog.close()
    panel.close()


def test_radial_gradient_dialog_paints_the_selected_outline_on_a_guide(qapp) -> None:
    from dataclasses import replace

    from krok_helper.subtitle_render.domain.paint import PaintFill
    from krok_helper.subtitle_render.domain.timing import GuideSymbol, TimingLine, TimingTrack
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel

    panel = PropertyPanel()
    guide = GuideSymbol(path_commands=(
        ("M", 0, -800), ("L", 800, -800), ("L", 800, 0), ("L", 0, 0), ("Z",),
    ))
    panel.set_auto_appearance_track(TimingTrack(lines=[TimingLine(guide_symbol=guide)]))
    colors = panel._current_karaoke_colors()

    def radial(color):
        return PaintFill(
            mode="gradient_radial", gradient_stops=[(0, color), (100, color)],
            radial_radius_x_pct=100, radial_radius_y_pct=100,
        )

    panel.set_style(replace(
        panel.subtitle_style, font_size_px=100, stroke_width_px=16,
        stroke2_enabled=True, stroke2_width_px=16,
        karaoke_colors=replace(
            colors,
            after=replace(
                colors.after, text=radial("#112233"), stroke=radial("#FF8800"),
                stroke2=radial("#2244CC"),
            ),
            before=replace(
                colors.before, text=PaintFill(color="#443322"), stroke=radial("#FF8800"),
                stroke2=PaintFill(color="#2244CC"),
            ),
        ),
    ))
    panel._on_color_layer_pill_changed("stroke")
    panel._radial_expand_btn.click()
    dialog = panel._radial_gradient_dialog
    qapp.processEvents()

    def sample_colors():
        pad = dialog.pad
        box = pad._box_rect()
        image = pad.grab().toImage()
        ratio = image.devicePixelRatio()
        # 0.8 em wide, with two 0.08 em rings outside. Avoid the handles and axes.
        y = round((box.center().y() - box.width() * 0.25) * ratio)
        return [
            image.pixelColor(round((box.left() + box.width() * x) * ratio), y).name()
            for x in (0.25, -0.05, -0.15)
        ]

    assert sample_colors() == ["#112233", "#ff8800", "#2244cc"]
    dialog.pad.zoom_view(1.1)
    for layer, index in (("stroke", 1), ("stroke2", 2), ("text", 0)):
        panel._on_color_layer_pill_changed(layer)
        before = sample_colors()
        dialog.stops_editor.set_selected_color("#00FF00")
        dialog.flush_edits()
        after = sample_colors()
        assert [i for i in range(3) if before[i] != after[i]] == [index]
        assert dialog.pad.view_zoom == 1.1

    panel._on_color_layer_pill_changed("stroke")
    panel._on_color_state_tab_changed("before")
    assert sample_colors() == ["#443322", "#ff8800", "#2244cc"]
    panel._update_style(stroke2_enabled=False)
    body, inner, outer = sample_colors()
    assert (body, inner) == ("#443322", "#ff8800")
    assert outer not in {body, inner, "#2244cc"}
    dialog.close()
    panel.close()


def test_radial_gradient_dialog_throttles_drags_and_forwards_history(qapp) -> None:
    from krok_helper.subtitle_render.frontend.properties.property_panel import (
        PropertyPanel,
    )

    panel = PropertyPanel()
    panel._fill_mode_pill._buttons["gradient_radial"].click()
    panel._radial_expand_btn.click()
    dialog = panel._radial_gradient_dialog
    sent = []
    dialog.fillEdited.connect(sent.append)

    # A drag reaches the panel once at once, then only with the latest values.
    for x in (20.0, 21.0, 22.0, 23.0):
        dialog.pad.geometryChanged.emit(x, 40.0, 50.0, 50.0)
    assert len(sent) == 1 and sent[0]["radial_center_x_pct"] == 20.0
    assert dialog.center_x_spin.value() == 23.0  # the dialog itself is never behind
    dialog.pad.editFinished.emit()
    assert len(sent) == 2 and sent[1]["radial_center_x_pct"] == 23.0
    assert panel._current_paint_fill().radial_center_x_pct == 23.0

    history = []
    panel.undoRequested.connect(lambda: history.append("undo"))
    panel.redoRequested.connect(lambda: history.append("redo"))
    dialog.pad.geometryChanged.emit(30.0, 40.0, 50.0, 50.0)
    dialog._request_history(dialog.undoRequested)
    dialog._request_history(dialog.redoRequested)
    assert history == ["undo", "redo"]
    # Pending edits land before the history step, so undo never skips them.
    assert panel._current_paint_fill().radial_center_x_pct == 30.0
    dialog.close()
    panel.close()


@pytest.mark.parametrize("expanded", [False, True])
def test_radial_pad_rotates_at_edge_and_resizes_along_rotated_axes(qapp, expanded):
    from PyQt6.QtCore import QEvent, QPointF
    from PyQt6.QtGui import QMouseEvent
    from krok_helper.subtitle_render.frontend.properties.roles.fills import RadialGradientPad

    pad = RadialGradientPad(expanded=expanded)
    pad.resize(*((480, 320) if expanded else (260, 104)))
    pad.set_geometry_values(42, 53, 42, 32)
    pad.set_lock_aspect(False)
    left = Qt.MouseButton.LeftButton

    def mouse(kind, pos, modifiers=Qt.KeyboardModifier.NoModifier):
        event = QMouseEvent(kind, pos, pad.mapToGlobal(pos),
                            Qt.MouseButton.NoButton if kind == QEvent.Type.MouseMove else left,
                            left, modifiers)
        qapp.sendEvent(pad, event)

    original = pad.geometry_values()
    box = pad._box_rect()
    center = pad._center_point()
    radius = pad._rx_handle_point() - center
    start = center - radius
    assert pad._hit_test(start) == "rotate"
    assert pad._hit_test(center + radius) == "rx"
    mouse(QEvent.Type.MouseButtonPress, start)
    mouse(QEvent.Type.MouseMove, center - QPointF(100, 70))
    assert pad.rotation_deg == pytest.approx(35, abs=0.1)
    mouse(QEvent.Type.MouseMove, center - QPointF(100, 70), Qt.KeyboardModifier.ShiftModifier)
    assert pad.rotation_deg == 30
    end = center - QPointF(0, 40)
    mouse(QEvent.Type.MouseMove, end)
    assert pad.rotation_deg == 90 and pad._box_rect() == box
    assert pad.geometry_values() == original
    mouse(QEvent.Type.MouseButtonRelease, end)
    assert pad._pad_rect().contains(pad._ellipse_path().boundingRect())

    center = pad._center_point()
    assert pad._hit_test(pad._rx_handle_point()) == "rx"
    mouse(QEvent.Type.MouseButtonPress, pad._rx_handle_point())
    target = center + QPointF(7, pad._box_rect().width() * 0.6)
    mouse(QEvent.Type.MouseMove, target)
    mouse(QEvent.Type.MouseButtonRelease, target)
    assert pad.geometry_values() == (42, 53, 60, 32)
    center = pad._center_point()
    mouse(QEvent.Type.MouseButtonDblClick, center - (pad._rx_handle_point() - center))
    assert pad.rotation_deg == 0 and pad.geometry_values() == (42, 53, 60, 32)
    pad.close()


def test_radial_rotation_controls_and_saved_angles_are_independent(qapp):
    from PyQt6.QtCore import QPoint
    from PyQt6.QtTest import QTest
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
    from krok_helper.subtitle_render.serialization.paint import paint_fill_from_dict, paint_fill_to_dict

    panel = PropertyPanel()
    panel._update_current_fill(mode="gradient_horizontal", gradient_angle_deg=37)
    panel._fill_mode_pill._buttons["gradient_radial"].click()
    panel._radial_expand_btn.click()
    dialog = panel._radial_gradient_dialog
    legacy = paint_fill_to_dict(panel._current_paint_fill())
    assert "radial_rotation_deg" not in legacy
    assert paint_fill_from_dict(legacy).radial_rotation_deg == 0
    assert paint_fill_from_dict(dict(legacy, radial_rotation_deg="NaN")).radial_rotation_deg == 0

    dialog.rotation_spin.setValue(352.5)
    dialog.flush_edits()
    assert panel._radial_pad.rotation_deg == dialog.pad.rotation_deg == 352.5
    icon = dialog.rotation_handle
    left = Qt.MouseButton.LeftButton
    QTest.mousePress(icon, left, pos=QPoint(5, 10))
    QTest.mouseMove(icon, QPoint(20, 10))
    QTest.mouseRelease(icon, left, pos=QPoint(20, 10))
    fill = paint_fill_from_dict(paint_fill_to_dict(panel._current_paint_fill()))
    assert fill.radial_rotation_deg == 7.5 and fill.gradient_angle_deg == 37
    QTest.mouseDClick(icon, left)
    assert panel._radial_pad.rotation_deg == dialog.rotation_spin.value() == 0
    panel._radial_pad.rotationChanged.emit(45)
    assert dialog.rotation_spin.value() == 45
    panel._radial_reset_btn.click()
    assert dialog.rotation_spin.value() == panel._current_paint_fill().radial_rotation_deg == 0
    dialog.close()
    panel.close()


def test_radial_pad_zoom_and_pan_change_the_view_only(qapp) -> None:
    from PyQt6.QtCore import QPoint, QPointF
    from PyQt6.QtGui import QWheelEvent

    from krok_helper.subtitle_render.frontend.properties.roles.fills import (
        RadialGradientPad,
    )

    pad = RadialGradientPad(expanded=True)
    pad.resize(500, 400)
    pad.set_geometry_values(30.0, 40.0, 50.0, 60.0)
    geometry = []
    zooms = []
    pad.geometryChanged.connect(lambda *values: geometry.append(values))
    pad.viewChanged.connect(zooms.append)
    fit = pad._box_rect()
    anchor = QPointF(fit.left() + fit.width() * 0.3, fit.top() + fit.height() * 0.4)

    def at_anchor(box):
        return QPointF(
            (anchor.x() - box.left()) / box.width(),
            (anchor.y() - box.top()) / box.height(),
        )

    before = at_anchor(fit)
    pad.wheelEvent(QWheelEvent(
        anchor, pad.mapToGlobal(anchor), QPoint(0, 0), QPoint(0, 240),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
        Qt.ScrollPhase.NoScrollPhase, False,
    ))
    zoomed = pad._box_rect()
    assert abs(zoomed.width() / fit.width() - 1.44) < 1e-6
    after = at_anchor(zoomed)
    assert abs(after.x() - before.x()) < 1e-6 and abs(after.y() - before.y()) < 1e-6
    # Without Ctrl the wheel is left to the dialog; zoom never edits the gradient.
    pad.wheelEvent(QWheelEvent(
        anchor, pad.mapToGlobal(anchor), QPoint(0, 0), QPoint(0, 120),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False,
    ))
    assert pad.view_zoom == pytest.approx(1.44)
    pad.set_geometry_values(80.0, 90.0, 120.0, 120.0)
    assert pad._box_rect() == zoomed  # the frame stays put while zoomed
    assert geometry == [] and pad.geometry_values() == (80.0, 90.0, 120.0, 120.0)
    pad.reset_view()
    assert pad.view_zoom == 1.0 and zooms == [pytest.approx(1.44), 1.0]
    pad.close()


def test_radial_gradient_dialog_previews_any_vector_guide_or_svg(qapp, tmp_path, monkeypatch) -> None:
    from krok_helper.subtitle_render.domain.timing import (
        GuideSymbol,
        TimingChar,
        TimingLine,
        TimingTrack,
    )
    from krok_helper.subtitle_render.frontend.properties import radial_gradient_dialog
    from krok_helper.subtitle_render.frontend.properties.property_panel import (
        PropertyPanel,
    )

    def box(width, height, name):
        return GuideSymbol(
            name=name,
            path_commands=(("M", 0, -height), ("L", width, -height), ("L", width, 0), ("L", 0, 0), ("Z",)),
        )

    tall, wide = box(200, 800, "钥匙"), box(800, 200, "十字")
    track = TimingTrack(lines=[
        TimingLine(chars=[TimingChar("あ", 0)], guide_symbol=tall),
        TimingLine(chars=[TimingChar("い", 100)], inline_guide_symbols={0: wide}),
    ])
    panel = PropertyPanel()
    panel.set_auto_appearance_track(track)
    panel._fill_mode_pill._buttons["gradient_radial"].click()
    panel._radial_expand_btn.click()
    dialog = panel._radial_gradient_dialog
    combo = dialog.source_combo
    assert [combo.itemData(i) for i in range(combo.count())] == [
        "auto", "text", "guide:0", "guide:1", "svg_file",
    ]
    assert combo.itemText(3).endswith("十字")

    def aspect():
        rect = dialog.pad._box_rect()
        return rect.width() / rect.height()

    combo.setCurrentIndex(combo.findData("guide:1"))
    assert aspect() > 1.5  # includes the outline pad above and below
    combo.setCurrentIndex(combo.findData("guide:0"))
    assert aspect() < 0.5
    # A track refresh keeps the hand-picked symbol.
    panel.set_auto_appearance_track(TimingTrack(lines=[*track.lines, TimingLine(chars=[TimingChar("う", 300)])]))
    assert dialog._selected_symbol() is tall

    svg = tmp_path / "ring.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 100">'
        '<rect x="0" y="0" width="300" height="100"/></svg>',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        radial_gradient_dialog.QFileDialog, "getOpenFileName",
        staticmethod(lambda *_args, **_kwargs: (str(svg), "")),
    )
    combo.setCurrentIndex(combo.findData("svg_file"))
    assert combo.currentData() == "guide:2" and combo.count() == 6
    assert aspect() > 1.2 and dialog._selected_symbol().name != "十字"
    dialog.close()
    panel.close()
