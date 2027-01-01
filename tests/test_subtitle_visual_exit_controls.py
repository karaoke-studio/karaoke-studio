"""四种独立退场的菜单、工程读写和 QPainter 样片回归。"""
from dataclasses import replace

import pytest

from krok_helper.subtitle_render.domain.models import Style, style_from_dict, style_to_dict, style_with_line_animation
from krok_helper.subtitle_render.domain.timing import LineAnimationOverride, TimingLine, VISUAL_EXIT_LABELS
from krok_helper.subtitle_render.domain.line_effects import LineEffects
from krok_helper.subtitle_render.frontend.properties.controls.animation_preview import AnimationPreviewCanvas
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
from krok_helper.subtitle_render.serialization.timing import line_animation_override_from_dict, line_animation_override_to_dict


def line_editor(style, override):
    """特效页里正在单独编辑一行；返回面板、编辑器和读取当前设置的方法。"""
    panel = PropertyPanel()
    panel.set_style(style)
    panel.set_effect_lines((0,), (LineEffects(animation=override),))
    panel.show_line_effects()
    editor = panel._effect_board.lines
    for key in ("exit", "entry"):
        panel.select_effect(key)
    return panel, editor, lambda: editor.effects[0].animation


@pytest.mark.parametrize("removed", ("spectrum_rebuild", "koi_swim"))
def test_removed_animation_falls_back_without_losing_other_animation_settings(removed):
    assert removed not in VISUAL_EXIT_LABELS
    fields = ("entry_anim", "exit_anim", "section_head_anim", "section_tail_anim")
    saved = style_to_dict(style_from_dict(dict.fromkeys(fields, removed)))
    assert all(saved[field] == "fade" for field in fields)
    for field in ("entry_anim", "exit_anim"):
        payload = dict(entry_anim="data_decode", exit_anim="pixel_rebuild",
                       entry_duration_ms=725, exit_duration_ms=440, karaoke_anim="no_wipe")
        restored = line_animation_override_from_dict({**payload, field: removed})
        assert restored is not None
        saved = line_animation_override_to_dict(restored)
        assert {key: saved[key] for key in payload} == {**payload, field: "fade"}


def test_visual_exits_are_independent_and_wind_direction_restores(qapp):
    """从菜单换挡再重新载入，所有退场均有自己的稳定 ID，风向只在需要时显示。"""
    panel = PropertyPanel()
    try:
        kinds = panel._exit_anim_combo
        panel.set_style(Style(exit_anim="wind_dissolve", wind_exit_direction="left"))
        assert not panel._wind_direction_field.isHidden()
        assert panel._wind_direction_combo.currentData() == "left"
        for kind, label in VISUAL_EXIT_LABELS.items():
            assert kinds.itemText(kinds.findData(kind)) == label
            kinds.setCurrentIndex(kinds.findData(kind))
            saved = style_to_dict(panel.subtitle_style)
            assert style_from_dict(saved).exit_anim == kind
            assert panel._wind_direction_field.isHidden() == (kind != "wind_dissolve")
        panel.set_style(Style(exit_anim="fade", section_edge_anim_enabled=True,
                              section_tail_anim="wind_dissolve", wind_exit_direction="up"))
        # 只有段尾用到的方向，编辑退场时才显示。
        panel.select_effect("exit")
        assert not panel._wind_direction_field.isHidden()
        direction = panel._wind_direction_combo
        direction.setCurrentIndex(direction.findData("down"))
        assert panel.subtitle_style.wind_exit_direction == "down"
        assert panel._section_tail_anim_combo.property("windDirection") == "down"
        panel._section_edge_check.setChecked(False)
        assert panel._wind_direction_field.isHidden()
        assert style_from_dict({}).wind_exit_direction == "writing"
        assert style_from_dict({"wind_exit_direction": []}).wind_exit_direction == "writing"
    finally:
        panel.close()
        panel.deleteLater()


def test_visual_entries_are_available_globally_for_section_heads_and_per_line(qapp):
    """入场可独立选择；重开工程和单行对话框后，入退场和风向均能恢复。"""
    panel = PropertyPanel()
    line_panel, line, own = line_editor(Style(), LineAnimationOverride(exit_anim="glow_out"))
    try:
        panel.set_style(Style(exit_anim="glow_out", section_edge_anim_enabled=True))
        entry, head = panel._entry_anim_combo, panel._section_head_anim_combo
        for kind, label in VISUAL_EXIT_LABELS.items():
            for combo in (entry, head, line.combos["entry"]):
                assert combo.findData(kind) >= 0
                assert combo.itemText(combo.findData(kind)) == label
                combo.setCurrentIndex(combo.findData(kind))
            saved = style_from_dict(style_to_dict(panel.subtitle_style))
            assert (saved.entry_anim, saved.section_head_anim, saved.exit_anim) == (kind, kind, "glow_out")
            override = line_animation_override_from_dict(line_animation_override_to_dict(own()))
            assert (override.entry_anim, override.exit_anim) == (kind, "glow_out")
            assert line.directions["wind_exit_direction"].isHidden()

        head.setCurrentIndex(head.findData("wind_dissolve"))
        assert panel._wind_direction_field.isHidden()
        panel._section_edge_check.setChecked(False)
        assert panel._wind_direction_field.isHidden()
        entry.setCurrentIndex(entry.findData("wind_dissolve"))
        assert panel._wind_direction_field.isHidden()
        # 同一句可由左往右入场、向上退场；只有选中风化退场才显示风向设置。
        exit_combo = panel._exit_anim_combo
        exit_combo.setCurrentIndex(exit_combo.findData("wind_dissolve"))
        assert not panel._wind_direction_field.isHidden()
        panel._wind_direction_combo.setCurrentIndex(panel._wind_direction_combo.findData("up"))
        assert exit_combo.property("windDirection") == "up"
        panel._wind_direction_combo.setCurrentIndex(panel._wind_direction_combo.findData("writing"))
        panel._update_style(vertical=True)
        assert exit_combo.property("windDirection") == "down"
        line_exit, wind = line.combos["exit"], line.directions["wind_exit_direction"]
        line.combos["entry"].setCurrentIndex(line.combos["entry"].findData("wind_dissolve"))
        assert wind.isHidden()
        line_panel.select_effect("exit")
        line_exit.setCurrentIndex(line_exit.findData("wind_dissolve"))
        assert not wind.isHidden()
        wind.setCurrentIndex(wind.findData("down"))
        assert line_exit.property("windDirection") == "down"
        assert own().wind_exit_direction == "down"
    finally:
        for widget in (panel, line_panel):
            widget.close()
            widget.deleteLater()


@pytest.mark.parametrize(("effect", "suggested_ms"), [(name, 1000) for name in (
    "text_scramble", "feather_burst", "petal_burst",
    "butterfly_flight", "dandelion_drift", "bubble_pop",
    "firefly_dance", "paper_crane", "gold_leaf", "light_threads",
    "komorebi", "train_windows", "moonbeam", "senko_hanabi", "sumi_flow", "glass_chime",
    "chime_sway", "tidal_wave", "string_pluck", "split_flap", "tape_warp",
)] + [
    ("iai_slash", 300), ("swallow_return", 450), ("twin_blades", 500), ("crescent_slash", 600), ("sword_rain", 700),
    ("rift_slash", 650), ("ink_slash", 550), ("lightning_cut", 400), ("piercing_arrow", 550),
    ("blade_storm", 750), ("snow_moon_flower", 1000),
])
def test_animation_selection_and_saved_duration(qapp, effect, suggested_ms):
    panel = PropertyPanel()
    try:
        panel.set_style(Style(exit_fade_ms=745))
        for combo in (panel._entry_anim_combo, panel._exit_anim_combo):
            combo.setCurrentIndex(combo.findData(effect))
        restored = style_from_dict(style_to_dict(panel.subtitle_style))
        assert restored.entry_anim == restored.exit_anim == effect
        assert restored.entry_lead_ms == panel._entry_lead_spin.value() == suggested_ms
        assert restored.exit_fade_ms == panel._exit_fade_spin.value() == 745
        panel.set_style(replace(restored, entry_lead_ms=300))
        assert panel._entry_lead_spin.value() == panel.subtitle_style.entry_lead_ms == 300
    finally:
        panel.close()
        panel.deleteLater()

    panel, editor, own = line_editor(Style(), LineAnimationOverride(
        entry_anim="fade", exit_anim="data_decode", exit_duration_ms=680))
    try:
        for key in ("entry", "exit"):
            combo = editor.combos[key]
            combo.setCurrentIndex(combo.findData(effect))
        saved = line_animation_override_from_dict(line_animation_override_to_dict(own()))
        assert saved.entry_anim == saved.exit_anim == effect
        assert (saved.entry_duration_ms, saved.exit_duration_ms) == (suggested_ms, 680)
    finally:
        panel.close()
        panel.deleteLater()


def test_line_override_preserves_wind_without_changing_other_lines(qapp):
    """行级可选反向风，也可以明确恢复继承全局风向。"""
    style = Style(exit_anim="wind_dissolve", wind_exit_direction="right")
    override = LineAnimationOverride(exit_anim="wind_dissolve", wind_exit_direction="left", exit_duration_ms=800)
    panel, editor, own = line_editor(style, override)
    panel.select_effect("exit")
    combo, wind = editor.combos["exit"], editor.directions["wind_exit_direction"]
    try:
        assert wind.currentData() == "left"
        assert combo.property("windDirection") == "left"
        restored = line_animation_override_from_dict(line_animation_override_to_dict(own()))
        line = TimingLine(chars=[], animation_override=restored)
        assert style_with_line_animation(style, line).wind_exit_direction == "left"
        assert style_with_line_animation(style, replace(line, animation_override=None)).wind_exit_direction == "right"
        wind.setCurrentIndex(wind.findData(None))
        assert "wind_exit_direction" not in line_animation_override_to_dict(own())
        assert combo.property("windDirection") == "right"
        for kind in VISUAL_EXIT_LABELS:
            combo.setCurrentIndex(combo.findData(kind))
            assert own().exit_anim == kind
        assert own().exit_duration_ms == 800
    finally:
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize(("effect", "prefix", "property_name"), [
    ("wind_dissolve", "wind", "windDirection"),
    ("burn_erosion", "burn", "burnDirection"),
])
def test_line_edits_and_restores_each_animation_phase(qapp, effect, prefix, property_name):
    """单行可反向进出，暂时换动画后保留方向，恢复继承时只清除所选阶段。"""
    panel, editor, own = line_editor(Style(), LineAnimationOverride(entry_anim=effect, exit_anim=effect))
    try:
        entry_field, exit_field = f"{prefix}_entry_direction", f"{prefix}_exit_direction"
        entry, leave = editor.directions[entry_field], editor.directions[exit_field]
        kinds = editor.combos["entry"]
        assert not entry.isHidden() and not leave.isHidden()
        entry.setCurrentIndex(entry.findData("left"))
        assert kinds.property(property_name) == "left"
        kinds.setCurrentIndex(kinds.findData("fade"))
        assert entry.isHidden()
        kinds.setCurrentIndex(kinds.findData(effect))
        assert not entry.isHidden() and entry.currentData() == "left"
        panel.select_effect("exit")
        leave.setCurrentIndex(leave.findData("up"))
        assert editor.combos["exit"].property(property_name) == "up"
        restored = line_animation_override_from_dict(line_animation_override_to_dict(own()))
        assert getattr(restored, entry_field) == "left" and getattr(restored, exit_field) == "up"
        leave.setCurrentIndex(leave.findData(None))
        saved = line_animation_override_to_dict(own())
        assert saved[entry_field] == "left" and exit_field not in saved
    finally:
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize("key", tuple(VISUAL_EXIT_LABELS))
def test_visual_exit_hover_animates_and_seeks(qapp, key):
    """实际菜单画布渲染同一句带注音样词，检查中间帧、静止帧和回拖。"""
    canvas = AnimationPreviewCanvas("exit", key)
    try:
        canvas.set_phase(.12)
        before = canvas.grab().toImage()
        canvas.set_phase(.53)
        mid = canvas.grab().toImage()
        canvas.set_phase(.60)
        assert canvas.grab().toImage() != mid != before
        canvas.set_phase(.53)
        assert canvas.grab().toImage() == mid
    finally:
        canvas.close()
        canvas.deleteLater()


