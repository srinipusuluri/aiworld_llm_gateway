"""UC55 secrets admin API + UC56 BYOK end to end (fake upstream, no network)."""
from __future__ import annotations

import json
import logging

import httpx
import pytest_asyncio
import sqlalchemy as sa

from gateway.config import Settings
from gateway.main import create_app
from gateway.providers.factory import ProviderFactory
from gateway.security import byok as byok_rt
from gateway.security.crypto import Keyring, set_keyring
from gateway.storage.kv import MemoryKV
from gateway.storage.seed import create_api_key, seed
from gateway.storage.sql.db import make_engine
from gateway.storage.sql.store import SqlStore

PLATFORM_KEY = "sk-platform-key-AAAA1111"
ACME_KEY = "sk-acme-own-key-BBBB2222"
GLOBEX_KEY = "sk-globex-own-key-CCCC3333"
DEMO = "sk-gw-demo-key-for-tests-0123456789"


def chat(model="gpt-4o-mini"):
    return {"model": model, "messages": [{"role": "user", "content": "hello"}]}


@pytest_asyncio.fixture
async def env(monkeypatch):
    monkeypatch.setenv("UC56_PLATFORM", PLATFORM_KEY)
    seen: list[dict] = []

    def upstream(r: httpx.Request):
        seen.append({"url": str(r.url), "auth": r.headers.get("authorization"),
                     "api_key": r.headers.get("api-key")})
        return httpx.Response(200, json={
            "model": "x", "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})

    settings = Settings(
        _env_file=None, ENVIRONMENT="test", API_KEY_PEPPER="test-pepper",
        JWT_SECRET="test-jwt-secret-0123456789abcdef0123456789",
        DATABASE_URL="sqlite+aiosqlite:///:memory:", DEMO_API_KEY=DEMO,
        ADMIN_USERNAME="admin", ADMIN_PASSWORD="test-admin-password",
        OPENAI_API_KEY="env:UC56_PLATFORM", MOCK_FALLBACK="false",
        GATEWAY_MASTER_KEY="master-key-one", AZURE_OPENAI_RESOURCE="platform-res")
    kv = MemoryKV()
    store = SqlStore(make_engine("sqlite+aiosqlite:///:memory:"), kv)
    await store.init()
    await seed(store, settings)
    http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    app = create_app(settings, kv=kv, store=store, http=http,
                     providers=ProviderFactory(settings, http))
    byok_rt.invalidate()
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        tok = (await c.post("/auth/token", json={"username": "admin",
                                                 "password": "test-admin-password"})).json()
        platform = {"Authorization": f"Bearer {tok['access_token']}"}
        from datetime import UTC, datetime

        from gateway.contracts.registry import Application
        await store.applications.create(Application(
            id="uc56-app", tenant_id="acme", name="UC56", allowed_models=["*"],
            created_at=datetime.now(UTC)))
        _, demo_raw = await create_api_key(store, settings, tenant_id="acme",
                                           application_id="uc56-app", name="d", roles=["app"])
        _, raw = await create_api_key(store, settings, tenant_id="acme", application_id=None,
                                      name="a", roles=["tenant_admin"])
        _, graw = await create_api_key(store, settings, tenant_id="globex", application_id=None,
                                       name="g", roles=["tenant_admin"])
        yield {"c": c, "seen": seen, "store": store, "platform": platform,
               "acme": {"X-API-Key": raw}, "globex": {"X-API-Key": graw},
               "demo": {"X-API-Key": demo_raw}, "settings": settings}
    await http.aclose()
    await store.dispose()
    set_keyring(None)
    byok_rt.invalidate()


# ------------------------------------------------------------------ BYOK
async def test_platform_key_used_when_no_tenant_key(env):
    r = await env["c"].post("/v1/chat/completions", json=chat(), headers=env["demo"])
    assert r.status_code == 200, r.text
    assert env["seen"][-1]["auth"] == f"Bearer {PLATFORM_KEY}"


async def test_byok_crud_masked_and_write_only(env):
    c = env["c"]
    r = await c.put("/admin/byok/keys/openai", json={"api_key": ACME_KEY, "label": "acme prod"},
                    headers=env["acme"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["masked"] == "****2222" and body["provider"] == "openai"
    assert ACME_KEY not in r.text and "ciphertext" not in r.text
    got = await c.get("/admin/byok/keys", headers=env["acme"])
    assert [k["provider"] for k in got.json()] == ["openai"] and ACME_KEY not in got.text
    one = await c.get("/admin/byok/keys/openai", headers=env["acme"])
    assert ACME_KEY not in one.text
    # at rest: ciphertext only, bound to tenant+provider via AAD
    async with env["store"].engine.connect() as conn:
        row = (await conn.execute(sa.text("SELECT * FROM tenant_provider_keys"))).mappings().one()
    assert ACME_KEY not in json.dumps(dict(row), default=str)
    assert row["ciphertext"].startswith("gwe1.k1.")
    d = await c.delete("/admin/byok/keys/openai", headers=env["acme"])
    assert d.status_code == 204
    assert (await c.get("/admin/byok/keys/openai", headers=env["acme"])).status_code == 404


async def test_tenant_key_wins_and_is_isolated(env):
    c = env["c"]
    await c.put("/admin/byok/keys/openai", json={"api_key": ACME_KEY}, headers=env["acme"])
    r = await c.post("/v1/chat/completions", json=chat(), headers=env["demo"])  # acme app key
    assert r.status_code == 200
    assert env["seen"][-1]["auth"] == f"Bearer {ACME_KEY}"
    assert ACME_KEY not in r.text and PLATFORM_KEY not in r.text
    # globex has no key: platform key; and globex admin cannot see acme's key
    _, gdemo = await create_api_key(env["store"], env["settings"], tenant_id="globex",
                                    application_id="support-bot", name="gapp", roles=["app"])
    r = await c.post("/v1/chat/completions", json=chat(), headers={"X-API-Key": gdemo})
    assert r.status_code == 200
    assert env["seen"][-1]["auth"] == f"Bearer {PLATFORM_KEY}"
    lst = await c.get("/admin/byok/keys", headers=env["globex"])
    assert lst.json() == []
    cross = await c.get("/admin/byok/keys?tenant_id=acme", headers=env["globex"])
    assert cross.status_code == 403


async def test_disable_and_rotate_key(env):
    c = env["c"]
    await c.put("/admin/byok/keys/openai", json={"api_key": ACME_KEY}, headers=env["acme"])
    await c.post("/v1/chat/completions", json=chat(), headers=env["demo"])
    assert env["seen"][-1]["auth"].endswith(ACME_KEY)
    r = await c.patch("/admin/byok/keys/openai", json={"status": "disabled"},
                      headers=env["acme"])
    assert r.json()["status"] == "disabled"
    await c.post("/v1/chat/completions", json=chat(), headers=env["demo"])
    assert env["seen"][-1]["auth"].endswith(PLATFORM_KEY)
    new = "sk-acme-rotated-key-DDDD4444"
    await c.put("/admin/byok/keys/openai", json={"api_key": new}, headers=env["acme"])
    await c.post("/v1/chat/completions", json=chat(), headers=env["demo"])
    assert env["seen"][-1]["auth"] == f"Bearer {new}"


async def test_master_key_rotation_reseals(env):
    c = env["c"]
    await c.put("/admin/byok/keys/openai", json={"api_key": ACME_KEY}, headers=env["acme"])
    set_keyring(Keyring({"k2": "master-key-two", "k1": "master-key-one"}, "k2"))
    byok_rt.invalidate()
    await c.post("/v1/chat/completions", json=chat(), headers=env["demo"])
    assert env["seen"][-1]["auth"].endswith(ACME_KEY)  # old key id still decrypts
    r = await c.post("/admin/byok/rotate-master", headers=env["acme"])
    assert r.json() == {"rotated": 1, "already_current": 0, "failed": 0, "active_key_id": "k2"}
    row = await env["store"].byok.get("acme", "openai")
    assert row["ciphertext"].startswith("gwe1.k2.") and row["key_id"] == "k2"
    set_keyring(Keyring({"k2": "master-key-two"}, "k2"))  # k1 retired
    byok_rt.invalidate()
    await c.post("/v1/chat/completions", json=chat(), headers=env["demo"])
    assert env["seen"][-1]["auth"].endswith(ACME_KEY)


async def test_byok_validation_and_permissions(env):
    c = env["c"]
    r = await c.put("/admin/byok/keys/bedrock", json={"api_key": ACME_KEY}, headers=env["acme"])
    assert r.status_code == 400
    r = await c.put("/admin/byok/keys/azure_openai", json={"api_key": ACME_KEY},
                    headers=env["acme"])
    assert r.status_code == 400  # needs extra.resource
    r = await c.put("/admin/byok/keys/azure_openai", headers=env["acme"],
                    json={"api_key": ACME_KEY, "extra": {"resource": "evil.com/x"}})
    assert r.status_code == 400
    r = await c.put("/admin/byok/keys/openai", json={"api_key": ACME_KEY}, headers=env["demo"])
    assert r.status_code == 403  # app role cannot manage keys
    r = await c.put("/admin/byok/keys/openai", json={"api_key": "short"}, headers=env["acme"])
    assert r.status_code in (400, 422)


async def test_azure_byok_uses_tenant_resource_and_key(env):
    c = env["c"]
    await c.put("/admin/byok/keys/azure_openai", headers=env["acme"], json={
        "api_key": ACME_KEY, "extra": {"resource": "acme-aoai", "api_version": "2025-01-01"}})
    r = await c.post("/v1/chat/completions", json=chat("azure-gpt-4o"), headers=env["demo"])
    assert r.status_code == 200, r.text
    last = env["seen"][-1]
    assert last["url"].startswith("https://acme-aoai.openai.azure.com/openai/deployments/gpt-4o/")
    assert "api-version=2025-01-01" in last["url"]
    assert last["api_key"] == ACME_KEY and last["auth"] is None


async def test_no_secret_in_logs_or_audit(env, caplog):
    c = env["c"]
    with caplog.at_level(logging.DEBUG):
        await c.put("/admin/byok/keys/openai", json={"api_key": ACME_KEY}, headers=env["acme"])
        await c.post("/v1/chat/completions", json=chat(), headers=env["demo"])
        await c.get("/admin/byok/keys", headers=env["acme"])
    assert ACME_KEY not in caplog.text and PLATFORM_KEY not in caplog.text
    audit = await c.get("/admin/audit?tenant_id=acme", headers=env["platform"])
    assert ACME_KEY not in audit.text and PLATFORM_KEY not in audit.text
    logs = await c.get("/admin/logs?tenant_id=acme", headers=env["platform"])
    assert ACME_KEY not in logs.text and PLATFORM_KEY not in logs.text


# ------------------------------------------------------------------ secrets admin
async def test_secrets_list_masked_and_platform_only(env):
    c = env["c"]
    r = await c.get("/admin/secrets/references", headers=env["platform"])
    assert r.status_code == 200
    names = {x["name"] for x in r.json()}
    assert "openai_api_key" in names
    assert PLATFORM_KEY not in r.text and "UC56_PLATFORM" not in r.text
    assert (await c.get("/admin/secrets/references", headers=env["acme"])).status_code == 403


async def test_secrets_test_resolve_and_rotate(env, monkeypatch):
    c = env["c"]
    r = await c.post("/admin/secrets/test-resolve", json={"name": "openai_api_key"},
                     headers=env["platform"])
    assert r.json()["ok"] is True and PLATFORM_KEY not in r.text
    r = await c.post("/admin/secrets/test-resolve", json={"ref": "env:UC56_NOPE"},
                     headers=env["platform"])
    assert r.json()["ok"] is False and r.json()["error"] == "not_found"
    r = await c.post("/admin/secrets/test-resolve", json={"ref": "file:/etc/passwd"},
                     headers=env["platform"])
    assert r.status_code == 400  # outside allowed secret dirs
    r = await c.post("/admin/secrets/test-resolve", json={"name": "nope"},
                     headers=env["platform"])
    assert r.status_code == 404
    # rotation at source picked up live by the provider key after /rotate
    await c.post("/v1/chat/completions", json=chat(), headers=env["demo"])
    assert env["seen"][-1]["auth"] == f"Bearer {PLATFORM_KEY}"
    monkeypatch.setenv("UC56_PLATFORM", "sk-platform-ROTATED-9999")
    r = await c.post("/admin/secrets/rotate", json={"name": "openai_api_key"},
                     headers=env["platform"])
    assert r.json()["ok"] and "ROTATED" not in r.text and r.json()["version"] == 2
    await c.post("/v1/chat/completions", json=chat(), headers=env["demo"])
    assert env["seen"][-1]["auth"] == "Bearer sk-platform-ROTATED-9999"
