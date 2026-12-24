"""Named spectrum styles shared by projects and exchangeable as individual JSON files."""
from __future__ import annotations

from dataclasses import dataclass

from ..domain.visualizer_elements import STYLE_FIELDS, SpectrumElement, VisualizerElements, with_spectrum_style
from .visualizer_styles import NamedStyle, NamedStyles, style_name

SPECTRUM_STYLES_SETTINGS_KEY = "spectrum_styles"


@dataclass(frozen=True)
class SpectrumStyle(NamedStyle):
    format_id = "lin-k.spectrum"
    name: str
    values: dict

    @classmethod
    def capture(cls, name: str, spectrum: SpectrumElement):
        return cls(style_name(name), {field: getattr(spectrum, field) for field in STYLE_FIELDS})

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


class SpectrumStyles(NamedStyles):
    def __init__(self, store=None):
        super().__init__(SpectrumStyle, SPECTRUM_STYLES_SETTINGS_KEY, store)
