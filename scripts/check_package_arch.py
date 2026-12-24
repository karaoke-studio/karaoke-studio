"""Fail when a Windows ARM64 package contains programs for another CPU.

An x64 DLL or extension module cannot be loaded into the ARM64 process and
would only surface as a missing feature on the user's machine.  Separate
programs may stay x64 because Windows on ARM emulates them; they are listed
in ``EMULATED`` with the reason.
"""

from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path
from typing import BinaryIO

ARM64 = 0xAA64
MACHINES = {0x014C: "x86", 0x8664: "x64", ARM64: "arm64"}
EMULATED = {
    # Upstream has no Windows ARM64 build.
    "_internal/tools/aria2/aria2c.exe",
    # The pinned 2.5.4 release has no Windows ARM64 build.
    "_internal/tools/deno/deno.exe",
}
SUFFIXES = {".exe", ".dll", ".pyd"}


def pe_machine(opened: BinaryIO) -> int | None:
    """Return the PE machine type, or None when the file is not a PE image."""
    with opened as stream:
        header = stream.read(64)
        if len(header) < 64 or header[:2] != b"MZ":
            return None
        stream.seek(struct.unpack_from("<I", header, 60)[0])
        signature = stream.read(6)
    if len(signature) < 6 or signature[:4] != b"PE\0\0":
        return None
    return struct.unpack_from("<H", signature, 4)[0]


def foreign_binaries(root: Path) -> list[str]:
    found = []
    for path in sorted(root.rglob("*")):
        if path.suffix.lower() not in SUFFIXES or not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        machine = pe_machine(path.open("rb"))
        if machine in (None, ARM64) or relative in EMULATED:
            continue
        found.append(f"{relative} ({MACHINES.get(machine, hex(machine))})")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("package", type=Path)
    package = parser.parse_args(argv).package
    if not package.is_dir():
        print(f"Package directory not found: {package}")
        return 1
    found = foreign_binaries(package)
    if found:
        print("Binaries that an ARM64 process cannot load:")
        for item in found:
            print(f"  {item}")
        return 1
    print("Package architecture check passed (arm64).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
