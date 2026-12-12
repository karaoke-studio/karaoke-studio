"""Preflight, staging and installation of a chain of v2 delta packs.

Failure of *any* step returns a non-zero code.  The caller deliberately treats a
non-zero v2 result as "fall back to the full package": the installation tree is
only touched after every hop has been downloaded, verified and staged.
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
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
from .net import DownloadResult, candidates_for_asset, download_verified, progress_logger, proxies_for
from .patch import (
    DeltaError,
    apply_delta_pack,
    read_delta_pack,
    verify_staged_and_local,
)

#: Conservative headroom for the in-place copy and update log.
_DISK_HEADROOM = 96 * 1024 * 1024

#: Concurrent delta downloads.  Chains are short in practice (1–3 hops), so a
#: long chain is what benefits here; the cap keeps a 30-hop plan from opening
#: 30 connections against the release CDN or the user's proxy at once.  Four
#: parallel connections already saturate a typical home link and leave the
#: Updater's own HTTP traffic (manifests, self-update) room to breathe.
DOWNLOAD_WORKERS = 4

#: Retries for a hop that failed inside the concurrent phase.  Several parallel
#: connections make a transient network error likely, so the whole hop — source
#: order included, because this wraps ``download_verified`` rather than
#: replacing it — is attempted again before parallelism is given up.  Only
#: failures reported as retryable take part; a permanent failure stops the
#: chain immediately.
DOWNLOAD_RETRIES = 3
#: Pause before retry N, multiplied by the attempt number.
_RETRY_BACKOFF_SECONDS = 1.0

RC_V2_REFUSED = 31
RC_V2_DOWNLOAD = 32
RC_V2_PATCH = 33
RC_V2_VERIFY = 34
RC_V2_INSTALL = 35

#: GUI progress lines.  The Updater window takes the ring value from ``NN%``
#: and its status text from 下载 / 增量更新 / 写入 in the raw message, so each
#: phase names itself; whole sentences keep them translatable.
DOWNLOAD_PROGRESS = "[v2] 下载差分包：%3d%%  (%.1f / %.1f MB)"
APPLY_PROGRESS = "[v2] 增量更新：应用补丁 %3d%%"
INSTALL_STARTED = "[v2] 写入新文件：%d 个改动，%d 个删除"

#: Progress units per hop while applying, so each hop advances the ring evenly.
_APPLY_UNITS = 1000


class V2Abort(RuntimeError):
    def __init__(self, code: int, message: str, *, retryable: bool = False, cancelled: bool = False):
        super().__init__(message)
        self.code = code
        #: ``True`` when a retry of the whole hop (source list included) could
        #: help — a network error or a corrupted transfer.  A missing asset, a
        #: rejected request, a local write error or a protocol violation is
        #: permanent and is not retried.
        self.retryable = retryable
        #: ``True`` when a sibling hop failed for good and this download was
        #: stopped on purpose; it is neither an error of its own nor retryable.
        self.cancelled = cancelled


def _download_abort(message: str, result: DownloadResult) -> V2Abort:
    """Turn a failed ``DownloadResult`` into an abort that keeps its detail."""
    detail = f"（{result.detail}）" if result.detail else ""
    return V2Abort(
        RC_V2_DOWNLOAD,
        f"{message}{detail}",
        retryable=result.retryable,
        cancelled=result.cancelled,
    )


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


def discard_work_tree(work_dir: Path, *, log: logging.Logger | None = None) -> None:
    """Delete ``<work_dir>/v2`` once the update has finished successfully.

    That directory holds the sparse stage, the verified delta packs and the
    handed-off manifest cache.  Nothing reads them after ``install_staged`` has
    run, and SUG's temporary-directory cleanup does not cover ``v2/``, so the
    largest temporary artifact would otherwise stay in the temp directory
    forever.  Failure paths deliberately keep the tree: a retry reuses the
    verified delta packs instead of downloading them again.
    """
    root = Path(work_dir) / "v2"
    if not root.exists():
        return
    shutil.rmtree(root, ignore_errors=True)
    if root.exists():
        # Windows keeps files that another process (antivirus, an older
        # Updater still shutting down) holds open.  Leaving the tree for the
        # next run is enough; never fail the update over it.
        if log is not None:
            log.warning("[v2] 临时工作目录未能完全删除，下次更新会重试：%s", root)
        return
    if log is not None:
        log.info("[v2] 已回收临时差分工作目录")


def _verify_hop_manifest(
    hop: Hop,
    *,
    args,
    discovery: Discovery,
    deltas_dir: Path,
    log: logging.Logger,
    cancel_check=None,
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
    result = download_verified(
        dest,
        candidates,
        entry.manifest_sha256,
        proxies=proxies_for(str(getattr(args, "proxy_url", "") or "")),
        log=log,
        cancel_check=cancel_check,
    )
    if not result:
        raise _download_abort(f"链上中间清单下载失败：v{hop.to_version}", result)


def _download_hop(
    hop: Hop,
    *,
    args,
    discovery: Discovery,
    deltas_dir: Path,
    log: logging.Logger,
    progress_cb,
    cancel_check=None,
) -> Path:
    _verify_hop_manifest(
        hop, args=args, discovery=discovery, deltas_dir=deltas_dir, log=log, cancel_check=cancel_check,
    )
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
    result = download_verified(
        dest,
        candidates,
        delta.sha256,
        proxies=proxies_for(str(getattr(args, "proxy_url", "") or "")),
        log=log,
        expected_size=delta.size,
        progress_cb=progress_cb,
        cancel_check=cancel_check,
    )
    if not result:
        raise _download_abort(f"差分包下载失败：{delta.asset}", result)
    return dest


def _apply_hop(
    hop: Hop,
    dest: Path,
    *,
    app_dir: Path,
    stage_dir: Path,
    log: logging.Logger,
    progress_cb,
) -> tuple[list[str], list[str]]:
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
            progress_cb=progress_cb,
        )
    finally:
        archive.close()
    return result.changed, result.removed


class _ChainProgress:
    """Sum the live byte counts of every running hop into one percentage.

    Chain downloads run in parallel, so a single worker's byte count can also
    move backwards (a source retry restarts that hop's ``.part``).  The chain
    line must stay monotonic for the Updater ring, so only increases are
    reported; the lock also serialises the logger closure, which keeps its own
    "last percent" state.
    """

    def __init__(self, sizes: list[int], log: logging.Logger):
        self._total = sum(sizes)
        self._per_hop = [0] * len(sizes)
        self._lock = threading.Lock()
        self._reported = 0
        self._report = progress_logger(log, DOWNLOAD_PROGRESS)

    def start(self) -> None:
        self._report(0, self._total)

    def advance(self, index: int, done: int) -> None:
        with self._lock:
            self._per_hop[index] = done
            aggregate = sum(self._per_hop)
            if aggregate <= self._reported:
                return
            self._reported = aggregate
            self._report(aggregate, self._total)

    def finish(self) -> None:
        # A reused pack reports nothing of its own; make sure the ring lands on
        # 100 % once every hop is accounted for.
        self._report(self._total, self._total)


def _download_hops(hops: list[Hop], *, args, discovery: Discovery, deltas_dir: Path, log) -> list[Path]:
    """Download every hop concurrently and return the packs in chain order.

    Every hop is submitted as soon as the plan exists, so a multi-version chain
    keeps the link busy instead of paying one round trip after another.  A hop
    that fails for a transient reason (network error, corrupted transfer) is
    retried as a whole, and only after the retries are exhausted is the
    remaining set downloaded one by one — a single connection is the last
    resort for a flaky network.

    A hop that cannot succeed at all — missing asset, rejected request, local
    write error, protocol violation — decides the whole chain: the sibling
    downloads are cancelled at once and the caller falls back to the full
    package instead of spending the user's bandwidth on a chain that can never
    be applied.  The apply phase is untouched: it still consumes the packs
    strictly in chain order after all of them are verified.
    """
    if not hops:
        return []
    progress = _ChainProgress([hop.delta.size for hop in hops], log)
    progress.start()
    paths: list[Path | None] = [None] * len(hops)
    errors: dict[int, str] = {}
    #: Hops that failed for a reason a retry cannot fix (missing asset, 4xx, …).
    permanent: set[int] = set()
    #: Hops stopped because a sibling hop had already failed for good.
    cancelled: set[int] = set()
    cancel = threading.Event()

    def run_one(index: int, cancel: threading.Event | None) -> None:
        if cancel is not None and cancel.is_set():
            cancelled.add(index)
            log.info("[v2] 跳过差分包 %s：链上其他包已无法下载", hops[index].delta.asset)
            return
        try:
            path = _download_hop(
                hops[index],
                args=args,
                discovery=discovery,
                deltas_dir=deltas_dir,
                log=log,
                progress_cb=lambda done, _total, slot=index: progress.advance(slot, done),
                cancel_check=cancel.is_set if cancel is not None else None,
            )
        except V2Abort as exc:
            if exc.cancelled:
                cancelled.add(index)
                log.info("[v2] 已取消差分包下载 %s（链上其他包无法下载）", hops[index].delta.asset)
                return
            errors[index] = str(exc)
            log.warning("[v2] 差分包下载失败（%s）：%s", hops[index].delta.asset, exc)
            if not exc.retryable:
                permanent.add(index)
                if cancel is not None:
                    # One unrecoverable pack means the chain cannot be applied:
                    # stop the siblings now and let the caller fall back.
                    cancel.set()
            return
        paths[index] = path
        progress.advance(index, hops[index].delta.size)

    def run_parallel(indices: list[int]) -> None:
        pool = ThreadPoolExecutor(
            max_workers=min(DOWNLOAD_WORKERS, len(indices)), thread_name_prefix="v2-download"
        )
        futures = {pool.submit(run_one, index, cancel): index for index in indices}
        try:
            for future in as_completed(futures):
                future.result()
        except BaseException:
            # Only an unexpected failure escapes ``run_one``; stop the sibling
            # downloads before the caller falls back to the full package.
            cancel.set()
            for future in futures:
                future.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
            raise
        pool.shutdown(wait=True)

    remaining = list(range(len(hops)))
    for attempt in range(1, DOWNLOAD_RETRIES + 2):
        remaining = [
            index for index in remaining
            if paths[index] is None and index not in permanent and index not in cancelled
        ]
        if not remaining or permanent:
            break
        if attempt > 1:
            log.info("[v2] 并发下载重试第 %d/%d 次（%d 个差分包）", attempt - 1, DOWNLOAD_RETRIES, len(remaining))
            time.sleep(_RETRY_BACKOFF_SECONDS * (attempt - 1))
        run_parallel(remaining)

    retryable_missing = [
        index for index, path in enumerate(paths)
        if path is None and index not in permanent and index not in cancelled
    ]
    if retryable_missing and not permanent:
        log.warning("[v2] 并发下载重试 %d 次后仍失败，退回单线程逐个下载（%d 个）", DOWNLOAD_RETRIES, len(retryable_missing))
        for index in retryable_missing:
            run_one(index, None)
            if paths[index] is None:
                break
    missing = [index for index, path in enumerate(paths) if path is None]
    if missing:
        # Never hand a short list to the apply phase: ``zip`` would silently
        # install a prefix of the chain.  Report the permanent cause, not a
        # cancellation that only happened because of it.
        source = min(permanent) if permanent else missing[0]
        detail = errors.get(source, "")
        raise V2Abort(RC_V2_DOWNLOAD, f"差分包下载失败：{len(missing)}/{len(hops)} 跳（{detail}）")
    progress.finish()
    return [path for path in paths if path is not None]


def _apply_hops(hops: list[Hop], paths: list[Path], *, app_dir: Path, stage_dir: Path, log):
    if len(paths) != len(hops):
        # ``zip`` below would silently apply only a prefix of the chain.
        raise V2Abort(RC_V2_DOWNLOAD, f"差分包数量与版本链不一致：{len(paths)} != {len(hops)}")
    total = len(hops) * _APPLY_UNITS
    last = -5

    def report(units: int) -> None:
        nonlocal last
        percent = min(100, units * 100 // total)
        if percent >= last + 5 or (percent == 100 and last != 100):
            last = percent
            log.info(APPLY_PROGRESS, percent)

    report(0)
    changed: list[str] = []
    removed: list[str] = []
    for index, (hop, dest) in enumerate(zip(hops, paths)):
        log.info("[v2] 应用相邻补丁 %s → %s", hop.from_version, hop.to_version)

        def hop_progress(done: int, count: int, base: int = index * _APPLY_UNITS) -> None:
            report(base + done * _APPLY_UNITS // max(count, 1))

        hop_changed, hop_removed = _apply_hop(
            hop, dest, app_dir=app_dir, stage_dir=stage_dir, log=log, progress_cb=hop_progress,
        )
        changed.extend(hop_changed)
        removed.extend(hop_removed)
        report((index + 1) * _APPLY_UNITS)
    return changed, removed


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

    local_version = discovery_module.local_version(app_dir, internal_name)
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
    try:
        paths = _download_hops(hops, args=args, discovery=discovery_obj, deltas_dir=deltas_dir, log=log)
        changed, removed = _apply_hops(hops, paths, app_dir=app_dir, stage_dir=stage_dir, log=log)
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
        preflight_targets(app_dir, set(final_changed))
    except (InstallError, OSError) as exc:
        log.error("[v2] 安装目录预检失败：%s", exc)
        return RC_V2_VERIFY

    log.info(INSTALL_STARTED, len(final_changed), len(removed_set))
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
    discard_work_tree(work_dir, log=log)
    return 0


__all__ = [
    "DOWNLOAD_PROGRESS",
    "APPLY_PROGRESS",
    "INSTALL_STARTED",
    "DOWNLOAD_WORKERS",
    "DOWNLOAD_RETRIES",
    "RC_V2_REFUSED",
    "RC_V2_DOWNLOAD",
    "RC_V2_PATCH",
    "RC_V2_VERIFY",
    "RC_V2_INSTALL",
    "V2Abort",
    "discard_work_tree",
    "run_v2_update",
]
