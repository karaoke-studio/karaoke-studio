from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from krok_helper import ensure_sug_root_path
from krok_helper.messages import SourceMessage, exception_message
from krok_helper.process_arch import process_arch
from krok_helper.updater import UI_FONT_FAMILIES_ENV
from krok_helper.updater.backups import remove_with_retries, stale_backup_paths
from krok_helper.updater_app import diagnostics, lock_diag
from krok_helper.updater_app.retired_files import (
    RETIRED_ROOT_FILES,
    delete_retired_root_file as _delete_retired_root_file,
    remove_retired_root_files,
)
from krok_helper.updater_v2.install import TargetAccessError, probe_target

ensure_sug_root_path()
from updater_app import main as updater_main


# 工作台口径的文件锁重试间隔：等差、3s（SUG 默认 1.5s）。占用方多为常驻句柄，
# 单纯加次数帮助有限，拉长单次等待更稳妥。
FILE_LOCK_RETRY_INTERVAL = 3.0
_LOG_HISTORY_DIR_NAME = "log-history"
_LOG_HISTORY_KEEP_COUNT = 10

# 更新器只能结束明确属于本产品的进程。未知进程、Explorer、系统进程和安全软件
# 一律只展示；黑名单无法穷举，白名单才不会误伤用户的其他程序。
_HOST_IMAGE = "lin-k lyrics.exe"
_TERMINABLE_PROCESS_IMAGES = frozenset({
    "karaoke studio.exe",
    "krok_subtitle_renderer.exe",
    "krok_skia_subtitle_renderer.exe",
})
_MANAGED_DESCENDANT_PROCESS_IMAGES = _TERMINABLE_PROCESS_IMAGES | frozenset({
    _HOST_IMAGE,
    "python.exe",
    "pythonw.exe",
    "ffmpeg.exe",
    "ffplay.exe",
    "ffprobe.exe",
    "yt-dlp.exe",
    "aria2c.exe",
})
_UPDATE_DESCENDANTS_ENV = "KROK_UPDATE_DESCENDANTS"


class PersistentFileLock(OSError):
    """重命名持续被拒绝，且 Restart Manager 返回了可能的占用进程。"""


@dataclass
class BlockedLockInfo:
    """一次持续占用失败的结构化信息，供 GUI 弹窗提供「结束进程并重试」。"""

    entries: list = field(default_factory=list)  # [(pid, 友好名)]
    detail: str = ""
    diagnostic_path: str = ""


# worker 线程写入（_retry_workbench 抛 PersistentFileLock 时），GUI 线程在
# on_finished 时读取——finished 信号保证 happens-after，无需额外加锁。
_blocked_lock: BlockedLockInfo | None = None
# GUI 模式下 run_gui 的 (args, run_func)，失败弹窗重试时重建 worker 用。
_retry_context: tuple | None = None
_diagnostic_app_dir = None
_diagnostic_host_pid = None


def _reap_orphaned_workers(app_dir, diagnosis, log):
    """Consider only Restart Manager's exact process identities, even across runs."""
    if not app_dir:
        return
    for pid, _ in diagnosis.entries:
        if lock_diag.reap_orphaned_worker(
            pid, Path(app_dir) / PRIMARY_APP_EXE_NAME, diagnosis.created_ticks.get(pid)
        ):
            log.info("已结束失去主程序的后台进程（PID %d）", pid)


def _reap_verified_product_lockers(entries, handle_entries, log) -> int:
    """End only diagnosed lockers proven to be this install's host descendants."""
    if not _diagnostic_app_dir or not _diagnostic_host_pid:
        return 0
    rows = lock_diag.snapshot_processes()
    updater_lineage = lock_diag.process_lineage(os.getpid(), rows)
    known = {
        entry.pid for entry in lock_diag.descendant_processes(
            _diagnostic_host_pid, rows, exclude_pids=updater_lineage
        )
    }
    try:
        inherited = json.loads(os.environ.get(_UPDATE_DESCENDANTS_ENV, "[]"))
        if isinstance(inherited, list):
            known.update(int(item["pid"]) for item in inherited if isinstance(item, dict))
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        pass
    candidates = {int(pid) for pid, _name in entries if int(pid) > 0}
    candidates.update(
        int(item["pid"]) for item in handle_entries
        if isinstance(item, dict) and str(item.get("pid", "")).isdigit()
    )
    install_dir = os.path.normcase(os.path.abspath(os.fspath(_diagnostic_app_dir)))
    reaped = 0
    for pid in sorted(candidates):
        if pid not in known or pid in updater_lineage or pid == os.getpid():
            log.info("占用 PID %d 非已验证的主程序子进程，不自动结束", pid)
            continue
        image_path = lock_diag.process_image_path(pid)
        normalized = os.path.normcase(os.path.abspath(image_path)) if image_path else ""
        if (
            os.path.dirname(normalized) != install_dir
            or os.path.basename(normalized).casefold() not in _TERMINABLE_PROCESS_IMAGES
        ):
            log.info("占用 PID %d 的可执行文件不属于本次安装的产品进程，保留", pid)
            continue
        created = lock_diag._process_created_ticks(pid)
        if (
            created is None
            or lock_diag._process_created_ticks(pid) != created
            or os.path.normcase(lock_diag.process_image_path(pid)) != normalized
        ):
            log.info("占用 PID %d 身份无法稳定核验，保留", pid)
            continue
        log.warning("自动结束已验证的残留产品进程: %s (PID=%d)", image_path, pid)
        if lock_diag.kill_pid(pid):
            reaped += 1
        else:
            log.warning("结束占用进程 PID %d 未确认成功，继续等待目录可替换", pid)
    return reaped


_original_wait_for_pid_exit = updater_main.wait_for_pid_exit
_original_run = updater_main.run
_original_try_download_from_sources = updater_main.try_download_from_sources


def _best_effort_diagnostic(func, *args, **kwargs):
    """Keep every observability hook outside the updater's decision boundary."""
    try:
        return func(*args, **kwargs)
    except Exception:
        return None


def _record_diagnostic_attempt(*args, **kwargs) -> None:
    _best_effort_diagnostic(diagnostics.record_attempt, *args, **kwargs)


def _persist_diagnostic_failure(*args, **kwargs):
    return _best_effort_diagnostic(diagnostics.persist_failure, *args, **kwargs)


def _retry_workbench(op_desc, func, log, max_retries=None, interval=FILE_LOCK_RETRY_INTERVAL):
    """重试被系统拒绝的文件操作，并在诊断后做一次最终尝试。

    行为与原版一致（重试 PermissionError 与 WinError 5/32，其余 OSError 直接
    抛出）。常规次数耗尽后先运行 Restart Manager 诊断，再执行一次最终操作，
    覆盖“最后一次失败后条件已经解除、但旧实现只诊断不再尝试”的竞态窗口。
    """
    global _blocked_lock
    _blocked_lock = None
    if max_retries is None:
        max_retries = updater_main.FILE_LOCK_RETRY_COUNT
    last_exc: BaseException = OSError("no attempt made")
    for attempt in range(1, max_retries + 1):
        started_ns = time.monotonic_ns()
        try:
            result = func()
        except PermissionError as exc:
            last_exc = exc
            _record_diagnostic_attempt(
                op_desc,
                phase="regular",
                attempt=attempt,
                max_attempts=max_retries,
                started_ns=started_ns,
                outcome="failed",
                exc=exc,
            )
        except OSError as exc:
            # WinError 5 (拒绝访问) / 32 (文件被占用) 同样视为可重试
            if getattr(exc, "winerror", None) in (5, 32):
                last_exc = exc
                _record_diagnostic_attempt(
                    op_desc,
                    phase="regular",
                    attempt=attempt,
                    max_attempts=max_retries,
                    started_ns=started_ns,
                    outcome="failed",
                    exc=exc,
                )
            else:
                _record_diagnostic_attempt(
                    op_desc,
                    phase="regular",
                    attempt=attempt,
                    max_attempts=max_retries,
                    started_ns=started_ns,
                    outcome="failed_non_retryable",
                    exc=exc,
                )
                _flush_logger(log)
                _persist_diagnostic_failure(
                    f"{op_desc}: non_retryable_oserror",
                    exc=exc,
                )
                raise
        else:
            _record_diagnostic_attempt(
                op_desc,
                phase="regular",
                attempt=attempt,
                max_attempts=max_retries,
                started_ns=started_ns,
                outcome="succeeded",
            )
            return result
        if attempt < max_retries:
            log.warning(
                "%s 第 %d/%d 次失败：%s；%.1fs 后重试…",
                op_desc, attempt, max_retries, last_exc, interval,
            )
            time.sleep(interval)
        else:
            log.warning(
                "%s 第 %d/%d 次失败：%s；正在诊断后执行最终重试…",
                op_desc, attempt, max_retries, last_exc,
            )

    diagnosis_started_ns = time.monotonic_ns()
    try:
        diagnosis = lock_diag.diagnose_lockers_for_exception(last_exc)
    except Exception as exc:
        diagnosis = lock_diag.RestartManagerResult(
            status="failed",
            stage="unexpected_exception",
            coverage={"exception": f"{type(exc).__name__}: {exc}"},
        )
    _best_effort_diagnostic(
        diagnostics.record_restart_manager,
        op_desc,
        diagnosis,
        started_ns=diagnosis_started_ns,
    )
    failed_paths = [
        path
        for path in (
            getattr(last_exc, "filename", None),
            getattr(last_exc, "filename2", None),
        )
        if path
    ]
    directory_handles = _best_effort_diagnostic(
        lock_diag.diagnose_directory_handles, failed_paths
    ) or {"status": "failed", "stage": "collector_unavailable", "entries": []}
    access_probe = _best_effort_diagnostic(
        lock_diag.diagnose_path_access, last_exc
    ) or {"classification": "collector_unavailable"}
    process_rows = _best_effort_diagnostic(lock_diag.snapshot_processes) or []
    relevant_processes = _best_effort_diagnostic(
        lock_diag.process_snapshot_details,
        process_rows,
        app_dir=_diagnostic_app_dir,
        image_names=_MANAGED_DESCENDANT_PROCESS_IMAGES,
    ) or []
    handle_entries = list(directory_handles.get("entries", []))
    probe_classification = access_probe.get("classification", "unresolved")
    if handle_entries:
        classification = (
            "directory_handle_found"
            if any(item.get("is_directory") for item in handle_entries)
            else "file_handle_found"
        )
    elif (
        probe_classification
        in {
            "source_delete_access_denied_or_directory_in_use",
            "rename_denied_despite_delete_access",
        }
        and directory_handles.get("inaccessible_process_count", 0)
    ):
        classification = "security_software_or_inaccessible_process_suspected"
    elif probe_classification != "unresolved":
        classification = probe_classification
    elif relevant_processes:
        classification = "product_process_suspected"
    else:
        classification = "access_denied_unresolved"
    access_detail = {
        "classification": classification,
        "directory_handles": directory_handles,
        "access_probe": access_probe,
        "relevant_processes": relevant_processes,
    }
    _best_effort_diagnostic(
        diagnostics.record_access_diagnostic, op_desc, access_detail
    )
    log.info("%s 访问拒绝分类：%s", op_desc, classification)
    entries = diagnosis.entries
    holders = lock_diag.format_lockers(entries) if entries else ""
    if holders:
        log.warning("%s 诊断发现可能使用目标路径的进程：%s", op_desc, holders)
        _best_effort_diagnostic(_reap_orphaned_workers, _diagnostic_app_dir, diagnosis, log)
    elif handle_entries:
        shown = "、".join(
            f"{item.get('process_name') or '未知进程'}(PID {item.get('pid')})"
            for item in handle_entries
        )
        log.warning("%s 目录句柄诊断发现占用：%s", op_desc, shown)
    elif diagnosis.status == "none":
        log.warning(
            "%s Restart Manager 未发现文件占用（源扫描完整=%s，注册文件=%d；目录句柄状态=%s，扫描完整=%s）",
            op_desc,
            diagnosis.coverage.get("source_scan_complete", False),
            diagnosis.coverage.get("registered_file_count", 0),
            directory_handles.get("status", "failed"),
            directory_handles.get("complete", False),
        )
    else:
        log.warning(
            "%s Restart Manager 诊断失败（阶段=%s，返回码=%s）",
            op_desc,
            diagnosis.stage,
            diagnosis.win32_error,
        )

    # SUG passes the translated operation name to its retry callback.
    sug_backup = op_desc == updater_main._tr("备份 {rel}").format(rel="_internal/strange_uta_game")
    if sug_backup:
        _best_effort_diagnostic(
            _reap_verified_product_lockers, entries, handle_entries, log
        )

    log.info("%s 诊断完成，执行最终重试", op_desc)
    final_started_ns = time.monotonic_ns()
    try:
        result = func()
    except PermissionError as exc:
        final_exc: BaseException = exc
    except OSError as exc:
        if getattr(exc, "winerror", None) not in (5, 32):
            _record_diagnostic_attempt(
                op_desc,
                phase="final_after_diagnostics",
                attempt=max_retries + 1,
                max_attempts=max_retries + 1,
                started_ns=final_started_ns,
                outcome="failed_non_retryable",
                exc=exc,
            )
            _flush_logger(log)
            _persist_diagnostic_failure(
                f"{op_desc}: final_non_retryable_oserror",
                exc=exc,
            )
            raise
        final_exc = exc
    else:
        _record_diagnostic_attempt(
            op_desc,
            phase="final_after_diagnostics",
            attempt=max_retries + 1,
            max_attempts=max_retries + 1,
            started_ns=final_started_ns,
            outcome="succeeded",
        )
        log.info("%s 最终重试成功", op_desc)
        return result

    _record_diagnostic_attempt(
        op_desc,
        phase="final_after_diagnostics",
        attempt=max_retries + 1,
        max_attempts=max_retries + 1,
        started_ns=final_started_ns,
        outcome="failed",
        exc=final_exc,
    )
    if sug_backup:
        # Keep the old directory intact while waiting for an external lock to
        # clear. Never write into a loaded DLL merely to probe its availability.
        attempt = 0
        while True:
            attempt += 1
            log.warning("%s 仍被占用，%.1fs 后继续等待并重试", op_desc, interval)
            _flush_logger(log)
            time.sleep(interval)
            try:
                return func()
            except OSError as exc:
                if not isinstance(exc, PermissionError) and getattr(exc, "winerror", None) not in (5, 32):
                    raise
                final_exc = exc
            if attempt % max_retries == 0:
                refreshed = _best_effort_diagnostic(
                    lock_diag.diagnose_lockers_for_exception, final_exc
                )
                refreshed_entries = refreshed.entries if refreshed is not None else []
                paths = [
                    path for path in (
                        getattr(final_exc, "filename", None),
                        getattr(final_exc, "filename2", None),
                    ) if path
                ]
                refreshed_handles = _best_effort_diagnostic(
                    lock_diag.diagnose_directory_handles, paths
                ) or {}
                _best_effort_diagnostic(
                    _reap_verified_product_lockers,
                    refreshed_entries,
                    refreshed_handles.get("entries", []),
                    log,
                )
    _flush_logger(log)
    bundle_path = _persist_diagnostic_failure(
        f"{op_desc}: final_retry_failed",
        exc=final_exc,
        details={
            "restart_manager_status": diagnosis.status,
            "restart_manager_stage": diagnosis.stage,
            "restart_manager_win32_error": diagnosis.win32_error,
            "access_classification": classification,
            "directory_handle_count": len(handle_entries),
        },
    )
    if bundle_path is not None:
        log.error("诊断资料已保存：%s", bundle_path)
    if not entries:
        raise final_exc
    log.error("%s 最终重试仍被系统拒绝；%s", op_desc, holders)
    _blocked_lock = BlockedLockInfo(
        entries=entries,
        detail=holders,
        diagnostic_path=str(bundle_path) if bundle_path is not None else "",
    )
    raise PersistentFileLock(SourceMessage("{error}（{holders}）", error=exception_message(final_exc), holders=holders)) from final_exc


def _flush_logger(log) -> None:
    """Flush current handlers before copying updater.log into a diagnostic bundle."""
    try:
        for handler in log.handlers:
            try:
                handler.flush()
            except Exception:
                pass
    except Exception:
        pass


def _wait_for_pid_exit_workbench(pid, log, timeout=None) -> bool:
    """Wait for the host and reap descendants left behind by its hard-exit fallback."""

    before = lock_diag.snapshot_processes()
    updater_lineage = lock_diag.process_lineage(os.getpid(), before)
    candidates = lock_diag.descendant_processes(
        pid,
        before,
        exclude_pids=updater_lineage,
    )
    inherited_count = 0
    inherited_error = ""
    try:
        inherited = json.loads(os.environ.get(_UPDATE_DESCENDANTS_ENV, "[]"))
        for item in inherited if isinstance(inherited, list) else []:
            entry = lock_diag.ProcessTreeEntry(
                pid=int(item["pid"]),
                parent_pid=int(item.get("parent_pid", pid)),
                image_name=str(item.get("image_name", "")),
            )
            if entry.pid > 0 and entry.pid not in updater_lineage:
                candidates.append(entry)
                inherited_count += 1
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        inherited_error = "invalid_json_or_entry"
        log.warning("主程序子进程交接快照无效，回退到 Updater 实时进程树")
    before_relevant = _best_effort_diagnostic(
        lock_diag.process_snapshot_details,
        before,
        include_pids=(
            set(updater_lineage)
            | {int(pid)}
            | {entry.pid for entry in candidates}
        ),
        app_dir=_diagnostic_app_dir,
        image_names=_MANAGED_DESCENDANT_PROCESS_IMAGES,
    ) or []
    resolved_timeout = (
        updater_main.WAIT_PID_TIMEOUT if timeout is None else timeout
    )
    while not _original_wait_for_pid_exit(pid, log, resolved_timeout):
        log.warning("主程序仍未退出 (PID=%d)，继续等待，不会替换程序文件", pid)
        _flush_logger(log)
    exited = True

    after = lock_diag.snapshot_processes()
    updater_lineage.update(lock_diag.process_lineage(os.getpid(), after))
    merged = {entry.pid: entry for entry in candidates}
    for entry in lock_diag.descendant_processes(
        pid,
        after,
        exclude_pids=updater_lineage,
    ):
        merged[entry.pid] = entry
    after_relevant = _best_effort_diagnostic(
        lock_diag.process_snapshot_details,
        after,
        include_pids=(
            set(updater_lineage)
            | {int(pid)}
            | set(merged)
        ),
        app_dir=_diagnostic_app_dir,
        image_names=_MANAGED_DESCENDANT_PROCESS_IMAGES,
    ) or []

    outcomes: list[dict[str, object]] = []
    # Children first: a parent cannot immediately recreate a child after the
    # latter has been reaped, and the Updater's own bootloader lineage is excluded.
    for entry in reversed(list(merged.values())):
        if entry.pid in updater_lineage or entry.pid == os.getpid():
            continue
        if not updater_main._is_pid_alive(entry.pid):
            outcome = "already_exited"
        else:
            current_name = lock_diag.process_image_name(entry.pid)
            if not current_name:
                outcome = "image_unverified_skipped"
                log.warning("无法验证残留子进程身份，保留并写入诊断: PID=%d", entry.pid)
            elif entry.image_name and current_name.casefold() != entry.image_name.casefold():
                outcome = "pid_reused_skipped"
            elif current_name.casefold() == _HOST_IMAGE:
                # A second editor opened by this host can have unsaved work.
                # Only a confirmed frozen worker may be reaped automatically.
                stamp = next((row.get("created_filetime") for row in before_relevant
                              if row["pid"] == entry.pid), None)
                if _diagnostic_app_dir and _best_effort_diagnostic(
                    lock_diag.reap_orphaned_worker, entry.pid,
                    Path(_diagnostic_app_dir) / PRIMARY_APP_EXE_NAME, stamp,
                ):
                    outcome = "terminated"
                else:
                    outcome = "unverified_worker_skipped"
            elif current_name.casefold() not in _MANAGED_DESCENDANT_PROCESS_IMAGES:
                outcome = "unmanaged_process_skipped"
                log.warning(
                    "主程序退出后仍有未识别子进程，保留并写入诊断: %s (PID=%d)",
                    current_name, entry.pid,
                )
            else:
                log.warning(
                    "主程序退出后仍有子进程存活，正在结束: %s (PID=%d)",
                    current_name, entry.pid,
                )
                if lock_diag.kill_pid(entry.pid):
                    outcome = "terminated"
                else:
                    # TerminateProcess may need longer than kill_pid's first wait.
                    # Keep waiting, including when querying the image temporarily
                    # fails; only a different image is evidence of PID reuse.
                    while updater_main._is_pid_alive(entry.pid):
                        image_name = lock_diag.process_image_name(entry.pid)
                        if image_name and image_name.casefold() != current_name.casefold():
                            break
                        log.warning(
                            "受控子进程仍未退出: %s (PID=%d)，继续等待",
                            current_name, entry.pid,
                        )
                        _flush_logger(log)
                        _original_wait_for_pid_exit(entry.pid, log, resolved_timeout)
                    outcome = "exited_after_wait"
        outcomes.append(
            {
                "pid": entry.pid,
                "parent_pid": entry.parent_pid,
                "image_name": entry.image_name,
                "outcome": outcome,
            }
        )

    _best_effort_diagnostic(
        diagnostics.record_process_cleanup,
        {
            "parent_pid": int(pid),
            "parent_exited": bool(exited),
            "updater_lineage": sorted(updater_lineage),
            "inherited_candidate_count": inherited_count,
            "inherited_snapshot_error": inherited_error,
            "candidate_count": len(merged),
            "before_relevant_processes": before_relevant,
            "after_relevant_processes": after_relevant,
            "processes": outcomes,
        },
    )
    terminated = sum(item["outcome"] == "terminated" for item in outcomes)
    log.info(
        "主程序子进程清理完成：候选 %d，结束 %d，延长等待 %d",
        len(outcomes),
        terminated,
        sum(item["outcome"] == "exited_after_wait" for item in outcomes),
    )
    return exited


def _path_lexists(path) -> bool:
    """Like Path.exists(), but also true for broken links/reparse-point entries."""
    return os.path.lexists(os.fspath(path))


def _remove_stale_backup(path, log, label: str) -> tuple[bool, str]:
    """Remove one stale backup and verify that the destination is really free."""
    if not _path_lexists(path):
        return True, ""

    log.info("清理旧备份目标: %s", path)

    def remove_once() -> None:
        if not _path_lexists(path):
            return
        if path.is_symlink() or not path.is_dir():
            path.unlink()
        else:
            shutil.rmtree(str(path), ignore_errors=False)

    try:
        _retry_workbench(SourceMessage("清理旧备份目标 {label}", label=label), remove_once, log)
    except OSError as exc:
        message = SourceMessage("清理旧备份目标 {label} 失败: {error}", label=label, error=exception_message(exc))
        log.error("%s", message)
        return False, message

    if _path_lexists(path):
        message = SourceMessage("清理旧备份目标 {label} 失败: 删除操作结束后目标仍然存在", label=label)
        log.error("%s", message)
        _flush_logger(log)
        _persist_diagnostic_failure(
            f"清理旧备份目标 {label}: verification_failed",
            extra_paths=[path],
            details={"message": message},
        )
        return False, message
    return True, ""


#: Discovery already fetched by the self-update preflight: ``(target_tag, found)``.
#: Reused by the normal run so the signed manifest is downloaded only once.
_prefetched_discovery = None


def _take_prefetched_discovery(args):
    global _prefetched_discovery
    value = _prefetched_discovery
    _prefetched_discovery = None
    if value is None:
        return None
    tag, found = value
    if str(getattr(args, "target_tag", "") or "") != tag:
        return None
    return found


def _try_fetch_manifest_workbench(args, log):
    """只认签名 v2 清单；拿不到就走全量，不再回退 v1 part 清单。

    - v2 资产缺失（``not_found``）：返回 None，SUG 的 ``run()`` 走全量下载。
    - 清单存在但不可信：把本次 tag 钉死为全量并返回 None，绝不让损坏或降级的
      清单进入差分。
    """
    if args.target_tag and os.environ.get("KROK_UPDATE_FULL_ONLY_TAG") == args.target_tag:
        return None
    from krok_helper.updater_app import v2_bridge
    from krok_helper.updater_v2 import discovery as v2_discovery

    logger = log or logging.getLogger("sug.updater")
    reused = _take_prefetched_discovery(args)
    if reused is not None:
        logger.info("[v2] 复用自更新预检拉取的签名清单（v%s）", reused.manifest.version)
        return v2_bridge.legacy_stub(reused)
    try:
        found = v2_discovery.discover(args, logger)
    except v2_discovery.DiscoveryError as exc:
        message = str(exc)
        if message.startswith("not_found"):
            logger.info("[v2] 未发现可用 v2 清单，本次走全量更新：%s", message)
        else:
            logger.warning("[v2] v2 清单不可信，本版本直接回退完整包：%s", message)
            os.environ[v2_discovery.FULL_ONLY_TAG_ENV] = args.target_tag
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("[v2] v2 清单探测异常，本版本直接回退完整包：%s", exc)
        os.environ[v2_discovery.FULL_ONLY_TAG_ENV] = args.target_tag
        return None
    return v2_bridge.legacy_stub(found)


def _recover_incremental_target(args, error: TargetAccessError, log, *, auto_retry=True) -> bool:
    """Diagnose the exact target and stay on the staged delta until retry or close."""
    path = error.path
    log.warning("[v2] 目标文件被占用或不可写：%s", path.name)
    started = time.monotonic_ns()
    diagnosis = _best_effort_diagnostic(lock_diag.diagnose_lockers, [path])
    if diagnosis is None:
        diagnosis = lock_diag.RestartManagerResult(status="failed", stage="exception")
    diagnostics.record_restart_manager(str(path), diagnosis, started_ns=started)
    entries = diagnosis.entries
    if entries:
        log.warning("[v2] %s", lock_diag.format_lockers(entries))
        _best_effort_diagnostic(_reap_orphaned_workers, args.app_dir, diagnosis, log)
    _flush_logger(log)
    _persist_diagnostic_failure(
        "incremental_target_access", exc=error.__cause__ or error, extra_paths=[path]
    )
    # A transient lock can clear during diagnosis. Do not spin indefinitely
    # rehashing the installation if another program keeps reopening the file.
    if auto_retry:
        try:
            probe_target(path)
            return True
        except OSError:
            pass
    prompt = getattr(args, "retry_target", None)
    if prompt is not None and prompt(path.name, entries):
        return True
    log.error("[v2] 文件仍不可写，已停止更新，未下载完整包。")
    return False


def _run_incremental_workbench(args, manifest, work_dir, log):
    """可恢复的占用在增量路径内重试，其他非零结果保留全量兜底。"""
    global _blocked_lock
    from krok_helper.updater_v2 import runner as v2_runner

    retried = set()

    def recover(error):
        first = error.path not in retried
        retried.add(error.path)
        return _recover_incremental_target(args, error, log, auto_retry=first)

    rc = v2_runner.run_v2_update(args, manifest, work_dir, log, recover)
    if rc == 0:
        return 0
    # Do not let SUG's full fallback write the adapted v2 stub as the local
    # part manifest: an empty part table makes the next run re-evaluate.
    manifest["parts"] = {}
    _blocked_lock = None
    _flush_logger(log)
    _persist_diagnostic_failure(
        "incremental_v2_update_failed",
        extra_paths=[getattr(args, "app_dir", "")],
        details={"exit_code": rc},
    )
    return rc


# ───────────────────────── 占用进程恢复弹窗 ─────────────────────────


def _classify_lock_entries(entries):
    """把 RM 占用名单分为「可由更新器结束」与「只展示不结束」两组。

    只有能查到真实镜像名、且镜像名属于本程序白名单的进程可结束。RM 友好名
    可本地化、也不能证明进程身份，查询不到镜像路径时必须保守地只展示。
    """
    from krok_helper.updater_app.language import ui_text

    killable = []
    blocked = []
    own_pid = os.getpid()
    for pid, name in entries:
        if pid == own_pid:
            continue
        image = lock_diag.process_image_name(pid)
        image = os.path.basename(image).lower() if image else ""
        if not image:
            blocked.append((pid, name or ui_text("未知进程"), ""))
            continue
        if image in _TERMINABLE_PROCESS_IMAGES:
            killable.append((pid, name or image, image))
        else:
            blocked.append((pid, name or image, image))
    return killable, blocked


def _restart_update_worker(win) -> bool:
    """用 run_gui 时记录的 (args, run_func) 重建 worker 并重新执行更新。"""
    if _retry_context is None:
        return False
    args, run_func = _retry_context
    from PyQt6.QtCore import Qt

    from updater_app import gui as updater_gui

    # 与 run_gui 内部一致的日志桥接（格式串为 gui.py 的镜像）
    bridge = updater_gui._SignalBridge(win)
    handler = updater_gui._SignalLogHandler(bridge)
    handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s %(message)s", "%H:%M:%S"))
    bridge.log_signal.connect(win.append_log, Qt.ConnectionType.QueuedConnection)

    worker = updater_gui._UpdaterWorker(args, run_func, handler)
    worker.finished.connect(win.on_finished, Qt.ConnectionType.QueuedConnection)
    # 钉住引用防止 Qt 对象被 GC
    win._workbench_retry_artifacts = (bridge, handler, worker)

    win._running = True
    for name in ("_workbench_open_diagnostics", "_workbench_copy_diagnostics"):
        button = getattr(win, name, None)
        if button is not None:
            button.hide()
    try:
        win._btn.setText(updater_gui._tr("取消更新"))
    except Exception:
        pass
    worker.start()
    return True


def _offer_lock_recovery(win) -> bool:
    """在 GUI 线程展示占用进程清单，可选结束可结束的进程后重试更新。

    返回 True 表示用户选择了重试且 worker 已重启（调用方跳过默认失败收尾）。
    恢复流程自身的任何异常都吞掉并退回默认失败展示——恢复手段不能变成新的
    故障源。
    """
    info = _blocked_lock
    if info is None or not info.entries:
        return False

    from krok_helper.updater_app.language import append_ui_log, ui_text

    killable, blocked = _classify_lock_entries(info.entries)
    lines = "\n".join(ui_text("{name}（PID {pid}）", name=name, pid=pid) for pid, name in info.entries)
    if info.diagnostic_path:
        lines += "\n" + ui_text("诊断资料：{path}", path=info.diagnostic_path)
    blocked_note = ""
    if blocked:
        shown = ui_text("、").join(name for _pid, name, _image in blocked)
        blocked_note = "\n" + ui_text("以下进程不会被更新器结束：{names}。", names=shown)

    if killable:
        retry_label = ui_text("结束占用进程并重试")
        informative_text = None  # 弹窗默认文案
    else:
        retry_label = ui_text("重试")
        informative_text = ui_text("占用方不适合由更新器结束。\n请重启电脑后再次尝试更新。")

    from krok_helper.updater_app import lock_dialog

    dialog = lock_dialog.LockRecoveryDialog(
        ui_text("目录重命名被系统拒绝；检测到以下程序可能正在使用相关文件："),
        lines + blocked_note,
        retry_label,
        parent=win,
        informative_text=informative_text,
    )
    dialog.exec()

    if not dialog.retry_requested:
        return False
    for pid, name, _image in killable:
        append_ui_log(win, "正在结束占用进程：{name}（PID {pid}）", name=name, pid=pid)
        if not lock_diag.kill_pid(pid):
            append_ui_log(win, "结束 {name}（PID {pid}）失败，将直接重试更新", name=name, pid=pid)
    append_ui_log(win, "正在重试更新…")
    return _restart_update_worker(win)


def _open_latest_diagnostic_bundle() -> None:
    path = diagnostics.latest_bundle_path()
    if path is None:
        return
    try:
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
    except Exception:
        pass


def _copy_latest_diagnostic_path() -> None:
    path = diagnostics.latest_bundle_path()
    if path is None:
        return
    try:
        from PyQt6.QtWidgets import QApplication

        QApplication.clipboard().setText(str(path))
    except Exception:
        pass


def _show_diagnostic_actions(win) -> None:
    """Expose the persisted bundle without making GUI recovery failure fatal."""
    path = diagnostics.latest_bundle_path()
    if path is None:
        return
    try:
        from qfluentwidgets import PushButton
        from krok_helper.updater_app.language import append_ui_log, ui_text

        open_button = getattr(win, "_workbench_open_diagnostics", None)
        copy_button = getattr(win, "_workbench_copy_diagnostics", None)
        if open_button is None or copy_button is None:
            root_layout = win.layout()
            bottom_layout = root_layout.itemAt(root_layout.count() - 1).layout()
            open_button = PushButton(ui_text("打开诊断目录"), win)
            copy_button = PushButton(ui_text("复制诊断路径"), win)
            open_button.setMinimumWidth(120)
            copy_button.setMinimumWidth(120)
            open_button.clicked.connect(_open_latest_diagnostic_bundle)
            copy_button.clicked.connect(_copy_latest_diagnostic_path)
            bottom_layout.insertWidget(0, open_button)
            bottom_layout.insertWidget(1, copy_button)
            win._workbench_open_diagnostics = open_button
            win._workbench_copy_diagnostics = copy_button
        open_button.setToolTip(str(path))
        copy_button.setToolTip(str(path))
        open_button.show()
        copy_button.show()
        append_ui_log(win, "诊断资料已保存：{path}", path=path)
    except Exception:
        pass


class _WorkbenchProductFilter(logging.Filter):
    """Replace SUG's hard-coded updater brand in all workbench log outputs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = record.msg.replace(
                "StrangeUtaGame Updater",
                "Lin-K Lyrics Updater",
            )
        return True


_original_cleanup_temp_workdir = updater_main._cleanup_temp_workdir
_original_apply_update = updater_main.apply_update

# Linux 包（4.5.0 起）的可执行文件没有后缀，也不带 D2D sidecar。
_IS_WINDOWS = sys.platform == "win32"
_IS_LINUX = sys.platform.startswith("linux")
_EXE_SUFFIX = ".exe" if _IS_WINDOWS else ""
PRIMARY_APP_EXE_NAME = "Lin-K Lyrics" + _EXE_SUFFIX
# 改名前的主程序名。全量更新路径必须与新版主程序一起回写（详见
# _apply_workbench_update），否则存量客户端的下一次更新会按旧文件名校验失败。
LEGACY_APP_EXE_NAME = "Karaoke Studio.exe"
# Direct2D 渲染 sidecar 的停发登记在 ``retired_files.RETIRED_ROOT_FILES``（见
# docs/auto_update.md §8.2）：包里不再带它时，全量安装会把安装里的旧副本删掉。
# Skia sidecar（4.5.0 起随包并默认启用），Windows 还需要旁边的 ICU 数据。
SKIA_RENDERER_EXE_NAME = "krok_skia_subtitle_renderer" + _EXE_SUFFIX
SKIA_ICU_DATA_NAME = "icudtl.dat"
# 根目录 app-local VC++ 运行时（4.5.0 起），sidecar 优先加载它们而非系统旧版本。
ROOT_VC_RUNTIME_NAMES = (
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "vcruntime140.dll",
    # 只有 x64 版；ARM64 程序不会导入它，ARM64 包里没有。
    *(() if process_arch() == "arm64" else ("vcruntime140_1.dll",)),
)
#: 全量包根目录里必须存在、由本函数回写的产品文件（主程序由通用逻辑回写）。
REQUIRED_ROOT_PAYLOAD = (
    (PRIMARY_APP_EXE_NAME, SKIA_RENDERER_EXE_NAME, SKIA_ICU_DATA_NAME, *ROOT_VC_RUNTIME_NAMES)
    if _IS_WINDOWS
    else (PRIMARY_APP_EXE_NAME, SKIA_RENDERER_EXE_NAME)
)
#: 停发根文件名单与回收逻辑按平台定义在 ``retired_files``（Windows/Linux 共用）。
#: 本地已安装文件表（v2 清单）；启动钩子用它判断某个根文件是否仍随包发布。
LOCAL_V2_MANIFEST_NAME = ".installed_manifest_v2.json"


def _close_logger_handlers(logger: logging.Logger) -> None:
    """Detach and close handlers left by a previous updater attempt."""
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.flush()
        except Exception:
            pass
        try:
            handler.close()
        except Exception:
            pass


def _archive_previous_log(log_path) -> bool:
    """Archive a non-empty updater.log before a new attempt starts."""
    try:
        if not log_path.is_file() or log_path.stat().st_size == 0:
            return True
        history_dir = log_path.parent / _LOG_HISTORY_DIR_NAME
        history_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        archived = history_dir / f"updater-{stamp}-pid{os.getpid()}.log"
        os.replace(str(log_path), str(archived))

        history = sorted(
            history_dir.glob("updater-*.log"),
            key=lambda item: (item.stat().st_mtime_ns, item.name),
            reverse=True,
        )
        for stale in history[_LOG_HISTORY_KEEP_COUNT:]:
            try:
                stale.unlink()
            except OSError:
                pass
        return True
    except OSError:
        return False


def _setup_workbench_logger(log_path):
    logger = logging.getLogger("sug.updater")
    _close_logger_handlers(logger)
    archived = _archive_previous_log(log_path)

    logger.setLevel(logging.INFO)
    formatter = logging.Formatter(updater_main.LOG_FORMAT, updater_main.DATE_FORMAT)

    console = logging.StreamHandler(stream=sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(formatter)
    logger.addHandler(console)

    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        # If archiving was blocked, append rather than destroy the only copy.
        file_handler = logging.FileHandler(
            str(log_path),
            mode="w" if archived else "a",
            encoding="utf-8",
        )
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError:
        pass

    if not any(isinstance(item, _WorkbenchProductFilter) for item in logger.filters):
        logger.addFilter(_WorkbenchProductFilter())
    if not archived:
        logger.warning("无法归档上一份 updater.log，本次日志将追加写入以避免丢失")
    return logger


def _run_with_diagnostics(args, run_func, *run_args, **run_kwargs):
    """Run one updater attempt with a non-interfering diagnostic session."""
    global _diagnostic_app_dir, _diagnostic_host_pid
    _diagnostic_app_dir = getattr(args, "app_dir", None)
    _diagnostic_host_pid = getattr(args, "pid", None)
    _best_effort_diagnostic(diagnostics.begin_session, args)
    try:
        code = run_func(args, *run_args, **run_kwargs)
    except Exception as exc:
        log = logging.getLogger("sug.updater")
        log.exception("更新器发生未处理异常")
        _flush_logger(log)
        _best_effort_diagnostic(diagnostics.finish_session, 99, exc=exc)
        _flush_logger(log)
        _diagnostic_app_dir = None
        _diagnostic_host_pid = None
        return 99
    except BaseException as exc:
        _best_effort_diagnostic(diagnostics.finish_session, 99, exc=exc)
        _diagnostic_app_dir = None
        _diagnostic_host_pid = None
        raise
    _best_effort_diagnostic(diagnostics.finish_session, code)
    _flush_logger(logging.getLogger("sug.updater"))
    _diagnostic_app_dir = None
    _diagnostic_host_pid = None
    return code


def _cleanup_workbench_temp_workdir(work_dir, keep_parts_version: str = "") -> None:
    """Preserve the self-update full-package handoff while cleaning stale files.

    ``download/`` may hold a full package downloaded by the Updater self-update
    preflight (marked with ``.reuse-full-<version>``); it is handed off across
    the temporary cleanup so the re-executed Updater can verify its hash and
    reuse it.  ``keep_parts_version`` is kept because SUG's ``run()`` passes it
    as a keyword; v1 part caches no longer exist.
    """
    global _blocked_lock
    _blocked_lock = None  # run() 开头会调用本函数，顺带复位上一次运行的占用记录

    work_dir = Path(work_dir)
    # v1 part 缓存不再有任何复用路径，启动时直接回收（含旧版本残留）。
    parts_dir = work_dir / "parts"
    if parts_dir.is_dir():
        shutil.rmtree(str(parts_dir), ignore_errors=True)

    full_dir = work_dir / "download"
    full_handoff = work_dir / "download.handoff"
    full_marker = full_dir / f".reuse-full-{keep_parts_version}" if keep_parts_version else None
    full_preserved = False
    if full_marker is not None and full_marker.is_file():
        if full_handoff.exists():
            shutil.rmtree(str(full_handoff), ignore_errors=True)
        try:
            full_dir.rename(full_handoff)
            full_preserved = True
        except OSError:
            full_preserved = False

    try:
        _original_cleanup_temp_workdir(work_dir, keep_parts_version=keep_parts_version)
    finally:
        if full_preserved:
            try:
                if full_dir.exists():
                    shutil.rmtree(str(full_dir), ignore_errors=True)
                full_handoff.rename(full_dir)
                # Consume the marker: a later run must not preserve a stale zip.
                full_marker.unlink(missing_ok=True)
            except OSError:
                pass


def _replace_root_payload_file(source: Path, app_dir: Path, log) -> tuple[bool, str]:
    """rename-first 替换一个根目录文件。

    Windows 允许 rename 运行中的 exe、不允许 delete/overwrite：先把旧文件挪成
    ``.old`` 再写入新文件，即使旧进程仍占着旧镜像也能让新文件落位。残留的
    ``.old`` 由下次启动的 ``_cleanup_old_files`` / 下次更新的 stale 清理回收。
    """

    dest = app_dir / source.name
    backup = app_dir / (source.name + ".old")
    ok, error = _remove_stale_backup(backup, log, source.name + ".old")
    if not ok:
        return False, error
    if dest.exists():
        try:
            _retry_workbench(
                SourceMessage("备份 {rel}", rel=source.name),
                lambda d=dest, b=backup: os.rename(str(d), str(b)),
                log,
            )
        except OSError as exc:
            _flush_logger(log)
            _persist_diagnostic_failure(
                f"full_update_backup_{source.name}_failed",
                exc=exc,
                extra_paths=[dest, backup],
            )
            return False, SourceMessage("备份 {rel} 失败: {error}", rel=source.name, error=exception_message(exc))
    try:
        _retry_workbench(
            SourceMessage("写入 {rel}", rel=source.name),
            lambda s=source, d=dest: shutil.copy2(str(s), str(d)),
            log,
        )
    except OSError as exc:
        _flush_logger(log)
        _persist_diagnostic_failure(
            f"full_update_write_{source.name}_failed",
            exc=exc,
            extra_paths=[source, dest],
        )
        if backup.exists():
            # copy2 中途失败可能已创建半成品目标：先删残留再恢复备份（与 SUG
            # apply_update 的回滚同口径）。删除失败时保留 .old 供手动恢复。
            try:
                if dest.exists():
                    dest.unlink()
                os.rename(str(backup), str(dest))
            except OSError as rollback_exc:
                log.error(
                    "回滚 %s 失败: %s（备份保留在 %s）", source.name, rollback_exc, backup
                )
        return False, SourceMessage("写入 {rel} 失败: {error}", rel=source.name, error=exception_message(exc))
    try:
        if backup.exists():
            backup.unlink()
    except OSError as exc:
        log.warning("清理备份 %s 失败（不影响更新结果）: %s", backup.name, exc)
    log.info("已写入 %s", source.name)
    return True, ""


def _replace_root_payload_dir(source: Path, app_dir: Path, log) -> tuple[bool, str]:
    """整目录替换一个包内顶层目录（如 ``qml``），旧内容随 ``.old`` 回收。

    与 ``_internal`` 同口径：旧目录先 rename 成 ``<name>.old``（Windows 允许
    rename 被占用文件所在的目录），再复制新目录；复制失败时删掉半成品并恢复
    备份。成功后的 ``.old`` 由下次启动的 ``_cleanup_old_files`` 回收。
    """

    dest = app_dir / source.name
    backup = app_dir / (source.name + ".old")
    ok, error = _remove_stale_backup(backup, log, source.name + ".old")
    if not ok:
        return False, error
    if _path_lexists(dest):
        try:
            _retry_workbench(
                SourceMessage("备份 {rel}", rel=source.name),
                lambda d=dest, b=backup: os.rename(str(d), str(b)),
                log,
            )
        except OSError as exc:
            _flush_logger(log)
            _persist_diagnostic_failure(
                f"full_update_backup_{source.name}_failed",
                exc=exc,
                extra_paths=[dest, backup],
            )
            return False, SourceMessage("备份 {rel} 失败: {error}", rel=source.name, error=exception_message(exc))
    try:
        _retry_workbench(
            SourceMessage("写入 {rel}", rel=source.name),
            lambda s=source, d=dest: shutil.copytree(str(s), str(d)),
            log,
        )
    except OSError as exc:
        _flush_logger(log)
        _persist_diagnostic_failure(
            f"full_update_write_{source.name}_failed",
            exc=exc,
            extra_paths=[source, dest],
        )
        if _path_lexists(backup):
            try:
                if _path_lexists(dest):
                    shutil.rmtree(str(dest))
                os.rename(str(backup), str(dest))
            except OSError as rollback_exc:
                log.error(
                    "回滚 %s 失败: %s（备份保留在 %s）", source.name, rollback_exc, backup
                )
        return False, SourceMessage("写入 {rel} 失败: {error}", rel=source.name, error=exception_message(exc))
    log.info("已写入 %s/", source.name)
    return True, ""


_LEGACY_SHORTCUT_MIGRATE_PS = r"""
$ErrorActionPreference = 'Stop'
$legacy = $env:KROK_MIGRATE_LEGACY_EXE
$primary = $env:KROK_MIGRATE_PRIMARY_EXE
if (-not $legacy -or -not $primary) { exit 3 }
try { $sh = New-Object -ComObject WScript.Shell } catch { exit 2 }
$legacyName = [IO.Path]::GetFileName($legacy)
$legacyDir = [IO.Path]::GetDirectoryName($legacy)
$dirs = @(
    [Environment]::GetFolderPath('Desktop'),
    [Environment]::GetFolderPath('CommonDesktopDirectory'),
    [Environment]::GetFolderPath('Programs'),
    [Environment]::GetFolderPath('CommonPrograms')
)
if ($env:APPDATA) {
    # QuickLaunch 不是 SpecialFolder 枚举成员，只能从 %APPDATA% 拼。
    $ql = Join-Path $env:APPDATA 'Microsoft\Internet Explorer\Quick Launch'
    $dirs += $ql
    $dirs += (Join-Path $ql 'User Pinned\TaskBar')
}
$seen = @{}
foreach ($d in $dirs) {
    if (-not $d -or -not (Test-Path -LiteralPath $d) -or $seen.ContainsKey($d)) { continue }
    $seen[$d] = $true
    Get-ChildItem -LiteralPath $d -Filter *.lnk -Recurse -Force -ErrorAction SilentlyContinue | ForEach-Object {
        try {
            $s = $sh.CreateShortcut($_.FullName)
            $t = $s.TargetPath
            if (-not $t) { return }
            $resolved = $t
            try { $resolved = (Resolve-Path -LiteralPath $t -ErrorAction Stop).Path } catch { }
            $match = [string]::Equals($resolved, $legacy, [StringComparison]::OrdinalIgnoreCase)
            if (-not $match) {
                $match = ([string]::Equals([IO.Path]::GetFileName($t), $legacyName, [StringComparison]::OrdinalIgnoreCase)) -and ([string]::Equals([IO.Path]::GetDirectoryName($resolved), $legacyDir, [StringComparison]::OrdinalIgnoreCase))
            }
            if ($match) {
                $s.TargetPath = $primary
                $icon = $s.IconLocation
                if ($icon -and ($icon -like ('*' + $legacyName + '*'))) { $s.IconLocation = $primary }
                $s.Save()
            }
        } catch { }
    }
}
exit 0
"""


def _migrate_legacy_shortcuts(app_dir, log) -> bool:
    """把指向旧名主程序 EXE 的快捷方式/固定图标原地改指到新名（轻量迁移）。

    覆盖桌面（用户/公共）、开始菜单程序组（用户/公共）、快速启动与任务栏固定
    目录，用 PowerShell WScript.Shell COM 改写 .lnk 的 TargetPath（IconLocation
    引用旧名时一并更新）；匹配口径为「解析后全路径等于旧名 EXE」并辅以「同目录
    同文件名」兜底，容纳大小写/8.3 路径变体，不碰指向其他安装的快捷方式。

    返回 True 表示扫描已完成（无论改了几个）；False 表示迁移工具本身没跑起来
    （PowerShell 缺失/被拒/超时）。返回值只用于日志与测试观测——产品决策是
    宁可留个别坏快捷方式也不留旧名副本，调用方**不据此阻断清理**，只会照常
    删除旧名副本；此时指向旧名的快捷方式失效，用户重建一次即可。
    """

    if sys.platform != "win32":
        return True
    root = Path(app_dir)
    env = os.environ.copy()
    env["KROK_MIGRATE_LEGACY_EXE"] = str(root / LEGACY_APP_EXE_NAME)
    env["KROK_MIGRATE_PRIMARY_EXE"] = str(root / PRIMARY_APP_EXE_NAME)
    try:
        proc = subprocess.run(  # noqa: S603
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                _LEGACY_SHORTCUT_MIGRATE_PS,
            ],
            env=env,
            capture_output=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning(
            "旧名快捷方式迁移未能执行（%s）；仍按既定策略清理旧名副本，旧名快捷方式可能失效",
            exc,
        )
        return False
    if proc.returncode != 0:
        log.warning(
            "旧名快捷方式迁移脚本退出码 %s；仍按既定策略清理旧名副本，旧名快捷方式可能失效",
            proc.returncode,
        )
        return False
    log.info("旧名快捷方式迁移扫描完成")
    return True


def _cleanup_legacy_main_exe(app_dir, app_exe, log) -> None:
    """新版本成功拉起后迁移/移除旧名主程序副本（改名迁移收尾，见 docs/auto_update.md §8.1）。

    仅当本次更新按新名（``--app-exe Lin-K Lyrics.exe``，新版主程序固定传新名）执行时
    清理；存量客户端传上来的仍是旧名，副本必须原样保留给它的下一次更新。安全闸只有
    一道：新名入口必须已存在——旧名可能是该安装唯一可运行入口（如降级旧 Updater 的
    全量更新只回写了旧名），没有新入口兜底时绝不删除。

    删除旧名本体前先尽力把指向它的快捷方式迁移到新名
    （:func:`_migrate_legacy_shortcuts`），迁移失败**不阻断清理**——产品决策：
    宁可留个别坏快捷方式也不留旧名副本，坏快捷方式用户重建一次即可。删除本身
    纯 best-effort：失败（罕见：旧名镜像仍被另一实例占用）时降级 rename 成
    ``.old`` 交给下次更新的同一清理回收，绝不让清理失败影响更新结果。
    """

    if app_exe != PRIMARY_APP_EXE_NAME:
        return
    root = Path(app_dir)
    if not (root / PRIMARY_APP_EXE_NAME).is_file():
        log.info("新名主程序 %s 不存在，跳过旧名副本清理（保留可用入口）", PRIMARY_APP_EXE_NAME)
        return
    # 先清 .old 残留再动本体：本体的 rename 兜底目标是 .old，得先腾出位置。
    victims = sorted(root.glob(LEGACY_APP_EXE_NAME + ".old*"), key=lambda p: p.name)
    victims.append(root / LEGACY_APP_EXE_NAME)
    if not any(_path_lexists(victim) for victim in victims):
        return
    if _path_lexists(root / LEGACY_APP_EXE_NAME):
        _migrate_legacy_shortcuts(root, log)
    for victim in victims:
        if not _path_lexists(victim):
            continue
        last_exc: OSError | None = None
        for _ in range(3):
            try:
                victim.unlink()
                last_exc = None
                break
            except OSError as exc:
                last_exc = exc
                time.sleep(1.0)
        if last_exc is None:
            log.info("已清理旧名主程序副本: %s", victim.name)
            continue
        # Windows 不允许删除运行中的镜像、但允许 rename：挪成 .old 让下次更新的
        # 同一清理路径回收（SUG _cleanup_old_files 因旧名本体已不存在不会动它）。
        try:
            os.rename(str(victim), str(victim) + ".old")
            log.info("旧名主程序副本 %s 仍被占用，已暂存为 .old 待下次清理", victim.name)
        except OSError:
            log.warning(
                "清理旧名主程序副本 %s 失败（不影响更新结果）: %s", victim.name, last_exc
            )


def _cleanup_backup_residue(app_dir, log) -> None:
    """成功拉起后兜底回收 rename-first 安装遗留的 ``*.bak`` 备份。

    v2 ``install_staged`` 与旧的 part 安装都把旧 target 改名 ``<target>.bak``，
    成功后只做一次裸删除：被杀软瞬时扫描或残留实例占着镜像时删除失败，而失败
    不影响更新成功。SUG 的 ``_cleanup_old_files`` 只清 ``*.old``，所以这些
    ``.bak`` 只能由本挂钩回收。与 ``_cleanup_legacy_main_exe`` 同一启动挂钩、
    同一尽力而为口径，覆盖差分/全量/已是最新三条路径。

    扫描范围与安全策略见 ``krok_helper.updater.backups``：仅当同名本体存在时
    才删除（本体缺失说明上次会话半途而废，备份可能是唯一可恢复副本），带短
    重试；仍失败只记日志等下次会话再试，绝不影响更新结果。
    """
    for victim in stale_backup_paths(app_dir):
        if not _path_lexists(victim.with_suffix("")):
            log.info("保留备份残留（对应本体不存在，可能上次更新未完成）: %s", victim.name)
            continue
        last_exc = remove_with_retries(victim)
        if last_exc is None:
            log.info("已清理更新备份残留: %s", victim.name)
        else:
            log.warning(
                "清理备份残留 %s 失败（不影响更新结果，下次更新会话重试）: %s",
                victim.name,
                last_exc,
            )


def _remove_retired_root_files(app_dir: Path, new_root: Path, log) -> None:
    """全量安装后删除新包不再随包发布的根文件（名单与回收在 ``retired_files``）。"""

    remove_retired_root_files(app_dir, new_root, log)


def _installed_file_table(app_dir: Path, internal_name: str = "_internal"):
    """读取本地 v2 清单的文件表；缺失或损坏时返回 ``None``。"""

    path = Path(app_dir) / internal_name / LOCAL_V2_MANIFEST_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    files = data.get("files") if isinstance(data, dict) else None
    return files if isinstance(files, dict) else None


def _remove_retired_root_files_on_startup(app_dir, internal_name, log) -> None:
    """启动钩子：给增量/「已是最新」路径补一次停发文件回收。

    全量安装路径已按包对照删过（``_remove_retired_root_files``），且全量结束会删掉
    本地 v2 清单，所以这个钩子实际覆盖的是：

    * 走 v2 差分更新后，旧版本遗留、而签名索引的 ``removed`` 没覆盖到的根文件
      （``removed`` 只清理清单内的文件）；
    * 「已是最新」启动时，安装里仍然存在的历史残留。

    清单仍列出该名字 → 当前版本照常随包发布，保留；清单不存在（例如从旧
    Updater 升上来的安装）→ 不做任何删除，留给下一次全量更新处理。
    """

    files = _installed_file_table(app_dir, internal_name)
    if files is None:
        return
    for name in RETIRED_ROOT_FILES:
        if name in files:
            continue
        _delete_retired_root_file(app_dir, name, log)


def _apply_workbench_update(app_dir, app_exe, internal_name, new_root, log):
    """Replace the package's full root payload, not only the ``--app-exe`` entry.

    SUG's generic full-package updater writes back only the EXE named by
    ``--app-exe`` plus ``_internal`` and the Updater self-update.  The workbench
    package root also carries the renamed/legacy main-EXE pair and the GPU
    sidecar; skipping them produced silently mixed installs (new Python code +
    stale ``krok_subtitle_renderer.exe`` → every GPU configure rejected as
    "unsupported Render IR schema").  After the generic apply succeeds, every
    remaining root-level EXE is copied with rename-first semantics so a
    still-running old image cannot block the replacement.
    """

    # Validate the package before touching any recovery backup.  The generic
    # implementation performs the same validation, but its cleanup silently
    # ignores failures and then continues into rename.
    if not (new_root / app_exe).is_file():
        error = SourceMessage("更新包中找不到 {app_exe}", app_exe=app_exe)
        _persist_diagnostic_failure(
            "full_update_package_validation_failed",
            extra_paths=[new_root / app_exe],
            details={"error": error},
        )
        return False, error
    if not (new_root / internal_name).is_dir():
        error = SourceMessage("更新包中找不到 {internal_name}/", internal_name=internal_name)
        _persist_diagnostic_failure(
            "full_update_package_validation_failed",
            extra_paths=[new_root / internal_name],
            details={"error": error},
        )
        return False, error
    # 新名主程序与 GPU sidecar 是必备项（tests/test_rename_release_invariants.py
    # 与 build_windows.bat 打包校验双保险）；缺任何一个都按损坏包处理，宁可更新
    # 失败也不产出混合安装。旧名副本自 4.4.0 起不再随包分发（build_parts 版本闸），
    # 因此不再是必备项：旧名会话（存量客户端传旧名 --app-exe）由上面的通用
    # ``new_root / app_exe`` 校验兜底拒绝，对应 docs/auto_update.md §8.1 的
    # 残余风险——该放宽必须先于首个无旧名包发布（随 4.3.0 提前发出）。
    for required_name in REQUIRED_ROOT_PAYLOAD:
        if not (new_root / required_name).is_file():
            error = SourceMessage("更新包中找不到 {app_exe}", app_exe=required_name)
            _persist_diagnostic_failure(
                "full_update_package_validation_failed",
                extra_paths=[new_root / required_name],
                details={"error": error},
            )
            return False, error

    backup_targets = (
        (app_dir / internal_name, app_dir / f"{internal_name}.old", f"{internal_name}.old"),
        (app_dir / app_exe, app_dir / f"{app_exe}.old", f"{app_exe}.old"),
    )
    for current, backup, label in backup_targets:
        if not _path_lexists(current):
            continue
        ok, error = _remove_stale_backup(backup, log, label)
        if not ok:
            return False, error

    ok, error = _original_apply_update(app_dir, app_exe, internal_name, new_root, log)
    if not ok:
        error = error.replace(
            "（主程序可能仍未完全释放文件句柄）",
            "（目录重命名被系统拒绝）",
        ).replace(
            "（主程序可能未完全退出）",
            "（文件重命名被系统拒绝）",
        )
        _flush_logger(log)
        _persist_diagnostic_failure(
            "full_update_apply_failed",
            extra_paths=[
                app_dir / internal_name,
                app_dir / f"{internal_name}.old",
                app_dir / app_exe,
                app_dir / f"{app_exe}.old",
            ],
            details={"error": error},
        )
        return ok, error

    # 包内容驱动：全量包里出现的每个顶层目录都整目录镜像（旧目录 rename 成
    # <name>.old，新目录 copytree，旧版多出来的文件随备份回收），每个顶层文件都
    # rename-first 覆写。只有「包里没有」的根条目属于用户，绝不触碰；已停发的
    # 根文件由 RETIRED_ROOT_FILES 显式删除。
    handled = {
        app_exe,
        internal_name,
        updater_main.UPDATER_EXE_NAME,
        updater_main.UPDATER_EX_NAME,
    }
    # 新名更新不回写旧名副本——成功拉起后由启动挂钩统一清理；迁移期发布包仍带
    # 旧名，上面的包校验不变。旧名更新（存量客户端）必须照旧回写，保住它的下一次更新。
    if app_exe == PRIMARY_APP_EXE_NAME:
        handled.add(LEGACY_APP_EXE_NAME)
    for entry in sorted(new_root.iterdir(), key=lambda item: item.name):
        if entry.name in handled:
            continue
        if entry.is_dir():
            ok, error = _replace_root_payload_dir(entry, app_dir, log)
        else:
            ok, error = _replace_root_payload_file(entry, app_dir, log)
        if not ok:
            return False, error
    _remove_retired_root_files(app_dir, new_root, log)
    # A full package replaced the whole tree; any v2 local state from an older
    # partial install is stale and must not drive the next chain preflight.
    try:
        (app_dir / internal_name / LOCAL_V2_MANIFEST_NAME).unlink()
    except OSError:
        pass
    return True, ""


def _launch_main_app_workbench(app_dir, app_exe, log) -> bool:
    """Launch the updated frozen app as a fresh PyInstaller instance."""
    exe_path = app_dir / app_exe
    if not exe_path.exists():
        log.error("找不到主程序 EXE: %s", exe_path)
        return False

    log.info("启动新版本: %s", exe_path)
    flags = 0
    if sys.platform == "win32":
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    env = os.environ.copy()
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env.pop(_UPDATE_DESCENDANTS_ENV, None)
    env.pop(UI_FONT_FAMILIES_ENV, None)
    try:
        subprocess.Popen(  # noqa: S603
            [str(exe_path)],
            cwd=str(app_dir),
            env=env,
            close_fds=True,
            creationflags=flags,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        log.error("启动主程序失败: %s", exc)
        return False
    # 新版本已成功拉起，此刻才迁移快捷方式并清理旧名副本——清理必须晚于成功
    # 启动，任何时刻安装里都保住至少一个可运行入口（新名 EXE 缺失/启动失败时
    # 旧名原样保留）。这里也是清理的唯一挂钩，覆盖全量/增量/「已是最新」路径。
    _cleanup_legacy_main_exe(app_dir, app_exe, log)
    # 备份残留同挂在此处回收：SUG 侧成功清理失败一次就会永久遗留
    # （详见 _cleanup_backup_residue），只有本兜底能覆盖「下次更新不含
    # 该文件」的所有路径。
    _cleanup_backup_residue(app_dir, log)
    # 已停发的根文件同样在此复核：增量路径不经过全量安装，只有本地文件表
    # 能说明当前版本是否还随包发布它。
    _remove_retired_root_files_on_startup(app_dir, "_internal", log)
    return True


def _extract_archive_posix(archive, extract_dir, log):
    """Linux: keep the executable bits and symlinks of the PyInstaller package.

    SUG's ``extract_archive`` uses ``ZipFile.extractall``, which drops both;
    the Linux package records them as Unix ZIP attributes.
    """
    from krok_helper.updater import posix_zip

    if extract_dir.exists():
        shutil.rmtree(extract_dir, ignore_errors=True)
    extract_dir.mkdir(parents=True, exist_ok=True)
    log.info("解压: %s → %s", archive.name, extract_dir)
    if archive.suffix.lower() != ".zip":
        log.error("当前 Updater 仅支持 .zip 格式（收到 %s）。", archive.suffix)
        return None
    try:
        posix_zip.extract(archive, extract_dir)
    except (zipfile.BadZipFile, OSError) as exc:
        log.error("解压失败: %s", exception_message(exc))
        return None
    entries = [p for p in extract_dir.iterdir() if not p.name.startswith(".")]
    if len(entries) == 1 and entries[0].is_dir():
        log.info("检测到单一顶层目录: %s", entries[0].name)
        return entries[0]
    return extract_dir


def _try_download_from_sources_workbench(args, download_path, log):
    """Reuse a verified full package before SUG starts a Range request.

    The self-update preflight leaves a complete, signed full zip in
    ``download/`` for the handed-off child. SUG only sees an existing file,
    sends ``Range: bytes=<size>-`` and treats 416 as "already complete"; a
    mirror that ignores Range answers 200 and the whole package is downloaded
    again. Verify the cached file against the signed full hash first and only
    delegate to SUG's downloader when it does not match.
    """
    expected = str(getattr(args, "sha256", "") or "").strip().lower()
    path = Path(download_path)
    if expected and path.is_file():
        from krok_helper.updater_v2.hashing import sha256_file

        try:
            digest = sha256_file(path)
        except OSError as exc:
            log.warning("无法校验本地全量包，交给下载器：%s", exc)
        else:
            if digest == expected:
                log.info("本地全量包已通过 SHA-256 校验，跳过重复下载")
                candidates = list(getattr(args, "urls", None) or [])
                return True, (candidates[0][1] if candidates else "")
    return _original_try_download_from_sources(args, download_path, log)


def _configure_product() -> None:
    updater_main.TMP_DIR_NAME = "KaraokeStudioUpdater"
    if not _IS_WINDOWS:
        updater_main.UPDATER_EXE_NAME = "Updater"
        updater_main.UPDATER_EX_NAME = "UpdaterEx"
        updater_main.extract_archive = _extract_archive_posix
    updater_main.DEFAULT_USER_AGENT = "KaraokeStudio-Updater/standalone"
    updater_main.setup_logger = _setup_workbench_logger
    updater_main._cleanup_temp_workdir = _cleanup_workbench_temp_workdir
    if _IS_LINUX:
        # Linux 完整包携带 POSIX 链接及外置 QML 模块，走原生文件替换路径。
        from krok_helper.updater_app.linux_install import apply_update

        updater_main.apply_update = apply_update
    else:
        updater_main.apply_update = _apply_workbench_update
    updater_main.launch_main_app = _launch_main_app_workbench
    # 文件锁相关工作台口径（详见各函数 docstring）：
    # - 3s 间隔重试 + 诊断后的最终尝试；
    # - 增量失败仍保留全量兜底；
    # - 备份目标清理失败不再静默。
    # run_incremental / try_fetch_manifest / try_download_from_sources 的调用点都在 SUG
    # 模块内按全局名解析，替换模块属性即可生效；v1 的 download_one/_download_part/
    # _apply_part 不再接管。
    updater_main._retry_on_permission_error = _retry_workbench
    updater_main.wait_for_pid_exit = _wait_for_pid_exit_workbench
    updater_main.run_incremental = _run_incremental_workbench
    updater_main.try_fetch_manifest = _try_fetch_manifest_workbench
    updater_main.try_download_from_sources = _try_download_from_sources_workbench
    # SUG main() 调 ``run_gui(args, run)`` 时按全局名取 ``run``：替换后自更新预检就跑在
    # GUI worker 线程里，窗口能显示下载进度（docs/auto_update.md §8.4）。
    updater_main.run = _run_workbench


def _enable_gui() -> None:
    """Expose SUG's package-local GUI under its legacy top-level import name."""

    from PyQt6.QtCore import QTimer
    from krok_helper.updater_app.language import LocalizedLogArguments, load_translator, ui_text
    from updater_app import gui as updater_gui

    updater_gui._load_translator = load_translator
    if not issubclass(updater_gui._SignalLogHandler, LocalizedLogArguments):
        class _WorkbenchLogHandler(LocalizedLogArguments, updater_gui._SignalLogHandler):
            def __init__(self, bridge):
                super().__init__(bridge)
                from krok_helper.updater_app.lock_dialog import TargetRetryPrompt
                self.target_prompt = TargetRetryPrompt(bridge.parentWidget())

        updater_gui._SignalLogHandler = _WorkbenchLogHandler
    window_class = updater_gui._UpdaterWindow
    if not getattr(window_class, "_workbench_progress_patch", False):
        original_parse_progress = window_class._parse_progress

        def _parse_progress(self, text):
            # SUG updates the ring and returns early on percentage lines. Use
            # the untranslated source to update the phase on those lines too.
            original_parse_progress(self, text)
            if text.startswith("[v2] 校验文件："):
                match = re.fullmatch(r"\[v2\] 校验文件：\s*\d+%（(\d+)/(\d+)）", text)
                if match:
                    self._status.setText(ui_text(
                        "正在校验文件（{done}/{total}）", done=match[1], total=match[2],
                    ))
            elif text.startswith("[v2] 增量更新：应用补丁 "):
                self._status.setText(ui_text("正在应用补丁…"))
            elif text.startswith(("[v2] 下载差分包：", "[self-update] 下载差分包：", "[self-update] 下载完整包：")):
                self._status.setText(ui_text("正在下载…"))

        window_class._parse_progress = _parse_progress
        window_class._workbench_progress_patch = True

    if not getattr(window_class, "_workbench_foreground_patch", False):
        original_show_event = window_class.showEvent

        def _show_event(self, event):
            log_font = self._log.font()
            log_font.setFamilies(self.font().families())
            self._log.setFont(log_font)
            self._btn.setFixedWidth(max(100, self._btn.sizeHint().width()))
            original_show_event(self, event)

            def _bring_to_front():
                try:
                    self.raise_()
                    self.activateWindow()
                except RuntimeError:
                    pass

            QTimer.singleShot(0, _bring_to_front)

        window_class.showEvent = _show_event
        window_class._workbench_foreground_patch = True

    # 失败收尾挂钩：更新因目录被占用失败时，在 GUI 线程弹出「结束占用进程并
    # 重试」恢复弹窗（on_finished 经 QueuedConnection 回到主线程，弹窗安全）。
    if not getattr(window_class, "_workbench_lock_recovery_patch", False):
        _original_on_finished = window_class.on_finished

        def _on_finished_with_lock_recovery(self, code: int) -> None:
            if code in (6, 99) and _blocked_lock is not None:
                try:
                    if _offer_lock_recovery(self):
                        return
                except Exception:
                    pass  # 恢复流程异常时退回默认失败展示
            _original_on_finished(self, code)
            if code != 0:
                _show_diagnostic_actions(self)

        window_class.on_finished = _on_finished_with_lock_recovery
        window_class._workbench_lock_recovery_patch = True

    # 记录 run_gui 的 (args, run_func) 供恢复弹窗重建 worker；包一层而不是改
    # SUG 源码。SUG main() 在调用时才 ``from gui import run_gui``，取到的是
    # 这里替换后的模块属性。
    if not getattr(updater_gui.run_gui, "_workbench_retry_context_patch", False):
        _original_run_gui = updater_gui.run_gui

        def _run_gui_workbench(args, run_func):
            global _retry_context

            def diagnosed_run(run_args, *extra_args, **kwargs):
                handler = kwargs.get("extra_log_handler")
                if hasattr(handler, "target_prompt"):
                    run_args.retry_target = handler.target_prompt.ask
                return _run_with_diagnostics(
                    run_args,
                    run_func,
                    *extra_args,
                    **kwargs,
                )

            _retry_context = (args, diagnosed_run)
            return _original_run_gui(args, diagnosed_run)

        _run_gui_workbench._workbench_retry_context_patch = True
        updater_gui.run_gui = _run_gui_workbench

    # SUG's standalone entry point lives beside gui.py and therefore imports it
    # as ``from gui import run_gui``.  The workbench entry point lives in a
    # different package, so provide the same import name without changing the
    # submodule source.
    sys.modules["gui"] = updater_gui


#: The preflight runs once per process: the lock-recovery retry re-enters run().
_self_update_checked = False


def _self_update_preflight(args, extra_log_handler=None):
    """Hand the run over to the target release's Updater when it is newer.

    在 GUI worker 线程里、SUG ``run()`` 之前执行，所以下载签名清单和差分包/完整包时
    更新窗口一直可见，进度环和日志照常刷新。需要接管时启动新 Updater（不等待）并返回
    0：窗口随之静默关闭，与 SUG 搬迁到临时目录的交接方式相同。新进程带着原命令行
    （含 ``--pid``）继续等待主程序退出并完成安装。差分包落在 runner 共用的缓存目录里，
    子进程不会重复下载。
    """
    global _self_update_checked, _prefetched_discovery
    if _self_update_checked:
        return None
    _self_update_checked = True
    from krok_helper.updater_v2 import self_update

    if os.environ.get(self_update.SELF_UPDATED_ENV) == "1":
        return None
    if not getattr(sys, "frozen", False):
        # 源码运行没有可接管的安装（app_dir 是仓库），也避免测试触网。
        return None
    if not getattr(args, "urls", None) or not getattr(args, "target_tag", ""):
        return None
    from krok_helper.updater_v2 import discovery as v2_discovery

    work_dir = Path(tempfile.gettempdir()) / updater_main.TMP_DIR_NAME
    work_dir.mkdir(parents=True, exist_ok=True)
    log = self_update.open_log(work_dir)
    if extra_log_handler is not None:
        log.addHandler(extra_log_handler)
    try:
        self_update.reclaim_spawn_dirs(work_dir)
        if not args.proxy_url:
            args.proxy_url = updater_main.resolve_fallback_proxy(args.app_dir, log)
        try:
            found = v2_discovery.discover(args, log)
        except Exception as exc:  # noqa: BLE001 - 正常流程会重新判断并处理
            log.info("[self-update] 无法读取签名清单，交给正常流程：%s", exc)
            return None
        _prefetched_discovery = (str(getattr(args, "target_tag", "")), found)
        code = self_update.try_self_update(
            found=found,
            args=args,
            app_dir=Path(args.app_dir),
            work_dir=work_dir,
            log=log,
        )
        if code is not None:
            log.info("[self-update] 已交给新版更新器继续安装，本窗口即将关闭")
        return code
    except Exception as exc:  # noqa: BLE001 - 自更新失败绝不能阻断正常更新
        log.warning("[self-update] 预检异常，继续用当前更新器：%s", exc)
        return None
    finally:
        if extra_log_handler is not None:
            log.removeHandler(extra_log_handler)
        _close_logger_handlers(log)


def _reclaim_v2_work_tree() -> None:
    """Drop the v2 work tree after this process finished a successful update.

    The delta runner reclaims its own tree, but ``v2/`` can also be left behind
    by a delta attempt that fell back to the full package, or by an earlier
    session that failed; SUG's temporary-directory cleanup never covers it.
    Failures keep it on purpose so a retry reuses the verified downloads.
    """
    from krok_helper.updater_v2 import runner as v2_runner

    v2_runner.discard_work_tree(Path(tempfile.gettempdir()) / updater_main.TMP_DIR_NAME)


def _relocates_before_install(args) -> bool:
    """Whether SUG ``run()`` will hand the update to a copy under ``relocated/``.

    When this Updater shares the app's ``_internal`` (it was started straight
    from the install directory), ``run()`` starts that copy detached and returns
    0 at once: the install has not happened yet and the copy still needs ``v2/``.
    """
    try:
        return bool(
            updater_main._needs_relocation(
                Path(args.app_dir), getattr(args, "internal_name", "_internal")
            )
        )
    except Exception:  # noqa: BLE001 - unsure means keep the tree
        return True


def _run_workbench(args, *run_args, extra_log_handler=None, **run_kwargs):
    """SUG ``run()`` preceded by the Updater self-update preflight."""
    code = _self_update_preflight(args, extra_log_handler)
    if code is not None:
        return code
    relocates = _relocates_before_install(args)
    try:
        code = _original_run(args, *run_args, extra_log_handler=extra_log_handler, **run_kwargs)
    except TargetAccessError:
        # Any nonzero return *inside* SUG's incremental hook downloads the
        # full archive, which cannot resolve a lock on the same installation.
        return 6
    if code == 0 and not relocates:
        # The install is finished (delta, full package or already up to date).
        # A handoff (self-update above, or SUG's relocation) returns 0 before
        # installing and keeps ``v2/`` for the child process.
        _reclaim_v2_work_tree()
    return code


def main(argv: list[str] | None = None, *, use_gui: bool = True) -> int:
    _configure_product()
    if use_gui:
        _enable_gui()
    else:
        # Programmatic callers (notably integration tests) can exercise the
        # updater core without constructing a QApplication.
        args = updater_main.parse_args(argv)
        return _run_with_diagnostics(args, updater_main.run)

    if argv is None:
        return updater_main.main()
    old_argv = sys.argv[:]
    try:
        sys.argv = [old_argv[0], *argv]
        return updater_main.main()
    finally:
        sys.argv = old_argv

if __name__ == "__main__":
    raise SystemExit(main())
