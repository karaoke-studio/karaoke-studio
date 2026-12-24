"""演出轨：按一句歌词从入场到退场的顺序排开全部特效，每个特效一格。"""

from __future__ import annotations

from typing import NamedTuple, Optional

from PyQt6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import QAbstractButton, QButtonGroup, QFrame, QSizePolicy, QWidget

from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from ..text import bind, t


class EffectState(NamedTuple):
    """一格要显示的内容。``span`` 只有随触发时机改变长度的画面后期才需要。

    ``own`` 只在编辑选中的行时给出：这几行是否单独设置了这个特效。
    """

    on: bool
    value: str
    span: Optional[tuple[float, float]] = None
    own: Optional[bool] = None


class _Slot(NamedTuple):
    title: str
    row: int
    rows: int
    span: tuple[float, float]


# 歌词先入场，再等音量柱和指示灯倒数到开唱，顺序与成片一致。
PHASES = (("入场", .95), ("开唱前", 1.1), ("演唱", 2.2), ("退场", .95))
# 横坐标以阶段为单位：1.0 是入场结束，2.5 是演唱的正中。
SLOTS: dict[str, _Slot] = {
    "post_filter": _Slot("画面后期", 0, 1, (0, 4)),
    "entry": _Slot("入场", 1, 2, (0, 1)),
    "volume": _Slot("音量柱", 1, 1, (1, 2)),
    "lit": _Slot("指示灯", 2, 1, (1, 2)),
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
        self._own: Optional[bool] = None
        self._keyboard_focus = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

    def is_on(self) -> bool:
        return self._on

    def value(self) -> str:
        return self._value

    def is_own(self) -> bool:
        return bool(self._own)

    def set_state(self, on: bool, value: str, own: Optional[bool] = None) -> None:
        self._on, self._value, self._own = on, value, own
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
        # 改全局时突出打开的特效，改选中的行时突出这几行单独设置过的特效。
        marked = self._on if self._own is None else self._own
        if not self.isEnabled():
            painter.setOpacity(.45)
        # 先盖住轨道上的阶段分隔线，贯穿整句的格子里才不会有竖线穿过。
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(p.card_bg))
        painter.drawRoundedRect(box, 6, 6)
        fill = QColor(accent)
        if marked:
            fill.setAlpha(58 if self.isChecked() else 40 if self.underMouse() else 26)
        else:
            fill = QColor(p.text_secondary)
            fill.setAlpha(24 if self.underMouse() or self.isChecked() else 0)
        if self.isChecked():
            pen = QPen(accent, 1.6)
        elif marked:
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
        painter.setPen(QColor(p.text_primary if marked or self.isChecked() else p.text_secondary))
        painter.drawText(title_box, flags, metrics.elidedText(
            t(self._title), Qt.TextElideMode.ElideRight, title_box.width()))
        painter.setFont(value_font)
        painter.setPen(QColor(p.text_secondary if marked else p.text_hint))
        painter.drawText(value_box, flags, painter.fontMetrics().elidedText(
            self._value or t("关"), Qt.TextElideMode.ElideRight, value_box.width()))

        if self.hasFocus() and self._keyboard_focus:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(p.text_primary), 1))
            painter.drawRoundedRect(box.adjusted(2, 2, -2, -2), 4, 4)
        painter.end()


class _Playhead(QWidget):
    """舞台播放到的位置：一条细线盖在所有格子上面，不挡点击。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(palette().text_primary)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        middle = self.width() / 2
        painter.drawPolygon(QPolygonF([QPointF(middle - 4, 0), QPointF(middle + 4, 0), QPointF(middle, 6)]))
        color.setAlpha(150)
        painter.fillRect(QRectF(middle - .5, 4, 1, self.height() - 4), color)


class EffectTrack(QFrame):
    """点一格只切换正在编辑的特效，不改动工程；拖动上方的阶段名称条可以移动播放位置。"""

    selected = pyqtSignal(str)
    seeked = pyqtSignal(float)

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
        self._position: Optional[float] = None
        self._playhead = _Playhead(self)

    def set_position(self, position: float) -> None:
        """播放位置，坐标与阶段相同。"""
        self._position = position
        self._place_playhead()

    def _place_playhead(self) -> None:
        if self._position is None:
            return
        x = round(self._x(self._position))
        self._playhead.setGeometry(x - 4, 1, 9, self.height() - 7)
        if self._playhead.isHidden():
            self._playhead.show()
            self._playhead.raise_()

    def _seek_to(self, event) -> bool:
        if self._position is None or not event.buttons() & Qt.MouseButton.LeftButton:
            return False
        x = min(max(event.position().x(), _MARGIN), self.width() - _MARGIN)
        index = next((i for i in range(len(PHASES)) if x <= self._x(i + 1)), len(PHASES) - 1)
        left, right = self._x(index), self._x(index + 1)
        self.seeked.emit(index + (x - left) / max(right - left, 1))
        return True

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.position().y() > _HEADER + 4 or not self._seek_to(event):
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self._seek_to(event):
            super().mouseMoveEvent(event)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(260, self.height())

    def set_current(self, key: str) -> None:
        self.tiles[key].setChecked(True)

    def current(self) -> str:
        return next((key for key, tile in self.tiles.items() if tile.isChecked()), "")

    def set_states(self, states: dict[str, EffectState]) -> None:
        moved = False
        for key, state in states.items():
            self.tiles[key].set_state(state.on, state.value, state.own)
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
        self._place_playhead()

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
