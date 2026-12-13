"""Recent-project persistence and menu orchestration for the subtitle frontend."""

from __future__ import annotations

import logging
from pathlib import Path
from stat import S_ISREG
from typing import Any, Callable

from qfluentwidgets import Action, FluentIcon as FIF, RoundMenu

from krok_helper.subtitle_render.frontend.project.tasks import (
    ProjectTaskCanceled,
    ProjectTaskTimeout,
)
from krok_helper.subtitle_render.frontend.render_text import render_text
from krok_helper.subtitle_render.frontend.widgets.text import t
from krok_helper.subtitle_render.project.recent import RecentProjectPolicy
from krok_helper.subtitle_render.settings.store import SubtitleRenderSettingsStore


RebuildCallback = Callable[[], None]


class RecentProjectsController:
    """Own recent native-project state while exposing explicit UI callbacks."""

    def __init__(
        self,
        policy: RecentProjectPolicy,
        settings_store: SubtitleRenderSettingsStore,
        *,
        settings_key: str = "recent_projects",
    ) -> None:
        self._policy = policy
        self._settings_store = settings_store
        self._settings_key = str(settings_key)
        self._paths: list[str] = []

    @property
    def paths(self) -> list[str]:
        return self._paths

    @paths.setter
    def paths(self, value: list[str]) -> None:
        self._paths = [str(path) for path in value]

    def load(self, data: dict | None = None) -> list[str]:
        """Remove malformed and duplicate entries, keeping offline projects."""
        if data is None:
            data = self._settings_store.load()
        stored = data.get(self._settings_key, [])
        paths = self._policy.normalize(stored)
        if paths != stored:
            self.persist(paths)
        return paths

    def persist(self, paths: list[str]) -> None:
        """Persist only the recent-project field within the module namespace."""
        self._update(lambda _: list(paths))

    def _update(self, change):
        try:
            update = getattr(self._settings_store, "update_field", None)
            if callable(update):
                return update(self._settings_key, change)
            data = self._settings_store.load()
            paths = change(data.get(self._settings_key))
            if data.get(self._settings_key) != paths:
                data[self._settings_key] = paths
                self._settings_store.save(data)
            return paths
        except Exception:
            logging.getLogger(__name__).warning(
                "保存字幕渲染最近项目失败",
                exc_info=True,
            )
            return change(self._paths)

    def rebuild_menu(
        self,
        menu: RoundMenu,
        *,
        open_recent: Callable[[str], Any],
        clear_recent: Callable[..., Any],
    ) -> None:
        """Refresh only the recent-project submenu and keep its parents intact."""
        old_actions = list(menu.actions())
        menu.clear()
        for action in old_actions:
            action.deleteLater()

        # RoundMenu.clear() 不移除 addSeparator() 留在视图里的分隔条条目，
        # 需手动清空，否则每次刷新都残留一条空白分隔条并越堆越多。
        view = menu.view
        while view.count():
            item = view.item(0)
            widget = view.itemWidget(item)
            view.takeItem(0)
            if widget:
                widget.deleteLater()

        if not self._paths:
            empty_action = Action(t("暂无最近打开的项目"), menu)
            empty_action.setEnabled(False)
            menu.addAction(empty_action)
            return

        for file_path in self._paths:
            path = Path(file_path)
            action = Action(
                FIF.DOCUMENT,
                f"{path.name}  —  {path.parent}",
                menu,
            )
            action.setToolTip(file_path)
            action.triggered.connect(
                lambda checked=False, p=file_path: open_recent(p)
            )
            menu.addAction(action)
        menu.addSeparator()
        menu.addAction(
            Action(
                FIF.DELETE,
                t("清除最近打开记录"),
                menu,
                triggered=clear_recent,
            )
        )

    def set_paths(self, paths: list[str], *, rebuild: RebuildCallback) -> None:
        """Update paths and rebuild only when the normalized list changed."""
        normalized = [str(path) for path in paths]
        if normalized == self._paths:
            return
        self._paths = normalized
        rebuild()

    def record(self, path: Path | str, *, rebuild: RebuildCallback) -> None:
        """Move one successfully opened native project to the front."""
        paths = self._update(lambda stored: self._policy.record(self._policy.normalize(stored), path))
        self.set_paths(paths, rebuild=rebuild)

    def clear(self, *, rebuild: RebuildCallback) -> None:
        self.persist([])
        self.set_paths([], rebuild=rebuild)

    def open(
        self,
        file_path: str,
        *,
        parent: Any,
        run_io: Callable[..., Any],
        show_warning: Callable[..., Any],
        open_project: Callable[[Path], Any],
    ) -> None:
        path = Path(file_path)
        # Check only the selected file before asking to discard unsaved work.
        # stat() preserves device and permission errors even on Python 3.14.
        try:
            info = run_io(path.stat, label=render_text("读取工程文件"))
        except ProjectTaskTimeout:
            show_warning(
                parent,
                render_text("加载超时"),
                render_text("读取工程文件超时，当前工程保持不变：\n{path}", path=path),
            )
            return
        except ProjectTaskCanceled:
            return
        except (OSError, ValueError) as exc:
            show_warning(
                parent,
                render_text("打开项目失败"),
                render_text("无法读取项目文件：\n{path}\n\n{exc}", path=path, exc=exc),
            )
            return
        if not S_ISREG(info.st_mode):
            show_warning(parent, t("文件不存在"), file_path)
            return
        open_project(path)
