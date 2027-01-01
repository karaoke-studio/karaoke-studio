import pytest
from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QLabel

from krok_helper import localization
from krok_helper.subtitle_render.domain.models import Style, TitleOverlay
from krok_helper.subtitle_render.domain.timing import TimingChar, TimingLine, TimingTrack
from krok_helper.subtitle_render.frontend.properties.color_controls import _ColorDialog
from krok_helper.subtitle_render.frontend.properties.pages.registry import PROPERTY_PAGE_DEFINITIONS
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel, retranslate_properties
from krok_helper.subtitle_render.frontend.properties.text import t
from post_filter_fixture import filter_style, first_filter, line_filter


def _use_catalog(monkeypatch, language):
    translator = None
    if language != "zh_CN":
        translator = localization.load_catalog(language)
    monkeypatch.setattr(localization, "_catalog", translator)


def _line_panel(style, effects, *keys):
    """特效页正在单独编辑一行；依次打开 ``keys``，返回面板和逐行编辑器。"""
    panel = PropertyPanel()
    panel.set_style(style)
    panel.set_effect_lines((0,), (effects,), TimingTrack(lines=[
        TimingLine(chars=[TimingChar("关闭", 0)], end_ms=500)]))
    panel.show_line_effects()
    for key in keys:
        panel.select_effect(key)
    return panel, panel._effect_board.lines


def test_stage_choices_follow_the_language_but_keep_role_names(qapp, monkeypatch):
    from krok_helper.subtitle_render.frontend.properties.controls.stage_picker import StagePicker

    picker = StagePicker()
    for locale, plain, role, line in (
        ("en_US", "Style: Global default", "Style: 关闭", "Line 3 · 2/2"),
        ("ja_JP", "スタイル：全体の既定", "スタイル：关闭", "3 行目 · 2/2"),
        ("zh_CN", "样式：全局默认", "样式：关闭", "第 3 行 · 2/2"),
    ):
        _use_catalog(monkeypatch, locale)
        for current, expected in (("", plain), ("关闭", role)):
            picker.show_styles(["关闭"], current)
            assert picker.button.accessibleName() == expected
        picker.show_lines([(0, "关闭"), (2, "上移")], 2)
        assert picker.button.accessibleName() == line and "关闭" in picker.menu().menuActions()[0].text()


def test_title_tags_are_inserted_at_the_cursor_in_every_language(qapp, monkeypatch):
    from krok_helper.subtitle_render.frontend.properties.titles.settings import ContentGroup

    group = ContentGroup()
    group.sync("AB", [("title", "上移"), ("artist", "关闭"), ("mix", "")])
    try:
        title, artist, custom = (group._flow.itemAt(i).widget() for i in range(group._flow.count()))
        cursor = group.text.textCursor()
        cursor.setPosition(1)
        group.text.setTextCursor(cursor)
        for language in ("en_US", "ja_JP", "zh_CN"):
            _use_catalog(monkeypatch, language)
            localization.refresh_bound_text(group)
            assert (title.text(), artist.text(), custom.text()) == (t("曲名"), t("歌手"), "mix")
            assert "关闭" in artist.toolTip()  # What the file says is never translated.
            artist.click()
        assert group.text.toPlainText() == "A{artist}{artist}{artist}B"
    finally:
        group.close()


def test_deferred_editors_restore_imports_and_prioritize_the_visible_tab(qtbot, monkeypatch):
    from krok_helper.subtitle_render.domain.models import LyricsLayout, SubtitleStyleScheme
    from krok_helper.subtitle_render.domain.roll import RollSegmentConfig
    from krok_helper.subtitle_render.frontend.properties.pages.registry import property_page_index

    panel = PropertyPanel(defer_pages=True)
    qtbot.addWidget(panel)
    list(panel.prepare_pages(defer_editors=True))
    idle = panel.prepare_optional_controls()
    next(idle)
    assert not hasattr(panel, "_font_size_spin")
    writes = []
    panel.styleChanged.connect(writes.append)
    panel.rollConfigChanged.connect(lambda *args: writes.append(args))
    panel.trackTimingChanged.connect(lambda *args: writes.append(args))
    panel.set_style(Style(
        custom_style_schemes={"Alice": SubtitleStyleScheme(font_size_px=72)},
        layouts=[LyricsLayout(name="Test", line_gap_px=47)],
        viewport_offset_x=23,
        line_lead_in_ms=1234,
    ))
    panel.set_roles(["Alice"])
    panel.set_current_scheme_key("custom:Alice", prefer_before_state=True)
    panel.set_output_size(1280, 720)
    panel.select_layout_index(1)
    panel.set_timing_context(["T1", "T2"], [True, False], [None, {"line_lead_in_ms": 456}])
    panel.set_rolls_state(RollSegmentConfig(enabled=True, duration_ms=4700), None)
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    panel.show()
    assert panel._page_timer.isActive()
    panel.setCurrentIndex(property_page_index("rolls"))
    panel._advance_visible_page()
    panel.hide()
    assert not panel._page_timer.isActive()
    panel.set_rolls_state(RollSegmentConfig(enabled=True, duration_ms=5200), None)
    panel.show()
    qtbot.waitUntil(lambda: "rolls" not in panel._pending_pages, timeout=15000)
    assert panel._roll_enabled_switches["pre"].isChecked()
    assert panel._roll_duration_spins["pre"].value() == 5.2
    assert "font" in panel._pending_pages
    for route, language in (("layout", "en_US"), ("timing", "ja_JP"), ("font", "zh_CN")):
        _use_catalog(monkeypatch, language)
        retranslate_properties(panel)
        panel.setCurrentIndex(property_page_index(route))
        qtbot.waitUntil(lambda: route not in panel._pending_pages, timeout=15000)
    assert panel.current_scheme_key() == "custom:Alice"
    assert panel._font_size_spin.value() == 72
    assert panel._color_state_combo.currentData() == "before"
    assert panel.current_layout_index() == 1 and panel._line_gap_spin.value() == 47
    assert panel._viewport_x_spin.value() == 23
    assert panel._line_lead_slider.value() == 1234
    assert panel._timing_scope_combo.itemText(1) == "T2"
    panel._timing_scope_combo.setCurrentIndex(1)
    assert panel._line_lead_slider.value() == 456
    assert not writes
    assert panel._role_editor.canvas.isVisible()
    panel._role_editor.set_mode("font")
    assert not writes
    assert panel._font_size_spin.isVisible()
    panel._font_size_spin.setValue(73)
    assert writes[-1].custom_style_schemes["Alice"].font_size_px == 73
    idle.close()


def test_deferred_titles_can_change_projects_while_building(qtbot):
    from krok_helper.subtitle_render.frontend.properties.pages.registry import property_page_index

    panel = PropertyPanel(defer_pages=True)
    qtbot.addWidget(panel)
    list(panel.prepare_pages(defer_editors=True))
    writes = []
    panel.styleChanged.connect(writes.append)
    panel.set_style(Style(title_overlays=[TitleOverlay(name="A"), TitleOverlay(name="B")]))
    panel.setCurrentIndex(property_page_index("title"))
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    panel.show()
    panel._advance_visible_page()
    assert "title" in panel._pending_pages
    panel.set_style(Style(title_overlays=[TitleOverlay(name="C", text_template="current")]))
    qtbot.waitUntil(lambda: "title" not in panel._pending_pages, timeout=15000)
    board = panel._title_board
    assert [title.name for title in board.titles] == ["C"] and board.content.text.toPlainText() == "current"
    assert board.look.scheme.count() > 0 and board.place.layouts.count() > 0
    assert not writes


def test_deferred_effects_use_latest_project_and_language(qtbot, monkeypatch):
    from krok_helper.subtitle_render.frontend.properties import property_panel as pp

    _use_catalog(monkeypatch, "zh_CN")
    warmed = []
    monkeypatch.setattr(pp, "prewarm_color_dialog", lambda: warmed.append(True))
    panel = PropertyPanel(defer_pages=True)
    qtbot.addWidget(panel)
    list(panel.prepare_pages(defer_editors=True))
    panel.setCurrentIndex(pp.property_page_index("background"))
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    panel.show()
    assert panel.count() == 7 and not hasattr(panel, "_entry_anim_combo")
    assert not warmed
    writes = []
    panel.styleChanged.connect(writes.append)
    panel.set_lit_bpm_source_provider(lambda: ("audio", None, 42))
    panel.refresh_lit_bpm_source()
    panel.cancel_lit_bpm_detection()
    idle = panel.prepare_optional_controls()
    for _ in range(60):
        if hasattr(panel, "_entry_anim_combo"):
            break
        next(idle)
    entry = panel._entry_anim_combo
    index = pp.property_page_index("effects")
    panel.setCurrentIndex(index)
    assert panel._page_timer.isActive()
    panel.setCurrentIndex(0)
    assert not panel._page_timer.isActive()
    _use_catalog(monkeypatch, "en_US")
    retranslate_properties(panel)
    panel.set_style(Style(entry_anim="pudding_bounce", scanline_color="#12AB34",
                          scanline_width_px=16, lit_enabled=True, volume_enabled=True,
                          custom_style_schemes={"Alice": pp.SubtitleStyleScheme()}))
    panel.set_roles(["Alice"])
    panel.set_rescaled_style(panel.subtitle_style)
    panel.set_output_size(3840, 2160)
    panel.set_auto_appearance_track(None)
    _use_catalog(monkeypatch, "ja_JP")
    retranslate_properties(panel)
    panel.setCurrentIndex(index)
    qtbot.waitUntil(lambda: "effects" not in panel._pending_pages, timeout=15000)
    list(idle)
    assert warmed == [True]
    assert not panel._page_timer.isActive()
    assert not panel.widget(index).widget().isHidden()
    assert panel._effect_board.track.isVisible()
    assert panel._entry_anim_combo is entry
    assert entry.currentData() == "pudding_bounce"
    assert entry.currentText() == str(t("布丁回弹"))
    assert panel._scanline_color_btn.color == "#12AB34"
    assert panel._scanline_width_spin.value() == 32
    assert panel._scanline_role_combo.findData("Alice") >= 0
    assert panel._lit_bpm_controls._source == ("audio", None, 42)
    assert panel._lit_enabled_switch.isChecked() and panel._volume_enabled_switch.isChecked()
    assert not writes
    panel._scanline_width_spin.setValue(100)
    assert writes[-1].scanline_width_px == 50


@pytest.mark.parametrize("particle", ["note", "moon_jump"])
def test_particle_lifetime_mode_keeps_value_across_languages(qapp, monkeypatch, particle):
    _use_catalog(monkeypatch, "zh_CN")
    panel = PropertyPanel()
    panel.set_style(Style(sing_fx=particle, fx_particle_above_text=True, fx_particle_life_mode="range",
                          fx_particle_life_min_ms=350, fx_particle_life_max_ms=950))
    panel.select_effect("sing")
    writes = []
    panel.styleChanged.connect(writes.append)
    try:
        for locale in ("en_US", "ja_JP", "zh_CN"):
            _use_catalog(monkeypatch, locale)
            retranslate_properties(panel)
            assert panel._fx_sing_combo.currentData() == particle
            assert panel._fx_above_check.isChecked()
            assert panel._fx_above_check.text() == str(t("从文字上方出现"))
            assert panel._fx_above_field.isHidden() == (particle == "moon_jump")
            if particle == "moon_jump":
                assert panel._fx_sing_combo.currentText() == str(t("月牙跃起"))
            combo = panel._fx_life_mode_combo
            assert combo.currentData() == "range"
            assert combo.itemText(combo.findData("range")) == str(t("区间值"))
            assert not panel._fx_life_min_field.isHidden()
            assert not panel._fx_life_max_field.isHidden()
            assert (panel._fx_life_min_spin.value(), panel._fx_life_max_spin.value()) == (350, 950)
        assert not writes
    finally:
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize(("other", "entry_label", "exit_label"), [
    ("fade", "淡入", "淡出"), ("crt", "CRT 开关机", "CRT 开关机"),
    ("signal_glitch", "信号劫持", "信号劫持"), ("vhs_rewind", "VHS 倒带", "VHS 倒带"),
    ("hologram", "全息投影", "全息投影"),
    ("data_decode", "数据解码", "数据解码"), ("text_scramble", "乱码重组", "乱码重组"),
    ("pixel_rebuild", "像素重构", "像素重构"),
    ("dimension_slash", "次元斩", "次元斩"),
    ("iai_slash", "居合斩", "居合斩"),
    ("swallow_return", "燕返", "燕返"),
    ("twin_blades", "二刀流", "二刀流"),
    ("crescent_slash", "弦月斩", "弦月斩"),
    ("sword_rain", "剑雨", "剑雨"),
    ("rift_slash", "断空斩", "断空斩"),
    ("ink_slash", "墨斩", "墨斩"),
    ("lightning_cut", "雷切", "雷切"),
    ("piercing_arrow", "穿云箭", "穿云箭"),
    ("blade_storm", "剑刃风暴", "剑刃风暴"),
    ("snow_moon_flower", "雪月花", "雪月花"),
    ("black_hole", "黑洞引力", "黑洞引力"),
    ("space_fold", "空间折叠", "空间折叠"),
    ("water_refraction", "水面折射", "水面折射"),
    ("mirror_flip", "镜面翻转", "镜面翻转"),
    ("lens_focus", "镜头对焦", "镜头对焦"),
    ("long_exposure", "长曝光", "长曝光"),
    ("backlight", "逆光显影", "逆光显影"),
    ("prism_dispersion", "棱镜色散", "棱镜色散"),
    ("film_burn", "胶片烧录", "胶片烧录"),
    ("eclipse", "月食", "月食"),
    ("ink_bleed", "墨水晕染", "墨水晕染"),
    ("paper_tear", "撕纸", "撕纸"),
    ("neon_tube", "霓虹灯管", "霓虹灯管"),
    ("water_mist", "水波凝聚", "水波凝聚"),
    ("stardust", "星尘消散", "星尘消散"),
    ("iridescent_dust", "幻彩星尘", "幻彩星尘"),
    ("feather_burst", "羽毛爆散", "羽毛爆散"),
    ("petal_burst", "花瓣爆散", "花瓣爆散"),
    ("butterfly_flight", "蝶群纷飞", "蝶群纷飞"),
    ("dandelion_drift", "蒲公英飘散", "蒲公英飘散"),
    ("bubble_pop", "泡沫幻灭", "泡沫幻灭"),
    ("firefly_dance", "流萤夜舞", "流萤夜舞"),
    ("paper_crane", "千纸鹤", "千纸鹤"),
    ("gold_leaf", "金箔飞散", "金箔飞散"),
    ("light_threads", "光丝抽离", "光丝抽离"),
    ("komorebi", "树隙光", "树隙光"),
    ("train_windows", "列车掠影", "列车掠影"),
    ("moonbeam", "月光显影", "月光显影"),
    ("senko_hanabi", "线香花火", "线香花火"),
    ("sumi_flow", "水中墨流", "水中墨流"),
    ("glass_chime", "玻璃风铃", "玻璃风铃"),
    ("chime_sway", "风铃轻摇", "风铃轻摇"),
    ("tidal_wave", "潮汐起落", "潮汐起落"),
    ("string_pluck", "琴弦拨动", "琴弦拨动"),
    ("split_flap", "车站翻牌", "车站翻牌"),
    ("tape_warp", "磁带失真", "磁带失真"),
    ("bell_echo", "平安夜钟声", "平安夜钟声"),
])
def test_cute_effects_keep_selections_across_languages(qapp, monkeypatch, other, entry_label, exit_label):
    """切换全局与逐行菜单的显示语言，已选的入退场、装饰、滤镜及其节奏保持独立。"""
    from krok_helper.subtitle_render.domain.timing import LineAnimationOverride, LinePostFilterOverride
    from krok_helper.subtitle_render.domain.line_effects import LineEffects

    _use_catalog(monkeypatch, "zh_CN")
    style = filter_style(entry_anim="pudding_bounce", exit_anim=other, sing_fx="paw_stamp",
                  post_filter_enabled=True, post_filter_kind="line_boil")
    panel = PropertyPanel()
    panel.set_style(style)
    override = LineAnimationOverride(entry_anim=other, exit_anim="pudding_bounce", sing_fx="paw_stamp")
    line_panel, line = _line_panel(
        style, LineEffects(override, line_filter(kind="line_boil")), "entry", "exit", "sing", "post_filter")
    picks = [
        (panel._entry_anim_combo, "pudding_bounce", "布丁回弹"),
        (panel._exit_anim_combo, other, exit_label),
        (line.combos["entry"], other, entry_label),
        (panel._fx_sing_combo, "paw_stamp", "猫爪点拍"),
        (panel._post_filter_kind_combo, "line_boil", "手绘跳线"),
        (line.combos["exit"], "pudding_bounce", "布丁回弹"),
        (line.combos["sing_fx"], "paw_stamp", "猫爪点拍"),
        (line.stack.kind_combo, "line_boil", "手绘跳线"),
    ]
    writes = []
    panel.styleChanged.connect(writes.append)
    line_panel.lineEffectsEdited.connect(lambda *args: writes.append(args))
    try:
        for locale in ("en_US", "ja_JP", "zh_CN"):
            _use_catalog(monkeypatch, locale)
            retranslate_properties(panel)
            retranslate_properties(line_panel)
            # 歌词恰好和界面文字相同，也按原文显示。
            assert line_panel._effect_board.scope_bar.title.toolTip() == {
                "en_US": "Line 1: 关闭", "ja_JP": "1 行目：关闭", "zh_CN": "第 1 行：关闭"}[locale]
            assert line.modes["entry"].widget("own").text() == {
                "en_US": "Custom", "ja_JP": "個別に設定", "zh_CN": "单独设置"}[locale]
            assert line_panel._effect_board.track.tiles["entry"].value() == str(t(entry_label))
            assert line.section("entry").note.toolTip().startswith({"en_US": "Global: ", "ja_JP": "全体：", "zh_CN": "全局："}[locale])
            for combo, key, source in picks:
                label = str(t(source))
                if key == "eclipse":
                    # 「月食」在中文和日文中同形。
                    assert label == {"zh_CN": "月食", "ja_JP": "月食", "en_US": "Eclipse"}[locale]
                elif key == "snow_moon_flower":
                    assert label == {"zh_CN": "雪月花", "ja_JP": "雪月花", "en_US": "Snow, moon and blossoms"}[locale]
                elif key == "twin_blades":
                    assert label == {"zh_CN": "二刀流", "ja_JP": "二刀流", "en_US": "Twin blades"}[locale]
                elif key == "komorebi":
                    assert label == {"zh_CN": "树隙光", "ja_JP": "木漏れ日", "en_US": "Dappled sunlight"}[locale]
                else:
                    assert locale == "zh_CN" or label != source
                assert combo.currentData() == key and combo.itemText(combo.findData(key)) == label
            assert panel._post_filter_param_label.text() == line.stack.param_label.text() == str(t("换帧节奏"))
        assert not writes
    finally:
        line_panel.close()
        panel.close()
        line_panel.deleteLater()
        panel.deleteLater()


def test_ambient_band_choices_keep_their_assets_and_translate_in_place(qapp, monkeypatch):
    from krok_helper.subtitle_render.domain.band_presets import band_preset
    from krok_helper.subtitle_render.domain.models import style_from_dict, style_to_dict

    _use_catalog(monkeypatch, "zh_CN")
    panel = PropertyPanel()
    panel.set_style(Style())
    emitted = []
    panel.styleChanged.connect(emitted.append)
    combo = panel._line_band_preset_combo
    try:
        for key in ("water_echo", "aurora", "blossom", "ink_hills", "last_train",
                    "light_sticks", "sun_dust", "stars"):
            spec = band_preset(key)
            index = combo.findData(spec.image_spec)
            assert index > 0
            combo.setCurrentIndex(index)
            style = emitted.pop()
            assert style.line_band_enabled and style.line_band_image == spec.image_spec
            assert style.line_band_include_ruby == spec.include_ruby
            assert style.line_band_fill_mode == spec.default_fill_mode
            if key in ("ink_hills", "blossom"):
                assert style.line_band_mid_mode == "stretch"
            panel.set_style(style_from_dict(style_to_dict(style)))
            for lang in ("en_US", "ja_JP", "zh_CN"):
                _use_catalog(monkeypatch, lang)
                retranslate_properties(panel)
                assert combo.currentData() == spec.image_spec
                name = str(t(spec.label))
                assert lang == "zh_CN" or name != spec.label
                assert combo.itemText(index) == panel._line_band_image_label.text() == name
            assert not emitted
    finally:
        panel.close()
        panel.deleteLater()


def test_line_singing_flash_override_survives_language_switch(qapp, monkeypatch):
    from krok_helper.subtitle_render.domain.line_effects import LineEffects
    from krok_helper.subtitle_render.domain.timing import LineAnimationOverride

    _use_catalog(monkeypatch, "zh_CN")
    own = LineEffects(LineAnimationOverride(karaoke_stroke_flash=False))
    panel, line = _line_panel(Style(karaoke_stroke_flash=True), own, "sing")
    writes = []
    panel.lineEffectsEdited.connect(lambda *args: writes.append(args))
    try:
        for language, labels in (("en_US", ["Use global", "Off", "On"]), ("ja_JP", ["全体設定に従う", "オフ", "オン"]),
                                 ("zh_CN", ["跟随全局", "关", "开"])):
            _use_catalog(monkeypatch, language)
            retranslate_properties(panel)
            combo = line.combos["karaoke_stroke_flash"]
            assert [combo.itemText(index) for index in range(combo.count())] == labels
            assert combo.currentData() is False and line.effects == (own,)
        assert not writes
    finally:
        panel.close()
        panel.deleteLater()


def test_post_filter_sampling_mode_and_live_translation(qapp, monkeypatch):
    from krok_helper.subtitle_render.domain.timing import LinePostFilterOverride
    from krok_helper.subtitle_render.domain.line_effects import LineEffects

    panel = PropertyPanel()
    stack = panel._post_filter_stack
    stack.add_kind("grain_clumping")
    assert stack.sampling_combo.currentData() == "dynamic"
    stack.add_kind("microlens")
    assert stack.sampling_combo.currentData() == "static"
    stack.sampling_combo.setCurrentIndex(stack.sampling_combo.findData("dynamic"))
    saved = LinePostFilterOverride(filters=panel.subtitle_style.post_filters)
    assert saved.filters[0].kind == "microlens" and saved.filters[0].sampling_mode == "dynamic"
    line_panel, line = _line_panel(panel.subtitle_style, LineEffects(post_filter=saved), "post_filter")
    writes = []
    panel.styleChanged.connect(writes.append)
    line_panel.lineEffectsEdited.connect(lambda *args: writes.append(args))
    try:
        for locale, label in (("en_US", "Dynamic"), ("ja_JP", "動的"), ("zh_CN", "动态")):
            _use_catalog(monkeypatch, locale)
            retranslate_properties(panel)
            retranslate_properties(line_panel)
            for editor in (stack, line.stack):
                assert not editor.sampling_field.isHidden()
                assert editor.param_label.text() == t("透镜大小")
                assert editor.sampling_combo.currentText() == label
                assert editor.filters() == saved.filters
            assert line.effects[0].post_filter == saved
        assert not writes
        stack.add_kind("film_grain")
        assert stack.sampling_field.isHidden()
    finally:
        line_panel.close()
        panel.close()
        line_panel.deleteLater()
        panel.deleteLater()


def test_scanline_shapes_keep_separate_settings_across_languages(qapp, qtbot, monkeypatch):
    from krok_helper.subtitle_render.frontend.properties.pages.registry import property_page_index

    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    panel.resize(980, 840)
    panel.set_style(Style(scanline_enabled=True, scanline_color="#AABBCC"))
    panel.setCurrentIndex(property_page_index("effects"))
    panel.select_effect("scanline")
    panel.show()
    qapp.processEvents()
    shape = panel._scanline_shape_combo
    controls = panel._scanline_shape_controls
    writes = []
    panel.styleChanged.connect(writes.append)

    for key, color in (("flame", "#AA3311"), ("bubble", "#1133AA"), ("guiding_star", "#22AA33")):
        shape.setCurrentIndex(shape.findData(key))
        assert [name for name, item in controls.items() if not item.group.isHidden()] == [key]
        item = controls[key]
        assert item.mode.currentData() == "inherit" and item.band.isChecked()
        item.mode.setCurrentIndex(item.mode.findData("color"))
        assert not item.color.isHidden() and item.role.isHidden()
        item.color.colorEntered.emit(color)
        item.band.setChecked(key == "bubble")
        assert getattr(writes[-1], f"scanline_{key}_color") == color
        assert getattr(writes[-1], f"scanline_{key}_band_enabled") == (key == "bubble")

    shape.setCurrentIndex(shape.findData("flame"))
    flame = controls["flame"]
    assert flame.color.color == "#AA3311" and not flame.band.isChecked()
    assert panel.subtitle_style.scanline_color == "#AABBCC"
    flame.mode.setCurrentIndex(flame.mode.findData("role"))
    assert flame.color.isHidden() and not flame.role.isHidden()
    assert panel.subtitle_style.scanline_flame_role_name == "__global__"
    writes.clear()
    for locale, label in (("en_US", "Match highlight bar"), ("ja_JP", "バーに合わせる"), ("zh_CN", "跟随扫字线")):
        _use_catalog(monkeypatch, locale)
        retranslate_properties(panel)
        qapp.processEvents()
        assert flame.band.isVisible() and flame.band.width() >= flame.band.minimumSizeHint().width()
        assert flame.mode.itemText(flame.mode.findData("inherit")) == label
        assert flame.band.text() == t("同时绘制文字高亮扫字线")
        assert flame.mode.currentData() == "role" and not flame.band.isChecked()
        assert shape.currentData() == "flame"
    assert not writes


def test_starburst_mode_switch_and_live_translation(qapp, monkeypatch):
    from krok_helper.subtitle_render.domain.timing import LinePostFilterOverride
    from krok_helper.subtitle_render.domain.line_effects import LineEffects

    panel = PropertyPanel()
    style = filter_style(post_filter_enabled=True, post_filter_kind="starburst")
    panel.set_style(style)
    mode = panel._post_filter_starburst_mode_combo
    mode.setCurrentIndex(mode.findData("twinkle"))
    assert first_filter(panel.subtitle_style).starburst_mode == "twinkle"
    saved = line_filter(kind="starburst", starburst_mode="twinkle")
    line_panel, line = _line_panel(style, LineEffects(post_filter=saved), "post_filter")
    writes = []
    panel.styleChanged.connect(writes.append)
    try:
        for locale, label in (("en_US", "Twinkle"), ("ja_JP", "またたき"), ("zh_CN", "闪烁")):
            _use_catalog(monkeypatch, locale)
            retranslate_properties(panel)
            retranslate_properties(line_panel)
            assert not panel._post_filter_starburst_mode_field.isHidden()
            assert not line.stack.starburst_field.isHidden()
            assert mode.currentText() == line.stack.starburst_combo.currentText() == label
            assert mode.currentData() == line.stack.starburst_combo.currentData() == "twinkle"
            assert line.effects[0].post_filter == saved
        assert not writes
        panel.set_style(filter_style(post_filter_kind="wave"))
        assert panel._post_filter_starburst_mode_field.isHidden()
    finally:
        line_panel.close()
        panel.close()
        line_panel.deleteLater()
        panel.deleteLater()


def test_wind_and_burn_directions_survive_language_change(qapp, monkeypatch):
    """在已打开的全局、段首尾和逐行设置中切换语言，检查标题、方向值与工程写回。"""
    from krok_helper.subtitle_render.domain.timing import LineAnimationOverride
    from krok_helper.subtitle_render.domain.line_effects import LineEffects

    _use_catalog(monkeypatch, "zh_CN")
    style = Style(entry_anim="wind_dissolve", exit_anim="burn_erosion",
                  section_edge_anim_enabled=True, section_head_anim="burn_erosion", section_tail_anim="wind_dissolve",
                  wind_entry_direction="left", burn_exit_direction="up",
                  burn_entry_direction="right", wind_exit_direction="down")
    panel = PropertyPanel()
    panel.set_style(style)
    line_panel, line = _line_panel(style, LineEffects(LineAnimationOverride(
        entry_anim="burn_erosion", exit_anim="wind_dissolve", burn_entry_direction="up")), "exit", "entry")
    names = {"wind_entry_direction": "风化入场方向", "burn_entry_direction": "燃烧入场方向",
             "wind_exit_direction": "风化退场方向", "burn_exit_direction": "燃烧退场方向"}
    writes = []
    panel.styleChanged.connect(writes.append)
    try:
        for language in ("en_US", "ja_JP", "zh_CN"):
            _use_catalog(monkeypatch, language)
            retranslate_properties(panel)
            retranslate_properties(line_panel)
            for name, title in names.items():
                picker = panel._animation_direction_combos[name]
                field = panel._animation_direction_fields[name]
                # 段首段尾单独用到的方向，只在编辑那一端时显示。
                panel.select_effect("entry" if "entry" in name else "exit")
                assert not field.isHidden()
                translated = str(t(title))
                if language != "zh_CN":
                    assert translated != title
                assert field.findChild(QLabel).text() == translated
                assert picker.currentData() == getattr(style, name)
                line_picker = line.directions[name]
                assert line_picker.parentWidget().findChild(QLabel).text() == translated
                assert line_picker.itemText(line_picker.findData("left")) == picker.itemText(picker.findData("left"))
                assert line_picker.itemText(line_picker.findData("left")) == str(t("向左"))
            assert line.effects[0].animation.burn_entry_direction == "up"
            assert line.effects[0].animation.wind_exit_direction is None
        assert not writes
        # 手动改动入场只更新所选效果的入场值。
        picker = panel._animation_direction_combos["wind_entry_direction"]
        picker.setCurrentIndex(picker.findData("down"))
        assert panel.subtitle_style.wind_entry_direction == "down" and panel.subtitle_style.burn_exit_direction == "up"
    finally:
        line_panel.close()
        panel.close()
        line_panel.deleteLater()
        panel.deleteLater()


def test_stroke_sync_labels_follow_language_without_changing_role(qapp, monkeypatch):
    _use_catalog(monkeypatch, "zh_CN")
    panel = PropertyPanel()
    panel.show()
    try:
        editor = panel._role_editor
        editor._pick(1, "main", "stroke2")
        toggle = editor.stroke_sync["stroke2"]
        switch = editor.stroke_sync["stroke2_enabled"]
        blur = editor.stroke_sync["stroke2_blur"]
        spin = editor.stroke_blur["stroke2"]
        blur.click()
        spin.setValue(120)
        toggle.click()
        writes = []
        panel.styleChanged.connect(writes.append)
        for language in ("en_US", "ja_JP", "zh_CN"):
            _use_catalog(monkeypatch, language)
            retranslate_properties(panel)
            qapp.processEvents()
            assert toggle.isVisible() and not toggle.isChecked()
            assert toggle.text() == t("同步宽度")
            assert toggle.accessibleName() == t("同步描边 2 宽度")
            assert switch.isVisible() and switch.isChecked()
            assert blur.isVisible() and not blur.isChecked() and spin.value() == 120
            assert blur.text() == t("同步柔化")
            assert blur.accessibleName() == t("同步描边 2 柔化")
            assert editor.blur_row.rect().contains(blur.geometry())
            assert spin.geometry().right() < blur.geometry().left()
            assert switch.text() == t("同步启用状态")
            assert switch.accessibleName() == t("同步描边 2 启用状态")
            assert editor.quick.rect().contains(switch.geometry())
            assert not switch.geometry().intersects(toggle.geometry())
            assert editor.quick.rect().contains(toggle.geometry())
            assert panel._current_color_state_key() == "before"
        assert not writes
    finally:
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize("layer,labels", [
    ("shadow", ("同步柔化", "同步扩张", "同步阴影柔化", "同步阴影扩张")),
    ("glow", ("同步浓度", "同步强度", "同步发光浓度", "同步发光强度")),
])
def test_shadow_sync_labels_fit_and_follow_language_without_edits(qapp, monkeypatch, layer, labels):
    _use_catalog(monkeypatch, "zh_CN")
    panel = PropertyPanel()
    panel.resize(950, 740)
    panel.show()
    try:
        panel.set_style(Style(decoration_kind="both"))
        panel._role_editor._pick(1, "main", layer)
        checks = panel._glow_sync if layer == "glow" else panel._shadow_size_sync
        first, second = checks.values()
        first.click()
        writes = []
        panel.styleChanged.connect(writes.append)
        for language in ("en_US", "ja_JP", "zh_CN"):
            _use_catalog(monkeypatch, language)
            retranslate_properties(panel)
            qapp.processEvents()
            assert first.text() == t(labels[0]) and first.accessibleName() == t(labels[2])
            assert second.text() == t(labels[1]) and second.accessibleName() == t(labels[3])
            assert not first.isChecked() and second.isChecked()
            enabled = panel._glow_enabled_check if layer == "glow" else panel._shadow_enabled_check
            controls = [enabled, panel._decoration_sync_check, first, second]
            for check in controls:
                assert check.isVisible() and panel._decoration_type_row.rect().contains(check.geometry())
                assert check.width() >= check.sizeHint().width()
            assert all(a.geometry().right() < b.geometry().left() for a, b in zip(controls, controls[1:]))
        assert not writes
    finally:
        panel.close()
        panel.deleteLater()


def test_role_sample_window_keeps_geometry_custom_name_and_render_on_language_change(qapp, monkeypatch):
    _use_catalog(monkeypatch, "zh_CN")
    panel = PropertyPanel()
    panel.show()
    preview = panel._role_editor
    role = "布局 <b>歌手</b> " + "長い名前" * 8
    panel.set_roles([role])
    panel.set_current_scheme_key("custom:" + role)
    preview.script._buttons["latin"].click()
    QTest.keyClick(preview.canvas, Qt.Key.Key_Space)
    window = preview._sample_window
    try:
        window.resize(290, 230)
        window.move(60, 75)
        qapp.processEvents()
        geometry = window.frameGeometry()
        sample_requests = []
        monkeypatch.setattr(
            window.canvas, "request_sample", lambda *args: sample_requests.append(args)
        )
        for language in ("en_US", "ja_JP", "zh_CN"):
            _use_catalog(monkeypatch, language)
            retranslate_properties(panel)
            qapp.processEvents()
            assert window is preview._sample_window and window.isVisible()
            title = t("样式预览 · {name}", name=role)
            assert window.windowTitle() == window.titleBar.titleLabel.toolTip() == title
            assert window.titleBar.titleLabel.textFormat() == Qt.TextFormat.PlainText
            assert window.titleBar.closeBtn.accessibleName() == t("关闭样字预览")
            assert preview.canvas.accessibleDescription() == t(
                "配色时左右键切换走字前后，上下键选择注音或主文字。右键或按回车打开独立预览。"
            )
            assert window.frameGeometry() == geometry
            assert window.titleBar.closeBtn.geometry().right() == window.titleBar.rect().right()
            assert sample_requests == []  # 切换语言不得重新渲染样字
            assert preview.canvas.script == "latin"
        panel.set_role_sample_context_allowed(False)
        _use_catalog(monkeypatch, "ja_JP")
        retranslate_properties(panel)
        assert not window.isVisible()
        assert window.windowTitle() == t("样式预览 · {name}", name=role)
        panel.set_role_sample_context_allowed(True)
        assert window.isVisible() and window.frameGeometry() == geometry
        panel.set_current_scheme_key("global")
        preview.script._buttons["japanese"].click()
        _use_catalog(monkeypatch, "en_US")
        retranslate_properties(panel)
        assert window.windowTitle() == "Style preview · Global default"
        assert preview.canvas.script == "japanese"
    finally:
        window.close()
        panel.close()


def test_apply_to_roles_keeps_choices_and_label_widths_on_language_change(qapp, monkeypatch):
    from krok_helper.subtitle_render.domain.models import TITLE_GLOBAL_SCHEME

    _use_catalog(monkeypatch, "zh_CN")
    panel = PropertyPanel()
    panel.set_style(Style(title_overlays=[TitleOverlay(text_template="A", scheme_name=TITLE_GLOBAL_SCHEME)]))
    panel.set_roles(["A", "上移", "B"])
    panel.set_current_scheme_key("custom:A")
    panel._apply_to_roles_button.click()
    dialog = panel._appearance_dialog
    dialog.presets["size"].click()
    dialog.subjects["ruby"].click()
    dialog.scripts["latin"].click()
    dialog.set_checked_names(["上移"])
    edits = []
    panel.styleChanged.connect(edits.append)
    for language in ("en_US", "ja_JP", "zh_CN"):
        _use_catalog(monkeypatch, language)
        retranslate_properties(panel)
        qapp.sendEvent(dialog, QEvent(QEvent.Type.LanguageChange))
        qapp.processEvents()
        assert dialog.value() == ["上移"]
        assert dialog.fields() == {"font_size_px"}
        assert dialog.presets["font"].text() == t("字体和字号")
        assert all(b.width() >= b.minimumSizeHint().width() for b in dialog.presets.values())
        assert panel._apply_to_roles_button.text() == t("批量应用")
        assert panel._title_board.look.scheme.currentText() == t("跟随全局默认")
    assert not edits
    dialog.reject()
    panel.close()


def test_property_language_switch_keeps_role_title_and_navigation(qapp, monkeypatch):
    _use_catalog(monkeypatch, "zh_CN")
    panel = PropertyPanel()
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    panel.resize(320, 760)
    panel.show()
    panel.set_style(Style(title_overlays=[TitleOverlay(name="布局", text_template="标题 {artist}")]))
    panel.merge_roles(["布局"])
    panel.set_current_scheme_key("custom:布局")
    style = panel.subtitle_style
    board = panel._title_board
    edits = []
    panel.styleChanged.connect(edits.append)
    for language in ("en_US", "ja_JP", "zh_CN"):
        _use_catalog(monkeypatch, language)
        retranslate_properties(panel)
        qapp.processEvents()
        assert panel.subtitle_style is style
        assert panel.current_scheme_key() == "custom:布局"
        assert panel._singer_combo.currentText() == "布局"
        assert panel._singer_combo.itemText(0) == t("全局默认")
        assert board.track.rows[0].name == "布局"
        assert board.content.text.toPlainText() == "标题 {artist}"
        for index, page in enumerate(PROPERTY_PAGE_DEFINITIONS):
            tab = panel._navigation.widget(page.route_key)
            assert tab.text() == tab.accessibleName() == t(page.label)
            assert tab.width() >= tab.sizeHint().width()
            tab.click()
            assert panel.currentIndex() == index
        panel.setCurrentIndex(0)
        qapp.processEvents()
        for width in (320, 620, 880):
            panel.resize(width, 760)
            qapp.processEvents()
            if width == 880:
                shortcut, = panel._role_targets.buttons
                assert shortcut.isVisible() and shortcut.isChecked()
                assert shortcut.text() == shortcut.accessibleName() == "布局"
            for index in range(panel._role_navigation_layout.count()):
                button = panel._role_navigation_layout.itemAt(index).widget()
                assert button.isVisible()
                left = button.mapTo(panel, QPoint()).x()
                assert 0 <= left < left + button.width() <= panel.width()
                assert panel._role_navigation.rect().contains(button.geometry())
    assert edits == []
    panel.close()


def test_line_width_checkboxes_apply_to_all_layouts_and_retranslate(qapp, monkeypatch):
    from krok_helper.subtitle_render.domain.models import LyricsLayout

    _use_catalog(monkeypatch, "zh_CN")
    panel = PropertyPanel()
    try:
        panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        panel.resize(320, 760)
        panel.show()
        panel.setCurrentIndex(1)
        panel._layout_project_section.set_expanded(True)
        panel.set_style(Style(layouts=[LyricsLayout(name="A"), LyricsLayout(name="B")]))
        panel.select_layout_index(1)
        ruby = panel._include_ruby_in_line_width_check
        band = panel._include_band_in_line_width_check
        assert not ruby.isChecked() and not band.isChecked()
        band_tip = band.toolTip()
        layouts = panel.subtitle_style.layouts
        writes = []
        panel.styleChanged.connect(writes.append)
        band.setChecked(True)
        assert len(writes) == 1 and writes[0].include_band_in_line_width
        assert not writes[0].include_ruby_in_line_width
        ruby.setChecked(True)
        assert len(writes) == 2 and writes[1].include_ruby_in_line_width
        assert writes[1].include_band_in_line_width
        assert panel.subtitle_style.layouts == layouts
        writes.clear()
        for index, language in enumerate(("en_US", "ja_JP", "zh_CN")):
            panel.select_layout_index(index)
            _use_catalog(monkeypatch, language)
            retranslate_properties(panel)
            qapp.processEvents()
            for switch, label in ((ruby, "行宽包含注音"), (band, "行宽包含背景带")):
                assert switch.isChecked() and switch.text() == t(label)
                assert language == "zh_CN" or switch.text() != label
                assert switch.width() >= switch.sizeHint().width()
            assert band.toolTip() == t(band_tip)
            assert language == "zh_CN" or band.toolTip() != band_tip
        assert not writes
        panel._vertical_check.setChecked(True)
        assert not ruby.isEnabled() and not band.isEnabled()
        panel._vertical_check.setChecked(False)
        assert all(s.isEnabled() and s.isChecked() for s in (ruby, band))
        ruby.setChecked(False)
        assert not panel.subtitle_style.include_ruby_in_line_width
        assert panel.subtitle_style.include_band_in_line_width
        panel.set_style(Style())
        assert not band.isChecked()
    finally:
        panel.close()


def test_property_popover_and_prewarmed_color_dialog_retranslate(qapp, monkeypatch):
    _use_catalog(monkeypatch, "en_US")
    panel = PropertyPanel()
    popover = panel._timing_help_hover_filters["line_lead_in_ms"]._ensure_popover()
    english = popover._summary_label.text()
    assert english != popover._spec.summary
    color = _ColorDialog(QColor("#445566"))
    english_title = color.windowTitle()
    _use_catalog(monkeypatch, "ja_JP")
    retranslate_properties(panel)
    qapp.sendEvent(popover, QEvent(QEvent.Type.LanguageChange))
    qapp.sendEvent(color, QEvent(QEvent.Type.LanguageChange))
    assert popover._summary_label.text() == t(popover._spec.summary)
    assert popover._summary_label.text() != english
    assert color.windowTitle() == t("选择颜色") != english_title
    assert color.currentColor().name() == "#445566"
    color.close()
    panel.close()


def test_open_preset_libraries_keep_filtered_checked_rows(qapp, monkeypatch):
    from krok_helper.subtitle_render.domain.models import LyricsLayout, SubtitleStyleScheme
    from krok_helper.subtitle_render.frontend.properties.layout_library_dialog import LayoutLibraryDialog
    from krok_helper.subtitle_render.frontend.properties.preset_manager import StylePreset, StylePresetManagerDialog
    from krok_helper.subtitle_render.settings.layout_presets import LayoutPreset

    _use_catalog(monkeypatch, "zh_CN")
    preset = StylePreset(name="时间", preset_id="my-style")
    styles = StylePresetManagerDialog({"my-style": preset}, SubtitleStyleScheme(), "布局")
    layouts = LayoutLibraryDialog([LayoutPreset(LyricsLayout(name="时间", layout_id="my-layout"))])
    rows = [styles._preset_list.item(0), layouts._list.item(0)]
    for dialog, row in zip((styles, layouts), rows):
        dialog._filter_edit.setText("时间")
        row.setCheckState(Qt.CheckState.Checked)
    original = [rows[0].text(), rows[1].toolTip()]
    _use_catalog(monkeypatch, "en_US")
    for dialog, row in zip((styles, layouts), rows):
        qapp.sendEvent(dialog, QEvent(QEvent.Type.LanguageChange))
        assert dialog._filter_edit.text() == "时间"
        assert row.checkState() == Qt.CheckState.Checked
    assert styles._preset_list.item(0) is rows[0] and layouts._list.item(0) is rows[1]
    for current, previous in zip((rows[0].text(), rows[1].toolTip()), original):
        assert "时间" in current and current != previous
    styles.close()
    layouts.close()


def test_radial_gradient_dialog_retranslates(qapp, monkeypatch):
    _use_catalog(monkeypatch, "en_US")
    panel = PropertyPanel()
    panel._fill_mode_pill._buttons["gradient_radial"].click()
    panel._radial_expand_btn.click()
    dialog = panel._radial_gradient_dialog
    dialog.rotation_spin.setValue(32.5)
    dialog.flush_edits()
    dialog.mode_pill._buttons["color"].click()
    dialog.guides_combo.setCurrentIndex(dialog.guides_combo.findData("all"))
    dialog.pad.zoom_view(1.25)
    edits = []
    dialog.fillEdited.connect(edits.append)
    assert dialog.mode_pill._buttons["color"].text() == "Color"
    assert dialog.shortcuts.text().startswith("C toggles")
    assert dialog.guides_combo.accessibleName() == "Contours"
    assert dialog.rotation_spin.accessibleName() == "Radial gradient rotation"
    assert dialog.windowTitle() == "Radial gradient"
    assert dialog.target_label.text().startswith("Editing: ")
    _use_catalog(monkeypatch, "ja_JP")
    qapp.sendEvent(dialog, QEvent(QEvent.Type.LanguageChange))
    assert dialog.windowTitle() == t("径向渐变") != "Radial gradient"
    assert dialog.target_label.text().startswith("編集中：")
    assert dialog.rotation_spin.accessibleName() == "放射状グラデーションの回転角度"
    assert dialog.rotation_spin.value() == panel._current_paint_fill().radial_rotation_deg == 32.5
    assert dialog.mode_pill._buttons["color"].text() == "色"
    assert dialog.shortcuts.text().startswith("C で形状")
    assert dialog.guides_combo.currentText() == "すべて"
    assert "ひし形" in dialog.hints.currentWidget().text()
    assert dialog.pad.view_zoom == 1.25
    dialog.resize(580, 625)
    qapp.processEvents()
    canvas_size = dialog.pad.size()
    for mode in ("shape", "color"):
        dialog.mode_pill._buttons[mode].click()
        qapp.processEvents()
        hint = dialog.hints.currentWidget()
        assert hint.height() >= hint.heightForWidth(hint.width())
        assert dialog.pad.size() == canvas_size
    _use_catalog(monkeypatch, "zh_CN")
    qapp.sendEvent(dialog, QEvent(QEvent.Type.LanguageChange))
    assert dialog.guides_combo.currentText() == "全部"
    assert dialog.shortcuts.text().startswith("C 切换形状和颜色")
    assert dialog.guides_combo.currentData() == "all"
    assert dialog.pad.view_zoom == 1.25 and dialog.pad.color_mode
    assert not edits
    dialog.close()
    panel.close()


def test_gradient_controls_keep_colors_and_labels_across_languages(qapp, monkeypatch):
    from krok_helper.subtitle_render.domain.timing import LinePostFilterOverride, PostFilterEntry
    from krok_helper.subtitle_render.domain.line_effects import LineEffects
    from krok_helper.subtitle_render.frontend.properties.pages import post_filter_stack

    saved = LinePostFilterOverride(filters=(PostFilterEntry("gradient_map"), PostFilterEntry("posterize")))
    panel, line = _line_panel(Style(), LineEffects(post_filter=saved), "post_filter")
    stack = line.stack
    writes = []
    stack.filtersChanged.connect(writes.append)

    def pick(current, parent, title, *, rgb_only):
        assert rgb_only and current == QColor(saved.filters[0].gradient_colors[1])
        return QColor("#0A20CC")

    monkeypatch.setattr(post_filter_stack, "_select_color", pick)
    try:
        panel.resize(480, 500)
        panel.show()
        stack.gradient_buttons[1].click()
        assert len(writes) == 1
        assert line.effects[0].post_filter.filters[0].gradient_colors == ("#151337", "#0A20CC", "#FFDE96")
        for locale in ("en_US", "ja_JP", "zh_CN"):
            _use_catalog(monkeypatch, locale)
            retranslate_properties(panel)
            qapp.processEvents()
            assert stack.gradient_field.isVisible()
            assert stack.gradient_buttons[1].accessibleName() == t("中间调")
            assert stack.param_label.text() == t("中间调位置 {value:g}%", value=50)
            assert stack.selected_entry().gradient_colors[1] == "#0A20CC"
            stack.select_kind("posterize")
            assert stack.gradient_field.isHidden()
            assert stack.param_label.text() == t("每通道 {count} 级", count=7)
            stack.select_kind("gradient_map")
        assert len(writes) == 1
        stack.add_kind("radial_blur")
        assert stack.selected_entry().trigger == "transition"
    finally:
        panel.close()


def test_line_filter_stack_scrolls_and_retranslates_without_edits(qapp, monkeypatch):
    from krok_helper.subtitle_render.domain.timing import (
        POST_FILTER_PIPELINE_ORDER, LinePostFilterOverride, PostFilterEntry,
    )
    from krok_helper.subtitle_render.domain.line_effects import LineEffects

    saved = LinePostFilterOverride(filters=tuple(PostFilterEntry(k) for k in POST_FILTER_PIPELINE_ORDER))
    panel, line = _line_panel(Style(), LineEffects(post_filter=saved), "post_filter")
    stack = line.stack
    writes = []
    stack.filtersChanged.connect(writes.append)
    try:
        panel.resize(480, 440)
        panel.show()
        stack.select_kind("starburst")
        for locale in ("en_US", "ja_JP", "zh_CN"):
            _use_catalog(monkeypatch, locale)
            retranslate_properties(panel)
            qapp.processEvents()
            assert stack._performance_note.isVisible()
            assert stack._performance_note.text() == t("同时启用多个滤镜可能让预览卡顿、导出变慢。")
            assert stack._pin_note.text() == t("手绘跳线为正文和音量柱描边，固定最先处理，不参与排序。")
            assert {"en_US": "level bars", "ja_JP": "音量バー", "zh_CN": "音量柱"}[locale] in stack.kind_combo.toolTip()
            assert stack.add_button.toolTip() == t("已添加全部滤镜")
            for key, caption in (("oil_paint", t("笔触大小")), ("liquid_edge", t("融合半径")),
                                 ("pixel_smear", t("拖拽角度 {angle:g}°", angle=0)),
                                 ("afterimage", t("残像时长 {ms} 毫秒", ms=204))):
                stack.select_kind(key)
                assert stack.param_label.text() == caption
                assert stack.kind_combo.currentData() == key
            stack.select_kind("starburst")
            assert stack.selected_kind() == "starburst" and line.effects[0].post_filter == saved
            assert panel.widget(3).verticalScrollBar().maximum() > 0
        assert not writes
    finally:
        panel.close()


def test_open_animation_search_retranslates_and_preserves_query(qapp, monkeypatch):
    from krok_helper.subtitle_render.domain.line_effects import LineEffects

    _use_catalog(monkeypatch, "zh_CN")
    panel, line = _line_panel(Style(), LineEffects().with_choices(entry_anim="fade"), "entry")
    before = line.effects
    menu = line.combos["entry"].build_grouped_menu()
    try:
        menu.exec(QPoint(50, 50))
        menu._search.setText("zoom")
        for locale in ("en_US", "ja_JP", "zh_CN"):
            _use_catalog(monkeypatch, locale)
            qapp.sendEvent(menu, QEvent(QEvent.Type.LanguageChange))
            assert menu._search.placeholderText() == menu._search.accessibleName() == t("输入以筛选特效")
            assert menu._empty_hint.text() == t("未找到匹配的特效")
            assert menu._search.text() == "zoom"
            assert menu.visible_option_texts() == (["Random zoom"] if locale == "en_US" else [])
            assert line.effects == before
        menu._search.clear()
        assert "随机缩放" in menu.visible_option_texts()
    finally:
        menu.close()
        panel.close()


def test_animation_category_tabs_and_headers_localize_across_languages(qapp, monkeypatch):
    """出入场下拉菜单的分类页与分组标题在英/日文下均正常翻译且不触发工程写回。"""
    from krok_helper.subtitle_render.domain.effect_catalog import (
        ENTRY_ANIMATION_GROUPS, EXIT_ANIMATION_GROUPS,
    )

    _use_catalog(monkeypatch, "zh_CN")
    panel = PropertyPanel()
    writes = []
    panel.styleChanged.connect(writes.append)
    try:
        for locale in ("en_US", "ja_JP", "zh_CN"):
            _use_catalog(monkeypatch, locale)
            retranslate_properties(panel)
            for combo, groups in (
                (panel._entry_anim_combo, ENTRY_ANIMATION_GROUPS),
                (panel._exit_anim_combo, EXIT_ANIMATION_GROUPS),
            ):
                menu = combo.build_grouped_menu()
                try:
                    menu.exec(combo.mapToGlobal(combo.rect().bottomLeft()))
                    qapp.processEvents()
                    buttons = menu.tab_strip.buttons()
                    assert list(buttons) == ["all", *(g.key for g in groups)]
                    assert all(button.width() >= button.label_width() for button in buttons.values())
                    assert buttons["all"].text() == str(t("全部"))
                    for group in groups:
                        tab_text = buttons[group.key].text()
                        header_text = str(t(group.header_label))
                        assert tab_text == str(t(group.tab_label))
                        assert buttons[group.key].accessibleName() == header_text
                        if locale == "en_US":
                            assert tab_text != group.tab_label
                            assert header_text != group.header_label
                        elif locale == "ja_JP":
                            assert header_text != group.header_label
                finally:
                    menu.close()
                    menu.deleteLater()
        assert not writes
    finally:
        panel.close()
        panel.deleteLater()


def test_larger_layout_window_switches_language_without_editing(qapp, monkeypatch):
    from qfluentwidgets import CheckBox

    from krok_helper.subtitle_render.domain.models import LyricsLayout

    panel = PropertyPanel()
    panel.set_style(Style(layouts=[LyricsLayout(name="上移", line_offsets_y=[14, 0])]))
    panel.select_layout_index(1)
    panel.set_layout_usage_provider(lambda: {"上移": (3, 0)})
    writes = []
    panel.styleChanged.connect(writes.append)
    panel._open_layout_editor()
    editor = panel._layout_editor
    try:
        for language, mode, guides, back, usage in (
            ("en_US", "Free layout", "Guides", "Move back here", "3 pages"),
            ("ja_JP", "自由配置", "ガイド", "ここに戻す", "3 ページ"),
            ("zh_CN", "自由布局", "辅助线", "移回这里", "3 个页面"),
        ):
            _use_catalog(monkeypatch, language)
            qapp.sendEvent(editor, QEvent(QEvent.Type.LanguageChange))
            assert editor.windowTitle() == t("布局编辑器")
            assert panel._layout_combo.currentText() == "上移"
            assert panel._layout_mode_combo.currentText() == mode
            assert guides in [box.text() for box in editor.findChildren(CheckBox)]
            assert usage in editor.usage_label.text()
            retranslate_properties(panel)
            assert editor.return_button.text() == back
            assert panel._layout_stage.draft.line_offsets_y == [14, 0]
        assert not writes
    finally:
        editor.reject()
        panel.close()
        panel.deleteLater()


def test_layout_page_canvas_switches_language_without_editing(qapp, monkeypatch):
    panel = PropertyPanel()
    writes = []
    panel.styleChanged.connect(writes.append)
    stage = panel._layout_stage
    stage.canvas.set_selection({1})
    before = stage.draft
    try:
        for language, hint, expand in (
            ("en_US", "Click a row or its ruby", "Edit in a larger window"),
            ("ja_JP", "行やルビをクリック", "大きなウィンドウで編集"),
            ("zh_CN", "点击歌词行或注音", "放大编辑"),
        ):
            _use_catalog(monkeypatch, language)
            retranslate_properties(panel)
            assert stage.status.text().startswith(hint)
            assert stage.expand.toolTip() == stage.expand.accessibleName() == expand
            assert stage.canvas.selection == {1}
            assert panel._layout_inspector.page is panel._layout_row_group
            assert panel._layout_inspector.whole.text() == t("整体")
            assert panel._row_hint.text() == t(
                "规则布局共用行间距，上下拖动会改变它。要单独移动这一行，请在「整体」里把「行排列」改为自由布局。")
            assert stage.draft == before
        assert not writes
    finally:
        panel.close()
        panel.deleteLater()


def test_role_font_menu_translation_preserves_shortcuts_and_search(qapp, qtbot, monkeypatch):
    from krok_helper.subtitle_render.frontend.properties.controls.inputs import WheelFocusedFontComboBox
    from krok_helper.subtitle_render.settings.role_fonts import RoleFontHistory

    combo = WheelFocusedFontComboBox(font_families_provider=lambda: ("收藏", "Example"))
    qtbot.addWidget(combo)
    combo.enable_inheritance("跟随主文字（0）")
    combo.setInherited()
    history = RoleFontHistory()
    history.remember("收藏")
    combo.enable_font_shortcuts(history)
    combo._showComboMenu()
    menu = combo.dropMenu
    shortcuts = menu.shortcuts
    shortcuts.tabs._buttons["star"].click()
    changes = []
    combo.currentFontChanged.connect(changes.append)
    for locale in ("en_US", "ja_JP", "zh_CN"):
        menu._search.setText("收藏")
        _use_catalog(monkeypatch, locale)
        combo.refresh_inheritance_caption()
        qapp.sendEvent(menu, QEvent(QEvent.Type.LanguageChange))
        assert menu._search.text() == "收藏" and menu.view.currentItem().text() == "收藏"
        menu._search.clear()
        assert shortcuts.tabs.current() == "star"
        assert shortcuts.tabs._buttons["star"].text() == t("收藏")
        assert shortcuts.tabs._buttons["recent"].text() == t("最近使用")
        assert shortcuts.hint.text() == t("在「试用字体」中添加收藏")
        assert shortcuts.title.accessibleName() == t("全部字体")
        assert menu.action_for_item(0).text() == combo.itemText(0) == t("跟随主文字（0）")
    assert not changes and combo.is_inherited()
    menu.close()


def test_role_editor_language_switch_preserves_target_and_trial(qtbot, monkeypatch):
    from qfluentwidgets import ToolButton

    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    panel.resize(760, 780)
    panel.show()
    editor = panel._role_editor
    editor.set_mode("font")
    editor._pick(1, "ruby", "text")
    reload_button = panel._ruby_font_latin_combo.parentWidget().findChild(ToolButton)
    assert reload_button.isVisible()
    editor.browse.click()
    editor.browser.search.setText("a")
    writes = []
    panel.styleChanged.connect(writes.append)
    for locale in ("en_US", "ja_JP", "zh_CN"):
        _use_catalog(monkeypatch, locale)
        retranslate_properties(panel)
        assert editor.mode._buttons["font"].text() == t("字体编辑")
        assert editor.font_target.text() == " · ".join((t("英数"), t("注音")))
        assert editor.color_target.text() == " · ".join((t("走字后"), t("主文字"), t("文字")))
        assert editor.font_target.toolTip() == t("选择字体对象")
        assert reload_button.toolTip() == reload_button.accessibleName() == t("重新载入系统字体")
        assert editor.browser.search.text() == "a"
        assert editor.inspector.currentWidget() is editor.browser
        assert editor.slot == ("ruby", "latin")
        assert editor.size_modes[editor.slot].currentText() == t("跟随注音日文")
    assert not writes
