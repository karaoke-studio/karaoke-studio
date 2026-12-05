"""Lower romaji interference is merged with upper ruby by per-cell maximum.

Lower readings do move the main text when they need more room than the authored
upper reading, but their push is never added on top of the upper push: the two
annotation layers are solved independently and merged with ``max()``.  This
pins the 2026-11 defect where every lower reading accumulated an extra push and
inflated the line width along the line.
"""

from __future__ import annotations


import pytest

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import (
    TimingChar,
    TimingLine,
)
from krok_helper.subtitle_render.engine.ruby.interference import (
    RubySpacingSpan,
    resolve_ruby_spacing,
)


def _style(**kwargs) -> Style:
    return Style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=40,
        ruby_font_size_px=20,
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        lower_ruby_enabled=True,
        lower_ruby_gap_px=0,
        ruby_gap_px=0,
        decoration_kind="none",
        stroke_width_px=0,
        stroke2_enabled=False,
        ruby_stroke_width_px=0,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="none",
        _lower_romaji_options=(False, False, False, False),
        **kwargs,
    )


def _line(text: str, *, index: int = 0) -> TimingLine:
    return TimingLine(
        chars=[
            TimingChar(char, position * 500, explicit_start=True)
            for position, char in enumerate(text)
        ],
        end_ms=len(text) * 500,
        track_line_index=index,
    )


def _spacing_style(semantics: str = "legacy") -> Style:
    return Style(
        layout_semantics=semantics,
        letter_spacing_px=0,
        ruby_interval_px=2,
    )


def _layer_gaps(spans, style, bounds):
    return resolve_ruby_spacing([20, 20, 20], style, spans, draw_bounds=bounds)[0]


@pytest.mark.parametrize("semantics", ["legacy", "n3_1074"])
def test_authored_upper_ruby_pushes_later_cells(semantics):
    style = _spacing_style(semantics)
    spans = [RubySpacingSpan(0, 0, False, 0), RubySpacingSpan(1, 1, False, 1)]
    bounds = lambda span, x, width: (x + (width - 60) / 2, x + (width + 60) / 2)  # noqa: E731
    assert resolve_ruby_spacing([20, 20], style, spans, draw_bounds=bounds) == (
        [0, 42],
        20,
        20,
    )


def test_upper_dominates_shared_boundary_but_lower_still_centers():
    style = _spacing_style()
    wide_upper = [
        RubySpacingSpan(0, 0, False, 0),
        RubySpacingSpan(1, 1, False, 1),
    ]
    narrow_lower = [
        RubySpacingSpan(0, 0, True, 2),
        RubySpacingSpan(1, 1, True, 3),
    ]
    def bounds(span, x, width):
        return (x - 20, x + 40) if not span.lower else (x - 5, x + 25)

    upper_only = _layer_gaps(wide_upper, style, bounds)
    lower_only = _layer_gaps(narrow_lower, style, bounds)
    both = _layer_gaps([*wide_upper, *narrow_lower], style, bounds)
    assert both == [max(a, b) for a, b in zip(upper_only, lower_only)]
    # The authored upper reading owns the shared inter-cell boundary, so its
    # push is not increased; the lower reading still reserves its own half-slot
    # at the line edges so the main cell stays centred under it.
    assert both[1] == upper_only[1]
    assert both[0] == lower_only[0] > 0


def test_lower_requirement_pushes_only_where_it_exceeds_upper():
    style = _spacing_style()
    narrow_upper = [
        RubySpacingSpan(0, 0, False, 0),
        RubySpacingSpan(1, 1, False, 1),
    ]
    wide_lower = [
        RubySpacingSpan(0, 0, True, 2),
        RubySpacingSpan(1, 1, True, 3),
    ]
    def bounds(span, x, width):
        return (x + 10, x + 30) if not span.lower else (x - 20, x + 40)

    upper_only = _layer_gaps(narrow_upper, style, bounds)
    lower_only = _layer_gaps(wide_lower, style, bounds)
    both = _layer_gaps([*narrow_upper, *wide_lower], style, bounds)
    assert both == [max(a, b) for a, b in zip(upper_only, lower_only)]
    # Lower's slot requirement covers the shared boundary and both edges.
    assert both[1] == lower_only[1]
    assert both[1] > upper_only[1]
    assert both[0] == lower_only[0] > 0


def test_merged_gaps_are_elementwise_max_not_sum():
    style = _spacing_style()
    spans = [
        RubySpacingSpan(0, 0, False, 0),
        RubySpacingSpan(1, 1, False, 1),
        RubySpacingSpan(0, 0, True, 2),
        RubySpacingSpan(1, 1, True, 3),
    ]

    def bounds(span, x, width):
        # Both layers need a push before cell 1; the lower reading needs more.
        if not span.lower:
            return (x - 10, x + 10) if span.first == 0 else (x - 40, x + 10)
        return (x - 10, x + 10) if span.first == 0 else (x - 80, x + 10)

    upper_only = _layer_gaps([s for s in spans if not s.lower], style, bounds)
    lower_only = _layer_gaps([s for s in spans if s.lower], style, bounds)
    both = _layer_gaps(spans, style, bounds)
    expected = [max(a, b) for a, b in zip(upper_only, lower_only)]
    assert both == expected
    assert upper_only[1] > 0 and lower_only[1] > 0
    assert both != [a + b for a, b in zip(upper_only, lower_only)]


def test_lower_ink_clearance_still_uses_half_slots():
    style = Style(letter_spacing_px=-2, ruby_interval_px=-2)
    spans = [RubySpacingSpan(i, i, True, i) for i in range(3)]
    original_ink = [(10, 90), (108, 188), (206, 286)]
    gaps, _left, _right = resolve_ruby_spacing(
        [100, 100, 100],
        style,
        spans,
        draw_bounds=lambda span, x, width: (x - 20, x + 120),
        lower_ink_bounds=lambda span, x, width: (x - 15, x + 115),
        main_ink_bounds=original_ink,
    )
    # 140px readings over 100px cells need 20px extra on each side: the first
    # cell gets its left half, interior boundaries carry both neighbouring
    # halves, and the trailing half is line overhang rather than a gap.
    assert gaps == [20, 40, 40]
