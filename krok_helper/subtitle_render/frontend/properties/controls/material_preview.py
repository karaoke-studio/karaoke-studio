"""CPU (numpy) port of the Skia surface-material shaders for editor previews.

The formulas mirror ``native/subtitle_renderer/src/skia/core/surface_material.cpp``
line by line so the property-panel previews show the same chrome / iridescent /
halftone / sparkle look the Skia backend renders.  Production renderers never
use this module: the CPU Painter and D2D keep their solid base-color fallback.

Coordinates are project-canvas pixels, the space the Skia shader samples
(its ``u_pxScale`` is the render DPR, ``layoutReferenceScale``).  ``px_scale``
converts that space for previews whose glyphs are drawn at a different size
than the style's real font size.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
from threading import Lock
from typing import Optional

import numpy as np
from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QBrush, QImage, QTransform

from krok_helper.subtitle_render.domain.gradient_path import rgba
from krok_helper.subtitle_render.domain.paint import PaintFill

MATERIAL_KINDS = ("chrome", "iridescent", "halftone", "sparkle")


@dataclass(frozen=True)
class MaterialParams:
    kind: str = "chrome"
    rgba: tuple[int, int, int, int] = (255, 255, 255, 255)
    speed: float = 0.4
    scale: float = 1.0


def material_params(fill: Optional[PaintFill], *, kind: Optional[str] = None) -> MaterialParams:
    """Resolve fill values exactly as the native projection clamps them."""
    raw_kind = kind if kind is not None else getattr(fill, "material_kind", "chrome")
    resolved_kind = raw_kind if raw_kind in MATERIAL_KINDS else "chrome"
    try:
        color = rgba(str(getattr(fill, "color", "#FFFFFF") or "#FFFFFF"))
    except ValueError:
        color = (255, 255, 255, 255)
    speed_pct = int(getattr(fill, "material_speed_pct", 40) if fill is not None else 40)
    scale_pct = int(getattr(fill, "material_scale_pct", 100) if fill is not None else 100)
    speed = min(max(min(max(speed_pct, 0), 200) / 100.0, 0.0), 2.0)
    scale = min(max(min(max(scale_pct, 25), 300) / 100.0, 0.25), 3.0)
    return MaterialParams(resolved_kind, color, speed, scale)


def representative_time_s(params: MaterialParams) -> float:
    """A still-frame time that shows each material's signature feature.

    Chrome's moving sheen sits near the left edge at t=0; park it at ~40% of
    the ink box instead.  With speed 0 Skia never moves it, so keep t=0.
    """
    if params.kind == "chrome" and params.speed > 0.001:
        # fract(t * 0.38 * speed + 0.15) * 1.6 - 0.3 == 0.4
        return (0.4375 - 0.15) / (0.38 * params.speed)
    return 0.0


def _fract(x: np.ndarray) -> np.ndarray:
    return x - np.floor(x)


def _smoothstep(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _hash21(px: np.ndarray, py: np.ndarray) -> np.ndarray:
    # Match the GPU's float32 arithmetic so the same cells sparkle.
    f = np.float32
    p3x = _fract(px.astype(f) * f(0.1031))
    p3y = _fract(py.astype(f) * f(0.1031))
    p3z = p3x.copy()
    d = p3x * (p3y + f(33.33)) + p3y * (p3z + f(33.33)) + p3z * (p3x + f(33.33))
    p3x = p3x + d
    p3y = p3y + d
    p3z = p3z + d
    return _fract((p3x + p3y) * p3z).astype(np.float64)


def _shade(
    params: MaterialParams,
    px: np.ndarray,
    py: np.ndarray,
    bounds: QRectF,
    time_s: float,
    px_scale: float,
) -> tuple[np.ndarray, float]:
    base = np.array(params.rgba[:3], dtype=np.float64) / 255.0
    alpha = params.rgba[3] / 255.0
    bw = max(bounds.width(), 1.0)
    bh = max(bounds.height(), 1.0)
    ux = np.clip((px - bounds.left()) / bw, 0.0, 1.0)[..., None]
    uy = np.clip((py - bounds.top()) / bh, 0.0, 1.0)[..., None]
    t = float(time_s)
    speed = params.speed
    scale = params.scale
    pxs = max(px_scale, 0.25)

    if params.kind == "iridescent":
        phase = (
            (ux * 1.45 + uy * 0.75) * scale
            + 0.22 * np.sin(uy * 7.0 * scale - t * speed * 1.6)
            - t * 0.42 * speed
        )
        rainbow = 0.56 + 0.44 * np.cos(6.28318 * (phase + np.array([0.0, 0.33, 0.67])))
        pearl = 0.65 + 0.35 * np.sin(uy * 3.14159)
        a = base * pearl
        col = a + (rainbow - a) * 0.62
        spec = np.maximum(0.0, np.sin(phase * 3.14159 * 2.0))
        col = col + 0.18 * spec ** 4
    elif params.kind == "halftone":
        step = max(4.0, (12.0 / max(scale, 0.25)) * pxs)
        gx = px + t * 18.0 * speed
        gy = py
        c = 0.70710678
        rx = (gx * c - gy * c) / step
        ry = (gx * c + gy * c) / step
        cx = _fract(rx) - 0.5
        cy = _fract(ry) - 0.5
        dist = np.sqrt(cx * cx + cy * cy)[..., None] * step
        radius = step * (0.16 + (0.44 - 0.16) * uy)
        dot = 1.0 - _smoothstep(0.0, 1.0, (dist - (radius - 0.85)) / 1.7)
        bg = base * 0.26 + np.array([0.04, 0.06, 0.12])
        dot_col = np.clip(base * 1.18 + 0.12, 0.0, 1.0)
        col = bg + (dot_col - bg) * dot
    elif params.kind == "sparkle":
        cell = max(5.0, (14.0 / max(scale, 0.25)) * pxs)
        gx = px / cell
        gy = py / cell
        idx = np.floor(gx)
        idy = np.floor(gy)
        gvx = _fract(gx) - 0.5
        gvy = _fract(gy) - 0.5
        h1 = _hash21(idx + 3.1, idy + 7.7)
        h2 = _hash21(idx + 19.3, idy + 5.9)
        dx = np.abs(gvx - (h1 - 0.5) * 0.52)
        dy = np.abs(gvy - (h2 - 0.5) * 0.52)
        pb = 0.5 + 0.5 * np.sin(t * (2.6 + h1 * 3.8) * max(speed, 0.25) + h2 * 6.28318)
        pulse = pb ** 5
        threshold = (h1 >= 0.42).astype(np.float64)
        core = _smoothstep(0.32, 0.0, np.sqrt(dx * dx + dy * dy))
        star = np.maximum(
            core,
            _smoothstep(0.16, 0.0, np.minimum(dx, dy)) * _smoothstep(0.46, 0.0, np.maximum(dx, dy)),
        )
        glint = (threshold * pulse * star)[..., None]
        rich_mix = 0.4 + 0.6 * (1.0 - uy)
        rich = base * 0.72 + (base - base * 0.72) * rich_mix
        star_col = base + (np.array([1.0, 0.96, 0.86]) - base) * 0.75
        col = rich + star_col * glint * 1.15
    else:  # chrome
        brush = np.sin(uy * (28.0 * scale) + ux * 3.0) * 0.055
        env = 0.52 + 0.36 * np.cos((uy - 0.32) * 6.28318)
        d_ridge = (uy - 0.56 + brush) * 7.5
        ridge = np.exp(-(d_ridge * d_ridge)) * 0.55
        sweep_x = t * 0.38 * speed + 0.15
        sweep = (sweep_x - math.floor(sweep_x)) * 1.6 - 0.3
        diag = ux * 0.85 + uy * 0.28
        d_sheen = (diag - sweep) * (4.5 * scale)
        sheen = np.exp(-(d_sheen * d_sheen)) * (0.72 if speed > 0.001 else 0.45)
        dark = base * 0.24 + np.array([0.05, 0.07, 0.10])
        bright = base + (1.0 - base) * 0.78
        level = np.clip(env + brush, 0.0, 1.0)
        mid = base + (bright - base) * 0.45
        col = dark + (mid - dark) * level
        col = col + (ridge * 0.45 + sheen * 0.85)
    return np.clip(col, 0.0, 1.0), alpha


def render_material_image(
    params: MaterialParams,
    *,
    bounds: QRectF,
    area: QRectF,
    time_s: float,
    px_scale: float = 1.0,
    supersample: float = 1.0,
) -> QImage:
    """Shade ``area`` (layout px) into a premultiplied image of ``area * supersample`` pixels.

    ``bounds`` is the ink box the shader maps to uv 0..1; pixels outside it get
    the clamped edge value like the native shader.
    """
    ss = max(float(supersample), 0.01)
    width = max(int(math.ceil(area.width() * ss)), 1)
    height = max(int(math.ceil(area.height() * ss)), 1)
    xs = area.left() + (np.arange(width, dtype=np.float64) + 0.5) / ss
    ys = area.top() + (np.arange(height, dtype=np.float64) + 0.5) / ss
    px, py = np.meshgrid(xs, ys)
    col, alpha = _shade(params, px, py, bounds, time_s, px_scale)
    out = np.empty((height, width, 4), dtype=np.uint8)
    premul = np.clip(col * alpha * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
    # Format_ARGB32_Premultiplied is BGRA in memory on little-endian hosts.
    out[..., 0] = premul[..., 2]
    out[..., 1] = premul[..., 1]
    out[..., 2] = premul[..., 0]
    out[..., 3] = int(round(alpha * 255.0))
    image = QImage(out.data, width, height, width * 4, QImage.Format.Format_ARGB32_Premultiplied)
    return image.copy()


_BRUSH_CACHE_MAX = 32
_BRUSH_CACHE: "OrderedDict[tuple, QBrush]" = OrderedDict()
_BRUSH_LOCK = Lock()


def material_brush(
    fill: PaintFill,
    bounds: QRectF,
    *,
    time_s: Optional[float] = None,
    px_scale: float = 1.0,
    supersample: float = 2.0,
    margin: float = 0.0,
) -> QBrush:
    """A textured brush that paints ``fill``'s material across ``bounds``.

    ``margin`` extends the shaded area so outlines wider than the ink box keep
    the clamped edge colors instead of a repeated tile.
    """
    params = material_params(fill)
    t = representative_time_s(params) if time_s is None else float(time_s)
    pad = max(float(margin), 0.0) + 2.0
    area = bounds.adjusted(-pad, -pad, pad, pad)
    key = (
        params,
        round(t, 4),
        round(px_scale, 4),
        round(supersample, 3),
        tuple(round(v, 3) for v in (bounds.left(), bounds.top(), bounds.width(), bounds.height())),
        tuple(round(v, 3) for v in (area.left(), area.top(), area.width(), area.height())),
    )
    with _BRUSH_LOCK:
        cached = _BRUSH_CACHE.get(key)
        if cached is not None:
            _BRUSH_CACHE.move_to_end(key)
            return QBrush(cached)
    image = render_material_image(
        params,
        bounds=bounds,
        area=area,
        time_s=t,
        px_scale=px_scale,
        supersample=supersample,
    )
    brush = QBrush()
    brush.setTextureImage(image)
    transform = QTransform()
    transform.translate(area.left(), area.top())
    transform.scale(1.0 / supersample, 1.0 / supersample)
    brush.setTransform(transform)
    with _BRUSH_LOCK:
        _BRUSH_CACHE[key] = brush
        while len(_BRUSH_CACHE) > _BRUSH_CACHE_MAX:
            _BRUSH_CACHE.popitem(last=False)
    return QBrush(brush)
