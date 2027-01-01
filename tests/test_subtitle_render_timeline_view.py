from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PyQt6.QtGui import QMouseEvent, QNativeGestureEvent, QPointingDevice, QWheelEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from krok_helper.subtitle_render.frontend.editor.timeline_view import (  # noqa: E402
    TrackTimelineView,
    _format_precise_ms,
    _line_block_tooltip,
    _parse_margin_text_ms,
    build_lanes,
)
from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    LineAnimationOverride,
    RubyAnnotation,
    Style,
    TimingChar,
    TimingLine,
    TimingTrack,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _make_track() -> TimingTrack:
    line1 = TimingLine(
        chars=[
            TimingChar("あ", 1000),
            TimingChar("い", 1500, pause_release_ms=1800),
            TimingChar("う", 2200),
        ],
        end_ms=2600,
        singer_label="主唱",
        singer_id=0,
    )
    blank = TimingLine(is_blank=True)
    line2 = TimingLine(
        chars=[TimingChar("か", 4000)],
        end_ms=None,
        singer_label="和声",
        singer_id=1,
    )
    return TimingTrack(lines=[line1, blank, line2])


def test_build_lanes_char_cells_and_blanks() -> None:
    lanes = build_lanes([("主字幕", _make_track())])

    assert len(lanes) == 1
    lane = lanes[0]
    assert lane.name == "主字幕"
    # 空行不产生块
    assert len(lane.blocks) == 2

    block = lane.blocks[0]
    assert block.line_index == 0
    assert block.text == "あいう"
    assert block.singer_id == 0
    assert (block.start_ms, block.end_ms) == (1000, 2600)
    # 字符单元：あ 到下一字符起点；い 被 pause_release 截断；う 到行末
    assert [(c.start_ms, c.end_ms) for c in block.cells] == [
        (1000, 1500),
        (1500, 1800),
        (2200, 2600),
    ]

    # 缺 end_ms 的行用兜底时长
    tail = lane.blocks[1]
    assert (tail.start_ms, tail.end_ms) == (4000, 5000)
    assert tail.singer_id == 1


def test_volume_prefix_matches_window_and_handle_without_moving_lyrics(qapp):
    from krok_helper.subtitle_render.engine.layout.display.schedule import single_line_display_windows

    track = _make_track()
    style = Style(volume_enabled=True, volume_duration_ms=500, line_lead_in_ms=200)
    track.lines[-1].volume_head_override = False
    view = TrackTimelineView()
    view.resize(900, 180)
    view.set_style(style)
    view.set_tracks([("T1", track)])
    windows = single_line_display_windows(track, style)
    assert windows[0][0] == 300
    view.set_display_windows([windows])
    assert view.select_line(0, 0)
    block, tail = view._lanes[0].blocks
    assert block.start_ms == block.volume_cell.start_ms == 500
    assert block.volume_cell.end_ms == block.cells[0].start_ms == 1000
    assert tail.volume_cell is None
    assert view._handle_rects()[0].right() == pytest.approx(view._x_for_ms(500))
    _, rect = view._lane_geometry()[0]
    assert view._hit_test(view._x_for_ms(700), rect.center().y())[2] == block.volume_cell
    track.lines[0].display_start_override_ms = 750
    view.set_display_windows([single_line_display_windows(track, style)])
    # 上屏落在倒数内时隐藏入场把手（不再画 0 宽竖线），音量柱只命中实际可见段。
    assert view._handle_rects()[0] is None
    assert view._lanes[0].blocks[0].visible_start_ms == 750
    assert view._hit_test(view._x_for_ms(600), rect.center().y())[2] is None
    assert view._hit_test(view._x_for_ms(850), rect.center().y())[2] == block.volume_cell
    view.grab()  # Includes a partially clipped prefix in the selected row.


def test_volume_bar_edge_drag_double_click_clamping_restore_and_undo(qapp):
    from krok_helper.subtitle_render.engine.layout.display.schedule import (
        single_line_display_windows,
    )
    from krok_helper.subtitle_render.frontend.editor.edit_history import undo_edit
    from krok_helper.subtitle_render.frontend.editor.timeline_view import (
        _volume_bar_tooltip,
    )
    from krok_helper.subtitle_render.project.load import apply_track_project_data
    from krok_helper.subtitle_render.project.session import _track_project_data

    line0 = TimingLine(
        chars=[TimingChar("あ", 1000), TimingChar("い", 2000)],
        end_ms=4000,
        volume_head_override=False,
    )
    line1 = TimingLine(
        chars=[TimingChar("か", 7000), TimingChar("き", 8000)],
        end_ms=9000,
        volume_head_override=True,
    )
    track = TimingTrack(lines=[line0, line1])
    style = Style(volume_enabled=True, volume_duration_ms=3000, line_lead_in_ms=1000)
    view = TrackTimelineView()
    view.resize(900, 180)
    view.set_style(style)
    view.set_tracks([("T1", track)])
    view.set_duration(12_000)
    # Spacious display window: line1 enters at 3000 (1000ms static wait before
    # 4000..7000 countdown), dashed entry handle covers 3000..4000.
    windows = {0: (0, 4100), 1: (3000, 10000)}
    view.set_display_windows([windows])

    _, rect = view._lane_geometry()[0]
    cy = rect.center().y()
    line0_block, line1_block = view._lanes[0].blocks

    # Character priority: even if line1's volume bar overlaps line0's singing
    # span (3000..4000), clicking line0's character hits line0 first.
    line1.volume_duration_override_ms = 4000
    view.refresh_tracks()
    view.set_display_windows([{0: (0, 4100), 1: (2000, 10000)}])
    hit_lane, hit_block, hit_cell = view._hit_test(view._x_for_ms(3500), cy)
    assert hit_lane == 0
    assert hit_block.line_index == 0
    assert hit_cell == line0_block.cells[1]
    assert view._hit_volume_edge(QPointF(view._x_for_ms(3500), cy)) is None
    view.grab()

    # Reset line1 to global 3000ms (4000..7000) with 1000ms pre-countdown wait.
    line1.volume_duration_override_ms = None
    view.refresh_tracks()
    view.set_display_windows([{0: (0, 4100), 1: (3000, 10000)}])
    assert view._selected is None

    # Hover tooltip reports countdown range, visible range, and clipped amount.
    clipped_tip = _volume_bar_tooltip(view._lanes[0].blocks[1], 5200)
    assert "00:04.000 → 00:07.000" in clipped_tip
    assert "00:05.200 → 00:07.000" in clipped_tip
    assert "1800 ms" in clipped_tip
    assert "1200 ms" in clipped_tip
    full_tip = _volume_bar_tooltip(view._lanes[0].blocks[1], 3000)
    assert "00:04.000 → 00:07.000" in full_tip
    assert "3000 ms" in full_tip
    assert "截掉" not in full_tip

    # Drag volume bar left edge (at 4000): updates volume_duration_override_ms
    # without clobbering display_start_override_ms, and keeps the dashed entry
    # handle visible!
    edits: list[tuple] = []
    window_edits: list[tuple] = []
    view.volumeDurationEdited.connect(lambda *args: edits.append(args))
    view.displayWindowEdited.connect(lambda *args: window_edits.append(args))

    edge_x = view._x_for_ms(4000)
    _click(view, edge_x, cy)
    assert view._drag is not None and view._drag[0] == "volume_edge"
    # Drag right by 1000ms (4000 -> 5000): volume duration becomes 2000ms,
    # dashed entry handle shifts to [4000, 5000] and remains visible!
    _move(view, view._x_for_ms(5000), cy)
    assert track.lines[1].volume_duration_override_ms == 2000
    assert track.lines[1].display_start_override_ms is None
    left_handle = view._handle_rects()[0]
    assert left_handle is not None and left_handle.width() > 0
    assert left_handle.right() == pytest.approx(view._x_for_ms(5000))
    # Drag past singing start -> clamped to 0 ms (entry handle still visible).
    _move(view, view._x_for_ms(8500), cy)
    assert track.lines[1].volume_duration_override_ms == 0
    assert view._handle_rects()[0] is not None
    view.grab()  # 0-width volume bar renders cleanly.
    # Drag left past global 3000ms to 4500ms -> lengthening is allowed!
    _move(view, view._x_for_ms(2500), cy)
    assert track.lines[1].volume_duration_override_ms == 4500
    # Release at 5200 (duration 1800ms) -> emits volumeDurationEdited(old, new).
    _move(view, view._x_for_ms(5200), cy)
    _release(view, view._x_for_ms(5200), cy)
    assert track.lines[1].volume_duration_override_ms == 1800
    assert track.lines[1].display_start_override_ms is None
    assert window_edits == []
    assert edits == [(0, 1, None, 1800)]
    view.grab()

    # Double-click volume bar: pure integer sets per-line duration (ms).
    _double_click(view, view._x_for_ms(6000), cy)
    assert view._margin_editor is not None and not view._margin_editor.isHidden()
    assert view._margin_edit.text() == "1800"
    view._margin_edit.setText("2200")
    view._commit_margin_editor()
    assert track.lines[1].volume_duration_override_ms == 2200
    assert track.lines[1].display_start_override_ms is None
    assert edits[-1] == (0, 1, 1800, 2200)

    # Pure integer > 60_000 clamps to 60_000.
    _double_click(view, view._x_for_ms(6000), cy)
    view._margin_edit.setText("99999")
    view._commit_margin_editor()
    assert track.lines[1].volume_duration_override_ms == 60_000

    # Absolute time format (with ':' or '.') sets countdown start time.
    _double_click(view, view._x_for_ms(6000), cy)
    view._margin_edit.setText("0:05.500")
    view._commit_margin_editor()
    assert track.lines[1].volume_duration_override_ms == 1500

    _double_click(view, view._x_for_ms(6000), cy)
    view._margin_edit.setText("9.5")
    view._commit_margin_editor()
    assert track.lines[1].volume_duration_override_ms == 0

    # Even when overridden to 0 ms, double-clicking just left of singing start
    # re-opens the editor, and "恢复自动" clears volume_duration_override_ms.
    _double_click(view, view._x_for_ms(7000) - 3, cy)
    assert view._margin_editor is not None and not view._margin_editor.isHidden()
    assert view._margin_reset_btn.isEnabled()
    prev_override = track.lines[1].volume_duration_override_ms
    view._margin_reset_btn.click()
    assert track.lines[1].volume_duration_override_ms is None
    assert edits[-1] == (0, 1, prev_override, None)
    assert view._margin_editor.isHidden()

    # Undo replay using the recorded volumeDurationEdited payload restores cleanly.
    undo_stack = [("volume_duration", 0, (1,), (prev_override,), (None,))]
    redo_stack: list = []

    class _HostStub:
        def _restore_volume_duration_rows(self, ti, rows, values):
            for r, v in zip(rows, values):
                track.lines[r].volume_duration_override_ms = v
            return True

    undo_edit(undo_stack, redo_stack, _HostStub())
    assert undo_stack == []
    assert track.lines[1].volume_duration_override_ms == prev_override

    # Project serialization round-trip preserves volume_duration_override_ms.
    track.lines[1].volume_duration_override_ms = 2400
    saved = _track_project_data(track)
    assert saved["line_volume_duration_overrides"] == [None, 2400]
    restored_track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("あ", 1000)], end_ms=4000),
            TimingLine(chars=[TimingChar("か", 7000)], end_ms=9000),
        ]
    )
    apply_track_project_data(restored_track, style, saved)
    assert restored_track.lines[0].volume_duration_override_ms is None
    assert restored_track.lines[1].volume_duration_override_ms == 2400

    view.set_display_windows([single_line_display_windows(track, style)])
    view.grab()


def test_build_lanes_multiple_sources() -> None:
    track = _make_track()
    lanes = build_lanes([("主字幕", track), ("コーラス", track)])
    assert [lane.name for lane in lanes] == ["主字幕", "コーラス"]


def test_cached_timeline_labels_follow_widget_font_and_display_scale(qapp, monkeypatch):
    from PyQt6.QtGui import QFont, QFontDatabase, QPainter, QPixmap
    from krok_helper.qt_ui_font import windows_ui_font

    class FontTestTimeline(TrackTimelineView):
        pass

    widget = FontTestTimeline()
    widget.resize(900, 180)
    widget.set_tracks([("主字幕", _make_track())])
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    qapp.setFont(font, "FontTestTimeline")
    widget.ensurePolished()
    tile = QPixmap(widget.size())
    painter = QPainter(tile)
    try:
        widget._paint_ruler(painter)
        reference_font = QFont(widget.font())
        reference_font.setPointSizeF(painter.font().pointSizeF())
        regular_hint = windows_ui_font(reference_font, device=widget).hintingPreference()
        assert painter.font().hintingPreference() == regular_hint
        assert painter.font().families() == widget.font().families()
        painter.setFont(widget._row_badge_font())
        assert painter.font().weight() == QFont.Weight.DemiBold
        assert painter.font().hintingPreference() == QFont.HintingPreference.PreferNoHinting
    finally:
        painter.end()

    monkeypatch.setattr(widget, "devicePixelRatioF", lambda: 1.0)
    widget.grab()
    original = widget._lanes_pixmap.cacheKey()
    widget.grab()
    assert widget._lanes_pixmap.cacheKey() == original
    font.setFamilies([*font.families(), "serif"])
    widget.setFont(font)
    widget.grab()
    assert widget._lanes_pixmap.cacheKey() != original
    monkeypatch.setattr(widget, "devicePixelRatioF", lambda: 1.5)
    widget.grab()
    assert widget._lanes_pixmap.devicePixelRatio() == 1.5
    assert widget._lanes_pixmap.width() == round(widget.width() * 1.5)


def test_playhead_reuses_static_tracks_and_only_invalidates_changed_strips(qapp, monkeypatch):
    from krok_helper.subtitle_render.frontend.editor import timeline_view

    view = TrackTimelineView()
    view.resize(960, 190)
    view.set_tracks([("Main", _make_track())])
    view.set_duration(30000)
    view.grab()
    cached = view._lanes_pixmap.cacheKey()
    updates = []
    scans = []
    original = timeline_view._lanes_end_ms

    def counted(lanes):
        scans.append(len(lanes))
        return original(lanes)

    monkeypatch.setattr(timeline_view, "_lanes_end_ms", counted)
    monkeypatch.setattr(view, "update", lambda *args: updates.append(args))
    view.set_time(3200)
    assert len(updates) == 2
    for (left, _, width, _), ms in zip(updates, (0, 3200)):
        x = view._x_for_ms(ms)
        assert left <= x - 5 and left + width >= x + 5
        assert width < view.width() / 10
    view.grab()
    assert view._lanes_pixmap.cacheKey() == cached
    assert not scans
    view.set_time(19000)
    assert updates[-1] == ()
    view.grab()
    assert view._lanes_pixmap.cacheKey() != cached
    view.set_tracks([])
    view.set_duration(0)
    assert view._timeline_duration_ms() == 1
    assert scans == [0]


def test_timeline_accepts_focus_for_host_shortcuts(qapp) -> None:
    widget = TrackTimelineView()
    assert widget.focusPolicy() == Qt.FocusPolicy.StrongFocus


def _measured_utopia_track() -> tuple[TimingTrack, dict]:
    from krok_helper.subtitle_render.engine.layout.display.skia_diagnostics import (
        utopia_timing_key,
    )

    line = TimingLine(
        chars=[TimingChar("二", 1000), TimingChar("人", 2000), TimingChar("で", 2500)],
        end_ms=3000,
    )
    ruby = RubyAnnotation(kanji="二人", reading="ふたり",
                          pos_start_ms=1000, pos_end_ms=2500, reading_part_ms=[300, 900])
    track = TimingTrack(lines=[line], rubies=[ruby])
    return track, {0: (utopia_timing_key(line), ((1000, 1600), (1600, 2500), None))}


def test_build_lanes_uses_the_renderer_measured_utopia_windows(qapp) -> None:
    track, measured = _measured_utopia_track()
    style = Style(font_size_px=48, karaoke_anim="utopia")

    cells = build_lanes([("主字幕", track)], style, 500, [measured])[0].blocks[0].cells
    assert [(c.start_ms, c.end_ms) for c in cells] == [(1500, 2100), (2100, 3000), (3000, 3500)]

    # An edited line no longer matches the measurement: authored cells until
    # the renderer measures it again.
    track.lines[0].chars[1].start_ms = 1900
    cells = build_lanes([("主字幕", track)], style, 0, [measured])[0].blocks[0].cells
    assert [(c.start_ms, c.end_ms) for c in cells] == [(1000, 1900), (1900, 2500), (2500, 3000)]


def _mouse_event(
    widget, kind, x: float, y: float, modifiers=Qt.KeyboardModifier.NoModifier
) -> QMouseEvent:
    return QMouseEvent(
        kind,
        QPointF(x, y),
        widget.mapToGlobal(QPoint(int(x), int(y))).toPointF(),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        modifiers,
    )


def _click(widget: TrackTimelineView, x: float, y: float) -> None:
    widget.mousePressEvent(_mouse_event(widget, QMouseEvent.Type.MouseButtonPress, x, y))


def _double_click(widget: TrackTimelineView, x: float, y: float) -> None:
    widget.mouseDoubleClickEvent(
        _mouse_event(widget, QMouseEvent.Type.MouseButtonDblClick, x, y)
    )


def _move(widget: TrackTimelineView, x: float, y: float) -> None:
    widget.mouseMoveEvent(_mouse_event(widget, QMouseEvent.Type.MouseMove, x, y))


def _release(widget: TrackTimelineView, x: float, y: float) -> None:
    widget.mouseReleaseEvent(
        _mouse_event(widget, QMouseEvent.Type.MouseButtonRelease, x, y)
    )


def test_click_block_snaps_to_char_start(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(10_000)

    received: list[int] = []
    widget.seekRequested.connect(received.append)

    lane, rect = widget._lane_geometry()[0]
    assert lane.blocks
    # 点进第二个字符（1500–1800ms 区间中点）
    x = widget._x_for_ms(1650)
    _click(widget, x, rect.center().y())
    assert received == [1500]


def test_click_block_emits_line_selected(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track()), ("コーラス", _make_track())])
    widget.set_duration(10_000)

    received: list[tuple[int, int]] = []
    widget.lineSelected.connect(lambda lane, line: received.append((lane, line)))

    # 第二轨的第二句：track line 2（中间隔一个空行）
    _lane, rect = widget._lane_geometry()[1]
    _click(widget, widget._x_for_ms(4400), rect.center().y())
    assert received == [(1, 2)]

    # 空白处点击只 seek，不产生行选中
    _lane0, rect0 = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(8000), rect0.center().y())
    assert received == [(1, 2)]


def _far_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("あ", 1_000)], end_ms=2_000),
            TimingLine(chars=[TimingChar("遠", 40_000)], end_ms=42_000),
        ]
    )


def test_select_line_brings_far_block_centered_into_view(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _far_track())])
    widget.set_duration(60_000)
    assert widget.view_span_ms == 15_000
    assert widget.view_start_ms == 0  # 远块（40–42s）不在初始视口内

    emitted: list[tuple[int, int]] = []
    widget.lineSelected.connect(lambda *args: emitted.append(args))

    assert widget.select_line(0, 1) is True
    assert widget._selected == (0, 1)
    assert widget.view_start_ms == pytest.approx(41_000 - 7_500, abs=100)
    assert emitted == []  # 宿主联动不回发 lineSelected
    assert widget._handle_rects() is not None


def test_select_line_keeps_viewport_when_block_visible(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(10_000)

    assert widget.select_line(0, 0) is True
    assert widget._selected == (0, 0)
    assert widget.view_start_ms == 0


def test_select_line_rejects_blank_line_and_unknown_lane(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(10_000)

    assert widget.select_line(0, 1) is False  # 空行没有块
    assert widget.select_line(3, 0) is False
    assert widget._selected is None


def test_click_empty_area_seeks_to_time(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(10_000)

    received: list[int] = []
    widget.seekRequested.connect(received.append)

    _lane, rect = widget._lane_geometry()[0]
    # 8000ms 处没有任何块 → 直接跳到该时刻
    x = widget._x_for_ms(8000)
    _click(widget, x, rect.center().y())
    assert len(received) == 1
    assert abs(received[0] - 8000) <= 20  # 像素→毫秒往返允许量化误差


def test_click_in_label_gutter_is_ignored(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(10_000)

    received: list[int] = []
    widget.seekRequested.connect(received.append)

    _lane, rect = widget._lane_geometry()[0]
    _click(widget, 10, rect.center().y())
    assert received == []


def test_paint_smoke_empty_and_populated(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.grab()  # 空态绘制

    widget.set_tracks([("主字幕", _make_track()), ("コーラス", _make_track())])
    widget.set_duration(10_000)
    widget.set_time(1650)
    widget.grab()  # 双轨 + 播放头绘制

    widget.set_tracks([])
    widget.grab()  # 回空态


def test_set_time_without_tracks_is_safe(qapp) -> None:
    widget = TrackTimelineView()
    widget.set_time(5000)
    widget.set_duration(0)
    widget.grab()


def test_default_viewport_is_15_seconds(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(60_000)
    assert widget.view_span_ms == 15_000
    assert widget.view_start_ms == 0


def test_short_song_viewport_clamps_to_duration(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(10_000)
    assert widget.view_span_ms == 10_000


def test_zoom_about_anchor_keeps_anchor_fixed(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(60_000)

    anchor = 7500.0
    x_before = widget._x_for_ms(anchor)
    widget._zoom_about(anchor, 0.5)
    assert widget.view_span_ms == 7500
    assert abs(widget._x_for_ms(anchor) - x_before) < 0.5

    # 缩放下限 2 秒
    widget._zoom_about(anchor, 0.0001)
    assert widget.view_span_ms == 2000


@pytest.fixture
def mac_timeline(qapp, monkeypatch):
    from krok_helper.subtitle_render.frontend.editor import timeline_view as module
    monkeypatch.setattr(module.sys, "platform", "darwin")
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(60_000)
    widget._set_view(20_000, 15_000)
    yield widget
    widget.deleteLater()


def _timeline_wheel(widget, *, pixels=(0, 0), angle=(0, 0),
                    phase=Qt.ScrollPhase.ScrollUpdate, inverted=False,
                    modifiers=Qt.KeyboardModifier.NoModifier):
    pos = QPointF(400, 60)
    event = QWheelEvent(pos, widget.mapToGlobal(pos), QPoint(*pixels), QPoint(*angle),
                        Qt.MouseButton.NoButton, modifiers, phase, inverted)
    widget.wheelEvent(event)
    return event


def _timeline_gesture(widget, kind, value=0.0):
    pos = QPointF(400, 60)
    event = QNativeGestureEvent(kind, QPointingDevice.primaryPointingDevice(),
                               2, pos, pos, widget.mapToGlobal(pos), value, QPointF())
    QApplication.sendEvent(widget, event)
    return event


@pytest.mark.parametrize("inverted", [False, True])
def test_mac_timeline_pixel_pan_preserves_scale_and_playhead(mac_timeline, inverted):
    widget = mac_timeline
    seeks = []
    widget.seekRequested.connect(seeks.append)
    expected = 20_000 - 24 * 15_000 / widget._plot_width()
    event = _timeline_wheel(widget, pixels=(24, 1), angle=(120, 120), inverted=inverted)
    assert event.isAccepted()
    assert widget.view_start_ms == pytest.approx(expected)
    assert widget.view_span_ms == 15_000
    assert widget._time_ms == 0
    assert not seeks


def test_mac_timeline_scroll_phases_axis_lock_and_momentum(mac_timeline):
    widget = mac_timeline
    _timeline_wheel(widget, phase=Qt.ScrollPhase.ScrollBegin)
    _timeline_wheel(widget, pixels=(-12, 1))
    start = widget.view_start_ms
    _timeline_wheel(widget, pixels=(-2, 15), phase=Qt.ScrollPhase.ScrollMomentum)
    assert widget.view_start_ms == pytest.approx(start + 2 * 15_000 / widget._plot_width())
    _timeline_wheel(widget, phase=Qt.ScrollPhase.ScrollEnd)
    assert not widget._scroll_active
    start = widget.view_start_ms
    event = _timeline_wheel(widget, pixels=(1, 20), phase=Qt.ScrollPhase.ScrollBegin)
    assert not event.isAccepted()
    assert widget.view_start_ms == start


def test_mac_timeline_angle_fallback_and_boundaries(mac_timeline):
    widget = mac_timeline
    _timeline_wheel(widget, angle=(-120, 0))
    assert widget.view_start_ms == pytest.approx(20_000 + 40 * 15_000 / widget._plot_width())
    _timeline_wheel(widget, pixels=(-100_000, 0))
    assert widget.view_start_ms == 45_000
    _timeline_wheel(widget, pixels=(100_000, 0))
    assert widget.view_start_ms == 0


def test_mac_timeline_pinch_anchor_and_zoom_limits(mac_timeline):
    widget = mac_timeline
    anchor = widget._ms_for_x(400)
    x_before = widget._x_for_ms(anchor)
    _timeline_gesture(widget, Qt.NativeGestureType.BeginNativeGesture)
    _timeline_gesture(widget, Qt.NativeGestureType.ZoomNativeGesture, 0.25)
    assert widget.view_span_ms == pytest.approx(12_000)
    assert widget._x_for_ms(anchor) == pytest.approx(x_before, abs=0.1)
    _timeline_gesture(widget, Qt.NativeGestureType.ZoomNativeGesture, -0.2)
    assert widget.view_span_ms == pytest.approx(15_000)
    _timeline_gesture(widget, Qt.NativeGestureType.ZoomNativeGesture, 100)
    assert widget.view_span_ms == 2000
    start = widget.view_start_ms
    _timeline_gesture(widget, Qt.NativeGestureType.ZoomNativeGesture, 0.25)
    assert widget.view_start_ms == pytest.approx(start)
    _timeline_gesture(widget, Qt.NativeGestureType.ZoomNativeGesture, -0.999)
    assert widget.view_span_ms == 60_000
    assert widget.view_start_ms == 0
    _timeline_gesture(widget, Qt.NativeGestureType.EndNativeGesture)
    assert not widget._pinch_active


@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf")])
def test_mac_timeline_invalid_pinch_is_ignored(mac_timeline, value):
    _timeline_gesture(mac_timeline, Qt.NativeGestureType.ZoomNativeGesture, value)
    assert mac_timeline.view_start_ms == 20_000
    assert mac_timeline.view_span_ms == 15_000


def test_mac_timeline_follow_resumes_after_gesture_and_delay(mac_timeline, monkeypatch):
    from krok_helper.subtitle_render.frontend.editor import timeline_view as module
    now = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    widget = mac_timeline
    _timeline_wheel(widget, pixels=(-10, 0), phase=Qt.ScrollPhase.ScrollBegin)
    start = widget.view_start_ms
    now[0] = 120.0  # Long gesture must not resume following mid-scroll.
    widget.set_time(1000)
    assert widget.view_start_ms == start
    _timeline_wheel(widget, phase=Qt.ScrollPhase.ScrollEnd)
    now[0] = 125.0
    widget.set_time(2000)
    assert widget.view_start_ms == start
    now[0] = 127.0
    widget.set_time(3000)
    assert widget.view_start_ms < start


@pytest.mark.parametrize("event_type", [QEvent.Type.Hide, QEvent.Type.WindowDeactivate])
def test_mac_timeline_interrupted_gesture_resets_follow(mac_timeline, event_type):
    _timeline_wheel(mac_timeline, pixels=(10, 0))
    _timeline_gesture(mac_timeline, Qt.NativeGestureType.BeginNativeGesture)
    QApplication.sendEvent(mac_timeline, QEvent(event_type))
    assert not mac_timeline._pinch_active
    assert not mac_timeline._scroll_active
    assert mac_timeline._manual_view_until == 0


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_timeline_mouse_wheel_pan_and_ctrl_zoom_unchanged(mac_timeline, monkeypatch, platform):
    from krok_helper.subtitle_render.frontend.editor import timeline_view as module
    monkeypatch.setattr(module.sys, "platform", platform)
    widget = mac_timeline
    _timeline_wheel(widget, angle=(0, 120), phase=Qt.ScrollPhase.NoScrollPhase)
    assert widget.view_start_ms == 17_750
    assert widget.view_span_ms == 15_000
    _timeline_wheel(widget, angle=(0, 120), phase=Qt.ScrollPhase.NoScrollPhase,
                    modifiers=Qt.KeyboardModifier.ControlModifier)
    assert widget.view_span_ms == 12_000


def test_pan_clamps_to_timeline(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(60_000)

    widget._pan_by(-5000)
    assert widget.view_start_ms == 0
    widget._pan_by(999_999)
    assert widget.view_start_ms == 45_000  # 60s - 15s 视口


def test_playhead_follow_pages_viewport(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(60_000)

    widget.set_time(5_000)  # 视口内不动
    assert widget.view_start_ms == 0
    widget.set_time(20_000)  # 越界翻页：播放头落在新页 10% 处
    assert widget.view_start_ms == pytest.approx(18_500)


def test_ruler_click_seeks(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(60_000)

    received: list[int] = []
    widget.seekRequested.connect(received.append)

    x = widget._x_for_ms(6000)
    _click(widget, x, widget._ruler_rect().center().y())
    assert len(received) == 1
    assert abs(received[0] - 6000) <= 30


def test_zoombar_right_handle_drag_zooms(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(60_000)

    bar_y = widget._zoombar_rect().center().y()
    _x0, x1 = widget._zoombar_thumb_span()
    _click(widget, x1, bar_y)  # 按住右把手
    assert widget._drag == ("zoom_right",)

    target_x = widget._zoombar_x_for_ms(10_000)
    _move(widget, target_x, bar_y)
    assert widget.view_span_ms == pytest.approx(10_000, abs=200)

    _release(widget, target_x, bar_y)
    assert widget._drag is None


def test_zoombar_thumb_drag_pans(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 160)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(60_000)

    bar_y = widget._zoombar_rect().center().y()
    x0, x1 = widget._zoombar_thumb_span()
    mid = (x0 + x1) / 2
    _click(widget, mid, bar_y)
    assert widget._drag is not None and widget._drag[0] == "pan"

    _move(widget, mid + (x1 - x0), bar_y)  # 向右拖一个视口宽
    assert widget.view_start_ms == pytest.approx(15_000, abs=500)
    _release(widget, mid, bar_y)


def test_click_block_selects_and_click_empty_deselects(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (500, 3200), 2: (3500, 6000)}])

    _lane, rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), rect.center().y())
    assert widget._selected == (0, 0)

    handles = widget._handle_rects()
    assert handles is not None
    left_rect, right_rect, lane_index, block = handles
    assert lane_index == 0
    # 左框 = [上屏 500ms, 首字符 1000ms]；右框 = [行末 2600ms, 消失 3200ms]
    assert left_rect.left() == pytest.approx(widget._x_for_ms(500), abs=1)
    assert left_rect.right() == pytest.approx(widget._x_for_ms(1000), abs=1)
    assert right_rect.left() == pytest.approx(widget._x_for_ms(2600), abs=1)
    assert right_rect.right() == pytest.approx(widget._x_for_ms(3200), abs=1)

    _click(widget, widget._x_for_ms(8000), rect.center().y())  # 空白处
    assert widget._selected is None
    assert widget._handle_rects() is None


def test_each_track_keeps_one_selection_and_its_own_handle_strip(qapp) -> None:
    from krok_helper.subtitle_render.engine.layout.display.timeline_display import (
        TimelineDisplay, TimelineRow,
    )

    view = TrackTimelineView()
    view.resize(900, 120)
    tracks = [("主字幕", _make_track()), ("和声", _make_track())]
    view.set_tracks(tracks)
    view.set_duration(10_000)
    rows = {0: TimelineRow(0, 2, "default", ""), 2: TimelineRow(1, 2, "default", "")}
    display = TimelineDisplay({0: (500, 3200), 2: (3500, 6000)}, rows)
    view.set_display_windows([display, display])
    (_, first), (lane, second) = view._lane_geometry()
    _click(view, view._x_for_ms(1650), first.center().y())
    _click(view, view._x_for_ms(4400), second.center().y())
    lead, tail, _, main = view._handle_rects(0)
    extra_lead, _, _, extra = view._handle_rects(1)
    assert (main.line_index, extra.line_index) == (0, 2)
    badge = view._row_badge_rect(lane.blocks[0], second)
    assert first.bottom() < lead.top() < tail.bottom() < badge.top()
    assert second.bottom() < extra_lead.top() < extra_lead.bottom() < view._zoombar_rect().top()
    view.grab()

    # 从歌词列表改选副轨，不动主轨。两句时间完全相同时仍能各自操作。
    assert view.select_line(1, 0)
    view.refresh_tracks()
    view.set_display_windows([display, display])
    assert view._handle_rects(0)[0] == lead
    assert view._handle_rects(1)[0].left() == lead.left()
    _click(view, view._x_for_ms(8000), first.center().y())
    assert view._handle_rects(0) is None
    assert view._handle_rects(1)[3].line_index == 0
    view.set_tracks(tracks)
    assert view._handle_rects(1) is None


@pytest.mark.parametrize("lane, entry", [(0, True), (1, False)])
def test_selected_handles_snap_to_matching_edge_on_other_track(qapp, lane, entry):
    view = TrackTimelineView()
    view.resize(1084, 200)
    tracks = [_make_track(), _make_track()]
    view.set_tracks([("主字幕", tracks[0]), ("和声", tracks[1])])
    view.set_duration(10_000)
    view.set_timing_display_offset(1000)
    windows = [{0: (503, 3000)}, {0: (701, 3400)}]
    view.set_display_windows(windows)
    assert view.select_line(lane, 0)
    assert view.select_line(1 - lane, 0)
    edits = []
    view.displayWindowEdited.connect(lambda *edit: edits.append(edit))
    side = 0 if entry else 1
    handle = view._handle_rects(lane)[side]
    y = handle.center().y()
    _click(view, handle.center().x(), y)
    target = windows[1 - lane][0][side]
    x = view._x_for_ms(target + 1000)
    _move(view, x + 4, y)
    assert view._drag_badge_content()[2] == target + 1000
    assert view._snap_guide == (1 - lane, target + 1000)
    assert view._line_override_values(lane, 0)[side] == target
    assert view._line_override_values(1 - lane, 0) == (None, None)
    assert edits == []
    view.grab()

    _move(view, x + 12, y)
    assert view._snap_guide is None
    assert view._line_override_values(lane, 0)[side] == target + 120
    view.mouseMoveEvent(_mouse_event(
        view, QMouseEvent.Type.MouseMove, x + 4, y, Qt.KeyboardModifier.AltModifier
    ))
    assert view._line_override_values(lane, 0)[side] == target + 40
    _move(view, x - 3, y)
    _release(view, x - 3, y)
    assert view._snap_guide is None
    new = (target, None) if entry else (None, target)
    assert edits == [(lane, 0, (None, None), new)]
    assert view._line_override_values(1 - lane, 0) == (None, None)
    assert view._handle_rects(1 - lane) is not None


def test_margin_snap_uses_visible_matching_edge_and_screen_distance(qapp):
    view = TrackTimelineView()
    view.resize(1084, 200)
    view.set_tracks([("主字幕", _make_track()), ("和声", _make_track())])
    view.set_duration(10_000)
    view.set_display_windows([{0: (500, 3200), 2: (3700, 5900)}, {2: (3400, 5400)}])
    assert view.select_line(0, 0)
    assert view.select_line(1, 2)
    lead = view._handle_rects(1)[0]
    y = lead.center().y()
    _click(view, lead.center().x(), y)
    for ms in (3220, 3730):
        # 主轨选中句的退场、未选中句的入场都不能吸附副轨入场。
        _move(view, view._x_for_ms(ms), y)
        assert view._line_override_values(1, 2) == (ms, None)
    _move(view, view._x_for_ms(550), y)
    assert view._line_override_values(1, 2) == (500, None)
    view._set_view(0, 5000)
    _move(view, view._x_for_ms(550), y)
    assert view._line_override_values(1, 2) == (550, None)
    _release(view, view._x_for_ms(550), y)


def test_handle_hover_and_manual_input_follow_the_clicked_track(qapp, monkeypatch):
    view = TrackTimelineView()
    view.resize(960, 180)
    view.set_tracks([("主字幕", _make_track()), ("和声", _make_track())])
    view.set_display_windows([{0: (500, 3200)}, {0: (600, 3500)}])
    assert view.select_line(0, 0)
    assert view.select_line(1, 0)
    tips = []
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.editor.timeline_view.show_fluent_tooltip",
        lambda text, **_kwargs: tips.append(text),
    )
    point = view._handle_rects(0)[0].center()
    _move(view, point.x(), point.y())
    assert "00:00.500" in tips[-1]
    _double_click(view, point.x(), point.y())
    assert view._margin_edit.text() == "500"
    view._margin_edit.setText("401")
    view._commit_margin_editor()
    # 手动输入的 599 ms 与副轨相差 1 ms，保留精确输入。
    assert view._line_override_values(0, 0) == (599, None)
    assert view._line_override_values(1, 0) == (None, None)


def test_short_handle_paints_at_exact_time_but_keeps_wide_hit_target(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (990, 2_610)}])

    _lane, lane_rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1_650), lane_rect.center().y())
    left_rect, right_rect, _lane_index, _block = widget._handle_rects()

    assert left_rect.left() == pytest.approx(widget._x_for_ms(990), abs=0.01)
    assert left_rect.right() == pytest.approx(widget._x_for_ms(1_000), abs=0.01)
    assert right_rect.left() == pytest.approx(widget._x_for_ms(2_600), abs=0.01)
    assert right_rect.right() == pytest.approx(widget._x_for_ms(2_610), abs=0.01)
    assert left_rect.width() < 12
    assert right_rect.width() < 12
    assert widget._handle_hit_rect(left_rect, entry=True).width() >= 18
    assert widget._handle_hit_rect(right_rect, entry=False).width() >= 18


def test_handle_hover_shows_effective_animation_name_and_duration(
    qapp, monkeypatch
) -> None:
    track = _make_track()
    track.lines[0].animation_override = LineAnimationOverride(
        entry_anim="slide_in",
        entry_duration_ms=650,
        exit_anim="char_fade",
        exit_duration_ms=900,
    )
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([('主字幕', track)])
    widget.set_style(Style(entry_anim="fade", exit_anim="slide_out"))
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (500, 3200)}])
    shown: list[str] = []
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.editor.timeline_view.show_fluent_tooltip",
        lambda text, **_kwargs: shown.append(text),
    )

    _lane, lane_rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), lane_rect.center().y())
    left_rect, right_rect, _lane_index, _block = widget._handle_rects()

    _move(widget, left_rect.center().x(), left_rect.center().y())
    _move(widget, right_rect.center().x(), right_rect.center().y())

    # 括号里的第一个时长是虚线框本身（上屏 500 → 走字 1000、2600 → 消失 3200）
    assert shown == [
        "入场覆盖：00:00.500 → 00:01.000（500 ms）：整行移动 · 横向滑动（500 ms）",
        "退场覆盖：00:02.600 → 00:03.200（600 ms）：逐文字渐隐（600 ms）",
    ]
    assert all("本句" not in text and "全局" not in text for text in shown)


def test_handle_tooltips_apply_section_durations_before_line_overrides(qapp):
    track = _make_track()
    track.lines = track.lines[:1]
    view = TrackTimelineView()
    view.set_tracks([("主字幕", track)])
    view.set_style(Style(
        section_edge_anim_enabled=True, section_head_anim="stardust", section_head_duration_ms=750,
        section_tail_anim="fade", section_tail_duration_ms=800, entry_lead_ms=250,
    ))
    view.set_timing_display_offset(1000)
    view.set_display_windows([{0: (100, 3200)}])
    block = view._lanes[0].blocks[0]
    assert view._animation_tooltip(0, block, entry=True).endswith("星尘消散（750 ms）")
    assert view._animation_tooltip(0, block, entry=False).endswith("淡出（600 ms）")
    track.lines[0].animation_override = LineAnimationOverride(entry_anim="inherit", exit_anim="fade", exit_duration_ms=200)
    assert view._animation_tooltip(0, block, entry=True).endswith("星尘消散（750 ms）")
    assert view._animation_tooltip(0, block, entry=False).endswith("淡出（200 ms）")


def test_block_hover_shows_start_and_end_with_milliseconds(qapp, monkeypatch) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(10_000)
    shown: list[str] = []
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.editor.timeline_view.show_fluent_tooltip",
        lambda text, **_kwargs: shown.append(text),
    )

    _lane, lane_rect = widget._lane_geometry()[0]
    _move(widget, widget._x_for_ms(1650), lane_rect.center().y())

    assert shown == ["开始：00:01.000\n结束：00:02.600\n主唱：あいう"]


def test_handle_hover_uses_global_animation_when_line_has_no_override(
    qapp, monkeypatch
) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([('主字幕', _make_track())])
    widget.set_style(
        Style(
            entry_anim="fade",
            entry_lead_ms=300,
            exit_anim="slide_out",
            exit_fade_ms=500,
        )
    )
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (500, 3200)}])
    shown: list[str] = []
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.editor.timeline_view.show_fluent_tooltip",
        lambda text, **_kwargs: shown.append(text),
    )

    _lane, lane_rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), lane_rect.center().y())
    left_rect, right_rect, _lane_index, _block = widget._handle_rects()

    _move(widget, left_rect.center().x(), left_rect.center().y())
    _move(widget, right_rect.center().x(), right_rect.center().y())

    assert shown == [
        "入场覆盖：00:00.500 → 00:01.000（500 ms）：淡入（300 ms）",
        "退场覆盖：00:02.600 → 00:03.200（600 ms）：整行移动 · 横向滑动（500 ms）",
    ]


def test_drag_left_handle_writes_show_override(qapp) -> None:
    track = _make_track()
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (800, 3000)}])

    edits: list[tuple] = []
    widget.displayWindowEdited.connect(lambda *args: edits.append(args))

    _lane, rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), rect.center().y())  # 选中第一句

    left_rect, _right, _lane_idx, _block = widget._handle_rects()
    _click(widget, left_rect.center().x(), left_rect.center().y())
    assert widget._drag is not None and widget._drag[0] == "lead"

    _move(widget, widget._x_for_ms(300), left_rect.center().y())
    assert track.lines[0].display_start_override_ms == pytest.approx(300, abs=30)
    assert widget._windows[0][0][0] == track.lines[0].display_start_override_ms
    current = track.lines[0].display_start_override_ms
    assert widget._drag_badge_content() == (
        f"Δ −{800 - current} ms",
        f"→ {_format_precise_ms(current)}",
        current,
    )
    assert edits == []  # 拖动中不通知

    _release(widget, widget._x_for_ms(300), left_rect.center().y())
    assert len(edits) == 1
    track_index, line_index, old_values, new_values = edits[0]
    assert (track_index, line_index) == (0, 0)
    assert old_values == (None, None)
    assert new_values == (track.lines[0].display_start_override_ms, None)
    assert widget._drag is None


def test_handle_press_release_without_move_emits_nothing(qapp) -> None:
    track = _make_track()
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (800, 3000)}])

    edits: list[tuple] = []
    widget.displayWindowEdited.connect(lambda *args: edits.append(args))

    _lane, rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), rect.center().y())
    left_rect, _right, _lane_idx, _block = widget._handle_rects()
    _click(widget, left_rect.center().x(), left_rect.center().y())
    _release(widget, left_rect.center().x(), left_rect.center().y())
    assert edits == []  # 没有实际变化不产生可撤销编辑


def test_drag_right_handle_clamps_to_sing_end(qapp) -> None:
    track = _make_track()
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (800, 3000)}])

    _lane, rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), rect.center().y())

    _left, right_rect, _lane_idx, _block = widget._handle_rects()
    _click(widget, right_rect.center().x(), right_rect.center().y())
    assert widget._drag is not None and widget._drag[0] == "tail"

    _move(widget, widget._x_for_ms(5000), right_rect.center().y())
    assert track.lines[0].display_end_override_ms == pytest.approx(5000, abs=30)

    # 往回拖不早于走字结束（2600ms）
    _move(widget, widget._x_for_ms(1200), right_rect.center().y())
    assert track.lines[0].display_end_override_ms == 2600
    _release(widget, widget._x_for_ms(1200), right_rect.center().y())


def test_double_click_left_handle_edits_entry_margin(qapp) -> None:
    track = _make_track()
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (800, 3000)}])

    edits: list[tuple] = []
    widget.displayWindowEdited.connect(lambda *args: edits.append(args))

    _lane, lane_rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), lane_rect.center().y())
    left_rect, _right, _lane_idx, _block = widget._handle_rects()

    _double_click(widget, left_rect.center().x(), left_rect.center().y())
    assert widget._margin_editor is not None
    assert not widget._margin_editor.isHidden()
    editor_y = widget._margin_editor.geometry().center().y()
    assert lane_rect.top() <= editor_y <= lane_rect.bottom()
    assert widget._margin_edit is not None
    assert widget._margin_edit.text() == "200"

    widget._margin_edit.setText("600")
    widget._commit_margin_editor()

    assert track.lines[0].display_start_override_ms == 400
    assert widget._windows[0][0] == (400, 3000)
    assert edits == [(0, 0, (None, None), (400, None))]


def test_parse_margin_text_ms_auto_detects_units() -> None:
    """整数=毫秒；小数=秒；带冒号=分:秒.毫秒；空/非法按 0，越界钳制。"""
    assert _parse_margin_text_ms("200") == 200
    assert _parse_margin_text_ms("0") == 0
    assert _parse_margin_text_ms("") == 0
    # 小数 → 秒
    assert _parse_margin_text_ms("1.5") == 1500
    assert _parse_margin_text_ms("0.25") == 250
    assert _parse_margin_text_ms(".5") == 500
    # 冒号 → 分:秒.毫秒
    assert _parse_margin_text_ms("1:30") == 90_000
    assert _parse_margin_text_ms("1:30.5") == 90_500
    assert _parse_margin_text_ms("0:00.250") == 250
    assert _parse_margin_text_ms("2:05.25") == 125_250
    # 钳制与兜底
    assert _parse_margin_text_ms("6000000") == 5_999_990
    assert _parse_margin_text_ms("-5") == 0
    assert _parse_margin_text_ms("1:2:3") == 0
    assert _parse_margin_text_ms("abc") == 0
    assert _parse_margin_text_ms("nan") == 0


def test_margin_editor_validator_blocks_malformed_time(qapp) -> None:
    """输入校验只放行整数 / 小数 / mm:ss.ms 三种写法。"""
    track = _make_track()
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (800, 3000)}])

    _lane, lane_rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), lane_rect.center().y())
    left_rect, _right, _lane_idx, _block = widget._handle_rects()
    _double_click(widget, left_rect.center().x(), left_rect.center().y())

    validator = widget._margin_edit.validator()
    assert validator is not None
    for accepted in ("200", "1.5", "1:30.5", "0:00.250", "", "1:"):
        assert validator.validate(accepted, 0)[0].name == "Acceptable", accepted
    for rejected in ("1e5", "60000000", "1:2:3", "1.2345", "-5", "abc"):
        assert validator.validate(rejected, 0)[0].name == "Invalid", rejected


def test_double_click_margin_editor_accepts_time_format(qapp) -> None:
    """时间写法 = 期望的绝对上屏/消失时刻，自动反算余量；整数毫秒不变。

    ``_make_track`` 首句演唱区间为 1000ms → 2600ms。"""
    track = _make_track()
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (800, 3000)}])

    _lane, lane_rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), lane_rect.center().y())
    _left, right_rect, _lane_idx, _block = widget._handle_rects()

    # 退场侧输入期望消失时刻 1:05 → 覆盖值即输入时刻
    _double_click(widget, right_rect.center().x(), right_rect.center().y())
    widget._margin_edit.setText("1:05")
    widget._commit_margin_editor()
    assert track.lines[0].display_end_override_ms == 65_000
    assert widget._windows[0][0] == (800, 65_000)

    # 入场侧输入期望上屏时刻 0:00.8 / 0.5（秒写法）→ 覆盖值即输入时刻
    _click(widget, widget._x_for_ms(1650), lane_rect.center().y())
    left_rect, _r, _li, _b = widget._handle_rects()
    _double_click(widget, left_rect.center().x(), left_rect.center().y())
    widget._margin_edit.setText("0:00.8")
    widget._commit_margin_editor()
    assert track.lines[0].display_start_override_ms == 800

    _double_click(widget, left_rect.center().x(), left_rect.center().y())
    widget._margin_edit.setText("0.5")
    widget._commit_margin_editor()
    assert track.lines[0].display_start_override_ms == 500

    # 期望时刻越过演唱区间边界：钳到边界（入场不晚于开始、退场不早于结束）
    _double_click(widget, left_rect.center().x(), left_rect.center().y())
    widget._margin_edit.setText("0:02")
    widget._commit_margin_editor()
    assert track.lines[0].display_start_override_ms == 1000

    _double_click(widget, right_rect.center().x(), right_rect.center().y())
    widget._margin_edit.setText("0:01")
    widget._commit_margin_editor()
    assert track.lines[0].display_end_override_ms == 2600

    # 整数毫秒回归：600 → 上屏提前到 400
    _double_click(widget, left_rect.center().x(), left_rect.center().y())
    widget._margin_edit.setText("600")
    widget._commit_margin_editor()
    assert track.lines[0].display_start_override_ms == 400


def test_double_click_right_handle_edits_exit_margin(qapp) -> None:
    track = _make_track()
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (800, 3000)}])

    edits: list[tuple] = []
    widget.displayWindowEdited.connect(lambda *args: edits.append(args))

    _lane, lane_rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), lane_rect.center().y())
    _left, right_rect, _lane_idx, _block = widget._handle_rects()

    _double_click(widget, right_rect.center().x(), right_rect.center().y())
    assert widget._margin_edit is not None
    assert widget._margin_edit.text() == "400"

    widget._margin_edit.setText("900")
    widget._commit_margin_editor()

    assert track.lines[0].display_end_override_ms == 3500
    assert widget._windows[0][0] == (800, 3500)
    assert edits == [(0, 0, (None, None), (None, 3500))]


def test_overlapped_blocks_select_topmost_line_and_edit_its_margin(qapp) -> None:
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("前", 1000)], end_ms=3000),
            TimingLine(chars=[TimingChar("後", 2500)], end_ms=4200),
        ]
    )
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(8_000)
    widget.set_display_windows([{0: (800, 3200), 1: (2300, 4500)}])

    _lane, lane_rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(2600), lane_rect.center().y())

    assert widget._selected == (0, 1)
    _left, right_rect, _lane_idx, block = widget._handle_rects()
    assert block.line_index == 1

    _double_click(widget, right_rect.center().x(), right_rect.center().y())
    assert widget._margin_edit is not None
    widget._margin_edit.setText("900")
    widget._commit_margin_editor()

    assert track.lines[0].display_end_override_ms is None
    assert track.lines[1].display_end_override_ms == 5100


def test_margin_editor_restore_auto_clears_manual_entry(qapp) -> None:
    """双击入场把手弹窗里点「恢复自动」：清手动上屏覆盖并上报可撤销编辑。"""
    track = _make_track()
    track.lines[0].display_start_override_ms = 400
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (400, 3000)}])

    edits: list[tuple] = []
    widget.displayWindowEdited.connect(lambda *args: edits.append(args))

    _lane, lane_rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), lane_rect.center().y())
    left_rect, _right, _lane_idx, _block = widget._handle_rects()

    _double_click(widget, left_rect.center().x(), left_rect.center().y())
    assert widget._margin_reset_btn is not None
    assert widget._margin_reset_btn.isEnabled()

    widget._restore_margin_auto()

    assert track.lines[0].display_start_override_ms is None
    # 本地窗口缓存先退回演唱区间（= 无缓存兜底），等宿主重算推送自动值
    assert widget._windows[0][0] == (1000, 3000)
    assert edits == [(0, 0, (400, None), (None, None))]
    assert widget._margin_editor.isHidden()


def test_margin_editor_restore_auto_clears_manual_exit(qapp) -> None:
    """双击退场把手弹窗里点「恢复自动」：只清手动消失覆盖，入场侧不动。"""
    track = _make_track()
    track.lines[0].display_start_override_ms = 400
    track.lines[0].display_end_override_ms = 3500
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (400, 3500)}])

    edits: list[tuple] = []
    widget.displayWindowEdited.connect(lambda *args: edits.append(args))

    _lane, lane_rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), lane_rect.center().y())
    _left, right_rect, _lane_idx, _block = widget._handle_rects()

    _double_click(widget, right_rect.center().x(), right_rect.center().y())
    assert widget._margin_reset_btn is not None
    assert widget._margin_reset_btn.isEnabled()
    widget._restore_margin_auto()

    assert track.lines[0].display_end_override_ms is None
    assert track.lines[0].display_start_override_ms == 400
    assert widget._windows[0][0] == (400, 2600)
    assert edits == [(0, 0, (400, 3500), (400, None))]


def test_margin_editor_restore_auto_disabled_on_automatic_side(qapp) -> None:
    """该侧本就是自动计算时没有可恢复的覆盖：按钮禁用作提示。"""
    track = _make_track()
    track.lines[0].display_end_override_ms = 3500
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (800, 3500)}])

    _lane, lane_rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), lane_rect.center().y())
    left_rect, right_rect, _lane_idx, _block = widget._handle_rects()

    _double_click(widget, left_rect.center().x(), left_rect.center().y())
    assert widget._margin_reset_btn is not None
    assert not widget._margin_reset_btn.isEnabled()
    widget._hide_margin_editor()

    _double_click(widget, right_rect.center().x(), right_rect.center().y())
    assert widget._margin_reset_btn.isEnabled()


def test_selection_paint_smoke(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(10_000)
    widget.set_display_windows([{0: (500, 3200)}])
    _lane, rect = widget._lane_geometry()[0]
    _click(widget, widget._x_for_ms(1650), rect.center().y())
    widget.grab()  # 选中态 + 把手绘制


# ---------------------------------------------------------------------------
# 反向走字标记：块快照携带标记、绘制差异、右键菜单切换
# ---------------------------------------------------------------------------


def test_build_lanes_carries_wipe_reverse_flag() -> None:
    track = _make_track()
    track.lines[0].wipe_reverse = True
    lanes = build_lanes([("主字幕", track)])
    assert lanes[0].blocks[0].wipe_reverse is True
    assert lanes[0].blocks[1].wipe_reverse is False


def test_toggle_wipe_reverse_writes_override_and_emits(qapp) -> None:
    track = _make_track()
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)

    edits: list[tuple] = []
    widget.wipeReverseEdited.connect(lambda *args: edits.append(args))

    widget._toggle_wipe_reverse(0, 0)

    line = track.lines[0]
    assert line.wipe_reverse is True
    assert line.wipe_reverse_override is True
    assert edits == [(0, 0, (None, False), (True, True))]
    # 块快照随标记原地重建（保留视口与选中态）
    assert widget._lanes[0].blocks[0].wipe_reverse is True
    assert "反向走字" in _line_block_tooltip(widget._lanes[0].blocks[0])

    widget._toggle_wipe_reverse(0, 0)
    assert line.wipe_reverse is False
    assert line.wipe_reverse_override is False
    assert edits[-1] == (0, 0, (True, True), (False, False))
    assert widget._lanes[0].blocks[0].wipe_reverse is False


def test_wipe_reverse_marker_changes_static_pixmap(qapp) -> None:
    track = _make_track()
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)

    before = widget._render_static_pixmap().toImage()
    track.lines[0].wipe_reverse = True
    widget.refresh_tracks()
    after = widget._render_static_pixmap().toImage()

    assert before.size() == after.size()
    assert before != after


def test_context_menu_on_block_toggles_wipe_reverse(qapp, monkeypatch) -> None:
    from PyQt6.QtGui import QContextMenuEvent

    from krok_helper.subtitle_render.frontend.editor import timeline_view

    track = _make_track()
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", track)])
    widget.set_duration(10_000)

    captured: dict[str, object] = {}
    monkeypatch.setattr(
        timeline_view.RoundMenu,
        "exec",
        lambda menu, *_args, **_kwargs: captured.setdefault("menu", menu),
    )

    edits: list[tuple] = []
    widget.wipeReverseEdited.connect(lambda *args: edits.append(args))

    _lane, lane_rect = widget._lane_geometry()[0]
    event = QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse,
        QPoint(round(widget._x_for_ms(1500)), round(lane_rect.center().y())),
    )
    widget.contextMenuEvent(event)

    menu = captured["menu"]
    action = {item.text(): item for item in menu.actions()}["反向走字"]
    assert action.isCheckable()
    assert not action.isChecked()

    action.trigger()
    assert track.lines[0].wipe_reverse is True
    assert track.lines[0].wipe_reverse_override is True
    assert edits == [(0, 0, (None, False), (True, True))]

    # 空白区域仍可切换着色方式，但没有句子的编辑菜单。
    captured.clear()
    empty = QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse,
        QPoint(round(widget._x_for_ms(8000)), round(lane_rect.center().y())),
    )
    widget.contextMenuEvent(empty)
    assert "menu" in captured
    assert not any(item.text() == "反向走字" for item in captured["menu"].actions())


def test_set_head_override_writes_and_emits(qapp) -> None:
    widget = TrackTimelineView()
    widget.resize(800, 180)
    widget.set_tracks([("主字幕", _make_track())])
    widget.set_duration(10_000)
    edits: list[tuple[int, int, object, object]] = []
    widget.volumeHostEdited.connect(lambda *args: edits.append(args))

    widget._set_head_override(
        0, 0, "volume_head_override", widget.volumeHostEdited, True
    )
    line = widget._track_refs[0].lines[0]
    assert line.volume_head_override is True
    assert edits == [(0, 0, None, True)]

    # 等值不重复上报。
    widget._set_head_override(
        0, 0, "volume_head_override", widget.volumeHostEdited, True
    )
    assert edits == [(0, 0, None, True)]

    # 清回默认（None）。
    widget._set_head_override(
        0, 0, "volume_head_override", widget.volumeHostEdited, None
    )
    assert line.volume_head_override is None
    assert edits[-1] == (0, 0, True, None)


def test_build_lanes_carries_head_override_flags() -> None:
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("あ", 1000)],
                end_ms=1500,
                volume_head_override=False,
                lit_head_override=True,
            )
        ]
    )
    lanes = build_lanes([("主", track)])
    block = lanes[0].blocks[0]
    assert block.volume_head is False
    assert block.lit_head is True
    # tooltip 反映覆盖状态。
    tooltip = _line_block_tooltip(block)
    assert "音量柱特效：强制关" in tooltip
    assert "指示灯特效：强制开" in tooltip
