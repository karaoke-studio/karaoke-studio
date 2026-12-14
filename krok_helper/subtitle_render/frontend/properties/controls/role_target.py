"""Emphasize the active style target while retaining normal combo-box behavior."""

from PyQt6.QtCore import QEvent, QRectF, QSize, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QWidget
from qfluentwidgets import FluentIcon as FIF

from krok_helper.subtitle_render.frontend.properties.controls.inputs import WheelFocusedComboBox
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
    """在下拉框与管理按钮之间按菜单顺序显示能放下的项目角色。"""

    roleRequested = Signal(str)

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.combo = RoleTargetComboBox(self)
        self.buttons: list[QPushButton] = []
        self.viewport = QWidget(self)
        self.track = QWidget(self.viewport)
        self._selected = None
        self.viewport.installEventFilter(self)
        self.track.installEventFilter(self)
        self.combo.installEventFilter(self)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(self.combo)
        row.addWidget(self.viewport)
        themed(self, self._button_style)

    @staticmethod
    def _button_style() -> str:
        p = palette()
        return f"""
            QPushButton#RoleShortcut {{
                background: transparent; color: {p.text_primary};
                border: 1px solid transparent; border-radius: 9px;
                padding: 0 6px;
            }}
            QPushButton#RoleShortcut:hover {{ background: {p.secondary_button_hover_bg}; }}
            QPushButton#RoleShortcut:checked {{
                background: {p.accent_subtle_bg};
                color: {p.result_accent_text};
                font-weight: 600;
            }}
            QPushButton#RoleShortcut:focus:!checked {{ border-color: {p.input_border_focus}; }}
        """

    def fit(self, available: int, style: Style) -> None:
        spacing = self.layout().spacing()
        room = available - self.combo.width() - spacing
        used = 0
        count = 0
        metrics = self.fontMetrics()
        # Keep the dropdown and actions accessible even in a narrow panel.
        if room >= 76:
            for index in range(2, self.combo.count()):
                name = self.combo.itemText(index)
                label = metrics.elidedText(name, Qt.TextElideMode.ElideMiddle, min(96, room - 46))
                width = metrics.horizontalAdvance(label) + 46
                if count == len(self.buttons):
                    button = QPushButton(self.track)
                    button.setObjectName("RoleShortcut")
                    button.setCheckable(True)
                    button.setIconSize(QSize(20, 20))
                    button.setCursor(Qt.CursorShape.PointingHandCursor)
                    button.clicked.connect(self._select_role)
                    button.installEventFilter(self)
                    self.buttons.append(button)
                button = self.buttons[count]
                button.setProperty("roleKey", self.combo.itemData(index))
                button.setText(label.replace("&", "&&"))
                button.setAccessibleName(name)
                button.setToolTip(name)
                button.setGeometry(used, 0, width, self.combo.height())
                button.show()
                used += width + spacing
                count += 1
        while len(self.buttons) > count:
            button = self.buttons.pop()
            button.hide()
            button.deleteLater()
        total = max(0, used - spacing)
        width = max(0, min(total, room))
        self.track.setFixedSize(total, self.combo.height())
        self.viewport.setFixedSize(width, self.combo.height())
        self.viewport.setVisible(bool(count))
        self.setFixedSize(self.combo.width() + (spacing + width if count else 0), self.combo.height())
        self._scroll_to(-self.track.x())
        self._selected = None
        self.sync(style)

    def _scroll_to(self, offset):
        limit = self.track.width() - self.viewport.width()
        self.track.move(-max(0, min(offset, limit)), 0)

    def _reveal(self, button):
        offset = -self.track.x()
        self._scroll_to(min(button.x(), max(offset, button.x() + button.width() - self.viewport.width())))

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() == QEvent.Type.FocusIn and watched in self.buttons:
            self._reveal(watched)
        if event.type() == QEvent.Type.Wheel and self.track.width() > self.viewport.width():
            pixels = event.pixelDelta()
            angles = event.angleDelta()
            delta = pixels.x() or pixels.y() or round((angles.x() or angles.y()) * 0.8)
            self._scroll_to(-self.track.x() - delta)
            event.accept()
            return True
        return super().eventFilter(watched, event)

    def _select_role(self) -> None:
        button = self.sender()
        key = button.property("roleKey")
        if key != self.combo.currentData() and self.combo.findData(key) >= 0:
            self.roleRequested.emit(key)
        else:
            button.setChecked(key == self.combo.currentData())

    def sync(self, style: Style) -> None:
        selected = self.combo.currentData()
        reveal = selected != self._selected
        self._selected = selected
        for button in self.buttons:
            key = button.property("roleKey")
            button.setChecked(key == selected)
            if reveal and key == selected:
                self._reveal(button)
            name = key.removeprefix("custom:")
            color = scheme_swatch_color(style, name)
            if button.property("swatch") != color:
                button.setProperty("swatch", color)
                button.setIcon(role_swatch_icon(color))
