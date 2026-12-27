"""Independent main/Latin font instances share one canonical baseline and batch."""
from dataclasses import replace
import json
from pathlib import Path
import numpy as np
import pytest
from PyQt6.QtGui import QFontDatabase

from test_subtitle_skia_resolved import application, binary, project, ir_for
from test_subtitle_skia_protocol import collect, selection
from skia_text_fixture import make_font
from krok_helper.subtitle_render.domain.models import Style, SubtitleStyleScheme, TimingChar, TimingLine
from krok_helper.subtitle_render.engine.text.font_slots import font_style_for_cell
from krok_helper.subtitle_render.engine.text.font_weight import clear_font_weight_cache
from krok_helper.subtitle_render.engine.render.skia_ir import build_skia_render_ir
from krok_helper.subtitle_render.native.skia_fonts import resolve_skia_font
from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsProcess
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from krok_helper.subtitle_render.native.sidecar import NativeRendererError
from skia_reference import SkiaRasterReference


@pytest.fixture
def mixed(project, tmp_path):
    path = make_font(tmp_path / 'latin.ttf', family='LinK Latin 字体', a_width=800,
                     ps_name='LinK-P05-Latin', ascent=900, descent=400)
    registered = QFontDatabase.addApplicationFont(str(path))
    assert registered >= 0
    clear_font_weight_cache()
    try:
        track, style = project
        family = QFontDatabase.applicationFontFamilies(registered)[0]
        yield track, replace(style, font_family_latin=family, latin_font_size_px=80,
                             latin_font_stretch_pct=150)
    finally:
        QFontDatabase.removeApplicationFont(registered)
        clear_font_weight_cache()


@pytest.mark.parametrize('text,latin', [('A',True),('fi',True),('á',True),('a\u0301',False),
                                     ('字A',False),('한',False),(' ',False),('.',False)])
def test_authored_cell_classification_keeps_existing_semantics(text, latin):
    style = Style(font_family='Main',font_family_latin='Latin',font_size_px=50,
                  latin_font_size_px=80,latin_font_weight=700,latin_italic=True,latin_font_stretch_pct=150)
    selected, stretch = font_style_for_cell(style, text)
    assert selected.font_family == ('Latin' if latin else 'Main')
    assert selected.font_size_px == (80 if latin else 50)
    assert selected.italic is latin
    assert stretch == (1.5 if latin else 1)
    assert style.font_family == 'Main' and style.font_size_px == 50


def test_latin_inherits_family_but_can_override_size_weight_and_italic():
    style = Style(font_family='Main',font_family_latin=None,font_size_px=50,
                  latin_font_size_px=80,latin_font_weight=700,latin_italic=True)
    selected, _ = font_style_for_cell(style, 'A')
    assert (selected.font_family,selected.font_size_px,selected.font_weight,selected.italic) == ('Main',80,700,True)


def test_one_batch_deduplicates_instances_and_repeated_cells(binary, mixed):
    track, style = mixed
    line = TimingLine(chars=[TimingChar('A',200),TimingChar('A',400),TimingChar('字',600)],end_ms=1000)
    track = replace(track, lines=[line] * 12)
    discoveries, batches = [], []
    def discover(appearance):
        discoveries.append(appearance.font_family)
        return resolve_skia_font(appearance)
    with SkiaTextMetricsProcess(binary) as process:
        def measure(fonts,runs):
            batches.append(runs)
            return process.measure(fonts,runs)
        ir = build_skia_render_ir(track,style,resolve_font=discover,measure=measure,width=640,height=360,fps=60)
    assert len(discoveries) == 2 and len(batches) == 1
    assert len(batches[0]) == 2 and sum(len(r['cells']) for r in batches[0]) == 2
    assert len(ir['skia_layout']['runs']) == 2
    cells = ir['skia_layout']['lines'][0]['cells']
    assert cells[0]['metrics']['advance'] == pytest.approx(96,abs=1e-4)
    assert cells[2]['metrics']['advance'] == pytest.approx(50,abs=1e-4)
    assert cells[0]['run_index'] == cells[1]['run_index'] != cells[2]['run_index']


def test_used_latin_slots_control_source_rows_with_one_shared_baseline(binary,mixed):
    track,style=mixed
    for texts,size,descent in ((['A','fi'],80,32),(['字','A'],100,40),(['한'],40,10)):
        source=replace(track,lines=[TimingLine(chars=[TimingChar(t,200+i*200) for i,t in enumerate(texts)],end_ms=1000)])
        ir=ir_for(binary,(source,replace(style,latin_font_size_px=size)))
        cells=ir['skia_layout']['lines'][0]['cells']
        assert all(c['baseline_y'] == 360-style.line_y_margin_px-descent for c in cells)


@pytest.mark.parametrize('target',['gpu','raster'])
def test_mixed_fonts_draw_with_same_geometry_and_seek(binary,mixed,target,tmp_path):
    with SkiaRendererProcess(binary,selection=selection(target)) as process:
        process.configure(*mixed,width=640,height=360,fps=60)
        frames,_=collect(process,[800,1900,800])
    assert np.array_equal(frames[0],frames[2]) and frames[0][...,3].max()==255
    ir=ir_for(binary,mixed)
    if target=='gpu':
        (tmp_path/'font-slots-layout.json').write_text(json.dumps({
            'cells':ir['skia_layout']['lines'][0]['cells'],
            'runs':[{k:v for k,v in r.items() if k!='font_ids'} for r in ir['skia_layout']['runs']],
            'intervals':ir['track']['lines'][0]['resolved_intervals']},sort_keys=True),encoding='utf-8')


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_role_emboldening_expands_only_selected_ink_without_reflow(binary, project, target):
    track, style = project
    line = TimingLine(chars=[TimingChar('字', 200, role_label='lead'),
                             TimingChar('A', 700, role_label='lead'),
                             TimingChar('字', 1200)], end_ms=1700)
    track = replace(track, lines=[line])
    style = replace(style, letter_spacing_px=32)
    frames = []
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for generation, width in enumerate((0.0, 1.8, 0.0), 1):
            role = SubtitleStyleScheme(font_embolden_px=width, latin_font_embolden_px=0)
            look = replace(style, custom_style_schemes={'lead': role})
            process.configure(track, look, width=640, height=360, fps=60)
            batch, _ = collect(process, [450, 1450], generation=generation)
            frames.append(batch)
    for plain, bold, reset in zip(*frames, strict=True):
        assert bold[:, :280, 3].sum() > plain[:, :280, 3].sum() > 0
        assert np.array_equal(plain[:, 280:], bold[:, 280:])
        assert np.array_equal(reset, plain)


@pytest.mark.parametrize('value',[-1,.5,999,'0',None])
def test_invalid_font_instance_reference_rejected_without_replacing_scene(binary,mixed,value):
    with SkiaRendererProcess(binary,selection=selection('raster')) as process:
        process.configure(*mixed,width=640,height=360,fps=60)
        before,_=collect(process,[800])
        ir=ir_for(binary,mixed)
        ir['skia_layout']['lines'][0]['cells'][0]['run_index']=value
        process._send({'cmd':'configure','ir':ir})
        with pytest.raises(NativeRendererError): process._expect_ok(process._read_until_event('configured'))
        after,_=collect(process,[800],generation=2)
    assert np.array_equal(before[0],after[0])


def test_synthetic_instances_are_explicit_and_do_not_move_baseline(binary,mixed):
    track,style=mixed
    ir=ir_for(binary,(track,replace(style,latin_font_weight=700,latin_italic=True)))
    runs=ir['skia_layout']['runs']
    latin=runs[ir['skia_layout']['lines'][0]['cells'][0]['run_index']]
    assert latin['synthetic_bold'] and latin['synthetic_italic'] and latin['scale_x']==1.5
    plain=ir_for(binary,mixed)
    assert ir['skia_layout']['lines'][0]['cells'][0]['baseline_y']==plain['skia_layout']['lines'][0]['cells'][0]['baseline_y']


def test_main_font_content_invalidates_an_all_latin_line(binary,mixed,tmp_path):
    import hashlib
    track,style=mixed
    track=replace(track,lines=[TimingLine(chars=[TimingChar('A',200)],end_ms=1000)])
    outputs=[]
    for descent in (200,300):
        path=make_font(tmp_path/f'main-{descent}.ttf',descent=descent)
        def discover(appearance):
            if appearance.font_family!=style.font_family: return resolve_skia_font(appearance)
            return {'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()},{}
        with SkiaTextMetricsProcess(binary) as process:
            outputs.append(build_skia_render_ir(track,style,resolve_font=discover,measure=process.measure,
                                                width=640,height=360,fps=60))
    old,new=[ir['skia_layout'] for ir in outputs]
    assert old['metrics_identity']!=new['metrics_identity']
    a,b=old['lines'][0]['cells'][0],new['lines'][0]['cells'][0]
    assert a['metrics']==b['metrics']
    # The unused main resource still invalidates its canonical identity, while
    # an all-Latin source frame uses the unchanged actual Latin font metrics.
    assert a['baseline_y']==b['baseline_y']


def test_mixed_font_gpu_and_raster_pixels_share_geometry(binary,mixed):
    output=[]
    for target in ('gpu','raster'):
        with SkiaRendererProcess(binary,selection=selection(target)) as process:
            process.configure(*mixed,width=640,height=360,fps=60)
            frames,_=collect(process,[800,1900])
            pixels=np.stack(frames).astype(float)
            pixels[...,:3]*=pixels[...,3:]/255
            output.append(pixels)
    delta=np.abs(output[0]-output[1])
    assert delta.mean()<.15 and np.mean(np.max(delta,axis=-1)>16)<.003


@pytest.mark.parametrize('font_kind',['generated','installed'])
def test_mixed_font_baseline_matches_gpu_raster(binary,mixed,font_kind):
    from skia_reference import render_raster_reference
    track,style=mixed
    texts=['字','A','한']
    if font_kind=='installed':
        if not Path('C:/Windows/Fonts/meiryo.ttc').is_file(): pytest.skip('Meiryo fixture')
        style=replace(style,font_family='Meiryo',font_family_latin='Arial')
        texts=['字','g','歌']
    source=replace(track,lines=[TimingLine(chars=[TimingChar(t,200+i*200) for i,t in enumerate(texts)],end_ms=1800)])
    with SkiaRasterReference() as process:
        _,raw=render_raster_reference(process,style,(1900,),force_warp=False,track=source)
    with SkiaRendererProcess(binary,selection=selection('gpu')) as process:
        process.configure(source,style,width=640,height=360,fps=60)
        frames,_=collect(process,[1900])
    expected=np.frombuffer(raw[0],np.uint8).reshape(360,640,4)
    def bounds(p):
        y,x=np.where(p[...,3]>127)
        return np.array([x.min(),y.min(),x.max(),y.max()])
    assert np.max(np.abs(bounds(expected)-bounds(frames[0])))<=1
