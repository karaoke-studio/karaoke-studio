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


