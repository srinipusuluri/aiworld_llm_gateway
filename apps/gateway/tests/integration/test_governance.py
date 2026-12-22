"""UC58-UC60: retention/purge, erasure + offboarding, residency, encrypted log text."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from gateway.contracts.admin import AuditEvent
from gateway.governance import policy as gp
from gateway.storage.seed import create_api_key
from gateway.storage.sql import batch_store as bs
from gateway.storage.sql import evals_store as ev
from gateway.storage.sql import rag_store as rg
from gateway.storage.sql import tables as t
from tests.integration.chat_helpers import body, hdr

G = "/admin/governance"
OLD = datetime.now(UTC) - timedelta(days=100)


@pytest.fixture
def settings(settings):
    return settings.model_copy(update={
        "default_key_rpm": 100_000, "default_tenant_rpm": 100_000, "cron_secret": "cron-s3cret",
        "log_prompts": True})


async def _key(store, settings, tenant, role):
    _, raw = await create_api_key(store, settings, tenant_id=tenant, application_id=None,
                                  name=f"{tenant}-{role}", roles=[role])
    return hdr(raw)


@pytest.fixture
async def adm(store, settings):
    return await _key(store, settings, "acme", "tenant_admin")


@pytest.fixture
async def dev(store, settings):
    return await _key(store, settings, "acme", "developer")


@pytest.fixture
async def other_adm(store, settings):
    return await _key(store, settings, "globex", "tenant_admin")


@pytest.fixture
async def pheader(admin_token):
    return {"Authorization": f"Bearer {admin_token}"}


async def _chat(client, adm, text="hi", user=None, model="mock-echo"):
    r = await client.post("/v1/chat/completions", headers=adm,
                          json=body(model, text, **({"user": user} if user else {})))
    assert r.status_code == 200, r.text
    return r.json()["gateway"]["request_id"]


async def _age(store, table, col, where, when=OLD):
    async with store.engine.begin() as c:
        await c.execute(sa.update(table).where(where).values({col: when}))


async def _count(store, table, where=None):
    q = sa.select(sa.func.count()).select_from(table)
    if where is not None:
        q = q.where(where)
    async with store.engine.connect() as c:
        return (await c.execute(q)).scalar_one()


# ------------------------------------------------------------------ policy + RBAC
async def test_policy_roundtrip_and_validation(client, adm):
    r = await client.put(f"{G}/policy", headers=adm, json={
        "retention_days": {"request_logs": 30}, "allowed_regions": [" EU-West-1 "]})
    assert r.status_code == 200 and r.json()["allowed_regions"] == ["eu-west-1"]
    assert (await client.get(f"{G}/policy", headers=adm)).json()["retention_days"] == {
        "request_logs": 30}
    bad = await client.put(f"{G}/policy", headers=adm, json={"retention_days": {"audit_events": 3}})
    assert bad.status_code == 400
    bad = await client.put(f"{G}/policy", headers=adm, json={"retention_days": {"nope": 3}})
    assert bad.status_code == 400
    bad = await client.put(f"{G}/policy", headers=adm, json={"surprise": 1})
    assert bad.status_code in (400, 422)


async def test_developer_forbidden(client, dev):
    for m, p in (("GET", "/policy"), ("POST", "/purge"), ("GET", "/export")):
        r = await client.request(m, G + p, headers=dev, **({"json": {}} if m == "POST" else {}))
        assert r.status_code == 403, p


# ------------------------------------------------------------------ UC58 purge
async def test_purge_dry_run_then_real_is_idempotent_and_audited(client, store, adm):
    for i in range(3):
        await _chat(client, adm, f"old {i}")
    await _chat(client, adm, "fresh")
    await _age(store, t.request_logs, "created_at",
               sa.and_(t.request_logs.c.tenant_id == "acme",
                       t.request_logs.c.prompt_preview.like("%old%")))
    await client.put(f"{G}/policy", headers=adm, json={"retention_days": {"request_logs": 30}})
    before = await _count(store, t.request_logs)
    dry = (await client.post(f"{G}/purge", headers=adm, json={"dry_run": True})).json()
    assert dry["results"][0]["counts"]["request_logs"] == 3
    assert await _count(store, t.request_logs) == before
    real = (await client.post(f"{G}/purge", headers=adm, json={})).json()
    assert real["results"][0]["counts"]["request_logs"] == 3
    assert await _count(store, t.request_logs) == before - 3
    again = (await client.post(f"{G}/purge", headers=adm, json={})).json()
    assert again["results"][0]["counts"]["request_logs"] == 0
    rows = (await store.audit.list("acme", limit=200))[0]
    assert [e for e in rows if e.action == "governance.purge" and "request_logs" in e.reason]


async def test_purge_other_data_classes(client, store, adm):
    old = {"created_at": OLD}
    await bs.BatchStore(store.engine).create_job("job_old", "acme", None, "x", 1, False,
                                                 [("a", {"model": "m"})])
    await _age(store, bs.batch_jobs, "created_at", bs.batch_jobs.c.id == "job_old")
    async with store.engine.begin() as c:
        await c.execute(sa.insert(rg.rag_collections).values(
            id="col1", tenant_id="acme", name="c", created_at=OLD))
        await c.execute(sa.insert(rg.rag_documents).values(
            id="doc1", tenant_id="acme", collection_id="col1", title="d", metadata={},
            chunk_count=1, char_count=3, created_at=OLD))
        await c.execute(sa.insert(rg.rag_chunks).values(
            id="ch1", tenant_id="acme", collection_id="col1", document_id="doc1", title="d",
            ord=0, text="abc"))
        await c.execute(sa.insert(ev.eval_runs).values(
            id="run1", tenant_id="acme", status="completed", created_at=OLD, **{}))
        await c.execute(sa.insert(ev.eval_results).values(
            id="res1", tenant_id="acme", run_id="run1", item_id="i", target_idx=0,
            created_at=OLD))
        await c.execute(sa.insert(t.audit_logs).values(
            id="aud_old", ts=OLD, actor="x", tenant_id="acme", action="a", resource="r",
            decision="allow", reason=""))
    del old
    await client.put(f"{G}/policy", headers=adm, json={"retention_days": {
        "batch_jobs": 30, "rag_docs": 30, "eval_runs": 30, "audit_events": 30, "cache": 1}})
    res = (await client.post(f"{G}/purge", headers=adm, json={})).json()["results"][0]
    c = res["counts"]
    assert c["batch_jobs"] == 1 and c["rag_docs"] == 1 and c["eval_runs"] == 1
    assert c["audit_events"] >= 1 and "cache" in res["skipped"]
    assert await _count(store, rg.rag_chunks, rg.rag_chunks.c.id == "ch1") == 0
    assert await _count(store, ev.eval_results, ev.eval_results.c.id == "res1") == 0
    assert await _count(store, bs.batch_job_items, bs.batch_job_items.c.job_id == "job_old") == 0


async def test_legal_hold_freezes_everything(client, store, adm, pheader):
    await _chat(client, adm, "old one")
    await _age(store, t.request_logs, "created_at", t.request_logs.c.tenant_id == "acme")
    async with store.engine.begin() as c:
        await c.execute(sa.insert(t.audit_logs).values(
            id="aud_old2", ts=OLD, actor="x", tenant_id="acme", action="a", resource="r",
            decision="allow", reason=""))
    r = await client.put(f"{G}/policy?tenant_id=acme", headers=pheader, json={
        "retention_days": {"request_logs": 30, "audit_events": 30}, "legal_hold": True})
    assert r.status_code == 200, r.text
    res = (await client.post(f"{G}/purge", headers=adm, json={})).json()["results"][0]
    assert res["blocked"] == "legal_hold" and res["counts"]["audit_events"] == 0
    assert await _count(store, t.audit_logs, t.audit_logs.c.id == "aud_old2") == 1
    assert await _count(store, t.request_logs, t.request_logs.c.tenant_id == "acme") == 1
    er = await client.post(f"{G}/erasure", headers=adm, json={"user_id": "u1"})
    assert er.status_code == 409
    evs = (await store.audit.list("acme", limit=200))[0]
    assert any(e.action == "governance.purge" and e.decision == "deny" for e in evs)


async def test_purge_is_tenant_scoped(client, store, adm, other_adm):
    await _chat(client, other_adm, "theirs")
    await _age(store, t.request_logs, "created_at", t.request_logs.c.tenant_id == "globex")
    await client.put(f"{G}/policy", headers=adm, json={"retention_days": {"request_logs": 30}})
    await client.post(f"{G}/purge", headers=adm, json={"tenant_id": "globex"})  # ignored/403
    assert await _count(store, t.request_logs, t.request_logs.c.tenant_id == "globex") == 1


# ------------------------------------------------------------------ cron
async def test_cron_requires_secret(client, store, adm, app):
    await client.put(f"{G}/policy", headers=adm, json={"retention_days": {"request_logs": 30}})
    assert (await client.get("/cron/purge")).status_code == 401
    assert (await client.get("/cron/purge", headers={"x-cron-secret": "wrong"})).status_code == 401
    assert (await client.get("/cron/purge", headers={"Authorization": "Bearer nope"})
            ).status_code == 401
    ok = await client.get("/cron/purge", headers={"Authorization": "Bearer cron-s3cret"})
    assert ok.status_code == 200 and ok.json()["tenants"] >= 1
    ok = await client.post("/cron/purge?dry_run=true", headers={"x-cron-secret": "cron-s3cret"})
    assert ok.status_code == 200 and ok.json()["dry_run"] is True
    evs = (await store.audit.list("acme", limit=200))[0]
    assert any(e.actor == "cron" and e.action == "governance.purge" for e in evs)


async def test_cron_disabled_without_secret(settings, kv, store):
    from tests.integration.chat_helpers import build_app
    s2 = settings.model_copy(update={"cron_secret": None})
    async with build_app(s2) as (_a, c, _s):
        r = await c.get("/cron/purge", headers={"x-cron-secret": ""})
        assert r.status_code == 404


# ------------------------------------------------------------------ UC59 erasure
async def test_erasure_anonymize_and_delete_with_receipt(client, store, adm, other_adm, settings):
    r1 = await _chat(client, adm, "my secret", user="alice")
    r2 = await _chat(client, adm, "another", user="alice")
    r3 = await _chat(client, adm, "bob stuff", user="bob")
    rg_ = await _chat(client, other_adm, "x", user="alice")
    async with store.engine.begin() as c:
        await c.execute(sa.insert(ev.eval_samples).values(
            id="s1", tenant_id="acme", request_id=r1, source="manual", prompt_preview="p",
            response_preview="r", created_at=OLD))
        await c.execute(sa.insert(rg.rag_collections).values(
            id="col2", tenant_id="acme", name="c2", created_at=OLD))
        await c.execute(sa.insert(rg.rag_documents).values(
            id="docA", tenant_id="acme", collection_id="col2", title="alice doc",
            metadata={"user_id": "alice"}, chunk_count=1, char_count=3, created_at=OLD))
        await c.execute(sa.insert(rg.rag_chunks).values(
            id="chA", tenant_id="acme", collection_id="col2", document_id="docA", title="t",
            ord=0, text="alice private"))
    await bs.BatchStore(store.engine).create_job("jb", "acme", None, "x", 1, False, [
        ("a", {"user": "alice", "model": "m"}), ("b", {"user": "bob", "model": "m"})])
    dry = (await client.post(f"{G}/erasure", headers=adm,
                             json={"user_id": "alice", "dry_run": True})).json()
    assert dry["receipt"]["counts"]["request_logs"] == 2
    assert (await store.logs.get(r1, "acme")).prompt_preview
    res = await client.post(f"{G}/erasure", headers=adm, json={"user_id": "alice"})
    assert res.status_code == 200, res.text
    rc = res.json()["receipt"]
    assert rc["counts"]["request_logs"] == 2 and rc["counts"]["eval_samples"] == 1
    assert rc["counts"]["batch_job_items"] == 1 and rc["counts"]["rag_documents"] == 1
    assert "alice" not in str(rc) and len(rc["receipt_hash"]) == 64 and rc["timestamp"]
    a1 = await store.logs.get(r1, "acme")
    assert a1.user_id.startswith("erased-") and a1.prompt_preview is None
    from gateway.core.userref import user_ref  # logs hold a keyed hash, never the raw `user`
    assert (await store.logs.get(r3, "acme")).user_id == user_ref(
        settings.effective_pepper, "acme", "bob")
    assert (await store.logs.get(rg_, "globex")).user_id == user_ref(
        settings.effective_pepper, "globex", "alice")  # other tenant untouched
    assert await _count(store, rg.rag_chunks, rg.rag_chunks.c.id == "chA") == 0
    evs = (await store.audit.list("acme", limit=200))[0]
    aud = [e for e in evs if e.action == "governance.erasure"]
    assert aud and rc["receipt_id"] in aud[0].reason and "alice" not in aud[0].resource
    # delete mode by explicit request ids
    d = await client.post(f"{G}/erasure", headers=adm,
                          json={"request_ids": [r3, r2], "mode": "delete"})
    assert d.json()["receipt"]["counts"]["request_logs"] == 2
    assert await store.logs.get(r3, "acme") is None
    miss = await client.post(f"{G}/erasure", headers=adm, json={})
    assert miss.status_code == 400


async def test_erasure_cannot_reach_other_tenant_request_ids(client, store, adm, other_adm):
    rid = await _chat(client, other_adm, "x")
    r = await client.post(f"{G}/erasure", headers=adm, json={"request_ids": [rid]})
    assert r.json()["receipt"]["counts"]["request_logs"] == 0
    assert await store.logs.get(rid, "globex") is not None


async def test_export_and_offboard(client, store, adm, other_adm, pheader):
    await _chat(client, adm, "export me", user="u1")
    await client.put(f"{G}/policy", headers=adm, json={"retention_days": {"request_logs": 90}})
    ex = (await client.get(f"{G}/export", headers=adm)).json()
    assert ex["manifest"]["tenant_id"] == "acme"
    assert ex["manifest"]["counts"]["request_logs"] >= 1
    assert "api_keys" not in ex["data"] and ex["manifest"]["sha256"]
    assert all(r["tenant_id"] == "acme" for r in ex["data"]["request_logs"])
    nd = await client.get(f"{G}/export?format=ndjson", headers=adm)
    assert nd.headers["content-type"].startswith("application/x-ndjson")
    assert nd.text.splitlines()[0].startswith('{"manifest"')
    # erase requires platform admin, confirm and export
    deny = await client.post(f"{G}/offboard", headers=adm,
                             json={"tenant_id": "acme", "erase": True, "confirm": "acme"})
    assert deny.status_code == 403
    bad = await client.post(f"{G}/offboard", headers=pheader | {"X-Gateway-Tenant": "acme"},
                            json={"tenant_id": "acme", "erase": True, "confirm": "nope"})
    assert bad.status_code == 400
    ok = await client.post(f"{G}/offboard", headers=pheader | {"X-Gateway-Tenant": "acme"},
                           json={"tenant_id": "acme", "erase": True, "confirm": "acme"})
    assert ok.status_code == 200, ok.text
    j = ok.json()
    assert j["receipt"]["export_sha256"] == j["manifest"]["sha256"]
    assert j["receipt"]["counts"]["request_logs"] >= 1
    assert await _count(store, t.request_logs, t.request_logs.c.tenant_id == "acme") == 0
    assert (await store.tenants.get("acme")).status == "suspended"
    evs = (await store.audit.list("acme", limit=200))[0]
    assert any(e.action == "governance.offboard_erase" for e in evs)
    assert isinstance(evs[0], AuditEvent)


# ------------------------------------------------------------------ UC60 residency
async def test_region_filter_prunes_candidates(client, store, adm, app):
    r = await client.get(f"{G}/regions", headers=adm)
    regions = {m["alias"]: m["region"] for m in r.json()["models"]}
    assert regions["mock-eu"] == "eu-west-1" and regions["mock-us"] == "us-east-1"
    assert regions["mock-echo"] is None
    # unrestricted: priority route picks mock-us first
    h = await client.post("/v1/chat/completions", headers=adm, json=body("regional", "x"))
    assert h.status_code == 200
    first = await store.logs.get(h.json()["gateway"]["request_id"], "acme")
    assert first.provider_model == "mock-us"
    await client.put(f"{G}/policy", headers=adm, json={"allowed_regions": ["eu-west-1"]})
    h = await client.post("/v1/chat/completions", headers=adm, json=body("regional", "x"))
    assert h.status_code == 200
    log = await store.logs.get(h.json()["gateway"]["request_id"], "acme")
    assert log.provider_model == "mock-eu"
    # direct call to a US model is denied
    d = await client.post("/v1/chat/completions", headers=adm, json=body("mock-us", "x"))
    assert d.status_code == 403
    # unknown-region model denied unless allowed
    u = await client.post("/v1/chat/completions", headers=adm, json=body("mock-echo", "x"))
    assert u.status_code == 403
    await client.put(f"{G}/policy", headers=adm, json={
        "allowed_regions": ["eu-west-1"], "allow_unknown_region": True})
    u = await client.post("/v1/chat/completions", headers=adm, json=body("mock-echo", "x"))
    assert u.status_code == 200


async def test_provider_region_metadata_fallback(store):
    from gateway.governance.residency import model_region
    m = await store.models.get("mock-echo")
    assert model_region(m, {"mock": "ap-south-1"}) == "ap-south-1"
    assert model_region(m, {}) is None


async def test_region_policy_isolated_per_tenant(client, adm, other_adm):
    await client.put(f"{G}/policy", headers=adm, json={"allowed_regions": ["eu-west-1"]})
    ok = await client.post("/v1/chat/completions", headers=other_adm, json=body("mock-us", "x"))
    assert ok.status_code == 200


# ------------------------------------------------------------------ UC60 encryption
async def test_encrypted_log_text_roundtrip(client, store, adm):
    await client.put(f"{G}/policy", headers=adm, json={"encrypt_logs": True})
    rid = await _chat(client, adm, "top secret sentence")
    raw = await store.logs.get(rid, "acme")
    assert raw.prompt_preview.startswith("gwe1.") and "secret" not in raw.prompt_preview
    assert raw.response_preview.startswith("gwe1.")
    # standard admin log view shows ciphertext only
    std = (await client.get(f"/admin/logs/{rid}", headers=adm)).json()
    assert std["prompt_preview"].startswith("gwe1.")
    plain = (await client.get(f"{G}/logs/{rid}", headers=adm)).json()
    assert plain["encrypted"] and plain["prompt_preview"].startswith("gwe1.")
    dec = (await client.get(f"{G}/logs/{rid}?decrypt=true", headers=adm)).json()
    assert "top secret sentence" in dec["prompt_preview"]
    evs = (await store.audit.list("acme", limit=200))[0]
    assert any(e.action == "governance.log_decrypt" for e in evs)
    # off by default for others / when disabled
    await client.put(f"{G}/policy", headers=adm, json={"encrypt_logs": False})
    rid2 = await _chat(client, adm, "plain text here")
    assert "plain text here" in (await store.logs.get(rid2, "acme")).prompt_preview


async def test_ciphertext_bound_to_request(store, client, adm):
    from gateway.governance.logcrypto import open_text
    from gateway.security.crypto import CryptoError
    await client.put(f"{G}/policy", headers=adm, json={"encrypt_logs": True})
    rid = await _chat(client, adm, "bound")
    ct = (await store.logs.get(rid, "acme")).prompt_preview
    with pytest.raises(CryptoError):
        open_text("acme", "req_other", ct)
    with pytest.raises(CryptoError):
        open_text("globex", rid, ct)


async def test_decrypt_other_tenant_log_404(client, store, adm, other_adm):
    await client.put(f"{G}/policy", headers=other_adm, json={"encrypt_logs": True})
    rid = await _chat(client, other_adm, "theirs")
    r = await client.get(f"{G}/logs/{rid}?decrypt=true", headers=adm)
    assert r.status_code == 404


def test_policy_model_defaults():
    p = gp.GovernancePolicy()
    assert not p.legal_hold and not p.encrypt_logs and p.allowed_regions == []
