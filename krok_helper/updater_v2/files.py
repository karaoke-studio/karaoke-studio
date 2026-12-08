"""Small filesystem helpers shared by the v2 install/self-update writers."""

from __future__ import annotations

import os
from pathlib import Path


def atomic_write(path: Path, data: bytes | str, *, encoding: str = "utf-8") -> None:
    """Write ``data`` to ``path`` through a sibling ``.tmp`` and ``os.replace``."""
    temporary = path.with_name(path.name + ".tmp")
    if isinstance(data, bytes):
        temporary.write_bytes(data)
    else:
        temporary.write_text(data, encoding=encoding)
    os.replace(temporary, path)


__all__ = ["atomic_write"]
