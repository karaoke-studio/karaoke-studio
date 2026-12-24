"""Turn a gradient's colors around the HSV wheel without touching anything else."""

from __future__ import annotations

import colorsys
import math
from dataclasses import replace
from typing import Optional

from .color import hsv_linear, linear_color, linear_hsv, linear_rgba, linear_to_srgb, rgba_float
from .gradient_path import clamp_point, color_hex, rgba
from .paint import GradientPath

Stops = list[tuple[float, str]]


def shift_hue(color: str, degrees: float, *, linear: bool = False) -> str:
    """Keep saturation, value and alpha; a gray has no hue and stays as written.

    ``linear`` turns the hue in linear light. A gradient holding any linear
    color is mixed and drawn that way, so its hex colors must turn alike.
    """
    exact = linear_rgba(color) is not None
    if exact or linear:
        channels = rgba_float(color)
    else:
        channels = tuple(c / 255 for c in rgba(color))
    if degrees % 360 == 0 or min(channels[:3]) == max(channels[:3]):
        return color
    if not (exact or linear):
        hue, saturation, value = colorsys.rgb_to_hsv(*channels[:3])
        turned = colorsys.hsv_to_rgb((hue + degrees / 360) % 1, saturation, value)
        return color_hex((*(round(c * 255) for c in turned), rgba(color)[3]))
    hue, saturation, value = linear_hsv(channels)
    turned = hsv_linear(hue + degrees, saturation, value, channels[3])
    if exact:
        return linear_color(turned)
    return color_hex((*(round(linear_to_srgb(c) * 255) for c in turned[:3]), rgba(color)[3]))


def shift_gradient_hue(
    stops: Stops, degrees: float, route: Optional[GradientPath] = None
) -> tuple[Stops, Optional[GradientPath]]:
    """Turn every stop, and the drawn route they came from, by the same angle.

    Always start from the original colors: 8-bit rounding adds up when a
    shifted result is shifted again.
    """
    anchors = route.anchors if route is not None else []
    linear = any(linear_rgba(color) is not None for _, color in (*stops, *anchors))
    turned = [(position, shift_hue(color, degrees, linear=linear)) for position, color in stops]
    if route is None or degrees % 360 == 0:
        return turned, route
    cos, sin = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return turned, replace(
        route,
        points=[clamp_point((x * cos - y * sin, x * sin + y * cos)) for x, y in route.points],
        anchors=[(index, shift_hue(color, degrees, linear=linear)) for index, color in anchors],
    )
