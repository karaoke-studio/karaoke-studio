"""Ed25519 trust anchor and manifest signature helpers for Updater v2.

The release pipeline reuses the Sparkle EdDSA key pair
(``KROK_SPARKLE_PUBLIC_ED_KEY`` / ``KROK_SPARKLE_PRIVATE_ED_KEY``) when it is
available.  Sparkle signs raw file bytes with Ed25519, so the same key can sign
the v2 manifest bytes without any format conversion.

The public key is baked into the standalone Updater.exe at build time by
``build_updater.py`` (``public_key.txt`` next to this module).  Source runs and
tests may override it with ``KROK_UPDATE_PUBLIC_KEY``.  When no key is
configured the v2 path is disabled and the updater falls back to the full
package, which is the safe default for a build that cannot authenticate
manifests.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path

from . import ed25519


class SignatureError(ValueError):
    """The manifest signature is missing, malformed or does not verify."""


def _decode_b64(value: str, what: str) -> bytes:
    try:
        return base64.b64decode(value.strip(), validate=True)
    except (ValueError, TypeError) as exc:
        raise SignatureError(f"{what}不是合法的 Base64") from exc


def public_key_b64() -> str:
    """Return the configured trust anchor, or an empty string when unavailable."""
    for variable in ("KROK_UPDATE_PUBLIC_KEY", "KROK_SPARKLE_PUBLIC_ED_KEY"):
        value = os.environ.get(variable, "").strip()
        if value:
            return value
    path = Path(__file__).with_name("public_key.txt")
    try:
        value = path.read_text(encoding="ascii").strip()
    except OSError:
        return ""
    return value


def public_key_bytes() -> bytes | None:
    value = public_key_b64()
    if not value:
        return None
    decoded = _decode_b64(value, "更新公钥")
    if len(decoded) != 32:
        raise SignatureError("更新公钥不是 32 字节的 Ed25519 公钥")
    return decoded


def private_key_bytes(value: str) -> bytes:
    raw = _decode_b64(value, "更新私钥")
    if len(raw) not in (32, 96):
        raise SignatureError("更新私钥必须是 32 字节种子或 96 字节 Sparkle 导出")
    return raw


def verify_manifest(raw: bytes, signature_text: str, public_key: bytes | None = None) -> None:
    """Raise :class:`SignatureError` unless ``raw`` carries a valid signature."""
    key = public_key if public_key is not None else public_key_bytes()
    if not key:
        raise SignatureError("当前更新器未内置更新公钥，无法校验 v2 清单")
    signature = _decode_b64(signature_text, "清单签名")
    if len(signature) != 64:
        raise SignatureError("清单签名不是 64 字节的 Ed25519 签名")
    if not ed25519.verify(key, signature, raw):
        raise SignatureError("v2 清单签名校验失败")


def signature_text(signature: bytes) -> str:
    return base64.b64encode(signature).decode("ascii") + "\n"


def sign_manifest(raw: bytes, private_key: bytes) -> str:
    return signature_text(ed25519.sign(raw, private_key))


def public_key_for_private(private_key: bytes) -> bytes:
    if len(private_key) == 96:
        return private_key[64:]
    return ed25519.public_key_from_seed(private_key)


__all__ = [
    "SignatureError",
    "public_key_b64",
    "public_key_bytes",
    "private_key_bytes",
    "verify_manifest",
    "signature_text",
    "sign_manifest",
    "public_key_for_private",
]
