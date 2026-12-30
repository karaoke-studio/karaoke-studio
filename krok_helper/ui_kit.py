"""工作台共用的基础控件与字体工具。

从 ``gui_qt.py`` 里抽出来的一层薄公共件，让页面模块（``alignment/``、
``video_download/`` …）能直接复用，而不必反过来 import ``gui_qt`` ——
后者会导致循环依赖，也是各页各自复制一份 ``CardWidget`` 的原因。

只放"没有业务语义、任何页面都可能用"的东西；带工作流状态的控件请留在
各自的页面包里。
"""

from __future__ import annotations

import ctypes
import sys
from weakref import WeakSet

from PyQt6 import sip
from PyQt6.QtCore import QChar, QObject, QRectF, Qt, pyqtProperty, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QFontMetrics, QGuiApplication, QIcon, QIconEngine, QImage, QPainter, QPen
from PyQt6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

# ``QComboBox`` 这个名字在本仓库一律指 qfluentwidgets 的 ``ComboBox``；
# 换成 PyQt 原生的会让下拉框退回系统外观，和整页对不上。
from qfluentwidgets import AvatarWidget, ComboBox as QComboBox, SimpleCardWidget
from qfluentwidgets.components.widgets.combo_box import ComboBoxMenu
from qfluentwidgets.components.widgets.menu import MenuAnimationType

from .qt_ui_font import apply_windows_ui_font_hinting, windows_ui_font

#: Win11 圆角策略：下拉菜单自绘边框，交给 DWM 会多一层描边。
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWCP_DONOTROUND = 1
DWMWA_COLOR_NONE = 0xFFFFFFFE


def disable_dwm_popup_frame(widget: QWidget) -> None:
    """Suppress Windows 11 DWM rounded corners and outer border on translucent popups."""

    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        preference = ctypes.c_int(DWMWCP_DONOTROUND)
        dwm(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(preference), ctypes.sizeof(preference))
        border_none = ctypes.c_uint(DWMWA_COLOR_NONE)
        dwm(hwnd, DWMWA_BORDER_COLOR, ctypes.byref(border_none), ctypes.sizeof(border_none))
    except Exception:
        pass


__all__ = [
    "apply_card_shadow",
    "apply_safe_label_metrics",
    "CardWidget",
    "StyledComboBox",
    "select_color",
    "WhiteComboBoxMenu",
    "build_lyrics_ui_font",
    "combo_box_view_qss",
    "ControlBar",
    "DEFAULT_UI_FONT_FAMILIES",
    "disable_dwm_popup_frame",
    "ElidedLabel",
    "build_app_ui_font",
    "configure_korean_font_fallback",
    "apply_workbench_ui_font_hinting",
    "workbench_ui_fonts",
]


DEFAULT_UI_FONT_FAMILIES = [
    "Microsoft YaHei UI",
    "Microsoft YaHei",
    "Segoe UI",
    "Yu Gothic UI",
    "Meiryo UI",
    "Meiryo",
    "PingFang SC",
]


def select_color(current: QColor, parent: QWidget, title: str, *, rgb_only: bool = False) -> QColor:
    """Open the shared Fluent picker. Cancel returns an invalid QColor.

    Use rgb_only for opaque sRGB settings. The full editor also supports
    transparency and linear color values. Both share swatches and history.
    """
    # The picker uses ui_kit fonts. Load it only when needed by the caller.
    from .subtitle_render.frontend.properties.color_controls import _select_color

    return _select_color(current, parent, title, rgb_only=rgb_only)


def configure_korean_font_fallback() -> bool:
    """Prefer the Windows Korean system font for missing Hangul glyphs only."""
    if sys.platform != "win32" or QGuiApplication.instance() is None:
        return False
    family = "Malgun Gothic"
    if family not in QFontDatabase.families():
        return False
    script = QChar.Script.Script_Hangul
    previous = QFontDatabase.applicationFallbackFontFamilies(script)
    preferred = [family] + [name for name in previous if name.casefold() != family.casefold()]
    if previous != preferred:
        QFontDatabase.setApplicationFallbackFontFamilies(script, preferred)
    return True


def build_app_ui_font(*, point_size: float = 10.5, bold: bool = False) -> QFont:
    from strange_uta_game.frontend.font_utils import ui_font_families

    font = QFont()
    font.setFamilies(ui_font_families())
    font.setPointSizeF(point_size)
    font.setStyleStrategy(QFont.StyleStrategy.PreferDefault)
    if sys.platform != "win32":
        font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
    if bold:
        font.setBold(True)
    return windows_ui_font(font)


def apply_workbench_ui_font_hinting() -> None:
    # These paint their own labels, markers, or timecodes on a QWidget.
    apply_windows_ui_font_hinting(QGuiApplication.instance(), painted_controls=(
        "WaveformView", "ArrangementView", "WizardStepper", "TrackTimelineView",
        "ClipRangeBar", "MenuGroupHeader", "_RenderBusyBadge", "_CharChipsView",
        "GradientPathWheel", "RadialGradientPad", "ScreenColorPicker", "InterfacePreview",
    ))


class _WorkbenchUiFonts(QObject):
    """Share SUG's application font with fixed-width controls and Qt Quick."""

    changed = pyqtSignal()

    def __init__(self, app: QGuiApplication) -> None:
        super().__init__(app)
        self._widgets: WeakSet[QWidget] = WeakSet()
        self._default = (
            "Consolas" if "Consolas" in QFontDatabase.families()
            else QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
        )
        self._override: str | None = None
        apply_workbench_ui_font_hinting()

    @pyqtProperty(QFont, notify=changed)
    def interfaceFont(self) -> QFont:
        return windows_ui_font(QGuiApplication.font())

    @pyqtProperty(QFont, notify=changed)
    def fixedFont(self) -> QFont:
        font = QGuiApplication.font()
        if not self._override:
            font.setFamilies(list(dict.fromkeys([self._default, *font.families()])))
        return windows_ui_font(font)

    def _apply(self, widget: QWidget) -> None:
        families = self.fixedFont.families()
        font = widget.font()
        if font.families() != families:
            font.setFamilies(families)
            widget.setFont(font)

    def bind_fixed(self, widget: QWidget) -> None:
        self._widgets.add(widget)
        self._apply(widget)

    def set_family(self, family: str) -> None:
        from strange_uta_game.frontend.font_utils import resolve_ui_font_override, set_ui_font_override

        effective = resolve_ui_font_override(family)
        if effective != self._override:
            self._override = set_ui_font_override(effective)
            self.refresh()

    def refresh(self) -> None:
        # SUG's language/family switch calls QApplication.setFont(), which clears
        # Qt's per-class widget fonts and also updates the fallback family chain.
        apply_workbench_ui_font_hinting()
        for widget in tuple(self._widgets):
            if not sip.isdeleted(widget):
                self._apply(widget)
        self.changed.emit()


def workbench_ui_fonts() -> _WorkbenchUiFonts:
    app = QGuiApplication.instance()
    if not hasattr(app, "_workbench_ui_fonts"):
        app._workbench_ui_fonts = _WorkbenchUiFonts(app)
    return app._workbench_ui_fonts


class CardWidget(QFrame):
    """圆角卡片容器。配色由全局 QSS 的 ``QFrame[cardWidget="true"]`` 驱动。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        radius: int = 10,
        padding: tuple[int, int, int, int] = (14, 14, 14, 14),
        spacing: int = 12,
    ) -> None:
        super().__init__(parent)
        self.setProperty("cardWidget", True)
        self.setProperty("cardRadius", radius)
        self._default_padding = padding
        self._default_spacing = spacing

    def createVBoxLayout(self) -> QVBoxLayout:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*self._default_padding)
        layout.setSpacing(self._default_spacing)
        return layout

    def createHBoxLayout(self) -> QHBoxLayout:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(*self._default_padding)
        layout.setSpacing(self._default_spacing)
        return layout

    def createGridLayout(self) -> QGridLayout:
        layout = QGridLayout(self)
        layout.setContentsMargins(*self._default_padding)
        layout.setHorizontalSpacing(self._default_spacing)
        layout.setVerticalSpacing(self._default_spacing)
        return layout


def settings_card(heading: QLabel) -> tuple[SimpleCardWidget, QGridLayout]:
    """A two-column form with a heading independent of the field label widths."""
    card = SimpleCardWidget()
    layout = QGridLayout(card)
    layout.setContentsMargins(16, 16, 16, 16)
    layout.setHorizontalSpacing(14)
    layout.setVerticalSpacing(10)
    layout.setColumnStretch(1, 1)
    layout.addWidget(heading, 0, 0, 1, 2)
    return card, layout


class ElidedLabel(QLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = ""
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setWordWrap(False)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self._sync_elided_text()

    def setFont(self, font: QFont) -> None:  # noqa: N802
        super().setFont(font)
        self._sync_elided_text()

    def setMaximumWidth(self, maxw: int) -> None:  # noqa: N802
        super().setMaximumWidth(maxw)
        self._sync_elided_text()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_elided_text()

    def _sync_elided_text(self) -> None:
        width = max(0, self.width())
        if width <= 0 and self.maximumWidth() < 16_777_215:
            width = self.maximumWidth()
        if width <= 0:
            display = self._full_text
        else:
            display = self.fontMetrics().elidedText(
                self._full_text,
                Qt.TextElideMode.ElideRight,
                width,
            )
        if super().text() != display:
            super().setText(display)


class ControlBar(CardWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, radius=10, padding=(14, 12, 14, 12), spacing=10)

    def apply_button_metrics(self, *buttons: QWidget) -> None:
        for button in buttons:
            if hasattr(button, "setMinimumHeight"):
                button.setMinimumHeight(34)


class _ForegroundIcon(QIconEngine):
    """Tint a monochrome icon on demand, including after a live theme switch."""

    def __init__(self, source: QIcon):
        super().__init__()
        self.source = source
        self._key = None

    def clone(self):
        return _ForegroundIcon(self.source)

    def paint(self, painter, rect, mode, state):
        pixmap = self.scaledPixmap(rect.size(), mode, state, painter.device().devicePixelRatioF())
        painter.drawPixmap(rect, pixmap)

    def pixmap(self, size, mode, state):
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size, mode, state, scale):  # noqa: N802
        from krok_helper.theme_workbench import palette

        p = palette()
        color = p.text_disabled if mode == QIcon.Mode.Disabled else p.text_primary
        key = (size.width(), size.height(), scale, color)
        if key != self._key:
            pixmap = self.source.pixmap(size, scale)
            if pixmap.isNull():
                return pixmap
            with QPainter(pixmap) as painter:
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
                painter.fillRect(pixmap.rect(), QColor(color))
            self._pixmap = pixmap
            self._key = key
        return self._pixmap


def foreground_icon(source: QIcon) -> QIcon:
    return QIcon(_ForegroundIcon(source))


def combo_box_view_qss() -> str:
    from krok_helper.theme_workbench import palette

    p = palette()
    selected_bg = p.accent_subtle_bg
    return f"""
    QAbstractItemView {{
        background-color: transparent;
        border: none;
        border-radius: 0px;
        padding: 4px;
        outline: none;
        color: {p.text_primary};
        selection-background-color: {selected_bg};
        selection-color: {p.text_primary};
    }}

    QAbstractItemView::item {{
        height: 32px;
        padding: 0 12px;
        border-radius: 6px;
        color: {p.text_primary};
    }}

    QAbstractItemView::item:hover {{
        background-color: {p.table_row_hover};
    }}

    QAbstractItemView::item:selected {{
        background-color: {selected_bg};
        color: {p.text_primary};
    }}
    """


def build_lyrics_ui_font(*, point_size: float = 10.5, bold: bool = False) -> QFont:
    return build_app_ui_font(point_size=point_size, bold=bold)


class WhiteComboBoxMenu(ComboBoxMenu):
    def __init__(self, parent=None):
        from krok_helper.theme_workbench import themed

        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.NoDropShadowWindowHint)
        # 保留 qfluentwidgets 默认的透明顶层窗口，不要关闭 WA_TranslucentBackground
        themed(self.view, combo_box_view_qss)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.hBoxLayout.setContentsMargins(0, 0, 0, 0)
        self.hBoxLayout.setSpacing(0)
        self.view.setViewportMargins(0, 0, 0, 0)
        self.setShadowEffect(blurRadius=0, offset=(0, 0), color=QColor(0, 0, 0, 0))

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        disable_dwm_popup_frame(self)

    def exec(self, pos, ani=True, aniType=MenuAnimationType.DROP_DOWN):
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.adjustSize(pos, aniType)

        overflow = self.view.verticalScrollBar().maximum()
        if overflow > 0:
            self.view.setFixedHeight(self.view.height() + overflow + 8)

        self.adjustSize()
        return super().exec(pos, ani, aniType)

    def paintEvent(self, event) -> None:  # noqa: N802
        from krok_helper.theme_workbench import palette

        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(p.input_border), 1))
        painter.setBrush(QColor(p.card_bg))
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)


class AvatarLabel(AvatarWidget):
    """Fluent avatar with a theme-aware initial when the image is unavailable."""

    def __init__(self, size: int = 34, parent: QWidget | None = None, *, video: bool = False) -> None:
        super().__init__(parent)
        self.setRadius(size // 2)
        self._video = video
        self.setText("▶" if video else "B")
        from krok_helper.theme_workbench import theme
        theme.changed.connect(self.update)

    def set_avatar(self, name: str, data: bytes = b"") -> None:
        self.setText(name.strip()[:1].upper() or "B")
        self.setImage(QImage.fromData(data) if data else QImage())

    def _drawTextAvatar(self, painter: QPainter) -> None:  # noqa: N802
        from krok_helper.theme_workbench import palette

        colors = palette()
        painter.setBrush(QColor(colors.error_bg if self._video else colors.accent_subtle_bg))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(self.rect()))
        painter.setPen(QColor(colors.error_text if self._video else colors.accent_badge_text))
        font = self.font()
        font.setBold(True)
        painter.setFont(windows_ui_font(font, device=self))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())


class StyledComboBox(QComboBox):
    def __init__(self, parent: QWidget | None = None) -> None:
        from krok_helper.theme_workbench import style_combo_box

        super().__init__(parent)
        style_combo_box(self)

    def _createComboMenu(self):
        return WhiteComboBoxMenu(self)


def apply_safe_label_metrics(
    label: QLabel,
    font: QFont,
    *,
    top_padding: int = 3,
    bottom_padding: int = 2,
) -> None:
    margins = label.contentsMargins()
    label.setContentsMargins(margins.left(), top_padding, margins.right(), bottom_padding)
    label.setMinimumHeight(QFontMetrics(font).height() + top_padding + bottom_padding)


def apply_card_shadow(
    widget: QWidget,
    *,
    alpha: int = 20,
    blur_radius: int = 12,
    y_offset: int = 2,
) -> None:
    shadow = QGraphicsDropShadowEffect(widget)
    shadow.setBlurRadius(blur_radius)
    shadow.setXOffset(0)
    shadow.setYOffset(y_offset)
    shadow.setColor(QColor(16, 24, 40, alpha))
    widget.setGraphicsEffect(shadow)


def pin_lyric_font_style(font: QFont) -> QFont:
    """Resolve weight within the primary family, retaining missing-glyph fallback.

    Pin a concrete face instead of leaving a weight-only request to the platform.
    With no bold face, retain the closest face and request synthetic emboldening.
    Do not cache: application/system font installation can change available faces.
    """
    families = font.families()
    if not families:
        return font
    family = families[0]
    styles = QFontDatabase.styles(family)
    if not styles:
        return font
    requested_weight = font.weight()

    def score(style):
        candidate = QFontDatabase.font(family, style, font.pointSize())
        return (
            candidate.italic() != font.italic(),
            abs(candidate.stretch() - 100) if candidate.stretch() else 0,
            abs(QFontDatabase.weight(family, style) - requested_weight),
            style.casefold(),
        )

    font.setStyleName(min(styles, key=score))
    return font
