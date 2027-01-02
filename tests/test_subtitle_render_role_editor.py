"""Interaction and project isolation in the role property editor."""

from copy import deepcopy

import pytest
from PyQt6.QtCore import QPoint, QPointF, QRectF, QSizeF, Qt
from PyQt6.QtTest import QTest
from test_subtitle_skia_protocol import binary  # noqa: F401 - fixture

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
from krok_helper.subtitle_render.frontend.properties.roles.sample import LAYERS, PHASES


@pytest.fixture
def panel(qtbot):
    widget = PropertyPanel()
    qtbot.addWidget(widget)
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    widget.resize(950, 740)
    widget.show()
    return widget


def test_role_stroke_sync_is_independent_and_round_trips(panel, tmp_path):
    from krok_helper.subtitle_render.domain.models import (
        SubtitleStyleScheme, rescale_scheme_font_sizes, style_to_dict,
    )
    from krok_helper.subtitle_render.project.load import ProjectLoadPlan
    from krok_helper.subtitle_render.project.store import load_render_project, save_render_project

    editor = panel._role_editor
    style = Style(stroke_before_width_px=19, custom_style_schemes={
        "A": SubtitleStyleScheme(stroke_width_px=8, stroke2_width_px=6, stroke2_enabled=True,
                                 ruby_stroke_width_px=None, ruby_stroke2_width_px=None,
                                 font_size_px=100, ruby_font_size_pct=50, n3_font_inheritance=True),
    })
    panel.set_style(style)
    panel.set_roles(["A"])
    panel.set_current_scheme_key("custom:A")
    first, second = (editor.stroke_sync[layer] for layer in ("stroke", "stroke2"))
    inner, outer = panel._stroke_width_spin, panel._stroke2_width_spin
    editor._pick(1, "main", "stroke")
    assert first.isVisible() and first.isChecked() and second.isChecked()
    assert inner.value() == 8
    first.click()
    assert editor._affected("stroke") == [(1, "main")]
    assert editor._affected("stroke2") == [(0, "main"), (1, "main")]
    assert (inner.value(), outer.value()) == (8, 6)
    inner.setValue(0)
    outer.setValue(4)
    editor._pick(0, "main", "stroke2")
    assert (inner.value(), outer.value()) == (8, 4)
    assert second.isVisible() and second.isChecked() and not first.isChecked()
    second.click()
    outer.setValue(10)
    editor._pick(1, "ruby", "stroke2")
    assert panel._ruby_stroke_width_spin.value() == 0
    assert panel._ruby_stroke2_width_spin.value() == 2
    panel._ruby_stroke2_width_spin.setValue(3)
    editor._pick(0, "ruby", "stroke2")
    assert panel._ruby_stroke2_width_spin.value() == 5
    editor._pick(1, "main", "stroke")
    assert (inner.value(), outer.value()) == (0, 4)
    assert panel.subtitle_style.stroke_before_width_px == 19
    project = tmp_path / "widths.yurika"
    save_render_project(project, {"style": style_to_dict(panel.subtitle_style)})
    saved = ProjectLoadPlan.from_data(load_render_project(project)).style
    restored = saved.custom_style_schemes["A"]
    assert (restored.stroke_before_width_px, restored.stroke2_before_width_px) == (0, 4)
    assert restored.ruby_stroke2_before_width_px == 3
    assert restored.ruby_stroke2_width_px is None
    doubled = rescale_scheme_font_sizes(restored, 1080, 2160)
    assert (doubled.stroke_before_width_px, doubled.stroke2_before_width_px) == (0, 8)
    assert doubled.ruby_stroke2_before_width_px == 6
    panel.set_style(saved)
    panel.set_current_scheme_key("custom:A")
    editor._pick(1, "main", "stroke2")
    second.click()
    editor._pick(0, "main", "stroke")
    assert (inner.value(), outer.value()) == (8, 4)
    first.click()
    editor._pick(1, "main", "stroke")
    assert (inner.value(), outer.value()) == (8, 4)
    assert first.isChecked() and second.isChecked()
    role = panel.subtitle_style.custom_style_schemes["A"]
    assert role.stroke_before_width_px is None and role.stroke2_before_width_px is None
    assert role.ruby_stroke2_width_px == 3


def test_role_stroke2_switch_and_width_sync_are_independent(panel, tmp_path):
    from krok_helper.subtitle_render.domain.models import (
        SubtitleStyleScheme, rescale_scheme_font_sizes, style_to_dict,
    )
    from krok_helper.subtitle_render.project.load import ProjectLoadPlan
    from krok_helper.subtitle_render.project.store import load_render_project, save_render_project

    panel.set_style(Style(stroke2_before_enabled=False, custom_style_schemes={
        "A": SubtitleStyleScheme(stroke2_enabled=True, stroke2_width_px=6),
    }))
    panel.set_roles(["A"])
    panel.set_current_scheme_key("custom:A")
    editor = panel._role_editor
    switch = panel._stroke2_enabled_check
    width = panel._stroke2_width_spin
    sync = editor.stroke_sync["stroke2_enabled"]
    sync_width = editor.stroke_sync["stroke2"]
    editor._pick(1, "main", "stroke")
    assert not sync.isVisible()
    editor._pick(1, "main", "stroke2")
    assert sync.isVisible() and sync.isChecked() and sync_width.isChecked()
    sync.click()
    assert switch.isChecked() and sync_width.isChecked()
    switch.click()
    assert not width.isEnabled() and width.value() == 6
    assert editor._affected("stroke2_enabled") == [(1, "main")]
    assert editor._affected("stroke2") == [(0, "main"), (1, "main")]
    editor._pick(0, "main", "stroke2")
    assert switch.isChecked() and width.isEnabled()
    width.setValue(8)
    sync_width.click()
    width.setValue(11)
    editor._pick(1, "main", "stroke2")
    assert not switch.isChecked() and width.value() == 8
    assert not sync.isChecked() and not sync_width.isChecked()

    project = tmp_path / "switches.yurika"
    save_render_project(project, {"style": style_to_dict(panel.subtitle_style)})
    saved = ProjectLoadPlan.from_data(load_render_project(project)).style
    role = saved.custom_style_schemes["A"]
    assert role.stroke2_before_enabled is False and role.stroke2_enabled is True
    doubled = rescale_scheme_font_sizes(role, 1080, 2160)
    assert doubled.stroke2_before_enabled is False and doubled.stroke2_enabled is True
    assert (doubled.stroke2_before_width_px, doubled.stroke2_width_px) == (16, 22)
    panel.set_style(saved)
    panel.set_current_scheme_key("custom:A")
    editor._pick(1, "main", "stroke2")
    sync.click()
    editor._pick(0, "main", "stroke2")
    assert sync.isChecked() and not switch.isChecked() and width.value() == 11
    switch.click()
    sync.click()
    editor._pick(1, "main", "stroke2")
    assert switch.isChecked() and width.value() == 8
    switch.click()
    editor._pick(0, "main", "stroke2")
    sync_width.click()
    editor._pick(1, "main", "stroke2")
    assert not switch.isChecked() and not sync.isChecked() and width.value() == 11
    editor._pick(0, "main", "stroke2")
    sync.click()
    editor._pick(1, "main", "stroke2")
    assert switch.isChecked() and sync.isChecked() and sync_width.isChecked()
    restored = panel.subtitle_style.custom_style_schemes["A"]
    assert restored.stroke2_before_enabled is None and restored.stroke2_before_width_px is None
    assert panel.subtitle_style.stroke2_before_enabled is False


def test_stroke2_switch_preserves_script_and_ruby_inheritance(panel):
    panel.set_style(Style(stroke2_enabled=True, latin_stroke2_enabled=None, ruby_colors_follow_main=True))
    editor = panel._role_editor
    editor._pick(1, "main", "stroke2")
    editor.stroke_sync["stroke2_enabled"].click()
    panel._stroke2_enabled_check.click()
    editor.script._buttons["latin"].click()
    latin = panel._latin_stroke2_enabled_check
    assert latin.checkState() == Qt.CheckState.PartiallyChecked
    latin.setCheckState(Qt.CheckState.Checked)
    assert panel.subtitle_style.latin_stroke2_before_enabled is True
    editor._pick(0, "main", "stroke2")
    assert latin.checkState() == Qt.CheckState.PartiallyChecked
    editor._pick(1, "ruby", "stroke2")
    assert not panel._ruby_latin_stroke2_enabled_check.isEnabled()
    panel._ruby_colors_follow_main_check.click()
    style = panel.subtitle_style
    assert style.ruby_stroke2_before_enabled is False and style.ruby_stroke2_enabled is True
    assert style.ruby_latin_stroke2_before_enabled is True
    panel._ruby_latin_stroke2_enabled_check.setCheckState(Qt.CheckState.PartiallyChecked)
    assert panel.subtitle_style.ruby_latin_stroke2_before_enabled is None
    editor._pick(0, "ruby", "stroke2")
    assert panel._ruby_latin_stroke2_enabled_check.checkState() == Qt.CheckState.Checked
    editor._pick(1, "ruby", "stroke2")
    editor.stroke_sync["stroke2_enabled"].click()
    assert panel.subtitle_style.ruby_latin_stroke2_enabled is None
    assert panel.subtitle_style.ruby_stroke2_enabled is False
    assert panel.subtitle_style.latin_stroke2_enabled is True


def test_old_role_widths_start_linked_and_latin_can_follow_each_phase(panel):
    from krok_helper.subtitle_render.domain.models import style_from_dict

    panel.set_style(style_from_dict({"stroke_width_px": 8, "stroke2_width_px": 4,
                                     "stroke2_enabled": True}, legacy_project=True))
    editor = panel._role_editor
    editor._pick(0, "main", "stroke")
    assert all(button.isChecked() for button in editor.stroke_sync.values())
    editor.stroke_sync["stroke"].click()
    editor._pick(1, "main", "stroke")
    panel._stroke_width_spin.setValue(14)
    editor.script._buttons["latin"].click()
    assert panel._latin_stroke_width_spin.text() == "↳ 14"
    panel._latin_stroke_width_spin.setValue(7)
    editor._pick(0, "main", "stroke")
    assert panel._latin_stroke_width_spin.text() == "↳ 8"
    editor._pick(1, "main", "stroke")
    assert panel._latin_stroke_width_spin.value() == 7
    panel._latin_stroke_width_spin.setValue(0)
    assert panel._latin_stroke_width_spin.text() == "↳ 14"
    assert panel.subtitle_style.latin_stroke_before_width_px is None


def test_outline_softness_sync_and_inheritance_round_trip(panel, tmp_path):
    from krok_helper.subtitle_render.domain.models import (
        SubtitleStyleScheme, rescale_scheme_font_sizes, style_from_dict, style_to_dict,
    )
    from krok_helper.subtitle_render.project.load import ProjectLoadPlan
    from krok_helper.subtitle_render.project.store import load_render_project, save_render_project

    editor = panel._role_editor
    panel.set_style(style_from_dict({"stroke_width_px": 5, "stroke2_enabled": True}, legacy_project=True))
    editor._pick(1, "main", "stroke")
    first, second = (editor.stroke_blur[layer] for layer in ("stroke", "stroke2"))
    sync, sync2 = (editor.stroke_sync[group] for group in ("stroke_blur", "stroke2_blur"))
    assert first.value() == second.value() == 0
    assert sync.isChecked() and sync2.isChecked()
    assert (first.minimum(), first.maximum()) == (0, 120)
    panel.set_style(Style(stroke_before_blur_px=23, custom_style_schemes={
        "A": SubtitleStyleScheme(font_size_px=100, ruby_font_size_pct=50, stroke2_enabled=True),
    }))
    panel.set_roles(["A"])
    panel.set_current_scheme_key("custom:A")
    editor._pick(1, "main", "stroke")
    assert sync.isChecked() and sync.isVisible() and not sync2.isVisible()
    first.setValue(10)
    sync.click()
    assert first.value() == 10
    first.setValue(0)
    editor._pick(0, "main", "stroke2")
    assert first.value() == 10 and not sync.isVisible()
    second.setValue(12)
    editor._pick(1, "main", "stroke2")
    assert second.value() == 12 and sync2.isChecked()
    sync2.click()
    second.setValue(18)
    editor._pick(1, "ruby", "stroke2")
    assert second.value() == 9
    second.setValue(0)
    editor._pick(0, "ruby", "stroke2")
    assert second.value() == 6
    second.setValue(4)
    editor.follow_blur.click()
    assert second.value() == 6
    editor._pick(1, "ruby", "stroke2")
    assert second.value() == 0
    assert editor.stroke_sync["stroke2_enabled"].isChecked()
    assert editor.stroke_sync["stroke2"].isChecked() and editor.stroke_sync["stroke"].isChecked()
    assert panel.subtitle_style.stroke_before_blur_px == 23

    path = tmp_path / "soft.yurika"
    save_render_project(path, {"style": style_to_dict(panel.subtitle_style)})
    reopened = ProjectLoadPlan.from_data(load_render_project(path)).style
    role = reopened.custom_style_schemes["A"]
    assert (role.stroke_before_blur_px, role.stroke_blur_px) == (0, 10)
    assert (role.stroke2_before_blur_px, role.stroke2_blur_px) == (18, 12)
    assert role.ruby_stroke2_before_blur_px == 0 and role.ruby_stroke2_blur_px is None
    scaled = rescale_scheme_font_sizes(role, 1080, 2160)
    assert (scaled.stroke2_before_blur_px, scaled.stroke2_blur_px) == (36, 24)
    panel.set_style(reopened)
    panel.set_current_scheme_key("custom:A")
    editor._pick(1, "main", "stroke2")
    sync2.click()
    editor._pick(0, "main", "stroke2")
    assert second.value() == 18 and sync2.isChecked() and not sync.isChecked()
    editor._pick(0, "ruby", "stroke2")
    assert second.value() == 0
    editor._pick(0, "main", "stroke")
    sync.click()
    editor._pick(1, "main", "stroke")
    assert first.value() == 10 and sync.isChecked()
    editor._pick(0, "main", "text")
    assert not editor.blur_row.isVisible()


def test_shadow_size_sync_round_trip_is_independent_of_offsets_and_glow(panel, tmp_path):
    from krok_helper.subtitle_render.domain.models import (
        SubtitleStyleScheme, rescale_scheme_font_sizes, style_from_dict, style_to_dict,
    )
    from krok_helper.subtitle_render.project.load import ProjectLoadPlan
    from krok_helper.subtitle_render.project.store import load_render_project, save_render_project

    editor = panel._role_editor
    panel.set_style(style_from_dict({"shadow_blur_px": 3, "shadow_spread_px": 4}, legacy_project=True))
    editor._pick(1, "main", "shadow")
    blur, spread = panel._shadow_blur_spin, panel._shadow_spread_spin
    link_blur, link_spread = (panel._shadow_size_sync[g] for g in ("shadow_blur", "shadow_spread"))
    assert not panel._decoration_sync_check.isChecked()
    assert link_blur.isChecked() and link_spread.isChecked()
    blur.setValue(6)
    spread.setValue(10)
    editor._pick(0, "main", "shadow")
    assert (blur.value(), spread.value()) == (6, 10)

    role = SubtitleStyleScheme(font_size_px=100, ruby_font_size_pct=50, decoration_kind="shadow",
                               shadow_blur_px=2, shadow_spread_px=6, shadow_offset_x=3, shadow_offset_y=4)
    panel.set_style(Style(shadow_before_blur_px=40, shadow_before_spread_px=30, custom_style_schemes={"A": role}))
    panel.set_roles(["A"])
    panel.set_current_scheme_key("custom:A")
    editor._pick(1, "main", "shadow")
    assert link_blur.isChecked() and link_spread.isChecked()
    assert panel._decoration_sync_check.isChecked()
    link_blur.click()
    assert (blur.value(), spread.value()) == (2, 6)
    blur.setValue(0)
    spread.setValue(8)
    assert editor._affected("shadow_blur") == [(1, "main")]
    assert editor._affected("shadow_spread") == [(0, "main"), (1, "main")]
    editor._pick(0, "main", "shadow")
    assert (blur.value(), spread.value()) == (2, 8)
    blur.setValue(20)
    link_spread.click()
    spread.setValue(12)
    editor._pick(1, "main", "shadow")
    assert (blur.value(), spread.value()) == (0, 8)
    panel._decoration_sync_check.click()
    panel._shadow_x_spin.setValue(-7)
    editor.buttons["glow"].click()
    assert not link_blur.isVisible() and not link_spread.isVisible()
    panel._glow_enabled_check.click()
    editor._pick(0, "ruby", "shadow")
    assert (blur.value(), spread.value()) == (10, 6)
    blur.setValue(1)
    spread.setValue(9)
    editor._pick(1, "ruby", "shadow")
    assert (blur.value(), spread.value()) == (0, 4)
    spread.setValue(0)

    path = tmp_path / "shadow.yurika"
    save_render_project(path, {"style": style_to_dict(panel.subtitle_style)})
    reopened = ProjectLoadPlan.from_data(load_render_project(path)).style
    saved = reopened.custom_style_schemes["A"]
    assert (saved.shadow_before_blur_px, saved.shadow_blur_px) == (0, 20)
    assert (saved.shadow_before_spread_px, saved.shadow_spread_px) == (8, 12)
    assert (saved.ruby_shadow_before_blur_px, saved.ruby_shadow_blur_px) == (None, 1)
    assert (saved.ruby_shadow_before_spread_px, saved.ruby_shadow_spread_px) == (0, 9)
    assert (saved.shadow_before_offset_x, saved.shadow_offset_x) == (-7, 3)
    assert (saved.decoration_kind_before, saved.decoration_kind) == ("both", "shadow")
    scaled = rescale_scheme_font_sizes(saved, 1080, 2160)
    assert (scaled.shadow_before_spread_px, scaled.shadow_blur_px, scaled.ruby_shadow_spread_px) == (16, 40, 18)
    panel.set_style(reopened)
    panel.set_current_scheme_key("custom:A")
    editor._pick(1, "ruby", "shadow")
    assert not link_blur.isChecked() and not link_spread.isChecked()
    link_spread.click()
    editor._pick(0, "ruby", "shadow")
    assert (blur.value(), spread.value()) == (1, 0)
    link_blur.click()
    editor._pick(1, "main", "shadow")
    assert (blur.value(), spread.value()) == (20, 8)
    assert not panel._decoration_sync_check.isChecked()
    assert link_blur.isChecked() and link_spread.isChecked()
    assert panel.subtitle_style.shadow_before_blur_px == 40
    assert panel.subtitle_style.shadow_before_spread_px == 30


def test_shadow_activation_uses_sizes_from_the_selected_phase(panel):
    panel.set_style(Style(
        decoration_kind="none", shadow_offset_x=0, shadow_offset_y=0, decoration_before_sync=False,
        shadow_before_blur_px=10, shadow_blur_px=0, shadow_before_spread_px=0, shadow_spread_px=0,
    ))
    editor = panel._role_editor
    editor._pick(1, "main", "shadow")
    panel._shadow_enabled_check.click()
    assert panel._shadow_x_spin.value() == panel._shadow_y_spin.value() == 0
    editor._pick(0, "main", "shadow")
    panel._shadow_enabled_check.click()
    assert panel._shadow_x_spin.value() == panel._shadow_y_spin.value() == 5


@pytest.mark.parametrize("subject", ["main", "ruby"])
@pytest.mark.parametrize("sizes,expected", [
    ({"shadow_before_blur_px": 0, "shadow_blur_px": 10}, 0),
    ({"shadow_before_spread_px": 8, "shadow_spread_px": 0}, 0),
    ({"shadow_before_blur_px": 0, "shadow_before_spread_px": 0}, 5),
])
def test_synced_shadow_offsets_only_seed_when_both_phases_are_empty(panel, subject, sizes, expected):
    panel.set_style(Style(
        decoration_kind="none", decoration_before_sync=True,
        shadow_offset_x=0, shadow_offset_y=0, shadow_before_offset_x=0, shadow_before_offset_y=0,
        **sizes,
    ))
    editor = panel._role_editor
    editor._pick(1, subject, "shadow")
    panel._shadow_enabled_check.click()
    for column in (1, 0):
        editor._pick(column, subject, "shadow")
        assert panel._shadow_x_spin.value() == panel._shadow_y_spin.value() == expected


def test_glow_links_are_independent_per_role_and_survive_reopen(panel, tmp_path):
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme, style_to_dict
    from krok_helper.subtitle_render.project.load import ProjectLoadPlan
    from krok_helper.subtitle_render.project.store import load_render_project, save_render_project

    role = SubtitleStyleScheme(
        decoration_kind="both", glow_concentration_level=1, glow_strength=1.5,
        glow_before_radius_px=8, glow_after_radius_px=11, shadow_offset_x=0, shadow_offset_y=0,
        shadow_before_blur_px=5, shadow_blur_px=0, shadow_before_spread_px=0, shadow_spread_px=4,
    )
    panel.set_style(Style(glow_before_strength=8, glow_concentration_sync=False, glow_before_concentration_level=-1,
                          custom_style_schemes={"A": role}))
    panel.set_roles(["A"])
    panel.set_current_scheme_key("custom:A")
    editor = panel._role_editor
    density, gain = (panel._glow_sync[key] for key in ("glow_concentration", "glow_strength"))
    combo, spin = panel._glow_concentration_combo, panel._glow_strength_spin

    def select(column, subject="main"):
        editor._pick(column, subject, "glow")
        return combo.currentData(), spin.value()

    assert select(1) == (1, 1.5)
    assert density.isChecked() and gain.isChecked() and panel._decoration_sync_check.isChecked()
    density.click()
    combo.setCurrentIndex(combo.findData(0))
    spin.setValue(0.5)
    assert editor._affected("glow_concentration") == [(1, "main")]
    assert editor._affected("glow_strength") == [(0, "main"), (0, "ruby"), (1, "main"), (1, "ruby")]
    assert select(0) == (1, 0.5)
    gain.click()
    spin.setValue(3)
    combo.setCurrentIndex(combo.findData(2))
    assert select(0, "ruby") == (2, 3)
    combo.setCurrentIndex(combo.findData(-1))
    spin.setValue(0)
    assert editor._affected("glow_strength") == [(0, "main"), (0, "ruby")]
    assert select(1, "ruby") == (0, 0.5)
    combo.setCurrentIndex(combo.findData(1))
    assert select(1) == (0, 0.5)
    panel._decoration_sync_check.click()
    panel._decoration_sync_check.click()
    assert select(0) == (2, 0)
    assert select(0, "ruby") == (-1, 0)
    editor.buttons["shadow"].click()
    assert not density.isVisible() and not gain.isVisible()

    path = tmp_path / "glow.yurika"
    save_render_project(path, {"style": style_to_dict(panel.subtitle_style)})
    reopened = ProjectLoadPlan.from_data(load_render_project(path)).style
    saved = reopened.custom_style_schemes["A"]
    assert (saved.glow_before_radius_px, saved.glow_after_radius_px) == (8, 11)
    assert (saved.glow_before_strength, saved.glow_strength) == (0.5, 0)
    assert (saved.shadow_before_blur_px, saved.shadow_blur_px) == (5, 0)
    assert (saved.shadow_before_spread_px, saved.shadow_spread_px) == (0, 4)
    assert saved.shadow_offset_x == saved.shadow_offset_y == 0
    panel.set_style(reopened)
    panel.set_current_scheme_key("custom:A")
    assert select(1, "ruby") == (1, 0.5)
    assert not density.isChecked() and not gain.isChecked()
    density.click()
    assert select(0, "ruby") == (1, 0)
    assert select(0) == (0, 0)
    gain.click()
    assert select(1) == (0, 0)
    assert select(1, "ruby") == (1, 0)
    assert density.isChecked() and gain.isChecked()
    assert panel.subtitle_style.glow_before_strength == 8


def test_glow_sync_preserves_equal_detached_values_and_legacy_ruby_levels(panel):
    from krok_helper.subtitle_render.domain.models import style_from_dict, style_to_dict

    editor = panel._role_editor
    density, gain = (panel._glow_sync[key] for key in ("glow_concentration", "glow_strength"))
    combo, spin = panel._glow_concentration_combo, panel._glow_strength_spin
    legacy = dict(decoration_kind="glow", glow_concentration_level=2, glow_before_concentration_level=2)
    panel.set_style(style_from_dict(legacy, legacy_project=True))
    editor._pick(1, "main", "glow")
    assert not panel._decoration_sync_check.isChecked()
    assert density.isChecked() and gain.isChecked()
    combo.setCurrentIndex(combo.findData(0))
    assert panel.subtitle_style.glow_concentration_level == 0
    density.click()
    gain.click()
    panel.set_style(style_from_dict(style_to_dict(panel.subtitle_style)))
    editor._pick(0, "main", "glow")
    assert not density.isChecked() and not gain.isChecked()
    combo.setCurrentIndex(combo.findData(2))
    spin.setValue(4)
    editor._pick(1, "main", "glow")
    assert (combo.currentData(), spin.value()) == (0, 1)
    spin.setValue(0)
    gain.click()
    editor._pick(0, "main", "glow")
    assert (combo.currentData(), spin.value()) == (2, 0)
    density.click()
    editor._pick(1, "main", "glow")
    assert (combo.currentData(), spin.value()) == (2, 0)

    panel.set_style(style_from_dict(dict(legacy, ruby_glow_before_concentration_level=0,
                                         ruby_glow_concentration_level=1), legacy_project=True))
    editor._pick(1, "ruby", "glow")
    assert not density.isChecked() and gain.isChecked()
    assert combo.currentData() == 0
    editor._pick(0, "ruby", "glow")
    assert combo.currentData() == 1
    combo.setCurrentIndex(combo.findData(0))
    assert not density.isChecked()
    assert panel.subtitle_style.glow_concentration_sync is False


def test_title_uses_unsung_outline_widths():
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme, TitleOverlay
    from krok_helper.subtitle_render.engine.style.title_semantics import resolve_title_overlay

    role = SubtitleStyleScheme(stroke_width_px=8, stroke_before_width_px=0,
                               stroke2_enabled=False, stroke2_before_enabled=True,
                               stroke2_width_px=5, stroke2_before_width_px=11,
                               stroke2_before_blur_px=8, stroke2_blur_px=4,
                               shadow_before_blur_px=0, shadow_blur_px=9, shadow_before_spread_px=5,
                               glow_before_strength=0, glow_strength=3, glow_before_concentration_level=2)
    title = resolve_title_overlay(Style(custom_style_schemes={"A": role}), TitleOverlay(scheme_name="A"))
    assert (title.stroke_width_px, title.stroke2_width_px) == (0, 11)
    assert title.stroke2_blur_px == 8
    assert (title.shadow_blur_px, title.shadow_spread_px) == (0, 5)
    assert (title.glow_concentration_level, title.glow_strength) == (2, 0)


@pytest.mark.real_skia
@pytest.mark.usefixtures("binary")
def test_role_sample_targets_only_visible_outlines_in_each_phase(panel, qtbot):
    panel.set_style(Style(stroke_width_px=14, stroke_before_width_px=0, stroke2_enabled=True,
                          stroke2_width_px=0, stroke2_before_width_px=12, ruby_stroke_width_px=None,
                          ruby_stroke2_width_px=None, ruby_stroke2_enabled=True, decoration_kind="none"))
    canvas = panel._role_editor.canvas
    sample = canvas.sample(0)
    canvas._request()
    qtbot.waitUntil(lambda: not sample.busy and bool(sample.masks), timeout=15000)
    for subject in ("main", "ruby"):
        assert (PHASES["before"], subject, "stroke") not in sample.masks
        assert (PHASES["before"], subject, "stroke2") in sample.masks
        assert (PHASES["after"], subject, "stroke") in sample.masks
        assert (PHASES["after"], subject, "stroke2") not in sample.masks


@pytest.mark.real_skia
@pytest.mark.usefixtures("binary")
def test_role_sample_stroke2_switch_alone_controls_its_hit_area(panel, qtbot):
    panel.set_style(Style(stroke2_enabled=False, stroke2_before_enabled=True, stroke2_width_px=12,
                          ruby_stroke2_width_px=None, ruby_colors_follow_main=True, decoration_kind="none"))
    canvas = panel._role_editor.canvas
    sample = canvas.sample(0)
    canvas._request()
    qtbot.waitUntil(lambda: not sample.busy and bool(sample.masks), timeout=15000)
    for subject in ("main", "ruby"):
        assert (PHASES["before"], subject, "stroke2") in sample.masks
        assert (PHASES["after"], subject, "stroke2") not in sample.masks


def test_all_paint_targets_and_font_views_are_non_mutating(panel):
    e = panel._role_editor
    panel.set_style(Style(ruby_colors_follow_main=True, stroke2_enabled=False))
    before = deepcopy(panel.subtitle_style)
    writes = []
    panel.styleChanged.connect(writes.append)
    for col, phase in enumerate(("after", "before")):
        for subject in ("main", "ruby"):
            e._pick(col, subject, "text")
            for layer in LAYERS:
                e.buttons[layer].click()
                assert panel._current_color_subject_key() == subject
                assert panel._current_color_state_key() == phase
                assert panel._current_color_layer_key() == layer
                assert e.buttons[layer].isChecked()
    assert e.buttons["glow"].off
    e.mode._buttons["font"].click()
    for col, script in enumerate(("japanese", "latin")):
        for subject in ("main", "ruby"):
            e._pick(col, subject, "text")
            assert e.slot == (subject, script)
            assert panel._font_tab_stack.currentIndex() == col + 2 * int(subject == "ruby")
    e.canvas.zoom_by(1.25)
    e._background()
    e.set_mode("color")
    assert e.slot == ("ruby", "latin")
    assert not writes and panel.subtitle_style == before


def test_plain_color_label_and_canvas_keyboard_selection(panel):
    from PyQt6.QtWidgets import QLabel

    editor = panel._role_editor
    assert isinstance(editor.color_target, QLabel)
    assert editor.color_target.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert editor.hint.isHidden()
    editor.buttons["stroke2"].click()
    writes = []
    panel.styleChanged.connect(writes.append)
    QTest.keyClick(editor.canvas, Qt.Key.Key_Right)
    QTest.keyClick(editor.canvas, Qt.Key.Key_Up)
    assert editor.color_target.text() == "走字前 · 注音 · 描边2"
    editor.canvas.point((0, "main", "text", ("text",)))
    assert editor.color_target.text() == "走字前 · 注音 · 描边2" and editor.hint.isHidden()
    QTest.keyClick(editor.canvas, Qt.Key.Key_Left)
    QTest.keyClick(editor.canvas, Qt.Key.Key_Down)
    assert editor.color_target.text() == "走字后 · 主文字 · 描边2"
    assert not editor.canvas.hover and not writes


def test_follow_captions_are_muted_but_can_be_overridden(panel):
    panel.set_style(Style(font_family="Arial", font_weight=400))
    editor = panel._role_editor
    editor.set_mode("font")
    writes = []
    panel.styleChanged.connect(writes.append)
    for column, subject in ((1, "main"), (1, "ruby"), (0, "ruby")):
        editor._pick(column, subject, "text")
        family, weight, _ = panel._font_controls[editor.slot]
        assert family.isEnabled() and family.is_inherited()
        assert weight.currentData() == 0
        assert weight.isEnabled() == (column == 0)
        for combo in (family, weight):
            assert combo.property("isPlaceholderText")
            assert combo.text().startswith("跟随 · ")
            assert combo.currentText() == combo.itemText(0) != combo.text()
    assert not writes

    for combo in (family, weight):
        combo._onItemClicked(1)
        assert not combo.property("isPlaceholderText")
        assert combo.text() == combo.itemText(1)
        combo._onItemClicked(0)
        assert combo.property("isPlaceholderText")
        assert combo.text().startswith("跟随 · ")
    assert panel.subtitle_style.ruby_font_family is None
    assert panel.subtitle_style.ruby_font_weight is None


def test_font_picker_routes_all_slots_without_writes(panel):
    editor = panel._role_editor
    editor.set_mode("font")
    picker = editor.font_target
    assert editor.hint.isVisible()
    writes = []
    panel.styleChanged.connect(writes.append)
    QTest.mouseClick(picker, Qt.MouseButton.LeftButton)
    menu = picker.menu
    assert menu.isVisible() and len(menu.buttons) == 4
    for key, button in menu.buttons.items():
        column, subject = key
        if not menu.isVisible():
            picker.click()
        assert menu.buttons[picker.target].isChecked()
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        assert not menu.isVisible()
        assert picker.target == key and picker.text() == button.accessibleName()
        assert editor.canvas.subject == subject and editor.canvas.column == column
        assert panel._font_tab_stack.currentIndex() == column + 2 * int(subject == "ruby")
    editor.set_mode("font")
    assert picker.target == key and not writes


def test_keyboard_picker_cancel_and_subject_sync(panel, qtbot):
    editor = panel._role_editor
    editor.set_mode("font")
    picker = editor.font_target
    QTest.keyClick(picker, Qt.Key.Key_Down)
    menu = picker.menu
    QTest.keyClick(menu.buttons[picker.target], Qt.Key.Key_Down)
    qtbot.waitUntil(lambda: menu.focusWidget() is menu.buttons[0, "ruby"])
    QTest.keyClick(menu.focusWidget(), Qt.Key.Key_Escape)
    assert not menu.isVisible() and picker.target == (0, "main")
    picker.click()
    QTest.keyClick(menu.buttons[picker.target], Qt.Key.Key_Down)
    QTest.keyClick(menu.focusWidget(), Qt.Key.Key_Return)
    assert picker.target == (0, "ruby")
    editor.set_mode("color")
    assert editor.color_target.text() == "走字后 · 注音 · 文字"
    assert editor.hint.isHidden()
    editor.canvas.picked.emit(1, "main", "text")
    editor.set_mode("font")
    assert picker.target == (0, "main")
    picker.click()
    panel.setCurrentIndex(1)
    assert not menu.isVisible()
    panel.setCurrentIndex(0)
    assert not menu.isVisible() and picker.target == (0, "main")


def test_role_theme_switch_keeps_edits_and_manual_background(panel, qtbot):
    from PyQt6.QtGui import QColor

    from krok_helper.theme_workbench import (
        ThemeMode,
        _sync_fluent_theme,
        palette,
        theme,
    )

    editor = panel._role_editor
    canvas = editor.canvas
    editor.script._buttons["latin"].click()
    editor._pick(1, "ruby", "stroke")
    before = deepcopy(panel.subtitle_style)
    writes = []
    panel.styleChanged.connect(writes.append)
    original = theme.mode
    try:
        for mode in (ThemeMode.DARK, ThemeMode.LIGHT, ThemeMode.DARK):
            theme.mode = mode
            _sync_fluent_theme(theme.is_dark)
            qtbot.waitUntil(lambda: palette().text_secondary in editor.color_target.styleSheet())
            assert editor.hint.isHidden()
            assert canvas.style() is not None
            image = canvas.grab().toImage()
            assert (image.pixelColor(20, 20).lightness() < 128) == theme.is_dark
            # The card makes ordinary descendants transparent. Its menu needs its own surface.
            canvas.menu.ensurePolished()
            canvas.menu.adjustSize()
            qtbot.waitUntil(lambda: canvas.menu.grab().toImage().pixelColor(3, 3) == QColor(palette().card_bg))
            assert canvas.menu.palette().windowText().color() == QColor(palette().text_primary)
            assert editor.buttons["stroke"].isChecked() and editor.slot == ("ruby", "latin")
            assert panel._ruby_latin_stroke_width_spin.text() == "↳ 10"
            assert panel._ruby_latin_stroke_width_spin.toolTip() == "随日文 10 px"
        editor.background.click()
        editor.background.click()
        assert canvas.background == 2
        editor.set_mode("font")
        qtbot.waitUntil(lambda: palette().text_secondary in editor.hint.styleSheet())
        editor.browse.click()
        editor.browser.search.setText("a")
        theme.mode = ThemeMode.LIGHT
        _sync_fluent_theme(False)
        qtbot.waitUntil(lambda: palette().shell_bg in editor.browser.list.styleSheet())
        assert editor.browser.search.text() == "a" and canvas.background == 2
        canvas.follow_background.trigger()
        assert canvas.background == 1
        assert not writes and panel.subtitle_style == before
    finally:
        theme.mode = original
        _sync_fluent_theme(theme.is_dark)


def test_width_and_size_edits_reach_the_selected_font_slot(panel):
    e = panel._role_editor
    e.script._buttons["latin"].click()
    e._pick(1, "ruby", "stroke2")
    assert panel._ruby_latin_stroke2_width_spin.isVisible()
    panel._ruby_latin_stroke2_width_spin.setValue(9)
    assert panel.subtitle_style.ruby_latin_stroke2_width_px == 9
    assert panel.subtitle_style.stroke2_width_px == 5
    e._pick(1, "ruby", "text")
    e.ruby_pixels.setValue(52)
    assert panel.subtitle_style.ruby_latin_font_size_px == 52
    assert panel.subtitle_style.ruby_colors_follow_main
    panel._update_current_fill(color="#009988")
    style = panel.subtitle_style
    assert not style.ruby_colors_follow_main
    assert style.ruby_karaoke_colors.before.text.color == "#009988"
    assert style.ruby_karaoke_colors.after.text.color != "#009988"


def test_single_sizes_are_edited_in_the_layer_row_without_selecting(panel, qtbot):
    editor = panel._role_editor
    panel.set_style(Style(font_size_px=96, stroke_width_px=8, stroke2_enabled=True, stroke2_width_px=6))
    editor._pick(0, "main", "glow")
    for spin, layer, field in (
        (editor.quick_size, "text", "font_size_px"),
        (panel._stroke_width_spin, "stroke", "stroke_width_px"),
        (panel._stroke2_width_spin, "stroke2", "stroke2_width_px"),
    ):
        assert spin.isVisible() and spin.parentWidget() is editor.buttons[layer]
        spin.setFocus()
        spin.selectAll()
        QTest.keyClicks(spin, "24")
        QTest.keyClick(spin, Qt.Key.Key_Return)
        assert getattr(panel.subtitle_style, field) == 24
        assert panel._current_color_layer_key() == "glow"
    # Longer numbers must not push the neighbouring layers around.
    editor.quick_size.setValue(1234)
    qtbot.wait(1)
    widths = [button.width() for button in editor.buttons.values()]
    assert max(widths) - min(widths) <= 1

    panel._stroke2_enabled_check.setChecked(False)
    assert not panel._stroke2_width_spin.isEnabled() and not panel._stroke2_enabled_check.isVisible()
    QTest.mouseClick(editor.buttons["stroke2"], Qt.MouseButton.LeftButton, pos=QPoint(20, 60))
    assert panel._current_color_layer_key() == "stroke2"
    assert panel._stroke2_enabled_check.isVisible()


def test_shadow_and_glow_pull_their_settings_out_below_the_row(panel):
    editor = panel._role_editor
    panel.set_style(Style(decoration_kind="shadow", shadow_offset_x=3, shadow_offset_y=-2, glow_after_radius_px=9))
    shadow, glow = editor.buttons["shadow"], editor.buttons["glow"]
    assert editor.details.isHidden()
    assert (shadow.summary, glow.summary) == ("3, -2", "未启用")
    writes = []
    panel.styleChanged.connect(writes.append)

    shadow.click()
    assert editor.details.isVisible() and shadow.opened and editor.details.button is shadow
    for spin in (panel._shadow_x_spin, panel._shadow_y_spin, panel._shadow_blur_spin, panel._shadow_spread_spin):
        assert spin.isVisible() and editor.details.isAncestorOf(spin)
    shadow.click()
    assert editor.details.isHidden() and shadow.isChecked() and not shadow.opened
    # Folding is a choice for the current layer, not a lasting mode.
    editor._pick(0, "main", "text")
    editor._pick(0, "main", "shadow")
    assert editor.details.isVisible()

    glow.click()
    assert editor.details.button is glow and not panel._shadow_x_spin.isVisible()
    assert panel._glow_enabled_check.isVisible() and not panel._glow_after_radius_spin.isVisible()
    assert not writes
    panel._glow_enabled_check.click()
    assert panel._glow_after_radius_spin.isVisible() and glow.summary == "9 px"
    panel._glow_after_radius_spin.setValue(12)
    assert glow.summary == "12 px" and panel.subtitle_style.glow_after_radius_px == 12
    editor.set_mode("font")
    assert editor.details.isHidden()
    editor.set_mode("color")
    assert editor.details.isVisible()
    editor.buttons["stroke"].click()
    assert editor.details.isHidden()


@pytest.mark.parametrize("subject", ["main", "ruby"])
def test_glow_controls_preserve_zero_shadow_offsets_for_role(panel, subject):
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme

    panel.set_style(Style(custom_style_schemes={"A": SubtitleStyleScheme(
        decoration_kind="shadow", glow_before_radius_px=0, glow_after_radius_px=0,
    )}))
    panel.set_roles(["A"])
    panel.set_current_scheme_key("custom:A")
    editor = panel._role_editor
    editor._pick(1, subject, "shadow")
    assert panel._shadow_enabled_check.isChecked() and panel._decoration_sync_check.isChecked()
    panel._shadow_x_spin.setValue(0)
    panel._shadow_y_spin.setValue(0)

    def check_offsets():
        role = panel.subtitle_style.custom_style_schemes["A"]
        prefix = "ruby_" if subject == "ruby" else ""
        for field in ("shadow_offset_x", "shadow_offset_y", "shadow_before_offset_x", "shadow_before_offset_y"):
            assert getattr(role, prefix + field) == 0
        assert editor.buttons["shadow"].summary == "0, 0"

    check_offsets()
    editor.buttons["glow"].click()
    panel._glow_enabled_check.click()
    assert panel._glow_before_radius_spin.value() == panel._glow_after_radius_spin.value() == 2
    check_offsets()
    panel._glow_before_radius_spin.setValue(9)
    check_offsets()
    panel._glow_enabled_check.click()
    check_offsets()


@pytest.mark.parametrize("column,subject", [(1, "main"), (0, "ruby")])
def test_shadow_controls_preserve_zero_glow_widths_when_unsynced(panel, column, subject):
    panel.set_style(Style(
        decoration_before_sync=False, decoration_kind="glow", decoration_kind_before="glow",
        glow_before_radius_px=0, glow_after_radius_px=0, shadow_offset_x=0, shadow_offset_y=0,
    ))
    editor = panel._role_editor
    editor._pick(column, subject, "shadow")
    panel._shadow_enabled_check.click()
    assert panel._shadow_x_spin.value() == panel._shadow_y_spin.value() == 5
    assert panel._glow_enabled_check.isChecked()
    assert panel._glow_before_radius_spin.value() == panel._glow_after_radius_spin.value() == 0
    panel._shadow_x_spin.setValue(-4)
    panel._shadow_enabled_check.click()
    style = panel.subtitle_style
    assert style.glow_before_radius_px == style.glow_after_radius_px == 0
    assert style.ruby_glow_before_radius_px is None and style.ruby_glow_after_radius_px is None


def test_synced_glow_switch_does_not_seed_shadow_on_the_other_side(panel):
    panel.set_style(Style(
        decoration_before_sync=True, decoration_kind="shadow", decoration_kind_before="none",
        shadow_offset_x=0, shadow_offset_y=0, shadow_before_offset_x=0, shadow_before_offset_y=0,
    ))
    panel._role_editor._pick(0, "main", "glow")
    panel._glow_enabled_check.click()
    style = panel.subtitle_style
    assert style.decoration_kind == style.decoration_kind_before == "both"
    assert style.shadow_before_offset_x == style.shadow_before_offset_y == 0
    assert style.shadow_offset_x == style.shadow_offset_y == 0


def test_opened_settings_scroll_into_view_in_a_short_panel(panel, qtbot):
    from PyQt6.QtWidgets import QScrollArea

    editor = panel._role_editor
    panel.set_style(Style(decoration_kind="both"))
    panel.resize(950, 440)
    qtbot.wait(20)
    area = editor.parentWidget()
    while not isinstance(area, QScrollArea):
        area = area.parentWidget()
    for layer in ("shadow", "glow"):
        area.verticalScrollBar().setValue(0)
        editor.buttons[layer].click()
        top = editor.details.mapTo(area.viewport(), QPoint()).y()
        assert top >= 0 and top + editor.details.height() <= area.viewport().height()


def test_ratio_switch_to_follow_and_back_is_atomic(panel, qtbot):
    panel.set_style(Style(font_size_px=200, ruby_font_size_px=50, ruby_latin_font_size_pct=40))
    editor = panel._role_editor
    editor.script._buttons["latin"].click()
    editor._pick(1, "ruby", "shadow")
    choices = editor.size_modes[editor.slot]
    _, percent = panel._ruby_font_size_ratio_controls[editor.slot]
    qtbot.waitUntil(percent.isVisible)
    assert choices.isVisible() and percent.parentWidget() is editor.buttons["text"]
    assert editor.buttons["text"].rect().contains(percent.geometry())
    assert not editor.ruby_pixels.isVisible()
    writes = []
    panel.styleChanged.connect(writes.append)
    assert choices.currentData() == "ratio" and editor.slider.value() == 40
    choices.setCurrentIndex(choices.findData("follow"))
    assert len(writes) == 1 and writes[0].ruby_latin_font_size_px is None
    assert writes[0].ruby_latin_font_size_pct == 0 and editor.slider.value() == 50
    choices.setCurrentIndex(choices.findData("fixed"))
    assert len(writes) == 2 and writes[-1].ruby_latin_font_size_px == 50
    assert editor.ruby_pixels.isVisible() and not percent.isVisible()
    choices.setCurrentIndex(choices.findData("ratio"))
    assert len(writes) == 3 and writes[-1].ruby_latin_font_size_pct == 25
    editor.set_mode("font")
    assert not choices.isVisible() and not percent.isVisible()
    editor.slider.setValue(37)
    assert writes[-1].ruby_latin_font_size_pct == 37
    assert writes[-1].ruby_font_size_px == 50


def test_ruby_color_follow_preserves_explicit_sizes_and_scales_unset_effects(panel):
    from krok_helper.subtitle_render.domain.models import style_from_dict, style_to_dict

    panel.set_style(Style(
        font_size_px=100, ruby_font_size_pct=50, decoration_kind="both",
        shadow_offset_x=16, shadow_offset_y=-12, glow_after_radius_px=20,
        stroke_width_px=16, ruby_stroke_width_px=None,
    ))
    e = panel._role_editor
    e._pick(0, "ruby", "shadow")
    assert panel._shadow_x_spin.value() == 8 and panel._shadow_y_spin.value() == -6
    panel._shadow_x_spin.setValue(3)
    e.buttons["glow"].click()
    assert panel._glow_after_radius_spin.value() == 10
    panel._glow_after_radius_spin.setValue(7)
    e.buttons["stroke"].click()
    width, _, _ = panel._font_stroke_controls[e.slot]
    assert width.value() == 8
    width.setValue(4)
    follow = panel._ruby_colors_follow_main_check
    assert follow.isChecked() and panel.subtitle_style.ruby_colors_follow_main
    follow.click()
    panel._ruby_apply_main_btn.click()
    assert not panel.subtitle_style.ruby_colors_follow_main
    follow.click()
    panel._ruby_font_size_pct_spin.setValue(25)
    saved = style_from_dict(style_to_dict(panel.subtitle_style))
    assert saved.ruby_colors_follow_main and saved.ruby_font_size_pct == 25
    assert saved.ruby_shadow_offset_x == 3 and saved.ruby_shadow_offset_y is None
    assert saved.ruby_glow_after_radius_px == 7 and saved.ruby_stroke_width_px == 4
    panel.set_style(saved)
    e._pick(0, "main", "shadow")
    panel._shadow_x_spin.setValue(24)
    e._pick(0, "ruby", "shadow")
    assert panel._shadow_x_spin.value() == 3 and panel._shadow_y_spin.value() == -3


@pytest.mark.parametrize("script", ["japanese", "latin"])
def test_ratio_relinks_both_outline_widths_but_keeps_switch_with_palette(panel, script):
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    from krok_helper.subtitle_render.engine.ruby.style_semantics import (
        ruby_script_stroke_style,
        ruby_stroke2_width,
        ruby_stroke_width,
    )
    from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role

    panel.set_style(Style(
        font_size_px=100, stroke_width_px=16, stroke2_enabled=True, stroke2_width_px=8,
        ruby_stroke_width_px=11, ruby_stroke2_width_px=9, ruby_stroke2_enabled=False,
        ruby_latin_stroke_width_px=13, ruby_latin_stroke2_width_px=7,
        shadow_offset_x=16, shadow_offset_y=-12, glow_after_radius_px=20, decoration_kind="both",
        custom_style_schemes={"A": SubtitleStyleScheme(ruby_colors_follow_main=True)},
    ))
    panel.set_roles(["A"])
    panel.set_current_scheme_key("custom:A")
    e = panel._role_editor
    e.script._buttons[script].click()
    e._pick(0, "ruby", "stroke2")
    first, enabled, second = panel._font_stroke_controls[e.slot]
    choices = e.size_modes[e.slot]
    _, percent = panel._ruby_font_size_ratio_controls[e.slot]
    writes = []
    panel.styleChanged.connect(writes.append)
    choices.setCurrentIndex(choices.findData("ratio"))
    assert len(writes) == 1
    percent.setValue(50)

    def resolved():
        style = style_for_role(panel.subtitle_style, "A")
        return ruby_script_stroke_style(style, "a" if script == "latin" else "字")

    assert (ruby_stroke_width(resolved()), ruby_stroke2_width(resolved())) == (8, 4)
    assert enabled.isChecked() and not enabled.isEnabled() and second.isEnabled()
    second.setValue(6)
    percent.setValue(25)
    assert (ruby_stroke_width(resolved()), ruby_stroke2_width(resolved())) == (4, 6)
    assert panel.subtitle_style.ruby_stroke_width_px == 11
    if script == "japanese":
        assert (first.value(), second.value()) == (4, 6)
        assert panel._shadow_x_spin.value() == 4 and panel._shadow_y_spin.value() == -3
        assert panel._glow_after_radius_spin.value() == 5
    panel._stroke2_enabled_check.setChecked(False)
    assert ruby_stroke2_width(resolved()) == 0 and not enabled.isChecked()
    panel._ruby_colors_follow_main_check.click()
    assert enabled.isEnabled() and not enabled.isChecked()
    panel._stroke2_enabled_check.setChecked(True)
    assert not enabled.isChecked() and ruby_stroke2_width(resolved()) == 0
    panel._ruby_colors_follow_main_check.click()
    assert enabled.isChecked() and ruby_stroke2_width(resolved()) == 6


def test_strip_pointer_editing_and_angle_are_independent(panel, qtbot, monkeypatch):
    from PyQt6.QtGui import QColor

    from krok_helper.subtitle_render.frontend.properties import property_panel

    panel._update_current_fill(mode="gradient_vertical", gradient_space="glyph",
                               gradient_stops=[(0, "#000000"), (100, "#FFFFFF")])
    bar = panel._gradient_editor
    qtbot.waitUntil(lambda: bar.isVisible() and bar.width() > 250)
    QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar._bar_rect().center().toPoint())
    pos, color = bar.selected_stop
    assert abs(pos - 50) < 0.3 and abs(QColor(color).red() - 128) <= 1
    panel._gradient_stop_position_spin.setValue(24.125)
    monkeypatch.setattr(property_panel, "_select_color", lambda *args: QColor("#007ACC"))
    marker = bar._marker_center(24.125).toPoint()
    QTest.mouseDClick(bar, Qt.MouseButton.LeftButton, pos=marker)
    assert bar.selected_stop == (24.125, "#007ACC")
    assert bar.grab().toImage().pixelColor(marker * bar.devicePixelRatio()) == QColor("#007ACC")
    panel._gradient_reverse_btn.click()
    assert bar.selected_stop == (75.875, "#007ACC")
    assert panel._current_paint_fill().gradient_stops == bar.stops
    assert panel._current_paint_fill().mode == "gradient_vertical"
    QTest.mouseClick(panel._gradient_dial, Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.ShiftModifier, pos=QPoint(26, 25))
    assert panel._current_paint_fill().gradient_angle_deg == 45
    panel._gradient_angle_h_btn.click()
    panel._gradient_space_combo.setCurrentIndex(panel._gradient_space_combo.findData("line"))
    assert panel._ruby_horizontal_gradient_with_main_check.isVisible()
    panel._gradient_angle_v_btn.click()
    assert not panel._ruby_horizontal_gradient_with_main_check.isVisible()
    assert bar._orientation == "horizontal" and bar.selected_stop == (75.875, "#007ACC")
    QTest.keyClick(bar, Qt.Key.Key_Delete)
    assert len(panel._current_paint_fill().gradient_stops) == 2
    QTest.keyClick(bar, Qt.Key.Key_Delete)
    assert len(bar.stops) == 2


def test_toolbar_reversal_keeps_drawn_gradient_editable(panel):
    from krok_helper.subtitle_render.domain.paint import GradientPath

    path = GradientPath(
        points=[(0.0, 0.0), (0.2, 0.5), (0.5, 0.5), (1.0, 0.0)],
        anchors=[(0, "#FFFFFF"), (1, "#AABBCC"), (2, "#884422"), (3, "#FF0000")],
        waypoint_ids=[2, 1],
    )
    stops = [(0, "#FFFFFF"), (20, "#AABBCC"), (70, "#884422"), (100, "#FF0000")]
    panel._update_current_fill(mode="gradient_radial", gradient_stops=stops, gradient_path=path)
    panel._gradient_reverse_btn.click()
    fill = panel._current_paint_fill()
    assert fill.gradient_path.points == path.points[::-1]
    assert fill.gradient_path.anchors[1] == (1, "#884422")
    assert fill.gradient_path.waypoint_ids == [1, 2]
    assert fill.gradient_stops[1] == (30, "#884422")
    panel._gradient_reverse_btn.click()
    assert panel._current_paint_fill().gradient_path == path
    assert panel._current_paint_fill().gradient_stops == stops


def _drag_hue(row, value, *, release=True):
    """Drag by the round handle, which keeps mouse presses to itself."""
    slider = row.control._slider
    handle = slider.handle
    start = handle.rect().center()
    QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=start)
    travel = slider.grooveLength / (slider.maximum() - slider.minimum())
    middle = slider.handle.width() / 2
    for target in (value // 2, value):
        x = round((target - slider.minimum()) * travel + middle)
        QTest.mouseMove(slider, QPoint(x, 11))
    if release:
        QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=start)


def test_hue_drag_previews_then_writes_once(panel):
    from krok_helper.subtitle_render.domain.hue_shift import shift_hue

    stops = [(0, "#C2003A"), (40, "#FFFFFF"), (100, "#80FF8A3D")]
    panel._update_current_fill(mode="gradient_horizontal", gradient_stops=stops)
    row, canvas = panel._gradient_hue_row, panel._role_editor.canvas
    assert row.isHidden()
    panel._gradient_hue_btn.click()
    assert row.isVisible() and row.control.value() == 0
    events = []
    panel.styleChanged.connect(lambda _style: events.append("write"))
    panel.styleEditBoundary.connect(lambda: events.append("boundary"))

    _drag_hue(row, 60, release=False)
    degrees = row.control.value()
    assert abs(degrees - 60) <= 2 and not events
    expected = [(p, shift_hue(c, degrees)) for p, c in stops]
    assert panel._current_paint_fill().gradient_stops == stops
    assert panel._gradient_editor.stops == expected
    assert canvas._preview_style.karaoke_colors.after.text.gradient_stops == expected
    QTest.mouseRelease(row.control._slider.handle, Qt.MouseButton.LeftButton)
    assert events == ["boundary", "write", "boundary"]
    fill = panel._current_paint_fill()
    assert fill.gradient_stops == expected and fill.gradient_stops[1] == (40, "#FFFFFF")
    assert (fill.start_color, fill.end_color) == (expected[0][1], expected[-1][1])
    assert canvas._preview_style is None

    # Later angles still count from the first colors, so nothing drifts.
    for value in (-170, 33, 91):
        row.control._spin.setValue(value)
    assert panel._current_paint_fill().gradient_stops == [(p, shift_hue(c, 91)) for p, c in stops]
    row.control._spin.setValue(0)
    assert panel._current_paint_fill().gradient_stops == stops


def test_hue_starts_over_after_other_edits_slots_and_reopening(panel):
    stops = [(0, "#C2003A"), (100, "#FF8A3D")]
    panel._update_current_fill(mode="gradient_radial", gradient_stops=stops)
    row, button = panel._gradient_hue_row, panel._gradient_hue_btn
    button.click()
    undo = deepcopy(panel.subtitle_style)
    row.control._spin.setValue(50)
    shifted = panel._current_paint_fill().gradient_stops
    assert shifted != stops
    panel.set_style(undo)
    assert row.control.value() == 0 and panel._current_paint_fill().gradient_stops == stops

    row.control._spin.setValue(50)
    panel._gradient_editor.select_stop(0)
    assert row.control.value() == 50  # Selecting a stop edits nothing.
    panel._gradient_editor.set_selected_color("#00FF00")
    assert row.control.value() == 0
    edited = panel._current_paint_fill().gradient_stops
    assert edited[0] == (0, "#00FF00")

    row.control._spin.setValue(50)
    panel._role_editor._pick(1, "main", "text")
    assert row.control.value() == 0
    panel._role_editor._pick(0, "main", "text")
    after = panel._current_paint_fill().gradient_stops
    button.click()
    button.click()
    assert row.isVisible() and row.control.value() == 0
    assert panel._current_paint_fill().gradient_stops == after


def test_hue_keeps_drawn_route_and_turns_split_bands(panel):
    from krok_helper.subtitle_render.domain.gradient_path import anchor_route, bake_path
    from krok_helper.subtitle_render.domain.hue_shift import shift_hue

    route = anchor_route(["#C2003A", "#FF8A3D"])
    panel._update_current_fill(mode="gradient_horizontal", gradient_path=route,
                               gradient_stops=bake_path(route, "#C2003A", "#FF8A3D"))
    panel._gradient_hue_btn.click()
    panel._gradient_hue_row.control._spin.setValue(45)
    path = panel._current_paint_fill().gradient_path
    assert [c for _, c in path.anchors] == [shift_hue(c, 45) for _, c in route.anchors]

    bands = [(0, "#E60026"), (30, "#888888"), (60, "#7A0010"), (100, "#7A0010")]
    panel._update_current_fill(mode="split_vertical", split_stops=bands)
    panel._split_hue_btn.click()
    _drag_hue(panel._split_hue_row, -90)
    degrees = panel._split_hue_row.control.value()
    fill = panel._current_paint_fill()
    assert fill.split_stops == [(p, shift_hue(c, degrees)) for p, c in bands]
    assert (fill.split_top_color, fill.split_bottom_color) == (fill.split_stops[0][1], fill.split_stops[2][1])
    assert fill.split_position_pct == 30
    assert fill.gradient_path == path


def test_toolbar_preserves_split_bands_and_solid_clipboard(panel, qapp):
    color = "#80ABCDEF"
    panel._update_current_fill(mode="solid", color=color)
    panel._solid_copy_btn.click()
    assert qapp.clipboard().text() == color
    panel._role_editor._pick(1, "main", "text")
    panel._solid_paste_btn.click()
    assert panel._current_paint_fill().color == color
    stops = [(0, "#001122"), (20, "#335577"), (55, "#888888"), (100, "#888888")]
    panel._update_current_fill(mode="split_vertical", split_stops=stops)
    panel._split_reverse_btn.click()
    assert panel._current_paint_fill().split_stops == [
        (0, "#888888"), (45, "#335577"), (80, "#001122"), (100, "#001122")
    ]
    panel._split_reverse_btn.click()
    assert panel._current_paint_fill().split_stops == stops
    panel._fill_mode_pill._buttons["solid"].click()
    assert panel._current_paint_fill().color == color


def test_trial_font_cancel_and_switch_roles_never_write(panel, qtbot):
    panel.set_roles(["A", "B"])
    panel.set_current_scheme_key("custom:A")
    e = panel._role_editor
    e.set_mode("font")
    history = panel._font_combo.font_history
    families = panel._font_combo.font_families
    before = history.load(families)
    writes = []
    panel.styleChanged.connect(writes.append)
    e.browse.click()
    b = e.browser
    assert b.list.count() > 1
    b.list.setCurrentRow(1)
    qtbot.waitUntil(lambda: e.canvas._preview_style is not None)
    QTest.keyClick(b.search, Qt.Key.Key_Escape)
    assert e.canvas._preview_style is None and e.inspector.currentWidget() is panel._font_section
    e.browse.click()
    panel.set_current_scheme_key("custom:B")
    assert b.canvas is None and e.canvas._preview_style is None
    assert not writes
    assert history.load(families) == before


def test_font_accept_and_favorites_preserve_other_settings(panel, monkeypatch):
    from krok_helper.subtitle_render.settings.store import SubtitleRenderSettingsStore

    data = {"another": True}
    monkeypatch.setattr(SubtitleRenderSettingsStore, "load", lambda self: dict(data))

    def update(self, key, merge):
        data[key] = merge(data.get(key))
        return data[key]

    monkeypatch.setattr(SubtitleRenderSettingsStore, "update_field", update)
    editor = panel._role_editor
    editor.set_mode("font")
    editor.browse.click()
    b = editor.browser
    b.list.setCurrentRow(0 if panel._font_combo.currentIndex() != 0 else 1)
    name = b.list.currentItem().text()
    b.star.click()
    b.tabs._buttons["star"].click()
    assert b.list.count() == 1 and b.list.currentItem().text() == name
    b.apply.click()
    assert panel.subtitle_style.font_family == name
    assert data == {"another": True, "role_fonts_star": [name], "role_fonts_recent": [name]}

    # The four role slots and the trial browser see one another's choices immediately.
    for combo, _, _ in panel._font_controls.values():
        combo._showComboMenu()
        menu = combo.dropMenu
        assert [item.text() for item in menu.shortcuts.items] == [name]
        menu.shortcuts.tabs._buttons["star"].click()
        assert [item.text() for item in menu.shortcuts.items] == [name]
        menu.close()
    combo = panel._ruby_font_latin_combo
    other = next(family for family in combo.font_families if family != name)
    combo._onItemClicked(combo.findText(other))
    editor.browse.click()
    b.tabs._buttons["recent"].click()
    assert [b.list.item(i).text() for i in range(b.list.count())] == [other, name]
    assert data["role_fonts_star"] == [name]


def test_phase_buttons_keep_layer_and_subject_and_show_only_its_switch(panel):
    editor = panel._role_editor
    after, before = editor.canvas.phase_buttons
    panel.set_style(Style(decoration_kind="both"))
    writes = []
    panel.styleChanged.connect(writes.append)
    editor._pick(0, "ruby", "shadow")
    assert after.isChecked() and not before.isChecked()
    assert panel._shadow_enabled_check.isVisible() and not panel._glow_enabled_check.isVisible()
    assert not panel._decoration_sync_check.isVisible()
    QTest.mouseClick(before, Qt.MouseButton.LeftButton)
    assert editor.color_target.text() == "走字前 · 注音 · 阴影"
    assert before.isChecked() and not after.isChecked()
    assert panel._decoration_sync_check.isVisible()
    editor.buttons["glow"].click()
    assert panel._glow_enabled_check.isVisible() and not panel._shadow_enabled_check.isVisible()
    after.click()
    assert editor.color_target.text() == "走字后 · 注音 · 发光"
    editor.set_mode("font")
    assert not after.isVisible() and not before.isVisible()
    editor.set_mode("color")
    assert after.isVisible() and after.isChecked() and not writes
    editor._pick(0, "main", "glow")
    panel._glow_enabled_check.click()
    assert panel.subtitle_style.decoration_kind == "shadow"
    assert panel._glow_enabled_check.isVisible() and not panel._glow_enabled_check.isChecked()
    assert not panel._shadow_enabled_check.isVisible()
    panel._glow_enabled_check.click()
    assert panel.subtitle_style.decoration_kind == "both"
    editor.buttons["shadow"].click()
    panel._shadow_enabled_check.click()
    assert panel.subtitle_style.decoration_kind == "glow"


def test_callout_anchors_sit_inside_visible_paint_even_for_soft_layers():
    import numpy as np

    from krok_helper.subtitle_render.frontend.properties.roles.sample import LayerMask

    pixels = np.zeros((9, 20), dtype=np.uint8)
    pixels[1:8, 1:8] = 60  # A soft glow that never reaches full coverage.
    pixels[4, 8:19] = 60  # A hairline has to stay reachable.
    pixels[:, 19] = 15
    anchors = LayerMask(pixels, QRectF(4, 2, 20, 9)).anchors
    deepest = anchors[anchors[:, 2].argmax()]
    assert tuple(deepest) == (8.5, 6.5, 4)
    assert anchors[:, 0].max() == 22.5 and len(anchors) == 49 + 11
    rivals = np.zeros_like(pixels)
    rivals[:, :8] = 200  # The shadow owns this area, even though the glow reaches it.
    assert LayerMask(pixels, QRectF(4, 2, 20, 9), rivals).anchors[:, 0].min() == 12.5
    assert len(LayerMask(pixels, QRectF(4, 2, 20, 9), np.full_like(pixels, 200)).anchors) == 49 + 11
    large = LayerMask(np.pad(np.full((900, 900), 255, dtype=np.uint8), 150), QRectF(10, 20, 1200, 1200)).anchors
    assert large[:, 0].min() >= 160 and large[:, 1].max() < 1070 and large[:, 2].max() > 8


def test_phase_selection_and_hover_callout_never_change_sample_colors(panel):
    from types import SimpleNamespace

    import numpy as np
    from PyQt6.QtGui import QColor, QImage

    from krok_helper.subtitle_render.frontend.properties.roles.sample import LayerMask

    canvas = panel._role_editor.canvas
    frame = QImage(60, 60, QImage.Format.Format_ARGB32_Premultiplied)
    ink = QColor("#26D9FC")
    frame.fill(ink)
    sample = canvas.sample(0)
    sample.display = SimpleNamespace(images=[frame], frame_at=lambda time: frame)
    sample.masks[PHASES["after"], "main", "text"] = LayerMask(
        np.full((60, 30), 255, dtype=np.uint8), QRectF(0, 0, 30, 60)
    )

    def colors():
        image = canvas.grab().toImage()
        dpr = image.devicePixelRatio()
        centers = [canvas.target(col).center() for col in (0, 1)]
        return [
            [image.pixelColor(((center + QPointF(x, 0)) * dpr).toPoint()) for x in range(-24, 24)]
            for center in centers
        ]

    for button in reversed(canvas.phase_buttons):
        button.click()
        assert colors() == [[ink] * 48] * 2
    sample.masks[PHASES["before"], "main", "text"] = sample.masks[PHASES["after"], "main", "text"]
    assert canvas.layer == "text" and canvas.column == 0
    canvas.layer = "glow"  # The edited layer has no paint, hence no callout.
    plain = canvas.grab().toImage()
    for col in (0, 1):
        canvas.point((col, "main", "text", ("text",)))
        assert colors() == [[ink] * 48] * 2
        marked = canvas.grab().toImage()
        half = marked.width() // 2
        for side in (0, 1):
            part = (side * half, 0, half, marked.height())
            assert (marked.copy(*part) != plain.copy(*part)) == (side == col)
    canvas.point(None)
    assert canvas.grab().toImage() == plain
    canvas.layer = "text"
    assert canvas.grab().toImage() != plain and colors() == [[ink] * 48] * 2


def test_callout_follows_the_edited_layer_and_yields_to_the_pointer(panel):
    editor = panel._role_editor
    canvas = editor.canvas
    editor._pick(1, "ruby", "stroke")
    assert canvas._callout_target() == (1, "ruby", "stroke")
    editor.buttons["shadow"].click()
    assert canvas._callout_target() == (1, "ruby", "shadow")
    canvas.point((0, "main", "text", ("text",)))
    assert canvas._callout_target() == (0, "main", "text")
    canvas.point(None)
    assert canvas._callout_target() == (1, "ruby", "shadow")
    canvas.phase_buttons[0].click()
    assert canvas._callout_target() == (0, "ruby", "shadow")
    canvas._play.start()
    assert canvas._callout_target() is None
    canvas._play.stop()
    editor.set_mode("font")
    assert canvas._callout_target() is None


@pytest.mark.real_skia
@pytest.mark.usefixtures("binary")
def test_edited_layer_callout_never_blinks_while_its_paint_or_width_changes(panel, qtbot, monkeypatch):
    from dataclasses import replace

    from PyQt6.QtGui import QPainter

    style = Style(decoration_kind="both")
    panel.set_style(style)
    editor = panel._role_editor
    canvas = editor.canvas
    sample = canvas.sample(0)
    qtbot.waitUntil(lambda: len(sample.masks) == 20, timeout=15000)
    editor.buttons["stroke"].click()
    drawn = []
    draw = QPainter.drawText
    monkeypatch.setattr(QPainter, "drawText", lambda p, *args: (drawn.append(args[-1]), draw(p, *args))[1])
    for width in (style.stroke_width_px + 2, style.stroke_width_px + 4):
        panel.set_style(replace(style, stroke_width_px=width))
        canvas._request()
        frames = 0
        while sample.busy or not sample.masks:
            drawn.clear()
            canvas.grab()
            assert "描边" in drawn
            frames += 1
            qtbot.wait(1)
        assert frames
    panel.set_style(replace(style, stroke_width_px=0))
    canvas._request()
    qtbot.waitUntil(lambda: not sample.busy, timeout=15000)
    drawn.clear()
    canvas.grab()
    assert "描边" not in drawn


def test_callout_stays_in_the_card_and_avoids_its_own_label(panel):
    from types import SimpleNamespace

    import numpy as np
    from PyQt6.QtGui import QImage

    from krok_helper.subtitle_render.frontend.properties.roles.sample import LayerMask

    canvas = panel._role_editor.canvas
    frame = QImage(60, 60, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.sample(0).display = SimpleNamespace(images=[frame], frame_at=lambda time: frame)
    mask = LayerMask(np.full((60, 60), 255, dtype=np.uint8), QRectF(0, 0, 60, 60))
    for col, subject, zoom in ((0, "main", 1), (1, "main", 4), (0, "ruby", 1), (1, "ruby", 4)):
        canvas.zoom = zoom
        label, anchor = canvas._callout(col, subject, mask, QSizeF(60, 22))
        assert canvas.area(col).contains(label) and canvas.area(col).contains(anchor)
        assert not label.contains(anchor)
        assert (label.center().y() < canvas.height() / 2) == (subject == "ruby")
    canvas.pan = QPointF(5000, 0)
    assert canvas._callout(1, "ruby", mask, QSizeF(60, 22))[1] is None


def test_facing_edges_do_not_expand_into_the_other_sample(panel):
    canvas = panel._role_editor.canvas
    sample = canvas.sample(0)
    sample.boxes = {"ruby": QRectF(8, 0, 85, 42), "main": QRectF(0, 44, 100, 94)}
    for factor in (1.0, 0.3, 10):
        canvas.zoom_by(factor)
        for col in (0, 1):
            assert canvas.box(col, "ruby").bottom() < canvas.box(col, "main").top()
            for subject, bounds in sample.boxes.items():
                assert canvas.box(col, subject).contains(canvas.mapped(col, bounds))


@pytest.mark.real_skia
@pytest.mark.usefixtures("binary")
def test_role_samples_ignore_background_and_particles_in_both_modes(panel, qtbot):
    from krok_helper.subtitle_render.engine.fx.particles import line_has_fx_particles

    editor = panel._role_editor
    canvas = editor.canvas
    style = Style(
        decoration_kind="both",
        line_band_image="preset:stars",
        line_band_enabled=True,
        entry_fx="sparkle",
        exit_fx="ripple",
        sing_fx="twinkle",
        scanline_enabled=True,
        scanline_effect="sparkle",
    )
    panel.set_style(style)
    canvas._request()
    sample = canvas.sample(0)
    qtbot.waitUntil(lambda: len(sample.masks) == 20, timeout=15000)
    assert not sample.clip.style.line_band_enabled and not line_has_fx_particles(sample.clip.style)
    canvas.play(True)
    qtbot.waitUntil(lambda: sample.picture.ready and len(sample.display.images) == 21, timeout=15000)
    assert not sample.clip.style.line_band_enabled and not line_has_fx_particles(sample.clip.style)
    canvas.play(False)
    editor.set_mode("font")
    qtbot.waitUntil(lambda: canvas.sample(1).boxes.get("main") is not None, timeout=15000)
    assert panel.subtitle_style.line_band_enabled and line_has_fx_particles(panel.subtitle_style)
    for col in (0, 1):
        display_style = canvas.sample(col).clip.style
        assert not display_style.line_band_enabled and not line_has_fx_particles(display_style)
        assert canvas.box(col, "ruby").bottom() < canvas.box(col, "main").top()


@pytest.mark.real_skia
@pytest.mark.usefixtures("binary")
def test_skia_layers_and_font_handle_use_actual_sample_pixels(panel, qtbot):
    panel.set_style(Style(decoration_kind="both", ruby_font_size_pct=45))
    c = panel._role_editor.canvas
    sample = c.sample(0)
    qtbot.waitUntil(lambda: len(sample.masks) == 20, timeout=15000)
    assert all(
        (time, s, layer) in sample.masks
        for time in PHASES.values()
        for s in ("ruby", "main")
        for layer in LAYERS
    )
    for col, time in enumerate((2500, 500)):
        for subject in ("main", "ruby"):
            for layer in LAYERS:
                mask = sample.masks[time, subject, layer]
                y, x = divmod(int(mask.pixels.argmax()), mask.pixels.shape[1])
                point = c.mapped(col, mask.rect).topLeft() + QPointF(x + 0.5, y + 0.5) * (
                    c._scale() / sample.scale
                )
                hit = c.hit(point)
                assert hit and hit[0] == col and hit[1] == subject and layer in hit[3]
    # Overlapping layers must not share the spot their callouts point at.
    for subject in ("main", "ruby"):
        spots = [
            c._callout(0, subject, sample.masks[2500, subject, layer], QSizeF(40, 22))[1] for layer in LAYERS
        ]
        assert all((a - b).manhattanLength() > 3 for i, a in enumerate(spots) for b in spots[:i])
    # The two default black layers must still be distinct targets.
    for layer in ("stroke2", "shadow"):
        mask = sample.masks[2500, "main", layer]
        point = c.mapped(0, mask.rect)
        found = next(
            (
                QPoint(x, y)
                for y in range(int(point.top()), int(point.bottom()))
                for x in range(int(point.left()), int(point.right()))
                if (hit := c.hit(QPointF(x, y))) and hit[:3] == (0, "main", layer)
            ),
            None,
        )
        assert found is not None
        QTest.mouseClick(c, Qt.MouseButton.LeftButton, pos=found)
        assert panel._current_color_layer_key() == layer
    panel._role_editor.set_mode("font")
    qtbot.waitUntil(lambda: c.sample(1).boxes.get("main") is not None, timeout=15000)
    c.picked.emit(0, "ruby", "text")
    start = c.handles()["size"].toPoint()
    scale = c._scale()
    writes = []
    panel.styleChanged.connect(writes.append)
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(c, start + QPoint(15, 6))
    assert not writes
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=start + QPoint(15, 6))
    assert len(writes) == 1 and writes[-1].ruby_font_size_pct > 45
    assert c._scale() == pytest.approx(scale)

    qtbot.waitUntil(lambda: c.sample(1).picture.ready and "main" in c.sample(1).boxes, timeout=15000)
    c.picked.emit(1, "main", "text")
    start = c.handles()["right"].toPoint()
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(c, start + QPoint(18, 0))
    QTest.keyClick(c, Qt.Key.Key_Escape)
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=start + QPoint(18, 0))
    assert len(writes) == 1
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(c, start + QPoint(18, 0))
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=start + QPoint(18, 0))
    assert len(writes) == 2 and writes[-1].latin_font_stretch_pct > 100
