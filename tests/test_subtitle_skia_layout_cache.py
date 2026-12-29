"""Drawing styles may reuse geometry only with current fonts and layout inputs."""
import copy
from dataclasses import replace
from pathlib import Path
import subprocess
import sys

import pytest

from test_subtitle_skia_font_registry import application, binary, registry, source, MAIN, RUBY, ROLE
from krok_helper.subtitle_render.engine.layout.plan import skia_plan
from krok_helper.subtitle_render.engine.layout.plan.skia_cache import SkiaLayoutCache
from krok_helper.subtitle_render.native.skia_font_preparation import iter_prepare_skia_fallbacks
from krok_helper.subtitle_render.native.skia_scene import prepare_skia_scene_ir
from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsProcess, SkiaTextMetricsSession
from post_filter_fixture import with_post_filter


@pytest.fixture
def scene(registry):
    for name, family in [('main', MAIN), ('ruby', RUBY), ('role', ROLE)]:
        registry.add(name, registry.font(name, family, 600))
    track, style = source()
    style = replace(style, entry_anim='fade', exit_anim='fade')
    list(iter_prepare_skia_fallbacks(track, style))
    return track, style


def prepare(binary, track, style, *, cache=None, metrics=None, **options):
    return prepare_skia_scene_ir(track, style, executable=binary, width=options.pop('width', 640),
                                 height=360, fps=60, layout_cache=cache, metrics_session=metrics, **options)


def test_pudding_strength_reuses_geometry_and_refreshes_the_pose(binary, scene, monkeypatch):
    track, style = scene
    style = replace(style, karaoke_anim="pudding_sing", pudding_strength_pct=60)
    cache = SkiaLayoutCache()
    initial = prepare(binary, track, style, cache=cache)
    changed = replace(style, pudding_strength_pct=300, pudding_speed_pct=45)
    expected = prepare(binary, track, changed)
    assert expected["skia_layout"]["lines"][0]["pudding_sing_pct"] == 300
    assert expected["skia_layout"]["lines"][0]["pudding_speed_pct"] == 45
    monkeypatch.setattr(skia_plan, "build_track_layout_plan", lambda *a, **k: pytest.fail("rebuilt layout"))
    monkeypatch.setattr(skia_plan, "measure_track", lambda *a, **k: pytest.fail("measured again"))
    assert prepare(binary, track, changed, cache=cache) == expected
    assert prepare(binary, track, style, cache=cache) == initial


def test_fallback_collection_reuses_roles_and_releases_memos(scene, monkeypatch):
    from krok_helper.subtitle_render.native import skia_font_preparation as preparation
    from krok_helper.subtitle_render.engine.layout.layout_context import _LAYOUT_PASS
    from krok_helper.subtitle_render.domain.timing import LineAnimationOverride
    track, style = scene
    # Two distinct line appearances, each repeated over many characters/lines.
    line = track.lines[0]
    track.lines = [replace(line, chars=copy.deepcopy(line.chars) * 10,
                          animation_override=LineAnimationOverride(entry_anim='slide_in') if i % 2 else None)
                   for i in range(8)]
    expected = preparation.fallback_requests(track, style)
    calls = []
    original = preparation.style_for_role_in_layout
    def counted(appearance, role):
        calls.append((id(appearance), role))
        return original(appearance, role)
    monkeypatch.setattr(preparation, 'style_for_role_in_layout', counted)
    assert preparation.scene_fallback_requests(track, style) == expected
    assert len(calls) == 4  # Two appearances, two roles each.
    assert getattr(_LAYOUT_PASS, 'line_styles', None) is None
    # An edit between calls must be visible after the transaction is released.
    changed = replace(style, font_family=ROLE)
    assert preparation.scene_fallback_requests(track, changed) == preparation.fallback_requests(track, changed)


def test_full_ir_compilation_reuses_authored_page_membership(binary, scene, monkeypatch):
    from krok_helper.subtitle_render.engine.layout.page import pagination
    from krok_helper.subtitle_render.engine.layout.page.plan import build_legacy_page_plan
    from krok_helper.subtitle_render.engine.layout.layout_context import _LAYOUT_PASS
    track, style = scene
    style = replace(style, dual_line_layout=True, line_horizontal_layout='asymmetric',
                    smart_horizontal='equal_margins')
    track.page_plan = build_legacy_page_plan(track, style)
    expected = prepare(binary, track, style)
    calls = []
    original = pagination.resolve_page_plan
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(pagination, 'resolve_page_plan', counted)
    assert prepare(binary, track, style) == expected
    assert len(calls) == 1
    assert getattr(_LAYOUT_PASS, 'page_maps', None) is None


def test_animation_bindings_match_fresh_ir_without_rebuilding_layout(binary, scene, monkeypatch):
    track, style = scene
    calls = []
    build = skia_plan.build_track_layout_plan
    def counted(*args, **kwargs):
        calls.append(1)
        return build(*args, **kwargs)
    monkeypatch.setattr(skia_plan, 'build_track_layout_plan', counted)
    cache = SkiaLayoutCache()
    seen = set()
    session = SkiaTextMetricsSession(binary)
    try:
        for _ in range(2):
            for entry, exit, group in [('fade', 'fade', 'ordinary'), ('slide_in', 'slide_out', 'ordinary'),
                                       ('rise', 'fade', 'ordinary'), ('spin_flip', 'fade', 'pivot'),
                                       ('char_fade', 'fade', 'ordinary'), ('char_drip', 'fade', 'ordinary'),
                                       ('utopia', 'fade', 'ordinary'), ('fade', 'utopia', 'pivot'),
                                       ('none', 'none', 'inactive')]:
                look = replace(style, entry_anim=entry, exit_anim=exit)
                expected = prepare(binary, track, look)
                calls.clear()
                # Different source objects must not retain old line/role bindings.
                actual = prepare(binary, copy.deepcopy(track), look, cache=cache, metrics=session)
                assert actual == expected
                assert bool(calls) == (group not in seen)
                seen.add(group)
    finally:
        session.close()


def test_line_flash_switch_rebinds_cached_skia_layout(binary, scene):
    from krok_helper.subtitle_render.domain.timing import LineAnimationOverride

    track, style = scene
    style = replace(style, karaoke_stroke_flash=True)
    cache = SkiaLayoutCache()
    inherited = prepare(binary, track, style, cache=cache)
    track.lines[0].animation_override = LineAnimationOverride(karaoke_stroke_flash=False)
    expected = prepare(binary, track, style)
    actual = prepare(binary, track, style, cache=cache)
    assert inherited['track']['lines'][0]['stroke_flash'] is True
    assert expected['track']['lines'][0]['stroke_flash'] is False
    assert actual == expected


def effect_style(style, kind, variant=0):
    from krok_helper.subtitle_render.engine.style.style_semantics import effective_karaoke_colors
    palette = effective_karaoke_colors(style)
    fill = replace(palette.after.text, mode='solid', color='#8033CC99' if variant else '#FFCC3388')
    if kind == 'gradient':
        fill = replace(fill, mode='gradient_horizontal', start_color='#CC3344', end_color='#33BBCC',
                       gradient_stops=[(0, '#CC3344'), (100, '#33BBCC')])
    colors = replace(palette, after=replace(palette.after, text=fill))
    if kind in {'color', 'gradient'}: return replace(style, karaoke_colors=colors)
    if kind == 'ruby': return replace(style, ruby_colors_follow_main=False, ruby_karaoke_colors=colors)
    if kind == 'shadow': return replace(style, decoration_kind='shadow', shadow_offset_x=12+variant, shadow_blur_px=3)
    if kind == 'glow': return replace(style, decoration_kind='glow', glow_before_radius_px=14+variant,
                                      glow_after_radius_px=16+variant, glow_strength=1.4)
    if kind == 'ruby_glow': return replace(style, ruby_decoration_kind='glow', ruby_glow_before_radius_px=8,
                                           ruby_glow_after_radius_px=9+variant, ruby_horizontal_gradient_with_main=False)
    if kind == 'scanline': return replace(style, scanline_enabled=True, scanline_color='#88CCEE',
                                          scanline_width_px=14+variant, scanline_blend_mode='add')
    if kind == 'particles': return replace(style, sing_fx='petal', fx_particle_count=5+variant,
                                           fx_particle_above_text=variant == 0,
                                           fx_particle_color_mode='color', fx_particle_color='#5599CC')
    if kind == 'filter': return with_post_filter(style, post_filter_enabled=True, post_filter_kind='chromatic',
                                        post_filter_strength_pct=40+variant)
    if kind == 'turbulence':
        return with_post_filter(style, post_filter_enabled=True, post_filter_kind='turbulence',
                       post_filter_turbulence_preset='heat_haze')
    if kind == 'feather': return replace(style, wipe_feather_px=8+variant)
    if kind == 'role':
        return replace(style, custom_style_schemes=dict(style.custom_style_schemes,
            lead=replace(style.custom_style_schemes['lead'], karaoke_colors=colors,
                         decoration_kind='glow', glow_before_radius_px=7, glow_after_radius_px=8)))
    if kind == 'singer':
        from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
        return replace(style, singer_style_overrides={1: SubtitleStyleScheme(karaoke_colors=colors)})
    if kind == 'lower':
        from krok_helper.subtitle_render.domain.models import karaoke_colors_to_dict
        return replace(style, lower_ruby_style=dict(style.lower_ruby_style,
            ruby_karaoke_colors=karaoke_colors_to_dict(colors), ruby_colors_follow_main=False))
    raise AssertionError(kind)


@pytest.mark.parametrize('kind', ['color', 'gradient', 'ruby', 'shadow', 'glow', 'ruby_glow',
                                  'scanline', 'particles', 'filter', 'turbulence', 'feather', 'role', 'singer', 'lower'])
@pytest.mark.parametrize('composition', ['horizontal', 'vertical', 'lower'])
def test_effect_edits_reuse_layout_and_match_fresh_ir(binary, scene, monkeypatch, kind, composition):
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    track, style = scene
    # Palette linking now also controls outline 2. Establish the link state
    # before checking that edits to the paints alone reuse geometry.
    if kind == 'ruby':
        style = replace(style, ruby_colors_follow_main=False)
    if kind == 'lower':
        style = replace(style, lower_ruby_style=dict(style.lower_ruby_style, ruby_colors_follow_main=False))
    # Keep singer geometry established while changing its paint later.
    track.lines[0].singer_id = 1
    style = replace(style, singer_style_overrides={1: SubtitleStyleScheme()})
    if composition == 'vertical': style = replace(style, vertical=True)
    if composition == 'lower': style = replace(style, lower_ruby_enabled=True, lower_ruby_follow_upper=False)
    list(iter_prepare_skia_fallbacks(track, style))
    cache = SkiaLayoutCache()
    session = SkiaTextMetricsSession(binary)
    try:
        prepare(binary, track, style, cache=cache, metrics=session)
        changed = effect_style(style, kind)
        expected = prepare(binary, track, changed)
        if kind == 'particles':
            assert any(b.get('above_text') for line in expected['track']['lines'] for b in line.get('fx_bursts', ()))
        with monkeypatch.context() as patch:
            patch.setattr(skia_plan, 'build_track_layout_plan', lambda *a, **k: pytest.fail('paint edit rebuilt layout'))
            patch.setattr(skia_plan, 'measure_track', lambda *a, **k: pytest.fail('paint edit rebuilt text metrics'))
            assert prepare(binary, copy.deepcopy(track), changed, cache=cache, metrics=session) == expected
    finally:
        session.close()


@pytest.mark.parametrize('changes', [dict(stroke_width_px=4), dict(stroke2_width_px=4),
    dict(ruby_colors_follow_main=False), dict(ruby_gap_px=12), dict(ruby_stroke_width_px=7), dict(ruby_interval_px=3),
    dict(letter_spacing_px=3), dict(latin_font_stretch_pct=130), dict(volume_column_width=24),
    dict(karaoke_anim='zoom_pulse'), dict(lower_ruby_style={'ruby_font_size_px': 31})])
def test_geometry_or_reference_edits_still_rebuild(binary, scene, monkeypatch, changes):
    track, style = scene
    style = replace(style, karaoke_anim='none', ruby_colors_follow_main=True,
                    stroke2_enabled=True, ruby_stroke2_enabled=False)
    cache = SkiaLayoutCache()
    prepare(binary, track, style, cache=cache)
    changed = replace(style, **changes)
    list(iter_prepare_skia_fallbacks(track, changed))
    expected = prepare(binary, track, changed)
    calls = []
    original = skia_plan.build_track_layout_plan
    def counted(*a, **k):
        calls.append(1)
        return original(*a, **k)
    monkeypatch.setattr(skia_plan, 'build_track_layout_plan', counted)
    assert prepare(binary, track, changed, cache=cache) == expected
    assert calls


@pytest.mark.parametrize('kind', ['role', 'singer', 'lower'])
def test_effect_rebinding_updates_actual_upper_and_lower_targets(binary, scene, monkeypatch, kind):
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    track, style = scene
    track.lines[0].chars[1] = replace(track.lines[0].chars[1], role_label='lead' if kind == 'role' else None)
    track.lines[0].singer_id = 1
    if kind == 'lower':
        style = replace(style, lower_ruby_style=dict(style.lower_ruby_style, ruby_colors_follow_main=False))
    style = replace(style, lower_ruby_enabled=True, lower_ruby_follow_upper=kind != 'lower',
                    singer_style_overrides={1: SubtitleStyleScheme()})
    list(iter_prepare_skia_fallbacks(track, style))
    cache = SkiaLayoutCache()
    original = prepare(binary, track, style, cache=cache)
    changed = effect_style(style, kind)
    expected = prepare(binary, track, changed)
    assert expected != original
    monkeypatch.setattr(skia_plan, 'build_track_layout_plan', lambda *a, **k: pytest.fail('target paint rebuilt layout'))
    assert prepare(binary, track, changed, cache=cache) == expected


def test_effect_rebinding_uses_current_annotation_objects(binary, scene, monkeypatch):
    track, style = scene
    cache = SkiaLayoutCache()
    prepare(binary, track, style, cache=cache)
    current = copy.deepcopy(track)
    # Retired editable input objects must not become a second authority for
    # the annotations in a later configuration with identical source values.
    track.rubies[0].reading = 'W'
    changed = effect_style(style, 'color')
    expected = prepare(binary, current, changed)
    monkeypatch.setattr(skia_plan, 'build_track_layout_plan', lambda *a, **k: pytest.fail('paint edit rebuilt layout'))
    assert prepare(binary, current, changed, cache=cache) == expected


@pytest.mark.parametrize('kind', ['color', 'role', 'glow'])
def test_effect_rebinding_keeps_independent_sources_current(binary, scene, monkeypatch, kind):
    from krok_helper.subtitle_render.domain.timing import TrackDisplayTiming
    track, style = scene
    secondary = copy.deepcopy(track)
    secondary.display_timing = TrackDisplayTiming(follow_main=False, overrides={'line_lead_in_ms': 700})
    secondary.lines[0].chars[1] = replace(secondary.lines[0].chars[1], role_label='lead')
    cache = SkiaLayoutCache()
    prepare(binary, track, style, cache=cache, extra_tracks=[secondary])
    changed = effect_style(style, kind)
    expected = prepare(binary, track, changed, extra_tracks=[secondary])
    monkeypatch.setattr(skia_plan, 'build_track_layout_plan', lambda *a, **k: pytest.fail('source paint rebuilt layout'))
    assert prepare(binary, track, changed, cache=cache, extra_tracks=[secondary]) == expected


def test_line_effect_overrides_reuse_geometry_and_rebind_effects(binary, scene, monkeypatch):
    from krok_helper.subtitle_render.domain.timing import LineAnimationOverride
    track, style = scene
    track.lines[0].animation_override = LineAnimationOverride(karaoke_anim='none', sing_fx='none', scanline_enabled=False)
    cache = SkiaLayoutCache()
    prepare(binary, track, style, cache=cache)
    changed = copy.deepcopy(track)
    changed.lines[0].animation_override = replace(changed.lines[0].animation_override,
                                                  karaoke_anim='utopia', sing_fx='petal', scanline_enabled=True)
    expected = prepare(binary, changed, style)
    assert any(line.get('fx_bursts') for line in expected['track']['lines'])
    monkeypatch.setattr(skia_plan, 'build_track_layout_plan', lambda *a, **k: pytest.fail('line effect rebuilt layout'))
    assert prepare(binary, changed, style, cache=cache) == expected


@pytest.mark.parametrize('target', ['raster', 'gpu'])
@pytest.mark.parametrize('dpr', [1, 1.5])
def test_effect_edits_preserve_fresh_process_pixels(binary, scene, target, dpr):
    import numpy as np
    from test_subtitle_skia_protocol import collect, selection
    from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
    track, style = scene
    style = replace(style, stroke_width_px=3, stroke2_enabled=True, stroke2_width_px=2,
                    ruby_stroke_width_px=2, ruby_stroke2_enabled=True, ruby_stroke2_width_px=1,
                    lower_ruby_enabled=True)
    list(iter_prepare_skia_fallbacks(track, style))
    options = dict(width=640, height=360, fps=60, dpr=dpr)
    with SkiaRendererProcess(binary, selection=selection(target)) as warm:
        warm.configure(track, style, **options)
        # New parameters each time; this is not a cache of previously rendered
        # complete scenes. Include layout-changing edits between paint edits.
        for generation, kind in enumerate(['color', 'gradient', 'shadow', 'glow', 'role',
                                            'scanline', 'particles', 'filter', 'ruby_glow'], 1):
            look = effect_style(style, kind, generation)
            if kind == 'shadow': look = replace(look, stroke_width_px=5)
            warm.configure(track, look, **options)
            actual, _ = collect(warm, [0, 150, 700, 1600, 2999], generation=generation)
            with SkiaRendererProcess(binary, selection=selection(target)) as fresh:
                fresh.configure(track, look, **options)
                expected, _ = collect(fresh, [0, 150, 700, 1600, 2999])
            assert np.array_equal(actual, expected), kind


@pytest.mark.parametrize('delta', ['duration', 'size', 'dpr', 'width', 'text', 'reading', 'role', 'override'])
def test_layout_inputs_invalidate_and_match_fresh_ir(binary, scene, monkeypatch, delta):
    from krok_helper.subtitle_render.domain.timing import LineAnimationOverride
    track, style = scene
    cache = SkiaLayoutCache()
    prepare(binary, track, style, cache=cache)
    changed = copy.deepcopy(track)
    options = {}
    if delta == 'duration': style = replace(style, entry_lead_ms=style.entry_lead_ms + 100)
    elif delta == 'size': style = replace(style, font_size_px=style.font_size_px + 10)
    elif delta == 'dpr': options['dpr'] = 1.5
    elif delta == 'width': options['width'] = 800
    elif delta == 'text': changed.lines[0].chars[0] = replace(changed.lines[0].chars[0], text='W')
    elif delta == 'reading': changed.rubies[0] = replace(changed.rubies[0], reading='AA')
    elif delta == 'role': changed.lines[0].chars[0] = replace(changed.lines[0].chars[0], role_label='lead')
    elif delta == 'override':
        changed.lines[0].animation_override = LineAnimationOverride(entry_anim='fade', entry_duration_ms=700)
    list(iter_prepare_skia_fallbacks(changed, style))
    expected = prepare(binary, changed, style, **options)
    calls = []
    build = skia_plan.build_track_layout_plan
    def counted(*args, **kwargs):
        calls.append(1)
        return build(*args, **kwargs)
    monkeypatch.setattr(skia_plan, 'build_track_layout_plan', counted)
    assert prepare(binary, changed, style, cache=cache, **options) == expected
    assert calls


def test_line_animation_override_rebinds_current_source(binary, scene, monkeypatch):
    from krok_helper.subtitle_render.domain.timing import LineAnimationOverride
    track, style = scene
    track.lines[0].animation_override = LineAnimationOverride(entry_anim='fade')
    cache = SkiaLayoutCache()
    prepare(binary, track, style, cache=cache)
    changed = copy.deepcopy(track)
    changed.lines[0].animation_override = replace(changed.lines[0].animation_override, entry_anim='slide_in')
    expected = prepare(binary, changed, style)
    monkeypatch.setattr(skia_plan, 'build_track_layout_plan', lambda *a, **k: pytest.fail('unchanged windows rebuilt'))
    assert prepare(binary, changed, style, cache=cache) == expected


def test_layout_cache_is_bounded_and_evicted_entries_rebuild(binary, scene):
    track, style = scene
    cache = SkiaLayoutCache(capacity=2, cell_capacity=20)
    for size in range(40, 50):
        prepare(binary, track, replace(style, font_size_px=size), cache=cache)
        assert len(cache._entries) <= 2 and cache._cells <= 20
    expected = prepare(binary, track, style)
    assert prepare(binary, track, style, cache=cache) == expected
    cache.clear()
    assert not cache._entries and not cache._cells


def test_native_resources_reuse_fonts_paths_outlines_and_evict_safely(binary, tmp_path):
    from skia_text_fixture import make_font
    executable = Path(binary).parent / ('subtitle_skia_resource_cache_tests.exe' if sys.platform == 'win32'
                                      else 'subtitle_skia_resource_cache_tests')
    if not executable.is_file():
        pytest.skip('Build the native resource-cache test target')
    font = make_font(tmp_path / 'cache.ttf')
    result = subprocess.run([str(executable), str(font)], capture_output=True, text=True,
                            env=SkiaTextMetricsProcess(binary)._launch_environment(), timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('target', ['raster', 'gpu'])
def test_native_cached_metrics_still_validate_changes_and_keep_tolerance(binary, scene, target):
    import numpy as np
    from test_subtitle_skia_protocol import collect, selection
    from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
    from krok_helper.subtitle_render.native.sidecar import NativeRendererError
    track, style = scene
    ir = prepare(binary, track, style)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, width=640, height=360, fps=60)
        expected, _ = collect(process, [700])
        for generation, mutation in enumerate(['advance', 'glyph', 'extra', 'tolerance'], 2):
            edited = copy.deepcopy(ir)
            metrics = edited['skia_layout']['lines'][0]['cells'][0]['metrics']
            if mutation == 'advance': metrics['advance'] += 1
            elif mutation == 'glyph': metrics['glyphs'][0]['id'] += 1
            elif mutation == 'extra': metrics['unknown'] = 0
            else: metrics['advance'] += .00005
            process._send({'cmd': 'configure', 'ir': edited})
            if mutation == 'tolerance':
                process._expect_ok(process._read_until_event('configured'))
            else:
                with pytest.raises(NativeRendererError):
                    process._expect_ok(process._read_until_event('configured'))
            actual, _ = collect(process, [700], generation=generation)
            assert np.array_equal(actual, expected)


def test_font_fallback_policy_is_part_of_layout_identity(scene):
    from krok_helper.subtitle_render.native.skia_fonts import SkiaFontResolver
    from krok_helper.subtitle_render.engine.layout.line.style import style_for_line
    track, style = scene
    resolver = SkiaFontResolver()
    cache = SkiaLayoutCache()
    styles = [style_for_line(style, line) for line in track.lines]
    original = cache.key(track, style, styles, resolver, 1, {})
    resolver.allow_mixed_fonts = False
    assert cache.key(track, style, styles, resolver, 1, {}) != original


@pytest.mark.parametrize('kind', ['vertical', 'lower', 'multiple'])
def test_animation_rebinding_keeps_annotation_and_source_compositions_exact(binary, scene, kind):
    track, style = scene
    if kind == 'vertical':
        style = replace(style, vertical=True)
    elif kind == 'lower':
        style = replace(style, lower_ruby_enabled=True)
    extras = [copy.deepcopy(track)] if kind == 'multiple' else None
    list(iter_prepare_skia_fallbacks(track, style, extras or ()))
    cache = SkiaLayoutCache()
    for entry, exit in [('fade', 'fade'), ('slide_in', 'slide_out'), ('rise', 'fade'), ('fade', 'fade')]:
        look = replace(style, entry_anim=entry, exit_anim=exit)
        expected = prepare(binary, track, look, extra_tracks=extras)
        assert prepare(binary, track, look, cache=cache, extra_tracks=extras) == expected


def test_layout_cache_checks_font_bytes_even_with_unchanged_path_size_and_mtime(binary, scene, tmp_path, monkeypatch):
    import os
    from krok_helper.app_paths import CACHE_DIR_ENV
    from krok_helper.subtitle_render.engine.text import font_resource, font_weight
    track, style = scene
    monkeypatch.setenv(CACHE_DIR_ENV, str(tmp_path / 'isolated-fonts'))
    font_weight.clear_font_weight_cache()
    font_resource.clear_resource_cache()
    list(iter_prepare_skia_fallbacks(track, style))
    cache = SkiaLayoutCache()
    first = prepare(binary, track, style, cache=cache)
    resources = first['skia_layout']['fonts']
    main_run = first['skia_layout']['runs'][first['skia_layout']['lines'][0]['cells'][0]['run_index']]
    path = Path(resources[main_run['font_ids'][0]]['path'])
    original = path.read_bytes()
    stamp = path.stat()
    try:
        from fontTools.ttLib import TTFont
        # Change one hmtx advance while retaining the exact materialized file size.
        with TTFont(path) as font:
            advance, bearing = font['hmtx']['A']
            font['hmtx']['A'] = advance + 200, bearing
            font.save(path)
        assert path.stat().st_size == stamp.st_size
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        expected = prepare(binary, track, style)
        assert expected['skia_layout']['metrics_identity'] != first['skia_layout']['metrics_identity']
        assert prepare(binary, track, style, cache=cache) == expected
    finally:
        path.write_bytes(original)
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))


def test_font_registry_replacement_invalidates_layout_with_identical_project_objects(binary, scene, registry):
    track, style = scene
    cache = SkiaLayoutCache()
    first = prepare(binary, track, style, cache=cache)
    registry.remove('main')
    registry.add('main', registry.font('new-main', MAIN, 900))
    list(iter_prepare_skia_fallbacks(track, style))
    expected = prepare(binary, track, style)
    assert expected['skia_layout']['metrics_identity'] != first['skia_layout']['metrics_identity']
    assert prepare(binary, track, style, cache=cache) == expected


@pytest.mark.parametrize('target', ['raster', 'gpu'])
@pytest.mark.parametrize('dpr', [1, 1.5])
def test_native_warm_geometry_matches_fresh_process_pixels(binary, scene, target, dpr):
    import numpy as np
    from test_subtitle_skia_protocol import collect, selection
    from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
    track, style = scene
    style = replace(style, stroke_width_px=3, stroke2_enabled=True, stroke2_width_px=2,
                    ruby_stroke_width_px=2, ruby_stroke2_enabled=True, ruby_stroke2_width_px=1)
    options = dict(width=640, height=360, fps=60, dpr=dpr)
    with SkiaRendererProcess(binary, selection=selection(target)) as warm:
        for generation, entry in enumerate(['fade', 'slide_in', 'spin_flip', 'none', 'fade'], 1):
            look = replace(style, entry_anim=entry)
            warm.configure(track, look, **options)
            actual, _ = collect(warm, [0, 100, 700, 1500, 2999], generation=generation)
            with SkiaRendererProcess(binary, selection=selection(target)) as fresh:
                fresh.configure(track, look, **options)
                expected, _ = collect(fresh, [0, 100, 700, 1500, 2999])
            assert np.array_equal(actual, expected)
