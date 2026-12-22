"""Official `openai` SDK against the ASGI app (no network)."""
from __future__ import annotations

import httpx
import pytest
from openai import AsyncOpenAI, NotFoundError, PermissionDeniedError


@pytest.fixture
async def oai(app, demo_api_key):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport) as http:
        yield AsyncOpenAI(base_url="http://test/v1", api_key=demo_api_key, http_client=http,
                          max_retries=0)


async def test_create(oai):
    resp = await oai.chat.completions.create(
        model="mock-echo", messages=[{"role": "user", "content": "hello sdk"}])
    assert resp.id.startswith("chatcmpl-gw-") and resp.model == "mock-echo"
    assert resp.choices[0].message.content == "Echo: hello sdk"
    assert resp.choices[0].finish_reason == "stop"
    assert resp.usage.total_tokens == resp.usage.prompt_tokens + resp.usage.completion_tokens
    extra = resp.model_extra or {}
    assert extra["gateway"]["provider"] == "mock"


async def test_stream(oai):
    stream = await oai.chat.completions.create(
        model="fast", messages=[{"role": "user", "content": "a b c"}], stream=True)
    text, last = "", None
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].delta.content:
            text += chunk.choices[0].delta.content
        last = chunk
    assert text == "Echo: a b c"
    assert last.usage is not None and last.usage.total_tokens > 0
    assert (last.model_extra or {})["gateway"]["request_id"]


async def test_tool_calls(oai):
    resp = await oai.chat.completions.create(
        model="mock-echo", messages=[{"role": "user", "content": "weather?"}],
        tools=[{"type": "function", "function": {"name": "get_weather", "parameters": {
            "type": "object", "properties": {"city": {"type": "string"}}}}}])
    assert resp.choices[0].finish_reason == "tool_calls"
    assert resp.choices[0].message.tool_calls[0].function.name == "get_weather"


async def test_models_list(oai):
    page = await oai.models.list()
    ids = {m.id for m in page.data}
    assert {"fast", "economical", "mock-echo"} <= ids and "premium" not in ids


async def test_errors_map_to_sdk_exceptions(oai):
    with pytest.raises(NotFoundError):
        await oai.chat.completions.create(model="nope", messages=[{"role": "user", "content": "x"}])
    with pytest.raises(PermissionDeniedError):
        await oai.chat.completions.create(model="premium",
                                          messages=[{"role": "user", "content": "x"}])
