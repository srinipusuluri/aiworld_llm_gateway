from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest
import respx

from gateway.config import Settings
from gateway.contracts.admin import AttemptLog, RequestLogDetail, SpanLog
from gateway.core import tracing
from gateway.core.tracing import (
    OtlpExporter,
    build_otlp_payload,
    configure_otlp,
    export_request_trace,
    parse_otlp_headers,
    span_id_for,
    trace_id_for,
)

URL = "http://collector.test:4318/v1/traces"


@pytest.fixture(autouse=True)
def _reset():
    yield
    tracing._otlp = None


def rec(**kw) -> RequestLogDetail:
    base = dict(
        request_id="req_abc123", created_at=datetime(2026, 1, 1, 12, 0, 1, tzinfo=UTC),
        tenant_id="acme", application_id="crm", model_alias="fast", provider="mock",
        provider_model="mock-echo", status="success", http_status=200, input_tokens=10,
        output_tokens=5, cost_usd=0.001, latency_ms=250,
        attempts=[AttemptLog(provider="mock", model_id="mock-echo", alias="mock-echo",
                             status="success", latency_ms=200, arm="canary")],
        spans=[SpanLog(name="resolve", start_ms=1.0, duration_ms=2.0, attrs={"alias": "fast"}),
               SpanLog(name="guard", start_ms=3.0, duration_ms=1.0,
                       attrs={"prompt": "SECRET PROMPT", "email": "a@b.com", "n": 3,
                              "nested": {"x": 1}})],
        prompt_preview="my secret prompt", response_preview="my secret answer")
    base.update(kw)
    return RequestLogDetail(**base)


def attr(span, key):
    for a in span["attributes"]:
        if a["key"] == key:
            return next(iter(a["value"].values()))
    return None


def test_payload_shape():
    p = build_otlp_payload(rec(), "llm-gateway")
    rs = p["resourceSpans"][0]
    assert rs["resource"]["attributes"] == [
        {"key": "service.name", "value": {"stringValue": "llm-gateway"}}]
    spans = rs["scopeSpans"][0]["spans"]
    root, children = spans[0], spans[1:]
    assert root["name"] == "llm_gateway.request" and root["traceId"] == trace_id_for("req_abc123")
    assert len(root["traceId"]) == 32 and len(root["spanId"]) == 16
    assert root["spanId"] == span_id_for("req_abc123", "root")
    assert "parentSpanId" not in root and root["status"] == {"code": 1}
    assert attr(root, "gateway.tenant_id") == "acme" and attr(root, "http.status_code") == "200"
    assert attr(root, "gen_ai.usage.input_tokens") == "10"
    assert int(root["endTimeUnixNano"]) - int(root["startTimeUnixNano"]) == 250_000_000
    assert [c["name"] for c in children] == ["resolve", "guard", "provider.attempt mock"]
    assert all(c["parentSpanId"] == root["spanId"] and c["traceId"] == root["traceId"]
               for c in children)
    assert attr(children[2], "gateway.route.arm") == "canary"
    # deterministic ids
    assert build_otlp_payload(rec()) == build_otlp_payload(rec())


def test_payload_never_contains_prompts_or_pii():
    s = json.dumps(build_otlp_payload(rec()))
    for leak in ("SECRET PROMPT", "a@b.com", "my secret", "nested"):
        assert leak not in s
    assert '"n"' in s  # benign scalar attr kept


def test_error_status_mapping():
    p = build_otlp_payload(rec(status="error", http_status=502, error_code="provider_error",
                               attempts=[AttemptLog(provider="mock", model_id="m", alias="m",
                                                    status="error", error_code="rate_limited")]))
    spans = p["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans[0]["status"] == {"code": 2, "message": "provider_error"}
    assert spans[-1]["status"]["code"] == 2
    blocked = build_otlp_payload(rec(status="blocked", http_status=400))
    assert blocked["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["status"]["code"] == 1


def test_parse_headers():
    assert parse_otlp_headers("authorization=Bearer%20tok, x-team=a") == {
        "authorization": "Bearer tok", "x-team": "a"}
    assert parse_otlp_headers(None) == {} and parse_otlp_headers("junk") == {}


@respx.mock
async def test_export_posts_once_with_headers():
    route = respx.post(URL).mock(return_value=httpx.Response(200, json={}))
    http = httpx.AsyncClient()
    exp = OtlpExporter("http://collector.test:4318/", http, {"authorization": "Bearer tok"})
    assert await exp.export(rec()) is True
    assert route.call_count == 1
    sent = route.calls[0].request
    assert sent.headers["authorization"] == "Bearer tok"
    assert sent.headers["content-type"] == "application/json"
    assert json.loads(sent.content)["resourceSpans"][0]["scopeSpans"][0]["spans"]


@respx.mock
@pytest.mark.parametrize("effect", [
    httpx.Response(500), httpx.ConnectError("down"), httpx.ReadTimeout("slow")])
async def test_export_failures_swallowed(effect):
    respx.post(URL).mock(side_effect=[effect] if isinstance(effect, Exception) else None,
                         return_value=effect if not isinstance(effect, Exception) else None)
    exp = OtlpExporter(URL, httpx.AsyncClient())
    assert await exp.export(rec()) is False  # no exception


async def test_export_bounded_by_timeout():
    class Slow(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            await asyncio.sleep(5)
            return httpx.Response(200)

    exp = OtlpExporter(URL, httpx.AsyncClient(transport=Slow()), timeout_s=0.1)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    assert await exp.export(rec()) is False
    assert loop.time() - t0 < 1.0


def test_configure_requires_endpoint():
    s = Settings(_env_file=None, ENVIRONMENT="test")
    assert configure_otlp(s, httpx.AsyncClient()) is None and tracing.get_otlp() is None
    s = Settings(_env_file=None, ENVIRONMENT="test", OTEL_EXPORTER_OTLP_ENDPOINT="http://c:4318",
                 OTEL_EXPORTER_OTLP_HEADERS="x-key=abc")
    exp = configure_otlp(s, httpx.AsyncClient())
    assert exp.url == "http://c:4318/v1/traces" and exp._headers["x-key"] == "abc"


@respx.mock
async def test_export_request_trace_noop_when_disabled():
    route = respx.post(URL).mock(return_value=httpx.Response(200))
    assert await export_request_trace(rec()) is False
    assert route.call_count == 0
