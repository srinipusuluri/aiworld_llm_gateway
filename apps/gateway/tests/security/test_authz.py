from __future__ import annotations

from typing import Annotated

import pytest
from fastapi import Depends, Request

from gateway.authz import (
    ALL_PERMISSIONS,
    ROLE_PERMISSIONS,
    PolicyEngine,
    has_permission,
    merge_policies,
    require,
    resolve_tenant,
)
from gateway.authz.audit import audit
from gateway.authz.engine import Decision
from gateway.contracts.errors import GatewayError
from gateway.contracts.identity import Identity
from gateway.contracts.policy import ModelPolicy
from gateway.contracts.registry import TenantSettings

ROLES = ["platform_admin", "tenant_admin", "developer", "app", "viewer"]
PLATFORM_ONLY = {"tenants:manage", "models:manage", "providers:read"}
EXPECTED = {
    "platform_admin": set(ALL_PERMISSIONS),
    "tenant_admin": {"chat:invoke", "models:read", "keys:manage", "applications:manage",
                     "policies:manage", "guardrails:manage", "templates:manage",
                     "usage:read", "logs:read", "audit:read", "tools:invoke", "tools:approve",
                     "tools:manage", "tools:read", "rag:manage", "rag:read", "limits:read",
                     "limits:manage", "evals:read", "evals:manage", "governance:manage",
                     "byok:manage",
                     "config:read", "config:draft", "config:manage", "config:publish"},
    "developer": {"chat:invoke", "models:read", "templates:manage", "usage:read",
                  "logs:read", "tools:invoke", "tools:read", "rag:manage", "rag:read",
                  "limits:read", "evals:read", "evals:manage", "config:read", "config:draft"},
    "app": {"chat:invoke", "models:read", "tools:invoke", "tools:read", "rag:read"},
    "viewer": {"models:read", "usage:read", "logs:read", "tools:read", "rag:read",
               "limits:read", "evals:read", "config:read"},
}


def ident(role="app", tenant="acme", app_id="salesforce-crm", **kw) -> Identity:
    return Identity(subject=f"test:{role}", tenant_id=tenant, application_id=app_id,
                    roles=frozenset({role}), auth_method="api_key", **kw)


# ---------------------------------------------------------------- RBAC
@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("perm", sorted(ALL_PERMISSIONS))
def test_rbac_matrix(role, perm, store):
    eng = PolicyEngine(store)
    d = eng.check_permission(ident(role), perm)
    assert d.allowed == (perm in EXPECTED[role])
    assert has_permission([role], perm) == d.allowed
    if perm in PLATFORM_ONLY and role != "platform_admin":
        assert not d.allowed


def test_permission_set_complete():
    assert ALL_PERMISSIONS >= PLATFORM_ONLY
    assert ROLE_PERMISSIONS["platform_admin"] == frozenset({"*"})
    assert not has_permission([], "chat:invoke")
    assert not has_permission(["bogus"], "chat:invoke")
    assert has_permission(["viewer", "app"], "chat:invoke")


# ---------------------------------------------------------------- tenant access
def test_tenant_access(store):
    eng = PolicyEngine(store)
    assert eng.check_tenant_access(ident("tenant_admin"), "acme").allowed
    assert not eng.check_tenant_access(ident("tenant_admin"), "globex").allowed
    assert eng.check_tenant_access(ident("platform_admin", tenant="platform"), "globex").allowed


# ---------------------------------------------------------------- merge
def P(id_, alias="*", app=None, **kw):
    return ModelPolicy(id=id_, tenant_id="t", application_id=app, model_alias=alias, **kw)


def test_deny_wins():
    eff = merge_policies([P("a"), P("b", "x", allowed=False), P("c", "x", app="z")])
    assert not eff.allowed
    assert any("b" in r for r in eff.reasons)


def test_min_limits_and_default_rpm():
    eff = merge_policies([P("a", max_tokens=4000, rpm_limit=100, daily_token_budget=500,
                            daily_cost_budget_usd=5.0),
                          P("b", max_tokens=1000, rpm_limit=30, daily_token_budget=900,
                            daily_cost_budget_usd=2.0)])
    assert (eff.max_tokens, eff.rpm_limit, eff.daily_token_budget,
            eff.daily_cost_budget_usd) == (1000, 30, 500, 2.0)
    none = merge_policies([P("a")], default_rpm=77)
    assert none.rpm_limit == 77 and none.max_tokens is None and none.allowed


async def test_default_rpm_from_settings(store, settings):
    eng = PolicyEngine(store, settings)
    eff = await eng.effective_model_policy(ident(tenant="acme", app_id=None), "fast")
    assert eff.rpm_limit == settings.default_key_rpm


# ---------------------------------------------------------------- Salesforce scenario
async def test_salesforce_scenario(store):
    eng = PolicyEngine(store)
    me = ident("app")
    for alias in ("fast", "economical", "sonnet", "mock-echo", "demo-fallback"):
        eff = await eng.effective_model_policy(me, alias)
        assert eff.allowed, alias
        assert eff.daily_token_budget == 200_000
        assert eff.rpm_limit == 60
    prem = await eng.effective_model_policy(me, "premium")
    assert not prem.allowed
    assert any("pol_acme_no_premium" in r for r in prem.reasons)
    assert any("allowed_models" in r for r in prem.reasons)
    # not in app allow-list although no policy denies it
    reasoning = await eng.effective_model_policy(me, "reasoning")
    assert not reasoning.allowed


async def test_salesforce_candidates_clamped(store):
    eng = PolicyEngine(store)
    cands = await store.models.list()
    cands = [m for m in cands if m.alias in ("gpt-4o-mini", "haiku", "mock-echo")]
    kept, eff = await eng.filter_candidates(ident("app"), "fast", cands)
    assert {m.alias for m in kept} == {"gpt-4o-mini", "haiku", "mock-echo"}
    assert eff.allowed and eff.daily_token_budget == 200_000


async def test_candidate_alias_checked(store):
    await store.policies.create(ModelPolicy(
        id="pol_t1", tenant_id="acme", model_alias="haiku", allowed=False))
    await store.policies.create(ModelPolicy(
        id="pol_t2", tenant_id="acme", model_alias="gpt-4o-mini", max_tokens=256))
    eng = PolicyEngine(store)
    cands = [m for m in await store.models.list()
             if m.alias in ("gpt-4o-mini", "haiku", "mock-echo")]
    kept, eff = await eng.filter_candidates(ident("app"), "fast", cands)
    assert {m.alias for m in kept} == {"gpt-4o-mini", "mock-echo"}
    assert eff.max_tokens == 256
    assert any("haiku" in r for r in eff.reasons)


async def test_all_candidates_denied(store):
    await store.policies.create(ModelPolicy(
        id="pol_t3", tenant_id="acme", model_alias="mock-echo", allowed=False))
    eng = PolicyEngine(store)
    cands = [m for m in await store.models.list() if m.alias == "mock-echo"]
    kept, eff = await eng.filter_candidates(ident("app"), "fast", cands)
    assert kept == [] and not eff.allowed


async def test_requested_alias_denied_returns_no_candidates(store):
    eng = PolicyEngine(store)
    cands = [m for m in await store.models.list() if m.alias == "gpt-4o"]
    kept, eff = await eng.filter_candidates(ident("app"), "premium", cands)
    assert kept == [] and not eff.allowed


async def test_layer_merge_app_level_limit(store):
    await store.policies.create(ModelPolicy(
        id="pol_app_alias", tenant_id="globex", application_id="support-bot",
        model_alias="fast", max_tokens=512))
    eng = PolicyEngine(store)
    eff = await eng.effective_model_policy(
        ident(tenant="globex", app_id="support-bot"), "fast")
    assert eff.max_tokens == 512 and eff.rpm_limit == 120  # min(2048, 512); rpm 120
    other = await eng.effective_model_policy(
        ident(tenant="globex", app_id="support-bot"), "haiku")
    assert other.max_tokens == 2048


# ---------------------------------------------------------------- app allowed_models
async def test_app_allowed_models_star(store):
    eng = PolicyEngine(store)
    eff = await eng.effective_model_policy(
        ident(tenant="globex", app_id="support-bot"), "premium")
    assert eff.allowed


async def test_unknown_or_inactive_application(store):
    eng = PolicyEngine(store)
    assert not (await eng.effective_model_policy(ident(app_id="ghost"), "fast")).allowed
    await store.applications.update("salesforce-crm", "acme", status="disabled")
    eff = await eng.effective_model_policy(ident(), "fast")
    assert not eff.allowed


# ---------------------------------------------------------------- tenant status / external
async def test_suspended_tenant(store):
    await store.tenants.update("acme", status="suspended")
    eng = PolicyEngine(store)
    eff = await eng.effective_model_policy(ident(), "fast")
    assert not eff.allowed and "suspended" in eff.reasons[0]
    kept, eff2 = await eng.filter_candidates(
        ident(), "fast", [m for m in await store.models.list() if m.alias == "mock-echo"])
    assert kept == [] and not eff2.allowed


async def test_unknown_tenant_denied(store):
    eff = await PolicyEngine(store).effective_model_policy(ident(tenant="nope"), "fast")
    assert not eff.allowed


async def test_external_providers_restricted(store):
    await store.tenants.update("acme", settings=TenantSettings(allow_external_providers=False))
    eng = PolicyEngine(store)
    models = [m for m in await store.models.list()
              if m.alias in ("gpt-4o-mini", "haiku", "mock-echo")]
    kept, eff = await eng.filter_candidates(ident(), "fast", models)
    assert [m.alias for m in kept] == ["mock-echo"]
    assert eff.allowed
    assert any("external" in r for r in eff.reasons)
    only_ext = [m for m in models if m.alias != "mock-echo"]
    kept, eff = await eng.filter_candidates(ident(), "fast", only_ext)
    assert kept == [] and not eff.allowed


async def test_external_allowed_by_default(store):
    models = [m for m in await store.models.list() if m.alias == "gpt-4o-mini"]
    kept, _ = await PolicyEngine(store).filter_candidates(ident(), "fast", models)
    assert len(kept) == 1


# ---------------------------------------------------------------- audit + impersonation
async def test_audit_writes_row(store):
    await audit(store, ident("viewer"), "keys:manage", "/admin/keys", Decision(False, "nope"),
                "req_1")
    rows, _ = await store.audit.list("acme", decision="deny")
    assert len(rows) == 1
    r = rows[0]
    assert (r.action, r.resource, r.reason, r.request_id) == (
        "keys:manage", "/admin/keys", "nope", "req_1")


async def test_audit_impersonation_row(store):
    me = Identity(subject="admin", tenant_id="platform", roles=frozenset({"platform_admin"}),
                  auth_method="jwt", acting_tenant_id="acme")
    await audit(store, me, "logs:read", "/admin/logs", Decision(True), "req_2")
    rows, _ = await store.audit.list("acme")
    assert {r.action for r in rows} == {"logs:read", "impersonate"}


# ---------------------------------------------------------------- resolve_tenant
async def test_resolve_tenant_non_admin(store):
    me = ident("tenant_admin")
    assert await resolve_tenant(me, None, store=store) == "acme"
    assert await resolve_tenant(me, "acme", store=store) == "acme"
    with pytest.raises(GatewayError) as e:
        await resolve_tenant(me, "globex", store=store, request_id="r9")
    assert e.value.code == "tenant_access_denied" and e.value.status == 403
    rows, _ = await store.audit.list("acme", decision="deny")
    assert len(rows) == 1 and rows[0].request_id == "r9"


async def test_resolve_tenant_platform_admin():
    pa = ident("platform_admin", tenant="platform", app_id=None)
    assert await resolve_tenant(pa, None) is None
    assert await resolve_tenant(pa, "globex") == "globex"
    acting = pa.model_copy(update={"acting_tenant_id": "acme"})
    assert await resolve_tenant(acting, None) == "acme"


def test_acting_tenant_requires_platform_admin():
    with pytest.raises(ValueError):
        ident("tenant_admin", acting_tenant_id="globex")


# ---------------------------------------------------------------- HTTP dependency
@pytest.fixture
def probe(app):
    @app.get("/_probe/keys")
    async def keys(request: Request, me: Annotated[Identity, Depends(require("keys:manage"))]):
        return {"tenant": me.effective_tenant_id, "acting": me.acting_tenant_id}

    @app.get("/_probe/models")
    async def models(me: Annotated[Identity, Depends(require("models:read"))]):
        return {"ok": True}

    @app.get("/_probe/tenant")
    async def tenant(request: Request,
                     me: Annotated[Identity, Depends(require("usage:read"))],
                     tenant_id: str | None = None):
        t = await resolve_tenant(me, tenant_id, store=request.app.state.store,
                                 request_id=getattr(request.state, "request_id", None))
        return {"tenant": t}
    return app


async def test_require_denies_and_audits(client, probe, store, demo_api_key):
    r = await client.get("/_probe/keys", headers={"X-API-Key": demo_api_key})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "permission_denied"
    rows, _ = await store.audit.list("acme", decision="deny")
    assert any(x.action == "keys:manage" for x in rows)
    ok = await client.get("/_probe/models", headers={"X-API-Key": demo_api_key})
    assert ok.status_code == 200


async def test_gateway_tenant_header_platform_admin_only(client, probe, store, admin_token,
                                                         demo_api_key):
    h = {"Authorization": f"Bearer {admin_token}", "X-Gateway-Tenant": "globex"}
    r = await client.get("/_probe/keys", headers=h)
    assert r.status_code == 200
    assert r.json() == {"tenant": "globex", "acting": "globex"}
    rows, _ = await store.audit.list("globex")
    assert any(x.action == "impersonate" for x in rows)
    # non-admin: header ignored (never impersonates); app key is denied keys:manage anyway
    r2 = await client.get("/_probe/models",
                          headers={"X-API-Key": demo_api_key, "X-Gateway-Tenant": "globex"})
    assert r2.status_code == 200


async def test_http_tenant_isolation(client, probe, store, settings):
    from gateway.auth.jwt_tokens import issue_token
    dev = Identity(subject="u1", tenant_id="acme", roles=frozenset({"developer"}),
                   auth_method="jwt")
    tok, _ = issue_token(dev, settings)
    h = {"Authorization": f"Bearer {tok}"}
    own = await client.get("/_probe/tenant", headers=h)
    assert own.json() == {"tenant": "acme"}
    other = await client.get("/_probe/tenant", params={"tenant_id": "globex"}, headers=h)
    assert other.status_code == 403
    assert other.json()["error"]["code"] == "tenant_access_denied"
    rows, _ = await store.audit.list("acme", decision="deny")
    assert any(x.resource == "tenant:globex" for x in rows)
    # developer header spoof does not impersonate
    spoof = await client.get("/_probe/tenant", headers={**h, "X-Gateway-Tenant": "globex"})
    assert spoof.json() == {"tenant": "acme"}
