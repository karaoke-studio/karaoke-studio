"""弹窗标题栏：跟随工作台主题，且不改变弹窗原本给内容留的尺寸。"""

from __future__ import annotations

import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QDialog, QLabel, QVBoxLayout

from krok_helper import workbench_titlebar
from krok_helper.config import APP_TITLE
from krok_helper.qfluent_compat import ModelessDialog
from krok_helper.theme_workbench import WorkbenchPalette
from krok_helper.workbench_titlebar import DialogTitleBar, NativeDialogCaptions, install_dialog_titlebar


@pytest.fixture(autouse=True)
def _normal_contrast(monkeypatch):
    monkeypatch.setattr(workbench_titlebar, "_high_contrast", lambda: False)


@pytest.fixture
def make_dialog(qapp):
    dialogs = []

    def make(cls=QDialog, **size) -> QDialog:
        dialog = cls()
        body = QLabel("内容", dialog)
        body.setMinimumSize(300, 120)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(body)
        for setter, value in size.items():
            getattr(dialog, setter)(*value)
        dialog.body = body
        dialogs.append(dialog)
        return dialog

    yield make
    for dialog in dialogs:
        dialog.close()
        dialog.deleteLater()


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize(("size", "content"), [
    ({}, (300, 120)),
    ({"resize": (500, 300)}, (500, 300)),
    ({"setMinimumSize": (420, 260)}, (420, 260)),
    ({"setFixedSize": (400, 200)}, (400, 200)),
], ids=["layout", "resize", "minimum", "fixed"])
def test_titlebar_is_added_on_top_of_the_content_size(qapp, make_dialog, size, content):
    dialog = make_dialog(**size)
    bar = install_dialog_titlebar(dialog)
    dialog.show()
    qapp.processEvents()
    assert bar.geometry().getRect() == (0, 0, content[0], bar.HEIGHT)
    assert dialog.body.geometry().getRect() == (0, bar.HEIGHT, *content)
    if "setFixedSize" in size:
        assert dialog.minimumSize() == dialog.maximumSize() == dialog.size()


def test_layout_driven_minimum_still_grows_with_the_content(qapp, make_dialog):
    dialog = make_dialog(resize=(500, 300))
    bar = install_dialog_titlebar(dialog)
    dialog.show()
    dialog.body.setMinimumHeight(400)
    qapp.processEvents()
    assert dialog.minimumHeight() == 400 + bar.HEIGHT


def test_high_contrast_keeps_the_native_caption_and_size(qapp, make_dialog, monkeypatch):
    monkeypatch.setattr(workbench_titlebar, "_high_contrast", lambda: True)
    dialog = make_dialog(resize=(500, 300))
    bar = install_dialog_titlebar(dialog)
    dialog.show()
    qapp.processEvents()
    assert bar.isHidden()
    assert dialog.body.geometry().getRect() == (0, 0, 500, 300)


def test_frameless_dialogs_keep_their_own_frame(qapp, make_dialog):
    dialog = make_dialog()
    dialog.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
    assert install_dialog_titlebar(dialog) is None


def test_titlebar_text_buttons_and_close(qapp, make_dialog):
    dialog = make_dialog()
    dialog.setWindowTitle(f"{APP_TITLE} - 全局设置")
    bar = install_dialog_titlebar(dialog)
    assert bar.title() == "全局设置"
    assert bar.minimize is None and bar.maximize is None
    assert bar.close_button.toolTip() == bar.close_button.accessibleName() != ""
    dialog.show()
    bar.close_button.click()
    assert not dialog.isVisible()

    sizable = make_dialog()
    sizable.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
    assert install_dialog_titlebar(sizable).maximize is not None


@pytest.mark.parametrize("dark", [False, True])
def test_titlebar_shares_the_dialog_background_and_theme(qapp, make_dialog, monkeypatch, dark):
    p = WorkbenchPalette(dark)
    monkeypatch.setattr(workbench_titlebar, "palette", lambda: p)
    dialog = make_dialog(resize=(500, 300))
    dialog.setStyleSheet(f"QDialog {{ background: {p.panel_bg}; }}")
    dialog.setWindowTitle("标题")
    bar = install_dialog_titlebar(dialog)
    dialog.show()
    qapp.processEvents()
    image = dialog.grab().toImage()
    ratio = image.devicePixelRatio()
    # 避开左上角柔光和右侧按钮，标题栏与正文是同一个底色。
    for y in (bar.HEIGHT // 2, bar.HEIGHT + 100):
        assert image.pixelColor(round(430 * ratio), round(y * ratio)) == QColor(p.panel_bg)


def test_native_captions_follow_dialog_shows_and_theme_changes(qapp, make_dialog, monkeypatch):
    synced = []
    monkeypatch.setattr(workbench_titlebar, "sync_shell_titlebar", synced.append)
    owner = QLabel()
    captions = NativeDialogCaptions(owner)
    dialog, hidden = make_dialog(), make_dialog()
    QApplication.sendEvent(owner, QEvent(QEvent.Type.Show))
    assert synced == []
    dialog.show()
    assert synced == [dialog]
    synced.clear()
    captions.sync_visible()
    assert dialog in synced and hidden not in synced
    owner.deleteLater()


def test_modeless_dialog_keeps_native_drag_resize_and_shadow(qapp, make_dialog):
    if qapp.platformName() != "windows":
        pytest.skip("需要 Windows 原生窗口消息")
    import win32con as win
    import win32gui

    def shown(**size):
        dialog = make_dialog(ModelessDialog, **size)
        dialog.show()
        qapp.processEvents()
        return dialog, dialog._title_bar

    def hit(dialog, x, y=20):
        hwnd, ratio = int(dialog.winId()), dialog.devicePixelRatioF()
        x, y = win32gui.ClientToScreen(hwnd, (round(x * ratio), round(y * ratio)))
        return win32gui.SendMessage(hwnd, win.WM_NCHITTEST, 0, ((y & 0xFFFF) << 16) | (x & 0xFFFF))

    dialog, bar = shown(resize=(500, 300))
    assert isinstance(bar, DialogTitleBar)
    assert dialog.body.geometry().getRect() == (0, bar.HEIGHT, 500, 300)
    hwnd = int(dialog.winId())
    assert win32gui.ClientToScreen(hwnd, (0, 0))[1] == win32gui.GetWindowRect(hwnd)[1]
    assert win32gui.GetWindowLong(hwnd, win.GWL_STYLE) & win.WS_CAPTION == win.WS_CAPTION
    assert hit(dialog, 32) == win.HTSYSMENU
    assert hit(dialog, 250) == win.HTCAPTION
    assert hit(dialog, 250, 2) == win.HTTOP
    assert hit(dialog, 2, 2) == win.HTTOPLEFT
    assert hit(dialog, 498, 2) == win.HTTOPRIGHT
    assert hit(dialog, bar.close_button.x() + 20) == win.HTCLIENT
    assert hit(dialog, 250, bar.HEIGHT + 20) == win.HTCLIENT

    dialog.hide()
    dialog.show()
    qapp.processEvents()
    assert dialog.body.geometry().getRect() == (0, bar.HEIGHT, 500, 300)

    fixed, bar = shown(setFixedSize=(400, 200))
    assert fixed.body.geometry().getRect() == (0, bar.HEIGHT, 400, 200)
    assert hit(fixed, 200, 2) == hit(fixed, 2, 2) == win.HTCAPTION
