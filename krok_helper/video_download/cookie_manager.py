from __future__ import annotations

import http.cookiejar
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from krok_helper.messages import SourceMessage, exception_message
from krok_helper.app_paths import LEGACY_APP_NAMES
from krok_helper.config import APP_NAME
from krok_helper.network import (
    build_urllib_opener_for_app_settings,
    load_current_app_settings,
    proxy_cli_args_for_app_settings,
    proxy_url_for_app_settings,
    subprocess_env_for_app_settings,
)
from .download_task import SOURCE_BILIBILI, SOURCE_YOUTUBE


@dataclass(slots=True)
class BilibiliAccountProfile:
    nickname: str
    avatar_url: str = ""
    avatar_bytes: bytes = b""


class CookieManager:
    def __init__(self, cookie_path: str = "", app_settings=None) -> None:
        self._configured_path = cookie_path.strip()
        self._app_settings = app_settings

    def set_cookie_path(self, cookie_path: str) -> None:
        self._configured_path = cookie_path.strip()

    def _settings(self):
        return self._app_settings or load_current_app_settings()

    def default_cookie_path(self, platform: str = SOURCE_BILIBILI) -> Path:
        filename = "youtube_cookies.txt" if platform == SOURCE_YOUTUBE else "bilibili_cookies.txt"
        appdata = os.getenv("APPDATA")
        if os.name == "nt" and appdata:
            return Path(appdata) / APP_NAME / "video_download" / filename
        return Path.home() / ".config" / APP_NAME.lower().replace(" ", "-") / filename

    def resolved_cookie_path(self, platform: str = SOURCE_BILIBILI) -> Path:
        if platform == SOURCE_BILIBILI and self._configured_path:
            return Path(self._configured_path).expanduser()
        path = self.default_cookie_path(platform)
        if path.exists():
            return path
        if not self._is_builtin_default_cookie_path(path):
            return path
        return next(
            (legacy for legacy in self._legacy_default_cookie_paths(platform) if legacy.exists()),
            path,
        )

    def _legacy_default_cookie_paths(self, platform: str = SOURCE_BILIBILI) -> list[Path]:
        """历史应用名下的默认 Cookie 路径，按 ``LEGACY_APP_NAMES`` 顺序（越新越靠前）。

        正常情况下 :func:`~krok_helper.app_paths.migrate_app_data_dir` 已经把整个
        用户数据目录搬过来了，Cookie 也跟着走。这里是迁移失败（目录被占用 / 跨盘）
        时的双保险。
        """

        filename = "youtube_cookies.txt" if platform == SOURCE_YOUTUBE else "bilibili_cookies.txt"
        appdata = os.getenv("APPDATA")
        paths: list[Path] = []
        for name in LEGACY_APP_NAMES:
            if os.name == "nt" and appdata:
                paths.append(Path(appdata) / name / "video_download" / filename)
            else:
                paths.append(Path.home() / ".config" / name.lower().replace(" ", "-") / filename)
        return paths

    def _is_builtin_default_cookie_path(self, path: Path) -> bool:
        parts = path.parts
        if os.name == "nt":
            return len(parts) >= 3 and parts[-3] == APP_NAME and parts[-2] == "video_download"
        return len(parts) >= 2 and parts[-2] == APP_NAME.lower().replace(" ", "-")

    def build_opener(self, *handlers):
        return build_urllib_opener_for_app_settings(self._settings(), *handlers)

    def has_cookie(self, platform: str = SOURCE_BILIBILI) -> bool:
        path = self.resolved_cookie_path(platform)
        return path.is_file() and path.stat().st_size > 0

    def get_cookie_path(self, platform: str = SOURCE_BILIBILI) -> str | None:
        path = self.resolved_cookie_path(platform)
        return str(path) if path.exists() else None

    def clear(self, platform: str = SOURCE_BILIBILI) -> None:
        path = self.resolved_cookie_path(platform)
        if path.exists():
            path.unlink()
        if platform == SOURCE_YOUTUBE:
            path.with_suffix(".verified").unlink(missing_ok=True)

    def clear_cookie(self) -> None:
        self.clear(SOURCE_BILIBILI)

    def load_cookie_jar(self, platform: str = SOURCE_BILIBILI) -> http.cookiejar.MozillaCookieJar:
        path = self.resolved_cookie_path(platform)
        jar = http.cookiejar.MozillaCookieJar(str(path))
        if path.is_file():
            jar.load(ignore_discard=True, ignore_expires=True)
        return jar

    def save_cookie_jar(self, jar: http.cookiejar.MozillaCookieJar, platform: str = SOURCE_BILIBILI) -> Path:
        path = self.resolved_cookie_path(platform)
        path.parent.mkdir(parents=True, exist_ok=True)
        for cookie in jar:
            cookie.discard = False
        jar.filename = str(path)
        jar.save(ignore_discard=True, ignore_expires=True)
        return path

    def set_cookie(
        self,
        jar: http.cookiejar.MozillaCookieJar,
        *,
        name: str,
        value: str,
        domain: str = ".bilibili.com",
        path: str = "/",
        expires: int | None = None,
        secure: bool = True,
        http_only: bool = False,
    ) -> None:
        cookie = http.cookiejar.Cookie(
            version=0,
            name=name,
            value=value,
            port=None,
            port_specified=False,
            domain=domain,
            domain_specified=True,
            domain_initial_dot=domain.startswith("."),
            path=path,
            path_specified=True,
            secure=secure,
            expires=expires,
            discard=False,
            comment=None,
            comment_url=None,
            rest={"HttpOnly": None} if http_only else {},
            rfc2109=False,
        )
        jar.set_cookie(cookie)

    def check_login_status(self, platform: str = SOURCE_BILIBILI) -> bool:
        if platform == SOURCE_YOUTUBE:
            return self.youtube_cookie_status() == "已验证"
        if not self.has_cookie(SOURCE_BILIBILI):
            return False

        try:
            payload = self._fetch_nav_payload()
            return bool(payload.get("data", {}).get("isLogin"))
        except Exception:
            return self._has_valid_sessdata_locally()

    def get_profile(self, platform: str = SOURCE_BILIBILI) -> BilibiliAccountProfile | None:
        if platform == SOURCE_YOUTUBE:
            status = self.youtube_cookie_status()
            if status == "未登录":
                return None
            return BilibiliAccountProfile(nickname=status)

        try:
            payload = self._fetch_nav_payload()
        except Exception:
            return None

        data = payload.get("data") or {}
        if not data.get("isLogin"):
            return None

        avatar_url = str(data.get("face") or "")
        return BilibiliAccountProfile(
            nickname=str(data.get("uname") or "Bilibili 用户"),
            avatar_url=avatar_url,
            avatar_bytes=self._fetch_bytes(avatar_url),
        )

    def get_account_profile(self) -> BilibiliAccountProfile | None:
        return self.get_profile(SOURCE_BILIBILI)

    @staticmethod
    def _youtube_auth_digest(jar) -> str:
        from .youtube_web_login import YOUTUBE_AUTH_COOKIES, youtube_domain
        entries = sorted((c.domain, c.path, c.name, c.value) for c in jar
                         if youtube_domain(c.domain) and c.name in YOUTUBE_AUTH_COOKIES
                         and c.value and (c.expires == 0 or not c.is_expired()))
        return hashlib.sha256(json.dumps(entries).encode()).hexdigest() if entries else ""

    def youtube_cookie_status(self) -> str:
        try:
            jar = self.load_cookie_jar(SOURCE_YOUTUBE)
            digest = self._youtube_auth_digest(jar)
            if not digest:
                return "未登录"
            marker = self.resolved_cookie_path(SOURCE_YOUTUBE).with_suffix(".verified")
            if marker.is_file() and marker.read_text(encoding="ascii").strip() == digest:
                return "已验证"
            return "已导入，待验证"
        except (OSError, ValueError, http.cookiejar.LoadError):
            return "未登录"

    def import_youtube_cookie_file(self, source: Path, *, verified: bool = False) -> Path:
        """Import any browser's Netscape export; never replace a working jar on failure."""
        from .youtube_web_login import youtube_domain
        incoming = http.cookiejar.MozillaCookieJar(str(source))
        try:
            incoming.load(ignore_discard=True, ignore_expires=True)
        except (OSError, ValueError, http.cookiejar.LoadError) as exc:
            raise ValueError("无法读取 Cookie 文件，请选择 Netscape 格式的 cookies.txt。") from exc
        jar = http.cookiejar.MozillaCookieJar()
        for cookie in incoming:
            # Browser exports/yt-dlp use 0 for session cookies; stdlib's
            # MozillaCookieJar otherwise interprets it as expired in 1970.
            if cookie.expires == 0:
                cookie.expires = None
            if youtube_domain(cookie.domain) and not cookie.is_expired():
                cookie.discard = False
                jar.set_cookie(cookie)
        digest = self._youtube_auth_digest(jar)
        if not digest:
            raise ValueError("文件中没有有效的 YouTube 登录 Cookie，请登录后重新导出。")
        target = self.resolved_cookie_path(SOURCE_YOUTUBE)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="youtube-import-", suffix=".tmp", dir=target.parent)
        os.close(fd)
        candidate = Path(name)
        try:
            jar.save(str(candidate), ignore_discard=True, ignore_expires=False)
            os.replace(candidate, target)
        finally:
            candidate.unlink(missing_ok=True)
        marker = target.with_suffix(".verified")
        # A marker failure only downgrades the UI to pending; imported cookies
        # remain usable. The marker contains a digest, never cookie values.
        try:
            marker.unlink(missing_ok=True)
            if verified:
                marker.write_text(digest, encoding="ascii")
        except OSError:
            pass
        return target

    def import_from_browser(self, platform: str, browser: str) -> Path:
        if platform != SOURCE_YOUTUBE:
            raise ValueError("当前仅支持导入 YouTube 浏览器 Cookie。")
        browser_name = browser.strip().lower()
        if browser_name != "firefox":
            raise ValueError(
                "此浏览器直接读取接口仅支持 Firefox；其他浏览器请使用网页登录或导入 Cookie 文件。"
            )

        path = self.resolved_cookie_path(SOURCE_YOUTUBE)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self._temporary_cookie_path(path)

        try:
            from yt_dlp import YoutubeDL
        except ModuleNotFoundError:
            self._import_from_browser_with_cli(browser_name, temp_path)
        else:
            self._import_from_browser_with_python(YoutubeDL, browser_name, temp_path)

        if not self._is_valid_cookie_file(temp_path):
            try:
                temp_path.unlink()
            except OSError:
                pass
            raise RuntimeError("未能从浏览器导入有效 Cookie。请确认浏览器中已登录 YouTube。")
        os.replace(temp_path, path)
        return path

    def _import_from_browser_with_python(self, youtube_dl, browser_name: str, path: Path) -> None:
        options = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "cookiesfrombrowser": (browser_name,),
        }
        proxy_url = proxy_url_for_app_settings(self._settings())
        if proxy_url:
            options["proxy"] = proxy_url
        try:
            with youtube_dl(options) as ydl:
                ydl.cookiejar.save(str(path), ignore_discard=True, ignore_expires=True)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(SourceMessage(
                "从 {browser} 导入 Cookie 失败：{exc}",
                browser=browser_name.title(), exc=exception_message(exc),
            )) from exc

    def _import_from_browser_with_cli(self, browser_name: str, path: Path) -> None:
        cli = shutil.which("yt-dlp")
        if not cli:
            raise RuntimeError("未找到 yt-dlp。请安装 yt-dlp 后再导入浏览器 Cookie。")
        command = [
            cli,
            "--cookies-from-browser",
            browser_name,
            "--cookies",
            str(path),
            "--skip-download",
            "--dump-single-json",
            "--no-warnings",
            "--no-update",
            "https://www.youtube.com/",
        ]
        proxy_args = proxy_cli_args_for_app_settings(self._settings())
        if proxy_args:
            command[1:1] = proxy_args
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            check=False,
            timeout=60,
            env=subprocess_env_for_app_settings(self._settings()),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode != 0 and not path.exists():
            message = completed.stderr.strip() or completed.stdout.strip() or "yt-dlp 导入失败"
            raise RuntimeError(message)

    def _temporary_cookie_path(self, final_path: Path) -> Path:
        handle, name = tempfile.mkstemp(
            prefix=f"{final_path.stem}.",
            suffix=".tmp",
            dir=str(final_path.parent),
        )
        os.close(handle)
        temp_path = Path(name)
        temp_path.unlink()
        return temp_path

    def _is_valid_cookie_file(self, path: Path) -> bool:
        if not path.is_file() or path.stat().st_size <= 0:
            return False
        jar = http.cookiejar.MozillaCookieJar(str(path))
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
        except Exception:
            return False
        return any(True for _cookie in jar)

    def _has_valid_sessdata_locally(self) -> bool:
        path = self.resolved_cookie_path(SOURCE_BILIBILI)
        if not path.is_file():
            return False

        try:
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) < 7:
                    continue
                domain, _flag, cookie_path, _secure, expires, name, value = parts[:7]
                domain = domain.lower()
                name = name.strip()
                value = value.strip()
                if "bilibili" not in domain:
                    continue
                if name != "SESSDATA" or not value:
                    continue
                if cookie_path not in ("/", ""):
                    continue
                if expires.isdigit() and int(expires) not in (0, 2147483647) and int(expires) < int(time.time()):
                    return False
                return True
        except Exception:
            return False
        return False

    def _fetch_nav_payload(self) -> dict:
        jar = self.load_cookie_jar()
        opener = self.build_opener(urllib.request.HTTPCookieProcessor(jar))
        request = urllib.request.Request(
            "https://api.bilibili.com/x/web-interface/nav",
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://www.bilibili.com/",
            },
        )
        with opener.open(request, timeout=15) as response:
            return json.load(response)

    def _fetch_bytes(self, url: str) -> bytes:
        if not url:
            return b""
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Referer": "https://www.bilibili.com/",
                },
            )
            with self.build_opener().open(request, timeout=15) as response:
                return response.read()
        except Exception:
            return b""
