from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from email.message import Message

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QThread, Qt
from PyQt6.QtWidgets import QApplication, QMainWindow, QStackedWidget, QWidget

from krok_helper.settings import AppSettings
from krok_helper.video_download.bilibili_auth import BilibiliQrLoginService, QrLoginTicket
from krok_helper.video_download.cookie_manager import BilibiliAccountProfile, CookieManager
from krok_helper.video_download.video_download_page import VideoDownloadPage


def _wait_until(condition: Callable[[], bool], timeout: float = 5.0) -> None:
    app = QApplication.instance()
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting for background login check"
        app.processEvents()
        time.sleep(0.005)


class _BlockingProbe:
    """Stands in for the network: blocks until released, like a stalled DNS lookup."""

    def __init__(self, profile: BilibiliAccountProfile | None) -> None:
        self.profile = profile
        self.release = threading.Event()
        self.calls = 0

    def __call__(self, _manager: CookieManager) -> BilibiliAccountProfile | None:
        self.calls += 1
        assert self.release.wait(10), "probe was never released"
        return self.profile


@pytest.fixture
def qr_starts(monkeypatch: pytest.MonkeyPatch, tmp_path) -> list[bool]:
    QApplication.instance() or QApplication([])
    # Logout deletes the cookie file: never let it touch the real profile.
    monkeypatch.setattr(
        CookieManager, "resolved_cookie_path", lambda _self, platform="bilibili": tmp_path / f"{platform}.txt"
    )
    started: list[bool] = []
    original = VideoDownloadPage._start_qr_login_unless_logged_in

    def record(self, profile, force_restart=False):
        if profile is None:
            started.append(force_restart)
            return
        original(self, profile, force_restart)

    monkeypatch.setattr(VideoDownloadPage, "_start_qr_login_unless_logged_in", record)
    monkeypatch.setattr(VideoDownloadPage, "_refresh_youtube_cookie_status", lambda _self: None)
    monkeypatch.setattr(CookieManager, "check_login_status", lambda _self, *_args: False)
    return started


def _make_page(monkeypatch: pytest.MonkeyPatch, probe: _BlockingProbe) -> Iterator[VideoDownloadPage]:
    monkeypatch.setattr(CookieManager, "get_account_profile", lambda self: probe(self))
    page = VideoDownloadPage(AppSettings(), lambda: None)
    try:
        yield page
    finally:
        probe.release.set()
        page.close()
        page.deleteLater()


def test_page_construction_does_not_wait_for_login_probe(monkeypatch, qr_starts) -> None:
    probe = _BlockingProbe(BilibiliAccountProfile(nickname="测试用户"))
    for page in _make_page(monkeypatch, probe):
        # Construction returned while the probe is still blocked.
        assert page.cookie_status_text_label.text() == "检查中…"
        _wait_until(lambda: probe.calls == 1)

        probe.release.set()
        _wait_until(lambda: page._bilibili_profile is not None)

        assert page.cookie_status_text_label.text() == "已登录"
        assert page.account_name_label.text() == "测试用户"
        assert qr_starts == []
        # Startup only checks account status.
        assert probe.calls == 1


def test_qr_login_starts_only_when_account_is_opened(monkeypatch, qr_starts) -> None:
    probe = _BlockingProbe(None)
    probe.release.set()
    for page in _make_page(monkeypatch, probe):
        _wait_until(lambda: page.cookie_status_text_label.text() == "未登录")
        assert not qr_starts and probe.calls == 1
        page.bilibili_status_row.action.click()
        _wait_until(lambda: bool(qr_starts))

        assert qr_starts == [False]
        assert page.cookie_status_text_label.text() == "未登录"
        assert probe.calls == 2


def test_logout_discards_in_flight_login_result(monkeypatch, qr_starts) -> None:
    probe = _BlockingProbe(BilibiliAccountProfile(nickname="旧账号"))
    for page in _make_page(monkeypatch, probe):
        _wait_until(lambda: probe.calls == 1)

        changes: list[bool] = []
        page.bilibiliAccountChanged.connect(lambda: changes.append(True))
        page._handle_logout_cookie_clicked()
        assert changes == [True]  # step 7 follows when it shares this account
        probe.release.set()
        _wait_until(lambda: page._bilibili_check_inflight is None)

        assert page._bilibili_profile is None
        assert page.cookie_status_text_label.text() == "未登录"
        assert qr_starts == [True]


def test_request_during_probe_runs_a_fresh_probe(monkeypatch, qr_starts) -> None:
    probe = _BlockingProbe(None)
    for page in _make_page(monkeypatch, probe):
        _wait_until(lambda: probe.calls == 1)

        page._refresh_cookie_status()
        probe.release.set()

        _wait_until(lambda: probe.calls == 2 and page._bilibili_check_inflight is None)


@pytest.mark.parametrize("action", ["complete", "cancel_queued", "close_dialog", "destroy_during_poll"])
def test_qr_result_only_commits_while_its_page_owns_the_login(monkeypatch, tmp_path, action):
    """打开账号窗口启动扫码。覆盖主窗口销毁时的在途请求，以及已排队的扫码成功回调。"""
    cookie = tmp_path / "bilibili.txt"
    monkeypatch.setattr(CookieManager, "resolved_cookie_path", lambda *args: cookie)
    monkeypatch.setattr(CookieManager, "get_account_profile", lambda *args: None)
    monkeypatch.setattr(CookieManager, "check_login_status", lambda *args: False)
    monkeypatch.setattr(VideoDownloadPage, "_refresh_youtube_cookie_status", lambda self: None)
    monkeypatch.setattr(BilibiliQrLoginService, "request_qr_ticket", lambda self: QrLoginTicket("", "qa", b""))
    entered, release = threading.Event(), threading.Event()
    threads = []

    def poll_response(service, url):
        threads.append(threading.current_thread())
        entered.set()
        assert release.wait(10), "测试未放行正在等待的扫码请求"
        headers = Message()
        headers["Set-Cookie"] = "SESSDATA=qa-cookie; Domain=.bilibili.com; Path=/"
        return {"data": {"code": 0}}, headers

    monkeypatch.setattr(BilibiliQrLoginService, "_request_json_with_headers", poll_response)
    # 复现 .ips 中的对象父链：QMainWindow → QWidget → QWidget → QStackedWidget → 下载页。
    host = QMainWindow()
    central = QWidget(host)
    host.setCentralWidget(central)
    stack = QStackedWidget(QWidget(central))
    page = VideoDownloadPage(AppSettings(), lambda: None, host)
    stack.addWidget(page)
    changes: list[bool] = []
    page.bilibiliAccountChanged.connect(lambda: changes.append(True))
    try:
        page.bilibili_status_row.action.click()
        _wait_until(entered.is_set)
        assert page.parent() is stack
        assert not page.findChildren(QThread, options=Qt.FindChildOption.FindDirectChildrenOnly)
        if action == "destroy_during_poll":
            page.shutdown_login()
            sip.delete(host)
        release.set()
        # 网络已完成，但 GUI 队列尚未处理这次成功结果，Cookie 必须尚未写入。
        threads[0].join(5)
        assert not threads[0].is_alive() and not cookie.exists()
        if action == "complete":
            _wait_until(lambda: page._qr_login_worker is None)
            assert "qa-cookie" in cookie.read_text(encoding="utf-8")
            assert changes == [True]
        else:
            if action == "close_dialog":
                page.account_dialog.close()
            if action == "cancel_queued":
                page.shutdown_login()
            QApplication.processEvents()
            assert not cookie.exists() and not changes
    finally:
        release.set()
        if not sip.isdeleted(host):
            page.shutdown_login()
            sip.delete(host)


def test_shutdown_drops_inflight_login_probe_before_it_can_start_qr(monkeypatch, qr_starts):
    """工作台已交接后，先前的匿名登录探测不能补开一轮新的二维码请求。"""
    probe = _BlockingProbe(None)
    for page in _make_page(monkeypatch, probe):
        _wait_until(lambda: probe.calls == 1)
        page.shutdown_login()
        probe.release.set()
        _wait_until(lambda: page._bilibili_check_inflight is None)
        assert qr_starts == []
