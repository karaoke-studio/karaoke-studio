"""In-place installation of a verified v2 staging tree.

The updater replaces one file at a time with rename-first semantics.  There is
no attempt at an atomic multi-file transaction: every target is backed up
before it is overwritten and a best-effort rollback runs if a write fails.  The
expensive validation (hashes, runtime identity, disk space, writability) has
already happened before this module touches the installation directory.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .hashing import sha256_path
from .manifest import V2Manifest

LOCAL_V2_MANIFEST_FILENAME = ".installed_manifest_v2.json"
LEGACY_LOCAL_MANIFEST_FILENAME = ".installed_manifest.json"
_BACKUP_SUFFIX = ".bak"
_OLD_SUFFIX = ".old"


class InstallError(OSError):
    """The installation tree could not be replaced."""


@dataclass
class _Backup:
    original: Path
    backup: Path
    existed: bool
    is_dir: bool


def _retry(func, *, attempts: int = 8, interval: float = 0.35):
    last: OSError | None = None
    for index in range(attempts):
        try:
            return func()
        except PermissionError as exc:
            last = exc
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32):
                raise
            last = exc
        if index + 1 < attempts:
            time.sleep(interval)
    if last is not None:
        raise last
    raise InstallError("文件操作失败")


def _remove_path(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        if path.is_symlink() or path.exists():
            _retry(path.unlink)
    elif path.exists():
        _retry(lambda: shutil.rmtree(str(path), ignore_errors=False))


def preflight_targets(app_dir: Path, manifest: V2Manifest, changed: set[str]) -> None:
    """Fail before any mutation if the install directory is not writable."""
    if not app_dir.is_dir():
        raise InstallError(f"安装目录不存在：{app_dir}")
    probe = app_dir / ".krok-v2-write-probe"
    try:
        probe.write_bytes(b"")
    except OSError as exc:
        raise InstallError(f"安装目录不可写：{app_dir}（{exc}）") from exc
    finally:
        try:
            probe.unlink()
        except OSError:
            pass
    # Opening an existing file for writing proves it is not held by the old
    # process; O_WRONLY without O_TRUNC does not modify content.
    for rel in sorted(changed):
        target = app_dir / rel
        if not target.exists() or target.is_symlink():
            continue
        try:
            fd = os.open(target, os.O_WRONLY)
        except OSError as exc:
            raise InstallError(f"目标文件被占用或不可写：{rel}（{exc}）") from exc
        else:
            os.close(fd)


def _backup_target(path: Path, *, use_old: bool) -> _Backup:
    existed = path.exists() or path.is_symlink()
    backup = path.with_name(path.name + (_OLD_SUFFIX if use_old else _BACKUP_SUFFIX))
    if backup.exists() or backup.is_symlink():
        _remove_path(backup)
    is_dir = existed and path.is_dir() and not path.is_symlink()
    if existed:
        _retry(lambda: os.rename(str(path), str(backup)))
    return _Backup(path, backup, existed, is_dir)


def _restore(backup: _Backup) -> None:
    try:
        if backup.original.exists() or backup.original.is_symlink():
            _remove_path(backup.original)
        if backup.existed and (backup.backup.exists() or backup.backup.is_symlink()):
            _retry(lambda: os.rename(str(backup.backup), str(backup.original)))
    except OSError:
        pass


def install_staged(
    app_dir: Path,
    stage_dir: Path,
    manifest: V2Manifest,
    *,
    changed: list[str],
    removed: list[str],
    log,
) -> None:
    """Replace staged files in ``app_dir`` and remove obsolete paths."""
    preflight_targets(app_dir, manifest, set(changed))
    backups: list[_Backup] = []
    try:
        for rel in sorted(changed):
            info = manifest.file(rel)
            source = stage_dir / rel
            if not (source.exists() or source.is_symlink()):
                raise InstallError(f"暂存文件缺失：{rel}")
            target = app_dir / rel
            use_old = rel.casefold() == manifest.updater_path.casefold()
            backup = _backup_target(target, use_old=use_old)
            backups.append(backup)
            target.parent.mkdir(parents=True, exist_ok=True)
            if info.symlink is not None:
                if os.name == "nt":
                    raise InstallError("Windows 更新包不能包含符号链接")
                _retry(lambda: os.symlink(info.symlink, target))
            else:
                _retry(lambda: shutil.copy2(str(source), str(target)))
                if info.mode is not None and os.name != "nt":
                    _retry(lambda: os.chmod(target, stat.S_IMODE(info.mode)))
            log.info("[v2] 已替换 %s", rel)
        for rel in removed:
            target = app_dir / rel
            if not (target.exists() or target.is_symlink()):
                continue
            backup = _backup_target(target, use_old=False)
            backups.append(backup)
            log.info("[v2] 已移除旧文件 %s", rel)
    except Exception as exc:  # noqa: BLE001
        log.error("[v2] 安装失败，开始回滚：%s", exc)
        for backup in reversed(backups):
            _restore(backup)
        raise

    for backup in backups:
        try:
            if backup.backup.exists() or backup.backup.is_symlink():
                _remove_path(backup.backup)
        except OSError as exc:
            log.warning("[v2] 清理备份失败（不影响本次更新）：%s（%s）", backup.backup, exc)


def local_v2_manifest_path(app_dir: Path, internal_name: str = "_internal") -> Path:
    return app_dir / internal_name / LOCAL_V2_MANIFEST_FILENAME


def read_local_v2_manifest(app_dir: Path, internal_name: str = "_internal") -> dict[str, Any] | None:
    path = local_v2_manifest_path(app_dir, internal_name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def local_runtime_set(local: dict[str, Any] | None) -> set[str] | None:
    if not local or not isinstance(local.get("runtime_files"), list):
        return None
    return {str(item) for item in local["runtime_files"]}


def write_local_manifests(
    app_dir: Path,
    manifest: V2Manifest,
    *,
    internal_name: str = "_internal",
    log=None,
) -> None:
    internal = app_dir / internal_name
    internal.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": 2,
        "version": manifest.version,
        "tag": manifest.tag,
        "files": {path: info.as_dict() for path, info in sorted(manifest.files.items())},
        "runtime_files": list(manifest.runtime_files),
        "chain": [entry.as_dict() for entry in manifest.chain],
        "installed_at": int(time.time()),
    }
    local_path = internal / LOCAL_V2_MANIFEST_FILENAME
    temporary = local_path.with_name(local_path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, local_path)

    # Keep the legacy updater's state recognisable.  When the release still
    # publishes the schema-1 manifest, copy its real app/runtime hashes so the
    # next handoff can skip the Updater self-update app-part download.  The
    # fallback fake "v2" part prevents the old part diff from re-downloading
    # parts after a successful v2 update on platforms without a legacy manifest.
    if manifest.legacy_parts:
        legacy_parts = {
            part_id: {
                "sha256": str(info.get("sha256") or ""),
                "asset": str(info.get("asset") or ""),
                "targets": list(info.get("targets") or []),
            }
            for part_id, info in manifest.legacy_parts.items()
            if isinstance(info, dict)
        }
    else:
        legacy_parts = {
            "v2": {
                "sha256": _manifest_file_sha(manifest.raw),
                "asset": manifest.full.asset.replace(".zip", "-v2.json")
                if manifest.full.asset.endswith(".zip") else "v2.json",
                "targets": [],
            }
        }
    legacy = {
        "version": manifest.version,
        "schema": 1,
        "parts": legacy_parts,
        "installed_at": int(time.time()),
    }
    legacy_path = internal / LEGACY_LOCAL_MANIFEST_FILENAME
    legacy_temporary = legacy_path.with_name(legacy_path.name + ".tmp")
    legacy_temporary.write_text(json.dumps(legacy, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(legacy_temporary, legacy_path)
    if log is not None:
        log.info("[v2] 已写入本地清单：%s", local_path)


def _manifest_file_sha(raw: bytes) -> str:
    import hashlib

    return hashlib.sha256(raw).hexdigest().lower()


def read_legacy_local_manifest(app_dir: Path, internal_name: str = "_internal") -> dict[str, Any] | None:
    path = app_dir / internal_name / LEGACY_LOCAL_MANIFEST_FILENAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def runtime_matches(manifest: V2Manifest, local: dict[str, Any] | None, app_dir: Path) -> tuple[bool, str]:
    """Return whether the local runtime part may be reused for a delta update."""
    target_runtime = manifest.runtime_set()
    if not target_runtime:
        return True, ""
    # The v2 manifest's file table is built from the released full ZIP, while
    # the runtime part may be reused from an older build.  The authoritative
    # reuse decision is the legacy runtime part hash that the client actually
    # installed; comparing full-ZIP runtime files here would reject the normal
    # "reuse runtime zip" release cadence.
    target_part = (manifest.legacy_parts or {}).get("runtime") or {}
    target_part_sha = str(target_part.get("sha256") or "").lower() if isinstance(target_part, dict) else ""
    legacy = read_legacy_local_manifest(app_dir)
    local_part = ((legacy or {}).get("parts") or {}).get("runtime") or {}
    local_part_sha = str(local_part.get("sha256") or "").lower() if isinstance(local_part, dict) else ""
    if target_part_sha:
        if not local_part_sha:
            return False, "本地缺少 runtime part 指纹，无法确认 runtime 未变化"
        if local_part_sha != target_part_sha:
            return False, "本地 runtime part 与目标发布不同"
        return True, ""
    # Platforms/releases without a legacy part manifest fall back to per-file
    # hashes from the released full ZIP.
    local_set = local_runtime_set(local)
    if local_set is not None and local_set != target_runtime:
        return False, "本地 runtime 文件集合与目标清单不同"
    files = manifest.files
    for rel in target_runtime:
        target = app_dir / rel
        if not (target.exists() or target.is_symlink()):
            return False, f"本地缺少 runtime 文件：{rel}"
        actual, _size, symlink = sha256_path(target)
        expected = files[rel]
        if symlink != expected.symlink:
            return False, f"runtime 文件类型变化：{rel}"
        if actual != expected.sha256:
            return False, f"runtime 文件已变化：{rel}"
    return True, ""


__all__ = [
    "LOCAL_V2_MANIFEST_FILENAME",
    "InstallError",
    "preflight_targets",
    "install_staged",
    "local_v2_manifest_path",
    "read_local_v2_manifest",
    "read_legacy_local_manifest",
    "local_runtime_set",
    "write_local_manifests",
    "runtime_matches",
]
