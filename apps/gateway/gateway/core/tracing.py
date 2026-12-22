"""Tracing helpers.

Spans are recorded on the RequestContext (`ctx.span`) and persisted with the request log
(`spans` in RequestLogDetail), so the admin console can render a waterfall without any
tracing backend.

OTLP export: when `OTEL_EXPORTER_OTLP_ENDPOINT` is set, a self-contained OTLP/HTTP JSON
exporter (httpx, no OpenTelemetry SDK) POSTs one batch per finished request to
`{endpoint}/v1/traces`. It is invoked from the request-log write path
(`SqlRequestLogRepo.insert`, which receives the finished `RequestLogDetail`), awaited with a
short bound (1.5s) and every failure is swallowed: serverless has no background tasks.
Extra headers (e.g. auth) come from `OTEL_EXPORTER_OTLP_HEADERS` ("k=v,k2=v2").
Only metadata is exported: never prompts, completions, headers or PII.

`set_exporter()` remains as an independent synchronous hook for in-process exporters.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC
from typing import Any
from urllib.parse import unquote

import httpx

from .context import RequestContext, Span

_log = logging.getLogger("gateway.tracing")
EXPORT_TIMEOUT_S = 1.5

SpanExporter = Callable[[str, list[Span]], None]  # (request_id, spans) -> None

_exporter: SpanExporter | None = None


def set_exporter(exporter: SpanExporter | None) -> None:
    global _exporter
    _exporter = exporter


@contextmanager
def trace_span(ctx: RequestContext, name: str, **attrs: Any) -> Iterator[Span]:
    """Record a span on the context (thin wrapper kept for a stable import path)."""
    with ctx.span(name, **attrs) as sp:
        yield sp


def export_spans(ctx: RequestContext) -> None:
    """Forward spans to the registered exporter. No-op when none is registered."""
    if _exporter is None:
        return
    try:
        _exporter(ctx.request_id, list(ctx.spans))
    except Exception:  # noqa: BLE001 - exporters must never break a request
        pass


# --------------------------------------------------------------------------- OTLP/HTTP JSON
_SENSITIVE = ("prompt", "content", "message", "text", "body", "secret", "password",
              "authorization", "cookie", "credential", "api_key", "apikey", "email", "header")


def _hex(seed: str, nbytes: int) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[: nbytes * 2]


def trace_id_for(request_id: str) -> str:
    return _hex("trace:" + request_id, 16)


def span_id_for(request_id: str, name: str) -> str:
    return _hex(f"span:{request_id}:{name}", 8)


def _any_value(v: Any) -> dict[str, Any]:
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    return {"stringValue": str(v)[:200]}


def _attrs(d: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for k, v in d.items():
        if v is None:
            continue
        kl = str(k).lower()
        if any(w in kl for w in _SENSITIVE):
            continue
        if not isinstance(v, str | int | float | bool):
            continue  # drop nested structures: they may carry user data
        out.append({"key": str(k), "value": _any_value(v)})
    return out


def build_otlp_payload(rec: Any, service_name: str = "llm-gateway") -> dict[str, Any]:
    """Build the OTLP JSON body from a finished request log record (RequestLogDetail)."""
    rid = rec.request_id
    end = rec.created_at if rec.created_at.tzinfo else rec.created_at.replace(tzinfo=UTC)
    end_ns = int(end.timestamp() * 1e9)
    start_ns = end_ns - int(rec.latency_ms * 1e6)
    trace_id = trace_id_for(rid)
    root_id = span_id_for(rid, "root")
    failed = rec.status == "error" or rec.http_status >= 500
    spans: list[dict[str, Any]] = [{
        "traceId": trace_id, "spanId": root_id, "name": "llm_gateway.request", "kind": 2,
        "startTimeUnixNano": str(start_ns), "endTimeUnixNano": str(end_ns),
        "attributes": _attrs({
            "gateway.request_id": rid, "gateway.tenant_id": rec.tenant_id,
            "gateway.application_id": rec.application_id, "gateway.model_alias": rec.model_alias,
            "gateway.provider": rec.provider, "gateway.provider_model": rec.provider_model,
            "gateway.status": rec.status, "http.status_code": rec.http_status,
            "gateway.error_code": rec.error_code,
            "gen_ai.usage.input_tokens": rec.input_tokens,
            "gen_ai.usage.output_tokens": rec.output_tokens,
            "gateway.cost_usd": rec.cost_usd, "gateway.cache_hit": rec.cache_hit,
            "gateway.fallback_used": rec.fallback_used, "gateway.stream": rec.stream,
        }),
        "status": ({"code": 2, "message": rec.error_code or "error"} if failed else {"code": 1}),
    }]
    for i, sp in enumerate(rec.spans):
        s0 = start_ns + int(sp.start_ms * 1e6)
        spans.append({
            "traceId": trace_id, "spanId": span_id_for(rid, f"s{i}:{sp.name}"),
            "parentSpanId": root_id, "name": sp.name, "kind": 1,
            "startTimeUnixNano": str(s0), "endTimeUnixNano": str(s0 + int(sp.duration_ms * 1e6)),
            "attributes": _attrs(sp.attrs), "status": {"code": 1}})
    cursor = start_ns
    for i, at in enumerate(rec.attempts):
        dur = int(at.latency_ms * 1e6)
        bad = at.status != "success"
        spans.append({
            "traceId": trace_id, "spanId": span_id_for(rid, f"a{i}"), "parentSpanId": root_id,
            "name": f"provider.attempt {at.provider}", "kind": 3,
            "startTimeUnixNano": str(cursor), "endTimeUnixNano": str(cursor + dur),
            "attributes": _attrs({
                "gateway.provider": at.provider, "gateway.model_id": at.model_id,
                "gateway.alias": at.alias, "gateway.attempt.status": at.status,
                "gateway.error_code": at.error_code, "gateway.route.arm": at.arm}),
            "status": ({"code": 2, "message": at.error_code or "error"} if bad else {"code": 1})})
        cursor += dur
    return {"resourceSpans": [{
        "resource": {"attributes": [
            {"key": "service.name", "value": {"stringValue": service_name}}]},
        "scopeSpans": [{"scope": {"name": "llm-gateway"}, "spans": spans}]}]}


def parse_otlp_headers(raw: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (raw or "").split(","):
        k, sep, v = part.partition("=")
        if sep and k.strip():
            out[k.strip()] = unquote(v.strip())
    return out


class OtlpExporter:
    def __init__(self, endpoint: str, http: httpx.AsyncClient,
                 headers: dict[str, str] | None = None, service_name: str = "llm-gateway",
                 timeout_s: float = EXPORT_TIMEOUT_S) -> None:
        base = endpoint.rstrip("/")
        self.url = base if base.endswith("/v1/traces") else base + "/v1/traces"
        self.http = http
        self._headers = {"content-type": "application/json", **(headers or {})}
        self.service_name = service_name
        self.timeout_s = timeout_s

    async def export(self, rec: Any) -> bool:
        """Best-effort single-POST export. Never raises; returns success."""
        try:
            payload = build_otlp_payload(rec, self.service_name)

            async def _send() -> httpx.Response:
                return await self.http.post(self.url, json=payload, headers=self._headers,
                                            timeout=httpx.Timeout(self.timeout_s))

            resp = await asyncio.wait_for(_send(), self.timeout_s)
            ok = resp.status_code < 300
            if not ok:
                _log.warning("otlp export rejected status=%s", resp.status_code)
            return ok
        except Exception as exc:  # noqa: BLE001 - tracing must never break a request
            _log.warning("otlp export failed: %s", type(exc).__name__)  # never headers/body
            return False


_otlp: OtlpExporter | None = None


def configure_otlp(settings: Any, http: httpx.AsyncClient | None) -> OtlpExporter | None:
    """(Re)configure the process-wide exporter from settings; disabled without an endpoint."""
    global _otlp
    endpoint = getattr(settings, "otel_endpoint", None)
    if not endpoint or http is None:
        _otlp = None
        return None
    _otlp = OtlpExporter(
        endpoint, http, parse_otlp_headers(getattr(settings, "otel_headers", None)),
        getattr(settings, "otel_service_name", "llm-gateway") or "llm-gateway")
    return _otlp


def get_otlp() -> OtlpExporter | None:
    return _otlp


async def export_request_trace(record: Any) -> bool:
    """Export a finished request (a RequestLogDetail) if OTLP export is enabled."""
    exp = _otlp
    if exp is None:
        return False
    return await exp.export(record)
