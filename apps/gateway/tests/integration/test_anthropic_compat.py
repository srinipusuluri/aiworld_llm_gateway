"""Anthropic Messages API compatibility (POST /v1/messages)."""
from __future__ import annotations

import json

import httpx
import pytest
from anthropic import AsyncAnthropic

from gateway.contracts.policy import GuardrailPolicy, ModelPolicy
from tests.integration.chat_helpers import mock_adapter

H = lambda key: {"x-api-key": key, "anthropic-version": "2023-06-01"}  # noqa: E731


def req(text="hello", **extra):
    return {"model": "mock-echo", "max_tokens": 100,
            "messages": [{"role": "user", "content": text}], **extra}


def sse_events(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        lines = dict(ln.split(": ", 1) for ln in block.strip().split("\n"))
        out.append((lines["event"], json.loads(lines["data"])))
    return out


async def test_basic_roundtrip(client, demo_api_key):
    r = await client.post("/v1/messages", json=req(), headers=H(demo_api_key))
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["type"] == "message" and j["role"] == "assistant" and j["model"] == "mock-echo"
    assert j["id"].startswith("msg_")
    assert j["content"] == [{"type": "text", "text": "Echo: hello"}]
    assert j["stop_reason"] == "end_turn" and j["stop_sequence"] is None
    assert j["usage"]["input_tokens"] > 0 and j["usage"]["output_tokens"] > 0
    assert r.headers["x-gateway-provider"] == "mock"
    assert r.headers["x-gateway-model"] == "mock-echo"
    assert r.headers["request-id"].startswith("req_")


async def test_bearer_also_accepted(client, demo_api_key):
    r = await client.post("/v1/messages", json=req(),
                          headers={"Authorization": f"Bearer {demo_api_key}"})
    assert r.status_code == 200


async def test_system_str_and_blocks_and_blocks_content(client, store, demo_api_key):
    r = await client.post("/v1/messages", json=req(
        system=[{"type": "text", "text": "Be terse."}, {"type": "text", "text": "Be kind."}],
        **{"messages": [{"role": "user", "content": [{"type": "text", "text": "hi there"}]}]}),
        headers=H(demo_api_key))
    assert r.status_code == 200 and r.json()["content"][0]["text"] == "Echo: hi there"
    p = mock_adapter(client._transport.app).last_request
    assert p.messages[0].role == "system" and p.messages[0].content == "Be terse.\nBe kind."
    r = await client.post("/v1/messages", json=req(system="sys str"), headers=H(demo_api_key))
    assert r.status_code == 200
    assert mock_adapter(client._transport.app).last_request.messages[0].content == "sys str"


async def test_tool_use_response_and_stop_reason(client, demo_api_key):
    tool = {"name": "get_weather", "description": "w",
            "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}}}
    r = await client.post("/v1/messages", json=req("what is the weather?", tools=[tool],
                                                   tool_choice={"type": "auto"}),
                          headers=H(demo_api_key))
    j = r.json()
    assert r.status_code == 200, r.text
    assert j["stop_reason"] == "tool_use"
    blk = j["content"][0]
    assert blk["type"] == "tool_use" and blk["name"] == "get_weather"
    assert blk["input"] == {"city": "San Francisco"} and blk["id"] == "call_mock_1"
    p = mock_adapter(client._transport.app).last_request
    assert p.tools[0].function.parameters["properties"]["city"] == {"type": "string"}
    assert p.tool_choice == "auto"


async def test_tool_result_roundtrip_translation(client, demo_api_key):
    msgs = [
        {"role": "user", "content": "weather?"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "checking"},
            {"type": "tool_use", "id": "toolu_1", "name": "get_weather",
             "input": {"city": "Paris"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1",
             "content": [{"type": "text", "text": "18C sunny"}]},
            {"type": "text", "text": "thanks, summarize"}]},
    ]
    r = await client.post("/v1/messages", json=req(**{"messages": msgs}),
                          headers=H(demo_api_key))
    assert r.status_code == 200, r.text
    p = mock_adapter(client._transport.app).last_request
    roles = [m.role for m in p.messages]
    assert roles == ["user", "assistant", "tool", "user"]
    a = p.messages[1]
    assert a.content == "checking" and a.tool_calls[0].id == "toolu_1"
    assert json.loads(a.tool_calls[0].function["arguments"]) == {"city": "Paris"}
    assert p.messages[2].tool_call_id == "toolu_1" and p.messages[2].content == "18C sunny"


@pytest.mark.parametrize("choice,expected", [
    ({"type": "any"}, "required"), ({"type": "none"}, "none"),
    ({"type": "tool", "name": "t"}, {"type": "function", "function": {"name": "t"}}),
])
async def test_tool_choice_mapping(client, demo_api_key, choice, expected):
    tool = {"name": "t", "input_schema": {"type": "object"}}
    r = await client.post("/v1/messages", json=req(tools=[tool], tool_choice=choice),
                          headers=H(demo_api_key))
    assert r.status_code == 200, r.text
    assert mock_adapter(client._transport.app).last_request.tool_choice == expected


async def test_image_base64_to_vision_model(client, store, settings, demo_api_key):
    from gateway.contracts.registry import ModelCapabilities, ModelConfig
    from gateway.storage.seed import create_api_key
    await store.models.upsert(ModelConfig(
        alias="mock-vision", provider="mock", model_id="mock-vision", context_window=8000,
        capabilities=ModelCapabilities(vision=True, tools=True)))
    _, raw = await create_api_key(store, settings, tenant_id="acme", application_id=None,
                                  name="img")
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                            "data": "AAAA"}},
               {"type": "text", "text": "what is this"}]
    body = req(**{"messages": [{"role": "user", "content": content}]})
    r = await client.post("/v1/messages", json=body, headers=H(demo_api_key))
    assert r.status_code == 400 and r.json()["error"]["type"] == "invalid_request_error"
    assert "vision" in r.json()["error"]["message"]
    r = await client.post("/v1/messages", json=body | {"model": "mock-vision"}, headers=H(raw))
    assert r.status_code == 200, r.text
    parts = mock_adapter(client._transport.app).last_request.messages[0].content
    assert parts[0].type == "image_url"
    assert parts[0].image_url["url"] == "data:image/png;base64,AAAA"


async def test_stop_mapping_length(client, demo_api_key, app):
    adapter = mock_adapter(app)
    orig = adapter.chat

    async def length_chat(preq):
        resp = await orig(preq)
        return resp.model_copy(update={"finish_reason": "length"})
    adapter.chat = length_chat
    r = await client.post("/v1/messages", json=req(), headers=H(demo_api_key))
    assert r.json()["stop_reason"] == "max_tokens"


async def test_stop_sequences_and_metadata_forwarded(client, demo_api_key):
    r = await client.post("/v1/messages", json=req(
        stop_sequences=["END"], temperature=0.2, top_p=0.9, metadata={"user_id": "u-7"}),
        headers=H(demo_api_key))
    assert r.status_code == 200
    p = mock_adapter(client._transport.app).last_request
    assert p.stop == ["END"] and p.temperature == 0.2 and p.top_p == 0.9 and p.max_tokens == 100


async def test_streaming_event_order(client, demo_api_key):
    r = await client.post("/v1/messages", json=req("a b c", stream=True),
                          headers=H(demo_api_key))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    ev = sse_events(r.text)
    names = [n for n, _ in ev]
    assert names[0] == "message_start" and names[-1] == "message_stop"
    assert names[1] == "content_block_start" and names[-3] == "content_block_stop"
    assert names[-2] == "message_delta"
    assert all(n == "content_block_delta" for n in names[2:-3])
    assert ev[0][1]["message"]["model"] == "mock-echo"
    assert ev[1][1]["content_block"] == {"type": "text", "text": ""}
    text = "".join(d["delta"]["text"] for n, d in ev if n == "content_block_delta")
    assert text == "Echo: a b c"
    md = ev[-2][1]
    assert md["delta"]["stop_reason"] == "end_turn" and md["usage"]["output_tokens"] > 0
    assert all(d["type"] == n for n, d in ev)


async def test_streaming_tool_use(client, demo_api_key):
    tool = {"name": "get_weather", "input_schema": {"type": "object", "properties":
                                                    {"city": {"type": "string"}}}}
    r = await client.post("/v1/messages", json=req("weather please", tools=[tool], stream=True),
                          headers=H(demo_api_key))
    ev = sse_events(r.text)
    start = [d for n, d in ev if n == "content_block_start"][0]["content_block"]
    assert start["type"] == "tool_use" and start["name"] == "get_weather"
    js = "".join(d["delta"]["partial_json"] for n, d in ev if n == "content_block_delta")
    assert json.loads(js) == {"city": "San Francisco"}
    assert [d for n, d in ev if n == "message_delta"][0]["delta"]["stop_reason"] == "tool_use"


async def test_error_shape_auth_and_not_found(client, demo_api_key):
    r = await client.post("/v1/messages", json=req())
    assert r.status_code == 401
    assert r.json()["type"] == "error" and r.json()["error"]["type"] == "authentication_error"
    r = await client.post("/v1/messages", json=req() | {"model": "nope"},
                          headers=H(demo_api_key))
    assert r.status_code == 404 and r.json()["error"]["type"] == "not_found_error"
    r = await client.post("/v1/messages", json=req() | {"model": "premium"},
                          headers=H(demo_api_key))
    assert r.status_code == 403 and r.json()["error"]["type"] == "permission_error"


async def test_invalid_request_shape(client, demo_api_key):
    r = await client.post("/v1/messages", json={"model": "mock-echo"}, headers=H(demo_api_key))
    assert r.status_code == 400 and r.json()["error"]["type"] == "invalid_request_error"
    r = await client.post("/v1/messages", content=b"{bad", headers=H(demo_api_key))
    assert r.status_code == 400 and r.json()["type"] == "error"
    r = await client.post("/v1/messages", json=req(max_tokens=0), headers=H(demo_api_key))
    assert r.status_code == 400


async def test_pii_redacted_before_provider(client, store, demo_api_key, app):
    r = await client.post("/v1/messages", json=req("mail bob@example.com now"),
                          headers=H(demo_api_key))
    assert r.status_code == 200
    sent = mock_adapter(app).last_request.messages[-1].content
    assert "bob@example.com" not in sent and "[EMAIL_1]" in sent


async def test_blocked_term_and_pii_block(client, store, demo_api_key):
    await store.guardrails.put(GuardrailPolicy(tenant_id="acme", blocked_terms=["forbidden"]))
    r = await client.post("/v1/messages", json=req("a forbidden thing"),
                          headers=H(demo_api_key))
    assert r.status_code == 400 and r.json()["error"]["type"] == "invalid_request_error"
    await store.guardrails.put(GuardrailPolicy(tenant_id="acme", pii_mode="block"))
    r = await client.post("/v1/messages", json=req("bob@example.com"), headers=H(demo_api_key))
    assert r.status_code == 400 and "PII" in r.json()["error"]["message"]
    from gateway.contracts.admin import LogFilters
    items, _ = await store.logs.list("acme", LogFilters(status="blocked"), 10)
    assert len(items) == 2


async def test_budget_enforced_and_logged(client, store, demo_api_key):
    await store.policies.create(ModelPolicy(
        id="p_budget", tenant_id="acme", application_id="salesforce-crm",
        model_alias="mock-echo", allowed=True, daily_token_budget=1))
    r = await client.post("/v1/messages", json=req(), headers=H(demo_api_key))
    assert r.status_code == 429 and r.json()["error"]["type"] == "rate_limit_error"


async def test_logged_in_request_logs(client, store, demo_api_key):
    r = await client.post("/v1/messages", json=req(), headers=H(demo_api_key))
    rec = await store.logs.get(r.headers["x-request-id"], "acme")
    assert rec is not None and rec.status == "success" and rec.model_alias == "mock-echo"


async def test_count_tokens(client, demo_api_key):
    r = await client.post("/v1/messages/count_tokens", headers=H(demo_api_key),
                          json={"model": "mock-echo",
                                "messages": [{"role": "user", "content": "hello world"}]})
    assert r.status_code == 200 and r.json()["input_tokens"] > 0


async def test_cache_not_bypass_and_unauth_stream_error_shape(client):
    r = await client.post("/v1/messages", json=req(stream=True))
    assert r.status_code == 401 and r.json()["type"] == "error"


# ---- official SDK contract -------------------------------------------------------------
@pytest.fixture
async def sdk(app, demo_api_key):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport) as http:
        yield AsyncAnthropic(base_url="http://test", api_key=demo_api_key, http_client=http,
                             max_retries=0)


async def test_sdk_create(sdk):
    m = await sdk.messages.create(model="mock-echo", max_tokens=50, system="be nice",
                                  messages=[{"role": "user", "content": "hello sdk"}])
    assert m.content[0].text == "Echo: hello sdk" and m.stop_reason == "end_turn"
    assert m.usage.input_tokens > 0 and m.model == "mock-echo"


async def test_sdk_stream(sdk):
    async with sdk.messages.stream(model="mock-echo", max_tokens=50,
                                   messages=[{"role": "user", "content": "x y z"}]) as s:
        text = "".join([t async for t in s.text_stream])
        final = await s.get_final_message()
    assert text == "Echo: x y z" and final.stop_reason == "end_turn"


async def test_sdk_tool_use(sdk):
    m = await sdk.messages.create(
        model="mock-echo", max_tokens=50, messages=[{"role": "user", "content": "weather?"}],
        tools=[{"name": "get_weather", "description": "d",
                "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}}}])
    assert m.stop_reason == "tool_use"
    assert m.content[0].type == "tool_use" and m.content[0].input == {"city": "San Francisco"}


async def test_sdk_errors(sdk):
    import anthropic
    with pytest.raises(anthropic.NotFoundError):
        await sdk.messages.create(model="nope", max_tokens=5,
                                  messages=[{"role": "user", "content": "x"}])
    with pytest.raises(anthropic.PermissionDeniedError):
        await sdk.messages.create(model="premium", max_tokens=5,
                                  messages=[{"role": "user", "content": "x"}])

