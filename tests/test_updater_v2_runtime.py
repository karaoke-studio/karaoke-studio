"""Unified all-in-one delta: runtime files are ordinary files.

Once the first v2 release forces a full install, every v2 client has the same
canonical tree; runtime files can therefore be diffed and verified like app
files, with no separate runtime-part identity.
"""

from __future__ import annotations

import json
import zipfile

from tests.updater_v2_fixtures import (
    build_release,
    key_env,
    keypair,
    make_app,
    make_full_zip,
    write_legacy_manifest,
)

RUNTIME_FILE = "_internal/PyQt6/Qt6Core.dll"


def test_unified_delta_includes_runtime_files(tmp_path, monkeypatch):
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
    (new / RUNTIME_FILE).write_bytes(b"fresh runtime\n")
    make_full_zip(new, dist / "KaraokeStudio-windows.zip")
    assert build_release(dist=dist, prev_dir=prev, app=new, version="4.5.2",
                         prev_tag="v4.5.1", monkeypatch=monkeypatch) == 0
    from krok_helper.updater_v2 import manifest as M

    raw = (dist / "KaraokeStudio-windows-v2.json").read_bytes()
    sig = (dist / "KaraokeStudio-windows-v2.json.sig").read_text()
    target = M.parse_manifest(raw, signature=sig, public_key=public)
    with zipfile.ZipFile(dist / target.delta.asset) as archive:
        index = json.loads(archive.read("index.json"))
    changed = {item["path"] for item in index["files"]}
    assert RUNTIME_FILE in changed
    assert RUNTIME_FILE in target.runtime_files
    assert RUNTIME_FILE in target.files
