"""分段切换控件（药丸滑块 + 图标 + 滑移动画）—— 工作台公共组件。

原先只服务于字幕视频生成模块的「预览 / 导出」主工作区切换，现提升为公共组件，
供其他模块的同级 Tab 复用（如第 2 步「波形对齐 / 音频分离」）。设计目标：

* 总高固定 32px，不改变宿主命令栏的纵向布局；
* 选中项用品牌主色药丸和与之对比的文字、图标，一眼可辨当前分区，
  并与二级分类导航（小号 ``SegmentedWidget``）拉开层级；
* 切换时药丸带滑移动画（``QVariantAnimation`` 对矩形插值）；
* 配色全部在 ``paintEvent`` 里实时读 :func:`palette`，跟随主题切换。

对外 API 与 ``SegmentedWidget`` 对齐：``addItem`` / ``setCurrentItem`` /
``currentRouteKey`` / ``currentItemChanged``，宿主可无感替换。

.. note::
   ``krok_helper.theme_workbench`` 在 module-import 期实例化 SUG theme 单例，
   要求已有存活的 ``QApplication``；而本模块会被测试和各模块在窗口构造前 import，
   因此调色板一律走 :func:`palette` 的运行时惰性取用 + 浅色兜底。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from PyQt6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QAbstractButton, QButtonGroup, QHBoxLayout, QWidget

from qfluentwidgets import FluentIconBase
from krok_helper.localization import tr
from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.ui_motion import HoverMotion, can_animate

_WIDGET_HEIGHT = 32
_TRACK_MARGIN = 3
_ITEM_SPACING = 2
_ITEM_MIN_WIDTH = 96
_ITEM_H_PADDING = 18
_ICON_SIZE = 15
_ICON_TEXT_GAP = 6
_ANIM_DURATION_MS = 180


@dataclass(frozen=True)
class _FallbackPalette:
    """QApplication 尚未就绪时的浅色兜底（只含本控件用到的 token）。"""

    is_dark: bool = False
    text_primary: str = "#1f2937"
    text_secondary: str = "#667085"
    text_hint: str = "#64748B"
    text_disabled: str = "#94A3B8"
    card_bg: str = "#FFFFFF"
    card_border: str = "#E5EAF2"
    input_border: str = "#D9DEE8"
    accent_primary: str = "#FF5A6F"
    on_accent: str = "#FFFFFF"
    progress_bg: str = "#ECEFF5"


def palette():
    """取当前工作台调色板；早期 import 阶段回退到浅色兜底。"""
    try:
        from krok_helper import theme_workbench

        return theme_workbench.palette()
    except (ImportError, RuntimeError):
        return _FallbackPalette()


class _WorkspaceSwitchItem(HoverMotion, QAbstractButton):
    """单个切换项：透明底，自绘图标 + 文字（选中项使用主题色上的前景色）。"""

    def __init__(
        self,
        text: str,
        icon: Optional[FluentIconBase],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setText(text)
        self._icon = icon
        self._icons: dict[bool, tuple[QColor, QIcon]] = {}
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def sizeHint(self) -> QSize:
        width = _ITEM_H_PADDING * 2 + self.fontMetrics().horizontalAdvance(self.text())
        if self._icon is not None:
            width += _ICON_SIZE + _ICON_TEXT_GAP
        return QSize(max(_ITEM_MIN_WIDTH, width), _WIDGET_HEIGHT - _TRACK_MARGIN * 2)

    def paintEvent(self, _event) -> None:
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        checked = self.isChecked()
        owner = self.parentWidget()
        moving = owner._animation.state() == QAbstractAnimation.State.Running
        if not moving and not checked and self.hover_progress():
            hover = QColor(255, 255, 255, round((24 if p.is_dark else 160) * self.hover_progress()))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(hover)
            radius = self.height() / 2.0
            painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        if self.hasFocus():  # Only where the host lets Tab reach the items.
            painter.setPen(QPen(QColor(p.on_accent if checked else p.text_primary), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(
                QRectF(self.rect()).adjusted(2, 2, -2, -2), self.height() / 2 - 2, self.height() / 2 - 2
            )

        normal = p.text_primary if self.underMouse() else p.text_secondary
        if not self.isEnabled():
            normal = p.text_disabled
        if not moving:
            self._draw_content(painter, QColor(p.on_accent if checked else normal), checked)
            return
        # Keep the text legible on both sides of the moving selection edge.
        thumb = owner._current_thumb_rect().translated(-self.x(), -self.y())
        area = QPainterPath()
        area.addRect(QRectF(self.rect()))
        selected = QPainterPath()
        selected.addRoundedRect(thumb, thumb.height() / 2, thumb.height() / 2)
        painter.setClipPath(area.subtracted(selected))
        self._draw_content(painter, QColor(normal), False)
        if thumb.intersects(QRectF(self.rect())):
            painter.setClipPath(selected)
            self._draw_content(painter, QColor(p.on_accent), True)

    def _draw_content(self, painter: QPainter, foreground: QColor, highlighted: bool) -> None:
        font = self.font()
        if self.isChecked():
            font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(windows_ui_font(font, device=self))
        text_width = painter.fontMetrics().horizontalAdvance(self.text())
        content_width = text_width
        if self._icon is not None:
            content_width += _ICON_SIZE + _ICON_TEXT_GAP
        x = (self.width() - content_width) / 2.0

        if self._icon is not None:
            icon_rect = QRectF(
                x, (self.height() - _ICON_SIZE) / 2.0, _ICON_SIZE, _ICON_SIZE
            )
            # 滑块动画会持续重绘，前景色变化时才重新着色 SVG。
            cached = self._icons.get(highlighted)
            if cached is None or cached[0] != foreground:
                cached = self._icons[highlighted] = (foreground, self._icon.icon(color=foreground))
            cached[1].paint(
                painter,
                icon_rect.toRect(),
                Qt.AlignmentFlag.AlignCenter,
                QIcon.Mode.Normal,
                QIcon.State.On,
            )
            x += _ICON_SIZE + _ICON_TEXT_GAP

        painter.setPen(foreground)
        painter.drawText(
            QRectF(x, 0, text_width + 2, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self.text(),
        )


class WorkspaceSwitcher(QWidget):
    """分段切换控件：浅灰轨道 + 主色药丸滑块（带滑移动画）。"""

    currentItemChanged = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(_WIDGET_HEIGHT)
        self._default_name = tr("Workflow", "工作区切换")
        self.setAccessibleName(self._default_name)

        self._items: dict[str, _WorkspaceSwitchItem] = {}
        self._current_key: Optional[str] = None
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        self._thumb_from = QRectF()
        self._thumb_to = QRectF()
        self._thumb_progress = 1.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(_ANIM_DURATION_MS)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._on_animation_value)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(
            _TRACK_MARGIN, _TRACK_MARGIN, _TRACK_MARGIN, _TRACK_MARGIN
        )
        layout.setSpacing(_ITEM_SPACING)

    # ------------------------------------------------------------------
    # SegmentedWidget 兼容 API
    # ------------------------------------------------------------------
    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange and not self.isEnabled():
            self._finish_slide()
        if event.type() == QEvent.Type.LanguageChange and self.accessibleName() == self._default_name:
            self._default_name = tr("Workflow", "工作区切换")
            self.setAccessibleName(self._default_name)

    def addItem(
        self,
        routeKey: str,
        text: str,
        onClick: Optional[Callable[[bool], None]] = None,
        icon: Optional[FluentIconBase] = None,
    ) -> _WorkspaceSwitchItem:
        if routeKey in self._items:
            return self._items[routeKey]
        item = _WorkspaceSwitchItem(text, icon, self)
        if onClick is not None:
            item.clicked.connect(onClick)
        item.clicked.connect(lambda _checked=False, k=routeKey: self.setCurrentItem(k))
        self.layout().addWidget(item)
        self._group.addButton(item)
        self._items[routeKey] = item
        if self._current_key is None:
            self._apply_current(routeKey, animate=False)
        return item

    def setCurrentItem(self, routeKey: Optional[str]) -> None:
        if routeKey is None or routeKey not in self._items:
            return
        if routeKey == self._current_key:
            return
        self._apply_current(routeKey, animate=can_animate(self))

    def currentRouteKey(self) -> Optional[str]:
        return self._current_key

    # ------------------------------------------------------------------
    # 内部状态 / 动画
    # ------------------------------------------------------------------
    def _apply_current(self, routeKey: str, *, animate: bool) -> None:
        previous_key = self._current_key
        self._current_key = routeKey
        item = self._items[routeKey]
        item.setChecked(True)

        target = QRectF(item.geometry())
        if animate and previous_key is not None:
            self._thumb_from = self._current_thumb_rect()
            self._thumb_to = target
            self._animation.stop()
            # The first start need not emit valueChanged(0) for an initial value of 0.
            self._thumb_progress = 0.0
            self._animation.start()
        else:
            self._animation.stop()
            self._thumb_to = target
            self._thumb_progress = 1.0

        for child in self._items.values():
            child.update()
        self.update()
        self.currentItemChanged.emit(routeKey)

    def _current_thumb_rect(self) -> QRectF:
        if self._thumb_progress >= 1.0 or not self._thumb_from.isValid():
            return QRectF(self._thumb_to)
        t = self._thumb_progress
        a, b = self._thumb_from, self._thumb_to
        return QRectF(
            a.x() + (b.x() - a.x()) * t,
            a.y() + (b.y() - a.y()) * t,
            a.width() + (b.width() - a.width()) * t,
            a.height() + (b.height() - a.height()) * t,
        )

    def _on_animation_value(self, value) -> None:
        self._thumb_progress = float(value)
        self.update()

    def _snap_thumb_to_current(self) -> None:
        """布局尺寸变化后把药丸对齐到当前项（不做动画）。"""
        if self._animation.state() == QAbstractAnimation.State.Running:
            return
        if self._current_key is None:
            return
        target = QRectF(self._items[self._current_key].geometry())
        if target == self._thumb_to and self._thumb_progress >= 1.0:
            return
        self._thumb_to = target
        self._thumb_progress = 1.0
        self.update()

    def _finish_slide(self) -> None:
        self._animation.stop()
        self._snap_thumb_to_current()

    def hideEvent(self, event) -> None:
        self._finish_slide()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._finish_slide()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._snap_thumb_to_current()

    def paintEvent(self, _event) -> None:
        self._snap_thumb_to_current()
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 轨道底：浅灰药丸 + 1px 描边
        track = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        track_radius = self.height() / 2.0
        recess = QLinearGradient(track.topLeft(), track.bottomLeft())
        recess.setColorAt(0, QColor(p.progress_bg).darker(109 if p.is_dark else 103))
        recess.setColorAt(0.5, QColor(p.progress_bg))
        painter.setPen(QColor(p.input_border))
        painter.setBrush(recess)
        painter.drawRoundedRect(track, track_radius, track_radius)

        # 只给滑块上沿加高光，文字下方保留原主题色。
        thumb = self._current_thumb_rect()
        if thumb.isValid() and thumb.width() > 0 and thumb.height() > 0:
            thumb_radius = thumb.height() / 2.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 26))
            painter.drawRoundedRect(
                thumb.adjusted(0.0, 1.0, 0.0, 1.5), thumb_radius, thumb_radius
            )
            if self.isEnabled():
                accent = QColor(p.accent_primary)
                surface = QLinearGradient(thumb.topLeft(), thumb.bottomLeft())
                surface.setColorAt(0, accent.lighter(115))
                surface.setColorAt(0.32, accent)
                painter.setBrush(surface)
            else:
                painter.setBrush(QColor(p.text_disabled))
            painter.drawRoundedRect(thumb, thumb_radius, thumb_radius)
