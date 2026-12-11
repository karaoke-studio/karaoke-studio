from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from krok_helper import logging_config
from krok_helper.log_retention import prune_oldest, rotate_plain_log


def test_rotate_is_a_no_op_below_the_limit(tmp_path: Path) -> None:
    log = tmp_path / "worker.log"
    log.write_bytes(b"x" * 9)

    rotate_plain_log(log, max_bytes=10)
    rotate_plain_log(tmp_path / "missing.log", max_bytes=10)

    assert log.read_bytes() == b"x" * 9
    assert sorted(path.name for path in tmp_path.iterdir()) == ["worker.log"]


def test_rotate_shifts_backups_and_drops_the_oldest(tmp_path: Path) -> None:
    log = tmp_path / "worker.log"
    (tmp_path / "worker.log.1").write_text("one")
    (tmp_path / "worker.log.2").write_text("two")
    log.write_text("current!!")

    rotate_plain_log(log, max_bytes=5, backup_count=2)

    assert not log.exists()
    assert (tmp_path / "worker.log.1").read_text() == "current!!"
    assert (tmp_path / "worker.log.2").read_text() == "one"
    assert not (tmp_path / "worker.log.3").exists()


def test_rotate_never_raises_when_the_file_is_held(tmp_path: Path, monkeypatch) -> None:
    log = tmp_path / "worker.log"
    log.write_text("still held by an old worker")

    def held(self, target):
        raise PermissionError(13, "in use", str(self))

    monkeypatch.setattr(Path, "replace", held)
    rotate_plain_log(log, max_bytes=1)

    assert log.read_text() == "still held by an old worker"


def test_prune_oldest_keeps_the_newest_by_mtime(tmp_path: Path) -> None:
    files = []
    for index in range(5):
        path = tmp_path / f"bundle-{index}.zip"
        path.write_text(str(index))
        os.utime(path, ns=(index * 10**9, index * 10**9))
        files.append(path)

    prune_oldest(tmp_path.glob("bundle-*.zip"), keep=2)

    assert sorted(path.name for path in tmp_path.iterdir()) == ["bundle-3.zip", "bundle-4.zip"]


def test_legacy_main_logs_are_removed(tmp_path: Path) -> None:
    for name in ("karaoke-studio.log", "karaoke-studio.log.1", "karaoke-studio.log.5"):
        (tmp_path / name).write_text("old")
    keep = tmp_path / logging_config.LOG_FILE_NAME
    keep.write_text("current")

    logging_config._remove_legacy_logs(tmp_path)

    assert sorted(path.name for path in tmp_path.iterdir()) == [logging_config.LOG_FILE_NAME]


@pytest.fixture
def fresh_self_update_logger():
    logger = logging.getLogger("krok.updater.self_update")
    saved = list(logger.handlers), getattr(logger, "_krok_self_update_configured", False)

    def reset():
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        if hasattr(logger, "_krok_self_update_configured"):
            del logger._krok_self_update_configured

    reset()
    yield
    reset()
    for handler in saved[0]:
        logger.addHandler(handler)
    if saved[1]:
        logger._krok_self_update_configured = True


def test_self_update_log_is_rotated_before_it_is_opened(
    tmp_path: Path, monkeypatch, fresh_self_update_logger
) -> None:
    from krok_helper.updater_v2 import self_update

    monkeypatch.setattr(self_update, "SELF_UPDATE_LOG_MAX_BYTES", 16)
    log = tmp_path / self_update.SELF_UPDATE_LOG_NAME
    log.write_text("x" * 32)

    logger = self_update.open_log(tmp_path)
    logger.info("handoff")
    for handler in logger.handlers:
        handler.flush()

    assert (tmp_path / f"{log.name}.1").read_text() == "x" * 32
    assert "handoff" in log.read_text(encoding="utf-8")
    assert "x" * 32 not in log.read_text(encoding="utf-8")

