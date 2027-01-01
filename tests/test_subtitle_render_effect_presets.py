"""Effect preset library: block ownership, capture/apply, storage and dialogs."""

from __future__ import annotations

import re
from dataclasses import fields, replace
from pathlib import Path

import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import QApplication, QDialog

from krok_helper.subtitle_render.domain.models import (
    SCANLINE_GLOBAL_ROLE_KEY,
    Style,
    SubtitleStyleScheme,
)
from krok_helper.subtitle_render.domain.timing import LineAnimationOverride, TimingLine, TimingTrack
from krok_helper.subtitle_render.frontend.properties import effect_preset_dialogs as epd
from krok_helper.subtitle_render.frontend.properties import property_panel as pp
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
from krok_helper.subtitle_render.settings import effect_presets as ep
from krok_helper.subtitle_render.settings.effect_presets import (
    EFFECT_BLOCK_FIELDS,
    EFFECT_PRESET_BLOCKS,
    EffectPreset,
    InMemoryEffectPresetLibrary,
    SettingsEffectPresetLibrary,
)
from krok_helper.subtitle_render.settings.preferences import (
    PARTICLE_MODULE_STYLE_FIELDS,
    SIGNAL_MODULE_STYLE_FIELDS,
)
from krok_helper.subtitle_render.settings.store import SubtitleRenderSettingsStore
from post_filter_fixture import with_post_filter

_ROOT = Path(__file__).resolve().parents[1]
_EFFECTS_PAGE = _ROOT / "krok_helper/subtitle_render/frontend/properties/pages/effects.py"
_STYLE_FIELDS = {item.name for item in fields(Style)}
# 时间页拥有的入退场保护/段落同步字段，不属于任何特效块。
_TIMING_OWNED = {
    "entry_anim_protect_ms",
    "exit_anim_protect_ms",
    "section_gap_ms",
    "sync_entry",
    "sync_ending",
    "allow_entry_exit_animation_overlap",
    "sync_each_page",
    "auto_fill_section_time",
    "section_ending_mode",
}


class _InfoBarRecorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def __getattr__(self, level):
        def record(**kwargs):
            self.calls.append((level, kwargs))

        return record


@pytest.fixture
def info_bars(monkeypatch) -> _InfoBarRecorder:
    recorder = _InfoBarRecorder()
    monkeypatch.setattr(pp, "InfoBar", recorder)
    monkeypatch.setattr(epd, "InfoBar", recorder)
    return recorder


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    for widget in QApplication.topLevelWidgets():
        widget.close()
        widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


# ---------------------------------------------------------------------------
# ownership


def test_every_block_field_is_a_style_field_owned_by_exactly_one_block():
    owned = [name for names in EFFECT_BLOCK_FIELDS.values() for name in names]
    assert len(owned) == len(set(owned))
    assert set(owned) <= _STYLE_FIELDS
    assert tuple(EFFECT_BLOCK_FIELDS) == EFFECT_PRESET_BLOCKS
    assert set(ep.EFFECT_BLOCK_SWITCH) == set(EFFECT_PRESET_BLOCKS)
    for name, (mode, _value) in ep.EFFECT_ROLE_FIELDS.items():
        assert ep.effect_block_of(name) == ep.effect_block_of(mode)


def test_every_style_field_the_effects_page_edits_belongs_to_a_block():
    source = _EFFECTS_PAGE.read_text(encoding="utf-8")
    referenced = {
        name
        for name in re.findall(r"\b([a-z][a-z0-9_]*)\b", source)
        if name in _STYLE_FIELDS
    }
    owned = {name for names in EFFECT_BLOCK_FIELDS.values() for name in names}
    # 特效页也会读取字号、横竖排等外部字段做回显，排除非特效前缀的字段。
    effect_like = {
        name
        for name in referenced
        if name.startswith((
            "entry_", "exit_", "wind_", "burn_", "karaoke_", "reverse_karaoke",
            "zoom_pulse", "stroke_flash", "sing_fx", "fx_", "section_head",
            "section_tail", "section_edge", "anim_fx", "scanline_", "wipe_feather",
            "post_filter", "line_band", "lit_", "volume_", "signals_",
        ))
    }
    assert effect_like - _TIMING_OWNED - owned == set()
    assert SIGNAL_MODULE_STYLE_FIELDS <= set(EFFECT_BLOCK_FIELDS["lit"]) | set(EFFECT_BLOCK_FIELDS["volume"])
    assert PARTICLE_MODULE_STYLE_FIELDS <= owned
    assert set(pp._LINE_BAND_FIELDS) & _STYLE_FIELDS <= set(EFFECT_BLOCK_FIELDS["line_band"])


# ---------------------------------------------------------------------------
# rows and library operations


def _preset(name="P", group="", preset_id="p1", **blocks) -> EffectPreset:
    return EffectPreset(name=name, group=group, blocks=blocks or {"lit": {"lit_enabled": True}}, preset_id=preset_id)


def test_rows_round_trip_keeps_unknown_keys_and_blocks():
    rows = [
        {
            "id": "a",
            "name": " 夏日 ",
            "group": "G",
            "blocks": {"lit": {"lit_enabled": True, "lit_future": 3}, "hologram": {"x": 1}},
            "rating": 5,
        },
        {"id": "a", "name": "dup", "blocks": {"lit": {}}},
        {"id": "", "name": "bad", "blocks": {"lit": {}}},
        {"id": "b", "name": "no blocks", "blocks": {}},
        "garbage",
    ]
    presets = ep.effect_presets_from_rows(rows)
    assert [preset.preset_id for preset in presets] == ["a"]
    preset = presets[0]
    assert preset.name == "夏日" and preset.group == "G"
    assert preset.known_blocks() == ["lit"]
    written = ep.effect_presets_to_rows(presets)
    assert written[0]["rating"] == 5
    assert written[0]["blocks"]["hologram"] == {"x": 1}
    assert written[0]["blocks"]["lit"]["lit_future"] == 3


def test_library_operations_merge_onto_latest_rows():
    rows = ep.effect_presets_to_rows([_preset("A", preset_id="a"), _preset("B", preset_id="b")])
    replaced = ep.upsert_effect_preset_rows(rows, _preset("A2", preset_id="a"))
    assert [row["name"] for row in replaced] == ["A2", "B"]
    appended = ep.upsert_effect_preset_rows(replaced, _preset("C", preset_id="c"))
    assert [row["id"] for row in appended] == ["a", "b", "c"]
    # 另一个实例新增的 d 不在本实例的顺序里：排在末尾而不是丢失。
    with_other = ep.upsert_effect_preset_rows(appended, _preset("D", preset_id="d"))
    reordered = ep.reorder_effect_preset_rows(with_other, ["c", "a", "b", "gone"])
    assert [row["id"] for row in reordered] == ["c", "a", "b", "d"]
    assert [row["id"] for row in ep.delete_effect_preset_rows(reordered, ["a", "x"])] == ["c", "b", "d"]


def test_settings_library_commits_through_the_settings_namespace():
    class Provider:
        def __init__(self):
            self.data = {"style_presets": [{"keep": True}]}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    provider = Provider()
    library = SettingsEffectPresetLibrary(SubtitleRenderSettingsStore(provider), None)
    assert library.load() == []
    # 另一个实例在磁盘上加了一条：本实例的写入在最新行上合并。
    provider.data[ep.EFFECT_PRESETS_SETTINGS_KEY] = ep.effect_presets_to_rows([_preset("Other", preset_id="o")])
    result = library.update(lambda rows: ep.upsert_effect_preset_rows(rows, _preset("Mine", preset_id="m")))
    assert [preset.name for preset in result] == ["Other", "Mine"]
    assert provider.data["style_presets"] == [{"keep": True}]
    assert [row["id"] for row in provider.data[ep.EFFECT_PRESETS_SETTINGS_KEY]] == ["o", "m"]


# ---------------------------------------------------------------------------
# capture / apply


def test_apply_changes_only_selected_blocks_and_turns_saved_off_blocks_off():
    source = with_post_filter(
        Style(),
        scanline_enabled=True,
        scanline_width_px=30,
        post_filter_enabled=False,
        post_filter_kind="wave",
        lit_enabled=True,
        lit_number=7,
    )
    blocks = ep.capture_effect_blocks(source, ["scanline", "post_filter", "lit"])
    assert list(blocks) == ["scanline", "post_filter", "lit"]
    preset = EffectPreset("P", blocks=blocks, preset_id="p")
    target = replace(Style(), post_filter_enabled=True, lit_enabled=False, lit_number=2)

    changes = ep.apply_effect_blocks(target, preset, ["scanline", "post_filter"], [])
    assert changes["scanline_enabled"] is True
    assert changes["scanline_width_px"] == 30
    assert changes["post_filter_enabled"] is False
    assert changes["post_filters"][0].kind == "wave"
    assert not {name for name in changes if name.startswith("lit_")}
    assert ep.apply_effect_blocks(replace(target, **changes), preset, ["scanline", "post_filter"], []) == {}
    # 预设里没有的块即使被勾选也不会动。
    assert ep.apply_effect_blocks(target, preset, ["volume"], []) == {}


def test_animation_preset_remembers_section_durations_and_restores_legacy_inheritance():
    source = Style(section_edge_anim_enabled=True, section_head_anim="stardust",
                   section_head_duration_ms=1200, section_tail_duration_ms=0)
    preset = _preset(**ep.capture_effect_blocks(source, ["animation"]))
    restored, = ep.effect_presets_from_rows(ep.effect_presets_to_rows([preset]))
    changes = ep.apply_effect_blocks(Style(), restored, ["animation"], [])
    assert changes["section_head_duration_ms"] == 1200
    assert changes["section_tail_duration_ms"] == 0
    legacy = _preset(animation={"section_head_anim": "stardust", "section_tail_anim": "fade"})
    assert ep.apply_effect_blocks(source, legacy, ["animation"], []) == {
        "section_head_duration_ms": None, "section_tail_duration_ms": None,
    }


def test_effect_preset_keeps_all_filter_types_in_custom_order():
    from krok_helper.subtitle_render.domain.timing import POST_FILTER_LABELS, PostFilterEntry

    kinds = ["line_boil", *(key for key in reversed(POST_FILTER_LABELS) if key != "line_boil")]
    chain = tuple(PostFilterEntry(key, enabled=i != 5, param_pct=10 + i) for i, key in enumerate(kinds))
    chain = tuple(replace(entry, gradient_colors=("#080010", "#677889", "#FEFFEE"))
                  if entry.kind == "gradient_map" else entry for entry in chain)
    source = Style(post_filter_enabled=True, post_filters=chain)
    preset = EffectPreset("P", blocks=ep.capture_effect_blocks(source, ["post_filter"]), preset_id="p")
    restored, = ep.effect_presets_from_rows(ep.effect_presets_to_rows([preset]))
    changes = ep.apply_effect_blocks(Style(), restored, ["post_filter"], [])
    assert changes["post_filters"] == chain


def test_missing_role_references_fall_back_to_global_default():
    source = replace(
        Style(),
        lit_appearance_mode="role",
        lit_role_name="主唱",
        scanline_mode="role",
        scanline_role_name="合唱",
        fx_particle_color_mode="color",
        fx_particle_role_name="不生效",
    )
    preset = EffectPreset(
        "P", blocks=ep.capture_effect_blocks(source, ["lit", "scanline", "particles"]), preset_id="p"
    )
    blocks = ["lit", "scanline", "particles"]
    assert ep.missing_preset_roles(preset, blocks, ["合唱"]) == ["主唱"]
    changes = ep.apply_effect_blocks(Style(), preset, blocks, ["合唱"])
    assert changes["lit_role_name"] == SCANLINE_GLOBAL_ROLE_KEY
    assert changes["scanline_role_name"] == "合唱"
    assert ep.missing_preset_roles(preset, ["particles"], []) == []


def test_default_checked_blocks_follow_project_use():
    style = replace(Style(), scanline_enabled=True, sing_fx="sparkle")
    used = [block for block in EFFECT_PRESET_BLOCKS if ep.style_block_enabled(style, block)]
    assert used == ["animation", "scanline", "particles"]


def test_overwriting_preset_keeps_images_used_by_existing_projects(tmp_path):
    image = tmp_path / "glow.png"
    image.write_bytes(b"png")
    assets = tmp_path / "assets"
    style = replace(
        Style(),
        lit_image_path=str(image),
        scanline_image_path=str(tmp_path / "missing.png"),
        line_band_image="preset:staff",
    )
    blocks = ep.capture_effect_blocks(style, ["lit", "scanline", "line_band"])
    localized = ep.localize_effect_images(blocks, assets, "p1")
    copied = Path(localized["lit"]["lit_image_path"])
    assert copied.parent == assets / "p1" and copied.read_bytes() == b"png"
    assert localized["scanline"]["scanline_image_path"] == str(tmp_path / "missing.png")
    assert localized["line_band"]["line_band_image"] == "preset:staff"
    assert blocks["lit"]["lit_image_path"] == str(image)

    preset = EffectPreset("P", blocks=localized, preset_id="p1")
    assert ep.missing_preset_images(preset, ["lit", "scanline", "line_band"]) == [
        str(tmp_path / "missing.png")
    ]
    # 覆盖保存刚应用过的预设：源图就在预设目录里，必须原样保留。
    again = ep.localize_effect_images(localized, assets, "p1")
    assert again["lit"]["lit_image_path"] == str(copied) and copied.is_file()
    # 同名换图或清空预设的图片时，已套用的工程仍应读到原来的内容。
    image.write_bytes(b"new")
    updated = ep.localize_effect_images(blocks, assets, "p1")
    new_image = Path(updated["lit"]["lit_image_path"])
    cleared = ep.localize_effect_images(ep.capture_effect_blocks(Style(), ["lit"]), assets, "p1")
    assert cleared["lit"]["lit_image_path"] == ""
    assert copied.read_bytes() == b"png"
    assert new_image.read_bytes() == b"new"

# ---------------------------------------------------------------------------
# dialogs and panel


def test_effects_page_has_preset_bar(qapp):
    panel = PropertyPanel()
    try:
        assert panel._effect_preset_save_btn.toolTip()
        assert panel._effect_preset_library_btn.toolTip()
        assert panel._effect_preset_save_btn.parent().objectName() == "SubtitleEffectPresetNavigation"
    finally:
        panel.deleteLater()


def test_save_dialog_defaults_overwrite_hint_and_validation(qapp):
    style = replace(Style(), volume_enabled=True)
    existing = _preset("夏日", group="G", preset_id="old")
    dialog = epd.SaveEffectPresetDialog(style, [existing])
    try:
        assert dialog.selected_blocks() == ["animation", "volume"]
        assert not dialog.ok_button.isEnabled()
        dialog.name_edit.setText("夏日")
        assert dialog.ok_button.isEnabled()
        assert dialog.overwrite_target() is None
        dialog.group_combo.setText("G")
        assert dialog.overwrite_target() is existing
        assert not dialog._overwrite_label.isHidden()
        for check in dialog._checklist.checks.values():
            check.setChecked(False)
        assert not dialog.ok_button.isEnabled()
        # 未启用的块写明「应用时会关闭」。
        assert dialog._checklist._note_labels["lit"].text()
        assert not dialog._checklist._note_labels["volume"].text()
    finally:
        dialog.deleteLater()


def test_apply_dialog_lists_missing_roles_images_and_line_overrides(qapp):
    preset = EffectPreset(
        "P",
        blocks={"animation": {"entry_anim": "fade"}, "lit": {"lit_enabled": True}},
        preset_id="p",
    )
    dialog = epd.ApplyEffectPresetDialog(
        preset,
        missing_roles=lambda blocks: ["主唱"] if "lit" in blocks else [],
        missing_images=lambda blocks: ["C:/x/glow.png"] if "lit" in blocks else [],
        override_counts={"animation": 3, "lit": 0},
    )
    try:
        assert dialog.selected_blocks() == ["animation", "lit"]
        notes = dialog.notes()
        assert any("主唱" in note for note in notes)
        assert any("glow.png" in note for note in notes)
        assert any("3" in note for note in notes)
        dialog._checklist.checks["lit"].setChecked(False)
        assert len(dialog.notes()) == 1
        dialog._checklist.checks["animation"].setChecked(False)
        assert not dialog.ok_button.isEnabled()
    finally:
        dialog.deleteLater()


class _FakeDialog:
    """Stands in for a modal dialog: ``exec`` accepts with preset answers."""

    def __init__(self, accept=True, **answers):
        self._accept = accept
        self._answers = answers

    def __call__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs
        return self

    def exec(self):
        return QDialog.DialogCode.Accepted if self._accept else QDialog.DialogCode.Rejected

    def deleteLater(self):
        pass

    def __getattr__(self, name):
        value = self._answers[name]
        return lambda: value


def test_panel_saves_then_applies_a_preset_as_one_style_change(qapp, info_bars, monkeypatch, tmp_path):
    panel = PropertyPanel()
    try:
        image = tmp_path / "lamp.png"
        image.write_bytes(b"png")
        panel.set_style(
            replace(
                Style(),
                lit_enabled=True,
                lit_number=6,
                lit_style="image",
                lit_image_path=str(image),
                custom_style_schemes={"主唱": SubtitleStyleScheme()},
            )
        )
        library = InMemoryEffectPresetLibrary(asset_root=tmp_path / "assets")
        panel.set_effect_preset_library(library)
        save = _FakeDialog(name="灯", group="", selected_blocks=["lit"], overwrite_target=None)
        monkeypatch.setattr(epd, "SaveEffectPresetDialog", save)
        preset_id = panel._save_effect_preset()
        [saved] = library.load()
        assert saved.preset_id == preset_id and saved.known_blocks() == ["lit"]
        assert Path(saved.blocks["lit"]["lit_image_path"]).parent == tmp_path / "assets" / preset_id
        assert info_bars.calls[-1][0] == "success"

        panel.set_style(replace(panel._style, lit_enabled=False, lit_number=2))
        emitted: list[Style] = []
        panel.styleChanged.connect(emitted.append)
        apply = _FakeDialog(selected_blocks=["lit"])
        monkeypatch.setattr(epd, "ApplyEffectPresetDialog", apply)
        panel.set_effect_override_counter(lambda: {"lit": 4})
        assert panel._apply_effect_preset(saved)
        assert apply.kwargs["override_counts"] == {"lit": 4}
        assert len(emitted) == 1
        assert panel._style.lit_enabled is True and panel._style.lit_number == 6
        # 再应用一次没有变化：不提交样式、只提示。
        assert not panel._apply_effect_preset(saved)
        assert len(emitted) == 1
        assert info_bars.calls[-1][0] == "info"
    finally:
        panel.deleteLater()


def test_role_preset_updates_only_selected_blocks_and_rebinds_its_own_colour(qapp, info_bars, monkeypatch):
    """未勾选的分块保留目标角色的设置，明确关闭和零值仍随预设生效。"""
    from krok_helper.subtitle_render.domain.role_effects import RoleEffects
    from krok_helper.subtitle_render.domain.timing import ParticleSettings

    particle = ParticleSettings(fx_particle_color_mode="role", fx_particle_role_name="甲")
    source = RoleEffects(sing="lift", exit="none", wave_pct=0, particle="heart", particle_settings=particle)
    target = RoleEffects(entry="drop", sing="bounce", exit="float", wave_pct=75)
    panel = PropertyPanel()
    try:
        panel.set_style(Style(custom_style_schemes={
            "甲": SubtitleStyleScheme(font_size_px=48, role_effects=source),
            "乙": SubtitleStyleScheme(font_size_px=70, role_effects=target),
        }))
        panel.set_roles(["甲", "乙"])
        panel.set_current_scheme_key("custom:甲")
        global_library, roles = InMemoryEffectPresetLibrary(), InMemoryEffectPresetLibrary()
        panel.set_effect_preset_library(global_library, role_library=roles)
        panel._effect_board.set_scope("role")
        save = _FakeDialog(name="应援", group="", selected_blocks=["exit", "wipe", "particle"], overwrite_target=None)
        monkeypatch.setattr(epd, "SaveEffectPresetDialog", save)
        panel._save_effect_preset()
        assert not global_library.load()
        preset, = roles.load()
        assert "sing" not in preset.blocks["role"]

        combo = panel._effect_board.roles.role
        combo.setCurrentIndex(combo.findData("乙"))
        before = panel.subtitle_style
        schemes = before.custom_style_schemes
        emitted = []
        panel.styleChanged.connect(emitted.append)
        assert panel._apply_effect_preset(preset)
        expected = replace(
            target, exit="none", wave_pct=0, particle="heart",
            particle_settings=replace(particle, fx_particle_role_name="乙"),
        )
        assert emitted == [replace(before, custom_style_schemes={
            **schemes, "乙": replace(schemes["乙"], role_effects=expected),
        })]
    finally:
        panel.deleteLater()


def test_preset_updates_effect_controls_before_editing_back_to_previous_values(
    qapp, info_bars, monkeypatch
):
    panel = PropertyPanel()
    try:
        original = Style(entry_anim="fade", karaoke_anim="none", scanline_width_px=16)
        panel.set_style(original)
        # 主窗口把提交的样式原样回传，等值时不会再次回填控件。
        emitted: list[Style] = []
        panel.styleChanged.connect(emitted.append)
        panel.styleChanged.connect(panel.set_style)
        source = replace(
            original,
            entry_anim="char_fade",
            entry_lead_ms=700,
            karaoke_anim="utopia",
            karaoke_stroke_flash=True,
            stroke_flash_strength_pct=75,
            scanline_enabled=True,
            scanline_mode="brighten",
            scanline_width_px=42,
        )
        blocks = ["animation", "scanline"]
        preset = _preset(**ep.capture_effect_blocks(source, blocks))
        monkeypatch.setattr(epd, "ApplyEffectPresetDialog", _FakeDialog(selected_blocks=blocks))
        assert panel._apply_effect_preset(preset)
        assert len(emitted) == 1
        assert emitted[0].entry_anim == "char_fade"
        assert panel._entry_anim_combo.currentData() == "char_fade"
        assert panel._entry_lead_spin.value() == 700
        assert panel._karaoke_anim_combo.currentData() == "utopia"
        assert panel._stroke_flash_check.isChecked()
        assert panel._stroke_flash_strength.isEnabled()
        assert panel._stroke_flash_strength.value() == 75
        assert panel._scanline_mode_combo.currentData() == "brighten"
        assert panel._scanline_width_spin.value() == 42

        panel._entry_anim_combo.setCurrentIndex(panel._entry_anim_combo.findData("fade"))
        panel._karaoke_anim_combo.setCurrentIndex(panel._karaoke_anim_combo.findData("none"))
        panel._stroke_flash_check.click()
        panel._scanline_width_spin.setValue(16)
        assert len(emitted) == 5
        assert emitted[-1].entry_anim == original.entry_anim
        assert emitted[-1].karaoke_anim == original.karaoke_anim
        assert not emitted[-1].karaoke_stroke_flash
        assert emitted[-1].scanline_width_px == original.scanline_width_px
    finally:
        panel.deleteLater()


def test_library_dialog_rename_group_reorder_delete(qapp, info_bars, monkeypatch):
    library = InMemoryEffectPresetLibrary(
        ep.effect_presets_to_rows(
            [_preset("A", preset_id="a"), _preset("B", preset_id="b"), _preset("C", group="G", preset_id="c")]
        )
    )
    applied: list[str] = []
    dialog = epd.EffectPresetLibraryDialog(
        library,
        apply_preset=lambda preset: applied.append(preset.preset_id) or True,
        save_current=lambda _owner: None,
    )
    try:
        assert dialog.selected_ids() == ["a"]
        dialog._on_apply()
        assert applied == ["a"]

        monkeypatch.setattr(epd, "fluent_get_text", lambda *a, **k: ("B", True))
        dialog._on_rename()
        assert info_bars.calls[-1][0] == "warning"
        monkeypatch.setattr(epd, "fluent_get_text", lambda *a, **k: ("A2", True))
        dialog._on_rename()
        assert [preset.name for preset in library.load()] == ["A2", "B", "C"]

        monkeypatch.setattr(epd, "fluent_get_editable_choice", lambda *a, **k: ("G", True))
        dialog._on_set_group()
        assert library.load()[0].group == "G"

        dialog._list.model().moveRow(dialog._list.model().index(0, 0).parent(), 2, dialog._list.model().index(0, 0).parent(), 0)
        assert [preset.preset_id for preset in library.load()] == ["c", "a", "b"]

        dialog._list.clearSelection()
        for row in range(dialog._list.count()):
            item = dialog._list.item(row)
            item.setSelected(item.data(Qt.ItemDataRole.UserRole) in {"a", "b"})
        monkeypatch.setattr(epd, "fluent_question", lambda *a, **k: True)
        dialog._on_delete()
        assert [preset.preset_id for preset in library.load()] == ["c"]

        dialog._group_filter.setCurrentIndex(dialog._group_filter.findData("G"))
        dialog._filter_edit.setText("zzz")
        assert not dialog._empty_label.isHidden()
    finally:
        dialog.deleteLater()


def test_main_window_counts_line_overrides_across_tracks():
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow

    class Host:
        _effect_override_counts = SubtitleRenderWindow._effect_override_counts

    host = Host()
    host._timing_track = TimingTrack(
        lines=[
            TimingLine(animation_override=LineAnimationOverride()),
            TimingLine(animation_override=LineAnimationOverride(sing_fx="none", scanline_enabled=False)),
            TimingLine(volume_duration_override_ms=500),
            TimingLine(),
        ]
    )

    class Extra:
        track = TimingTrack(lines=[TimingLine(lit_head_override=False)])

    host._extra_sources = [Extra()]
    # 逐行动画总会写明入场与退场；唱字几项沿用全局时不计入。
    assert host._effect_override_counts() == {
        "animation": 2, "entry": 2, "exit": 2, "sing": 1, "karaoke_anim": 0, "sing_fx": 1, "flash": 0, "scanline": 1,
        "post_filter": 0, "volume": 1, "lit": 1,
    }


def test_above_text_option_follows_the_particle_preset_only():
    style = Style(sing_fx="note", fx_particle_above_text=True)
    preset = _preset(**ep.capture_effect_blocks(style, ["animation", "particles"]))
    assert ep.apply_effect_blocks(Style(), preset, ["particles"], ())["fx_particle_above_text"] is True
    assert "fx_particle_above_text" not in ep.apply_effect_blocks(Style(), preset, ["animation"], ())


def test_pudding_singing_preset_preserves_strength_and_speed():
    style = Style(karaoke_anim="pudding_sing", pudding_strength_pct=275, pudding_speed_pct=70)
    blocks = ep.capture_effect_blocks(style, ["animation"])
    assert blocks["animation"]["pudding_strength_pct"] == 275
    assert blocks["animation"]["pudding_speed_pct"] == 70
    changes = ep.apply_effect_blocks(Style(), _preset(animation=blocks["animation"]), ["animation"], ())
    assert changes["karaoke_anim"] == "pudding_sing"
    assert changes["pudding_strength_pct"] == 275 and changes["pudding_speed_pct"] == 70


def test_wipe_feather_is_saved_with_the_singing_animation_and_old_presets_keep_it():
    """羽化属于唱字动画：只开羽化时默认保存；旧预设把它存在扫字线块里，照常套用。"""
    style = Style(wipe_feather_px=24)
    blocks = [block for block in EFFECT_PRESET_BLOCKS if ep.style_block_enabled(style, block)]
    captured = ep.capture_effect_blocks(style, blocks)
    preset = _preset(**captured)
    assert ep.apply_effect_blocks(Style(), preset, blocks, ()) == {"wipe_feather_px": 24}

    old = _preset(animation={"entry_anim": "fade"}, scanline={"scanline_enabled": True, "wipe_feather_px": 18})
    assert ep.apply_effect_blocks(Style(), old, ["scanline"], ())["wipe_feather_px"] == 18
    # 新预设的扫字线块不再带羽化，套用时不会清掉工程里的值。
    new = _preset(scanline=ep.capture_effect_blocks(Style(scanline_enabled=True), ["scanline"])["scanline"])
    assert "wipe_feather_px" not in ep.apply_effect_blocks(style, new, ["scanline"], ())
