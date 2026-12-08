from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from krok_helper.config import APP_VERSION
from krok_helper.updater import UI_FONT_FAMILIES_ENV
from krok_helper.updater.progress_text import UpdateStatus

log = logging.getLogger(__name__)

# Linux 包里的可执行文件没有 ``.exe`` 后缀（4.5.0 起发布 Linux 包）。
_EXE_SUFFIX = ".exe" if sys.platform == "win32" else ""
UPDATER_EXE_NAME = "Updater" + _EXE_SUFFIX
UPDATE_DESCENDANTS_ENV = "KROK_UPDATE_DESCENDANTS"
UPDATE_SOURCE_VERSION_ENV = "KROK_UPDATE_SOURCE_VERSION"
# v1 分体更新已退役，宿主不再预热 Updater.exe；该环境变量仅保留给诊断字段，
# 恒为 "v2_only"（更新器自身的自更新走签名差分链，见 updater_v2/self_update.py）。
UPDATE_BOOTSTRAP_RESULT_ENV = "KROK_UPDATE_BOOTSTRAP_RESULT"
TMP_DIR_NAME = "KaraokeStudioUpdater"
#: 主程序 EXE 的正式名。更新一律按它校验/回写/重启（见 :func:`find_app_exe_name`）。
DEFAULT_APP_EXE_NAME = "Lin-K Lyrics" + _EXE_SUFFIX
#: 改名前的主程序名。存量客户端会把它当 ``--app-exe`` 传进来，发布包必须一直带着它，
#: 直到手动关闭双名打包（见 docs/auto_update.md §8.1 的迁移与收尾清单）。
LEGACY_APP_EXE_NAME = "Karaoke Studio.exe"
#: v1 更新器的本地清单名。读取逻辑已随分体更新退役，常量保留为发布契约名
#: （``tests/test_rename_release_invariants.py`` 护栏）。
LOCAL_MANIFEST_FILENAME = ".installed_manifest.json"


class UpdateCancelledError(Exception):
    """用户在更新准备阶段主动取消时抛出。"""


@dataclass
class LaunchPlan:
    app_dir: Path
    app_exe_name: str
    target_version: str
    target_tag: str
    asset_name: str
    download_urls: list[tuple[str, str]]
    proxy_url: str = ""
    internal_dir_name: str = "_internal"
    expected_sha256: str = ""
    launch_after_update: bool = True
    extras: list[str] = field(default_factory=list)
    locale: str = "zh_CN"
    ui_font_families: tuple[str, ...] = ()

    def command_args(self, updater_exe: Path, current_pid: int) -> list[str]:
        args = [str(updater_exe)]
        args += ["--app-dir", str(self.app_dir)]
        args += ["--app-exe", self.app_exe_name]
        args += ["--target-version", self.target_version]
        args += ["--target-tag", self.target_tag]
        args += ["--asset-name", self.asset_name]
        args += ["--internal-name", self.internal_dir_name]
        args += ["--pid", str(current_pid)]
        args += ["--locale", self.locale]
        if self.proxy_url:
            args += ["--proxy", self.proxy_url]
        if self.expected_sha256:
            args += ["--sha256", self.expected_sha256]
        if not self.launch_after_update:
            args += ["--no-launch"]
        for source_id, url in self.download_urls:
            args += ["--url", f"{source_id}|{url}"]
        args += self.extras
        return args


@dataclass
class LaunchResult:
    launched: bool
    updater_path: str = ""
    temp_copy_path: str = ""
    pid: int = 0
    reason: str = ""


def find_app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(sys.argv[0]).resolve().parent


def find_app_exe_name() -> str:
    """Updater 校验与重启一律使用新名，与实际启动的文件名无关。

    存量快捷方式仍会以旧名 ``Karaoke Studio.exe`` 启动主程序，但改名后的发布包
    双名并存，本地与更新包里新名都必然存在；统一传新名可以让 Updater 按新名走完
    校验/回写/重启，并在更新成功后清理旧名副本（见 docs/auto_update.md §8.1），
    让安装逐步收敛到新名，为将来停发旧名副本做准备。
    """
    return DEFAULT_APP_EXE_NAME


def cleanup_update_residue() -> int:
    """主程序启动时兜底清理更新器遗留的 ``*.bak`` 备份，返回清理个数。

    背景：增量更新把旧 target 改名 ``<target>.bak`` 后只做一次裸删除，被
    杀软瞬时扫描或残留旧实例占着镜像时删除失败，且不影响更新成功；旧
    更新器的回收只覆盖 ``*.old`` 与「下次更新恰好包含同一文件」，用户实测
    ``Lin-K Lyrics.exe.bak`` 会永久残留。更新器侧已在成功拉起后统一兜底
    （``updater_app._cleanup_part_backup_residue``），但把修复发给用户的
    那次更新本身仍由旧更新器执行——主程序首次启动即回收，不依赖用户
    再次更新。

    仅 frozen 安装生效（开发仓库里的 ``*.bak`` 可能是手工备份，绝不能碰）；
    只扫安装根目录与 ``_internal`` 顶层（增量 targets 的备份只会落在这两
    处）；仅当去掉 ``.bak`` 的同名本体存在时才删除。全程尽力而为，任何
    异常吞掉，绝不影响启动。
    """
    if not getattr(sys, "frozen", False):
        return 0
    cleaned = 0
    try:
        root = find_app_dir()
        internal = root / "_internal"
        victims = list(root.glob("*.bak"))
        if internal.is_dir():
            victims.extend(internal.glob("*.bak"))
        for victim in victims:
            orig = victim.with_suffix("")
            if not orig.exists():
                continue
            try:
                if victim.is_dir() and not victim.is_symlink():
                    shutil.rmtree(str(victim), ignore_errors=True)
                    if victim.exists():
                        continue
                else:
                    victim.unlink()
            except OSError as exc:
                log.debug("清理更新残留 %s 失败: %s", victim, exc)
                continue
            cleaned += 1
            log.info("已清理更新残留备份: %s", victim)
    except Exception:  # noqa: BLE001
        pass
    return cleaned


def find_updater_exe(app_dir: Optional[Path] = None) -> Optional[Path]:
    root = app_dir or find_app_dir()
    for path in (
        root / UPDATER_EXE_NAME,
        root / "_internal" / "updater" / UPDATER_EXE_NAME,
    ):
        if path.exists():
            return path
    return None


def is_updater_available(app_dir: Optional[Path] = None) -> bool:
    return find_updater_exe(app_dir) is not None


def _copy_updater_to_temp(updater_exe: Path) -> Path:
    tmp_dir = Path(tempfile.gettempdir()) / TMP_DIR_NAME
    tmp_dir.mkdir(parents=True, exist_ok=True)
    dest = tmp_dir / UPDATER_EXE_NAME
    try:
        shutil.copy2(str(updater_exe), str(dest))
    except PermissionError:
        dest = tmp_dir / f"Updater-{int(time.time())}.exe"
        shutil.copy2(str(updater_exe), str(dest))
    return dest


def _snapshot_update_descendants() -> str:
    """Serialize current host descendants before the temporary Updater starts."""

    try:
        from krok_helper.updater_app import lock_diag

        snapshot = lock_diag.snapshot_processes()
        descendants = lock_diag.descendant_processes(os.getpid(), snapshot)
        payload = [
            {
                "pid": entry.pid,
                "parent_pid": entry.parent_pid,
                "image_name": entry.image_name,
            }
            for entry in descendants[:128]
        ]
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
    except Exception:
        return "[]"


def _read_pe_subsystem(exe_path: Path) -> int:
    """读取 PE 头的 Subsystem 字段：2=GUI, 3=Console。失败返回 0。"""
    try:
        with open(exe_path, "rb") as f:
            f.seek(0x3C)
            pe_offset = int.from_bytes(f.read(4), "little")
            f.seek(pe_offset + 0x5C)
            return int.from_bytes(f.read(2), "little")
    except Exception:  # noqa: BLE001
        return 0


def launch_updater(
    plan: LaunchPlan,
    progress_cb: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> LaunchResult:
    updater = find_updater_exe(plan.app_dir)
    if updater is None:
        return LaunchResult(
            launched=False,
            reason=UpdateStatus("未找到 Updater.exe。请重新下载完整安装包，或确保 Updater.exe 与主程序位于同一目录。"),
        )

    # v1 分体更新已退役：宿主不再预热 Updater.exe，也不再读 schema-1/3 清单。
    # 目标版本的 Updater 自更新由独立更新器按签名差分链完成
    # （updater_v2/self_update.py）；旧 Updater 读不懂 v2 清单时走它自己的全量
    # 流程，并在替换文件时顺带把 Updater.exe 换成新版本。
    if cancel_check is not None and cancel_check():
        raise UpdateCancelledError()

    if progress_cb is not None:
        progress_cb(UpdateStatus("正在启动更新器…"))

    try:
        temp_copy = _copy_updater_to_temp(updater)
    except Exception as exc:  # noqa: BLE001
        return LaunchResult(launched=False, reason=UpdateStatus("无法复制 Updater.exe：{error}", error=str(exc)))

    args = plan.command_args(temp_copy, os.getpid())

    # 按 PE Subsystem 选择启动方式：GUI 不弹控制台，console 弹新控制台让用户看到输出
    flags = 0
    if sys.platform == "win32":
        subsystem = _read_pe_subsystem(temp_copy)
        if subsystem == 2:  # IMAGE_SUBSYSTEM_WINDOWS_GUI
            flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        else:
            flags = 0x00000010 | 0x00000200  # CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP

    env = os.environ.copy()
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env[UPDATE_DESCENDANTS_ENV] = _snapshot_update_descendants()
    env[UPDATE_SOURCE_VERSION_ENV] = APP_VERSION
    env[UPDATE_BOOTSTRAP_RESULT_ENV] = "v2_only"
    # The installed updater can predate font support; keep its CLI compatible.
    env[UI_FONT_FAMILIES_ENV] = json.dumps(plan.ui_font_families)
    try:
        proc = subprocess.Popen(
            args,
            cwd=str(temp_copy.parent),
            env=env,
            close_fds=True,
            creationflags=flags,
            stdin=None,
            stdout=None,
            stderr=None,
        )
    except Exception as exc:  # noqa: BLE001
        return LaunchResult(launched=False, updater_path=str(updater), temp_copy_path=str(temp_copy), reason=str(exc))

    return LaunchResult(
        launched=True,
        updater_path=str(updater),
        temp_copy_path=str(temp_copy),
        pid=int(proc.pid),
    )
