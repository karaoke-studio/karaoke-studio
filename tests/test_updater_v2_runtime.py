"""Runtime-part identity rules for v2 delta updates.

The full ZIP can carry a freshly built runtime while the published runtime part
is reused from an older release.  A v2 update must therefore trust the legacy
runtime-part hash, not full-ZIP runtime bytes, and must never include runtime
files in a delta pack.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from krok_helper.updater_v2 import install, patch
from tests.updater_v2_fixtures import (
    build_release,
    key_env,
    keypair,
    make_app,
    make_full_zip,
    write_legacy_manifest,
)

RUNTIME_FILE = "_internal/PyQt6/Qt6Core.dll"


def _setup_release(tmp_path, monkeypatch, *, part_sha: str = "a" * 64):
    seed, public = keypair()
    key_env(seed, monkeypatch)
    dist = tmp_path / "dist"
    dist.mkdir()
    prev = dist / "prev"
    prev.mkdir()
    old = make_app(tmp_path / "old", "one")
    make_full_zip(old, prev / "KaraokeStudio-windows.zip")
    write_legacy_manifest(prev, "4.5.1")
    new = make_app(tmp_path / "new", "two")
    (new / RUNTIME_FILE).write_bytes(b"fresh full-zip runtime\n")
    make_full_zip(new, dist / "KaraokeStudio-windows.zip")
    # The release's schema-1 manifest says the runtime part is unchanged.
    (dist / "KaraokeStudio-windows.json").write_text(json.dumps({
        "version": "4.5.2", "schema": 1,
        "parts": {"runtime": {"sha256": part_sha, "asset": "KaraokeStudio-windows-runtime.zip",
                              "targets": ["_internal/PyQt6"]}},
    }), encoding="utf-8")
    assert build_release(dist=dist, prev_dir=prev, app=new, version="4.5.2",
                         prev_tag="v4.5.1", monkeypatch=monkeypatch) == 0
    raw = (dist / "KaraokeStudio-windows-v2.json").read_bytes()
    sig = (dist / "KaraokeStudio-windows-v2.json.sig").read_text()
    from krok_helper.updater_v2 import manifest as M

    return old, dist, M.parse_manifest(raw, signature=sig, public_key=public), part_sha


def test_runtime_part_hash_is_authoritative_over_full_zip_bytes(tmp_path, monkeypatch):
    old, _dist, target, part_sha = _setup_release(tmp_path, monkeypatch)
    install_dir = tmp_path / "install"
    import shutil

    shutil.copytree(old, install_dir)
    (install_dir / RUNTIME_FILE).write_bytes(b"old reused runtime\n")
    (install_dir / "_internal" / ".installed_manifest.json").write_text(json.dumps({
        "version": "4.5.1", "schema": 1,
        "parts": {"runtime": {"sha256": part_sha}},
    }), encoding="utf-8")

    ok, reason = install.runtime_matches(target, None, install_dir)
    assert ok, reason
    # The full-ZIP hash differs; the test proves the part hash wins.
    from krok_helper.updater_v2.hashing import sha256_path

    assert sha256_path(install_dir / RUNTIME_FILE)[0] != target.files[RUNTIME_FILE].sha256

    (install_dir / "_internal" / ".installed_manifest.json").write_text(json.dumps({
        "version": "4.5.1", "schema": 1,
        "parts": {"runtime": {"sha256": "different"}},
    }), encoding="utf-8")
    ok, reason = install.runtime_matches(target, None, install_dir)
    assert not ok
    assert "runtime part" in reason


def test_delta_pack_never_contains_runtime_files(tmp_path, monkeypatch):
    _old, dist, target, _part_sha = _setup_release(tmp_path, monkeypatch)
    delta = dist / target.delta.asset
    with zipfile.ZipFile(delta) as archive:
        index = json.loads(archive.read("index.json"))
    changed = {item["path"] for item in index["files"]}
    assert RUNTIME_FILE not in changed
    assert not any(path.startswith("_internal/PyQt6") for path in changed)
    assert RUNTIME_FILE in target.runtime_files


def test_final_hash_verify_can_skip_runtime(tmp_path):
    from krok_helper.updater_v2.hashing import sha256_path

    stage = tmp_path / "stage"
    root = tmp_path / "root"
    stage.mkdir()
    root.mkdir()
    (root / "app.exe").write_bytes(b"app")
    (root / "runtime.dll").write_bytes(b"runtime")
    patch.verify_staged_and_local(
        stage, root,
        {"app.exe": sha256_path(root / "app.exe")[0], "runtime.dll": "different"},
        skip={"runtime.dll"},
    )
