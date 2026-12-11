"""Hand the install over to the target release's Updater before installing.

The v1 → v2 handoff is handled by the host (see docs/auto_update.md §8.3).  This
module covers the v2 → v2 case: when the signed target manifest declares a
higher ``updater.version``, the running Updater rebuilds the target binary from
the same signed delta chain the install is about to use and starts it from a
temporary copy to continue the update.

Design constraints:

* The installed ``Updater`` is **not** touched here.  The delta chain the child
  applies was built against the installed tree, whose ``Updater`` entry still
  expects the old bytes; replacing it first would make every handed-off delta
  install fail its ``old_sha256`` check and fall back to the full package.  The
  child's normal install (delta or full) replaces ``Updater`` like any file.
* It runs in the GUI worker thread, so the progress window stays visible while
  the manifest and packs download.  On a handoff the child is started detached
  and the worker returns 0: the window closes silently, exactly like SUG's own
  relocation to a temporary directory.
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
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from .discovery import FULL_ONLY_TAG_ENV, MANIFEST_CACHE_ENV, Discovery, local_version
from .files import atomic_write
from .hashing import sha256_bytes
from .manifest import ChainError, Hop, ManifestError, plan_chain
from .net import candidates_for_asset, download_verified, progress_logger, proxies_for
from .patch import DeltaError, apply_entry_bytes, find_entry, read_delta_pack

#: Set on the re-executed child so it never tries to bootstrap itself again.
SELF_UPDATED_ENV = "KROK_UPDATER_SELF_UPDATED"
#: The child truncates ``updater.log``, so the handoff keeps its own log.
SELF_UPDATE_LOG_NAME = "self-update.log"
SELF_UPDATE_LOG_MAX_BYTES = 1024 * 1024
#: ``<work_dir>/<SPAWN_DIR_NAME>/<random>/Updater`` holds the handed-off binary.
#: The parent exits right after starting it, so the next preflight reclaims it.
SPAWN_DIR_NAME = "self-update"


#: Progress templates (whole sentences, so the Updater catalog can translate them).
DELTA_PROGRESS = "[self-update] 下载差分包：%3d%%  (%.1f / %.1f MB)"
FULL_PROGRESS = "[self-update] 下载完整包：%3d%%  (%.1f / %.1f MB)"


def open_log(work_dir: Path) -> logging.Logger:
    """Append-only logger for the handoff (the child owns ``updater.log``)."""
    logger = logging.getLogger("krok.updater.self_update")
    logger.setLevel(logging.INFO)
    if getattr(logger, "_krok_self_update_configured", False):
        return logger
    try:
        from krok_helper.log_retention import rotate_plain_log

        log_path = Path(work_dir) / SELF_UPDATE_LOG_NAME
        # Appended on every update since 4.5.x; one backup is plenty for a handoff log.
        rotate_plain_log(log_path, max_bytes=SELF_UPDATE_LOG_MAX_BYTES)
        handler = logging.FileHandler(str(log_path), mode="a", encoding="utf-8")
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


def _download_hop_delta(hop: Hop, *, deltas_dir: Path, args, discovery: Discovery, log) -> Path:
    """Fetch one hop's delta pack into the runner's own cache directory."""
    delta = hop.delta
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
        proxies=proxies_for(str(getattr(args, "proxy_url", "") or "")),
        log=log,
        expected_size=delta.size,
        progress_cb=progress_logger(log, DELTA_PROGRESS),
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


def write_manifest_cache(cache_dir: Path, tag: str, raw: bytes, signature: str) -> Path:
    """Persist the verified manifest so the child does not download it again."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    for suffix, payload, encoding in ((".json", raw, "utf-8"), (".sig", signature, "ascii")):
        atomic_write(cache_dir / f"{tag}{suffix}", payload, encoding=encoding)
    return cache_dir


def reclaim_spawn_dirs(work_dir: Path) -> None:
    """Delete binaries handed off by earlier sessions (best effort).

    The parent exits right after starting the child, so it cannot delete the
    child's binary itself.  On Windows a copy that is still running is locked
    and simply survives until a later session.
    """
    root = Path(work_dir) / SPAWN_DIR_NAME
    if not root.is_dir():
        return
    for entry in root.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(str(entry), ignore_errors=True)
        else:
            try:
                entry.unlink()
            except OSError:
                pass


def spawn_updater(
    data: bytes,
    *,
    updater_path: str,
    work_dir: Path,
    log,
    cache_dir: Path | None = None,
    full_only_tag: str | None = None,
    full_sha256: str | None = None,
) -> None:
    """Start the new binary from a temporary copy without waiting for it.

    The child receives the same command line (``--pid`` included, so it still
    waits for the main program) and shows its own progress window.  For a
    full-only handoff, ``full_sha256`` is appended as ``--sha256`` so the child
    can verify and reuse the full package before making any HTTP request.
    """
    root = Path(work_dir) / SPAWN_DIR_NAME
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="run-", dir=str(root)))
    temp_exe = folder / Path(updater_path).name
    try:
        temp_exe.write_bytes(data)
        if os.name != "nt":
            os.chmod(temp_exe, 0o755)
        env = os.environ.copy()
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        env[SELF_UPDATED_ENV] = "1"
        if cache_dir is not None:
            env[MANIFEST_CACHE_ENV] = str(cache_dir)
        if full_only_tag:
            # The delta chain could not rebuild the Updater, so it will not apply
            # to this install either; the child installs the full package that
            # the preflight already downloaded.
            env[FULL_ONLY_TAG_ENV] = full_only_tag
        # Same detach flags as SUG's relocation: the parent exits immediately.
        flags = 0x00000008 | 0x00000200 if sys.platform == "win32" else 0
        child_argv = [str(temp_exe), *sys.argv[1:]]
        if full_sha256:
            # The preflight already verified this zip; tell the child so it can
            # reuse it without a Range request. argparse keeps the last value.
            child_argv += ["--sha256", full_sha256.lower()]
        subprocess.Popen(
            child_argv,
            cwd=str(folder),
            env=env,
            close_fds=True,
            creationflags=flags,
            stdin=None,
            stdout=None,
            stderr=None,
        )
    except OSError:
        shutil.rmtree(str(folder), ignore_errors=True)
        raise
    log.info("[self-update] 已启动新版更新器继续安装：%s", temp_exe)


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
        proxies=proxies_for(str(getattr(args, "proxy_url", "") or "")),
        log=log,
        expected_size=manifest.full.size,
        progress_cb=progress_logger(log, FULL_PROGRESS),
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
    Returns 0 once the new Updater has been started (the caller exits and the
    child continues the update), ``None`` when the caller should continue with
    the current process (no handoff needed, old manifest without
    ``updater.version``, or every repair path failed).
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
        hops = plan_chain(manifest, local_version(app_dir, getattr(args, "internal_name", "_internal")))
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
    # The installed Updater is left alone on purpose: the child's install
    # replaces it, and replacing it here would break the child's delta chain.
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
        spawn_updater(
            data,
            updater_path=manifest.updater_path,
            work_dir=work_dir,
            log=log,
            cache_dir=cache_dir,
            full_only_tag=str(getattr(args, "target_tag", "")) if full_only else None,
            full_sha256=manifest.full.sha256 if full_only else None,
        )
    except OSError as exc:
        log.warning("[self-update] 无法启动新版更新器，继续用当前版本安装：%s", exc)
        return None
    return 0
