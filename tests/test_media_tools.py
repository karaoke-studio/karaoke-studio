from __future__ import annotations

import hashlib
import io
from pathlib import Path
import subprocess
import zipfile
from types import SimpleNamespace

import pytest

from krok_helper import media_tools
from krok_helper.errors import MissingMediaToolError, ProcessingError


@pytest.mark.parametrize("message,tool", [
    (MissingMediaToolError("ffprobe.exe"), "ffprobe"),
    ("素材分析失败：找不到 ffmpeg.exe。请先安装。", "ffmpeg"),
    ("未检测到 FFmpeg，请配置路径", "ffmpeg"),
    ("所选 ffmpeg 目录无效，请重新选择。", "ffmpeg"),
    ("ERROR: ffmpeg and ffprobe not found. Please install", "ffmpeg"),
    ("ffprobe was not found", "ffprobe"),
    ("ffmpeg is not installed", "ffmpeg"),
    ("找不到 ffmpeg 提取的音频文件", None),
    ("找不到 ffmpeg 提取的音频文件\n找不到 ffprobe。", "ffprobe"),
    ("ffmpeg 执行失败，退出码: 1", None),
    ("ffmpeg: input.mp4 not found", None),
    ("未找到模型文件", None),
])
def test_only_missing_tools_offer_installation(message, tool):
    assert media_tools.missing_tool(message) == tool


def test_inspection_distinguishes_missing_broken_and_usable_tools(monkeypatch):
    def find(tool, _directory):
        if tool == "ffprobe":
            raise MissingMediaToolError(tool)
        return f"D:/tools/{tool}.exe"

    def run(command, **kwargs):
        assert kwargs["timeout"] == 5
        if "ffplay" in command[0]:
            raise subprocess.TimeoutExpired(command, 5)
        return SimpleNamespace(returncode=0, stdout="ffmpeg version 9.0\n", stderr="")

    monkeypatch.setattr(media_tools, "find_tool", find)
    monkeypatch.setattr(media_tools.subprocess, "run", run)
    statuses = media_tools.inspect_tools(Path("D:/tools"))
    assert [s.available for s in statuses] == [True, False, False]
    assert statuses[0].path == "D:/tools/ffmpeg.exe"
    assert "ffprobe" in statuses[1].error
    assert statuses[2].error


def test_refresh_discovers_installed_tools_absent_from_process_path(monkeypatch):
    monkeypatch.setenv("PATH", "old-path")
    monkeypatch.setattr(media_tools, "refreshed_search_path", lambda: "fresh-path")
    monkeypatch.setattr(media_tools, "find_tool", lambda tool, _: (_ for _ in ()).throw(MissingMediaToolError(tool)))
    monkeypatch.setattr(media_tools.shutil, "which", lambda tool, *, path: f"/new/bin/{tool}" if path == "fresh-path" else None)
    monkeypatch.setattr(media_tools.subprocess, "run", lambda command, **_: SimpleNamespace(
        returncode=0, stdout=f"{Path(command[0]).name} version 9.0\n", stderr="",
    ))
    assert all(s.available for s in media_tools.inspect_tools(refresh=True))
    assert media_tools.os.environ["PATH"] == "old-path"
    assert all(s.available for s in media_tools.inspect_tools(refresh=True, activate=True))
    assert media_tools.os.environ["PATH"] == "fresh-path"


def test_repeated_path_refresh_does_not_accumulate_duplicates():
    sep = media_tools.os.pathsep
    first = media_tools._unique_search_path([f"/one{sep}/two", f"/two{sep}/three"])
    assert first == sep.join(("/one", "/two", "/three"))
    assert media_tools._unique_search_path([first, f"/two{sep}/three"]) == first


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_installer_uses_exact_platform_package(monkeypatch, platform):
    monkeypatch.setattr(media_tools.sys, "platform", platform)
    monkeypatch.setattr(media_tools, "refreshed_search_path", lambda: "new-path")
    monkeypatch.setattr(media_tools.shutil, "which", lambda tool, **_: f"/tools/{tool}")
    command = media_tools.installation_command()
    if platform == "win32":
        assert command[1:7] == ["install", "--id", "Gyan.FFmpeg", "--exact", "--source", "winget"]
    else:
        assert command == ["/tools/brew", "install", "ffmpeg"]


@pytest.mark.parametrize("platform,hint", [("win32", "应用安装程序"), ("darwin", "Homebrew")])
def test_missing_package_manager_has_manual_recovery(monkeypatch, platform, hint):
    monkeypatch.setattr(media_tools.sys, "platform", platform)
    monkeypatch.setattr(media_tools, "refreshed_search_path", lambda: "")
    monkeypatch.setattr(media_tools.shutil, "which", lambda *_, **__: None)
    with pytest.raises(ProcessingError, match=hint):
        media_tools.installation_command()


@pytest.mark.parametrize("code,ready", [(0, True), (0, False), (1, True)])
def test_installation_requires_exit_success_and_working_tools(monkeypatch, code, ready):
    monkeypatch.setattr(media_tools, "installation_command", lambda: ["fake-installer"])
    monkeypatch.setattr(media_tools, "install_nvenc_compatibility_if_needed", lambda *_args: None)
    class Process:
        stdout = io.StringIO("downloading\ninstalling\n")
        def wait(self): return code
        def poll(self): return code

    monkeypatch.setattr(media_tools.subprocess, "Popen", lambda *_, **__: Process())
    statuses = tuple(media_tools.ToolStatus(t, f"/tools/{t}", "9.0") if ready else media_tools.ToolStatus(t, error="missing")
                     for t in media_tools.TOOLS)
    monkeypatch.setattr(media_tools, "inspect_tools", lambda **_: statuses)
    logs = []
    if code == 0 and ready:
        assert media_tools.install_ffmpeg(logs.append) == statuses
    else:
        with pytest.raises(ProcessingError):
            media_tools.install_ffmpeg(logs.append)
    assert "downloading" in logs and "installing" in logs


def _nvenc_archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        root = media_tools._NVENC_FFMPEG_ROOT
        bundle.writestr(f"{root}/bin/ffmpeg.exe", b"verified ffmpeg")
        bundle.writestr(f"{root}/LICENSE.txt", b"GPL")
    return buffer.getvalue()


def _stub_nvenc_download(monkeypatch, payload: bytes) -> list[dict]:
    from krok_helper import network
    from krok_helper.updater import http_client

    calls = []

    def download(url, destination, **kwargs):
        Path(destination).write_bytes(payload)
        kwargs["progress_cb"](0, len(payload))
        kwargs["progress_cb"](len(payload), len(payload))
        calls.append({"url": url, "destination": destination, **kwargs})
        return SimpleNamespace(ok=True)

    monkeypatch.setattr(http_client, "download", download)
    monkeypatch.setattr(
        network, "requests_session_for_current_settings",
        lambda: (SimpleNamespace(close=lambda: None), {"https": "http://proxy"}),
    )
    return calls


def test_managed_nvenc_ffmpeg_uses_the_app_tools_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(media_tools.sys, "platform", "win32")
    monkeypatch.setattr(media_tools, "get_settings_path", lambda: tmp_path / "settings.json")
    assert media_tools.managed_nvenc_ffmpeg_directory() == (
        tmp_path / "tools" / media_tools._NVENC_FFMPEG_ROOT
    )
    monkeypatch.setattr(media_tools.sys, "platform", "linux")
    assert media_tools.managed_nvenc_ffmpeg_directory() is None


def test_nvenc_download_is_verified_published_and_reused(monkeypatch, tmp_path):
    payload = _nvenc_archive()
    root = tmp_path / "managed"
    monkeypatch.setattr(media_tools, "managed_nvenc_ffmpeg_directory", lambda: root)
    monkeypatch.setattr(media_tools, "_NVENC_FFMPEG_SHA256", hashlib.sha256(payload).hexdigest())
    downloads = _stub_nvenc_download(monkeypatch, payload)
    monkeypatch.setattr(media_tools.subprocess, "run", lambda *_args, **_kwargs: SimpleNamespace(
        returncode=0, stdout="ffmpeg version n8.1.2-etv.11 Copyright\n", stderr="",
    ))
    logs = []
    executable = Path(media_tools.install_nvenc_ffmpeg(logs.append))
    assert executable == root / "bin" / "ffmpeg.exe"
    assert executable.read_bytes() == b"verified ffmpeg"
    assert (root / "LICENSE.txt").is_file()
    assert any("100%" in line for line in logs)
    assert len(downloads) == 1
    assert downloads[0]["url"] == media_tools._NVENC_FFMPEG_URL
    assert downloads[0]["proxies"] == {"https": "http://proxy"}
    assert downloads[0]["timeout"] == (10.0, 60.0)

    monkeypatch.setattr(media_tools, "_download_nvenc_ffmpeg", lambda *_args: pytest.fail("downloaded twice"))
    assert media_tools.install_nvenc_ffmpeg(logs.append) == str(executable)


def test_nvenc_download_hash_mismatch_publishes_nothing(monkeypatch, tmp_path):
    payload = _nvenc_archive()
    root = tmp_path / "managed"
    monkeypatch.setattr(media_tools, "managed_nvenc_ffmpeg_directory", lambda: root)
    monkeypatch.setattr(media_tools, "_NVENC_FFMPEG_SHA256", "0" * 64)
    _stub_nvenc_download(monkeypatch, payload)
    with pytest.raises(ProcessingError, match="校验失败"):
        media_tools.install_nvenc_ffmpeg(lambda _line: None)
    assert not root.exists()
    assert list(tmp_path.iterdir()) == []


def test_corrupt_managed_nvenc_ffmpeg_is_replaced(monkeypatch, tmp_path):
    payload = _nvenc_archive()
    root = tmp_path / "managed"
    executable = root / "bin" / "ffmpeg.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"broken")
    monkeypatch.setattr(media_tools, "managed_nvenc_ffmpeg_directory", lambda: root)
    monkeypatch.setattr(media_tools, "_NVENC_FFMPEG_SHA256", hashlib.sha256(payload).hexdigest())
    downloads = _stub_nvenc_download(monkeypatch, payload)
    versions = iter((
        SimpleNamespace(returncode=1, stdout="", stderr="broken"),
        SimpleNamespace(returncode=0, stdout="ffmpeg version n8.1.2-etv.11 Copyright\n", stderr=""),
    ))
    monkeypatch.setattr(media_tools.subprocess, "run", lambda *_args, **_kwargs: next(versions))

    assert media_tools.install_nvenc_ffmpeg(lambda _line: None) == str(executable)
    assert executable.read_bytes() == b"verified ffmpeg"
    assert len(downloads) == 1


def test_nvenc_download_falls_back_without_mixing_partial_sources(monkeypatch, tmp_path):
    from krok_helper import network
    from krok_helper.updater import http_client

    payload = _nvenc_archive()
    archive = tmp_path / "managed.zip"
    session = SimpleNamespace(close=lambda: None)
    calls = []
    sources = ("https://github.com/direct.zip", "https://gh-proxy.com/https://github.com/direct.zip")
    monkeypatch.setattr(network, "github_url_attempts", lambda _url: sources)
    monkeypatch.setattr(network, "requests_session_for_current_settings", lambda: (session, None))

    def download(url, destination, **kwargs):
        calls.append((url, Path(destination).read_bytes() if Path(destination).exists() else b"", kwargs["session"]))
        if url == sources[0]:
            Path(destination).write_bytes(b"partial from direct")
            return SimpleNamespace(ok=False)
        Path(destination).write_bytes(payload)
        return SimpleNamespace(ok=True)

    monkeypatch.setattr(http_client, "download", download)
    media_tools._download_nvenc_ffmpeg(archive, lambda _line: None)
    assert [call[:2] for call in calls] == [(sources[0], b""), (sources[1], b"")]
    assert all(call[2] is session for call in calls)
    assert archive.read_bytes() == payload


def test_nvenc_download_network_failure_publishes_nothing(monkeypatch, tmp_path):
    from krok_helper import network
    from krok_helper.updater import http_client

    root = tmp_path / "managed"
    monkeypatch.setattr(media_tools, "managed_nvenc_ffmpeg_directory", lambda: root)
    monkeypatch.setattr(http_client, "download", lambda *_args, **_kwargs: SimpleNamespace(ok=False))
    monkeypatch.setattr(
        network, "requests_session_for_current_settings",
        lambda: (SimpleNamespace(close=lambda: None), None),
    )
    with pytest.raises(ProcessingError, match="自动安装失败"):
        media_tools.install_nvenc_ffmpeg(lambda _line: None)
    assert not root.exists()
    assert list(tmp_path.iterdir()) == []


def test_compatibility_install_requires_an_old_driver_and_a_real_probe(monkeypatch):
    from krok_helper.subtitle_render.engine.export import encoder_probe, encoder_select

    calls = []
    monkeypatch.setattr(media_tools, "install_nvenc_ffmpeg", lambda _log: calls.append("install") or "compatible")
    monkeypatch.setattr(
        encoder_select, "probe_encoder_mode",
        lambda path, *_args, **_kwargs: encoder_probe.EncoderProbe(
            encoder_probe.KIND_NVENC,
            encoder_probe.STATUS_DRIVER_TOO_OLD if path == "primary" else encoder_probe.STATUS_OK,
        ),
    )
    assert media_tools.install_nvenc_compatibility_if_needed("primary", lambda _line: None) == "compatible"
    assert calls == ["install"]

    monkeypatch.setattr(
        encoder_select, "probe_encoder_mode",
        lambda *_args, **_kwargs: encoder_probe.EncoderProbe(encoder_probe.KIND_NVENC, encoder_probe.STATUS_OK),
    )
    assert media_tools.install_nvenc_compatibility_if_needed("primary", lambda _line: None) is None
    assert calls == ["install"]


def test_nvenc_managed_directory_failure_is_a_processing_error(monkeypatch, tmp_path):
    root = tmp_path / "managed"
    monkeypatch.setattr(media_tools, "managed_nvenc_ffmpeg_directory", lambda: root)
    monkeypatch.setattr(Path, "mkdir", lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError("denied")))
    with pytest.raises(ProcessingError, match="自动安装失败"):
        media_tools.install_nvenc_ffmpeg(lambda _line: None)


def test_nvenc_archive_cleanup_failure_does_not_undo_a_valid_install(monkeypatch, tmp_path):
    payload = _nvenc_archive()
    root = tmp_path / "managed"
    monkeypatch.setattr(media_tools, "managed_nvenc_ffmpeg_directory", lambda: root)
    monkeypatch.setattr(media_tools, "_NVENC_FFMPEG_SHA256", hashlib.sha256(payload).hexdigest())
    _stub_nvenc_download(monkeypatch, payload)
    monkeypatch.setattr(media_tools.subprocess, "run", lambda *_args, **_kwargs: SimpleNamespace(
        returncode=0, stdout="ffmpeg version n8.1.2-etv.11 Copyright\n", stderr="",
    ))
    monkeypatch.setattr(Path, "unlink", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("locked")))
    assert media_tools.install_nvenc_ffmpeg(lambda _line: None) == str(root / "bin" / "ffmpeg.exe")


@pytest.mark.parametrize("failure", [ProcessingError("compat failed"), OSError("managed directory denied")])
def test_compatibility_failure_does_not_discard_working_primary(monkeypatch, failure):
    monkeypatch.setattr(media_tools.sys, "platform", "win32")
    monkeypatch.setattr(media_tools, "installation_command", lambda: ["fake-installer"])

    class Process:
        stdout = io.StringIO("installed\n")
        def wait(self): return 0
        def poll(self): return 0

    monkeypatch.setattr(media_tools.subprocess, "Popen", lambda *_, **__: Process())
    statuses = tuple(media_tools.ToolStatus(tool, f"/tools/{tool}", "9.1") for tool in media_tools.TOOLS)
    monkeypatch.setattr(media_tools, "inspect_tools", lambda **_: statuses)
    monkeypatch.setattr(
        media_tools, "install_nvenc_compatibility_if_needed",
        lambda *_args: (_ for _ in ()).throw(failure),
    )
    logs = []
    assert media_tools.install_ffmpeg(logs.append) == statuses
    assert str(failure) in logs
    assert "主 FFmpeg 已安装" in logs[-1]


def test_cli_missing_tool_remains_a_typed_error_without_a_gui(monkeypatch):
    from krok_helper import ffmpeg

    monkeypatch.setattr(ffmpeg.shutil, "which", lambda *_, **__: None)
    monkeypatch.setattr(ffmpeg, "macos_shell_path", lambda: None)
    with pytest.raises(MissingMediaToolError) as failure:
        ffmpeg.find_tool("ffprobe")
    assert failure.value.tool == "ffprobe"
    assert "全局设置 → 工具 → FFmpeg" in str(failure.value)
