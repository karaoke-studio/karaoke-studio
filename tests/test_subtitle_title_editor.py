"""The title editor: rows are picked, placed and styled in a larger window."""

from __future__ import annotations

import random
from dataclasses import replace
from itertools import combinations

import pytest
from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt
from PyQt6.QtGui import QImage, QMouseEvent
from PyQt6.QtTest import QSignalSpy, QTest

from krok_helper.subtitle_render.domain.background import BackgroundSource
from krok_helper.subtitle_render.domain.models import (
    LyricsLayout,
    Style,
    SubtitleStyleScheme,
    TitleOverlay,
    with_title_rows,
)
from krok_helper.subtitle_render.domain.timing import TimingTrack, TimingTrackMeta
from krok_helper.subtitle_render.domain.title_rows import TitleRowStyle
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
from krok_helper.subtitle_render.frontend.properties.titles import row_settings
from krok_helper.subtitle_render.frontend.properties.titles.board import TitleBoard, TitleContext
from krok_helper.subtitle_render.frontend.properties.titles.editor import TitleEditor
from krok_helper.subtitle_render.frontend.properties.titles.label_places import apart, arrange
from krok_helper.subtitle_render.frontend.properties.titles.picture import Sprite
from krok_helper.subtitle_render.frontend.properties.titles.row_canvas import TitleRowCanvas
from krok_helper.subtitle_render.frontend.properties.titles.rows import TitleRows

SIZE = (1920, 1080)
TRACK = TimingTrack(meta=TimingTrackMeta(title="曲", artist="人"))
CTRL, SHIFT, ALT = (Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.ShiftModifier,
                    Qt.KeyboardModifier.AltModifier)
PLAIN = Qt.KeyboardModifier.NoModifier


def _title(text="A\nB\nC\nD", rows=None, **changes):
    layout = LyricsLayout(line_y_position="top", horizontal_margin_px=60, line_y_margin_px=60, line_gap_px=10,
                          line_alignments=["left"])
    title = TitleOverlay(enabled=True, text_template=text, own_layout=layout, layout_index=None, **changes)
    return with_title_rows(title, rows or {})


def _sprites(view, width=400):
    """Every row as a filled box of 40 px where the layout puts it."""
    boxes = {row: QRectF(60, top + view.spot(row)[2], width, view.heights[row]) for row, top in view.tops.items()}
    return {row: Sprite(QImage(8, 8, QImage.Format.Format_ARGB32), box, box) for row, box in boxes.items()}


@pytest.fixture
def canvas(qapp):
    title = _title()
    view = TitleRows(Style(title_overlays=[title]), title, TRACK, SIZE, ((400, 40),) * 4)
    canvas = TitleRowCanvas(SIZE)
    canvas.resize(960, 540)
    canvas.show_rows(view, {0}, current=0, faint=False)
    canvas.set_picture(view, _sprites(view), [])

    def pick(rows):
        canvas.show_rows(canvas.view, rows, current=0, faint=False)

    canvas.picked.connect(pick)
    canvas.show()
    yield canvas
    canvas.close()
    canvas.deleteLater()


def _at(canvas, x, y) -> QPointF:
    return canvas._to_screen(QRectF(x, y, 0, 0)).topLeft()


def _middle(canvas, row) -> QPointF:
    return canvas._to_screen(canvas.inks()[row]).center()


def _mouse(canvas, kind, point, modifiers=PLAIN):
    button = Qt.MouseButton.LeftButton
    kinds = {"press": QEvent.Type.MouseButtonPress, "move": QEvent.Type.MouseMove, "release": QEvent.Type.MouseButtonRelease}
    event = QMouseEvent(kinds[kind], point, canvas.mapToGlobal(point), button, button, modifiers)
    getattr(canvas, f"mouse{kind.capitalize()}Event")(event)


def _click(canvas, point, modifiers=PLAIN):
    _mouse(canvas, "press", point, modifiers)
    _mouse(canvas, "release", point, modifiers)


def _drag(canvas, start, end, modifiers=PLAIN):
    _mouse(canvas, "press", start, modifiers)
    _mouse(canvas, "move", (start + end) / 2, modifiers)
    _mouse(canvas, "move", end, modifiers)
    _mouse(canvas, "release", end, modifiers)


# ---------------------------------------------------------------------- picture


def test_rows_are_picked_by_clicking_them(canvas):
    _click(canvas, _middle(canvas, 1))
    assert canvas.rows == {1}
    _click(canvas, _middle(canvas, 3), CTRL)
    assert canvas.rows == {1, 3}
    _click(canvas, _middle(canvas, 1), CTRL)
    assert canvas.rows == {3}
    _click(canvas, _middle(canvas, 1), SHIFT)
    assert canvas.rows == {1, 2, 3}
    _click(canvas, _middle(canvas, 2))
    assert canvas.rows == {2}


def test_a_frame_picks_the_rows_it_touches_and_an_empty_spot_the_whole_title(canvas):
    inks = canvas.inks()
    _drag(canvas, _at(canvas, 900, inks[1].center().y()), _at(canvas, 300, inks[2].center().y()))
    assert canvas.rows == {1, 2}
    _click(canvas, _at(canvas, 1500, 900))
    assert canvas.rows == {0, 1, 2, 3}


def test_dragging_a_row_far_away_leaves_the_others_where_they_are(canvas):
    edited, before = [], canvas.inks()
    canvas.edited.connect(edited.append)
    start = _middle(canvas, 1)
    _drag(canvas, start, start + _at(canvas, 700, 600) - _at(canvas, 0, 0), ALT)
    view = edited[0]
    assert len(edited) == 1 and [group.start for group in view.groups] == [0, 1, 2]
    after = canvas.inks()
    assert after[1].topLeft() - before[1].topLeft() == QPointF(700, 600)
    assert all(after[row] == before[row] for row in (0, 2, 3))


def test_a_dragged_row_lines_up_with_the_others(canvas):
    edited = []
    canvas.edited.connect(edited.append)
    _click(canvas, _middle(canvas, 3))
    start = _middle(canvas, 3)
    _drag(canvas, start, start + _at(canvas, 3, 300) - _at(canvas, 0, 0))
    assert canvas.inks()[3].left() == canvas.inks()[0].left()
    canvas.snap = False
    start = _middle(canvas, 3)
    _drag(canvas, start, start + _at(canvas, 12, 0) - _at(canvas, 0, 0))
    assert canvas.inks()[3].left() == canvas.inks()[0].left() + 12


def test_the_corner_changes_the_size_of_the_picked_rows(canvas):
    edited = []
    canvas.edited.connect(edited.append)
    canvas.picked.emit({1})
    handle, ink = canvas._handle(), canvas.inks()[1]
    _drag(canvas, handle, handle + _at(canvas, ink.width(), ink.height()) - _at(canvas, 0, 0))
    assert edited[0].scale({1}) == 200 and edited[0].scale({0}) == 100
    assert edited[0].title.scale_pct == 100


def _corner(box, x, y) -> QPointF:
    return QPointF(box.right() if x > 0 else box.left(), box.bottom() if y > 0 else box.top())


@pytest.mark.parametrize("corner", [(-1, -1), (1, -1), (-1, 1), (1, 1)])
@pytest.mark.parametrize("vertical, side", [("top", "left"), ("bottom", "right"), ("center", "center"), ("top", "center")])
def test_every_corner_changes_the_size_and_the_opposite_one_stays(canvas, corner, vertical, side):
    edited = []
    canvas.edited.connect(edited.append)
    title = _title()
    title = replace(title, own_layout=replace(title.own_layout, line_y_position=vertical, line_alignments=[side],
                                              horizontal_margin_px=400, line_y_margin_px=300))
    view = TitleRows(Style(title_overlays=[title]), title, TRACK, SIZE, ((400, 40),) * 4)
    canvas.show_rows(view, {0, 1, 2, 3}, current=0, faint=False)
    canvas.set_picture(view, {row: Sprite(QImage(8, 8, QImage.Format.Format_ARGB32), view.frame(row), view.frame(row))
                              for row in range(4)}, [])

    def box():
        found = QRectF()
        for ink in canvas.inks().values():
            found = found.united(ink)
        return found

    before, x, y = box(), *corner
    assert set(canvas._corners()) == {(-1, -1), (1, -1), (-1, 1), (1, 1)}
    start = canvas._corners()[corner]
    assert canvas._hit(start) == corner
    _drag(canvas, start, start + _at(canvas, x * 100, y * 40) - _at(canvas, 0, 0))
    after = box()
    percent = edited[0].title.scale_pct
    assert len(edited) == 1 and percent > 115 and after.width() == pytest.approx(400 * percent / 100)
    # Line gaps keep their size, so only the text above them grows.
    assert abs((_corner(after, x, y) - _corner(before, x, y)).x()) > 25
    for axis, centered in (("x", side == "center"), ("y", vertical == "center")):
        kept = (lambda b: b.center()) if centered else (lambda b: _corner(b, -x, -y))
        assert getattr(kept(after), axis)() == pytest.approx(getattr(kept(before), axis)(), abs=.6)


def test_a_row_inside_a_group_stays_in_line_at_every_corner(canvas):
    edited = []
    canvas.edited.connect(edited.append)
    for corner in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
        canvas.picked.emit({1})
        start = canvas._corners()[corner]
        _drag(canvas, start, start + _at(canvas, corner[0] * 60, corner[1] * 6) - _at(canvas, 0, 0))
        view = edited[-1]
        assert view.item(1).scale_pct > 105 and view.spot(1) == ("left", 0, 0) and len(view.groups) == 1
    # The middle of a row still moves it.
    assert canvas._hit(_middle(canvas, 1)) == 1


def test_handles_of_rows_that_go_on_outside_the_picture_stay_in_reach(canvas):
    view = TitleRows(canvas.view.style, canvas.view.title, TRACK, SIZE, ((2400, 40),) * 4)
    canvas.set_picture(view, _sprites(view, 2400), [])
    canvas.picked.emit({0, 1, 2, 3})
    assert all(canvas.rect().toRectF().contains(at) for at in canvas._corners().values())


def test_keys_move_the_rows_and_escape_takes_a_drag_back(canvas):
    edited = []
    canvas.edited.connect(edited.append)
    canvas.picked.emit({1})
    QTest.keyClick(canvas, Qt.Key.Key_Right)
    QTest.keyClick(canvas, Qt.Key.Key_Down, SHIFT)
    assert edited[-1].spot(1)[1:] == (1, 10)
    before, start = canvas.inks(), _middle(canvas, 1)
    _mouse(canvas, "press", start)
    _mouse(canvas, "move", start + QPointF(200, 100))
    assert canvas.inks() != before
    QTest.keyClick(canvas, Qt.Key.Key_Escape)
    assert canvas.inks() == before and len(edited) == 2
    QTest.keySequence(canvas, "Ctrl+A")
    assert canvas.rows == {0, 1, 2, 3}


def _numbers(canvas) -> dict:
    canvas.grab()
    return {(measure.kind, min(measure.rows)): round(measure.value) for measure, _ in canvas._labels}


def _number(canvas, kind, row) -> QPointF:
    canvas.grab()
    return next(box.center() for measure, box in canvas._labels if (measure.kind, min(measure.rows)) == (kind, row))


def test_the_distances_of_the_selected_rows_are_written_beside_them(canvas):
    canvas.picked.emit({0, 1, 2, 3})
    # One number for the gaps as long as they are the same, and every edge of the picture.
    assert _numbers(canvas) == {("gap", 0): 10, ("size", 0): 100, ("left", 0): 60, ("right", 0): 1460,
                                ("top", 0): 60, ("bottom", 0): 830}
    assert {measure.kind for measure, _ in canvas._labels if measure.own} == {"gap", "size", "left", "top"}
    canvas.picked.emit({1})
    assert _numbers(canvas) == {("gap", 1): 10, ("gap", 2): 10, ("size", 1): 100, ("left", 1): 60, ("right", 1): 1460}
    canvas.view = canvas.view.set_gap({1}, 35)
    canvas.picked.emit({0, 1, 2, 3})
    assert [value for (kind, _), value in _numbers(canvas).items() if kind == "gap"] == [35, 10, 10]
    boxes = [box for _, box in canvas._labels]
    assert not any(a.intersects(b) for i, a in enumerate(boxes) for b in boxes[:i])
    canvas.guides = False
    assert not _numbers(canvas)


def test_several_groups_show_the_margins_they_are_placed_by(canvas):
    canvas.view = canvas.view.corner({2, 3}, "bottom", "right")
    canvas.picked.emit({0, 1, 2, 3})
    assert _numbers(canvas) == {("gap", 0): 10, ("left", 0): 60, ("top", 0): 60,
                                ("gap", 2): 10, ("right", 2): 60, ("bottom", 2): 60, ("size", 0): 100}
    # A row that was moved out of line is as far away as it looks.
    canvas.view = canvas.view.move({1}, 0, 7)
    canvas.picked.emit({1})
    assert _numbers(canvas)["gap", 1] == 17 and not canvas._labels[0][0].own


@pytest.mark.parametrize("width", [1500, 1740, 1800, 2400])
@pytest.mark.parametrize("side", ["left", "center", "right"])
def test_numbers_make_way_for_each_other_and_for_wide_rows(canvas, width, side):
    title = _title()
    title = replace(title, own_layout=replace(title.own_layout, line_alignments=[side]))
    view = TitleRows(Style(title_overlays=[title]), title, TRACK, SIZE, ((width, 40),) * 4)
    boxes = [view.frame(row) for row in range(4)]
    canvas.show_rows(view, {0}, current=0, faint=False)
    canvas.set_picture(view, {row: Sprite(QImage(8, 8, QImage.Format.Format_ARGB32), box, box)
                              for row, box in enumerate(boxes)}, [])
    screen = canvas.screen()[0]
    for rows in ({0}, {1}, {3}, {1, 2}, {0, 1, 2, 3}):
        canvas.picked.emit(rows)
        canvas.grab()
        labels = [box for _, box in canvas._labels]
        assert len(labels) >= 5 and all(QRectF(canvas.rect()).contains(box) for box in labels)
        assert not any(a.intersects(b) for a, b in combinations(labels, 2))
        texts = [canvas._to_screen(box).intersected(screen).adjusted(3, 3, -3, -3) for box in boxes]
        assert not any(label.intersects(text) for label in labels for text in texts)


def test_crowded_numbers_move_apart_as_little_as_possible():
    area = QRectF(0, 0, 400, 300)
    boxes = [QRectF(10, 100, 50, 22), QRectF(20, 104, 50, 22), QRectF(200, 100, 50, 22)]
    first, second, other = apart(boxes, area)
    assert (first.top(), second.top(), other) == (90, 114, boxes[2])
    # At the edge there is only one way to go.
    assert [box.top() for box in apart([QRectF(0, 0, 50, 22), QRectF(0, 1, 50, 22)], area)] == [2, 26]
    chance = random.Random(3)
    for _ in range(200):
        boxes = [QRectF(chance.uniform(0, 350), chance.uniform(0, 278), 50, 22) for _ in range(8)]
        assert not any(a.intersects(b) for a, b in combinations(apart(boxes, area), 2))
    # A later choice is taken before text or another number is covered.
    size, text = QRectF(0, 0, 50, 22), QRectF(0, 0, 200, 60)
    places = arrange([(size, [QPointF(100, 30), QPointF(300, 30)]), (size, [QPointF(300, 30), QPointF(300, 90)])], [text], area)
    assert [box.center() for box in places.boxes] == [QPointF(300, 30), QPointF(300, 90)]


def test_a_number_can_be_dragged(canvas):
    edited = []
    canvas.edited.connect(edited.append)
    canvas.snap = False
    canvas.picked.emit({0, 1, 2, 3})
    start = _number(canvas, "gap", 0)
    _drag(canvas, start, start + _at(canvas, 50, 20) - _at(canvas, 0, 0))
    assert edited[-1].place(0).line_gap_px == 30 and canvas.rows == {0, 1, 2, 3}
    start = _number(canvas, "right", 0)
    _drag(canvas, start, start + _at(canvas, 100, 90) - _at(canvas, 0, 0))
    place = edited[-1].place(0)
    assert (place.horizontal_margin_px, place.line_y_margin_px) == (160, 60)  # Only sideways.
    canvas.view = canvas.view.corner({2, 3}, "bottom", "left")
    canvas.picked.emit({2, 3})
    start = _number(canvas, "gap", 2)
    _drag(canvas, start, start + _at(canvas, 0, -20) - _at(canvas, 0, 0))
    assert edited[-1].gaps({3}) == [50] and edited[-1].gaps({1}) == [30]
    # Another group is changed without selecting it alone.
    canvas.picked.emit({0, 1, 2, 3})
    start = _number(canvas, "bottom", 2)
    _drag(canvas, start, start + _at(canvas, 0, -40) - _at(canvas, 0, 0))
    assert edited[-1].place(2).line_y_margin_px == edited[-2].place(2).line_y_margin_px + 40
    assert edited[-1].place(0) == edited[-2].place(0) and len(edited) == 4


def test_a_number_can_be_typed(canvas):
    edited = []
    canvas.edited.connect(edited.append)
    canvas.picked.emit({0, 1, 2, 3})

    def write(kind, value, key=Qt.Key.Key_Return):
        point = _number(canvas, kind, 0)
        QTest.mouseDClick(canvas, Qt.MouseButton.LeftButton, PLAIN, point.toPoint())
        assert not canvas.number.isHidden() and canvas.rect().contains(canvas.number.geometry())
        canvas.number.setValue(value)
        QTest.keyClick(canvas.number, key)
        assert canvas.number.isHidden()

    write("gap", 24)
    write("left", 200)
    write("bottom", 500)
    place = edited[-1].place(0)
    assert (place.line_gap_px, place.horizontal_margin_px) == (24, 200) and _numbers(canvas)["bottom", 0] == 500
    write("top", 5, Qt.Key.Key_Escape)
    assert len(edited) == 3
    write("top", round(place.line_y_margin_px))
    assert len(edited) == 3  # Nothing changed.


def test_the_size_is_written_at_the_handle(canvas):
    edited = []
    canvas.edited.connect(edited.append)

    def size():
        canvas.grab()
        return next((measure, box) for measure, box in canvas._labels if measure.kind == "size")

    def write(*keys):
        QTest.mouseDClick(canvas, Qt.MouseButton.LeftButton, PLAIN, size()[1].center().toPoint())
        assert not canvas.number.isHidden()
        for key in (*keys, Qt.Key.Key_Return):
            QTest.keyClick(canvas.number, key)

    canvas.picked.emit({1})
    measure, box = size()
    assert measure.text == "100 %" and (box.center() - canvas._handle()).manhattanLength() < 110
    assert not any(box.intersects(canvas._to_screen(ink)) for ink in canvas.inks().values())
    write(Qt.Key.Key_5, Qt.Key.Key_0)
    assert edited[-1].scales({0, 1}) == [100, 50] and size()[0].text == "50 %"
    # It can be dragged like the handle, and shows the size while either moves.
    start = size()[1].center()
    _mouse(canvas, "press", start)
    _mouse(canvas, "move", start + QPointF(60, 20))
    assert int(size()[0].text.split()[0]) > 50 and not canvas._drag["label"]
    _mouse(canvas, "release", start + QPointF(60, 20))
    assert edited[-1].scales({1})[0] > 50 and len(edited) == 2
    # Rows of different sizes stay that way until a number is typed.
    canvas.picked.emit({0, 1})
    assert size()[0].text == "—"
    write()
    assert len(edited) == 2 and canvas.number.isHidden()
    write(Qt.Key.Key_8, Qt.Key.Key_0)
    assert edited[-1].scales({0, 1, 2}) == [80, 80, 100] and size()[0].text == "80 %"
    canvas.picked.emit({0, 1, 2, 3})
    write(Qt.Key.Key_3, Qt.Key.Key_0)
    assert edited[-1].title.scale_pct == 30 and edited[-1].item(0).scale_pct == 80


def test_a_click_on_another_title_picks_that_title(canvas):
    other = QRectF(1000, 800, 300, 60)
    canvas.set_picture(canvas.view, _sprites(canvas.view), [
        (1, Sprite(QImage(8, 8, QImage.Format.Format_ARGB32), other, other), LyricsLayout())])
    asked = QSignalSpy(canvas.titlePicked)
    _click(canvas, _at(canvas, 1100, 830))
    assert list(asked) == [[1]]


# ---------------------------------------------------------------------- window


@pytest.fixture
def open_editor(qapp):
    made = []

    def make(*titles, **fields):
        board = TitleBoard(populate_layouts=lambda combo: (combo.clear(), combo.addItem("默认", 0)))
        board.context_provider = lambda: TitleContext(
            track=TRACK, duration_ms=200_000, background=BackgroundSource(kind="solid", color="#000000"))
        board.set_style(Style(title_overlays=list(titles or [_title()]), **fields))
        board._read_context()
        editor = TitleEditor(board, board)
        editor.show()
        made.append((board, editor))
        return board, editor

    yield make
    for board, editor in made:
        if editor.isVisible():
            editor.reject()
        editor.deleteLater()
        board.close()
        board.deleteLater()


def test_the_whole_title_stays_selected_when_rows_are_added(open_editor):
    board, editor = open_editor()
    assert editor.rows == {0, 1, 2, 3} and editor.picked_label.text() == "整个标题"
    editor.content.text.setPlainText("A\nB\nC\nD\nE")
    editor.content.finished.emit()
    assert board.title.text_template == "A\nB\nC\nD\nE" and editor.rows == {0, 1, 2, 3, 4}


def test_the_text_cursor_picks_the_row_it_is_in(open_editor):
    _board, editor = open_editor()
    editor.activateWindow()
    QTest.qWait(20)
    editor.canvas.textRequested.emit(2)
    assert editor.content.text.textCursor().blockNumber() == 2 and editor.content.text.hasFocus()
    assert editor.rows == {2} and editor.picked_label.text() == "第 3 行"
    QTest.keyClick(editor.content.text, Qt.Key.Key_Up, SHIFT)
    assert editor.rows == {1, 2} and editor.picked_label.text() == "第 2–3 行"


def test_the_credits_of_a_song_go_to_another_corner(open_editor):
    board, editor = open_editor(_title("曲名\nOPENING\n歌手\n作詞"))
    edits = QSignalSpy(board.edited)
    editor.pick({0, 1})
    editor.settings.corner.picked.emit("top", "center")
    editor.pick({2, 3})
    editor.settings.corner.picked.emit("bottom", "left")
    editor.settings.size.setValue(45)
    editor.settings.gap.setValue(4)
    view = board.rows()
    assert len(edits) == 4 and [(group.start, group.stop) for group in view.groups] == [(0, 2), (2, 4)]
    first, second = view.place(0), view.place(2)
    assert (first.line_y_position, view.spot(0)[0]) == ("top", "center")
    assert (second.line_y_position, view.spot(2)[0], second.line_y_margin_px) == ("bottom", "left", 60)
    assert view.scale({2, 3}) == 45 and view.scale({0, 1}) == 100
    assert view.gaps({3}) == [4] and view.gaps({1}) == [10]
    # The button puts them back in one flow.
    editor.settings.join.click()
    assert len(board.rows().groups) == 1


def test_letter_spacing_belongs_to_the_selected_rows(open_editor):
    board, editor = open_editor()
    spin = editor.settings.spacing
    before = spin.value()
    editor.pick({1})
    spin.setValue(before + 9)
    assert set(board.title.row_styles) == {1}
    editor.pick({0, 1})
    assert spin.text() == "—"  # The rows differ.
    spin.setValue(before)
    assert not board.title.row_styles


def test_global_title_choice_and_edit_link_with_similarly_named_role(qapp):
    from krok_helper.subtitle_render.domain.models import TITLE_GLOBAL_SCHEME

    panel = PropertyPanel()
    panel.set_style(Style(title_overlays=[_title("A")]))
    panel.set_roles(["全局默认"])
    panel.set_current_scheme_key("custom:标题")
    board = panel._title_board
    combo = board.look.scheme
    assert combo.findData("全局默认") >= 0
    assert combo.findData(TITLE_GLOBAL_SCHEME) >= 0
    assert combo.findData("全局默认") != combo.findData(TITLE_GLOBAL_SCHEME)
    combo.setCurrentIndex(combo.findData(TITLE_GLOBAL_SCHEME))
    assert panel.subtitle_style.title_overlays[0].scheme_name == TITLE_GLOBAL_SCHEME
    board.look.schemeEditRequested.emit()
    assert panel.current_scheme_key() == "global"
    assert panel._color_state_combo.currentData() == "before"


def test_large_editor_can_switch_between_global_and_builtin(open_editor):
    from krok_helper.subtitle_render.domain.models import TITLE_GLOBAL_SCHEME

    board, editor = open_editor()
    editor.pick({0, 1, 2, 3})
    combo = editor.settings.scheme
    combo.setCurrentIndex(combo.findData(TITLE_GLOBAL_SCHEME))
    assert board.title.scheme_name == board.look.scheme.currentData() == TITLE_GLOBAL_SCHEME
    combo.setCurrentIndex(0)
    assert board.title.scheme_name is None


def test_a_row_takes_the_colors_of_a_scheme(open_editor):
    board, editor = open_editor(custom_style_schemes={"主唱": SubtitleStyleScheme()})
    combo = editor.settings.scheme
    editor.pick({2})
    assert combo.currentData() == ""
    combo.setCurrentIndex(combo.findData("主唱"))
    assert board.rows().role(2) == "主唱" and not board.rows().role(1)
    editor.pick({0, 1, 2, 3})
    combo.setCurrentIndex(combo.findData("主唱"))
    assert board.title.scheme_name == "主唱" and not board.rows().role(2)


def test_the_whole_title_says_when_its_rows_have_other_schemes(open_editor):
    board, editor = open_editor(custom_style_schemes={"主唱": SubtitleStyleScheme()})
    combo = editor.settings.scheme
    editor.pick({2})
    combo.setCurrentIndex(combo.findData("主唱"))
    editor.pick({0, 1, 2, 3})
    assert combo.currentText() == "各行不同"
    combo.setCurrentIndex(0)
    assert board.title.scheme_name is None and not board.rows().role(2) and combo.currentText() == "内置「标题」"


def test_the_characters_of_one_row_are_styled_in_the_window_of_the_lyrics_list(open_editor, monkeypatch):
    board, editor = open_editor(_title("A\n\nC"))
    asked, menus = QSignalSpy(board.rowRequested), []
    monkeypatch.setattr(row_settings.RoundMenu, "exec", lambda menu, _at: menus.append(menu))
    editor.pick({2})
    editor.settings.characters.click()
    assert list(asked) == [[0, 2, "chars"]] and not menus
    editor.pick({0, 1, 2})
    editor.settings.characters.click()
    actions = menus[0].actions()
    assert [action.text() for action in actions] == ["第 1 行：A", "第 3 行：C"]
    actions[0].trigger()
    assert list(asked)[1:] == [[0, 0, "chars"]]


def test_undo_and_other_pages_are_followed(open_editor):
    board, editor = open_editor()
    before = board.style_
    editor.pick({1})
    editor.settings.size.setValue(50)
    board.set_style(before)
    assert editor.settings.size.value() == 100 and editor.rows == {1}
    board.style_provider = lambda: replace(before, title_overlays=[_title(rows={1: TitleRowStyle(scale_pct=70)})])
    board.pull_style()
    assert editor.settings.size.value() == 70


def test_the_window_shows_another_title_and_closes_without_any(open_editor):
    board, editor = open_editor(_title(name="a"), _title("X\nY", name="b"))
    editor.pick({1})
    editor.titles.setCurrentIndex(1)
    assert board.current == 1 and editor.rows == {0, 1} and editor.content.text.toPlainText() == "X\nY"
    closed = QSignalSpy(editor.finished)
    board.set_style(Style(title_overlays=[]))
    assert len(closed) == 1 and board._larger is None


def test_rows_that_are_not_next_to_each_other_have_no_common_corner(open_editor):
    board, editor = open_editor()
    editor.pick({0, 2})
    assert editor.settings.corner.isHidden() and not editor.settings.apart.isHidden()
    editor.settings.align.valueChanged.emit("right")
    assert [board.rows().spot(row)[0] for row in range(4)] == ["right", "left", "right", "left"]


def test_the_page_opens_one_window_and_another_project_closes_it(qapp):
    panel = PropertyPanel()
    try:
        panel.set_title_providers(context_provider=lambda: TitleContext(track=TRACK, duration_ms=200_000))
        panel.setCurrentIndex([spec[0] if isinstance(spec, (tuple, list)) else getattr(spec, "route_key", spec)
                               for spec in panel._PAGE_SPECS].index("title"))
        panel.show()
        for _ in range(100):
            if panel._title_board is not None:
                break
            QTest.qWait(20)
        panel.set_style(replace(panel._style, title_overlays=[_title()]))
        board, undone = panel._title_board, QSignalSpy(panel.undoRequested)
        board.enlarge.click()
        editor = panel._title_editor
        board.enlarge.click()
        assert panel._title_editor is editor and board._larger is editor.canvas
        editor.undo_button.click()
        assert len(undone) == 1
        panel.set_project_generation(panel._project_generation + 1)
        assert panel._title_editor is None and board._larger is None
    finally:
        panel.close()
        panel.deleteLater()
