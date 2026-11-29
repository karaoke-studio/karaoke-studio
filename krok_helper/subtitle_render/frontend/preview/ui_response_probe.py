"""Temporary source-run click/timing probe for the current stutter investigation."""
from __future__ import annotations

from functools import wraps
from pathlib import Path
from queue import SimpleQueue
import gc
import json
import os
import sys
import threading
import time

from PyQt6.QtCore import QAbstractNativeEventFilter, QEvent, QObject, QTimer, Qt
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import PushButton


def enabled() -> bool:
    return (not getattr(sys, 'frozen', False) and 'pytest' not in sys.modules
            and os.environ.get('KROK_UI_RESPONSE_PROBE', '1') != '0')


def trace_ui_phase(name):
    """Measure existing work without moving, skipping or changing it."""
    def decorate(method):
        @wraps(method)
        def traced(self, *args, **kwargs):
            probe = getattr(self, '_ui_response_probe', None)
            if probe is None or probe.stopped:
                return method(self, *args, **kwargs)
            start = time.perf_counter_ns()
            details = {}
            if name == 'style_apply' and args:
                style = args[0]
                details = {key: getattr(style, key, None) for key in
                           ('entry_anim', 'exit_anim', 'post_filter_enabled', 'post_filter_kind')}
            probe.record(name + '_begin', **details)
            try:
                return method(self, *args, **kwargs)
            finally:
                probe.record(name + '_end', duration_ms=(time.perf_counter_ns()-start)/1e6)
        return traced
    return decorate


class _ProbeButton(PushButton):
    def __init__(self, probe, parent):
        super().__init__(parent)
        self.setText('UI 响应测试 · 0')
        self.probe = probe
        self.setObjectName('UiResponseProbeButton')
        self.setFixedSize(190, 30)
        self.setToolTip('临时诊断：切换动画后连续点击，数字应立即增加。\n记录：' + str(probe.path))
        self.clicked.connect(probe.clicked)

    def mousePressEvent(self, event):
        self.probe.record('button_press', qt_timestamp=int(event.timestamp()),
                          native_sequence=self.probe.native_sequence)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        # Count every press/release during rapid clicking, including double clicks.
        self.mousePressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.probe.painted_count != self.probe.click_count:
            self.probe.painted_count = self.probe.click_count
            self.probe.record('button_painted', count=self.probe.click_count,
                              after_handler_ms=(time.perf_counter_ns()-self.probe.last_click_ns)/1e6)


class _NativeClicks(QAbstractNativeEventFilter):
    def __init__(self, probe):
        super().__init__()
        import ctypes
        from ctypes import wintypes
        self.probe = probe
        self.ctypes = ctypes
        self.MSG = wintypes.MSG
        self.clock = ctypes.windll.kernel32.GetTickCount
        self.clock.restype = wintypes.DWORD

    def nativeEventFilter(self, event_type, message):
        msg = self.ctypes.cast(int(message), self.ctypes.POINTER(self.MSG)).contents
        if msg.message in (0x0201, 0x0202, 0x0203):
            # MSG.time comes from the OS input queue, before the GUI processes
            # the event. A Python callback time alone would hide queued clicks.
            age = (int(self.clock())-int(msg.time)) & 0xffffffff
            self.probe.native_sequence += 1
            self.probe.record('native_mouse', sequence=self.probe.native_sequence,
                              message=int(msg.message), os_timestamp=int(msg.time),
                              queue_delay_ms=age, x=int(msg.pt.x), y=int(msg.pt.y))
        return False, 0


class UiResponseProbe(QObject):
    def __init__(self, owner, *, path=None):
        super().__init__(owner)
        self.stopped = False
        self.owner = owner
        self.path = Path(path) if path else (
            Path(__file__).resolve().parents[4] / 'build' / f'ui-response-{os.getpid()}.jsonl')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open('a', encoding='utf8')
        self.queue = SimpleQueue()
        self._writer = threading.Thread(target=self._write, args=(self.queue, stream),
                                        name='ui-response-log', daemon=True)
        self._writer.start()
        self.click_count = self.painted_count = self.native_sequence = 0
        self.last_click_ns = self.last_beat_ns = time.perf_counter_ns()
        self.button = _ProbeButton(self, owner)
        self._native = _NativeClicks(self) if sys.platform == 'win32' else None
        if self._native is not None:
            QApplication.instance().installNativeEventFilter(self._native)
        self._pulse = QTimer(self)
        self._pulse.setTimerType(Qt.TimerType.PreciseTimer)
        self._pulse.setInterval(10)
        self._pulse.timeout.connect(self._heartbeat)
        self._pulse.start()
        self._gc_starts = {}
        gc.callbacks.append(self._gc)
        QApplication.instance().aboutToQuit.connect(self.stop)
        # Stop the writer even if the owner is deleted without app shutdown.
        owner.destroyed.connect(self.stop)
        self._bound_surface = None
        self._last_frame_revision = None
        QTimer.singleShot(0, self._bind_ready)
        self.record('session', pid=os.getpid(), argv=sys.argv,
                    wall_time=time.strftime('%Y-%m-%d %H:%M:%S'),
                    source=str(Path(__file__).resolve()))

    @staticmethod
    def _write(queue, stream):
        with stream:
            while (item := queue.get()) is not None:
                stream.write(json.dumps(item, ensure_ascii=False, allow_nan=False)+'\n')
                stream.flush()

    def record(self, event, **details):
        if not self.stopped:
            self.queue.put({'t_ns':time.perf_counter_ns(), 'event':event,
                            'thread':threading.current_thread().name, **details})

    def clicked(self):
        self.click_count += 1
        self.last_click_ns = time.perf_counter_ns()
        self.record('button_clicked', count=self.click_count, native_sequence=self.native_sequence)
        self.button.setText(f'UI 响应测试 · {self.click_count}')

    def _heartbeat(self):
        current = time.perf_counter_ns()
        gap = (current-self.last_beat_ns)/1e6
        if gap >= 40:
            self.record('gui_gap', start_ns=self.last_beat_ns, duration_ms=gap)
        self.last_beat_ns = current

    def _gc(self, phase, info):
        generation = info['generation']
        if phase == 'start':
            self._gc_starts[generation] = time.perf_counter_ns()
        elif (start := self._gc_starts.pop(generation, None)) is not None:
            duration = (time.perf_counter_ns()-start)/1e6
            if duration >= 10:
                self.record('gc', start_ns=start, generation=generation, duration_ms=duration)

    def _bind_ready(self):
        if self.stopped:
            return
        panel = getattr(self.owner, '_preview_panel', None)
        surface = getattr(getattr(self.owner, '_preview_window', None), '_threaded_canvas', None)
        if surface is not None:
            self.bind_surface(surface)
        if panel is not None:
            panel.gpuFallback.connect(lambda reason:self.record('preview_fallback', reason=reason))

    def bind_surface(self, surface):
        if self._bound_surface is surface:
            return
        self._bound_surface = surface
        surface.scene_prepared.connect(lambda revision,accepted,error:
            self.record('scene_prepared', revision=revision, accepted=accepted, error=error))
        surface.frame_submitted.connect(self._frame)
        surface.graphics_reported.connect(lambda backend,accepted,hardware:
            self.record('graphics', backend=backend, accepted=accepted, hardware=hardware))
        self.record('preview_surface', kind=type(surface).__name__)

    def _frame(self, revision, generation, time_ms):
        if revision != self._last_frame_revision:
            self._last_frame_revision = revision
            self.record('first_frame', revision=revision, generation=generation, time_ms=time_ms)

    def stop(self, *_args):
        if self.stopped:
            return
        self.record('session_end', clicks=self.click_count)
        self.stopped = True
        try:
            self._pulse.stop()
        except RuntimeError:
            pass
        if self._gc in gc.callbacks:
            gc.callbacks.remove(self._gc)
        if self._native is not None and QApplication.instance() is not None:
            QApplication.instance().removeNativeEventFilter(self._native)
        self.queue.put(None)
