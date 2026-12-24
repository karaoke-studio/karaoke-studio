"""Focused construction contracts for the subtitle timing-property page."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QHelpEvent, QMouseEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget

from krok_helper.subtitle_render.frontend.properties.controls.timing_help import (
    TIMING_HELP_SPECS,
    TimingHelpCanvas,
    TimingHelpHoverFilter,
)
from krok_helper.subtitle_render.frontend.properties.pages.timing import (
    TimingPropertyPageBuilder,
)


class _Host:
    def __init__(self) -> None:
        self.updates: list[dict[str, object]] = []

    def _update_style(self, **changes) -> None:
        self.updates.append(changes)


def _build(host) -> list:
    return list(TimingPropertyPageBuilder(host).make_sections())


def test_timing_property_builder_preserves_section_and_control_contracts(qapp) -> None:
    host = _Host()

    sections = _build(host)

    assert [section.header.text() for section in sections if hasattr(section, "header")] == [
        "一句歌词的显示时段", "前后句衔接", "自动避让",
    ]
    assert host._line_lead_slider.minimum() == 0
    assert host._line_lead_slider.maximum() == 10_000
    assert host._line_offset_spin.minimum() == -10_000
    assert host._section_gap_spin.maximum() == 60_000
    assert host._section_gap_spin.isHidden()
    ending = host._section_ending_combo
    assert [ending.itemData(i) for i in range(ending.count())] == ["hold", "clear"]
    assert host._lane_gap_spin.maximum() == 5_000
    assert host._entry_anim_protect_spin.minimum() == 0
    assert host._entry_anim_protect_spin.maximum() == 10_000
    assert host._exit_anim_protect_spin.minimum() == 0
    assert host._exit_anim_protect_spin.maximum() == 10_000
    # 只有主字幕时整张「字幕轴」卡片不显示。
    assert host._timing_scope_combo.count() == 1
    assert host._timing_scope_combo.itemText(0) == "主字幕"
    assert host._timing_scope_card.isHidden()
    # 受跟随开关只读管控的控件（轴下拉与跟随开关不在此列）。
    assert len(host._timing_scope_managed_controls) == 16
    assert len(set(map(id, host._timing_scope_managed_controls))) == 16
    assert host._timing_scope_combo not in host._timing_scope_managed_controls
    assert host._timing_follow_switch not in host._timing_scope_managed_controls
    # 构造期间不得回写样式。
    assert host.updates == []


def test_timing_property_builder_routes_controls_to_style_fields(qapp) -> None:
    host = _Host()
    _sections = _build(host)

    host._line_lead_slider.setValue(250)
    host._line_offset_spin.setValue(-120)
    host._entry_anim_protect_spin.setValue(600)
    host._exit_anim_protect_spin.setValue(140)
    host._section_ending_combo.setCurrentIndex(host._section_ending_combo.findData("clear"))
    host._sync_entry_switch.click()
    host._sync_range_switch._items["pages"].click()
    host._sync_range_switch._items["edges"].click()
    host._ruby_main_progress_switch._items["reading_units"].click()
    host._allow_animation_overlap_switch.click()
    host._auto_fill_section_time_switch.click()
    host._overlap_fallback_switch._items["lift"].click()
    host._avoid_overlap_switch.click()

    assert host.updates == [
        {"line_lead_in_ms": 250},
        {"timing_offset_ms": -120},
        {"entry_anim_protect_ms": 600},
        {"exit_anim_protect_ms": 140},
        {"section_ending_mode": "clear"},
        {"sync_entry": True},
        {"sync_each_page": True},
        {"sync_each_page": False},
        {"ruby_main_progress_mode": "reading_units"},
        {"allow_entry_exit_animation_overlap": True},
        {"auto_fill_section_time": True},
        {"overlap_fallback_mode": "lift"},
        # 「自动避让」关掉就是允许跨页叠放。
        {"allow_inter_page_line_overlap": True},
    ]


def _show_page(qapp, sections) -> QWidget:
    page = QWidget()
    layout = QVBoxLayout(page)
    for section in sections:
        layout.addWidget(section)
    page.resize(480, 900)
    page.show()
    page.activateWindow()
    qapp.processEvents()
    return page


def _drag(edge, distance: int, *, release: bool = True) -> None:
    start = edge.rect().center()
    QTest.mousePress(edge, Qt.MouseButton.LeftButton, pos=start)
    target = edge.mapToGlobal(start) + QPoint(distance, 0)
    # The edge follows the mouse, so send the position on the screen.
    for step in (distance // 2, distance):
        point = QPointF(edge.mapToGlobal(edge.rect().center()))
        point.setX(target.x() - distance + step)
        QApplication.sendEvent(edge, QMouseEvent(
            QEvent.Type.MouseMove, QPointF(edge.mapFromGlobal(point)), point,
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        ))
    if release:
        QTest.mouseRelease(edge, Qt.MouseButton.LeftButton)


def test_line_window_edges_drag_outwards_and_apply_on_release(qapp) -> None:
    host = _Host()
    page = _show_page(qapp, _build(host))
    lead, tail = host._line_lead_slider, host._line_tail_slider
    bar = lead.parentWidget()
    lead.setValue(1_234)
    host.updates.clear()

    # 只点一下不改掉精确输入过的数值。
    _drag(lead, 0)
    assert lead.value() == 1_234 and host.updates == []

    # 拖动中数字跟着变，工程不变；松开才写入一次。
    _drag(lead, -40, release=False)
    shown = lead.sliderPosition()
    assert shown > 1_234 and shown % 50 == 0
    assert host.updates == [] and lead.value() == 1_234
    value_button = bar.parentWidget().lead_value.button
    assert value_button.text() == f"{shown} ms"
    QTest.mouseRelease(lead, Qt.MouseButton.LeftButton)
    assert host.updates == [{"line_lead_in_ms": shown}]

    # 右端往右是变长，拖过演唱段停在 0。
    _drag(tail, 40)
    assert tail.value() > 0
    _drag(tail, -300)
    assert tail.value() == 0
    page.close()


def test_line_window_scale_grows_after_reaching_its_end(qapp) -> None:
    host = _Host()
    page = _show_page(qapp, _build(host))
    tail = host._line_tail_slider
    bar = tail.parentWidget()

    assert bar.scale_ms == 3_000
    _drag(tail, 2_000, release=False)
    # 拖动途中刻度不变，否则手柄会从鼠标下跳走。
    assert (tail.sliderPosition(), bar.scale_ms) == (3_000, 3_000)
    QTest.mouseRelease(tail, Qt.MouseButton.LeftButton)
    assert bar.scale_ms == 5_000
    _drag(tail, 2_000)
    assert (tail.value(), bar.scale_ms) == (5_000, 10_000)
    tail.setValue(10_000)
    assert bar.scale_ms == 10_000
    assert tail.geometry().right() < bar.width()
    tail.setValue(800)
    assert bar.scale_ms == 3_000
    page.close()


def test_line_window_edges_work_from_the_keyboard(qapp) -> None:
    host = _Host()
    page = _show_page(qapp, _build(host))
    lead = host._line_lead_slider
    lead.setValue(1_000)
    host.updates.clear()

    # 左端向左是变长；按住连发只算一次修改。
    for _ in range(3):
        QTest.keyPress(lead, Qt.Key.Key_Left)
    assert host.updates == []
    QTest.keyRelease(lead, Qt.Key.Key_Left)
    assert host.updates == [{"line_lead_in_ms": 1_030}]
    QTest.keyClick(lead, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert lead.value() == 930

    # Esc 放弃还没松手的修改。
    QTest.keyPress(lead, Qt.Key.Key_Right)
    QTest.keyClick(lead, Qt.Key.Key_Escape)
    assert lead.value() == lead.sliderPosition() == 930
    page.close()


def test_line_window_accepts_an_exact_value(qapp) -> None:
    host = _Host()
    page = _show_page(qapp, _build(host))
    lead = host._line_lead_slider
    value = lead.parentWidget().parentWidget().lead_value
    lead.setValue(1_000)

    QTest.mouseDClick(lead, Qt.MouseButton.LeftButton)
    assert not value.editor.isHidden() and value.button.isHidden()
    assert value.editor.value() == 1_000
    QTest.keyClicks(value.editor.lineEdit(), "4321")
    QTest.keyClick(value.editor, Qt.Key.Key_Return)
    assert value.editor.isHidden() and value.button.text() == "4321 ms"
    assert host.updates[-1] == {"line_lead_in_ms": 4_321}

    # 点数字也能输入，Esc 恢复原值。
    value.button.click()
    value.editor.setValue(50)
    QTest.keyClick(value.editor, Qt.Key.Key_Escape)
    assert value.editor.isHidden() and lead.value() == 4_321

    lead.setEnabled(False)
    assert not value.button.isEnabled()
    page.close()


def test_timing_rows_without_effect_are_hidden(qapp) -> None:
    host = _Host()
    _sections = _build(host)
    sync_range = host._sync_range_switch.parentWidget()
    fallback = host._overlap_fallback_switch.parentWidget()

    # 两个同步都关着时没有范围可选。
    assert sync_range.isHidden()
    host._sync_ending_switch.setChecked(True)
    assert not sync_range.isHidden()
    host._sync_ending_switch.setChecked(False)
    assert sync_range.isHidden()

    # 默认方案是吃掉走字时长；关掉自动避让后用不到它，但压缩下限仍影响页内退场顺序。
    assert host._overlap_fallback_switch.currentRouteKey() == "displace"
    assert not fallback.isHidden()
    host._avoid_overlap_switch.setChecked(False)
    assert fallback.isHidden()
    assert not host._line_protect_spin.parentWidget().isHidden()
    host._avoid_overlap_switch.setChecked(True)
    assert not fallback.isHidden()


def _bottom(page, widget) -> int:
    return widget.mapTo(page, widget.rect().bottomLeft()).y()


def test_timing_limits_are_editable_without_scrolling(qapp) -> None:
    host = _Host()
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setSpacing(10)
    for section in _build(host):
        layout.addWidget(section)
    layout.addStretch(1)
    host._sync_entry_switch.setChecked(True)  # The factory default shows the range row.
    # 默认窗口 1480×960 里时间页的可视区域。
    page.resize(852, 507)
    page.show()
    qapp.processEvents()
    spins = host._line_protect_spin, host._entry_anim_protect_spin, host._exit_anim_protect_spin

    assert [spin.parentWidget().label.text() for spin in spins] == [
        "保护时间", "入场动画保护时间", "出场动画保护时间",
    ]
    assert all(spin.isVisible() for spin in spins)
    assert len({_bottom(page, spin) for spin in spins}) == 1
    assert _bottom(page, spins[0]) < 420
    page.close()


def test_timing_rows_reflow_with_the_panel_width(qapp) -> None:
    host = _Host()
    page = _show_page(qapp, _build(host))
    host._sync_entry_switch.setChecked(True)
    offset = host._line_offset_spin
    rows = [
        control.parentWidget() for control in (
            host._lane_gap_spin, host._auto_fill_section_time_switch,
            host._allow_animation_overlap_switch, host._section_ending_combo,
            host._sync_entry_switch, host._sync_ending_switch, host._sync_range_switch,
        )
    ]

    def lines(width: int) -> list[int]:
        page.resize(width, 900)
        for _ in range(3):
            qapp.processEvents()
        tops = sorted({row.y() for row in rows})
        return [tops.index(row.y()) for row in rows]

    assert lines(480) == [0, 0, 1, 1, 2, 2, 3]
    # 中间放不下时，整体偏移排到时间条下面。
    assert _bottom(page, offset) > _bottom(page, host._line_lead_slider)
    assert lines(850) == [0, 0, 0, 0, 1, 1, 1]
    assert _bottom(page, offset) < _bottom(page, host._line_lead_slider)
    page.close()


def test_timing_switch_rows_toggle_from_label_and_keyboard(qapp) -> None:
    host = _Host()
    sections = _build(host)
    page = _show_page(qapp, sections)

    switch = host._auto_fill_section_time_switch
    row = switch.parentWidget()
    QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=row.label.geometry().center())
    assert switch.isChecked()
    switch.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(switch, Qt.Key.Key_Space)
    assert not switch.isChecked()
    # 只读的行点名称也不生效。
    switch.setEnabled(False)
    QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=row.label.geometry().center())
    assert not switch.isChecked()
    assert switch.accessibleName() == row.label.text() == "自动填充段内时间"
    page.close()
    page.deleteLater()


def test_timing_help_canvases_render_and_animate_across_phases(qapp) -> None:
    for key in TIMING_HELP_SPECS:
        canvas = TimingHelpCanvas(key)
        canvas.set_phase(0.05)
        img_a = canvas.grab().toImage()
        canvas.set_phase(0.60)
        img_b = canvas.grab().toImage()
        assert not img_a.isNull()
        assert not img_b.isNull()
        assert img_a != img_b, f"Animation for {key} should visibly change across phases"


def test_open_timing_diagrams_render_localized_badges(qapp, monkeypatch):
    from PyQt6.QtCore import QTranslator
    from krok_helper import localization

    diagrams = [TimingHelpCanvas(key) for key in TIMING_HELP_SPECS]
    for code in ("en_US", "ja_JP", "zh_CN"):
        qm = None
        if code != "zh_CN":
            qm = QTranslator()
            assert qm.load(str(localization._CATALOG_DIR / f"workbench.{code}.qm"))
        monkeypatch.setattr(localization, "_catalog", qm)
        for canvas in diagrams:
            for phase in (0.05, 0.6):
                canvas.set_phase(phase)
                assert not canvas.grab().isNull()
                status, _ = canvas._last_status
                assert status
                if code == "en_US":
                    assert not any("\u3400" <= ch <= "\u9fff" for ch in status), status
                if canvas.help_key == "timing_offset_ms":
                    assert {"en_US": "Offset", "ja_JP": "オフセット", "zh_CN": "偏移"}[code] in status


def test_every_timing_name_opens_its_animated_help_card(qapp) -> None:
    host = _Host()
    sections = _build(host)
    page = _show_page(qapp, sections)

    # 每个时间设置都有说明卡片，其余两张属于布局页。
    assert set(host._timing_help_hover_filters) == set(TIMING_HELP_SPECS) - {
        "allow_biting", "force_top_bottom_n3",
    }
    assert all(
        isinstance(flt, TimingHelpHoverFilter)
        for flt in host._timing_help_hover_filters.values()
    )

    flt = host._timing_help_hover_filters["sync_entry"]
    label = host._sync_entry_switch.parentWidget().label
    # Native tooltip events are intercepted so only the animated card displays.
    help_ev = QHelpEvent(QEvent.Type.ToolTip, QPoint(4, 4), QPoint(10, 10))
    assert flt.eventFilter(label, help_ev) is True
    assert help_ev.isAccepted()

    flt.show_popover()
    qapp.processEvents()
    pop = flt.popover()
    assert pop is not None
    # Parentless popup avoids host stylesheet cascades that paint a second outer frame.
    assert pop.parent() is None
    assert pop.isVisible()
    assert pop.canvas.is_animating()

    flt.hide_popover()
    qapp.processEvents()
    assert not pop.isVisible()
    assert not pop.canvas.is_animating()

    page.close()
    page.deleteLater()
    qapp.processEvents()
