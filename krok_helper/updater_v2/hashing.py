"""Deterministic hashing helpers shared by the v2 release and client sides."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

_CHUNK = 1024 * 1024


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def link_target(path: Path) -> str:
    return os.readlink(path).replace("\\", "/")


def sha256_path(path: Path) -> tuple[str, int, str | None]:
    """Return ``(sha256, size, symlink_target)`` for a regular file or symlink."""
    if path.is_symlink():
        target = link_target(path)
        encoded = target.encode("utf-8")
        return sha256_bytes(encoded), len(encoded), target
    return sha256_file(path), path.stat().st_size, None


def file_mode(path: Path) -> int:
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return 0o644


def _walk(root: Path):
    """Yield every file or symlink below ``root`` without following symlinks."""
    stack = [root]
    while stack:
        current = stack.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                path = Path(entry.path)
                if entry.is_symlink():
                    yield path
                elif entry.is_dir(follow_symlinks=False):
                    stack.append(path)
                elif entry.is_file(follow_symlinks=False):
                    yield path


def tree_paths(root: Path) -> set[str]:
    """Index the sparse stage without reading file contents before verification."""
    return {path.relative_to(root).as_posix() for path in _walk(root)}


def sha256_tree(root: Path, *, exclude: set[str] | None = None) -> dict[str, tuple[str, int, int, str | None]]:
    """Hash every regular file/symlink below ``root`` (POSIX relative paths)."""
    excluded = exclude or set()
    result: dict[str, tuple[str, int, int, str | None]] = {}
    for path in _walk(root):
        rel = path.relative_to(root).as_posix()
        if rel in excluded:
            continue
        digest, size, target = sha256_path(path)
        result[rel] = (digest, size, file_mode(path), target)
    return result


__all__ = [
    "sha256_bytes",
    "sha256_file",
    "sha256_path",
    "sha256_tree",
    "tree_paths",
    "file_mode",
    "link_target",
]
