"""按 Skia 滤镜的位移场绘制属性面板样片。"""
from __future__ import annotations

import math

import numpy as np
from PyQt6.QtGui import QImage


def _lattice_vectors() -> np.ndarray:
    """预计算原生着色器的周期格点向量，避免每帧为每个像素重复计算哈希。"""
    y, x = np.indices((256, 256), dtype=np.int32)
    n = np.stack(((37 * x + 17 * y) % 256, (13 * x + 43 * y) % 256), axis=-1)
    xy, yx = np.stack((x, y), axis=-1), np.stack((y, x), axis=-1)
    n = (n * n * 17 + xy * 29 + yx * 43) % 256
    n = (n * 47 + (n // 8) * 31 + yx * 11) % 256
    return n.astype(np.float32) * (2 / 255) - 1


_VECTORS = _lattice_vectors()


def _noise(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """在相邻格点之间平滑插值，让字幕回拖到同一时刻仍显示同一形态。"""
    ix, iy = np.floor(x).astype(np.int32), np.floor(y).astype(np.int32)
    fx, fy = x - ix.astype(np.float32), y - iy.astype(np.float32)
    wx = (fx * fx * (3 - 2 * fx))[..., None]
    wy = (fy * fy * (3 - 2 * fy))[..., None]
    x0, x1, y0, y1 = ix % 256, (ix + 1) % 256, iy % 256, (iy + 1) % 256
    top = (1 - wx) * _VECTORS[y0, x0] + wx * _VECTORS[y0, x1]
    bottom = (1 - wx) * _VECTORS[y1, x0] + wx * _VECTORS[y1, x1]
    return (1 - wy) * top + wy * bottom


def render_turbulence_preview(image: QImage, preset: str, strength: float, detail: float,
                              scale: float, time_ms: float) -> QImage:
    """同时平移字形、注音及扫色的预乘 RGBA，以透明像素填充边缘采样区。"""
    if image.isNull() or strength <= 0:
        return image
    fmt = QImage.Format.Format_RGBA8888_Premultiplied
    src = image.convertToFormat(fmt)
    width, height = src.width(), src.height()
    raw = np.frombuffer(src.constBits().asstring(src.sizeInBytes()), np.uint8)
    pixels = raw.reshape(height, src.bytesPerLine())[:, :width * 4].reshape(height, width, 4)
    x = np.arange(width, dtype=np.float32)[None, :]
    y = np.arange(height, dtype=np.float32)[:, None]
    cell = (18 + 56 * detail) * scale
    qx, qy = (x + .5) / cell, (y + .5) / cell
    sec = time_ms * .001
    amp = 16 * strength * scale
    if preset == "heat_haze":
        # 将扰动区纵向拉长并向上推移，文字主要在热流经过处左右折动。
        qx, qy = qx * 1.9, qy * .56
        broad = _noise(qx + .08 * sec, qy + .86 * sec)
        fine = _noise(qx * 2.17 + 19 - .12 * sec, qy * 2.17 + 47 + 1.43 * sec)
        amp_y = amp * .18
    else:
        broad = _noise(qx + .57 * sec, qy - .19 * sec)
        fine = _noise(qx * 2.17 + 19 - .29 * sec, qy * 2.17 + 47 + .73 * sec)
        amp_y = amp
    field = .74 * broad + .26 * fine
    margin = math.ceil(amp) + 1
    padded = np.pad(pixels, ((margin, margin), (margin, margin), (0, 0)))
    sx, sy = x + field[..., 0] * amp + margin, y + field[..., 1] * amp_y + margin
    ix, iy = sx.astype(np.int32), sy.astype(np.int32)
    fx, fy = (sx - ix.astype(np.float32))[..., None], (sy - iy.astype(np.float32))[..., None]
    top = (1 - fx) * padded[iy, ix] + fx * padded[iy, ix + 1]
    bottom = (1 - fx) * padded[iy + 1, ix] + fx * padded[iy + 1, ix + 1]
    data = np.rint((1 - fy) * top + fy * bottom).astype(np.uint8)
    frame = QImage(data.data, width, height, data.strides[0], fmt).copy()
    frame.setDevicePixelRatio(image.devicePixelRatio())
    return frame
