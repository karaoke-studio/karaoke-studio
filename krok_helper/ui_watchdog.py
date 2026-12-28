"""UI 线程心跳看门狗。

主线程每 ``HEARTBEAT_INTERVAL_MS`` 打一次心跳；独立线程发现超过
``HARD_TIMEOUT_SECONDS`` 没有心跳时，把全部 Python 线程栈和最近日志记录写到
``hang-<session>-<时间>.log``。卡死时 UI 线程通常已经无法继续写日志，所以这份
快照必须由另一个线程落盘，且不能经过 logging 的 handler 锁。

休眠/恢复和系统时间跳变用墙钟差守卫掉：整个进程被挂起时，看门狗这一拍也会
跨越很久；真正的 UI 卡死时看门狗线程照常每 ``CHECK_INTERVAL_SECONDS`` 跑，
墙钟差很小。两种情形因此可以直接区分，不需要平台会话事件。

两个已知边界：

* 持有 GIL 的 C 调用卡住时，连看门狗线程也无法执行。GUI 开启原生崩溃日志后，
  看门狗会定期重置 faulthandler 的原生计时器。看门狗自身停顿时，计时器直接
  将 Python 线程栈写入 ``native-crash.log``。这类 Timeout 也可能来自系统挂起。
* ``HARD_TIMEOUT_SECONDS`` 是"多久没心跳"而不是"多久没响应"。GUI 线程上合法
  的同步长任务（例如大工程初始化）超过阈值也会落一份卡死快照；它是诊断素材，
  不是断言，不要据此判定缺陷。
"""

from __future__ import annotations

import faulthandler
import logging
import os
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, TextIO

from krok_helper.config import APP_VERSION
from krok_helper.logging_config import (
    _redact_sensitive_text,
    get_active_log_dir,
    get_native_crash_stream,
    get_session_id,
    redact_local_paths,
)

__all__ = ["UiWatchdog", "install_ui_watchdog"]

log = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_MS = 1000
HARD_TIMEOUT_SECONDS = 8.0
CHECK_INTERVAL_SECONDS = 0.5
WALL_GAP_SECONDS = 5.0
BREADCRUMB_LIMIT = 64
BREADCRUMB_TEXT_LIMIT = 300
#: 日志目录里最多保留的卡死快照数。GUI 线程上合法的长任务也会落快照，
#: 不设上限的话会随使用时长无限累积。
HANG_FILE_LIMIT = 20


class _BreadcrumbHandler(logging.Handler):
    """把最近日志记录塞进看门狗环形缓冲；不做 I/O，失败也不影响业务。"""

    def __init__(self, sink: Callable[[str], None]) -> None:
        super().__init__(level=logging.INFO)
        self._sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if record.name == __name__:
                return
            self._sink(f"{record.levelname} {record.name}: {record.getMessage()}")
        except Exception:
            pass


class UiWatchdog:
    """Monitor one heartbeat clock and dump all Python threads on a real hang."""

    def __init__(
        self,
        log_dir: Path | str | None = None,
        *,
        hard_timeout: float = HARD_TIMEOUT_SECONDS,
        check_interval: float = CHECK_INTERVAL_SECONDS,
        wall_gap: float = WALL_GAP_SECONDS,
        breadcrumb_limit: int = BREADCRUMB_LIMIT,
        native_trace: TextIO | None = None,
    ) -> None:
        self._log_dir = Path(log_dir) if log_dir is not None else get_active_log_dir()
        self._hard_timeout = float(hard_timeout)
        self._check_interval = float(check_interval)
        self._wall_gap = float(wall_gap)
        self._native_trace = native_trace
        self._beat = time.monotonic()
        self._wall = time.time()
        self._hard_hits = 0
        self._dumped = False
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._crumbs: deque[str] = deque(maxlen=max(1, int(breadcrumb_limit)))
        self._thread = threading.Thread(target=self._run, name="UiWatchdog", daemon=True)
        self._timer = None
        self._handler: _BreadcrumbHandler | None = None
        self._app = None

    @property
    def hard_timeout(self) -> float:
        return self._hard_timeout

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def start(self) -> None:
        if not self._thread.is_alive():
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        timer = self._timer
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass
            self._timer = None
        handler = self._handler
        if handler is not None:
            try:
                logging.getLogger().removeHandler(handler)
            except Exception:
                pass
            self._handler = None
        app = self._app
        if app is not None:
            try:
                app.aboutToQuit.disconnect(self.stop)
            except (TypeError, RuntimeError):
                pass
            self._app = None
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=1.0)

    def beat(self) -> None:
        self._beat = time.monotonic()
        self._wall = time.time()

    def breadcrumb(self, line: str) -> None:
        # 快照会随诊断包外发，必须与主日志的 ``_SafeFormatter`` 同口径脱敏。
        text = _redact_sensitive_text(" ".join(str(line).split()))
        if len(text) > BREADCRUMB_TEXT_LIMIT:
            text = text[: BREADCRUMB_TEXT_LIMIT - 1] + "…"
        with self._lock:
            self._crumbs.append(text)

    def _evaluate(self, mono: float, wall: float) -> float | None:
        """Update state for one tick; return the hang age when a dump is due.

        Split out of the thread loop so the sleep/resume guard and the
        consecutive-hit rule stay unit-testable without real time.
        """

        gap = wall - self._wall
        if gap < 0 or gap > self._wall_gap:
            # The whole process was suspended (sleep/resume) or the wall clock
            # jumped. This is not a UI hang: re-sync both clocks and forget the
            # current episode.
            self._beat = mono
            self._wall = wall
            self._hard_hits = 0
            self._dumped = False
            return None
        self._wall = wall
        age = mono - self._beat
        if age < self._hard_timeout:
            self._hard_hits = 0
            self._dumped = False
            return None
        self._hard_hits += 1
        if self._hard_hits < 2 or self._dumped:
            return None
        self._dumped = True
        return age

    def _run(self) -> None:
        # Refresh from the monitor, not the UI. A normal UI stall still gets
        # just the richer hang snapshot. If the monitor itself stops running,
        # CPython can write the stacks without the GIL after 8–12 s by default.
        stream = self._native_trace
        refresh_interval = self._hard_timeout / 2
        next_refresh = 0.0
        armed = False
        try:
            while not self._stop_event.is_set():
                now = time.monotonic()
                if stream is not None and now >= next_refresh:
                    try:
                        faulthandler.dump_traceback_later(
                            self._hard_timeout + refresh_interval, file=stream
                        )
                    except Exception:
                        stream = None
                        log.warning("无法启用看门狗停顿时的线程栈记录", exc_info=True)
                    else:
                        armed = True
                        next_refresh = now + refresh_interval
                if self._stop_event.wait(self._check_interval):
                    break
                age = self._evaluate(time.monotonic(), time.time())
                if age is not None:
                    self._dump(age)
        finally:
            if armed:
                faulthandler.cancel_dump_traceback_later()

    def _dump(self, age: float) -> None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = self._log_dir / f"hang-{get_session_id()}-{stamp}.log"
        try:
            self._log_dir.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8", errors="replace") as handle:
                handle.write("===== UI hang detected =====\n")
                handle.write(
                    f"time={time.strftime('%Y-%m-%d %H:%M:%S')} "
                    f"session={get_session_id()} version={APP_VERSION} pid={os.getpid()}\n"
                )
                handle.write(f"heartbeat_age={age:.1f}s\n")
                # 快照会随诊断包外发；本机路径与凭据都要和主日志同口径处理。
                handle.write(
                    "cwd="
                    + _redact_sensitive_text(redact_local_paths(str(Path.cwd())))
                    + "\nexecutable="
                    + _redact_sensitive_text(redact_local_paths(sys.executable))
                    + "\n"
                )
                handle.write("--- recent log records ---\n")
                with self._lock:
                    crumbs = list(self._crumbs)
                if crumbs:
                    handle.write(redact_local_paths("\n".join(crumbs)) + "\n")
                handle.write("--- python thread stacks ---\n")
                handle.flush()
                # faulthandler writes directly to a file descriptor, bypassing
                # Python text wrappers. Scrub stack paths before publishing.
                with tempfile.TemporaryFile(dir=self._log_dir) as stacks:
                    faulthandler.dump_traceback(file=stacks, all_threads=True)
                    stacks.seek(0)
                    text = stacks.read().decode("utf-8", errors="replace")
                handle.write(_redact_sensitive_text(redact_local_paths(text)))
                handle.write("--- end ---\n")
                handle.flush()
        except Exception:
            try:
                log.exception("写入卡死日志失败: %s", path)
            except Exception:
                pass
        self._prune_hang_files()

    def _prune_hang_files(self) -> None:
        """Keep only the newest ``HANG_FILE_LIMIT`` snapshots in the log dir.

        File names start with the session id, which starts with the launch
        timestamp, so name order is chronological across sessions.
        """

        try:
            files = sorted(self._log_dir.glob("hang-*.log"))
        except OSError:
            return
        for stale in files[: max(0, len(files) - HANG_FILE_LIMIT)]:
            try:
                stale.unlink()
            except OSError:
                pass


def install_ui_watchdog(app, log_dir: Path | str | None = None) -> UiWatchdog:
    """Attach a heartbeat timer and breadcrumb handler to the running QApplication."""

    existing = getattr(app, "_krok_ui_watchdog", None)
    if isinstance(existing, UiWatchdog) and existing.is_alive:
        return existing

    from PyQt6.QtCore import QTimer

    watchdog = UiWatchdog(log_dir, native_trace=get_native_crash_stream())
    handler = _BreadcrumbHandler(watchdog.breadcrumb)
    logging.getLogger().addHandler(handler)
    watchdog._handler = handler

    timer = QTimer()
    timer.setInterval(HEARTBEAT_INTERVAL_MS)
    timer.timeout.connect(watchdog.beat)
    timer.start()
    watchdog._timer = timer

    watchdog.start()
    watchdog.beat()
    watchdog._app = app
    try:
        app.aboutToQuit.connect(watchdog.stop)
    except Exception:
        pass
    try:
        setattr(app, "_krok_ui_watchdog", watchdog)
    except Exception:
        pass
    log.info("UI 心跳看门狗已启动（%ss 判定卡死）", watchdog.hard_timeout)
    return watchdog
