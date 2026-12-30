import json
import os
from pathlib import Path
import subprocess
import sys
from string import Formatter
from types import SimpleNamespace
import xml.etree.ElementTree as ET

from pytest import MonkeyPatch
from PyQt6.QtCore import QEvent, Qt, QThread, QTimer, QTranslator
from PyQt6.QtGui import QFont, QFontDatabase
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QMenu, QToolTip

from krok_helper import localization
from krok_helper.settings import load_app_settings, save_app_settings
from scripts.build_workbench_translations import CATALOG_DIR, embedded_english_supplement, load_sources


def test_workbench_translations_match_sources():
    catalog = load_sources()
    for index, code in enumerate(("en_US", "ja_JP")):
        loaded = localization.load_catalog(code)
        assert loaded.keys() == catalog.keys()
        for context, entries in catalog.items():
            for source, targets in entries.items():
                translated = loaded[context][source]
                assert translated == targets[index], (context, source, code)
                assert _fields(translated) == _fields(source), (context, source, code)


def _fields(template):
    return {(key, spec, conversion) for _, key, spec, conversion in Formatter().parse(template)
            if key is not None}


def test_unreadable_catalogs_fall_back_to_chinese(qapp, tmp_path, monkeypatch, caplog):
    from krok_helper import ui_kit

    applied = []
    monkeypatch.setattr(localization, "sug_languages",
                        SimpleNamespace(current_code=None, apply_language=applied.append))
    monkeypatch.setattr(ui_kit, "workbench_ui_fonts", lambda: SimpleNamespace(refresh=lambda: None))
    for name in ("_catalog", "_choice", "_effective", "_supplement"):
        monkeypatch.setattr(localization, name, getattr(localization, name))
    monkeypatch.setattr(localization, "_CATALOG_DIR", tmp_path)
    try:
        for content in (None, "{"):
            if content is not None:
                (tmp_path / "shell.json").write_text(content, encoding="utf-8")
            caplog.clear()
            assert localization.apply_language("en_US") == "zh_CN"
            assert "无法加载语言包 en_US" in caplog.text
            assert localization.tr("Shell", "最小化") == "最小化"
    finally:
        if localization._supplement is not None:
            qapp.removeTranslator(localization._supplement)
    assert applied == ["zh_CN", "zh_CN"]


def test_embedded_english_messages_match_the_shipped_catalog():
    catalog = QTranslator()
    assert catalog.load(str(CATALOG_DIR / "embedded_sug.en_US.qm"))
    missing = {(context.findtext("name"), message.findtext("source"))
               for context in embedded_english_supplement().findall("context")
               for message in context.findall("message")}
    for context in ET.parse(CATALOG_DIR / "embedded_sug.en_US.ts").findall("context"):
        for message in context.findall("message"):
            source = message.findtext("source")
            target = message.findtext("translation")
            name = context.findtext("name")
            assert catalog.translate(name.encode(), source.encode()) == (target if (name, source) in missing else "")
            assert _fields(source) == _fields(target)


def test_processing_errors_localize_at_the_ui_boundary_without_changing_input(tmp_path, monkeypatch):
    import pytest
    from krok_helper.errors import ProcessingError
    from krok_helper.messages import SourceMessage, exception_message
    from krok_helper.pipeline import validate_output_name_template
    from krok_helper.subtitle_render.engine.export.render_job_policy import validate_output_target

    catalog = localization.load_catalog("en_US")
    monkeypatch.setattr(localization, "_catalog", catalog)
    with pytest.raises(ProcessingError) as template_error:
        validate_output_name_template("invalid{", "Track_字幕")
    text = localization.localized_processing_message(template_error.value)
    assert "Track_字幕" in text and "{video_name}" in text and "unmatched braces" in text
    output = tmp_path / "用户{song}.mp4"
    output.mkdir()
    with pytest.raises(ProcessingError) as output_error:
        validate_output_target(output)
    message = exception_message(output_error.value)
    assert isinstance(message, SourceMessage)
    assert localization.localized_processing_message(message) == f"A folder already uses this name. Choose another filename: {output}"
    overwrite = SourceMessage("导出文件不能覆盖素材本身（{source}），请换一个导出文件名，或者换个输出文件夹。", source=output)
    assert localization.localized_processing_message(overwrite) == (
        f"Export would overwrite source media ({output}). Choose another filename or folder."
    )
    external = OSError("原始日志 {name}")
    assert localization.localized_processing_message(external) == str(external)


def test_media_task_logs_translate_owned_messages_only(qtbot, monkeypatch):
    from PyQt6.QtTest import QSignalSpy
    from krok_helper.background import BackgroundTask
    from krok_helper.messages import SourceMessage

    monkeypatch.setattr(localization, "_catalog", localization.load_catalog("ja_JP"))
    def run(log):
        log(SourceMessage("{label} 预处理完成: {name}", label=SourceMessage("原唱"), name="原唱{title}.wav"))
        log("ffmpeg stderr: 原唱{title}.wav")

    task = BackgroundTask(run)
    received = QSignalSpy(task.log_message)
    with qtbot.waitSignal(task.finished):
        task.start()
    assert [row[0] for row in received] == [
        "ボーカルの前処理が完了：原唱{title}.wav", "ffmpeg stderr: 原唱{title}.wav",
    ]


def test_open_error_dialog_retranslates_nested_cause(qtbot, monkeypatch):
    from krok_helper.errors import ProcessingError
    from krok_helper.gui_qt import _shell_text
    from krok_helper.messages import SourceMessage
    from krok_helper.qfluent_compat import HostFluentMessageDialog

    monkeypatch.setattr(localization, "_catalog", None)
    filename = "工程{error}.mp4"
    cause = ProcessingError(SourceMessage("生成已取消。"))
    message = SourceMessage("无法读取媒体信息: {name}\n{detail}", name=filename, detail=cause)
    body = _shell_text("导入到打轴失败：\n{error}", error=ProcessingError(message))
    box = HostFluentMessageDialog(_shell_text("保存项目失败"), body)
    qtbot.addWidget(box)
    box.show()
    for code, phrase in (("en_US", "Generation canceled."), ("ja_JP", "生成をキャンセルしました。")):
        catalog = localization.load_catalog(code)
        monkeypatch.setattr(localization, "_catalog", catalog)
        QApplication.sendEvent(box, QEvent(QEvent.Type.LanguageChange))
        assert box.titleLabel.text() == localization.tr("Shell", "保存项目失败")
        assert phrase in box.contentLabel.text() and filename in box.contentLabel.text()


def test_large_diagnostic_list_preserves_order_and_formatting():
    from krok_helper.messages import SourceMessage

    items = [SourceMessage("第 {n} 行", n=n) for n in range(1500)]
    report = SourceMessage.join_parts("{left}\n{right}", items)
    templates = {"第 {n} 行": "Line {n}"}
    rendered = report.format_with(lambda s, **v: templates.get(s, s).format(**v))
    assert rendered.splitlines() == [f"Line {n}" for n in range(len(items))]


def test_language_preference_is_independent_of_lyrics_and_legacy_sug(tmp_path, monkeypatch):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path))
    (tmp_path / "settings.json").write_text(
        '{"lyrics_language":"translation","lyrics_timing":{"ui":{"language":"ja_JP"}}}',
        encoding="utf-8",
    )
    settings = load_app_settings()
    assert settings.ui_language == "zh_CN"
    settings.ui_language = "auto"
    save_app_settings(settings)
    assert load_app_settings().ui_language == "auto"
    assert load_app_settings().lyrics_language == "translation"


def test_font_preference_only_migrates_the_legacy_interface_font(tmp_path, monkeypatch):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path))
    path = tmp_path / "settings.json"
    ui = {"main_font": "Main", "ruby_font": "Ruby", "ipa_font": "IPA"}
    payload = {"lyrics_timing": {"ui": ui}}
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert load_app_settings().ui_font_family == ""
    ui["interface_font"] = " Imported Family "
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert load_app_settings().ui_font_family == "Imported Family"
    for explicit in ("", "auto", None, 123):
        path.write_text(json.dumps({**payload, "ui_font_family": explicit}), encoding="utf-8")
        assert load_app_settings().ui_font_family == ""


def test_n3_progress_keeps_fields_across_the_worker_thread(qapp, tmp_path, monkeypatch):
    from krok_helper.messages import SourceMessage
    from krok_helper.subtitle_render.frontend.render_text import progress_text
    from krok_helper.subtitle_render.frontend.workflow.background_tasks import _N3ImportWorker

    monkeypatch.setattr(localization, "_catalog", None)
    name = "保存 {stage}"
    received = []

    def load(_path, report):
        source = SourceMessage("字幕源「{name}」", name=name)
        report(40, SourceMessage("正在按 N3 数据重建{label}…", label=source))

    def receive(percent, message):
        received.append((QThread.currentThread(), progress_text(message, percent)))

    thread = QThread()
    worker = _N3ImportWorker(tmp_path / "example.n3proj", load)
    worker.moveToThread(thread)
    worker.progressChanged.connect(receive)
    thread.started.connect(worker.run)
    thread.finished.connect(worker.deleteLater)
    thread.start()
    assert thread.wait(5000)
    qapp.processEvents()
    (delivery_thread, message), = received
    assert delivery_thread == qapp.thread()
    assert message == f"正在按 N3 数据重建字幕源「{name}」… 40%"
    translated = {"正在按 N3 数据重建{label}…": "Rebuilding {label}…", "字幕源「{name}」": "track {name}"}
    monkeypatch.setattr(localization, "tr", lambda _context, source: translated.get(source, source))
    assert message.render() == f"Rebuilding track {name}… 40%"


def test_language_menu_and_embedded_editor_preserve_live_state(tmp_path):
    # Exercise a real application lifecycle in a fresh process. Other Qt tests
    # may leave deferred widget deletions or active translators in the worker.
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root), "KARAOKE_STUDIO_SETTINGS_DIR": str(tmp_path),
           "SUG_BACKUP_DIR": str(tmp_path / "backup"), "PYTHONIOENCODING": "utf-8"}
    if sys.platform == "win32":
        env["QT_QPA_PLATFORM"] = "windows"
    result = subprocess.run([sys.executable, __file__, str(tmp_path)], cwd=root, env=env,
                            capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


def _exercise_editor(tmp_path, monkeypatch):
    from krok_helper.global_settings import page as global_settings
    from krok_helper.gui_qt import KrokHelperQtApp
    from krok_helper.qt_ui_font import windows_ui_font
    from krok_helper.subtitle_render.frontend import main_window as render_window
    from krok_helper.subtitle_render.frontend.render_text import show_status
    from krok_helper.ui_kit import workbench_ui_fonts
    from krok_helper.workflow import WORKFLOW_LYRICS_TIMING
    from strange_uta_game.backend.domain import Character, Sentence
    from strange_uta_game.backend.domain.project import Project
    from strange_uta_game.backend.application.project_service import ProjectCallbacks, ProjectService
    from strange_uta_game.backend.application.ai_timing.wire_text import render_worker_message
    from strange_uta_game.frontend.editor.line_detail_dialog import LineDetailDialog
    from strange_uta_game.frontend.editor.timing.guide_bpm import GuideBpmControl

    from tests.qt_offscreen import isolate_macos_window_effects

    app = QApplication.instance() or QApplication([])
    isolate_macos_window_effects(app, monkeypatch)
    content_hinting = QFont().hintingPreference()
    families = [name for name in QFontDatabase.families()
                if QFontDatabase.isSmoothlyScalable(name) and not QFontDatabase.isPrivateFamily(name)]
    if len(families) < 2:  # Some headless Qt plugins expose only application fonts.
        from skia_text_fixture import make_font
        from strange_uta_game.frontend import font_cache

        for name in ("WorkbenchTestMain", "WorkbenchTestRuby"):
            path = make_font(tmp_path / f"{name}.ttf", family=name, ps_name=name)
            assert QFontDatabase.addApplicationFont(str(path)) >= 0
            families.append(name)
        font_cache.invalidate()
    main_family, ruby_family = families[:2]
    settings = load_app_settings()
    settings.lyrics_timing_migrated_v1 = True
    settings.ui_language = "ja_JP"
    settings.ui_font_family = main_family
    settings.lyrics_timing = {"ui": {"main_font": main_family, "ruby_font": ruby_family}}
    save_app_settings(settings)
    monkeypatch.setattr(KrokHelperQtApp, "_check_for_workbench_update_on_startup", lambda self: None)
    # This project is deliberately made dirty while startup timers are still
    # pending. Its newly created autosave is not a previous-session recovery.
    monkeypatch.setattr(KrokHelperQtApp, "_check_lyrics_timing_crash_recovery", lambda self: None)
    window = KrokHelperQtApp()
    sug = window.lyrics_timing_page
    render = window.subtitle_render_page
    project = Project()
    name = "song[未保存].sug"
    transport = sug.editorInterface.transport
    try:
        window.show()
        assert sug.exportInterface.btn_export_to_next.text() == "次のステップへ進む"
        sug._store.load_project(project, save_path=str(tmp_path / name))
        sug._store.mark_dirty()
        transport.set_speed_range(0.5, 1.5)
        transport.set_speed_value(75, emit_signal=False)
        transport.slider_volume.setValue(35)
        slider = transport.slider_speed
        sug.exportInterface.line_filename.setText("lyrics-日本語")
        step = window.workflow_stepper._items[3]

        def assert_interface_font(family):
            assert app.font().families()[0] == family
            assert QFont().hintingPreference() == content_hinting
            # A painter on the live lyrics canvas resolves unset font attributes
            # against the widget, including the hinting of its main/ruby glyphs.
            assert preview.font().hintingPreference() == content_hinting
            for widget in (None, step.title_label, sug.exportInterface.btn_export_to_next, render._file_menu_btn):
                font = QToolTip.font() if widget is None else widget.font()
                assert font.families()[0] == family, (font.families(), family)
                if sys.platform == "win32":
                    expected = windows_ui_font(font, device=widget).hintingPreference()
                    assert font.hintingPreference() == expected, (font.toString(), font.hintingPreference())
            time_font = transport.lbl_time.font()
            assert time_font.families() == workbench_ui_fonts().fixedFont.families()
            if sys.platform == "win32":
                expected = windows_ui_font(time_font, device=transport.lbl_time).hintingPreference()
                assert time_font.hintingPreference() == expected

        preview = sug.editorInterface.preview
        lyric_fonts = {name: QFont(getattr(preview, name)) for name in
                       ("_font_current", "_font_context", "_font_ruby")}
        assert lyric_fonts["_font_current"].families()[0] == main_family
        assert lyric_fonts["_font_ruby"].families()[0] == ruby_family
        assert all(font.hintingPreference() == content_hinting for font in lyric_fonts.values())
        assert_interface_font(main_family)
        assert transport.lbl_time.font().families()[0] == main_family

        def select_font(dialog):
            dialog.show()
            combo = dialog.findChild(global_settings.ComboBox, "WorkbenchFontCombo")
            assert combo.currentData() == main_family
            QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
            menu = combo.dropMenu
            menu.actions()[combo.findData(ruby_family)].trigger()
            menu.close()
            app.processEvents()
            assert combo.currentData() == ruby_family
            assert dialog.font().families()[0] == ruby_family
            dialog.close()
            return 0

        with monkeypatch.context() as patches:
            patches.setattr(global_settings.ModelessDialog, "exec", select_font)
            window._settings_dialogs.open_global_settings()
        app.processEvents()
        assert_interface_font(ruby_family)
        assert transport.lbl_time.font().families()[0] == ruby_family
        assert load_app_settings().ui_font_family == ruby_family
        assert sug.settingInterface.get_settings().get("ui.interface_font") == ruby_family
        assert all(getattr(preview, name) == font for name, font in lyric_fonts.items())
        render._export_name_edit.setText("保存-{title}")
        render._switch_tab("export")
        style = render._style
        dirty = render.project_state().dirty
        render._set_layout_issues([])
        progress = render._start_project_load_progress()
        render._on_project_load_progress(progress, 37, "正在读取工程文件…")
        # An active export owns its format label until completion. Preserve its
        # disk-space snapshot and format even when the draft selects another codec.
        monkeypatch.setattr(render_window, "_local_disk_free_gb", lambda _path: 17)
        format_message = render._export_format_values_text(
            codec="h264", width=1280, height=720, fps=30,
            output_directory=tmp_path, output_format="png_transparent",
        )
        render._export_start_button.setEnabled(False)
        show_status(render._export_format_label, format_message)
        assert not window.language_button.isVisibleTo(window)
        for code, expected_button, dirty_text in (
            ("en_US", "Go to Next Step", "Unsaved"),
            ("ja_JP", "次のステップへ進む", "未保存"),
            ("zh_CN", "进入下一步", "未保存"),
        ):
            def select_language(dialog, target_code=code):
                dialog.show()
                combo = dialog.findChild(global_settings.ComboBox, "WorkbenchLanguageCombo")
                QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
                menu = combo.dropMenu
                menu.actions()[combo.findData(target_code)].trigger()
                menu.close()
                app.processEvents()
                dialog.close()
                return 0

            with monkeypatch.context() as patches:
                patches.setattr(global_settings.ModelessDialog, "exec", select_language)
                window._settings_dialogs.open_global_settings()
            for _ in range(4):
                app.processEvents()
            assert load_app_settings().ui_language == code
            reset_label = localization.tr("Workflow", "重新开始前 6 步")
            assert window.workflow_reset_button.toolTip() == reset_label
            assert window.workflow_reset_button.accessibleName() == reset_label
            if app.platformName() == "windows":
                bar = window._title_bar
                close_label = {"en_US": "Close", "ja_JP": "閉じる", "zh_CN": "关闭窗口"}[code]
                assert bar.close_button.toolTip() == bar.close_button.accessibleName() == close_label
                assert bar.minimize.toolTip() == localization.tr("Shell", "最小化")
                assert bar.maximize.toolTip() == localization.tr("Shell", "最大化")
            assert_interface_font(ruby_family)
            assert all(getattr(preview, name) == font for name, font in lyric_fonts.items())
            errors = []
            empty_project = ProjectService(ProjectCallbacks(on_error=errors.append))
            assert not empty_project.save_project(str(tmp_path / "不会写入.sug"))
            expected_error, expected_progress = {
                "en_US": ("No current project to save", "Alignment progress 2/3"),
                "ja_JP": ("保存するプロジェクトがありません", "アラインメントの進捗 2/3"),
                "zh_CN": ("没有当前项目可保存", "对齐进度 2/3"),
            }[code]
            assert errors == [expected_error]
            assert render_worker_message({
                "message": "对齐进度 2/3",
                "i18n": {"source": "对齐进度 {done}/{total}", "values": {"done": 2, "total": 3}},
            }) == expected_progress
            bpm = GuideBpmControl(parent=sug)
            bpm.activate()
            expected = {
                "en_US": ("Detect again", "Load audio first, or enter the BPM manually", "Section:"),
                "ja_JP": ("再検出", "音声を読み込むか、BPM を手入力してください", "セクション："),
                "zh_CN": ("重新检测", "请先加载音频，或手动输入 BPM", "段落："),
            }[code]
            assert (bpm.detect.text(), bpm.status.text()) == expected[:2]
            assert app.translate("LineDetailDialog", "段落：") == expected[2]
            # SUG's fallback translator intentionally reuses a unique translation
            # across contexts; the workbench's own catalog remains context-scoped.
            assert app.translate("Unrelated", "段落：") == expected[2]
            bpm.deleteLater()
            assert render._file_menu_btn.text() == localization.tr("RenderWindow", "文件管理")
            assert render._save_project_action.text() == localization.tr("RenderWindow", "保存")
            assert render._nav_btns["preview"].text() == localization.tr("RenderWindow", "预览")
            assert render._recent_projects_menu.title() == localization.tr("RenderWindow", "最近打开的项目")
            assert render._export_name_edit.text() == "保存-{title}"
            expected_format = localization.tr("RenderWorkflow", "PNG 序列（透明字幕）")
            assert expected_format in render._export_format_label.text()
            assert "17" in render._export_format_label.text()
            stage = localization.tr("RenderWindow", "正在读取工程文件…")
            assert render._project_load_tooltip.contentLabel.accessibleName() == f"{stage} 37%"
            assert render._video_settings_panel._title_label.text() == localization.tr("RenderEditor", "拖入背景素材")
            assert render._layout_issues_button.toolTip() == localization.tr("RenderWindow", "当前字幕没有诊断信息")
            assert render._stack.currentWidget() is render._export_tab
            assert render._style is style and render.project_state().dirty == dirty
            assert sug.exportInterface.btn_export_to_next.text() == expected_button
            assert step.accessibleName() == localization.tr("Workflow", "歌词打轴")
            assert step._status_text == f"{name} · {dirty_text}"
            assert sug._store.project is project and sug.has_unsaved_changes()
            assert sug.exportInterface.line_filename.text() == "lyrics-日本語"
            assert transport.slider_speed is slider
            assert (slider.value(), slider.maximum(), transport.slider_volume.value()) == (75, 150, 35)
            assert localization.tr("Unrelated", "保存修改") == "保存修改"
        render._clear_project_load_progress(progress)
        render._export_start_button.setEnabled(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel, window)
        assert buttons.button(QDialogButtonBox.StandardButton.Cancel).text() == "取消"

        window._show_module(WORKFLOW_LYRICS_TIMING)
        window.set_ui_language("ja_JP")
        for _ in range(4):
            app.processEvents()
        sentence = Sentence(singer_id="solo", characters=[Character(char="歌", is_sentence_end=True)])
        detail = LineDetailDialog(sentence, project=project, parent=sug)
        observed = []

        def request_switch():
            window.set_ui_language("en_US")
            QTimer.singleShot(50, save_detail)

        def save_detail():
            observed.append((window.settings.ui_language, detail.table.item(0, 3).text()))
            detail.btn_save.click()
            detail.accept()

        QTimer.singleShot(0, request_switch)
        detail.exec()
        assert observed == [("ja_JP", "はい")]
        assert sentence.characters[0].is_sentence_end
        for _ in range(4):
            app.processEvents()
        assert load_app_settings().ui_language == "en_US"
        # A profile copied from another OS can name an unavailable family.
        window.set_ui_font_family("Unavailable Workbench Font 93245")
        app.processEvents()
        from strange_uta_game.frontend.font_utils import ui_font_families
        assert_interface_font(ui_font_families()[0])
        assert ui_font_families()[0] != "Unavailable Workbench Font 93245"
        window.set_ui_font_family("")
        assert all(getattr(preview, name) == font for name, font in lyric_fonts.items())
        stored = load_app_settings()
        assert stored.ui_font_family == ""
        assert stored.lyrics_timing["ui"]["main_font"] == main_family
        assert stored.lyrics_timing["ui"]["ruby_font"] == ruby_family
    finally:
        sug._store.close_project()
        window.close()
        window.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    with MonkeyPatch.context() as patches:
        # The embedded editor installs a GUI exception hook; preserve assertion
        # diagnostics for the parent test process.
        try:
            _exercise_editor(Path(sys.argv[1]), patches)
        except Exception:
            import traceback
            traceback.print_exc(file=sys.__stderr__)
            sys.exit(1)
