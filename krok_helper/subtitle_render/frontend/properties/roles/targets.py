"""Alternate access to small, overlapping or transparent role sample layers."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QGridLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
)

from krok_helper.subtitle_render.frontend.widgets.role_colors import (
    fill_description,
    paint_fill_swatch,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed

from ..text import bind, caption, t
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


def _label(fonts, column, subject, layer):
    axis = SCRIPTS if fonts else PHASES
    parts = [t(axis[column]), t(SUBJECTS[subject])]
    if not fonts:
        parts.append(t(LAYER_NAMES[layer]))
    return " · ".join(parts)


class _Swatch(QAbstractButton):
    fill = None

    def sizeHint(self):
        return QSize(48, 34)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = palette()
        if self.isChecked() or self.hasFocus() or self.underMouse():
            border = pal.accent_primary if self.isChecked() else pal.input_border_focus
            p.setPen(QPen(QColor(border), 2 if self.isChecked() else 1))
            p.setBrush(QColor(pal.accent_subtle_bg))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)
        if self.fill is not None:
            rect = QRectF(self.rect()).adjusted(6, 6, -6, -6)
            paint_fill_swatch(p, rect, self.fill)
            p.setPen(QColor(pal.input_border))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(rect)
            if self.isChecked():
                paint_selection_mark(p, rect)
        p.end()


class _TargetMenu(QFrame):
    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.owner = owner
        self.setObjectName("RoleTargetMenu")
        themed(self, self._style_sheet)
        grid = QGridLayout(self)
        grid.setContentsMargins(10, 9, 10, 9)
        grid.setHorizontalSpacing(5)
        grid.setVerticalSpacing(3)
        self.buttons = {}
        self.labels = {}
        self.layers = ("text",) if owner.fonts else LAYERS
        if not owner.fonts:
            for col, layer in enumerate(self.layers, 1):
                label = caption(QLabel(LAYER_NAMES[layer], self))
                label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                grid.addWidget(label, 0, col)
        for i in range(4):
            column, subject = i // 2, ("main", "ruby")[i % 2]
            if not owner.fonts:
                label = QLabel(self)
                self.labels[column, subject] = label
                grid.addWidget(label, i + 1, 0)
            for j, layer in enumerate(self.layers):
                key = (column, subject, layer)
                button = QPushButton(self) if owner.fonts else _Swatch(self)
                button.setCheckable(True)
                button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                button.clicked.connect(lambda _, target=key: self.choose(target))
                button.installEventFilter(self)
                grid.addWidget(button, i + 1, j + int(not owner.fonts))
                self.buttons[key] = button

    @staticmethod
    def _style_sheet():
        pal = palette()
        return f"""
            QFrame#RoleTargetMenu {{ background: {pal.card_bg}; border: 1px solid {pal.input_border}; }}
            QFrame#RoleTargetMenu QLabel {{ color: {pal.text_primary}; font-size: 9pt; padding: 0 4px; }}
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
        if not owner.fonts:
            host = owner.host
            colors = {
                "main": host._current_karaoke_colors(),
                "ruby": host._current_ruby_karaoke_colors(),
            }
            for (column, subject), label in self.labels.items():
                label.setText(" · ".join((t(PHASES[column]), t(SUBJECTS[subject]))))
        for key, button in self.buttons.items():
            column, subject, layer = key
            label = _label(owner.fonts, *key)
            button.setAccessibleName(label)
            button.setChecked(key == owner.target)
            if owner.fonts:
                button.setText(label)
            else:
                state = getattr(colors[subject], ("after", "before")[column])
                button.fill = getattr(state, layer) or state.shadow
                button.setToolTip(label + " · " + fill_description(button.fill))
                button.update()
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
            arrows = {
                Qt.Key.Key_Up: (-1, 0),
                Qt.Key.Key_Down: (1, 0),
                Qt.Key.Key_Left: (0, -1),
                Qt.Key.Key_Right: (0, 1),
            }
            if key in arrows:
                buttons = list(self.buttons.values())
                width = len(self.layers)
                row, col = divmod(buttons.index(button), width)
                dy, dx = arrows[key]
                buttons[((row + dy) % 4) * width + (col + dx) % width].setFocus()
                return True
        return super().eventFilter(button, event)


class TargetButton(QAbstractButton):
    picked = pyqtSignal(int, str, str)

    def __init__(self, host, section, *, fonts=False):
        super().__init__(section)
        self.host = host
        self.fonts = fonts
        self.menu = None
        self.target = (0, "main", "text")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(72)
        self.clicked.connect(self.open_menu)
        bind(self.setToolTip, "选择字体对象" if fonts else "选择配色对象")
        self.sync(*self.target)

    def sync(self, column, subject, layer):
        self.target = (column, subject, layer)
        label = _label(self.fonts, *self.target)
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
