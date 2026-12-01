"""Shared fill previews for the preset library and role indicators."""

from krok_helper.subtitle_render.frontend.widgets.text import property_text, t

from pathlib import Path
from collections import OrderedDict

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QIconEngine, QPainter, QPainterPath, QPen, QPixmap

from krok_helper.subtitle_render.domain.models import Style, SubtitleStyleScheme
from krok_helper.subtitle_render.domain.paint import MATERIAL_KIND_LABELS, KaraokeColorState, PaintFill
from krok_helper.subtitle_render.engine.render.effects.fills import (
    brush_for_fill,
    cached_fill_image,
    fill_signature,
    gradient_stops,
    split_gradient_stops,
    valid_color,
)
from krok_helper.subtitle_render.engine.render.image_resource import image_file_signature
from krok_helper.subtitle_render.engine.style.style_semantics import effective_karaoke_colors, style_for_role

_TINT_CACHE: OrderedDict[tuple, QColor] = OrderedDict()


def swatch_icon_from_pixmap(pixmap: QPixmap) -> QIcon:
    """Color samples must retain their colors in selected/disabled rows."""
    icon = QIcon()
    for mode in QIcon.Mode:
        for state in QIcon.State:
            icon.addPixmap(pixmap, mode, state)
    return icon


def scheme_text_fills(scheme: Style | SubtitleStyleScheme) -> tuple[PaintFill, PaintFill]:
    """Prefer the actual color matrix, retaining legacy schemes' solid fills."""
    if scheme.karaoke_colors is not None:
        return scheme.karaoke_colors.before.text, scheme.karaoke_colors.after.text
    return (
        PaintFill(color=scheme.base_color or "#FFFFFF"),
        PaintFill(color=scheme.fill_color or "#FF5A6F"),
    )


def role_swatch_state(style: Style, role: str) -> KaraokeColorState | None:
    """色点预览正文走字前的填充和第一层描边；旧方案沿用渲染器的继承规则。"""
    scheme = style.custom_style_schemes.get(role) if role else style
    if scheme is None:
        return None
    if scheme.karaoke_colors is not None:
        return scheme.karaoke_colors.before
    return effective_karaoke_colors(style_for_role(style, role)).before


def swatch_key(fill: KaraokeColorState | PaintFill | QColor | None) -> tuple:
    if isinstance(fill, KaraokeColorState):
        # 两层分别取签名，单独调整描边或替换纹理时也能更新色点。
        return ("role", swatch_key(fill.text), swatch_key(fill.stroke))
    if isinstance(fill, PaintFill):
        image_key = image_file_signature(fill.image_path) if fill.mode == "image" else None
        return ("fill", fill_signature(fill), image_key)
    return (None,) if fill is None else (fill.rgba(),)


def paint_fill_swatch(painter: QPainter, rect: QRectF, fill: PaintFill | QColor) -> None:
    """Paint a thumbnail with a checkerboard beneath translucent fills.

    Gradients and hard bands share the render brush semantics. Image fills use
    an aspect-preserving thumbnail so a small swatch shows the actual texture.
    The caller supplies any rounded/circular clip and border.
    """
    painter.save()
    painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
    painter.fillRect(rect, QColor("#FFFFFF"))
    tile = 4
    for y in range(0, int(rect.height()) + tile, tile):
        for x in range(0, int(rect.width()) + tile, tile):
            if (x // tile + y // tile) % 2 == 0:
                painter.fillRect(QRectF(rect.left() + x, rect.top() + y, tile, tile), QColor("#D5D9E0"))
    if isinstance(fill, QColor):
        painter.fillRect(rect, fill)
    elif fill.mode == "image":
        signature = image_file_signature(fill.image_path)
        image = cached_fill_image(signature) if signature is not None else None
        if image is not None and not image.isNull():
            scale = max(rect.width() / image.width(), rect.height() / image.height())
            width, height = rect.width() / scale, rect.height() / scale
            source = QRectF((image.width() - width) / 2, (image.height() - height) / 2, width, height)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(rect, image, source)
        else:
            # A missing texture must not masquerade as a saved solid color.
            painter.setPen(QPen(QColor("#7A8494"), 1))
            painter.drawLine(rect.topLeft(), rect.bottomRight())
            painter.drawLine(rect.topRight(), rect.bottomLeft())
    else:
        painter.fillRect(rect, brush_for_fill(fill, rect))
    painter.restore()


def fill_description(fill: PaintFill) -> str:
    if fill.mode == "image":
        suffix = "" if image_file_signature(fill.image_path) is not None else t("（缺失）")
        return t("图片 · {name}{suffix}", name=Path(fill.image_path).name, suffix=suffix)
    if fill.mode == "solid":
        return fill.color.upper()
    if fill.mode == "material":
        mat_label = MATERIAL_KIND_LABELS.get(fill.material_kind, t("材质"))
        return t("材质 · {mat_label} {upper}", mat_label=property_text(mat_label), upper=fill.color.upper())
    stops = split_gradient_stops(fill) if fill.mode == "split_vertical" else gradient_stops(fill)
    label = {
        "gradient_horizontal": t("横向渐变"),
        "gradient_vertical": t("纵向渐变"),
        "gradient_radial": t("径向渐变"),
        "split_vertical": t("拼色"),
    }.get(fill.mode, t("渐变"))
    if fill.mode in {"gradient_horizontal", "gradient_vertical"} and fill.gradient_angle_deg is not None:
        label = t("线性渐变 {gradient_angle_deg:g}°", gradient_angle_deg=fill.gradient_angle_deg)
    elif fill.mode == "split_vertical" and fill.gradient_angle_deg is not None:
        label = t("拼色 {gradient_angle_deg:g}°", gradient_angle_deg=fill.gradient_angle_deg)
    return label + " · " + " / ".join(f"{position:g}% {color.upper()}" for position, color in stops)


def scheme_color_tooltip(scheme: Style | SubtitleStyleScheme) -> str:
    before, after = scheme_text_fills(scheme)
    return t("走字前：{before}\n走字后：{after}", before=fill_description(before), after=fill_description(after))


def scheme_swatch_color(style: Style, role: str) -> QColor | None:
    """角色背景着色沿用走字后文字色，独立于小圆点的走字前预览。"""
    scheme = style.custom_style_schemes.get(role) if role else style
    if scheme is None:
        return None
    fill = scheme_text_fills(scheme)[1]
    if fill.mode == "solid":
        return valid_color(fill.color, '#FFFFFF')
    key = swatch_key(fill)
    if key in _TINT_CACHE:
        _TINT_CACHE.move_to_end(key)
        return QColor(_TINT_CACHE[key])
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    paint_fill_swatch(painter, QRectF(0, 0, 16, 16), fill)
    painter.end()
    color = pixmap.toImage().pixelColor(8, 8)
    _TINT_CACHE[key] = color
    while len(_TINT_CACHE) > 128:
        _TINT_CACHE.popitem(last=False)
    return QColor(color)


def _paint_disc(painter: QPainter, rect: QRectF, fill: PaintFill | QColor) -> None:
    """将现有的纯色、渐变或图片预览裁成圆形。"""
    solid = fill if isinstance(fill, QColor) else (
        valid_color(fill.color, "#FFFFFF") if fill.mode == "solid" else None
    )
    if solid is not None and solid.alpha() == 255:
        # 实心色只画一次抗锯齿边缘，避免裁切后反复叠加底色产生浅色光晕。
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(solid)
        painter.drawEllipse(rect)
        return
    painter.save()
    path = QPainterPath()
    path.addEllipse(rect)
    painter.setClipPath(path, Qt.ClipOperation.IntersectClip)
    paint_fill_swatch(painter, rect, fill)
    painter.restore()


class _RoleSwatchEngine(QIconEngine):
    """在目标设备上绘制角色色点，窗口跨屏或缩放时使用当前设备的像素。"""

    def __init__(self, color: KaraokeColorState | QColor | None):
        super().__init__()
        self.color = color

    def clone(self):
        return _RoleSwatchEngine(self.color)

    def paint(self, painter, rect, mode, state):
        # 24 是构图坐标；原生 Qt 绘制将它直接映射到按钮或菜单的物理像素。
        side = min(rect.width(), rect.height())
        painter.save()
        painter.translate(rect.x() + (rect.width() - side) / 2, rect.y() + (rect.height() - side) / 2)
        painter.scale(side / 24, side / 24)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        disc = QRectF(5, 5, 14, 14)
        if isinstance(self.color, KaraokeColorState):
            disc = QRectF(3, 3, 18, 18)
            _paint_disc(painter, disc, self.color.stroke)
            _paint_disc(painter, disc.adjusted(3, 3, -3, -3), self.color.text)
            painter.setPen(QPen(QColor(0, 0, 0, 64), 1))
        elif self.color is None:
            painter.setPen(QPen(QColor(148, 163, 184, 200), 2))
        else:
            _paint_disc(painter, disc, self.color)
            painter.setPen(QPen(QColor(0, 0, 0, 80), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(disc)
        painter.restore()

    def scaledPixmap(self, size, mode, state, scale):  # noqa: N802
        # Qt 的列表委托也会直接索取位图；按请求的物理尺寸画好后标注设备倍率。
        pixmap = QPixmap(size * scale)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        self.paint(painter, pixmap.rect(), mode, state)
        painter.end()
        pixmap.setDevicePixelRatio(scale)
        return pixmap

    def pixmap(self, size, mode, state):
        return self.scaledPixmap(size, mode, state, 1.0)


def role_swatch_icon(color: KaraokeColorState | QColor | None) -> QIcon:
    """角色用走字前描边包住文字色，中性标识保持原有样式。"""
    return QIcon(_RoleSwatchEngine(color))
