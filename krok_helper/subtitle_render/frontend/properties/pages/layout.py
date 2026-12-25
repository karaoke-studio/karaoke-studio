"""Layout-property page construction isolated from the property panel host."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import CheckBox, PushButton

from krok_helper.ui_kit import ElidedLabel

from krok_helper.subtitle_render.frontend.properties.controls.inputs import WheelFocusedComboBox
from krok_helper.subtitle_render.frontend.properties.controls.layout import (
    _ALIGN_SEGMENT_OPTIONS,
    _POSITION_SEGMENT_OPTIONS,
    ResponsiveFieldGrid,
    compact_property_control,
    inline_property_section,
    property_field,
    property_section,
)
from krok_helper.subtitle_render.frontend.properties.controls.timing_help import (
    install_timing_help_hover,
)
from krok_helper.subtitle_render.frontend.properties.controls.widgets import subgroup_label
from krok_helper.subtitle_render.frontend.properties.pages.timing import timing_spin
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from ..text import add_choice, bind, caption


VIEWPORT_ALIGNMENT_OPTIONS = (
    ("左上", "top_left"),
    ("中上", "top_center"),
    ("右上", "top_right"),
    ("左中", "center_left"),
    ("居中", "center"),
    ("右中", "center_right"),
    ("左下", "bottom_left"),
    ("中下", "bottom_center"),
    ("右下", "bottom_right"),
)

LAYOUT_SIZE_MAX_PX = 16_384


def _group(parent: QWidget) -> tuple[QWidget, QVBoxLayout]:
    group = QWidget(parent)
    layout = QVBoxLayout(group)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    return group, layout


def _hint(parent: QWidget) -> QLabel:
    label = QLabel(parent)
    label.setWordWrap(True)
    themed(label, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
    return label


class LayoutPropertyPageBuilder:
    """Build layout controls while mutations remain with the panel host.

    The first card edits the current layout. Everything in the second card
    applies to the whole project, whichever layout is selected.
    """

    def __init__(
        self,
        host: Any,
        *,
        spin_factory: Callable[..., Any] = timing_spin,
        plain_card_factory: Callable[..., Any] | None = None,
        glyph_segment_factory: Callable[..., Any] | None = None,
        layout_stage_factory: Callable[..., Any] | None = None,
        layout_inspector_factory: Callable[..., Any] | None = None,
        layout_board_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._host = host
        self._spin_factory = spin_factory
        self._plain_card_factory = plain_card_factory
        self._glyph_segment_factory = glyph_segment_factory
        self._layout_stage_factory = layout_stage_factory
        self._layout_inspector_factory = layout_inspector_factory
        self._layout_board_factory = layout_board_factory

    # ---------------------------------------------------------- current layout

    def make_layout_section(self) -> QFrame:
        host = self._host
        section, layout = self._plain_card_factory()
        host._layout_section = section
        navigation = host._make_layout_navigation(section)
        assignment_actions = host._make_layout_assignment_actions(section)
        host._layout_stage = self._layout_stage_factory(section)
        host._layout_inspector = self._layout_inspector_factory(
            self._make_whole_group(section),
            self._make_row_group(section),
            self._make_ruby_group(section),
            section,
        )
        host._layout_board = self._layout_board_factory(
            navigation, assignment_actions, host._layout_stage, host._layout_inspector, section,
        )
        layout.addWidget(host._layout_board)
        return section

    def _size_spin(self, slot: Callable[[int], None], tooltip: str) -> Any:
        spin = self._spin_factory(-LAYOUT_SIZE_MAX_PX, LAYOUT_SIZE_MAX_PX, suffix=" px")
        bind(spin.setToolTip, tooltip)
        spin.valueChanged.connect(slot)
        return spin

    def _make_whole_group(self, parent: QWidget) -> QWidget:
        """What applies to every row: position, margins, row spacing and characters."""
        host = self._host
        group, layout = _group(parent)
        host._layout_whole_group = group
        grid = host._layout_whole_grid = ResponsiveFieldGrid(group, min_column_width=130, max_columns=4)

        host._line_position_seg = self._glyph_segment_factory(_POSITION_SEGMENT_OPTIONS, group)
        host._line_position_seg.setValue("bottom")
        host._line_position_seg.valueChanged.connect(host._on_line_position_changed)
        bind(host._line_position_seg.setToolTip, "字幕行整体锚定在画面的顶部 / 居中 / 底部；决定「上/下余白」相对哪条边"
            "测量（N3 行位置）。")
        grid.add_field("上下配置", host._line_position_seg)

        host._line_margin_spin = self._size_spin(
            lambda value: host._update_layout_field(line_y_margin_px=value),
            "顶部锚定 = 画面上端到最上行的余白；底部锚定 = 画面下端到最下行的"
            "余白；居中时忽略（N3 上/下余白）。")
        host._vertical_margin_field = QWidget(group)
        column = QVBoxLayout(host._vertical_margin_field)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        host._vertical_margin_label = caption(QLabel("下余白", host._vertical_margin_field))
        themed(host._vertical_margin_label, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        column.addWidget(host._vertical_margin_label)
        column.addWidget(host._line_margin_spin)
        grid.add_widget(host._vertical_margin_field)

        host._horizontal_margin_spin = self._size_spin(
            host._on_horizontal_margin_changed,
            "左右余白（N3 左右余白）：左对齐行的左缘贴此值，右对齐行的右缘贴"
            "「画面宽 − 此值」。")
        grid.add_field("左右余白", host._horizontal_margin_spin)

        host._line_gap_spin = self._size_spin(
            lambda value: host._update_layout_field(line_gap_px=value),
            "相邻两行主文字行盒之间的间距（N3 行間），可为负让行盒重叠；"
            "不包含注音高度。")
        grid.add_field("行间距", host._line_gap_spin)

        host._smart_horizontal_combo = WheelFocusedComboBox(group)
        compact_property_control(host._smart_horizontal_combo)
        for label, value in (
            ("左右余白对齐", "equal_margins"),
            ("中心位置对齐", "center_position"),
            ("不调整", "none"),
        ):
            add_choice(host._smart_horizontal_combo, label, value)
        bind(host._smart_horizontal_combo.setToolTip,
            "智能水平配置：短行自动向画面中央收拢。左右余白对齐 = "
            "按页整体判断（N3 默认）；中心位置对齐 = 逐行判断；"
            "不调整 = 行永远贴左右边距，同时关闭单行页居中。"
        )
        host._smart_horizontal_combo.currentIndexChanged.connect(
            lambda _index: host._update_layout_field(smart_horizontal=host._smart_horizontal_combo.currentData())
        )
        grid.add_field("智能水平", host._smart_horizontal_combo)

        host._layout_mode_combo = WheelFocusedComboBox(group)
        compact_property_control(host._layout_mode_combo)
        add_choice(host._layout_mode_combo, "规则布局", False)
        add_choice(host._layout_mode_combo, "自由布局", True)
        bind(host._layout_mode_combo.setToolTip, "规则布局共用行间距。切回规则布局会清除逐行 Y 偏移，可撤销。")
        host._layout_mode_combo.currentIndexChanged.connect(
            lambda _index: host._on_layout_mode_changed(host._layout_mode_combo.currentData())
        )
        grid.add_field("行排列", host._layout_mode_combo)
        layout.addWidget(grid)

        host._force_top_bottom_check = caption(CheckBox("强制顶底(N3)", group))
        bind(host._force_top_bottom_check.setToolTip, "单行底部页的 N3 行位机制：先把孤行强制到最下行，与上一页同位行"
            "冲突时再上移一行。关闭时孤行直接显示在天然行位（T1）。")
        host._force_top_bottom_check.toggled.connect(
            lambda checked: host._update_layout_field(force_top_bottom_n3=checked)
        )
        layout.addWidget(host._force_top_bottom_check)
        layout.addWidget(self._make_character_group(group))

        host._layout_help_hover_filters = {
            "force_top_bottom_n3": install_timing_help_hover(
                host._force_top_bottom_check,
                "force_top_bottom_n3",
            ),
            "allow_biting": install_timing_help_hover(
                host._allow_biting_check,
                "allow_biting",
            ),
        }
        return group

    def _make_character_group(self, parent: QWidget) -> QWidget:
        host = self._host
        group, layout = _group(parent)
        host._layout_character_group = group
        layout.addWidget(subgroup_label("字符"))
        grid = ResponsiveFieldGrid(group, min_column_width=130, max_columns=4)
        host._letter_spacing_spin = self._size_spin(
            lambda value: host._update_layout_field(letter_spacing_px=value),
            "同一行内相邻字形之间的额外间距（N3 字間），可为负让文字收紧；"
            "默认 7px 来自 N3。")
        grid.add_field("字间距", host._letter_spacing_spin)
        host._space_width_spin = self._spin_factory(10, 100, suffix=" %")
        bind(host._space_width_spin.setToolTip,
            "半角空格的渲染宽度相对原字体的百分比；日文歌词里的英文词间距用它微调。")
        host._space_width_spin.valueChanged.connect(
            lambda value: host._update_layout_field(space_width_percent=value)
        )
        grid.add_field("空格宽度", host._space_width_spin)
        layout.addWidget(grid)
        host._allow_biting_check = caption(CheckBox("启用文字咬合", group))
        bind(host._allow_biting_check.setToolTip, "允许斜体和部分标点使用负字形边距，效果更接近 NicokaraMaker3。")
        host._allow_biting_check.toggled.connect(
            lambda checked: host._update_layout_field(allow_biting=checked)
        )
        layout.addWidget(host._allow_biting_check)
        return group

    def _make_row_group(self, parent: QWidget) -> QWidget:
        """What applies to the row selected on the canvas."""
        host = self._host
        group, layout = _group(parent)
        host._layout_row_group = group
        grid = host._row_grid = ResponsiveFieldGrid(group, min_column_width=130, max_columns=4)
        host._row_align_seg = self._glyph_segment_factory(_ALIGN_SEGMENT_OPTIONS, group)
        host._row_align_seg.valueChanged.connect(host._on_row_align_changed)
        host._row_x_spin = self._size_spin(
            lambda value: host._on_row_offset_changed("line_offsets_x", value),
            "此行额外水平偏移：正值向右，负值向左。")
        host._row_y_spin = self._size_spin(
            lambda value: host._on_row_offset_changed("line_offsets_y", value),
            "此行额外垂直偏移：正值向下，负值向上。")
        host._row_align_field = property_field("对齐", host._row_align_seg, parent=grid)
        host._row_y_field = property_field("垂直偏移", host._row_y_spin, parent=grid)
        grid.add_widget(host._row_align_field)
        grid.add_field("水平偏移", host._row_x_spin)
        grid.add_widget(host._row_y_field)
        layout.addWidget(grid)
        host._row_distance = _hint(group)
        layout.addWidget(host._row_distance)
        host._row_hint = _hint(group)
        layout.addWidget(host._row_hint)
        host._row_delete_button = caption(PushButton("删除此行", group))
        host._row_delete_button.setMinimumHeight(30)
        host._row_delete_button.clicked.connect(lambda _checked=False: host._on_delete_layout_row())
        layout.addWidget(host._row_delete_button, 0, Qt.AlignmentFlag.AlignLeft)
        return group

    def _make_ruby_group(self, parent: QWidget) -> QWidget:
        host = self._host
        group, layout = _group(parent)
        host._layout_ruby_group = group
        grid = ResponsiveFieldGrid(group, min_column_width=130, max_columns=4)

        host._ruby_gap_spin = self._spin_factory(
            -LAYOUT_SIZE_MAX_PX,
            LAYOUT_SIZE_MAX_PX,
            suffix=" px",
        )
        bind(host._ruby_gap_spin.setToolTip, "注音行与对应正文之间的垂直距离（N3 ルビ余白），可为负让注音压进正文。")
        host._ruby_gap_spin.valueChanged.connect(
            lambda value: host._update_layout_field(ruby_gap_px=value)
        )
        grid.add_field("与正文间距", host._ruby_gap_spin)

        host._ruby_interval_spin = self._spin_factory(
            -LAYOUT_SIZE_MAX_PX,
            LAYOUT_SIZE_MAX_PX,
            suffix=" px",
        )
        bind(host._ruby_interval_spin.setToolTip, "注音字符之间的最小间距（N3 ルビ間隔），可为负让注音字符收紧。\n"
            "注意这是「下限」：注音比正文窄、均等分布摊出的间距大于此值时，"
            "调整它看不到变化；对超出正文宽度的长注音效果最明显。\n"
            "非负时会自动保证相邻注音的描边（含二重描边）不互相叠压；\n"
            "设为负值表示主动压紧，不再自动避让（可能出现叠压）。")
        host._ruby_interval_spin.valueChanged.connect(
            lambda value: host._update_layout_field(ruby_interval_px=value)
        )
        grid.add_field("字间距", host._ruby_interval_spin)

        host._ruby_alignment_combo = WheelFocusedComboBox(group)
        compact_property_control(host._ruby_alignment_combo)
        for label, value in (
            ("自动", "auto"),
            ("居中", "center"),
            ("均等分布", "equal_space"),
        ):
            add_choice(host._ruby_alignment_combo, label, value)
        bind(host._ruby_alignment_combo.setToolTip, "注音相对正文范围的排布（N3 ルビ配置）：自动 = 正文或注音全为英数时居中、"
            "否则均等分布。")
        host._ruby_alignment_combo.currentIndexChanged.connect(
            lambda _index: host._update_layout_field(
                ruby_alignment=host._ruby_alignment_combo.currentData()
            )
        )
        grid.add_field("排布", host._ruby_alignment_combo)
        layout.addWidget(grid)
        host._lower_ruby_hint = _hint(group)
        bind(host._lower_ruby_hint.setText, "下层注音对所有布局生效，在布局页的「整个工程」里设置。")
        layout.addWidget(host._lower_ruby_hint)
        return group

    # ----------------------------------------------------------- whole project

    def make_project_section(self) -> QFrame:
        """Rarely changed settings that apply to every layout; collapsed at first."""
        host = self._host
        section, layout = property_section("整个工程")
        host._layout_project_section = section
        bind(section.set_collapsed_summary, "书写方向、行宽、下层注音和视图，对所有布局生效")
        layout.addWidget(self._make_direction_grid(section))
        layout.addWidget(self._make_lower_ruby_group(section))
        layout.addWidget(self._make_viewport_group(section))
        section.set_expanded(False)
        return section

    def _make_direction_grid(self, section: QWidget) -> QWidget:
        host = self._host
        # One column on a narrow panel, where these captions do not fit side by side.
        grid = ResponsiveFieldGrid(section, min_column_width=200, max_columns=3)
        host._include_ruby_in_line_width_check = caption(CheckBox("行宽包含注音", grid))
        bind(host._include_ruby_in_line_width_check.setToolTip,
             "横排时，根据正文、上方注音和下方注音的可见边缘（含描边）对齐整行。此设置适用于工程内的所有布局。")
        host._include_ruby_in_line_width_check.toggled.connect(
            lambda checked: host._update_style(_force_global=True, include_ruby_in_line_width=checked)
        )
        grid.add_widget(host._include_ruby_in_line_width_check)

        host._rtl_check = caption(CheckBox("从右到左", grid))
        bind(host._rtl_check.setToolTip, "整行文字从右向左书写；与「竖排」叠加时为日式竖排（列从右向左推进）。")
        host._rtl_check.toggled.connect(lambda checked: host._update_style(right_to_left=checked))
        grid.add_widget(host._rtl_check)

        host._vertical_check = caption(CheckBox("竖排", grid))
        bind(host._vertical_check.setToolTip, "竖排尚未完善，已不再提供开启；取消勾选后恢复横排，且不能再次开启。")

        def vertical_toggled(checked: bool) -> None:
            host._update_style(vertical=checked)
            # Vertical layout is closed to new use: the box only shows while a
            # project still carries it, so it can be turned off but not back on.
            if not checked:
                host._vertical_check.setVisible(False)

        host._vertical_check.toggled.connect(vertical_toggled)
        host._vertical_check.setVisible(False)
        grid.add_widget(host._vertical_check)
        return grid

    def _make_lower_source(self, parent: QWidget) -> QWidget:
        group, layout = _group(parent)
        self.source_combo = WheelFocusedComboBox(group)
        compact_property_control(self.source_combo)
        add_choice(self.source_combo, "自动罗马音", "romaji")
        add_choice(self.source_combo, "另一份 SUG", "sug")
        bind(self.source_combo.setAccessibleName, "注音来源")
        bind(self.source_combo.setToolTip,
             "自动罗马音沿用打轴模块的设置。另一份 SUG 按行号和字的位置提供注音，空行也计入行号。走字时间跟随主字幕。")
        self.source_combo.currentIndexChanged.connect(
            lambda _: self._host.lowerRubySourceRequested.emit(self.source_combo.currentData()))
        layout.addWidget(property_field("注音来源", self.source_combo, parent=group))

        file_row = QHBoxLayout()
        self.source_name = ElidedLabel(parent=group)
        self.source_name.setTextFormat(Qt.TextFormat.PlainText)
        self.replace_button = caption(PushButton("更换…", group))
        self.replace_button.clicked.connect(lambda: self._host.lowerRubySourceRequested.emit("sug"))
        file_row.addWidget(self.source_name, 1)
        file_row.addWidget(self.replace_button)
        layout.addLayout(file_row)
        self.source_status = _hint(group)
        layout.addWidget(self.source_status)
        self.set_lower_source(None, False, 0)
        return group

    def set_lower_source(self, path: Path | None, unavailable: bool, mismatch_count: int) -> None:
        with QSignalBlocker(self.source_combo):
            self.source_combo.setCurrentIndex(self.source_combo.findData("sug" if path else "romaji"))
        info = path, unavailable, mismatch_count
        if getattr(self, "_source_info", None) == info:
            return
        self._source_info = info
        self.source_name.setVisible(path is not None)
        self.source_name.setText(path.name if path else "")
        self.source_name.setToolTip(str(path) if path else "")
        self.replace_button.setVisible(path is not None)
        self.source_status.setVisible(unavailable or mismatch_count > 0)
        if unavailable:
            bind(self.source_status.setText, "无法读取 SUG 文件，请检查路径或更换文件。")
        elif mismatch_count:
            bind(self.source_status.setText, "有 {count} 行正文不同，未显示下层注音", count=mismatch_count)

    def _make_lower_ruby_group(self, parent: QWidget) -> QWidget:
        host = self._host
        section, layout = inline_property_section("下层注音", parent)
        host._lower_ruby_enabled_check = caption(CheckBox("显示下层注音", section))
        bind(host._lower_ruby_enabled_check.setToolTip, "竖排或反向走字的行不显示下层注音。")
        host._lower_ruby_enabled_check.toggled.connect(
            lambda checked: host._update_style(_force_global=True, lower_ruby_enabled=checked)
        )
        host._lower_ruby_follow_check = caption(CheckBox("下层样式跟随上层注音", section))
        host._lower_ruby_follow_check.toggled.connect(
            lambda checked: host._update_style(_force_global=True, lower_ruby_follow_upper=checked)
        )
        host._lower_ruby_gap_spin = timing_spin(-200, 500)
        host._lower_ruby_gap_spin.valueChanged.connect(
            lambda value: host._update_style(_force_global=True, lower_ruby_gap_px=value)
        )
        host._lower_ruby_interval_spin = self._spin_factory(
            -LAYOUT_SIZE_MAX_PX, LAYOUT_SIZE_MAX_PX, suffix=" px",
        )
        bind(host._lower_ruby_interval_spin.setToolTip, "下层注音的最小字间距，独立于上层注音。负值允许文字重叠，非负值会为描边留出空间。")
        host._lower_ruby_interval_spin.valueChanged.connect(
            lambda value: host._update_style(_force_global=True, lower_ruby_interval_px=value)
        )
        host._lower_ruby_style_button = caption(PushButton("编辑下层注音样式", section))
        host._lower_ruby_style_button.clicked.connect(lambda: host._edit_lower_ruby_style())
        layout.addWidget(host._lower_ruby_enabled_check)
        host._lower_source_group = self._make_lower_source(section)
        layout.addWidget(host._lower_source_group)
        layout.addWidget(host._lower_ruby_follow_check)
        grid = ResponsiveFieldGrid(section, min_column_width=130, max_columns=4)
        grid.add_field("下层与正文间距", host._lower_ruby_gap_spin)
        grid.add_field("下层字间距", host._lower_ruby_interval_spin)
        layout.addWidget(grid)
        layout.addWidget(host._lower_ruby_style_button, 0, Qt.AlignmentFlag.AlignLeft)
        return section

    def _make_viewport_group(self, parent: QWidget) -> QWidget:
        host = self._host
        section, layout = inline_property_section("视图", parent)
        host._viewport_align_combo = WheelFocusedComboBox(section)
        compact_property_control(host._viewport_align_combo)
        for label, value in VIEWPORT_ALIGNMENT_OPTIONS:
            add_choice(host._viewport_align_combo, label, value)
        bind(host._viewport_align_combo.setToolTip, "整幅字幕层在画面中的锚点位置；「位置 X/Y」「缩放」「旋转」"
            "都相对这个锚点生效。")
        host._viewport_align_combo.currentIndexChanged.connect(
            lambda _index: host._update_style(
                viewport_align=host._viewport_align_combo.currentData()
            )
        )

        grid = ResponsiveFieldGrid(section, min_column_width=110, max_columns=5)
        grid.add_field("对齐", host._viewport_align_combo)
        self._add_spin(grid, "_viewport_x_spin", "位置 X", -4000, 4000, "viewport_offset_x", suffix=" px", tooltip="字幕层相对锚点的水平偏移，正值为向右。")
        self._add_spin(grid, "_viewport_y_spin", "位置 Y", -4000, 4000, "viewport_offset_y", suffix=" px", tooltip="字幕层相对锚点的垂直偏移，正值为向下。")
        self._add_spin(grid, "_viewport_scale_spin", "缩放", 10, 400, "viewport_scale_pct", suffix=" %", tooltip="整幅字幕层的等比缩放，100 % 为原始大小。")
        self._add_spin(grid, "_viewport_rotation_spin", "旋转", -180, 180, "viewport_rotation_deg", suffix=" °", tooltip="整幅字幕层绕锚点的旋转角度。")
        layout.addWidget(grid)
        return section

    def _add_spin(
        self,
        grid: ResponsiveFieldGrid,
        attribute: str,
        label: str,
        minimum: int,
        maximum: int,
        model_field: str,
        *,
        suffix: str = "",
        tooltip: str = "",
    ) -> None:
        host = self._host
        spin = self._spin_factory(minimum, maximum, suffix=suffix)
        setattr(host, attribute, spin)
        if tooltip:
            bind(spin.setToolTip, tooltip)
        spin.valueChanged.connect(
            lambda value, field=model_field: host._update_style(**{field: value})
        )
        grid.add_field(label, spin)
