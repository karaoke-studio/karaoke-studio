from __future__ import annotations

from types import SimpleNamespace

import pytest

import krok_helper  # noqa: F401 - installs bundled SUG src path
from krok_helper.gui_qt import KrokHelperQtApp, WORKFLOW_LYRICS_TIMING
from krok_helper.lyrics_search.page import LyricsSearchPage, TimingLyrics
from krok_helper.lyrics import (
    LYRICS_LANGUAGE_TRANSLATION,
    LYRICS_PREVIEW_LINE,
    LyricsSearchCandidate,
)


class _FakeTimingPage:
    def __init__(self) -> None:
        self.imported_text = ""

    def import_lyrics_from_text(self, content: str) -> bool:
        self.imported_text = content
        return True


class _FakeFileLoader:
    def __init__(self, accepted: bool) -> None:
        self.accepted = accepted
        self.loaded_text = ""

    def load_lyrics_from_text(self, content: str) -> bool:
        self.loaded_text = content
        return self.accepted


def test_import_current_lyrics_to_timing_uses_filtered_preview() -> None:
    candidate = LyricsSearchCandidate(
        provider_id="qm",
        provider_name="QQ音乐",
        track_id="1",
        title="Song",
        artist="Artist",
        album="Album",
        duration_seconds=None,
        line_lyrics="[00:01.00]original",
        translation_lyrics="[00:01.00]translated",
        lyrics_loaded=True,
    )
    timing_page = _FakeTimingPage()
    shown_modules: list[str] = []
    # "有没有可导入的歌词"由检索页判断，"交给打轴"才是外壳的事 —— 两边各搭一个替身。
    lyrics_page = SimpleNamespace(
        lyrics_selected_candidate=candidate,
        lyrics_strip_intro_checkbox=SimpleNamespace(isChecked=lambda: True),
        _current_lyrics_preview_mode=lambda: LYRICS_PREVIEW_LINE,
        _current_lyrics_language=lambda: LYRICS_LANGUAGE_TRANSLATION,
        _refresh_lyrics_import_button=lambda _preview: None,
    )
    lyrics_page._build_current_lyrics_preview = (
        lambda selected: LyricsSearchPage._build_current_lyrics_preview(lyrics_page, selected)
    )
    lyrics_page.current_lyrics_for_timing = (
        lambda: LyricsSearchPage.current_lyrics_for_timing(lyrics_page)
    )
    lyrics_page.tracks_for_timing = lambda: LyricsSearchPage.tracks_for_timing(lyrics_page)
    app = SimpleNamespace(
        lyrics_page=lyrics_page,
        lyrics_timing_page=timing_page,
        _show_module=shown_modules.append,
    )

    pair = lyrics_page.tracks_for_timing()
    assert pair == TimingLyrics("[00:01.00]original", "[00:01.00]translated", True)
    KrokHelperQtApp._import_current_lyrics_to_timing(app, pair.preview_only())
    assert timing_page.imported_text == "[00:01.00]translated"
    assert shown_modules == [WORKFLOW_LYRICS_TIMING]


@pytest.mark.parametrize("accepted", [True, False])
def test_sug_public_import_api_routes_text_to_editor_loader(accepted: bool) -> None:
    pytest.importorskip("numpy")
    from strange_uta_game.frontend.main_window import MainWindow as LyricsTimingMainWindow

    loader = _FakeFileLoader(accepted)
    editor = SimpleNamespace(_file_loader=loader)
    switched_to: list[object] = []
    window = SimpleNamespace(
        editorInterface=editor,
        switchTo=switched_to.append,
    )

    imported = LyricsTimingMainWindow.import_lyrics_from_text(window, "hello\nworld")

    assert imported is accepted
    assert loader.loaded_text == "hello\nworld"
    assert switched_to == [editor]


class _FakeSignal:
    def __init__(self) -> None:
        self.callbacks: list[object] = []

    def connect(self, callback) -> None:
        self.callbacks.append(callback)

    def disconnect(self, callback) -> None:
        self.callbacks.remove(callback)

    def emit(self, *args) -> None:
        for callback in list(self.callbacks):
            callback(*args)


def _make_import_app(timing_page, lyrics_text: str = "[00:01.00]new lyrics"):
    shown_modules: list[str] = []
    app = SimpleNamespace(
        lyrics_page=SimpleNamespace(tracks_for_timing=lambda: TimingLyrics(lyrics_text)),
        lyrics_timing_page=timing_page,
        _show_module=shown_modules.append,
    )
    return app, shown_modules


def test_import_lyrics_prompts_with_three_options_even_when_saved(monkeypatch) -> None:
    prompt_calls: list[tuple[str, tuple[str, ...]]] = []

    def fake_choice(_parent, title, _content, buttons, **_kwargs):
        prompt_calls.append((title, tuple(buttons)))
        return 2  # 取消

    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        fake_choice,
    )

    imported_texts: list[str] = []
    timing_page = SimpleNamespace(
        has_unsaved_changes=lambda: False,
        _store=SimpleNamespace(
            project=SimpleNamespace(sentences=[object()]),
            save_path="song.sug",
            is_temp_save_path=lambda: False,
            audio_path=None,
            original_media_path=None,
        ),
        editorInterface=SimpleNamespace(_file_loader=SimpleNamespace(_lyric_thread=None)),
        import_lyrics_from_text=lambda text: imported_texts.append(text) or True,
    )
    app, shown_modules = _make_import_app(timing_page)

    KrokHelperQtApp._import_current_lyrics_to_timing(app)

    assert prompt_calls == [
        ("打轴模块已有数据", ("保存后新建项目", "直接覆盖", "取消")),
    ]
    assert imported_texts == []
    assert shown_modules == []


@pytest.mark.parametrize(
    "timing_page_factory",
    [
        # 1. 有未保存修改
        lambda: SimpleNamespace(
            has_unsaved_changes=lambda: True,
            _store=SimpleNamespace(
                project=SimpleNamespace(sentences=[]),
                save_path=None,
                is_temp_save_path=lambda: False,
                audio_path=None,
                original_media_path=None,
            ),
            editorInterface=SimpleNamespace(_file_loader=SimpleNamespace(_lyric_thread=None)),
        ),
        # 2. 已保存但存在正式 .sug 路径
        lambda: SimpleNamespace(
            has_unsaved_changes=lambda: False,
            _store=SimpleNamespace(
                project=SimpleNamespace(sentences=[]),
                save_path="D:/demo.sug",
                is_temp_save_path=lambda: False,
                audio_path=None,
                original_media_path=None,
            ),
            editorInterface=SimpleNamespace(_file_loader=SimpleNamespace(_lyric_thread=None)),
        ),
        # 3. 仅加载音频
        lambda: SimpleNamespace(
            has_unsaved_changes=lambda: False,
            _store=SimpleNamespace(
                project=None,
                save_path=None,
                is_temp_save_path=lambda: False,
                audio_path="D:/song.wav",
                original_media_path="D:/song.wav",
            ),
            editorInterface=SimpleNamespace(
                _audio_file_path="D:/song.wav",
                _file_loader=SimpleNamespace(_lyric_thread=None),
            ),
        ),
    ],
)
def test_lyrics_timing_has_data_detects_all_populated_states(timing_page_factory) -> None:
    assert KrokHelperQtApp._lyrics_timing_has_data(timing_page_factory()) is True


def test_lyrics_timing_has_data_is_false_for_empty_project() -> None:
    timing_page = SimpleNamespace(
        has_unsaved_changes=lambda: False,
        _store=SimpleNamespace(
            project=SimpleNamespace(sentences=[]),
            save_path="D:/cache/temp.sug",
            is_temp_save_path=lambda: True,
            audio_path=None,
            original_media_path=None,
        ),
        editorInterface=SimpleNamespace(
            _project=SimpleNamespace(sentences=[]),
            _audio_file_path=None,
            _file_loader=SimpleNamespace(_lyric_thread=None),
        ),
    )

    assert KrokHelperQtApp._lyrics_timing_has_data(timing_page) is False


def test_import_lyrics_direct_overwrite_replaces_without_saving_or_resetting(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        lambda *_args, **_kwargs: 1,  # 直接覆盖
    )

    events: list[object] = []
    timing_page = SimpleNamespace(
        has_unsaved_changes=lambda: True,
        _store=SimpleNamespace(
            project=SimpleNamespace(sentences=[object()]),
            save_path=None,
            is_temp_save_path=lambda: False,
            audio_path="D:/song.wav",
            original_media_path="D:/song.wav",
        ),
        editorInterface=SimpleNamespace(
            _file_loader=SimpleNamespace(
                _lyric_thread=None,
                create_fresh_project=lambda **kwargs: events.append(("fresh", kwargs)),
            )
        ),
        trigger_save=lambda: events.append("save") or True,
        import_lyrics_from_text=lambda text: events.append(("import", text)) or True,
    )
    app, shown_modules = _make_import_app(timing_page, "[00:01.00]overwrite")

    KrokHelperQtApp._import_current_lyrics_to_timing(app)

    assert events == [("import", "[00:01.00]overwrite")]
    assert shown_modules == [WORKFLOW_LYRICS_TIMING]


def test_import_lyrics_save_then_new_project_waits_for_save_and_resets(
    qapp, monkeypatch
) -> None:
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        lambda *_args, **_kwargs: 0,  # 保存后新建项目
    )

    finished = _FakeSignal()
    failed = _FakeSignal()
    events: list[object] = []

    def trigger_save() -> bool:
        events.append("save")
        finished.emit("D:/saved.sug")
        return True

    timing_page = SimpleNamespace(
        has_unsaved_changes=lambda: True,
        _store=SimpleNamespace(
            project=SimpleNamespace(sentences=[object()]),
            save_path="D:/saved.sug",
            is_temp_save_path=lambda: False,
            audio_path="D:/old.wav",
            original_media_path="D:/old.wav",
        ),
        editorInterface=SimpleNamespace(
            _file_loader=SimpleNamespace(
                _lyric_thread=None,
                create_fresh_project=lambda inherit_audio=False: events.append(
                    ("fresh", inherit_audio)
                ),
            )
        ),
        project_save_finished=finished,
        project_save_failed=failed,
        trigger_save=trigger_save,
        import_lyrics_from_text=lambda text: events.append(("import", text)) or True,
    )
    app, shown_modules = _make_import_app(timing_page, "[00:01.00]brand new")

    KrokHelperQtApp._import_current_lyrics_to_timing(app)
    qapp.processEvents()

    assert events == [
        "save",
        ("fresh", False),
        ("import", "[00:01.00]brand new"),
    ]
    assert shown_modules == [WORKFLOW_LYRICS_TIMING]
    assert finished.callbacks == []
    assert failed.callbacks == []
    assert app._lyrics_timing_import_waiting_for_save is False


def test_import_lyrics_save_then_new_project_aborts_when_save_cancelled(
    qapp, monkeypatch
) -> None:
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        lambda *_args, **_kwargs: 0,  # 保存后新建项目
    )

    finished = _FakeSignal()
    failed = _FakeSignal()
    events: list[object] = []

    timing_page = SimpleNamespace(
        has_unsaved_changes=lambda: True,
        _store=SimpleNamespace(
            project=SimpleNamespace(sentences=[object()]),
            save_path=None,
            is_temp_save_path=lambda: False,
            audio_path=None,
            original_media_path=None,
        ),
        editorInterface=SimpleNamespace(
            _file_loader=SimpleNamespace(
                _lyric_thread=None,
                create_fresh_project=lambda **kwargs: events.append(("fresh", kwargs)),
            )
        ),
        project_save_finished=finished,
        project_save_failed=failed,
        trigger_save=lambda: events.append("save_cancel") or False,
        import_lyrics_from_text=lambda text: events.append(("import", text)) or True,
    )
    app, shown_modules = _make_import_app(timing_page)

    KrokHelperQtApp._import_current_lyrics_to_timing(app)
    qapp.processEvents()

    assert events == ["save_cancel"]
    assert shown_modules == []
    assert finished.callbacks == []
    assert failed.callbacks == []
    assert app._lyrics_timing_import_waiting_for_save is False


def test_import_lyrics_save_then_new_project_aborts_on_save_error(
    qapp, monkeypatch
) -> None:
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        lambda *_args, **_kwargs: 0,  # 保存后新建项目
    )
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "krok_helper.gui_qt.show_fluent_error",
        lambda _parent, content, *, title: errors.append((title, content)),
    )

    finished = _FakeSignal()
    failed = _FakeSignal()
    events: list[object] = []

    def trigger_save() -> bool:
        events.append("save")
        failed.emit("disk full")
        return True

    timing_page = SimpleNamespace(
        has_unsaved_changes=lambda: True,
        _store=SimpleNamespace(
            project=SimpleNamespace(sentences=[object()]),
            save_path="D:/saved.sug",
            is_temp_save_path=lambda: False,
            audio_path=None,
            original_media_path=None,
        ),
        editorInterface=SimpleNamespace(
            _file_loader=SimpleNamespace(
                _lyric_thread=None,
                create_fresh_project=lambda **kwargs: events.append(("fresh", kwargs)),
            )
        ),
        project_save_finished=finished,
        project_save_failed=failed,
        trigger_save=trigger_save,
        import_lyrics_from_text=lambda text: events.append(("import", text)) or True,
    )
    app, shown_modules = _make_import_app(timing_page)

    KrokHelperQtApp._import_current_lyrics_to_timing(app)
    qapp.processEvents()

    assert events == ["save"]
    assert errors == [("保存项目失败", "disk full")]
    assert shown_modules == []
    assert finished.callbacks == []
    assert failed.callbacks == []
    assert app._lyrics_timing_import_waiting_for_save is False


def test_import_lyrics_save_then_new_project_prepares_project_for_audio_only_state(
    qapp, monkeypatch
) -> None:
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        lambda *_args, **_kwargs: 0,  # 保存后新建项目
    )

    finished = _FakeSignal()
    failed = _FakeSignal()
    events: list[object] = []

    store = SimpleNamespace(
        project=None,
        save_path=None,
        is_temp_save_path=lambda: False,
        audio_path="D:/song.wav",
        original_media_path="D:/song.wav",
    )

    def create_fresh(inherit_audio: bool = False) -> None:
        events.append(("fresh", inherit_audio))
        store.project = SimpleNamespace(sentences=[])

    def trigger_save() -> bool:
        assert store.project is not None
        events.append("save")
        finished.emit("D:/audio_only.sug")
        return True

    editor = SimpleNamespace(
        _audio_file_path="D:/song.wav",
        _preserve_audio_on_project_load=False,
        _file_loader=SimpleNamespace(
            _lyric_thread=None,
            create_fresh_project=create_fresh,
        ),
    )
    timing_page = SimpleNamespace(
        has_unsaved_changes=lambda: False,
        _store=store,
        editorInterface=editor,
        project_save_finished=finished,
        project_save_failed=failed,
        trigger_save=trigger_save,
        import_lyrics_from_text=lambda text: events.append(("import", text)) or True,
    )
    app, shown_modules = _make_import_app(timing_page, "[00:01.00]after audio")

    KrokHelperQtApp._import_current_lyrics_to_timing(app)
    qapp.processEvents()

    assert events == [
        ("fresh", True),
        "save",
        ("fresh", False),
        ("import", "[00:01.00]after audio"),
    ]
    assert shown_modules == [WORKFLOW_LYRICS_TIMING]


@pytest.mark.parametrize("choice, mode", [(1, "replace"), (2, "append")])
def test_bilingual_import_waits_for_batch_completion(monkeypatch, choice, mode):
    requests = []
    signal = _FakeSignal()
    timing = SimpleNamespace(
        import_lyric_tracks=lambda **kwargs: requests.append(kwargs) or True,
        lyric_tracks_import_finished=signal,
        has_unsaved_changes=lambda: True,
    )
    app, shown = _make_import_app(timing)
    app.lyrics_page.tracks_for_timing = lambda: TimingLyrics("original", "translation")
    choices = iter([0, choice])
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        lambda *args, **kwargs: next(choices),
    )
    KrokHelperQtApp._import_current_lyrics_to_timing(app)
    assert requests == [dict(main="original", translation="translation", mode=mode)]
    assert not shown
    signal.emit(True, "", ["main", "translation"])
    assert shown == [WORKFLOW_LYRICS_TIMING]
    assert not signal.callbacks


@pytest.mark.parametrize("translation", ["", "   ", "[00:00.00]翻译：乙", "[ti:测试]\n[00:00.00]翻译：乙"])
def test_no_second_track_when_filtered_translation_is_empty(translation):
    candidate = LyricsSearchCandidate(
        "qm", "QQ音乐", "1", "示例", "演唱者", "", None,
        line_lyrics="[00:01.00]原文", translation_lyrics=translation, lyrics_loaded=True,
    )
    page = SimpleNamespace(
        lyrics_selected_candidate=candidate,
        current_lyrics_for_timing=lambda: "[00:01.00]原文",
        _current_lyrics_language=lambda: "original",
        _current_lyrics_preview_mode=lambda: LYRICS_PREVIEW_LINE,
        lyrics_strip_intro_checkbox=SimpleNamespace(isChecked=lambda: True),
    )
    assert LyricsSearchPage.tracks_for_timing(page) == TimingLyrics("[00:01.00]原文")


@pytest.mark.parametrize("accepted", [True, False])
def test_batch_failure_does_not_change_page_or_leave_a_pending_import(monkeypatch, accepted):
    signal = _FakeSignal()
    timing = SimpleNamespace(
        import_lyric_tracks=lambda **kwargs: accepted, lyric_tracks_import_finished=signal,
        last_lyric_tracks_import_error="拒绝",
    )
    app, shown = _make_import_app(timing)
    errors = []
    monkeypatch.setattr("krok_helper.gui_qt.show_fluent_error", lambda _, msg: errors.append(msg))
    KrokHelperQtApp._import_current_lyrics_to_timing(app)
    if accepted:
        assert app._lyrics_tracks_pending
        signal.emit(False, "解析失败", [])
    assert not app._lyrics_tracks_pending
    assert not signal.callbacks and not shown
    assert len(errors) == 1 and ("解析失败" if accepted else "拒绝") in errors[0]


@pytest.mark.parametrize("flag", [
    "_lyrics_tracks_pending", "_lyrics_timing_import_waiting_for_save", "_lyrics_timing_export_waiting_for_save"
])
def test_handoff_does_not_read_project_while_import_or_save_is_pending(monkeypatch, flag):
    timing = SimpleNamespace(export_to_next_payload=lambda: pytest.fail("不能读取未完成的工程"))
    app = SimpleNamespace(lyrics_timing_page=timing, subtitle_render_page=object())
    setattr(app, flag, True)
    monkeypatch.setattr("krok_helper.gui_qt.show_fluent_info", lambda *args: None)
    KrokHelperQtApp._export_lyrics_timing_to_next(app)


def test_handoff_and_import_wait_for_sug_auto_ruby_analysis(monkeypatch):
    timing = SimpleNamespace(
        editorInterface=SimpleNamespace(is_ruby_analysis_in_progress=lambda: True),
        export_to_next_payload=lambda: pytest.fail("注音未完成时不能读取工程"),
        import_lyrics_from_text=lambda _text: pytest.fail("注音未完成时不能导入歌词"),
    )
    app = SimpleNamespace(lyrics_timing_page=timing, subtitle_render_page=object())
    infos = []
    monkeypatch.setattr("krok_helper.gui_qt.show_fluent_info", lambda _parent, text: infos.append(text))
    KrokHelperQtApp._export_lyrics_timing_to_next(app)
    assert len(infos) == 1 and "分析注音" in infos[0]

    lyrics_page = SimpleNamespace(tracks_for_timing=lambda: TimingLyrics("[00:01.00]original"))
    app = SimpleNamespace(
        lyrics_page=lyrics_page, lyrics_timing_page=timing, _show_module=lambda _module: None
    )
    KrokHelperQtApp._import_current_lyrics_to_timing(app)
    assert len(infos) == 2 and "分析注音" in infos[1]


def test_search_timing_render_roundtrip(tmp_path):
    """Use the production lazy pages, async SUG import and save in a fresh Qt process."""
    import os
    from pathlib import Path
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    env = {
        **os.environ,
        "PYTHONPATH": str(root),
        "PYTHONIOENCODING": "utf-8",
        "KARAOKE_STUDIO_SETTINGS_DIR": str(tmp_path),
        "SUG_BACKUP_DIR": str(tmp_path / "backup"),
        "SUG_CACHE_DIR": str(tmp_path / "cache"),
        "SUG_LOGS_DIR": str(tmp_path / "logs"),
    }
    if sys.platform == "win32":
        env["QT_QPA_PLATFORM"] = "windows"
    result = subprocess.run(
        [sys.executable, __file__, str(tmp_path)], cwd=root, env=env, capture_output=True,
        encoding="utf-8", errors="replace", timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _exercise_handoff(folder, monkeypatch):
    import time
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QFileDialog
    from krok_helper.lyrics import LYRICS_PREVIEW_VERBATIM
    from krok_helper.settings import load_app_settings, save_app_settings
    from krok_helper.subtitle_render.frontend.preview.quick_graphics_api import select_quick_graphics_api
    from krok_helper.workflow import WORKFLOW_LYRICS_SEARCH, WORKFLOW_SUBTITLE_RENDER
    from strange_uta_game.backend.domain import Singer
    from strange_uta_game.backend.infrastructure.persistence.sug_io import SugProjectParser

    from tests.qt_offscreen import isolate_macos_window_effects

    select_quick_graphics_api()
    app = QApplication.instance() or QApplication([])
    isolate_macos_window_effects(app, monkeypatch)
    settings = load_app_settings()
    settings.lyrics_timing_migrated_v1 = True
    settings.lyrics_timing = {
        "export": {"offset_ms": -80, "software_compensation_ms": 0},
    }
    settings.ui_language = "zh_CN"
    save_app_settings(settings)
    for name in ("_check_for_workbench_update_on_startup", "_check_lyrics_timing_crash_recovery"):
        monkeypatch.setattr(KrokHelperQtApp, name, lambda self: None)
    errors = []
    choices = []
    answers = iter([0, 0, 1, 2, 0])

    def choose(_parent, title, _content, buttons, **kwargs):
        index = next(answers)
        choices.append((title, buttons[index]))
        return index

    monkeypatch.setattr("krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice", choose)
    monkeypatch.setattr("krok_helper.gui_qt.show_fluent_error",
                        lambda _parent, error, **kwargs: errors.append(error))
    path = folder / "handoff.sug"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    window = KrokHelperQtApp(defer_pages=True, startup_settings=settings)
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)

    def wait_for(module):
        deadline = time.monotonic() + 35
        while window.active_module != module and not errors and time.monotonic() < deadline:
            QTest.qWait(20)
        assert not errors, errors
        assert window.active_module == module, (window.active_module, module, choices)

    try:
        window.show()
        window._show_module(WORKFLOW_LYRICS_SEARCH)
        wait_for(WORKFLOW_LYRICS_SEARCH)
        search = window.lyrics_page
        candidate = LyricsSearchCandidate(
            provider_id="qm", provider_name="QQ音乐", track_id="1", title="样例",
            artist="甲", album="", duration_seconds=None, lyrics_loaded=True,
            verbatim_lyrics=(
                "[00:00.000]作词：甲\n"
                "[00:01.000]<00:01.000>原<00:01.300>一<00:01.700>\n"
                "[00:03.000]原二\n[00:05.000]原三"
            ),
            translation_lyrics=(
                "[00:00.000]翻译：乙\n"
                "[00:01.100]译一\n[00:03.100]译二\n[00:05.100]译三"
            ),
        )
        search.lyrics_selected_candidate = candidate
        search.lyrics_strip_intro_checkbox.setChecked(True)
        search.lyrics_preview_mode_combo.setCurrentIndex(1)
        assert search._current_lyrics_preview_mode() == LYRICS_PREVIEW_VERBATIM
        search._refresh_lyrics_preview()
        search.lyrics_language_combo.setCurrentIndex(1)
        assert search._current_lyrics_language() == LYRICS_LANGUAGE_TRANSLATION
        assert search.import_lyrics_to_timing_button.isEnabled()
        search.import_lyrics_to_timing_button.click()
        # Loading the editor must not re-read a new search selection.
        search.lyrics_selected_candidate = None
        wait_for(WORKFLOW_LYRICS_TIMING)
        timing = window.lyrics_timing_page
        # SUG starts automatic ruby analysis for the imported main track in the
        # background. Its embedding contract asks the host to wait before
        # saving or exporting when the handoff should include ruby results.
        editor = timing.editorInterface
        ruby_deadline = time.monotonic() + 35
        while editor.is_ruby_analysis_in_progress() and not errors and time.monotonic() < ruby_deadline:
            QTest.qWait(20)
        assert not errors, errors
        assert not editor.is_ruby_analysis_in_progress(), "auto ruby analysis did not finish"
        project = timing._store.project
        original, translation = project.tracks
        assert [row.text for row in original.sentences] == ["原一", "原二", "原三"]
        assert [row.text for row in translation.sentences] == ["译一", "译二", "译三"]
        assert original.sentences[0].characters[1].timestamps == [1300]
        assert translation.sentences[0].characters[0].timestamps == [1100]
        assert project.primary_track_id == original.id
        # Split both tracks by the same three singers, then show and select only one.
        singers = [project.get_default_singer()]
        for name in ("乙", "丙"):
            singer = Singer(name=name, color="#0088ff")
            project.add_singer(singer)
            singers.append(singer)
        for track in project.tracks:
            for row, singer in zip(track.sentences, singers):
                row.singer_id = singer.id
                for ch in row.characters:
                    ch.singer_id = singer.id
        timing.editorInterface.track_bar.toggle(translation.id, solo=True)
        assert not original.visible and project.active_track_id == translation.id
        timing.switchTo(timing.exportInterface)
        panel = timing.exportInterface.track_panel
        panel.select("all")
        panel.split()
        panel.select("active")
        assert panel.ids == [translation.id]
        plan = timing.export_to_next_payload()["track_plan"]
        assert len(plan["outputs"]) == 6
        timing.exportInterface.btn_export_to_next.click()
        wait_for(WORKFLOW_SUBTITLE_RENDER)
        saved = SugProjectParser.load(str(path))
        assert len(saved.tracks) == 2
        assert saved.global_offset_ms == -80, saved.global_offset_ms
        render = window.subtitle_render_page
        assert render._subtitle_path == path
        assert [track.sug_source_id for track in render._all_tracks()] == [
            (plan["project_id"], item["track_id"], item["group_id"]) for item in plan["outputs"]
        ]
        assert ["".join(ch.text for ch in t.lines[0].chars) for t in render._all_tracks()] == [
            "原一", "原二", "原三", "译一", "译二", "译三",
        ]
        starts = [t.lines[0].chars[0].start_ms for t in render._all_tracks()]
        assert starts == [920, 2920, 4920, 1020, 3020, 5020], starts

        # Select only the translated preview and append it to the existing project.
        # The second handoff must merge the new disk revision, keeping all six IDs.
        initial_ids = [t.sug_source_id for t in render._all_tracks()]
        window._show_module(WORKFLOW_LYRICS_SEARCH)
        candidate.translation_lyrics = "[00:08.000]新译文"
        search.lyrics_selected_candidate = candidate
        search._refresh_lyrics_preview()
        previews = search.tracks_for_timing()
        for code, label in (("en_US", "Separate tracks"), ("ja_JP", "原文と訳文を分ける"),
                            ("zh_CN", "原文和译文分轴")):
            window.set_ui_language(code)
            for _ in range(4):
                app.processEvents()
            assert choices[0][1].render() == label
            assert search.tracks_for_timing() == previews
            assert not timing.has_unsaved_changes()
        search.import_lyrics_to_timing_button.click()
        wait_for(WORKFLOW_LYRICS_TIMING)
        assert timing._store.project is project
        assert len(project.tracks) == 3
        assert project.tracks[-1].name.startswith("中文翻译")
        assert project.tracks[-1].sentences[0].text == "新译文"
        assert project.primary_track_id == original.id
        timing.switchTo(timing.exportInterface)
        timing.exportInterface.btn_export_to_next.click()
        wait_for(WORKFLOW_SUBTITLE_RENDER)
        assert len(SugProjectParser.load(str(path)).tracks) == 3
        assert [t.sug_source_id for t in render._all_tracks()] == [
            *initial_ids, (project.id, project.tracks[-1].id, None)
        ]
        assert render._all_tracks()[-1].lines[0].chars[0].start_ms == 7920
        # Each singer group contains only one row. Switch pages with different
        # source axes and sentence indices in each direction.
        monkeypatch.setattr("krok_helper.ui_motion.can_animate", lambda widget: widget.isVisible())
        transition = window._page_transition
        play = transition.play
        incoming = []

        def record_incoming(frame):
            # play() grabs the incoming page synchronously, before the first frame.
            if window.active_module == WORKFLOW_LYRICS_TIMING:
                incoming.append(timing.current_lyric_focus())
            else:
                incoming.append((render._active_source_index, render._lyrics_panel.current_lyric_row()))
            play(frame)

        monkeypatch.setattr(transition, "play", record_incoming)
        render._on_timeline_line_selected(2, 0)
        window._show_module(WORKFLOW_LYRICS_TIMING)
        assert timing.current_lyric_focus() == (0, 2)
        assert timing.jump_to_lyric_line(1, 1)
        window._show_module(WORKFLOW_SUBTITLE_RENDER)
        assert render._active_source_index == 4
        assert render._lyrics_panel.current_lyric_row() == 0
        assert incoming == [(0, 2), (4, 0)], incoming
        assert [answer for _, answer in choices] == [
            "原文和译文分轴", "保存并进入下一步", "仅当前预览", "追加为新轴", "保存并进入下一步"
        ]
    finally:
        if hasattr(window, "lyrics_timing_page"):
            window.lyrics_timing_page._store.close_project()
        if hasattr(window, "subtitle_render_page"):
            window.subtitle_render_page._set_project_dirty(False)
        window.close()
        window.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    from pathlib import Path
    import sys
    import traceback

    with pytest.MonkeyPatch.context() as patches:
        try:
            _exercise_handoff(Path(sys.argv[1]), patches)
        except Exception:
            traceback.print_exc(file=sys.__stderr__)
            sys.exit(1)
