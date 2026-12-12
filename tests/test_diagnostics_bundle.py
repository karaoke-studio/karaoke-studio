from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

from krok_helper import diagnostics_bundle as bundle


def _fixture(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "lin-k-lyrics.log").write_text(
        "2026-01-01 00:00:00.000 INFO     [s 1:MainThread] x: ok\n"
        "2026-01-01 00:00:01.000 ERROR    [s 1:MainThread] x: boom\n",
        encoding="utf-8",
    )
    (log_dir / "lin-k-lyrics.log.1").write_text("old\n", encoding="utf-8")
    (log_dir / "native-crash.log").write_text("native crash\n", encoding="utf-8")
    (log_dir / "hang-s-20260101-000000.log").write_text(
        "UI hang detected\n", encoding="utf-8"
    )
    trace = tmp_path / "startup-trace.log"
    trace.write_text("boot.enter\n", encoding="utf-8")
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "ui_language": "zh_CN",
                "ui_theme": "auto",
                "ffmpeg_dir": r"C:\Users\alice\bin",
                "video_download_cookie_path": "secret-cookie.txt",
                "updater": {"proxy_manual_url": "http://user:pass@proxy"},
                "subtitle_render": {
                    "output": {
                        "gpu_preview_enabled": False,
                        "gpu_export_enabled": True,
                        "codec": "h264",
                        "custom_directory": r"C:\Users\alice\Videos",
                        "name_template": "{project}",
                    },
                    "app_default_style": {"font": "secret-font"},
                },
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(bundle, "get_active_log_dir", lambda: log_dir)
    monkeypatch.setattr(bundle, "trace_path", lambda: trace)
    monkeypatch.setattr(bundle, "get_settings_path", lambda: settings)
    monkeypatch.setattr(
        bundle,
        "_gpu_adapters",
        lambda: (_ for _ in ()).throw(RuntimeError("gpu query unavailable")),
    )
    return log_dir, settings


def test_bundle_contains_mandatory_items_and_records_errors(
    tmp_path: Path, monkeypatch
) -> None:
    _fixture(tmp_path, monkeypatch)

    result = bundle.create_diagnostics_bundle(
        screen={"name": "test-screen", "size": [1920, 1080]},
        destination=tmp_path / "out",
    )

    assert result.path.is_file()
    with zipfile.ZipFile(result.path) as archive:
        names = set(archive.namelist())
        assert {
            "logs/lin-k-lyrics.log",
            "logs/lin-k-lyrics.log.1",
            "native-crash.log",
            "startup-trace.log",
            "hang/hang-s-20260101-000000.log",
            "system.json",
            "settings.json",
            "report.txt",
            "collection-errors.txt",
        } <= names

        system = json.loads(archive.read("system.json"))
        assert system["display"]["name"] == "test-screen"
        assert system["gpu"] is None

        errors = archive.read("collection-errors.txt").decode("utf-8")
        assert "system.gpu: RuntimeError: gpu query unavailable" in errors

        settings = json.loads(archive.read("settings.json"))
        assert settings["ui_language"] == "zh_CN"
        assert "video_download_cookie_path" not in settings
        assert "updater" not in settings
        assert "alice" not in settings["ffmpeg_dir"]
        assert settings["ffmpeg_dir"].startswith("%USERPROFILE%")

        assert settings["subtitle_render.output"] == {
            "gpu_preview_enabled": False,
            "gpu_export_enabled": True,
            "codec": "h264",
        }
        assert "subtitle_render" not in settings

        report = archive.read("report.txt").decode("utf-8")
        assert "Lin-K Lyrics 诊断包" in report
        assert "boom" in report


def test_missing_startup_trace_is_recorded_not_raised(
    tmp_path: Path, monkeypatch
) -> None:
    _fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(bundle, "trace_path", lambda: tmp_path / "missing.log")

    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")

    with zipfile.ZipFile(result.path) as archive:
        errors = archive.read("collection-errors.txt").decode("utf-8")
    assert "startup-trace.log: not present" in errors


def test_report_lists_only_files_that_were_bundled(
    tmp_path: Path, monkeypatch
) -> None:
    log_dir, _settings = _fixture(tmp_path, monkeypatch)
    (log_dir / "native-crash.log").unlink()
    monkeypatch.setattr(bundle, "trace_path", lambda: tmp_path / "missing.log")

    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")

    with zipfile.ZipFile(result.path) as archive:
        names = set(archive.namelist())
        report = archive.read("report.txt").decode("utf-8")
    listed = {
        line.strip()[2:]
        for line in report.splitlines()
        if line.startswith("  - ")
    }
    assert "native-crash.log" not in listed
    assert "startup-trace.log" not in listed
    assert "logs/lin-k-lyrics.log" in listed
    assert listed <= names


def test_truncated_log_is_noted(tmp_path: Path, monkeypatch) -> None:
    _fixture(tmp_path, monkeypatch)
    log_dir = bundle.get_active_log_dir()
    (log_dir / "lin-k-lyrics.log").write_bytes(b"x" * 64)
    monkeypatch.setattr(bundle, "LOG_TAIL_BYTES", 8)

    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")

    with zipfile.ZipFile(result.path) as archive:
        errors = archive.read("collection-errors.txt").decode("utf-8")
        assert archive.read("logs/lin-k-lyrics.log") == b"x" * 8
    assert "notes" in errors
    assert "仅保留最后 8 B" in errors


def test_files_below_the_tail_limit_are_bundled_whole(
    tmp_path: Path, monkeypatch
) -> None:
    log_dir, _settings = _fixture(tmp_path, monkeypatch)

    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")

    with zipfile.ZipFile(result.path) as archive:
        assert archive.read("logs/lin-k-lyrics.log") == (
            log_dir / "lin-k-lyrics.log"
        ).read_bytes()
        assert b"boom" in archive.read("logs/lin-k-lyrics.log")
        assert archive.read("logs/lin-k-lyrics.log.1") == (
            log_dir / "lin-k-lyrics.log.1"
        ).read_bytes()
        assert archive.read("native-crash.log") == (
            log_dir / "native-crash.log"
        ).read_bytes()
        assert archive.read("startup-trace.log") == bundle.trace_path().read_bytes()
        assert archive.read(
            "hang/hang-s-20260101-000000.log"
        ) == (log_dir / "hang-s-20260101-000000.log").read_bytes()


def test_invalid_settings_do_not_abort_bundle(tmp_path: Path, monkeypatch) -> None:
    log_dir, settings = _fixture(tmp_path, monkeypatch)
    settings.write_text("{not-json", encoding="utf-8")

    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")

    with zipfile.ZipFile(result.path) as archive:
        errors = archive.read("collection-errors.txt").decode("utf-8")
        settings_payload = json.loads(archive.read("settings.json"))
    assert "settings: JSONDecodeError" in errors
    assert settings_payload == {}
    assert (log_dir / "lin-k-lyrics.log").is_file()


def test_sanitize_text_handles_forward_slash_user_paths() -> None:
    assert (
        bundle._sanitize_text("C:/Users/alice/ffmpeg/bin")
        == "%USERPROFILE%/ffmpeg/bin"
    )


def test_system_payload_paths_are_placeholders(tmp_path: Path, monkeypatch) -> None:
    _fixture(tmp_path, monkeypatch)
    home = Path.home()
    token = "%USERPROFILE%" if os.name == "nt" else "%HOME%"
    monkeypatch.setattr(
        bundle,
        "collect_system_info",
        lambda errors, screen=None: {
            "app": {
                "cwd": str(home / "project"),
                "executable": home.as_posix() + "/bin/app.exe",
            },
            "display": screen,
        },
    )

    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")

    with zipfile.ZipFile(result.path) as archive:
        system = json.loads(archive.read("system.json"))
    payload = system["app"]
    assert payload["cwd"].startswith(token)
    assert payload["executable"].startswith(token)
    assert str(home) not in json.dumps(system)


def test_collection_errors_are_sanitized(tmp_path: Path, monkeypatch) -> None:
    _fixture(tmp_path, monkeypatch)
    home = Path.home()
    monkeypatch.setattr(
        bundle,
        "get_settings_path",
        lambda: (_ for _ in ()).throw(PermissionError(str(home / "settings.json"))),
    )

    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")

    with zipfile.ZipFile(result.path) as archive:
        errors = archive.read("collection-errors.txt").decode("utf-8")
    assert str(home) not in errors
    assert "settings.json" in errors


def test_second_bundle_in_one_session_gets_a_suffix(
    tmp_path: Path, monkeypatch
) -> None:
    _fixture(tmp_path, monkeypatch)

    first = bundle.create_diagnostics_bundle(destination=tmp_path / "out")
    second = bundle.create_diagnostics_bundle(destination=tmp_path / "out")

    assert first.path.is_file()
    assert second.path.is_file()
    assert second.path.parent == first.path.parent
    assert second.path.stem.endswith("-2")
    assert first.path.stem == f"LinK-Diagnostics-{bundle.get_session_id()}"


def test_old_bundles_are_pruned_before_a_new_one(tmp_path: Path, monkeypatch) -> None:
    _fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(bundle, "MAX_KEPT_BUNDLES", 2)
    out = tmp_path / "out"
    out.mkdir()
    for index in range(4):
        old = out / f"LinK-Diagnostics-20260101-00000{index}-aaaaaa.zip"
        old.write_bytes(b"old")
        os.utime(old, ns=(index * 10**9, index * 10**9))
    unrelated = out / "notes.zip"
    unrelated.write_bytes(b"mine")

    result = bundle.create_diagnostics_bundle(destination=out)

    bundles = sorted(path.name for path in out.glob("LinK-Diagnostics-*.zip"))
    assert len(bundles) == 3  # two kept + the new one
    assert result.path.name in bundles
    assert "LinK-Diagnostics-20260101-000000-aaaaaa.zip" not in bundles
    assert unrelated.read_bytes() == b"mine"
