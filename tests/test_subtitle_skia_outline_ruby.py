"""Solid main outlines under upper ruby and lower romanization keep the GPU placement."""
from dataclasses import replace
import copy
import json

import numpy as np
import pytest

from test_subtitle_skia_lower_geometry import application, binary, prepared_source, source
from test_subtitle_skia_lower_product import ir_for as lower_ir
from test_subtitle_skia_ruby_groups import project, reading, pages, annotated, mixed, configure
from test_subtitle_skia_protocol import collect, selection
from test_subtitle_skia_roles import colors
from test_subtitle_skia_primary_outline import within_one_pixel
from test_subtitle_skia_line_fade import premultiplied
from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.engine.render.skia_ir import build_skia_render_ir
from krok_helper.subtitle_render.native.sidecar import NativeRendererError
from skia_reference import SkiaRasterReference
from krok_helper.subtitle_render.native.protocol import apply_resolved_font_faces
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from krok_helper.subtitle_render.native.skia_fonts import resolve_skia_font
from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsProcess
from scripts.subtitle_gpu_baseline.policy import COMPARISON_BUDGETS


UPPER_TIMES = [299, 300, 550, 899, 900, 1100, 1400, 1700, 2100, 2300]
LOWER_TIMES = [199, 200, 350, 400, 450, 699, 800, 1200, 1900]


def outlined(style, layers, body_alpha='FF'):
    """Red/green body with blue/yellow primary and cyan/magenta outer outline."""
    base = colors(f'#{body_alpha}FF0000', f'#{body_alpha}00FF00')
    before = replace(base.before, stroke=PaintFill(color='#FF0000FF'), stroke2=PaintFill(color='#FF00FFFF'))
    after = replace(base.after, stroke=PaintFill(color='#FFFFFF00'), stroke2=PaintFill(color='#FFFF00FF'))
    return replace(style, karaoke_colors=replace(base, before=before, after=after),
                   stroke_width_px=6 if layers == 1 else 5, stroke2_enabled=layers == 2,
                   stroke2_width_px=4 if layers == 2 else 0)


def upper_source(reading, layers, body_alpha='FF'):
    track, style = reading
    style = outlined(style, layers, body_alpha)
    return track, replace(style, ruby_karaoke_colors=colors('#FF0000', '#00FF00'))


def upper_ir(binary, source, dpr):
    track, style = source
    with SkiaTextMetricsProcess(binary) as metrics:
        ir = build_skia_render_ir(track, style, measure=metrics.measure, resolve_font=resolve_skia_font,
                                  width=640, height=360, fps=60, dpr=dpr)
    apply_resolved_font_faces(ir)
    return ir


def bands(frame):
    """Separate vertical ink bands (reading, main, romanization)."""
    mask = frame[..., 3] > 127
    ys = np.flatnonzero(mask.any(axis=1))
    out = []
    for rows in (v for v in np.split(ys, np.flatnonzero(np.diff(ys) > 1) + 1) if len(v)):
        xs = np.flatnonzero(mask[rows[0]:rows[-1]+1].any(axis=0))
        out.append(np.array([xs.min(), rows[0], xs.max(), rows[-1]]))
    return out


def assert_annotated_parity(times, refs, frames, sample, expected_bands):
    """Band boxes and the sung front per band within 1px; whole frame within the text budget."""
    budget = COMPARISON_BUDGETS['image_categories']['text']
    templates = bands(refs[-1])
    assert len(templates) == expected_bands, (sample, len(templates))
    def sung(frame, top, bottom):
        band = frame[top:bottom].astype(float)
        # Isolate the sung green body from cyan/yellow outlines.
        green = np.maximum(band[..., 1] - np.maximum(band[..., 0], band[..., 2]), 0)
        return (green * band[..., 3] / 255**2).sum()

    ranges = [(max(box[1] - 2, 0), box[3] + 3) for box in templates]
    totals = [(sung(refs[-1], lo, hi), sung(frames[-1], lo, hi)) for lo, hi in ranges]
    for t, a, b in zip(times, refs, frames, strict=True):
        left, right = bands(a), bands(b)
        assert len(left) == len(right), (*sample, t, len(left), len(right))
        if left:
            assert np.max(np.abs(np.array(left) - np.array(right))) <= 1, (*sample, t, left, right)
        for template, (lo, hi), (full_a, full_b) in zip(templates, ranges, totals, strict=True):
            current_a, current_b = sung(a, lo, hi), sung(b, lo, hi)
            width = (full_a + full_b) / (2 * (template[3] - template[1] + 1))
            assert full_a > 0 and full_b > 0, (*sample, template, 'no sung ink')
            assert (current_a == 0) == (current_b == 0), (*sample, t, template)
            assert abs(current_a/full_a - current_b/full_b) * width <= 1, (*sample, t, template, 'front')
        ma, mb = a[..., 3] > 16, b[..., 3] > 16
        union = ma | mb
        if not union.any():
            continue
        assert within_one_pixel(ma, mb), (*sample, t, 'ink')
        assert (ma & mb).sum() / union.sum() >= budget['min_alpha_iou'], (*sample, t, 'mask')
        diff = abs(premultiplied(a)[union] - premultiplied(b)[union])
        assert diff.mean() <= budget['max_union_channel_mae'], (*sample, t, diff.mean())
        assert np.percentile(diff, 95) <= budget['max_union_p95'], (*sample, t, np.percentile(diff, 95))


def render_skia(binary, ir, times):
    out = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            configure(process, ir)
            frames, _ = collect(process, times)
        out.append(frames)
    return out


def multi_lane_source(pages, semantics, with_ruby):
    track, style = pages
    style = outlined(replace(style, layout_semantics=semantics, line_gap_px=125,
                             ruby_interval_px=12), 2)
    if with_ruby:
        return track, annotated_paint(style, 2)
    return replace(track, rubies=[]), style


def multi_lane_ir(binary, track, style, dpr):
    with SkiaTextMetricsProcess(binary) as metrics:
        ir = build_skia_render_ir(track, style, measure=metrics.measure, resolve_font=resolve_skia_font,
                                  width=640, height=720, fps=60, dpr=dpr)
    apply_resolved_font_faces(ir)
    return ir


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_multi_lane_outline_keeps_clocks_and_seeks(binary, pages, target, tmp_path):
    track, style = multi_lane_source(pages, 'n3_1074', True)
    ir = multi_lane_ir(binary, track, style, 1)
    assert 'p06_multi_lane_outline' in ir['required_features']
    assert [line['lane'] for line in ir['track']['lines']] == [0, 1, 2]
    assert all(line['ruby_groups'] for line in ir['skia_layout']['lines'])
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [100, 650, 1900, 650])
        replay, _ = collect(process, [650], generation=2)
    assert len(bands(frames[-2])) == 6
    assert not np.array_equal(frames[0], frames[2])
    assert np.array_equal(frames[1], frames[3]) and np.array_equal(frames[1], replay[0])
    if target == 'gpu':
        (tmp_path / 'multi-lane-outline-layout.json').write_text(json.dumps({
            'features': ir['required_features'],
            'lines': ir['skia_layout']['lines'],
            'clocks': [line['resolved_intervals'] for line in ir['track']['lines']],
        }, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('semantics,with_ruby,dpr', [
    ('legacy', False, 1), ('n3_1074', False, 1.5),
    ('legacy', True, 1.5), ('n3_1074', True, 1),
])
def test_multi_lane_outline_matches_gpu_raster(binary, pages, semantics, with_ruby, dpr):
    from skia_reference import render_raster_reference

    track, style = multi_lane_source(pages, semantics, with_ruby)
    times = [100, 200, 350, 650, 1200, 1900]
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(times), force_warp=False,
            track=track, width=640, height=720, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(round(720*dpr), round(640*dpr), 4) for p in raw]
    gpu, raster = render_skia(binary, multi_lane_ir(binary, track, style, dpr), times)
    sample = (semantics, with_ruby, dpr)
    expected = 6 if with_ruby else 3
    assert_annotated_parity(times, refs, gpu, (*sample, 'reference'), expected)
    assert_annotated_parity(times, gpu, raster, (*sample, 'Raster'), expected)


@pytest.mark.parametrize('layers', [1, 2])
@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_outlined_upper_ruby_declares_capability_and_replays(binary, reading, layers, target, tmp_path):
    source = upper_source(reading, layers)
    ir = upper_ir(binary, source, 1.5)
    features = ir['required_features']
    assert {'p06_outline_ruby', 'p06_primary_solid_outline', 'p05_resolved_ruby', 'p05_upper_ruby'} <= set(features)
    plain = upper_ir(binary, (source[0], replace(source[1], stroke_width_px=0, stroke2_enabled=False)), 1.5)
    assert 'p06_outline_ruby' not in plain['required_features']
    groups = ir['skia_layout']['lines'][0]['ruby_groups']
    # The outline widens the main box: the reading moves up by the main edge / 2.
    plain_groups = plain['skia_layout']['lines'][0]['ruby_groups']
    assert groups[0]['units'][0]['baseline_y'] < plain_groups[0]['units'][0]['baseline_y']
    order = [*UPPER_TIMES, 900, 299, 1700]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, order)
        configure(process, ir)
        again, _ = collect(process, [1100], generation=2)
    by_time = dict(zip(UPPER_TIMES, frames))
    for t, frame in zip(order[len(UPPER_TIMES):], frames[len(UPPER_TIMES):], strict=True):
        assert np.array_equal(frame, by_time[t]), (layers, t)
    assert np.array_equal(again[0], by_time[1100])
    if layers == 2 and target == 'gpu':
        (tmp_path / 'outline-ruby-layout.json').write_text(json.dumps({
            'features': features, 'line': ir['skia_layout']['lines'][0],
        }, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('outlined_reading', [False, True])
def test_outlined_lower_ruby_replays_all_three_bands(binary, source, target, outlined_reading):
    track, style, resolve = source
    style = outlined(style, 2)
    if outlined_reading:
        style = annotated_paint(style, 2)
    ir = lower_ir(binary, (track, style, resolve), dpr=1.5)
    assert {'p06_outline_ruby', 'p05_lower_ruby'} <= set(ir['required_features'])
    assert ('p06_ruby_solid_outline' in ir['required_features']) == outlined_reading
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [199, 450, 1900, 450])
    assert all(len(bands(frame)) == 3 for frame in frames)
    assert not np.array_equal(frames[0], frames[2])
    assert np.array_equal(frames[1], frames[-1])


def test_detached_lower_ruby_outline_can_change_width_on_its_own(binary, source):
    track, style, resolve = source
    lower = dict(stroke_before_blur_px=0, ruby_stroke_before_blur_px=4, ruby_stroke_blur_px=0,
                 stroke_before_width_px=0, ruby_latin_stroke_before_width_px=6,
                 ruby_latin_stroke_width_px=1, ruby_latin_stroke2_enabled=False)
    style = replace(style, lower_ruby_follow_upper=False, lower_ruby_style=lower)
    ir = lower_ir(binary, (track, style, resolve), dpr=1.5)
    line = ir["skia_layout"]["lines"][0]
    assert all("phase_outlines" not in cell for cell in line["cells"])
    lower_groups = [group for group in line["ruby_groups"] if group.get("lower")]
    assert lower_groups and lower_groups[0]["phase_outlines"] == [[6, 0], [1, 0]]
    assert lower_groups[0]["outline_blur"] == [[4, 0], [0, 0]]
    assert all("outline_blur" not in cell for cell in line["cells"])
    with SkiaRendererProcess(binary, selection=selection("raster")) as process:
        configure(process, ir)
        frames, _ = collect(process, [199, 450, 1900, 450])
    assert np.array_equal(frames[1], frames[-1])
    assert np.count_nonzero(frames[0][..., 3]) > np.count_nonzero(frames[2][..., 3])


@pytest.mark.parametrize("before,after,lower_before,expected", [
    (4, 12, 2, [[1, 0], [6, 0]]),
    (12, 4, None, [[2, 0], [2, 0]]),
])
def test_independent_lower_width_inherits_the_target_role(binary, source, before, after, lower_before, expected):
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme

    track, style, resolve = source
    line = track.lines[0]
    track = replace(track, lines=[replace(line, chars=[replace(c, role_label="A") for c in line.chars])])
    role = SubtitleStyleScheme(stroke_width_px=after, stroke_before_width_px=before,
                               n3_font_inheritance=True, stroke2_enabled=False)
    lower = dict(stroke_before_width_px=lower_before, ruby_stroke_width_px=None, ruby_latin_stroke_width_px=None)
    style = replace(style, stroke_width_px=3, ruby_stroke_width_px=None, custom_style_schemes={"A": role},
                    lower_ruby_follow_upper=False, lower_ruby_style=lower)
    ir = lower_ir(binary, (track, style, resolve))
    groups = ir["skia_layout"]["lines"][0]["ruby_groups"]
    reading = next(group for group in groups if group.get("lower"))
    assert reading["outlines"]["stroke"]["width"] == 6
    assert reading["phase_outlines"] == expected
    with SkiaRendererProcess(binary, selection=selection("raster")) as process:
        configure(process, ir)
        frames, _ = collect(process, [199, 450, 1900, 450])
    assert np.array_equal(frames[1], frames[-1])


def annotated_paint(style, layers, translucent=False):
    alpha = 'A0' if translucent else 'FF'
    colors_ = colors(f'#{alpha}FF0000', f'#{alpha}00FF00')
    before = replace(colors_.before, stroke=PaintFill(color=f'#{alpha}0000FF'), stroke2=PaintFill(color='#FF00FFFF'))
    after = replace(colors_.after, stroke=PaintFill(color=f'#{alpha}FFFF00'), stroke2=PaintFill(color='#FFFF00FF'))
    return replace(style, ruby_colors_follow_main=False, ruby_karaoke_colors=replace(colors_, before=before, after=after),
                   ruby_stroke_width_px=3, ruby_stroke2_enabled=layers == 2, ruby_stroke2_width_px=4)


def horizontal_ruby_outline(reading, shared):
    # Sharing the body's domain only matters for line-space gradients; paints now default to glyph space.
    track, style = upper_source(reading, 2)
    style = annotated_paint(style, 2)
    colors = style.ruby_karaoke_colors
    before = replace(colors.before, stroke=PaintFill(
        mode='gradient_horizontal', start_color='#FF0000', end_color='#0000FF', gradient_space='line'))
    after = replace(colors.after, stroke2=PaintFill(
        mode='gradient_horizontal', start_color='#00CCCC', end_color='#DDDD00', gradient_space='line'))
    return track, replace(style, ruby_karaoke_colors=replace(colors, before=before, after=after),
                          ruby_horizontal_gradient_with_main=shared)


def test_horizontal_annotation_outlines_share_the_authored_domain(binary, reading):
    times = [550, 1100, 2300]
    local = upper_ir(binary, horizontal_ruby_outline(reading, False), 1)
    shared = upper_ir(binary, horizontal_ruby_outline(reading, True), 1)
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, shared)
        frames, _ = collect(process, times)
        replay, _ = collect(process, times[::-1], generation=2)
        configure(process, local)
        local_frames, _ = collect(process, times, generation=3)
    assert np.array_equal(frames, replay[::-1])
    assert all(not np.array_equal(a, b) for a, b in zip(frames, local_frames, strict=True))


@pytest.mark.parametrize('shared', [False, True], ids=['local', 'body'])
def test_horizontal_annotation_outline_matches_gpu_raster(binary, reading, shared):
    from skia_reference import render_raster_reference

    track, style = horizontal_ruby_outline(reading, shared)
    times = (550, 1100, 1700, 2300)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(360, 640, 4) for p in raw]
    gpu, raster = render_skia(binary, upper_ir(binary, (track, style), 1), times)
    assert_annotated_parity(times, refs, gpu, ('horizontal_ruby_outline', shared), 2)
    assert_annotated_parity(times, gpu, raster, ('horizontal_ruby_outline', shared, 'raster'), 2)


def image_ruby_paints(reading, image):
    """Annotation fill and outlines painted with an image paint (``image`` may be missing)."""
    track, style = upper_source(reading, 2)
    style = annotated_paint(style, 2)
    colors = style.ruby_karaoke_colors

    def textured(color, scale=100):
        return PaintFill(mode='image', image_path=str(image), image_scale_pct=scale, color=color)

    before = replace(colors.before, text=textured('#FFE04418'), stroke=textured('#FF2040E0', 137),
                     stroke2=textured('#FF30C0C0', 61))
    after = replace(colors.after, stroke=textured('#FFFFCC00', 61), stroke2=textured('#FFCC30CC', 137))
    return track, replace(style, ruby_karaoke_colors=replace(colors, before=before, after=after))


@pytest.mark.parametrize('present', [True, False], ids=['image', 'missing'])
@pytest.mark.parametrize('karaoke', ['none', 'utopia'])
def test_annotation_image_paints_match_gpu_raster(binary, reading, tmp_path, present, karaoke):
    """Image outlines tile the GPU's bitmap brush; a missing image paints the paint's colour."""
    from skia_reference import render_raster_reference
    from test_subtitle_skia_image_fills import pattern, write_png

    image = write_png(tmp_path / 'outline.png', pattern('opaque')) if present else tmp_path / 'ない.png'
    track, style = image_ruby_paints(reading, image)
    style = replace(style, karaoke_anim=karaoke)
    times = (550, 1100, 1700, 2300)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(360, 640, 4) for p in raw]
    gpu, raster = render_skia(binary, upper_ir(binary, (track, style), 1), times)
    assert_annotated_parity(times, refs, gpu, ('image_ruby_paints', present, karaoke), 2)
    assert_annotated_parity(times, gpu, raster, ('image_ruby_paints', present, karaoke, 'raster'), 2)


def test_vertical_gradient_on_both_annotation_outline_layers(binary, reading):
    track, style = upper_source(reading, 2)
    style = annotated_paint(style, 2)
    palette = style.ruby_karaoke_colors
    before = replace(palette.before, stroke=PaintFill(mode='gradient_vertical',
                     start_color='#FF0000FF', end_color='#FFFF00FF'), stroke2=PaintFill(color='#FF000000'))
    after = replace(palette.after, stroke2=PaintFill(mode='gradient_vertical',
                    start_color='#FFFF00FF', end_color='#FFFF0000'))
    style = replace(style, ruby_karaoke_colors=replace(palette, before=before, after=after))
    ir = upper_ir(binary, (track, style), 1)
    assert ir['skia_layout']['ruby_outline_gradient_schema'] == 1
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [250, 1000, 2300])
        replay, _ = collect(process, [1000], generation=2)
    assert np.array_equal(frames[1], replay[0])
    # The before primary ring varies red and the after outer ring varies blue.
    opaque = frames[0][..., 3] == 255
    primary = opaque & (frames[0][..., 1] == 0) & (frames[0][..., 2] == 255)
    assert len(np.unique(frames[0][primary, 0])) > 5
    opaque = frames[2][..., 3] == 255
    outer = opaque & (frames[2][..., 0] == 255) & (frames[2][..., 1] == 0)
    assert len(np.unique(frames[2][outer, 2])) > 5


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_annotated_solid_outlines_preserve_final_wipe_and_replay(binary, reading, target, tmp_path):
    track, style = upper_source(reading, 2)
    ir = upper_ir(binary, (track, annotated_paint(style, 2, True)), 1.5)
    layout = ir['skia_layout']
    assert 'p06_ruby_solid_outline' in ir['required_features'] and layout['ruby_solid_outline_schema'] == 1
    ruby = layout['lines'][0]['ruby_groups'][0]
    assert set(ruby['outlines']) == {'stroke', 'stroke2'}
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [299, 900, 2300, 900])
        again, _ = collect(process, [900], generation=2)
    assert np.array_equal(frames[1], frames[-1]) and np.array_equal(frames[1], again[0])
    assert not np.array_equal(frames[0], frames[2])
    if target == 'gpu':
        (tmp_path / 'ruby-solid-outline-layout.json').write_text(json.dumps(ruby, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('layers,translucent', [(1, False), (2, False), (2, True)])
@pytest.mark.parametrize('dpr', [1, 1.5])
def test_annotated_solid_outlines_match_gpu_raster(binary, reading, layers, translucent, dpr):
    from skia_reference import render_raster_reference

    track, style = upper_source(reading, 2)
    style = annotated_paint(style, layers, translucent)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(UPPER_TIMES), force_warp=False, track=track,
                                   width=640, height=360, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(round(360*dpr), round(640*dpr), 4) for p in raw]
    gpu, raster = render_skia(binary, upper_ir(binary, (track, style), dpr), UPPER_TIMES)
    sample = ('ruby_outline', layers, translucent, dpr)
    assert_annotated_parity(UPPER_TIMES, refs, gpu, sample, 2)
    assert_annotated_parity(UPPER_TIMES, gpu, raster, (*sample, 'raster'), 2)


@pytest.mark.parametrize('dpr', [1, 1.5])
def test_lower_annotated_solid_outlines_match_gpu_raster(binary, source, dpr):
    from skia_reference import render_raster_reference

    track, style, resolve = source
    style = annotated_paint(outlined(style, 2), 2)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(LOWER_TIMES), force_warp=False, track=track,
                                   width=900, height=600, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(round(600*dpr), round(900*dpr), 4) for p in raw]
    ir = lower_ir(binary, (track, style, resolve), dpr=dpr)
    assert {'p06_ruby_solid_outline', 'p05_lower_ruby'} <= set(ir['required_features'])
    assert all('outlines' in group for group in ir['skia_layout']['lines'][0]['ruby_groups'])
    gpu, raster = render_skia(binary, ir, LOWER_TIMES)
    sample = ('lower_ruby_outline', dpr)
    assert_annotated_parity(LOWER_TIMES, refs, gpu, sample, 3)
    assert_annotated_parity(LOWER_TIMES, gpu, raster, (*sample, 'raster'), 3)


@pytest.mark.parametrize('text,first,second', [('AA', 4, 2), ('字字', 8, 4)])
def test_ruby_ratio_links_outer_switch_separately_from_width(binary, reading, text, first, second):
    track, style = upper_source(reading, 2)
    ruby = replace(track.rubies[0], reading=text, reading_parts=[text[0], '', text[1]])
    track = replace(track, rubies=[ruby])
    style = replace(style, font_size_px=80, ruby_font_size_pct=50, ruby_latin_font_size_pct=25,
                    stroke_width_px=16, stroke2_width_px=8, stroke2_enabled=True,
                    latin_stroke_width_px=None, latin_stroke2_width_px=None, latin_stroke2_enabled=None,
                    ruby_colors_follow_main=True, ruby_karaoke_colors=None,
                    ruby_stroke_width_px=None, ruby_stroke2_width_px=None, ruby_stroke2_enabled=False,
                    ruby_latin_stroke_width_px=None, ruby_latin_stroke2_width_px=None,
                    ruby_latin_stroke2_enabled=False)
    ir = upper_ir(binary, (track, style), 1)
    outlines = ir['skia_layout']['lines'][0]['ruby_groups'][0]['outlines']
    assert (outlines['stroke']['width'], outlines['stroke2']['width']) == (first, second)
    fixed = replace(style, ruby_stroke_width_px=first, ruby_stroke2_width_px=second,
                    ruby_latin_stroke_width_px=first, ruby_latin_stroke2_width_px=second,
                    ruby_stroke2_enabled=True, ruby_latin_stroke2_enabled=True)
    baseline = render_skia(binary, upper_ir(binary, (track, fixed), 1), [400, 1500])
    for actual, expected in zip(render_skia(binary, ir, [400, 1500]), baseline, strict=True):
        assert np.array_equal(actual, expected)
    for disabled in (replace(fixed, stroke2_enabled=False), replace(style, ruby_colors_follow_main=False)):
        ir = upper_ir(binary, (track, disabled), 1)
        assert 'stroke2' not in ir['skia_layout']['lines'][0]['ruby_groups'][0]['outlines']


@pytest.mark.parametrize('text,width', [('AA', 7), ('字字', 3), ('A字', 3)])
def test_annotation_outline_width_follows_the_whole_reading_script(binary, reading, text, width):
    from skia_reference import render_raster_reference

    track, style = upper_source(reading, 2)
    ruby = replace(track.rubies[0], reading=text, reading_parts=[text[0], '', text[1]])
    track = replace(track, rubies=[ruby])
    style = replace(annotated_paint(style, 2, True), ruby_latin_stroke_width_px=7, ruby_latin_stroke2_width_px=5)
    dpr = 1.5
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(UPPER_TIMES), force_warp=False, track=track,
                                   width=640, height=360, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(540, 960, 4) for p in raw]
    ir = upper_ir(binary, (track, style), dpr)
    outlines = ir['skia_layout']['lines'][0]['ruby_groups'][0]['outlines']
    assert outlines['stroke']['width'] == width
    gpu, raster = render_skia(binary, ir, UPPER_TIMES)
    assert_annotated_parity(UPPER_TIMES, refs, gpu, (text, width), 2)
    assert_annotated_parity(UPPER_TIMES, gpu, raster, (text, width, 'raster'), 2)


@pytest.mark.parametrize('semantics', ['legacy', 'n3_1074'])
@pytest.mark.parametrize('layers,body_alpha', [(1, 'FF'), (2, 'FF'), (2, 'A0')])
@pytest.mark.parametrize('dpr', [1, 1.5])
def test_outlined_upper_ruby_matches_gpu_raster(binary, reading, semantics, layers, body_alpha, dpr):
    from skia_reference import render_raster_reference
    track, style = upper_source(reading, layers, body_alpha)
    style = replace(style, layout_semantics=semantics)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(UPPER_TIMES), force_warp=False, track=track,
                                   width=640, height=360, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(round(360*dpr), round(640*dpr), 4) for p in raw]
    gpu, raster = render_skia(binary, upper_ir(binary, (track, style), dpr), UPPER_TIMES)
    sample = ('upper', semantics, layers, body_alpha, dpr)
    assert_annotated_parity(UPPER_TIMES, refs, gpu, sample, 2)
    assert_annotated_parity(UPPER_TIMES, gpu, raster, (*sample, 'raster'), 2)


@pytest.mark.parametrize('semantics', ['legacy', 'n3_1074'])
@pytest.mark.parametrize('layers', [1, 2])
@pytest.mark.parametrize('dpr', [1, 1.5])
def test_outlined_upper_and_lower_ruby_match_gpu_raster(binary, source, semantics, layers, dpr):
    from skia_reference import render_raster_reference
    track, style, resolve = source
    style = replace(outlined(style, layers), layout_semantics=semantics)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(LOWER_TIMES), force_warp=False, track=track,
                                   width=900, height=600, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(round(600*dpr), round(900*dpr), 4) for p in raw]
    ir = lower_ir(binary, (track, style, resolve), dpr=dpr)
    assert {'p06_outline_ruby', 'p05_lower_ruby'} <= set(ir['required_features'])
    gpu, raster = render_skia(binary, ir, LOWER_TIMES)
    sample = ('lower', semantics, layers, dpr)
    assert_annotated_parity(LOWER_TIMES, refs, gpu, sample, 3)
    assert_annotated_parity(LOWER_TIMES, gpu, raster, (*sample, 'raster'), 3)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('animation', ['utopia', 'zoom_pulse'])
def test_ruby_utopia_singing_preserves_units_and_replay(binary, reading, target, animation, tmp_path):
    track, style = upper_source(reading, 2)
    style = annotated_paint(style, 2, True)
    zoom = animation == 'zoom_pulse'
    ir = upper_ir(binary, (track, replace(style, karaoke_anim=animation)), 1.5)
    static = upper_ir(binary, (track, style), 1.5)
    assert {'p07_singing_scale', 'p07_ruby_singing_scale'} <= set(ir['required_features'])
    line = ir['skia_layout']['lines'][0]
    group, = line['ruby_groups']
    assert all('utopia_layout_left' in unit for unit in group['units'])
    assert ('p07_ruby_zoom_pulse' in ir['required_features']) == zoom
    if zoom:
        assert np.isfinite(group['zoom_pivot_y'])
        assert all(unit['utopia_layout_left'] <= unit['utopia_layout_right'] for unit in group['units'])
    assert [u['interval_ms'] for u in group['units']] == [
        u['interval_ms'] for u in static['skia_layout']['lines'][0]['ruby_groups'][0]['units']
    ]
    bad = copy.deepcopy(ir)
    del bad['skia_layout']['lines'][0]['ruby_groups'][0]['units'][0][
        'utopia_layout_right' if zoom else 'utopia_layout_left']
    invalid = [bad]
    if zoom:
        bad_center = copy.deepcopy(ir)
        bad_center['skia_layout']['lines'][0]['ruby_groups'][0]['zoom_pivot_y'] = None
        invalid.append(bad_center)
    settled = 2400
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [299, 550, 1400, settled, 550])
        for malformed in invalid:
            with pytest.raises(NativeRendererError):
                configure(process, malformed)
        again, _ = collect(process, [550], generation=2)
        configure(process, static)
        still, _ = collect(process, [299, 550, 1400, settled], generation=3)
    assert np.array_equal(frames[1], frames[-1]) and np.array_equal(frames[1], again[0])
    assert np.array_equal(frames[-2], still[-1])
    assert not np.array_equal(frames[1], still[1])
    if target == 'gpu':
        name = 'ruby-zoom-pulse-layout.json' if zoom else 'ruby-singing-scale-layout.json'
        (tmp_path / name).write_text(json.dumps(line, sort_keys=True), encoding='utf-8')


@pytest.mark.parametrize('case,dpr', [('upper', 1), ('upper', 1.5), ('outlined', 1), ('outlined', 1.5),
                                     ('lower', 1.5), ('zoom', 1), ('zoom', 1.5), ('zoom_japanese', 1.5)])
def test_ruby_utopia_singing_matches_gpu_raster(binary, reading, source, case, dpr):
    from skia_reference import render_raster_reference

    if case == 'lower':
        track, style, resolve = source
        style = replace(annotated_paint(outlined(style, 2), 2), karaoke_anim='utopia')
        width, height, times = 900, 600, LOWER_TIMES
        ir = lower_ir(binary, (track, style, resolve), dpr=dpr)
    else:
        track, style = upper_source(reading, 2)
        zoom = case in {'zoom', 'zoom_japanese'}
        if case in {'outlined', 'zoom'}:
            style = annotated_paint(style, 2, True)
        if case == 'zoom_japanese':
            ruby, = track.rubies
            track = replace(track, rubies=[replace(ruby, reading='字字', reading_parts=['字', '', '字'])])
            style = replace(annotated_paint(style, 2), zoom_pulse_curve_level=3, zoom_pulse_peak_pct=140)
        style = replace(style, karaoke_anim='zoom_pulse' if zoom else 'utopia')
        width, height, times = 640, 360, UPPER_TIMES
        if zoom:
            times = sorted({*times, 950, 1199, 1200, 1950, 2199, 2200, 2399, 2400})
        ir = upper_ir(binary, (track, style), dpr)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, tuple(times), force_warp=False, track=track,
                                   width=width, height=height, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(round(height*dpr), round(width*dpr), 4) for p in raw]
    gpu, raster = render_skia(binary, ir, times)
    count = 3 if case == 'lower' else 2
    assert_annotated_parity(times, refs, gpu, (case, dpr), count)
    assert_annotated_parity(times, gpu, raster, (case, dpr, 'raster'), count)
