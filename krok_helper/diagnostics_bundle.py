"""一键诊断包：把排障需要的文件和信息打成一个 zip。

设计口径：

* 只收集必选项：主日志、native 崩溃日志、卡死快照、启动面包屑、系统信息、
  脱敏后的设置、报告与错误清单。
* 每个收集动作单独 try/except。某个文件读不到、GPU 查询超时、设置解析失败，
  都只写进 ``collection-errors.txt``，不中断其余打包。
* 不打包工程内容、Cookie、令牌或完整设置命名空间。``system.json``、``settings.json``、
  ``report.txt`` 与 ``collection-errors.txt`` 里的本机路径统一替换为
  ``%USERPROFILE%`` / ``%APPDATA%`` 之类的占位符；日志文件本身按原文保留
  （写日志时已做凭据脱敏），排障时需要它的原始上下文。
"""

from __future__ import annotations

import json
import locale
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from krok_helper.app_paths import get_settings_path
from krok_helper.config import APP_VERSION
from krok_helper.environment_info import total_memory_bytes
from krok_helper.log_retention import prune_oldest
from krok_helper.logging_config import get_active_log_dir, get_session_id
from krok_helper.startup_trace import trace_path

__all__ = ["BundleResult", "collect_system_info", "create_diagnostics_bundle"]

LOG_TAIL_BYTES = 2 * 1024 * 1024
MAX_HANG_FILES = 10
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
    for value, token in (
        (os.environ.get("LOCALAPPDATA", ""), "%LOCALAPPDATA%"),
        (os.environ.get("APPDATA", ""), "%APPDATA%"),
        (str(Path.home()), "%USERPROFILE%" if os.name == "nt" else "%HOME%"),
        (tempfile.gettempdir(), "%TEMP%"),
    ):
        if value:
            text = text.replace(value, token)
    # Paths under another account (e.g. %USERPROFILE% of the reporter) should
    # not leak the account name either. Both separators are accepted because
    # user-typed directories and Qt may store forward slashes.
    text = re.sub(r"(?i)[A-Z]:[\\/]+Users[\\/]+[^\\/\s]+", "%USERPROFILE%", text)
    text = re.sub(r"(?i)/home/[^/\s]+", "%HOME%", text)
    return text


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


def _read_tail(path: Path, limit: int) -> bytes:
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        if size > limit:
            handle.seek(size - limit)
        else:
            handle.seek(0)
        return handle.read()


def _recent_error_lines(errors: list[str]) -> list[str]:
    path = get_active_log_dir() / "lin-k-lyrics.log"
    try:
        text = _read_tail(path, LOG_TAIL_BYTES).decode("utf-8", errors="replace")
    except FileNotFoundError:
        return []
    except Exception as exc:  # noqa: BLE001
        errors.append(f"report.recent_errors: {type(exc).__name__}: {exc}")
        return []
    hits = [
        line
        for line in text.splitlines()
        if " ERROR " in line or " CRITICAL " in line
    ]
    return hits[-MAX_RECENT_ERRORS:]


def _build_report(
    session: str,
    system: dict[str, Any],
    errors: list[str],
    notes: list[str],
    included: list[str],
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
        *[f"  - {item}" for item in included],
        "",
        f"收集错误: {len(errors)} 条（详见 collection-errors.txt）",
        f"补充说明: {len(notes)} 条（缺失文件/截断）",
    ]
    if recent_errors:
        lines += ["", "最近错误（最多 20 条）:"]
        lines += [f"  {line}" for line in recent_errors]
    return "\n".join(lines) + "\n"


def _add_text(
    archive: zipfile.ZipFile, errors: list[str], arcname: str, text: str
) -> None:
    try:
        archive.writestr(arcname, text)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{arcname}: {type(exc).__name__}: {exc}")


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
) -> bool:
    """Add ``source`` as ``arcname``; return whether it ended up in the zip."""
    try:
        if not source.is_file():
            notes.append(f"{arcname}: not present: {source}")
            return False
        with source.open("rb") as handle:
            if tail is not None:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                if size > tail:
                    handle.seek(size - tail)
                    notes.append(f"{arcname}: 仅保留最后 {_format_bytes(tail)}")
                else:
                    # 文件本身没超过上限时必须回到开头，否则 read() 从 EOF
                    # 读起，包里会得到一个 0 字节的“空日志”。
                    handle.seek(0)
            archive.writestr(arcname, handle.read())
        return True
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{arcname}: {type(exc).__name__}: {exc}")
        return False


def _create_zip(
    destination: Path,
    session: str,
    errors: list[str],
    notes: list[str],
    screen: dict[str, Any] | None,
) -> Path:
    # The session id already carries the start timestamp; only add a counter when
    # the same run writes a second bundle.
    prune_oldest(destination.glob("LinK-Diagnostics-*.zip"), keep=MAX_KEPT_BUNDLES)
    base_name = f"LinK-Diagnostics-{session}"
    path = destination / f"{base_name}.zip"
    suffix = 2
    while path.exists():
        path = destination / f"{base_name}-{suffix}.zip"
        suffix += 1
    log_dir = get_active_log_dir()
    log_files = sorted(log_dir.glob("lin-k-lyrics.log*"))
    hang_files = sorted(log_dir.glob("hang-*.log"))[-MAX_HANG_FILES:]
    sources: list[tuple[str, Path, int | None]] = [
        (f"logs/{item.name}", item, LOG_TAIL_BYTES) for item in log_files
    ]
    sources.append(("native-crash.log", log_dir / "native-crash.log", LOG_TAIL_BYTES))
    sources += [(f"hang/{item.name}", item, None) for item in hang_files]
    trace = _safe(errors, "startup-trace.log", trace_path, None)
    if trace is not None:
        sources.append(("startup-trace.log", Path(trace), None))

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        # 「包含文件」只列真正写进 zip 的条目；缺失或读失败的已进 notes/errors。
        included = [
            arcname
            for arcname, source, tail in sources
            if _add_file(archive, errors, notes, arcname, source, tail=tail)
        ]
        included += ["system.json", "settings.json", "report.txt", "collection-errors.txt"]

        system = _safe(
            errors,
            "system",
            lambda: collect_system_info(errors, screen=screen),
            {},
        )
        settings = _safe(errors, "settings", lambda: collect_settings(errors), {})
        _add_text(
            archive,
            errors,
            "system.json",
            json.dumps(_sanitize_value(system), ensure_ascii=False, indent=2),
        )
        _add_text(
            archive,
            errors,
            "settings.json",
            json.dumps(_sanitize_value(settings), ensure_ascii=False, indent=2),
        )
        report = _build_report(
            session, system, errors, notes, included, _recent_error_lines(errors)
        )
        _add_text(archive, errors, "report.txt", _sanitize_text(report))
        error_text = "\n".join(errors) or "none"
        if notes:
            error_text += "\n\n--- notes ---\n" + "\n".join(notes)
        _add_text(archive, errors, "collection-errors.txt", _sanitize_text(error_text))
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
