from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QObject, QTimer, pyqtSignal as Signal

import krok_helper.gui_qt as gui_qt
from krok_helper.gui_qt import (
    KrokHelperQtApp,
    WORKFLOW_HIRES_MIX,
    WORKFLOW_LYRICS_TIMING,
    WORKFLOW_WAVEFORM_ALIGN,
)
from krok_helper.video_download.video_download_page import VideoDownloadPage


class _FakeShortcut:
    def __init__(self) -> None:
        self.enabled: bool | None = None

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802 - Qt-style API
        self.enabled = enabled


class _FakeTimingPage:
    def __init__(self) -> None:
        self.save_count = 0
        self.flush_count = 0
        self.opened_projects: list[str] = []
        self.host_visibility: list[bool] = []
        self.editorInterface = _FakeEditor()

    def trigger_save(self) -> None:
        self.save_count += 1

    def open_initial_project(self, project_path: str) -> None:
        self.opened_projects.append(project_path)

    def flush_unsaved(self) -> None:
        self.flush_count += 1

    def on_host_visibility_changed(self, visible: bool) -> None:
        self.host_visibility.append(visible)


class _FakeProjectPage:
    def __init__(self, *, dirty: bool = True, save_result: bool = True) -> None:
        self.dirty = dirty
        self.save_result = save_result
        self.save_count = 0
        self.discard_count = 0
        self.flush_count = 0

    def has_unsaved_changes(self) -> bool:
        return self.dirty

    def trigger_save(self) -> bool:
        self.save_count += 1
        if self.save_result:
            self.dirty = False
        return self.save_result

    def discard_unsaved(self) -> None:
        self.discard_count += 1
        self.dirty = False

    def flush_unsaved(self) -> None:
        self.flush_count += 1


class _FakeCloseEvent:
    def __init__(self) -> None:
        self.ignored = False

    def ignore(self) -> None:
        self.ignored = True


class _FakeStore:
    def __init__(self) -> None:
        self.cleanup_count = 0

    def cleanup_temp_files(self) -> None:
        self.cleanup_count += 1


class _FakeAsyncStore(QObject):
    save_started = Signal(str)
    save_finished = Signal(str)
    save_error = Signal(str)


class _FakeAsyncProjectPage:
    def __init__(self, *, error: str | None = None) -> None:
        self._store = _FakeAsyncStore()
        self.dirty = True
        self.error = error
        self.events: list[str] = []

    def trigger_save(self) -> None:
        self.events.append("started")
        self._store.save_started.emit("song.sug")

        def finish() -> None:
            if self.error is not None:
                self.events.append("error")
                self._store.save_error.emit(self.error)
                return
            self.dirty = False
            self.events.append("finished")
            self._store.save_finished.emit("song.sug")

        QTimer.singleShot(20, finish)

    def has_unsaved_changes(self) -> bool:
        return self.dirty


class _FakeEditor:
    def __init__(self) -> None:
        self.release_count = 0

    def release_resources(self) -> None:
        self.release_count += 1


class _FakeAudioEngine:
    def __init__(self) -> None:
        self.release_count = 0

    def release(self) -> None:
        self.release_count += 1


def _fake_app(module_id: str) -> SimpleNamespace:
    """外壳只管跨模块的 Ctrl+S；另外三个归对齐页自己，外壳只告诉它当前是否前台。"""
    page = SimpleNamespace(
        shortcut_space=_FakeShortcut(),
        shortcut_auto=_FakeShortcut(),
        shortcut_drag_mode=_FakeShortcut(),
    )
    page.sync_shortcut_scope = lambda active: [
        setattr(getattr(page, name), "enabled", active)
        for name in ("shortcut_space", "shortcut_auto", "shortcut_drag_mode")
    ]
    return SimpleNamespace(
        active_module=module_id,
        align_page=page,
        shortcut_space=page.shortcut_space,
        shortcut_auto=page.shortcut_auto,
        shortcut_drag_mode=page.shortcut_drag_mode,
        shortcut_export=_FakeShortcut(),
    )


def test_host_space_shortcut_is_disabled_on_embedded_timing_page() -> None:
    app = _fake_app(WORKFLOW_LYRICS_TIMING)

    KrokHelperQtApp._sync_workflow_shortcut_scope(app)

    assert app.shortcut_space.enabled is False
    assert app.shortcut_auto.enabled is False
    assert app.shortcut_drag_mode.enabled is False
    assert app.shortcut_export.enabled is True


def test_host_alignment_shortcuts_only_enabled_on_alignment_page() -> None:
    app = _fake_app(WORKFLOW_WAVEFORM_ALIGN)

    KrokHelperQtApp._sync_workflow_shortcut_scope(app)

    assert app.shortcut_space.enabled is True
    assert app.shortcut_auto.enabled is True
    assert app.shortcut_drag_mode.enabled is True
    assert app.shortcut_export.enabled is True


def test_host_shortcuts_do_not_consume_unrelated_pages() -> None:
    app = _fake_app(WORKFLOW_HIRES_MIX)

    KrokHelperQtApp._sync_workflow_shortcut_scope(app)

    assert app.shortcut_space.enabled is False
    assert app.shortcut_auto.enabled is False
    assert app.shortcut_drag_mode.enabled is False
    assert app.shortcut_export.enabled is False


def test_ctrl_s_routes_to_embedded_sug_save() -> None:
    timing_page = _FakeTimingPage()
    app = SimpleNamespace(
        active_module=WORKFLOW_LYRICS_TIMING,
        lyrics_timing_page=timing_page,
    )

    KrokHelperQtApp._handle_export_or_save_shortcut(app)

    assert timing_page.save_count == 1


def _workflow_host(previous_module: str, target_module: str):
    timing_page = _FakeTimingPage()
    target_page = timing_page if target_module == WORKFLOW_LYRICS_TIMING else object()
    pages = {
        WORKFLOW_LYRICS_TIMING: timing_page,
        target_module: target_page,
    }
    app = SimpleNamespace(
        module_pages=pages,
        active_module=previous_module,
        align_page=None,
        page_stack=SimpleNamespace(setCurrentWidget=lambda _page: None),
        workflow_stepper=SimpleNamespace(setCurrentModule=lambda _module: None),
        lyrics_timing_page=timing_page,
        _sync_page_stack_margins=lambda _module: None,
        _capture_outgoing_page=lambda *_args: None,
        _sync_workflow_shortcut_scope=lambda: None,
        _notify_lyrics_timing_host_visibility=lambda visible: (
            KrokHelperQtApp._notify_lyrics_timing_host_visibility(app, visible)
        ),
    )
    return app, timing_page


def test_entering_embedded_sug_notifies_host_visibility_after_switch() -> None:
    app, timing_page = _workflow_host(
        WORKFLOW_HIRES_MIX,
        WORKFLOW_LYRICS_TIMING,
    )

    KrokHelperQtApp._show_module(app, WORKFLOW_LYRICS_TIMING)

    assert timing_page.host_visibility == [True]


def test_leaving_embedded_sug_notifies_host_visibility_before_switch() -> None:
    app, timing_page = _workflow_host(
        WORKFLOW_LYRICS_TIMING,
        WORKFLOW_HIRES_MIX,
    )

    KrokHelperQtApp._show_module(app, WORKFLOW_HIRES_MIX)

    assert timing_page.host_visibility == [False]


def test_reselecting_embedded_sug_does_not_repeat_visibility_lifecycle() -> None:
    app, timing_page = _workflow_host(
        WORKFLOW_LYRICS_TIMING,
        WORKFLOW_LYRICS_TIMING,
    )

    KrokHelperQtApp._show_module(app, WORKFLOW_LYRICS_TIMING)

    assert timing_page.host_visibility == []


def test_old_embedded_sug_without_visibility_hook_remains_compatible() -> None:
    app = SimpleNamespace(lyrics_timing_page=SimpleNamespace())

    KrokHelperQtApp._notify_lyrics_timing_host_visibility(app, True)


def test_open_sug_project_switches_to_embedded_timing_page(tmp_path: Path) -> None:
    project_path = tmp_path / "song.sug"
    project_path.write_text("{}", encoding="utf-8")
    timing_page = _FakeTimingPage()
    shown_modules: list[str] = []
    app = SimpleNamespace(
        lyrics_timing_page=timing_page,
        _show_module=shown_modules.append,
    )

    KrokHelperQtApp.open_lyrics_timing_project(app, project_path)

    assert shown_modules == [WORKFLOW_LYRICS_TIMING]
    assert timing_page.opened_projects == [str(project_path)]


def test_force_update_exit_flushes_and_releases_sug_resources_once() -> None:
    timing_page = _FakeTimingPage()
    calls: list[str] = []
    app = SimpleNamespace(
        _update_exit_prepared=False,
        lyrics_timing_page=timing_page,
        align_page=SimpleNamespace(
            stop_preview=lambda: calls.append("stop-preview")
        ),
        _save_all_settings=lambda: calls.append("save-settings"),
        _shutdown_audio_separation=lambda **_kwargs: True,
    )

    KrokHelperQtApp._prepare_force_quit_for_update(app)
    KrokHelperQtApp._prepare_force_quit_for_update(app)

    assert calls == ["stop-preview", "save-settings"]
    assert timing_page.flush_count == 1
    assert timing_page.editorInterface.release_count == 1


def test_force_update_exit_flushes_both_project_modules_once() -> None:
    timing_page = _FakeTimingPage()
    subtitle_page = _FakeProjectPage()
    app = SimpleNamespace(
        _update_exit_prepared=False,
        lyrics_timing_page=timing_page,
        subtitle_render_page=subtitle_page,
        _stop_alignment_preview=lambda **_kwargs: None,
        _save_all_settings=lambda: None,
        _shutdown_audio_separation=lambda **_kwargs: True,
    )

    KrokHelperQtApp._prepare_force_quit_for_update(app)
    KrokHelperQtApp._prepare_force_quit_for_update(app)

    assert timing_page.flush_count == 1
    assert subtitle_page.flush_count == 1


def test_update_task_labels_cover_video_ai_and_project_save() -> None:
    running_thread = SimpleNamespace(isRunning=lambda: True)
    app = SimpleNamespace(
        _running_background_tasks=lambda: [],
        video_download_page=SimpleNamespace(is_busy=lambda: True),
        audio_separation_page=SimpleNamespace(is_busy=lambda: False),
        subtitle_render_page=SimpleNamespace(is_busy=lambda: False),
        lyrics_timing_page=SimpleNamespace(
            editorInterface=SimpleNamespace(
                _ai_timing_dialog=SimpleNamespace(_busy=True, _thread=None)
            ),
            _store=SimpleNamespace(_save_thread=running_thread, _bg_save_thread=None),
        ),
    )

    assert KrokHelperQtApp._active_update_task_labels(app) == [
        "视频下载",
        "歌词打轴－AI 打轴中",
        "歌词打轴－项目保存中",
    ]


def test_startup_qr_login_polling_does_not_block_update_handoff() -> None:
    running = SimpleNamespace(isRunning=lambda: True)
    page = SimpleNamespace(
        _parse_worker=None,
        _cookie_import_worker=None,
        _ytdlp_update_worker=None,
        _qr_login_worker=running,
        _running_workers={},
    )

    assert not VideoDownloadPage.is_busy(page)
    assert VideoDownloadPage.update_blocking_labels(page) == []

    page._running_workers = {"download": running}
    assert VideoDownloadPage.is_busy(page)
    assert VideoDownloadPage.update_blocking_labels(page) == ["视频下载－文件下载中"]


def test_video_download_update_labels_identify_each_operation() -> None:
    running = SimpleNamespace(isRunning=lambda: True)
    page = SimpleNamespace(
        _parse_worker=running,
        _cookie_import_worker=running,
        _ytdlp_update_worker=running,
        _qr_login_worker=running,
        _running_workers={},
    )

    assert VideoDownloadPage.update_blocking_labels(page) == [
        "视频下载－视频解析中",
        "视频下载－Cookie 导入中",
        "视频下载－yt-dlp 更新中",
    ]


def test_update_handoff_is_blocked_while_task_is_running(monkeypatch) -> None:
    notices: list[str] = []
    app = SimpleNamespace(_active_update_task_labels=lambda **_: ["AI 打轴"])
    monkeypatch.setattr(
        gui_qt,
        "show_fluent_info",
        lambda _parent, message: notices.append(message),
    )

    KrokHelperQtApp._launch_workbench_updater(app, SimpleNamespace())

    assert notices == ["以下任务仍在运行，请等待完成或取消后再更新：\nAI 打轴"]


def test_save_project_page_for_close_requires_dirty_state_to_clear() -> None:
    saved = _FakeProjectPage(save_result=True)
    failed = _FakeProjectPage(save_result=False)
    app = SimpleNamespace()

    assert KrokHelperQtApp._save_project_page_for_close(app, "字幕视频生成", saved)
    assert not KrokHelperQtApp._save_project_page_for_close(
        app, "字幕视频生成", failed
    )
    assert saved.save_count == 1
    assert failed.save_count == 1


@pytest.mark.parametrize("publish_visible", [True, False])
def test_workflow_reset_starts_both_projects_and_clears_each_step(monkeypatch, publish_visible) -> None:
    calls = []
    store = SimpleNamespace(project=object())
    editor = SimpleNamespace(_on_new_project=lambda: setattr(store, "project", object()))
    timing = SimpleNamespace(
        editorInterface=editor,
        _store=store,
        has_unsaved_changes=lambda: False,
        switchTo=lambda page: calls.append(("timing_view", page)),
    )
    render = SimpleNamespace(
        has_unsaved_changes=lambda: False,
        reset_workflow_state=lambda: calls.append("yurika") or True,
    )
    pages = [SimpleNamespace(reset_workflow_state=lambda name=name: calls.append(name))
             for name in ("download", "align", "separate", "merge", "search", "hires", "publish")]
    app = SimpleNamespace(
        _active_update_task_labels=lambda **_: [],
        lyrics_timing_page=timing,
        subtitle_render_page=render,
        video_download_page=pages[0],
        align_page=pages[1],
        audio_separation_page=pages[2],
        audio_merge_page=pages[3],
        lyrics_page=pages[4],
        hires_page=pages[5],
        publish_page=pages[6],
        is_publish_module_visible=lambda: publish_visible,
        _show_module=lambda module: calls.append(("show", module)),
    )
    monkeypatch.setattr(gui_qt, "ask_fluent_confirm", lambda *_args, **_kwargs: True)

    KrokHelperQtApp._reset_workflow(app)

    # A step hidden in settings keeps its draft through a reset.
    assert calls == [
        "yurika", ("timing_view", editor), "download", "align", "separate",
        "merge", "search", "hires", *(["publish"] if publish_visible else []),
        ("show", gui_qt.WORKFLOW_VIDEO_DOWNLOAD),
    ]


def test_workflow_reset_closes_the_project_folder(monkeypatch, tmp_path) -> None:
    from krok_helper.project_folder import current_project_folder, install_project_folder

    install_project_folder(SimpleNamespace(project_folder={"root": str(tmp_path)}), None)
    created = current_project_folder().create("Song")
    store = SimpleNamespace(project=object())
    editor = SimpleNamespace(_on_new_project=lambda: setattr(store, "project", object()))
    page = SimpleNamespace(reset_workflow_state=lambda: None)
    app = SimpleNamespace(
        _active_update_task_labels=lambda **_: [],
        lyrics_timing_page=SimpleNamespace(
            editorInterface=editor, _store=store,
            has_unsaved_changes=lambda: False, switchTo=lambda _page: None,
        ),
        subtitle_render_page=SimpleNamespace(
            has_unsaved_changes=lambda: False, reset_workflow_state=lambda: True,
        ),
        video_download_page=page, align_page=page, audio_separation_page=page,
        audio_merge_page=page, lyrics_page=page, hires_page=page, publish_page=page,
        is_publish_module_visible=lambda: True,
        _show_module=lambda _module: None,
    )
    messages = []
    monkeypatch.setattr(
        gui_qt, "ask_fluent_confirm",
        lambda _parent, message, **_kwargs: messages.append(str(message)) or True,
    )

    KrokHelperQtApp._reset_workflow(app)

    assert "Song" in messages[0]
    assert current_project_folder().active_dir() is None
    assert created.is_dir()


def test_workflow_reset_cancel_keeps_the_project_folder(monkeypatch, tmp_path) -> None:
    from krok_helper.project_folder import current_project_folder, install_project_folder

    install_project_folder(SimpleNamespace(project_folder={"root": str(tmp_path)}), None)
    created = current_project_folder().create("Song")
    app = SimpleNamespace(
        _active_update_task_labels=lambda **_: [],
        lyrics_timing_page=SimpleNamespace(has_unsaved_changes=lambda: False),
        subtitle_render_page=SimpleNamespace(has_unsaved_changes=lambda: False),
    )
    monkeypatch.setattr(gui_qt, "ask_fluent_confirm", lambda *_args, **_kwargs: False)

    KrokHelperQtApp._reset_workflow(app)

    assert current_project_folder().active_dir() == created


def test_workflow_reset_waits_for_running_task(monkeypatch) -> None:
    notices = []
    app = SimpleNamespace(_active_update_task_labels=lambda **_: ["音频分离－处理中"])
    monkeypatch.setattr(
        gui_qt, "show_fluent_info",
        lambda _parent, message, **_kwargs: notices.append(message),
    )

    KrokHelperQtApp._reset_workflow(app)

    assert "音频分离－处理中" in notices[0]


def test_workflow_reset_cancelled_unsaved_project_leaves_pages_intact() -> None:
    calls = []
    app = SimpleNamespace(
        _active_update_task_labels=lambda **_: [],
        lyrics_timing_page=SimpleNamespace(has_unsaved_changes=lambda: True),
        subtitle_render_page=SimpleNamespace(has_unsaved_changes=lambda: False),
        _confirm_unsaved_projects=lambda event, *, purpose: calls.append((event, purpose)) or False,
    )

    KrokHelperQtApp._reset_workflow(app)

    assert calls == [(None, "reset")]


def test_accept_publish_videos_creates_new_submission_or_reports_busy(monkeypatch, tmp_path) -> None:
    calls = []
    videos = [tmp_path / "p1.mkv", tmp_path / "p2.mkv"]
    publish_page = SimpleNamespace(
        is_busy=lambda: False,
        add_videos=lambda paths, **kwargs: (calls.append(("add", list(paths), kwargs)), len(paths))[1],
    )
    app = SimpleNamespace(
        is_publish_module_visible=lambda: True,
        publish_page=publish_page,
        _show_module=lambda module: calls.append(("show", module)),
        _notify_handoff=lambda title, content: calls.append(("notify", title, content)),
    )

    assert KrokHelperQtApp.accept_publish_videos(app, videos) == 2
    assert calls[0] == ("add", videos, {"hires": True, "new_submission": True})
    assert calls[1] == ("show", gui_qt.WORKFLOW_BILIBILI_PUBLISH)
    assert calls[2][0] == "notify"

    notices = []
    busy_app = SimpleNamespace(
        is_publish_module_visible=lambda: True,
        publish_page=SimpleNamespace(is_busy=lambda: True),
        _show_module=lambda module: calls.append(("unexpected_show", module)),
    )
    monkeypatch.setattr(
        gui_qt, "show_fluent_info",
        lambda _parent, message, **_kwargs: notices.append(message),
    )
    assert KrokHelperQtApp.accept_publish_videos(busy_app, videos) == 0
    assert len(notices) == 1

    # 第 7 步在全局设置里隐藏着：不收、不跳页、不提示。
    hidden_app = SimpleNamespace(
        is_publish_module_visible=lambda: False,
        publish_page=SimpleNamespace(is_busy=lambda: False, add_videos=lambda *a, **k: calls.append("unexpected_add")),
        _show_module=lambda module: calls.append(("unexpected_show", module)),
    )
    before = list(calls)
    assert KrokHelperQtApp.accept_publish_videos(hidden_app, videos) == 0
    assert calls == before and len(notices) == 1


def test_unsaved_project_confirmation_saves_both_modules(monkeypatch) -> None:
    dialog_call: dict[str, object] = {}

    def fake_fluent_choice(parent, title, content, buttons, *, default):
        dialog_call.update(
            parent=parent,
            title=title,
            content=content,
            buttons=tuple(buttons),
            default=default,
        )
        return 0

    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        fake_fluent_choice,
    )
    timing_page = _FakeProjectPage()
    subtitle_page = _FakeProjectPage()
    app = SimpleNamespace(
        lyrics_timing_page=timing_page,
        subtitle_render_page=subtitle_page,
    )
    event = _FakeCloseEvent()

    assert KrokHelperQtApp._confirm_unsaved_projects(app, event)
    assert timing_page.save_count == 1
    assert subtitle_page.save_count == 1
    assert event.ignored is False
    assert dialog_call == {
        "parent": app,
        "title": "未保存的更改",
        "content": "以下项目有未保存的更改：\n\n• 歌词打轴\n• 字幕视频生成\n\n是否在退出前全部保存？",
        "buttons": ("全部保存", "全部放弃", "取消"),
        "default": 0,
    }


def test_workflow_reset_unsaved_prompt_saves_both_projects(monkeypatch) -> None:
    captured = {}

    def choose(_parent, _title, content, buttons, **_kwargs):
        captured["content"] = content
        captured["buttons"] = tuple(buttons)
        return 0

    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        choose,
    )
    timing_page = _FakeProjectPage()
    subtitle_page = _FakeProjectPage()
    app = SimpleNamespace(lyrics_timing_page=timing_page, subtitle_render_page=subtitle_page)

    assert KrokHelperQtApp._confirm_unsaved_projects(app, None, purpose="reset")
    assert timing_page.save_count == subtitle_page.save_count == 1
    assert "新建打轴和字幕项目" in captured["content"]
    assert captured["buttons"] == ("保存并重新开始", "放弃并重新开始", "取消")


@pytest.mark.parametrize(
    ("timing_dirty", "subtitle_dirty", "expected_labels"),
    [
        (True, False, ("歌词打轴",)),
        (False, True, ("字幕视频生成",)),
        (True, True, ("歌词打轴", "字幕视频生成")),
    ],
)
def test_unsaved_exit_matrix_lists_only_dirty_modules(
    monkeypatch, timing_dirty, subtitle_dirty, expected_labels
) -> None:
    captured: dict[str, str] = {}

    def cancel_dialog(_parent, _title, content, _buttons, **_kwargs):
        captured["content"] = content
        return 2

    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        cancel_dialog,
    )
    timing_page = _FakeProjectPage(dirty=timing_dirty)
    subtitle_page = _FakeProjectPage(dirty=subtitle_dirty)
    app = SimpleNamespace(
        lyrics_timing_page=timing_page,
        subtitle_render_page=subtitle_page,
    )
    event = _FakeCloseEvent()

    assert not KrokHelperQtApp._confirm_unsaved_projects(app, event)
    assert event.ignored is True
    for label in ("歌词打轴", "字幕视频生成"):
        assert (f"• {label}" in captured["content"]) is (label in expected_labels)


def test_unsaved_project_confirmation_discards_both_modules(monkeypatch) -> None:
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        lambda *_args, **_kwargs: 1,
    )
    timing_page = _FakeProjectPage()
    subtitle_page = _FakeProjectPage()
    app = SimpleNamespace(
        lyrics_timing_page=timing_page,
        subtitle_render_page=subtitle_page,
    )
    event = _FakeCloseEvent()

    assert KrokHelperQtApp._confirm_unsaved_projects(app, event)
    assert timing_page.discard_count == 1
    assert subtitle_page.discard_count == 1
    assert timing_page.dirty is False
    assert subtitle_page.dirty is False
    assert event.ignored is False


def test_unsaved_project_confirmation_cancels_without_touching_modules(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        lambda *_args, **_kwargs: 2,
    )
    timing_page = _FakeProjectPage()
    subtitle_page = _FakeProjectPage()
    app = SimpleNamespace(
        lyrics_timing_page=timing_page,
        subtitle_render_page=subtitle_page,
    )
    event = _FakeCloseEvent()

    assert not KrokHelperQtApp._confirm_unsaved_projects(app, event)
    assert timing_page.save_count == subtitle_page.save_count == 0
    assert timing_page.discard_count == subtitle_page.discard_count == 0
    assert timing_page.dirty is subtitle_page.dirty is True
    assert event.ignored is True


def test_exit_stays_open_when_save_as_is_cancelled(monkeypatch) -> None:
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        lambda *_args, **_kwargs: 0,
    )
    page = _FakeProjectPage(save_result=False)
    app = SimpleNamespace(subtitle_render_page=page)
    event = _FakeCloseEvent()

    assert not KrokHelperQtApp._confirm_unsaved_projects(
        app, event, (("字幕视频生成", page),)
    )
    assert page.save_count == 1
    assert page.dirty is True
    assert event.ignored is True


def test_exit_stays_open_when_project_save_raises(monkeypatch) -> None:
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        lambda *_args, **_kwargs: 0,
    )
    errors: list[str] = []
    monkeypatch.setattr(
        gui_qt,
        "show_fluent_error",
        lambda _parent, content: errors.append(content),
    )
    page = _FakeProjectPage()

    def fail_save() -> None:
        page.save_count += 1
        raise OSError("disk full")

    page.trigger_save = fail_save
    app = SimpleNamespace(subtitle_render_page=page)
    event = _FakeCloseEvent()

    assert not KrokHelperQtApp._confirm_unsaved_projects(
        app, event, (("字幕视频生成", page),)
    )
    assert page.save_count == 1
    assert page.dirty is True
    assert event.ignored is True
    assert errors and "disk full" in errors[0]


def test_close_waits_for_async_sug_save_completion() -> None:
    page = _FakeAsyncProjectPage()
    host = QObject()

    assert KrokHelperQtApp._save_project_page_for_close(
        host, "歌词打轴", page
    )
    assert page.events == ["started", "finished"]
    assert page.dirty is False


def test_async_sug_save_error_keeps_window_open() -> None:
    page = _FakeAsyncProjectPage(error="write failed")
    host = QObject()

    assert not KrokHelperQtApp._save_project_page_for_close(
        host, "歌词打轴", page
    )
    assert page.events == ["started", "error"]
    assert page.dirty is True


def test_subtitle_export_in_progress_blocks_host_close(monkeypatch) -> None:
    notices: list[str] = []
    monkeypatch.setattr(
        gui_qt,
        "show_fluent_info",
        lambda _parent, content: notices.append(content),
    )
    app = SimpleNamespace(
        _force_quitting_for_update=False,
        subtitle_render_page=SimpleNamespace(is_busy=lambda: True),
        _running_background_tasks=lambda: [],
    )
    event = _FakeCloseEvent()

    KrokHelperQtApp.closeEvent(app, event)

    assert event.ignored is True
    assert notices == ["当前后台任务仍在运行，请等待完成后再关闭窗口。"]


def test_unsaved_confirmation_uses_explicit_project_state(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def cancel_dialog(_parent, _title, content, _buttons, **_kwargs):
        captured["content"] = content
        return 2

    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs.fluent_choice",
        cancel_dialog,
    )
    page = SimpleNamespace(
        project_state=lambda: SimpleNamespace(
            dirty=True,
            status_text=lambda: "song.yurika · 未保存 · 素材缺失 1 项",
        ),
        has_unsaved_changes=lambda: False,
    )
    app = SimpleNamespace(subtitle_render_page=page)
    event = _FakeCloseEvent()

    assert not KrokHelperQtApp._confirm_unsaved_projects(
        app, event, (("字幕视频生成", page),)
    )
    assert event.ignored is True
    assert "字幕视频生成（song.yurika · 未保存 · 素材缺失 1 项）" in str(
        captured["content"]
    )


def test_request_force_quit_closes_before_scheduling_hard_exit(monkeypatch) -> None:
    calls: list[str] = []
    app = SimpleNamespace(
        _force_quitting_for_update=False,
        close=lambda: calls.append("close"),
    )
    monkeypatch.setattr(gui_qt, "_schedule_hard_process_exit", lambda: calls.append("hard-exit"))
    monkeypatch.setattr(gui_qt.QApplication, "instance", staticmethod(lambda: None))

    KrokHelperQtApp.request_force_quit(app)
    KrokHelperQtApp.request_force_quit(app)

    assert calls == ["close", "hard-exit"]


def test_shutdown_embedded_sug_releases_editor_resources() -> None:
    store = _FakeStore()
    editor = _FakeEditor()
    timing_page = SimpleNamespace(
        _store=store,
        editorInterface=editor,
        has_unsaved_changes=lambda: False,
    )
    app = SimpleNamespace(lyrics_timing_page=timing_page)
    event = _FakeCloseEvent()

    assert KrokHelperQtApp._shutdown_lyrics_timing(app, event) is True

    assert event.ignored is False
    assert store.cleanup_count == 1
    assert editor.release_count == 1


def test_release_embedded_sug_resources_falls_back_to_audio_engine() -> None:
    engine = _FakeAudioEngine()
    timing_page = SimpleNamespace(_audio_engine=engine)

    KrokHelperQtApp._release_lyrics_timing_resources(timing_page)
    KrokHelperQtApp._release_lyrics_timing_resources(timing_page)

    assert engine.release_count == 1


def test_publish_module_toggle_persists_and_leaves_hidden_step(monkeypatch) -> None:
    from krok_helper.settings import AppSettings

    stored = AppSettings()
    monkeypatch.setattr(gui_qt, "load_app_settings", lambda: stored)
    monkeypatch.setattr(gui_qt, "save_app_settings", lambda settings: None)
    calls = []
    app = SimpleNamespace(
        settings=AppSettings(),
        active_module=gui_qt.WORKFLOW_BILIBILI_PUBLISH,
        _publish_account_change_pending=False,
        publish_page=SimpleNamespace(on_download_account_changed=lambda: calls.append("account")),
        workflow_stepper=SimpleNamespace(setStepVisible=lambda module, visible: calls.append(("step", module, visible))),
        _show_module=lambda module: calls.append(("show", module)),
    )
    app.is_publish_module_visible = lambda: KrokHelperQtApp.is_publish_module_visible(app)

    KrokHelperQtApp.set_bilibili_publish_visible(app, True)
    assert stored.show_bilibili_publish is True
    assert calls == [("step", gui_qt.WORKFLOW_BILIBILI_PUBLISH, True)]

    # Hiding the step that is on screen moves to the previous step.
    KrokHelperQtApp.set_bilibili_publish_visible(app, False)
    assert stored.show_bilibili_publish is False
    assert calls[1:] == [("step", gui_qt.WORKFLOW_BILIBILI_PUBLISH, False), ("show", gui_qt.WORKFLOW_HIRES_MIX)]


def test_hidden_publish_module_cannot_be_shown() -> None:
    from krok_helper.settings import AppSettings

    pages = []
    app = SimpleNamespace(
        settings=AppSettings(),
        module_pages={gui_qt.WORKFLOW_BILIBILI_PUBLISH: object()},
        page_stack=SimpleNamespace(setCurrentWidget=pages.append),
    )
    app.is_publish_module_visible = lambda: KrokHelperQtApp.is_publish_module_visible(app)
    KrokHelperQtApp._show_module(app, gui_qt.WORKFLOW_BILIBILI_PUBLISH)
    assert pages == []


def test_hidden_publish_step_ignores_step_one_account_until_shown(monkeypatch) -> None:
    from krok_helper.settings import AppSettings

    monkeypatch.setattr(gui_qt, "load_app_settings", AppSettings)
    monkeypatch.setattr(gui_qt, "save_app_settings", lambda settings: None)
    calls = []
    app = SimpleNamespace(
        settings=AppSettings(),
        active_module=gui_qt.WORKFLOW_VIDEO_DOWNLOAD,
        _publish_account_change_pending=False,
        publish_page=SimpleNamespace(on_download_account_changed=lambda: calls.append("account")),
        workflow_stepper=SimpleNamespace(setStepVisible=lambda module, visible: None),
        _show_module=lambda module: calls.append(("show", module)),
    )
    app.is_publish_module_visible = lambda: KrokHelperQtApp.is_publish_module_visible(app)

    KrokHelperQtApp._forward_download_account_change(app)
    KrokHelperQtApp._forward_download_account_change(app)
    assert calls == []
    # Shown again: the account it missed is loaded once.
    KrokHelperQtApp.set_bilibili_publish_visible(app, True)
    assert calls == ["account"]
    KrokHelperQtApp._forward_download_account_change(app)
    assert calls == ["account", "account"]


@pytest.mark.parametrize("include_hidden", [True, False])
def test_hidden_publish_upload_blocks_update_but_not_reset(include_hidden) -> None:
    app = SimpleNamespace(
        is_publish_module_visible=lambda: False,
        publish_page=SimpleNamespace(update_blocking_labels=lambda: ["B 站投稿－上传中"]),
    )
    labels = KrokHelperQtApp._active_update_task_labels(app, include_hidden_publish=include_hidden)
    assert labels == (["B 站投稿－上传中"] if include_hidden else [])
