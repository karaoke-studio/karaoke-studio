from __future__ import annotations

import time
from pathlib import Path

import pytest

from krok_helper.ui_watchdog import UiWatchdog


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
