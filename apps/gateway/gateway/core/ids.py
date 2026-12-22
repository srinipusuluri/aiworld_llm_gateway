"""ULID-ish id generators (no extra deps)."""
from __future__ import annotations

import os
import time

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _encode(value: int, length: int) -> str:
    out = []
    for _ in range(length):
        out.append(_ALPHABET[value & 31])
        value >>= 5
    return "".join(reversed(out))


def ulid() -> str:
    """26-char Crockford base32: 48-bit ms timestamp + 80 bits randomness."""
    ts = int(time.time() * 1000) & ((1 << 48) - 1)
    rnd = int.from_bytes(os.urandom(10), "big")
    return _encode(ts, 10) + _encode(rnd, 16)


def new_id(prefix: str) -> str:
    return f"{prefix}_{ulid().lower()}"


def request_id() -> str:
    return new_id("req")


def completion_id() -> str:
    return f"chatcmpl-gw-{ulid().lower()}"
