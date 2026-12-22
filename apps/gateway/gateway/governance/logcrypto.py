"""UC60: optional encryption of stored prompt/response text in request logs.

When a tenant's governance policy has encrypt_logs=true the text previews are sealed with
gateway.security.crypto (AES-256-GCM, aad bound to tenant+request id). Fail closed: if
sealing fails the text is dropped rather than stored in plaintext.
"""
from __future__ import annotations

import logging
from typing import Any

from ..security import crypto
from .policy import get_policy

log = logging.getLogger("gateway.governance")
FIELDS = ("prompt_preview", "response_preview")


def aad(tenant_id: str, request_id: str) -> str:
    return f"logtext:{tenant_id}:{request_id}"


def is_sealed(v: Any) -> bool:
    return isinstance(v, str) and v.startswith(crypto.PREFIX + ".")


async def seal_log_row(engine, row: dict[str, Any]) -> None:
    try:
        pol = await get_policy(engine, row["tenant_id"])
    except Exception:  # noqa: BLE001 - governance tables must never break request logging
        log.exception("governance policy lookup failed")
        return
    if pol is None or not pol.encrypt_logs:
        return
    for f in FIELDS:
        v = row.get(f)
        if not v or is_sealed(v):
            continue
        try:
            row[f] = crypto.encrypt(v, aad(row["tenant_id"], row["request_id"]))
        except Exception:  # noqa: BLE001
            log.error("log text encryption failed; dropping text for request %s",
                      row.get("request_id"))
            row[f] = None


def open_text(tenant_id: str, request_id: str, v: str | None) -> str | None:
    if not is_sealed(v):
        return v
    return crypto.decrypt(v, aad(tenant_id, request_id))
