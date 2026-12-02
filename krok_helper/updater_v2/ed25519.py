"""Minimal pure-Python Ed25519 (RFC 8032) implementation.

The standalone updater must verify update-manifest signatures without adding a
cryptography runtime dependency.  This module implements only what the updater
needs: derive a public key from a 32-byte seed, sign a message and verify a
signature.  It is a direct, readable transcription of the RFC 8032 reference
implementation; do not optimise it with variable-time tricks.

The updater only uses ``verify``.  ``sign`` is used by the release script and
tests, and runs on release machines, never in the installed application.
"""

from __future__ import annotations

import hashlib

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)

# Extended coordinates (X, Y, Z, T) with x = X/Z, y = Y/Z, x*y = T/Z.
_Point = tuple[int, int, int, int]


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _modp_inv(x: int) -> int:
    return pow(x, _P - 2, _P)


def _recover_x(y: int, sign: int) -> int | None:
    if y >= _P:
        return None
    xx = (y * y - 1) * _modp_inv(_D * y * y + 1)
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = (x * _I) % _P
    if (x * x - xx) % _P != 0:
        return None
    if x % 2 != sign:
        x = _P - x
    return x


def _point_add(p: _Point, q: _Point) -> _Point:
    a = (p[1] - p[0]) * (q[1] - q[0]) % _P
    b = (p[1] + p[0]) * (q[1] + q[0]) % _P
    c = 2 * p[3] * q[3] * _D % _P
    d = 2 * p[2] * q[2] % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _point_mul(scalar: int, point: _Point) -> _Point:
    if scalar == 0:
        return (0, 1, 1, 0)
    q = _point_mul(scalar // 2, point)
    q = _point_add(q, q)
    if scalar & 1:
        q = _point_add(q, point)
    return q


def _point_compress(point: _Point) -> bytes:
    z_inv = _modp_inv(point[2])
    x = point[0] * z_inv % _P
    y = point[1] * z_inv % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _point_decompress(data: bytes) -> _Point | None:
    if len(data) != 32:
        return None
    value = int.from_bytes(data, "little")
    sign = value >> 255
    y = value & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


def _base_point() -> _Point:
    y = 4 * _modp_inv(5) % _P
    x = _recover_x(y, 0)
    if x is None:  # pragma: no cover - mathematical invariant
        raise RuntimeError("Ed25519 base point is invalid")
    return (x, y, 1, x * y % _P)


_G = _base_point()


def public_key_from_seed(seed: bytes) -> bytes:
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be 32 bytes")
    digest = _sha512(seed)
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    return _point_compress(_point_mul(scalar, _G))


def sign(message: bytes, private_key: bytes) -> bytes:
    """Sign ``message`` with a 32-byte Ed25519 seed and return 64 raw bytes."""
    if len(private_key) == 96:
        # Sparkle legacy export: expanded secret scalar + prefix + public key.
        expanded = private_key[:64]
        public = private_key[64:]
        az = expanded
    elif len(private_key) == 32:
        az = _sha512(private_key)
        public = public_key_from_seed(private_key)
    else:
        raise ValueError("Ed25519 private key must be a 32-byte seed or 96-byte export")
    scalar = int.from_bytes(az[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    r = int.from_bytes(_sha512(az[32:] + message), "little") % _L
    r_encoded = _point_compress(_point_mul(r, _G))
    h = int.from_bytes(_sha512(r_encoded + public + message), "little") % _L
    s = (r + h * scalar) % _L
    return r_encoded + int.to_bytes(s, 32, "little")


def verify(public_key: bytes, signature: bytes, message: bytes) -> bool:
    """Return whether ``signature`` is a valid Ed25519 signature of ``message``."""
    if len(public_key) != 32 or len(signature) != 64:
        return False
    a = _point_decompress(public_key)
    if a is None:
        return False
    r_encoded = signature[:32]
    r = _point_decompress(r_encoded)
    if r is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    h = int.from_bytes(_sha512(r_encoded + public_key + message), "little") % _L
    lhs = _point_mul(s, _G)
    rhs = _point_add(r, _point_mul(h, a))
    return _point_compress(lhs) == _point_compress(rhs)


__all__ = ["public_key_from_seed", "sign", "verify"]
