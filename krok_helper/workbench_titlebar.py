"""Windows 工作台标题栏。只接管顶部，保留系统边框、拖动和贴靠。"""

from __future__ import annotations

import sys

from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen, QRadialGradient
from PyQt6.QtWidgets import QAbstractButton, QHBoxLayout, QWidget

from krok_helper.config import APP_NAME, APP_TITLE
from krok_helper.localization import tr
from krok_helper.theme_workbench import palette, theme
from krok_helper.ui_motion import HoverMotion

if sys.platform == "win32":
    import ctypes
    from ctypes.wintypes import MSG, RECT

    import win32con as win
    import win32gui

    WM_NCMOUSELEAVE = 0x02A2


def _high_contrast() -> bool:
    hints = QGuiApplication.styleHints().accessibility()
    return hints.contrastPreference() == Qt.ContrastPreference.HighContrast


class _CaptionButton(HoverMotion, QAbstractButton):
    def __init__(self, action: str, parent: QWidget):
        super().__init__(parent)
        self.action = action
        self.setFixedSize(46, 42)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def paintEvent(self, event) -> None:
        p = palette()
        hover = self.hover_progress()
        close = self.action == "close"
        with QPainter(self) as paint:
            paint.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint.translate(self.width() / 2, self.height() / 2)
            if hover or self.isDown():
                tint = QColor("#C42B3B" if close else p.text_primary)
                alpha = hover * (1.0 if close else 0.09)
                if self.isDown():
                    alpha = 0.82 if close else 0.16
                tint.setAlphaF(alpha)
                paint.setPen(Qt.PenStyle.NoPen)
                paint.setBrush(tint)
                paint.drawRoundedRect(QRectF(-20, -15, 40, 30), 8, 8)
            color = QColor(p.text_primary if self.isActiveWindow() or hover else p.text_hint)
            if close and (hover > 0.55 or self.isDown()):
                color = QColor("white")
            pen = QPen(color, 1.25)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            paint.setPen(pen)
            paint.setBrush(Qt.BrushStyle.NoBrush)
            if self.action == "minimize":
                paint.drawLine(-5, 0, 5, 0)
            elif close:
                paint.drawLine(-5, -5, 5, 5)
                paint.drawLine(-5, 5, 5, -5)
            elif self.window().isMaximized():
                paint.drawRoundedRect(QRectF(-5, -3, 8, 8), 1.5, 1.5)
                paint.drawPolyline([QPointF(-3, -5), QPointF(5, -5), QPointF(5, 3)])
            else:
                paint.drawRoundedRect(QRectF(-5, -5, 10, 10), 2, 2)


class WorkbenchTitleBar(QWidget):
    def __init__(self, window: QWidget):
        super().__init__(window)
        self._system_caption = _high_contrast()
        self.setFixedHeight(42)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(24, 0, 0, 0)
        layout.setSpacing(0)
        layout.addStretch()
        self.minimize = _CaptionButton("minimize", self)
        self.maximize = _CaptionButton("maximize", self)
        self.close_button = _CaptionButton("close", self)
        for button in (self.minimize, self.maximize, self.close_button):
            layout.addWidget(button)
        self.minimize.clicked.connect(window.showMinimized)
        self.maximize.clicked.connect(self._toggle_maximized)
        self.close_button.clicked.connect(window.close)
        theme.changed.connect(self.update)
        self.update_state()

    def _toggle_maximized(self) -> None:
        window = self.window()
        if window.isMaximized():
            window.showNormal()
        else:
            window.showMaximized()

    def sync_contrast(self) -> None:
        """切到系统高对比度时，恢复原生标题栏及其非客户区。"""
        high_contrast = _high_contrast()
        if high_contrast == self._system_caption:
            return
        self._system_caption = high_contrast
        self.update_state()
        handle = self.window().windowHandle()
        if handle is not None:
            flags = (win.SWP_FRAMECHANGED | win.SWP_NOMOVE | win.SWP_NOSIZE
                     | win.SWP_NOZORDER | win.SWP_NOACTIVATE)
            win32gui.SetWindowPos(int(handle.winId()), 0, 0, 0, 0, 0, flags)

    def update_state(self) -> None:
        window = self.window()
        self.setVisible(not self._system_caption and not window.isFullScreen())
        for button, source in (
            (self.minimize, "最小化"),
            (self.maximize, "还原窗口" if window.isMaximized() else "最大化"),
            (self.close_button, "关闭窗口"),
        ):
            text = tr("Shell", source)
            button.setToolTip(text)
            button.setAccessibleName(text)
        self.update()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            self.update_state()

    def paintEvent(self, event) -> None:
        p = palette()
        with QPainter(self) as paint:
            paint.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            paint.fillRect(self.rect(), QColor(p.shell_bg))
            if not self.isActiveWindow():
                paint.setOpacity(0.72)
            # 顶部柔光在工作流卡片前完全淡出。
            paint.save()
            paint.scale(6, 1)
            glow = QRadialGradient(18, -6, 48)
            accent = QColor(p.accent_primary)
            accent.setAlpha(30 if p.is_dark else 22)
            glow.setColorAt(0, accent)
            accent.setAlpha(0)
            glow.setColorAt(1, accent)
            paint.fillRect(QRectF(0, 0, 66, 42), glow)
            paint.restore()
            self.window().windowIcon().paint(paint, 24, 9, 24, 24)
            font = self.font()
            font.setPixelSize(15)
            font.setWeight(QFont.Weight.DemiBold)
            paint.setFont(font)
            paint.setPen(QColor(p.text_primary))
            paint.drawText(self.rect().adjusted(58, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, APP_NAME)
            x = 58 + paint.fontMetrics().horizontalAdvance(APP_NAME) + 12
            pen = QPen(QColor(p.accent_primary), 2.2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            paint.setPen(pen)
            for i, amplitude in enumerate((1, 4, 7, 3, 1)):
                paint.drawLine(x + 4 * i, 21 - amplitude, x + 4 * i, 21 + amplitude)
            font.setPixelSize(13)
            font.setWeight(QFont.Weight.Medium)
            paint.setFont(font)
            paint.setPen(QColor(p.text_secondary))
            paint.drawText(self.rect().adjusted(x + 28, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, APP_TITLE)

    def _hit_test(self, msg) -> tuple[bool, int]:
        # lParam 是带符号的物理屏幕坐标，副屏可能在原点左侧。
        pos = (ctypes.c_short(msg.lParam).value, ctypes.c_short(msg.lParam >> 16).value)
        x, y = win32gui.ScreenToClient(msg.hWnd, pos)
        scale = self.devicePixelRatioF()
        x, y = x / scale, y / scale
        if not (0 <= y < self.height() and 0 <= x < self.width()):
            return False, 0
        if y < 5 and not self.window().isMaximized():
            if x < 6:
                return True, win.HTTOPLEFT
            if x >= self.width() - 6:
                return True, win.HTTOPRIGHT
            return True, win.HTTOP
        if x < self.minimize.x():
            return True, win.HTSYSMENU if 24 <= x < 48 and 9 <= y < 33 else win.HTCAPTION
        if self.maximize.x() <= x < self.close_button.x():
            return True, win.HTMAXBUTTON
        return True, win.HTCLIENT

    def native_event(self, message) -> tuple[bool, int]:
        if self._system_caption:
            return False, 0
        msg = MSG.from_address(int(message))
        if msg.message == win.WM_NCCALCSIZE and msg.wParam:
            # 先让系统算好三边，最大化时顶边也要避开屏幕外的缩放框。
            rect = RECT.from_address(msg.lParam)
            left, top = rect.left, rect.top
            user32 = ctypes.windll.user32
            hwnd = ctypes.c_void_p(msg.hWnd)
            user32.DefWindowProcW(hwnd, msg.message, msg.wParam, ctypes.c_void_p(msg.lParam))
            rect.top = top + (rect.left - left if user32.IsZoomed(hwnd) else 0)
            return True, 0
        if msg.message == win.WM_NCHITTEST and not self.isHidden():
            return self._hit_test(msg)
        # HTMAXBUTTON 保留 Win11 的贴靠菜单；非客户区按下后捕获到松开，
        # 只在原按钮内松开时触发。其余两个按钮走 Qt 的常规点击。
        if msg.message == win.WM_NCMOUSEMOVE:
            self.maximize._set_hover(msg.wParam == win.HTMAXBUTTON)
        elif msg.message == WM_NCMOUSELEAVE:
            self.maximize._set_hover(False)
        elif msg.message == win.WM_NCLBUTTONDOWN and msg.wParam == win.HTMAXBUTTON:
            self.maximize.setDown(True)
            win32gui.SetCapture(msg.hWnd)
            return True, 0
        elif msg.message == win.WM_LBUTTONUP and self.maximize.isDown():
            x = ctypes.c_short(msg.lParam).value
            y = ctypes.c_short(msg.lParam >> 16).value
            self.maximize.setDown(False)
            if win32gui.GetCapture() == msg.hWnd:
                win32gui.ReleaseCapture()
            if QRectF(self.maximize.geometry()).contains(QPointF(x, y) / self.devicePixelRatioF()):
                self.maximize.click()
            return True, 0
        elif msg.message == win.WM_CAPTURECHANGED:
            self.maximize.setDown(False)
        return False, 0
