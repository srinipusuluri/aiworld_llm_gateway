"""Minimal AWS Signature Version 4 signer (no boto3).

Never log the return value's secrets: only `Authorization` carries a derived signature and
the access key id; the secret key and session token are never echoed anywhere else.
"""
from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import quote, unquote, urlsplit

ALGORITHM = "AWS4-HMAC-SHA256"
_UNRESERVED = "-_.~"


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _canonical_query(query: str) -> str:
    if not query:
        return ""
    pairs = []
    for part in query.split("&"):
        if not part:
            continue
        k, _, v = part.partition("=")
        pairs.append((quote(unquote(k), safe=_UNRESERVED), quote(unquote(v), safe=_UNRESERVED)))
    pairs.sort()
    return "&".join(f"{k}={v}" for k, v in pairs)


def _canonical_uri(path: str) -> str:
    # Non-S3 services: the path as sent is URI-encoded once more (double encoding).
    return quote(path or "/", safe="/" + _UNRESERVED)


def _trim(value: str) -> str:
    return " ".join(value.strip().split())


def canonical_request(method: str, url: str, headers: Mapping[str, str], body: bytes) -> tuple[str, str]:
    """Return (canonical_request, signed_headers). `headers` must already include host and
    x-amz-date (names compared case-insensitively)."""
    parts = urlsplit(url)
    norm = {k.lower(): _trim(v) for k, v in headers.items()}
    names = sorted(norm)
    canon_headers = "".join(f"{n}:{norm[n]}\n" for n in names)
    signed = ";".join(names)
    creq = "\n".join([
        method.upper(), _canonical_uri(parts.path), _canonical_query(parts.query),
        canon_headers, signed, _sha256_hex(body),
    ])
    return creq, signed


def signing_key(secret_key: str, date: str, region: str, service: str) -> bytes:
    k = _hmac(("AWS4" + secret_key).encode("utf-8"), date)
    k = _hmac(k, region)
    k = _hmac(k, service)
    return _hmac(k, "aws4_request")


def sign_request(
    method: str,
    url: str,
    headers: Mapping[str, str] | None,
    body: bytes,
    *,
    access_key: str,
    secret_key: str,
    region: str,
    service: str,
    session_token: str | None = None,
    now: datetime | None = None,
) -> dict[str, str]:
    """Return the headers to send: the given headers plus Host-independent signing headers
    (X-Amz-Date, optional X-Amz-Security-Token, Authorization). `host` is derived from the
    URL and signed but NOT returned (the HTTP client sets it)."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date = amz_date[:8]
    out = dict(headers or {})
    out["X-Amz-Date"] = amz_date
    if session_token:
        out["X-Amz-Security-Token"] = session_token
    to_sign = {k: v for k, v in out.items() if k.lower() != "authorization"}
    to_sign["host"] = urlsplit(url).netloc
    creq, signed = canonical_request(method, url, to_sign, body)
    scope = f"{date}/{region}/{service}/aws4_request"
    sts = "\n".join([ALGORITHM, amz_date, scope, _sha256_hex(creq.encode("utf-8"))])
    sig = hmac.new(signing_key(secret_key, date, region, service), sts.encode("utf-8"),
                   hashlib.sha256).hexdigest()
    out["Authorization"] = (
        f"{ALGORITHM} Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={sig}")
    return out
