"""TransportBar 播放控制测试。

QMediaPlayer 的真实音频播放在 CI 不稳定，所以这里聚焦：

- play / pause / toggle_play 切按钮文字与播放状态
- 无音频时的 QTimer 视觉 tick 路径（直接调 ``_on_tick`` 模拟）
- ``set_audio_source`` 把 QMediaPlayer 切到音频路径
- ``timeChanged`` 信号在播放 / 拖动 / set_time 三个来源都能触发
- 抑制反馈环（_suppress_seek）：模拟 player.positionChanged 不会回写到 player
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt, QUrl  # noqa: E402
from PyQt6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PyQt6.QtMultimedia import QMediaPlayer  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from krok_helper.subtitle_render.frontend.preview import transport_bar as tb  # noqa: E402
from krok_helper.subtitle_render.frontend.preview.transport_bar import TransportBar  # noqa: E402


def _release_media_objects(app: QApplication) -> None:
    """确定性地销毁测试遗留的 QMediaPlayer/QAudioOutput（趁 QApplication 还活着）。

    各测试懒创建的 ``QMediaPlayer`` + ``QAudioOutput`` 若一直泄漏到解释器退出，
    Python GC 与 PyQt6 多媒体后端 C++ 析构的顺序竞争会段错误（Python 3.14 退出期尤甚）。
    在 app 仍存活时显式 stop + 解绑 source/output + deleteLater，可避免该竞争。
    """
    for widget in list(app.topLevelWidgets()):
        for attr in ("_player", "_video_player"):
            player = getattr(widget, attr, None)
            if isinstance(player, QMediaPlayer):
                try:
                    player.stop()
                    player.setSource(QUrl())
                    player.setAudioOutput(None)
                    player.setVideoOutput(None)
                except (RuntimeError, TypeError):
                    pass
        widget.close()
        widget.deleteLater()
    app.processEvents()


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    _release_media_objects(app)


def _bar(qapp) -> TransportBar:
    bar = TransportBar()
    bar.set_duration(60_000)
    return bar


def test_short_media_continues_lyrics_on_visual_clock(qapp):
    bar = _bar(qapp)

    class Media:
        def has_media(self):
            return True

        def duration(self):
            return 1000

        def position(self):
            return 1000

        def seek(self, ms):
            pass

        def pause(self):
            pass

        def is_playing(self):
            return False

    bar.attach_playback_controller(Media())
    bar.set_time(1000)
    bar.play()
    assert bar.current_time_ms == 1000
    assert bar.is_playing()
    bar._tick_anchor_ms = 1500
    bar._on_tick()
    assert bar.current_time_ms >= 1500
    bar.pause()
    assert not bar.is_playing()


def test_video_preview_hides_finished_video_and_restores_on_seek(qapp):
    from krok_helper.subtitle_render.domain.background import BackgroundSource
    from krok_helper.subtitle_render.frontend.preview.preview_graphics import PreviewGraphicsView

    view = PreviewGraphicsView()

    class Media:
        def duration(self):
            return 1000

    view._external_player = Media()
    view._background_source = BackgroundSource(kind="video", path="video.mp4")
    for time_ms, visible in [(500, True), (1000, False), (20000, False), (500, True)]:
        view._t_ms = time_ms
        view._sync_video_position()
        assert view._video_item.isVisible() == visible
    view._external_player = None
    view.close()


def test_preview_graphics_video_source_uses_qt_playback_proxy(qapp, monkeypatch, tmp_path):
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg
    from krok_helper.subtitle_render.frontend.preview.preview_graphics import PreviewGraphicsView

    graphics = PreviewGraphicsView()
    source = tmp_path / "source.mp4"
    proxy = tmp_path / "proxy.mp4"
    source.write_bytes(b"placeholder")
    proxy.write_bytes(b"proxy")
    monkeypatch.setattr(pg, "qt_playback_source", lambda path: proxy)
    seen = {}

    class FakePlayer:
        def pause(self):
            seen["paused"] = True

        def setSource(self, url):
            seen["source"] = url.toLocalFile()

        def setPosition(self, ms):
            seen["position"] = ms

        def play(self):
            seen["played"] = True

    try:
        graphics._video_player = FakePlayer()
        graphics.set_video_source(source)

        assert Path(seen["source"]) == proxy
        assert seen["position"] == 0
    finally:
        graphics.close()
        graphics.deleteLater()
        qapp.processEvents()


def test_preview_graphics_propagates_quality_to_shared_player(qapp):
    from krok_helper.subtitle_render.frontend.preview.preview_graphics import PreviewGraphicsView

    seen: list[str] = []

    class FakeController:
        def set_video_output(self, _output):
            pass

        def set_preview_quality(self, quality):
            seen.append(quality)

    graphics = PreviewGraphicsView()
    try:
        graphics.use_external_player(FakeController())
        graphics.set_preview_quality("low")

        assert seen == ["high", "low"]
    finally:
        graphics.close()
        graphics.deleteLater()
        qapp.processEvents()


def test_preview_quality_caps_lower_tiers_and_preserves_full_quality():
    from krok_helper.subtitle_render.frontend.preview.preview_quality import (
        normalize_preview_quality,
        preview_quality_render_scale,
    )

    assert preview_quality_render_scale(0.8, "low") == 0.25
    assert preview_quality_render_scale(0.4, "medium") == 0.4
    assert preview_quality_render_scale(1.5, "high") == 1.5
    assert normalize_preview_quality("unknown") == "high"


def test_preview_quality_stays_dark_across_workbench_themes(qapp):
    from qfluentwidgets import Theme, qconfig, setTheme

    original = qconfig.theme
    bar = _bar(qapp)
    combo = bar._preview_quality_combo
    try:
        for theme in (Theme.DARK, Theme.LIGHT):
            setTheme(theme, save=False)
            combo.ensurePolished()
            assert combo.palette().button().color().lightness() < 100
            assert combo.palette().buttonText().color().lightness() > 200
            menu = combo._createComboMenu()
            menu.ensurePolished()
            assert menu.view.palette().base().color().lightness() < 100
            menu.deleteLater()
    finally:
        setTheme(original, save=False)


def test_preview_quality_keyboard_selection(qapp):
    from PyQt6.QtTest import QTest
    from qfluentwidgets import ComboBox

    bar = _bar(qapp)
    combo = bar._preview_quality_combo
    assert isinstance(combo, ComboBox)
    seen = []
    bar.previewQualityChanged.connect(seen.append)
    QTest.keyClick(combo, Qt.Key.Key_Up)
    assert combo.currentIndex() == 1
    assert seen == [combo.itemData(1)]
    QTest.keyClick(combo, Qt.Key.Key_End)
    assert bar.preview_quality() == "high"
    assert seen == [combo.itemData(1), "high"]


def test_transport_preview_quality_defaults_and_emits(qapp):
    bar = _bar(qapp)
    seen: list[str] = []
    bar.previewQualityChanged.connect(seen.append)

    assert bar._preview_quality_label.text() == "预览质量"
    assert bar.preview_quality() == "high"

    bar._preview_quality_combo.setCurrentIndex(
        bar._preview_quality_combo.findData("low")
    )

    assert bar.preview_quality() == "low"
    assert seen == ["low"]
    assert "540p" in bar._preview_quality_combo.toolTip()
    assert "不影响视频导出" in bar._preview_quality_combo.toolTip()


# ---------------------------------------------------------------------------
# 渲染忙碌徽标：百分比进度反馈
# ---------------------------------------------------------------------------


def _badge_view(monkeypatch):
    """构造使用空 Skia 渲染器（conftest 提供，含 renderProgress 信号）的预览画布。"""
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg
    from krok_helper.subtitle_render.frontend.preview.preview_graphics import (
        PreviewGraphicsView,
    )
    from krok_helper.subtitle_render.domain.models import (
        TimingChar,
        TimingLine,
        TimingTrack,
    )

    monkeypatch.setattr(pg, "gpu_preview_enabled", lambda: False)

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("テ", 0)], end_ms=900)]
    )
    graphics = PreviewGraphicsView()
    graphics.set_track(track)
    return graphics


def test_preview_graphics_render_badge_tracks_progress(qapp, monkeypatch):
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg

    monkeypatch.setattr(pg, "_RENDER_BUSY_DELAY_S", 0.0)
    graphics = _badge_view(monkeypatch)
    try:
        badge = graphics._render_busy_badge
        assert graphics._render_pending_since is not None

        # 无帧区间超阈值 → 徽标出现（尚无刻度时为不定态文本 + 走字耗时）。
        graphics._update_render_busy_badge()
        assert not badge.isHidden()
        assert badge._text.startswith("字幕渲染中 · ")

        # 进度事件 → 百分比文本实时更新（未停驻时保留阶段与百分比）。
        graphics._on_render_progress(43, "逐行排版")
        graphics._update_render_busy_badge()
        assert badge._text.startswith("字幕渲染 · 逐行排版 43% · ")

        # 进度停驻超阈值（sidecar 无刻度等待）→ 撤掉冻结的百分比、保留阶段名。
        graphics._render_progress_at = time.monotonic() - 2.0
        graphics._update_render_busy_badge()
        assert badge._text.startswith("字幕渲染 · 逐行排版中 · ")

        # 历史样本给出「预计还需」尾缀。
        graphics._render_duration_history = [3.0, 4.0, 5.0]
        graphics._render_progress_text = None
        graphics._render_progress_at = None
        graphics._update_render_busy_badge()
        assert "预计还需" in badge._text
        # 超出预估后回退为走字耗时。
        graphics._render_pending_since = time.monotonic() - 10.0
        graphics._update_render_busy_badge()
        assert "预计还需" not in badge._text
        assert "10.0s" in badge._text

        # 可接受的新帧到达 → 徽标隐藏、区间闭合，且慢渲染耗时进入历史。
        graphics._render_pending_since = time.monotonic() - 1.0
        image = QImage(4, 4, QImage.Format.Format_ARGB32_Premultiplied)
        graphics._on_async_frame(image, graphics.current_time_ms)
        assert badge.isHidden()
        assert graphics._render_pending_since is None
        assert graphics._render_duration_history  # ≥ 阈值的样本被记录

        # 过期帧（超出容差）不能闭合区间，徽标再次出现后保持。
        graphics.set_time(5_000)
        graphics._on_async_frame(image, 1_000)
        assert graphics._render_pending_since is not None
        graphics._update_render_busy_badge()
        assert not badge.isHidden()
    finally:
        graphics.close()
        graphics.deleteLater()
        qapp.processEvents()


def test_preview_graphics_render_badge_hidden_for_fast_render(qapp, monkeypatch):
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg

    # 阈值拉长：快速回帧的正常渲染绝不显示徽标（防闪烁）。
    monkeypatch.setattr(pg, "_RENDER_BUSY_DELAY_S", 5.0)
    graphics = _badge_view(monkeypatch)
    try:
        badge = graphics._render_busy_badge
        assert graphics._render_pending_since is not None
        graphics._update_render_busy_badge()
        assert badge.isHidden()

        image = QImage(4, 4, QImage.Format.Format_ARGB32_Premultiplied)
        graphics._on_async_frame(image, graphics.current_time_ms)
        assert badge.isHidden()
        assert not graphics._render_busy_timer.isActive()
    finally:
        graphics.close()
        graphics.deleteLater()
        qapp.processEvents()


def test_preview_graphics_render_badge_closes_on_empty_track(qapp, monkeypatch):
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg

    monkeypatch.setattr(pg, "_RENDER_BUSY_DELAY_S", 0.0)
    graphics = _badge_view(monkeypatch)
    try:
        assert graphics._render_pending_since is not None
        # 卸载字幕轨：请求不会再有帧回来，区间必须闭合，徽标不悬死。
        graphics.set_track(None)
        assert graphics._render_pending_since is None
        assert graphics._render_busy_badge.isHidden()
    finally:
        graphics.close()
        graphics.deleteLater()
        qapp.processEvents()


def test_preview_graphics_render_badge_closes_on_snapped_frame_while_paused(
    qapp, monkeypatch
):
    """回归：暂停态收到吸附回帧必须闭合徽标区间；容差外仍拒绝。

    修复前暂停态容差为 0，GPU 吸附回帧（偏 ≤8.3ms）全部被丢，无帧区间
    永不闭合 →「字幕渲染中」秒数无限增长。
    """
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg

    monkeypatch.setattr(pg, "_RENDER_BUSY_DELAY_S", 0.0)
    graphics = _badge_view(monkeypatch)
    try:
        badge = graphics._render_busy_badge
        # 暂停态（默认未播放）请求 10_008 → 徽标出现。
        graphics.set_time(10_008)
        graphics._update_render_busy_badge()
        assert not badge.isHidden()

        # GPU 回帧按吸附值 10_000（偏 -8ms）到达 → 收帧并闭合区间、停表。
        image = QImage(4, 4, QImage.Format.Format_ARGB32_Premultiplied)
        graphics._on_async_frame(image, 10_000)
        assert badge.isHidden()
        assert graphics._render_pending_since is None
        assert not graphics._render_busy_timer.isActive()

        # 超出暂停容差（9ms）的帧仍被拒绝：暂停容差是帧键吸附级别，
        # 不是播放级的 120ms。
        graphics.set_time(10_008)
        assert graphics._render_pending_since is not None
        graphics._on_async_frame(image, 10_050)
        assert graphics._render_pending_since is not None
    finally:
        graphics.close()
        graphics.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("system_move_supported", [False, True])
def test_preview_window_drag_uses_system_move_with_manual_fallback(
    qapp, monkeypatch, system_move_supported,
):
    from types import SimpleNamespace
    from PyQt6.QtCore import QEvent, QPoint, QPointF
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QWidget
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg
    from krok_helper.subtitle_render.frontend.preview.player_window import PreviewPlayerWindow

    monkeypatch.setattr(pg, "gpu_preview_enabled", lambda: False)
    owner = QWidget()
    window = PreviewPlayerWindow(owner)
    system_moves, manual_moves, controls = [], [], []
    def start_system_move():
        system_moves.append(True)
        return system_move_supported
    monkeypatch.setattr(window, "windowHandle", lambda: SimpleNamespace(startSystemMove=start_system_move))
    monkeypatch.setattr(window, "move", manual_moves.append)
    monkeypatch.setattr(window, "show_controls", lambda: controls.append(True))
    try:
        local = QPointF(40, 20)
        origin = window.frameGeometry().topLeft()
        global_pos = QPointF(origin) + local
        press = QMouseEvent(
            QEvent.Type.MouseButtonPress, local, global_pos,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.mousePressEvent(press)
        assert system_moves == [True]
        assert controls == [True]
        assert (window._drag_origin is None) == system_move_supported
        for delta in (QPoint(20, 10), QPoint(80, 35)):
            move = QMouseEvent(
                QEvent.Type.MouseMove, local, global_pos + QPointF(delta),
                Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            window.mouseMoveEvent(move)
        assert manual_moves == ([] if system_move_supported else [
            origin + QPoint(20, 10), origin + QPoint(80, 35),
        ])
        assert controls == [True], "Dragging must not repeatedly raise the controls"
        release = QMouseEvent(
            QEvent.Type.MouseButtonRelease, local, global_pos,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.mouseReleaseEvent(release)
        assert window._drag_origin is None
    finally:
        window.preview_panel.canvas.close()
        window.close()
        window.deleteLater()
        owner.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("target_name", ["window", "viewport"])
def test_preview_stationary_mouse_events_allow_controls_to_hide(qapp, monkeypatch, target_name):
    from PyQt6.QtCore import QEvent, QPoint, QPointF, QTimer
    from PyQt6.QtGui import QCursor, QEnterEvent, QMouseEvent
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QWidget
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg
    from krok_helper.subtitle_render.frontend.preview.player_window import PreviewPlayerWindow

    monkeypatch.setattr(pg, "gpu_preview_enabled", lambda: False)
    owner = QWidget()
    owner.resize(1600, 900)
    window = PreviewPlayerWindow(owner)
    window.preview_panel.set_populated(True)
    window.show()
    qapp.processEvents()
    target = window if target_name == "window" else window.preview_panel.canvas.viewport()
    local = QPoint(target.width() // 2, target.height() // 2)
    global_pos = target.mapToGlobal(local)
    monkeypatch.setattr(QCursor, "pos", lambda: global_pos)

    def send_move():
        event = QMouseEvent(
            QEvent.Type.MouseMove, QPointF(local), QPointF(global_pos),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(target, event)

    timer = QTimer()
    timer.setInterval(16)
    timer.timeout.connect(send_move)
    try:
        send_move()
        assert window._bottom_controls.isVisible()
        timer.start()
        # G6 repeatedly forwards WM_MOUSEMOVE even with a stationary cursor.
        # Exercise several real idle periods, not a direct timeout callback.
        QTest.qWait(12_000)
        assert window._bottom_controls.isHidden()
        assert not window._hide_controls_timer.isActive()

        # Showing/hiding overlays may also cause stationary enter events.
        window_pos = QPointF(window.mapFromGlobal(global_pos))
        QApplication.sendEvent(window, QEnterEvent(window_pos, window_pos, QPointF(global_pos)))
        assert window._bottom_controls.isHidden()
        timer.stop()
        local += QPoint(8, 0)
        global_pos = target.mapToGlobal(local)
        send_move()
        assert window._bottom_controls.isVisible()
        point = window._bottom_controls.mapTo(window, window._bottom_controls.rect().center())
        hit = window.childAt(point)
        assert hit is window._bottom_controls or window._bottom_controls.isAncestorOf(hit)
    finally:
        timer.stop()
        window.preview_panel.canvas.close()
        window.close()
        window.deleteLater()
        owner.deleteLater()
        qapp.processEvents()


def test_preview_controls_stay_at_bottom_through_frames_and_window_changes(qapp, monkeypatch):
    from PyQt6.QtCore import QPoint, QRect, QSize
    from PyQt6.QtGui import QCursor
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QWidget
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg
    from krok_helper.subtitle_render.frontend.preview.player_window import PreviewPlayerWindow

    monkeypatch.setattr(pg, "gpu_preview_enabled", lambda: False)
    owner = QWidget()
    owner.resize(1600, 900)
    window = PreviewPlayerWindow(owner)
    window.show()
    qapp.processEvents()
    monkeypatch.setattr(QCursor, "pos", lambda: QPoint(-10_000, -10_000))
    try:
        assert window.size() == QSize(800, 492)  # no extra footer/black border
        frame = window._preview_frame.geometry()
        assert frame == QRect(0, 42, 800, 450)
        image = QImage(800, 450, QImage.Format.Format_RGBA8888)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.fillRect(QRect(30, 320, 740, 130), QColor("white"))
        painter.fillRect(QRect(30, 20, 500, 20), QColor("white"))
        painter.end()
        empty = QImage(image.size(), image.format())
        empty.fill(Qt.GlobalColor.transparent)
        item = window.preview_panel.canvas._subtitle_item

        def assert_bottom():
            bar = window._bottom_controls.geometry()
            assert bar == QRect(0, window.height() - 58, window.width(), 58)

        # Cover subtitle appearance/disappearance and native preview with no
        # cached image. Wait beyond the former 150 ms avoidance timer each time.
        for current in (image, empty, None, image):
            if current is None:
                item.clear_async_image()
                window.preview_panel.canvas.framePainted.emit()
            else:
                item.set_async_image(current)
            window.show_controls()
            QTest.qWait(180)
            assert_bottom()
            assert window._preview_frame.geometry() == frame

        for width, height in ((1000, 605), (640, 700), (800, 492)):
            window.move(window.pos() + QPoint(30, 20))
            window.resize(width, height)
            qapp.processEvents()
            assert_bottom()
            QTest.qWait(180)
            assert_bottom()

        for _ in range(2):
            window._toggle_maximized()
            qapp.processEvents()
            QTest.qWait(180)
            assert_bottom()

        for _ in range(2):
            window.showFullScreen()
            qapp.processEvents()
            assert window.isFullScreen()
            QTest.qWait(180)
            assert_bottom()
            window.hide_controls(force=True)
            window.show_controls()
            assert_bottom()
            # The same title-bar button restores both fullscreen/maximized.
            window._toggle_maximized()
            qapp.processEvents()
            assert not window.isFullScreen()
            assert not window.isMaximized()
            window.move(window.pos() + QPoint(40, -20))
            QTest.qWait(180)
            assert_bottom()

        # Idle hiding and mouse-driven reveal retain the same bottom anchor.
        window._on_controls_idle_timeout()
        assert window._bottom_controls.isHidden()
        window.show_controls()
        assert not window._bottom_controls.isHidden()
        QTest.qWait(180)
        assert_bottom()
    finally:
        window.preview_panel.canvas.close()
        window.close()
        window.deleteLater()
        owner.deleteLater()
        qapp.processEvents()


def test_preview_window_restore_button_geometry_and_win32_zoom_collapse(qapp, monkeypatch):
    """最大化切为还原态、还原保留自定义几何，且 Win32 WS_MAXIMIZE 下还原与折叠不会锁死黑屏。"""
    import ctypes
    import sys
    from PyQt6.QtCore import QRect, QSize
    from PyQt6.QtGui import QGuiApplication
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QWidget
    from krok_helper import localization
    from krok_helper.localization import apply_language
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg
    from krok_helper.subtitle_render.frontend.preview.player_window import PreviewPlayerWindow

    previous_lang = localization._choice or "zh_CN"
    apply_language("zh_CN")
    monkeypatch.setattr(pg, "gpu_preview_enabled", lambda: False)
    owner = QWidget()
    owner.resize(1280, 800)
    owner.show()
    window = PreviewPlayerWindow(owner)
    try:
        window.show_near_workspace()
        qapp.processEvents()
        custom = QRect(120, 110, 900, 548)
        window.setGeometry(custom)
        qapp.processEvents()

        assert window._maximize_button.property("windowStateRole") == "maximize"
        assert window._maximize_button.toolTip() == "最大化"

        window._toggle_maximized()
        qapp.processEvents()
        QTest.qWait(100)
        assert window._is_expanded()
        assert window._maximize_button.property("windowStateRole") == "restore"
        assert window._maximize_button.toolTip() == "还原窗口"

        apply_language("en_US")
        window.retranslate_ui()
        assert window._maximize_button.toolTip() == "Restore"
        apply_language("ja_JP")
        window.retranslate_ui()
        assert window._maximize_button.toolTip() == "元に戻す"
        apply_language("zh_CN")
        window.retranslate_ui()
        assert window._maximize_button.toolTip() == "还原窗口"

        # 模拟切页触发 hide()->show()：Windows 下 Qt 6 会由此设上 Win32 WS_MAXIMIZE。
        window.hide()
        qapp.processEvents()
        window.show()
        qapp.processEvents()
        QTest.qWait(100)

        window._toggle_maximized()
        qapp.processEvents()
        QTest.qWait(150)
        assert not window._is_expanded()
        assert window.geometry() == custom
        assert window._maximize_button.property("windowStateRole") == "maximize"
        if sys.platform == "win32" and QGuiApplication.platformName() == "windows":
            assert not ctypes.windll.user32.IsZoomed(int(window.winId()))

        # 再次最大化并经 hide()->show() 后直接折叠，窗口必须缩成 220x44 而非全屏黑屏。
        window._toggle_maximized()
        qapp.processEvents()
        window.hide()
        qapp.processEvents()
        window.show()
        qapp.processEvents()
        QTest.qWait(100)
        window._collapse_window()
        qapp.processEvents()
        QTest.qWait(150)
        assert window.is_collapsed()
        assert not window._is_expanded()
        assert window.size() == QSize(220, 44)
        assert window._maximize_button.property("windowStateRole") == "collapsed"
        assert window._maximize_button.toolTip() == "恢复预览窗口"
        if sys.platform == "win32" and QGuiApplication.platformName() == "windows":
            assert not ctypes.windll.user32.IsZoomed(int(window.winId()))

        window._restore_from_collapsed()
        qapp.processEvents()
        assert not window.is_collapsed()
        assert window.geometry() == custom
        assert window._maximize_button.property("windowStateRole") == "maximize"
    finally:
        apply_language(previous_lang)
        window.preview_panel.canvas.close()
        window.close()
        window.deleteLater()
        owner.deleteLater()
        qapp.processEvents()


def test_preview_graphics_pause_re_requests_current_frame(qapp, monkeypatch):
    """回归：暂停必须补发当前位帧请求。

    GPU 播放路径的当前帧依赖前瞻缓存命中，暂停会丢弃投机批次；画布若不
    补发请求，暂停位的帧无人渲染，已打开的徽标区间悬死。
    """
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg

    graphics = _badge_view(monkeypatch)
    try:
        renderer = graphics._async_renderer
        graphics.set_time(10_008)
        renderer.requests.clear()
        graphics._render_pending_since = None
        graphics._render_busy_timer.stop()

        graphics.set_playing(False)

        # 暂停补发的请求用的是画布当前媒体时刻（原始毫秒，吸附在渲染器内做）。
        assert renderer.requests == [10_008]
        assert graphics._render_pending_since is not None
        # 无轨道时不得补发（set_track(None) 自身的刷新请求不算）。
        graphics.set_track(None)
        renderer.requests.clear()
        graphics.set_playing(False)
        assert renderer.requests == []
    finally:
        graphics.close()
        graphics.deleteLater()
        qapp.processEvents()


def test_render_progress_reporter_composes_monotonic_percent():
    from krok_helper.subtitle_render.frontend.preview.preview_progress import (
        LAYOUT_STAGE_SPANS,
        render_progress_reporter,
    )

    emitted: list[tuple[int, str]] = []
    reporter = render_progress_reporter(
        LAYOUT_STAGE_SPANS, lambda pct, label: emitted.append((pct, label))
    )

    reporter("display", 1, 7)   # 0 + 0.60 × 1/7 ≈ 9%
    reporter("display", 4, 7)   # ≈ 34%
    reporter("display", 2, 7)   # 回退刻度必须被丢弃
    reporter("unknown", 1, 1)   # 未映射阶段忽略
    reporter("lines", 1, 10)    # 0.82 + 0.18 × 1/10 = 84%
    reporter("lines", 10, 10)   # 100% 封顶到 99，留给真实帧完成

    assert emitted == [
        (9, "显示窗口"),
        (34, "显示窗口"),
        (84, "逐行排版"),
        (99, "逐行排版"),
    ]


# ---------------------------------------------------------------------------
# 基础：set_time / timecode
# ---------------------------------------------------------------------------


def test_set_time_updates_slider_and_timecode(qapp):
    bar = _bar(qapp)
    bar.set_time(12_345)
    assert bar.current_time_ms == 12_345
    # 时间码 MM:SS.CC（厘秒精度，截断到 10ms）
    assert bar._timecode.text() == "00:12.34"


def test_set_time_clamps_to_range(qapp):
    bar = _bar(qapp)
    bar.set_duration(5_000)
    bar.set_time(99_999)
    assert bar.current_time_ms == 5_000
    bar.set_time(-100)
    assert bar.current_time_ms == 0


def test_set_time_emits_time_changed(qapp):
    bar = _bar(qapp)
    received: list[int] = []
    bar.timeChanged.connect(received.append)
    bar.set_time(2_000)
    bar.set_time(3_500)
    assert received == [2_000, 3_500]


# ---------------------------------------------------------------------------
# 无音频：QTimer tick 路径
# ---------------------------------------------------------------------------


def test_play_without_audio_starts_tick_timer(qapp):
    bar = _bar(qapp)
    assert not bar.is_playing()
    bar.play()
    assert bar.is_playing()
    assert bar._tick_timer.isActive()
    bar.pause()
    assert not bar.is_playing()
    assert not bar._tick_timer.isActive()


def test_playback_timers_use_precise_timer(qapp):
    bar = _bar(qapp)
    assert bar._tick_timer.timerType() == Qt.TimerType.PreciseTimer
    assert bar._position_poll_timer.timerType() == Qt.TimerType.PreciseTimer
    # 60Hz 对齐 vsync——见 transport_bar._TICK_INTERVAL_MS 注释
    assert bar._tick_timer.interval() == 16
    assert bar._position_poll_timer.interval() == 16

    bar.set_preview_fps(120)
    assert bar._tick_timer.interval() == 8
    assert bar._position_poll_timer.interval() == 8


def test_toggle_play_alternates(qapp):
    bar = _bar(qapp)
    bar.toggle_play()
    assert bar.is_playing()
    bar.toggle_play()
    assert not bar.is_playing()


def test_stop_resets_visual_playback_to_start(qapp):
    bar = _bar(qapp)
    bar.set_time(3_000)
    bar.play()

    bar.stop()

    assert not bar.is_playing()
    assert bar.current_time_ms == 0
    assert bar._play_btn.accessibleName() == "播放"


def test_seek_relative_clamps_to_timeline(qapp):
    bar = _bar(qapp)
    bar.set_duration(10_000)
    bar.set_time(3_000)

    bar.seek_relative(-5_000)
    assert bar.current_time_ms == 0

    bar.seek_relative(15_000)
    assert bar.current_time_ms == 10_000


def test_play_button_icon_reflects_state(qapp):
    bar = _bar(qapp)
    play_icon = bar._play_btn.icon()
    assert bar._play_btn.accessibleName() == "播放"
    assert not play_icon.isNull()
    bar.play()
    pause_icon = bar._play_btn.icon()
    assert bar._play_btn.accessibleName() == "暂停"
    assert not pause_icon.isNull()
    assert pause_icon.cacheKey() != play_icon.cacheKey()
    bar.pause()
    assert bar._play_btn.accessibleName() == "播放"


def test_play_button_uses_app_owned_svg_icons(qapp):
    bar = _bar(qapp)
    assert (tb._TRANSPORT_ICON_DIR / "play.svg").is_file()
    assert (tb._TRANSPORT_ICON_DIR / "pause.svg").is_file()
    assert not bar._play_btn.icon().isNull()


@pytest.mark.parametrize("background", ["white", "black"])
def test_overlay_text_and_play_pause_icons_contrast_with_video(qapp, background):
    bar = _bar(qapp)
    bar.resize(900, 44)
    bar.ensurePolished()
    bar.layout().activate()
    base = QColor(background)
    bar._fps_label.setText("FPS 60")
    def check(control):
        image = QImage(control.size(), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(base)
        painter = QPainter(image)
        control.render(painter)
        painter.end()
        levels = [image.pixelColor(x, y).red() for y in range(image.height()) for x in range(image.width())]
        assert min(levels) < 120 and max(levels) > 220
        assert levels.count(base.red()) > len(levels) / 3

    check(bar._fps_label)
    check(bar._volume_label)
    check(bar._play_btn)
    bar._update_play_button(True)
    check(bar._play_btn)


def test_play_button_has_no_opaque_background(qapp):
    bar = _bar(qapp)
    button = bar._play_btn
    base = QColor("#376A42")
    image = QImage(button.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(base)

    painter = QPainter(image)
    button.render(painter)
    painter.end()

    assert image.pixelColor(0, 0) == base
    assert image.pixelColor(image.width() - 1, image.height() - 1) == base
    assert any(
        image.pixelColor(x, y).red() >= 240
        and image.pixelColor(x, y).green() >= 240
        and image.pixelColor(x, y).blue() >= 240
        for y in range(image.height())
        for x in range(image.width())
    )


def test_play_button_hover_feedback_is_circular(qapp):
    bar = _bar(qapp)
    button = bar._play_btn
    button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
    button.ensurePolished()
    base = QColor("#376A42")
    image = QImage(button.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(base)

    painter = QPainter(image)
    button.render(painter)
    painter.end()

    assert image.pixelColor(0, 0) == base
    assert image.pixelColor(image.width() - 1, 0) == base
    assert image.pixelColor(3, image.height() // 2) != base


def test_volume_slider_controls_legacy_audio_output(qapp):
    bar = _bar(qapp)
    assert isinstance(bar._volume_slider, tb.PlayerProgressSlider)
    bar._ensure_audio_player()

    bar.set_volume(35)

    assert bar._volume_slider.value() == 35
    assert bar._audio_out is not None
    assert bar._audio_out.volume() == pytest.approx(0.35)
    assert bar._volume_slider.toolTip() == "预览音量：35%"


def test_volume_slider_controls_shared_playback_controller(qapp):
    bar = _bar(qapp)
    volumes: list[float] = []

    class Controller:
        def set_volume(self, volume: float) -> None:
            volumes.append(volume)

        def has_media(self) -> bool:
            return False

    bar.attach_playback_controller(Controller())
    bar.set_volume(62)

    assert volumes == [1.0, 0.62]


def test_set_volume_clamps_to_slider_range(qapp):
    bar = _bar(qapp)

    bar.set_volume(150)
    assert bar._volume_slider.value() == 100
    bar.set_volume(-5)
    assert bar._volume_slider.value() == 0


def test_preview_fps_label_updates_from_painted_frames(qapp, monkeypatch):
    """note_preview_frame_painted 只累加新字幕帧计数；读数由 _refresh_fps_label 按周期统计。"""
    bar = _bar(qapp)
    bar.note_preview_frame_painted()
    bar.note_preview_frame_painted()
    assert bar._fps_window_frames == 2  # 仅计数，不直接刷新读数

    monkeypatch.setattr(bar, "is_playing", lambda: True)
    monkeypatch.setattr(bar._fps_timer, "elapsed", lambda: 1000)
    bar._refresh_fps_label()
    assert bar._fps_label.text() == "FPS 02"  # 2 新帧 / 1s


def test_tick_advances_slider(qapp, monkeypatch):
    bar = _bar(qapp)
    bar.set_time(1_000)
    bar.play()
    # 直接模拟 elapsed 200ms：把 QElapsedTimer.elapsed monkeypatch 掉
    monkeypatch.setattr(bar._tick_anchor_real, "elapsed", lambda: 200)
    bar._on_tick()
    assert bar.current_time_ms == 1_200
    bar.pause()


def test_tick_stops_at_max_duration(qapp, monkeypatch):
    bar = _bar(qapp)
    bar.set_duration(2_000)
    bar.set_time(1_900)
    bar.play()
    monkeypatch.setattr(bar._tick_anchor_real, "elapsed", lambda: 500)
    bar._on_tick()
    assert bar.current_time_ms == 2_000
    assert not bar.is_playing()


# ---------------------------------------------------------------------------
# 音频路径
# ---------------------------------------------------------------------------


def test_set_audio_source_activates_player_path(qapp, tmp_path):
    bar = _bar(qapp)
    assert not bar._has_audio

    # 用非空 .wav 路径触发 setSource（不实际播放，避免依赖音频后端解码）
    fake = tmp_path / "song.wav"
    fake.write_bytes(b"placeholder")
    bar.set_audio_source(fake)
    assert bar._has_audio


def test_set_audio_source_uses_qt_playback_proxy(qapp, monkeypatch, tmp_path):
    bar = _bar(qapp)
    source = tmp_path / "song.mp4"
    proxy = tmp_path / "proxy.mp4"
    source.write_bytes(b"placeholder")
    proxy.write_bytes(b"proxy")
    monkeypatch.setattr(tb, "qt_playback_source", lambda path: proxy)
    seen = {}

    class FakePlayer:
        def setSource(self, url):
            seen["source"] = url.toLocalFile()

        def setPosition(self, ms):
            seen["position"] = ms

    bar._player = FakePlayer()

    bar.set_audio_source(source)

    assert bar._has_audio
    assert Path(seen["source"]) == proxy
    assert seen["position"] == 0


def test_set_audio_source_none_clears_player(qapp, tmp_path):
    bar = _bar(qapp)
    fake = tmp_path / "song.wav"
    fake.write_bytes(b"placeholder")
    bar.set_audio_source(fake)
    assert bar._has_audio
    bar.set_audio_source(None)
    assert not bar._has_audio


def test_audio_playback_clock_uses_elapsed_timer(qapp, monkeypatch, tmp_path):
    """有音频播放时 UI 时间由 60fps elapsed clock 插值；音频位置一致时不跳到粗粒度 position。

    （音频锚定默认开，但位置落在 deadband 内 → 不纠偏 → 仍按 elapsed 平滑推进。）
    """
    bar = _bar(qapp)
    fake = tmp_path / "song.wav"
    fake.write_bytes(b"placeholder")
    bar.set_audio_source(fake)
    assert bar._player is not None

    bar.set_time(1_000)
    bar.play()
    monkeypatch.setattr(bar._tick_anchor_real, "elapsed", lambda: 240)
    # 音频位置与墙钟外推(1240)一致(deadband 内) → 不纠偏 → 按 elapsed 插值，不跳到粗粒度 position
    bar._player.position = lambda: 1_240  # type: ignore[assignment]

    bar._on_audio_clock_tick()

    assert bar.current_time_ms == 1_240
    bar.pause()


def test_audio_clock_resyncs_to_audio_on_large_drift(qapp, monkeypatch, tmp_path):
    """墙钟外推与音频位置大幅偏离（如卡顿后）→ 吸附到音频真实位置（默认开）。"""
    bar = _bar(qapp)
    fake = tmp_path / "song.wav"
    fake.write_bytes(b"placeholder")
    bar.set_audio_source(fake)
    bar.set_time(1_000)
    bar.play()
    monkeypatch.setattr(bar._tick_anchor_real, "elapsed", lambda: 240)  # 墙钟外推 → 1240
    bar._player.position = lambda: 500  # type: ignore[assignment]  # 音频实际只到 500（落后 740ms）

    bar._on_audio_clock_tick()

    assert bar.current_time_ms == 500  # 吸附到音频真实位置
    bar.pause()


def test_audio_clock_disabled_falls_back_to_wall_clock(qapp, monkeypatch, tmp_path):
    """KROK_SUBTITLE_AUDIO_CLOCK=0 → 纯墙钟外推，完全忽略 player.position（回退旧行为）。"""
    monkeypatch.setenv("KROK_SUBTITLE_AUDIO_CLOCK", "0")
    bar = _bar(qapp)
    fake = tmp_path / "song.wav"
    fake.write_bytes(b"placeholder")
    bar.set_audio_source(fake)
    bar.set_time(1_000)
    bar.play()
    monkeypatch.setattr(bar._tick_anchor_real, "elapsed", lambda: 240)
    bar._player.position = lambda: 100  # type: ignore[assignment]

    bar._on_audio_clock_tick()

    assert bar.current_time_ms == 1_240  # 墙钟外推，忽略 position
    bar.pause()


def test_player_position_ignored_while_audio_clock_running(qapp, tmp_path):
    bar = _bar(qapp)
    fake = tmp_path / "song.wav"
    fake.write_bytes(b"placeholder")
    bar.set_audio_source(fake)
    bar.set_time(1_000)
    bar.play()

    bar._on_player_position(5_000)

    assert bar.current_time_ms == 1_000
    bar.pause()


# ---------------------------------------------------------------------------
# 反馈环抑制
# ---------------------------------------------------------------------------


def test_player_position_callback_does_not_re_seek_player(qapp, tmp_path):
    """模拟 QMediaPlayer.positionChanged 触发 → 滑块更新 → 不应回写 player.setPosition。"""
    bar = _bar(qapp)
    fake = tmp_path / "song.wav"
    fake.write_bytes(b"placeholder")
    bar.set_audio_source(fake)

    calls: list[int] = []
    assert bar._player is not None
    bar._player.setPosition = lambda ms, _calls=calls: _calls.append(ms)  # type: ignore[assignment]

    bar._on_player_position(5_000)
    # 滑块应推进
    assert bar.current_time_ms == 5_000
    # 但 player.setPosition 不应被反向调用（_suppress_seek 起作用）
    assert calls == []


# ---------------------------------------------------------------------------
# 单播放器统一（步骤2）：attach_playback_controller 后传输委托给共享 controller
# ---------------------------------------------------------------------------
class _FakeController:
    """记录调用的轻量 PlaybackController 替身（不创建真实 QMediaPlayer）。"""

    def __init__(self) -> None:
        self._has = True
        self._playing = False
        self._pos = 0
        self.seeks: list[int] = []
        self.stops = 0

    def has_media(self) -> bool:
        return self._has

    def set_media(self, path) -> None:
        self._has = path is not None

    def play(self) -> None:
        self._playing = True

    def pause(self) -> None:
        self._playing = False

    def stop(self) -> None:
        self._playing = False
        self._pos = 0
        self.stops += 1

    def is_playing(self) -> bool:
        return self._playing

    def seek(self, ms: int) -> None:
        self._pos = int(ms)
        self.seeks.append(int(ms))

    def position(self) -> int:
        return self._pos


def test_transport_set_playback_sources_passes_both_sources_to_controller(qapp, tmp_path):
    class Controller:
        def __init__(self) -> None:
            self.sources = None
            self.playing = False

        def has_media(self) -> bool:
            return True

        def set_sources(self, **sources) -> None:
            self.sources = sources

        def set_media(self, _path) -> None:
            raise AssertionError("set_playback_sources should use set_sources")

        def play(self) -> None:
            self.playing = True

        def pause(self) -> None:
            self.playing = False

        def is_playing(self) -> bool:
            return self.playing

    bar = _bar(qapp)
    controller = Controller()
    bar.attach_playback_controller(controller)
    video = tmp_path / "background.mp4"
    audio = tmp_path / "song.wav"

    bar.set_playback_sources(
        video_path=video,
        audio_path=audio,
        video_interlaced=True,
    )

    assert controller.sources == {
        "video_path": video,
        "audio_path": audio,
        "video_interlaced": True,
    }


def test_transport_without_controller_uses_independent_audio_over_video(qapp, tmp_path):
    bar = _bar(qapp)
    video = tmp_path / "background.mp4"
    video.write_bytes(b"video")
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"audio")

    bar.set_playback_sources(video_path=video, audio_path=audio)

    assert bar._has_audio is True
    assert bar._player is not None
    assert Path(bar._player.source().toLocalFile()) == audio


def test_transport_play_pause_delegate_to_controller(qapp):
    bar = _bar(qapp)
    ctrl = _FakeController()
    bar.attach_playback_controller(ctrl)
    bar.set_time(1_000)

    bar.play()
    assert ctrl.is_playing() is True
    assert bar.is_playing() is True
    assert ctrl.position() == 1_000  # play 把 controller seek 到锚点
    assert bar._player is None  # 不再自建音频 player

    bar.pause()
    assert ctrl.is_playing() is False
    assert bar.is_playing() is False


def test_transport_slider_seek_delegates_to_controller(qapp):
    bar = _bar(qapp)
    ctrl = _FakeController()
    bar.attach_playback_controller(ctrl)

    bar.set_time(3_000)  # → _on_slider_changed → controller.seek

    assert 3_000 in ctrl.seeks


def test_transport_stop_delegates_to_controller(qapp):
    bar = _bar(qapp)
    ctrl = _FakeController()
    bar.attach_playback_controller(ctrl)
    bar.set_time(3_000)
    bar.play()

    bar.stop()

    assert ctrl.stops == 1
    assert ctrl.is_playing() is False
    assert bar.current_time_ms == 0


def test_fps_readout_is_subtitle_render_rate(qapp, monkeypatch):
    """FPS 读数 = 字幕新帧/秒，按固定周期统计；暂停显示 --，播放时按计数算。"""
    bar = _bar(qapp)
    # 未播放 → FPS --
    monkeypatch.setattr(bar, "is_playing", lambda: False)
    bar.note_preview_frame_painted()
    bar._refresh_fps_label()
    assert bar._fps_label.text() == "FPS --"
    assert bar._fps_window_frames == 0  # 刷新后清零

    # 播放中：30 新帧 / 0.5s = 60fps
    monkeypatch.setattr(bar, "is_playing", lambda: True)
    for _ in range(30):
        bar.note_preview_frame_painted()
    monkeypatch.setattr(bar._fps_timer, "elapsed", lambda: 500)
    bar._refresh_fps_label()
    assert bar._fps_label.text() == "FPS 60"
    assert bar._fps_window_frames == 0

    # 播放中但本周期无新帧 → FPS --（不残留上次读数式的误导）
    monkeypatch.setattr(bar._fps_timer, "elapsed", lambda: 500)
    bar._refresh_fps_label()
    assert bar._fps_label.text() == "FPS --"


def test_audio_clock_uses_controller_position(qapp, monkeypatch):
    """attach controller 后，时钟锚定读 controller.position()（一致时按 elapsed 插值）。"""
    bar = _bar(qapp)
    ctrl = _FakeController()
    bar.attach_playback_controller(ctrl)
    bar.set_time(1_000)
    bar.play()
    monkeypatch.setattr(bar._tick_anchor_real, "elapsed", lambda: 240)
    ctrl._pos = 1_240  # 与墙钟外推一致（deadband 内）→ 不纠偏

    bar._on_audio_clock_tick()

    assert bar.current_time_ms == 1_240
    bar.pause()


def test_audio_clock_anchor_correction_deadband_resync_and_gain():
    """音频锚定时钟的纯纠偏逻辑（无 Qt 对象）。"""
    # 正常抖动（≤ deadband）→ 不纠
    assert tb._audio_clock_anchor_correction(1_000, 1_000 + tb._AUDIO_CLOCK_DEADBAND_MS) == 0
    assert tb._audio_clock_anchor_correction(1_000, 1_000 - tb._AUDIO_CLOCK_DEADBAND_MS) == 0
    # 大偏差（> resync，如卡顿/seek 后）→ 整段吸附到音频位置
    assert tb._audio_clock_anchor_correction(5_000, 5_000 + tb._AUDIO_CLOCK_RESYNC_MS + 100) == \
        tb._AUDIO_CLOCK_RESYNC_MS + 100
    # 「字幕跑在音频前」= target 比音频快 → drift<0 → 轻微回拉（按 gain 比例的负值）
    corr = tb._audio_clock_anchor_correction(2_000, 1_900)  # drift = -100, 在 deadband 与 resync 之间
    assert corr == int(-100 * tb._AUDIO_CLOCK_GAIN)
    assert corr < 0  # 向音频回拉，消除「字幕更快」
    # 收敛是单调缩小偏差：施加校正后，新 target 更接近音频
    assert abs((2_000 + corr) - 1_900) < abs(2_000 - 1_900)


def test_audio_clock_holds_at_frozen_controller_then_resumes(qapp, monkeypatch):
    """换源期间 controller.position() 冻结：时钟停在冻结点，恢复后继续跟上。

    2026-11 播放中代理换源事件的行为钉子：跟随音频位置是既定同步语义
    （媒体卡住时钟就停，不超前）；关键契约是位置恢复后时间轴必须继续
    前进——不能被冻结点永久拽死。PlaybackController 侧保证 position()
    在换源恢复完成前返回冻结的恢复点（见 test_subtitle_render_playback），
    本测试钉住 TransportBar 消费端。
    """
    bar = _bar(qapp)
    ctrl = _FakeController()
    bar.attach_playback_controller(ctrl)
    bar.set_time(5_000)
    bar.play()
    ctrl._pos = 5_000

    # 播放 3s：墙钟外推 8000，音频位置一致 → 正常推进。
    monkeypatch.setattr(bar._tick_anchor_real, "elapsed", lambda: 3_000)
    ctrl._pos = 8_000
    bar._on_audio_clock_tick()
    assert bar.current_time_ms == 8_000

    # 换源进行中：position() 冻结在 8000，墙钟再走 2s → 整段回拉吸附到
    # 冻结点（跟随媒体，不超前播放）。
    monkeypatch.setattr(bar._tick_anchor_real, "elapsed", lambda: 5_000)
    bar._on_audio_clock_tick()
    assert bar.current_time_ms == 8_000

    # 换源完成：音频从恢复点续播且已到 10200，墙钟外推一致 → 时间轴恢复
    # 前进，没有永久卡死在冻结点。
    monkeypatch.setattr(bar._tick_anchor_real, "elapsed", lambda: 5_200)
    ctrl._pos = 10_200
    bar._on_audio_clock_tick()
    assert bar.current_time_ms == 10_200

    # 继续播放仍按音频位置收敛（deadband 内不纠、值不回退）。
    monkeypatch.setattr(bar._tick_anchor_real, "elapsed", lambda: 6_000)
    ctrl._pos = 11_000
    bar._on_audio_clock_tick()
    assert bar.current_time_ms == 11_000

    bar.pause()


# ------------------------------------------------------------------ background scaling preview

def test_preview_graphics_video_background_is_contain_with_black_bars(qapp):
    """视频背景 contain：等比完整放入 + 纯黑 letterbox 底（对齐导出 pad black）。"""
    from krok_helper.subtitle_render.frontend.preview.preview_graphics import (
        PreviewGraphicsView,
    )
    from krok_helper.subtitle_render.domain.models import BackgroundSource

    graphics = PreviewGraphicsView()
    try:
        graphics.set_background_source(
            BackgroundSource(kind="video", path=r"C:\fake\bg.mp4")
        )
        assert (
            graphics._video_item.aspectRatioMode()
            == Qt.AspectRatioMode.KeepAspectRatio
        )
        assert graphics._letterbox_rect.isVisible()
        rect = graphics._letterbox_rect.rect()
        assert (int(rect.width()), int(rect.height())) == (1920, 1080)
        # 背景底矩形永远可见：纯色填在专职的主背景色层（_main_backdrop），
        # 黑边层（_letterbox_rect）恒为黑。纯色不能靠场景底色显示——实测
        # view 的 QSS background 会整体盖住 scene backgroundBrush（曾表现为
        # 「纯色预览永远是黑的」）。
        graphics.set_background_source(
            BackgroundSource(kind="solid", color="#123456")
        )
        assert graphics._letterbox_rect.isVisible()
        assert (
            graphics._letterbox_rect.brush().color().name().upper() == "#000000"
        )
        assert graphics._main_backdrop.isVisible()
        assert (
            graphics._main_backdrop.brush().color().name().upper() == "#123456"
        )
    finally:
        graphics.deleteLater()


def test_preview_graphics_solid_background_renders_color(qapp):
    """纯色背景的像素级验证：渲染结果必须是背景色，而不是舞台底色。"""
    from krok_helper.subtitle_render.frontend.preview.preview_panel import PreviewPanel
    from krok_helper.subtitle_render.domain.models import BackgroundSource

    panel = PreviewPanel()
    try:
        panel.resize(640, 400)
        panel.set_populated(True)
        panel.show()
        for color in ("#FF3050", "#30FF70"):
            panel.set_background_source(
                BackgroundSource(kind="solid", color=color)
            )
            qapp.processEvents()
            image = panel._canvas.grab().toImage()
            pixel = image.pixel(20, 20) & 0xFFFFFF
            assert f"#{pixel:06X}" == color
    finally:
        panel.close()
        panel.deleteLater()
        qapp.processEvents()


def test_preview_graphics_image_fit_cover_and_contain(qapp, tmp_path):
    """图片背景按 image_fit 选择铺满（裁切）或黑边（完整放入）。"""
    from PyQt6.QtGui import QPixmap
    from krok_helper.subtitle_render.frontend.preview.preview_graphics import (
        PreviewGraphicsView,
    )
    from krok_helper.subtitle_render.domain.models import BackgroundSource

    image_path = tmp_path / "bg_4x3.png"
    pixmap = QPixmap(800, 600)
    pixmap.fill(QColor("#305070"))
    assert pixmap.save(str(image_path))

    graphics = PreviewGraphicsView()
    try:
        cover_source = BackgroundSource(
            kind="image", path=str(image_path), image_fit="cover"
        )
        graphics.set_background_source(cover_source)
        cover = graphics._image_item.pixmap()
        # 4:3 图片铺满 16:9 输出：等比放大到 1920x1440（上下被裁）
        assert (cover.width(), cover.height()) == (1920, 1440)

        contain_source = BackgroundSource(
            kind="image", path=str(image_path), image_fit="contain"
        )
        graphics.set_background_source(contain_source)
        contain = graphics._image_item.pixmap()
        # 完整放入：等比缩小到 1440x1080，左右黑边
        assert (contain.width(), contain.height()) == (1440, 1080)
        assert graphics._letterbox_rect.isVisible()
    finally:
        graphics.deleteLater()


# ---------------------------------------------------------------------------
# GPU 预览 request 的帧键吸附（防相邻键交替消费）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 看门狗（2026-10）：progress 心跳续租 + GPU 重启断路器。
# 旧机制纯墙钟超时（30s）+ 1s 后无限重试：合法长任务（密集符号场景构建/
# realization 预热可达数十秒）被误杀，重启丢光进度后重付同样的工作再次超
# 时——「活着却被反复重启」的西西弗斯循环。看门狗以进度心跳续租区分「忙
# 碌」与「死锁」，断路器在窗口超限时熔断，禁止无限重启叠加。
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# G6 直画帧仓（2026-10）：present 按 (generation, t_ms) 身份取帧
# ---------------------------------------------------------------------------


def test_clear_async_image_is_noop_without_residual_image():
    """clear_async_image 空图零操作（频闪三笔之一，2026-10）。

    G6 到点呈现每拍都清一次：空图时再无条件 update() 会让视口按呈现节拍
    整块重绘（含视频区域），弱合成器上表现为频闪。真有 CPU 残留图时仍须
    清掉并重绘一次（双绘防护语义不变）。
    """
    from PyQt6.QtGui import QImage

    from krok_helper.subtitle_render.frontend.preview.preview_graphics import (
        SubtitleGraphicsItem,
    )

    item = SubtitleGraphicsItem(320, 180)
    updates = {"n": 0}
    original_update = item.update

    def counting_update(*args, **kwargs):
        updates["n"] += 1
        return original_update(*args, **kwargs)

    item.update = counting_update
    # 空图清零：零操作。
    item.clear_async_image()
    assert updates["n"] == 0
    # 有残留图：清掉并触发一次重绘（G5→G6 切换/失败恢复的 CPU 幽灵帧防护）。
    item.set_async_image(QImage(4, 4, QImage.Format.Format_ARGB32_Premultiplied))
    updates["n"] = 0
    item.clear_async_image()
    assert updates["n"] == 1
    assert item._async_image is None  # noqa: SLF001


def test_transport_resume_keeps_media_position_without_decoder_flush(qapp):
    bar = _bar(qapp)
    ctrl = _FakeController()
    bar.attach_playback_controller(ctrl)
    bar.set_time(1000)
    bar.play()
    ctrl._pos = 1047  # Media clock has advanced beyond the last slider update.
    bar.pause()
    ctrl.seeks.clear()
    bar.play()
    assert ctrl.position() == 1047
    assert ctrl.seeks == []
    assert bar._tick_anchor_ms == 1047
    bar.pause()




@pytest.mark.parametrize(
    ("ms", "fmt", "expected"),
    [
        (261_153, "display", "04:21.15"),
        (261_153, "milliseconds_clock", "04:21.153"),
        (261_153, "lrc", "[04:21.15]"),
        (261_153, "milliseconds", "261153"),
        (59_999, "display", "00:59.99"),
        (6_000_000, "display", "100:00.00"),
        (0, "milliseconds_clock", "00:00.000"),
    ],
)
def test_format_timecode_formats(ms, fmt, expected):
    assert tb.format_timecode(ms, fmt) == expected


def test_timecode_click_copies_displayed_time_and_flashes(qapp):
    bar = _bar(qapp)
    bar.set_time(4_321)
    QApplication.clipboard().clear()
    bar._timecode.copyRequested.emit()  # noqa: SLF001
    assert QApplication.clipboard().text() == "00:04.32"
    assert bar._timecode.text() == tb.t("已复制")  # noqa: SLF001
    # Playback keeps moving during the flash; the label shows the latest time after it.
    bar.set_time(5_000)
    assert bar._timecode.text() == tb.t("已复制")  # noqa: SLF001
    bar._copy_flash_timer.stop()  # noqa: SLF001
    bar._end_copy_flash()  # noqa: SLF001
    assert bar._timecode.text() == "00:05.00"  # noqa: SLF001


def test_timecode_menu_copies_time_when_menu_opened(qapp):
    from PyQt6.QtTest import QTest

    bar = _bar(qapp)
    bar.set_duration(400_000)
    bar.set_time(261_153)
    menu = bar._build_timecode_menu(bar.current_time_ms)  # noqa: SLF001
    actions = {action.data(): action for action in menu.actions()}
    assert list(actions) == list(tb.TIMECODE_COPY_FORMATS)
    bar.set_time(300_000)  # time moves on while the menu is open
    actions["lrc"].trigger()
    assert QApplication.clipboard().text() == "[04:21.15]"
    # Let Windows service OLE clipboard requests between the two simulated clicks.
    QTest.qWait(30)
    actions["milliseconds"].trigger()
    assert QApplication.clipboard().text() == "261153"
    assert "04:21.153" in actions["milliseconds_clock"].text()
    menu.deleteLater()
