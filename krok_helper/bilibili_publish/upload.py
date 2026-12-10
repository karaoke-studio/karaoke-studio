"""Video file upload over Bilibili's upos protocol (same flow as the creator center page).

1. ``GET member/preupload?r=probe`` lists upload lines; the fastest one is picked.
2. ``GET member/preupload?<line query>`` returns the bucket (endpoint, auth, chunk size).
3. ``POST <upos>?uploads&output=json`` opens a multipart upload.
4. ``PUT <upos>?partNumber=...`` sends each chunk, a few at a time.
5. ``POST <upos>?output=json&name=...&uploadId=...`` completes it.
"""

from __future__ import annotations

import math
import random
import threading
import time
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests

from krok_helper.messages import SourceMessage

from .models import TITLE_MAX_LENGTH, VideoPart
from .session import MEMBER_HOST, CreatorSession

PROBE_URL = f"{MEMBER_HOST}/preupload?r=probe"
PREUPLOAD_URL = f"{MEMBER_HOST}/preupload"
UPLOAD_PROFILE = "ugcupos/bup"
UPLOAD_VERSION = "2.14.0"
UPLOAD_BUILD = "2140000"
DEFAULT_CONCURRENCY = 3
CHUNK_RETRIES = 5
REQUEST_RETRIES = 3
RATE_LIMITED_STATUS = 601
PROBE_TIMEOUT = 15
READ_BLOCK = 64 * 1024

ProgressCallback = Callable[[int, int], None]

# Upload node answers worth asking again: request timeout, or the server's own trouble. A 429
# is a rate limit, Bilibili's risk control like 601, so it is reported at once with every other
# refusal.
TRANSIENT_HTTP_STATUSES = frozenset({408})


def is_transient(error: BaseException) -> bool:
    """Whether ``error`` is a network or server hiccup rather than a refusal."""

    if isinstance(error, requests.HTTPError):
        status = getattr(error.response, "status_code", None) or 0
        return status in TRANSIENT_HTTP_STATUSES or status >= 500
    return isinstance(error, (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError))


class UploadCancelled(Exception):
    pass


class UploadError(RuntimeError):
    pass


@dataclass(frozen=True)
class UploadLine:
    name: str
    query: str
    probe_url: str = ""


# Used when probing fails; biliup's default line.
FALLBACK_LINE = UploadLine("bldsa", "zone=cs&upcdn=bldsa&probe_version=20250923")


@dataclass(frozen=True)
class UploadBucket:
    chunk_size: int
    auth: str
    endpoint: str
    biz_id: int
    upos_uri: str

    @property
    def url(self) -> str:
        return f"https:{self.endpoint}/{self.upos_uri.removeprefix('upos://')}"

    @property
    def file_stem(self) -> str:
        return Path(self.upos_uri.removeprefix("upos://")).stem


def probe_lines(session: CreatorSession) -> list[UploadLine]:
    """Lines the server offers, fastest first; failed lines are dropped."""

    payload = session.request("GET", PROBE_URL, timeout=PROBE_TIMEOUT).json()
    probe = payload.get("probe") or {}
    use_get = "get" in probe
    body = b"\0" * int(float(probe.get("post") or 0.1) * 1024 * 1024)
    timed: list[tuple[float, UploadLine]] = []
    for item in payload.get("lines") or []:
        line = UploadLine(str(item.get("os") or ""), str(item.get("query") or ""), str(item.get("probe_url") or ""))
        if not line.query or not line.probe_url:
            continue
        url = line.probe_url if line.probe_url.startswith("http") else f"https:{line.probe_url}"
        started = time.perf_counter()
        try:
            if use_get:
                response = session.http.request("GET", url, proxies=session.proxies, timeout=PROBE_TIMEOUT)
            else:
                response = session.http.request("POST", url, data=body, proxies=session.proxies, timeout=PROBE_TIMEOUT)
        except Exception:
            continue
        if response.status_code == 200:
            timed.append((time.perf_counter() - started, line))
    return [line for _elapsed, line in sorted(timed, key=lambda pair: pair[0])]


def choose_line(session: CreatorSession) -> UploadLine:
    try:
        lines = probe_lines(session)
    except Exception:
        lines = []
    return lines[0] if lines else FALLBACK_LINE


class _ChunkBody:
    """File slice streamed to ``requests`` with a known length, reporting progress."""

    def __init__(self, path: Path, start: int, size: int, on_read: Callable[[int], None], halted: Callable[[], bool]):
        self._handle = path.open("rb")
        self._handle.seek(start)
        self._remaining = size
        self._size = size
        self._on_read = on_read
        self._halted = halted

    def __len__(self) -> int:
        return self._size

    def read(self, amount: int = -1) -> bytes:
        if self._halted():
            raise UploadCancelled()
        if self._remaining <= 0:
            return b""
        if amount is None or amount < 0:
            amount = self._remaining
        data = self._handle.read(min(amount, READ_BLOCK, self._remaining))
        self._remaining -= len(data)
        if data:
            self._on_read(len(data))
        return data

    def close(self) -> None:
        self._handle.close()


class _Progress:
    def __init__(self, total: int, callback: ProgressCallback | None) -> None:
        self.total = total
        self.sent = 0
        self._callback = callback
        self._lock = threading.Lock()

    def add(self, amount: int) -> None:
        with self._lock:
            self.sent = max(0, min(self.total, self.sent + amount))
            sent = self.sent
        if self._callback is not None:
            self._callback(sent, self.total)


class UposUploader:
    def __init__(
        self,
        session: CreatorSession,
        *,
        line: UploadLine | None = None,
        concurrency: int = DEFAULT_CONCURRENCY,
        cancel_event: threading.Event | None = None,
        progress: ProgressCallback | None = None,
        retry_delay: float = 2.0,
    ) -> None:
        self._session = session
        self._line = line
        self._concurrency = max(1, concurrency)
        self._cancel = cancel_event or threading.Event()
        # Set when another chunk failed for good: stops the rest without looking like a user cancel.
        self._abort = threading.Event()
        self._progress_callback = progress
        self._retry_delay = retry_delay

    def cancel(self) -> None:
        self._cancel.set()

    def upload(self, path: str | Path) -> VideoPart:
        path = Path(path)
        size = path.stat().st_size
        if size <= 0:
            raise UploadError(SourceMessage("视频文件为空：{name}", name=path.name))
        line = self._line or choose_line(self._session)
        self._abort.clear()
        self._check_cancel()
        bucket = self._preupload(line, path.name, size)
        upload_id = self._open(bucket)
        parts = self._send_chunks(bucket, upload_id, path, size)
        self._complete(bucket, upload_id, path.name, parts)
        return VideoPart(filename=bucket.file_stem, title=path.stem[:TITLE_MAX_LENGTH])

    def _halted(self) -> bool:
        return self._cancel.is_set() or self._abort.is_set()

    def _check_cancel(self) -> None:
        if self._halted():
            raise UploadCancelled()

    def _sleep(self, attempt: int) -> None:
        # Jittered, so chunks that failed together do not all ask again at the same moment.
        delay = self._retry_delay * (2 ** attempt) + random.uniform(0, self._retry_delay / 2)
        deadline = time.monotonic() + delay
        while (remaining := deadline - time.monotonic()) > 0:
            if self._cancel.wait(min(remaining, 0.2)) or self._abort.is_set():
                raise UploadCancelled()

    def _preupload(self, line: UploadLine, name: str, size: int) -> UploadBucket:
        params = {
            "name": name,
            "r": "upos",
            "profile": UPLOAD_PROFILE,
            "ssl": 0,
            "version": UPLOAD_VERSION,
            "build": UPLOAD_BUILD,
            "size": size,
        }
        url = f"{PREUPLOAD_URL}?{line.query}"
        # Only network and server hiccups are asked again: a rate limit (601) or other refusal is
        # Bilibili's risk control, and asking again at once is exactly what it looks for.
        for attempt in range(REQUEST_RETRIES):
            self._check_cancel()
            try:
                response = self._session.http.request(
                    "GET", url, params=params, proxies=self._session.proxies, timeout=30
                )
                if response.status_code == RATE_LIMITED_STATUS:
                    raise UploadError(SourceMessage("上传过于频繁，请稍后再试。"))
                response.raise_for_status()
                break
            except Exception as exc:
                if attempt + 1 >= REQUEST_RETRIES or not is_transient(exc):
                    raise
                self._sleep(attempt)
        data = response.json()
        if int(data.get("OK", 0)) != 1:
            raise UploadError(SourceMessage("B 站拒绝了上传请求：{message}", message=str(data.get("message") or data)))
        return UploadBucket(
            chunk_size=int(data["chunk_size"]),
            auth=str(data["auth"]),
            endpoint=str(data["endpoint"]),
            biz_id=int(data.get("biz_id") or 0),
            upos_uri=str(data["upos_uri"]),
        )

    def _open(self, bucket: UploadBucket) -> str:
        for attempt in range(REQUEST_RETRIES):
            self._check_cancel()
            try:
                response = self._upos("POST", bucket, f"{bucket.url}?uploads&output=json", timeout=60)
                break
            except Exception as exc:
                if attempt + 1 >= REQUEST_RETRIES or not is_transient(exc):
                    raise
                self._sleep(attempt)
        upload_id = str(response.json().get("upload_id") or "")
        if not upload_id:
            raise UploadError(SourceMessage("B 站未返回上传任务编号。"))
        return upload_id

    def _send_chunks(self, bucket: UploadBucket, upload_id: str, path: Path, size: int) -> list[dict[str, Any]]:
        chunk_size = max(1, bucket.chunk_size)
        count = max(1, math.ceil(size / chunk_size))
        progress = _Progress(size, self._progress_callback)

        def send(index: int) -> None:
            start = index * chunk_size
            length = min(chunk_size, size - start)
            params = {
                "partNumber": index + 1,
                "uploadId": upload_id,
                "chunk": index,
                "chunks": count,
                "size": length,
                "start": start,
                "end": start + length,
                "total": size,
            }
            for attempt in range(CHUNK_RETRIES):
                self._check_cancel()
                sent = 0

                def on_read(amount: int) -> None:
                    nonlocal sent
                    sent += amount
                    progress.add(amount)

                body = _ChunkBody(path, start, length, on_read, self._halted)
                try:
                    self._upos("PUT", bucket, bucket.url, params=params, data=body,
                               timeout=max(240, length // (40 * 1024)))
                    return
                except UploadCancelled:
                    raise
                except Exception as exc:
                    progress.add(-sent)
                    if attempt + 1 >= CHUNK_RETRIES or not is_transient(exc):
                        raise
                    self._sleep(attempt)
                finally:
                    body.close()

        with ThreadPoolExecutor(max_workers=min(self._concurrency, count),
                                thread_name_prefix="bili-upload") as pool:
            futures = [pool.submit(send, index) for index in range(count)]
            done, pending = wait(futures, return_when=FIRST_EXCEPTION)
            failed = next((future for future in done if future.exception() is not None), None)
            if failed is not None:
                self._abort.set()
                for future in pending:
                    future.cancel()
                error = failed.exception()
                if isinstance(error, UploadCancelled) or self._cancel.is_set():
                    raise UploadCancelled() from error
                raise UploadError(SourceMessage("视频分片上传失败：{error}", error=error)) from error
        return [{"partNumber": index + 1, "eTag": "etag"} for index in range(count)]

    def _complete(self, bucket: UploadBucket, upload_id: str, name: str, parts: list[dict[str, Any]]) -> None:
        params = {
            "output": "json",
            "name": name,
            "profile": UPLOAD_PROFILE,
            "uploadId": upload_id,
            "biz_id": bucket.biz_id,
        }
        for attempt in range(REQUEST_RETRIES):
            self._check_cancel()
            try:
                response = self._upos("POST", bucket, bucket.url, params=params, json={"parts": parts}, timeout=60)
                if int(response.json().get("OK", 0)) == 1:
                    return
                error: Exception = UploadError(SourceMessage("B 站未能合并视频分片。"))
            except UploadCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - retried if transient, then reported
                error = exc
            if attempt + 1 >= REQUEST_RETRIES or not is_transient(error):
                raise UploadError(SourceMessage("视频分片合并失败：{error}", error=error))
            self._sleep(attempt)

    def _upos(self, method: str, bucket: UploadBucket, url: str, **kwargs):
        headers = {"X-Upos-Auth": bucket.auth}
        data = kwargs.get("data")
        if data is not None and hasattr(data, "__len__"):
            headers["Content-Length"] = str(len(data))
        response = self._session.http.request(
            method, url, headers=headers, proxies=self._session.proxies, **kwargs
        )
        response.raise_for_status()
        return response
