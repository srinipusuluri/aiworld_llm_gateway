"""G4 configuration management: versioning/rollback (UC61), bundles/simulator (UC62),
draft/publish/staged/scheduled rollout (UC63), RBAC + locks."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from gateway.storage.seed import create_api_key
from gateway.storage.sql.config_store import app_bucket

pytest_plugins = ["tests.integration.test_admin_support"]
C = "/admin/config"


async def _role_h(store, settings, role, tenant="acme", app="salesforce-crm"):
    _, raw = await create_api_key(store, settings, tenant_id=tenant, application_id=app,
                                  name=f"cfg-{role}", roles=[role])
    return {"X-API-Key": raw}


async def _mk_policy(ac, h, **kw):
    body = {"model_alias": "gpt-4o", **kw}
    r = await ac.post("/admin/policies", json=body, headers={**h, "X-Change-Reason": "initial"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ------------------------------------------------------------------ UC61
async def test_versions_diff_rollback(ac, acme_admin_h, admin_h):
    h = acme_admin_h
    pid = await _mk_policy(ac, h, max_tokens=1000)
    r = await ac.put(f"/admin/policies/{pid}", headers={**h, "X-Change-Reason": "tighten"},
                     json={"model_alias": "gpt-4o", "max_tokens": 200})
    assert r.status_code == 200
    r = await ac.get(f"{C}/versions", params={"kind": "policy", "resource_id": pid}, headers=h)
    items = r.json()["items"]
    assert [v["version"] for v in items] == [2, 1]
    assert items[0]["reason"] == "tighten" and items[0]["actor"]
    assert len(items[0]["content_hash"]) == 64
    d = (await ac.get(f"{C}/diff", params={"kind": "policy", "resource_id": pid},
                      headers=h)).json()
    assert d["from"] == 1 and d["to"] == 2
    assert "max_tokens" in d["readable"] and d["changes"][0]["op"] == "replace"
    rb = await ac.post(f"{C}/rollback", headers=h, json={
        "kind": "policy", "resource_id": pid, "version": 1, "reason": "oops"})
    assert rb.status_code == 200, rb.text
    assert rb.json()["new_version"]["version"] == 3
    assert rb.json()["new_version"]["action"] == "rollback"
    live = (await ac.get("/admin/policies", headers=h)).json()["items"]
    assert [p for p in live if p["id"] == pid][0]["max_tokens"] == 1000
    # version rows are immutable history: v1 still exists unchanged
    v1 = [v for v in (await ac.get(f"{C}/versions", params={"resource_id": pid},
                                   headers=h)).json()["items"] if v["version"] == 1][0]
    v1full = (await ac.get(f"{C}/versions/{v1['id']}", headers=h)).json()
    assert v1full["content"]["max_tokens"] == 1000
    audit = (await ac.get("/admin/audit", headers=h)).json()["items"]
    assert any(a["action"] == "config:rollback" for a in audit)
    # delete is versioned; rollback restores
    await ac.delete(f"/admin/policies/{pid}", headers=h)
    vs = (await ac.get(f"{C}/versions", params={"resource_id": pid}, headers=h)).json()["items"]
    assert vs[0]["action"] == "delete"
    rb = await ac.post(f"{C}/rollback", headers=h, json={
        "kind": "policy", "resource_id": pid, "version": 3, "reason": "undelete"})
    assert rb.status_code == 200
    assert pid in [p["id"] for p in (await ac.get("/admin/policies", headers=h)).json()["items"]]


async def test_guardrail_and_limit_and_model_versions(ac, acme_admin_h, admin_h):
    h = acme_admin_h
    await ac.put("/admin/tenants/acme/guardrails", headers=h, json={"pii_mode": "block"})
    r = await ac.get(f"{C}/versions", params={"kind": "guardrails", "resource_id": "acme"},
                     headers=h)
    assert r.json()["items"][0]["diff"]
    m = (await ac.get("/admin/models", headers=admin_h)).json()[0]
    await ac.put(f"/admin/models/{m['alias']}", headers=admin_h,
                 json={**m, "description": "changed"})
    r = await ac.get(f"{C}/versions", params={"kind": "model", "resource_id": m["alias"]},
                     headers=admin_h)
    assert r.json()["items"][0]["action"] == "update"
    r = await ac.get(f"{C}/versions", params={"kind": "model"}, headers=h)
    assert r.status_code == 403  # platform-only kind


async def test_rollback_respects_locks(ac, acme_admin_h, admin_h):
    pid = await _mk_policy(ac, admin_h, tenant_id="acme", max_tokens=500, locked=True)
    await ac.put(f"/admin/policies/{pid}", headers=admin_h, json={
        "tenant_id": "acme", "model_alias": "gpt-4o", "max_tokens": 100, "locked": True})
    r = await ac.post(f"{C}/rollback", headers=acme_admin_h, json={
        "kind": "policy", "resource_id": pid, "version": 1, "reason": "x"})
    assert r.status_code in (403, 404), r.text
    r = await ac.post(f"{C}/rollback", headers=admin_h, json={
        "kind": "policy", "resource_id": pid, "version": 1, "reason": "platform ok",
        "tenant_id": "acme"})
    assert r.status_code == 200


# ------------------------------------------------------------------ UC62
async def test_export_import_roundtrip_and_conflicts(ac, acme_admin_h, globex_admin_h,
                                                     admin_h, store):
    h = acme_admin_h
    await _mk_policy(ac, h, max_tokens=321)
    b = (await ac.get(f"{C}/export", headers=h)).json()
    assert b["schema"] == "llm-gateway-config" and b["schema_version"] == 1
    assert b["secrets_included"] is False
    assert "models" not in b["contents"]  # tenant admin: platform sections omitted
    assert all("tenant_id" not in p for p in b["contents"]["policies"])
    # dry run into globex: policy for gpt-4o created, nothing written
    r = await ac.post(f"{C}/import", headers=globex_admin_h, json={"bundle": b})
    j = r.json()
    assert j["dry_run"] and j["applied"] == 0
    n0 = len((await ac.get("/admin/policies", headers=globex_admin_h)).json()["items"])
    assert j["summary"]["create"] >= 1
    # missing-app conflict (acme app salesforce-crm not in globex)
    b2 = {**b}
    b2["contents"] = {"policies": [{"model_alias": "x", "application_id": "salesforce-crm"}]}
    from gateway.storage.sql.config_store import content_hash
    b2["content_hash"] = content_hash(b2["contents"])
    r = await ac.post(f"{C}/import", headers=globex_admin_h, json={"bundle": b2})
    assert r.json()["valid"] is False and r.json()["conflicts"]
    # apply requires reason
    r = await ac.post(f"{C}/import", headers=globex_admin_h,
                      json={"bundle": b, "dry_run": False})
    assert r.status_code == 400
    r = await ac.post(f"{C}/import", headers=globex_admin_h,
                      json={"bundle": b, "dry_run": False, "reason": "promote"})
    assert r.json()["applied"] >= 1, r.text
    pols = (await ac.get("/admin/policies", headers=globex_admin_h)).json()["items"]
    assert len(pols) > n0 and all(p["tenant_id"] == "globex" for p in pols)
    vs = (await ac.get(f"{C}/versions", params={"kind": "policy"},
                       headers=globex_admin_h)).json()["items"]
    assert vs[0]["action"] == "import"
    # idempotent: second dry run shows unchanged
    r = await ac.post(f"{C}/import", headers=globex_admin_h, json={"bundle": b})
    assert r.json()["summary"]["create"] == 0


async def test_bundle_integrity_schema_and_secrets(ac, acme_admin_h, admin_h):
    b = (await ac.get(f"{C}/export", headers=admin_h, params={"tenant_id": "acme"})).json()
    assert "models" in b["contents"] and "routes" in b["contents"]
    import json
    assert "sk-gw" not in json.dumps(b) and "api_key" not in json.dumps(b).lower()
    bad = {**b, "schema_version": 99}
    r = await ac.post(f"{C}/import", headers=acme_admin_h, json={"bundle": bad})
    assert r.status_code == 400
    tampered = json.loads(json.dumps(b))
    tampered["contents"]["policies"] = [{"model_alias": "evil"}]
    r = await ac.post(f"{C}/import", headers=acme_admin_h, json={"bundle": tampered})
    assert r.status_code == 400 and "hash" in r.text
    # tenant admin importing platform sections -> conflicts, nothing applied
    r = await ac.post(f"{C}/import", headers=acme_admin_h,
                      json={"bundle": b, "dry_run": False, "reason": "try"})
    kinds = {c["kind"] for c in r.json()["conflicts"]}
    assert {"model", "route"} <= kinds


async def test_simulator_no_upstream_no_write(ac, acme_admin_h, store):
    h = acme_admin_h
    await _mk_policy(ac, h, max_tokens=4000)
    before = (await ac.get("/admin/policies", headers=h)).json()
    body = {
        "draft": {"policies": [{"model_alias": "gpt-4o", "allowed": False},
                               {"model_alias": "fast", "max_tokens": 50}],
                  "guardrails": {"pii_mode": "block"}},
        "requests": [
            {"model": "gpt-4o", "application_id": "salesforce-crm", "text": "hi"},
            {"model": "fast", "application_id": "salesforce-crm", "max_tokens": 200,
             "text": "mail me at bob@example.com"},
            {"model": "mock-echo", "application_id": "salesforce-crm"}]}
    r = await ac.post(f"{C}/simulate", headers=h, json=body)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["upstream_calls"] == 0
    v = {x["model"]: x for x in j["results"]}
    assert v["gpt-4o"]["verdict"] in ("newly_denied", "denied_both")
    assert v["fast"]["clamp"]["would_be_clamped_to"] == 50
    assert v["fast"]["pii"]["draft"]["outcome"] == "blocked"
    assert v["fast"]["pii"]["current"]["outcome"] == "redacted"
    assert "pii" in v["fast"]["changes"]
    assert (await ac.get("/admin/policies", headers=h)).json() == before
    # simulate from recent logs
    await ac.post("/v1/chat/completions", headers={"X-API-Key": h["X-API-Key"]},
                  json={"model": "mock-echo", "messages": [{"role": "user", "content": "hi"}]})
    r = await ac.post(f"{C}/simulate", headers=h, json={
        "draft": {"policies": []}, "from_logs": {"limit": 10}})
    assert r.status_code == 200 and "evaluated" in r.json()


# ------------------------------------------------------------------ UC63
async def _draft(ac, h, **content):
    r = await ac.post(f"{C}/drafts", headers=h, json={
        "kind": "policy", "content": {"model_alias": "gpt-4o", **content}, "reason": "r"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _eff(ac, h, app, alias="gpt-4o"):
    r = await ac.get("/admin/policies/effective", headers=h,
                     params={"alias": alias, "application_id": app})
    return r.json()


async def test_draft_publish_immediate_and_rbac(ac, acme_admin_h, store, settings):
    dev = await _role_h(store, settings, "developer")
    viewer = await _role_h(store, settings, "viewer")
    did = await _draft(ac, dev, max_tokens=77)  # developer may draft
    r = await ac.post(f"{C}/drafts/{did}/publish", headers=dev, json={})
    assert r.status_code == 403  # but not publish
    r = await ac.post(f"{C}/drafts", headers=viewer, json={"kind": "policy", "content": {}})
    assert r.status_code == 403
    assert (await _eff(ac, acme_admin_h, "salesforce-crm"))["max_tokens"] is None
    r = await ac.post(f"{C}/drafts/{did}/publish", headers=acme_admin_h, json={
        "reason": "ship"})
    assert r.status_code == 200 and r.json()["status"] == "published"
    assert r.json()["version"]["action"] == "publish"
    assert (await _eff(ac, acme_admin_h, "salesforce-crm"))["max_tokens"] == 77
    r = await ac.post(f"{C}/drafts/{did}/publish", headers=acme_admin_h, json={})
    assert r.status_code == 400  # already published
    # cross-tenant: globex cannot see/publish acme's draft
    gl = await _role_h(store, settings, "tenant_admin", "globex", "support-bot")
    assert (await ac.get(f"{C}/drafts/{did}", headers=gl)).status_code == 404


async def test_staged_rollout_then_promote(ac, acme_admin_h, admin_h):
    h = acme_admin_h
    await ac.post("/admin/tenants/acme/applications", headers=admin_h,
                  json={"id": "beta-app", "name": "beta"})
    did = await _draft(ac, h, max_tokens=33)
    r = await ac.post(f"{C}/drafts/{did}/publish", headers=h, json={
        "mode": "staged", "apps": ["beta-app"]})
    assert r.status_code == 200 and r.json()["status"] == "staged"
    assert (await _eff(ac, h, "beta-app"))["max_tokens"] == 33
    assert (await _eff(ac, h, "salesforce-crm"))["max_tokens"] is None
    r = await ac.post(f"{C}/drafts/{did}/promote", headers=h)
    assert r.status_code == 200, r.text
    assert (await _eff(ac, h, "salesforce-crm"))["max_tokens"] == 33
    assert (await ac.get(f"{C}/drafts/{did}", headers=h)).json()["status"] == "published"


async def test_staged_percent_and_abort(ac, acme_admin_h, admin_h):
    h = acme_admin_h
    did = await _draft(ac, h, max_tokens=11)
    b = app_bucket("salesforce-crm")
    r = await ac.post(f"{C}/drafts/{did}/publish", headers=h, json={
        "mode": "staged", "percent": min(100, b + 1)})
    assert r.status_code == 200
    assert (await _eff(ac, h, "salesforce-crm"))["max_tokens"] == 11
    await ac.post(f"{C}/drafts/{did}/abort", headers=h)
    assert (await _eff(ac, h, "salesforce-crm"))["max_tokens"] is None


async def test_scheduled_activation_lazy(ac, acme_admin_h):
    h = acme_admin_h
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    did = await _draft(ac, h, max_tokens=5)
    await ac.post(f"{C}/drafts/{did}/publish", headers=h, json={
        "mode": "scheduled", "activate_at": future})
    assert (await _eff(ac, h, "salesforce-crm"))["max_tokens"] is None
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    did2 = await _draft(ac, h, model_alias="fast", max_tokens=9)
    await ac.post(f"{C}/drafts/{did2}/publish", headers=h, json={
        "mode": "scheduled", "activate_at": past})
    assert (await _eff(ac, h, "salesforce-crm", "fast"))["max_tokens"] == 9  # lazy, no job
    # admin read materializes it into a real policy + version
    assert (await ac.get(f"{C}/drafts/{did2}", headers=h)).json()["status"] == "published"
    vs = (await ac.get(f"{C}/versions", params={"kind": "policy"}, headers=h)).json()["items"]
    assert vs[0]["action"] == "publish"


async def test_locked_policy_cannot_be_drafted_by_tenant_admin(ac, acme_admin_h, admin_h):
    pid = await _mk_policy(ac, admin_h, tenant_id="acme", max_tokens=10, locked=True)
    r = await ac.post(f"{C}/drafts", headers=acme_admin_h, json={
        "kind": "policy", "resource_id": pid, "content": {"max_tokens": 9999}})
    assert r.status_code == 403
    r = await ac.post(f"{C}/drafts", headers=acme_admin_h, json={
        "kind": "policy", "content": {"max_tokens": 5, "locked": True}})
    assert r.status_code == 403
    r = await ac.post(f"{C}/drafts", headers=acme_admin_h, json={
        "kind": "guardrails", "content": {"pii_mode": "off"}})
    assert r.status_code == 201  # no floor on acme by default -> allowed
    # platform floor blocks loosening
    await ac.put("/admin/tenants/acme/guardrails", headers=admin_h,
                 json={"pii_mode": "block", "min_pii_mode": "block"})
    r = await ac.post(f"{C}/drafts", headers=acme_admin_h, json={
        "kind": "guardrails", "content": {"pii_mode": "off"}})
    assert r.status_code == 403
    rb_ver = (await ac.get(f"{C}/versions", params={"kind": "guardrails"},
                           headers=acme_admin_h)).json()["items"]
    assert rb_ver


async def test_config_endpoints_require_auth_and_role(ac, app_role_h, viewer_h):
    assert (await ac.get(f"{C}/versions")).status_code == 401
    assert (await ac.get(f"{C}/versions", headers=app_role_h)).status_code == 403
    assert (await ac.get(f"{C}/versions", headers=viewer_h)).status_code == 200
    r = await ac.post(f"{C}/rollback", headers=viewer_h, json={
        "kind": "policy", "resource_id": "x", "version": 1, "reason": "x"})
    assert r.status_code == 403
    assert (await ac.get(f"{C}/export", headers=viewer_h)).status_code == 200
    r = await ac.post(f"{C}/import", headers=viewer_h, json={"bundle": {}})
    assert r.status_code == 403
