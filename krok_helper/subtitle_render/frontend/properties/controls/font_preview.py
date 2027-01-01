"""Asynchronous compact font preview controls for subtitle properties."""

from __future__ import annotations

from dataclasses import replace
from typing import Optional

from ..text import bind, icon_tip, t
from .skia_thumbnail_clips import FONT_SAMPLE_TIME_MS, font_sample_clip
from .skia_thumbnail_service import SkiaThumbnailSlot

from PyQt6.QtCore import (
    QEvent,
    QPointF,
    QRectF,
    QSize,
    QSizeF,
    Qt,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import (
    QColor,
    QPainter,
    QPen,
)
from PyQt6.QtWidgets import (
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentTitleBar
from qframelesswindow import FramelessDialog
from qframelesswindow.titlebar.title_bar_buttons import TitleBarButtonState

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role
from krok_helper.subtitle_render.engine.text.font_capabilities import capabilities_generation
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.n3.font_catalog import resolve_qt_font_family


def _resolve_font_preview_families(style: Style) -> Style:
    """Materialize Qt runtime family names before the Skia sample is requested.

    Project/N3 styles intentionally preserve localized display names; resolve
    them on the GUI thread so the thumbnail worker receives registry names.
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
    _SUPERSAMPLE = 3.0
    _CANVAS_SIZE = QSize(
        _MAX_INK_SIZE.width() + _PADDING * 2,
        _MAX_INK_SIZE.height() + _PADDING * 2,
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
        self._rendering = False
        bind(self.setAccessibleName, "字体预览")
        self._max_ink_size = QSize(max_ink_size or self._MAX_INK_SIZE)
        self._padding = self._PADDING if padding is None else int(padding)
        self._fit_to_window = fit_to_window
        if not fit_to_window:
            self.setFixedSize(
                self._max_ink_size + QSize(self._padding * 2, self._padding * 2)
            )
        # Skia Raster draws the sample; without a Skia sidecar the canvas stays empty.
        self._skia = SkiaThumbnailSlot(self, on_change=self._on_skia_sample)
        self._skia_scale = 1.0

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
        key = ("font_sample", script, round(scale, 3), value_signature(style), capabilities_generation())
        self._skia.show(key, lambda: font_sample_clip(style, script, scale))
        self._skia_scale = scale
        self.set_rendering(self._skia.active and not self._skia.ready)
        self.update()

    def _on_skia_sample(self) -> None:
        if self._skia.ready or not self._skia.active:
            self.set_rendering(False)
        self.update()

    def cancel_sample(self) -> None:
        """浮窗隐藏后停止派发；已经运行的任务仍可安全收尾。"""
        self._skia.clear()
        self.set_rendering(False)

    def set_rendering(self, rendering: bool) -> None:
        if self._rendering == bool(rendering):
            return
        self._rendering = bool(rendering)
        bind(self.setAccessibleName, "字体预览（正在渲染）" if rendering else "字体预览")
        self.update()

    def _paint_skia_sample(self, painter: QPainter) -> None:
        """Fit the cropped Skia sample into the canvas."""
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
            if self._rendering:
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


def _scheme_display_name(scheme_key: str) -> str:
    """角色导航的方案键转显示名：全局键之外都带 ``custom:`` 前缀。"""
    if scheme_key == "custom:标题":
        return t("标题")
    if scheme_key.startswith("custom:"):
        return scheme_key.removeprefix("custom:")
    return t("全局默认")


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
        # 切换属性页时保留浮窗，关闭工作台时一并收起。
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
    """Embedded preview for the preset manager."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("SubtitleFontPreviewWidget")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.canvas = _FontSampleCanvas(self)
        layout.addWidget(self.canvas)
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
        # 宿主随后用 set_preview_state 传入真实样式；构造时的默认样式不值得请求一次 Skia 渲染。
        self._has_preview_state = False
        self._refresh_sample()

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
        self._has_preview_state = True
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
            # The sample contains one unlabelled cell. The selected role
            # has already been applied, so no other schemes participate.
            replace(style_for_role(self._style, role_label), custom_style_schemes={})
        )
        if not self._has_preview_state:
            return
        self.canvas.request_sample(self._resolved_style, self._script)
