from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from threading import Event, get_ident
import os
import time

import pytest
from PyQt6.QtCore import QThread, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QPushButton

from krok_helper.subtitle_render.domain.models import TITLE_SCHEME_NAME, Style, StylePreset, SubtitleStyleScheme, style_from_dict
from krok_helper.subtitle_render.settings.preferences import (
    AppPreferenceSaveInput, load_app_style_preferences, prepare_app_preferences,
)
from krok_helper.subtitle_render.settings.save_runtime import AppPreferenceSaveRuntime, value_snapshot
from krok_helper.subtitle_render.settings.store import SubtitleRenderSettingsStore


class Backend:
    def __init__(self):
        self.data = {'unknown_future_field': {'keep': True}}
        self.entered = Event()
        self.release = Event()
        self.release.set()
        self.writes = []
        self.fail = False

    def load(self):
        return deepcopy(self.data)

    def save(self, data):
        self.entered.set()
        if not self.release.wait(5):
            raise TimeoutError('test did not release writer')
        if self.fail:
            raise OSError('simulated disk failure')
        self.data = deepcopy(data)
        self.writes.append((get_ident(), deepcopy(data)))


class Provider:
    def __init__(self):
        self.backend = Backend()
        self.accepted = []

    def load(self):
        return self.backend.load()

    def save(self, data):
        self.backend.save(data)

    def background_backend(self):
        return self.backend

    def accept_background_preferences(self, data, baseline):
        self.accepted.append((QThread.currentThread(), data, baseline))


def values(**changes):
    return replace(AppPreferenceSaveInput(
        app_default_style=Style(), project_style=Style(), layout_assignment=None,
        subtitle_loading_defaults={}, style_presets={}, screen={},
        auto_chorus_role='', auto_chorus_begin_chars='(', auto_chorus_end_chars=')',
        auto_chorus_overwrite=False, selected_scheme_key='global',
        preview_splitter_ratio=0.4, auto_save_enabled=True,
        auto_save_interval_minutes=5, project_backup_count=5,
    ), **changes)


def _projection_host(channel):
    from krok_helper.subtitle_render.settings.save_runtime import _ProjectionProcess, PreferenceSnapshot

    processor = _ProjectionProcess()
    processor.compute({}, PreferenceSnapshot(values(), {}), prepare_app_preferences)
    channel.send(processor.executor.submit(os.getpid).result(timeout=20))
    if channel.recv():
        processor.shutdown()
    else:
        os._exit(77)


@pytest.mark.skipif(os.name != "nt", reason="Windows spawn parent handle")
@pytest.mark.parametrize("clean", [True, False])
def test_preference_worker_exits_with_host(clean):
    import multiprocessing as mp
    import psutil

    ctx = mp.get_context("spawn")
    channel, child = ctx.Pipe()
    host = ctx.Process(target=_projection_host, args=(child,))
    host.start()
    child.close()
    worker = None
    try:
        assert channel.poll(30)
        worker = psutil.Process(channel.recv())
        assert worker.ppid() == host.pid
        channel.send(clean)
        host.join(10)
        assert host.exitcode == (0 if clean else 77)
        worker.wait(timeout=10)
    finally:
        channel.close()
        if host.is_alive():
            host.terminate()
            host.join(5)
        if worker is not None and worker.is_running() and worker.ppid() == host.pid:
            worker.terminate()
            worker.wait(timeout=5)
        host.close()


@pytest.mark.parametrize("cancel", [True, False])
def test_initial_preferences_only_adopt_detached_data_on_gui_thread(monkeypatch, cancel):
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow

    app = QApplication.instance() or QApplication([])
    provider = Provider()
    owner = get_ident()
    read_threads = []
    original = provider.backend.load

    def load():
        read_threads.append(get_ident())
        return original()

    monkeypatch.setattr(provider.backend, "load", load)
    steps = SubtitleRenderWindow.prepare_preferences(provider)
    work = next(steps)
    prepared = work.result(timeout=15)
    assert len(read_threads) == 1 and read_threads[0] != owner
    assert not provider.accepted
    if cancel:
        steps.close()
        assert not provider.accepted
        return
    with pytest.raises(StopIteration) as done:
        next(steps)
    assert done.value.value is prepared
    [(thread, host, baseline)] = provider.accepted
    assert thread is app.thread()
    host["unknown_future_field"]["keep"] = False
    assert baseline["unknown_future_field"]["keep"]
    assert prepared.data["unknown_future_field"]["keep"]
    assert prepared.snapshots["layout_presets"] == prepared.loaded.layout_presets
    assert prepared.snapshots["layout_presets"] is not prepared.loaded.layout_presets


def test_last_initial_file_directory_survives_unrelated_preference_save(tmp_path):
    directory = str(tmp_path)
    saved = prepare_app_preferences(
        {}, values(last_initial_file_directory=directory)
    ).data
    assert saved["last_initial_file_directory"] == directory
    assert prepare_app_preferences(saved, values()).data["last_initial_file_directory"] == directory


@pytest.mark.parametrize("previous_scope", [None, "line", "canvas", "glyph"])
def test_gradient_scope_app_default_migrates_once_and_remembers_manual_choice(previous_scope):
    """旧软件默认和工程遵守同一规则：缺字段用单字，显式范围按原值读。"""
    gradient = {"mode": "gradient_radial", "start_color": "#123456", "future_paint_key": 7}
    if previous_scope is not None:
        gradient["gradient_space"] = previous_scope
    colors = {"after": {"text": gradient, "glow": {"mode": "material", "gradient_space": "line"}}}
    raw = {"style": {
        "karaoke_colors": colors, "ruby_karaoke_colors": colors,
        "custom_style_schemes": {TITLE_SCHEME_NAME: {"karaoke_colors": colors}},
    }}
    before = deepcopy(raw)
    migrated = load_app_style_preferences(raw)
    assert migrated.changed
    style = migrated.style
    expected = previous_scope or "glyph"
    assert style.karaoke_colors.after.glow.gradient_space == "line"
    assert style.karaoke_colors.after.text.start_color == "#123456"
    assert style.ruby_karaoke_colors.after.text.gradient_space == expected
    assert style.custom_style_schemes[TITLE_SCHEME_NAME].karaoke_colors.after.text.gradient_space == expected
    assert style.karaoke_colors.after.text.gradient_space == expected
    from krok_helper.subtitle_render.settings.layout_presets import style_for_new_project

    assert style_for_new_project(style, []).karaoke_colors.after.text.gradient_space == expected
    # 同一数据作为已保存工程打开仍按工程自有范围解释，偏好加载也不原地改写来源。
    assert style_from_dict(raw["style"], legacy_project=True).karaoke_colors.after.text.gradient_space == (
        previous_scope or "glyph"
    )
    assert raw == before
    first = prepare_app_preferences(raw, values(app_default_style=style)).data
    style.karaoke_colors.after.text.gradient_space = "line"
    second = prepare_app_preferences(first, values(app_default_style=style)).data
    assert second["style"]["karaoke_colors"]["after"]["text"]["future_paint_key"] == 7
    assert load_app_style_preferences(second).style.karaoke_colors.after.text.gradient_space == "line"


@pytest.mark.parametrize("follow_main", [False, True])
def test_legacy_gradient_default_preserves_ruby_colors_and_inheritance(follow_main):
    """只有旧版起止色时，保留已有渐变颜色及注音跟随设置。"""
    migrated = load_app_style_preferences({"style": {
        "fill_gradient_enabled": True, "fill_gradient_start_color": "#112233",
        "fill_gradient_end_color": "#445566", "ruby_color": "#888888",
        "ruby_colors_follow_main": follow_main,
        "custom_style_schemes": {TITLE_SCHEME_NAME: {"fill_gradient_enabled": True}},
    }}).style
    after = migrated.karaoke_colors.after.text
    assert after.gradient_space == "glyph"
    assert (after.start_color, after.end_color) == ("#112233", "#445566")
    assert migrated.custom_style_schemes[TITLE_SCHEME_NAME].karaoke_colors.after.text.gradient_space == "glyph"
    assert migrated.ruby_colors_follow_main is follow_main
    if follow_main:
        assert migrated.ruby_karaoke_colors is None
    else:
        assert migrated.ruby_karaoke_colors.after.text.color == "#888888"


def test_new_project_and_legacy_color_pair_use_glyph_scope():
    """新建工程和只存起止色的老工程都应在打开面板前得到单字画笔。"""
    from krok_helper.subtitle_render.engine.style.style_semantics import effective_karaoke_colors
    from krok_helper.subtitle_render.settings.layout_presets import style_for_new_project

    fresh = style_for_new_project(load_app_style_preferences({}).style, [])
    assert effective_karaoke_colors(fresh).after.text.gradient_space == "glyph"
    old = style_from_dict({
        "fill_gradient_enabled": True, "fill_gradient_start_color": "#112233",
        "fill_gradient_end_color": "#445566",
    }, legacy_project=True)
    fill = effective_karaoke_colors(old).after.text
    assert (fill.start_color, fill.end_color, fill.gradient_space) == ("#112233", "#445566", "glyph")


def cpu_heavy_prepare(existing, snapshot):
    deadline = time.perf_counter() + 0.4
    while time.perf_counter() < deadline:
        pass
    result = prepare_app_preferences(existing, snapshot)
    result.data['worker_pid'] = os.getpid()
    return result


def wait_until(predicate):
    for _ in range(500):
        if predicate():
            return
        QTest.qWait(10)
    raise AssertionError('queued save did not finish')


def test_snapshot_detaches_models_containers_and_preserves_shared_values():
    style = Style()
    preset = StylePreset(name='preset', preset_id='p', scheme=SubtitleStyleScheme())
    source = values(project_style=style, app_default_style=style, style_presets={'p': preset})
    copied = value_snapshot(source)
    assert copied == source
    assert copied.project_style is copied.app_default_style
    assert copied.project_style is not style
    assert copied.project_style.layouts is not style.layouts
    assert copied.style_presets['p'].scheme is not preset.scheme
    cycle = []
    cycle.append(cycle)
    assert value_snapshot(cycle)[0][0] is not cycle
    with pytest.raises(TypeError, match='Qt objects'):
        value_snapshot(QTimer())


def test_slow_writer_keeps_gui_live_coalesces_and_detaches_latest_snapshot():
    provider = Provider()
    runtime = AppPreferenceSaveRuntime(SubtitleRenderSettingsStore(provider))
    completed = []
    runtime.completed.connect(lambda revision, *_: completed.append(revision))
    backend = provider.backend
    backend.release.clear()
    button = QPushButton()
    clicks, beats = [], []
    button.clicked.connect(lambda: clicks.append(True))
    timer = QTimer()
    timer.setInterval(5)
    timer.timeout.connect(lambda: beats.append(True))
    timer.start()
    try:
        runtime.submit(values(preview_splitter_ratio=0.3), {}, prepare=prepare_app_preferences)
        assert backend.entered.wait(2)
        runtime.submit(values(preview_splitter_ratio=0.4), {}, prepare=prepare_app_preferences)
        latest = values(preview_splitter_ratio=0.6, guide_replacement={'nested': {'value': 1}})
        runtime.submit(latest, {'clip': {'path': 'original'}}, prepare=prepare_app_preferences)
        latest.guide_replacement['nested']['value'] = 2
        QTest.qWait(60)
        button.click()
        assert clicks == [True] and len(beats) >= 2
        assert completed == []
    finally:
        backend.release.set()
        runtime.drain()
        timer.stop()
    assert completed == [1, 3]
    assert [row['preview_splitter_ratio'] for _, row in backend.writes] == [0.3, 0.6]
    assert all(thread != get_ident() for thread, _ in backend.writes)
    assert backend.data['unknown_future_field'] == {'keep': True}
    assert backend.data['roll_defaults'] == {'clip': {'path': 'original'}}
    assert runtime.running is None and runtime.pending is None
    assert all(thread == QApplication.instance().thread() for thread, _, _ in provider.accepted)
    data, baseline = provider.accepted[-1][1:]
    data['unknown_future_field']['keep'] = False
    assert baseline['unknown_future_field']['keep'] is True
    QApplication.processEvents()  # Late queued completion must not adopt twice.
    assert completed == [1, 3]


def test_unknown_provider_stays_on_its_gui_thread():
    backend = Backend()
    runtime = AppPreferenceSaveRuntime(SubtitleRenderSettingsStore(backend))
    runtime.submit(values(), {}, prepare=prepare_app_preferences)
    assert backend.writes[0][0] == get_ident()
    assert runtime.running is None


def test_queued_library_delete_uses_last_committed_local_snapshot():
    provider = Provider()
    runtime = AppPreferenceSaveRuntime(SubtitleRenderSettingsStore(provider))
    backend = provider.backend
    preset = StylePreset(name='temporary', preset_id='p', scheme=SubtitleStyleScheme())
    from krok_helper.subtitle_render.settings.preferences import style_presets_to_dict
    remote = replace(preset, name='remote', preset_id='remote')
    backend.data['style_presets'] = style_presets_to_dict({'remote': remote})
    backend.release.clear()
    try:
        runtime.submit(values(style_presets={'p': preset}, style_presets_baseline={}),
                       {}, prepare=prepare_app_preferences)
        assert backend.entered.wait(2)
        runtime.submit(values(style_presets={}, style_presets_baseline={}),
                       {}, prepare=prepare_app_preferences)
    finally:
        backend.release.set()
        runtime.drain()
    assert {row['id'] for row in backend.writes[0][1]['style_presets']} == {'remote', 'p'}
    assert [row['id'] for row in backend.data['style_presets']] == ['remote']


def test_cached_library_snapshot_detects_edits_in_the_same_source_container():
    provider = Provider()
    runtime = AppPreferenceSaveRuntime(SubtitleRenderSettingsStore(provider))
    source = {'p': StylePreset(name='before', preset_id='p', scheme=SubtitleStyleScheme())}
    provider.backend.release.clear()
    try:
        runtime.submit(values(style_presets=source), {}, prepare=prepare_app_preferences)
        first = runtime.running.snapshot.values.style_presets
        source['p'] = replace(source['p'], name='after')
        runtime.submit(values(style_presets=source), {}, prepare=prepare_app_preferences)
        assert first['p'].name == 'before'
        assert runtime.pending[1].values.style_presets['p'].name == 'after'
        assert runtime.pending[1].values.style_presets is not source
    finally:
        provider.backend.release.set()
        runtime.drain()
    assert [row[1]['style_presets'][0]['name'] for row in provider.backend.writes] == ['before', 'after']


def test_unchanged_library_projection_keeps_remote_rows_unknown_fields_and_input_ownership():
    from krok_helper.subtitle_render.settings.preferences import style_presets_to_dict
    preset = StylePreset(name='remote', preset_id='remote', scheme=SubtitleStyleScheme())
    rows = style_presets_to_dict({'remote': preset})
    rows[0]['future_field'] = {'preserve': [1, 2]}
    existing = {'style_presets': rows, 'future_namespace': {'nested': [3]}}
    original = deepcopy(existing)
    result = prepare_app_preferences(existing, values(style_presets=[], style_presets_baseline=[]))
    assert existing == original
    assert list(result.style_presets) == ['remote']
    assert result.data['style_presets'] == rows
    result.data['style_presets'][0]['future_field']['preserve'].append(9)
    result.data['future_namespace']['nested'].append(4)
    assert existing == original


def test_process_projection_keeps_actual_widget_painting_during_cpu_work():
    provider = Provider()
    provider.backend.isolate_projection = True
    runtime = AppPreferenceSaveRuntime(SubtitleRenderSettingsStore(provider))
    paints = []

    class Button(QPushButton):
        def paintEvent(self, event):
            super().paintEvent(event)
            paints.append(time.perf_counter())

    button = Button()
    button.show()
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: button.setText(str(time.perf_counter())))
    try:
        runtime.submit(values(), {}, prepare=prepare_app_preferences)
        runtime.drain()  # Warm spawn before measuring the CPU-bound interval.
        QTest.qWait(20)
        paints.clear()
        timer.start()
        runtime.submit(values(), {}, prepare=cpu_heavy_prepare)
        QTest.qWait(180)
        assert runtime.running is not None
        assert len(paints) >= 4
        runtime.drain()
        assert provider.backend.data['worker_pid'] != os.getpid()
    finally:
        timer.stop()
        button.close()
        runtime.shutdown()


@pytest.fixture
def window():
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow
    provider = Provider()
    widget = SubtitleRenderWindow.for_embedding(settings_provider=provider)
    widget._preference_save_runtime.drain()
    yield widget, provider
    provider.backend.release.set()
    widget._project_dirty = False
    widget.close()


def test_completion_does_not_replace_an_edit_made_before_next_debounce(window):
    widget, provider = window
    backend = provider.backend
    backend.entered.clear()
    backend.release.clear()
    widget._app_default_style = replace(widget._app_default_style, lit_size=43)
    widget._save_persisted_state()
    try:
        assert backend.entered.wait(2)
        widget._app_default_style = replace(widget._app_default_style, lit_size=79)
        widget._schedule_persisted_state_save()
        backend.release.set()
        wait_until(lambda: widget._preference_save_runtime.running is None)
        assert widget._app_default_style.lit_size == 79
        assert widget._persisted_state_dirty
        widget._flush_persisted_state_save()
        widget._preference_save_runtime.drain()
        assert provider.backend.data['style']['lit_size'] == 79
    finally:
        backend.release.set()


def test_failed_save_remains_dirty_and_retries_without_adopting_failed_baseline(window):
    widget, provider = window
    accepted = len(provider.accepted)
    provider.backend.fail = True
    widget._save_persisted_state()
    widget._preference_save_runtime.drain()
    assert widget._persisted_state_dirty
    assert widget._persisted_state_save_timer.isActive()
    assert len(provider.accepted) == accepted
    provider.backend.fail = False
    widget._flush_persisted_state_save()
    widget._preference_save_runtime.drain()
    assert not widget._persisted_state_dirty
    assert len(provider.accepted) == accepted + 1


def test_debounced_library_delete_after_stale_completion_is_persisted(window):
    widget, provider = window
    backend = provider.backend
    original = dict(widget._style_presets)
    preset = StylePreset(name='temporary', preset_id='p', scheme=SubtitleStyleScheme())
    backend.entered.clear()
    backend.release.clear()
    widget._style_presets = {**original, 'p': preset}
    widget._save_persisted_state()
    try:
        assert backend.entered.wait(2)
        widget._style_presets = original
        widget._schedule_persisted_state_save()
        backend.release.set()
        wait_until(lambda: widget._preference_save_runtime.running is None)
        widget._flush_persisted_state_save()
        widget._preference_save_runtime.drain()
        assert 'p' not in {row['id'] for row in backend.data['style_presets']}
    finally:
        backend.release.set()


def test_shutdown_drains_last_pending_edit(window):
    widget, provider = window
    backend = provider.backend
    widget._app_default_style = replace(widget._app_default_style, lit_size=47)
    widget._save_persisted_state()
    widget._app_default_style = replace(widget._app_default_style, lit_size=81)
    widget._schedule_persisted_state_save()
    widget.shutdown_for_host_exit()
    assert backend.data['style']['lit_size'] == 81
    assert widget._preference_save_runtime.running is None


def test_real_bridge_background_save_preserves_other_namespaces_and_host_baseline():
    from krok_helper import settings
    from krok_helper.subtitle_render.settings.bridge import KrokHelperSubtitleRenderSettingsBridge
    original = settings.AppSettings(ffmpeg_dir='keep/ffmpeg', lyrics_timing={'keep': True})
    settings.save_app_settings(original)
    host = settings.load_app_settings()
    bridge = KrokHelperSubtitleRenderSettingsBridge(host, lambda: pytest.fail('GUI callback'))
    runtime = AppPreferenceSaveRuntime(SubtitleRenderSettingsStore(bridge))
    runtime.submit(values(preview_splitter_ratio=0.6), {}, prepare=prepare_app_preferences)
    runtime.drain()
    assert host.subtitle_render['preview_splitter_ratio'] == 0.6
    assert settings.load_app_settings().lyrics_timing == {'keep': True}
    # The host's later ordinary save must not mistake adopted data for an edit.
    settings.write_app_settings_namespace('subtitle_render', {'external': True})
    host.ffmpeg_dir = 'changed/ffmpeg'
    settings.save_app_settings(host)
    loaded = settings.load_app_settings()
    assert loaded.subtitle_render == {'external': True}
    assert loaded.ffmpeg_dir == 'changed/ffmpeg'
    runtime.shutdown()
