"""Receive one Turnstile response from the system browser on a temporary loopback port."""

from __future__ import annotations

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlencode

from PyQt6.QtCore import QObject, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices

from krok_helper.localization import sug_languages, tr

from .feedback_client import FEEDBACK_URL


def _return_page(nonce: str, proof: str) -> bytes:
    messages = {
        204: tr("Settings", "验证结果已返回 Lin-K。请关闭此页，在应用中查看提交结果。"),
        400: tr("Settings", "验证结果不完整，请返回 Lin-K 重新验证。"),
        403: tr("Settings", "Lin-K 未能确认验证来源，请返回应用，取消验证后重试。"),
        409: tr("Settings", "本次验证已处理，请回到 Lin-K 查看提交结果。"),
        0: tr("Settings", "无法连接到 Lin-K。请回到应用检查提交结果，避免重复提交。"),
    }
    # A fragment is not sent in HTTP requests. Remove it before handing off
    # the token via a same-origin POST, even if verification has been cancelled.
    html = """<!doctype html><meta charset="utf-8"><title>Lin-K Lyrics</title>
<style nonce="%%NONCE%%">body{font:17px/1.6 system-ui;text-align:center;margin:30vh auto;padding:1em;color-scheme:light dark}</style>
<strong>Lin-K Lyrics</strong><p></p>
<script nonce="%%NONCE%%">
const messages = %%MESSAGES%%;
const token = location.hash.slice(1);
history.replaceState(null, '', location.pathname);
async function deliver() {
  if (!token) return 400;
  const response = await fetch(location.pathname, {
    method:'POST', mode:'same-origin', credentials:'omit',
    headers:{'X-Lin-K-Callback':'%%PROOF%%'}, body:decodeURIComponent(token)
  });
  return response.status;
}
deliver().catch(() => 0).then(status => {
  document.querySelector('p').textContent = messages[status] || messages[0];
});
</script>"""
    html = html.replace("%%NONCE%%", nonce).replace("%%PROOF%%", proof)
    return html.replace("%%MESSAGES%%", json.dumps(messages).replace("<", "\\u003c")).encode()


class _Handler(BaseHTTPRequestHandler):
    timeout = 4

    def log_message(self, *_args):
        pass

    def _reply(self, status, body=b""):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Length", str(len(body)))
        nonce = self.server.nonce
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; "
                         f"connect-src 'self'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _matches(self):
        return self.headers.get("Host") == self.server.host and self.path == "/feedback/" + self.server.state

    def do_GET(self):
        if not self._matches():
            return self._reply(404)
        self._reply(200, self.server.page)

    def _from_return_page(self):
        # Only the local page receives this per-attempt proof. It never appears
        # in the verification URL or leaves the loopback interface.
        if self.headers.get("X-Lin-K-Callback") != self.server.proof:
            return False
        site = self.headers.get("Sec-Fetch-Site")
        if site not in (None, "same-origin"):
            return False
        expected = "http://" + self.server.host
        origin = self.headers.get("Origin")
        if origin == expected:
            return True
        # Some browser setups strip the port from Origin. Only accept this
        # specific case if the browser confirms the exact local document.
        return (origin == "http://127.0.0.1" and site == "same-origin"
                and self.headers.get("Referer") == expected + self.path)

    def do_POST(self):
        if not self._matches() or not self._from_return_page():
            return self._reply(403)
        length = self.headers.get("Content-Length", "")
        if not (length.isascii() and length.isdecimal() and len(length) <= 4 and 0 < int(length) <= 2048):
            return self._reply(400)
        body = self.rfile.read(int(length))
        if len(body) != int(length) or not body.isascii() or any(c < 33 or c > 126 for c in body):
            return self._reply(400)
        with self.server.lock:
            if self.server.used:
                return self._reply(409)
            self.server.used = True
        self.server.received.emit(self.server.state, body.decode("ascii"))
        self._reply(204)


class _LoopbackServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, received):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.state = secrets.token_hex(24)
        self.nonce = secrets.token_hex(16)
        self.proof = secrets.token_hex(24)
        self.page = _return_page(self.nonce, self.proof)
        self.lock = threading.Lock()
        self.used = False
        self.received = received


class Verification(QObject):
    verified = pyqtSignal(str)
    failed = pyqtSignal(str)
    _received = pyqtSignal(str, str)

    def __init__(self, parent):
        super().__init__(parent)
        self._server = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._timeout)
        self._received.connect(self._accept)

    def start(self) -> None:
        self.cancel()
        try:
            server = _LoopbackServer(self._received)
        except OSError:
            self.failed.emit("callback_failed")
            return
        self._server = server
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self._timer.start(300_000)
        fragment = urlencode({"port": server.server_port, "state": server.state,
                              "lang": sug_languages.effective_code.split("_")[0]})
        if not QDesktopServices.openUrl(QUrl(FEEDBACK_URL + "/verify#" + fragment)):
            self.cancel()
            self.failed.emit("browser_failed")

    def _accept(self, state: str, token: str) -> None:
        if self._server is not None and state == self._server.state:
            self.cancel()
            self.verified.emit(token)

    def _timeout(self) -> None:
        self.cancel()
        self.failed.emit("timeout")

    def cancel(self) -> None:
        self._timer.stop()
        if self._server is not None:
            server, self._server = self._server, None
            server.shutdown()
            server.server_close()
