"""从背景画面推出频谱和进度条的颜色。

色相取自背景里最显眼的两种颜色，深浅看各元件所在的位置是亮是暗，所以浅色插画上得到深色、
夜景上得到浅色。同一张背景、同样的摆放总是得到同样的结果。
"""
from __future__ import annotations

import colorsys
from dataclasses import replace

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, QSizeF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter

from ....domain.visualizer_elements import VisualizerElements

_LONG_SIDE = 96
_BRIGHT = 0.36  # Relative luminance above which dark colors read better.
_HUES = 18
_PLAIN_HUES = 345.0, 258.0
"""背景没有颜色（黑白灰）时用的两种颜色。"""


FOLLOWING = {
    "spectrum": ("color_a", "color_b", "outline_color"),
    "progress": ("color_played", "color_rest"),
}
"""跟随背景时由这里决定的颜色。"""


def frame_pixels(size, color: str, image: QImage | None = None, cover: bool = False) -> np.ndarray:
    """缩小后的背景画面，``高 × 宽 × 3``，0 到 1。图片的摆法与预览、导出相同。"""
    width, height = size
    scale = _LONG_SIDE / max(width, height)
    small = QImage(max(round(width * scale), 1), max(round(height * scale), 1), QImage.Format.Format_RGB32)
    small.fill(QColor(color))
    if image is not None and not image.isNull():
        mode = Qt.AspectRatioMode.KeepAspectRatioByExpanding if cover else Qt.AspectRatioMode.KeepAspectRatio
        target = QRectF(QPointF(), QSizeF(image.size()).scaled(QSizeF(small.size()), mode))
        target.moveCenter(QRectF(small.rect()).center())
        # Scaling down in one bilinear step would pick single pixels out of a detailed picture.
        shrunk = image.scaled(target.size().toSize(), Qt.AspectRatioMode.IgnoreAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
        painter = QPainter(small)
        painter.drawImage(target, shrunk)
        painter.end()
    data = np.frombuffer(small.constBits().asstring(small.sizeInBytes()), np.uint8)
    return data.reshape(small.height(), small.bytesPerLine())[:, :small.width() * 4].reshape(
        small.height(), small.width(), 4)[..., 2::-1] / 255.0


def _luminance(rgb: np.ndarray) -> np.ndarray:
    linear = np.where(rgb <= .04045, rgb / 12.92, ((rgb + .055) / 1.055) ** 2.4)
    return linear @ np.array([.2126, .7152, .0722])


def _behind(pixels: np.ndarray, part) -> float:
    """元件背后的亮度。"""
    height, width = pixels.shape[:2]
    left, right = part.x - part.width / 2, part.x + part.width / 2
    top, bottom = part.y - part.height / 2, part.y + part.height / 2
    x0 = min(max(int(left * width), 0), width - 1)
    y0 = min(max(int(top * height), 0), height - 1)
    x1, y1 = max(int(np.ceil(min(right, 1) * width)), x0 + 1), max(int(np.ceil(min(bottom, 1) * height)), y0 + 1)
    return float(_luminance(pixels[y0:y1, x0:x1]).mean())


def background_hues(pixels: np.ndarray, fallback=_PLAIN_HUES) -> tuple[float, float]:
    """最显眼的色相，以及与它明显不同的第二种（没有时取相邻的颜色）。"""
    rgb = pixels.reshape(-1, 3)
    high, low = rgb.max(axis=1), rgb.min(axis=1)
    spread = high - low
    rgb, high, spread = rgb[spread > .12], high[spread > .12], spread[spread > .12]
    if len(rgb) < pixels.shape[0] * pixels.shape[1] * .005:
        return fallback
    red, green, blue = rgb.T
    hue = 60 * np.select([high == red, high == green],
                         [((green - blue) / spread) % 6, (blue - red) / spread + 2], (red - green) / spread + 4)
    weight = spread ** 2
    cells = np.minimum((hue / 360 * _HUES).astype(int), _HUES - 1)
    amounts = np.bincount(cells, weight, _HUES)

    def middle(cell: int) -> float:
        near = cells == cell
        return float(np.average(hue[near], weights=weight[near]))

    first = int(amounts.argmax())
    away = np.abs(np.arange(_HUES) - first)
    others = np.where(np.minimum(away, _HUES - away) > 1, amounts, 0)
    second = int(others.argmax())
    one = middle(first)
    return one, middle(second) if others[second] > amounts[first] * .04 else (one - 70) % 360


def _tone(hue: float, saturation: float, behind: float, contrast: float) -> str:
    """这种色相里能从背景上看清的颜色。"""
    dark = behind > _BRIGHT
    lightness = .40 if dark else .74
    while True:
        rgb = np.array(colorsys.hls_to_rgb(hue / 360, lightness, saturation))
        own = float(_luminance(rgb))
        ratio = (max(own, behind) + .05) / (min(own, behind) + .05)
        if ratio >= contrast or not .08 < lightness < .97:
            return "#" + "".join(f"{round(value * 255):02X}" for value in rgb)
        lightness += -.03 if dark else .03


def scene_inks(theme, parts: VisualizerElements, pixels):
    """Pick dark versions of a scene's inks once on a light background, keeping the palette."""
    if pixels is None:
        return theme

    def inks(colors, part, contrast):
        behind = _behind(pixels, part)
        if behind <= _BRIGHT:
            return colors
        return tuple(_tone(max(0, QColor(color).hue()), .56, behind, contrast) for color in colors)

    # The radio dial and the handheld screen are dark, regardless of the background.
    on_device = parts.cover.enabled and parts.cover.shape in ("radio", "arcade")
    spectrum = theme.spectrum if on_device else inks(theme.spectrum, parts.spectrum, 2.6)
    return replace(theme, spectrum=spectrum, progress=inks(theme.progress, parts.progress, 4.5),
                   text=inks((theme.text,), parts.title, 6.)[0])


def follow_background(elements: VisualizerElements, pixels: np.ndarray) -> VisualizerElements:
    """换上从背景推出的颜色，其余设置不变。"""
    colors = {"sleeve": (14., 268.), "vinyl": (184., 261.), "cassette": (165., 35.), "print": (207., 343.)}
    shape = elements.cover.shape if elements.cover.enabled else ""
    first, second = background_hues(pixels, colors.get(shape, _PLAIN_HUES))
    spectrum, progress = (
        _behind(pixels, part) for part in (elements.spectrum, elements.progress))
    return replace(
        elements,
        spectrum=replace(elements.spectrum, color_a=_tone(first, .60, spectrum, 2.6),
                         color_b=_tone(second, .48, spectrum, 2.6),
                         outline_color="#FFFFFF" if spectrum > _BRIGHT else "#1B1420"),
        progress=replace(elements.progress, color_played=_tone(first, .60, progress, 2.6),
                         color_rest=_tone(second, .24, progress, 4.5)),
    ).normalized()


__all__ = ["FOLLOWING", "background_hues", "follow_background", "frame_pixels", "scene_inks"]
