"""Focused contracts for recent-project frontend orchestration."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402
import pytest  # noqa: E402
from qfluentwidgets import RoundMenu  # noqa: E402

from krok_helper.subtitle_render.frontend.project.recent_projects import (  # noqa: E402
    RecentProjectsController,
)
from krok_helper.subtitle_render.frontend.project.tasks import (  # noqa: E402
    ProjectTaskCanceled,
    ProjectTaskTimeout,
)
from krok_helper.subtitle_render.project.recent import RecentProjectPolicy  # noqa: E402


class _MemoryStore:
    def __init__(self, data: dict) -> None:
        self.data = dict(data)
        self.saved: list[dict] = []

    def load(self) -> dict:
        return dict(self.data)

    def save(self, data: dict) -> None:
        self.data = dict(data)
        self.saved.append(dict(data))


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _controller(store: _MemoryStore) -> RecentProjectsController:
    return RecentProjectsController(
        RecentProjectPolicy(project_suffix=".yurika", limit=10),
        store,  # type: ignore[arg-type]
    )


def test_recent_projects_controller_deduplicates_without_dropping_offline_paths(
    tmp_path: Path,
) -> None:
    valid = tmp_path / "valid.yurika"
    valid.write_text("{}", encoding="utf-8")
    store = _MemoryStore(
        {"recent_projects": [str(tmp_path / "missing.yurika"), str(valid), str(valid)]}
    )

    paths = _controller(store).load()

    assert paths == [str(tmp_path / "missing.yurika"), str(valid)]
    assert store.saved[-1]["recent_projects"] == paths


def test_load_and_record_never_probe_history(tmp_path, monkeypatch):
    offline = tmp_path / "offline.yurika"
    current = tmp_path / "current.yurika"
    store = _MemoryStore({"recent_projects": [str(offline)]})
    controller = _controller(store)

    def unexpected_probe(path, *args, **kwargs):
        pytest.fail(f"history must not probe {path}")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", unexpected_probe)
        patch.setattr(Path, "is_file", unexpected_probe)
        controller.paths = controller.load()
        assert store.saved == []
        controller.record(current, rebuild=lambda: None)

    assert controller.paths == [str(current), str(offline)]
    assert store.data["recent_projects"] == controller.paths


def test_record_preserves_external_changes_and_skips_unchanged_write(tmp_path, monkeypatch):
    from krok_helper import settings
    from krok_helper.subtitle_render.settings.bridge import KrokHelperSubtitleRenderSettingsBridge
    from krok_helper.subtitle_render.settings.store import SubtitleRenderSettingsStore

    path = tmp_path / "song.yurika"
    settings.save_app_settings(settings.AppSettings(lyrics_timing={"preserve": [42]}))
    host = settings.load_app_settings()
    bridge = KrokHelperSubtitleRenderSettingsBridge(host, lambda: pytest.fail("GUI save"))
    controller = _controller(SubtitleRenderSettingsStore(bridge))
    settings.write_app_settings_namespace("subtitle_render", {"external": [1]})
    controller.record(path, rebuild=lambda: None)
    assert host.subtitle_render == {"external": [1], "recent_projects": [str(path)]}
    assert settings.load_app_settings().subtitle_render == host.subtitle_render
    with monkeypatch.context() as patch:
        patch.setattr(settings, "_write_raw_settings", lambda *_: pytest.fail("unnecessary write"))
        controller.record(path, rebuild=lambda: None)
    settings.write_app_settings_namespace("subtitle_render", {"external": [2]})
    settings.save_app_settings(host)
    assert settings.load_app_settings().subtitle_render == {"external": [2]}
    assert settings.load_app_settings().lyrics_timing == {"preserve": [42]}


def test_recent_projects_controller_rebuilds_only_after_state_changes(
    tmp_path: Path,
) -> None:
    project = tmp_path / "song.yurika"
    project.write_text("{}", encoding="utf-8")
    controller = _controller(_MemoryStore({}))
    rebuilds: list[None] = []

    controller.set_paths([str(project)], rebuild=lambda: rebuilds.append(None))
    controller.set_paths([str(project)], rebuild=lambda: rebuilds.append(None))

    assert controller.paths == [str(project)]
    assert rebuilds == [None]


def test_recent_projects_controller_builds_existing_menu_contract(
    qapp,
    tmp_path: Path,
) -> None:
    project = tmp_path / "song.yurika"
    project.write_text("{}", encoding="utf-8")
    controller = _controller(_MemoryStore({}))
    controller.paths = [str(project)]
    menu = RoundMenu()
    opened: list[str] = []

    controller.rebuild_menu(
        menu,
        open_recent=opened.append,
        clear_recent=lambda: None,
    )

    action = menu.actions()[0]
    assert action.text() == f"{project.name}  —  {project.parent}"
    assert action.toolTip() == str(project)
    action.trigger()
    assert opened == [str(project)]


def test_recent_projects_controller_rebuild_does_not_accumulate_separator_rows(
    qapp,
    tmp_path: Path,
) -> None:
    project = tmp_path / "song.yurika"
    project.write_text("{}", encoding="utf-8")
    controller = _controller(_MemoryStore({}))
    controller.paths = [str(project), str(project.with_name("other.yurika"))]
    menu = RoundMenu()

    for _ in range(3):
        controller.rebuild_menu(
            menu,
            open_recent=lambda _path: None,
            clear_recent=lambda: None,
        )

    separator_rows = sum(
        1
        for row in range(menu.view.count())
        if menu.view.item(row).data(Qt.ItemDataRole.DecorationRole) == "seperator"
    )
    assert separator_rows == 1
    assert menu.view.count() == len(controller.paths) + 2


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError("missing"),
        PermissionError("denied"),
        OSError(0, "device unavailable", "offline.yurika", 433),
        ProjectTaskTimeout(),
        ProjectTaskCanceled(),
    ],
)
def test_failed_selection_preserves_history_and_can_be_retried(tmp_path, error):
    selected = tmp_path / "offline.yurika"
    history = [str(selected), str(tmp_path / "other.yurika")]
    store = _MemoryStore({"recent_projects": history})
    controller = _controller(store)
    controller.paths = controller.load()
    warnings: list[tuple] = []
    opened = []

    def fail_io(work, *, label):
        raise error

    def select(run_io):
        controller.open(
            str(selected),
            parent="parent",
            run_io=run_io,
            show_warning=lambda *args: warnings.append(args),
            open_project=opened.append,
        )

    select(fail_io)
    assert opened == []
    assert controller.paths == history
    assert store.saved == []
    if type(error) is ProjectTaskCanceled:
        assert not warnings
    else:
        assert len(warnings) == 1
        assert str(selected) in warnings[0][2]
        if isinstance(error, OSError):
            assert str(error) in warnings[0][2]

    selected.write_text("{}", encoding="utf-8")
    select(lambda work, **kwargs: work())
    assert opened == [selected]
