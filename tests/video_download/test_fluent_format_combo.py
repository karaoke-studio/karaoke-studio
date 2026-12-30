from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QSplitter
from qfluentwidgets import ComboBox
from qfluentwidgets.components.widgets.combo_box import ComboBoxMenu

from krok_helper.settings import AppSettings
from krok_helper.ui_kit import StyledComboBox, WhiteComboBoxMenu, combo_box_view_qss
from krok_helper.video_download.video_download_page import VIDEO_INFO_COLLAPSED_HEIGHT, VideoDownloadPage


def test_quality_choices_change_task_and_lock_during_download(monkeypatch, make_video_info):
    from krok_helper.video_download.download_task import FormatOption, TASK_STATUS_DOWNLOADING
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(VideoDownloadPage, "_refresh_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_refresh_youtube_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_ensure_qr_login", lambda _self: None)
    formats = [FormatOption(
        option_id=str(height), download_format=selector, format_label="MP4 + 音频",
        resolution=f"{height}p", video_codec="h264", audio_codec="aac", is_recommended=index == 0,
    ) for index, (height, selector) in enumerate([(1080, "137+140"), (720, "136+140"), (360, "18")])]
    page = VideoDownloadPage(AppSettings(), lambda: None)
    try:
        task = page._create_download_task(make_video_info(formats=formats))
        page._tasks.append(task)
        page._task_index[task.task_id] = task
        page._current_task_id = task.task_id
        page._refresh_preview()
        assert page.format_combo.count() == 3
        assert page.format_combo.currentText().startswith("1080p（推荐）")
        assert not page.format_hint_label.isHidden()
        assert "3 种" in page.format_hint_label.text()
        page.format_combo.setCurrentIndex(1)
        assert task.selected_format.download_format == "136+140"
        assert page.format_combo.currentText().startswith("720p")
        task.status = TASK_STATUS_DOWNLOADING
        page._refresh_preview()
        assert not page.format_combo.isEnabled()
        page._handle_format_combo_changed(2)
        assert task.selected_format.download_format == "136+140"
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_format_selector_uses_native_fluent_combo(monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(VideoDownloadPage, "_refresh_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_refresh_youtube_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_ensure_qr_login", lambda _self: None)

    page = VideoDownloadPage(AppSettings(), lambda: None)
    try:
        assert type(page.format_combo) is ComboBox
        assert type(page.format_combo._createComboMenu()) is ComboBoxMenu
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_styled_combo_popups_follow_the_theme(monkeypatch, qtbot) -> None:
    """下拉面板必须用 ``ui_kit`` 的主题化菜单，深色下不得仍是浅色底。

    回归：本页曾自带一份硬编码白底 + ``#FFF1F2`` 选中色的 ``WhiteComboBoxMenu``
    拷贝，深色模式下弹窗整块仍是浅色（非选中项还继承了深色主题的白字，白底白字
    直接不可读）。修复方式是删掉本地拷贝、复用 ``ui_kit`` 按 ``palette()`` 出样式
    的版本 —— 这里同时钉住血统（不许再冒出本地拷贝）与行为（深色下样式翻黑）。
    """
    import krok_helper.theme_workbench as workbench
    import krok_helper.video_download.video_download_page as page_module

    assert page_module.StyledComboBox is StyledComboBox

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(VideoDownloadPage, "_refresh_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_refresh_youtube_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_ensure_qr_login", lambda _self: None)

    page = VideoDownloadPage(AppSettings(), lambda: None)
    menus = []
    original = workbench.theme.mode
    try:
        for combo in (page.task_switch_combo, page.naming_rule_combo):
            assert type(combo) is StyledComboBox
            workbench.theme.mode = workbench.ThemeMode.LIGHT
            menu = combo._createComboMenu()
            menus.append(menu)
            assert type(menu) is WhiteComboBoxMenu
            menu.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            menu.show()
            assert menu.view.styleSheet() == combo_box_view_qss()
            workbench.theme.mode = workbench.ThemeMode.DARK
            qtbot.waitUntil(lambda: menu.view.styleSheet() == combo_box_view_qss())
            assert "#FFF1F2" not in menu.view.styleSheet(), "深色下拉面板仍在用浅色选中底"
            menu.hide()
    finally:
        workbench.theme.mode = original
        for menu in menus:
            menu.deleteLater()
        page.close()
        page.deleteLater()
        app.processEvents()


def test_download_workspace_panels_use_buttons_for_safe_collapsing(monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(VideoDownloadPage, "_refresh_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_refresh_youtube_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_ensure_qr_login", lambda _self: None)

    page = VideoDownloadPage(AppSettings(), lambda: None)
    try:
        assert isinstance(page.main_splitter, QSplitter)
        assert page.main_splitter.orientation() == Qt.Orientation.Horizontal
        assert page.main_splitter.count() == 2
        assert not page.main_splitter.childrenCollapsible()

        assert isinstance(page.content_splitter, QSplitter)
        assert page.content_splitter.orientation() == Qt.Orientation.Vertical
        assert page.content_splitter.count() == 3
        assert not page.content_splitter.childrenCollapsible()

        page.resize(1480, 900)
        page.show()
        app.processEvents()

        page.main_splitter.setSizes([0, 1400])
        page.content_splitter.setSizes([0, 0, 800])
        app.processEvents()
        assert page.main_splitter.sizes()[0] > 0
        assert all(size > 0 for size in page.content_splitter.sizes())

        page._panel_collapse_buttons["input"].click()
        page._panel_collapse_buttons["info"].click()
        app.processEvents()
        assert page._collapsed_panels == {"input", "info"}
        assert page.link_input.isHidden()
        # 信息卡内容套滚动区后，折叠隐藏的是滚动容器本身；stack 随之不可见。
        assert page.video_details_scroll.isHidden()
        assert not page.video_details_stack.isVisible()
        assert page.content_splitter.widget(0).height() == VIDEO_INFO_COLLAPSED_HEIGHT
        assert page.content_splitter.widget(1).height() == VIDEO_INFO_COLLAPSED_HEIGHT
        assert not page.download_table.isHidden()
        assert not page._panel_collapse_buttons["download"].isEnabled()

        page._panel_collapse_buttons["download"].click()
        assert page._collapsed_panels == {"input", "info"}

        page._panel_collapse_buttons["input"].click()
        app.processEvents()
        assert page._collapsed_panels == {"info"}
        assert not page.link_input.isHidden()
        assert page._panel_collapse_buttons["download"].isEnabled()

        page._panel_collapse_buttons["download"].click()
        app.processEvents()
        assert page._collapsed_panels == {"info", "download"}
        info_height = page.content_splitter.widget(1).height()
        download_height = page.content_splitter.widget(2).height()
        assert info_height == VIDEO_INFO_COLLAPSED_HEIGHT
        assert download_height == info_height

        input_card = page.content_splitter.widget(0)
        info_card = page.content_splitter.widget(1)
        assert input_card.maximumHeight() > input_card.minimumHeight()
        assert info_card.maximumHeight() == info_card.minimumHeight()
        assert page.link_input.maximumHeight() > page.link_input.minimumHeight()
        assert page.task_switch_combo.maximumWidth() > page.task_switch_combo.minimumWidth()
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_audio_track_choice_rebuilds_formats_and_output_name(monkeypatch, make_video_info):
    from krok_helper.video_download.download_task import (
        AudioTrackOption,
        FormatOption,
        TASK_STATUS_COMPLETED,
        TASK_STATUS_DOWNLOADING,
    )
    from krok_helper.video_download.ytdlp_service import YtDlpService

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(VideoDownloadPage, "_refresh_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_refresh_youtube_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_ensure_qr_login", lambda _self: None)
    original = AudioTrackOption(
        track_id="en|English original (default)", format_id="140-1", name="English", language="en",
        is_original=True, is_default=True, audio_codec="mp4a.40.2", filesize=100,
    )
    japanese = AudioTrackOption(
        track_id="ja|Japanese", format_id="140-2", name="Japanese", language="ja",
        audio_codec="mp4a.40.2", filesize=200,
    )
    formats = [
        FormatOption(
            option_id="1080", download_format="137+140-1", format_label="MP4 + 音频", resolution="1080p",
            video_codec="avc1", audio_codec="mp4a", filesize=1100, is_recommended=True, requires_merge=True,
            video_format_id="137", video_filesize=1000, audio_track_id=original.track_id,
        ),
        FormatOption(
            option_id="360", download_format="18", format_label="MP4", resolution="360p",
            video_codec="avc1", audio_codec="mp4a",
        ),
    ]
    info = make_video_info(formats=formats)
    info.audio_tracks = [original, japanese]
    page = VideoDownloadPage(AppSettings(), lambda: None)
    try:
        task = page._create_download_task(info)
        page._tasks.append(task)
        page._task_index[task.task_id] = task
        page._current_task_id = task.task_id
        page._refresh_preview()
        assert not page.audio_track_combo.isHidden()
        assert page.audio_track_combo.count() == 2
        assert page.audio_track_combo.currentText() == "English [en]（原声）"
        assert YtDlpService._audio_track_filename_tag(task) == ""

        page.audio_track_combo.setCurrentIndex(1)
        assert task.selected_audio_track_id == japanese.track_id
        assert task.selected_format.option_id == "1080"
        assert task.selected_format.download_format == "137+140-2"
        assert task.selected_format.filesize == 1200
        assert YtDlpService._audio_track_filename_tag(task) == "ja"
        assert info.formats[0].download_format == "137+140-1"  # parsed formats stay untouched

        # Progressive formats carry their own audio: the choice is kept but cannot apply.
        page.format_combo.setCurrentIndex(1)
        assert task.selected_format.download_format == "18"
        assert not page.audio_track_combo.isEnabled()
        assert YtDlpService._audio_track_filename_tag(task) == ""
        page.format_combo.setCurrentIndex(0)
        assert task.selected_format.download_format == "137+140-2"

        task.status = TASK_STATUS_DOWNLOADING
        page._refresh_preview()
        assert not page.audio_track_combo.isEnabled()

        # A finished download spawns a new task for another track instead of mutating it.
        task.status = TASK_STATUS_COMPLETED
        page._refresh_preview()
        page.audio_track_combo.setCurrentIndex(0)
        assert task.selected_format.download_format == "137+140-2"
        duplicated = page._current_task()
        assert duplicated is not task
        assert duplicated.selected_audio_track_id == ""
        assert duplicated.selected_format.download_format == "137+140-1"
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_single_track_video_hides_audio_track_choice(monkeypatch, make_video_info):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(VideoDownloadPage, "_refresh_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_refresh_youtube_cookie_status", lambda _self: None)
    monkeypatch.setattr(VideoDownloadPage, "_ensure_qr_login", lambda _self: None)
    page = VideoDownloadPage(AppSettings(), lambda: None)
    try:
        task = page._create_download_task(make_video_info())
        page._tasks.append(task)
        page._task_index[task.task_id] = task
        page._current_task_id = task.task_id
        page._refresh_preview()
        assert page.audio_track_combo.isHidden()
        assert page.audio_track_label.isHidden()
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
