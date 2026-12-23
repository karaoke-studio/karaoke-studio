"""演出轨：按一句歌词从开唱前到退场的顺序排开全部特效，每个特效一格。"""

from __future__ import annotations

from typing import NamedTuple, Optional

from PyQt6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QAbstractButton, QButtonGroup, QFrame, QSizePolicy, QWidget

from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from ..text import bind, t


class EffectState(NamedTuple):
    """一格要显示的内容。``span`` 只有随触发时机改变长度的画面后期才需要。"""

    on: bool
    value: str
    span: Optional[tuple[float, float]] = None


class _Slot(NamedTuple):
    title: str
    row: int
    rows: int
    span: tuple[float, float]


PHASES = (("开唱前", 1.1), ("入场", .95), ("演唱", 2.2), ("退场", .95))
# 横坐标以阶段为单位：1.0 是入场的开头，2.5 是演唱的正中。
SLOTS: dict[str, _Slot] = {
    "post_filter": _Slot("画面后期", 0, 1, (0, 4)),
    "volume": _Slot("音量柱", 1, 1, (0, 1)),
    "lit": _Slot("指示灯", 2, 1, (0, 1)),
    "entry": _Slot("入场", 1, 2, (1, 2)),
    "sing": _Slot("唱字动画", 1, 1, (2, 2.5)),
    "scanline": _Slot("扫字线", 1, 1, (2.5, 3)),
    "sing_fx": _Slot("唱字粒子", 2, 1, (2, 2.5)),
    "flash": _Slot("唱字闪光", 2, 1, (2.5, 3)),
    "exit": _Slot("退场", 1, 2, (3, 4)),
    "line_band": _Slot("行背景带", 3, 1, (0, 4)),
}

_MARGIN = 10
_GAP = 4
_HEADER = 20
_ROWS = (28, 42, 42, 28)


class EffectTile(QAbstractButton):
    """演出轨上的一格：名称、当前选项和开关状态。"""

    def __init__(self, title: str, parent: QWidget) -> None:
        super().__init__(parent)
        self._title = title
        self._on = False
        self._value = ""
        self._keyboard_focus = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

    def is_on(self) -> bool:
        return self._on

    def value(self) -> str:
        return self._value

    def set_state(self, on: bool, value: str) -> None:
        self._on, self._value = on, value
        fields = {"effect": t(self._title), "value": value or t("关")}
        bind(self.setToolTip, "{effect}：{value}", **fields)
        bind(self.setAccessibleName, "{effect}：{value}", **fields)
        self.update()

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        )
        super().focusInEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = True
        self.update()
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = False
        super().mousePressEvent(event)

    def _font(self, pixels: int, weight=QFont.Weight.Normal) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(pixels)
        font.setWeight(weight)
        return windows_ui_font(font, device=self)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        accent = QColor(p.accent_primary)
        # 先盖住轨道上的阶段分隔线，贯穿整句的格子里才不会有竖线穿过。
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(p.card_bg))
        painter.drawRoundedRect(box, 6, 6)
        fill = QColor(accent)
        if self._on:
            fill.setAlpha(58 if self.isChecked() else 40 if self.underMouse() else 26)
        else:
            fill = QColor(p.text_secondary)
            fill.setAlpha(24 if self.underMouse() or self.isChecked() else 0)
        if self.isChecked():
            pen = QPen(accent, 1.6)
        elif self._on:
            edge = QColor(accent)
            edge.setAlpha(90)
            pen = QPen(edge, 1)
        else:
            pen = QPen(QColor(p.input_border), 1, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(fill)
        painter.drawRoundedRect(box, 6, 6)

        inner = self.rect().adjusted(8, 3, -6, -3)
        two_lines = inner.height() >= 32
        title_font = self._font(12, QFont.Weight.DemiBold)
        value_font = self._font(11)
        painter.setFont(title_font)
        metrics = painter.fontMetrics()
        if two_lines:
            # 占两行高的格子里，名称和选项仍然挨在一起居中。
            block = min(inner.height(), 34)
            top = inner.y() + (inner.height() - block) // 2
            title_box = QRect(inner.x(), top, inner.width(), block // 2)
            value_box = QRect(inner.x(), top + block // 2, inner.width(), block - block // 2)
        else:
            width = min(metrics.horizontalAdvance(t(self._title)) + 24, inner.width())
            title_box = QRect(inner.x(), inner.y(), width, inner.height())
            value_box = QRect(inner.x() + width, inner.y(), inner.width() - width, inner.height())

        dot = QPointF(title_box.x() + 3.5, title_box.center().y() + .5)
        painter.setPen(Qt.PenStyle.NoPen if self._on else QPen(QColor(p.text_hint), 1.2))
        painter.setBrush(accent if self._on else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(dot, 3, 3)

        flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        title_box = title_box.adjusted(12, 0, 0, 0)
        painter.setPen(QColor(p.text_primary if self._on or self.isChecked() else p.text_secondary))
        painter.drawText(title_box, flags, metrics.elidedText(
            t(self._title), Qt.TextElideMode.ElideRight, title_box.width()))
        painter.setFont(value_font)
        painter.setPen(QColor(p.text_secondary if self._on else p.text_hint))
        painter.drawText(value_box, flags, painter.fontMetrics().elidedText(
            self._value or t("关"), Qt.TextElideMode.ElideRight, value_box.width()))

        if self.hasFocus() and self._keyboard_focus:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(p.text_primary), 1))
            painter.drawRoundedRect(box.adjusted(2, 2, -2, -2), 4, 4)
        painter.end()


class EffectTrack(QFrame):
    """点一格只切换正在编辑的特效，不改动工程。"""

    selected = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("EffectTrack")
        bind(self.setAccessibleName, "特效演出轨")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(_HEADER + sum(_ROWS) + _GAP * (len(_ROWS) - 1) + _MARGIN + 6)
        themed(self, lambda: (
            f"QFrame#EffectTrack {{ background: {palette().card_bg}; "
            f"border: 1px solid {palette().card_border}; border-radius: 8px; }}"
        ))
        self._spans = {key: slot.span for key, slot in SLOTS.items()}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.tiles: dict[str, EffectTile] = {}
        for key, slot in SLOTS.items():
            tile = EffectTile(slot.title, self)
            self._group.addButton(tile)
            tile.toggled.connect(lambda checked, name=key: checked and self.selected.emit(name))
            self.tiles[key] = tile

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(260, self.height())

    def set_current(self, key: str) -> None:
        self.tiles[key].setChecked(True)

    def current(self) -> str:
        return next((key for key, tile in self.tiles.items() if tile.isChecked()), "")

    def set_states(self, states: dict[str, EffectState]) -> None:
        moved = False
        for key, state in states.items():
            self.tiles[key].set_state(state.on, state.value)
            span = state.span or SLOTS[key].span
            moved |= span != self._spans[key]
            self._spans[key] = span
        if moved:
            self._place()

    def _x(self, position: float) -> float:
        """把阶段坐标换成像素；阶段内部按比例取。"""
        total = sum(weight for _title, weight in PHASES)
        index = min(int(position), len(PHASES) - 1)
        units = sum(weight for _title, weight in PHASES[:index]) + (position - index) * PHASES[index][1]
        return _MARGIN + (self.width() - 2 * _MARGIN) * units / total

    def _place(self) -> None:
        for key, slot in SLOTS.items():
            start, end = self._spans[key]
            left = round(self._x(start)) + (_GAP // 2 if start else 0)
            right = round(self._x(end)) - (_GAP // 2 if end < len(PHASES) else 0)
            top = _HEADER + 4 + sum(_ROWS[:slot.row]) + _GAP * slot.row
            height = sum(_ROWS[slot.row:slot.row + slot.rows]) + _GAP * (slot.rows - 1)
            self.tiles[key].setGeometry(left, top, max(1, right - left), height)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        p = palette()
        painter = QPainter(self)
        font = QFont(self.font())
        font.setPixelSize(11)
        painter.setFont(windows_ui_font(font, device=self))
        for index, (title, _weight) in enumerate(PHASES):
            left, right = self._x(index), self._x(index + 1)
            if index:
                painter.setPen(QPen(QColor(p.card_border), 1))
                painter.drawLine(QPointF(left, 5), QPointF(left, self.height() - 5))
            painter.setPen(QColor(p.text_secondary))
            box = QRectF(left, 3, right - left, _HEADER)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, painter.fontMetrics().elidedText(
                t(title), Qt.TextElideMode.ElideRight, int(box.width()) - 4))
        painter.end()
