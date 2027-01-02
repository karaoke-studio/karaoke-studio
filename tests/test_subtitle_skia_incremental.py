"""Acknowledged geometry, direct state updates and full-config equivalence."""
import copy
from dataclasses import replace
import hashlib

import numpy as np
import pytest

from test_subtitle_skia_layout_cache import application, binary, registry, scene, source
from test_subtitle_skia_protocol import collect, selection
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import TimingTrack, TimingLine, TimingChar
from krok_helper.subtitle_render.engine.style.style_semantics import effective_karaoke_colors
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from krok_helper.subtitle_render.native.skia_incremental import SkiaSceneCompiler
from krok_helper.subtitle_render.native.skia_font_preparation import SkiaFontPreparationCache, iter_prepare_skia_fallbacks


def simple():
    return TimingTrack(lines=[TimingLine(chars=[TimingChar('A', 400)], end_ms=1000)]), Style()


def fake_compile(calls, resources=()):
    def compile_scene(track, style, resource_snapshot, **options):
        calls.append(style)
        resource_snapshot.update(resources=resources, primary=True)
        return {'style': {}, 'track': {'lines': [{'entry_anim': style.entry_anim, 'exit_anim': style.exit_anim,
                'entry_duration_ms': style.entry_lead_ms, 'exit_duration_ms': style.exit_fade_ms}]},
                'skia_layout': {'metrics_identity': 'a' * 64}}
    return compile_scene


@pytest.mark.parametrize("extra", [False, True])
def test_in_place_visibility_edit_invalidates_acknowledged_scene(extra):
    track, style = simple()
    compiler, calls = SkiaSceneCompiler(), []
    options = dict(full_compile=fake_compile(calls), extra_tracks=[simple()[0]] if extra else [])
    first = compiler.prepare(track, style, **options)
    compiler.accept(first['skia_resource_id'])
    target = options["extra_tracks"][0] if extra else track
    target.lines[0].hidden = True
    assert not compiler.prepare(track, style, **options).get('skia_update')
    assert len(calls) == 2


def test_update_is_direct_and_requires_native_acceptance():
    track, style = simple()
    compiler, calls = SkiaSceneCompiler(), []
    build = fake_compile(calls)
    first = compiler.prepare(track, style, full_compile=build)
    second = compiler.prepare(track, style, full_compile=build)
    assert len(calls) == 2 and first['skia_resource_id'] != second['skia_resource_id']
    compiler.accept(first['skia_resource_id'])  # An obsolete acknowledgement cannot activate a candidate.
    third = compiler.prepare(track, style, full_compile=build)
    compiler.accept(third['skia_resource_id'])
    updated = compiler.prepare(track, replace(style, entry_anim='slide_in'), full_compile=build)
    assert len(calls) == 3
    assert updated['skia_update'] and updated['skia_resource_id'] == third['skia_resource_id']
    assert updated['animations'] == [['slide_in', 'fade']] and 'skia_layout' not in updated


@pytest.mark.parametrize('change', [dict(font_size_px=61), dict(entry_lead_ms=700), dict(entry_anim='none'),
    dict(entry_anim='spin_flip'), dict(shadow_offset_x=17), dict(fill_gradient_enabled=True),
    dict(fill_color='#805555FF')])
def test_unsupported_or_geometry_edit_uses_canonical_compiler(change):
    track, style = simple()
    compiler, calls = SkiaSceneCompiler(), []
    build = fake_compile(calls)
    first = compiler.prepare(track, style, full_compile=build)
    compiler.accept(first['skia_resource_id'])
    assert not compiler.prepare(track, replace(style, **change), full_compile=build).get('skia_update')
    assert len(calls) == 2


def test_incremental_checks_bytes_with_same_path_size_and_timestamp(tmp_path):
    import os
    track, style = simple()
    font = tmp_path / 'snapshot.bin'
    font.write_bytes(b'first')
    stamp = font.stat()
    resources = ({'path': str(font), 'sha256': hashlib.sha256(b'first').hexdigest()},)
    compiler, calls = SkiaSceneCompiler(), []
    build = fake_compile(calls, resources)
    first = compiler.prepare(track, style, full_compile=build)
    compiler.accept(first['skia_resource_id'])
    font.write_bytes(b'other')
    os.utime(font, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert not compiler.prepare(track, replace(style, entry_anim='rise'), full_compile=build).get('skia_update')
    assert len(calls) == 2


def test_zero_duration_update_has_no_animation_window():
    track, style = simple()
    style = replace(style, entry_lead_ms=0)
    compiler = SkiaSceneCompiler()
    build = fake_compile([])
    first = compiler.prepare(track, style, full_compile=build)
    compiler.accept(first['skia_resource_id'])
    update = compiler.prepare(track, replace(style, entry_anim='slide_in'), full_compile=build)
    assert update['skia_update'] and update['animations'] == [['none', 'fade']]


def test_input_change_during_font_validation_recompiles(monkeypatch):
    from krok_helper.subtitle_render.native.skia_fonts import SkiaFontResolver
    track, style = simple()
    compiler, calls = SkiaSceneCompiler(), []
    build = fake_compile(calls)
    first = compiler.prepare(track, style, full_compile=build)
    compiler.accept(first['skia_resource_id'])
    def validate(*args):
        track.lines[0].chars[0] = replace(track.lines[0].chars[0], text='W')
        return True
    monkeypatch.setattr(SkiaFontResolver, 'validate_cached_resources', validate)
    assert not compiler.prepare(track, replace(style, entry_anim='rise'), full_compile=build).get('skia_update')
    assert len(calls) == 2


def test_inputs_changed_during_full_compilation_do_not_activate_a_base():
    track, style = simple()
    compiler, calls = SkiaSceneCompiler(), []
    original = fake_compile(calls)
    def build(*a, **k):
        result = original(*a, **k)
        track.lines[0].chars[0] = replace(track.lines[0].chars[0], text='W')
        return result
    first = compiler.prepare(track, style, full_compile=build)
    compiler.accept(first['skia_resource_id'])
    assert not compiler.prepare(track, replace(style, entry_anim='rise'), full_compile=original).get('skia_update')
    assert len(calls) == 2


def test_font_discovery_reuse_invalidation_and_cancelled_preparation():
    track, style = simple()
    cache, calls = SkiaFontPreparationCache(), []
    def prepare(*args, **kwargs):
        calls.append(1)
        yield
    steps = cache.prepare(track, style, prepare_function=prepare)
    next(steps); steps.close()
    list(cache.prepare(track, style, prepare_function=prepare))
    list(cache.prepare(track, replace(style, fill_color='#2244CC', entry_anim='rise'), prepare_function=prepare))
    assert len(calls) == 2
    list(cache.prepare(track, replace(style, font_family='Changed'), prepare_function=prepare))
    assert len(calls) == 3
    cache.clear()
    list(cache.prepare(track, style, prepare_function=prepare))
    assert len(calls) == 4


def test_measurement_edits_reuse_font_discovery_but_not_geometry():
    from krok_helper.subtitle_render.engine.layout.plan.skia_cache import _style_geometry_signature
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme

    track, style = simple()
    scheme = SubtitleStyleScheme(font_family='Role')
    style = replace(style, custom_style_schemes={'lead': scheme}, ruby_font_size_px=45)
    key = SkiaFontPreparationCache.key(track, style)
    for edit in (dict(font_size_px=121), dict(stroke_width_px=37), dict(letter_spacing_px=12),
                 dict(custom_style_schemes={'lead': replace(scheme, font_size_px=123)})):
        other = replace(style, **edit)
        assert key == SkiaFontPreparationCache.key(track, other)
        assert _style_geometry_signature(style) != _style_geometry_signature(other)
    for edit in (dict(font_weight=713), dict(italic=True), dict(ruby_font_size_px=46),
                 dict(custom_style_schemes={'lead': replace(scheme, font_family='Changed')})):
        assert key != SkiaFontPreparationCache.key(track, replace(style, **edit))
    track.lines[0].chars[0] = replace(track.lines[0].chars[0], role_label='lead')
    assert key != SkiaFontPreparationCache.key(track, style)


def test_layout_variants_are_local_to_one_pass_and_source():
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    from krok_helper.subtitle_render.engine.layout.layout_context import layout_pass
    from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role_in_layout
    from krok_helper.subtitle_render.engine.text.font_slots import font_style_for_cell

    style = Style(custom_style_schemes={'lead': SubtitleStyleScheme(font_family='Role')},
                  font_family_latin='Latin')
    with layout_pass():
        role = style_for_role_in_layout(style, 'lead')
        with layout_pass():
            assert style_for_role_in_layout(style, 'lead') is role
            assert font_style_for_cell(role, 'A')[0].font_family == 'Latin'
            assert font_style_for_cell(role, '?')[0].font_family == 'Role'
            assert style_for_role_in_layout(replace(style), 'lead') is not role
    style.custom_style_schemes['lead'].font_family = 'Changed'
    with layout_pass():
        assert style_for_role_in_layout(style, 'lead').font_family == 'Changed'


def test_isolated_scene_matches_local_and_rejects_unknown_base(binary, scene):
    import json
    from krok_helper.subtitle_render.engine.text.font_preparation import iter_prepare_fonts
    from krok_helper.subtitle_render.native.skia_preparation_worker import PreparationWorker, capture_fonts
    from krok_helper.subtitle_render.native.skia_scene import prepare_skia_scene_ir

    track, style = scene
    list(iter_prepare_fonts(track, style, ()))
    fonts = capture_fonts(include_qt_names=True)
    options = dict(width=640, height=360, fps=60, executable=binary)
    compiler = SkiaSceneCompiler()
    expected = compiler.prepare(track, style, full_compile=prepare_skia_scene_ir, **options)
    worker = PreparationWorker(binary)
    try:
        data, accepted, patch = worker.compute(fonts, 'scene', track, style, options, None)
        assert accepted and not patch
        expected['skia_resource_id'] = accepted
        assert json.loads(data) == json.loads(json.dumps(expected))
        edited = replace(style, entry_anim='rise')
        _, resource, patch = worker.compute(fonts, 'scene', track, edited, options, accepted)
        assert patch and resource == accepted
        _, resource, patch = worker.compute(fonts, 'scene', track, edited, options, 'unknown')
        assert not patch and resource != accepted
    finally:
        worker.close()


def test_font_discovery_does_not_commit_inputs_changed_between_gui_ticks():
    track, style = simple()
    cache, calls = SkiaFontPreparationCache(), []
    def prepare(*args, **kwargs):
        calls.append(1)
        yield
    steps = cache.prepare(track, style, prepare_function=prepare)
    next(steps)
    track.lines[0].chars[0] = replace(track.lines[0].chars[0], text='W')
    list(steps)
    list(cache.prepare(track, style, prepare_function=prepare))
    assert len(calls) == 2


def _dispose_preview_canvas(canvas):
    # The scene and its fake Qt parent retain one another. Dispose them on the
    # GUI thread before the next test starts a worker or destroys a widget.
    from PyQt6.QtCore import QCoreApplication, QEvent
    canvas.deleteLater()
    QCoreApplication.sendPostedEvents(canvas, QEvent.Type.DeferredDelete)


def test_isolated_preview_discards_font_generation_changed_during_prepare(application):
    from types import SimpleNamespace
    from PyQt6.QtCore import QObject, pyqtSignal
    from krok_helper.subtitle_render.engine.text.font_capabilities import capabilities_generation
    from krok_helper.subtitle_render.frontend.preview.skia_quick_scene import SkiaQuickScene

    class Canvas(QObject):
        scene_prepared = pyqtSignal(object, bool, str)

        def reserve_scene(self, revision):
            return True

        def configure_scene(self, data, revision):
            pytest.fail("preview used obsolete fonts")

    canvas = Canvas()
    owner = SkiaQuickScene(canvas)
    revision = owner.set_scene(*simple())
    owner._timer.stop()
    owner._active_source, owner._pending = owner._pending, None
    owner._running = SimpleNamespace(fonts=SimpleNamespace(generation=capabilities_generation() - 1))
    owner._python_prepared(revision, b'{}', '')
    assert owner._pending is owner._active_source
    assert owner._timer.isActive()
    owner._timer.stop()
    _dispose_preview_canvas(canvas)


def test_quick_preview_refreshes_accepted_scene_once_after_font_reload(application, monkeypatch):
    from PyQt6.QtCore import QObject, QThreadPool, pyqtSignal
    from PyQt6.QtWidgets import QApplication
    from krok_helper.subtitle_render.frontend.preview import skia_quick_scene as quick

    class Canvas(QObject):
        scene_prepared = pyqtSignal(object, bool, str)

        def reserve_scene(self, revision):
            return True

        def configure_scene(self, data, revision):
            submitted.append(revision)
            return True

        def clear_scene(self, revision):
            pass

    app = QApplication.instance()
    submitted, calls = [], []
    monkeypatch.setattr(quick, "iter_prepare_fonts", lambda *a: iter(()))
    monkeypatch.setattr(quick, "prepare_skia_scene_ir", fake_compile(calls))
    canvas = Canvas()
    scene = quick.SkiaQuickScene(canvas)

    def finish():
        scene._prepare_fonts()
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()
        canvas.scene_prepared.emit(submitted[-1], True, "")

    try:
        scene.set_scene(*simple())
        finish()
        assert submitted == [1]
        for _ in range(3):
            app.fontDatabaseChanged.emit()
        app.processEvents()
        finish()
        assert submitted == [1, 2]
        assert len(calls) == 2
        app.fontDatabaseChanged.emit()
        scene.clear()
        app.processEvents()
        assert not scene._timer.isActive()
        assert scene._pending is None
    finally:
        scene.clear()
        QThreadPool.globalInstance().waitForDone(5000)
        _dispose_preview_canvas(canvas)


def test_quick_preview_drops_result_prepared_across_font_reload(application, monkeypatch):
    """A font reload supersedes both worker results and outstanding native replies."""
    from PyQt6.QtCore import QObject, QThreadPool, pyqtSignal
    from PyQt6.QtWidgets import QApplication
    from krok_helper.subtitle_render.frontend.preview import skia_quick_scene as quick

    class Canvas(QObject):
        scene_prepared = pyqtSignal(object, bool, str)

        def reserve_scene(self, revision):
            return True

        def configure_scene(self, data, revision):
            submitted.append(revision)
            return True

        def clear_scene(self, revision):
            pass

    app = QApplication.instance()
    submitted, calls, failures = [], [], []
    compile_scene = fake_compile(calls)

    def compile_once_stale(track, style, **options):
        if not calls:
            calls.append(style)
            raise RuntimeError("font is no longer prepared")
        return compile_scene(track, style, **options)

    monkeypatch.setattr(quick, "iter_prepare_fonts", lambda *a: iter(()))
    monkeypatch.setattr(quick, "prepare_skia_scene_ir", compile_once_stale)
    canvas = Canvas()
    scene = quick.SkiaQuickScene(canvas)
    scene.preparation_failed.connect(failures.append)
    pool = QThreadPool.globalInstance()
    try:
        scene.set_scene(*simple())
        scene._prepare_fonts()
        assert pool.waitForDone(5000)
        app.fontDatabaseChanged.emit()
        scene._timer.stop()  # Deliver the worker's result before the re-preparation.
        app.sendPostedEvents()
        assert scene._running is None
        assert failures == [] and submitted == []
        assert scene._timer.isActive()

        scene._prepare_fonts()
        assert pool.waitForDone(5000)
        app.processEvents()
        assert failures == [] and submitted == [2]

        # This time the old scene is already in the native renderer.
        error = "Skia P04: cannot read supplied font snapshot"
        app.fontDatabaseChanged.emit()
        canvas.scene_prepared.emit(2, False, error)
        assert failures == [] and scene._timer.isActive()
        scene._prepare_fonts()
        assert pool.waitForDone(5000)
        app.sendPostedEvents()
        assert submitted == [2, 3]

        # The same failure from the current revision must still reach the host.
        canvas.scene_prepared.emit(3, False, error)
        assert failures == [error]
    finally:
        scene.clear()
        pool.waitForDone(5000)
        _dispose_preview_canvas(canvas)


def test_quick_preview_reprepares_visible_scene_after_font_refresh(application):
    from PyQt6.QtCore import QObject, pyqtSignal
    from krok_helper.subtitle_render.frontend.preview.skia_quick_scene import SkiaQuickScene

    class Canvas(QObject):
        scene_prepared = pyqtSignal(object, bool, str)

        def reserve_scene(self, revision):
            return True

        def clear_scene(self, revision):
            return True

    canvas = Canvas()
    owner = SkiaQuickScene(canvas)
    track, style = simple()
    revision = owner.set_scene(track, style, width=640)
    owner._timer.stop()
    owner._active_source, owner._pending = owner._pending, None
    owner._finish_request()
    application.fontDatabaseChanged.emit()
    application.fontDatabaseChanged.emit()
    assert owner._timer.isActive()
    # Run the coalesced timer tick with a busy worker so the new request
    # stays observable without starting a real renderer.
    owner._running = object()
    owner._prepare_fonts()
    assert owner._pending == (revision + 1, track, style, {"width": 640})
    owner._running = None
    owner.clear()
    application.fontDatabaseChanged.emit()
    application.processEvents()
    assert owner._pending is None and not owner._timer.isActive()
    _dispose_preview_canvas(canvas)


def test_quick_preview_waits_for_current_ack_and_recovers_lost_geometry(application, monkeypatch):
    import json
    from PyQt6.QtCore import QCoreApplication, QObject, QThreadPool, pyqtSignal
    from krok_helper.subtitle_render.frontend.preview import skia_quick_scene as quick
    class Canvas(QObject):
        scene_prepared = pyqtSignal(object, bool, str)
        def __init__(self):
            super().__init__()
            self.requests = []
        def reserve_scene(self, revision): return True
        def configure_scene(self, data, revision):
            self.requests.append((revision, json.loads(data)))
            return True
        def clear_scene(self, revision): return True
    calls = []
    monkeypatch.setattr(quick, 'iter_prepare_fonts', lambda *a: iter(()))
    monkeypatch.setattr(quick, 'prepare_skia_scene_ir', fake_compile(calls))
    canvas = Canvas()
    owner = quick.SkiaQuickScene(canvas)
    pool = QThreadPool.globalInstance()
    track, style = simple()
    def finish():
        owner._prepare_fonts()
        assert pool.waitForDone(5000)
        QCoreApplication.processEvents()
        return canvas.requests[-1]
    try:
        owner.set_scene(track, style)
        old_revision, _ = finish()
        owner.set_scene(track, replace(style, entry_anim='rise'))
        revision, request = finish()
        assert not request.get('skia_update') and len(calls) == 2
        canvas.scene_prepared.emit(old_revision, True, '')
        canvas.scene_prepared.emit(revision, True, '')
        owner.set_scene(track, replace(style, entry_anim='slide_in'))
        revision, request = finish()
        assert request['skia_update'] and len(calls) == 2
        canvas.scene_prepared.emit(revision, False, 'geometry retired')
        retry_revision, request = finish()
        assert retry_revision > revision and not request.get('skia_update')
        assert calls[-1].entry_anim == 'slide_in' and len(calls) == 3
        canvas.scene_prepared.emit(retry_revision, True, '')
        # Dragging a number of the visualizer: the picture under way is finished before the latest is taken up.
        owner.set_scene(track, replace(style, entry_anim='slide_in'), audio_visualizer=_visualizer())
        first, request = finish()
        for x in (0.1, 0.2, 0.3):
            assert owner.set_scene(track, replace(style, entry_anim='slide_in'), audio_visualizer=_visualizer(offset_x=x)) == first
        assert request['audio_visualizer']['offset_x'] == 0.0
        canvas.scene_prepared.emit(first, True, '')
        latest, request = finish()
        assert latest == first + 1 and request['audio_visualizer']['offset_x'] == 0.3
        owner.set_scene(track, replace(style, entry_anim='slide_in'), audio_visualizer=_visualizer(offset_x=0.5))
        owner.set_scene(track, style, audio_visualizer=_visualizer(offset_x=0.5))  # Anything else does not wait.
        newest, request = finish()
        assert newest == latest + 1 and calls[-1] == style
        canvas.scene_prepared.emit(latest, True, '')
        canvas.scene_prepared.emit(newest, True, '')
        assert owner._held is None and owner._requested is None
    finally:
        owner.clear()
        pool.waitForDone(5000)
        _dispose_preview_canvas(canvas)


def new_rgb(style, color):
    colors = effective_karaoke_colors(style)
    colors = replace(colors, after=replace(colors.after, text=replace(colors.after.text, mode='solid', color=color)))
    return replace(style, karaoke_colors=colors)


def test_equal_colors_in_independent_layers_do_not_alias_on_update():
    track, style = simple()
    palette = copy.deepcopy(effective_karaoke_colors(style))
    palette.before.text = replace(palette.before.text, color='#123456')
    palette.after.text = replace(palette.after.text, color='#123456')
    style = replace(style, karaoke_colors=palette)
    compiler, calls = SkiaSceneCompiler(), []
    build = fake_compile(calls)
    first = compiler.prepare(track, style, full_compile=build)
    compiler.accept(first['skia_resource_id'])
    changed = new_rgb(style, '#987654')
    assert not compiler.prepare(track, changed, full_compile=build).get('skia_update')
    assert len(calls) == 2


@pytest.mark.parametrize('target', ['raster', 'gpu'])
@pytest.mark.parametrize('dpr', [1, 1.5])
def test_direct_updates_match_fresh_scene_pixels(binary, scene, target, dpr):
    track, style = scene
    style = replace(style, ruby_karaoke_colors=None, ruby_colors_follow_main=True,
                    stroke_width_px=3, stroke2_enabled=True, stroke2_width_px=2)
    list(iter_prepare_skia_fallbacks(track, style))
    options = dict(width=640, height=360, fps=60, dpr=dpr)
    looks = [replace(style, entry_anim='slide_in', exit_anim='slide_out'), replace(style, entry_anim='rise'),
             new_rgb(style, '#3344CC'), new_rgb(style, '#CC6633'), replace(style, entry_anim='fade')]
    with SkiaRendererProcess(binary, selection=selection(target)) as warm:
        initial = warm.configure(track, style, **options)
        for generation, look in enumerate(looks, 1):
            configured = warm.configure(track, look, **options)
            assert configured['incremental'], configured
            assert configured['skia_resource_id'] == initial['skia_resource_id']
            actual, _ = collect(warm, [0, 100, 700, 1600, 2999], generation=generation)
            with SkiaRendererProcess(binary, selection=selection(target)) as fresh:
                fresh.configure(track, look, **options)
                expected, _ = collect(fresh, [0, 100, 700, 1600, 2999])
            assert np.array_equal(actual, expected), (target, dpr, look.entry_anim)


@pytest.mark.parametrize('target', ['raster', 'gpu'])
def test_lost_native_base_retries_full_and_invalid_update_preserves_frame(binary, scene, target):
    from krok_helper.subtitle_render.native.sidecar import NativeRendererError
    track, style = scene
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        initial = process.configure(track, style, width=640, height=360, fps=60)
        before, _ = collect(process, [700])
        process._send({'cmd': 'configure', 'ir': {'skia_update': True,
            'skia_resource_id': initial['skia_resource_id'], 'colors': [], 'animations': []}})
        with pytest.raises(NativeRendererError):
            process._expect_ok(process._read_until_event('configured'))
        after, _ = collect(process, [700], generation=2)
        assert np.array_equal(before, after)
        send = process._send
        def drop_once(request):
            if request.get('ir', {}).get('skia_update'):
                request = copy.deepcopy(request)
                request['ir']['skia_resource_id'] = 'retired'
            return send(request)
        process._send = drop_once
        result = process.configure(track, replace(style, entry_anim='rise'), width=640, height=360, fps=60)
        assert not result['incremental']
        assert result['skia_resource_id'] != initial['skia_resource_id']


@pytest.mark.parametrize('target', ['raster', 'gpu'])
@pytest.mark.parametrize('composition', ['glow', 'lower', 'scanline', 'particles', 'vertical',
                                         'gradient', 'title', 'multiple', 'ruby_role_glow'])
def test_ordinary_animation_updates_keep_composed_effects_exact(binary, scene, target, composition):
    from test_subtitle_skia_protocol import solid_title
    track, style = scene
    options = dict(width=640, height=360, fps=60)
    if composition == 'glow':
        track.lines[0].chars = [replace(char, role_label=None) for char in track.lines[0].chars]
        style = replace(style, decoration_kind='glow', glow_before_radius_px=8, glow_after_radius_px=10)
    elif composition == 'lower': style = replace(style, lower_ruby_enabled=True)
    elif composition == 'scanline': style = replace(style, scanline_enabled=True)
    elif composition == 'particles': style = replace(style, sing_fx='petal', fx_particle_count=3)
    elif composition == 'vertical': style = replace(style, vertical=True)
    elif composition == 'gradient':
        palette = effective_karaoke_colors(style)
        fill = replace(palette.after.text, mode='gradient_horizontal',
                       start_color='#CC3344', end_color='#33BBCC', gradient_stops=[(0, '#CC3344'), (100, '#33BBCC')])
        style = replace(style, karaoke_colors=replace(palette, after=replace(palette.after, text=fill)))
    elif composition == 'title':
        track.meta.artist = 'A'
        style = replace(style, title_overlays=[solid_title(style)])
    elif composition == 'multiple': options['extra_tracks'] = [copy.deepcopy(track)]
    elif composition == 'ruby_role_glow':
        track.lines[0].chars[1] = replace(track.lines[0].chars[1], role_label='lead')
        role = replace(style.custom_style_schemes['lead'], decoration_kind='glow',
                       glow_before_radius_px=6, glow_after_radius_px=8)
        style = replace(style, custom_style_schemes={'lead': role})
    list(iter_prepare_skia_fallbacks(track, style, options.get('extra_tracks', ())))
    with SkiaRendererProcess(binary, selection=selection(target)) as warm:
        warm.configure(track, style, **options)
        for generation, (entry, exit) in enumerate([('slide_in', 'slide_out'), ('rise', 'rise')], 1):
            look = replace(style, entry_anim=entry, exit_anim=exit)
            configured = warm.configure(track, look, **options)
            assert configured['incremental'] == (composition != 'ruby_role_glow'), composition
            actual, _ = collect(warm, [0, 150, 700, 1600, 2999], generation=generation)
            with SkiaRendererProcess(binary, selection=selection(target)) as fresh:
                fresh.configure(track, look, **options)
                expected, _ = collect(fresh, [0, 150, 700, 1600, 2999])
            assert np.array_equal(actual, expected), (composition, entry)


@pytest.mark.parametrize('target', ['raster', 'gpu'])
@pytest.mark.parametrize('layer', ['text', 'stroke', 'shadow', 'glow'])
def test_solid_layer_rgb_updates_preserve_alpha_outlines_and_decorations(binary, scene, target, layer):
    from krok_helper.subtitle_render.domain.paint import PaintFill
    track, style = scene
    palette = copy.deepcopy(effective_karaoke_colors(style))
    for phase, state in enumerate((palette.before, palette.after)):
        for index, name in enumerate(('text', 'stroke', 'stroke2', 'shadow', 'glow')):
            setattr(state, name, PaintFill(color=f'#80{30+phase*70+index*8:02X}{80+index*9:02X}CC'))
    style = replace(style, karaoke_colors=palette, ruby_karaoke_colors=None, ruby_colors_follow_main=True,
                    stroke_width_px=3, stroke2_enabled=True, stroke2_width_px=2,
                    decoration_kind='both', glow_before_radius_px=6, glow_after_radius_px=8)
    changed_palette = copy.deepcopy(palette)
    setattr(changed_palette.after, layer, replace(getattr(changed_palette.after, layer), color='#80CC5577'))
    changed = replace(style, karaoke_colors=changed_palette)
    options = dict(width=640, height=360, fps=60)
    with SkiaRendererProcess(binary, selection=selection(target)) as warm:
        warm.configure(track, style, **options)
        assert warm.configure(track, changed, **options)['incremental']
        actual, _ = collect(warm, [100, 700, 1500, 2999])
        with SkiaRendererProcess(binary, selection=selection(target)) as fresh:
            fresh.configure(track, changed, **options)
            expected, _ = collect(fresh, [100, 700, 1500, 2999])
        assert np.array_equal(actual, expected), layer


def _visualizer(**changes):
    return {'schema': 1, 'preset': 'neon_ring', 'offset_x': 0.0, 'song_info': None} | changes


def test_visualizer_change_is_sent_alone():
    track, style = simple()
    compiler, calls = SkiaSceneCompiler(), []
    build = fake_compile(calls)
    first = compiler.prepare(track, style, full_compile=build, audio_visualizer=_visualizer())
    compiler.accept(first['skia_resource_id'])
    moved = _visualizer(offset_x=0.25)
    update = compiler.prepare(track, style, full_compile=build, audio_visualizer=moved)
    assert len(calls) == 1 and update['skia_update'] and update['skia_resource_id'] == first['skia_resource_id']
    assert update['audio_visualizer'] == moved
    assert 'colors' not in update and 'animations' not in update
    hidden = compiler.prepare(track, style, full_compile=build, audio_visualizer=None)
    assert len(calls) == 1 and hidden['skia_update'] and hidden['audio_visualizer'] is None


@pytest.mark.parametrize('change', [dict(style=dict(entry_anim='rise')),
    dict(visualizer=_visualizer(song_info={'title': 'New', 'offset_y': 0.0, 'scale': 1.0}))])
def test_visualizer_change_beside_others_compiles_everything(change):
    track, style = simple()
    compiler, calls = SkiaSceneCompiler(), []
    build = fake_compile(calls)
    first = compiler.prepare(track, style, full_compile=build, audio_visualizer=_visualizer())
    compiler.accept(first['skia_resource_id'])
    result = compiler.prepare(track, replace(style, **change.get('style', {})), full_compile=build,
                              audio_visualizer=change.get('visualizer', _visualizer(offset_x=0.25)))
    assert not result.get('skia_update') and len(calls) == 2


@pytest.mark.parametrize('target', ['raster', 'gpu'])
def test_visualizer_updates_match_fresh_scene_pixels(binary, scene, tmp_path, target):
    from test_subtitle_audio_visualizer import _scene as visualizer_scene

    track, style, *_ = scene
    options = dict(width=480, height=270, fps=60, duration_ms=4_000)
    ir = visualizer_scene(tmp_path, show_song_info=True, song_title='A', song_artist='B').to_ir()
    moved = copy.deepcopy(ir) | {'offset_x': 0.2, 'rotation': 20.0, 'scale': 0.7}
    moved['song_info'] = moved['song_info'] | {'offset_y': -0.3, 'scale': 1.4}
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, audio_visualizer=ir, **options)
        base = collect(process, [2_600])[0][0]
        process.configure(track, style, audio_visualizer=moved, **options)
        updated = collect(process, [2_600])[0][0]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        process.configure(track, style, audio_visualizer=moved, **options)
        fresh = collect(process, [2_600])[0][0]
    assert not np.array_equal(base, updated)
    assert np.array_equal(updated, fresh)
