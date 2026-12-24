"""CPU architecture of the running interpreter (not of the machine)."""
from __future__ import annotations

import platform
import sys
import sysconfig


def process_arch() -> str:
    """Return ``arm64`` or ``x64`` for the current process.

    Windows on ARM also runs x64 programs, and ``platform.machine()`` reports the
    ARM64 CPU inside them. Sidecars, native modules and update packages have to
    match the process, so Windows asks the interpreter build instead.
    """
    if sys.platform == "win32":
        return "arm64" if sysconfig.get_platform() == "win-arm64" else "x64"
    return "arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "x64"
