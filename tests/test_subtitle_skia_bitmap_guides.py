"""Line-prefix bitmap guides (bitmap_guide_schema=1) against the existing GPU."""
from dataclasses import replace
import copy

import numpy as np
import pytest
from test_subtitle_skia_lower_geometry import prepared_source, source as lower_source
from PyQt6.QtGui import QColor, QImage

from test_subtitle_skia_rtl_flow import application, binary, collect, configure, ir_for, project, selection
from test_subtitle_skia_roles import colors
from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.domain.timing import GuideSymbol, LineAnimationOverride, RubyAnnotation
from krok_helper.subtitle_render.engine.guide.skia_bitmap import bitmap_guide_box
from krok_helper.subtitle_render.native.sidecar import NativeRendererError
from skia_reference import SkiaRasterReference
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess

TIMES = (250, 600, 900, 1250, 1500, 2600, 3700, 4200)


def image(path, width=12, height=12, color='#30FF80'):
    picture = QImage(width, height, QImage.Format.Format_ARGB32)
    picture.fill(QColor(color))
    for x in range(width // 3):
        for y in range(height):
            picture.setPixelColor(x, y, QColor('#FF3050'))
    assert picture.save(str(path))
    return str(path)


@pytest.mark.parametrize('gradient', [False, True], ids=['solid', 'gradient'])
def test_prefix_avatar_uses_existing_line_fade(binary, project, tmp_path, gradient):
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity
    from test_subtitle_skia_vector_guides import guide_source

    track, style = guide_source(project)
    style = replace(style, stroke_width_px=3, entry_anim='none', exit_anim='none', karaoke_anim='none')
    if gradient:
        fill = PaintFill(mode='gradient_horizontal', start_color='#17CE77', end_color='#FFAA32')
        palette = style.karaoke_colors
        style = replace(style, karaoke_colors=replace(palette, before=replace(palette.before, text=fill)))
    path = image(tmp_path / 'avatar.png')
    symbol = GuideSymbol(kind='bitmap', bitmap_before_path=path, bitmap_after_path=path, duration_ms=300)
    line, = track.lines
    fade = LineAnimationOverride(entry_anim='fade', entry_duration_ms=600, karaoke_anim='none')
    chars = [replace(char, start_ms=char.start_ms + 1000) for char in line.chars]
    track = replace(track, lines=[replace(line, chars=chars, end_ms=line.end_ms + 1000,
                                         guide_symbol=symbol, animation_override=fade,
                                         display_start_override_ms=0, display_end_override_ms=3500)])
    times = (250, 450, 750, 1100)
    ir = ir_for(binary, (track, style))
    assert {'p08_bitmap_guides', 'p07_line_fade'} <= set(ir['required_features'])
    assert ('p06_unscaled_paint_fade' in ir['required_features']) == gradient
    assert ir['track']['lines'][0]['entry_duration_ms'] == 600
    gpu, raster = render_skia(binary, ir, times)
    assert 0 < gpu[0][..., 3].sum() < gpu[-1][..., 3].sum()
    reference = None
    from skia_reference import render_raster_reference

    with SkiaRasterReference() as process:
        _, pixels = render_raster_reference(process, style, times, force_warp=False, track=track,
                                      width=640, height=360, realization_enabled=False)
    reference = [np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in pixels]
    assert_glow_parity(times, reference, gpu, raster, 'avatar_line_fade', check_p00_edges=True)


def p00_guide(tmp_path, *, family=None, **changes):
    """The original P00 guide_bitmap: Utopia singing, upper ruby, double outlines and glow."""
    from scripts.subtitle_gpu_baseline.cases import build_cases
    case = next(case for case in build_cases(tmp_path / 'assets') if case.case_id == 'guide_bitmap')
    line = case.track.lines[0]
    if family is not None:
        # Protocol and seek tests use the same generated font on every OS.
        line = replace(line, chars=[replace(char, text=text)
                                    for char, text in zip(line.chars, 'A字A字字한', strict=True)])
        ruby, = case.track.rubies
        style = replace(case.style, font_family=family, font_family_latin=family,
                        ruby_font_family=family, ruby_font_family_latin=family)
        case = replace(case, style=style, track=replace(case.track, rubies=[replace(ruby, kanji='字한', reading='AAAA')]))
    track = replace(case.track, lines=[replace(line, guide_symbol=replace(line.guide_symbol, **changes))])
    return case, track


def test_guide_box_follows_the_gpu_sizing_contract(tmp_path):
    from krok_helper.subtitle_render.domain.timing import GuideSymbol
    wide = image(tmp_path / 'wide.png', 30, 20)
    tall = image(tmp_path / 'tall.png', 8, 24)
    metrics = {'ascent': 66.0, 'descent': 22.0}
    symbol = GuideSymbol(kind='bitmap', bitmap_before_path=tall, bitmap_after_path=wide, bitmap_zoom_percent=150,
                         bitmap_margin_left_px=3, bitmap_margin_right_px=-5, bitmap_margin_bottom_px=4)
    # The after image sizes the cell; integer height 90*150//100, fractional width.
    advance, ink = bitmap_guide_box(symbol, 90, metrics, 5)
    assert ink == (3.0, 22 + 2 - 4 - 135.0, 3 + 202.5, 22 + 2 - 4)
    assert advance == 202.5 + 3 - 5
    fixed, fixed_ink = bitmap_guide_box(replace(symbol, bitmap_fix_size=True, bitmap_after_path=None), 90, metrics, 0)
    assert fixed == 8 + 3 - 5 and fixed_ink == (3.0, 22 - 4 - 24.0, 11.0, 18.0)
    collapsed, _ = bitmap_guide_box(replace(symbol, bitmap_margin_right_px=-400), 90, metrics, 0)
    assert collapsed == 0


@pytest.mark.parametrize('alignment,margin_left,margin_right,expected_ink', [
    ('left', 7, 9, (15, 27)), ('right', 7, 9, (611, 623)),
    ('left', -4, 9, (8, 20)), ('right', 7, -4, (620, 632)),
])
def test_opt_in_line_edges_keep_bitmap_guide_margins(binary, project, tmp_path,
                                                    alignment, margin_left, margin_right, expected_ink):
    track, style = project
    guide = GuideSymbol(kind='bitmap', bitmap_before_path=image(tmp_path / 'margin.png'), bitmap_fix_size=True,
                        bitmap_margin_left_px=margin_left, bitmap_margin_right_px=margin_right)
    line = track.lines[0]
    track = replace(track, lines=[replace(line, chars=line.chars[:1], inline_guide_symbols={0: guide})])
    style = replace(style, include_ruby_in_line_width=True, line_horizontal_layout='asymmetric',
                    line_alignments=[alignment], horizontal_margin_px=8)
    cell = ir_for(binary, (track, style))['skia_layout']['lines'][0]['cells'][0]
    left, _, right, _ = cell['metrics']['ink']
    assert (cell['origin_x'] + left, cell['origin_x'] + right) == pytest.approx(expected_ink)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_p00_bitmap_guide_ir_and_forgeries_keep_scene(binary, project, tmp_path, target):
    case, track = p00_guide(tmp_path, family=project[1].font_family)
    ir = ir_for(binary, (track, case.style))
    assert 'p08_bitmap_guides' in ir['required_features'] and ir['skia_layout']['bitmap_guide_schema'] == 1
    assert 'p05_vector_guides' not in ir['required_features']
    source, = ir['track']['lines']
    final, = ir['skia_layout']['lines']
    assert source['chars'][0]['text'] == '￼' and 'bitmap_guide' in source['chars'][0]
    assert [c['start_ms'] for c in source['chars'][:2]] == [200, 1200]
    cell = final['cells'][0]
    assert cell['metrics']['bitmap_guide'] and cell['metrics']['glyphs'] == []
    assert cell['metrics']['advance'] == 90 and cell['metrics']['ink'][2] - cell['metrics']['ink'][0] == 90
    # Ruby ownership moves with the prefix cell into the render cells.
    group, = final['ruby_groups']
    assert group['units'][0]['interval_ms'][0] >= source['resolved_intervals'][5][0]
    forgeries = []
    for mutation in ('ink', 'advance', 'wipe', 'identity'):
        bad = copy.deepcopy(ir)
        forged = bad['skia_layout']['lines'][0]['cells'][0]
        if mutation == 'ink': forged['metrics']['ink'][3] += 1
        elif mutation == 'advance': forged['metrics']['advance'] += .5
        elif mutation == 'wipe': forged['wipe_right'] += 2
        else: forged['metrics']['font_identity'] = 'vector:x'
        forgeries.append(bad)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        before, _ = collect(process, [600])
        for bad in forgeries:
            with pytest.raises(NativeRendererError):
                configure(process, bad)
        after, _ = collect(process, [600], generation=2)
        unrelated = copy.deepcopy(ir)
        unrelated['required_features'].append('p06_static_shadow')
        configure(process, unrelated)
        replay, _ = collect(process, [600], generation=3)
    assert before[0].any() and np.array_equal(before[0], after[0])
    assert np.array_equal(before[0], replay[0])


MISSING_GUIDE_IMAGES = {
    'after': lambda missing: dict(bitmap_after_path=missing),
    'both': lambda missing: dict(bitmap_before_path=missing, bitmap_after_path=missing),
    # The N3 colour-separation placeholder: before-only, undecorated, pulls the lyric back over itself.
    'placeholder': lambda missing: dict(bitmap_before_path=missing, bitmap_after_path=None,
                                        bitmap_margin_right_px=-9999, bitmap_no_decor=True),
}


@pytest.mark.parametrize('missing', list(MISSING_GUIDE_IMAGES))
def test_missing_bitmap_guide_images_keep_the_box_and_draw_nothing_like_gpu_raster(
        binary, application, tmp_path, missing):
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    changes = MISSING_GUIDE_IMAGES[missing](str(tmp_path / 'missing.png'))
    case, track = p00_guide(tmp_path, **changes)
    case = replace(case, track=track, case_id=f'missing_{missing}_bitmap_guide')
    assert_ruby_transition_gpu_parity(binary, case, (1400, 1700, 2600, 3830))


def decorated_inline_guide(tmp_path, family=None):
    case, track = p00_guide(tmp_path, family=family)
    line, = track.lines
    guide = replace(line.guide_symbol, count=1)
    prefix = replace(guide, replacement_prefix=(line.chars[0].text,))
    line = replace(line, guide_symbol=prefix, inline_guide_symbols={2: guide})
    return replace(case, track=replace(track, lines=[line]), case_id='decorated_inline_bitmap_guide')


def test_decorated_inline_bitmap_guide_keeps_scene_after_missing_capability(binary, project, tmp_path):
    case = decorated_inline_guide(tmp_path, project[1].font_family)
    ir = ir_for(binary, (case.track, case.style))
    feature = 'p08_inline_bitmap_decoration'
    assert feature in ir['required_features']
    bad = copy.deepcopy(ir)
    bad['required_features'].remove(feature)
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        first, _ = collect(process, [1400, 2600])
        configure(process, bad)  # The capability no longer gates this composition.
        replay, _ = collect(process, [2600, 1400], generation=2)
    assert np.array_equal(first, replay[::-1])
    assert all(frame.any() for frame in first)


def test_decorated_inline_bitmap_guide_matches_gpu_raster(binary, application, tmp_path):
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    case = decorated_inline_guide(tmp_path)
    assert_ruby_transition_gpu_parity(binary, case, (1400, 1700, 2600, 3830))


def animated_lyric_guide(tmp_path, family=None):
    from test_subtitle_skia_line_motion import animated_alpha_band

    animation = animated_alpha_band(tmp_path)
    case, track = p00_guide(tmp_path, family=family, bitmap_before_path=animation,
                           bitmap_after_path=animation, bitmap_fix_size=False, bitmap_zoom_percent=100)
    line, = track.lines
    line = replace(line, display_start_override_ms=350, display_end_override_ms=6100)
    return replace(case, track=replace(track, lines=[line]), case_id='animated_lyric_guide')


def animated_guide_times(ir):
    line, = ir['track']['lines']
    guide = next(cell['bitmap_guide'] for cell in line['chars'] if cell.get('bitmap_guide'))
    anchor = guide['anim_anchor_ms']
    last_word_end = max(interval[1] for interval in line['resolved_intervals'])
    after = anchor + (max(last_word_end - anchor, 0) + 499) // 250 * 250
    assert line['display_start_ms'] <= anchor and after + 100 < line['display_end_ms']
    return anchor, anchor + 99, anchor + 100, anchor + 250, after, after + 99, after + 100


def test_animated_lyric_guides_follow_authored_anchor_and_seek(binary, project, tmp_path):
    case = animated_lyric_guide(tmp_path, project[1].font_family)
    ir = ir_for(binary, (case.track, case.style))
    feature = 'p08_animated_bitmap_guides'
    assert feature in ir['required_features']
    times = animated_guide_times(ir)
    bad = copy.deepcopy(ir)
    bad['required_features'].remove(feature)
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
        before, before_tail, during, _, after, after_tail, after_next = frames
        configure(process, bad)  # The declaration only names a mode; animation still follows the image.
        replay, _ = collect(process, times[::-1], generation=2)
    assert np.array_equal(frames, replay[::-1])
    assert before.any()
    assert np.array_equal(after, after_tail)
    assert np.count_nonzero(np.abs(before_tail[..., 3].astype(int) - during[..., 3]) > 64) > 100
    assert np.count_nonzero(np.abs(after_tail[..., 3].astype(int) - after_next[..., 3]) > 64) > 100


def test_animated_lyric_guides_match_gpu_raster(binary, application, tmp_path):
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    case = animated_lyric_guide(tmp_path)
    ir = ir_for(binary, (case.track, case.style))
    assert_ruby_transition_gpu_parity(binary, case, animated_guide_times(ir))


def rtl_bitmap_guide(project, tmp_path):
    from test_subtitle_skia_rtl_flow import rtl_source
    from krok_helper.subtitle_render.domain.timing import GuideSymbol

    track, style = rtl_source(project)
    line, = track.lines
    guide = GuideSymbol(kind='bitmap', bitmap_no_decor=True, count=1, bitmap_fix_size=True,
                        bitmap_before_path=image(tmp_path / 'before.png', 32, 24, '#F06C23'),
                        bitmap_after_path=image(tmp_path / 'after.png', 32, 24, '#51C9F5'))
    return replace(track, lines=[replace(line, guide_symbol=guide, inline_guide_symbols={2: guide})]), style


def test_rtl_bitmap_guide_keeps_scene_after_missing_capability(binary, project, tmp_path):
    ir = ir_for(binary, rtl_bitmap_guide(project, tmp_path))
    bad = copy.deepcopy(ir)
    bad['required_features'].remove('p08_rtl_bitmap_guides')
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [250, 750, 1100])
        configure(process, bad)  # The capability no longer gates this composition.
        replay, _ = collect(process, [1100, 750, 250], generation=2)
    assert np.array_equal(frames, replay[::-1]) and all(frame.any() for frame in frames)


def test_rtl_bitmap_guides_match_gpu_raster(binary, project, tmp_path):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = rtl_bitmap_guide(project, tmp_path)
    times = (250, 550, 750, 1100, 1550)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, realization_enabled=False)
    reference = [np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw]
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    assert_glow_parity(times, reference, gpu, raster, 'rtl_bitmap_guide', check_p00_edges=True)


@pytest.mark.parametrize('effect', ['spin_flip', 'utopia'])
def test_bitmap_guide_scales_with_character_entry_and_exit(binary, project, tmp_path, effect):
    from test_subtitle_skia_character_transform import transform_source
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = transform_source(project, effect, effect)
    if effect == 'utopia':
        style = replace(style, karaoke_anim='utopia', line_tail_ms=1100)
    guide = GuideSymbol(kind='bitmap', bitmap_before_path=image(tmp_path / 'fixed.png', color='#30FF80'),
                        bitmap_no_decor=False, bitmap_fix_size=True, bitmap_margin_bottom_px=18)
    line, = track.lines
    track = replace(track, lines=[replace(line, inline_guide_symbols={1: guide})])
    times = (85, 180, 260, 480, 700, 1100, 2580, 2680, 2750)
    if effect == 'utopia':
        times = (55, 180, 260, 480, 700, 1100, 2020, 2280, 2580)
    dpr = 3
    reference = None
    from skia_reference import render_raster_reference

    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, dpr=dpr, realization_enabled=False)
    reference = [np.frombuffer(frame, np.uint8).reshape(1080, 1920, 4) for frame in raw]
    ir = ir_for(binary, (track, style), dpr=dpr)
    assert ir['track']['lines'][0]['chars'][1]['bitmap_guide']['no_decor'] is False
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, reference, gpu, raster, ('bitmap_guide_character_opacity', effect), check_p00_edges=True)
    for frames in (gpu, raster):
        parts = []
        for frame in frames:
            r, g, b, a = np.moveaxis(frame, -1, 0)
            pixels = (a > 10) & (g > 245) & (r < 70) & (b > 90) & (b < 160)
            parts.append((int(a[pixels].max()) if pixels.any() else 0, int(pixels.sum())))
        assert parts[0] == (0, 0)
        assert 0 < parts[1][0] < parts[2][0] < parts[4][0] == 255
        assert 0 < parts[1][1] < parts[2][1] < parts[4][1]
        assert parts[4] == parts[5]  # Singing alone does not pulse the image.
        assert 0 < parts[6][1] < parts[4][1]
        assert parts[-1] == (0, 0)


@pytest.mark.parametrize('entry,exit_', [
    ('wave_in', 'scatter_out'), ('tracking_in', 'converge_out'), ('char_drip', 'char_drip'),
])
def test_added_bitmap_guide_moves_with_character_transitions(binary, project, tmp_path, entry, exit_):
    from test_subtitle_skia_character_transform import transform_source
    from test_subtitle_skia_outline_ruby import render_skia

    track, style = transform_source(project, entry, exit_)
    guide = GuideSymbol(kind='bitmap', duration_ms=200, bitmap_fix_size=True, bitmap_no_decor=True,
                        bitmap_before_path=image(tmp_path / 'marker.png', 36, 32, '#FF00FF'))
    track = replace(track, lines=[replace(track.lines[0], guide_symbol=guide)])
    ir = ir_for(binary, (track, style))

    def center(frame):
        r, g, b, a = np.moveaxis(frame, -1, 0)
        y, x = np.where((r > 220) & (b > 220) & (g < 30) & (a > 20))
        assert x.size
        return np.array([x.mean(), y.mean()])

    for frames in render_skia(binary, ir, (75, 800, 2520)):
        entering, steady, leaving = map(center, frames)
        if entry == 'tracking_in':
            assert entering[0] < steady[0] - 5
        elif entry == 'wave_in':
            assert entering[1] > steady[1] + 5
        else:
            assert entering[1] < steady[1] - 5
        assert np.linalg.norm(leaving - steady) > 5


@pytest.mark.parametrize('kind', ['stretch', 'glow'])
def test_bitmap_transition_halo_uses_visible_image_alpha(binary, project, tmp_path, kind):
    from test_subtitle_skia_character_transform import transform_source, white_coverage
    from test_subtitle_skia_outline_ruby import render_skia

    track, style = transform_source(project, kind + '_in', kind + '_out')
    picture = QImage(40, 80, QImage.Format.Format_ARGB32)
    picture.fill(QColor('transparent'))
    for y in range(30, 50):
        for x in range(10, 30):
            picture.setPixelColor(x, y, QColor('red'))
    path = tmp_path / 'cutout.png'
    assert picture.save(str(path))
    guide = GuideSymbol(kind='bitmap', bitmap_fix_size=True, bitmap_before_path=str(path))
    line, = track.lines
    track = replace(track, lines=[replace(line, chars=line.chars[:1], inline_guide_symbols={0: guide})])
    ir = ir_for(binary, (track, style))
    for entering, steady, leaving in render_skia(binary, ir, (80, 900, 2520)):
        assert not white_coverage(steady).any()
        for frame in (entering, leaving):
            white = white_coverage(frame)
            assert white.max() > 20
            # A rectangular placeholder would light up the full 80-pixel box.
            assert np.ptp(np.where(white > 10)[0]) < 75


@pytest.mark.parametrize('placement,done', [('prefix', 600), ('replacement', 900), ('inline', 1400)])
def test_bitmap_guide_follows_utopia_exit_after_next_cell(binary, project, tmp_path, placement, done):
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_vector_guides import guide_source

    marker = image(tmp_path / 'marker.png', 48, 32, '#FF00FF')
    guide = GuideSymbol(kind='bitmap', duration_ms=200, bitmap_fix_size=True,
                        bitmap_no_decor=True, bitmap_before_path=marker)
    if placement == 'replacement':
        guide = replace(guide, bitmap_no_decor=False, bitmap_before_path=image(tmp_path / 'before.png'),
                        bitmap_after_path=marker)
    track, style = guide_source(project, placement, guide, effect='utopia' if placement == 'inline' else 'none')
    ir = ir_for(binary, (track, replace(style, exit_anim='utopia')))

    def marker_x(frame):
        r, g, b, a = np.moveaxis(frame, -1, 0)
        return np.where((r > 220) & (b > 220) & (g < 30) & (a > 20))[1]

    # The guide waits for the next visible cell, then spins and shrinks over 750 ms.
    for frames in render_skia(binary, ir, (done - 50, done, done + 200, done + 750)):
        waiting, start, moving, gone = map(marker_x, frames)
        assert start.size > 500 and np.array_equal(waiting, start)
        assert 0 < moving.size < start.size * .6
        assert moving.mean() < start.mean() - 10
        assert gone.size == 0


@pytest.mark.parametrize('entry', ['none', 'fade'])
def test_rtl_bitmap_guide_with_upper_reading_matches_gpu_raster(binary, project, tmp_path, entry):
    from krok_helper.subtitle_render.domain.timing import RubyAnnotation
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = rtl_bitmap_guide(project, tmp_path)
    line = replace(track.lines[0], inline_guide_symbols={})
    times, dpr = (250, 450, 750, 1100, 1550, 1950), 3
    if entry == 'fade':
        line = replace(line, chars=[replace(char, start_ms=char.start_ms + 600) for char in line.chars],
                       end_ms=line.end_ms + 600, display_start_override_ms=0,
                       guide_symbol=replace(line.guide_symbol, duration_ms=300),
                       animation_override=LineAnimationOverride(entry_anim=entry, entry_duration_ms=450))
        times = (120, 300, 650, 1050, 1500, 2100)
    reading = RubyAnnotation(line.chars[1].text, '字', target_line_index=0,
                             target_char_start=1, target_char_end=2,
                             pos_start_ms=line.chars[1].start_ms, pos_end_ms=line.chars[2].start_ms)
    track = replace(track, lines=[line], rubies=[reading])
    style = replace(style, ruby_font_family=style.font_family, ruby_font_size_px=24, ruby_gap_px=8,
                    ruby_colors_follow_main=False, ruby_karaoke_colors=colors('#FF5544FF', '#FFFF8C21'))
    refs = []
    for source in (track, replace(track, rubies=[]), replace(track, lines=[replace(line, guide_symbol=None)])):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, style, times, force_warp=False, track=source,
                                       width=640, height=360, dpr=dpr, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360*dpr, 640*dpr, 4) for frame in raw])
    for control in refs[1:]:
        assert any(np.count_nonzero((a[..., 3] > 16) & (b[..., 3] == 0)) > 70
                   for a, b in zip(refs[0], control, strict=True))
    ir = ir_for(binary, (track, style), dpr=dpr)
    assert 'p08_rtl_bitmap_upper_ruby' in ir['required_features']
    if entry == 'fade':
        assert ir['track']['lines'][0]['entry_duration_ms'] == 450
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, refs[0], gpu, raster, 'rtl_bitmap_upper_ruby', check_p00_edges=True)


@pytest.mark.parametrize('rtl_reading', [False, True])
def test_vector_and_bitmap_guides_share_a_line_like_gpu_raster(binary, project, tmp_path, rtl_reading):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity
    from test_subtitle_skia_vector_guides import SQUARE

    bitmaps, style = rtl_bitmap_guide(project, tmp_path)
    line = replace(bitmaps.lines[0], guide_symbol=SQUARE)
    rubies = []
    if rtl_reading:
        rubies.append(RubyAnnotation(line.chars[1].text, '字', target_line_index=0,
                                     target_char_start=1, target_char_end=2,
                                     pos_start_ms=line.chars[1].start_ms, pos_end_ms=line.chars[2].start_ms))
    track = replace(bitmaps, lines=[line], rubies=rubies)
    style = replace(style, right_to_left=rtl_reading, ruby_font_family=style.font_family, ruby_font_size_px=24,
                    ruby_gap_px=8, ruby_colors_follow_main=False,
                    ruby_karaoke_colors=colors('#FF5544FF', '#FFFF8C21'))
    times, dpr = (250, 450, 750, 1100, 1550), 3
    refs = []
    for source in (track, replace(track, lines=[replace(line, guide_symbol=None)]),
                   replace(track, lines=[replace(line, inline_guide_symbols={})])):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, style, times, force_warp=False, track=source,
                                       width=640, height=360, dpr=dpr, realization_enabled=False)
        refs.append([np.frombuffer(p, np.uint8).reshape(360*dpr, 640*dpr, 4) for p in raw])
    for control in refs[1:]:
        assert any(np.count_nonzero(a != b) > 100 for a, b in zip(refs[0], control, strict=True))
    ir = ir_for(binary, (track, style), dpr=dpr)
    assert 'p08_mixed_guide_kinds' in ir['required_features']
    assert bool(ir['skia_layout']['lines'][0].get('ruby_groups')) == rtl_reading
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, refs[0], gpu, raster, 'mixed_guide_kinds', check_p00_edges=True)


def test_reverse_singing_keeps_bitmap_guides_unposed_like_gpu_raster(binary, project, tmp_path):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = rtl_bitmap_guide(project, tmp_path)
    track = replace(track, lines=[replace(track.lines[0], wipe_reverse=True)])
    style = replace(style, right_to_left=False, reverse_karaoke_anim='utopia')
    times, dpr = (250, 450, 650, 750, 1100, 1550), 3
    refs = []
    for look in (style, replace(style, reverse_karaoke_anim='none')):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, dpr=dpr, realization_enabled=False)
        refs.append([np.frombuffer(p, np.uint8).reshape(360*dpr, 640*dpr, 4) for p in raw])
    assert any(np.count_nonzero(a != b) > 100 for a, b in zip(*refs, strict=True))
    ir = ir_for(binary, (track, style), dpr=dpr)
    assert 'p08_reverse_bitmap_singing' in ir['required_features']
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, refs[0], gpu, raster, 'reverse_singing_bitmap_guides', check_p00_edges=True)


@pytest.mark.parametrize('glow', [False, True], ids=['outline', 'outline_and_glow'])
def test_reverse_singing_bitmap_guides_keep_outlines_like_gpu_raster(binary, application, tmp_path, glow):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    case, track = p00_guide(tmp_path, bitmap_no_decor=not glow)
    track = replace(track, lines=[replace(line, wipe_reverse=True) for line in track.lines])
    style = replace(case.style, reverse_karaoke_anim='utopia')
    if not glow:
        style = replace(style, decoration_kind='none', decoration_kind_before='none')
    times, dpr = (600, 1320, 1750, 2850, 3800, 4520, 4980), 3
    refs = []
    for source, look in (
        (track, style),
        (replace(track, rubies=[]), style),
        (track, replace(style, reverse_karaoke_anim='none')),
    ):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=source,
                                       width=640, height=360, dpr=dpr, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360*dpr, 640*dpr, 4) for frame in raw])
    assert np.array_equal(refs[0], refs[1])
    assert any(np.count_nonzero(a != b) > 100 for a, b in zip(refs[0], refs[2], strict=True))
    if glow:
        line, = track.lines
        plain = replace(track, lines=[replace(line, guide_symbol=replace(line.guide_symbol, bitmap_no_decor=True))])
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, style, times, force_warp=False, track=plain,
                                       width=640, height=360, dpr=dpr, realization_enabled=False)
        assert any(np.count_nonzero(a != np.frombuffer(b, np.uint8).reshape(a.shape)) > 100
                   for a, b in zip(refs[0], raw, strict=True))
    ir = ir_for(binary, (track, style), dpr=dpr)
    assert 'p08_reverse_bitmap_singing_outline' in ir['required_features']
    assert ('p08_reverse_bitmap_singing_glow' in ir['required_features']) == glow
    assert not ir['skia_layout']['lines'][0]['ruby_groups']
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, refs[0], gpu, raster, 'reverse_bitmap_singing_outline', check_p00_edges=True)


def test_rtl_singing_bitmap_guide_with_glow_and_ruby_matches_gpu_raster(binary, application, tmp_path):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    case, track = p00_guide(tmp_path, bitmap_no_decor=False)
    style = replace(case.style, right_to_left=True)
    line, = track.lines
    undecorated = replace(line, guide_symbol=replace(line.guide_symbol, bitmap_no_decor=True))
    times, dpr = (600, 1320, 1750, 2850, 3800, 4520, 4980), 3
    refs = []
    for source, look in (
        (track, style),
        (replace(track, lines=[undecorated]), style),
        (replace(track, rubies=[]), style),
        (track, replace(style, karaoke_anim='none')),
    ):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=source,
                                       width=640, height=360, dpr=dpr, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360*dpr, 640*dpr, 4) for frame in raw])
    for name, control in zip(('bitmap glow', 'upper ruby', 'utopia'), refs[1:], strict=True):
        assert any(np.count_nonzero(a != b) > 100 for a, b in zip(refs[0], control, strict=True)), name
    ir = ir_for(binary, (track, style), dpr=dpr)
    assert 'p08_rtl_bitmap_singing' in ir['required_features']
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, refs[0], gpu, raster, 'rtl_singing_bitmap_guide', check_p00_edges=True)


def shadowed_bitmap_guide(project, tmp_path, *, paint_mode='solid'):
    track, style = rtl_bitmap_guide(project, tmp_path)
    line, = track.lines
    track = replace(track, lines=[replace(line, guide_symbol=replace(line.guide_symbol, bitmap_no_decor=False),
                                          inline_guide_symbols={})])
    palette = colors('#FFB2FF', '#90CAFB')
    before = PaintFill(color='#DDF72839')
    after = PaintFill(color='#DDBF28F7')
    if paint_mode == 'gradient':
        before = PaintFill(mode='gradient_vertical', gradient_stops=[(0, '#DDF72839'), (100, '#DDFF7D28')])
        after = PaintFill(mode='gradient_horizontal', gradient_stops=[(0, '#DDBF28F7'), (100, '#DD2741F0')])
    elif paint_mode == 'image':
        from test_subtitle_skia_image_fills import image_paint, pattern, write_png

        tile = write_png(tmp_path / 'bitmap-shadow.png', pattern('transparent'))
        before, after = image_paint(tile, 137), image_paint(tile, 103)
    palette = replace(palette, before=replace(palette.before, shadow=before), after=replace(palette.after, shadow=after))
    return track, replace(style, right_to_left=False, decoration_before_sync=True, decoration_kind='shadow',
                          karaoke_colors=palette, shadow_offset_x=9, shadow_offset_y=14)


@pytest.mark.parametrize('paint_mode', ['solid', 'gradient', 'image'])
def test_bitmap_guide_shadow_preserves_scene_without_capability(binary, project, tmp_path, paint_mode):
    ir = ir_for(binary, shadowed_bitmap_guide(project, tmp_path, paint_mode=paint_mode))
    feature = 'p08_bitmap_guide_shadow' if paint_mode == 'solid' else f'p08_bitmap_guide_{paint_mode}_shadow'
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        output, _ = collect(process, [450, 900])
        replay, _ = collect(process, [900, 450], generation=2)
    assert np.array_equal(output, replay[::-1])


@pytest.mark.parametrize('rtl', [False, True])
def test_bitmap_guide_image_glow_matches_gpu_raster(binary, project, tmp_path, rtl):
    """The GPU tints a guide's glow with the image paint's colour; the text glow uses the image brush."""
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = shadowed_bitmap_guide(project, tmp_path, paint_mode='image')
    style = replace(style, right_to_left=rtl, decoration_kind='glow', glow_before_radius_px=5,
                    glow_after_radius_px=6)
    times, dpr = (250, 450, 750, 1100, 1550, 1950), 2
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, dpr=dpr, realization_enabled=False)
    refs = [np.frombuffer(frame, np.uint8).reshape(360*dpr, 640*dpr, 4) for frame in raw]
    gpu, raster = render_skia(binary, ir_for(binary, (track, style), dpr=dpr), times)
    assert_glow_parity(times, refs, gpu, raster, ('bitmap_guide_image_glow', rtl), check_p00_edges=True)


@pytest.mark.parametrize('decoration', ['shadow', 'glow'])
def test_rtl_bitmap_guide_decoration_matches_gpu_raster(binary, project, tmp_path, decoration):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = shadowed_bitmap_guide(project, tmp_path)
    style = replace(style, right_to_left=True, decoration_kind=decoration, glow_before_radius_px=5,
                    glow_after_radius_px=6)
    line, = track.lines
    plain = replace(track, lines=[replace(line, guide_symbol=replace(line.guide_symbol, bitmap_no_decor=True))])
    times, dpr = (250, 450, 750, 1100, 1550, 1950), 3
    refs = []
    for source in (track, plain):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, style, times, force_warp=False, track=source,
                                       width=640, height=360, dpr=dpr, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360*dpr, 640*dpr, 4) for frame in raw])
    assert any(np.count_nonzero((a[..., 3] > 16) & (b[..., 3] == 0)) > 40 for a, b in zip(*refs, strict=True))
    ir = ir_for(binary, (track, style), dpr=dpr)
    assert 'p08_rtl_bitmap_guide_decoration' in ir['required_features']
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, refs[0], gpu, raster, ('rtl_bitmap_guide', decoration), check_p00_edges=True)
    gpu, raster = render_skia(binary, ir_for(binary, (plain, style), dpr=dpr), times)
    assert_glow_parity(times, refs[1], gpu, raster, ('rtl_bitmap_guide_no_decor', decoration), check_p00_edges=True)


@pytest.mark.parametrize('decorated_reading_row', [False, True])
def test_rtl_bitmap_decoration_and_reading_use_their_own_layers(binary, project, tmp_path, decorated_reading_row):
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = shadowed_bitmap_guide(project, tmp_path)
    first, = track.lines
    first = replace(first, track_line_index=0)
    shift = 3000
    second = replace(first, track_line_index=1, display_start_override_ms=shift,
                     display_end_override_ms=shift + 2200, end_ms=first.end_ms + shift,
                     chars=[replace(char, start_ms=char.start_ms + shift) for char in first.chars],
                     guide_symbol=replace(first.guide_symbol, bitmap_no_decor=not decorated_reading_row))
    reading = RubyAnnotation(second.chars[1].text, '字', target_line_index=1,
                             target_char_start=1, target_char_end=2,
                             pos_start_ms=second.chars[1].start_ms, pos_end_ms=second.chars[2].start_ms)
    track = replace(track, lines=[first, second], rubies=[reading])
    style = replace(style, right_to_left=True, ruby_font_family=style.font_family, ruby_font_size_px=24,
                    ruby_gap_px=8, ruby_colors_follow_main=False,
                    ruby_karaoke_colors=colors('#FF5544FF', '#FFFF8C21'))
    times, dpr = (450, 1100, 3450, 4100), 3
    ir = ir_for(binary, (track, style), dpr=dpr)
    assert {'p08_rtl_bitmap_upper_ruby', 'p08_rtl_bitmap_guide_decoration'} <= set(ir['required_features'])
    assert [bool(row['ruby_groups']) for row in ir['skia_layout']['lines']] == [False, True]
    reference = None
    from skia_reference import render_raster_reference

    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, dpr=dpr, realization_enabled=False)
    reference = [np.frombuffer(frame, np.uint8).reshape(360*dpr, 640*dpr, 4) for frame in raw]
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, reference, gpu, raster, ('rtl_bitmap_decoration_local', decorated_reading_row),
                       check_p00_edges=True)


def test_inline_guide_transform_coexists_with_a_separate_reading(binary, lower_source):
    from test_subtitle_skia_lower_product import ir_for as lower_ir
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity
    from test_subtitle_skia_vector_guides import SQUARE

    track, style, resolve = lower_source
    first, = track.lines
    shift = 4000
    guide = replace(first, track_line_index=1, break_before='page', display_start_override_ms=shift - 600,
                    display_end_override_ms=first.end_ms + shift + 600, end_ms=first.end_ms + shift,
                    chars=[replace(char, text=text, start_ms=char.start_ms + shift)
                           for char, text in zip(first.chars, '字A字', strict=True)],
                    inline_guide_symbols={1: SQUARE},
                    animation_override=LineAnimationOverride(entry_anim='spin_flip', entry_duration_ms=600))
    track = replace(track, lines=[first, guide])
    style = replace(style, entry_anim='none', exit_anim='none', stroke_width_px=3)
    ir = lower_ir(binary, (track, style, resolve))
    assert {'p07_character_transform_cells', 'p06_inline_vector_guide_outline'} <= set(ir['required_features'])
    assert any(group.get('lower') for group in ir['skia_layout']['lines'][0]['ruby_groups'])
    assert not ir['skia_layout']['lines'][1]['ruby_groups']
    times = (500, 1000, 3660, 3850, 4400)
    reference = None
    from skia_reference import render_raster_reference

    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=900, height=600, realization_enabled=False)
    reference = [np.frombuffer(frame, np.uint8).reshape(600, 900, 4) for frame in raw]
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, reference, gpu, raster, 'separate_reading_and_guide_transform', check_p00_edges=True)


def gradient_glowing_bitmap_guide(project, tmp_path):
    track, style = shadowed_bitmap_guide(project, tmp_path, paint_mode='gradient')
    style = replace(style, decoration_kind='glow', glow_before_radius_px=6, glow_after_radius_px=7)
    line, = track.lines
    plain = replace(track, lines=[replace(line, guide_symbol=replace(line.guide_symbol, bitmap_no_decor=True))])
    return track, style, plain


def test_bitmap_guide_gradient_glow_requires_capability(binary, project, tmp_path):
    track, style, plain = gradient_glowing_bitmap_guide(project, tmp_path)
    times = [450, 900]
    ir = ir_for(binary, (track, style))
    with SkiaRendererProcess(binary, selection=selection('gpu')) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
        replay, _ = collect(process, times[::-1], generation=2)
        configure(process, ir_for(binary, (plain, style)))
        unadorned, _ = collect(process, times, generation=3)
    assert np.array_equal(frames, replay[::-1])
    assert any(np.count_nonzero((a[..., 3] > 16) & (b[..., 3] == 0)) > 10
               for a, b in zip(frames, unadorned, strict=True))


def test_bitmap_guide_gradient_glow_matches_gpu_raster(binary, project, tmp_path):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style, plain = gradient_glowing_bitmap_guide(project, tmp_path)
    times, dpr = (250, 450, 750, 1100, 1550, 1950), 3
    refs = []
    for source in (track, plain):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, style, times, force_warp=False, track=source,
                                       width=640, height=360, dpr=dpr, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360*dpr, 640*dpr, 4) for frame in raw])
    assert any(np.count_nonzero((a[..., 3] > 16) & (b[..., 3] == 0)) > 40 for a, b in zip(*refs, strict=True))
    ir = ir_for(binary, (track, style), dpr=dpr)
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, refs[0], gpu, raster, 'bitmap_guide_gradient_glow', check_p00_edges=True)


def test_bitmap_guide_gradient_glow_fades_with_the_image_like_gpu_raster(binary, project, tmp_path):
    """The D2D gradient halo once ignored the guide's fade opacity and stayed opaque under exits."""
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style, _ = gradient_glowing_bitmap_guide(project, tmp_path)
    style = replace(style, exit_anim='fade', exit_fade_ms=600)
    line, = track.lines
    times = tuple(line.end_ms + offset for offset in (-100, 500, 650, 850))
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, realization_enabled=False)
    reference = [np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw]
    box = reference[0][..., 3] > 0
    # The halo must fade, not stay at the opacity it had before the exit.
    assert reference[-1][..., 3][box].sum() < .6 * reference[0][..., 3][box].sum()
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    assert_glow_parity(times, reference, gpu, raster, 'bitmap_guide_gradient_glow_fade', check_p00_edges=True)


@pytest.mark.parametrize('paint_mode', ['solid', 'gradient', 'image'])
def test_bitmap_guide_shadow_matches_gpu_raster(binary, project, tmp_path, paint_mode):
    from scripts.subtitle_gpu_baseline.policy import COMPARISON_BUDGETS
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity
    from test_subtitle_skia_static_shadow import premultiplied

    track, style = shadowed_bitmap_guide(project, tmp_path, paint_mode=paint_mode)
    if paint_mode == 'solid':
        fill = PaintFill(mode='gradient_horizontal', start_color='#17CE77', end_color='#FFAA32')
        palette = style.karaoke_colors
        style = replace(style, karaoke_colors=replace(palette, before=replace(palette.before, text=fill)))
    line, = track.lines
    plain = replace(track, lines=[replace(line, guide_symbol=replace(line.guide_symbol, bitmap_no_decor=True))])
    times = (250, 450, 750, 1100, 1550)
    refs = []
    for source in (track, plain):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, style, times, force_warp=False, track=source,
                                       width=640, height=360, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    reference, no_guide_shadow = refs
    assert any(np.count_nonzero((a[..., 3] > 16) & (b[..., 3] == 0)) > 40
               for a, b in zip(reference, no_guide_shadow, strict=True))
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    assert_glow_parity(times, reference, gpu, raster, 'bitmap_guide_shadow', check_p00_edges=True)
    if paint_mode != 'solid':
        budget = COMPARISON_BUDGETS['image_categories']['decorated_text']
        sampled = 0
        for reference_frame, bare, gpu_frame, raster_frame in zip(reference, no_guide_shadow, gpu, raster, strict=True):
            shadow_only = (reference_frame[..., 3] > 160) & (bare[..., 3] == 0)
            if np.count_nonzero(shadow_only) < 40:
                continue
            expected = premultiplied(reference_frame[shadow_only])
            for rendered in (gpu_frame, raster_frame):
                assert abs(expected - premultiplied(rendered[shadow_only])).mean() <= budget['max_union_channel_mae']
            sampled += 1
        assert sampled >= 2


def test_lyric_bitmap_guide_uses_its_own_role_shadow(binary, project, tmp_path):
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = shadowed_bitmap_guide(project, tmp_path)
    line, = track.lines
    colors = style.karaoke_colors
    palette = replace(colors, before=replace(colors.before, shadow=PaintFill(color='#ED2342')),
                      after=replace(colors.after, shadow=PaintFill(color='#592AF7')))
    role = SubtitleStyleScheme(decoration_kind='shadow', decoration_before_sync=True,
                               shadow_offset_x=-10, shadow_offset_y=9, karaoke_colors=palette)
    prefix = replace(line.guide_symbol, role_labels=('accent',))
    line = replace(line, guide_symbol=prefix,
                   chars=[replace(line.chars[0], role_label='accent'), *line.chars[1:]])
    track = replace(track, lines=[line])
    style = replace(style, custom_style_schemes={'accent': role})
    times = (250, 450, 750, 1100, 1550)
    ir = ir_for(binary, (track, style))
    assert {'p06_role_static_shadow', 'p08_bitmap_guide_shadow'} <= set(ir['required_features'])
    gpu, raster = render_skia(binary, ir, times)
    reference = None
    from skia_reference import render_raster_reference

    control = replace(track, lines=[replace(line, guide_symbol=replace(prefix, bitmap_no_decor=True))])
    refs = []
    for source in (track, control):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, style, times, force_warp=False, track=source,
                                       width=640, height=360, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    reference, bare = refs
    assert any(np.count_nonzero((a[..., 3] > 16) & (b[..., 3] == 0)) > 40
               for a, b in zip(reference, bare, strict=True))
    assert_glow_parity(times, reference, gpu, raster, 'lyric_bitmap_role_shadow', check_p00_edges=True)


def mixed_reverse_bitmap_guide(project, tmp_path):
    track, style = shadowed_bitmap_guide(project, tmp_path)
    line, = track.lines
    style = replace(style, decoration_kind='glow', glow_before_radius_px=5, glow_after_radius_px=5,
                    stroke_width_px=3, reverse_karaoke_anim='none')
    ruby = RubyAnnotation(line.chars[-1].text, 'A', target_line_index=0,
                          target_char_start=len(line.chars) - 1, target_char_end=len(line.chars),
                          pos_start_ms=line.chars[-1].start_ms, pos_end_ms=line.end_ms)
    return replace(track, lines=[replace(line, wipe_reverse=True)], rubies=[ruby]), style


def bitmap_lower_reading(track, style, path):
    from krok_helper.subtitle_render.domain.timing import GuideSymbol

    line, = track.lines
    picture = GuideSymbol(kind='bitmap', bitmap_after_path=path, bitmap_before_path=path,
                          bitmap_no_decor=True, duration_ms=300, bitmap_margin_right_px=9)
    return (replace(track, lines=[replace(line, guide_symbol=picture)]),
            replace(style, right_to_left=False, lower_ruby_enabled=True, entry_anim='none',
                    exit_anim='none', karaoke_anim='none'))


def vertical_bitmap_guide(project, tmp_path, reverse=False):
    from krok_helper.subtitle_render.domain.timing import GuideSymbol
    from test_subtitle_skia_vertical import vertical_source

    track, style = vertical_source(project, position='center', reverse=reverse, texts=['字', '한', '字', '한'])
    line, = track.lines
    pictures = GuideSymbol(kind='bitmap', bitmap_before_path=image(tmp_path / 'before.png', 15, 12, '#3870FF'),
                           bitmap_after_path=image(tmp_path / 'after.png', 15, 12, '#30FF80'),
                           bitmap_no_decor=True, bitmap_zoom_percent=80, replacement_prefix=('字',))
    return replace(track, lines=[replace(line, guide_symbol=pictures)]), style


def test_vertical_bitmap_guide_keeps_scene_after_invalid_wipe_box(binary, project, tmp_path):
    ir = ir_for(binary, vertical_bitmap_guide(project, tmp_path))
    bad = copy.deepcopy(ir)
    bad['skia_layout']['lines'][0]['cells'][0]['wipe_bottom'] += 1
    times = [250, 450, 750]
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
        with pytest.raises(NativeRendererError, match='走字范围'):
            configure(process, bad)
        replay, _ = collect(process, times[::-1], generation=2)
    assert all(frame.any() for frame in frames) and np.array_equal(frames, replay[::-1])


@pytest.mark.parametrize('reverse', [False, True], ids=['top_to_bottom', 'bottom_to_top'])
def test_vertical_bitmap_guide_matches_gpu_raster(binary, project, tmp_path, reverse):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = vertical_bitmap_guide(project, tmp_path, reverse)
    times = (250, 450, 750, 1100, 1550, 1750)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, realization_enabled=False)
    reference = [np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw]
    # Each source has a constant distinct color over most of the image.
    assert any(np.count_nonzero(frame[..., 2] > 240) > 100 for frame in reference)
    assert any(np.count_nonzero(frame[..., 1] > 240) > 100 for frame in reference)
    gpu, raster = render_skia(binary, ir_for(binary, (track, style)), times)
    assert_glow_parity(times, reference, gpu, raster, 'vertical_bitmap_guide', check_p00_edges=True)


@pytest.mark.parametrize('kind,entry,exit_', [('bitmap', 'fade', 'fade'), ('vector', 'slide_in', 'rise')])
def test_vertical_guide_reuses_whole_line_animation(binary, project, tmp_path, kind, entry, exit_):
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity
    from test_subtitle_skia_vector_guides import vertical_vector_guide

    track, style = (vertical_bitmap_guide(project, tmp_path) if kind == 'bitmap' else vertical_vector_guide(project))
    line, = track.lines
    line = replace(line, chars=[replace(char, start_ms=char.start_ms + 600) for char in line.chars],
                   end_ms=line.end_ms + 600, display_start_override_ms=0, display_end_override_ms=3000,
                   animation_override=LineAnimationOverride(entry_anim=entry, entry_duration_ms=450,
                                                            exit_anim=exit_, exit_duration_ms=600))
    track = replace(track, lines=[line])
    ir = ir_for(binary, (track, style))
    assert ('p07_line_fade' if kind == 'bitmap' else 'p07_line_motion') in ir['required_features']
    assert ir['track']['lines'][0]['entry_duration_ms'] == 450
    times = (150, 300, 500, 780, 1150, 2650, 2850)
    reference = None
    from skia_reference import render_raster_reference

    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, realization_enabled=False)
    reference = [np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw]
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, reference, gpu, raster, ('vertical_guide_line_animation', kind), check_p00_edges=True)


def vertical_guide_with_inactive_singing_effects(project, tmp_path):
    track, style = vertical_bitmap_guide(project, tmp_path)
    effects = replace(style, karaoke_anim='zoom_pulse_scanline', scanline_shape='flame', scanline_enabled=True,
                      scanline_effect='star', sing_fx='note')
    return track, style, effects


def test_vertical_guide_keeps_its_clock_with_inactive_singing_effects(binary, project, tmp_path):
    track, style, effects = vertical_guide_with_inactive_singing_effects(project, tmp_path)
    base = ir_for(binary, (track, style))
    ir = ir_for(binary, (track, effects))
    line = ir['track']['lines'][0]
    assert line['karaoke_anim'] == 'none' and not line['scanline'] and not line['zoom_pulse'] and not line['fx_bursts']
    assert line['resolved_intervals'] == base['track']['lines'][0]['resolved_intervals']
    assert ir['skia_layout']['lines'] == base['skia_layout']['lines']
    assert effects.karaoke_anim == 'zoom_pulse_scanline' and effects.sing_fx == 'note'


def test_vertical_guide_ignores_singing_effects_like_gpu_raster(binary, project, tmp_path):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, base, effects = vertical_guide_with_inactive_singing_effects(project, tmp_path)
    times = (250, 450, 750, 1100, 1550, 1750)
    refs = []
    for look in (base, effects):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track,
                                       width=640, height=360, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    assert np.array_equal(*refs)
    gpu, raster = render_skia(binary, ir_for(binary, (track, effects)), times)
    assert_glow_parity(times, refs[0], gpu, raster, 'vertical_guide_inactive_singing', check_p00_edges=True)


@pytest.mark.parametrize('decoration,reverse', [('glow', False), ('shadow', True)])
def test_vertical_guide_decoration_matches_gpu_raster(binary, project, tmp_path, decoration, reverse):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    bare, style = vertical_bitmap_guide(project, tmp_path, reverse=reverse)
    line, = bare.lines
    track = replace(bare, lines=[replace(line, guide_symbol=replace(line.guide_symbol, bitmap_no_decor=False))])
    palette = style.karaoke_colors
    palette = replace(palette, before=replace(palette.before, shadow=PaintFill(color='#D0FC4022')),
                      after=replace(palette.after, shadow=PaintFill(color='#D0E030FF')))
    style = replace(style, decoration_before_sync=True, decoration_kind=decoration, line_y_margin_px=60,
                    glow_before_radius_px=5, glow_after_radius_px=5, shadow_offset_x=9, shadow_offset_y=8,
                    karaoke_colors=palette)
    times, dpr = (250, 450, 750, 1100, 1550, 1750), 3
    refs = []
    for source in (track, bare):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, style, times, force_warp=False, track=source,
                                       width=640, height=360, dpr=dpr, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360*dpr, 640*dpr, 4) for frame in raw])
    assert any(np.count_nonzero((a[..., 3] > 16) & (b[..., 3] == 0)) > 30 for a, b in zip(*refs, strict=True))
    ir = ir_for(binary, (track, style), dpr=dpr)
    assert 'p08_vertical_bitmap_decoration' in ir['required_features']
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, refs[0], gpu, raster, ('vertical_guide', decoration), check_p00_edges=True)


@pytest.mark.parametrize('entry,rtl', [('none', False), ('fade', False), ('none', True)])
def test_bitmap_lower_reading_requires_its_capability(binary, lower_source, tmp_path, entry, rtl):
    from test_subtitle_skia_lower_product import ir_for as lower_ir
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style, resolve = lower_source
    track, style = bitmap_lower_reading(track, style, image(tmp_path / 'guide.png'))
    if rtl:
        style = replace(style, right_to_left=True)
    if entry == 'fade':
        line, = track.lines
        chars = [replace(char, start_ms=char.start_ms + 1000) for char in line.chars]
        track = replace(track, lines=[replace(line, chars=chars, end_ms=line.end_ms + 1000,
            display_start_override_ms=0, display_end_override_ms=3500)],
            rubies=[replace(ruby, pos_start_ms=ruby.pos_start_ms + 1000, pos_end_ms=ruby.pos_end_ms + 1000)
                    for ruby in track.rubies])
        style = replace(style, entry_anim='fade', entry_lead_ms=600)
    ir = lower_ir(binary, (track, style, resolve))
    final, = ir['skia_layout']['lines']
    assert final['cells'][0]['metrics']['bitmap_guide']
    assert any(group.get('lower') and group['style_cell'] > 0 for group in final['ruby_groups'])
    times = [250, 650] if entry == 'fade' else [400, 950]
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, times)
        replay, _ = collect(process, times[::-1], generation=2)
    assert all(frame.any() for frame in frames) and np.array_equal(frames, replay[::-1])
    if entry == 'fade':
        assert ir['track']['lines'][0]['entry_duration_ms'] == 600
        gpu, raster = render_skia(binary, ir, times)
        assert 0 < gpu[0][..., 3].max() < gpu[1][..., 3].max()
        assert_glow_parity(times, None, gpu, raster, 'bitmap_lower_reading_fade', check_p00_edges=True)


@pytest.mark.parametrize('entry,rtl,karaoke', [
    ('none', False, 'none'), ('fade', False, 'none'), ('none', True, 'none'), ('none', False, 'no_wipe'),
])
def test_bitmap_lower_reading_matches_gpu_raster(binary, application, tmp_path, entry, rtl, karaoke):
    from scripts.subtitle_gpu_baseline.cases import build_cases
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity
    from skia_reference import render_raster_reference

    base = next(c for c in build_cases(tmp_path / 'assets') if c.case_id == 'lower_ruby')
    track, style = bitmap_lower_reading(base.track, base.style, image(tmp_path / 'guide.png'))
    style = replace(style, karaoke_anim=karaoke)
    if rtl:
        style = replace(style, right_to_left=True, decoration_kind='none', decoration_kind_before='none',
                        ruby_decoration_kind='none', ruby_decoration_kind_before='none')
    times = (1000, 1550, 2600, 4110, 4280)
    if entry == 'fade':
        style = replace(style, entry_anim='fade', decoration_kind='none', ruby_decoration_kind='none')
        times = (450, 600, 850, 1000, 1550)
    if karaoke == 'no_wipe':
        line, = track.lines
        guide = replace(line.guide_symbol, bitmap_after_path=image(tmp_path / 'sung.png', color='#3048FF'))
        track = replace(track, lines=[replace(line, guide_symbol=guide)])
        start = line.chars[0].start_ms
        times = (start - guide.duration_ms // 2, start - 1, start, start + 1, 1550, 2600)
    case = replace(base, track=track, style=style)
    references = []
    for look in (case.style, replace(case.style, lower_ruby_enabled=False)):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=case.track,
                                       realization_enabled=False)
        references.append(raw)
    assert any(a != b for a, b in zip(*references, strict=True))
    assert_ruby_transition_gpu_parity(binary, case, times)


def test_mixed_reverse_bitmap_guide_keeps_scene_after_missing_capability(binary, project, tmp_path):
    ir = ir_for(binary, mixed_reverse_bitmap_guide(project, tmp_path))
    assert ir['track']['rubies'] and ir['skia_layout']['lines'][0]['ruby_groups'] == []
    bad = copy.deepcopy(ir)
    bad['required_features'].remove('p08_mixed_reverse_bitmap_guides')
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [450, 900, 1500])
        configure(process, bad)  # The capability no longer gates this composition.
        replay, _ = collect(process, [1500, 900, 450], generation=2)
    assert np.array_equal(frames, replay[::-1]) and all(frame.any() for frame in frames)


@pytest.mark.parametrize('guide_kind', ['bitmap', 'vector'])
def test_reverse_guide_coexists_with_a_separate_lower_reading(binary, lower_source, tmp_path, guide_kind):
    from test_subtitle_skia_lower_product import ir_for as lower_ir
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity
    from test_subtitle_skia_vector_guides import SQUARE

    track, style, resolve = lower_source
    original, = track.lines
    guided, style = bitmap_lower_reading(track, style, image(tmp_path / 'guide.png', color='#30FF80'))
    avatar, = guided.lines
    if guide_kind == 'vector':
        avatar = replace(avatar, guide_symbol=SQUARE)
    shift = 4000
    avatar = replace(avatar, track_line_index=1, wipe_reverse=True,
                     chars=[replace(char, start_ms=char.start_ms + shift) for char in avatar.chars],
                     end_ms=avatar.end_ms + shift, display_start_override_ms=shift,
                     display_end_override_ms=avatar.end_ms + shift + 600)
    track = replace(track, lines=[original, avatar])
    times = (500, 950, 4500, 4980)
    ir = lower_ir(binary, (track, style, resolve))
    reading_row, avatar_row = ir['skia_layout']['lines']
    assert any(group.get('lower') for group in reading_row['ruby_groups'])
    assert avatar_row['ruby_groups'] == []
    key = 'bitmap_guide' if guide_kind == 'bitmap' else 'vector_glyph_id'
    assert avatar_row['cells'][0]['metrics'][key]
    reference = None
    from skia_reference import render_raster_reference

    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=900, height=600, realization_enabled=False)
    reference = [np.frombuffer(frame, np.uint8).reshape(600, 900, 4) for frame in raw]
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, reference, gpu, raster, ('separate_guide_and_lower_reading', guide_kind),
                       check_p00_edges=True)
    if guide_kind == 'vector':
        assert all(frame[..., 3].any() for frame in gpu[2:])
        return
    for frames in (gpu, raster):
        icon = [np.count_nonzero(np.all(frame[..., :3] == [48, 255, 128], axis=-1) & (frame[..., 3] > 240))
                for frame in frames]
        assert icon[:2] == [0, 0] and min(icon[2:]) > 100


@pytest.mark.parametrize('entry', ['none', 'fade'])
def test_mixed_reverse_bitmap_guide_matches_gpu_raster(binary, project, tmp_path, entry):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = mixed_reverse_bitmap_guide(project, tmp_path)
    times = (250, 450, 750, 1100, 1550)
    line, = track.lines
    if entry == 'fade':
        motion = LineAnimationOverride(entry_anim=entry, entry_duration_ms=450)
        line = replace(line, chars=[replace(char, start_ms=char.start_ms + 600) for char in line.chars],
                       end_ms=line.end_ms + 600, display_start_override_ms=0, animation_override=motion,
                       guide_symbol=replace(line.guide_symbol, duration_ms=300))
        track = replace(track, lines=[line])
        times = (120, 300, 600, 1050, 1500, 2100)
    forward = replace(track, lines=[replace(line, wipe_reverse=False)])
    refs = []
    for source in (track, replace(track, rubies=[]), forward):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, style, times, force_warp=False, track=source,
                                       width=640, height=360, realization_enabled=False)
        refs.append([np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw])
    reference, no_reading, forward_frames = refs
    assert np.array_equal(reference, no_reading)
    assert any(np.count_nonzero(a != b) > 100 for a, b in zip(reference, forward_frames, strict=True))
    ir = ir_for(binary, (track, style))
    if entry == 'fade':
        assert ir['track']['lines'][0]['entry_duration_ms'] == 450
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, reference, gpu, raster, ('mixed_reverse_bitmap_guide', entry), check_p00_edges=True)


def test_reverse_inline_bitmap_uses_its_role_size(binary, project, tmp_path):
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = rtl_bitmap_guide(project, tmp_path)
    line, = track.lines
    chars = [replace(char, role_label='avatar') if i == 2 else char for i, char in enumerate(line.chars)]
    icon = replace(line.inline_guide_symbols[2], bitmap_fix_size=False)
    track = replace(track, lines=[replace(line, chars=chars, guide_symbol=None,
                                         inline_guide_symbols={2: icon}, wipe_reverse=True)])
    style = replace(style, right_to_left=False, custom_style_schemes={
        'avatar': SubtitleStyleScheme(font_size_px=60)})
    times = (250, 450, 750, 1100, 1550)
    ir = ir_for(binary, (track, style))
    assert {'p08_inline_bitmap_guides', 'p08_mixed_reverse_bitmap_guides', 'p05_inline_roles'} <= set(
        ir['required_features'])
    cell = ir['skia_layout']['lines'][0]['cells'][2]
    left, top, right, bottom = cell['metrics']['ink']
    assert bottom - top == 60 and right - left == 80
    reference = None
    from skia_reference import render_raster_reference

    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=640, height=360, realization_enabled=False)
    reference = [np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw]
    gpu, raster = render_skia(binary, ir, times)
    assert_glow_parity(times, reference, gpu, raster, 'reverse_inline_bitmap_role_size', check_p00_edges=True)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_bitmap_guide_out_of_order_seek_is_deterministic(binary, project, tmp_path, target):
    case, track = p00_guide(tmp_path, family=project[1].font_family)
    ir = ir_for(binary, (track, case.style))
    order = [2600, 601, 199, 1250, 250, 1501, 900, 4200]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        ordered, _ = collect(process, sorted(order))
        shuffled, _ = collect(process, order, generation=2)
    by_time = dict(zip(sorted(order), ordered))
    assert all(np.array_equal(by_time[t], f) for t, f in zip(order, shuffled))
    assert not np.array_equal(by_time[250], by_time[2600])


def inline_avatar_case(tmp_path, *, family=None):
    case, track = p00_guide(tmp_path, family=family)
    first = replace(track.lines[0].guide_symbol, bitmap_no_decor=True,
                    bitmap_before_path=image(tmp_path / 'offset-avatar.png', 48, 32, '#41ECFD'),
                    bitmap_after_path=None, bitmap_zoom_percent=80,
                    bitmap_margin_right_px=-999, bitmap_margin_bottom_px=-80)
    second = replace(first, bitmap_margin_right_px=4, bitmap_margin_bottom_px=0,
                     bitmap_before_path=image(tmp_path / 'inline-avatar.png', 28, 42, '#22FA7B'),
                     bitmap_after_path=image(tmp_path / 'clear-avatar.png', 32, 30, '#006faa20'),
                     bitmap_zoom_percent=100)
    line = track.lines[0]
    chars = [replace(c, role_label='avatar') if i in {0, 2} else c for i, c in enumerate(line.chars)]
    track = replace(track, lines=[replace(line, chars=chars, guide_symbol=None, inline_guide_symbols={0: first, 2: second})])
    style = replace(case.style, custom_style_schemes={'avatar': SubtitleStyleScheme(font_size_px=64, stroke_width_px=4)})
    return track, style


def test_role_tagged_inline_avatars_preserve_cells_and_clocks(binary, project, tmp_path):
    track, style = inline_avatar_case(tmp_path, family=project[1].font_family)
    ir = ir_for(binary, (track, style))
    feature = 'p08_inline_bitmap_guides'
    assert feature in ir['required_features']
    source, = ir['track']['lines']
    final, = ir['skia_layout']['lines']
    assert [i for i, c in enumerate(source['chars']) if 'bitmap_guide' in c] == [0, 2]
    assert final['cells'][0]['metrics']['advance'] == 0
    assert final['cells'][2]['metrics']['ink'][3] - final['cells'][2]['metrics']['ink'][1] == 64
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [1250, 2600, 1250])
        replay, _ = collect(process, [2600], generation=2)
    assert frames[0][..., 3].any() and np.array_equal(frames[0], frames[-1])
    assert np.array_equal(frames[1], replay[0]) and not np.array_equal(frames[1], frames[0])


def test_reverse_inline_avatars_wipe_from_right_to_left(binary, project, tmp_path):
    track, style = inline_avatar_case(tmp_path, family=project[1].font_family)
    line = track.lines[0]
    before = image(tmp_path / 'visible.png', 32, 32, '#41ECFD')
    after = image(tmp_path / 'transparent.png', 32, 32, '#0041ECFD')
    # Use explicit flat images to make the alpha change and its direction observable.
    transparent = QImage(32, 32, QImage.Format.Format_ARGB32)
    transparent.fill(QColor('#0041ECFD'))
    assert transparent.save(after)
    symbol = replace(line.inline_guide_symbols[2], bitmap_before_path=before, bitmap_after_path=after)
    line = replace(line, chars=line.chars[:3], guide_symbol=None, wipe_reverse=True,
                   inline_guide_symbols={index: symbol for index in range(3)})
    track = replace(track, lines=[line], rubies=[])
    ir = ir_for(binary, (track, style))
    feature = 'p08_reverse_bitmap_guides'
    assert feature in ir['required_features']
    source, = ir['track']['lines']
    final, = ir['skia_layout']['lines']
    assert [c['clock_index'] for c in final['cells']] == [2, 1, 0]
    start, end = source['resolved_intervals'][0]
    invalid = copy.deepcopy(ir)
    invalid['required_features'].remove(feature)
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, ir)
        frames, _ = collect(process, [start, (start + end) // 2, start])
        configure(process, invalid)  # The capability no longer gates this composition.
    assert np.array_equal(frames[0], frames[2])
    removed = np.where((frames[0][..., 3] > 200) & (frames[1][..., 3] < 10))[1]
    remaining = np.where(frames[1][..., 3] > 200)[1]
    assert removed.size > 100 and remaining.size > 100
    assert removed.min() >= remaining.max()


@pytest.mark.parametrize('painted', [False, True], ids=['solid', 'gradient'])
def test_role_tagged_inline_avatars_match_gpu_raster(binary, application, tmp_path, painted):
    from skia_reference import render_raster_reference
    from test_subtitle_skia_static_glow import assert_glow_parity

    track, style = inline_avatar_case(tmp_path)
    if painted:
        from test_subtitle_skia_roles import role_outline_palette

        palette = role_outline_palette()
        gradient = PaintFill(mode='gradient_vertical', start_color='#FF6010', end_color='#30CFD0')
        split = PaintFill(mode='split_vertical', split_top_color='#3070A0', split_bottom_color='#AB1080')
        colors = replace(palette, after=replace(palette.after, text=gradient, stroke=gradient, stroke2=split))
        style = replace(style, custom_style_schemes={'avatar': replace(style.custom_style_schemes['avatar'],
                        karaoke_colors=colors, ruby_karaoke_colors=colors, ruby_colors_follow_main=False,
                        stroke2_enabled=True, stroke2_width_px=4, ruby_stroke_width_px=4,
                        ruby_stroke2_enabled=True, ruby_stroke2_width_px=3)},
                        entry_anim='fade', entry_lead_ms=500)
        line = track.lines[0]
        chars = [replace(c, role_label='avatar') if index >= 3 else c for index, c in enumerate(line.chars)]
        track = replace(track, lines=[replace(line, chars=chars)])
        ir = ir_for(binary, (track, style))
        assert {'p06_role_outline_gradient', 'p06_ruby_outline_gradient'} <= set(ir['required_features'])
    times = (1201, 1500, 1900, 2150, 2400, 2750, 3400, 4050)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, style, times, force_warp=False, track=track,
                                   width=1920, height=1080, dpr=1, realization_enabled=False)
    refs = [np.frombuffer(p, np.uint8).reshape(1080, 1920, 4) for p in raw]
    rendered = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            process.configure(track, style, width=1920, height=1080, fps=60)
            frames, _ = collect(process, times)
            rendered.append(frames)
    assert_glow_parity(times, refs, *rendered, 'inline-avatar', check_p00_edges=True)
    for color in ((65, 236, 253), (34, 250, 123)):
        def avatar(frame):
            return (frame[..., 3] > 230) & (np.abs(frame[..., :3].astype(np.int16) - color).max(axis=-1) < 8)

        seen = False
        for time_ms, ref, gpu in zip(times, refs, rendered[0], strict=True):
            expected = avatar(ref)
            if expected.sum() > 100:
                seen = True
                actual = avatar(gpu)
                assert (expected & actual).sum() / (expected | actual).sum() >= .95, (time_ms, color)
        assert seen, color


def test_bitmap_guide_large_native_halo_keeps_previous_scene(binary, project, tmp_path):
    case, track = p00_guide(tmp_path, family=project[1].font_family)
    valid = ir_for(binary, (track, case.style))
    line = track.lines[0]
    # A guide whose working-resolution halo genuinely exceeds the 8192px cap
    # must fail configure cleanly without corrupting the active scene.
    guide = replace(line.guide_symbol, bitmap_fix_size=True, bitmap_after_path=None,
                    bitmap_before_path=image(tmp_path / 'oversized-halo.png', 8180, 16))
    oversized = ir_for(binary, (replace(track, lines=[replace(line, guide_symbol=guide)]), case.style))
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        configure(process, valid)
        before, _ = collect(process, [600])
        with pytest.raises(NativeRendererError, match='光晕尺寸超限'):
            configure(process, oversized)
        after, _ = collect(process, [600], generation=2)
    assert before[0].any() and np.array_equal(before[0], after[0])


VARIANTS = {
    'original': {},
    'before_only': {'after_path': None},
    'no_decor': {'bitmap_no_decor': True},
    'fixed_margins': {'bitmap_fix_size': True, 'bitmap_margin_left_px': 7, 'bitmap_margin_right_px': -3,
                      'bitmap_margin_bottom_px': 6},
    'zoom_two_images': {'bitmap_zoom_percent': 130, 'after_path': 'after'},
    'anchored': {'prefix_timing': 'anchored'},
    'displaced': {'bitmap_margin_bottom_px': -115, 'bitmap_margin_right_px': -999},
}


@pytest.mark.parametrize('variant', list(VARIANTS))
def test_p00_bitmap_guide_matches_actual_gpu(binary, application, tmp_path, variant):
    """Original decorated-text budgets, Skia Vulkan vs Raster."""
    from skia_reference import render_raster_reference
    from test_subtitle_skia_protocol import collect as collect_frames
    from test_subtitle_skia_static_glow import assert_glow_parity
    changes = dict(VARIANTS[variant])
    after = changes.pop('after_path', ...)
    if after is None:
        changes['bitmap_after_path'] = None
    elif after == 'after':
        changes['bitmap_after_path'] = image(tmp_path / 'after.png', 18, 12, '#3070FF')
    case, track = p00_guide(tmp_path, **changes)
    with SkiaRasterReference() as process:
        _, raw = render_raster_reference(process, case.style, TIMES, force_warp=False, track=track,
                                   width=1920, height=1080, dpr=1, realization_enabled=False)
    reference = [np.frombuffer(p, np.uint8).reshape(1080, 1920, 4) for p in raw]
    rendered = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            process.configure(track, case.style, width=1920, height=1080, fps=60)
            frames, _ = collect_frames(process, TIMES)
            rendered.append(frames)
    assert_glow_parity(TIMES, reference, *rendered, f'guide_bitmap-{variant}', check_p00_edges=True)
    # The whole-frame budget must not hide the guide: compare its own region too.
    region = (slice(440, 820 if variant == 'displaced' else 700), slice(560, 800))
    for t, ref, gpu in zip(TIMES, reference, rendered[0]):
        def premultiplied(frame):
            frame = frame[region].astype(float)
            frame[..., :3] *= frame[..., 3:] / 255
            return frame
        diff = abs(premultiplied(ref) - premultiplied(gpu))
        assert diff.mean() <= 5 and np.percentile(diff, 95) <= 24, (variant, t, diff.mean())


@pytest.mark.parametrize('decoration', ['glow', 'shadow'])
def test_reverse_bitmap_guide_line_keeps_role_decoration_and_unsung_clip_like_gpu_raster(
        binary, application, tmp_path, decoration):
    """Reverse lines remap per-cell role decoration after reordering, and clip the waiting guide to the row."""
    from types import SimpleNamespace
    from krok_helper.subtitle_render.domain.timing import TimingChar, TimingLine, TimingTrack
    from scripts.subtitle_render_corpus import _base_style
    from test_subtitle_skia_character_fade import render_ruby_transition_frames
    from test_subtitle_skia_static_glow import assert_glow_parity

    guide = GuideSymbol(kind='bitmap', count=1, duration_ms=600,
                        bitmap_before_path=image(tmp_path / 'before.png', 48, 48),
                        bitmap_after_path=image(tmp_path / 'after.png', 48, 48, '#3080FF'))
    line = TimingLine(chars=[TimingChar('漢', 200), TimingChar('字', 700, role_label='accent'), TimingChar('か', 1100)],
                      end_ms=1600, wipe_reverse=True, guide_symbol=guide)
    fill = PaintFill(mode='gradient_vertical', start_color='#2050E0', end_color='#E0A020')
    style = _base_style(decoration_kind=decoration, entry_lead_ms=500, exit_fade_ms=500)
    palette = style.karaoke_colors
    style = replace(style, karaoke_colors=replace(palette, before=replace(palette.before, shadow=fill),
                                                  after=replace(palette.after, shadow=fill)),
                    custom_style_schemes={'accent': SubtitleStyleScheme(
                        decoration_kind=decoration, karaoke_colors=colors('#FFFF40FF', '#FF40FFFF'))})
    times = (150, 450, 700, 1000, 1300)
    case = SimpleNamespace(track=TimingTrack(lines=[line]), style=style)
    reference, gpu, raster = render_ruby_transition_frames(binary, case, times)

    def recoloured(expected, rendered):
        both = (expected[..., 3] > 200) & (rendered[..., 3] > 200)
        delta = np.abs(expected[..., :3].astype(int) - rendered[..., :3].astype(int)).max(-1)
        return round(float((delta[both] > 40).mean()), 4)

    shares = [[recoloured(*pair) for pair in zip(reference, frames, strict=True)] for frames in (gpu, raster)]
    assert max(map(max, shares)) < .01, shares
    assert_glow_parity(times, reference, gpu, raster, f'reverse_bitmap_role_{decoration}', check_p00_edges=True)


def test_bitmap_guide_halo_follows_the_glow_strength(binary, tmp_path):
    """Compare against the same guide undecorated: the text's own glow cancels."""
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    case, track = p00_guide(tmp_path)
    line, = track.lines
    plain = replace(track, lines=[replace(line, guide_symbol=replace(line.guide_symbol, bitmap_no_decor=True))])
    times, dpr = (600, 1750, 3800), 2

    def mass(source, strength):
        ir = ir_for(binary, (source, replace(case.style, glow_strength=strength)), dpr=dpr)
        frames = render_skia(binary, ir, times)
        return frames, [[int(frame[..., 3].astype(np.int64).sum()) for frame in target] for target in frames]

    strong, decorated_strong = mass(track, 3.0)
    _, decorated = mass(track, 1.0)
    _, plain_strong = mass(plain, 3.0)
    _, plain_base = mass(plain, 1.0)
    for target in range(2):
        for index in range(len(times)):
            guide_gain = decorated_strong[target][index] - decorated[target][index]
            text_gain = plain_strong[target][index] - plain_base[target][index]
            assert guide_gain > text_gain + 2000, (target, times[index], guide_gain, text_gain)
    assert_glow_parity(times, None, *strong, 'bitmap_guide_strength', check_p00_edges=True)


@pytest.mark.parametrize('dpr', [785 / 1920, 1.0], ids=['preview', 'export'])
def test_n3_emoji_over_64_distinct_images_keep_both_phases(binary, project, tmp_path, dpr):
    from krok_helper.subtitle_render.sources.subtitles import timing_track_from_nicokara_text
    from test_subtitle_skia_outline_ruby import render_skia

    # Each singer has two PNGs. The 33rd pair used to become a 1px placeholder
    # in native only, invalidating the layout and dropping every singer's avatar.
    body, tags = [], []
    for i in range(33):
        image(tmp_path / f'{i}.png', color='#18F018' if i == 32 else '#808080')
        image(tmp_path / f'{i}.1.png', color='#F018F0' if i == 32 else '#404040')
        body.append(f'[00:{i:02}:20]【{i}】[00:{i:02}:60]A[00:{i:02}:95]')
        tags.append(f'@Emoji=【{i}】,{i}.png,{i}.1.png,NoDecor')
    track = timing_track_from_nicokara_text('\n'.join(body + [''] + tags), base_dir=tmp_path)
    style = replace(project[1], entry_anim='none', exit_anim='none', karaoke_anim='none')
    ir = ir_for(binary, (track, style), dpr=dpr)
    for first, before, after in render_skia(binary, ir, (100, 32100, 32700)):
        for frame, rgb in ((first, (128, 128, 128)), (before, (24, 240, 24)), (after, (240, 24, 240))):
            assert (np.abs(frame[..., :3].astype(int) - rgb).max(axis=-1) < 7).sum() > 100


def test_many_lines_with_oversized_bitmap_guide_glow_fit_scene_budget(binary, project, tmp_path):
    """High-res bitmap guides repeated across many lines share downscaled halos instead of blowing the 256 MiB budget."""
    from krok_helper.subtitle_render.domain.timing import TimingChar, TimingLine, TimingTrack
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_static_glow import assert_glow_parity

    _, base_style = project
    hi_res = image(tmp_path / 'hi_res_guide.png', 1024, 1024, '#60FFB8')
    symbol = GuideSymbol(
        kind='bitmap',
        bitmap_before_path=hi_res,
        bitmap_after_path=hi_res,
        bitmap_zoom_percent=100,
        duration_ms=400,
    )
    style = replace(
        base_style,
        font_size_px=64,
        decoration_kind='glow',
        glow_radius_px=14,
        glow_concentration_level=2,
        entry_anim='none',
        exit_anim='none',
        karaoke_anim='none',
    )
    lines = []
    for index in range(80):
        start = index * 1000
        lines.append(
            TimingLine(
                chars=[TimingChar('A', start + 400), TimingChar('字', start + 700)],
                end_ms=start + 950,
                guide_symbol=symbol,
                display_start_override_ms=start,
                display_end_override_ms=start + 950,
            )
        )
    track = TimingTrack(lines=lines)
    ir = ir_for(binary, (track, style))
    times = (200, 500, 40200, 79500)
    gpu, raster = render_skia(binary, ir, times)
    assert all(frame[..., 3].sum() > 0 for frame in gpu)
    assert_glow_parity(times, None, gpu, raster, 'oversized_bitmap_guide_budget', check_p00_edges=True)


@pytest.mark.parametrize('clear_after', [False, True], ids=['keeps_before', 'after_transparent'])
def test_before_only_bitmap_guide_after_transparent_option(binary, project, tmp_path, clear_after):
    """A before-only guide keeps its image after the wipe unless the user asked it to wipe away."""
    from test_subtitle_skia_outline_ruby import render_skia
    from test_subtitle_skia_vector_guides import guide_source

    track, style = guide_source(project)
    style = replace(style, entry_anim='none', exit_anim='none', karaoke_anim='none')
    # R == B keeps the marker colour the same in RGBA and BGRA frames.
    path = image(tmp_path / 'before.png', 24, 24, '#18F018')
    symbol = GuideSymbol(kind='bitmap', bitmap_before_path=path, duration_ms=300,
                         bitmap_after_transparent=clear_after)
    line, = track.lines
    chars = [replace(char, start_ms=char.start_ms + 1000) for char in line.chars]
    end = line.end_ms + 1000
    track = replace(track, lines=[replace(line, chars=chars, end_ms=end, guide_symbol=symbol,
                                         display_start_override_ms=0, display_end_override_ms=end + 1500)])
    ir = ir_for(binary, (track, style))
    guides = [c['bitmap_guide'] for c in ir['track']['lines'][0]['chars'] if c.get('bitmap_guide')]
    assert guides and all(g['after_transparent'] is clear_after for g in guides)

    def marker_pixels(frame):
        rgb = frame[..., :3].astype(int)
        return int(((abs(rgb - (0x18, 0xF0, 0x18)).max(axis=-1) <= 6) & (frame[..., 3] == 255)).sum())

    waiting, sung = 100, end + 1000
    for frames in render_skia(binary, ir, (waiting, sung)):
        assert marker_pixels(frames[0]) > 100
        if clear_after:
            assert marker_pixels(frames[1]) == 0
        else:
            assert marker_pixels(frames[1]) == marker_pixels(frames[0])
