"""Regression tests for the security-review findings (H1, H2, H5, M3-M6, M8, L1, L6-L8)."""
from __future__ import annotations

import json
import logging
import threading
import time

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from pydantic import ValidationError

from gateway.auth.oidc import OIDCVerifier
from gateway.config import ConfigError, Settings
from gateway.contracts.admin import LogFilters
from gateway.contracts.chat import ChatCompletionRequest
from gateway.contracts.errors import GatewayError
from gateway.contracts.policy import GuardrailPolicy
from gateway.main import create_app
from gateway.storage import seed as seed_mod
from gateway.storage.seed import create_api_key, verify_admin_password
from tests.integration.chat_helpers import body, build_app, hdr

pytest_plugins = ["tests.integration.test_admin_support"]

SECRET = "prod-jwt-secret-abcdefghijklmnopqrstuvwxyz0123"
ISSUER = "https://idp.example.com/"
JWKS_URL = "https://idp.example.com/jwks.json"


def code(r):
    return r.json()["error"]["code"]


def prod(**kw) -> Settings:
    base = dict(_env_file=None, ENVIRONMENT="production", API_KEY_PEPPER="real-pepper-value",
                JWT_SECRET=SECRET)
    base.update(kw)
    return Settings(**base)


# ------------------------------------------------------------------ H1
async def test_tenant_admin_cannot_rotate_or_revoke_higher_role_key(
        ac, store, settings, acme_admin_h):
    rec, _ = await create_api_key(store, settings, tenant_id="acme",
                                  application_id="salesforce-crm", name="pa",
                                  roles=["platform_admin"])
    r = await ac.post(f"/admin/api-keys/{rec.id}/rotate", headers=acme_admin_h)
    assert r.status_code == 403 and code(r) == "permission_denied"
    r = await ac.delete(f"/admin/api-keys/{rec.id}", headers=acme_admin_h)
    assert r.status_code == 403 and code(r) == "permission_denied"
    assert (await store.api_keys.get(rec.id, "acme")).status == "active"


async def test_tenant_admin_can_rotate_own_level_key(ac, store, settings, acme_admin_h):
    rec, _ = await create_api_key(store, settings, tenant_id="acme",
                                  application_id="salesforce-crm", name="dev",
                                  roles=["developer"])
    r = await ac.post(f"/admin/api-keys/{rec.id}/rotate", headers=acme_admin_h)
    assert r.status_code == 200


async def test_platform_admin_key_only_for_platform_tenant(ac, admin_h):
    r = await ac.post("/admin/api-keys", headers=admin_h, json={
        "name": "pa", "application_id": "salesforce-crm", "tenant_id": "acme",
        "roles": ["platform_admin"]})
    assert r.status_code == 400 and code(r) == "invalid_request"
    r = await ac.post("/admin/tenants/platform/applications", headers=admin_h,
                      json={"id": "ops", "name": "Ops"})
    assert r.status_code == 201
    r = await ac.post("/admin/api-keys", headers=admin_h, json={
        "name": "pa", "application_id": "ops", "tenant_id": "platform",
        "roles": ["platform_admin"]})
    assert r.status_code == 201


# ------------------------------------------------------------------ H2
async def test_duplicate_client_request_id_both_logged(client, store, demo_api_key):
    h = {**hdr(demo_api_key), "X-Request-ID": "client-dup-1"}
    r1 = await client.post("/v1/chat/completions", json=body(), headers=h)
    r2 = await client.post("/v1/chat/completions", json=body(), headers=h)
    assert r1.status_code == r2.status_code == 200
    assert r1.headers["x-client-request-id"] == "client-dup-1"
    ids = {r1.headers["x-request-id"], r2.headers["x-request-id"]}
    assert len(ids) == 2 and "client-dup-1" not in ids
    rows, _ = await store.logs.list(None, LogFilters(), 50)
    mine = [r for r in rows if r.client_request_id == "client-dup-1"]
    assert len(mine) == 2 and {r.request_id for r in mine} == ids


async def test_no_client_id_header_when_absent_or_invalid(client):
    r = await client.get("/health")
    assert "x-client-request-id" not in r.headers
    r = await client.get("/health", headers={"X-Request-ID": "bad id!"})
    assert "x-client-request-id" not in r.headers


async def test_add_missing_columns_migration_is_idempotent(tmp_path):
    import sqlalchemy as sa

    from gateway.storage.sql.db import make_engine
    from gateway.storage.sql.store import SqlStore
    url = f"sqlite+aiosqlite:///{tmp_path}/old.db"
    eng = make_engine(url)
    async with eng.begin() as c:  # an "old" schema without the new columns
        await c.execute(sa.text("CREATE TABLE request_logs (request_id VARCHAR(128) "
                                "PRIMARY KEY)"))
        await c.execute(sa.text("CREATE TABLE applications (id VARCHAR(128) PRIMARY KEY)"))
        await c.execute(sa.text("CREATE TABLE model_policies (id VARCHAR(128) PRIMARY KEY)"))
    st = SqlStore(eng)
    await st.init()
    await st.init()
    async with eng.connect() as c:
        cols = {r[1] for r in (await c.execute(sa.text("PRAGMA table_info(request_logs)")))}
    assert "client_request_id" in cols
    await st.dispose()


# ------------------------------------------------------------------ H5
def test_dev_fallback_only_in_dev_envs(monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    for env in ("development", "local", "test"):
        s = Settings(_env_file=None, ENVIRONMENT=env)
        assert s.effective_pepper and s.effective_jwt_secret
    for env in ("production", "staging", "prd", "qa"):
        with pytest.raises(ConfigError):
            Settings(_env_file=None, ENVIRONMENT=env)


def test_vercel_never_uses_dev_secrets(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    with pytest.raises(ConfigError):
        Settings(_env_file=None, ENVIRONMENT="development")


def test_short_jwt_secret_rejected_outside_dev(monkeypatch):
    with pytest.raises(ConfigError, match="32"):
        Settings(_env_file=None, ENVIRONMENT="staging", API_KEY_PEPPER="p-real",
                 JWT_SECRET="short-but-not-placeholder")
    monkeypatch.setenv("VERCEL", "1")
    with pytest.raises(ConfigError, match="32"):
        Settings(_env_file=None, API_KEY_PEPPER="p-real", JWT_SECRET="short-secret")
    monkeypatch.delenv("VERCEL")
    prod()  # long enough: fine


def test_deploy_files_default_to_production():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    assert "ENVIRONMENT=production" in (root / "Dockerfile").read_text()
    compose = (root.parent.parent / "docker-compose.yml").read_text()
    assert "ENVIRONMENT:-production" in compose


# ------------------------------------------------------------------ M3
async def test_tenant_admin_cannot_touch_locked_policy(ac, acme_admin_h, admin_h):
    r = await ac.get("/admin/policies", headers=acme_admin_h)
    locked = {p["id"]: p for p in r.json()["items"]}
    assert locked["pol_acme_no_premium"]["locked"] is True
    r = await ac.delete("/admin/policies/pol_acme_no_premium", headers=acme_admin_h)
    assert r.status_code == 403 and code(r) == "permission_denied"
    r = await ac.put("/admin/policies/pol_acme_no_premium", headers=acme_admin_h,
                     json={"model_alias": "premium", "allowed": True})
    assert r.status_code == 403
    # the reproduced scenario: the premium deny must still hold
    eff = await ac.get("/admin/policies/effective?alias=premium&tenant_id=acme",
                       headers=acme_admin_h)
    assert eff.json()["allowed"] is False
    # tenant admin cannot create locked policies; platform admin can modify/delete
    r = await ac.post("/admin/policies", headers=acme_admin_h,
                      json={"model_alias": "fast", "locked": True})
    assert r.status_code == 403
    r = await ac.put("/admin/policies/pol_acme_no_premium", headers=admin_h,
                     json={"model_alias": "premium", "allowed": False})
    assert r.status_code == 200 and r.json()["locked"] is True  # lock preserved
    r = await ac.delete("/admin/policies/pol_acme_no_premium", headers=admin_h)
    assert r.status_code == 200


async def test_unlocked_policy_still_editable_by_tenant_admin(ac, acme_admin_h):
    r = await ac.post("/admin/policies", headers=acme_admin_h,
                      json={"model_alias": "fast", "rpm_limit": 5})
    assert r.status_code == 201 and r.json()["locked"] is False
    pid = r.json()["id"]
    assert (await ac.delete(f"/admin/policies/{pid}", headers=acme_admin_h)).status_code == 200


def test_guardrail_floor_clamps_effective_mode():
    g = GuardrailPolicy(tenant_id="t", pii_mode="off", min_pii_mode="redact")
    assert g.pii_mode == "redact"
    assert GuardrailPolicy(tenant_id="t", pii_mode="block", min_pii_mode="redact"
                           ).pii_mode == "block"
    assert GuardrailPolicy(tenant_id="t", pii_mode="off").pii_mode == "off"


async def test_guardrail_floor_enforced_for_tenant_admin(ac, acme_admin_h, admin_h):
    r = await ac.put("/admin/tenants/acme/guardrails", headers=admin_h,
                     json={"pii_mode": "block", "min_pii_mode": "redact"})
    assert r.status_code == 200 and r.json()["min_pii_mode"] == "redact"
    r = await ac.put("/admin/tenants/acme/guardrails", headers=acme_admin_h,
                     json={"pii_mode": "off"})
    assert r.status_code == 403
    r = await ac.put("/admin/tenants/acme/guardrails", headers=acme_admin_h,
                     json={"pii_mode": "redact", "min_pii_mode": "off"})
    assert r.status_code == 403  # cannot lower the floor
    r = await ac.put("/admin/tenants/acme/guardrails", headers=acme_admin_h,
                     json={"pii_mode": "block"})
    assert r.status_code == 200 and r.json()["min_pii_mode"] == "redact"  # floor kept


async def test_locked_application_models(ac, acme_admin_h, admin_h):
    r = await ac.patch("/admin/applications/salesforce-crm", headers=acme_admin_h,
                       json={"allowed_models": ["*"]})
    assert r.status_code == 403 and code(r) == "permission_denied"
    r = await ac.patch("/admin/applications/salesforce-crm", headers=acme_admin_h,
                       json={"locked_models": False})
    assert r.status_code == 403
    r = await ac.patch("/admin/applications/salesforce-crm", headers=acme_admin_h,
                       json={"name": "Renamed"})
    assert r.status_code == 200  # other fields still editable
    r = await ac.patch("/admin/applications/salesforce-crm", headers=admin_h,
                       json={"allowed_models": ["fast"]})
    assert r.status_code == 200 and r.json()["locked_models"] is True
    r = await ac.post("/admin/tenants/acme/applications", headers=acme_admin_h,
                      json={"id": "x1", "name": "x", "locked_models": True})
    assert r.status_code == 403


# ------------------------------------------------------------------ M4 / M5
async def test_token_rate_limited_per_ip_and_username(client):
    codes = []
    for _ in range(12):
        r = await client.post("/auth/token", json={"username": "admin", "password": "bad"})
        codes.append(r.status_code)
    assert codes[:10] == [401] * 10 and codes[10] == 429
    assert code(r) == "rate_limit_exceeded" and int(r.headers["retry-after"]) >= 1
    # even the right password is throttled while the window is exhausted
    r = await client.post("/auth/token", json={"username": "admin",
                                               "password": "test-admin-password"})
    assert r.status_code == 429


async def test_token_ip_wide_limit_across_usernames(client):
    last = None
    for i in range(35):
        last = await client.post("/auth/token", json={"username": f"u{i}", "password": "x"})
        if last.status_code == 429:
            break
    assert last.status_code == 429 and i >= 29


async def test_login_runs_one_scrypt_verify_in_thread_for_known_and_unknown(
        store, monkeypatch):
    calls: list[tuple[bool, str]] = []
    real = seed_mod.check_password

    def spy(pw, stored):
        calls.append((threading.current_thread() is threading.main_thread(), stored[:6]))
        return real(pw, stored)

    monkeypatch.setattr(seed_mod, "check_password", spy)
    assert await verify_admin_password(store, "admin", "test-admin-password") is True
    known = list(calls)
    calls.clear()
    assert await verify_admin_password(store, "nobody", "test-admin-password") is False
    unknown = list(calls)
    assert len(known) == len(unknown) == 1
    assert not known[0][0] and not unknown[0][0]  # off the event-loop thread
    assert known[0][1] == unknown[0][1] == "scrypt"
    assert await verify_admin_password(store, "admin", "wrong") is False


# ------------------------------------------------------------------ M6
@pytest.fixture(scope="module")
def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwks(key, kid="k1"):
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid=kid, alg="RS256", use="sig")
    return {"keys": [jwk]}


def _tok(key, kid="k1", **over):
    now = int(time.time())
    c = {"sub": "alice", "iss": ISSUER, "aud": "gw", "iat": now, "exp": now + 300,
         "tenant_id": "globex", "roles": ["developer"]}
    c.update(over)
    pem = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    return jwt.encode(c, pem, algorithm="RS256", headers={"kid": kid})


def _oidc(**kw) -> OIDCVerifier:
    s = Settings(_env_file=None, ENVIRONMENT="test", OIDC_ISSUER=ISSUER, OIDC_AUDIENCE="gw",
                 OIDC_JWKS_URL=JWKS_URL, **kw)
    return OIDCVerifier(s)


def test_oidc_issuer_requires_audience():
    with pytest.raises(ConfigError, match="OIDC_AUDIENCE"):
        Settings(_env_file=None, ENVIRONMENT="test", OIDC_ISSUER=ISSUER)


@respx.mock
async def test_oidc_never_grants_platform_admin_by_default(rsa_key):
    respx.get(JWKS_URL).mock(return_value=httpx.Response(200, json=_jwks(rsa_key)))
    v = _oidc()
    ident = await v.verify(_tok(rsa_key, roles=["platform_admin", "developer", "bogus"]))
    assert ident.roles == frozenset({"developer"})
    ident = await v.verify(_tok(rsa_key, roles=["platform_admin"]))
    assert ident.roles == frozenset()


@respx.mock
async def test_oidc_platform_admin_only_when_explicitly_allowed(rsa_key):
    respx.get(JWKS_URL).mock(return_value=httpx.Response(200, json=_jwks(rsa_key)))
    v = _oidc(OIDC_ALLOWED_ROLES="platform_admin,viewer")
    ident = await v.verify(_tok(rsa_key, roles=["platform_admin", "developer"]))
    assert ident.roles == frozenset({"platform_admin"})


@respx.mock
async def test_oidc_unknown_kid_negative_cache_and_refetch_limit(rsa_key):
    route = respx.get(JWKS_URL).mock(return_value=httpx.Response(200, json=_jwks(rsa_key)))
    v = _oidc()
    await v.verify(_tok(rsa_key))
    assert route.call_count == 1
    for _ in range(3):  # same unknown kid: negative-cached, no fetch storm
        with pytest.raises(GatewayError):
            await v.verify(_tok(rsa_key, kid="evil1"))
    for i in range(5):  # many distinct unknown kids within 60s: still no refetch
        with pytest.raises(GatewayError):
            await v.verify(_tok(rsa_key, kid=f"rand{i}"))
    assert route.call_count == 1
    v._fetched -= 61  # window elapsed: exactly one re-fetch is allowed (key rotation)
    with pytest.raises(GatewayError):
        await v.verify(_tok(rsa_key, kid="evil2"))
    assert route.call_count == 2
    with pytest.raises(GatewayError):
        await v.verify(_tok(rsa_key, kid="evil3"))
    assert route.call_count == 2


# ------------------------------------------------------------------ M8
async def test_content_length_over_limit_gets_413(settings, demo_api_key):
    small = settings.model_copy(update={"max_body_bytes": 2000})
    async with build_app(small) as (_, c, _s):
        r = await c.post("/v1/chat/completions", headers=hdr(demo_api_key),
                         json=body(text="a" * 5000))
        assert r.status_code == 413 and code(r) == "invalid_request"
        assert r.json()["error"]["request_id"] == r.headers["x-request-id"]
        ok = await c.post("/v1/chat/completions", headers=hdr(demo_api_key), json=body())
        assert ok.status_code == 200


async def test_streamed_body_over_limit_gets_413(settings, demo_api_key):
    small = settings.model_copy(update={"max_body_bytes": 2000})
    async with build_app(small) as (_, c, _s):
        async def gen():  # no Content-Length: chunked
            yield b'{"model":"mock-echo","messages":[{"role":"user","content":"'
            for _ in range(10):
                yield b"a" * 500
            yield b'"}]}'
        r = await c.post("/v1/chat/completions", content=gen(),
                         headers={**hdr(demo_api_key), "Content-Type": "application/json"})
        assert r.status_code == 413 and code(r) == "invalid_request"


def _req(**over):
    base = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
    base.update(over)
    return ChatCompletionRequest(**base)


def test_chat_contract_limits():
    _req()
    with pytest.raises(ValidationError):
        _req(messages=[{"role": "user", "content": "x"}] * 2049)
    with pytest.raises(ValidationError):
        _req(stop=["a"] * 5)
    _req(stop=["a"] * 4)
    tool = {"type": "function", "function": {"name": "f"}}
    with pytest.raises(ValidationError):
        _req(tools=[tool] * 129)
    _req(tools=[tool] * 128)
    with pytest.raises(ValidationError):
        _req(metadata={f"k{i}": 1 for i in range(17)})
    _req(metadata={f"k{i}": 1 for i in range(16)})
    with pytest.raises(ValidationError):
        _req(messages=[{"role": "user", "content": "a" * 1_000_001}])
    with pytest.raises(ValidationError):
        _req(messages=[{"role": "user",
                        "content": [{"type": "text", "text": "a" * 1_000_001}]}])


# ------------------------------------------------------------------ L1 / L6 / L7 / L8
async def test_docs_disabled_in_production_enabled_in_dev(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await client.get(path)).status_code == 200
    app = create_app(prod())
    t = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=t, base_url="http://p") as c:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert (await c.get(path)).status_code == 404
    on = create_app(prod(ENABLE_DOCS="true"))
    t = httpx.ASGITransport(app=on, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=t, base_url="http://p") as c:
        assert (await c.get("/openapi.json")).status_code == 200


async def test_ready_detail_requires_admin(client, admin_token, acme_admin_h, demo_api_key):
    assert (await client.get("/ready")).json() == {"status": "ok"}
    assert (await client.get("/ready", headers={"Authorization": "Bearer junk"})
            ).json() == {"status": "ok"}
    assert (await client.get("/ready", headers=hdr(demo_api_key))).json() == {"status": "ok"}
    for h in ({"Authorization": f"Bearer {admin_token}"}, acme_admin_h):
        d = (await client.get("/ready", headers=h)).json()
        assert d["db"] == "ok" and d["status"] == "ok" and "providers" in d


async def test_gateway_tenant_header_must_exist(ac, admin_h):
    r = await ac.get("/admin/policies", headers={**admin_h, "X-Gateway-Tenant": "nope"})
    assert r.status_code == 400 and code(r) == "invalid_request"
    r = await ac.get("/admin/policies", headers={**admin_h, "X-Gateway-Tenant": "acme"})
    assert r.status_code == 200
    assert {p["tenant_id"] for p in r.json()["items"]} == {"acme"}


def test_seed_demo_data_defaults(monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    assert Settings(_env_file=None, ENVIRONMENT="development").effective_seed_demo_data
    assert not prod().effective_seed_demo_data
    assert not Settings(_env_file=None, ENVIRONMENT="staging", API_KEY_PEPPER="p",
                        JWT_SECRET=SECRET).effective_seed_demo_data
    assert prod(SEED_DEMO_DATA="true").effective_seed_demo_data
    assert not Settings(_env_file=None, SEED_DEMO_DATA="false").effective_seed_demo_data


async def test_mock_fallback_warning_and_ready_flag(caplog, client, admin_token):
    s = prod()
    assert s.mock_fallback_implicit_in_production
    with caplog.at_level(logging.WARNING, logger="gateway"):
        create_app(s)
    assert any("mock provider" in r.message for r in caplog.records)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="gateway"):
        create_app(prod(MOCK_FALLBACK="false"))
        create_app(prod(OPENAI_API_KEY="sk-real"))
    assert not any("mock provider" in r.message for r in caplog.records)
    d = (await client.get("/ready", headers={"Authorization": f"Bearer {admin_token}"})).json()
    assert d["mock_fallback_active"] is True
