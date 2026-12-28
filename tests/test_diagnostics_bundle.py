from __future__ import annotations

import json
import os
import tempfile
import time
import zipfile
from pathlib import Path

from krok_helper import diagnostics_bundle as bundle


def _fixture(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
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
                "align_output_resolution": "1920x1080",
                "align_video_format": "mp4",
                "align_hardware_encoder": "h264_nvenc",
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
        assert settings["align_output_resolution"] == "1920x1080"
        assert settings["align_video_format"] == "mp4"
        assert settings["align_hardware_encoder"] == "h264_nvenc"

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


def test_updater_logs_are_optional(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(bundle, "_gpu_adapters", lambda: None)
    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")
    assert not result.errors and not result.notes
    assert not (tmp_path / "KaraokeStudioUpdater").exists()


def test_updater_logs_include_recent_attempts_and_redact_secrets(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)
    root = tmp_path / "KaraokeStudioUpdater"
    history = root / "log-history"
    history.mkdir(parents=True)
    current = root / "updater.log"
    original = (
        "[16:13:39] [v2] staging 完成\n"
        r"C:\Users\alice\Lin-K Lyrics.exe" "\n"
        "https://user:pass@proxy.example/path?token=secret&sig=signed-value\n"
        "Authorization: Bearer private-value\n"
    )
    current.write_text(original, encoding="utf-8")
    (root / "self-update.log").write_text(
        "self-update socks5://name:password@proxy.example\n", encoding="utf-8"
    )
    (root / "self-update.log.1").write_text("previous\n", encoding="utf-8")
    (root / "Updater.exe").write_bytes(b"binary")
    (root / "extra.log").write_bytes(b"unrelated")
    (history / "other.log").write_bytes(b"unrelated")
    (history / "updater-unrelated.log").write_bytes(b"unrelated")
    attempts = []
    for index in range(4):
        attempt = history / f"updater-20261213-16140{index}-123456-pid123.log"
        attempt.write_text("previous\n", encoding="utf-8")
        attempts.append(attempt)

    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")
    with zipfile.ZipFile(result.path) as archive:
        expected = {
            "updater/updater.log",
            "updater/self-update.log",
            "updater/self-update.log.1",
            *(f"updater/log-history/{item.name}" for item in attempts[-3:]),
        }
        assert {name for name in archive.namelist() if name.startswith("updater/")} == expected
        report = archive.read("report.txt").decode()
        assert all(name in report for name in expected)
        assert b"name:password" not in archive.read("updater/self-update.log")
        text = archive.read("updater/updater.log").decode()
        assert "[16:13:39] [v2] staging 完成" in text
        assert "proxy.example" in text
        for secret in ("alice", "user:pass", "secret", "signed-value", "private-value"):
            assert secret not in text
    assert current.read_text(encoding="utf-8") == original


def test_updater_log_read_failure_and_truncation_are_isolated(tmp_path, monkeypatch):
    _fixture(tmp_path, monkeypatch)
    root = tmp_path / "KaraokeStudioUpdater"
    root.mkdir()
    current = root / "updater.log"
    current.write_bytes(b"Authorization: Bearer confidential\nlast line\n")
    locked = root / "self-update.log"
    locked.write_bytes(b"busy")
    original = bundle._read_tail_bytes

    def read_tail(path, limit):
        if path == locked:
            raise PermissionError("busy")
        return original(path, limit)

    monkeypatch.setattr(bundle, "LOG_TAIL_BYTES", 16)
    monkeypatch.setattr(bundle, "_read_tail_bytes", read_tail)
    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")
    with zipfile.ZipFile(result.path) as archive:
        assert archive.read("updater/updater.log") == b"last line\n"
        assert "updater/self-update.log" not in archive.namelist()
        assert "logs/lin-k-lyrics.log" in archive.namelist()
        errors = archive.read("collection-errors.txt").decode()
        assert "updater/updater.log: 仅保留最后 16 B" in errors
        assert "updater/self-update.log: PermissionError" in errors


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
        line.strip()[2:].split(" (")[0]
        for line in report.splitlines()
        if line.startswith("  - ")
    }
    assert "native-crash.log" not in listed
    assert "startup-trace.log" not in listed
    assert "logs/lin-k-lyrics.log" in listed
    assert "logs/lin-k-lyrics.log (" in report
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


def test_empty_log_is_reported_instead_of_looking_healthy(
    tmp_path: Path, monkeypatch
) -> None:
    _fixture(tmp_path, monkeypatch)
    log_dir = bundle.get_active_log_dir()
    (log_dir / "lin-k-lyrics.log").write_bytes(b"")

    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")

    with zipfile.ZipFile(result.path) as archive:
        assert archive.getinfo("logs/lin-k-lyrics.log").file_size == 0
        report = archive.read("report.txt").decode("utf-8")
        errors = archive.read("collection-errors.txt").decode("utf-8")
    assert "logs/lin-k-lyrics.log: 空文件（0 B）" in errors
    assert "logs/lin-k-lyrics.log (0 B)" in report


def test_crash_log_rotations_are_bundled(tmp_path: Path, monkeypatch) -> None:
    log_dir, _settings = _fixture(tmp_path, monkeypatch)
    rotated = log_dir / "native-crash.log.1"
    rotated.write_text("previous session crash\n", encoding="utf-8")

    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")

    with zipfile.ZipFile(result.path) as archive:
        assert archive.read("native-crash.log.1") == rotated.read_bytes()
        report = archive.read("report.txt").decode("utf-8")
    assert "native-crash.log.1" in report


def test_native_timeout_stacks_are_redacted_only_in_bundle(tmp_path, monkeypatch):
    log_dir, _ = _fixture(tmp_path, monkeypatch)
    names = ("native-crash.log", "native-crash.log.1")
    raw = (
        f'Timeout (0:00:12)!\n  File "{Path.home() / "editor.py"}", line 32 in edit\n'
        "https://example.test/?token=never-share\n"
    )
    for name in names:
        (log_dir / name).write_text(raw, encoding="utf-8")

    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")

    with zipfile.ZipFile(result.path) as archive:
        for name in names:
            text = archive.read(name).decode("utf-8")
            assert "Timeout" in text and "editor.py" in text
            assert str(Path.home()) not in text and "never-share" not in text
            assert (log_dir / name).read_text(encoding="utf-8") == raw


def test_rotations_do_not_hide_missing_current_logs(tmp_path, monkeypatch):
    log_dir, _ = _fixture(tmp_path, monkeypatch)
    (log_dir / "lin-k-lyrics.log").unlink()
    (log_dir / "native-crash.log").rename(log_dir / "native-crash.log.1")
    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")
    assert any("logs/lin-k-lyrics.log: not present" in note for note in result.notes)
    assert any("native-crash.log: not present" in note for note in result.notes)
    with zipfile.ZipFile(result.path) as archive:
        assert archive.read("native-crash.log.1") == (log_dir / "native-crash.log.1").read_bytes()


def test_recent_errors_include_rotated_log(tmp_path: Path, monkeypatch) -> None:
    log_dir, _settings = _fixture(tmp_path, monkeypatch)
    current = log_dir / "lin-k-lyrics.log"
    previous = log_dir / "lin-k-lyrics.log.1"
    current.write_text(
        "2026-01-01 00:00:02.000 INFO     [s 1:MainThread] x: ok\n",
        encoding="utf-8",
    )
    previous.write_text(
        "2026-01-01 00:00:01.000 ERROR    [s 1:MainThread] x: previous boom\n",
        encoding="utf-8",
    )
    now = time.time()
    os.utime(current, (now, now))
    os.utime(previous, (now - 60, now - 60))

    result = bundle.create_diagnostics_bundle(destination=tmp_path / "out")

    with zipfile.ZipFile(result.path) as archive:
        report = archive.read("report.txt").decode("utf-8")
    assert "previous boom" in report


def _write_bundle_stub(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("report.txt", "stub")


def test_corrupt_bundle_is_discarded_before_pruning(
    tmp_path: Path, monkeypatch
) -> None:
    _fixture(tmp_path, monkeypatch)
    out = tmp_path / "out"
    out.mkdir()
    good = out / "LinK-Diagnostics-20260101-000000-aaaaaa.zip"
    _write_bundle_stub(good)
    bad = out / "LinK-Diagnostics-20260101-000001-bbbbbb.zip"
    bad.write_bytes(b"truncated")
    os.utime(good, (1, 1))
    os.utime(bad, (2, 2))
    monkeypatch.setattr(bundle, "MAX_KEPT_BUNDLES", 1)

    result = bundle.create_diagnostics_bundle(destination=out)

    names = {item.name for item in out.glob("LinK-Diagnostics-*.zip")}
    assert bad.name not in names
    assert good.name in names
    assert result.path.name in names
    assert not list(out.glob("*.tmp"))


def test_pruning_preserves_unreadable_archives(tmp_path, monkeypatch):
    path = tmp_path / "LinK-Diagnostics-locked.zip"
    _write_bundle_stub(path)
    original = Path.open

    def locked(item, *args, **kwargs):
        if item == path:
            raise PermissionError("busy")
        return original(item, *args, **kwargs)

    monkeypatch.setattr(Path, "open", locked)
    monkeypatch.setattr(bundle, "MAX_KEPT_BUNDLES", 0)
    bundle._prune_bundles(tmp_path)
    assert path.exists()


def test_custom_temp_root_matches_whole_directories(monkeypatch):
    monkeypatch.setattr(tempfile, "gettempdir", lambda: r"D:\T")
    assert bundle._sanitize_text(r"D:\T\log") == r"%TEMP%\log"
    assert bundle._sanitize_text(r"D:\Tools\log") == r"D:\Tools\log"


def test_temp_paths_are_sanitized() -> None:
    temporary = str(Path(tempfile.gettempdir()) / "krok.log")
    result = bundle._sanitize_text(temporary)
    assert result != temporary
    assert str(Path.home()) not in result
    if os.name != "nt":
        assert result.startswith("%TEMP%")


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
        _write_bundle_stub(old)
        os.utime(old, ns=(index * 10**9, index * 10**9))
    unrelated = out / "notes.zip"
    unrelated.write_bytes(b"mine")

    result = bundle.create_diagnostics_bundle(destination=out)

    bundles = sorted(path.name for path in out.glob("LinK-Diagnostics-*.zip"))
    assert len(bundles) == 3  # two kept + the new one
    assert result.path.name in bundles
    assert "LinK-Diagnostics-20260101-000000-aaaaaa.zip" not in bundles
    assert unrelated.read_bytes() == b"mine"
