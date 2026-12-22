"""Governance security: tenant isolation, role gates, secret handling."""
from __future__ import annotations

import pytest

from gateway.governance.policy import GovernancePolicy
from gateway.storage.seed import create_api_key
from tests.integration.chat_helpers import hdr

G = "/admin/governance"


@pytest.fixture
def settings(settings):
    return settings.model_copy(update={"cron_secret": "cron-s3cret"})


async def _adm(store, settings, tenant, role="tenant_admin"):
    _, raw = await create_api_key(store, settings, tenant_id=tenant, application_id=None,
                                  name="k", roles=[role])
    return hdr(raw)


async def test_tenant_admin_cannot_target_other_tenant(client, store, settings):
    a = await _adm(store, settings, "acme")
    for method, path, kw in (
        ("GET", f"{G}/policy?tenant_id=globex", {}),
        ("PUT", f"{G}/policy?tenant_id=globex", {"json": {}}),
        ("GET", f"{G}/export?tenant_id=globex", {}),
        ("POST", f"{G}/purge", {"json": {"tenant_id": "globex"}}),
        ("POST", f"{G}/erasure", {"json": {"tenant_id": "globex", "user_id": "u"}}),
        ("POST", f"{G}/offboard", {"json": {"tenant_id": "globex"}}),
    ):
        r = await client.request(method, path, headers=a, **kw)
        assert r.status_code == 403, (path, r.status_code)


async def test_unauthenticated_and_viewer_denied(client, store, settings):
    assert (await client.get(f"{G}/policy")).status_code == 401
    v = await _adm(store, settings, "acme", "viewer")
    assert (await client.post(f"{G}/purge", headers=v, json={})).status_code == 403


async def test_cron_secret_not_accepted_as_admin_and_vice_versa(client, store, settings):
    r = await client.post(f"{G}/purge", headers={"x-cron-secret": "cron-s3cret"}, json={})
    assert r.status_code == 401
    a = await _adm(store, settings, "acme")
    assert (await client.get("/cron/purge", headers=a)).status_code == 401


async def test_export_excludes_credentials(client, store, settings):
    a = await _adm(store, settings, "acme")
    r = await client.get(f"{G}/export", headers=a)
    text = r.text
    assert "key_hash" not in text and "sk-gw-" not in text


def test_policy_floor_for_audit_retention():
    with pytest.raises(ValueError):
        GovernancePolicy(retention_days={"audit_events": 1}).validated()
