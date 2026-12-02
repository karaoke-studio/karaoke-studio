"""Source-prefix URL handling and verified asset downloads for Updater v2."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Iterable
from urllib.parse import quote

from krok_helper.updater import http_client

_RELEASE_MARKERS = ("/releases/download/", "/download/")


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


def download_verified(
    dest: Path,
    candidates: Iterable[tuple[str, str]],
    expected_sha256: str,
    *,
    proxies: dict[str, str] | None,
    log: logging.Logger,
    expected_size: int | None = None,
) -> bool:
    """Download ``dest`` from the first candidate whose file hash matches."""
    expected = expected_sha256.lower()
    if dest.is_file():
        import hashlib

        digest = hashlib.sha256(dest.read_bytes()).hexdigest().lower()
        if digest == expected:
            log.info("[v2] 复用已校验文件 %s", dest.name)
            return True
        dest.unlink(missing_ok=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    seen: set[str] = set()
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
        )
        if not result.ok:
            log.warning("[v2][%s] 下载失败：%s", source_id, result.error)
            temporary.unlink(missing_ok=True)
            continue
        import hashlib

        digest = hashlib.sha256()
        with open(temporary, "rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest().lower() != expected:
            log.warning("[v2][%s] 哈希不匹配，换源重试", source_id)
            temporary.unlink(missing_ok=True)
            continue
        os.replace(temporary, dest)
        log.info("[v2] 已下载 %s（%d 字节）", dest.name, dest.stat().st_size)
        return True
    return False


__all__ = [
    "release_prefix",
    "asset_url",
    "candidates_for_asset",
    "download_verified",
]
