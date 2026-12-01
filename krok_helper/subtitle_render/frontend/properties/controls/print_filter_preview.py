"""Small software thumbnails for the Skia print filters (no sidecar required)."""
from __future__ import annotations

import numpy as np
from PyQt6.QtGui import QImage

PRINT_FILTER_KINDS = frozenset({'ink_bleed', 'line_boil'})


def render_print_preview(image: QImage, kind: str, strength: float, detail: float, scale: float,
                         t_ms: float = 0) -> QImage:
    """Use fixed paper coordinates so paused hover previews never flicker."""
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

    if kind == "line_boil":
        # 与原生程序共用三种空间笔触及行内换帧周期。一次采样只补足缺少的覆盖率。
        hold_ms = int(np.floor(300 - 200 * detail + .5))
        pose = (max(0, int(t_ms)) // hold_ms % 3) / 3

        def stroke_wave(position):
            t = np.abs((position % 1) * 2 - 1)
            return t * t * (3 - 2 * t) * 2 - 1

        dx = stroke_wave((x * .027 + y * .041) / scale + pose)
        dy = stroke_wave((-x * .037 + y * .022) / scale - pose + .21)
        amp = 2.75 * strength * scale
        donor = sample(x + dx * amp, y + dy * amp)
        extra = np.maximum(0., donor[..., 3:] - pixels[..., 3:])
        # 原像素有墨迹时还须在反向找到透明背景，避免半透明扫色产生一条假的轮廓。
        back_x = np.floor(x - dx * amp).astype(int)
        back_y = np.floor(y - dy * amp).astype(int)
        valid = (back_x >= 0) & (back_x < src.width()) & (back_y >= 0) & (back_y < src.height())
        covered = np.zeros_like(valid)
        covered[valid] = pixels[back_y[valid], back_x[valid], 3] > 0
        extra[covered & (pixels[..., 3] > 0)] = 0
        result = pixels + donor * (extra / np.maximum(donor[..., 3:], 1e-8))
    else:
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
    rgba = np.ascontiguousarray(np.rint(np.clip(result, 0, 1)*255), dtype=np.uint8)
    out = QImage(rgba.data, src.width(), src.height(), rgba.strides[0], QImage.Format.Format_RGBA8888_Premultiplied).copy()
    out.setDevicePixelRatio(image.devicePixelRatio())
    return out
