"""The title editor: rows are picked, placed and styled in a larger window."""

from __future__ import annotations

from dataclasses import replace

import pytest
from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt
from PyQt6.QtGui import QFont, QImage, QMouseEvent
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
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel, _font_weight_combo_items
from krok_helper.subtitle_render.frontend.properties.titles.board import TitleBoard, TitleContext
from krok_helper.subtitle_render.frontend.properties.titles.editor import TitleEditor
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
    view = TitleRows(Style(title_overlays=[title]), title, TRACK, SIZE, (40,) * 4)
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
        editor = TitleEditor(board, board, weights=_font_weight_combo_items)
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


def test_a_look_belongs_to_the_selected_rows_until_it_is_reset(open_editor):
    board, editor = open_editor()
    settings = editor.settings
    editor.pick({1})
    settings.colors["fill"].colorEntered.emit("#FFE066")
    settings.fonts["font_family"].setCurrentFont(QFont("Arial"))
    settings.numbers["stroke_width_px"].setValue(9)
    look = board.title.row_styles[1]
    assert (look.fill.color, look.font_family, look.stroke_width_px) == ("#FFE066", "Arial", 9)
    assert set(board.title.row_styles) == {1}
    editor.pick({0, 1})
    assert settings.numbers["stroke_width_px"].text() == "—"  # The rows differ.
    settings.numbers["stroke_width_px"].setValue(3)
    assert [board.title.row_styles[row].stroke_width_px for row in (0, 1)] == [3, 3]
    settings.reset_colors.click()
    assert board.title.row_styles == {1: TitleRowStyle(font_family="Arial")}
    settings.reset_font.click()
    assert not board.title.row_styles


def test_glow_and_shadow_are_switched_apart(open_editor):
    board, editor = open_editor()
    settings = editor.settings
    editor.pick({0})
    glow, shadow = settings.glow.isChecked(), settings.shadow.isChecked()
    settings.glow.click()
    assert (settings.glow.isChecked(), settings.shadow.isChecked()) == (not glow, shadow)
    settings.shadow.click()
    assert (settings.glow.isChecked(), settings.shadow.isChecked()) == (not glow, not shadow)
    assert all(line.isHidden() == shadow for line in settings.shadow_lines)
    assert set(board.title.row_styles) == {0}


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
