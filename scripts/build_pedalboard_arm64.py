"""Build the pedalboard wheel for the Windows ARM64 package.

PyPI has no win_arm64 wheel (and no sdist) for pedalboard, which the timing
editor needs for playback.  Upstream's ARM64 support is still an open pull
request (https://github.com/spotify/pedalboard/pull/524), so the wheel is
built from that exact commit.  Its submodules are pinned by the commit too.
Its version must equal the one in build-requirements.lock; build_env.py
installs it in place of that entry.

There is no published hash to compare a locally compiled wheel with.  The commit
pins the sources; ``verify`` checks what came out of the compiler, and
``SMOKE`` is run by build_env.py in the packaging environment.

Delete this script and its use in build_env.py once PyPI ships the wheel.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import sysconfig
import zipfile
from pathlib import Path

from check_package_arch import ARM64, pe_machine

URL = "https://github.com/spotify/pedalboard.git"
REVISION = "7a832e63b6b6af2a0b25114560b1a03c519327a3"
VERSION = "0.9.26"
# vendors/pybind11 is left out: CMake takes pybind11 from the build requirements.
SUBMODULES = ("JUCE", "vendors/rubberband", "vendors/lame", "vendors/libgsm")
BUILD_CONSTRAINTS = "scikit-build-core==1.2.1\npybind11==3.1.0\n"
# The two native code paths the timing editor uses: slowed-down playback and audio files.
SMOKE = """
import io, numpy, pedalboard
from pedalboard.io import AudioFile
tone = numpy.sin(numpy.arange(44100, dtype="float32") * 0.0627)[None]
slow = pedalboard.time_stretch(tone, 44100, stretch_factor=0.5)
assert abs(slow.shape[1] - 88200) < 4410 and numpy.abs(slow).max() > 0.5, slow.shape
buffer = io.BytesIO()
with AudioFile(buffer, "w", 44100, 1, format="mp3") as output:
    output.write(tone)
buffer.seek(0)
with AudioFile(buffer) as encoded:
    assert numpy.abs(encoded.read(encoded.frames)).max() > 0.5
"""
CACHE = Path.home() / ".cache" / "krok-helper" / "pedalboard-arm64"


def wheel_path() -> Path:
    tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
    return CACHE / REVISION[:12] / f"pedalboard-{VERSION}-{tag}-{tag}-win_arm64.whl"


def _checkout(source: Path) -> None:
    if not (source / ".git").exists():
        source.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(source)], check=True)
        subprocess.run(["git", "-C", str(source), "remote", "add", "origin", URL], check=True)
    git = ["git", "-C", str(source)]
    subprocess.run([*git, "fetch", "-q", "--depth", "1", "origin", REVISION], check=True)
    subprocess.run([*git, "checkout", "-q", "--force", "--detach", REVISION], check=True)
    # --force also completes a checkout that an earlier run left half done.
    subprocess.run([*git, "submodule", "update", "--init", "--force", "--depth", "1", *SUBMODULES], check=True)


def verify(wheel: Path) -> None:
    """Reject a wheel of another version, or one whose extensions are not ARM64."""
    with zipfile.ZipFile(wheel) as archive:
        broken = archive.testzip()
        if broken:
            raise RuntimeError(f"{wheel.name}: {broken} is damaged")
        metadata = archive.read(f"pedalboard-{VERSION}.dist-info/METADATA").decode("utf-8")
        extensions = [name for name in archive.namelist() if name.endswith((".pyd", ".dll"))]
        foreign = [name for name in extensions if pe_machine(archive.open(name)) != ARM64]
    if f"\nVersion: {VERSION}\n" not in metadata.replace("\r\n", "\n"):
        raise RuntimeError(f"{wheel.name} does not contain pedalboard {VERSION}")
    if not extensions or foreign:
        raise RuntimeError(f"{wheel.name} has no ARM64 extension: {foreign or 'none found'}")


def build(uv: list[str]) -> Path:
    if sysconfig.get_platform() != "win-arm64":
        raise RuntimeError("pedalboard is only built from source for Windows ARM64")
    wheel = wheel_path()
    if wheel.is_file():
        verify(wheel)
        print(f"Using cached {wheel}", flush=True)
        return wheel
    source = CACHE / "src"
    _checkout(source)
    constraints = CACHE / "build-constraints.txt"
    constraints.write_text(BUILD_CONSTRAINTS, encoding="ascii")
    output = CACHE / "out"
    shutil.rmtree(output, ignore_errors=True)
    print("Building pedalboard for Windows ARM64 (several minutes)...", flush=True)
    subprocess.run(
        [*uv, "build", "--wheel", "--python", sys.executable, "--build-constraints", str(constraints),
         "--out-dir", str(output), str(source)],
        check=True,
        # MSBuild compiles one file at a time unless told otherwise.
        env={**os.environ, "CL": f"{os.environ.get('CL', '')} /MP4".strip()},
    )
    built = output / wheel.name
    if not built.is_file():
        raise RuntimeError(f"Unexpected wheel: {[p.name for p in output.iterdir()]}, expected {wheel.name}")
    verify(built)
    wheel.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(built, wheel)
    return wheel


if __name__ == "__main__":
    print(build([shutil.which("uv")] if shutil.which("uv") else [sys.executable, "-m", "uv"]))
