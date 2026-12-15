"""三个可调高度的面板压到最矮时不能把内容挤坏。

每张卡片原来都写死了一个最小高度（145 / 260 / 180），全都**小于**它自己布局的
真实最小值（176 / 352 / 218）。``QSplitter`` 认显式的 ``minimumHeight``，于是能把
卡片压得比内容还矮，表现是：

* 顶部卡片：提示文字被压进输入框、右侧「解析 / 清空」挤到看不见；
* 中间卡片：缩略图和文字互相重叠；
* 下载列表：表格被压成 0，一条任务都看不见。

数字不该手写 —— 交给布局算。
"""

from __future__ import annotations

import pytest
from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication, QToolButton

from krok_helper.settings import AppSettings
from krok_helper.video_download.video_download_page import (
    SPLITTER_SAVE_DELAY_MS,
    VideoDownloadPage,
)

PANEL_KEYS = ("input", "info", "download")


@pytest.fixture
def page(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(VideoDownloadPage, "_refresh_cookie_status", lambda _self: None)
    monkeypatch.setattr(
        VideoDownloadPage, "_refresh_youtube_cookie_status", lambda _self: None
    )
    monkeypatch.setattr(VideoDownloadPage, "_ensure_qr_login", lambda _self: None)
    widget = VideoDownloadPage(AppSettings(), lambda: None)
    widget.resize(1400, 1000)
    widget.show()
    app.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def _cards(page: VideoDownloadPage) -> list:
    return [page.content_splitter.widget(index) for index in range(3)]


def test_main_and_sidebar_cards_have_distinct_material_levels(page) -> None:
    from PyQt6.QtWidgets import QGraphicsDropShadowEffect
    from krok_helper.theme_workbench import palette
    from krok_helper.video_download.video_download_page import PanelCard

    p = palette()
    sidebar_cards = page.main_splitter.widget(0).findChildren(PanelCard)
    assert len(sidebar_cards) == 3

    for card in _cards(page):
        assert card.property("surfaceRole") == "work"
        assert p.work_panel_edge_qss in card.styleSheet()
        effect = card.graphicsEffect()
        assert isinstance(effect, QGraphicsDropShadowEffect)
        assert effect.blurRadius() == 18
        assert effect.yOffset() == 3
        assert effect.color().alpha() == 16

    for card in sidebar_cards:
        assert card.property("surfaceRole") == "structure"
        assert p.structural_edge_qss in card.styleSheet()
        assert card.graphicsEffect() is None


def test_nested_information_surfaces_avoid_repeated_frames(page) -> None:
    assert "border: 0;" in page.project_folder_panel.info_box.styleSheet()
    assert "border: 0;" in page.account_profile_widget.styleSheet()

    status_box = page.bilibili_status_row.parentWidget()
    assert status_box.objectName() == "AccountStatusBox"
    assert "background: transparent;" in status_box.styleSheet()
    assert "border: 1px solid" not in status_box.styleSheet()
    assert "dashed" not in page.empty_queue.styleSheet()


def test_no_card_declares_a_minimum_below_its_layout(page) -> None:
    """写死的下限必须让位给布局算出来的下限。"""
    for key, card in zip(PANEL_KEYS, _cards(page)):
        assert card.minimumHeight() <= card.minimumSizeHint().height(), key


def test_squeezing_everything_never_overflows_a_card(page) -> None:
    """把窗口压到装不下三块 —— 每张卡片仍要装得下自己的内容。

    光 ``setSizes([1,1,1])`` 是压不动的：分割器只会在**总高度不够**时才真的去挤
    每一块，所以先把页面本身缩矮。
    """
    page.resize(1400, 560)
    page.content_splitter.setSizes([1, 1, 1])
    QApplication.instance().processEvents()

    for key, card in zip(PANEL_KEYS, _cards(page)):
        needed = card.minimumSizeHint().height()
        assert card.height() >= needed, f"{key} 被压到 {card.height()}，需要 {needed}"


def test_the_parse_buttons_survive_the_squeeze(page) -> None:
    """右侧「解析 / 清空」被挤到看不见是最早发现的症状。"""
    page.resize(1400, 560)
    page.content_splitter.setSizes([1, 1, 1])
    QApplication.instance().processEvents()

    for button in (page.parse_button, page.clear_input_button):
        assert button.width() > 0 and button.height() > 0
        assert button.isVisible()


def test_the_download_table_keeps_a_full_two_line_row(page) -> None:
    """拖到最矮时至少还看得见一条任务，而不是只剩一条表头线。"""
    page.resize(1400, 560)
    page.content_splitter.setSizes([1, 1, 1])
    QApplication.instance().processEvents()

    from krok_helper.video_download.video_download_page import DOWNLOAD_TABLE_ROW_HEIGHT
    assert page.download_table.horizontalHeader().isHidden()
    assert page.download_table.viewport().height() >= DOWNLOAD_TABLE_ROW_HEIGHT


def test_default_link_panel_uses_spare_space_without_crowding_the_queue(page, qtbot) -> None:
    cards = _cards(page)

    assert cards[0].height() > cards[0].minimumSizeHint().height()
    assert cards[1].height() == cards[1].minimumSizeHint().height()
    assert cards[2].height() > cards[0].height()
    page.resize(1400, page.minimumSizeHint().height())
    qtbot.waitUntil(lambda: not page._layout_timer.isActive())
    assert cards[0].height() == cards[0].minimumSizeHint().height()


def _drag_splitter_handle(page: VideoDownloadPage, handle_index: int, dy: int) -> None:
    """对分栏把手做一次真实的「按下-移动-释放」。"""
    app = QApplication.instance()
    handle = page.content_splitter.handle(handle_index)
    center = QPointF(handle.width() / 2, handle.height() / 2)
    end = QPointF(center.x(), center.y() + dy)

    QApplication.sendEvent(handle, QMouseEvent(
        QEvent.Type.MouseButtonPress, QPointF(center),
        QPointF(handle.mapToGlobal(center.toPoint())),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    QApplication.sendEvent(handle, QMouseEvent(
        QEvent.Type.MouseMove, QPointF(end),
        QPointF(handle.mapToGlobal(end.toPoint())),
        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    app.processEvents()
    QApplication.sendEvent(handle, QMouseEvent(
        QEvent.Type.MouseButtonRelease, QPointF(end),
        QPointF(handle.mapToGlobal(end.toPoint())),
        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier))
    app.processEvents()


def test_handles_track_the_cursor_in_short_windows(page) -> None:
    """常规矮窗口里拖分栏必须跟手且方向正确。

    2026-09 线上「上下逻辑相反且完全不跟手」的病根：信息卡内容的最小高度
    （236px 起，随字体只增不减）直接顶死了卡片 minimumSizeHint，三卡最小高
    度之和 ≈730px。窗口可用高度低于它时 QSplitter 退化成「被拖的把手不动、
    位移被挪给不相邻的分界线」。治本后信息卡内容可整体滚动（三卡最小和降到
    ~550px），同样高度的窗口里拖拽应当完全跟手。
    """
    page.resize(1400, 760)
    page.content_splitter.setSizes([1, 1, 1])
    QApplication.instance().processEvents()

    # 前提自检：该高度必须显著高于三卡最小和，否则拖不动是诚实的下限行为。
    minimums = sum(card.minimumSizeHint().height() for card in _cards(page))
    handles = 2 * page.content_splitter.handleWidth()
    assert page.content_splitter.height() - handles - minimums >= 120

    first = page.content_splitter.handle(1)
    y0 = first.y()
    _drag_splitter_handle(page, 1, 60)
    assert first.y() >= y0 + 45, "向下拖把手，把手必须跟着向下走"

    _drag_splitter_handle(page, 1, -60)
    assert first.y() <= y0 + 15, "拖回来，把手必须跟着回来"

    second = page.content_splitter.handle(2)
    y1 = second.y()
    _drag_splitter_handle(page, 2, 60)
    assert second.y() >= y1 + 45, "向下拖第二道把手也要跟手"

    input_card = _cards(page)[0]
    assert input_card.height() >= input_card.minimumSizeHint().height()


def test_info_card_minimum_no_longer_dominated_by_details_content(page) -> None:
    """信息卡的最小高度由标题行兜底，而不是视频详情内容的真实高度。"""
    info_card = _cards(page)[1]
    assert hasattr(page, "video_details_scroll")
    # 空态应完整可见，详情页的最小高度仍不会顶死分隔条。
    assert page.video_details_scroll.verticalScrollBar().maximum() == 0
    _show_details(page)
    assert info_card.minimumSizeHint().height() <= 180
    assert page.video_details_stack.minimumSizeHint().height() > page.video_details_scroll.minimumSizeHint().height()


def test_saved_region_sizes_are_restored_after_show(monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(VideoDownloadPage, "_refresh_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_refresh_youtube_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_ensure_qr_login", lambda _self: None)
    original = VideoDownloadPage(AppSettings(), lambda: None)
    original.resize(1400, 1000)
    original.show()
    app.processEvents()
    main_available = sum(original.main_splitter.sizes())
    content_available = sum(original.content_splitter.sizes())
    expected_main = [280, main_available - 280]
    expected_content = [190, 360, content_available - 550]
    original.main_splitter.setSizes(expected_main)
    original.content_splitter.setSizes(expected_content)
    app.processEvents()
    settings = AppSettings(
        video_download_main_splitter_sizes=original.main_splitter.sizes(),
        video_download_content_splitter_sizes=original.content_splitter.sizes(),
    )
    original.close()
    original.deleteLater()
    app.processEvents()

    restored = VideoDownloadPage(settings, lambda: None)
    restored.resize(1400, 1000)
    restored.show()
    app.processEvents()
    try:
        assert restored.main_splitter.sizes() == expected_main
        assert restored.content_splitter.sizes() == expected_content
    finally:
        restored.close()
        restored.deleteLater()
        app.processEvents()


def test_dragged_region_sizes_are_saved_with_debounce(page, qtbot) -> None:
    saved: list[tuple[list[int], list[int]]] = []
    page._save_settings = lambda: saved.append(
        (
            page.settings.video_download_main_splitter_sizes.copy(),
            page.settings.video_download_content_splitter_sizes.copy(),
        )
    )

    page.main_splitter.splitterMoved.emit(300, 1)
    page.content_splitter.splitterMoved.emit(200, 1)

    assert page.settings.video_download_main_splitter_sizes == page.main_splitter.sizes()
    assert page.settings.video_download_content_splitter_sizes == page.content_splitter.sizes()
    qtbot.wait(SPLITTER_SAVE_DELAY_MS + 50)
    assert saved == [
        (
            page.main_splitter.sizes(),
            page.content_splitter.sizes(),
        )
    ]


def test_icon_only_buttons_are_tool_buttons(page) -> None:
    """``PushButton(icon, "")`` 会按"图标 + 文字"整体居中，空文字仍占位，图标于是偏右。"""
    assert isinstance(page.delete_current_task_button, QToolButton)


def test_the_row_delete_button_is_a_tool_button_too(page) -> None:
    from krok_helper.video_download import video_download_page as module

    button = module._create_delete_button("删除")
    try:
        assert isinstance(button, QToolButton)
    finally:
        button.deleteLater()


# ── 「第 N 个 …」导航行 ──────────────────────────────────────


def _show_details(page: VideoDownloadPage) -> None:
    from krok_helper.video_download.download_task import VideoInfo
    from krok_helper.video_download.video_download_page import ParsedBatch

    page._handle_parse_finished(ParsedBatch([
        VideoInfo(f"https://example.org/{i}", "YouTube", f"Track {i}", "Author", 123)
        for i in range(2)
    ], []))
    QApplication.instance().processEvents()


def _center_y(page: VideoDownloadPage, widget) -> int:
    return widget.mapTo(page, widget.rect().center()).y()


def test_download_preferences_follow_the_queue_and_language(page, monkeypatch):
    from krok_helper.localization import apply_language

    path = "D:/" + "Evening/" * 20 + "Live"
    monkeypatch.setattr(page, "_effective_save_dir", lambda: path)
    page.resize(960, 760)
    page.concurrent_combo.setCurrentText("2")
    header = (page.concurrent_combo, page.task_filter, page.download_settings_button, page.more_button)
    try:
        for code, prefix in (("en_US", "Save to: "), ("ja_JP", "保存先："), ("zh_CN", "保存位置：")):
            apply_language(code)
            page.retranslate_ui()
            QApplication.processEvents()
            assert page.concurrent_combo.currentText() == "2"
            assert page.settings.video_download_concurrent_count == 2
            assert all(page._panel_cards["download"].isAncestorOf(w) for w in header)
            for left, right in zip(header, header[1:]):
                assert abs(_center_y(page, left) - _center_y(page, right)) <= 2
                assert left.geometry().right() < right.x()
            assert page.download_settings_button.accessibleName() == page.download_settings_button.toolTip()
            assert page.destination_label.toolTip() == prefix + path
            assert page.destination_label.text().endswith("Live")
            assert page.destination_label.text() != page.destination_label.toolTip()
            assert abs(_center_y(page, page.destination_label) - _center_y(page, page.open_folder_button)) <= 2
            assert page.download_hint_label.geometry().right() < page.destination_label.x()
            assert page.destination_label.geometry().right() < page.open_folder_button.x()
        page._toggle_panel_collapsed("download")
        assert page.destination_label.isHidden()
        assert all(w.isVisible() for w in header)
        page._toggle_panel_collapsed("download")
        assert page.destination_label.isVisible()
    finally:
        apply_language("zh_CN")


def test_the_task_switch_row_sits_on_the_card_title_line(page) -> None:
    """它是"当前在看第几个视频"的导航，属于标题的一部分，不该另起一行。"""
    _show_details(page)

    offset = abs(
        _center_y(page, page.task_switch_row)
        - _center_y(page, page.delete_current_task_button)
    )

    assert offset <= 4, f"导航行和标题行差了 {offset}px"


def test_the_task_switch_row_hides_without_a_video(page) -> None:
    assert page.video_details_stack.currentIndex() == 0
    assert not page.task_switch_row.isVisible()


def test_collapsing_hides_the_task_switch_row(page) -> None:
    _show_details(page)

    page._toggle_panel_collapsed("info")
    QApplication.instance().processEvents()

    assert not page.task_switch_row.isVisible()


def test_expanding_restores_it_only_when_there_is_a_video(page) -> None:
    """展开是无差别 show 的，空状态下不能把导航行也放出来。"""
    page._toggle_panel_collapsed("info")
    QApplication.instance().processEvents()

    page._toggle_panel_collapsed("info")
    QApplication.instance().processEvents()

    assert page.video_details_stack.currentIndex() == 0
    assert not page.task_switch_row.isVisible()

    _show_details(page)

    assert page.task_switch_row.isVisible()


def test_qr_placeholder_follows_theme_but_scan_margin_stays_white(page):
    from PyQt6.QtGui import QColor
    from krok_helper.theme_workbench import ThemeMode, palette, theme
    from krok_helper.video_download.bilibili_auth import render_qr_png

    qr = page.qr_placeholder
    url = "https://example.com/login"
    png = render_qr_png(url)

    def margin():
        image = qr.grab().toImage()
        return image.pixelColor(image.width() // 2, round(8 * image.devicePixelRatio()))

    original = theme.mode
    try:
        for mode in (ThemeMode.DARK, ThemeMode.LIGHT):
            theme.mode = mode
            QApplication.processEvents()
            qr.set_message("…")
            assert margin() == QColor(palette().input_bg)
            qr.set_qr_image(png, url)
            assert margin() == QColor("white")
    finally:
        theme.mode = original


def test_theme_change_keeps_account_selection_and_recolors_empty_state(page):
    from PyQt6.QtGui import QColor
    from PyQt6.QtWidgets import QLabel
    from krok_helper.theme_workbench import ThemeMode, palette, theme
    from krok_helper.video_download.video_download_page import SOURCE_YOUTUBE, SOURCE_BILIBILI

    original = theme.mode
    title = page.video_details_stack.findChild(QLabel, "EmptyTitle")
    account_sheet = page.account_segment_row.styleSheet()
    try:
        assert page.account_stack.isVisible() and page.qr_placeholder.isVisible()
        assert page.account_stack.window() is page.window()
        page.youtube_status_row.clicked.emit()
        assert page.youtube_login_button.isVisible()
        for mode in (ThemeMode.DARK, ThemeMode.LIGHT):
            theme.mode = mode
            QApplication.processEvents()
            p = palette()
            assert page.account_stack.currentIndex() == 1
            assert page.account_segment_row.styleSheet() == account_sheet
            assert page.youtube_segment.title_label.palette().windowText().color() == QColor(p.panel_title)
            assert page.bilibili_segment.title_label.palette().windowText().color() == QColor(p.text_secondary)
            assert title.palette().windowText().color() == QColor(p.secondary_button_text)
        page.bilibili_status_row.clicked.emit()
        assert page.qr_placeholder.isVisible()
        assert page.bilibili_segment.title_label.palette().windowText().color() == QColor(p.panel_title)
    finally:
        theme.mode = original


def test_queue_recolors_without_resetting_progress_or_selection(page, make_video_info):
    from PyQt6.QtGui import QColor
    from krok_helper.theme_workbench import ThemeMode, palette, theme
    from krok_helper.video_download.download_task import TASK_STATUS_DOWNLOADING, TASK_STATUS_FAILED
    from krok_helper.video_download.video_download_page import ParsedBatch

    page._handle_parse_finished(ParsedBatch([
        make_video_info(url=f"https://example.org/{i}") for i in range(2)
    ], []))
    active, failed = page._tasks
    active.status, active.progress = TASK_STATUS_DOWNLOADING, 63.4
    failed.status = TASK_STATUS_FAILED
    page._refresh_download_table()
    table = page.download_table
    table.selectRow(1)
    action = table.cellWidget(0, 6)
    assert action is not None
    original = theme.mode
    try:
        for mode in (ThemeMode.DARK, ThemeMode.LIGHT):
            theme.mode = mode
            QApplication.processEvents()
            assert page._current_task() is failed
            assert page.task_switch_combo.currentIndex() == 1
            assert table.cellWidget(0, 6) is action
            assert table.item(0, 4).text() == "63%"
            image = table.viewport().grab().toImage()
            for row, bg in enumerate((palette().processing_bg, palette().error_bg)):
                center = table.visualItemRect(table.item(row, 0)).center()
                # Sample inside the badge above the translated text.
                ratio = image.devicePixelRatio()
                assert image.pixelColor(round(center.x() * ratio), round((center.y() - 9) * ratio)) == QColor(bg)
    finally:
        theme.mode = original


def test_single_video_options_and_live_filename_are_visible(page, make_video_info, qtbot):
    from krok_helper.video_download.video_download_page import ParsedBatch

    page.resize(1090, 710)
    page._handle_parse_finished(ParsedBatch([make_video_info(title="Evening")], []))
    qtbot.waitUntil(lambda: page.video_details_scroll.verticalScrollBar().maximum() == 0
                    and not page.format_combo.visibleRegion().isEmpty())
    assert not page.task_switch_row.isVisible()
    assert page.download_table.columnWidth(1) > 250
    page.naming_rule_combo.setCurrentIndex(2)
    page.custom_template_edit.setText("{uploader} - {title}")
    qtbot.waitUntil(lambda: not page.filename_preview.visibleRegion().isEmpty())
    assert "Uploader - Evening [1080p]" in page.filename_preview.toolTip()
    page.custom_template_edit.setText("{invalid}")
    assert "模板无效" in page.filename_preview.toolTip()
    assert not page.settings.video_download_content_splitter_sizes


def test_multiline_entry_retries_only_failed_links(page, monkeypatch, qtbot, make_video_info):
    from krok_helper.video_download.video_download_page import YtDlpService

    calls = []
    def extract(self, url, cookie_file):
        calls.append(url)
        if url.endswith("2") and len(calls) == 2:
            raise ValueError("fixture")
        return [make_video_info(url=url)]

    monkeypatch.setattr(YtDlpService, "extract_infos", extract)
    first, second = "https://www.youtube.com/watch?v=1", "https://www.youtube.com/watch?v=2"
    initial_height = page.link_input.height()
    page.link_input.setPlainText(first)
    qtbot.keyClick(page.link_input, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    # setPlainText starts the caret at the beginning.
    assert page.link_input.blockCount() == 2
    page.link_input.setPlainText(first + "\n" + second)
    qtbot.waitUntil(lambda: page.link_input.height() > initial_height)
    qtbot.keyClick(page.link_input, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: page._parse_worker is None)
    assert calls == [first, second]
    assert page.retry_parse_button.isVisible()
    page.retry_parse_button.click()
    qtbot.waitUntil(lambda: page._parse_worker is None)
    assert calls == [first, second, second]
    assert len(page._tasks) == 2
    assert not page.retry_parse_button.isVisible()
    assert page.link_input.toPlainText() == first + "\n" + second


def test_filter_bulk_options_and_clear_completed_keep_other_tasks(page, make_video_info):
    from krok_helper.video_download.download_task import TASK_STATUS_COMPLETED, TASK_STATUS_FAILED
    from krok_helper.video_download.video_download_page import ParsedBatch

    page._handle_parse_finished(ParsedBatch([
        make_video_info(url=f"https://example.org/{i}") for i in range(4)
    ], []))
    current, waiting, completed, failed = page._tasks
    completed.status = TASK_STATUS_COMPLETED
    failed.status = TASK_STATUS_FAILED
    page._refresh_download_table()
    page.naming_rule_combo.setCurrentIndex(2)
    page.custom_template_edit.setText("{title} - live")
    page.per_video_thumbnail_checkbox.setChecked(True)
    page._apply_options_to_waiting()
    assert waiting.download_thumbnail and waiting.custom_template == current.custom_template
    assert not completed.download_thumbnail and not failed.download_thumbnail
    page.task_filter.setCurrentIndex(page.task_filter.findData(TASK_STATUS_FAILED))
    assert [page.download_table.isRowHidden(i) for i in range(4)] == [True, True, True, False]
    assert page._current_task() is failed
    page._clear_completed()
    assert page._tasks == [current, waiting, failed]
    assert page._current_task() is failed
    assert not page.download_table.isRowHidden(2)


def test_single_concurrent_slot_drains_queue_and_retry_skips_cancelled(page, make_video_info, qtbot, monkeypatch):
    from krok_helper.video_download.download_task import TASK_STATUS_COMPLETED, TASK_STATUS_CANCELLED
    from krok_helper.video_download.video_download_page import ParsedBatch, YtDlpService

    calls = []
    def download(self, task, options, progress):
        calls.append(task.title)
        if task.title == "1" and len(calls) == 2:
            raise ValueError("fixture")

    monkeypatch.setattr(YtDlpService, "download", download)
    page.concurrent_combo.setCurrentText("1")
    assert page.settings.video_download_concurrent_count == 1
    page._handle_parse_finished(ParsedBatch([
        make_video_info(url=f"https://example.org/{i}", title=str(i)) for i in range(4)
    ], []))
    page._cancel_task(page._tasks[3].task_id)
    page.start_all_button.click()
    qtbot.waitUntil(lambda: not page._running_workers)
    assert calls == ["0", "1", "2"]
    assert "重试失败任务" in page.start_all_button.text()
    page.start_all_button.click()
    qtbot.waitUntil(lambda: not page._running_workers)
    assert calls == ["0", "1", "2", "1"]
    assert [task.status for task in page._tasks] == [TASK_STATUS_COMPLETED] * 3 + [TASK_STATUS_CANCELLED]


def test_detail_navigation_shows_position_and_preserves_individual_titles(page, make_video_info, qtbot):
    from krok_helper.video_download.video_download_page import ParsedBatch

    page._handle_parse_finished(ParsedBatch([
        make_video_info(url=f"https://example.org/{i}", title=f"Live session {i}")
        for i in range(1, 4)
    ], []))
    qtbot.waitUntil(page.task_switch_row.isVisible)
    assert page.task_switch_combo.text() == "1 / 3"
    assert "Live session 2" in page.task_switch_combo.itemText(1)
    page.next_task_button.click()
    assert page.task_switch_combo.text() == "2 / 3"
    assert page.info_value_labels["title"].text() == "Live session 2"
    page.task_switch_combo.setCurrentIndex(2)
    assert page.task_switch_combo.text() == "3 / 3"
    assert page.download_table.currentRow() == 2
    assert not page.next_task_button.isEnabled()
    page.prev_task_button.click()
    page._delete_current_task()
    assert page.task_switch_combo.text() == "2 / 2"
    assert page.task_switch_combo.toolTip() == "Live session 3"


def test_detail_controls_reflow_without_changing_the_current_task(page, make_video_info, qtbot):
    from krok_helper.video_download.download_task import AudioTrackOption
    from krok_helper.video_download.video_download_page import ParsedBatch

    info = make_video_info()
    info.audio_tracks = [AudioTrackOption("ja", "1", "日本語"), AudioTrackOption("en", "2", "English")]
    page._handle_parse_finished(ParsedBatch([info], []))
    page.naming_rule_combo.setCurrentIndex(2)
    page.custom_template_edit.setText("{title} - MV")
    current = page._current_task()
    controls = (page.format_combo, page.audio_track_combo, page.naming_rule_combo)
    for width, compact in ((1400, False), (1000, True), (1400, False)):
        page.resize(width, 800)
        # The scrollbar can still report the empty page's zero range before the queued resize.
        qtbot.waitUntil(lambda: not page._layout_timer.isActive() and page.detail_body._compact == compact and
                        page.video_details_scroll.verticalScrollBar().maximum() == 0)
        positions = [control.mapTo(page, control.rect().topLeft()) for control in controls]
        assert len({pos.x() for pos in positions}) == 1
        assert len({control.height() for control in controls}) == 1
        cover_bottom = page.thumbnail_label.mapTo(page, page.thumbnail_label.rect().bottomRight()).y()
        assert (positions[0].y() > cover_bottom) == compact
        assert page._current_task() is current
        assert page.custom_template_edit.text() == "{title} - MV"
        assert not page.filename_preview.visibleRegion().isEmpty()


def test_long_details_fit_without_shortening_the_task_or_selected_options(page, make_video_info, qtbot):
    from krok_helper.video_download.download_task import AudioTrackOption
    from krok_helper.video_download.video_download_page import ParsedBatch

    title = "Studio Live " * 50 + "P2"
    info = make_video_info(title=title)
    info.formats[0].video_codec = "High dynamic range " * 20 + "H.264"
    info.formats[0].requires_merge = True
    info.audio_tracks = [
        AudioTrackOption("ja", "1", "Studio Mix " * 30, is_default=True),
        AudioTrackOption("en", "2", "English"),
    ]
    page._handle_parse_finished(ParsedBatch([info, make_video_info(url="https://example.org/2")], []))
    assert page.task_switch_combo.itemText(0).endswith("P2")
    assert len(page.task_switch_combo.itemText(0)) < len(title)
    label = page.info_value_labels["title"]
    for width, compact in ((1000, True), (1600, False)):
        page.resize(width, 800)
        qtbot.waitUntil(lambda: page.detail_body._compact == compact and page.audio_track_combo.isVisible())
        # The title wraps in full so a mouse drag copies the real text.
        assert page._current_task().title == label.text() == title
        assert label.width() <= page.detail_body.width()
        assert len(page.filename_preview.text()) < len(page.filename_preview.toolTip())
        for combo in (page.format_combo, page.audio_track_combo):
            assert combo.currentText() in combo.toolTip()
            assert len(combo.text()) < len(combo.currentText())
            assert combo.fontMetrics().horizontalAdvance(combo.text()) < combo.width() - 20
