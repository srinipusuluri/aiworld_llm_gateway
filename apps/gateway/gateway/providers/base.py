"""Shared helpers for provider adapters: error classification and HTTP plumbing.

Never log or include request headers / API keys in errors.
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from ..contracts.provider import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderError,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
    ProviderUsage,
)

_MAX_ERR = 300


def make_usage(input_tokens: int | None, output_tokens: int | None, total: int | None = None) -> ProviderUsage:
    i, o = int(input_tokens or 0), int(output_tokens or 0)
    return ProviderUsage(input_tokens=i, output_tokens=o, total_tokens=int(total) if total else i + o)


def _extract_message(body: str) -> str:
    try:
        data = json.loads(body)
        err = data.get("error", data) if isinstance(data, dict) else data
        if isinstance(err, dict):
            return str(err.get("message") or err)[:_MAX_ERR]
        return str(err)[:_MAX_ERR]
    except (ValueError, AttributeError):
        return body[:_MAX_ERR]


def parse_retry_after(headers: Any) -> float | None:
    """Retry-After as seconds (delta-seconds or HTTP-date); None when absent/garbage."""
    try:
        raw = headers.get("retry-after") if headers is not None else None
    except Exception:  # noqa: BLE001
        return None
    if not raw:
        return None
    raw = str(raw).strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        from datetime import UTC, datetime
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return max(0.0, (dt - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError):
        return None


def classify_status(provider: str, status: int, body: str = "",
                    retry_after: float | None = None) -> ProviderError:
    err = _classify_status(provider, status, body)
    err.retry_after_s = retry_after
    return err


def _classify_status(provider: str, status: int, body: str = "") -> ProviderError:
    msg = f"{provider} returned HTTP {status}: {_extract_message(body)}".strip()
    if status == 429:
        return ProviderRateLimited(provider, msg, status)
    if status == 408:
        return ProviderTimeout(provider, msg, status)
    if status in (401, 403):
        return ProviderAuthError(provider, f"{provider} rejected credentials (HTTP {status})",
                                 status)
    if status >= 500 or status in (409, 425):
        return ProviderUnavailable(provider, msg, status)
    if 400 <= status < 500:
        return ProviderBadRequest(provider, msg, status)
    return ProviderUnavailable(provider, msg, status)


def classify_exception(provider: str, exc: Exception) -> ProviderError:
    if isinstance(exc, httpx.TimeoutException):
        return ProviderTimeout(provider, f"{provider} request timed out")
    if isinstance(exc, httpx.HTTPError):
        return ProviderUnavailable(provider, f"{provider} connection error: {type(exc).__name__}", None)
    return ProviderUnavailable(provider, f"{provider} error: {type(exc).__name__}", None)


async def post_json(
    http: httpx.AsyncClient,
    provider: str,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_s: float,
) -> dict[str, Any]:
    try:
        resp = await http.post(url, headers=headers, json=payload, timeout=httpx.Timeout(timeout_s))
    except httpx.HTTPError as exc:
        raise classify_exception(provider, exc) from None
    if resp.status_code >= 400:
        raise classify_status(provider, resp.status_code, resp.text,
                              parse_retry_after(resp.headers))
    try:
        data = resp.json()
    except ValueError:
        raise ProviderUnavailable(provider, f"{provider} returned invalid JSON", resp.status_code) from None
    if not isinstance(data, dict):
        raise ProviderUnavailable(provider, f"{provider} returned unexpected payload", resp.status_code)
    return data


@asynccontextmanager
async def open_stream(
    http: httpx.AsyncClient,
    provider: str,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_s: float,
) -> AsyncIterator[httpx.Response]:
    try:
        async with http.stream(
            "POST", url, headers=headers, json=payload, timeout=httpx.Timeout(timeout_s)
        ) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", "replace")
                raise classify_status(provider, resp.status_code, body,
                                      parse_retry_after(resp.headers))
            yield resp
    except httpx.HTTPError as exc:
        raise classify_exception(provider, exc) from None


def parse_json_chunk(provider: str, data: str) -> dict[str, Any]:
    try:
        obj = json.loads(data)
    except ValueError:
        raise ProviderUnavailable(provider, f"{provider} sent malformed stream chunk") from None
    return obj if isinstance(obj, dict) else {}


def text_of(content: Any) -> str:
    """Flatten ChatMessage.content (str | list[ContentPart] | None) to text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for p in content:
        t = getattr(p, "text", None) if not isinstance(p, dict) else p.get("text")
        if t:
            parts.append(t)
    return "\n".join(parts)
