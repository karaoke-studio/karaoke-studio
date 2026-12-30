"""Editor windows and diagnostics measured with the Skia canonical geometry."""
from dataclasses import replace

import pytest

from test_subtitle_skia_collision import collisions  # noqa: F401 - fixture
from test_subtitle_skia_grid import grid  # noqa: F401 - fixture
from test_subtitle_skia_protocol import application, binary  # noqa: F401 - fixtures
from test_subtitle_skia_resolved import ir_for, project  # noqa: F401 - fixture
from krok_helper.subtitle_render.domain.models import (
    TimingChar,
    TimingLine,
)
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


def test_margin_warnings_follow_band_width_edits(editor, project):
    track, style = project
    style = replace(style, line_band_enabled=True, line_band_image='preset:blossom',
                    line_band_pad_left_px=260, line_band_pad_right_px=260, horizontal_margin_px=20)
    _prepared(editor, track, style)
    layout = SkiaEditorLayout(editor)
    assert not layout.margin_warnings(track, style, W, H)
    reserved = replace(style, include_band_in_line_width=True)
    warning, = layout.margin_warnings(track, reserved, W, H)
    assert warning.level == 'overflow' and warning.left < 0 and warning.right > W
    assert not layout.margin_warnings(track, replace(reserved, line_band_scale_pct=60), W, H)
    assert not layout.margin_warnings(track, replace(reserved, line_band_enabled=False), W, H)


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


@pytest.mark.parametrize("scope", ["section", "change", "section_change"])
def test_decoration_context_preserves_editor_windows_and_diagnostics(editor, collisions, scope):
    from krok_helper.subtitle_render.engine.layout.display.timeline_display import timeline_display_for_style

    track, style = collisions
    style = replace(style, image_path="icon.png", image_scope=scope, overlap_fallback_mode="displace")
    # Force one margin warning alongside the fixture's cross-page timing conflicts.
    wide = replace(track.lines[0], chars=[TimingChar("A", 1000 + i * 10) for i in range(40)])
    track = replace(track, lines=[wide, *track.lines[1:]])
    _prepared(editor, track, style)
    layout = SkiaEditorLayout(editor)

    display = layout.timeline_display(track, style, logical_w=W, logical_h=H, project=timeline_display_for_style)
    assert set(display.windows) == set(display.rows) == set(range(len(track.lines)))
    assert [w.line_index for w in layout.margin_warnings(track, style, W, H)] == [0]
    assert layout.timing_diagnostics(W, H, track, style)
    assert all(line.decoration_context is None for line in track.lines)


def test_isolated_editor_returns_same_windows_and_issues(editor, binary, collisions):
    from krok_helper.subtitle_render.engine.layout.display.timeline_display import timeline_display_for_style
    from krok_helper.subtitle_render.native.skia_preparation_worker import PreparationWorker, capture_fonts

    track, style = collisions
    style = replace(style, overlap_fallback_mode='displace')
    _prepared(editor, track, style)
    layout = SkiaEditorLayout(editor)
    fonts = capture_fonts()
    worker = PreparationWorker(binary)
    try:
        expected = layout.timeline_display(track, style, logical_w=W, logical_h=H, project=timeline_display_for_style)
        assert worker.compute(fonts, 'timeline', track, style, W, H) == expected
        assert worker.compute(fonts, 'margins', track, style, W, H) == layout.margin_warnings(track, style, W, H)
        diagnostics = layout.timing_diagnostics(W, H, track, style)
        assert diagnostics and worker.compute(fonts, 'timing', track, style, W, H) == diagnostics
    finally:
        worker.close()


def test_fonts_prepare_once_per_content(editor, grid):
    track, style = grid
    assert not editor.fonts_ready([track], style)
    _prepared(editor, track, style)
    assert list(editor.font_preparation_steps([track], style)) == []
    edited = replace(track, lines=[*track.lines, TimingLine(chars=[TimingChar('新', 9000)], end_ms=9500)])
    assert not editor.fonts_ready([edited], style)
