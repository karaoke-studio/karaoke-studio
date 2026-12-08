"""Recover ``*.bak`` residue left by rename-first updater installs.

Both the running app (startup cleanup) and the standalone Updater (after a
successful relaunch) sweep the same two locations: the install root and
``_internal``'s top level.  A backup is only removed when its original still
exists — a missing original means the previous session died mid-update and the
backup may be the only recoverable copy.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

#: Windows AV/shell scanners can transiently lock a just-replaced file.
DEFAULT_BACKUP_RETRY_ATTEMPTS = 3
DEFAULT_BACKUP_RETRY_INTERVAL = 1.0


def stale_backup_paths(app_dir: Path | str) -> list[Path]:
    """Return ``*.bak`` entries at the install root and ``_internal`` top level."""
    root = Path(app_dir)
    victims = sorted(root.glob("*.bak"), key=lambda item: item.name)
    internal = root / "_internal"
    if internal.is_dir():
        victims.extend(sorted(internal.glob("*.bak"), key=lambda item: item.name))
    return victims


def remove_path(path: Path) -> None:
    """Remove a file, symlink or directory, raising :class:`OSError` on failure."""
    if path.is_symlink() or not path.is_dir():
        path.unlink()
    else:
        shutil.rmtree(str(path), ignore_errors=False)


def remove_with_retries(
    path: Path,
    *,
    attempts: int = DEFAULT_BACKUP_RETRY_ATTEMPTS,
    interval: float = DEFAULT_BACKUP_RETRY_INTERVAL,
) -> OSError | None:
    """Remove ``path`` with short retries; return the last error, or ``None``."""
    last_exc: OSError | None = None
    for _ in range(attempts):
        try:
            remove_path(path)
            return None
        except OSError as exc:
            last_exc = exc
            time.sleep(interval)
    return last_exc


__all__ = [
    "DEFAULT_BACKUP_RETRY_ATTEMPTS",
    "DEFAULT_BACKUP_RETRY_INTERVAL",
    "stale_backup_paths",
    "remove_path",
    "remove_with_retries",
]
