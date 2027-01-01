"""Shared fixtures for Updater v2 tests."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import shutil
import sys
import zipfile
from functools import partial
from pathlib import Path

from krok_helper.updater_v2 import ed25519
from krok_helper.updater_v2.manifest import parse_manifest

# The fixture builds Windows x64 releases even when pytest runs on another platform.
RELEASE_PLATFORM = "windows-x64"
parse_release_manifest = partial(parse_manifest, expected_platform=RELEASE_PLATFORM)

ROOT = Path(__file__).resolve().parents[1]

#: An unchanged, incompressible payload so the full package outweighs the
#: deltas as in real releases (the runner falls back when deltas >= full).
_BULK = b"".join(hashlib.sha256(i.to_bytes(4, "little")).digest() for i in range(8192))


def load_build_delta():
    name = "build_delta_for_tests"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "build_delta.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def keypair(seed: bytes = bytes(range(32))) -> tuple[bytes, bytes]:
    return seed, ed25519.public_key_from_seed(seed)


def key_env(seed: bytes, monkeypatch) -> bytes:
    public = ed25519.public_key_from_seed(seed)
    monkeypatch.setenv("KROK_UPDATE_PRIVATE_KEY", base64.b64encode(seed).decode())
    monkeypatch.setenv("KROK_UPDATE_PUBLIC_KEY", base64.b64encode(public).decode())
    return public


def make_app(root: Path, marker: str, *, extra: dict[str, bytes] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "_internal" / "krok_helper").mkdir(parents=True, exist_ok=True)
    (root / "_internal" / "strange_uta_game").mkdir(parents=True, exist_ok=True)
    (root / "_internal" / "PyQt6").mkdir(parents=True, exist_ok=True)
    (root / "Lin-K Lyrics.exe").write_bytes(f"exe:{marker}".encode())
    (root / "Updater.exe").write_bytes(f"updater:{marker}".encode())
    (root / "_internal" / "krok_helper" / "a.py").write_bytes(f"code:{marker}\n".encode())
    (root / "_internal" / "strange_uta_game" / "s.txt").write_bytes(b"sug fixed\n")
    (root / "_internal" / "PyQt6" / "Qt6Core.dll").write_bytes(b"qt fixed\n")
    (root / "_internal" / "base_library.zip").write_bytes(b"base fixed\n")
    (root / "_internal" / "PyQt6" / "bulk.bin").write_bytes(_BULK)
    for rel, data in (extra or {}).items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def make_full_zip(app: Path, path: Path, prefix: str = "Lin-K Lyrics") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in sorted(app.rglob("*")):
            if file.is_file():
                archive.write(file, f"{prefix}/{file.relative_to(app).as_posix()}")
    return path


def write_legacy_manifest(prev_dir: Path, version: str, asset_base: str = "KaraokeStudio-windows") -> None:
    (prev_dir / f"{asset_base}.json").write_text(
        json.dumps({"version": version, "schema": 1, "parts": {}}), encoding="utf-8"
    )


def build_release(
    *,
    dist: Path,
    prev_dir: Path,
    app: Path,
    version: str,
    prev_tag: str | None = None,
    asset_base: str = "KaraokeStudio-windows",
    monkeypatch=None,
    seed: bytes = bytes(range(32)),
    require_signature: bool = True,
    allow_legacy_base: bool = True,
) -> int:
    build_delta = load_build_delta()
    build_delta.read_app_version = lambda: version
    if monkeypatch is not None:
        key_env(seed, monkeypatch)
    return build_delta.run(
        type(
            "Args",
            (),
            {
                "platform": RELEASE_PLATFORM,
                "asset_base": asset_base,
                "dist_root": dist,
                "prev_dir": prev_dir,
                "app_dir": app,
                "updater_name": None,
                "tag": f"v{version}",
                "prev_tag": prev_tag,
                "require_signature": require_signature,
                "allow_legacy_base": allow_legacy_base,
            },
        )()
    )


def copy_previous(dist: Path, prev_dir: Path, asset_base: str = "KaraokeStudio-windows") -> None:
    shutil.copy2(dist / f"{asset_base}.zip", prev_dir / f"{asset_base}.zip")
    shutil.copy2(dist / f"{asset_base}-v2.json", prev_dir / f"{asset_base}-v2.json")
    shutil.copy2(dist / f"{asset_base}-v2.json.sig", prev_dir / f"{asset_base}-v2.json.sig")
