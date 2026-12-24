"""The title page: timeline, picture and settings of one title."""

from __future__ import annotations

from dataclasses import replace

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PyQt6.QtGui import QImage, QMouseEvent
from PyQt6.QtTest import QSignalSpy, QTest

from krok_helper.subtitle_render.domain.effect_catalog import ENTRY_ANIMATION_OPTIONS, EXIT_ANIMATION_OPTIONS
from krok_helper.subtitle_render.domain.models import (
    LyricsLayout,
    Style,
    SubtitleStyleScheme,
    TitleOverlay,
    TitleTimeWindow,
)
from krok_helper.subtitle_render.domain.timing import TimingTrack, TimingTrackMeta
from krok_helper.subtitle_render.frontend.properties.titles import placement, purposes, segments
from krok_helper.subtitle_render.frontend.properties.titles.board import TitleBoard, TitleContext
from krok_helper.subtitle_render.frontend.properties.titles.canvas import TitleCanvas
from krok_helper.subtitle_render.frontend.properties.titles.picture import Sprite
from krok_helper.subtitle_render.frontend.properties.titles.track import TitleTrack, TrackRow
from krok_helper.subtitle_render.settings import title_templates

SIZE = (1920, 1080)
TOTAL = 200_000


def _spans(title, total=TOTAL):
    return [(s.key, s.begin, s.end) for s in segments.segments(title, total)]


# ---------------------------------------------------------------------- time


@pytest.mark.parametrize(("title", "expected"), [
    (TitleOverlay(show_mode="whole"), [("whole", 0, TOTAL)]),
    (TitleOverlay(show_mode="head", head_offset_ms=500, duration_ms=4000), [("head", 500, 4500)]),
    (TitleOverlay(show_mode="tail", tail_offset_ms=1000, duration_ms=4000), [("tail", 195_000, 199_000)]),
    (TitleOverlay(show_mode="custom", custom_windows=[TitleTimeWindow(5, 5), TitleTimeWindow(10, 900)]),
     [("1", 10, 900)]),
    (TitleOverlay(show_mode="custom", custom_windows=[]), [("whole", 0, TOTAL)]),
])
def test_segments_show_when_the_title_is_on_screen(title, expected):
    assert _spans(title) == expected


@pytest.mark.parametrize(("mode", "key"), [("head", "head"), ("tail", "tail"), ("head_tail", "tail"), ("whole", "whole")])
def test_a_moved_segment_ends_up_where_it_was_put(mode, key):
    title = TitleOverlay(show_mode=mode, duration_ms=4000)
    placed = segments.place(title, key, 150_000, 156_000, TOTAL)
    assert _spans(placed)[-1][1:] == (150_000, 156_000)
    if mode == "head_tail":
        assert _spans(placed)[0] == _spans(title)[0]  # The opening did not move.


def test_changing_the_opening_fade_leaves_the_ending_alone():
    title = TitleOverlay(show_mode="head_tail", fade_in_ms=300)
    head, tail = segments.segments(segments.set_fade(title, "head", "in", 900), TOTAL)
    assert (head.fade_in, tail.fade_in) == (900, 300)


def test_a_new_segment_goes_where_nothing_is_shown():
    title = TitleOverlay(show_mode="custom", custom_windows=[TitleTimeWindow(0, 10_000)])
    added, key = segments.add(title, TOTAL, (200, 100))
    first, second = segments.segments(added, TOTAL)
    assert second.key == key and second.begin > first.end and (second.fade_in, second.fade_out) == (200, 100)


def test_a_segment_added_to_an_always_visible_title_makes_room():
    added, key = segments.add(TitleOverlay(show_mode="whole"), TOTAL, (0, 0))
    first, second = segments.segments(added, TOTAL)
    assert (first.begin, second.end, second.key) == (0, TOTAL, key) and first.end < second.begin


def test_the_last_segment_cannot_be_removed():
    title = TitleOverlay(show_mode="custom", custom_windows=[TitleTimeWindow(0, 10), TitleTimeWindow(20, 30)])
    once = segments.remove(title, "0")
    assert _spans(once) == [("0", 20, 30)]
    assert segments.remove(once, "0") == once


# ---------------------------------------------------------------------- place


@pytest.mark.parametrize("vertical", placement.VERTICAL)
@pytest.mark.parametrize("side", placement.ALIGN)
def test_moving_a_title_keeps_its_corner(vertical, side):
    layout = placement.corner(SIZE, vertical, side, 20)
    moved = placement.move(layout, 30, 40)
    assert (moved.line_y_position, placement.horizontal(moved)) == (vertical, side)
    signs = {"left": 1, "right": -1, "center": 1, "top": 1, "bottom": -1}
    assert placement.distance_x(moved) - placement.distance_x(layout) == 30 * signs[side]
    assert placement.distance_y(moved) - placement.distance_y(layout) == 40 * signs[vertical]
    assert placement.move(moved, -30, -40) == layout


def test_dragging_snaps_to_the_center_and_the_margin():
    layout = placement.corner(SIZE, "top", "left", 20)
    ink = QRectF(60, 60, 400, 80)
    dx, dy, guide_x, guide_y = placement.snap(ink, layout, 703, 438, SIZE, [], 10)
    assert (ink.center().x() + dx, ink.center().y() + dy) == (960, 540) and (guide_x, guide_y) == (960, 540)
    dx, dy, guide_x, guide_y = placement.snap(ink, layout, 4, 200, SIZE, [], 10)
    assert (dx, dy, guide_x, guide_y) == (0, 200, placement.safe_margin(1080), None)


def test_a_title_dropped_in_the_middle_stays_there_when_its_text_changes():
    layout = placement.corner(SIZE, "top", "left", 20)
    settled = placement.settle(layout, middle_x=True, middle_y=True, single_row=True)
    assert (settled.line_y_position, placement.horizontal(settled)) == ("center", "center")
    # Several rows keep their alignment, or they would jump sideways.
    rows = placement.settle(layout, middle_x=True, middle_y=False, single_row=False)
    assert rows == layout


# ---------------------------------------------------------------------- purposes and templates


def test_an_opening_title_leaves_before_the_first_lyric():
    title = purposes.opening_title(size=SIZE, first_lyric=5500)
    assert _spans(title) == [("head", 500, 5000)]


def test_a_template_fits_a_project_with_another_height():
    style = Style(layout_reference_height=1080, custom_style_schemes={"金色": SubtitleStyleScheme(font_size_px=60)})
    title = TitleOverlay(name="片尾", scheme_name="金色", own_layout=placement.corner(SIZE, "top", "left", 20),
                         show_mode="custom", custom_windows=[TitleTimeWindow(100_000, TOTAL)],
                         char_role_labels=[["甲"]], title_id="abc", time_source_id=None)
    rows = title_templates.with_template([], title_templates.capture_title(style, title, "我的片尾", TOTAL))
    (template,) = title_templates.templates_from_rows(rows)
    target = Style(layout_reference_height=2160, custom_style_schemes={})
    applied, fitted = title_templates.apply_template(target, template, 150_000)
    assert applied.custom_style_schemes["金色"].font_size_px == 120
    assert fitted.own_layout.horizontal_margin_px == 2 * title.own_layout.horizontal_margin_px
    assert _spans(fitted, 150_000) == [("0", 100_000, 150_000)]
    assert not fitted.title_id and not any(any(row) for row in fitted.char_role_labels)


def test_a_template_does_not_replace_a_scheme_of_the_project():
    title = TitleOverlay(scheme_name="金色", own_layout=LyricsLayout())
    source = Style(custom_style_schemes={"金色": SubtitleStyleScheme(font_size_px=60)})
    target = Style(custom_style_schemes={"金色": SubtitleStyleScheme(font_size_px=90)})
    template = title_templates.capture_title(source, title, "a", 0)
    assert title_templates.apply_template(target, template, 0)[0] is target


def test_saving_a_template_twice_replaces_it():
    template = title_templates.capture_title(Style(), TitleOverlay(), "a", 0)
    rows = title_templates.with_template(title_templates.with_template([], template), replace(template, height=720))
    assert [row["height"] for row in rows] == [720]
    assert title_templates.without_template(rows, "a") == []


# ---------------------------------------------------------------------- timeline


def _track(qapp, *titles, current=0):
    track = TitleTrack()
    track.resize(900, 200)
    track.set_song(TOTAL, [(20_000, 180_000)])
    track.set_rows([TrackRow(title.name, title.name, title.enabled, tuple(segments.segments(title, TOTAL)))
                    for title in titles], current, segments.segments(titles[current], TOTAL)[0].key)
    return track


def _drag(widget, start: QPointF, end: QPointF, modifiers=Qt.KeyboardModifier.NoModifier):
    button = Qt.MouseButton.LeftButton
    for kind, point in ((QEvent.Type.MouseButtonPress, start), (QEvent.Type.MouseMove, (start + end) / 2),
                        (QEvent.Type.MouseMove, end), (QEvent.Type.MouseButtonRelease, end)):
        event = QMouseEvent(kind, point, widget.mapToGlobal(point), button, button, modifiers)
        {QEvent.Type.MouseButtonPress: widget.mousePressEvent, QEvent.Type.MouseMove: widget.mouseMoveEvent,
         QEvent.Type.MouseButtonRelease: widget.mouseReleaseEvent}[kind](event)


def test_dragging_a_bar_moves_the_segment(qapp):
    title = TitleOverlay(show_mode="custom", custom_windows=[TitleTimeWindow(40_000, 80_000)])
    track = _track(qapp, title)
    placed = QSignalSpy(track.placed)
    bar = track._bar(0, track.rows[0].segments[0])
    scale = track._lane().width() / TOTAL
    _drag(track, bar.center(), bar.center() + QPointF(30_000 * scale, 0), Qt.KeyboardModifier.AltModifier)
    index, key, begin, end = placed[0]
    assert (index, key, end - begin) == (0, "0", 40_000) and abs(begin - 70_000) <= 100


def test_an_edge_snaps_to_the_lyrics(qapp):
    title = TitleOverlay(show_mode="custom", custom_windows=[TitleTimeWindow(40_000, 80_000)])
    track = _track(qapp, title)
    placed = QSignalSpy(track.placed)
    bar = track._bar(0, track.rows[0].segments[0])
    _drag(track, QPointF(bar.left() + 2, bar.center().y()), QPointF(track._x(20_300) + 2, bar.center().y()))
    assert list(placed[0]) == [0, "0", 20_000, 80_000]


def _double_click(track, x, bar):
    QTest.mouseDClick(track, Qt.MouseButton.LeftButton, pos=QPointF(x, bar.center().y()).toPoint())


def _type(track, text, key=Qt.Key.Key_Return):
    edit = track._entry.edit
    assert track._entry.isVisible() and edit.selectedText() == edit.text()
    QTest.keyClicks(edit, text)
    QTest.keyClick(edit, key)
    assert not track._entry.isVisible()


@pytest.mark.parametrize(("side", "text", "expected"), [
    ("begin", "0:30.5", (30_500, 80_000)),
    ("end", "1:30", (40_000, 90_000)),
    ("end", "0:10", (40_000, 40_000 + segments.MIN_MS)),  # Never before the start.
    ("end", "59:00", (40_000, TOTAL)),
    ("begin", "2:00", (120_000, 160_000)),  # Past the end the whole segment moves.
])
def test_double_clicking_an_end_opens_a_field_for_its_time(qapp, side, text, expected):
    title = TitleOverlay(show_mode="custom", custom_windows=[TitleTimeWindow(40_000, 80_000)])
    track = _track(qapp, title)
    track.show()
    placed = QSignalSpy(track.placed)
    bar = track._bar(0, track.rows[0].segments[0])
    _double_click(track, bar.left() + 2 if side == "begin" else bar.right() - 2, bar)
    _type(track, text)
    assert [list(args) for args in placed] == [[0, "0", *expected]]
    track.close()


def test_the_field_works_at_the_very_start_of_the_song_and_can_be_cancelled(qapp):
    track = _track(qapp, TitleOverlay(show_mode="whole"), TitleOverlay(show_mode="whole"), current=1)
    track.show()
    placed = QSignalSpy(track.placed)
    bar = track._bar(1, track.rows[1].segments[0])
    _double_click(track, bar.left() + 1, bar)
    assert track.rect().contains(track._entry.geometry())
    _type(track, "0:20", Qt.Key.Key_Escape)
    _double_click(track, bar.left() + 1, bar)
    _type(track, "abc")  # Not a time, so the field goes back to the time it had.
    assert len(placed) == 0
    _double_click(track, bar.left() + 1, bar)
    QTest.keyClicks(track._entry.edit, "0:20")
    QTest.mouseClick(track._entry.ok, Qt.MouseButton.LeftButton)
    assert [list(args) for args in placed] == [[1, "whole", 20_000, TOTAL]]
    track.close()


def test_a_title_with_the_time_of_another_has_no_field(qapp):
    track = _track(qapp, TitleOverlay())
    track.set_rows([replace(track.rows[0], follows="b")], 0, "whole")
    bar = track._bar(0, track.rows[0].segments[0])
    _double_click(track, bar.left() + 2, bar)
    assert track._entry is None


def test_the_eye_does_not_change_the_selection(qapp):
    track = _track(qapp, TitleOverlay(name="a"), TitleOverlay(name="b"))
    toggled, selected = QSignalSpy(track.toggled), QSignalSpy(track.selected)
    QTest.mouseClick(track, Qt.MouseButton.LeftButton, pos=QPoint(12, track._bar(
        1, track.rows[1].segments[0]).center().toPoint().y()))
    assert (len(toggled), len(selected)) == (1, 0) and toggled[0][0] == 1


# ---------------------------------------------------------------------- picture


def _canvas(layout, *, scale=100):
    canvas = TitleCanvas(SIZE)
    canvas.resize(960, 540)
    canvas.show_titles(0, {0: layout}, scale_pct=scale, single_row=True, faint=False)
    canvas.set_sprites({0: Sprite(QImage(400, 80, QImage.Format.Format_ARGB32), QRectF(60, 60, 400, 80),
                                  QRectF(60, 60, 400, 80))})
    return canvas


def _on_screen(canvas, x, y):
    return canvas._to_screen(QRectF(x, y, 0, 0)).topLeft()


def test_dragging_the_picture_moves_the_title(qapp):
    canvas = _canvas(placement.corner(SIZE, "top", "left", 20))
    done = []
    canvas.moved.connect(lambda layout, finished: finished and done.append(layout))
    _drag(canvas, _on_screen(canvas, 200, 100), _on_screen(canvas, 500, 340), Qt.KeyboardModifier.AltModifier)
    assert (done[0].horizontal_margin_px, done[0].line_y_margin_px) == (350, 290)
    # The old picture stays under the pointer until the new one is drawn.
    assert canvas.ink(0) == QRectF(360, 300, 400, 80)
    canvas.set_sprites(canvas.sprites)
    assert canvas.ink(0) == QRectF(60, 60, 400, 80)


def test_the_handle_changes_the_size(qapp):
    canvas = _canvas(placement.corner(SIZE, "top", "left", 20))
    done = []
    canvas.scaled.connect(lambda percent, finished: finished and done.append(percent))
    _drag(canvas, canvas._handle(), _on_screen(canvas, 860, 220))
    assert done == [200]


def test_escape_puts_the_title_back(qapp):
    layout = placement.corner(SIZE, "top", "left", 20)
    canvas = _canvas(layout)
    seen = []
    canvas.moved.connect(lambda value, finished: seen.append((value, finished)))
    button, none = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    for kind, point, handler in ((QEvent.Type.MouseButtonPress, _on_screen(canvas, 200, 100), canvas.mousePressEvent),
                                 (QEvent.Type.MouseMove, _on_screen(canvas, 700, 400), canvas.mouseMoveEvent)):
        handler(QMouseEvent(kind, point, canvas.mapToGlobal(point), button, button, none))
    QTest.keyClick(canvas, Qt.Key.Key_Escape)
    assert seen[-1] == (layout, False) and canvas.ink(0) == QRectF(60, 60, 400, 80)


# ---------------------------------------------------------------------- the page


@pytest.fixture
def make_board(qapp):
    boards = []

    def make(*titles, **fields):
        board = TitleBoard(populate_layouts=lambda combo: (combo.clear(), combo.addItem("默认", 0), combo.addItem("右上", 1)))
        board.context_provider = lambda: TitleContext(
            track=TimingTrack(meta=TimingTrackMeta(title="曲", artist="人")), duration_ms=TOTAL)
        board.resize(900, 700)
        board.show()
        board.set_style(Style(title_overlays=list(titles), layouts=[LyricsLayout(name="右上")], **fields))
        board._read_context()
        boards.append(board)
        return board

    yield make
    for board in boards:
        board.close()
        board.deleteLater()


def _pick(combo, data):
    combo.setCurrentIndex(combo.findData(data))


def test_adding_a_title_shows_it_and_selects_its_text(make_board):
    board = make_board(TitleOverlay(name="a"))
    edited = QSignalSpy(board.edited)
    board.add_purpose("opening")
    title = board.titles[1]
    assert (len(edited), board.current, title.enabled, title.name) == (1, 1, True, "开场曲名")
    assert board.content.text.textCursor().selectedText()
    board.add_purpose("opening")
    assert board.titles[2].name == "开场曲名 2"


def test_the_first_title_replaces_the_unused_one_of_a_new_project(make_board):
    unused = TitleOverlay(name="标题 1", enabled=False)
    board = make_board(unused)
    board.blank_provider = lambda: TitleOverlay(enabled=True)
    board.add_button.clicked.emit()
    assert [(title.name, title.enabled) for title in board.titles] == [("标题 1", True)]

    changed = make_board(replace(unused, text_template="自己写的"))
    changed.blank_provider = board.blank_provider
    changed.add_button.clicked.emit()
    assert [title.name for title in changed.titles] == ["标题 1", "标题 2"]


def test_the_button_adds_a_blank_title_and_the_arrow_offers_the_other_one(make_board, monkeypatch):
    board = make_board(TitleOverlay(name="a"))
    shown = []
    monkeypatch.setattr(board, "_popup", lambda menu, at: shown.append(menu))
    QTest.mouseClick(board.add_button.button, Qt.MouseButton.LeftButton)
    assert shown == [] and len(board.titles) == 2 and board.title.text_template == board.title.name
    QTest.mouseClick(board.add_button.dropButton, Qt.MouseButton.LeftButton)
    (menu,) = shown
    assert [action.text() for action in menu.actions()] == ["空白标题", "开场曲名"] and len(board.titles) == 2
    menu.actions()[1].trigger()
    assert board.title.text_template == "{title}\n{artist}"


def test_a_project_without_titles_offers_the_purposes(make_board):
    board = make_board()
    assert board.empty.isVisible() and not board.editor.isVisible()
    board.add_purpose("blank")
    assert board.editor.isVisible() and not board.empty.isVisible()
    board.remove(0)
    assert board.empty.isVisible() and board.current == -1


def test_a_copy_sits_next_to_the_original_with_its_own_place(make_board):
    board = make_board(TitleOverlay(name="a", layout_index=1, title_id="id"), TitleOverlay(name="b"))
    board.duplicate(0)
    original, copy, last = board.titles
    assert (copy.name, last.name, board.current, copy.title_id) == ("a 2", "b", 1, "")
    assert copy.own_layout is not None and copy.layout_index is None and original.layout_index == 1


def test_moving_a_title_leaves_the_shared_layout_alone(make_board):
    board = make_board(TitleOverlay(layout_index=1), TitleOverlay(layout_index=1))
    shared = board.style_.layouts[0]
    board.place.xChanged.emit(200)
    assert board.titles[0].own_layout.horizontal_margin_px == 200 and board.titles[0].layout_index is None
    assert board.titles[1].own_layout is None and board.style_.layouts[0] == shared
    assert board.place.layouts.currentData() == "own"
    _pick(board.place.layouts, 1)
    assert (board.titles[0].own_layout, board.titles[0].layout_index) == (None, 1)


def test_a_title_can_leave_the_default_layout(make_board):
    board = make_board(TitleOverlay(layout_index=0), line_y_margin_px=77, line_alignments=["right", "left"])
    assert board.place.layouts.currentData() == 0 and board.place.y.value() == 77
    board.place.yChanged.emit(90)
    own = board.titles[0].own_layout
    assert (own.line_y_margin_px, own.line_alignments, board.style_.line_y_margin_px) == (90, ["right", "left"], 77)


def test_typing_is_one_edit(make_board):
    board = make_board(TitleOverlay(text_template=""))
    drafted, edited = QSignalSpy(board.drafted), QSignalSpy(board.edited)
    QTest.keyClicks(board.content.text, "abc")
    assert (len(drafted), len(edited), board.title.text_template) == (3, 0, "abc")
    board.commit_text()
    assert len(edited) == 1
    board.content.insert("artist")
    assert board.title.text_template == "abc{artist}"


def test_undo_during_typing_drops_the_pending_text(make_board):
    title = TitleOverlay(text_template="old")
    board = make_board(title)
    board.content.text.setPlainText("new")
    board.set_style(replace(board.style_, title_overlays=[title]))
    edited = QSignalSpy(board.edited)
    board.commit_text()
    assert len(edited) == 0 and board.content.text.toPlainText() == "old"


def test_no_effect_means_no_transition_time(make_board):
    board = make_board(TitleOverlay(show_mode="head", fade_in_ms=700, fade_out_ms=300))
    _pick(board.time.entry.effect, "none")
    assert (board.title.fade_in_ms, board.title.fade_out_ms, board.title.entry_effect) == (0, 300, "fade")
    _pick(board.time.entry.effect, "crystal_shatter")
    assert (board.title.fade_in_ms, board.title.entry_effect) == (700, "crystal_shatter")
    board.time.entry.ms.setValue(900)
    assert board.title.fade_in_ms == 900


def test_the_animations_are_the_ones_of_the_lyrics(make_board):
    board = make_board(TitleOverlay(show_mode="head", fade_in_ms=700, fade_out_ms=300), wind_exit_direction="up")
    entry, exit_ = board.time.entry, board.time.exit
    for field, options in ((entry, ENTRY_ANIMATION_OPTIONS), (exit_, EXIT_ANIMATION_OPTIONS)):
        assert {field.effect.itemData(i) for i in range(field.effect.count())} == {key for _, key in options}
    _pick(entry.effect, "snow")
    _pick(exit_.effect, "wind_dissolve")
    assert (board.title.entry_effect, board.title.exit_effect) == ("snow", "wind_dissolve")
    assert not entry.direction_field.isVisible() and exit_.direction_field.isVisible()
    assert exit_.direction.currentData() is None
    _pick(exit_.direction, "left")
    assert (board.title.entry_direction, board.title.exit_direction) == (None, "left")
    _pick(exit_.effect, "none")
    assert not exit_.direction_field.isVisible() and board.title.fade_out_ms == 0


def test_lyrics_that_touch_are_one_stretch():
    assert segments.joined([(9, 12), (0, 5), (3, 4), (5, 7)]) == [(0, 7), (9, 12)]


def test_a_title_that_follows_another_only_chooses_its_effects(make_board):
    board = make_board(TitleOverlay(name="a", show_mode="head", duration_ms=4000, fade_in_ms=400), TitleOverlay(name="b"))
    board.select(1)
    _pick(board.time.source, 0)
    assert [(s.begin, s.end) for s in board._segments(1)] == [(s.begin, s.end) for s in board._segments(0)]
    assert not board.time.mode.isEnabled() and not board.time.begin.isEnabled() and not board.time.add.isVisible()
    before = board.titles
    _pick(board.time.entry.effect, "none")  # The length is the other title's.
    assert board.titles == before and board.time.entry.effect.currentData() == "fade"
    _pick(board.time.entry.effect, "crystal_shatter")
    assert board.titles[1].entry_effect == "crystal_shatter" and board.titles[0].entry_effect == "fade"


@pytest.mark.parametrize(("mode", "begin", "end", "expected"), [
    ("head", 1000, 3000, (1000, 4000)),
    ("tail", 1000, 3000, (TOTAL - 4000, TOTAL - 1000)),
    ("custom", 1000, 3000, (1000, 3000)),
])
def test_time_fields_describe_the_selected_segment(make_board, mode, begin, end, expected):
    board = make_board(TitleOverlay(show_mode="whole"))
    _pick(board.time.mode, mode)
    board.time.end.setValue(end)
    board.time.begin.setValue(begin)
    segment = board._segments(0)[0]
    assert (segment.begin, segment.end) == expected


def test_segments_can_be_added_and_removed(make_board):
    board = make_board(TitleOverlay(show_mode="head", duration_ms=4000))
    board.time.segmentAdded.emit()
    assert len(board._segments(0)) == 2 and board.key == "1" and board.time.strip.isVisible()
    board.time.segmentRemoved.emit("1")
    assert [(s.begin, s.end) for s in board._segments(0)] == [(0, 4000)] and not board.time.strip.isVisible()


def test_each_row_can_use_another_scheme(make_board):
    board = make_board(TitleOverlay(text_template="{title}\n{artist}"),
                       custom_style_schemes={"金色": SubtitleStyleScheme()})
    combo = board.look._rows[1][1]
    _pick(combo, "金色")
    assert board.title.char_role_labels[1] and set(board.title.char_role_labels[1]) == {"金色"}
    assert not any(board.title.char_role_labels[0])
    _pick(board.look._rows[1][1], "")
    assert not any(any(row) for row in board.title.char_role_labels)


def test_the_selection_follows_a_title_when_the_list_changes(make_board):
    board = make_board(TitleOverlay(name="a"), TitleOverlay(name="b"))
    board.select(1)
    board.set_style(replace(board.style_, title_overlays=[TitleOverlay(name="b")]))
    assert board.current == 0
    board.set_style(replace(board.style_, title_overlays=[]))
    assert board.current == -1


def test_templates_are_offered_in_the_add_menu(make_board, monkeypatch):
    from krok_helper.subtitle_render.frontend.properties.titles import board as module

    board = make_board(TitleOverlay(name="a", text_template="固定文字"))
    monkeypatch.setattr(module, "fluent_get_text", lambda *_, **__: ("我的标题", True))
    board.save_template(0)
    (template,) = board.templates.load()
    board.add_template(template)
    assert (board.title.name, board.title.text_template) == ("我的标题", "固定文字")
    monkeypatch.setattr(module, "fluent_question", lambda *_, **__: True)
    board.delete_template("我的标题")
    assert board.templates.load() == [] and len(board.titles) == 2


def test_the_page_says_why_a_title_is_not_visible(make_board):
    board = make_board(TitleOverlay(text_template="{album}"))
    board._say()
    assert "标签" in board.canvas.message
    board.content.text.setPlainText("")
    board._say()
    assert "输入" in board.canvas.message
