"""LaunchPlan 与随包 Updater CLI 的交接契约测试。"""

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from krok_helper.updater import installer
from krok_helper.updater.installer import LaunchPlan


def _plan(**overrides):
    values = dict(
        app_dir=Path("C:/Karaoke Studio"),
        app_exe_name="Karaoke Studio.exe",
        target_version="3.2.0",
        target_tag="v3.2.0",
        asset_name="KaraokeStudio-windows.zip",
        download_urls=[("github", "https://example.invalid/full.zip"), ("ghproxy", "https://mirror.invalid/full.zip")],
        proxy_url="http://127.0.0.1:7890",
        expected_sha256="deadbeef",
    )
    values.update(overrides)
    return LaunchPlan(**values)


def test_command_args_preserve_exe_layout_tag_and_asset_contract():
    args = _plan().command_args(Path("C:/Temp/Updater.exe"), current_pid=1234)
    assert args[args.index("--app-exe") + 1] == "Karaoke Studio.exe"
    assert args[args.index("--internal-name") + 1] == "_internal"
    assert args[args.index("--target-tag") + 1] == "v3.2.0"
    assert args[args.index("--asset-name") + 1] == "KaraokeStudio-windows.zip"
    assert args[args.index("--pid") + 1] == "1234"


def test_each_source_is_serialized_as_an_independent_url():
    args = _plan().command_args(Path("C:/Temp/Updater.exe"), current_pid=1)
    positions = [index for index, value in enumerate(args) if value == "--url"]
    assert [args[index + 1] for index in positions] == [
        "github|https://example.invalid/full.zip",
        "ghproxy|https://mirror.invalid/full.zip",
    ]


def test_optional_flags_are_omitted_when_disabled():
    args = _plan(proxy_url="", expected_sha256="", launch_after_update=False).command_args(
        Path("C:/Temp/Updater.exe"), current_pid=1
    )
    assert "--proxy" not in args
    assert "--sha256" not in args
    assert "--no-launch" in args


def test_shipped_updater_parser_roundtrip():
    submodule_root = Path(__file__).resolve().parents[1] / "krok_helper" / "lyrics_timing"
    sys.path.insert(0, str(submodule_root))
    try:
        from updater_app.main import parse_args

        command = _plan(locale="ja_JP").command_args(Path("C:/Temp/Updater.exe"), current_pid=777)
        parsed = parse_args(command[1:])
    finally:
        sys.path.remove(str(submodule_root))
    assert parsed.target_version == "3.2.0"
    assert parsed.target_tag == "v3.2.0"
    assert parsed.asset_name == "KaraokeStudio-windows.zip"
    assert parsed.pid == 777
    assert parsed.sha256 == "deadbeef"
    assert parsed.locale == "ja_JP"


@pytest.mark.parametrize(("inventory", "full_only"), [
    ((), False),
    (("KaraokeStudio-linux.zip", "KaraokeStudio-linux.json"), False),
    (("KaraokeStudio-linux.zip", "KaraokeStudio-windows.json"), True),
])
def test_launch_updater_uses_temp_cwd_and_fresh_pyinstaller_environment(
    tmp_path: Path, monkeypatch, inventory, full_only
):
    app_dir = tmp_path / "app"
    temp_dir = tmp_path / "temp"
    app_dir.mkdir()
    temp_dir.mkdir()
    installed_updater = app_dir / installer.UPDATER_EXE_NAME
    temp_updater = temp_dir / installer.UPDATER_EXE_NAME
    installed_updater.write_bytes(b"installed")
    temp_updater.write_bytes(b"temp")
    captured = {}

    class FakeProcess:
        pid = 4321

    def fake_popen(args, **kwargs):
        captured["args"] = args
        captured.update(kwargs)
        return FakeProcess()

    fonts = ("A Font With Spaces", "日本語フォント")
    plan = _plan(
        app_dir=app_dir,
        asset_name="KaraokeStudio-linux.zip",
        release_asset_names=inventory,
        ui_font_families=fonts,
    )
    bootstrap_calls = []

    def fake_bootstrap(*args, **kwargs):
        bootstrap_calls.append(args)
        return False

    monkeypatch.setattr(installer, "_update_updater_from_remote", fake_bootstrap)
    monkeypatch.setattr(installer, "_copy_updater_to_temp", lambda path: temp_updater)
    monkeypatch.setattr(installer.subprocess, "Popen", fake_popen)

    result = installer.launch_updater(plan)

    assert result.launched is True
    assert result.pid == 4321
    assert captured["cwd"] == str(temp_dir)
    assert captured["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert captured["env"][installer.UPDATE_DESCENDANTS_ENV].startswith("[")
    assert captured["env"][installer.UPDATE_SOURCE_VERSION_ENV] == installer.APP_VERSION
    assert json.loads(captured["env"][installer.UI_FONT_FAMILIES_ENV]) == list(fonts)
    assert bool(bootstrap_calls) == (not full_only)
    assert captured["env"][installer.UPDATE_BOOTSTRAP_RESULT_ENV] == (
        "full_package_only" if full_only else "fallback_old_updater"
    )
    expected_tag = plan.target_tag if full_only else ""
    assert captured["env"][installer.UPDATE_FULL_ONLY_TAG_ENV] == expected_tag
    assert captured["env"] is not os.environ


def test_standalone_skips_manifest_only_for_confirmed_tag(monkeypatch):
    """独立更新器只对宿主已确认的 tag 跳过网络探测。"""
    from krok_helper.updater_app import main as standalone

    plan = _plan()
    args = standalone.updater_main.parse_args(plan.command_args(Path("Updater"), 1)[1:])
    calls = []
    monkeypatch.setattr(standalone, "_original_try_fetch_manifest", lambda *arg: calls.append(arg) or {})
    monkeypatch.setenv(installer.UPDATE_FULL_ONLY_TAG_ENV, plan.target_tag)
    assert standalone._try_fetch_manifest_workbench(args, None) is None
    assert not calls
    monkeypatch.setenv(installer.UPDATE_FULL_ONLY_TAG_ENV, "v1.0.0")
    assert standalone._try_fetch_manifest_workbench(args, None) == {}
    assert len(calls) == 1


# ───────────────── 启动时的更新残留兜底清理 ─────────────────


def _make_residue_install(app_dir: Path) -> None:
    internal = app_dir / "_internal"
    internal.mkdir(parents=True)
    (app_dir / "Lin-K Lyrics.exe").write_bytes(b"new-exe")
    (app_dir / "Lin-K Lyrics.exe.bak").write_bytes(b"old-exe")
    (internal / "python314.dll").write_bytes(b"new-dll")
    (internal / "python314.dll.bak").write_bytes(b"old-dll")
    (app_dir / "孤儿备份.exe.bak").write_bytes(b"no-original")


def test_cleanup_update_residue_is_noop_when_not_frozen(
    tmp_path: Path, monkeypatch
) -> None:
    """开发环境（非 frozen）绝不清理——仓库里的 *.bak 可能是手工备份。"""
    app_dir = tmp_path / "app"
    _make_residue_install(app_dir)
    monkeypatch.delattr(sys, "frozen", raising=False)

    assert installer.cleanup_update_residue() == 0
    assert (app_dir / "Lin-K Lyrics.exe.bak").exists()
    assert (app_dir / "_internal" / "python314.dll.bak").exists()


def test_cleanup_update_residue_removes_leftovers_when_frozen(
    tmp_path: Path, monkeypatch
) -> None:
    """frozen 安装启动即回收本体存在的 .bak 残留；本体缺失的备份保留。"""
    app_dir = tmp_path / "app"
    _make_residue_install(app_dir)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(app_dir / "Lin-K Lyrics.exe"))

    assert installer.cleanup_update_residue() == 2
    assert not (app_dir / "Lin-K Lyrics.exe.bak").exists()
    assert not (app_dir / "_internal" / "python314.dll.bak").exists()
    assert (app_dir / "Lin-K Lyrics.exe").read_bytes() == b"new-exe"
    assert (app_dir / "_internal" / "python314.dll").read_bytes() == b"new-dll"
    # 对应本体不存在的备份可能是唯一副本，保留。
    assert (app_dir / "孤儿备份.exe.bak").read_bytes() == b"no-original"


def _bootstrap_manifest() -> dict:
    return {
        "schema": installer.BOOTSTRAP_MANIFEST_SCHEMA,
        "version": "4.5.7",
        "parts": {"app": {
            "asset": "KaraokeStudio-windows-updater.zip",
            "sha256": "0" * 64,
            "size": 123,
            "targets": ["Updater.exe"],
        }},
    }


@pytest.mark.parametrize("state", [True, None])
def test_v2_host_skips_the_updater_only_part_for_a_bootstrap_manifest(
    tmp_path: Path, monkeypatch, state
) -> None:
    """403 兜底时资产清单为空，宿主会读到 schema 3 引导清单：已是最新或无法核对就不下载那 80 MB。"""
    plan = _plan(app_dir=tmp_path)
    monkeypatch.setattr(installer, "_fetch_remote_manifest", lambda plan, proxies: _bootstrap_manifest())
    monkeypatch.setattr(installer, "_local_updater_matches_v2", lambda plan, log: state)
    downloads = []
    monkeypatch.setattr(
        installer, "download_verified_part",
        lambda *args, **kwargs: downloads.append(args) or True,
    )

    assert installer._update_updater_from_remote(plan) is True
    assert downloads == []


def test_v2_host_bootstraps_when_local_updater_is_outdated(tmp_path: Path, monkeypatch) -> None:
    """混合安装（主程序已是 v2、本地 Updater 落后）才值得下载引导分包。"""
    plan = _plan(app_dir=tmp_path)
    monkeypatch.setattr(installer, "_fetch_remote_manifest", lambda plan, proxies: _bootstrap_manifest())
    monkeypatch.setattr(installer, "_local_updater_matches_v2", lambda plan, log: False)
    calls = []

    class _Stop(Exception):
        pass

    def fake_download(*args, **kwargs):
        calls.append(args)
        raise _Stop()

    monkeypatch.setattr(installer, "download_verified_part", fake_download)
    with pytest.raises(_Stop):
        installer._update_updater_from_remote(plan)
    assert len(calls) == 1


def test_local_updater_matches_v2_compares_the_signed_hash(tmp_path: Path, monkeypatch) -> None:
    """判据是签名清单里的 updater.sha256，而不是“能否看到资产列表”。"""
    from types import SimpleNamespace

    from krok_helper.updater_v2 import discovery as v2_discovery

    plan = _plan(app_dir=tmp_path)
    updater = tmp_path / installer.UPDATER_EXE_NAME
    updater.write_bytes(b"current-updater")
    digest = hashlib.sha256(b"current-updater").hexdigest()
    monkeypatch.setattr(
        v2_discovery, "discover",
        lambda args, log: SimpleNamespace(manifest=SimpleNamespace(updater_sha256=digest)),
    )

    assert installer._local_updater_matches_v2(plan, installer.log) is True
    updater.write_bytes(b"stale")
    assert installer._local_updater_matches_v2(plan, installer.log) is False


def test_bootstrap_manifest_schema_matches_the_packaging_contract() -> None:
    """宿主识别用的 schema 必须与发布端写清单时用的常量一致。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "build_parts", Path(__file__).resolve().parents[1] / "scripts" / "build_parts.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.BOOTSTRAP_MANIFEST_SCHEMA == installer.BOOTSTRAP_MANIFEST_SCHEMA
