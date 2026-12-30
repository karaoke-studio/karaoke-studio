"""Step 7's own Bilibili account, kept apart from the one step 1 downloads with.

Step 7 signs in with a QR code of its own and stores the cookies in a file of its own,
so signing in or out at step 1 leaves the submission account alone. The user can still
pick step 1's account instead (``ACCOUNT_SOURCE_DOWNLOAD`` in the preferences).
"""

from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QPixmap
from PyQt6.QtWidgets import QLabel, QWidget
from qfluentwidgets import BodyLabel, PushButton

from krok_helper.config import APP_NAME
from krok_helper.qfluent_compat import ModelessDialog, dialog_actions, dialog_layout
from krok_helper.video_download.bilibili_auth import BilibiliQrLoginService, QrLoginStatus, QrLoginTicket
from krok_helper.video_download.cookie_manager import CookieManager

from .widgets import _t, caption, palette, themed

QR_SIZE = 220
QR_EXPIRED = 86038
QR_SCANNED = 86090
QR_WAITING = 86101


def publish_cookie_path() -> Path:
    """Next to step 1's cookie folder, in a folder of step 7's own."""

    appdata = os.getenv("APPDATA")
    if os.name == "nt" and appdata:
        return Path(appdata) / APP_NAME / "bilibili_publish" / "bilibili_cookies.txt"
    return Path.home() / ".config" / APP_NAME.lower().replace(" ", "-") / "bilibili_publish" / "bilibili_cookies.txt"


def publish_cookie_manager() -> CookieManager:
    return CookieManager(str(publish_cookie_path()))


class _QrLabel(QLabel):
    """The QR code; a click opens the login page in the browser instead."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(QR_SIZE, QR_SIZE)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.login_url = ""
        themed(self, self._qss)

    def _qss(self) -> str:
        p = palette()
        # Only a scannable code needs a white quiet zone.
        background = p.input_bg if self.pixmap().isNull() else "#FFFFFF"
        return (
            f"QLabel {{ background: {background}; border: 1px solid {p.card_border}; border-radius: 14px;"
            f" color: {p.text_secondary}; padding: 10px; }}"
        )

    def show_ticket(self, ticket: QrLoginTicket) -> None:
        self.login_url = ticket.login_url
        pixmap = QPixmap()
        if ticket.image_bytes and pixmap.loadFromData(ticket.image_bytes):
            self.setPixmap(pixmap.scaled(QR_SIZE - 24, QR_SIZE - 24, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation))
        else:
            self.setText(_t("二维码生成失败，点击在浏览器中打开"))
        self.setStyleSheet(self._qss())
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def clear_ticket(self, message: str = "") -> None:
        self.login_url = ""
        self.setText(message)
        self.setStyleSheet(self._qss())
        self.unsetCursor()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.login_url:
            QDesktopServices.openUrl(QUrl(self.login_url))
            event.accept()
            return
        super().mouseReleaseEvent(event)


class PublishLoginDialog(ModelessDialog):
    """Sign step 7 in with a QR code; ``exec()`` is true once the cookies are saved."""

    def __init__(self, parent: QWidget, cookie_manager: CookieManager) -> None:
        super().__init__(parent.window())
        self.setWindowTitle(_t("登录投稿账号"))
        self._cookie_manager = cookie_manager
        self._worker = None

        root = dialog_layout(self, heading=True)
        root.addWidget(caption("用哔哩哔哩 App 扫码登录。这个账号只用于投稿，第 1 步下载视频用的账号不受影响。", self))
        self.qr_label = _QrLabel(self)
        root.addWidget(self.qr_label, 0, Qt.AlignmentFlag.AlignHCenter)
        self.status_label = BodyLabel(self)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)
        self.refresh_button = PushButton(_t("刷新二维码"), self)
        self.refresh_button.clicked.connect(self._start)
        self.cancel_button = PushButton(_t("取消"), self)
        self.cancel_button.clicked.connect(self.reject)
        root.addLayout(dialog_actions(self.refresh_button, self.cancel_button))
        self.setMinimumWidth(380)
        self._start()

    def _start(self) -> None:
        from krok_helper.video_download.video_download_page import BilibiliQrLoginWorker

        self._stop()
        self.qr_label.clear_ticket(_t("正在生成二维码…"))
        self.status_label.setText("")
        self._worker = BilibiliQrLoginWorker(self._cookie_manager, self)
        self._worker.resultReady.connect(self._on_result, Qt.ConnectionType.QueuedConnection)
        self._worker.start()

    def _stop(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.stop()
            worker.deleteLater()

    def _on_result(self, result: object) -> None:
        # Results queued by a round that was refreshed or closed must not sign anyone in.
        if self._worker is None or self.sender() is not self._worker:
            return
        if isinstance(result, QrLoginTicket):
            self.qr_label.show_ticket(result)
            self.status_label.setText(_t("请使用哔哩哔哩 App 扫码"))
        elif isinstance(result, QrLoginStatus):
            self._show_status(result)
        elif isinstance(result, BilibiliQrLoginService):
            try:
                result.save_login_cookies()
            except OSError as exc:
                self.status_label.setText(_t("保存登录信息失败：{message}", message=str(exc)))
            else:
                self._stop()
                self.accept()
        elif isinstance(result, str):
            self.qr_label.clear_ticket(_t("二维码加载失败，请刷新二维码"))
            self.status_label.setText(result)
        elif result is None:
            self._stop()

    def _show_status(self, status: QrLoginStatus) -> None:
        if status.code == QR_SCANNED:
            self.status_label.setText(_t("已扫码，请在手机上确认登录"))
        elif status.code == QR_EXPIRED:
            self.qr_label.clear_ticket(_t("二维码已过期，请刷新二维码"))
            self.status_label.setText("")
        elif status.code == QR_WAITING:
            self.status_label.setText(_t("请使用哔哩哔哩 App 扫码"))
        elif status.message:
            self.status_label.setText(status.message)

    def done(self, result: int) -> None:
        self._stop()
        super().done(result)
