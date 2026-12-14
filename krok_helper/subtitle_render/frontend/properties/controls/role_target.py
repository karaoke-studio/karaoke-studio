"""Emphasize the active style target while retaining normal combo-box behavior."""

from PyQt6.QtCore import QEvent, QRectF, QSize, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget
from qfluentwidgets import FluentIcon as FIF

from krok_helper.subtitle_render.frontend.properties.controls.inputs import WheelFocusedComboBox
from krok_helper.subtitle_render.frontend.properties.controls.page_navigation import PropertyNavigationScrollButton
from krok_helper.subtitle_render.frontend.properties.controls.role_menu import RoleOrderMenu
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.frontend.widgets.role_colors import (
    role_swatch_icon, scheme_swatch_color, swatch_key,
)
from krok_helper.subtitle_render.domain.paint import KaraokeColorState
from krok_helper.subtitle_render.domain.models import Style


class RoleTargetComboBox(WheelFocusedComboBox):
    menuAboutToShow = Signal()
    roleOrderRequested = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._identity_color = None
        self._identity_icon = role_swatch_icon(None)
        self._identity_key = None
        self._global_target = True
        font = self.font()
        font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)

    def set_identity(self, color: QColor | None, *, global_target: bool, state: KaraokeColorState | None = None) -> None:
        """背景按角色标识色着色，小圆点独立预览走字前的文字和描边。"""
        color = QColor(color) if color is not None and color.isValid() else None
        key = (swatch_key(state), global_target)
        if color == self._identity_color and key == self._identity_key:
            return
        self._identity_key = key
        self._identity_color = color
        self._identity_icon = role_swatch_icon(state)
        self._global_target = global_target
        self.update()

    def _createComboMenu(self):
        self.menuAboutToShow.emit()
        # Fluent 的 action 回调捕获建菜单时的下标，排序后按当时的键定位同一角色。
        self._menu_role_keys = [self.itemData(i) for i in range(self.count())]
        return RoleOrderMenu(self)

    def _onItemClicked(self, index):  # noqa: N802
        current = self.findData(self._menu_role_keys[index])
        if current >= 0:
            super()._onItemClicked(current)

    def close_stale_role_menu(self):
        """外部增删角色或切工程时关闭旧列表；本次拖动引起的回显可以原地更新。"""
        menu = self.dropMenu
        if menu is not None and not menu.committing_order:
            self._closeComboMenu()

    def paintEvent(self, event):  # noqa: N802
        p = palette()
        color = self._identity_color or QColor(p.text_hint)
        base = QColor(p.input_bg)
        border = QColor(p.input_border)
        if not self._global_target:
            # Tint the surface instead of using the role color for text: white,
            # dark and translucent role fills must all leave the name legible.
            def blend(background, amount):
                return QColor.fromRgbF(*[
                    a * (1 - amount) + b * amount for a, b in zip(
                        background.getRgbF()[:3], color.getRgbF()[:3],
                    )
                ])
            base = blend(base, .16 if p.is_dark else .09)
            border = blend(border, .65)
        if self.hasFocus():
            border = QColor(p.input_border_focus)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(border, 1.5 if self.hasFocus() else 1))
        painter.setBrush(base)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)
        if self.isHover or self.isPressed:
            painter.fillRect(self.rect().adjusted(6, 4, -6, -4), QColor(128, 128, 128, 10))
        self._identity_icon.paint(painter, 7, (self.height() - 24) // 2, 24, 24)
        painter.setPen(QColor(p.text_primary))
        painter.setFont(self.font())
        text = painter.fontMetrics().elidedText(
            self.currentText(), Qt.TextElideMode.ElideRight, max(0, self.width() - 58),
        )
        painter.drawText(
            self.rect().adjusted(30, 0, -28, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text,
        )
        FIF.ARROW_DOWN.render(
            painter, QRectF(self.width() - 22, self.height() / 2 - 5 + self.arrowAni.y, 10, 10),
            fill=p.text_secondary,
        )


class RoleTargetStrip(QWidget):
    """按菜单顺序分页，浏览标签不改变正在编辑的角色。"""

    roleRequested = Signal(str)

    def __init__(self, combo: RoleTargetComboBox, parent: QWidget):
        super().__init__(parent)
        self.combo = combo
        self.buttons: list[QPushButton] = []
        self._pages = []
        self._page = 0
        self._selected = None
        self.previous = PropertyNavigationScrollButton(-1, self)
        self.next = PropertyNavigationScrollButton(1, self)
        self.counter = QLabel(self)
        for control in (self.previous, self.counter, self.next):
            control.installEventFilter(self)
        self.previous.clicked.connect(lambda: self._browse(-1))
        self.next.clicked.connect(lambda: self._browse(1))
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(self.previous)
        row.addStretch()
        row.addWidget(self.counter)
        row.addWidget(self.next)
        themed(self, self._button_style)

    @staticmethod
    def _button_style() -> str:
        p = palette()
        return f"""
            QPushButton#RoleShortcut {{
                background: transparent; color: {p.text_primary};
                border: 1px solid transparent; border-radius: 5px;
                padding: 0 6px;
            }}
            QPushButton#RoleShortcut:hover {{ background: {p.secondary_button_hover_bg}; }}
            QPushButton#RoleShortcut:checked {{
                background: {p.secondary_button_pressed_bg};
                border-bottom: 2px solid {p.accent_primary};
            }}
            QPushButton#RoleShortcut:focus {{ border-color: {p.input_border_focus}; }}
        """

    def fit(self, available: int, style: Style) -> None:
        metrics = self.fontMetrics()
        spacing = self.layout().spacing()
        items = []
        for index in range(2, self.combo.count()):
            name = self.combo.itemText(index)
            label = metrics.elidedText(name, Qt.TextElideMode.ElideMiddle, 96)
            width = metrics.horizontalAdvance(label) + 46
            items.append((self.combo.itemData(index), name, label, width))
        total = max(0, sum(item[3] + spacing for item in items) - spacing)
        overflow = total > available
        for control in (self.previous, self.counter, self.next):
            control.setVisible(overflow)
        limit = available
        if overflow:
            digits = "8" * len(str(len(items)))
            self.counter.setFixedWidth(self.counter.fontMetrics().horizontalAdvance(f"{digits}/{digits}") + 4)
            limit -= self.previous.width() + self.next.width() + self.counter.width() + spacing * 4
        self._pages = [[]]
        used = 0
        for key, name, label, width in items:
            if width > limit:
                label = metrics.elidedText(name, Qt.TextElideMode.ElideMiddle, max(0, limit - 46))
                width = limit
            if used and used + width > limit:
                self._pages.append([])
                used = 0
            self._pages[-1].append((key, name, label, width))
            used += width + spacing
        self.setFixedSize(max(0, min(total, available)), self.combo.height())
        self._page = min(self._page, len(self._pages) - 1)
        self._show_selected_page()
        self._populate()
        self.sync(style)

    def _show_selected_page(self):
        self._selected = self.combo.currentData()
        for page, items in enumerate(self._pages):
            if any(item[0] == self._selected for item in items):
                self._page = page
                break

    def _browse(self, step):
        target = self._page + step
        if 0 <= target < len(self._pages):
            self._page = target
            self._populate()
            self.sync(self._style)

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() == QEvent.Type.Wheel and len(self._pages) > 1:
            self.wheelEvent(event)
            return event.isAccepted()
        return super().eventFilter(watched, event)

    def wheelEvent(self, event):  # noqa: N802
        delta = event.angleDelta().x() or event.angleDelta().y()
        if len(self._pages) <= 1 or not delta:
            return super().wheelEvent(event)
        self._browse(-1 if delta > 0 else 1)
        event.accept()

    def _populate(self):
        self.previous.setEnabled(self._page > 0)
        self.next.setEnabled(self._page + 1 < len(self._pages))
        self.counter.setText(f"{self._page + 1}/{len(self._pages)}")
        items = self._pages[self._page]
        for count, (key, name, label, width) in enumerate(items):
            if count == len(self.buttons):
                button = QPushButton(self)
                button.setObjectName("RoleShortcut")
                button.installEventFilter(self)
                button.setCheckable(True)
                button.setIconSize(QSize(20, 20))
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(self._select_role)
                self.layout().insertWidget(count + 1, button)
                self.buttons.append(button)
            button = self.buttons[count]
            button.setProperty("roleKey", key)
            button.setText(label.replace("&", "&&"))
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.setFixedSize(width, self.combo.height())
            button.show()
        while len(self.buttons) > len(items):
            button = self.buttons.pop()
            self.layout().removeWidget(button)
            button.hide()
            button.deleteLater()

    def _select_role(self) -> None:
        button = self.sender()
        key = button.property("roleKey")
        if key != self.combo.currentData() and self.combo.findData(key) >= 0:
            self.roleRequested.emit(key)
        else:
            button.setChecked(key == self.combo.currentData())

    def sync(self, style: Style) -> None:
        self._style = style
        if self._selected != self.combo.currentData() and self._pages:
            self._show_selected_page()
            self._populate()
        for button in self.buttons:
            key = button.property("roleKey")
            button.setChecked(key == self.combo.currentData())
            name = key.removeprefix("custom:")
            color = scheme_swatch_color(style, name)
            if button.property("swatch") != color:
                button.setProperty("swatch", color)
                button.setIcon(role_swatch_icon(color))
