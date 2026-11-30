"""Small software thumbnails for the Skia print filters (no sidecar required)."""
from __future__ import annotations

import numpy as np
from PyQt6.QtGui import QImage

PRINT_FILTER_KINDS = frozenset({'ink_bleed', 'pixel_dither'})


def render_print_preview(image: QImage, kind: str, strength: float, detail: float, scale: float) -> QImage:
    """Use fixed paper/pixel coordinates so paused hover previews never flicker."""
    if kind not in PRINT_FILTER_KINDS or strength <= 0:
        return image
    src = image.convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)
    raw = src.constBits().asstring(src.sizeInBytes())
    pixels = np.frombuffer(raw, np.uint8).reshape(src.height(), src.bytesPerLine())[:, :src.width() * 4]
    pixels = pixels.reshape(src.height(), src.width(), 4).astype(float) / 255
    yy, xx = np.mgrid[:src.height(), :src.width()]
    x, y = xx + .5, yy + .5
    strength, detail, scale = np.clip(strength, 0, 1), np.clip(detail, 0, 1), max(scale, .25)

    def sample(sx, sy):
        sx, sy = sx - .5, sy - .5
        left, top = np.floor(sx).astype(int), np.floor(sy).astype(int)
        fx, fy = (sx - left)[..., None], (sy - top)[..., None]
        result = np.zeros_like(pixels)
        for dx, dy, weight in [(0, 0, (1-fx)*(1-fy)), (1, 0, fx*(1-fy)),
                                (0, 1, (1-fx)*fy), (1, 1, fx*fy)]:
            px, py = left + dx, top + dy
            valid = (px >= 0) & (px < src.width()) & (py >= 0) & (py < src.height())
            result[valid] += pixels[py[valid], px[valid]] * weight[valid]
        return result

    def paper(px, py):
        return ((np.floor(px+.001)*13 + np.floor(py+.001)*37) % 101 * 17) % 101 / 100

    if kind == 'ink_bleed':
        grain = paper(x / (scale*(1+detail*2)), y / (scale*(1+detail*2)))
        radius = strength*(2+7*detail)*scale*(.25+.75*grain)
        ink = np.zeros_like(pixels)
        for dx, dy in [(1, 0), (-1, 0), (0, 1), (0, -1),
                       (.7071, .7071), (-.7071, .7071), (.7071, -.7071), (-.7071, -.7071)]:
            tap = sample(x+dx*radius, y+dy*radius)
            take = tap[..., 3] > ink[..., 3]
            ink[take] = tap[take]
        ink[..., :3] *= .58
        ink *= (strength*(.18+.5*grain))[..., None]
        result = pixels + ink*(1-pixels[..., 3:])
    else:
        # Keep the saved pixel_dither key while rendering the same RGB555 art as Skia.
        size = max(1, int(np.floor(1+strength*(1+9*detail)*scale)))
        block = sample((np.floor(x/size)+.5)*size, (np.floor(y/size)+.5)*size)
        rgb = block[..., :3]/np.maximum(block[..., 3:], .001)
        rgb = np.floor(np.clip(rgb, 0, 1)*31+.5)/31
        quantized = np.concatenate([rgb*block[..., 3:], block[..., 3:]], axis=-1)
        result = pixels*(1-strength)+quantized*strength
    rgba = np.ascontiguousarray(np.rint(np.clip(result, 0, 1)*255), dtype=np.uint8)
    out = QImage(rgba.data, src.width(), src.height(), rgba.strides[0], QImage.Format.Format_RGBA8888_Premultiplied).copy()
    out.setDevicePixelRatio(image.devicePixelRatio())
    return out
