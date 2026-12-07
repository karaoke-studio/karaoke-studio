"""Linux 完整包的包内容驱动安装、符号链接及失败回滚。

只在 Linux 上执行；CI 由 ``.github/workflows/linux-updater-tests.yml`` 运行
（Windows 开发机会整文件 skip）。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import shutil
import stat
import sys

import pytest

from krok_helper.updater_app import linux_install


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="验证 Linux 正式更新器的 POSIX 安装入口")

APP = Path("Lin-K Lyrics")
INTERNAL = Path("_internal")
LIBRARY = INTERNAL / "lib" / "libQt6Core.so.6.11"
MODULE = Path("qml/Krok/SubtitleSkia")
PLUGIN = MODULE / "libsubtitle_skia_preview.so"
FILES = (APP, Path("Updater"), Path("krok_skia_subtitle_renderer"), LIBRARY,
         PLUGIN, MODULE / "qmldir", MODULE / "subtitle_skia_preview.qmltypes")


@pytest.fixture
def packages(tmp_path):
    """每个受管文件在新旧目录内都有可区分的内容。"""
    installed = tmp_path / "installed"
    release = tmp_path / "release"
    for root in (installed, release):
        for relative in FILES:
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f"{root.name}/{relative.as_posix()}".encode("utf-8"))
    return installed, release


def _apply(installed, release):
    """通过独立更新器的 Linux 安装函数写回已经解压的正式包结构。"""
    return linux_install.apply_update(
        installed, str(APP), str(INTERNAL), release, logging.getLogger(__name__),
    )


def _installed_files(installed):
    """记录所有既有产品文件，用于证明失败后没有新旧版本混装。"""
    return {name: (installed / name).read_bytes() for name in FILES}


def test_full_update_keeps_relative_links_and_installs_qml(packages):
    installed, release = packages
    links = {"libQt6Core.so.6": "lib/libQt6Core.so.6.11", "libQt6Core.so": "libQt6Core.so.6"}
    links.update({f"alias-{index}.so": "libQt6Core.so" for index in range(116)})
    for name, target in links.items():
        # 兼容旧更新器曾把链接展开为普通文件的安装。
        (installed / INTERNAL / name).write_bytes(b"old copied library")
        (release / INTERNAL / name).symlink_to(target)
    (release / LIBRARY).chmod(0o755)
    old_only = installed / INTERNAL / "obsolete.so"
    old_only.write_bytes(b"old")
    stale_module_file = installed / MODULE / "removed-in-new.qml"
    stale_module_file.write_bytes(b"stale")
    user_settings = installed / "user-settings.json"
    user_settings.write_bytes(b"user-file")
    expected = _installed_files(release)

    # 同一个完整包可重试，第二次会遇到已经正确安装的符号链接。
    for _ in range(2):
        ok, error = _apply(installed, release)
        assert ok, error
        assert not list(installed.glob(".lin-k-update-*"))
    assert _installed_files(installed) == expected
    assert not old_only.exists()
    assert not stale_module_file.exists()
    # 包外的根条目属于用户，原样保留。
    assert user_settings.read_bytes() == b"user-file"
    for name, target in links.items():
        path = installed / INTERNAL / name
        assert path.is_symlink() and os.readlink(path) == target
        assert path.resolve() == installed / LIBRARY
    assert stat.S_IMODE((installed / LIBRARY).stat().st_mode) == 0o755


def test_old_install_without_qml_receives_entire_preview_module(packages):
    installed, release = packages
    shutil.rmtree(installed / "qml")
    expected = _installed_files(release)
    ok, error = _apply(installed, release)
    assert ok, error
    assert _installed_files(installed) == expected


def test_package_content_installs_new_entries_and_keeps_user_files(packages):
    """包里新增的目录/文件必须落地；安装里包外的条目不能被删。"""
    installed, release = packages
    (release / "plugins").mkdir()
    (release / "plugins" / "new.so").write_bytes(b"new")
    (release / "new-data.bin").write_bytes(b"new")
    user_file = installed / "keep-me.bin"
    user_file.write_bytes(b"user")
    user_dir = installed / "user-data"
    user_dir.mkdir()
    (user_dir / "keep.txt").write_bytes(b"user")

    ok, error = _apply(installed, release)

    assert ok, error
    assert (installed / "plugins" / "new.so").read_bytes() == b"new"
    assert (installed / "new-data.bin").read_bytes() == b"new"
    assert user_file.read_bytes() == b"user"
    assert (user_dir / "keep.txt").read_bytes() == b"user"


@pytest.mark.parametrize("missing", (APP, Path("krok_skia_subtitle_renderer"), INTERNAL))
def test_missing_required_entry_preserves_old_install(packages, missing):
    installed, release = packages
    before = _installed_files(installed)
    target = release / missing
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    ok, error = _apply(installed, release)
    assert not ok and error
    assert _installed_files(installed) == before


def test_failed_install_restores_already_replaced_payload(packages, monkeypatch):
    installed, release = packages
    before = _installed_files(installed)
    destinations = {installed / entry.name for entry in release.iterdir()}
    replace = os.replace
    attempted = []

    def fail_second_replacement(source, destination, *args, **kwargs):
        # 第二个顶层条目写入失败，第一个已经完成；之后允许恢复旧版本。
        if Path(destination) in destinations:
            attempted.append(Path(destination))
            if len(attempted) == 2:
                raise OSError("模拟安装卷写入失败")
        return replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "replace", fail_second_replacement)
    ok, error = _apply(installed, release)
    assert len(attempted) >= 2 and not ok and error
    assert _installed_files(installed) == before
    assert not list(installed.glob(".lin-k-update-*"))


def test_qml_parent_symlink_preserves_external_files(packages, tmp_path):
    installed, release = packages
    external = tmp_path / "external-qml"
    (installed / "qml").rename(external)
    (installed / "qml").symlink_to(external, target_is_directory=True)
    before = _installed_files(installed)
    ok, error = _apply(installed, release)
    assert not ok and error
    assert (installed / "qml").is_symlink()
    assert _installed_files(installed) == before


def test_apply_update_removes_retired_root_files(packages, monkeypatch):
    """停发名单在 Linux 也生效：包里没有的旧根文件会被删除。"""
    from krok_helper.updater_app import retired_files

    installed, release = packages
    monkeypatch.setattr(retired_files, "RETIRED_ROOT_FILES", ("obsolete-root.bin",))
    (installed / "obsolete-root.bin").write_bytes(b"old")
    ok, error = _apply(installed, release)
    assert ok, error
    assert not (installed / "obsolete-root.bin").exists()


def test_locked_install_can_retry_after_other_updater_finishes(packages):
    """同一安装目录有更新器持锁时拒绝写入，锁释放后原请求可重试。"""
    import fcntl

    installed, release = packages
    before = _installed_files(installed)
    lock_fd = os.open(installed, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ok, error = _apply(installed, release)
        assert not ok and error
        assert _installed_files(installed) == before
    finally:
        os.close(lock_fd)
    expected = _installed_files(release)
    ok, error = _apply(installed, release)
    assert ok, error
    assert _installed_files(installed) == expected
