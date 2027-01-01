from __future__ import annotations

import hashlib
import json
import threading
import time
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest
import requests
from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PyQt6.QtGui import QColor, QDragEnterEvent, QDropEvent, QImage, QKeySequence
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFileDialog

from krok_helper import localization
from krok_helper.global_settings import feedback_attachments as attachments
from krok_helper.global_settings import feedback_client as client
from krok_helper.global_settings import feedback_video as video
from krok_helper.global_settings.feedback_dialog import FeedbackDialog
from krok_helper.global_settings.feedback_upload import (
    MIB,
    Attachment,
    UploadBatch,
    UploadError,
)
from krok_helper.ui_kit import ElidedLabel

_TICKET = "321." + "d" * 64
_UPLOAD = "/v1/feedback/attachments"
_ZIP = b"PK\x03\x04" + b"x" * 200_000
_MP4 = b"\x00\x00\x00\x20ftypisom" + b"y" * 650_000


def _file(tmp_path, name, content):
    path = tmp_path / name
    path.write_bytes(content)
    return path


@pytest.fixture
def dialog(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(client, "get_settings_path", lambda: tmp_path / "settings.json")
    widget = FeedbackDialog()
    qtbot.addWidget(widget)
    widget.show()
    widget.title.setText("预览窗口异常")
    widget.description.setPlainText("点击导出视频按钮后预览中断。")
    widget.contact.setText("小林")
    widget.consent.setChecked(True)
    yield widget
    widget.close()


@pytest.fixture
def files(tmp_path):
    return [_file(tmp_path, "不要上传文件名.zip", _ZIP), _file(tmp_path, "private-name.MP4", _MP4)]


@pytest.mark.parametrize(("name", "header", "mime"), [
    ("a.PNG", b"\x89PNG\r\n\x1a\n", "image/png"),
    ("a.jpg", b"\xff\xd8\xff", "image/jpeg"),
    ("a.jpeg", b"\xff\xd8\xff", "image/jpeg"),
    ("a.gif", b"GIF89a", "image/gif"),
    ("a.webp", b"RIFF\x00\x0a\x00\x00WEBP", "image/webp"),
    ("a.zip", b"PK\x05\x06", "application/zip"),
    ("a.mp4", b"\x00\x00\x00\x0aftypmp42", "video/mp4"),
])
def test_file_signatures_match_relay(tmp_path, name, header, mime):
    file = Attachment.inspect(_file(tmp_path, name, header.ljust(12, b"x")))
    assert file.mime == mime
    assert name not in repr(file)


def test_attachment_limits_and_invalid_selection_do_not_replace_draft(dialog, tmp_path, files):
    picker = dialog.attachments
    errors = []
    picker.rejected.connect(errors.append)
    picker.add_files(files[:1])
    picker.add_files(files[:1])
    picker.add_files([files[1], _file(tmp_path, "wrong.png", _ZIP)])
    picker.add_files([_file(tmp_path, "empty.zip", b"")])
    picker.add_files([tmp_path / "missing.zip"])
    picker.add_files(files * 3)
    for name, size, header in (("big.png", 10, b"\x89PNG\r\n\x1a\n"), ("big.zip", 50, b"PK\x03\x04")):
        path = _file(tmp_path, name, header)
        with path.open("ab") as stream:
            stream.truncate(size * MIB + 1)
        picker.add_files([path])
    pair = []
    for i in range(2):
        path = _file(tmp_path, f"{i}.zip", b"PK\x03\x04")
        with path.open("ab") as stream:
            stream.truncate(40 * MIB)
        pair.append(path)
    picker.add_files(pair)
    assert errors == ["attachment_duplicate", "attachment_type", "attachment_type", "attachment_unreadable",
                      "attachment_count", "attachment_too_large", "attachment_too_large", "attachment_too_large"]
    assert [f.path for f in picker.files] == files[:1]
    picker.clear()
    picker.add_files(pair)
    assert len(picker.files) == 2
    pair[0].write_bytes(_ZIP)
    with pytest.raises(UploadError, match="attachment_changed"):
        picker.files[0].manifest(threading.Event())


def _drop(widget, urls):
    mime = QMimeData()
    mime.setUrls(urls)
    args = (Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    enter = QDragEnterEvent(QPoint(10, 10), *args)
    QApplication.sendEvent(widget, enter)
    if not enter.isAccepted():
        return False
    drop = QDropEvent(QPointF(10, 10), *args)
    QApplication.sendEvent(widget, drop)
    return drop.isAccepted() and drop.dropAction() == Qt.DropAction.CopyAction


def test_drop_picker_consent_and_languages(dialog, files, qtbot, monkeypatch):
    d = dialog
    picker = d.attachments
    calls = []
    monkeypatch.setattr(d.verification, "start", lambda: calls.append("verify"))
    assert not d.description.acceptDrops() and not d.title.acceptDrops()
    assert not _drop(d, [QUrl("https://example.org/file.png")])
    assert _drop(d, [QUrl.fromLocalFile(str(file)) for file in files])
    assert [file.path for file in picker.files] == files
    assert d.attachment_consent.isVisible() and not d.attachment_consent.isChecked()
    assert "不要上传文件名" not in str(d._fields())
    d.submit.click()
    assert not calls and "私有附件" in d.notice.text()
    d.attachment_consent.setChecked(True)
    d.resize(600, 520)
    for lang in ("en_US", "ja_JP", "zh_CN"):
        monkeypatch.setattr(localization, "_catalog", None if lang == "zh_CN" else localization.load_catalog(lang))
        d.retranslate_ui()
        qtbot.wait(30)
        assert d.attachment_consent.isChecked()
        assert d.attachment_consent.width() >= d.attachment_consent.sizeHint().width()
        assert picker.zone.browse.text() == localization.tr("Settings", "添加附件")
        assert picker.rows[0].findChild(ElidedLabel).accessibleName() == files[0].name
        assert picker.rows[0].state.text() == localization.tr("Settings", "待上传")
        assert picker.rows[0].remove.geometry().right() < picker.rows[0].width()
    picker.rows[0].remove.click()
    assert not d.attachment_consent.isChecked()
    assert [file.path for file in picker.files] == files[1:]
    picker.rows[0].remove.click()
    assert d.attachment_consent.isHidden() and not picker.files
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *args: ([str(files[1])], ""))
    picker.zone.browse.click()
    assert picker.files[0].path == files[1]
    d.attachment_consent.setChecked(True)
    d.submit.click()
    assert calls == ["verify"]
    assert not _drop(d, [QUrl.fromLocalFile(str(files[0]))])
    assert not picker.rows[0].remove.isEnabled()
    d.cancel.click()
    assert d._phase == "" and picker.files[0].path == files[1]
    d.tabs.setCurrentItem("status")
    assert not _drop(d, [QUrl.fromLocalFile(str(files[0]))])


@pytest.fixture
def screenshot(monkeypatch, tmp_path):
    image = QImage(240, 120, QImage.Format.Format_RGB32)
    image.fill(QColor("#357951"))
    clipboard = SimpleNamespace(image=lambda: image)
    monkeypatch.setattr(QApplication, "clipboard", staticmethod(lambda: clipboard))
    monkeypatch.setattr(attachments, "TemporaryDirectory", partial(TemporaryDirectory, dir=tmp_path))
    return image


def test_paste_is_scoped_to_drop_zone_and_preserves_the_private_draft(dialog, screenshot, qtbot, monkeypatch):
    d, picker = dialog, dialog.attachments
    zone = picker.zone
    paste = QKeySequence(QKeySequence.StandardKey.Paste)
    d.activateWindow()
    qtbot.waitUntil(d.isActiveWindow)
    fields = d._fields()
    d.submit.setFocus()
    QTest.keySequence(d.submit, paste)
    assert not picker.files
    qtbot.mouseClick(zone.paste_hint, Qt.MouseButton.LeftButton)
    assert zone.hasFocus()
    QTest.keySequence(zone, paste)
    first, = picker.files
    assert first.path.name == "截图_001.png" and first.mime == "image/png"
    assert QImage(str(first.path)) == screenshot
    preview = picker.rows[0].icon.pixmap()
    assert not preview.isNull() and preview.width() == preview.height() * 2
    assert d.attachment_consent.isVisible() and not d.attachment_consent.isChecked()
    d.attachment_consent.setChecked(True)
    zone.browse.setFocus()
    QTest.keySequence(zone.browse, paste)
    assert len(picker.files) == 2 and not d.attachment_consent.isChecked()
    second = picker.files[1]
    assert second.path.name == "截图_002.png" and d._fields() == fields
    d.attachment_consent.setChecked(True)
    d.resize(600, 520)
    for code in ("en_US", "ja_JP", "zh_CN"):
        monkeypatch.setattr(localization, "_catalog", None if code == "zh_CN" else localization.load_catalog(code))
        d.retranslate_ui()
        qtbot.wait(20)
        hint = localization.tr("Settings", "点击此处，按 {shortcut} 粘贴截图").format(
            shortcut=paste.toString(QKeySequence.SequenceFormat.NativeText))
        assert zone.paste_hint.text() == zone.accessibleDescription() == hint
        assert zone.paste_hint.height() >= zone.paste_hint.heightForWidth(zone.paste_hint.width())
        assert d.attachment_consent.isChecked() and picker.files == (first, second)
    monkeypatch.setattr(d.verification, "start", lambda: None)
    d.submit.click()
    assert d._phase == "verify" and not zone.isEnabled()
    QTest.keySequence(d, paste)
    d.cancel.click()
    d.close()
    d.show()
    assert picker.files == (first, second) and second.path.is_file()
    picker.rows[0].remove.click()
    assert not first.path.parent.exists() and second.path.is_file()
    picker.clear()
    assert not second.path.parent.exists()


def test_dropped_photo_thumbnail_fits_after_exif_rotation(dialog, tmp_path):
    from PIL import Image

    original = tmp_path / "photo.jpg"
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90 degrees clockwise.
    Image.new("RGB", (240, 120), "green").save(original, exif=exif)
    assert _drop(dialog, [QUrl.fromLocalFile(str(original))])
    icon = dialog.attachments.rows[0].icon
    size = icon.pixmap().deviceIndependentSize()
    assert 0 < size.width() < size.height() <= icon.height()
    dialog.attachments.clear()
    assert original.is_file()


def test_rejected_clipboard_images_leave_no_files_and_preserve_consent(
    dialog, screenshot, files, tmp_path, monkeypatch,
):
    picker = dialog.attachments
    picker.add_files(files[:1])
    dialog.attachment_consent.setChecked(True)
    before = picker.files
    errors = []
    picker.rejected.connect(errors.append)
    with monkeypatch.context() as patch:
        patch.setattr(attachments, "MAX_BYTES", before[0].size)
        picker.zone.paste.activated.emit()
    with monkeypatch.context() as patch:
        patch.setattr(QImage, "save", lambda *args: False)
        picker.zone.paste.activated.emit()
    assert errors == ["attachment_too_large", "screenshot_failed"]
    assert not list(tmp_path.glob("lin-k-screenshot-*"))
    assert dialog.attachment_consent.isChecked() and picker.files == before
    for _ in range(5):
        picker.zone.paste.activated.emit()
    assert errors[-1] == "attachment_count" and len(picker.files) == 5
    assert picker.files[1].path.name == "截图_001.png"
    picker.clear()
    assert not list(tmp_path.glob("lin-k-screenshot-*"))


@pytest.fixture
def relay(monkeypatch):
    """Exercise actual HTTP streaming, including Content-Length and retry boundaries."""
    calls = []
    replies = []

    class Handler(BaseHTTPRequestHandler):
        def handle_request(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            calls.append((self.command, self.path, self.headers, body))
            if not replies:
                self.send_error(500)
                return
            status, data = replies.pop(0)
            if callable(data):
                data = data()
            payload = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = do_PUT = do_DELETE = handle_request

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setattr(client, "FEEDBACK_URL", f"http://127.0.0.1:{server.server_port}")
        monkeypatch.setattr(client, "requests_session_for_current_settings", lambda: (requests.Session(), None))
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield calls, replies
        finally:
            server.shutdown()
            thread.join(2)


def _ticket():
    return {"uploadToken": _TICKET, "expiresAt": int(time.time() * 1000) + 1_800_000}


def _start(dialog, files, monkeypatch):
    checks = []

    def verify():
        checks.append(True)
        dialog.verification.verified.emit("verified")

    monkeypatch.setattr(dialog.verification, "start", verify)
    dialog.attachments.add_files(files)
    dialog.attachment_consent.setChecked(True)
    dialog.submit.click()
    return checks


def test_screenshot_upload_retries_the_same_png_and_clears_it_on_success(dialog, screenshot, relay, qtbot, monkeypatch):
    calls, replies = relay
    replies.extend([
        (201, _ticket()), (502, {"error": "attachment_interrupted"}),
        (200, {"index": 0, "uploaded": True}), (201, {"number": 31}),
        (200, {"number": 31, "title": "预览窗口异常", "state": "open", "comments": []}),
    ])
    dialog.attachments.zone.paste.activated.emit()
    path = dialog.attachments.files[0].path
    png = path.read_bytes()
    checks = _start(dialog, [], monkeypatch)
    qtbot.waitUntil(lambda: not dialog._phase)
    assert path.is_file() and dialog.attachments.files
    dialog.submit.click()
    qtbot.waitUntil(lambda: not dialog._phase)
    assert len(checks) == 1 and not path.parent.exists()
    assert calls[1][3] == calls[2][3] == png
    assert calls[1][2]["Content-Type"] == "image/png"
    assert json.loads(calls[0][3])["files"] == [
        {"type": "image/png", "size": len(png), "sha256": hashlib.sha256(png).hexdigest()}
    ]
    assert path.name not in str(json.loads(calls[3][3]))


@pytest.mark.parametrize("project", ["lin-k", "sug"])
def test_upload_retry_only_failed_slot_and_finalize_once(dialog, files, monkeypatch, relay, qtbot, tmp_path, project):
    d = dialog
    calls, replies = relay
    replies.extend([
        (201, _ticket()), (200, {"index": 0, "uploaded": True}), (502, {"error": "attachment_interrupted"}),
        (200, {"index": 1, "uploaded": True}), (201, {"number": 31}),
        (200, {"number": 31, "title": "预览窗口异常", "state": "open", "comments": []}),
    ])
    d.project.setCurrentIndex(d.project.findData(project))
    progress = []
    d.progress.valueChanged.connect(progress.append)
    checks = _start(d, files, monkeypatch)
    qtbot.waitUntil(lambda: d._phase == "")
    assert [row.state.text() for row in d.attachments.rows] == ["已上传", "上传失败"]
    assert d.submit.text() == "重试上传" and d.cancel.isVisible()
    assert any(0 < p < 99 for p in progress) and progress[-1] == 99
    assert d.description.toPlainText() and d.attachment_consent.isChecked()
    d.title.setText("再次测试，保留修改")
    d.link.setText("https://example.org/test")
    fields = d._fields()
    d.submit.click()
    d.submit.click()
    qtbot.waitUntil(lambda: d._phase == "")
    assert d.stack.currentIndex() == 1 and d.number.text() == "31"
    assert not d.attachments.files and d.attachment_consent.isHidden()
    assert not d.attachment_consent.isChecked() and not d.progress.isVisible()
    assert len(checks) == 1 and progress[-1] == 100
    assert [(method, path) for method, path, *_ in calls] == [
        ("POST", _UPLOAD), ("PUT", _UPLOAD + "/0"), ("PUT", _UPLOAD + "/1"), ("PUT", _UPLOAD + "/1"),
        ("POST", "/v1/feedback"), ("GET", f"/v1/feedback/{project}/31?page=1"),
    ]
    manifest = json.loads(calls[0][3])
    assert manifest == {
        "project": project, "turnstileToken": "verified", "attachmentConsent": True,
        "files": [{"type": mime, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                  for data, mime in ((_ZIP, "application/zip"), (_MP4, "video/mp4"))],
    }
    for i, (method, _, headers, body) in enumerate(calls):
        assert headers.get("Authorization") == ("Bearer " + _TICKET if 1 <= i <= 4 else None)
        if method == "PUT":
            assert body == (_ZIP if i == 1 else _MP4)
            assert headers["Content-Type"] == ("application/zip" if i == 1 else "video/mp4")
            assert int(headers["Content-Length"]) == len(body)
            assert "Transfer-Encoding" not in headers
    assert json.loads(calls[4][3]) == fields
    stored = (tmp_path / "feedback.ini").read_bytes()
    assert _TICKET.encode() not in stored and b"private-name" not in stored


@pytest.mark.parametrize("action", ["close", "cancel"])
def test_cancel_in_flight_cleans_up_even_late_ticket(dialog, files, monkeypatch, relay, qtbot, action):
    calls, replies = relay
    release = threading.Event()

    def blocked():
        release.wait(4)
        return _ticket() if action == "close" else {"uploaded": True, "index": 0}

    if action == "cancel":
        replies.append((201, _ticket()))
    replies.extend([(201 if action == "close" else 200, blocked), (200, {"cancelled": True})])
    _start(dialog, files[:1], monkeypatch)
    batch = dialog._batch
    try:
        qtbot.waitUntil(lambda: len(calls) == (1 if action == "close" else 2))
        assert dialog.progress.isVisible() and dialog.cancel.isEnabled()
        if action == "close":
            dialog.close()
        else:
            dialog.cancel.click()
        assert not dialog._phase and dialog._batch is None and batch.stopped.is_set()
        assert dialog.title.text() and dialog.attachments.files and dialog.submit.isEnabled()
        assert dialog.progress.isHidden()
        dialog.uploader.finished.emit(batch, "")
        assert not dialog._phase
    finally:
        release.set()
    qtbot.waitUntil(lambda: calls[-1][0] == "DELETE")
    assert calls[-1][1] == _UPLOAD and calls[-1][2]["Authorization"] == "Bearer " + _TICKET
    assert not any(path == "/v1/feedback" for _, path, *_ in calls)


def test_final_post_does_not_retry_or_delete_on_ambiguous_response(dialog, files, monkeypatch, relay, qtbot):
    calls, replies = relay
    replies.extend([(201, _ticket()), (200, {"index": 0, "uploaded": True}), (201, {})])
    _start(dialog, files[:1], monkeypatch)
    qtbot.waitUntil(lambda: dialog._phase == "")
    assert dialog._batch is None and "避免重复提交" in dialog.notice.text()
    assert dialog.submit.text() == "验证并提交" and dialog.attachments.files
    dialog.close()
    assert len(calls) == 3
    assert calls[-1][0:2] == ("POST", "/v1/feedback")


def test_correction_after_invalid_public_link_keeps_confirmed_files(dialog, files, monkeypatch, relay, qtbot):
    calls, replies = relay
    replies.extend([
        (201, _ticket()), (200, {"index": 0, "uploaded": True}), (400, {"error": "invalid_link"}),
        (201, {"number": 31}), (200, {"number": 31, "title": "测试", "state": "open", "comments": []}),
    ])
    dialog.link.setText("https://example.org/?token=test")
    checks = _start(dialog, files[:1], monkeypatch)
    qtbot.waitUntil(lambda: dialog._phase == "")
    assert dialog.submit.text() == "重试提交" and dialog.attachments.rows[0].state.text() == "已上传"
    dialog.link.clear()
    dialog.submit.click()
    qtbot.waitUntil(lambda: dialog._phase == "")
    assert [method for method, *_ in calls] == ["POST", "PUT", "POST", "POST", "GET"]
    assert calls[3][2]["Authorization"] == "Bearer " + _TICKET
    assert json.loads(calls[3][3])["attachmentUrl"] == ""
    assert len(checks) == 1 and dialog.number.text() == "31"


def test_changed_file_is_identified_before_upload(dialog, files, monkeypatch, relay, qtbot):
    calls, _ = relay
    dialog.attachments.add_files(files)
    dialog.attachment_consent.setChecked(True)
    files[1].write_bytes(_MP4 + b"change")
    monkeypatch.setattr(dialog.verification, "start", lambda: dialog.verification.verified.emit("verified"))
    dialog.submit.click()
    qtbot.waitUntil(lambda: dialog._phase == "")
    assert not calls and "已更改" in dialog.notice.text()
    assert [row.state.text() for row in dialog.attachments.rows] == ["待上传", "上传失败"]
    assert dialog._batch is None


@pytest.mark.parametrize("change", ["project", "file", "expired"])
def test_new_project_file_list_or_expired_session_requires_verification(
    dialog, files, monkeypatch, relay, qtbot, change
):
    calls, replies = relay
    replies.extend([(201, _ticket()), (502, {"error": "attachment_interrupted"}), (200, {"cancelled": True})])
    _start(dialog, files, monkeypatch)
    qtbot.waitUntil(lambda: dialog._phase == "")
    monkeypatch.setattr(dialog.verification, "start", lambda: None)
    if change == "expired":
        dialog._batch.expires_at = 1
    elif change == "project":
        dialog.project.setCurrentIndex(1)
    else:
        dialog.attachments.rows[1].remove.click()
    if change != "expired":
        assert not dialog.attachment_consent.isChecked()
        dialog.attachment_consent.setChecked(True)
    dialog.submit.click()
    assert dialog._phase == "verify" and dialog._batch is None
    qtbot.waitUntil(lambda: calls[-1][0] == "DELETE")
    assert len(calls) == 3
    dialog.cancel.click()


def test_stop_while_streaming_does_not_read_the_rest(dialog, files, monkeypatch, qtbot):
    first_chunk = threading.Event()
    release = threading.Event()
    requests_seen = []
    chunks = []

    def request(self, method, url, **kwargs):
        requests_seen.append(method)
        response = requests.Response()
        assert kwargs["allow_redirects"] is False and not self.trust_env
        if method == "POST":
            response.status_code = 201
            response._content = json.dumps(_ticket()).encode()
        elif method == "PUT":
            for chunk in kwargs["data"]:
                chunks.append(len(chunk))
                first_chunk.set()
                release.wait(4)
        else:
            response.status_code = 200
            response._content = b'{"cancelled":true}'
        return response

    monkeypatch.setattr(requests.Session, "request", request)
    _start(dialog, files[1:], monkeypatch)
    try:
        qtbot.waitUntil(first_chunk.is_set)
        dialog.cancel.click()
    finally:
        release.set()
    qtbot.waitUntil(lambda: requests_seen[-1] == "DELETE")
    assert len(chunks) == 1 and chunks[0] < len(_MP4)
    assert requests_seen == ["POST", "PUT", "DELETE"]
    assert dialog.submit.isEnabled() and dialog.attachments.rows[0].state.text() == "待上传"


def _video(tmp_path, name, size=50 * MIB + 1):
    path = _file(tmp_path, name, _MP4[:12])
    with path.open("ab") as stream:
        stream.truncate(size)
    return path


def test_large_video_is_compressed_before_verification_and_reused_for_retry(
    dialog, tmp_path, monkeypatch, relay, qtbot
):
    source = _video(tmp_path, "录屏.MP4")
    calls, replies = relay
    replies.extend([
        (201, _ticket()), (502, {"error": "attachment_interrupted"}), (200, {"uploaded": True, "index": 0}),
        (201, {"number": 31}), (200, {"number": 31, "title": "测试", "state": "open", "comments": []}),
    ])
    folders, copies, checks = [], [], []
    monkeypatch.setattr(dialog, "_ffmpeg_directory", lambda: str(tmp_path))
    monkeypatch.setattr(video, "find_tool", lambda tool, folder: folders.append(folder) or tool)

    def encode(ffmpeg, ffprobe, path, target, budget, stopped, progress):
        assert path == source and budget == 50 * MIB and not checks and not calls
        copies.append(target)
        progress(45)
        target.write_bytes(_MP4)

    def verified():
        checks.append(dialog.attachments.rows[0].file_size.text())
        dialog.verification.verified.emit("verified")

    monkeypatch.setattr(video, "_encode", encode)
    monkeypatch.setattr(dialog.verification, "start", verified)
    assert _drop(dialog, [QUrl.fromLocalFile(str(source))])
    assert dialog.attachments.rows[0].state.text() == "待压缩"
    dialog.attachment_consent.setChecked(True)
    dialog.submit.click()
    assert dialog._phase == "compress" and dialog.cancel.text() == "取消压缩"
    qtbot.waitUntil(lambda: not dialog._phase)
    assert folders == [tmp_path, tmp_path] and len(checks) == 1 and "→" in checks[0]
    assert dialog.submit.text() == "重试上传" and copies[0].exists()
    assert json.loads(calls[0][3])["files"] == [
        {"type": "video/mp4", "size": len(_MP4), "sha256": hashlib.sha256(_MP4).hexdigest()}
    ]
    dialog.submit.click()
    qtbot.waitUntil(lambda: not dialog._phase)
    assert len(copies) == len(checks) == 1 and not copies[0].parent.exists()
    assert [data for method, _, _, data in calls if method == "PUT"] == [_MP4, _MP4]
    assert dialog.number.text() == "31" and source.stat().st_size == 50 * MIB + 1


@pytest.mark.parametrize("phase", ["compress", "verify", "error"])
def test_abandoned_compression_preserves_draft_and_removes_copies(
    dialog, tmp_path, monkeypatch, qtbot, relay, phase
):
    source = _video(tmp_path, "clip.mp4")
    copies, checks = [], []
    monkeypatch.setattr(video, "find_tool", lambda tool, folder: tool)
    monkeypatch.setattr(dialog.verification, "start", lambda: checks.append(True))

    def encode(ffmpeg, ffprobe, path, target, budget, stopped, progress):
        target.write_bytes(_MP4)
        copies.append(target)
        progress(34)
        if phase == "compress":
            stopped.wait(3)
        if phase == "error":
            raise UploadError("compression_limit")

    monkeypatch.setattr(video, "_encode", encode)
    dialog.attachments.add_files([source])
    dialog.attachment_consent.setChecked(True)
    dialog.submit.click()
    if phase == "compress":
        qtbot.waitUntil(lambda: dialog.progress.value() == 34)
        assert "34%" in dialog.attachments.rows[0].state.text()
        dialog.cancel.click()
    elif phase == "verify":
        qtbot.waitUntil(lambda: dialog._phase == "verify")
        dialog.close()
    else:
        qtbot.waitUntil(lambda: dialog._phase == "")
        assert "截取" in dialog.notice.text()
    qtbot.waitUntil(lambda: not copies[0].parent.exists())
    assert len(checks) == int(phase == "verify") and not relay[0]
    assert dialog._batch is None and not dialog._phase and dialog.title.text()
    assert dialog.attachments.files[0].path == source and source.stat().st_size == 50 * MIB + 1


def test_video_budget_reserves_unchanged_files_and_shares_space(tmp_path, monkeypatch):
    files = tuple(Attachment.inspect(_video(tmp_path, name, size), allow_large_video=True)
                  for name, size in (("normal.mp4", 50 * MIB), ("one.mp4", 51 * MIB), ("two.mp4", 70 * MIB)))
    batch = UploadBatch("lin-k", files)
    budgets = []
    monkeypatch.setattr(video, "find_tool", lambda tool, folder: tool)

    def encode(ffmpeg, ffprobe, path, target, budget, stopped, progress):
        budgets.append(budget)
        target.write_bytes(_MP4)

    monkeypatch.setattr(video, "_encode", encode)
    try:
        video._prepare(batch, None, lambda *_: None)
        assert batch.files[0] is files[0]
        assert budgets == [15 * MIB, 30 * MIB - len(_MP4)]
        assert sum(f.size for f in batch.files) <= 80 * MIB
    finally:
        batch.clear_copies()


def test_compression_preserves_native_rate_for_modest_reductions():
    light = video._video_options(1.1, 9000)
    medium = video._video_options(3, 9000)
    heavy = video._video_options(8, 9000)
    assert "-fpsmax" not in light and "trunc(iw/2)" in light[light.index("-vf") + 1]
    assert medium[medium.index("-fpsmax") + 1] == "60"
    assert heavy[heavy.index("-fpsmax") + 1] == "30"
    quality = [int(options[options.index("-crf") + 1]) for options in (light, medium, heavy)]
    assert quality[0] < quality[1] < quality[2]
    # With the same size ratio, longer videos have fewer bits per second.
    long = video._video_options(3, 1100)
    assert long[long.index("-fpsmax") + 1] == "30"
    assert "720" in long[long.index("-vf") + 1]


@pytest.mark.parametrize("outcome", ["success", "oversized", "truncated"])
def test_retry_tightens_video_budget_without_truncating(tmp_path, monkeypatch, outcome):
    source = _video(tmp_path, "source.mp4")
    target = tmp_path / "copy.mp4"
    rates = []

    def probe(tool, path):
        duration = 20 if path == target and outcome == "truncated" else 60
        return SimpleNamespace(duration=duration, video_streams=1, audio_streams=0)

    def encode(command, logger, *, should_cancel):
        assert "-fs" not in command and "-t" not in command and "-c:a" not in command
        rates.append(int(command[command.index("-maxrate") + 1].removesuffix("k")))
        size = 51 if len(rates) == 1 or outcome == "oversized" else 45
        _video(tmp_path, target.name, size * MIB)
        logger("out_time_us=30000000")

    monkeypatch.setattr(video, "probe_media", probe)
    monkeypatch.setattr(video, "run_command", encode)
    progress = []
    args = ("ffmpeg", "ffprobe", source, target, 50 * MIB, threading.Event(), progress.append)
    if outcome == "success":
        video._encode(*args)
    else:
        code = "compression_limit" if outcome == "oversized" else "compression_failed"
        with pytest.raises(UploadError, match=code):
            video._encode(*args)
    assert len(rates) == 2 and rates[1] < rates[0]
    assert progress == [50, 50]
