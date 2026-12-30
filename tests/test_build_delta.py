"""Release-side v2 manifest / delta builder."""

from __future__ import annotations

import json
import zipfile

import pytest

from krok_helper.updater_v2 import manifest as M
from tests.updater_v2_fixtures import (
    build_release,
    copy_previous,
    key_env,
    keypair,
    make_app,
    make_full_zip,
    parse_release_manifest,
    write_legacy_manifest,
)


def test_first_v2_release_builds_delta_from_legacy_full_zip(tmp_path, monkeypatch):
    seed, public = keypair()
    key_env(seed, monkeypatch)
    dist = tmp_path / "dist"
    dist.mkdir()
    prev = dist / "prev"
    prev.mkdir()
    app1 = make_app(tmp_path / "app1", "one")
    make_full_zip(app1, prev / "KaraokeStudio-windows.zip")
    write_legacy_manifest(prev, "4.5.1")
    app2 = make_app(tmp_path / "app2", "two", extra={"_internal/krok_helper/b.py": b"b\n"})
    make_full_zip(app2, dist / "KaraokeStudio-windows.zip")
    (dist / "KaraokeStudio-windows.json").write_text(json.dumps({
        "version": "4.5.2", "schema": 1,
        "parts": {"app": {"sha256": "a" * 64, "asset": "KaraokeStudio-windows-app.zip",
                          "targets": ["Lin-K Lyrics.exe"]}},
    }), encoding="utf-8")
    assert build_release(dist=dist, prev_dir=prev, app=app2, version="4.5.2",
                         prev_tag="v4.5.1", monkeypatch=monkeypatch) == 0

    raw = (dist / "KaraokeStudio-windows-v2.json").read_bytes()
    sig = (dist / "KaraokeStudio-windows-v2.json.sig").read_text()
    parsed = parse_release_manifest(raw, signature=sig, public_key=public)
    assert parsed.chain_versions() == ("4.5.1", "4.5.2")
    assert parsed.delta is not None
    delta_path = dist / parsed.delta.asset
    assert delta_path.is_file()
    with zipfile.ZipFile(delta_path) as archive:
        index = json.loads(archive.read("index.json"))
    assert index["from_version"] == "4.5.1"
    assert index["to_version"] == "4.5.2"
    changed = {item["path"] for item in index["files"]}
    assert "Lin-K Lyrics.exe" in changed
    assert "_internal/krok_helper/b.py" in changed


def test_chain_carries_previous_deltas(tmp_path, monkeypatch):
    seed, public = keypair()
    key_env(seed, monkeypatch)
    dist = tmp_path / "dist"
    dist.mkdir()
    prev = dist / "prev"
    prev.mkdir()
    app1 = make_app(tmp_path / "app1", "one")
    make_full_zip(app1, prev / "KaraokeStudio-windows.zip")
    write_legacy_manifest(prev, "4.5.1")

    app2 = make_app(tmp_path / "app2", "two")
    make_full_zip(app2, dist / "KaraokeStudio-windows.zip")
    assert build_release(dist=dist, prev_dir=prev, app=app2, version="4.5.2",
                         prev_tag="v4.5.1", monkeypatch=monkeypatch) == 0
    copy_previous(dist, prev)
    write_legacy_manifest(prev, "4.5.2")

    app3 = make_app(tmp_path / "app3", "three")
    make_full_zip(app3, dist / "KaraokeStudio-windows.zip")
    assert build_release(dist=dist, prev_dir=prev, app=app3, version="4.5.3",
                         prev_tag="v4.5.2", monkeypatch=monkeypatch) == 0

    raw = (dist / "KaraokeStudio-windows-v2.json").read_bytes()
    sig = (dist / "KaraokeStudio-windows-v2.json.sig").read_text()
    parsed = parse_release_manifest(raw, signature=sig, public_key=public)
    assert parsed.chain_versions() == ("4.5.1", "4.5.2", "4.5.3")
    assert parsed.chain[0].manifest_sha256 is None  # legacy base had no v2 manifest
    assert parsed.chain[1].manifest_sha256 is not None
    assert parsed.chain[1].delta is not None
    assert parsed.chain[2].delta is not None
    assert parsed.min_supported == "4.5.1"
    # A client two versions behind needs both adjacent deltas.
    assert len(M.plan_chain(parsed, "4.5.1")) == 2


def test_unsigned_build_removes_stale_v2_assets(tmp_path, monkeypatch):
    monkeypatch.delenv("KROK_UPDATE_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("KROK_UPDATE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("KROK_SPARKLE_PRIVATE_ED_KEY", raising=False)
    monkeypatch.delenv("KROK_SPARKLE_PUBLIC_ED_KEY", raising=False)
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "KaraokeStudio-windows-v2.json").write_text("stale")
    app = make_app(tmp_path / "app", "one")
    make_full_zip(app, dist / "KaraokeStudio-windows.zip")
    assert build_release(dist=dist, prev_dir=tmp_path / "prev", app=app, version="4.5.2",
                         require_signature=False) == 0
    assert not (dist / "KaraokeStudio-windows-v2.json").exists()


def test_chain_truncation_clears_new_base_delta(tmp_path):
    from types import SimpleNamespace

    from tests.updater_v2_fixtures import load_build_delta

    build_delta = load_build_delta()

    class Entry:
        def __init__(self, version):
            self.version = version

        def as_dict(self):
            previous = f"1.0.{int(self.version.rsplit('.', 1)[1]) - 1}" if self.version != "1.0.1" else None
            return {
                "version": self.version,
                "tag": f"v{self.version}",
                "manifest": "KaraokeStudio-windows-v2.json",
                "manifest_sha256": "0" * 64,
                "manifest_sig": None,
                "delta": None if previous is None else {
                    "asset": f"d-{previous}-to-{self.version}.zip",
                    "sha256": "0" * 64,
                    "size": 1,
                    "from_version": previous,
                },
            }

    limit = M.MAX_CHAIN_VERSIONS
    previous = SimpleNamespace(version=f"1.0.{limit}", chain=[Entry(f"1.0.{i}") for i in range(1, limit + 1)])
    chain = build_delta._chain_from_previous(
        previous=previous,
        previous_raw=b"prev",
        prev_version=f"1.0.{limit}",
        prev_tag=f"v1.0.{limit}",
        new_version=f"1.0.{limit + 1}",
        new_tag=f"v1.0.{limit + 1}",
        manifest_asset="KaraokeStudio-windows-v2.json",
        delta_ref={"asset": "new.zip", "sha256": "0" * 64, "size": 1, "from_version": f"1.0.{limit}"},
    )
    assert len(chain) == limit
    assert chain[0]["version"] == "1.0.2"
    assert chain[0]["delta"] is None
    assert chain[1]["delta"]["from_version"] == "1.0.2"
    assert chain[-1]["version"] == f"1.0.{limit + 1}"


def test_first_v2_release_without_previous_v2_forces_full(tmp_path, monkeypatch):
    seed, public = keypair()
    key_env(seed, monkeypatch)
    dist = tmp_path / "dist"
    dist.mkdir()
    prev = dist / "prev"
    prev.mkdir()
    app1 = make_app(tmp_path / "app1", "one")
    make_full_zip(app1, prev / "KaraokeStudio-windows.zip")
    write_legacy_manifest(prev, "4.5.1")
    app2 = make_app(tmp_path / "app2", "two")
    make_full_zip(app2, dist / "KaraokeStudio-windows.zip")
    assert build_release(dist=dist, prev_dir=prev, app=app2, version="4.5.2",
                         prev_tag="v4.5.1", monkeypatch=monkeypatch,
                         allow_legacy_base=False) == 0
    raw = (dist / "KaraokeStudio-windows-v2.json").read_bytes()
    sig = (dist / "KaraokeStudio-windows-v2.json.sig").read_text()
    parsed = parse_release_manifest(raw, signature=sig, public_key=public)
    assert parsed.chain_versions() == ("4.5.2",)
    assert parsed.delta is None
    assert parsed.min_supported == "4.5.2"
    assert not list(dist.glob("KaraokeStudio-windows-delta-*.zip"))


def _release_with_previous_v2(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    dist.mkdir()
    prev = dist / "prev"
    prev.mkdir()
    app1 = make_app(tmp_path / "app1", "one")
    make_full_zip(app1, prev / "KaraokeStudio-windows.zip")
    write_legacy_manifest(prev, "4.5.1")
    app2 = make_app(tmp_path / "app2", "two")
    make_full_zip(app2, dist / "KaraokeStudio-windows.zip")
    assert build_release(dist=dist, prev_dir=prev, app=app2, version="4.5.2",
                         prev_tag="v4.5.1", monkeypatch=monkeypatch) == 0
    copy_previous(dist, prev)
    write_legacy_manifest(prev, "4.5.2")
    app3 = make_app(tmp_path / "app3", "three")
    make_full_zip(app3, dist / "KaraokeStudio-windows.zip")
    return dist, prev, app3


def _break_previous_signature(prev, mode):
    sig = prev / "KaraokeStudio-windows-v2.json.sig"
    if mode == "missing":
        sig.unlink()
    else:
        other_seed = bytes(range(1, 33))
        from krok_helper.updater_v2 import signing

        raw = (prev / "KaraokeStudio-windows-v2.json").read_bytes()
        sig.write_text(signing.sign_manifest(raw, other_seed), encoding="ascii")


@pytest.mark.parametrize("mode", ["missing", "wrong_key"])
def test_required_signature_rejects_unverified_previous_chain(tmp_path, monkeypatch, mode):
    key_env(keypair()[0], monkeypatch)
    dist, prev, app3 = _release_with_previous_v2(tmp_path, monkeypatch)
    _break_previous_signature(prev, mode)
    with pytest.raises(SystemExit, match="上一版 v2 清单签名校验失败"):
        build_release(dist=dist, prev_dir=prev, app=app3, version="4.5.3",
                      prev_tag="v4.5.2", monkeypatch=monkeypatch)


@pytest.mark.parametrize("mode", ["missing", "wrong_key"])
def test_unverified_previous_chain_is_dropped_without_required_signature(tmp_path, monkeypatch, mode):
    seed, public = keypair()
    key_env(seed, monkeypatch)
    dist, prev, app3 = _release_with_previous_v2(tmp_path, monkeypatch)
    _break_previous_signature(prev, mode)
    assert build_release(dist=dist, prev_dir=prev, app=app3, version="4.5.3", prev_tag="v4.5.2",
                         monkeypatch=monkeypatch, require_signature=False) == 0
    raw = (dist / "KaraokeStudio-windows-v2.json").read_bytes()
    sig = (dist / "KaraokeStudio-windows-v2.json.sig").read_text()
    parsed = parse_release_manifest(raw, signature=sig, public_key=public)
    assert "4.5.1" not in parsed.chain_versions()
