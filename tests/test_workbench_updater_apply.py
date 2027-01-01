from __future__ import annotations

import functools
import hashlib
import http.server
import logging
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from krok_helper.updater_app import main as workbench_updater


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return


def _serve_directory(root: Path):
    handler = functools.partial(_QuietHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}"


def _write_release_zip(path: Path) -> str:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Lin-K Lyrics/Lin-K Lyrics.exe", "new exe\n")
        zf.writestr("Lin-K Lyrics/Karaoke Studio.exe", "new exe\n")
        zf.writestr("Lin-K Lyrics/Updater.exe", "new updater\n")
        # GPU sidecar 是必备根目录负载（_apply_workbench_update 前置校验），
        # 缺失的包会被当损坏包拒绝（rc=6）。
        zf.writestr("Lin-K Lyrics/krok_subtitle_renderer.exe", "new sidecar\n")
        # 4.5.0 起 Skia sidecar 与 ICU 数据同为必备根目录负载。
        zf.writestr("Lin-K Lyrics/krok_skia_subtitle_renderer.exe", "new skia\n")
        zf.writestr("Lin-K Lyrics/icudtl.dat", "new icu\n")
        # 根目录 app-local VC++ 运行时（4.5.0 起）同为必备负载。
        for runtime in ("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
            zf.writestr(f"Lin-K Lyrics/{runtime}", "new runtime\n")
        zf.writestr("Lin-K Lyrics/_internal/version.txt", "3.0.1\n")
        zf.writestr("Lin-K Lyrics/_internal/runtime/new.txt", "new runtime\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_cleanup_discards_the_v1_part_cache(tmp_path) -> None:
    """v1 part 缓存没有复用路径了，启动清理必须整体回收。"""
    work_dir = tmp_path / "KaraokeStudioUpdater"
    parts_dir = work_dir / "parts"
    parts_dir.mkdir(parents=True)
    (parts_dir / "KaraokeStudio-windows-app.zip").write_bytes(b"stale v1 part")

    workbench_updater._configure_product()
    workbench_updater.updater_main._cleanup_temp_workdir(work_dir)

    assert not parts_dir.exists()


def test_full_download_reuses_a_verified_local_zip(tmp_path, monkeypatch) -> None:
    """自更新预检留下的全量包不应再发 Range 请求或整包重下。"""
    archive = tmp_path / "KaraokeStudio-windows.zip"
    archive.write_bytes(b"verified full package")
    expected = hashlib.sha256(archive.read_bytes()).hexdigest()
    calls = []
    monkeypatch.setattr(
        workbench_updater,
        "_original_try_download_from_sources",
        lambda *args, **kwargs: calls.append((args, kwargs)) or (False, ""),
    )
    args = SimpleNamespace(
        sha256=expected,
        urls=[("github", "https://example.invalid/KaraokeStudio-windows.zip")],
    )

    ok, url = workbench_updater._try_download_from_sources_workbench(
        args, archive, logging.getLogger("test-updater")
    )

    assert ok is True
    assert url == "https://example.invalid/KaraokeStudio-windows.zip"
    assert calls == []


def test_full_download_falls_back_when_the_cached_zip_is_wrong(tmp_path, monkeypatch) -> None:
    archive = tmp_path / "KaraokeStudio-windows.zip"
    archive.write_bytes(b"corrupt")
    expected = hashlib.sha256(b"expected").hexdigest()
    calls = []
    monkeypatch.setattr(
        workbench_updater,
        "_original_try_download_from_sources",
        lambda *args, **kwargs: calls.append((args, kwargs)) or (True, "https://fallback.invalid/pkg.zip"),
    )
    args = SimpleNamespace(
        sha256=expected,
        urls=[("github", "https://example.invalid/KaraokeStudio-windows.zip")],
    )

    ok, url = workbench_updater._try_download_from_sources_workbench(
        args, archive, logging.getLogger("test-updater")
    )

    assert (ok, url) == (True, "https://fallback.invalid/pkg.zip")
    assert len(calls) == 1


@pytest.fixture
def full_update_work_dir(tmp_path, monkeypatch, windows_update_package) -> Path:
    updater = workbench_updater.updater_main
    updater_temp = tmp_path / "temp"
    monkeypatch.setattr(updater.tempfile, "gettempdir", lambda: str(updater_temp))
    monkeypatch.setattr(updater, "resolve_fallback_proxy", lambda *_: "")

    # 测试没有宿主进程。传入的 PID 0 在 Windows 上会匹配真实的系统进程树。
    monkeypatch.setattr(workbench_updater.lock_diag, "snapshot_processes", lambda: [])
    monkeypatch.delenv("KROK_UPDATE_DESCENDANTS", raising=False)
    # 跳过文件句柄释放宽限和 Windows 控制台倒计时，保留其他模块的真实计时。
    monkeypatch.setattr(updater, "time", Mock(wraps=updater.time, sleep=lambda _: None))
    return updater_temp / "KaraokeStudioUpdater"

def test_full_only_child_reuses_the_prefetched_zip_without_http(
    tmp_path, monkeypatch, full_update_work_dir
) -> None:
    """full-only handoff: the child must consume the prefetched zip without HTTP."""
    app_dir = tmp_path / "installed" / "Karaoke Studio"
    internal_dir = app_dir / "_internal"
    internal_dir.mkdir(parents=True)
    (app_dir / "Karaoke Studio.exe").write_text("old exe\n", encoding="utf-8")
    (app_dir / "Updater.exe").write_text("old updater\n", encoding="utf-8")
    (internal_dir / "version.txt").write_text("3.0.0\n", encoding="utf-8")

    release_dir = tmp_path / "release"
    release_dir.mkdir()
    asset_name = "KaraokeStudio-windows.zip"
    digest = _write_release_zip(release_dir / asset_name)

    download_dir = full_update_work_dir / "download"
    download_dir.mkdir(parents=True)
    (download_dir / asset_name).write_bytes((release_dir / asset_name).read_bytes())
    (download_dir / ".reuse-full-3.0.1").write_text("", encoding="utf-8")

    monkeypatch.setenv("KROK_UPDATE_FULL_ONLY_TAG", "v3.0.1")

    def fail_download(*args, **kwargs):
        raise AssertionError("the prefetched full package must not be downloaded again")

    monkeypatch.setattr(workbench_updater.updater_main, "download_one", fail_download)

    rc = workbench_updater.main(
        [
            "--app-dir",
            str(app_dir),
            "--app-exe",
            "Karaoke Studio.exe",
            "--target-version",
            "3.0.1",
            "--target-tag",
            "v3.0.1",
            "--asset-name",
            asset_name,
            "--internal-name",
            "_internal",
            "--pid",
            "0",
            "--url",
            f"local|https://example.invalid/{asset_name}",
            "--sha256",
            digest,
            "--no-launch",
        ],
        use_gui=False,
    )

    assert rc == 0
    assert (app_dir / "Lin-K Lyrics.exe").read_text(encoding="utf-8") == "new exe\n"
    assert (app_dir / "Updater.exe").read_text(encoding="utf-8") == "new updater\n"
    assert (internal_dir / "version.txt").read_text(encoding="utf-8") == "3.0.1\n"


def test_full_download_falls_back_when_the_cached_zip_cannot_be_hashed(tmp_path, monkeypatch) -> None:
    archive = tmp_path / "KaraokeStudio-windows.zip"
    archive.write_bytes(b"locked")
    calls = []
    monkeypatch.setattr(
        workbench_updater,
        "_original_try_download_from_sources",
        lambda *args, **kwargs: calls.append((args, kwargs)) or (True, "https://fallback.invalid/pkg.zip"),
    )

    def locked(*args, **kwargs):
        raise OSError("file is locked")

    monkeypatch.setattr("krok_helper.updater_v2.hashing.sha256_file", locked)
    args = SimpleNamespace(sha256="0" * 64, urls=[("github", "https://example.invalid/pkg.zip")])

    ok, url = workbench_updater._try_download_from_sources_workbench(
        args, archive, logging.getLogger("test-updater")
    )

    assert (ok, url) == (True, "https://fallback.invalid/pkg.zip")
    assert len(calls) == 1


@pytest.mark.usefixtures("full_update_work_dir")
def test_old_install_applies_renamed_full_zip_from_local_http(tmp_path) -> None:
    app_dir = tmp_path / "installed" / "Karaoke Studio"
    internal_dir = app_dir / "_internal"
    internal_dir.mkdir(parents=True)
    (app_dir / "Karaoke Studio.exe").write_text("old exe\n", encoding="utf-8")
    (app_dir / "Updater.exe").write_text("old updater\n", encoding="utf-8")
    # 旧安装里带一份旧版 sidecar：全量更新必须把它替换掉（2026-09 混合安装
    # 事故的端到端回归——sidecar 未更新会让 GPU configure 全部回退 Painter）。
    (app_dir / "krok_subtitle_renderer.exe").write_text("old sidecar\n", encoding="utf-8")
    (internal_dir / "version.txt").write_text("3.0.0\n", encoding="utf-8")
    (internal_dir / "runtime").mkdir()
    (internal_dir / "runtime" / "old.txt").write_text("old runtime\n", encoding="utf-8")

    release_dir = tmp_path / "release"
    release_dir.mkdir()
    asset_name = "KaraokeStudio-windows.zip"
    digest = _write_release_zip(release_dir / asset_name)
    (release_dir / f"{asset_name}.sha256").write_text(f"{digest}  {asset_name}\n", encoding="ascii")

    server, base_url = _serve_directory(release_dir)
    try:
        rc = workbench_updater.main(
            [
                "--app-dir",
                str(app_dir),
                "--app-exe",
                "Karaoke Studio.exe",
                "--target-version",
                "3.0.1",
                "--target-tag",
                "v3.0.1",
                "--asset-name",
                asset_name,
                "--internal-name",
                "_internal",
                "--pid",
                "0",
                "--url",
                f"local|{base_url}/{asset_name}",
                "--sha256",
                digest,
                "--no-launch",
            ],
            use_gui=False,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert rc == 0
    assert (app_dir / "Karaoke Studio.exe").read_text(encoding="utf-8") == "new exe\n"
    assert (app_dir / "Lin-K Lyrics.exe").read_text(encoding="utf-8") == "new exe\n"
    assert (app_dir / "Updater.exe").read_text(encoding="utf-8") == "new updater\n"
    assert (app_dir / "krok_subtitle_renderer.exe").read_text(encoding="utf-8") == (
        "new sidecar\n"
    )
    assert (internal_dir / "version.txt").read_text(encoding="utf-8") == "3.0.1\n"
    assert (internal_dir / "runtime" / "new.txt").read_text(encoding="utf-8") == "new runtime\n"
    assert not (internal_dir / "runtime" / "old.txt").exists()
    assert not (app_dir / "_internal.old").exists()
    assert not (app_dir / "Karaoke Studio.exe.old").exists()
