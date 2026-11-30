"""Qt 字幕绘制和菜单样片共用的局部鼓起采样，与 Skia 锋面着色器使用同一曲线。"""

import math

import numpy as np
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QImage, QPainter, QPainterPath


def paint_energy_pulse(painter, draw, ink, front, width, vertical=False):
    """原样绘制波峰外的文字，只在锋面附近的小块透明图层内按笔画中心逆向采样。"""
    thickness = ink.width() if vertical else ink.height()
    if thickness <= 0 or width <= 0:
        draw(painter)
        return
    center = ink.center().x() if vertical else ink.center().y()
    radius = max(1.0, width, thickness * .24)
    cross_radius = max(1.0, thickness * .7)
    area = (QRectF(center - cross_radius, front - radius, 2 * cross_radius, 2 * radius)
            if vertical else QRectF(front - radius, center - cross_radius, 2 * radius, 2 * cross_radius))
    area = QRectF(area.toAlignedRect())
    # 外部只画一次；裁剪与变换保留在调用方的逻辑坐标系内（包括偏移、DPR 和预览缩放）。
    region = QPainterPath()
    region.addRect(area)
    outside = QPainterPath()
    device = painter.device()
    matrix = painter.deviceTransform()
    inverse, valid = matrix.inverted()
    if not valid:
        draw(painter)
        return
    outside.addRect(inverse.mapRect(QRectF(0, 0, device.width(), device.height())).adjusted(-2, -2, 2, 2))
    painter.save()
    try:
        painter.setClipPath(outside.subtracted(region), Qt.ClipOperation.IntersectClip)
        draw(painter)
    finally:
        painter.restore()
    scale = max(.25, math.hypot(matrix.m11(), matrix.m12()), math.hypot(matrix.m21(), matrix.m22()))
    fmt = QImage.Format.Format_RGBA8888_Premultiplied
    image = QImage(math.ceil(area.width() * scale), math.ceil(area.height() * scale), fmt)
    image.setDevicePixelRatio(scale)
    image.fill(Qt.GlobalColor.transparent)
    layer = QPainter(image)
    try:
        layer.setRenderHints(painter.renderHints())
        layer.translate(-area.left(), -area.top())
        draw(layer)
    finally:
        layer.end()
    width_px, height_px = image.width(), image.height()
    raw = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), dtype=np.uint8)
    pixels = raw.reshape(height_px, image.bytesPerLine())[:, :width_px * 4].reshape(height_px, width_px, 4)
    oriented = pixels.swapaxes(0, 1) if vertical else pixels
    cross_px, axis_px = oriented.shape[:2]
    axis_origin, cross_origin = (area.top(), area.left()) if vertical else (area.left(), area.top())
    axis = axis_origin + (np.arange(axis_px, dtype=np.float32) + .5) / scale
    v = np.clip(1.0 - np.abs(axis - front) / radius, 0, 1)
    swell = .30 * v * v * (3 - 2 * v)
    rows = np.arange(cross_px, dtype=np.float32)[:, None]
    offset = np.clip(cross_origin + (rows + .5) / scale - center, -cross_radius, cross_radius)
    sy = np.clip(rows - offset * scale * swell / (1 + swell), 0, cross_px - 1)
    lo = sy.astype(np.int32)
    mix = (sy - lo)[..., None]
    columns = np.arange(axis_px)
    sample = oriented[lo, columns] * (1 - mix) + oriented[np.minimum(lo + 1, cross_px - 1), columns] * mix
    sample[..., :3] += (sample[..., 3:] - sample[..., :3]) * (.16 * v * v)[None, :, None]
    warped = np.ascontiguousarray(np.rint(sample.swapaxes(0, 1) if vertical else sample), dtype=np.uint8)
    frame = QImage(warped.data, width_px, height_px, warped.strides[0], fmt)
    frame.setDevicePixelRatio(scale)
    painter.save()
    try:
        painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
        painter.drawImage(area.topLeft(), frame)
    finally:
        painter.restore()
