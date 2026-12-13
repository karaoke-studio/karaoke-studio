from __future__ import annotations

import json
import logging
import re
import sys
import zipfile
from string import Formatter
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from krok_helper.updater.progress_window import UpdateProgressWindow
from krok_helper.updater_app import build_updater
from krok_helper.updater_app import diagnostics
from krok_helper.updater_app import main as workbench_updater


def test_open_update_dialogs_keep_source_ids_notes_and_progress(qapp, monkeypatch):
    import pickle
    from PyQt6.QtCore import QEvent, QTranslator
    from PyQt6.QtWidgets import QTextBrowser
    from krok_helper import localization
    from krok_helper.updater.dialogs import UpdateSourceOrderDialog, WorkbenchUpdateDialog
    from krok_helper.updater.progress_text import UpdateStatus, error_detail, localized_update_text

    notes = "发现新版本"
    release = SimpleNamespace(version="6.7.8", published_at="2030-01-02", body=notes, html_url="", assets=[])
    prompt = WorkbenchUpdateDialog(release, local_version="1.2.3", source_order=["github", "cnb"])
    order = UpdateSourceOrderDialog(["github", "cnb"])
    progress = UpdateProgressWindow()
    try:
        prompt.source_picker.setCurrentIndex(1)
        prompt.remember_check.setChecked(True)
        order.order_list.setCurrentRow(1)
        order._move_selected(-1)
        status = UpdateStatus("正在下载增量包：{percent}%", percent=37)
        progress.set_status(pickle.loads(pickle.dumps(status)))
        for code in ("en_US", "ja_JP"):
            catalog = QTranslator()
            assert catalog.load(str(localization._CATALOG_DIR / f"workbench.{code}.qm"))
            monkeypatch.setattr(localization, "_catalog", catalog)
            for window in (prompt, order, progress):
                qapp.sendEvent(window, QEvent(QEvent.Type.LanguageChange))
            assert prompt.findChild(QTextBrowser).toPlainText() == notes
            assert prompt.remember_check.isChecked() and prompt.source_picker.currentData() == "cnb"
            assert order.order_list.currentRow() == 0
            assert order.order_list.item(0).data(Qt.ItemDataRole.UserRole) == "cnb"
            assert order.windowTitle() == localization.tr("Updater", "更新源优先级") != "更新源优先级"
            assert progress._status.text() == localization.tr("Updater", status.template).format(percent=37)
            assert progress._ring.value() == 37
            error = UpdateStatus("macOS 更新失败：\n{error}", error=notes)
            assert localized_update_text(error_detail(ValueError(error))) == localization.tr(
                "Updater", error.template
            ).format(error=notes) != str(error)
            from krok_helper.updater.macos_feed import parse_feed

            with pytest.raises(ValueError) as caught:
                parse_feed(b"", tag="mismatch", version="5.0.0")
            detail = error_detail(caught.value)
            nested = UpdateStatus("无法获取 macOS 更新签名，请稍后重试。\n{details}", details=detail)
            translated = localized_update_text(pickle.loads(pickle.dumps(nested)))
            assert detail not in translated and localized_update_text(detail) in translated
        progress.set_status(notes)
        qapp.sendEvent(progress, QEvent(QEvent.Type.LanguageChange))
        assert progress._status.text() == notes
        prompt._choose_update()
        assert prompt.source_order == ["cnb", "github"]
    finally:
        for window in (prompt, order, progress):
            window.close()


@pytest.fixture(autouse=True)
def _updater_windows_close_without_modal_prompt(qapp):
    """让游离的更新器窗口能被无模态回收。

    SUG 的 ``_UpdaterWindow`` 构造即 ``_running=True``，``closeEvent`` 在运行中
    会弹模态确认框；offscreen 下无人应答，根 conftest 的
    ``_reap_stray_toplevel_widgets`` 在 teardown 调 ``close()`` 时就永久阻塞。
    本文件级 fixture 比根 conftest 的回收后实例化、先 teardown，在此把
    ``_running`` 归零，使回收关闭不再弹窗。
    """

    yield
    if "updater_app.gui" not in sys.modules:
        return
    from updater_app.gui import _UpdaterWindow

    for widget in QApplication.topLevelWidgets():
        if isinstance(widget, _UpdaterWindow) and getattr(widget, "_running", False):
            widget._running = False


def test_updater_is_built_as_windowed_gui() -> None:
    args = build_updater.pyinstaller_args()

    assert "--windowed" in args
    assert "--console" not in args
    assert "--hidden-import=updater_app.gui" in args
    assert "--hidden-import=PyQt6.QtWidgets" in args
    assert "--hidden-import=qfluentwidgets" in args
    assert "--hidden-import=strange_uta_game.app_dirs" in args
    search_paths = [args[i + 1] for i, arg in enumerate(args) if arg == "--paths"]
    assert str(build_updater.SUG_ROOT / "src") in search_paths
    assert "--exclude-module=PyQt6" not in args
    assert "--exclude-module=qfluentwidgets" not in args
    assert f"{build_updater.PROJECT_ROOT / 'i18n' / 'updater.*.qm'}:krok_helper/updater_app/i18n" in args


def test_standalone_catalogs_preserve_message_fields_and_log_formats():
    from PyQt6.QtCore import QTranslator
    from scripts.build_workbench_translations import UPDATER_CATALOG_DIR, load_sources

    def fields(value):
        return sorted((name, spec, conversion) for _, name, spec, conversion in Formatter().parse(value) if name)

    catalog = load_sources(UPDATER_CATALOG_DIR)
    assert set(catalog) == {"UpdaterGUI", "UpdaterLog"}
    for index, locale in enumerate(("en_US", "ja_JP")):
        translator = QTranslator()
        assert translator.load(str(UPDATER_CATALOG_DIR / f"updater.{locale}.qm"))
        for context, entries in catalog.items():
            for source, targets in entries.items():
                translated = translator.translate(context.encode(), source.encode())
                assert translated == targets[index], (locale, context, source)
                assert fields(translated) == fields(source)
                percent_field = r"%[-+ #0]*\d*(?:\.\d+)?[dsf%]"
                assert re.findall(percent_field, translated) == re.findall(percent_field, source)


@pytest.mark.parametrize(("locale", "cancel", "checking"), [
    ("en_US", "Cancel", "Verifying…"),
    ("ja_JP", "キャンセル", "検証しています…"),
])
def test_standalone_updater_uses_its_own_catalog_for_controls_and_logs(qapp, tmp_path, locale, cancel, checking):
    from PyQt6.QtCore import QTranslator

    workbench_updater._enable_gui()
    from updater_app import gui

    # A freshly copied updater may run before the old application has any catalogs.
    original_font = qapp.font()
    translator = gui._load_translator(qapp, str(tmp_path), locale)
    window = gui._UpdaterWindow("v5.0")
    try:
        window.show()
        assert window._btn.text() == cancel
        assert window._btn.sizeHint().width() <= window._btn.width()
        bridge = gui._SignalBridge(window)
        bridge.log_signal.connect(window.append_log)
        handler = gui._SignalLogHandler(bridge)
        record = logging.LogRecord("updater", logging.INFO, "", 0, "校验 SHA-256 中...", (), None)
        handler.emit(record)
        assert record.getMessage() == "校验 SHA-256 中..."
        assert window._status.text() == checking
        assert window._log.toPlainText() != record.getMessage()
        # A translated log line may carry a separate, structured failure reason.
        from krok_helper.messages import SourceMessage
        failure = SourceMessage("更新包中找不到 {app_exe}", app_exe="校验.exe")
        record = logging.LogRecord("updater", logging.ERROR, "", 0, "Linux 完整包安装失败：%s", (failure,), None)
        handler.emit(record)
        visible = window._log.toPlainText().splitlines()[-1]
        assert "校验.exe" in visible
        assert "安装失败" not in visible and "找不到" not in visible
        assert record.getMessage() == "Linux 完整包安装失败：更新包中找不到 校验.exe"
        from krok_helper.updater_v2 import net, runner

        retry = "[v2] 并发下载重试第 %d/%d 次（%d 个差分包）"
        handler.emit(logging.LogRecord("updater", logging.INFO, "", 0, retry, (1, 3, 2), None))
        visible = window._log.toPlainText().splitlines()[-1]
        assert "1/3" in visible and "并发下载" not in visible
        error = runner._download_abort(
            SourceMessage("差分包下载失败：{asset}", asset="校验.zip"),
            net.DownloadResult(False, detail=SourceMessage("{source}: 哈希不匹配", source="github")),
        )
        handler.emit(logging.LogRecord("updater", logging.ERROR, "", 0, "[v2] %s", error.args, None))
        visible = window._log.toPlainText().splitlines()[-1]
        assert "校验.zip" in visible and "github" in visible
        assert "下载失败" not in visible and "哈希不匹配" not in visible
        diagnostic = "User filename: 校验 SHA-256 中... / 46%"
        handler.emit(logging.LogRecord("updater", logging.INFO, "", 0, diagnostic, (), None))
        assert diagnostic in window._log.toPlainText()
        assert window._ring.value() == 46
    finally:
        window._running = False
        window.close()
        for child in translator.findChildren(QTranslator):
            qapp.removeTranslator(child)
        qapp.removeTranslator(translator)
        qapp.setFont(original_font)


@pytest.mark.parametrize(("locale", "applying", "checking"), [
    ("zh_CN", "正在应用补丁…", "正在校验文件（1854/3708）"),
    ("en_US", "Applying patches…", "Verifying files (1854/3708)"),
    ("ja_JP", "パッチを適用しています…", "ファイルを検証しています（1854/3708）"),
])
def test_v2_progress_updates_ring_and_status(qapp, tmp_path, locale, applying, checking):
    from PyQt6.QtCore import QTranslator
    from krok_helper.updater_v2 import patch, runner

    workbench_updater._enable_gui()
    from updater_app import gui

    original_font = qapp.font()
    translator = gui._load_translator(qapp, str(tmp_path), locale)
    window = gui._UpdaterWindow("v5.0")
    try:
        window.show()
        bridge = gui._SignalBridge(window)
        bridge.log_signal.connect(window.append_log)
        handler = gui._SignalLogHandler(bridge)

        def emit(template, *args):
            handler.emit(logging.LogRecord("updater", logging.INFO, "", 0, template, args, None))

        emit(runner.DOWNLOAD_PROGRESS, 100, 4.2, 4.2)
        assert window._status.text() == gui._tr("正在下载…")
        emit(runner.APPLY_PROGRESS, 100)
        assert window._status.text() == applying
        emit(patch.VERIFY_PROGRESS, 0, 0, 3708)
        assert window._ring.value() == 0 and "0/3708" in window._status.text()
        emit(patch.VERIFY_PROGRESS, 50, 1854, 3708)
        assert window._status.text() == checking and window._ring.value() == 50
        assert "1854/3708" in window._log.toPlainText()
        assert window._status.fontMetrics().horizontalAdvance(checking) <= window._status.width()
        emit(patch.VERIFY_PROGRESS, 100, 3708, 3708)
        assert window._ring.value() == 100
        emit(runner.INSTALL_STARTED, 26, 0)
        assert window._status.text() == gui._tr("正在写入文件…")
    finally:
        window._running = False
        window.close()
        for child in translator.findChildren(QTranslator):
            qapp.removeTranslator(child)
        qapp.removeTranslator(translator)
        qapp.setFont(original_font)


@pytest.mark.parametrize("locale,accept", [("zh_CN", True), ("en_US", False), ("ja_JP", True)])
def test_incremental_lock_prompt_runs_on_gui_thread(qapp, tmp_path, monkeypatch, locale, accept):
    from concurrent.futures import ThreadPoolExecutor
    from PyQt6.QtCore import QThread, QTimer, QTranslator
    from PyQt6.QtTest import QTest
    from krok_helper.updater_app.lock_dialog import LockRecoveryDialog
    from krok_helper.updater_app.language import ui_text

    workbench_updater._enable_gui()
    from updater_app import gui

    original_font = qapp.font()
    translator = gui._load_translator(qapp, str(tmp_path), locale)
    window = gui._UpdaterWindow("v5.0")
    handler = gui._SignalLogHandler(gui._SignalBridge(window))
    shown = []
    original_exec = LockRecoveryDialog.exec

    def respond(dialog):
        shown.append((QThread.currentThread(), dialog.yesButton.text(), dialog.contentLabel.text()))
        QTimer.singleShot(0, (dialog.yesButton if accept else dialog.cancelButton).click)
        return original_exec(dialog)

    monkeypatch.setattr(LockRecoveryDialog, "exec", respond)
    try:
        window.show()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(handler.target_prompt.ask, "Lin-K Lyrics.exe", [(4528, "Editor")])
            for _ in range(500):
                if future.done():
                    break
                QTest.qWait(10)
            handler.target_prompt._closing.set()
            assert future.result(timeout=2) is accept
        thread, button, content = shown[0]
        assert thread == qapp.thread()
        assert button == ui_text("重试")
        assert "Lin-K Lyrics.exe" in content and "4528" in content
        assert ("已下载的差分包" in content) == (locale == "zh_CN")
    finally:
        window._running = False
        window.close()
        for child in translator.findChildren(QTranslator):
            qapp.removeTranslator(child)
        qapp.removeTranslator(translator)
        qapp.setFont(original_font)


def test_workbench_registers_sug_gui_import_alias() -> None:
    previous = sys.modules.pop("gui", None)
    try:
        workbench_updater._enable_gui()
        from updater_app import gui as updater_gui

        assert sys.modules["gui"] is updater_gui
    finally:
        sys.modules.pop("gui", None)
        if previous is not None:
            sys.modules["gui"] = previous


@pytest.mark.parametrize("families", [None, ["Arial", "Yu Gothic UI"]])
def test_standalone_updater_ui_font(qapp, tmp_path, monkeypatch, families):
    from PyQt6.QtCore import QTranslator
    from qfluentwidgets import fontFamilies, setFontFamilies
    from krok_helper.qt_ui_font import windows_ui_font
    from krok_helper.updater import UI_FONT_FAMILIES_ENV

    workbench_updater._enable_gui()
    from updater_app import gui

    original_font = qapp.font()
    original_fluent = fontFamilies()
    if families:
        monkeypatch.setenv(UI_FONT_FAMILIES_ENV, json.dumps(families))
    else:
        monkeypatch.delenv(UI_FONT_FAMILIES_ENV, raising=False)
    translator = gui._load_translator(qapp, str(tmp_path), "ja_JP")
    try:
        window = gui._UpdaterWindow("v5.0")
        window.show()
        assert qapp.font().families() == (families or original_font.families())
        assert fontFamilies() == (families or original_fluent)
        assert window._btn.sizeHint().width() <= window._btn.width()
        for widget in (window._btn, window._status, window._title, window._log, window._ring):
            if families:
                assert widget.font().families()[0] == families[0]
            if sys.platform == "win32":
                font = widget.font()
                expected = windows_ui_font(font, device=widget).hintingPreference()
                assert font.hintingPreference() == expected
    finally:
        for child in translator.findChildren(QTranslator):
            qapp.removeTranslator(child)
        qapp.removeTranslator(translator)
        qapp.setFont(original_font)
        setFontFamilies(original_fluent)


def test_workbench_rebrands_sug_updater_log_messages() -> None:
    record = logging.LogRecord(
        "sug.updater",
        logging.INFO,
        __file__,
        1,
        "StrangeUtaGame Updater 启动",
        (),
        None,
    )

    assert workbench_updater._WorkbenchProductFilter().filter(record)
    assert record.getMessage() == "Lin-K Lyrics Updater 启动"


def test_workbench_logger_archives_previous_attempt(tmp_path) -> None:
    log_path = tmp_path / "updater.log"
    log_path.write_text("previous attempt\n", encoding="utf-8")

    logger = workbench_updater._setup_workbench_logger(log_path)
    try:
        logger.info("current attempt")
        workbench_updater._flush_logger(logger)

        assert "current attempt" in log_path.read_text(encoding="utf-8")
        assert "previous attempt" not in log_path.read_text(encoding="utf-8")
        history = list((tmp_path / "log-history").glob("updater-*.log"))
        assert len(history) == 1
        assert history[0].read_text(encoding="utf-8") == "previous attempt\n"
    finally:
        workbench_updater._close_logger_handlers(logger)


def test_unhandled_exception_is_written_to_updater_log(tmp_path, monkeypatch) -> None:
    log_path = tmp_path / "updater.log"
    logger = workbench_updater._setup_workbench_logger(log_path)
    finished: list[tuple[int, BaseException | None]] = []
    monkeypatch.setattr(diagnostics, "begin_session", lambda args: None)
    monkeypatch.setattr(
        diagnostics,
        "finish_session",
        lambda code, exc=None: finished.append((code, exc)),
    )

    def fail(_args, **_kwargs):
        raise zipfile.BadZipFile("Bad magic number for central directory")

    try:
        result = workbench_updater._run_with_diagnostics(object(), fail)
        text = log_path.read_text(encoding="utf-8")

        assert result == 99
        assert "ERROR 更新器发生未处理异常" in text
        assert "Traceback (most recent call last)" in text
        assert "zipfile.BadZipFile: Bad magic number for central directory" in text
        assert finished and finished[0][0] == 99
        assert isinstance(finished[0][1], zipfile.BadZipFile)
    finally:
        workbench_updater._close_logger_handlers(logger)


def test_workbench_update_progress_window_is_not_always_on_top(qapp) -> None:
    parent = UpdateProgressWindow()
    window = UpdateProgressWindow(parent)

    assert window.windowFlags() & Qt.WindowType.FramelessWindowHint
    assert window.windowFlags() & Qt.WindowType.Window
    assert not window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert window.parentWidget() is parent


def test_reused_sug_updater_window_is_not_always_on_top(qapp) -> None:
    workbench_updater._enable_gui()
    from updater_app.gui import _UpdaterWindow

    window = _UpdaterWindow("Karaoke Studio Updater")

    assert window.windowFlags() & Qt.WindowType.FramelessWindowHint
    assert not window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert getattr(type(window), "_workbench_foreground_patch", False)


def test_failed_window_exposes_diagnostic_folder_and_copy_actions(
    qapp, tmp_path
) -> None:
    workbench_updater._enable_gui()
    from updater_app.gui import _UpdaterWindow

    args = SimpleNamespace(
        pid=1,
        target_version="4.2.6.9",
        target_tag="v4.2.6.9",
        app_dir=tmp_path / "app",
        app_exe="Lin-K Lyrics.exe",
        internal_name="_internal",
    )
    diagnostics.begin_session(args, root=tmp_path / "diagnostics")
    bundle = diagnostics.persist_failure("test_failure")
    assert bundle is not None
    window = _UpdaterWindow("Lin-K Lyrics Updater")

    workbench_updater._show_diagnostic_actions(window)

    assert window._workbench_open_diagnostics.text() == "打开诊断目录"
    assert window._workbench_copy_diagnostics.text() == "复制诊断路径"
    window._workbench_copy_diagnostics.click()
    assert qapp.clipboard().text() == str(bundle)


@pytest.mark.parametrize("dark", [False, True])
@pytest.mark.parametrize("theme_unavailable", [False, True])
def test_progress_text_remains_readable_with_or_without_host_theme(
    qapp, monkeypatch, dark, theme_unavailable
):
    from PyQt6.QtCore import QPoint
    from PyQt6.QtGui import QPalette
    from krok_helper import theme_workbench
    from krok_helper.updater import progress_window

    if theme_unavailable:
        monkeypatch.setitem(sys.modules, "krok_helper.theme_workbench", None)
        monkeypatch.setattr(progress_window, "isDarkTheme", lambda: dark)
    else:
        monkeypatch.setattr(theme_workbench, "palette", lambda: theme_workbench.WorkbenchPalette(dark))

    window = UpdateProgressWindow()
    window.set_status("正在下载更新包：48%")
    window.show()
    qapp.processEvents()

    def luminance(color):
        channels = [color.redF(), color.greenF(), color.blueF()]
        channels = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return sum(c * weight for c, weight in zip(channels, (0.2126, 0.7152, 0.0722)))

    def contrast(color):
        first, second = sorted((luminance(color), luminance(window._bg_color)))
        return (second + 0.05) / (first + 0.05)

    for label in (window._title_label, window._status):
        assert contrast(label.palette().color(QPalette.ColorRole.WindowText)) >= 4.5
    assert contrast(window._btn_cancel.palette().color(QPalette.ColorRole.ButtonText)) >= 4.5
    assert window._bg_color.alpha() == 255

    # Inspect painted percentage glyphs, inside the ring away from its accent arc.
    image = window.grab().toImage()
    scale = image.devicePixelRatio()
    center = window._ring.mapTo(window, QPoint(24, 24))
    pixels = [image.pixelColor(int(x * scale), int(y * scale))
              for x in range(center.x() - 10, center.x() + 10)
              for y in range(center.y() - 4, center.y() + 4)]
    assert max(contrast(color) for color in pixels) >= 4.5
    window.close()


@pytest.mark.parametrize("dark", [False, True])
def test_update_progress_ring_survives_workbench_stylesheet_refresh(qapp, monkeypatch, dark):
    from krok_helper import theme_workbench

    original_style = qapp.styleSheet()
    monkeypatch.setattr(theme_workbench, "palette", lambda: theme_workbench.WorkbenchPalette(dark))
    window = UpdateProgressWindow()
    window.set_status("正在下载更新包：18%")
    window.show()
    qapp.processEvents()
    try:
        # The real workbench reapplies its application QSS after showing the
        # dialog. A global QProgressBar height must not flatten this custom ring.
        for _ in range(2):
            qapp.setStyleSheet(theme_workbench.build_app_qss())
            qapp.processEvents()
            assert window._ring.width() == window._ring.height() == 48
            assert window._ring.value() == 18
    finally:
        window.close()
        qapp.setStyleSheet(original_style)


@pytest.mark.parametrize(
    "action,remember",
    [("update", False), ("update", True), ("later", True), ("skip", True), ("close", True)],
)
@pytest.mark.parametrize("manual_only", [False, True], ids=["installer", "macos-browser"])
def test_update_prompt_applies_source_only_on_confirmation(qapp, monkeypatch, action, remember, manual_only):
    """覆盖真实弹窗到启动计划的交接，以及设置页未保存的检查草稿。"""
    from PyQt6.QtWidgets import QWidget
    from krok_helper.gui_qt import KrokHelperQtApp
    from krok_helper.updater import dialogs, macos_metadata, settings as settings_module
    from krok_helper.updater.settings import UpdaterSettings
    from krok_helper.updater.worker import CheckResult

    monkeypatch.setattr(sys, "platform", "darwin" if manual_only else "win32")
    monkeypatch.setattr(macos_metadata, "is_auto_update_available", lambda: False)
    opened = []
    monkeypatch.setattr(dialogs.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)
    monkeypatch.setattr(settings_module, "save_app_settings", lambda data: None)
    preferred = ["cnb", "github"]
    draft = UpdaterSettings(source_order=["github", "cnb"], proxy_mode="off",
                            last_check_at=42, last_seen_version="8.0")
    candidates = [("github", "direct-a"), ("github", "direct-b"), ("cnb", "mirror")]
    result = CheckResult(ok=True, has_update=True, release=SimpleNamespace(
        version="8.0", tag="v8.0", published_at="", body="", html_url="", assets=[],
    ), primary_url="direct-a", primary_source="github", primary_sha256="digest", download_candidates=candidates)
    host = QWidget()
    host.settings = SimpleNamespace(updater=UpdaterSettings().to_payload())
    launched = []
    saved_orders = []
    host._settings_dialogs = SimpleNamespace(source_order_saved=SimpleNamespace(emit=saved_orders.append))
    host._launch_workbench_updater = lambda result, settings: launched.append((result, settings))
    host._show_workbench_update_dialog = lambda result, settings: KrokHelperQtApp._show_workbench_update_dialog(
        host, result, settings
    )

    def respond(dialog):
        assert dialog.source_picker.currentIndex() == 0
        assert dialog.source_order == draft.source_order
        assert not dialog.remember_check.isChecked()
        dialog.source_picker.setCurrentIndex(dialog.source_order.index("cnb"))
        dialog.remember_check.setChecked(remember)
        if action == "close":
            dialog.reject()
        else:
            getattr(dialog, "_choose_" + action)()

    monkeypatch.setattr(dialogs.WorkbenchUpdateDialog, "exec", respond)
    KrokHelperQtApp._handle_workbench_update_result(host, result, manual=True, checker_settings=draft)
    saved = UpdaterSettings.load(host.settings)
    assert saved.source_order == (preferred if action == "update" and remember else UpdaterSettings().source_order)
    assert saved_orders == ([preferred] if action == "update" and remember else [])
    assert saved.skipped_version == ("8.0" if action == "skip" else "")
    assert saved.last_check_at == 42 and saved.last_seen_version == "8.0"
    assert saved.proxy_mode == "system"
    assert opened == (["mirror"] if action == "update" and manual_only else [])
    if action == "update" and not manual_only:
        [(launch_result, launch_settings)] = launched
        assert launch_result.download_candidates == [candidates[-1], *candidates[:-1]]
        assert (launch_result.primary_source, launch_result.primary_url) == candidates[-1]
        assert launch_result.primary_sha256 == result.primary_sha256
        assert launch_settings.source_order == preferred
        assert launch_settings.proxy_mode == "off"
        assert result.download_candidates == candidates
    else:
        assert not launched
    host.close()


@pytest.mark.parametrize("platform", ["win32", "darwin"])
@pytest.mark.parametrize("dark", [False, True])
def test_update_prompt_colors_follow_theme_while_open(qapp, monkeypatch, platform, dark):
    from PyQt6.QtCore import QObject, pyqtSignal
    from PyQt6.QtGui import QColor, QPalette
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QLabel, QTextBrowser, QWidget
    from krok_helper import theme_workbench
    from krok_helper.updater import dialogs, macos_metadata

    class PreviewTheme(QObject):
        changed = pyqtSignal()
        is_dark = dark

    preview_theme = PreviewTheme()
    monkeypatch.setattr(theme_workbench, "theme", preview_theme)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(macos_metadata, "is_auto_update_available", lambda: True)
    release = SimpleNamespace(
        version="4.4.6.2", published_at="2026-11-15", assets=[],
        html_url="https://github.com/karaoke-studio/karaoke-studio/releases/tag/v4.4.6.2",
        body='## 更新标题\n\n<span style="color:#d64545"><b>反馈群</b></span>\n\n'
             '正文 [贡献者](https://github.com/Myosotis11037)\n\n' + "更新条目\n\n" * 80,
    )
    host = QWidget()
    dialog = dialogs.WorkbenchUpdateDialog(
        release, local_version="4.4.6", parent=host,
    )
    dialog.resize(800, 620)
    dialog.show()

    def contrast(first, second):
        def luminance(color):
            channels = (color.redF(), color.greenF(), color.blueF())
            linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
            return sum(c * w for c, w in zip(linear, (0.2126, 0.7152, 0.0722)))

        low, high = sorted((luminance(first), luminance(second)))
        return (high + 0.05) / (low + 0.05)

    def assert_readable():
        qapp.processEvents()
        p = theme_workbench.palette()
        background = dialog.grab().toImage().pixelColor(8, 8)
        assert background == QColor(p.shell_bg)
        recommendation = dialog.findChild(QLabel, "UpdateSourceRecommendation")
        assert recommendation.font().bold()
        color = recommendation.palette().color(QPalette.ColorRole.WindowText)
        assert color == QColor(p.accent_primary if p.is_dark else p.accent_pressed)
        assert contrast(color, background) >= 4.5
        for label in dialog.findChildren(QLabel):
            if label.text().startswith(("发现新版本", "v4.", "当前版本", "更新内容")):
                assert contrast(label.palette().color(QPalette.ColorRole.WindowText), background) >= 4.5
        view = dialog.findChild(QTextBrowser)
        image = view.viewport().grab().toImage()
        body_background = image.pixelColor(image.width() - 3, image.height() - 3)
        assert body_background == QColor(p.panel_bg)
        assert contrast(view.palette().color(QPalette.ColorRole.Text), body_background) >= 4.5
        assert "#d64545" in view.toHtml()
        assert 'href="https://github.com/Myosotis11037"' in view.toHtml()

    try:
        host.setStyleSheet(theme_workbench.build_app_qss())
        assert_readable()
        view = dialog.findChild(QTextBrowser)
        view.verticalScrollBar().setValue(90)
        cursor = view.document().find("正文")
        view.setTextCursor(cursor)
        scroll_position = view.verticalScrollBar().value()
        for next_dark in (not dark, dark):
            preview_theme.is_dark = next_dark
            host.setStyleSheet(theme_workbench.build_app_qss())
            preview_theme.changed.emit()
            QTest.qWait(theme_workbench.THEME_REFRESH_DELAY_MS + 100)
            assert_readable()
            assert view.textCursor().selectedText() == "正文"
            assert view.verticalScrollBar().value() == scroll_position
    finally:
        dialog.close()
        dialog.deleteLater()
        host.close()
        host.deleteLater()
