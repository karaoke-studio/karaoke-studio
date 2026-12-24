"""Place, font and colors of the selected title rows. Every edit makes a new ``TitleRows``."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PyQt6.QtCore import QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon as FIF

from ....domain.models import TITLE_SCALE_RANGE, TITLE_SCHEME_NAME, assign_role_to_title_rows
from ....domain.paint import PaintFill
from ...widgets.theme import palette, themed
from ..color_controls import ColorButton, ScreenColorPicker, _select_color, editing_color, selected_color_value
from ..controls.inputs import NoWheelSpinBox, WheelFocusedComboBox, WheelFocusedFontComboBox
from ..controls.layout import _ALIGN_SEGMENT_OPTIONS, _GlyphSegment, compact_property_control
from ..controls.layout import ResponsiveFieldGrid, plain_property_card, property_field
from ..controls.widgets import ToggleSwitch, style_pills
from ..layout_edit import LIMIT
from ..text import add_choice, bind, caption, icon_tip, t
from . import placement
from .rows import ROW_SCALE_RANGE, TitleRows
from .settings import CornerPicker, Group, small_button, tool_button

_FONT_FIELDS = ("font_family", "font_family_latin", "font_weight", "italic", "letter_spacing_px")
_COLOR_FIELDS = ("fill", "stroke", "stroke_width_px", "stroke2", "stroke2_width_px", "decoration_kind", "glow",
                 "glow_radius_px", "glow_concentration_level", "shadow", "shadow_offset_x", "shadow_offset_y",
                 "shadow_blur_px")


def _common(values):
    """The value all rows share, or ``None``."""
    values = list(values)
    return values[0] if all(value == values[0] for value in values) else None


def _choose(combo, index: int) -> None:
    """Show an item, or a dash for ``-1``."""
    combo.setCurrentIndex(index)
    if index < 0:
        combo.setPlaceholderText("—")


class MixedSpin(NoWheelSpinBox):
    """A number for several rows. It shows a dash while they differ."""

    entered = pyqtSignal(int)

    def __init__(self, low, high, suffix, step=1, parent=None):
        super().__init__(parent)
        self._mixed = low - 1  # Never a value of its own, so typing any number counts as a change.
        self._first = low
        self.setRange(self._mixed, high)
        self.setSpecialValueText("—")
        self.setSingleStep(step)
        self.setSuffix(suffix)
        self.setSymbolVisible(False)
        compact_property_control(self)
        self.valueChanged.connect(lambda value: value != self._mixed and self.entered.emit(value))

    def show_values(self, values) -> None:
        values = list(values)
        self._first = values[0]
        common = _common(values)
        with QSignalBlocker(self):
            self.setValue(self._mixed if common is None else int(common))

    def stepBy(self, steps: int) -> None:  # noqa: N802
        if self.value() == self._mixed:
            self.setValue(max(self._mixed + 1, self._first + steps * self.singleStep()))
        else:
            super().stepBy(steps)
            if self.value() == self._mixed:
                self.setValue(self._mixed + 1)


class AlignButtons(_GlyphSegment):
    def show_value(self, value: str | None) -> None:
        self._value = value
        for key, button in self._buttons.items():
            button.setAutoExclusive(False)
            button.setChecked(key == value)
            button.setAutoExclusive(True)


class Line(QWidget):
    """One setting: its name, its controls and a way back to what the title has."""

    resetRequested = pyqtSignal(object)  # field names

    def __init__(self, title: str, fields: tuple[str, ...], *controls, parent=None, stretch: bool = False):
        super().__init__(parent)
        self.fields = fields
        self._own = False
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.label = caption(QLabel(title, self))
        self.label.setFixedWidth(76)
        self.label.setWordWrap(True)
        themed(self.label, lambda: "font-size: 9.5pt; color: {};".format(
            palette().accent_primary if self._own else palette().text_primary))
        row.addWidget(self.label)
        for control in controls:
            control.setParent(self)
            row.addWidget(control, 1 if control.sizePolicy().horizontalPolicy() != QSizePolicy.Policy.Fixed else 0)
        if stretch:
            row.addStretch(1)
        self.reset = tool_button(FIF.RETURN, "恢复跟随标题", lambda: self.resetRequested.emit(self.fields), self)
        self.reset.setFixedSize(24, 24)
        policy = self.reset.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.reset.setSizePolicy(policy)
        row.addWidget(self.reset)

    def show_own(self, own: bool) -> None:
        self.reset.setVisible(own)
        if own != self._own:
            self._own = own
            self.label.setStyleSheet("font-size: 9.5pt; color: {};".format(
                palette().accent_primary if own else palette().text_primary))


class RowSettings(QWidget):
    edited = pyqtSignal(object)  # ``TitleRows``

    def __init__(self, parent=None, *, weights: Callable[[str], tuple[tuple[int, str], ...]]):
        super().__init__(parent)
        self.view: TitleRows | None = None
        self.rows: set[int] = set()
        self._weights = weights
        self._before_entry = None
        self._picker = None
        self._lines: list[Line] = []
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 12, 0)  # The scroll bar lies over the right edge.
        root.setSpacing(10)
        for build in (self._build_place, self._build_font, self._build_colors):
            card, layout = plain_property_card(self)
            layout.addWidget(build(card))
            root.addWidget(card)
        root.addStretch(1)

    # ------------------------------------------------------------------ widgets

    def _build_place(self, card) -> QWidget:
        self.place = Group("位置", card)
        body = self.place.body
        row = QHBoxLayout()
        row.setSpacing(12)
        self.corner = CornerPicker(self.place)
        self.corner.picked.connect(lambda vertical, side: self._edit(self.view.corner(self.rows, vertical, side)))
        row.addWidget(self.corner, 0, Qt.AlignmentFlag.AlignTop)
        self.grid = ResponsiveFieldGrid(self.place, min_column_width=84, max_columns=2)
        self.x = MixedSpin(-LIMIT, LIMIT, " px")
        self.y = MixedSpin(-LIMIT, LIMIT, " px")
        self.gap = MixedSpin(-LIMIT, LIMIT, " px")
        self.size = MixedSpin(min(ROW_SCALE_RANGE[0], TITLE_SCALE_RANGE[0]), TITLE_SCALE_RANGE[1], " %", 5)
        self.x_field, self.y_field, self.size_field, self.gap_field = (
            property_field(name, spin, parent=self.grid)
            for name, spin in (("左右边距", self.x), ("上下边距", self.y), ("大小", self.size), ("行距", self.gap)))
        for field in (self.x_field, self.y_field, self.size_field, self.gap_field):
            self.grid.add_widget(field)
        self._x_label, self._y_label, self._gap_label = (
            field.findChild(QLabel) for field in (self.x_field, self.y_field, self.gap_field))
        bind(self.size.setAccessibleName, "大小")
        self.x.entered.connect(lambda v: self._edit(self.view.set_distance(self.rows, "x", v)))
        self.y.entered.connect(lambda v: self._edit(self.view.set_distance(self.rows, "y", v)))
        self.gap.entered.connect(lambda v: self._edit(self.view.set_gap(self.rows, v)))
        self.size.entered.connect(lambda v: self._edit(self.view.set_scale(self.rows, v)))
        row.addWidget(self.grid, 1)
        body.addLayout(row)
        self.apart = caption(QLabel("选中的行不相邻，不能一起放到九宫格。", self.place))
        self.apart.setWordWrap(True)
        themed(self.apart, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        body.addWidget(self.apart)
        tools = QHBoxLayout()
        tools.setSpacing(6)
        self.align = AlignButtons(_ALIGN_SEGMENT_OPTIONS, self.place)
        self.align.valueChanged.connect(lambda side: self._edit(self.view.align(self.rows, side)))
        tools.addWidget(self.align)
        tools.addStretch(1)
        self.split = small_button("单独成组", self._split, self.place)
        bind(self.split.setToolTip, "位置不再受上面几行影响")
        self.join = small_button("并回上一组", lambda: self._edit(self.view.merge(min(self.rows))), self.place)
        bind(self.join.setToolTip, "重新接在上一组的下面")
        tools.addWidget(self.split)
        tools.addWidget(self.join)
        body.addLayout(tools)
        style_pills(self.place)
        return self.place

    def _line(self, group, title, fields, *controls, **options) -> Line:
        line = Line(title, fields, *controls, parent=group, **options)
        line.resetRequested.connect(self._reset)
        group.body.addWidget(line)
        self._lines.append(line)
        return line

    def _reset_all(self, group, fields) -> QWidget:
        button = small_button("全部跟随标题", lambda: self._reset(fields), group)
        style_pills(button)
        group.heading.addWidget(button)
        return button

    def _number(self, field, low, high, *, name) -> MixedSpin:
        spin = MixedSpin(low, high, " px")
        spin.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        spin.setFixedWidth(70)
        bind(spin.setToolTip, name)
        bind(spin.setAccessibleName, name)
        spin.entered.connect(lambda value: self._change(**{field: value}))
        return spin

    def _switch(self, name, slot) -> ToggleSwitch:
        switch = ToggleSwitch()
        switch.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        bind(switch.setAccessibleName, name)
        switch.clicked.connect(slot)
        return switch

    def _build_font(self, card) -> QWidget:
        group = Group("字体", card)
        self.reset_font = self._reset_all(group, _FONT_FIELDS)
        self.fonts = {}
        for field, title in (("font_family", "日文字体"), ("font_family_latin", "英数字体")):
            combo = WheelFocusedFontComboBox()
            compact_property_control(combo)
            bind(combo.setAccessibleName, title)
            combo.currentFontChanged.connect(lambda font, name=field: self._pick_font(name, font))
            self.fonts[field] = combo
            self._line(group, title, (field,), combo)
        self.weight = WheelFocusedComboBox()
        compact_property_control(self.weight)
        bind(self.weight.setAccessibleName, "字重")
        self.weight.currentIndexChanged.connect(
            lambda _: self.weight.currentData() is not None and self._change(font_weight=self.weight.currentData()))
        self._line(group, "字重", ("font_weight",), self.weight)
        self.spacing = MixedSpin(-1000, 1000, " px")
        bind(self.spacing.setAccessibleName, "字间距")
        self.spacing.entered.connect(lambda value: self._change(letter_spacing_px=value))
        self._line(group, "字间距", ("letter_spacing_px",), self.spacing)
        self.italic = self._switch("斜体", lambda on: self._change(italic=on))
        self._line(group, "斜体", ("italic",), self.italic, stretch=True)
        return group

    def _build_colors(self, card) -> QWidget:
        group = Group("颜色", card)
        self.reset_colors = self._reset_all(group, _COLOR_FIELDS)
        self.scheme = WheelFocusedComboBox()
        compact_property_control(self.scheme)
        bind(self.scheme.setAccessibleName, "配色方案")
        self.scheme.currentIndexChanged.connect(lambda _: self._pick_scheme(self.scheme.currentData()))
        self.scheme_line = self._line(group, "配色方案", (), self.scheme)
        self.colors: dict[str, ColorButton] = {}
        self.numbers: dict[str, MixedSpin] = {}
        for field, title in (("fill", "文字"), ("stroke", "描边"), ("stroke2", "描边 2")):
            controls = [self._color(field, title)]
            fields = (field,)
            if field != "fill":
                controls.append(self._width(f"{field}_width_px", "描边宽度"))
                fields += (f"{field}_width_px",)
            self._line(group, title, fields, *controls)
        self.glow = self._switch("发光", lambda on: self._decorate("glow", on))
        self._line(group, "发光", ("decoration_kind",), self.glow, stretch=True)
        self.strength = WheelFocusedComboBox()
        compact_property_control(self.strength)
        for text, value in (("低", 0), ("中", 1), ("高", 2)):
            add_choice(self.strength, text, value)
        bind(self.strength.setAccessibleName, "发光浓度")
        bind(self.strength.setToolTip, "发光浓度")
        self.strength.currentIndexChanged.connect(
            lambda _: self.strength.currentData() is not None
            and self._change(glow_concentration_level=self.strength.currentData()))
        self.glow_lines = [
            self._line(group, "发光颜色", ("glow", "glow_radius_px"), self._color("glow", "发光颜色"),
                       self._width("glow_radius_px", "发光宽度")),
            self._line(group, "发光浓度", ("glow_concentration_level",), self.strength),
        ]
        self.shadow = self._switch("阴影", lambda on: self._decorate("shadow", on))
        self._line(group, "阴影", ("decoration_kind",), self.shadow, stretch=True)
        self.numbers.update({
            "shadow_offset_x": self._number("shadow_offset_x", -1000, 1000, name="阴影 X"),
            "shadow_offset_y": self._number("shadow_offset_y", -1000, 1000, name="阴影 Y"),
        })
        self.shadow_lines = [
            self._line(group, "阴影颜色", ("shadow", "shadow_blur_px"), self._color("shadow", "阴影颜色"),
                       self._width("shadow_blur_px", "阴影柔化")),
            self._line(group, "阴影位置", ("shadow_offset_x", "shadow_offset_y"),
                       self.numbers["shadow_offset_x"], self.numbers["shadow_offset_y"], stretch=True),
        ]
        return group

    def _width(self, field, name) -> MixedSpin:
        spin = self.numbers[field] = self._number(field, 0, 1000 if field != "shadow_blur_px" else 1024, name=name)
        return spin

    def _color(self, field, name) -> ColorButton:
        button = self.colors[field] = ColorButton("#FFFFFF")
        bind(button.setAccessibleName, name)
        button.colorEntered.connect(lambda color: self._set_color(field, color))
        button.clicked.connect(lambda: self._choose_color(field))
        button.screenPickRequested.connect(lambda: self._pick_from_screen(field))
        button.editStarted.connect(self._begin_entry)
        button.editFinished.connect(self._end_entry)
        button.editCancelled.connect(self._cancel_entry)
        return button

    # ------------------------------------------------------------------ edits

    def _edit(self, view: TitleRows) -> None:
        self.edited.emit(view)

    def _change(self, **fields) -> None:
        self._edit(self.view.change(self.rows, **fields))

    def _reset(self, fields) -> None:
        self._change(**dict.fromkeys(fields))

    def _split(self) -> None:
        rows = [row for row in self.view.shown if row in self.rows]
        self._edit(self.view.isolate(rows[0], rows[-1]))

    def _pick_font(self, field: str, font: QFont) -> None:
        if font.family():
            self._change(**{field: font.family()})

    def _decorate(self, name: str, on: bool) -> None:
        """Glow and shadow are switched one by one, row by row."""
        view = self.view
        for row in self.rows:
            kinds = _kinds(view.look(row)) - {name} | ({name} if on else set())
            changes = {"decoration_kind": "both" if len(kinds) == 2 else kinds.pop() if kinds else "none"}
            if name == "glow" and on:
                look = view.look(row)
                if look.glow_concentration_level < 0:
                    changes["glow_concentration_level"] = 0
                if not look.glow_radius_px:
                    changes["glow_radius_px"] = 2
            view = view.change({row}, **changes)
        self._edit(view)

    def _pick_scheme(self, name) -> None:
        view, title = self.view, self.view.title
        if name == "\0":
            return
        if view.all(self.rows):
            # Rows with one role follow the title again. Single characters keep theirs.
            uniform = [row for row in range(view.count) if view.role(row)]
            assigned = assign_role_to_title_rows(replace(title, scheme_name=name), uniform, "")
            title = assigned.title if assigned is not None else replace(title, scheme_name=name)
        else:
            assigned = assign_role_to_title_rows(title, sorted(self.rows), name)
            title = assigned.title if assigned is not None else title
        self._edit(view.follow(view.style, title, view.track, view.size))

    # ------------------------------------------------------------------ colors

    def _set_color(self, field: str, color: str) -> None:
        self._change(**{field: PaintFill(color=color)})

    def _choose_color(self, field: str) -> None:
        color = _select_color(editing_color(self.colors[field].color), self, t("选择颜色"))
        if color.isValid():
            self._set_color(field, selected_color_value(color))

    def _pick_from_screen(self, field: str) -> None:
        if self._picker is not None:
            self._picker.cancel()
        button = self.colors[field]
        before = button.color
        picker = self._picker = ScreenColorPicker()

        def done() -> None:
            if self._picker is picker:
                self._picker = None
            if button.color != before:
                self.show_rows(self.view, self.rows)

        picker.colorHovered.connect(lambda color: button.set_color(selected_color_value(QColor(color))))
        picker.colorPicked.connect(lambda color: self._set_color(field, selected_color_value(QColor(color))))
        picker.finished.connect(done)
        picker.start()

    def _begin_entry(self) -> None:
        self._before_entry = self.view

    def _end_entry(self) -> None:
        self._before_entry = None

    def _cancel_entry(self) -> None:
        """Escape also takes back that the rows have a color of their own."""
        before, self._before_entry = self._before_entry, None
        if before is not None and before.title != self.view.title:
            self._edit(before)

    # ------------------------------------------------------------------ display

    def show_rows(self, view: TitleRows, rows: set[int]) -> None:
        self.view, self.rows = view, set(rows)
        order = [row for row in view.shown if row in rows]
        self._show_place(view, order)
        looks = [view.look(row) for row in order]
        items = [view.item(row) for row in order]
        self._show_font(looks)
        self._show_colors(view, order, looks)
        own = {name for name in (*_FONT_FIELDS, *_COLOR_FIELDS) if any(getattr(item, name) is not None for item in items)}
        for line in self._lines:
            line.show_own(bool(own & set(line.fields)))
        self.reset_font.setVisible(bool(own & set(_FONT_FIELDS)))
        self.reset_colors.setVisible(bool(own & set(_COLOR_FIELDS)))

    def _show_place(self, view, order) -> None:
        first = order[0]
        group = view.one_group(self.rows)
        inside = len({view.group(row).start for row in order}) == 1
        place = view.place(first)
        together = view.together(self.rows)
        self.corner.setVisible(together)
        self.apart.setVisible(not together)
        self.corner.set_spot(place.line_y_position if inside else None, placement.horizontal(place))
        spots = [view.spot(row) for row in order]
        self.align.show_value(_common(spot[0] for spot in spots))
        side = placement.horizontal(place)
        bind(self._x_label.setText, "左右偏移" if group is None or side == "center" else "左右边距")
        bind(self._y_label.setText, "上下偏移" if group is None or place.line_y_position == "center" else "上下边距")
        for axis, spin in (("x", self.x), ("y", self.y)):
            spin.show_values([view.distance(self.rows, axis)] if group is not None
                             else [getattr(view.item(row), f"offset_{axis}") for row in order])
        self.size.show_values([view.title.scale_pct] if view.all(self.rows) else [view.item(row).scale_pct for row in order])
        whole = bool(view.whole(self.rows)) and all(done for _, _, done in view.runs(self.rows))
        bind(self._gap_label.setText, "行距" if whole else "与上一行间距")
        bind(self.gap.setAccessibleName, "行距" if whole else "与上一行间距")
        self.gap.show_values(view.gaps(self.rows))
        for field, shown in ((self.x_field, inside), (self.y_field, inside), (self.gap_field, view.spaced(self.rows))):
            field.setVisible(shown)
        self.grid.refresh_layout()
        self.split.setVisible(together and group is None)
        self.join.setVisible(group is not None and group.start > 0)

    def _show_font(self, looks) -> None:
        for field, combo in self.fonts.items():
            family = _common(getattr(look, field) or look.font_family for look in looks)
            with QSignalBlocker(combo):
                if family is None:
                    _choose(combo, -1)
                elif combo.currentIndex() < 0 or combo.currentText() != family:
                    combo.setCurrentFont(QFont(family))
        weight = _common(look.font_weight for look in looks)
        with QSignalBlocker(self.weight):
            self.weight.clear()
            for value, label in self._weights(looks[0].font_family):
                self.weight.addItem(label, value)
            if weight is not None and self.weight.findData(weight) < 0:
                self.weight.addItem(str(weight), weight)
            _choose(self.weight, -1 if weight is None else self.weight.findData(weight))
        self.spacing.show_values(look.letter_spacing_px for look in looks)
        self.italic.setChecked(all(look.italic for look in looks))

    def _show_colors(self, view, order, looks) -> None:
        names = [name for name in view.style.custom_style_schemes if name != TITLE_SCHEME_NAME]
        every = view.all(self.rows)
        with QSignalBlocker(self.scheme):
            self.scheme.clear()
            if every:
                add_choice(self.scheme, "内置「标题」", None)
            else:
                add_choice(self.scheme, "和标题一致", "")
            for name in names:
                self.scheme.addItem(name, name)
            if every:
                self.scheme.setCurrentIndex(max(0, self.scheme.findData(view.title.scheme_name)))
            else:
                used = {label or "" for row in order for label in
                        (view.title.char_role_labels[row] if row < len(view.title.char_role_labels) else [])} or {""}
                if len(used) > 1:
                    add_choice(self.scheme, "各行不同" if len(order) > 1 else "逐字不同", "\0")
                    self.scheme.setCurrentIndex(self.scheme.count() - 1)
                else:
                    self.scheme.setCurrentIndex(max(0, self.scheme.findData(used.pop())))
        for field, button in self.colors.items():
            fill = next((fill for look in looks if (fill := getattr(look, field) or look.shadow) is not None), PaintFill())
            if button.color != (color := _color_of(fill)):
                button.set_color(color)
        for field, spin in self.numbers.items():
            spin.show_values(getattr(look, field) for look in looks)
        glow = all("glow" in _kinds(look) for look in looks)
        shadow = all("shadow" in _kinds(look) for look in looks)
        self.glow.setChecked(glow)
        self.shadow.setChecked(shadow)
        strength = _common(max(look.glow_concentration_level, 0) for look in looks)
        with QSignalBlocker(self.strength):
            _choose(self.strength, -1 if strength is None else self.strength.findData(strength))
        for lines, shown in ((self.glow_lines, glow), (self.shadow_lines, shadow)):
            for line in lines:
                line.setVisible(shown)


def _kinds(look) -> set[str]:
    """Which of glow and shadow are drawn."""
    kinds = {"both": {"glow", "shadow"}, "none": set()}.get(look.decoration_kind, {look.decoration_kind})
    return kinds - {"glow"} if look.glow_concentration_level < 0 else kinds


def _color_of(fill: PaintFill) -> str:
    """One color that stands for the fill."""
    if fill.mode.startswith("gradient"):
        return fill.gradient_stops[0][1] if fill.gradient_stops else fill.start_color
    return fill.split_top_color if fill.mode.startswith("split") else fill.color


__all__ = ["RowSettings"]
