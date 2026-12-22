"""API key generation, hashing and verification (C7)."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime

from ..contracts.admin import ApiKeyRecord
from ..contracts.errors import GatewayError
from ..storage.base import Store
from ..storage.kv import KVStore

KEY_PREFIX = "sk-gw-"
TOUCH_INTERVAL_S = 60


def generate_api_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_api_key(raw: str, pepper: str) -> str:
    return hmac.new(pepper.encode(), raw.encode(), hashlib.sha256).hexdigest()


def key_prefix(raw: str) -> str:
    return raw[:12]


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


async def verify_api_key(
    raw: str, store: Store, pepper: str, now: datetime | None = None,
    kv: KVStore | None = None,
) -> ApiKeyRecord:
    """Resolve a raw key to its record or raise GatewayError (401)."""
    now = _aware(now or datetime.now(UTC))
    if not raw.startswith(KEY_PREFIX):
        raise GatewayError("invalid_api_key", "Invalid API key")
    digest = hash_api_key(raw, pepper)
    rec = await store.api_keys.get_by_hash(digest)
    if rec is None or not hmac.compare_digest(rec.key_hash, digest):
        raise GatewayError("invalid_api_key", "Invalid API key")
    if rec.status == "revoked" or rec.revoked_at is not None:
        raise GatewayError("key_revoked", "API key has been revoked")
    if rec.status == "expired" or (rec.expires_at and _aware(rec.expires_at) <= now):
        raise GatewayError("key_expired", "API key has expired")
    # Throttle last_used writes to <=1/min/key (repo may also throttle).
    if kv is None or await kv.set_nx(f"apikey:touch:{rec.id}", "1", TOUCH_INTERVAL_S):
        await store.api_keys.touch(rec.id, now)
    return rec
