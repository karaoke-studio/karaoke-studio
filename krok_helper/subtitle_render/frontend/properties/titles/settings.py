"""The settings of one title in four groups. They only report what the user chose."""
from __future__ import annotations

from PyQt6.QtCore import QRectF, QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import FlowLayout, FluentIcon as FIF, TransparentToolButton

from ....domain.effect_catalog import ENTRY_ANIMATION_OPTIONS, EXIT_ANIMATION_OPTIONS
from ....domain.models import TITLE_GLOBAL_SCHEME, TITLE_SCALE_RANGE
from ....domain.timing import WIND_DIRECTION_LABELS, visual_direction_field
from ...widgets.theme import palette, themed
from ..controls.effect_fields import EffectField
from ..controls.effect_variants import make_variant_field
from ..controls.grouped_animation_combo import (
    ENTRY_ANIMATION_GROUPS, EXIT_ANIMATION_GROUPS, GroupedAnimationComboBox,
)
from ..controls.inputs import GrowingPlainTextEdit, NoWheelSpinBox, TimecodeEdit, WheelFocusedComboBox
from ..controls.layout import ResponsiveFieldGrid, compact_property_control, property_field
from ..controls.widgets import Disclosure, style_pills, subgroup_label
from ..layout_edit import ALIGN, LIMIT
from ..text import add_choice, bind, caption, icon_tip, t
from . import placement
from .purposes import TAG_NAMES
from .segments import FADE_MAX_MS, MAX_MS
from .track import clock

MODES = (("全程显示", "whole"), ("仅开头", "head"), ("仅片尾", "tail"), ("开始和片尾", "head_tail"), ("自定义", "custom"))
_CORNERS = {
    ("top", "left"): "左上", ("top", "center"): "上方居中", ("top", "right"): "右上",
    ("center", "left"): "左侧居中", ("center", "center"): "正中", ("center", "right"): "右侧居中",
    ("bottom", "left"): "左下", ("bottom", "center"): "下方居中", ("bottom", "right"): "右下",
}


def small_button(text, slot, parent=None) -> QPushButton:
    button = caption(QPushButton(text, parent))
    button.setObjectName("ColorPillCell")
    button.setMinimumHeight(28)
    button.setAutoDefault(False)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(lambda: slot())
    return button


def tool_button(icon, tip, slot, parent=None) -> TransparentToolButton:
    button = TransparentToolButton(icon, parent)
    button.setFixedSize(30, 30)
    icon_tip(button, tip)
    button.clicked.connect(lambda: slot())
    return button


def _spin(low, high, suffix, step=1) -> NoWheelSpinBox:
    spin = NoWheelSpinBox()
    spin.setRange(low, high)
    spin.setSingleStep(step)
    spin.setSuffix(suffix)
    spin.setSymbolVisible(False)  # The number needs the room.
    compact_property_control(spin)
    return spin


def _put(widget, value) -> None:
    """Show a model value without reporting it as an edit."""
    with QSignalBlocker(widget):
        widget.setValue(int(value))


class Group(QWidget):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(8)
        self.heading = QHBoxLayout()
        self.heading.setSpacing(6)
        self.heading.addWidget(subgroup_label(title))
        self.heading.addStretch(1)
        self.body.addLayout(self.heading)


# ---------------------------------------------------------------------- text


class ContentGroup(Group):
    typed = pyqtSignal(str)
    finished = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__("内容", parent)
        self.text = GrowingPlainTextEdit(self)
        self.text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.text.setMinimumWidth(0)
        bind(self.text.setAccessibleName, "标题文字")
        bind(self.text.setPlaceholderText, "输入标题文字，可以换行")
        self.text.textChanged.connect(lambda: self.typed.emit(self.text.toPlainText()))
        self.text.editingFinished.connect(self.finished)
        self.body.addWidget(self.text)
        self._tags = None
        self.tags = QWidget(self)
        self._flow = FlowLayout(self.tags, needAni=False)
        self._flow.setContentsMargins(0, 0, 0, 0)
        self._flow.setHorizontalSpacing(4)
        self._flow.setVerticalSpacing(4)
        style_pills(self.tags)
        self.body.addWidget(self.tags)

    def sync(self, text: str, tags) -> None:
        if self.text.toPlainText() != text:
            # Undo and redo replace the text; plain typing never gets here.
            with QSignalBlocker(self.text):
                self.text.setPlainText(text)
            self.text._adjust_height()
        self.sync_tags(tags)

    def sync_tags(self, tags) -> None:
        """Tags the subtitle file fills in. Song and artist are always offered."""
        shown = {"title": "", "artist": ""}
        shown.update({name: value for name, value in tags})
        if shown == self._tags:
            return
        self._tags = shown
        while self._flow.count():
            widget = self._flow.takeAt(0)
            widget.setParent(None)
            widget.deleteLater()
        for name, value in shown.items():
            button = small_button(TAG_NAMES.get(name.lower(), name), lambda tag=name: self.insert(tag), self.tags)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # The text cursor stays where it is.
            if value:
                bind(button.setToolTip, "插入 {tag}，现在显示为「{value}」", tag="{" + name + "}", value=value)
            else:
                bind(button.setToolTip, "插入 {tag}，当前字幕文件没有填写", tag="{" + name + "}")
            self._flow.addWidget(button)
            button.show()

    def insert(self, tag: str) -> None:
        cursor = self.text.textCursor()
        cursor.insertText("{" + tag + "}")
        self.text.setTextCursor(cursor)
        self.text.setFocus()

    def edit(self) -> None:
        self.text.setFocus()
        self.text.selectAll()


# ---------------------------------------------------------------------- place


class CornerPicker(QWidget):
    """Nine places on a small screen."""

    picked = pyqtSignal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.spot = ("top", "left")
        self._hover = None
        self.setFixedSize(104, 66)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_spot(self, vertical, side) -> None:
        self.spot = vertical, side
        name = _CORNERS.get(self.spot, "各行不同")
        bind(self.setAccessibleName, "位置：{place}", place=t(name))
        self.update()

    def _cell(self, row, column) -> QRectF:
        width, height = self.width() / 3, self.height() / 3
        return QRectF(column * width, row * height, width, height)

    def _at(self, point):
        column = min(max(int(point.x() * 3 / self.width()), 0), 2)
        row = min(max(int(point.y() * 3 / self.height()), 0), 2)
        return placement.VERTICAL[row], ALIGN[column]

    def paintEvent(self, event):  # noqa: N802, ARG002
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(p.input_border_focus if self.hasFocus() else p.input_border), 1))
        painter.setBrush(QColor(p.input_bg))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 5, 5)
        for row, vertical in enumerate(placement.VERTICAL):
            for column, side in enumerate(ALIGN):
                cell = self._cell(row, column)
                spot = vertical, side
                painter.setPen(Qt.PenStyle.NoPen)
                if spot == self.spot:
                    painter.setBrush(QColor(p.accent_primary))
                    bar = QRectF(0, 0, 20, 7)
                    bar.moveCenter(cell.center())
                    painter.drawRoundedRect(bar, 2, 2)
                else:
                    color = QColor(p.accent_primary if spot == self._hover else p.text_hint)
                    color.setAlpha(220 if spot == self._hover else 130)
                    painter.setBrush(color)
                    painter.drawEllipse(cell.center(), 2.5, 2.5)
        painter.end()

    def mouseMoveEvent(self, event):  # noqa: N802
        self._hover = self._at(event.position())
        bind(self.setToolTip, _CORNERS[self._hover])
        self.update()

    def leaveEvent(self, event):  # noqa: N802
        self._hover = None
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.picked.emit(*self._at(event.position()))

    def keyPressEvent(self, event):  # noqa: N802
        key = Qt.Key
        step = {key.Key_Left: (0, -1), key.Key_Right: (0, 1), key.Key_Up: (-1, 0), key.Key_Down: (1, 0)}.get(event.key())
        if step is None:
            super().keyPressEvent(event)
            return
        row = (placement.VERTICAL.index(self.spot[0]) if self.spot[0] in placement.VERTICAL else 1) + step[0]
        column = (ALIGN.index(self.spot[1]) if self.spot[1] in ALIGN else 1) + step[1]
        if 0 <= row < 3 and 0 <= column < 3:
            self.picked.emit(placement.VERTICAL[row], ALIGN[column])

    def focusInEvent(self, event):  # noqa: N802
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):  # noqa: N802
        super().focusOutEvent(event)
        self.update()


class PlaceGroup(Group):
    cornerPicked = pyqtSignal(str, str)
    xChanged = pyqtSignal(int)
    yChanged = pyqtSignal(int)
    gapChanged = pyqtSignal(int)
    scaleChanged = pyqtSignal(int)
    layoutPicked = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__("位置", parent)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.corner = CornerPicker(self)
        self.corner.picked.connect(self.cornerPicked)
        row.addWidget(self.corner, 0, Qt.AlignmentFlag.AlignTop)
        self.grid = ResponsiveFieldGrid(self, min_column_width=92, max_columns=4)
        self.x = _spin(-LIMIT, LIMIT, " px")
        self.y = _spin(-LIMIT, LIMIT, " px")
        self.gap = _spin(-LIMIT, LIMIT, " px")
        self.scale = _spin(*TITLE_SCALE_RANGE, " %", 5)
        self.x_field = property_field("左右边距", self.x, parent=self.grid)
        self.y_field = property_field("上下边距", self.y, parent=self.grid)
        self.gap_field = property_field("行距", self.gap, parent=self.grid)
        for field in (self.x_field, self.y_field, property_field("大小", self.scale, parent=self.grid), self.gap_field):
            self.grid.add_widget(field)
        self._x_label = self.x_field.findChild(QLabel)
        self._y_label = self.y_field.findChild(QLabel)
        for name, spin in (("左右边距", self.x), ("上下边距", self.y), ("行距", self.gap), ("大小", self.scale)):
            bind(spin.setAccessibleName, name)
        row.addWidget(self.grid, 1)
        self.body.addLayout(row)
        self.x.valueChanged.connect(self.xChanged)
        self.y.valueChanged.connect(self.yChanged)
        self.gap.valueChanged.connect(self.gapChanged)
        self.scale.valueChanged.connect(self.scaleChanged)
        self.layouts = WheelFocusedComboBox(self)
        compact_property_control(self.layouts)
        bind(self.layouts.setToolTip, "和布局页共用一套位置。在这里拖动或改数值后，会变成只属于这个标题的位置。")
        self.layouts.currentIndexChanged.connect(lambda _: self.layoutPicked.emit(self.layouts.currentData()))
        self.body.addWidget(property_field("布局方案", self.layouts, parent=self))

    def show_place(self, layout, rows: int, groups: int = 1) -> None:
        """Several groups have no margins in common. A corner puts them back together."""
        side = placement.horizontal(layout)
        self.corner.set_spot(layout.line_y_position if groups == 1 else None, side)
        bind(self._x_label.setText, "左右偏移" if side == "center" else "左右边距")
        bind(self._y_label.setText, "上下偏移" if layout.line_y_position == "center" else "上下边距")
        _put(self.x, placement.distance_x(layout))
        _put(self.y, placement.distance_y(layout))
        _put(self.gap, layout.line_gap_px)
        wanted = {self.x_field: groups == 1, self.y_field: groups == 1, self.gap_field: rows >= 2}
        if any(field.isHidden() == shown for field, shown in wanted.items()):
            for field, shown in wanted.items():
                field.setVisible(shown)
            self.grid.refresh_layout()

    def show_scale(self, percent: int) -> None:
        _put(self.scale, percent)

    def sync_layouts(self, populate, title, fallback_name: str) -> None:
        """``populate`` fills in the layouts of the layout page."""
        combo = self.layouts
        with QSignalBlocker(combo):
            populate(combo)
            if title.own_layout is not None:
                add_choice(combo, "单独设置", "own")
                combo.setCurrentIndex(combo.count() - 1)
                return
            index = title.layout_index if title.layout_index is not None else 0
            row = combo.findData(int(index))
            if row < 0:
                # A layout that is gone is drawn like the built-in title layout.
                row = next((i for i in range(combo.count()) if combo.itemText(i) == fallback_name), -1)
            if row < 0:
                add_choice(combo, "{name}（出厂回退）", int(index), fields={"name": fallback_name})
                row = combo.count() - 1
            combo.setCurrentIndex(row)


# ---------------------------------------------------------------------- look


def add_title_schemes(combo) -> None:
    add_choice(combo, "内置「标题」", None)
    add_choice(combo, "跟随全局默认", TITLE_GLOBAL_SCHEME)


class LookGroup(Group):
    schemePicked = pyqtSignal(object)
    schemeEditRequested = pyqtSignal()
    rolePicked = pyqtSignal(int, str)
    rowMenuRequested = pyqtSignal(int, object)

    def __init__(self, parent=None):
        super().__init__("样式", parent)
        line = QHBoxLayout()
        line.setSpacing(6)
        self.scheme = WheelFocusedComboBox(self)
        compact_property_control(self.scheme)
        bind(self.scheme.setAccessibleName, "配色方案")
        bind(self.scheme.setToolTip, "标题的字体、颜色和描边，和角色页是同一份列表。")
        self.scheme.currentIndexChanged.connect(lambda _: self.schemePicked.emit(self.scheme.currentData()))
        line.addWidget(self.scheme, 1)
        self.edit = small_button("编辑配色", self.schemeEditRequested.emit, self)
        self.edit.setFixedHeight(32)
        bind(self.edit.setToolTip, "前往字体页编辑该配色方案。")
        line.addWidget(self.edit)
        style_pills(self)
        self.body.addLayout(line)
        self.lines = Disclosure("逐行样式", self)
        self.body.addWidget(self.lines)
        self._rows: list[tuple[QLabel, WheelFocusedComboBox]] = []

    def sync(self, title, names, rows) -> None:
        """``rows`` holds ``(text, role)`` of every row; a role of ``None`` means mixed."""
        with QSignalBlocker(self.scheme):
            self.scheme.clear()
            add_title_schemes(self.scheme)
            for name in names:
                self.scheme.addItem(name, name)
            # A scheme that is gone is drawn with the built-in one.
            self.scheme.setCurrentIndex(max(0, self.scheme.findData(title.scheme_name)))
        while len(self._rows) > len(rows):
            host = self._rows.pop()[0].parentWidget()
            host.hide()
            host.deleteLater()
        while len(self._rows) < len(rows):
            self._add_row()
        for (label, combo), (text, role) in zip(self._rows, rows, strict=True):
            label.setText(label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 110))
            label.setToolTip(text)
            combo.parentWidget().setEnabled(bool(text.strip()))
            with QSignalBlocker(combo):
                combo.clear()
                add_choice(combo, "和标题一致", "")
                for name in names:
                    combo.addItem(name, name)
                if role is None:
                    add_choice(combo, "逐字不同", None)
                    combo.setCurrentIndex(combo.count() - 1)
                else:
                    if combo.findData(role) < 0:
                        combo.addItem(role, role)
                    combo.setCurrentIndex(combo.findData(role))
        changed = sum(role != "" for _, role in rows)
        self.lines.set_summary(t("{count} 行单独设置", count=changed) if changed else t("全部和标题一致"))

    def _add_row(self) -> None:
        index = len(self._rows)
        host = QWidget(self.lines.body)
        layout = QHBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        label = QLabel(host)
        label.setFixedWidth(116)
        themed(label, lambda: f"color: {palette().text_primary}; font-size: 9.5pt;")
        combo = WheelFocusedComboBox(host)
        compact_property_control(combo)
        bind(combo.setAccessibleName, "第 {row} 行的样式", row=index + 1)
        combo.currentIndexChanged.connect(
            lambda _: combo.currentData() is not None and self.rolePicked.emit(index, combo.currentData()))
        more = tool_button(FIF.MORE, "逐字样式和导唱符", lambda: self.rowMenuRequested.emit(index, more), host)
        layout.addWidget(label)
        layout.addWidget(combo, 1)
        layout.addWidget(more)
        self.lines.fields.addWidget(host)
        self._rows.append((label, combo))


# ---------------------------------------------------------------------- time


class TransitionField(QWidget):
    """An animation, its length and whatever else that animation can be told."""

    changed = pyqtSignal(str, int)
    directionPicked = pyqtSignal(object)

    def __init__(self, scope, title, parent=None):
        super().__init__(parent)
        self.scope = scope  # "entry" or "exit"
        self.last = 500  # Length to use when an effect is switched on.
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        entry = scope == "entry"
        self.effect = GroupedAnimationComboBox(ENTRY_ANIMATION_GROUPS if entry else EXIT_ANIMATION_GROUPS, self)
        compact_property_control(self.effect)
        self.effect.setMinimumWidth(84)
        for text, key in ENTRY_ANIMATION_OPTIONS if entry else EXIT_ANIMATION_OPTIONS:
            add_choice(self.effect, text, key)
        bind(self.effect.setAccessibleName, "{title}效果", title=t(title))
        self.ms = _spin(0, FADE_MAX_MS, " ms", 100)
        self.ms.setFixedWidth(80)
        bind(self.ms.setAccessibleName, "{title}时长", title=t(title))
        variant = make_variant_field(self.effect, scope)
        self.direction = WheelFocusedComboBox(self)
        compact_property_control(self.direction)
        add_choice(self.direction, "跟随全局", None)
        for value, label in WIND_DIRECTION_LABELS.items():
            add_choice(self.direction, label, value)
        self.direction_field = EffectField("方向", self.direction, parent=self)
        row.addWidget(property_field(title, self.effect, parent=self), 4)
        for field in (variant, self.direction_field):
            field.put_label_above()
            row.addWidget(field, 3)
        row.addWidget(property_field("时长", self.ms, parent=self))
        self.direction.currentIndexChanged.connect(
            lambda _: self.directionPicked.emit(self.direction.currentData()))
        self.effect.currentIndexChanged.connect(self._effect)
        self.ms.valueChanged.connect(self._length)

    def _effect(self) -> None:
        key = self.effect.currentData()
        self.changed.emit(key, 0 if key == "none" else self.ms.value() or self.last)

    def _length(self, value) -> None:
        key = self.effect.currentData()
        self.changed.emit("fade" if key == "none" and value else key, value)

    def sync(self, effect: str, ms: int, locked: bool, direction: str | None, project: dict[str, str]) -> None:
        """``project`` has the directions a title without one of its own uses."""
        if ms:
            self.last = ms
        used = visual_direction_field(effect, self.scope == "entry") if ms else None
        self.direction_field.setVisible(used is not None)
        with QSignalBlocker(self.direction):
            self.direction.setCurrentIndex(max(0, self.direction.findData(direction)))
        self.effect.set_preview_directions({name: direction or value for name, value in project.items()}, False)
        with QSignalBlocker(self.effect):
            self.effect.setCurrentIndex(max(0, self.effect.findData(effect if ms else "none")))
        _put(self.ms, ms)
        self.ms.setEnabled(not locked)


class TimeGroup(Group):
    modePicked = pyqtSignal(str)
    sourcePicked = pyqtSignal(object)
    segmentPicked = pyqtSignal(str)
    segmentAdded = pyqtSignal()
    segmentRemoved = pyqtSignal(str)
    placed = pyqtSignal(str, int, int)
    tailChanged = pyqtSignal(int, int)  # distance from the end, length
    entryChanged = pyqtSignal(str, int)
    exitChanged = pyqtSignal(str, int)
    directionPicked = pyqtSignal(str, object)  # "entry" or "exit"

    def __init__(self, parent=None, *, fades_only=False):
        super().__init__("时间", parent)
        self._fades_only = fades_only
        self.mode = WheelFocusedComboBox(self)
        self.source = WheelFocusedComboBox(self)
        for combo in (self.mode, self.source):
            compact_property_control(combo)
        for text, key in MODES:
            add_choice(self.mode, text, key)
        add_choice(self.source, "独立", None)
        bind(self.source.setToolTip, "让本标题与所选标题同时入场、同时退场；入场/退场效果仍各自选择。")
        self.mode.currentIndexChanged.connect(lambda _: self.modePicked.emit(self.mode.currentData()))
        self.source.currentIndexChanged.connect(lambda _: self.sourcePicked.emit(self.source.currentData()))
        self.grid = ResponsiveFieldGrid(self, min_column_width=150, max_columns=2)
        self.grid.add_field("显示范围", self.mode)
        self.source_field = property_field("时间跟随", self.source, parent=self.grid)
        self.grid.add_widget(self.source_field)
        self.body.addWidget(self.grid)

        self.hint = QLabel(self)
        self.hint.setWordWrap(True)
        themed(self.hint, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        self.body.addWidget(self.hint)

        self.strip = QWidget(self)
        strip = QHBoxLayout(self.strip)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(4)
        self._pills = QWidget(self.strip)
        self._flow = FlowLayout(self._pills, needAni=False)
        self._flow.setContentsMargins(0, 0, 0, 0)
        self._flow.setHorizontalSpacing(4)
        self._flow.setVerticalSpacing(4)
        style_pills(self._pills)
        strip.addWidget(self._pills, 1)
        self.remove = tool_button(FIF.DELETE, "删除这个时间段", lambda: self.segmentRemoved.emit(self.key), self.strip)
        strip.addWidget(self.remove, 0, Qt.AlignmentFlag.AlignTop)
        self.body.addWidget(self.strip)

        self.begin = TimecodeEdit(0, MAX_MS, self)
        self.end = TimecodeEdit(0, MAX_MS, self)
        self.begin.valueChanged.connect(lambda _: self._placed(moved=True))
        self.end.valueChanged.connect(lambda _: self._placed(moved=False))
        for edit in (self.begin, self.end):
            edit.setMinimumWidth(96)
            edit.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            edit.editingFinished.connect(self._show_times)
        self.fields = ResponsiveFieldGrid(self, min_column_width=110, max_columns=2)
        self.begin_field = property_field("开始", self.begin, parent=self.fields)
        self.end_field = property_field("结束", self.end, parent=self.fields)
        self.fields.add_widget(self.begin_field)
        self.fields.add_widget(self.end_field)
        self._begin_label = self.begin_field.findChild(QLabel)
        self._end_label = self.end_field.findChild(QLabel)
        self.body.addWidget(self.fields)
        if fades_only:
            fades = ResponsiveFieldGrid(self, min_column_width=110, max_columns=2)
            self.entry, self.exit = (_spin(0, FADE_MAX_MS, " ms", 50) for _ in range(2))
            for field, label, signal in ((self.entry, "淡入时长", self.entryChanged), (self.exit, "淡出时长", self.exitChanged)):
                field.valueChanged.connect(lambda ms, changed=signal: changed.emit("fade", ms))
                bind(field.setAccessibleName, label)
                fades.add_field(label, field)
            self.body.addWidget(fades)
        else:
            self.entry = TransitionField("entry", "入场", self)
            self.exit = TransitionField("exit", "退场", self)
            self.entry.changed.connect(self.entryChanged)
            self.exit.changed.connect(self.exitChanged)
            for field in (self.entry, self.exit):
                field.directionPicked.connect(lambda way, side=field.scope: self.directionPicked.emit(side, way))
                self.body.addWidget(field)
        self.add = small_button("＋ 添加时间段", self.segmentAdded.emit, self)
        style_pills(self.add)
        self.body.addWidget(self.add, 0, Qt.AlignmentFlag.AlignLeft)
        self.key = ""
        self._times = (0, 0)  # What the two fields show for the model.
        self._shown = None

    def _relative(self) -> str:
        """Which pair of numbers describes the segment."""
        return self.key if self.key in ("head", "tail") else "custom"

    def _show_times(self) -> None:
        for edit, value in zip((self.begin, self.end), self._times, strict=True):
            _put(edit, value)

    def _placed(self, *, moved: bool) -> None:
        first, second = self.begin.value(), self.end.value()
        kind = self._relative()
        if second <= (first if kind == "custom" else 0):
            if kind != "custom" or not moved:
                return  # Half a number, most likely. Leaving the field puts the old one back.
            second = first + self._times[1] - self._times[0]  # Starting after the end moves the segment.
        if kind == "head":
            self.placed.emit(self.key, first, first + second)
        elif kind == "tail":
            self.tailChanged.emit(first, second)
        else:
            self.placed.emit(self.key, first, second)

    def sync(self, title, segments, key, total, sources, source, source_name, directions) -> None:
        """``title`` already has the times of the title it follows."""
        self.key = key
        locked = source is not None
        with QSignalBlocker(self.mode):
            self.mode.setCurrentIndex(max(0, self.mode.findData(title.show_mode)))
        with QSignalBlocker(self.source):
            while self.source.count() > 1:
                self.source.removeItem(self.source.count() - 1)
            for name, index in sources:
                self.source.addItem(name, index)
            self.source.setCurrentIndex(max(0, self.source.findData(source)) if locked else 0)
        self.source_field.setVisible(bool(sources) or locked)
        self.grid.refresh_layout()
        self.mode.setEnabled(not locked)
        self.hint.setVisible(locked)
        if locked:
            bind(self.hint.setText, "时间跟随「{name}」，请在那个标题里改。", name=source_name)

        self._sync_pills(segments)
        segment = next((s for s in segments if s.key == key), None)
        self.remove.setEnabled(not locked)
        self.add.setVisible(not locked and total > 0)
        timed = segment is not None and key != "whole"
        self.fields.setVisible(timed)
        if segment is None:
            return
        kind = self._relative()
        bind(self._begin_label.setText, "距片尾" if kind == "tail" else "开始")
        bind(self._end_label.setText, "结束" if kind == "custom" else "显示时长")
        length = segment.end - segment.begin
        self._times = {"head": (segment.begin, length), "tail": (title.tail_offset_ms, self._tail_length(title)),
                       "custom": (segment.begin, segment.end)}[kind]
        self._show_times()
        for edit in (self.begin, self.end):
            edit.setEnabled(not locked)
        if self._fades_only:
            _put(self.entry, segment.fade_in)
            _put(self.exit, segment.fade_out)
        else:
            self.entry.sync(title.entry_effect, segment.fade_in, locked, title.entry_direction, directions)
            self.exit.sync(title.exit_effect, segment.fade_out, locked, title.exit_direction, directions)

    @staticmethod
    def _tail_length(title):
        return title.duration_ms if title.tail_duration_ms is None else title.tail_duration_ms

    def _sync_pills(self, segments) -> None:
        shown = [(s.key, s.begin, s.end) for s in segments]
        self.strip.setVisible(len(segments) > 1)
        if (shown, self.key) == self._shown:
            return
        self._shown = shown, self.key
        while self._flow.count():
            widget = self._flow.takeAt(0)
            widget.setParent(None)
            widget.deleteLater()
        if len(segments) < 2:
            return
        for segment in segments:
            pill = QPushButton(f"{clock(segment.begin, False)}–{clock(segment.end, False)}", self._pills)
            pill.setObjectName("ColorPillCell")
            pill.setCheckable(True)
            pill.setChecked(segment.key == self.key)
            pill.setMinimumHeight(28)
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.clicked.connect(lambda _=False, key=segment.key: self.segmentPicked.emit(key))
            self._flow.addWidget(pill)
            pill.show()


__all__ = ["ContentGroup", "CornerPicker", "LookGroup", "MODES", "PlaceGroup", "TimeGroup", "TransitionField",
           "small_button", "tool_button"]
