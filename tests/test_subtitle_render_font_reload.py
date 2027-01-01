"""运行期重新枚举系统字体（属性面板「重新载入系统字体」按钮）。"""

from __future__ import annotations

import io
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fontTools.ttLib import TTFont
from PyQt6.QtGui import QFont, QFontDatabase, QFontInfo, QRawFont
from PyQt6.QtWidgets import QApplication

from krok_helper.subtitle_render.n3 import system_font_inventory as inventory

FAMILY = "Krok Reload Fixture"


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


def _font_bytes(family: str = FAMILY) -> bytes:
    font = TTFont(io.BytesIO(inventory._reload_probe_font()))
    for record in font["name"].names:
        if record.nameID in (1, 4):
            record.string = family
        elif record.nameID == 6:
            record.string = family.replace(" ", "")
    buffer = io.BytesIO()
    font.save(buffer)
    return buffer.getvalue()


def test_reload_rebuilds_the_database_and_keeps_application_fonts(qapp):
    font_id = QFontDatabase.addApplicationFontFromData(_font_bytes())
    assert font_id >= 0
    changes: list[int] = []
    record = lambda: changes.append(1)  # noqa: E731
    qapp.fontDatabaseChanged.connect(record)
    try:
        assert inventory.reload_system_fonts()
        assert changes
        families = QFontDatabase.families()
        assert FAMILY in families
        assert inventory._RELOAD_PROBE_FAMILY not in families
    finally:
        qapp.fontDatabaseChanged.disconnect(record)
        QFontDatabase.removeApplicationFont(font_id)


def test_reload_refuses_to_run_off_the_gui_thread(qapp):
    results: list[bool] = []
    worker = threading.Thread(
        target=lambda: results.append(inventory.reload_system_fonts())
    )
    worker.start()
    worker.join()
    assert results == [False]


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="依赖 fontconfig 的用户字体目录"
)
def test_reload_sees_a_font_installed_while_running(
    qapp, tmp_path: Path, monkeypatch, request
):
    fonts_dir = tmp_path / "data" / "fonts"
    fonts_dir.mkdir(parents=True)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    def restore() -> None:
        monkeypatch.undo()
        inventory.reload_system_fonts()

    request.addfinalizer(restore)
    assert inventory.reload_system_fonts()
    if not QFontDatabase.families():
        pytest.skip("当前 Qt 平台不枚举系统字体")
    # 保持与空目录建缓存时完全相同的时间戳，不依赖机器速度或秒边界。
    before = fonts_dir.stat()
    (fonts_dir / "installed.ttf").write_bytes(_font_bytes())
    os.utime(fonts_dir, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert FAMILY not in QFontDatabase.families()

    assert inventory.reload_system_fonts()

    assert FAMILY in QFontDatabase.families()
    assert QFontInfo(QFont(FAMILY)).family() == FAMILY


def test_reload_reconciles_windows_registrations(qapp, tmp_path, monkeypatch):
    # 模拟注册表，字体注册、可见性和撤销都走真正的 Qt。
    monkeypatch.setattr(inventory, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(inventory, "_APP_FONT_IDS", [])
    path = tmp_path / "legacy.ttf"
    entries = [inventory.InstalledFontFile(path)]
    monkeypatch.setattr(inventory, "installed_font_files", lambda: entries)
    unrelated = "Krok Independent Fixture"
    other_id = QFontDatabase.addApplicationFontFromData(_font_bytes(unrelated))
    assert other_id >= 0
    try:
        path.write_bytes(_font_bytes())
        assert inventory.reload_system_fonts()
        assert FAMILY in QFontDatabase.families()

        # 同路径、同族名替换，检查实际载入的字体表，不只看下拉框中的名字。
        def revision():
            raw = QRawFont.fromFont(QFont(FAMILY))
            return bytes(raw.fontTable("head"))[4:8]

        assert revision() == b"\x00\x01\x00\x00"
        font = TTFont(path)
        font["head"].fontRevision = 2.0
        font.save(path)
        assert inventory.reload_system_fonts()
        assert revision() == b"\x00\x02\x00\x00"

        entries.clear()
        assert inventory.reload_system_fonts()
        assert FAMILY not in QFontDatabase.families()
        assert unrelated in QFontDatabase.families()
    finally:
        inventory.reset_registration_state()
        QFontDatabase.removeApplicationFont(other_id)


@pytest.mark.parametrize("failure", ["directory", "init"])
def test_reload_reports_fontconfig_failure(qapp, tmp_path, monkeypatch, failure):
    import ctypes

    monkeypatch.setattr(inventory, "sys", SimpleNamespace(platform="linux"))
    fc = Mock()
    fc.FcStrListNext.side_effect = [os.fsencode(tmp_path), None]
    fc.FcDirCacheRead.return_value = None if failure == "directory" else 42
    fc.FcInitReinitialize.return_value = 0
    monkeypatch.setattr(ctypes, "CDLL", lambda _name: fc)

    assert not inventory.reload_system_fonts()
    fc.FcStrListDone.assert_called_once_with(fc.FcConfigGetFontDirs.return_value)
    if failure == "init":
        fc.FcDirCacheUnload.assert_called_once_with(42)
        fc.FcInitReinitialize.assert_called_once()
    else:
        fc.FcInitReinitialize.assert_not_called()
