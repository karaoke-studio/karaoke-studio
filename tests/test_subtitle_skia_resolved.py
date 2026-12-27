"""P05 final IR: real glyph drawing, timing authority and stale-input rejection."""
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from PyQt6.QtGui import QFontDatabase

from test_subtitle_skia_protocol import application, binary, collect, selection, sample
from skia_text_fixture import make_font
from krok_helper.subtitle_render.domain.models import TimingChar, TimingLine, TimingTrack
from krok_helper.subtitle_render.engine.render.skia_ir import build_skia_render_ir
from krok_helper.subtitle_render.engine.text.font_weight import clear_font_weight_cache
from krok_helper.subtitle_render.native.sidecar import NativeRendererError
from skia_reference import SkiaRasterReference
from krok_helper.subtitle_render.native.protocol import apply_resolved_font_faces
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from krok_helper.subtitle_render.native.skia_fonts import resolve_skia_font
from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsProcess


@pytest.fixture
def project(tmp_path, application):
    path = make_font(tmp_path / 'canonical.ttf')
    registered = QFontDatabase.addApplicationFont(str(path))
    assert registered >= 0
    clear_font_weight_cache()
    try:
        family = QFontDatabase.applicationFontFamilies(registered)[0]
        style = replace(sample()[1], font_family=family, font_size_px=50, letter_spacing_px=3)
        texts = ['A', '字', '한', 'a\u0301', 'fi', ' ', 'f']
        track = TimingTrack(lines=[TimingLine(chars=[TimingChar(t, 200 + i * 200) for i, t in enumerate(texts)], end_ms=1800)])
        yield track, style
    finally:
        QFontDatabase.removeApplicationFont(registered)
        clear_font_weight_cache()


def ir_for(binary, project, **kwargs):
    with SkiaTextMetricsProcess(binary) as metrics:
        ir = build_skia_render_ir(*project, measure=metrics.measure, resolve_font=resolve_skia_font,
                                  width=640, height=360, fps=60, **kwargs)
    apply_resolved_font_faces(ir)
    return ir


@pytest.mark.parametrize('target', ['raster', 'gpu'])
@pytest.mark.parametrize('reverse', [False, True], ids=['truetype-winding', 'reversed-winding'])
@pytest.mark.parametrize(('hole_right', 'hole_top', 'probe_x', 'probe_y', 'closed'), [
    (270, 130, 23.5, 9, True),
    (270, 350, 23.5, 20, True),
    (450, 350, 32.5, 20, False),
])
def test_opaque_outline_closes_counter_narrower_than_stroke(
    binary, tmp_path, application, target, reverse, hole_right, hole_top, probe_x, probe_y, closed
):
    """窄内孔按与外轮廓相反的绕向识别，不依赖字体采用哪种方向约定。"""
    from fontTools.ttLib import TTFont
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from PyQt6.QtGui import QFontDatabase
    from krok_helper.subtitle_render.engine.text.font_weight import clear_font_weight_cache

    font_path = make_font(tmp_path / 'small-counter.ttf', family='LinK Small Counter')
    font = TTFont(font_path)
    pen = TTGlyphPen(None)
    outer = [(50, 0), (550, 0), (550, 900), (50, 900)]
    counter = [(200, 50), (200, hole_top), (hole_right, hole_top), (hole_right, 50)]
    for contour in (outer, counter):
        points = contour[:1] + contour[:0:-1] if reverse else contour
        pen.moveTo(points[0])
        for point in points[1:]:
            pen.lineTo(point)
        pen.closePath()
    font['glyf']['A'] = pen.glyph()
    font.save(font_path)
    font_id = QFontDatabase.addApplicationFont(str(font_path))
    assert font_id >= 0
    clear_font_weight_cache()
    try:
        family = QFontDatabase.applicationFontFamilies(font_id)[0]
        style = replace(sample()[1], font_family=family, font_size_px=100,
                        base_color='#FFFFFF', stroke_color='#000000', stroke_width_px=0)
        track = TimingTrack(lines=[TimingLine(chars=[TimingChar('A', 200)], end_ms=1200)])
        cell = ir_for(binary, (track, style))['skia_layout']['lines'][0]['cells'][0]
        x = round(cell['origin_x'] + probe_x)
        y = round(cell['baseline_y'] - probe_y)
        outlined_style = replace(style, stroke_width_px=16)
        outlined_cell = ir_for(binary, (track, outlined_style))['skia_layout']['lines'][0]['cells'][0]
        outlined_x = round(outlined_cell['origin_x'] + probe_x)
        outlined_y = round(outlined_cell['baseline_y'] - probe_y)
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            process.configure(track, style, width=640, height=360, fps=60)
            plain, _ = collect(process, [800])
            process.configure(track, outlined_style, width=640, height=360, fps=60)
            outlined, _ = collect(process, [800], generation=2)
        assert plain[0][y, x, 3] == 0
        if closed:
            assert tuple(outlined[0][outlined_y, outlined_x]) == (0, 0, 0, 255)
        else:
            assert outlined[0][outlined_y, outlined_x, 3] == 0
    finally:
        QFontDatabase.removeApplicationFont(font_id)
        clear_font_weight_cache()


@pytest.mark.parametrize('target', ['raster', 'gpu'])
@pytest.mark.parametrize('singing', ['none', 'utopia'])
def test_opaque_ruby_outline_closes_narrow_counter(
    binary, tmp_path, application, target, singing
):
    """注音窄内孔由内描边填满，不透出外描边或背景；Utopia 变形时重建的描边也一样。"""
    from fontTools.ttLib import TTFont
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from krok_helper.subtitle_render.domain.models import RubyAnnotation
    from krok_helper.subtitle_render.domain.paint import KaraokeColors, KaraokeColorState, PaintFill

    font_path = make_font(tmp_path / 'ruby-counter.ttf', family='LinK Ruby Counter')
    font = TTFont(font_path)
    pen = TTGlyphPen(None)
    # 与「む」的小圈同样大小的椭圆内孔：描边的内侧曲线在孔中央交叠后会留下空洞。
    pen.moveTo((50, 0))
    for point in ((50, 900), (550, 900), (550, 0)):
        pen.lineTo(point)
    pen.closePath()
    pen.moveTo((250, 300))
    pen.qCurveTo((295, 300), (295, 383), (295, 466), (250, 466))
    pen.qCurveTo((205, 466), (205, 383), (205, 300), (250, 300))
    pen.closePath()
    font['glyf']['A'] = pen.glyph()
    font.save(font_path)
    font_id = QFontDatabase.addApplicationFont(str(font_path))
    assert font_id >= 0
    clear_font_weight_cache()
    try:
        family = QFontDatabase.applicationFontFamilies(font_id)[0]
        state = KaraokeColorState(text=PaintFill(color='#FFFFFF'), stroke=PaintFill(color='#0000FF'),
                                  stroke2=PaintFill(color='#FF0000'), shadow=PaintFill(color='#00000000'))
        style = replace(sample()[1], font_family=family, font_family_latin=family, font_size_px=40,
                        # 注音配色跟随主文字时，外描边的开关也跟主文字走；主文字自己的宽度仍是 0。
                        stroke_width_px=0, stroke2_enabled=True, stroke2_width_px=0, decoration_kind='none',
                        ruby_font_size_px=100, ruby_stroke_width_px=22, ruby_stroke2_enabled=True,
                        ruby_stroke2_width_px=6, ruby_colors_follow_main=True, karaoke_anim=singing,
                        line_y_position='center', karaoke_colors=KaraokeColors(before=state, after=state))
        track = TimingTrack(
            lines=[TimingLine(chars=[TimingChar('字', 200)], end_ms=1200,
                              display_start_override_ms=0, display_end_override_ms=1600)],
            rubies=[RubyAnnotation('字', 'A', pos_start_ms=200, pos_end_ms=1200, target_line_index=0,
                                   target_char_start=0, target_char_end=1)])
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            process.configure(track, style, width=640, height=360, fps=60)
            frames, _ = collect(process, [100, 450, 700, 950, 1400])
        for frame in frames:
            red = (frame[..., 0] > 200) & (frame[..., 2] < 50) & (frame[..., 3] > 200)
            white = frame.min(axis=-1) == 255
            white[np.nonzero(red)[0].max():] = False  # 去掉下方的正文，只留注音字身。
            ys, xs = np.nonzero(white)
            body = frame[ys.min() + 1:ys.max(), xs.min() + 1:xs.max()]
            # 字身（白）与内描边（蓝）的蓝通道都是满值；外描边或背景从内孔露出时会缺蓝或变透明。
            assert body.size and body[..., 2:].min() >= 250
    finally:
        QFontDatabase.removeApplicationFont(font_id)
        clear_font_weight_cache()


def test_skia_scene_preparation_does_not_retain_transient_layout_plan(binary, project, monkeypatch):
    from krok_helper.subtitle_render.engine.layout.plan import orchestrator

    def unexpected_cache_access(*_args):
        pytest.fail('Skia scene-local resolvers entered the process-wide plan cache')

    monkeypatch.setattr(orchestrator, 'cached_track_layout_plan', unexpected_cache_access)
    monkeypatch.setattr(orchestrator, 'store_track_layout_plan', unexpected_cache_access)
    first = ir_for(binary, project)
    assert ir_for(binary, project)['skia_layout'] == first['skia_layout']


def test_canonical_metrics_allocate_shared_timing_and_emit_final_geometry(binary, project):
    track, style = project
    chars = [TimingChar(t, 200, source_span_start_ms=200, source_span_end_ms=1400,
                        source_span_index=i, source_span_count=3) for i, t in enumerate(['A', 'i', '字'])]
    track = replace(track, lines=[TimingLine(chars=chars, end_ms=1400)])
    ir = ir_for(binary, (track, style))
    intervals = ir['track']['lines'][0]['resolved_intervals']
    assert intervals[0][0] == 200 and intervals[-1][1] == 1400
    assert intervals[0][1] - intervals[0][0] > intervals[1][1] - intervals[1][0]
    # Timing uses the GPU path's integer interval weights, not raw font advances.
    cells = ir['skia_layout']['lines'][0]['cells']
    from krok_helper.subtitle_render.engine.text.skia_width import interval_width
    widths = [interval_width(c.text, m['metrics'], style) for c, m in zip(chars, cells)]
    from krok_helper.subtitle_render.engine.timing.timeline import compute_char_intervals
    assert intervals == [list(v) for v in compute_char_intervals(track.lines[0], widths)]
    assert [m['metrics']['advance'] for m in cells] != widths


@pytest.mark.parametrize('mutation', ['font_hash', 'glyph', 'cluster', 'advance', 'nan', 'interval', 'missing_layout'])
def test_stale_final_ir_rejected_transactionally(binary, project, mutation):
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        process.configure(*project, width=640, height=360, fps=60)
        before, _ = collect(process, [800])
        ir = ir_for(binary, project)
        cell = ir['skia_layout']['lines'][0]['cells'][0]
        if mutation == 'font_hash': next(iter(ir['skia_layout']['fonts'].values()))['sha256'] = '0' * 64
        elif mutation == 'glyph': cell['metrics']['glyphs'][0]['id'] += 1
        elif mutation == 'cluster': cell['metrics']['glyphs'][0]['cluster_end'] += 1
        elif mutation == 'advance': cell['metrics']['advance'] += 1
        elif mutation == 'nan': cell['origin_x'] = float('nan')
        elif mutation == 'interval': ir['track']['lines'][0]['resolved_intervals'][0] = [300, 200]
        elif mutation == 'missing_layout': del ir['skia_layout']
        process._send({'cmd': 'configure', 'ir': ir})
        with pytest.raises(NativeRendererError): process._expect_ok(process._read_until_event('configured'))
        after, _ = collect(process, [800], generation=2)
        assert np.array_equal(before[0], after[0])


@pytest.mark.parametrize('dpr', [1, 1.5, 2])
def test_same_final_ir_gpu_raster_and_dpr(binary, project, dpr):
    output = []
    for target in ('gpu', 'raster'):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            process.configure(*project, width=640, height=360, fps=60, dpr=dpr)
            frames, _ = collect(process, [800])
            assert frames[0].shape == (int(360*dpr), int(640*dpr), 4)
            pixels = frames[0].astype(float)
            pixels[..., :3] *= pixels[..., 3:] / 255
            output.append(pixels)
    delta = np.abs(output[0] - output[1])
    assert delta.mean() < .15
    assert np.mean(np.max(delta, axis=-1) > 16) < .003


@pytest.mark.parametrize('blank_line', [False, True])
def test_empty_tracks_and_blank_lines_are_valid_transparent_scenes(binary, project, blank_line):
    track, style = project
    track = replace(track, lines=[TimingLine(chars=[], end_ms=0)] if blank_line else [])
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        process.configure(track, style, width=640, height=360, fps=60)
        frames, _ = collect(process, [800])
    assert not frames[0].any()


def test_final_timing_preserves_source_style_and_roll_offsets(binary, project):
    track, style = project
    outputs = []
    for offset in (False, True):
        source = replace(track, meta=replace(track.meta, offset_ms=137)) if offset else track
        appearance = replace(style, timing_offset_ms=229) if offset else style
        with SkiaRendererProcess(binary, selection=selection('raster')) as process:
            process.configure(source, appearance, width=640, height=360, fps=60, roll_shift_ms=400 if offset else 0)
            frames, _ = collect(process, [t + (766 if offset else 0) for t in (800, 1900)])
            outputs.append(frames)
    assert all(np.array_equal(a,b) for a,b in zip(*outputs))


@pytest.mark.parametrize('font_kind', ['portable', 'system', 'cjk'])
def test_static_font_geometry_matches_existing_gpu_raster(binary, project, font_kind):
    from skia_reference import render_raster_reference
    track, style = project
    # Plain individual glyphs are common to the old D2D path and HarfBuzz.
    texts = ['A', '字', '한'] if font_kind == 'portable' else ['字', '歌', '詞'] if font_kind == 'cjk' else ['A', 'W', 'i']
    if font_kind == 'system': style = replace(style, font_family='Arial')
    if font_kind == 'cjk':
        if not Path('C:/Windows/Fonts/meiryo.ttc').is_file(): pytest.skip('Meiryo fixture')
        style = replace(style, font_family='Meiryo')
    track = replace(track, lines=[TimingLine(chars=[TimingChar(t, 200+i*200) for i,t in enumerate(texts)], end_ms=1800)])
    with SkiaRasterReference() as raster_ref:
        _, expected = render_raster_reference(raster_ref, style, (1900,), force_warp=False, track=track)
    with SkiaRendererProcess(binary, selection=selection('gpu')) as process:
        process.configure(track, style, width=640, height=360, fps=60)
        frames, _ = collect(process, [1900])
    reference = np.frombuffer(expected[0], np.uint8).reshape(360,640,4)
    def bounds(pixels):
        y,x = np.where(pixels[...,3] > 127)
        return np.array([x.min(), y.min(), x.max(), y.max()])
    assert np.max(np.abs(bounds(reference) - bounds(frames[0]))) <= 1
    union = np.maximum(reference[...,3],frames[0][...,3]).sum()
    assert np.minimum(reference[...,3],frames[0][...,3]).sum()/union > .95
