from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QScrollArea, QWidget

from krok_helper import gui_qt
from krok_helper.global_settings import page as settings_page
from krok_helper.settings import AppSettings
from krok_helper.updater.settings import UpdaterSettings


def _contains_cjk(text: str) -> bool:
    return any("\u3400" <= char <= "\u9fff" for char in text)


class _SettingsHost(QWidget):
    """满足 ``SettingsHost`` 的最小替身 —— 对话框只能碰到这些。"""

    def __init__(self) -> None:
        super().__init__()
        self.settings = AppSettings()
        self.ffmpeg_dir_text = ""
        self.output_name_mode_value = "fixed"
        self.on_name_template_value = "{video_name}_on"
        self.off_name_template_value = "{video_name}_off"
        self.lyrics_timing_reload_count = 0

    def install_single_click_combo_behavior(self, _combo: QWidget) -> None:
        pass

    def set_ui_language(self, code: str) -> None:
        self.settings.ui_language = code

    def set_ui_font_family(self, family: str) -> None:
        self.settings.ui_font_family = family

    def set_bilibili_publish_visible(self, visible: bool) -> None:
        self.settings.show_bilibili_publish = visible

    def set_ffmpeg_dir(self, path) -> None:
        # 与外壳的实现同义：None 表示"走系统 PATH"，记成空串。
        self.ffmpeg_dir_text = str(path) if path is not None else ""

    def sync_ffmpeg_labels(self) -> None:
        pass

    def sync_lyrics_timing_host_paths(self) -> None:
        pass

    def reload_lyrics_timing_settings(self) -> bool:
        self.lyrics_timing_reload_count += 1
        return True

    def start_workbench_update_check(self, *, manual: bool) -> None:
        pass

    def build_alignment_settings_fragment(self, parent=None) -> QWidget:
        return QWidget(parent)

    def collect_page_settings(self) -> None:
        pass


def _open_global_settings_dialog(monkeypatch, *, host_stylesheet=None):
    app = QApplication.instance() or QApplication([])
    captured: dict[str, settings_page.QDialog] = {}

    monkeypatch.setattr(
        settings_page,
        "ensure_updater_settings",
        lambda _settings: UpdaterSettings(),
    )

    def capture_dialog(dialog: settings_page.QDialog) -> int:
        captured["dialog"] = dialog
        dialog.show()
        app.processEvents()
        return 0

    monkeypatch.setattr(settings_page.ModelessDialog, "exec", capture_dialog)

    host = _SettingsHost()
    if host_stylesheet is not None:
        host.setStyleSheet(host_stylesheet)
    settings_page.SettingsDialogs(host=host, parent=host).open_global_settings()

    return app, captured["dialog"], host


@pytest.mark.skipif(sys.platform != "win32", reason="Windows text rendering")
def test_settings_interface_uses_physical_text_size_for_each_role(qapp, monkeypatch):
    from PyQt6.QtGui import QFont, QFontDatabase, QFontInfo
    from PyQt6.QtWidgets import QAbstractButton
    from qfluentwidgets import fontFamilies, setFontFamilies
    from krok_helper.theme_workbench import build_app_qss
    from krok_helper.ui_kit import workbench_ui_fonts

    family = "Microsoft YaHei UI"
    if family not in QFontDatabase.families():
        pytest.skip("requires the Windows Microsoft YaHei UI font")
    original_families = fontFamilies()
    try:
        setFontFamilies([family])
        workbench_ui_fonts().refresh()
        _, dialog, host = _open_global_settings_dialog(monkeypatch, host_stylesheet=build_app_qss())
        pivot = dialog.findChild(settings_page.Pivot)
        tab = next(button for button in pivot.findChildren(QAbstractButton) if button.text() == "界面")
        tab.click()
        qapp.processEvents()
        card = dialog.findChild(settings_page.ComboBox, "WorkbenchLanguageCombo").parentWidget()
        for control in (dialog.findChild(settings_page.SubtitleLabel), tab, card.titleLabel, card.contentLabel):
            assert control.isVisible()
            font = control.font()
            assert QFontInfo(font).family() == family
            assert font.weight() == QFont.Weight.Normal
            ppem = int(font.pixelSize() * control.devicePixelRatioF() + 0.5)
            expected = (QFont.HintingPreference.PreferNoHinting if ppem > 21
                        else QFont.HintingPreference.PreferVerticalHinting)
            assert font.hintingPreference() == expected, (control.text(), ppem)
        dialog.close()
        host.close()
    finally:
        setFontFamilies(original_families)


def test_about_feedback_opens_one_native_window_and_keeps_draft(qapp, monkeypatch, tmp_path):
    from krok_helper.global_settings import feedback_client
    from krok_helper.global_settings.feedback_dialog import FeedbackDialog

    monkeypatch.setattr(feedback_client, "get_settings_path", lambda: tmp_path / "settings.json")
    _, settings, host = _open_global_settings_dialog(monkeypatch)
    stack = settings.findChild(settings_page.QStackedWidget)
    stack.setCurrentIndex(3)
    card = next(c for c in stack.currentWidget().findChildren(settings_page.PushSettingCard)
                if c.titleLabel.text() == "问题与建议")
    card.button.click()
    feedback = host.findChild(FeedbackDialog)
    assert feedback.isVisible() and not feedback.isModal()
    feedback.title.setText("尚未提交")
    feedback.close()
    card.button.click()
    assert host.findChildren(FeedbackDialog) == [feedback]
    assert feedback.title.text() == "尚未提交"
    settings.close()
    assert feedback.isVisible()
    feedback.close()
    host.close()


def test_imported_sug_settings_are_applied_without_restart(monkeypatch) -> None:
    QApplication.instance() or QApplication([])
    host = _SettingsHost()
    messages: list[str] = []
    saved: list[AppSettings] = []
    report = {
        "imported": ["config.json", "singers.json"],
        "missing": [],
        "errors": [],
        "skipped_unknown_keys": [],
        "added_dict_entries": 0,
        "added_singers": 2,
    }
    monkeypatch.setattr(
        settings_page.QFileDialog,
        "getExistingDirectory",
        lambda *_args, **_kwargs: "D:/legacy-sug",
    )
    monkeypatch.setattr(settings_page, "ask_fluent_confirm", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(settings_page, "import_legacy_sug_settings", lambda *_args: report)
    monkeypatch.setattr(settings_page, "save_app_settings", lambda settings: saved.append(settings))
    monkeypatch.setattr(
        settings_page,
        "show_fluent_info",
        lambda _parent, message: messages.append(message),
    )

    settings_page.SettingsDialogs(host=host, parent=host)._import_legacy_sug_for_dialog(host)

    assert saved == [host.settings]
    assert host.lyrics_timing_reload_count == 1
    assert messages and "已立即应用到打轴模块，无需重启工作台" in messages[0]
    host.close()


def test_settings_entry_keeps_window_geometry_and_content_stable(monkeypatch, qtbot):
    from PyQt6.QtCore import Qt
    from krok_helper import ui_motion

    monkeypatch.setattr(ui_motion, "can_animate", lambda widget: widget.isVisible())
    dialog = settings_page._SettingsDialog()
    qtbot.addWidget(dialog)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    layout = settings_page.QVBoxLayout(dialog)
    heading = settings_page.QLabel("Settings")
    layout.addWidget(heading)
    body = settings_page.QWidget()
    layout.addWidget(body)
    dialog.entry_widgets = (heading,)
    dialog.show()
    geometry = dialog.geometry()
    assert body.graphicsEffect() is None and dialog.graphicsEffect() is None
    motion = heading.graphicsEffect().motion
    motion.setCurrentTime(60)
    dialog.grab()
    motion.setCurrentTime(motion.duration())
    assert dialog.geometry() == geometry and heading.graphicsEffect() is None


def test_global_settings_actions_stay_outside_scroll_area(monkeypatch) -> None:
    _app, dialog, host = _open_global_settings_dialog(monkeypatch)
    scroll_areas = dialog.findChildren(QScrollArea)
    buttons = {button.text(): button for button in dialog.findChildren(settings_page.QPushButton)}

    assert scroll_areas
    save_button = buttons["保存设置"]
    close_button = buttons["关闭"]

    for scroll in scroll_areas:
        assert not scroll.isAncestorOf(save_button)
        assert not scroll.isAncestorOf(close_button)

    settings_stack = dialog.findChild(settings_page.QStackedWidget)
    assert settings_stack is not None
    stack_top = settings_stack.mapTo(dialog, settings_stack.rect().topLeft()).y()
    save_center = save_button.mapTo(dialog, save_button.rect().center())
    close_center = close_button.mapTo(dialog, close_button.rect().center())
    assert save_center.y() < stack_top
    assert save_center.x() > dialog.width() / 2
    assert save_center.x() < close_center.x()

    dialog.close()
    host.close()


def test_application_update_controls_use_setting_cards(monkeypatch) -> None:
    app, dialog, host = _open_global_settings_dialog(monkeypatch)
    settings_stack = dialog.findChild(settings_page.QStackedWidget)
    assert settings_stack is not None
    settings_stack.setCurrentIndex(2)
    app.processEvents()

    update_group = next(
        group
        for group in dialog.findChildren(settings_page.SettingCardGroup)
        if group.titleLabel.text() == "应用更新"
    )
    # ExpandLayout.count() 不报告 widget 数量，改为按创建顺序遍历子 SettingCard。
    cards = update_group.findChildren(settings_page.SettingCard)
    assert [card.titleLabel.text() for card in cards] == [
        "启用工作台自动更新",
        "启动时静默检查更新",
        "启动检查间隔",
        "更新源优先级",
        "立即检查更新",
    ]

    # 两个开关卡使用 SwitchButton；间隔 / 顺序 / 立即检查卡保留原有控件。
    assert len(update_group.findChildren(settings_page.SwitchButton)) == 2

    buttons = {button.text() for button in update_group.findChildren(settings_page.QPushButton)}
    assert {"编辑顺序", "检查更新"} <= buttons

    interval_edits = [
        edit
        for edit in update_group.findChildren(settings_page.QLineEdit)
        if edit.text() == str(UpdaterSettings().min_check_interval_hours)
    ]
    assert interval_edits

    dialog.close()
    host.close()


def test_card_height_recovers_after_narrow_first_measurement() -> None:
    """构造期卡宽很窄时量出的多行标题高度，不能在拿到真实宽度后残留。"""
    app = QApplication.instance() or QApplication([])
    card = settings_page.SettingCard(settings_page.FIF.MOVE, "更新源优先级", "腾讯 CNB（国内推荐） → GitHub Release（官方）")
    card.resize(100, card.height())
    settings_page.relax_setting_card_height(card)
    assert card.titleLabel.minimumHeight() > card.titleLabel.fontMetrics().height()

    settings_page.relax_setting_card_height(card, available_width=740)

    assert card.titleLabel.minimumHeight() == card.titleLabel.fontMetrics().height()
    assert card.height() == 70
    card.close()
    app.processEvents()


@pytest.fixture
def ui_font_catalog(monkeypatch):
    monkeypatch.setattr(settings_page, "QFontDatabase", SimpleNamespace(
        families=lambda: ["Test UI Family", "Second Test UI Family"],
        isSmoothlyScalable=lambda family: True,
        isPrivateFamily=lambda family: False,
    ))


def test_language_switch_preserves_open_settings_drafts_and_scroll(qapp, monkeypatch, ui_font_catalog) -> None:
    from krok_helper import localization

    host = _SettingsHost()
    dialogs = settings_page.SettingsDialogs(host=host, parent=host)
    catalogs = {"zh_CN": None}
    for code in ("en_US", "ja_JP"):
        catalog = localization.load_catalog(code)
        catalogs[code] = catalog
    monkeypatch.setattr(localization, "_catalog", None)
    calls = []
    font_changes = []
    missing_family = "Missing Test Family With An Exceptionally Long Name " * 3
    host.settings.ui_font_family = missing_family

    def choose(code):
        calls.append(code)
        host.settings.ui_language = code
        monkeypatch.setattr(localization, "_catalog", catalogs[code])
        dialogs.retranslate_ui()

    def choose_font(family):
        font_changes.append(family)
        host.settings.ui_font_family = family

    monkeypatch.setattr(host, "set_ui_language", choose)
    monkeypatch.setattr(host, "set_ui_font_family", choose_font)
    monkeypatch.setattr(settings_page, "ensure_updater_settings", lambda _: UpdaterSettings())

    def exercise(dialog):
        dialog.resize(820, 560)
        dialog.show()
        stack = dialog.findChild(settings_page.QStackedWidget)
        stack.setCurrentIndex(2)
        qapp.processEvents()
        scroll = stack.currentWidget().verticalScrollBar()
        scroll.setValue(40)
        assert scroll.value() == 40
        proxy = next(edit for edit in dialog.findChildren(settings_page.QLineEdit)
                     if edit.placeholderText().startswith("http://"))
        proxy.setText("http://手動.example:5432")
        combo = dialog.findChild(settings_page.StyledComboBox, "WorkbenchLanguageCombo")
        timeout = dialog.findChild(settings_page.StyledComboBox, "AiSeparationTimeoutCombo")
        timeout.setCurrentIndex(timeout.findData(15))
        font_combo = dialog.findChild(settings_page.ComboBox, "WorkbenchFontCombo")
        assert font_combo.currentData() == missing_family
        assert font_combo.toolTip().startswith(missing_family)
        assert font_combo.fontMetrics().horizontalAdvance(font_combo.text()) < font_combo.width()
        update_status = next(label for label in dialog.findChildren(settings_page.QLabel)
                             if label.text().startswith("当前版本 v"))
        settings_page.set_update_status(update_status, "发现新版本 v{version}", version="10.0")
        for code in ("en_US", "ja_JP", "zh_CN"):
            combo.setCurrentIndex(combo.findData(code))
            qapp.processEvents()
            assert combo.currentData() == code
            accent = dialog.findChild(settings_page._AccentCombo)
            assert accent.currentData() == "red"
            assert accent.currentText() == localization.tr("Settings", "凛红")
            assert accent.accessibleName() == localization.tr("Settings", "界面配色")
            assert dialog.findChild(settings_page.QPushButton, "WorkbenchCustomAccent").text() == localization.tr(
                "Settings", "自选颜色"
            )
            assert timeout.currentData() == 15
            assert timeout.currentText() == localization.tr("Settings", "{minutes} 分钟").format(minutes=15)
            assert timeout.accessibleName() == localization.tr("Settings", "人声分离无响应时限")
            assert host.settings.ai_separation_timeout_minutes == 10
            assert font_combo.currentData() == missing_family
            assert font_combo.toolTip() == localization.tr("Settings", "{family}（不可用）").format(family=missing_family)
            assert font_combo.itemText(0) == localization.tr("Settings", "跟随界面语言")
            assert font_combo.accessibleName() == localization.tr("Settings", "界面字体")
            assert stack.currentIndex() == 2
            assert scroll.value() == 40
            assert proxy.text() == "http://手動.example:5432"
            assert dialog.windowTitle().endswith(localization.tr("Settings", "全局设置"))
            assert update_status.text() == localization.tr("Shell", "发现新版本 v{version}").format(version="10.0")
            if code == "en_US":
                # 切到英文后，"关于"页所有推送卡（含新增的诊断包卡）都必须跟着换字；
                # 漏登记到 _DialogTexts 的卡片会留下中文。
                about_cards = stack.widget(3).findChildren(settings_page.PushSettingCard)
                assert "Diagnostic information" in {
                    card.titleLabel.text() for card in about_cards
                }
                for card in about_cards:
                    for text in (
                        card.titleLabel.text(),
                        card.contentLabel.text(),
                        card.button.text(),
                    ):
                        assert not _contains_cjk(text), text
            for card in stack.currentWidget().findChildren(settings_page.SettingCard):
                assert card.titleLabel.height() >= card.titleLabel.heightForWidth(card.titleLabel.width())
        assert calls == ["en_US", "ja_JP", "zh_CN"]
        assert not font_changes
        font_combo.setCurrentIndex(1)
        qapp.processEvents()
        assert host.settings.ui_font_family == "Test UI Family"
        font_combo.setCurrentIndex(0)
        qapp.processEvents()
        assert font_changes == ["Test UI Family", ""]
        dialog.close()
        return 0

    monkeypatch.setattr(settings_page.ModelessDialog, "exec", exercise)
    dialogs.open_global_settings()
    host.close()


def test_interface_font_syncs_across_open_settings_windows(qapp, monkeypatch, ui_font_catalog) -> None:
    host = _SettingsHost()
    dialogs = settings_page.SettingsDialogs(host=host, parent=host)
    host.settings.ui_font_family = "Missing saved font"
    calls = []
    selectors = []

    def apply_font(family):
        calls.append(family)
        host.settings.ui_font_family = family
        dialogs.ui_font_family_changed.emit(family)

    def exercise(dialog):
        selectors.append(dialog.findChild(settings_page.ComboBox, "WorkbenchFontCombo"))
        if len(selectors) == 1:
            dialogs.open_global_settings()
        else:
            first, second = selectors
            assert first.currentData() == second.currentData() == "Missing saved font"
            first.setCurrentIndex(1)
            qapp.processEvents()
            assert first.currentData() == second.currentData() == "Test UI Family"
            # Both user choices can be pending before the first font is applied.
            first.setCurrentIndex(2)
            second.setCurrentIndex(0)
            qapp.processEvents()
            assert first.currentData() == second.currentData() == ""
        dialog.close()
        return 0

    monkeypatch.setattr(host, "set_ui_font_family", apply_font)
    monkeypatch.setattr(settings_page, "ensure_updater_settings", lambda _: UpdaterSettings())
    monkeypatch.setattr(settings_page.ModelessDialog, "exec", exercise)
    dialogs.open_global_settings()
    qapp.processEvents()
    assert calls == ["Test UI Family", "Second Test UI Family", ""]
    host.close()


def test_saved_source_in_update_prompt_syncs_open_settings_page(qapp, monkeypatch) -> None:
    """更新弹窗记住 CNB 后，已打开的设置页同步显示，再点保存仍保留该顺序。"""
    from krok_helper.updater import settings as settings_module

    host = _SettingsHost()
    dialogs = settings_page.SettingsDialogs(host=host, parent=host)
    preferred = ["github", "cnb"]
    monkeypatch.setattr(settings_module, "save_app_settings", lambda _: None)

    def change_source_while_page_is_open(dialog):
        updated = UpdaterSettings.load(host.settings)
        updated.source_order = preferred
        updated.save(host.settings)
        dialogs.source_order_saved.emit(preferred)
        card = next(card for card in dialog.findChildren(settings_page.SettingCard)
                    if card.titleLabel.text() == "更新源优先级")
        assert card.contentLabel.text().startswith(settings_page.SOURCE_LABELS["github"])
        next(button for button in dialog.findChildren(settings_page.QPushButton)
             if button.text() == "保存设置").click()
        return 0

    monkeypatch.setattr(settings_page.ModelessDialog, "exec", change_source_while_page_is_open)
    dialogs.open_global_settings()
    assert UpdaterSettings.load(host.settings).source_order == preferred
    host.close()


def test_ai_separation_timeout_saved_in_minutes(tmp_path, monkeypatch) -> None:
    from krok_helper.settings import load_app_settings

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path))
    (tmp_path / "settings.json").write_text('{"ai_separation_timeout_minutes": -1}', encoding="utf-8")
    assert load_app_settings().ai_separation_timeout_minutes == 10
    app, dialog, host = _open_global_settings_dialog(monkeypatch)
    combo = dialog.findChild(settings_page.StyledComboBox, "AiSeparationTimeoutCombo")
    assert combo.currentData() == 10
    assert [combo.itemData(i) for i in range(combo.count())] == [10, 15, 20]
    combo.setCurrentIndex(combo.findData(20))
    next(button for button in dialog.findChildren(settings_page.QPushButton)
         if button.text() == "保存设置").click()
    app.processEvents()
    assert host.settings.ai_separation_timeout_minutes == 20
    assert load_app_settings().ai_separation_timeout_minutes == 20
    dialog.close()
    host.close()


def test_using_system_path_saves_empty_ffmpeg_directory(monkeypatch) -> None:
    app, dialog, host = _open_global_settings_dialog(monkeypatch)
    monkeypatch.setattr(UpdaterSettings, "save", lambda self, settings: None)
    buttons = {button.text(): button for button in dialog.findChildren(settings_page.QPushButton)}

    buttons["使用系统 PATH"].click()
    buttons["保存设置"].click()
    app.processEvents()

    assert host.ffmpeg_dir_text == ""
    assert host.settings.ffmpeg_dir == ""

    dialog.close()
    host.close()


def test_set_ffmpeg_dir_accepts_none_as_system_path() -> None:
    host = _SettingsHost()

    host.set_ffmpeg_dir(None)

    assert host.ffmpeg_dir_text == ""
    host.close()


def test_ffmpeg_setup_applies_and_saves_shared_configuration(monkeypatch, tmp_path) -> None:
    from krok_helper import media_tools, media_tools_ui
    from PyQt6.QtTest import QTest
    from krok_helper.settings import load_app_settings

    tool_dir = tmp_path / "FFmpeg" / "bin"
    statuses = tuple(media_tools.ToolStatus(t, str(tool_dir / f"{t}.exe"), f"{t} version 9.0") for t in media_tools.TOOLS)
    monkeypatch.setattr(media_tools_ui, "inspect_tools", lambda *_, **__: statuses)
    app, dialog, host = _open_global_settings_dialog(monkeypatch)
    controller = app._link_media_tools_controller()
    card = next(card for card in dialog.findChildren(settings_page.PushSettingCard)
                if card.titleLabel.text() == "FFmpeg 工具包")
    card.button.click()
    for _ in range(200):
        QTest.qWait(10)
        if not controller.is_busy():
            break
    controller.check(apply=True)
    for _ in range(200):
        QTest.qWait(10)
        if not controller.is_busy():
            break
    assert not controller.is_busy()
    assert host.ffmpeg_dir_text == str(tool_dir)
    assert load_app_settings().ffmpeg_dir == str(tool_dir)
    assert any(edit.text() == str(tool_dir) for edit in dialog.findChildren(settings_page.QLineEdit))
    controller._dialog.close()
    dialog.close()
    host.close()


def test_update_source_order_dialog_is_mask_free_and_modeless() -> None:
    app = QApplication.instance() or QApplication([])
    host = QWidget()
    dialog = settings_page.UpdateSourceOrderDialog(["github", "ghproxy"], host)

    assert isinstance(dialog, settings_page.ModelessDialog)
    assert not dialog.isModal()
    assert dialog.windowModality() == Qt.WindowModality.NonModal
    assert host.isEnabled()

    dialog.close()
    host.close()
    app.processEvents()


def test_diagnostics_bundle_card_runs_in_background(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    from PyQt6.QtTest import QTest

    from krok_helper import diagnostics_bundle

    app, dialog, host = _open_global_settings_dialog(monkeypatch)
    messages: list[str] = []
    monkeypatch.setattr(
        settings_page, "show_fluent_info", lambda _parent, message: messages.append(str(message))
    )
    monkeypatch.setattr(
        settings_page, "show_fluent_error", lambda _parent, message: messages.append(str(message))
    )
    monkeypatch.setattr(
        settings_page.QDesktopServices, "openUrl", lambda _url: True
    )
    bundle_path = tmp_path / "bundle.zip"
    bundle_path.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        diagnostics_bundle,
        "create_diagnostics_bundle",
        lambda **_kwargs: SimpleNamespace(path=bundle_path),
    )

    card = next(
        item
        for item in dialog.findChildren(settings_page.PushSettingCard)
        if item.titleLabel.text() in {"诊断信息", "Diagnostic information", "診断情報"}
    )
    card.button.click()
    for _ in range(300):
        QTest.qWait(10)
        if messages:
            break

    assert messages
    assert "bundle.zip" in messages[0]
    assert card.isEnabled()
    dialog.close()
    host.close()
    app.processEvents()


def test_diagnostics_bundle_failure_shows_error_and_reenables_card(
    monkeypatch, tmp_path
) -> None:
    from PyQt6.QtTest import QTest

    from krok_helper import diagnostics_bundle

    app, dialog, host = _open_global_settings_dialog(monkeypatch)
    messages: list[str] = []
    monkeypatch.setattr(
        settings_page, "show_fluent_info", lambda _parent, message: messages.append(str(message))
    )
    monkeypatch.setattr(
        settings_page, "show_fluent_error", lambda _parent, message: messages.append(str(message))
    )
    monkeypatch.setattr(
        settings_page.QDesktopServices, "openUrl", lambda _url: True
    )

    def fail(**_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(diagnostics_bundle, "create_diagnostics_bundle", fail)
    card = next(
        item
        for item in dialog.findChildren(settings_page.PushSettingCard)
        if item.titleLabel.text() in {"诊断信息", "Diagnostic information", "診断情報"}
    )
    assert card.isEnabled()
    card.button.click()
    for _ in range(300):
        QTest.qWait(10)
        if messages:
            break

    assert messages
    assert "disk full" in messages[0]
    assert card.isEnabled()
    dialog.close()
    host.close()
    app.processEvents()


def test_reopened_dialog_card_follows_a_running_bundle(monkeypatch, tmp_path) -> None:
    import threading
    from types import SimpleNamespace

    from PyQt6.QtTest import QTest

    from krok_helper import diagnostics_bundle

    app = QApplication.instance() or QApplication([])
    opened: list[settings_page.QDialog] = []
    monkeypatch.setattr(settings_page, "ensure_updater_settings", lambda _settings: UpdaterSettings())

    def capture_dialog(dialog: settings_page.QDialog) -> int:
        opened.append(dialog)
        dialog.show()
        app.processEvents()
        return 0

    monkeypatch.setattr(settings_page.ModelessDialog, "exec", capture_dialog)
    messages: list[str] = []
    monkeypatch.setattr(settings_page, "show_fluent_info", lambda _parent, message: messages.append(str(message)))
    monkeypatch.setattr(settings_page, "show_fluent_error", lambda _parent, message: messages.append(str(message)))
    monkeypatch.setattr(settings_page.QDesktopServices, "openUrl", lambda _url: True)
    release = threading.Event()
    bundle_path = tmp_path / "bundle.zip"

    def slow_bundle(**_kwargs):
        release.wait(5)
        return SimpleNamespace(path=bundle_path)

    monkeypatch.setattr(diagnostics_bundle, "create_diagnostics_bundle", slow_bundle)

    def bundle_card(dialog):
        return next(
            item
            for item in dialog.findChildren(settings_page.PushSettingCard)
            if item.titleLabel.text() in {"诊断信息", "Diagnostic information", "診断情報"}
        )

    host = _SettingsHost()
    dialogs = settings_page.SettingsDialogs(host=host, parent=host)
    try:
        dialogs.open_global_settings()
        bundle_card(opened[-1]).button.click()
        assert not bundle_card(opened[-1]).isEnabled()
        opened[-1].close()
        app.processEvents()

        # 打包还在跑时重新打开全局设置：新按钮同样不可点，完成后恢复。
        dialogs.open_global_settings()
        card = bundle_card(opened[-1])
        assert not card.isEnabled()
        release.set()
        for _ in range(300):
            QTest.qWait(10)
            if messages:
                break
        assert messages and "bundle.zip" in messages[0]
        assert card.isEnabled()
    finally:
        release.set()
        from PyQt6 import sip
        for dialog in opened:
            if not sip.isdeleted(dialog):
                dialog.close()
        host.close()
        app.processEvents()


def test_diagnostics_bundle_reports_collection_problems(
    monkeypatch, tmp_path
) -> None:
    from types import SimpleNamespace

    from PyQt6.QtTest import QTest

    from krok_helper import diagnostics_bundle

    app, dialog, host = _open_global_settings_dialog(monkeypatch)
    messages: list[str] = []
    monkeypatch.setattr(
        settings_page, "show_fluent_info", lambda _parent, message: messages.append(str(message))
    )
    monkeypatch.setattr(
        settings_page.QDesktopServices, "openUrl", lambda _url: True
    )
    bundle_path = tmp_path / "bundle.zip"
    bundle_path.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        diagnostics_bundle,
        "create_diagnostics_bundle",
        lambda **_kwargs: SimpleNamespace(
            path=bundle_path, errors=["log: empty"], notes=["trace: missing"]
        ),
    )

    card = next(
        item
        for item in dialog.findChildren(settings_page.PushSettingCard)
        if item.titleLabel.text() in {"诊断信息", "Diagnostic information", "診断情報"}
    )
    card.button.click()
    for _ in range(300):
        QTest.qWait(10)
        if messages:
            break

    assert messages
    assert "collection-errors.txt" in messages[0]
    assert "1" in messages[0]
    dialog.close()
    host.close()
    app.processEvents()


def test_diagnostics_messages_skip_deleted_parent(qapp) -> None:
    from PyQt6 import sip

    host = _SettingsHost()
    dialogs = settings_page.SettingsDialogs(host=host, parent=host)
    assert dialogs._parent_alive()

    sip.delete(host)

    assert not dialogs._parent_alive()
    # 父窗口已销毁时不再尝试弹提示（以前会在 RuntimeError 里丢掉这次回调）。
    dialogs._on_diagnostics_bundle_failed("boom")


def test_closed_settings_release_controls_and_keep_other_window_in_sync(qapp, monkeypatch):
    from PyQt6 import sip
    from PyQt6.QtCore import QEvent
    from krok_helper import theme_workbench

    host = _SettingsHost()
    owner = settings_page.SettingsDialogs(host=host, parent=host)
    opened = []
    monkeypatch.setattr(settings_page, "ensure_updater_settings", lambda _: UpdaterSettings())
    monkeypatch.setattr(settings_page.ModelessDialog, "exec", lambda dialog: opened.append(dialog) or 0)
    monkeypatch.setattr(settings_page, "write_appearance_settings", lambda changes: None)
    monkeypatch.setattr(theme_workbench, "apply_appearance", lambda _: None)
    try:
        for _ in range(2):
            owner.open_global_settings()
            opened[-1].show()
        first, second = (d.findChild(settings_page._AccentCombo) for d in opened)
        first.setCurrentIndex(first.findData("mint"))
        assert second.currentData() == "mint"
        opened[0].close()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert sip.isdeleted(first)
        owner.retranslate_ui()
        second.setCurrentIndex(second.findData("amber"))
        assert host.settings.ui_accent == "amber"
        opened[1].close()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert not host.findChildren(settings_page._AccentCombo)
    finally:
        owner.flush_theme_save()
        host.deleteLater()


def test_manual_update_check_finishes_after_settings_close(qapp, monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtCore import QObject, pyqtSignal, QEvent
    from PyQt6.QtWidgets import QLabel, QPushButton
    from krok_helper import gui_qt

    class Checker(QObject):
        finished = pyqtSignal(object)

        def __init__(self, *_args, **_kwargs):
            super().__init__()

        def start(self):
            pass

    monkeypatch.setattr(gui_qt, "UpdateChecker", Checker)
    results = []
    host = SimpleNamespace(_update_checker=None, _handle_workbench_update_result=lambda result, **kw: results.append(kw))
    dialog = QWidget()
    gui_qt.KrokHelperQtApp._start_workbench_update_check(
        host, manual=True, updater_settings=UpdaterSettings(),
        status_label=QLabel(dialog), trigger_button=QPushButton(dialog),
    )
    dialog.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    host._update_checker.finished.emit(object())
    assert host._update_checker is None
    assert results[0]["status_label"] is None


def test_interface_font_menu_sizes_once_and_preserves_actions(qapp, monkeypatch):
    names = [f"Example font {i}" for i in range(160)]
    monkeypatch.setattr(settings_page, "QFontDatabase", SimpleNamespace(
        families=lambda: names, isSmoothlyScalable=lambda name: True,
        isPrivateFamily=lambda name: False,
    ))
    combo = settings_page._InterfaceFontCombo("Unavailable family", None)
    combo.retranslate()
    combo.show()
    menu = combo._createComboMenu()
    monkeypatch.setattr(combo, "_createComboMenu", lambda: menu)
    calls = []
    adjust = menu.view.adjustSize

    def count_layouts(*args, **kwargs):
        calls.append(menu.view.count())
        return adjust(*args, **kwargs)

    monkeypatch.setattr(menu.view, "adjustSize", count_layouts)
    try:
        combo._showComboMenu()
        assert menu.view.count() == combo.count() == len(names) + 2
        assert calls and all(count == combo.count() for count in calls)
        assert menu.view.width() >= combo.width()
        assert not menu.actions()[-1].isEnabled()
        assert not menu.view.item(combo.count() - 1).flags() & Qt.ItemFlag.ItemIsEnabled
        menu.actions()[100].trigger()
        assert combo.currentData() == names[99]
    finally:
        menu.close()
        combo.close()
        combo.deleteLater()


def test_nvenc_compatibility_directory_card_saves_and_can_be_cleared(monkeypatch, tmp_path):
    from types import SimpleNamespace

    project_folder = SimpleNamespace(
        root_dir=lambda: tmp_path,
        unify_output=lambda: False,
        set_root_dir=lambda _path: None,
        set_unify_output=lambda _enabled: None,
    )
    monkeypatch.setattr("krok_helper.project_folder.current_project_folder", lambda: project_folder)
    saved = []
    monkeypatch.setattr(UpdaterSettings, "save", lambda _self, current: saved.append(current.nvenc_ffmpeg_dir))
    app, dialog, host = _open_global_settings_dialog(monkeypatch)
    try:
        edit = dialog.findChild(settings_page.QLineEdit, "NvencFfmpegDirectory")
        assert edit is not None
        edit.setText(str(tmp_path))
        buttons = {button.text(): button for button in dialog.findChildren(settings_page.QPushButton)}
        buttons["保存设置"].click()
        app.processEvents()
        assert host.settings.nvenc_ffmpeg_dir == str(tmp_path)
        assert saved == [str(tmp_path)]

        card = dialog.findChild(settings_page.SettingCard, "NvencFfmpegCard")
        clear = next(button for button in card.findChildren(settings_page.QPushButton) if button.text() == "清除")
        clear.click()
        buttons["保存设置"].click()
        assert host.settings.nvenc_ffmpeg_dir == ""
        assert saved[-1] == ""
    finally:
        dialog.close()
        host.close()
        app.processEvents()
