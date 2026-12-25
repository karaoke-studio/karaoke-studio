"""验证布丁的整行变形、逐字回弹、注音和唱词时钟。"""
from dataclasses import replace

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.models import style_from_dict
from krok_helper.subtitle_render.domain.paint import KaraokeColors, KaraokeColorState, PaintFill
from krok_helper.subtitle_render.domain.timing import LineAnimationOverride
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from test_subtitle_skia_outline_ruby import upper_ir
from test_subtitle_skia_print_filters import binary
from test_subtitle_skia_protocol import collect, sample, selection
from test_subtitle_skia_ruby_groups import configure
from test_subtitle_skia_turbulence import annotated_lyric
from test_subtitle_skia_print_filters import application  # noqa: F401 - pytest fixtures


EFFECT = "pudding_bounce"
TIMES = (88, 250, 660, 4380, 88)


def source():
    """保留真实的两态填充和逐字扫色，首字与正文上方的注音同步。"""
    _, template = sample()
    track, style = annotated_lyric(template.font_family, "Wind", [(0, "wi"), (2, "nd")])
    return track, replace(style, entry_lead_ms=200, exit_fade_ms=200)


def check_poses(reference, animated, *, entering, exiting):
    """对比注音和正文的共同墨迹边界，以及入退窗口之外与同一时刻回拖的完整像素。"""
    for index, enabled in ((0, entering), (3, exiting)):
        if enabled:
            source, target = (np.nonzero(im[..., 3] > 127) for im in (reference[index], animated[index]))
            assert np.ptp(target[0]) < np.ptp(source[0]) - 1
            assert np.ptp(target[1]) > np.ptp(source[1])
        else:
            assert np.array_equal(reference[index], animated[index])
    assert not np.array_equal(reference[1], reference[2])
    assert np.array_equal(reference[1], animated[1]) and np.array_equal(reference[2], animated[2])
    assert np.array_equal(animated[0], animated[-1])


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_native_pudding_does_not_change_singing_frames(binary, target):
    """CPU/GPU 共用场景时入、退可分别关掉；唱字中帧与原图逐像素相同。"""
    track, style = source()
    with SkiaRendererProcess(binary, selection=selection(target)) as renderer:
        configure(renderer, upper_ir(binary, (track, style), 1))
        plain, _ = collect(renderer, TIMES, generation=1)
        for gen, (entry, exit_) in enumerate(((EFFECT, "none"), ("none", EFFECT), (EFFECT, EFFECT)), 2):
            animated = replace(style, entry_anim=entry, exit_anim=exit_)
            scene = upper_ir(binary, (track, animated), 1)
            cfg = scene["skia_layout"]["lines"][0]
            assert cfg.get("pudding_entry_ms", 0) == (200 if entry == EFFECT else 0)
            assert cfg.get("pudding_exit_ms", 0) == (200 if exit_ == EFFECT else 0)
            configure(renderer, scene)
            frames, _ = collect(renderer, TIMES, generation=gen)
            check_poses(plain, frames, entering=entry == EFFECT, exiting=exit_ == EFFECT)


def singing_source():
    """Use separate colors to measure the body, the reading and the sweep independently."""
    _, template = sample()
    track, style = annotated_lyric(template.font_family, "M", [(0, "wi")])

    def tint(color):
        return KaraokeColorState(text=PaintFill(color=color), stroke=PaintFill(color=color))

    reading = tint("#FF0000")
    return track, replace(
        style, karaoke_anim="pudding_sing", entry_anim="none", exit_anim="none",
        scanline_enabled=False, post_filter_enabled=False, ruby_colors_follow_main=False,
        ruby_karaoke_colors=KaraokeColors(before=reading, after=reading),
        karaoke_colors=KaraokeColors(before=tint("#00FF00"), after=tint("#0000FF")),
    )


def bounds(frame, *, reading=False):
    mask = (frame[..., 3] > 127) & ((frame[..., 0] > 127) == reading)
    y, x = np.nonzero(mask)
    return np.array([np.ptp(x), np.ptp(y), x.min() + x.max(), y.max()])


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_pudding_singing_keeps_the_baseline_and_moves_the_whole_reading(binary, target):
    track, style = singing_source()
    scene = upper_ir(binary, (track, style), 1)
    line, = scene["skia_layout"]["lines"]
    assert line["pudding_sing_pct"] == 100 and line["ruby_groups"][0]["pudding_span"] == [0, 0]
    assert scene["track"]["lines"][0]["resolved_intervals"] == [[250, 750]]
    with SkiaRendererProcess(binary, selection=selection(target)) as renderer:
        configure(renderer, scene)
        frames, _ = collect(renderer, [250, 290, 350, 400, 450, 620, 290])
    rest, squash, rebound, settle, still, held, replay = map(bounds, frames)
    assert squash[0] > rest[0] > rebound[0] and squash[1] < rest[1] < rebound[1]
    assert squash[1] < settle[1] <= rest[1]
    assert np.max(abs(np.array([squash, rebound])[:, 2:] - rest[2:])) <= 2
    assert np.array_equal(rest, still) and np.array_equal(rest, held)
    assert np.array_equal(squash, replay) and np.array_equal(frames[1], frames[-1])
    readings = np.array([bounds(frame, reading=True) for frame in frames])
    assert readings[1, 3] > readings[0, 3] > readings[2, 3]
    assert np.max(np.ptp(readings[:, :3], axis=0)) <= 1
    assert np.all(np.diff([np.count_nonzero(f[..., 2] > 127) for f in frames[:-1]]) > 0)


def test_pudding_settings_load_old_projects_and_clamp_invalid_values():
    old = style_from_dict({"karaoke_anim": "pudding_sing", "pudding_strength_pct": 150})
    assert old.pudding_strength_pct == 150 and old.pudding_speed_pct == 100
    for value, strength, speed in ((-1, 0, 25), (999, 400, 400), (None, 100, 100), ("bad", 100, 100)):
        style = style_from_dict({"pudding_strength_pct": value, "pudding_speed_pct": value})
        assert (style.pudding_strength_pct, style.pudding_speed_pct) == (strength, speed)


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_pudding_speed_changes_only_pose_timing_at_full_strength(binary, target):
    track, style = singing_source()
    with SkiaRendererProcess(binary, selection=selection(target)) as renderer:
        configure(renderer, upper_ir(binary, (track, replace(style, pudding_strength_pct=150)), 1))
        previous, _ = collect(renderer, [290, 350])
        reference = None
        for generation, speed in enumerate((100, 25, 50, 200, 400), 2):
            look = replace(style, pudding_strength_pct=400, pudding_speed_pct=speed)
            scene = upper_ir(binary, (track, look), 1)
            assert scene["track"]["lines"][0]["resolved_intervals"] == [[250, 750]]
            configure(renderer, scene)
            times = [250 + t * 100 // speed for t in (0, 40, 100, 200, 40)]
            frames, _ = collect(renderer, times, generation=generation)
            poses = np.array([[bounds(f), bounds(f, reading=True)] for f in frames])
            assert np.array_equal(frames[1], frames[-1])
            if reference is None:
                reference = poses
                assert poses[1, 0, 1] < bounds(previous[0])[1] < bounds(previous[1])[1] < poses[2, 0, 1]
                assert np.array_equal(poses[0], poses[3])
            else:
                # Wipe colors differ at equal poses. Body and reading geometry must match.
                assert np.max(abs(poses - reference)) <= 1


@pytest.mark.parametrize("reverse", [False, True])
def test_pudding_singing_bakes_the_resolved_choice_and_skips_zero_strength(binary, reverse):
    track, style = singing_source()
    track.lines[0].wipe_reverse = reverse
    if reverse:
        style = replace(style, reverse_karaoke_anim="pudding_sing")
    else:
        track.lines[0].animation_override = LineAnimationOverride(karaoke_anim="pudding_sing")
    style = replace(style, karaoke_anim="none", pudding_strength_pct=320, pudding_speed_pct=65)
    active = upper_ir(binary, (track, style), 1)
    off = upper_ir(binary, (track, replace(style, pudding_strength_pct=0)), 1)
    assert active["skia_layout"]["lines"][0]["pudding_sing_pct"] == 320
    assert active["skia_layout"]["lines"][0]["pudding_speed_pct"] == 65
    assert "pudding_sing_pct" not in off["skia_layout"]["lines"][0]
    assert "pudding_speed_pct" not in off["skia_layout"]["lines"][0]
    assert "p07_singing_scale" not in off["required_features"]
    assert active["track"]["lines"][0]["resolved_intervals"] == off["track"]["lines"][0]["resolved_intervals"]


def test_fast_pudding_has_a_smaller_squash_and_no_second_bounce(binary):
    track, style = singing_source()
    long_note = replace(track, rubies=[])
    short_note = replace(long_note, lines=[replace(track.lines[0], end_ms=360)])
    with SkiaRendererProcess(binary, selection=selection("raster")) as renderer:
        configure(renderer, upper_ir(binary, (long_note, style), 1))
        slow, _ = collect(renderer, [250, 290])
        configure(renderer, upper_ir(binary, (short_note, style), 1))
        fast, _ = collect(renderer, [250, 272, 305, 340, 360], generation=2)
        configure(renderer, upper_ir(binary, (short_note, replace(style, pudding_speed_pct=25)), 1))
        slowed, _ = collect(renderer, [338, 470, 690], generation=3)
    full_depth = bounds(slow[0])[1] - bounds(slow[1])[1]
    heights = [bounds(frame)[1] for frame in fast]
    assert 0 < heights[0] - heights[1] < full_depth
    assert heights[2] > heights[0] == heights[3] == heights[4]
    assert [bounds(frame)[1] for frame in slowed] == [heights[1], heights[2], heights[0]]
    # At 470 ms the short note is still rebounding, but has finished the wipe.
    assert not np.any(slowed[1][..., 1] > 127)
