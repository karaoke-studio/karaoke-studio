"""一键诊断包：把排障需要的文件和信息打成一个 zip。

设计口径：

* 收集主日志、native 崩溃日志、卡死快照、启动面包屑、系统信息、脱敏后的设置、
  报告与错误清单。独立更新器的日志存在时，脱敏后一起收集。
* 每个收集动作单独 try/except。某个文件读不到、GPU 查询超时、设置解析失败，
  都只写进 ``collection-errors.txt``，不中断其余打包。
* 不打包工程内容、Cookie、令牌或完整设置命名空间。``system.json``、``settings.json``、
  ``report.txt`` 与 ``collection-errors.txt`` 里的本机路径统一替换为
  ``%USERPROFILE%`` / ``%APPDATA%`` 之类的占位符；主程序日志按原文保留
  （写日志时已做凭据脱敏），排障时需要它的原始上下文。
"""

from __future__ import annotations

import io
import json
import locale
import os
import platform
import re
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from krok_helper.app_paths import get_settings_path
from krok_helper.config import APP_VERSION
from krok_helper.environment_info import total_memory_bytes
from krok_helper.log_retention import prune_oldest
from krok_helper.logging_config import (
    _redact_sensitive_text,
    get_active_log_dir,
    get_session_id,
    redact_local_paths,
)
from krok_helper.startup_trace import trace_path
from krok_helper.updater.installer import TMP_DIR_NAME as UPDATER_TMP_DIR_NAME
from krok_helper.updater_app.diagnostics import redact_text as redact_updater_text

__all__ = ["BundleResult", "collect_system_info", "create_diagnostics_bundle"]

LOG_TAIL_BYTES = 2 * 1024 * 1024
MAX_HANG_FILES = 10
MAX_UPDATER_HISTORY = 3
MAX_RECENT_ERRORS = 20
#: 生成新包前，诊断目录里最多保留的旧包数；每个包可达十几 MiB。
MAX_KEPT_BUNDLES = 4

# 设置里只带诊断需要、且不含凭据或工程内容的字段。目录类字段统一做路径脱敏。
_SAFE_SETTING_KEYS = (
    "ui_language",
    "ui_theme",
    "ui_font_family",
    "output_name_mode",
    "align_target",
    "align_encode_mode",
    "align_export_use_video_audio",
    "align_output_resolution",
    "align_output_frame_rate",
    "align_video_format",
    "align_video_quality",
    "align_hardware_encoder",
    "align_pad_color",
    "align_output_dir_mode",
    "lyrics_source_ids",
    "lyrics_preview_mode",
    "lyrics_language",
    "lyrics_strip_intro_lines",
    "video_download_source",
    "video_download_concurrent_count",
    "video_download_timeout",
    "video_download_retry_count",
    "video_download_merge_video_audio",
    "video_download_download_thumbnail",
    "video_download_download_subtitle",
    "video_download_save_dir",
    "show_bilibili_publish",
    "workflow_compact",
    "ffmpeg_dir",
    "align_output_custom_dir",
    "window_geometry",
    "window_maximized",
    "window_fullscreen",
)

# 字幕渲染的本机导出/预览偏好（``subtitle_render.output``）。渲染问题最需要
# GPU 开关、编码器与格式这几项；目录与文件名模板不带。
_SAFE_SUBTITLE_OUTPUT_KEYS = (
    "gpu_preview_enabled",
    "gpu_preview_default_version",
    "gpu_export_enabled",
    "gpu_export_default_version",
    "preview_quality",
    "encoder_mode",
    "codec",
    "preset",
    "crf",
    "bitrate_mbps",
    "encoding_parallelism",
    "rgb_composite",
    "low_priority_export",
    "output_format",
)


@dataclass
class BundleResult:
    path: Path
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _sanitize_text(text: str) -> str:
    return redact_local_paths(text)


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        return _sanitize_text(value)
    if isinstance(value, list):
        return [_sanitize_value(item) for item in value[:50]]
    if isinstance(value, dict):
        return {
            str(key): _sanitize_value(item)
            for key, item in list(value.items())[:50]
        }
    return value


def _qt_versions() -> dict[str, str] | None:
    from PyQt6.QtCore import PYQT_VERSION_STR, QT_VERSION_STR

    return {"qt": QT_VERSION_STR, "pyqt": PYQT_VERSION_STR}


def _gpu_adapters() -> list[dict[str, Any]] | None:
    """Return display adapters on Windows; other platforms have no cheap query."""

    if os.name != "nt":
        return None
    command = (
        "$OutputEncoding=[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "Get-CimInstance Win32_VideoController | "
        "Select-Object Name,DriverVersion,Status | ConvertTo-Json -Compress"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip().splitlines()
        raise RuntimeError(
            f"powershell exited {completed.returncode}"
            + (f": {detail[0][:200]}" if detail else "")
        )
    raw = json.loads(completed.stdout or "[]")
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list):
        return raw
    raise ValueError(f"unexpected GPU payload: {type(raw).__name__}")


def _safe(errors: list[str], label: str, func: Callable[[], Any], default: Any) -> Any:
    try:
        return func()
    except Exception as exc:  # noqa: BLE001 - diagnostics must never abort collection
        errors.append(f"{label}: {type(exc).__name__}: {exc}")
        return default


def collect_system_info(
    errors: list[str], *, screen: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Collect cheap, machine-readable environment data; never raise."""

    info: dict[str, Any] = {
        "app": {
            "version": APP_VERSION,
            "session": get_session_id(),
            "pid": os.getpid(),
            "frozen": bool(getattr(sys, "frozen", False)),
            "executable": sys.executable,
            "cwd": str(Path.cwd()),
            "log_dir": str(get_active_log_dir()),
            "settings_path": _safe(
                errors, "system.settings_path", lambda: str(get_settings_path()), ""
            ),
        },
        "os": {
            "platform": platform.platform(),
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "locale": _safe(errors, "system.locale", locale.getlocale, None),
        },
        "python": {
            "version": sys.version,
            "implementation": platform.python_implementation(),
        },
        "qt": _safe(errors, "system.qt", _qt_versions, None),
        "cpu_count": os.cpu_count(),
        "memory_bytes": total_memory_bytes(),
        "display": screen,
        "gpu": _safe(errors, "system.gpu", _gpu_adapters, None),
    }
    return info


def collect_settings(errors: list[str]) -> dict[str, Any]:
    """Read only the allow-listed settings keys, with path placeholders."""

    path = get_settings_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        errors.append(f"settings: not found: {path}")
        return {}
    except Exception as exc:  # noqa: BLE001
        errors.append(f"settings: {type(exc).__name__}: {exc}")
        return {}
    if not isinstance(raw, dict):
        errors.append(f"settings: unexpected payload: {type(raw).__name__}")
        return {}
    settings = {
        key: _sanitize_value(raw[key])
        for key in _SAFE_SETTING_KEYS
        if key in raw
    }
    subtitle = raw.get("subtitle_render")
    output = subtitle.get("output") if isinstance(subtitle, dict) else None
    if isinstance(output, dict):
        settings["subtitle_render.output"] = {
            key: _sanitize_value(output[key])
            for key in _SAFE_SUBTITLE_OUTPUT_KEYS
            if key in output
        }
    return settings


def _read_tail_bytes(path: Path, limit: int | None) -> tuple[bytes, bool]:
    """Read the whole file, or its last ``limit`` bytes; report truncation.

    ``_add_file`` and the recent-error report share this: when they each had
    their own seek logic, the <limit branch in one of them read from EOF and
    produced empty zip entries.
    """

    if limit is None:
        return path.read_bytes(), False
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        if size > limit:
            handle.seek(size - limit)
            return handle.read(), True
        handle.seek(0)
        return handle.read(), False


def _log_paths_by_recency() -> list[Path]:
    """Current main log first, then its rotations newest to oldest."""

    try:
        files = list(get_active_log_dir().glob("lin-k-lyrics.log*"))
    except OSError:
        return []

    def modified(item: Path) -> int:
        try:
            return item.stat().st_mtime_ns
        except OSError:
            return 0

    return sorted(files, key=modified, reverse=True)


def _recent_error_lines(errors: list[str]) -> list[str]:
    hits: list[str] = []
    for path in _log_paths_by_recency():
        try:
            data, _truncated = _read_tail_bytes(path, LOG_TAIL_BYTES)
        except FileNotFoundError:
            continue
        except Exception as exc:  # noqa: BLE001
            errors.append(
                f"report.recent_errors: {path.name}: {type(exc).__name__}: {exc}"
            )
            continue
        text = data.decode("utf-8", errors="replace")
        for line in reversed(text.splitlines()):
            if " ERROR " in line or " CRITICAL " in line:
                hits.append(line)
                if len(hits) >= MAX_RECENT_ERRORS:
                    break
        if len(hits) >= MAX_RECENT_ERRORS:
            break
    hits.reverse()
    return hits


def _build_report(
    session: str,
    errors: list[str],
    notes: list[str],
    included: list[tuple[str, int]],
    text_names: list[str],
    recent_errors: list[str],
) -> str:
    lines = [
        "Lin-K Lyrics 诊断包",
        f"生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"session: {session}",
        f"版本: {APP_VERSION}",
        f"进程: pid={os.getpid()}",
        f"系统: {platform.platform()}",
        f"Python: {platform.python_version()}",
        f"日志目录: {get_active_log_dir()}",
        "",
        "包含文件:",
        *[f"  - {name} ({_format_bytes(size)})" for name, size in included],
        *[f"  - {name}" for name in text_names],
        "",
        f"收集错误: {len(errors)} 条（详见 collection-errors.txt）",
        f"补充说明: {len(notes)} 条（缺失文件/截断/空文件）",
    ]
    if recent_errors:
        lines += ["", f"最近错误（最多 {MAX_RECENT_ERRORS} 条，含轮转日志）:"]
        lines += [f"  {line}" for line in recent_errors]
    return "\n".join(lines) + "\n"


def _add_text(
    archive: zipfile.ZipFile, errors: list[str], arcname: str, text: str
) -> int | None:
    """Add ``text`` as ``arcname``; return the byte count or ``None`` on failure."""

    try:
        payload = text.encode("utf-8")
        archive.writestr(arcname, payload)
        return len(payload)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{arcname}: {type(exc).__name__}: {exc}")
        return None


def _format_bytes(value: int) -> str:
    if value >= 1024 * 1024:
        return f"{value / (1024 * 1024):g} MiB"
    if value >= 1024:
        return f"{value / 1024:g} KiB"
    return f"{value} B"


def _add_file(
    archive: zipfile.ZipFile,
    errors: list[str],
    notes: list[str],
    arcname: str,
    source: Path,
    *,
    tail: int | None = None,
    sanitize: Callable[[str], str] | None = None,
) -> int | None:
    """Add ``source`` as ``arcname``; return the bundled byte count or ``None``."""
    try:
        if not source.is_file():
            notes.append(f"{arcname}: not present: {source}")
            return None
        data, truncated = _read_tail_bytes(source, tail)
        if truncated:
            notes.append(f"{arcname}: 仅保留最后 {_format_bytes(tail)}")
        elif not data:
            # A 0-byte entry must never look like a healthy file: the earlier
            # <limit bug shipped empty logs while the report claimed success.
            notes.append(f"{arcname}: 空文件（0 B）")
        if sanitize is not None:
            # 截断处可能只剩凭据的后半段，缺少识别它所需的字段名。
            if truncated:
                data = data.partition(b"\n")[2]
            data = sanitize(data.decode("utf-8", errors="replace")).encode("utf-8")
        archive.writestr(arcname, data)
        return len(data)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{arcname}: {type(exc).__name__}: {exc}")
        return None


def _sanitize_native_log(text: str) -> str:
    # faulthandler writes timeout and crash traces directly to the descriptor.
    return _redact_sensitive_text(redact_local_paths(text))


def _sanitize_updater_log(text: str) -> str:
    # 独立更新器的 FileHandler 不经过主程序的 _SafeFormatter。
    text = re.sub(r"(?i)((?:https?|socks[45]h?)://)[^/\s]+@", r"\1<redacted>@", text)
    return _redact_sensitive_text(redact_updater_text(redact_local_paths(text)))


def _add_updater_logs(
    archive: zipfile.ZipFile,
    errors: list[str],
    notes: list[str],
    included: list[tuple[str, int]],
) -> None:
    """Collect only known logs. A fresh install may have no updater work tree."""
    root = Path(tempfile.gettempdir()) / UPDATER_TMP_DIR_NAME

    def eligible(path: Path) -> bool:
        # Temporary directories can be shared across accounts on Linux.
        try:
            info = path.lstat()
        except FileNotFoundError:
            return False
        if os.name == "nt":
            return not (info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return not stat.S_ISLNK(info.st_mode) and info.st_uid == os.getuid()

    def add(path: Path) -> None:
        arcname = "updater/" + path.relative_to(root).as_posix()
        if not _safe(errors, arcname, lambda: eligible(path), False):
            return
        size = _add_file(
            archive, errors, notes, arcname, path,
            tail=LOG_TAIL_BYTES,
            sanitize=_sanitize_updater_log,
        )
        if size is not None:
            included.append((arcname, size))

    if not eligible(root):
        return
    for name in ("updater.log", "self-update.log", "self-update.log.1"):
        add(root / name)
    history = root / "log-history"
    if eligible(history):
        # The archive name embeds the rotation timestamp down to microseconds.
        attempts = sorted(
            path
            for path in history.glob("updater-*.log")
            if re.fullmatch(r"updater-\d{8}-\d{6}-\d{6}-pid\d+\.log", path.name)
        )
        for path in attempts[-MAX_UPDATER_HISTORY:]:
            add(path)


def _prune_bundles(destination: Path) -> None:
    """Keep unreadable files out of both corruption checks and age pruning."""
    verified = []
    for item in destination.glob("LinK-Diagnostics-*.zip"):
        try:
            if not item.is_file() or item.is_symlink():
                continue
            # is_zipfile(path) swallows I/O errors. Read the tail ourselves
            # (end records plus the maximum 65535-byte ZIP comment).
            tail, _ = _read_tail_bytes(item, 68 * 1024)
            if zipfile.is_zipfile(io.BytesIO(tail)):
                verified.append(item)
            else:
                item.unlink()
        except OSError:
            continue
    prune_oldest(verified, keep=MAX_KEPT_BUNDLES)


def _create_zip(
    destination: Path,
    session: str,
    errors: list[str],
    notes: list[str],
    screen: dict[str, Any] | None,
) -> Path:
    # The session id already carries the start timestamp; only add a counter when
    # the same run writes a second bundle.
    _prune_bundles(destination)
    base_name = f"LinK-Diagnostics-{session}"
    path = destination / f"{base_name}.zip"
    suffix = 2
    while path.exists():
        path = destination / f"{base_name}-{suffix}.zip"
        suffix += 1
    log_dir = get_active_log_dir()
    # Always check the current logs, even when only rotations are present.
    log_files = [log_dir / "lin-k-lyrics.log", *sorted(log_dir.glob("lin-k-lyrics.log.*"))]
    crash_files = [log_dir / "native-crash.log", *sorted(log_dir.glob("native-crash.log.*"))]
    hang_files = sorted(log_dir.glob("hang-*.log"))[-MAX_HANG_FILES:]
    sources: list[tuple[str, Path, int | None]] = [
        (f"logs/{item.name}", item, LOG_TAIL_BYTES) for item in log_files
    ]
    # Crash-log rotations matter: the crash that ended the previous session is
    # usually in ``native-crash.log.1`` after the next start rotates it.
    sources += [(item.name, item, LOG_TAIL_BYTES) for item in crash_files]
    sources += [(f"hang/{item.name}", item, None) for item in hang_files]
    trace = _safe(errors, "startup-trace.log", trace_path, None)
    if trace is not None:
        sources.append(("startup-trace.log", Path(trace), None))

    # Write next to the target and swap in at the end: a crash or a full disk
    # must not leave a truncated ``.zip`` that looks like the newest bundle.
    temporary = path.with_name(path.name + ".tmp")
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            # 「包含文件」只列真正写进 zip 的条目，并带上字节数——0 字节的
            # 日志如果出现，必须在 report.txt 里一眼能看到。
            included: list[tuple[str, int]] = []
            for arcname, source, tail in sources:
                size = _add_file(
                    archive, errors, notes, arcname, source, tail=tail,
                    sanitize=_sanitize_native_log if source in crash_files else None,
                )
                if size is not None:
                    included.append((arcname, size))
            _safe(
                errors,
                "updater",
                lambda: _add_updater_logs(archive, errors, notes, included),
                None,
            )

            system = _safe(
                errors,
                "system",
                lambda: collect_system_info(errors, screen=screen),
                {},
            )
            settings = _safe(errors, "settings", lambda: collect_settings(errors), {})
            text_names: list[str] = []
            if (
                _add_text(
                    archive,
                    errors,
                    "system.json",
                    json.dumps(_sanitize_value(system), ensure_ascii=False, indent=2),
                )
                is not None
            ):
                text_names.append("system.json")
            if (
                _add_text(
                    archive,
                    errors,
                    "settings.json",
                    json.dumps(_sanitize_value(settings), ensure_ascii=False, indent=2),
                )
                is not None
            ):
                text_names.append("settings.json")
            report = _build_report(
                session,
                errors,
                notes,
                included,
                [*text_names, "report.txt", "collection-errors.txt"],
                _recent_error_lines(errors),
            )
            _add_text(archive, errors, "report.txt", _sanitize_text(report))
            error_text = "\n".join(errors) or "none"
            if notes:
                error_text += "\n\n--- notes ---\n" + "\n".join(notes)
            _add_text(
                archive,
                errors,
                "collection-errors.txt",
                _sanitize_text(error_text),
            )
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
    return path


def create_diagnostics_bundle(
    *,
    screen: dict[str, Any] | None = None,
    destination: Path | str | None = None,
) -> BundleResult:
    """Create a diagnostic zip; individual collection failures never abort it."""

    session = get_session_id()
    errors: list[str] = []
    notes: list[str] = []
    log_dir = get_active_log_dir()
    out_dir = Path(destination) if destination is not None else log_dir / "diagnostics"
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        errors.append(f"destination: {type(exc).__name__}: {exc}")
        out_dir = Path(tempfile.gettempdir()) / "LinKLyrics" / "diagnostics"
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as fallback_exc:
            raise RuntimeError(
                f"无法创建诊断包目录: {exc}; 临时目录也不可用: {fallback_exc}"
            ) from fallback_exc

    path = _create_zip(out_dir, session, errors, notes, screen)
    return BundleResult(path=path, errors=errors, notes=notes)
