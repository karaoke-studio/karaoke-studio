"""特效页的演出轨与设置区：选中、开关、条件参数和工程回填使用同一份样式值。"""

import pytest
from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtTest import QSignalSpy, QTest

from krok_helper.subtitle_render.domain.models import Style, style_from_dict, style_to_dict
from krok_helper.subtitle_render.frontend.properties.controls.effect_fields import EffectField, EffectGroup
from krok_helper.subtitle_render.frontend.properties.controls.effect_track import SLOTS
from krok_helper.subtitle_render.frontend.properties.controls.inputs import CanvasSliderSpinBox
from krok_helper.subtitle_render.frontend.properties.property_panel import (
    PropertyPanel, retranslate_properties,
)
from post_filter_fixture import filter_style


@pytest.fixture
def panel(qtbot):
    """让 Qt 实际排布特效页，再验证可见控件与鼠标点击。"""
    widget = PropertyPanel()
    qtbot.addWidget(widget)
    widget.resize(960, 760)
    widget.set_style(Style())
    widget.setCurrentIndex(3)
    widget.show()
    qtbot.waitUntil(widget._entry_anim_combo.isVisible)
    return widget


def click_tile(panel, key):
    tile = panel._effect_board.track.tiles[key]
    QTest.mouseClick(tile, Qt.MouseButton.LeftButton)
    return tile


def test_track_shows_one_section_at_a_time_without_writing(panel):
    """逐格点一遍：每次只显示对应的设置，整个过程不改动工程。"""
    board = panel._effect_board
    panel.set_style(filter_style(post_filter_enabled=False, post_filter_strength_pct=37,
                                 scanline_enabled=True, entry_anim="snow_solid"))
    snapshot = style_to_dict(panel.subtitle_style)
    writes = QSignalSpy(panel.styleChanged)
    assert list(board.track.tiles) == list(SLOTS) and set(board.sections) == set(SLOTS)
    for key in SLOTS:
        tile = click_tile(panel, key)
        assert tile.isChecked() and board.current() == key
        assert [name for name, section in board.sections.items() if section.isVisible()] == [key]
    assert style_to_dict(panel.subtitle_style) == snapshot
    assert len(writes) == 0


def test_tiles_report_state_and_current_choice(panel):
    tiles = panel._effect_board.track.tiles
    assert not tiles["scanline"].is_on() and not tiles["entry"].value() == ""
    panel.set_style(Style(entry_anim="none", exit_anim="snow_solid", karaoke_stroke_flash=True,
                          stroke_flash_strength_pct=70, volume_enabled=True, volume_column_count=6,
                          karaoke_anim="utopia", reverse_karaoke_anim="zoom_pulse"))
    assert not tiles["entry"].is_on() and tiles["entry"].toolTip() == "入场：关"
    assert tiles["exit"].value() == "飘舞 · 雪花（实心）"
    assert tiles["sing"].value() == "utopia · 反向 整字放大 · 唱字闪光 70%"
    assert tiles["volume"].value() == "6 根柱"
    # 控件改动后格子立即跟上。
    panel._entry_anim_combo.setCurrentIndex(panel._entry_anim_combo.findData("rise"))
    assert tiles["entry"].is_on() and tiles["entry"].value() == panel._entry_anim_combo.currentText()


def test_post_filter_tile_spans_the_phase_it_works_in(panel):
    """画面后期的格子长度对应触发时机：全程横跨整句，仅唱字时只占演唱段。"""
    track = panel._effect_board.track
    panel.set_style(filter_style(post_filter_enabled=True, post_filter_trigger="always"))
    whole = track.tiles["post_filter"].geometry()
    panel.set_style(filter_style(post_filter_enabled=True, post_filter_trigger="singing"))
    singing = track.tiles["post_filter"].geometry()
    assert whole.width() > singing.width()
    assert singing.left() == track.tiles["sing"].geometry().left()
    assert singing.right() == track.tiles["scanline"].geometry().right()


@pytest.mark.parametrize("key, attribute, field, chosen", [
    ("entry", "_entry_anim_combo", "entry_anim", "petal"),
    ("exit", "_exit_anim_combo", "exit_anim", "wind_dissolve"),
])
def test_header_switch_turns_choice_off_and_restores_it(panel, key, attribute, field, chosen):
    """入场和退场没有单独的开关字段：关闭写成「无」，再打开时回到刚才的选择。"""
    panel.set_style(Style(**{field: chosen}))
    click_tile(panel, key)
    switch = panel._effect_board.sections[key].header_switch
    assert switch.isChecked()
    switch.setChecked(False)
    assert getattr(panel.subtitle_style, field) == "none"
    assert not panel._effect_board.track.tiles[key].is_on()
    switch.setChecked(True)
    assert getattr(panel.subtitle_style, field) == chosen
    assert getattr(panel, attribute).currentData() == chosen


def test_particle_settings_follow_the_selected_effect(panel):
    """颜色、大小和寿命归到用它的特效；没有粒子时不显示。"""
    board = panel._effect_board
    group = panel._particle_group
    panel.set_style(Style(entry_anim="petal", exit_anim="fade", karaoke_anim="none", sing_fx="note",
                          scanline_enabled=True, scanline_effect="none"))
    click_tile(panel, "entry")
    assert board.sections["entry"].isAncestorOf(group)
    assert group.isVisible() and panel._fx_size_spin.isVisible()
    # 入退场粒子的寿命就是动画时长，不提供另一个寿命设置。
    assert not panel._fx_life_mode_combo.isVisible()
    assert panel._particle_shared_note.isVisible()
    assert not panel._fx_count_spin.isVisible()
    click_tile(panel, "exit")
    assert board.sections["exit"].isAncestorOf(group) and not group.isVisible()
    click_tile(panel, "sing")
    assert group.isVisible() and panel._fx_life_mode_combo.isVisible() and panel._fx_count_spin.isVisible()
    assert not panel._particle_shared_note.isVisible()
    # 唱字粒子选「无」就是关闭，参数跟着收起。
    assert board.track.tiles["sing"].value() == panel._fx_sing_combo.currentText()
    panel._fx_sing_combo.setCurrentIndex(panel._fx_sing_combo.findData("none"))
    assert not group.isVisible() and panel._fx_sing_combo.isVisible()
    assert board.track.tiles["sing"].value() == panel._karaoke_anim_combo.currentText()
    click_tile(panel, "scanline")
    assert not group.isVisible()
    panel._scanline_effect_combo.setCurrentIndex(panel._scanline_effect_combo.findData("snow"))
    assert board.sections["scanline"].isAncestorOf(group) and group.isVisible()


def test_particle_extras_popup_follows_theme_without_changing_selection(panel, qtbot):
    from krok_helper.theme_workbench import ThemeMode, _sync_fluent_theme, palette, theme

    panel.set_style(Style(sing_fx="twinkle", sing_fx_extra=("note",)))
    click_tile(panel, "sing")
    extras = panel._fx_particle_extras
    writes = QSignalSpy(panel.styleChanged)

    def check_popup():
        assert extras._popup.isVisible()
        assert extras._popup.grab().toImage().pixelColor(5, 5) == QColor(palette().card_bg)
        note = extras._checks["note"]
        assert (note.palette().windowText().color().lightness() > 128) == theme.is_dark
        assert note.isChecked() and not extras._checks["twinkle"].isEnabled()

    original = theme.mode
    try:
        theme.mode = ThemeMode.LIGHT
        _sync_fluent_theme(False)
        extras.click()
        check_popup()
        theme.mode = ThemeMode.DARK
        qtbot.waitUntil(check_popup)
        extras._popup.hide()
        theme.mode = ThemeMode.LIGHT
        extras.click()
        qtbot.waitUntil(check_popup)
        assert len(writes) == 0
    finally:
        if extras._popup is not None:
            extras._popup.hide()
        theme.mode = original
        _sync_fluent_theme(theme.is_dark)


def test_open_particle_extras_popup_fits_translated_options(panel, qapp, qtbot, monkeypatch):
    from krok_helper import localization
    from krok_helper.subtitle_render.frontend.properties.text import t

    panel.set_style(Style(sing_fx="twinkle"))
    click_tile(panel, "sing")
    extras = panel._fx_particle_extras
    extras.click()
    popup = extras._popup
    try:
        for code in ("en_US", "ja_JP", "zh_CN"):
            catalog = None if code == "zh_CN" else localization.load_catalog(code)
            monkeypatch.setattr(localization, "_catalog", catalog)
            qapp.sendEvent(popup, QEvent(QEvent.Type.LanguageChange))
            assert extras._checks["note"].text() == t("符号飘出 · 音符")
            qtbot.waitUntil(lambda: all(
                box.width() >= box.sizeHint().width() for box in extras._checks.values()
            ))
    finally:
        popup.hide()


def test_above_text_switch_only_edits_singing_particles(panel):
    panel.set_style(Style(sing_fx="note", entry_anim="petal", exit_anim="petal",
                          scanline_enabled=True, scanline_effect="snow"))
    click_tile(panel, "sing")
    switch = panel._fx_above_check
    assert switch.isVisible() and not switch.isChecked()
    # 宽面板里文字右侧的空白不属于复选框的点击区域。
    QTest.mouseClick(switch, Qt.MouseButton.LeftButton, pos=QPoint(10, switch.height() // 2))
    assert panel.subtitle_style.fx_particle_above_text
    for other in ("entry", "exit", "scanline"):
        click_tile(panel, other)
        assert panel._particle_group.isVisible() and not switch.isVisible()
    click_tile(panel, "sing")
    assert switch.isVisible() and switch.isChecked()
    panel.set_style(Style(sing_fx="moon_jump", sing_fx_extra=("petal",)))
    assert switch.isVisible() and not switch.isChecked()


def test_section_edges_and_direction_stay_with_their_effect(panel):
    """只有段尾用风化时，方向显示在段首段尾那一组，且写回退场方向。"""
    panel.set_style(style_from_dict({
        "entry_anim": "slide_in", "exit_anim": "fade", "section_edge_anim_enabled": True,
        "section_head_anim": "petal", "section_tail_anim": "wind_dissolve", "wind_exit_direction": "up",
    }))
    click_tile(panel, "exit")
    more = panel._exit_section.more
    # 平时收在「更多」里，用上时在旁边写明选了什么。
    assert not panel._section_edge_check.isVisible() and "段尾退场" in more.button.toolTip()
    more.button.setChecked(True)
    panel._entry_section.more.button.setChecked(True)
    assert panel._section_tail_anim_combo.isVisible() and not panel._section_head_anim_combo.isVisible()
    assert not panel._section_head_anim_combo.variant_field.isVisible()
    assert panel._wind_direction_combo.isVisible() and panel._wind_direction_combo.currentData() == "up"
    assert panel._section_edge_group.isAncestorOf(panel._wind_direction_combo)
    panel._exit_anim_combo.setCurrentIndex(panel._exit_anim_combo.findData("wind_dissolve"))
    assert not panel._section_edge_group.isAncestorOf(panel._wind_direction_combo)

    click_tile(panel, "entry")
    assert panel._section_head_anim_combo.isVisible() and not panel._section_tail_anim_combo.isVisible()
    assert panel._section_head_anim_combo.variant_field.isVisible()
    assert not panel._wind_direction_combo.isVisible()
    panel._section_edge_check.setChecked(False)
    for control in (panel._section_head_anim_combo, panel._section_head_anim_combo.variant_field,
                    panel._section_edge_both_check):
        assert not control.isVisible()
    assert panel._section_edge_check.isVisible() and not panel._entry_section.more.button.toolTip()


def test_section_duration_controls_and_sample_follow_the_edited_page(panel):
    board = panel._effect_board
    panel.set_style(Style(entry_lead_ms=250, section_edge_anim_enabled=True,
                          section_head_anim="stardust", section_tail_anim="slide_out"))
    head, tail = panel._section_head_duration, panel._section_tail_duration
    writes = QSignalSpy(panel.styleChanged)

    def sample():
        style = board.stage_lyric()[0].style
        return style.entry_anim, style.entry_lead_ms, style.exit_anim, style.exit_fade_ms

    assert sample() == ("fade", 250, "fade", 300)
    panel._entry_section.more.button.setChecked(True)
    assert not writes and sample() == ("stardust", 250, "fade", 300)
    assert head.control.isVisible() and not tail.control.isVisible()
    assert head.follow.isChecked() and not head.control.isEnabled()
    panel._entry_lead_spin.setValue(400)
    assert head.control.value() == 400 and panel.subtitle_style.section_head_duration_ms is None
    head.follow.click()
    assert head.control.isEnabled() and panel.subtitle_style.section_head_duration_ms == 400
    head.control.setValue(1200)
    panel._entry_lead_spin.setValue(250)
    assert sample() == ("stardust", 1200, "fade", 300)
    assert "1200 ms" in panel._entry_section.more.button.toolTip()
    panel._entry_section.more.button.setChecked(False)
    assert sample() == ("fade", 250, "fade", 300)

    click_tile(panel, "exit")
    panel._exit_section.more.button.setChecked(True)
    assert not head.control.isVisible() and tail.control.isVisible()
    tail.follow.click()
    tail.control.setValue(800)
    assert sample() == ("fade", 250, "slide_out", 800)
    panel._section_edge_both_check.click()
    assert sample() == ("stardust", 1200, "slide_out", 800)
    panel._section_edge_check.setChecked(False)
    assert not tail.control.isVisible() and sample() == ("fade", 250, "fade", 300)
    panel._section_edge_check.setChecked(True)
    assert sample() == ("stardust", 1200, "slide_out", 800)
    tail.control.setValue(0)
    assert sample()[-1] == 0
    tail.follow.click()
    assert tail.control.value() == 300 and panel.subtitle_style.section_tail_duration_ms is None
    assert sample() == ("stardust", 1200, "slide_out", 300)


def test_zoom_settings_show_when_either_direction_uses_them(panel):
    click_tile(panel, "sing")
    assert not panel._zoom_pulse_peak_control.isVisible()
    panel.set_style(Style(karaoke_anim="utopia", reverse_karaoke_anim="zoom_pulse", zoom_pulse_peak_pct=161))
    assert panel._zoom_pulse_peak_control.isVisible() and panel._zoom_pulse_peak_control.value() == 161
    panel._zoom_pulse_peak_control.setValue(178)
    assert panel.subtitle_style.zoom_pulse_peak_pct == 178
    # 全局没用放大，但有行单独设置了唱字动画，仍能改到它们共用的倍数。
    panel.set_style(Style())
    assert not panel._zoom_pulse_peak_control.isVisible()
    panel.set_effect_override_counter(lambda: {"sing": 2, "karaoke_anim": 2, "zoom_pulse": 2})
    panel._effect_board.refresh()
    assert panel._zoom_pulse_peak_control.isVisible()
    assert "2" in panel._effect_board.sections["sing"].note.text()


def test_pudding_singing_control_follows_selection_and_line_overrides(panel):
    click_tile(panel, "sing")
    control = panel._pudding_strength_control
    speed = panel._pudding_speed_control
    assert not control.isVisible() and not speed.isVisible()
    combo = panel._karaoke_anim_combo
    combo.setCurrentIndex(combo.findData("pudding_sing"))
    assert control.isVisible() and not panel._zoom_pulse_peak_control.isVisible()
    assert control.slider_range() == (0, 400) and control.value() == 100
    assert speed.isVisible() and speed.slider_range() == (25, 400) and speed.value() == 100
    control.setValue(325)
    speed.setValue(65)
    assert panel.subtitle_style.pudding_strength_pct == 325 and panel.subtitle_style.pudding_speed_pct == 65
    saved = style_to_dict(panel.subtitle_style)
    panel.set_style(Style(karaoke_anim="none", reverse_karaoke_anim="pudding_sing"))
    assert control.isVisible() and control.value() == 100
    assert speed.isVisible() and speed.value() == 100
    panel.set_style(Style())
    assert not control.isVisible() and not speed.isVisible()
    panel.set_effect_override_counter(lambda: {"sing": 1, "karaoke_anim": 1, "pudding_sing": 1})
    panel._effect_board.refresh()
    assert control.isVisible() and speed.isVisible() and not panel._zoom_pulse_peak_control.isVisible()
    panel.set_style(style_from_dict(saved))
    assert combo.currentData() == "pudding_sing" and control.value() == 325 and speed.value() == 65


def test_flash_is_part_of_the_singing_effect(panel):
    """唱字闪光和唱字动画在同一张卡片里；关着时收起颜色和强度。"""
    section = panel._sing_section
    click_tile(panel, "sing")
    color, strength = panel._stroke_flash_color_btn, panel._stroke_flash_strength
    assert section.isAncestorOf(color) and section.isAncestorOf(strength)
    assert panel._stroke_flash_check.isVisible() and not (color.isVisible() or strength.isVisible())
    panel._stroke_flash_check.setChecked(True)
    assert panel.subtitle_style.karaoke_stroke_flash and color.isVisible() and strength.isVisible()
    assert "唱字闪光" in panel._effect_board.track.tiles["sing"].value()
    panel._stroke_flash_check.setChecked(False)
    assert not strength.isVisible()
    # 有行单独打开了闪光时，仍能改到它们用的颜色和强度。
    panel.set_effect_override_counter(lambda: {"sing": 1, "flash": 1})
    panel._effect_board.refresh()
    assert color.isVisible() and strength.isVisible() and strength.isEnabled()


@pytest.mark.parametrize("width", [920, 480, 320])
def test_every_effect_fits_the_viewport(qtbot, panel, width):
    """每个特效的设置都落在可视宽度内，宽面板两列、窄面板一列。"""
    panel.resize(width, 760)
    panel.set_style(filter_style(
        section_edge_anim_enabled=True, section_tail_anim="wind_dissolve", section_head_anim="petal",
        entry_anim="petal", reverse_karaoke_anim="zoom_pulse", karaoke_stroke_flash=True, sing_fx="note",
        scanline_enabled=True, scanline_effect="snow", post_filter_enabled=True,
        volume_enabled=True, lit_enabled=True, line_band_enabled=True))
    page = panel.widget(3)
    for key, section in panel._effect_board.sections.items():
        click_tile(panel, key)
        qtbot.wait(20)
        viewport = page.viewport()
        assert page.widget().minimumSizeHint().width() <= viewport.width(), key
        for group in section.groups.values():
            if not group.isVisible():
                continue
            left = group.mapTo(viewport, QPoint()).x()
            assert 0 <= left and left + group.width() <= viewport.width(), key
            assert group.fields._columns <= (2 if width == 920 else 1), key


@pytest.mark.parametrize("width", [960, 620, 440])
@pytest.mark.parametrize("changes", [
    dict(entry_anim="petal", exit_anim="wind_dissolve", karaoke_anim="zoom_pulse", sing_fx="note",
         section_edge_anim_enabled=True, section_head_anim="petal", section_tail_anim="rise",
         fx_particle_life_mode="range", scanline_effect="snow", post_filter_kind="gradient_map"),
    dict(entry_anim="rise", exit_anim="slide_out", scanline_shape="image", scanline_effect="none",
         volume_appearance_mode="role", lit_style="image", post_filter_kind="starburst"),
])
def test_inputs_line_up_within_an_effect(qtbot, panel, width, changes):
    """同一个特效里，各组的输入框左边对齐，同一列的右边也对齐。"""
    panel.resize(width, 900)
    panel.set_style(filter_style(scanline_enabled=True, post_filter_enabled=True, volume_enabled=True,
                                 lit_enabled=True, line_band_enabled=True, **changes))
    for key, section in panel._effect_board.sections.items():
        click_tile(panel, key)
        if section.more is not None:
            section.more.button.setChecked(True)
        qtbot.wait(40)
        lefts, rights, values = {}, {}, set()
        for group in section.findChildren(EffectGroup):
            for field in group.fields.findChildren(EffectField) if group.isVisible() else ():
                control = next((control for control in field.controls if control.isVisible()), None)
                if control is None:
                    continue
                column = field.x() > 0
                lefts.setdefault(column, set()).add(control.mapTo(section, QPoint()).x())
                if isinstance(control, CanvasSliderSpinBox):
                    values.add(control._spin.width())
                if not group.fields.is_wide(field):
                    rights.setdefault(column, set()).add(field.mapTo(section, QPoint(field.width(), 0)).x())
        assert all(len(edges) == 1 for edges in (*lefts.values(), *rights.values())), (key, lefts, rights)
        assert len(values) <= 1, (key, values)


def test_track_follows_language(panel, monkeypatch, qtbot):
    from krok_helper import localization
    from krok_helper.subtitle_render.frontend.properties.text import t

    panel.resize(320, 760)
    panel.set_style(Style(entry_anim="petal", karaoke_stroke_flash=True, stroke_flash_strength_pct=70,
                          section_edge_anim_enabled=True, section_head_duration_ms=1200))
    panel._entry_section.more.button.setChecked(True)
    board = panel._effect_board
    snapshot = style_to_dict(panel.subtitle_style)
    writes = QSignalSpy(panel.styleChanged)
    duration = panel._section_head_duration
    editor = duration.control.lineEdit()
    editor.setFocus()
    editor.selectAll()
    QTest.keyClick(editor, Qt.Key.Key_Delete)
    assert editor.text() == " ms"
    names = {}
    for code in ("en_US", "ja_JP", "zh_CN"):
        translator = None
        if code != "zh_CN":
            translator = localization.load_catalog(code)
        monkeypatch.setattr(localization, "_catalog", translator)
        retranslate_properties(panel)
        names[code] = board.sections["entry"].header.text()
        tile = board.track.tiles["entry"]
        assert tile.accessibleName() == tile.toolTip()
        assert t("入场") in tile.toolTip() and tile.value() == panel._entry_anim_combo.currentText()
        assert duration.field.label.text() == duration.control.accessibleName() == t("段首入场时长")
        assert duration.follow.text() == t("跟随全局")
        assert not duration.follow.isChecked() and duration.control.value() == 1200
        assert editor.text() == " ms"
        qtbot.wait(20)
        assert duration.follow.width() >= duration.follow.sizeHint().width()
        assert duration.control.geometry().right() < duration.follow.geometry().left()
        assert panel.widget(3).widget().minimumSizeHint().width() <= panel.widget(3).viewport().width()
    assert len(set(names.values())) == 3
    assert board.current() == "entry"
    assert style_to_dict(panel.subtitle_style) == snapshot
    assert len(writes) == 0


def test_track_is_usable_from_the_keyboard(panel):
    """方向键在格子间移动即切换设置，焦点不会丢。"""
    track = panel._effect_board.track
    track.tiles["entry"].setFocus(Qt.FocusReason.TabFocusReason)
    before = panel._effect_board.current()
    QTest.keyClick(track.tiles["entry"], Qt.Key.Key_Right)
    current = panel._effect_board.current()
    assert current != before
    assert track.tiles[current].isChecked()


def test_repaints_at_the_scroll_edges_include_the_frame(panel, qapp):
    """换页、滚动、换设置画到滚动区边缘时连着边框一起画，静止时不会一直重画。"""
    stack = panel._stack
    painted = []

    class Spy(QObject):
        def eventFilter(self, watched, event):  # noqa: N802
            if event.type() == QEvent.Type.Paint:
                painted.append(event.region())
            return False

    spy = Spy()
    stack.installEventFilter(spy)

    def borders(action):
        painted.clear()
        action()
        for _ in range(12):
            qapp.processEvents()
        return tuple(any(region.intersects(QRect(20, y, stack.width() - 40, 1)) for region in painted)
                     for y in (0, stack.height() - 1))

    panel.resize(600, 480)
    panel.select_effect("scanline")
    borders(lambda: None)
    bar = panel.widget(3).verticalScrollBar()
    assert bar.maximum() > 60
    assert borders(lambda: panel.setCurrentIndex(1)) == (True, True)
    assert borders(lambda: panel.setCurrentIndex(3)) == (True, True)
    assert borders(lambda: bar.setValue(60)) == (True, True)
    assert borders(lambda: panel.widget(3).viewport().update()) == (True, True)
    assert borders(lambda: None) == (False, False)
