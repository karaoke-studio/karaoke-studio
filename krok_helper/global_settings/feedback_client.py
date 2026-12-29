"""Bounded, single-attempt requests to the Lin-K feedback relay."""

from __future__ import annotations

import json
import re
import unicodedata
from urllib.parse import urlsplit

from PyQt6.QtCore import QObject, QSettings, QThreadPool, pyqtSignal

from krok_helper.app_paths import get_settings_path
from krok_helper.network import requests_session_for_current_settings

FEEDBACK_URL = "https://feedback.lin-k.top"
PROJECTS = {"lin-k": "karaoke-studio", "sug": "StrangeUtaGame"}


def validate(fields: dict) -> str:
    if fields["project"] not in PROJECTS or fields["type"] not in ("bug", "feature"):
        return "invalid_fields"
    nickname = fields.get("publicNickname", "")
    if nickname:
        # Catch common accidental contact details before opening the browser.
        normalized = unicodedata.normalize("NFKC", nickname)
        if (re.search(r"[\x00-\x1f\x7f\u2028-\u202e\u2066-\u2069\ud800-\udfff]", nickname)
                or len(nickname.encode("utf-16-le")) // 2 > 32
                or re.fullmatch(r"\+?[0-9]{5,}", re.sub(r"[\s()-]", "", normalized))
                or re.search(r"\S+@\S+\.\S+", normalized)):
            return "invalid_nickname"
    limits = {"title": (3, 120), "description": (8, 6000), "logs": (0, 8000),
              "version": (0, 60), "platform": (0, 100), "attachmentUrl": (0, 1000)}
    for key, (minimum, maximum) in limits.items():
        text = fields[key]
        # Worker lengths are UTF-16 code units (including emoji).
        if not minimum <= len(text.encode("utf-16-le")) // 2 <= maximum:
            return "invalid_fields"
        if re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]", text):
            return "invalid_fields"
    link = fields["attachmentUrl"]
    if link:
        try:
            url = urlsplit(link)
            if (not link.startswith("https://") or not url.hostname or url.username is not None
                    or re.search(r"[\s<>\\]", link) or url.port == 0):
                return "invalid_link"
        except ValueError:
            return "invalid_link"
    return "" if fields["publicConsent"] is True else "consent_required"


def receipts() -> list[str]:
    store = QSettings(str(get_settings_path().with_name("feedback.ini")), QSettings.Format.IniFormat)
    return [key for key in str(store.value("recent", "")).split(",")
            if re.fullmatch(r"(lin-k|sug)/[1-9][0-9]{0,8}", key)][:10]


def save_receipts(keys: list[str]) -> bool:
    store = QSettings(str(get_settings_path().with_name("feedback.ini")), QSettings.Format.IniFormat)
    store.setValue("recent", ",".join(keys[:10]))
    store.sync()
    return store.status() == QSettings.Status.NoError


def relay_session():
    # Use the same network settings for verification tickets, files and feedback.
    # Do not let requests replace bearer authorization with credentials from .netrc.
    session, proxies = requests_session_for_current_settings()
    session.trust_env = False
    if proxies:
        session.proxies.update(proxies)
    return session


def _request(project: str, number: int, page: int, report: dict | None, *, upload_token="") -> dict:
    # No redirects or automatic retries. A timed-out write could have succeeded.
    if project not in PROJECTS or not 1 <= page <= 9999:
        raise ValueError
    with relay_session() as session:
        options = {"timeout": (6, 25), "allow_redirects": False}
        endpoint = FEEDBACK_URL + "/v1/feedback"
        if report is not None:
            headers = {"Content-Type": "application/json"}
            if upload_token:
                headers["Authorization"] = "Bearer " + upload_token
            response = session.post(endpoint, data=json.dumps(report, ensure_ascii=False).encode("utf-8"),
                                    headers=headers, **options)
        else:
            if not 1 <= number <= 999_999_999:
                raise ValueError
            response = session.get(f"{endpoint}/{project}/{number}?page={page}", **options)
        data = response.json()
        if response.status_code != (201 if report is not None else 200):
            if response.status_code >= 400 and isinstance(data.get("error"), str) and data["error"]:
                return {"error": data["error"]}
            raise ValueError
        if type(data["number"]) is not int or not 1 <= data["number"] <= 999_999_999:
            raise ValueError
        if report is None:
            if (data["number"] != number or data["state"] not in ("open", "closed")
                    or not isinstance(data["title"], str) or not isinstance(data["comments"], list)
                    or data.get("nextPage") not in (None, page + 1)):
                raise ValueError
            for reply in data["comments"]:
                if not all(isinstance(reply[field], str) for field in ("author", "body", "createdAt")):
                    raise ValueError
        return data


class FeedbackClient(QObject):
    finished = pyqtSignal(object)

    def request(self, project: str, number=0, page=1, *, report: dict | None = None, upload_token=""):
        def run():
            try:
                data = _request(project, number, page, report, upload_token=upload_token)
            except Exception:  # noqa: BLE001 - Always release the pending UI, even on proxy or decoding failures.
                # Never include report data, credentials, or upstream errors in logs.
                data = {"error": "submission_uncertain" if report is not None else "network"}
            try:
                self.finished.emit(data)
            except RuntimeError:
                pass  # The application exited during the request.

        QThreadPool.globalInstance().start(run)
