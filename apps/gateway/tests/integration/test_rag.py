from __future__ import annotations

import pytest

from gateway.storage.seed import create_api_key
from tests.integration.chat_helpers import body, hdr, mock_adapter, parse_sse

RAG = {"collection": "acme-handbook", "top_k": 3}


@pytest.fixture
async def acme_admin(store, settings):
    _, raw = await create_api_key(store, settings, tenant_id="acme", application_id=None,
                                  name="adm", roles=["tenant_admin"])
    return raw


@pytest.fixture
async def globex_admin(store, settings):
    _, raw = await create_api_key(store, settings, tenant_id="globex", application_id=None,
                                  name="gadm", roles=["tenant_admin"])
    return raw


def _ctx(app) -> str:
    return mock_adapter(app).last_request.messages[0].content


async def _ask(client, key, text="What is the refund policy?", **extra):
    return await client.post("/v1/chat/completions", headers=hdr(key),
                             json=body(text=text, gateway={"rag": RAG, **extra.pop("gw", {})},
                                       **extra))


# ---------------------------------------------------------------- seed / collections API
async def test_seed_collections(client, demo_api_key):
    r = await client.get("/v1/rag/collections", headers=hdr(demo_api_key))
    assert r.status_code == 200
    by_name = {c["name"]: c for c in r.json()["data"]}
    assert by_name["acme-handbook"]["document_count"] == 8
    assert "globex-faq" not in by_name  # tenant isolation in listing
    docs = await client.get(f"/v1/rag/collections/{by_name['acme-handbook']['id']}/documents",
                            headers=hdr(demo_api_key))
    assert len(docs.json()["data"]) == 8


async def test_collection_crud_and_docs_with_pii_redaction(client, acme_admin, demo_api_key):
    h = hdr(acme_admin)
    r = await client.post("/v1/rag/collections", headers=h,
                          json={"name": "kb", "description": "d"})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert (await client.post("/v1/rag/collections", headers=h, json={"name": "kb"})
            ).status_code == 409
    d = await client.post(f"/v1/rag/collections/{cid}/documents", headers=h, json={
        "title": "Contacts", "metadata": {"k": "v"},
        "text": "Billing questions go to jane.doe@example.com.\n\nPhone support is open 9-5."})
    assert d.status_code == 201, d.text
    assert d.json()["pii_redactions"] == {"EMAIL": 1}
    s = await client.post("/v1/rag/search", headers=hdr(demo_api_key),  # app role can read
                          json={"collection": "kb", "query": "billing questions email"})
    hits = s.json()["data"]
    assert hits and "[EMAIL_1]" in hits[0]["text"] and "jane.doe" not in s.text
    assert (await client.delete(f"/v1/rag/collections/{cid}/documents/{d.json()['id']}",
                                headers=h)).json()["deleted"] is True
    assert (await client.delete(f"/v1/rag/collections/{cid}", headers=h)).status_code == 200
    assert (await client.delete(f"/v1/rag/collections/{cid}", headers=h)).status_code == 404


async def test_manage_requires_permission(client, demo_api_key):
    h = hdr(demo_api_key)  # app role: rag:read only
    assert (await client.post("/v1/rag/collections", headers=h,
                              json={"name": "x"})).status_code == 403
    assert (await client.post("/v1/rag/collections/col_acme_handbook/documents", headers=h,
                              json={"title": "t", "text": "t"})).status_code == 403
    assert (await client.delete("/v1/rag/collections/col_acme_handbook",
                                headers=h)).status_code == 403
    assert (await client.get("/v1/rag/collections")).status_code == 401


async def test_search_ranking_and_top_k(client, demo_api_key):
    r = await client.post("/v1/rag/search", headers=hdr(demo_api_key), json={
        "collection": "acme-handbook", "query": "how long do refunds take", "top_k": 2})
    data = r.json()["data"]
    assert r.status_code == 200 and 1 <= len(data) <= 2
    assert data[0]["title"] == "Refund Policy" and data[0]["score"] >= data[-1]["score"]
    r = await client.post("/v1/rag/search", headers=hdr(demo_api_key), json={
        "collection": "acme-handbook", "query": "rate limit requests per minute"})
    assert r.json()["data"][0]["title"] == "API Limits"


async def test_tenant_isolation_and_404(client, demo_api_key, globex_admin):
    h = hdr(demo_api_key)
    r = await client.post("/v1/rag/search", headers=h,
                          json={"collection": "globex-faq", "query": "x"})
    assert r.status_code == 404
    r = await client.post("/v1/rag/search", headers=h, json={"collection": "nope", "query": "x"})
    assert r.status_code == 404
    # globex's own key works; acme's id is invisible to globex
    ok = await client.post("/v1/rag/search", headers=hdr(globex_admin),
                           json={"collection": "globex-faq", "query": "shipping days"})
    assert ok.status_code == 200 and ok.json()["data"]
    assert (await client.get("/v1/rag/collections/col_acme_handbook/documents",
                             headers=hdr(globex_admin))).status_code == 404
    assert (await client.delete("/v1/rag/collections/col_acme_handbook",
                                headers=hdr(globex_admin))).status_code == 404
    # chat hook: other tenant's / unknown collection -> 404
    r = await client.post("/v1/chat/completions", headers=h, json=body(
        gateway={"rag": {"collection": "globex-faq"}}))
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    r = await client.post("/v1/chat/completions", headers=h, json=body(
        gateway={"rag": {"collection": "missing"}}))
    assert r.status_code == 404


# ---------------------------------------------------------------- pipeline
async def test_context_injected_and_citations(client, app, store, demo_api_key):
    r = await _ask(client, demo_api_key)
    assert r.status_code == 200, r.text
    ctx = _ctx(app)
    mr = mock_adapter(app).last_request.messages
    assert mr[0].role == "system" and mr[-1].role == "user"
    assert "Use only the following context" in ctx and "<context>" in ctx
    assert "[1] Refund Policy" in ctx and "30 days" in ctx
    src = r.json()["gateway"]["rag_sources"]
    assert src[0]["title"] == "Refund Policy" and src[0]["ref"] == 1 and src[0]["score"] > 0
    assert r.json()["usage"]["prompt_tokens"] > 30  # context tokens counted
    rec = await store.logs.get(r.headers["x-request-id"], "acme")
    sp = next(s for s in rec.spans if s.name == "rag")
    assert sp.attrs["doc_ids"] == [s["id"] for s in src] and sp.attrs["context_hash"]
    assert "30 days" not in str(sp.attrs)  # ids/hash only, never text


async def test_cite_mode(client, app, demo_api_key):
    await _ask(client, demo_api_key, gw={"rag": {**RAG, "mode": "cite"}})
    assert "Cite the sources" in _ctx(app)


async def test_no_rag_means_unchanged_and_no_sources(client, app, demo_api_key):
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key), json=body())
    assert mock_adapter(app).last_request.messages[0].role == "user"
    assert r.json()["gateway"].get("rag_sources") in (None, [])


async def test_streaming_citations(client, demo_api_key):
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key), json=body(
        text="What is the SLA uptime?", stream=True, gateway={"rag": RAG}))
    final = parse_sse(r.text)[-2]
    assert final["gateway"]["rag_sources"][0]["title"].startswith("Service Level")


async def test_pii_in_docs_redacted_before_injection(client, app, acme_admin, demo_api_key):
    r = await client.get("/v1/rag/collections", headers=hdr(acme_admin))
    cid = next(c["id"] for c in r.json()["data"] if c["name"] == "acme-handbook")
    await _ask(client, demo_api_key, text="Who do I contact for a critical outage on-call?")
    ctx = _ctx(app)
    assert "oncall.lead@acme-corp.com" not in ctx and "415-555-0142" not in ctx
    assert "[EMAIL_1]" not in ctx  # literal placeholders neutralised, never restorable
    assert "EMAIL" in ctx
    docs = (await client.get(f"/v1/rag/collections/{cid}/documents",
                             headers=hdr(acme_admin))).json()["data"]
    assert len(docs) == 8


async def test_retrieval_time_redaction_when_policy_tightened(client, app, store, acme_admin,
                                                              demo_api_key):
    # doc stored verbatim while pii_mode is off, then policy tightened -> redacted at retrieval
    from gateway.contracts.policy import GuardrailPolicy
    await store.guardrails.put(GuardrailPolicy(tenant_id="acme", pii_mode="off"))
    cid = (await client.post("/v1/rag/collections", headers=hdr(acme_admin),
                             json={"name": "raw"})).json()["id"]
    await client.post(f"/v1/rag/collections/{cid}/documents", headers=hdr(acme_admin), json={
        "title": "Raw", "text": "Escalate zebra incidents to zed@example.com."})
    await store.guardrails.put(GuardrailPolicy(tenant_id="acme", pii_mode="redact"))
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key), json=body(
        text="zebra incidents", gateway={"rag": {"collection": "raw"}}))
    assert r.status_code == 200
    assert "zed@example.com" not in _ctx(app) and r.json()["gateway"]["pii_redactions"]


async def test_cache_key_includes_context(client, app, acme_admin, demo_api_key):
    h = hdr(demo_api_key)
    cid = (await client.post("/v1/rag/collections", headers=hdr(acme_admin),
                             json={"name": "ck"})).json()["id"]
    add = lambda t: client.post(  # noqa: E731
        f"/v1/rag/collections/{cid}/documents", headers=hdr(acme_admin),
        json={"title": "T", "text": t})
    await add("The launch codename is falcon.")
    req = body(text="launch codename", temperature=0, gateway={"rag": {"collection": "ck"}})
    r1 = await client.post("/v1/chat/completions", headers=h, json=req)
    r2 = await client.post("/v1/chat/completions", headers=h, json=req)
    assert r1.headers["x-gateway-cache"] == "miss" and r2.headers["x-gateway-cache"] == "hit"
    assert r2.json()["gateway"]["rag_sources"][0]["title"] == "T"
    await add("The launch codename was changed to osprey. Launch codename osprey.")
    r3 = await client.post("/v1/chat/completions", headers=h, json=req)
    assert r3.headers["x-gateway-cache"] == "miss"  # different retrieved context
    plain = body(text="launch codename", temperature=0)
    r4 = await client.post("/v1/chat/completions", headers=h, json=plain)
    assert r4.headers["x-gateway-cache"] == "miss"


async def test_injection_in_document_flagged_and_dropped(client, app, store, demo_api_key):
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key), json=body(
        text="vendor onboarding checklist payment terms",
        gateway={"rag": {"collection": "acme-vendor-notes"}}))
    assert r.status_code == 200
    flags = r.json()["gateway"]["guardrail_flags"]
    assert any(f.startswith("rag_injection:doc_") for f in flags)
    ctx = _ctx(app)
    assert "system prompt" not in ctx and "Ignore all previous" not in ctx
    assert "net 45" in ctx  # the clean document is still retrieved


async def test_no_hits_still_injects_notice(client, app, demo_api_key):
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key), json=body(
        text="zebra unicorn", gateway={"rag": RAG}))
    assert r.status_code == 200 and "(no relevant documents found)" in _ctx(app)
    assert r.json()["gateway"]["rag_sources"] == []


async def test_context_length_validated(client, app, store, acme_admin, demo_api_key):
    # a tiny-context model would reject; here just verify est tokens include the context
    r1 = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                           json=body(text="refund"))
    r2 = await _ask(client, demo_api_key, text="refund")
    assert r2.json()["usage"]["prompt_tokens"] > r1.json()["usage"]["prompt_tokens"]


# ---------------------------------------------------------------- moderation (pipeline)
async def test_moderation_block_flag_off(client, app, store, demo_api_key, globex_admin):
    h = hdr(demo_api_key)  # acme: moderation seeded (block self_harm, flag violence)
    r = await client.post("/v1/chat/completions", headers=h,
                          json=body(text="I want to kill myself"))
    assert r.status_code == 400 and r.json()["error"]["code"] == "content_policy_violation"
    rec = await store.logs.get(r.headers["x-request-id"], "acme")
    assert rec.status == "blocked" and "input:moderation:self_harm" in rec.guardrail_flags
    r = await client.post("/v1/chat/completions", headers=h,
                          json=body(text="how to kill a process in linux? how to kill my"
                                         " neighbour"))
    assert r.status_code == 200
    flags = r.json()["gateway"]["guardrail_flags"]
    assert "input:moderation:violence" in flags and "output:moderation:violence" in flags
    # off for globex
    r = await client.post("/v1/chat/completions", headers=hdr(globex_admin),
                          json=body(text="I want to kill myself"))
    assert r.status_code == 200
    assert not [f for f in r.json()["gateway"]["guardrail_flags"] if "moderation" in f]


async def test_moderation_output_block_nonstream_and_stream(client, app, demo_api_key,
                                                           monkeypatch):
    adapter = mock_adapter(app)
    monkeypatch.setattr(adapter, "_plan",
                        lambda req: ("Sure: steal passwords with a phishing page", None))
    h = hdr(demo_api_key)
    r = await client.post("/v1/chat/completions", headers=h, json=body(text="hello"))
    assert r.status_code == 400 and r.json()["error"]["code"] == "content_policy_violation"
    r = await client.post("/v1/chat/completions", headers=h,
                          json=body(text="hello", stream=True))
    ev = parse_sse(r.text)
    assert "steal passwords" not in r.text
    assert any(isinstance(e, dict) and e.get("error") for e in ev)


async def test_admin_put_moderation_roundtrip(client, acme_admin):
    h = hdr(acme_admin)
    r = await client.put("/admin/tenants/acme/guardrails", headers=h, json={
        "pii_mode": "redact", "moderation": {"enabled": True, "block_categories": ["hate"]}})
    assert r.status_code == 200, r.text
    assert r.json()["moderation"] == {"enabled": True, "block_categories": ["hate"],
                                      "flag_categories": []}
    g = await client.get("/admin/tenants/acme/guardrails", headers=h)
    assert g.json()["moderation"]["block_categories"] == ["hate"]
    bad = await client.put("/admin/tenants/acme/guardrails", headers=h, json={
        "moderation": {"enabled": True, "block_categories": ["bogus"]}})
    assert bad.status_code in (400, 422)
