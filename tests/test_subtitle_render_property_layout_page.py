"""Focused construction contracts for the subtitle layout-property page."""

from __future__ import annotations

import pytest
from PyQt6.QtCore import pyqtSignal as Signal
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from krok_helper.subtitle_render.frontend.properties.pages.layout import (
    LayoutPropertyPageBuilder,
)


class _Host:
    def __init__(self) -> None:
        self.updates: list[dict[str, object]] = []
        self.layout_updates: list[dict[str, object]] = []

    def _update_style(self, **changes) -> None:
        self.updates.append(changes)

    def _update_layout_field(self, **changes) -> None:
        self.layout_updates.append(changes)

    def _make_layout_navigation(self, parent):
        return QWidget(parent)

    def _make_layout_assignment_actions(self, parent):
        return QWidget(parent)

    def _on_line_position_changed(self, _value="") -> None:
        pass

    def _on_horizontal_margin_changed(self, value: int) -> None:
        self.layout_updates.append({"horizontal_margin_px": value})

    def _make_smart_horizontal_field(self, parent):
        return QWidget(parent)

    def _make_character_layout_group(self, parent):
        return QWidget(parent)

    def _make_line_alignments_box(self, parent):
        return QWidget(parent)


class _GlyphSegment(QWidget):
    valueChanged = Signal(str)

    def __init__(self, options, parent=None) -> None:
        super().__init__(parent)
        self.options = tuple(options)
        self.value = ""

    def setValue(self, value: str) -> None:
        self.value = value


class _LayoutBoard(QWidget):
    def __init__(self, navigation, actions, canvas, groups, parent) -> None:
        super().__init__(parent)
        self.canvas = canvas
        self.groups = groups


def _plain_card():
    card = QWidget()
    return card, QVBoxLayout(card)


def test_layout_viewport_builder_preserves_options_and_ranges(qapp) -> None:
    host = _Host()
    section = LayoutPropertyPageBuilder(host).make_viewport_section()

    assert section.header.text() == "视图"
    assert host._viewport_align_combo.count() == 9
    assert host._viewport_align_combo.itemData(4) == "center"
    assert host._viewport_x_spin.minimum() == -4000
    assert host._viewport_y_spin.maximum() == 4000
    assert host._viewport_scale_spin.minimum() == 10
    assert host._viewport_scale_spin.maximum() == 400
    assert host._viewport_rotation_spin.minimum() == -180
    assert host._viewport_rotation_spin.maximum() == 180


def test_layout_viewport_builder_routes_controls_to_style_fields(qapp) -> None:
    host = _Host()
    _viewport_section = LayoutPropertyPageBuilder(host).make_viewport_section()

    host._viewport_align_combo.setCurrentIndex(4)
    host._viewport_x_spin.setValue(20)
    host._viewport_scale_spin.setValue(125)
    host._viewport_rotation_spin.setValue(-15)

    assert host.updates == [
        {"viewport_align": "center"},
        {"viewport_offset_x": 20},
        {"viewport_scale_pct": 125},
        {"viewport_rotation_deg": -15},
    ]


def test_layout_vertical_builder_preserves_ranges_and_compact_controls(qapp) -> None:
    host = _Host()
    section = LayoutPropertyPageBuilder(host).make_vertical_section()

    assert section.header.text() == "垂直与方向"
    assert host._line_gap_spin.minimum() == -16_384
    assert host._line_gap_spin.maximum() == 16_384
    assert host._line_gap_spin.width() == 120
    assert host._line_gap_spin.sizePolicy().horizontalPolicy().name == "Fixed"
    assert host._vertical_check.text() == "竖排"
    assert host._rtl_check.text() == "从右到左"
    # 「启用行间重叠」已随「重叠设置」卡片迁出垂直与方向。
    assert not hasattr(host, "_allow_inter_page_line_overlap_check")


def test_layout_vertical_builder_routes_layout_and_style_fields(qapp) -> None:
    host = _Host()
    _vertical_section = LayoutPropertyPageBuilder(host).make_vertical_section()

    host._line_gap_spin.setValue(-12)
    host._vertical_check.setChecked(True)
    host._rtl_check.setChecked(True)

    assert host.layout_updates == [{"line_gap_px": -12}]
    assert host.updates == [
        {"vertical": True},
        {"right_to_left": True},
    ]


def test_layout_vertical_box_only_lets_a_vertical_project_turn_it_off(qapp) -> None:
    """Vertical layout is closed to new use: hidden unless the project already has it."""
    host = _Host()
    _vertical_section = LayoutPropertyPageBuilder(host).make_vertical_section()
    assert host._vertical_check.isHidden()

    host._vertical_check.setChecked(True)
    host._vertical_check.setVisible(True)
    host._vertical_check.setChecked(False)

    assert host._vertical_check.isHidden()
    assert host.updates == [{"vertical": True}, {"vertical": False}]


def test_layout_builder_no_longer_hosts_overlap_section(qapp) -> None:
    """「重叠设置」已迁至时间卡片（随字幕轴编辑），布局页不再构建。"""

    host = _Host()
    builder = LayoutPropertyPageBuilder(host)

    with pytest.raises(AttributeError):
        builder.make_overlap_section()
    assert not hasattr(host, "_allow_inter_page_line_overlap_check")


def test_layout_ruby_builder_preserves_ranges_options_and_inline_form(qapp) -> None:
    host = _Host()
    builder = LayoutPropertyPageBuilder(host)
    section = builder.make_ruby_section()

    assert section.header.text() == "注音"
    assert host._ruby_gap_spin.minimum() == -16_384
    assert host._ruby_interval_spin.maximum() == 16_384
    assert host._ruby_alignment_combo.count() == 3
    assert host._ruby_alignment_combo.itemData(2) == "equal_space"
    assert "下限" in host._ruby_interval_spin.toolTip()

    inline = builder.make_ruby_section(inline=True)
    assert not hasattr(inline, "header")


def test_layout_ruby_builder_routes_controls_to_layout_fields(qapp) -> None:
    host = _Host()
    _ruby_section = LayoutPropertyPageBuilder(host).make_ruby_section()

    host._ruby_gap_spin.setValue(12)
    host._ruby_interval_spin.setValue(-3)
    host._ruby_alignment_combo.setCurrentIndex(2)

    assert host.layout_updates == [
        {"ruby_gap_px": 12},
        {"ruby_interval_px": -3},
        {"ruby_alignment": "equal_space"},
    ]


def _row_builder(host: _Host) -> LayoutPropertyPageBuilder:
    return LayoutPropertyPageBuilder(
        host,
        plain_card_factory=_plain_card,
        glyph_segment_factory=_GlyphSegment,
        layout_stage_factory=QWidget,
        layout_board_factory=_LayoutBoard,
    )


def test_layout_row_builder_preserves_groups_and_ranges(qapp) -> None:
    host = _Host()
    section = _row_builder(host).make_row_structure_section()

    assert section is host._layout_section
    assert host._line_position_seg.value == "bottom"
    assert len(host._line_position_seg.options) == 3
    assert host._horizontal_margin_spin.minimum() == -16_384
    assert host._line_margin_spin.maximum() == 16_384
    assert host._layout_board.canvas is host._layout_stage
    assert host._vertical_margin_label.text() == "下余白"
    assert host._vertical_margin_field.sizePolicy().retainSizeWhenHidden()
    margins = host._layout_board.groups[0]
    for spin in (host._horizontal_margin_spin, host._line_margin_spin):
        assert margins.isAncestorOf(spin)
    # 末组放的是「强制顶底/启用咬合」勾选框容器 _page_anchor_checks，
    # 而不是裸的咬合勾选框。
    assert host._layout_board.groups[-1] is host._page_anchor_checks


def test_layout_row_builder_routes_margin_and_biting_changes(qapp) -> None:
    host = _Host()
    _row_builder(host).make_row_structure_section()

    host._horizontal_margin_spin.setValue(24)
    host._line_margin_spin.setValue(36)
    host._allow_biting_check.setChecked(True)

    assert host.layout_updates == [
        {"horizontal_margin_px": 24},
        {"line_y_margin_px": 36},
        {"allow_biting": True},
    ]


def test_layout_force_top_bottom_and_biting_attach_hover_animations(qapp) -> None:
    """布局页「强制顶底(N3)」与「启用文字咬合」悬停展示动画说明卡并拦截纯文本提示。"""
    from PyQt6.QtCore import QEvent, QPoint
    from PyQt6.QtGui import QHelpEvent

    from krok_helper.subtitle_render.frontend.properties.controls.timing_help import (
        TimingHelpHoverFilter,
    )

    host = _Host()
    section = _row_builder(host).make_row_structure_section()
    section.show()
    qapp.processEvents()
    try:
        assert set(host._layout_help_hover_filters) == {
            "force_top_bottom_n3",
            "allow_biting",
        }
        for key, checkbox in (
            ("force_top_bottom_n3", host._force_top_bottom_check),
            ("allow_biting", host._allow_biting_check),
        ):
            flt = host._layout_help_hover_filters[key]
            assert isinstance(flt, TimingHelpHoverFilter)
            help_ev = QHelpEvent(QEvent.Type.ToolTip, QPoint(4, 4), QPoint(10, 10))
            assert flt.eventFilter(checkbox, help_ev) is True
            assert help_ev.isAccepted()

            flt.show_popover()
            qapp.processEvents()
            pop = flt.popover()
            assert pop is not None
            assert pop.parent() is None
            assert pop.isVisible()
            assert pop.canvas.is_animating()

            pop.canvas.set_phase(0.05)
            img_off = pop.canvas.grab().toImage()
            pop.canvas.set_phase(0.60)
            img_on = pop.canvas.grab().toImage()
            assert not img_off.isNull() and not img_on.isNull()
            assert img_off != img_on

            flt.hide_popover()
            qapp.processEvents()
            assert not pop.isVisible()
            assert not pop.canvas.is_animating()
    finally:
        section.close()
        section.deleteLater()
        qapp.processEvents()
