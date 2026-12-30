"""Time on a visualizer layer is relative to audio sample zero. It never retimes the song."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Mapping

MAX_WINDOWS = 256
_TIME_LIMIT = 86_400_000


@dataclass(frozen=True)
class LayerTiming:
    show_mode: str = "whole"
    head_offset_ms: int = 0
    duration_ms: int = 10_000
    tail_offset_ms: int = 0
    fade_in_ms: int = 350
    fade_out_ms: int = 350
    tail_duration_ms: int | None = None
    tail_fade_in_ms: int | None = None
    tail_fade_out_ms: int | None = None
    custom_windows: tuple[tuple[int, int, int, int], ...] = ()

    @classmethod
    def default(cls, key: str) -> LayerTiming:
        fade = 250 if key == "title" else 0 if key.startswith("image_") else 350
        return cls(fade_in_ms=fade, fade_out_ms=fade)

    def as_title(self):
        """Share the title time editor and interval calculation, without persisting a second title."""
        from .models import TitleOverlay, TitleTimeWindow

        data = asdict(self)
        if self.show_mode == "whole":
            data["tail_offset_ms"] = 0
        data["custom_windows"] = [TitleTimeWindow(*row) for row in self.custom_windows]
        return TitleOverlay(enabled=True, **data)

    @classmethod
    def from_title(cls, title) -> LayerTiming:
        data = {f.name: getattr(title, f.name) for f in fields(cls)}
        data["custom_windows"] = tuple((w.begin_ms, w.end_ms, w.fade_in_ms, w.fade_out_ms)
                                       for w in title.custom_windows)
        return cls.read(data)

    @classmethod
    def read(cls, data: Mapping) -> LayerTiming:
        def number(value, default, upper, minimum=0):
            return min(upper, max(minimum, value)) if type(value) is int else default

        values = {}
        for f in fields(cls):
            if f.name.endswith("_ms"):
                values[f.name] = number(data.get(f.name), f.default,
                                        10_000 if "fade" in f.name else _TIME_LIMIT, int("duration" in f.name))
        rows = []
        windows = data.get("custom_windows")
        if isinstance(windows, (tuple, list)):
            for row in windows[:MAX_WINDOWS]:
                if isinstance(row, (tuple, list)) and len(row) == 4:
                    start, end = (number(t, 0, _TIME_LIMIT) for t in row[:2])
                    if end > start:
                        rows.append((start, end, number(row[2], 0, 10_000), number(row[3], 0, 10_000)))
        mode = data.get("show_mode")
        if mode not in ("head", "tail", "head_tail") and not (mode == "custom" and rows):
            mode = "whole"
        return cls(show_mode=mode, custom_windows=tuple(rows), **values)

    def to_dict(self) -> dict:
        return {**asdict(self), "custom_windows": [list(row) for row in self.custom_windows]}
