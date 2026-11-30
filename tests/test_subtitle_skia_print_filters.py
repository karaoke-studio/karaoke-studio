"""Print post-filters: product wiring, transparent output and deterministic playback."""
from dataclasses import replace

import numpy as np
import pytest

from test_subtitle_skia_protocol import application, binary, collect, sample, selection
from test_subtitle_skia_outline_ruby import upper_ir
from krok_helper.subtitle_render.domain.models import TimingChar, style_from_dict, style_to_dict
from krok_helper.subtitle_render.engine.style.style_semantics import effective_karaoke_colors
from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from test_subtitle_skia_ruby_groups import configure

KINDS = ('ink_bleed', 'pixel_dither')


@pytest.mark.parametrize('enabled_first', [False, True])
def test_removed_risograph_disables_old_project_filter_regardless_of_field_order(enabled_first):
    from krok_helper.subtitle_render.frontend.properties.pages.effects import POST_FILTER_KIND_OPTIONS
    from krok_helper.subtitle_render.frontend.properties.controls.effect_preview import POST_FILTER_META
    fields = [('post_filter_kind', 'risograph'), ('post_filter_enabled', True)]
    payload = dict(reversed(fields) if enabled_first else fields)
    restored = style_from_dict(payload)
    assert not restored.post_filter_enabled
    assert restored.post_filter_kind == 'chromatic'
    assert 'risograph' not in dict(POST_FILTER_KIND_OPTIONS).values()
    assert 'risograph' not in POST_FILTER_META


@pytest.fixture(autouse=True)
def print_font(tmp_path, application):
    from PyQt6.QtGui import QFontDatabase
    from skia_text_fixture import make_font
    from krok_helper.subtitle_render.engine.text.font_weight import clear_font_weight_cache
    handle = QFontDatabase.addApplicationFont(str(make_font(tmp_path / 'print.ttf', family='Print Filter Test')))
    assert handle >= 0
    clear_font_weight_cache()
    yield
    QFontDatabase.removeApplicationFont(handle)
    clear_font_weight_cache()


def source(kind=None, **changes):
    track, style = sample()
    track = replace(track, lines=[replace(track.lines[0], chars=[TimingChar(c, 200 + i * 200) for i, c in enumerate('AWif')],
                                          display_start_override_ms=0,
                                          display_end_override_ms=3000)])
    original = effective_karaoke_colors(style)
    colors = replace(original,
                     before=replace(original.before, text=PaintFill(color='#FFC1A083')),
                     after=replace(original.after, text=PaintFill(color='#FF6080B0')))
    style = replace(style, font_family='Print Filter Test', font_size_px=160, karaoke_colors=colors, stroke_width_px=0,
                    entry_lead_ms=400, exit_fade_ms=400, post_filter_enabled=kind is not None,
                    post_filter_kind=kind or 'chromatic', post_filter_strength_pct=100,
                    post_filter_param_pct=65, **changes)
    return track, style


def frames(binary, src, target='raster', times=(500,), dpr=1):
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, src, dpr))
        return collect(process, times)[0]


@pytest.mark.parametrize('kind', KINDS)
def test_print_filter_project_round_trip(kind):
    _, style = source(kind)
    restored = style_from_dict(style_to_dict(style))
    assert restored.post_filter_kind == kind
    assert restored.post_filter_strength_pct == 100
    assert restored.post_filter_param_pct == 65


@pytest.mark.parametrize('kind', KINDS)
def test_print_filter_property_panel_round_trip(application, kind):
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
    from krok_helper.subtitle_render.frontend.properties.controls.effect_preview import POST_FILTER_META
    panel = PropertyPanel()
    try:
        panel.set_style(source(kind)[1])
        assert panel._post_filter_kind_combo.currentData() == kind
        if kind == 'pixel_dither':
            assert panel._post_filter_kind_combo.currentText() == '16-bit 像素画'
        assert kind in POST_FILTER_META
        panel._post_filter_param_control.setValue(37)
        assert panel.subtitle_style.post_filter_kind == kind
        assert panel.subtitle_style.post_filter_param_pct == 37
    finally:
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('dpr', [1, 1.5])
def test_print_filters_are_distinct_seek_stable_and_gpu_raster_match(binary, kind, dpr, tmp_path):
    gpu = frames(binary, source(kind), 'gpu', (500, 1500, 500, 2300, 3100), dpr)
    raster = frames(binary, source(kind), 'raster', (500, 1500, 500, 2300, 3100), dpr)
    old = frames(binary, source('chromatic'), dpr=dpr)[0]
    bare = frames(binary, source(), dpr=dpr)[0]
    assert not np.array_equal(raster[0], old), 'New filter silently became chromatic'
    assert not np.array_equal(raster[0], bare), 'New filter has no visible effect'
    for result in (gpu, raster):
        assert np.array_equal(result[0], result[2]), 'Seeking changed the paper/dither pattern'
        assert np.array_equal(result[1], result[3]), 'Static print grain flickered after singing'
        assert not result[4].any(), 'Filter leaked outside the display window'
        assert not result[0][:40].any() and not result[0][-40:].any()
    for a, b in zip(gpu, raster, strict=True):
        mask = (a[..., 3] > 8) | (b[..., 3] > 8)
        if not mask.any():
            continue
        x, y = a.astype(float), b.astype(float)
        x[..., :3] *= x[..., 3:] / 255
        y[..., :3] *= y[..., 3:] / 255
        delta = np.abs(x - y)[mask]
        assert delta.mean() < 3, (kind, dpr, float(delta.mean()))
        assert np.percentile(delta, 95) < 10, (kind, dpr, float(np.percentile(delta, 95)))
    from PyQt6.QtGui import QImage
    for label, frame in [('before', bare), ('after', raster[0])]:
        image = QImage(frame.data, frame.shape[1], frame.shape[0], frame.strides[0], QImage.Format.Format_RGBA8888)
        assert image.save(str(tmp_path / f'{kind}-{dpr}-{label}.png'))


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_print_filter_zero_strength_and_trigger_windows_are_exact_noops(binary, kind, target):
    bare = frames(binary, source(), target, (100, 500, 2000))
    for kwargs, indices in [({'post_filter_strength_pct': 0}, [0, 1, 2]),
                            ({'post_filter_trigger': 'singing'}, [0, 2]),
                            ({'post_filter_trigger': 'transition'}, [1, 2])]:
        track, style = source(kind)
        result = frames(binary, (track, replace(style, **kwargs)), target, (100, 500, 2000))
        for index in indices:
            assert np.array_equal(bare[index], result[index]), (kind, target, kwargs, index)


def test_ink_bleed_keeps_opaque_centers_and_adds_only_local_irregular_ink(binary):
    plain = frames(binary, source())[0]
    ink = frames(binary, source('ink_bleed'))[0]
    core = plain[..., 3] == 255
    assert core.sum() > 100
    assert np.array_equal(ink[core], plain[core]), 'Ink blurred the readable center'
    fringe = (plain[..., 3] == 0) & (ink[..., 3] > 0)
    assert fringe.sum() > 50
    assert np.unique(ink[..., 3][fringe]).size > 8


def test_16bit_uses_rgb555_pixels_and_recovers_crisp_mid_transition(binary):
    track, style = source('pixel_dither')
    coarse = frames(binary, (track, style))[0]
    plain = frames(binary, source())[0]
    assert not np.array_equal(coarse, plain)
    # RGB555 keeps 32 levels per channel, without the old four-level dot pattern.
    solid = coarse[..., 3] == 255
    assert solid.any()
    palette = np.rint(np.arange(32) * 255 / 31)
    channels = coarse[..., :3][solid].astype(float)
    assert np.abs(channels[..., None] - palette).min(axis=-1).max() <= 1
    assert np.unique(channels).size > 4
    transition = frames(binary, (track, replace(style, post_filter_trigger='transition')), times=(40, 500))
    reference = frames(binary, source(), times=(40, 500))
    assert not np.array_equal(transition[0], reference[0])
    assert np.array_equal(transition[1], reference[1])


def test_16bit_thumbnail_keeps_flat_rgb555_pixels_instead_of_dot_patterns():
    from PyQt6.QtGui import QColor, QImage
    from krok_helper.subtitle_render.frontend.properties.controls.print_filter_preview import render_print_preview
    image = QImage(64, 64, QImage.Format.Format_RGBA8888_Premultiplied)
    image.fill(QColor(105, 140, 180))
    output = render_print_preview(image, 'pixel_dither', 1, .65, 1)
    pixels = np.frombuffer(output.constBits().asstring(output.sizeInBytes()), np.uint8).reshape(64, 64, 4)
    center = pixels[16:48, 16:48]
    assert (center[..., 3] == 255).all()
    assert np.unique(center[..., :3].reshape(-1, 3), axis=0).shape[0] == 1
    expected = np.rint(np.rint(np.array([105, 140, 180]) / 255 * 31) / 31 * 255)
    assert np.abs(center[..., :3].astype(float) - expected).max() <= 1


@pytest.mark.parametrize('kind', KINDS)
def test_print_thumbnail_keeps_transparent_background_and_premultiplied_pixels(kind):
    from PyQt6.QtGui import QColor, QImage, QPainter
    from krok_helper.subtitle_render.frontend.properties.controls.print_filter_preview import render_print_preview
    image = QImage(96, 64, QImage.Format.Format_RGBA8888_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    painter.fillRect(30, 20, 30, 25, QColor(105, 140, 180, 128))
    painter.end()
    def raw(img):
        return np.frombuffer(img.constBits().asstring(img.sizeInBytes()), np.uint8).reshape(64, 96, 4)
    output = render_print_preview(image, kind, 1, .65, .42)
    pixels = raw(output)
    assert (pixels[..., :3] <= pixels[..., 3:]).all()
    assert not pixels[:10].any() and not pixels[:, :10].any()
    assert not np.array_equal(pixels, raw(image))
    assert np.array_equal(pixels, raw(render_print_preview(image, kind, 1, .65, .42)))
    assert render_print_preview(image, kind, 0, .65, .42) is image


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_print_filters_coexist_with_materials_feather_and_reconfiguration(binary, kind, target):
    track, style = source(kind)
    material = PaintFill(mode='material', material_kind='satin', color='#806A82BD', material_speed_pct=0)
    colors = replace(style.karaoke_colors, before=replace(style.karaoke_colors.before, text=material),
                     after=replace(style.karaoke_colors.after, text=material))
    style = replace(style, karaoke_colors=colors, wipe_feather_px=18)
    filtered = upper_ir(binary, (track, style), 1.5)
    bare = upper_ir(binary, (track, replace(style, post_filter_enabled=False)), 1.5)
    # Filters must not change the timed glyph geometry or feather value.
    assert filtered['skia_layout']['lines'] == bare['skia_layout']['lines']
    assert filtered['skia_layout']['runs'] == bare['skia_layout']['runs']
    assert filtered['style']['wipe_feather_px'] == bare['style']['wipe_feather_px'] > 0
    times = (250, 500, 1100)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, filtered)
        first = collect(process, times)[0]
        configure(process, bare)
        unfiltered = collect(process, times, generation=2)[0]
        configure(process, filtered)
        replay = collect(process, times, generation=3)[0]
    assert all(np.array_equal(a, b) for a, b in zip(first, replay, strict=True))
    assert any(not np.array_equal(a, b) for a, b in zip(first, unfiltered, strict=True))
    fresh = frames(binary, (track, replace(style, post_filter_enabled=False)), target, times, 1.5)
    assert all(np.array_equal(a, b) for a, b in zip(unfiltered, fresh, strict=True))
