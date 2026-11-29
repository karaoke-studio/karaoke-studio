"""Reusable metrics must preserve snapshots, bounded memory and process liveness."""
import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from krok_helper.subtitle_render.native import skia_text
from krok_helper.subtitle_render.native.backend import NativeRendererError
from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsSession


@pytest.fixture
def processes(monkeypatch):
    # Load the production compiler before substituting its dependency; otherwise
    # its module-level import would retain this fake after monkeypatch teardown.
    from krok_helper.subtitle_render.native import skia_scene  # noqa: F401

    created = []

    class Process:
        def __init__(self, executable):
            self.executable = executable
            self.running = False
            self.calls = []
            self.fail = False
            self.entered = None
            self.unblock = None
            created.append(self)

        def start(self):
            self.running = True

        @property
        def is_running(self):
            return self.running

        def measure(self, fonts, runs):
            self.calls.append(copy.deepcopy((fonts, runs)))
            if self.entered is not None:
                self.entered.set()
                assert self.unblock.wait(5)
            if self.fail or not self.running:
                raise NativeRendererError('metrics failed')
            return [{'snapshot': copy.deepcopy(runs)}]

        def close(self):
            self.running = False

        def abort(self, **kwargs):
            self.running = False
            if self.unblock is not None:
                self.unblock.set()

    monkeypatch.setattr(skia_text, 'SkiaTextMetricsProcess', Process)
    return created


def request(text='A'):
    return ({'main': {'path': 'font.ttf', 'sha256': 'a' * 64, 'face_index': 0, 'axes': {}}},
            [{'font_ids': ['main'], 'size': 48, 'cells': [text]}])


def test_scene_borrows_reuse_connection_and_isolate_returned_snapshots(processes):
    session = SkiaTextMetricsSession('renderer')
    try:
        with session.borrow() as metrics:
            first = metrics.measure(*request())
            expected = copy.deepcopy(first)
            first[0]['snapshot'][0]['cells'].append('changed')
        with ThreadPoolExecutor(max_workers=1) as worker:
            def another_scene():
                with session.borrow() as metrics:
                    hit = metrics.measure(*request())
                    metrics.measure(*request('W'))
                    return hit
            assert worker.submit(another_scene).result(timeout=5) == expected
        assert len(processes) == 1 and len(processes[0].calls) == 2
    finally:
        session.close()
    assert not processes[0].running and session._cache_bytes == 0
    with pytest.raises(NativeRendererError):
        session.measure(*request())


@pytest.mark.parametrize('change', [
    'digest', 'face', 'axes', 'size', 'bold', 'italic', 'stretch', 'language',
    'chain', 'font_options', 'mixed', 'notdef', 'cells',
])
def test_all_font_instance_and_shaping_inputs_invalidate_measurements(processes, change):
    fonts, runs = request()
    changed_fonts, changed_runs = copy.deepcopy((fonts, runs))
    resource, run = changed_fonts['main'], changed_runs[0]
    if change == 'digest': resource['sha256'] = 'b' * 64
    elif change == 'face': resource['face_index'] = 1
    elif change == 'axes': resource['axes'] = {'wght': 700}
    elif change == 'size': run['size'] = 64
    elif change == 'bold': run['synthetic_bold'] = True
    elif change == 'italic': run['synthetic_italic'] = True
    elif change == 'stretch': run['scale_x'] = 1.5
    elif change == 'language': run['language'] = 'ja'
    elif change == 'chain':
        changed_fonts['fallback'] = {**resource, 'sha256': 'c' * 64}
        run['font_ids'].append('fallback')
    elif change == 'font_options': run['font_options'] = [{'synthetic_bold': True}]
    elif change == 'mixed': run['mixed_fallback'] = True
    elif change == 'notdef': run['allow_notdef_fallback'] = True
    elif change == 'cells': run['cells'] = ['W', 'A']
    session = SkiaTextMetricsSession('renderer')
    try:
        original = session.measure(fonts, runs)
        changed = session.measure(changed_fonts, changed_runs)
        assert len(processes[0].calls) == 2
        assert session.measure(fonts, runs) == original
        assert session.measure(changed_fonts, changed_runs) == changed
        assert len(processes[0].calls) == 2
    finally:
        session.close()


def test_font_paths_without_content_digests_are_measured_every_time(processes):
    fonts, runs = request()
    del fonts['main']['sha256']
    session = SkiaTextMetricsSession('renderer')
    try:
        session.measure(fonts, runs)
        session.measure(fonts, runs)
        assert len(processes[0].calls) == 2
        assert not session._cache
    finally:
        session.close()


@pytest.mark.parametrize('limit', ['entries', 'bytes'])
def test_cache_evicts_least_recently_used_batches_and_keeps_accepting_work(processes, limit):
    entry_size = 32 + len(json.dumps([{'snapshot': request()[1]}], separators=(',', ':')).encode())
    session = SkiaTextMetricsSession('renderer', max_cache_entries=2 if limit == 'entries' else 64,
                                     max_cache_bytes=entry_size * 2 if limit == 'bytes' else 4096)
    try:
        session.measure(*request('A'))
        session.measure(*request('B'))
        session.measure(*request('A'))  # A is now newer than B.
        session.measure(*request('C'))
        session.measure(*request('A'))
        assert len(processes[0].calls) == 3
        session.measure(*request('B'))
        assert len(processes[0].calls) == 4
        for i in range(200):
            session.measure(*request(str(i)))
            assert len(session._cache) <= session._max_cache_entries
            assert session._cache_bytes <= session._max_cache_bytes
    finally:
        session.close()


def test_oversized_results_do_not_evict_useful_cached_measurements(processes):
    session = SkiaTextMetricsSession('renderer', max_cache_bytes=200)
    try:
        session.measure(*request())
        session.measure(*request('W' * 1000))
        session.measure(*request())
        assert len(processes[0].calls) == 2
    finally:
        session.close()


def test_failed_rpc_discards_connection_and_old_cache_before_recovery(processes):
    session = SkiaTextMetricsSession('renderer')
    try:
        session.measure(*request())
        processes[0].fail = True
        with pytest.raises(NativeRendererError, match='metrics failed'):
            session.measure(*request('W'))
        assert not processes[0].running
        session.measure(*request())
        assert len(processes) == 2 and len(processes[1].calls) == 1
    finally:
        session.close()


def test_dead_process_is_reaped_before_restart_even_for_a_cached_request(processes):
    session = SkiaTextMetricsSession('renderer')
    try:
        first = session.measure(*request())
        processes[0].running = False
        assert session.measure(*request()) == first
        assert len(processes) == 2 and len(processes[1].calls) == 1
    finally:
        session.close()


def test_abort_interrupts_an_inflight_borrow_and_prevents_resurrection(processes):
    session = SkiaTextMetricsSession('renderer')
    session.measure(*request())
    processes[0].entered, processes[0].unblock = threading.Event(), threading.Event()
    def blocked_scene():
        with session.borrow() as metrics:
            return metrics.measure(*request('W'))
    with ThreadPoolExecutor(max_workers=1) as worker:
        future = worker.submit(blocked_scene)
        assert processes[0].entered.wait(5)
        session.abort(reason='test cancellation')
        with pytest.raises(NativeRendererError):
            future.result(timeout=5)
    assert not processes[0].running
    assert not session._cache
    session.close()
    with pytest.raises(NativeRendererError):
        session.measure(*request())
    assert len(processes) == 1


def test_quick_scene_reuses_metrics_and_reaps_them_after_clear_or_destruction(monkeypatch, processes):
    from PyQt6.QtCore import QCoreApplication, QEvent, QObject, QThreadPool, pyqtSignal
    from krok_helper.subtitle_render.frontend.preview import skia_quick_scene as quick

    class Canvas(QObject):
        scene_prepared = pyqtSignal(object, bool, str)
        def reserve_scene(self, revision): return True
        def configure_scene(self, data, revision): return True
        def clear_scene(self, revision): return True

    monkeypatch.setattr(quick, 'iter_prepare_fonts', lambda *a: iter(()))
    def prepare(*args, metrics_session, **kwargs):
        with metrics_session.borrow() as metrics:
            metrics.measure(*request())
        return {'skia_layout': {}}
    monkeypatch.setattr(quick, 'prepare_skia_scene_ir', prepare)
    canvas = Canvas()
    scene = quick.SkiaQuickScene(canvas)
    pool = QThreadPool.globalInstance()
    def prepare_scene():
        scene.set_scene(object(), object(), executable='renderer')
        scene._prepare_fonts()
        assert pool.waitForDone(5000)
        QCoreApplication.processEvents()
    try:
        prepare_scene()
        prepare_scene()
        assert len(processes) == 1 and len(processes[0].calls) == 1
        scene.clear()
        assert pool.waitForDone(5000)
        assert not processes[0].running
        prepare_scene()
        assert len(processes) == 2
        scene.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert pool.waitForDone(5000)
        assert not processes[1].running
    finally:
        canvas.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        pool.waitForDone(5000)
