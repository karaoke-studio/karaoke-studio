"""Isolated WebEngine login window shared by the application and smoke probe."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="YouTube 网页登录")
    parser.add_argument("--mode", choices=("default", "firefox"), default="default")
    parser.add_argument("--smoke", action="store_true", help="只验证窗口和 Cookie 管道，不联网、不登录")
    parser.add_argument("--request", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    from PyQt6.QtCore import QFileSystemWatcher, Qt, QUrl, QThread, QTimer, pyqtSignal
    from PyQt6.QtWidgets import QApplication, QVBoxLayout, QHBoxLayout
    from qfluentwidgets import BodyLabel, CaptionLabel, PrimaryPushButton, PushButton
    # WebEngine and its proxy/OpenGL setup stay entirely in this child process.
    from PyQt6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtNetwork import QNetworkProxy, QNetworkCookie
    from krok_helper.localization import apply_language, bind_text, refresh_bound_text, tr
    from krok_helper.settings import get_settings_path
    from krok_helper.network import load_current_app_settings, proxy_url_for_app_settings
    from krok_helper.qfluent_compat import ModelessDialog
    from krok_helper.ui_kit import workbench_ui_fonts
    from krok_helper.theme_workbench import (
        apply_settings_theme, install_shell_palette, style_description, style_primary_button,
    )
    from krok_helper.video_download.cookie_manager import CookieManager
    from krok_helper.video_download.youtube_web_login import WebViewCookieSnapshot, verify_and_import

    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv[:1])
    settings = load_current_app_settings()
    language = apply_language(settings.ui_language)
    apply_settings_theme(settings)
    install_shell_palette()
    ui_fonts = workbench_ui_fonts()
    ui_fonts.set_family(settings.ui_font_family)
    manager = CookieManager(app_settings=settings)
    proxy_url = proxy_url_for_app_settings(settings)
    managed = args.request is not None
    if managed:
        import json
        request = json.loads(args.request.read_text(encoding="utf-8"))
        proxy_url = request["proxy"]
        output_path = args.request.parent / "cookies.txt"
        manager.resolved_cookie_path = lambda _platform: output_path
    if proxy_url:
        url = QUrl(proxy_url)
        if url.scheme() not in {"http", "socks5", "socks5h"}:
            print(tr("Download", "当前代理协议不适用于登录窗口，请在客户端设置 HTTP 或 SOCKS5 代理。"))
            return 2
        proxy_type = QNetworkProxy.ProxyType.HttpProxy if url.scheme() == "http" else QNetworkProxy.ProxyType.Socks5Proxy
        QNetworkProxy.setApplicationProxy(QNetworkProxy(
            proxy_type, url.host(), url.port(8080 if url.scheme() == "http" else 1080),
            url.userName(), url.password(),
        ))
    else:
        QNetworkProxy.setApplicationProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))

    class QuietPage(QWebEnginePage):
        def javaScriptConsoleMessage(self, level, message, line, source):
            # Website console output can contain URLs/account details.
            pass

    class VerifyWorker(QThread):
        result = pyqtSignal(bool, str)

        def __init__(self, jar, parent):
            super().__init__(parent)
            self.jar = jar

        def run(self):
            try:
                verify_and_import(self.jar, manager, proxy=proxy_url)
            except Exception:
                self.result.emit(False, "验证失败，原有 Cookie 未替换。请确认网页已登录、代理可用；也可关闭窗口后尝试另一模式。")
            else:
                self.result.emit(True, "账号验证通过，正在返回客户端。")

    class LoginDialog(ModelessDialog):
        def __init__(self):
            super().__init__()
            title = "YouTube 登录 · Firefox 兼容模式" if args.mode == "firefox" else "YouTube 登录 · 默认模式"
            bind_text(self.setWindowTitle, "Download", title)
            self.resize(1050, 800)
            self.cookies = WebViewCookieSnapshot()
            self.worker = None
            self.verified = False
            layout = QVBoxLayout(self)
            layout.setContentsMargins(20, 16, 20, 16)
            layout.setSpacing(10)
            hint = BodyLabel(self)
            bind_text(hint.setText, "Download", "请在网页中手动登录并完成验证，再点击「完成登录」。每次启动使用全新会话。")
            hint.setWordWrap(True)
            layout.addWidget(hint)
            self.address = CaptionLabel(self)
            style_description(self.address)
            self.address.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self.address)
            # Off-the-record profile: no password/cache/session persistence on disk.
            self.profile = QWebEngineProfile(self)
            if args.mode == "firefox":
                platform = "Macintosh; Intel Mac OS X 10.15" if sys.platform == "darwin" else (
                    "Windows NT 10.0; Win64; x64" if sys.platform == "win32" else "X11; Linux x86_64")
                self.profile.setHttpUserAgent(f"Mozilla/5.0 ({platform}; rv:140.0) Gecko/20100101 Firefox/140.0")
            self.view = QWebEngineView(self)
            self.page = QuietPage(self.profile, self.view)
            self.view.setPage(self.page)
            self.view.urlChanged.connect(lambda u: bind_text(
                self.address.setText, "Download", "当前站点：{site}", site=f"{u.scheme()}://{u.host()}",
            ))
            self.view.loadFinished.connect(self.loaded)
            store = self.profile.cookieStore()
            store.cookieAdded.connect(self.cookie_added)
            store.cookieRemoved.connect(self.cookies.removed)
            layout.addWidget(self.view, 1)
            self.status = BodyLabel(self)
            bind_text(self.status.setText, "Download", "等待网页登录。")
            self.status.setWordWrap(True)
            self.status.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self.status)
            row = QHBoxLayout()
            back = PushButton("返回")
            back.clicked.connect(self.view.back)
            reload_button = PushButton("重新加载")
            reload_button.clicked.connect(self.view.reload)
            self.verify_button = PrimaryPushButton("完成登录")
            style_primary_button(self.verify_button)
            self.verify_button.clicked.connect(self.verify)
            close = PushButton("关闭")
            close.clicked.connect(self.close)
            for button in (back, reload_button, self.verify_button, close):
                bind_text(button.setText, "Download", button.text())
                if button is self.verify_button:
                    row.addStretch(1)
                row.addWidget(button)
            layout.addLayout(row)
            if args.smoke:
                self.view.setHtml("<h1>本地登录窗口检查</h1>", QUrl("https://www.youtube.com/"))
                cookie = QNetworkCookie(b"probe", b"local-only")
                cookie.setDomain(".youtube.com")
                cookie.setPath("/")
                store.setCookie(cookie)
                # Exercise delayed reads after native signal arguments expire,
                # including repeated cookie updates while the window is idle.
                self.smoke_updates = 0
                self.smoke_timer = QTimer(self)
                self.smoke_timer.timeout.connect(self.smoke_update)
                self.smoke_timer.start(100)
                QTimer.singleShot(15000, self.smoke_verify)
                QTimer.singleShot(25000, lambda: app.exit(2))
            else:
                self.view.load(QUrl("https://www.youtube.com/"))

        def cookie_added(self, cookie):
            self.cookies.added(cookie)

        def smoke_update(self):
            self.smoke_updates += 1
            cookie = QNetworkCookie(b"rotating", str(self.smoke_updates).encode("ascii"))
            cookie.setDomain(".youtube.com")
            cookie.setPath("/")
            self.profile.cookieStore().setCookie(cookie)

        def smoke_verify(self):
            self.smoke_timer.stop()
            jar = self.cookies.to_jar()
            assert {c.name for c in jar} == {"probe", "rotating"}
            assert self.smoke_updates >= 50
            # Actually click the production callback, including its QThread.
            # Synthetic guest cookies must be rejected without network access.
            self.verify_button.click()
            self.worker.result.connect(self.smoke_result)
            self.worker.finished.connect(self.close)

        def smoke_result(self, ok, message):
            assert not ok
            print("PASS: 15 秒 Cookie 更新、延迟点击验证、工作线程失败处理（未联网）")

        def loaded(self, ok):
            if not ok:
                bind_text(self.status.setText, "Download", "网页加载失败，请检查客户端代理设置后重新打开登录窗口。")

        def verify(self):
            if self.worker is not None and self.worker.isRunning():
                return
            jar = self.cookies.to_jar()
            self.verify_button.setEnabled(False)
            bind_text(self.status.setText, "Download", "正在验证账号，仅请求稍后观看列表信息，不下载视频…")
            self.worker = VerifyWorker(jar, self)
            self.worker.result.connect(self.verification_result)
            self.worker.finished.connect(self.verification_finished)
            self.worker.start()

        def verification_result(self, ok, message):
            self.verified = ok
            bind_text(self.status.setText, "Download", message)

        def verification_finished(self):
            self.verify_button.setEnabled(True)
            if self.verified:
                self.close()

        def closeEvent(self, event):
            if self.worker is not None and self.worker.isRunning():
                bind_text(self.status.setText, "Download", "正在验证，请等待结果后关闭。")
                event.ignore()
                return
            super().closeEvent(event)

    dialog = LoginDialog()
    # settings.json is replaced atomically by the host. Watching its directory
    # keeps the dialog in sync while preserving the active Chromium session.
    def sync_appearance():
        nonlocal language, settings
        latest = load_current_app_settings()
        if latest.ui_language != language:
            language = apply_language(latest.ui_language)
            refresh_bound_text(dialog)
        if (latest.ui_theme, latest.ui_accent) != (settings.ui_theme, settings.ui_accent):
            apply_settings_theme(latest)
            style_description(dialog.address)
            style_primary_button(dialog.verify_button)
        ui_fonts.set_family(latest.ui_font_family)
        settings = latest

    watcher = QFileSystemWatcher([str(get_settings_path().parent)], dialog)
    watcher.directoryChanged.connect(sync_appearance)
    sync_appearance()
    dialog.show()
    result = app.exec()
    # Chromium pages must be destroyed before their profile.
    from PyQt6 import sip
    sip.delete(dialog.view)
    sip.delete(dialog.profile)
    if args.smoke:
        return result
    if dialog.verified:
        if not managed:
            # Standalone probe remains useful and shares the production window.
            path = manager.resolved_cookie_path("YouTube")
            manager.import_youtube_cookie_file(path, verified=True)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
