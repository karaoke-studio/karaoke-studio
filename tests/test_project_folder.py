"""作品文件夹：目录解析优先级、持久化与各步输出卡的共存规则。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from krok_helper.project_folder import (
    ProjectFolderState,
    current_project_folder,
    install_project_folder,
    sanitize_folder_name,
)
from krok_helper.settings import AppSettings, _settings_from_payload


def _state(tmp_path: Path) -> tuple[ProjectFolderState, SimpleNamespace, list[int]]:
    settings = SimpleNamespace(project_folder={"root": str(tmp_path / "root")})
    saves: list[int] = []
    return ProjectFolderState(settings, lambda: saves.append(1)), settings, saves


def test_without_project_folder_everything_falls_back_to_existing_logic(tmp_path):
    state, _settings, _saves = _state(tmp_path)

    assert state.active_dir() is None
    assert state.dialog_start_dir(None, "D:/old") == "D:/old"
    assert state.dialog_start_dir() == ""
    assert state.output_dir("download", tmp_path / "Downloads") == tmp_path / "Downloads"
    assert state.output_dir("separation", "") is None
    assert not state.controls_output("download")


def test_create_sanitizes_name_avoids_collisions_and_persists(tmp_path):
    state, settings, saves = _state(tmp_path)
    changes: list[int] = []
    state.changed.connect(lambda: changes.append(1))

    first = state.create('A/B: "Live" ver.')
    assert first == tmp_path / "root" / "A／B： ＂Live＂ ver"
    assert first.is_dir()
    second = state.create('A/B: "Live" ver.')
    assert second.name == "A／B： ＂Live＂ ver (2)"

    assert state.active_dir() == second
    assert "active" not in settings.project_folder
    assert settings.project_folder["recent"][:2] == [str(second), str(first)]
    assert saves and changes


def test_create_at_explicit_location_remembers_it_as_new_root(tmp_path):
    state, settings, _saves = _state(tmp_path)

    created = state.create("Song", root=tmp_path / "elsewhere")

    assert created == tmp_path / "elsewhere" / "Song"
    assert state.root_dir() == tmp_path / "elsewhere"
    assert settings.project_folder["root"] == str(tmp_path / "elsewhere")


@pytest.mark.parametrize("name", ["", "   ", "...", " . . "])
def test_create_rejects_names_that_clean_to_nothing(tmp_path, name):
    state, _settings, _saves = _state(tmp_path)
    assert sanitize_folder_name(name) == ""
    with pytest.raises(ValueError):
        state.create(name)


def test_sanitize_folder_name_handles_reserved_and_long_names():
    assert sanitize_folder_name("con") == "con_"
    assert len(sanitize_folder_name("あ" * 200)) == 80
    assert sanitize_folder_name("  a   b  ") == "a b"
    assert sanitize_folder_name("a\tb") == "a b"
    assert sanitize_folder_name("x?*|<>") == "x？＊｜＜＞"


def test_dialog_start_dir_prefers_the_field_own_file_then_project_folder(tmp_path):
    state, _settings, _saves = _state(tmp_path)
    folder = state.create("Song")
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    media = media_dir / "clip.mp4"
    media.write_bytes(b"")

    assert state.dialog_start_dir(media, "D:/old") == str(media_dir)
    assert state.dialog_start_dir(media_dir) == str(media_dir)
    assert state.dialog_start_dir(None, "D:/old") == str(folder)
    assert state.dialog_start_path("a.sug") == str(folder / "a.sug")


def test_output_dir_priority_manual_then_folder_then_fallback(tmp_path):
    state, settings, _saves = _state(tmp_path)
    folder = state.create("Song")
    manual = tmp_path / "manual"

    assert state.output_dir("download", "D:/Downloads") == folder
    assert state.controls_output("download")

    state.remember_manual_output("download", manual)
    assert state.output_dir("download", "D:/Downloads") == manual
    assert state.output_dir("hires", "D:/video") == folder
    assert "manual" not in str(settings.project_folder)

    state.set_unify_output(False)
    assert state.output_dir("hires", "D:/video") == Path("D:/video")
    assert state.output_dir("download", "D:/Downloads") == manual


def test_switching_or_closing_clears_manual_choices(tmp_path):
    state, _settings, _saves = _state(tmp_path)
    state.create("One")
    state.remember_manual_output("download", tmp_path / "manual")
    other = state.create("Two")

    assert state.manual_output("download") is None
    assert state.output_dir("download", "D:/x") == other

    state.remember_manual_output("download", tmp_path / "manual")
    state.clear()
    assert state.manual_output("download") is None
    assert state.output_dir("download", "D:/x") == Path("D:/x")


def test_manual_choice_is_ignored_without_project_folder(tmp_path):
    state, _settings, _saves = _state(tmp_path)
    state.remember_manual_output("download", tmp_path)
    assert state.manual_output("download") is None


def test_deleted_project_folder_falls_back_silently(tmp_path):
    state, _settings, _saves = _state(tmp_path)
    folder = state.create("Gone")
    folder.rmdir()

    assert state.active_dir() is None
    assert state.dialog_start_dir(None, "D:/old") == "D:/old"
    assert folder not in state.recent_dirs()


def test_settings_round_trip_keeps_namespace():
    payload = {"project_folder": {"root": "D:/songs", "active": "D:/songs/a", "unify_output": False}}
    assert _settings_from_payload(payload).project_folder == payload["project_folder"]
    assert _settings_from_payload({"project_folder": "broken"}).project_folder == {}
    assert AppSettings().project_folder == {}


def test_install_shares_one_instance_and_starts_without_project_folder(tmp_path):
    folder = tmp_path / "song"
    folder.mkdir()
    root = tmp_path / "songs"
    settings = SimpleNamespace(project_folder={
        "root": str(root),
        "active": str(folder),  # 旧版本存下的当前作品文件夹
        "recent": [str(folder)],
        "unify_output": False,
    })

    installed = install_project_folder(settings, None)

    assert current_project_folder() is installed
    assert installed.active_dir() is None
    assert installed.root_dir() == root
    assert installed.recent_dirs() == [folder]
    assert not installed.unify_output()


def test_project_folder_is_not_restored_after_restart(tmp_path):
    state, settings, _saves = _state(tmp_path)
    folder = state.create("Song")
    state.set_root_dir(tmp_path / "elsewhere")

    restarted = ProjectFolderState(settings, None)

    assert restarted.active_dir() is None
    assert restarted.root_dir() == tmp_path / "elsewhere"
    assert restarted.recent_dirs() == [folder]


def test_output_card_keeps_own_setting_while_project_folder_shows(tmp_path, monkeypatch):
    from krok_helper.audio_processing.separation import widgets

    install_project_folder(SimpleNamespace(project_folder={"root": str(tmp_path)}), None)
    card = widgets.OutputSettingsCard(output_key="separation")
    emitted: list[str] = []
    card.outputDirChanged.connect(emitted.append)
    own = str(tmp_path / "own")
    card.set_output_dir(own, emit=False)
    assert card.effective_output_dir() == own

    folder = current_project_folder().create("Song")
    assert card.output_dir() == own
    assert card.effective_output_dir() == str(folder)
    assert card._dir_edit.text() == str(folder)
    assert card._folder_hint.isVisibleTo(card)

    picked = tmp_path / "picked"
    picked.mkdir()
    monkeypatch.setattr(
        "krok_helper.project_folder_ui.QFileDialog.getExistingDirectory",
        lambda *_args, **_kwargs: str(picked),
    )
    card._browse()
    assert card.output_dir() == own
    assert card.effective_output_dir() == str(picked)
    assert emitted == []

    current_project_folder().clear()
    assert card.effective_output_dir() == own
    assert card._dir_edit.text() == own
    assert not card._folder_hint.isVisibleTo(card)

    card._browse()
    assert card.output_dir() == str(picked)
    assert emitted == [str(picked)]
    card.deleteLater()


def test_new_subtitle_project_saves_into_project_folder(tmp_path):
    from krok_helper.subtitle_render.frontend.project.project_commands import ProjectCommandController

    controller = ProjectCommandController(project_filter="*.yurika", project_suffix=".yurika")
    media = tmp_path / "media" / "song.sug"
    media.parent.mkdir()
    media.write_text("", encoding="utf-8")
    folder = tmp_path / "folder"
    folder.mkdir()
    seen: list[str] = []

    def choose(_parent, _title, start, _filter):
        seen.append(start)
        return "", ""

    controller.choose_save_path(
        None, current_project_path=None, subtitle_path=media, video_path=None,
        project_folder=folder, choose_file=choose,
    )
    controller.choose_save_path(
        None, current_project_path=None, subtitle_path=media, video_path=None,
        choose_file=choose,
    )
    saved = tmp_path / "saved" / "old.yurika"
    saved.parent.mkdir()
    controller.choose_save_path(
        None, current_project_path=saved, subtitle_path=media, video_path=None,
        project_folder=folder, choose_file=choose,
    )

    suffix = controller.project_suffix
    assert seen == [
        str(folder / f"song{suffix}"),
        str(media.parent / f"song{suffix}"),
        str(saved),
    ]


def test_lyrics_timing_provider_follows_folder_and_unify_switch(tmp_path):
    from krok_helper.project_folder import lyrics_timing_dir_provider

    install_project_folder(SimpleNamespace(project_folder={"root": str(tmp_path)}), None)
    folder = current_project_folder()
    assert lyrics_timing_dir_provider("open") is None
    assert lyrics_timing_dir_provider("export") is None

    created = folder.create("Song")
    switched: list[int] = []
    folder.folder_switched.connect(lambda: switched.append(1))
    assert lyrics_timing_dir_provider("open") == str(created)
    assert lyrics_timing_dir_provider("save") == str(created)
    assert lyrics_timing_dir_provider("export") == str(created)

    folder.remember_manual_output("download", tmp_path)
    assert switched == []

    folder.set_unify_output(False)
    assert lyrics_timing_dir_provider("open") == str(created)
    assert lyrics_timing_dir_provider("export") is None
    assert switched == [1]


def test_create_dialog_pauses_idle_work_but_allows_requested_handoffs(qapp, tmp_path):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QWidget

    from krok_helper.project_folder_ui import ProjectFolderCreateDialog
    from krok_helper.workflow_loading import WorkflowLoader

    folder, _, _ = _state(tmp_path)
    host = QWidget()
    host.module_pages = {"ready": QWidget(host)}
    host.workflow_stepper = SimpleNamespace(isStepVisible=lambda key: True)
    host._can_prewarm = lambda key, idle: True
    host._indicate_loading = lambda key: None
    calls = []

    def build():
        calls.append("prewarm")
        yield

    loader = WorkflowLoader(host, {"audio": build})
    dialog = ProjectFolderCreateDialog(folder, parent=host)

    def interact():
        loader._tick()
        loader.request("ready", lambda: calls.append("handoff"))
        loader._tick()
        QTest.keyClicks(dialog.name_edit, "Song")
        dialog.create_button.click()

    try:
        QTimer.singleShot(0, interact)
        QTimer.singleShot(3000, dialog.reject)
        dialog.exec()
        assert calls == ["handoff"]
        assert dialog.created_path == tmp_path / "root" / "Song"
        assert dialog.created_path.is_dir()
        loader._tick()
        assert calls == ["handoff", "prewarm"]
    finally:
        loader.stop()
        host.deleteLater()


def test_create_dialog_is_parented_to_the_window_not_the_panel(tmp_path, monkeypatch):
    """面板的透明样式曾层叠到新建弹窗上，屏幕上显示为黑底黑字。"""
    from PyQt6.QtWidgets import QApplication, QWidget

    import krok_helper.project_folder_ui as ui

    _app = QApplication.instance() or QApplication([])
    install_project_folder(SimpleNamespace(project_folder={"root": str(tmp_path)}), None)
    window = QWidget()
    panel = ui.ProjectFolderPanel(parent=window)
    shown = []

    def fake_exec(dialog):
        shown.append((dialog.parent(), dialog.styleSheet()))
        return 0

    monkeypatch.setattr(ui, "exec_modeless_dialog", fake_exec)
    ui.create_project_folder_interactive(panel)

    assert shown and shown[0][0] is window
    assert panel.styleSheet().startswith("QWidget#ProjectFolderPanel")
    window.deleteLater()
