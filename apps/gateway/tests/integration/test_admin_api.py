from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from gateway.contracts.admin import AuditEvent, RequestLogDetail

pytest_plugins = ["tests.integration.test_admin_support"]


def code(r):
    return r.json()["error"]["code"]


# ------------------------------------------------------------------ tenants / applications
async def test_tenants_crud(ac, admin_h, store):
    r = await ac.post("/admin/tenants", json={"id": "initech", "name": "Initech"},
                      headers=admin_h)
    assert r.status_code == 201 and r.json()["id"] == "initech"
    assert (await store.guardrails.get("initech")) is not None
    assert (await ac.post("/admin/tenants", json={"id": "initech", "name": "x"},
                          headers=admin_h)).status_code == 409
    r = await ac.get("/admin/tenants/initech", headers=admin_h)
    assert r.json()["name"] == "Initech"
    r = await ac.patch("/admin/tenants/initech", headers=admin_h,
                       json={"status": "suspended",
                             "settings": {"allow_external_providers": False}})
    assert r.json()["status"] == "suspended"
    assert r.json()["settings"]["allow_external_providers"] is False
    assert (await ac.patch("/admin/tenants/nope", json={"name": "x"},
                           headers=admin_h)).status_code == 404
    assert (await ac.post("/admin/tenants", json={"id": "BAD ID", "name": "x"},
                          headers=admin_h)).status_code == 400
    r = await ac.post("/admin/tenants", json={"name": "Auto"}, headers=admin_h)
    assert r.json()["id"].startswith("ten_")


async def test_tenants_pagination(ac, admin_h):
    r = await ac.get("/admin/tenants?limit=2", headers=admin_h)
    body = r.json()
    assert len(body["items"]) == 2 and body["next_cursor"]
    r2 = await ac.get(f"/admin/tenants?limit=2&cursor={body['next_cursor']}", headers=admin_h)
    ids = {t["id"] for t in body["items"]} | {t["id"] for t in r2.json()["items"]}
    assert len(ids) == len(body["items"]) + len(r2.json()["items"])
    assert r2.json()["next_cursor"] is None
    bad = await ac.get("/admin/tenants?cursor=garbage", headers=admin_h)
    assert bad.status_code == 400 and code(bad) == "invalid_request"
    assert (await ac.get("/admin/tenants?limit=0", headers=admin_h)).status_code == 400


async def test_tenant_admin_scope(ac, acme_admin_h):
    assert (await ac.get("/admin/tenants/acme", headers=acme_admin_h)).status_code == 200
    r = await ac.get("/admin/tenants/globex", headers=acme_admin_h)
    assert r.status_code == 403 and code(r) == "tenant_access_denied"
    assert (await ac.get("/admin/tenants", headers=acme_admin_h)).status_code == 403
    assert (await ac.post("/admin/tenants", json={"name": "x"},
                          headers=acme_admin_h)).status_code == 403
    assert (await ac.patch("/admin/tenants/acme", json={"name": "x"},
                           headers=acme_admin_h)).status_code == 403


async def test_applications(ac, admin_h, acme_admin_h):
    r = await ac.post("/admin/tenants/acme/applications", headers=acme_admin_h,
                      json={"id": "crm2", "name": "CRM 2", "allowed_models": ["fast"]})
    assert r.status_code == 201 and r.json()["tenant_id"] == "acme"
    assert (await ac.post("/admin/tenants/acme/applications", headers=acme_admin_h,
                          json={"id": "crm2", "name": "dup"})).status_code == 409
    r = await ac.get("/admin/tenants/acme/applications", headers=acme_admin_h)
    assert {a["id"] for a in r.json()["items"]} == {"salesforce-crm", "crm2"}
    r = await ac.patch("/admin/applications/crm2", headers=acme_admin_h,
                       json={"status": "disabled", "allowed_models": ["*"]})
    assert r.json()["status"] == "disabled" and r.json()["allowed_models"] == ["*"]
    # cross tenant
    r = await ac.get("/admin/tenants/globex/applications", headers=acme_admin_h)
    assert r.status_code == 403 and code(r) == "tenant_access_denied"
    r = await ac.post("/admin/tenants/globex/applications", headers=acme_admin_h,
                      json={"name": "x"})
    assert r.status_code == 403
    r = await ac.patch("/admin/applications/support-bot", headers=acme_admin_h,
                       json={"name": "hax"})
    assert r.status_code == 404  # other tenant's app looks missing
    # platform admin can patch anything, pagination
    r = await ac.patch("/admin/applications/support-bot", headers=admin_h, json={"name": "SB"})
    assert r.json()["name"] == "SB"
    r = await ac.get("/admin/tenants/acme/applications?limit=1", headers=admin_h)
    assert r.json()["next_cursor"]
    assert (await ac.get("/admin/tenants/zzz/applications", headers=admin_h)).status_code == 404


# ------------------------------------------------------------------ api keys
async def test_key_lifecycle_secret_once(ac, acme_admin_h, demo_api_key):
    r = await ac.post("/admin/api-keys", headers=acme_admin_h,
                      json={"name": "k1", "application_id": "salesforce-crm",
                            "expires_in_days": 30})
    assert r.status_code == 201
    body = r.json()
    secret, key = body["secret"], body["key"]
    assert secret.startswith("sk-gw-") and key["roles"] == ["app"]
    assert key["tenant_id"] == "acme" and key["expires_at"] and key["key_prefix"] == secret[:12]
    assert "key_hash" not in key and "secret" not in key
    me = await ac.get("/auth/me", headers={"X-API-Key": secret})
    assert me.status_code == 200

    lst = await ac.get("/admin/api-keys", headers=acme_admin_h)
    assert lst.status_code == 200
    assert secret not in lst.text and "key_hash" not in lst.text and '"secret"' not in lst.text
    assert any(k["id"] == key["id"] for k in lst.json()["items"])
    one = await ac.get("/admin/api-keys?status=revoked", headers=acme_admin_h)
    assert one.json()["items"] == []

    rot = await ac.post(f"/admin/api-keys/{key['id']}/rotate", headers=acme_admin_h)
    assert rot.status_code == 200
    new = rot.json()
    assert new["secret"] != secret and new["key"]["id"] != key["id"]
    assert new["key"]["roles"] == key["roles"] and new["key"]["tenant_id"] == "acme"
    assert new["key"]["application_id"] == "salesforce-crm"
    old = await ac.get("/auth/me", headers={"X-API-Key": secret})
    assert old.status_code == 401 and code(old) == "key_revoked"
    assert (await ac.get("/auth/me", headers={"X-API-Key": new["secret"]})).status_code == 200
    again = await ac.post(f"/admin/api-keys/{key['id']}/rotate", headers=acme_admin_h)
    assert again.status_code == 400  # revoked keys cannot be rotated

    d = await ac.delete(f"/admin/api-keys/{new['key']['id']}", headers=acme_admin_h)
    assert d.status_code == 200 and d.json()["status"] == "revoked" and d.json()["revoked_at"]
    assert "secret" not in d.json()
    gone = await ac.get("/auth/me", headers={"X-API-Key": new["secret"]})
    assert code(gone) == "key_revoked"
    rev = await ac.get("/admin/api-keys?status=revoked", headers=acme_admin_h)
    assert len(rev.json()["items"]) == 2


async def test_key_usage(ac, acme_admin_h, store):
    r = await ac.post("/admin/api-keys", headers=acme_admin_h,
                      json={"name": "u", "application_id": "salesforce-crm"})
    kid = r.json()["key"]["id"]
    await store.logs.insert(RequestLogDetail(
        request_id="req_u1", created_at=datetime.now(UTC) - timedelta(hours=1),
        tenant_id="acme", application_id="salesforce-crm", api_key_id=kid,
        model_alias="fast", provider="mock", status="success", http_status=200,
        input_tokens=10, output_tokens=5, cost_usd=0.01, latency_ms=100))
    u = await ac.get(f"/admin/api-keys/{kid}/usage?days=3", headers=acme_admin_h)
    assert u.status_code == 200
    j = u.json()
    assert j["group_by"] == "day" and j["totals"]["requests"] == 1
    assert "from" in j and "to" in j
    assert (await ac.get(f"/admin/api-keys/{kid}/usage?days=0",
                         headers=acme_admin_h)).status_code == 400
    assert (await ac.get("/admin/api-keys/nope/usage", headers=acme_admin_h)).status_code == 404


async def test_key_role_escalation_blocked(ac, acme_admin_h, admin_h):
    for roles in (["platform_admin"], ["app", "platform_admin"]):
        r = await ac.post("/admin/api-keys", headers=acme_admin_h,
                          json={"name": "x", "application_id": "salesforce-crm",
                                "roles": roles})
        assert r.status_code == 403 and code(r) == "permission_denied"
    r = await ac.post("/admin/api-keys", headers=acme_admin_h,
                      json={"name": "x", "application_id": "salesforce-crm",
                            "roles": ["superuser"]})
    assert r.status_code == 400
    ok = await ac.post("/admin/api-keys", headers=acme_admin_h,
                       json={"name": "dev", "application_id": "salesforce-crm",
                             "roles": ["developer", "viewer", "tenant_admin"]})
    assert ok.status_code == 201
    pa = await ac.post("/admin/api-keys", headers=admin_h,
                       json={"name": "pa", "application_id": "salesforce-crm",
                             "tenant_id": "acme", "roles": ["platform_admin"]})
    assert pa.status_code == 400  # platform_admin keys only bind to the 'platform' tenant


async def test_key_cross_tenant(ac, acme_admin_h, globex_admin_h, admin_h):
    r = await ac.post("/admin/api-keys", headers=acme_admin_h,
                      json={"name": "x", "application_id": "support-bot",
                            "tenant_id": "globex"})
    assert r.status_code == 403 and code(r) == "tenant_access_denied"
    r = await ac.post("/admin/api-keys", headers=acme_admin_h,
                      json={"name": "x", "application_id": "support-bot"})
    assert r.status_code == 404  # app belongs to another tenant
    r = await ac.get("/admin/api-keys?tenant_id=globex", headers=acme_admin_h)
    assert r.status_code == 403
    gk = await ac.post("/admin/api-keys", headers=globex_admin_h,
                       json={"name": "g", "application_id": "support-bot"})
    gid = gk.json()["key"]["id"]
    for method, path in (("DELETE", f"/admin/api-keys/{gid}"),
                         ("POST", f"/admin/api-keys/{gid}/rotate"),
                         ("GET", f"/admin/api-keys/{gid}/usage")):
        r = await ac.request(method, path, headers=acme_admin_h)
        assert r.status_code == 404
    # platform admin must name a tenant, and sees all when listing
    r = await ac.post("/admin/api-keys", headers=admin_h,
                      json={"name": "x", "application_id": "support-bot"})
    assert r.status_code == 400
    r = await ac.get("/admin/api-keys", headers=admin_h)
    assert {k["tenant_id"] for k in r.json()["items"]} >= {"acme", "globex"}


async def test_key_pagination(ac, acme_admin_h):
    for i in range(3):
        await ac.post("/admin/api-keys", headers=acme_admin_h,
                      json={"name": f"p{i}", "application_id": "salesforce-crm"})
    seen, cur = [], None
    while True:
        url = "/admin/api-keys?limit=2" + (f"&cursor={cur}" if cur else "")
        j = (await ac.get(url, headers=acme_admin_h)).json()
        seen += [k["id"] for k in j["items"]]
        cur = j["next_cursor"]
        if not cur:
            break
    assert len(seen) == len(set(seen)) >= 4


async def test_rbac_forbidden(ac, viewer_h, app_role_h):
    for h in (viewer_h, app_role_h):
        assert (await ac.get("/admin/api-keys", headers=h)).status_code == 403
        r = await ac.post("/admin/api-keys", headers=h,
                          json={"name": "x", "application_id": "salesforce-crm"})
        assert r.status_code == 403 and code(r) == "permission_denied"
        assert (await ac.post("/admin/policies", headers=h, json={})).status_code == 403
        assert (await ac.put("/admin/tenants/acme/guardrails", headers=h,
                             json={})).status_code == 403
        assert (await ac.get("/admin/audit", headers=h)).status_code == 403
        assert (await ac.get("/admin/providers", headers=h)).status_code == 403
        assert (await ac.delete("/admin/models/gpt-4o", headers=h)).status_code == 403
    assert (await ac.get("/admin/logs", headers=viewer_h)).status_code == 200
    assert (await ac.get("/admin/usage/summary", headers=viewer_h)).status_code == 200
    assert (await ac.get("/admin/models", headers=app_role_h)).status_code == 200
    assert (await ac.get("/admin/logs", headers=app_role_h)).status_code == 403
    assert (await ac.get("/admin/models")).status_code == 401


# ------------------------------------------------------------------ models / routes / providers
async def test_models_and_registry_invalidation(ac, admin_h, acme_admin_h, app):
    r = await ac.get("/admin/models", headers=admin_h)
    assert r.status_code == 200
    by = {m["alias"]: m for m in r.json()}
    assert by["mock-echo"]["provider_configured"] is True
    assert by["mock-echo"]["circuit_state"] == "closed"
    assert isinstance(by["gpt-4o"]["provider_configured"], bool)
    assert (await ac.get("/admin/models", headers=acme_admin_h)).status_code == 200

    new = {"alias": "my-model", "provider": "mock", "model_id": "mock-echo",
           "context_window": 1000, "tags": ["private"]}
    r = await ac.post("/admin/models", json=new, headers=admin_h)
    assert r.status_code == 201 and r.json()["provider_configured"] is True
    assert (await ac.post("/admin/models", json=new, headers=admin_h)).status_code == 409
    from gateway.routers.admin_common import get_registry  # noqa: PLC0415

    class R:  # minimal request stand-in
        pass
    r_ = R()
    r_.app = app
    reg = get_registry(r_)
    assert (await reg.get_model("my-model")).context_window == 1000
    r = await ac.put("/admin/models/my-model", headers=admin_h,
                     json={**new, "alias": "ignored", "context_window": 2000})
    assert r.json()["alias"] == "my-model" and r.json()["context_window"] == 2000
    assert (await reg.get_model("my-model")).context_window == 2000  # invalidated
    assert (await ac.delete("/admin/models/my-model", headers=admin_h)).json() == {"ok": True}
    assert await reg.get_model("my-model") is None
    assert (await ac.delete("/admin/models/my-model", headers=admin_h)).status_code == 404
    bad = await ac.post("/admin/models", headers=admin_h, json={"alias": "x"})
    assert bad.status_code == 400 and code(bad) == "invalid_request"
    assert (await ac.post("/admin/models", json=new, headers=acme_admin_h)).status_code == 403
    assert (await ac.put("/admin/models/fast", json=new, headers=admin_h)).status_code == 400


async def test_routes(ac, admin_h, acme_admin_h):
    r = await ac.get("/admin/routes", headers=acme_admin_h)
    assert "fast" in {x["alias"] for x in r.json()}
    assert (await ac.get("/admin/routes/fast", headers=acme_admin_h)).json()["strategy"] \
        == "priority"
    assert (await ac.get("/admin/routes/zzz", headers=admin_h)).status_code == 404
    body = {"alias": "x", "targets": ["mock-echo"], "strategy": "cheapest"}
    r = await ac.put("/admin/routes/mine", json=body, headers=admin_h)
    assert r.status_code == 200 and r.json()["alias"] == "mine"
    assert (await ac.put("/admin/routes/mine", json=body, headers=acme_admin_h)
            ).status_code == 403
    assert (await ac.put("/admin/routes/mine", headers=admin_h,
                         json={**body, "targets": []})).status_code == 400
    assert (await ac.put("/admin/routes/gpt-4o", json=body, headers=admin_h)).status_code == 400
    assert (await ac.delete("/admin/routes/mine", headers=admin_h)).json() == {"ok": True}
    assert (await ac.delete("/admin/routes/mine", headers=admin_h)).status_code == 404


async def test_providers(ac, admin_h):
    r = await ac.get("/admin/providers", headers=admin_h)
    assert r.status_code == 200
    by = {p["name"]: p for p in r.json()}
    assert by["mock"]["configured"] is True and by["mock"]["circuit"]["state"] == "closed"


# ---- policies, guardrails, templates
async def test_policies_crud_and_effective(ac, acme_admin_h, globex_admin_h, admin_h):
    r = await ac.post("/admin/policies", headers=acme_admin_h,
                      json={"model_alias": "fast", "max_tokens": 100, "rpm_limit": 5})
    assert r.status_code == 201
    pol = r.json()
    assert pol["tenant_id"] == "acme" and pol["id"].startswith("pol_")
    r = await ac.get("/admin/policies", headers=acme_admin_h)
    assert pol["id"] in {p["id"] for p in r.json()["items"]}
    assert all(p["tenant_id"] == "acme" for p in r.json()["items"])
    r = await ac.get("/admin/policies?limit=1", headers=acme_admin_h)
    assert r.json()["next_cursor"]

    eff = await ac.get("/admin/policies/effective?application_id=salesforce-crm&alias=fast",
                       headers=acme_admin_h)
    assert eff.status_code == 200
    assert eff.json()["max_tokens"] == 100 and eff.json()["rpm_limit"] == 5
    deny = await ac.get("/admin/policies/effective?alias=premium", headers=acme_admin_h)
    assert deny.json()["allowed"] is False and deny.json()["reasons"]
    r = await ac.get("/admin/policies/effective?alias=fast&tenant_id=globex",
                     headers=acme_admin_h)
    assert r.status_code == 403
    r = await ac.get("/admin/policies/effective?alias=fast&tenant_id=globex", headers=admin_h)
    assert r.status_code == 200 and r.json()["max_tokens"] == 2048
    assert (await ac.get("/admin/policies/effective?alias=fast",
                         headers=admin_h)).status_code == 400

    r = await ac.put(f"/admin/policies/{pol['id']}", headers=acme_admin_h,
                     json={"model_alias": "fast", "allowed": False})
    assert r.json()["allowed"] is False and r.json()["tenant_id"] == "acme"
    # other tenant cannot see / change / delete
    assert (await ac.put(f"/admin/policies/{pol['id']}", headers=globex_admin_h,
                         json={"allowed": True})).status_code == 404
    assert (await ac.delete(f"/admin/policies/{pol['id']}",
                            headers=globex_admin_h)).status_code == 404
    g = await ac.get("/admin/policies", headers=globex_admin_h)
    assert pol["id"] not in {p["id"] for p in g.json()["items"]}
    assert (await ac.get("/admin/policies?tenant_id=acme",
                         headers=globex_admin_h)).status_code == 403
    # body tenant_id cannot escape
    r = await ac.post("/admin/policies", headers=globex_admin_h,
                      json={"tenant_id": "acme", "model_alias": "*"})
    assert r.status_code == 403
    r = await ac.post("/admin/policies", headers=acme_admin_h,
                      json={"application_id": "support-bot"})
    assert r.status_code == 404
    assert (await ac.delete(f"/admin/policies/{pol['id']}",
                            headers=acme_admin_h)).json() == {"ok": True}
    assert (await ac.delete(f"/admin/policies/{pol['id']}",
                            headers=acme_admin_h)).status_code == 404
    assert (await ac.post("/admin/policies", headers=acme_admin_h,
                          json={"max_tokens": 0})).status_code == 400


async def test_guardrails(ac, acme_admin_h, admin_h):
    g = await ac.get("/admin/tenants/acme/guardrails", headers=acme_admin_h)
    assert g.status_code == 200 and g.json()["tenant_id"] == "acme"
    r = await ac.put("/admin/tenants/acme/guardrails", headers=acme_admin_h,
                     json={"pii_mode": "redact", "blocked_terms": ["secretword"],
                           "pii_types": [], "tenant_id": "globex"})
    assert r.status_code == 200 and r.json()["tenant_id"] == "acme"
    assert (await ac.get("/admin/tenants/acme/guardrails",
                         headers=acme_admin_h)).json()["blocked_terms"] == ["secretword"]
    assert (await ac.get("/admin/tenants/globex/guardrails",
                         headers=acme_admin_h)).status_code == 403
    assert (await ac.put("/admin/tenants/globex/guardrails", json={},
                         headers=acme_admin_h)).status_code == 403
    assert (await ac.put("/admin/tenants/acme/guardrails", json={"pii_mode": "weird"},
                         headers=acme_admin_h)).status_code == 400
    assert (await ac.get("/admin/tenants/zzz/guardrails", headers=admin_h)).status_code == 404

    t = await ac.post("/admin/guardrails/test", headers=acme_admin_h,
                      json={"text": "mail me at bob@example.com"})
    assert t.status_code == 200
    j = t.json()
    assert "bob@example.com" not in j["redacted_text"] and j["findings"]
    assert j["verdict"]["action"] == "allow"
    t = await ac.post("/admin/guardrails/test", headers=acme_admin_h,
                      json={"text": "this has SecretWord inside"})
    assert t.json()["verdict"]["action"] == "block"
    t = await ac.post("/admin/guardrails/test", headers=acme_admin_h,
                      json={"text": "hi", "tenant_id": "globex"})
    assert t.status_code == 403
    t = await ac.post("/admin/guardrails/test", headers=admin_h,
                      json={"text": "a@b.co", "tenant_id": "globex"})
    assert t.status_code == 200
    await ac.put("/admin/tenants/acme/guardrails", headers=acme_admin_h,
                 json={"pii_mode": "block"})
    t = await ac.post("/admin/guardrails/test", headers=acme_admin_h,
                      json={"text": "a@b.co"})
    assert t.json()["verdict"]["action"] == "block"


async def test_prompt_templates(ac, acme_admin_h, globex_admin_h, viewer_h):
    a = await ac.post("/admin/prompt-templates", headers=acme_admin_h,
                      json={"name": "greet", "template": "Hi {{ name }}, re {{topic}} {{name}}"})
    assert a.status_code == 201
    assert a.json()["version"] == 1 and a.json()["variables"] == ["name", "topic"]
    b = await ac.post("/admin/prompt-templates", headers=acme_admin_h,
                      json={"name": "greet", "template": "Yo {{x}}"})
    assert b.json()["version"] == 2 and b.json()["variables"] == ["x"]
    assert (await ac.get("/admin/prompt-templates/greet",
                         headers=acme_admin_h)).json()["version"] == 2
    assert (await ac.get("/admin/prompt-templates/greet?version=1",
                         headers=acme_admin_h)).json()["template"].startswith("Hi")
    assert (await ac.get("/admin/prompt-templates/greet?version=9",
                         headers=acme_admin_h)).status_code == 404
    lst = await ac.get("/admin/prompt-templates?limit=1", headers=acme_admin_h)
    assert len(lst.json()["items"]) == 1 and lst.json()["next_cursor"]
    # tenant isolation
    assert (await ac.get("/admin/prompt-templates/greet",
                         headers=globex_admin_h)).status_code == 404
    assert (await ac.get("/admin/prompt-templates?tenant_id=acme",
                         headers=globex_admin_h)).status_code == 403
    assert (await ac.get("/admin/prompt-templates", headers=viewer_h)).status_code == 403


# ------------------------------------------------------------------ logs / usage / audit
async def _seed_logs(store):
    now = datetime.now(UTC)
    for i, (tenant, status, model) in enumerate([
            ("acme", "success", "fast"), ("acme", "error", "sonnet"),
            ("globex", "success", "fast")]):
        await store.logs.insert(RequestLogDetail(
            request_id=f"req_l{i}", created_at=now - timedelta(minutes=i + 1), tenant_id=tenant,
            application_id="a", model_alias=model, provider="mock", status=status,
            http_status=200 if status == "success" else 502, input_tokens=10,
            output_tokens=5, cost_usd=0.1, latency_ms=100 * (i + 1),
            prompt_preview="hello", attempts=[{"provider": "mock", "model_id": "m",
                                               "alias": model, "status": "ok"}]))


async def test_logs(ac, acme_admin_h, admin_h, store):
    await _seed_logs(store)
    r = await ac.get("/admin/logs", headers=acme_admin_h)
    items = r.json()["items"]
    assert {i["request_id"] for i in items} == {"req_l0", "req_l1"}
    assert "attempts" not in items[0] and "prompt_preview" not in items[0]
    r = await ac.get("/admin/logs?status=error&model=sonnet&provider=mock", headers=acme_admin_h)
    assert [i["request_id"] for i in r.json()["items"]] == ["req_l1"]
    too_old = (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    r = await ac.get(f"/admin/logs?from={too_old}", headers=acme_admin_h)
    assert r.json()["items"] == []
    r = await ac.get("/admin/logs?limit=1", headers=acme_admin_h)
    assert r.json()["next_cursor"]
    r2 = await ac.get(f"/admin/logs?limit=1&cursor={r.json()['next_cursor']}",
                      headers=acme_admin_h)
    assert r2.json()["items"][0]["request_id"] != r.json()["items"][0]["request_id"]
    assert (await ac.get("/admin/logs?tenant_id=globex", headers=acme_admin_h)).status_code == 403
    assert (await ac.get("/admin/logs?status=bogus", headers=acme_admin_h)).status_code == 400
    d = await ac.get("/admin/logs/req_l0", headers=acme_admin_h)
    assert d.status_code == 200 and d.json()["attempts"][0]["provider"] == "mock"
    assert d.json()["prompt_preview"] == "hello"
    assert (await ac.get("/admin/logs/req_l2", headers=acme_admin_h)).status_code == 404
    assert (await ac.get("/admin/logs/req_l2", headers=admin_h)).status_code == 200
    r = await ac.get("/admin/logs?tenant_id=globex", headers=admin_h)
    assert [i["request_id"] for i in r.json()["items"]] == ["req_l2"]


async def test_usage_summary(ac, acme_admin_h, admin_h, store):
    await _seed_logs(store)
    r = await ac.get("/admin/usage/summary", headers=acme_admin_h)
    assert r.status_code == 200
    j = r.json()
    assert j["group_by"] == "day" and j["totals"]["requests"] == 2
    assert j["totals"]["errors"] == 1 and "from" in j
    assert (datetime.fromisoformat(j["to"].replace("Z", "+00:00"))
            - datetime.fromisoformat(j["from"].replace("Z", "+00:00"))).days == 7
    r = await ac.get("/admin/usage/summary?group_by=model", headers=acme_admin_h)
    assert {s["key"] for s in r.json()["series"]} == {"fast", "sonnet"}
    r = await ac.get("/admin/usage/summary", headers=admin_h)
    assert r.json()["totals"]["requests"] == 3
    r = await ac.get("/admin/usage/summary?tenant_id=globex", headers=admin_h)
    assert r.json()["totals"]["requests"] == 1
    assert (await ac.get("/admin/usage/summary?tenant_id=globex",
                         headers=acme_admin_h)).status_code == 403
    assert (await ac.get("/admin/usage/summary?group_by=x", headers=admin_h)).status_code == 400
    f = "2020-01-01T00:00:00Z"
    assert (await ac.get(f"/admin/usage/summary?from={f}&to={f}",
                         headers=admin_h)).status_code == 400
    r = await ac.get("/admin/usage/summary?application_id=a", headers=acme_admin_h)
    assert r.json()["totals"]["requests"] == 2


async def test_audit_and_mutations_audited(ac, acme_admin_h, admin_h, store):
    await ac.post("/admin/api-keys", headers=acme_admin_h,
                  json={"name": "a", "application_id": "salesforce-crm"})
    await ac.get("/admin/tenants/globex", headers=acme_admin_h)  # denied + audited
    r = await ac.get("/admin/audit", headers=acme_admin_h)
    assert r.status_code == 200
    actions = {e["action"] for e in r.json()["items"]}
    assert "keys:create" in actions
    assert all(e["tenant_id"] == "acme" for e in r.json()["items"])
    deny = await ac.get("/admin/audit?decision=deny", headers=acme_admin_h)
    assert deny.json()["items"] and all(e["decision"] == "deny" for e in deny.json()["items"])
    assert (await ac.get("/admin/audit?decision=maybe", headers=acme_admin_h)).status_code == 400
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    assert (await ac.get(f"/admin/audit?from={future}",
                         headers=acme_admin_h)).json()["items"] == []
    assert (await ac.get("/admin/audit?tenant_id=globex",
                         headers=acme_admin_h)).status_code == 403
    for i in range(3):
        await store.audit.insert(AuditEvent(
            id=f"aud_x{i}", ts=datetime.now(UTC), actor="x", tenant_id="acme",
            action="t", resource="r", decision="allow"))
    p = await ac.get("/admin/audit?limit=2", headers=acme_admin_h)
    assert len(p.json()["items"]) == 2 and p.json()["next_cursor"]
    allr = await ac.get("/admin/audit", headers=admin_h)
    assert allr.status_code == 200
    await ac.post("/admin/tenants", json={"name": "Z", "id": "zed"}, headers=admin_h)
    ev = await ac.get("/admin/audit?limit=200", headers=admin_h)
    assert "tenants:create" in {e["action"] for e in ev.json()["items"]}


async def test_impersonation(ac, admin_h):
    h = {**admin_h, "X-Gateway-Tenant": "globex"}
    r = await ac.get("/admin/api-keys", headers=h)
    assert r.status_code == 200 and {k["tenant_id"] for k in r.json()["items"]} <= {"globex"}
    r = await ac.post("/admin/api-keys", headers=h,
                      json={"name": "imp", "application_id": "support-bot"})
    assert r.status_code == 201 and r.json()["key"]["tenant_id"] == "globex"
    r = await ac.get("/admin/policies", headers=h)
    assert {p["tenant_id"] for p in r.json()["items"]} == {"globex"}
    r = await ac.get("/admin/audit?limit=200", headers=h)
    assert any(e["action"] == "impersonate" for e in r.json()["items"])
    r = await ac.post("/admin/prompt-templates", headers=h,
                      json={"name": "n", "template": "t"})
    assert r.json()["tenant_id"] == "globex"


async def test_route_collision_and_no_key_hash_anywhere(ac, admin_h, acme_admin_h):
    r = await ac.get("/admin/api-keys", headers=admin_h)
    assert "key_hash" not in r.text and "created_by" not in r.text


@pytest.mark.parametrize("path", ["/admin/tenants", "/admin/audit", "/admin/providers"])
async def test_unauthenticated(ac, path):
    r = await ac.get(path)
    assert r.status_code == 401 and code(r) == "missing_credentials"
