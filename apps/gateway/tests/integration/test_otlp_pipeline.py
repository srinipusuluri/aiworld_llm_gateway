from __future__ import annotations

import json

import httpx
import respx

from gateway.config import Settings
from gateway.core import tracing
from tests.conftest import ADMIN_PASSWORD, ADMIN_USER, DEMO_KEY, TEST_PEPPER
from tests.integration.chat_helpers import body, build_app, hdr

COLLECTOR = "http://collector.test:4318/v1/traces"


def mk(**kw) -> Settings:
    return Settings(_env_file=None, ENVIRONMENT="test", API_KEY_PEPPER=TEST_PEPPER,
                    JWT_SECRET="test-jwt-secret-0123456789abcdef0123456789",
                    DATABASE_URL="sqlite+aiosqlite:///:memory:", DEMO_API_KEY=DEMO_KEY,
                    ADMIN_USERNAME=ADMIN_USER, ADMIN_PASSWORD=ADMIN_PASSWORD, **kw)


@respx.mock
async def test_chat_request_exports_one_trace():
    route = respx.post(COLLECTOR).mock(return_value=httpx.Response(200, json={}))
    s = mk(OTEL_EXPORTER_OTLP_ENDPOINT="http://collector.test:4318",
           OTEL_EXPORTER_OTLP_HEADERS="x-token=abc")
    try:
        async with build_app(s) as (_app, client, _store):
            r = await client.post("/v1/chat/completions", headers=hdr(DEMO_KEY),
                                  json=body("mock-echo", "my private prompt text"))
            assert r.status_code == 200
            rid = r.headers["x-request-id"]
        assert route.call_count == 1
        sent = route.calls[0].request
        assert sent.headers["x-token"] == "abc"
        payload = json.loads(sent.content)
        spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
        assert spans[0]["traceId"] == tracing.trace_id_for(rid)
        assert "my private prompt text" not in sent.content.decode()
        assert any(sp["name"].startswith("provider.attempt") for sp in spans)
    finally:
        tracing._otlp = None


@respx.mock
async def test_collector_down_does_not_break_request():
    respx.post(COLLECTOR).mock(side_effect=httpx.ConnectError("down"))
    s = mk(OTEL_EXPORTER_OTLP_ENDPOINT="http://collector.test:4318")
    try:
        async with build_app(s) as (_app, client, _store):
            r = await client.post("/v1/chat/completions", headers=hdr(DEMO_KEY),
                                  json=body("mock-echo"))
            assert r.status_code == 200
    finally:
        tracing._otlp = None


@respx.mock
async def test_disabled_without_endpoint():
    route = respx.post(COLLECTOR).mock(return_value=httpx.Response(200))
    async with build_app(mk()) as (_app, client, _store):
        r = await client.post("/v1/chat/completions", headers=hdr(DEMO_KEY), json=body())
        assert r.status_code == 200
    assert route.call_count == 0
