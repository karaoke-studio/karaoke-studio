"""Application-wide recent colors, saved through the preset-library store."""

from __future__ import annotations

import re

from .store import SubtitleRenderSettingsStore
from ..domain.color import linear_color, linear_rgba


RECENT_COLOR_LIMIT = 20
_SETTINGS_KEY = "recent_colors"


def _normalize_color(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().upper()
    if value.startswith('LINEAR('):
        try:
            return linear_color(linear_rgba(value.lower()))
        except ValueError:
            return None
    if not re.fullmatch(r"#[0-9A-F]{6}(?:[0-9A-F]{2})?", value):
        return None
    return "#FF" + value[1:] if len(value) == 7 else value


def _normalize_history(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    colors: list[str] = []
    seen: set[str] = set()
    for row in value:
        color = _normalize_color(row)
        if color is None or color in seen:
            continue
        seen.add(color)
        colors.append(color)
        if len(colors) == RECENT_COLOR_LIMIT:
            break
    return colors


class RecentColorStore:
    """Apply each addition/deletion to fresh settings, never a UI snapshot.

    Like the preset library, keep unrelated and future fields in the loaded
    payload and use SubtitleRenderSettingsStore for the final atomic write.
    Stale dialogs can therefore delete their chosen RGBA without restoring
    entries another dialog already removed or losing entries it added.
    """

    def __init__(self, settings: SubtitleRenderSettingsStore | None = None) -> None:
        self._settings = settings if settings is not None else SubtitleRenderSettingsStore()

    def load(self, *, snapshot: dict | None = None) -> list[str]:
        data = self._settings.load() if snapshot is None else snapshot
        return _normalize_history(data.get(_SETTINGS_KEY))

    def remember(self, value: str) -> None:
        color = _normalize_color(value)
        if color is None:
            return
        data = self._settings.load()
        previous = data.get(_SETTINGS_KEY)
        colors = [color] + [row for row in _normalize_history(previous) if row != color]
        colors = colors[:RECENT_COLOR_LIMIT]
        if colors != previous:
            data[_SETTINGS_KEY] = colors
            self._settings.save(data)

    def remove(self, value: str) -> None:
        color = _normalize_color(value)
        if color is None:
            return
        data = self._settings.load()
        colors = _normalize_history(data.get(_SETTINGS_KEY))
        if color not in colors:
            return
        data[_SETTINGS_KEY] = [row for row in colors if row != color]
        self._settings.save(data)

    def clear(self) -> None:
        data = self._settings.load()
        if data.get(_SETTINGS_KEY, []) != []:
            data[_SETTINGS_KEY] = []
            self._settings.save(data)


CUSTOM_COLOR_SLOTS = 8
_CUSTOM_SETTINGS_KEY = "custom_colors"


def _normalize_slots(value: object) -> list[str | None]:
    """Fixed-position user colors; a color occupies at most one slot."""
    rows = value if isinstance(value, list) else []
    slots: list[str | None] = []
    seen: set[str] = set()
    for index in range(CUSTOM_COLOR_SLOTS):
        color = _normalize_color(rows[index]) if index < len(rows) else None
        if color in seen:
            color = None
        if color is not None:
            seen.add(color)
        slots.append(color)
    return slots


class CustomColorStore:
    """User-saved colors in fixed slots, stored beside the recent history.

    Each write reloads the settings first, so another open dialog's changes
    and unrelated fields survive. A slot is only cleared while it still holds
    the color the caller saw, mirroring RecentColorStore's stale-UI safety.
    """

    def __init__(self, settings: SubtitleRenderSettingsStore | None = None) -> None:
        self._settings = settings if settings is not None else SubtitleRenderSettingsStore()

    def load(self, *, snapshot: dict | None = None) -> list[str | None]:
        data = self._settings.load() if snapshot is None else snapshot
        return _normalize_slots(data.get(_CUSTOM_SETTINGS_KEY))

    def store(self, index: int, value: str) -> int | None:
        """Put ``value`` in slot ``index``; return the slot that holds it.

        A color already saved elsewhere is not duplicated: its existing slot
        is returned and nothing is written.
        """
        color = _normalize_color(value)
        if color is None or not 0 <= index < CUSTOM_COLOR_SLOTS:
            return None
        data = self._settings.load()
        slots = _normalize_slots(data.get(_CUSTOM_SETTINGS_KEY))
        if color in slots:
            return slots.index(color)
        slots[index] = color
        data[_CUSTOM_SETTINGS_KEY] = slots
        self._settings.save(data)
        return index

    def remove(self, index: int, value: str) -> None:
        color = _normalize_color(value)
        if color is None or not 0 <= index < CUSTOM_COLOR_SLOTS:
            return
        data = self._settings.load()
        slots = _normalize_slots(data.get(_CUSTOM_SETTINGS_KEY))
        if slots[index] != color:
            return
        slots[index] = None
        data[_CUSTOM_SETTINGS_KEY] = slots
        self._settings.save(data)

    def clear(self) -> None:
        data = self._settings.load()
        if data.get(_CUSTOM_SETTINGS_KEY, []) != []:
            data[_CUSTOM_SETTINGS_KEY] = []
            self._settings.save(data)
