"""特效页的「选中的行」：读取、单独修改、多行统一，以及写回工程和撤销。"""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QSignalSpy, QTest

from krok_helper.subtitle_render.domain.line_effects import LineEffects, style_with_line_effects
from krok_helper.subtitle_render.domain.models import (
    POST_FILTER_LABELS, LyricsLayout, Style, SubtitleStyleScheme, style_to_dict, style_with_line_animation,
)
from krok_helper.subtitle_render.domain.timing import (
    LineAnimationOverride, LinePostFilterOverride, RubyAnnotation, TimingChar, TimingLine, TimingTrack,
)
from krok_helper.subtitle_render.frontend.editor import lyrics_list
from krok_helper.subtitle_render.frontend.editor.edit_history import redo_edit, undo_edit
from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow
from krok_helper.subtitle_render.frontend.properties import property_panel
from krok_helper.subtitle_render.frontend.properties.controls.inputs import CanvasSliderSpinBox
from krok_helper.subtitle_render.frontend.properties.controls.stage_lyrics import line_lyric
from krok_helper.subtitle_render.frontend.properties.controls.stage_picker import StagePicker
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
from krok_helper.subtitle_render.serialization.timing import (
    line_animation_override_from_dict, line_animation_override_to_dict,
)
from post_filter_fixture import line_filter

PLAIN = LineEffects()


def lyrics(count, text="歌词"):
    """``count`` 行相同的歌词。"""
    return TimingTrack(lines=[
        TimingLine(chars=[TimingChar(char, 1000 * row + 100 * index) for index, char in enumerate(text)],
                   end_ms=1000 * row + 800, track_line_index=row)
        for row in range(count)])


class Host(SimpleNamespace):
    """能连接 Qt 信号的轻量宿主。"""


def choose(combo, key):
    """用实际下拉值选择选项，同时验证目录或预设中包含该 ID。"""
    index = combo.findData(key)
    assert index >= 0
    combo.setCurrentIndex(index)


@pytest.fixture
def panel(qtbot):
    widget = PropertyPanel()
    qtbot.addWidget(widget)
    widget.resize(960, 760)
    widget.set_style(Style())
    widget.show()
    return widget


class Lines:
    """选中几行后操作特效页，收集交给宿主的修改。"""

    def __init__(self, panel, *effects, text="歌词"):
        self.panel = panel
        self.edits = []
        panel.lineEffectsEdited.connect(lambda values, control: self.edits.append((values, control)))
        panel.set_effect_lines(tuple(range(len(effects))), effects, lyrics(len(effects), text))
        panel.show_line_effects()
        self.board = panel._effect_board
        self.editor = self.board.lines

    def open(self, key):
        self.panel.select_effect(key)
        return self.editor.section(key)

    def pick(self, key, mode):
        self.open(key)
        QTest.mouseClick(self.editor.modes[key].widget(mode), Qt.MouseButton.LeftButton)

    @property
    def values(self):
        self.editor.flush()
        return self.editor.effects

    @property
    def animation(self):
        return self.values[0].animation


def test_language_switch_preserves_lyrics_selection_and_typed_source_names(qapp):
    from PyQt6.QtTest import QSignalSpy
    from krok_helper import localization
    from krok_helper.localization import apply_language
    from krok_helper.subtitle_render.frontend.render_text import render_text

    previous = localization._choice or "zh_CN"
    apply_language("zh_CN")
    panel = lyrics_list.LyricsPanel()
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("字幕", 0)], end_ms=1000)])
    try:
        panel.set_track(track)
        # A user may name their own part identically to a built-in caption.
        panel.set_sources([render_text("主字幕"), "主字幕"], 1)
        panel.select_row(0)
        table = panel.table_widget
        selected = table.currentRow()
        items = [table.item(selected, column) for column in range(table.columnCount())]
        selected_source = QSignalSpy(panel.sourceSelected)
        for code, header in (("en_US", "Lyrics"), ("ja_JP", "内容")):
            apply_language(code)
            panel.retranslate_ui()
            assert table.horizontalHeaderItem(lyrics_list.COL_CONTENT).text() == header
            assert table.currentRow() == selected
            assert [table.item(selected, col) for col in range(table.columnCount())] == items
            assert table.item(selected, lyrics_list.COL_CONTENT).text() == "字幕"
            assert panel._track is track
            assert panel.current_source_index() == 1
            assert panel._source_combo.itemText(0) == render_text("主字幕")
            assert panel._source_combo.currentText() == "主字幕"
        assert len(selected_source) == 0
    finally:
        apply_language(previous)
        panel.close()
        panel.deleteLater()


# ------------------------------------------------------------------ 数据


def test_entry_and_exit_follow_the_global_effect_independently():
    """只改退场的行，入场照旧跟随全局；存进工程再读出来也一样。"""
    style = Style(entry_anim="petal", entry_lead_ms=700, exit_anim="fade", exit_fade_ms=250)
    own = PLAIN.with_choices(exit_anim="glow_out", exit_duration_ms=900)
    restored = line_animation_override_from_dict(line_animation_override_to_dict(own.animation))
    assert restored == own.animation
    line = style_with_line_animation(style, TimingLine(animation_override=restored))
    assert (line.entry_anim, line.entry_lead_ms) == ("petal", 700)
    assert (line.exit_anim, line.exit_fade_ms) == ("glow_out", 900)
    # 全部改回跟随以后不留下空的逐行设置，工程里也就没有这一行的记录。
    assert own.with_choices(exit_anim="inherit").animation is None


def test_following_side_keeps_section_edge_animation():
    """段首页的行只单独设置退场时，入场仍使用段首动画。"""
    from krok_helper.subtitle_render.engine.layout.display.section_edges import section_edge_context
    from krok_helper.subtitle_render.engine.layout.layout_context import layout_pass
    from krok_helper.subtitle_render.engine.layout.line.style import style_for_line
    from krok_helper.subtitle_render.domain.timing import TrackPage, TrackPagePlan, TrackSection

    track = TimingTrack(lines=[
        TimingLine(chars=[TimingChar("あ", start)], end_ms=start + 500) for start in (0, 3000)])
    track.page_plan = TrackPagePlan(sections=[TrackSection(pages=[TrackPage(2, "default")])])
    track.lines[0].animation_override = PLAIN.with_choices(exit_anim="glow_out", exit_duration_ms=300).animation
    style = Style(section_edge_anim_enabled=True, section_head_anim="utopia", section_tail_anim="slide_out")
    with layout_pass():
        section_edge_context(track, style)
        resolved = [style_for_line(style, line) for line in track.lines]
    assert [(line.entry_anim, line.exit_anim) for line in resolved] == [("utopia", "glow_out"), ("utopia", "slide_out")]


@pytest.mark.parametrize("effects", [
    PLAIN,
    PLAIN.with_choices(entry_anim="rise", karaoke_anim="zoom_pulse", scanline_enabled=True).with_reverse(True),
    PLAIN.with_choices(scanline_enabled=False, karaoke_stroke_flash=True, sing_fx="note"),
    PLAIN.with_reverse(True),
])
def test_stage_style_matches_what_the_line_renders(effects):
    """舞台把逐行设置并入样式后，仍与成片里这一行实际用到的样式一致。"""
    style = Style(karaoke_anim="utopia", reverse_karaoke_anim="no_wipe", scanline_enabled=True,
                  scanline_forward_enabled=True, scanline_reverse_enabled=False)
    line = TimingLine()
    effects.write_to(line)
    rendered = style_with_line_animation(style, line)
    staged = style_with_line_effects(style, effects)
    sample = style_with_line_animation(staged, TimingLine(wipe_reverse=effects.wipe_reverse))
    for name in ("entry_anim", "exit_anim", "karaoke_anim", "scanline_enabled", "sing_fx", "karaoke_stroke_flash"):
        assert getattr(sample, name) == getattr(rendered, name), name


# ------------------------------------------------------------------ 范围


def test_switching_scope_shows_the_selected_line_without_writing(panel):
    panel.set_style(Style(entry_anim="petal", line_band_enabled=True))
    snapshot = style_to_dict(panel.subtitle_style)
    writes = QSignalSpy(panel.styleChanged)
    own = PLAIN.with_choices(entry_anim="rise", entry_duration_ms=450)
    lines = Lines(panel, own, text="渇いた心")
    board = lines.board
    assert board.scope() == "lines" and board.scope_bar.title.toolTip() == "第 1 行：渇いた心"
    assert board.current() == "entry" and lines.editor.section("entry").isVisible()
    assert not board.sections["entry"].isVisible()
    tiles = board.track.tiles
    assert tiles["entry"].is_own() and tiles["entry"].value() == "整行移动 · 向上移动"
    assert not tiles["exit"].is_own() and tiles["exit"].value() == "跟随全局"
    assert lines.editor.combos["entry"].currentData() == "rise"
    assert lines.editor.durations["entry"].value() == 450
    # 行背景带没有逐行设置：格子停用，正在看它时改到入场。
    board.set_scope("all")
    assert board.sections["entry"].isVisible() and not lines.editor.section("entry").isVisible()
    assert tiles["entry"].value() == "飘舞 · 花瓣"
    panel.select_effect("line_band")
    board.set_scope("lines")
    assert board.current() == "entry" and not tiles["line_band"].isEnabled()
    board.set_scope("all")
    assert tiles["line_band"].isEnabled()
    assert style_to_dict(panel.subtitle_style) == snapshot and not len(writes) and not lines.edits


def test_without_a_selection_the_page_asks_for_one(panel):
    lines = Lines(panel)
    board = lines.board
    assert board.scope_bar.empty.isVisible() and not board.scope_bar.follow_button.isVisible()
    assert not board.track.isVisible() and not board.sections["entry"].isVisible()
    panel.set_effect_lines((4,), (PLAIN,), lyrics(5))
    assert not board.scope_bar.empty.isVisible() and board.track.isVisible()
    assert lines.editor.section("entry").isVisible()
    panel.set_effect_lines((), ())
    assert board.scope_bar.empty.isVisible() and not lines.editor.section("entry").isVisible()
    board.set_scope("all")
    assert board.track.isVisible() and board.sections["entry"].isVisible()


def test_scope_requested_before_the_page_is_built(qtbot):
    """启动后页面还在后台分步创建时双击特效列，建好后直接停在选中的行。"""
    panel = PropertyPanel(defer_pages=True)
    qtbot.addWidget(panel)
    panel.set_effect_lines((2,), (PLAIN.with_choices(entry_anim="rise"),), lyrics(3))
    panel._effect_scope = "lines"
    list(panel.prepare_pages())
    assert panel._effect_board.scope() == "lines"
    assert panel._effect_board.track.tiles["entry"].is_own()


# ------------------------------------------------------------------ 编辑


def test_each_effect_switches_between_following_and_its_own_setting(panel):
    """逐个特效点一遍各种方式：立即写出，且只改这一项。"""
    base = PLAIN.with_choices(entry_anim="rise", karaoke_anim="none").with_reverse(True)
    lines = Lines(panel, base)
    expected = {
        "volume": ("volume", {"on": True, "off": False}),
        "lit": ("lit", {"on": True, "off": False}),
    }
    for key, (field, modes) in expected.items():
        for mode, value in modes.items():
            lines.pick(key, mode)
            assert lines.edits[-1][0] == (replace(base, **{field: value}),)
        lines.pick(key, "follow")
        assert lines.edits[-1][0] == (base,)
    for mode, value in (("on", True), ("off", False)):
        lines.pick("scanline", mode)
        assert lines.animation == replace(base.animation, scanline_enabled=value)
        tile = lines.board.track.tiles["scanline"]
        assert tile.is_own() and tile.is_on() is value
    lines.pick("scanline", "follow")
    assert lines.values == (base,)
    # 唱字动画、粒子和闪光在同一格里，可以只改其中一样，其余继续跟随全局。
    sing = lines.board.track.tiles["sing"]
    lines.pick("sing", "own")
    assert (lines.animation.karaoke_anim, lines.animation.sing_fx) == ("none", "inherit")
    choose(lines.editor.combos["karaoke_anim"], "inherit")
    choose(lines.editor.combos["sing_fx"], "none")
    assert (lines.animation.karaoke_anim, lines.animation.sing_fx) == ("inherit", "none")
    assert sing.is_own() and sing.value().startswith("无唱字粒子")
    choose(lines.editor.combos["sing_fx"], "paw_stamp")
    assert lines.animation.sing_fx == "paw_stamp" and "猫爪点拍" in sing.value()
    for value, shown in ((False, "唱字闪光：关"), (True, "唱字闪光")):
        choose(lines.editor.combos["karaoke_stroke_flash"], value)
        assert lines.animation.karaoke_stroke_flash is value and shown in sing.value().split(" · ")
    lines.pick("sing", "follow")
    assert lines.values == (PLAIN.with_choices(entry_anim="rise").with_reverse(True),)


def test_motion_and_particle_overrides_are_independent_across_scopes(panel):
    """全局、角色、行共用动作目录，各阶段和粒子参数独立写回。"""
    panel.set_roles(["主唱"])
    panel.select_effect("entry")
    board = panel._effect_board
    choose(panel._entry_anim_combo, "drop")
    choose(board.motion["entry"].scope, "run")
    board.motion["entry"].strength.setValue(135)
    board.set_scope("role")
    board.select("sing")
    editor = board.roles
    editor.set_mode("sing", "own")
    choose(editor.combos["sing"], "lift")
    editor.motion["sing"].strength.setValue(140)
    editor.set_mode("flash", "own")
    strength = editor.parameters["stroke_flash_strength_pct"]
    strength.follow.click()
    strength.control.setValue(75)
    editor.set_mode("particle", "own")
    choose(editor.combos["particle"], "heart")
    editor.particles.editor._fx_count_spin.setValue(5)
    editor.particles.editor._fx_above_check.click()
    role = panel.subtitle_style.custom_style_schemes["主唱"].role_effects
    assert (role.sing, role.sing_scope, role.sing_strength_pct) == ("lift", "cell", 140)
    assert (role.particle, role.particle_settings.fx_particle_count) == ("heart", 5)
    assert role.particle_settings.fx_particle_above_text
    assert not panel.subtitle_style.fx_particle_above_text
    assert role.karaoke_stroke_flash and role.stroke_flash_strength_pct == 75
    assert not panel.subtitle_style.karaoke_stroke_flash
    assert role.entry == "inherit"
    assert panel.subtitle_style.fx_particle_count == Style().fx_particle_count
    board.select("entry")
    editor.set_mode("entry", "own")
    choose(editor.combos["entry"], "char_fade")
    duration = editor.parameters["entry_duration_ms"]
    duration.follow.click()
    duration.control.setValue(720)
    role = panel.subtitle_style.custom_style_schemes["主唱"].role_effects
    assert (role.entry, role.entry_duration_ms, role.sing) == ("char_fade", 720, "lift")

    lines = Lines(panel, PLAIN)
    lines.pick("entry", "own")
    assert (lines.animation.entry_anim, lines.animation.entry_scope, lines.animation.entry_strength_pct) == (
        "drop", "run", 135)
    choose(lines.editor.motion["entry"].scope, "line")
    before = lines.values
    lines.pick("sing", "own")
    assert lines.values == before
    choose(lines.editor.combos["sing_fx"], "bubble")
    assert lines.animation.karaoke_anim == "inherit"
    choose(lines.editor.combos["karaoke_anim"], "swing")
    lines.editor.particles.editor._fx_count_spin.setValue(8)
    lines.editor.particles.editor._fx_above_check.click()
    assert lines.animation.particle_settings.fx_particle_count == 8
    assert lines.animation.particle_settings.fx_particle_above_text
    assert lines.animation.karaoke_anim == "swing"
    lines.pick("sing", "follow")
    assert lines.animation.entry_scope == "line"
    assert lines.animation.particle_settings is None
    lines.pick("entry", "follow")
    assert lines.animation is None
    assert panel.subtitle_style.custom_style_schemes["主唱"].role_effects == role
    assert panel.subtitle_style.entry_scope == "run"


def test_custom_setting_starts_from_the_global_value_and_remembers_details(panel):
    panel.set_style(Style(entry_anim="petal", entry_lead_ms=640))
    lines = Lines(panel, PLAIN)
    lines.pick("entry", "own")
    assert (lines.animation.entry_anim, lines.animation.entry_duration_ms) == ("petal", 640)
    assert lines.animation.exit_anim == "inherit"
    choose(lines.editor.combos["entry"], "wind_dissolve")
    choose(lines.editor.directions["wind_entry_direction"], "left")
    lines.editor.durations["entry"].setValue(910)
    own = lines.animation
    # 点到「跟随」或「关」再切回来，刚才选的内容还在。
    for mode in ("follow", "off"):
        lines.pick("entry", mode)
        assert not lines.editor.combos["entry"].isVisible()
        lines.pick("entry", "own")
        assert lines.animation == own
    # 换到另一行后从头开始，不会带入上一行的内容。
    panel.set_effect_lines((5,), (PLAIN,), lyrics(6, "别的行"))
    lines.pick("entry", "own")
    assert (lines.animation.entry_anim, lines.animation.entry_duration_ms) == ("petal", 640)


def test_mixed_lines_change_only_the_chosen_effect(panel):
    """几行设置不同时不预选任何一种；统一一项后，其余特效各行保持原样。"""
    first = replace(PLAIN.with_choices(entry_anim="rise", entry_duration_ms=500, sing_fx="note"), lit=False)
    second = replace(PLAIN.with_choices(exit_anim="glow_out"), volume=True).with_reverse(True)
    lines = Lines(panel, first, second)
    board = lines.board
    assert board.scope_bar.pill.widget("lines").text() == "选中的 2 行"
    assert board.track.tiles["entry"].value() == board.track.tiles["sing"].value() == "各行不同"
    lines.open("entry")
    assert lines.editor.mode("entry") == ""
    assert not any(item.isSelected for item in lines.editor.modes["entry"].items.values())
    assert not lines.editor.combos["entry"].isVisible() and not lines.edits
    lines.pick("entry", "own")
    assert [line.choices().entry_anim for line in lines.values] == ["rise", "rise"]
    assert lines.values[0] == first
    assert lines.values[1] == second.with_choices(entry_anim="rise", entry_duration_ms=500)
    before = lines.values
    lines.pick("sing", "own")
    assert lines.values == before
    lines.editor.wave.follow.click()
    lines.editor.wave.slider.setValue(65)
    assert lines.values == tuple(line.with_choices(wave_pct=65) for line in before)
    QTest.mouseClick(lines.editor.direction_pill.widget("forward"), Qt.MouseButton.LeftButton)
    assert [line.wipe_reverse for line in lines.values] == [False, False]
    assert (lines.values[0].lit, lines.values[1].volume) == (False, True)


def test_follow_all_clears_the_effects_but_keeps_the_wipe_direction(panel):
    lines = Lines(panel, PLAIN.with_choices(entry_anim="rise", sing_fx="note").with_reverse(True), PLAIN)
    button = lines.board.scope_bar.follow_button
    assert button.isVisible() and button.isEnabled()
    button.click()
    assert lines.values == (PLAIN.with_reverse(True), PLAIN) and not button.isEnabled()


def test_slider_edits_are_grouped_and_flushed_before_other_edits(panel, qtbot):
    lines = Lines(panel, PLAIN.with_choices(entry_anim="rise", entry_duration_ms=300))
    lines.open("entry")
    spin = lines.editor.durations["entry"]
    for value in (400, 500, 600):
        spin.setValue(value)
    assert not lines.edits and lines.editor.effects[0].animation.entry_duration_ms == 600
    qtbot.waitUntil(lambda: bool(lines.edits), timeout=1000)
    assert [(values[0].animation.entry_duration_ms, control) for values, control in lines.edits] == [
        (600, "entry.duration")]
    # 还没写出去时改别的控件，两次修改按先后分别写出。
    spin.setValue(700)
    choose(lines.editor.combos["entry"], "fade")
    assert [control for _values, control in lines.edits] == ["entry.duration", "entry.duration", "entry.anim"]
    spin.setValue(800)
    panel.flush_line_effects()
    assert lines.edits[-1][0][0].animation.entry_duration_ms == 800


def test_animation_search_cancel_reopen_and_click_result(panel):
    lines = Lines(panel, PLAIN.with_choices(entry_anim="fade", exit_anim="fade"))
    lines.open("exit")
    combo, before = lines.editor.combos["exit"], lines.values
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    menu = combo.dropMenu
    menu._search.setText("  vHs ")
    assert menu.visible_option_texts() == ["VHS 倒带"]
    QTest.keyClick(menu._search, Qt.Key.Key_Escape)
    assert combo.dropMenu is None and lines.values == before
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    menu = combo.dropMenu
    assert not menu._search.text() and menu.active_category == "all"
    menu._search.setText("爱心")
    item = menu.view.currentItem()
    QTest.mouseClick(menu.view.viewport(), Qt.MouseButton.LeftButton, pos=menu.view.visualItemRect(item).center())
    assert (lines.animation.entry_anim, lines.animation.exit_anim) == ("fade", "heart")


# ------------------------------------------------------------------ 舞台上的歌词


@pytest.fixture
def song():
    """两种角色、注音、布局和段首都不同的几行。"""
    def line(text, start, row, **kwargs):
        return TimingLine(chars=[TimingChar(char, start + 200 * index) for index, char in enumerate(text)],
                          end_ms=start + 200 * len(text), track_line_index=row, **kwargs)

    track = TimingTrack(lines=[
        line("夢を見た", 10_000, 0), line("君と歩く", 11_500, 1, layout_index=1, wipe_reverse=True),
        TimingLine(is_blank=True, track_line_index=2), line("星", 40_000, 3),
    ], rubies=[
        RubyAnnotation("夢", "ゆめ", [100], 10_000, 10_200, ["ゆ", "め"], 0, 0, 1),
        RubyAnnotation("歩", "ある", [100], 11_900, 12_100, ["あ", "る"], 1, 2, 3),
    ])
    for char, role in zip(track.lines[0].chars, ("男", "男", "女", "女")):
        char.role_label = role
    return track


def test_stage_line_keeps_the_text_timing_and_look(song):
    """真实的一行搬到舞台上：角色、注音、停顿和布局都不丢，整体平移。"""
    song.lines[1].chars[1].pause_release_ms = 11_800
    song.lines[1].chars[2].checkpoint_ms = [11_900, 12_000]
    style = Style(letter_spacing_px=2, layouts=[LyricsLayout(name="副歌", letter_spacing_px=18)])
    first = line_lyric(style, song, 0, PLAIN)
    assert [char.role_label for char in first.line.chars] == ["男", "男", "女", "女"]
    assert (first.start_ms, first.duration_ms, first.style.letter_spacing_px) == (10_000, 800, 2)

    second = line_lyric(style, song, 1, LineEffects.of(song.lines[1]))
    assert second.style.letter_spacing_px == 18 and second.line.wipe_reverse and second.key != first.key
    placed = second.placed(2_000, shown_ms=1_000, gone_ms=4_000)
    line, (ruby,) = placed.lines[0], placed.rubies
    assert [char.start_ms for char in line.chars] == [2_000, 2_200, 2_400, 2_600] and line.end_ms == 2_800
    assert (line.chars[1].pause_release_ms, line.chars[2].checkpoint_ms) == (2_300, [2_400, 2_500])
    assert (ruby.reading, ruby.target_line_index, ruby.pos_start_ms, ruby.pos_end_ms) == ("ある", 0, 2_400, 2_600)
    assert (line.display_start_override_ms, line.display_end_override_ms) == (1_000, 4_000)
    # 工程里的歌词没有被改动。
    assert song.lines[1].layout_index == 1 and song.lines[1].chars[0].start_ms == 11_500


def test_stage_line_shows_signals_and_section_animations_where_the_video_does(song):
    """音量柱只在段首出现；段首段尾的独立动画也按这一行所在的页取。"""
    style = Style(volume_enabled=True, lit_enabled=True, entry_anim="fade", exit_anim="fade",
                  section_edge_anim_enabled=True, section_head_anim="rise", section_tail_anim="glow_out")
    def shown(row, effects=PLAIN):
        look = line_lyric(style, song, row, effects).style
        return look.volume_enabled, look.lit_enabled
    assert [shown(row) for row in (0, 1, 3)] == [(True, True), (False, False), (True, True)]
    assert shown(1, replace(PLAIN, volume=True)) == (True, False)
    assert shown(0, replace(PLAIN, lit=False)) == (True, False)
    alone = line_lyric(style, song, 3, PLAIN).style
    assert (alone.entry_anim, alone.exit_anim) == ("rise", "glow_out")
    assert line_lyric(style, song, 3, PLAIN.with_choices(entry_anim="petal")).style.entry_anim == "petal"


def add_stage(board):
    """测试环境没有字幕渲染器，不会创建舞台；放一个不画画面的，返回它的选择器。"""
    nothing = lambda *_args: None  # noqa: E731
    stage = Host(picker=StagePicker(board), height_for=lambda _width: 120, COMPACT_HEIGHT=100, **dict.fromkeys(
        ("set_source", "refresh", "set_effect", "setVisible", "setGeometry", "raise_", "isHidden"), nothing))
    board._add_stage(stage)
    return stage.picker


def test_stage_previews_one_of_the_selected_lines(panel, song):
    """默认看选中的第一行，可以换；空行跳过，改设置不会跳回第一行。"""
    board = panel._effect_board
    picker = add_stage(board)
    shown = lambda: "".join(char.text for char in board.stage_lyric()[0].line.chars)  # noqa: E731
    panel.show_line_effects()

    def select(*rows, **changes):
        panel.set_effect_lines(rows, tuple(replace(LineEffects.of(song.lines[row]), **changes) for row in rows), song)

    select(1)
    assert shown() == "君と歩く" and picker.isHidden()
    select(0, 1, 2, 3)
    assert shown() == "夢を見た" and picker.button.text() == "第 1 行 · 1/3"
    picker.next.click()
    assert shown() == "君と歩く" and board.stage_lyric()[0].line.wipe_reverse
    assert not picker.previous.isHidden() and picker.button.text() == "第 2 行 · 2/3"
    select(0, 1, 2, 3, volume=False)
    assert shown() == "君と歩く"
    menu = picker.menu()
    assert [action.text() for action in menu.menuActions()] == ["第 1 行：夢を見た", "第 2 行：君と歩く", "第 4 行：星"]
    assert [action.isChecked() for action in menu.menuActions()] == [False, True, False]
    menu.menuActions()[2].trigger()
    menu.close()
    assert shown() == "星"
    picker.next.click()
    assert shown() == "夢を見た"  # 到头以后从第一行接上
    # 选区变了：看过的行还在就继续看它，不在就回到第一行。
    picker.previous.click()
    select(0, 3)
    assert shown() == "星"
    select(0, 1)
    assert shown() == "夢を見た"
    # 就地改歌词的角色后，舞台取到的是新的。
    song.lines[0].chars[0].role_label = "女"
    assert board.stage_lyric()[0].line.chars[0].role_label == "女"
    # 只选中空行时改用样句。
    select(2)
    assert board.stage_lyric()[0].key == "sample" and picker.isHidden()


def test_stage_sample_can_use_any_role(panel, monkeypatch):
    """改全部歌词时样句不变，可以换成任一角色的样式；不写进工程。"""
    style = Style(custom_style_schemes={"男": SubtitleStyleScheme(), "女 & 合": SubtitleStyleScheme()})
    panel.set_style(style)
    panel.set_roles(["男", "女 & 合"])
    board = panel._effect_board
    picker = add_stage(board)
    writes = QSignalSpy(panel.styleChanged)
    role = lambda: board.stage_lyric()[0].line.chars[0].role_label  # noqa: E731
    board.refresh()
    assert role() is None and picker.button.text() == "样式：全局默认" and picker.next.isHidden()
    menu = picker.menu()
    assert [action.text() for action in menu.menuActions()] == ["全局默认", "男", "女 & 合"]
    menu.menuActions()[2].trigger()
    menu.close()
    assert role() == "女 & 合" and picker.button.accessibleName() == "样式：女 & 合"
    assert not len(writes)
    # 角色改名后继续用它，删除后回到全局默认。
    panel.set_current_scheme_key("custom:女 & 合")
    monkeypatch.setattr(property_panel, "fluent_get_text", lambda *_args, **_kwargs: ("合唱", True))
    panel._rename_current_role()
    assert role() == "合唱" and picker.button.accessibleName() == "样式：合唱"
    monkeypatch.setattr(panel, "_confirm_role_deletion", lambda _name: "")
    panel._delete_current_role()
    assert role() is None and picker.button.text() == "样式：全局默认"


# ------------------------------------------------------------------ 画面后期


def test_line_post_filter_restores_settings_and_uses_catalog(panel):
    """选类型时套用推荐触发，重开时沿用保存的选项；行滤镜独立于入退场。"""
    saved = line_filter(kind="turbulence", turbulence_preset="heat_haze",
                        strength_pct=36, param_pct=74, trigger="singing")
    lines = Lines(panel, replace(PLAIN, post_filter=saved))
    lines.open("post_filter")
    stack = lines.editor.stack
    assert stack.filters() == saved.filters and stack.turbulence_combo.currentData() == "heat_haze"
    assert [stack.kind_combo.itemData(i) for i in range(stack.kind_combo.count())] == list(POST_FILTER_LABELS)
    choose(stack.kind_combo, "directional_blur")
    assert lines.values[0].post_filter.filters[0].trigger == "transition"
    stack.trigger_pill.widget("always").click()
    chosen = lines.values[0].post_filter
    assert chosen.filters[0].trigger == "always" and lines.animation is None
    lines.pick("post_filter", "off")
    assert lines.values[0].post_filter == LinePostFilterOverride()
    lines.pick("post_filter", "follow")
    assert lines.values == (PLAIN,)
    lines.pick("post_filter", "own")
    assert lines.values[0].post_filter == chosen


def test_line_post_filter_sliders_sync_with_numbers_and_saved_values(panel):
    """逐行设置使用全局同款滑条，强度和细节在滑轨、数值框及行数据间一致。"""
    lines = Lines(panel, replace(PLAIN, post_filter=line_filter(kind="glitch", strength_pct=36, param_pct=74)))
    lines.open("post_filter")
    stack = lines.editor.stack
    assert stack.param_label.text() == "闪烁节奏"
    for control, initial in ((stack.strength_control, 36), (stack.param_control, 74)):
        assert isinstance(control, CanvasSliderSpinBox)
        assert control.slider_range() == control.input_range() == (0, 100)
        assert control._slider.value() == control._spin.value() == initial
        control._slider.setValue(initial + 1)
        assert control._spin.value() == initial + 1
        control._spin.setValue(initial - 1)
        assert control._slider.value() == initial - 1
    assert lines.values[0].post_filter == line_filter(kind="glitch", strength_pct=35, param_pct=73)
    # 同一个参数滑条切到拖尾角度后，标签改为角度，工程仍保存百分比。
    choose(stack.kind_combo, "directional_blur")
    stack.param_control._slider.setValue(25)
    assert stack.param_label.text() == "拖尾角度 45°"
    assert lines.values[0].post_filter.filters[0].param_pct == 25


# ------------------------------------------------------------------ 写回工程


@pytest.fixture
def host(qtbot, panel):
    """歌词列表、特效页和主窗口的真实读写方法，不构造完整主窗口。"""
    line_filters = line_filter(kind="film_grain", strength_pct=12)
    track = TimingTrack(lines=[
        TimingLine(chars=[TimingChar("明", 200)], end_ms=800, post_filter_override=line_filters,
                   animation_override=LineAnimationOverride(entry_anim="fade"), wipe_reverse=True),
        TimingLine(chars=[TimingChar("月", 300)], end_ms=900, lit_head_override=False),
        TimingLine(chars=[TimingChar("星", 400)], end_ms=1000),
    ])
    lyrics = lyrics_list.LyricsPanel()
    qtbot.addWidget(lyrics)
    lyrics.set_track(track)
    host = Host(
        track=track, _active_source_index=1, _lyrics_panel=lyrics, _property_panel=panel,
        _track_by_index=lambda index: host.track if index == 1 else None,
        _undo_stack=[], _redo_stack=[], _effect_lines=(0, (), ()),
        _STYLE_UNDO_MERGE_WINDOW_S=SubtitleRenderWindow._STYLE_UNDO_MERGE_WINDOW_S,
    )
    for name in ("_sync_effect_lines", "_show_line_effects", "_on_line_effects_edited", "_reset_line_effects",
                 "_apply_line_effects", "_restore_line_effects", "_refresh_line_effects", "_show_edited_line"):
        setattr(host, name, getattr(SubtitleRenderWindow, name).__get__(host))
    host._refresh_after_display_edit = lambda _index: host._sync_effect_lines()
    lyrics.lineSelectionChanged.connect(host._sync_effect_lines)
    lyrics.lineEffectsRequested.connect(host._show_line_effects)
    lyrics.lineEffectsResetRequested.connect(host._reset_line_effects)
    panel.lineEffectsEdited.connect(host._on_line_effects_edited)
    return host


def test_bulk_edit_preserves_other_effects_and_can_undo(host, panel):
    """只批改后期时保留每行原动画、反向走字和挂载；撤销恢复各自的滤镜。"""
    before = [LineEffects.of(line) for line in host.track.lines]
    host._lyrics_panel._edit_animation_rows([0, 1])
    board = panel._effect_board
    assert board.scope() == "lines" and host._lyrics_panel.selected_lyric_rows() == [0, 1]
    panel.select_effect("post_filter")
    board.lines.set_mode("post_filter", "own")
    choose(board.lines.stack.kind_combo, "turbulence")
    choose(board.lines.stack.turbulence_combo, "heat_haze")
    panel.flush_line_effects()
    chosen = [line.post_filter_override for line in host.track.lines[:2]]
    assert chosen[0] == chosen[1] and chosen[0].filters[0].turbulence_preset == "heat_haze"
    assert [replace(LineEffects.of(line), post_filter=None) for line in host.track.lines] == [
        replace(effects, post_filter=None) for effects in before]
    assert "热浪扰动" in host._lyrics_panel.table_widget.item(0, lyrics_list.COL_EFFECT).text()
    while host._undo_stack:
        undo_edit(host._undo_stack, host._redo_stack, host)
    assert [LineEffects.of(line) for line in host.track.lines] == before
    assert board.lines.effects == tuple(before[:2])
    while host._redo_stack:
        redo_edit(host._undo_stack, host._redo_stack, host)
    assert [line.post_filter_override for line in host.track.lines[:2]] == chosen


def test_continuous_edits_of_one_control_undo_in_one_step(host, panel):
    host._show_line_effects([2])
    editor = panel._effect_board.lines
    editor.set_mode("entry", "own")
    start = LineEffects.of(host.track.lines[2])
    for value in (400, 500, 600):
        editor.durations["entry"].setValue(value)
        panel.flush_line_effects()
    assert len(host._undo_stack) == 2
    undo_edit(host._undo_stack, host._redo_stack, host)
    assert LineEffects.of(host.track.lines[2]) == start
    assert editor.durations["entry"].value() == start.animation.entry_duration_ms


def test_changing_selection_saves_the_pending_edit_to_the_old_line(host, panel, qtbot):
    host._show_line_effects([1])
    editor = panel._effect_board.lines
    editor.set_mode("entry", "own")
    editor.durations["entry"].setValue(870)
    host._lyrics_panel.select_rows([2])
    qtbot.waitUntil(lambda: editor.rows == (2,))
    assert host.track.lines[1].animation_override.entry_duration_ms == 870
    assert host.track.lines[2].animation_override is None and editor.mode("entry") == "follow"


def test_edit_after_source_switch_keeps_new_track_untouched(host, panel):
    host._show_line_effects([0])
    editor = panel._effect_board.lines
    host.track = TimingTrack(lines=[TimingLine(chars=[TimingChar("乙", 0)], end_ms=500)])
    editor.set_mode("volume", "off")
    assert LineEffects.of(host.track.lines[0]) == PLAIN and not host._undo_stack


def test_reset_restores_every_line_effect_but_keeps_wipe_direction(host):
    host._lyrics_panel.lineEffectsResetRequested.emit([0, 1])
    first, second, _third = (LineEffects.of(line) for line in host.track.lines)
    assert first == LineEffects(wipe_reverse=True) and second == PLAIN
    assert len(host._undo_stack) == 1
    undo_edit(host._undo_stack, host._redo_stack, host)
    assert host.track.lines[1].lit_head_override is False
    assert host.track.lines[0].post_filter_override is not None
