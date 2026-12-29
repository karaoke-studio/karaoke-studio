"""Shared font choices for the role editor and its font trial browser."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable

from .store import SubtitleRenderSettingsStore


_RECENT = "role_fonts_recent"
_FAVORITES = "role_fonts_star"
_RECENT_LIMIT = 20


def _names(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(name for name in value if isinstance(name, str) and name))


class RoleFontHistory:
    """Read both lists together, but merge edits into the latest settings."""

    def __init__(self, store: SubtitleRenderSettingsStore | None = None) -> None:
        self._store = store if store is not None else SubtitleRenderSettingsStore()

    def load(self, families: Iterable[str]) -> dict[str, list[str]]:
        try:
            data = self._store.load()
        except OSError:
            logging.getLogger(__name__).warning("读取常用字体失败", exc_info=True)
            data = {}
        installed = set(families)
        return {
            "recent": [n for n in _names(data.get(_RECENT)) if n in installed][:_RECENT_LIMIT],
            "star": [n for n in _names(data.get(_FAVORITES)) if n in installed],
        }

    def _update(self, key: str, merge: Callable[[object], list[str]]) -> None:
        # Preference I/O must not interrupt applying a font to the role.
        try:
            self._store.update_field(key, merge)
        except OSError:
            logging.getLogger(__name__).warning("保存常用字体失败", exc_info=True)

    def remember(self, name: str) -> None:
        def merge(old):
            return [name, *(n for n in _names(old) if n != name)][:_RECENT_LIMIT]

        self._update(_RECENT, merge)

    def toggle_favorite(self, name: str) -> None:
        def merge(old):
            names = _names(old)
            if name in names:
                names.remove(name)
            else:
                names.insert(0, name)
            return names

        self._update(_FAVORITES, merge)
