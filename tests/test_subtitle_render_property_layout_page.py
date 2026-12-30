"""Focused construction contracts for the subtitle layout-property page."""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal as Signal
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from krok_helper.subtitle_render.frontend.properties.pages.layout import (
    LayoutPropertyPageBuilder,
)


class _Host:
    def __init__(self) -> None:
        self.updates: list[dict[str, object]] = []
        self.layout_updates: list[dict[str, object]] = []
        self.row_edits: list[tuple[object, ...]] = []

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

    def _on_layout_mode_changed(self, free: bool) -> None:
        self.layout_updates.append({"free": free})

    def _on_row_align_changed(self, align: str) -> None:
        self.row_edits.append(("align", align))

    def _on_row_offset_changed(self, field: str, value: int) -> None:
        self.row_edits.append((field, value))

    def _on_delete_layout_row(self) -> None:
        self.row_edits.append(("delete",))


class _GlyphSegment(QWidget):
    valueChanged = Signal(str)

    def __init__(self, options, parent=None) -> None:
        super().__init__(parent)
        self.options = tuple(options)
        self.value = ""

    def setValue(self, value: str) -> None:
        self.value = value


class _LayoutBoard(QWidget):
    def __init__(self, navigation, actions, canvas, settings, parent) -> None:
        super().__init__(parent)
        self.canvas = canvas
        self.settings = settings


class _Inspector(QWidget):
    def __init__(self, whole, row, ruby, parent) -> None:
        super().__init__(parent)
        self.pages = whole, row, ruby


def _plain_card():
    card = QWidget()
    return card, QVBoxLayout(card)


def _builder(host: _Host) -> LayoutPropertyPageBuilder:
    return LayoutPropertyPageBuilder(
        host,
        plain_card_factory=_plain_card,
        glyph_segment_factory=_GlyphSegment,
        layout_stage_factory=QWidget,
        layout_inspector_factory=_Inspector,
        layout_board_factory=_LayoutBoard,
    )


def test_project_card_is_collapsed_and_holds_every_shared_setting(qapp) -> None:
    host = _Host()
    section = _builder(host).make_project_section()

    assert section is host._layout_project_section
    assert section.header.text() == "整个工程"
    assert not section.is_expanded()
    for control in (
        host._include_ruby_in_line_width_check, host._include_band_in_line_width_check,
        host._rtl_check, host._vertical_check,
        host._lower_ruby_enabled_check, host._lower_ruby_follow_check, host._lower_ruby_gap_spin,
        host._lower_ruby_interval_spin, host._lower_ruby_style_button, host._viewport_align_combo,
        host._viewport_x_spin, host._viewport_y_spin, host._viewport_scale_spin, host._viewport_rotation_spin,
    ):
        assert section.isAncestorOf(control)
    # 「自动避让」在时间页（随字幕轴编辑）。
    assert not hasattr(host, "_avoid_overlap_switch")


def test_layout_viewport_builder_preserves_options_and_ranges(qapp) -> None:
    host = _Host()
    _section = _builder(host).make_project_section()

    assert host._viewport_align_combo.count() == 9
    assert host._viewport_align_combo.itemData(4) == "center"
    assert host._viewport_x_spin.minimum() == -4000
    assert host._viewport_y_spin.maximum() == 4000
    assert host._viewport_scale_spin.minimum() == 10
    assert host._viewport_scale_spin.maximum() == 400
    assert host._viewport_rotation_spin.minimum() == -180
    assert host._viewport_rotation_spin.maximum() == 180


def test_project_card_never_writes_to_the_current_layout(qapp) -> None:
    host = _Host()
    _section = _builder(host).make_project_section()

    host._viewport_align_combo.setCurrentIndex(4)
    host._viewport_x_spin.setValue(20)
    host._viewport_scale_spin.setValue(125)
    host._viewport_rotation_spin.setValue(-15)
    host._rtl_check.setChecked(True)
    host._lower_ruby_gap_spin.setValue(9)

    assert host.updates == [
        {"viewport_align": "center"},
        {"viewport_offset_x": 20},
        {"viewport_scale_pct": 125},
        {"viewport_rotation_deg": -15},
        {"right_to_left": True},
        {"_force_global": True, "lower_ruby_gap_px": 9},
    ]
    assert host.layout_updates == []


def test_layout_vertical_box_only_lets_a_vertical_project_turn_it_off(qapp) -> None:
    """Vertical layout is closed to new use: hidden unless the project already has it."""
    host = _Host()
    _section = _builder(host).make_project_section()
    assert host._vertical_check.isHidden()

    host._vertical_check.setChecked(True)
    host._vertical_check.setVisible(True)
    host._vertical_check.setChecked(False)

    assert host._vertical_check.isHidden()
    assert host.updates == [{"vertical": True}, {"vertical": False}]


def test_layout_section_groups_settings_by_the_selected_object(qapp) -> None:
    host = _Host()
    section = _builder(host).make_layout_section()

    assert section is host._layout_section
    assert host._layout_board.canvas is host._layout_stage
    assert host._layout_board.settings is host._layout_inspector
    whole, row, ruby = host._layout_inspector.pages
    assert host._line_position_seg.value == "bottom"
    assert len(host._line_position_seg.options) == len(host._row_align_seg.options) == 3
    assert host._vertical_margin_label.text() == "下余白"
    for control in (
        host._line_position_seg, host._line_margin_spin, host._horizontal_margin_spin, host._line_gap_spin,
        host._smart_horizontal_combo, host._layout_mode_combo, host._force_top_bottom_check,
        host._letter_spacing_spin, host._space_width_spin, host._allow_biting_check,
    ):
        assert whole.isAncestorOf(control)
    for control in (host._row_align_seg, host._row_x_spin, host._row_y_spin, host._row_delete_button):
        assert row.isAncestorOf(control)
    for control in (host._ruby_gap_spin, host._ruby_interval_spin, host._ruby_alignment_combo):
        assert ruby.isAncestorOf(control)
    for spin in (host._line_gap_spin, host._horizontal_margin_spin, host._line_margin_spin,
                 host._row_x_spin, host._row_y_spin, host._ruby_gap_spin, host._ruby_interval_spin):
        assert (spin.minimum(), spin.maximum()) == (-16_384, 16_384)
    assert host._ruby_alignment_combo.itemData(2) == "equal_space"
    assert "下限" in host._ruby_interval_spin.toolTip()


def test_layout_section_never_writes_to_the_whole_project(qapp) -> None:
    host = _Host()
    _section = _builder(host).make_layout_section()

    host._horizontal_margin_spin.setValue(24)
    host._line_margin_spin.setValue(36)
    host._line_gap_spin.setValue(-12)
    host._layout_mode_combo.setCurrentIndex(1)
    host._allow_biting_check.setChecked(True)
    host._ruby_gap_spin.setValue(12)
    host._ruby_interval_spin.setValue(-3)
    host._ruby_alignment_combo.setCurrentIndex(2)

    assert host.layout_updates == [
        {"horizontal_margin_px": 24},
        {"line_y_margin_px": 36},
        {"line_gap_px": -12},
        {"free": True},
        {"allow_biting": True},
        {"ruby_gap_px": 12},
        {"ruby_interval_px": -3},
        {"ruby_alignment": "equal_space"},
    ]
    host._row_align_seg.valueChanged.emit("center")
    host._row_x_spin.setValue(5)
    host._row_y_spin.setValue(-6)
    host._row_delete_button.click()
    assert host.row_edits == [("align", "center"), ("line_offsets_x", 5), ("line_offsets_y", -6), ("delete",)]
    assert host.updates == []


def test_layout_force_top_bottom_and_biting_attach_hover_animations(qapp) -> None:
    """布局页「强制顶底(N3)」与「启用文字咬合」悬停展示动画说明卡并拦截纯文本提示。"""
    from PyQt6.QtCore import QEvent, QPoint
    from PyQt6.QtGui import QHelpEvent

    from krok_helper.subtitle_render.frontend.properties.controls.timing_help import (
        TimingHelpHoverFilter,
    )

    host = _Host()
    section = _builder(host).make_layout_section()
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
