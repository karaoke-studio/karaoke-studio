"""Asynchronous compact font preview controls for subtitle properties."""

from __future__ import annotations

from dataclasses import replace
import math
from typing import Optional

import numpy as np
from ..text import bind, caption, icon_tip, t
from .skia_thumbnail_clips import FONT_SAMPLE_TIME_MS, font_sample_clip
from .skia_thumbnail_service import SkiaThumbnailSlot

from PyQt6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRunnable,
    QRectF,
    QSize,
    QSizeF,
    QThreadPool,
    QTimer,
    Qt,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTransform,
)
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentTitleBar
from qframelesswindow import FramelessDialog
from qframelesswindow.titlebar.title_bar_buttons import TitleBarButtonState

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.paint import KaraokeColors
from krok_helper.subtitle_render.engine.style.style_semantics import (
    effective_karaoke_colors,
    effective_ruby_karaoke_colors,
    style_for_role,
)
from krok_helper.subtitle_render.engine.style.style_preview import (
    build_font as _build_font,
    build_latin_font as _build_latin_font,
    build_ruby_font_for_text as _build_ruby_font_for_text,
    glow_extent as _glow_extent,
    main_script_stroke_style as _main_script_stroke_style,
    main_stroke2_width as _main_stroke2_width,
    n3_char_box_ascent as _n3_char_box_ascent,
    paint_char_karaoke_stack as _paint_char_karaoke_stack,
    paint_ruby_karaoke_fragment as _paint_ruby_karaoke_fragment,
    ruby_baseline_y as _ruby_baseline_y,
    ruby_decoration_kind as _ruby_decoration_kind,
    ruby_glow_radius as _ruby_glow_radius,
    ruby_script_stroke_style as _ruby_script_stroke_style,
    ruby_shadow_dx as _ruby_shadow_dx,
    ruby_shadow_dy as _ruby_shadow_dy,
    ruby_stroke2_width as _ruby_stroke2_width,
    ruby_stroke_width as _ruby_stroke_width,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.engine.render.effects.fills import (
    brush_for_fill as _brush_for_fill,
    fill_brush_rect as _fill_brush_rect,
    material_brush_override as _material_brush_override,
)
from krok_helper.subtitle_render.engine.render.effects.metrics import (
    decoration_kind_for_state as _decoration_kind_for_state,
    ruby_scale as _ruby_scale,
    scaled_px as _scaled_px,
    shadow_offset_x as _shadow_offset_x,
    shadow_offset_y as _shadow_offset_y,
)
from krok_helper.subtitle_render.engine.text.font_weight import build_weight_font
from krok_helper.subtitle_render.frontend.properties.controls.material_preview import (
    material_brush as _material_brush,
)
from krok_helper.subtitle_render.n3.font_catalog import resolve_qt_font_family


def _box_blur_premultiplied_image(image: QImage, blur_px: float) -> QImage:
    """Thread-safe 3-pass separable box blur approximating Gaussian sigma = blur_px / 3."""
    if blur_px <= 0.0 or image.isNull():
        return image
    sigma = blur_px / 3.0
    radius = max(1, int(round((math.sqrt(4.0 * sigma * sigma + 1.0) - 1.0) * 0.5)))
    width = image.width()
    height = image.height()
    if width <= 0 or height <= 0:
        return image
    src = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    ptr = src.constBits()
    ptr.setsize(src.sizeInBytes())
    stride = src.bytesPerLine()
    raw = np.frombuffer(ptr, dtype=np.uint8).reshape((height, stride))
    arr = raw[:, : width * 4].reshape((height, width, 4)).astype(np.float32)

    def blur_1d(data: np.ndarray, axis: int, r: int) -> np.ndarray:
        pad = [(0, 0), (0, 0), (0, 0)]
        pad[axis] = (r + 1, r)
        padded = np.pad(data, pad, mode="constant", constant_values=0.0)
        csum = np.cumsum(padded, axis=axis, dtype=np.float32)
        window = float(2 * r + 1)
        if axis == 1:
            return (csum[:, 2 * r + 1 :, :] - csum[:, : -(2 * r + 1), :]) / window
        return (csum[2 * r + 1 :, :, :] - csum[: -(2 * r + 1), :, :]) / window

    for _ in range(3):
        arr = blur_1d(arr, 1, radius)
        arr = blur_1d(arr, 0, radius)

    out_bytes = np.clip(np.rint(arr), 0, 255).astype(np.uint8)
    out = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    out_ptr = out.bits()
    out_ptr.setsize(out.sizeInBytes())
    out_raw = np.frombuffer(out_ptr, dtype=np.uint8).reshape((height, out.bytesPerLine()))
    out_raw[:, : width * 4] = out_bytes.reshape((height, width * 4))
    return out


def _colors_with_glow_in_shadow_slot(colors: KaraokeColors) -> KaraokeColors:
    return replace(
        colors,
        before=replace(colors.before, shadow=colors.before.glow or colors.before.shadow),
        after=replace(colors.after, shadow=colors.after.glow or colors.after.shadow),
    )


def _paint_sample_shadow_layer(
    dest_painter: QPainter,
    image_size: QSize,
    bounds: QRectF,
    scale: float,
    *,
    path: QPainterPath,
    rect: QRectF,
    fill_rect: QRectF,
    horizontal_fill_rect: Optional[QRectF],
    outline_width: float,
    ratio: float,
    colors: KaraokeColors,
    before_active: bool,
    after_active: bool,
    before_offset: tuple[int, int],
    after_offset: tuple[int, int],
    blur_px: int,
    spread_px: int,
) -> None:
    """Paint soft/spread preview shadow layer onto ``dest_painter``."""
    if path.isEmpty() or (not before_active and not after_active):
        return
    split_x = rect.left() + rect.width() * max(0.0, min(1.0, float(ratio)))
    blur = max(int(blur_px), 0)
    spread = max(int(spread_px), 0)
    pen_width = max(float(outline_width), 0.0) + float(spread) * 2.0

    for after, active, (dx, dy) in (
        (False, before_active, before_offset),
        (True, after_active, after_offset),
    ):
        if not active or (dx == 0 and dy == 0 and blur == 0 and spread == 0):
            continue
        state = colors.after if after else colors.before
        layer = QImage(image_size, QImage.Format.Format_ARGB32_Premultiplied)
        layer.fill(Qt.GlobalColor.transparent)
        lp = QPainter(layer)
        try:
            lp.setRenderHint(QPainter.RenderHint.Antialiasing)
            lp.scale(scale, scale)
            lp.translate(-bounds.left(), -bounds.top())
            if after:
                clip = QRectF(bounds.left(), bounds.top(), max(0.0, split_x - bounds.left()), bounds.height())
            else:
                clip = QRectF(split_x, bounds.top(), max(0.0, bounds.right() - split_x), bounds.height())
            lp.setClipRect(clip)
            lp.translate(float(dx), float(dy))
            if pen_width > 0.0:
                lp.setPen(
                    QPen(
                        Qt.GlobalColor.white,
                        pen_width,
                        Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin,
                    )
                )
            else:
                lp.setPen(Qt.PenStyle.NoPen)
            lp.setBrush(Qt.GlobalColor.white)
            lp.drawPath(path)
            lp.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            # Skia paints material shadows with their solid base color.
            with _material_brush_override(None):
                brush = _brush_for_fill(
                    state.shadow,
                    _fill_brush_rect(state.shadow, fill_rect, horizontal_fill_rect),
                )
            lp.fillRect(bounds.translated(-float(dx), -float(dy)), brush)
        finally:
            lp.end()
        if blur > 0:
            layer = _box_blur_premultiplied_image(layer, float(blur) * scale)
        dest_painter.save()
        dest_painter.resetTransform()
        dest_painter.drawImage(0, 0, layer)
        dest_painter.restore()


def _sample_material_factory(
    colors: KaraokeColors,
    ruby_colors: KaraokeColors,
    *,
    supersample: float,
    margin: float,
    glass_groups: tuple[tuple[QPainterPath, ...], ...] = (),
):
    """Brush factory showing Skia surface materials in the static sample.

    Skia shades materials on text / stroke / stroke2 only; shadow and glow
    layers keep the solid base color, so fills used only there stay solid.
    Glass bevels follow ``glass_groups`` (the main glyphs, then the reading).
    """
    glass_key = tuple(
        (path.elementCount(), tuple(round(v, 3) for v in path.boundingRect().getRect()))
        for group in glass_groups
        for path in group
    )
    body: list = []
    decor: list = []
    for palette_colors in (colors, ruby_colors):
        for state in (palette_colors.before, palette_colors.after):
            body.extend((state.text, state.stroke, state.stroke2))
            decor.append(state.shadow)
            if state.glow is not None:
                decor.append(state.glow)

    def factory(fill, rect: QRectF):
        if fill in decor and fill not in body:
            return None
        return _material_brush(
            fill,
            rect,
            px_scale=1.0,
            supersample=supersample,
            margin=margin,
            glass_groups=glass_groups,
            glass_key=glass_key,
        )

    return factory


def _ink_fill_rect(path: QPainterPath, fallback: QRectF, pad: int) -> QRectF:
    """Glyph-ink fill anchor mirroring ``n3_main_fill_rect`` for the sample."""

    ink = path.boundingRect()
    if ink.isEmpty():
        return fallback
    return QRectF(ink).adjusted(-pad, -pad, pad, pad)


def _resolve_font_preview_families(style: Style) -> Style:
    """Materialize Qt runtime family names before crossing the worker boundary.

    Project/N3 styles intentionally preserve localized display names.  The
    production painter resolves those names immediately before constructing a
    ``QFont``.  Font preview rendering runs in a worker, so perform the same
    Qt-font-registry lookup on the GUI thread and pass only resolved strings to
    the worker.
    """

    changes: dict[str, Optional[str]] = {}
    for field_name in (
        "font_family",
        "font_family_latin",
        "ruby_font_family",
        "ruby_font_family_latin",
    ):
        family = getattr(style, field_name, None)
        if family:
            changes[field_name] = resolve_qt_font_family(str(family))
    return replace(style, **changes) if changes else style


class _FontSampleCanvas(QWidget):
    """Render a compact role sample without involving a project preview window."""

    _MAX_INK_SIZE = QSize(104, 96)
    _PADDING = 8
    _COMPACT_MAX_INK_SIZE = QSize(156, 64)
    _COMPACT_PADDING = 6
    _SUPERSAMPLE = 3.0
    _CANVAS_SIZE = QSize(
        _MAX_INK_SIZE.width() + _PADDING * 2,
        _MAX_INK_SIZE.height() + _PADDING * 2,
    )
    _COMPACT_CANVAS_SIZE = QSize(
        _COMPACT_MAX_INK_SIZE.width() + _COMPACT_PADDING * 2,
        _COMPACT_MAX_INK_SIZE.height() + _COMPACT_PADDING * 2,
    )

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        max_ink_size: Optional[QSize] = None,
        padding: Optional[int] = None,
        fit_to_window: bool = False,
    ) -> None:
        super().__init__(parent)
        self._sample = QPixmap()
        self._rendering = False
        bind(self.setAccessibleName, "字体预览")
        self._max_ink_size = QSize(max_ink_size or self._MAX_INK_SIZE)
        self._padding = self._PADDING if padding is None else int(padding)
        self._fit_to_window = fit_to_window
        self._render_limit = max_ink_size
        if not fit_to_window:
            self.setFixedSize(
                self._max_ink_size + QSize(self._padding * 2, self._padding * 2)
            )
        # 小样和浮窗各自合并渲染请求，拖动浮窗不会触发小样重复绘制。
        self._render_generation = 0
        self._pending_render: Optional[tuple[int, Style, str]] = None
        self._active_render_task: Optional[_FontSampleRenderTask] = None
        self._render_debounce = QTimer(self)
        self._render_debounce.setSingleShot(True)
        self._render_debounce.setInterval(80)
        self._render_debounce.timeout.connect(self._dispatch_render)
        # Skia Raster draws the sample when it is the active backend; the
        # legacy worker renders only when Skia is off or cannot draw it.
        self._skia = SkiaThumbnailSlot(self, on_change=self._on_skia_sample)
        self._skia_scale = 1.0
        self._skia_request: Optional[tuple[Style, str]] = None

    def _skia_sample_scale(self, style: Style) -> float:
        """Pixels per project pixel: crisp at the size this canvas shows the ink."""
        size = max(float(style.font_size_px or 0), 1.0)
        device = max(self.devicePixelRatioF(), 1.0)
        if self._fit_to_window:
            area = self.size() - QSize(self._padding * 2, self._padding * 2)
            # Main text plus reading is about 1.7 em tall.
            scale = max(area.height(), 1) / (size * 1.7) * device
        else:
            scale = self._SUPERSAMPLE
        return min(max(scale, 0.05), 2048 / (size * 4))

    def request_sample(self, style: Style, script: str) -> None:
        """只保留最新的样式和尺寸请求，过期任务返回时不覆盖当前样字。"""
        from krok_helper.subtitle_render.engine.value_signature import value_signature

        scale = self._skia_sample_scale(style)
        key = ("font_sample", script, round(scale, 3), value_signature(style))
        self._skia.show(key, lambda: font_sample_clip(style, script, scale))
        if self._skia.active:
            self._skia_scale = scale
            self._skia_request = (style, script)
            self._render_generation += 1
            self._pending_render = None
            self._render_debounce.stop()
            self.set_rendering(not self._skia.ready)
            self.update()
            return
        self._skia_request = None
        self._request_legacy_sample(style, script)

    def _on_skia_sample(self) -> None:
        if self._skia.ready:
            self.set_rendering(False)
        elif not self._skia.active and self._skia_request is not None:
            # Skia could not draw this style: fall back to the legacy sample.
            style, script = self._skia_request
            self._skia_request = None
            self._request_legacy_sample(style, script)

    def _request_legacy_sample(self, style: Style, script: str) -> None:
        self._render_generation += 1
        self._pending_render = (self._render_generation, style, script)
        self.set_rendering(True)
        self._render_debounce.start()

    def cancel_sample(self) -> None:
        """浮窗隐藏后停止派发；已经运行的任务仍可安全收尾。"""
        self._render_generation += 1
        self._pending_render = None
        self._render_debounce.stop()
        self._sample = QPixmap()
        self._skia.clear()
        self._skia_request = None
        self.set_rendering(False)

    def _dispatch_render(self) -> None:
        if self._active_render_task is not None or self._pending_render is None:
            return
        generation, style, script = self._pending_render
        self._pending_render = None
        fit_size = None
        if self._fit_to_window:
            fit_size = self.size() - QSize(self._padding * 2, self._padding * 2)
        task = _FontSampleRenderTask(
            style, script, generation,
            max_ink_size=self._render_limit,
            fit_size=fit_size,
            device_pixel_ratio=self.devicePixelRatioF(),
        )
        self._active_render_task = task
        task.signals.completed.connect(self._on_render_completed, Qt.ConnectionType.QueuedConnection)
        task.signals.failed.connect(self._finish_render_task, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(task)

    def _on_render_completed(self, image: QImage, generation: int) -> None:
        if generation == self._render_generation:
            self.apply_sample(image)
        self._finish_render_task()

    def _finish_render_task(self) -> None:
        self._active_render_task = None
        if self._pending_render is None:
            self.set_rendering(False)
        elif not self._render_debounce.isActive():
            self._dispatch_render()

    def set_rendering(self, rendering: bool) -> None:
        if self._rendering == bool(rendering):
            return
        self._rendering = bool(rendering)
        bind(self.setAccessibleName, "字体预览（正在渲染）" if rendering else "字体预览")
        self.update()

    def apply_sample(self, image: QImage) -> None:
        sample = QPixmap.fromImage(image)
        self._sample = sample
        self.update()

    @classmethod
    def _fit_sample_image(
        cls, image: QImage, *, max_ink_size: Optional[QSize] = None
    ) -> QImage:
        limit = max_ink_size or cls._MAX_INK_SIZE
        logical_size = image.deviceIndependentSize().toSize()
        if not image.isNull() and (
            logical_size.width() > limit.width()
            or logical_size.height() > limit.height()
        ):
            dpr = image.devicePixelRatio() or cls._SUPERSAMPLE
            image = image.scaled(
                QSize(
                    round(limit.width() * dpr),
                    round(limit.height() * dpr),
                ),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            image.setDevicePixelRatio(dpr)
        return image

    @staticmethod
    def _font(
        family: Optional[str], size: int, weight: Optional[int], italic: bool
    ) -> QFont:
        # 与正式渲染同一套「字重→实例」统一口径，保证预览字形/宽度一致。
        return build_weight_font(
            resolve_qt_font_family(family or "Microsoft YaHei UI"),
            int(size),
            int(weight or 400),
            italic=bool(italic),
        )

    @staticmethod
    def _color(value: str, fallback: str = "#FFFFFF") -> QColor:
        from ....domain.color import display_hex, linear_rgba
        color = QColor(display_hex(value) if linear_rgba(value) is not None else value)
        return color if color.isValid() else QColor(fallback)

    @classmethod
    def _brush(cls, fill, rect: QRectF) -> QBrush:
        mode = getattr(fill, "mode", "solid")
        fallback = getattr(fill, "color", "#FFFFFF")
        if mode in {
            "gradient_horizontal",
            "gradient_vertical",
            "gradient_radial",
            "split_vertical",
        }:
            from krok_helper.subtitle_render.engine.render.effects.fills import (
                brush_for_fill,
            )

            return brush_for_fill(fill, rect)
        if mode == "image" and getattr(fill, "image_path", ""):
            image = QImage(str(fill.image_path))
            if not image.isNull():
                brush = QBrush()
                brush.setTextureImage(image)
                transform = QTransform()
                scale = max(float(getattr(fill, "image_scale_pct", 100)), 1.0) / 100.0
                transform.translate(rect.left(), rect.top())
                transform.scale(scale, scale)
                brush.setTransform(transform)
                return brush
        return QBrush(cls._color(fallback))

    @classmethod
    def _render_sample_image(
        cls,
        style: Style,
        script: str,
        *,
        max_ink_size: Optional[QSize] = None,
        fit_size: Optional[QSize] = None,
        device_pixel_ratio: float = 1.0,
    ) -> QImage:
        """绘制同一套样式；浮窗按可用区域缩放，嵌入预览沿用原有尺寸限制。"""
        if fit_size is not None and fit_size.isEmpty():
            return QImage()
        latin = script == "latin"
        main_text = "LinK" if latin else "人"
        ruby_text = "link" if latin else "ひと"
        # Keep this an isolated sample renderer: only reuse the production
        # glyph/font/layer primitives.  Calling paint_frame here would also
        # traverse project overlays (notably titles), which do not belong in
        # the compact role preview.
        main_style = _main_script_stroke_style(style, main_text)
        ruby_style = _ruby_script_stroke_style(style, ruby_text)
        main_font = _build_latin_font(main_style) if latin else _build_font(main_style)
        main_metrics = QFontMetrics(main_font)
        main_baseline = 0
        main_advance = max(main_metrics.horizontalAdvance(main_text), 1)
        main_rect = QRectF(
            0,
            main_baseline - main_metrics.ascent(),
            main_advance,
            main_metrics.height(),
        )
        main_path = QPainterPath()
        main_path.addText(0, main_baseline, main_font, main_text)

        ruby_font = _build_ruby_font_for_text(ruby_style, ruby_text)
        ruby_metrics = QFontMetrics(ruby_font)
        ruby_advance = max(ruby_metrics.horizontalAdvance(ruby_text), 1)
        ruby_x = (main_advance - ruby_advance) / 2.0
        ruby_baseline = _ruby_baseline_y(
            main_baseline,
            _n3_char_box_ascent(
                main_metrics,
                main_font.pixelSize(),
                main_style.stroke_width_px,
            ),
            ruby_metrics,
            ruby_style,
            font_size_px=ruby_font.pixelSize(),
        )
        ruby_rect = QRectF(
            ruby_x,
            ruby_baseline - ruby_metrics.ascent(),
            ruby_advance,
            ruby_metrics.height(),
        )
        ruby_path = QPainterPath()
        ruby_path.addText(ruby_x, ruby_baseline, ruby_font, ruby_text)
        colors = effective_karaoke_colors(style)
        stroke = max(int(main_style.stroke_width_px), 0)
        stroke2 = _main_stroke2_width(main_style)
        ruby_stroke = _ruby_stroke_width(ruby_style)
        ruby_stroke2 = _ruby_stroke2_width(ruby_style)
        # The formal N3 metric boxes can touch when ruby_gap_px == 0.  Some
        # typefaces overhang those boxes, and thick outlines then overlap even
        # though their baselines are correct.  The compact preview has no line
        # layout around it to hide that collision, so move ruby only by the
        # measured excess of the two *actual* outlined paths.
        main_ink_top = main_path.boundingRect().top() - (stroke + stroke2) / 2.0
        ruby_ink_bottom = (
            ruby_path.boundingRect().bottom() + (ruby_stroke + ruby_stroke2) / 2.0
        )
        collision = ruby_ink_bottom - main_ink_top
        if collision >= 0.0:
            ruby_shift_y = -(collision + 1.0)
            ruby_path.translate(0, ruby_shift_y)
            ruby_rect.translate(0, ruby_shift_y)
            ruby_baseline += ruby_shift_y
        shadow = QPoint(
            max(
                abs(_shadow_offset_x(main_style, after=False)),
                abs(_shadow_offset_x(main_style, after=True)),
            ),
            max(
                abs(_shadow_offset_y(main_style, after=False)),
                abs(_shadow_offset_y(main_style, after=True)),
            ),
        )
        ruby_shadow = QPoint(
            max(
                abs(_ruby_shadow_dx(ruby_style, after=False)),
                abs(_ruby_shadow_dx(ruby_style, after=True)),
            ),
            max(
                abs(_ruby_shadow_dy(ruby_style, after=False)),
                abs(_ruby_shadow_dy(ruby_style, after=True)),
            ),
        )
        main_before_kind = _decoration_kind_for_state(main_style, after=False)
        main_after_kind = _decoration_kind_for_state(main_style, after=True)
        ruby_before_kind = _ruby_decoration_kind(ruby_style, after=False)
        ruby_after_kind = _ruby_decoration_kind(ruby_style, after=True)
        main_shadow_blur = max(int(main_style.shadow_blur_px), 0)
        main_shadow_spread = max(int(main_style.shadow_spread_px), 0)
        main_shadow_extra = (
            main_shadow_blur + main_shadow_spread
            if main_before_kind in {"shadow", "both"}
            or main_after_kind in {"shadow", "both"}
            else 0
        )
        r_scale = _ruby_scale(ruby_style)
        ruby_shadow_blur = max(
            int(ruby_style.ruby_shadow_blur_px)
            if ruby_style.ruby_shadow_blur_px is not None
            else _scaled_px(main_shadow_blur, r_scale),
            0,
        )
        ruby_shadow_spread = max(
            int(ruby_style.ruby_shadow_spread_px)
            if ruby_style.ruby_shadow_spread_px is not None
            else _scaled_px(main_shadow_spread, r_scale),
            0,
        )
        ruby_shadow_extra = (
            ruby_shadow_blur + ruby_shadow_spread
            if ruby_before_kind in {"shadow", "both"}
            or ruby_after_kind in {"shadow", "both"}
            else 0
        )
        main_glow_extent = (
            max(
                _glow_extent(
                    stroke,
                    stroke2,
                    max(int(main_style.glow_before_radius_px), 0),
                ),
                _glow_extent(
                    stroke,
                    stroke2,
                    max(int(main_style.glow_after_radius_px), 0),
                ),
            )
            if main_before_kind in {"glow", "both"}
            or main_after_kind in {"glow", "both"}
            else 0
        )
        ruby_glow_before = _ruby_glow_radius(ruby_style, after=False)
        ruby_glow_after = _ruby_glow_radius(ruby_style, after=True)
        ruby_glow_extent = (
            max(
                _glow_extent(
                    ruby_stroke,
                    ruby_stroke2,
                    ruby_glow_before,
                ),
                _glow_extent(
                    ruby_stroke,
                    ruby_stroke2,
                    ruby_glow_after,
                ),
            )
            if ruby_before_kind in {"glow", "both"}
            or ruby_after_kind in {"glow", "both"}
            else 0
        )
        bounds = main_rect.united(ruby_rect)
        if fit_size is not None:
            # 斜体及部分字体的墨迹会伸出度量框，放大时仍要给这些笔画留空间。
            bounds = bounds.united(main_path.boundingRect()).united(ruby_path.boundingRect())
        margin = max(
            stroke + stroke2,
            ruby_stroke + ruby_stroke2,
            abs(shadow.x()) + main_shadow_extra,
            abs(shadow.y()) + main_shadow_extra,
            abs(ruby_shadow.x()) + ruby_shadow_extra,
            abs(ruby_shadow.y()) + ruby_shadow_extra,
            main_glow_extent,
            ruby_glow_extent,
        ) + 4
        bounds = bounds.adjusted(-margin, -margin, margin, margin)
        scale = cls._SUPERSAMPLE
        density = scale
        material_scale = scale
        if fit_size is not None:
            # 样字在窗口中的逻辑倍率与屏幕采样密度分开，否则 Qt 会抵消放大效果。
            zoom = min(fit_size.width() / bounds.width(), fit_size.height() / bounds.height())
            logical_width, logical_height = bounds.width() * zoom, bounds.height() * zoom
            # 柔化阴影需要数个浮点工作缓冲；超大窗口仍铺满显示，但限制后台图像分配。
            pixel_budget = 1024 ** 2 if main_shadow_extra or ruby_shadow_extra else 4096 * 2160
            density = min(
                max(1.0, device_pixel_ratio),
                math.sqrt(pixel_budget / (logical_width * logical_height)),
                8192 / max(logical_width, logical_height),
            )
            scale = zoom * density
            # 材质纹理单独采样，限制玻璃等逐像素效果的工作量；字形边缘始终按目标分辨率绘制。
            material_scale = min(scale, 768 / max(bounds.width(), bounds.height()))
        # 浮窗向下取整，防止小数 DPR 或非整数比例使成图溢出可用区域。
        pixel_extent = math.floor if fit_size is not None else math.ceil
        image = QImage(
            max(pixel_extent(bounds.width() * scale), 1),
            max(pixel_extent(bounds.height() * scale), 1),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        image.fill(Qt.GlobalColor.transparent)
        material_override = _material_brush_override(
            _sample_material_factory(
                colors,
                effective_ruby_karaoke_colors(ruby_style),
                supersample=material_scale,
                margin=float(max(stroke + stroke2, ruby_stroke + ruby_stroke2)),
                glass_groups=((main_path,), (ruby_path,)),
            )
        )
        material_override.__enter__()
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            if fit_size is not None:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.scale(scale, scale)
            painter.translate(-bounds.left(), -bounds.top())
            main_fill_rect = _ink_fill_rect(
                main_path,
                main_rect,
                math.ceil((stroke + stroke2) / 2),
            )
            ruby_fill_rect = _ink_fill_rect(
                ruby_path,
                ruby_rect,
                math.ceil((ruby_stroke + ruby_stroke2) / 2),
            )
            if bool(getattr(style, "ruby_colors_follow_main", True)) and any(
                getattr(getattr(state, layer, None), "mode", "solid")
                in {
                    "gradient_horizontal",
                    "gradient_vertical",
                    "gradient_radial",
                    "split_vertical",
                }
                and getattr(getattr(state, layer, None), "gradient_space", "glyph") == "line"
                for state in (colors.before, colors.after)
                for layer in ("text", "stroke", "stroke2")
            ):
                combined_fill_rect = main_fill_rect.united(ruby_fill_rect)
                main_fill_rect = combined_fill_rect
                ruby_fill_rect = combined_fill_rect
            ruby_colors = effective_ruby_karaoke_colors(ruby_style)
            custom_main = (
                main_before_kind == "both"
                or main_after_kind == "both"
                or main_shadow_extra > 0
                or colors.before.glow is not None
                or colors.after.glow is not None
            )
            custom_ruby = (
                ruby_before_kind == "both"
                or ruby_after_kind == "both"
                or ruby_shadow_extra > 0
                or ruby_colors.before.glow is not None
                or ruby_colors.after.glow is not None
            )
            if custom_main:
                _paint_sample_shadow_layer(
                    painter,
                    image.size(),
                    bounds,
                    scale,
                    path=main_path,
                    rect=main_rect,
                    fill_rect=main_fill_rect,
                    horizontal_fill_rect=None,
                    outline_width=float(stroke + stroke2),
                    ratio=0.5,
                    colors=colors,
                    before_active=main_before_kind in {"shadow", "both"},
                    after_active=main_after_kind in {"shadow", "both"},
                    before_offset=(
                        _shadow_offset_x(main_style, after=False),
                        _shadow_offset_y(main_style, after=False),
                    ),
                    after_offset=(
                        _shadow_offset_x(main_style, after=True),
                        _shadow_offset_y(main_style, after=True),
                    ),
                    blur_px=main_shadow_blur,
                    spread_px=main_shadow_spread,
                )
                main_draw_style = replace(
                    main_style,
                    decoration_before_sync=False,
                    decoration_kind=(
                        "glow" if main_after_kind in {"glow", "both"} else "none"
                    ),
                    decoration_kind_before=(
                        "glow" if main_before_kind in {"glow", "both"} else "none"
                    ),
                )
                main_draw_colors = _colors_with_glow_in_shadow_slot(colors)
            else:
                main_draw_style = main_style
                main_draw_colors = colors
            _paint_char_karaoke_stack(
                painter,
                main_path,
                main_rect,
                char_x=round(main_rect.left()),
                char_width=max(round(main_rect.width()), 1),
                baseline_y=main_baseline,
                metrics=main_metrics,
                colors=main_draw_colors,
                style=main_draw_style,
                ratio=0.5,
                clip_rect=main_rect,
                # 与主渲染 n3_main_fill_rect 同口径：拼色/纵渐变按墨水并集
                # 锚定，预览所见即成片所得。
                fill_rect=main_fill_rect,
            )
            if custom_ruby:
                _paint_sample_shadow_layer(
                    painter,
                    image.size(),
                    bounds,
                    scale,
                    path=ruby_path,
                    rect=ruby_rect,
                    fill_rect=ruby_fill_rect,
                    horizontal_fill_rect=main_rect,
                    outline_width=float(ruby_stroke + ruby_stroke2),
                    ratio=0.5,
                    colors=ruby_colors,
                    before_active=ruby_before_kind in {"shadow", "both"},
                    after_active=ruby_after_kind in {"shadow", "both"},
                    before_offset=(
                        _ruby_shadow_dx(ruby_style, after=False),
                        _ruby_shadow_dy(ruby_style, after=False),
                    ),
                    after_offset=(
                        _ruby_shadow_dx(ruby_style, after=True),
                        _ruby_shadow_dy(ruby_style, after=True),
                    ),
                    blur_px=ruby_shadow_blur,
                    spread_px=ruby_shadow_spread,
                )
                ruby_draw_style = replace(
                    ruby_style,
                    decoration_before_sync=False,
                    ruby_colors_follow_main=False,
                    ruby_karaoke_colors=_colors_with_glow_in_shadow_slot(ruby_colors),
                    ruby_decoration_kind=(
                        "glow" if ruby_after_kind in {"glow", "both"} else "none"
                    ),
                    ruby_decoration_kind_before=(
                        "glow" if ruby_before_kind in {"glow", "both"} else "none"
                    ),
                )
            else:
                ruby_draw_style = ruby_style
            _paint_ruby_karaoke_fragment(
                painter,
                ruby_path,
                ruby_rect,
                0.5,
                ruby_draw_style,
                fill_rect=ruby_fill_rect,
                horizontal_fill_rect=main_rect,
            )
        finally:
            painter.end()
            material_override.__exit__(None, None, None)
        image.setDevicePixelRatio(density)
        if fit_size is not None:
            return image
        return cls._fit_sample_image(image, max_ink_size=max_ink_size)

    @classmethod
    def _render_sample(cls, style: Style, script: str) -> QPixmap:
        """Synchronous compatibility helper used only by focused renderer tests."""
        return QPixmap.fromImage(cls._render_sample_image(style, script))

    def _paint_skia_sample(self, painter: QPainter) -> None:
        """Fit the cropped Skia sample like the legacy sample image."""
        image = self._skia.frame(FONT_SAMPLE_TIME_MS)
        if image is None or image.isNull():
            return
        logical = QSize(max(round(image.width() / self._skia_scale), 1),
                        max(round(image.height() / self._skia_scale), 1))
        if self._fit_to_window:
            area = QRectF(self.rect()).adjusted(self._padding, self._padding, -self._padding, -self._padding)
            size = QSizeF(logical).scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
        else:
            limit = self._max_ink_size
            size = QSizeF(logical)
            if logical.width() > limit.width() or logical.height() > limit.height():
                size = size.scaled(QSizeF(limit), Qt.AspectRatioMode.KeepAspectRatio)
            area = QRectF(self.rect())
        target = QRectF(QPointF(), size)
        target.moveCenter(area.center())
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(target, image)
        painter.restore()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            colors = palette()
            if self._fit_to_window:
                # 浮窗内是展示面，使用 Fluent 卡片的中性细边框，便于辨认样字本身的描边。
                painter.setBrush(QColor(colors.card_bg))
                frame_pen = QPen(QColor(colors.card_border), 1)
            else:
                painter.setBrush(QColor("#202124" if colors.is_dark else "#F3F5F8"))
                border = QColor(colors.input_border_focus)
                frame_pen = QPen(border if border.isValid() else QColor("#FF5A6F"), 1.5)
                if self.hasFocus():
                    frame_pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(frame_pen)
            painter.drawRoundedRect(
                QRectF(self.rect()).adjusted(1, 1, -1, -1), 10, 10
            )
            if self._skia.ready:
                self._paint_skia_sample(painter)
            elif not self._sample.isNull():
                logical = self._sample.deviceIndependentSize()
                if self._fit_to_window:
                    # 拖动边框时先等比显示上一帧，新的清晰样字在后台完成后替换。
                    area = QRectF(self.rect()).adjusted(
                        self._padding, self._padding, -self._padding, -self._padding
                    )
                    size = logical.scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
                    target = QRectF(QPointF(), size)
                    target.moveCenter(area.center())
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                    painter.drawPixmap(target, self._sample, QRectF(self._sample.rect()))
                else:
                    painter.drawPixmap(
                        round((self.width() - logical.width()) / 2),
                        round((self.height() - logical.height()) / 2),
                        self._sample,
                    )
            if self._rendering and (not self._fit_to_window or self._sample.isNull()):
                overlay = QRectF(self.rect()).adjusted(2, 2, -2, -2)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(
                    QColor(20, 20, 20, 150)
                    if palette().is_dark
                    else QColor(255, 255, 255, 190)
                )
                painter.drawRoundedRect(overlay, 9, 9)
                painter.setPen(QColor("#F4F4F5" if palette().is_dark else "#374151"))
                painter.drawText(
                    overlay,
                    Qt.AlignmentFlag.AlignCenter,
                    t("正在渲染…"),
                )
        finally:
            painter.end()


class _FontSampleRenderSignals(QObject):
    completed = Signal(QImage, int)
    failed = Signal(int)


class _FontSampleRenderTask(QRunnable):
    """QImage-only worker; it never creates or touches a QWidget/QPixmap."""

    def __init__(
        self,
        style: Style,
        script: str,
        generation: int,
        *,
        max_ink_size: Optional[QSize] = None,
        fit_size: Optional[QSize] = None,
        device_pixel_ratio: float = 1.0,
    ) -> None:
        super().__init__()
        self._style = style
        self._script = script
        self._generation = generation
        self._max_ink_size = max_ink_size
        self._fit_size = fit_size
        self._device_pixel_ratio = device_pixel_ratio
        self.signals = _FontSampleRenderSignals()

    def run(self) -> None:
        try:
            if self._fit_size is not None:
                image = _FontSampleCanvas._render_sample_image(
                    self._style, self._script, fit_size=self._fit_size,
                    device_pixel_ratio=self._device_pixel_ratio,
                )
            elif self._max_ink_size is None:
                image = _FontSampleCanvas._render_sample_image(
                    self._style,
                    self._script,
                )
            else:
                image = _FontSampleCanvas._render_sample_image(
                    self._style,
                    self._script,
                    max_ink_size=self._max_ink_size,
                )
        except Exception:
            self.signals.failed.emit(self._generation)
            return
        self.signals.completed.emit(image, self._generation)


def _scheme_display_name(scheme_key: str) -> str:
    """角色导航的方案键转显示名：全局键之外都带 ``custom:`` 前缀。"""
    if scheme_key == "custom:标题":
        return t("标题")
    if scheme_key.startswith("custom:"):
        return scheme_key.removeprefix("custom:")
    return t("全局默认")


class _RoleSampleButton(_FontSampleCanvas):
    """整块角色样字响应鼠标和键盘，预设管理器的小样仍只用于展示。"""

    activated = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(
            parent, max_ink_size=self._COMPACT_MAX_INK_SIZE, padding=self._COMPACT_PADDING
        )
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        bind(self.setToolTip, "点击打开独立预览")
        bind(self.setAccessibleDescription, "点击打开独立预览")

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.activated.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if not event.isAutoRepeat():
                self.activated.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _FontSampleWindow(FramelessDialog):
    """沿用渲染模块取色器的 Fluent 窗框，以非模态方式独立查看样字。"""

    renderRequested = Signal()

    def __init__(self, owner: QWidget) -> None:
        super().__init__(owner)
        self._host_window = owner.window()
        self._host_window.installEventFilter(self)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setObjectName("SubtitleRoleSampleWindow")
        self.setTitleBar(FluentTitleBar(self))
        self.titleBar.titleLabel.setTextFormat(Qt.TextFormat.PlainText)
        self.windowTitleChanged.connect(self.titleBar.titleLabel.setToolTip)
        self.titleBar.setFixedHeight(36)
        self.titleBar.hBoxLayout.setContentsMargins(16, 0, 0, 0)
        self.titleBar.iconLabel.hide()
        self.titleBar.minBtn.hide()
        self.titleBar.maxBtn.hide()
        self.titleBar.setDoubleClickEnabled(False)
        icon_tip(self.titleBar.closeBtn, "关闭样字预览")
        self.canvas = _FontSampleCanvas(self, fit_to_window=True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        # 将标题栏纳入布局，拉伸后关闭按钮始终贴右，整条标题栏都能用来拖动。
        layout.addWidget(self.titleBar)
        body = QVBoxLayout()
        body.setContentsMargins(12, 4, 12, 12)
        body.addWidget(self.canvas)
        layout.addLayout(body, 1)
        themed(self, lambda: f"QDialog#SubtitleRoleSampleWindow {{ background: {palette().shell_bg}; }}")
        self.titleBar.raise_()
        self.setMinimumSize(200, 144)
        self.resize(360, 260)

    def eventFilter(self, watched, event):  # noqa: N802
        # 内嵌小样可能早已隐藏，直接监听宿主，关闭工作台时一并收起浮窗。
        if (event.type() == QEvent.Type.Hide and watched is getattr(self, "_host_window", None)
                and not watched.isMinimized()):
            self.hide()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if self.isVisible():
            self.renderRequested.emit()

    def event(self, event):
        result = super().event(event)
        # 拖到另一台 DPI 不同的显示器时，即使逻辑尺寸没变也需要重新采样。
        if event.type() == QEvent.Type.DevicePixelRatioChange and self.isVisible():
            self.renderRequested.emit()
        return result

    def hideEvent(self, event):  # noqa: N802
        self.canvas.cancel_sample()
        # 关闭按钮可能尚未来得及收到鼠标移出事件，复用浮窗时须恢复标题栏的可拖动状态。
        self.titleBar.closeBtn.setDown(False)
        self.titleBar.closeBtn.setState(TitleBarButtonState.NORMAL)
        super().hideEvent(event)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self.renderRequested.emit()


class _FontPreviewWidget(QWidget):
    """Small embedded sample owned exclusively by ``PropertyPanel``."""

    def __init__(self, parent: QWidget, *, compact: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("SubtitleFontPreviewWidget")
        self._sample_window: Optional[_FontSampleWindow] = None
        self._sample_window_requested = False
        self._sample_window_context_allowed = True
        self._compact = bool(compact)
        if self._compact:
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(0)
            strip = QFrame(self)
            strip.setObjectName("SubtitleFontPreviewStrip")
            themed(
                strip,
                lambda: (
                    "QFrame#SubtitleFontPreviewStrip { "
                    f"background: {palette().shell_bg}; "
                    f"border: 1px solid {palette().input_border}; "
                    "border-radius: 8px; "
                    "}"
                ),
            )
            strip_layout = QHBoxLayout(strip)
            strip_layout.setContentsMargins(12, 6, 8, 6)
            strip_layout.setSpacing(12)

            info_layout = QVBoxLayout()
            info_layout.setContentsMargins(0, 0, 0, 0)
            info_layout.setSpacing(2)
            info_layout.addStretch(1)
            self.title_label = caption(QLabel("样式预览", strip))
            self.title_label.setObjectName("SubtitleFontPreviewTitle")
            themed(
                self.title_label,
                lambda: (
                    "QLabel#SubtitleFontPreviewTitle { "
                    f"color: {palette().title_text}; "
                    "font-size: 9pt; "
                    "font-weight: 600; "
                    "border: 0; "
                    "}"
                ),
            )
            info_layout.addWidget(self.title_label)
            self.target_caption = QLabel(strip)
            self.target_caption.setObjectName("SubtitleFontPreviewTargetCaption")
            self.target_caption.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
            self.target_caption.setMinimumWidth(80)
            self.target_caption.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
            )
            info_layout.addWidget(self.target_caption)
            info_layout.addStretch(1)
            strip_layout.addLayout(info_layout, 1)

            self.canvas = _RoleSampleButton(strip)
            self.canvas.activated.connect(self._open_sample_window)
            strip_layout.addWidget(self.canvas, 0, Qt.AlignmentFlag.AlignVCenter)
            outer.addWidget(strip)
            self.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
        else:
            layout = QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(4)
            self.canvas = _FontSampleCanvas(self)
            layout.addWidget(self.canvas)
            # 预览图常驻一行「编辑对象」题注：用户注意力在下方控件上时，
            # 这里是页面上唯一持续标明当前改的是谁的地方。
            self.target_caption = QLabel(self)
            self.target_caption.setObjectName("SubtitleFontPreviewTargetCaption")
            self.target_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(self.target_caption)
        self.target_caption.setTextFormat(Qt.TextFormat.PlainText)
        themed(
            self.target_caption,
            lambda: (
                "QLabel#SubtitleFontPreviewTargetCaption { "
                f"color: {palette().text_secondary}; "
                "font-size: 8.5pt; "
                "border: 0; "
                "}"
            ),
        )
        self._style = Style()
        self._scheme_key = "global"
        self._script = "japanese"
        self._sample_text = "人"
        self._ruby_text = "ひと"
        self._refresh_sample()

    def sample_window_visible(self) -> bool:
        return self._sample_window is not None and self._sample_window.isVisible()

    def set_sample_window_context_allowed(self, allowed: bool) -> None:
        """切页或导出仅暂时隐藏浮窗；返回编辑区时沿用用户上次的开关和窗口位置。"""
        self._sample_window_context_allowed = allowed
        if self._sample_window is not None:
            self._sample_window.setVisible(allowed and self._sample_window_requested)

    def _sample_window_dismissed(self) -> None:
        """只有用户关窗或按 Esc 时才取消后续恢复，普通 hide 不会结束对话框。"""
        self._sample_window_requested = False

    def _open_sample_window(self) -> None:
        """每个角色页复用一个浮窗，再次点击时保留用户选好的窗口位置和大小。"""
        if self._sample_window is None:
            self._sample_window = _FontSampleWindow(self)
            self._sample_window.renderRequested.connect(self._refresh_sample_window)
            self._sample_window.rejected.connect(self._sample_window_dismissed)
        self._sample_window_requested = True
        if self._sample_window_context_allowed:
            self._sample_window.show()
            self._sample_window.raise_()
            self._sample_window.activateWindow()

    def _refresh_sample_window(self) -> None:
        if self.sample_window_visible():
            bind(self._sample_window.setWindowTitle, "样式预览 · {name}",
                 name=_scheme_display_name(self._scheme_key))
            self._sample_window.canvas.request_sample(self._resolved_style, self._script)

    def set_preview_state(self, style: Style, scheme_key: str, script: str) -> None:
        self._style = replace(
            style,
            title_overlays=[],
            lit_enabled=False,
            layouts=[],
            viewport_align="center",
            viewport_offset_x=0,
            viewport_offset_y=0,
            viewport_scale_pct=100,
            viewport_rotation_deg=0,
            line_y_position="center",
            line_y_margin_px=0,
            dual_line_layout=False,
            line_horizontal_layout="center",
            line_alignments=["center"],
            horizontal_margin_px=0,
            smart_horizontal="none",
            entry_anim="none",
            entry_lead_ms=0,
            exit_anim="none",
            exit_fade_ms=0,
            right_to_left=False,
            vertical=False,
        )
        self._scheme_key = str(scheme_key or "global")
        self._script = "latin" if script == "latin" else "japanese"
        self._refresh_sample()

    def _refresh_sample(self) -> None:
        bind(self.target_caption.setText, "编辑对象：{name}", name=_scheme_display_name(self._scheme_key))
        role_label = (
            self._scheme_key.removeprefix("custom:")
            if self._scheme_key.startswith("custom:")
            else None
        )
        self._sample_text = "LinK" if self._script == "latin" else "人"
        self._ruby_text = "リンク" if self._script == "latin" else "ひと"
        self._resolved_style = _resolve_font_preview_families(
            style_for_role(self._style, role_label)
        )
        if not self.isHidden() or not self.sample_window_visible():
            self.canvas.request_sample(self._resolved_style, self._script)
        self._refresh_sample_window()
