from __future__ import annotations

import httpx
import pytest
import respx

from gateway.config import Settings
from gateway.storage.kv import MemoryKV
from gateway.storage.seed import seed
from gateway.storage.sql.db import make_engine
from gateway.storage.sql.store import SqlStore
from tests.integration.chat_helpers import body, build_app, hdr
from tests.integration.test_otlp_pipeline import mk


@pytest.fixture(autouse=True)
def _no_aws(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_REGION",
              "BEDROCK_BASE_URL"):
        monkeypatch.delenv(k, raising=False)


async def _seeded(settings: Settings):
    s = SqlStore(make_engine("sqlite+aiosqlite:///:memory:"), MemoryKV())
    await s.init()
    await seed(s, settings)
    return s


async def test_bedrock_models_disabled_without_creds():
    s = await _seeded(mk())
    for a in ("bedrock-claude", "bedrock-llama"):
        m = await s.models.get(a)
        assert m.provider == "bedrock" and m.enabled is False and "external" in m.tags
    assert (await s.models.get("mock-echo-b")).enabled
    await s.dispose()


async def test_bedrock_models_enabled_with_creds():
    s = await _seeded(mk(AWS_ACCESS_KEY_ID="AK", AWS_SECRET_ACCESS_KEY="SK"))
    assert (await s.models.get("bedrock-claude")).enabled is True
    await s.dispose()


async def test_demo_routes_seeded_and_edits_preserved():
    s = await _seeded(mk())
    ab = await s.routes.get("ab-test")
    assert ab.strategy == "weighted" and ab.weights == {"mock-echo": 70, "mock-echo-b": 30}
    assert (await s.routes.get("canary-release")).canary_percent == 10
    assert (await s.routes.get("fastest")).strategy == "latency"
    m = await s.models.get("mock-echo-b")
    assert m.input_cost_per_1k != (await s.models.get("mock-echo")).input_cost_per_1k
    await s.models.upsert(m.model_copy(update={"model_id": "edited"}))
    await seed(s, mk())
    assert (await s.models.get("mock-echo-b")).model_id == "edited"
    await s.dispose()


@respx.mock
async def test_bedrock_alias_served_end_to_end():
    route = respx.post(url__regex=r"http://bedrock\.test/model/.+/converse").mock(
        return_value=httpx.Response(200, json={
            "output": {"message": {"role": "assistant", "content": [{"text": "from bedrock"}]}},
            "stopReason": "end_turn", "usage": {"inputTokens": 4, "outputTokens": 3}}))
    s = mk(AWS_ACCESS_KEY_ID="AKIATEST", AWS_SECRET_ACCESS_KEY="SECRETSECRET",
           BEDROCK_BASE_URL="http://bedrock.test", AWS_REGION="us-east-1", MOCK_FALLBACK="false")
    async with build_app(s) as (_app, client, store):
        from gateway.storage.seed import create_api_key
        _, raw = await create_api_key(store, s, tenant_id="globex",
                                      application_id="support-bot", name="t")
        r = await client.post("/v1/chat/completions", headers=hdr(raw),
                              json=body("bedrock-claude", "hi"))
        assert r.status_code == 200, r.text
        assert r.json()["choices"][0]["message"]["content"] == "from bedrock"
        assert route.called and "SECRETSECRET" not in r.text
        assert route.calls[0].request.headers["authorization"].startswith("AWS4-HMAC-SHA256")
