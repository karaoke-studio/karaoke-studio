"""歌词预览的导入按钮应始终贴右，不遮住标题。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication

from krok_helper.lyrics_search.page import LyricsSearchPage
from krok_helper.settings import AppSettings


@pytest.fixture
def page():
    app = QApplication.instance() or QApplication([])
    widget = LyricsSearchPage(
        host=SimpleNamespace(
            settings=AppSettings(),
            track_background_task=lambda task: task,
            install_single_click_combo_behavior=lambda combo: None,
            import_current_lyrics_to_timing=lambda: None,
        )
    )
    widget.resize(760, 640)
    widget.show()
    app.processEvents()
    yield widget, app
    widget.close()
    widget.deleteLater()


def _settle(app) -> None:
    for _ in range(6):
        app.processEvents()


def test_the_import_button_sits_at_the_panel_top_right_before_any_search(page) -> None:
    """什么都没搜索时按钮也该在右上角（页面里它一直可见，只是禁用）。"""
    widget, app = page
    _settle(app)

    button = widget.import_lyrics_to_timing_button
    panel = widget.lyrics_preview_panel

    assert button.pos().x() > 0, "按钮停在左上角 —— 面板的重排事件没送到"
    assert panel.width() - (button.x() + button.width()) < 40, "按钮应当贴着面板右缘"


def test_the_import_button_does_not_cover_the_preview_title(page) -> None:
    widget, app = page
    _settle(app)

    button = widget.import_lyrics_to_timing_button
    title = widget.lyrics_preview_title_label

    assert not button.geometry().intersects(title.geometry())


def test_the_button_is_repositioned_after_a_resize(page) -> None:
    """变更窗口大小后，布局仍把导入按钮放在面板右上角。"""
    widget, app = page
    _settle(app)
    button = widget.import_lyrics_to_timing_button

    widget.resize(1100, 640)
    _settle(app)

    panel = widget.lyrics_preview_panel
    assert panel.width() - (button.x() + button.width()) < 40


def test_populated_result_rows_inherit_the_current_table_font(page) -> None:
    from PyQt6.QtWidgets import QStyleOptionViewItem
    from krok_helper.lyrics import LyricsSearchCandidate

    widget, app = page
    widget.lyrics_search_results = [
        LyricsSearchCandidate("utaten", "UtaTen", "1", "Song", "Artist", "", None, lyrics_loaded=True)
    ]
    widget._render_lyrics_results_table()
    table = widget.lyrics_results_table
    for family in ("serif", "monospace"):
        font = table.font()
        font.setFamily(family)
        table.setFont(font)
        _settle(app)
        for column in range(table.columnCount()):
            option = QStyleOptionViewItem()
            table.initViewItemOption(option)
            table.itemDelegate().initStyleOption(option, table.model().index(0, column))
            assert option.font.family() == family
            assert option.font.bold() == (column in (0, 4))
            if column == 4:
                assert option.font.pointSizeF() == 9.5


def test_theme_switch_keeps_results_selection_and_scroll(page, monkeypatch):
    from krok_helper.lyrics import LyricsSearchCandidate
    from krok_helper.theme_workbench import ThemeMode, build_shell_qss, palette, theme

    widget, app = page
    widget.lyrics_search_results = [
        LyricsSearchCandidate("test", "test", str(i), f"title {i}", "artist", "album", 120,
                              lyrics_loaded=True, plain_lyrics="line")
        for i in range(100)
    ]
    widget._render_lyrics_results_table(selected_key="test:33")
    _settle(app)
    table = widget.lyrics_results_table
    item = table.item(33, 2)
    bar = table.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    position = bar.value()
    assert position > 0
    selected = widget.lyrics_selected_candidate
    loads = []
    monkeypatch.setattr(widget, "_ensure_selected_lyrics_loaded", lambda: loads.append(True))
    assert "LyricsResultsTable" not in build_shell_qss()
    original = theme.mode
    try:
        for mode in (ThemeMode.DARK, ThemeMode.LIGHT):
            theme.mode = mode
            widget.rerender_after_theme_change()
            _settle(app)
            assert widget.lyrics_preview_title_label.palette().windowText().color().name() == palette().preview_title.lower()
            assert table.item(33, 2) is item
            assert widget.lyrics_selected_candidate is selected
            assert bar.value() == position
            assert not loads
    finally:
        theme.mode = original


def test_timestamps_follow_theme_without_changing_text_or_selection(page, monkeypatch):
    from PyQt6.QtGui import QColor, QTextCursor
    from krok_helper.lyrics import LyricsSearchCandidate
    from krok_helper.theme_workbench import ThemeMode, palette, theme

    widget, app = page
    text = "[00:01.00]星🌠<00:02.000>光"
    widget.lyrics_search_results = [
        LyricsSearchCandidate("test", "test", "1", "Song", "Artist", "Album", 215,
                              lyrics_loaded=True, line_lyrics=text),
    ]
    widget._render_lyrics_results_table()
    edit = widget.lyrics_preview_edit
    cursor = edit.textCursor()
    cursor.select(QTextCursor.SelectionType.Document)
    edit.setTextCursor(cursor)
    copied = []
    monkeypatch.setattr("krok_helper.lyrics_search.page.QApplication", SimpleNamespace(
        clipboard=lambda: SimpleNamespace(setText=copied.append),
    ))
    monkeypatch.setattr("krok_helper.lyrics_search.page.show_fluent_tooltip", lambda *a, **kw: None)
    initial = theme.mode
    try:
        for mode in (ThemeMode.DARK, ThemeMode.LIGHT):
            theme.mode = mode
            widget.rerender_after_theme_change()
            _settle(app)
            ranges = edit.document().firstBlock().layout().formats()
            assert [(r.start, r.length) for r in ranges] == [(0, 10), (13, 11)]
            assert all(r.format.foreground().color() == QColor(palette().text_hint) for r in ranges)
            assert edit.textCursor().selectedText() == text
            assert widget.current_lyrics_for_timing() == text
            widget._copy_current_lyrics_preview()
            assert copied[-1] == text
    finally:
        theme.mode = initial


def test_result_columns_fit_times_and_provider_after_font_change(page):
    from PyQt6.QtWidgets import QStyleOptionViewItem
    from krok_helper.lyrics import LyricsSearchCandidate

    widget, app = page
    assert widget.lyrics_preview_meta_label.isHidden()
    widget.lyrics_search_results = [
        LyricsSearchCandidate("ne", "网易云音乐", "1", "A < B", "Artist", "Album", 625.2,
                              lyrics_loaded=True, plain_lyrics="line"),
    ]
    widget._render_lyrics_results_table()
    table = widget.lyrics_results_table
    assert not widget.lyrics_preview_meta_label.isHidden()
    assert table.item(0, 0).text() == "A < B"
    assert "&lt;" in table.item(0, 0).toolTip()
    for size in (10.5, 14):
        font = table.font()
        font.setPointSizeF(size)
        table.setFont(font)
        _settle(app)
        for column, padding in ((3, 16), (4, 26)):
            option = QStyleOptionViewItem()
            table.initViewItemOption(option)
            table.itemDelegate().initStyleOption(option, table.model().index(0, column))
            assert option.fontMetrics.horizontalAdvance(option.text) + padding <= table.columnWidth(column)
        assert table.horizontalHeader().length() <= table.viewport().width()


def _candidate(**lyrics):
    from krok_helper.lyrics import LyricsSearchCandidate

    return LyricsSearchCandidate("test", "test", "1", "Song", "Artist", "Album", 215,
                                 **{"lyrics_loaded": True, **lyrics})


def _choose_untimed(widget):
    from krok_helper.lyrics import LYRICS_PREVIEW_UNTIMED

    combo = widget.lyrics_preview_mode_combo
    combo.setCurrentIndex(combo.findData(LYRICS_PREVIEW_UNTIMED))
    assert widget._current_lyrics_preview_mode() == LYRICS_PREVIEW_UNTIMED


def test_untimed_format_drives_preview_copy_and_import(page, monkeypatch):
    widget, _app = page
    copied = []
    monkeypatch.setattr("krok_helper.lyrics_search.page.QApplication", SimpleNamespace(
        clipboard=lambda: SimpleNamespace(setText=copied.append),
    ))
    monkeypatch.setattr("krok_helper.lyrics_search.page.show_fluent_tooltip", lambda *a, **kw: None)
    monkeypatch.setattr("krok_helper.lyrics_search.page.save_app_settings", lambda settings: None)
    widget.lyrics_selected_candidate = _candidate(
        line_lyrics="[00:01.00]原一\n[00:03.00]原二",
        translation_lyrics="[00:01.00]译一\n[00:03.00]译二",
    )

    _choose_untimed(widget)

    assert widget.lyrics_preview_edit.toPlainText() == "原一\n原二"
    widget._copy_current_lyrics_preview()
    assert copied == ["原一\n原二"]
    tracks = widget.tracks_for_timing()
    assert (tracks.original, tracks.translation) == ("原一\n原二", "译一\n译二")
    assert widget._host.settings.lyrics_preview_mode == "untimed"


def test_copy_needs_lyrics_not_a_status_message(page):
    widget, _app = page
    assert not widget.copy_lyrics_button.isEnabled()
    for lyrics, enabled in (
        ({"lyrics_loaded": False}, False),
        ({"load_error": "加载失败"}, False),
        ({}, False),
        ({"plain_lyrics": "歌词"}, True),
    ):
        widget.lyrics_selected_candidate = _candidate(**lyrics)
        widget._refresh_lyrics_preview()
        assert widget.lyrics_preview_edit.toPlainText()
        assert widget.copy_lyrics_button.isEnabled() is enabled
