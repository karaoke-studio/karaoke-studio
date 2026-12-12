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


def test_successful_download_is_truthy(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"

    def fake(url, dest_path, **kwargs):
        Path(dest_path).write_bytes(_payload())
        return http_client.HttpResult(ok=True, status=200, file_path=str(dest_path))

    monkeypatch.setattr(net.http_client, "download", fake)

    result = net.download_verified(
        dest, [("github", "https://example.invalid/ok")], _digest(), proxies=None, log=LOG
    )

    assert result
    assert dest.read_bytes() == _payload()


def test_missing_asset_is_permanent(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"

    def fake(url, dest_path, **kwargs):
        return http_client.HttpResult(ok=False, status=404, error="HTTP 404")

    monkeypatch.setattr(net.http_client, "download", fake)

    result = net.download_verified(
        dest, [("github", "https://example.invalid/gone")], _digest(), proxies=None, log=LOG
    )

    assert not result
    # A removed asset cannot be fixed by a retry, so the runner skips its
    # retry passes and falls back to the full package immediately.
    assert result.retryable is False


def test_network_error_is_retryable(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"

    def fake(url, dest_path, **kwargs):
        return http_client.HttpResult(ok=False, status=0, error="connection reset")

    monkeypatch.setattr(net.http_client, "download", fake)

    result = net.download_verified(
        dest, [("github", "https://example.invalid/flaky")], _digest(), proxies=None, log=LOG
    )

    assert not result
    assert result.retryable is True


def test_hash_mismatch_is_retryable(tmp_path, monkeypatch):
    dest = tmp_path / "pack.zip"

    def fake(url, dest_path, **kwargs):
        Path(dest_path).write_bytes(b"corrupted transfer")
        return http_client.HttpResult(ok=True, status=200, file_path=str(dest_path))

    monkeypatch.setattr(net.http_client, "download", fake)

    result = net.download_verified(
        dest, [("github", "https://example.invalid/bad-hash")], _digest(), proxies=None, log=LOG
    )

    assert not result
    assert result.retryable is True
