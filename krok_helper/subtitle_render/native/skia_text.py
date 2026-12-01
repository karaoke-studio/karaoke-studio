"""CPU-only Skia/HarfBuzz metrics connection, independent of rendering sessions."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import json
import logging
import threading
import time

from krok_helper.messages import SourceMessage
from .backend import NativeRendererError, heartbeat_lease_s
from .skia_process import SKIA_METRICS_TIMEOUT_S, SKIA_PROTOCOL, SkiaSidecarProcess

_log = logging.getLogger(__name__)


class SkiaTextMetricsProcess(SkiaSidecarProcess):
    def __init__(self, executable_path=None, **kwargs):
        kwargs.setdefault("configure_timeout_s", SKIA_METRICS_TIMEOUT_S)
        super().__init__(executable_path, **kwargs)

    def measure(self, fonts: dict, runs: list[dict]) -> list[dict]:
        started_at = time.monotonic()
        try:
            self._send({"cmd": "measure_text", "skia_protocol": SKIA_PROTOCOL, "fonts": fonts, "runs": runs})
            out = self._expect_ok(self._read_until_event("text_measured", timeout_s=self.configure_timeout_s,
                                                        heartbeat_lease_s=heartbeat_lease_s()))
        except Exception as exc:
            _log.error(
                "Skia 字体度量失败: pid=%s fonts=%d runs=%d elapsed=%.0fms timeout=%.1fs executable=%s err_type=%s err=%s",
                self.process_id,
                len(fonts),
                len(runs),
                (time.monotonic() - started_at) * 1000.0,
                self.configure_timeout_s,
                self.executable_path,
                type(exc).__name__,
                exc,
            )
            raise
        if out.get("gpu_initialized") is not False or out.get("execution_target") != "cpu_metrics":
            raise NativeRendererError(SourceMessage("Skia 规范度量意外创建了 GPU session"))
        elapsed_ms = (time.monotonic() - started_at) * 1000.0
        if elapsed_ms >= 2000.0:
            _log.warning(
                "Skia 字体度量耗时偏长: pid=%s fonts=%d runs=%d elapsed=%.0fms",
                self.process_id,
                len(fonts),
                len(runs),
                elapsed_ms,
            )
        return out["runs"]


class SkiaTextMetricsSession:
    """Owner-scoped CPU connection and bounded cache of content-addressed batches.

    Borrow for an entire scene compilation: Qt Quick can run successive tasks on
    different pool threads, but a connection must never interleave RPC replies.
    Font discovery/digests are still refreshed by each scene's font resolver.
    Only requests with explicit content digests may reuse a measurement.
    """

    def __init__(self, executable_path=None, *, max_cache_bytes=16 * 1024 * 1024, max_cache_entries=64):
        self.executable_path = executable_path
        self._max_cache_bytes = max(0, max_cache_bytes)
        self._max_cache_entries = max(0, max_cache_entries)
        self._cache = OrderedDict()
        self._cache_bytes = 0
        self._process = None
        self._lock = threading.RLock()
        self._closed = threading.Event()

    @property
    def closed(self):
        return self._closed.is_set()

    @contextmanager
    def borrow(self):
        with self._lock:
            self._require_open()
            try:
                yield self
            finally:
                if self._closed.is_set():
                    self._discard_process()

    def _require_open(self):
        if self._closed.is_set():
            raise NativeRendererError(SourceMessage('Skia 字体度量会话已关闭'))

    def measure(self, fonts: dict, runs: list[dict]) -> list[dict]:
        with self._lock:
            self._require_open()
            if self._process is not None and not self._process.is_running:
                self._discard_process()
            key = None
            if (self._max_cache_bytes and self._max_cache_entries and fonts
                    and all(resource.get('sha256') for resource in fonts.values())):
                request = json.dumps([SKIA_PROTOCOL, fonts, runs], sort_keys=True,
                                     ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
                key = hashlib.sha256(request).digest()
                cached = self._cache.get(key)
                if cached is not None:
                    self._cache.move_to_end(key)
                    # Store bytes, not mutable result trees: callers may derive
                    # geometry from their snapshot without changing the cache.
                    return json.loads(cached)
            try:
                if self._process is None:
                    self._process = SkiaTextMetricsProcess(self.executable_path)
                self._process.start()
                self._require_open()  # abort may have raced with process startup.
                measured = self._process.measure(fonts, runs)
                self._require_open()
            except Exception:
                self._discard_process()
                raise
            if key is not None:
                data = json.dumps(measured, ensure_ascii=False, allow_nan=False,
                                  separators=(',', ':')).encode('utf-8')
                size = len(key) + len(data)
                if size <= self._max_cache_bytes:
                    while self._cache and (len(self._cache) >= self._max_cache_entries
                                           or self._cache_bytes + size > self._max_cache_bytes):
                        old_key, old_data = self._cache.popitem(last=False)
                        self._cache_bytes -= len(old_key) + len(old_data)
                    self._cache[key] = data
                    self._cache_bytes += size
            return measured

    def _discard_process(self):
        process, self._process = self._process, None
        self._cache.clear()
        self._cache_bytes = 0
        if process is not None:
            try:
                process.close()
            except Exception:
                _log.exception('回收 Skia 字体度量进程失败')

    def close(self):
        self._closed.set()
        with self._lock:
            self._discard_process()

    def abort(self, **kwargs):
        """Interrupt a blocked RPC without waiting for the compilation lock."""
        self._closed.set()
        process = self._process
        if process is not None:
            process.abort(**kwargs)
        if self._lock.acquire(blocking=False):
            try:
                self._discard_process()
            finally:
                self._lock.release()
