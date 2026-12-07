"""停发根文件的名单与回收，Windows 与 Linux 共用同一套规则。"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import sys

#: 曾随包分发、可能被停发的根目录产品文件：全量包不再带它时从安装里删除。
#: Windows 是已退役的 Direct2D sidecar；Linux 目前没有停发项，但保留同一结构，
#: 新增时按平台登记。目录不需要登记——包内目录整目录镜像，旧内容随备份回收。
RETIRED_ROOT_FILES = ("krok_subtitle_renderer.exe",) if sys.platform == "win32" else ()


def _lexists(path: Path) -> bool:
    return os.path.lexists(str(path))


def delete_retired_root_file(app_dir: Path, name: str, log: logging.Logger) -> None:
    """尽力删除一个已停发的根文件；被占用时改名 ``.old`` 交给下次清理。

    本体已不存在时顺手回收 ``<name>.old``：SUG 的 ``_cleanup_old_files`` 只在同名
    本体仍存在时删除备份，而停发文件的本体正是被删掉的那个，否则那份 ``.old``
    会一直留在安装里。
    """

    target = Path(app_dir) / name
    backup = target.with_name(name + ".old")
    if not _lexists(target):
        if _lexists(backup):
            try:
                backup.unlink()
                log.info("已清理停发文件的残留备份 %s", backup.name)
            except OSError as exc:
                log.warning("清理停发文件备份 %s 失败: %s", backup.name, exc)
        return
    try:
        # A plain attempt: no lock diagnostics or recovery dialog for a file
        # the new install no longer needs.
        target.unlink()
        log.info("已停发的 %s 已从安装中删除", name)
        return
    except OSError as exc:
        log.warning("删除已停发的 %s 失败，改为重命名: %s", name, exc)
    try:
        if _lexists(backup):
            backup.unlink()
        os.rename(str(target), str(backup))
        log.info("已停发的 %s 被占用，已重命名为 .old 等待下次清理", name)
    except OSError as exc:
        log.warning("已停发的 %s 无法删除或重命名（不影响更新结果）: %s", name, exc)


def remove_retired_root_files(app_dir: Path, new_root: Path, log: logging.Logger) -> None:
    """全量安装后删除新包不再随包发布的根文件（``RETIRED_ROOT_FILES``）。

    只处理名单里的名字，包内仍存在的同一名字保留；安装里其余文件一概不碰。
    """

    for name in RETIRED_ROOT_FILES:
        if (Path(new_root) / name).exists():
            continue
        delete_retired_root_file(app_dir, name, log)
