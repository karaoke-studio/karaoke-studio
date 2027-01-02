"""Reusable color-entry and screen-picking controls for property editors."""

from __future__ import annotations

import logging
import colorsys
from typing import Callable, Optional

from ...domain.color import (MAX_LINEAR_CHANNEL, display_hex, hsv_linear, linear_color,
                            linear_hsv, linear_rgba, rgba_float, srgb_to_linear, linear_to_srgb)

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSignalBlocker, QTimer, Qt, pyqtSignal as Signal
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QScreen,
)
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    FluentIcon as FIF,
    FluentTitleBar,
    CaptionLabel,
    DoubleSpinBox,
    LineEdit as FluentLineEdit,
    RoundMenu,
    PrimaryPushButton,
    PushButton as FluentPushButton,
    ScrollArea as FluentScrollArea,
    ToolButton as FluentToolButton,
    TransparentToolButton,
)
from qframelesswindow import FramelessDialog
from qframelesswindow.titlebar.title_bar_buttons import TitleBarButtonState

from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.ui_kit import foreground_icon, workbench_ui_fonts
from krok_helper.workspace_switcher import WorkspaceSwitcher
from krok_helper.subtitle_render.settings.recent_colors import (
    CUSTOM_COLOR_SLOTS, RECENT_COLOR_LIMIT, CustomColorStore, RecentColorStore,
)
from krok_helper.subtitle_render.settings.store import SubtitleRenderSettingsStore
from .color_picker_widgets import ColorChannelSlider, ColorTile, HueSaturationPlane, HueSaturationWheel, paint_checkerboard
from .text import bind, caption, t
from krok_helper.localization import refresh_bound_text


COLOR_COMMIT_DEBOUNCE_MS = 250
"""Delay used to coalesce live hexadecimal color edits."""

def _normalize_hex(value: str, fallback: str = "#000000") -> str:
    try:
        linear = linear_rgba(value)
        if linear is not None:
            return linear_color(linear)
    except ValueError:
        value = fallback
    color = QColor(value)
    if not color.isValid():
        color = QColor(fallback)
    name_format = (
        QColor.NameFormat.HexArgb
        if color.alpha() < 255
        else QColor.NameFormat.HexRgb
    )
    return color.name(name_format).upper()


def display_color(value: str, exposure: float = 0) -> QColor:
    try:
        return QColor(display_hex(value, exposure)) if linear_rgba(value) is not None else QColor(value)
    except ValueError:
        return QColor()


class ColorSelection(QColor):
    """Qt display color plus the unquantized value committed by the editor."""
    def __init__(self, color: QColor, value: str):
        super().__init__(color)
        self.color_value = value


def editing_color(value: str) -> QColor:
    return ColorSelection(display_color(value), value)


def selected_color_value(color: QColor) -> str:
    return color.color_value if isinstance(color, ColorSelection) else color.name(QColor.NameFormat.HexArgb)


def _parse_hex_color(value: str) -> Optional[str]:
    """Parse common RGB/ARGB hex input, with or without a leading hash."""
    digits = value.strip()
    try:
        if linear_rgba(digits) is not None:
            return _normalize_hex(digits)
    except ValueError:
        return None
    if digits.startswith("#"):
        digits = digits[1:]
    if len(digits) not in {3, 4, 6, 8} or any(
        character not in "0123456789abcdefABCDEF" for character in digits
    ):
        return None
    if len(digits) in {3, 4}:
        digits = "".join(character * 2 for character in digits)
    color = QColor(f"#{digits}")
    if not color.isValid():
        return None
    return _normalize_hex(color.name(QColor.NameFormat.HexArgb))


def _eyedropper_icon() -> QIcon:
    """Small theme-aware eyedropper icon without an external bitmap asset."""
    pixmap = QPixmap(40, 40)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.scale(2, 2)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(Qt.GlobalColor.black, 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath()
        path.moveTo(5.0, 15.5)
        path.lineTo(7.2, 15.5)
        path.lineTo(15.0, 7.7)
        path.lineTo(12.3, 5.0)
        path.lineTo(4.5, 12.8)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(QPointF(11.2, 3.8), QPointF(16.2, 8.8))
        painter.drawLine(QPointF(13.1, 5.7), QPointF(15.7, 3.1))
        painter.drawLine(QPointF(4.5, 15.5), QPointF(3.0, 17.0))
    finally:
        painter.end()
    return foreground_icon(QIcon(pixmap))


class _ColorSwatchButton(QPushButton):
    """Color value bar used inside :class:`ColorButton`."""

    def __init__(self, color: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._color = _normalize_hex(color)
        workbench_ui_fonts().bind_fixed(self)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(30)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._apply()

    @property
    def color(self) -> str:
        return self._color

    def set_color(self, color: str) -> None:
        normalized = _normalize_hex(color, self._color)
        if normalized == self._color:
            return
        self._color = normalized
        self._apply()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        # 控件常在所在页面被 QStackedWidget 隐藏期间灌入项目颜色；首次
        # 切到该页时偶发停留在构造期白色不重绘。显示时强制重申一次样式，
        # 保证「项目已设置的颜色」第一眼就显示，而不需要点一下。
        self._apply()

    def _apply(self) -> None:
        color = display_color(self._color)
        text_color = "#111827" if color.lightness() > 150 else "#FFFFFF"
        bind(self.setText, "线性 RGB" if self._color.startswith('linear(') else self._color)
        self.setToolTip(self._color)
        background = f"rgba({color.red()}, {color.green()}, {color.blue()}, {color.alpha()})"
        stylesheet = (
            f"""
            QPushButton {{
                background: {background};
                color: {text_color};
                border: 1px solid {palette().card_border};
                border-radius: 6px;
                padding: 0 8px;
                font-size: 9pt;
            }}
            QPushButton:hover {{
                background: {background};
                border-color: {palette().card_border};
            }}
            """
        )
        # setStyleSheet 对完全相同的字符串会判等跳过 repolish，这里手动
        # 强制一次样式重算，确保显示时机上的重申真正触发重绘。
        if self.styleSheet() == stylesheet:
            style = self.style()
            style.unpolish(self)
            style.polish(self)
            self.update()
        else:
            self.setStyleSheet(stylesheet)


class _RoleColorSwatch(_ColorSwatchButton):
    """Show the value directly over the fill, including its alpha preview."""

    def _apply(self):
        bind(self.setText, "线性 RGB" if self._color.startswith("linear(") else self._color)
        self.setToolTip(self._color)
        self.update()

    def paintEvent(self, event):  # noqa: N802
        color = display_color(self._color)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 5, 5)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if color.alpha() < 255:
            painter.save()
            painter.setClipPath(path)
            paint_checkerboard(painter, rect, 5)
            painter.restore()
        painter.fillPath(path, color)
        p = palette()
        border = p.input_border_focus if self.underMouse() else p.input_border
        painter.strokePath(path, QPen(QColor(border), 1))

        # Estimate contrast against the mean of the two checkerboard tiles.
        alpha = color.alphaF()
        r, g, b = (srgb_to_linear(c * alpha + 0.91 * (1 - alpha)) for c in color.getRgbF()[:3])
        luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
        painter.setPen(QColor("#101318" if luminance > 0.19 else "#FFFFFF"))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())


class _ColorHexEdit(FluentLineEdit):
    """Inline hex editor that lets Escape cancel without changing the color."""

    cancelRequested = Signal()
    finishRequested = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._context_menu_active = False

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.cancelRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        if not self._context_menu_active:
            self.finishRequested.emit()


class ColorButton(QWidget):
    """Compact color bar with dialog and direct screen-picker actions."""

    _LIVE_APPLY_DELAY_MS = COLOR_COMMIT_DEBOUNCE_MS

    clicked = Signal()
    screenPickRequested = Signal()
    colorEntered = Signal(str)
    editStarted = Signal()
    editFinished = Signal()
    editCancelled = Signal()

    def __init__(self, color: str, parent: Optional[QWidget] = None, *, role_fill=False) -> None:
        super().__init__(parent)
        self.setFixedHeight(30)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._swatch_stack = QStackedWidget(self)
        self._swatch_stack.setFixedHeight(30)
        self._swatch_stack.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )

        swatch_type = _RoleColorSwatch if role_fill else _ColorSwatchButton
        self._swatch = swatch_type(color, self._swatch_stack)
        self._swatch.clicked.connect(self._begin_color_entry)
        self._swatch.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._swatch.customContextMenuRequested.connect(
            lambda pos: self._show_color_context_menu(self._swatch.mapToGlobal(pos))
        )
        self._color_edit = _ColorHexEdit(self._swatch_stack)
        self._color_edit.setFixedHeight(30)
        self._color_edit.setMaxLength(160)
        self._color_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._color_edit.setPlaceholderText("RRGGBB / AARRGGBB")
        self._color_edit.textEdited.connect(self._schedule_live_color_entry)
        self._color_edit.returnPressed.connect(self._commit_color_entry)
        self._color_edit.cancelRequested.connect(self._cancel_color_entry)
        self._color_edit.finishRequested.connect(self._finish_color_entry)
        self._color_edit.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._color_edit.customContextMenuRequested.connect(
            lambda pos: self._show_color_context_menu(
                self._color_edit.mapToGlobal(pos)
            )
        )
        self._swatch_stack.addWidget(self._swatch)
        self._swatch_stack.addWidget(self._color_edit)
        self._live_apply_timer = QTimer(self)
        self._live_apply_timer.setSingleShot(True)
        self._live_apply_timer.setInterval(self._LIVE_APPLY_DELAY_MS)
        self._live_apply_timer.timeout.connect(self._apply_live_color_entry)
        self._entry_original_color = self.color
        self._ending_color_entry = False

        tool_type = TransparentToolButton if role_fill else FluentToolButton
        self.palette_button = tool_type(FIF.PALETTE, self)
        self.palette_button.setFixedSize(30, 30)
        bind(self.palette_button.setToolTip, "打开颜色选择窗口")
        bind(self.palette_button.setAccessibleName, "打开颜色选择窗口")
        self.palette_button.clicked.connect(self.clicked.emit)

        self.screen_picker_button = tool_type(_eyedropper_icon(), self)
        self.screen_picker_button.setFixedSize(30, 30)
        bind(self.screen_picker_button.setToolTip, "从屏幕取色")
        bind(self.screen_picker_button.setAccessibleName, "从屏幕取色")
        self.screen_picker_button.clicked.connect(self.screenPickRequested.emit)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self._swatch_stack, 1)
        layout.addWidget(self.palette_button, 0)
        layout.addWidget(self.screen_picker_button, 0)

    @property
    def color(self) -> str:
        return self._swatch.color

    def set_color(self, color: str) -> None:
        self._swatch.set_color(color)

    def text(self) -> str:
        return self._swatch.text()

    def click(self) -> None:
        self._swatch.click()

    def _show_color_context_menu(self, global_pos: QPoint) -> None:
        menu = RoundMenu(parent=self)
        copy_action = Action(t("复制色号"), menu)
        copy_action.triggered.connect(self._copy_color_to_clipboard)
        menu.addAction(copy_action)

        paste_action = Action(t("粘贴色号"), menu)
        paste_action.setEnabled(
            _parse_hex_color(QApplication.clipboard().text()) is not None
        )
        paste_action.triggered.connect(self._paste_color_from_clipboard)
        menu.addAction(paste_action)

        editing = self._swatch_stack.currentWidget() is self._color_edit
        self._color_edit._context_menu_active = editing
        try:
            menu.exec(global_pos)
        finally:
            self._color_edit._context_menu_active = False
        if self._swatch_stack.currentWidget() is self._color_edit:
            self._color_edit.setFocus(Qt.FocusReason.PopupFocusReason)

    def _copy_color_to_clipboard(self) -> None:
        QApplication.clipboard().setText(self.color)

    def _paste_color_from_clipboard(self) -> bool:
        color = _parse_hex_color(QApplication.clipboard().text())
        if color is None:
            return False
        if self._swatch_stack.currentWidget() is not self._color_edit:
            self._begin_color_entry()
        self._color_edit.setText(color)
        self._commit_color_entry()
        return True

    def _begin_color_entry(self) -> None:
        self._live_apply_timer.stop()
        self._entry_original_color = self.color
        self.editStarted.emit()
        self._color_edit.setText(self.color)
        bind(self._color_edit.setToolTip, "输入 RGB 或 ARGB 色号，完成后自动应用")
        self._swatch_stack.setCurrentWidget(self._color_edit)
        self._color_edit.setFocus(Qt.FocusReason.MouseFocusReason)
        self._color_edit.selectAll()

    def _schedule_live_color_entry(self, _text: str) -> None:
        bind(self._color_edit.setToolTip, "输入 RGB 或 ARGB 色号，完成后自动应用")
        self._live_apply_timer.start()

    def _apply_color_entry(self) -> bool:
        color = _parse_hex_color(self._color_edit.text())
        if color is None:
            bind(self._color_edit.setToolTip, "色号无效，请输入 RGB 或 ARGB 十六进制色号")
            return False
        if color != self.color:
            self.set_color(color)
            self.colorEntered.emit(color)
        bind(self._color_edit.setToolTip, "色号已自动应用")
        return True

    def _apply_live_color_entry(self) -> None:
        if self._swatch_stack.currentWidget() is self._color_edit:
            self._apply_color_entry()

    def _commit_color_entry(self) -> None:
        self._live_apply_timer.stop()
        if not self._apply_color_entry():
            self._color_edit.selectAll()
            return
        self._remember_entered_color()
        self._end_color_entry()
        self.editFinished.emit()

    def _finish_color_entry(self) -> None:
        if self._ending_color_entry:
            return
        self._live_apply_timer.stop()
        if self._swatch_stack.currentWidget() is self._color_edit:
            self._apply_color_entry()
            self._remember_entered_color()
            self._end_color_entry()
            self.editFinished.emit()

    def _remember_entered_color(self) -> None:
        # Only a finished edit counts as "used": live keystrokes preview the
        # color but would otherwise litter the recent colors.
        if self.color != self._entry_original_color:
            record_recent_color(QColor(self.color))

    def _end_color_entry(self) -> None:
        self._ending_color_entry = True
        try:
            self._swatch_stack.setCurrentWidget(self._swatch)
        finally:
            self._ending_color_entry = False

    def _cancel_color_entry(self) -> None:
        self._live_apply_timer.stop()
        if self._swatch_stack.currentWidget() is self._color_edit:
            original = self._entry_original_color
            if self.color != original:
                self.set_color(original)
                self.colorEntered.emit(original)
            self.editCancelled.emit()
            self._end_color_entry()


class _ScreenColorOverlay(QWidget):
    """One native window per monitor, using that monitor's own DPI scale."""

    def __init__(self, picker: "ScreenColorPicker", screen_index: int) -> None:
        super().__init__(picker, picker.windowFlags())
        self._picker = picker
        self._screen_index = screen_index
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def paintEvent(self, event) -> None:  # noqa: N802
        self._picker._paint_screen(self, self._screen_index)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._picker.mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self._picker.mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._picker.mouseReleaseEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        self._picker.mouseMoveEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        self._picker.keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:  # noqa: N802
        self._picker.keyReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.accept()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._picker.closeEvent(event)


class ScreenColorPicker(QWidget):
    """Opaque desktop snapshots that consume the entire color-picking click."""

    colorPicked = Signal(QColor)
    colorHovered = Signal(QColor)
    finished = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self._active = True
        self._started = False
        self._last_hovered_rgba: Optional[int] = None
        self._screens: list[tuple[QRect, QImage | QPixmap]] = []
        self._overlays: list[_ScreenColorOverlay] = []
        self._input_surface: QWidget = self
        self._pressed_buttons = Qt.MouseButton.NoButton
        self._pending_button = Qt.MouseButton.NoButton
        self._pending_color = QColor()
        self._cancel_pending = False
        self._preview_color = QColor()
        self._preview_rect = QRect()
        self._hover_timer = QTimer(self)
        self._hover_timer.setInterval(16)
        self._hover_timer.timeout.connect(
            lambda: self._emit_hovered_color(QCursor.pos())
        )
        # Alpha-zero pixels of a Windows layered window are hit-test transparent.
        # Paint captured pixels opaquely instead, so other apps cannot receive
        # either half of the picking click. Capture only when start() is called.
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        screens = QApplication.screens()
        if screens:
            self.setGeometry(screens[0].geometry())

    def start(self) -> None:
        if not self._active or self._started:
            return
        self._started = True
        sources = []
        if not self._screens:
            for screen in QApplication.screens():
                try:
                    geometry = QRect(screen.geometry())
                    pixmap = screen.grabWindow(0)
                except RuntimeError:
                    # The monitor may disappear while its snapshot is taken.
                    self._screens.clear()
                    break
                if pixmap.isNull() or not geometry.isValid():
                    # Never cover a failed monitor with an opaque black window.
                    self._screens.clear()
                    break
                # Keep the pixmap: converting a whole 4K desktop to QImage
                # is expensive. Only convert the picked 1x1 pixel below.
                self._screens.append((geometry, pixmap))
                sources.append(screen)
        if not self._screens:
            logging.getLogger(__name__).warning("无法截取屏幕，已取消屏幕取色")
            self._finish()
            return
        # A spanning native window has a single DPR. Windows also leaves screen
        # origins in physical desktop coordinates while Qt scales their sizes,
        # so their union cannot be painted as one continuous logical surface.
        # Capture every monitor before showing *any* overlay, then bind each
        # window to its own QScreen before applying that screen's geometry.
        for index, (geometry, _image) in enumerate(self._screens):
            surface = self if index == 0 else _ScreenColorOverlay(self, index)
            if surface is not self:
                self._overlays.append(surface)
            if index < len(sources) and isinstance(sources[index], QScreen):
                surface.winId()
                surface.windowHandle().setScreen(sources[index])
                sources[index].geometryChanged.connect(self._screen_configuration_changed)
            surface.setGeometry(geometry)
        app = QApplication.instance()
        app.screenAdded.connect(self._screen_configuration_changed)
        app.screenRemoved.connect(self._screen_configuration_changed)
        surfaces = [self, *self._overlays]
        for surface in surfaces:
            surface.show()
            if not self._active:
                return
        position = QCursor.pos()
        self._input_surface = next((s for s in surfaces if s.geometry().contains(position)), self)
        self._input_surface.raise_()
        self._input_surface.activateWindow()
        self._input_surface.setFocus(Qt.FocusReason.OtherFocusReason)
        self._input_surface.grabMouse()
        self._input_surface.grabKeyboard()
        self._emit_hovered_color(QCursor.pos())
        # Poll as well as handling mouse moves to keep the preview responsive
        # across the virtual desktop.
        self._hover_timer.start()

    def paintEvent(self, event) -> None:  # noqa: N802
        self._paint_screen(self, 0)

    def _screen_configuration_changed(self, *_args) -> None:
        self.cancel()

    def _paint_screen(self, surface: QWidget, screen_index: int) -> None:
        painter = QPainter(surface)
        try:
            painter.fillRect(surface.rect(), Qt.GlobalColor.black)
            if screen_index < len(self._screens):
                _geometry, image = self._screens[screen_index]
                if isinstance(image, QPixmap):
                    painter.drawPixmap(surface.rect(), image)
                else:
                    painter.drawImage(surface.rect(), image)
            preview = self._preview_rect.translated(self.geometry().topLeft() - surface.geometry().topLeft())
            self._paint_color_preview(painter, preview)
        finally:
            painter.end()

    def _preview_geometry(self, global_position: QPoint) -> QRect:
        screen_rect = next((geometry for geometry, _image in self._screens
                            if geometry.contains(global_position)), QRect())
        if screen_rect.isEmpty():
            return QRect()
        bounds = screen_rect.translated(-self.geometry().topLeft()).adjusted(8, 8, -8, -8)
        local = global_position - self.geometry().topLeft()
        width, height, gap = 208, 68, 20
        if bounds.width() < width or bounds.height() < height:
            return QRect()
        # Try the pointer's lower-right first; flip near screen edges. Stay on
        # the sampled monitor, including monitors with negative desktop origins.
        for x, y in ((local.x() + gap, local.y() + gap),
                     (local.x() - gap - width, local.y() + gap),
                     (local.x() + gap, local.y() - gap - height),
                     (local.x() - gap - width, local.y() - gap - height)):
            rect = QRect(max(bounds.left(), min(x, bounds.right() - width + 1)),
                         max(bounds.top(), min(y, bounds.bottom() - height + 1)), width, height)
            if not rect.adjusted(-6, -6, 6, 6).contains(local):
                return rect
        return QRect()

    def _paint_color_preview(self, painter: QPainter, rect: QRect) -> None:
        if self._preview_rect.isEmpty() or not self._preview_color.isValid():
            return
        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor("#687384"), 1))
            painter.setBrush(QColor("#20242C"))
            painter.drawRoundedRect(rect, 8, 8)
            swatch = QRect(rect.left() + 12, rect.top() + 14, 40, 40)
            painter.setBrush(self._preview_color)
            painter.setPen(QPen(QColor("#D8DEE8"), 1))
            painter.drawRoundedRect(swatch, 5, 5)
            font = QFont(self.font())
            font.setPixelSize(16)
            font.setBold(True)
            painter.setFont(windows_ui_font(font, device=self))
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(QRect(rect.left() + 64, rect.top() + 10, 132, 24),
                             Qt.AlignmentFlag.AlignVCenter, self._preview_color.name().upper())
            font.setPixelSize(12)
            font.setBold(False)
            painter.setFont(windows_ui_font(font, device=self))
            painter.setPen(QColor("#D8DEE8"))
            color = self._preview_color
            painter.drawText(QRect(rect.left() + 64, rect.top() + 36, 132, 22),
                             Qt.AlignmentFlag.AlignVCenter,
                             f"RGB {color.red()}, {color.green()}, {color.blue()}")
        finally:
            painter.restore()

    def color_at(self, global_position: QPoint) -> QColor:
        for geometry, image in self._screens:
            if not geometry.contains(global_position) or image.isNull():
                continue
            x_ratio = image.width() / max(geometry.width(), 1)
            y_ratio = image.height() / max(geometry.height(), 1)
            x = int((global_position.x() - geometry.x()) * x_ratio)
            y = int((global_position.y() - geometry.y()) * y_ratio)
            x = min(max(x, 0), image.width() - 1)
            y = min(max(y, 0), image.height() - 1)
            if isinstance(image, QPixmap):
                return image.copy(x, y, 1, 1).toImage().pixelColor(0, 0)
            return image.pixelColor(x, y)
        return QColor()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if self._active:
            self._emit_hovered_color(event.globalPosition().toPoint())
            self._pressed_buttons |= event.button()
            if event.button() == Qt.MouseButton.LeftButton and not self._cancel_pending:
                self._pending_button = event.button()
                self._pending_color = self.color_at(event.globalPosition().toPoint())
            elif event.button() == Qt.MouseButton.RightButton:
                self._cancel_pending = True
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self.mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._pressed_buttons &= ~event.button()
        event.accept()
        if not self._active or self._pressed_buttons or event.buttons():
            return
        if self._cancel_pending:
            self._finish()
        elif self._pending_button == Qt.MouseButton.LeftButton:
            color = QColor(self._pending_color)
            self._pending_button = Qt.MouseButton.NoButton
            if color.isValid():
                record_recent_color(color)
                self.colorPicked.emit(color)
            self._finish()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        self._emit_hovered_color(event.globalPosition().toPoint())
        event.accept()

    def _emit_hovered_color(self, global_position: QPoint) -> None:
        if not self._active or self._pressed_buttons or self._cancel_pending:
            return
        color = self.color_at(global_position)
        rect = self._preview_geometry(global_position) if color.isValid() else QRect()
        if rect != self._preview_rect or color != self._preview_color:
            dirty = self._preview_rect.united(rect).adjusted(-1, -1, 1, 1)
            self._preview_rect = rect
            self._preview_color = QColor(color)
            for surface in [self, *self._overlays]:
                surface.update(dirty.translated(self.geometry().topLeft() - surface.geometry().topLeft()))
        if not color.isValid() or color.rgba() == self._last_hovered_rgba:
            return
        self._last_hovered_rgba = color.rgba()
        self.colorHovered.emit(color)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
        event.accept()

    def keyReleaseEvent(self, event) -> None:  # noqa: N802
        event.accept()

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.accept()

    def cancel(self) -> None:
        self._cancel_pending = True
        self._hover_timer.stop()
        if not self._pressed_buttons:
            self._finish()

    def closeEvent(self, event) -> None:  # noqa: N802
        self.cancel()
        if self._active:
            event.ignore()
        else:
            event.accept()

    def _finish(self) -> None:
        if not self._active:
            return
        self._active = False
        self._hover_timer.stop()
        self._input_surface.releaseMouse()
        self._input_surface.releaseKeyboard()
        for overlay in self._overlays:
            overlay.hide()
            overlay.deleteLater()
        self._overlays.clear()
        self.hide()
        self.finished.emit()
        self.deleteLater()


class _RecentColorList(FluentScrollArea):
    """Scrollable RGBA color bars, with color/text drag-and-drop support."""

    colorPicked = Signal(QColor)
    valuePicked = Signal(str)
    colorDropped = Signal(QColor)
    valueDropped = Signal(str)
    selectionChanged = Signal(QColor)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        bind(self.setAccessibleName, "最近使用的颜色")
        self.setWidgetResizable(True)
        self.setFrameShape(FluentScrollArea.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumHeight(140)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        content = QWidget(self)
        content.setStyleSheet("background: transparent;")
        self.setWidget(content)
        self.tiles: list[ColorTile] = []
        self._selected_color = QColor()
        rows = QGridLayout(content)
        rows.setContentsMargins(0, 0, 12, 0)
        rows.setSpacing(8)
        rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._empty_hint = caption(CaptionLabel("暂无最近颜色", content))
        self._empty_hint.setWordWrap(True)
        rows.addWidget(self._empty_hint, 0, 0, 1, 4)
        for column in range(4):
            rows.setColumnStretch(column, 1)
        for _index in range(RECENT_COLOR_LIMIT):
            tile = ColorTile(parent=content)
            tile.setFixedHeight(36)
            tile.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            tile.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            tile.setCheckable(True)
            tile.clicked.connect(lambda checked=False, tile=tile: self._pick_color(
                ColorSelection(tile.color, tile.property('colorValue'))))
            rows.addWidget(tile, _index // 4 + 1, _index % 4)
            self.tiles.append(tile)

    def set_colors(self, colors: list[QColor]) -> None:
        self._empty_hint.setVisible(not colors)
        for index, tile in enumerate(self.tiles):
            tile.set_color(colors[index] if index < len(colors) else QColor())
            tile.setProperty('colorValue', selected_color_value(colors[index]) if index < len(colors) else '')
            tile.setVisible(index < len(colors))
        self.verticalScrollBar().setValue(0)
        self.set_selected_color(self._selected_color)

    @property
    def selected_color(self) -> QColor:
        return ColorSelection(self._selected_color, selected_color_value(self._selected_color))

    def set_selected_color(self, color: QColor) -> None:
        selected = QColor()
        for tile in self.tiles:
            matches = (color.isValid() and tile.color.isValid()
                       and _normalize_hex(tile.property('colorValue')) == _normalize_hex(selected_color_value(color)))
            tile.setChecked(matches)
            if matches:
                selected = ColorSelection(tile.color, tile.property('colorValue'))
        changed = selected != self._selected_color
        self._selected_color = selected
        if changed:
            self.selectionChanged.emit(QColor(selected))

    def _pick_color(self, color: QColor) -> None:
        self.set_selected_color(color)
        self.colorPicked.emit(color)
        self.valuePicked.emit(selected_color_value(color))

    @staticmethod
    def _drop_color(mime) -> QColor:
        if mime.hasColor():
            color = QColor(mime.colorData())
            if color.isValid():
                return color
        parsed = _parse_hex_color(mime.text()) if mime.hasText() else None
        return editing_color(parsed) if parsed else QColor()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._drop_color(event.mimeData()).isValid():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802
        color = self._drop_color(event.mimeData())
        if color.isValid():
            self.colorDropped.emit(color)
            self.valueDropped.emit(selected_color_value(color))
            event.acceptProposedAction()
        else:
            event.ignore()


class _CustomColorSlot(ColorTile):
    """A saved color, or an empty "+" slot that stays clickable."""

    contextRequested = Signal(QPoint)
    deleteRequested = Signal()

    def set_color(self, color: QColor) -> None:
        super().set_color(color)
        # ColorTile disables empty history tiles; an empty slot is the
        # "save here" action instead.
        self.setEnabled(True)
        if color.isValid():
            hex_value = color.name(QColor.NameFormat.HexArgb).upper()
            bind(self.setAccessibleName, "自定义颜色 {color}", color=hex_value)
            bind(self.setToolTip, "{color}（右键可替换或删除）", color=hex_value)
        else:
            bind(self.setAccessibleName, "保存当前颜色")
            bind(self.setToolTip, "保存当前颜色")

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        if self.color.isValid():
            self.contextRequested.emit(event.globalPos())
            event.accept()
        else:
            event.ignore()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self.color.isValid() and event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.deleteRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        if self.color.isValid():
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        highlighted = self.hasFocus() or self.underMouse()
        border = QColor(palette().accent_primary if highlighted else palette().input_border)
        pen = QPen(border, 2 if self.hasFocus() else 1)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(QColor(palette().shell_bg))
        painter.drawRoundedRect(rect, 5, 5)
        plus = QPen(QColor(palette().accent_primary if highlighted else palette().text_secondary), 1.6)
        plus.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(plus)
        center, arm = rect.center(), min(rect.width(), rect.height()) * 0.2
        painter.drawLine(QPointF(center.x() - arm, center.y()), QPointF(center.x() + arm, center.y()))
        painter.drawLine(QPointF(center.x(), center.y() - arm), QPointF(center.x(), center.y() + arm))
        painter.end()


class _CustomColorGrid(QWidget):
    """Fixed user color slots under the history, aligned to its 4 columns.

    Clicking an empty slot saves the dialog's current color there; clicking
    a saved slot picks it. Saved slots are replaced or removed from their
    context menu (or removed with Delete), so the dialog's "删除当前色"
    button keeps its single meaning: removing an entry from the history.
    """

    valuePicked = Signal(str)
    saveRequested = Signal(int)
    replaceRequested = Signal(int)
    removeRequested = Signal(int)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        bind(self.setAccessibleName, "自定义颜色")
        grid = QGridLayout(self)
        # Match the history grid, including the space reserved for its
        # scroll bar, so both grids share the same column edges.
        grid.setContentsMargins(0, 0, 12, 0)
        grid.setSpacing(8)
        for column in range(4):
            grid.setColumnStretch(column, 1)
        self.tiles: list[_CustomColorSlot] = []
        for index in range(CUSTOM_COLOR_SLOTS):
            tile = _CustomColorSlot(parent=self)
            tile.setFixedHeight(36)
            tile.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            tile.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            tile.setCheckable(True)
            tile.setProperty('colorValue', '')
            tile.clicked.connect(lambda checked=False, i=index: self._activate(i))
            tile.contextRequested.connect(lambda position, i=index: self._show_menu(i, position))
            tile.deleteRequested.connect(lambda i=index: self.removeRequested.emit(i))
            grid.addWidget(tile, index // 4, index % 4)
            self.tiles.append(tile)
        self._menu: Optional[RoundMenu] = None

    def set_colors(self, values: list[Optional[str]]) -> None:
        for index, tile in enumerate(self.tiles):
            value = values[index] if index < len(values) else None
            tile.set_color(editing_color(value) if value else QColor())
            tile.setProperty('colorValue', value or '')

    def values(self) -> list[Optional[str]]:
        return [tile.property('colorValue') or None for tile in self.tiles]

    def set_selected_color(self, color: QColor) -> None:
        target = _normalize_hex(selected_color_value(color)) if color.isValid() else None
        for tile in self.tiles:
            value = tile.property('colorValue')
            tile.setChecked(bool(value) and target is not None and _normalize_hex(value) == target)

    def _activate(self, index: int) -> None:
        tile = self.tiles[index]
        value = tile.property('colorValue')
        if value:
            self.valuePicked.emit(value)
        else:
            # Keep the "+" slot unchecked until the save refreshes the grid.
            tile.setChecked(False)
            self.saveRequested.emit(index)

    def _show_menu(self, index: int, position: QPoint) -> None:
        menu = RoundMenu(parent=self)
        replace = Action(FIF.SYNC, t("替换为当前色"), menu)
        replace.triggered.connect(lambda: self.replaceRequested.emit(index))
        remove = Action(FIF.DELETE, t("删除"), menu)
        remove.triggered.connect(lambda: self.removeRequested.emit(index))
        menu.addActions([replace, remove])
        self._menu = menu
        menu.exec(position)


class _ChannelSpinBox(DoubleSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._click_position = None
        self.lineEdit().installEventFilter(self)

    def eventFilter(self, watched, event):  # noqa: N802
        if watched is self.lineEdit():
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._click_position = event.position().toPoint()
            elif event.type() == QEvent.Type.MouseMove and self._click_position is not None:
                if (event.position().toPoint() - self._click_position).manhattanLength() > QApplication.startDragDistance():
                    self._click_position = None
            elif event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                if self._click_position is not None:
                    # Select after QLineEdit has finished positioning its cursor.
                    QTimer.singleShot(0, self.selectAll)
                self._click_position = None
        return super().eventFilter(watched, event)

    def wheelEvent(self, event):  # noqa: N802
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class _ProColorChannels(QWidget):
    """RGBA and HSV controls editing the dialog's single authoritative color."""

    channelChanged = Signal(str, float)
    editFinished = Signal()
    numericModeChanged = Signal(str)

    # Legacy modes retain conventional signal units; linear mode emits float channels.
    _SPECS = (("red", "R", 255, 0), ("green", "G", 255, 0), ("blue", "B", 255, 0),
              ("pro_alpha", "A", 100, 1), ("hue", "H", 359.9, 1),
              ("saturation", "S", 100, 1), ("pro_value", "V", 100, 1))

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(12)
        layout.setVerticalSpacing(2)
        self.sliders, self.spins = {}, {}
        self._active_channel = None
        self._numeric_mode = "standard"
        mode_row = QHBoxLayout()
        mode_row.addWidget(caption(CaptionLabel("数值表示", self)))
        self._numeric_mode_switch = WorkspaceSwitcher(self)
        bind(self._numeric_mode_switch.setAccessibleName, "调色器数值范围")
        for mode, label in (("standard", "常规"), ("normalized", "归一化"), ("linear", "UE 线性")):
            button = self._numeric_mode_switch.addItem(mode, label)
            if mode == "linear":
                self._linear_button = button
            bind(button.setText, label)
            bind(button.setAccessibleName, label)
        self._numeric_mode_switch.currentItemChanged.connect(self.numericModeChanged.emit)
        mode_row.addWidget(self._numeric_mode_switch)
        mode_row.addStretch(1)
        # Use the spare fourth HSV row so the range choice does not reduce
        # the color surface's height on smaller screens.
        layout.addLayout(mode_row, 3, 1)
        channel_labels = []
        for index, (channel, label, maximum, decimals) in enumerate(self._SPECS):
            row = QHBoxLayout()
            row.setSpacing(4)
            channel_label = CaptionLabel(label, self)
            channel_labels.append(channel_label)
            row.addWidget(channel_label)
            slider = ColorChannelSlider(channel, self)
            slider.setMinimumWidth(40)
            spin = _ChannelSpinBox(self)
            spin.setSymbolVisible(False)
            spin.setRange(0, maximum)
            spin.setDecimals(decimals)
            spin.setSingleStep(1)
            spin.setSuffix("°" if channel == "hue" else " %" if maximum == 100 else "")
            spin.setFixedWidth(88)
            bind(spin.setAccessibleName, slider.channel_label)
            scale = 10 if decimals else 1
            slider.valueChanged.connect(lambda value, c=channel, scale=scale: self._slider_channel(c, value / scale))
            spin.valueChanged.connect(lambda value, c=channel: self._edit_channel(c, value))
            spin.editingFinished.connect(self.editFinished.emit)
            row.addWidget(slider, 1)
            row.addWidget(spin)
            layout.addLayout(row, index if index < 4 else index - 4, 0 if index < 4 else 1)
            self.sliders[channel], self.spins[channel] = slider, spin
            if channel == "pro_alpha":
                self._alpha_widgets = (channel_label, slider, spin)
        # Reserve the same space for each letter so the slider tracks align.
        label_width = max(label.sizeHint().width() for label in channel_labels)
        for channel_label in channel_labels:
            channel_label.setMinimumWidth(label_width)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)

    def set_rgb_only(self, rgb_only: bool) -> None:
        for widget in (*self._alpha_widgets, self._linear_button):
            widget.setVisible(not rgb_only)
        if rgb_only:
            bind(self._numeric_mode_switch.setToolTip, "常规和归一化均使用 sRGB")
        else:
            bind(self._numeric_mode_switch.setToolTip, "常规和归一化使用 sRGB；UE 线性使用线性 RGB，RGB 与 V 可超过 1，H 使用角度")

    def set_numeric_mode(self, mode: str) -> None:
        self._numeric_mode = mode
        with QSignalBlocker(self._numeric_mode_switch):
            self._numeric_mode_switch.setCurrentItem(mode)
        normalized = mode == "normalized"
        linear = mode == "linear"
        for channel, _label, maximum, decimals in self._SPECS:
            spin = self.spins[channel]
            with QSignalBlocker(spin):
                spin.setDecimals(3 if linear or normalized else decimals)
                upper = (359.999 if channel == 'hue' else 1 if channel in {'saturation', 'pro_alpha'}
                         else MAX_LINEAR_CHANNEL) if linear else 1 if normalized else maximum
                spin.setRange(0, upper)
                spin.setSingleStep(.001 if normalized or linear else 1)
                spin.setSuffix('°' if linear and channel == 'hue' else '' if normalized or linear
                               else "°" if channel == "hue" else " %" if maximum == 100 else "")

    @staticmethod
    def _normalization_scale(channel: str) -> float:
        return 255 if channel in ("red", "green", "blue") else 360 if channel == "hue" else 100

    def _slider_channel(self, channel, value):
        if self._numeric_mode == 'linear' and channel != 'hue':
            value = value / (255 if channel in ('red', 'green', 'blue') else 100) * self.sliders[channel].linear_max
        self.channelChanged.emit(channel, value)

    def _edit_channel(self, channel: str, value: float) -> None:
        self._active_channel = channel
        try:
            if self._numeric_mode == "normalized":
                value *= self._normalization_scale(channel)
            self.channelChanged.emit(channel, value)
        finally:
            self._active_channel = None

    def sync(self, color: QColor, hue: float, saturation: float, value: float, linear=None) -> None:
        values = {"red": color.red(), "green": color.green(), "blue": color.blue(),
                  "hue": hue, "saturation": saturation * 100, "pro_value": value * 100,
                  "pro_alpha": color.alphaF() * 100}
        if self._numeric_mode == "normalized":
            # Read the editing color's precision, not the quantized hex bytes.
            values.update(red=color.redF() * 255, green=color.greenF() * 255, blue=color.blueF() * 255)
        if self._numeric_mode == 'linear':
            linear = linear or (*[srgb_to_linear(c) for c in color.getRgbF()[:3]], color.alphaF())
            h, s, v = linear_hsv(linear, hue, saturation)
            values = dict(zip(('red', 'green', 'blue', 'pro_alpha'), linear))
            values.update(hue=h, saturation=s, pro_value=v)
        full_value = QColor.fromHsvF(hue / 360, saturation, 1)
        for channel, actual in values.items():
            spin, slider = self.spins[channel], self.sliders[channel]
            slider.linear_channels = linear if self._numeric_mode == 'linear' else None
            if self._numeric_mode == 'linear' and channel in ('red', 'green', 'blue', 'pro_value'):
                slider.linear_max = max(slider.linear_max, actual, 1.)
            displayed = actual / self._normalization_scale(channel) if self._numeric_mode == "normalized" else actual
            with QSignalBlocker(spin):
                rounded = round(displayed, spin.decimals())
                if spin.value() != rounded and not (self._active_channel == channel and spin.hasFocus()):
                    spin.setValue(rounded)
            slider_actual = (actual / slider.linear_max * 255 if channel in ('red', 'green', 'blue')
                             else actual if channel == 'hue' else actual / slider.linear_max * 100) if self._numeric_mode == 'linear' else actual
            slider.set_color(full_value if channel == "pro_value" else color,
                             round(slider_actual * (1 if channel in ("red", "green", "blue") else 10)))
            if self._numeric_mode == "normalized":
                bind(slider.setToolTip, "{channel}：{value:.3f}", channel=t(slider.channel_label), value=displayed)


class _ColorDialog(FramelessDialog):
    """Fluent color editor with an HSV wheel, value and alpha surfaces.

    RGB remains exact when a color is loaded or only alpha changes. Hue and
    saturation are retained while the color is gray/black so moving value back
    up does not unexpectedly reset a chosen hue.
    """

    currentColorChanged = Signal(QColor)
    colorValueChanged = Signal(str)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            refresh_bound_text(self)

    def __init__(
        self, current: QColor, parent: Optional[QWidget] = None, *,
        rgb_only: bool = False, prewarm: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setTitleBar(FluentTitleBar(self))
        self.titleBar.setFixedHeight(36)
        self.titleBar.hBoxLayout.setContentsMargins(16, 0, 0, 0)
        self.titleBar.iconLabel.hide()
        self.titleBar.minBtn.hide()
        self.titleBar.maxBtn.hide()
        self.titleBar.setDoubleClickEnabled(False)
        bind(self.titleBar.closeBtn.setAccessibleName, "关闭颜色选择窗口")
        self.setObjectName("SubtitleColorDialog")
        bind(self.setWindowTitle, "选择颜色")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(700)
        self._current = QColor("#FFFFFF")
        self._linear = None
        self._linear_hue = self._linear_saturation = 0.
        self._preview_exposure = 0.
        self._selected = QColor()
        self._hue, self._saturation, self._value = 0.0, 0.0, 1.0
        self._picker_settings = SubtitleRenderSettingsStore()
        self._screen_picker: Optional[ScreenColorPicker] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(16, self.titleBar.height() + 12, 16, 16)
        root.setSpacing(12)
        self._detail_mode_switch = WorkspaceSwitcher(self)
        bind(self._detail_mode_switch.setAccessibleName, "调色器功能模式")
        for mode, label in (("simple", "简约"), ("pro", "专业")):
            button = self._detail_mode_switch.addItem(mode, label)
            bind(button.setText, label)
            bind(button.setAccessibleName, label)
        mode_row = QHBoxLayout()
        root.addLayout(mode_row)
        body = QHBoxLayout()
        body.setSpacing(20)
        left = QVBoxLayout()
        left.setSpacing(8)
        self._picker_mode_switch = WorkspaceSwitcher(self)
        bind(self._picker_mode_switch.setAccessibleName, "调色模式")
        for mode, label in (("wheel", "色盘"), ("palette", "调色板")):
            button = self._picker_mode_switch.addItem(mode, label)
            bind(button.setText, label)
            bind(button.setAccessibleName, label)
        mode_row.addWidget(self._picker_mode_switch)
        mode_row.addStretch(1)
        mode_row.addWidget(self._detail_mode_switch)
        self._picker_stack = QStackedWidget(self)
        self._color_wheel = HueSaturationWheel(self)
        self._color_plane = HueSaturationPlane(self)
        for surface in (self._color_wheel, self._color_plane):
            surface.setMinimumSize(130, 130)
            surface.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self._picker_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self._picker_stack.setMinimumHeight(130)
        self._picker_stack.addWidget(self._color_wheel)
        self._picker_stack.addWidget(self._color_plane)
        left.addWidget(self._picker_stack, 1)
        self._color_wheel.colorChanged.connect(self._set_hue_saturation)
        self._color_plane.colorChanged.connect(self._set_hue_saturation)
        self._picker_mode_switch.currentItemChanged.connect(self._switch_color_mode)

        self._value_slider = ColorChannelSlider("value", self)
        self._alpha_slider = ColorChannelSlider("alpha", self)
        left.addWidget(self._value_slider)
        left.addWidget(self._alpha_slider)
        self._value_slider.valueChanged.connect(self._set_value)
        self._alpha_slider.valueChanged.connect(self._set_current_alpha)
        self._pro_channels = _ProColorChannels(self)
        self._pro_channels.channelChanged.connect(self._set_pro_channel)
        self._pro_channels.numericModeChanged.connect(self._switch_numeric_mode)
        self._pro_channels.editFinished.connect(lambda: self._pro_channels.sync(
            self._current, self._hue, self._saturation, self._value, self._linear))
        self._pro_channels.hide()
        self._detail_mode_switch.currentItemChanged.connect(self._switch_detail_mode)

        hex_row = QHBoxLayout()
        hex_row.setSpacing(20)
        self._hex_edit = FluentLineEdit(self)
        self._hex_edit.setMaxLength(9)
        bind(self._hex_edit.setAccessibleName, "十六进制色号")
        self._hex_edit.textEdited.connect(self._edit_hex)
        self._hex_edit.editingFinished.connect(self._finish_hex)
        hex_row.addWidget(self._hex_edit, 1)
        self._hex_hint = CaptionLabel("", self)
        self._hex_hint.hide()
        body.addLayout(left, 1)

        right = QVBoxLayout()
        right.setSpacing(8)
        self._original_swatch = ColorTile(current, self)
        self._current_swatch = ColorTile(current, self)
        self._current_swatch.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._current_swatch.setCursor(Qt.CursorShape.ArrowCursor)
        compare = QHBoxLayout()
        for source, tile in (("原色", self._original_swatch), ("新色", self._current_swatch)):
            column = QVBoxLayout()
            column.setSpacing(4)
            tile.setFixedHeight(24)
            column.addWidget(caption(CaptionLabel(source, self)))
            column.addWidget(tile)
            compare.addLayout(column, 1)
        right.addLayout(compare)
        self._original_swatch.clicked.connect(lambda: self.set_color_value(self._original_value))
        right.addWidget(caption(CaptionLabel("最近使用", self)))
        self._recent_list = _RecentColorList(self)
        self._recent_list.valuePicked.connect(self._pick_swatch)
        self._recent_list.valueDropped.connect(lambda value: self._record_dropped_color(editing_color(value)))
        right.addWidget(self._recent_list, 1)
        self._custom_caption = caption(CaptionLabel("自定义颜色", self))
        bind(self._custom_caption.setToolTip, "点「+」保存当前颜色；右键色块可替换或删除")
        right.addSpacing(4)
        right.addWidget(self._custom_caption)
        self._custom_grid = _CustomColorGrid(self)
        self._custom_grid.valuePicked.connect(self._pick_swatch)
        self._custom_grid.saveRequested.connect(self._save_custom_color)
        self._custom_grid.replaceRequested.connect(self._save_custom_color)
        self._custom_grid.removeRequested.connect(self._remove_custom_color)
        right.addWidget(self._custom_grid)
        self._delete_recent_button = caption(FluentPushButton("删除当前色", self))
        bind(self._delete_recent_button.setToolTip, "从「最近使用」中删除选中的颜色")
        self._delete_recent_button.setAutoDefault(False)
        self._delete_recent_button.setEnabled(False)
        self._delete_recent_button.clicked.connect(self._delete_current_color)
        self._recent_list.selectionChanged.connect(
            lambda color: self._delete_recent_button.setEnabled(color.isValid())
        )
        right_container = QWidget(self)
        right_container.setFixedWidth(200)
        right_container.setLayout(right)
        right.setContentsMargins(0, 0, 0, 0)
        body.addWidget(right_container)
        root.addLayout(body, 1)
        # Channel controls span the complete dialog below both the color
        # surface and history. Neither column borrows space from the other.
        root.addWidget(self._pro_channels)
        exposure_row = QHBoxLayout()
        self._exposure_label = caption(CaptionLabel('预览曝光（EV，仅影响色块）', self))
        self._exposure_spin = _ChannelSpinBox(self)
        self._exposure_spin.setSymbolVisible(False)
        self._exposure_spin.setRange(-16, 16)
        self._exposure_spin.setDecimals(2)
        self._exposure_spin.setSingleStep(.25)
        self._exposure_spin.setFixedWidth(100)
        self._exposure_spin.valueChanged.connect(self._set_preview_exposure)
        exposure_row.addWidget(self._exposure_label)
        exposure_row.addWidget(self._exposure_spin)
        exposure_row.addStretch()
        self._linear_hint = caption(CaptionLabel('线性 RGB / V 可超过 1；色号为 SDR sRGB，超范围裁切', self))
        exposure_row.addWidget(self._linear_hint)
        root.addLayout(exposure_row)
        hex_row.addWidget(self._delete_recent_button)
        self._delete_recent_button.setFixedWidth(200)
        root.addLayout(hex_row)
        root.addWidget(self._hex_hint)

        footer = QHBoxLayout()
        self._screen_button = caption(FluentPushButton(_eyedropper_icon(), "从屏幕取色", self))
        self._screen_button.setAutoDefault(False)
        self._screen_button.clicked.connect(self._pick_screen_color)
        footer.addWidget(self._screen_button)
        footer.addStretch(1)
        self._cancel_button = caption(FluentPushButton("取消", self))
        self._ok_button = caption(PrimaryPushButton("确定", self))
        self._cancel_button.setFixedWidth(96)
        self._ok_button.setFixedWidth(96)
        self._cancel_button.clicked.connect(self.reject)
        self._ok_button.clicked.connect(self.accept)
        # Enter finishes the active field first; it must not accidentally
        # accept a partial hex value.
        self._cancel_button.setAutoDefault(False)
        self._ok_button.setAutoDefault(False)
        footer.addWidget(self._cancel_button)
        footer.addWidget(self._ok_button)
        root.addLayout(footer)
        themed(self, self._theme_stylesheet)
        self.set_initial_color(current, rgb_only=rgb_only, snapshot={} if prewarm else None)
        available = self.screen().availableGeometry().height() if self.screen() else 800
        self.resize(760, min(640, max(480, available - 60)))

    def _theme_stylesheet(self) -> str:
        return f"QDialog#SubtitleColorDialog {{ background: {palette().panel_bg}; }}"

    def currentColor(self) -> QColor:  # noqa: N802
        return QColor(self._current)

    def current_color_value(self) -> str:
        return linear_color(self._linear) if self._linear is not None else _normalize_hex(self._current.name(QColor.NameFormat.HexArgb))

    def _pick_swatch(self, value: str) -> None:
        self.set_color_value(value)
        if self._rgb_only:
            # Delete/replace must target the clicked swatch, even if another
            # entry has the same RGB and a different alpha or linear value.
            original = editing_color(value)
            self._recent_list.set_selected_color(original)
            self._custom_grid.set_selected_color(original)

    def set_color_value(self, value: str) -> None:
        if self._rgb_only:
            # A saved RGBA/HDR swatch keeps its original storage value.
            # Only its visible RGB is used for the current theme selection.
            self.setCurrentColor(display_color(value))
            return
        linear = linear_rgba(value)
        if linear is None:
            self.setCurrentColor(QColor(value))
        else:
            self._set_linear_color(linear)

    def _set_linear_color(self, channels) -> None:
        value = linear_color(channels)
        self._linear = linear_rgba(value)
        self._linear_hue, self._linear_saturation, _ = linear_hsv(
            self._linear, self._linear_hue, self._linear_saturation)
        color = display_color(value)
        h, s, v, _ = color.getHsvF()
        if h >= 0:
            self._hue = h * 360
        if v > 0:
            self._saturation = s
        self._value = v
        self._apply_color(color, preserve_linear=True)

    def _set_preview_exposure(self, value: float) -> None:
        self._preview_exposure = value
        self._sync_controls()

    def selectedColor(self) -> QColor:  # noqa: N802
        return (ColorSelection(self._selected, self._selected_value) if self._selected_value is not None
                and self._selected_value.startswith('linear(') else QColor(self._selected))

    def set_initial_color(
        self, color: QColor, *, rgb_only: bool = False, snapshot: dict | None = None,
    ) -> None:
        self._rgb_only = rgb_only
        self._pro_channels.set_rgb_only(rgb_only)
        if rgb_only:
            self._hex_edit.setPlaceholderText("#RRGGBB")
            bind(self._hex_edit.setToolTip, "请输入 RGB 色号（#RGB 或 #RRGGBB）")
            bind(self._hex_hint.setText, "请输入 RGB 色号（#RGB 或 #RRGGBB）")
        else:
            self._hex_edit.setPlaceholderText("#RRGGBB / #AARRGGBB")
            bind(self._hex_edit.setToolTip, "支持 RGB / ARGB 色号；8 位格式的前两位为 Alpha")
            bind(self._hex_hint.setText, "请输入有效色号：#RRGGBB 或 #AARRGGBB")
        if snapshot is None:
            try:
                snapshot = self._picker_settings.load()
            except Exception:
                logging.getLogger(__name__).warning("读取调色器设置失败", exc_info=True)
                snapshot = {}
        self._restore_picker_mode(snapshot)
        self._restore_detail_mode(snapshot)
        self._restore_numeric_mode(snapshot)
        self.set_recent_colors(recent_colors(snapshot=snapshot))
        self.set_custom_colors(custom_colors(snapshot=snapshot))
        if not color.isValid():
            color = QColor("#FFFFFF")
        if rgb_only:
            color = QColor(color)
            color.setAlpha(255)
        original = selected_color_value(color)
        self._selected = QColor()
        self._selected_value = None
        self._linear = None
        self._linear_hue = self._linear_saturation = 0.
        self._preview_exposure = 0.
        with QSignalBlocker(self._exposure_spin):
            self._exposure_spin.setValue(0)
        self._deleted_recent_rgba: set[int] = set()
        self._deleted_recent_values: set[str] = set()
        for slider in self._pro_channels.sliders.values():
            slider.linear_max = 1.
        self._hue, self._saturation = 0.0, 0.0
        self._original_swatch.set_color(color)
        self.setCurrentColor(color)
        self._original_value = original
        if original.startswith('linear('):
            self.set_color_value(original)

    def setCurrentColor(self, color: QColor) -> None:  # noqa: N802
        if not color.isValid():
            return
        hue, saturation, value, _alpha = color.getHsvF()
        if hue >= 0:
            self._hue = hue * 360
        if value > 0:
            self._saturation = saturation
        self._value = value
        self._apply_color(color)

    def _apply_color(self, color: QColor, *, preserve_linear=False) -> None:
        if not preserve_linear:
            self._linear = None
        if self._rgb_only and color.alphaF() != 1.0:
            color = QColor(color)
            color.setAlpha(255)
        changed = color.getRgbF() != self._current.getRgbF()
        self._current = QColor(color)
        self._sync_controls()
        if changed:
            self.currentColorChanged.emit(QColor(color))
        value = self.current_color_value()
        if value != getattr(self, '_last_emitted_value', None):
            self._last_emitted_value = value
            self.colorValueChanged.emit(value)

    def _sync_controls(self) -> None:
        linear_mode = self._pro_channels._numeric_mode == 'linear'
        hue, saturation = self._hue, self._saturation
        if linear_mode:
            channels = self._linear or rgba_float(self.current_color_value())
            hue, saturation, _ = linear_hsv(channels, self._linear_hue, self._linear_saturation)
        self._color_wheel.setProperty('linearEncoding', linear_mode)
        self._color_wheel.set_color(hue, saturation)
        self._color_plane.setProperty('linearEncoding', linear_mode)
        self._color_plane.set_color(hue, saturation)
        full_value = QColor.fromHsvF(self._hue / 360, self._saturation, 1)
        self._value_slider.set_color(full_value, round(self._value * 255))
        self._alpha_slider.set_color(self._current)
        self._current_swatch.set_color(display_color(self.current_color_value(), self._preview_exposure)
                                      if self._linear is not None else self._current)
        self._recent_list.set_selected_color(editing_color(self.current_color_value()))
        self._custom_grid.set_selected_color(editing_color(self.current_color_value()))
        self._pro_channels.sync(self._current, self._hue, self._saturation, self._value, self._linear)
        linear_mode = self._pro_channels._numeric_mode == 'linear'
        for widget in (self._exposure_label, self._exposure_spin, self._linear_hint):
            widget.setVisible(linear_mode and self._detail_mode_switch.currentRouteKey() == 'pro')
        self._hex_edit.setText(_normalize_hex(self._current.name(QColor.NameFormat.HexArgb)))
        self._hex_hint.hide()
        self._ok_button.setEnabled(True)

    def _switch_color_mode(self, mode: str) -> None:
        # Both surfaces share HS state; switching presentation must never
        # round RGB, reset latent hue, or commit an unfinished hex edit.
        self._picker_stack.setCurrentWidget(
            self._color_plane if mode == "palette" else self._color_wheel
        )
        try:
            # Read fresh settings so this preference cannot overwrite recent
            # colors, preset libraries or output settings edited elsewhere.
            data = self._picker_settings.load()
            if data.get("color_picker_mode") != mode:
                data["color_picker_mode"] = mode
                self._picker_settings.save(data)
        except Exception:
            logging.getLogger(__name__).warning("保存调色模式失败", exc_info=True)

    def _show_detail_mode(self, mode: str) -> None:
        self._pro_channels.setVisible(mode == "pro")
        self._value_slider.setVisible(mode != "pro")
        self._alpha_slider.setVisible(mode != "pro" and not self._rgb_only)
        # History may scroll within the upper pane on shorter screens; it must
        # not establish the minimum height of the channel area below it.
        self._recent_list.setMinimumHeight(40 if mode == "pro" else 100)
        if hasattr(self, '_exposure_spin'):
            for widget in (self._exposure_label, self._exposure_spin, self._linear_hint):
                widget.setVisible(mode == 'pro' and self._pro_channels._numeric_mode == 'linear')

    def _switch_detail_mode(self, mode: str) -> None:
        self._show_detail_mode(mode)
        try:
            data = self._picker_settings.load()
            data["color_picker_detail_mode"] = mode
            self._picker_settings.save(data)
        except Exception:
            logging.getLogger(__name__).warning("保存调色器功能模式失败", exc_info=True)

    def _restore_detail_mode(self, snapshot: dict) -> None:
        mode = snapshot.get("color_picker_detail_mode", "simple")
        if mode not in ("simple", "pro"):
            mode = "simple"
        with QSignalBlocker(self._detail_mode_switch):
            self._detail_mode_switch.setCurrentItem(mode)
        self._show_detail_mode(mode)

    def _set_pro_channel(self, channel: str, value: float) -> None:
        if self._pro_channels._numeric_mode == 'linear':
            channels = list(self._linear or (*[srgb_to_linear(c) for c in self._current.getRgbF()[:3]], self._current.alphaF()))
            if channel in ('red', 'green', 'blue', 'pro_alpha'):
                channels[{'red': 0, 'green': 1, 'blue': 2, 'pro_alpha': 3}[channel]] = value
            else:
                h, s, v = linear_hsv(channels, self._linear_hue, self._linear_saturation)
                h, s, v = (value if channel == 'hue' else h,
                           value if channel == 'saturation' else s, value if channel == 'pro_value' else v)
                self._linear_hue, self._linear_saturation = h, s
                channels = hsv_linear(h, s, v, channels[3])
            self._set_linear_color(channels)
            return
        normalized = self._pro_channels._numeric_mode == "normalized"
        if self._linear is not None:
            channels = list(self._linear)
            if channel in ('red', 'green', 'blue'):
                channels[{'red': 0, 'green': 1, 'blue': 2}[channel]] = srgb_to_linear(value / 255)
            elif channel == 'pro_alpha':
                channels[3] = value / 100
            else:
                h, s, v = colorsys.rgb_to_hsv(*[linear_to_srgb(c) for c in channels[:3]])
                rgb = colorsys.hsv_to_rgb((value % 360) / 360 if channel == 'hue' else h,
                                         value / 100 if channel == 'saturation' else s,
                                         value / 100 if channel == 'pro_value' else v)
                channels[:3] = [srgb_to_linear(c) for c in rgb]
            self._set_linear_color(channels)
            return
        if channel in ("red", "green", "blue"):
            color = self.currentColor()
            if normalized:
                getattr(color, {"red": "setRedF", "green": "setGreenF", "blue": "setBlueF"}[channel])(value / 255)
            else:
                getattr(color, {"red": "setRed", "green": "setGreen", "blue": "setBlue"}[channel])(round(value))
            self.setCurrentColor(color)
        elif channel == "pro_alpha":
            if normalized:
                color = self.currentColor()
                color.setAlphaF(value / 100)
                self._apply_color(color)
            else:
                self._set_current_alpha(round(value / 100 * 255))
        else:
            if channel == "hue":
                self._hue = value % 360
            elif channel == "saturation":
                self._saturation = value / 100
            elif channel == "pro_value":
                self._value = value / 100
            self._apply_hsv()

    def _switch_numeric_mode(self, mode: str) -> None:
        if mode == 'linear' and self._linear is None:
            self._linear_hue, self._linear_saturation, _ = linear_hsv(
                rgba_float(self.current_color_value()), self._hue, self._saturation)
        self._pro_channels.set_numeric_mode(mode)
        # Only update channel presentation: preserve unfinished hex input and
        # latent HSV state, and never emit a color change for a range switch.
        pending, cursor = self._hex_edit.text(), self._hex_edit.cursorPosition()
        hint, enabled = self._hex_hint.isHidden(), self._ok_button.isEnabled()
        self._sync_controls()
        self._hex_edit.setText(pending)
        self._hex_edit.setCursorPosition(cursor)
        self._hex_hint.setHidden(hint)
        self._ok_button.setEnabled(enabled)
        try:
            data = self._picker_settings.load()
            data[self._numeric_mode_key] = mode
            self._picker_settings.save(data)
        except Exception:
            logging.getLogger(__name__).warning("保存调色器数值范围失败", exc_info=True)

    @property
    def _numeric_mode_key(self) -> str:
        # An sRGB session must never replace the editor's UE linear preference.
        return "color_picker_rgb_numeric_mode" if self._rgb_only else "color_picker_numeric_mode"

    def _restore_numeric_mode(self, snapshot: dict) -> None:
        mode = snapshot.get(self._numeric_mode_key, "standard")
        if mode not in ("standard", "normalized", "linear") or (self._rgb_only and mode == "linear"):
            mode = "standard"
        self._pro_channels.set_numeric_mode(mode)

    def _restore_picker_mode(self, snapshot: dict) -> None:
        mode = snapshot.get("color_picker_mode", "wheel")
        if mode not in ("wheel", "palette"):
            mode = "wheel"
        with QSignalBlocker(self._picker_mode_switch):
            self._picker_mode_switch.setCurrentItem(mode)
        self._picker_stack.setCurrentWidget(
            self._color_plane if mode == "palette" else self._color_wheel
        )

    def _set_hue_saturation(self, hue: float, saturation: float) -> None:
        if self._pro_channels._numeric_mode == 'linear':
            channels = self._linear or rgba_float(self.current_color_value())
            self._linear_hue, self._linear_saturation = hue, saturation
            self._set_linear_color(hsv_linear(hue, saturation, max(channels[:3]), channels[3]))
            return
        self._hue, self._saturation = hue, saturation
        self._apply_hsv()

    def _apply_hsv(self) -> None:
        if self._linear is not None:
            value = max(linear_to_srgb(c) for c in self._linear[:3])
            rgb = colorsys.hsv_to_rgb(self._hue / 360, self._saturation, value)
            self._set_linear_color((*[srgb_to_linear(c) for c in rgb], self._linear[3]))
            return
        self._apply_color(QColor.fromHsvF(self._hue / 360, self._saturation, self._value,
                                         self._current.alphaF()))

    def _set_value(self, value: int) -> None:
        if self._linear is not None:
            rgb = colorsys.hsv_to_rgb(self._hue / 360, self._saturation, value / 255)
            self._set_linear_color((*[srgb_to_linear(c) for c in rgb], self._linear[3]))
            return
        self._value = value / 255
        self._apply_hsv()

    def _set_current_alpha(self, alpha: int) -> None:
        if self._linear is not None:
            self._set_linear_color((*self._linear[:3], alpha / 255))
            return
        color = self.currentColor()
        color.setAlpha(alpha)
        self._apply_color(color)

    def _parse_hex(self, text: str) -> Optional[str]:
        if self._rgb_only and len(text.strip().removeprefix("#")) not in (3, 6):
            return None
        return _parse_hex_color(text)

    def _edit_hex(self, text: str) -> None:
        parsed = self._parse_hex(text)
        if parsed is None:
            self._hex_hint.show()
            self._ok_button.setEnabled(False)
            return
        cursor = self._hex_edit.cursorPosition()
        self.set_color_value(parsed)
        # Keep the user's partially typed spelling and cursor while updating
        # the other controls; normalize once focus leaves the editor.
        self._hex_edit.setText(text)
        self._hex_edit.setCursorPosition(cursor)

    def _finish_hex(self) -> None:
        if self._parse_hex(self._hex_edit.text()) is not None:
            self._sync_controls()

    def set_recent_colors(self, colors: list[QColor]) -> None:
        self._recent_list.set_colors(colors)
        self._recent_list.set_selected_color(editing_color(self.current_color_value()))

    def set_custom_colors(self, values: list[Optional[str]]) -> None:
        self._custom_grid.set_colors(values)
        self._custom_grid.set_selected_color(editing_color(self.current_color_value()))

    def _save_custom_color(self, index: int) -> None:
        # Saving keeps the current color; it neither picks nor accepts it.
        save_custom_color(index, self.current_color_value())
        self.set_custom_colors(custom_colors())

    def _remove_custom_color(self, index: int) -> None:
        value = self._custom_grid.values()[index]
        if value:
            remove_custom_color(index, value)
        self.set_custom_colors(custom_colors())

    def _delete_current_color(self) -> None:
        selected = self._recent_list._selected_color
        if not selected.isValid():
            return
        self._deleted_recent_rgba.add(selected.rgba())
        self._deleted_recent_values.add(_normalize_hex(selected_color_value(selected)))
        remove_recent_color(selected)
        self.set_recent_colors(recent_colors())

    def remember_selected_color(self, color: QColor) -> None:
        # Accepting the current preview must not immediately undo a deletion.
        if _normalize_hex(selected_color_value(color)) not in self._deleted_recent_values:
            record_recent_color(color)

    def _record_dropped_color(self, color: QColor) -> None:
        self._deleted_recent_rgba.discard(color.rgba())
        self._deleted_recent_values.discard(_normalize_hex(selected_color_value(color)))
        record_recent_color(color)
        self.set_recent_colors(recent_colors())

    def _pick_screen_color(self) -> None:
        if self._screen_picker is not None:
            return
        original = self.current_color_value()
        picked = False
        picker = ScreenColorPicker()
        picker.setParent(self, picker.windowFlags())
        self._screen_picker = picker

        def confirm(color: QColor) -> None:
            nonlocal picked
            picked = True
            self.setCurrentColor(color)
            self.set_recent_colors(recent_colors())

        def finish() -> None:
            self._screen_picker = None
            if not picked:
                self.set_color_value(original)
            self._ensure_active()

        picker.colorHovered.connect(self.setCurrentColor)
        picker.colorPicked.connect(confirm)
        picker.finished.connect(finish)
        picker.start()

    def accept(self) -> None:
        if self._parse_hex(self._hex_edit.text()) is None:
            self._hex_edit.setFocus()
            return
        self._selected = self.currentColor()
        self._selected_value = self.current_color_value()
        super().accept()

    def done(self, result: int) -> None:
        if self._screen_picker is not None:
            self._screen_picker.cancel()
        super().done(result)

    def _ensure_active(self) -> None:
        if not sip.isdeleted(self) and self.isVisible():
            self.raise_()
            self.activateWindow()

    def _reset_titlebar_button_states(self) -> None:
        # A mouse click closes/hides the cached dialog before the close button
        # receives leaveEvent. Its independent PRESSED state then survives the
        # next show and makes TitleBarBase.canDrag() reject the entire bar.
        for button in (self.titleBar.minBtn, self.titleBar.maxBtn, self.titleBar.closeBtn):
            button.setDown(False)
            button.setState(TitleBarButtonState.NORMAL)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._reset_titlebar_button_states()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        self._reset_titlebar_button_states()
        super().showEvent(event)
        self._ensure_active()
        QTimer.singleShot(0, self._ensure_active)


_shared_color_dialog: Optional[_ColorDialog] = None

_recent_color_store = RecentColorStore()


def recent_colors(*, snapshot: dict | None = None) -> list[QColor]:
    """Shared user history, newest first, including alpha and across restarts."""
    try:
        return [editing_color(color) for color in _recent_color_store.load(snapshot=snapshot)]
    except Exception:
        logging.getLogger(__name__).warning("读取最近颜色失败", exc_info=True)
        return []


def clear_recent_colors() -> None:
    _recent_color_store.clear()


def record_recent_color(color: QColor) -> None:
    """Move ``color`` to the front of the recent list, dropping duplicates."""
    if not color.isValid():
        return
    try:
        _recent_color_store.remember(selected_color_value(color))
    except Exception:
        logging.getLogger(__name__).warning("保存最近颜色失败", exc_info=True)


def remove_recent_color(color: QColor) -> None:
    """Remove only the exact RGBA entry, leaving same-RGB variants alone."""
    if color.isValid():
        try:
            _recent_color_store.remove(selected_color_value(color))
        except Exception:
            logging.getLogger(__name__).warning("删除最近颜色失败", exc_info=True)


_custom_color_store = CustomColorStore()


def custom_colors(*, snapshot: dict | None = None) -> list[Optional[str]]:
    """User-saved slots (``None`` when empty), kept across projects and restarts."""
    try:
        return _custom_color_store.load(snapshot=snapshot)
    except Exception:
        logging.getLogger(__name__).warning("读取自定义颜色失败", exc_info=True)
        return [None] * CUSTOM_COLOR_SLOTS


def clear_custom_colors() -> None:
    _custom_color_store.clear()


def save_custom_color(index: int, value: str) -> Optional[int]:
    """Save ``value`` into slot ``index``; an already saved color is not duplicated."""
    try:
        return _custom_color_store.store(index, value)
    except Exception:
        logging.getLogger(__name__).warning("保存自定义颜色失败", exc_info=True)
        return None


def remove_custom_color(index: int, value: str) -> None:
    """Clear slot ``index`` only while it still holds ``value``."""
    try:
        _custom_color_store.remove(index, value)
    except Exception:
        logging.getLogger(__name__).warning("删除自定义颜色失败", exc_info=True)


def _alive_color_dialog() -> Optional[_ColorDialog]:
    """Return the cached dialog unless Qt already destroyed its C++ object."""
    dialog = _shared_color_dialog
    if dialog is None or sip.isdeleted(dialog):
        return None
    return dialog


def prewarm_color_dialog() -> None:
    """Build the shared color dialog ahead of the first click.

    Building the Fluent inputs and painted surfaces at panel creation time
    moves that cost off the first color click.
    """
    global _shared_color_dialog
    if _alive_color_dialog() is not None:
        return
    dialog = _ColorDialog(QColor("#FFFFFF"), prewarm=True)
    # sizeHint() forces the internal layout pass so the later exec() only
    # needs to show the already-built widget tree.
    dialog.sizeHint()
    _shared_color_dialog = dialog


def _adopt_color_dialog_owner(
    dialog: _ColorDialog, parent: Optional[QWidget]
) -> None:
    """Set native ownership without reparenting the cached QWidget tree.

    QWidget.setParent() on this already-native frameless dialog promotes host
    siblings and recreates its HWND. Keep the independent widget lifetime and
    use QWindow's transient relationship solely for native stacking/focus.
    """
    anchor = parent.window() if parent is not None else None
    if anchor is None:
        return
    anchor.winId()
    dialog.winId()
    dialog.windowHandle().setTransientParent(anchor.windowHandle())


def _release_color_dialog_owner(dialog: _ColorDialog) -> None:
    """Clear native ownership without destroying/recreating the dialog HWND."""
    try:
        handle = dialog.windowHandle()
        if handle is not None:
            handle.setTransientParent(None)
    except RuntimeError:
        # exec() 期间父窗口被销毁时，对话框也已经被 Qt 连带删除了。
        pass


def _select_color(
    current: QColor, parent: QWidget, title: str, *, rgb_only: bool = False,
    preview: Optional[Callable[[str], None]] = None,
) -> QColor:
    """Open the regular color dialog used by the palette action.

    The shared instance is re-owned and reset on every open, retaining
    shared user history while keeping the original-color comparison fresh.
    """
    global _shared_color_dialog
    dialog = _alive_color_dialog()
    if dialog is not None and dialog.isVisible():
        # The host remains interactive during exec(). A second request must
        # not reset the active selection or move the dialog to a new owner.
        dialog._ensure_active()
        return QColor()
    if dialog is None:
        dialog = _ColorDialog(current, rgb_only=rgb_only)
        _shared_color_dialog = dialog
    else:
        dialog.set_initial_color(current, rgb_only=rgb_only)
    bind(dialog.setWindowTitle, title)
    _adopt_color_dialog_owner(dialog, parent)
    owner = parent.window() if parent is not None else None
    # Transient ownership only controls stacking. A modeless settings window
    # can finish and delete its controls while the picker is still open.
    if isinstance(owner, QDialog):
        owner.finished.connect(dialog.reject)
    if preview is not None:
        dialog.colorValueChanged.connect(preview)
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return QColor()
        selected = dialog.selectedColor()
        dialog.remember_selected_color(selected)
        return selected
    finally:
        if preview is not None and not sip.isdeleted(dialog):
            dialog.colorValueChanged.disconnect(preview)
        if isinstance(owner, QDialog) and not sip.isdeleted(owner) and not sip.isdeleted(dialog):
            owner.finished.disconnect(dialog.reject)
        _release_color_dialog_owner(dialog)


