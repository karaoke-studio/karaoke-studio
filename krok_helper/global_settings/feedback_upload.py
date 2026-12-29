"""Stream private feedback attachments without persisting names or upload tickets."""

from __future__ import annotations

import hashlib
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock

from PyQt6.QtCore import QObject, QThreadPool, pyqtSignal

from . import feedback_client as relay

MIB = 1024 * 1024
MAX_FILES = 5
MAX_BYTES = 80 * MIB
MAX_VIDEO_BYTES = 50 * MIB

# Match the relay's signature checks before asking the user to verify.
_FORMATS = {
    ".png": ("image/png", rb"\x89PNG\r\n\x1a\n"),
    ".jpg": ("image/jpeg", rb"\xff\xd8\xff"),
    ".gif": ("image/gif", rb"GIF8[79]a"),
    ".webp": ("image/webp", rb"RIFF....WEBP"),
    ".zip": ("application/zip", rb"PK(?:\x03\x04|\x05\x06)"),
    ".mp4": ("video/mp4", rb"....ftyp(?:iso[0-9m]|mp4[12v]|avc1|M4V |MSNV|dash|hvc1)"),
}
_FORMATS[".jpeg"] = _FORMATS[".jpg"]


class UploadError(Exception):
    """Only short, known error codes cross the UI boundary."""


@dataclass(frozen=True)
class Attachment:
    path: Path = field(repr=False)
    mime: str
    size: int
    modified: int

    @property
    def needs_compression(self):
        return self.mime == "video/mp4" and self.size > MAX_VIDEO_BYTES

    @classmethod
    def inspect(cls, path: Path, *, allow_large_video=False) -> Attachment:
        fmt = _FORMATS.get(path.suffix.lower())
        if not fmt:
            raise UploadError("attachment_type")
        mime, signature = fmt
        try:
            if not path.is_file():
                raise UploadError("attachment_unreadable")
            with path.open("rb") as source:
                stat = os.fstat(source.fileno())
                if (stat.st_size > (10 * MIB if mime.startswith("image/") else MAX_VIDEO_BYTES)
                        and not (allow_large_video and mime == "video/mp4")):
                    raise UploadError("attachment_too_large")
                if stat.st_size < 12 or not re.match(signature, source.read(12), re.DOTALL):
                    raise UploadError("attachment_type")
        except OSError:
            raise UploadError("attachment_unreadable") from None
        return cls(path, mime, stat.st_size, stat.st_mtime_ns)

    def chunks(self, stopped: Event):
        try:
            with self.path.open("rb") as source:
                stat = os.fstat(source.fileno())
                if (stat.st_size, stat.st_mtime_ns) != (self.size, self.modified):
                    raise UploadError("attachment_changed")
                remaining = self.size
                while remaining:
                    if stopped.is_set():
                        raise UploadError("cancelled")
                    chunk = source.read(min(128 * 1024, remaining))
                    if not chunk:
                        raise UploadError("attachment_changed")
                    remaining -= len(chunk)
                    yield chunk
        except OSError:
            raise UploadError("attachment_unreadable") from None

    def manifest(self, stopped: Event) -> dict:
        digest = hashlib.sha256()
        for chunk in self.chunks(stopped):
            digest.update(chunk)
        return {"type": self.mime, "size": self.size, "sha256": digest.hexdigest()}


@dataclass(eq=False)
class UploadBatch:
    project: str
    files: tuple[Attachment, ...]
    ticket: str = field(default="", repr=False)
    expires_at: int = 0
    completed: int = 0
    current: int | None = None
    stopped: Event = field(default_factory=Event)
    lock: Lock = field(default_factory=Lock)
    temporary: TemporaryDirectory | None = field(default=None, repr=False)

    def expired(self) -> bool:
        return bool(self.ticket) and time.time() * 1000 >= self.expires_at

    def clear_copies(self):
        if self.temporary is not None:
            self.temporary.cleanup()
            self.temporary = None


class _Body:
    """A sized iterable gives requests a Content-Length without buffering a file."""

    def __init__(self, file, stopped, progress):
        self.file = file
        self.stopped = stopped
        self.progress = progress

    def __len__(self):
        return self.file.size

    def __iter__(self):
        sent = 0
        for chunk in self.file.chunks(self.stopped):
            yield chunk
            sent += len(chunk)
            self.progress(sent)


def _request(session, method, suffix="", *, ticket="", **options):
    headers = options.pop("headers", {})
    if ticket:
        headers["Authorization"] = "Bearer " + ticket
    response = session.request(
        method, relay.FEEDBACK_URL + "/v1/feedback/attachments" + suffix,
        headers=headers, timeout=(6, 45), allow_redirects=False, **options,
    )
    data = response.json()
    if response.status_code != (201 if method == "POST" else 200):
        error = data.get("error")
        raise UploadError(error if isinstance(error, str) and error else "attachment_interrupted")
    return data


def _transfer(batch: UploadBatch, token: str, progress):
    # Large originals may enter the picker but must never reach the network.
    if any(f.needs_compression for f in batch.files) or sum(f.size for f in batch.files) > MAX_BYTES:
        raise UploadError("attachment_too_large")
    with relay.relay_session() as session:
        if not batch.ticket:
            files = []
            for index, file in enumerate(batch.files):
                batch.current = index
                files.append(file.manifest(batch.stopped))
            batch.current = None
            if batch.stopped.is_set():
                return
            data = _request(session, "POST", json={
                "project": batch.project, "turnstileToken": token, "attachmentConsent": True, "files": files,
            })
            if (not re.fullmatch(r"[1-9][0-9]{0,14}\.[0-9a-f]{64}", data["uploadToken"])
                    or type(data["expiresAt"]) is not int):
                raise UploadError("attachment_interrupted")
            batch.ticket, batch.expires_at = data["uploadToken"], data["expiresAt"]

        for index in range(batch.completed, len(batch.files)):
            if batch.stopped.is_set():
                return
            if batch.expired():
                raise UploadError("upload_expired")
            file = batch.files[index]
            batch.current = index
            progress(batch, index, 0)
            body = _Body(file, batch.stopped, lambda sent, i=index: progress(batch, i, sent))
            data = _request(session, "PUT", f"/{index}", ticket=batch.ticket,
                            headers={"Content-Type": file.mime}, data=body)
            if data.get("uploaded") is not True or type(data.get("index")) is not int or data["index"] != index:
                raise UploadError("attachment_interrupted")
            batch.completed = index + 1
        batch.clear_copies()


class FeedbackUploader(QObject):
    progress = pyqtSignal(object, int, int)
    finished = pyqtSignal(object, str)

    def start(self, batch: UploadBatch, token=""):
        def run():
            error = ""
            try:
                with batch.lock:
                    if not batch.stopped.is_set():
                        _transfer(batch, token, self.progress.emit)
            except UploadError as exc:
                error = str(exc)
            except Exception:  # noqa: BLE001 - Do not surface file paths, bearer tokens or proxy errors.
                error = "attachment_interrupted"
            try:
                self.finished.emit(batch, error)
            except RuntimeError:
                pass  # The dialog was destroyed during shutdown.

        QThreadPool.globalInstance().start(run)

    def cancel(self, batch: UploadBatch):
        batch.stopped.set()

        def discard():
            # A session POST may still be in flight. Wait off the UI thread so
            # even a late ticket is cancelled, without racing an active PUT.
            with batch.lock:
                batch.clear_copies()
                if not batch.ticket:
                    return
                try:
                    with relay.relay_session() as session:
                        _request(session, "DELETE", ticket=batch.ticket)
                except Exception:  # noqa: BLE001 - The relay also removes abandoned drafts.
                    return

        QThreadPool.globalInstance().start(discard)
