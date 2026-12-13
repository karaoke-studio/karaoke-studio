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

from .files import atomic_write
from .hashing import sha256_bytes
from .manifest import ManifestError, V2Manifest, safe_relative_path

LOCAL_V2_MANIFEST_FILENAME = ".installed_manifest_v2.json"
LEGACY_LOCAL_MANIFEST_FILENAME = ".installed_manifest.json"
_BACKUP_SUFFIX = ".bak"
_OLD_SUFFIX = ".old"


class InstallError(OSError):
    """The installation tree could not be replaced."""


class TargetAccessError(InstallError):
    """Opening one existing Windows target for writing was denied."""

    def __init__(self, path: Path, cause: OSError):
        super().__init__(str(cause))
        self.path = path


def probe_target(path: Path) -> None:
    # No O_TRUNC: checking the mapped executable must never change its contents.
    fd = os.open(path, os.O_WRONLY)
    os.close(fd)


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


def preflight_targets(app_dir: Path, changed: set[str]) -> None:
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
    for rel in sorted(changed):
        target = app_dir / rel
        if not target.exists() or target.is_symlink():
            continue
        try:
            probe_target(target)
        except OSError as exc:
            if os.name == "nt" and (
                isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (5, 32, 33)
            ):
                raise TargetAccessError(target, exc) from exc
            raise InstallError(f"目标文件被占用或不可写：{rel}（{exc}）") from exc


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
    for rel in (*changed, *removed):
        try:
            safe_relative_path(rel)
        except ManifestError as exc:
            raise InstallError(f"拒绝安装目录外的路径：{rel!r}（{exc}）") from exc
    preflight_targets(app_dir, set(changed))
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

    _prune_emptied_dirs(app_dir, removed, log)


def _prune_emptied_dirs(app_dir: Path, removed: list[str], log) -> None:
    """Remove directories that the deleted files left empty.

    An empty package directory is still importable as a namespace package:
    5.0.0.2 → 5.0.1 deleted ``backports/zstd/_zstd*.pyd`` but kept the empty
    ``backports/zstd``, so urllib3's ``from backports import zstd`` succeeded
    and ``zstd.ZstdError`` crashed the app at startup.  Only directories
    emptied by this update are touched, never ``app_dir`` itself.
    """
    root = os.path.normcase(os.path.abspath(app_dir))
    candidates: set[Path] = set()
    for rel in removed:
        parent = (app_dir / rel).parent
        while os.path.normcase(os.path.abspath(parent)) != root:
            candidates.add(parent)
            parent = parent.parent
    # Deepest first, so a parent is only tried after its children are gone.
    for directory in sorted(candidates, key=lambda path: len(path.parts), reverse=True):
        if directory.is_symlink() or not directory.is_dir():
            continue
        try:
            if any(directory.iterdir()):
                continue
            directory.rmdir()
        except OSError as exc:
            log.warning("[v2] 清理空目录失败（不影响本次更新）：%s（%s）", directory, exc)
            continue
        log.info("[v2] 已移除空目录 %s", directory.relative_to(app_dir).as_posix())


def local_v2_manifest_path(app_dir: Path, internal_name: str = "_internal") -> Path:
    return app_dir / internal_name / LOCAL_V2_MANIFEST_FILENAME


def read_local_v2_manifest(app_dir: Path, internal_name: str = "_internal") -> dict[str, Any] | None:
    path = local_v2_manifest_path(app_dir, internal_name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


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
    atomic_write(local_path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

    # Keep the legacy updater's local state recognisable: the fake "v2" part
    # prevents SUG's part diff from re-downloading after a successful v2
    # update (see updater_app/v2_bridge.py).  All-in-one releases no longer
    # publish a schema-1 manifest.
    legacy_parts = {
        "v2": {
            "sha256": sha256_bytes(manifest.raw),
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
    atomic_write(
        internal / LEGACY_LOCAL_MANIFEST_FILENAME,
        json.dumps(legacy, indent=2, ensure_ascii=False) + "\n",
    )
    if log is not None:
        log.info("[v2] 已写入本地清单：%s", local_path)


__all__ = [
    "LOCAL_V2_MANIFEST_FILENAME",
    "InstallError",
    "TargetAccessError",
    "probe_target",
    "preflight_targets",
    "install_staged",
    "local_v2_manifest_path",
    "read_local_v2_manifest",
    "write_local_manifests",
]
