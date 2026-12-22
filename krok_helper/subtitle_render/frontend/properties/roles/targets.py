"""Role color labels, swatch marks and font selection."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed

from ..text import bind, t
from .sample import LAYERS

LAYER_NAMES = dict(zip(LAYERS, ("文字", "描边", "描边2", "阴影", "发光")))
SUBJECTS = {"main": "主文字", "ruby": "注音"}
PHASES = ("走字后", "走字前")
SCRIPTS = ("日文", "英数")


def paint_selection_mark(p, bar):
    """Keep selection legible on any paint, including a transparent swatch."""
    p.save()
    p.translate(bar.right() - 3, bar.top() + 3)
    p.setBrush(QColor("#17191E"))
    p.setPen(QPen(QColor("white"), 1.2))
    p.drawEllipse(QPointF(), 7, 7)
    p.setPen(QPen(QColor("white"), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(-3, 0), QPointF(-1, 2))
    p.drawLine(QPointF(-1, 2), QPointF(3, -2.5))
    p.restore()


def color_label(phase, subject, layer):
    return " · ".join((t(PHASES[int(phase == "before")]), t(SUBJECTS[subject]), t(LAYER_NAMES[layer])))


def _font_label(column, subject):
    return " · ".join((t(SCRIPTS[column]), t(SUBJECTS[subject])))


class _TargetMenu(QFrame):
    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.owner = owner
        self.setObjectName("RoleTargetMenu")
        themed(self, self._style_sheet)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 9, 10, 9)
        layout.setSpacing(3)
        self.buttons = {}
        for column in range(len(SCRIPTS)):
            for subject in SUBJECTS:
                key = (column, subject)
                button = QPushButton(self)
                button.setCheckable(True)
                button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                button.clicked.connect(lambda _, target=key: self.choose(target))
                button.installEventFilter(self)
                layout.addWidget(button)
                self.buttons[key] = button

    @staticmethod
    def _style_sheet():
        pal = palette()
        return f"""
            QFrame#RoleTargetMenu {{ background: {pal.card_bg}; border: 1px solid {pal.input_border}; }}
            QFrame#RoleTargetMenu QPushButton {{
                color: {pal.text_primary}; border: 1px solid transparent; border-radius: 6px;
                background: transparent; padding: 6px 14px; text-align: left;
            }}
            QFrame#RoleTargetMenu QPushButton:hover, QFrame#RoleTargetMenu QPushButton:focus {{
                background: {pal.input_hover_bg}; border-color: {pal.input_border_focus};
            }}
            QFrame#RoleTargetMenu QPushButton:checked {{
                background: {pal.accent_subtle_bg}; color: {pal.result_accent_text};
                border-color: {pal.accent_primary};
            }}
        """

    def choose(self, key):
        self.hide()
        self.owner.setFocus()
        self.owner.picked.emit(*key)

    def refresh(self):
        owner = self.owner
        for key, button in self.buttons.items():
            label = _font_label(*key)
            button.setAccessibleName(label)
            button.setChecked(key == owner.target)
            button.setText(label)
        self.adjustSize()
        pos = owner.mapToGlobal(QPoint(0, owner.height() + 4))
        area = owner.screen().availableGeometry()
        if pos.y() + self.height() > area.bottom():
            pos.setY(owner.mapToGlobal(QPoint()).y() - self.height() - 4)
        self.move(
            max(area.left(), min(pos.x(), area.right() - self.width() + 1)), max(area.top(), pos.y())
        )

    def eventFilter(self, button, event):
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self.hide()
                self.owner.setFocus()
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                button.click()
                return True
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                buttons = list(self.buttons.values())
                step = -1 if key == Qt.Key.Key_Up else 1
                buttons[(buttons.index(button) + step) % len(buttons)].setFocus()
                return True
        return super().eventFilter(button, event)


class FontTargetButton(QAbstractButton):
    picked = pyqtSignal(int, str)

    def __init__(self, section):
        super().__init__(section)
        self.menu = None
        self.target = (0, "main")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(72)
        self.clicked.connect(self.open_menu)
        bind(self.setToolTip, "选择字体对象")
        self.sync(*self.target)

    def sync(self, column, subject):
        self.target = (column, subject)
        label = _font_label(*self.target)
        self.setText(label)
        self.setAccessibleName(label)
        if self.menu and self.menu.isVisible():
            self.menu.refresh()

    def open_menu(self):
        if self.menu is None:
            self.menu = _TargetMenu(self)
        self.menu.refresh()
        self.menu.show()
        self.menu.buttons[self.target].setFocus()

    def hideEvent(self, event):
        # A Qt.Popup is a separate window and otherwise survives a page change.
        if self.menu is not None:
            self.menu.hide()
        super().hideEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Down):
            self.open_menu()
        else:
            super().keyPressEvent(event)

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 40, 28)

    def paintEvent(self, event):
        pal = palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QColor(pal.accent_primary if self.hasFocus() else pal.secondary_button_border))
        p.setBrush(
            QColor(pal.secondary_button_hover_bg if self.underMouse() else pal.secondary_button_bg)
        )
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
        p.setPen(QColor(pal.text_primary))
        text = self.fontMetrics().elidedText(
            self.text(), Qt.TextElideMode.ElideMiddle, self.width() - 37
        )
        p.drawText(self.rect().adjusted(10, 0, -23, 0), Qt.AlignmentFlag.AlignVCenter, text)
        p.setPen(QPen(QColor(pal.text_secondary), 1.3))
        x, y = self.width() - 15, self.height() // 2
        p.drawLine(x - 4, y - 2, x, y + 2)
        p.drawLine(x, y + 2, x + 4, y - 2)
        p.end()
