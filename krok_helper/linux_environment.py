"""Linux runtime environment helpers for PyInstaller-frozen builds."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Mapping, MutableMapping
from pathlib import Path

LD_LIBRARY_PATH_ENV = "LD_LIBRARY_PATH"
LD_LIBRARY_PATH_ORIG_ENV = "LD_LIBRARY_PATH_ORIG"


def _normalize_dir(path_text: str) -> set[str]:
    """Return normalized and resolved variants of a directory path."""
    cleaned = path_text.strip()
    if not cleaned:
        return set()
    variants = {os.path.normpath(cleaned)}
    try:
        variants.add(str(Path(cleaned).resolve()))
    except OSError:
        pass
    return variants


def _default_bundle_library_dirs() -> tuple[str, ...]:
    """Return PyInstaller bundle directories injected into LD_LIBRARY_PATH."""
    candidates: list[str] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(str(meipass))
    if getattr(sys, "frozen", False):
        candidates.append(str(Path(sys.executable).resolve().parent / "_internal"))
    return tuple(dict.fromkeys(candidates))


def sanitized_linux_library_path(
    env: Mapping[str, str],
    *,
    bundle_dirs: Iterable[str] = (),
) -> str | None:
    """Compute the host LD_LIBRARY_PATH without PyInstaller bundle directories."""
    if LD_LIBRARY_PATH_ORIG_ENV in env:
        original = env[LD_LIBRARY_PATH_ORIG_ENV]
        return original if original else None

    current = env.get(LD_LIBRARY_PATH_ENV)
    if not current:
        return None

    blocked: set[str] = set()
    for directory in bundle_dirs:
        blocked.update(_normalize_dir(directory))

    kept = [
        entry
        for entry in current.split(os.pathsep)
        if entry and not (_normalize_dir(entry) & blocked)
    ]
    return os.pathsep.join(kept) if kept else None


def needs_linux_library_path_cleanup(
    env: Mapping[str, str] | None = None,
    *,
    bundle_dirs: Iterable[str] | None = None,
) -> bool:
    """Return True when ``env`` still carries PyInstaller's LD_LIBRARY_PATH edits."""
    if not sys.platform.startswith("linux"):
        return False
    target = os.environ if env is None else env
    if LD_LIBRARY_PATH_ORIG_ENV in target:
        return True
    dirs = tuple(bundle_dirs) if bundle_dirs is not None else _default_bundle_library_dirs()
    if not dirs:
        return False
    current = target.get(LD_LIBRARY_PATH_ENV)
    if not current:
        return False
    return sanitized_linux_library_path(target, bundle_dirs=dirs) != current


def restore_linux_library_path(
    env: MutableMapping[str, str] | None = None,
    *,
    bundle_dirs: Iterable[str] | None = None,
) -> bool:
    """Restore ``LD_LIBRARY_PATH`` in ``env`` to the pre-PyInstaller host value."""
    if not sys.platform.startswith("linux"):
        return False
    if env is None:
        if (
            not getattr(sys, "frozen", False)
            and not getattr(sys, "_MEIPASS", None)
            and LD_LIBRARY_PATH_ORIG_ENV not in os.environ
        ):
            return False
        target: MutableMapping[str, str] = os.environ
    else:
        target = env

    dirs = tuple(bundle_dirs) if bundle_dirs is not None else _default_bundle_library_dirs()
    had_orig = LD_LIBRARY_PATH_ORIG_ENV in target
    previous = target.get(LD_LIBRARY_PATH_ENV)
    clean = sanitized_linux_library_path(target, bundle_dirs=dirs)

    target.pop(LD_LIBRARY_PATH_ORIG_ENV, None)
    if clean is None:
        target.pop(LD_LIBRARY_PATH_ENV, None)
    else:
        target[LD_LIBRARY_PATH_ENV] = clean

    return had_orig or target.get(LD_LIBRARY_PATH_ENV) != previous


def external_subprocess_env(base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a subprocess environment dict safe for external Linux host binaries."""
    env = dict(os.environ if base_env is None else base_env)
    restore_linux_library_path(env)
    return env
