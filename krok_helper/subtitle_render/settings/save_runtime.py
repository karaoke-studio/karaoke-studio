"""Serial preference persistence with detached snapshots and queued completion."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, is_dataclass, replace
from pathlib import Path
from threading import Event, Thread

from PyQt6.QtCore import QObject, Qt, pyqtSignal

from .preferences import AppPreferenceSaveInput, style_presets_to_dict


def value_snapshot(value, memo=None):
    """Copy value containers without deepcopy's per-field object protocol.

    No mutable model/container from the GUI is lent to a worker. Scalars and
    immutable paths are shared; the memo also preserves shared/cyclic payloads.
    """
    if value is None or type(value) in (str, int, float, bool, bytes) or isinstance(value, Path):
        return value
    if isinstance(value, QObject):
        raise TypeError('Qt objects cannot be preference snapshots')
    if memo is None:
        memo = {}
    key = id(value)
    if key in memo:
        return memo[key]
    if isinstance(value, dict):
        result = {}
        memo[key] = result
        result.update((k, value_snapshot(v, memo)) for k, v in value.items())
    elif isinstance(value, list):
        result = []
        memo[key] = result
        result.extend(value_snapshot(v, memo) for v in value)
    elif isinstance(value, tuple):
        result = tuple(value_snapshot(v, memo) for v in value)
        memo[key] = result
    elif isinstance(value, (set, frozenset)):
        result = type(value)(value_snapshot(v, memo) for v in value)
        memo[key] = result
    elif is_dataclass(value) and hasattr(value, '__dict__'):
        result = type(value).__new__(type(value))
        memo[key] = result
        for name, item in vars(value).items():
            object.__setattr__(result, name, value_snapshot(item, memo))
    else:
        result = deepcopy(value, memo)
    return result


@dataclass(frozen=True)
class PreferenceSnapshot:
    values: AppPreferenceSaveInput
    roll_defaults: dict


@dataclass
class SaveResult:
    prepared: object
    title_layout_name: str | None
    style_baseline: dict | None
    layout_baseline: object
    host_data: dict
    host_baseline: dict
    local_style_baseline: dict | None
    local_layout_baseline: object


def _same_library(left, right) -> bool:
    """Equal presets in the same order; dict equality alone ignores a reorder."""
    return left == right and list(left or ()) == list(right or ())


def _prepare_snapshot(existing, snapshot, prepare):
    """Value-only computation; the process worker never touches Qt or files."""
    values = snapshot.values
    library_unchanged = (values.style_presets_baseline is not None
                         and _same_library(values.style_presets, values.style_presets_baseline))
    values = replace(values,
                     style_presets=[] if library_unchanged else style_presets_to_dict(values.style_presets),
                     style_presets_baseline=[] if library_unchanged else
                     style_presets_to_dict(values.style_presets_baseline)
                     if values.style_presets_baseline is not None else None)
    prepared = prepare(existing, values)
    remembered = values.title_layout_name
    if remembered and prepared.layout_presets is not None:
        previous_owner = next((str(p.layout.layout_id or '') for p in values.layout_presets or ()
                               if p.layout.name == remembered), None)
        remembered = next((p.layout.name for p in prepared.layout_presets
                           if previous_owner is not None and str(p.layout.layout_id or '') == previous_owner), remembered)
        if remembered != values.title_layout_name:
            values = replace(values, layout_presets=prepared.layout_presets, title_layout_name=remembered)
            prepared = prepare(existing, values)
    prepared.data['roll_defaults'] = snapshot.roll_defaults
    # An unchanged library needs no model transfer back to the owner. This
    # avoids rebuilding thousands of Python containers in the GUI process
    # merely because an animation preference was saved. None means keep it.
    if (snapshot.values.style_presets_baseline is not None
            and _same_library(snapshot.values.style_presets, snapshot.values.style_presets_baseline)
            and _same_library(snapshot.values.style_presets, prepared.style_presets)):
        prepared = replace(prepared, style_presets=None)
    if (snapshot.values.layout_presets_baseline is not None
            and snapshot.values.layout_presets == snapshot.values.layout_presets_baseline
            and snapshot.values.layout_presets == prepared.layout_presets):
        prepared = replace(prepared, layout_presets=None)
    # Baselines are independent of the editable values. Only one of the merged
    # or local baseline is adopted, so equal versions can share this copy.
    style_baseline = value_snapshot(prepared.style_presets)
    layout_baseline = value_snapshot(prepared.layout_presets)
    local_style = (style_baseline if prepared.style_presets is None
                   or _same_library(snapshot.values.style_presets, prepared.style_presets)
                   else value_snapshot(snapshot.values.style_presets))
    local_layout = (layout_baseline if prepared.layout_presets is None
                    or snapshot.values.layout_presets == prepared.layout_presets
                    else value_snapshot(snapshot.values.layout_presets))
    return SaveResult(prepared, remembered, style_baseline, layout_baseline,
                      prepared.data, value_snapshot(prepared.data), local_style, local_layout)


class _ProjectionProcess:
    """One lazy spawn worker isolates Python model work from the GUI's GIL."""
    def __init__(self):
        self.executor = None

    def compute(self, existing, snapshot, prepare):
        from concurrent.futures import ProcessPoolExecutor
        from concurrent.futures.process import BrokenProcessPool
        from multiprocessing import get_context
        from krok_helper.worker_lifetime import watch_pool_parent
        if self.executor is None:
            self.executor = ProcessPoolExecutor(
                max_workers=1, mp_context=get_context('spawn'), initializer=watch_pool_parent)
        try:
            return self.executor.submit(_prepare_snapshot, existing, snapshot, prepare).result()
        except BrokenProcessPool:
            self.shutdown()
            raise

    def shutdown(self):
        if self.executor is not None:
            self.executor.shutdown(wait=True, cancel_futures=True)
            self.executor = None


def save_snapshot(store, snapshot, prepare, processor=None):
    """Read/merge/replace stays serialized with every other settings writer."""
    from contextlib import nullcontext
    with store.transaction() if hasattr(store, 'transaction') else nullcontext():
        existing = store.load()
        result = (processor.compute(existing, snapshot, prepare) if processor is not None
                  else _prepare_snapshot(existing, snapshot, prepare))
        store.save(result.prepared.data)
    return result


class _Signals(QObject):
    done = pyqtSignal(object)


class _SaveTask:
    def __init__(self, revision, snapshot, store, prepare, processor):
        self.revision, self.snapshot, self.store, self.prepare = revision, snapshot, store, prepare
        self.signals = _Signals()
        self.ready = Event()
        self.result = None
        self.error = None
        self.processor = processor
        self.thread = Thread(target=self.run, name='subtitle-settings-save', daemon=True)

    def run(self):
        try:
            self.result = save_snapshot(self.store, self.snapshot, self.prepare, self.processor)
        except Exception as error:
            self.error = error
        finally:
            self.ready.set()
            self.signals.done.emit(self)


class AppPreferenceSaveRuntime(QObject):
    completed = pyqtSignal(int, object, object, object)

    def __init__(self, store, parent=None, *, initial_snapshots=None):
        super().__init__(parent)
        self.store = store
        self.backend = store.background_backend()
        self.revision = 0
        self.running = None
        self.pending = None
        self._library_snapshots = initial_snapshots or {}
        self._processor = (_ProjectionProcess() if getattr(self.backend, 'isolate_projection', False) else None)

    def prime_libraries(self, **libraries):
        """Prepare private library values once before the window becomes usable."""
        for name, source in libraries.items():
            previous = self._library_snapshots.get(name)
            if name in self._library_snapshots and _same_library(source, previous):
                continue
            # Only changed entries need new detached objects. Cached values
            # remain private and are read-only throughout worker projection.
            if isinstance(source, dict) and isinstance(previous, dict):
                detached = {key: previous[key] if key in previous and item == previous[key]
                            else value_snapshot(item) for key, item in source.items()}
            elif isinstance(source, list) and isinstance(previous, list):
                by_id = {item.layout.layout_id: item for item in previous}
                detached = [by_id[item.layout.layout_id]
                            if item.layout.layout_id in by_id and item == by_id[item.layout.layout_id]
                            else value_snapshot(item) for item in source]
            else:
                detached = value_snapshot(source)
            self._library_snapshots[name] = detached

    def invalidate(self):
        self.revision += 1

    def submit(self, values, roll_defaults, *, prepare):
        self.revision += 1
        revision = self.revision
        libraries = {name: getattr(values, name) for name in (
            'style_presets', 'style_presets_baseline', 'layout_presets', 'layout_presets_baseline')}
        self.prime_libraries(**libraries)
        memo = {id(source): self._library_snapshots[name] for name, source in libraries.items()}
        snapshot = value_snapshot(PreferenceSnapshot(values, roll_defaults), memo)
        if self.backend is None:
            # An injected provider may be a Qt object or have GUI-affine side
            # effects. Only explicitly supported storage runs off-thread.
            try:
                result, error = save_snapshot(self.store, snapshot, prepare), None
            except Exception as error_value:
                result, error = None, error_value
            self.completed.emit(revision, snapshot, result, error)
            return
        self.pending = (revision, snapshot, prepare)
        self._start_pending()

    def _start_pending(self):
        if self.running is not None or self.pending is None:
            return
        revision, snapshot, prepare = self.pending
        self.pending = None
        task = _SaveTask(revision, snapshot, self.backend, prepare, self._processor)
        self.running = task
        task.signals.done.connect(self._finish, Qt.ConnectionType.QueuedConnection)
        task.thread.start()

    def _finish(self, task):
        if task is not self.running:
            return
        self.running = None
        if task.result is not None:
            self.store.accept_background_result(task.result)
            if self.pending is not None:
                # A queued edit was captured before this write finished. Its
                # delta must start at the last submitted local library: an
                # entry added and then deleted while saving must be deleted
                # from disk too, while unseen entries from other owners survive.
                revision, snapshot, prepare = self.pending
                self.pending = (revision, replace(snapshot, values=replace(
                    snapshot.values,
                    style_presets_baseline=task.snapshot.values.style_presets,
                    layout_presets_baseline=task.snapshot.values.layout_presets,
                )), prepare)
        self.completed.emit(task.revision, task.snapshot, task.result, task.error)
        self._start_pending()

    def drain(self):
        """Exit/reset barrier; ordinary editing never waits for the writer."""
        self._start_pending()
        while self.running is not None:
            task = self.running
            task.ready.wait()
            task.thread.join()
            self._finish(task)

    def shutdown(self):
        self.drain()
        if self._processor is not None:
            self._processor.shutdown()
