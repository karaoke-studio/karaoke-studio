"""舞台左下角的选择：全部歌词时选样句用哪个角色的样式，选中的行时选看哪一行。"""

from __future__ import annotations

from typing import Any, Optional, Sequence

from PyQt6.QtCore import QPoint, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QPainter
from PyQt6.QtWidgets import QHBoxLayout, QToolButton, QWidget
from qfluentwidgets import Action, CheckableMenu, FluentIcon, MenuIndicatorType, Theme

from ..text import bind, caption, icon_tip, t

_MAX_TEXT_WIDTH = 150
_MAX_MENU_TEXT = 26
_MAX_MENU_ITEMS = 12


class _MenuButton(QToolButton):
    """右边画一个向下的箭头；样式表给它留出位置。"""

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        FluentIcon.CARE_DOWN_SOLID.icon(Theme.DARK).paint(
            painter, QRect(self.width() - 16, (self.height() - 8) // 2, 8, 8))


class StagePicker(QWidget):
    """只报告选了哪一项；有哪些项由特效页给出。"""

    picked = pyqtSignal(object)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._choices: tuple[tuple[Any, str], ...] = ()
        self._current: Any = None
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self.previous = self._step(FluentIcon.CARE_LEFT_SOLID, "上一行", -1)
        self.button = caption(_MenuButton(self))
        self.button.setObjectName("StagePickerButton")
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.clicked.connect(self._show_menu)
        self.next = self._step(FluentIcon.CARE_RIGHT_SOLID, "下一行", 1)
        for button in (self.previous, self.button, self.next):
            row.addWidget(button, 0, Qt.AlignmentFlag.AlignBottom)
        self.hide()

    def _step(self, icon: FluentIcon, tip: str, step: int) -> QToolButton:
        button = caption(QToolButton(self))
        button.setIcon(icon.icon(Theme.DARK))
        button.setIconSize(QSize(8, 14))
        icon_tip(button, tip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda: self._move(step))
        return button

    def show_styles(self, roles: Sequence[str], current: str) -> None:
        """``roles`` 是角色名，空字符串表示全局默认的样式。"""
        self._choices = (("", t("全局默认")), *((role, role) for role in roles))
        self._current = current
        self._set_text(t("样式：{name}", name=dict(self._choices)[current]), "预览使用这个角色的样式")
        self._show(steps=False)

    def show_lines(self, lines: Sequence[tuple[int, str]], current: int) -> None:
        """``lines`` 是行号和歌词；只有一行时没有可选的，不显示。"""
        if len(lines) < 2:
            self.hide()
            return
        self._choices = tuple(
            (row, t("第 {row} 行：{text}", row=row + 1, text=_shortened(text))) for row, text in lines)
        self._current = current
        self._set_text(t("第 {row} 行 · {index}/{count}", row=current + 1,
                         index=self._index() + 1, count=len(lines)), "选择预览哪一行")
        self._show(steps=True)

    def _show(self, *, steps: bool) -> None:
        self.previous.setVisible(steps)
        self.next.setVisible(steps)
        self.show()

    def _set_text(self, text: str, tip: str) -> None:
        shown = self.button.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, _MAX_TEXT_WIDTH)
        self.button.setText(shown.replace("&", "&&"))
        self.button.setAccessibleName(text)
        bind(self.button.setToolTip, tip)

    def _index(self) -> int:
        return next((index for index, (key, _label) in enumerate(self._choices) if key == self._current), 0)

    def _move(self, step: int) -> None:
        """到头以后从另一头接上。"""
        self.picked.emit(self._choices[(self._index() + step) % len(self._choices)][0])

    def menu(self) -> CheckableMenu:
        menu = CheckableMenu(parent=self, indicatorType=MenuIndicatorType.RADIO)
        menu.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)  # 点画面关掉菜单时，不会同时播放或暂停
        for key, label in self._choices:
            action = Action(label, menu)
            action.setCheckable(True)
            action.setChecked(key == self._current)
            action.triggered.connect(lambda _checked=False, value=key: self.picked.emit(value))
            menu.addAction(action)
        menu.setMaxVisibleItems(_MAX_MENU_ITEMS)
        menu.view.scrollToItem(menu.view.item(self._index()), menu.view.ScrollHint.PositionAtCenter)
        return menu

    def _show_menu(self) -> None:
        menu = self.menu()
        menu.closedSignal.connect(menu.deleteLater)
        menu.exec(self.button.mapToGlobal(QPoint(0, self.button.height())))


def _shortened(text: str) -> str:
    return text if len(text) <= _MAX_MENU_TEXT else text[:_MAX_MENU_TEXT - 1] + "…"


__all__ = ["StagePicker"]
