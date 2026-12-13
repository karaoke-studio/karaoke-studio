"""Asynchronous compact font preview controls for subtitle properties."""

from __future__ import annotations

from dataclasses import replace
from typing import Optional

from ..text import bind, caption, icon_tip, t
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
from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role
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
        key = ("font_sample", script, round(scale, 3), value_signature(style))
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
        # 宿主随后用 set_preview_state 传入真实样式；构造时的默认样式不值得请求一次 Skia 渲染。
        self._has_preview_state = False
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
        if not self.isHidden() or not self.sample_window_visible():
            self.canvas.request_sample(self._resolved_style, self._script)
        self._refresh_sample_window()
