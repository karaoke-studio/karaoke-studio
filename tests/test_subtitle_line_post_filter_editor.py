"""经逐行特效的实际编辑入口验证后期设置、批选和撤销。"""
from types import MethodType, SimpleNamespace

from krok_helper.subtitle_render.domain.models import POST_FILTER_LABELS, Style
from krok_helper.subtitle_render.domain.timing import (
    LineAnimationOverride, LinePostFilterOverride, TimingChar, TimingLine, TimingTrack,
)
from krok_helper.subtitle_render.frontend.editor import lyrics_list
from krok_helper.subtitle_render.frontend.editor.edit_history import redo_edit, undo_edit
from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow
from krok_helper.subtitle_render.frontend.properties.controls.inputs import CanvasSliderSpinBox
from post_filter_fixture import line_filter


def choose(combo, key):
    """用实际下拉值选择选项，同时验证目录或预设中包含该 ID。"""
    index = combo.findData(key)
    assert index >= 0
    combo.setCurrentIndex(index)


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


def test_row_post_filter_restores_settings_and_uses_catalog(qapp):
    """选类型时套用推荐触发，重开时沿用保存的选项；行滤镜独立于入退场。"""
    saved = line_filter(kind="turbulence", turbulence_preset="heat_haze",
                                   strength_pct=36, param_pct=74, trigger="singing")
    dialog = lyrics_list._LineAnimationDialog(Style(), None, post_filter=saved)
    try:
        editor = dialog._post_filter
        assert dialog.animation_override() is None
        assert editor.value() == saved
        assert [editor.stack.kind_combo.itemData(i) for i in range(editor.stack.kind_combo.count())] == list(POST_FILTER_LABELS)
        assert editor._preview_style().post_filters[0].turbulence_preset == "heat_haze"
        choose(editor.stack.kind_combo, "directional_blur")
        assert editor.value().filters[0].trigger == "transition"
        editor.stack.trigger_pill.widget("always").click()
        assert editor.value().filters[0].trigger == "always"
        choose(editor.mode, "off")
        assert editor.value() == LinePostFilterOverride()
        choose(editor.mode, "inherit")
        assert editor.value() is None
    finally:
        dialog.deleteLater()


def test_row_post_filter_sliders_sync_with_numbers_and_saved_values(qapp):
    """逐行面板使用全局同款滑条，强度和细节在滑轨、数值框及行数据间一致。"""
    saved = line_filter(kind="glitch", strength_pct=36, param_pct=74)
    dialog = lyrics_list._LineAnimationDialog(Style(), None, post_filter=saved)
    try:
        editor = dialog._post_filter
        assert editor.stack.param_label.text() == "闪烁节奏"
        for control, initial in ((editor.stack.strength_control, 36), (editor.stack.param_control, 74)):
            assert isinstance(control, CanvasSliderSpinBox)
            assert control.slider_range() == control.input_range() == (0, 100)
            assert control._slider.value() == control._spin.value() == initial

            # 模拟两个输入方向，确认在任一侧修改都会同步到另一侧。
            control._slider.setValue(initial + 1)
            assert control._spin.value() == initial + 1
            control._spin.setValue(initial - 1)
            assert control._slider.value() == initial - 1

        assert editor.value() == line_filter(kind="glitch", strength_pct=35, param_pct=73)

        # 同一个参数滑条切到拖尾角度后，标签改为角度，工程仍保存百分比。
        choose(editor.stack.kind_combo, "directional_blur")
        editor.stack.param_control._slider.setValue(25)
        assert editor.stack.param_label.text() == "拖尾角度 45°"
        assert editor.value().filters[0].param_pct == 25
    finally:
        dialog.deleteLater()


def test_bulk_post_filter_preserves_other_effects_and_can_undo(qapp, monkeypatch):
    """只批改后期时保留每行原动画、反向走字和挂载；撤销恢复各自的滤镜。"""
    old = line_filter(kind="film_grain", strength_pct=12)
    chosen = line_filter(kind="turbulence", turbulence_preset="heat_haze")
    track = TimingTrack(lines=[
        TimingLine(chars=[TimingChar("明", 200)], end_ms=800, post_filter_override=old,
                   animation_override=LineAnimationOverride(entry_anim="fade"), wipe_reverse=True),
        TimingLine(chars=[TimingChar("月", 300)], end_ms=900, lit_head_override=False),
    ])
    panel = lyrics_list.LyricsPanel()
    panel.set_track(track)
    host = SimpleNamespace(
        _active_source_index=1, _track_by_index=lambda index: track if index == 1 else None,
        _lyrics_panel=panel, _undo_stack=[], _redo_stack=[], _refresh_after_display_edit=lambda index: None,
    )
    host._restore_animation_overrides = MethodType(SubtitleRenderWindow._restore_animation_overrides, host)
    panel.postFilterOverrideRequested.connect(lambda rows, value:
        SubtitleRenderWindow._on_line_animation_override_requested(host, rows, value, post_filter=True))
    other_edits = []
    for signal in (panel.animationOverrideRequested, panel.volumeHostRequested,
                   panel.litHostRequested, panel.wipeReverseRequested):
        signal.connect(lambda *args: other_edits.append(args))

    def select_filter(dialog):
        dialog.show()
        dialog._navigation.setCurrentItem("post_filter")
        editor = dialog._post_filter
        assert editor.mode.currentData() == "keep"
        choose(editor.mode, "custom")
        choose(editor.stack.kind_combo, "turbulence")
        choose(editor.stack.turbulence_combo, "heat_haze")
        editor.stack.strength_control.setValue(50)
        editor.stack.param_control.setValue(50)
        editor.stack.trigger_pill.widget("always").click()
        dialog.apply_button.click()
        assert dialog.isVisible() and dialog._pages.currentWidget().widget() is editor
        assert [line.post_filter_override for line in track.lines] == [chosen, chosen]
        editor.stack.strength_control.setValue(32)
        dialog.apply_button.click()
        assert dialog.isVisible()
        assert all(line.post_filter_override.filters[0].strength_pct == 32 for line in track.lines)
        dialog.apply_button.click()
        assert len(host._undo_stack) == 2
        editor.stack.strength_control.setValue(85)
        dialog.reject()

    try:
        monkeypatch.setattr(lyrics_list._LineAnimationDialog, "exec", select_filter)
        panel._edit_animation_rows([0, 1])
        assert not other_edits
        assert all(line.post_filter_override.filters[0].strength_pct == 32 for line in track.lines)
        assert "热浪扰动" in panel.table_widget.item(0, lyrics_list.COL_EFFECT).text()
        undo_edit(host._undo_stack, host._redo_stack, host)
        assert [line.post_filter_override for line in track.lines] == [chosen, chosen]
        undo_edit(host._undo_stack, host._redo_stack, host)
        assert [line.post_filter_override for line in track.lines] == [old, None]
        redo_edit(host._undo_stack, host._redo_stack, host)
        assert [line.post_filter_override for line in track.lines] == [chosen, chosen]
    finally:
        panel.deleteLater()


def test_apply_after_source_switch_keeps_new_track_untouched(qapp, monkeypatch):
    panel = lyrics_list.LyricsPanel()
    panel.set_track(TimingTrack(lines=[TimingLine(chars=[TimingChar("甲", 0)], end_ms=500)]))
    other = TimingTrack(lines=[TimingLine(chars=[TimingChar("乙", 0)], end_ms=500)])
    requests = []
    panel.animationOverrideRequested.connect(lambda *args: requests.append(args))

    def switch_then_apply(dialog):
        dialog.show()
        panel.set_track(other)
        dialog.apply_button.click()
        assert not dialog.isVisible()

    try:
        monkeypatch.setattr(lyrics_list._LineAnimationDialog, "exec", switch_then_apply)
        panel._edit_animation_rows([0])
        assert not requests
    finally:
        panel.deleteLater()
