"""Named spectrum styles shared by projects and exchangeable as individual JSON files."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from ..domain.visualizer_elements import STYLE_FIELDS, SpectrumElement, VisualizerElements, with_spectrum_style

SPECTRUM_STYLES_SETTINGS_KEY = "spectrum_styles"
_FORMAT = "lin-k.spectrum"
_VERSION = 1
_MAX_BYTES = 64 * 1024


@dataclass(frozen=True)
class SpectrumStyle:
    name: str
    values: dict

    @classmethod
    def capture(cls, name: str, spectrum: SpectrumElement):
        name = name.strip()
        if not name or len(name) > 120 or not name.isprintable():
            raise ValueError("name")
        return cls(name, {field: getattr(spectrum, field) for field in STYLE_FIELDS})

    @classmethod
    def parse(cls, row):
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise ValueError("name")
        values = row.get("values")
        if not isinstance(values, dict) or set(values) != set(STYLE_FIELDS):
            raise ValueError("fields")
        part = with_spectrum_style(SpectrumElement(), values)
        clean = cls.capture(row["name"], VisualizerElements(spectrum=part).normalized().spectrum)
        for key, value in clean.values.items():
            if type(values[key]) is not type(value) and not (isinstance(value, float) and type(values[key]) is int):
                raise ValueError(key)
            if value != values[key]:
                raise ValueError(key)
        return clean

    def row(self):
        return {"name": self.name, "values": dict(self.values)}

    def encode(self) -> bytes:
        payload = {"format": _FORMAT, "version": _VERSION, **self.row()}
        return (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")

    @classmethod
    def load_file(cls, path: Path):
        with path.open("rb") as file:
            data = file.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            raise ValueError("size")
        row = json.loads(data.decode("utf-8-sig"))
        if (not isinstance(row, dict) or row.get("format") != _FORMAT
                or type(row.get("version")) is not int or row["version"] != _VERSION):
            raise ValueError("format")
        return cls.parse(row)


def _entries(rows):
    saved = {}
    for row in rows if isinstance(rows, list) else ():
        try:
            item = SpectrumStyle.parse(row)
        except ValueError:
            continue
        saved[item.name] = item
    return list(saved.values())


class SpectrumStyles:
    """Merge edits into the latest settings, so another window's styles survive."""

    def __init__(self, store=None):
        self._store = store
        self._rows = []

    def load(self):
        if self._store is None:
            return _entries(self._rows)
        return _entries(self._store.load().get(SPECTRUM_STYLES_SETTINGS_KEY))

    def update(self, name: str, replacement: SpectrumStyle | None):
        def apply(rows):
            items = {item.name: item for item in _entries(rows)}
            if replacement is None:
                items.pop(name, None)
            else:
                items[name] = replacement
            return [item.row() for item in items.values()]

        if self._store is None:
            self._rows = apply(self._rows)
            return _entries(self._rows)
        return _entries(self._store.update_field(SPECTRUM_STYLES_SETTINGS_KEY, apply))
