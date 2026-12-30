from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from krok_helper.settings import AppSettings
from krok_helper.video_download.download_task import DownloadOptions
from krok_helper.video_download.ytdlp_service import VideoDownloadError, YtDlpService


def _configured_service(tmp_path: Path) -> tuple[YtDlpService, Path]:
    ffmpeg_dir = tmp_path / "ffmpeg"
    ffmpeg_path = ffmpeg_dir / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    ffmpeg_path.parent.mkdir(parents=True)
    ffmpeg_path.write_text("", encoding="utf-8")
    if os.name != "nt":
        ffmpeg_path.chmod(0o755)
    return YtDlpService(app_settings=AppSettings(ffmpeg_dir=str(ffmpeg_dir))), ffmpeg_path


def test_python_extract_uses_configured_ffmpeg_location(tmp_path: Path) -> None:
    captured: dict[str, object] = {}

    class FakeYoutubeDL:
        def __init__(self, options: dict[str, object]) -> None:
            captured.update(options)

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def extract_info(self, _url: str, *, download: bool):
            assert download is False
            return {"title": "ok"}

    service, ffmpeg_path = _configured_service(tmp_path)
    service._extract_info_with_python_api(FakeYoutubeDL, "https://www.bilibili.com/video/BV1abc", None)

    assert captured["ffmpeg_location"] == str(ffmpeg_path)


def test_cli_extract_uses_configured_ffmpeg_location(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, ffmpeg_path = _configured_service(tmp_path)
    monkeypatch.setattr(service, "_find_ytdlp_cli", lambda: "yt-dlp")
    captured: dict[str, object] = {}

    def fake_run(command, **_kwargs):
        captured["command"] = command
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"title": "ok"}), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    service._extract_info_with_cli("https://www.bilibili.com/video/BV1abc")

    command = captured["command"]
    assert command[command.index("--ffmpeg-location") + 1] == str(ffmpeg_path)


def test_python_backend_receives_configured_ffmpeg_location(tmp_path: Path, make_download_task) -> None:
    captured: dict[str, object] = {}

    class FakeYoutubeDL:
        def __init__(self, options: dict[str, object]) -> None:
            captured.update(options)

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def extract_info(self, _url: str, *, download: bool):
            assert download is True
            raise RuntimeError("stop after capturing options")

    service, ffmpeg_path = _configured_service(tmp_path)
    task = make_download_task()
    task.url = "https://youtu.be/abc"
    options = DownloadOptions(save_dir=str(tmp_path))

    with pytest.raises(VideoDownloadError):
        service._download_with_python_api(
            FakeYoutubeDL,
            task,
            options,
            lambda _payload: None,
            save_dir=tmp_path,
            output_stem="video",
            outtmpl=str(tmp_path / "video.%(ext)s"),
            selected_format="video+audio",
        )

    assert captured["ffmpeg_location"] == str(ffmpeg_path)
    assert captured["js_runtimes"] == service._javascript_runtimes()


def test_cli_backend_receives_configured_ffmpeg_location(
    tmp_path: Path,
    make_download_task,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class FakeProcess:
        stdout: list[str] = []

        def wait(self, timeout=None) -> int:
            return 0

        def poll(self) -> int:
            return 0

        def terminate(self) -> None:
            pass

        def kill(self) -> None:
            pass

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return FakeProcess()

    service, ffmpeg_path = _configured_service(tmp_path)
    monkeypatch.setattr(service, "_find_ytdlp_cli", lambda: "yt-dlp")
    monkeypatch.setattr("krok_helper.video_download.ytdlp_service.subprocess.Popen", fake_popen)
    monkeypatch.setattr(service, "_resolve_output_file", lambda *_args, **_kwargs: None)

    service._download_with_cli(
        make_download_task(),
        DownloadOptions(save_dir=str(tmp_path)),
        lambda _payload: None,
        save_dir=tmp_path,
        output_stem="video",
        outtmpl=str(tmp_path / "video.%(ext)s"),
        selected_format="video+audio",
    )

    command = captured["command"]
    location_index = command.index("--ffmpeg-location")
    assert command[location_index + 1] == str(ffmpeg_path)


def test_legacy_dot_ffmpeg_location_uses_system_path() -> None:
    service = YtDlpService(app_settings=AppSettings(ffmpeg_dir="."))

    assert service._configured_ffmpeg_location() == ""
