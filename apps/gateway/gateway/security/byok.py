"""UC56 BYOK runtime: per-request tenant provider keys.

``bind_tenant_keys`` (called once identity is established) loads the tenant's active keys,
decrypts them and publishes them in a ContextVar; ``ProviderFactory.get`` consults that
ContextVar so a tenant key wins over the platform key. Decrypted values live only in
memory (short TTL cache) and are registered with the log redactor. Failures to decrypt
(e.g. retired master key) fall back to the platform key and are never fatal.
"""
from __future__ import annotations

import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from ..secrets import get_resolver
from .crypto import CryptoError, get_keyring

log = logging.getLogger("gateway.byok")

CACHE_TTL_S = 30.0
BYOK_PROVIDERS = ("openai", "anthropic", "gemini", "mistral", "groq", "together",
                  "azure_openai")


@dataclass(frozen=True)
class TenantKey:
    tenant_id: str
    provider: str
    api_key: str = field(repr=False)  # never in repr/logs
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        import hashlib
        return hashlib.sha256(self.api_key.encode()).hexdigest()[:12]


tenant_keys_var: ContextVar[dict[str, TenantKey] | None] = ContextVar("tenant_keys", default=None)

_cache: dict[str, tuple[float, dict[str, TenantKey]]] = {}


def aad_for(tenant_id: str, provider: str) -> str:
    return f"byok:{tenant_id}:{provider}"


def invalidate(tenant_id: str | None = None) -> None:
    if tenant_id is None:
        _cache.clear()
    else:
        _cache.pop(tenant_id, None)


async def load_tenant_keys(store: Any, tenant_id: str) -> dict[str, TenantKey]:
    hit = _cache.get(tenant_id)
    if hit and time.monotonic() - hit[0] < CACHE_TTL_S:
        return hit[1]
    repo = getattr(store, "byok", None)
    keys: dict[str, TenantKey] = {}
    if repo is not None:
        try:
            ring = get_keyring()
            for row in await repo.list(tenant_id):
                if row["status"] != "active":
                    continue
                try:
                    plain = ring.decrypt(row["ciphertext"], aad_for(tenant_id, row["provider"]))
                except CryptoError:
                    log.warning("byok decrypt failed tenant=%s provider=%s",
                                tenant_id, row["provider"])
                    continue
                get_resolver().register_secret(plain)
                keys[row["provider"]] = TenantKey(tenant_id, row["provider"], plain,
                                                  row.get("extra") or {})
        except CryptoError:
            keys = {}
        except Exception:  # noqa: BLE001 - e.g. table missing on an old DB; never break chat
            log.warning("byok lookup failed tenant=%s", tenant_id)
            keys = {}
    _cache[tenant_id] = (time.monotonic(), keys)
    return keys


async def bind_tenant_keys(request: Any, identity: Any) -> None:
    """Publish the caller tenant's BYOK keys for the rest of this request."""
    store = getattr(request.app.state, "store", None)
    if store is None:
        return
    tid = identity.effective_tenant_id
    keys = await load_tenant_keys(store, tid)
    tenant_keys_var.set(keys or None)
