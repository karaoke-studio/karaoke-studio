"""Editor windows and diagnostics measured with the Skia canonical geometry."""
from dataclasses import replace

import pytest

from test_subtitle_skia_collision import collisions  # noqa: F401 - fixture
from test_subtitle_skia_grid import grid  # noqa: F401 - fixture
from test_subtitle_skia_protocol import application, binary  # noqa: F401 - fixtures
from test_subtitle_skia_resolved import ir_for, project  # noqa: F401 - fixture
from krok_helper.subtitle_render.domain.models import RubyAnnotation, TimingChar, TimingLine
from krok_helper.subtitle_render.engine.render.adapters.timeline_projection import (
    timeline_display_for_style as project_timeline_display,
)
from krok_helper.subtitle_render.engine.layout.display.skia_diagnostics import utopia_timing_key
from krok_helper.subtitle_render.native.skia_layout_diagnostics import (
    SkiaEditorLayout, SkiaEditorMetrics,
)

W, H = 640, 360


@pytest.fixture
def editor(binary):
    metrics = SkiaEditorMetrics(binary)
    try:
        yield metrics
    finally:
        metrics.shutdown()


def _prepared(metrics, track, style):
    for _step in metrics.font_preparation_steps([track], style):
        pass
    assert metrics.fonts_ready([track], style)


@pytest.mark.parametrize('semantics', ['legacy', 'n3_1074'])
def test_timeline_windows_match_the_skia_scene(editor, collisions, semantics):
    track, style = collisions
    style = replace(style, layout_semantics=semantics, overlap_fallback_mode='displace')
    _prepared(editor, track, style)
    display = SkiaEditorLayout(editor).timeline_display(
        track, style, logical_w=W, logical_h=H, project=project_timeline_display)

    scene = ir_for(editor._executable, (track, style))['track']['lines']
    assert display.windows == {
        index: (line['display_start_ms'], line['display_end_ms']) for index, line in enumerate(scene)}
    assert {index: row.row for index, row in display.rows.items()} == {
        index: line['lane'] for index, line in enumerate(scene)}


@pytest.mark.parametrize('anim', ['utopia', 'none'])
def test_timeline_utopia_windows_are_the_skia_wipe_clocks(editor, project, anim):
    track, style = project
    line = TimingLine(chars=[TimingChar('字', 200), TimingChar('A', 600), TimingChar('f', 1000)], end_ms=1400)
    ruby = RubyAnnotation(kanji='字A', reading='aAa', reading_part_ms=[100, 600], pos_start_ms=200,
                          pos_end_ms=1000, reading_parts=['a', 'A', 'a'], target_line_index=0,
                          target_char_start=0, target_char_end=2)
    track = replace(track, lines=[line], rubies=[ruby])
    style = replace(style, karaoke_anim=anim)
    _prepared(editor, track, style)

    display = SkiaEditorLayout(editor).timeline_display(
        track, style, logical_w=W, logical_h=H, project=project_timeline_display)

    if anim != 'utopia':
        assert display.utopia_windows == {}
        return
    cells = ir_for(editor._executable, (track, style))['skia_layout']['lines'][0]['cells']
    clocks = tuple((c['wipe_points'][0]['time_ms'], c['wipe_points'][-1]['time_ms']) if 'wipe_points' in c else None
                   for c in cells)
    assert clocks == ((200, 550), (550, 1000), None)
    assert display.utopia_windows == {0: (utopia_timing_key(line), clocks)}


def test_margin_box_is_the_edge_skia_aligns(editor, grid):
    track, style = grid
    style = replace(style, line_offsets_x=[0, 0, 0], horizontal_margin_px=30)
    long_text = 'A' * 40
    lines = list(track.lines)
    lines[2] = TimingLine(chars=[TimingChar(c, 3000 + i * 10) for i, c in enumerate(long_text)], end_ms=3800)
    track = replace(track, lines=lines)
    _prepared(editor, track, style)
    layout = SkiaEditorLayout(editor)

    warnings = layout.margin_warnings(track, style, W, H)

    # Ordinary lines sit exactly on the margin Skia aligns them to.
    assert [w.line_index for w in warnings] == [2]
    assert warnings[0].level == 'overflow'
    assert warnings[0].right - warnings[0].left > W


def test_timing_diagnostics_report_skia_collision_squeezes(editor, collisions):
    track, style = collisions
    style = replace(style, overlap_fallback_mode='displace')
    _prepared(editor, track, style)
    layout = SkiaEditorLayout(editor)

    diagnostics = layout.timing_diagnostics(W, H, track, style)

    assert diagnostics
    assert all(0 <= index < len(track.lines) for item in diagnostics for index in item.line_indices)
    # A second pass reuses the prepared layout and returns the same report.
    assert layout.timing_diagnostics(W, H, track, style) == diagnostics


def test_fonts_prepare_once_per_content(editor, grid):
    track, style = grid
    assert not editor.fonts_ready([track], style)
    _prepared(editor, track, style)
    assert list(editor.font_preparation_steps([track], style)) == []
    edited = replace(track, lines=[*track.lines, TimingLine(chars=[TimingChar('新', 9000)], end_ms=9500)])
    assert not editor.fonts_ready([edited], style)
