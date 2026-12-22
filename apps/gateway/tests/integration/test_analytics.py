"""G5: reconciliation (UC64), showback (UC65), trends/forecast (UC66), metrics (UC67),
alert rules + cron (UC68). Real SqlStore rows, mock transport for the alert sink."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from gateway.contracts.admin import RequestLogDetail
from gateway.tools import ssrf

pytest_plugins = ["tests.integration.test_admin_support"]

NOW = datetime(2026, 3, 15, 12, 0, tzinfo=UTC)


async def add_log(store, i, *, ts, tenant="acme", app="salesforce-crm", user="u1",
                  provider="openai", pm="gpt-4o", cost=0.01, tin=100, tout=50, status="success",
                  code=None, latency=200, cache=False):
    await store.logs.insert(RequestLogDetail(
        request_id=f"t-{i}", created_at=ts, tenant_id=tenant, application_id=app, user_id=user,
        api_key_id="k1", model_alias="fast", provider=provider, provider_model=pm,
        status=status, http_status=200 if status == "success" else 429, error_code=code,
        input_tokens=tin, output_tokens=tout, cost_usd=cost, latency_ms=latency,
        cache_hit=cache))


@pytest.fixture
async def usage(store):
    """15 days of one request/day at rising cost (day k costs 1.0 + 0.1*k), then Mar 15 partial."""
    for k in range(14):
        d = NOW - timedelta(days=14 - k)
        await add_log(store, f"d{k}", ts=d.replace(hour=9), cost=1.0 + 0.1 * k)
    await add_log(store, "o1", ts=NOW.replace(hour=8), tenant="globex", app="support-bot",
                  provider="anthropic", pm="sonnet", cost=2.0)
    await add_log(store, "e1", ts=NOW.replace(hour=9), status="error", code="provider_error",
                  cost=0, latency=900)


# ---------------------------------------------------------------- UC64 reconciliation
async def test_reconcile_json_variance_and_unmatched(ac, admin_h, store, usage):
    day = (NOW - timedelta(days=14)).strftime("%Y-%m-%d")  # k=0 -> cost 1.0
    day1 = (NOW - timedelta(days=13)).strftime("%Y-%m-%d")  # k=1 -> cost 1.1
    body = {"provider": "openai", "tolerance_pct": 2, "lines": [
        {"date": day, "model": "gpt-4o", "input_tokens": 100, "output_tokens": 50, "cost_usd": 1.0},
        {"date": day1, "model": "gpt-4o", "input_tokens": 100, "output_tokens": 50,
         "cost_usd": 1.5},
        {"date": day1, "model": "gpt-9", "tokens": 10, "cost_usd": 0.5}]}
    r = await ac.post("/admin/billing/reconciliations", json=body, headers=admin_h)
    assert r.status_code == 201, r.text
    j = r.json()
    by = {(x["date"], x["model"]): x for x in j["lines"]}
    assert by[(day, "gpt-4o")]["status"] == "match"
    v = by[(day1, "gpt-4o")]
    assert v["status"] == "variance" and v["cost_variance_usd"] == pytest.approx(-0.4)
    assert v["cost_variance_pct"] == pytest.approx(-26.6667, abs=1e-3)
    assert by[(day1, "gpt-9")]["status"] == "missing_in_gateway"
    assert j["counts"]["match"] == 1 and j["counts"]["variance"] == 1
    # gateway rows inside the invoice window that the invoice lacks (days 2..13 + today excluded)
    assert j["counts"]["missing_in_invoice"] == 0  # window is only day..day1
    assert j["totals"]["invoice_cost_usd"] == pytest.approx(3.0)
    assert j["totals"]["gateway_cost_usd"] == pytest.approx(2.1)
    assert j["totals"]["within_tolerance"] is False
    got = await ac.get(f"/admin/billing/reconciliations/{j['id']}", headers=admin_h)
    assert got.status_code == 200 and len(got.json()["lines"]) == 3
    lst = await ac.get("/admin/billing/reconciliations", headers=admin_h)
    assert any(x["id"] == j["id"] for x in lst.json()["items"])


async def test_reconcile_csv_and_missing_in_invoice(ac, admin_h, usage):
    d0 = (NOW - timedelta(days=14)).strftime("%Y-%m-%d")
    d3 = (NOW - timedelta(days=11)).strftime("%Y-%m-%d")
    csv_text = ("date,provider,model,input_tokens,output_tokens,cost\n"
                f"{d0},openai,gpt-4o,100,50,1.00\n{d3},openai,gpt-4o,100,50,1.30\n")
    r = await ac.post("/admin/billing/reconciliations?tolerance_pct=5", content=csv_text,
                      headers={**admin_h, "content-type": "text/csv"})
    assert r.status_code == 201, r.text
    j = r.json()
    assert j["source"] == "csv" and j["tolerance_pct"] == 5.0
    # gateway has spend on days between that the invoice does not list
    assert j["counts"]["missing_in_invoice"] == 2
    assert all(x["status"] in ("match", "missing_in_invoice") for x in j["lines"])


@pytest.mark.parametrize("body", [
    {"lines": []}, {"lines": [{"date": "nope", "provider": "p", "model": "m"}]},
    {"lines": [{"date": "2026-01-01", "provider": "p", "model": "m", "cost_usd": "nan"}]},
    {"lines": [{"date": "2026-01-01", "provider": "p", "model": "m", "cost_usd": -1}]},
    {"lines": [{"date": "2026-01-01", "model": "m", "cost_usd": 1}]},
    {"tolerance_pct": 500, "lines": [{"date": "2026-01-01", "provider": "p", "model": "m"}]},
    ["x"]])
async def test_reconcile_validation(ac, admin_h, body):
    r = await ac.post("/admin/billing/reconciliations", json=body, headers=admin_h)
    assert r.status_code == 400, r.text


async def test_reconcile_platform_only(ac, acme_admin_h, viewer_h):
    b = {"lines": [{"date": "2026-01-01", "provider": "p", "model": "m", "cost_usd": 1}]}
    for h in (acme_admin_h, viewer_h):
        assert (await ac.post("/admin/billing/reconciliations", json=b,
                              headers=h)).status_code == 403
        assert (await ac.get("/admin/billing/reconciliations", headers=h)).status_code == 403
    assert (await ac.post("/admin/billing/reconciliations", json=b)).status_code == 401


# ---------------------------------------------------------------- UC65 showback
async def test_showback_groups_markup_and_tenant_scope(ac, admin_h, acme_admin_h, usage):
    q = "period=2026-03&group_by=application&markup_pct=20"
    r = await ac.get(f"/admin/billing/showback?{q}", headers=admin_h)
    assert r.status_code == 200, r.text
    j = r.json()
    rows = {x["key"]: x for x in j["rows"]}
    assert set(rows) == {"acme/salesforce-crm", "globex/support-bot"}
    assert rows["globex/support-bot"]["cost_usd"] == pytest.approx(2.0)
    assert rows["globex/support-bot"]["charge_usd"] == pytest.approx(2.4)
    assert j["totals"]["charge_usd"] == pytest.approx(j["totals"]["cost_usd"] * 1.2, abs=1e-5)
    assert sum(x["share_pct"] for x in j["rows"]) == pytest.approx(100, abs=0.05)
    # tenant admin sees only own tenant; cross-tenant request is refused
    mine = (await ac.get(f"/admin/billing/showback?{q}", headers=acme_admin_h)).json()
    assert [x["key"] for x in mine["rows"]] == ["acme/salesforce-crm"]
    other = await ac.get(f"/admin/billing/showback?{q}&tenant_id=globex", headers=acme_admin_h)
    assert other.status_code == 403
    assert (await ac.get("/admin/billing/showback?period=2026-13", headers=admin_h)
            ).status_code == 400
    assert (await ac.get("/admin/billing/showback?group_by=bogus&period=2026-03",
                         headers=admin_h)).status_code == 400


async def test_showback_tags_and_csv_export(ac, admin_h, acme_admin_h, store, usage):
    put = await ac.put("/admin/billing/cost-tags", headers=acme_admin_h, json={
        "application_id": "salesforce-crm", "tag": "=cmd|' /C calc'!A0", "use_case": "crm-assist"})
    assert put.status_code == 200, put.text
    r = await ac.get("/admin/billing/showback?period=2026-03&group_by=use_case",
                     headers=acme_admin_h)
    assert [x["key"] for x in r.json()["rows"]] == ["crm-assist"]
    exp = await ac.get("/admin/billing/showback/export?period=2026-03&group_by=tag&format=csv",
                       headers=acme_admin_h)
    assert exp.status_code == 200 and exp.headers["content-type"].startswith("text/csv")
    assert "attachment" in exp.headers["content-disposition"]
    lines = exp.text.strip().split("\n")
    assert lines[1].startswith("tag,requests,input_tokens")
    assert lines[2].startswith("'=cmd")  # formula injection neutralised
    assert lines[-1].startswith("TOTAL")
    js = await ac.get("/admin/billing/showback/export?period=2026-03&format=json",
                      headers=acme_admin_h)
    assert js.json()["rows"][0]["key"] == "acme/salesforce-crm"
    # tag write needs applications:manage; unknown app 404
    assert (await ac.put("/admin/billing/cost-tags", headers=acme_admin_h, json={
        "application_id": "nope", "tag": "x"})).status_code == 404
    assert (await ac.delete("/admin/billing/cost-tags/salesforce-crm",
                            headers=acme_admin_h)).status_code == 200


async def test_showback_viewer_can_read_not_write(ac, viewer_h):
    assert (await ac.get("/admin/billing/showback?period=2026-03", headers=viewer_h)
            ).status_code == 200
    assert (await ac.put("/admin/billing/cost-tags", headers=viewer_h, json={
        "application_id": "salesforce-crm", "tag": "x"})).status_code == 403


# ---------------------------------------------------------------- UC66 trends
async def test_trends_series_movers_forecast_budget(ac, admin_h, usage):
    r = await ac.get("/admin/billing/trends?as_of=2026-03-15&days=14&tenant_id=acme"
                     "&monthly_budget_usd=100&window_days=3", headers=admin_h)
    assert r.status_code == 200, r.text
    j = r.json()
    assert len(j["series"]) == 14 and j["series"][0]["key"] == "2026-03-02"
    fc = j["forecast"]
    assert fc["status"] == "ok" and fc["estimate"] is True
    assert "simple linear projection" in fc["label"]
    assert fc["low_usd"] <= fc["projected_month_end_usd"] <= fc["high_usd"]
    # linear data 1.0+0.1k (daily): exact fit => zero residual => zero-width band
    assert fc["high_usd"] - fc["low_usd"] == pytest.approx(0, abs=1e-3)
    mtd = fc["spent_month_to_date_usd"]
    assert mtd > 0 and fc["projected_month_end_usd"] > mtd
    top = j["movers"]["by_application"][0]
    assert top["key"] == "salesforce-crm" and top["delta_usd"] > 0
    bb = j["budget_burn"]
    assert bb["budget_usd"] == 100 and bb["spent_usd"] == pytest.approx(mtd)
    assert "estimate" in bb["label"]
    ew = (await ac.get("/admin/billing/trends?as_of=2026-03-15&method=ewma&tenant_id=acme",
                       headers=admin_h)).json()["forecast"]
    assert "EWMA" in ew["label"] and ew["method"] == "ewma"
    wk = (await ac.get("/admin/billing/trends?as_of=2026-03-15&granularity=week&days=14",
                       headers=admin_h)).json()
    assert all("days_covered" in p for p in wk["series"])


async def test_trends_insufficient_data(ac, admin_h, store):
    r = await ac.get("/admin/billing/trends?as_of=2026-03-15&tenant_id=globex", headers=admin_h)
    fc = r.json()["forecast"]
    assert fc["status"] == "insufficient_data" and fc["projected_month_end_usd"] is None
    assert (await ac.get("/admin/billing/trends?as_of=junk", headers=admin_h)
            ).status_code == 400


# ---------------------------------------------------------------- UC67 metrics
async def test_metrics_auth_and_content(ac, admin_h, acme_admin_h, store, usage, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", "m-secret-token")
    assert (await ac.get("/metrics")).status_code == 401
    assert (await ac.get("/metrics", headers={"Authorization": "Bearer wrong"})).status_code == 401
    assert (await ac.get("/metrics", headers=acme_admin_h)).status_code == 403
    r = await ac.get("/metrics", headers={"Authorization": "Bearer m-secret-token"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain; version=0.0.4")
    t = r.text
    assert '# TYPE gateway_request_duration_ms histogram' in t
    assert 'gateway_requests_total{status="success",provider="openai"} 14' in t
    assert 'gateway_requests_total{status="error",provider="openai"} 1' in t
    assert 'gateway_errors_total{code="provider_error"} 1' in t
    assert 'gateway_request_duration_ms_bucket{le="+Inf"} 16' in t
    assert 'gateway_request_duration_ms_bucket{le="250"} 15' in t  # 900ms row excluded
    assert 'gateway_tokens_total{type="input"} 1600' in t
    assert "gateway_circuit_breaker_state{target=" in t
    assert 'gateway_kill_switches_active{kind="global"} 0' in t
    # low cardinality: no tenant/user/key labels
    for bad in ('tenant=', 'user=', 'api_key', 'application='):
        assert bad not in t
    # platform_admin credential also works
    assert (await ac.get("/metrics", headers=admin_h)).status_code == 200


async def test_metrics_disabled_token_unset(ac, monkeypatch):
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    assert (await ac.get("/metrics", headers={"Authorization": "Bearer "})).status_code == 401
    assert (await ac.get("/metrics", headers={"X-Metrics-Token": "x"})).status_code == 401


async def test_metrics_breaker_open_and_kill_switch(ac, admin_h, app, kv):
    await kv.set("cb:openai:gpt-4o:open", str(datetime.now(UTC).timestamp() + 60), ttl_s=60)
    r = await ac.get("/metrics", headers=admin_h)
    assert 'gateway_circuit_breaker_state{target="openai:gpt-4o"} 2' in r.text


# ---------------------------------------------------------------- UC68 alerts
@pytest.fixture
def sink(app, monkeypatch):
    calls: list[httpx.Request] = []

    async def fake_resolve(host):
        return ["93.184.216.34"]

    monkeypatch.setattr(ssrf, "resolve_host", fake_resolve)

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        return httpx.Response(200, json={"ok": True})

    app.state.alerts_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return calls


def rule(**kw):
    return {"name": "r", "type": "error_rate", "threshold": 10, "window_minutes": 60,
            "min_requests": 1, "sink": {"kind": "webhook",
                                        "url": "https://hooks.example.com/T123/SECRETPATH"}, **kw}


async def test_rule_crud_masks_sink_and_audit(ac, acme_admin_h, viewer_h, admin_h):
    r = await ac.post("/admin/alerts/rules", json=rule(), headers=acme_admin_h)
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    assert r.json()["tenant_id"] == "acme"
    assert "SECRETPATH" not in r.text and r.json()["sink"]["url"] == "https://hooks.example.com/…"
    assert (await ac.get(f"/admin/alerts/rules/{rid}", headers=viewer_h)).status_code == 200
    assert (await ac.post("/admin/alerts/rules", json=rule(), headers=viewer_h)
            ).status_code == 403
    up = await ac.put(f"/admin/alerts/rules/{rid}", json=rule(threshold=50), headers=acme_admin_h)
    assert up.json()["threshold"] == 50
    # tenant isolation
    assert (await ac.get(f"/admin/alerts/rules/{rid}", headers={
        **admin_h, "X-Gateway-Tenant": "globex"})).status_code == 404
    assert (await ac.delete(f"/admin/alerts/rules/{rid}", headers=acme_admin_h)
            ).status_code == 200
    assert (await ac.get(f"/admin/alerts/rules/{rid}", headers=acme_admin_h)).status_code == 404


@pytest.mark.parametrize("url", ["http://hooks.example.com/x", "https://127.0.0.1/x",
                                 "https://localhost/x", "https://user:pw@hooks.example.com/x",
                                 "https://10.0.0.5/x", "https://svc.internal/x"])
async def test_rule_rejects_unsafe_sink(ac, acme_admin_h, url):
    r = await ac.post("/admin/alerts/rules", headers=acme_admin_h,
                      json=rule(sink={"kind": "webhook", "url": url}))
    assert r.status_code == 403 and r.json()["error"]["code"] == "ssrf_blocked"


async def test_rule_validation(ac, acme_admin_h):
    assert (await ac.post("/admin/alerts/rules", headers=acme_admin_h,
                          json={"name": "x", "type": "bogus", "threshold": 1})).status_code == 400
    assert (await ac.post("/admin/alerts/rules", headers=acme_admin_h,
                          json={"name": "x", "type": "denials", "threshold": 1,
                                "extra": 1})).status_code == 400


async def test_cron_auth(ac, monkeypatch):
    monkeypatch.delenv("CRON_SECRET", raising=False)
    assert (await ac.get("/cron/alerts")).status_code == 503
    monkeypatch.setenv("CRON_SECRET", "cron-s3cret")
    assert (await ac.get("/cron/alerts")).status_code == 401
    assert (await ac.get("/cron/alerts", headers={"Authorization": "Bearer nope"})
            ).status_code == 401
    ok = await ac.get("/cron/alerts", headers={"Authorization": "Bearer cron-s3cret"})
    assert ok.status_code == 200
    assert (await ac.post("/cron/alerts", headers={"X-Cron-Secret": "cron-s3cret"})
            ).status_code == 200


async def test_cron_fires_cooldown_resolves_and_history(ac, admin_h, acme_admin_h, store, sink,
                                                        monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "cs")
    now = datetime.now(UTC)
    for i in range(4):
        await add_log(store, f"x{i}", ts=now - timedelta(minutes=5), status="error",
                      code="provider_error", cost=0)
    await add_log(store, "ok", ts=now - timedelta(minutes=5))
    rid = (await ac.post("/admin/alerts/rules", json=rule(cooldown_minutes=30),
                         headers=acme_admin_h)).json()["id"]
    h = {"Authorization": "Bearer cs"}
    j = (await ac.get("/cron/alerts", headers=h)).json()
    res = next(x for x in j["results"] if x["rule_id"] == rid)
    assert res["action"] == "firing" and res["value"] == 80.0
    assert res["sink"]["status"] == "sent"
    assert len(sink) == 1
    sent = json.loads(sink[0].content)
    assert sent["state"] == "firing" and sent["value"] == 80.0 and sent["rule_id"] == rid
    # second sweep inside cooldown: suppressed, no new webhook
    j2 = (await ac.post("/cron/alerts", headers=h)).json()
    assert next(x for x in j2["results"] if x["rule_id"] == rid)["action"] == "suppressed_cooldown"
    assert len(sink) == 1
    hist = (await ac.get(f"/admin/alerts/history?rule_id={rid}", headers=acme_admin_h)).json()
    assert [e["state"] for e in hist["items"]] == ["firing"]
    assert hist["items"][0]["sink"]["host"] == "hooks.example.com"
    assert "SECRETPATH" not in json.dumps(hist)
    # condition clears -> resolved event + notification
    await ac.put(f"/admin/alerts/rules/{rid}", json=rule(threshold=95, cooldown_minutes=30),
                 headers=acme_admin_h)
    j3 = (await ac.get("/cron/alerts", headers=h)).json()
    assert next(x for x in j3["results"] if x["rule_id"] == rid)["action"] == "resolved"
    assert json.loads(sink[1].content)["state"] == "resolved"


async def test_slack_sink_shape_and_failure_recorded(ac, acme_admin_h, store, app, monkeypatch):
    async def fake_resolve(host):
        return ["93.184.216.34"]
    monkeypatch.setattr(ssrf, "resolve_host", fake_resolve)
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(500)
    app.state.alerts_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await add_log(store, "z", ts=datetime.now(UTC), status="error", code="provider_error")
    rid = (await ac.post("/admin/alerts/rules", headers=acme_admin_h, json=rule(
        sink={"kind": "slack", "url": "https://hooks.slack.com/services/A/B/C"}))).json()["id"]
    r = await ac.post("/admin/alerts/evaluate", headers=acme_admin_h)
    assert r.status_code == 200
    res = next(x for x in r.json()["results"] if x["rule_id"] == rid)
    assert res["action"] == "firing" and res["sink"] == {
        "status": "error", "host": "hooks.slack.com", "http_status": 500}
    assert "text" in json.loads(seen[0].content)
    assert (await ac.get("/admin/alerts/history", headers=acme_admin_h)).json()["items"]


async def test_send_blocks_private_resolution(ac, acme_admin_h, store, app, monkeypatch):
    async def private(host):
        return ["10.1.2.3"]
    monkeypatch.setattr(ssrf, "resolve_host", private)
    called = []
    app.state.alerts_http = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: called.append(req) or httpx.Response(200)))
    await add_log(store, "p", ts=datetime.now(UTC), status="error", code="provider_error")
    rid = (await ac.post("/admin/alerts/rules", headers=acme_admin_h, json=rule())).json()["id"]
    out = (await ac.post("/admin/alerts/evaluate", headers=acme_admin_h)).json()["results"]
    res = next(x for x in out if x["rule_id"] == rid)
    assert res["sink"]["status"] == "blocked" and not called


async def test_rule_types_latency_denials_breaker_spend(ac, admin_h, acme_admin_h, store, kv,
                                                        sink):
    now = datetime.now(UTC)
    await add_log(store, "l1", ts=now - timedelta(minutes=1), latency=4000, cost=3.0)
    for i in range(3):
        await add_log(store, f"dn{i}", ts=now - timedelta(minutes=1), status="error",
                      code="rate_limit_exceeded", cost=0)
    mk = {"sink": None}
    ids = {}
    for name, body in {
        "lat": dict(type="p95_latency", threshold=1000),
        "den": dict(type="denials", threshold=2),
        "spend": dict(type="spend_pct", threshold=50, budget_usd=5.0, period="day"),
        "nospend": dict(type="spend_pct", threshold=50),
        "ok": dict(type="denials", threshold=100),
    }.items():
        r = await ac.post("/admin/alerts/rules", headers=acme_admin_h,
                          json={"name": name, "min_requests": 1, **body, **mk})
        assert r.status_code == 201, r.text
        ids[name] = r.json()["id"]
    await ac.post("/admin/alerts/rules", headers=admin_h, json={
        "name": "brk", "type": "breaker_open", "threshold": 0, "tenant_id": None})
    await kv.set("cb:openai:gpt-4o:open", str(now.timestamp() + 60), ttl_s=60)
    res = {x["name"]: x for x in (await ac.get("/admin/alerts/rules", headers=admin_h)
                                  and (await _eval_all(ac, admin_h)))}
    assert res["lat"]["action"] == "firing" and res["lat"]["value"] == 4000
    assert res["den"]["action"] == "firing" and res["den"]["value"] == 3
    assert res["spend"]["action"] == "firing" and res["spend"]["value"] == 60.0
    assert res["nospend"]["action"] == "error"
    assert res["ok"]["action"] == "none"
    assert res["brk"]["action"] == "firing" and res["brk"]["value"] >= 1


async def _eval_all(ac, admin_h):
    return (await ac.post("/admin/alerts/evaluate", headers=admin_h)).json()["results"]


async def test_seed_creates_demo_data(ac, admin_h):
    rules = (await ac.get("/admin/alerts/rules", headers=admin_h)).json()["items"]
    assert {"alr_seed_breaker", "alr_seed_acme_errors"} <= {r["id"] for r in rules}
    run = await ac.get("/admin/billing/reconciliations/rec_seed_sample", headers=admin_h)
    assert run.status_code == 200 and run.json()["summary"]["sample"] is True
    tags = (await ac.get("/admin/billing/cost-tags?tenant_id=acme", headers=admin_h)).json()
    assert tags["items"][0]["use_case"] == "crm-assist"
