"""Size and count limits for the plain log files the workbench appends to.

The main log uses ``RotatingFileHandler``; everything else here is a plain
append stream (child-process stdout, the self-update handoff log, …) that
would otherwise grow for the lifetime of the install.  These helpers run
right before such a file is opened, so a single run can still write freely
and the total stays bounded.  No dependencies beyond the standard library:
the standalone Updater imports this module too.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

__all__ = ["WORKER_LOG_MAX_BYTES", "prune_oldest", "rotate_plain_log"]

#: Child-process stdout logs (separation workers): their progress bars make
#: them the fastest-growing plain logs.
WORKER_LOG_MAX_BYTES = 5 * 1024 * 1024


def rotate_plain_log(path: Path | str, *, max_bytes: int, backup_count: int = 1) -> None:
    """Shift ``path`` to ``path.1`` (… ``path.N``) once it reaches ``max_bytes``.

    Never raises: a file still held by another process (an older worker that
    has not exited yet) just keeps growing until the next successful open.
    """

    target = Path(path)
    try:
        if not target.is_file() or target.stat().st_size < max_bytes:
            return
        count = max(1, int(backup_count))
        oldest = target.with_name(f"{target.name}.{count}")
        if oldest.exists():
            oldest.unlink()
        for index in range(count - 1, 0, -1):
            source = target.with_name(f"{target.name}.{index}")
            if source.exists():
                source.replace(target.with_name(f"{target.name}.{index + 1}"))
        target.replace(target.with_name(f"{target.name}.1"))
    except OSError:
        pass


def prune_oldest(paths: Iterable[Path], *, keep: int) -> None:
    """Delete all but the ``keep`` newest files (by mtime, then name)."""

    def age_key(item: Path) -> tuple[int, str]:
        try:
            return (item.stat().st_mtime_ns, item.name)
        except OSError:
            return (0, item.name)

    files = sorted((item for item in paths if item.is_file()), key=age_key, reverse=True)
    for stale in files[max(0, int(keep)) :]:
        try:
            stale.unlink()
        except OSError:
            pass
