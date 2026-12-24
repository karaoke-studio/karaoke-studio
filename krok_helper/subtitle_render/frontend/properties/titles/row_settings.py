"""Place and color scheme of the selected title rows. Every edit makes a new ``TitleRows``."""
from __future__ import annotations

from dataclasses import replace

from PyQt6.QtCore import QPoint, QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import Action, RoundMenu

from ....domain.models import TITLE_SCALE_RANGE, TITLE_SCHEME_NAME, assign_role_to_title_rows
from ...widgets.theme import palette, themed
from ..controls.inputs import NoWheelSpinBox, WheelFocusedComboBox
from ..controls.layout import _ALIGN_SEGMENT_OPTIONS, _GlyphSegment, compact_property_control
from ..controls.layout import ResponsiveFieldGrid, plain_property_card, property_field
from ..controls.widgets import style_pills
from ..layout_edit import LIMIT
from ..text import add_choice, bind, caption, t
from . import placement
from .rows import ROW_SCALE_RANGE, TitleRows
from .settings import CornerPicker, Group, small_button


def _common(values):
    """The value all rows share, or ``None``."""
    values = list(values)
    return values[0] if all(value == values[0] for value in values) else None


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


class RowSettings(QWidget):
    edited = pyqtSignal(object)  # ``TitleRows``
    charactersRequested = pyqtSignal(int)  # Choose roles for the characters of this row.

    def __init__(self, parent=None):
        super().__init__(parent)
        self.view: TitleRows | None = None
        self.rows: set[int] = set()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 12, 0)  # The scroll bar lies over the right edge.
        root.setSpacing(10)
        for build in (self._build_place, self._build_look):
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
        self.spacing = MixedSpin(-1000, 1000, " px")
        self.x_field, self.y_field, self.size_field, self.spacing_field, self.gap_field = (
            property_field(name, spin, parent=self.grid)
            for name, spin in (("左右边距", self.x), ("上下边距", self.y), ("大小", self.size), ("字间距", self.spacing),
                               ("行距", self.gap)))
        for field in (self.x_field, self.y_field, self.size_field, self.spacing_field, self.gap_field):
            self.grid.add_widget(field)
        self._x_label, self._y_label, self._gap_label = (
            field.findChild(QLabel) for field in (self.x_field, self.y_field, self.gap_field))
        bind(self.size.setAccessibleName, "大小")
        bind(self.spacing.setAccessibleName, "字间距")
        self.x.entered.connect(lambda v: self._edit(self.view.set_distance(self.rows, "x", v)))
        self.y.entered.connect(lambda v: self._edit(self.view.set_distance(self.rows, "y", v)))
        self.gap.entered.connect(lambda v: self._edit(self.view.set_gap(self.rows, v)))
        self.size.entered.connect(lambda v: self._edit(self.view.set_scale(self.rows, v)))
        self.spacing.entered.connect(lambda v: self._edit(self.view.set_spacing(self.rows, v)))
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

    def _build_look(self, card) -> QWidget:
        """Fonts and colors come from the schemes, which are edited on the font page."""
        group = Group("样式", card)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.scheme = WheelFocusedComboBox(group)
        compact_property_control(self.scheme)
        bind(self.scheme.setAccessibleName, "配色方案")
        bind(self.scheme.setToolTip, "标题的字体、颜色和描边，和角色页是同一份列表。")
        self.scheme.currentIndexChanged.connect(lambda _: self._pick_scheme(self.scheme.currentData()))
        row.addWidget(self.scheme, 1)
        self.characters = small_button("逐字样式…", self._ask_characters, group)
        self.characters.setFixedHeight(32)
        row.addWidget(self.characters)
        group.body.addLayout(row)
        style_pills(group)
        return group

    # ------------------------------------------------------------------ edits

    def _edit(self, view: TitleRows) -> None:
        self.edited.emit(view)

    def _split(self) -> None:
        rows = [row for row in self.view.shown if row in self.rows]
        self._edit(self.view.isolate(rows[0], rows[-1]))

    def _written(self) -> list[int]:
        """The selected rows with characters to choose from."""
        return [row for row in self.view.shown if row in self.rows and self.view.texts[row].strip()]

    def _ask_characters(self) -> None:
        """That window shows one row, so several selected rows are offered in a menu."""
        rows = self._written()
        if len(rows) == 1:
            self.charactersRequested.emit(rows[0])
            return
        menu = self._menu = RoundMenu(parent=self)
        for row in rows:
            text = t("第 {row} 行：{text}", row=row + 1, text=self.view.texts[row].strip())
            menu.addAction(Action(text, triggered=lambda _=False, picked=row: self.charactersRequested.emit(picked)))
        menu.exec(self.characters.mapToGlobal(QPoint(0, self.characters.height())))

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

    # ------------------------------------------------------------------ display

    def show_rows(self, view: TitleRows, rows: set[int]) -> None:
        self.view, self.rows = view, set(rows)
        order = [row for row in view.shown if row in rows]
        self._show_place(view, order)
        self._show_scheme(view, order)
        self.characters.setVisible(bool(self._written()))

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
        self.spacing.show_values(view.spacings(self.rows))
        whole = bool(view.whole(self.rows)) and all(done for _, _, done in view.runs(self.rows))
        bind(self._gap_label.setText, "行距" if whole else "与上一行间距")
        bind(self.gap.setAccessibleName, "行距" if whole else "与上一行间距")
        self.gap.show_values(view.gaps(self.rows))
        for field, shown in ((self.x_field, inside), (self.y_field, inside), (self.gap_field, view.spaced(self.rows))):
            field.setVisible(shown)
        self.grid.refresh_layout()
        self.split.setVisible(together and group is None)
        self.join.setVisible(group is not None and group.start > 0)

    def _show_scheme(self, view, order) -> None:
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
                shown, mixed = view.title.scheme_name, any(view.role(row) for row in order)
            else:
                used = {label or "" for row in order for label in
                        (view.title.char_role_labels[row] if row < len(view.title.char_role_labels) else [])} or {""}
                shown, mixed = used.pop(), bool(used)
            if mixed:
                add_choice(self.scheme, "各行不同" if len(order) > 1 else "逐字不同", "\0")
                self.scheme.setCurrentIndex(self.scheme.count() - 1)
            else:
                self.scheme.setCurrentIndex(max(0, self.scheme.findData(shown)))


__all__ = ["RowSettings"]
