"""Saving every project role into the style preset library in one step."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSize  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog  # noqa: E402

from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    TITLE_SCHEME_NAME,
    Style,
    StylePreset,
    SubtitleStyleScheme,
)
from krok_helper.subtitle_render.frontend.properties import (  # noqa: E402
    preset_manager as pm,
)
from krok_helper.subtitle_render.frontend.properties import (  # noqa: E402
    property_panel as pp,
)
from krok_helper.subtitle_render.frontend.properties.property_panel import (  # noqa: E402
    PropertyPanel,
)


class _InfoBarRecorder:
    """Stand-in for InfoBar: a real one keeps animations and an auto-close
    timer on its parent, which these tests delete right away."""

    def __init__(self) -> None:
        self.success_calls: list[dict] = []
        self.warning_calls: list[dict] = []

    def success(self, **kwargs) -> None:
        self.success_calls.append(kwargs)

    def warning(self, **kwargs) -> None:
        self.warning_calls.append(kwargs)


@pytest.fixture
def info_bars(monkeypatch) -> _InfoBarRecorder:
    recorder = _InfoBarRecorder()
    monkeypatch.setattr(pm, "InfoBar", recorder)
    monkeypatch.setattr(pp, "InfoBar", recorder)
    return recorder


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    for widget in QApplication.topLevelWidgets():
        widget.close()
        widget.deleteLater()


def _scheme(color: str) -> SubtitleStyleScheme:
    return SubtitleStyleScheme(fill_color=color)


def _library() -> dict[str, StylePreset]:
    return {
        "a": StylePreset(name="主唱A", group="晴天", scheme=_scheme("#111111"), preset_id="a"),
        "b": StylePreset(name="和声", group="晴天", scheme=_scheme("#444444"), preset_id="b"),
        "c": StylePreset(name="主唱A", group="其他", scheme=_scheme("#999999"), preset_id="c"),
    }


ROLES = {
    "主唱A": _scheme("#AAAAAA"),
    "主唱B": _scheme("#BBBBBB"),
    "和声": _scheme("#444444"),
}


def test_plan_marks_new_changed_and_unchanged_roles_per_group():
    entries = pm.plan_role_preset_saves(_library(), ROLES, "晴天")

    assert [(e.role_name, e.action, e.preset_name) for e in entries] == [
        ("主唱A", "overwrite", "主唱A"),
        ("主唱B", "new", "主唱B"),
        ("和声", "same", "和声"),
    ]
    # Another group's same-named preset is not a conflict.
    fresh = pm.plan_role_preset_saves(_library(), ROLES, "新歌")
    assert {e.action for e in fresh} == {"new"}


def test_plan_rename_avoids_names_taken_in_group_and_batch():
    library = _library()
    library["d"] = StylePreset(name="主唱A (2)", group="晴天", preset_id="d")
    roles = {"主唱A": _scheme("#AAAAAA"), "主唱A (3)": _scheme("#CCCCCC")}

    entries = pm.plan_role_preset_saves(library, roles, "晴天", pm.ROLE_SAVE_RENAME)

    assert entries[0].action == "rename"
    assert entries[0].preset_name == "主唱A (4)"
    assert entries[1].action == "new"


def test_plan_skip_mode_and_n3_template_is_never_unchanged():
    library = _library()
    library["b"].source_type = "n3_template"

    entries = pm.plan_role_preset_saves(library, ROLES, "晴天", pm.ROLE_SAVE_SKIP)

    assert [e.action for e in entries] == ["skip", "new", "skip"]


def test_apply_keeps_overwritten_identity_and_appends_new_in_role_order():
    library = _library()
    entries = pm.plan_role_preset_saves(library, ROLES, "晴天")

    result = pm.apply_role_preset_saves(
        library, entries, ROLES, "晴天", {"主唱A", "主唱B", "和声"}
    )

    assert list(result.presets)[:3] == ["a", "b", "c"]
    assert result.presets["a"].scheme.fill_color == "#AAAAAA"
    new_id = result.saved_ids[1]
    assert list(result.presets)[-1] == new_id
    assert result.presets[new_id].name == "主唱B"
    assert result.presets[new_id].group == "晴天"
    assert (result.created, result.overwritten, result.skipped) == (1, 1, 1)
    # The input library is untouched.
    assert library["a"].scheme.fill_color == "#111111"


def test_apply_respects_unchecked_roles():
    library = _library()
    entries = pm.plan_role_preset_saves(library, ROLES, "晴天")

    result = pm.apply_role_preset_saves(library, entries, ROLES, "晴天", {"主唱B"})

    assert result.presets["a"].scheme.fill_color == "#111111"
    assert (result.created, result.overwritten, result.skipped) == (1, 0, 2)


def test_dialog_shows_status_disables_unchanged_and_saves(qapp):
    dialog = pm.SaveRolesToPresetsDialog(ROLES, _library(), default_group="晴天")

    assert dialog.group() == "晴天"
    assert not dialog._checks["和声"].isEnabled()
    assert dialog.selected_roles() == {"主唱A", "主唱B"}
    assert dialog._status_labels["主唱A"].text() == "将覆盖同组同名"
    assert dialog._summary.text() == "将新建 1 个，覆盖 1 个，跳过 1 个"

    dialog._mode_buttons[pm.ROLE_SAVE_RENAME].setChecked(True)
    assert dialog._status_labels["主唱A"].text() == "另存为 主唱A (2)"

    dialog.group_combo.setText("新歌")
    assert dialog._checks["和声"].isEnabled()
    assert dialog._checks["和声"].isChecked()
    assert dialog._group_hint.text() == "将新建分组“新歌”"

    dialog._set_all_checked(False)
    assert not dialog.save_button.isEnabled()
    assert dialog._summary.text() == "没有要保存的角色"
    dialog._checks["主唱B"].setChecked(True)

    dialog.accept()
    result = dialog.save_result()
    assert result is not None
    assert result.group == "新歌"
    assert [result.presets[i].name for i in result.saved_ids] == ["主唱B"]
    dialog.deleteLater()


def _panel_with_roles(height: int = 1080) -> PropertyPanel:
    panel = PropertyPanel()
    panel.set_n3_template_target_height(height)
    panel.set_roles(["初音", "镜音"])
    panel.set_style(
        Style(
            custom_style_schemes={
                TITLE_SCHEME_NAME: SubtitleStyleScheme(fill_color="#000000"),
                "初音": SubtitleStyleScheme(fill_color="#39C5BB", font_size_px=48),
                "镜音": SubtitleStyleScheme(fill_color="#FFD700", font_size_px=48),
            }
        )
    )
    return panel


def test_panel_role_schemes_exclude_title_and_use_reference_height(qapp):
    panel = _panel_with_roles(height=720)

    schemes = panel._role_preset_schemes()

    assert list(schemes) == ["初音", "镜音"]
    assert schemes["初音"].fill_color == "#39C5BB"
    assert schemes["初音"].font_size_px == 72
    panel.deleteLater()


def test_panel_saves_all_roles_in_one_library_update(qapp, monkeypatch, info_bars):
    panel = _panel_with_roles()
    panel.set_preset_group_suggestion_provider(lambda: "晴天")
    opened: list[bool] = []
    emitted: list[dict] = []
    panel.presetLibraryOpening.connect(lambda: opened.append(True))
    panel.presetSchemesChanged.connect(emitted.append)
    seen_groups: list[str] = []

    def fake_exec(dialog):
        seen_groups.append(dialog.group())
        dialog.accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(pm.SaveRolesToPresetsDialog, "exec", fake_exec)

    panel._save_all_roles_to_presets()

    assert opened == [True]
    assert seen_groups == ["晴天"]
    assert len(emitted) == 1
    saved = sorted((p.group, p.name) for p in panel.preset_schemes.values())
    assert saved == [("晴天", "初音"), ("晴天", "镜音")]
    assert [call["content"] for call in info_bars.success_calls] == [
        "已保存到“晴天”：新建 2 个"
    ]
    panel.deleteLater()


def test_panel_save_all_roles_without_roles_does_not_open_dialog(
    qapp, monkeypatch, info_bars
):
    panel = PropertyPanel()
    monkeypatch.setattr(
        pm.SaveRolesToPresetsDialog,
        "exec",
        lambda _dialog: pytest.fail("dialog must not open without roles"),
    )

    panel._save_all_roles_to_presets()

    assert panel.preset_schemes == {}
    assert [call["content"] for call in info_bars.warning_calls] == ["当前项目还没有角色。"]
    panel.deleteLater()


def test_role_bar_save_button_gains_compact_dropdown(qapp):
    panel = _panel_with_roles()
    panel.resize(320, 800)
    panel.show()
    qapp.processEvents()

    assert panel._save_scheme_button.size() == QSize(30, 30)
    assert panel._save_scheme_menu_button.isVisible()
    assert panel._save_scheme_menu_button.size() == QSize(16, 30)
    assert (
        panel._save_scheme_menu_button.geometry().left()
        == panel._save_scheme_button.geometry().right() + 1
    )
    panel.close()
    panel.deleteLater()


def test_library_dialog_saves_all_roles_and_shows_the_group(
    qapp, monkeypatch, info_bars
):
    emitted: list[dict] = []
    dialog = pm.StylePresetManagerDialog(
        presets=_library(),
        current_scheme=SubtitleStyleScheme(),
        target_label="主唱A",
        role_schemes=ROLES,
        default_role_group="晴天",
    )
    dialog.presetLibraryChanged.connect(emitted.append)
    assert dialog._save_roles_btn.isEnabled()

    def fake_exec(batch):
        batch.accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(pm.SaveRolesToPresetsDialog, "exec", fake_exec)

    dialog._on_save_all_roles()

    assert len(emitted) == 1
    assert dialog._group_filter.currentData() == "晴天"
    presets = dialog.preset_schemes()
    assert presets["a"].scheme.fill_color == "#AAAAAA"
    selected = presets[dialog._selected_name()]
    assert (selected.group, selected.name) == ("晴天", "主唱A")
    visible = [
        dialog._preset_list.item(i).data(0x0100)
        for i in range(dialog._preset_list.count())
        if not dialog._preset_list.item(i).isHidden()
    ]
    assert sorted(presets[i].name for i in visible) == sorted(["和声", "主唱A", "主唱B"])
    assert [call["content"] for call in info_bars.success_calls] == [
        "已保存到“晴天”：新建 1 个，覆盖 1 个，跳过 1 个"
    ]
    dialog.deleteLater()


def test_library_dialog_disables_save_all_without_roles(qapp):
    dialog = pm.StylePresetManagerDialog(
        presets={}, current_scheme=SubtitleStyleScheme(), target_label="全局默认"
    )

    assert not dialog._save_roles_btn.isEnabled()
    dialog.deleteLater()
