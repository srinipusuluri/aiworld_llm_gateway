from __future__ import annotations

from collections import Counter

from gateway.storage.seed import create_api_key
from tests.integration.chat_helpers import body, hdr

pytest_plugins = ["tests.integration.test_admin_support"]


async def test_admin_route_roundtrip_new_strategies(ac, admin_h):
    r = await ac.get("/admin/routes/ab-test", headers=admin_h)
    assert r.status_code == 200
    j = r.json()
    assert j["strategy"] == "weighted" and j["weights"] == {"mock-echo": 70, "mock-echo-b": 30}
    j = (await ac.get("/admin/routes/canary-release", headers=admin_h)).json()
    assert j["strategy"] == "canary" and j["canary_percent"] == 10
    assert (await ac.get("/admin/routes/fastest", headers=admin_h)).json()["strategy"] == "latency"
    r = await ac.put("/admin/routes/new-ab", headers=admin_h, json={
        "alias": "new-ab", "strategy": "weighted", "targets": ["mock-echo", "mock-echo-b"],
        "weights": {"mock-echo": 1, "mock-echo-b": 3}})
    assert r.status_code == 200
    assert (await ac.get("/admin/routes/new-ab", headers=admin_h)).json()["weights"] == {
        "mock-echo": 1, "mock-echo-b": 3}
    r = await ac.put("/admin/routes/rr1", headers=admin_h, json={
        "alias": "rr1", "strategy": "round_robin", "targets": ["mock-echo", "mock-echo-b"]})
    assert r.status_code == 200 and r.json()["weights"] is None


async def test_admin_route_validation(ac, admin_h):
    def put(alias, **kw):
        return ac.put(f"/admin/routes/{alias}", headers=admin_h,
                      json={"alias": alias, "targets": ["mock-echo", "mock-echo-b"], **kw})
    assert (await put("v1", strategy="weighted")).status_code == 400
    assert (await put("v2", strategy="weighted", weights={"zzz": 1})).status_code == 400
    assert (await put("v3", strategy="weighted", weights={"mock-echo": -1})).status_code == 400
    assert (await put("v4", strategy="weighted", weights={"mock-echo": 0})).status_code == 400
    assert (await put("v5", strategy="canary")).status_code == 400
    assert (await put("v6", strategy="canary", canary_percent=150)).status_code == 400
    assert (await put("v7", strategy="priority", canary_percent=5)).status_code == 400
    assert (await put("v8", strategy="priority", weights={"mock-echo": 1})).status_code == 400
    assert (await put("v9", strategy="bogus")).status_code == 400


async def test_chat_through_ab_test_logs_arm(ac, admin_h, store, settings):
    _, raw = await create_api_key(store, settings, tenant_id="globex",
                                  application_id="support-bot", name="t")
    arms = Counter()
    last_id = None
    for i in range(20):
        r = await ac.post("/v1/chat/completions", headers=hdr(raw),
                          json=body("ab-test", f"hi {i}"))
        assert r.status_code == 200
        last_id = r.headers["x-request-id"]
    d = (await ac.get(f"/admin/logs/{last_id}", headers=admin_h)).json()
    arm = d["attempts"][0]["arm"]
    assert arm in ("weighted:mock-echo", "weighted:mock-echo-b")
    assert any(s["name"] == "route" for s in d["spans"])
    for _ in range(20):
        r = await ac.post("/v1/chat/completions", headers=hdr(raw), json=body("canary-release"))
        assert r.status_code == 200
        arms[r.headers["x-request-id"]] = 1
    assert len(arms) == 20
