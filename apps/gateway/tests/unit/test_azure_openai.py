"""UC57: Azure OpenAI adapter against httpx.MockTransport fakes (never real Azure)."""
from __future__ import annotations

import json

import httpx
import pytest

from gateway.contracts.chat import ChatMessage
from gateway.contracts.provider import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderNotConfigured,
    ProviderRateLimited,
    ProviderRequest,
    ProviderUnavailable,
)
from gateway.providers.azure_openai import AzureOpenAIProvider, valid_resource
from gateway.providers.embeddings import get_embedder
from gateway.providers.factory import ProviderFactory

KEY = "azure-key-0123456789abcdef"


def req(model="my-gpt4o"):
    return ProviderRequest(model_id=model, max_tokens=50,
                           messages=[ChatMessage(role="user", content="hi")])


def prov(handler, **kw):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    kw.setdefault("resource", "contoso")
    kw.setdefault("api_key", KEY)
    return AzureOpenAIProvider(http, **kw)


async def test_chat_url_header_payload():
    seen = {}

    def h(r: httpx.Request):
        seen.update(url=str(r.url), headers=r.headers, body=json.loads(r.content))
        return httpx.Response(200, json={
            "model": "gpt-4o-2024-08-06",
            "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}})

    resp = await prov(h).chat(req())
    assert seen["url"] == ("https://contoso.openai.azure.com/openai/deployments/my-gpt4o/"
                           "chat/completions?api-version=2024-10-21")
    assert seen["headers"]["api-key"] == KEY and "authorization" not in seen["headers"]
    assert "model" not in seen["body"] and seen["body"]["max_completion_tokens"] == 50
    assert resp.content == "hello" and resp.usage.total_tokens == 5


async def test_custom_api_version_and_endpoint():
    seen = {}

    def h(r):
        seen["url"] = str(r.url)
        return httpx.Response(200, json={"choices": [{"message": {"content": "x"}}]})

    await prov(h, resource=None, endpoint="https://gw.internal/", api_version="2025-01-01-preview"
               ).chat(req("d1"))
    assert seen["url"] == ("https://gw.internal/openai/deployments/d1/chat/completions"
                           "?api-version=2025-01-01-preview")


async def test_stream():
    sse = (
        'data: {"choices":[],"prompt_filter_results":[{"prompt_index":0}]}\n\n'
        'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"lo"},"finish_reason":"stop"}]}\n\n'
        'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":2}}\n\n'
        "data: [DONE]\n\n")

    def h(r):
        assert json.loads(r.content)["stream"] is True
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    evs = [e async for e in prov(h).stream(req())]
    assert "".join(e.delta or "" for e in evs) == "Hello"
    assert any(e.finish_reason == "stop" for e in evs)
    assert [e.usage.total_tokens for e in evs if e.usage] == [6]


@pytest.mark.parametrize("status,exc", [
    (401, ProviderAuthError), (403, ProviderAuthError), (429, ProviderRateLimited),
    (500, ProviderUnavailable), (503, ProviderUnavailable), (404, ProviderBadRequest),
    (400, ProviderBadRequest)])
async def test_error_mapping_no_key_leak(status, exc):
    def h(r):
        return httpx.Response(status, json={"error": {"code": "x", "message": "boom"}})

    with pytest.raises(exc) as e:
        await prov(h).chat(req())
    assert KEY not in str(e.value)


async def test_content_filter_is_bad_request():
    def h(r):
        return httpx.Response(400, json={"error": {
            "code": "content_filter", "message": "The prompt was filtered"}})

    with pytest.raises(ProviderBadRequest) as e:
        await prov(h).chat(req())
    assert "filtered" in str(e.value)


async def test_stream_error_status():
    with pytest.raises(ProviderRateLimited):
        async for _ in prov(lambda r: httpx.Response(429, json={})).stream(req()):
            pass


async def test_embeddings():
    seen = {}

    def h(r):
        seen.update(url=str(r.url), key=r.headers["api-key"], body=json.loads(r.content))
        return httpx.Response(200, json={
            "data": [{"index": 1, "embedding": [0.0, 1.0]}, {"index": 0, "embedding": [1.0, 0.0]}],
            "usage": {"prompt_tokens": 7}})

    p = prov(h)
    res = await p.make_embedder().embed("emb-dep", ["a", "b"], None, 5)
    assert seen["url"].startswith("https://contoso.openai.azure.com/openai/deployments/emb-dep/"
                                  "embeddings?api-version=")
    assert res.vectors == [[1.0, 0.0], [0.0, 1.0]] and res.input_tokens == 7
    assert seen["key"] == KEY and "model" not in seen["body"]


def test_bad_resource_names_rejected():
    for bad in ("evil.com/x", "a b", "x@y", "", None, "-lead", "a" * 64):
        assert not valid_resource(bad)
        assert not prov(lambda r: None, resource=bad).is_configured()
    assert valid_resource("contoso-eastus2")


async def test_deployment_is_url_encoded():
    seen = {}

    def h(r):
        seen["raw"] = r.url.raw_path.decode()
        return httpx.Response(200, json={"choices": [{"message": {"content": "x"}}]})

    await prov(h).chat(req("a/b?c"))
    assert "/deployments/a%2Fb%3Fc/chat/completions" in seen["raw"]


async def test_not_configured():
    p = AzureOpenAIProvider(httpx.AsyncClient(), resource="contoso")  # no key
    assert not p.is_configured()
    with pytest.raises(ProviderNotConfigured):
        await p.chat(req())


def test_factory_registration_and_embedder(settings):
    s = settings.model_copy(update={"azure_openai_api_key": KEY,
                                    "azure_openai_resource": "contoso"})
    f = ProviderFactory(s, httpx.AsyncClient())
    assert ("azure_openai", True) in f.status()
    a = f.get("azure_openai")
    assert isinstance(a, AzureOpenAIProvider)

    class M:
        provider = "azure_openai"
    assert get_embedder(f, s, M()).name == "azure_openai"


def test_factory_unconfigured(settings):
    f = ProviderFactory(settings, httpx.AsyncClient())
    assert ("azure_openai", False) in f.status()
    with pytest.raises(ProviderNotConfigured):
        f.get("azure_openai")
