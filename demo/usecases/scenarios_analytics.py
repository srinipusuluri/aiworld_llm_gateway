"""UC64-UC68: reconciliation, showback/chargeback, cost trends + forecast, Prometheus metrics, alert rules.

Each scenario uses its own sandbox tenant and cleans up what it can. Priced traffic goes to the
`mock-echo-b` model (non-zero cost). Provider invoices are TEST FILES derived from what the gateway
recorded (plus deliberate deviations): there is no real provider bill in a mock demo, and the output
says so. Forecast checks assert the honesty properties (labels, refusal on thin data), not a number.
"""
from __future__ import annotations

import csv
import io
import os
import re
from collections import defaultdict
from datetime import UTC, datetime

from .common import Env, T, scenario

PRICED = "mock-echo-b"


def _today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _traffic(env: Env, sb, tag: str, n: int = 4) -> list[str]:
    """n priced chat calls; returns request ids. Unique prompts (loop guard)."""
    rids = []
    for i in range(n):
        r = env.chat(sb.key, PRICED, f"{tag} {env.run_id} call {i} please summarise quarterly spend")
        assert r.status == 200, r.r.text
        rids.append(r.rid)
    return rids


def _gateway_usage_today(env: Env, tenant: str) -> dict[tuple[str, str], dict]:
    start = f"{_today()}T00:00:00Z"
    agg: dict[tuple[str, str], dict] = defaultdict(
        lambda: {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
    cursor = None
    while True:
        params = {"tenant_id": tenant, "from": start, "limit": 200, "status": "success"}
        if cursor:
            params["cursor"] = cursor
        j = env.admin("GET", "/admin/logs", params=params).json
        for it in j["items"]:
            if it["provider"]:
                a = agg[(it["provider"], it["provider_model"])]
                a["input_tokens"] += it["input_tokens"]
                a["output_tokens"] += it["output_tokens"]
                a["cost_usd"] += it["cost_usd"]
        cursor = j.get("next_cursor")
        if not cursor:
            return agg


@scenario("UC64", "Usage reconciliation against provider invoices")
def uc64(env: Env, t: T):
    sb = env.sandbox(t, "UC64", unique_app=True)
    t.defer(lambda: env.revoke(sb.key_id))
    env.make_policy(t, sb.tenant, model_alias="*", rpm_limit=5000)
    _traffic(env, sb, "uc64", 5)
    usage = _gateway_usage_today(env, sb.tenant)
    (prov, pmodel), u = next(iter(usage.items()))
    day = _today()
    t.sent("TEST invoice derived from the gateway's own usage: one line exact, one line +10% cost, "
           "one line for a model the gateway never served; tolerance 2%")
    t.expected("exact line = match, +10% line = variance, extra line = missing_in_gateway")
    tok = u["input_tokens"] + u["output_tokens"]
    cost = round(u["cost_usd"], 6)
    # exact line for the real model
    r1 = env.admin("POST", "/admin/billing/reconciliations", json={
        "tenant_id": sb.tenant, "tolerance_pct": 2, "lines": [
            {"date": day, "provider": prov, "model": pmodel, "input_tokens": u["input_tokens"],
             "output_tokens": u["output_tokens"], "cost_usd": cost},
            {"date": day, "provider": prov, "model": "never-served-model", "tokens": 1000,
             "cost_usd": 0.5}]})
    t.check("run created (201)", r1.status == 201, r1.short())
    j1 = r1.json
    by = {x["model"]: x for x in j1["lines"]}
    t.check("exact line matches within tolerance", by[pmodel]["status"] == "match", by[pmodel])
    t.check("unknown model flagged missing_in_gateway",
            by["never-served-model"]["status"] == "missing_in_gateway")
    # overbilled by 10% via CSV upload
    csv_body = ("date,provider,model,input_tokens,output_tokens,cost_usd\n"
                f"{day},{prov},{pmodel},{u['input_tokens']},{u['output_tokens']},{cost * 1.10:.6f}\n")
    r2 = env.admin("POST", f"/admin/billing/reconciliations?tenant_id={sb.tenant}&tolerance_pct=2",
                   content=csv_body, headers={"content-type": "text/csv"})
    j2 = r2.json
    line = j2["lines"][0]
    t.check("CSV upload accepted", r2.status == 201 and j2["source"] == "csv", r2.short())
    t.check("+10% invoice line is a variance",
            line["status"] == "variance" and line["cost_variance_usd"] < 0, line)
    t.ev("variance_pct_vs_invoice", line["cost_variance_pct"])
    t.check("totals report out of tolerance", j2["totals"]["within_tolerance"] is False,
            j2["totals"])
    got = env.admin("GET", f"/admin/billing/reconciliations/{j2['id']}")
    t.check("run stored and retrievable", got.status == 200 and len(got.json["lines"]) == 1)
    t.check("non platform-admin cannot reconcile",
            env.as_key(sb.key, "POST", "/admin/billing/reconciliations",
                       json={"lines": []}).status in (401, 403))
    t.ev("note", "invoice file is a synthetic test input derived from gateway logs")


@scenario("UC65", "Showback / chargeback reports and CSV export")
def uc65(env: Env, t: T):
    sb = env.sandbox(t, "UC65", unique_app=True)
    t.defer(lambda: env.revoke(sb.key_id))
    env.make_policy(t, sb.tenant, model_alias="*", rpm_limit=5000)
    _traffic(env, sb, "uc65", 4)
    period = _today()[:7]
    t.sent(f"cost-tag app -> tag 'finance-ops' / use case 'invoice-qa'; showback {period} with 15% markup")
    r = env.admin("PUT", "/admin/billing/cost-tags", json={
        "tenant_id": sb.tenant, "application_id": sb.app, "tag": "finance-ops",
        "use_case": "invoice-qa"})
    t.check("cost tag stored", r.status == 200, r.short())
    rep = env.admin("GET", "/admin/billing/showback", tenant=sb.tenant,
                    params={"period": period, "group_by": "application", "markup_pct": 15}).json
    tot = rep["totals"]
    t.check("cost allocated to the app", tot["cost_usd"] > 0 and rep["rows"][0]["key"].endswith(sb.app),
            rep["rows"][0])
    t.check("charge = cost x 1.15", abs(tot["charge_usd"] - tot["cost_usd"] * 1.15) < 1e-5, tot)
    uc = env.admin("GET", "/admin/billing/showback", tenant=sb.tenant,
                   params={"period": period, "group_by": "use_case"}).json
    t.check("grouped by use case via tag mapping", uc["rows"][0]["key"] == "invoice-qa", uc["rows"][0])
    ex = env.admin("GET", "/admin/billing/showback/export", tenant=sb.tenant,
                   params={"period": period, "group_by": "tag", "markup_pct": 15, "format": "csv"})
    rows = list(csv.reader(io.StringIO(ex.r.text)))
    t.check("CSV export with attachment header",
            ex.status == 200 and "attachment" in ex.h.get("content-disposition", ""), ex.short())
    t.check("CSV has header, data row and TOTAL",
            rows[1][0] == "tag" and rows[2][0] == "finance-ops" and rows[-1][0] == "TOTAL", rows[2])
    js = env.admin("GET", "/admin/billing/showback/export", tenant=sb.tenant,
                   params={"period": period, "format": "json"})
    t.check("JSON export", js.status == 200 and js.json["period"] == period)
    t.check("invalid period rejected",
            env.admin("GET", "/admin/billing/showback", params={"period": "2026-13"}).status == 400)
    t.defer(lambda: env.admin("DELETE", f"/admin/billing/cost-tags/{sb.app}",
                              params={"tenant_id": sb.tenant}))


@scenario("UC66", "Cost trends and forecast")
def uc66(env: Env, t: T):
    sb = env.sandbox(t, "UC66", unique_app=True)
    t.defer(lambda: env.revoke(sb.key_id))
    env.make_policy(t, sb.tenant, model_alias="*", rpm_limit=5000)
    _traffic(env, sb, "uc66", 3)
    t.sent("trends for a brand-new sandbox tenant, then for seeded tenant acme (history from the loader)")
    t.expected("thin data -> forecast refused (no invented number); rich data -> labelled estimate "
               "with low <= projection <= high")
    new = env.admin("GET", "/admin/billing/trends", params={"tenant_id": sb.tenant, "days": 14}).json
    t.check("daily series is zero-filled for 14 days", len(new["series"]) == 14)
    t.check("sandbox forecast refused on thin data",
            new["forecast"]["status"] == "insufficient_data"
            and new["forecast"]["projected_month_end_usd"] is None, new["forecast"]["label"])
    acme = env.admin("GET", "/admin/billing/trends", params={
        "tenant_id": "acme", "days": 30, "monthly_budget_usd": 1000}).json
    fc = acme["forecast"]
    if fc["status"] == "ok":
        t.check("forecast labelled as an estimate", fc["estimate"] is True
                and "simple linear projection" in fc["label"], fc["label"])
        t.check("band brackets the projection",
                fc["low_usd"] <= fc["projected_month_end_usd"] <= fc["high_usd"],
                f"{fc['low_usd']} <= {fc['projected_month_end_usd']} <= {fc['high_usd']}")
        t.check("budget burn present", acme["budget_burn"] is not None, acme["budget_burn"])
    else:
        t.check("acme has too little history: forecast honestly refused",
                fc["status"] == "insufficient_data", fc["label"])
    t.ev("acme_forecast", {k: fc.get(k) for k in ("status", "method", "projected_month_end_usd",
                                                    "low_usd", "high_usd", "fit_days")})
    t.check("top movers returned", "by_application" in acme["movers"] and "by_model" in acme["movers"])
    ew = env.admin("GET", "/admin/billing/trends", params={
        "tenant_id": "acme", "method": "ewma", "granularity": "week"}).json
    t.check("EWMA + weekly granularity", ew["forecast"].get("method") in ("ewma", None)
            and all("days_covered" in p for p in ew["series"]))


def _metric(text: str, name: str, labels: str = "") -> float:
    m = re.search(rf"^{re.escape(name)}{re.escape(labels)} ([0-9.eE+-]+)$", text, re.M)
    return float(m.group(1)) if m else 0.0


def _sum_family(text: str, name: str) -> float:
    return sum(float(m) for m in re.findall(rf"^{name}\{{[^}}]*\}} ([0-9.eE+-]+)$", text, re.M))


@scenario("UC67", "Prometheus metrics endpoint")
def uc67(env: Env, t: T):
    sb = env.sandbox(t, "UC67", unique_app=True)
    t.defer(lambda: env.revoke(sb.key_id))
    env.make_policy(t, sb.tenant, model_alias="*", rpm_limit=5000)
    t.sent("GET /metrics anonymous, with an app key, as platform admin; then drive 3 ok + 1 failing "
           "request and re-scrape")
    t.check("anonymous scrape refused", env.http.get("/metrics").status_code == 401)
    t.check("tenant app key refused",
            env.as_key(sb.key, "GET", "/metrics").status in (401, 403))
    mt = os.environ.get("METRICS_TOKEN")
    if mt:
        ok = env.http.get("/metrics", headers={"Authorization": f"Bearer {mt}"})
        t.check("METRICS_TOKEN bearer accepted", ok.status_code == 200)
    before = env.admin("GET", "/metrics")
    t.check("platform admin scrape OK in text exposition format",
            before.status == 200 and before.h["content-type"].startswith("text/plain; version=0.0.4"),
            before.h.get("content-type"))
    b = before.r.text
    for _ in range(3):
        env.chat(sb.key, PRICED, f"uc67 {env.run_id} ok {_}")
    env.chat(sb.key, "mock-fail", f"uc67 {env.run_id} fail")
    a = env.admin("GET", "/metrics").r.text
    d_req = _sum_family(a, "gateway_requests_total") - _sum_family(b, "gateway_requests_total")
    t.check("requests_total grew by >= 4", d_req >= 4, d_req)
    t.check("errors counted",
            _sum_family(a, "gateway_errors_total") > _sum_family(b, "gateway_errors_total"))
    t.check("cost counter grew", _metric(a, "gateway_cost_usd_total") > _metric(b, "gateway_cost_usd_total"))
    t.check("histogram has buckets, +Inf, sum, count",
            'gateway_request_duration_ms_bucket{le="+Inf"}' in a
            and "gateway_request_duration_ms_sum" in a and "gateway_request_duration_ms_count" in a)
    t.check("breaker state and kill-switch gauges exposed",
            "gateway_circuit_breaker_state{" in a and "gateway_kill_switches_active{" in a)
    t.check("low-cardinality labels (no tenant/user/key/app label)",
            not re.search(r'(tenant|user|api_key|application)(_id)?="', a))


@scenario("UC68", "Threshold alert rules evaluated by cron")
def uc68(env: Env, t: T):
    sb = env.sandbox(t, "UC68", unique_app=True)
    t.defer(lambda: env.revoke(sb.key_id))
    env.make_policy(t, sb.tenant, model_alias="*", rpm_limit=5000)
    t.sent("rule: error rate > 20% over 60 min (min 1 request) on the sandbox tenant; "
           "then 1 ok + 3 failing calls; evaluate; sweep again; then fix the data and resolve")
    bad = env.admin("POST", "/admin/alerts/rules", json={
        "tenant_id": sb.tenant, "name": "x", "type": "denials", "threshold": 1,
        "sink": {"kind": "webhook", "url": "https://localhost/hook"}})
    t.check("SSRF guard: https://localhost sink rejected at create",
            bad.status == 403 and bad.code == "ssrf_blocked", bad.short())
    plain = env.admin("POST", "/admin/alerts/rules", json={
        "tenant_id": sb.tenant, "name": "x", "type": "denials", "threshold": 1,
        "sink": {"kind": "webhook", "url": "http://example.com/hook"}})
    t.check("SSRF guard: plain http sink rejected", plain.status == 403, plain.short())
    r = env.admin("POST", "/admin/alerts/rules", json={
        "tenant_id": sb.tenant, "name": f"uc68 error rate {env.run_id}", "type": "error_rate",
        "threshold": 20, "window_minutes": 60, "min_requests": 1, "cooldown_minutes": 60,
        "severity": "critical"})
    t.check("rule created", r.status == 201, r.short())
    rid = r.json["id"]
    t.defer(lambda: env.admin("DELETE", f"/admin/alerts/rules/{rid}"))
    env.chat(sb.key, PRICED, f"uc68 {env.run_id} ok")
    for i in range(3):
        env.chat(sb.key, "mock-fail", f"uc68 {env.run_id} fail {i}")
    ev = env.admin("POST", "/admin/alerts/evaluate", tenant=sb.tenant).json
    res = next(x for x in ev["results"] if x["rule_id"] == rid)
    t.check("rule fires (error rate above 20%)", res["action"] == "firing", res)
    t.ev("value_pct", res.get("value"))
    ev2 = env.admin("POST", "/admin/alerts/evaluate", tenant=sb.tenant).json
    t.check("second sweep suppressed by cooldown (no duplicate)",
            next(x for x in ev2["results"] if x["rule_id"] == rid)["action"] == "suppressed_cooldown")
    hist = env.admin("GET", "/admin/alerts/history", tenant=sb.tenant, params={"rule_id": rid}).json
    t.check("history records one firing event", [e["state"] for e in hist["items"]] == ["firing"],
            hist["items"][:1])
    secret = os.environ.get("CRON_SECRET")
    anon = env.http.get("/cron/alerts")
    t.check("cron endpoint refuses unauthenticated calls", anon.status_code in (401, 503),
            anon.status_code)
    if secret:
        c = env.http.get("/cron/alerts", headers={"Authorization": f"Bearer {secret}"})
        t.check("cron sweep with CRON_SECRET", c.status_code == 200 and "evaluated" in c.json(),
                c.status_code)
    # lower sensitivity -> condition clears -> resolved
    upd = env.admin("PUT", f"/admin/alerts/rules/{rid}", tenant=sb.tenant, json={
        "name": "uc68 relaxed", "type": "error_rate", "threshold": 99, "window_minutes": 60,
        "min_requests": 1, "cooldown_minutes": 60})
    t.check("rule updated", upd.status == 200, upd.short())
    ev3 = env.admin("POST", "/admin/alerts/evaluate", tenant=sb.tenant).json
    t.check("condition cleared -> resolved event",
            next(x for x in ev3["results"] if x["rule_id"] == rid)["action"] == "resolved")
    t.check("app key cannot create rules",
            env.as_key(sb.key, "POST", "/admin/alerts/rules",
                       json={"name": "n", "type": "denials", "threshold": 1}).status in (401, 403))
