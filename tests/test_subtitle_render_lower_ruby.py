from copy import deepcopy
from dataclasses import replace

import pytest

from krok_helper.subtitle_render.domain.models import Style, style_from_dict, style_to_dict
from krok_helper.subtitle_render.domain.timing import RubyAnnotation, TimingChar, TimingLine, TimingTrack
from krok_helper.subtitle_render.engine.ruby.lower import lower_rubies_for_line
from krok_helper.subtitle_render.engine.ruby.timing import ruby_visual_units_and_intervals


def _style(**kwargs):
    return Style(font_family="Meiryo", font_size_px=64, ruby_font_size_px=24,
                 lower_ruby_enabled=True,
                 _lower_romaji_options=(False, False, False, False), **kwargs)


def _line(text):
    return TimingLine(chars=[TimingChar(ch, i * 500, explicit_start=True) for i, ch in enumerate(text)],
                      end_ms=len(text) * 500, track_line_index=0)


def test_lower_readings_default_off_but_restore_explicit_project_choice():
    assert Style().lower_ruby_enabled is False
    assert style_from_dict({}).lower_ruby_enabled is False
    assert style_from_dict({}, legacy_project=True).lower_ruby_enabled is False
    saved = style_to_dict(Style(lower_ruby_enabled=True))
    assert style_from_dict(saved).lower_ruby_enabled is True


@pytest.mark.parametrize("text,readings", [
    ("カッター", ["ka", "t", "ta-"]), ("きゃ", ["kya"]),
    ("ユー", ["yu-"]), ("なぐ", ["na", "gu"]), ("漢A", []),
])
def test_lower_kana_groups_keep_original_cell_timing(qapp, text, readings):
    line = _line(text)
    intervals = [(i * 500, (i + 1) * 500) for i in range(len(text))]
    result = lower_rubies_for_line(line, [], intervals, _style())
    assert [ruby.reading for ruby in result] == readings
    for ruby in result:
        assert ruby.pos_start_ms == intervals[ruby.target_char_start][0]
        assert ruby.pos_end_ms == intervals[ruby.target_char_end - 1][1]
    if text == "ユー":
        assert result[0].reading_parts == ["yu", "-"]
        assert result[0].reading_part_ms == [500]


def test_authored_reading_has_priority_and_preserves_pause(qapp):
    line = _line("殴る")
    upper = RubyAnnotation("殴", "なぐ", reading_parts=["な", "", "ぐ"],
                           reading_part_ms=[150, 250], pos_start_ms=0, pos_end_ms=500,
                           target_line_index=0, target_char_start=0, target_char_end=1)
    before = deepcopy((line, upper))
    result = lower_rubies_for_line(line, [upper], [(0, 500), (500, 1000)], _style())
    assert [ruby.reading for ruby in result] == ["nagu", "ru"]
    assert result[0].reading_parts == ["na", "", "gu"]
    assert result[0].reading_part_ms == [150, 250]
    assert (line, upper) == before
    assert not any(start < 250 and end > 150 for _, (start, end) in ruby_visual_units_and_intervals(result[0]))


def test_lower_controls_and_independent_editor_keep_upper_intact(qapp, monkeypatch):
    from PyQt6.QtWidgets import QLabel, QPushButton
    from krok_helper.qfluent_compat import ModelessDialog
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel

    panel = PropertyPanel()
    panel.set_style(replace(_style(), lower_ruby_enabled=False), emit=False)
    assert not panel._lower_ruby_style_button.isEnabled()
    assert not panel._lower_ruby_interval_spin.isEnabled()
    panel._lower_ruby_enabled_check.setChecked(True)
    assert panel._lower_ruby_interval_spin.isEnabled()
    panel._lower_ruby_interval_spin.setValue(12)
    assert panel.subtitle_style.lower_ruby_interval_px == 12
    assert panel.subtitle_style.ruby_interval_px == 0
    panel._lower_ruby_follow_check.setChecked(False)
    assert panel.subtitle_style.lower_ruby_style
    upper = panel.subtitle_style.ruby_latin_font_size_px
    updates = []
    panel.styleChanged.connect(updates.append)
    import krok_helper.subtitle_render.frontend.properties.property_panel as panel_module
    def unrelated_pages(*args, **kwargs):
        pytest.fail("The lower-style dialog must not construct unrelated property pages")
    monkeypatch.setattr(panel_module, "build_property_pages", unrelated_pages)
    def edit(dialog):
        editor = dialog.findChild(PropertyPanel)
        assert not any(button.text() in {"取消", "应用"} for button in dialog.findChildren(QPushButton))
        assert not any("走字规则始终沿用原读音" in label.text() for label in dialog.findChildren(QLabel))
        assert not hasattr(editor, "_viewport_align_combo")
        assert not hasattr(editor, "_scanline_mode_combo")
        assert not hasattr(editor, "_font_preview_widget")
        assert editor._font_section.isAncestorOf(editor._ruby_stroke_width_spin)
        assert editor._font_section.isAncestorOf(editor._ruby_stroke2_width_spin)
        editor._ruby_font_latin_size_spin.setValue(56)
        assert panel.subtitle_style.lower_ruby_style["ruby_latin_font_size_px"] == 56
        assert updates[-1] == panel.subtitle_style
        editor._color_tab_panel._buttons[("left", "before")].click()
        editor._fill_mode_pill._buttons["gradient_linear"].click()
        assert editor.subtitle_style.ruby_karaoke_colors.before.text.mode == "gradient_vertical"
        assert panel.subtitle_style.lower_ruby_style["ruby_karaoke_colors"]["before"]["text"]["mode"] == "gradient_vertical"
        editor._set_ruby_color_controls_visible(True)
        assert editor._ruby_color_actions_row.isHidden()
        # Window close / Escape must keep edits without a final apply step.
        dialog.reject()
        return 0
    monkeypatch.setattr(ModelessDialog, "exec", edit)
    panel._edit_lower_ruby_style()
    assert panel.subtitle_style.lower_ruby_style["ruby_latin_font_size_px"] == 56
    assert panel.subtitle_style.ruby_latin_font_size_px == upper
    panel.close()
    panel.deleteLater()


def test_lower_spacing_control_reads_inherited_layout_without_writing_it(qapp):
    from krok_helper.subtitle_render.domain.models import LyricsLayout
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel

    panel = PropertyPanel()
    panel.set_style(_style(ruby_interval_px=2, layouts=[
        LyricsLayout(name="测试布局", layout_id="lower-spacing", ruby_interval_px=7),
    ]), emit=False)
    assert panel._lower_ruby_interval_spin.value() == 2
    panel._layout_combo.setCurrentIndex(panel._layout_combo.findData(1))
    assert panel._lower_ruby_interval_spin.value() == 7
    assert panel.subtitle_style.lower_ruby_interval_px is None
    panel._lower_ruby_interval_spin.setValue(12)
    panel._layout_combo.setCurrentIndex(panel._layout_combo.findData(0))
    assert panel._lower_ruby_interval_spin.value() == 12
    assert panel.subtitle_style.ruby_interval_px == 2
    assert panel.subtitle_style.layouts[0].ruby_interval_px == 7
    panel.close()
    panel.deleteLater()


def test_lower_live_editor_cannot_update_a_replacement_project(qapp, monkeypatch):
    from krok_helper.qfluent_compat import ModelessDialog
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
    panel = PropertyPanel()
    panel.set_style(_style(lower_ruby_follow_upper=False), emit=False)
    panel.set_project_generation(1)
    replacement = replace(panel.subtitle_style, lower_ruby_style={"ruby_latin_font_size_px": 31})
    updates = []
    panel.styleChanged.connect(updates.append)
    def edit(dialog):
        editor = dialog.findChild(PropertyPanel)
        panel.set_project_generation(2)
        panel.set_style(replacement, emit=False)
        editor._ruby_font_latin_size_spin.setValue(56)
        return 0
    monkeypatch.setattr(ModelessDialog, "exec", edit)
    panel._edit_lower_ruby_style()
    assert panel.subtitle_style.lower_ruby_style == replacement.lower_ruby_style
    assert updates == []
    panel.close()
    panel.deleteLater()


@pytest.mark.parametrize("text,upper_reading,expected", [
    ("っか", "っ", ["k", "ka"]), ("ター", "タ", ["ta", "-"]),
    ("きゃ", "き", ["ky", "a"]),
])
def test_lower_conversion_uses_context_across_authored_reading_boundary(qapp, text, upper_reading, expected):
    line = _line(text)
    upper = RubyAnnotation(text[0], upper_reading, pos_start_ms=0, pos_end_ms=500,
                           target_char_start=0, target_char_end=1, target_line_index=0)
    result = lower_rubies_for_line(line, [upper], [(0, 500), (500, 1000)], _style())
    assert [ruby.reading for ruby in result] == expected
    assert [(ruby.target_char_start, ruby.target_char_end) for ruby in result] == [(0, 1), (1, 2)]


def test_lower_fonts_prepare_on_gui_thread(qapp, monkeypatch):
    from krok_helper.subtitle_render.engine.text import font_preparation
    prepared = []
    monkeypatch.setattr(font_preparation, "_prepare_one", lambda action, label: prepared.append(label))
    line = _line("かな")
    list(font_preparation._iter_prewarm_font_fallback(TimingTrack(lines=[line]), _style(), []))
    assert prepared.count("下层注音样式") == 1


@pytest.mark.parametrize("settings,expected", [
    ({}, ["ka", "t", "ta", "a"]),
    ({"romaji_repeat_long_vowels": False}, ["ka", "t", "ta-"]),
    ({"romaji_link_long_vowels": True}, ["ka", "t", "taa"]),
    ({"romaji_link_sokuon": True}, ["ka", "tta", "a"]),
    ({"romaji_link_long_vowels": True, "romaji_link_sokuon": True,
      "romaji_uppercase": True}, ["KA", "TTAA"]),
])
def test_lower_reads_embedded_sug_auto_check_options(qapp, monkeypatch, settings, expected):
    from types import SimpleNamespace
    from strange_uta_game.frontend.settings import app_settings
    calls = []
    def get(key, default=None):
        calls.append(key)
        assert key == "auto_check"
        return settings
    monkeypatch.setattr(app_settings, "AppSettings", lambda: SimpleNamespace(get=get))
    line = _line("カッター")
    style = replace(_style(), _lower_romaji_options=None)
    before = deepcopy(line)
    result = lower_rubies_for_line(line, [], [(i * 500, (i + 1) * 500) for i in range(4)], style)
    assert [ruby.reading for ruby in result] == expected
    assert calls == ["auto_check"]
    assert line == before


def test_lower_reuses_sug_sentence_particle_readings(qapp):
    line = _line("私は")
    upper = RubyAnnotation("私", "わたし", pos_start_ms=0, pos_end_ms=500,
                           target_line_index=0, target_char_start=0, target_char_end=1)
    before = deepcopy((line, upper))
    result = lower_rubies_for_line(line, [upper], [(0, 500), (500, 1000)], _style())
    assert [ruby.reading for ruby in result] == ["watashi", "wa"]
    assert (line, upper) == before


def test_sug_romaji_snapshot_is_runtime_only_and_survives_worker_pickle(qapp, monkeypatch):
    import pickle
    from strange_uta_game.backend.infrastructure.parsers.romaji import RomajiOptions
    from krok_helper.subtitle_render.engine.ruby import lower
    monkeypatch.setattr(lower, "read_sug_romaji_options", lambda: RomajiOptions(uppercase=True))
    original = replace(_style(), _lower_romaji_options=None)
    frozen = lower.snapshot_lower_romaji_options(original)
    assert original._lower_romaji_options is None
    assert frozen._lower_romaji_options == (True, False, False, True)
    assert "_lower_romaji_options" not in style_to_dict(frozen)
    assert style_from_dict({"_lower_romaji_options": [True] * 4})._lower_romaji_options is None
    worker_style = pickle.loads(pickle.dumps(frozen))
    monkeypatch.setattr(lower, "read_sug_romaji_options", lambda: pytest.fail("worker must use frozen SUG settings"))
    line = _line("かな")
    assert [r.reading for r in lower_rubies_for_line(line, [], [(0, 500), (500, 1000)], worker_style)] == ["KA", "NA"]
    disabled = replace(original, lower_ruby_enabled=False)
    assert lower.snapshot_lower_romaji_options(disabled) is disabled


def test_sug_romaji_style_changes_refresh_live_snapshot(qapp, monkeypatch):
    """Changing SUG's 罗马音风格 must reach the next render without reopen."""

    from strange_uta_game.backend.infrastructure.parsers.romaji import RomajiOptions
    from strange_uta_game.frontend.settings.app_settings import AppSettings
    from krok_helper.subtitle_render.engine.ruby import lower

    monkeypatch.setattr(
        AppSettings, "_default_provider", object(), raising=False
    )
    monkeypatch.setattr(
        lower, "read_sug_romaji_options",
        lambda: RomajiOptions(repeat_long_vowels=True, link_sokuon=False),
    )
    first = lower.snapshot_lower_romaji_options(
        replace(_style(), _lower_romaji_options=None)
    )
    assert first._lower_romaji_options == (True, False, False, False)
    monkeypatch.setattr(
        lower, "read_sug_romaji_options",
        lambda: RomajiOptions(repeat_long_vowels=True, link_sokuon=True),
    )
    refreshed = lower.snapshot_lower_romaji_options(first)
    assert refreshed._lower_romaji_options == (True, False, True, False)
    # Grouping reads the refreshed style: っ links to the following kana.
    line = _line("カッター")
    assert [
        ruby.reading
        for ruby in lower_rubies_for_line(
            line, [], [(i * 500, (i + 1) * 500) for i in range(4)], refreshed
        )
    ] == ["ka", "tta", "a"]


def test_lower_reads_sug_romaji_style_from_embedded_provider(qapp):
    """The real SUG settings backend drives 促音链接 / 长音复写."""

    from strange_uta_game.frontend.settings.app_settings import AppSettings

    class Provider:
        def load(self):
            return {
                "auto_check": {
                    "romaji_repeat_long_vowels": True,
                    "romaji_link_long_vowels": False,
                    "romaji_link_sokuon": True,
                    "romaji_uppercase": False,
                }
            }

        def save(self, data):
            pass

        def load_extra(self, key, default):
            return default

        def save_extra(self, key, data):
            pass

    AppSettings.set_default_provider(Provider())
    try:
        from krok_helper.subtitle_render.engine.ruby import lower
        style = lower.snapshot_lower_romaji_options(
            replace(_style(), _lower_romaji_options=None)
        )
        line = _line("カッター")
        assert style._lower_romaji_options == (True, False, True, False)
        assert [
            ruby.reading
            for ruby in lower_rubies_for_line(
                line, [], [(i * 500, (i + 1) * 500) for i in range(4)], style
            )
        ] == ["ka", "tta", "a"]
        linked = replace(style, _lower_romaji_options=None)
        refreshed = lower.snapshot_lower_romaji_options(linked)
        assert refreshed._lower_romaji_options == (True, False, True, False)
    finally:
        AppSettings.set_default_provider(None)




def test_imported_lower_reading_retimes_pauses_and_keeps_the_exact_character():
    line = _line("夢の夢")
    line.lower_rubies = (RubyAnnotation(
        "夢", "dream", reading_parts=["dr", "", "eam"], reading_part_ms=[200, 400],
        pos_start_ms=7000, pos_end_ms=7800, target_line_index=0,
        target_char_start=2, target_char_end=3,
    ),)
    intervals = [(0, 400), (400, 750), (750, 1250)]
    lower, = lower_rubies_for_line(line, [], intervals, _style())
    assert (lower.target_char_start, lower.target_char_end) == (2, 3)
    assert (lower.pos_start_ms, lower.pos_end_ms) == (750, 1250)
    assert lower.reading_part_ms == [125, 250]
    assert lower.reading_parts == ["dr", "", "eam"]
    line.chars[2].text = "\uFFFC"
    assert not lower_rubies_for_line(line, [], intervals, _style())
