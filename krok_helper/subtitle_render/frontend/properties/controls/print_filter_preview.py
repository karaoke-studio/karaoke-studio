"""Small software thumbnails for the Skia print filters (no sidecar required)."""
from __future__ import annotations

import numpy as np
from PyQt6.QtGui import QImage

PRINT_FILTER_KINDS = frozenset({'ink_bleed', 'risograph', 'pixel_dither'})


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
    elif kind == 'risograph':
        offset = (.5+5*detail)*scale
        warm, cool = sample(x+offset, y-offset*.35), sample(x-offset*.65, y+offset*.5)
        grain = paper(x/max(scale*1.1, .25), y/max(scale*1.1, .25))
        fibre = paper(x/max(scale*5, 1), y/max(scale, .25))
        rgb = pixels[..., :3] / np.maximum(pixels[..., 3:], .001)
        luma = rgb @ np.array([.2126, .7152, .0722])
        tone = np.floor(np.clip(luma+(grain-.5)*.18, 0, .999)*3).astype(int)
        palette = np.array([[.12, .16, .27], [.78, .24, .20], [.82, .63, .32]])
        alpha = pixels[..., 3] * np.where(grain < .055, .36, .88+fibre*.12)
        printed = np.concatenate([palette[tone]*alpha[..., None], alpha[..., None]], axis=-1)
        wa, ca = warm[..., 3]*(.34*(.75+grain*.25)), cool[..., 3]*(.38*(.75+fibre*.25))
        under = np.concatenate([palette[1]*wa[..., None], wa[..., None]], axis=-1)
        under = np.concatenate([palette[0]*ca[..., None], ca[..., None]], axis=-1) + under*(1-ca[..., None])
        printed += under*(1-printed[..., 3:])
        result = pixels*(1-strength) + printed*strength
    else:
        size = max(1, int(np.floor(1+strength*(3+24*detail)*scale)))
        block = sample((np.floor(x/size)+.5)*size, (np.floor(y/size)+.5)*size)
        dot_x, dot_y = np.floor(x/scale+.001) % 4, np.floor(y/scale+.001) % 4
        def bayer(px, py):
            return np.where(py < 1, np.where(px < 1, 0, 2), np.where(px < 1, 3, 1))
        threshold = (4*bayer(dot_x % 2, dot_y % 2)+bayer(np.floor(dot_x/2), np.floor(dot_y/2))+.5)/16
        rgb = block[..., :3]/np.maximum(block[..., 3:], .001)
        rgb = np.floor(np.clip(rgb, 0, 1)*3+threshold[..., None])/3
        quantized = np.concatenate([rgb*block[..., 3:], block[..., 3:]], axis=-1)
        result = pixels*(1-strength)+quantized*strength
    rgba = np.ascontiguousarray(np.rint(np.clip(result, 0, 1)*255), dtype=np.uint8)
    out = QImage(rgba.data, src.width(), src.height(), rgba.strides[0], QImage.Format.Format_RGBA8888_Premultiplied).copy()
    out.setDevicePixelRatio(image.devicePixelRatio())
    return out
