"""Replace the running Updater with the target release's build before installing.

The v1 → v2 handoff is handled by the host (see docs/auto_update.md §8.3).  This
module covers the v2 → v2 case: when the signed target manifest declares a
higher ``updater.version``, the running Updater rebuilds its own binary from the
same signed delta chain the install is about to use, replaces the installed
copy, and starts the new binary to continue the update.

Design constraints:

* It runs in the main thread *before* any window exists, so the old process can
  simply return the child's exit code — no ``SystemExit`` inside a Qt worker
  thread, and no frozen window while the child installs.
* The delta packs are downloaded into the runner's own cache directory
  (``<work_dir>/v2/deltas``), so the re-executed Updater reuses them instead of
  downloading again.
* The new binary is authenticated by the signed manifest's ``updater.sha256``;
  HDiffPatch only transports it.  A mismatch aborts the handoff, never the
  update: the current process then installs normally (and the install still
  replaces ``Updater`` at the end).
"""
from __future__ import annotations

import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from .discovery import FULL_ONLY_TAG_ENV, MANIFEST_CACHE_ENV, Discovery, local_version_from_env
from .hashing import sha256_bytes
from .install import read_local_v2_manifest
from .manifest import ChainError, Hop, ManifestError, plan_chain
from .net import candidates_for_asset, download_verified
from .patch import DeltaError, apply_entry_bytes, find_entry, read_delta_pack

#: Set on the re-executed child so it never tries to bootstrap itself again.
SELF_UPDATED_ENV = "KROK_UPDATER_SELF_UPDATED"
#: The child truncates ``updater.log``, so the handoff keeps its own log.
SELF_UPDATE_LOG_NAME = "self-update.log"


def open_log(work_dir: Path) -> logging.Logger:
    """Append-only logger for the handoff (the child owns ``updater.log``)."""
    logger = logging.getLogger("krok.updater.self_update")
    logger.setLevel(logging.INFO)
    if getattr(logger, "_krok_self_update_configured", False):
        return logger
    try:
        handler = logging.FileHandler(str(Path(work_dir) / SELF_UPDATE_LOG_NAME), mode="a", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    except OSError:
        pass
    logger._krok_self_update_configured = True  # type: ignore[attr-defined]
    return logger


def own_updater_version() -> int:
    """The Updater's own behaviour version, baked in at build time."""
    from krok_helper.updater_app.version import UPDATER_VERSION

    return int(UPDATER_VERSION)


def needs_self_update(manifest) -> bool:
    """``True`` only when the target release declares a newer Updater build."""
    return int(getattr(manifest, "updater_version", 0) or 0) > own_updater_version()


def _local_version(app_dir: Path, internal_name: str) -> str:
    value = local_version_from_env()
    if value:
        return value
    local = read_local_v2_manifest(app_dir, internal_name)
    if local and isinstance(local.get("version"), str):
        return local["version"]
    from krok_helper.config import APP_VERSION

    return APP_VERSION


def _proxies(args) -> dict[str, str] | None:
    proxy_url = str(getattr(args, "proxy_url", "") or "")
    return {"http": proxy_url, "https": proxy_url} if proxy_url else None


def _download_hop_delta(hop: Hop, *, deltas_dir: Path, args, discovery: Discovery, log) -> Path:
    """Fetch one hop's delta pack into the runner's own cache directory."""
    delta = hop.delta
    if delta is None:
        raise DeltaError("链上缺少差分包")
    dest = deltas_dir / delta.asset
    candidates = candidates_for_asset(
        getattr(args, "urls", None) or [],
        hop.entry.tag,
        delta.asset,
        preferred_source=discovery.source_id,
    )
    if not download_verified(
        dest,
        candidates,
        delta.sha256,
        proxies=_proxies(args),
        log=log,
        expected_size=delta.size,
    ):
        raise DeltaError(f"差分包下载失败：{delta.asset}")
    return dest


def build_updater_bytes(
    *,
    manifest,
    hops: list[Hop],
    app_dir: Path,
    args,
    discovery: Discovery,
    deltas_dir: Path,
    log,
) -> bytes:
    """Rebuild the target Updater binary from the local one via the signed chain."""
    updater_path = manifest.updater_path
    data = (app_dir / updater_path).read_bytes()
    for hop in hops:
        zip_path = _download_hop_delta(hop, deltas_dir=deltas_dir, args=args, discovery=discovery, log=log)
        pack, archive = read_delta_pack(zip_path)
        try:
            entry = find_entry(pack, updater_path)
            if entry is None:
                continue
            data = apply_entry_bytes(archive, entry, data)
        finally:
            archive.close()
    if sha256_bytes(data) != manifest.updater_sha256:
        raise DeltaError("自更新结果与签名清单的 updater.sha256 不一致")
    return data


#: Windows AV / shell scanners can transiently lock a freshly written
#: executable.  Retry the rename once per second for up to ten seconds.
_RETRY_ATTEMPTS = 10
_RETRY_INTERVAL_SECONDS = 1.0


def _retry_file_op(action, log, what: str) -> None:
    """Run a file operation, retrying transient Windows locks (1 s, max 10 s)."""
    for attempt in range(_RETRY_ATTEMPTS + 1):
        try:
            action()
            return
        except OSError as exc:
            if attempt >= _RETRY_ATTEMPTS:
                raise
            log.info(
                "[self-update] %s 暂时失败（第 %d 次），1 秒后重试：%s",
                what,
                attempt + 1,
                exc,
            )
            time.sleep(_RETRY_INTERVAL_SECONDS)


def replace_local_updater(app_dir: Path, updater_path: str, data: bytes, log) -> None:
    """Rename-first replace the installed Updater (the running copy is in %TEMP%)."""
    target = app_dir / updater_path
    backup = target.with_name(target.name + ".old")
    staged = target.with_name(target.name + ".new")
    _retry_file_op(lambda: staged.write_bytes(data), log, "写入新 Updater")
    if os.name != "nt":
        try:
            mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o755
        except OSError:
            mode = 0o755
        os.chmod(staged, mode | 0o111)

    def _move_aside() -> None:
        if backup.exists() or backup.is_symlink():
            backup.unlink()
        os.replace(target, backup)

    if target.exists() or target.is_symlink():
        try:
            _retry_file_op(_move_aside, log, "备份本地 Updater")
        except OSError as exc:
            staged.unlink(missing_ok=True)
            raise DeltaError(f"备份本地 Updater 失败：{exc}") from exc
    try:
        _retry_file_op(lambda: os.replace(staged, target), log, "写入新 Updater")
    except OSError as exc:
        staged.unlink(missing_ok=True)
        if backup.exists():
            try:
                os.replace(backup, target)
            except OSError:
                pass
        raise DeltaError(f"写入新 Updater 失败：{exc}") from exc
    log.info("[self-update] 已替换本地 %s（%d 字节）", updater_path, len(data))


def write_manifest_cache(cache_dir: Path, tag: str, raw: bytes, signature: str) -> Path:
    """Persist the verified manifest so the child does not download it again."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    for suffix, payload, encoding in ((".json", raw, None), (".sig", signature, "ascii")):
        path = cache_dir / f"{tag}{suffix}"
        temporary = path.with_name(path.name + ".tmp")
        if encoding is None:
            temporary.write_bytes(payload)
        else:
            temporary.write_text(payload, encoding=encoding)
        os.replace(temporary, path)
    return cache_dir


def restart_with_updater(
    data: bytes,
    *,
    updater_path: str,
    log,
    cache_dir: Path | None = None,
    full_only_tag: str | None = None,
) -> int:
    """Run the new binary from a temporary copy and return its exit code."""
    folder = Path(tempfile.mkdtemp(prefix="krok-updater-"))
    temp_exe = folder / Path(updater_path).name
    temp_exe.write_bytes(data)
    if os.name != "nt":
        os.chmod(temp_exe, 0o755)
    env = os.environ.copy()
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env[SELF_UPDATED_ENV] = "1"
    if cache_dir is not None:
        env[MANIFEST_CACHE_ENV] = str(cache_dir)
    if full_only_tag:
        # The Updater file was replaced, so the delta chain no longer matches the
        # installed tree; the child applies the already-downloaded full package.
        env[FULL_ONLY_TAG_ENV] = full_only_tag
    log.info("[self-update] 启动新版更新器继续安装：%s", temp_exe)
    try:
        return int(subprocess.call([str(temp_exe), *sys.argv[1:]], cwd=str(folder), env=env))
    finally:
        shutil.rmtree(str(folder), ignore_errors=True)


def _updater_member(archive: zipfile.ZipFile, updater_path: str) -> str:
    """Locate the Updater entry inside a full package (``<app-dir>/Updater.exe``)."""
    basename = Path(updater_path).name.casefold()
    for entry in archive.infolist():
        if entry.is_dir():
            continue
        if entry.filename.rsplit("/", 1)[-1].casefold() == basename:
            return entry.filename
    raise DeltaError(f"全量包中找不到 {updater_path}")


def build_updater_bytes_from_full(
    *, manifest, args, work_dir: Path, log
) -> bytes:
    """Extract the target Updater from the full package and cache the package.

    Used when the delta chain cannot rebuild the Updater (e.g. the installed
    binary was replaced or the chain is unusable).  The full zip is downloaded
    through the same verified path the full-install fallback uses and left in
    ``<work_dir>/download`` with a reuse marker, so the handed-off Updater
    applies it without downloading it again.
    """
    asset = manifest.full.asset
    dest = Path(work_dir) / "download" / asset
    candidates = candidates_for_asset(
        getattr(args, "urls", None) or [],
        str(getattr(args, "target_tag", "")),
        asset,
        preferred_source="",
    )
    if not download_verified(
        dest,
        candidates,
        manifest.full.sha256,
        proxies=_proxies(args),
        log=log,
        expected_size=manifest.full.size,
    ):
        raise DeltaError(f"全量包下载失败：{asset}")
    with zipfile.ZipFile(str(dest)) as archive:
        data = archive.read(_updater_member(archive, manifest.updater_path))
    if sha256_bytes(data) != manifest.updater_sha256:
        raise DeltaError("全量包内的 Updater 与签名清单的 updater.sha256 不一致")
    marker = dest.parent / f".reuse-full-{getattr(args, 'target_version', '')}"
    try:
        marker.write_text("", encoding="utf-8")
    except OSError as exc:
        log.info("[self-update] 无法写入全量包复用标记（子进程会重新校验/下载）：%s", exc)
    return data


def try_self_update(*, found, args, app_dir: Path, work_dir: Path, log) -> int | None:
    """Hand off to the target Updater when it is newer.

    ``found`` is the signed discovery result already fetched by the caller (the
    product glue reuses it for the normal run when no handoff happens).
    Returns the child's exit code when a handoff happened, ``None`` when the
    caller should continue with the current process (no handoff needed, old
    manifest without ``updater_version``, or every repair path failed).
    """
    if os.environ.get(SELF_UPDATED_ENV) == "1":
        return None
    if not getattr(args, "target_tag", "") or not getattr(args, "urls", None):
        return None
    manifest = found.manifest
    if not needs_self_update(manifest):
        return None
    try:
        local = (app_dir / manifest.updater_path).read_bytes()
    except OSError as exc:
        log.info("[self-update] 读取本地 Updater 失败，不自更新：%s", exc)
        return None
    if sha256_bytes(local) == manifest.updater_sha256:
        return None
    log.info(
        "[self-update] 目标清单要求 Updater v%d（本地 v%d），准备接管更新",
        manifest.updater_version,
        own_updater_version(),
    )
    deltas_dir = Path(work_dir) / "v2" / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)
    hops: list[Hop] = []
    try:
        hops = plan_chain(manifest, _local_version(app_dir, getattr(args, "internal_name", "_internal")))
    except (ChainError, ManifestError) as exc:
        log.info("[self-update] 无法规划版本链，改从全量包取 Updater：%s", exc)
    data: bytes | None = None
    if hops:
        try:
            data = build_updater_bytes(
                manifest=manifest,
                hops=hops,
                app_dir=app_dir,
                args=args,
                discovery=found,
                deltas_dir=deltas_dir,
                log=log,
            )
        except (OSError, DeltaError, ManifestError) as exc:
            log.warning("[self-update] 差分链取 Updater 失败，改从全量包取：%s", exc)
            data = None
    full_only = False
    if data is None:
        full_only = True
        try:
            data = build_updater_bytes_from_full(
                manifest=manifest, args=args, work_dir=work_dir, log=log
            )
        except (OSError, DeltaError, ManifestError) as exc:
            log.warning("[self-update] 全量包取 Updater 也失败，继续用当前版本安装：%s", exc)
            return None
    try:
        replace_local_updater(app_dir, manifest.updater_path, data, log)
    except (OSError, DeltaError) as exc:
        log.warning("[self-update] 替换本地 Updater 失败，继续用当前版本安装：%s", exc)
        return None
    cache_dir: Path | None = None
    if not full_only:
        cache_dir = Path(work_dir) / "v2" / "manifest-cache"
        try:
            write_manifest_cache(
                cache_dir, str(getattr(args, "target_tag", "")), found.raw, found.signature
            )
        except OSError as exc:
            log.info("[self-update] 无法缓存签名清单（子进程会重新下载）：%s", exc)
            cache_dir = None
    try:
        return restart_with_updater(
            data,
            updater_path=manifest.updater_path,
            log=log,
            cache_dir=cache_dir,
            full_only_tag=str(getattr(args, "target_tag", "")) if full_only else None,
        )
    except OSError as exc:
        log.warning("[self-update] 无法启动新版更新器，继续用当前版本安装：%s", exc)
        return None
