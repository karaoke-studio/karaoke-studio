"""Linux 完整包安装。只替换工作台管理的文件，保留用户文件及 POSIX 链接。"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import shutil
import tempfile

from krok_helper.messages import SourceMessage, exception_message


_QML_MODULE = Path("qml/Krok/SubtitleSkia")
_QML_FILES = ("qmldir", "subtitle_skia_preview.qmltypes", "libsubtitle_skia_preview.so")


def _install(app_dir: Path, app_exe: str, internal_name: str, new_root: Path, log: logging.Logger) -> None:
    """先在安装卷备齐全部新文件，再切换；写入失败时逆序恢复已动过的路径。"""
    for name in (app_exe, internal_name):
        if not name or Path(name).name != name or name in (".", ".."):
            raise OSError(SourceMessage("无效的安装项名称：{name}", name=name))
    runtime = Path(internal_name)
    files = [
        runtime,
        Path("Updater"),
        Path("krok_skia_subtitle_renderer"),
        *(_QML_MODULE / name for name in _QML_FILES),
        Path(app_exe),
    ]
    if (new_root / "UpdaterEx").is_file():
        files.append(Path("UpdaterEx"))

    # 包和已安装模块的中间目录都不能通过链接把写操作导向另一个目录。
    module_dirs = [Path("qml"), _QML_MODULE.parent, _QML_MODULE]
    for directory in module_dirs:
        for root in (new_root, app_dir):
            if (root / directory).is_symlink():
                raise OSError(SourceMessage("QML 模块路径是符号链接：{path}", path=root / directory))

    work = Path(tempfile.mkdtemp(prefix=".lin-k-update-", dir=app_dir))
    switched = []
    created_dirs = []
    keep_backup = False
    try:
        for index, relative in enumerate(files):
            source = new_root / relative
            staged = work / f"new-{index}"
            if relative == runtime and source.is_dir() and not source.is_symlink():
                # PyInstaller 的库别名可以是多级相对链接，必须复制链接本身。
                shutil.copytree(source, staged, symlinks=True)
            elif relative != runtime and source.is_file() and not source.is_symlink():
                shutil.copy2(source, staged)
            else:
                raise OSError(SourceMessage("更新包缺少有效的安装项：{path}", path=relative))

        for directory in module_dirs:
            parent = app_dir / directory
            if not parent.exists():
                parent.mkdir()
                created_dirs.append(parent)
        for index, relative in enumerate(files):
            target = app_dir / relative
            staged = work / f"new-{index}"
            backup = work / f"old-{index}"
            if os.path.lexists(target):
                if relative != runtime and target.is_dir() and not target.is_symlink():
                    raise OSError(SourceMessage("产品文件位置被目录占用：{path}", path=target))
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
        for directory in reversed(created_dirs):
            try:
                directory.rmdir()
            except OSError as cleanup_error:
                log.warning("清理新建的空目录 %s 失败：%s", directory, cleanup_error)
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
