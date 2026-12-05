"""Layout-property page construction isolated from the property panel host."""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CheckBox, PushButton

from krok_helper.subtitle_render.frontend.properties.controls.inputs import WheelFocusedComboBox
from krok_helper.subtitle_render.frontend.properties.controls.layout import (
    ResponsiveFieldGrid,
    compact_property_control,
    inline_property_section,
    property_field,
    property_section,
)
from krok_helper.subtitle_render.frontend.properties.controls.timing_help import (
    install_timing_help_hover,
)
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
POSITION_SEGMENT_OPTIONS = (
    ("top", "pos_top", "顶部"),
    ("center", "pos_middle", "居中"),
    ("bottom", "pos_bottom", "底部"),
)


class LayoutPropertyPageBuilder:
    """Build layout controls while mutations remain with the panel host."""

    def __init__(
        self,
        host: Any,
        *,
        spin_factory: Callable[..., Any] = timing_spin,
        plain_card_factory: Callable[..., Any] | None = None,
        glyph_segment_factory: Callable[..., Any] | None = None,
        layout_schematic_factory: Callable[..., Any] | None = None,
        schematic_board_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._host = host
        self._spin_factory = spin_factory
        self._plain_card_factory = plain_card_factory
        self._glyph_segment_factory = glyph_segment_factory
        self._layout_schematic_factory = layout_schematic_factory
        self._schematic_board_factory = schematic_board_factory

    def make_viewport_section(self) -> QFrame:
        host = self._host
        section, layout = property_section("视图")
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

    def make_vertical_section(self) -> QFrame:
        host = self._host
        section, layout = property_section("垂直与方向")
        host._line_gap_spin = self._spin_factory(
            -LAYOUT_SIZE_MAX_PX,
            LAYOUT_SIZE_MAX_PX,
            suffix=" px",
        )
        host._line_gap_spin.setFixedWidth(120)
        host._line_gap_spin.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        bind(host._line_gap_spin.setToolTip, "相邻两行主文字行盒之间的间距（N3 行間），可为负让行盒重叠；"
            "不包含注音高度。")
        host._line_gap_spin.valueChanged.connect(
            lambda value: host._update_layout_field(line_gap_px=value)
        )

        compact_row = QWidget(section)
        compact_layout = QHBoxLayout(compact_row)
        compact_layout.setContentsMargins(0, 0, 0, 0)
        compact_layout.setSpacing(12)
        compact_layout.addWidget(property_field("行间距", host._line_gap_spin), 0)

        host._vertical_check = caption(CheckBox("竖排", compact_row))
        bind(host._vertical_check.setToolTip, "竖排尚未完善，已不再提供开启；取消勾选后恢复横排，且不能再次开启。")

        def vertical_toggled(checked: bool) -> None:
            host._update_style(vertical=checked)
            # Vertical layout is closed to new use: the box only shows while a
            # project still carries it, so it can be turned off but not back on.
            if not checked:
                host._vertical_check.setVisible(False)

        host._vertical_check.toggled.connect(vertical_toggled)
        host._vertical_check.setVisible(False)
        compact_layout.addWidget(
            host._vertical_check,
            0,
            Qt.AlignmentFlag.AlignBottom,
        )
        host._rtl_check = caption(CheckBox("从右到左", compact_row))
        bind(host._rtl_check.setToolTip, "整行文字从右向左书写；与「竖排」叠加时为日式竖排（列从右向左推进）。")
        host._rtl_check.toggled.connect(
            lambda checked: host._update_style(right_to_left=checked)
        )
        compact_layout.addWidget(
            host._rtl_check,
            0,
            Qt.AlignmentFlag.AlignBottom,
        )

        compact_layout.addStretch(1)
        layout.addWidget(compact_row)
        return section

    def make_ruby_section(
        self,
        parent: QWidget | None = None,
        *,
        inline: bool = False,
    ) -> QWidget:
        host = self._host
        section, layout = (
            inline_property_section("注音", parent)
            if inline
            else property_section("注音")
        )
        grid = ResponsiveFieldGrid(section, min_column_width=90, max_columns=3)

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

        host._ruby_alignment_combo = WheelFocusedComboBox(section)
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
        host._include_ruby_in_line_width_check = caption(CheckBox("行宽包含注音", section))
        bind(host._include_ruby_in_line_width_check.setToolTip,
             "横排时，根据正文、上方注音和下方注音的可见边缘（含描边）对齐整行。此设置适用于工程内的所有布局。")
        host._include_ruby_in_line_width_check.toggled.connect(
            lambda checked: host._update_style(_force_global=True, include_ruby_in_line_width=checked)
        )
        layout.addWidget(host._include_ruby_in_line_width_check)
        host._lower_ruby_enabled_check = caption(CheckBox("生成下层罗马音注音", section))
        bind(host._lower_ruby_enabled_check.setToolTip, "横排字幕：根据已有注音及正文假名生成下层罗马音，沿用原有分组与走字时间。"
            "转换选项沿用打轴模块的自动注音设置。"
            "竖排暂不生成下层注音。")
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
        bind(host._lower_ruby_interval_spin.setToolTip, "下层罗马音字母之间的最小间距，独立于上层注音，可为负值。\n"
            "相邻罗马音组保留正文排版的实际字形间隔，包含字体留白与描边预留。\n"
            "非负时仍会补足描边净空；负值允许字母叠压。")
        host._lower_ruby_interval_spin.valueChanged.connect(
            lambda value: host._update_style(_force_global=True, lower_ruby_interval_px=value)
        )
        host._lower_ruby_style_button = caption(PushButton("编辑下层注音样式", section))
        host._lower_ruby_style_button.clicked.connect(lambda: host._edit_lower_ruby_style())
        layout.addWidget(host._lower_ruby_enabled_check)
        layout.addWidget(host._lower_ruby_follow_check)
        lower_grid = ResponsiveFieldGrid(section, min_column_width=120, max_columns=2)
        lower_grid.add_field("下层与正文间距", host._lower_ruby_gap_spin)
        lower_grid.add_field("罗马音字间距", host._lower_ruby_interval_spin)
        layout.addWidget(lower_grid)
        layout.addWidget(host._lower_ruby_style_button)
        return section

    def make_row_structure_section(self) -> QFrame:
        host = self._host
        if any(
            factory is None
            for factory in (
                self._plain_card_factory,
                self._glyph_segment_factory,
                self._layout_schematic_factory,
                self._schematic_board_factory,
            )
        ):
            raise RuntimeError("row-structure widget factories are required")

        section, layout = self._plain_card_factory()
        host._layout_section = section
        navigation = host._make_layout_navigation(section)
        assignment_actions = host._make_layout_assignment_actions(section)

        host._line_position_seg = self._glyph_segment_factory(
            POSITION_SEGMENT_OPTIONS,
            section,
        )
        host._line_position_seg.setValue("bottom")
        host._line_position_seg.valueChanged.connect(host._on_line_position_changed)
        bind(host._line_position_seg.setToolTip, "字幕行整体锚定在画面的顶部 / 居中 / 底部；决定「上/下余白」相对哪条边"
            "测量（N3 行位置）。")
        host._line_position_field = property_field(
            "上下配置",
            host._line_position_seg,
        )

        host._horizontal_margin_spin = self._spin_factory(
            -LAYOUT_SIZE_MAX_PX,
            LAYOUT_SIZE_MAX_PX,
            suffix=" px",
        )
        host._horizontal_margin_spin.setFixedWidth(120)
        host._horizontal_margin_spin.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        bind(host._horizontal_margin_spin.setToolTip, "左右余白（N3 左右余白）：左对齐行的左缘贴此值，右对齐行的右缘贴"
            "「画面宽 − 此值」。")
        host._horizontal_margin_spin.valueChanged.connect(
            host._on_horizontal_margin_changed
        )
        host._horizontal_margin_field = property_field(
            "左右余白",
            host._horizontal_margin_spin,
        )

        host._smart_horizontal_field = host._make_smart_horizontal_field(section)
        host._left_layout_controls = QWidget(section)
        host._left_layout_controls.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        left_controls_layout = QVBoxLayout(host._left_layout_controls)
        left_controls_layout.setContentsMargins(0, 0, 0, 0)
        left_controls_layout.setSpacing(8)
        left_controls_layout.addWidget(
            host._smart_horizontal_field,
            0,
            Qt.AlignmentFlag.AlignLeft,
        )
        left_controls_layout.addWidget(
            host._horizontal_margin_field,
            0,
            Qt.AlignmentFlag.AlignRight,
        )
        host._character_layout_group = host._make_character_layout_group(section)

        host._force_top_bottom_check = caption(CheckBox("强制顶底(N3)", section))
        bind(host._force_top_bottom_check.setToolTip, "单行底部页的 N3 行位机制：先把孤行强制到最下行，与上一页同位行"
            "冲突时再上移一行。关闭时孤行直接显示在天然行位（T1）。")
        host._force_top_bottom_check.toggled.connect(
            lambda checked: host._update_layout_field(force_top_bottom_n3=checked)
        )

        host._allow_biting_check = caption(CheckBox("启用文字咬合", section))
        bind(host._allow_biting_check.setToolTip, "允许斜体和部分标点使用负字形边距，效果更接近 NicokaraMaker3。")
        host._allow_biting_check.toggled.connect(
            lambda checked: host._update_layout_field(allow_biting=checked)
        )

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

        host._page_anchor_checks = QWidget(section)
        anchor_checks_layout = QHBoxLayout(host._page_anchor_checks)
        anchor_checks_layout.setContentsMargins(0, 0, 0, 0)
        anchor_checks_layout.setSpacing(8)
        anchor_checks_layout.addWidget(host._force_top_bottom_check)
        anchor_checks_layout.addWidget(host._allow_biting_check)

        host._layout_schematic = self._layout_schematic_factory(section)
        host._layout_schematic.setFixedWidth(round(150 * 16 / 9))
        host._line_margin_spin = self._spin_factory(
            -LAYOUT_SIZE_MAX_PX,
            LAYOUT_SIZE_MAX_PX,
            suffix=" px",
        )
        host._line_margin_spin.setFixedWidth(120)
        host._line_margin_spin.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        bind(host._line_margin_spin.setToolTip, "顶部锚定 = 画面上端到最上行的余白；底部锚定 = 画面下端到最下行的"
            "余白；居中时忽略（N3 上/下余白）。")
        host._line_margin_spin.valueChanged.connect(
            lambda value: host._update_layout_field(line_y_margin_px=value)
        )

        host._vertical_margin_field = QWidget(section)
        retain_policy = host._vertical_margin_field.sizePolicy()
        retain_policy.setRetainSizeWhenHidden(True)
        host._vertical_margin_field.setSizePolicy(retain_policy)
        vertical_margin_layout = QHBoxLayout(host._vertical_margin_field)
        vertical_margin_layout.setContentsMargins(0, 0, 0, 0)
        vertical_margin_layout.setSpacing(8)
        host._vertical_margin_label = caption(QLabel(
            "下余白",
            host._vertical_margin_field,
        ))
        themed(
            host._vertical_margin_label,
            lambda: f"color: {palette().text_secondary}; font-size: 9pt;",
        )
        vertical_margin_layout.addWidget(host._vertical_margin_label)
        vertical_margin_layout.addWidget(host._line_margin_spin)

        host._schematic_board = self._schematic_board_factory(
            QWidget(section),
            host._layout_schematic,
            host._vertical_margin_field,
            host._make_line_alignments_box(section),
            section,
            header_left=navigation,
            header_right=assignment_actions,
            top_left=host._left_layout_controls,
            top_center=host._line_position_field,
            bottom_left=host._character_layout_group,
            bottom_right=host._page_anchor_checks,
        )
        layout.addWidget(host._schematic_board)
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
