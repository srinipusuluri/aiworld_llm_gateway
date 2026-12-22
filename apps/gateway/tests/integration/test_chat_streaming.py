from __future__ import annotations

from gateway.contracts.chat import ChatCompletionRequest
from gateway.contracts.policy import GuardrailPolicy
from gateway.contracts.provider import ProviderStreamEvent, ProviderUnavailable
from gateway.core.context import RequestContext
from tests.integration.chat_helpers import body, build_app, hdr, mock_adapter, parse_sse


def _content(events) -> str:
    return "".join(e["choices"][0]["delta"].get("content") or "" for e in events
                   if isinstance(e, dict) and e.get("choices"))


async def test_sse_shape(client, store, demo_api_key):
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body(text="one two three", stream=True))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["x-gateway-provider"] == "mock"
    ev = parse_sse(r.text)
    assert ev[-1] == "[DONE]"
    first, final = ev[0], ev[-2]
    assert first["object"] == "chat.completion.chunk"
    assert first["choices"][0]["delta"]["role"] == "assistant"
    assert _content(ev) == "Echo: one two three"
    assert final["choices"][0]["finish_reason"] == "stop"
    assert final["usage"]["total_tokens"] > 0 and final["gateway"]["request_id"]
    assert final["gateway"]["provider"] == "mock"
    ids = {e["id"] for e in ev[:-1]}
    assert len(ids) == 1 and ids.pop().startswith("chatcmpl-gw-")
    rec = await store.logs.get(r.headers["x-request-id"], "acme")
    assert rec.status == "success" and rec.stream is True and rec.output_tokens > 0


async def test_stream_pii_redacted_and_restored(client, store, app, demo_api_key):
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body(text="mail bob@example.com now", stream=True))
    ev = parse_sse(r.text)
    assert "[EMAIL_1]" in _content(ev) and "bob@example.com" not in r.text
    assert "bob@example.com" not in mock_adapter(app).last_request.messages[-1].content
    await store.guardrails.put(GuardrailPolicy(tenant_id="acme", pii_mode="redact_restore"))
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body(text="mail bob@example.com now", stream=True))
    assert _content(parse_sse(r.text)) == "Echo: mail bob@example.com now"
    assert "[EMAIL_1]" in mock_adapter(app).last_request.messages[-1].content


async def test_stream_holds_back_partial_placeholder(client, store, app, demo_api_key):
    await store.guardrails.put(GuardrailPolicy(tenant_id="acme", pii_mode="redact_restore"))
    adapter = mock_adapter(app)

    async def split(req):
        for piece in ["Hi [EM", "AIL_", "1] bye"]:
            yield ProviderStreamEvent(delta=piece)
        yield ProviderStreamEvent(finish_reason="stop")

    adapter.stream = split
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body(text="to bob@example.com", stream=True))
    ev = parse_sse(r.text)
    assert _content(ev) == "Hi bob@example.com bye"
    assert "[EM" not in r.text


async def test_stream_tool_call_deltas(client, demo_api_key):
    tool = {"type": "function", "function": {"name": "get_weather", "parameters": {
        "type": "object", "properties": {"city": {"type": "string"}}}}}
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body(text="weather please", tools=[tool], stream=True))
    ev = parse_sse(r.text)
    tcs = [e["choices"][0]["delta"]["tool_calls"] for e in ev
           if isinstance(e, dict) and e["choices"] and e["choices"][0]["delta"].get("tool_calls")]
    assert tcs and tcs[0][0]["function"]["name"] == "get_weather"
    assert ev[-2]["choices"][0]["finish_reason"] == "tool_calls"


async def test_stream_preflight_error_is_json(client, demo_api_key):
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body("nope", stream=True))
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")
    assert r.json()["error"]["code"] == "model_not_found"
    r = await client.post("/v1/chat/completions", json=body(stream=True))
    assert r.status_code == 401


async def test_stream_fallback_before_first_byte(client, demo_api_key):
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body("demo-fallback", stream=True))
    ev = parse_sse(r.text)
    assert ev[-2]["gateway"]["fallback_used"] is True and ev[-2]["gateway"]["attempts"] == 2


async def test_stream_mid_error_emits_error_event(client, store, app, demo_api_key):
    adapter = mock_adapter(app)

    async def broken(req):
        yield ProviderStreamEvent(delta="partial")
        raise ProviderUnavailable("mock", "boom")

    adapter.stream = broken
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body(stream=True))
    assert r.status_code == 200
    ev = parse_sse(r.text)
    assert ev[-1] == "[DONE]" and ev[-2]["error"]["code"] == "provider_error"
    assert "boom" not in r.text
    rec = await store.logs.get(r.headers["x-request-id"], "acme")
    assert rec.status == "error" and rec.error_code == "provider_error"


async def test_stream_client_disconnect_still_logs(app, store, demo_api_key):
    from gateway.deps import ensure_ready
    await ensure_ready(app)
    identity = (await _identity(app, demo_api_key))
    ctx = RequestContext(request_id="req_disc", identity=identity,
                         request=ChatCompletionRequest(model="mock-echo", stream=True, messages=[
                             {"role": "user", "content": "a b c d e f"}]))
    res = await app.state.pipeline.run_stream(ctx)
    it = res.chunks
    await it.__anext__()  # role chunk
    await it.__anext__()
    await it.aclose()  # client went away
    rec = await store.logs.get("req_disc", "acme")
    assert rec.status == "error" and rec.error_code == "client_disconnected"
    usage = await app.state.budgets.get_usage("acme", "salesforce-crm")
    assert usage["tokens"] > 0


async def _identity(app, key):
    from gateway.auth.api_keys import verify_api_key
    from gateway.contracts.identity import Identity
    rec = await verify_api_key(key, app.state.store, app.state.settings.effective_pepper,
                               kv=app.state.kv)
    return Identity(subject=f"apikey:{rec.id}", tenant_id=rec.tenant_id,
                    application_id=rec.application_id, api_key_id=rec.id,
                    roles=frozenset(rec.roles), auth_method="api_key")


async def test_buffered_mode(settings, demo_api_key):
    s = settings.model_copy(update={"streaming_mode": "buffered"})
    async with build_app(s) as (_app, client, store):
        r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                              json=body(text="a b c", stream=True))
        ev = parse_sse(r.text)
        contents = [e["choices"][0]["delta"].get("content") for e in ev[:-2]]
        assert contents == ["", "Echo: a b c"]  # role chunk then ONE content chunk
        assert ev[-2]["usage"]["total_tokens"] > 0 and ev[-2]["gateway"]["provider"] == "mock"
        assert ev[-1] == "[DONE]"
        rec = await store.logs.get(r.headers["x-request-id"], "acme")
        assert rec.status == "success" and rec.stream is True


async def test_buffered_mode_preflight_error_json(settings, demo_api_key):
    s = settings.model_copy(update={"streaming_mode": "buffered"})
    async with build_app(s) as (_app, client, _store):
        r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                              json=body("premium", stream=True))
        assert r.status_code == 403 and r.json()["error"]["code"] == "model_not_allowed"

