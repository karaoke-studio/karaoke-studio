"""Updater self-update: manifest field, delta-chain rebuild and handoff."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from krok_helper.updater_app.version import UPDATER_VERSION
from krok_helper.updater_v2 import manifest as M
from krok_helper.updater_v2 import self_update
from tests.updater_v2_fixtures import (
    build_release,
    key_env,
    keypair,
    load_build_delta,
    make_app,
    make_full_zip,
    write_legacy_manifest,
)

LOG = logging.getLogger("tests.self-update")


@pytest.fixture()
def handoff_env(tmp_path, monkeypatch):
    seed, _public = keypair()
    key_env(seed, monkeypatch)
    dist = tmp_path / "dist"
    dist.mkdir()
    prev = tmp_path / "prev"
    prev.mkdir()
    app_old = make_app(tmp_path / "app-old", "old")
    make_full_zip(app_old, prev / "KaraokeStudio-windows.zip")
    write_legacy_manifest(prev, "1.0.0")
    app_new = make_app(tmp_path / "app-new", "new")
    make_full_zip(app_new, dist / "KaraokeStudio-windows.zip")
    # Simulate a newer Updater build in the target release: its manifest declares
    # one version above the installed (baseline 0) Updater.
    build_delta = load_build_delta()
    monkeypatch.setattr(build_delta, "UPDATER_VERSION", UPDATER_VERSION + 1)
    assert build_release(dist=dist, prev_dir=prev, app=app_new, version="1.0.1", prev_tag="v1.0.0") == 0
    manifest = M.parse_manifest(
        (dist / "KaraokeStudio-windows-v2.json").read_bytes(), verify=False
    )
    installed = make_app(tmp_path / "installed", "old")
    (installed / "Updater.exe").write_bytes((app_old / "Updater.exe").read_bytes())
    return dist, manifest, installed, app_old, app_new


def _serve_deltas(monkeypatch, dist: Path, calls: list[str] | None = None):
    def fake_download(dest, candidates, expected, **kwargs):
        name = Path(dest).name
        if calls is not None:
            calls.append(name)
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dist / name, dest)
        return True

    monkeypatch.setattr(self_update, "download_verified", fake_download)


def test_needs_self_update_compares_the_declared_version():
    assert UPDATER_VERSION == 0
    assert self_update.needs_self_update(SimpleNamespace(updater_version=1))
    assert not self_update.needs_self_update(SimpleNamespace(updater_version=0))
    assert not self_update.needs_self_update(SimpleNamespace())


def test_manifest_carries_the_updater_version(handoff_env):
    dist, manifest, *_ = handoff_env
    payload = json.loads((dist / "KaraokeStudio-windows-v2.json").read_bytes())
    assert manifest.updater_version == UPDATER_VERSION + 1
    assert payload["updater_version"] == UPDATER_VERSION + 1
    assert "version" not in payload["updater"]


def test_build_updater_bytes_rebuilds_from_the_signed_chain(handoff_env, tmp_path, monkeypatch):
    dist, manifest, installed, _app_old, app_new = handoff_env
    _serve_deltas(monkeypatch, dist)
    hops = M.plan_chain(manifest, "1.0.0")
    assert len(hops) == 1

    data = self_update.build_updater_bytes(
        manifest=manifest,
        hops=hops,
        app_dir=installed,
        args=SimpleNamespace(urls=[("github", "https://example.invalid/x")], proxy_url=""),
        discovery=SimpleNamespace(source_id="github"),
        deltas_dir=tmp_path / "deltas",
        log=LOG,
    )

    assert data == (app_new / "Updater.exe").read_bytes()


def test_replace_local_updater_keeps_the_previous_copy(handoff_env):
    _dist, _manifest, installed, _app_old, _app_new = handoff_env
    target = installed / "Updater.exe"
    previous = target.read_bytes()

    self_update.replace_local_updater(installed, "Updater.exe", b"updater:new", LOG)

    assert target.read_bytes() == b"updater:new"
    assert (installed / "Updater.exe.old").read_bytes() == previous


def test_replace_local_updater_retries_transient_locks(handoff_env, monkeypatch):
    _dist, _manifest, installed, _app_old, _app_new = handoff_env
    real_replace = os.replace
    calls = 0
    sleeps: list[float] = []

    def flaky_replace(src, dst):
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise PermissionError("locked by scanner")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky_replace)
    monkeypatch.setattr(self_update.time, "sleep", sleeps.append)

    self_update.replace_local_updater(installed, "Updater.exe", b"updater:new", LOG)

    assert (installed / "Updater.exe").read_bytes() == b"updater:new"
    assert sleeps == [1.0, 1.0]


def test_replace_local_updater_gives_up_after_ten_seconds(handoff_env, monkeypatch):
    _dist, _manifest, installed, _app_old, _app_new = handoff_env
    attempts = 0
    sleeps: list[float] = []

    def always_locked(src, dst):
        nonlocal attempts
        attempts += 1
        raise PermissionError("locked by scanner")

    monkeypatch.setattr(os, "replace", always_locked)
    monkeypatch.setattr(self_update.time, "sleep", sleeps.append)

    with pytest.raises(self_update.DeltaError, match="备份本地 Updater"):
        self_update.replace_local_updater(installed, "Updater.exe", b"updater:new", LOG)

    assert attempts == 11
    assert len(sleeps) == 10


def test_try_self_update_hands_off_and_caches_the_delta(handoff_env, tmp_path, monkeypatch):
    dist, manifest, installed, _app_old, app_new = handoff_env
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "1.0.0")
    found = SimpleNamespace(
        manifest=manifest, source_id="github", raw=manifest.raw, signature="sig"
    )
    downloaded: list[str] = []
    _serve_deltas(monkeypatch, dist, downloaded)
    handoffs: list[bytes] = []
    monkeypatch.setattr(
        self_update,
        "restart_with_updater",
        lambda data, *, updater_path, log, cache_dir=None, full_only_tag=None: handoffs.append(data) or 0,
    )
    args = SimpleNamespace(
        urls=[("github", "https://example.invalid/x")],
        proxy_url="",
        target_tag="v1.0.1",
        target_version="1.0.1",
        internal_name="_internal",
        app_dir=installed,
    )
    work_dir = tmp_path / "work"

    code = self_update.try_self_update(
        found=found, args=args, app_dir=installed, work_dir=work_dir, log=LOG
    )

    assert code == 0
    assert (installed / "Updater.exe").read_bytes() == (app_new / "Updater.exe").read_bytes()
    assert handoffs == [(app_new / "Updater.exe").read_bytes()]
    # The delta lands in the runner's cache directory so the child reuses it.
    delta = manifest.chain[-1].delta
    assert delta is not None
    assert (work_dir / "v2" / "deltas" / delta.asset).is_file()
    assert downloaded == [delta.asset]
    # The signed manifest is cached for the child, so it is not fetched twice.
    cache = work_dir / "v2" / "manifest-cache"
    assert (cache / "v1.0.1.json").read_bytes() == manifest.raw
    assert (cache / "v1.0.1.sig").read_text(encoding="ascii") == "sig"


def test_self_update_falls_back_to_the_full_package(handoff_env, tmp_path, monkeypatch):
    """Delta rebuild fails (local bytes changed) -> extract Updater from the full zip."""
    dist, manifest, installed, _app_old, app_new = handoff_env
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "1.0.0")
    (installed / "Updater.exe").write_bytes(b"locally-modified")
    found = SimpleNamespace(
        manifest=manifest, source_id="github", raw=manifest.raw, signature="sig"
    )
    _serve_deltas(monkeypatch, dist)
    spawns: list[dict] = []
    monkeypatch.setattr(
        self_update,
        "restart_with_updater",
        lambda data, **kwargs: spawns.append(kwargs) or 0,
    )
    args = SimpleNamespace(
        urls=[("github", "https://example.invalid/x")],
        proxy_url="",
        target_tag="v1.0.1",
        target_version="1.0.1",
        internal_name="_internal",
        app_dir=installed,
    )
    work_dir = tmp_path / "work"

    code = self_update.try_self_update(
        found=found, args=args, app_dir=installed, work_dir=work_dir, log=LOG
    )

    assert code == 0
    assert (installed / "Updater.exe").read_bytes() == (app_new / "Updater.exe").read_bytes()
    assert spawns[0]["full_only_tag"] == "v1.0.1"
    assert spawns[0]["cache_dir"] is None
    # The full zip stays in the download directory with a reuse marker for the child.
    assert (work_dir / "download" / "KaraokeStudio-windows.zip").is_file()
    assert (work_dir / "download" / ".reuse-full-1.0.1").is_file()


def test_self_update_gives_up_when_both_repair_paths_fail(handoff_env, tmp_path, monkeypatch):
    _dist, manifest, installed, _app_old, _app_new = handoff_env
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "1.0.0")
    (installed / "Updater.exe").write_bytes(b"locally-modified")
    found = SimpleNamespace(
        manifest=manifest, source_id="github", raw=manifest.raw, signature="sig"
    )
    monkeypatch.setattr(
        self_update, "build_updater_bytes", lambda **kwargs: (_ for _ in ()).throw(self_update.DeltaError("delta"))
    )
    monkeypatch.setattr(
        self_update,
        "build_updater_bytes_from_full",
        lambda **kwargs: (_ for _ in ()).throw(self_update.DeltaError("full")),
    )
    monkeypatch.setattr(
        self_update, "restart_with_updater", lambda *args, **kwargs: pytest.fail("must not hand off")
    )
    args = SimpleNamespace(
        urls=[("github", "https://example.invalid/x")],
        proxy_url="",
        target_tag="v1.0.1",
        target_version="1.0.1",
        internal_name="_internal",
        app_dir=installed,
    )

    assert self_update.try_self_update(
        found=found, args=args, app_dir=installed, work_dir=tmp_path / "work", log=LOG
    ) is None
    assert (installed / "Updater.exe").read_bytes() == b"locally-modified"


def test_cleanup_preserves_the_handed_off_full_package(tmp_path, monkeypatch):
    from krok_helper.updater_app import main as standalone

    work = tmp_path / "work"
    download = work / "download"
    download.mkdir(parents=True)
    (download / "KaraokeStudio-windows.zip").write_bytes(b"full-zip")
    (download / ".reuse-full-1.0.1").write_text("", encoding="utf-8")

    def fake_cleanup(work_dir, keep_parts_version=""):
        shutil.rmtree(Path(work_dir) / "download", ignore_errors=True)

    monkeypatch.setattr(standalone, "_original_cleanup_temp_workdir", fake_cleanup)
    standalone._cleanup_workbench_temp_workdir(work, "1.0.1")

    assert (download / "KaraokeStudio-windows.zip").read_bytes() == b"full-zip"
    assert not (download / ".reuse-full-1.0.1").exists()


def test_cleanup_drops_the_full_package_without_a_matching_marker(tmp_path, monkeypatch):
    from krok_helper.updater_app import main as standalone

    work = tmp_path / "work"
    download = work / "download"
    download.mkdir(parents=True)
    (download / "KaraokeStudio-windows.zip").write_bytes(b"full-zip")
    (download / ".reuse-full-1.0.0").write_text("", encoding="utf-8")

    def fake_cleanup(work_dir, keep_parts_version=""):
        shutil.rmtree(Path(work_dir) / "download", ignore_errors=True)

    monkeypatch.setattr(standalone, "_original_cleanup_temp_workdir", fake_cleanup)
    standalone._cleanup_workbench_temp_workdir(work, "1.0.1")

    assert not download.exists()


def test_try_self_update_is_skipped_for_the_handed_off_child(handoff_env, tmp_path, monkeypatch):
    _dist, manifest, installed, _app_old, _app_new = handoff_env
    monkeypatch.setenv("KROK_UPDATER_SELF_UPDATED", "1")
    found = SimpleNamespace(
        manifest=manifest, source_id="github", raw=manifest.raw, signature="sig"
    )
    args = SimpleNamespace(
        urls=[("github", "https://example.invalid/x")],
        proxy_url="",
        target_tag="v1.0.1",
        internal_name="_internal",
        app_dir=installed,
    )

    assert self_update.try_self_update(
        found=found, args=args, app_dir=installed, work_dir=tmp_path / "work", log=LOG
    ) is None


def test_prefetched_manifest_is_reused_by_the_normal_run(monkeypatch):
    from krok_helper.updater_app import main as standalone
    from krok_helper.updater_app import v2_bridge
    from krok_helper.updater_v2 import discovery as v2_discovery

    found = SimpleNamespace(manifest=SimpleNamespace(version="1.0.1"))
    monkeypatch.delenv(v2_discovery.FULL_ONLY_TAG_ENV, raising=False)
    monkeypatch.setattr(
        v2_discovery, "discover", lambda *args, **kwargs: pytest.fail("must reuse the prefetch")
    )
    monkeypatch.setattr(v2_bridge, "legacy_stub", lambda value: {"_v2": value})
    monkeypatch.setattr(standalone, "_prefetched_discovery", ("v1.0.1", found))
    args = SimpleNamespace(target_tag="v1.0.1")

    assert standalone._try_fetch_manifest_workbench(args, LOG) == {"_v2": found}
    assert standalone._prefetched_discovery is None


def test_product_hook_is_disabled_for_source_runs(monkeypatch):
    from krok_helper.updater_app import main as standalone

    monkeypatch.delattr(sys, "frozen", raising=False)

    assert standalone._self_update_before_run(None) is None


def test_product_hook_is_disabled_inside_the_handed_off_child(monkeypatch):
    from krok_helper.updater_app import main as standalone

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("KROK_UPDATER_SELF_UPDATED", "1")

    assert standalone._self_update_before_run(None) is None
