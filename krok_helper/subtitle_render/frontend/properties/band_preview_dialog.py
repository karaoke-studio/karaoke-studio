"""行背景带的「真实效果」预览。

属性卡里的预览只显示切割前的原图（用户口径 2026-10-24）；最终效果——端点
缩放、中段平铺/拉伸、上色、整图投影/发光——在这里按成片比例尺显示。Skia
启用时由 Skia Raster 把示例歌词连同带子画出来（与成片同一渲染器）；帧未就绪、
Skia 未启用或无法渲染时暂用旧的 QPainter 画法。
"""

from __future__ import annotations

from .text import t

from PyQt6.QtCore import QObject, QRectF, QSizeF, Qt
from PyQt6.QtGui import QColor, QPainter, QPixmap
from PyQt6.QtWidgets import QLabel, QWidget

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.engine.value_signature import value_signature
from .controls.skia_thumbnail_clips import LINE_BAND_TIME_MS, line_band_clip
from .controls.skia_thumbnail_service import SkiaThumbnailSlot
from krok_helper.subtitle_render.engine.render.elements.band import (
    band_spec,
    paint_band,
)


def real_band_pixmap(
    style: Style,
    output_height: int = 1080,
    max_width: int = 900,
    max_height: int | None = None,
) -> QPixmap:
    """按成片比例尺画出带子的最终效果（含端点/中段/上色/描边）。"""
    output_scale = max(float(output_height), 1.0) / 1080.0
    band_height = (
        float(style.font_size_px) * output_scale
        + float(style.line_band_pad_top_px) * output_scale
        + float(style.line_band_pad_bottom_px) * output_scale
    )
    band_height = max(24.0, min(band_height, float(max_height or 360)))
    width = int(max(min(band_height * 4.5, float(max_width)), 260.0))
    height = int(round(band_height))
    image = QPixmap(width, height)
    image.fill(QColor("#242A33"))
    painter = QPainter(image)
    try:
        cell = 12
        painter.fillRect(0, 0, width, height, QColor("#3A414C"))
        for row in range(0, height, cell):
            for col in range(0, width, cell):
                if (row // cell + col // cell) % 2 == 0:
                    painter.fillRect(col, row, cell, cell, QColor("#2B313A"))
        spec = band_spec(style)
        if spec is None:
            painter.setPen(QColor("#8A8F98"))
            painter.drawText(
                QRectF(0, 0, width, height),
                Qt.AlignmentFlag.AlignCenter,
                t("未选择图片"),
            )
        else:
            paint_band(painter, QRectF(0, 0, width, height), spec)
    finally:
        painter.end()
    return image


def _paint_checkerboard(painter: QPainter, width: int, height: int) -> None:
    cell = 12
    painter.fillRect(0, 0, width, height, QColor("#3A414C"))
    for row in range(0, height, cell):
        for col in range(0, width, cell):
            if (row // cell + col // cell) % 2 == 0:
                painter.fillRect(col, row, cell, cell, QColor("#2B313A"))


class LineBandRealPreview(QObject):
    """Drives a ``QLabel`` with the band's final look.

    ``set_style`` asks Skia Raster for the sample lyric on its band; until that
    frame is ready, or when Skia is off or cannot draw it, the label shows
    ``real_band_pixmap``.
    """

    def __init__(self, label: QLabel, *, max_width: int = 420, max_height: int = 120) -> None:
        super().__init__(label)
        self._label = label
        self._max = QSizeF(max_width, max_height)
        self._style: Style | None = None
        self._output_height = 1080
        self._skia = SkiaThumbnailSlot(label, on_change=self._refresh)

    def set_style(self, style: Style, output_height: int = 1080) -> None:
        self._style = style
        self._output_height = int(output_height)
        if getattr(style, "line_band_enabled", False) and style.line_band_image:
            key = ("line_band", value_signature(style))
            self._skia.show(key, lambda: line_band_clip(style))
        else:
            self._skia.clear()
        self._refresh()

    def _refresh(self) -> None:
        style = self._style
        if style is None:
            return
        image = self._skia.frame(LINE_BAND_TIME_MS) if self._skia.ready else None
        if image is None or image.isNull():
            self._label.setPixmap(real_band_pixmap(
                style, self._output_height, int(self._max.width()), max_height=int(self._max.height())))
            return
        ratio = max(self._label.devicePixelRatioF(), 1.0)
        size = QSizeF(image.size())
        if size.width() > self._max.width() * ratio or size.height() > self._max.height() * ratio:
            size = size.scaled(self._max * ratio, Qt.AspectRatioMode.KeepAspectRatio)
        pixmap = QPixmap(max(round(size.width()), 1), max(round(size.height()), 1))
        pixmap.setDevicePixelRatio(ratio)
        painter = QPainter(pixmap)
        try:
            _paint_checkerboard(painter, pixmap.width(), pixmap.height())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(QRectF(0, 0, size.width() / ratio, size.height() / ratio), image)
        finally:
            painter.end()
        self._label.setPixmap(pixmap)
