"""特效舞台：时间分段、单看一项、边播边取帧，以及和演出轨、设置区的配合。"""

from __future__ import annotations

import os
import threading
import time

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QImage, QMouseEvent
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication

from krok_helper.subtitle_render.domain.line_effects import LineEffects
from krok_helper.subtitle_render.domain.models import Style, SubtitleStyleScheme
from krok_helper.subtitle_render.domain.timing import TimingChar, TimingLine, TimingTrack
from krok_helper.subtitle_render.frontend.properties import property_panel as pp
from krok_helper.subtitle_render.frontend.properties.controls import stage_feed as sf
from krok_helper.subtitle_render.frontend.properties.controls.effect_stage import EffectStage
from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_service import SkiaThumbnailService
from krok_helper.subtitle_render.frontend.properties.controls.stage_lyrics import line_lyric, sample_lyric
from krok_helper.subtitle_render.native.skia_thumbnails import ThumbnailRow
from krok_helper.subtitle_render.settings.preferences import EffectViewPreferences


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


def _wait(app, condition, limit=8.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        app.processEvents()
        if condition():
            return
        time.sleep(.002)
    raise AssertionError("等待超时")


class _Renderer:
    """记下打开的场景和取帧顺序，不起 sidecar。``row_width`` 是假装量出来的行宽。"""

    def __init__(self, fail=None, gate=None, row_width=0, **_options):
        self.opened, self.batches, self.closed, self.fail, self.gate = [], [], 0, fail, gate
        self.row_width = row_width

    def start(self):
        pass

    def open(self, clip):
        self.opened.append(clip)
        if self.gate is not None:
            assert self.gate.wait(8)
        if self.fail is not None:
            raise self.fail
        return (ThumbnailRow(0, (0, 490, self.row_width, 100), 0, 0),) if self.row_width else ()

    def frames_at(self, times):
        self.batches.append(list(times))
        image = QImage(8, 4, QImage.Format.Format_RGBA8888)
        image.fill(0xFFFFFFFF)
        return {t: QImage(image) for t in times}

    def close(self):
        self.closed += 1


@pytest.fixture
def fonts(monkeypatch):
    monkeypatch.setattr("krok_helper.subtitle_render.native.skia_font_preparation.iter_prepare_skia_fallbacks",
                        lambda track, style, extras: iter(()))


def _scene(style=None, *, lyric=None, **kwargs):
    return sf.stage_scene(lyric or sample_lyric(style or Style()), 640, 40, output_height=1080, **kwargs)


def _source(style=None):
    lyric = sample_lyric(style or Style())
    return lambda: (lyric, 1080)


def test_timeline_follows_the_signal_countdown_and_round_trips():
    timeline = _scene(Style(lit_enabled=True, signals_duration_ms=4000, entry_anim="fade", entry_lead_ms=600)).timeline
    start, ready, sing, done, end = timeline.bounds
    assert ready - start == 700 and sing - start == 4100  # 倒计时和歌词一起出现
    assert timeline.position(start) == 0 and timeline.position(sing) == 2 and timeline.position(end) == 4
    for ms in (start, ready + 5, sing + 900, done + 40, end):
        assert timeline.time_at(timeline.position(ms)) == pytest.approx(ms)
    # 没有倒计时的时候不空等。
    assert _scene(Style(entry_anim="fade", entry_lead_ms=300)).timeline.bounds[2] < sing
    for effect in ("entry", "lit", "sing", "exit", "line_band", ""):
        first, last = timeline.span(effect)
        assert start <= first < last <= end
    assert timeline.span("exit")[0] < done < timeline.span("exit")[1]


def test_sample_line_can_wipe_backwards():
    """选中反向走字的行时，舞台的样句也倒着走。"""
    assert not _scene().clip.track.lines[0].wipe_reverse
    assert _scene(lyric=sample_lyric(Style(), reverse=True)).clip.track.lines[0].wipe_reverse


def test_sample_line_uses_the_chosen_role():
    """样句套用角色的样式；角色字号更大时画布跟着放大，在舞台上仍是一样大。"""
    style = Style(font_size_px=100, custom_style_schemes={"合唱": SubtitleStyleScheme(font_size_px=200)})
    plain, role = (_scene(lyric=sample_lyric(style, name)) for name in ("", "合唱"))
    assert {char.role_label for char in plain.clip.track.lines[0].chars} == {None}
    assert {char.role_label for char in role.clip.track.lines[0].chars} == {"合唱"}
    assert (plain.width, role.width) == (1600, 3200) and plain.clip.pixel_size[0] == role.clip.pixel_size[0]
    assert plain.timeline == role.timeline


def test_long_line_is_scaled_down_to_fit(qapp, fonts):
    """量出来放不下时放宽画布；同一行再改设置直接用上次的宽度，不用量两遍。"""
    renderer = _Renderer(row_width=3000)
    widget = EffectStage(feed=sf.StageFeed(lambda: renderer))
    try:
        widget.resize(520, widget.height_for(520))
        widget.set_source(_source(Style(font_size_px=100)))
        widget.show()
        _wait(qapp, lambda: widget._shown is not None)
        first, fitted = renderer.opened
        assert first.logical_size[0] < 3000 < fitted.logical_size[0] <= 3500
        assert fitted.pixel_size[0] == first.pixel_size[0]
        assert widget._shown.scene.clip is fitted and widget._shown.scene.timeline == widget._scene.timeline
        assert widget._shown.lyric_bounds == pytest.approx((490 * fitted.dpr, 590 * fitted.dpr))
        widget.set_source(_source(Style(font_size_px=100, fx_particle_count=3)))
        _wait(qapp, lambda: widget._shown.revision == 2)
        assert len(renderer.opened) == 3 and renderer.opened[2].logical_size == fitted.logical_size
        # 换成短的一行，恢复正常字号。
        renderer.row_width = 400
        widget.set_source(lambda: (line_lyric(Style(font_size_px=100), TimingTrack(lines=[
            TimingLine(chars=[TimingChar("夢", 5000)], end_ms=5600)]), 0, LineEffects()), 1080))
        _wait(qapp, lambda: widget._shown.revision == 3)
        assert widget._shown.scene.clip.logical_size == first.logical_size
        assert widget._ms == pytest.approx(widget._shown.scene.timeline.bounds[0], abs=120)  # 换了一行就从头放
    finally:
        widget.close()
        widget._feed.close()


def test_solo_keeps_only_the_selected_effect():
    style = Style(entry_anim="petal", exit_anim="fade", sing_fx="twinkle", scanline_enabled=True, volume_enabled=True,
                  lit_enabled=True, line_band_enabled=True, karaoke_stroke_flash=True, wipe_feather_px=12)
    full = _scene(style).clip.style
    assert full.volume_enabled and full.lit_enabled and full.line_band_enabled and full.sing_fx == "twinkle"
    only = _scene(style, solo="sing").clip.style
    assert only.sing_fx == "twinkle" and only.entry_anim == only.exit_anim == "none"
    assert not (only.scanline_enabled or only.volume_enabled or only.lit_enabled or only.line_band_enabled)
    assert only.wipe_feather_px == 12 and only.karaoke_stroke_flash
    plain = _scene(style, solo="entry").clip.style
    assert plain.entry_anim == "petal" and plain.karaoke_anim == plain.sing_fx == "none" and plain.wipe_feather_px == 0
    assert not plain.karaoke_stroke_flash
    assert set(sf._EFFECT_OFF) == set(EffectTrackKeys())


def EffectTrackKeys():
    from krok_helper.subtitle_render.frontend.properties.controls.effect_track import SLOTS

    return SLOTS


def test_canvas_keeps_the_output_height_so_scaled_effects_match_the_export():
    for output_height in (1080, 2160):
        clip = sf.stage_scene(sample_lyric(Style(font_size_px=100)), 640, 40, output_height=output_height).clip
        assert clip.logical_size == (1600, output_height) and clip.pixel_size[0] == 640


def test_frames_start_at_the_playhead_and_fill_only_the_loop(qapp, fonts):
    renderer = _Renderer()
    feed = sf.StageFeed(lambda: renderer)
    ready = []
    feed.framesReady.connect(ready.append)
    try:
        scene = _scene()
        feed.set_active(True)
        feed.seek(2.5, "sing")
        feed.show(scene)
        times = scene.clip.times_ms
        first, last = scene.timeline.span("sing")
        expected = [t for t in times if first - sf.FRAME_STEP_MS < t <= last]
        # 播到末尾之后从这一段的开头接上；这一段画完，再趁空把其余的画好，换特效时马上能播。
        _wait(qapp, lambda: ready and len(ready[-1].images) == len(times))
        middle = scene.timeline.time_at(2.5)
        assert middle - sf.FRAME_STEP_MS < renderer.batches[0][0] <= middle
        drawn = [t for batch in renderer.batches for t in batch]
        assert sorted(drawn[:len(expected)]) == expected and sorted(drawn) == list(times)
        assert len(renderer.opened) == 1
    finally:
        feed.close()
    assert renderer.closed == 1


def test_latest_scene_wins_and_a_failure_does_not_block_the_next_one(qapp, fonts):
    gate = threading.Event()
    renderers = [_Renderer(gate=gate), _Renderer(fail=RuntimeError("x")), _Renderer()]
    pending = list(renderers)
    feed = sf.StageFeed(lambda: pending.pop(0))
    ready, failed = [], []
    feed.framesReady.connect(ready.append)
    feed.failed.connect(failed.append)
    try:
        feed.set_active(True)
        scenes = [_scene(Style(fx_particle_count=n)) for n in (1, 2, 3)]
        feed.show(scenes[0])
        _wait(qapp, lambda: renderers[0].opened)
        for scene in scenes[1:]:
            newest = feed.show(scene)
            qapp.processEvents()
        gate.set()
        _wait(qapp, lambda: ready and ready[-1].revision == newest)
        assert [clip.style.fx_particle_count for clip in renderers[0].opened] == [1, 3]

        renderers[0].fail = RuntimeError("x")
        broken = feed.show(_scene(Style(fx_particle_count=4)))
        _wait(qapp, lambda: broken in failed)
        pending[:] = [renderers[2]]
        again = feed.show(_scene(Style(fx_particle_count=5)))
        _wait(qapp, lambda: ready[-1].revision == again)
        assert renderers[0].closed == 1 and failed == [broken]
    finally:
        gate.set()
        feed.close()


def test_expensive_frames_outside_the_loop_wait_until_needed(qapp, fonts, monkeypatch):
    monkeypatch.setattr(sf, "_PREFETCH_COST_MS", -1)
    feed = sf.StageFeed(_Renderer)
    ready = []
    feed.framesReady.connect(ready.append)
    try:
        feed.set_active(True)
        feed.seek(2.5, "sing")
        scene = _scene()
        feed.show(scene)
        first, last = scene.timeline.span("sing")
        expected = [t for t in scene.clip.times_ms if first - sf.FRAME_STEP_MS < t <= last]
        _wait(qapp, lambda: ready and len(ready[-1].images) == len(expected))
        assert not feed._next_times()
        feed.seek(3.6, "exit")
        _wait(qapp, lambda: len(ready[-1].images) > len(expected))
    finally:
        feed.close()


def test_recent_scenes_come_back_without_drawing_again(qapp, fonts):
    """换到另一个角色再换回来，直接用刚才画好的。"""
    renderer = _Renderer()
    feed = sf.StageFeed(lambda: renderer)
    ready = []
    feed.framesReady.connect(ready.append)
    try:
        feed.set_active(True)
        scenes = {name: _scene(Style(fx_particle_count=index)) for index, name in enumerate("ab", 1)}
        for name in "ab":
            revision = feed.show(scenes[name], name)
            _wait(qapp, lambda: ready and ready[-1].revision == revision
                  and len(ready[-1].images) == len(scenes[name].clip.times_ms))
        batches = len(renderer.batches)
        revision = feed.show(scenes["a"], "a")
        _wait(qapp, lambda: ready[-1].revision == revision)
        assert ready[-1].scene.clip.style.fx_particle_count == 1
        assert len(renderer.batches) == batches and len(renderer.opened) == 2
        # 只留最近几个。
        for index in range(sf._RECENT_SCENES + 2):
            revision = feed.show(scenes["b"], index)
            _wait(qapp, lambda: ready[-1].revision == revision)
        assert len(feed._recent) == sf._RECENT_SCENES
    finally:
        feed.close()


def test_renderer_stays_open_while_the_stage_is_visible(qapp, fonts, monkeypatch):
    """看得到舞台时一直开着渲染进程，改设置不用等它重新启动；看不到以后才关。"""
    monkeypatch.setattr(sf, "_IDLE_CLOSE_S", 0)
    made = []
    feed = sf.StageFeed(lambda: made.append(_Renderer()) or made[-1])
    ready = []
    feed.framesReady.connect(ready.append)
    try:
        feed.set_active(True)
        _wait(qapp, lambda: made)  # 还没有内容就先把进程开好
        feed.show(_scene())
        _wait(qapp, lambda: ready and len(ready[-1].images) == len(ready[-1].scene.clip.times_ms))
        time.sleep(.05)
        assert not made[0].closed and len(made) == 1
        feed.set_active(False)
        _wait(qapp, lambda: made[0].closed)
        feed.set_active(True)
        _wait(qapp, lambda: len(made) == 2)
    finally:
        feed.close()


def test_stage_follows_the_gpu_switch_and_falls_back_to_cpu(qapp, fonts, monkeypatch):
    made = []

    class Renderer(_Renderer):
        def __init__(self, *, selection):
            super().__init__()
            self.target = selection.target
            made.append(self)

        def open(self, clip):
            if self.target == "gpu" and clip.style.fx_particle_count == 7:
                raise RuntimeError("device lost")
            return super().open(clip)

    monkeypatch.setattr("krok_helper.subtitle_render.native.skia_thumbnails.SkiaThumbnailRenderer", Renderer)
    feed = sf.StageFeed()
    ready, failed = [], []
    feed.framesReady.connect(ready.append)
    feed.failed.connect(failed.append)

    def show(count):
        revision = feed.show(_scene(Style(fx_particle_count=count)))
        _wait(qapp, lambda: ready and ready[-1].revision == revision)
        return made[-1].target

    try:
        feed.set_active(True)
        assert show(1) == "gpu"
        feed.set_gpu_enabled(False)
        assert show(2) == "raster" and made[0].closed
        feed.set_gpu_enabled(True)
        assert show(3) == "gpu"
        # 显卡出错时同一个场景改用 CPU 画，之后也不再用这块显卡。
        assert show(7) == "raster" and show(4) == "raster" and not failed
        feed.set_gpu_enabled(True)
        assert show(5) == "gpu"
    finally:
        feed.close()


def test_frame_budget_keeps_the_frames_about_to_play(qapp, fonts, monkeypatch):
    monkeypatch.setattr(sf, "_FRAME_BUDGET_BYTES", 8 * 4 * 4 * 40)
    monkeypatch.setattr(sf, "_AHEAD_FRAMES", 24)
    feed = sf.StageFeed(_Renderer)
    ready = []
    feed.framesReady.connect(ready.append)
    try:
        feed.set_active(True)
        feed.show(_scene())
        for position in (0.0, 2.5):
            feed.seek(position, "")
            _wait(qapp, lambda: ready and all(
                t in ready[-1].images for t in ready[-1].order(
                    ready[-1].scene.timeline.time_at(position), ready[-1].scene.timeline.span(""))[:24]))
            assert ready[-1].nbytes <= sf._FRAME_BUDGET_BYTES
    finally:
        feed.close()


@pytest.fixture
def stage(qapp, fonts):
    widget = EffectStage(feed=sf.StageFeed(_Renderer))
    widget.resize(520, widget.height_for(520))
    widget.set_effect("sing")
    widget.set_source(_source())
    widget.show()
    _wait(qapp, lambda: widget._shown is not None)
    yield widget
    widget.close()
    widget._feed.close()


def test_stage_plays_the_selected_part_and_keeps_its_place_when_settings_change(qapp, stage):
    timeline = stage._shown.scene.timeline
    assert stage._ms >= timeline.span("sing")[0]
    _wait(qapp, lambda: stage._ms > timeline.span("sing")[0] + 60)

    stage.toggle_playing()
    stage.seek(timeline.time_at(2.5))
    held = stage._ms
    revision = stage._shown.revision
    # 倒计时把开唱推后，画面仍停在演唱的同一处。
    stage.set_source(_source(Style(lit_enabled=True, signals_duration_ms=5000)))
    _wait(qapp, lambda: stage._shown.revision > revision)
    assert stage._ms > held and stage.progress.position() == stage._ms
    assert stage._shown.scene.timeline.position(stage._ms) == pytest.approx(2.5, abs=.01)
    assert not stage.is_playing()

    stage.set_effect("exit")
    assert stage._shown.scene.timeline.position(stage._ms) == pytest.approx(3, abs=.2)
    stage.solo_button.click()
    _wait(qapp, lambda: not stage._shown.scene.clip.style.lit_enabled)


def test_stage_stops_working_while_hidden(qapp, stage):
    stage.hide()
    revision = stage._revision
    stage.set_source(_source(Style(fx_particle_count=3)))
    qapp.processEvents()
    assert not stage._timer.isActive() and stage._revision == revision
    stage.show()
    _wait(qapp, lambda: stage._revision > revision)


def test_clicking_the_picture_plays_and_pauses(qapp, stage):
    """和预览窗口一样，画面上任意空白处都能点；按钮和进度条照旧做自己的事。"""
    window, left, right = stage.windowHandle(), Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton
    bottom = stage.progress.y() - 1
    blank = QPoint((stage.picker.geometry().right() + stage.loop_button.x()) // 2, stage.play_button.geometry().center().y())
    playing = True
    for point in (stage.rect().center() / 2, QPoint(1, 1), QPoint(stage.width() - 2, 1), blank, QPoint(260, bottom)):
        QTest.mouseClick(window, left, pos=point)
        playing = not playing
        assert stage.is_playing() is playing, point
    QTest.mouseDClick(window, left, pos=QPoint(200, 20))
    assert stage.is_playing() is playing

    QTest.mouseClick(window, right, pos=QPoint(200, 20))
    for released in (QPoint(200, -30), QPoint(200, stage.progress.geometry().center().y())):
        QTest.mousePress(window, left, pos=QPoint(200, 20))
        QTest.mouseRelease(window, left, pos=released)
    QTest.mouseClick(window, left, pos=stage.solo_button.geometry().center())
    QTest.mouseClick(window, left, pos=stage.progress.geometry().center())
    assert stage.is_playing() is playing and stage.solo_button.isChecked()
    QTest.mouseClick(window, left, pos=stage.play_button.geometry().center())
    assert stage.is_playing() is not playing


def _drag(widget, x, kind=QEvent.Type.MouseButtonPress):
    point = QPointF(x, 10)
    QApplication.sendEvent(widget, QMouseEvent(
        kind, point, widget.mapToGlobal(point), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))


def test_progress_bar_shows_and_moves_the_playhead(qapp, stage):
    """进度条就在舞台里：显示位置和已画好的部分，点击、拖动、方向键都能移动。"""
    bar = stage.progress
    timeline = stage._shown.scene.timeline
    assert stage.isAncestorOf(bar) and bar.geometry().bottom() == stage.rect().bottom()
    start, end = timeline.bounds[0], timeline.bounds[-1]
    _wait(qapp, lambda: bar.ready_ranges() and bar.ready_ranges()[-1][1] >= timeline.bounds[3])
    stage.toggle_playing()
    middle = timeline.time_at(2.5)
    _drag(bar, bar.x_at(middle))
    assert bar.is_dragging() and bar.position() == stage._ms == pytest.approx(middle, abs=1)
    _drag(bar, bar.width() + 50, QEvent.Type.MouseMove)
    assert bar.position() == end
    _drag(bar, 0, QEvent.Type.MouseButtonRelease)
    assert not bar.is_dragging()
    QTest.keyClick(bar, Qt.Key.Key_Home)
    QTest.keyClick(bar, Qt.Key.Key_Right)
    assert bar.position() == start + 100


def test_progress_bar_moves_at_an_even_speed(qapp, stage):
    """同样的时间走同样的距离，跨过阶段的分界也一样；很短的阶段名称互相不重叠。"""
    bar = stage.progress
    for bounds in (stage._shown.scene.timeline.bounds, (900, 1200, 7200, 9200, 10_000), (900, 1200, 1600, 9000, 9800)):
        bar.set_position(bounds[0], (bounds[0], bounds[-1]), bounds)
        points = [bar.x_at(ms) for ms in range(bounds[0], bounds[-1], 100)]
        steps = [after - before for before, after in zip(points, points[1:])]
        assert max(steps) - min(steps) < 1e-6
        assert bar.ms_at(bar.x_at(bounds[2])) == pytest.approx(bounds[2])
        boxes = [bar.label_boxes()[index] for index in sorted(bar.label_boxes())]
        assert len(boxes) >= (4 if bounds[2] > 2000 else 3)  # 两段都太短时，更短的那段可以不写名称
        assert all(left.right() < right.left() for left, right in zip(boxes, boxes[1:]))
        assert boxes[0].left() >= 0 and boxes[-1].right() <= bar.width()


def _frames(count, cost_ms, missing=(), **changes):
    """入场从头开始，画好了前 ``count`` 帧。"""
    scene = _scene()
    times = scene.clip.times_ms
    frames = sf.StageFrames(1, scene, cost_ms=cost_ms, **changes)
    frames.images = {t: None for index, t in enumerate(times[:count]) if index not in missing}
    return frames, times[0], (times[0], times[-1])


def test_playback_waits_until_rendering_can_keep_up():
    """画得比播得快时攒几帧就开始；画得慢时要先画好追不上的部分。"""
    def readiness(*args, **kwargs):
        frames, start, span = _frames(*args, **kwargs)
        return frames.readiness(start, span)

    total = len(_scene().clip.times_ms)
    assert readiness(0, 5) == 0 and readiness(sf._READY_FRAMES, 5) == 1
    # 每帧要画三倍播放时间：只攒几帧会断，画好大半才够。
    slow = 3 * sf.FRAME_STEP_MS
    values = [readiness(count, slow) for count in range(0, total + 1, 5)]
    assert values == sorted(values) and values[0] == 0 and values[2] < .2
    enough = next(count for count in range(total) if readiness(count, slow) == 1)
    left = total - enough
    assert left * slow <= total * sf.FRAME_STEP_MS
    # 眼前缺一帧就不能播；内存放不下整段时，攒够固定长度就播。
    assert readiness(total, 5, missing=(0,)) == 0 and readiness(total, slow) == 1
    assert readiness(sf._AHEAD_FRAMES, slow, capped=True) == 1


def test_stage_holds_the_picture_and_says_loading_until_ready(qapp, fonts):
    """来不及画时停在原处显示「加载中」，画好以后自动开始播放。"""
    gate = threading.Event()
    widget = EffectStage(feed=sf.StageFeed(lambda: _Renderer(gate=gate)))
    try:
        widget.resize(520, widget.height_for(520))
        widget.set_effect("sing")
        widget.set_source(_source())
        widget.show()
        assert widget.is_loading() and widget.notice.isHidden()  # 刚开始等，先不闪提示
        _wait(qapp, lambda: not widget.notice.isHidden())
        assert widget.notice.text().startswith("加载中")
        assert widget._ms == 0
        gate.set()
        _wait(qapp, lambda: not widget.is_loading())
        start = widget._ms
        _wait(qapp, lambda: widget._ms > start and widget.notice.isHidden())

        # 播放途中换了设置，新画面没攒够之前不往前走。
        gate.clear()
        widget.set_source(_source(Style(fx_particle_count=3)))
        _wait(qapp, lambda: widget._shown.revision != widget._revision)
        assert widget.is_loading()
        gate.set()
        _wait(qapp, lambda: not widget.is_loading())
        assert widget._shown.scene.clip.style.fx_particle_count == 3
    finally:
        gate.set()
        widget.close()
        widget._feed.close()


@pytest.fixture
def effects_panel(qapp, fonts, monkeypatch):
    monkeypatch.setattr(SkiaThumbnailService, "enabled", staticmethod(lambda: True))
    monkeypatch.setattr("krok_helper.subtitle_render.native.skia_thumbnails.SkiaThumbnailRenderer", _Renderer)
    panel = pp.PropertyPanel()
    panel.resize(920, 620)
    panel.setCurrentIndex(pp.property_page_index("effects"))
    panel.show()
    qapp.processEvents()
    yield panel
    panel._effect_board.stage._feed.close()
    panel.close()


def test_effect_view_adapts_without_changing_selection_or_project(qapp, effects_panel):
    panel = effects_panel
    board = panel._effect_board
    stage, track, jump, tools = board.stage, board.track, board.jump, board.scope_bar
    view_changes, edits = QSignalSpy(panel.effectViewChanged), QSignalSpy(panel.styleChanged)
    assert stage.height() == 120 and stage.width() == board.width()
    assert stage.play_button.y() >= stage.progress.y()
    assert track.isHidden() and jump.isVisible() and tools.overview.isVisible()
    jump.chips["entry"].setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(jump.chips["entry"], Qt.Key.Key_Right)
    assert board.current() == "volume"
    jump.chips["line_band"].click()
    qapp.processEvents()
    area = panel.widget(panel.currentIndex())
    assert area.verticalScrollBar().value() == 0
    assert board.sections["line_band"].mapTo(area.viewport(), QPoint()).y() < 240

    panel.resize(1195, 620)
    _wait(qapp, lambda: track.isVisible() and track.y() == stage.y())
    assert jump.isHidden() and tools.overview.isHidden()
    assert stage.geometry().right() < track.x() and stage.height() == track.height()
    assert board.sections["line_band"].width() == board.width()
    area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
    assert track.mapTo(area.viewport(), QPoint()).y() == stage.mapTo(area.viewport(), QPoint()).y() == 0
    assert jump.isHidden()
    area.verticalScrollBar().setValue(0)
    panel.resize(520, 620)
    _wait(qapp, lambda: jump.isVisible() and track.isHidden())
    assert stage.height() == 150 and stage.play_button.y() < stage.progress.y()
    assert board.current() == track.current() == "line_band"
    assert not len(view_changes) and not len(edits)


def test_inline_preview_centers_the_lyric_and_readings_without_following_particles(effects_panel):
    stage = effects_panel._effect_board.stage
    scene = _scene(Style(font_size_px=100))
    row = ThumbnailRow(0, (0, 490, 800, 100), 0, 0, readings=((0, 440, 60, 40),))
    bounds = scene.lyric_bounds(row)
    assert bounds == pytest.approx((427.5 * scene.clip.dpr, 590 * scene.clip.dpr))

    # 正文框在画布中间，上方有注音。紧凑舞台保留字号，裁帧范围的变化不移动文字。
    canvas = (stage.width(), 400)
    image = QImage(240, 70, QImage.Format.Format_RGBA8888)
    line = stage._frame_rect((image, (100, 155)), canvas, (155, 225))
    assert line.width() == image.width() and line.left() == 100
    assert 0 < line.top() == pytest.approx(stage.play_button.y() - line.bottom())
    assert stage.play_button.y() - line.bottom() < 14
    particle = stage._frame_rect((image, (90, 109)), canvas, (155, 225))
    assert particle.top() + 46 == line.top()
    # 上下双层注音超高时才等比缩放，整行仍在播放控件之上。
    tall = QImage(240, 110, QImage.Format.Format_RGBA8888)
    both = stage._frame_rect((tall, (100, 145)), canvas, (145, 255))
    assert 0 < both.top() < both.bottom() < stage.play_button.y()
    assert both.width() / both.height() == pytest.approx(tall.width() / tall.height())


def test_small_manual_preview_height_survives_wrapping_controls(qapp, effects_panel):
    panel = effects_panel
    stage = panel._effect_board.stage
    view = EffectViewPreferences.from_data({"height": 128, "pinned": False})
    assert view.height == 128
    panel.set_effect_view(view)
    for width, expected in ((920, 128), (520, 138), (920, 128)):
        panel.resize(width, 620)
        _wait(qapp, lambda: stage.height() == expected)
        assert panel.effect_view == view


def test_preview_controls_keep_manual_height_pin_and_overview(qapp, effects_panel):
    panel = effects_panel
    board = panel._effect_board
    tools, stage = board.scope_bar, board.stage
    edits = QSignalSpy(panel.styleChanged)
    panel.select_effect("line_band")
    area = panel.widget(panel.currentIndex())
    scroll = area.verticalScrollBar()
    tools.expand.click()
    _wait(qapp, lambda: stage.height() == 214)
    grip = stage._grip
    QTest.mousePress(grip, Qt.MouseButton.LeftButton, pos=QPoint(50, 2))
    QTest.mouseMove(grip, QPoint(50, 32))
    QTest.mouseRelease(grip, Qt.MouseButton.LeftButton, pos=QPoint(50, 2))
    _wait(qapp, lambda: stage.height() == 244)
    tools.pin.click()
    tools.overview.click()
    panel.resize(1195, 620)
    qapp.processEvents()
    assert stage.width() == board.width() and board.track.y() > stage.geometry().bottom()
    scroll.setValue(scroll.maximum())
    assert stage.mapTo(area.viewport(), QPoint()).y() + stage.height() <= 0
    assert board.jump.mapTo(area.viewport(), QPoint()).y() == 0
    scroll.setValue(0)
    tools.collapse.click()
    qapp.processEvents()
    assert stage.isHidden() and not stage._timer.isActive() and board._stage_slot.isHidden()
    assert board.track.isVisible() and tools.restore.isVisible()
    assert panel.effect_view == EffectViewPreferences(collapsed=True, pinned=False, overview=True, height=244)
    tools.restore.click()
    _wait(qapp, lambda: stage.isVisible() and stage.height() == 244)
    assert not tools.pin.isChecked() and stage._timer.isActive()
    QTest.mouseDClick(grip, Qt.MouseButton.LeftButton, pos=QPoint(50, 2))
    _wait(qapp, lambda: stage.y() == board.track.y())
    assert not panel.effect_view.height and panel.effect_view.overview
    panel.resize(920, 620)
    _wait(qapp, lambda: board.track.y() > stage.geometry().bottom())
    tools.overview.click()
    tools.pin.click()
    assert panel.effect_view == EffectViewPreferences()
    assert not len(edits)


def test_compact_navigation_tracks_scope_selection_and_language(effects_panel, qapp, monkeypatch):
    from krok_helper import localization
    from krok_helper.subtitle_render.frontend.properties.text import t

    panel = effects_panel
    board, tools = panel._effect_board, panel._effect_board.scope_bar
    stage, jump = board.stage, board.jump
    panel.set_style(Style(custom_style_schemes={"甲": SubtitleStyleScheme()}))
    panel.set_roles(["甲"])
    board.set_scope("role")
    qapp.processEvents()
    assert tools.presets.isVisible()
    assert panel._effect_preset_library_btn.isEnabled()
    assert not panel._effect_preset_save_btn.isEnabled()
    assert {key for key, chip in jump.chips.items() if chip.isVisible()} == {"entry", "sing", "exit", "image"}
    jump.chips["sing"].click()
    assert board.roles.sections["sing"].isVisible()
    board.set_scope("lines")
    assert tools.empty.isVisible() and not any(w.isVisible() for w in (stage, jump, tools.pin))
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("字", i)], end_ms=i + 500) for i in (0, 1000)])
    panel.set_effect_lines((0, 1), (LineEffects(), LineEffects()), track)
    stage.picker.next.click()
    assert not jump.chips["line_band"].isEnabled()
    assert tools.presets.isHidden() and stage.isVisible()
    tools.pin.click()
    style_edits, line_edits = QSignalSpy(panel.styleChanged), QSignalSpy(panel.lineEffectsEdited)
    view_changes = QSignalSpy(panel.effectViewChanged)
    for locale in ("en_US", "ja_JP", "zh_CN"):
        before = len(view_changes)
        catalog = None if locale == "zh_CN" else localization.load_catalog(locale)
        monkeypatch.setattr(localization, "_catalog", catalog)
        pp.retranslate_properties(panel)
        for width in (320, 620, 920):
            panel.resize(width, 700)
            # 切换语言时选行文字和按钮会分别请求重新排版。
            _wait(qapp, lambda: stage.picker.width() >= stage.picker.sizeHint().width()
                  and jump.height() == board._nav_slot.height() == jump.height_for(board.width())
                  and jump.geometry().bottom() < board.lines.sections["sing"].y())
            assert tools.pin.toolTip() == tools.pin.accessibleName() == t("特效预览吸顶")
            assert jump.chips["sing"].text() == t("唱字动画")
            assert board.preview_row() == 1 and board.current() == "sing"
            assert all(jump.rect().contains(chip.geometry()) and chip.width() > chip.text_width()
                       for chip in jump.chips.values())
        board.set_scope("all")
        assert tools.presets.isVisible() and len(view_changes) == before
        tools.collapse.click()
        panel.resize(320, 700)
        for overview in (False, True):
            assert panel.effect_view.overview is overview
            _wait(qapp, lambda: all(button.width() >= button.sizeHint().width()
                                    for button in (tools.overview, tools.restore)))
            tools.overview.click()
        tools.restore.click()
        board.set_scope("lines")
        assert len(view_changes) == before + 4
    assert not len(style_edits) and not len(line_edits)


def test_stage_stays_on_top_while_long_settings_scroll(qapp, fonts, monkeypatch):
    monkeypatch.setattr(SkiaThumbnailService, "enabled", staticmethod(lambda: True))
    monkeypatch.setattr("krok_helper.subtitle_render.native.skia_thumbnails.SkiaThumbnailRenderer", _Renderer)
    panel = pp.PropertyPanel()
    try:
        panel.resize(520, 700)
        panel.setCurrentIndex(pp.property_page_index("effects"))
        panel.show()
        panel.select_effect("line_band")
        qapp.processEvents()
        board = panel._effect_board
        area = panel.widget(panel.currentIndex())
        bar = area.verticalScrollBar()
        _wait(qapp, lambda: bar.maximum() > 200)

        def top():
            return board.stage.mapTo(area.viewport(), board.stage.rect().topLeft()).y()

        def pinned():
            """停在顶端、整块都看得到，并且大半高度留给设置。"""
            view = area.viewport().height()
            minimum = board.stage.minimum_height_for(board.width())
            return top() == 0 and minimum <= board.stage.height() <= max(view * .4, minimum)

        assert top() > 0
        # 常见的窗口高度都要固定住。
        for height in (700, 560, 420):
            panel.resize(520, height)
            qapp.processEvents()
            for value in (bar.maximum(), bar.maximum() // 2):
                bar.setValue(value)
                assert pinned(), (height, value, board.stage.geometry())
        panel.resize(960, 560)
        bar.setValue(0)
        qapp.processEvents()
        _wait(qapp, lambda: not board.stage._settle.isActive())
        revision = board.stage._revision
        bar.setValue(top() + 20)
        assert top() == 0 and board.stage.height() == board._stage_slot.height() == 120
        bar.setValue(bar.maximum())
        assert pinned()
        bar.setValue(0)
        qapp.processEvents()
        assert board.stage.geometry() == board._stage_slot.geometry()
        _wait(qapp, lambda: not board.stage._settle.isActive())
        assert board.stage._revision == revision  # 只裁掉空白，不重新渲染
        # 手动放大后纵向空间不足时逐渐裁掉空白，回到顶部恢复用户选的高度。
        board._resize_preview(360)
        qapp.processEvents()
        bar.setValue(top() + 10)
        assert top() == 0 and board.stage.height() == 350
        bar.setValue(0)
        assert board.stage.height() == panel.effect_view.height == 360
        # 很矮的窗口里不固定，留出地方看设置。
        panel.resize(520, 260)
        qapp.processEvents()
        bar.setValue(bar.maximum())
        qapp.processEvents()
        assert top() < 0
        # 改设置就换新的画面，工程不会被舞台改动。
        revision = board.stage._revision
        style = panel.subtitle_style
        board.stage.solo_button.click()
        _wait(qapp, lambda: board.stage._revision > revision)
        assert panel.subtitle_style is style
    finally:
        panel._effect_board.stage._feed.close()
        panel.close()


def test_gpu_preview_switch_reaches_the_stage(qapp, monkeypatch):
    """主窗口的「使用 GPU 渲染字幕预览」和运行中的回退都会传到舞台，特效页还没建好时先记着。"""
    from krok_helper.subtitle_render.frontend.preview.preview_panel import PreviewPanel

    class Renderer(_Renderer):
        def __init__(self, *, selection):
            super().__init__()

    monkeypatch.setattr(SkiaThumbnailService, "enabled", staticmethod(lambda: True))
    monkeypatch.setattr("krok_helper.subtitle_render.native.skia_thumbnails.SkiaThumbnailRenderer", Renderer)
    panel, preview = pp.PropertyPanel(), PreviewPanel()
    preview.gpuPreviewChanged.connect(panel.set_gpu_preview_enabled)
    try:
        preview.set_gpu_preview_enabled(False)
        panel.setCurrentIndex(pp.property_page_index("effects"))
        feed = panel._effect_board.stage._feed
        assert not feed._gpu
        preview.set_gpu_preview_enabled(True)
        assert feed._gpu
        preview._canvas.skiaFallback.emit("device lost")
        assert not feed._gpu
    finally:
        panel._effect_board.stage._feed.close()
        preview.close()
        panel.close()


def test_effect_names_stay_in_reach_while_long_settings_scroll(qapp, fonts, monkeypatch):
    """演出轨滚走以后，舞台下面有一排特效名：点一下就换，并回到设置的开头。"""
    monkeypatch.setattr(SkiaThumbnailService, "enabled", staticmethod(lambda: True))
    monkeypatch.setattr("krok_helper.subtitle_render.native.skia_thumbnails.SkiaThumbnailRenderer", _Renderer)
    panel = pp.PropertyPanel()
    try:
        panel.set_effect_view(EffectViewPreferences(overview=True))
        for width, height in ((520, 480), (620, 700)):
            panel.resize(width, height)
            panel.setCurrentIndex(pp.property_page_index("effects"))
            panel.show()
            panel.select_effect("scanline")
            board, jump = panel._effect_board, panel._effect_board.jump
            area = panel.widget(panel.currentIndex())
            bar = area.verticalScrollBar()
            bar.setValue(0)
            _wait(qapp, lambda: bar.maximum() > 200)
            assert jump.isHidden()
            bar.setValue(bar.maximum())

            def span(widget):
                top = widget.mapTo(area.viewport(), widget.rect().topLeft()).y()
                return top, top + widget.height()

            assert not jump.isHidden() and span(jump)[0] == span(board.stage)[1]
            assert not any(chip.geometry().intersects(other.geometry()) for chip in jump.chips.values()
                           for other in (*jump.chips.values(), jump.top_button) if other is not chip)
            assert all(jump.rect().contains(chip.geometry()) and chip.width() > chip.text_width()
                       for chip in jump.chips.values())
            for key in ("volume", "lit", "scanline"):
                bar.setValue(bar.maximum())
                jump.chips[key].click()
                _wait(qapp, lambda: 0 <= span(board.sections[key])[0] - span(jump)[1] <= 20)
                qapp.processEvents()
                assert board.current() == key and not jump.isHidden()
                assert span(jump)[1] <= span(board.sections[key])[0]
            jump.top_button.click()
            _wait(qapp, lambda: bar.value() == 0)
            assert jump.isHidden()
    finally:
        panel._effect_board.stage._feed.close()
        panel.close()


@pytest.mark.real_skia
def test_real_sidecar_draws_the_line_and_its_effects(qapp):
    if not os.environ.get("KROK_TEST_SKIA_SIDECAR"):
        pytest.skip("KROK_TEST_SKIA_SIDECAR 未设置")
    from krok_helper.subtitle_render.native.skia_thumbnails import SkiaThumbnailRenderer

    feed = sf.StageFeed(lambda: SkiaThumbnailRenderer(os.environ["KROK_TEST_SKIA_SIDECAR"]))
    ready = []
    feed.framesReady.connect(ready.append)
    try:
        feed.set_active(True)
        feed.seek(1.5, "lit")

        def drawn(style, **kwargs):
            revision = feed.show(_scene(style, **kwargs))
            _wait(qapp, lambda: ready and ready[-1].revision == revision, 20)
            return ready[-1].frame(ready[-1].scene.timeline.time_at(1.5))

        style = Style(lit_enabled=True, line_band_enabled=False)
        lamps, (_, lamps_top) = drawn(style)
        plain, (_, plain_top) = drawn(style, solo="sing")
        assert plain.width() > 100 and plain.height() > 20
        assert lamps_top < plain_top or lamps.size() != plain.size() or lamps != plain

        # 很长的一行缩小到放得下，两端都没有被裁掉。
        text = "君と歩いた長い道のりをいつまでも忘れないでいたいから今日も歌う"
        track = TimingTrack(lines=[TimingLine(
            chars=[TimingChar(char, 9000 + 100 * index, role_label="女" if index > 9 else None)
                   for index, char in enumerate(text)], end_ms=9000 + 100 * len(text))])
        style = Style(custom_style_schemes={"女": SubtitleStyleScheme(fill_color="#FF66AA")})
        image, (left, _) = drawn(None, lyric=line_lyric(style, track, 0, LineEffects()))
        scene = ready[-1].scene
        assert scene.clip.logical_size[0] > scene.width
        assert 0 < left and left + image.width() < scene.clip.pixel_size[0] < left * 2 + image.width() + 20
    finally:
        feed.close()
