"""字幕属性下拉菜单共用的分类按钮栏和分组标题。"""
from __future__ import annotations

from typing import Any, Optional, Sequence

from PyQt6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QHBoxLayout, QListWidget, QSizePolicy, QToolButton, QWidget

from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.subtitle_render.frontend.widgets.theme import palette


from ..text import bind, t


class MenuGroupHeader(QWidget):
    """带项目数量的弹出菜单分组标题。"""

    def __init__(self, title: str, count: int, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._title = t("{name} ({count})", name=t(title), count=count)
        bind(self.setAccessibleName, title)
        self.setFixedHeight(24)
        self.resize(240, self.height())

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = self.font()
        font.setPointSizeF(7.8)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(windows_ui_font(font))

        # 标题沿用动画菜单的小圆点、分组数量和随主题变化的横线。
        left = 12.0
        cy = self.height() / 2.0 + 1.0
        dot = QColor(p.accent_primary)
        dot.setAlpha(185)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot)
        painter.drawEllipse(QPointF(left + 2.5, cy), 2.3, 2.3)

        text_x = left + 9.0
        painter.setPen(QColor(p.text_hint))
        painter.drawText(
            QRectF(text_x, 0.0, self.width() - text_x - 10.0, float(self.height())),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._title.render(),
        )
        line_x = text_x + painter.fontMetrics().horizontalAdvance(self._title.render()) + 8.0
        if line_x < self.width() - 10.0:
            painter.setPen(QPen(QColor(p.card_border), 1.0))
            painter.drawLine(QPointF(line_x, cy), QPointF(self.width() - 10.0, cy))
        painter.end()


class _CategoryTabButton(QToolButton):
    """随应用主题绘制分类按钮，保留出入场动画的圆角和选中态。"""

    def __init__(self, key: str, label: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._key = key
        bind(self.setText, label)
        bind(self.setToolTip, label)
        bind(self.setAccessibleName, label)
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(25)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    @property
    def category_key(self) -> str:
        return self._key

    def enterEvent(self, event: Any) -> None:  # noqa: N802
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(event)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(44, 24)

    def label_font(self, checked: bool) -> QFont:
        font = self.font()
        font.setPointSizeF(8.2)
        if checked:
            font.setWeight(QFont.Weight.DemiBold)
        return windows_ui_font(font, device=self)

    def label_width(self) -> int:
        """选中态加粗时整段文字仍能完整显示所需的按钮宽度。"""
        return QFontMetrics(self.label_font(True)).horizontalAdvance(self.text()) + self.TEXT_PADDING

    TEXT_PADDING = 12

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        p = palette()
        dark = bool(getattr(p, "is_dark", False))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        if self.isChecked():
            bg = QColor(p.accent_primary)
            border = QColor(p.accent_primary)
            fg = QColor(p.on_accent)
        elif self.underMouse():
            bg = QColor(p.secondary_button_hover_bg)
            border = QColor(p.secondary_button_hover_border)
            fg = QColor(p.text_primary)
        else:
            bg = QColor(p.progress_bg if not dark else p.secondary_button_bg)
            border = QColor(p.card_border)
            fg = QColor(p.text_secondary)

        painter.setPen(QPen(border, 1.0))
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 6.0, 6.0)

        painter.setFont(self.label_font(self.isChecked()))
        painter.setPen(fg)
        text = painter.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width() - 6)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.end()


class MenuCategoryTabs(QWidget):
    """固定在菜单列表上方，滚动列表时仍可切换分类。"""

    categoryChanged = Signal(str)
    MIN_MENU_WIDTH = 276

    def __init__(
        self,
        tabs: Sequence[tuple[str, str, str]],
        view: QListWidget,
        *,
        top: int = 6,
    ) -> None:
        super().__init__(view)
        self._top = top
        self._buttons: dict[str, _CategoryTabButton] = {}
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 5)
        layout.setSpacing(5)

        for key, label, title in (("all", "全部", "全部"), *tabs):
            btn = _CategoryTabButton(key, label, self)
            bind(btn.setAccessibleName, title)
            bind(btn.setToolTip, title)
            btn.clicked.connect(lambda _checked=False, k=key: self.categoryChanged.emit(k))
            layout.addWidget(btn, 1)
            self._buttons[key] = btn

        self._buttons["all"].setChecked(True)
        self.setFixedHeight(31)
        # 在滚动视口上方预留空间，按钮本身属于列表外框。
        view.setViewportMargins(0, self._top + self.height() + 6, 0, 6)
        view.installEventFilter(self)
        self._fit_to_view(view)
        self.show()

    def _fit_to_view(self, view: QWidget) -> None:
        """保持左右边距，使各分类按钮均分菜单的可用宽度。"""
        self.setGeometry(10, self._top, max(120, view.width() - 20), self.height())
        self.raise_()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Resize and watched is self.parentWidget():
            self._fit_to_view(watched)
        return super().eventFilter(watched, event)

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        # 表头分隔线始终绘制在按钮下沿。
        p = palette()
        painter = QPainter(self)
        painter.setPen(QPen(QColor(p.card_border), 1.0))
        y = float(self.height()) - 0.5
        painter.drawLine(QPointF(0.0, y), QPointF(float(self.width()), y))
        painter.end()

    def minimum_menu_width(self) -> int:
        """按钮均分宽度，按最长的分类名留足空间，日文等较长的译名不会被省略。"""
        layout = self.layout()
        count = len(self._buttons)
        widest = max(btn.label_width() for btn in self._buttons.values())
        needed = count * widest + (count - 1) * layout.spacing() + 20
        return max(self.MIN_MENU_WIDTH, needed)

    def set_category(self, key: str) -> None:
        btn = self._buttons.get(key)
        if btn is not None:
            btn.setChecked(True)

    def buttons(self) -> dict[str, _CategoryTabButton]:
        return dict(self._buttons)
