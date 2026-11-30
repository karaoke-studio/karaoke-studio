"""CPU (numpy) port of the Skia surface-material shaders for editor previews.

The formulas mirror ``native/subtitle_renderer/src/skia/core/surface_material.cpp``
line by line so the property-panel previews show the same material appearance
the Skia backend renders.  Production renderers never
use this module: the CPU Painter and D2D keep their solid base-color fallback.

Coordinates are project-canvas pixels, the space the Skia shader samples
(its ``u_pxScale`` is the render DPR, ``layoutReferenceScale``).  ``px_scale``
converts that space for previews whose glyphs are drawn at a different size
than the style's real font size.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import math
from threading import Lock
from typing import Optional, Sequence

import numpy as np
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QBrush, QImage, QPainter, QPainterPath, QTransform

from krok_helper.subtitle_render.domain.gradient_path import rgba
from krok_helper.subtitle_render.domain.paint import (
    GLASS_MATERIAL_KINDS,
    MATERIAL_KINDS,
    STATIC_MATERIAL_KINDS,
    SHAPED_MATERIAL_KINDS,
    PaintFill,
)


@dataclass(frozen=True)
class MaterialParams:
    kind: str = "chrome"
    rgba: tuple[int, int, int, int] = (255, 255, 255, 255)
    speed: float = 0.4
    scale: float = 1.0
    spot_rgba: Optional[tuple[int, int, int, int]] = None
    size: float = 1.0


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
    if resolved_kind in STATIC_MATERIAL_KINDS:
        speed = 0.0
    scale = min(max(min(max(scale_pct, 25), 300) / 100.0, 0.25), 3.0)
    raw_spot = getattr(fill, "material_spot_color", None)
    try:
        spot = rgba(raw_spot) if raw_spot else None
    except ValueError:
        spot = None
    size_pct = int(getattr(fill, "material_size_pct", 100) if fill is not None else 100)
    size = min(max(size_pct / 100.0, 0.25), 3.0)
    return MaterialParams(resolved_kind, color, speed, scale, spot, size)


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


def _ink_hash(px: np.ndarray, py: np.ndarray) -> np.ndarray:
    x, y = np.mod(px, 289.0), np.mod(py, 289.0)
    h = np.mod((x * 34.0 + 1.0) * x, 289.0) + y
    return np.mod((h * 34.0 + 1.0) * h, 289.0) / 289.0


def _ink_noise(px: np.ndarray, py: np.ndarray) -> np.ndarray:
    cell_x, cell_y = np.floor(px), np.floor(py)
    fx, fy = _fract(px), _fract(py)
    fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    low = _ink_hash(cell_x, cell_y) * (1 - fx) + _ink_hash(cell_x + 1, cell_y) * fx
    high = _ink_hash(cell_x, cell_y + 1) * (1 - fx) + _ink_hash(cell_x + 1, cell_y + 1) * fx
    return low * (1 - fy) + high * fy


def _ink_cluster(dx, dy, half_y, seed_x, seed_y):
    """The original multiscale wear, gently bounded so whole clusters can be admitted."""
    gx, gy = dx / 6.0 + seed_x, dy / 6.0 + seed_y
    coarse = _ink_noise(gx * .45 + 17, gy * .45 + 53)
    fine = _ink_noise(gx * 1.7 + 4, gy * 1.7 + 9)
    chips = _smoothstep(.62, .74, coarse * .72 + fine * .28)
    pits = _smoothstep(.81, .93, _ink_noise(gx * 3.7 + 29, gy * 3.7 + 11))
    scars = _smoothstep(.75, .91, _ink_noise(gx * .4 + 71, gy * 2.8 + 37))
    window = 1 - _smoothstep(.65, 1.0, np.maximum(np.abs(dx) / 8.0, np.abs(dy) / half_y))
    return np.maximum(chips, np.maximum(pits, scars)) * window


def _ink_wear(gx: np.ndarray, gy: np.ndarray, size: float, density: float, px_scale: float) -> np.ndarray:
    """Admit fixed noise clusters by density; resize their full multiscale texture by size."""
    cell_x, cell_y = np.floor(gx), np.floor(gy)
    mask = np.zeros_like(gx)
    for oy in (-1, 0, 1):
        for ox in (-1, 0, 1):
            ix, iy = cell_x + ox, cell_y + oy
            for mark in range(8):
                kx, ky = ix + mark * 37.0, iy + mark * 59.0
                active = _ink_hash(kx + 73.0, ky + 19.0) < density * 0.25
                if not active.any():
                    continue
                # Like the shader's early continue, shade only admitted marks.
                kx, ky = kx[active], ky[active]
                cx = ix[active] + 0.2 + 0.6 * _ink_hash(kx + 11.0, ky + 31.0)
                cy = iy[active] + 0.2 + 0.6 * _ink_hash(kx + 47.0, ky + 7.0)
                cluster_size = size * (.7 + .3 * _ink_hash(kx + 23, ky + 61))
                half_y = 5 + 3 * _ink_hash(kx + 5, ky + 97)
                dx, dy = (gx[active] - cx) * 24 / cluster_size, (gy[active] - cy) * 24 / cluster_size
                tap = .25 / (cluster_size * px_scale)
                inside = (np.abs(dx) <= 8 + tap) & (np.abs(dy) <= half_y + tap)
                active[active] = inside
                if not inside.any():
                    continue
                kx, ky = kx[inside], ky[inside]
                dx, dy, tap, half_y = dx[inside], dy[inside], tap[inside], half_y[inside]
                seed_x, seed_y = _ink_hash(kx + 41, ky + 13) * 64, _ink_hash(kx + 83, ky + 43) * 64
                stamp = .25 * (
                    _ink_cluster(dx - tap, dy - tap, half_y, seed_x, seed_y)
                    + _ink_cluster(dx + tap, dy - tap, half_y, seed_x, seed_y)
                    + _ink_cluster(dx - tap, dy + tap, half_y, seed_x, seed_y)
                    + _ink_cluster(dx + tap, dy + tap, half_y, seed_x, seed_y))
                mask[active] = np.maximum(mask[active], stamp)
    return mask


def _shade_foil(params, px, py, bounds, time_s, pxs, base):
    height = max(bounds.height(), 1.0)
    qx = (px - bounds.left()) / height * (5.0 * params.scale)
    qy = (py - bounds.top()) / height * (5.0 * params.scale)
    qx, qy = (qx + _ink_noise(qx * .55 + 17, qy * .55 + 3) * 1.35,
              qy + _ink_noise(qx * .55 + 5, qy * .55 + 29) * 1.35)
    cx, cy, lx, ly = np.floor(qx), np.floor(qy), _fract(qx), _fract(qy)
    first, second = np.full_like(px, 100.0), np.full_like(px, 100.0)
    facet_x, facet_y, delta_x, delta_y = (np.zeros_like(px) for _ in range(4))
    for y in (-1, 0, 1):
        for x in (-1, 0, 1):
            sx, sy = _ink_hash(cx + x + 11, cy + y + 37), _ink_hash(cx + x + 53, cy + y + 7)
            dx, dy = x + .18 + sx * .64 - lx, y + .18 + sy * .64 - ly
            dist = dx * dx + dy * dy
            nearest = dist < first
            second = np.where(nearest, first, np.minimum(second, dist))
            first = np.minimum(first, dist)
            facet_x, facet_y = np.where(nearest, sx, facet_x), np.where(nearest, sy, facet_y)
            delta_x, delta_y = np.where(nearest, dx, delta_x), np.where(nearest, dy, delta_y)
    nx, ny = (facet_x - .5) * 2.8 + delta_x * .55, (facet_y - .5) * 2.8 + delta_y * .55
    wrinkle = _ink_noise(qx * 2.1 + 7, qy * 2.1 + 43) * 6
    nx += np.sin(qy * 5 + wrinkle) * .38
    ny += np.cos(qx * 4.5 + wrinkle) * .38
    length = np.sqrt(nx * nx + ny * ny + .85 ** 2)
    nx, ny, nz = nx / length, ny / length, .85 / length
    light = np.array([.65, -.35, .9])
    light /= np.linalg.norm(light)
    halfway = light + np.array([0, 0, 1])
    halfway /= np.linalg.norm(halfway)
    diffuse = np.maximum(nx * light[0] + ny * light[1] + nz * light[2], 0)
    spec = np.maximum(nx * halfway[0] + ny * halfway[1] + nz * halfway[2], 0) ** 22
    aa = max(.025, 2.5 * params.scale * pxs / height)
    crease = 1 - _smoothstep(aa * .35, aa + .08, second - first)
    micro = _ink_noise((px - bounds.left()) / pxs * .65, (py - bounds.top()) / pxs * .65) - .5
    col = base * ((.38 + .72 * diffuse) * (1 - crease * .12))[..., None]
    col += (base + (1 - base) * .6) * (spec * .9 + crease * diffuse * .24)[..., None]
    return col + micro[..., None] * .035


def _shade_satin(params, px, py, bounds, time_s, pxs, base):
    height = max(bounds.height(), 1.0)
    qx = (px - bounds.left()) / height * params.scale
    qy = (py - bounds.top()) / height * params.scale
    fold = (qy + .22 * np.sin(qx * 1.65) + .09 * np.sin(qx * 3.6 + qy * .7)) * 7.5
    t = time_s * params.speed
    sheen = (.5 + .5 * np.sin(fold + t * .55)) ** 8
    soft = .63 + .17 * np.cos(fold - .65)
    period = max(2.4, 3.0 / params.scale) * pxs
    tx, ty = (px - bounds.left()) / period * 6.283185, (py - bounds.top()) / period * 6.283185
    weave = np.sin(tx + .6 * np.sin(qy * 7)) * .018 + np.sin(ty) * .012
    return base * (soft + weave)[..., None] + (base + (1 - base) * .48) * sheen[..., None] * .52


def _shade_water_surface(params, px, py, bounds, time_s, pxs, base, glass):
    x, y = px - bounds.left(), py - bounds.top()
    if glass is None:
        h, gx, gy, step = 1., 0., 0., .5
    else:
        h, step = glass.height, glass.step
        tap = step * glass.supersample
        zero = np.zeros_like(h)
        gx = _shifted(h, tap, zero) - _shifted(h, -tap, zero)
        gy = _shifted(h, zero, tap) - _shifted(h, zero, -tap)

    frequency = 11 * params.scale / max(bounds.height(), 1.0)
    qx = (x + gx * (2.6 * step)) * frequency * .30
    qy = (y + gy * (2.6 * step)) * frequency
    t = time_s * params.speed * 4.4
    swell = .43 * np.sin(.72 * qx + .42 * qy - .46 * t)
    phase = qy + .24 * qx + swell - 2.55 * t + 1.15
    cross_ripple = np.sin(-1.36 * qx + 1.83 * qy + .48 * swell - 3.58 * t)
    slope = .76 * np.sin(phase) + .24 * cross_ripple
    detail = 1 - _smoothstep(.48, 1.4, frequency * pxs)
    face = _smoothstep(-.49, .62, slope)
    crest = _smoothstep(.54, .84, slope)

    luma = base @ [.2126, .7152, .0722]
    deep = np.clip(luma + (base - luma) * 1.28, 0, 1) * .36
    sky = base * .27 + np.array([.72, .87, 1.]) * .73
    body = deep + (base * .79 - deep) * (.45 + (face - .45) * detail)[..., None]
    col = body + (sky - body) * ((.12 * face + .65 * crest) * detail)[..., None]

    grid_x, grid_y = x / pxs / 6, y / pxs / 6
    cell_x, cell_y = np.floor(grid_x), np.floor(grid_y)
    seed = _ink_hash(cell_x + 11, cell_y + 53)
    center_x = .30 + .40 * _ink_hash(cell_x + 47, cell_y + 13)
    center_y = .30 + .40 * _ink_hash(cell_x + 23, cell_y + 81)
    distance = np.hypot(_fract(grid_x) - center_x, _fract(grid_y) - center_y) * 6
    point = 1 - _smoothstep(.22, 1.24, distance)
    flash_time = time_s if params.speed > 0 else 0.
    twinkle = (.5 + .5 * np.sin(flash_time * (12 + 6 * seed) + seed * 37)) ** 3
    glint = (seed >= .78) * point * (.25 + .75 * twinkle) * crest * detail
    col += (np.array([.96, .985, 1.]) - col) * (.93 * glint)[..., None]

    if glass is not None:
        rim = _smoothstep(.43, .61, h) * (1 - _smoothstep(.63, .88, h))
        side = gy - .21 * gx
        col *= (1 - .37 * rim * _smoothstep(.025, .23, -side))[..., None]
        col += (sky - col) * (.55 * rim * _smoothstep(.025, .23, side))[..., None]
    return col


@lru_cache(maxsize=1)
def _ice_texture():
    path = Path(__file__).resolve().parents[4] / "assets/materials/flowing_ice.png"
    image = QImage(str(path))
    if image.isNull():
        raise ValueError("冰透流光纹理缺失或无法读取")
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    pointer = image.constBits()
    pointer.setsize(image.sizeInBytes())
    values = np.frombuffer(pointer, np.uint8).reshape(image.height(), image.bytesPerLine() // 4, 4)
    gray = values[:, :image.width(), 0].astype(np.float64) / 255
    gray.flags.writeable = False
    return gray


def _ice_lookup(u, v):
    image = _ice_texture()
    height, width = image.shape
    px, py = u * width - .5, v * height - .5
    ix, iy, fx, fy = np.floor(px).astype(np.int64), np.floor(py).astype(np.int64), _fract(px), _fract(py)
    def pixel(x, y):
        return image[y % height, x % width]
    low = pixel(ix, iy) * (1 - fx) + pixel(ix + 1, iy) * fx
    high = pixel(ix, iy + 1) * (1 - fx) + pixel(ix + 1, iy + 1) * fx
    return low * (1 - fy) + high * fy


def _sample_ice(u, v):
    fu, fv = _fract(u), _fract(v)
    bx = 1 - _smoothstep(0, .18, np.minimum(fu, 1 - fu))
    by = 1 - _smoothstep(0, .18, np.minimum(fv, 1 - fv))
    a, b = _ice_lookup(u, v), _ice_lookup(u + .5, v)
    c, d = _ice_lookup(u, v + .5), _ice_lookup(u + .5, v + .5)
    return (a * (1 - bx) + b * bx) * (1 - by) + (c * (1 - bx) + d * bx) * by


def _shade_flowing_ice(params, px, py, bounds, time_s, pxs, base, glass):
    height = max(bounds.height(), 1.0)
    factor = params.scale / (height * 2.8)
    u, v = (px - bounds.left()) * factor, (py - bounds.top()) * factor
    gray = _sample_ice(u, v)
    frost = _smoothstep(.50, .95, gray) * .70
    body = (base + (1 - base) * .12) * (.48 + gray * .72)[..., None]
    col = body + (1 - body) * frost[..., None]
    tap = factor * pxs
    slope = _sample_ice(u + tap * .7, v - tap * .7) - _sample_ice(u - tap * .7, v + tap * .7)
    t = time_s * params.speed
    band = (.5 + .5 * np.sin(u * 10 + v * 7 - t * .7)) ** 12
    col += (1 - col) * np.minimum(band * (.025 + np.abs(slope) * .15), .12)[..., None]
    if glass is None:
        h, hx, hy = np.ones(px.shape), np.zeros(px.shape), np.zeros(px.shape)
    else:
        h = glass.height
        step = glass.step * glass.supersample
        zero = np.zeros(px.shape)
        hx, hy = _shifted(h, step, zero) - _shifted(h, -step, zero), _shifted(h, zero, step) - _shifted(h, zero, -step)
    nx, ny = -hx * 4, -hy * 4
    inv = 1 / np.sqrt(nx * nx + ny * ny + 1)
    light = np.array([-.5, -.7, .85]); light /= np.linalg.norm(light)
    key = np.maximum((nx * light[0] + ny * light[1] + light[2]) * inv, 0)
    rim = 1 - _smoothstep(.50, .92, h)
    return col + (1 - col) * (rim * (.24 + key * .16))[..., None]


def _shade_lava_embers(params, px, py, bounds, time_s, pxs, base):
    height = max(bounds.height(), 1.0)
    qx = (px - bounds.left()) / height * (4.0 * params.scale)
    qy = (py - bounds.top()) / height * (4.0 * params.scale)
    qx, qy = (qx + _ink_noise(qx * .8 + 5, qy * .8 + 29) * 1.15,
              qy + _ink_noise(qx * .8 + 37, qy * .8 + 11) * 1.15)
    cx, cy, lx, ly = np.floor(qx), np.floor(qy), _fract(qx), _fract(qy)
    first, second = np.full_like(px, 100.0), np.full_like(px, 100.0)
    for y in (-1, 0, 1):
        for x in (-1, 0, 1):
            sx, sy = _ink_hash(cx + x + 19, cy + y + 47), _ink_hash(cx + x + 61, cy + y + 13)
            dx, dy = x + .15 + sx * .7 - lx, y + .15 + sy * .7 - ly
            dist = dx * dx + dy * dy
            second = np.where(dist < first, first, np.minimum(second, dist))
            first = np.minimum(first, dist)
    gap = np.sqrt(second) - np.sqrt(first)
    aa = 2.0 * params.scale * pxs / height
    channel = 1 - _smoothstep(.02 + aa, .12 + aa, gap)
    core = 1 - _smoothstep(.2 * aa, .03 + aa, gap)
    t = time_s * params.speed
    heat = .70 + .22 * np.sin(t * 2.2 + qx * 1.7 + qy * .8) + .08 * np.sin(t * 4.6 + qy * 3)
    brightest = float(base.max())
    tint = base / max(brightest, .001)
    hot = tint + (1 - tint) * (core * heat * .72)[..., None]
    rough = _ink_noise(qx * 7.5 + 7, qy * 7.5 + 23)
    rock = base * .045 + .012 + rough[..., None] * .035
    embers = _smoothstep(.76, .91, _ink_noise(qx * 13 + 43, qy * 13 + 3)) * .10
    glow = np.exp(-gap * 9) * .18
    return rock * (1 - channel * .75)[..., None] + hot * (channel * (.4 + .6 * heat))[..., None] + tint * ((glow + embers) * heat)[..., None]


@dataclass(frozen=True)
class GlassField:
    """Blurred glyph coverage on a render grid, as Skia's glass height map.

    ``step`` is the per-pixel gradient tap distance in layout px (each group
    keeps its own bevel, like a line and its ruby readings in Skia).
    """

    height: np.ndarray  # (rows, cols) in 0..1
    step: np.ndarray  # (rows, cols) layout px
    supersample: float


def glass_sigma(paths: Sequence[QPainterPath]) -> float:
    """Bevel blur sigma: 5% of the tallest glyph, as ``makeGlassShape``."""
    tallest = max((p.boundingRect().height() for p in paths if not p.isEmpty()), default=0.0)
    return min(max(tallest * 0.05, 0.75), 24.0) if tallest > 0 else 0.0


def _gaussian_blur(image: np.ndarray, sigma_px: float) -> np.ndarray:
    if sigma_px <= 0.0:
        return image
    radius = max(int(math.ceil(sigma_px * 3.0)), 1)
    xs = np.arange(-radius, radius + 1, dtype=np.float64)
    kernel = np.exp(-(xs * xs) / (2.0 * sigma_px * sigma_px))
    kernel /= kernel.sum()
    padded = np.pad(image, ((radius, radius), (0, 0)))
    blurred = sum(kernel[i] * padded[i:i + image.shape[0]] for i in range(kernel.size))
    padded = np.pad(blurred, ((0, 0), (radius, radius)))
    return sum(kernel[i] * padded[:, i:i + image.shape[1]] for i in range(kernel.size))


def glass_field(
    groups: Sequence[Sequence[QPainterPath]],
    area: QRectF,
    supersample: float = 1.0,
) -> Optional[GlassField]:
    """Height map for ``area``: each group (a line, a ruby reading) blurs its own glyphs."""
    ss = max(float(supersample), 0.01)
    width = max(int(math.ceil(area.width() * ss)), 1)
    height = max(int(math.ceil(area.height() * ss)), 1)
    best = np.zeros((height, width), dtype=np.float64)
    step = np.full((height, width), 0.5, dtype=np.float64)
    found = False
    for group in groups:
        paths = [p for p in group if not p.isEmpty()]
        sigma = glass_sigma(paths)
        if sigma <= 0.0:
            continue
        mask = QImage(width, height, QImage.Format.Format_Alpha8)
        mask.fill(Qt.GlobalColor.transparent)
        painter = QPainter(mask)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.scale(ss, ss)
            painter.translate(-area.left(), -area.top())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(Qt.GlobalColor.white)
            for p in paths:
                painter.drawPath(p)
        finally:
            painter.end()
        ptr = mask.constBits()
        ptr.setsize(mask.sizeInBytes())
        coverage = np.frombuffer(ptr, np.uint8).reshape(height, mask.bytesPerLine())[:, :width] / 255.0
        field = _gaussian_blur(coverage, sigma * ss)
        wins = field > best
        best = np.where(wins, field, best)
        step = np.where(wins, max(sigma * 0.5, 0.5), step)
        found = True
    return GlassField(best, step, ss) if found else None


def _shifted(field: np.ndarray, dx: np.ndarray, dy: np.ndarray) -> np.ndarray:
    """Bilinear sample of ``field`` at (col + dx, row + dy); zero outside (decal)."""
    rows, cols = field.shape
    yy, xx = np.meshgrid(np.arange(rows, dtype=np.float64), np.arange(cols, dtype=np.float64), indexing="ij")
    x = xx + dx
    y = yy + dy
    x0 = np.floor(x).astype(np.int64)
    y0 = np.floor(y).astype(np.int64)
    fx = x - x0
    fy = y - y0

    def at(r, c):
        inside = (r >= 0) & (r < rows) & (c >= 0) & (c < cols)
        return np.where(inside, field[np.clip(r, 0, rows - 1), np.clip(c, 0, cols - 1)], 0.0)

    top = at(y0, x0) * (1 - fx) + at(y0, x0 + 1) * fx
    bottom = at(y0 + 1, x0) * (1 - fx) + at(y0 + 1, x0 + 1) * fx
    return top * (1 - fy) + bottom * fy


def _shade_glass(
    params: MaterialParams,
    px: np.ndarray,
    py: np.ndarray,
    ux: np.ndarray,
    uy: np.ndarray,
    base: np.ndarray,
    base_alpha: float,
    t_abs: float,
    pxs: float,
    glass: Optional[GlassField],
) -> tuple[np.ndarray, np.ndarray]:
    frost = 1.0 if params.kind == "frosted_glass" else 0.0
    scale = params.scale
    if glass is None:
        h = np.ones(px.shape)
        hx = np.zeros(px.shape)
        hy = np.zeros(px.shape)
    else:
        h = glass.height
        d = glass.step * glass.supersample
        zero = np.zeros(px.shape)
        hx = _shifted(h, d, zero) - _shifted(h, -d, zero)
        hy = _shifted(h, zero, d) - _shifted(h, zero, -d)
    t = t_abs * params.speed
    qx = px * (scale / (34.0 * pxs))
    qy = py * (scale / (34.0 * pxs))
    amp = 0.22 * (1.0 - frost)
    wave_x = np.sin(qy * 1.3 + t * 1.9 + 1.7 * np.sin(qx * 0.7 - t * 0.8)) * amp
    wave_y = np.cos(qx * 1.1 - t * 1.5 + 1.3 * np.sin(qy * 0.9 + t * 0.6)) * amp
    nx = -hx * 4.0 + wave_x * h
    ny = -hy * 4.0 + wave_y * h
    inv = 1.0 / np.sqrt(nx * nx + ny * ny + 1.0)
    nx, ny, nz = nx * inv, ny * inv, inv
    fres = _smoothstep(0.0, 0.55, 1.0 - nz)

    ex = ux[..., 0] + nx * (0.55 - 0.25 * frost)
    ey = uy[..., 0] + ny * (0.55 - 0.25 * frost)
    sky = 0.55 + 0.45 * _smoothstep(0.85, 0.0, ey)
    bars = 0.5 + 0.5 * np.sin((ex * 1.4 - ey * 0.8) * 7.5398 - t * 0.9)
    bars = bars ** 4
    env = (sky * 0.75 + bars * 0.35)[..., None]

    body = base + (base + (1.0 - base) * 0.38 - base) * frost
    transmit = body * (0.55 + 0.45 * env)
    reflect = env + (1.0 - env) * 0.3
    col = transmit + (reflect - transmit) * (fres * 0.75)[..., None]

    lx, ly, lz = -0.5, -0.75, 0.9
    ln = math.sqrt(lx * lx + ly * ly + lz * lz)
    hx_, hy_, hz_ = lx / ln, ly / ln, lz / ln + 1.0
    hn = math.sqrt(hx_ * hx_ + hy_ * hy_ + hz_ * hz_)
    dot_h = np.maximum(nx * hx_ / hn + ny * hy_ / hn + nz * hz_ / hn, 0.0)
    spec = dot_h ** (70.0 + (14.0 - 70.0) * frost) * (1.1 + (0.45 - 1.1) * frost)
    cx, cy, cz = 0.6, 0.8, 0.5
    cn = math.sqrt(cx * cx + cy * cy + cz * cz)
    caustic = np.maximum(nx * cx / cn + ny * cy / cn + nz * cz / cn, 0.0) ** 6 * 0.35 * (1.0 - 0.5 * frost)
    rim = _smoothstep(0.62, 0.30, h) * _smoothstep(0.02, 0.18, h)
    col = col * (1.0 - 0.45 * rim)[..., None] + (spec + caustic)[..., None]
    if frost:
        grain_px = max(1.0, 1.5 * pxs / scale)
        grain = _hash21(np.floor(px / grain_px), np.floor(py / grain_px)) - 0.5
        col = col + (grain * 0.10 * frost)[..., None]
    col = np.clip(col, 0.0, 1.0)
    clear = 0.30 + (0.62 - 0.30) * frost
    alpha = clear + (0.92 - clear) * fres + 0.35 * rim
    alpha = np.clip(alpha + spec * 0.8 + caustic * 0.4, 0.0, 1.0) * base_alpha
    return col, alpha[..., None]


def _shade(
    params: MaterialParams,
    px: np.ndarray,
    py: np.ndarray,
    bounds: QRectF,
    time_s: float,
    px_scale: float,
    glass: Optional[GlassField] = None,
):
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

    if params.kind in GLASS_MATERIAL_KINDS:
        return _shade_glass(params, px, py, ux, uy, base, alpha, t, pxs, glass)
    if params.kind == "inverse_grunge":
        gx = (px - bounds.left()) / (24.0 * pxs)
        gy = (py - bounds.top()) / (24.0 * pxs)
        mask = _ink_wear(gx, gy, params.size, scale, pxs)[..., None]
        spot = params.spot_rgba or tuple(255 - v for v in params.rgba[:3]) + (params.rgba[3],)
        spot_rgb, spot_alpha = np.array(spot[:3], dtype=np.float64) / 255.0, spot[3] / 255.0
        premul = base * alpha * (1.0 - mask) + spot_rgb * spot_alpha * mask
        alpha = alpha + (spot_alpha - alpha) * mask
        col = np.divide(premul, alpha, out=np.zeros_like(premul), where=alpha > 0)
    elif params.kind == "crumpled_foil":
        col = _shade_foil(params, px, py, bounds, t, pxs, base)
    elif params.kind == "satin":
        col = _shade_satin(params, px, py, bounds, t, pxs, base)
    elif params.kind == "flowing_ice":
        col = _shade_flowing_ice(params, px, py, bounds, t, pxs, base, glass)
    elif params.kind == "water_surface":
        col = _shade_water_surface(params, px, py, bounds, t, pxs, base, glass)
    elif params.kind == "lava_embers":
        col = _shade_lava_embers(params, px, py, bounds, t, pxs, base)
    elif params.kind == "iridescent":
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
        d_sheen = (diag - sweep) * (6.5 * scale)
        sheen = np.exp(-(d_sheen * d_sheen)) * (0.72 if speed > 0.001 else 0.45)
        dark = base * 0.24 + np.array([0.05, 0.07, 0.10])
        bright = base + (1.0 - base) * 0.40
        level = np.clip(env + brush, 0.0, 1.0)
        mid = base + (bright - base) * 0.35
        col = dark + (mid - dark) * level
        highlight = base + (1.0 - base) * 0.55
        col = col + highlight * (ridge * 0.30 + sheen * 0.55)
    return np.clip(col, 0.0, 1.0), alpha


def render_material_image(
    params: MaterialParams,
    *,
    bounds: QRectF,
    area: QRectF,
    time_s: float,
    px_scale: float = 1.0,
    supersample: float = 1.0,
    glass: Optional[GlassField] = None,
) -> QImage:
    """Shade ``area`` (layout px) into a premultiplied image of ``area * supersample`` pixels.

    ``bounds`` anchors the shader's ink domain. Original gradient-like materials
    clamp uv to 0..1; foil, satin, ice, water and lava continue their local texture
    outside the box, matching Skia on outlines. Glass kinds read ``glass``
    (from :func:`glass_field` on the same ``area`` and ``supersample``); without
    it they render flat glass, as Skia does for paints with no outline.
    """
    ss = max(float(supersample), 0.01)
    width = max(int(math.ceil(area.width() * ss)), 1)
    height = max(int(math.ceil(area.height() * ss)), 1)
    xs = area.left() + (np.arange(width, dtype=np.float64) + 0.5) / ss
    ys = area.top() + (np.arange(height, dtype=np.float64) + 0.5) / ss
    px, py = np.meshgrid(xs, ys)
    col, alpha = _shade(params, px, py, bounds, time_s, px_scale, glass)
    out = np.empty((height, width, 4), dtype=np.uint8)
    premul = np.clip(col * alpha * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
    # Format_ARGB32_Premultiplied is BGRA in memory on little-endian hosts.
    out[..., 0] = premul[..., 2]
    out[..., 1] = premul[..., 1]
    out[..., 2] = premul[..., 0]
    alpha_plane = np.broadcast_to(np.asarray(alpha, dtype=np.float64), (height, width, 1))[..., 0]
    out[..., 3] = np.clip(alpha_plane * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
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
    glass_groups: Sequence[Sequence[QPainterPath]] = (),
    glass_key: object = None,
) -> QBrush:
    """A textured brush that paints ``fill``'s material across ``bounds``.

    ``margin`` extends the shaded area so outlines wider than the ink box keep
    the clamped edge colors instead of a repeated tile.  Glass kinds bevel the
    ``glass_groups`` outlines; ``glass_key`` identifies them for the cache.
    """
    params = material_params(fill)
    t = representative_time_s(params) if time_s is None else float(time_s)
    if params.kind in STATIC_MATERIAL_KINDS:
        t = 0.0
    pad = max(float(margin), 0.0) + 2.0
    area = bounds.adjusted(-pad, -pad, pad, pad)
    is_glass = params.kind in SHAPED_MATERIAL_KINDS
    if is_glass and glass_groups:
        # Cover every glyph the brush may paint, plus the bevel's blur reach.
        for group in glass_groups:
            for p in group:
                if not p.isEmpty():
                    area = area.united(p.boundingRect().adjusted(-pad, -pad, pad, pad))
    key = (
        glass_key if is_glass else None,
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
        glass=glass_field(glass_groups, area, supersample) if is_glass and glass_groups else None,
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
