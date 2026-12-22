import json

import httpx
import pytest

from gateway.config import Settings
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
from gateway.providers.base import classify_exception, classify_status
from gateway.providers.bedrock import BedrockProvider
from gateway.providers.factory import ProviderFactory
from gateway.providers.mock import MockProvider
from gateway.providers.sse import iter_sse
from gateway.providers.tools import (
    anthropic_content_to_openai,
    anthropic_tools_to_openai,
    gemini_parts_to_openai,
    gemini_tools_to_openai,
    messages_to_anthropic,
    messages_to_gemini,
    openai_tools_to_anthropic,
    openai_tools_to_gemini,
    tool_choice_to_anthropic,
    tool_choice_to_gemini,
)

WEATHER = ToolDef(
    function=ToolFunction(
        name="get_weather",
        description="Weather",
        parameters={
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
            "additionalProperties": False,
        },
    )
)


def req(text="hello", model="m", **kw):
    return ProviderRequest(model_id=model, messages=[ChatMessage(role="user", content=text)], **kw)


async def _alines(lines):
    for ln in lines:
        yield ln


async def test_sse_parser():
    lines = ["event: a", "data: 1", "", ": comment", "data: x", "data: y", "", "data: tail"]
    out = [m async for m in iter_sse(_alines(lines))]
    assert out == [("a", "1"), (None, "x\ny"), (None, "tail")]


def test_status_classification():
    assert isinstance(classify_status("p", 429), ProviderRateLimited)
    assert isinstance(classify_status("p", 500), ProviderUnavailable)
    assert isinstance(classify_status("p", 503), ProviderUnavailable)
    assert isinstance(classify_status("p", 400), ProviderBadRequest)
    assert isinstance(classify_status("p", 422), ProviderBadRequest)
    assert not classify_status("p", 400).retryable
    assert isinstance(classify_status("p", 401), ProviderAuthError)
    assert classify_status("p", 401).status_code == 401
    assert isinstance(classify_status("p", 408), ProviderTimeout)
    e = classify_status("p", 400, json.dumps({"error": {"message": "bad model"}}))
    assert "bad model" in str(e)


def test_exception_classification():
    assert isinstance(classify_exception("p", httpx.ReadTimeout("x")), ProviderTimeout)
    assert isinstance(classify_exception("p", httpx.ConnectError("x")), ProviderUnavailable)
    assert classify_exception("p", httpx.ConnectError("x")).retryable


def test_anthropic_tool_round_trip():
    a = openai_tools_to_anthropic([WEATHER])
    assert a[0]["name"] == "get_weather" and a[0]["input_schema"]["required"] == ["city"]
    back = anthropic_tools_to_openai(a)
    assert back[0].function.name == "get_weather"
    assert back[0].function.parameters == WEATHER.function.parameters
    assert openai_tools_to_anthropic(None) is None


def test_gemini_tool_round_trip():
    g = openai_tools_to_gemini([WEATHER])
    decl = g[0]["functionDeclarations"][0]
    assert decl["name"] == "get_weather"
    assert "additionalProperties" not in decl["parameters"]
    back = gemini_tools_to_openai(g)
    assert back[0].function.name == "get_weather"
    assert back[0].function.parameters["properties"] == {"city": {"type": "string"}}


def test_tool_choice():
    assert tool_choice_to_anthropic("auto") == {"type": "auto"}
    assert tool_choice_to_anthropic("required") == {"type": "any"}
    assert tool_choice_to_anthropic({"type": "function", "function": {"name": "x"}}) == {
        "type": "tool",
        "name": "x",
    }
    assert tool_choice_to_gemini("required")["functionCallingConfig"]["mode"] == "ANY"
    c = tool_choice_to_gemini({"type": "function", "function": {"name": "x"}})
    assert c["functionCallingConfig"]["allowedFunctionNames"] == ["x"]
    assert tool_choice_to_gemini(None) is None


def _convo():
    return [
        ChatMessage(role="system", content="be brief"),
        ChatMessage(role="user", content="weather in Paris?"),
        ChatMessage(
            role="assistant",
            content=None,
            tool_calls=[
                ToolCall(id="c1", function={"name": "get_weather", "arguments": '{"city":"Paris"}'}),
                ToolCall(id="c2", function={"name": "get_weather", "arguments": '{"city":"Rome"}'}),
            ],
        ),
        ChatMessage(role="tool", tool_call_id="c1", content='{"temp": 20}'),
        ChatMessage(role="tool", tool_call_id="c2", content="sunny"),
    ]


def test_messages_to_anthropic_tool_flow():
    system, msgs = messages_to_anthropic(_convo())
    assert system == "be brief"
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    uses = msgs[1]["content"]
    assert uses[0] == {"type": "tool_use", "id": "c1", "name": "get_weather", "input": {"city": "Paris"}}
    results = msgs[2]["content"]
    assert [r["tool_use_id"] for r in results] == ["c1", "c2"]
    assert results[0]["type"] == "tool_result"


def test_messages_to_gemini_tool_flow():
    system, contents = messages_to_gemini(_convo())
    assert system == {"parts": [{"text": "be brief"}]}
    assert [c["role"] for c in contents] == ["user", "model", "user"]
    assert contents[1]["parts"][0]["functionCall"] == {"name": "get_weather", "args": {"city": "Paris"}}
    frs = [p["functionResponse"] for p in contents[2]["parts"]]
    assert frs[0] == {"name": "get_weather", "response": {"temp": 20}}
    assert frs[1]["response"] == {"result": "sunny"}


def test_response_to_openai_tool_calls():
    text, calls = anthropic_content_to_openai(
        [{"type": "text", "text": "ok"}, {"type": "tool_use", "id": "t", "name": "f", "input": {"a": 1}}]
    )
    assert text == "ok" and calls[0].id == "t" and json.loads(calls[0].function["arguments"]) == {"a": 1}
    text, calls = gemini_parts_to_openai([{"functionCall": {"name": "f", "args": {"a": 1}}}])
    assert text is None and calls[0].function["name"] == "f"


def test_image_translation():
    from gateway.contracts.chat import ContentPart

    m = ChatMessage(
        role="user",
        content=[
            ContentPart(type="text", text="what"),
            ContentPart(type="image_url", image_url={"url": "data:image/png;base64,AAAA"}),
        ],
    )
    _, a = messages_to_anthropic([m])
    assert a[0]["content"][1]["source"] == {"type": "base64", "media_type": "image/png", "data": "AAAA"}
    _, g = messages_to_gemini([m])
    assert g[0]["parts"][1]["inlineData"] == {"mimeType": "image/png", "data": "AAAA"}


# ---- mock


async def test_mock_echo_and_usage():
    m = MockProvider()
    r = req("hi there [EMAIL_1]")
    resp = await m.chat(r)
    assert resp.content == "Echo: hi there [EMAIL_1]"
    assert resp.finish_reason == "stop"
    assert resp.usage.total_tokens == resp.usage.input_tokens + resp.usage.output_tokens > 0
    assert m.last_request is r


async def test_mock_tool_call():
    m = MockProvider()
    resp = await m.chat(req("What's the weather?", tools=[WEATHER]))
    assert resp.finish_reason == "tool_calls" and resp.content is None
    assert resp.tool_calls[0].function["name"] == "get_weather"
    assert json.loads(resp.tool_calls[0].function["arguments"]) == {"city": "San Francisco"}
    # no tools -> echo
    resp = await m.chat(req("weather"))
    assert resp.content == "Echo: weather"


async def test_mock_stream_word_by_word():
    m = MockProvider()
    evs = [e async for e in m.stream(req("one two three"))]
    text = "".join(e.delta or "" for e in evs)
    assert text == "Echo: one two three"
    assert len([e for e in evs if e.delta]) == 4
    assert evs[-1].finish_reason == "stop" and evs[-1].usage.output_tokens > 0


async def test_mock_stream_tool_call():
    m = MockProvider()
    evs = [e async for e in m.stream(req("weather?", tools=[WEATHER]))]
    assert evs[0].tool_call_deltas[0]["function"]["name"] == "get_weather"
    assert evs[-1].finish_reason == "tool_calls"


async def test_mock_fail_and_slow():
    m = MockProvider()
    with pytest.raises(ProviderUnavailable) as ei:
        await m.chat(req(model="mock-fail"))
    assert ei.value.retryable
    with pytest.raises(ProviderTimeout):
        await m.chat(req(model="mock-slow", timeout_s=0.05))
    with pytest.raises(ProviderUnavailable):
        _ = [e async for e in m.stream(req(model="mock-fail"))]


# ---- factory / bedrock


def test_factory_status_and_get(monkeypatch):
    for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "MISTRAL_API_KEY",
              "GROQ_API_KEY", "TOGETHER_API_KEY", "OLLAMA_BASE_URL", "AWS_ACCESS_KEY_ID",
              "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(k, raising=False)
    s = Settings(_env_file=None, OPENAI_API_KEY="sk-x", OLLAMA_BASE_URL="http://localhost:11434")
    f = ProviderFactory(s, httpx.AsyncClient())
    st = dict(f.status())
    assert st["mock"] and st["openai"] and st["ollama"]
    assert not st["anthropic"] and not st["gemini"] and not st["bedrock"]
    assert f.get("openai").name == "openai"
    assert f.get("openai") is f.get("openai")
    assert f.get("ollama").base_url == "http://localhost:11434/v1"
    with pytest.raises(ProviderNotConfigured):
        f.get("anthropic")
    with pytest.raises(ProviderNotConfigured):
        f.get("nope")


async def test_bedrock_stub(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(k, raising=False)
    b = BedrockProvider()
    assert not b.is_configured()
    with pytest.raises(ProviderNotConfigured, match="not configured"):
        await b.chat(req())
    with pytest.raises(ProviderNotConfigured):
        _ = [e async for e in b.stream(req())]
