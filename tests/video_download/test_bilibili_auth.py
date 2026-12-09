from __future__ import annotations

import http.cookiejar
import io
import json

from PyQt6.QtGui import QImage

from krok_helper.video_download import bilibili_auth
from krok_helper.video_download.bilibili_auth import BilibiliQrLoginService, render_qr_png

LOGIN_URL = (
    "https://account.bilibili.com/h5/account-auth/scan-web"
    "?navhide=1&callback=close&qrcode_key=0123456789abcdef0123456789abcdef&from="
)


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


class _RecordingOpener:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def open(self, request, timeout=None):
        self.urls.append(request.full_url)
        payload = {"code": 0, "data": {"url": LOGIN_URL, "qrcode_key": "0123456789abcdef0123456789abcdef"}}
        return _Response(json.dumps(payload).encode("utf-8"))


class _CookieManagerStub:
    def __init__(self, opener: _RecordingOpener) -> None:
        self._opener = opener

    def load_cookie_jar(self):
        return http.cookiejar.MozillaCookieJar()

    def build_opener(self, *handlers):
        return self._opener


def test_render_qr_png_produces_a_square_image() -> None:
    image = QImage.fromData(render_qr_png(LOGIN_URL))

    assert not image.isNull()
    assert image.width() == image.height()
    assert image.width() >= 200


def test_qr_ticket_only_contacts_bilibili() -> None:
    """The login URL carries the poll key, so it must never be sent to a third party."""

    opener = _RecordingOpener()
    service = BilibiliQrLoginService(_CookieManagerStub(opener))

    ticket = service.request_qr_ticket()

    assert opener.urls == [bilibili_auth.BILIBILI_QR_GENERATE_URL]
    assert ticket.login_url == LOGIN_URL
    assert not QImage.fromData(ticket.image_bytes).isNull()


def test_render_qr_png_failure_falls_back_to_empty_bytes(monkeypatch) -> None:
    import segno

    def boom(*args, **kwargs):
        raise ValueError("data too large")

    monkeypatch.setattr(segno, "make", boom)

    assert render_qr_png(LOGIN_URL) == b""
