"""Authenticated encryption for secrets at rest (AES-256-GCM) with key rotation.

Token format: ``gwe1.<key_id>.<base64url(nonce || ciphertext+tag)>``. The key id prefix lets
decrypt pick the right key after rotation: add a new active key, keep old ones in the
keyring for decryption only, then call ``reencrypt`` on stored tokens. ``aad`` (e.g.
``"byok:{tenant}:{provider}"``) binds a ciphertext to its context so rows cannot be swapped.

Master key material is any string/bytes (typically resolved from a secret reference); it is
stretched with HKDF-SHA256 to a 256-bit key. Plaintext / key material is never logged.

Usage by other modules::

    from gateway.security.crypto import encrypt, decrypt
    token = encrypt("s3cret", "ctx:abc")
    decrypt(token, "ctx:abc")

The module-level functions use the process keyring (``get_keyring``); call
``set_keyring(Keyring(...))`` to configure it explicitly (the app does this at startup).
"""
from __future__ import annotations

import base64
import os
import re
import threading

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PREFIX = "gwe1"
_KID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
DEV_MASTER_KEY = "dev-only-master-key-do-not-use-in-prod"


class CryptoError(Exception):
    """Encryption/decryption failure. Messages never contain key or plaintext material."""


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _derive(material: str | bytes) -> bytes:
    raw = material.encode() if isinstance(material, str) else material
    if not raw:
        raise CryptoError("empty master key")
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"llm-gateway-crypto-v1",
                info=b"aes-256-gcm").derive(raw)


class Keyring:
    """Active key encrypts; every key in the ring can decrypt."""

    def __init__(self, keys: dict[str, str | bytes], active: str) -> None:
        if active not in keys:
            raise CryptoError("active key id not in keyring")
        for kid in keys:
            if not _KID.match(kid):
                raise CryptoError("invalid key id")
        self._keys = {kid: AESGCM(_derive(m)) for kid, m in keys.items()}
        self.active = active

    @property
    def key_ids(self) -> list[str]:
        return sorted(self._keys)

    def encrypt(self, plaintext: str, aad: str = "") -> str:
        nonce = os.urandom(12)
        ct = self._keys[self.active].encrypt(nonce, plaintext.encode(), aad.encode())
        return f"{PREFIX}.{self.active}.{_b64e(nonce + ct)}"

    def key_id_of(self, token: str) -> str:
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != PREFIX:
            raise CryptoError("malformed token")
        return parts[1]

    def decrypt(self, token: str, aad: str = "") -> str:
        kid = self.key_id_of(token)
        key = self._keys.get(kid)
        if key is None:
            raise CryptoError("unknown key id")
        try:
            blob = _b64d(token.split(".")[2])
            if len(blob) < 28:
                raise CryptoError("malformed token")
            return key.decrypt(blob[:12], blob[12:], aad.encode()).decode()
        except (InvalidTag, ValueError):
            raise CryptoError("decryption failed") from None

    def needs_rotation(self, token: str) -> bool:
        return self.key_id_of(token) != self.active

    def reencrypt(self, token: str, aad: str = "") -> str:
        """Decrypt with whichever key sealed it and seal again with the active key."""
        return self.encrypt(self.decrypt(token, aad), aad)


_lock = threading.Lock()
_ring: Keyring | None = None


def set_keyring(ring: Keyring | None) -> None:
    global _ring
    with _lock:
        _ring = ring


def get_keyring() -> Keyring:
    """Process keyring. Falls back to env (GATEWAY_MASTER_KEY[_ID]) then, only in a dev
    environment, a fixed dev key."""
    global _ring
    with _lock:
        if _ring is None:
            key = os.environ.get("GATEWAY_MASTER_KEY")
            if not key:
                env = os.environ.get("ENVIRONMENT", "development").strip().lower()
                if env not in {"development", "local", "test"} or os.environ.get("VERCEL"):
                    raise CryptoError("GATEWAY_MASTER_KEY is not configured")
                key = DEV_MASTER_KEY
            kid = os.environ.get("GATEWAY_MASTER_KEY_ID", "k1")
            _ring = Keyring({kid: key}, kid)
        return _ring


def encrypt(plaintext: str, aad: str = "") -> str:
    return get_keyring().encrypt(plaintext, aad)


def decrypt(token: str, aad: str = "") -> str:
    return get_keyring().decrypt(token, aad)


def mask_last4(value: str) -> str:
    """'sk-abcdef1234' -> '****1234' (fully masked when too short to reveal safely)."""
    return "****" + value[-4:] if len(value) >= 12 else "****"


def configure_from_settings(settings) -> Keyring | None:
    """Build the process keyring from Settings (master key may have been a secret ref that
    Settings already resolved). Returns None when unconfigured outside dev (BYOK disabled)."""
    from ..secrets import SecretError, get_resolver

    material = settings.master_key
    if not material:
        if not settings.allows_dev_secrets:
            set_keyring(None)
            return None
        material = DEV_MASTER_KEY
    keys = {settings.master_key_id: material}
    for part in (settings.master_keys_previous or "").split(","):
        kid, sep, ref = part.strip().partition("=")
        if sep and kid and ref:
            try:
                keys[kid.strip()] = get_resolver().resolve(ref.strip())
            except SecretError:
                continue  # an unavailable retired key only blocks rows sealed with it
    ring = Keyring(keys, settings.master_key_id)
    set_keyring(ring)
    return ring
