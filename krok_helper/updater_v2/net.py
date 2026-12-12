"""Source-prefix URL handling and verified asset downloads for Updater v2."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import quote

from krok_helper.updater import http_client

from .hashing import sha256_file

_RELEASE_MARKERS = ("/releases/download/", "/download/")


@dataclass(frozen=True)
class DownloadResult:
    """Outcome of :func:`download_verified`.

    Truthy only when the asset is on disk and its hash matched.  ``retryable``
    is advisory: it tells the retry loop whether another pass could plausibly
    help, without changing the candidate order or the hash checks.
    """

    ok: bool
    retryable: bool = False
    detail: str = ""

    def __bool__(self) -> bool:
        return self.ok


def _is_transient_status(status: int) -> bool:
    """``status == 0`` means no HTTP response at all (network/proxy error)."""
    return status == 0 or status in (403, 408, 429) or status >= 500


def proxies_for(proxy_url: str) -> dict[str, str] | None:
    """Return the requests proxies mapping for a single proxy URL."""
    return {"http": proxy_url, "https": proxy_url} if proxy_url else None


def release_prefix(url: str) -> str | None:
    """Return the directory part of a release asset URL, dropping the tag."""
    for marker in _RELEASE_MARKERS:
        position = url.find(marker)
        if position < 0:
            continue
        head = url[: position + len(marker)]
        rest = url[position + len(marker):]
        parts = rest.split("/", 1)
        if len(parts) == 2 and parts[0]:
            return head
    return None


def asset_url(url: str, tag: str, asset_name: str) -> str:
    """Build the URL of another asset in the release identified by ``tag``."""
    prefix = release_prefix(url)
    if prefix is not None:
        return f"{prefix}{quote(tag, safe='')}/{quote(asset_name, safe='')}"
    # Local test servers and mirror roots are treated as a flat directory.
    return f"{url.rsplit('/', 1)[0]}/{quote(asset_name, safe='')}"


def candidates_for_asset(
    urls: Iterable[tuple[str, str]],
    tag: str,
    asset_name: str,
    *,
    preferred_source: str = "",
    preferred_prefix: str = "",
) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    if preferred_prefix:
        url = f"{preferred_prefix.rstrip('/')}/{quote(asset_name, safe='')}"
        result.append((preferred_source or "primary", url))
        seen.add(url)
    base_urls = list(urls)
    if preferred_source:
        base_urls.sort(key=lambda item: item[0] != preferred_source)
    for source_id, base in base_urls:
        url = asset_url(base, tag, asset_name)
        if url not in seen:
            seen.add(url)
            result.append((source_id, url))
    return result


def progress_logger(log, template: str, *, unit: float = 1024 * 1024):
    """Return a ``report(done, total)`` callback that logs every 5 %.

    The Updater window drives its progress ring from ``NN%`` in log lines and
    its status text from keywords such as 下载, so plain log records are enough.
    ``template`` takes ``percent, done / unit, total / unit``.  Reports never go
    backwards: a retry from another source restarts the byte count, and the
    ring must not jump back with it.
    """
    last = -5

    def report(done: int, total: int) -> None:
        nonlocal last
        if total <= 0:
            return
        percent = max(0, min(100, int(done * 100 / total)))
        if percent >= last + 5 or (percent == 100 and last != 100):
            last = percent
            log.info(template, percent, done / unit, total / unit)

    return report


def download_verified(
    dest: Path,
    candidates: Iterable[tuple[str, str]],
    expected_sha256: str,
    *,
    proxies: dict[str, str] | None,
    log: logging.Logger,
    expected_size: int | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> DownloadResult:
    """Download ``dest`` from the first candidate whose file hash matches.

    ``progress_cb(done, total)`` is forwarded to the HTTP client for callers that
    show download progress (the Updater self-update preflight).
    ``cancel_check`` lets a concurrent chain download stop its siblings when one
    hop already failed and the caller is about to fall back to the full package.

    The result is truthy only on success.  ``retryable`` says whether trying the
    whole candidate list again could plausibly help: network errors, 5xx,
    408/429 and hash mismatches are transient, while a missing asset (404) or a
    rejected request is not — the concurrent retry loop uses this flag so a
    permanent failure falls back to the full package without wasting passes.
    """
    expected = expected_sha256.lower()
    if dest.is_file():
        if sha256_file(dest) == expected:
            log.info("[v2] 复用已校验文件 %s", dest.name)
            return DownloadResult(True)
        dest.unlink(missing_ok=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    seen: set[str] = set()
    retryable = False
    last_error = ""
    for source_id, url in candidates:
        if url in seen:
            continue
        seen.add(url)
        temporary = dest.with_name(dest.name + ".part")
        temporary.unlink(missing_ok=True)
        log.info("[v2][%s] 下载 %s", source_id, url)
        result = http_client.download(
            url,
            str(temporary),
            proxies=proxies,
            expected_size=expected_size,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
        )
        if not result.ok:
            last_error = f"{source_id}: {result.error}"
            retryable = retryable or _is_transient_status(result.status)
            log.warning("[v2][%s] 下载失败：%s", source_id, result.error)
            temporary.unlink(missing_ok=True)
            continue
        if sha256_file(temporary) != expected:
            # A truncated/corrupted transfer is worth another pass.
            retryable = True
            last_error = f"{source_id}: 哈希不匹配"
            log.warning("[v2][%s] 哈希不匹配，换源重试", source_id)
            temporary.unlink(missing_ok=True)
            continue
        os.replace(temporary, dest)
        log.info("[v2] 已下载 %s（%d 字节）", dest.name, dest.stat().st_size)
        return DownloadResult(True)
    return DownloadResult(False, retryable=retryable, detail=last_error)


__all__ = [
    "DownloadResult",
    "release_prefix",
    "asset_url",
    "candidates_for_asset",
    "proxies_for",
    "download_verified",
    "progress_logger",
]
