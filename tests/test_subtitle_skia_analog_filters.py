"""Vintage film/tape filters keep transparency and sample the absolute media clock."""
from dataclasses import replace

import numpy as np
import pytest

from test_subtitle_skia_print_filters import (
    application, binary, print_font, source, frames,
    test_print_filter_project_round_trip as check_project,
    test_print_filter_property_panel_round_trip as check_panel,
    test_print_filter_zero_strength_and_trigger_windows_are_exact_noops as check_triggers,
    test_print_filters_coexist_with_materials_feather_and_reconfiguration as check_composition,
)
from krok_helper.subtitle_render.domain.paint import PaintFill
from test_subtitle_skia_preview import qml_dir

KINDS = ('film_grain', 'tape_distortion')


def analog_source(kind=None, alpha='FF'):
    track, style = source(kind)
    fill = PaintFill(color=f'#{alpha}909090')
    colors = replace(style.karaoke_colors, before=replace(style.karaoke_colors.before, text=fill),
                     after=replace(style.karaoke_colors.after, text=fill))
    return track, replace(style, karaoke_colors=colors, post_filter_strength_pct=85)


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
def test_analog_thumbnail_is_premultiplied_seek_stable_and_time_driven(kind):
    from PyQt6.QtGui import QColor, QImage, QPainter
    from krok_helper.subtitle_render.frontend.properties.controls.analog_filter_preview import render_analog_preview
    image = QImage(96, 64, QImage.Format.Format_RGBA8888_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    painter.fillRect(30, 20, 30, 25, QColor(144, 144, 144, 128))
    painter.end()
    def raw(img):
        return np.frombuffer(img.constBits().asstring(img.sizeInBytes()), np.uint8).reshape(64, 96, 4)
    a = raw(render_analog_preview(image, kind, .85, .65, .42, 500))
    b = raw(render_analog_preview(image, kind, .85, .65, .42, 1500))
    assert not np.array_equal(a, raw(image)) and not np.array_equal(a, b)
    assert np.array_equal(a, raw(render_analog_preview(image, kind, .85, .65, .42, 500)))
    assert (a[..., :3] <= a[..., 3:]).all()
    assert not a[:10].any() and not a[:, :10].any()
    assert render_analog_preview(image, kind, 0, .65, .42, 500) is image


@pytest.mark.parametrize('kind', KINDS)
def test_analog_quick_preview_matches_offscreen_and_export(qml_dir, tmp_path, monkeypatch, kind):
    import test_subtitle_skia_preview as preview
    anchor = 'panel.set_style(style)\npanel.set_track(track)'
    assert preview.FLOATING_WINDOW.count(anchor) == 1
    setup = (f"style = replace(style, post_filter_enabled=True, post_filter_kind={kind!r}, "
             "post_filter_strength_pct=85, post_filter_param_pct=65)\n")
    script = preview.FLOATING_WINDOW.replace(anchor, setup+anchor)
    script = script.replace('if vertical_effect or effect in {',
                            "if style.post_filter_kind in {'film_grain', 'tape_distortion'} or vertical_effect or effect in {")
    monkeypatch.setattr(preview, 'FLOATING_WINDOW', script)
    assert 'Quick, offscreen GPU and export pipe compared' in preview.run_floating_preview(qml_dir, compare_path=tmp_path)
