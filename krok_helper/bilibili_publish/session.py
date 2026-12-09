"""HTTP session for the creator center web endpoints."""

from __future__ import annotations

import http.cookiejar
import time
from typing import Any

from krok_helper.messages import SourceMessage

MEMBER_HOST = "https://member.bilibili.com"
API_HOST = "https://api.bilibili.com"
WEB_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)
DEFAULT_TIMEOUT = 30


class BilibiliApiError(RuntimeError):
    """Bilibili answered with a non-zero ``code``; ``message`` is its own text."""

    def __init__(self, code: int, message: str, *, action: str = "") -> None:
        self.code = code
        self.message = message
        self.action = action
        if message:
            text = SourceMessage("B 站返回错误（{code}）：{message}", code=code, message=message)
        else:
            text = SourceMessage("B 站返回错误（{code}）", code=code)
        super().__init__(text)


class NotLoggedInError(BilibiliApiError):
    def __init__(self) -> None:
        super().__init__(-101, "")
        self.args = (SourceMessage("尚未登录 B 站，请先在第 1 步扫码登录。"),)


def millis() -> int:
    return int(time.time() * 1000)


class CreatorSession:
    """Cookie-authenticated session; ``client`` is anything with ``requests.Session.request``."""

    def __init__(self, client: Any, cookie_jar: http.cookiejar.CookieJar, *, proxies: dict | None = None) -> None:
        self.http = client
        self.proxies = proxies
        self.cookie_jar = cookie_jar
        cookies = getattr(client, "cookies", None)
        if cookies is not None:
            for cookie in cookie_jar:
                cookies.set_cookie(cookie)
        headers = getattr(client, "headers", None)
        if headers is not None:
            headers.update({"User-Agent": WEB_USER_AGENT, "Referer": f"{MEMBER_HOST}/"})

    @classmethod
    def from_cookie_manager(cls, cookie_manager, app_settings=None) -> "CreatorSession":
        from krok_helper.network import load_current_app_settings, requests_session_for_app_settings

        settings = app_settings if app_settings is not None else load_current_app_settings()
        client, proxies = requests_session_for_app_settings(settings)
        return cls(client, cookie_manager.load_cookie_jar(), proxies=proxies)

    def cookie(self, name: str) -> str:
        for cookie in self.cookie_jar:
            if cookie.name == name and "bilibili" in (cookie.domain or "") and cookie.value:
                return cookie.value
        return ""

    @property
    def csrf(self) -> str:
        token = self.cookie("bili_jct")
        if not token:
            raise NotLoggedInError()
        return token

    @property
    def mid(self) -> int:
        try:
            return int(self.cookie("DedeUserID"))
        except ValueError:
            return 0

    def request(self, method: str, url: str, *, timeout: float = DEFAULT_TIMEOUT, **kwargs):
        headers = dict(kwargs.pop("headers", None) or {})
        if method.upper() != "GET" and url.startswith(MEMBER_HOST):
            headers.setdefault("Origin", MEMBER_HOST)
        response = self.http.request(
            method, url, headers=headers or None, proxies=self.proxies, timeout=timeout, **kwargs
        )
        response.raise_for_status()
        return response

    def call(self, method: str, url: str, *, action: str = "", **kwargs) -> Any:
        """Request ``url`` and return ``data`` of a ``{"code": 0, "data": ...}`` reply."""

        payload = self.request(method, url, **kwargs).json()
        code = int(payload.get("code", -1))
        if code == -101:
            raise NotLoggedInError()
        if code != 0:
            raise BilibiliApiError(code, str(payload.get("message") or ""), action=action)
        return payload.get("data")
