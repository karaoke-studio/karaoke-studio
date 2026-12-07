"""Linux 完整包安装。以包内容为准：顶层目录整目录镜像，顶层文件替换；包外条目不动。"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import shutil
import tempfile

from krok_helper.messages import SourceMessage, exception_message
from krok_helper.updater_app.retired_files import remove_retired_root_files

#: 完整包必须携带的根条目：除 ``app_exe`` / ``internal_name`` 之外还有 Skia sidecar。
_SKIA_RENDERER = "krok_skia_subtitle_renderer"


def _entry_name(name: str) -> str:
    """校验会参与路径拼接的安装项名，拒绝空值/分隔符/相对跳转。"""
    if not name or Path(name).name != name or name in (".", ".."):
        raise OSError(SourceMessage("无效的安装项名称：{name}", name=name))
    return name


def _package_entries(new_root: Path, app_exe: str, internal_name: str) -> list[Path]:
    """校验完整包必需项，返回按名字排序的顶层条目。"""
    required = ((app_exe, "file"), (internal_name, "dir"), (_SKIA_RENDERER, "file"))
    for name, kind in required:
        path = new_root / name
        if not (path.is_file() if kind == "file" else path.is_dir()):
            raise OSError(SourceMessage("更新包缺少有效的安装项：{path}", path=name))
    entries = sorted(new_root.iterdir(), key=lambda item: item.name)
    if not entries:
        raise OSError(SourceMessage("更新包为空：{path}", path=new_root))
    return entries


def _install(app_dir: Path, app_exe: str, internal_name: str, new_root: Path, log: logging.Logger) -> None:
    """先在安装卷备齐全部新条目，再逐个切换；写入失败时逆序恢复已动过的路径。

    写入以包内容为准：包里的每个顶层目录都整目录替换（旧目录里的
    多余文件随之消失），每个顶层文件都换新。安装目录里包里没有的条目
    属于用户，不删除也不覆盖。
    """
    for name in (app_exe, internal_name):
        _entry_name(name)
    entries = _package_entries(new_root, app_exe, internal_name)
    for entry in entries:
        if entry.is_symlink():
            raise OSError(SourceMessage("更新包条目不支持符号链接：{path}", path=entry.name))
        target = app_dir / entry.name
        if entry.is_dir() and target.is_symlink():
            # 不能顺着安装目录里的链接把整棵产品目录写到别处。
            raise OSError(SourceMessage("产品目录被符号链接占用：{path}", path=target))

    work = Path(tempfile.mkdtemp(prefix=".lin-k-update-", dir=app_dir))
    switched: list[tuple[Path, Path, Path]] = []  # (target, staged, backup)
    keep_backup = False
    try:
        for index, entry in enumerate(entries):
            staged = work / f"new-{index}"
            if entry.is_dir():
                # PyInstaller 的库别名可以是多级相对链接，必须复制链接本身。
                shutil.copytree(entry, staged, symlinks=True)
            else:
                shutil.copy2(entry, staged)

        for index, entry in enumerate(entries):
            target = app_dir / entry.name
            staged = work / f"new-{index}"
            backup = work / f"old-{index}"
            if os.path.lexists(target):
                os.replace(target, backup)
            switched.append((target, staged, backup))
            os.replace(staged, target)
    except OSError as error:
        # 暂存项消失表示它已切换到原路径；保留原目录和链接形态，不用复制来回滚。
        for target, staged, backup in reversed(switched):
            try:
                if not staged.exists():
                    os.replace(target, staged)
                if os.path.lexists(backup):
                    os.replace(backup, target)
            except OSError as restore_error:
                keep_backup = True
                log.error("恢复 %s 失败：%s，备份在 %s", target, restore_error, work)
        if keep_backup:
            raise OSError(SourceMessage("{error}；未恢复的旧文件保留在 {path}", error=exception_message(error), path=work)) from error
        raise
    finally:
        if not keep_backup:
            try:
                shutil.rmtree(work)
            except OSError as cleanup_error:
                log.warning("清理更新暂存目录 %s 失败：%s", work, cleanup_error)


def apply_update(
    app_dir: Path, app_exe: str, internal_name: str, new_root: Path, log: logging.Logger,
) -> tuple[bool, str]:
    """串行更新同一个 Linux 安装目录，返回独立更新器约定的成功状态和错误文本。"""
    import fcntl

    try:
        directory = os.open(app_dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise OSError(SourceMessage("另一个更新器正在替换此安装目录的文件")) from error
            _install(app_dir, app_exe, internal_name, new_root, log)
            remove_retired_root_files(app_dir, new_root, log)
            # Full replacement invalidates any v2 chain state from a prior
            # partial install.  Best-effort: the files are already in place.
            try:
                (app_dir / internal_name / ".installed_manifest_v2.json").unlink(missing_ok=True)
            except OSError:
                pass
        finally:
            os.close(directory)
    except OSError as error:
        log.error("Linux 完整包安装失败：%s", exception_message(error))
        return False, exception_message(error)
    log.info("Linux 完整包文件替换完成")
    return True, ""
