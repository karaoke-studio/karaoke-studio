"""Create the isolated packaging environment ``build/pkg-venv``.

PyInstaller collects every module its import graph can reach in the Python
it runs on, including optional imports such as urllib3's
``from backports import zstd``.  Building in the machine's own Python let
whatever happened to be installed there leak into the package: aqtinstall,
installed only when the Qt SDK cache missed, brought ``backports.zstd`` and
``defusedxml`` into 5.0.0.2 but not 5.0.1.

Every build therefore recreates the venv and syncs it to
``scripts/build-requirements.lock`` with hashes required.  A venv does not
see system or user site-packages, and ``uv pip sync`` removes anything not in
the lock, so the package contents depend only on the lock file.  Build tools
(aqtinstall, cmake, ninja, uv itself) stay in other environments.

Runs with the standard library only, on the base interpreter the venv is
created from.  Prints the venv's Python path on the last line.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

import build_pedalboard_arm64

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOCK_FILE = PROJECT_ROOT / "scripts" / "build-requirements.lock"
VENV_DIR = PROJECT_ROOT / "build" / "pkg-venv"
# The installer only; it never enters the packaging environment.
UV_REQUIREMENT = "uv==0.13.13"


def venv_python(venv: Path = VENV_DIR) -> Path:
    if os.name == "nt":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def _uv_command() -> list[str]:
    found = shutil.which("uv")
    if found:
        return [found]
    probe = subprocess.run(
        [sys.executable, "-m", "uv", "--version"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if probe.returncode != 0:
        print(f"Installing {UV_REQUIREMENT} for {sys.executable}...", flush=True)
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", UV_REQUIREMENT],
            check=True,
        )
    return [sys.executable, "-m", "uv"]


def _without_pedalboard(lock: str) -> str:
    """Drop the locked pedalboard entry, which has no Windows ARM64 file."""
    entry = f"pedalboard=={build_pedalboard_arm64.VERSION} "
    kept, dropping, found = [], False, False
    for line in lock.splitlines(keepends=True):
        if not line.startswith((" ", "#")):
            dropping = line.startswith(entry)
            found = found or dropping
        if not dropping:
            kept.append(line)
    if not found:
        raise RuntimeError(f"{LOCK_FILE.name} no longer pins {entry.strip()}; "
                           "update scripts/build_pedalboard_arm64.py to the locked version")
    return "".join(kept)


def main() -> int:
    if not LOCK_FILE.is_file():
        print(f"Missing lock file: {LOCK_FILE}", file=sys.stderr)
        return 1
    uv = _uv_command()
    print(f"Creating packaging venv {VENV_DIR} from {sys.executable}...", flush=True)
    # --clear: never reuse a previous build's venv, so nothing installed by an
    # earlier run or by hand can survive into this package.
    subprocess.run(
        [*uv, "venv", "--clear", "--no-project", "--python", sys.executable, str(VENV_DIR)],
        check=True,
    )
    python = venv_python()
    lock_file, pedalboard, env = LOCK_FILE, None, None
    if sysconfig.get_platform() == "win-arm64":
        lock_file = VENV_DIR.with_name("build-requirements.win-arm64.lock")
        lock_file.write_text(_without_pedalboard(LOCK_FILE.read_text(encoding="utf-8")), encoding="utf-8")
        pedalboard = build_pedalboard_arm64.build(uv)
        # hdiffpatch is compiled from its sdist here. Its LZHAM codec spins on the
        # x86-only _mm_pause; __yield is the ARM64 counterpart ('#' means '=' in CL).
        env = {**os.environ, "CL": f"{os.environ.get('CL', '')} /D_mm_pause#__yield".strip()}
    print(f"Syncing {LOCK_FILE.name} into the packaging venv...", flush=True)
    subprocess.run(
        [*uv, "pip", "sync", "--python", str(python), "--require-hashes", str(lock_file)],
        check=True,
        env=env,
    )
    if pedalboard is not None:
        subprocess.run(
            [*uv, "pip", "install", "--python", str(python), "--no-deps", str(pedalboard)],
            check=True,
        )
        subprocess.run([str(python), "-c", build_pedalboard_arm64.SMOKE], check=True)
    # Fails loudly if the venv could still see the base interpreter's packages.
    subprocess.run(
        [
            str(python),
            "-c",
            "import site, sys; "
            "assert sys.prefix != sys.base_prefix, 'not a venv'; "
            "assert not site.ENABLE_USER_SITE, 'user site-packages visible'",
        ],
        check=True,
    )
    print(python, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
