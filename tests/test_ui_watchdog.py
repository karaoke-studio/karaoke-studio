from __future__ import annotations

import logging
import subprocess
import sys
import time
from pathlib import Path

import pytest

from krok_helper import ui_watchdog
from krok_helper.ui_watchdog import UiWatchdog, _BreadcrumbHandler, install_ui_watchdog


def _watchdog(tmp_path: Path, **kwargs) -> UiWatchdog:
    return UiWatchdog(tmp_path, **kwargs)


def test_sleep_or_clock_jump_resyncs_without_dumping(tmp_path: Path) -> None:
    watchdog = _watchdog(tmp_path, hard_timeout=8.0, wall_gap=5.0)
    watchdog._beat = 100.0
    watchdog._wall = 100.0

    # The whole process was suspended for six seconds; the heartbeat clock is
    # stale, but that is not a UI hang.
    assert watchdog._evaluate(100.5, 106.0) is None
    assert watchdog._beat == 100.5
    assert watchdog._wall == 106.0

    # A negative wall delta (system clock moved backwards) is handled the same.
    assert watchdog._evaluate(101.0, 90.0) is None
    assert watchdog._beat == 101.0
    assert watchdog._wall == 90.0


def test_two_consecutive_hard_checks_are_required(tmp_path: Path) -> None:
    watchdog = _watchdog(tmp_path, hard_timeout=8.0)
    watchdog._beat = 0.0
    watchdog._wall = 0.0

    assert watchdog._evaluate(8.1, 0.5) is None
    assert watchdog._evaluate(8.6, 1.0) == pytest.approx(8.6)

    # Already dumped for this episode; keep waiting instead of writing again.
    assert watchdog._evaluate(9.1, 1.5) is None

    # A recovered heartbeat ends the episode and allows a later dump.
    assert watchdog._evaluate(0.5, 2.0) is None
    assert watchdog._evaluate(8.4, 2.5) is None
    assert watchdog._evaluate(8.9, 3.0) == pytest.approx(8.9)


def test_single_hard_check_that_recovers_does_not_dump(tmp_path: Path) -> None:
    watchdog = _watchdog(tmp_path, hard_timeout=8.0)
    watchdog._beat = 0.0
    watchdog._wall = 0.0

    assert watchdog._evaluate(8.1, 0.5) is None
    assert watchdog._evaluate(0.2, 1.0) is None
    assert not list(tmp_path.glob("hang-*.log"))


def test_thread_writes_hang_file_with_breadcrumbs(tmp_path: Path) -> None:
    watchdog = _watchdog(tmp_path, hard_timeout=0.15, check_interval=0.01)
    watchdog.breadcrumb("导出开始 project.yurika")
    watchdog.start()
    try:
        time.sleep(0.6)
    finally:
        watchdog.stop()

    files = list(tmp_path.glob("hang-*.log"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert "UI hang detected" in text
    assert "session=" in text
    assert "recent log records" in text
    assert "导出开始 project.yurika" in text
    assert "python thread stacks" in text


def test_native_timeout_captures_a_stalled_watchdog(tmp_path: Path) -> None:
    # The faulthandler timer is process-wide. Keep pytest's own timer intact.
    script = """
import ctypes
import sys
import time
from pathlib import Path
from krok_helper.logging_config import _enable_native_crash_log, get_native_crash_stream
from krok_helper.ui_watchdog import UiWatchdog

def hold_gil():
    # PyDLL retains the GIL throughout a blocking native call.
    if sys.platform == "win32":
        ctypes.PyDLL("kernel32").Sleep(1000)
    else:
        ctypes.PyDLL(None).sleep(1)

directory = Path(sys.argv[1])
_enable_native_crash_log(directory)
watchdog = UiWatchdog(directory, hard_timeout=0.3, check_interval=0.02,
                      wall_gap=0.6, native_trace=get_native_crash_stream())
watchdog.start()
time.sleep(0.7)  # Missing UI heartbeat, but the Python monitor can still run.
hold_gil()
time.sleep(0.2)  # Let it rearm, then check that stop cancels the new timer.
watchdog.stop()
time.sleep(0.6)
"""
    subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=True, timeout=20)

    assert len(list(tmp_path.glob("hang-*.log"))) == 1
    trace = (tmp_path / "native-crash.log").read_text(encoding="utf-8")
    assert "main_thread=0x" in trace
    assert trace.count("Timeout") == 1
    assert "in hold_gil" in trace


def test_unavailable_native_timer_does_not_disable_ui_dumps(tmp_path, monkeypatch) -> None:
    def unavailable(*args, **kwargs):
        raise OSError("cannot start timer")

    monkeypatch.setattr(ui_watchdog.faulthandler, "dump_traceback_later", unavailable)
    with (tmp_path / "trace").open("w") as stream:
        watchdog = _watchdog(tmp_path, hard_timeout=0.1, check_interval=0.01, native_trace=stream)
        watchdog.start()
        try:
            time.sleep(0.4)
        finally:
            watchdog.stop()
    assert len(list(tmp_path.glob("hang-*.log"))) == 1


def test_breadcrumbs_are_redacted_like_the_main_log(tmp_path: Path) -> None:
    """Hang snapshots ship inside the diagnostics bundle, so no credentials."""
    watchdog = _watchdog(tmp_path)
    handler = _BreadcrumbHandler(watchdog.breadcrumb)
    logger = logging.getLogger("test.ui_watchdog.redact")
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        logger.info(
            "GET http://user:secret@proxy:8080/x?access_token=tok123 cookie: SESSDATA=abc"
        )
    finally:
        logger.removeHandler(handler)

    crumb = list(watchdog._crumbs)[-1]
    for leaked in ("secret", "tok123", "SESSDATA=abc"):
        assert leaked not in crumb
    assert "http://***:***@proxy:8080" in crumb


def test_dump_keeps_only_the_newest_hang_files(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ui_watchdog, "HANG_FILE_LIMIT", 3)
    for index in range(5):
        (tmp_path / f"hang-20260101-00000{index}-aaaaaa-20260101-000000.log").write_text("old")
    keep = tmp_path / "lin-k-lyrics.log"
    keep.write_text("log")

    _watchdog(tmp_path)._dump(9.0)

    files = sorted(path.name for path in tmp_path.glob("hang-*.log"))
    assert len(files) == 3
    # The two oldest go; the snapshot that was just written is never pruned.
    assert files[0].startswith("hang-20260101-000003")
    assert not files[-1].startswith("hang-20260101")
    assert keep.read_text() == "log"


def test_stop_is_idempotent(tmp_path: Path) -> None:
    watchdog = _watchdog(tmp_path, hard_timeout=0.15, check_interval=0.01)
    watchdog.start()
    watchdog.stop()
    watchdog.stop()
    assert not watchdog.is_alive


def _detach(qapp) -> None:
    existing = getattr(qapp, "_krok_ui_watchdog", None)
    if existing is not None:
        existing.stop()
        delattr(qapp, "_krok_ui_watchdog")


def test_dump_redacts_local_paths_and_credentials(tmp_path: Path, monkeypatch) -> None:
    import krok_helper.ui_watchdog as watchdog_module

    home = Path.home()
    monkeypatch.setattr(
        watchdog_module.Path,
        "cwd",
        classmethod(lambda cls: home / "secret-project"),
    )
    watchdog = _watchdog(tmp_path, hard_timeout=8.0)
    watchdog.breadcrumb("Authorization: Bearer abc123")
    watchdog.breadcrumb(f"opening {home / 'demo.yurika'}")

    def dump(*, file, all_threads):
        file.write(f'  File "{home / "module.py"}", line 1\n'.encode())

    monkeypatch.setattr(watchdog_module.faulthandler, "dump_traceback", dump)

    watchdog._dump(9.0)

    text = next(tmp_path.glob("hang-*.log")).read_text(encoding="utf-8")
    assert str(home) not in text
    assert "demo.yurika" in text and "module.py" in text
    assert "Authorization: ***" in text


def test_install_ui_watchdog_is_idempotent_and_stops_cleanly(qapp, tmp_path) -> None:
    root_logger = logging.getLogger()
    _detach(qapp)
    handlers_before = list(root_logger.handlers)

    first = install_ui_watchdog(qapp, tmp_path)
    try:
        assert first.is_alive
        assert first._timer is not None and first._timer.isActive()
        assert first._handler in root_logger.handlers

        second = install_ui_watchdog(qapp, tmp_path)
        assert second is first
        assert [
            handler
            for handler in root_logger.handlers
            if isinstance(handler, _BreadcrumbHandler)
        ] == [first._handler]

        first.breadcrumb("导出开始 project.yurika")
        assert "导出开始 project.yurika" in list(first._crumbs)
    finally:
        first.stop()
        if getattr(qapp, "_krok_ui_watchdog", None) is first:
            delattr(qapp, "_krok_ui_watchdog")

    assert not first.is_alive
    assert first._timer is None
    assert first._handler is None
    assert first._app is None
    assert root_logger.handlers == handlers_before

    # 停过之后允许重新安装，且不会复用已停止的实例。
    replacement = install_ui_watchdog(qapp, tmp_path)
    try:
        assert replacement is not first
        assert replacement.is_alive
    finally:
        replacement.stop()
        if getattr(qapp, "_krok_ui_watchdog", None) is replacement:
            delattr(qapp, "_krok_ui_watchdog")
