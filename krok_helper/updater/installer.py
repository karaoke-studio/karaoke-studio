from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from krok_helper.config import APP_VERSION
from krok_helper.updater import UI_FONT_FAMILIES_ENV
from krok_helper.updater.part_download import content_hash_of_zip as _content_hash_of_zip
from krok_helper.updater.part_download import download_verified_part
from krok_helper.updater.progress_text import UpdateStatus

log = logging.getLogger(__name__)

# Linux 包里的可执行文件没有 ``.exe`` 后缀（4.5.0 起发布 Linux 包）。
_EXE_SUFFIX = ".exe" if sys.platform == "win32" else ""
UPDATER_EXE_NAME = "Updater" + _EXE_SUFFIX
UPDATE_DESCENDANTS_ENV = "KROK_UPDATE_DESCENDANTS"
UPDATE_SOURCE_VERSION_ENV = "KROK_UPDATE_SOURCE_VERSION"
UPDATE_BOOTSTRAP_RESULT_ENV = "KROK_UPDATE_BOOTSTRAP_RESULT"
UPDATE_FULL_ONLY_TAG_ENV = "KROK_UPDATE_FULL_ONLY_TAG"
TMP_DIR_NAME = "KaraokeStudioUpdater"
#: 主程序 EXE 的正式名。更新一律按它校验/回写/重启（见 :func:`find_app_exe_name`）。
DEFAULT_APP_EXE_NAME = "Lin-K Lyrics" + _EXE_SUFFIX
#: 改名前的主程序名。存量客户端会把它当 ``--app-exe`` 传进来，发布包必须一直带着它，
#: 直到手动关闭双名打包（见 docs/auto_update.md §8.1 的迁移与收尾清单）。
LEGACY_APP_EXE_NAME = "Karaoke Studio.exe"
LOCAL_MANIFEST_FILENAME = ".installed_manifest.json"
#: v1→v2 引导清单的 schema（与 ``scripts/build_parts.BOOTSTRAP_MANIFEST_SCHEMA``
#: 同一约定，见 docs/auto_update.md §8.3）。发布端用它把「只给 v1 宿主换更新器」的
#: 清单与旧 Updater 的增量清单区分开：v2 宿主读到它时不需要下载那个只含
#: Updater.exe 的分包。护栏测试见 ``tests/test_updater_installer.py``。
BOOTSTRAP_MANIFEST_SCHEMA = 3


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
    # 跳转兜底只能取得 tag，空元组表示附件清单未知，需要照常探测。
    release_asset_names: tuple[str, ...] = ()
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


# ───────────────────────── Updater.exe 自更新 ─────────────────────────
#
# 解决鸡生蛋：执行本次更新的是随旧版分发的 Updater.exe（滞后一代），若它有
# bug 恰好令更新失败，用户会死锁在旧版。主程序在启动 Updater 之前先从远端
# app part 提取新 Updater.exe 替换本地，把依赖顺序反过来。
#
# 与 SUG 的偏差（见 docs/工作台更新器完善计划.md 偏差 #2）：part 资产名不做
# 字符串派生，一律读 manifest ``parts.app.asset``；manifest 拉不到就直接降级
# 用旧 Updater（走它自己的全量兜底），不做派生名的 bootstrap 下载。


def _manifest_asset_name(asset_name: str) -> str:
    """与随包 Updater 的 try_fetch_manifest 派生规则保持一致。"""
    return asset_name.replace("StrangeUtaGame", "manifest", 1).replace(".zip", ".json")


class _PartSourcesExhausted(Exception):
    """宿主已试完本次清单的 app 分包源，通知独立更新器直接尝试完整包。"""


def _fetch_remote_manifest(plan: LaunchPlan, proxies: Optional[dict]) -> Optional[dict]:
    """按下载源顺序拉取增量 manifest JSON，全部失败返回 None。"""
    from krok_helper.updater import http_client

    manifest_name = _manifest_asset_name(plan.asset_name)
    for source_id, url in plan.download_urls:
        prefix = url.rsplit("/", 1)[0]
        result = http_client.get_json(f"{prefix}/{manifest_name}", proxies=proxies, timeout=(5, 15))
        if not result.ok or not isinstance(result.body, dict):
            log.debug("[self-update] manifest 拉取失败（%s）: %s", source_id, result.error)
            continue
        data = result.body
        if isinstance(data.get("parts"), dict) and data["parts"]:
            log.info("[self-update] manifest 获取成功（version=%s）", data.get("version"))
            return data
    return None


def _manifest_schema(manifest: dict) -> int:
    """远端清单的 schema；缺失或非数字按 0 处理（旧清单没有该字段）。"""
    try:
        return int(manifest.get("schema", 0))
    except (TypeError, ValueError):
        return 0


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _local_updater_matches_v2(plan: LaunchPlan, log: logging.Logger) -> Optional[bool]:
    """本地 ``Updater.exe`` 是否已等于签名 v2 清单里的 ``updater.sha256``。

    ``True``=一致（无需替换）；``False``=落后（值得下载引导分包）；``None``=无法
    判断（没有 v2 清单、取不到或校验失败）。用签名清单做判据，而不是“能否看到
    release 资产列表”——后者在 API 403 兜底时为空，会把已是最新的安装误判成需要
    自更新。
    """

    from types import SimpleNamespace

    from krok_helper.updater_v2 import discovery as v2_discovery

    args = SimpleNamespace(
        urls=list(plan.download_urls),
        asset_name=plan.asset_name,
        proxy_url=plan.proxy_url,
        target_tag=plan.target_tag,
    )
    try:
        found = v2_discovery.discover(args, log)
    except Exception as exc:  # noqa: BLE001 - 任何失败都表示“无法判断”
        log.info("[self-update] 无法用 v2 清单核对本地 Updater：%s", exc)
        return None
    try:
        local_sha = _sha256_file(plan.app_dir / UPDATER_EXE_NAME)
    except OSError:
        return False
    return local_sha == found.manifest.updater_sha256


def _read_local_manifest(plan: LaunchPlan) -> Optional[dict]:
    p = plan.app_dir / plan.internal_dir_name / LOCAL_MANIFEST_FILENAME
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _update_updater_from_remote(
    plan: LaunchPlan,
    progress_cb: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> bool:
    """尝试从远端 app part zip 提取并替换本地 Updater.exe。

    流程：
    1. 拉远端 manifest（小 JSON），对比 ``parts.app.sha256`` 与本地
       ``.installed_manifest.json``；一致则 Updater 未变，不下载任何 zip。
    2. 不一致（或本地无清单）时下载 app part zip 到 Updater 的 parts 工作目录
       （``%TEMP%/KaraokeStudioUpdater/parts/``），校验内容哈希后提取新
       Updater.exe 替换本地。zip 保留在原地——Updater 随后增量更新时按内容
       哈希直接复用，不会二次下载。

    所有分包源均失败时抛 _PartSourcesExhausted；返回 True 表示已是最新或已更新，False 表示降级用旧
    Updater。``cancel_check`` 返回 True 或 ``progress_cb``
    抛 :class:`UpdateCancelledError` 时中止并向上抛。
    """
    from krok_helper.updater import http_client

    def _notify(text: str) -> None:
        if cancel_check is not None and cancel_check():
            raise UpdateCancelledError()
        if progress_cb is not None:
            progress_cb(text)

    _notify(UpdateStatus("正在检查更新器版本…"))
    proxies = {"http": plan.proxy_url, "https": plan.proxy_url} if plan.proxy_url else None
    remote = _fetch_remote_manifest(plan, proxies)
    if remote is None:
        log.info("[self-update] 无法获取远端 manifest，降级使用旧版 Updater")
        return False

    # GitHub API 被限流（403）走 302 兜底时拿不到资产清单，release_asset_names 为空，
    # full_only / has_v2_manifest 都为 False，于是也会走到这里。发布端同时提供一份
    # schema 3 的「v1→v2 引导清单」；宿主是否真的需要一个新 Updater，只能由签名 v2
    # 清单里的 updater.sha256 与本地的比对来回答——只含 Updater.exe 的 onefile 分包
    # 约 80 MB 且几乎压不动，不该在“本地已是最新”时白下。
    if _manifest_schema(remote) == BOOTSTRAP_MANIFEST_SCHEMA:
        state = _local_updater_matches_v2(plan, log)
        if state is not False:
            log.info(
                "[self-update] 本地 Updater %s，跳过引导分包下载",
                "已与签名清单一致" if state else "无法核对（缺少 v2 清单）",
            )
            _notify(UpdateStatus("更新器已是最新，无需更新"))
            return True
        log.info("[self-update] 本地 Updater 与签名清单不一致，下载引导分包替换")

    app_part = (remote.get("parts") or {}).get("app") or {}
    remote_sha = str(app_part.get("sha256") or "").lower()
    part_asset = str(app_part.get("asset") or "")
    if not remote_sha or not part_asset:
        log.info("[self-update] manifest 缺少 app part 信息，降级使用旧版 Updater")
        return False

    local = _read_local_manifest(plan)
    local_sha = ""
    if local:
        local_sha = str(((local.get("parts") or {}).get("app") or {}).get("sha256") or "").lower()
    if local_sha and local_sha == remote_sha:
        log.info("[self-update] app part sha256 一致（%s…），Updater 无需更新", remote_sha[:12])
        _notify(UpdateStatus("更新器已是最新，无需更新"))
        return True

    part_zip = Path(tempfile.gettempdir()) / TMP_DIR_NAME / "parts" / part_asset
    total_mb = int(app_part.get("size") or 0) / 1024 / 1024

    def _download(url: str, candidate: Path) -> tuple[bool, str]:
        """按候选源报告本次下载进度，用户取消时立即退出整个更新。"""
        message = (UpdateStatus("正在下载更新器… (约 {size:.1f} MB)", size=total_mb)
                   if total_mb else UpdateStatus("正在下载更新器…"))
        _notify(message)
        last_percent = -1

        def _dl_progress(done: int, total: int) -> None:
            nonlocal last_percent
            if progress_cb and total > 0:
                percent = int(done * 100 / total)
                if percent != last_percent:
                    last_percent = percent
                    progress_cb(
                        UpdateStatus(
                            "正在下载更新器… {percent}%  ({done:.1f} / {total:.1f} MB)",
                            percent=percent, done=done / 1024 / 1024, total=total / 1024 / 1024,
                        )
                    )

        result = http_client.download(
            url, str(candidate), proxies=proxies, progress_cb=_dl_progress, cancel_check=cancel_check,
            raise_file_error=True,
        )
        if result.error == "用户取消":
            raise UpdateCancelledError()
        return result.ok, result.error

    if not download_verified_part(
        part_zip, remote_sha, plan.download_urls, _download, log, lambda: _notify(UpdateStatus("正在校验文件完整性…")),
    ):
        raise _PartSourcesExhausted()

    _notify(UpdateStatus("正在提取更新器…"))
    try:
        with zipfile.ZipFile(str(part_zip)) as zf:
            entry = next(
                (n for n in zf.namelist() if n.endswith(UPDATER_EXE_NAME) and not n.endswith("/")),
                None,
            )
            if entry is None:
                log.warning("[self-update] app part zip 中未找到 %s", UPDATER_EXE_NAME)
                return False
            new_bytes = zf.read(entry)
    except (OSError, zipfile.BadZipFile) as exc:
        log.warning("[self-update] 提取 Updater 失败: %s", exc)
        return False

    local_target = plan.app_dir / UPDATER_EXE_NAME
    if local_target.exists():
        try:
            if local_target.read_bytes() == new_bytes:
                log.info("[self-update] Updater.exe 字节一致，无需替换")
                _notify(UpdateStatus("更新器已是最新，无需更新"))
                return True
        except OSError:
            pass

    for attempt in range(3):
        try:
            local_target.write_bytes(new_bytes)
            break
        except PermissionError:
            if attempt < 2:
                time.sleep(1.0)
            else:
                log.warning("[self-update] 写入新 Updater.exe 失败（句柄未释放），降级使用旧版")
                return False
    log.info("[self-update] 已更新 Updater.exe（%d bytes）；app part zip 保留供增量复用", len(new_bytes))
    _notify(UpdateStatus("更新器更新完毕"))
    return True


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

    # 先尝试自更新 Updater.exe（失败仅降级，不阻断更新流程）。
    #
    # 这里有意保留一个不对称：
    # * 能看见 release 资产清单（`has_v2_manifest`）时直接跳过——正常安装的 Updater
    #   就是 v2，没必要为了核对再拉一次 836 KB 的 v2 清单（Updater 启动后还会拉）；
    # * 看不到清单时（GitHub API 403 走 302 兜底）才用签名清单的 `updater.sha256`
    #   核对本地 Updater，避免白下 80 MB 的 updater-only 分包。
    # 代价是“v2 主程序 + v1 Updater”的混合安装只在后者路径自愈，正常路径仍交给
    # 旧 Updater 的完整包流程（见 docs/auto_update.md §8.3）。
    manifest_name = _manifest_asset_name(plan.asset_name)
    # 4.5.0+ 的 Linux 包目前只发布完整 ZIP 和 v2 清单，没有旧格式 manifest。
    # 只要发布里存在任一增量入口，就不能把本次更新钉死在全量路径。
    has_v2_manifest = any(
        name.startswith(plan.asset_name.rsplit(".", 1)[0]) and name.endswith("-v2.json")
        for name in plan.release_asset_names
    )
    full_only = (
        bool(plan.release_asset_names)
        and manifest_name not in plan.release_asset_names
        and not has_v2_manifest
    )
    if full_only:
        # 例如只发布完整 ZIP 的 Linux 版本，预热和独立更新器都可跳过清单请求。
        if cancel_check is not None and cancel_check():
            raise UpdateCancelledError()
        bootstrap_result = "full_package_only"
    elif has_v2_manifest:
        # v2 releases are all-in-one: there is no legacy app part to pre-fetch.
        # A v2-capable Updater updates itself from the signed delta; an older
        # Updater does not understand v2 and falls back to the full zip, which
        # also replaces Updater.exe.
        bootstrap_result = "v2_handoff_skipped"
    else:
        try:
            bootstrap_result = (
                "updated_or_current"
                if _update_updater_from_remote(
                    plan, progress_cb=progress_cb, cancel_check=cancel_check
                )
                else "fallback_old_updater"
            )
            updater = find_updater_exe(plan.app_dir) or updater
        except _PartSourcesExhausted:
            # 只对本次标签跳过已经穷尽的增量源；其他预热失败仍让旧更新器尝试增量。
            full_only = True
            bootstrap_result = "part_sources_exhausted"
        except UpdateCancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("自更新 Updater.exe 失败（忽略，继续使用旧版）: %s", exc)
            bootstrap_result = f"exception:{type(exc).__name__}"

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
    env[UPDATE_BOOTSTRAP_RESULT_ENV] = bootstrap_result
    # The installed updater can predate font support; keep its CLI compatible.
    env[UI_FONT_FAMILIES_ENV] = json.dumps(plan.ui_font_families)
    # 通过子进程环境传递，旧版 Updater 可忽略；每次启动覆盖，避免复用上次的 tag。
    env[UPDATE_FULL_ONLY_TAG_ENV] = plan.target_tag if full_only else ""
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
