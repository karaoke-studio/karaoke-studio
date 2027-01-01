"""End-to-end v2 runner tests: staging, in-place install and fallbacks."""

from __future__ import annotations

import dataclasses
import functools
import http.server
import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from krok_helper.updater_app import v2_bridge
from krok_helper.updater_v2 import discovery as D, install, runner
from tests.updater_v2_fixtures import (
    build_release,
    key_env,
    keypair,
    make_app,
    make_full_zip,
    parse_release_manifest,
    write_legacy_manifest,
)


class _Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        return


@pytest.fixture()
def release(tmp_path, monkeypatch):
    seed, public = keypair()
    key_env(seed, monkeypatch)
    dist = tmp_path / "dist"
    dist.mkdir()
    prev = dist / "prev"
    prev.mkdir()
    old_app = make_app(tmp_path / "old", "old")
    make_full_zip(old_app, prev / "KaraokeStudio-windows.zip")
    write_legacy_manifest(prev, "4.5.1")
    new_app = make_app(tmp_path / "new", "new", extra={"_internal/krok_helper/new.py": b"new\n"})
    (new_app / "_internal/PyQt6/Qt6Core.dll").write_bytes(b"new runtime\n")
    make_full_zip(new_app, dist / "KaraokeStudio-windows.zip")
    assert build_release(dist=dist, prev_dir=prev, app=new_app, version="4.5.2",
                         prev_tag="v4.5.1", monkeypatch=monkeypatch) == 0
    raw = (dist / "KaraokeStudio-windows-v2.json").read_bytes()
    sig = (dist / "KaraokeStudio-windows-v2.json.sig").read_text()
    parsed = parse_release_manifest(raw, signature=sig, public_key=public)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Handler, directory=str(dist)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        yield old_app, new_app, dist, base, raw, sig, parsed
    finally:
        server.shutdown()
        server.server_close()


def _args(app_dir: Path, base: str):
    class Args:
        pass

    args = Args()
    args.app_dir = app_dir
    args.app_exe = "Lin-K Lyrics.exe"
    args.internal_name = "_internal"
    args.target_version = "4.5.2"
    args.target_tag = "v4.5.2"
    args.asset_name = "KaraokeStudio-windows.zip"
    args.urls = [("local", base + "/KaraokeStudio-windows.zip")]
    args.proxy_url = ""
    return args


def _stub(parsed, base: str):
    discovery = D.Discovery(
        manifest=parsed,
        raw=parsed.raw,
        signature="",
        source_id="local",
        prefix=base + "/",
        manifest_asset="KaraokeStudio-windows-v2.json",
        signature_asset="KaraokeStudio-windows-v2.json.sig",
    )
    return v2_bridge.legacy_stub(discovery)


def test_runner_installs_delta_and_writes_local_manifest(release, tmp_path, monkeypatch):
    old_app, new_app, dist, base, raw, sig, parsed = release
    install_dir = tmp_path / "install"
    shutil.copytree(old_app, install_dir)
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "4.5.1")
    rc = runner.run_v2_update(_args(install_dir, base), _stub(parsed, base), tmp_path / "work", logging.getLogger("t"))
    assert rc == 0
    assert (install_dir / "Lin-K Lyrics.exe").read_bytes() == (new_app / "Lin-K Lyrics.exe").read_bytes()
    assert (install_dir / "_internal/krok_helper/new.py").read_bytes() == b"new\n"
    assert (install_dir / "_internal/PyQt6/Qt6Core.dll").read_bytes() == b"new runtime\n"
    local = install.read_local_v2_manifest(install_dir)
    assert local is not None and local["version"] == "4.5.2"
    # The stage, the delta packs and the manifest cache are dead once the
    # install is in place; keeping them would leak the largest temp artifact.
    assert not (tmp_path / "work" / "v2").exists()


@pytest.mark.parametrize("action", ["release", "cancel", "tamper", "relock"])
def test_target_busy_reuses_delta_and_rechecks_before_install(
    release, tmp_path, monkeypatch, action
):
    from krok_helper.updater_app import main

    old, new, _, base, _, _, parsed = release
    app = tmp_path / "install"
    shutil.copytree(old, app)
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "4.5.1")
    work = tmp_path / "work"
    args = _args(app, base)
    exe = app / args.app_exe
    calls = []
    apply = runner._apply_hops
    preflight = runner.preflight_targets

    def apply_once(*a, **kw):
        calls.append(kw["stage_dir"])
        return apply(*a, **kw)

    def busy(root, changed):
        if action != "relock":
            monkeypatch.setattr(runner, "preflight_targets", preflight)
        raise install.TargetAccessError(exe, PermissionError("busy"))

    probes = []

    def probe(path):
        probes.append(path)
        assert len(probes) == 1
        if action != "relock":
            raise PermissionError("still busy")

    def ask(name, entries):
        assert name == exe.name and entries == [(42, "Editor")]
        assert exe.read_bytes() == (old / exe.name).read_bytes()
        if action == "tamper":
            (calls[0] / exe.name).write_bytes(b"changed during wait")
        return action not in ("cancel", "relock")

    args.retry_target = ask
    monkeypatch.setattr(runner, "_apply_hops", apply_once)
    monkeypatch.setattr(runner, "preflight_targets", busy)
    monkeypatch.setattr(main.lock_diag, "diagnose_lockers", lambda paths:
                        main.lock_diag.RestartManagerResult("found", [(42, "Editor")]))
    monkeypatch.setattr(main, "probe_target", probe)
    monkeypatch.setattr(main, "_persist_diagnostic_failure", lambda *a, **kw: None)
    monkeypatch.setattr(main, "_self_update_preflight", lambda *a: None)
    monkeypatch.setattr(main, "_relocates_before_install", lambda _: False)
    monkeypatch.setattr(main, "_reclaim_v2_work_tree", lambda: None)

    def run(args, **kw):
        rc = main._run_incremental_workbench(args, _stub(parsed, base), work, logging.getLogger("t"))
        if action in ("cancel", "relock"):
            pytest.fail("SUG would download the full archive")
        return rc

    monkeypatch.setattr(main, "_original_run", run)
    expected_code = {"release": 0, "cancel": 6, "relock": 6, "tamper": runner.RC_V2_VERIFY}
    assert main._run_workbench(args) == expected_code[action]
    assert probes == [exe]
    assert len(calls) == 1
    expected = new if action == "release" else old
    assert exe.read_bytes() == (expected / exe.name).read_bytes()


class _ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def _run_logged(args, stub, work_dir: Path) -> tuple[int, list[str]]:
    log = logging.getLogger("tests.v2-runner.progress")
    log.setLevel(logging.INFO)
    handler = _ListHandler()
    log.addHandler(handler)
    try:
        return runner.run_v2_update(args, stub, work_dir, log), handler.messages
    finally:
        log.removeHandler(handler)


def _percents(messages: list[str], prefix: str) -> list[int]:
    return [int(re.search(r"(\d+)%", m).group(1)) for m in messages if m.startswith(prefix)]


def test_delta_update_drives_updater_ring_through_each_phase(release, tmp_path, monkeypatch):
    old_app, _new_app, _dist, base, _raw, _sig, parsed = release
    install_dir = tmp_path / "install"
    shutil.copytree(old_app, install_dir)
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "4.5.1")

    rc, messages = _run_logged(_args(install_dir, base), _stub(parsed, base), tmp_path / "work")

    assert rc == 0
    download = _percents(messages, "[v2] 下载差分包")
    apply = _percents(messages, "[v2] 增量更新：应用补丁")
    verify = _percents(messages, "[v2] 校验文件")
    assert download[0] == 0 and download[-1] == 100 and download == sorted(download)
    assert apply[0] == 0 and apply[-1] == 100 and apply == sorted(apply)
    assert verify[0] == 0 and verify[-1] == 100 and verify == sorted(verify)
    count = len(parsed.files)
    assert any(f"100%（{count}/{count}）" in m for m in messages)
    assert any(f"已校验 {count} 个目标文件哈希，耗时" in m for m in messages)
    # The Updater ring reads the first ``NN%`` of every line: only the phase
    # progress lines may carry one, and the status keywords follow the phases.
    assert all(m.startswith(("[v2] 下载差分包", "[v2] 增量更新", "[v2] 校验文件"))
               for m in messages if re.search(r"\d+%", m))
    first_apply = next(i for i, m in enumerate(messages) if m.startswith("[v2] 增量更新"))
    last_download = max(i for i, m in enumerate(messages) if m.startswith("[v2] 下载差分包"))
    writing = next(i for i, m in enumerate(messages) if m.startswith("[v2] 写入新文件"))
    first_verify = next(i for i, m in enumerate(messages) if m.startswith("[v2] 校验文件"))
    assert last_download < first_apply < first_verify < writing


@pytest.mark.parametrize("damage", ["unchanged", "staged", "missing", "extra", "unreadable"])
def test_verify_failure_never_starts_install(release, tmp_path, monkeypatch, damage):
    from krok_helper.updater_v2 import patch

    old_app, _, _, base, _, _, parsed = release
    install_dir = tmp_path / "install"
    shutil.copytree(old_app, install_dir)
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "4.5.1")
    unchanged = install_dir / "_internal/base_library.zip"
    if damage == "unchanged":
        # Same size and mtime: metadata must never substitute for a digest.
        info = unchanged.stat()
        unchanged.write_bytes(b"x" * info.st_size)
        os.utime(unchanged, ns=(info.st_atime_ns, info.st_mtime_ns))
    elif damage == "unreadable":
        original = patch.sha256_file

        def read(path):
            if path == unchanged:
                raise PermissionError("busy")
            return original(path)

        monkeypatch.setattr(patch, "sha256_file", read)
    else:
        original_apply = runner._apply_hops

        def apply(*args, **kwargs):
            result = original_apply(*args, **kwargs)
            stage = kwargs["stage_dir"]
            if damage == "staged":
                (stage / "Updater.exe").write_bytes(b"tampered")
            elif damage == "missing":
                (stage / "Updater.exe").unlink()
            else:
                (stage / "unexpected.exe").write_bytes(b"extra")
            return result

        monkeypatch.setattr(runner, "_apply_hops", apply)

    monkeypatch.setattr(runner, "preflight_targets", lambda *_: pytest.fail("preflight before verification"))
    rc, messages = _run_logged(_args(install_dir, base), _stub(parsed, base), tmp_path / "work")
    assert rc == runner.RC_V2_VERIFY
    assert 100 not in _percents(messages, "[v2] 校验文件")
    assert not any(m.startswith("[v2] 写入新文件") for m in messages)
    assert (install_dir / "Updater.exe").read_bytes() == (old_app / "Updater.exe").read_bytes()
    assert not (install_dir / "_internal/krok_helper/new.py").exists()


def test_reused_delta_pack_still_completes_download_progress(release, tmp_path, monkeypatch):
    old_app, _new_app, dist, base, _raw, _sig, parsed = release
    install_dir = tmp_path / "install"
    shutil.copytree(old_app, install_dir)
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "4.5.1")
    # The self-update preflight leaves verified packs in the runner's cache.
    deltas = tmp_path / "work" / "v2" / "deltas"
    deltas.mkdir(parents=True)
    for path in dist.glob("KaraokeStudio-windows-delta-*.zip"):
        shutil.copy2(path, deltas / path.name)

    rc, messages = _run_logged(_args(install_dir, base), _stub(parsed, base), tmp_path / "work")

    assert rc == 0
    assert any(m.startswith("[v2] 复用已校验文件") for m in messages)
    assert _percents(messages, "[v2] 下载差分包") == [0, 100]


def test_corrupted_local_runtime_falls_back_before_touching_install(release, tmp_path, monkeypatch):
    old_app, _new_app, _dist, base, _raw, _sig, parsed = release
    install_dir = tmp_path / "install"
    shutil.copytree(old_app, install_dir)
    (install_dir / "_internal/PyQt6/Qt6Core.dll").write_bytes(b"locally patched")
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "4.5.1")
    before = (install_dir / "Lin-K Lyrics.exe").read_bytes()
    rc = runner.run_v2_update(_args(install_dir, base), _stub(parsed, base), tmp_path / "work", logging.getLogger("t"))
    assert rc == runner.RC_V2_PATCH
    # A retry must reuse the verified downloads instead of fetching them again.
    assert any((tmp_path / "work" / "v2" / "deltas").glob("KaraokeStudio-windows-delta-*.zip"))
    assert (install_dir / "Lin-K Lyrics.exe").read_bytes() == before
    assert not (install_dir / "_internal/krok_helper/new.py").exists()


def test_missing_delta_asset_falls_back_without_touching_install(release, tmp_path, monkeypatch):
    old_app, _new_app, dist, base, _raw, _sig, parsed = release
    for path in dist.glob("KaraokeStudio-windows-delta-*.zip"):
        path.unlink()
    install_dir = tmp_path / "install"
    shutil.copytree(old_app, install_dir)
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "4.5.1")
    before = (install_dir / "Lin-K Lyrics.exe").read_bytes()
    rc = runner.run_v2_update(_args(install_dir, base), _stub(parsed, base), tmp_path / "work", logging.getLogger("t"))
    assert rc == runner.RC_V2_DOWNLOAD
    assert (install_dir / "Lin-K Lyrics.exe").read_bytes() == before


def test_unsafe_local_manifest_paths_never_delete_outside_install(release, tmp_path, monkeypatch):
    old_app, new_app, _dist, base, _raw, _sig, parsed = release
    install_dir = tmp_path / "install"
    shutil.copytree(old_app, install_dir)
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    absolute = tmp_path / "absolute.txt"
    absolute.write_text("keep")
    local_path = install.local_v2_manifest_path(install_dir)
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_text(json.dumps({
        "schema": 2,
        "version": "4.5.1",
        "files": {"../outside.txt": {}, absolute.as_posix(): {}},
    }), encoding="utf-8")
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "4.5.1")
    rc = runner.run_v2_update(_args(install_dir, base), _stub(parsed, base), tmp_path / "work", logging.getLogger("t"))
    assert rc == 0
    assert outside.read_text() == "keep"
    assert absolute.read_text() == "keep"
    assert (install_dir / "Lin-K Lyrics.exe").read_bytes() == (new_app / "Lin-K Lyrics.exe").read_bytes()


def test_install_staged_removes_directories_left_empty(release, tmp_path):
    # 5.0.0.2 → 5.0.1 removed backports/zstd/_zstd*.pyd but kept the empty
    # directory; Python imported it as a namespace package and urllib3 then
    # crashed on ``zstd.ZstdError`` at startup.
    old_app, _new_app, _dist, _base, _raw, _sig, parsed = release
    install_dir = tmp_path / "install"
    shutil.copytree(old_app, install_dir)
    internal = install_dir / "_internal"
    gone = internal / "backports" / "zstd" / "_zstd.cp312-win_amd64.pyd"
    gone.parent.mkdir(parents=True)
    gone.write_bytes(b"pyd")
    kept = internal / "shared" / "keep.txt"
    kept.parent.mkdir(parents=True)
    kept.write_text("keep")
    (internal / "shared" / "old.txt").write_text("old")
    stage = tmp_path / "stage"
    stage.mkdir()

    install.install_staged(
        install_dir,
        stage,
        parsed,
        changed=[],
        removed=[
            "_internal/backports/zstd/_zstd.cp312-win_amd64.pyd",
            "_internal/shared/old.txt",
        ],
        log=logging.getLogger("t"),
    )

    assert not (internal / "backports").exists()
    assert kept.read_text() == "keep"
    assert internal.is_dir()
    assert install_dir.is_dir()


@pytest.mark.parametrize("bad", ["../outside.txt", "C:/Windows/x.dll", "/etc/passwd"])
def test_install_staged_rejects_paths_outside_install(release, tmp_path, bad):
    old_app, _new_app, _dist, _base, _raw, _sig, parsed = release
    install_dir = tmp_path / "install"
    shutil.copytree(old_app, install_dir)
    stage = tmp_path / "stage"
    stage.mkdir()
    with pytest.raises(install.InstallError, match="拒绝安装目录外的路径"):
        install.install_staged(install_dir, stage, parsed, changed=[], removed=[bad], log=logging.getLogger("t"))


def test_install_volume_must_hold_staged_files(release, tmp_path, monkeypatch):
    old_app, _new_app, _dist, base, _raw, _sig, parsed = release
    install_dir = tmp_path / "install"
    shutil.copytree(old_app, install_dir)
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "4.5.1")
    # Enough for the bare headroom checks, but not for the staged files on top.
    monkeypatch.setattr(runner, "_free_bytes", lambda _path: runner._DISK_HEADROOM + 1)
    before = (install_dir / "Lin-K Lyrics.exe").read_bytes()
    rc = runner.run_v2_update(_args(install_dir, base), _stub(parsed, base), tmp_path / "work", logging.getLogger("t"))
    assert rc == runner.RC_V2_REFUSED
    assert (install_dir / "Lin-K Lyrics.exe").read_bytes() == before
    assert not (install_dir / "_internal/krok_helper/new.py").exists()


def test_deltas_larger_than_full_package_fall_back(release, tmp_path, monkeypatch):
    old_app, _new_app, _dist, base, _raw, _sig, parsed = release
    install_dir = tmp_path / "install"
    shutil.copytree(old_app, install_dir)
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "4.5.1")
    oversized = dataclasses.replace(parsed, full=dataclasses.replace(parsed.full, size=parsed.delta.size))
    before = (install_dir / "Lin-K Lyrics.exe").read_bytes()
    rc = runner.run_v2_update(_args(install_dir, base), _stub(oversized, base), tmp_path / "work", logging.getLogger("t"))
    assert rc == runner.RC_V2_REFUSED
    assert (install_dir / "Lin-K Lyrics.exe").read_bytes() == before
    assert not (tmp_path / "work" / "v2").exists()


def test_local_version_not_in_chain_is_refused(release, tmp_path, monkeypatch):
    old_app, _new_app, _dist, base, _raw, _sig, parsed = release
    install_dir = tmp_path / "install"
    shutil.copytree(old_app, install_dir)
    monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "4.4.0")
    rc = runner.run_v2_update(_args(install_dir, base), _stub(parsed, base), tmp_path / "work", logging.getLogger("t"))
    assert rc == runner.RC_V2_REFUSED


def test_multi_hop_chain_verifies_pinned_intermediate_manifest(tmp_path, monkeypatch):
    from tests.updater_v2_fixtures import build_release, copy_previous, key_env, keypair, make_app, make_full_zip, write_legacy_manifest

    seed, public = keypair()
    key_env(seed, monkeypatch)
    dist = tmp_path / "dist"
    dist.mkdir()
    prev = dist / "prev"
    prev.mkdir()
    app1 = make_app(tmp_path / "v1", "one")
    make_full_zip(app1, prev / "KaraokeStudio-windows.zip")
    write_legacy_manifest(prev, "4.5.1")
    app2 = make_app(tmp_path / "v2", "two")
    make_full_zip(app2, dist / "KaraokeStudio-windows.zip")
    assert build_release(dist=dist, prev_dir=prev, app=app2, version="4.5.2",
                         prev_tag="v4.5.1", monkeypatch=monkeypatch) == 0
    v2_manifest = (dist / "KaraokeStudio-windows-v2.json").read_bytes()
    v2_delta = (dist / "KaraokeStudio-windows-delta-v4.5.1-to-v4.5.2.zip").read_bytes()
    copy_previous(dist, prev)
    write_legacy_manifest(prev, "4.5.2")
    app3 = make_app(tmp_path / "v3", "three")
    make_full_zip(app3, dist / "KaraokeStudio-windows.zip")
    assert build_release(dist=dist, prev_dir=prev, app=app3, version="4.5.3",
                         prev_tag="v4.5.2", monkeypatch=monkeypatch) == 0
    raw = (dist / "KaraokeStudio-windows-v2.json").read_bytes()
    sig = (dist / "KaraokeStudio-windows-v2.json.sig").read_text()
    parsed = parse_release_manifest(raw, signature=sig, public_key=public)

    # Lay the release assets out like GitHub's tag-scoped download URLs.
    (dist / "download" / "v4.5.2").mkdir(parents=True)
    (dist / "download" / "v4.5.2" / "KaraokeStudio-windows-delta-v4.5.1-to-v4.5.2.zip").write_bytes(v2_delta)
    for tag, assets in (
        ("v4.5.2", []),
        ("v4.5.3", ["KaraokeStudio-windows-delta-v4.5.2-to-v4.5.3.zip",
                    "KaraokeStudio-windows-v2.json", "KaraokeStudio-windows-v2.json.sig"]),
    ):
        folder = dist / "download" / tag
        folder.mkdir(parents=True, exist_ok=True)
        for name in assets:
            (folder / name).write_bytes((dist / name).read_bytes())
    (dist / "download" / "v4.5.2" / "KaraokeStudio-windows-v2.json").write_bytes(v2_manifest)

    install_dir = tmp_path / "install"
    shutil.copytree(app1, install_dir)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Handler, directory=str(dist)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/download/v4.5.3"
    try:
        monkeypatch.setenv("KROK_UPDATE_SOURCE_VERSION", "4.5.1")
        stub = _stub(parsed, base)
        args = _args(install_dir, base)
        args.target_version = "4.5.3"
        args.target_tag = "v4.5.3"
        rc = runner.run_v2_update(args, stub, tmp_path / "work", logging.getLogger("t"))
    finally:
        server.shutdown()
        server.server_close()
    assert rc == 0
    assert (install_dir / "Lin-K Lyrics.exe").read_bytes() == b"exe:three"


def test_discard_work_tree_is_scoped_and_idempotent(tmp_path):
    work = tmp_path / "work"
    (work / "v2" / "deltas").mkdir(parents=True)
    (work / "v2" / "deltas" / "a.zip").write_bytes(b"pack")
    (work / "v2" / "stage" / "_internal").mkdir(parents=True)
    (work / "v2" / "stage" / "_internal" / "x.py").write_bytes(b"new")
    keep = work / "updater.log"
    keep.write_text("log")

    runner.discard_work_tree(work)
    runner.discard_work_tree(work)  # idempotent

    assert not (work / "v2").exists()
    assert keep.read_text() == "log"


def _fake_hops(count: int) -> list:
    return [
        SimpleNamespace(
            delta=SimpleNamespace(size=100, asset=f"pack-{index}.zip", sha256="0" * 64),
            entry=SimpleNamespace(tag="v2", manifest_asset=None),
        )
        for index in range(count)
    ]


def test_permanent_failure_returns_while_another_response_is_stalled(tmp_path):
    started = threading.Event()
    release_body = threading.Event()
    timed_out = threading.Event()

    class Handler(_Handler):
        def do_GET(self):
            if self.path == "/pack-0.zip":
                self.send_response(200)
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b"x")
                started.set()
                if not release_body.wait(10):
                    timed_out.set()
                self.wfile.write(b"x" * 99)
            else:
                started.wait(5)
                self.send_error(404)

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with pytest.raises(runner.V2Abort, match="pack-1.zip.*404"):
                runner._download_hops(
                    _fake_hops(2), args=_args(tmp_path, base), discovery=SimpleNamespace(source_id="local"),
                    deltas_dir=tmp_path, log=logging.getLogger("t"),
                )
            assert started.is_set() and not timed_out.is_set()
        finally:
            release_body.set()
            server.shutdown()
    deadline = time.monotonic() + 5
    while list(tmp_path.glob("*.part")) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not list(tmp_path.iterdir())


def test_chain_has_one_retry_budget_and_disk_failure_stops_all_sources(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from krok_helper.updater import http_client

    monkeypatch.setattr(runner, "_RETRY_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(http_client, "DOWNLOAD_RETRY_INTERVAL", 0)
    args = SimpleNamespace(urls=[("one", "https://one.invalid/a"), ("two", "https://two.invalid/a")])
    get = MagicMock(side_effect=http_client.requests.ConnectTimeout("timeout"))
    monkeypatch.setattr(http_client.requests, "get", get)

    def run():
        runner._download_hops(
            _fake_hops(1), args=args, discovery=SimpleNamespace(source_id="one"),
            deltas_dir=tmp_path, log=logging.getLogger("t"),
        )

    with pytest.raises(runner.V2Abort, match="timeout"):
        run()
    # One initial pass, bounded retries and one final serial pass.
    assert get.call_count == len(args.urls) * (runner.DOWNLOAD_RETRIES + 2)

    get.reset_mock(side_effect=True)
    response = get.return_value.__enter__.return_value
    response.status_code = 200
    response.headers = {}
    monkeypatch.setattr(http_client, "open", MagicMock(side_effect=OSError("disk full")), raising=False)
    with pytest.raises(runner.V2Abort, match="disk full"):
        run()
    assert get.call_count == 1


def test_delta_downloads_start_concurrently(monkeypatch):
    hops = _fake_hops(3)
    barrier = threading.Barrier(len(hops), timeout=10)
    started: list[int] = []

    def fake_hop(hop, *, progress_cb, cancel_check=None, **_kwargs):
        started.append(id(hop))
        barrier.wait()  # only passes when every hop downloads at the same time
        progress_cb(100, 100)
        return Path(f"pack-{len(started)}.zip")

    monkeypatch.setattr(runner, "_download_hop", fake_hop)

    paths = runner._download_hops(
        hops, args=None, discovery=None, deltas_dir=Path("deltas"), log=logging.getLogger("t")
    )

    assert len(paths) == len(hops)
    assert len(started) == len(hops)


def test_transient_delta_failure_is_retried(monkeypatch):
    hops = _fake_hops(1)
    attempts: list[bool] = []

    def fake_hop(hop, *, progress_cb, cancel_check=None, **_kwargs):
        attempts.append(cancel_check is not None)
        if len(attempts) == 1:
            raise runner.V2Abort(runner.RC_V2_DOWNLOAD, "timeout", retryable=True)
        progress_cb(100, 100)
        return Path("pack.zip")

    monkeypatch.setattr(runner, "_download_hop", fake_hop)
    monkeypatch.setattr(runner, "_RETRY_BACKOFF_SECONDS", 0)

    paths = runner._download_hops(
        hops, args=None, discovery=None, deltas_dir=Path("deltas"), log=logging.getLogger("t")
    )

    assert len(paths) == 1
    # One failed concurrent attempt, one successful concurrent retry.
    assert attempts == [True, True]


def test_delta_downloads_fall_back_to_single_thread_after_retries(monkeypatch):
    hops = _fake_hops(2)
    concurrent: list[bool] = []

    def fake_hop(hop, *, progress_cb, cancel_check=None, **_kwargs):
        concurrent.append(cancel_check is not None)
        if cancel_check is not None:  # every concurrent attempt fails
            raise runner.V2Abort(runner.RC_V2_DOWNLOAD, "network", retryable=True)
        progress_cb(100, 100)
        return Path("pack.zip")

    monkeypatch.setattr(runner, "_download_hop", fake_hop)
    monkeypatch.setattr(runner, "_RETRY_BACKOFF_SECONDS", 0)

    paths = runner._download_hops(
        hops, args=None, discovery=None, deltas_dir=Path("deltas"), log=logging.getLogger("t")
    )

    assert len(paths) == len(hops)
    assert concurrent.count(True) == len(hops) * (runner.DOWNLOAD_RETRIES + 1)
    assert concurrent.count(False) == len(hops)


def test_delta_download_failure_keeps_the_last_error(monkeypatch):
    hops = _fake_hops(2)
    calls: list[bool] = []

    def fake_hop(hop, *, progress_cb, cancel_check=None, **_kwargs):
        calls.append(cancel_check is not None)
        raise runner.V2Abort(runner.RC_V2_DOWNLOAD, "offline", retryable=True)

    monkeypatch.setattr(runner, "_download_hop", fake_hop)
    monkeypatch.setattr(runner, "_RETRY_BACKOFF_SECONDS", 0)

    with pytest.raises(runner.V2Abort) as excinfo:
        runner._download_hops(
            hops, args=None, discovery=None, deltas_dir=Path("deltas"), log=logging.getLogger("t")
        )

    assert "offline" in str(excinfo.value)
    # Every concurrent attempt, plus one sequential attempt that stops fast.
    assert len(calls) == len(hops) * (runner.DOWNLOAD_RETRIES + 1) + 1


def test_permanent_delta_failure_cancels_the_chain(monkeypatch):
    hops = _fake_hops(3)
    # All three hops must enter the fake before one of them fails, so the
    # cancellation is exercised inside the download instead of by the entry
    # check in ``run_one``.
    started = threading.Barrier(len(hops), timeout=10)
    calls: list[str] = []

    def fake_hop(hop, *, progress_cb, cancel_check=None, **_kwargs):
        calls.append(hop.delta.asset)
        started.wait()
        if hop.delta.asset == "pack-0.zip":
            raise runner.V2Abort(
                runner.RC_V2_DOWNLOAD, "asset missing", retryable=False
            )
        assert cancel_check is not None
        deadline = time.monotonic() + 5
        while not cancel_check() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert cancel_check(), "a sibling of the failed hop must be cancelled"
        raise runner.V2Abort(
            runner.RC_V2_DOWNLOAD, "用户取消", cancelled=True
        )

    monkeypatch.setattr(runner, "_download_hop", fake_hop)
    monkeypatch.setattr(runner, "_RETRY_BACKOFF_SECONDS", 0)

    with pytest.raises(runner.V2Abort) as excinfo:
        runner._download_hops(
            hops, args=None, discovery=None, deltas_dir=Path("deltas"), log=logging.getLogger("t")
        )

    # One concurrent pass: no retry passes and no single-threaded fallback, and
    # the reported cause is the hop that failed for good, not the cancellation.
    assert len(calls) == len(hops)
    assert "asset missing" in str(excinfo.value)


def test_chain_progress_stays_monotonic_when_a_hop_retries():
    log = logging.getLogger("tests.v2-chain-progress")
    log.setLevel(logging.INFO)
    handler = _ListHandler()
    log.addHandler(handler)
    try:
        progress = runner._ChainProgress([100, 100], log)
        progress.start()
        progress.advance(0, 60)
        progress.advance(0, 10)  # a source retry restarts this hop's .part file
        progress.advance(1, 100)
        progress.finish()
    finally:
        log.removeHandler(handler)

    percents = _percents(handler.messages, "[v2] 下载差分包")
    assert percents == sorted(percents)
    assert percents[-1] == 100
    assert 30 in percents  # the restarted byte count must never be reported
