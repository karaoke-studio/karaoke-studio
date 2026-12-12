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
