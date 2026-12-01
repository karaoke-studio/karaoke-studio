"""属性面板的光学滤镜小图；直接处理样例字形的预乘 RGBA。"""
from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageFilter
from PyQt6.QtGui import QImage

OPTICAL_FILTER_KINDS = frozenset({"directional_blur", "starburst"})


def _bilinear_weights(dx: float, dy: float):
    """把亚像素采样位置拆成四个相邻像素和各自的权重。"""
    x, y = math.floor(dx), math.floor(dy)
    fx, fy = dx - x, dy - y
    for px, wx in ((x, 1 - fx), (x + 1, fx)):
        for py, wy in ((y, 1 - fy), (y + 1, fy)):
            if wx * wy > 0:
                yield px, py, wx * wy


def _directional_blur(src: np.ndarray, strength: float, detail: float, scale: float) -> np.ndarray:
    """沿拖尾轴双向采样，合并重复采样点以降低每次刷新小图的开销。"""
    angle = math.pi * detail
    dx = math.cos(angle) * strength * scale
    dy = math.sin(angle) * strength * scale
    offsets: dict[tuple[int, int], float] = {}
    for i in range(-16, 17):
        weight = (1 - abs(i) / 32) / 24.5
        for x, y, portion in _bilinear_weights(i * dx, i * dy):
            offsets[x, y] = offsets.get((x, y), 0.0) + weight * portion
    margin = math.ceil(16 * strength * scale) + 1
    padded = np.pad(src, ((margin, margin), (margin, margin), (0, 0)))
    height, width = src.shape[:2]
    result = np.zeros_like(src)
    for (x, y), weight in offsets.items():
        top, left = margin + y, margin + x
        result += padded[top:top + height, left:left + width] * weight
    return result


def _smoothstep(start: float, end: float, value: np.ndarray) -> np.ndarray:
    """按原生着色器的平滑曲线衰减阈值边缘。"""
    t = np.clip((value - start) / (end - start), 0, 1)
    return t * t * (3 - 2 * t)


def _starburst(src: np.ndarray, strength: float, detail: float, scale: float, twinkle_ms: int | None) -> np.ndarray:
    """找到局部亮点，再沿两个轴独立扩散光束，只向原像素的透明部分补光。"""
    luma = src[..., :3] @ np.array([.2126, .7152, .0722], dtype=np.float32)
    height, width = luma.shape
    radius = 3.5 * scale
    diagonal = radius / math.sqrt(2)
    margin = math.ceil(radius) + 1
    padded = np.pad(luma, margin)
    around = np.zeros_like(luma)
    for dx, dy in ((radius, 0), (0, radius), (diagonal, diagonal), (diagonal, -diagonal)):
        for sign in (-1, 1):
            neighbor = np.zeros_like(luma)
            for x, y, weight in _bilinear_weights(sign * dx, sign * dy):
                top, left = margin + y, margin + x
                neighbor += padded[top:top + height, left:left + width] * weight
            np.maximum(around, neighbor, out=around)

    # 紧凑高光直接成星；大面积的白描边只允许固定稀疏位置起芒，暂停或拖动时位置稳定。
    y, x = np.ogrid[:height, :width]
    x, y = (x + .5) / scale, (y + .5) / scale
    cx, cy = np.floor(x / 131), np.floor(y / 91)
    sx = 31 + (37 * cx + 17 * cy) % 68
    sy = 22 + (23 * cx + 13 * cy) % 46
    distance = np.hypot(x % 131 - sx, y % 91 - sy)
    site = 1 - _smoothstep(1.8, 4.2, distance)
    seed = _smoothstep(.68, .92, luma) * np.maximum(_smoothstep(.32, .64, luma - around), site)

    if twinkle_ms is not None:
        phase = (twinkle_ms % 1600 / 1600 + .0063 * x + .0091 * y) % 1
        pulse = 1 - np.abs(2 * phase - 1)
        seed *= .16 + .84 * _smoothstep(0, 1, pulse)

    # 单轴高斯扩散保留细长的四芒；补透明边以免贴边亮点被 Pillow 重复采样。
    extent = 8 + 26 * detail
    sigma = extent * scale
    border = math.ceil(3 * sigma) + 1
    rgb = np.rint(src[..., :3] * seed[..., None] * 255).astype(np.uint8)
    light_image = Image.fromarray(np.pad(rgb, ((border, border), (border, border), (0, 0))))
    horizontal = np.asarray(light_image.filter(ImageFilter.GaussianBlur((sigma, 0))))
    vertical = np.asarray(light_image.filter(ImageFilter.GaussianBlur((0, sigma))))
    light = np.maximum(horizontal, vertical)[border:border + height, border:border + width]
    # 长芒补偿扩散亮度，并平滑压住强光，避免峰值截白或彩色高光偏色。
    energy = light * (strength * (3 + .90 * extent) / 255)
    light = energy / (1 + energy.max(axis=2, keepdims=True))
    rays = np.dstack((light, light.max(axis=2)))
    return src + rays * (1 - src[..., 3:])


def render_optical_preview(image: QImage, kind: str, strength: float, detail: float, scale: float,
                           *, twinkle_ms: int | None = None) -> QImage:
    """按原生参数绘制悬浮示例，零强度保留原图与设备像素比。"""
    if kind not in OPTICAL_FILTER_KINDS or strength <= 0 or image.isNull():
        return image
    fmt = QImage.Format.Format_RGBA8888_Premultiplied
    src = image.convertToFormat(fmt)
    rows = np.frombuffer(src.constBits().asstring(src.sizeInBytes()), dtype=np.uint8)
    pixels = rows.reshape(src.height(), src.bytesPerLine())[:, :src.width() * 4]
    rgba = pixels.reshape(src.height(), src.width(), 4).astype(np.float32) / 255
    strength, detail, scale = min(strength, 1), max(0, min(detail, 1)), max(scale, .25)
    if kind == "starburst":
        result = _starburst(rgba, strength, detail, scale, twinkle_ms)
    else:
        result = _directional_blur(rgba, strength, detail, scale)
    data = np.ascontiguousarray(np.rint(np.clip(result, 0, 1) * 255), dtype=np.uint8)
    output = QImage(data.data, src.width(), src.height(), data.strides[0], fmt).copy()
    output.setDevicePixelRatio(image.devicePixelRatio())
    return output
