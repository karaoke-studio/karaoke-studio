"""Tests for Linux PyInstaller LD_LIBRARY_PATH restoration."""

from __future__ import annotations

import json
import os
import runpy
import subprocess
from pathlib import Path

from krok_helper import ffmpeg as ffmpeg_mod
from krok_helper import linux_environment
from krok_helper.network import subprocess_env_for_app_settings
from krok_helper.settings import AppSettings
from krok_helper.subtitle_render.native.sidecar import SidecarProcess
from krok_helper.subtitle_render.native.skia_process import SkiaSidecarProcess
from krok_helper.updater_app import build_updater


class _PosixOs:
    """``os`` as a Linux build sees it, without changing ``os.name`` for the test process."""

    name = "posix"

    def __getattr__(self, attribute):
        return getattr(os, attribute)


def test_restore_linux_library_path_from_orig(monkeypatch) -> None:
    monkeypatch.setattr(linux_environment.sys, "platform", "linux")
    env = {
        "LD_LIBRARY_PATH": "/bundle/_internal:/custom/lib",
        "LD_LIBRARY_PATH_ORIG": "/custom/lib",
    }

    changed = linux_environment.restore_linux_library_path(env)

    assert changed is True
    assert env == {"LD_LIBRARY_PATH": "/custom/lib"}


def test_restore_linux_library_path_clears_when_orig_empty(monkeypatch) -> None:
    monkeypatch.setattr(linux_environment.sys, "platform", "linux")
    env = {
        "LD_LIBRARY_PATH": "/bundle/_internal",
        "LD_LIBRARY_PATH_ORIG": "",
    }

    changed = linux_environment.restore_linux_library_path(env)

    assert changed is True
    assert env == {}


def test_restore_linux_library_path_strips_meipass_when_orig_absent(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(linux_environment.sys, "platform", "linux")
    meipass = tmp_path / "app" / "_internal"
    meipass.mkdir(parents=True)
    monkeypatch.setattr(linux_environment.sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr(linux_environment.sys, "frozen", True, raising=False)

    env = {"LD_LIBRARY_PATH": f"{meipass}{os.pathsep}/usr/local/lib"}
    changed = linux_environment.restore_linux_library_path(env)

    assert changed is True
    assert env == {"LD_LIBRARY_PATH": "/usr/local/lib"}

    only_bundle = {"LD_LIBRARY_PATH": str(meipass)}
    assert linux_environment.restore_linux_library_path(only_bundle) is True
    assert only_bundle == {}


def test_restore_linux_library_path_noop_on_non_linux(monkeypatch) -> None:
    monkeypatch.setattr(linux_environment.sys, "platform", "win32")
    env = {
        "LD_LIBRARY_PATH": "/bundle/_internal",
        "LD_LIBRARY_PATH_ORIG": "/orig",
    }

    assert linux_environment.restore_linux_library_path(env) is False
    assert env["LD_LIBRARY_PATH"] == "/bundle/_internal"
    assert env["LD_LIBRARY_PATH_ORIG"] == "/orig"


def test_ffmpeg_probe_media_restores_linux_library_path(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(linux_environment.sys, "platform", "linux")
    monkeypatch.setattr(linux_environment.sys, "frozen", True, raising=False)
    monkeypatch.setattr(linux_environment.sys, "_MEIPASS", "/opt/link/_internal", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/link/_internal:/opt/user/lib")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/user/lib")

    captured: dict[str, object] = {}

    def fake_run(command, **kwargs):
        captured["env"] = kwargs.get("env")
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=json.dumps({"format": {"duration": "1.0"}, "streams": []}),
            stderr="",
        )

    monkeypatch.setattr(ffmpeg_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(ffmpeg_mod, "os", _PosixOs())
    ffmpeg_mod.probe_media("ffprobe", tmp_path / "demo.mkv")

    env = captured["env"]
    assert isinstance(env, dict)
    assert env.get("LD_LIBRARY_PATH") == "/opt/user/lib"
    assert "LD_LIBRARY_PATH_ORIG" not in env


def test_subprocess_env_for_app_settings_restores_linux_library_path(monkeypatch) -> None:
    monkeypatch.setattr(linux_environment.sys, "platform", "linux")
    monkeypatch.setattr(linux_environment.sys, "frozen", True, raising=False)
    monkeypatch.setattr(linux_environment.sys, "_MEIPASS", "/opt/link/_internal", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/link/_internal")
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)

    settings = AppSettings(updater={"proxy": {"mode": "manual", "manual_url": "127.0.0.1:7897"}})
    env = subprocess_env_for_app_settings(settings)

    assert "LD_LIBRARY_PATH" not in env
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:7897"


def test_skia_launch_environment_drops_bundle_root_but_keeps_qt_lib(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(linux_environment.sys, "platform", "linux")
    monkeypatch.setattr(linux_environment.sys, "frozen", True, raising=False)
    monkeypatch.setattr(linux_environment.sys, "_MEIPASS", "/opt/link/_internal", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/link/_internal:/opt/user/lib")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/user/lib")

    qt_lib = "/opt/link/_internal/PyQt6/Qt6/lib"
    monkeypatch.setattr(
        "krok_helper.subtitle_render.native.skia_process.QLibraryInfo.path",
        lambda _which: qt_lib,
    )
    monkeypatch.setattr(SidecarProcess, "_launch_environment", lambda self: None)

    dummy_exe = tmp_path / "krok_skia_subtitle_renderer"
    dummy_exe.write_text("", encoding="utf-8")
    proc = SkiaSidecarProcess(executable_path=dummy_exe)
    env = proc._launch_environment()

    assert env["LD_LIBRARY_PATH"] == f"{qt_lib}{os.pathsep}/opt/user/lib"
    assert "LD_LIBRARY_PATH_ORIG" not in env


def test_linux_library_path_rthook_execution(monkeypatch, tmp_path) -> None:
    rthook = Path(__file__).resolve().parents[1] / "scripts" / "linux_library_path_rthook.py"
    meipass = tmp_path / "_internal"
    meipass.mkdir()

    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys._MEIPASS", str(meipass), raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", f"{meipass}{os.pathsep}/custom/lib")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/custom/lib")

    runpy.run_path(str(rthook), run_name="__main__")

    assert os.environ.get("LD_LIBRARY_PATH") == "/custom/lib"
    assert "LD_LIBRARY_PATH_ORIG" not in os.environ

    monkeypatch.setenv("LD_LIBRARY_PATH", str(meipass))
    runpy.run_path(str(rthook), run_name="__main__")

    assert "LD_LIBRARY_PATH" not in os.environ


def test_build_updater_includes_linux_rthook_on_linux(monkeypatch) -> None:
    monkeypatch.setattr(build_updater.sys, "platform", "linux")
    args = build_updater.pyinstaller_args()
    rthooks = [args[i + 1] for i, arg in enumerate(args) if arg == "--runtime-hook"]
    assert any(Path(path).as_posix().endswith("scripts/linux_library_path_rthook.py") for path in rthooks)
