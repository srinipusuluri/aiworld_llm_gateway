from __future__ import annotations

import base64
import struct

import pytest
import pytest_asyncio

from gateway.contracts.admin import LogFilters
from gateway.contracts.policy import GuardrailPolicy, ModelPolicy
from gateway.providers import embeddings as emb
from gateway.storage.seed import create_api_key
from tests.integration.chat_helpers import body, hdr


@pytest_asyncio.fixture
async def key(store, settings):
    _, raw = await create_api_key(store, settings, tenant_id="acme", application_id=None,
                                  name="emb")
    return raw


@pytest_asyncio.fixture
async def other_key(store, settings):
    _, raw = await create_api_key(store, settings, tenant_id="globex", application_id=None,
                                  name="emb2")
    return raw


@pytest.fixture
def spy(monkeypatch):
    calls: list[list[str]] = []
    orig = emb.MockEmbedder.embed

    async def wrapped(self, model_id, texts, dimensions, timeout_s):
        calls.append(list(texts))
        return await orig(self, model_id, texts, dimensions, timeout_s)
    monkeypatch.setattr(emb.MockEmbedder, "embed", wrapped)
    return calls


def ereq(inp, model="embed-mock", **extra):
    return {"model": model, "input": inp, **extra}


async def test_shape_single_and_list(client, key):
    r = await client.post("/v1/embeddings", json=ereq("hello world"), headers=hdr(key))
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["object"] == "list" and j["model"] == "embed-mock"
    assert len(j["data"]) == 1 and j["data"][0]["object"] == "embedding"
    assert j["data"][0]["index"] == 0 and len(j["data"][0]["embedding"]) == 256
    assert j["usage"]["prompt_tokens"] > 0 and j["usage"]["total_tokens"] > 0
    assert j["gateway"]["provider"] == "mock"
    assert r.headers["x-gateway-provider"] == "mock" and "x-ratelimit-limit" in r.headers
    r = await client.post("/v1/embeddings", json=ereq(["a b", "c d", "e f"]), headers=hdr(key))
    assert [d["index"] for d in r.json()["data"]] == [0, 1, 2]


async def test_normalised_deterministic_and_dimensions(client, key):
    a = (await client.post("/v1/embeddings", json=ereq("same text"), headers=hdr(key))).json()
    b = (await client.post("/v1/embeddings", json=ereq("same text"), headers=hdr(key))).json()
    va = a["data"][0]["embedding"]
    assert va == b["data"][0]["embedding"]
    assert abs(sum(x * x for x in va) - 1.0) < 1e-5
    r = await client.post("/v1/embeddings", json=ereq("same text", dimensions=64),
                          headers=hdr(key))
    assert len(r.json()["data"][0]["embedding"]) == 64
    r = await client.post("/v1/embeddings", json=ereq("x", dimensions=0), headers=hdr(key))
    assert r.status_code == 400


async def test_base64_encoding(client, key):
    f = (await client.post("/v1/embeddings", json=ereq("hello"), headers=hdr(key))).json()
    b = (await client.post("/v1/embeddings", json=ereq("hello", encoding_format="base64"),
                           headers=hdr(key))).json()
    raw = base64.b64decode(b["data"][0]["embedding"])
    vals = struct.unpack(f"<{len(raw) // 4}f", raw)
    assert len(vals) == 256
    assert all(abs(x - y) < 1e-6 for x, y in zip(vals, f["data"][0]["embedding"], strict=True))


async def test_cosine_ordering(client, key):
    r = await client.post("/v1/embeddings", json=ereq([
        "the quick brown fox jumps over the lazy dog",
        "a quick brown fox jumped over a lazy dog",
        "quarterly revenue forecast for enterprise software"]), headers=hdr(key))
    v = [d["embedding"] for d in r.json()["data"]]
    assert emb.cosine(v[0], v[1]) > emb.cosine(v[0], v[2]) + 0.2


async def test_cache_hit_second_call_and_cost(client, key, spy, store):
    r1 = await client.post("/v1/embeddings", json=ereq(["alpha beta", "gamma"]),
                           headers=hdr(key))
    assert r1.headers["x-gateway-cache"] == "miss" and len(spy) == 1
    r2 = await client.post("/v1/embeddings", json=ereq(["alpha beta", "gamma"]),
                           headers=hdr(key))
    assert r2.headers["x-gateway-cache"] == "hit" and len(spy) == 1
    assert r2.json()["data"] == r1.json()["data"]
    r3 = await client.post("/v1/embeddings", json=ereq(["alpha beta", "delta"]),
                           headers=hdr(key))
    assert r3.headers["x-gateway-cache"] == "partial" and spy[-1] == ["delta"]
    assert r3.json()["data"][0] == r1.json()["data"][0]


async def test_cache_is_per_tenant(client, key, other_key, spy):
    await client.post("/v1/embeddings", json=ereq("shared text"), headers=hdr(key))
    r = await client.post("/v1/embeddings", json=ereq("shared text"), headers=hdr(other_key))
    assert r.headers["x-gateway-cache"] == "miss" and len(spy) == 2


async def test_pii_redacted_before_provider_and_cache_on_redacted(client, key, spy):
    r1 = await client.post("/v1/embeddings", json=ereq("contact bob@example.com today"),
                           headers=hdr(key))
    assert r1.status_code == 200
    assert spy[0] == ["contact [EMAIL_1] today"]
    assert r1.json()["gateway"]["pii_redactions"] == {"EMAIL": 1}
    r2 = await client.post("/v1/embeddings", json=ereq("contact alice@corp.org today"),
                           headers=hdr(key))
    assert r2.headers["x-gateway-cache"] == "hit" and len(spy) == 1  # same redacted text
    assert r2.json()["data"] == r1.json()["data"]


async def test_pii_block_mode(client, store, key, spy):
    await store.guardrails.put(GuardrailPolicy(tenant_id="acme", pii_mode="block"))
    r = await client.post("/v1/embeddings", json=ereq("bob@example.com"), headers=hdr(key))
    assert r.status_code == 400 and r.json()["error"]["code"] == "pii_blocked"
    assert spy == []
    items, _ = await store.logs.list("acme", LogFilters(status="blocked"), 10)
    assert len(items) == 1 and items[0].model_alias == "embed-mock"


async def test_cost_and_log_row(client, store, key):
    text = "word " * 800  # 4000 chars ~ 1000 tokens
    r = await client.post("/v1/embeddings", json=ereq(text, model="embed-small"),
                          headers=hdr(key))
    assert r.status_code == 200, r.text  # no OpenAI key: mock embedder substitutes
    assert r.json()["gateway"]["provider"] == "mock"
    cost = r.json()["gateway"]["cost_usd"]
    assert cost == pytest.approx(0.00002, rel=0.01)
    assert r.headers["x-gateway-cost-usd"] == f"{cost:.6f}"
    rec = await store.logs.get(r.headers["x-request-id"], "acme")
    assert rec.status == "success" and rec.model_alias == "embed-small"
    assert rec.output_tokens == 0 and rec.input_tokens == r.json()["usage"]["prompt_tokens"]
    assert rec.cost_usd == pytest.approx(cost) and rec.provider == "mock"
    assert rec.provider_model == "text-embedding-3-small"


async def test_capability_mismatch(client, key):
    r = await client.post("/v1/chat/completions", json=body(model="embed-mock"),
                          headers=hdr(key))
    assert r.status_code == 400 and r.json()["error"]["code"] == "capability_not_supported"
    r = await client.post("/v1/embeddings", json=ereq("hi", model="mock-echo"), headers=hdr(key))
    assert r.status_code == 400 and r.json()["error"]["code"] == "capability_not_supported"


async def test_size_guards(client, key):
    r = await client.post("/v1/embeddings", json=ereq(["x"] * 257), headers=hdr(key))
    assert r.status_code == 400 and "256" in r.json()["error"]["message"]
    r = await client.post("/v1/embeddings", json=ereq(["x"] * 256), headers=hdr(key))
    assert r.status_code == 200 and len(r.json()["data"]) == 256
    for bad in ("", ["ok", "  "], []):
        r = await client.post("/v1/embeddings", json=ereq(bad), headers=hdr(key))
        assert r.status_code == 400, bad
    r = await client.post("/v1/embeddings", json=ereq("y" * 100_001), headers=hdr(key))
    assert r.status_code == 400
    r = await client.post("/v1/embeddings", json=ereq("a", encoding_format="nope"),
                          headers=hdr(key))
    assert r.status_code == 400


async def test_authz_alias_filtering_and_auth(client, demo_api_key, store, key):
    r = await client.post("/v1/embeddings", json=ereq("hi"))
    assert r.status_code == 401
    # demo app is locked to an allow-list that excludes embedding models
    r = await client.post("/v1/embeddings", json=ereq("hi"), headers=hdr(demo_api_key))
    assert r.status_code == 403 and r.json()["error"]["code"] == "model_not_allowed"
    await store.policies.create(ModelPolicy(id="p_noemb", tenant_id="acme",
                                            model_alias="embed-mock", allowed=False))
    r = await client.post("/v1/embeddings", json=ereq("hi"), headers=hdr(key))
    assert r.status_code == 403
    r = await client.post("/v1/embeddings", json=ereq("hi", model="nope"), headers=hdr(key))
    assert r.status_code == 404


async def test_budget_input_tokens_only(client, store, key):
    await store.policies.create(ModelPolicy(id="p_b", tenant_id="acme", model_alias="embed-mock",
                                            allowed=True, daily_token_budget=3))
    r = await client.post("/v1/embeddings", json=ereq("short"), headers=hdr(key))
    assert r.status_code == 200  # ~2 tokens; no output reservation
    r = await client.post("/v1/embeddings", json=ereq("this text is long enough to exceed"),
                          headers=hdr(key))
    assert r.status_code == 429 and r.json()["error"]["code"] == "quota_exceeded"


async def test_models_list_shows_embedding_capability(client, key):
    r = await client.get("/v1/models", headers=hdr(key))
    m = {x["id"]: x for x in r.json()["data"]}
    assert m["embed-mock"]["gateway"]["capabilities"]["embeddings"] is True
    assert m["mock-echo"]["gateway"]["capabilities"]["embeddings"] is False


async def test_embed_texts_helper(app, client, store):
    await client.get("/healthz")  # ensure app is initialised
    from gateway.deps import ensure_ready
    await ensure_ready(app)
    vecs = await emb.embed_texts(app.state, "acme", "embed-mock", ["hello world", "bye"])
    assert len(vecs) == 2 and len(vecs[0]) == 256
    with pytest.raises(Exception, match="not an embedding model"):
        await emb.embed_texts(app.state, "acme", "mock-echo", ["x"])
