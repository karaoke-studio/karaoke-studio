"""RFC 8032 vectors and signing helpers for Updater v2."""

from __future__ import annotations

import base64
import binascii
import hashlib

import pytest

from krok_helper.updater_v2 import ed25519, signing


def _hex(value: str) -> bytes:
    return binascii.unhexlify(value)


VECTORS = [
    (
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ),
    (
        "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        "72",
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
    ),
]


@pytest.mark.parametrize("seed_hex,public_hex,message_hex,signature_hex", VECTORS)
def test_ed25519_rfc8032_vectors(seed_hex, public_hex, message_hex, signature_hex) -> None:
    seed = _hex(seed_hex)
    public = _hex(public_hex)
    message = _hex(message_hex)
    signature = _hex(signature_hex)
    assert ed25519.public_key_from_seed(seed) == public
    assert ed25519.sign(message, seed) == signature
    assert ed25519.verify(public, signature, message)
    assert not ed25519.verify(public, signature, message + b"x")


def _sparkle_legacy_export(seed: bytes) -> bytes:
    """Sparkle's legacy 96-byte private key: clamped SHA-512(seed) + public key."""
    expanded = bytearray(hashlib.sha512(seed).digest())
    expanded[0] &= 248
    expanded[31] &= 63
    expanded[31] |= 64
    return bytes(expanded) + ed25519.public_key_from_seed(seed)


@pytest.mark.parametrize("seed_hex,public_hex,message_hex,signature_hex", VECTORS)
def test_sparkle_96_byte_key_signs_like_its_seed(seed_hex, public_hex, message_hex, signature_hex) -> None:
    legacy = _sparkle_legacy_export(_hex(seed_hex))
    public = _hex(public_hex)
    message = _hex(message_hex)
    assert len(legacy) == 96
    assert ed25519.sign(message, legacy) == _hex(signature_hex)

    # The same key as CI passes it: base64 text through the signing helpers.
    private = signing.private_key_bytes(base64.b64encode(legacy).decode("ascii"))
    assert signing.public_key_for_private(private) == public
    signature = signing.sign_manifest(message, private)
    signing.verify_manifest(message, signature, public)


def test_cryptography_reference_verifies_both_key_formats() -> None:
    serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")
    ed = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
    for index in range(16):
        key = ed.Ed25519PrivateKey.generate()
        seed = key.private_bytes(
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
        )
        public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        message = bytes(range(256)) * (index + 1)
        for private in (seed, _sparkle_legacy_export(seed)):
            assert signing.public_key_for_private(private) == public
            signature = ed25519.sign(message, private)
            assert signature == key.sign(message)
            key.public_key().verify(signature, message)
            assert ed25519.verify(public, key.sign(message), message)


def test_signature_helpers_round_trip_and_reject_tamper() -> None:
    seed = bytes(range(32))
    public = ed25519.public_key_from_seed(seed)
    raw = b'{"schema":2}'
    signature = signing.sign_manifest(raw, seed)
    signing.verify_manifest(raw, signature, public)
    with pytest.raises(signing.SignatureError):
        signing.verify_manifest(raw + b" ", signature, public)
    with pytest.raises(signing.SignatureError):
        signing.verify_manifest(raw, "not base64", public)


def test_missing_public_key_is_fail_closed(monkeypatch) -> None:
    monkeypatch.delenv("KROK_UPDATE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("KROK_SPARKLE_PUBLIC_ED_KEY", raising=False)
    monkeypatch.setattr(signing, "public_key_b64", lambda: "")
    with pytest.raises(signing.SignatureError):
        signing.verify_manifest(b"{}", "AAAA")
