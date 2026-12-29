from __future__ import annotations

import importlib
import importlib.util
import os
from pathlib import Path
import subprocess
import sys

import pytest

from PyQt6.QtCore import QPoint, QSize, Qt
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication, QLabel, QWidget

from krok_helper.config import APP_VERSION, APP_WINDOW_TITLE


def test_startup_splash_module_exposes_window_class() -> None:
    spec = importlib.util.find_spec("krok_helper.startup_splash")

    assert spec is not None
    module = importlib.import_module("krok_helper.startup_splash")
    assert getattr(module, "StartupSplashWindow", None) is not None


def test_startup_splash_is_a_qt_widget() -> None:
    from krok_helper.startup_splash import StartupSplashWindow

    assert issubclass(StartupSplashWindow, QWidget)


def test_startup_splash_uses_compact_frameless_window() -> None:
    from krok_helper.startup_splash import StartupSplashWindow

    window = StartupSplashWindow()

    assert window.size() == QSize(400, 400)
    assert window.windowFlags() & Qt.WindowType.FramelessWindowHint
    assert not window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint


def test_startup_splash_displays_workbench_branding_and_start_image() -> None:
    from krok_helper.startup_splash import STARTUP_IMAGE_PATH, StartupSplashWindow

    window = StartupSplashWindow()
    title = window.findChild(QLabel, "startupTitle")
    status = window.findChild(QLabel, "startupStatus")

    assert title is not None
    assert title.text() == f"{APP_WINDOW_TITLE} · v{APP_VERSION}"
    assert status is not None
    assert status.text() == "正在加载..."
    assert STARTUP_IMAGE_PATH == Path(__file__).parents[1] / "krok_helper" / "assets" / "logo" / "start.jpg"
    assert window.background_path == STARTUP_IMAGE_PATH
    assert not window.background_pixmap.isNull()
    assert window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)


def test_startup_title_fits_inside_the_splash() -> None:
    from krok_helper.startup_splash import StartupSplashWindow

    window = StartupSplashWindow()
    window.show()
    QApplication.processEvents()
    title = window.findChild(QLabel, "startupTitle")

    assert title is not None
    assert title.fontMetrics().horizontalAdvance(title.text()) <= title.width()


def test_startup_screen_selector_is_available() -> None:
    module = importlib.import_module("krok_helper.startup_splash")

    assert getattr(module, "select_startup_screen", None) is not None


def test_startup_screen_selector_prefers_screen_under_cursor(monkeypatch) -> None:
    from krok_helper.startup_splash import select_startup_screen

    cursor_position = QPoint(1800, 240)
    cursor_screen = object()
    primary_screen = object()
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: cursor_position))
    monkeypatch.setattr(
        QApplication,
        "screenAt",
        staticmethod(lambda position: cursor_screen if position == cursor_position else None),
    )
    monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(lambda: primary_screen))

    assert select_startup_screen() is cursor_screen


def test_cli_import_does_not_eagerly_load_main_window_module() -> None:
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import krok_helper.cli; "
                "print('krok_helper.gui_qt' in sys.modules)"
            ),
        ],
        cwd=Path(__file__).parents[1],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    assert result.stdout.strip().splitlines()[-1] == "False"


def test_render_startup_defers_sug_import_service_until_kra_read(tmp_path) -> None:
    # Other tests import the timing editor during collection. Only a fresh
    # process exercises a direct jump from the download page to rendering.
    path = tmp_path / "first.kra"
    path.write_text("[00:01.00]<00:01.00>A<00:02.00>B<00:03.00>", encoding="utf-8")
    script = """
import sys
from concurrent.futures import ThreadPoolExecutor
from krok_helper.subtitle_render import preload_subtitle_dependencies
list(preload_subtitle_dependencies())
from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow
from krok_helper.subtitle_render.sources.loader import SubtitleSourceLoader
assert "strange_uta_game.backend.application.project_import_service" not in sys.modules
with ThreadPoolExecutor(max_workers=1) as pool:
    track = pool.submit(SubtitleSourceLoader.load_file, sys.argv[1]).result()
assert [char.start_ms for char in track.lines[0].chars] == [1000, 2000]
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(path)],
        cwd=Path(__file__).parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_startup_splash_set_progress_updates_status_text_and_shows_bar() -> None:
    from krok_helper.startup_splash import StartupSplashWindow

    window = StartupSplashWindow()
    assert window.progress_bar.isHidden()

    window.set_progress(42, "正在加载波形对齐模块")

    assert window.status_label.text() == "正在加载波形对齐模块... (42.0%)"
    assert not window.progress_bar.isHidden()


def test_startup_splash_set_progress_clamps_percent_into_range() -> None:
    from krok_helper.startup_splash import StartupSplashWindow

    window = StartupSplashWindow()
    window.set_progress(-5, "正在加载")

    assert window.status_label.text().endswith("(0.0%)")

    window.set_progress(120)

    assert window.status_label.text().endswith("(100.0%)")


def test_startup_splash_set_progress_never_regresses_display() -> None:
    """进度只增不减：回调回撤时保持当前显示值。"""
    from krok_helper.startup_splash import StartupSplashWindow

    window = StartupSplashWindow()
    window.set_progress(58, "正在加载")
    window.set_progress(10)

    assert window.status_label.text().endswith("(58.0%)")


def test_startup_splash_set_progress_without_stage_keeps_previous_stage() -> None:
    from krok_helper.startup_splash import StartupSplashWindow

    window = StartupSplashWindow()
    window.set_progress(30, "正在加载歌词打轴模块")
    window.set_progress(60)

    assert window.status_label.text() == "正在加载歌词打轴模块... (60.0%)"


def test_startup_splash_percent_creeps_forward_between_milestones() -> None:
    """里程碑之间数字以随机步长持续爬行，状态行带一位小数。"""
    import re

    from krok_helper.startup_splash import StartupSplashWindow

    window = StartupSplashWindow()
    window.set_progress(58, "正在加载歌词打轴模块")

    values = [window.progress_bar.value]
    for _ in range(40):
        window._creep_tick()
        values.append(window.progress_bar.value)

    assert values == sorted(values), f"爬行必须只增不减：{values}"
    assert values[-1] > values[0]
    # 爬行余量：最多超过最近锚点 _CREEP_HEADROOM。
    assert values[-1] <= 58 + window._CREEP_HEADROOM + 1e-6
    assert re.fullmatch(r"正在加载歌词打轴模块\.\.\. \(\d+\.\d%\)", window.status_label.text())


def test_startup_splash_creep_catches_up_after_blocked_time(monkeypatch) -> None:
    """主线程阻塞后恢复时，一次 tick 按墙钟补齐欠下的步数。"""
    from krok_helper import startup_splash
    from krok_helper.startup_splash import StartupSplashWindow

    monkeypatch.setattr(
        startup_splash.random, "uniform", lambda low, high: (low + high) / 2
    )
    clock = {"now": 0.0}
    monkeypatch.setattr(startup_splash.time, "monotonic", lambda: clock["now"])

    window = StartupSplashWindow()
    window.set_progress(58, "正在加载歌词打轴模块")

    clock["now"] = 3.0  # 模拟主线程被阻塞 3 秒
    window._creep_tick()

    value = window.progress_bar.value
    assert value > 60.0, f"应补偿约 30 个步长，而不是单步：{value}"
    assert value <= 58 + window._CREEP_HEADROOM + 1e-6


def test_startup_splash_creep_respects_ceiling_and_stops_at_completion(monkeypatch) -> None:
    from krok_helper import startup_splash
    from krok_helper.startup_splash import StartupSplashWindow

    # 固定步长取区间中点，保证 500 tick 后的渐近位置是确定值。
    monkeypatch.setattr(
        startup_splash.random, "uniform", lambda low, high: (low + high) / 2
    )

    window = StartupSplashWindow()
    window.set_progress(96, "正在加载")
    for _ in range(500):
        window._creep_tick()

    assert 96.0 < window.progress_bar.value <= window._CREEP_CEILING + 1e-6

    window.set_progress(100, "启动完成")
    assert not window._creep_timer.isActive()


def test_startup_splash_anchor_below_current_display_keeps_display() -> None:
    """爬行已超过新锚点时进度不回退，只切换阶段文案。"""
    from krok_helper.startup_splash import StartupSplashWindow

    window = StartupSplashWindow()
    window.set_progress(58, "正在加载歌词打轴模块")
    window._display(63.0)

    window.set_progress(60, "正在调整")

    assert window.progress_bar.value >= 63.0
    assert window.status_label.text().startswith("正在调整... (6")


def test_workbench_construction_reports_startup_progress(monkeypatch, tmp_path: Path) -> None:
    """构造期间逐模块上报进度（cli.run_gui 注入的 splash 回调契约）。"""
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path))
    monkeypatch.delenv("KARAOKE_STUDIO_SETTINGS_APP_NAME", raising=False)

    from krok_helper import gui_qt

    app = QApplication.instance() or QApplication([])
    events: list[tuple[int, str]] = []
    window = gui_qt.KrokHelperQtApp(
        startup_progress=lambda pct, stage: events.append((pct, stage))
    )
    try:
        assert events, "构造期间没有任何启动进度上报"
        percents = [pct for pct, _ in events]
        assert percents == sorted(percents), f"进度百分比必须单调递增：{events}"
        # 100% 由外壳在主窗口 show 之后报告，构造期不应提前打满。
        assert percents[-1] < 100
        stages = "".join(stage for _, stage in events)
        for module in (
            "视频下载",
            "波形对齐",
            "音频处理",
            "歌词检索",
            "歌词打轴",
            "字幕渲染",
            "Hi-Res",
        ):
            assert module in stages, f"缺少模块「{module}」的加载上报：{events}"
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native sibling/input regression")
def test_workbench_color_dialog_keeps_native_input_after_repeated_opens(tmp_path: Path) -> None:
    """Use native Windows messages; direct QTest delivery misses covered HWNDs."""
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "windows"
    env["KARAOKE_STUDIO_SETTINGS_DIR"] = str(tmp_path)
    script = r'''
import ctypes
import faulthandler
import sys
import time
faulthandler.enable()
from PyQt6 import sip
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QWidget
from krok_helper.subtitle_render.frontend.preview.quick_graphics_api import select_quick_graphics_api
select_quick_graphics_api()
from krok_helper.gui_qt import KrokHelperQtApp
from krok_helper.subtitle_render.frontend.properties import color_controls as colors

app = QApplication([])
app.setAttribute(Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings, False)
host = KrokHelperQtApp()
host.show()
app.processEvents()
sys.excepthook = sys.__excepthook__
print('HOST_READY', flush=True)
assert app.testAttribute(Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings)
# Native video/SUG descendants may legitimately require native ancestors.
# The regression is promotion of their unrelated, previously alien siblings.
protected = tuple(w for w in host.findChildren(QWidget)
                  if not w.testAttribute(Qt.WidgetAttribute.WA_NativeWindow))
assert protected
ticks = []
errors = []
heartbeat = QTimer()
heartbeat.timeout.connect(lambda: ticks.append(time.monotonic()))
heartbeat.start(40)
user32 = ctypes.WinDLL('user32', use_last_error=True)
user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]

for index, accept in enumerate((False, True, False)):
    def interact(index=index, accept=accept):
        print('NATIVE_CLICK', index, flush=True)
        d = colors._shared_color_dialog
        d._native_probe_index = index
        if any(not sip.isdeleted(w) and w.testAttribute(Qt.WidgetAttribute.WA_NativeWindow) for w in protected):
            errors.append('opening the color dialog promoted host siblings')
        if app.activeModalWidget() is not None:
            errors.append('host input became modal')
        d.setCurrentColor(QColor('#13579B'))
        print('COLOR_SET', index, flush=True)
        button = d._ok_button if accept else d._cancel_button
        point = button.mapTo(d, button.rect().center())
        dpr = d.devicePixelRatioF()
        x, y = round(point.x() * dpr), round(point.y() * dpr)
        hwnd = int(d.winId())
        user32.PostMessageW(hwnd, 0x0201, 1, (y << 16) | x)
        user32.PostMessageW(hwnd, 0x0202, 0, (y << 16) | x)
        print('CLICK_POSTED', index, flush=True)
        def rescue():
            if d.isVisible() and d._native_probe_index == index:
                errors.append('native color-dialog click was not delivered')
                d.reject()
        QTimer.singleShot(1000, rescue)
    QTimer.singleShot(12000 if index == 0 else 100, interact)
    selected = colors._select_color(QColor('#ABCDEF'), host.subtitle_render_page._property_panel, 'color input regression')
    print('COLOR_RETURNED', index, selected.isValid(), flush=True)
    assert selected.isValid() == accept, errors
    if accept:
        assert selected.name().upper() == '#13579B'
    assert all(sip.isdeleted(w) or not w.testAttribute(Qt.WidgetAttribute.WA_NativeWindow) for w in protected)
heartbeat.stop()
assert len(ticks) > 100, len(ticks)
assert max(b-a for a,b in zip(ticks,ticks[1:])) < 2
assert not errors, errors
host.close()
host.deleteLater()
app.processEvents()
print('NATIVE_COLOR_INPUT_OK')
'''
    log_path = tmp_path / "native-color-input.log"
    with log_path.open("w", encoding="utf-8") as log:
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=Path(__file__).parents[1], env=env,
            stdout=log, stderr=subprocess.STDOUT, timeout=100,
        )
    output = log_path.read_text(encoding="utf-8", errors="replace")
    assert result.returncode == 0, output
    assert "NATIVE_COLOR_INPUT_OK" in output


@pytest.mark.parametrize(
    ("script_path", "packaged_start_image"),
    [
        ("scripts/build_windows.bat", r"krok_helper\assets\logo\start.jpg"),
        ("scripts/build_macos.command", "krok_helper/assets/logo/start.jpg"),
    ],
)
def test_packaged_app_requires_start_image(
    script_path: str,
    packaged_start_image: str,
) -> None:
    script = (Path(__file__).parents[1] / script_path).read_text(encoding="utf-8")

    assert packaged_start_image in script


def test_page_slide_retargets_visible_frame_and_yields_to_input(monkeypatch, qtbot):
    from PyQt6.QtWidgets import QPushButton, QStackedWidget, QVBoxLayout
    from krok_helper import ui_motion

    monkeypatch.setattr(ui_motion, "can_animate", lambda w: w.isVisible())
    container = QWidget()
    qtbot.addWidget(container)
    container.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    layout = QVBoxLayout(container)
    layout.setContentsMargins(24, 0, 24, 16)
    stack = QStackedWidget()
    layout.addWidget(stack)
    first, second = QPushButton("A"), QPushButton("B")
    stack.addWidget(first)
    stack.addWidget(second)
    slide = ui_motion.PageTransition(stack)
    container.resize(640, 360)
    container.show()

    def switch(page, margin):
        outgoing = slide.capture(page)
        layout.setContentsMargins(margin, 0, margin, 16)
        stack.setCurrentWidget(page)
        slide.play(outgoing)

    switch(second, 0)
    assert stack.width() == container.width()
    slide.motion.setCurrentTime(80)
    visible = slide.grab().toImage()
    switch(first, 24)
    assert stack.width() == container.width() - 48
    assert slide.grab().toImage() == visible
    with qtbot.waitSignal(first.clicked):
        qtbot.mouseClick(first, Qt.MouseButton.LeftButton)
    assert slide.isHidden()
    switch(second, 0)
    container.resize(660, 360)
    assert slide.isHidden() and slide._old.isNull() and slide._new.isNull()


def test_workflow_slide_keeps_live_pages_stationary(monkeypatch, tmp_path, qtbot):
    from krok_helper import gui_qt as gui, ui_motion

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path))
    monkeypatch.setattr(ui_motion, "can_animate", lambda w: w.isVisible())
    window = gui.KrokHelperQtApp()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    try:
        window.show()
        transition = window._page_transition
        assert transition.isHidden()
        container = window.page_stack.parentWidget()
        previous_index = window.page_stack.currentIndex()
        for module in (gui.WORKFLOW_LYRICS_SEARCH, gui.WORKFLOW_LYRICS_TIMING,
                       gui.WORKFLOW_SUBTITLE_RENDER, gui.WORKFLOW_WAVEFORM_ALIGN,
                       gui.WORKFLOW_HIRES_MIX, gui.WORKFLOW_VIDEO_DOWNLOAD):
            window._show_module(module)
            current = window.page_stack.currentWidget()
            assert current is window.module_pages[module]
            assert current.graphicsEffect() is None
            index = window.page_stack.currentIndex()
            assert transition.isVisible()
            assert transition._direction == (1 if index > previous_index else -1)
            assert transition.geometry() == container.rect()
            assert transition._old.size() == transition._new.size()
            assert not transition._new.isNull()
            previous_index = index
            rect = current.geometry()
            transition.motion.setCurrentTime(90)
            assert current.geometry() == rect
        qtbot.waitUntil(transition.isHidden)
        assert transition._old.isNull() and transition._new.isNull()
        window._show_module(gui.WORKFLOW_VIDEO_DOWNLOAD)
        assert transition.isHidden()
        window._loading_bar = QWidget(window.page_stack)
        window._loading_bar.show()
        monkeypatch.setattr(container, "grab", lambda: pytest.fail("cold navigation"))
        window._show_module(gui.WORKFLOW_LYRICS_SEARCH)
        assert transition.isHidden()
        window._loading_bar.hide()
        monkeypatch.setattr(ui_motion, "can_animate", lambda w: False)
        monkeypatch.setattr(container, "grab", lambda: pytest.fail("motion disabled"))
        window._show_module(gui.WORKFLOW_VIDEO_DOWNLOAD)
        assert transition.isHidden()
    finally:
        window.close()
        window.deleteLater()


def _advance_loading_step(loader):
    # Drive the same readiness boundary without spinning the Qt event loop.
    for work in loader.waiting.values():
        work.result(timeout=15)
    loader._tick()


def test_deferred_workbench_keeps_selection_and_reuses_pages(monkeypatch, tmp_path):
    from krok_helper import gui_qt as gui
    from krok_helper.settings import load_app_settings, save_app_settings
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow
    from strange_uta_game.frontend.main_window import MainWindow as TimingWindow

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path))
    settings = load_app_settings()
    settings.align_output_dir_mode = "custom"
    settings.align_output_custom_dir = str(tmp_path)
    settings.lyrics_language = "translation"
    settings.show_bilibili_publish = False
    save_app_settings(settings)
    app = QApplication.instance() or QApplication([])
    opened = []
    monkeypatch.setattr(SubtitleRenderWindow, "open_initial_project",
                        lambda page, path: opened.append((page, path)))
    monkeypatch.setattr(TimingWindow, "open_initial_project",
                        lambda page, path: opened.append((page, Path(path))))
    window = gui.KrokHelperQtApp(defer_pages=True)
    loader = window._page_loader

    def finish_request():
        for _ in range(180):
            if not loader.pending and loader.target is None:
                return
            _advance_loading_step(loader)
        pytest.fail("page construction never completed")

    try:
        assert list(window.module_pages) == [gui.WORKFLOW_VIDEO_DOWNLOAD]
        window._save_all_settings()
        assert load_app_settings().lyrics_language == "translation"
        assert load_app_settings().align_output_custom_dir == str(tmp_path)
        # A click should acknowledge the request before constructing anything.
        window._handle_workflow_step_clicked(4)
        assert not window._loading_bar.isHidden()
        assert not hasattr(window, "subtitle_render_page")
        _advance_loading_step(loader)
        window._handle_workflow_step_clicked(2)
        finish_request()
        assert window.active_module == gui.WORKFLOW_LYRICS_SEARCH
        assert window._loading_bar.isHidden()
        assert not hasattr(window, "subtitle_render_page")
        lyrics = window.lyrics_page
        assert not lyrics._restoring_preferences
        window._show_module(gui.WORKFLOW_BILIBILI_PUBLISH)
        assert loader.target is None
        assert not hasattr(window, "publish_page")

        project = tmp_path / "test.yurika"
        project.touch()
        window.open_project_file(project)
        assert not window.workflow_reset_button.isEnabled()
        # The queued handoff and project open share the in-flight constructor.
        delivered = []
        window.when_subtitle_ready(lambda: delivered.append(window.subtitle_render_page))
        finish_request()
        subtitle = window.subtitle_render_page
        assert window.workflow_reset_button.isEnabled()
        assert opened == [(subtitle, project)]
        assert delivered == [subtitle]
        assert window.active_module == gui.WORKFLOW_SUBTITLE_RENDER
        assert subtitle._property_panel._stack.count() == 7
        assert not hasattr(subtitle._property_panel, "_effect_board")
        assert not hasattr(subtitle._property_panel, "_font_combo")
        assert not hasattr(subtitle._property_panel, "_layout_combo")
        with monkeypatch.context() as patch:
            patch.setattr(window, "isVisible", lambda: True)
            patch.setattr(subtitle._transport_bar, "is_playing", lambda: True)
            assert not window._can_prewarm(gui.WORKFLOW_SUBTITLE_RENDER, 10)
            patch.setattr(subtitle._transport_bar, "is_playing", lambda: False)
            with monkeypatch.context() as io:
                io.setattr(subtitle, "_io_scope", object())
                assert not window._can_prewarm(gui.WORKFLOW_SUBTITLE_RENDER, 10)
            assert not window._can_prewarm(gui.WORKFLOW_SUBTITLE_RENDER, 0.1)
            assert not window._can_prewarm(gui.WORKFLOW_HIRES_MIX, 10)
            loader.last_input -= 10
            for _ in range(90):
                if gui.WORKFLOW_SUBTITLE_RENDER not in loader._idle_controls:
                    break
                _advance_loading_step(loader)
        assert not subtitle._property_panel._pending_pages
        assert subtitle._property_panel._font_combo is not None
        assert subtitle._property_panel._effect_board is not None
        assert subtitle._property_panel.currentIndex() == 0
        assert not subtitle.project_state().dirty

        timing_path = tmp_path / "test.sug"
        timing_path.touch()
        window.open_project_file(timing_path)
        finish_request()
        assert opened[-1] == (window.lyrics_timing_page, timing_path)
        assert window.active_module == gui.WORKFLOW_LYRICS_TIMING
        service = window.lyrics_timing_page._timing_service
        monkeypatch.setattr(window, "isVisible", lambda: True)
        monkeypatch.setattr(service, "is_playing", lambda: True)
        assert not window._can_prewarm(gui.WORKFLOW_HIRES_MIX, 10)
        monkeypatch.setattr(service, "is_playing", lambda: False)
        assert window._can_prewarm(gui.WORKFLOW_HIRES_MIX, 10)
        assert not window._can_prewarm(gui.WORKFLOW_HIRES_MIX, 0.1)
        monkeypatch.setattr(window, "isVisible", lambda: False)
        assert not hasattr(window, "align_page")
        assert not hasattr(window, "audio_merge_page")
        separation = window.audio_separation_page
        assert window._ai_timing_host.open_separation_page()
        finish_request()
        assert window.active_module == gui.WORKFLOW_WAVEFORM_ALIGN
        assert window.audio_separation_page is separation
        assert window._ai_timing_host._backend is separation.backend
        assert window.align_page.output_dir_settings() == ("custom", str(tmp_path))
        assert window.page_stack.indexOf(lyrics) < window.page_stack.indexOf(subtitle)
        for _ in range(2):
            window._show_module(gui.WORKFLOW_LYRICS_SEARCH)
            assert window.page_stack.currentWidget() is lyrics
            window._show_module(gui.WORKFLOW_SUBTITLE_RENDER)
            assert window.page_stack.currentWidget() is subtitle
        assert not loader.steps
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
    assert loader.closed


def test_navigation_can_leave_an_unfinished_worker_and_cancel_it(monkeypatch, tmp_path):
    from concurrent.futures import Future
    from krok_helper import gui_qt as gui

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    window = gui.KrokHelperQtApp(defer_pages=True)
    loader = window._page_loader
    work = Future()
    resumed = []

    def prepare():
        yield work
        resumed.append(True)

    loader.builders[gui.WORKFLOW_SUBTITLE_RENDER] = prepare
    loader.navigate(gui.WORKFLOW_SUBTITLE_RENDER)
    loader._tick()
    loader._tick()
    assert not resumed
    loader.navigate(gui.WORKFLOW_LYRICS_SEARCH)
    loader._tick()
    loader._tick()
    assert window.active_module == gui.WORKFLOW_LYRICS_SEARCH
    assert window.close()
    assert work.cancelled()
    assert not resumed and not loader.waiting
    window.deleteLater()
    app.processEvents()


def test_close_during_timing_construction_releases_partial_editor(monkeypatch, tmp_path):
    from krok_helper import gui_qt as gui
    from strange_uta_game.frontend.editor.timing_interface import EditorInterface

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    window = gui.KrokHelperQtApp(defer_pages=True)
    loader = window._page_loader
    created, released = [], []
    original_init = EditorInterface.__init__
    original_release = EditorInterface.release_resources

    def init(editor, *args, **kwargs):
        original_init(editor, *args, **kwargs)
        created.append(editor)

    def release(editor):
        released.append(editor)
        original_release(editor)

    monkeypatch.setattr(EditorInterface, "__init__", init)
    monkeypatch.setattr(EditorInterface, "release_resources", release)
    loader.navigate(gui.WORKFLOW_LYRICS_TIMING)
    for _ in range(30):
        _advance_loading_step(loader)
        if created:
            break
    assert created and not hasattr(window, "lyrics_timing_page")
    assert window.close()
    assert released == created
    assert not loader.steps
    window.deleteLater()
    app.processEvents()


def test_close_during_subtitle_prewarm_cancels_remaining_work(monkeypatch, tmp_path):
    from krok_helper import gui_qt as gui
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    window = gui.KrokHelperQtApp(defer_pages=True)
    loader = window._page_loader
    calls = []
    window.when_subtitle_ready(lambda: calls.append("handoff"))
    for _ in range(100):
        _advance_loading_step(loader)
        building = window.page_stack.findChild(SubtitleRenderWindow)
        if building is not None:
            break
    assert building is not None
    assert not hasattr(window, "subtitle_render_page")
    _advance_loading_step(loader)
    assert window.close()
    assert building._host_exit_shutdown
    assert not loader.timer.isActive()
    assert not loader.steps
    _advance_loading_step(loader)
    assert not calls
    window.deleteLater()
    app.processEvents()


def test_timing_recovery_preflight_covers_editor_locations(monkeypatch, tmp_path):
    from krok_helper.sug_compat import may_have_timing_recovery
    from strange_uta_game import app_dirs
    from strange_uta_game.frontend.project_store import ProjectStore
    from strange_uta_game.frontend.settings.app_settings import AppSettings

    custom, default, cache, legacy = (tmp_path / name for name in ("custom", "default", "cache", "old"))
    auto_save = {"backup_dir": str(custom), "legacy_temp_dirs": [str(legacy)]}
    monkeypatch.setattr(app_dirs, "backup_dir", lambda path: Path(path))
    monkeypatch.setattr(app_dirs, "default_backup_dir", lambda: default)
    monkeypatch.setattr(app_dirs, "cache_dir", lambda: cache)
    monkeypatch.setattr(AppSettings, "get", lambda self, key, fallback=None:
                        auto_save.get(key.removeprefix("auto_save."), fallback))
    settings = {"auto_save": auto_save}
    assert not may_have_timing_recovery(settings)
    for path in (custom / ".temp", default / ".temp", cache, legacy):
        path.mkdir(parents=True)
        snapshot = path / ".untitled.sug.temp"
        snapshot.touch()
        assert ProjectStore.has_crash_recovery()
        assert may_have_timing_recovery(settings)
        snapshot.unlink()
    assert not may_have_timing_recovery(settings)


def test_loader_pauses_on_input_and_retries_failed_page():
    from types import SimpleNamespace
    from PyQt6.QtTest import QTest
    from krok_helper.workflow_loading import WorkflowLoader

    app = QApplication.instance() or QApplication([])
    host = QWidget()
    host.module_pages = {}
    host.workflow_stepper = SimpleNamespace(isStepVisible=lambda key: True)
    host._can_prewarm = lambda key, idle: idle > 1
    feedback, visits, errors, attempts = [], [], [], []
    host._indicate_loading = feedback.append
    host._show_module = visits.append
    host._page_load_error = errors.append

    def build():
        attempts.append(1)
        yield
        if len(attempts) == 1:
            raise ValueError("test")
        host.module_pages["page"] = QWidget(host)

    loader = WorkflowLoader(host, {"page": build})
    try:
        loader.last_input -= 10
        QTest.keyClick(host, Qt.Key.Key_A)
        loader._tick()
        assert not attempts
        loader.last_input -= 10
        loader._tick()
        assert attempts == [1]
        loader.navigate("page")
        loader._tick()
        assert len(errors) == 1 and feedback[-1] is None and not visits
        loader.navigate("page")
        loader._tick()
        loader._tick()
        assert visits == ["page"] and not loader.failed
    finally:
        loader.stop()
        host.deleteLater()
        app.processEvents()


def test_media_handoffs_to_unbuilt_pages_preserve_cards_and_navigation(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from krok_helper import gui_qt as gui
    from krok_helper.bilibili_publish.page import BilibiliPublishPage
    from krok_helper.settings import load_app_settings
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    settings = load_app_settings()
    settings.show_bilibili_publish = True
    # The source dialog has finished before the deferred delivery. Keep
    # the real destination pages, substituting only media and network I/O.
    received = []
    monkeypatch.setattr(SubtitleRenderWindow, "load_video",
                        lambda page, path: received.append((page, path)) or object())
    monkeypatch.setattr(BilibiliPublishPage, "_run", lambda *a, **k: None)
    window = gui.KrokHelperQtApp(defer_pages=True, startup_settings=settings)
    monkeypatch.setattr(window, "_notify_handoff", lambda *a: None)
    loader = window._page_loader
    video, source, off1, off2, on, off = [
        tmp_path / name for name in ("背景.mp4", "原唱.wav", "伴奏1.wav", "伴奏2.wav", "on.mkv", "off.mkv")
    ]
    for path in (video, source, off1, off2, on, off):
        path.touch()

    try:
        loader.ensure(gui.WORKFLOW_WAVEFORM_ALIGN)
        window._show_module(gui.WORKFLOW_WAVEFORM_ALIGN)
        align = window.align_page
        assert not hasattr(window, "hires_page")
        assert not hasattr(window, "subtitle_render_page")

        align._alignment_handoff_dialog = SimpleNamespace(selections=lambda: (True, True))
        align._alignment_handoff_payload = (True, video, None, source)
        align._apply_alignment_handoff()
        align._clear_alignment_handoff_dialog(0)
        assert window.workflow_stepper.currentIndex() == 1
        assert not received
        hires = window.hires_page
        assert hires.on_vocal_zone.path == source
        assert window.accept_separated_accompaniment([off1]) == [off1]
        assert window.accept_separated_accompaniment([off1, off2]) == [off2]
        assert window.accept_source_as_on_vocal(source)
        assert not window.accept_source_as_on_vocal(tmp_path / "missing.wav")

        # A navigation click can cancel prewarming, never an accepted handoff.
        window._show_module(gui.WORKFLOW_VIDEO_DOWNLOAD)
        for _ in range(180):
            if not loader.pending:
                break
            _advance_loading_step(loader)
        assert received == [(window.subtitle_render_page, video)]
        assert window.active_module == gui.WORKFLOW_VIDEO_DOWNLOAD
        assert window.workflow_stepper.currentIndex() == 0

        window.accept_subtitle_video(
            video, pre_roll_ms=1200, post_roll_ms=800,
            pre_roll_audio_path=str(off1), post_roll_audio_path=str(off2),
        )
        assert window.page_stack.currentWidget() is hires
        assert hires.video_zone.path == video
        assert hires.on_vocal_zone.path == source
        assert hires.off_vocal_zone.paths == [off1, off2]
        assert (hires.pre_roll_edit.text(), hires.post_roll_edit.text()) == ("1.200", "0.800")
        assert (hires._pre_roll_audio_path, hires._post_roll_audio_path) == (off1, off2)
        assert not hasattr(window, "publish_page")
        assert window.accept_publish_videos([on, off]) == 2
        assert window.page_stack.currentWidget() is window.publish_page
        assert [part.path for part in window.publish_page._parts] == [on, off]
        assert window.publish_page.lossless_switch.isChecked()
        window.publish_page.title_edit.setText("保留草稿标题")
        assert window.accept_publish_videos([video], hires=False) == 1
        assert [part.path for part in window.publish_page._parts] == [video]
        assert not window.publish_page.lossless_switch.isChecked()
        assert window.publish_page.title_edit.text() == "保留草稿标题"
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_idle_control_warmup_yields_to_handoffs_and_closes_with_loader():
    from types import SimpleNamespace
    from krok_helper.workflow_loading import WorkflowLoader

    app = QApplication.instance() or QApplication([])
    host = QWidget()
    host.module_pages = {"page": QWidget(host)}
    host.workflow_stepper = SimpleNamespace(isStepVisible=lambda key: True)
    host._can_prewarm = lambda key, idle: idle > 1
    host._indicate_loading = lambda module: None
    calls = []

    def controls():
        try:
            calls.append("warm")
            yield
            calls.append("unexpected")
        finally:
            calls.append("closed")

    loader = WorkflowLoader(host, {})
    try:
        loader.prepare_controls_when_idle("page", controls())
        loader._tick()
        assert not calls
        loader.last_input -= 10
        loader._tick()
        loader.request("page", lambda: calls.append("handoff"))
        loader._tick()
        assert calls == ["warm", "handoff"]
    finally:
        loader.stop()
        host.deleteLater()
        app.processEvents()
    assert calls == ["warm", "handoff", "closed"]
