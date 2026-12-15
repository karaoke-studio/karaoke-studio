"""波形对齐页与外壳之间的边界。

五个页面里最后一个对象化的，也是最大的一个（81 方法 / 140+ 属性）。和前四个
一样，边界不再是"清单描述现状"，而是真的封闭：能碰到的外部东西只有构造时
注入的 ``_host``，能提供什么由 :class:`~krok_helper.alignment.page.AlignmentHost`
说了算。
"""

from __future__ import annotations

import ast
import pathlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication, QWidget
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QNativeGestureEvent, QPointingDevice, QWheelEvent

from krok_helper.alignment.page import AlignmentHost, AlignmentPage
from krok_helper.settings import AppSettings
from krok_helper.audio_alignment import WaveformData

PAGE = pathlib.Path(__file__).resolve().parents[1] / "krok_helper" / "alignment" / "page.py"


def _fake_host(calls: list) -> SimpleNamespace:
    return SimpleNamespace(
        settings=AppSettings(),
        active_module="waveform_align",
        track_background_task=lambda task: task,
        resolve_ffmpeg_dir=lambda: None,
        build_media_info=lambda path, label: f"{label}: {path.name if path else '时长未知'}",
        set_panel_enabled=lambda panel, enabled: (
            calls.append(("panel", enabled)),
            [w.setEnabled(enabled) for w in panel.findChildren(QWidget)],
        ),
        focused_widget_is_text_input=lambda: False,
        notify_handoff=lambda title, content: calls.append(("toast", title)),
        open_settings_window=lambda context: calls.append(("settings", context)),
        set_on_vocal_path=lambda path: calls.append(("vocal", path)),
        when_subtitle_ready=lambda action: action(),
        set_subtitle_background_video=lambda path: (calls.append(("background", path)), True)[1],
    )


@pytest.fixture
def page():
    QApplication.instance() or QApplication([])
    calls: list = []
    widget = AlignmentPage(host=_fake_host(calls))
    yield widget, calls
    widget.deleteLater()


def test_the_page_reaches_outside_only_through_the_host() -> None:
    tree = ast.parse(PAGE.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "AlignmentPage")
    own = {n.name for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    own |= {t.id for n in cls.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}

    assigned: set[str] = set()
    read: set[str] = set()
    for node in ast.walk(cls):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self":
            (assigned if isinstance(node.ctx, ast.Store) else read).add(node.attr)
        # ``getattr(self, "xxx", None)`` 也是摸自己 —— 名字藏在字符串里，上面那条
        # 看不见。对齐页曾这样去拿主窗口的 ``subtitle_render_page``：搬出 gui_qt
        # 之后永远拿到 ``None``，转交静默失灵，扫描却是绿的。
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "self"
            and len(node.args) > 1
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
        ):
            read.add(node.args[1].value)

    inherited = {name for name in read if hasattr(QWidget, name)}
    outside = read - own - assigned - inherited

    assert not outside, "页面绕过 _host 摸了外部成员：" + "、".join(sorted(outside))


def test_a_fake_host_satisfies_the_contract() -> None:
    assert isinstance(_fake_host([]), AlignmentHost)


def test_the_page_builds_without_the_main_window(page) -> None:
    """五个页面里最后一个 —— 现在整个工作台没有一页需要主窗口才能立起来。"""
    widget, _ = page

    assert widget.align_video_zone is not None
    assert widget.waveform_view is not None
    assert widget.running_tasks() == []
    assert not widget.is_busy()


def test_target_switch_resets_once_and_dragging_preserves_mode_styles(page, monkeypatch):
    widget, _ = page
    wave = widget.waveform_view
    sample = WaveformData(path=Path("test.wav"), duration=20, peaks_per_second=1, peaks=[.5] * 20)
    wave.set_waveforms(video_waveform=sample, audio_waveform=sample)
    widget._refresh_align_target_ui()
    offsets = []
    wave.offsetChanged.connect(offsets.append)
    styles = []
    apply_styles = widget._apply_alignment_mode_styles

    def record_styles():
        styles.append(wave.target_track)
        apply_styles()

    monkeypatch.setattr(widget, "_apply_alignment_mode_styles", record_styles)
    for button in (widget.align_target_audio_button, widget.align_target_video_button):
        offsets.clear()
        styles.clear()
        button.click()
        assert button.isChecked()
        assert offsets == [0.0]
        initial = widget.align_offset_label.text()
        wave.set_offset(1.25)
        assert widget.align_offset_label.text() != initial
        assert styles == [wave.target_track]


@pytest.mark.parametrize("width", [960, 1400])
def test_export_bar_stays_between_waveform_and_log(page, width, qtbot):
    widget, _ = page
    widget.resize(width, 820)
    widget.show()
    QApplication.processEvents()
    assert widget.align_log_toggle_button.isEnabled()
    assert widget.align_log.isVisible()
    widget.align_log.setPlainText("test")
    widget.align_clear_log_button.click()
    assert not widget.align_log.toPlainText()

    wave = widget.waveform_view
    sample = WaveformData(path=Path("test.mp4"), duration=20, peaks_per_second=1, peaks=[.5] * 20,
                          video_width=1920, video_height=1080, video_fps=23.976, video_codec="h264")
    wave.set_waveforms(video_waveform=sample, audio_waveform=sample)
    widget._refresh_align_target_ui()
    # The control body posts a second layout request after the tracks appear.
    QApplication.processEvents()
    QApplication.processEvents()
    wave.set_zoom(90)
    wave.set_playhead(5)
    widget.align_log.setPlainText("test")
    log = widget.align_log_panel
    card = widget.align_waveform_card
    export = widget.align_export_card
    assert log.x() == export.x() == card.x()
    assert log.width() == export.width() == card.width()
    assert card.geometry().bottom() < export.y() < export.geometry().bottom() < log.y()
    assert export.geometry().right() < widget.align_control_panel.x()
    duration = widget.align_export_duration_label
    original = widget.align_export_origin_label
    spec = widget.align_export_spec_label
    assert duration.geometry().right() < original.x()
    assert spec.isVisible() and spec.y() > duration.geometry().bottom()
    actions = (widget.align_open_output_button, widget.align_stop_export_button, widget.align_mode_export_button)
    for left, right in zip(actions, actions[1:]):
        assert left.geometry().right() < right.x()
    if width == 1400:
        assert actions[0].x() > spec.geometry().right()
    else:
        assert actions[0].y() > spec.geometry().bottom()
    export_rect = export.geometry()
    height = wave.height()
    assert height <= 300

    with qtbot.waitSignal(widget.align_log_container.settled):
        widget.align_log_toggle_button.click()
    QApplication.processEvents()
    assert not widget.align_log.isVisible()
    assert not widget.align_clear_log_button.isVisible()
    assert wave.height() == height
    assert export.geometry() == export_rect
    with qtbot.waitSignal(widget.align_log_container.settled):
        widget.align_log_toggle_button.click()
    QApplication.processEvents()
    assert widget.align_log.isVisible() and widget.align_log.toPlainText() == "test"
    assert wave.height() == height
    assert export.geometry() == export_rect
    assert wave.pixels_per_second == 90 and wave.playhead_seconds == 5


def test_log_reverses_at_its_current_height_and_releases_layout(page, monkeypatch):
    from PyQt6.QtWidgets import QWIDGETSIZE_MAX
    from krok_helper import ui_motion

    monkeypatch.setattr(ui_motion, "can_animate", lambda w: w.isVisible())
    widget, _ = page
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    widget.resize(1200, 850)
    widget.show()
    QApplication.processEvents()
    log = widget.align_log_container
    height = log.height()
    widget.align_log_toggle_button.click()
    log._motion.setCurrentTime(45)
    midway = log.height()
    assert 0 < midway < height
    widget.align_log_toggle_button.click()
    assert log.height() == midway
    widget.hide()
    assert log.expanded and not log.isHidden()
    assert log.minimumHeight() == 0 and log.maximumHeight() == QWIDGETSIZE_MAX


def test_mac_gestures_route_from_scroll_viewport_and_sync_zoom_slider(page, monkeypatch):
    from krok_helper.alignment import waveform_view as module
    monkeypatch.setattr(module, 'sys', SimpleNamespace(platform='darwin'))
    widget, _ = page
    widget.resize(1400, 950)
    widget.show()
    wave = widget.waveform_view
    sample = WaveformData(path=Path('test.wav'), duration=90, peaks_per_second=1, peaks=[.5]*90)
    wave.set_waveforms(video_waveform=sample, audio_waveform=sample)
    widget._refresh_align_target_ui()
    QApplication.processEvents()
    wave.set_zoom(100)
    wave.view_start_seconds = 10
    viewport = widget.align_scroll_viewport
    anchor = QPointF(wave.track_label_width + 100, 100)
    global_pos = wave.mapToGlobal(anchor)

    def gesture(kind, value=0, position=global_pos):
        local = viewport.mapFromGlobal(position)
        return QNativeGestureEvent(kind, QPointingDevice.primaryPointingDevice(), 2,
                                   local, local, position, value, QPointF())

    assert widget.eventFilter(viewport, gesture(Qt.NativeGestureType.BeginNativeGesture))
    zoom = gesture(Qt.NativeGestureType.ZoomNativeGesture, .1)
    QApplication.sendEvent(viewport, zoom)
    assert wave.pixels_per_second == pytest.approx(110)  # Exactly one delivery.
    assert wave.view_start_seconds + 100/110 == pytest.approx(11)
    assert widget.align_zoom_slider.value() == widget._pps_to_slider(110)
    # The closing event must reach the original owner even outside the plot.
    outside = wave.mapToGlobal(QPointF(-20, -20))
    assert widget.eventFilter(viewport, gesture(Qt.NativeGestureType.EndNativeGesture, position=outside))
    assert not wave._pinch_active

    vertical = QWheelEvent(viewport.mapFromGlobal(global_pos), global_pos,
                           QPoint(0, -30), QPoint(0, -120), Qt.MouseButton.NoButton,
                           Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.ScrollUpdate, False)
    assert not widget.eventFilter(viewport, vertical)
    assert not vertical.isAccepted()
    assert wave.pixels_per_second == pytest.approx(110)


def test_settings_round_trip_through_the_page(page) -> None:
    widget, _ = page

    widget.load_settings()
    video_template, audio_template = widget.name_templates()

    assert video_template and audio_template
    mode, custom_dir = widget.output_dir_settings()
    assert mode
    assert isinstance(custom_dir, str)


def test_switch_ui_language_keeps_the_waveform_and_controls(page, monkeypatch) -> None:
    from krok_helper.alignment import page as alignment_ui
    from krok_helper.localization import apply_language

    widget, _ = page
    widget.resize(960, 800)
    widget.show()
    monkeypatch.setattr(alignment_ui, "save_app_settings", lambda settings: None)
    wave = widget.waveform_view
    sample = WaveformData(path=Path("原唱.wav"), duration=90, peaks_per_second=1, peaks=[0.5] * 90)
    wave.set_waveforms(video_waveform=sample, audio_waveform=sample)
    widget.align_target_audio_radio.setChecked(True)
    wave.set_offset(1.25)
    wave.set_playhead(12.5)
    wave.set_trim_end(75)
    wave.view_start_seconds = 8
    widget.align_volume_slider.setValue(65)
    widget.set_name_templates("{video_name}_原版", "{audio_name}_原唱")
    try:
        for code, name in (("ja_JP", "自動調整"), ("en_US", "Auto-align"), ("zh_CN", "自动对齐")):
            apply_language(code)
            widget.retranslate_ui()
            QApplication.processEvents()
            assert widget.align_auto_button.text() == name
            button = widget.align_auto_button
            assert button.width() <= max(button.minimumWidth(), button.sizeHint().width())
            status = widget.align_status_label
            assert status.mapTo(widget, status.rect().topRight()).x() < widget.width()
            assert widget.waveform_view is wave and wave.video_waveform is sample
            assert (wave.offset_seconds, wave.playhead_seconds, wave.view_start_seconds) == (1.25, 12.5, 8)
            assert wave.trim_end_seconds == 75
            assert widget.align_target_audio_radio.isChecked()
            assert widget.align_volume_slider.value() == 65
            assert widget.name_templates() == ("{video_name}_原版", "{audio_name}_原唱")
    finally:
        apply_language("zh_CN")


def test_materials_land_in_the_cards(page) -> None:
    widget, _ = page

    widget.set_align_video_path(Path("D:/tmp/字幕视频.mkv"))
    widget.set_align_audio_path(Path("D:/tmp/原唱.flac"))

    assert widget.align_video_zone.path == Path("D:/tmp/字幕视频.mkv")
    assert widget.align_audio_zone.path == Path("D:/tmp/原唱.flac")


def test_shortcut_scope_follows_the_active_page(page) -> None:
    """三个快捷键挂在页面上，但作用域由外壳按当前步骤开关。"""
    widget, _ = page

    widget.sync_shortcut_scope(True)
    assert widget.shortcut_space.isEnabled()

    widget.sync_shortcut_scope(False)
    assert not widget.shortcut_space.isEnabled()


def test_the_page_does_not_import_the_shell() -> None:
    tree = ast.parse(PAGE.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}

    assert not any(m == "krok_helper.gui_qt" or m.startswith("krok_helper.gui_qt.") for m in imported)


def test_no_mixin_is_left_on_the_shell() -> None:
    """五个页面都对象化之后，主窗口就只剩 QMainWindow 一个基类了。"""
    from krok_helper.gui_qt import KrokHelperQtApp
    from PyQt6.QtWidgets import QMainWindow

    assert KrokHelperQtApp.__bases__ == (QMainWindow,)
