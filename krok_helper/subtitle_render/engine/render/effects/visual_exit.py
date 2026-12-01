"""整行入退场的 QPainter 实现，供旧后端和属性菜单样片共用。"""
from __future__ import annotations

import math

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QImage, QPainter, QPainterPath, QPixmap

from krok_helper.subtitle_render.domain.timing import resolved_wind_direction


def entry_reverse_phase(t_ms: int, display_start: int, song_start: int, duration: int) -> float:
    """返回共用退场算法的反向相位。首音开始或无预留时间时显示完整字形。"""
    end = min(song_start, display_start + duration)
    if end <= display_start or t_ms >= end:
        return 0.0
    if t_ms <= display_start:
        return 1.0
    return (end - t_ms) / (end - display_start)


def exit_progress(t_ms: int, song_end: int, display_end: int, duration: int) -> float:
    """在最后一个音结束后开始；自动窗口被缩短时仍在显示终点完成退场。"""
    start = max(song_end, display_end - duration)
    if duration <= 0 or t_ms < start:
        return 0.0
    if t_ms >= display_end:
        return 1.0
    return (t_ms - start) / (display_end - start)


def _rank(x, y, salt):
    """固定二维格点哈希，暂停、乱序取帧和导出都使用同一个图案。"""
    index = (x * 0x9E3779B1 ^ y * 0x85EBCA6B) & 0xFFFFFFFF
    n = (index * 0x85EBCA77 + salt * 0xC2B2AE3D) & 0xFFFFFFFF
    n ^= n >> 15
    n = (n * 0x2545F491) & 0xFFFFFFFF
    return ((n ^ (n >> 13)) & 0xFFFFFF) / 0x1000000


def _burn_hash(x, y):
    """镜像 SkSL 中可以直接用浮点精确求值的燃烧格点。"""
    x, y = x % 256, y % 256
    n = (x * 37 + y * 17) % 256
    n = (n * n * 17 + x * 29 + y * 43) % 256
    return (n * 47 + (n // 8) * 31) % 256 / 255


def _noise(x, y, grid):
    """平滑相邻格点，生成连续的燃烧前沿。"""
    x, y = x / grid, y / grid
    ix, iy = x.astype(np.int32), y.astype(np.int32)
    fx, fy = x - ix, y - iy
    fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    a = _burn_hash(ix, iy) * (1 - fx) + _burn_hash(ix + 1, iy) * fx
    b = _burn_hash(ix, iy + 1) * (1 - fx) + _burn_hash(ix + 1, iy + 1) * fx
    return a * (1 - fy) + b * fy


def _draw_pixels(painter, rgba, dx=0, dy=0):
    """在数组存活期间将预乘 RGBA 合成到原设备。"""
    pixels = np.ascontiguousarray(rgba, dtype=np.uint8)
    image = QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.strides[0],
                   QImage.Format.Format_RGBA8888_Premultiplied)
    painter.drawImage(QPointF(dx, dy), image)


def _draw_wind(painter, rgba, phase, em, direction):
    """逐列剥离源字形的小块，在下风侧继续绘制这些原色碎屑。"""
    h, w = rgba.shape[:2]
    y, x = np.nonzero(rgba[..., 3])
    grid = max(2, round(em * .055))
    cx, cy = x // grid, y // grid
    rank = _rank(cx, cy, 37)
    vertical = direction in ('up', 'down')
    sign = -1 if direction in ('up', 'left') else 1
    coord, length = (cy * grid, h) if vertical else (cx * grid, w)
    if sign < 0:
        coord = length - 1 - coord
    release = .66 * np.clip((coord + grid * .5) / max(length, 1), 0, 1) + .11 * rank
    travel = np.clip((phase - release) / .23, 0, 1)
    drift = sign * travel * travel * em * (.55 + .65 * rank)
    lift = em * travel * (.44 * _rank(cx, cy, 83) - .30)
    ox, oy = (lift, drift) if vertical else (drift, lift)
    ox -= (x - (cx + .5) * grid) * (.62 * travel)
    oy -= (y - (cy + .5) * grid) * (.62 * travel)
    # 边缘外的留白容纳飞出的碎屑。已淡出的像素不能盖掉尚未剥离的笔画。
    pad = int(math.ceil(1.3 * em)) + 2
    opacity = 1 - travel * travel
    keep = opacity > .005
    shifted_x = x[keep] + np.rint(ox[keep]).astype(int) + pad
    shifted_y = y[keep] + np.rint(oy[keep]).astype(int) + pad
    result = np.zeros((h + pad * 2, w + pad * 2, 4), np.uint8)
    result[shifted_y, shifted_x] = rgba[y[keep], x[keep]] * opacity[keep, None]
    _draw_pixels(painter, result, -pad, -pad)


def _draw_burn(painter, rgba, phase, em, direction):
    """炭色和窄亮边沿不规则前沿行进，已烧过的字形变为透明。"""
    h, w = rgba.shape[:2]
    y, x = np.ogrid[:h, :w]
    axis, length = (y, h) if direction in ('up', 'down') else (x, w)
    if direction in ('up', 'left'):
        axis = length - 1 - axis
    front = phase * (length + em) - .5 * em
    irregular = .28 * (_noise(x, y, .40 * em) - .5) + .075 * (_noise(x, y, .105 * em) - .5)
    distance = axis + .5 - front + irregular * em
    def smooth(lo, hi):
        f = np.clip((distance - lo) / (hi - lo), 0, 1)
        return f * f * (3 - 2 * f)
    char = 1 - smooth(.043 * em, max(1.5, .112 * em))
    heat = 1 - smooth(.012 * em, max(1.1, .052 * em))
    alpha = rgba[..., 3:4].astype(np.float32) / 255
    hot = np.array((255, 74, 9)) + heat[..., None] ** 2 * (0, 156, 101)
    rgb = rgba[..., :3] * (1 - char[..., None]) + alpha * char[..., None] * (46, 14, 6)
    rgb = rgb * (1 - heat[..., None]) + alpha * heat[..., None] * hot
    coverage = smooth(-.65, .65)[..., None]
    result = np.empty_like(rgba)
    result[..., :3] = rgb * coverage
    result[..., 3:] = rgba[..., 3:] * coverage
    _draw_pixels(painter, result)


def _draw_crystal(painter, image, rgba, phase, em):
    """相邻三角片共用顶点；先打开裂缝，再让带原笔画的碎片转动下坠。"""
    h, w = rgba.shape[:2]
    grid = max(2, em * .38, math.sqrt(w * h / 20000))
    columns, rows = math.ceil(w / grid), math.ceil(h / grid)
    opening = min(1., phase / .18)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    original_opacity = painter.opacity()
    def vertex(i, j):
        jitter_x = .58 * (_rank(i, j, 19) - .5) if 0 < i < columns else 0.
        jitter_y = .58 * (_rank(i, j, 23) - .5) if 0 < j < rows else 0.
        return QPointF((i + jitter_x) * w / columns, (j + jitter_y) * h / rows)

    for j in range(rows):
        for i in range(columns):
            a, b = vertex(i, j), vertex(i + 1, j)
            c, d = vertex(i + 1, j + 1), vertex(i, j + 1)
            triangles = ((a, b, c), (a, c, d)) if _rank(i, j, 29) < .5 else ((b, c, d), (b, d, a))
            for k, (p0, p1, p2) in enumerate(triangles):
                face = QPainterPath()
                face.moveTo(p0)
                face.lineTo(p1)
                face.lineTo(p2)
                face.closeSubpath()
                box = face.boundingRect().intersected(QRectF(0, 0, w, h))
                if box.isEmpty():
                    continue
                ibox = box.toAlignedRect()
                if not rgba[ibox.top():ibox.bottom()+1, ibox.left():ibox.right()+1, 3].any():
                    continue
                center = (p0 + p1 + p2) / 3
                dx = (center.x() - .5 * w) / max(1., .5 * w)
                dy = (center.y() - .5 * h) / max(1., .5 * h)
                rank = _rank(2 * i + k, j, 43)
                move = min(1., max(0., (phase - .12 - .13 * rank) / .75))
                fade = min(1., max(0., (phase - .57 - .10 * rank) / (.43 - .10 * rank)))
                scale = 1 - .10 * opening - .21 * move
                painter.save()
                painter.setOpacity(original_opacity * (1 - fade))
                painter.translate(center.x() + em * move * (.72 * dx + .54 * (_rank(2*i + k, j, 47) - .5)),
                                  center.y() + em * move * (.47 * dy + .40 * (rank - .5) + .72 * move))
                painter.rotate(math.degrees((rank - .5) * 1.8 * move))
                painter.scale(scale, scale)
                painter.translate(-center)
                painter.setClipPath(face, Qt.ClipOperation.IntersectClip)
                painter.drawImage(box, image, box)
                painter.restore()
    painter.setOpacity(original_opacity)


def paint_visual_exit_layer(painter, draw, kind, phase, font_px, vertical=False, direction=None, *, is_entry=False):
    """先画透明字幕层再处理实际墨迹；透明区域、描边、注音与原有扫色统一合成。"""
    if phase <= 0:
        draw(painter)
        return
    if phase >= 1:
        return
    device = painter.device()
    dpr = device.devicePixelRatioF()
    factor = 1 if isinstance(device, (QImage, QPixmap)) else dpr
    fmt = QImage.Format.Format_RGBA8888_Premultiplied
    layer = QImage(round(device.width() * factor), round(device.height() * factor), fmt)
    layer.setDevicePixelRatio(dpr)
    layer.fill(0)
    inner = QPainter(layer)
    try:
        inner.setRenderHints(painter.renderHints())
        inner.setTransform(painter.transform())
        draw(inner)
    finally:
        inner.end()
    bits = layer.constBits()
    bits.setsize(layer.sizeInBytes())
    pixels = np.frombuffer(bits, np.uint8).reshape(layer.height(), layer.bytesPerLine())
    pixels = pixels[:, :layer.width() * 4].reshape(layer.height(), layer.width(), 4)
    ys, xs = np.nonzero(pixels[..., 3])
    if not ys.size:
        return
    left, top, right, bottom = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    rgba = pixels[top:bottom, left:right]
    transform = painter.transform()
    em = max(3., font_px * dpr * math.hypot(transform.m11(), transform.m12()))
    painter.save()
    try:
        painter.resetTransform()
        painter.scale(1 / dpr, 1 / dpr)
        painter.translate(left, top)
        if kind == 'digital_dissolve':
            y, x = np.ogrid[:rgba.shape[0], :rgba.shape[1]]
            block = max(2, round(em * .10))
            visible = _rank(x // block, y // block, 37) > phase
            _draw_pixels(painter, rgba * visible[..., None])
        elif kind in ('burn_erosion', 'wind_dissolve'):
            # 参数描述锋面的实际行进方向。入场倒放的是消散相位，其内部扫描轴要反向。
            default = 'right' if is_entry else 'writing'
            sweep = resolved_wind_direction(direction if direction is not None else default, vertical)
            if is_entry:
                sweep = {'left': 'right', 'right': 'left', 'up': 'down', 'down': 'up'}[sweep]
            if kind == 'burn_erosion':
                _draw_burn(painter, rgba, phase, em, sweep)
            else:
                _draw_wind(painter, rgba, phase, em, sweep)
        elif kind == 'crystal_shatter':
            cropped = layer.copy(left, top, right - left, bottom - top)
            cropped.setDevicePixelRatio(1.)
            _draw_crystal(painter, cropped, rgba, phase, em)
    finally:
        painter.restore()
