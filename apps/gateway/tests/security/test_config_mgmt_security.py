"""G4 security: tenant isolation of versions/drafts, platform-only kinds, publish RBAC."""
from __future__ import annotations

from gateway.storage.seed import create_api_key

pytest_plugins = ["tests.integration.test_admin_support"]
C = "/admin/config"


async def test_cross_tenant_isolation(ac, acme_admin_h, globex_admin_h, admin_h):
    r = await ac.post("/admin/policies", headers=acme_admin_h,
                      json={"model_alias": "gpt-4o", "max_tokens": 9})
    pid = r.json()["id"]
    r = await ac.get(f"{C}/versions", params={"resource_id": pid}, headers=globex_admin_h)
    assert r.json()["items"] == []
    r = await ac.get(f"{C}/versions", params={"tenant_id": "acme"}, headers=globex_admin_h)
    assert r.status_code == 403
    vid = (await ac.get(f"{C}/versions", params={"resource_id": pid},
                        headers=acme_admin_h)).json()["items"][0]["id"]
    assert (await ac.get(f"{C}/versions/{vid}", headers=globex_admin_h)).status_code == 404
    r = await ac.post(f"{C}/rollback", headers=globex_admin_h, json={
        "kind": "policy", "resource_id": pid, "version": 1, "reason": "x"})
    assert r.status_code == 404
    r = await ac.post(f"{C}/rollback", headers=globex_admin_h, json={
        "kind": "policy", "resource_id": pid, "version": 1, "reason": "x",
        "tenant_id": "acme"})
    assert r.status_code == 403
    r = await ac.get(f"{C}/export", params={"tenant_id": "acme"}, headers=globex_admin_h)
    assert r.status_code == 403


async def test_platform_kinds_blocked_for_tenant_admin(ac, acme_admin_h):
    r = await ac.post(f"{C}/rollback", headers=acme_admin_h, json={
        "kind": "model", "resource_id": "gpt-4o", "version": 1, "reason": "x"})
    assert r.status_code == 403
    assert (await ac.get(f"{C}/diff", headers=acme_admin_h,
                         params={"kind": "route", "resource_id": "fast"})).status_code == 403


async def test_developer_cannot_publish_promote_or_rollback(ac, acme_admin_h, store, settings):
    _, raw = await create_api_key(store, settings, tenant_id="acme", application_id=None,
                                  name="dev", roles=["developer"])
    dev = {"X-API-Key": raw}
    r = await ac.post(f"{C}/drafts", headers=dev, json={
        "kind": "policy", "content": {"model_alias": "gpt-4o", "max_tokens": 3}})
    assert r.status_code == 201
    did = r.json()["id"]
    for path, body in ((f"/drafts/{did}/publish", {"mode": "immediate"}),
                       (f"/drafts/{did}/promote", None), (f"/drafts/{did}/abort", None),
                       ("/rollback", {"kind": "policy", "resource_id": "x", "version": 1,
                                      "reason": "x"}),
                       ("/import", {"bundle": {}})):
        r = await ac.post(C + path, headers=dev, json=body)
        assert r.status_code == 403, path


async def test_denied_publish_is_audited(ac, store, settings):
    _, raw = await create_api_key(store, settings, tenant_id="acme", application_id=None,
                                  name="dev2", roles=["developer"])
    await ac.post(f"{C}/drafts/none/publish", headers={"X-API-Key": raw}, json={})
    rows, _ = await store.audit.list("acme", decision="deny", limit=50)
    assert any(a.action == "config:publish" for a in rows)
