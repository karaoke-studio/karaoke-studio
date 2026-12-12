"""Failure classification for verified v2 downloads (source order unchanged)."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from krok_helper.updater import http_client
from krok_helper.updater_v2 import net

LOG = logging.getLogger("tests.v2-net")


def _payload() -> bytes:
    return b"delta pack"


def _digest() -> str:
    return hashlib.sha256(_payload()).hexdigest()


def _download(dest: Path, **kwargs):
    return net.download_verified(
        dest,
        [("github", "https://example.invalid/asset")],
        _digest(),
        proxies=None,
        log=LOG,
        **kwargs,
    )


def _failing(**result_kwargs):
    def fake(url, dest_path, **kwargs):
        return http_client.HttpResult(ok=False, **result_kwargs)

    return fake


def test_successful_download_is_truthy(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"

    def fake(url, dest_path, **kwargs):
        Path(dest_path).write_bytes(_payload())
        return http_client.HttpResult(ok=True, status=200, file_path=str(dest_path))

    monkeypatch.setattr(net.http_client, "download", fake)

    result = _download(dest)

    assert result
    assert result.cancelled is False
    assert dest.read_bytes() == _payload()


def test_downloads_use_a_short_connect_timeout(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"
    seen: dict[str, object] = {}

    def fake(url, dest_path, **kwargs):
        seen.update(kwargs)
        Path(dest_path).write_bytes(_payload())
        return http_client.HttpResult(ok=True, status=200, file_path=str(dest_path))

    monkeypatch.setattr(net.http_client, "download", fake)

    assert _download(dest)
    # A blocked CDN or a dead proxy must fail in seconds, not stack the 10 s
    # default handshake across every source and retry pass.
    assert seen["timeout"] == (net.CONNECT_TIMEOUT_SECONDS, http_client.DEFAULT_TIMEOUT[1])
    assert net.CONNECT_TIMEOUT_SECONDS <= 3.0


def test_missing_asset_is_permanent(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"

    monkeypatch.setattr(
        net.http_client, "download", _failing(status=404, error="HTTP 404", kind="http")
    )

    result = _download(dest)

    assert not result
    # A removed asset cannot be fixed by a retry, so the runner skips its
    # retry passes and falls back to the full package immediately.
    assert result.retryable is False
    assert result.cancelled is False


def test_http_error_is_not_retried(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"

    monkeypatch.setattr(
        net.http_client, "download", _failing(status=503, error="HTTP 503", kind="http")
    )

    result = _download(dest)

    assert not result
    # Only network-layer failures are retryable; an HTTP error already got its
    # own retries inside the HTTP client.
    assert result.retryable is False


def test_network_error_is_retryable(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"

    monkeypatch.setattr(
        net.http_client, "download", _failing(status=0, error="connection reset", kind="network")
    )

    result = _download(dest)

    assert not result
    assert result.retryable is True


def test_write_error_is_not_retryable(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"

    monkeypatch.setattr(
        net.http_client, "download", _failing(status=0, error="写文件失败: 磁盘已满", kind="write")
    )

    result = _download(dest)

    assert not result
    assert result.retryable is False


def test_hash_mismatch_is_retryable(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"

    def fake(url, dest_path, **kwargs):
        Path(dest_path).write_bytes(b"corrupted transfer")
        return http_client.HttpResult(ok=True, status=200, file_path=str(dest_path))

    monkeypatch.setattr(net.http_client, "download", fake)

    result = _download(dest)

    assert not result
    assert result.retryable is True


def test_cancelled_download_is_reported_as_cancelled(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"

    monkeypatch.setattr(
        net.http_client, "download", _failing(error="用户取消", kind="cancel")
    )

    result = _download(dest)

    assert not result
    assert result.cancelled is True
    assert result.retryable is False


def test_cancel_is_honoured_before_the_first_request(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"
    calls: list[str] = []

    monkeypatch.setattr(
        net.http_client, "download", lambda url, *a, **k: calls.append(url)
    )

    result = _download(dest, cancel_check=lambda: True)

    assert not result
    assert result.cancelled is True
    assert calls == []


def test_failure_detail_is_logged(tmp_path, monkeypatch, caplog):
    dest = tmp_path / "pack.zip"
    log = logging.getLogger("tests.v2-net.detail")
    log.setLevel(logging.WARNING)

    monkeypatch.setattr(
        net.http_client, "download", _failing(status=404, error="HTTP 404", kind="http")
    )

    with caplog.at_level(logging.WARNING, logger=log.name):
        result = net.download_verified(
            dest,
            [("github", "https://example.invalid/gone")],
            _digest(),
            proxies=None,
            log=log,
        )

    assert result.detail == "github: HTTP 404"
    # Every failure reaches the log; the user only sees the generic status.
    assert "HTTP 404" in caplog.text
    assert "下载最终失败" in caplog.text
