"""Signed adjacent Sparkle patches and a reproducible archive for a single install."""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
import subprocess
import zipfile

from .macos_feed import MacDelta, MacFeed, macos_versions
from ..updater_v2 import MAX_CHAIN_VERSIONS, signing


@dataclass(frozen=True)
class Hop:
    version: str
    container_length: int
    delta: MacDelta


@dataclass(frozen=True)
class Chain:
    version: str
    hops: tuple[Hop, ...] = ()
    legacy: tuple[str, ...] = ()
    archive_length: int = 0
    archive_signature: str = ""

    def encode(self) -> str:
        return json.dumps({"schema": 1, **asdict(self)}, separators=(",", ":"), sort_keys=True)

    def plan(self, current_build: str, full_size: int) -> tuple[Hop, ...]:
        for index, hop in enumerate(self.hops):
            if macos_versions(hop.delta.from_version)[1] == current_build:
                steps = self.hops[index:]
                if sum(step.delta.length for step in steps) < full_size:
                    return steps
                break
        return ()


def _build(version: str) -> tuple[int, ...]:
    return tuple(map(int, macos_versions(version)[1].split(".")))


def verified_chain(feed: MacFeed, public_key: str) -> Chain:
    """Bind every source, destination, Range and payload digest to the release key."""
    signing.verify_manifest(feed.chain.encode(), feed.chain_signature, base64.b64decode(public_key, validate=True))
    data = json.loads(feed.chain)
    if data["schema"] != 1 or data["version"] != feed.version or len(data["hops"]) >= MAX_CHAIN_VERSIONS:
        raise ValueError("Invalid macOS chain")
    hops = []
    for row in data["hops"]:
        delta = MacDelta(**row["delta"])
        step = Hop(row["version"], row["container_length"], delta)
        if ((hops and hops[-1].version != delta.from_version)
                or _build(delta.from_version) >= _build(step.version)
                or delta.offset < 0 or delta.length <= 0
                or delta.offset + delta.length > step.container_length
                or not re.fullmatch(r"[a-f0-9]{64}", delta.sha256)
                or len(base64.b64decode(delta.signature, validate=True)) != 64):
            raise ValueError("Invalid macOS chain hop")
        hops.append(step)
    if hops and hops[-1].version != feed.version:
        raise ValueError("Wrong macOS chain target")
    if len(hops) > 1 and (data["archive_length"] <= 0 or
                          len(base64.b64decode(data["archive_signature"], validate=True)) != 64):
        raise ValueError("Missing reconstructed ZIP signature")
    return Chain(feed.version, tuple(hops), tuple(data["legacy"]),
                 data["archive_length"], data["archive_signature"])


def write_install_archive(app: Path, archive: Path) -> None:
    """Produce the same bytes on CI and the client regardless of mtimes or zlib.

    Only the signature and size travel in the feed. The public ditto ZIP is
    still the full fallback, with its own signature.
    """
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as output:
        for path in [app, *sorted(app.rglob("*"), key=lambda p: p.relative_to(app).as_posix())]:
            mode = path.lstat().st_mode
            name = path.relative_to(app.parent).as_posix()
            directory = stat.S_ISDIR(mode)
            info = zipfile.ZipInfo(name + ("/" if directory else ""))
            info.create_system = 3
            info.external_attr = (mode << 16) | (16 if directory else 0)
            if stat.S_ISREG(mode):
                with path.open("rb") as source, output.open(info, "w") as dest:
                    shutil.copyfileobj(source, dest)
            elif stat.S_ISLNK(mode):
                output.writestr(info, os.fsencode(os.readlink(path)))
            elif directory:
                output.writestr(info, b"")
            else:
                raise ValueError("Unsupported application file type")


def reconstruct(bundle: Path, steps: tuple[Hop, ...], patches: list[Path], archive: Path,
                progress: Callable[[int, int], None]) -> None:
    """Keep the installed app untouched. Never launch intermediate versions."""
    helper = bundle / "Contents/MacOS/BinaryDelta"
    if not steps:
        raise ValueError("No macOS deltas to apply")
    current = bundle
    for index, (step, patch) in enumerate(zip(steps, patches, strict=True)):
        progress(index, len(steps))
        output = archive.parent / f"stage-{index}" / "Lin-K Lyrics.app"
        output.parent.mkdir()
        subprocess.run([str(helper), "apply", str(current), str(output), str(patch)],
                       check=True, capture_output=True, timeout=600)
        metadata = plistlib.loads((output / "Contents/Info.plist").read_bytes())
        if metadata.get("CFBundleVersion") != macos_versions(step.version)[1]:
            raise ValueError("Applied the wrong macOS delta")
        if index:
            shutil.rmtree(archive.parent / f"stage-{index - 1}")
        current = output
        patch.unlink()
    # The caller owns the scratch directory and reclaims the last stage.
    write_install_archive(current, archive)
    progress(len(steps), len(steps))
