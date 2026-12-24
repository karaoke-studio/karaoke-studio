"""Titles use the entry and exit animations of the lyrics, drawn by the real renderer."""
from dataclasses import replace
from typing import get_args

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.models import (
    EntryAnimation, ExitAnimation, SubtitleStyleScheme, TitleTimeWindow, style_from_dict, style_to_dict,
)
from krok_helper.subtitle_render.domain.paint import KaraokeColorState, KaraokeColors, PaintFill
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from krok_helper.subtitle_render.native.skia_font_preparation import iter_prepare_skia_fallbacks
from test_subtitle_skia_protocol import application, binary, collect, sample, selection, solid_title  # noqa: F401
from test_subtitle_skia_resolved import ir_for
from test_subtitle_skia_ruby_groups import configure

ENTRIES = [effect for effect in get_args(EntryAnimation) if effect != "none"]
EXITS = [effect for effect in get_args(ExitAnimation) if effect != "none"]
WINDOW = TitleTimeWindow(1500, 5000, 600, 600)
FULL = {"entry": 4300, "exit": 2300}  # Particles fall for a while after an entry and before an exit.


def _title(style, **changes):
    title = replace(solid_title(style), text_template="Skia\nTitle", custom_windows=[WINDOW])
    return replace(title, **changes)


def _scene(binary, *titles, track=None, **style_changes):
    first, style = sample()
    track = track or first
    return ir_for(binary, (track, replace(style, title_overlays=list(titles), **style_changes)))


def _timed(ir):
    return ["windows" not in title for title in ir["skia_titles"]]


def test_every_animation_survives_a_saved_project():
    _, style = sample()
    titles = [_title(style, entry_effect=entry, exit_effect=exit_) for entry, exit_ in zip(ENTRIES, EXITS)]
    titles += [_title(style, entry_effect="burn_erosion", entry_direction="up", exit_direction="left")]
    saved = style_from_dict(style_to_dict(replace(style, title_overlays=titles))).title_overlays
    assert [(t.entry_effect, t.exit_effect, t.entry_direction, t.exit_direction) for t in saved] == [
        (t.entry_effect, t.exit_effect, t.entry_direction, t.exit_direction) for t in titles]
    broken = style_to_dict(replace(style, title_overlays=titles[:1]))
    broken["title_overlays"][0].update(entry_effect="slide_out", exit_effect="none", entry_direction="sideways")
    (title,) = style_from_dict(broken).title_overlays
    assert (title.entry_effect, title.exit_effect, title.entry_direction) == ("fade", "fade", None)


@pytest.mark.parametrize("target", ["gpu", "raster"])
@pytest.mark.parametrize("part", range(4))
def test_every_animation_moves_the_title_and_leaves_it_as_it_was(binary, target, part):
    times = [100, 1650, FULL["exit"], FULL["entry"], 4600, 7500]
    _, style = sample()
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, _scene(binary, _title(style)))
        still, _ = collect(process, times)
        generation = 1
        for side, effects, full, moment in (("entry", ENTRIES, 3, 1), ("exit", EXITS, 2, 4)):
            for effect in effects[part::4]:
                if effect in ("fade", "crystal_shatter"):
                    continue
                generation += 1
                ir = _scene(binary, _title(style, **{f"{side}_effect": effect}))
                assert _timed(ir) == [True], effect
                configure(process, ir)
                frames, _ = collect(process, times, generation=generation)
                assert np.array_equal(frames[full], still[full]), effect
                assert frames[moment].any() and not np.array_equal(frames[moment], still[moment]), effect
                assert np.array_equal(frames[0], still[0]) and np.array_equal(frames[5], still[5]), effect


def test_a_title_without_a_length_or_with_a_fade_keeps_the_still_picture(binary):
    _, style = sample()
    window = replace(WINDOW, fade_in_ms=0)
    ir = _scene(binary, _title(style, entry_effect="utopia", custom_windows=[window]),
                _title(style, exit_effect="crystal_shatter"), _title(style, exit_effect="utopia"))
    assert _timed(ir) == [False, False, True]


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_an_animated_title_stays_below_the_lyrics_and_ignores_their_viewport(binary, target):
    def colors(text):
        state = KaraokeColorState(text=PaintFill(color=text))
        return KaraokeColors(before=state, after=state)

    track, style = sample()
    line = track.lines[0]
    line = replace(line, display_start_override_ms=1000, display_end_override_ms=6000, end_ms=5500,
                   chars=[replace(char, start_ms=char.start_ms + 5000) for char in line.chars])
    track = replace(track, lines=[line])
    green, red = (replace(style.appearance, font_size_px=150, karaoke_colors=colors(color))
                  for color in ("#00FF00", "#FF0000"))
    top = _title(style, scheme_name="green", text_template="MMM", anchor="center", offset_x=0, offset_y=0,
                 entry_effect="rise", exit_effect="rise")
    low = replace(top, scheme_name="red", entry_effect="fade", exit_effect="fade")
    looks = {"karaoke_colors": colors("#0000FF"), "line_y_position": "center",
             "custom_style_schemes": {"green": green, "red": red}}

    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        def masks(generation, *titles, shift=0):
            configure(process, _scene(binary, *titles, track=track, viewport_offset_x=shift, **looks))
            frame = collect(process, [FULL["exit"]], generation=generation)[0][0]
            return [(frame[..., :3] == color).all(-1) & (frame[..., 3] == 255) for color in np.eye(3, dtype=int) * 255]

        still = masks(1, replace(top, entry_effect="fade", exit_effect="fade"), low)
        moving = masks(2, top, low)
        shifted = masks(3, top, low, shift=40)
        mixed = masks(4, low, top)
    assert all(map(np.array_equal, still, moving)) and moving[1].any() and moving[2].any()
    assert np.array_equal(moving[2][:, :-40], shifted[2][:, 40:])  # The lyrics moved and are still on top.
    assert np.array_equal(moving[1][:180], shifted[1][:180])  # The title did not, seen above the lyrics.
    assert [mask.any() for mask in (*moving[:2], *mixed[:2])] == [False, True, True, False]  # The first title is on top.


def test_overlapping_windows_show_an_animated_title_once(binary):
    _, style = sample()
    windows = [TitleTimeWindow(1500, 3000, 400, 400), TitleTimeWindow(2800, 5000, 100, 600)]
    title = _title(style, entry_effect="rise", exit_effect="utopia", custom_windows=windows)
    lines = _scene(binary, title)["skia_titles"][0]["source"]["track"]["lines"]
    assert len(lines) == 2  # One per row.
    short = replace(title, exit_effect="rise", custom_windows=[TitleTimeWindow(0, 400, 600, 200)])
    line = _scene(binary, short)["skia_titles"][0]["source"]["track"]["lines"][0]
    assert (line["entry_duration_ms"], line["exit_duration_ms"]) == (300, 100)


def test_particles_and_directions_follow_the_project_until_the_title_has_its_own(binary):
    _, style = sample()
    title = _title(style, entry_effect="sparkle", exit_effect="wind_dissolve")
    scheme = SubtitleStyleScheme(karaoke_colors=KaraokeColors(after=KaraokeColorState(text=PaintFill(color="#12AB34"))))
    project = {"anim_fx_color_mode": "role", "anim_fx_role_name": "A", "custom_style_schemes": {"A": scheme},
               "wind_exit_direction": "up"}

    def source(**changes):
        found = _scene(binary, replace(title, **changes), **project)["skia_titles"][0]["source"]
        return found, found["skia_layout"]["lines"][0]["visual_exit"]["direction"]

    found, direction = source()
    assert found["track"]["lines"][0]["fx_bursts"] and "#12ab34" in str(found["fx_color_table"]).lower()
    assert direction == "up" and source(exit_direction="left")[1] == "left"


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_editing_the_lyrics_or_the_project_direction_leaves_the_animation_right(binary, target):
    track, style = sample()
    style = replace(style, entry_anim="fade", exit_anim="fade", title_overlays=[
        _title(style, entry_effect="rise", exit_effect="wind_dissolve")])
    list(iter_prepare_skia_fallbacks(track, style))
    looks = [(replace(style, entry_anim="slide_in"), True),
             (replace(style, entry_anim="rise", exit_anim="slide_out"), True),
             (replace(style, wind_exit_direction="up"), False)]
    options = {"width": 640, "height": 360, "fps": 60}
    times = [100, 700, 1650, 2300, 4700]
    with SkiaRendererProcess(binary, selection=selection(target)) as warm:
        warm.configure(track, style, **options)
        for generation, (look, incremental) in enumerate(looks, 1):
            assert bool(warm.configure(track, look, **options).get("incremental")) == incremental
            actual, _ = collect(warm, times, generation=generation)
            with SkiaRendererProcess(binary, selection=selection(target)) as fresh:
                fresh.configure(track, look, **options)
                expected, _ = collect(fresh, times)
            assert np.array_equal(actual, expected), generation
