"""Gradient stop resolution for paint fills."""

from __future__ import annotations

import math

from krok_helper.subtitle_render.domain.paint import PaintFill


def gradient_stop_position(value: object) -> float:
    try:
        position = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        position = 0.0
    if not math.isfinite(position):
        position = 0.0
    return max(0.0, min(100.0, position))


def gradient_stops(fill: PaintFill) -> list[tuple[float, str]]:
    raw = fill.gradient_stops or [(0, fill.start_color), (100, fill.end_color)]
    normalized = [
        (gradient_stop_position(position), color)
        for position, color in raw
    ]
    normalized.sort(key=lambda item: item[0])
    positions = {position for position, _color in normalized}
    if 0 not in positions:
        normalized.insert(0, (0, fill.start_color))
    if 100 not in positions:
        normalized.append((100, fill.end_color))
    return normalized
