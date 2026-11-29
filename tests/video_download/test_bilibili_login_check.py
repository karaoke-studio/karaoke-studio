from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator

import pytest
from PyQt6.QtWidgets import QApplication

from krok_helper.settings import AppSettings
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
        # Startup status refresh and QR check share a single network probe.
        assert probe.calls == 1


def test_startup_starts_qr_login_when_not_logged_in(monkeypatch, qr_starts) -> None:
    probe = _BlockingProbe(None)
    probe.release.set()
    for page in _make_page(monkeypatch, probe):
        _wait_until(lambda: bool(qr_starts))

        assert qr_starts == [False]
        assert page.cookie_status_text_label.text() == "未登录"
        assert probe.calls == 1


def test_logout_discards_in_flight_login_result(monkeypatch, qr_starts) -> None:
    probe = _BlockingProbe(BilibiliAccountProfile(nickname="旧账号"))
    for page in _make_page(monkeypatch, probe):
        _wait_until(lambda: probe.calls == 1)

        page._handle_logout_cookie_clicked()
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
