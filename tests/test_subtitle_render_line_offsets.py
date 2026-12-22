from dataclasses import replace

import pytest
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


def test_offset_editor_catalog_add_remove_and_restore(qapp):
    panel = PropertyPanel()
    original = Style(line_offsets_x=[12, -34])
    panel.set_style(original)
    panel._on_line_offset_changed(1, -55)
    assert panel.subtitle_style.line_offsets_x == [12, -55]
    panel._on_add_line_alignment()  # bottom: new slot at the beginning
    assert panel.subtitle_style.line_offsets_x == [0, 12, -55]
    panel._on_remove_line_alignment(1)
    assert panel.subtitle_style.line_offsets_x == [0, -55]
    panel.set_style(original)
    assert panel._current_layout_offsets() == [12, -34]
    panel.set_style(Style(layouts=[LyricsLayout(name="custom", line_offsets_x=[4, 5])]))
    panel._layout_combo.setCurrentIndex(1)
    panel._on_line_offset_changed(0, -23)
    assert panel.subtitle_style.layouts[0].line_offsets_x == [-23, 5]
    assert panel.subtitle_style.line_offsets_x == []
    assert panel._layout_schematic._bar_specs()[0][1] == -23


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
    panel._on_add_line_alignment()
    assert panel.subtitle_style.layouts[0].line_offsets_y == [0, -40, 21]
    panel._on_remove_line_alignment(1)
    assert panel.subtitle_style.layouts[0].line_offsets_y == [0, 21]
    assert panel._layout_schematic._bar_specs()[1] == ("right", 4, 21)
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


def test_layout_canvas_transaction_drag_edit_and_undo(qtbot):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest

    panel = PropertyPanel()
    qtbot.addWidget(panel)
    original = Style(layouts=[LyricsLayout(name="test", layout_id="custom", line_gap_px=35, smart_horizontal="none")])
    panel.set_style(original)
    panel.select_layout_index(1)
    changed = []
    panel.styleChanged.connect(changed.append)
    QTest.mouseClick(panel._layout_schematic, Qt.MouseButton.LeftButton)
    editor = panel._layout_editor
    qtbot.waitExposed(editor)
    canvas = editor.canvas
    start = canvas.screen_boxes()[0].center().toPoint()
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
    for y in (10, 20, 30):
        QTest.mouseMove(canvas, start - QPoint(0, y))
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=start - QPoint(0, 30))
    assert editor.history_index == 1
    assert editor.draft.line_gap_px > 35
    assert editor.draft.line_y_margin_px == original.layouts[0].line_y_margin_px
    editor.undo_button.click()
    assert editor.draft == original.layouts[0]
    editor.redo_button.click()
    assert editor.draft.line_gap_px > 35
    editor.mode.setCurrentIndex(1)
    QTest.keyClick(canvas, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert editor.draft.line_offsets_y == [10, 0]
    assert not changed
    editor.reject()
    assert panel.subtitle_style.layouts[0] == original.layouts[0]
    assert not changed

    panel._open_layout_editor()
    editor = panel._layout_editor
    qtbot.waitExposed(editor)
    canvas = editor.canvas
    qtbot.waitUntil(lambda: "horizontal_margin_px" in canvas._labels)
    pos = canvas._labels["horizontal_margin_px"][0].center().toPoint()
    QTest.mouseDClick(canvas, Qt.MouseButton.LeftButton, pos=pos)
    assert canvas.editor.isVisible()
    canvas.editor.setValue(123)
    QTest.keyClick(canvas.editor, Qt.Key.Key_Return)
    assert editor.draft.horizontal_margin_px == 123
    editor.mode.setCurrentIndex(1)
    editor.y.setValue(-21)
    editor.accept()
    assert len(changed) == 1
    assert panel.subtitle_style.horizontal_margin_px == original.horizontal_margin_px
    assert panel.subtitle_style.layouts[0].horizontal_margin_px == 123
    assert panel.subtitle_style.layouts[0].line_offsets_y == [-21, 0]
    assert panel._horizontal_margin_spin.value() == 123


def test_layout_editor_rejects_on_project_change(qtbot):
    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel._open_layout_editor()
    panel._layout_editor.fields["line_gap_px"].setValue(30)
    panel.set_project_generation(10)
    assert panel._layout_editor is None
    assert panel.subtitle_style.line_gap_px != 30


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
