"""Tests for subtitle render line animation interpolation."""

from __future__ import annotations


from krok_helper.subtitle_render.domain.models import (
    LineAnimationOverride,
    Style,
    TimingLine,
    effective_karaoke_animation,
    style_with_line_animation,
)


def test_line_animation_override_replaces_only_animation_fields():
    style = Style(
        font_size_px=100,
        entry_anim="fade",
        entry_lead_ms=1200,
        exit_anim="slide_out",
        exit_fade_ms=900,
    )
    line = TimingLine(
        animation_override=LineAnimationOverride(
            entry_anim="slide_in",
            entry_duration_ms=400,
            exit_anim="none",
            exit_duration_ms=0,
        )
    )

    effective = style_with_line_animation(style, line)

    assert effective.entry_anim == "slide_in"
    assert effective.entry_lead_ms == 400
    assert effective.exit_anim == "none"
    assert effective.exit_fade_ms == 0
    assert effective.font_size_px == 100


def test_karaoke_animation_keeps_legacy_utopia_and_allows_explicit_override():
    assert effective_karaoke_animation(Style(entry_anim="utopia")) == "utopia"
    assert effective_karaoke_animation(Style(exit_anim="utopia")) == "utopia"
    assert (
        effective_karaoke_animation(
            Style(entry_anim="utopia", karaoke_anim="none")
        )
        == "none"
    )
    assert effective_karaoke_animation(Style(karaoke_anim="utopia")) == "utopia"


