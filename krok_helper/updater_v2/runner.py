"""Preflight, staging and installation of a chain of v2 delta packs.

Failure of *any* step returns a non-zero code.  The caller deliberately treats a
non-zero v2 result as "fall back to the full package": the installation tree is
only touched after every hop has been downloaded, verified and staged.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from . import discovery as discovery_module
from .discovery import Discovery
from .hashing import sha256_tree
from .install import (
    InstallError,
    install_staged,
    preflight_targets,
    read_local_v2_manifest,
    write_local_manifests,
)
from .manifest import ChainError, ManifestError, Hop, plan_chain, safe_relative_path
from .net import candidates_for_asset, download_verified
from .patch import (
    DeltaError,
    apply_delta_pack,
    read_delta_pack,
    verify_staged_and_local,
)

#: Conservative headroom for the in-place copy and update log.
_DISK_HEADROOM = 96 * 1024 * 1024

RC_V2_REFUSED = 31
RC_V2_DOWNLOAD = 32
RC_V2_PATCH = 33
RC_V2_VERIFY = 34
RC_V2_INSTALL = 35


class V2Abort(RuntimeError):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _local_version(stub: dict, app_dir: Path, internal_name: str) -> str:
    value = discovery_module.local_version_from_env()
    if value:
        return value
    local = read_local_v2_manifest(app_dir, internal_name)
    if local and isinstance(local.get("version"), str):
        return local["version"]
    from krok_helper.config import APP_VERSION

    return APP_VERSION


def _free_bytes(path: Path) -> int:
    try:
        return shutil.disk_usage(str(path)).free
    except OSError:
        return 0


def _prepare_stage(work_dir: Path) -> tuple[Path, Path]:
    root = work_dir / "v2"
    stage = root / "stage"
    deltas = root / "deltas"
    if stage.exists():
        shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, exist_ok=True)
    deltas.mkdir(parents=True, exist_ok=True)
    return stage, deltas


def _verify_hop_manifest(
    hop: Hop,
    *,
    args,
    discovery: Discovery,
    deltas_dir: Path,
    log: logging.Logger,
) -> None:
    """Fetch an intermediate manifest pinned by the signed target chain.

    The hash is authoritative; the signature of the intermediate manifest is
    transitively authenticated by the signed target manifest, so re-downloading
    it is an integrity check rather than a new trust decision.
    """
    entry = hop.entry
    if not entry.manifest_asset or not entry.manifest_sha256:
        return
    dest = deltas_dir / f"{hop.to_version}-{entry.manifest_asset}"
    candidates = candidates_for_asset(
        getattr(args, "urls", None) or [],
        entry.tag,
        entry.manifest_asset,
        preferred_source=discovery.source_id,
    )
    if not download_verified(
        dest,
        candidates,
        entry.manifest_sha256,
        proxies=({"http": args.proxy_url, "https": args.proxy_url} if getattr(args, "proxy_url", "") else None),
        log=log,
    ):
        raise V2Abort(RC_V2_DOWNLOAD, f"链上中间清单下载失败：v{hop.to_version}")


def _apply_hop(
    hop: Hop,
    *,
    app_dir: Path,
    stage_dir: Path,
    deltas_dir: Path,
    args,
    discovery: Discovery,
    log: logging.Logger,
) -> tuple[list[str], list[str]]:
    _verify_hop_manifest(hop, args=args, discovery=discovery, deltas_dir=deltas_dir, log=log)
    delta = hop.delta
    dest = deltas_dir / delta.asset
    candidates = candidates_for_asset(
        getattr(args, "urls", None) or [],
        hop.entry.tag,
        delta.asset,
        preferred_source=discovery.source_id,
        preferred_prefix="",
    )
    # Until a per-hop manifest is materialised, use the target release's own
    # source order only.  The target source is tried first by the caller's
    # existing ordering.
    if not download_verified(
        dest,
        candidates,
        delta.sha256,
        proxies=({"http": args.proxy_url, "https": args.proxy_url} if getattr(args, "proxy_url", "") else None),
        log=log,
        expected_size=delta.size,
    ):
        raise V2Abort(RC_V2_DOWNLOAD, f"差分包下载失败：{delta.asset}")
    pack, archive = read_delta_pack(dest)
    try:
        result = apply_delta_pack(
            pack,
            archive,
            old_root=app_dir,
            stage_dir=stage_dir,
            expected_from=hop.from_version,
            expected_to=hop.to_version,
            log=log,
        )
    finally:
        archive.close()
    return result.changed, result.removed


def run_v2_update(args, stub: dict, work_dir: Path, log: logging.Logger) -> int:
    discovery_obj = stub.get("_v2")
    if not isinstance(discovery_obj, Discovery):
        log.error("[v2] 内部错误：缺少已校验的 v2 清单")
        return RC_V2_REFUSED
    manifest = discovery_obj.manifest
    app_dir = Path(args.app_dir)
    internal_name = getattr(args, "internal_name", "_internal") or "_internal"
    target_version = str(getattr(args, "target_version", "") or manifest.version)
    if target_version != manifest.version:
        log.error("[v2] 清单版本 %s 与目标版本 %s 不一致", manifest.version, target_version)
        return RC_V2_REFUSED

    local_version = _local_version(stub, app_dir, internal_name)
    try:
        hops = plan_chain(manifest, local_version)
    except (ChainError, ManifestError) as exc:
        log.warning("[v2] 无法规划版本链（本地 %s → 目标 %s）：%s", local_version, manifest.version, exc)
        return RC_V2_REFUSED

    local = read_local_v2_manifest(app_dir, internal_name)
    delta_total = sum(hop.delta.size for hop in hops)
    if delta_total >= manifest.full.size:
        log.info(
            "[v2] %d 跳差分共 %.1f MB，不小于完整包 %.1f MB，改走完整包",
            len(hops), delta_total / 1024 / 1024, manifest.full.size / 1024 / 1024,
        )
        return RC_V2_REFUSED
    work_dir.mkdir(parents=True, exist_ok=True)
    if _free_bytes(work_dir) < delta_total + 32 * 1024 * 1024:
        log.warning("[v2] 临时目录磁盘空间不足（需要 %.1f MB）", delta_total / 1024 / 1024)
        return RC_V2_REFUSED
    if _free_bytes(app_dir) < _DISK_HEADROOM:
        log.warning("[v2] 安装目录磁盘空间不足（至少需要 %.1f MB）", _DISK_HEADROOM / 1024 / 1024)
        return RC_V2_REFUSED

    stage_dir, deltas_dir = _prepare_stage(work_dir)
    changed: list[str] = []
    removed: list[str] = []
    try:
        for hop in hops:
            log.info("[v2] 应用相邻补丁 %s → %s", hop.from_version, hop.to_version)
            hop_changed, hop_removed = _apply_hop(
                hop,
                app_dir=app_dir,
                stage_dir=stage_dir,
                deltas_dir=deltas_dir,
                args=args,
                discovery=discovery_obj,
                log=log,
            )
            changed.extend(hop_changed)
            removed.extend(hop_removed)
    except V2Abort as exc:
        log.error("[v2] %s", exc)
        return exc.code
    except (DeltaError, OSError, ValueError) as exc:
        log.error("[v2] 补丁应用失败：%s", exc)
        return RC_V2_PATCH

    staged = sha256_tree(stage_dir)
    final_changed = sorted(staged)
    removed_set = {path for path in removed if path not in staged}
    # Files recorded by the previous v2 install but absent from the target are
    # managed orphans; delete them too.  We never infer paths outside the local
    # v2 manifest.
    # The local manifest is unsigned data on disk: only accept keys that pass
    # the same relative-path rules as the signed manifest.
    if local and isinstance(local.get("files"), dict):
        local_paths: set[str] = set()
        for value in local["files"]:
            try:
                local_paths.add(safe_relative_path(value))
            except ManifestError:
                log.warning("[v2] 忽略本地清单中的非法路径：%r", value)
        removed_set.update(local_paths - set(manifest.files) - set(staged))
    log.info("[v2] staging 完成：%d 个改动文件，%d 个删除", len(final_changed), len(removed_set))

    expected = {path: info.sha256 for path, info in manifest.files.items()}
    try:
        verify_staged_and_local(stage_dir, app_dir, expected, log=log)
    except DeltaError as exc:
        log.error("[v2] 目标文件校验失败：%s", exc)
        return RC_V2_VERIFY
    # Old files are renamed to backups and the new ones copied in, so the
    # install volume must hold every staged file at once plus headroom.
    staged_bytes = sum((stage_dir / rel).lstat().st_size for rel in final_changed)
    if _free_bytes(app_dir) < staged_bytes + _DISK_HEADROOM:
        log.warning(
            "[v2] 安装目录磁盘空间不足（需要 %.1f MB）",
            (staged_bytes + _DISK_HEADROOM) / 1024 / 1024,
        )
        return RC_V2_REFUSED
    try:
        preflight_targets(app_dir, manifest, set(final_changed))
    except (InstallError, OSError) as exc:
        log.error("[v2] 安装目录预检失败：%s", exc)
        return RC_V2_VERIFY

    try:
        install_staged(
            app_dir,
            stage_dir,
            manifest,
            changed=final_changed,
            removed=sorted(removed_set),
            log=log,
        )
    except (InstallError, OSError) as exc:
        log.error("[v2] 原地替换失败：%s", exc)
        return RC_V2_INSTALL

    try:
        write_local_manifests(app_dir, manifest, internal_name=internal_name, log=log)
    except OSError as exc:
        # The files are already replaced; a missing local manifest only means
        # the next update cannot use this chain and will fall back to full.
        log.warning("[v2] 写本地清单失败（下次更新将回退完整包）：%s", exc)

    log.info("[v2] 链式更新完成：%s → %s（%d 跳）", local_version, manifest.version, len(hops))
    return 0


__all__ = [
    "RC_V2_REFUSED",
    "RC_V2_DOWNLOAD",
    "RC_V2_PATCH",
    "RC_V2_VERIFY",
    "RC_V2_INSTALL",
    "V2Abort",
    "run_v2_update",
]
