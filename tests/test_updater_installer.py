"""LaunchPlan 与随包 Updater CLI 的交接契约测试。"""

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


def test_read_pe_subsystem(tmp_path) -> None:
    exe = tmp_path / "x.exe"
    # 构造最小 PE 头：0x3C 处 PE offset=0x80，0x80+0x5C 处 Subsystem=2
    data = bytearray(0x100)
    data[0x3C:0x40] = (0x80).to_bytes(4, "little")
    data[0x80 + 0x5C : 0x80 + 0x5E] = (2).to_bytes(2, "little")
    exe.write_bytes(bytes(data))
    assert installer._read_pe_subsystem(exe) == 2
    assert installer._read_pe_subsystem(tmp_path / "missing.exe") == 0


def test_launch_updater_uses_temp_cwd_and_fresh_pyinstaller_environment(
    tmp_path: Path, monkeypatch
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
    monkeypatch.delenv("KROK_UPDATE_FULL_ONLY_TAG", raising=False)
    plan = _plan(
        app_dir=app_dir,
        asset_name="KaraokeStudio-linux.zip",
        ui_font_families=fonts,
    )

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
    assert captured["env"][installer.UPDATE_BOOTSTRAP_RESULT_ENV] == "v2_only"
    assert "KROK_UPDATE_FULL_ONLY_TAG" not in captured["env"]
    assert captured["env"] is not os.environ


def test_launch_updater_honours_cancel_before_spawn(tmp_path, monkeypatch):
    """用户取消后不再复制/启动更新器；v1 预下载消失后这是唯一的取消点。"""
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / installer.UPDATER_EXE_NAME).write_bytes(b"updater")
    spawned = []
    monkeypatch.setattr(installer.subprocess, "Popen", lambda *a, **kw: spawned.append(a))

    with pytest.raises(installer.UpdateCancelledError):
        installer.launch_updater(_plan(app_dir=app_dir), cancel_check=lambda: True)

    assert spawned == []


def test_standalone_full_fallbacks_when_v2_manifest_is_missing(monkeypatch):
    """v2 清单缺失不再回退 v1 清单：直接返回 None，交给 SUG 的全量流程。"""
    from krok_helper.updater_app import main as standalone
    from krok_helper.updater_v2 import discovery as v2_discovery

    plan = _plan()
    args = standalone.updater_main.parse_args(plan.command_args(Path("Updater"), 1)[1:])
    calls = []

    def missing(*_args):
        calls.append(True)
        raise v2_discovery.DiscoveryError("not_found: 所有源均无 v2 清单")

    monkeypatch.setattr(v2_discovery, "discover", missing)
    monkeypatch.setenv(v2_discovery.FULL_ONLY_TAG_ENV, plan.target_tag)
    assert standalone._try_fetch_manifest_workbench(args, None) is None
    assert not calls
    assert os.environ[v2_discovery.FULL_ONLY_TAG_ENV] == plan.target_tag

    os.environ.pop(v2_discovery.FULL_ONLY_TAG_ENV, None)
    assert standalone._try_fetch_manifest_workbench(args, None) is None
    assert len(calls) == 1
    assert v2_discovery.FULL_ONLY_TAG_ENV not in os.environ


def test_standalone_pins_full_only_for_an_untrusted_v2_manifest(monkeypatch):
    """清单存在但校验失败时钉死全量，绝不放行到差分。"""
    from krok_helper.updater_app import main as standalone
    from krok_helper.updater_v2 import discovery as v2_discovery

    plan = _plan()
    args = standalone.updater_main.parse_args(plan.command_args(Path("Updater"), 1)[1:])
    monkeypatch.delenv(v2_discovery.FULL_ONLY_TAG_ENV, raising=False)

    def broken(*_args):
        raise v2_discovery.DiscoveryError("v2 清单校验失败：签名无效")

    monkeypatch.setattr(v2_discovery, "discover", broken)
    assert standalone._try_fetch_manifest_workbench(args, None) is None
    assert os.environ[v2_discovery.FULL_ONLY_TAG_ENV] == plan.target_tag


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

