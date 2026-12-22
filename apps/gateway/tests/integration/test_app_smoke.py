from __future__ import annotations

import httpx

from gateway.main import create_app


async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert r.headers["x-request-id"]


async def test_ready_anonymous_is_minimal(client):
    r = await client.get("/ready")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


async def test_ready(client, admin_token):
    r = await client.get("/ready", headers={"Authorization": f"Bearer {admin_token}"})
    assert r.status_code == 200
    body = r.json()
    assert body["db"] == "ok" and body["kv"] == "memory" and body["storage"] == "sqlite"
    assert body["ephemeral"] is False
    assert body["providers"]["mock"] is True


async def test_token_and_me_with_admin(client, admin_token):
    r = await client.get("/auth/me", headers={"Authorization": f"Bearer {admin_token}"})
    assert r.status_code == 200
    me = r.json()
    assert me["tenant_id"] == "platform" and "platform_admin" in me["roles"]


async def test_bad_admin_password(client):
    r = await client.post("/auth/token", json={"username": "admin", "password": "nope"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_token"


async def test_me_with_demo_key(client, demo_api_key):
    r = await client.get("/auth/me", headers={"X-API-Key": demo_api_key})
    assert r.status_code == 200
    me = r.json()
    assert me["tenant_id"] == "acme" and me["application_id"] == "salesforce-crm"
    assert me["auth_method"] == "api_key"


async def test_platform_tenant_seeded(store):
    t = await store.tenants.get("platform")
    assert t is not None and t.name == "Platform" and t.status == "active"


async def test_404_is_envelope(client):
    r = await client.get("/nope", headers={"X-Request-ID": "abc-123"})
    assert r.status_code == 404
    err = r.json()["error"]
    assert err["code"] == "not_found" and err["request_id"] == r.headers["x-request-id"]
    assert r.headers["x-request-id"] != "abc-123"  # internal id is always server-made
    assert r.headers["x-client-request-id"] == "abc-123"


async def test_405_envelope_keeps_allow_header(client):
    r = await client.post("/health")
    assert r.status_code == 405
    assert r.json()["error"]["code"] == "invalid_request"
    assert "GET" in r.headers.get("allow", "")


async def test_missing_credentials_envelope(client):
    r = await client.get("/auth/me")
    assert r.status_code == 401 and r.json()["error"]["code"] == "missing_credentials"


async def test_invalid_request_id_replaced(client):
    r = await client.get("/health", headers={"X-Request-ID": "bad id with spaces!"})
    assert r.headers["x-request-id"].startswith("req_")


async def test_prefix_strip_exact(client):
    assert (await client.get("/api/index/health")).status_code == 200
    assert (await client.get("/api/index")).status_code == 404  # "/" has no route
    assert (await client.get("/api/indexer")).status_code == 404  # not a prefix match


async def test_lazy_init_without_lifespan(settings):
    """No lifespan (ASGITransport doesn't run it): first request builds kv/store/seed."""
    app = create_app(settings)
    try:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            assert (await c.get("/health")).status_code == 200
            assert app.state.store is None  # /health does no init
            r = await c.get("/ready")
            assert r.status_code == 200 and r.json()["status"] == "ok"
            assert app.state.store is not None
    finally:
        from gateway.deps import shutdown
        await shutdown(app)


async def test_store_unscoped_none_lookup(store):
    assert await store.applications.get("salesforce-crm", "globex") is None
    assert (await store.applications.get("salesforce-crm", None)).tenant_id == "acme"
    assert (await store.api_keys.get("key_demo", None)).tenant_id == "acme"
    assert await store.api_keys.get("key_demo", "globex") is None
