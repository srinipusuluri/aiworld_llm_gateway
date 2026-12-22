"""Keyed pseudonym for end-user identifiers (the OpenAI `user` field can be PII, e.g. an email).

Request logs and showback store `u_<hmac>` instead of the raw value. The HMAC key is the server
pepper and the input is tenant-scoped, so values are neither reversible nor linkable across
tenants. Erasure-by-subject hashes the supplied user id the same way to find the rows.
"""
from __future__ import annotations

import hashlib
import hmac

PREFIX = "u_"


def user_ref(pepper: str, tenant_id: str, user: str | None) -> str | None:
    if not user:
        return None
    msg = b"user-ref\x00" + tenant_id.encode() + b"\x00" + user.encode()
    return PREFIX + hmac.new(pepper.encode(), msg, hashlib.sha256).hexdigest()[:32]
