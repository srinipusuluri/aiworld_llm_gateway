import json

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
    ProviderTimeout,
    ProviderUnavailable,
)
from gateway.providers.anthropic import AnthropicProvider
from gateway.providers.gemini import GeminiProvider
from gateway.providers.openai_compat import OpenAICompatibleProvider

TOOL = ToolDef(function=ToolFunction(
    name="get_weather", description="w",
    parameters={"type": "object", "properties": {"city": {"type": "string"}}}))
SECRET = "sk-secret-123"


def req(**kw):
    kw.setdefault("messages", [ChatMessage(role="system", content="sys"),
                               ChatMessage(role="user", content="hi")])
    return ProviderRequest(model_id="m1", **kw)


def sse(*events):
    out = ""
    for ev, data in events:
        if ev:
            out += f"event: {ev}\n"
        out += f"data: {data if isinstance(data, str) else json.dumps(data)}\n\n"
    return out


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as c:
        yield c


# ================= OpenAI-compatible =================


def oa(http, name="openai", **kw):
    return OpenAICompatibleProvider(name, "https://oa.test/v1", "X_KEY", http, api_key=SECRET, **kw)


@respx.mock
async def test_openai_chat_translation_and_normalization(http):
    route = respx.post("https://oa.test/v1/chat/completions").respond(json={
        "model": "m1-2024",
        "choices": [{"message": {"content": "yo", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": "{\"city\":\"X\"}"}}]},
            "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12},
    })
    r = await oa(http, use_max_completion_tokens=True).chat(
        req(temperature=0.2, max_tokens=50, tools=[TOOL], tool_choice="auto", stop=["x"]))
    sent = json.loads(route.calls[0].request.content)
    assert route.calls[0].request.headers["authorization"] == f"Bearer {SECRET}"
    assert sent["max_completion_tokens"] == 50 and "max_tokens" not in sent
    assert sent["tools"][0]["function"]["name"] == "get_weather" and sent["stop"] == ["x"]
    assert sent["messages"][0] == {"role": "system", "content": "sys"}
    assert r.finish_reason == "tool_calls" and r.raw_model == "m1-2024"
    assert r.tool_calls[0].function["name"] == "get_weather"
    assert (r.usage.input_tokens, r.usage.output_tokens, r.usage.total_tokens) == (5, 7, 12)


@respx.mock
async def test_openai_max_tokens_for_others(http):
    route = respx.post("https://oa.test/v1/chat/completions").respond(json={
        "choices": [{"message": {"content": "a"}, "finish_reason": "length"}]})
    r = await oa(http, "groq").chat(req(max_tokens=9))
    assert json.loads(route.calls[0].request.content)["max_tokens"] == 9
    assert r.finish_reason == "length"


@respx.mock
@pytest.mark.parametrize("status,exc", [
    (429, ProviderRateLimited), (500, ProviderUnavailable), (502, ProviderUnavailable),
    (400, ProviderBadRequest), (422, ProviderBadRequest), (401, ProviderAuthError)])
async def test_openai_errors(http, status, exc):
    respx.post("https://oa.test/v1/chat/completions").respond(status, json={"error": {"message": "nope"}})
    with pytest.raises(exc) as ei:
        await oa(http).chat(req())
    assert SECRET not in str(ei.value)


@respx.mock
async def test_openai_transport_errors(http):
    route = respx.post("https://oa.test/v1/chat/completions")
    route.mock(side_effect=httpx.ReadTimeout("t"))
    with pytest.raises(ProviderTimeout):
        await oa(http).chat(req())
    route.mock(side_effect=httpx.ConnectError("c"))
    with pytest.raises(ProviderUnavailable):
        await oa(http).chat(req())


@respx.mock
async def test_openai_stream(http):
    body = sse(
        (None, {"choices": [{"delta": {"role": "assistant", "content": "He"}}]}),
        (None, {"choices": [{"delta": {"content": "llo"}}]}),
        (None, {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c", "function": {"name": "f", "arguments": ""}}]}}]}),
        (None, {"choices": [{"delta": {}, "finish_reason": "stop"}]}),
        (None, {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}),
        (None, "[DONE]"),
    )
    route = respx.post("https://oa.test/v1/chat/completions").respond(
        content=body, headers={"content-type": "text/event-stream"})
    evs = [e async for e in oa(http).stream(req())]
    sent = json.loads(route.calls[0].request.content)
    assert sent["stream"] is True and sent["stream_options"] == {"include_usage": True}
    assert "".join(e.delta or "" for e in evs) == "Hello"
    assert evs[2].tool_call_deltas[0]["id"] == "c"
    assert [e.finish_reason for e in evs if e.finish_reason] == ["stop"]
    assert evs[-1].usage.total_tokens == 5


@respx.mock
async def test_openai_stream_http_error(http):
    respx.post("https://oa.test/v1/chat/completions").respond(429, text="slow down")
    with pytest.raises(ProviderRateLimited):
        _ = [e async for e in oa(http).stream(req())]


async def test_openai_not_configured(http, monkeypatch):
    monkeypatch.delenv("X_KEY", raising=False)
    p = OpenAICompatibleProvider("openai", "https://oa.test/v1", "X_KEY", http)
    assert not p.is_configured()
    with pytest.raises(ProviderNotConfigured):
        await p.chat(req())
    assert OpenAICompatibleProvider("ollama", "http://l/v1", None, http, require_key=False).is_configured()


# ================= Anthropic =================


def an(http):
    return AnthropicProvider(http, api_key=SECRET, base_url="https://an.test/v1")


@respx.mock
async def test_anthropic_chat(http):
    route = respx.post("https://an.test/v1/messages").respond(json={
        "model": "claude-x", "stop_reason": "tool_use",
        "content": [{"type": "text", "text": "ok"},
                    {"type": "tool_use", "id": "tu1", "name": "get_weather", "input": {"city": "Paris"}}],
        "usage": {"input_tokens": 10, "output_tokens": 4}})
    msgs = [ChatMessage(role="system", content="sys"), ChatMessage(role="user", content="hi"),
            ChatMessage(role="assistant", tool_calls=[ToolCall(id="tu0", function={"name": "get_weather", "arguments": "{}"})]),
            ChatMessage(role="tool", tool_call_id="tu0", content="sunny")]
    r = await an(http).chat(req(messages=msgs, tools=[TOOL], temperature=1.7, stop=["z"]))
    h = route.calls[0].request.headers
    assert h["x-api-key"] == SECRET and h["anthropic-version"] == "2023-06-01"
    sent = json.loads(route.calls[0].request.content)
    assert sent["system"] == "sys" and sent["max_tokens"] == 1024 and sent["temperature"] == 1.0
    assert sent["stop_sequences"] == ["z"] and sent["tools"][0]["input_schema"]["type"] == "object"
    assert sent["messages"][-1]["content"][0]["type"] == "tool_result"
    assert all(m["role"] != "system" for m in sent["messages"])
    assert r.content == "ok" and r.finish_reason == "tool_calls"
    assert r.tool_calls[0].id == "tu1" and json.loads(r.tool_calls[0].function["arguments"]) == {"city": "Paris"}
    assert (r.usage.input_tokens, r.usage.output_tokens, r.usage.total_tokens) == (10, 4, 14)


@respx.mock
@pytest.mark.parametrize("sr,fr", [("end_turn", "stop"), ("max_tokens", "length"),
                                   ("stop_sequence", "stop"), ("tool_use", "tool_calls")])
async def test_anthropic_stop_reasons(http, sr, fr):
    respx.post("https://an.test/v1/messages").respond(json={
        "content": [{"type": "text", "text": "a"}], "stop_reason": sr, "usage": {}})
    assert (await an(http).chat(req(max_tokens=5))).finish_reason == fr


@respx.mock
@pytest.mark.parametrize("status,exc", [(429, ProviderRateLimited), (529, ProviderUnavailable),
                                        (500, ProviderUnavailable), (400, ProviderBadRequest),
                                        (403, ProviderAuthError)])
async def test_anthropic_errors(http, status, exc):
    respx.post("https://an.test/v1/messages").respond(status, json={"error": {"message": "x"}})
    with pytest.raises(exc):
        await an(http).chat(req())


@respx.mock
async def test_anthropic_stream(http):
    body = sse(
        ("message_start", {"type": "message_start", "message": {"usage": {"input_tokens": 8, "output_tokens": 1}}}),
        ("ping", {"type": "ping"}),
        ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi"}}),
        ("content_block_start", {"type": "content_block_start", "index": 1,
                                 "content_block": {"type": "tool_use", "id": "tu", "name": "get_weather", "input": {}}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 1,
                                 "delta": {"type": "input_json_delta", "partial_json": "{\"city\":"}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 1,
                                 "delta": {"type": "input_json_delta", "partial_json": "\"P\"}"}}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 15}}),
        ("message_stop", {"type": "message_stop"}),
    )
    respx.post("https://an.test/v1/messages").respond(content=body, headers={"content-type": "text/event-stream"})
    evs = [e async for e in an(http).stream(req(tools=[TOOL]))]
    assert "".join(e.delta or "" for e in evs) == "Hi"
    td = [d for e in evs if e.tool_call_deltas for d in e.tool_call_deltas]
    assert td[0]["id"] == "tu" and td[0]["index"] == 0 and td[0]["function"]["name"] == "get_weather"
    assert "".join(d["function"]["arguments"] for d in td) == '{"city":"P"}'
    assert evs[-1].finish_reason == "tool_calls"
    assert (evs[-1].usage.input_tokens, evs[-1].usage.output_tokens, evs[-1].usage.total_tokens) == (8, 15, 23)


@respx.mock
async def test_anthropic_stream_error_event(http):
    body = sse(("error", {"type": "error", "error": {"type": "overloaded_error", "message": "x"}}))
    respx.post("https://an.test/v1/messages").respond(content=body)
    with pytest.raises(ProviderUnavailable):
        _ = [e async for e in an(http).stream(req())]


async def test_anthropic_not_configured(http, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    p = AnthropicProvider(http)
    assert not p.is_configured()
    with pytest.raises(ProviderNotConfigured):
        await p.chat(req())


# ================= Gemini =================

GBASE = "https://g.test/v1beta"


def gm(http):
    return GeminiProvider(http, api_key=SECRET, base_url=GBASE)


@respx.mock
async def test_gemini_chat(http):
    route = respx.post(f"{GBASE}/models/m1:generateContent").respond(json={
        "modelVersion": "m1-001",
        "candidates": [{"content": {"parts": [{"text": "ok"}, {"functionCall": {"name": "get_weather", "args": {"city": "P"}}}]},
                        "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 6, "candidatesTokenCount": 3, "totalTokenCount": 9}})
    r = await gm(http).chat(req(tools=[TOOL], temperature=0.5, max_tokens=33, stop=["s"],
                                response_format={"type": "json_object"}, tool_choice="required"))
    rq = route.calls[0].request
    assert rq.headers["x-goog-api-key"] == SECRET and SECRET not in str(rq.url)
    sent = json.loads(rq.content)
    assert sent["systemInstruction"] == {"parts": [{"text": "sys"}]}
    assert sent["contents"] == [{"role": "user", "parts": [{"text": "hi"}]}]
    assert sent["generationConfig"] == {"temperature": 0.5, "maxOutputTokens": 33, "stopSequences": ["s"],
                                        "responseMimeType": "application/json"}
    assert sent["tools"][0]["functionDeclarations"][0]["name"] == "get_weather"
    assert sent["toolConfig"]["functionCallingConfig"]["mode"] == "ANY"
    assert r.content == "ok" and r.finish_reason == "tool_calls"
    assert r.tool_calls[0].function["name"] == "get_weather"
    assert (r.usage.input_tokens, r.usage.output_tokens, r.usage.total_tokens) == (6, 3, 9)


@respx.mock
@pytest.mark.parametrize("fr,out", [("STOP", "stop"), ("MAX_TOKENS", "length"), ("SAFETY", "content_filter")])
async def test_gemini_finish(http, fr, out):
    respx.post(f"{GBASE}/models/m1:generateContent").respond(json={
        "candidates": [{"content": {"parts": [{"text": "a"}]}, "finishReason": fr}]})
    assert (await gm(http).chat(req())).finish_reason == out


@respx.mock
@pytest.mark.parametrize("status,exc", [(429, ProviderRateLimited), (503, ProviderUnavailable),
                                        (400, ProviderBadRequest), (403, ProviderAuthError)])
async def test_gemini_errors(http, status, exc):
    respx.post(f"{GBASE}/models/m1:generateContent").respond(status, json={"error": {"message": "x"}})
    with pytest.raises(exc):
        await gm(http).chat(req())


@respx.mock
async def test_gemini_stream(http):
    body = sse(
        (None, {"candidates": [{"content": {"parts": [{"text": "Hel"}]}}]}),
        (None, {"candidates": [{"content": {"parts": [{"text": "lo"}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 2, "candidatesTokenCount": 2, "totalTokenCount": 4}}),
    )
    route = respx.post(f"{GBASE}/models/m1:streamGenerateContent", params={"alt": "sse"}).respond(content=body)
    evs = [e async for e in gm(http).stream(req())]
    assert route.called
    assert "".join(e.delta or "" for e in evs) == "Hello"
    assert evs[-1].finish_reason == "stop" and evs[-1].usage.total_tokens == 4


@respx.mock
async def test_gemini_stream_tool_call(http):
    body = sse((None, {"candidates": [{"content": {"parts": [{"functionCall": {"name": "f", "args": {"a": 1}}}]},
                                       "finishReason": "STOP"}]}))
    respx.post(f"{GBASE}/models/m1:streamGenerateContent", params={"alt": "sse"}).respond(content=body)
    evs = [e async for e in gm(http).stream(req(tools=[TOOL]))]
    d = evs[0].tool_call_deltas[0]
    assert d["function"]["name"] == "f" and json.loads(d["function"]["arguments"]) == {"a": 1}
    assert evs[-1].finish_reason == "tool_calls"


async def test_gemini_not_configured(http, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    p = GeminiProvider(http)
    assert not p.is_configured()
    with pytest.raises(ProviderNotConfigured):
        await p.chat(req())
