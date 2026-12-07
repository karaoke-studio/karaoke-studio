"""Discover and authenticate the v2 manifest before incremental planning."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from krok_helper.updater import http_client

from . import signing
from .manifest import ManifestError, V2Manifest, parse_manifest, platform_key
from .net import asset_url, release_prefix

V2_MANIFEST_SUFFIX = "-v2.json"
V2_SIGNATURE_SUFFIX = ".sig"
UPDATE_SOURCE_VERSION_ENV = "KROK_UPDATE_SOURCE_VERSION"
FULL_ONLY_TAG_ENV = "KROK_UPDATE_FULL_ONLY_TAG"
#: Directory holding a manifest already fetched by the parent process (e.g. the
#: Updater self-update handoff).  Signature verification still applies.
MANIFEST_CACHE_ENV = "KROK_UPDATER_MANIFEST_CACHE"


class DiscoveryError(RuntimeError):
    """The v2 manifest exists but cannot be trusted."""


@dataclass(frozen=True)
class Discovery:
    manifest: V2Manifest
    raw: bytes
    signature: str
    source_id: str
    prefix: str
    manifest_asset: str
    signature_asset: str


def manifest_asset_name(asset_name: str) -> str:
    """``KaraokeStudio-windows.zip`` -> ``KaraokeStudio-windows-v2.json``."""
    if asset_name.endswith(".zip"):
        return asset_name[: -len(".zip")] + V2_MANIFEST_SUFFIX
    if asset_name.endswith(".tar.xz"):
        return asset_name[: -len(".tar.xz")] + V2_MANIFEST_SUFFIX
    return asset_name + V2_MANIFEST_SUFFIX


def local_version_from_env(default: str = "") -> str:
    return os.environ.get(UPDATE_SOURCE_VERSION_ENV, "").strip() or default


def _proxies(proxy_url: str) -> dict[str, str] | None:
    return {"http": proxy_url, "https": proxy_url} if proxy_url else None


def _flatten_urls(args) -> list[tuple[str, str]]:
    urls = getattr(args, "urls", None) or []
    return [(str(source), str(url)) for source, url in urls]


def _try_manifest_at(
    source_id: str,
    manifest_url: str,
    *,
    asset_name: str,
    proxies: dict[str, str] | None,
    log: logging.Logger,
) -> Discovery | None:
    signature_url = manifest_url[: -len(asset_name)] + asset_name + V2_SIGNATURE_SUFFIX
    manifest_result = http_client.get_bytes(manifest_url, proxies=proxies, timeout=(5, 20))
    if not manifest_result.ok:
        if manifest_result.status == 404:
            log.info("[v2][%s] 无 v2 清单（HTTP 404）", source_id)
        else:
            log.warning("[v2][%s] 拉取 v2 清单失败：%s", source_id, manifest_result.error)
        return None
    raw = manifest_result.body
    if not isinstance(raw, (bytes, bytearray)):
        log.warning("[v2][%s] v2 清单响应不是字节", source_id)
        return None
    signature_result = http_client.get_bytes(signature_url, proxies=proxies, timeout=(5, 20))
    if not signature_result.ok:
        raise DiscoveryError(f"v2 清单已存在但签名拉取失败：{signature_result.error}")
    signature = signature_result.body
    if not isinstance(signature, (bytes, bytearray)):
        raise DiscoveryError("v2 清单签名为空")
    try:
        manifest = parse_manifest(bytes(raw), signature=bytes(signature).decode("ascii"),
                                  expected_platform=platform_key())
    except (ManifestError, signing.SignatureError, UnicodeDecodeError) as exc:
        raise DiscoveryError(f"v2 清单校验失败：{exc}") from exc
    prefix = release_prefix(manifest_url) or manifest_url.rsplit("/", 1)[0] + "/"
    log.info("[v2] 已获取签名清单 v%s（%s）", manifest.version, source_id)
    return Discovery(
        manifest=manifest,
        raw=bytes(raw),
        signature=bytes(signature).decode("ascii"),
        source_id=source_id,
        prefix=prefix,
        manifest_asset=asset_name,
        signature_asset=asset_name + V2_SIGNATURE_SUFFIX,
    )


def _discover_from_cache(args, asset_name: str, log: logging.Logger) -> Discovery | None:
    """Reuse a manifest already fetched by the parent process (self-update).

    The cache is plain data on disk, so the signature is verified exactly as for
    a network response; an unreadable or untrusted cache simply falls through to
    the normal download path.
    """
    directory = os.environ.get(MANIFEST_CACHE_ENV, "").strip()
    tag = str(getattr(args, "target_tag", "") or "")
    if not directory or not tag:
        return None
    json_path = Path(directory) / f"{tag}.json"
    sig_path = Path(directory) / f"{tag}.sig"
    try:
        raw = json_path.read_bytes()
        signature = sig_path.read_text(encoding="ascii")
    except OSError:
        return None
    try:
        manifest = parse_manifest(raw, signature=signature, expected_platform=platform_key())
    except (ManifestError, signing.SignatureError, UnicodeDecodeError) as exc:
        log.info("[v2] 忽略不可信的清单缓存：%s", exc)
        return None
    urls = _flatten_urls(args)
    source_id = "cache"
    prefix = ""
    if urls:
        source_id = urls[0][0]
        prefix = release_prefix(asset_url(urls[0][1], tag, asset_name)) or ""
    log.info("[v2] 复用父进程已校验的清单缓存（v%s）", manifest.version)
    return Discovery(
        manifest=manifest,
        raw=raw,
        signature=signature,
        source_id=source_id,
        prefix=prefix,
        manifest_asset=asset_name,
        signature_asset=asset_name + V2_SIGNATURE_SUFFIX,
    )


def discover(args, log: logging.Logger) -> Discovery:
    """Return the signed v2 manifest or raise :class:`DiscoveryError`.

    Missing v2 assets (HTTP 404 from every source) are reported as
    :class:`DiscoveryError` with ``not_found`` semantics by the caller; we use
    the ``v2_missing`` marker on the exception message to distinguish it.
    """
    if not signing.public_key_b64():
        raise DiscoveryError("not_found: 当前更新器未内置 v2 更新公钥")
    asset_name = manifest_asset_name(str(getattr(args, "asset_name", "")))
    if not asset_name or asset_name == V2_MANIFEST_SUFFIX:
        raise DiscoveryError("not_found: 无法从资产名派生 v2 清单名")
    cached = _discover_from_cache(args, asset_name, log)
    if cached is not None:
        return cached
    proxies = _proxies(str(getattr(args, "proxy_url", "") or ""))
    errors: list[str] = []
    attempted = 0
    for source_id, base_url in _flatten_urls(args):
        url = asset_url(base_url, str(getattr(args, "target_tag", "")), asset_name)
        attempted += 1
        try:
            found = _try_manifest_at(source_id, url, asset_name=asset_name, proxies=proxies, log=log)
        except DiscoveryError as exc:
            errors.append(str(exc))
            continue
        if found is not None:
            return found
    if errors:
        raise DiscoveryError("; ".join(errors))
    if attempted:
        raise DiscoveryError("not_found: 所有源均无 v2 清单")
    raise DiscoveryError("not_found: 没有可用的下载源")


def legacy_stub(discovery: Discovery) -> dict[str, Any]:
    """Adapt a v2 manifest into the legacy shape consumed by SUG's run loop."""
    manifest = discovery.manifest
    import hashlib

    manifest_sha = hashlib.sha256(discovery.raw).hexdigest().lower()
    return {
        "schema": 1,
        "version": manifest.version,
        "parts": {
            "v2": {
                "asset": discovery.manifest_asset,
                "sha256": manifest_sha,
                "size": len(discovery.raw),
                "targets": [],
            }
        },
        "full": {"asset": manifest.full.asset, "sha256": manifest.full.sha256, "size": manifest.full.size},
        "_v2": discovery,
        "_url_prefix": discovery.prefix,
        "_source_id": discovery.source_id,
    }


__all__ = [
    "V2_MANIFEST_SUFFIX",
    "V2_SIGNATURE_SUFFIX",
    "UPDATE_SOURCE_VERSION_ENV",
    "FULL_ONLY_TAG_ENV",
    "DiscoveryError",
    "Discovery",
    "manifest_asset_name",
    "local_version_from_env",
    "discover",
    "legacy_stub",
]
