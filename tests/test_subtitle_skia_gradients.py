"""Body gradients use the authored before/after fills and one line-wide domain."""
from dataclasses import replace
import copy
import json

import numpy as np
import pytest

from test_subtitle_skia_line_fade import (
    application, binary, project, ir_for, collect, configure, selection, premultiplied,
)
from test_subtitle_skia_primary_outline import within_one_pixel
from test_subtitle_skia_reverse import source as clock_source
from test_subtitle_skia_outline_ruby import annotated, mixed, pages, prepared_source, reading, source, upper_ir
from krok_helper.subtitle_render.domain.models import LineAnimationOverride
from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.domain.timing import RubyAnnotation, TimingChar
from krok_helper.subtitle_render.native.sidecar import NativeRendererError
from skia_reference import SkiaRasterReference
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from scripts.subtitle_gpu_baseline.policy import COMPARISON_BUDGETS


MODES = ('gradient_horizontal', 'gradient_vertical', 'split_vertical')
TIMES = [0, 200, 400, 750, 1100, 1550, 1800, 2200, 3000]


def gradient_source(project, mode, translucent=False):
    track, style = clock_source(project, 'plain')
    track = replace(track, lines=[replace(track.lines[0], wipe_reverse=False)])
    before, after = style.karaoke_colors.before, style.karaoke_colors.after
    colors = replace(
        style.karaoke_colors,
        # 本组用例验证整行映射，显式指定范围以独立于新工程的单字默认值。
        before=replace(before, text=PaintFill(mode=mode, gradient_space='line', start_color='#E04418', end_color='#179BCA',
                                             split_stops=[(0, '#E04418'), (50, '#179BCA')])),
        after=replace(after, text=PaintFill(mode=mode, gradient_space='line', start_color='#28CB53', end_color='#BB37AF',
                                           split_stops=[(0, '#28CB53'), (50, '#BB37AF')])),
    )
    if translucent:
        colors = replace(
            colors,
            before=replace(colors.before, text=replace(colors.before.text, start_color='#80E04418', end_color='#E0179BCA')),
            after=replace(colors.after, text=replace(colors.after.text, start_color='#6028CB53', end_color='#C0BB37AF')),
        )
    return track, replace(style, karaoke_colors=colors, right_to_left=False)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('karaoke', ['none', 'utopia'])
def test_upper_ruby_stays_independent_of_body_gradient(binary, reading, target, karaoke):
    track, style = reading
    style = replace(style, karaoke_anim=karaoke)
    gradient = PaintFill(mode='gradient_horizontal', start_color='#FFFFAA00', end_color='#FF0044FF')
    colors = replace(style.karaoke_colors, before=replace(style.karaoke_colors.before, text=gradient))
    ir = upper_ir(binary, (track, replace(style, karaoke_colors=colors)), 1)
    plain = upper_ir(binary, (track, style), 1)
    assert 'p06_ruby_main_paint' in ir['required_features']
    assert ('p06_utopia_main_paint' in ir['required_features']) == (karaoke == 'utopia')
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, plain)
        ruby, _ = collect(process, [150])
        configure(process, ir)
        painted, _ = collect(process, [150], generation=2)
        replay, _ = collect(process, [150], generation=2)
    region = ruby[0][..., 3] > 16
    assert region.any() and np.array_equal(painted[0][region], ruby[0][region])
    assert np.count_nonzero(painted[0][..., 3] > 16) > np.count_nonzero(region)
    assert np.array_equal(replay[0], painted[0])


@pytest.mark.parametrize('effect', ['fade', 'scanline', 'utopia'])
def test_gradient_effect_on_unannotated_row_works_with_another_rows_ruby(binary, reading, effect):
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_scanline import band
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = reading
    ramp = PaintFill(mode='gradient_vertical', start_color='#FFCC40', end_color='#307AEA')
    colors = style.karaoke_colors
    style = replace(style, karaoke_colors=replace(colors, before=replace(colors.before, text=ramp)),
                    entry_anim='none', exit_anim='none', karaoke_anim='none', scanline_enabled=False)
    if effect == 'scanline':
        style = band(style)
    first, = track.lines
    first = replace(first, display_end_override_ms=2600, animation_override=LineAnimationOverride(scanline_enabled=False))
    second = replace(first, track_line_index=1, break_before='page',
                     chars=[replace(char, start_ms=char.start_ms + 3800) for char in first.chars],
                     end_ms=5900, display_start_override_ms=3500, display_end_override_ms=6000,
                     animation_override=LineAnimationOverride(
                         entry_anim='fade' if effect == 'fade' else 'none',
                         entry_duration_ms=600 if effect == 'fade' else 0,
                         scanline_enabled=effect == 'scanline',
                         karaoke_anim='utopia' if effect == 'utopia' else 'none'))
    track = replace(track, lines=[first, second])
    ir = upper_ir(binary, (track, style), 1)
    assert [bool(line['ruby_groups']) for line in ir['skia_layout']['lines']] == [True, False]
    feature = 'p06_unannotated_singing_paints' if effect == 'utopia' else f'p06_unscaled_paint_{effect}'
    assert {'p06_ruby_main_paint', feature} <= set(ir['required_features'])
    times = (450, 1300, 3600, 3800, 4200, 4850)
    gpu, raster = render_skia(binary, ir, times)

    reference = None
    from skia_reference import render_raster_reference

    without_effect = replace(track, lines=[first, replace(second, animation_override=first.animation_override)])
    refs = []
    for source_track in (track, without_effect):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, style, times, force_warp=False, track=source_track,
                                       width=640, height=360, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    reference, control = refs
    assert all(np.array_equal(a, b) for a, b in zip(reference[:2], control[:2], strict=True))
    assert any(not np.array_equal(a, b) for a, b in zip(reference[2:], control[2:], strict=True))
    assert_glow_parity(times, reference, gpu, raster, ('gradient_on_unannotated_row', effect), check_p00_edges=True)


@pytest.mark.parametrize('mode', [*MODES, 'image'])
@pytest.mark.parametrize('karaoke', ['none', 'utopia'])
def test_p00_ruby_with_main_paint_matches_actual_gpu(binary, application, tmp_path, mode, karaoke):
    from scripts.subtitle_gpu_baseline.cases import build_cases, representative_style
    from skia_reference import render_raster_reference
    from test_subtitle_skia_static_glow import assert_glow_parity

    case = next(case for case in build_cases(tmp_path) if case.case_id == f'paint_{mode}')
    style = replace(case.style, karaoke_anim=karaoke, ruby_colors_follow_main=False,
                    ruby_karaoke_colors=representative_style().karaoke_colors)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, case.timestamps_ms, force_warp=False,
                                   track=case.track, width=1920, height=1080, dpr=1, realization_enabled=False)
    reference = [np.frombuffer(p, np.uint8).reshape(1080, 1920, 4) for p in raw]
    rendered = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            process.configure(case.track, style, width=1920, height=1080, fps=60)
            frames, _ = collect(process, case.timestamps_ms)
            rendered.append(frames)
    assert_glow_parity(case.timestamps_ms, reference, *rendered, case.case_id, check_p00_edges=True)


def test_utopia_transparent_body_image_keeps_its_cutouts_between_outlines(binary, application, tmp_path):
    from scripts.subtitle_gpu_baseline.cases import build_cases, representative_style
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity
    from test_subtitle_skia_image_fills import pattern, write_png

    base = next(case for case in build_cases(tmp_path) if case.case_id == 'paint_image')
    texture = write_png(tmp_path / 'paint-with-alpha.png', pattern('transparent'))
    colors = base.style.karaoke_colors
    before = replace(colors.before, text=replace(colors.before.text, image_path=str(texture)))
    after = replace(colors.after, text=replace(colors.after.text, image_path=str(texture)))
    style = replace(base.style, karaoke_anim='utopia', ruby_colors_follow_main=False,
                    karaoke_colors=replace(colors, before=before, after=after),
                    ruby_karaoke_colors=representative_style().karaoke_colors)
    case = replace(base, case_id='utopia_paint_image_with_alpha', style=style)
    assert_ruby_transition_gpu_parity(binary, case, (600, 1230, 1500, 2350, 2600, 3550, 4250, 4600))


@pytest.mark.parametrize('mode', MODES)
def test_p00_inherited_ruby_gradients_match_actual_gpu(binary, application, tmp_path, mode):
    from scripts.subtitle_gpu_baseline.cases import build_cases
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    case = next(case for case in build_cases(tmp_path) if case.case_id == f'paint_{mode}')
    times = tuple(sorted({*case.timestamps_ms, 3300, 3430, 3520, 3750, 4111, 4490, 4520}))
    assert_ruby_transition_gpu_parity(binary, case, times)


@pytest.mark.parametrize('texture', ['original', 'transparent'])
def test_p00_inherited_ruby_image_matches_actual_gpu(binary, application, tmp_path, texture):
    from scripts.subtitle_gpu_baseline.cases import build_cases
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity
    from test_subtitle_skia_image_fills import pattern, write_png

    case = next(case for case in build_cases(tmp_path) if case.case_id == 'paint_image')
    if texture == 'transparent':
        image = write_png(tmp_path / 'inherited-alpha.png', pattern(texture))
        colors = case.style.karaoke_colors
        before = replace(colors.before, text=replace(colors.before.text, image_path=str(image)))
        after = replace(colors.after, text=replace(colors.after.text, image_path=str(image)))
        case = replace(case, case_id='inherited_ruby_alpha_image',
                       style=replace(case.style, karaoke_colors=replace(colors, before=before, after=after)))
    times = tuple(sorted({*case.timestamps_ms, 3430, 3520, 3750, 4111, 4490, 4520}))
    assert_ruby_transition_gpu_parity(binary, case, times)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_ruby_gradient_can_use_its_ink_or_the_shared_body_domain(binary, reading, target):
    track, style = reading
    # 共享正文包围盒只在整行范围内有效。
    shades = PaintFill(mode='gradient_horizontal', gradient_space='line', start_color='#FFDD1100', end_color='#FF2211DD')
    body = replace(style.karaoke_colors, before=replace(style.karaoke_colors.before, text=shades))
    ruby = replace(style.ruby_karaoke_colors, before=replace(style.ruby_karaoke_colors.before, text=shades))
    style = replace(style, karaoke_anim='utopia', karaoke_colors=body, ruby_karaoke_colors=ruby)
    layout = [upper_ir(binary, (track, replace(style, ruby_horizontal_gradient_with_main=share)), 1)
              for share in (False, True)]
    feature = 'p06_ruby_fill_gradient'
    assert all(feature in ir['required_features'] for ir in layout)
    assert layout[0]['skia_layout']['lines'] == layout[1]['skia_layout']['lines']
    units = layout[0]['skia_layout']['lines'][0]['ruby_groups'][0]['units']
    cutoff = round(max(unit['baseline_y'] + unit['metrics']['ink'][3] for unit in units)) + 2
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, layout[0])
        local, _ = collect(process, [150])
        configure(process, layout[1])
        shared, _ = collect(process, [150, 500, 150], generation=2)
        replay, _ = collect(process, [150], generation=2)
    assert np.array_equal(shared[0], shared[-1]) and np.array_equal(shared[0], replay[0])
    assert np.array_equal(local[0][..., 3], shared[0][..., 3])
    assert np.array_equal(local[0][cutoff:], shared[0][cutoff:])
    assert not np.array_equal(local[0][:cutoff], shared[0][:cutoff])


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_inherited_ruby_image_uses_shared_texture_and_missing_asset_fallback(binary, reading, tmp_path, target):
    from test_subtitle_skia_image_fills import pattern, write_png

    track, style = reading
    texture = write_png(tmp_path / 'body-and-ruby.png', pattern('transparent'))
    style = replace(style, karaoke_anim='utopia', ruby_colors_follow_main=True, ruby_karaoke_colors=None)

    def layout(fill):
        colors = replace(style.karaoke_colors, before=replace(style.karaoke_colors.before, text=fill))
        return upper_ir(binary, (track, replace(style, karaoke_colors=colors)), 1)

    image = PaintFill(mode='image', color='#FF822ADA', image_path=str(texture))
    present = layout(image)
    missing = layout(replace(image, image_path=str(tmp_path / 'missing.png')))
    solid = layout(PaintFill(color=image.color))
    assert 'p06_ruby_fill_image' in present['required_features']
    units = present['skia_layout']['lines'][0]['ruby_groups'][0]['units']
    cutoff = round(max(unit['baseline_y'] + unit['metrics']['ink'][3] for unit in units)) + 2
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, present)
        actual, _ = collect(process, [150, 500, 150])
        configure(process, missing)
        fallback, _ = collect(process, [150], generation=2)
        configure(process, solid)
        expected, _ = collect(process, [150], generation=3)
    assert np.array_equal(actual[0], actual[-1])
    assert fallback[0][:cutoff].any() and np.array_equal(fallback, expected)
    assert not np.array_equal(actual[0][:cutoff], expected[0][:cutoff])


def independently_painted_reading(reading, tmp_path):
    from test_subtitle_skia_image_fills import pattern, write_png
    from test_subtitle_skia_roles import colors

    track, style = reading
    texture = write_png(tmp_path / 'reading.png', pattern('opaque'))
    palette = colors('#FFE6A0', '#8CF0E6')
    before = replace(palette.before, text=PaintFill(
        mode='gradient_horizontal', start_color='#F95831', end_color='#325BF2'))
    after = replace(palette.after, text=PaintFill(mode='image', image_path=str(texture)))
    return track, replace(style, karaoke_anim='none', ruby_colors_follow_main=False,
                          ruby_karaoke_colors=replace(palette, before=before, after=after))


def test_independent_ruby_paint_uses_separate_phases_and_preserves_scene(binary, reading, tmp_path):
    ir = upper_ir(binary, independently_painted_reading(reading, tmp_path), 1)
    feature = 'p06_independent_ruby_fill'
    assert feature in ir['required_features']
    assert 'p06_body_gradient' not in ir['required_features'] and 'p06_image_fill' not in ir['required_features']
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [550, 1100, 2300])
        replay, _ = collect(process, [2300, 1100, 550], generation=2)
    assert np.array_equal(frames, replay[::-1])
    assert all(frame.any() for frame in frames)


def test_independent_ruby_paints_match_gpu_raster(binary, reading, tmp_path):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = independently_painted_reading(reading, tmp_path)
    times = (550, 1100, 1700, 2300)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, realization_enabled=False)
    refs = [np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw]
    gpu, raster = render_skia(binary, upper_ir(binary, (track, style), 1), times)
    assert_glow_parity(times, refs, gpu, raster, 'independent_ruby_paint', check_p00_edges=True)


@pytest.mark.parametrize('mode', MODES)
@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_gradient_uses_one_domain_and_replays(binary, project, mode, target, tmp_path):
    ir = ir_for(binary, gradient_source(project, mode), dpr=1.5)
    assert 'p06_body_gradient' in ir['required_features']
    bounds = ir['skia_layout']['lines'][0]['body_gradient_bounds']
    assert bounds[0] < bounds[2] and bounds[1] < bounds[3]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [*TIMES, 750])
    assert np.array_equal(frames[3], frames[-1])
    before, after = frames[0], frames[TIMES.index(2200)]
    assert not frames[-2][..., 3].any()
    for frame in (before, after):
        y, x = np.where(frame[..., 3] == 255)
        assert x.size > 50
        if mode == 'gradient_horizontal':
            midpoint = (x.max() + x.min()) / 2
            axis = x
        else:
            midpoint = (y.max() + y.min()) / 2
            axis = y
        left, right = frame[y[axis < midpoint], x[axis < midpoint], :3], frame[y[axis > midpoint], x[axis > midpoint], :3]
        assert abs(left.mean(axis=0) - right.mean(axis=0)).max() > 35
    assert not np.array_equal(before, after)
    if mode == 'gradient_horizontal' and target == 'gpu':
        (tmp_path / 'body-gradient-layout.json').write_text(json.dumps({
            'features': ir['required_features'], 'line': ir['skia_layout']['lines'][0],
        }, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('mode,translucent', [*((mode, False) for mode in MODES),
                                               ('gradient_horizontal', True), ('gradient_vertical', True)])
def test_gradient_matches_gpu_raster(binary, project, mode, translucent):
    from skia_reference import render_raster_reference

    track, style = gradient_source(project, mode, translucent)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(TIMES), force_warp=False, track=track,
                                   width=640, height=360, dpr=1.5, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(540, 960, 4) for p in raw]
    ir = ir_for(binary, (track, style), dpr=1.5)
    results = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, TIMES)
        results.append(frames)
    budget = COMPARISON_BUDGETS['image_categories']['text']
    for t, raster_ref, gpu, raster in zip(TIMES, refs, *results, strict=True):
        for name, a, b in (('reference', raster_ref, gpu), ('raster', gpu, raster)):
            ma, mb = a[..., 3] > 16, b[..., 3] > 16
            union = ma | mb
            if not union.any():
                continue
            assert ma.any() and mb.any(), (mode, name, t)
            assert within_one_pixel(ma, mb), (mode, name, t, 'ink')
            assert (ma & mb).sum() / union.sum() >= budget['min_alpha_iou'], (mode, name, t, 'mask')
            diff = abs(premultiplied(a)[union] - premultiplied(b)[union])
            assert diff.mean() <= budget['max_union_channel_mae'], (mode, name, t, diff.mean())
            assert np.percentile(diff, 95) <= budget['max_union_p95'], (mode, name, t, np.percentile(diff, 95))


@pytest.mark.parametrize('mutation', ['bounds'])
def test_invalid_gradient_keeps_previous_scene(binary, project, mutation):
    ir = ir_for(binary, gradient_source(project, 'gradient_horizontal'))
    bad = copy.deepcopy(ir)
    if mutation == 'feature':
        bad['required_features'].remove('p06_body_gradient')
    else:
        bad['skia_layout']['lines'][0]['body_gradient_bounds'] = [1, 2, 0, 3]
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        before, _ = collect(process, [750])
        with pytest.raises(NativeRendererError):
            configure(process, bad)
        after, _ = collect(process, [750], generation=2)
    assert np.array_equal(before, after)


def layer_paint(mode, start, end):
    if mode == 'solid':
        return PaintFill(color=start)
    return PaintFill(mode=mode, start_color=start, end_color=end, split_stops=[(0, start), (50, end)])


# (body, outline, outer ring); translucent stops exercise the existing GPU's body protection.
OUTLINE_CASES = {
    'primary': ('solid', 'gradient_horizontal', None),
    'secondary': ('solid', 'solid', 'gradient_vertical'),
    'body_padded': ('gradient_vertical', 'solid', 'solid'),
    'all': ('split_vertical', 'gradient_vertical', 'gradient_horizontal'),
    'translucent': ('gradient_horizontal', 'gradient_vertical', 'solid'),
}


def outline_gradient_source(project, case):
    body, outline, outer = OUTLINE_CASES[case]
    track, style = gradient_source(project, body if body != 'solid' else 'gradient_horizontal',
                                   translucent=case == 'translucent')
    alpha = '#A0' if case == 'translucent' else '#FF'
    colors = style.karaoke_colors
    before, after = colors.before, colors.after
    if body == 'solid':
        before, after = replace(before, text=PaintFill(color='#FFFF0000')), replace(after, text=PaintFill(color='#FF00FF00'))
    before = replace(before, stroke=layer_paint(outline, alpha + '2040E0', alpha + 'F0D020'))
    after = replace(after, stroke=layer_paint(outline, alpha + 'E02090', alpha + '20E0E0'))
    if outer:
        before = replace(before, stroke2=layer_paint(outer, '#FF102060', '#FFE0E0E0'))
        after = replace(after, stroke2=layer_paint(outer, '#FF601020', '#FF30A040'))
    return track, replace(style, karaoke_colors=replace(colors, before=before, after=after), stroke_width_px=5,
                          stroke2_enabled=outer is not None, stroke2_width_px=4 if outer else 0)


def test_whole_cell_switch_uses_body_and_outline_gradients(binary, project):
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = outline_gradient_source(project, 'all')
    style = replace(style, karaoke_anim='no_wipe')
    ir = upper_ir(binary, (track, style), 1)
    assert {'p06_body_gradient', 'p06_outline_gradient', 'p07_no_wipe'} <= set(ir['required_features'])
    _, end = ir['track']['lines'][0]['resolved_intervals'][0]
    times = (end - 100, end - 1, end, end + 1, end + 2, 1550)
    gpu, raster = render_skia(binary, ir, times)
    assert np.array_equal(gpu[0], gpu[1])
    assert not np.array_equal(gpu[1], gpu[2])
    assert np.array_equal(gpu[3], gpu[4])
    reference = None
    from skia_reference import render_raster_reference

    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, realization_enabled=False)
    reference = [np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw]
    assert_glow_parity(times, reference, gpu, raster, 'whole_cell_gradient', check_p00_edges=True)


def assert_text_parity(refs, results, sample):
    budget = COMPARISON_BUDGETS['image_categories']['text']
    for t, raster_ref, gpu, raster in zip(TIMES, refs, *results, strict=True):
        for name, a, b in (('reference', raster_ref, gpu), ('raster', gpu, raster)):
            ma, mb = a[..., 3] > 16, b[..., 3] > 16
            union = ma | mb
            if not union.any():
                continue
            assert ma.any() and mb.any(), (*sample, name, t)
            assert within_one_pixel(ma, mb), (*sample, name, t, 'ink')
            assert (ma & mb).sum() / union.sum() >= budget['min_alpha_iou'], (*sample, name, t, 'mask')
            diff = abs(premultiplied(a)[union] - premultiplied(b)[union])
            assert diff.mean() <= budget['max_union_channel_mae'], (*sample, name, t, diff.mean())
            assert np.percentile(diff, 95) <= budget['max_union_p95'], (*sample, name, t, np.percentile(diff, 95))


@pytest.mark.parametrize('case', list(OUTLINE_CASES))
@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_outline_gradients_declare_capability_and_replay(binary, project, case, target, tmp_path):
    track, style = outline_gradient_source(project, case)
    ir = ir_for(binary, (track, style), dpr=1.5)
    features = ir['required_features']
    assert {'p06_body_gradient', 'p06_outline_gradient', 'p06_primary_solid_outline'} <= set(features)
    assert ('p06_secondary_solid_outline' in features) == (OUTLINE_CASES[case][2] is not None)
    solid = ir_for(binary, (track, replace(style, karaoke_colors=replace(
        style.karaoke_colors,
        before=replace(style.karaoke_colors.before, text=PaintFill(color='#FFFF0000'),
                       stroke=PaintFill(color='#FF2040E0'), stroke2=PaintFill(color='#FF102060')),
        after=replace(style.karaoke_colors.after, text=PaintFill(color='#FF00FF00'),
                      stroke=PaintFill(color='#FFE02090'), stroke2=PaintFill(color='#FF601020'))))), dpr=1.5)
    # Gradients change paint only: the same glyph geometry and clocks as solid outlines.
    line = dict(ir['skia_layout']['lines'][0])
    line.pop('body_gradient_bounds')
    assert line == solid['skia_layout']['lines'][0]
    assert ir['track']['lines'][0]['resolved_intervals'] == solid['track']['lines'][0]['resolved_intervals']
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [*TIMES, 750, 0])
        configure(process, solid)
        plain, _ = collect(process, TIMES, generation=2)
    assert np.array_equal(frames[3], frames[-2]) and np.array_equal(frames[0], frames[-1])
    for t, frame, reference in zip(TIMES, frames[:len(TIMES)], plain, strict=True):
        # Opaque shader and solid paint paths can round AA coverage differently.
        # Compare the alpha values themselves so one LSB at an edge is permitted
        # while shifted or missing outline pixels still fail.
        if case != 'translucent':
            delta = np.abs(frame[..., 3].astype(np.int16) - reference[..., 3].astype(np.int16))
            assert delta.max() <= 1, (case, t, int(delta.max()), int((delta > 1).sum()))
    assert not np.array_equal(frames[1], plain[1])
    if case == 'all' and target == 'gpu':
        (tmp_path / 'outline-gradient-layout.json').write_text(json.dumps({
            'features': features, 'line': ir['skia_layout']['lines'][0],
        }, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('case,dpr', [('primary', 1.5), ('secondary', 1.5), ('body_padded', 1.5), ('body_padded', 1),
                                      ('all', 1.5), ('all', 1), ('translucent', 1.5)])
def test_outline_gradient_matches_gpu_raster(binary, project, case, dpr):
    from skia_reference import render_raster_reference

    track, style = outline_gradient_source(project, case)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(TIMES), force_warp=False, track=track,
                                   width=640, height=360, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(round(360*dpr), round(640*dpr), 4) for p in raw]
    ir = ir_for(binary, (track, style), dpr=dpr)
    results = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, TIMES)
        results.append(frames)
    assert_text_parity(refs, results, (case, dpr))


@pytest.mark.parametrize('mutation', ['bounds'])
def test_invalid_outline_gradient_keeps_previous_scene(binary, project, mutation):
    ir = ir_for(binary, outline_gradient_source(project, 'all'))
    bad = copy.deepcopy(ir)
    if mutation == 'feature':
        bad['required_features'].remove('p06_outline_gradient')
    elif mutation == 'body_feature':
        bad['required_features'].remove('p06_body_gradient')
    else:
        del bad['skia_layout']['lines'][0]['body_gradient_bounds']
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        before, _ = collect(process, [750])
        with pytest.raises(NativeRendererError):
            configure(process, bad)
        after, _ = collect(process, [750], generation=2)
    assert before[0][..., 3].any() and np.array_equal(before, after)


def test_outline_gradient_with_roles_preserves_scene_if_capability_is_missing(binary, project):
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    track, style = outline_gradient_source(project, 'primary')
    style = replace(style, custom_style_schemes={'lead': SubtitleStyleScheme(font_size_px=70)})
    line = track.lines[0]
    track = replace(track, lines=[replace(line, chars=[replace(line.chars[0], role_label='lead'), *line.chars[1:]])])
    ir = ir_for(binary, (track, style))
    assert {'p06_role_body_paints', 'p06_role_outline_paints'} <= set(ir['required_features'])
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [600, 1500])
        replay, _ = collect(process, [1500, 600], generation=2)
    assert frames[0].any() and frames[1].any()
    np.testing.assert_array_equal(frames[0], replay[1])
    np.testing.assert_array_equal(frames[1], replay[0])


def _render_skia_pair(binary, ir, times=(750,)):
    results = {}
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, list(times))
        results[target] = frames
    return results['gpu'], results['raster']


def _assert_gpu_raster_close(gpu_frames, raster_frames, label):
    budget = COMPARISON_BUDGETS['image_categories']['text']
    for idx, (g, r) in enumerate(zip(gpu_frames, raster_frames, strict=True)):
        mg, mr = g[..., 3] > 16, r[..., 3] > 16
        union = mg | mr
        assert union.any(), (label, idx)
        assert (mg & mr).sum() / union.sum() >= budget['min_alpha_iou'], (label, idx)
        diff = np.abs(premultiplied(g)[union] - premultiplied(r)[union])
        assert diff.mean() <= budget['max_union_channel_mae'], (label, idx, float(diff.mean()))


def _style_with_text_fill(project, before_fill: PaintFill, after_fill: PaintFill | None = None, *, stroke_width_px: int = 0):
    track, style = clock_source(project, 'plain')
    track = replace(track, lines=[replace(track.lines[0], wipe_reverse=False)])
    after = after_fill or before_fill
    colors = replace(
        style.karaoke_colors,
        before=replace(style.karaoke_colors.before, text=before_fill, stroke=before_fill),
        after=replace(style.karaoke_colors.after, text=after, stroke=after),
    )
    return track, replace(style, karaoke_colors=colors, right_to_left=False, stroke_width_px=stroke_width_px)


def test_skia_angled_linear_and_split_gradients_gpu_raster_parity(binary, project):
    fill_0 = PaintFill(mode='gradient_horizontal', start_color='#FF0000', end_color='#0000FF')
    fill_45 = PaintFill(mode='gradient_horizontal', start_color='#FF0000', end_color='#0000FF', gradient_angle_deg=45.0)
    fill_90 = PaintFill(mode='gradient_vertical', start_color='#FF0000', end_color='#0000FF')
    split_90 = PaintFill(mode='split_vertical', split_stops=[(0, '#FF0000'), (50, '#0000FF')])
    split_45 = PaintFill(mode='split_vertical', split_stops=[(0, '#FF0000'), (50, '#0000FF')], gradient_angle_deg=45.0)

    rendered = {}
    for name, fill in (
        ('lin0', fill_0),
        ('lin45', fill_45),
        ('lin90', fill_90),
        ('split90', split_90),
        ('split45', split_45),
    ):
        ir = ir_for(binary, _style_with_text_fill(project, fill))
        gpu, raster = _render_skia_pair(binary, ir, times=(750,))
        _assert_gpu_raster_close(gpu, raster, name)
        rendered[name] = gpu[0]

    assert not np.array_equal(rendered['lin0'], rendered['lin45'])
    assert not np.array_equal(rendered['lin90'], rendered['lin45'])
    assert not np.array_equal(rendered['split90'], rendered['split45'])

    # Diagonal split should emit anti-aliased transition pixels (neither pure red nor pure blue)
    # on opaque interior text pixels.
    frame = rendered['split45']
    opaque = frame[..., 3] > 240
    assert opaque.any()
    r = frame[opaque, 2].astype(np.int16)
    b = frame[opaque, 0].astype(np.int16)
    blended = (r > 20) & (r < 235) & (b > 20) & (b < 235)
    assert blended.any(), 'Expected anti-aliased pixels along 45-degree diagonal split edge'


def test_skia_radial_gradient_and_ellipse_gpu_raster_parity(binary, project):
    centered = PaintFill(
        mode='gradient_radial',
        start_color='#FFFFFF',
        end_color='#0022FF',
        radial_center_x_pct=50.0,
        radial_center_y_pct=50.0,
        radial_radius_x_pct=50.0,
        radial_radius_y_pct=50.0,
    )
    shifted_ellipse = PaintFill(
        mode='gradient_radial',
        start_color='#FFFFFF',
        end_color='#0022FF',
        radial_center_x_pct=15.0,
        radial_center_y_pct=20.0,
        radial_radius_x_pct=120.0,
        radial_radius_y_pct=30.0,
    )
    gpu_c, raster_c = _render_skia_pair(binary, ir_for(binary, _style_with_text_fill(project, centered)))
    gpu_e, raster_e = _render_skia_pair(binary, ir_for(binary, _style_with_text_fill(project, shifted_ellipse)))
    _assert_gpu_raster_close(gpu_c, raster_c, 'radial_centered')
    _assert_gpu_raster_close(gpu_e, raster_e, 'radial_shifted_ellipse')
    assert not np.array_equal(gpu_c[0], gpu_e[0])

    # A stored linear angle is inactive. Only the dedicated ellipse rotation acts here.
    legacy = replace(shifted_ellipse, gradient_angle_deg=37)
    rotated = replace(legacy, radial_rotation_deg=37)
    gpu_l, _ = _render_skia_pair(binary, ir_for(binary, _style_with_text_fill(project, legacy)))
    gpu_r, raster_r = _render_skia_pair(binary, ir_for(binary, _style_with_text_fill(project, rotated)))
    _assert_gpu_raster_close(gpu_r, raster_r, 'radial_rotated')
    assert np.array_equal(gpu_l[0], gpu_e[0])
    assert not np.array_equal(gpu_r[0], gpu_e[0])


def test_skia_gradient_spaces_line_canvas_glyph_distinct_and_parity(binary, project):
    frames_by_space = {}
    for space in (None, 'line', 'canvas', 'glyph'):
        fill = PaintFill(mode='gradient_horizontal', start_color='#FF0000', end_color='#00FF00')
        if space is not None:
            fill = replace(fill, gradient_space=space)
        ir = ir_for(binary, _style_with_text_fill(project, fill, stroke_width_px=4))
        gpu, raster = _render_skia_pair(binary, ir, times=(750,))
        _assert_gpu_raster_close(gpu, raster, f'space_{space}')
        frames_by_space[space] = gpu[0]

    # 底层未指定范围时，实际输出与显式单字逐像素一致。
    assert np.array_equal(frames_by_space[None], frames_by_space['glyph'])
    assert not np.array_equal(frames_by_space['line'], frames_by_space['canvas'])
    assert not np.array_equal(frames_by_space['line'], frames_by_space['glyph'])
    assert not np.array_equal(frames_by_space['canvas'], frames_by_space['glyph'])


def test_skia_ruby_whole_line_vs_glyph_and_multi_role_isolation(binary, reading):
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme

    track, style = reading
    style = replace(style, karaoke_anim='none', ruby_colors_follow_main=True)
    frames = {}
    for space in ('line', 'glyph'):
        fill = PaintFill(
            mode='gradient_vertical',
            start_color='#FF0000',
            end_color='#0000FF',
            gradient_space=space,
        )
        colors = replace(
            style.karaoke_colors,
            before=replace(style.karaoke_colors.before, text=fill),
            after=replace(style.karaoke_colors.after, text=fill),
        )
        ir = upper_ir(binary, (track, replace(style, karaoke_colors=colors)), 1)
        gpu, raster = _render_skia_pair(binary, ir, times=(150,))
        _assert_gpu_raster_close(gpu, raster, f'ruby_space_{space}')
        frames[space] = gpu[0]

    # In 'line' mode ruby+main share one unified box; in 'glyph' mode each
    # main and ruby glyph uses its own tight box (ruby gets full red->blue).
    assert not np.array_equal(frames['line'], frames['glyph'])

    # Multi-role line: role A and role B each use their own role box, not the
    # whole line across other roles.
    radial = PaintFill(mode='gradient_radial', start_color='#FFFFFF', end_color='#0000FF', gradient_space='line')
    role_colors = replace(
        style.karaoke_colors,
        before=replace(style.karaoke_colors.before, text=radial),
        after=replace(style.karaoke_colors.after, text=radial),
    )
    role_style = replace(
        style,
        karaoke_colors=role_colors,
        custom_style_schemes={
            'role_b': SubtitleStyleScheme(
                karaoke_colors=replace(
                    style.karaoke_colors,
                    before=replace(style.karaoke_colors.before, text=PaintFill(color='#00FF00')),
                    after=replace(style.karaoke_colors.after, text=PaintFill(color='#00FF00')),
                ),
            ),
        },
    )
    line = track.lines[0]
    split_idx = max(1, len(line.chars) // 2)
    multi_chars = [
        ch if i < split_idx else replace(ch, role_label='role_b')
        for i, ch in enumerate(line.chars)
    ]
    multi_track = replace(track, lines=[replace(line, chars=multi_chars)])
    multi_ir = upper_ir(binary, (multi_track, role_style), 1)
    gpu_m, raster_m = _render_skia_pair(binary, multi_ir, times=(150,))
    _assert_gpu_raster_close(gpu_m, raster_m, 'multi_role_radial')

    # Single-role version with identical radial gradient on the whole line must
    # differ on the left half because role A's box excludes role B's span.
    single_ir = upper_ir(binary, (track, replace(style, karaoke_colors=role_colors)), 1)
    gpu_s, _ = _render_skia_pair(binary, single_ir, times=(150,))
    left_half_mask = (gpu_m[0][:, :320, 3] > 200) & (gpu_s[0][:, :320, 3] > 200)
    assert left_half_mask.any()
    assert not np.array_equal(gpu_m[0][:, :320][left_half_mask], gpu_s[0][:, :320][left_half_mask])





def _spot_in_ink_box(frame):
    """The bright spot's centroid as a fraction of the glyph's own ink box."""
    rgb = premultiplied(frame)[..., :3]
    ink = frame[..., 3] > 200
    spot = ink & (rgb.min(axis=2) > 200)
    assert ink.any() and spot.any(), 'the spot must lie on the glyph'
    ys, xs = np.nonzero(ink)
    left, top, width, height = xs.min(), ys.min(), xs.max() - xs.min() + 1, ys.max() - ys.min() + 1
    sy, sx = np.nonzero(spot)
    return np.array([(sx.mean() - left) / width, (sy.mean() - top) / height]), np.array([width, height])


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('layer', ['text', 'stroke'])
def test_glyph_space_gradient_moves_with_utopia_scaled_glyph(binary, project, target, layer):
    # A glyph-space paint is laid out over the glyph's own ink: while utopia
    # scales the glyph, its off-centre radial spot stays on the same part of it.
    # The outline ring lies outside the body: its spot reaches the glyph's edge.
    reach = 25 if layer == 'text' else 45
    spot = PaintFill(mode='gradient_radial', gradient_space='glyph', radial_center_x_pct=30.0,
                     radial_center_y_pct=30.0, radial_radius_x_pct=60.0, radial_radius_y_pct=60.0,
                     gradient_stops=[(0, '#FFFFFF'), (reach, '#FFFFFF'), (reach + 2, '#0022FF'), (100, '#0022FF')])
    plain = PaintFill(color='#0022FF')
    track, style = _style_with_text_fill(project, plain, stroke_width_px=12 if layer == 'stroke' else 0)
    colors = style.karaoke_colors
    colors = replace(colors, before=replace(colors.before, **{layer: spot}),
                     after=replace(colors.after, **{layer: spot}))
    line = replace(track.lines[0], chars=[TimingChar('字', 200)], end_ms=1800)
    style = replace(style, karaoke_colors=colors, karaoke_anim='utopia', decoration_kind='none')
    ir = ir_for(binary, (replace(track, lines=[line]), style))
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        (rest, scaled), _ = collect(process, [100, 300])
    rest_spot, rest_size = _spot_in_ink_box(rest)
    scaled_spot, scaled_size = _spot_in_ink_box(scaled)
    assert (scaled_size / rest_size).min() > 1.08, 'the sampled frame must be scaled'
    # A posed outline keeps its pixel width, so its ring is not exactly similar.
    tolerance = 0.02 if layer == 'text' else 0.04
    assert np.abs(scaled_spot - rest_spot).max() < tolerance, (rest_spot, scaled_spot)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('effect, peak_ms', [('utopia', 300), ('zoom_pulse', 1800)])
@pytest.mark.parametrize('layer, space, stroke', [
    ('text', 'line', 0), ('text', 'line', 5), ('text', 'glyph', 5),
    ('ruby', 'line', 0), ('shadow', 'line', 0),
])
def test_material_follows_singing_scale(binary, project, target, effect, peak_ms, layer, space, stroke):
    # Freeze the reflections and use the same surface on both sides of the wipe.
    metal = PaintFill(mode='material', color='#88CCFF', material_kind='chrome',
                      material_speed_pct=0, gradient_space=space)
    track, style = _style_with_text_fill(project, PaintFill(color='#000000'), stroke_width_px=stroke)
    plain = style.karaoke_colors
    colors = replace(plain, before=replace(plain.before, text=metal), after=replace(plain.after, text=metal))
    line = replace(track.lines[0], chars=[TimingChar('字', 200)], end_ms=1800)
    style = replace(style, karaoke_colors=colors, karaoke_anim=effect, zoom_pulse_peak_pct=140,
                    font_size_px=100, decoration_kind='none')
    if layer == 'ruby':
        ruby = RubyAnnotation('字', '字', pos_start_ms=200, pos_end_ms=1800,
                              target_line_index=0, target_char_start=0, target_char_end=1)
        track = replace(track, rubies=[ruby])
        style = replace(style, karaoke_colors=plain, ruby_colors_follow_main=False,
                        ruby_karaoke_colors=colors, ruby_horizontal_gradient_with_main=False,
                        ruby_font_size_px=80, ruby_stroke_width_px=0)
    elif layer == 'shadow':
        shadow = replace(plain, before=replace(plain.before, shadow=metal), after=replace(plain.after, shadow=metal))
        style = replace(style, karaoke_colors=shadow, decoration_kind='shadow', decoration_before_sync=True,
                        shadow_offset_x=120, shadow_offset_y=0)
    ir = ir_for(binary, (replace(track, lines=[line]), style))
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        (rest, scaled), _ = collect(process, [100, peak_ms])

    def sample(frame):
        # The fixture glyph is a rectangle. Sample its interior in glyph coordinates,
        # excluding the black outline, which keeps a constant pixel width.
        y, x = np.nonzero((frame[..., 2] > 32) & (frame[..., 3] > 200))
        grid = np.linspace(.1, .9, 25)
        rows = np.rint(y.min() + grid * np.ptp(y)).astype(int)
        cols = np.rint(x.min() + grid * np.ptp(x)).astype(int)
        return frame[np.ix_(rows, cols)][..., :3].astype(float), np.ptp(y)

    original, height = sample(rest)
    enlarged, scaled_height = sample(scaled)
    assert scaled_height > height * 1.1
    assert original[..., 2].std() > 15
    assert np.abs(original - enlarged).mean() < 6

@pytest.mark.parametrize('kind', ['sparkle', 'halftone', 'inverse_grunge'])
def test_material_pattern_keeps_its_scale_in_preview_and_export(binary, project, kind):
    from krok_helper.subtitle_render.domain.models import rescale_font_sizes, rescale_layout_sizes

    fill = PaintFill(mode='material', material_kind=kind, color='#17325F')
    track, style = _style_with_text_fill(project, fill)
    track = replace(track, lines=[replace(track.lines[0], chars=[TimingChar('字', 200)])])
    style = replace(style, font_size_px=240, line_y_position='center', line_y_margin_px=0, letter_spacing_px=0)

    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        def render(height, dpr, generation):
            scaled = rescale_font_sizes(rescale_layout_sizes(style, height), height)
            process.configure(track, scaled, width=height * 16 // 9, height=height, fps=60, dpr=dpr)
            (frame,), _ = collect(process, [750], generation=generation)
            return frame

        small = render(540, 1, 1)
        preview = render(1080, .5, 2)
        full = render(1080, 1, 3)

    # Compare the pattern at the same display size, allowing for subpixel glyph
    # placement and the different sampling of the full-resolution texture.
    ink = (small[..., 3] == 255) & (preview[..., 3] == 255)
    reduced = full[..., 0].reshape(540, 2, 960, 2).mean(axis=(1, 3))
    reference = small[ink, 0]
    assert reference.std() > 5
    for pixels in (preview[ink, 0], reduced[ink]):
        assert np.corrcoef(reference, pixels)[0, 1] > .9
