from __future__ import annotations

import json
import re
from http.client import HTTPConnection
from urllib.parse import parse_qs, urlsplit

import pytest
from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QTextCursor
from qfluentwidgets import CheckBox, LineEdit, PlainTextEdit

from krok_helper import localization
from krok_helper.config import APP_VERSION
from krok_helper.global_settings import feedback_client as client
from krok_helper.global_settings.feedback_dialog import FeedbackDialog


@pytest.fixture
def dialog(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(client, "get_settings_path", lambda: tmp_path / "settings.json")
    widget = FeedbackDialog()
    qtbot.addWidget(widget)
    widget.show()
    yield widget
    widget.verification.cancel()


def _fill(d):
    d.title.setText("更新后的问题")
    d.description.setPlainText("打开工程后遇到了问题。")
    d.contact.setText("凛 K 🎵")
    d.consent.setChecked(True)


def test_feedback_guidance_tracks_type_without_editing_draft(dialog, tmp_path):
    d = dialog
    zone = d.attachments.zone
    assert d.writing_guide.isHidden()
    assert d.description.placeholderText().count("\n") == 2
    assert "诊断包" in d.description.placeholderText() and "原文" not in d.description.placeholderText()
    assert all(part in zone.suggestion.text() for part in ("全局设置 → 关于", "生成诊断包", "ZIP", "录屏"))
    assert "公开" in d.logs.placeholderText() and "私有附件" in d.logs.placeholderText()
    assert not any(d._fields()[key] for key in ("title", "description", "logs"))
    bug_title = d.title.placeholderText()
    _fill(d)
    assert d.writing_guide.isVisible() and "出现频率" in d.writing_guide.text()
    sample = tmp_path / "demo.zip"
    sample.write_bytes(b"PK\x03\x04sample01234")
    d.attachments.add_files([sample])
    d.attachment_consent.setChecked(True)
    d.markdown.toggle.click()
    before = d._fields()
    d.kind.setCurrentIndex(d.kind.findData("feature"))
    assert d.title.placeholderText() != bug_title
    assert "打轴" in d.description.placeholderText() and "标记" in d.description.placeholderText()
    assert "怎样更方便" in d.writing_guide.text()
    assert "草图" in zone.suggestion.text()
    assert zone.browse.accessibleDescription() == zone.suggestion.text()
    assert d._fields() == {**before, "type": "feature"}
    assert d.markdown.preview.toPlainText() == before["description"]
    assert d.attachment_consent.isChecked() and d.attachments.files[0].path == sample
    d.markdown.toggle.click()
    d.description.clear()
    assert d.writing_guide.isHidden()
    d.kind.setCurrentIndex(d.kind.findData("bug"))
    assert d.title.placeholderText() == bug_title and "ZIP" in zone.suggestion.text()


def test_native_form_retranslates_preserving_values(dialog, monkeypatch, qtbot):
    d = dialog
    assert isinstance(d.title, LineEdit)
    assert isinstance(d.description, PlainTextEdit)
    assert isinstance(d.consent, CheckBox)
    assert d.project.currentData() == "lin-k" and d.kind.currentData() == "bug"
    assert d.submit.isVisible() and d.search.isHidden()
    _fill(d)
    d.project.setCurrentIndex(1)
    d.kind.setCurrentIndex(1)
    hints = (d.title.placeholderText, d.description.placeholderText, d.writing_guide.text,
             d.attachments.zone.suggestion.text, d.logs.placeholderText, d.contact.placeholderText,
             d.contact.accessibleName, d.contact.toolTip, d.contact.accessibleDescription, d.consent.text)
    sources = [hint() for hint in hints]
    d.expand.click()
    d.platform.setText("我的系统")
    d.fill.click()
    assert APP_VERSION in d.version.text()
    assert d.platform.text() == "我的系统"
    assert not d.logs.toPlainText()
    d.resize(600, 520)
    for lang in ("en_US", "ja_JP", "zh_CN"):
        catalog = None if lang == "zh_CN" else localization.load_catalog(lang)
        monkeypatch.setattr(localization, "_catalog", catalog)
        d.retranslate_ui()
        qtbot.wait(30)
        assert d.kind.currentText() == localization.tr("Settings", "功能建议")
        assert d.kind.currentData() == "feature" and d.project.currentData() == "sug"
        for hint, source in zip(hints, sources):
            assert hint() == localization.tr("Settings", source)
            if catalog is not None:
                assert hint() != source
        assert d.description.accessibleDescription() == d.writing_guide.text()
        assert d.writing_guide.height() >= d.writing_guide.heightForWidth(d.writing_guide.width())
        assert d.title.text() == "更新后的问题"
        assert d.contact.text() == "凛 K 🎵"
        assert d.description.toPlainText() == "打开工程后遇到了问题。"
        assert d.consent.isChecked()
        assert d.platform.text() == "我的系统"
        assert not d.extra.isHidden()
        assert d.consent.width() >= d.consent.sizeHint().width()
        assert d.fill.geometry().right() < d.editor.widget().width()
        assert d.fill.text() == localization.tr("Settings", "填入版本和系统")
    d.tabs.setCurrentItem("status")
    assert d.number.text() == "" and d.history.isHidden()
    d.tabs.setCurrentItem("write")
    assert d.title.text() == "更新后的问题"


@pytest.mark.parametrize("contact", ["12345678", "someone+test@example.test", "自填昵称", "+86 131-0000-0000"])
def test_public_contact_requires_fresh_consent_and_clears_on_success(dialog, monkeypatch, tmp_path, contact):
    d = dialog
    assert "必填" in d.contact.accessibleName() and "会公开" in d.contact.accessibleName()
    assert "QQ 群昵称" in d.contact.placeholderText()
    assert "联系方式" in d.consent.text() and "任何人" in d.consent.text()
    _fill(d)
    sent = []
    monkeypatch.setattr(d.verification, "start", lambda: d.verification.verified.emit("token"))
    monkeypatch.setattr(d.client, "request", lambda *a, **kw: sent.append(kw))
    d.contact.clear()
    assert not d.consent.isChecked()
    d.consent.setChecked(True)
    d.submit.click()
    assert "请填写联系方式" in d.notice.text() and not sent
    d.contact.setText(f"  {contact}  ")
    assert not d.consent.isChecked()
    d.submit.click()
    assert not sent
    d.consent.setChecked(True)
    d.submit.click()
    assert sent[0]["report"]["publicContact"] == contact
    assert not d.contact.isEnabled()
    d.client.finished.emit({"error": "network"})
    assert d.contact.text().strip() == contact
    d.submit.click()
    d.client.finished.emit({"number": 27})
    assert not d.contact.text() and not d.consent.isChecked()
    assert contact.encode() not in (tmp_path / "feedback.ini").read_bytes()
    assert client.receipts() == ["lin-k/27"]


@pytest.mark.parametrize(("key", "value"), [
    ("title", "字"), ("logs", "x" * 8001), ("description", "😀" * 3001),
    ("description", "-----BEGIN RSA PRIVATE KEY-----"),
    ("attachmentUrl", "https://user:pass@files.example/demo"),
    ("attachmentUrl", "file:///tmp/video.mp4"), ("publicConsent", False),
    ("publicContact", "昵称\n换行"), ("publicContact", "😀" * 128),
    ("publicContact", ""), ("publicContact", "　 "), ("publicContact", "\u200b"),
    ("publicContact", "token=private"), ("publicContact", "-----BEGIN RSA PRIVATE KEY-----"),
])
def test_invalid_input_never_opens_browser(dialog, key, value, monkeypatch):
    _fill(dialog)
    fields = {**dialog._fields(), key: value}
    monkeypatch.setattr(dialog, "_fields", lambda: fields)
    monkeypatch.setattr(dialog.verification, "start", lambda: pytest.fail("unexpected verification"))
    dialog.submit.click()
    assert dialog.notice.isVisible()
    assert dialog.submit.isEnabled()


def _return_headers(parsed):
    host = f"127.0.0.1:{parsed['port'][0]}"
    path = "/feedback/" + parsed["state"][0]
    conn = HTTPConnection(host, timeout=3)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        assert response.status == 200
        page = response.read().decode()
        proof = re.search(r"'X-Lin-K-Callback':'([0-9a-f]+)'", page).group(1)
        assert proof not in path and "%%" not in page
        return {"Origin": "http://" + host, "X-Lin-K-Callback": proof}
    finally:
        conn.close()


def _callback(parsed, token, headers, *, path=None):
    host = f"127.0.0.1:{parsed['port'][0]}"
    conn = HTTPConnection(host, timeout=3)
    try:
        conn.request("POST", path or "/feedback/" + parsed["state"][0], body=token, headers=headers)
        response = conn.getresponse()
        response.read()
        return response.status
    finally:
        conn.close()


@pytest.mark.parametrize(("project", "kind"), [("lin-k", "bug"), ("sug", "feature")])
def test_once_only_loopback_native_submit_and_status(dialog, project, kind, monkeypatch, qtbot, tmp_path):
    urls, requests = [], []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda u: urls.append(u.toString()) or True)
    monkeypatch.setattr(dialog.client, "request", lambda *a, **kw: requests.append((a, kw)))
    _fill(dialog)
    dialog.project.setCurrentIndex(dialog.project.findData(project))
    dialog.kind.setCurrentIndex(dialog.kind.findData(kind))
    dialog.link.setText("https://files.example/recording.mp4")
    dialog.logs.setPlainText("private test input")
    dialog.submit.click()
    dialog.submit.click()
    assert len(urls) == 1 and not requests
    url = urlsplit(urls[0])
    assert url.scheme == "https" and url.netloc == "feedback.lin-k.top" and url.path == "/verify"
    assert not url.query
    params = parse_qs(url.fragment)
    assert set(params) == {"state", "port", "lang"}
    assert "private" not in urls[0] and "files.example" not in urls[0]
    headers = _return_headers(params)
    assert headers["X-Lin-K-Callback"] not in urls[0]
    assert _callback(params, "wrong", {**headers, "Origin": "https://other.example"}) == 403
    assert _callback(params, "wrong", {"Origin": headers["Origin"]}) == 403
    assert _callback(params, "wrong", headers, path="/feedback/other") == 403
    assert _callback(params, "bad token", headers) == 400
    assert _callback(params, "x" * 2049, headers) == 400
    assert _callback(params, "native-token", headers) == 204
    assert _callback(params, "native-token", headers) == 409
    qtbot.waitUntil(lambda: bool(requests))
    assert len(requests) == 1
    report = requests[0][1]["report"]
    assert report == {**dialog._fields(), "turnstileToken": "native-token"}
    assert (report["project"], report["type"]) == (project, kind)
    dialog.client.finished.emit({"number": 23})
    assert requests[-1] == ((project, 23, 1), {})
    assert dialog.stack.currentIndex() == 1
    assert dialog.number.text() == "23" and not dialog.title.text()
    assert not dialog.consent.isChecked() and not dialog.logs.toPlainText()
    assert client.receipts() == [f"{project}/23"]
    stored = (tmp_path / "feedback.ini").read_bytes()
    assert b"native-token" not in stored and b"private" not in stored
    dialog.client.finished.emit({"error": "network"})
    assert "提交成功" in dialog.notice.text() and "#23" in dialog.notice.text()
    dialog.github.click()
    assert urls[-1] == f"https://github.com/karaoke-studio/{client.PROJECTS[project]}/issues/23"
    dialog._clear_history()
    assert not client.receipts()


def test_portless_origin_requires_proof_and_exact_same_origin_document(dialog, monkeypatch, qtbot):
    urls, sent = [], []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: urls.append(url.toString()) or True)
    monkeypatch.setattr(dialog.client, "request", lambda *a, **kw: sent.append(kw["report"]))
    _fill(dialog)
    dialog.submit.click()
    params = parse_qs(urlsplit(urls[0]).fragment)
    headers = _return_headers(params)
    referer = headers["Origin"] + "/feedback/" + params["state"][0]
    headers.update({"Origin": "http://127.0.0.1", "Sec-Fetch-Site": "same-origin", "Referer": referer})
    for wrong in (
        {"Sec-Fetch-Site": "same-site"}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": ""},
        {"Origin": "http://127.0.0.1:1"}, {"Origin": "null"}, {"X-Lin-K-Callback": "stale"},
        {"Referer": referer + "other"}, {"Referer": ""},
    ):
        assert _callback(params, "ignored", {**headers, **wrong}) == 403
    assert not sent
    assert _callback(params, "accepted", headers) == 204
    qtbot.waitUntil(lambda: bool(sent))
    assert [report["turnstileToken"] for report in sent] == ["accepted"]


@pytest.mark.parametrize("action", ["cancel", "close", "timeout", "browser_error"])
def test_cancelled_verification_keeps_draft_and_ignores_late_response(dialog, action, monkeypatch):
    urls = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda u: urls.append(u.toString()) or action != "browser_error")
    monkeypatch.setattr(dialog.client, "request", lambda *a, **kw: pytest.fail("unexpected submission"))
    _fill(dialog)
    dialog.submit.click()
    if action == "close":
        dialog.close()
    elif action == "cancel":
        dialog.cancel.click()
    elif action == "timeout":
        dialog.verification._timer.timeout.emit()
    old_state = parse_qs(urlsplit(urls[0]).fragment)["state"][0]
    assert dialog.verification._server is None
    dialog.verification._received.emit(old_state, "late-token")
    assert dialog._pending is None
    assert dialog.submit.isEnabled()
    assert dialog.title.text() == "更新后的问题"


def test_no_retry_after_ambiguous_write(dialog, monkeypatch):
    _fill(dialog)
    calls = []
    monkeypatch.setattr(dialog.verification, "start", lambda: dialog.verification.verified.emit("token"))
    monkeypatch.setattr(dialog.client, "request", lambda *a, **kw: calls.append(kw))
    dialog.submit.click()
    dialog.client.finished.emit({"error": "submission_uncertain"})
    assert len(calls) == 1
    assert "避免重复提交" in dialog.notice.text()
    assert dialog.title.text() and not client.receipts()


def test_native_lookup_pages_and_untrusted_text(dialog, monkeypatch):
    client.save_receipts(["sug/23", "lin-k/31"])
    dialog._refresh_receipts()
    calls = []
    monkeypatch.setattr(dialog.client, "request", lambda *a: calls.append(a))
    dialog.tabs.setCurrentItem("status")
    dialog.recent.activated.emit(0)
    assert calls == [("sug", 23, 1)]
    data = {"number": 23, "title": "<img src=x>", "state": "open",
            "comments": [{"body": "<script>foo()</script>", "author": "author", "maintainer": True,
                          "createdAt": "2026-12-29T03:04:05Z"}], "nextPage": 2}
    dialog.client.finished.emit(data)
    assert dialog.subject.textFormat() == Qt.TextFormat.PlainText
    assert "<img" in dialog.subject.text()
    assert "<script>foo()</script>" in dialog.replies.toPlainText()
    assert dialog.more.isVisible()
    dialog.more.click()
    assert calls[-1] == ("sug", 23, 2)
    dialog.client.finished.emit({**data, "state": "closed", "nextPage": None})
    assert dialog.more.isHidden() and "已关闭" in dialog.subject.text()
    assert dialog.replies.toPlainText().count("<script>") == 2
    dialog.number.setText("24")
    assert dialog.replies.isHidden() and dialog.github.isHidden()


def test_native_markdown_undo_preview_and_language_changes(dialog, qtbot, monkeypatch, tmp_path):
    md = dialog.markdown
    edit = dialog.description
    _fill(dialog)
    sample = tmp_path / "demo.zip"
    sample.write_bytes(b"PK\x03\x04sample01234")
    dialog.attachments.add_files([sample])
    dialog.attachment_consent.setChecked(True)
    edit.setPlainText("😀 Lin-K demo")
    cursor = edit.textCursor()
    cursor.setPosition(3)
    cursor.setPosition(8, QTextCursor.MoveMode.KeepAnchor)
    edit.setTextCursor(cursor)
    md.buttons["bold"].click()
    assert edit.toPlainText() == "😀 **Lin-K** demo"
    assert edit.textCursor().selectedText() == "Lin-K"
    edit.undo()
    assert edit.toPlainText() == "😀 Lin-K demo"
    edit.redo()
    assert edit.toPlainText() == "😀 **Lin-K** demo"
    edit.setTextCursor(edit.document().find("Lin-K"))
    md.toggle.click()
    assert md.preview.isVisible()
    assert md.preview.toPlainText() == "😀 Lin-K demo"
    assert md.preview.document().find("Lin-K").charFormat().fontWeight() >= 600
    assert dialog._fields()["description"] == "😀 **Lin-K** demo"
    dialog.resize(600, 500)
    for lang in ("en_US", "ja_JP", "zh_CN"):
        monkeypatch.setattr(localization, "_catalog", localization.load_catalog(lang) if lang != "zh_CN" else None)
        dialog.retranslate_ui()
        qtbot.wait(30)
        assert md.toggle.text() == localization.tr("Settings", "编辑")
        assert md.buttons["link"].accessibleName() == localization.tr("Settings", "插入链接")
        assert md.toggle.geometry().right() < md.width()
        assert dialog.attachment_consent.isChecked() and dialog.attachments.files
        assert not md.buttons["bold"].isEnabled() and md.preview.isVisible()
    md.toggle.click()
    assert edit.textCursor().selectedText() == "Lin-K"
    md.buttons["bold"].click()
    assert edit.toPlainText() == "😀 Lin-K demo"
    edit.setPlainText("x" * 5999)
    md.buttons["italic"].click()
    assert len(edit.toPlainText()) == 5999
    assert "6000" in dialog.notice.text()


@pytest.mark.parametrize(("action", "expected"), [
    ("heading", "### step"), ("quote", "> step"), ("bullet", "- step"),
    ("task", "- [ ] step"), ("ordered", "1. step"), ("strike", "~~step~~"),
    ("inlineCode", "`step`"), ("fence", "```\nstep\n```"), ("link", "[step](https://)"),
])
def test_native_markdown_tools(dialog, action, expected):
    dialog.description.setPlainText("step")
    dialog.description.selectAll()
    dialog.markdown.buttons[action].click()
    assert dialog.description.toPlainText() == expected


def test_native_markdown_never_loads_html_images_or_unsafe_urls(dialog, monkeypatch):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)
    source = ("### Heading\n\n**bold** ＠name @user\n\n"
              "![local](file:///sensitive.png) ![photo](https://example.org/photo.png) "
              "<script>test</script> [bad](javascript:alert) [safe](https://docs.example.org/demo)\n\n"
              "api_key=private")
    dialog.description.setPlainText(source)
    dialog.markdown.toggle.click()
    preview = dialog.markdown.preview
    html = preview.toHtml()
    assert "<h3" in html and "<img" not in html and "javascript:" not in html
    assert "photo" in preview.toPlainText() and "<script>test</script>" in preview.toPlainText()
    assert "private" not in preview.toPlainText() and "＠user" in preview.toPlainText()
    assert "docs.example.org" in preview.toPlainText()
    assert not opened
    for url in ("file:///tmp/demo", "http://example.org", "javascript:alert", "https://127.0.0.1",
                "https://user:pass@example.org/a", "https://docs.example.org/?token=secret"):
        preview.anchorClicked.emit(QUrl(url))
    assert not opened
    preview.anchorClicked.emit(QUrl("https://docs.example.org/demo"))
    assert opened == ["https://docs.example.org/demo"]
    assert dialog.description.toPlainText() == source
    dialog.replies.show_replies([("Author", "```\n**code**"), ("Other", "**done**\n\n![private](file:///test)")])
    assert "**code**" in dialog.replies.toPlainText()
    assert "<img" not in dialog.replies.toHtml()
    assert dialog.replies.document().find("done").charFormat().fontWeight() >= 600


def test_request_encoding_and_redirects(monkeypatch):
    import requests

    calls = []
    session = requests.Session()
    monkeypatch.setattr(client, "requests_session_for_current_settings", lambda: (session, None))

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        response = requests.Response()
        response.status_code = 201 if method.lower() == "post" else 410
        response._content = b'{"number": 23}' if response.status_code == 201 else b'{"error":"not_found"}'
        return response

    monkeypatch.setattr(session, "request", request)
    body = {"description": "反馈" * 2000}
    assert client._request("lin-k", 0, 1, body)["number"] == 23
    assert json.loads(calls[0][2]["data"]) == body
    assert len(calls[0][2]["data"]) < 13000
    assert client._request("sug", 23, 2, None)["error"] == "not_found"
    assert calls[1][1] == "https://feedback.lin-k.top/v1/feedback/sug/23?page=2"
    assert all(options["allow_redirects"] is False for _, _, options in calls)
