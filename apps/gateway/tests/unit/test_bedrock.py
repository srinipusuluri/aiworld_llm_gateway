from __future__ import annotations

import json
import struct

import httpx
import pytest
import respx

from gateway.contracts.chat import ChatMessage, ToolCall, ToolDef, ToolFunction
from gateway.contracts.provider import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderNotConfigured,
    ProviderRateLimited,
    ProviderRequest,
    ProviderUnavailable,
)
from gateway.providers.bedrock import BedrockProvider, map_stop_reason
from gateway.providers.eventstream import EventStreamError, EventStreamParser, encode_message

BASE = "http://bedrock.test"
SK = "SECRETKEYMATERIAL/abcdefghijklmnop"
CHAT_URL = f"{BASE}/model/anthropic.claude-3%3A0/converse"
STREAM_URL = f"{BASE}/model/anthropic.claude-3%3A0/converse-stream"
TOOL = ToolDef(function=ToolFunction(
    name="get_weather", description="w",
    parameters={"type": "object", "properties": {"city": {"type": "string"}}}))


def prov(http=None, **kw):
    kw.setdefault("access_key_id", "AKIATEST")
    kw.setdefault("secret_access_key", SK)
    kw.setdefault("base_url", BASE)
    kw.setdefault("region", "eu-west-1")
    return BedrockProvider(http or httpx.AsyncClient(), **kw)


def req(**kw):
    kw.setdefault("messages", [ChatMessage(role="system", content="sys"),
                               ChatMessage(role="user", content="hi")])
    return ProviderRequest(model_id="anthropic.claude-3:0", **kw)


def ev(etype, obj):
    return encode_message({":message-type": "event", ":event-type": etype,
                           ":content-type": "application/json"}, json.dumps(obj).encode())


def test_not_configured(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert not BedrockProvider(httpx.AsyncClient()).is_configured()
    assert prov().is_configured()


def test_env_credentials(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AK")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "SK")
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    monkeypatch.delenv("BEDROCK_BASE_URL", raising=False)
    p = BedrockProvider(httpx.AsyncClient())
    assert p.is_configured()
    assert p.base_url == "https://bedrock-runtime.ap-south-1.amazonaws.com"


@pytest.mark.parametrize("raw,mapped", [
    ("end_turn", "stop"), ("max_tokens", "length"), ("tool_use", "tool_calls"),
    ("content_filtered", "content_filter"), ("stop_sequence", "stop"), (None, "stop")])
def test_stop_reason_mapping(raw, mapped):
    assert map_stop_reason(raw) == mapped


def test_payload_translation():
    msgs = [
        ChatMessage(role="system", content="be brief"),
        ChatMessage(role="user", content="weather?"),
        ChatMessage(role="assistant", content=None, tool_calls=[ToolCall(
            id="t1", function={"name": "get_weather", "arguments": '{"city":"SF"}'})]),
        ChatMessage(role="tool", tool_call_id="t1", content="sunny"),
    ]
    p = prov().build_payload(req(messages=msgs, max_tokens=50, temperature=0.2, top_p=0.9,
                                 stop=["X"], tools=[TOOL], tool_choice="required"))
    assert p["system"] == [{"text": "be brief"}]
    assert [m["role"] for m in p["messages"]] == ["user", "assistant", "user"]
    assert p["messages"][1]["content"] == [{"toolUse": {
        "toolUseId": "t1", "name": "get_weather", "input": {"city": "SF"}}}]
    assert p["messages"][2]["content"] == [{"toolResult": {
        "toolUseId": "t1", "content": [{"text": "sunny"}]}}]
    assert p["inferenceConfig"] == {"maxTokens": 50, "temperature": 0.2, "topP": 0.9,
                                    "stopSequences": ["X"]}
    spec = p["toolConfig"]["tools"][0]["toolSpec"]
    assert spec["name"] == "get_weather" and spec["inputSchema"]["json"]["type"] == "object"
    assert p["toolConfig"]["toolChoice"] == {"any": {}}


def test_tool_choice_none_and_named():
    assert "toolConfig" not in prov().build_payload(req(tools=[TOOL], tool_choice="none"))
    choice = {"type": "function", "function": {"name": "get_weather"}}
    p = prov().build_payload(req(tools=[TOOL], tool_choice=choice))
    assert p["toolConfig"]["toolChoice"] == {"tool": {"name": "get_weather"}}


@respx.mock
async def test_chat_success_signed():
    route = respx.post(CHAT_URL).mock(return_value=httpx.Response(200, json={
        "output": {"message": {"role": "assistant", "content": [{"text": "hello"}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 5, "outputTokens": 2, "totalTokens": 7}}))
    r = await prov(session_token="TOK").chat(req())
    assert r.content == "hello" and r.finish_reason == "stop"
    assert (r.usage.input_tokens, r.usage.output_tokens, r.usage.total_tokens) == (5, 2, 7)
    sent = route.calls[0].request
    auth = sent.headers["authorization"]
    assert auth.startswith("AWS4-HMAC-SHA256 Credential=AKIATEST/")
    assert "/eu-west-1/bedrock/aws4_request" in auth
    assert "x-amz-security-token" in auth and sent.headers["x-amz-security-token"] == "TOK"
    assert SK not in str(sent.headers) and SK not in sent.content.decode()
    assert json.loads(sent.content)["messages"][0]["content"] == [{"text": "hi"}]


@respx.mock
async def test_chat_tool_use_and_length():
    respx.post(CHAT_URL).mock(return_value=httpx.Response(200, json={
        "output": {"message": {"role": "assistant", "content": [
            {"text": "ok"},
            {"toolUse": {"toolUseId": "u1", "name": "get_weather", "input": {"city": "SF"}}}]}},
        "stopReason": "tool_use", "usage": {"inputTokens": 1, "outputTokens": 1}}))
    r = await prov().chat(req(tools=[TOOL]))
    assert r.finish_reason == "tool_calls"
    assert r.tool_calls[0].id == "u1" and json.loads(r.tool_calls[0].function["arguments"]) == {
        "city": "SF"}
    respx.post(CHAT_URL).mock(return_value=httpx.Response(200, json={
        "output": {"message": {"content": [{"text": "x"}]}}, "stopReason": "max_tokens"}))
    assert (await prov().chat(req())).finish_reason == "length"


@pytest.mark.parametrize("status,etype,exc", [
    (429, "ThrottlingException", ProviderRateLimited),
    (400, "ThrottlingException", ProviderRateLimited),
    (503, "ServiceUnavailableException", ProviderUnavailable),
    (500, None, ProviderUnavailable),
    (400, "ValidationException", ProviderBadRequest),
    (403, "AccessDeniedException", ProviderAuthError),
    (403, "UnrecognizedClientException", ProviderAuthError),
])
@respx.mock
async def test_error_classification(status, etype, exc):
    headers = {"x-amzn-errortype": etype} if etype else {}
    respx.post(CHAT_URL).mock(return_value=httpx.Response(
        status, headers=headers, json={"message": "boom"}))
    with pytest.raises(exc) as ei:
        await prov().chat(req())
    assert SK not in str(ei.value) and "AKIATEST" not in str(ei.value)


@respx.mock
async def test_connection_error_is_unavailable():
    respx.post(CHAT_URL).mock(side_effect=httpx.ConnectError("x"))
    with pytest.raises(ProviderUnavailable):
        await prov().chat(req())


async def test_chat_unconfigured_raises(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(ProviderNotConfigured):
        await BedrockProvider(httpx.AsyncClient()).chat(req())


# ---- event stream framing
def test_eventstream_roundtrip_and_chunking():
    data = (ev("contentBlockDelta", {"delta": {"text": "a"}})
            + ev("messageStop", {"stopReason": "end_turn"}))
    p = EventStreamParser()
    out = []
    for i in range(0, len(data), 7):  # arbitrary chunk boundaries
        out += p.feed(data[i:i + 7])
    p.finish()
    assert [m.headers[":event-type"] for m in out] == ["contentBlockDelta", "messageStop"]
    assert json.loads(out[0].payload) == {"delta": {"text": "a"}}


def test_eventstream_crc_and_truncation():
    good = bytearray(ev("messageStart", {"role": "assistant"}))
    bad = bytearray(good)
    bad[-1] ^= 0xFF
    with pytest.raises(EventStreamError, match="message CRC"):
        EventStreamParser().feed(bytes(bad))
    bad = bytearray(good)
    bad[9] ^= 0xFF  # prelude crc
    with pytest.raises(EventStreamError, match="prelude CRC"):
        EventStreamParser().feed(bytes(bad))
    p = EventStreamParser()
    p.feed(bytes(good[:-3]))
    with pytest.raises(EventStreamError, match="truncated"):
        p.finish()


def test_eventstream_other_header_types():
    # hand-built: bool-true header (type 0) + int32 header (type 4)
    import zlib
    hb = bytes([1]) + b"a" + b"\x00" + bytes([1]) + b"b" + b"\x04" + struct.pack(">i", 42)
    total = 12 + len(hb) + 2 + 4
    pre = struct.pack(">II", total, len(hb))
    pre += struct.pack(">I", zlib.crc32(pre))
    body = pre + hb + b"{}"
    frame = body + struct.pack(">I", zlib.crc32(body))
    (m,) = EventStreamParser().feed(frame)
    assert m.headers == {"a": True, "b": 42} and m.payload == b"{}"


@respx.mock
async def test_stream_text_and_usage():
    body = (ev("messageStart", {"role": "assistant"})
            + ev("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": "Hel"}})
            + ev("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": "lo"}})
            + ev("contentBlockStop", {"contentBlockIndex": 0})
            + ev("messageStop", {"stopReason": "max_tokens"})
            + ev("metadata", {"usage": {"inputTokens": 3, "outputTokens": 2, "totalTokens": 5}}))
    route = respx.post(STREAM_URL).mock(return_value=httpx.Response(
        200, content=body, headers={"content-type": "application/vnd.amazon.eventstream"}))
    events = [e async for e in prov().stream(req())]
    assert "".join(e.delta or "" for e in events) == "Hello"
    last = events[-1]
    assert last.finish_reason == "length" and last.usage.total_tokens == 5
    assert route.calls[0].request.headers["authorization"].startswith("AWS4-HMAC-SHA256")


@respx.mock
async def test_stream_tool_use():
    body = (ev("contentBlockStart", {"contentBlockIndex": 1, "start": {
                "toolUse": {"toolUseId": "u9", "name": "get_weather"}}})
            + ev("contentBlockDelta", {"contentBlockIndex": 1,
                                       "delta": {"toolUse": {"input": '{"ci'}}})
            + ev("contentBlockDelta", {"contentBlockIndex": 1,
                                       "delta": {"toolUse": {"input": 'ty":"SF"}'}}})
            + ev("messageStop", {"stopReason": "tool_use"})
            + ev("metadata", {"usage": {"inputTokens": 1, "outputTokens": 1}}))
    respx.post(STREAM_URL).mock(return_value=httpx.Response(200, content=body))
    events = [e async for e in prov().stream(req(tools=[TOOL]))]
    deltas = [d for e in events for d in (e.tool_call_deltas or [])]
    assert deltas[0]["id"] == "u9" and deltas[0]["function"]["name"] == "get_weather"
    assert "".join(d["function"]["arguments"] for d in deltas) == '{"city":"SF"}'
    assert events[-1].finish_reason == "tool_calls"


@respx.mock
async def test_stream_exception_event_and_http_error():
    exc = encode_message(
        {":message-type": "exception", ":exception-type": "throttlingException"},
        b'{"message":"slow down"}')
    respx.post(STREAM_URL).mock(return_value=httpx.Response(
        200, content=ev("messageStart", {"role": "assistant"}) + exc))
    with pytest.raises(ProviderRateLimited):
        _ = [e async for e in prov().stream(req())]
    respx.post(STREAM_URL).mock(return_value=httpx.Response(
        403, headers={"x-amzn-errortype": "AccessDeniedException"}, json={"message": "no"}))
    with pytest.raises(ProviderAuthError):
        _ = [e async for e in prov().stream(req())]


@respx.mock
async def test_stream_corrupt_frame_is_unavailable():
    bad = bytearray(ev("messageStart", {"role": "assistant"}))
    bad[-2] ^= 0xFF
    respx.post(STREAM_URL).mock(return_value=httpx.Response(200, content=bytes(bad)))
    with pytest.raises(ProviderUnavailable):
        _ = [e async for e in prov().stream(req())]
