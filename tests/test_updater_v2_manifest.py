"""Schema-2 manifest validation and chain planning."""

from __future__ import annotations

import json

import pytest

from krok_helper.updater_app.version import UPDATER_VERSION
from krok_helper.updater_v2 import manifest as M, signing
from tests.updater_v2_fixtures import (
    build_release,
    key_env,
    keypair,
    make_app,
    make_full_zip,
    parse_release_manifest,
    write_legacy_manifest,
)


@pytest.fixture()
def release_env(tmp_path, monkeypatch):
    seed, public = keypair()
    key_env(seed, monkeypatch)
    dist = tmp_path / "dist"
    dist.mkdir()
    prev = dist / "prev"
    prev.mkdir()
    app1 = make_app(tmp_path / "app1", "v1")
    make_full_zip(app1, prev / "KaraokeStudio-windows.zip")
    write_legacy_manifest(prev, "4.5.1")
    app2 = make_app(tmp_path / "app2", "v2", extra={"_internal/krok_helper/new.py": b"new\n"})
    make_full_zip(app2, dist / "KaraokeStudio-windows.zip")
    assert build_release(dist=dist, prev_dir=prev, app=app2, version="4.5.2", prev_tag="v4.5.1") == 0
    raw = (dist / "KaraokeStudio-windows-v2.json").read_bytes()
    sig = (dist / "KaraokeStudio-windows-v2.json.sig").read_text()
    return dist, prev, app1, app2, raw, sig, public


def test_signed_manifest_parses_and_plans_one_hop(release_env):
    _dist, _prev, _app1, _app2, raw, sig, public = release_env
    parsed = parse_release_manifest(raw, signature=sig, public_key=public)
    assert parsed.version == "4.5.2"
    assert parsed.min_supported == "4.5.1"
    assert parsed.delta is not None
    assert parsed.delta.from_version == "4.5.1"
    hops = M.plan_chain(parsed, "4.5.1")
    assert len(hops) == 1
    assert hops[0].to_version == "4.5.2"
    assert parsed.updater_path == "Updater.exe"


def test_signature_tamper_is_rejected(release_env):
    _dist, _prev, _app1, _app2, raw, sig, _public = release_env
    tampered = raw.replace(b'"4.5.2"', b'"4.5.3"', 1)
    with pytest.raises((M.ManifestError, signing.SignatureError)):
        parse_release_manifest(tampered, signature=sig)
    with pytest.raises(signing.SignatureError):
        parse_release_manifest(raw, signature=sig[:-4] + "AAAA")


def test_manifest_rejects_unsafe_and_duplicate_paths(release_env):
    _dist, _prev, _app1, _app2, raw, _sig, _public = release_env
    payload = json.loads(raw)
    payload["files"]["../evil"] = {"sha256": "0" * 64, "size": 1}
    with pytest.raises(M.ManifestError):
        parse_release_manifest(json.dumps(payload).encode(), verify=False)
    payload = json.loads(raw)
    payload["files"]["A.TXT"] = {"sha256": "0" * 64, "size": 1}
    payload["files"]["a.txt"] = {"sha256": "0" * 64, "size": 1}
    with pytest.raises(M.ManifestError, match="大小写重复"):
        parse_release_manifest(json.dumps(payload).encode(), verify=False)


def test_chain_rejects_missing_local_and_excess_length(release_env):
    _dist, _prev, _app1, _app2, raw, _sig, _public = release_env
    parsed = parse_release_manifest(raw, verify=False)
    with pytest.raises(M.ChainError, match="不在链上"):
        M.plan_chain(parsed, "4.5.1.1")
    with pytest.raises(M.ChainError, match="min_supported"):
        M.plan_chain(parsed, "4.4.9")
    payload = json.loads(raw)
    chain = []
    for index in range(M.MAX_CHAIN_VERSIONS + 1):
        chain.append({
            "version": f"4.5.{index + 1}",
            "tag": f"v4.5.{index + 1}",
            "manifest": None,
            "manifest_sha256": None,
            "manifest_sig": None,
            "delta": None if index == 0 else {
                "asset": f"d{index}.zip", "sha256": "0" * 64, "size": 1,
                "from_version": f"4.5.{index}",
            },
        })
    payload["chain"] = chain
    with pytest.raises(M.ManifestError, match=str(M.MAX_CHAIN_VERSIONS)):
        parse_release_manifest(json.dumps(payload).encode(), verify=False)


def test_chain_at_max_length_plans_every_hop(release_env):
    _dist, _prev, _app1, _app2, raw, _sig, _public = release_env
    payload = json.loads(raw)
    chain = []
    for index in range(M.MAX_CHAIN_VERSIONS):
        version = f"4.6.{index}"
        previous = f"4.6.{index - 1}" if index else None
        chain.append({
            "version": version,
            "tag": f"v{version}",
            "manifest": None,
            "manifest_sha256": None,
            "manifest_sig": None,
            "delta": None if index == 0 else {
                "asset": f"d{index}.zip", "sha256": "0" * 64, "size": 1,
                "from_version": previous,
            },
        })
    payload["version"] = chain[-1]["version"]
    payload["tag"] = chain[-1]["tag"]
    payload["min_supported"] = chain[0]["version"]
    payload["delta"] = chain[-1]["delta"]
    payload["chain"] = chain
    parsed = parse_release_manifest(json.dumps(payload).encode(), verify=False)
    assert len(M.plan_chain(parsed, "4.6.3")) == M.MAX_CHAIN_VERSIONS - 4
    assert len(M.plan_chain(parsed, "4.6.0")) == M.MAX_CHAIN_VERSIONS - 1
    with pytest.raises(M.ChainError):
        M.plan_chain(parsed, "4.5.0")


def test_runtime_files_must_be_declared_in_files(release_env):
    _dist, _prev, _app1, _app2, raw, _sig, _public = release_env
    payload = json.loads(raw)
    payload["runtime_files"] = ["_internal/missing.dll"]
    with pytest.raises(M.ManifestError, match="runtime_files"):
        parse_release_manifest(json.dumps(payload).encode(), verify=False)


def test_updater_version_is_optional_and_validated(release_env):
    _dist, _prev, _app1, _app2, raw, _sig, _public = release_env
    payload = json.loads(raw)
    assert payload["updater"]["version"] == UPDATER_VERSION
    assert parse_release_manifest(json.dumps(payload).encode(), verify=False).updater_version == UPDATER_VERSION

    payload["updater"].pop("version")
    assert parse_release_manifest(json.dumps(payload).encode(), verify=False).updater_version == 0

    for bad in ("1", -1, 1.5):
        payload["updater"]["version"] = bad
        with pytest.raises(M.ManifestError, match="updater.version"):
            parse_release_manifest(json.dumps(payload).encode(), verify=False)


def test_updater_version_is_read_from_the_updater_object(release_env):
    _dist, _prev, _app1, _app2, raw, _sig, _public = release_env
    payload = json.loads(raw)
    payload["updater"]["version"] = 7
    # 旧顶层字段不再参与解析。
    payload["updater_version"] = 9

    assert parse_release_manifest(json.dumps(payload).encode(), verify=False).updater_version == 7
