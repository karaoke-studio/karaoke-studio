"""Per-line background strip (行背景带) rendering for the QPainter backend.

The band is a purely decorative overlay: geometry comes from the line's text
box plus the four style paddings, and it never feeds back into layout.

Four fill modes are supported (mirrors CSS ``border-image-repeat``):

``stretch``      非等比铺满
``repeat``       等比贴合带高、横向平铺
``cover``        等比覆盖、居中裁切
``three_slice``  左右端点不缩放内容、中段按 ``mid_mode`` 平铺或拉伸
"""

from __future__ import annotations

import math
from collections import OrderedDict
from dataclasses import dataclass, replace
from typing import Optional

from PyQt6.QtCore import QRect, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QPainter,
    QTransform,
)

from krok_helper.subtitle_render.engine.render.band_assets import (  # noqa: F401 - re-exported for the CPU painter
    BAND_ANIM_MAX_FRAMES,
    BAND_ANIM_MIN_FRAME_MS,
    BandEffect,
    BandSpec,
    _tinted,
    animated_band_frames,
    band_artwork,
    band_frame_index,
    band_source,
    band_spec,
    clear_band_asset_cache,
)

_TILE_CACHE_MAX = 16
_TILE_CACHE: "OrderedDict[tuple, QImage]" = OrderedDict()
_STRIP_CACHE: "OrderedDict[tuple, QImage]" = OrderedDict()
_RASTER_CACHE: "OrderedDict[tuple, QImage]" = OrderedDict()
_EDGE_CACHE_MAX = 8
_EDGE_CACHE: "OrderedDict[tuple, QImage]" = OrderedDict()


def band_rect(text_rect: QRectF, style, ruby_top: Optional[float] = None) -> QRectF:
    """Text box + four independent paddings -> the band rectangle."""
    top_ref = float(text_rect.top())
    if getattr(style, "line_band_include_ruby", False) and ruby_top is not None:
        top_ref = min(top_ref, float(ruby_top))
    offset_y = int(getattr(style, "line_band_offset_y_px", 0))
    left = float(text_rect.left()) - int(style.line_band_pad_left_px)
    right = float(text_rect.right()) + int(style.line_band_pad_right_px)
    top = top_ref - int(style.line_band_pad_top_px) + offset_y
    bottom = (
        float(text_rect.bottom())
        + int(style.line_band_pad_bottom_px)
        + offset_y
    )
    return QRectF(left, top, max(right - left, 1.0), max(bottom - top, 1.0))


def clear_band_image_cache() -> None:
    clear_band_asset_cache()
    _TILE_CACHE.clear()
    _STRIP_CACHE.clear()
    _EDGE_CACHE.clear()
    _RASTER_CACHE.clear()


def paint_band(
    painter: QPainter, rect: QRectF, spec: BandSpec, t_ms: int = 0
) -> None:
    """Effects consume the displayed current-frame alpha, after all layout modes."""
    image = band_source(spec, t_ms)
    if image is None or rect.width() <= 0 or rect.height() <= 0:
        return
    painter.save()
    try:
        painter.setOpacity(painter.opacity() * spec.opacity_pct / 100.0)
        effects = [effect for effect in (spec.shadow, spec.glow, spec.stroke)
                   if effect is not None]
        if not effects:
            _paint_mode(painter, rect, image, spec)
            return
        scale = rect.height() / max(float(image.height()), 1.0)
        key = (int(image.cacheKey()), rect.width(), rect.height(), spec.fill_mode,
               spec.cap_left, spec.cap_right, spec.src_cap_left, spec.src_cap_right,
               spec.mid_mode)
        raster = _RASTER_CACHE.get(key)
        if raster is None:
            raster = QImage(math.ceil(rect.width()), math.ceil(rect.height()),
                            QImage.Format.Format_ARGB32_Premultiplied)
            raster.fill(0)
            layer = QPainter(raster)
            try:
                _paint_mode(layer, QRectF(0, 0, rect.width(), rect.height()), image, spec)
            finally:
                layer.end()
            _RASTER_CACHE[key] = raster
            while len(_RASTER_CACHE) > 8:
                _RASTER_CACHE.popitem(last=False)
        _RASTER_CACHE.move_to_end(key)
        for above in (False, True):
            if above:
                painter.drawImage(rect.topLeft(), raster)
            for effect in effects:
                over = effect.kind == "stroke" and effect.position != "outside"
                if above != over:
                    continue
                scaled = replace(effect, size_px=max(1, round(effect.size_px * scale)))
                result = _edge_source(spec, raster, scaled)
                if result is None:
                    continue
                edge, pad = result
                dx = effect.offset_x_px if effect.kind == "shadow" else 0
                dy = effect.offset_y_px if effect.kind == "shadow" else 0
                painter.drawImage(QRectF(rect.left() - pad + dx, rect.top() - pad + dy,
                                        edge.width(), edge.height()), edge)
    finally:
        painter.restore()


def _paint_mode(
    painter: QPainter, rect: QRectF, image: QImage, spec: BandSpec
) -> None:
    if spec.fill_mode == "three_slice":
        _paint_three_slice(painter, rect, image, spec)
    elif spec.fill_mode == "repeat":
        _paint_repeat(painter, rect, image)
    elif spec.fill_mode == "cover":
        _paint_cover(painter, rect, image)
    else:
        painter.drawImage(rect, image, QRectF(image.rect()))


def _qimage_alpha(image: QImage):
    """QImage → numpy alpha 平面（0..255）。"""
    import numpy as np

    width, height = image.width(), image.height()
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    array = np.frombuffer(bytes(bits), dtype=np.uint8).reshape(
        height, image.bytesPerLine() // 4, 4
    )[:, :width, :]
    return array[:, :, 3].copy()


def _alpha_to_image(alpha, color: str) -> QImage:
    """alpha 平面 + 颜色 → 预乘 ARGB32 的 QImage。"""
    import numpy as np

    height, width = alpha.shape
    rgba = np.zeros((height, width, 4), np.uint8)
    rgba[:, :, 0] = QColor(color).blue()
    rgba[:, :, 1] = QColor(color).green()
    rgba[:, :, 2] = QColor(color).red()
    rgba[:, :, 3] = (alpha.astype("float32") * QColor(color).alphaF()).round().astype("uint8")
    buffer = np.ascontiguousarray(rgba)
    image = QImage(
        buffer.data, width, height, width * 4,
        QImage.Format.Format_ARGB32,
    ).copy()
    return image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)


def _edge_source(
    spec: BandSpec, image: QImage, effect: "BandEffect"
) -> Optional[tuple[QImage, int]]:
    """按 PS 图层样式的标准算法生成效果位图。

    * 剪影：当前显示图的原始 alpha，保留半透明边缘；
    * 扩展 spread：先做形态学膨胀（`spread% × size`），再做模糊/描边；
    * 阴影/发光：真高斯模糊（`ImageFilter.GaussianBlur`，σ≈size/2）；
    * 描边：不模糊，按位置（外/中/内）膨胀/收缩；
    * 发光 range：控制衰减曲线（PS「范围」）。
    """
    from PIL import Image, ImageFilter

    size = max(int(effect.size_px), 0)
    if size <= 0:
        return None
    spread_px = int(round(size * max(min(effect.spread_pct, 100), 0) / 100.0))
    key = (
        int(image.cacheKey()),
        effect.kind,
        effect.color,
        size,
        spread_px,
        int(effect.range_pct),
        effect.position,
    )
    cached = _EDGE_CACHE.get(key)
    if cached is not None:
        _EDGE_CACHE.move_to_end(key)
        return cached

    alpha = _qimage_alpha(image)
    # pad：模糊/膨胀都要长到轮廓之外
    pad = size * 3 if effect.kind in {"glow", "shadow"} else size + spread_px
    if pad > 0:
        import numpy as np

        alpha = np.pad(alpha, pad, mode="constant", constant_values=0)
    plane = Image.fromarray(alpha)
    if spread_px > 0:
        # 形态学膨胀：MaxFilter 的窗口必须是奇数
        plane = plane.filter(
            ImageFilter.MaxFilter(2 * spread_px + 1)
        )
    if effect.kind in {"glow", "shadow"}:
        plane = plane.filter(ImageFilter.GaussianBlur(max(size * 0.7, 0.6)))
    elif effect.kind == "stroke":
        # 外侧：膨胀后直接盖在带子下面，露出的就是外圈；
        # 居中/内侧：先只保留「原轮廓之外/之内」的部分。
        import numpy as np

        if effect.position == "center":
            half = max(size // 2, 1)
            outer = np.asarray(plane.filter(ImageFilter.MaxFilter(2 * half + 1)), np.int16)
            inner = np.asarray(plane.filter(ImageFilter.MinFilter(2 * half + 1)), np.int16)
            plane = Image.fromarray(np.clip(outer - inner, 0, 255).astype(np.uint8))
        elif effect.position == "outside":
            plane = plane.filter(ImageFilter.MaxFilter(2 * size + 1))
        elif effect.position == "inside":
            # 内描边：原轮廓 - 腐蚀(原轮廓)，即轮廓内侧一圈
            solid = Image.fromarray(alpha)
            if size > 0:
                eroded = solid.filter(ImageFilter.MinFilter(2 * size + 1))
            else:
                eroded = solid
            ring = np.clip(
                np.asarray(solid, np.int16) - np.asarray(eroded, np.int16),
                0, 255,
            ).astype(np.uint8)
            plane = Image.fromarray(ring)
    result_alpha = np.asarray(plane, dtype=np.uint8)
    if effect.kind == "glow" and effect.range_pct != 50:
        import numpy as np

        gamma = 50.0 / max(min(effect.range_pct, 100), 1)
        curve = [round(255 * (v / 255.0) ** gamma) for v in range(256)]
        result_alpha = np.asarray(plane.point(curve), dtype=np.uint8)
    out = _alpha_to_image(result_alpha, effect.color)
    _EDGE_CACHE[key] = (out, pad)
    while len(_EDGE_CACHE) > _EDGE_CACHE_MAX:
        _EDGE_CACHE.popitem(last=False)
    return out, pad


def _mid_tile(image: QImage, cap_left: int, cap_right: int) -> QImage:
    """中段切片（按原图像素裁一次，重复绘制复用同一张）。"""
    key = (int(image.cacheKey()), int(cap_left), int(cap_right))
    cached = _TILE_CACHE.get(key)
    if cached is not None:
        _TILE_CACHE.move_to_end(key)
        return cached
    width = max(int(image.width()) - int(cap_left) - int(cap_right), 1)
    tile = image.copy(QRect(int(cap_left), 0, width, int(image.height())))
    _TILE_CACHE[key] = tile
    while len(_TILE_CACHE) > _TILE_CACHE_MAX:
        _TILE_CACHE.popitem(last=False)
    return tile


def _mid_strip(tile: QImage, needed_width: int) -> QImage:
    """把中段瓦片按整数像素拼成一条长条（按需要的块数缓存）。"""
    tile_w = max(int(tile.width()), 1)
    tiles = max(1, int(math.ceil(max(needed_width, 1) / tile_w)))
    key = (int(tile.cacheKey()), tiles)
    cached = _STRIP_CACHE.get(key)
    if cached is not None:
        _STRIP_CACHE.move_to_end(key)
        return cached
    strip = QImage(
        tiles * tile_w, tile.height(), QImage.Format.Format_ARGB32_Premultiplied
    )
    strip.fill(0)
    strip_painter = QPainter(strip)
    try:
        for index in range(tiles):
            strip_painter.drawImage(index * tile_w, 0, tile)
    finally:
        strip_painter.end()
    _STRIP_CACHE[key] = strip
    while len(_STRIP_CACHE) > _TILE_CACHE_MAX:
        _STRIP_CACHE.popitem(last=False)
    return strip


def _draw_slice(painter, dest: QRectF, image: QImage, src: QRectF) -> None:
    if dest.width() <= 0 or dest.height() <= 0 or src.width() <= 0:
        return
    painter.drawImage(dest, image, src)


def _paint_three_slice(painter, rect: QRectF, image: QImage, spec: BandSpec) -> None:
    img_h = float(image.height())
    img_w = float(image.width())
    scale = rect.height() / max(img_h, 1.0)
    left_w = spec.cap_left * scale
    right_w = spec.cap_right * scale
    if left_w + right_w > rect.width():
        # 带子比两端还窄：等比压缩端点，中段宽度归零（不溢出、不报错）。
        scale = rect.width() / max(spec.cap_left + spec.cap_right, 1)
        left_w = spec.cap_left * scale
        right_w = spec.cap_right * scale
    mid_w = max(rect.width() - left_w - right_w, 0.0)

    if spec.cap_left > 0:
        _draw_slice(
            painter,
            QRectF(rect.left(), rect.top(), left_w, rect.height()),
            image,
            QRectF(0.0, 0.0, float(spec.cap_left), img_h),
        )
    if spec.cap_right > 0:
        _draw_slice(
            painter,
            QRectF(rect.right() - right_w, rect.top(), right_w, rect.height()),
            image,
            QRectF(img_w - spec.cap_right, 0.0, float(spec.cap_right), img_h),
        )
    # 中段按**源图设计边界**切，不按显示端点：显示端点调小只是把端点裁窄，
    # 不会把端点图案喂给中段（否则谱号会在中段开头再出现一遍）。
    src_left = min(max(int(spec.src_cap_left), 0), int(img_w))
    src_right = min(max(int(spec.src_cap_right), 0), int(img_w))
    if mid_w <= 0 or img_w <= src_left + src_right:
        return

    mid_src = QRectF(
        float(src_left), 0.0,
        img_w - src_left - src_right, img_h,
    )
    mid_dest = QRectF(rect.left() + left_w, rect.top(), mid_w, rect.height())
    if spec.mid_mode == "cover":
        # 中段也用裁切（覆盖）：中段源图等比覆盖整段，居中裁掉溢出。
        cover_scale = max(
            mid_dest.width() / max(mid_src.width(), 1.0),
            mid_dest.height() / max(mid_src.height(), 1.0),
        )
        cover_w = min(mid_dest.width() / cover_scale, mid_src.width())
        cover_h = min(mid_dest.height() / cover_scale, mid_src.height())
        _draw_slice(
            painter,
            mid_dest,
            image,
            QRectF(
                mid_src.left() + (mid_src.width() - cover_w) / 2.0,
                mid_src.top() + (mid_src.height() - cover_h) / 2.0,
                cover_w,
                cover_h,
            ),
        )
        return
    if spec.mid_mode == "stretch":
        _draw_slice(painter, mid_dest, image, mid_src)
        return

    tile_w = mid_src.width() * scale
    if tile_w <= 0.5:
        _draw_slice(painter, mid_dest, image, mid_src)
        return
    # 中段一次取样预拼条：逐块 drawImage 会在每块边缘各留一条半像素竖缝
    # （用户实测「每个预设拼接痕迹都很明显」）。预拼条是同一张连续纹理，
    # 一次绘制取样，没有块边界。与 native 侧 8192px 预拼条同口径。
    needed = int(math.ceil(mid_dest.width() / max(scale, 1e-6)))
    strip = _mid_strip(_mid_tile(image, src_left, src_right), needed)
    _draw_slice(
        painter,
        mid_dest,
        strip,
        QRectF(0.0, 0.0, min(float(strip.width()), mid_dest.width() / max(scale, 1e-6)), float(strip.height())),
    )


def _paint_repeat(painter, rect: QRectF, image: QImage) -> None:
    scale = rect.height() / max(float(image.height()), 1.0)
    if image.width() * scale <= 0.5:
        painter.drawImage(rect, image, QRectF(image.rect()))
        return
    needed = int(math.ceil(rect.width() / max(scale, 1e-6)))
    strip = _mid_strip(image, needed)
    _draw_slice(
        painter,
        rect,
        strip,
        QRectF(
            0.0, 0.0,
            min(float(strip.width()), rect.width() / max(scale, 1e-6)),
            float(strip.height()),
        ),
    )


def _paint_cover(painter, rect: QRectF, image: QImage) -> None:
    img_w = float(image.width())
    img_h = float(image.height())
    scale = max(rect.width() / max(img_w, 1.0), rect.height() / max(img_h, 1.0))
    src_w = min(rect.width() / scale, img_w)
    src_h = min(rect.height() / scale, img_h)
    src = QRectF(
        (img_w - src_w) / 2.0,
        (img_h - src_h) / 2.0,
        src_w,
        src_h,
    )
    _draw_slice(painter, rect, image, src)


__all__ = [
    "BandEffect",
    "BandSpec",
    "band_rect",
    "band_artwork",
    "band_source",
    "band_spec",
    "clear_band_image_cache",
    "paint_band",
]
