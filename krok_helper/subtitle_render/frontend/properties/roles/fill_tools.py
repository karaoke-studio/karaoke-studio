"""Compact controls for the role canvas's fill inspector."""

from __future__ import annotations

import math
from dataclasses import replace

from PyQt6.QtCore import QEvent, QPointF, QSize, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QWidget
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets import TransparentToolButton

from krok_helper.subtitle_render.frontend.widgets.theme import palette

from ..text import bind, caption, icon_tip
from .hue_shift import HueShiftRow


def tool(parent, icon, label, callback):
    button = TransparentToolButton(icon, parent)
    icon_tip(button, label)
    button.setFixedSize(30, 30)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(callback)
    return button


def group(*widgets):
    box = QWidget()
    layout = QHBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(5)
    for widget in widgets:
        layout.addWidget(widget)
    return box


class CompactPair(QWidget):
    """Keep the two groups intact, wrapping at their translated minimum widths."""

    def __init__(self, left, right, parent=None):
        super().__init__(parent)
        self.left, self.right = left, right
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(left)
        row.addWidget(right)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._fit()

    def _widths(self):
        return [max(w.minimumWidth(), w.minimumSizeHint().width()) for w in (self.left, self.right)]

    def minimumSizeHint(self):
        return QSize(max(self._widths()), self.layout().minimumSize().height())

    def sizeHint(self):
        return QSize(self.minimumSizeHint().width(), self.layout().sizeHint().height())

    def _fit(self):
        row = self.layout()
        need = sum(self._widths()) + row.spacing()
        stack = self.width() < need
        direction = row.Direction.TopToBottom if stack else row.Direction.LeftToRight
        if getattr(self, "_stacked", None) == stack:
            return
        self._stacked = stack
        if row.direction() != direction:
            row.setDirection(direction)
            self.updateGeometry()
        row.setStretch(0, 0 if stack else 1)
        row.setAlignment(self.right, Qt.AlignmentFlag.AlignLeft if stack else Qt.AlignmentFlag.AlignRight)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def event(self, event):
        if event.type() == QEvent.Type.LayoutRequest and hasattr(self, "right"):
            self._fit()
        return super().event(event)


class FillToolbar(CompactPair):
    def __init__(self, host, parent):
        actions = group()
        super().__init__(host._fill_mode_pill, actions, parent)
        self.actions = actions
        self.groups = {}

    def register(self, key, actions):
        self.groups[key] = actions
        self.actions.layout().addWidget(actions)
        actions.hide()

    def select(self, mode):
        if mode in ("gradient_horizontal", "gradient_vertical", "gradient_radial"):
            mode = "gradient"
        for key, actions in self.groups.items():
            actions.setVisible(key == mode)
        self._fit()


class DirectionDial(QWidget):
    """Direction of the applied fill, independent of the horizontal stop bar."""

    def __init__(self, spin):
        super().__init__()
        self.spin = spin
        self.setFixedSize(32, 32)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocusProxy(spin)
        icon_tip(self, "拖动箭头调整角度，按住 Shift 每次旋转 15°")
        spin.valueChanged.connect(self.update_angle)

    def update_angle(self, _value):
        self.update()

    def paintEvent(self, event):
        colors = palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(16, 16)
        p.setPen(QPen(QColor(colors.input_border), 1.2))
        p.setBrush(QColor(colors.input_bg))
        p.drawEllipse(QPointF(), 14, 14)
        p.rotate(self.spin.value())
        p.setPen(QPen(QColor(colors.text_primary), 1.7, cap=Qt.PenCapStyle.RoundCap))
        p.drawLine(-8, 0, 9, 0)
        p.drawLine(5, -4, 9, 0)
        p.drawLine(5, 4, 9, 0)
        p.end()

    def _turn(self, event):
        delta = event.position() - QPointF(16, 16)
        if delta.manhattanLength() < 3:
            return
        step = 15 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
        degrees = math.degrees(math.atan2(delta.y(), delta.x()))
        self.spin.setValue(round(degrees / step) * step % 360)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._turn(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._turn(event)


def _reverse_gradient(host, stops):
    # A reversal, unlike a free edit, can keep a drawn HSV path editable.
    route = host._current_paint_fill().gradient_path
    if route is not None:
        last = len(route.points) - 1
        route = replace(
            route,
            points=route.points[::-1],
            start_pct=round(100 - route.end_pct, 6),
            end_pct=round(100 - route.start_pct, 6),
            anchors=[(last - i, color) for i, color in reversed(route.anchors)],
            waypoint_ids=route.waypoint_ids[::-1],
        )
    host._update_current_fill(gradient_stops=stops, gradient_path=route)


def compact_stops(host, page, *, split=False):
    prefix = "_split" if split else "_gradient"

    def control(suffix):
        return getattr(host, prefix + suffix)

    editor = control("_editor")
    editor.use_horizontal_strip(split=split)
    editor.colorRequested.connect(host._choose_split_stop_color if split else host._choose_gradient_stop_color)
    if split:
        editor.stopsReversed.connect(host._update_split_stops)
    else:
        editor.stopsReversed.connect(lambda stops: _reverse_gradient(host, stops))
    actions = control("_actions_row")
    reverse = tool(actions, FIF.SYNC, "反转拼色" if split else "反转渐变", editor.reverse_stops)
    actions.layout().insertWidget(0 if split else 1, reverse)
    setattr(host, prefix + "_reverse_btn", reverse)
    hue = HueShiftRow(host, split=split, parent=page)
    setattr(host, prefix + "_hue_row", hue)
    hue_button = hue.make_button(actions)
    setattr(host, prefix + "_hue_btn", hue_button)
    actions.layout().insertWidget(actions.layout().indexOf(reverse) + 1, hue_button)
    host._role_fill_toolbar.register("split_vertical" if split else "gradient", actions)

    color = control("_stop_color_btn")
    position = control("_stop_position_spin")
    icon_tip(color, "分段颜色" if split else "关键点颜色")
    icon_tip(position, "分段位置" if split else "关键点位置")
    position.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    position.setFixedWidth(100)
    color.setMinimumWidth(162)
    fields = group(caption(QLabel("位置")), position, control("_stop_delete_btn"))
    page.layout().addWidget(editor, 0, 0)
    page.layout().addWidget(hue, 1, 0)
    page.layout().addWidget(CompactPair(color, fields), 2, 0)

    angle = control("_angle_spin")
    angle.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    angle.setFixedWidth(74)
    icon_tip(angle, "角度")
    dial = DirectionDial(angle)
    setattr(host, prefix + "_dial", dial)
    directions = group(dial, angle, control("_angle_h_btn"), control("_angle_v_btn"))
    directions.layout().addStretch(1)
    scope = control("_space_combo")
    scope.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    bind(scope.setAccessibleName, "拼色范围" if split else "渐变范围")
    options = CompactPair(directions, group(caption(QLabel("范围")), scope))
    row = host._split_options_row if split else host._gradient_linear_options_row
    row.layout().addWidget(options)
    page.layout().addWidget(row if split else host._gradient_footer, 3, 0)
