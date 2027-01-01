"""P04 product IR, shared-memory preview and export acceptance (opt-in native binary)."""
import copy
from contextlib import ExitStack
from dataclasses import replace
import os
import sys
from pathlib import Path
import shutil
import subprocess
import time
import uuid
from zlib import crc32

import numpy as np
import pytest
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QImage

from krok_helper.errors import ProcessingError
from krok_helper.subtitle_render.domain.models import (
    GuideSymbol, LyricsLayout, Style, SubtitleStyleScheme, TimingChar, TimingLine, TimingTrack, TitleOverlay, TitleTimeWindow,
)
from krok_helper.subtitle_render.domain.paint import KaraokeColorState, KaraokeColors, PaintFill
from krok_helper.subtitle_render.native.sidecar import NativeRendererError, SharedFrameRingReader
from skia_reference import SkiaRasterReference
from test_subtitle_skia_text import font
from krok_helper.subtitle_render.native.sidecar import SidecarProcess
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess, SkiaSelection

_APPLICATION = None


@pytest.fixture(scope="module", autouse=True)
def application():
    global _APPLICATION
    _APPLICATION = QApplication.instance() or QApplication([])
    return _APPLICATION


def sample():
    style = Style(font_family="Arial" if sys.platform in {"win32", "darwin"} else "DejaVu Sans", font_family_latin=None,
                  font_size_px=48, stroke_width_px=0, stroke2_width_px=0, decoration_kind="none",
                  dual_line_layout=False, line_horizontal_layout="center", line_alignments=["center"],
                  smart_horizontal="none", entry_anim="none", exit_anim="none", karaoke_anim="none")
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar(c, 200 + i * 100) for i, c in enumerate("Skia P04")], end_ms=1200)])
    return track, style


def solid_title(style):
    return TitleOverlay(enabled=True, text_template='{artist}', layout_index=None, anchor='top_left',
                        font_family=style.font_family, font_family_latin=None, font_size_px=80, font_weight=400,
                        fill=PaintFill(color='#61BEF8'), stroke_width_px=0, stroke2_width_px=0,
                        decoration_kind='none', offset_x=100, offset_y=60,
                        custom_windows=[TitleTimeWindow(300, 1000, 200, 200), TitleTimeWindow(1400, 1800, 0, 0)])


def test_solid_title_space_width_follows_referenced_layout():
    """标题的布局域空格宽度必须进入 Skia 标题 IR 与标题样式。"""
    from krok_helper.subtitle_render.engine.render.render_ir import title_to_ir
    from krok_helper.subtitle_render.engine.render.skia_title_ir import title_style

    track, style = sample()
    title = replace(solid_title(style), text_template='A B', layout_index=1)
    layout = LyricsLayout(layout_id='title-space', space_width_percent=80,
                          allow_biting=True, line_alignments=['left'])
    style = replace(style, title_overlays=[title], layouts=[layout],
                    space_width_percent=20, allow_biting=False,
                    custom_style_schemes={})
    payload = title_to_ir(track, style)
    assert payload is not None
    assert payload['space_width_percent'] == 80
    assert payload['allow_biting'] is True
    built = title_style(payload)
    assert built.space_width_percent == 80
    assert built.allow_biting is True


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_title_follow_global_renders_updated_unsung_paint(binary, target):
    from krok_helper.subtitle_render.domain.models import TITLE_GLOBAL_SCHEME

    track, style = sample()
    track = replace(track, meta=replace(track.meta, offset_ms=5000))
    title = replace(solid_title(style), text_template="Title", scheme_name=TITLE_GLOBAL_SCHEME)
    style = replace(style, title_overlays=[title], latin_font_size_px=64, stroke2_enabled=False)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for generation, color in enumerate(("#61BEF8", "#F78E32"), 1):
            colors = KaraokeColors(before=KaraokeColorState(text=PaintFill(color=color)))
            process.configure(track, replace(style, karaoke_colors=colors), width=640, height=360, fps=60)
            frames, _ = collect(process, [500], generation=generation)
            pixels = frames[0][frames[0][..., 3] == 255, :3]
            assert len(pixels) and np.all(pixels == list(bytes.fromhex(color[1:])))


def test_scene_prewarm_includes_title_slots_and_extra_tracks():
    from krok_helper.subtitle_render.native.skia_font_preparation import scene_fallback_requests

    track, style = sample()
    side = TimingTrack(lines=[TimingLine(chars=[TimingChar('字', 0)], end_ms=1000)])
    title = replace(solid_title(style), text_template='Z', font_family_latin='Title Latin')
    style = replace(style, title_overlays=[title], custom_style_schemes={})
    requests = scene_fallback_requests(track, style, [side])
    assert 'Z' in requests['Title Latin', 400, False]
    assert '字' in requests[style.font_family, style.font_weight, style.italic]


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('decorated', [False, True], ids=['plain', 'decorated'])
def test_solid_title_windows_follow_media_clock_and_seek(binary, target, decorated):
    from test_subtitle_skia_resolved import ir_for

    track, style = sample()
    track = replace(track, meta=replace(track.meta, artist='Skia', offset_ms=5000))
    title = solid_title(style)
    if decorated:
        title = replace(title, stroke_width_px=5, decoration_kind='glow', glow_radius_px=3)
    lower = replace(title, fill=PaintFill(color='#E22B22'))
    style = replace(style, title_overlays=[title, lower], custom_style_schemes={},
                    timing_offset_ms=600, viewport_offset_y=120)
    ir = ir_for(binary, (track, style), roll_shift_ms=800)
    assert ir['titles'] == [] and 'p08_solid_title' in ir['required_features']
    invalid = copy.deepcopy(ir)
    invalid['skia_titles'][0]['windows'][0] = [400, 100, 0, 0]
    times = [299, 300, 400, 500, 900, 1000, 1400, 1800, 1801, 500]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process._send({'cmd': 'configure', 'ir': ir})
        process._expect_ok(process._read_until_event('configured'))
        frames, _ = collect(process, times)
        process._send({'cmd': 'configure', 'ir': invalid})
        with pytest.raises(NativeRendererError):
            process._expect_ok(process._read_until_event('configured'))
        replay, _ = collect(process, [500], generation=2)
    assert all(not frames[i].any() for i in (0, 1, 5, 8))
    faded, opaque = frames[2][..., 3], frames[3][..., 3]
    assert 0 < faded.sum() < opaque.sum() and np.array_equal(frames[2], frames[4])
    if not decorated:
        assert faded.max() in (191, 192)
    assert np.array_equal(frames[3], frames[6]) and np.array_equal(frames[6], frames[7])
    assert np.array_equal(frames[3], frames[-1]) and np.array_equal(frames[3], replay[0])
    y, x = np.where(frames[3][..., 3] == 255)
    assert y.size and y.max() < 180 and x.min() >= 100
    pixels = frames[3][y, x, :3]
    assert (pixels[:, 2] > 200).sum() > 100


@pytest.mark.parametrize('decoration', ['none', 'glow', 'shadow'])
def test_solid_title_matches_gpu_raster(binary, decoration):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = sample()
    track = replace(track, meta=replace(track.meta, artist='Skia', offset_ms=5000))
    title = solid_title(style)
    if decoration != 'none':
        title = replace(title, decoration_kind=decoration, glow_radius_px=3, stroke_width_px=5,
                        stroke2_width_px=2, shadow=PaintFill(color='#F99776'))
    style = replace(style, title_overlays=[title], custom_style_schemes={},
                    timing_offset_ms=600, viewport_offset_y=120)
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id=f'solid_title_{decoration}'),
        (299, 300, 400, 500, 900, 1000, 1400, 1800, 1801))


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_multiline_title_keeps_blank_row_and_per_row_alignment(binary, target):
    from test_subtitle_skia_resolved import ir_for

    track, style = sample()
    title = replace(solid_title(style), text_template='Skia\n\nGPU', layout_index=1, font_size_px=45)
    layout = LyricsLayout(layout_id='title', line_y_position='top', line_y_margin_px=35, line_gap_px=18,
                          line_alignments=['left', 'center', 'right'], line_offsets_x=[13, 0, -19])
    style = replace(style, title_overlays=[title], layouts=[layout], custom_style_schemes={})
    track = replace(track, meta=replace(track.meta, offset_ms=5000))
    ir = ir_for(binary, (track, style))
    rows = ir['skia_titles'][0]['source']['skia_layout']['lines']
    assert len(rows) == 2
    first, second = (row['cells'][0] for row in rows)
    assert second['baseline_y'] - first['baseline_y'] == pytest.approx(126)
    assert first['origin_x'] < 100 and second['origin_x'] > 440
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, width=640, height=360, fps=60)
        frames, _ = collect(process, [400, 500, 1000, 500])
    assert frames[1][:120, :200, 3].any() and frames[1][140:260, 440:, 3].any()
    assert not frames[1][100:140, :, 3].any()
    assert not frames[2].any() and np.array_equal(frames[1], frames[-1])


@pytest.mark.parametrize('target', ['raster', 'gpu'])
def test_title_outer_whitespace_moves_visible_text(binary, font, target):
    from krok_helper.subtitle_render.engine.render.skia_ir import build_skia_render_ir
    from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsProcess
    from test_subtitle_skia_ruby_groups import configure

    track, style = sample()
    track = replace(track, meta=replace(track.meta, offset_ms=5000))
    with SkiaTextMetricsProcess(binary) as metrics, \
            SkiaRendererProcess(binary, selection=selection(target)) as process:
        def bounds(text, vertical, horizontal):
            layout = LyricsLayout(layout_id='title', line_y_position=vertical, line_y_margin_px=30, line_gap_px=10,
                                  horizontal_margin_px=40, line_alignments=[horizontal], space_width_percent=50)
            title = replace(solid_title(style), text_template=text, layout_index=1, font_size_px=60)
            scene = replace(style, title_overlays=[title], layouts=[layout], custom_style_schemes={})
            configure(process, build_skia_render_ir(
                track, scene, measure=metrics.measure, resolve_font=lambda _: ({'path': str(font)}, {}),
                width=640, height=360, fps=60))
            ys, xs = np.nonzero(collect(process, [600])[0][0][..., 3])
            return np.array([xs.min(), xs.max(), ys.min(), ys.max()])

        # 空格宽 60 * 50% = 30px；空行高 60px，加行距 10px。
        left = bounds('AB', 'top', 'left')
        assert np.array_equal(bounds('  AB', 'top', 'left') - left, [60, 60, 0, 0])
        assert np.array_equal(bounds('\nAB', 'top', 'left') - left, [0, 0, 70, 70])
        assert np.array_equal(bounds('\tAB', 'top', 'left') - left, [30, 30, 0, 0])
        assert bounds(' \nAB', 'top', 'left')[2] > left[3]
        right = bounds('AB', 'bottom', 'right')
        assert np.array_equal(bounds('AB  \n', 'bottom', 'right') - right, [-60, -60, -70, -70])


@pytest.mark.parametrize('anchor', ['top', 'center', 'bottom'])
@pytest.mark.parametrize('blank', [False, True], ids=['adjacent', 'blank'])
def test_multiline_title_stacks_mixed_role_heights(binary, anchor, blank):
    from test_subtitle_skia_resolved import ir_for

    track, style = sample()
    base = replace(solid_title(style), text_template='A', anchor='top_left', offset_y=0,
                   font_size_px=40, stroke_width_px=4)
    tall = replace(base, char_role_labels=[['large']])
    rows = ['A', '', 'A', 'A'] if blank else ['A', 'A', 'A']
    labels = [['large']] + [[None] if row else [] for row in rows[1:]]
    title = replace(base, text_template='\n'.join(rows), char_role_labels=labels, layout_index=1)
    layout = LyricsLayout(layout_id='mixed', line_y_position=anchor, line_y_margin_px=21, line_gap_px=9)
    large = SubtitleStyleScheme(font_family=base.font_family, font_size_px=72, stroke_width_px=8)
    style = replace(style, title_overlays=[base, tall, title], layouts=[layout],
                    custom_style_schemes={'large': large})
    ir = ir_for(binary, (track, style))
    base_lines, tall_lines, mixed_lines = [t['source']['skia_layout']['lines'] for t in ir['skia_titles']]
    # The isolated top-anchored rows give the ascent for the installed face.
    base_ascent = base_lines[0]['cells'][0]['baseline_y']
    tall_ascent = tall_lines[0]['cells'][0]['baseline_y']
    first_step, base_step = 72 + 8 + 9, 40 + 4 + 9
    block_height = first_step + (len(rows) - 1) * base_step - 9
    top = {'top': 21, 'center': (360 - block_height) / 2, 'bottom': 360 - block_height - 21}[anchor]
    expected = [top + tall_ascent] + [
        top + first_step + (i - 1) * base_step + base_ascent for i in range(1, len(rows)) if rows[i]
    ]
    assert [row['cells'][0]['baseline_y'] for row in mixed_lines] == pytest.approx(expected)


@pytest.mark.parametrize('anchor', ['top', 'center', 'bottom'])
def test_multiline_title_matches_gpu_raster(binary, anchor):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = sample()
    track = replace(track, meta=replace(track.meta, offset_ms=5000))
    title = replace(solid_title(style), text_template='Skia\n\nGPU\nRenderer', layout_index=1, stroke_width_px=5)
    layout = LyricsLayout(layout_id='title', line_y_position=anchor, line_y_margin_px=55, line_gap_px=19,
                          line_alignments=['left', 'center', 'center', 'right'], line_offsets_x=[7, 0, 19, -13])
    style = replace(style, title_overlays=[title], layouts=[layout], custom_style_schemes={})
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id=f'multiline_title_{anchor}'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


def role_title(outlined=False):
    track, style = sample()
    track = replace(track, meta=replace(track.meta, offset_ms=5000))
    title = replace(solid_title(style), text_template='Skia\nGPU', anchor='center',
                    char_role_labels=[[None, 'accent', None, 'accent'], ['accent']])
    accent = KaraokeColorState(text=PaintFill(color='#F78E32'), stroke=PaintFill(color='#AD146C'),
                               stroke2=PaintFill(color='#43B223'))
    scheme = SubtitleStyleScheme(font_size_px=102, latin_font_size_px=104, font_weight=700,
                                 latin_font_weight=400, decoration_kind='none',
                                 stroke_width_px=5 if outlined else 0, stroke2_enabled=outlined,
                                 stroke2_width_px=4 if outlined else 0,
                                 karaoke_colors=KaraokeColors(before=accent, after=accent))
    return track, replace(style, title_overlays=[title], custom_style_schemes={'accent': scheme})


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('outlined', [False, True], ids=['plain', 'outlined'])
def test_title_roles_preserve_fonts_and_static_palette(binary, target, outlined):
    from test_subtitle_skia_resolved import ir_for

    track, style = role_title(outlined)
    ir = ir_for(binary, (track, style))
    layout = ir['skia_titles'][0]['source']['skia_layout']
    runs = layout['runs']
    first, second = [[runs[c['run_index']]['size'] for c in row['cells']] for row in layout['lines']]
    assert first == [80, 104, 80, 104] and second == [104, 104, 104]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, width=640, height=360, fps=60)
        frames, _ = collect(process, [500, 1400, 1000, 500])
    assert not frames[2].any() and np.array_equal(frames[0], frames[1]) and np.array_equal(frames[0], frames[-1])
    pixels = frames[0][frames[0][..., 3] == 255, :3]
    assert np.any(np.all(pixels == [247, 142, 50], axis=-1))
    assert np.any(np.all(pixels == [97, 190, 248], axis=-1))
    assert np.any(np.all(pixels == [173, 20, 108], axis=-1)) == outlined
    assert np.any(np.all(pixels == [67, 178, 35], axis=-1)) == outlined


@pytest.mark.parametrize('outlined', [False, True], ids=['plain', 'outlined'])
def test_title_roles_match_gpu_raster(binary, outlined):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = role_title(outlined)
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id=f'title_roles_{outlined}'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


def test_title_without_layout_uses_each_roles_letter_spacing(binary):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity
    from test_subtitle_skia_resolved import ir_for

    track, style = role_title()
    title = replace(style.title_overlays[0], letter_spacing_px=6)
    base = replace(style, title_overlays=[title])
    role = replace(base.custom_style_schemes['accent'], letter_spacing_px=-11)
    spaced = replace(base, custom_style_schemes={'accent': role})
    origin_steps = []
    for look in (base, spaced):
        source = ir_for(binary, (track, look))['skia_titles'][0]['source']
        cells = source['skia_layout']['lines'][0]['cells']
        origin_steps.append(np.diff([cell['origin_x'] for cell in cells]))
    # The title's retained role has zero default spacing and the K cell has room to contract.
    assert origin_steps[1] - origin_steps[0] == pytest.approx([0, -11, 0])
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=spaced, case_id='title_role_spacing'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


def test_title_roles_resolve_latin_fonts_independently(binary):
    from types import SimpleNamespace
    from PyQt6.QtGui import QFontDatabase
    from krok_helper.subtitle_render.engine.render.render_ir import title_to_ir
    from krok_helper.subtitle_render.engine.render.skia_title_ir import title_style
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    if 'Courier New' not in QFontDatabase.families():
        pytest.skip('Courier New is required to distinguish the Latin font slots')
    track, style = role_title()
    title = style.title_overlays[0]
    with_latin = replace(style, title_overlays=[replace(title, font_family_latin='Courier New')])
    selected = title_style(title_to_ir(track, with_latin))
    assert selected.font_family_latin == 'Courier New'
    assert selected.custom_style_schemes['accent'].font_family_latin == 'Arial'
    inherited_style = replace(style, font_family_latin='Courier New')
    independent = title_style(title_to_ir(track, inherited_style))
    assert independent.font_family_latin is None
    assert independent.custom_style_schemes['accent'].font_family_latin == 'Courier New'
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=with_latin, case_id='title_role_latin_slots'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=inherited_style, case_id='title_source_latin_slot'),
        (400, 500, 900, 1400))


@pytest.mark.parametrize('decoration', ['shadow', 'glow'])
def test_title_role_decoration_matches_gpu_raster(binary, decoration):
    from types import SimpleNamespace
    from skia_reference import render_raster_reference
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, base = role_title(outlined=True)
    accent = base.custom_style_schemes['accent']
    palette = accent.karaoke_colors
    state = replace(palette.after, shadow=PaintFill(color='#D03D49DF'))
    scheme = replace(accent, decoration_kind=decoration, glow_radius_px=7,
                     glow_before_radius_px=7, glow_after_radius_px=7, shadow_offset_x=-9, shadow_offset_y=11,
                     karaoke_colors=replace(palette, before=state, after=state))
    style = replace(base, custom_style_schemes={'accent': scheme})
    times = (299, 400, 500, 900, 1000, 1400, 1750, 1801)
    refs = []
    for look in (style, base):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track, realization_enabled=False)
        refs.append(raw)
    assert any(a != b for a, b in zip(*refs, strict=True))
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id=f'title_role_{decoration}'), times)


def test_title_textured_shadows_match_gpu_raster(binary, tmp_path):
    from types import SimpleNamespace
    from skia_reference import render_raster_reference
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity
    from test_subtitle_skia_image_fills import image_paint, pattern, write_png

    track, base = role_title(outlined=True)
    tile = write_png(tmp_path / 'title-shadow.png', pattern('transparent'))
    title, = base.title_overlays
    title = replace(title, decoration_kind='shadow', shadow=image_paint(tile, 112),
                    shadow_offset_x=10, shadow_offset_y=7)
    accent = base.custom_style_schemes['accent']
    palette = accent.karaoke_colors
    gradient = PaintFill(mode='gradient_horizontal', start_color='#D03D49DF', end_color='#A0FAA62C')
    state = replace(palette.after, shadow=gradient)
    accent = replace(accent, decoration_kind='shadow', shadow_offset_x=-9, shadow_offset_y=11,
                     karaoke_colors=replace(palette, before=state, after=state))
    style = replace(base, title_overlays=[title], custom_style_schemes={'accent': accent})
    solid = replace(state, shadow=PaintFill(color='#FFAB3070'))
    controls = (
        replace(style, title_overlays=[replace(title, shadow=PaintFill(color='#FF2932BB'))]),
        replace(style, custom_style_schemes={'accent': replace(
            accent, karaoke_colors=replace(palette, before=solid, after=solid))}),
    )
    times = (299, 400, 500, 900, 1000, 1400, 1750, 1801)
    refs = []
    for look in (style, *controls):
        with SkiaRasterReference() as process:
            _, raw = render_raster_reference(process, look, times, force_warp=False, track=track, realization_enabled=False)
        refs.append(raw)
    assert all(any(a != b for a, b in zip(refs[0], control, strict=True)) for control in refs[1:])
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id='title_textured_shadows'), times)


def painted_title(tmp_path, mode):
    from test_subtitle_skia_image_fills import pattern, write_png

    track, style = sample()
    track = replace(track, meta=replace(track.meta, offset_ms=5000))
    if mode == 'image':
        texture = write_png(tmp_path / 'title-texture.png', pattern('transparent'))
        fill = PaintFill(mode='image', image_path=str(texture), color='#483CE1', image_scale_pct=135)
    else:
        fill = PaintFill(mode=mode, start_color='#F83408', end_color='#08A3F8')
    title = replace(solid_title(style), text_template='Skia\nRenderer', anchor='center', fill=fill)
    return track, replace(style, title_overlays=[title], custom_style_schemes={})


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('mode', ['gradient_horizontal', 'image'])
def test_title_paints_keep_each_row_domain_and_replay(binary, tmp_path, target, mode):
    from test_subtitle_skia_resolved import ir_for

    track, style = painted_title(tmp_path, mode)
    ir = ir_for(binary, (track, style))
    source = ir['skia_titles'][0]['source']
    assert ('p06_image_fill' if mode == 'image' else 'p06_body_gradient') in source['required_features']
    if mode != 'image':
        first, second = [row['body_gradient_bounds'] for row in source['skia_layout']['lines']]
        assert first[2] - first[0] < second[2] - second[0] and first[3] < second[1]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, width=640, height=360, fps=60)
        frames, _ = collect(process, [400, 500, 1400, 1000, 500])
    assert 0 < frames[0][..., 3].sum() < frames[1][..., 3].sum()
    assert not frames[3].any() and np.array_equal(frames[1], frames[2]) and np.array_equal(frames[1], frames[4])


@pytest.mark.parametrize('mode', ['gradient_horizontal', 'gradient_vertical', 'image'])
def test_title_paints_match_gpu_raster(binary, tmp_path, mode):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = painted_title(tmp_path, mode)
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id=f'title_paint_{mode}'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


def painted_role_title(tmp_path):
    from test_subtitle_skia_image_fills import pattern, write_png

    track, style = role_title(outlined=True)
    title = style.title_overlays[0]
    texture = write_png(tmp_path / 'title-role-texture.png', pattern('transparent'))
    gradient = PaintFill(mode='gradient_horizontal', start_color='#F83408', end_color='#08A3F8')
    image = PaintFill(mode='image', image_path=str(texture), color='#483CE1', image_scale_pct=135)
    accent = style.custom_style_schemes['accent']
    paint = accent.karaoke_colors.before
    colors = KaraokeColors(before=replace(paint, text=gradient), after=replace(paint, text=gradient))
    image_colors = KaraokeColors(before=replace(paint, text=image), after=replace(paint, text=image))
    schemes = {'accent': replace(accent, karaoke_colors=colors),
               'image': replace(accent, font_size_px=96, latin_font_size_px=96, karaoke_colors=image_colors)}
    return track, replace(style, title_overlays=[replace(title, char_role_labels=[
        [None, 'accent', 'image', 'accent'], ['image']
    ])], custom_style_schemes=schemes)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_title_role_paints_use_independent_layers(binary, tmp_path, target):
    from test_subtitle_skia_resolved import ir_for

    track, style = painted_role_title(tmp_path)
    ir = ir_for(binary, (track, style))
    assert {'p06_role_body_paints', 'p08_title_role_outlines'} <= set(ir['skia_titles'][0]['source']['required_features'])
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, width=640, height=360, fps=60)
        frames, _ = collect(process, [400, 500, 1800, 500])
    assert 0 < frames[0][..., 3].sum() < frames[1][..., 3].sum()
    assert np.array_equal(frames[1], frames[2]) and np.array_equal(frames[1], frames[3])
    colors = frames[1][frames[1][..., 3] == 255, :3]
    assert np.unique(colors, axis=0).shape[0] > 60


def test_title_role_paints_match_gpu_raster(binary, tmp_path):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = painted_role_title(tmp_path)
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id='title_role_paints'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


def vector_guide_title():
    track, style = sample()
    track = replace(track, meta=replace(track.meta, offset_ms=5000))
    triangle = GuideSymbol(path_commands=(('M', 10, -110), ('L', 490, -750), ('L', 770, -110), ('Z',)),
                           advance_width=900, count=2, duration_ms=500)
    title = replace(solid_title(style), text_template='Skia', anchor='top_right',
                    guide_symbols={0: triangle}, inline_guide_symbols={(0, 2): triangle})
    return track, replace(style, title_overlays=[title], custom_style_schemes={})


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_title_vector_guides_use_prefix_count_and_fixed_frame(binary, target):
    from test_subtitle_skia_resolved import ir_for

    track, style = vector_guide_title()
    source = ir_for(binary, (track, style))['skia_titles'][0]['source']
    assert 'p05_vector_guides' in source['required_features']
    line = source['skia_layout']['lines'][0]['cells']
    assert [index for index, cell in enumerate(line) if cell['metrics'].get('vector_glyph_id')] == [0, 1, 4]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, width=640, height=360, fps=60)
        frames, _ = collect(process, [500, 1600, 1400, 1000, 500])
    assert frames[0].any() and not frames[3].any()
    assert all(np.array_equal(frames[0], frames[i]) for i in (1, 2, 4))


def test_title_guides_ignore_paints_from_inactive_layers(binary):
    track, style = vector_guide_title()
    unused = PaintFill(mode='gradient_vertical', start_color='#FF00FF', end_color='#73FD1F')
    title = replace(style.title_overlays[0], stroke=unused, stroke2=unused, shadow=unused)
    decorated = replace(style, title_overlays=[title])
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        times = [400, 500, 1700]
        process.configure(track, style, width=640, height=360, fps=60)
        expected, _ = collect(process, times)
        process.configure(track, decorated, width=640, height=360, fps=60)
        actual, _ = collect(process, times, generation=2)
    assert all(frame.any() for frame in expected)
    assert np.array_equal(expected, actual)


@pytest.mark.parametrize('outlined', [False, True])
def test_title_vector_guides_match_gpu_raster(binary, outlined):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = vector_guide_title()
    if outlined:
        title = replace(style.title_overlays[0], stroke_width_px=8, stroke2_width_px=5,
                        stroke=PaintFill(color='#8D1E89'), stroke2=PaintFill(color='#682014'))
        style = replace(style, title_overlays=[title])
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id='title_vector_guides'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


def test_title_vector_guides_can_use_role_and_title_paints(binary):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity
    from test_subtitle_skia_resolved import ir_for

    track, style = vector_guide_title()
    title = style.title_overlays[0]
    ramp = PaintFill(mode='gradient_horizontal', start_color='#F83408', end_color='#08A3F8')
    role_paint = KaraokeColorState(text=PaintFill(color='#CC16AD'), stroke=ramp)
    role = SubtitleStyleScheme(font_family=style.font_family, font_size_px=62, stroke_width_px=3,
                               karaoke_colors=KaraokeColors(before=role_paint, after=role_paint))
    first_guide = replace(title.guide_symbols[0], role_labels=('accent', None))
    title = replace(title, fill=ramp, guide_symbols={0: first_guide},
                    char_role_labels=[[None, None, 'accent', None]])
    style = replace(style, title_overlays=[title], custom_style_schemes={'accent': role})
    source = ir_for(binary, (track, style))['skia_titles'][0]['source']
    assert {'p05_vector_guides', 'p06_role_body_paints', 'p08_title_role_outlines'} <= set(source['required_features'])
    chars = source['track']['lines'][0]['chars']
    assert [index for index, cell in enumerate(chars) if cell.get('role_label') == 'accent'] == [0, 4]
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id='title_vector_guide_role_paint'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


@pytest.mark.parametrize('decoration', ['shadow', 'glow'])
def test_title_vector_guides_share_solid_decoration(binary, decoration):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = vector_guide_title()
    title = replace(style.title_overlays[0], decoration_kind=decoration,
                    shadow=PaintFill(color='#D03D49DF'), glow_radius_px=7,
                    shadow_offset_x=-9, shadow_offset_y=11)
    style = replace(style, title_overlays=[title])
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id=f'title_vector_{decoration}'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


@pytest.mark.parametrize('decoration', ['shadow', 'glow'])
def test_title_vector_guides_compose_gradient_with_solid_decoration(binary, decoration):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = vector_guide_title()
    title = replace(style.title_overlays[0], decoration_kind=decoration,
                    fill=PaintFill(mode='gradient_vertical', start_color='#F65232', end_color='#26C9A1'),
                    shadow=PaintFill(color='#BB204CAA'), shadow_offset_x=9, shadow_offset_y=12,
                    glow_radius_px=7)
    style = replace(style, title_overlays=[title])
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id=f'title_gradient_vector_{decoration}'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


def bitmap_guide_title(tmp_path, inline=False):
    from test_subtitle_skia_image_fills import write_png

    track, style = sample()
    track = replace(track, meta=replace(track.meta, offset_ms=5000))
    pixels = np.zeros((27, 35, 4), dtype=np.uint8)
    pixels[3:-3, 3:-3] = [225, 75, 31, 255]
    before = write_png(tmp_path / 'title-before.png', pixels)
    pixels[3:-3, 3:-3] = [56, 245, 85, 255]
    after = write_png(tmp_path / 'title-after.png', pixels)
    guide = GuideSymbol(kind='bitmap', bitmap_before_path=str(before), bitmap_after_path=str(after),
                        count=2, bitmap_fix_size=True, bitmap_margin_left_px=4,
                        bitmap_margin_right_px=7, bitmap_margin_bottom_px=5)
    title = replace(solid_title(style), text_template='Skia',
                    guide_symbols={0: replace(guide, count=1)} if inline else {0: guide},
                    inline_guide_symbols={(0, 2): guide} if inline else {})
    return track, replace(style, title_overlays=[title], custom_style_schemes={})


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('inline', [False, True], ids=['prefix', 'inline'])
def test_title_bitmap_guides_use_before_image_at_every_time(binary, tmp_path, target, inline):
    track, style = bitmap_guide_title(tmp_path, inline)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, width=640, height=360, fps=60)
        frames, _ = collect(process, [400, 500, 1800, 500, 1000])
    assert not frames[4].any()
    assert np.array_equal(frames[1], frames[2]) and np.array_equal(frames[1], frames[3])
    colors = frames[1][frames[1][..., 3] == 255, :3]
    assert np.count_nonzero(np.all(colors == [225, 75, 31], axis=1)) > 900
    assert not np.any(np.all(colors == [56, 245, 85], axis=1))
    assert frames[0][..., 3].sum() < frames[1][..., 3].sum()
    if inline:
        orange = np.all(frames[1][..., :3] == [225, 75, 31], axis=-1).any(axis=0)
        blue = np.all(frames[1][..., :3] == [97, 190, 248], axis=-1).any(axis=0)
        assert np.any(blue[np.flatnonzero(orange).min():np.flatnonzero(orange).max()])


@pytest.mark.parametrize('inline,outlined', [(False, False), (True, False), (True, True)],
                         ids=['prefix', 'inline', 'inline_with_text_outlines'])
def test_title_bitmap_guides_match_gpu_raster(binary, tmp_path, inline, outlined):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = bitmap_guide_title(tmp_path, inline)
    if outlined:
        title = replace(style.title_overlays[0], stroke_width_px=8, stroke2_width_px=5,
                        stroke=PaintFill(color='#8D1E89'), stroke2=PaintFill(color='#682014'))
        style = replace(style, title_overlays=[title])
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id=f'title_bitmap_guides_{inline}'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


def test_title_bitmap_guides_use_role_geometry(binary, tmp_path):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity
    from test_subtitle_skia_resolved import ir_for

    track, style = bitmap_guide_title(tmp_path, inline=True)
    title = style.title_overlays[0]
    guide = replace(title.guide_symbols[0], bitmap_fix_size=False, bitmap_zoom_percent=75,
                    bitmap_no_decor=True)
    role_paint = KaraokeColorState(text=PaintFill(color='#CC16AD'))
    role = SubtitleStyleScheme(font_family=style.font_family, font_size_px=68,
                               karaoke_colors=KaraokeColors(before=role_paint, after=role_paint))
    title = replace(title, guide_symbols={0: replace(guide, role_labels=('accent',))},
                    inline_guide_symbols={(0, 2): guide}, char_role_labels=[[None, 'accent', None, None]])
    style = replace(style, title_overlays=[title], custom_style_schemes={'accent': role})
    source = ir_for(binary, (track, style))['skia_titles'][0]['source']
    cells = source['skia_layout']['lines'][0]['cells']
    assert source['track']['lines'][0]['chars'][0]['role_label'] == 'accent'
    assert cells[0]['metrics']['advance'] < cells[3]['metrics']['advance']
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id='title_bitmap_guide_role'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


@pytest.mark.parametrize('decoration', ['shadow', 'glow'])
def test_title_bitmap_guides_use_per_image_decoration(binary, tmp_path, decoration):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = bitmap_guide_title(tmp_path, inline=True)
    title = style.title_overlays[0]
    inline = replace(title.inline_guide_symbols[(0, 2)], bitmap_no_decor=True)
    title = replace(title, decoration_kind=decoration, shadow=PaintFill(color='#E0F51456'),
                    fill=PaintFill(mode='gradient_vertical', start_color='#E4481A', end_color='#209EEB'),
                    shadow_offset_x=-10, shadow_offset_y=12, glow_radius_px=7,
                    inline_guide_symbols={(0, 2): inline})
    style = replace(style, title_overlays=[title])
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id=f'title_bitmap_{decoration}'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


def test_title_bitmap_guides_preserve_text_gradient_domains(binary, tmp_path):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity
    from test_subtitle_skia_resolved import ir_for

    track, style = bitmap_guide_title(tmp_path, inline=True)
    title = style.title_overlays[0]
    prefix = replace(title.guide_symbols[0], bitmap_margin_bottom_px=58)
    title = replace(title, guide_symbols={0: prefix}, stroke_width_px=4,
                    fill=PaintFill(mode='gradient_horizontal', start_color='#E4481A', end_color='#209EEB'),
                    stroke=PaintFill(mode='gradient_vertical', start_color='#002140', end_color='#CA14A2'))
    style = replace(style, title_overlays=[title])
    source = ir_for(binary, (track, style))['skia_titles'][0]['source']
    line, = source['skia_layout']['lines']
    avatar = line['cells'][0]
    left, top, _, _ = avatar['metrics']['ink']
    assert line['body_gradient_bounds'][0] == avatar['origin_x'] + left
    assert line['body_gradient_bounds'][1] > avatar['baseline_y'] + top
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id='title_bitmap_text_paints'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


def test_title_bitmap_guides_share_only_their_roles_horizontal_paint_span(binary, tmp_path):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity
    from test_subtitle_skia_resolved import ir_for

    track, style = bitmap_guide_title(tmp_path, inline=True)
    title = style.title_overlays[0]
    fill = PaintFill(mode='gradient_horizontal', start_color='#C63405', end_color='#09AD15')
    stroke = PaintFill(mode='gradient_vertical', start_color='#4920A0', end_color='#FCEC29')
    paints = KaraokeColorState(text=fill, stroke=stroke)
    role = SubtitleStyleScheme(font_family=style.font_family, font_size_px=67, stroke_width_px=3,
                               karaoke_colors=KaraokeColors(before=paints, after=paints))
    prefix = replace(title.guide_symbols[0], role_labels=('accent',), bitmap_margin_bottom_px=48)
    title = replace(title, guide_symbols={0: prefix}, char_role_labels=[[None, 'accent', None, None]])
    style = replace(style, title_overlays=[title], custom_style_schemes={'accent': role})
    source = ir_for(binary, (track, style))['skia_titles'][0]['source']
    assert {'p08_bitmap_guides', 'p06_role_body_paints', 'p06_role_outline_paints'} <= set(source['required_features'])
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id='title_bitmap_role_paints'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


@pytest.mark.parametrize('decoration', ['shadow', 'glow'])
def test_title_bitmap_guides_inherit_their_own_solid_role_decoration(binary, tmp_path, decoration):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = bitmap_guide_title(tmp_path, inline=True)
    title = style.title_overlays[0]
    state = KaraokeColorState(text=PaintFill(color='#21E8B3'), shadow=PaintFill(color='#E0F51456'))
    role = SubtitleStyleScheme(font_family=style.font_family, font_size_px=76, decoration_kind=decoration,
                               shadow_offset_x=-10, shadow_offset_y=12, glow_before_radius_px=7,
                               karaoke_colors=KaraokeColors(before=state, after=state))
    prefix = replace(title.guide_symbols[0], role_labels=('accent',))
    inline = replace(title.inline_guide_symbols[(0, 2)], bitmap_no_decor=True)
    title = replace(title, guide_symbols={0: prefix}, inline_guide_symbols={(0, 2): inline},
                    char_role_labels=[[None, 'accent', 'accent', None]])
    style = replace(style, title_overlays=[title], custom_style_schemes={'accent': role})
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id=f'title_bitmap_role_{decoration}'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


def mixed_guide_title(tmp_path):
    track, style = bitmap_guide_title(tmp_path)
    _, vector = vector_guide_title()
    title = replace(style.title_overlays[0], inline_guide_symbols=vector.title_overlays[0].inline_guide_symbols)
    return track, replace(style, title_overlays=[title])


def animated_guide_title(tmp_path, long_loop=False):
    from test_subtitle_skia_line_motion import animated_alpha_band

    track, style = bitmap_guide_title(tmp_path, inline=True)
    title = style.title_overlays[0]
    before = animated_alpha_band(tmp_path)
    if long_loop:
        path = Path(before)
        gif = path.read_bytes()
        control = bytes.fromhex('21 F9 04')
        first = gif.index(control)
        second = gif.index(control, first + len(control))
        path.write_bytes(gif[:first] + gif[first:-1] * 30 + gif[first:second] + gif[-1:])
        title = replace(title, custom_windows=[TitleTimeWindow(300, 9000, 0, 0)])
    def animate(guide):
        return replace(guide, bitmap_before_path=before, bitmap_fix_size=False, bitmap_zoom_percent=65)
    title = replace(title, guide_symbols={0: animate(title.guide_symbols[0])},
                    inline_guide_symbols={(0, 2): animate(title.inline_guide_symbols[0, 2])})
    return track, replace(style, title_overlays=[title], timing_offset_ms=200)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_animated_title_guides_follow_media_time_and_seek(binary, tmp_path, target):
    from test_subtitle_skia_resolved import ir_for

    track, style = animated_guide_title(tmp_path)
    ir = ir_for(binary, (track, style), roll_shift_ms=340)
    source = ir['skia_titles'][0]['source']
    assert 'p08_animated_title_guides' in source['required_features']
    forged = copy.deepcopy(ir)
    forged['skia_titles'][0]['source']['required_features'].remove('p08_animated_title_guides')
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process._send({'cmd': 'configure', 'ir': ir})
        process._expect_ok(process._read_until_event('configured'))
        frames, _ = collect(process, [499, 500, 599, 600, 750, 1000, 1500, 1600, 500])
        process._send({'cmd': 'configure', 'ir': forged})  # A missing declaration no longer refuses the scene.
        process._expect_ok(process._read_until_event('configured'))
        replay, _ = collect(process, [600], generation=2)
    assert all(np.array_equal(frames[1], frames[i]) for i in (2, 4, 6, 8))
    assert np.array_equal(frames[3], frames[7]) and np.array_equal(frames[3], replay[0])
    assert not frames[5].any()
    assert np.count_nonzero(frames[1][..., 3] != frames[3][..., 3]) > 100


@pytest.mark.parametrize('long_loop', [False, True], ids=['short', 'over_60_frames'])
def test_animated_title_guides_match_gpu_raster(binary, tmp_path, long_loop):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = animated_guide_title(tmp_path, long_loop)
    times = ((7499, 7500, 7599, 7600, 7749, 7750, 7600) if long_loop
             else (299, 349, 399, 400, 499, 500, 599, 600, 750, 900, 1000, 1500, 1600))
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id=f'animated_title_guides_{long_loop}'), times)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_mixed_title_guides_share_a_static_layout(binary, tmp_path, target):
    from test_subtitle_skia_resolved import ir_for

    track, style = mixed_guide_title(tmp_path)
    source = ir_for(binary, (track, style))['skia_titles'][0]['source']
    assert {'p05_vector_guides', 'p08_bitmap_guides'} <= set(source['required_features'])
    cells = source['skia_layout']['lines'][0]['cells']
    assert sum(bool(cell['metrics'].get('vector_glyph_id')) for cell in cells) == 1
    assert sum(bool(cell['metrics'].get('bitmap_guide')) for cell in cells) == 2
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, width=640, height=360, fps=60)
        frames, _ = collect(process, [500, 1500, 1000])
    assert frames[0].any() and np.array_equal(frames[0], frames[1]) and not frames[2].any()


def test_mixed_title_guides_match_gpu_raster(binary, tmp_path):
    from types import SimpleNamespace
    from test_subtitle_skia_character_fade import assert_ruby_transition_gpu_parity

    track, style = mixed_guide_title(tmp_path)
    assert_ruby_transition_gpu_parity(
        binary, SimpleNamespace(track=track, style=style, case_id='mixed_title_guides'),
        (299, 400, 500, 900, 1000, 1400, 1800, 1801))


@pytest.fixture
def supported_project(tmp_path):
    from krok_helper.subtitle_render.domain.models import style_to_dict
    from krok_helper.subtitle_render.project.controller import SubtitleProjectController
    from krok_helper.subtitle_render.project.load import ProjectLoadPlan, apply_track_project_data
    from krok_helper.subtitle_render.project.store import project_payload, save_render_project
    from krok_helper.subtitle_render.sources.loader import SubtitleSourceLoader
    lrc = tmp_path / "P04.lrc"
    lrc.write_text("".join(f"[00:00:{20 + i * 10:02}]" + c for i, c in enumerate("Skia P04")) + "[00:01:20]\n", encoding="utf-8")
    path = tmp_path / "P04.yurika"
    payload = project_payload(subtitle_path=lrc, video_path=None, audio_path=None,
                              style=style_to_dict(sample()[1]), screen={"width": 640, "height": 360, "fps": 60},
                              selected_scheme_key="", output={}, background={"kind": "solid", "color": "#183048"})
    save_render_project(path, payload)
    loaded = SubtitleProjectController.open(path)
    assert not loaded.missing_resources
    plan = ProjectLoadPlan.from_data(loaded.data)
    track = SubtitleSourceLoader.load_file(plan.subtitle_path)
    apply_track_project_data(track, plan.style, plan.source_data)
    return track, plan.style


@pytest.fixture
def binary(monkeypatch):
    path = os.environ.get("KROK_TEST_SKIA_SIDECAR")
    if not path:
        pytest.skip("Set KROK_TEST_SKIA_SIDECAR to the P04 executable")
    assert Path(path).is_file()
    monkeypatch.setenv("KROK_SUBTITLE_SKIA_RENDERER", path)
    return path


def selection(target="gpu", fallback="none"):
    return SkiaSelection(target, fallback, os.environ.get("KROK_SUBTITLE_SKIA_REQUIRE_HARDWARE", "1") != "0")


def collect(process, times, generation=1, pixel_format="rgba8888", *, threads=1):
    process._send({"cmd": "render_range", "t_ms": times, "generation": generation, "threads": threads,
                   "ring_slots": len(times), "shm_key": "krok-p04-test-" + uuid.uuid4().hex,
                   "pixel_format": pixel_format})
    process._expect_ok(process._read_until_event("range_started"))
    frames = []
    events = []
    while True:
        event = process.read_event()
        assert event["ok"], event
        if event.get("generation") != generation:
            continue
        if event["event"] == "frame_ready":
            with SharedFrameRingReader.from_event(event) as reader:
                slot = reader.read_frame(event)
                frames.append(np.frombuffer(slot.payload, np.uint8).reshape(slot.height, slot.stride // 4, 4)[:, :slot.width].copy())
                stale = dict(event, generation=generation + 1)
                with pytest.raises(NativeRendererError):
                    reader.read_frame(stale)
            events.append(event)
        elif event["event"] == "range_done":
            return frames, events


@pytest.mark.parametrize("target", ["raster", "gpu"])
def test_hidden_line_preserves_other_lane_pixels_and_leaves_no_residue(binary, target):
    from test_subtitle_skia_resolved import ir_for

    track, style = sample()
    style = replace(style, dual_line_layout=True, line_y_position="center",
                    line_gap_px=85, line_alignments=["center", "center"])
    track.lines = [
        TimingLine(chars=[TimingChar(text, start)], end_ms=start + 500,
                   display_start_override_ms=0, display_end_override_ms=2000)
        for text, start in (("A", 300), ("B", 1000))
    ]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        def render(generation):
            process.configure(track, style, width=640, height=360, fps=60)
            return collect(process, [200, 550, 1350], generation=generation)[0]

        before = render(1)
        layout = ir_for(binary, (track, style))['skia_layout']['lines']
        track.lines[0].hidden = True
        after = render(2)
        updated = ir_for(binary, (track, style))['skia_layout']['lines']
        assert updated == [dict(layout[0], hidden=True), layout[1]]
        for full, partial in zip(before, after):
            assert full[:180, :, 3].any() and full[180:, :, 3].any()
            assert not partial[:180, :, 3].any()
            np.testing.assert_array_equal(partial[180:], full[180:])
        track.lines[1].hidden = True
        assert not np.any(render(3))
        track.lines[0].hidden = track.lines[1].hidden = False
        np.testing.assert_array_equal(render(4), before)


def test_selection_gpu_off_means_skia_raster(monkeypatch):
    monkeypatch.setenv("KROK_SUBTITLE_SKIA_TARGET", "gpu")
    assert SkiaSelection.from_environment(gpu_enabled=False).target == "raster"
    with pytest.raises(ValueError):
        SkiaSelection("qpainter")


@pytest.mark.parametrize("ready", [{}, {"skia_protocol": 0}, {"skia_protocol": "1"}, {"backend": "d2d"}])
def test_sidecar_with_another_protocol_is_rejected_before_selection_or_measurement(binary, monkeypatch, ready):
    """One protocol version replaces per-capability negotiation; the sidecar
    and the IR builder ship from one source tree."""
    from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsProcess
    from krok_helper.subtitle_render.native.skia_process import SKIA_PROTOCOL

    process = SkiaRendererProcess(binary, selection=selection("raster"))
    try:
        actual = SidecarProcess.start(process)
    finally:
        process.abort(reason="protocol handshake fixture")
    assert actual["skia_protocol"] == SKIA_PROTOCOL and actual["backend"] == "skia"
    assert "profiles" not in actual
    forged = {**actual, **ready} if ready else {k: v for k, v in actual.items() if k != "skia_protocol"}
    sent = []
    monkeypatch.setattr(SidecarProcess, "start", lambda self: forged)
    monkeypatch.setattr(SidecarProcess, "abort", lambda *a, **k: None)
    monkeypatch.setattr(SidecarProcess, "_send", lambda self, payload: sent.append(payload))
    for cls in (SkiaTextMetricsProcess, SkiaRendererProcess):
        with pytest.raises(NativeRendererError, match="协议版本"):
            cls(binary).start()
    assert not sent


def test_measurement_request_with_another_protocol_is_rejected(binary):
    from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsProcess

    with SkiaTextMetricsProcess(binary) as process:
        process._send({"cmd": "measure_text", "skia_protocol": 0, "fonts": {}, "runs": []})
        with pytest.raises(NativeRendererError, match="协议版本"):
            process._expect_ok(process._read_until_event("text_measured"))


@pytest.mark.parametrize(("key", "value", "label"), [
    ("scanline_blend_mode", "future_blend", "扫字线混合方式"),
    ("scanline_shape", "future_shape", "扫字线形态"),
    ("post_filters", [{"kind": "future_filter", "trigger": "always"}], "画面滤镜"),
])
def test_unknown_enum_value_asks_for_a_rebuild_instead_of_degrading(binary, monkeypatch, key, value, label):
    """New enum values do not bump SKIA_PROTOCOL: an outdated sidecar must reject
    them by name rather than silently draw another effect, and the client must not
    treat that as an unsupported scene to omit elements from."""
    from krok_helper.subtitle_render.native.skia_backend import SkiaSidecarOutdatedError, is_scene_rejection

    track, style = sample()
    original_send = SkiaRendererProcess._send

    def send(self, payload):
        if payload.get("cmd") == "configure":
            payload = {**payload, "ir": {**payload["ir"], "style": {**payload["ir"]["style"], key: value}}}
        return original_send(self, payload)

    monkeypatch.setattr(SkiaRendererProcess, "_send", send)
    with SkiaRendererProcess(binary, selection=selection("raster")) as process:
        with pytest.raises(SkiaSidecarOutdatedError, match=f"不认识{label}.*重新构建") as raised:
            process.configure(track, style, width=320, height=180, fps=60, duration_ms=1600)
    assert not is_scene_rejection(raised.value)


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_product_ir_ring_wipe_seek_and_transparency(binary, target):
    track, style = sample()
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        assert process.skia_info["execution_target"] == target
        configured = process.configure(track, style, width=641, height=360, fps=60, duration_ms=1600)
        assert configured["backend_info"]["profile"] == "p05_resolved_horizontal"
        frames, events = collect(process, [100, 550, 1250, 550])
        assert all(f.shape == (360, 641, 4) for f in frames)
        assert np.array_equal(frames[1], frames[3]), "random seek must be deterministic"
        assert not np.array_equal(frames[0], frames[1])
        assert not np.array_equal(frames[1], frames[2])
        assert frames[1][:50, :, 3].max() == 0
        assert frames[1][..., 3].max() > 200
        assert all(e["origin"] == "top_left" and e["alpha_type"] == "straight" and e["stride"] == 641 * 4 for e in events)


def test_same_ir_gpu_and_skia_raster(binary):
    track, style = sample()
    output = []
    for target in ("gpu", "raster"):
        with SkiaRendererProcess(binary, selection=selection(target)) as process:
            process.configure(track, style, width=640, height=360, fps=60, duration_ms=1600)
            frames, _ = collect(process, [550, 1250])
            output.append(np.stack(frames).astype(float))
    # Compare premultiplied colors: RGB under alpha=0 is not visible evidence.
    for pixels in output:
        pixels[..., :3] *= pixels[..., 3:] / 255
    delta = np.abs(output[0] - output[1])
    assert delta.mean() < 0.15
    assert np.mean(np.max(delta, axis=-1) > 16) < 0.003


@pytest.mark.parametrize("decorated", [False, True])
@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_pipelined_range_matches_synchronous_frames(binary, target, decorated, tmp_path):
    """Export ranges overlap recording with the previous transfer and skip
    frames that only clear; every frame must equal the synchronous readback.
    Unchanged halos reuse their blurred passes, so a repeated or waiting
    line must equal the same frame drawn with an empty cache."""
    _, style = sample()
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar(c, 4000 + i * 100) for i, c in enumerate("Skia P04")],
                                          end_ms=5000)])
    if decorated:
        style = replace(style, stroke_width_px=4, decoration_kind="glow")
    # Empty frames before and after the line interleave with drawn ones;
    # 3500/3600 (waiting) and the repeated 4600 reuse the previous halo.
    times = [0, 3500, 3600, 4250, 4260, 9000, 4600, 4600, 5500, 4250, 11900]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, width=641, height=360, fps=60, duration_ms=12000)
        frames, events = collect(process, times)
        expected = []
        for index, t_ms in enumerate(times):
            path = tmp_path / f"{index}.png"
            # An off-screen line releases its cached halo first.
            process._send({"cmd": "render_frame", "t_ms": 9000})
            process._expect_ok(process._read_until_event("frame_ready"))
            process._send({"cmd": "render_frame", "t_ms": t_ms, "output_path": str(path)})
            process._expect_ok(process._read_until_event("frame_ready"))
            image = QImage(str(path)).convertToFormat(QImage.Format.Format_RGBA8888)
            pointer = image.constBits()
            pointer.setsize(image.sizeInBytes())
            pixels = np.frombuffer(pointer, np.uint8).reshape(image.height(), image.bytesPerLine() // 4, 4)
            expected.append(pixels[:, :image.width()].copy())
    assert [e["t_ms"] for e in events] == times
    for index, (actual, wanted) in enumerate(zip(frames, expected)):
        assert np.array_equal(actual, wanted), f"frame {index} at {times[index]}ms differs"
    assert [int(frame[..., 3].max() > 0) for frame in frames] == [0, 1, 1, 1, 1, 0, 1, 1, 1, 1, 0]
    assert np.array_equal(frames[1], frames[2]) and np.array_equal(frames[3], frames[9])


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_bgra_premultiplied_and_rgba_straight_agree(binary, target):
    from krok_helper.subtitle_render.native.skia_scene import prepare_skia_scene_ir
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(*sample(), width=641, height=360, fps=60, duration_ms=1600)
        ir = prepare_skia_scene_ir(*sample(), width=641, height=360, fps=60, duration_ms=1600, executable=binary)
        ir["style"]["base_color"] = "#80FF8040"
        ir["style"]["fill_color"] = "#400080FF"
        process._send({"cmd": "configure", "ir": ir})
        process._expect_ok(process._read_until_event("configured"))
        rgba, _ = collect(process, [550])
        bgra, events = collect(process, [550], generation=2, pixel_format="bgra8888_premultiplied")
        expected = rgba[0][..., [2, 1, 0, 3]].astype(np.uint16)
        expected[..., :3] = (expected[..., :3] * expected[..., 3:] + 127) // 255
        assert np.array_equal(bgra[0], expected.astype(np.uint8))
        assert 0 < int(rgba[0][..., 3].max()) <= 128
        assert events[0]["alpha_type"] == "premultiplied"


def test_missing_gpu_loader_raster_fallback_is_explicit(binary, monkeypatch, tmp_path):
    if os.sys.platform == "darwin":
        pytest.skip("Vulkan loader failure injection")
    monkeypatch.setenv("KROK_SKIA_VULKAN_LIBRARY", str(tmp_path / "missing-vulkan"))
    with pytest.raises(NativeRendererError, match="Vulkan loader"):
        with SkiaRendererProcess(binary, selection=selection("gpu", "none")):
            pass
    with SkiaRendererProcess(binary, selection=selection("gpu", "raster")) as process:
        assert process.skia_info["execution_target"] == "raster"
        assert not process.skia_info["hardware"]
        assert "Vulkan loader" in process.skia_info["fallback_reason"]
        process.configure(*sample(), width=640, height=360, fps=60, duration_ms=1600)
        frames, _ = collect(process, [550])
        assert frames[0][..., 3].max() > 0


def test_cpu_only_sidecar_rejects_gpu_and_reports_raster_fallback(binary, monkeypatch, tmp_path):
    directory = Path(binary).parent
    cpu = directory.parent / (directory.name.rsplit("-", 1)[0] + "-raster") / Path(binary).name
    if not cpu.is_file():
        pytest.skip("Build --cpu-only --qt-root to verify the CPU-only executable")
    monkeypatch.setenv("KROK_SKIA_VULKAN_LIBRARY", str(tmp_path / "absent"))
    with SkiaRendererProcess(cpu, selection=selection("raster")) as process:
        assert process.skia_info["execution_target"] == "raster"
        process.configure(*sample(), width=640, height=360, fps=60, duration_ms=1600)
        frames, _ = collect(process, [550])
        assert frames[0][..., 3].max() > 0
    with pytest.raises(NativeRendererError, match="GPU"):
        with SkiaRendererProcess(cpu, selection=selection("gpu")):
            pass
    with SkiaRendererProcess(cpu, selection=selection("gpu", "raster")) as process:
        assert process.skia_info["execution_target"] == "raster"
        assert process.skia_info["fallback_reason"]


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_full_hd_shared_frame_does_not_depend_on_legacy_sysv_size_limit(binary, target):
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(*sample(), width=1920, height=1080, fps=60, duration_ms=1600)
        frames, events = collect(process, [550])
        assert frames[0].shape == (1080, 1920, 4)
        assert frames[0][..., 3].max() > 0
        if os.name != "nt":
            assert events[0]["shm_key"].startswith("posix:")


def test_unicode_font_resource_path(binary, tmp_path):
    from krok_helper.subtitle_render.native.skia_scene import prepare_skia_scene_ir
    with SkiaRendererProcess(binary, selection=selection("raster")) as process:
        process.configure(*sample(), width=640, height=360, fps=60, duration_ms=1600)
        ir = prepare_skia_scene_ir(*sample(), width=640, height=360, fps=60, duration_ms=1600, executable=binary)
        font = tmp_path / "字幕-font-🎵.otf"
        shutil.copy2(ir["style"]["font_resolved"]["resource_path"], font)
        for slot in ("font_resolved", "latin_font_resolved"):
            ir["style"][slot]["resource_path"] = str(font)
        layout_fonts = ir["skia_layout"]["fonts"].values()
        assert {Path(entry["path"]).read_bytes() for entry in layout_fonts} == {font.read_bytes()}
        for entry in layout_fonts:
            entry["path"] = str(font)
        process._send({"cmd": "configure", "ir": ir})
        process._expect_ok(process._read_until_event("configured"))
        frames, _ = collect(process, [550])
        assert frames[0][..., 3].max() > 0


@pytest.mark.parametrize("mutation", ["schema", "dimensions", "effect", "text", "font", "missing_guide", "bitmap_guide"])
def test_unsupported_ir_fails_without_replacing_live_scene(binary, mutation):
    from krok_helper.subtitle_render.native.skia_scene import prepare_skia_scene_ir
    track, style = sample()
    with SkiaRendererProcess(binary, selection=selection("raster")) as process:
        process.configure(track, style, width=640, height=360, fps=60, duration_ms=1600)
        before, _ = collect(process, [550])
        ir = prepare_skia_scene_ir(track, style, width=640, height=360, fps=60, duration_ms=1600, executable=binary)
        ir = copy.deepcopy(ir)
        if mutation == "schema": ir["schema"] = 999
        elif mutation == "dimensions": ir["screen"]["width"] = "640"
        elif mutation == "effect": ir["style"]["stroke_width_px"] = 7
        elif mutation == "text": ir["track"]["lines"][0]["chars"][0]["text"] = "字"
        elif mutation == "font":
            for font in ir["skia_layout"]["fonts"].values():
                font["path"] = "missing.ttf"
        elif mutation == "missing_guide": ir["track"]["lines"][0]["chars"][0]["vector_glyph_id"] = "unretained-glyph"
        elif mutation == "bitmap_guide":
            ir["track"]["lines"][0]["chars"][0]["bitmap_guide"] = {
                "before_path": "avatar.png", "no_decor": True,
                "margin_right_px": -999, "margin_bottom_px": -80,
            }
        process._send({"cmd": "configure", "ir": ir})
        with pytest.raises(NativeRendererError):
            process._expect_ok(process._read_until_event("configured"))
        after, _ = collect(process, [550], generation=2)
        assert np.array_equal(before[0], after[0])


def test_cancel_and_reconfigure_remain_usable(binary):
    with SkiaRendererProcess(binary, selection=selection()) as process:
        process.configure(*sample(), width=640, height=360, fps=60, duration_ms=1600)
        process.start_render_range(list(range(0, 1200, 10)), generation=1, threads=1,
                                   shm_key="krok-p04-cancel-" + uuid.uuid4().hex, ring_slots=120)
        process.send_cancel_generation(1)
        cancelled = False
        while True:
            event = process.read_event()
            assert event["ok"], event
            if event["event"] == "generation_cancelled": cancelled = True
            elif cancelled and event["event"] == "frame_ready": pytest.fail("frame published after cancel acknowledgement")
            elif event["event"] == "range_done": break
        assert cancelled
        process.configure(*sample(), width=320, height=180, fps=60, duration_ms=1600)
        frames, _ = collect(process, [550], generation=2)
        assert frames[0].shape == (180, 320, 4)




def _reference_yuva420(rgba):
    """BT.709 limited YUVA with coverage-weighted chroma and full-resolution alpha."""
    r, g, b, a = (rgba[..., i].astype(np.int64) for i in range(4))
    y = ((47 * r + 157 * g + 16 * b + 128) >> 8) + 16
    def block_sum(values):
        return values.reshape(r.shape[0] // 2, 2, r.shape[1] // 2, 2).sum(axis=(1, 3))

    divisor = np.maximum(1, 256 * block_sum(a))

    def chroma(cr, cg, cb):
        total = block_sum(a * (cr * r + cg * g + cb * b))
        return 128 + (total + divisor // 2) // divisor

    planes = [y, chroma(-26, -86, 112), chroma(112, -102, -10), a]
    return b"".join(plane.astype(np.uint8).tobytes() for plane in planes)


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_yuva420_range_is_the_exact_conversion_of_rgba(binary, target):
    times = [0, 550, 900]
    track, style = sample()
    style = replace(style, karaoke_colors=KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#80F0141E")),
        after=KaraokeColorState(text=PaintFill(color="#2255EE")),
    ))
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, width=320, height=180, fps=60, duration_ms=1600)
        rgba, _ = collect(process, times, generation=1)
        assert any(frame[..., 3].any() for frame in rgba)
        for workers, generation in ((1, 2), (2, 3)):
            process.start_render_range(times, generation=generation, threads=workers,
                                       shm_key="krok-skia-yuva-" + uuid.uuid4().hex, ring_slots=len(times),
                                       pixel_format="yuva420p")
            planar = []
            while True:
                event = process.read_event()
                assert event["ok"], event
                if event.get("generation") != generation:
                    continue
                if event["event"] == "frame_ready":
                    assert (event["pixel_format"], event["stride"], event["payload_bytes"]) == (
                        "yuva420p", 320, 320 * 180 * 5 // 2)
                    with SharedFrameRingReader.from_event(event) as reader:
                        with reader.borrow_packed_rgba_view(event) as view:
                            planar.append(bytes(view))
                elif event["event"] == "range_done":
                    break
            assert planar == [_reference_yuva420(frame) for frame in rgba]

@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_range_worker_count_follows_downsizing_and_regrowth(binary, target):
    times = [200, 350, 550, 650, 900, 1100]
    track, style = sample()
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, replace(style, decoration_kind="glow"), width=320, height=180, fps=60,
                          duration_ms=1600)
        expected, _ = collect(process, times)
        requests = [(workers, times) for workers in (4, 3, 2, 1, 2, 2, 2, 2, 2, 4)]
        requests.append((4, times[:2]))  # Only two frames remain.
        for generation, (workers, batch) in enumerate(requests, 2):
            frames, events = collect(process, batch, generation, threads=workers)
            assert [e["t_ms"] for e in events] == batch
            assert {e["workers"] for e in events} == {min(workers, len(batch))}
            assert np.array_equal(frames, expected[:len(batch)])


@pytest.mark.parametrize("fmt", ["rgba8888", "yuva420p"])
def test_export_survives_video_pressure_and_restores_queue(binary, monkeypatch, fmt):
    from krok_helper.subtitle_render.engine.export import native_export as export

    track, style = sample()
    ranges = []
    class Process(SkiaRendererProcess):
        def __init__(self, path, **kwargs):
            super().__init__(path, selection=selection(), **kwargs)

        def start_render_range(self, times, **kwargs):
            ranges.append((kwargs["threads"], kwargs["queue_depth"], kwargs["memory_pressure"]))
            return super().start_render_range(times, **kwargs)

    # The video counter never comes back. Recover using the combined RAM budget.
    readings = iter([4096 << 20, 120 << 20, 120 << 20])
    monkeypatch.setattr(export, "video_memory_reader",
                        lambda *_: lambda: next(readings, None))
    monkeypatch.setattr(export, "available_memory_bytes", lambda: 16 * 1024**3)
    # Model a slow encoder without sleeping in the test.
    clock = iter(range(10000))
    from types import SimpleNamespace
    monkeypatch.setattr(export, "time", SimpleNamespace(perf_counter=lambda: next(clock)))
    times = [200, 350, 550, 650, 900, 1100] * 6

    def frames(threads):
        return [(t, bytes(frame)) for t, frame in export.iter_native_rgba_frames_at_times(
            track, style, times, width=320, height=180, fps=60, duration_ms=1600,
            renderer_path=binary, process_factory=Process, threads=threads, chunk_frames=4,
            pixel_format=fmt, reuse_range_mapping=True, verify_frame_identity=True, borrow_rgba=True)]

    actual = frames(2)
    assert ranges[:2] == [(2, 1, False), (2, 2, False)]
    assert ranges[2:4] == [(1, 1, True)] * 2
    assert (1, 2, False) in ranges[4:]
    assert ranges[-1] == (2, 2, False)
    assert actual == frames(1)


def test_queued_range_starts_after_the_running_range(binary):
    keys = ["krok-skia-queued-a-" + uuid.uuid4().hex, "krok-skia-queued-b-" + uuid.uuid4().hex]
    with SkiaRendererProcess(binary, selection=selection()) as process:
        process.configure(*sample(), width=320, height=180, fps=60, duration_ms=1600)
        process.start_render_range([0, 400, 550], generation=1, threads=2, shm_key=keys[0], ring_slots=3)
        queued = process.start_render_range([700, 900], generation=2, threads=2, shm_key=keys[1],
                                            ring_slots=2, queue_depth=2)
        assert queued["event"] == "range_queued" and queued["generation"] == 2
        order = []
        while len([kind for kind, _ in order if kind == "range_done"]) < 2:
            event = process.read_event()
            assert event["ok"], event
            if event["event"] in {"range_started", "frame_ready", "range_done"}:
                order.append((event["event"], event["generation"]))
        frames = [item for item in order if item[0] == "frame_ready"]
        assert [generation for _, generation in frames] == [1, 1, 1, 2, 2]
        # The queued range begins only after the running one reported done.
        assert order.index(("range_done", 1)) < order.index(("range_started", 2)) < order.index(("range_done", 2))


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_saturated_skia_range_keeps_each_borrowed_slot_until_release(binary, target):
    times = list(range(0, 1200, 10))
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(*sample(), width=320, height=180, fps=60, duration_ms=1600)
        process.start_render_range(times, generation=1, threads=1,
                                   shm_key='krok-skia-full-range-' + uuid.uuid4().hex, ring_slots=len(times))
        with ExitStack() as leases:
            first = process.read_event()
            reader = leases.enter_context(SharedFrameRingReader.from_event(first))
            event = first
            slots = []
            for index, timestamp in enumerate(times):
                assert (event['event'], event['generation'], event['frame_index'], event['t_ms']) == (
                    'frame_ready', 1, index, timestamp)
                view = leases.enter_context(reader.borrow_packed_rgba_view(event))
                slots.append((view, crc32(view)))
                event = process.read_event()
            assert event['ok'] and event['event'] == 'range_done' and not event['cancelled']
            assert len({checksum for _, checksum in slots}) > 1
            assert all(crc32(view) == checksum for view, checksum in slots)
        replay, _ = collect(process, [550], generation=2)
        assert crc32(replay[0]) == slots[times.index(550)][1]


@pytest.mark.real_skia
@pytest.mark.parametrize("gpu,missing_loader", [(True, False), (False, False), (True, True)])
def test_actual_g5_preview_uses_skia_even_when_gpu_off(binary, monkeypatch, tmp_path, supported_project, gpu, missing_loader,
                                                     *, side_track=None):
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg
    from krok_helper.subtitle_render.frontend.preview.skia_async import SkiaAsyncSubtitleRenderer
    monkeypatch.setenv("KROK_SUBTITLE_GPU_PREVIEW", "1" if gpu else "0")
    if missing_loader:
        if sys.platform == "darwin": pytest.skip("Vulkan loader failure injection")
        monkeypatch.setenv("KROK_SKIA_VULKAN_LIBRARY", str(tmp_path / "missing"))
    canvas = pg.PreviewGraphicsView()
    frames, errors = [], []
    try:
        assert isinstance(canvas._async_renderer, SkiaAsyncSubtitleRenderer)
        assert canvas._async_renderer.selection.target == ("gpu" if gpu else "raster")
        canvas._async_renderer.frame_ready.connect(lambda image, t: frames.append((image, t)))
        canvas.gpuFallback.connect(errors.append)
        canvas.resize(640, 360)
        canvas.show()
        canvas.set_output_size(640, 360)
        canvas.set_style(supported_project[1])
        if side_track is not None:
            canvas.set_extra_tracks([side_track])
        # Installing a track queues work immediately. Give the fixture its
        # explicit font first, rather than briefly rendering the user's style.
        canvas.set_track(supported_project[0])
        canvas.set_time(550)
        deadline = time.monotonic() + 30
        while (not frames or frames[-1][1] != 550 or canvas._subtitle_item._async_image is None) and not errors and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.01)
        assert not errors, errors
        assert frames and frames[-1][1] == 550 and not frames[-1][0].isNull()
        assert canvas._subtitle_item._async_image is not None
        if side_track is not None:
            image = frames[-1][0].convertToFormat(QImage.Format.Format_RGBA8888)
            pixels = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), dtype=np.uint8)
            rows = pixels.reshape(image.height(), image.bytesPerLine())[:, :image.width() * 4]
            top, bottom = np.split(rows.reshape(image.height(), image.width(), 4)[..., 3], [image.height() // 2])
            assert top.max() > 200 and bottom.max() > 200
        assert "Skia" in canvas.render_backend_label()
        first = frames[-1][0]
        first_bytes = first.constBits().asstring(first.sizeInBytes())
        canvas.set_time(850)
        deadline = time.monotonic() + 5
        while frames[-1][1] != 850 and not errors and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.01)
        assert not errors, errors
        second, second_time = frames[-1]
        assert second_time == 850 and not second.isNull()
        assert first.constBits().asstring(first.sizeInBytes()) == first_bytes
        canvas.set_time(550)
        retired = canvas._async_renderer
        assert retired.current_backend_mode == ("gpu" if gpu and not missing_loader else "cpu")
        stale = QImage(2, 2, QImage.Format.Format_RGBA8888)
        stale.fill(0)
        stale.setText("preview_backend", "skia_" + retired.current_backend_mode)
        delivered = []
        deliver = canvas._on_async_frame

        def record_delivery(image, time_ms):
            delivered.append((image.size(), time_ms, image.text("preview_backend")))
            deliver(image, time_ms)

        monkeypatch.setattr(canvas, "_on_async_frame", record_delivery)
        retired.frame_ready.emit(stale, 550)
        assert canvas.set_gpu_preview_enabled(not gpu)
        assert canvas._async_renderer.selection.target == ("raster" if gpu else "gpu")
        canvas.set_time(550)
        deadline = time.monotonic() + 5
        while (not delivered or not sip.isdeleted(retired)) and not errors and time.monotonic() < deadline:
            QApplication.processEvents()
            if not sip.isdeleted(retired):
                QCoreApplication.sendPostedEvents(retired, QEvent.Type.DeferredDelete)
            time.sleep(0.01)
        assert not errors, errors
        assert all(size != stale.size() for size, _, _ in delivered)
        assert delivered and delivered[-1][1:] == (550, "skia_gpu" if not gpu else "skia_cpu")
        assert sip.isdeleted(retired)
    finally:
        canvas._stop_async_renderer()
        canvas.close()
        canvas.deleteLater()


def export_ffmpeg(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        import imageio_ffmpeg
        tools = tmp_path / "ffmpeg-bin"
        tools.mkdir(exist_ok=True)
        ffmpeg = str(tools / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg"))
        shutil.copy2(imageio_ffmpeg.get_ffmpeg_exe(), ffmpeg)
    return Path(ffmpeg)


@pytest.mark.real_skia
@pytest.mark.parametrize("gpu,missing_loader", [(True, False), (False, False), (True, True)])
@pytest.mark.parametrize("rgb_composite", [False, True], ids=["yuv_composite", "rgb_composite"])
def test_product_export_short_mp4_uses_skia(binary, monkeypatch, tmp_path, supported_project, gpu, missing_loader,
                                            rgb_composite):
    run_short_mp4_export(binary, monkeypatch, tmp_path, supported_project, gpu, missing_loader, rgb_composite)


def run_short_mp4_export(binary, monkeypatch, tmp_path, supported_project, gpu, missing_loader,
                         rgb_composite=False, *, side_track=None):
    """导出一段短 MP4 并核对后端、色彩元数据与字幕亮度；其他用例按默认 YUV 合成复用。"""
    from krok_helper.subtitle_render.engine import renderer
    from krok_helper.subtitle_render.engine.export.render_job import RenderJob
    from krok_helper.subtitle_render.domain.background import BackgroundSource
    ffmpeg = export_ffmpeg(tmp_path)
    if missing_loader:
        if sys.platform == "darwin": pytest.skip("Vulkan loader failure injection")
        monkeypatch.setenv("KROK_SKIA_VULKAN_LIBRARY", str(tmp_path / "missing"))
    track, style = supported_project
    job = RenderJob(track, style, tmp_path / "unused", tmp_path / "p04.mp4", width=640, height=360,
                    background_source=BackgroundSource(kind="solid", color="#183048"), fps=60,
                    duration_ms=1500, include_audio=False, gpu_export_enabled=gpu, preset="ultrafast",
                    extra_tracks=() if side_track is None else (side_track,),
                    rgb_composite=rgb_composite)
    logs = []
    result = renderer.render_subtitle_video(job, ffmpeg_dir=Path(ffmpeg).parent, logger=logs.append)
    assert any("Skia 字幕后端" in line and ("GPU" if gpu and not missing_loader else "Raster CPU") in line for line in logs)
    assert result.is_file() and result.stat().st_size > 1000
    ffprobe = Path(ffmpeg).with_name("ffprobe" + Path(ffmpeg).suffix)
    if ffprobe.is_file():
        from json import loads

        metadata = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=pix_fmt,color_range,color_space,color_transfer,color_primaries",
             "-of", "json", str(result)], capture_output=True, text=True, timeout=10,
        )
        assert metadata.returncode == 0, metadata.stderr
        assert loads(metadata.stdout)["streams"][0] == {
            "pix_fmt": "yuv420p", "color_range": "tv", "color_space": "bt709",
            "color_transfer": "bt709", "color_primaries": "bt709",
        }
    decoded = subprocess.run([ffmpeg, "-v", "error", "-i", str(result), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True, timeout=30)
    assert decoded.returncode == 0, decoded.stderr
    frames = np.frombuffer(decoded.stdout, np.uint8).reshape(-1, 360, 640, 3)
    assert len(frames) == 90
    assert np.mean(frames[33].max(axis=-1) > 150) > 0.003
    if side_track is not None:
        bright = frames[33].max(axis=-1) > 150
        assert bright[:180].sum() > 150 and bright[180:].sum() > 150


@pytest.mark.real_skia
@pytest.mark.parametrize('gpu', [True, False], ids=['gpu', 'raster'])
@pytest.mark.parametrize('surface', ['preview', 'mp4'])
def test_multitrack_product_preview_and_export(binary, monkeypatch, tmp_path, supported_project, gpu, surface):
    track, style = supported_project
    track = replace(track, lines=[replace(line, display_start_override_ms=0, display_end_override_ms=1200)
                                  for line in track.lines])
    side = replace(track, lines=[replace(line, layout_index=1) for line in track.lines],
                   meta=replace(track.meta, offset_ms=100))
    style = replace(style, line_y_position='bottom', line_y_margin_px=80,
                    layouts=[LyricsLayout(layout_id='top', line_y_position='top', line_y_margin_px=80)])
    if surface == 'preview':
        test_actual_g5_preview_uses_skia_even_when_gpu_off(
            binary, monkeypatch, tmp_path, (track, style), gpu, False, side_track=side)
    else:
        run_short_mp4_export(binary, monkeypatch, tmp_path, (track, style), gpu, False, side_track=side)


def transparent_sequence_job(tmp_path, project, *, gpu):
    from krok_helper.subtitle_render.engine.export.render_job import OUTPUT_FORMAT_PNG_TRANSPARENT, RenderJob

    track, style = project
    return RenderJob(track, style, tmp_path / 'unused', tmp_path / '字幕', width=320, height=180,
                     fps=60, duration_ms=1200, include_audio=False, gpu_export_enabled=gpu,
                     output_format=OUTPUT_FORMAT_PNG_TRANSPARENT)


@pytest.mark.real_skia
@pytest.mark.parametrize('policy,failure', [('raster', 'skia_gpu_device'), ('none', 'skia_gpu_device'), ('raster', 'invalid_scene')])
def test_product_export_retry_only_for_gpu_device_failure(binary, monkeypatch, tmp_path, supported_project, policy, failure):
    from krok_helper.subtitle_render.engine.renderer import render_subtitle_video

    monkeypatch.setenv('KROK_SUBTITLE_SKIA_TARGET', 'gpu')
    monkeypatch.setenv('KROK_SUBTITLE_SKIA_FALLBACK', policy)
    ffmpeg = export_ffmpeg(tmp_path)
    job = transparent_sequence_job(tmp_path, supported_project, gpu=True)
    progress, processes, logs = [], [], []
    live_event = SidecarProcess.read_event
    injected = False

    def next_event(process):
        nonlocal injected
        event = live_event(process)
        if (isinstance(process, SkiaRendererProcess) and not injected and progress == list(range(1, 13))
                and process.skia_info.get('execution_target') == 'gpu' and event.get('event') == 'frame_ready'):
            injected = True
            return {'ok': False, 'event': 'range_done', 'generation': event['generation'],
                    'error_code': failure, 'error': 'synthetic failure after 12 GPU frames'}
        return event

    monkeypatch.setattr(SidecarProcess, 'read_event', next_event)
    def render(job):
        return render_subtitle_video(job, ffmpeg_dir=ffmpeg.parent, logger=logs.append,
            on_progress=lambda done, total: progress.append(done), on_process_started=processes.append)

    if policy == 'raster' and failure == 'skia_gpu_device':
        output = render(job)
        assert progress == [*range(1, 13), *range(1, 73)]
        assert processes[1::2] == [None, None] and len(processes) == 4
        assert all(process.poll() is not None for process in processes[::2])
        assert any('Skia GPU 导出设备故障' in line for line in logs)
        assert any('Skia 字幕后端：Raster CPU' in line for line in logs)
        reference = render(replace(job, gpu_export_enabled=False, output_path=tmp_path / 'CPU参考'))
        actual = sorted(output.glob('*.png'))
        expected = sorted(reference.glob('*.png'))
        assert len(actual) == len(expected) == 72
        assert [path.read_bytes() for path in actual] == [path.read_bytes() for path in expected]
    else:
        # Retirement stage 3: there is no old renderer to fall back to. Any other
        # Skia failure is reported and the partial output is removed.
        with pytest.raises(ProcessingError, match='synthetic failure'):
            render(job)
        assert progress == list(range(1, 13))
        assert processes[0].poll() is not None
        assert not job.output_path.exists()
        assert not any('回退到旧渲染器' in line for line in logs)
    assert injected


@pytest.mark.real_skia
@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_product_export_cancel_removes_partial_pngs(binary, monkeypatch, tmp_path, supported_project, target):
    from krok_helper.errors import ExportCancelled
    from krok_helper.subtitle_render.engine.renderer import render_subtitle_video

    monkeypatch.setenv('KROK_SUBTITLE_SKIA_TARGET', target)
    monkeypatch.setenv('KROK_SUBTITLE_SKIA_FALLBACK', 'none')
    ffmpeg = export_ffmpeg(tmp_path)
    job = transparent_sequence_job(tmp_path, supported_project, gpu=target == 'gpu')
    progress, processes = [], []
    with pytest.raises(ExportCancelled):
        render_subtitle_video(job, ffmpeg_dir=ffmpeg.parent, should_cancel=lambda: len(progress) >= 12,
            on_progress=lambda done, total: progress.append(done), on_process_started=processes.append)
    assert progress == list(range(1, 13))
    assert len(processes) == 2 and processes[-1] is None and processes[0].poll() is not None
    assert not job.output_path.exists()


@pytest.mark.real_skia
@pytest.mark.parametrize('fault', ['exit', 'timeout'])
def test_product_export_cleans_earlier_frames_after_sidecar_interruption(
        binary, monkeypatch, tmp_path, supported_project, fault):
    from krok_helper.subtitle_render.engine.renderer import render_subtitle_video

    psutil = pytest.importorskip('psutil') if fault == 'timeout' else None
    monkeypatch.setenv('KROK_SUBTITLE_SKIA_TARGET', 'gpu')
    monkeypatch.setenv('KROK_SUBTITLE_SKIA_FALLBACK', 'raster')
    # Let the first two ranges render so the export has real frames in FFmpeg.
    # Fail before the sidecar accepts the third range.
    monkeypatch.setenv('KROK_SUBTITLE_NATIVE_EXPORT_CHUNK_BYTES', str((320 * 180 * 4 + 64) * 12))
    monkeypatch.setenv('KROK_SUBTITLE_HEARTBEAT_LEASE_S', '1')
    start_range = SkiaRendererProcess.start_render_range
    interrupted = []

    def start_or_interrupt(process, timestamps, **kwargs):
        if kwargs['generation'] == 3:
            child = process._process
            assert child is not None and child.poll() is None
            interrupted.append(child)
            if psutil is not None:
                psutil.Process(child.pid).suspend()
            else:
                child.kill()
                child.wait(timeout=5)
        return start_range(process, timestamps, **kwargs)

    monkeypatch.setattr(SkiaRendererProcess, 'start_render_range', start_or_interrupt)
    ffmpeg = export_ffmpeg(tmp_path)
    job = transparent_sequence_job(tmp_path, supported_project, gpu=True)
    progress, processes, logs = [], [], []
    try:
        # Retirement stage 3: an interrupted sidecar is not a GPU device failure,
        # so the export is reported and the earlier frames are removed.
        with pytest.raises(ProcessingError) as failure:
            render_subtitle_video(job, ffmpeg_dir=ffmpeg.parent, logger=logs.append,
                                  on_progress=lambda done, total: progress.append(done),
                                  on_process_started=processes.append)
        assert 'Skia 字幕导出失败' in str(failure.value)
        if fault == 'timeout':
            assert 'timed out' in str(failure.value)
        assert len(interrupted) == 1 and interrupted[0].poll() not in (None, 0)
        # The third range starts once every frame of the first one is written.
        assert progress == list(range(1, 13))
        assert processes[0].poll() is not None
        assert not job.output_path.exists()
    finally:
        for child in interrupted:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


@pytest.mark.real_skia
def test_unsupported_product_export_reports_the_error(binary, monkeypatch, tmp_path, supported_project):
    from krok_helper.subtitle_render.engine import renderer
    from krok_helper.subtitle_render.engine.export.render_job import RenderJob
    from krok_helper.subtitle_render.domain.background import BackgroundSource
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg: pytest.skip("Covered by the MP4 fixture on hosts without a system ffmpeg")
    track, style = supported_project
    # A right-to-left multi-codepoint cell outside the GPU-validated scripts stays unsupported.
    line = track.lines[0]
    track = replace(track, lines=[replace(line, chars=[replace(line.chars[0], text='กำ'),
                                                       *line.chars[1:]]), *track.lines[1:]])
    job = RenderJob(track, replace(style, right_to_left=True),
                    tmp_path / "unused", tmp_path / "unsupported.mp4",
                    background_source=BackgroundSource(kind="solid"), width=640, height=360, fps=60,
                    duration_ms=1500, include_audio=False, gpu_export_enabled=False)
    logs = []
    # Skia rejects the scene (omission is off under pytest) and nothing falls back.
    with pytest.raises(ProcessingError, match='Skia 字幕导出失败'):
        renderer.render_subtitle_video(job, ffmpeg_dir=Path(ffmpeg).parent, logger=logs.append)
    assert not job.output_path.exists()
    assert not any('回退到旧渲染器' in line for line in logs)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
@pytest.mark.parametrize('layer', ['text', 'stroke', 'stroke2', 'shadow'])
@pytest.mark.parametrize('speed', [0, 100])
def test_title_role_material_uses_playback_clock(binary, target, layer, speed):
    """Title role materials animate and seek without taking the sung palette."""
    track, style = role_title(outlined=True)
    title = replace(style.title_overlays[0], text_template='Skia',
                    char_role_labels=[['accent'] * 4],
                    custom_windows=[TitleTimeWindow(300, 1800, 0, 0)])
    role = style.custom_style_schemes['accent']
    material = PaintFill(mode='material', color='#88CCFF', material_kind='chrome',
                         material_speed_pct=speed)
    before = replace(role.karaoke_colors.before, **{layer: material})
    after = KaraokeColorState(text=PaintFill(color='#00FF00'))
    role = replace(role, karaoke_colors=KaraokeColors(before=before, after=after),
                   decoration_kind='shadow' if layer == 'shadow' else 'none',
                   shadow_offset_x=35, shadow_offset_y=25)
    style = replace(style, title_overlays=[title], custom_style_schemes={'accent': role})
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, width=640, height=360, fps=60)
        (early, late, replay, hidden), _ = collect(process, [500, 1300, 500, 1900])
    assert early.any() and late.any()
    assert np.array_equal(early, replay)
    assert not hidden.any()
    assert np.array_equal(early, late) == (speed == 0)
    assert not ((late[..., 1] > 240) & (late[..., 0] < 10) & (late[..., 2] < 10) & (late[..., 3] > 200)).any()
