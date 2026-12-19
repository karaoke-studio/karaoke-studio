"""Analog and texture filters keep transparency and sample the absolute media clock."""
from dataclasses import replace

import numpy as np
import pytest

from test_subtitle_skia_print_filters import (
    application,
    binary,
    source,
    frames,
    test_print_filter_project_round_trip as check_project,
    test_print_filter_property_panel_round_trip as check_panel,
    test_print_filter_zero_strength_and_trigger_windows_are_exact_noops as check_triggers,
    test_print_filters_coexist_with_materials_feather_and_reconfiguration as check_composition,
)
from krok_helper.subtitle_render.domain.paint import PaintFill
from test_subtitle_skia_preview import qml_dir
from test_subtitle_skia_print_filters import print_font  # noqa: F401 - pytest fixtures
from post_filter_fixture import with_post_filter

TEXTURES = ('sand_diffusion', 'microlens', 'grain_clumping', 'film_wear', 'photocopy_loss')
KINDS = ('film_grain', 'tape_distortion', *TEXTURES)


def analog_source(kind=None, alpha='FF'):
    track, style = source(kind)
    fill = PaintFill(color=f'#{alpha}909090')
    colors = replace(style.karaoke_colors, before=replace(style.karaoke_colors.before, text=fill),
                     after=replace(style.karaoke_colors.after, text=fill))
    style = with_post_filter(style, karaoke_colors=colors, post_filter_strength_pct=85)
    if kind in TEXTURES:
        style = replace(style, post_filters=(replace(style.post_filters[0], sampling_mode='dynamic'),))
    return track, style


@pytest.mark.parametrize('kind', TEXTURES)
def test_texture_static_sampling_and_coverage(binary, kind):
    track, style = analog_source(kind, alpha='80')
    entry = replace(style.post_filters[0], sampling_mode='static')
    still = replace(style, post_filters=(entry,))
    a, b = frames(binary, (track, still), times=(1500, 2300))
    assert np.array_equal(a, b)
    plain = frames(binary, (track, replace(still, post_filter_enabled=False)), times=(1500,))[0]
    assert not np.array_equal(a, plain)
    assert np.array_equal(a[..., 0], a[..., 1]) and np.array_equal(a[..., 1], a[..., 2])
    if kind in ('film_wear', 'grain_clumping'):
        assert np.array_equal(a[..., 3], plain[..., 3])
    elif kind == 'photocopy_loss':
        assert np.all(a[..., 3] <= plain[..., 3])
        core = a[..., 3][plain[..., 3] == 128]
        assert (core < 100).any() and (core == 128).mean() > 0.5
    else:
        assert (a[..., 3][plain[..., 3] == 0] > 0).any()


def test_texture_stack_per_line_matches_global_sampling(binary):
    from krok_helper.subtitle_render.domain.timing import LinePostFilterOverride, default_post_filter
    from krok_helper.subtitle_render.domain.models import style_from_dict, style_to_dict

    track, style = source()
    entries = tuple(default_post_filter(kind) for kind in TEXTURES)
    style = replace(style, post_filters=entries, post_filter_enabled=True)
    assert style_from_dict(style_to_dict(style)).post_filters == entries
    times = (1500, 2300)
    expected = frames(binary, (track, style), times=times)
    assert not np.array_equal(*expected)
    track.lines[0].post_filter_override = LinePostFilterOverride(filters=entries)
    actual = frames(binary, (track, replace(style, post_filters=(), post_filter_enabled=False)), times=times)
    assert all(np.array_equal(a, b) for a, b in zip(expected, actual, strict=True))


@pytest.mark.parametrize('kind', KINDS)
def test_analog_project_round_trip(kind):
    check_project(kind)


@pytest.mark.parametrize('kind', KINDS)
def test_analog_property_panel_round_trip(application, kind):
    check_panel(application, kind)


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('dpr', [1, 1.5])
def test_analog_gpu_raster_clock_replay_and_transparent_canvas(binary, kind, dpr):
    times = (500, 1500, 500, 2300, 3100)
    gpu = frames(binary, analog_source(kind), 'gpu', times, dpr)
    raster = frames(binary, analog_source(kind), 'raster', times, dpr)
    bare = frames(binary, analog_source(), times=(500,), dpr=dpr)[0]
    glitch = frames(binary, analog_source('glitch'), times=(500,), dpr=dpr)[0]
    for result in (gpu, raster):
        assert np.array_equal(result[0], result[2]), 'Seeking changed the sampled noise'
        assert not np.array_equal(result[1], result[3]), 'Analog texture is frozen in time'
        assert not result[4].any(), 'Noise covered a hidden line'
        assert not result[0][:40].any() and not result[0][-40:].any()
        assert not np.array_equal(result[0], bare)
        assert not np.array_equal(result[0], glitch), 'New filter silently became CRT glitch'
    for a, b in zip(gpu, raster, strict=True):
        mask = (a[..., 3] > 8) | (b[..., 3] > 8)
        if not mask.any():
            continue
        x, y = a.astype(float), b.astype(float)
        x[..., :3] *= x[..., 3:] / 255
        y[..., :3] *= y[..., 3:] / 255
        delta = np.abs(x-y)[mask]
        assert delta.mean() < 3, (kind, dpr, float(delta.mean()))
        assert np.percentile(delta, 95) < 10, (kind, dpr, float(np.percentile(delta, 95)))


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('dpr', [1, 1.5])
def test_film_grain_is_monochrome_noise_and_keeps_authored_alpha(binary, target, dpr):
    plain = frames(binary, analog_source(alpha='80'), target, dpr=dpr)[0]
    grain = frames(binary, analog_source('film_grain', alpha='80'), target, dpr=dpr)[0]
    assert np.abs(grain[..., 3].astype(int)-plain[..., 3].astype(int)).max() <= 1
    core = plain[..., 3] == 128
    rgb = grain[..., :3][core].astype(float)
    assert len(rgb) > 100 and rgb[:, 0].std() > 2 and rgb[:, 1].std() > 2
    # Warm grading may shift the channels' means; the grain itself remains luminance noise.
    assert (rgb[:, 0]-rgb[:, 1]).std() < 2
    assert not grain[plain[..., 3] == 0].any()


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_analog_trigger_windows_and_zero_strength(binary, kind, target):
    check_triggers(binary, kind, target)


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_analog_material_feather_and_scene_reconfiguration(binary, kind, target):
    check_composition(binary, kind, target)


@pytest.mark.parametrize('kind', KINDS)
def test_analog_quick_preview_matches_offscreen_and_export(qml_dir, tmp_path, monkeypatch, kind):
    import test_subtitle_skia_preview as preview
    anchor = 'panel.set_style(style)\npanel.set_track(track)'
    assert preview.FLOATING_WINDOW.count(anchor) == 1
    setup = ("from krok_helper.subtitle_render.domain.timing import default_post_filter\n"
             f"style = replace(style, post_filter_enabled=True, post_filters=(replace(default_post_filter({kind!r}), "
             "strength_pct=85, param_pct=65),))\n")
    script = preview.FLOATING_WINDOW.replace(anchor, setup+anchor)
    script = script.replace('if vertical_effect or effect in {',
                            "if style.post_filters or vertical_effect or effect in {")
    monkeypatch.setattr(preview, 'FLOATING_WINDOW', script)
    assert 'Quick, offscreen GPU and export pipe compared' in preview.run_floating_preview(qml_dir, compare_path=tmp_path)
