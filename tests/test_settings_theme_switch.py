"""全局设置里换界面主题。

主题预览走 ``schedule_theme_refresh``，它会挂一个 ``QTimer(receiver)`` —— Qt 的
这类管道都要求 receiver 是 QObject。对象化之前 ``self`` 是主窗口，天然满足；
``SettingsDialogs`` 一旦是普通对象，换主题就在信号槽里抛 TypeError 并被全局钩子
吞掉，表现是"选了主题没反应"。

所以这里既测行为（选了就切），也钉死那条前提（这个对象必须是 QObject）。
"""

from __future__ import annotations

from threading import Event, get_ident

import pytest
from PyQt6.QtCore import QObject
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from krok_helper.global_settings.page import SettingsDialogs
from krok_helper.settings import AppSettings
from krok_helper.theme_workbench import ThemeMode
from krok_helper.ui_kit import StyledComboBox


class _Host(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.settings = AppSettings()
        self.ffmpeg_dir_text = ""
        self.output_name_mode_value = "fixed"
        self.on_name_template_value = "{video_name}_on"
        self.off_name_template_value = "{video_name}_off"

    def set_ffmpeg_dir(self, path) -> None: ...

    def set_bilibili_publish_visible(self, visible: bool) -> None:
        self.settings.show_bilibili_publish = visible

    def sync_ffmpeg_labels(self) -> None: ...

    def sync_lyrics_timing_host_paths(self) -> None: ...

    def reload_lyrics_timing_settings(self) -> bool:
        return True

    def install_single_click_combo_behavior(self, combo) -> None: ...

    def start_workbench_update_check(self, **_kwargs) -> None: ...

    def build_alignment_settings_fragment(self, parent=None):
        return QWidget(parent)

    def collect_page_settings(self) -> None: ...


def test_the_dialog_owner_is_a_qobject() -> None:
    """前提：Qt 的定时器/信号管道要挂在 QObject 上。"""
    assert issubclass(SettingsDialogs, QObject)


def test_choosing_a_theme_actually_switches_it(monkeypatch) -> None:
    """选了主题，页面就该把新模式推给主题单例。

    这里**不动真的全局主题**：真切一次会让 SUG 去 polish 所有顶层控件，在整套
    测试里会碰到别的用例遗留的、C++ 侧已销毁的控件，直接把 pytest 进程带崩。
    所以换成假的主题对象，测的是"预览回调有没有跑到、推了什么值" —— 当初坏掉
    的正是这一段（回调在信号槽里抛 TypeError 被吞掉）。
    """
    from krok_helper.global_settings import page as settings_page
    from krok_helper.updater.settings import UpdaterSettings

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings_page, "ensure_updater_settings", lambda _s: UpdaterSettings())
    saved = []
    monkeypatch.setattr(settings_page, "write_appearance_settings", lambda changes: saved.extend(changes.items()))
    built: list = []
    monkeypatch.setattr(
        settings_page.ModelessDialog, "exec", lambda dialog: (built.append(dialog), 0)[1]
    )

    class _FakeTheme:
        def __init__(self) -> None:
            self.mode = ThemeMode.AUTO

    fake_theme = _FakeTheme()
    import krok_helper.theme_workbench as workbench

    monkeypatch.setattr(workbench, "theme", fake_theme)

    host = _Host()
    dialogs = SettingsDialogs(host=host, parent=host)
    try:
        dialogs.open_global_settings()
        dialog = built[-1]
        combo = next(
            c
            for c in dialog.findChildren(StyledComboBox)
            if c.count() == 3 and c.itemText(0) == "跟随系统"
        )

        combo.setCurrentIndex(1)
        combo.setCurrentIndex(2)  # 深色
        assert host.settings.ui_theme == "dark"
        assert not saved
        # 预览是防抖的，得真的等，光转事件循环不行。
        for _ in range(40):
            if fake_theme.mode is ThemeMode.DARK:
                break
            QTest.qWait(50)

        assert fake_theme.mode is ThemeMode.DARK, "选了深色但没推给主题 —— 预览回调多半炸在信号槽里"
        assert host.settings.ui_theme == "dark"
        _wait_for(lambda: not dialogs._theme_saves._pending)
        assert saved == [("ui_theme", "dark")]
    finally:
        for dialog in built:
            dialog.close()
        host.close()
        host.deleteLater()


def _wait_for(condition):
    for _ in range(200):
        if condition():
            return
        QTest.qWait(10)
    pytest.fail("theme write did not settle")


@pytest.fixture
def dialogs(qapp):
    host = _Host()
    owner = SettingsDialogs(host=host, parent=host)
    yield owner
    owner.flush_theme_save()
    host.deleteLater()


def test_debounce_saves_only_last_choice_on_worker(dialogs, monkeypatch):
    from krok_helper.global_settings import page

    writes = []
    monkeypatch.setattr(page, "write_appearance_settings",
                        lambda changes: writes.append((*next(iter(changes.items())), get_ident())))
    for value in ("light", "dark", "auto", "dark"):
        dialogs._theme_saves.request(value)
        QTest.qWait(35)
    assert not writes
    _wait_for(lambda: not dialogs._theme_saves._pending)
    assert len(writes) == 1
    assert writes[0][:2] == ("ui_theme", "dark")
    assert writes[0][2] != get_ident()


def test_new_choice_while_write_in_progress_survives_shutdown(dialogs, monkeypatch):
    from krok_helper.global_settings import page

    writes = []
    started, release = Event(), Event()

    def write(changes):
        value = changes["ui_theme"]
        if not writes:
            started.set()
            assert release.wait(3)
        writes.append(value)

    monkeypatch.setattr(page, "write_appearance_settings", write)
    dialogs._theme_saves.request("dark")
    try:
        _wait_for(started.is_set)
        dialogs._theme_saves.request("light")
        assert dialogs._host.settings.ui_theme == "light"
        assert not writes
    finally:
        release.set()
    dialogs.flush_theme_save()
    QTest.qWait(50)
    dialogs.flush_theme_save()
    assert writes == ["dark", "light"]


def test_theme_write_preserves_concurrent_namespace_and_external_edits(dialogs):
    from krok_helper import settings

    dialogs._host.settings = settings.load_app_settings()
    with settings.settings_io_transaction():
        dialogs._theme_saves.request("dark")
        _wait_for(lambda: dialogs._theme_saves._worker is not None)
        settings.write_app_settings_namespace("subtitle_render", {"recent_colors": ["#123456"]})
    _wait_for(lambda: not dialogs._theme_saves._pending)
    latest = settings.load_app_settings()
    assert latest.ui_theme == "dark"
    assert latest.subtitle_render["recent_colors"] == ["#123456"]
    settings.write_app_settings_namespace("ui_theme", "light")
    settings.save_app_settings(dialogs._host.settings)
    assert settings.load_app_settings().ui_theme == "light"


def test_failed_write_retried_on_exit(dialogs, monkeypatch):
    from krok_helper.global_settings import page

    attempts = []

    def write(changes):
        value = changes["ui_theme"]
        attempts.append(value)
        if len(attempts) == 1:
            raise OSError("busy")

    monkeypatch.setattr(page, "write_appearance_settings", write)
    dialogs._theme_saves.request("dark")
    _wait_for(lambda: attempts and dialogs._theme_saves._worker is None)
    dialogs.flush_theme_save()
    assert attempts == ["dark", "dark"]
    assert not dialogs._theme_saves._pending


def test_write_during_another_save_replays_latest_after_debounce(dialogs, monkeypatch):
    from krok_helper.global_settings import page

    started, release = Event(), Event()
    writes = []

    def write(changes):
        value = changes["ui_theme"]
        writes.append(value)
        if value == "dark":
            started.set()
            assert release.wait(3)

    monkeypatch.setattr(page, "write_appearance_settings", write)
    queue = dialogs._theme_saves
    queue.request("dark")
    try:
        _wait_for(started.is_set)
        queue.request("auto")
        queue.request("light")
        _wait_for(lambda: not queue._timer.isActive())
        assert writes == ["dark"]
    finally:
        release.set()
    _wait_for(lambda: not queue._pending)
    assert writes == ["dark", "light"]


def test_update_exit_flushes_choice_before_preview_timer(dialogs, monkeypatch):
    from types import SimpleNamespace
    from krok_helper.global_settings import page
    from krok_helper.gui_qt import KrokHelperQtApp

    calls = []
    monkeypatch.setattr(page, "write_appearance_settings", lambda changes: calls.append(changes["ui_theme"]))
    host = SimpleNamespace(
        _settings_dialogs=dialogs,
        _shutdown_audio_separation=lambda **_: True,
        _save_all_settings=lambda: calls.append("settings"),
    )
    dialogs._theme_saves.request("dark")
    KrokHelperQtApp._prepare_force_quit_for_update(host)
    dialogs.flush_theme_save()
    assert calls == ["dark", "settings"]


def test_appearance_choices_merge_and_restore_without_touching_other_fields(dialogs, monkeypatch):
    from krok_helper.global_settings import page
    from krok_helper import settings

    calls = []
    writer = page.write_appearance_settings

    def record(changes):
        calls.append(changes.copy())
        return writer(changes)

    monkeypatch.setattr(page, "write_appearance_settings", record)
    queue = dialogs._theme_saves
    queue.request("dark")
    queue.request("violet", field="ui_accent")
    queue.request("#e5aa32", field="ui_accent")
    _wait_for(lambda: not queue._pending)
    assert calls == [{"ui_theme": "dark", "ui_accent": "#e5aa32"}]
    saved = settings.load_app_settings()
    assert (saved.ui_theme, saved.ui_accent) == ("dark", "#e5aa32")

    settings.write_appearance_settings({"ui_theme": "light"})
    queue.request("blue", field="ui_accent")
    dialogs.flush_theme_save()
    saved = settings.load_app_settings()
    assert (saved.ui_theme, saved.ui_accent) == ("light", "blue")


def test_custom_accent_accept_cancel_and_reopen(dialogs, monkeypatch):
    from PyQt6.QtGui import QColor
    from krok_helper.global_settings import page
    from krok_helper import settings, theme_workbench as wb
    from krok_helper.updater.settings import UpdaterSettings

    calls = []
    monkeypatch.setattr(wb, "apply_appearance", lambda model: calls.append(model.ui_accent))
    monkeypatch.setattr(page, "ensure_updater_settings", lambda _: UpdaterSettings())
    shown = []
    monkeypatch.setattr(page.ModelessDialog, "exec", lambda dialog: shown.append(dialog) or 0)
    dialogs.open_global_settings()
    dialog = shown[-1]
    combo = dialog.findChild(page._AccentCombo)
    assert tuple(combo.itemData(i) for i in range(combo.count())) == settings.UI_ACCENTS
    choose = dialog.findChild(page.QPushButton, "WorkbenchCustomAccent")
    combo.setCurrentIndex(combo.findData("mint"))
    _wait_for(lambda: calls == ["mint"])
    from krok_helper.subtitle_render.frontend.properties import color_controls as colors

    opened = []
    choices = iter([None, "#225588", "#fe98a5"])

    def pick(picker):
        opened.append((picker, picker.currentColor().name(), picker.windowTitle(), picker._rgb_only))
        color = next(choices)
        if color is None:
            picker.setCurrentColor(QColor("#000000"))
            picker.reject()
        else:
            picker.setCurrentColor(QColor(color))
            picker.accept()
        return picker.result()

    monkeypatch.setattr(colors._ColorDialog, "exec", pick)
    choose.click()
    assert combo.currentData() == "mint"
    for value in ("#225588", "#fe98a5"):
        choose.click()
        assert combo.currentData() == value
        assert combo.count() == len(settings.UI_ACCENTS) + 1
    mint = wb.scheme_for_accent("mint").light.primary
    assert opened == [(colors._shared_color_dialog, key, "自选颜色", True)
                      for key in (mint, mint, "#225588")]
    assert colors._shared_color_dialog.windowHandle().transientParent() is None
    _wait_for(lambda: calls[-1] == "#fe98a5")
    assert "#000000" not in calls
    dialog.close()
    dialogs.flush_theme_save()
    loaded = settings.load_app_settings()
    assert loaded.ui_accent == "#fe98a5" and loaded.ui_theme == "auto"
    restored = page._AccentCombo(loaded.ui_accent, dialogs._host)
    assert restored.currentData() == "#fe98a5" and restored.currentText() == "#FE98A5"
