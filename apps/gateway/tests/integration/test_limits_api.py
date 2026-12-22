"""F5 limits: admin API, permissions and end-to-end enforcement through the pipeline."""
from __future__ import annotations

import asyncio

from gateway.storage.seed import DEMO_KEY_ID

pytest_plugins = ["tests.integration.test_admin_support"]


def code(r):
    return r.json()["error"]["code"]


def chat(i="hi", **extra):
    return {"model": "mock-echo", "messages": [{"role": "user", "content": f"{i}"}], **extra}


# ------------------------------------------------------------------ admin API
async def test_seeded_policies_and_effective(ac, admin_h):
    r = await ac.get("/admin/limits/policies?tenant_id=acme", headers=admin_h)
    ids = {p["id"] for p in r.json()["items"]}
    assert {"lim_acme_tenant", "lim_acme_crm"} <= ids
    r = await ac.get("/admin/limits/effective?tenant_id=acme&application_id=salesforce-crm"
                     f"&api_key_id={DEMO_KEY_ID}", headers=admin_h)
    eff = r.json()
    assert eff["scopes"]["app"]["calls_per_minute"] == 60
    assert eff["scopes"]["tenant"]["calls_per_day"] == 20000
    assert eff["flat"]["max_calls_per_run"] == 12
    assert eff["flat"]["max_tool_iterations_per_run"] == 6
    assert eff["scopes"]["app"]["max_concurrent"] == 8
    assert eff["scopes"]["key"]["max_concurrent"] == 100  # global default


async def test_policy_crud_and_audit(ac, acme_admin_h, store):
    body = {"scope": "app", "scope_id": "salesforce-crm", "name": "extra",
            "calls_per_hour": 100, "max_calls_per_run": 5}
    r = await ac.post("/admin/limits/policies", json=body, headers=acme_admin_h)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    assert r.json()["tenant_id"] == "acme" and r.json()["locked"] is False
    r = await ac.put(f"/admin/limits/policies/{pid}", headers=acme_admin_h,
                     json={**body, "calls_per_hour": 50})
    assert r.json()["calls_per_hour"] == 50
    eff = (await ac.get("/admin/limits/effective?application_id=salesforce-crm",
                        headers=acme_admin_h)).json()
    assert eff["flat"]["max_calls_per_run"] == 5  # min of 12 and 5
    assert (await ac.get(f"/admin/limits/policies/{pid}", headers=acme_admin_h)
            ).status_code == 200
    assert (await ac.delete(f"/admin/limits/policies/{pid}", headers=acme_admin_h)
            ).status_code == 200
    assert (await ac.delete(f"/admin/limits/policies/{pid}", headers=acme_admin_h)
            ).status_code == 404
    actions = [a.action for a in (await store.audit.list("acme", limit=200))[0]]
    assert {"limits:create", "limits:update", "limits:delete"} <= set(actions)


async def test_policy_validation(ac, acme_admin_h):
    h = acme_admin_h
    assert (await ac.post("/admin/limits/policies", headers=h,
                          json={"scope": "app", "scope_id": "nope"})).status_code == 404
    assert (await ac.post("/admin/limits/policies", headers=h,
                          json={"scope": "app"})).status_code == 400
    assert (await ac.post("/admin/limits/policies", headers=h,
                          json={"scope": "key", "scope_id": "nokey"})).status_code == 404
    assert (await ac.post("/admin/limits/policies", headers=h,
                          json={"calls_per_minute": 0})).status_code == 400
    r = await ac.post("/admin/limits/policies", headers=h, json={"scope": "key",
                      "scope_id": DEMO_KEY_ID, "max_concurrent": 2})
    assert r.status_code == 201


async def test_permissions(ac, viewer_h, app_role_h, acme_admin_h, admin_h):
    assert (await ac.get("/admin/limits/policies", headers=viewer_h)).status_code == 200
    assert (await ac.get("/admin/limits/status", headers=viewer_h)).status_code == 200
    assert (await ac.post("/admin/limits/policies", json={}, headers=viewer_h)
            ).status_code == 403
    assert (await ac.post("/admin/limits/pause", headers=viewer_h,
                          json={"kind": "tenant"})).status_code == 403
    assert (await ac.get("/admin/limits/policies", headers=app_role_h)).status_code == 403
    assert (await ac.get("/admin/limits/policies", headers=acme_admin_h)).status_code == 200
    assert (await ac.get("/admin/limits/policies", headers=admin_h)).status_code == 200


async def test_tenant_scoping_and_locked_rows(ac, acme_admin_h, globex_admin_h, admin_h):
    r = await ac.get("/admin/limits/policies?tenant_id=globex", headers=acme_admin_h)
    assert r.status_code == 403 and code(r) == "tenant_access_denied"
    r = await ac.get("/admin/limits/policies/lim_globex_tenant", headers=acme_admin_h)
    assert r.status_code == 404
    locked = "lim_platform_globex_locked"
    r = await ac.put(f"/admin/limits/policies/{locked}", headers=globex_admin_h,
                     json={"scope": "tenant", "spend_per_month_usd": 99999})
    assert r.status_code == 403
    assert (await ac.delete(f"/admin/limits/policies/{locked}", headers=globex_admin_h)
            ).status_code == 403
    r = await ac.post("/admin/limits/policies", headers=globex_admin_h,
                      json={"scope": "tenant", "locked": True, "calls_per_minute": 5})
    assert r.status_code == 403
    # tenant admin cannot loosen: min() keeps the platform floor
    r = await ac.post("/admin/limits/policies", headers=globex_admin_h,
                      json={"scope": "tenant", "spend_per_month_usd": 99999})
    assert r.status_code == 201
    eff = (await ac.get("/admin/limits/effective", headers=globex_admin_h)).json()
    assert eff["scopes"]["tenant"]["spend_per_month_usd"] == 400.0
    assert locked in eff["locked_sources"]
    # platform admin may edit and lock
    r = await ac.put(f"/admin/limits/policies/{locked}", headers=admin_h,
                     json={"scope": "tenant", "spend_per_month_usd": 450, "locked": True})
    assert r.status_code == 200 and r.json()["locked"] is True


async def test_pause_endpoints_and_status(ac, admin_h, acme_admin_h, app_role_h):
    assert (await ac.post("/admin/limits/pause", headers=acme_admin_h,
                          json={"kind": "global"})).status_code == 403
    assert (await ac.post("/admin/limits/pause", headers=acme_admin_h,
                          json={"kind": "model", "target": "fast"})).status_code == 403
    r = await ac.post("/admin/limits/pause", headers=acme_admin_h,
                      json={"kind": "app", "target": "salesforce-crm", "reason": "bug"})
    assert r.status_code == 201 and r.json()["id"] == "app:acme/salesforce-crm"
    r = await ac.post("/v1/chat/completions", json=chat(), headers=app_role_h)
    assert r.status_code == 503 and code(r) == "service_paused"
    assert "bug" in r.json()["error"]["message"]
    assert r.json()["error"]["details"]["kind"] == "app"
    st = (await ac.get("/admin/limits/status", headers=acme_admin_h)).json()
    assert [p["id"] for p in st["pauses"]] == ["app:acme/salesforce-crm"]
    r = await ac.post("/admin/limits/resume", headers=acme_admin_h,
                      json={"kind": "app", "target": "salesforce-crm"})
    assert r.status_code == 200
    assert (await ac.post("/v1/chat/completions", json=chat(), headers=app_role_h)
            ).status_code == 200
    assert (await ac.post("/admin/limits/resume", headers=acme_admin_h,
                          json={"kind": "app", "target": "salesforce-crm"})).status_code == 404


async def test_global_pause_is_platform_locked(ac, admin_h, acme_admin_h, app_role_h):
    r = await ac.post("/admin/limits/pause", headers=admin_h,
                      json={"kind": "global", "reason": "emergency stop"})
    assert r.status_code == 201 and r.json()["locked"] is True
    r = await ac.post("/v1/chat/completions", json=chat(), headers=app_role_h)
    assert r.status_code == 503 and r.headers["Retry-After"]
    assert (await ac.get("/admin/limits/pauses", headers=acme_admin_h)).json()[0]["id"] == \
        "global:*"
    assert (await ac.post("/admin/limits/resume", headers=acme_admin_h,
                          json={"kind": "global"})).status_code == 403
    assert (await ac.post("/admin/limits/resume", headers=admin_h,
                          json={"kind": "global"})).status_code == 200
    assert (await ac.post("/v1/chat/completions", json=chat(), headers=app_role_h)
            ).status_code == 200


async def test_tenant_pause_by_platform_admin_other_tenant_unaffected(
        ac, admin_h, app_role_h, store, settings):
    r = await ac.post("/admin/limits/pause", headers=admin_h,
                      json={"kind": "tenant", "target": "globex"})
    assert r.status_code == 201
    assert (await ac.post("/v1/chat/completions", json=chat(), headers=app_role_h)
            ).status_code == 200


# ------------------------------------------------------------------ end-to-end
async def test_headers_and_usage_meters(ac, app_role_h, acme_admin_h):
    r = await ac.post("/v1/chat/completions", json=chat("a"), headers=app_role_h)
    assert r.status_code == 200
    assert r.headers["X-Limit-Calls-App-Remaining"] == "59"
    assert "X-Limit-Calls-App-Reset" in r.headers
    assert "X-Limit-Calls-Tenant-Remaining" in r.headers
    assert "X-Limit-Tokens-App-Remaining" in r.headers
    assert "X-Limit-Spend-App-Remaining" in r.headers
    assert r.headers["X-Limit-Concurrency-Key-Remaining"]
    u = (await ac.get(f"/admin/limits/usage?application_id=salesforce-crm&api_key_id="
                      f"{DEMO_KEY_ID}", headers=acme_admin_h)).json()
    m = {(x["control"], x["scope"], x["window"]): x for x in u["meters"]}
    assert m[("calls", "app", "minute")]["used"] == 1
    assert m[("calls", "app", "minute")]["limit"] == 60
    assert m[("tokens", "app", "minute")]["used"] > 0  # true-up applied
    assert m[("concurrency", "app", "inflight")]["used"] == 0  # released


async def test_run_breaker_e2e_and_reset(ac, app_role_h, acme_admin_h):
    h = {**app_role_h, "X-Gateway-Run-Id": "agent-run-7"}
    for i in range(12):
        r = await ac.post("/v1/chat/completions", json=chat(f"step {i}"), headers=h)
        assert r.status_code == 200, (i, r.text)
    assert r.headers["X-Limit-Run-Calls-Remaining"] == "0"
    r = await ac.post("/v1/chat/completions", json=chat("step 13"), headers=h)
    assert r.status_code == 429 and code(r) == "run_limit_exceeded"
    d = r.json()["error"]["details"]
    assert d["limit"] == "max_calls_per_run" and d["max"] == 12 and d["run_tripped_until"]
    assert r.headers["Retry-After"] and r.headers["X-Limit-Run-Tripped-Until"]
    # body field works the same; a different run is unaffected
    r = await ac.post("/v1/chat/completions", headers=app_role_h,
                      json=chat("x", gateway={"run_id": "other-run"}))
    assert r.status_code == 200
    s = (await ac.get("/v1/runs/agent-run-7", headers=app_role_h)).json()
    assert s["tripped"] and s["calls"] == 13 and s["limits"]["max_calls_per_run"] == 12
    assert (await ac.get("/v1/runs/nope", headers=app_role_h)).status_code == 404
    tr = (await ac.get("/admin/limits/runs/tripped", headers=acme_admin_h)).json()
    assert [t["subject"] for t in tr] == ["agent-run-7"]
    st = (await ac.get("/admin/limits/status", headers=acme_admin_h)).json()
    assert len(st["tripped_runs"]) == 1
    assert (await ac.post("/admin/limits/runs/agent-run-7/reset", headers=acme_admin_h)
            ).status_code == 200
    r = await ac.post("/v1/chat/completions", json=chat("again"), headers=h)
    assert r.status_code == 200
    assert (await ac.post("/admin/limits/runs/ghost/reset", headers=acme_admin_h)
            ).status_code == 404


async def test_tool_iteration_breaker_e2e(ac, app_role_h):
    msgs = [{"role": "user", "content": "go"}]
    for i in range(7):
        msgs.append({"role": "assistant", "content": None, "tool_calls": [{
            "id": f"c{i}", "type": "function",
            "function": {"name": "lookup", "arguments": f'{{"i": {i}}}'}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "r"})
    r = await ac.post("/v1/chat/completions", headers=app_role_h,
                      json={"model": "mock-echo", "messages": msgs,
                            "gateway": {"run_id": "tools-run"}})
    assert r.status_code == 429 and code(r) == "run_limit_exceeded"
    assert r.json()["error"]["details"]["limit"] == "max_tool_iterations_per_run"


async def test_loop_guard_e2e(ac, app_role_h):
    for _ in range(5):
        assert (await ac.post("/v1/chat/completions", json=chat("same"), headers=app_role_h)
                ).status_code == 200
    r = await ac.post("/v1/chat/completions", json=chat("same"), headers=app_role_h)
    assert r.status_code == 429 and code(r) == "loop_detected"
    assert "Identical request" in r.json()["error"]["message"]
    assert (await ac.post("/v1/chat/completions", json=chat("other"), headers=app_role_h)
            ).status_code == 200


async def test_call_quota_e2e(ac, app_role_h, acme_admin_h):
    await ac.post("/admin/limits/policies", headers=acme_admin_h, json={
        "scope": "app", "scope_id": "salesforce-crm", "calls_per_minute": 3})
    for i in range(3):
        assert (await ac.post("/v1/chat/completions", json=chat(f"q{i}"), headers=app_role_h)
                ).status_code == 200
    r = await ac.post("/v1/chat/completions", json=chat("q9"), headers=app_role_h)
    assert r.status_code == 429 and code(r) == "call_quota_exceeded"
    assert int(r.headers["Retry-After"]) >= 1 and r.headers["X-Limit-Scope"] == "app"


async def test_request_too_large_e2e(ac, app_role_h):
    r = await ac.post("/v1/chat/completions", headers=app_role_h,
                      json=chat("x", max_tokens=100000))
    assert r.status_code == 400 and code(r) == "request_too_large"


async def test_concurrency_e2e(ac, app, app_role_h):
    from gateway.limits import get_enforcer
    enf = get_enforcer(app.state)
    key = "lim:lease:app:acme/salesforce-crm:"
    for i in range(8):  # occupy all 8 slots, as 8 in-flight requests would
        await enf.kv.set_nx(f"{key}{i}", f"inflight{i}", ttl_s=60)
    r = await ac.post("/v1/chat/completions", json=chat(), headers=app_role_h)
    assert r.status_code == 429 and code(r) == "concurrency_limit_exceeded"
    assert r.headers["Retry-After"] == "1"
    await enf.kv.delete(f"{key}3")
    assert (await ac.post("/v1/chat/completions", json=chat("z"), headers=app_role_h)
            ).status_code == 200


async def test_parallel_requests_release_leases(ac, app_role_h, acme_admin_h):
    rs = await asyncio.gather(*[ac.post("/v1/chat/completions", json=chat(f"p{i}"),
                                        headers=app_role_h) for i in range(6)])
    assert all(r.status_code in (200, 429) for r in rs)
    u = (await ac.get("/admin/limits/usage?application_id=salesforce-crm",
                      headers=acme_admin_h)).json()
    inflight = [m for m in u["meters"] if m["control"] == "concurrency"][0]
    assert inflight["used"] == 0


async def test_streaming_limits_and_release(ac, app_role_h, acme_admin_h):
    async with ac.stream("POST", "/v1/chat/completions", headers=app_role_h,
                         json=chat("stream me", stream=True)) as r:
        assert r.status_code == 200 and "X-Limit-Calls-App-Remaining" in r.headers
        await r.aread()
    u = (await ac.get("/admin/limits/usage?application_id=salesforce-crm",
                      headers=acme_admin_h)).json()
    assert [m for m in u["meters"] if m["control"] == "concurrency"][0]["used"] == 0
    h = {**app_role_h}
    await ac.post("/admin/limits/pause", headers=acme_admin_h,
                  json={"kind": "tenant", "target": "acme"})
    r = await ac.post("/v1/chat/completions", headers=h, json=chat("s", stream=True))
    assert r.status_code == 503 and code(r) == "service_paused"  # JSON, not an SSE body


async def test_consumer_breaker_e2e(ac, app_role_h, acme_admin_h):
    for i in range(15):  # unknown model => rejected requests count as bad
        r = await ac.post("/v1/chat/completions", headers=app_role_h,
                          json={"model": "no-such-model", "messages": [
                              {"role": "user", "content": f"u{i}"}]})
        assert r.status_code == 404
    r = await ac.post("/v1/chat/completions", json=chat("legit"), headers=app_role_h)
    assert r.status_code == 429 and code(r) == "consumer_circuit_open"
    assert r.headers["Retry-After"]
    tr = (await ac.get("/admin/limits/consumers/tripped", headers=acme_admin_h)).json()
    assert len(tr) == 1 and tr[0]["kind"] == "consumer"
    assert (await ac.post("/admin/limits/consumers/reset", headers=acme_admin_h, json={
        "application_id": "salesforce-crm", "api_key_id": DEMO_KEY_ID})).status_code == 200
    assert (await ac.post("/v1/chat/completions", json=chat("legit"), headers=app_role_h)
            ).status_code == 200


async def test_bulk_caps_e2e(ac, admin_h, store, settings):
    from gateway.storage.seed import create_api_key
    _, raw = await create_api_key(store, settings, tenant_id="globex",
                                  application_id="support-bot", name="g", roles=["app"])
    h = {"X-API-Key": raw}
    r = await ac.post("/v1/embeddings", headers=h,
                      json={"model": "mock-echo", "input": ["a"] * 11})
    assert r.status_code == 400 and code(r) == "bulk_limit_exceeded"
    reqs = [{"custom_id": f"c{i}", "body": chat(f"b{i}")} for i in range(11)]
    r = await ac.post("/v1/batch/chat", headers=h, json={"requests": reqs})
    assert r.status_code == 400 and code(r) == "bulk_limit_exceeded", r.text
