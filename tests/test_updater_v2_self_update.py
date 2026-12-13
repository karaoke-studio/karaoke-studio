"""Updater self-update: manifest field, delta-chain rebuild and handoff."""

from __future__ import annotations

import json
import logging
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
    # one version above the currently installed Updater.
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
    assert UPDATER_VERSION == 3
    assert self_update.needs_self_update(SimpleNamespace(updater_version=UPDATER_VERSION + 1))
    assert not self_update.needs_self_update(SimpleNamespace(updater_version=UPDATER_VERSION))
    assert not self_update.needs_self_update(SimpleNamespace(updater_version=0))
    assert not self_update.needs_self_update(SimpleNamespace())


def test_previous_updater_hands_off_for_parallel_verification(monkeypatch):
    monkeypatch.setattr(self_update, "own_updater_version", lambda: 2)
    assert self_update.needs_self_update(SimpleNamespace(updater_version=UPDATER_VERSION))


def test_manifest_carries_the_updater_version(handoff_env):
    dist, manifest, *_ = handoff_env
    payload = json.loads((dist / "KaraokeStudio-windows-v2.json").read_bytes())
    assert manifest.updater_version == UPDATER_VERSION + 1
    assert payload["updater"]["version"] == UPDATER_VERSION + 1
    assert "updater_version" not in payload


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


def _record_spawns(monkeypatch) -> list[dict]:
    spawns: list[dict] = []

    def fake_spawn(data, **kwargs):
        spawns.append({"data": data, **kwargs})

    monkeypatch.setattr(self_update, "spawn_updater", fake_spawn)
    return spawns


def _serve_release(monkeypatch, dist: Path) -> list[str]:
    """Serve release assets through the real verified-download path."""
    from krok_helper.updater_v2 import net

    fetched: list[str] = []

    def fake_download(url, dest, *, proxies=None, expected_size=None, progress_cb=None, **kwargs):
        name = url.rsplit("/", 1)[-1]
        fetched.append(name)
        source = dist / name
        if not source.is_file():
            return SimpleNamespace(ok=False, error="HTTP 404")
        shutil.copy2(source, dest)
        if progress_cb is not None:
            size = source.stat().st_size
            progress_cb(size, size)
        return SimpleNamespace(ok=True, error="")

    monkeypatch.setattr(net.http_client, "download", fake_download)
    return fetched


def test_handed_off_child_installs_through_the_delta_chain(handoff_env, tmp_path, monkeypatch):
    """Parent preflight then child install: the delta chain must still apply.

    Regression: the parent used to replace the installed Updater before the
    handoff, so the child's delta entry for Updater no longer matched its
    ``old_sha256`` and every handoff fell back to the full package.
    """
    from krok_helper.updater_app import v2_bridge
    from krok_helper.updater_v2 import discovery as D
    from krok_helper.updater_v2 import runner

    dist, manifest, installed, app_old, app_new = handoff_env
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "1.0.0")
    fetched = _serve_release(monkeypatch, dist)
    spawns = _record_spawns(monkeypatch)
    args = SimpleNamespace(
        urls=[("github", "https://example.invalid/releases/download/v1.0.1/KaraokeStudio-windows.zip")],
        proxy_url="",
        asset_name="KaraokeStudio-windows.zip",
        target_tag="v1.0.1",
        target_version="1.0.1",
        internal_name="_internal",
        app_dir=installed,
    )
    found = D.Discovery(
        manifest=manifest,
        raw=manifest.raw,
        signature=(dist / "KaraokeStudio-windows-v2.json.sig").read_text(encoding="ascii"),
        source_id="github",
        prefix="https://example.invalid/releases/download/v1.0.1/",
        manifest_asset="KaraokeStudio-windows-v2.json",
        signature_asset="KaraokeStudio-windows-v2.json.sig",
    )
    work_dir = tmp_path / "work"

    assert self_update.try_self_update(
        found=found, args=args, app_dir=installed, work_dir=work_dir, log=LOG
    ) == 0
    # The parent leaves the install alone; only the child's install changes it.
    assert (installed / "Updater.exe").read_bytes() == (app_old / "Updater.exe").read_bytes()
    assert spawns[0]["data"] == (app_new / "Updater.exe").read_bytes()
    assert spawns[0]["full_only_tag"] is None

    # The child re-reads the signed manifest from the handed-over cache.
    monkeypatch.setenv(self_update.SELF_UPDATED_ENV, "1")
    monkeypatch.setenv(D.MANIFEST_CACHE_ENV, str(spawns[0]["cache_dir"]))
    child_found = D.discover(args, LOG)
    rc = runner.run_v2_update(args, v2_bridge.legacy_stub(child_found), work_dir, LOG)

    assert rc == 0
    for rel in ("Updater.exe", "Lin-K Lyrics.exe", "_internal/krok_helper/a.py"):
        assert (installed / rel).read_bytes() == (app_new / rel).read_bytes(), rel
    delta = manifest.chain[-1].delta
    assert delta is not None
    # One delta download for both processes, and never the full package.
    assert fetched == [delta.asset]


def test_try_self_update_hands_off_and_caches_the_delta(handoff_env, tmp_path, monkeypatch):
    dist, manifest, installed, app_old, app_new = handoff_env
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "1.0.0")
    found = SimpleNamespace(
        manifest=manifest, source_id="github", raw=manifest.raw, signature="sig"
    )
    downloaded: list[str] = []
    _serve_deltas(monkeypatch, dist, downloaded)
    spawns = _record_spawns(monkeypatch)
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
    assert (installed / "Updater.exe").read_bytes() == (app_old / "Updater.exe").read_bytes()
    assert [spawn["data"] for spawn in spawns] == [(app_new / "Updater.exe").read_bytes()]
    assert spawns[0]["work_dir"] == work_dir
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
    spawns = _record_spawns(monkeypatch)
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
    # The child's full install replaces the Updater; the parent does not.
    assert (installed / "Updater.exe").read_bytes() == b"locally-modified"
    assert spawns[0]["data"] == (app_new / "Updater.exe").read_bytes()
    assert spawns[0]["full_only_tag"] == "v1.0.1"
    assert spawns[0]["full_sha256"] == manifest.full.sha256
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
        self_update, "spawn_updater", lambda *args, **kwargs: pytest.fail("must not hand off")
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


def _preflight_args(tmp_path) -> SimpleNamespace:
    return SimpleNamespace(
        urls=[("github", "https://example.invalid/x")],
        proxy_url="http://proxy.invalid:8080",
        target_tag="v1.0.1",
        target_version="1.0.1",
        internal_name="_internal",
        app_dir=tmp_path / "app",
    )


class _ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record):
        self.messages.append(record.getMessage())


@pytest.fixture()
def frozen_preflight(tmp_path, monkeypatch):
    """Run the product preflight as a frozen Updater with a fake discovery."""
    from krok_helper.updater_app import main as standalone
    from krok_helper.updater_v2 import discovery as v2_discovery

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delenv(self_update.SELF_UPDATED_ENV, raising=False)
    monkeypatch.setattr(standalone, "_self_update_checked", False)
    monkeypatch.setattr(standalone, "_prefetched_discovery", None)
    monkeypatch.setattr(standalone.tempfile, "gettempdir", lambda: str(tmp_path))
    found = SimpleNamespace(manifest=SimpleNamespace(version="1.0.1"))
    monkeypatch.setattr(v2_discovery, "discover", lambda args, log: found)
    return standalone, found


def test_preflight_runs_in_the_worker_and_shows_its_log(frozen_preflight, tmp_path, monkeypatch):
    """The handoff is reported to the progress window and skips SUG's run()."""
    standalone, _found = frozen_preflight

    def fake_try(*, found, args, app_dir, work_dir, log):
        log.info("[self-update] 下载差分包：%3d%%  (%.1f / %.1f MB)", 40, 1.0, 2.5)
        return 0

    monkeypatch.setattr(self_update, "try_self_update", fake_try)
    monkeypatch.setattr(
        standalone, "_original_run", lambda *args, **kwargs: pytest.fail("must not run after a handoff")
    )
    window = _ListHandler()
    v2 = tmp_path / standalone.updater_main.TMP_DIR_NAME / "v2"
    (v2 / "deltas").mkdir(parents=True)

    code = standalone._run_workbench(_preflight_args(tmp_path), extra_log_handler=window, gui_mode=True)

    assert code == 0
    assert any("40%" in message for message in window.messages)
    assert any("已交给新版更新器" in message for message in window.messages)
    assert window not in self_update.open_log(tmp_path).handlers
    # The handed-off child still needs the verified delta packs.
    assert v2.is_dir()


def test_preflight_falls_through_to_the_normal_run(frozen_preflight, tmp_path, monkeypatch):
    standalone, found = frozen_preflight
    monkeypatch.setattr(self_update, "try_self_update", lambda **kwargs: None)
    calls: list[dict] = []
    monkeypatch.setattr(standalone, "_original_run", lambda args, **kwargs: calls.append(kwargs) or 7)
    window = _ListHandler()

    args = _preflight_args(tmp_path)
    assert standalone._run_workbench(args, extra_log_handler=window, gui_mode=True) == 7
    assert calls == [{"extra_log_handler": window, "gui_mode": True}]
    # The normal run reuses the signed manifest the preflight already fetched.
    assert standalone._prefetched_discovery == ("v1.0.1", found)

    # A lock-recovery retry re-enters run(); the preflight does not run twice.
    monkeypatch.setattr(
        self_update, "try_self_update", lambda **kwargs: pytest.fail("preflight must run once")
    )
    assert standalone._run_workbench(args, extra_log_handler=window, gui_mode=True) == 7


@pytest.mark.parametrize("rc", [0, 7])
def test_finished_run_reclaims_the_v2_work_tree(frozen_preflight, tmp_path, monkeypatch, rc):
    """A successful session drops ``v2/``; a failure keeps it for the retry."""
    standalone, _found = frozen_preflight
    monkeypatch.setattr(self_update, "try_self_update", lambda **kwargs: None)
    monkeypatch.setattr(standalone, "_original_run", lambda args, **kwargs: rc)
    v2 = tmp_path / standalone.updater_main.TMP_DIR_NAME / "v2"
    (v2 / "deltas").mkdir(parents=True)
    (v2 / "deltas" / "pack.zip").write_bytes(b"pack")

    assert standalone._run_workbench(_preflight_args(tmp_path), gui_mode=True) == rc

    assert v2.exists() is (rc != 0)


def test_relocation_handoff_keeps_the_v2_work_tree(frozen_preflight, tmp_path, monkeypatch):
    """SUG's relocation returns 0 before installing; the copy still needs ``v2/``."""
    standalone, _found = frozen_preflight
    monkeypatch.setattr(self_update, "try_self_update", lambda **kwargs: None)
    monkeypatch.setattr(standalone.updater_main, "_needs_relocation", lambda app_dir, internal_name: True)
    monkeypatch.setattr(standalone, "_original_run", lambda args, **kwargs: 0)
    v2 = tmp_path / standalone.updater_main.TMP_DIR_NAME / "v2"
    (v2 / "deltas").mkdir(parents=True)
    (v2 / "deltas" / "pack.zip").write_bytes(b"pack")

    assert standalone._run_workbench(_preflight_args(tmp_path), gui_mode=True) == 0

    assert (v2 / "deltas" / "pack.zip").is_file()


def test_preflight_is_installed_as_sug_run(monkeypatch):
    from krok_helper.updater_app import main as standalone

    monkeypatch.setattr(standalone.updater_main, "run", standalone._original_run)
    standalone._configure_product()

    assert standalone.updater_main.run is standalone._run_workbench
    assert (
        standalone.updater_main.try_download_from_sources
        is standalone._try_download_from_sources_workbench
    )


def test_product_hook_is_disabled_for_source_runs(tmp_path, monkeypatch):
    from krok_helper.updater_app import main as standalone

    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(standalone, "_self_update_checked", False)

    assert standalone._self_update_preflight(_preflight_args(tmp_path)) is None


def test_product_hook_is_disabled_inside_the_handed_off_child(tmp_path, monkeypatch):
    from krok_helper.updater_app import main as standalone

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("KROK_UPDATER_SELF_UPDATED", "1")
    monkeypatch.setattr(standalone, "_self_update_checked", False)

    assert standalone._self_update_preflight(_preflight_args(tmp_path)) is None


def test_spawn_updater_starts_the_child_detached(tmp_path, monkeypatch):
    launched: list[dict] = []

    class FakePopen:
        def __init__(self, argv, **kwargs):
            launched.append({"argv": argv, **kwargs})

        def wait(self, *args, **kwargs):  # pragma: no cover - must not be called
            pytest.fail("the parent must not wait for the child")

    monkeypatch.setattr(self_update.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(sys, "argv", ["Updater.exe", "--pid", "123"])
    work = tmp_path / "work"

    self_update.spawn_updater(
        b"updater:new",
        updater_path="Updater.exe",
        work_dir=work,
        log=LOG,
        cache_dir=work / "v2" / "manifest-cache",
        full_only_tag="v1.0.1",
        full_sha256="A" * 64,
    )

    [call] = launched
    exe = Path(call["argv"][0])
    assert exe.read_bytes() == b"updater:new"
    assert exe.parent.parent == work / self_update.SPAWN_DIR_NAME
    assert call["argv"][1:] == ["--pid", "123", "--sha256", "a" * 64]
    assert call["env"][self_update.SELF_UPDATED_ENV] == "1"
    assert call["env"]["KROK_UPDATE_FULL_ONLY_TAG"] == "v1.0.1"
    assert call["env"]["KROK_UPDATER_MANIFEST_CACHE"] == str(work / "v2" / "manifest-cache")

    # The next session reclaims the binary the exited parent could not delete.
    self_update.reclaim_spawn_dirs(work)
    assert not exe.exists()


def test_spawn_updater_cleans_up_when_the_launch_fails(tmp_path, monkeypatch):
    def broken_popen(*args, **kwargs):
        raise OSError("blocked")

    monkeypatch.setattr(self_update.subprocess, "Popen", broken_popen)
    work = tmp_path / "work"

    with pytest.raises(OSError):
        self_update.spawn_updater(b"updater:new", updater_path="Updater.exe", work_dir=work, log=LOG)

    assert list((work / self_update.SPAWN_DIR_NAME).iterdir()) == []


def test_progress_logger_reports_in_five_percent_steps():
    handler = _ListHandler()
    log = logging.getLogger("tests.self-update.progress")
    log.setLevel(logging.INFO)
    log.addHandler(handler)
    try:
        report = self_update.progress_logger(log, self_update.FULL_PROGRESS)
        for done in range(0, 101):
            report(done, 100)
    finally:
        log.removeHandler(handler)

    percents = [int(message.split("：")[1].split("%")[0]) for message in handler.messages]
    assert percents == list(range(0, 101, 5))
    assert all(message.startswith("[self-update] 下载完整包") for message in handler.messages)
