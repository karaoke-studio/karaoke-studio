from dataclasses import replace

import pytest
from PyQt6.QtCore import QRectF
from PyQt6.QtWidgets import QApplication

from krok_helper.subtitle_render.domain.models import (
    Style,
    LyricsLayout,
    TimingTrack,
    TimingLine,
    TimingChar,
    style_to_dict,
    style_from_dict,
    rescale_layout_sizes,
)
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


def track_one():
    return TimingTrack(lines=[TimingLine(chars=[TimingChar("AB", 0)], end_ms=3000)])


def base_style(**changes):
    return replace(Style(), font_family="Arial", font_size_px=40,
                   line_alignments=["left"], smart_horizontal="none",
                   line_y_position="top", line_y_margin_px=100,
                   horizontal_margin_px=80, entry_anim="none", exit_anim="none",
                   **changes)


def test_offsets_roundtrip_old_projects_and_scaling():
    style = Style(line_offsets_x=[27, -45], layouts=[LyricsLayout(line_offsets_x=[-70, 90])])
    restored = style_from_dict(style_to_dict(style))
    assert restored.line_offsets_x == [27, -45]
    assert restored.layouts[0].line_offsets_x == [-70, 90]
    assert style_from_dict({}).line_offsets_x == []
    scaled = rescale_layout_sizes(restored, restored.layout_reference_height * 2)
    assert scaled.line_offsets_x == [54, -90]
    assert scaled.layouts[0].line_offsets_x == [-140, 180]


@pytest.mark.parametrize("rows", [2, 3, 4])
@pytest.mark.parametrize("force_bottom", [False, True])
def test_single_page_alignment_and_offset_share_the_row(rows, force_bottom):
    from krok_helper.subtitle_render.engine.layout.line.alignment import lane_alignment, lane_offset_x

    style = replace(base_style(), line_y_position="bottom", smart_horizontal="none",
                    line_alignments=["left"] + ["right"] * (rows - 1),
                    line_offsets_x=list(range(10, 10 + rows)),
                    force_top_bottom_n3=force_bottom)
    assert lane_alignment(style, 0, 1) == ("right" if force_bottom else "left")
    assert lane_offset_x(style, 0, 1) == (9 + rows if force_bottom else 10)


@pytest.mark.parametrize("position,rows", [("bottom", [1, 2]), ("center", [1, 2]), ("top", [0, 1])])
def test_short_page_uses_the_alignment_and_offset_of_the_rows_it_sits_on(position, rows):
    """分页已把短页的行位下移，对齐和偏移不能再移一次，否则两行会都取到最后一行。"""
    from krok_helper.subtitle_render.engine.layout.line.alignment import (
        lane_alignment, lane_offset_x, lane_offset_y, short_page_row_offset,
    )

    style = replace(base_style(), line_y_position=position, dual_line_layout=True,
                    line_alignments=["left", "center", "right"],
                    line_offsets_x=[10, 20, 30], line_offsets_y=[1, 2, 3])
    shift = short_page_row_offset(position, 3, 2)
    assert [shift, shift + 1] == rows
    for row in rows:
        assert lane_alignment(style, row, 2) == style.line_alignments[row]
        assert lane_offset_x(style, row, 2) == style.line_offsets_x[row]
        assert lane_offset_y(style, row, 2) == style.line_offsets_y[row]


def test_forced_single_line_keeps_the_last_slot_when_lifted_by_a_collision():
    from krok_helper.subtitle_render.engine.layout.line.alignment import lane_alignment

    style = replace(base_style(), line_y_position="bottom", dual_line_layout=True,
                    line_alignments=["left", "center", "right"], force_top_bottom_n3=True)
    assert [lane_alignment(style, row, 1) for row in (1, 2)] == ["right", "right"]


def test_offset_editor_catalog_add_remove_and_restore(qapp):
    panel = PropertyPanel()
    original = Style(line_offsets_x=[12, -34])
    panel.set_style(original)
    inspector = panel._layout_inspector
    inspector.rows[1].click()
    assert panel._row_x_spin.value() == -34
    panel._row_x_spin.setValue(-55)
    assert panel.subtitle_style.line_offsets_x == [12, -55]
    inspector.add.click()  # bottom: new slot at the beginning
    assert panel.subtitle_style.line_offsets_x == [0, 12, -55]
    assert inspector.rows[0].isChecked()
    inspector.rows[1].click()
    panel._row_delete_button.click()
    assert panel.subtitle_style.line_offsets_x == [0, -55]
    panel.set_style(original)
    inspector.rows[0].click()
    assert panel._row_x_spin.value() == 12
    panel.set_style(Style(layouts=[LyricsLayout(name="custom", line_offsets_x=[4, 5])]))
    panel._layout_combo.setCurrentIndex(1)
    assert panel._row_x_spin.value() == 4  # Row 1 stays selected in the other layout.
    panel._row_x_spin.setValue(-23)
    assert panel.subtitle_style.layouts[0].line_offsets_x == [-23, 5]
    assert panel.subtitle_style.line_offsets_x == []
    assert panel._layout_stage.draft.line_offsets_x == [-23, 5]


def test_free_layout_roundtrip_scale_and_row_identity(qapp):
    style = Style(line_offsets_y=[13, -6], layouts=[
        LyricsLayout(line_offsets_x=[3, 4], line_offsets_y=[-40, 21])])
    restored = style_from_dict(style_to_dict(style))
    assert restored.line_offsets_y == [13, -6]
    assert restored.layouts[0].line_offsets_y == [-40, 21]
    assert style_from_dict({}).line_offsets_y == []
    scaled = rescale_layout_sizes(restored, restored.layout_reference_height * 2)
    assert scaled.line_offsets_y == [26, -12]
    assert scaled.layouts[0].line_offsets_y == [-80, 42]
    panel = PropertyPanel()
    panel.set_style(restored)
    panel.select_layout_index(1)
    panel._layout_inspector.add.click()
    assert panel.subtitle_style.layouts[0].line_offsets_y == [0, -40, 21]
    panel._layout_inspector.rows[1].click()
    assert panel._row_y_spin.value() == -40
    panel._row_delete_button.click()
    assert panel.subtitle_style.layouts[0].line_offsets_y == [0, 21]
    draft = panel._layout_stage.draft
    assert (draft.line_alignments[1], draft.line_offsets_x[1], draft.line_offsets_y[1]) == ("right", 4, 21)
    assert panel.subtitle_style.line_offsets_y == [13, -6]
    panel.close()
    panel.deleteLater()


@pytest.mark.parametrize("anchor", ["top", "center", "bottom"])
@pytest.mark.parametrize("row", [0, 1])
def test_rule_drag_preserves_other_row_and_group_drag_keeps_gap(row, anchor):
    from krok_helper.subtitle_render.frontend.properties.layout_edit import move_rows, row_boxes

    size = (1920, 1080)
    layout = LyricsLayout(line_y_position=anchor, line_gap_px=44, smart_horizontal="none")
    boxes, _ = row_boxes(layout, size, 70, False)
    result, _ = move_rows(layout, {row}, 3, -17, boxes, size)
    moved, _ = row_boxes(result, size, 70, False)
    assert moved[row] == boxes[row].translated(3, -17)
    assert moved[1-row] == boxes[1-row]
    group, _ = move_rows(layout, {0, 1}, 0, 25, boxes, size)
    assert group.line_gap_px == 44
    assert row_boxes(group, size, 70, False)[0] == [b.translated(0, 25) for b in boxes]


def test_free_drag_snap_and_alt_preserve_independent_offsets():
    from krok_helper.subtitle_render.frontend.properties.layout_edit import move_rows, row_boxes

    size = (1280, 720)
    layout = LyricsLayout(line_alignments=["left", "left", "right"], line_offsets_y=[0, 0, 8],
                          line_offsets_x=[5, 23, 6], smart_horizontal="none")
    boxes, _ = row_boxes(layout, size, 50, False)
    dx = round(640 - boxes[1].center().x()) + 1
    moved, guide = move_rows(layout, {1}, dx, 36, boxes, size, snap=5)
    assert guide == 640
    assert moved.line_alignments == ["left", "center", "right"]
    assert moved.line_offsets_x == [5, 0, 6]
    assert moved.line_offsets_y == [0, 36, 8]
    assert layout.line_offsets_y == [0, 0, 8]
    moved, guide = move_rows(layout, {1}, dx, 36, boxes, size, snap=0)
    assert guide is None
    assert moved.line_offsets_x == [5, 23 + dx, 6]


def test_larger_window_borrows_the_page_canvas_and_edits_the_project(qtbot):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest

    panel = PropertyPanel()
    qtbot.addWidget(panel)
    original = Style(layouts=[LyricsLayout(name="test", layout_id="custom", line_gap_px=35, smart_horizontal="none")])
    panel.set_style(original)
    panel.setCurrentIndex(1)
    panel.select_layout_index(1)
    panel.resize(1000, 900)
    panel.show()
    qtbot.waitExposed(panel)
    changed, asked = [], []
    panel.styleChanged.connect(changed.append)
    panel.undoRequested.connect(lambda: asked.append("undo"))
    panel.redoRequested.connect(lambda: asked.append("redo"))
    stage, canvas, board = panel._layout_stage, panel._layout_stage.canvas, panel._layout_board
    canvas.set_selection({1})
    on_page = canvas.size()

    stage.expand.click()
    editor = panel._layout_editor
    editor.resize(1320, 830)  # Its size on a normal screen; the offscreen one is only 800 × 800.
    qtbot.wait(20)
    assert board.window() is editor and board.isVisible()
    assert canvas.selection == {1} and panel._layout_inspector.page is panel._layout_row_group
    assert canvas.width() > on_page.width() and canvas.height() > on_page.height()
    assert editor.return_button.window() is panel and editor.return_button.isVisible()
    panel._open_layout_editor()
    assert panel._layout_editor is editor

    # A drag is one edit of the project.
    start = canvas.screen_boxes()[0].center().toPoint()
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
    for y in (10, 20, 30):
        QTest.mouseMove(canvas, start - QPoint(0, y))
    top = canvas.geometry_rows()[0][0].top()
    assert f"上 {round(top)} " in panel._row_distance.text()  # It keeps up with the drag.
    assert not changed
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=start - QPoint(0, 30))
    assert len(changed) == 1
    layout = panel.subtitle_style.layouts[0]
    assert layout.line_gap_px == canvas.draft.line_gap_px == panel._line_gap_spin.value() > 35
    assert layout.line_y_margin_px == original.layouts[0].line_y_margin_px

    # The project's own history is behind the buttons and shortcuts.
    editor.undo_button.click()
    editor.redo_button.click()
    assert asked == ["undo", "redo"]
    panel.set_style(original)
    assert canvas.draft == original.layouts[0]

    panel._on_layout_mode_changed(True)
    canvas.set_selection({0})
    QTest.keyClick(canvas, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert panel.subtitle_style.layouts[0].line_offsets_y == [10, 0]
    qtbot.waitUntil(lambda: "horizontal_margin_px" in canvas._labels)
    pos = canvas._labels["horizontal_margin_px"][0].center().toPoint()
    QTest.mouseDClick(canvas, Qt.MouseButton.LeftButton, pos=pos)
    assert canvas.editor.isVisible()
    canvas.editor.setValue(123)
    assigned = []
    panel.layoutAssignAllRequested.connect(assigned.append)
    panel.layoutAutoAssignRequested.connect(lambda: assigned.append("auto"))
    QTest.keyClick(canvas.editor, Qt.Key.Key_Return)
    assert panel.subtitle_style.layouts[0].horizontal_margin_px == 123
    assert panel.subtitle_style.horizontal_margin_px == original.horizontal_margin_px
    assert not assigned and panel._layout_editor is editor  # Enter pressed no button.

    # Closing changes nothing. The page gets its canvas back as it was.
    kept, count = panel.subtitle_style, len(changed)
    canvas.guides = canvas.snap = False
    canvas.rulers = True
    stage.view.setCurrentIndex(1)
    editor.return_button.click()
    assert panel._layout_editor is None
    assert board.window() is panel and board.isVisible() and board.parentWidget() is panel._layout_section
    assert (canvas.guides, canvas.snap, canvas.rulers) == (True, True, False)
    assert stage.view.isHidden() and not stage.expand.isHidden()
    qtbot.waitUntil(lambda: canvas.size() == on_page)
    assert panel.subtitle_style is kept and len(changed) == count
    stage.expand.click()
    assert board.window() is panel._layout_editor is not editor
    panel._layout_editor.reject()


def test_row_distance_never_squeezes_the_settings_above_it(qtbot, monkeypatch):
    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel.setCurrentIndex(1)
    panel.resize(1000, 900)
    panel.show()
    qtbot.waitExposed(panel)
    canvas = panel._layout_stage.canvas
    boxes, shifts = canvas.geometry_rows()[0], [0.0, 0.0]
    monkeypatch.setattr(canvas, "geometry_rows", lambda: (boxes, shifts))
    canvas.set_selection({0})
    qtbot.wait(20)
    fields = panel._row_align_seg.parentWidget()
    height, below = fields.height(), panel._row_delete_button.y()
    shifts[0] = 435.0
    panel._sync_row_distance()
    assert panel._row_distance.text().endswith("智能水平调整 +435 px")
    assert fields.height() == height and panel._row_delete_button.y() > below


def test_larger_window_closes_with_the_project(qtbot):
    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel._open_layout_editor()
    panel._line_gap_spin.setValue(30)
    panel.set_project_generation(10)
    assert panel._layout_editor is None
    assert panel._layout_board.window() is panel
    assert panel.subtitle_style.line_gap_px == 30


def test_escape_or_closing_the_window_puts_a_drag_back(qtbot):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest

    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel.setCurrentIndex(1)
    panel.show()
    changed = []
    panel.styleChanged.connect(changed.append)
    canvas = panel._layout_stage.canvas
    before = canvas.draft

    def drag():
        start = canvas.screen_boxes()[0].center().toPoint()
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas, start - QPoint(0, 25))
        assert canvas.draft != before

    panel._layout_stage.expand.click()
    editor = panel._layout_editor
    qtbot.waitExposed(editor)
    drag()
    QTest.keyClick(canvas, Qt.Key.Key_Escape)
    assert canvas.draft == before and panel._layout_editor is editor
    canvas.grab()
    pos = canvas._labels["line_gap_px"][0].center().toPoint()
    QTest.mouseDClick(canvas, Qt.MouseButton.LeftButton, pos=pos)
    canvas.editor.setValue(300)
    QTest.keyClick(canvas.editor, Qt.Key.Key_Escape)
    assert canvas.editor.isHidden() and panel._layout_editor is editor
    QTest.keyClick(canvas, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    assert canvas.selection == {0, 1}
    drag()
    editor.reject()
    assert canvas.draft == before and canvas._drag is None
    assert not changed


def test_layout_page_only_shows_lyrics_that_use_the_layout(qtbot):
    from krok_helper.subtitle_render.frontend.properties.layout_preview import LayoutSource

    source = LayoutSource(track=_page_track("AB", "CD", "EFGH", "GH", "IJ", "KL"), time_ms=9500)
    lines, size = source.track.lines, (1280, 720)
    lines[2].layout_index = lines[3].layout_index = 1
    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel.set_output_size(*size)
    panel.set_style(Style(smart_horizontal="none", layouts=[
        LyricsLayout(name="used", line_offsets_y=[5, 0], smart_horizontal="none"),
        LyricsLayout(name="unused", smart_horizontal="none")]))
    panel.set_layout_source_provider(lambda _index: source)
    panel.set_layout_usage_provider(lambda: {
        layout.name: (1, 0) for i, layout in enumerate([panel.subtitle_style.default_layout, *panel.subtitle_style.layouts])
        if any(line.layout_index == i for line in lines)})
    changed = []
    panel.styleChanged.connect(changed.append)
    panel.setCurrentIndex(1)
    panel.show()
    stage, canvas = panel._layout_stage, panel._layout_stage.canvas
    stage.expand.click()  # Only the window offers a choice of views.
    unbound = "没有歌词使用这个布局"

    def shows(*pages):
        qtbot.waitUntil(lambda: not stage.reload_timer.isActive() and stage.pages == list(pages))
        assert stage.lyrics is stage.view.isEnabled() is bool(pages)
        assert stage.view.currentData() == ("lyrics" if pages else "blocks")
        assert stage.page_label.isHidden() is stage.longest.isHidden() is not pages
        assert stage.status.text().startswith(unbound) is not pages
        assert panel._layout_editor.usage_label.isHidden() is not pages

    # The page at the playhead and the longest line are looked up among these pages only.
    shows((0, 1), (4, 5))
    assert stage.page_label.text() == "2 / 2"
    stage.longest.click()
    assert stage.page == 0

    # The last picture goes at once. It never appears under the other layout.
    canvas.show_page(_page_picture(stage.draft, size), stage.draft)
    panel.select_layout_index(2)
    assert canvas.frame is None and canvas.waiting and not stage.lyrics
    shows()
    assert not canvas.waiting and canvas.background is None
    panel.select_layout_index(1)
    shows((2, 3))
    panel.select_layout_index(2)
    shows()

    # Assigning it to a page brings the lyrics, and taking it away the blocks.
    lines[4].layout_index = lines[5].layout_index = 2
    panel.refresh_layout_source()
    shows((4, 5))
    canvas.show_page(_page_picture(stage.draft, size), stage.draft)
    lines[4].layout_index = lines[5].layout_index = 0
    panel.refresh_layout_source()
    shows()
    assert canvas.frame is None

    # The blocks were not the user's choice. One that is stays for the other layouts.
    panel.select_layout_index(0)
    shows((0, 1), (4, 5))
    stage.view.setCurrentIndex(stage.view.findData("blocks"))
    panel.select_layout_index(2)
    panel.select_layout_index(1)
    qtbot.waitUntil(lambda: stage.pages == [(2, 3)])
    assert stage.view.isEnabled() and stage.view.currentData() == "blocks" and not stage.lyrics
    panel._layout_editor.reject()
    assert stage.lyrics
    assert not changed


@pytest.mark.parametrize("mode", ("equal_margins", "center_position"))
@pytest.mark.parametrize("align", (["left"], ["right"], ["center"], ["left", "right"], ["left", "center", "right"]))
def test_layout_blocks_are_where_alignment_and_margins_put_them(mode, align):
    """SmartHorizon needs the width of real lyrics, and titles never use it."""
    from krok_helper.subtitle_render.frontend.properties.layout_edit import row_boxes
    from krok_helper.subtitle_render.native.skia_thumbnails import ThumbnailRow

    layout = LyricsLayout(line_alignments=align, smart_horizontal=mode, horizontal_margin_px=50)
    size = (1920, 1080)
    boxes, shifts = row_boxes(layout, size, 100, False)
    assert boxes == row_boxes(replace(layout, smart_horizontal="none"), size, 100, False)[0]
    assert not any(shifts)
    for side, box in zip(align, boxes, strict=True):
        assert {"left": box.left() == 50, "right": box.right() == 1870, "center": box.center().x() == 960}[side]

    # Lyrics on the page are predicted with it. A single row goes to the center.
    row = ThumbnailRow(0, (700, 900, 520, 100), 0, 0, 0)
    (first, *_), (shift, *_) = row_boxes(layout, size, 100, False, (row,))
    assert first.center().x() == 960 and (shift != 0) is (align[0] != "center")


def test_layout_page_says_that_a_title_uses_the_layout(qtbot):
    from krok_helper.subtitle_render.domain.models import TitleOverlay
    from krok_helper.subtitle_render.frontend.properties.layout_preview import LayoutSource

    def style(enabled, index):
        return Style(layouts=[LyricsLayout(name="a", line_alignments=["left"]), LyricsLayout(name="b")],
                     title_overlays=[TitleOverlay(enabled=enabled, layout_index=index)])

    source = LayoutSource(track=_page_track("AB", "CD"), time_ms=0)
    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel.set_style(style(True, 1))
    panel.set_layout_source_provider(lambda _index: source)
    panel.setCurrentIndex(1)
    panel.select_layout_index(1)
    panel.show()
    status, title, none = panel._layout_stage.status, "标题正在使用这个布局", "没有歌词使用这个布局"
    qtbot.waitUntil(lambda: status.text().startswith(title))
    canvas = panel._layout_stage.canvas
    assert canvas.geometry_rows()[0][0].left() == panel._horizontal_margin_spin.value()
    panel.select_layout_index(2)
    qtbot.waitUntil(lambda: status.text().startswith(none))
    panel.set_style(style(True, 2))
    qtbot.waitUntil(lambda: status.text().startswith(title))
    panel.set_style(style(False, 2))  # A title that is switched off is not drawn.
    qtbot.waitUntil(lambda: status.text().startswith(none))
    panel.setCurrentIndex(4)
    panel._title_board.track.toggled.emit(0)
    assert panel.subtitle_style.title_overlays[0].enabled
    panel.setCurrentIndex(1)
    qtbot.waitUntil(lambda: status.text().startswith(title))

    # The lyrics come first where both use it.
    panel.set_style(style(True, 0))
    panel.select_layout_index(0)
    qtbot.waitUntil(lambda: panel._layout_stage.lyrics)
    assert not status.text().startswith((title, none))


def test_dragging_a_row_keeps_its_picture(qtbot):
    """Only another layout drops the lyrics. An edit moves them."""
    from krok_helper.subtitle_render.frontend.properties.layout_preview import LayoutSource

    source = LayoutSource(track=_page_track("AB", "CD"), time_ms=0)
    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel.set_output_size(1280, 720)
    panel.set_style(Style(smart_horizontal="none"))
    panel.set_layout_source_provider(lambda _index: source)
    panel.setCurrentIndex(1)
    panel.show()
    stage = panel._layout_stage
    qtbot.waitUntil(lambda: bool(stage.pages))
    picture = _page_picture(stage.draft, (1280, 720))
    stage.canvas.show_page(picture, stage.draft)
    panel._line_gap_spin.setValue(95)
    assert stage.canvas.frame is picture and not stage.canvas.waiting


def test_preview_pages_leave_out_lines_of_another_layout():
    """Without a page plan the lines of one page may use different layouts."""
    from krok_helper.subtitle_render.frontend.properties.layout_preview import LayoutSource, preview_pages

    track = _page_track("AB", "CD", "EF", "GH")
    track.lines[1].layout_index = 1
    track.lines[2].layout_index = 7  # That layout does not exist, so the default one is drawn.
    style = Style(layouts=[LyricsLayout(name="a", line_alignments=["left", "right"]), LyricsLayout(name="b")])
    assert preview_pages(LayoutSource(track=track), style, 2)[0] == [(0,), (2, 3)]
    assert preview_pages(LayoutSource(track=track, layout_index=1), style, 2)[0] == [(1,)]
    assert preview_pages(LayoutSource(track=track, layout_index=2), style, 2) == ([], 0)


def test_preview_pages_keep_all_lines_when_capacity_shrinks():
    from krok_helper.subtitle_render.domain.timing import TrackPagePlan, TrackPage, TrackSection
    from krok_helper.subtitle_render.frontend.properties.layout_preview import LayoutSource, preview_pages

    track = TimingTrack(lines=[
        TimingLine(chars=[TimingChar("A", i * 1000)], end_ms=i * 1000 + 900) for i in range(4)
    ], page_plan=TrackPagePlan([TrackSection([TrackPage(2), TrackPage(2)])]))
    source = LayoutSource(track=track, time_ms=1300)
    assert preview_pages(source, Style(), 2) == ([(0, 1), (2, 3)], 0)
    assert preview_pages(source, Style(), 1) == ([(0,), (1,), (2,), (3,)], 1)
    assert track.page_plan.sections[0].pages[0].line_count == 2


def _video_stage(qtbot, tmp_path, *, size=(1280, 720), shift=0):
    """One row splits this into pages at 0/1/2/9 s over a 3 s clip that is red, then green, then blue."""
    import subprocess

    from krok_helper.errors import MissingMediaToolError
    from krok_helper.ffmpeg import find_tool
    from krok_helper.subtitle_render.domain.timing import TrackPage, TrackPagePlan, TrackSection
    from krok_helper.subtitle_render.frontend.properties.layout_preview import LayoutSource
    from krok_helper.subtitle_render.frontend.properties.layout_stage import LayoutStage

    try:
        ffmpeg = find_tool("ffmpeg", None)
    except MissingMediaToolError:
        pytest.skip("needs ffmpeg")
    video = tmp_path / "背景.mp4"
    inputs = [arg for color in ("red", "lime", "blue")
              for arg in ("-f", "lavfi", "-i", f"color={color}:s=320x240:r=30:d=1")]
    subprocess.run([ffmpeg, "-nostdin", "-v", "error", *inputs, "-filter_complex", "concat=n=3",
                    "-pix_fmt", "yuv420p", str(video)], check=True, timeout=30)
    starts = (100, 1100, 2100, 9000)
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("A" * (i + 1), start - shift)], end_ms=start - shift + 500)
               for i, start in enumerate(starts)],
        page_plan=TrackPagePlan([TrackSection([TrackPage(4)])]),
    )
    source = LayoutSource(track=track, time_ms=1200 - shift, video=video, video_shift_ms=shift)
    stage = LayoutStage(LyricsLayout(line_alignments=["left"]), Style(), size)
    qtbot.addWidget(stage)
    stage.set_provider(lambda: source)
    stage.set_enlarged(True)
    stage.show()
    qtbot.waitUntil(lambda: bool(stage.pages))
    return stage


def _background_color(stage):
    image = stage.canvas.background
    if image is None:
        return None
    color = image.pixelColor(image.width() // 2, image.height() // 2)
    channels = color.red(), color.green(), color.blue()
    return ("red", "green", "blue")[channels.index(max(channels))]


@pytest.mark.parametrize("shift", [0, 700])
def test_layout_video_follows_the_page_and_only_backs_lyrics(qtbot, tmp_path, shift):
    from krok_helper.subtitle_render.frontend.properties.layout_edit import resize_rows

    stage = _video_stage(qtbot, tmp_path, shift=shift)

    def wait_color(expected):
        qtbot.waitUntil(lambda: _background_color(stage) == expected, timeout=10000)

    # Lyrics over the video are what it starts with.
    assert stage.view.currentData() == "lyrics"
    assert stage.video_box.isEnabled() and stage.video_box.isChecked()
    assert stage.page == 1
    wait_color("green")
    stage.next.click()
    wait_color("blue")
    stage.prev.click()
    assert _background_color(stage) == "green"  # Decoded frames are reused.
    stage.longest.click()  # Its lyric starts after the video has ended.
    wait_color(None)
    assert stage.video_box.isChecked()

    # Only the page where fast paging stops matters.
    stage.video.frames.clear()
    for _ in range(3):
        stage.prev.click()
    wait_color("red")

    stage.view.setCurrentIndex(1)
    assert stage.canvas.background is None
    assert not stage.video_box.isEnabled()
    stage.view.setCurrentIndex(0)
    assert stage.video_box.isEnabled() and stage.video_box.isChecked()
    assert _background_color(stage) == "red"

    # A second row merges lines 1 and 2 into one page, which starts with line 1.
    stage.next.click()
    wait_color("green")
    stage.set_layout(resize_rows(stage.draft))
    assert stage.pages == [(0, 1), (2, 3)] and stage.page == 0
    wait_color("red")


def test_layout_video_failure_unchecks_and_reports(qtbot, tmp_path):
    stage = _video_stage(qtbot, tmp_path)
    qtbot.waitUntil(lambda: _background_color(stage) == "green", timeout=10000)
    stage.source.video.unlink()
    stage.next.click()
    qtbot.waitUntil(lambda: not stage.video_box.isChecked(), timeout=10000)
    assert stage.canvas.background is None
    assert stage.status.text() == "无法读取当前视频帧。"


def test_layout_canvas_fits_video_with_black_bars(qtbot):
    from PyQt6.QtGui import QColor, QImage

    from krok_helper.subtitle_render.frontend.properties.layout_canvas import LayoutCanvas

    canvas = LayoutCanvas((1600, 800), Style())
    qtbot.addWidget(canvas)
    canvas.resize(1000, 600)
    canvas.draft = LyricsLayout(line_alignments=["left"])
    canvas.guides = False
    canvas.background = QImage(400, 400, QImage.Format.Format_RGB32)
    canvas.background.fill(QColor("red"))
    image = canvas.grab().toImage()
    ratio = image.devicePixelRatio()
    screen, _ = canvas.viewport()

    def color(x):
        # The upper part of the frame stays clear of the lyric row.
        return image.pixelColor(round((screen.left() + screen.width() * x) * ratio),
                                round((screen.top() + screen.height() * .1) * ratio)).name()

    # A square picture fills the middle half of a 2:1 output.
    assert [color(x) for x in (.05, .22, .28, .5, .72, .78, .95)] == [
        "#000000", "#000000", "#ff0000", "#ff0000", "#ff0000", "#000000", "#000000"]


def _page_picture(layout, size, reading=30):
    """Two rows drawn as solid blocks, each with a reading above it, like a rendered page."""
    from PyQt6.QtGui import QColor, QImage, QPainter

    from krok_helper.subtitle_render.frontend.properties.layout_edit import row_boxes
    from krok_helper.subtitle_render.native.skia_thumbnails import ThumbnailRow, crop_loop, split_page_rows

    boxes = [box.toRect() for box in row_boxes(layout, size, 50, False)[0]]
    page, frames = QImage(*size, QImage.Format.Format_RGBA8888), {}
    page.fill(0)
    for t, box in enumerate(reversed(boxes)):
        painter = QPainter(page)
        painter.fillRect(box, QColor("#ff0000" if box == boxes[0] else "#0000ff"))
        painter.fillRect(box.left(), box.top() - reading, 80, reading, QColor("#00ff00"))
        painter.end()
        frames[t] = page.copy()
    rows = tuple(ThumbnailRow(i, (b.x(), b.y(), b.width(), b.height()), 0, 0, i,
                              readings=((b.left(), b.top() - reading, 80, reading),)) for i, b in enumerate(boxes))
    return split_page_rows(replace(crop_loop(frames, size), rows=rows), 1.)


def _pixel(canvas, x, y):
    image = canvas.grab().toImage()
    point = canvas._to_screen(QRectF(x, y, 0, 0)).topLeft() * image.devicePixelRatio()
    return image.pixelColor(round(point.x()), round(point.y())).name()


def test_lyrics_follow_the_drag_until_the_next_picture_arrives(qtbot):
    from krok_helper.subtitle_render.frontend.properties.layout_canvas import LayoutCanvas

    size = (1280, 720)
    layout = LyricsLayout(line_offsets_y=[0, 0], smart_horizontal="none", line_gap_px=80)
    canvas = LayoutCanvas(size, Style())
    qtbot.addWidget(canvas)
    canvas.resize(900, 560)
    canvas.guides = False
    canvas.draft = layout
    picture = _page_picture(layout, size)
    canvas.show_page(picture, layout)
    first, second = canvas.geometry_rows()[0]
    inside = first.left() + 40, first.center().y()
    reading = first.left() + 40, first.top() - 15
    assert (_pixel(canvas, *inside), _pixel(canvas, *reading)) == ("#ff0000", "#00ff00")

    # Only the first row moves up by 200 px, together with its reading.
    canvas.draft = replace(layout, line_offsets_y=[-200, 0])
    assert canvas.geometry_rows()[0] == [first.translated(0, -200), second]
    assert _pixel(canvas, *inside) == "#080b11"
    assert _pixel(canvas, inside[0], inside[1] - 200) == "#ff0000"
    assert _pixel(canvas, reading[0], reading[1] - 200) == "#00ff00"
    assert _pixel(canvas, second.left() + 40, second.center().y()) == "#0000ff"

    # Another number of rows keeps the old picture without boxes to grab.
    canvas.draft = replace(layout, line_alignments=["left"] * 3, line_offsets_y=[0, 0, 0])
    canvas.set_selection({0})
    assert _pixel(canvas, *inside) == "#ff0000"


def test_page_canvas_selects_readings_and_drags_their_row(qtbot):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest

    from krok_helper.subtitle_render.frontend.properties.layout_canvas import LayoutCanvas

    size, layout = (1280, 720), LyricsLayout(line_offsets_y=[0, 0], smart_horizontal="none", line_gap_px=110)
    left = Qt.MouseButton.LeftButton
    canvas = LayoutCanvas(size, Style())
    qtbot.addWidget(canvas)
    canvas.resize(900, 560)
    canvas.draft = layout
    canvas.show_page(_page_picture(layout, size), layout)
    canvas.show()
    edits = []

    def edited(draft, commit):
        canvas.draft = draft  # The stage around the canvas does this.
        edits.append((draft, commit))

    canvas.edited.connect(edited)
    (_, first), (row, second) = canvas.reading_boxes()
    assert row == 1 and second.bottom() <= canvas.screen_boxes()[1].top() + 1
    QTest.mouseClick(canvas, left, pos=second.center().toPoint())
    assert (canvas.selection, canvas.ruby) == (set(), True)
    assert canvas.draft == layout
    # A drag that starts on a reading moves its row.
    start = second.center().toPoint()
    QTest.mousePress(canvas, left, pos=start)
    for y in (2, 20, 40):
        QTest.mouseMove(canvas, start - QPoint(0, y))
    QTest.mouseRelease(canvas, left, pos=start - QPoint(0, 40))
    assert (canvas.selection, canvas.ruby) == ({1}, False)
    assert canvas.draft.line_offsets_y[0] == 0 > canvas.draft.line_offsets_y[1]
    assert edits[-1] == (canvas.draft, True)
    # The boxes follow the row before the next picture arrives.
    assert canvas.reading_boxes()[0][1] == first and canvas.reading_boxes()[1][1].top() < second.top()
    QTest.mouseClick(canvas, left, pos=canvas.screen_boxes()[0].center().toPoint())
    assert (canvas.selection, canvas.ruby) == ({0}, False)


def test_a_reading_inside_its_row_box_is_still_selectable(qtbot):
    """With lower ruby the row box covers both readings."""
    from krok_helper.subtitle_render.frontend.properties.layout_canvas import LayoutCanvas

    size, layout = (1280, 720), LyricsLayout(smart_horizontal="none", line_gap_px=110)
    canvas = LayoutCanvas(size, Style())
    qtbot.addWidget(canvas)
    canvas.resize(900, 560)
    canvas.draft = layout
    page = _page_picture(layout, size)
    x, y, width, height = page.rows[0].rect
    inside = replace(page.rows[0], readings=((x + 20, y + height - 15, 60, 12),))
    canvas.show_page(replace(page, rows=(inside, page.rows[1])), layout)
    (_, reading), _ = canvas.reading_boxes()
    row = canvas.screen_boxes()[0]
    assert row.contains(reading)
    assert canvas._hit(reading.center()) == ("ruby", 0)
    assert canvas._hit(row.center()) == 0


def test_layout_settings_follow_the_canvas_selection(qtbot):
    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel.set_style(Style(line_offsets_x=[12, -34], layouts=[LyricsLayout(name="one", line_alignments=["left"])]))
    panel.setCurrentIndex(1)
    panel.resize(1000, 900)
    panel.show()
    qtbot.waitExposed(panel)
    inspector, canvas = panel._layout_inspector, panel._layout_stage.canvas
    qtbot.wait(20)
    changed, frame = [], (inspector.geometry(), canvas.geometry())
    panel.styleChanged.connect(changed.append)

    def checked():
        pills = {"whole": inspector.whole, "ruby": inspector.ruby, 0: inspector.rows[0], 1: inspector.rows[1]}
        return {name for name, pill in pills.items() if pill.isChecked()}

    assert (inspector.page, checked()) == (panel._layout_whole_group, {"whole"})
    canvas.set_selection({1})
    assert (inspector.page, checked()) == (panel._layout_row_group, {1})
    assert (panel._row_align_seg.value(), panel._row_x_spin.value()) == ("right", -34)
    # Rows share one spacing here, so there is no vertical offset to edit.
    assert panel._row_y_field.isHidden() and "行间距" in panel._row_hint.text()
    canvas.set_selection({0, 1})
    assert (inspector.page, checked()) == (panel._layout_row_group, {0, 1})
    assert panel._row_grid.isHidden() and panel._row_delete_button.isHidden()
    canvas.set_selection((), ruby=True)
    assert (inspector.page, checked()) == (panel._layout_ruby_group, {"ruby"})
    inspector.whole.click()
    inspector.whole.click()  # Clicking the current object keeps it selected.
    assert (inspector.page, checked(), canvas.ruby) == (panel._layout_whole_group, {"whole"}, False)
    qtbot.wait(20)
    # Selecting never moves the canvas under the pointer or edits the project.
    assert (inspector.geometry(), canvas.geometry()) == frame and not changed

    panel._layout_mode_combo.setCurrentIndex(1)
    assert panel.subtitle_style.line_offsets_y == [0, 0]
    inspector.rows[0].click()
    assert not panel._row_y_field.isHidden()
    panel._row_y_spin.setValue(-9)
    assert panel.subtitle_style.line_offsets_y == [-9, 0] == canvas.draft.line_offsets_y
    panel._layout_mode_combo.setCurrentIndex(0)
    assert panel.subtitle_style.line_offsets_y == [] and panel._row_y_field.isHidden()
    panel._row_align_seg._buttons["center"].click()
    assert panel.subtitle_style.line_alignments[0] == "center"
    assert panel.subtitle_style.line_offsets_x == [0, -34] and panel._row_x_spin.value() == 0
    assert len(changed) == 4

    for _ in range(9):
        inspector.add.click()
    assert len(panel.subtitle_style.line_alignments) == 8 and not inspector.add.isEnabled()
    panel.select_layout_index(1)  # One row left: it cannot be deleted.
    inspector.rows[0].click()
    assert panel._row_delete_button.isHidden() and inspector.rows[1].isHidden()


def test_lower_ruby_hint_points_to_the_project_card(qtbot):
    panel = PropertyPanel()
    qtbot.addWidget(panel)
    assert panel._lower_ruby_hint.isHidden()
    panel._lower_ruby_enabled_check.setChecked(True)
    assert not panel._lower_ruby_hint.isHidden()
    assert panel._layout_project_section.isAncestorOf(panel._lower_ruby_gap_spin)


def _page_track(*texts):
    return TimingTrack(lines=[
        TimingLine(chars=[TimingChar(c, 1000 + row * 2000 + i * 100) for i, c in enumerate(text)],
                   end_ms=2500 + row * 2000) for row, text in enumerate(texts)])


def test_layout_page_writes_a_drag_once_and_follows_the_project(qtbot):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest

    from krok_helper.subtitle_render.frontend.properties.layout_preview import LayoutSource

    source = LayoutSource(track=_page_track("AB", "CD", "EF", "GH"), time_ms=5500)
    reads = []
    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel.set_style(Style(line_gap_px=35, smart_horizontal="none"))
    panel.set_layout_source_provider(lambda _index: reads.append(1) or source)
    panel.resize(1000, 900)
    panel.show()
    qtbot.waitExposed(panel)
    qtbot.wait(20)
    assert not reads  # Another page is open, so nothing is read or rendered.
    panel.setCurrentIndex(1)
    stage, canvas = panel._layout_stage, panel._layout_stage.canvas
    qtbot.waitUntil(lambda: bool(stage.pages))
    assert (stage.pages, stage.page) == ([(0, 1), (2, 3)], 1)

    changed = []
    panel.styleChanged.connect(changed.append)
    start = canvas.screen_boxes()[0].center().toPoint()
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
    for y in (10, 20, 30):
        QTest.mouseMove(canvas, start - QPoint(0, y))
    assert canvas.draft.line_gap_px > 35
    assert not changed
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=start - QPoint(0, 30))
    assert len(changed) == 1
    gap = panel.subtitle_style.line_gap_px
    assert gap == canvas.draft.line_gap_px == panel._line_gap_spin.value() > 35

    # A click selects a row without touching the project.
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=canvas.screen_boxes()[1].center().toPoint())
    assert canvas.selection == {1}
    assert len(changed) == 1

    # The number fields and undo move the rows on the canvas too.
    panel._line_gap_spin.setValue(60)
    assert canvas.draft.line_gap_px == 60
    panel.set_style(Style(line_gap_px=35, smart_horizontal="none"))
    assert canvas.draft.line_gap_px == 35

    # The same lyrics keep the page. Other lyrics start from the playhead.
    source.track.lines[2].chars[0].text = "X"
    stage.prev.click()
    panel.refresh_layout_source()
    qtbot.wait(20)
    assert stage.page == 0
    source = LayoutSource(track=_page_track("AB", "CD"), time_ms=0)
    panel.refresh_layout_source()
    qtbot.waitUntil(lambda: stage.pages == [(0, 1)])

    # A hidden canvas waits until it is shown again.
    panel.setCurrentIndex(0)
    reads.clear()
    panel.refresh_layout_source()
    qtbot.wait(20)
    assert not reads
    panel.setCurrentIndex(1)
    qtbot.waitUntil(lambda: len(reads) == 1)


def test_larger_window_keeps_the_page_and_follows_the_lyrics(qtbot):
    from krok_helper.subtitle_render.frontend.properties.layout_preview import LayoutSource

    source = LayoutSource(track=_page_track("AB", "CD", "EF", "GH", "IJ", "KL"), time_ms=0)
    source.track.lines[4].layout_index = source.track.lines[5].layout_index = 1
    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel.set_style(Style(line_gap_px=35, layouts=[LyricsLayout(name="other", line_alignments=["left", "right"])]))
    panel.set_layout_source_provider(lambda _index: source)
    panel.setCurrentIndex(1)
    panel.show()
    stage = panel._layout_stage
    qtbot.waitUntil(lambda: bool(stage.pages))
    stage.next.click()
    stage.expand.click()
    qtbot.wait(20)
    assert stage.page == 1

    # Selecting lyrics turns the page here too. An edit made before stays with its layout.
    panel._line_gap_spin.setValue(80)
    panel.follow_lyric_lines([source.track.lines[4]])
    qtbot.waitUntil(lambda: stage.pages == [(4, 5)])
    assert panel.current_layout_index() == 1
    assert panel.subtitle_style.line_gap_px == 80 != panel._line_gap_spin.value()
    panel._layout_editor.reject()
    qtbot.wait(20)
    assert (panel.current_layout_index(), stage.pages) == (1, [(4, 5)])


def test_layout_page_follows_the_lines_selected_in_the_lyrics_list(qtbot):
    from krok_helper.subtitle_render.frontend.properties.layout_preview import LayoutSource

    source = LayoutSource(track=_page_track("AB", "CD", "EF", "GH", "IJ", "KL"), time_ms=0)
    lines = source.track.lines
    single = LyricsLayout(name="single", line_alignments=["center"])
    lines[4].layout_index = 1
    lines[5].layout_index = 99  # That layout does not exist, so the default one is drawn.
    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel.set_style(Style(smart_horizontal="none", layouts=[single]))
    panel.set_layout_source_provider(lambda _index: source)
    changed = []
    panel.styleChanged.connect(changed.append)

    # Selected before the layout page was ever opened.
    panel.follow_lyric_lines([lines[4]])
    panel.show()
    panel.setCurrentIndex(1)
    stage = panel._layout_stage
    qtbot.waitUntil(lambda: bool(stage.pages))
    assert panel.current_layout_index() == 1
    assert stage.pages == [(4,)]

    # The layout changes first. Its pages leave out the lines of the other one.
    panel.follow_lyric_lines([lines[3]])
    qtbot.waitUntil(lambda: stage.pages == [(0, 1), (2, 3), (5,)] and stage.page == 1)
    assert panel.current_layout_index() == 0
    panel.follow_lyric_lines([lines[5]])
    qtbot.waitUntil(lambda: stage.page == 2)
    assert panel.current_layout_index() == 0

    # Paging by hand is not pulled back by a later refresh.
    stage.go_to(1)
    panel.refresh_layout_source()
    qtbot.wait(20)
    assert stage.page == 1

    # Several lines: the page that already shows one of them stays.
    panel.follow_lyric_lines(lines[:4])
    qtbot.wait(20)
    assert stage.page == 1

    # A hidden canvas turns the page when it is shown again.
    panel.setCurrentIndex(0)
    panel.follow_lyric_lines([lines[0]])
    qtbot.wait(20)
    assert stage.page == 1
    panel.setCurrentIndex(1)
    qtbot.waitUntil(lambda: stage.page == 0)

    # A line of other lyrics is on no page.
    panel.follow_lyric_lines([_page_track("XY").lines[0]])
    qtbot.wait(20)
    assert stage.page == 0
    assert not changed  # Following a selection never edits the project.
