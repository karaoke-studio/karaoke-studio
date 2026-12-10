from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest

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
