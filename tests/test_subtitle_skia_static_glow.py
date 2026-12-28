"""The two karaoke states use the authored multi-pass glow source."""

from contextlib import contextmanager
from dataclasses import replace
import copy
import json
import os
from pathlib import Path
import re

import numpy as np
import pytest

from test_subtitle_skia_static_shadow import application, binary, project, ir_for, collect, configure, selection
from test_subtitle_skia_static_shadow import shadow_source, shaded_ruby, premultiplied
from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme, TitleOverlay
from test_subtitle_skia_outline_ruby import (
    annotated, mixed, pages, reading, upper_ir, render_skia, UPPER_TIMES,
)
from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.native.sidecar import NativeRendererError
from skia_reference import SkiaRasterReference
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from scripts.subtitle_gpu_baseline.policy import COMPARISON_BUDGETS


CASES = ('merged', 'split', 'before', 'after', 'zero', 'three_passes', 'shadow_and_glow')
TIMES = [0, 199, 200, 399, 599, 600, 750, 900, 1200, 1799, 1800, 2200]


def glow_source(project, case):
    track, style = shadow_source(project, 'transparent')
    fields = {
        'decoration_kind': 'glow', 'decoration_kind_before': 'glow',
        'glow_before_radius_px': 8, 'glow_after_radius_px': 8,
        'glow_before_concentration_level': 1, 'glow_concentration_level': 1,
    }
    if case == 'split':
        fields.update(glow_before_radius_px=5, glow_before_concentration_level=0,
                      glow_after_radius_px=13, glow_concentration_level=2)
    elif case == 'before':
        fields['decoration_kind'] = 'none'
    elif case == 'after':
        fields['decoration_kind_before'] = 'none'
    elif case == 'zero':
        fields.update(glow_before_radius_px=0, glow_after_radius_px=0)
    elif case == 'three_passes':
        fields.update(glow_before_concentration_level=2, glow_concentration_level=2,
                      stroke_width_px=0, stroke2_enabled=False)
    elif case == 'shadow_and_glow':
        fields['decoration_kind_before'] = 'shadow'
    return track, replace(style, **fields)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_shadow_and_glow_coexist_with_independent_color_and_soft_zero_offset(binary, project, target):
    track, base = shadow_source(project, 'transparent')
    colors = replace(base.karaoke_colors,
        before=replace(base.karaoke_colors.before, glow=PaintFill(color='#C000FF40')),
        after=replace(base.karaoke_colors.after, glow=PaintFill(color='#C000FF40')))
    style = replace(base, karaoke_colors=colors, decoration_kind='both', decoration_kind_before='both',
                    glow_before_radius_px=10, glow_after_radius_px=10,
                    shadow_offset_x=0, shadow_offset_y=0, shadow_before_offset_x=0,
                    shadow_before_offset_y=0, shadow_blur_px=12, shadow_spread_px=3)
    ir = ir_for(binary, (track, style), dpr=1)
    assert {'p06_static_shadow', 'p06_static_glow'} <= set(ir['required_features'])
    variants = (style, replace(style, decoration_kind='shadow', decoration_kind_before='shadow'),
                replace(style, decoration_kind='glow', decoration_kind_before='glow'))
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        frames = []
        for generation, variant in enumerate(variants, 1):
            configure(process, ir if generation == 1 else ir_for(binary, (track, variant), dpr=1))
            images, _ = collect(process, [750, 750], generation=generation)
            assert np.array_equal(images[0], images[1])
            frames.append(images[0])
    assert np.count_nonzero(frames[1][..., 3]) > 0  # zero-offset blurred shadow remains visible
    assert not np.array_equal(frames[0], frames[1])
    assert not np.array_equal(frames[0], frames[2])


@pytest.mark.parametrize('before', [{}, {'shadow_before_blur_px': 2, 'shadow_before_spread_px': 9}])
def test_soft_shadow_and_glow_match_gpu_raster(binary, project, before):
    track, base = shadow_source(project, 'transparent')
    palette = replace(base.karaoke_colors,
        before=replace(base.karaoke_colors.before, glow=PaintFill(color='#C020E050')),
        after=replace(base.karaoke_colors.after, glow=PaintFill(color='#C020E050')))
    style = replace(base, karaoke_colors=palette, decoration_kind='both',
                    decoration_kind_before='both', glow_before_radius_px=10,
                    glow_after_radius_px=10, shadow_offset_x=0, shadow_offset_y=0,
                    shadow_before_offset_x=0, shadow_before_offset_y=0,
                    shadow_blur_px=12, shadow_spread_px=3, **before)
    times = (199, 750, 1800)
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    assert_glow_parity(times, None, gpu, raster, 'soft_shadow_and_glow')


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('named', [False, True])
def test_ruby_ratio_matches_explicit_geometry_while_following_paints(binary, reading, target, named):
    track, base = shaded_ruby(reading, False, False)
    style = replace(base, font_size_px=60, ruby_font_size_px=45, ruby_font_size_pct=50,
                    ruby_colors_follow_main=True, ruby_karaoke_colors=None,
                    decoration_kind='both', decoration_kind_before='both', decoration_before_sync=False,
                    shadow_offset_x=-14, shadow_offset_y=8, shadow_before_offset_x=12,
                    shadow_before_offset_y=-10, shadow_blur_px=8, shadow_spread_px=4,
                    shadow_before_blur_px=0, shadow_before_spread_px=8,
                    glow_before_radius_px=8, glow_after_radius_px=12,
                    ruby_stroke_width_px=None, stroke_width_px=8)
    fixed = replace(style, ruby_font_size_pct=0, ruby_font_size_px=30, ruby_stroke_width_px=4,
                    ruby_shadow_offset_x=-7, ruby_shadow_offset_y=4,
                    ruby_shadow_before_offset_x=6, ruby_shadow_before_offset_y=-5,
                    ruby_shadow_blur_px=4, ruby_shadow_spread_px=2,
                    ruby_shadow_before_blur_px=0, ruby_shadow_before_spread_px=4,
                    ruby_glow_before_radius_px=4, ruby_glow_after_radius_px=6)
    variants = [style, fixed, replace(fixed, ruby_shadow_offset_x=10, ruby_shadow_before_offset_x=-8),
                replace(fixed, ruby_shadow_before_blur_px=12, ruby_shadow_before_spread_px=0)]
    if named:
        track = replace(track, lines=[
            replace(line, chars=[replace(cell, role_label='lead') for cell in line.chars])
            for line in track.lines
        ])
        # The global overrides must not leak into the role or erase its own offsets.
        def as_role(variant):
            scheme = SubtitleStyleScheme(
                ruby_colors_follow_main=True, ruby_font_size_pct=variant.ruby_font_size_pct,
                ruby_font_size_px=variant.ruby_font_size_px, ruby_shadow_offset_x=variant.ruby_shadow_offset_x,
                ruby_shadow_before_offset_x=variant.ruby_shadow_before_offset_x,
                shadow_before_blur_px=variant.shadow_before_blur_px,
                shadow_before_spread_px=variant.shadow_before_spread_px,
                ruby_shadow_before_blur_px=variant.ruby_shadow_before_blur_px,
                ruby_shadow_before_spread_px=variant.ruby_shadow_before_spread_px,
                ruby_shadow_blur_px=variant.ruby_shadow_blur_px, ruby_shadow_spread_px=variant.ruby_shadow_spread_px,
            )
            return replace(style, ruby_shadow_offset_x=18, ruby_shadow_before_offset_x=16,
                           custom_style_schemes={'lead': scheme})
        variants = [as_role(variant) for variant in variants]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        results = []
        for generation, variant in enumerate(variants, 1):
            configure(process, ir_for(binary, (track, variant)))
            frames, _ = collect(process, [400, 900, 1500], generation=generation)
            results.append(frames)
    assert np.array_equal(results[0], results[1])
    assert not np.array_equal(results[1], results[2])
    assert not np.array_equal(results[1][0], results[3][0])


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_upper_ruby_follows_both_main_decorations_and_scaled_shadow(binary, reading, target):
    track, base = shaded_ruby(reading, False, False)
    palette = replace(base.karaoke_colors,
        before=replace(base.karaoke_colors.before, shadow=PaintFill(color='#C0E03020'),
                       glow=PaintFill(color='#C020E050')),
        after=replace(base.karaoke_colors.after, shadow=PaintFill(color='#C0E03020'),
                      glow=PaintFill(color='#C020E050')))
    style = replace(base, karaoke_colors=palette, ruby_karaoke_colors=None,
                    ruby_colors_follow_main=True, decoration_kind='both',
                    decoration_kind_before='both', glow_before_radius_px=8,
                    glow_after_radius_px=8, shadow_blur_px=12, shadow_spread_px=4)
    ir = ir_for(binary, (track, style))
    assert {'p06_ruby_shadow', 'p06_ruby_glow'} <= set(ir['required_features'])
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        frames = []
        for generation, kind in enumerate(('both', 'shadow', 'glow'), 1):
            variant = replace(style, decoration_kind=kind, decoration_kind_before=kind)
            configure(process, ir if generation == 1 else ir_for(binary, (track, variant)))
            images, _ = collect(process, [900], generation=generation)
            frames.append(images[0])
    assert not np.array_equal(frames[0], frames[1])
    assert not np.array_equal(frames[0], frames[2])


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_title_shadow_and_glow_use_independent_paints(binary, project, target):
    track, base = shadow_source(project, 'transparent')
    title = TitleOverlay(enabled=True, text_template='A', scheme_name=None,
                         font_family=base.font_family, font_family_latin=base.font_family,
                         font_size_px=48, show_mode='whole', decoration_kind='both',
                         fill=PaintFill(color='#00000000'), shadow=PaintFill(color='#E0E03020'),
                         glow=PaintFill(color='#C020E050'), shadow_offset_x=0,
                         shadow_offset_y=0, shadow_blur_px=10, shadow_spread_px=3,
                         glow_radius_px=9, glow_strength=2.0)
    style = replace(base, title_overlays=[title], custom_style_schemes={})
    ir = ir_for(binary, (track, style))
    title_style_ir = ir['skia_titles'][0]['source']['style']
    assert title_style_ir['shadow_blur_px'] == 10
    assert title_style_ir['glow_strength'] == 2.0
    assert title_style_ir['karaoke_colors']['before']['glow']['color'] == '#C020E050'
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        frames = []
        for generation, kind in enumerate(('both', 'shadow', 'glow'), 1):
            variant = replace(title, decoration_kind=kind)
            configure(process, ir if generation == 1 else ir_for(binary, (track, replace(style, title_overlays=[variant]))))
            images, _ = collect(process, [750], generation=generation)
            frames.append(images[0])
    assert not np.array_equal(frames[0], frames[1])
    assert not np.array_equal(frames[0], frames[2])


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_soft_shadow_avoids_double_darkening_and_preserves_blur_clip_bounds(binary, project, target):
    """Translucent soft shadows composite once per phase without double-darkening or mid-wipe clipping."""
    track, base = shadow_source(project, 'transparent')
    clear = PaintFill(color='#00000000')
    palette = replace(base.karaoke_colors,
        before=replace(base.karaoke_colors.before, text=clear, stroke=clear, stroke2=clear,
                       shadow=PaintFill(color='#80000000')),
        after=replace(base.karaoke_colors.after, text=clear, stroke=clear, stroke2=clear,
                      shadow=PaintFill(color='#80000000')))
    style = replace(base, karaoke_colors=palette, stroke_width_px=6, stroke2_enabled=False,
                    decoration_before_sync=False,
                    decoration_kind='shadow', decoration_kind_before='none',
                    shadow_offset_x=0, shadow_offset_y=0,
                    shadow_before_offset_x=0, shadow_before_offset_y=0,
                    shadow_blur_px=24, shadow_spread_px=6)
    ir = ir_for(binary, (track, style), dpr=1)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [750, 2200])
    mid, done = frames[0], frames[1]
    assert mid[..., 3].max() > 64
    assert int(mid[..., 3].max()) <= 132
    assert int(done[..., 3].max()) <= 132
    # Leading-edge blur halo beyond stroke pad must not be clipped during wipe.
    xs = np.where(done[..., 3] > 8)[1]
    mid_xs = np.where(mid[..., 3] > 8)[1]
    assert abs(int(mid_xs.min()) - int(xs.min())) <= 1


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_glow_renders_above_shadow_in_both_mode(binary, project, target):
    """When shadow and glow coexist, bright outer glow composites above the shadow layer."""
    track, base = shadow_source(project, 'transparent')
    palette = replace(base.karaoke_colors,
        before=replace(base.karaoke_colors.before, shadow=PaintFill(color='#FFFF0000'),
                       glow=PaintFill(color='#FF00FF00')),
        after=replace(base.karaoke_colors.after, shadow=PaintFill(color='#FFFF0000'),
                      glow=PaintFill(color='#FF00FF00')))
    style = replace(base, karaoke_colors=palette, decoration_kind='both',
                    decoration_kind_before='both', glow_before_radius_px=8,
                    glow_after_radius_px=8, glow_concentration_level=2,
                    glow_before_concentration_level=2, shadow_offset_x=0,
                    shadow_offset_y=0, shadow_before_offset_x=0,
                    shadow_before_offset_y=0, shadow_blur_px=0, shadow_spread_px=6)
    ir = ir_for(binary, (track, style), dpr=1)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        (frame,), _ = collect(process, [2200])
    # BGRA output: green channel is index 1, red channel is index 2.
    green_over_red = (frame[..., 3] > 64) & (frame[..., 1].astype(int) > frame[..., 2].astype(int) + 40)
    assert int(green_over_red.sum()) > 50


@pytest.mark.parametrize('case', CASES)
@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_static_glow_palette_preserves_geometry_and_replay(binary, project, case, target, tmp_path):
    track, style = glow_source(project, case)
    ir = ir_for(binary, (track, style), dpr=1.5)
    plain = ir_for(binary, (track, replace(style, decoration_kind='none', decoration_kind_before='none')), dpr=1.5)
    assert 'p06_static_glow' in ir['required_features']
    assert ir['skia_layout']['lines'] == plain['skia_layout']['lines']
    frames_at = [0, 750, 2200, 750, 0]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, frames_at)
        if case != 'zero':
            after, _ = collect(process, [750], generation=2)
            assert np.array_equal(frames[1], after[0])
        configure(process, plain)
        baseline, _ = collect(process, frames_at[:3], generation=3)
    assert np.array_equal(frames[1], frames[3]) and np.array_equal(frames[0], frames[4])
    first, middle, last = [not np.array_equal(a, b) for a, b in zip(frames[:3], baseline, strict=True)]
    assert first == (case not in ('after', 'zero'))
    assert last == (case not in ('before', 'zero'))
    assert middle == (case != 'zero')
    if target == 'gpu' and case == 'split':
        (tmp_path / 'static-glow-layout.json').write_text(json.dumps({
            'features': ir['required_features'], 'line': ir['skia_layout']['lines'][0],
        }, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('case,dpr', [(case, 1.5) for case in CASES] + [('merged', 1)])
def test_static_glow_matches_gpu_raster(binary, project, case, dpr):
    from skia_reference import render_raster_reference

    track, style = glow_source(project, case)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(TIMES), force_warp=False, track=track,
                                   width=640, height=360, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(round(360*dpr), round(640*dpr), 4) for p in raw]
    ir = ir_for(binary, (track, style), dpr=dpr)
    draws = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, TIMES)
        draws.append(frames)
    assert_glow_parity(TIMES, refs, *draws, (case, dpr))


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('radius', [6, 10])
@pytest.mark.parametrize('reverse', [False, True])
def test_vertical_static_glow_splits_the_two_paints_along_y(binary, project, target, radius, reverse):
    from test_subtitle_skia_roles import colors
    from test_subtitle_skia_vertical import vertical_source

    track, style = vertical_source(project, texts=['字'], position='top')
    if reverse:
        track = replace(track, lines=[replace(track.lines[0], wipe_reverse=True)])
    palette = colors('#00000000', '#00000000')
    palette = replace(palette, before=replace(palette.before, shadow=PaintFill(color='#FFFF0000')),
                      after=replace(palette.after, shadow=PaintFill(color='#FF0000FF')))
    style = replace(style, karaoke_colors=palette, decoration_before_sync=False, decoration_kind='glow',
                    decoration_kind_before='glow', glow_before_radius_px=6, glow_after_radius_px=radius,
                    glow_before_concentration_level=0, glow_concentration_level=0)
    ir = ir_for(binary, (track, style), dpr=1.5)
    feature = 'p06_vertical_reverse_glow' if reverse else 'p06_vertical_glow'
    assert feature in ir['required_features']
    (start, end), = ir['track']['lines'][0]['resolved_intervals']
    times = [start - 1, (start + end) // 2, end + 1]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
        replay, _ = collect(process, [times[1]], generation=2)

    def rows(frame, channel):
        return (frame[..., channel].astype(float) * frame[..., 3]).sum(axis=1)

    def center(row_weights):
        assert row_weights.sum() > 0
        return np.average(np.arange(row_weights.size), weights=row_weights)

    assert rows(frames[0], 0).any() and not rows(frames[0], 2).any()
    assert rows(frames[2], 2).any() and not rows(frames[2], 0).any()
    sung_minus_unsung = center(rows(frames[1], 2)) - center(rows(frames[1], 0))
    assert (sung_minus_unsung if reverse else -sung_minus_unsung) > 6
    assert np.array_equal(frames[1], replay[0])
    if target == 'gpu':
        with SkiaRendererProcess(binary, selection=selection('raster')) as process:
            configure(process, ir)
            raster, _ = collect(process, times)
        diff = abs(premultiplied(np.stack(frames)) - premultiplied(np.stack(raster)))
        assert diff.mean() < .15 and np.mean(diff.max(axis=-1) > 16) < .003


@contextmanager
def keep_frames_on_failure(times, refs, gpu_frames, raster_frames, case):
    """Hosted runners cannot be inspected; keep failing frames for offline diagnosis."""
    try:
        yield
    except AssertionError:
        if folder := os.environ.get('KROK_TEST_PARITY_DUMP_DIR'):
            path = Path(folder)
            path.mkdir(parents=True, exist_ok=True)
            name = re.sub(r'[^0-9A-Za-z_.-]+', '_', os.environ.get('PYTEST_CURRENT_TEST', str(case)).split(' ')[0])
            arrays = {'times': np.asarray(times), 'gpu': np.stack(gpu_frames), 'raster': np.stack(raster_frames)}
            if refs is not None:
                arrays['reference'] = np.stack(refs)
            np.savez_compressed(path / f'{name[-150:]}.npz', **arrays)
        raise


def assert_glow_parity(times, refs, gpu_frames, raster_frames, case, *, check_p00_edges=False):
    with keep_frames_on_failure(times, refs, gpu_frames, raster_frames, case):
        _assert_glow_parity(times, refs, gpu_frames, raster_frames, case, check_p00_edges)


def _assert_glow_parity(times, refs, gpu_frames, raster_frames, case, check_p00_edges):
    budget = COMPARISON_BUDGETS['image_categories']['decorated_text']
    comparisons = [('Raster', gpu_frames, raster_frames)]
    if refs is not None:
        comparisons.insert(0, ('reference', refs, gpu_frames))
    for name, first_frames, second_frames in comparisons:
        for t, first, second in zip(times, first_frames, second_frames, strict=True):
            a, b = first[..., 3], second[..., 3]
            left, right = a > 16, b > 16
            union = left | right
            if not union.any() and not check_p00_edges:
                continue
            mass_a, mass_b = int(a.sum()), int(b.sum())
            assert abs(mass_a - mass_b) <= max(mass_a, mass_b) * budget['max_alpha_sum_relative'], (
                case, t, name, mass_a, mass_b)
            if not union.any():
                continue
            assert left.any() and right.any(), (case, t, name, 'missing image')
            if check_p00_edges:
                ya, xa = np.where(left)
                yb, xb = np.where(right)
                delta = np.array([xa.min() - xb.min(), ya.min() - yb.min(),
                                  xa.max() - xb.max(), ya.max() - yb.max()])
                assert abs(delta).max() <= budget['max_bbox_edge_delta_px_at_1080'], (case, t, name, delta)
            iou = (left & right).sum() / union.sum()
            assert iou >= budget['min_alpha_iou'], (case, t, name, iou)
            diff = abs(premultiplied(first[union]) - premultiplied(second[union]))
            assert diff.mean() <= budget['max_union_channel_mae'], (case, t, name, diff.mean())
            assert np.percentile(diff, 95) <= budget['max_union_p95'], (case, t, name)


def glowing_ruby(reading, case):
    track, style = shaded_ruby(reading, False, False)
    colors = style.ruby_karaoke_colors
    colors = replace(colors,
        before=replace(colors.before, shadow=PaintFill(color='#CCAA5820')),
        after=replace(colors.after, shadow=PaintFill(color='#B03084D0')))
    style = replace(style, decoration_before_sync=False,
                    decoration_kind='glow', decoration_kind_before='glow',
                    glow_before_radius_px=6, glow_after_radius_px=6,
                    glow_before_concentration_level=1, glow_concentration_level=1,
                    ruby_karaoke_colors=colors)
    if case == 'independent':
        style = replace(style, decoration_kind='none', decoration_kind_before='none',
            ruby_decoration_kind='glow', ruby_decoration_kind_before='glow',
            ruby_glow_before_radius_px=4, ruby_glow_after_radius_px=8,
            ruby_glow_before_concentration_level=0, ruby_glow_concentration_level=1)
    elif case == 'two_groups':
        original = track.rubies[0]
        first = replace(original, kanji='字', reading='A', reading_parts=['A'], reading_part_ms=[],
                        target_char_end=1, pos_end_ms=900)
        second = replace(first, target_char_start=1, target_char_end=2, pos_start_ms=900, pos_end_ms=2100)
        track = replace(track, rubies=[first, second])
    return track, style


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('karaoke', ['none', 'no_wipe'])
def test_horizontal_glow_line_motion_keeps_glow_and_scene(binary, reading, target, karaoke):
    track, style = glowing_ruby(reading, 'inherited')
    style = replace(style, karaoke_anim=karaoke, entry_anim='fade', exit_anim='fade',
                    entry_lead_ms=600, exit_fade_ms=600)
    ir = ir_for(binary, (track, style), dpr=1.5)
    feature = 'p07_horizontal_glow_line_animation'
    assert feature in ir['required_features']
    line, = ir['track']['lines']
    start, end = line['display_start_ms'], line['display_end_ms']
    times = [start + 30, start + 200, start + 650, end - 200, end - 30]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
        replay, _ = collect(process, times[::-1], generation=2)
        without_glow = ir_for(binary, (track, replace(style, decoration_kind='none', decoration_kind_before='none',
                                                      ruby_decoration_kind='none', ruby_decoration_kind_before='none')),
                              dpr=1.5)
        configure(process, without_glow)
        plain, _ = collect(process, times, generation=3)
    assert all(np.array_equal(frame, repeated) for frame, repeated in zip(frames, replay[::-1], strict=True))
    assert all(np.any(glow[..., 3] > bare[..., 3]) for glow, bare in zip(frames, plain, strict=True))


@pytest.mark.parametrize('entry,exit_', [('fade', 'fade'), ('slide_in', 'slide_out'), ('rise', 'rise')])
@pytest.mark.parametrize('dpr', [1, 1.5])
@pytest.mark.parametrize('karaoke', ['none', 'no_wipe'])
def test_horizontal_glow_line_motion_matches_actual_gpu(binary, application, tmp_path, entry, exit_, dpr, karaoke):
    from scripts.subtitle_gpu_baseline.cases import build_cases
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    case = next(case for case in build_cases(tmp_path) if case.case_id == 'scanline_band')
    style = replace(case.style, scanline_enabled=False, karaoke_anim=karaoke, entry_anim=entry, exit_anim=exit_,
                    ruby_decoration_kind='glow', ruby_decoration_kind_before='glow',
                    ruby_glow_before_radius_px=5, ruby_glow_after_radius_px=7)
    times = (299, 301, 307, 317, 336, 375, 500, 750, 899, 900, 1500, 3950,
             4500, 4900, 5100, 5350, 5464, 5483, 5493, 5499, 5500)
    assert_ruby_transition_gpu_parity(binary, replace(case, style=style), times, dpr=dpr)


PLAIN_GRADIENT_CASES = [
    ('gradient_horizontal', False, False, False),
    ('gradient_vertical', False, False, True),
    ('split_vertical', False, False, False),
    ('gradient_horizontal', True, False, False),
    ('gradient_horizontal', True, True, True),
    ('split_vertical', True, False, False),
]


def plain_gradient_glow(project, reading, mode, ruby, shared, fade, *, body_scope='glyph', ruby_scope='glyph'):
    track, style = glowing_ruby(reading, 'two_groups') if ruby else glow_source(project, 'split')
    paint = PaintFill(mode=mode, start_color='#CCF02440', end_color='#CC247CE0',
                     split_stops=[(0, '#CCF02440'), (45, '#CC247CE0'), (100, '#CC247CE0')])

    def apply(palette, scope):
        scoped = replace(paint, gradient_space=scope)
        if mode == 'split_vertical':
            return replace(palette, after=replace(palette.after, shadow=scoped))
        return replace(palette, before=replace(palette.before, shadow=scoped))

    style = replace(style, karaoke_colors=apply(style.karaoke_colors, body_scope))
    if ruby:
        style = replace(style, ruby_colors_follow_main=False, ruby_karaoke_colors=apply(style.ruby_karaoke_colors, ruby_scope),
                        ruby_horizontal_gradient_with_main=shared)
    if fade:
        style = replace(style, entry_anim='fade', entry_lead_ms=300, exit_anim='fade', exit_fade_ms=300)
    return track, style


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('mode,ruby,shared,fade', PLAIN_GRADIENT_CASES)
def test_plain_gradient_glow_keeps_previous_scene_when_capability_is_missing(
        binary, project, reading, target, mode, ruby, shared, fade):
    track, style = plain_gradient_glow(project, reading, mode, ruby, shared, fade)
    ir = upper_ir(binary, (track, style), 1)
    assert 'p06_gradient_glow' in ir['required_features']
    assert 'p06_role_body_paints' not in ir['required_features']
    times = (299, 750, 1750)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
        replay, _ = collect(process, tuple(reversed(times)), generation=2)
    assert any(frame[..., 3].max() > 16 for frame in frames)
    for frame, again in zip(frames, reversed(replay), strict=True):
        np.testing.assert_array_equal(frame, again)


@pytest.mark.parametrize('mode,ruby,shared,fade', PLAIN_GRADIENT_CASES)
def test_plain_gradient_glow_matches_actual_gpu(binary, project, reading, mode, ruby, shared, fade):
    from skia_reference import render_raster_reference

    # D2D spans the main line. Its independent readings span one group each
    # (a single "A" here); shared horizontal readings span the main line.
    track, style = plain_gradient_glow(project, reading, mode, ruby, shared, fade,
                                      body_scope='line', ruby_scope='line' if shared else 'glyph')
    times = sorted({*TIMES, *UPPER_TIMES}) if ruby else TIMES
    ir = upper_ir(binary, (track, style), 1)
    if fade:
        line = ir['track']['lines'][0]
        start, end = line['display_start_ms'], line['display_end_ms']
        assert line['entry_duration_ms'] > 50 and line['exit_duration_ms'] > 150
        times = sorted({*times, start + 50, end - 150, end - 50})
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(times), force_warp=False, track=track,
                                   width=640, height=360, dpr=1, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(360, 640, 4) for p in raw]
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, refs, gpu, raster, (mode, ruby, shared, fade), check_p00_edges=True)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('singing', [False, True])
def test_ruby_glow_keeps_clocks_and_seeks(binary, reading, target, singing, tmp_path):
    track, style = glowing_ruby(reading, 'two_groups')
    if singing:
        style = replace(style, karaoke_anim='utopia')
    ir = upper_ir(binary, (track, style), 1)
    plain = upper_ir(binary, (track, replace(style, ruby_decoration_kind='none',
                                             ruby_decoration_kind_before='none')), 1)
    assert {'p06_static_glow', 'p06_ruby_glow'} <= set(ir['required_features'])
    assert ('p07_singing_glow' in ir['required_features']) == singing
    assert 'p06_ruby_glow' not in plain['required_features']
    assert ir['skia_layout']['lines'] == plain['skia_layout']['lines']
    assert len(ir['skia_layout']['lines'][0]['ruby_groups']) == 2
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [299, 550, 2300, 550])
        again, _ = collect(process, [550], generation=2)
        configure(process, plain)
        baseline, _ = collect(process, [299, 550, 2300], generation=3)
    assert np.array_equal(frames[1], frames[-1]) and np.array_equal(frames[1], again[0])
    assert all(np.count_nonzero(a[..., 3] > 16) > np.count_nonzero(b[..., 3] > 16)
               for a, b in zip(frames[:3], baseline, strict=True))
    if target == 'gpu':
        filename = 'ruby-singing-glow-layout.json' if singing else 'ruby-glow-layout.json'
        (tmp_path / filename).write_text(json.dumps({
            'features': ir['required_features'], 'line': ir['skia_layout']['lines'][0],
        }, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('case,dpr,animation', [
    ('inherited', 1, 'none'), ('inherited', 1.5, 'none'),
    ('independent', 1.5, 'none'), ('two_groups', 1, 'none'),
    ('inherited', 1, 'utopia'), ('independent', 1.5, 'utopia'), ('two_groups', 1, 'utopia'),
    ('inherited', 1, 'zoom_pulse'), ('independent', 1.5, 'zoom_pulse'), ('two_groups', 1, 'zoom_pulse'),
    ('inherited', 1, 'no_wipe'), ('independent', 1.5, 'no_wipe'),
])
def test_ruby_glow_matches_gpu_raster(binary, reading, case, dpr, animation):
    from skia_reference import render_raster_reference

    track, style = glowing_ruby(reading, case)
    style = replace(style, karaoke_anim=animation)
    times = sorted({*UPPER_TIMES, 950, 1199, 1200, 2199, 2400}) if animation == 'zoom_pulse' else UPPER_TIMES
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(times), force_warp=False, track=track,
                                   width=640, height=360, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(round(360*dpr), round(640*dpr), 4) for p in raw]
    gpu, raster = render_skia(binary, upper_ir(binary, (track, style), dpr), times)
    assert_glow_parity(times, refs, gpu, raster, (case, animation, dpr))


def image_glow(reading, case, image):
    """Body and annotation glows painted with an image paint (``image`` may be missing)."""
    track, style = glowing_ruby(reading, case)

    def textured(paint, color):
        return replace(paint, mode='image', image_path=str(image), image_scale_pct=137, color=color)

    body, ruby = style.karaoke_colors, style.ruby_karaoke_colors
    return track, replace(style,
        karaoke_colors=replace(body, before=replace(body.before, shadow=textured(body.before.shadow, '#CC20A0E0')),
                               after=replace(body.after, shadow=textured(body.after.shadow, '#B0E06020'))),
        ruby_karaoke_colors=replace(ruby, before=replace(ruby.before, shadow=textured(ruby.before.shadow, '#CCAA5820')),
                                    after=replace(ruby.after, shadow=textured(ruby.after.shadow, '#B03084D0'))))


@pytest.mark.parametrize('present', [True, False], ids=['image', 'missing'])
@pytest.mark.parametrize('case,dpr,animation', [
    ('inherited', 1, 'none'), ('independent', 1, 'none'),
    ('inherited', 1.5, 'utopia'), ('independent', 1.5, 'utopia'), ('inherited', 1, 'zoom_pulse'),
])
def test_image_glows_match_gpu_raster(binary, reading, case, dpr, animation, present, tmp_path):
    """The GPU blurs the glow outline drawn with the image brush; a missing image falls back to the paint colour."""
    from skia_reference import render_raster_reference
    from test_subtitle_skia_image_fills import pattern, write_png

    image = write_png(tmp_path / 'glow.png', pattern('transparent')) if present else tmp_path / 'ない.png'
    track, style = image_glow(reading, case, image)
    style = replace(style, karaoke_anim=animation)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(UPPER_TIMES), force_warp=False, track=track,
                                   width=640, height=360, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(round(360*dpr), round(640*dpr), 4) for p in raw]
    gpu, raster = render_skia(binary, upper_ir(binary, (track, style), dpr), UPPER_TIMES)
    assert_glow_parity(UPPER_TIMES, refs, gpu, raster, ('image_glow', case, dpr, animation, present))


@pytest.mark.parametrize('case_id', ['ordinary_dual_ruby_glow', 'font_variable_latin'])
def test_p00_glow_matches_gpu_raster(binary, application, case_id, tmp_path):
    from PyQt6.QtGui import QFontDatabase
    from scripts.subtitle_gpu_baseline.cases import build_cases
    from skia_reference import render_raster_reference

    if case_id == 'font_variable_latin' and 'Bahnschrift' not in QFontDatabase.families():
        pytest.skip('Bahnschrift system font is unavailable')
    case = next(case for case in build_cases(tmp_path / 'assets') if case.case_id == case_id)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, case.style, case.timestamps_ms, force_warp=False,
                                   track=case.track, width=1920, height=1080, dpr=1, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(1080, 1920, 4) for p in raw]
    with SkiaRendererProcess(binary, selection=selection('gpu')) as gpu:
        gpu.configure(case.track, case.style, width=1920, height=1080, fps=60)
        gpu_frames, _ = collect(gpu, case.timestamps_ms)
    with SkiaRendererProcess(binary, selection=selection('raster')) as raster:
        raster.configure(case.track, case.style, width=1920, height=1080, fps=60)
        raster_frames, _ = collect(raster, case.timestamps_ms)
    assert_glow_parity(case.timestamps_ms, refs, gpu_frames, raster_frames, case.case_id, check_p00_edges=True)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('named,vertical,levels,gains', [
    (False, False, (0, 2), (1.0, 1.0)),
    (True, False, (1, 1), (0.0, 2.5)),
    (True, False, (2, -1), (1.5, 0.5)),
    (False, True, (-1, 2), (0.5, 2.0)),
])
def test_independent_glow_phases_match_fixed_paints(binary, application, target, named, vertical, levels, gains):
    from krok_helper.subtitle_render.domain.models import TimingChar, TimingLine
    from krok_helper.subtitle_render.domain.paint import KaraokeColors, KaraokeColorState
    from test_subtitle_skia_protocol import sample

    track, base = sample()
    char = TimingChar('H', 1000, role_label='A' if named else None)
    track = replace(track, lines=[TimingLine(chars=[char], end_ms=2000)])
    ink = KaraokeColorState(text=PaintFill(color='#405060'), shadow=PaintFill(color='#408010'),
                            glow=PaintFill(color='#FF4030'))
    base = replace(base, vertical=vertical, line_y_position='center', font_size_px=96,
                   glow_before_concentration_level=-1, glow_before_strength=9.0)

    def look(level, gain, split=False):
        values = dict(decoration_kind='both', decoration_before_sync=True,
                      karaoke_colors=KaraokeColors(before=ink, after=ink), shadow_offset_x=4, shadow_offset_y=3,
                      glow_before_radius_px=10, glow_after_radius_px=10, glow_strength=gain,
                      glow_concentration_level=level, glow_concentration_sync=not (split and levels[0] != levels[1]),
                      glow_before_concentration_level=levels[0] if split and levels[0] != levels[1] else None,
                      glow_before_strength=gains[0] if split and gains[0] != gains[1] else None)
        if named:
            return replace(base, custom_style_schemes={'A': SubtitleStyleScheme(**values)})
        return replace(base, **values)

    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        def render(style, generation, times):
            process.configure(track, style, width=640, height=360, dpr=1.5, fps=60)
            return collect(process, times, generation=generation)[0]

        first, midway, last, replay = render(look(levels[1], gains[1], True), 1, [750, 1500, 2250, 1500])
        before, = render(look(levels[0], gains[0]), 2, [750])
        after = render(look(levels[1], gains[1]), 3, [750, 1500, 2250])
    assert np.array_equal(first, before)
    assert np.array_equal(after[0], last) and np.array_equal(after[2], last)
    assert np.array_equal(midway, replay)
    # Compare the same wipe time. Raster anti-aliasing varies along the moving clip.
    assert np.count_nonzero(midway[..., 3] != after[1][..., 3]) > 100
    assert np.count_nonzero(first[..., 3] != midway[..., 3]) > 100
    assert np.count_nonzero(first[..., 3] != last[..., 3]) > 200


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_ruby_glow_uses_its_own_levels_and_per_phase_strength(binary, reading, target):
    track, style = glowing_ruby(reading, 'two_groups')
    style = replace(style, decoration_before_sync=True, decoration_kind='none',
                    ruby_decoration_kind='glow', glow_concentration_sync=False,
                    glow_before_concentration_level=-1, glow_concentration_level=1,
                    ruby_glow_before_concentration_level=2, ruby_glow_concentration_level=0,
                    glow_before_strength=0.5, glow_strength=2.5)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        def render(look, generation):
            configure(process, upper_ir(binary, (track, look), 1))
            return collect(process, [299, 550, 2300], generation=generation)[0]

        original = render(style, 1)
        no_before = render(replace(style, glow_before_strength=0), 2)
        no_after = render(replace(style, ruby_glow_concentration_level=-1), 3)
        disabled = render(replace(style, ruby_decoration_kind='none'), 4)
    assert np.array_equal(original[0], no_after[0]) and np.array_equal(original[2], no_before[2])
    assert np.array_equal(no_before[0], disabled[0]) and np.array_equal(no_after[2], disabled[2])
    assert all(np.count_nonzero(a != b) > 100 for a, b in zip(original, disabled))


def _opaque_glow(project, strength):
    track, style = glow_source(project, 'three_passes')
    colors = style.karaoke_colors
    colors = replace(colors, before=replace(colors.before, shadow=PaintFill(color='#E06010')),
                     after=replace(colors.after, shadow=PaintFill(color='#2078E0')))
    return track, replace(style, karaoke_colors=colors, glow_strength=strength)


def _strength_frames(binary, project, strengths, target, times):
    frames = {}
    for strength in strengths:
        ir = ir_for(binary, _opaque_glow(project, strength), dpr=1.5)
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames[strength], _ = collect(process, times)
    return frames


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_glow_strength_fills_the_core_without_widening_the_halo(binary, project, target):
    """The multiplier brightens dense glow up to x10 and whitens it; the reach stays put."""
    times = [0, 750, 2200]
    strengths = (1.0, 3.0, 10.0)
    frames = _strength_frames(binary, project, strengths, target, times)
    for index, t in enumerate(times):
        base, mid, high = (frames[s][index].astype(np.int64) for s in strengths)
        alpha = base[..., 3]
        assert alpha.any(), t
        # Reach: the faintly lit footprint barely changes, even at x10.
        reach = [int((frame[..., 3] >= 4).sum()) for frame in (base, mid, high)]
        assert reach[0] <= reach[1] <= reach[2] <= reach[0] * 1.03, (t, reach)
        # Core: half-covered glow keeps getting denser all the way to x10.
        core = (alpha > 64) & (alpha < 224)
        assert core.any(), t
        means = [frame[..., 3][core].mean() for frame in (base, mid, high)]
        assert means[0] + 20 < means[1] < means[2] - 5, (t, means)
        # Whitening lifts the weakest colour channel of the dense glow.
        dense = high[..., 3] > 200
        weakest = [frame[..., :3].min(axis=-1)[dense & (alpha > 64)].mean() for frame in (base, high)]
        assert weakest[1] > weakest[0] + 10, (t, weakest)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_glow_strength_below_one_dims_and_zero_removes_the_glow(binary, project, target):
    times = [750]
    frames = _strength_frames(binary, project, (1.0, 0.5, 0.0), target, times)
    track, style = _opaque_glow(project, 1.0)
    plain = ir_for(binary, (track, replace(style, decoration_kind='none', decoration_kind_before='none')), dpr=1.5)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, plain)
        unlit, _ = collect(process, times)
    base, dim = frames[1.0][0].astype(np.int64), frames[0.5][0].astype(np.int64)
    core = (base[..., 3] > 64) & (base[..., 3] < 224)
    assert dim[..., 3][core].mean() < base[..., 3][core].mean() - 20
    assert (dim[..., 3] >= 4).sum() <= (base[..., 3] >= 4).sum()
    assert np.array_equal(frames[0.0][0], unlit[0])


@pytest.mark.parametrize('strength,before', [(3.0, None), (10.0, None), (3.0, 0.5)])
def test_glow_strength_matches_between_gpu_and_raster(binary, project, strength, before):
    times = [0, 750, 2200]
    track, style = _opaque_glow(project, strength)
    if before is not None:
        style = replace(style, decoration_before_sync=True, glow_concentration_sync=False,
                        glow_before_concentration_level=0, glow_before_strength=before)
    ir = ir_for(binary, (track, style), dpr=1.5)
    draws = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, times)
        draws.append(frames)
    assert_glow_parity(times, None, *draws, ('strength', strength))
