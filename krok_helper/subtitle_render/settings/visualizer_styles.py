"""Shared on-disk exchange and per-library merging for named visualizer styles."""
from __future__ import annotations

import json
from pathlib import Path

_VERSION = 1


def style_name(name: str) -> str:
    if not isinstance(name, str):
        raise ValueError("name")
    name = name.strip()
    if not name or len(name) > 120 or not name.isprintable():
        raise ValueError("name")
    return name


class NamedStyle:
    format_id: str
    max_bytes = 64 * 1024

    def encode(self) -> bytes:
        payload = {"format": self.format_id, "version": _VERSION, **self.row()}
        return (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")

    @classmethod
    def load_file(cls, path: Path):
        with path.open("rb") as file:
            data = file.read(cls.max_bytes + 1)
        if len(data) > cls.max_bytes:
            raise ValueError("size")
        row = json.loads(data.decode("utf-8-sig"))
        if (not isinstance(row, dict) or row.get("format") != cls.format_id
                or type(row.get("version")) is not int or row["version"] != _VERSION):
            raise ValueError("format")
        return cls.parse(row)


def _entries(kind, rows):
    saved = {}
    for row in rows if isinstance(rows, list) else ():
        try:
            item = kind.parse(row)
        except (ValueError, OverflowError, RecursionError):
            continue
        saved[item.name] = item
    return list(saved.values())


class NamedStyles:
    """Merge edits into the latest settings, so another window's styles survive."""

    def __init__(self, kind, key: str, store=None):
        self._kind, self._key = kind, key
        self._store = store
        self._rows = []

    def load(self):
        if self._store is None:
            return _entries(self._kind, self._rows)
        return _entries(self._kind, self._store.load().get(self._key))

    def update(self, name: str, replacement: NamedStyle | None):
        def apply(rows):
            items = {item.name: item for item in _entries(self._kind, rows)}
            if replacement is None:
                items.pop(name, None)
            else:
                items[name] = replacement
            return [item.row() for item in items.values()]

        if self._store is None:
            self._rows = apply(self._rows)
            return _entries(self._kind, self._rows)
        return _entries(self._kind, self._store.update_field(self._key, apply))
