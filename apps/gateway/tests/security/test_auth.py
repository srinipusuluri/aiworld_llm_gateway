from __future__ import annotations

import base64
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Annotated

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from fastapi import Depends

from gateway.auth.api_keys import generate_api_key, hash_api_key, key_prefix, verify_api_key
from gateway.auth.dependencies import get_current_identity
from gateway.auth.jwt_tokens import decode_token, issue_token
from gateway.config import Settings
from gateway.contracts.admin import ApiKeyRecord
from gateway.contracts.errors import GatewayError
from gateway.contracts.identity import Identity
from gateway.main import create_app
from gateway.routers import auth as auth_router
from gateway.storage.kv import MemoryKV

PEPPER = "test-pepper"
SECRET = "test-jwt-secret-0123456789abcdef0123456789"
ISSUER = "https://idp.example.com/"
JWKS_URL = "https://idp.example.com/jwks.json"


class FakeKeys:
    def __init__(self):
        self.by_hash: dict[str, ApiKeyRecord] = {}
        self.touched: list[str] = []

    async def get_by_hash(self, h):
        return self.by_hash.get(h)

    async def touch(self, key_id, now):
        self.touched.append(key_id)


class FakeStore:
    def __init__(self):
        self.api_keys = FakeKeys()


class FakeAdmin:
    async def verify(self, username, password):
        return username == "admin" and password == "s3cret"


def make_settings(**kw) -> Settings:
    base = dict(
        _env_file=None, ENVIRONMENT="test", API_KEY_PEPPER=PEPPER, JWT_SECRET=SECRET,
        OIDC_ISSUER=ISSUER, OIDC_AUDIENCE="gw", OIDC_JWKS_URL=JWKS_URL,
    )
    base.update(kw)
    return Settings(**base)


def add_key(store, *, roles=("app",), status="active", expires_at=None, tenant="acme"):
    raw = generate_api_key()
    rec = ApiKeyRecord(
        id=f"key_{len(store.api_keys.by_hash)}", name="k", tenant_id=tenant,
        application_id="app1", key_prefix=key_prefix(raw), roles=list(roles), status=status,
        created_at=datetime.now(UTC), expires_at=expires_at,
        revoked_at=datetime.now(UTC) if status == "revoked" else None,
        key_hash=hash_api_key(raw, PEPPER),
    )
    store.api_keys.by_hash[rec.key_hash] = rec
    return raw, rec


@pytest.fixture
def store():
    return FakeStore()


@pytest.fixture
def app(store):
    app = create_app(make_settings())
    app.state.store = store
    app.state.kv = MemoryKV()
    app.state.admin_verifier = FakeAdmin()
    app.include_router(auth_router.router)

    @app.get("/whoami")
    async def whoami(identity: Annotated[Identity, Depends(get_current_identity)]):
        return identity.model_dump(mode="json") | {"effective": identity.effective_tenant_id}

    return app


@pytest.fixture
async def client(app):
    t = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=t, base_url="http://test") as c:
        yield c


def code(r):
    return r.json()["error"]["code"]


# ---- API keys ----

def test_hash_and_prefix():
    raw = generate_api_key()
    assert raw.startswith("sk-gw-") and len(raw) > 40
    h = hash_api_key(raw, PEPPER)
    assert h != raw and raw not in h and len(h) == 64
    assert h != hash_api_key(raw, "other")
    assert key_prefix(raw) == raw[:12]


async def test_stored_hash_not_raw(store):
    raw, rec = add_key(store)
    assert rec.key_hash != raw
    assert raw not in json.dumps(rec.model_dump(mode="json"))


async def test_verify_unit(store):
    raw, rec = add_key(store)
    got = await verify_api_key(raw, store, PEPPER)
    assert got.id == rec.id and store.api_keys.touched == [rec.id]
    with pytest.raises(GatewayError) as e:
        await verify_api_key("sk-gw-unknown", store, PEPPER)
    assert e.value.code == "invalid_api_key"


async def test_touch_throttled(store):
    raw, _ = add_key(store)
    kv = MemoryKV()
    for _ in range(3):
        await verify_api_key(raw, store, PEPPER, kv=kv)
    assert len(store.api_keys.touched) == 1


async def test_valid_key_header(client, store):
    raw, rec = add_key(store)
    r = await client.get("/whoami", headers={"X-API-Key": raw})
    assert r.status_code == 200
    b = r.json()
    assert b["tenant_id"] == "acme" and b["api_key_id"] == rec.id
    assert b["auth_method"] == "api_key" and b["roles"] == ["app"]


async def test_bearer_sk_gw(client, store):
    raw, _ = add_key(store)
    r = await client.get("/whoami", headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 200 and r.json()["auth_method"] == "api_key"


async def test_same_key_both_headers_ok(client, store):
    raw, _ = add_key(store)
    r = await client.get(
        "/whoami", headers={"X-API-Key": raw, "Authorization": f"Bearer {raw}"})
    assert r.status_code == 200


async def test_revoked_expired_unknown(client, store):
    raw, _ = add_key(store, status="revoked")
    r = await client.get("/whoami", headers={"X-API-Key": raw})
    assert r.status_code == 401 and code(r) == "key_revoked"
    raw, _ = add_key(store, expires_at=datetime.now(UTC) - timedelta(minutes=1))
    r = await client.get("/whoami", headers={"X-API-Key": raw})
    assert r.status_code == 401 and code(r) == "key_expired"
    r = await client.get("/whoami", headers={"X-API-Key": "sk-gw-nope"})
    assert r.status_code == 401 and code(r) == "invalid_api_key"


async def test_missing_and_ambiguous(client, store):
    raw, _ = add_key(store)
    r = await client.get("/whoami")
    assert r.status_code == 401 and code(r) == "missing_credentials"
    r = await client.get("/whoami", headers={
        "X-API-Key": raw, "Authorization": "Bearer abc.def.ghi"})
    assert r.status_code == 401 and code(r) == "ambiguous_credentials"


# ---- JWT ----

def ident(roles=("tenant_admin",), tenant="acme"):
    return Identity(subject="u1", tenant_id=tenant, roles=frozenset(roles), auth_method="jwt")


def claims(**over):
    now = int(time.time())
    c = {"sub": "u1", "tenant_id": "acme", "roles": ["developer"], "iss": "llm-gateway",
         "aud": "llm-gateway", "iat": now, "exp": now + 300}
    c.update(over)
    return {k: v for k, v in c.items() if v is not None}


def hs(c, secret=SECRET):
    return jwt.encode(c, secret, algorithm="HS256")


async def test_jwt_valid_roundtrip(client):
    tok, exp = issue_token(ident(), make_settings())
    assert exp == 3600
    assert decode_token(tok, make_settings())["tenant_id"] == "acme"
    r = await client.get("/whoami", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200
    assert r.json()["auth_method"] == "jwt" and r.json()["roles"] == ["tenant_admin"]


@pytest.mark.parametrize("c,secret", [
    (claims(exp=int(time.time()) - 10), SECRET),
    (claims(aud="other"), SECRET),
    (claims(iss="evil"), SECRET),
    (claims(tenant_id=None), SECRET),
    (claims(), "wrong-secret-wrong-secret-wrong-secret"),
])
async def test_jwt_rejected(client, c, secret):
    r = await client.get("/whoami", headers={"Authorization": f"Bearer {hs(c, secret)}"})
    assert r.status_code == 401 and code(r) == "invalid_token"


def b64(d):
    return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()


async def test_alg_none(client):
    tok = f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64(claims())}."
    r = await client.get("/whoami", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 401 and code(r) == "invalid_token"


# ---- OIDC ----

@pytest.fixture(scope="module")
def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwks_for(key, kid="k1"):
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid=kid, alg="RS256", use="sig")
    return {"keys": [jwk]}


def rs(key, c, kid="k1"):
    pem = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    return jwt.encode(c, pem, algorithm="RS256", headers={"kid": kid})


def oidc_claims(**over):
    now = int(time.time())
    c = {"sub": "alice", "iss": ISSUER, "aud": "gw", "iat": now, "exp": now + 300,
         "tenant_id": "globex", "roles": ["developer"]}
    c.update(over)
    return {k: v for k, v in c.items() if v is not None}


@respx.mock
async def test_oidc_valid(client, rsa_key):
    route = respx.get(JWKS_URL).mock(return_value=httpx.Response(200, json=jwks_for(rsa_key)))
    h = {"Authorization": f"Bearer {rs(rsa_key, oidc_claims())}"}
    r = await client.get("/whoami", headers=h)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["auth_method"] == "oidc" and b["tenant_id"] == "globex"
    assert b["roles"] == ["developer"] and b["subject"] == "alice"
    await client.get("/whoami", headers=h)
    assert route.call_count == 1  # JWKS cached


@respx.mock
async def test_oidc_rejections(client, rsa_key):
    respx.get(JWKS_URL).mock(return_value=httpx.Response(200, json=jwks_for(rsa_key)))
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for tok in (
        rs(rsa_key, oidc_claims(aud="nope")),
        rs(rsa_key, oidc_claims(iss="https://evil/")),
        rs(rsa_key, oidc_claims(exp=int(time.time()) - 5)),
        rs(rsa_key, oidc_claims(tenant_id=None)),
        rs(other, oidc_claims()),  # bad signature
    ):
        r = await client.get("/whoami", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 401 and code(r) == "invalid_token"


@respx.mock
async def test_hs_rs_confusion(client, rsa_key):
    respx.get(JWKS_URL).mock(return_value=httpx.Response(200, json=jwks_for(rsa_key)))
    pub = rsa_key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    # Forge HS256 token using the public key bytes as HMAC secret (bypass PyJWT's guard).
    import hashlib
    import hmac
    hdr = b64({"alg": "HS256", "typ": "JWT", "kid": "k1"})
    body = b64(oidc_claims())
    sig = hmac.new(pub, f"{hdr}.{body}".encode(), hashlib.sha256).digest()
    tok = f"{hdr}.{body}.{base64.urlsafe_b64encode(sig).rstrip(b'=').decode()}"
    r = await client.get("/whoami", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 401 and code(r) == "invalid_token"


@respx.mock
async def test_jwks_unreachable(client, rsa_key):
    respx.get(JWKS_URL).mock(side_effect=httpx.ConnectTimeout("t"))
    r = await client.get(
        "/whoami", headers={"Authorization": f"Bearer {rs(rsa_key, oidc_claims())}"})
    assert r.status_code == 401 and code(r) == "invalid_token"


# ---- admin login / me / tenant switch ----

async def test_admin_login(client):
    r = await client.post("/auth/token", json={"username": "admin", "password": "s3cret"})
    assert r.status_code == 200
    b = r.json()
    assert b["token_type"] == "bearer" and b["expires_in"] == 3600
    assert "platform_admin" in b["identity"]["roles"]
    me = await client.get("/auth/me", headers={"Authorization": f"Bearer {b['access_token']}"})
    assert me.status_code == 200 and me.json()["subject"] == "admin"


async def test_admin_login_wrong(client):
    r = await client.post("/auth/token", json={"username": "admin", "password": "bad"})
    assert r.status_code == 401 and code(r) == "invalid_token"


async def test_settings_fallback_verifier():
    from gateway.auth.dependencies import SettingsAdminVerifier
    v = SettingsAdminVerifier(make_settings(ADMIN_USERNAME="a", ADMIN_PASSWORD="b"))
    assert await v.verify("a", "b") and not await v.verify("a", "c")
    assert not await SettingsAdminVerifier(make_settings()).verify("", "")


async def test_acting_tenant_platform_admin_only(client, store):
    tok, _ = issue_token(ident(roles=("platform_admin",), tenant="platform"), make_settings())
    r = await client.get("/whoami", headers={
        "Authorization": f"Bearer {tok}", "X-Gateway-Tenant": "globex"})
    assert r.json()["acting_tenant_id"] == "globex" and r.json()["effective"] == "globex"
    # tenant_admin: ignored
    tok2, _ = issue_token(ident(roles=("tenant_admin",)), make_settings())
    r = await client.get("/whoami", headers={
        "Authorization": f"Bearer {tok2}", "X-Gateway-Tenant": "globex"})
    assert r.json()["acting_tenant_id"] is None and r.json()["effective"] == "acme"
    # api key: ignored
    raw, _ = add_key(store)
    r = await client.get("/whoami", headers={"X-API-Key": raw, "X-Gateway-Tenant": "globex"})
    assert r.json()["effective"] == "acme"
