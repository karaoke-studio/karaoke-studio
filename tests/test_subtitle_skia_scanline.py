"""Forward horizontal solid scanline band follows the existing GPU's line front."""
from dataclasses import replace
import copy
import json
from pathlib import Path

import numpy as np
import pytest

from test_subtitle_skia_line_fade import (
    binary,
    project,
    ir_for,
    collect,
    configure,
    selection,
    premultiplied,
)
from test_subtitle_skia_reverse import source as clock_source
from test_subtitle_skia_rtl_flow import colors, rtl_source
from test_subtitle_skia_secondary_outline import two_outlines
from test_subtitle_skia_sing_particles import assert_particle_region, blue_coverage
from test_subtitle_skia_vector_guides import SQUARE, guide_source
from test_subtitle_skia_outline_ruby import (
    reading,
    upper_source,
    upper_ir,
    bands,
)
from krok_helper.subtitle_render.domain.models import LyricsLayout, SubtitleStyleScheme
from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.domain.timing import LineAnimationOverride, TimingChar
from krok_helper.subtitle_render.native.sidecar import NativeRendererError
from skia_reference import SkiaRasterReference
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from test_subtitle_skia_line_fade import application  # noqa: F401 - pytest fixtures
from test_subtitle_skia_outline_ruby import annotated, mixed, pages  # noqa: F401 - pytest fixtures
from post_filter_fixture import with_post_filter


# A@200-600 字@600-900 한@900-1400 W@1400-1800; 'pause' releases A at 400 (gap to 600).
TIMES = [199, 200, 201, 230, 300, 399, 400, 401, 500, 599, 600, 601, 750, 899, 900, 901,
         1100, 1399, 1400, 1401, 1600, 1799, 1800, 1801, 2200]
BAND = '#FFFFFF'


def band(style, width=30):
    return replace(style, scanline_enabled=True, scanline_forward_enabled=True, scanline_reverse_enabled=False,
                   scanline_mode='color', scanline_color=BAND, scanline_width_px=width, scanline_glow_px=0,
                   scanline_shape='band', scanline_effect='none')


def reverse_band(track, style):
    return (replace(track, lines=[replace(track.lines[0], wipe_reverse=True)]),
            replace(style, scanline_reverse_enabled=True))


def scanline_source(project, kind='plain'):
    # 'utopia*': ordinary Utopia singing (no zoom pulse, no entry/exit) under the band.
    utopia = kind.startswith('utopia')
    if utopia:
        kind = kind.removeprefix('utopia').lstrip('_') or 'plain'
    if kind == 'outlines':
        track, style = two_outlines(project)
    else:
        track, style = clock_source(project, kind if kind in {'shared', 'pause', 'zero'} else 'plain')
        track = replace(track, lines=[replace(track.lines[0], wipe_reverse=False)])
    style = replace(style, right_to_left=False)
    if kind == 'char_fade':
        style = replace(style, entry_anim='char_fade', entry_lead_ms=600, exit_anim='char_fade', exit_fade_ms=600)
    if kind == 'motion':
        style = replace(style, entry_anim='rise', entry_lead_ms=600, exit_anim='slide_out', exit_fade_ms=600)
    if kind == 'fade':
        style = replace(style, entry_anim='fade', entry_lead_ms=400, exit_anim='fade', exit_fade_ms=600)
    style = band(style, 18 if kind == 'narrow' else 30)
    if kind == 'glow':
        style = replace(style, scanline_glow_px=12)
    if utopia:
        style = replace(style, karaoke_anim='utopia')
    if kind == 'reverse':
        return reverse_band(track, style)
    return track, style


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('animated', [False, True])
def test_multitrack_scanline_tracks_each_source_clock(binary, project, target, animated):
    track, style = scanline_source(project)
    line = replace(track.lines[0], display_start_override_ms=0, display_end_override_ms=2700)
    track = replace(track, lines=[line])
    side = replace(track, lines=[replace(line, layout_index=1)], meta=replace(track.meta, offset_ms=500))
    style = replace(style, line_y_position='bottom',
                    layouts=[LyricsLayout(layout_id='top', line_y_position='top', line_y_margin_px=65)])
    if animated:
        style = replace(style, entry_anim='slide_in', exit_anim='fade', entry_lead_ms=200, exit_fade_ms=200)
    ir = ir_for(binary, (track, style), extra_tracks=[side])
    assert all('p07_scanline_band' in source['required_features'] for source in (ir, *ir['skia_extra_sources']))
    assert all(('p07_scanline_unscaled_line_animation' in source['required_features']) == animated
               for source in (ir, *ir['skia_extra_sources']))
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [350, 750, 850, 350, 850])
    assert np.array_equal(frames[0], frames[3]) and np.array_equal(frames[2], frames[4])
    assert band_mask(frames[0][180:]).any() and not frames[0][:180, :, 3].any()
    assert band_mask(frames[2][:180]).any()
    assert not np.array_equal(frames[1][:180], frames[2][:180])


@pytest.mark.parametrize('shape', ['band', 'image'])
def test_multitrack_scanline_and_particles_match_actual_gpu(binary, application, tmp_path, shape):
    from scripts.subtitle_gpu_baseline.cases import build_cases
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    base = next(case for case in build_cases(tmp_path) if case.case_id == 'combined_effects')
    style = replace(base.style, entry_anim='none', exit_anim='none', scanline_shape=shape,
                    scanline_effect='star' if shape == 'band' else 'none',
                    line_y_position='bottom',
                    layouts=[LyricsLayout(layout_id='top', line_y_position='top', line_y_margin_px=160)])
    side = replace(base.track, lines=[replace(base.track.lines[0], layout_index=1)],
                   meta=replace(base.track.meta, offset_ms=900))
    case = replace(base, case_id=f'multitrack_scanline_{shape}', style=style)
    times = (299, 400, 1199, 1280, 1500, 2200, 2600, 3700, 4700, 5499, 5500, 6399, 6400)
    assert_ruby_transition_gpu_parity(binary, case, times, extra_tracks=[side])


def band_mask(frame):
    return (frame[..., :3].min(axis=-1) > 200) & (frame[..., 3] > 200)


def band_mass(frame):
    return (frame[..., :3].min(axis=-1).astype(float) * frame[..., 3] / 255**2).sum()


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('kind', ['plain', 'pause'])
def test_band_ir_contract_and_closed_windows(binary, project, target, kind, tmp_path):
    track, style = scanline_source(project, kind)
    ir = ir_for(binary, (track, style))
    plain = ir_for(binary, (track, replace(style, scanline_enabled=False)))
    assert 'p07_scanline_band' in ir['required_features'] and ir['skia_layout']['scanline_band_schema'] == 3
    assert 'p07_scanline_band' not in plain['required_features'] and 'scanline_band_schema' not in plain['skia_layout']
    assert ir['track']['lines'][0]['scanline'] is True
    assert ir['skia_layout']['lines'] == plain['skia_layout']['lines']
    assert ir['track']['lines'][0]['resolved_intervals'] == plain['track']['lines'][0]['resolved_intervals']
    times = [199, 300, 500, 750, 1100, 1600, 1800, 2200]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
        configure(process, plain)
        bare, _ = collect(process, times, generation=2)
    banded = {t: bool(band_mask(f).any()) for t, f in zip(times, frames)}
    # Before the first start, inside a release gap and once complete: no band.
    assert banded == {199: False, 300: True, 500: kind == 'plain', 750: True, 1100: True, 1600: True,
                      1800: False, 2200: False}
    for t, a, b in zip(times, frames, bare):
        if not banded[t]:
            assert np.array_equal(a, b), t
            continue
        xs = np.where(band_mask(a).any(axis=0))[0]
        assert xs.max() - xs.min() + 1 <= 12, (t, xs.min(), xs.max())  # 30px at 1080 -> 10px
        # The repaint stays inside the glyphs: no band pixel where the line had no ink.
        assert not (band_mask(a) & (b[..., 3] == 0)).any(), t
    if target == 'gpu' and kind == 'plain':
        (tmp_path / 'scanline-band-layout.json').write_text(json.dumps({
            'features': ir['required_features'], 'schema': ir['skia_layout']['scanline_band_schema'],
            'line': ir['skia_layout']['lines'][0], 'intervals': ir['track']['lines'][0]['resolved_intervals'],
            'style': {k: ir['style'][k] for k in ('scanline_mode', 'scanline_color', 'scanline_width_px',
                                                  'scanline_glow_px', 'scanline_shape')},
            'banded': {str(t): v for t, v in banded.items()},
        }, sort_keys=True), encoding='utf-8')


def test_line_overrides_resolve_before_the_capability(binary, project):
    track, style = scanline_source(project)
    off = replace(track.lines[0], animation_override=LineAnimationOverride(scanline_enabled=False))
    ir = ir_for(binary, (replace(track, lines=[off]), style))
    assert ir['track']['lines'][0]['scanline'] is False
    assert 'p07_scanline_band' not in ir['required_features'] and 'scanline_band_schema' not in ir['skia_layout']
    ir = ir_for(binary, (track, replace(style, scanline_forward_enabled=False)))
    assert 'p07_scanline_band' not in ir['required_features']


def reverse_utopia_scanline_source(project):
    track, style = scanline_source(project)
    return reverse_band(track, replace(style, reverse_karaoke_anim='utopia'))


def test_reverse_utopia_scanline_requires_its_capability(binary, project):
    ir = ir_for(binary, reverse_utopia_scanline_source(project))
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [500, 1050])
        replay, _ = collect(process, [1050, 500], generation=2)
    assert all(frame.any() for frame in frames) and np.array_equal(frames, replay[::-1])


def test_reverse_utopia_scanline_matches_gpu_raster(binary, project):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = reverse_utopia_scanline_source(project)
    times = (300, 455, 600, 750, 1050, 1400, 1580, 1850)
    refs = []
    for look in (style, replace(style, scanline_enabled=False), replace(style, reverse_karaoke_anim='none')):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    expected, *controls = refs
    for control in controls:
        assert any(np.count_nonzero(a != b) > 100 for a, b in zip(expected, control, strict=True))
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    assert_glow_parity(times, expected, gpu, raster, 'reverse_utopia_scanline', check_p00_edges=True)


def static_guide_and_role_band(project):
    track, style = guide_source(project, kind='replacement')
    line, = track.lines
    chars = list(line.chars)
    chars[1] = replace(chars[1], role_label='lead')
    role = SubtitleStyleScheme(font_size_px=70, karaoke_colors=colors('#FFFF0040', '#FF00C070'))
    return replace(track, lines=[replace(line, chars=chars)]), replace(
        band(style), custom_style_schemes={'lead': role})


def test_static_cell_band_requires_its_capability(binary, project):
    ir = ir_for(binary, static_guide_and_role_band(project))
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [400, 750])
        replay, _ = collect(process, [750, 400], generation=2)
    assert all(frame.any() for frame in frames) and np.array_equal(frames, replay[::-1])


@pytest.mark.parametrize('with_inline_outline', [False, True])
def test_static_cell_band_matches_gpu_raster(binary, project, with_inline_outline):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = static_guide_and_role_band(project)
    if with_inline_outline:
        line, = track.lines
        guide = line.guide_symbol
        chars = [replace(char, role_label=None) for char in line.chars]
        track = replace(track, lines=[replace(line, chars=chars, guide_symbol=None, inline_guide_symbols={1: guide})])
        style = replace(style, stroke_width_px=3)
    ir = ir_for(binary, (track, style))
    assert 'p07_scanline_static_cells' in ir['required_features']
    times = (290, 400, 520, 680, 750, 850, 1100, 1850)
    references = []
    for look in (style, replace(style, scanline_enabled=False)):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        references.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    reference, bare = references
    cells = ir['skia_layout']['lines'][0]['cells']
    for cell in cells[:2]:  # Check that the scanline affects the guide and its neighboring lyric.
        left, _, right, _ = cell['metrics']['ink']
        columns = slice(round(cell['origin_x'] + left) + 1, round(cell['origin_x'] + right) - 1)
        assert any(np.count_nonzero(a[:, columns] != b[:, columns]) > 100
                   for a, b in zip(reference, bare, strict=True))
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, reference, gpu, raster, 'static_scanline_cells', check_p00_edges=True)


@pytest.mark.parametrize('shape', ['image', 'flame'])
def test_fixed_scanline_shape_keeps_front_over_styled_cells(binary, project, tmp_path, shape):
    from test_subtitle_skia_bitmap_guides import image
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = static_guide_and_role_band(project)
    style = replace(style, scanline_shape=shape)
    if shape == 'image':
        asset = image(tmp_path / 'scanline.png', width=14, height=22)
        style = replace(style, scanline_image_path=asset, scanline_image_scale_pct=300, scanline_image_offset_y_px=-45)
    plain = replace(style, scanline_enabled=False)
    times = (350, 550, 710, 850)
    reference = None
    from skia_reference import render_raster_reference

    frames = []
    for look in (style, plain):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        frames.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    reference, bare = frames
    assert all(np.count_nonzero(a != b) > 100 for a, b in zip(reference, bare, strict=True))
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    if reference is None:
        bare, _ = render_skia(binary, ir_for(binary, (track, plain)), times)
        assert all(np.count_nonzero(a != b) > 100 for a, b in zip(gpu, bare, strict=True))
    assert_glow_parity(times, reference, gpu, raster, ('scanline_with_styled_cells', shape), check_p00_edges=True)


def directional_scanline_image(project, tmp_path, reverse):
    from test_subtitle_skia_image_fills import pattern, write_png

    track, style = paint_band(project, 'color' if reverse else 'follow_after')
    asset = write_png(tmp_path / 'scanline.png', pattern('transparent'))
    style = replace(style, scanline_shape='image', scanline_image_path=str(asset),
                    scanline_image_scale_pct=400, scanline_image_offset_y_px=153)
    return reverse_band(track, style) if reverse else (track, style)


def test_reverse_image_scanline_keeps_the_image_phase_on_seek(binary, project, tmp_path):
    ir = ir_for(binary, directional_scanline_image(project, tmp_path, True))
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [550, 750, 1100])
        replay, _ = collect(process, [1100, 750, 550], generation=2)
    assert np.array_equal(frames, replay[::-1]) and all(frame.any() for frame in frames)


@pytest.mark.parametrize('reverse', [False, True], ids=['follow-paint', 'reverse'])
def test_image_scanline_modes_match_gpu_raster(binary, project, tmp_path, reverse):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = directional_scanline_image(project, tmp_path, reverse)
    times = (450, 550, 750, 1100, 1550)
    frames = []
    for look in (style, replace(style, scanline_shape='band')):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        frames.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    reference, no_image = frames
    assert any(np.count_nonzero((painted[..., 3] > 16) & (band[..., 3] == 0)) > 30
               for painted, band in zip(reference, no_image, strict=True))
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    assert_glow_parity(times, reference, gpu, raster, ('image_scanline_modes', reverse), check_p00_edges=True)


def test_rtl_scanline_keeps_the_previous_scene_when_capability_is_missing(binary, project):
    track, style = rtl_source(project)
    style = band(style)
    ir = ir_for(binary, (track, style))
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [550, 750, 1100])
        replay, _ = collect(process, [1100, 750, 550], generation=2)
    assert np.array_equal(frames, replay[::-1]) and all(frame.any() for frame in frames)


@pytest.mark.parametrize('case', ['normal', 'reverse', 'inline_guide'])
def test_rtl_scanline_matches_gpu_raster(binary, project, case):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = rtl_source(project, reverse=case == 'reverse')
    style = band(style)
    if case == 'reverse':
        track, style = reverse_band(track, style)
    elif case == 'inline_guide':
        line, = track.lines
        track = replace(track, lines=[replace(line, inline_guide_symbols={1: SQUARE})])
    times = (450, 550, 750, 1100, 1550)
    frames = []
    for look in (style, replace(style, scanline_enabled=False)):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        frames.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    reference, bare = frames
    assert any(np.count_nonzero(a != b) > 100 for a, b in zip(reference, bare, strict=True))
    ir = ir_for(binary, (track, style))
    if case == 'inline_guide':
        assert 'p07_scanline_static_cells' in ir['required_features']
        guide = ir['skia_layout']['lines'][0]['cells'][1]
        left, _, right, _ = guide['metrics']['ink']
        middle = slice(round(guide['origin_x'] + left) + 1, round(guide['origin_x'] + right) - 1)
        assert any(np.count_nonzero(a[:, middle] != b[:, middle]) > 100
                   for a, b in zip(reference, bare, strict=True))
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, reference, gpu, raster, ('rtl_scanline', case))


@pytest.mark.parametrize('mutation', ['reverse'])
def test_forged_scanline_ir_keeps_previous_scene(binary, project, mutation):
    ir = ir_for(binary, scanline_source(project))
    bad = copy.deepcopy(ir)
    if mutation == 'feature': bad['required_features'].remove('p07_scanline_band')
    elif mutation == 'schema': del bad['skia_layout']['scanline_band_schema']
    elif mutation == 'legacy_mode':
        bad['style']['scanline_mode'] = 'brighten'
        bad['skia_layout']['scanline_band_schema'] = 2
    elif mutation == 'legacy_glow':
        bad['style']['scanline_glow_px'] = 4
        bad['skia_layout']['scanline_band_schema'] = 1
    elif mutation == 'shape': bad['style']['scanline_shape'] = 'flame'
    elif mutation in {'legacy_utopia', 'utopia_zoom'}:
        bad = ir_for(binary, scanline_source(project, 'utopia'))
        if mutation == 'legacy_utopia':
            bad['skia_layout']['scanline_band_schema'] = 4
        else:
            bad['track']['lines'][0]['zoom_pulse'] = True
    elif mutation == 'reverse':
        bad['track']['lines'][0]['wipe_reverse'] = True
        bad['required_features'].append('p05_reverse_wipe')
        bad['skia_layout']['reverse_wipe_schema'] = 1
    else: bad['skia_layout']['scanline_band_schema'] = mutation
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        before, _ = collect(process, [750])
        with pytest.raises(NativeRendererError):
            configure(process, bad)
        after, _ = collect(process, [750], generation=2)
    assert band_mask(before[0]).any() and np.array_equal(before[0], after[0])


@pytest.mark.parametrize('kind', ['plain', 'shared', 'outlines', 'char_fade',
                                  'utopia', 'utopia_pause', 'utopia_outlines', 'utopia_glow'])
def test_gpu_and_raster_draw_the_same_band_under_out_of_order_seek(binary, project, kind):
    ir = ir_for(binary, scanline_source(project, kind), dpr=1.5)
    times = [*TIMES, 750, 300, 1600]
    results = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, times)
        for t, frame in zip(times[-3:], frames[-3:]):
            assert np.array_equal(frame, frames[TIMES.index(t)]), (target, t)
        results.append(frames[:len(TIMES)])
    for t, a, b in zip(TIMES, *results):
        ma, mb = band_mask(a), band_mask(b)
        assert ma.any() == mb.any(), (kind, t)
        if ma.any():
            xa, xb = np.where(ma.any(axis=0))[0], np.where(mb.any(axis=0))[0]
            assert abs(xa.min()-xb.min()) <= 1 and abs(xa.max()-xb.max()) <= 1, (kind, t, xa, xb)
        delta = abs(premultiplied(a) - premultiplied(b))
        assert delta.mean() < .15 and np.mean(delta.max(axis=-1) > 16) < .003, (kind, t)


@pytest.mark.parametrize('kind,dpr', [('plain', 1), ('plain', 1.5), ('pause', 1), ('zero', 1.5), ('shared', 1),
                                      ('narrow', 1.5), ('outlines', 1.5), ('char_fade', 1), ('fade', 1.5),
                                      ('motion', 1.5), ('reverse', 1.5),
                                      ('utopia', 1), ('utopia', 1.5), ('utopia_pause', 1), ('utopia_zero', 1.5),
                                      ('utopia_narrow', 1.5), ('utopia_outlines', 1.5)])
def test_band_matches_gpu_raster(binary, project, kind, dpr):
    """Original 1px ink, sung-front and band-edge budgets between Skia GPU and Raster."""
    from skia_reference import render_raster_reference
    track, style = scanline_source(project, kind)
    # At DPR 1 a posed glyph can enter and leave the opaque-band mask
    # between the clock-boundary samples. Keep those samples and inspect
    # the interior of each wipe at uniform intervals as well.
    times = sorted(set(TIMES) | set(range(250, 1800, 50))) if dpr == 1 and kind.startswith('utopia') else TIMES
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(times), force_warp=False, track=track,
                                   width=640, height=360, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(round(360*dpr), round(640*dpr), 4) for p in raw]
    with SkiaRendererProcess(binary, selection=selection('gpu')) as process:
        configure(process, ir_for(binary, (track, style), dpr=dpr))
        frames, _ = collect(process, times)
    sung = lambda p: (p[..., 1].astype(float) * p[..., 3] / 255**2).sum()
    full_a, full_b = sung(refs[-1]), sung(frames[-1])
    banded = []
    for t, a, b in zip(times, refs, frames, strict=True):
        if a[..., 3].max() == 0 or b[..., 3].max() == 0:
            assert a[..., 3].max() == b[..., 3].max() == 0, (kind, t)
            continue
        def bounds(frame):
            ys, xs = np.where(frame[..., 3] > 127)
            return np.array([xs.min(), ys.min(), xs.max(), ys.max()])
        aa, bb = bounds(a), bounds(b)
        assert abs(aa-bb).max() <= 1, (kind, t, 'ink', aa, bb)
        height = aa[3] - aa[1] + 1
        width = (full_a + full_b) / (2 * height)
        assert abs(sung(a)/full_a - sung(b)/full_b) * width <= 1, (kind, t, 'front')
        ma, mb = band_mask(a), band_mask(b)
        assert ma.any() == mb.any(), (kind, t, 'band presence')
        if ma.any():
            banded.append(t)
            xa, xb = np.where(ma.any(axis=0))[0], np.where(mb.any(axis=0))[0]
            assert abs(xa.min()-xb.min()) <= 1 and abs(xa.max()-xb.max()) <= 1, (kind, t, 'band', xa, xb)
            assert abs(band_mass(a) - band_mass(b)) / height <= 1, (kind, t, 'band mass')
    if kind == 'utopia_pause':
        assert len(banded) >= 5 and not any(400 < t < 600 for t in banded), (kind, banded)
    else:
        assert len(banded) >= 8, (kind, banded)


FEATHER_TIMES = [199, 230, 300, 399, 400, 500, 599, 600, 750, 900, 1100, 1600, 1800, 2200]


def feather_coverage(frame):
    return frame[..., :3].min(axis=-1).astype(float) * frame[..., 3] / 255**2


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_feather_falls_off_inside_ink_and_clamps_to_half_width(binary, project, target, tmp_path):
    track, style = scanline_source(project, 'pause')
    inputs = [replace(style, scanline_glow_px=glow) for glow in (0, 15, 200)]
    raw, normal, cap = [ir_for(binary, (track, variant)) for variant in inputs]
    legacy = copy.deepcopy(raw)
    legacy['skia_layout']['scanline_band_schema'] = 1
    times = [199, 300, 500, 750, 1800, 300]
    clips = []
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for generation, ir in enumerate((raw, normal, cap, legacy), start=1):
            configure(process, ir)
            frames, _ = collect(process, times, generation=generation)
            assert np.array_equal(frames[1], frames[-1])
            clips.append(frames)
    assert np.array_equal(clips[0], clips[3])
    assert np.array_equal(clips[1], clips[2])
    for time, hard, soft in zip(times, *clips[:2], strict=True):
        if time in (199, 500, 1800):
            assert np.array_equal(hard, soft)
            continue
        sharp, feathered = feather_coverage(hard), feather_coverage(soft)
        assert (feathered > .8).any()
        assert np.count_nonzero((sharp > .99) & (feathered > .02) & (feathered < .8)) >= 10
        assert not ((feathered > .01) & (hard[..., 3] == 0)).any()
        assert feathered.sum() < sharp.sum() * .75
    if target == 'gpu':
        (tmp_path / 'scanline-feather-layout.json').write_text(json.dumps({
            'schema': normal['skia_layout']['scanline_band_schema'],
            'line': normal['skia_layout']['lines'][0],
            'width': normal['style']['scanline_width_px'],
            'softness': normal['style']['scanline_glow_px'],
        }, sort_keys=True), encoding='utf-8')


def assert_feather_profile(reference, candidate, bare_reference, bare_candidate, sample):
    # Strip the static text colors and antialiased outline intersections.
    a = np.maximum(feather_coverage(reference) - feather_coverage(bare_reference), 0)
    b = np.maximum(feather_coverage(candidate) - feather_coverage(bare_candidate), 0)
    ma, mb = a > .2, b > .2
    assert ma.any() == mb.any(), (sample, 'band presence')
    if not ma.any():
        return
    xa, xb = np.where(ma.any(axis=0))[0], np.where(mb.any(axis=0))[0]
    assert abs(xa.min() - xb.min()) <= 1 and abs(xa.max() - xb.max()) <= 1, (sample, 'band edges')
    height = max(np.count_nonzero((ma | mb).any(axis=1)), 1)
    lo, hi = max(0, min(xa.min(), xb.min()) - 3), min(a.shape[1], max(xa.max(), xb.max()) + 4)
    ca, cb = a[:, lo:hi].sum(axis=0), b[:, lo:hi].sum(axis=0)
    assert abs(ca.sum() - cb.sum()) / height <= 1, (sample, 'feather coverage')
    # The D2D bitmap sampler can choose the neighboring texel at a half-pixel
    # tie. Check location above and compare the shape at that allowed shift.
    ca = np.pad(ca, 1)
    cb = np.pad(cb, 2)
    shape = min(abs(ca - cb[shift:shift + len(ca)]).sum() for shift in range(3)) / height
    assert shape <= 1, (sample, 'feather profile', shape)
    delta = abs(premultiplied(reference) - premultiplied(candidate))
    assert delta.mean() < .15, (sample, 'RGBA', delta.mean())


RUBY_BAND_TIMES = [299, 450, 550, 899, 1100, 1400, 1550, 1900, 2100, 2300]
SCANLINE_MOTIONS = [
    ('band', 'slide_in', 'slide_out'), ('band', 'rise', 'rise'), ('band', 'fade', 'fade'),
    ('flame', 'slide_in', 'slide_out'), ('bubble', 'rise', 'rise'), ('animated', 'fade', 'fade'),
]
SCANLINE_MOTION_CASES = [
    (shape, entry, leave, 'utopia', 'color') for shape, entry, leave in SCANLINE_MOTIONS
] + [
    (shape, entry, leave, 'none', mode) for shape, entry, leave in SCANLINE_MOTIONS if shape == 'band'
    for mode in ('color', 'brighten', 'follow_before', 'follow_after')
] + [
    (shape, entry, leave, 'none', 'color') for shape, entry, leave in SCANLINE_MOTIONS if shape != 'band'
]
SHAPED_SCANLINE_SINGING = [('flame', 'note'), ('bubble', 'flame'), ('animated', 'lightning')]


def ruby_band_source(reading, softness, utopia=False):
    track, style = upper_source(reading, 2)
    style = replace(band(style, 42), scanline_glow_px=softness, ruby_interval_px=9)
    return track, replace(style, karaoke_anim='utopia') if utopia else style


def role_singing_scanline_source(reading, project, zoom):
    track, style = scanline_source(project) if zoom else ruby_band_source(reading, 6, True)
    source = SubtitleStyleScheme(karaoke_colors=colors('#AA2240', '#20C0EE'))
    return track, replace(style, scanline_mode='role', scanline_role_name='highlight',
                          custom_style_schemes={'highlight': source}, karaoke_anim='zoom_pulse' if zoom else 'utopia')


def utopia_entry_scanline_source(project):
    track, style = scanline_source(project)
    return track, replace(style, karaoke_anim='utopia', entry_anim='utopia', entry_lead_ms=600, scanline_glow_px=4)


def test_utopia_entry_scanline_keeps_scene_after_missing_capability(binary, project):
    ir = ir_for(binary, utopia_entry_scanline_source(project))
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [350, 620, 1100])
        replay, _ = collect(process, [1100, 620, 350], generation=2)
    assert all(frame.any() for frame in frames) and np.array_equal(frames, replay[::-1])


def test_utopia_entry_scanline_matches_gpu_raster(binary, project):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = utopia_entry_scanline_source(project)
    times = (275, 335, 399, 451, 521, 620, 750, 1100)
    references = []
    for look in (style, replace(style, scanline_enabled=False)):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        references.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    reference, bare = references
    assert any(np.count_nonzero(a != b) > 100 for a, b in zip(reference[:5], bare[:5], strict=True))
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    assert_glow_parity(times, reference, gpu, raster, 'utopia_entry_scanline', check_p00_edges=True)


def test_role_singing_scanline_requires_its_capability(binary, reading, project):
    ir = upper_ir(binary, role_singing_scanline_source(reading, project, False), 1)
    times = [550, 1100]
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
        replay, _ = collect(process, times[::-1], generation=2)
    assert all(frame.any() for frame in frames) and np.array_equal(frames, replay[::-1])


@pytest.mark.parametrize('zoom', [False, True], ids=['utopia_with_ruby', 'zoom_pulse'])
def test_role_singing_scanline_matches_gpu_raster(binary, reading, project, zoom):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = role_singing_scanline_source(reading, project, zoom)
    times = (450, 550, 750, 899, 1100, 1550)
    refs = []
    for look in (style, replace(style, scanline_enabled=False)):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    reference, control = refs
    assert any(np.count_nonzero(a != b) > 100 for a, b in zip(reference, control, strict=True))
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)) if zoom else upper_ir(binary, (track, style), 1), times)
    assert_glow_parity(times, reference, gpu, raster, 'role_singing_scanline', check_p00_edges=True)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('shape,entry,leave,karaoke,mode', [*SCANLINE_MOTION_CASES,
                         ('glow_band', 'fade', 'fade', 'none', 'color')])
def test_upper_ruby_scanline_follows_line_animation_and_wipe(binary, reading, target, shape, entry, leave,
                                                            karaoke, mode):
    with_glow = shape == 'glow_band'
    if with_glow:
        track, style = glow_band_source(reading, 'inherited')
        shape = 'band'
    else:
        track, style = ruby_band_source(reading, 10, karaoke == 'utopia')
    track = replace(track, lines=[replace(track.lines[0], display_end_override_ms=2200)])
    style = replace(style, entry_anim=entry, exit_anim=leave, entry_lead_ms=600, exit_fade_ms=600,
                    scanline_mode=mode)
    if shape == 'animated':
        style = replace(style, scanline_shape='image', scanline_image_band_enabled=False,
                        scanline_image_path=str(Path(__file__).with_name('data') / 'guide_anim_3frames.gif'))
    else:
        style = replace(style, scanline_shape=shape)
    ir = upper_ir(binary, (track, style), 1)
    alternate = (replace(style, scanline_color='#FF205BFF') if with_glow
                 else replace(style, scanline_enabled=False))
    alternate_ir = upper_ir(binary, (track, alternate), 1)
    motion_feature = ('p07_scanline_unscaled_line_animation' if karaoke == 'none' else 'p07_scanline_line_animation')
    feature = motion_feature if shape == 'band' else 'p07_scanline_shape_line_animation'
    assert {motion_feature, feature} <= set(ir['required_features'])
    assert ir['skia_layout']['lines'] == alternate_ir['skia_layout']['lines']
    times = [0, 450, 550, 1100, 1880, 2050, 2200]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [*times, 550])
        replay, _ = collect(process, [1880], generation=2)
        configure(process, alternate_ir)
        plain, _ = collect(process, times, generation=3)
    assert np.array_equal(frames[2], frames[-1]) and np.array_equal(frames[4], replay[0])
    assert not frames[0].any() and not frames[-2].any()
    assert all(not np.array_equal(frames[i], plain[i]) for i in (2, 4))


@pytest.mark.parametrize('shape,entry,leave,karaoke,mode,dpr', [(*case, 1) for case in SCANLINE_MOTION_CASES] + [
    ('band', 'fade', 'fade', 'none', 'color', 1.5),
    ('band', 'rise', 'rise', 'none', 'brighten', 1.5),
    ('band', 'slide_in', 'slide_out', 'none', 'follow_after', 1.5),
    ('flame', 'slide_in', 'slide_out', 'none', 'color', 1.5),
    ('bubble', 'rise', 'rise', 'none', 'color', 1.5),
    ('animated', 'fade', 'fade', 'none', 'color', 1.5),
])
def test_upper_ruby_scanline_line_animation_matches_actual_gpu(binary, application, tmp_path, shape, entry, leave,
                                                               karaoke, mode, dpr):
    from scripts.subtitle_gpu_baseline.cases import build_cases
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    base = next(c for c in build_cases(tmp_path) if c.case_id == f'scanline_{shape}')
    line = replace(base.track.lines[0], display_start_override_ms=950, display_end_override_ms=4650)
    style = replace(base.style, entry_anim=entry, exit_anim=leave, scanline_mode=mode,
                    karaoke_anim='utopia_scanline' if karaoke == 'utopia' else 'scanline')
    case = replace(base, case_id=f'scanline_{shape}_{mode}_{karaoke}_{entry}',
                   track=replace(base.track, lines=[line]), style=style)
    times = (950, 1120, 1260, 1380, 1550, 2600, 4110, 4280, 4450, 4530, 4610, 4650)
    if karaoke == 'none':
        times = tuple(sorted((*times, 951, 957, 967, 986, 4614, 4633, 4643, 4649)))
    assert_ruby_transition_gpu_parity(binary, case, times, dpr=dpr)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('shape,singing', SHAPED_SCANLINE_SINGING)
def test_upper_ruby_shaped_scanline_and_singing_particles_keep_their_clocks(binary, reading, target, shape, singing):
    track, style = ruby_band_source(reading, 10, True)
    if shape == 'animated':
        image = Path(__file__).with_name('data') / 'guide_anim_3frames.gif'
        style = replace(style, scanline_shape='image', scanline_image_path=str(image))
    else:
        style = replace(style, scanline_shape=shape)
    style = replace(style, sing_fx=singing, fx_particle_count=24, fx_particle_speed_pct=200)
    ir = upper_ir(binary, (track, style), 1)
    plain = upper_ir(binary, (track, replace(style, sing_fx='none')), 1)
    feature = 'p07_shaped_scanline_singing_particles'
    assert feature in ir['required_features'] and feature not in plain['required_features']
    assert ir['skia_layout']['sing_twinkle_schema'] == 13
    bursts = ir['track']['lines'][0]['fx_bursts']
    assert singing in {b['kind'] for b in bursts} and all(b['kind'] != 'scanline' for b in bursts)
    assert any(not b['front'] for b in bursts) == (singing != 'note')
    burst_samples = {b['start_ms'] + (b['end_ms'] - b['start_ms']) // fraction
                     for b in bursts if b['kind'] == singing for fraction in (2, 4, 8)}
    times = sorted({199, 450, 550, 899, 1100, 1550, 1900, 2100, 2300} | burst_samples)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [*times, 550])
        replay, _ = collect(process, [1550], generation=2)
        configure(process, plain)
        without_particles, _ = collect(process, times, generation=3)
    assert np.array_equal(frames[times.index(550)], frames[-1])
    assert np.array_equal(frames[times.index(1550)], replay[0])
    assert np.array_equal(frames[times.index(199)], without_particles[times.index(199)])
    assert sum(not np.array_equal(a, b) for a, b in zip(frames[:-1], without_particles, strict=True)) >= 3


@pytest.mark.parametrize('shape,singing', SHAPED_SCANLINE_SINGING)
def test_upper_ruby_shaped_scanline_and_singing_particles_match_actual_gpu(binary, application, tmp_path, shape, singing):
    from scripts.subtitle_gpu_baseline.cases import build_cases
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    base = next(c for c in build_cases(tmp_path) if c.case_id == f'scanline_{shape}')
    case = replace(base, case_id=f'scanline_{shape}_sing_{singing}',
                   style=replace(base.style, sing_fx=singing, fx_particle_count=24, fx_particle_speed_pct=200))
    assert_ruby_transition_gpu_parity(binary, case, (1100, 1210, 1230, 1250, 1300, 1500, 1580,
                                                    1760, 1780, 1900, 2200, 2600, 3700, 4400, 4700))


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('speed,fx', [(50, 'flame'), (200, 'flame'), (200, 'twinkle')])
def test_upper_ruby_band_singing_and_scanline_particles_use_separate_speed(binary, reading, target, speed, fx):
    track, style = glow_band_source(reading, 'inherited', utopia=True) if fx == 'twinkle' else ruby_band_source(reading, 10, True)
    style = replace(style, sing_fx=fx, scanline_effect='star', fx_particle_speed_pct=speed,
                    fx_particle_count=24)
    ir = upper_ir(binary, (track, style), 1)
    scan_only = upper_ir(binary, (track, replace(style, sing_fx='none')), 1)
    no_particles = upper_ir(binary, (track, replace(style, sing_fx='none', scanline_effect='none')), 1)
    feature = 'p07_ruby_band_singing_particles'
    assert {feature, 'p07_ruby_scanline_particles'} <= set(ir['required_features'])
    bursts = ir['track']['lines'][0]['fx_bursts']
    scan = [b for b in bursts if b['kind'] == 'scanline']
    singing = [b for b in bursts if b['kind'] != 'scanline']
    assert scan and singing and all(b['emit_ms'] > 0 and b.get('time_scale', 1) == 1 for b in scan)
    expected = {'flame', 'flame_glow'} if fx == 'flame' else {'twinkle'}
    assert expected <= {b['kind'] for b in singing}
    assert all(b.get('emit_ms', 0) == 0 and b.get('time_scale', 1) != 1 for b in singing)
    times = [299, 340, 450, 550, 899, 1100, 1450, 1550, 1900, 2100, 2250, 2400]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [*times, 340])
        replay, _ = collect(process, [1550], generation=2)
        configure(process, scan_only)
        only_scan, _ = collect(process, times, generation=3)
        configure(process, no_particles)
        neither, _ = collect(process, times, generation=4)
    assert np.array_equal(frames[times.index(340)], frames[-1])
    assert np.array_equal(frames[times.index(1550)], replay[0])
    assert any(not np.array_equal(a, b) for a, b in zip(frames[:-1], only_scan, strict=True))
    assert any(not np.array_equal(a, b) for a, b in zip(only_scan, neither, strict=True))


@pytest.mark.parametrize('speed', [50, 200])
def test_upper_ruby_band_singing_and_scanline_particles_match_actual_gpu(binary, application, tmp_path, speed):
    from scripts.subtitle_gpu_baseline.cases import build_cases
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    base = next(c for c in build_cases(tmp_path) if c.case_id == f'particles_speed_{speed}')
    case = replace(base, case_id=f'particles_speed_{speed}_singing_and_scanline',
                   style=replace(base.style, entry_anim='none', exit_anim='none'))
    times = tuple(sorted({*base.timestamps_ms, 1210, 1275, 1580, 1760, 1900, 3700, 4400, 4700}))
    assert_ruby_transition_gpu_parity(binary, case, times)


@pytest.mark.parametrize('gradient', [False, True], ids=['solid', 'vertical-gradient'])
def test_faded_scanline_with_singing_particles_preserves_clocks(binary, reading, gradient):
    track, style = glow_band_source(reading, 'inherited', utopia=True)
    style = replace(style, scanline_mode='default', sing_fx='twinkle', scanline_effect='none',
                    entry_anim='fade', exit_anim='fade', entry_lead_ms=600, exit_fade_ms=600)
    ir = upper_ir(binary, (track, style), 1)
    feature = 'p07_faded_scanline_singing_particles'
    assert feature in ir['required_features']
    static = upper_ir(binary, (track, replace(style, entry_anim='none', exit_anim='none')), 1)
    assert ir['track']['lines'][0]['fx_bursts'] == static['track']['lines'][0]['fx_bursts']
    required = [feature]
    if gradient:
        colors = style.karaoke_colors
        paint = PaintFill(mode='gradient_vertical', start_color='#FFEBAA55', end_color='#FF4080F0')
        style = replace(style, karaoke_colors=replace(colors, before=replace(colors.before, text=paint)),
                        ruby_colors_follow_main=True, fx_particle_color_mode='follow_before',
                        fx_particle_color_layers='decor')
        painted = upper_ir(binary, (track, style), 1)
        def without_paint(bursts):
            return [{key: value for key, value in burst.items() if key not in {'color_id', 'paint_id'}}
                    for burst in bursts]

        assert without_paint(painted['track']['lines'][0]['fx_bursts']) == without_paint(ir['track']['lines'][0]['fx_bursts'])
        ir = painted
        required.extend(('p06_faded_scanline_gradient_fill', 'p07_faded_scanline_particle_paint'))
        assert set(required) <= set(ir['required_features'])
    times = [340, 550, 1550, 2050]
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
        replay, _ = collect(process, times[::-1], generation=2)
    assert frames[1].any() and not np.array_equal(frames[1], frames[2])
    assert all(np.array_equal(a, b) for a, b in zip(frames, replay[::-1], strict=True))


def test_faded_scanline_with_gradient_volume_on_a_track_without_ruby(binary, reading):
    track, style = glow_band_source(reading, 'inherited', utopia=True)
    line = replace(track.lines[0], display_end_override_ms=2800)
    track = replace(track, lines=[line])
    side = replace(track, lines=[replace(line, layout_index=1)], rubies=[],
                   meta=replace(track.meta, offset_ms=2200))
    palette = style.karaoke_colors
    ramp = PaintFill(mode='gradient_vertical', start_color='#FF0040FF', end_color='#FFFF00FF')
    style = replace(style, karaoke_colors=replace(palette, before=replace(palette.before, text=ramp),
                                                 after=replace(palette.after, text=ramp)),
                    scanline_mode='default', sing_fx='heart', scanline_effect='none',
                    entry_anim='fade', exit_anim='fade', entry_lead_ms=600, exit_fade_ms=600,
                    line_y_position='bottom',
                    layouts=[LyricsLayout(layout_id='top', line_y_position='top', line_y_margin_px=75)],
                    volume_enabled=True, volume_appearance_mode='auto', volume_size=44,
                    volume_duration_ms=1200, volume_flash_times=0)
    ir = ir_for(binary, (track, style), extra_tracks=[side])
    extra, = ir['skia_extra_sources']
    required = {'p07_faded_scanline_singing_particles', 'p06_faded_scanline_gradient_fill', 'p08_volume_signal'}
    assert required <= set(extra['required_features'])
    assert 'p07_ruby_band_singing_particles' not in extra['required_features']
    extra_line, = extra['skia_layout']['lines']
    x, _ = extra_line['volume_signal_anchor']
    times = [550, 2350, 2550, 2850, 2350]
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
        # Hearts above the main track's ruby can cross the midline before the side track enters.
        configure(process, ir_for(binary, (track, style)))
        main_only, _ = collect(process, times[:1], generation=2)
    assert frames[0][180:, :, 3].any()
    assert np.array_equal(frames[0], main_only[0])
    assert np.array_equal(frames[1], frames[-1])
    assert not np.array_equal(frames[2][:180], frames[3][:180])
    # Inspect the left-of-text bars on the secondary track during the line's fade-in.
    bars = frames[1][:180, :int(x - 4)]
    fill = bars[(bars[..., 2] > 250) & (bars[..., 3] > 15)]
    assert len(np.unique(fill[:, 0])) >= 5
    assert 15 < fill[:, 3].max() < 200


def test_faded_scanline_brightens_gradient_outline_and_keeps_its_clock(binary, reading):
    track, style = glow_band_source(reading, 'inherited', utopia=True)
    palette = style.karaoke_colors
    ruby = style.ruby_karaoke_colors
    ramp = PaintFill(mode='gradient_vertical', start_color='#FF0C8A34', end_color='#FFB08024')
    style = replace(style, karaoke_colors=replace(palette, before=replace(palette.before, stroke=ramp)),
                    ruby_karaoke_colors=replace(ruby, before=replace(ruby.before, stroke=ramp)),
                    scanline_mode='brighten', scanline_brightness_pct=85,
                    entry_anim='fade', exit_anim='fade', entry_lead_ms=600, exit_fade_ms=600)
    ir = upper_ir(binary, (track, style), 1)
    feature = 'p06_faded_scanline_palette_gradient'
    assert {feature, 'p06_ruby_outline_gradient', 'p07_ruby_scanline'} <= set(ir['required_features'])
    disabled = upper_ir(binary, (track, replace(style, scanline_brightness_pct=0)), 1)
    assert ir['skia_layout']['lines'] == disabled['skia_layout']['lines']
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        active, _ = collect(process, [550, 1000, 550])
        configure(process, disabled)
        plain, _ = collect(process, [550, 1000], generation=2)
    assert np.array_equal(active[0], active[-1])
    assert all(np.count_nonzero(a != b) > 100 for a, b in zip(active[:2], plain, strict=True))


@pytest.mark.parametrize('gradient', [False, True], ids=['solid', 'painted-particles'])
def test_faded_scanline_with_singing_particles_matches_actual_gpu(binary, application, tmp_path, gradient):
    from scripts.subtitle_gpu_baseline.cases import build_cases
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    case = next(c for c in build_cases(tmp_path) if c.case_id == 'scanline_band')
    line = replace(case.track.lines[0], display_start_override_ms=950, display_end_override_ms=4650)
    style = replace(case.style, entry_anim='fade', exit_anim='fade', scanline_mode='default',
                    scanline_effect='none', sing_fx='twinkle')
    if gradient:
        colors = style.karaoke_colors
        paint = PaintFill(mode='gradient_vertical', start_color='#FFEBAA55', end_color='#FF4080F0')
        style = replace(style, karaoke_colors=replace(colors, before=replace(colors.before, text=paint)),
                        ruby_colors_follow_main=True, fx_particle_color_mode='follow_before',
                        fx_particle_color_layers='decor', fx_particle_count=24)
        ir = upper_ir(binary, (case.track, style), 1)
        assert 'p07_faded_scanline_particle_paint' in ir['required_features']
    case = replace(case, case_id='scanline_faded_singing_particles', track=replace(case.track, lines=[line]), style=style)
    assert_ruby_transition_gpu_parity(binary, case, (951, 1120, 1260, 1380, 1550, 2600, 4110, 4450, 4530, 4610, 4649))


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('utopia', [False, True])
def test_upper_ruby_band_keeps_own_clock_and_seek(binary, reading, target, utopia, tmp_path):
    track, style = ruby_band_source(reading, 10, utopia)
    ir = upper_ir(binary, (track, style), 1)
    plain = upper_ir(binary, (track, replace(style, scanline_enabled=False)), 1)
    assert 'p07_ruby_scanline' in ir['required_features']
    assert ir['skia_layout']['scanline_band_schema'] == (5 if utopia else 3)
    assert ir['skia_layout']['lines'] == plain['skia_layout']['lines']
    bad = copy.deepcopy(ir)
    bad['required_features'].remove('p07_ruby_scanline')
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [*RUBY_BAND_TIMES, 550])
        with pytest.raises(NativeRendererError):
            configure(process, bad)
        replay, _ = collect(process, [550], generation=2)
        configure(process, plain)
        baseline, _ = collect(process, RUBY_BAND_TIMES, generation=3)
    assert np.array_equal(frames[2], frames[-1]) and np.array_equal(frames[2], replay[0])
    reading_y = bands(baseline[0])[1][1] - 2
    ink = [not np.array_equal(a[:reading_y], b[:reading_y]) for a, b in zip(frames[:-1], baseline, strict=True)]
    assert ink[2] and ink[7] and not (ink[0] or ink[4] or ink[-1])
    if target == 'gpu':
        filename = 'ruby-utopia-scanline-layout.json' if utopia else 'ruby-scanline-layout.json'
        (tmp_path / filename).write_text(json.dumps({
            'features': ir['required_features'], 'line': ir['skia_layout']['lines'][0], 'banded': ink,
        }, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_upper_ruby_scanline_particles_keep_clocks_and_seek(binary, reading, target, tmp_path):
    track, style = ruby_band_source(reading, 10, utopia=True)
    plain = upper_ir(binary, (track, style), 1.5)
    style = replace(style, scanline_effect='star', scanline_effect_speed_pct=-250)
    ir = upper_ir(binary, (track, style), 1.5)
    profile = 'p07_ruby_scanline_particles'
    assert profile in ir['required_features']
    final, = ir['skia_layout']['lines']
    source, = ir['track']['lines']
    assert final['ruby_groups'] == plain['skia_layout']['lines'][0]['ruby_groups']
    assert source['resolved_intervals'] == plain['track']['lines'][0]['resolved_intervals']
    bursts = source['fx_bursts']
    assert bursts and all(b['kind'] == 'scanline' and b['sprite'] == 'star4' and b['emit_ms'] > 0
                          and 'time_scale' not in b for b in bursts)
    times = [299, 550, 1100, 1900, 2300]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [*times, 550])
        again, _ = collect(process, [550], generation=2)
        configure(process, plain)
        baseline, _ = collect(process, times, generation=3)
    assert np.array_equal(frames[0], baseline[0])
    assert not np.array_equal(frames[1], baseline[1])
    assert np.array_equal(frames[1], frames[-1]) and np.array_equal(frames[1], again[0])
    if target == 'gpu':
        (tmp_path / 'ruby-scanline-particles-layout.json').write_text(json.dumps({
            'features': ir['required_features'], 'groups': final['ruby_groups'], 'bursts': bursts,
        }, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('softness,dpr,utopia', [(0, 1, False), (10, 1, False), (10, 1.5, False),
                                                 (0, 1, True), (0, 1.5, True), (10, 1.5, True)])
def test_upper_ruby_band_matches_gpu_raster(binary, reading, softness, dpr, utopia):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia

    track, style = ruby_band_source(reading, softness, utopia)
    bare = replace(style, scanline_enabled=False)
    expected, expected_bare = [], []
    for look, output in ((style, expected), (bare, expected_bare)):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, tuple(RUBY_BAND_TIMES), force_warp=False, track=track,
                width=640, height=360, dpr=dpr, realization_enabled=False)
        output.extend(np.frombuffer(p, np.uint8).reshape(round(360*dpr), round(640*dpr), 4) for p in raw)
    gpu, raster = render_skia(binary, upper_ir(binary, (track, style), dpr), RUBY_BAND_TIMES)
    gpu_bare, raster_bare = render_skia(binary, upper_ir(binary, (track, bare), dpr), RUBY_BAND_TIMES)
    reading_y = bands(expected_bare[0])[1][1] - 2
    for time, ref, ref_bare, first, first_bare, second, second_bare in zip(
            RUBY_BAND_TIMES, expected, expected_bare, gpu, gpu_bare, raster, raster_bare, strict=True):
        top = slice(0, reading_y)
        assert_feather_profile(ref[top], first[top], ref_bare[top], first_bare[top],
                               ('reference', time, softness, dpr, utopia))
        assert_feather_profile(first[top], second[top], first_bare[top], second_bare[top],
                               ('Raster', time, softness, dpr, utopia))


def test_feather_gpu_and_raster_match_under_repeated_seek(binary, project):
    track, style = scanline_source(project, 'outlines')
    ir = ir_for(binary, (track, replace(style, scanline_glow_px=15)), dpr=1.5)
    bare_ir = ir_for(binary, (track, replace(style, scanline_enabled=False)), dpr=1.5)
    times = [*reversed(FEATHER_TIMES), 300, 1600, 300]
    results, controls = [], []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, times)
            configure(process, bare_ir)
            bare, _ = collect(process, times, generation=2)
        assert np.array_equal(frames[-3], frames[-1])
        results.append(frames)
        controls.append(bare)
    for time, gpu, raster, bare_gpu, bare_raster in zip(times, *results, *controls, strict=True):
        assert_feather_profile(gpu, raster, bare_gpu, bare_raster, time)


@pytest.mark.parametrize('kind,glow,dpr', [('plain', 8, 1), ('plain', 15, 1.5), ('pause', 40, 1.5),
                                         ('outlines', 8, 1.5), ('char_fade', 8, 1), ('motion', 8, 1.5), ('reverse', 8, 1.5)])
def test_feather_profile_matches_gpu_raster(binary, project, kind, glow, dpr):
    from skia_reference import render_raster_reference

    track, style = scanline_source(project, kind)
    style = replace(style, scanline_glow_px=glow)
    bare = replace(style, scanline_enabled=False)
    refs, controls = [], []
    for look in (style, bare):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, tuple(FEATHER_TIMES), force_warp=False,
                                       track=track, width=640, height=360, dpr=dpr, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(round(360*dpr), round(640*dpr), 4) for frame in raw])
    with SkiaRendererProcess(binary, selection=selection('gpu')) as process:
        for generation, look in enumerate((style, bare), start=1):
            configure(process, ir_for(binary, (track, look), dpr=dpr))
            frames, _ = collect(process, FEATHER_TIMES, generation=generation)
            controls.append(frames)
    for time, a, bare_a, b, bare_b in zip(FEATHER_TIMES, *refs, *controls, strict=True):
        assert_feather_profile(a, b, bare_a, bare_b, (kind, glow, dpr, time))


PAINT_TIMES = [199, 300, 500, 750, 1100, 1600, 1800, 2200]


def paint_band(project, mode, kind='plain', softness=0, brightness=50):
    track, style = scanline_source(project, kind)
    palette = colors('#401020', '#103060')
    if kind == 'tiny':
        style = replace(style, scanline_width_px=2)
    if kind == 'outlines':
        palette = replace(style.karaoke_colors,
                          before=replace(style.karaoke_colors.before, text=palette.before.text),
                          after=replace(style.karaoke_colors.after, text=palette.after.text))
    return track, replace(
        style, scanline_mode=mode, scanline_glow_px=softness, scanline_brightness_pct=brightness,
        scanline_role_name='spotlight',
        custom_style_schemes={'spotlight': SubtitleStyleScheme(karaoke_colors=colors('#224412', '#DEBB83'))},
        karaoke_colors=palette,
    )


def test_brighten_zero_disables_the_glyph_band_and_keeps_the_flame(binary, project):
    track, style = paint_band(project, 'brighten', brightness=0)
    ir = ir_for(binary, (track, replace(style, scanline_shape='flame')))
    band_ir = ir_for(binary, (track, style))
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        active, _ = collect(process, [750])
        replay, _ = collect(process, [750], generation=2)
        configure(process, band_ir)
        default, _ = collect(process, [750], generation=3)
    assert np.array_equal(active, replay)
    assert np.count_nonzero((active[0][..., 3] > 16) & (default[0][..., 3] == 0)) > 100


def test_annotated_flame_scanline_follows_text_palette_on_gpu_raster(binary, reading):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = reading
    base = replace(band(style, 26), scanline_mode='brighten', scanline_brightness_pct=50)
    flame = replace(base, scanline_shape='flame')
    times = (450, 550, 899, 1100, 1400, 1900)
    references = []
    for look in (flame, base):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        references.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    expected, control = references
    assert any(np.count_nonzero((a[..., 3] > 16) & (b[..., 3] == 0)) > 100
               for a, b in zip(expected, control, strict=True))
    gpu, raster = glow_band_frames(binary, (track, flame), 1, times)
    assert_glow_parity(times, expected, gpu, raster, 'annotated_flame_palette')


@pytest.mark.parametrize('shape,mode,brightness', [
    ('flame', 'brighten', 0), ('flame', 'follow_after', 40), ('bubble', 'default', 50), ('bubble', 'role', 50),
])
def test_procedural_scanline_palette_matches_gpu_raster(binary, project, shape, mode, brightness):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, band_style = paint_band(project, mode, brightness=brightness)
    style = replace(band_style, scanline_shape=shape)
    times = (550, 750, 1100)
    reference = []
    for look in (style, band_style):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        reference.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    shaped, band = reference
    assert any(np.count_nonzero((a[..., 3] > 16) & (b[..., 3] == 0)) > 100
               for a, b in zip(shaped, band, strict=True))
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    assert_glow_parity(times, shaped, gpu, raster, (shape, mode, brightness))


@pytest.mark.parametrize('shape,mode', [('flame', 'color'), ('bubble', 'follow_after')])
def test_reverse_procedural_scanline_matches_gpu_raster(binary, project, shape, mode):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, band_style = reverse_band(*paint_band(project, mode))
    style = replace(band_style, scanline_shape=shape)
    times, dpr = (450, 550, 750, 1100, 1550), 3
    reference = []
    for look in (style, band_style):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, dpr=dpr, realization_enabled=False)
        reference.append([np.frombuffer(frame, np.uint8).reshape(360*dpr, 640*dpr, 4) for frame in raw])
    shaped, band_frames = reference
    assert any(np.count_nonzero((a[..., 3] > 16) & (b[..., 3] == 0)) > 100
               for a, b in zip(shaped, band_frames, strict=True))
    ir = ir_for(binary, (track, style), dpr=dpr)
    assert 'p07_scanline_shape' in ir['required_features']
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, shaped, gpu, raster, ('reverse_procedural_scanline', shape), check_p00_edges=True)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('mode,palette', [('follow_before', ((160, 40, 80),)),
                                         ('follow_after', ((29, 88, 176),)),
                                         ('brighten', ((160, 40, 80), (29, 88, 176))),
                                         ('role', ((222, 187, 131),))])
def test_plain_scanline_uses_the_authored_color_sides(binary, project, target, mode, palette, tmp_path):
    track, style = paint_band(project, mode)
    ir = ir_for(binary, (track, style))
    assert ir['skia_layout']['scanline_band_schema'] == 3
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [750, 1100, 750])
    assert np.array_equal(frames[0], frames[2])
    visible = frames[0][..., :3][frames[0][..., 3] == 255]
    for color in palette:
        assert np.count_nonzero((visible == color).all(axis=-1)) > 10, (mode, target, color)
    if target == 'gpu' and mode == 'brighten':
        (tmp_path / 'scanline-paint-layout.json').write_text(json.dumps({
            'schema': ir['skia_layout']['scanline_band_schema'],
            'line': ir['skia_layout']['lines'][0], 'mode': mode, 'brightness': ir['style']['scanline_brightness_pct'],
        }, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('kind', ['brightness_zero', 'tiny'])
def test_base_brighten_zero_and_narrow_band(binary, project, kind):
    track, style = paint_band(project, 'brighten', kind, brightness=0 if kind == 'brightness_zero' else 50)
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir_for(binary, (track, style)))
        bright, _ = collect(process, PAINT_TIMES)
        configure(process, ir_for(binary, (track, replace(style, scanline_enabled=False))))
        bare, _ = collect(process, PAINT_TIMES, generation=2)
    if kind == 'brightness_zero':
        assert np.array_equal(bright, bare)
    else:
        delta = [abs(premultiplied(a) - premultiplied(b)).max() for a, b in zip(bright, bare)]
        assert max(delta) > 20
        assert delta[0] == delta[-1] == 0


def gradient_role_band(project, mode, kind='plain'):
    track, style = paint_band(project, 'role', kind)
    role = style.custom_style_schemes['spotlight']
    gradient = PaintFill(mode=mode, start_color='#52EC36', end_color='#FF95B3')
    paint = replace(role.karaoke_colors, after=replace(role.karaoke_colors.after, text=gradient))
    return track, replace(style, custom_style_schemes={'spotlight': replace(role, karaoke_colors=paint)})


@pytest.mark.parametrize('mode', ['follow_before', 'follow_after', 'brighten'])
@pytest.mark.parametrize('scope', ['body', 'role', 'ruby'])
@pytest.mark.parametrize('gradient', ['gradient_vertical', 'gradient_horizontal', 'split_vertical'])
@pytest.mark.parametrize('singing', ['none', 'utopia'])
def test_follow_scanline_uses_active_gradient_not_dormant_solid(binary, reading, mode, scope, gradient, singing):
    track, style = reading
    gray = PaintFill(mode=gradient, color='#22C55E', start_color='#646367', end_color='#ACABB2',
                     gradient_stops=((0, '#646367'), (53.636, '#8E8C92'), (100, '#ACABB2')),
                     split_top_color='#646367', split_bottom_color='#ACABB2')
    after_gray = replace(gray, start_color='#ACABB2', end_color='#646367',
                         gradient_stops=((0, '#ACABB2'), (100, '#646367')),
                         split_top_color='#ACABB2', split_bottom_color='#646367')
    palette = colors('#FFFFFF', '#FFFFFF')
    palette = replace(palette,
                      before=replace(palette.before, text=gray, stroke=gray, stroke2=gray),
                      after=replace(palette.after, text=after_gray, stroke=after_gray, stroke2=after_gray))
    style = replace(band(style, 36), scanline_mode=mode, scanline_glow_px=8,
                    karaoke_colors=palette, ruby_karaoke_colors=palette, ruby_colors_follow_main=False,
                    stroke_width_px=5, stroke2_enabled=True, stroke2_width_px=3,
                    ruby_stroke_width_px=3, ruby_stroke2_enabled=True, ruby_stroke2_width_px=2,
                    entry_anim='fade', exit_anim='fade', karaoke_anim=singing)
    if scope != 'ruby':
        track = replace(track, rubies=[])
    if scope == 'role':
        track = replace(track, lines=[replace(track.lines[0], chars=[
            replace(char, role_label='gray') for char in track.lines[0].chars])])
        style = replace(style, custom_style_schemes={'gray': SubtitleStyleScheme(karaoke_colors=palette)})
    ir = upper_ir(binary, (track, style), 1)
    times = [450, 550, 1100, 1400, 1900]
    results = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, times)
            replay, _ = collect(process, times[::-1], generation=2)
        assert np.array_equal(frames, replay[::-1])
        for time, frame in zip(times, frames):
            visible = frame[..., 3] > 32
            assert visible.any()
            rgb = frame[visible, :3].astype(int)
            # Every active stop is near gray. The inactive green must never be drawn.
            assert (rgb[:, 1] - np.maximum(rgb[:, 0], rgb[:, 2])).max() <= 3, (target, time)
        results.append(frames)
    assert np.abs(premultiplied(np.array(results[0])) - premultiplied(np.array(results[1]))).mean() < .2
    from skia_reference import render_raster_reference
    from test_subtitle_skia_static_glow import assert_glow_parity

    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(times), force_warp=False, track=track,
                                   width=640, height=360, realization_enabled=False)
    reference = [np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw]
    assert_glow_parity(times, reference, *results, (mode, scope, gradient, singing))


def test_gradient_role_scanline_uses_role_paint_and_replays(binary, project):
    track, style = gradient_role_band(project, 'gradient_horizontal')
    ir = ir_for(binary, (track, style))
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        before, _ = collect(process, [750])
        after, _ = collect(process, [750], generation=2)
    assert np.array_equal(before, after)
    frame, = before
    green = (frame[..., 1] > 150) & (frame[..., 3] == 255)
    assert np.unique(frame[green, 0]).size > 3


@pytest.mark.parametrize('scenario', ['utopia', 'fade', 'motion', 'particles', 'ruby', 'ruby_utopia'])
@pytest.mark.parametrize('gradient', ['gradient_horizontal', 'gradient_vertical', 'split_vertical'])
def test_gradient_role_scanline_never_falls_back_to_dormant_solid(binary, reading, scenario, gradient):
    # The gradient's stored solid is white, as an editor-made gradient leaves it;
    # every composition must paint the gradient, never that dormant white.
    track, style = reading
    ramp = PaintFill(mode=gradient, color='#FFFFFF', start_color='#00C0FF', end_color='#FF00C0',
                     split_top_color='#00C0FF', split_bottom_color='#FF00C0')
    scheme = colors('#20A040', '#C020C0')
    scheme = replace(scheme, after=replace(scheme.after, text=ramp))
    palette = colors('#2040C0', '#E03030')
    style = replace(band(style, 36), scanline_mode='role', scanline_role_name='spot', karaoke_colors=palette,
                    ruby_karaoke_colors=palette, ruby_colors_follow_main=False,
                    custom_style_schemes={'spot': SubtitleStyleScheme(karaoke_colors=scheme)})
    if not scenario.startswith('ruby'):
        track = replace(track, rubies=[])
    if scenario.endswith('utopia'):
        style = replace(style, karaoke_anim='utopia')
    if scenario == 'fade':
        style = replace(style, entry_anim='fade', entry_lead_ms=200, exit_anim='fade', exit_fade_ms=400)
    if scenario == 'motion':
        style = replace(style, entry_anim='rise', entry_lead_ms=200, exit_anim='slide_out', exit_fade_ms=400)
    if scenario == 'particles':
        style = replace(style, scanline_effect='star', scanline_effect_color_mode='color',
                        scanline_effect_color='#0000FF', scanline_effect_color2='#0000FF')
    ir = upper_ir(binary, (track, style), 1)
    bare = upper_ir(binary, (track, replace(style, scanline_enabled=False, scanline_effect='none')), 1)
    assert 'p07_scanline_role_gradient' in ir['required_features']
    times = [450, 700, 1100, 1400]
    results = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, times)
            replay, _ = collect(process, times[::-1], generation=2)
            configure(process, bare)
            plain, _ = collect(process, times, generation=4)
        assert np.array_equal(frames, replay[::-1])
        changed = 0
        for time, frame, base in zip(times, frames, plain):
            swept = (np.abs(frame.astype(int) - base.astype(int)).max(axis=-1) > 24) & (frame[..., 3] > 200)
            changed += int(swept.sum())
            white = frame[swept, :3].min(axis=-1) > 200
            assert not white.any(), (target, time, int(white.sum()))
        assert changed > 100, target
        results.append(frames)
    assert np.abs(premultiplied(np.array(results[0])) - premultiplied(np.array(results[1]))).mean() < .2


@pytest.mark.parametrize('singing', ['none', 'utopia'])
@pytest.mark.parametrize('softness', [0, 8])
@pytest.mark.parametrize('mode', ['follow_before', 'follow_after', 'brighten'])
def test_scanline_body_never_shows_its_light_outline_through(binary, project, singing, softness, mode):
    # A wide light outline under a saturated body: the band composes the
    # glyph stack before its feather/edge coverage, so the body keeps its hue
    # instead of mixing with the outline drawn beneath it.
    track, style = scanline_source(project, 'utopia' if singing == 'utopia' else 'plain')
    light = PaintFill(mode='solid', color='#DEDEDE')
    palette = colors('#0BA842', '#3449A2')
    palette = replace(palette, before=replace(palette.before, stroke=light), after=replace(palette.after, stroke=light))
    style = replace(style, karaoke_colors=palette, stroke_width_px=10, scanline_mode=mode,
                    scanline_glow_px=softness, scanline_width_px=30, scanline_brightness_pct=60)
    ir = ir_for(binary, (track, style))
    bare = ir_for(binary, (track, replace(style, scanline_enabled=False)))
    times = [300, 750, 1100, 1600]
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, times)
            configure(process, bare)
            plain, _ = collect(process, times, generation=2)
        swept = 0
        for time, frame, base in zip(times, frames, plain):
            rgb, base_rgb = frame[..., :3].astype(int), base[..., :3].astype(int)
            # Pure body pixels (no outline blended in) that the band repainted.
            body = ((base_rgb.min(axis=-1) <= 60) & (base_rgb.max(axis=-1) >= 150) & (base[..., 3] == 255)
                    & (np.abs(rgb - base_rgb).max(axis=-1) > 8))
            swept += int(body.sum())
            if body.any():
                # Both brightened bodies keep a darkest channel <= 70; a tenth of
                # the #DEDEDE outline mixed in lifts it above 85.
                whitest = int(rgb[body].min(axis=-1).max())
                assert whitest <= 85, (target, time, whitest)
        assert swept > 20, target


@pytest.mark.parametrize('singing', ['none', 'utopia'])
@pytest.mark.parametrize('mode', ['follow_before', 'follow_after'])
def test_follow_scanline_keeps_each_outline_color(binary, project, singing, mode):
    # Like the Direct2D renderer, "follow the text" repaints each glyph layer
    # inside the band with that layer's own colour raised: a light outline
    # stays a brighter gray instead of taking the text's hue.
    track, style = scanline_source(project, 'utopia' if singing == 'utopia' else 'plain')
    light = PaintFill(mode='solid', color='#DEDEDE')
    palette = colors('#0BA842', '#0BA842')
    palette = replace(palette, before=replace(palette.before, stroke=light), after=replace(palette.after, stroke=light))
    style = replace(style, karaoke_colors=palette, stroke_width_px=10, scanline_mode=mode,
                    scanline_glow_px=0, scanline_width_px=30, scanline_brightness_pct=60)
    ir = ir_for(binary, (track, style))
    bare = ir_for(binary, (track, replace(style, scanline_enabled=False)))
    times = [300, 750, 1100, 1600]
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, times)
            configure(process, bare)
            plain, _ = collect(process, times, generation=2)
        green = gray = 0
        for frame, base in zip(frames, plain):
            rgb, base_rgb = frame[..., :3].astype(int), base[..., :3].astype(int)
            outline = ((np.abs(base_rgb - 222).max(axis=-1) <= 2) & (base[..., 3] == 255)
                       & (np.abs(rgb - base_rgb).max(axis=-1) > 8))
            green += int((outline & (rgb[..., 1] - np.maximum(rgb[..., 0], rgb[..., 2]) > 100)).sum())
            gray += int((outline & (rgb.max(axis=-1) - rgb.min(axis=-1) < 20)).sum())
        assert gray > 20 and green == 0, (target, green, gray)


@pytest.mark.parametrize('mode,kind', [('gradient_horizontal', 'plain'), ('gradient_vertical', 'outlines'),
                                      ('split_vertical', 'plain')])
def test_gradient_role_scanline_matches_gpu_raster(binary, project, mode, kind):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = gradient_role_band(project, mode, kind)
    times = (450, 750, 1100, 1500)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, realization_enabled=False)
    refs = [np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw]
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    assert_glow_parity(times, refs, gpu, raster, (mode, kind))


@pytest.mark.parametrize('mode,kind,softness,dpr', [
    ('follow_before', 'plain', 0, 1), ('follow_after', 'outlines', 8, 1.5),
    ('role', 'plain', 8, 1), ('role', 'outlines', 0, 1.5),
    ('brighten', 'plain', 0, 1), ('brighten', 'outlines', 8, 1.5), ('brighten', 'tiny', 0, 1), ('brighten', 'reverse', 6, 1.5),
])
def test_scanline_color_modes_match_gpu_raster(binary, project, mode, kind, softness, dpr):
    from skia_reference import render_raster_reference

    track, style = paint_band(project, mode, kind, softness)
    bare = replace(style, scanline_enabled=False)
    reference, results = [], []
    times = [*PAINT_TIMES, 750]
    for look in (style, bare):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, tuple(times), force_warp=False, track=track,
                                       width=640, height=360, dpr=dpr, realization_enabled=False)
        reference.append([np.frombuffer(frame, np.uint8).reshape(round(360*dpr), round(640*dpr), 4)
                          for frame in raw])
    irs = [ir_for(binary, (track, look), dpr=dpr) for look in (style, bare)]
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            frames = []
            for generation, ir in enumerate(irs, start=1):
                configure(process, ir)
                received, _ = collect(process, times, generation=generation)
                assert np.array_equal(received[3], received[-1])
                frames.append(received)
        results.append(frames)
    for time, expected, bare_ref, gpu, bare_gpu, raster, bare_raster in zip(times, *reference, *results[0], *results[1]):
        base_a, base_b, base_c = (premultiplied(x) for x in (bare_ref, bare_gpu, bare_raster))
        et, gt, rt = premultiplied(expected), premultiplied(gpu), premultiplied(raster)
        ref = abs(et - base_a)[..., :3].max(axis=-1)
        cand = abs(gt - base_b)[..., :3].max(axis=-1)
        cpu = abs(rt - base_c)[..., :3].max(axis=-1)
        assert bool((ref > 20).any()) == bool((cand > 20).any()) == bool((cpu > 20).any()), (mode, time)
        if (ref > 20).any():
            ys, xs = np.where(ref > 20)
            y2, x2 = np.where(cand > 20)
            assert max(abs(xs.min()-x2.min()), abs(xs.max()-x2.max()),
                       abs(ys.min()-y2.min()), abs(ys.max()-y2.max())) <= 1, (mode, time, 'ink')
            h = ys.max() - ys.min() + 1
            assert abs(ref.sum()-cand.sum()) / (255*h) <= 1, (mode, time, 'band mass')
        assert abs(et - gt).mean() < .15, (mode, time, 'RGBA')
        assert abs(gt - rt).mean() < .12, (mode, time, 'GPU/Raster')


SCANLINE_PARTICLE_SPRITES = [('star', 'star4'), ('sakura', 'petal'), ('feather', 'feather'),
                             ('snow', 'snow'), ('snow_solid', 'snow_solid'), ('note', 'note')]


def particle_band(project, kind, speed=0):
    track, style = scanline_source(project, 'pause')
    return track, replace(style, scanline_color='#FFFF00', scanline_effect=kind, scanline_effect_count=9,
                          scanline_effect_size_pct=55, scanline_effect_speed_pct=speed,
                          scanline_effect_color_mode='color', scanline_effect_color='#0000FF',
                          scanline_effect_color2='#0055FF')


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('kind,sprite', SCANLINE_PARTICLE_SPRITES)
def test_scanline_particles_preserve_emit_clock_and_extend_tail(binary, project, kind, sprite, target, tmp_path):
    track, style = particle_band(project, kind, -250)
    ir = ir_for(binary, (track, style), dpr=1.5)
    original = ir_for(binary, (track, replace(style, scanline_effect_speed_pct=0)), dpr=1.5)
    line = ir['track']['lines'][0]
    bursts = line['fx_bursts']
    assert ir['skia_layout']['sing_twinkle_schema'] == 7
    assert {it['sprite'] for it in bursts} == {sprite}
    unchanged = ('kind', 'seed', 'sprite', 'char_index', 'count', 'start_ms', 'emit_ms')
    for default, slowed in zip(original['track']['lines'][0]['fx_bursts'], bursts, strict=True):
        assert all(default[name] == slowed[name] for name in unchanged)
        assert slowed['end_ms'] > default['end_ms']
        assert 'time_scale' not in slowed and slowed['front'] and not slowed['reverse']
    assert {it['emit_ms'] for it in bursts if it['char_index'] == 0} == {200}
    assert line['resolved_intervals'] == original['track']['lines'][0]['resolved_intervals']
    times = [199, 401, 500, 750, 1600, 1850, 2150, 3000, 500]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
    assert np.array_equal(frames[2], frames[-1])
    assert not blue_coverage(frames[0]).any() and not frames[-2][..., 3].any()
    assert max(blue_coverage(frame).max() for frame in frames[5:7]) > 25
    assert blue_coverage(frames[2]).max() > 12  # The first glyph already released.
    if kind == 'star' and target == 'gpu':
        (tmp_path / 'scanline-particles-layout.json').write_text(json.dumps({
            'bursts': bursts, 'line': ir['skia_layout']['lines'][0],
            'schema': ir['skia_layout']['sing_twinkle_schema'],
        }, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('change', [{'emit_ms': 0}, {'emit_ms': 20000}, {'sprite': 'smoke'},
                                   {'time_scale': 2}, {'front': False}, {'reverse': True}])
def test_invalid_scanline_particle_keeps_raster_scene(binary, project, change):
    ir = ir_for(binary, particle_band(project, 'star'))
    bad = copy.deepcopy(ir)
    bad['track']['lines'][0]['fx_bursts'][0].update(change)
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        before, _ = collect(process, [500])
        with pytest.raises(NativeRendererError):
            configure(process, bad)
        after, _ = collect(process, [500], generation=2)
    assert np.array_equal(before, after)


@pytest.mark.parametrize('kind,speed,reverse', [
    ('star', 0, False), ('star', -250, False), ('sakura', 140, False), ('note', 0, False),
    ('star', -250, True), ('note', 0, True),
])
def test_scanline_particle_tail_matches_gpu_raster(binary, project, kind, speed, reverse):
    from skia_reference import render_raster_reference

    track, style = particle_band(project, kind, speed)
    if reverse:
        track, style = reverse_band(track, style)
    times = [199, 300, 401, 500, 599, 750, 950, 1400, 1600, 1850, 2000, 2200, 3000]
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(times), force_warp=False, track=track,
                                   width=640, height=360, dpr=1.5, realization_enabled=False)
    reference = [np.frombuffer(p, np.uint8).reshape(540, 960, 4) for p in raw]
    ir = ir_for(binary, (track, style), dpr=1.5)
    results = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, times)
        results.append(frames)
    assert sum(blue_coverage(frame).max() > 30 for frame in reference) >= 4
    for time, raster_ref, gpu, raster in zip(times, reference, *results, strict=True):
        assert_particle_region(raster_ref, gpu, ('scanline', kind, speed, reverse, time), check_contour=False)
        assert_particle_region(gpu, raster, ('scanline', kind, speed, reverse, time, 'raster'), check_contour=False)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_reverse_scanline_band_and_particle_anchors_follow_singing_order(binary, project, target, tmp_path):
    track, style = particle_band(project, 'star', -200)
    track, style = reverse_band(track, replace(style, scanline_color=BAND))
    ir = ir_for(binary, (track, style), dpr=1.5)
    plain = ir_for(binary, (track, replace(style, scanline_effect='none')), dpr=1.5)
    line = ir['skia_layout']['lines'][0]
    bursts = ir['track']['lines'][0]['fx_bursts']
    assert ir['skia_layout']['scanline_band_schema'] == 4
    assert all(b['reverse'] and b['front'] and 'time_scale' not in b for b in bursts)
    assert [c['clock_index'] for c in line['cells']] == [3, 2, 1, 0]
    times = [199, 300, 500, 750, 1650, 1820, 2200, 3000, 500]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
        configure(process, plain)
        bands, _ = collect(process, times, generation=2)
    assert np.array_equal(frames[2], frames[-1])
    assert not blue_coverage(frames[0]).any() and not frames[-2][..., 3].any()
    # At the pause the first burst still belongs to the rightmost cell,
    # while the band only appears within the closed singing windows.
    assert np.array_equal(frames[0], bands[0])
    assert not band_mask(bands[2]).any()
    first_particle = np.where(blue_coverage(frames[2]) > 24)[1]
    assert first_particle.size and first_particle.mean() > 480
    columns = [np.where(band_mask(bands[i]))[1] for i in (1, 3, 4)]
    assert all(xs.size for xs in columns)
    moving_bands = [xs.mean() for xs in columns]
    assert moving_bands == sorted(moving_bands, reverse=True)
    if target == 'gpu':
        (tmp_path / 'scanline-reverse-layout.json').write_text(json.dumps({
            'bursts': bursts, 'line': line, 'schema': ir['skia_layout']['scanline_band_schema'],
        }, sort_keys=True), encoding='utf-8')


def combined_particles(project, singing, scan):
    track, style = particle_band(project, scan, -180)
    return track, replace(style, sing_fx=singing, fx_particle_color='#0000FF',
                          fx_particle_color2='#0000FF', fx_particle_speed_pct=140)


def no_wipe_particle_source(project):
    track, style = combined_particles(project, 'twinkle', 'sakura')
    return track, replace(style, karaoke_anim='no_wipe')


def test_no_wipe_scanline_keeps_particles_and_suppresses_the_strip(binary, project):
    track, style = no_wipe_particle_source(project)
    ir = ir_for(binary, (track, style))
    assert not ir['track']['lines'][0]['scanline'] and 'p07_scanline_band' not in ir['required_features']
    assert {burst['kind'] for burst in ir['track']['lines'][0]['fx_bursts']} == {'twinkle', 'scanline'}
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [550, 1100])
        replay, _ = collect(process, [1100, 550], generation=2)
    assert all(frame.any() for frame in frames) and np.array_equal(frames, replay[::-1])


def test_no_wipe_scanline_particles_match_gpu_raster(binary, project):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia

    track, style = no_wipe_particle_source(project)
    times = (300, 500, 620, 750, 1100, 1600, 1850, 2200)
    without_particles = replace(style, scanline_effect='none')
    references = []
    for look in (style, without_particles, replace(without_particles, scanline_enabled=False)):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        references.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    reference, no_particles, bare = references
    assert np.array_equal(no_particles, bare)
    assert any(np.count_nonzero(a != b) > 100 for a, b in zip(reference, no_particles, strict=True))
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    for time, expected, first, second in zip(times, reference, gpu, raster, strict=True):
        assert_particle_region(expected, first, ('no_wipe_scanline', time), check_contour=False)
        assert_particle_region(first, second, ('no_wipe_scanline_raster', time), check_contour=False)


def test_reverse_singing_particles_require_the_capability(binary, project):
    track, style = reverse_band(*combined_particles(project, 'twinkle', 'sakura'))
    ir = ir_for(binary, (track, style))
    times = [500, 1100, 1600]
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        before, _ = collect(process, times)
        after, _ = collect(process, times[::-1], generation=2)
    assert all(frame.any() for frame in before) and np.array_equal(before, after[::-1])


def test_reverse_singing_particles_with_scanline_match_gpu_raster(binary, project):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia

    track, style = reverse_band(*combined_particles(project, 'twinkle', 'sakura'))
    times = (300, 500, 620, 750, 1100, 1600, 1850, 2200)
    references = []
    for look in (style, replace(style, sing_fx='none'), replace(style, scanline_effect='none')):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        references.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    reference, *controls = references
    for control in controls:
        assert any(np.count_nonzero(a != b) > 100 for a, b in zip(reference, control, strict=True))
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    for time, expected, first, second in zip(times, reference, gpu, raster, strict=True):
        assert_particle_region(expected, first, ('reverse_combined', time), check_contour=False)
        assert_particle_region(first, second, ('reverse_combined_raster', time), check_contour=False)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('kind', ['ripple', 'note'])
def test_combined_particle_layers_keep_both_clocks(binary, project, target, kind, tmp_path):
    track, style = combined_particles(project, kind, 'star')
    combined = ir_for(binary, (track, style), dpr=1.5)
    singing = ir_for(binary, (track, replace(style, scanline_effect='none')), dpr=1.5)
    scan = ir_for(binary, (track, replace(style, sing_fx='none')), dpr=1.5)
    assert combined['skia_layout']['sing_twinkle_schema'] == 8
    assert {'p07_sing_twinkle', 'p07_scanline_band'} <= set(combined['required_features'])
    bursts = combined['track']['lines'][0]['fx_bursts']
    assert {b['kind'] for b in bursts} == {kind, 'scanline'}
    for ir, expected_kind in ((singing, kind), (scan, 'scanline')):
        expected = ir['track']['lines'][0]['fx_bursts']
        actual = [b for b in bursts if b['kind'] == expected_kind]
        assert len(actual) == len(expected)
        for after, before in zip(actual, expected, strict=True):
            assert {k: v for k, v in after.items() if k != 'color_id'} == {
                k: v for k, v in before.items() if k != 'color_id'}
            assert combined['fx_color_table'][after['color_id']] == ir['fx_color_table'][before['color_id']]
    times = [240, 500, 620, 750, 1200, 1600, 1900, 2350, 3000, 750]
    variants = []
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for index, ir in enumerate((combined, singing, scan), start=1):
            configure(process, ir)
            frames, _ = collect(process, times, generation=index)
            assert np.array_equal(frames[3], frames[-1])
            variants.append(frames)
    for single in variants[1:]:
        assert sum(not np.array_equal(a, b) for a, b in zip(variants[0][:-2], single[:-2], strict=True)) >= 3
    assert all(not frames[-2][..., 3].any() for frames in variants)
    if kind == 'ripple' and target == 'gpu':
        (tmp_path / 'particle-layers-layout.json').write_text(json.dumps({
            'schema': combined['skia_layout']['sing_twinkle_schema'],
            'bursts': bursts, 'line': combined['skia_layout']['lines'][0],
        }, sort_keys=True), encoding='utf-8')


def test_invalid_combined_particle_version_keeps_raster_scene(binary, project):
    ir = ir_for(binary, combined_particles(project, 'ripple', 'star'))
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        before, _ = collect(process, [620])
        after, _ = collect(process, [620], generation=2)
    assert np.array_equal(before, after)


@pytest.mark.parametrize('singing,scan', [('note', 'star'), ('twinkle_classic', 'feather')])
def test_combined_particle_layers_match_gpu_raster(binary, project, singing, scan):
    from skia_reference import render_raster_reference

    track, style = combined_particles(project, singing, scan)
    times = [199, 300, 401, 500, 620, 750, 1100, 1600, 1850, 2000, 2200, 3000]
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(times), force_warp=False, track=track,
                                   width=640, height=360, dpr=1.5, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(540, 960, 4) for p in raw]
    ir = ir_for(binary, (track, style), dpr=1.5)
    results = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, times)
        results.append(frames)
    for time, raster_ref, gpu, raster in zip(times, refs, *results, strict=True):
        assert_particle_region(raster_ref, gpu, ('combined', singing, scan, time), check_contour=False)
        assert_particle_region(gpu, raster, ('combined', singing, scan, time, 'raster'), check_contour=False)


# scanline_band_schema=6: the band repaints over a static glow (main and upper ruby).
P00_SCANLINE_CASES = ['scanline_band', 'scanline_mode_color', 'scanline_mode_brighten', 'scanline_mode_role',
                      'scanline_mode_follow_before', 'scanline_mode_follow_after', 'scanline_particles_none',
                      'karaoke_scanline', 'karaoke_utopia_scanline', 'karaoke_zoom_pulse_scanline']
P00_SCANLINE_CASES += ['scanline_image', 'scanline_animated']
P00_SCANLINE_CASES += [f'scanline_particles_{kind}' for kind, _ in SCANLINE_PARTICLE_SPRITES]
P00_SCANLINE_CASES += ['scanline_flame', 'scanline_bubble']


def glow_band_source(reading, case, utopia=False):
    from test_subtitle_skia_static_glow import glowing_ruby
    track, style = glowing_ruby(reading, case)
    style = replace(band(style, 42), scanline_glow_px=10)
    return track, replace(style, karaoke_anim='utopia') if utopia else style


def glow_band_frames(binary, source, dpr, times):
    from test_subtitle_skia_outline_ruby import render_skia
    return render_skia(binary, upper_ir(binary, source, dpr), times)


@pytest.mark.parametrize('case,animation,flash', [('inherited', 'none', False), ('independent', 'none', False),
                                                 ('inherited', 'utopia', False), ('inherited', 'none', True),
                                                 ('inherited', 'zoom_pulse', True)])
def test_glow_band_capability_and_out_of_order_seek(binary, reading, case, animation, flash, tmp_path):
    track, style = glow_band_source(reading, case)
    style = replace(style, karaoke_anim=animation, karaoke_stroke_flash=flash)
    ir = upper_ir(binary, (track, style), 1.5)
    bare = upper_ir(binary, (track, replace(style, scanline_enabled=False)), 1.5)
    main_glow = case == 'inherited'
    assert ('p07_composed_scanline' in ir['required_features']) == (flash or animation == 'zoom_pulse')
    assert ir['skia_layout']['scanline_band_schema'] == (6 if main_glow else 5 if animation != 'none' else 3)
    assert ir['skia_layout']['lines'] == bare['skia_layout']['lines']
    order = [*RUBY_BAND_TIMES, 1100, 450, 1900]
    results = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, order)
            configure(process, bare)
            plain, _ = collect(process, RUBY_BAND_TIMES, generation=2)
        by_time = dict(zip(RUBY_BAND_TIMES, frames))
        for t, frame in zip(order[len(RUBY_BAND_TIMES):], frames[len(RUBY_BAND_TIMES):], strict=True):
            assert np.array_equal(frame, by_time[t]), (case, animation, target, t)
        # The band repaints while singing and leaves the unsung and completed frames alone.
        changed = [not np.array_equal(by_time[t], p) for t, p in zip(RUBY_BAND_TIMES, plain, strict=True)]
        assert any(changed) and not changed[0] and not changed[-1], (case, animation, target, changed)
        results.append([by_time[t] for t in RUBY_BAND_TIMES])
    from test_subtitle_skia_static_glow import assert_glow_parity
    assert_glow_parity(RUBY_BAND_TIMES, results[0], results[0], results[1], ('seek', case, animation, 1.5))
    if main_glow and animation != 'none':
        name = 'zoom-scanline-flash-layout.json' if animation == 'zoom_pulse' else 'scanline-glow-layout.json'
        (tmp_path / name).write_text(json.dumps({
            'features': ir['required_features'],
            'schema': ir['skia_layout']['scanline_band_schema'],
            'line': ir['skia_layout']['lines'][0],
        }, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('animation', ['none', 'zoom_pulse', 'role'])
def test_glow_band_requires_its_capability_and_keeps_scene(binary, reading, animation, tmp_path):
    track, style = glow_band_source(reading, 'inherited')
    style = (replace(style, scanline_mode='role', scanline_role_name='__global__') if animation == 'role'
             else replace(style, karaoke_anim=animation))
    ir = upper_ir(binary, (track, style), 1)
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        before, _ = collect(process, [1100])
        after, _ = collect(process, [1100], generation=2)
    assert before[0][..., 3].any() and np.array_equal(before, after)
    if animation == 'role':
        (tmp_path / 'ruby-role-scanline-layout.json').write_text(json.dumps({
            'features': ir['required_features'], 'line': ir['skia_layout']['lines'][0],
        }, sort_keys=True), encoding='utf-8')


def test_zoom_flame_scanline_with_glowing_ruby_matches_gpu_raster(binary, reading):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, base = glow_band_source(reading, 'inherited')
    style = replace(base, karaoke_anim='zoom_pulse_scanline', scanline_shape='flame', zoom_pulse_peak_pct=147)
    times, dpr = (380, 550, 899, 1100, 1250, 1550, 1900, 2150), 3
    refs = []
    for look in (style, replace(style, scanline_shape='band'), replace(style, karaoke_anim='utopia_scanline')):
        with SkiaRasterReference() as process:
            _, pixels = render_raster_reference(process, look, times, force_warp=False, track=track,
                                          width=640, height=360, dpr=dpr, realization_enabled=False)
        refs.append([np.frombuffer(p, np.uint8).reshape(360*dpr, 640*dpr, 4) for p in pixels])
    for control in refs[1:]:
        assert any(np.count_nonzero(a != b) > 100 for a, b in zip(refs[0], control, strict=True))
    assert 'p07_scanline_shape' in upper_ir(binary, (track, style), dpr)['required_features']
    gpu, raster = glow_band_frames(binary, (track, style), dpr, times)
    assert_glow_parity(times, refs[0], gpu, raster, 'zoom_flame_scanline', check_p00_edges=True)


def test_role_scanline_with_glowing_ruby_fades_like_gpu_raster(binary, reading):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, base = glow_band_source(reading, 'inherited')
    palette = SubtitleStyleScheme(karaoke_colors=colors('#FF51F0BD', '#FFEE8C32'))
    style = replace(base, entry_anim='fade', entry_lead_ms=600, scanline_mode='role', scanline_role_name='band',
                    custom_style_schemes={'band': palette})
    times, dpr = (125, 225, 450, 550, 899, 1100, 1550, 1900), 3
    refs = []
    for look in (style, replace(style, scanline_enabled=False), replace(style, entry_anim='none')):
        with SkiaRasterReference() as process:
            _, pixels = render_raster_reference(process, look, times, force_warp=False, track=track,
                                          width=640, height=360, dpr=dpr, realization_enabled=False)
        refs.append([np.frombuffer(p, np.uint8).reshape(360*dpr, 640*dpr, 4) for p in pixels])
    for name, control in zip(('scanline', 'fade'), refs[1:], strict=True):
        changes = [np.count_nonzero(a != b) for a, b in zip(refs[0], control, strict=True)]
        assert max(changes[2:] if name == 'scanline' else changes[:2]) > 100, (name, changes)
    assert 'p07_role_scanline_line_animation' in upper_ir(binary, (track, style), dpr)['required_features']
    gpu, raster = glow_band_frames(binary, (track, style), dpr, times)
    assert_glow_parity(times, refs[0], gpu, raster, 'role_scanline_fade', check_p00_edges=True)


def test_role_scanline_particles_with_glowing_ruby_match_gpu_raster(binary, reading):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, base = glow_band_source(reading, 'inherited')
    style = replace(base, scanline_mode='role', scanline_role_name='__global__', scanline_effect='star')
    times, dpr = (450, 550, 899, 1100, 1550, 1900, 2300), 3
    refs = []
    for look in (style, replace(style, scanline_effect='none')):
        with SkiaRasterReference() as process:
            _, pixels = render_raster_reference(process, look, times, force_warp=False, track=track,
                                          width=640, height=360, dpr=dpr, realization_enabled=False)
        refs.append([np.frombuffer(p, np.uint8).reshape(360*dpr, 640*dpr, 4) for p in pixels])
    assert any(np.count_nonzero(a != b) > 100 for a, b in zip(*refs, strict=True))
    ir = upper_ir(binary, (track, style), dpr)
    assert 'p07_role_scanline_particles' in ir['required_features']
    gpu, raster = glow_band_frames(binary, (track, style), dpr, times)
    assert_glow_parity(times, refs[0], gpu, raster, 'role_scanline_particles', check_p00_edges=True)


def shadow_band_source(reading):
    from test_subtitle_skia_static_shadow import shaded_ruby

    track, style = shaded_ruby(reading, utopia=False, separate=True)
    return track, band(style, 42)


def test_shadow_band_requires_its_capability_and_keeps_scene(binary, reading):
    ir = upper_ir(binary, shadow_band_source(reading), 1)
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        before, _ = collect(process, [550, 1100])
        after, _ = collect(process, [1100, 550], generation=2)
    assert all(frame.any() for frame in before) and np.array_equal(before, after[::-1])


@pytest.mark.parametrize('case', ['upper_reading', 'inline_guide'])
def test_shadow_band_matches_gpu_raster(binary, reading, case):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = shadow_band_source(reading)
    if case == 'inline_guide':
        line, = track.lines
        track = replace(track, lines=[replace(line, inline_guide_symbols={1: SQUARE})], rubies=[])
    times = (450, 899, 1100, 1550, 2300)
    references = []
    for look in (style, replace(style, scanline_enabled=False), replace(style, decoration_kind='none')):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        references.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    ref, no_band, no_body_shadow = references
    assert any(np.count_nonzero(a != b) > 100 for a, b in zip(ref, no_band, strict=True))
    assert any(np.count_nonzero((a[..., 3] > 16) & (b[..., 3] == 0)) > 40
               for a, b in zip(ref, no_body_shadow, strict=True))
    gpu, raster = glow_band_frames(binary, (track, style), 1, times)
    assert_glow_parity(times, ref, gpu, raster, ('shadow_band', case), check_p00_edges=True)


@pytest.mark.parametrize('case,utopia,dpr', [('inherited', False, 1), ('inherited', False, 1.5),
                                            ('independent', False, 1.5), ('inherited', True, 1),
                                            ('inherited', True, 1.5)])
def test_glow_band_matches_gpu_raster(binary, reading, case, utopia, dpr):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_static_glow import assert_glow_parity
    track, style = glow_band_source(reading, case, utopia)
    refs = {}
    for name, look in (('band', style), ('bare', replace(style, scanline_enabled=False))):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, tuple(RUBY_BAND_TIMES), force_warp=False, track=track,
                                       width=640, height=360, dpr=dpr, realization_enabled=False)
        refs[name] = [np.frombuffer(p, np.uint8).reshape(round(360*dpr), round(640*dpr), 4) for p in raw]
    gpu, raster = glow_band_frames(binary, (track, style), dpr, RUBY_BAND_TIMES)
    assert_glow_parity(RUBY_BAND_TIMES, refs['band'], gpu, raster, ('glow_band', case, utopia, dpr))
    # Both renderers really draw a band over the glow at the same samples.
    gpu_bare, _ = glow_band_frames(binary, (track, replace(style, scanline_enabled=False)), dpr, RUBY_BAND_TIMES)
    for t, ref, ref_bare, skia, skia_bare in zip(RUBY_BAND_TIMES, refs['band'], refs['bare'], gpu, gpu_bare,
                                                 strict=True):
        assert np.array_equal(ref, ref_bare) == np.array_equal(skia, skia_bare), (case, utopia, dpr, t)


@pytest.mark.parametrize('case_id', P00_SCANLINE_CASES)
def test_p00_scanline_matches_gpu_raster(binary, application, case_id, tmp_path):
    """Original 1080p P00 scanline cases: outlines, static glow, outlined upper ruby and a feathered band."""
    from scripts.subtitle_gpu_baseline.cases import build_cases
    from scripts.subtitle_gpu_baseline.policy import COMPARISON_BUDGETS
    from skia_reference import render_raster_reference
    from test_subtitle_skia_static_glow import assert_glow_parity

    case = next(case for case in build_cases(tmp_path / 'assets') if case.case_id == case_id)
    animation = case.style.karaoke_anim
    bare_style = replace(case.style, scanline_enabled=False,
                         karaoke_anim=animation.removesuffix('_scanline') if animation.endswith('_scanline') else 'none')
    refs = {}
    for name, look in (('band', case.style), ('bare', bare_style)):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, case.timestamps_ms, force_warp=False,
                                       track=case.track, width=1920, height=1080, dpr=1, realization_enabled=False)
        refs[name] = [np.frombuffer(p, np.uint8).reshape(1080, 1920, 4) for p in raw]
    frames = {}
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            process.configure(case.track, case.style, width=1920, height=1080, fps=60)
            frames[target], _ = collect(process, case.timestamps_ms)
    with SkiaRendererProcess(binary, selection=selection('gpu')) as process:
        process.configure(case.track, bare_style, width=1920, height=1080, fps=60)
        bare, _ = collect(process, case.timestamps_ms)
    assert_glow_parity(case.timestamps_ms, refs['band'], frames['gpu'], frames['raster'], case_id)
    limit = COMPARISON_BUDGETS['image_categories']['decorated_text']['max_bbox_edge_delta_px_at_1080']

    def bounds(frame):
        rows, columns = np.where(frame[..., 3] > 16)
        return np.array([columns.min(), rows.min(), columns.max(), rows.max()])

    banded = 0
    for t, ref, ref_bare, gpu, gpu_bare, raster in zip(
            case.timestamps_ms, refs['band'], refs['bare'], frames['gpu'], bare, frames['raster'], strict=True):
        assert np.max(np.abs(bounds(ref) - bounds(gpu))) <= limit, (case_id, t, 'reference')
        assert np.max(np.abs(bounds(gpu) - bounds(raster))) <= limit, (case_id, t, 'Raster')
        drawn = not np.array_equal(ref, ref_bare)
        assert drawn == (not np.array_equal(gpu, gpu_bare)), (case_id, t, 'band presence')
        banded += drawn
    assert banded >= 1, case_id


# scanline_shape_schema=1: procedural flame/bubble at the front, solid color mode.
SHAPE_TIMES = [199, 300, 500, 750, 1100, 1600, 1800, 2200]


@pytest.mark.parametrize('shape', ['flame', 'bubble', 'guiding_star'])
@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_scanline_shapes_negotiate_draw_and_seek(binary, project, shape, target, tmp_path):
    track, style = scanline_source(project)
    ir = ir_for(binary, (track, replace(style, scanline_shape=shape)), dpr=1.5)
    band_ir = ir_for(binary, (track, style), dpr=1.5)
    assert 'p07_scanline_shape' in ir['required_features'] and ir['skia_layout']['scanline_shape_schema'] == 1
    assert 'p07_scanline_shape' not in band_ir['required_features']
    assert ir['skia_layout']['lines'] == band_ir['skia_layout']['lines']
    order = [*SHAPE_TIMES, 750, 300, 1600]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, order)
        kept, _ = collect(process, [750], generation=2)
        configure(process, band_ir)
        bands, _ = collect(process, SHAPE_TIMES, generation=3)
    by_time = dict(zip(SHAPE_TIMES, frames))
    for t, frame in zip(order[len(SHAPE_TIMES):], frames[len(SHAPE_TIMES):], strict=True):
        assert np.array_equal(frame, by_time[t]), (shape, target, t)
    assert np.array_equal(kept[0], by_time[750])
    # The shape exists only while the band front is active; it adds ink around it.
    added = [int(np.abs(by_time[t][..., 3].astype(int) - b[..., 3].astype(int)).sum())
             for t, b in zip(SHAPE_TIMES, bands, strict=True)]
    assert added[0] == 0 and added[-1] == 0 and min(added[2:5]) > 1000, (shape, added)


    if target == 'gpu':
        (tmp_path / f'scanline-{shape}-layout.json').write_text(json.dumps({
            'shape': ir['style']['scanline_shape'], 'schema': ir['skia_layout']['scanline_shape_schema'],
            'line': ir['skia_layout']['lines'][0],
        }, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_guiding_star_leaves_the_lyrics_clear_and_waits_during_a_pause(binary, project, target):
    track, style = scanline_source(project, 'pause')
    times = [300, 500, 750]  # The first note ends at 400, the next starts at 600.
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir_for(binary, (track, style)))
        bare, _ = collect(process, times)
        configure(process, ir_for(binary, (track, replace(style, scanline_shape='guiding_star'))))
        lit, _ = collect(process, times, generation=2)
    centers = []
    for i in range(len(times)):
        opaque = bare[i][..., 3] == 255
        assert opaque.any() and np.array_equal(bare[i][opaque], lit[i][opaque])
        # The bright part of the star stays below the letters and follows the next note.
        bottom = np.where(opaque)[0].max()
        xs = np.where(lit[i][bottom + 1:, :, 3] > 160)[1]
        assert xs.size
        centers.append(xs.mean())
    assert centers[0] < centers[1] < centers[2]


def overlapping_scanline(project):
    track, style = scanline_source(project)
    chars = [TimingChar('字', start, pause_release_ms=end, explicit_end=end is not None)
             for start, end in [(200, 1200), (400, 1400), (600, None)]]
    track = replace(track, lines=[replace(track.lines[0], chars=chars, end_ms=1600)])
    return track, replace(style, letter_spacing_px=60, font_size_px=60, scanline_width_px=24)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('reverse', [False, True])
def test_all_scanline_shapes_follow_each_overlapping_clock(binary, project, target, reverse, tmp_path):
    """Three voices enter and leave in turn. A single band, pulse, or star cannot pass."""
    from PyQt6.QtGui import QColor, QImage

    track, style = overlapping_scanline(project)
    if reverse:
        track, style = reverse_band(track, style)
    marker = QImage(48, 48, QImage.Format.Format_ARGB32)
    marker.fill(QColor('#FE27AB'))
    path = tmp_path / 'marker.png'
    assert marker.save(str(path))
    times = [100, 320, 500, 830, 1020, 1300, 1520, 1800, 830]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        def render(look, generation):
            ir = ir_for(binary, (track, look))
            configure(process, ir)
            frames, _ = collect(process, times, generation=generation)
            assert np.array_equal(frames[-1], frames[3]), (look.scanline_shape, 'seek')
            return frames

        bare = render(replace(style, scanline_enabled=False), 1)
        # Locate each synthetic glyph from its ink, independent of margins or bearings.
        xs = np.flatnonzero((bare[0][..., 3] > 0).any(axis=0))
        glyphs = np.split(xs, np.flatnonzero(np.diff(xs) > 1) + 1)
        assert len(glyphs) == 3
        if reverse:
            glyphs.reverse()
        for generation, shape in enumerate(('band', 'energy_pulse', 'flame', 'bubble', 'guiding_star', 'image'), 2):
            options = {}
            if shape == 'image':
                options = dict(scanline_image_path=str(path), scanline_image_band_enabled=False)
            elif shape in ('flame', 'bubble', 'guiding_star'):
                options = {f'scanline_{shape}_color_mode': 'color', f'scanline_{shape}_color': '#0950FF',
                           f'scanline_{shape}_band_enabled': False}
            lit = render(replace(style, scanline_shape=shape, **options), generation)
            if shape == 'band':
                bands_only = lit
            # Compare the displacement itself, not the ordinary bar underneath it.
            reference = bands_only if shape == 'energy_pulse' else bare
            centers = [[], [], []]
            for t, frame, plain in zip(times, lit, reference, strict=True):
                diff = np.abs(frame.astype(np.int16) - plain).max(axis=2) > 16
                for index, glyph in enumerate(glyphs):
                    lo, hi = glyph[0] - 17, glyph[-1] + 18
                    moved = np.where(diff[:, lo:hi])[1]
                    expected = 200 + 200 * index < t < 1200 + 200 * index
                    assert bool(moved.size) == expected, (shape, t, index)
                    if t in (830, 1020):
                        centers[index].append(moved.mean())
            for x0, x1, _ in centers:
                assert (x1 - x0) * (-1 if reverse else 1) > 3, (shape, x0, x1)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('vertical', [False, True])
def test_five_simultaneous_peaks_and_guides(binary, project, target, vertical):
    track, style = overlapping_scanline(project)
    chars = [TimingChar('字', 200, pause_release_ms=1200, explicit_end=True) for _ in range(5)]
    track = replace(track, lines=[replace(track.lines[0], chars=chars, end_ms=1200)])
    style = replace(style, vertical=vertical, font_size_px=38, line_y_position='center',
                    letter_spacing_px=24, scanline_width_px=20)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        def render(shape, generation):
            look = replace(style, scanline_shape=shape or 'band', scanline_enabled=bool(shape),
                           scanline_guiding_star_band_enabled=False)
            configure(process, ir_for(binary, (track, look)))
            return collect(process, [700], generation=generation)[0][0]

        bare = render(None, 1)
        band_only = render('band', 2)
        pulse = render('energy_pulse', 3)
        stars = render('guiding_star', 4)
    along = 1 if vertical else 0
    ink = np.flatnonzero((bare[..., 3] > 0).any(axis=along))
    glyphs = np.split(ink, np.flatnonzero(np.diff(ink) > 1) + 1)
    assert len(glyphs) == 5
    for front, reference in ((band_only, bare), (pulse, band_only), (stars, bare)):
        diff = np.abs(front.astype(np.int16) - reference).max(axis=(along, 2))
        assert all(diff[glyph].max() > 20 for glyph in glyphs)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('shape', ['flame', 'bubble', 'guiding_star'])
def test_shape_color_and_body_and_ruby_highlights_are_independent(binary, reading, target, shape):
    track, style = reading
    style = replace(band(style), scanline_shape=shape, karaoke_anim='none', stroke_width_px=0,
                    karaoke_colors=colors('#202020', '#404040'), scanline_color='#FFFF00',
                    **{f'scanline_{shape}_color_mode': 'color', f'scanline_{shape}_color': '#0080FF'})
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        def render(gen, **overrides):
            look = replace(style, **overrides)
            configure(process, upper_ir(binary, (track, look), 1))
            return collect(process, [600], generation=gen)[0][0]

        plain = render(1, scanline_enabled=False)
        both = render(2)
        off = {f'scanline_{shape}_band_enabled': False}
        shape_only = render(3, **off)
        other_bar = render(4, scanline_color='#FF00FF', **off)
        other_shape = render(5, **off, **{f'scanline_{shape}_color': '#FF5000'})
        assert np.array_equal(shape_only, other_bar)
        assert not np.array_equal(shape_only, plain)
        ink = plain[..., 3] > 0
        assert np.array_equal(both[~ink], shape_only[~ink])
        assert not np.array_equal(shape_only[~ink], other_shape[~ink])
        # Changing the switch must affect both the reading and the main letters.
        boxes = bands(plain)
        assert len(boxes) == 2
        for x0, y0, x1, y1 in boxes:
            assert not np.array_equal(both[y0:y1+1, x0:x1+1], shape_only[y0:y1+1, x0:x1+1])


@pytest.mark.parametrize('shape', ['flame', 'bubble', 'guiding_star'])
def test_shape_samples_its_own_palette_even_with_the_bar_hidden(binary, project, shape):
    track, style = paint_band(project, 'color')
    prefix = f'scanline_{shape}_'
    style = replace(style, scanline_shape=shape, **{prefix + 'band_enabled': False,
                                                   prefix + 'role_name': 'spotlight'})
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        def render(mode, color, generation):
            look = replace(style, **{prefix + 'color_mode': mode, prefix + 'color': color})
            configure(process, ir_for(binary, (track, look)))
            return collect(process, [420, 760], generation=generation)[0]

        for i, (mode, expected) in enumerate((('follow_before', '#401020'), ('follow_after', '#103060'),
                                              ('role', '#DEBB83'))):
            actual = render(mode, '#FF00FF', i * 2 + 1)
            solid = render('color', expected, i * 2 + 2)
            assert np.array_equal(actual, solid), mode


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_scanline_image_replays_and_missing_asset_restores_band(binary, project, target, tmp_path):
    track, style = scanline_source(project)
    source = Path(__file__).with_name('data') / 'guide_anim_3frames.gif'
    look = replace(style, scanline_shape='image', scanline_image_path=str(source),
                   scanline_image_band_enabled=False, scanline_image_scale_pct=250, scanline_image_offset_y_px=-70)
    valid = ir_for(binary, (track, look), dpr=1.5)
    missing = ir_for(binary, (track, replace(look, scanline_image_path=str(tmp_path/'missing.gif'))), dpr=1.5)
    band_ir = ir_for(binary, (track, style), dpr=1.5)
    assert 'p07_scanline_shape' in valid['required_features']
    assert valid['skia_layout']['lines'] == missing['skia_layout']['lines'] == band_ir['skia_layout']['lines']
    times = [199, 550, 650, 750, 2200]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, valid)
        frames, _ = collect(process, [*times, 750])
        configure(process, missing)
        fallback, _ = collect(process, times, generation=2)
        configure(process, band_ir)
        baseline, _ = collect(process, times, generation=3)
    assert np.array_equal(frames[3], frames[-1])
    assert all(np.array_equal(a, b) for a, b in zip(fallback, baseline, strict=True))
    assert np.array_equal(frames[0], fallback[0]) and np.array_equal(frames[4], fallback[4])
    # The fixture has 100ms red, green, then blue frames on the project clock.
    for index, channel in [(1, 2), (2, 0), (3, 1)]:
        sprite = frames[index][(frames[index][..., 3] > 200) & (fallback[index][..., 3] == 0), :3]
        assert len(sprite) and np.argmax(sprite.mean(axis=0)) == channel
    if target == 'gpu':
        (tmp_path / 'scanline-image-layout.json').write_text(json.dumps({
            'features': valid['required_features'], 'line': valid['skia_layout']['lines'][0],
        }, sort_keys=True), encoding='utf-8')


# Palette-coloured flame and bubble scanlines keep drawing their shape while
# the line sings (Utopia) or pulses, as in Direct2D; the palette condition no
# longer requires a static singing animation.
@pytest.mark.parametrize('shape', ['flame', 'bubble'])
@pytest.mark.parametrize('mode', ['role', 'brighten'])
@pytest.mark.parametrize('zoom', [False, True])
def test_palette_scanline_shapes_compose_with_singing_like_actual_gpu(binary, project, shape, mode, zoom):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = rtl_source(project)
    style = replace(band(style), right_to_left=False, scanline_shape=shape, scanline_mode=mode,
                    scanline_role_name='lead' if mode == 'role' else None,
                    custom_style_schemes={'lead': SubtitleStyleScheme(font_size_px=style.font_size_px)},
                    karaoke_anim='zoom_pulse' if zoom else 'utopia', reverse_karaoke_anim='inherit')
    track = replace(track, lines=[replace(track.lines[0], wipe_reverse=False)])
    case = SimpleNamespace(track=track, style=style, case_id=f'palette-{shape}-{mode}-{zoom}')
    assert_ruby_transition_gpu_parity(binary, case, (250, 400, 650, 950, 1250, 1600))


# A flame or bubble scanline keeps drawing through character entries and
# singing particles, as in Direct2D (the shape was skipped unless the line was
# static or used a plain fade/slide).
@pytest.mark.parametrize('shape', ['flame', 'bubble'])
@pytest.mark.parametrize('extra', [{'entry_anim': 'spin_flip'}, {'entry_anim': 'sparkle'}, {'sing_fx': 'petal'}],
                         ids=['spin_flip', 'sparkle', 'petal'])
def test_shaped_scanlines_draw_through_transitions_and_particles_like_actual_gpu(binary, project, shape, extra):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = rtl_source(project)
    style = replace(band(style), right_to_left=False, scanline_shape=shape, karaoke_anim='none',
                    reverse_karaoke_anim='inherit', entry_lead_ms=500, **extra)
    track = replace(track, lines=[replace(track.lines[0], wipe_reverse=False)])
    case = SimpleNamespace(track=track, style=style, case_id=f'shape-{shape}-{"-".join(extra.values())}')
    assert_ruby_transition_gpu_parity(binary, case, (250, 400, 650, 950, 1250, 1600))


# A pulsing (zoom) line keeps its flame or bubble scanline through particles
# and character entries, as in Direct2D; the shape setting had no effect there.
@pytest.mark.parametrize('shape', ['flame', 'bubble'])
@pytest.mark.parametrize('extra', [{'sing_fx': 'feather'}, {'entry_anim': 'noise'}, {'scanline_effect': 'snow'}],
                         ids=['feather', 'noise', 'snow'])
def test_pulse_scanline_shapes_compose_with_particles_and_entries_like_actual_gpu(binary, project, shape, extra):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = rtl_source(project)
    style = replace(band(style), right_to_left=False, scanline_shape=shape, karaoke_anim='zoom_pulse',
                    reverse_karaoke_anim='inherit', entry_lead_ms=500, **extra)
    track = replace(track, lines=[replace(track.lines[0], wipe_reverse=False)])
    case = SimpleNamespace(track=track, style=style, case_id=f'pulse-{shape}-{"-".join(extra.values())}')
    assert_ruby_transition_gpu_parity(binary, case, (250, 400, 650, 950, 1250, 1600))


# Every colour mode keeps its flame or bubble shape on a line with readings,
# particles, transitions or a reverse/RTL front, as in Direct2D. Default colour
# with a snow scanline effect used to draw the plain band instead.
@pytest.mark.parametrize('shape', ['flame', 'bubble'])
@pytest.mark.parametrize('mode', ['default', 'brighten', 'follow_before', 'role'])
@pytest.mark.parametrize('extra', [{'scanline_effect': 'snow'}, {'sing_fx': 'feather'},
                                   {'entry_anim': 'fade', 'exit_anim': 'fade'}, {'karaoke_anim': 'utopia'}],
                         ids=['snow', 'feather', 'fade', 'utopia'])
def test_shaped_scanlines_apply_in_every_colour_mode_like_actual_gpu(binary, reading, shape, mode, extra):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = reading
    style = replace(band(style), right_to_left=False, scanline_shape=shape, scanline_mode=mode,
                    reverse_karaoke_anim='inherit', entry_lead_ms=500, **({'karaoke_anim': 'none'} | extra))
    track = replace(track, lines=[replace(track.lines[0], wipe_reverse=False)])
    ir = upper_ir(binary, (track, style), 1)
    assert 'p07_scanline_shape' in ir['required_features']
    case = SimpleNamespace(track=track, style=style, case_id=f'mode-{shape}-{mode}-{"-".join(map(str, extra.values()))}')
    assert_ruby_transition_gpu_parity(binary, case, (250, 400, 650, 950, 1250, 1600))


def test_skia_wipe_feather_smooth_transition_and_alpha_conservation(binary, reading):
    from krok_helper.subtitle_render.domain.paint import PaintFill
    from test_subtitle_skia_outline_ruby import render_skia

    track, style = reading
    # Sample each voice alone and both together, with the same feather setting.
    line, = track.lines
    first, second = line.chars
    first = replace(first, pause_release_ms=1500, explicit_end=True)
    track = replace(track, lines=[replace(line, chars=[first, second])])
    intervals = [(first.start_ms, first.pause_release_ms), (second.start_ms, line.end_ms)]
    colors = replace(
        style.karaoke_colors,
        before=replace(style.karaoke_colors.before, text=PaintFill(color='#FFFF0000')),
        after=replace(style.karaoke_colors.after, text=PaintFill(color='#FF0000FF')),
    )
    base_style = replace(style, karaoke_colors=colors, karaoke_anim='none', scanline_enabled=False, stroke_width_px=0)
    times = (650, 1100, 1700)

    hard_gpu, hard_raster = render_skia(binary, upper_ir(binary, (track, replace(base_style, wipe_feather_px=0)), 1), times)
    soft_gpu, soft_raster = render_skia(binary, upper_ir(binary, (track, replace(base_style, wipe_feather_px=40)), 1), times)

    for idx, time in enumerate(times):
        # GPU / Raster parity.
        mask = (soft_gpu[idx][..., 3] > 16) | (soft_raster[idx][..., 3] > 16)
        assert mask.any()
        diff = np.abs(soft_gpu[idx][mask].astype(np.int16) - soft_raster[idx][mask].astype(np.int16))
        assert diff.mean() <= 2.5

        # In the test font each main glyph is an opaque rectangle. The reading
        # is translucent. Locate the glyphs from visible ink, independent of layout.
        for hard, soft in ((hard_gpu[idx], soft_gpu[idx]), (hard_raster[idx], soft_raster[idx])):
            assert not np.array_equal(hard, soft)
            opaque = hard[..., 3] >= 252
            assert opaque.any()
            assert soft[..., 3][opaque].min() >= 250

            columns = np.flatnonzero(opaque.any(axis=0))
            glyphs = np.split(columns, np.flatnonzero(np.diff(columns) > 1) + 1)
            blended = opaque & (soft[..., 0] > 30) & (soft[..., 2] > 30)
            for xs, (start, end) in zip(glyphs, intervals, strict=True):
                assert blended[:, xs].any() == (start < time < end), (time, start, end)


@pytest.mark.parametrize('dpr', [1, 4])
def test_skia_scanline_blend_modes_normal_screen_add_transparent_safe(binary, reading, dpr):
    from krok_helper.subtitle_render.domain.paint import PaintFill
    from test_subtitle_skia_outline_ruby import render_skia

    track, style = reading
    colors = replace(
        style.karaoke_colors,
        before=replace(style.karaoke_colors.before, text=PaintFill(color='#FF802020')),
        after=replace(style.karaoke_colors.after, text=PaintFill(color='#FF204080')),
    )
    base_style = replace(
        band(style, 48),
        karaoke_colors=colors,
        # Right-aligned lyrics exercise both body and ruby near the edge of a large frame.
        line_horizontal_layout='asymmetric',
        line_alignments=['right'],
        scanline_mode='color',
        scanline_color='#FF6080A0',
        scanline_glow_px=12,
        stroke_width_px=2,
    )
    bare_gpu, _ = render_skia(binary, upper_ir(binary, (track, replace(base_style, scanline_enabled=False)), dpr), (1100,))
    rendered = {}
    for blend in ('normal', 'screen', 'add'):
        ir = upper_ir(binary, (track, replace(base_style, scanline_blend_mode=blend)), dpr)
        gpu, raster = render_skia(binary, ir, (1100,))
        mask = (gpu[0][..., 3] > 16) | (raster[0][..., 3] > 16)
        assert mask.any()
        diff = np.abs(gpu[0][mask].astype(np.int16) - raster[0][mask].astype(np.int16))
        assert diff.mean() <= 2.5, (blend, float(diff.mean()))
        rendered[blend] = gpu[0]

        # Transparent-export safety: Screen and Add preserve exact destination glyph alpha
        # with zero bleed onto transparent background or AA silhouette bloat.
        if blend in {'screen', 'add'}:
            assert np.any(gpu[0][mask, :3] > bare_gpu[0][mask, :3])
            alpha_delta = np.abs(gpu[0][..., 3].astype(np.int16) - bare_gpu[0][..., 3].astype(np.int16))
            assert int(alpha_delta.max()) <= 1, (blend, int(alpha_delta.max()))

    assert not np.array_equal(rendered['normal'], rendered['screen'])
    assert not np.array_equal(rendered['normal'], rendered['add'])
    assert not np.array_equal(rendered['screen'], rendered['add'])


def test_skia_post_filters_gpu_raster_parity_triggers_and_isolation(binary, reading):
    from krok_helper.subtitle_render.domain.paint import PaintFill
    from test_subtitle_skia_outline_ruby import render_skia

    track, style = reading
    colors = replace(
        style.karaoke_colors,
        before=replace(style.karaoke_colors.before, text=PaintFill(color='#FFFFFFFF')),
        after=replace(style.karaoke_colors.after, text=PaintFill(color='#FFFF6080')),
    )
    base_style = replace(
        style,
        karaoke_colors=colors,
        karaoke_anim='none',
        scanline_enabled=False,
        stroke_width_px=2,
        entry_anim='fade',
        entry_lead_ms=300,
        exit_anim='fade',
        exit_fade_ms=300,
    )
    times = (650, 1100)
    bare_gpu, _ = render_skia(binary, upper_ir(binary, (track, base_style), 1), times)

    outputs = {}
    for kind in ('chromatic', 'wave', 'glitch', 'bloom'):
        styled = with_post_filter(
            base_style,
            post_filter_enabled=True,
            post_filter_kind=kind,
            post_filter_trigger='always',
            post_filter_strength_pct=85,
            post_filter_param_pct=35,
        )
        gpu, raster = render_skia(binary, upper_ir(binary, (track, styled), 1), times)
        for idx in range(len(times)):
            mask = (gpu[idx][..., 3] > 12) | (raster[idx][..., 3] > 12)
            assert mask.any(), (kind, times[idx])
            from test_subtitle_skia_outline_ruby import premultiplied
            pm_diff = np.abs(premultiplied(gpu[idx])[mask] - premultiplied(raster[idx])[mask])
            solid_mask = (gpu[idx][..., 3] > 200) & (raster[idx][..., 3] > 200)
            solid_diff = np.abs(gpu[idx][solid_mask].astype(np.int16) - raster[idx][solid_mask].astype(np.int16))
            if pm_diff.mean() > 5.0 or solid_diff.mean() > 5.0:
                ys = np.argwhere(solid_mask)
                top_rows = (gpu[idx][:260, ..., 3] > 200) & (raster[idx][:260, ..., 3] > 200)
                bot_rows = (gpu[idx][260:, ..., 3] > 200) & (raster[idx][260:, ..., 3] > 200)
                top_diff = float(np.abs(gpu[idx][:260][top_rows].astype(np.int16) - raster[idx][:260][top_rows].astype(np.int16)).mean()) if top_rows.any() else -1.0
                bot_diff = float(np.abs(gpu[idx][260:][bot_rows].astype(np.int16) - raster[idx][260:][bot_rows].astype(np.int16)).mean()) if bot_rows.any() else -1.0
                raise AssertionError((
                    kind, times[idx], 'top_diff=', top_diff, 'bot_diff=', bot_diff,
                    'first_solid=', tuple(int(v) for v in ys[0]),
                    'gpu_first=', tuple(int(v) for v in gpu[idx][tuple(ys[0])]),
                    'ras_first=', tuple(int(v) for v in raster[idx][tuple(ys[0])]),
                    'gpu_last=', tuple(int(v) for v in gpu[idx][tuple(ys[-1])]),
                    'ras_last=', tuple(int(v) for v in raster[idx][tuple(ys[-1])]),
                ))
        assert any(not np.array_equal(b, g) for b, g in zip(bare_gpu, gpu, strict=True)), kind
        outputs[kind] = gpu[1]

    # All four built-in filters produce distinct visual output.
    keys = list(outputs)
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            assert not np.array_equal(outputs[keys[i]], outputs[keys[j]]), (keys[i], keys[j])

    # Trigger isolation: 'singing' leaves pre-singing idle frame (t=500ms) untouched, active at t=1100ms;
    # 'transition' peaks at entry/exit and leaves steady mid-window untouched.
    sing_track = replace(
        track,
        lines=[replace(track.lines[0], display_start_override_ms=0, display_end_override_ms=2600)],
    )
    sing_bare, _ = render_skia(binary, upper_ir(binary, (sing_track, base_style), 1), (200, 1100))
    sing_filtered, _ = render_skia(
        binary,
        upper_ir(
            binary,
            (
                sing_track,
                with_post_filter(
                    base_style,
                    post_filter_enabled=True,
                    post_filter_kind='chromatic',
                    post_filter_trigger='singing',
                    post_filter_strength_pct=90,
                ),
            ),
            1,
        ),
        (200, 1100),
    )
    assert np.array_equal(sing_bare[0], sing_filtered[0])
    assert not np.array_equal(sing_bare[1], sing_filtered[1])


def test_skia_bloom_glows_around_text_without_washing_fills(binary, reading):
    """A wide light outline blooms outward only; covered text keeps its authored colours."""
    from krok_helper.subtitle_render.domain.paint import PaintFill
    from test_subtitle_skia_outline_ruby import render_skia

    track, style = reading
    colors = replace(
        style.karaoke_colors,
        before=replace(style.karaoke_colors.before, text=PaintFill(color='#FFFFFFFF'),
                       stroke=PaintFill(color='#000000FF')),
        after=replace(style.karaoke_colors.after, text=PaintFill(color='#FFFF0000'),
                      stroke=PaintFill(color='#FFFFFFFF')),
    )
    base_style = replace(style, karaoke_colors=colors, karaoke_anim='none', scanline_enabled=False,
                         stroke_width_px=15, stroke2_enabled=False)
    bloom_style = with_post_filter(base_style, post_filter_enabled=True, post_filter_kind='bloom',
                          post_filter_trigger='always', post_filter_strength_pct=50, post_filter_param_pct=50)
    times = (1100, 2300)
    for bare, bloomed in zip(*(render_skia(binary, upper_ir(binary, (track, s), 1), times) for s in (base_style, bloom_style)),
                             strict=True):
        for plain, glowing in zip(bare, bloomed, strict=True):
            covered = plain[..., 3] == 255
            assert covered.any()
            diff = np.abs(plain[covered][:, :3].astype(np.int16) - glowing[covered][:, :3].astype(np.int16))
            assert diff.max() <= 2, int(diff.max())
            # The halo still reaches past the outline onto the transparent canvas.
            assert ((plain[..., 3] == 0) & (glowing[..., 3] > 0)).sum() > 100


def test_skia_surface_materials_gpu_raster_parity_animation_and_roles(binary, reading):
    from krok_helper.subtitle_render.domain.paint import PaintFill
    from test_subtitle_skia_outline_ruby import render_skia

    track, style = reading
    solid_fill = PaintFill(mode='solid', color='#FFE699FF')
    solid_colors = replace(
        style.karaoke_colors,
        before=replace(style.karaoke_colors.before, text=solid_fill),
        after=replace(style.karaoke_colors.after, text=solid_fill),
    )
    base_style = replace(
        style,
        karaoke_colors=solid_colors,
        karaoke_anim='none',
        scanline_enabled=False,
        stroke_width_px=2,
        ruby_colors_follow_main=False,
    )
    times = (650, 1100)
    solid_gpu, _ = render_skia(binary, upper_ir(binary, (track, base_style), 1), times)

    outputs = {}
    for kind in ('chrome', 'iridescent', 'halftone', 'sparkle', 'inverse_grunge',
                 'crumpled_foil', 'satin', 'flowing_ice', 'lava_embers', 'water_surface'):
        mat = PaintFill(
            mode='material',
            color='#FFE699FF',
            gradient_space='line',
            material_kind=kind,
            material_speed_pct=120,
            material_scale_pct=130,
        )
        mat_ruby = PaintFill(
            mode='material',
            color='#FF80CCFF',
            gradient_space='glyph',
            material_kind=kind,
            material_speed_pct=120,
            material_scale_pct=130,
        )
        ruby_base = base_style.ruby_karaoke_colors or base_style.karaoke_colors
        styled = replace(
            base_style,
            karaoke_colors=replace(
                base_style.karaoke_colors,
                before=replace(base_style.karaoke_colors.before, text=mat, stroke=mat),
                after=replace(base_style.karaoke_colors.after, text=mat, stroke=mat),
            ),
            ruby_karaoke_colors=replace(
                ruby_base,
                before=replace(ruby_base.before, text=mat_ruby),
                after=replace(ruby_base.after, text=mat_ruby),
            ),
        )
        gpu, raster = render_skia(binary, upper_ir(binary, (track, styled), 1), times)
        for idx in range(len(times)):
            mask = (gpu[idx][..., 3] > 12) | (raster[idx][..., 3] > 12)
            assert mask.any(), (kind, times[idx])
            from test_subtitle_skia_outline_ruby import premultiplied
            pm_diff = np.abs(premultiplied(gpu[idx])[mask] - premultiplied(raster[idx])[mask])
            solid_mask = (gpu[idx][..., 3] > 200) & (raster[idx][..., 3] > 200)
            solid_diff = np.abs(gpu[idx][solid_mask].astype(np.int16) - raster[idx][solid_mask].astype(np.int16))
            if pm_diff.mean() > 5.0 or solid_diff.mean() > 5.0:
                ys = np.argwhere(solid_mask)
                top_rows = (gpu[idx][:260, ..., 3] > 200) & (raster[idx][:260, ..., 3] > 200)
                bot_rows = (gpu[idx][260:, ..., 3] > 200) & (raster[idx][260:, ..., 3] > 200)
                top_diff = float(np.abs(gpu[idx][:260][top_rows].astype(np.int16) - raster[idx][:260][top_rows].astype(np.int16)).mean()) if top_rows.any() else -1.0
                bot_diff = float(np.abs(gpu[idx][260:][bot_rows].astype(np.int16) - raster[idx][260:][bot_rows].astype(np.int16)).mean()) if bot_rows.any() else -1.0
                raise AssertionError((
                    kind, times[idx], 'top_diff=', top_diff, 'bot_diff=', bot_diff,
                    'first_solid=', tuple(int(v) for v in ys[0]),
                    'gpu_first=', tuple(int(v) for v in gpu[idx][tuple(ys[0])]),
                    'ras_first=', tuple(int(v) for v in raster[idx][tuple(ys[0])]),
                    'gpu_last=', tuple(int(v) for v in gpu[idx][tuple(ys[-1])]),
                    'ras_last=', tuple(int(v) for v in raster[idx][tuple(ys[-1])]),
                ))
        assert not np.array_equal(solid_gpu[0], gpu[0]), kind
        # Static surfaces keep fixed lighting and geometry; other materials animate.
        if kind not in {'inverse_grunge', 'crumpled_foil'}:
            assert not np.array_equal(gpu[0], gpu[1]), kind
        outputs[kind] = gpu[0]

    # Each material has a distinct appearance.
    kinds = list(outputs)
    for i in range(len(kinds)):
        for j in range(i + 1, len(kinds)):
            assert not np.array_equal(outputs[kinds[i]], outputs[kinds[j]]), (kinds[i], kinds[j])

    # Static speed_pct=0 produces identical frames across time, and glyph space differs from line space.
    def _static_chrome(space: str):
        mat = PaintFill(
            mode='material',
            color='#FFE699FF',
            gradient_space=space,
            material_kind='chrome',
            material_speed_pct=0,
            material_scale_pct=130,
        )
        same_phase = replace(base_style.karaoke_colors.before, text=mat)
        return upper_ir(
            binary,
            (
                track,
                replace(
                    base_style,
                    entry_anim='none',
                    exit_anim='none',
                    ruby_colors_follow_main=True,
                    karaoke_colors=replace(base_style.karaoke_colors, before=same_phase, after=same_phase),
                ),
            ),
            1,
        )

    static_times = (200, 250)
    static_line, _ = render_skia(binary, _static_chrome('line'), static_times)
    static_glyph, _ = render_skia(binary, _static_chrome('glyph'), static_times)
    assert static_glyph[0][..., 3].max() > 128
    assert np.array_equal(static_glyph[0], static_glyph[1])
    assert not np.array_equal(static_line[0], static_glyph[0])


@pytest.mark.parametrize('space', ['line', 'glyph'])
@pytest.mark.parametrize('role', [False, True])
@pytest.mark.parametrize('dpr', [1, 1.5])
def test_inverse_grunge_keeps_marks_fixed_as_the_wipe_inverts_them(binary, reading, space, role, dpr):
    track, style = reading
    track = replace(track, rubies=[])
    if role:
        track = replace(track, lines=[replace(track.lines[0], chars=[
            replace(char, role_label='ink') for char in track.lines[0].chars])])
    style = replace(style, karaoke_anim='none', entry_anim='none', exit_anim='none', scanline_enabled=False,
                    stroke_width_px=0, stroke2_enabled=False, decoration_kind='none', decoration_kind_before='none')
    black = PaintFill(mode='material', color='#000000', material_kind='inverse_grunge', gradient_space=space)
    white = replace(black, color='#FFFFFF')
    palettes = [colors('#000000', '#000000'), colors('#FFFFFF', '#FFFFFF'), colors('#000000', '#FFFFFF')]
    for index, (before, after) in enumerate(((black, black), (white, white), (black, white))):
        palettes[index] = replace(palettes[index], before=replace(palettes[index].before, text=before),
                                  after=replace(palettes[index].after, text=after))
    palettes.append(colors('#000000', '#FFFFFF'))  # Locate each fully swept pixel without material noise.
    irs = []
    for palette in palettes:
        look = replace(style, karaoke_colors=palette,
                       custom_style_schemes={'ink': SubtitleStyleScheme(karaoke_colors=palette)} if role else {})
        irs.append(upper_ir(binary, (track, look), dpr))
    times = [299, 550, 1100, 2300]
    results = []
    for target in ('gpu', 'raster'):
        variants = []
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            for generation, ir in enumerate(irs, 1):
                configure(process, ir)
                frames, _ = collect(process, times, generation=generation)
                variants.append(frames)
        dark, light, swept, phases = (np.array(frames) for frames in variants)
        assert np.array_equal(dark[0], dark[-1]) and np.array_equal(light[0], light[-1])
        covered = (dark[0, ..., 3] > 250) & (light[0, ..., 3] > 250)
        assert covered.any()
        inverse_error = np.abs(dark[0, covered, :3].astype(int) + light[0, covered, :3].astype(int) - 255)
        assert inverse_error.max() <= 2, (target, inverse_error.max())
        assert .03 < (dark[0, covered, 0] > 127).mean() < .4
        for index, phase in enumerate(phases):
            stable = covered & ((phase[..., 0] == 0) | (phase[..., 0] == 255))
            expected = np.where((phase[..., :1] > 127), light[index, ..., :3], dark[index, ..., :3])
            error = np.abs(swept[index, ..., :3].astype(int) - expected.astype(int))[stable]
            assert error.max() <= 2, (target, times[index], error.max())
        results.append(swept)
    assert np.abs(premultiplied(results[0]) - premultiplied(results[1])).mean() < .2


@pytest.mark.parametrize('kind', ['crumpled_foil'])
@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_static_surfaces_ignore_stored_speed_and_absolute_time(binary, reading, kind, target):
    track, style = reading
    track = replace(track, rubies=[])
    style = replace(style, karaoke_anim='none', entry_anim='none', exit_anim='none', scanline_enabled=False,
                    stroke_width_px=0, stroke2_enabled=False, decoration_kind='none', decoration_kind_before='none')
    outputs = []
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for generation, speed in enumerate((0, 200), 1):
            fill = PaintFill(mode='material', color='#806A82BD', material_kind=kind, material_speed_pct=speed)
            palette = style.karaoke_colors
            palette = replace(palette, before=replace(palette.before, text=fill), after=replace(palette.after, text=fill))
            configure(process, upper_ir(binary, (track, replace(style, karaoke_colors=palette)), 1.5))
            frames, _ = collect(process, [200, 250, 2300, 250], generation=generation)
            assert frames[0][..., 3].any()
            assert all(np.array_equal(frames[0], frame) for frame in frames[1:])
            outputs.append(frames[0])
    assert np.array_equal(*outputs)


@pytest.mark.parametrize('kind', ['crumpled_foil', 'satin', 'flowing_ice', 'lava_embers', 'water_surface'])
@pytest.mark.parametrize('dpr', [1, 1.5])
@pytest.mark.parametrize('space,role', [('line', False), ('glyph', True)])
def test_textured_material_wipe_freeze_alpha_and_seek(binary, reading, kind, dpr, space, role):
    track, style = reading
    track = replace(track, rubies=[])
    if role:
        track = replace(track, lines=[replace(track.lines[0], chars=[
            replace(char, role_label='surface') for char in track.lines[0].chars])])
    style = replace(style, karaoke_anim='none', entry_anim='none', exit_anim='none', scanline_enabled=False,
                    stroke_width_px=0, stroke2_enabled=False, decoration_kind='none', decoration_kind_before='none')
    before = PaintFill(mode='material', color='#80D7A639', material_kind=kind,
                       material_speed_pct=0, material_scale_pct=150, gradient_space=space)
    after = replace(before, color='#805A9BC7')
    palettes = []
    for a, b in ((before, before), (after, after), (before, after)):
        palette = style.karaoke_colors
        palettes.append(replace(palette, before=replace(palette.before, text=a), after=replace(palette.after, text=b)))
    palettes.append(colors('#000000', '#FFFFFF'))
    irs = [upper_ir(binary, (track, replace(style, karaoke_colors=palette,
            custom_style_schemes={'surface': SubtitleStyleScheme(karaoke_colors=palette)} if role else {})), dpr)
           for palette in palettes]
    times = [299, 550, 1100, 2300, 550]
    outputs = []
    for target in ('gpu', 'raster'):
        variants = []
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            for generation, ir in enumerate(irs, 1):
                configure(process, ir)
                frames, _ = collect(process, times, generation=generation)
                assert np.array_equal(frames[1], frames[4])
                variants.append(np.array(frames))
        unsung, sung, wiped, phases = variants
        assert np.array_equal(unsung[0], unsung[3]) and np.array_equal(sung[0], sung[3])
        covered = phases[0, ..., 3] > 250
        assert covered.any()
        assert (unsung[:, covered, 3] == 128).all() and (sung[:, covered, 3] == 128).all()
        for index, phase in enumerate(phases):
            stable = covered & ((phase[..., 0] == 0) | (phase[..., 0] == 255))
            expected = np.where(phase[..., :1] > 127, sung[index], unsung[index])
            error = abs(premultiplied(wiped[index])[stable] - premultiplied(expected)[stable])
            assert error.max() <= 2, (kind, target, times[index], error.max())
        outputs.append(wiped)
    occupied = (outputs[0][..., 3] > 0) | (outputs[1][..., 3] > 0)
    assert abs(premultiplied(outputs[0])[occupied] - premultiplied(outputs[1])[occupied]).mean() < 1


@pytest.mark.parametrize('color,equal_channels,dominant', [
    ('#0000FF', (0, 1), 2), ('#00FF00', (0, 2), 1), ('#00FFFF', (1, 2), 2),
])
@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_lava_cracks_follow_authored_hue_in_native_frames(binary, reading, color, equal_channels, dominant, target):
    track, style = reading
    fill = PaintFill(mode='material', color=color, material_kind='lava_embers')
    palette = style.karaoke_colors
    palette = replace(palette, before=replace(palette.before, text=fill), after=replace(palette.after, text=fill))
    style = replace(style, karaoke_colors=palette, karaoke_anim='none', entry_anim='none', exit_anim='none',
                    scanline_enabled=False, stroke_width_px=0, stroke2_enabled=False,
                    decoration_kind='none', decoration_kind_before='none')
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (replace(track, rubies=[]), style), 1.5))
        frames, _ = collect(process, [550, 1100, 2300])
    for frame in frames:
        pixels = frame[frame[..., 3] > 250, :3].astype(int)
        assert pixels.size and pixels[:, dominant].max() > 150
        a, b = equal_channels
        assert abs(pixels[:, a] - pixels[:, b]).max() <= 2
        assert (pixels[:, dominant:dominant + 1] >= pixels - 2).all()


@pytest.mark.parametrize('material_kind', [None, 'crumpled_foil', 'satin', 'flowing_ice', 'lava_embers'])
def test_skia_surface_material_compatible_with_particles_signals_scanline_and_decor(binary, reading, material_kind):
    """材质在粒子继承装饰、扫字线、指示灯、音量柱、阴影发光与行动画组合下均不触发 Skia 回退。"""
    from krok_helper.subtitle_render.domain.paint import PaintFill
    from test_subtitle_skia_outline_ruby import render_skia

    track, style = reading
    mat_before = PaintFill(
        mode='material',
        color='#FF88CCFF',
        gradient_space='line',
        material_kind=material_kind or 'chrome',
        material_speed_pct=60,
        material_scale_pct=110,
    )
    mat_after = PaintFill(
        mode='material',
        color='#FFFF77AA',
        gradient_space='line',
        material_kind=material_kind or 'iridescent',
        material_speed_pct=85,
        material_scale_pct=135,
    )
    mat_stroke = PaintFill(
        mode='material',
        color='#FF223344',
        gradient_space='line',
        material_kind=material_kind or 'halftone',
        material_speed_pct=40,
        material_scale_pct=100,
    )
    mat_decor = PaintFill(
        mode='material',
        color='#AA3355FF',
        gradient_space='line',
        material_kind=material_kind or 'sparkle',
        material_speed_pct=50,
        material_scale_pct=100,
    )
    full_colors = replace(
        style.karaoke_colors,
        before=replace(
            style.karaoke_colors.before,
            text=mat_before,
            stroke=mat_stroke,
            shadow=mat_decor,
            glow=mat_decor,
        ),
        after=replace(
            style.karaoke_colors.after,
            text=mat_after,
            stroke=mat_stroke,
            shadow=mat_decor,
            glow=mat_decor,
        ),
    )

    combos = [
        # 1) 唱字星星粒子 + 继承后态材质与描边装饰 + Utopia 走字 + 渐入渐出 + 扫字线 + 发光阴影
        replace(
            style,
            karaoke_colors=full_colors,
            karaoke_anim='utopia',
            entry_anim='fade',
            exit_anim='fade',
            scanline_enabled=True,
            scanline_mode='color',
            scanline_shape='band',
            sing_fx='twinkle',
            fx_particle_color_mode='follow_after',
            fx_particle_color_layers='full',
            stroke_width_px=2,
            decoration_kind='both',
            shadow_offset_x=2,
            shadow_offset_y=2,
            glow_before_radius_px=6,
            glow_after_radius_px=8,
        ),
        # 2) 波纹粒子 + 跟随角色/自动外观的指示灯与音量柱 + 滑入滑出
        replace(
            style,
            karaoke_colors=full_colors,
            karaoke_anim='none',
            entry_anim='slide_in',
            exit_anim='slide_out',
            sing_fx='ripple',
            fx_particle_color_mode='follow_after',
            fx_particle_color_layers='full',
            lit_enabled=True,
            lit_appearance_mode='auto',
            volume_enabled=True,
            volume_appearance_mode='auto',
            stroke_width_px=2,
            decoration_kind='shadow',
            shadow_offset_x=2,
            shadow_offset_y=2,
        ),
        # 3) 扫字线粒子 + 火焰唱字粒子 + 花瓣入场（三路粒子全部继承材质与装饰）
        replace(
            style,
            karaoke_colors=full_colors,
            karaoke_anim='utopia',
            entry_anim='petal',
            exit_anim='none',
            scanline_enabled=True,
            scanline_mode='color',
            scanline_shape='band',
            scanline_effect='star4',
            scanline_effect_color_mode='follow_after',
            scanline_effect_color_layers='full',
            sing_fx='flame',
            fx_particle_color_mode='follow_after',
            fx_particle_color_layers='full',
            anim_fx_color_mode='follow_after',
            anim_fx_color_layers='full',
            stroke_width_px=2,
            decoration_kind='glow',
            glow_before_radius_px=5,
            glow_after_radius_px=7,
        ),
    ]
    for combo in combos:
        ir = upper_ir(binary, (track, combo), 1)
        gpu, raster = render_skia(binary, ir, (650, 1100))
        assert gpu[0][..., 3].max() > 128
        assert raster[0][..., 3].max() > 128

