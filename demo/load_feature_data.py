#!/usr/bin/env python3
"""Populate every console screen of the LLM Gateway with realistic sample data (admin HTTP API only).

  python3 demo/load_feature_data.py                      # idempotent: re-running does not duplicate
  python3 demo/load_feature_data.py --reset              # delete only the objects this script created
  python3 demo/load_feature_data.py --only alerts rag    # run selected sections

Env/flags: --base-url (default http://127.0.0.1:8840), ADMIN_USERNAME (admin), ADMIN_PASSWORD (required),
DEMO_API_KEY (default sk-gw-ui-demo-key-0001, tenant acme / app salesforce-crm), --tenant (default acme).

Sections: traffic alerts limits tools rag byok governance config billing ops evals prompts, plus opt-in `batch`
(API-only, adds a new job per run, so it runs only with --only batch).
Everything created is named `demo-...` (or `demo_...` for tools) so --reset can remove it; the script never
touches other objects. It needs only the stdlib. It leaves NO global pause active. Safe on demo instances only:
it writes fake provider keys (demo-fake-key-NNNN) and a fake webhook URL (hooks.example.com).
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict

TENANT = "acme"
APP = "demo-batch-runner"            # app owning the two demo agent keys (run + consumer breakers)
KEY_AGENT = "demo-agent-key"
KEY_FLAKY = "demo-flaky-key"
HOOK = "https://hooks.example.com/services/T0DEMO/B0DEMO/demo-fake-webhook-token"
FAKE_BYOK = {"openai": "demo-fake-key-0001-openai", "anthropic": "demo-fake-key-0002-anthropic",
             "gemini": "demo-fake-key-0003-gemini", "mistral": "demo-fake-key-0004-mistral"}
COLLECTIONS = {
    "demo-product-faq": ("Public product FAQ used by the support copilot", [
        ("Shipping times", "Standard shipping takes 3-5 business days within the US and 7-14 days internationally. "
         "Express shipping (1-2 days) is available for orders placed before 2pm Pacific."),
        ("Return policy", "Items can be returned within 30 days of delivery in original packaging. Refunds are "
         "issued to the original payment method within 5 business days of receiving the return."),
        ("Warranty coverage", "All hardware carries a 24 month limited warranty covering manufacturing defects. "
         "Accidental damage is covered only on the Care+ plan."),
        ("Password reset", "Use the Forgot password link on the sign-in page. The reset link expires after 30 minutes."),
    ]),
    "demo-hr-policies": ("Internal HR policies (PII is redacted on ingest)", [
        ("Parental leave", "Employees receive 16 weeks of paid parental leave. Contact the HR partner Dana Whitfield at "
         "dana.whitfield@acme-corp.example or 415-555-0142 to start a claim."),
        ("Expense reimbursement", "Submit receipts within 30 days. Reimbursement for employee SSN 123-45-6789 "
         "corrections goes through payroll only. Corporate card 4111 1111 1111 1111 is not for personal use."),
        ("Remote work", "Hybrid schedule: 3 days in office. Fully remote requests need VP approval."),
    ]),
    "demo-security-runbooks": ("On-call security runbooks", [
        ("Credential leak response", "Rotate the affected key, revoke sessions, open an incident, and notify the "
         "security channel within 15 minutes."),
        ("Phishing triage", "Quarantine the message, collect headers, block the sender domain and notify recipients."),
    ]),
}
SEARCHES = [("demo-product-faq", "how long does shipping take"), ("demo-product-faq", "return an item refund"),
            ("demo-product-faq", "warranty accidental damage"), ("demo-hr-policies", "parental leave weeks"),
            ("demo-hr-policies", "remote work policy"), ("demo-security-runbooks", "leaked credential rotate")]
PROMPTS = {
    "demo-support-summary": "Summarize the following support ticket in three bullets: {{ticket}}",
    "demo-sales-email": "Write a friendly follow-up email to {{contact}} about {{product}}. Keep it under 120 words.",
    "demo-sql-explainer": "Explain this SQL query to a business analyst: {{query}}",
}
ALERT_RULES = [  # (name, type, threshold, comparator, window_min, severity, extra)
    ("demo-monthly-spend-80pct", "spend_pct", 80, "gte", 60, "warning", {"budget_usd": 1.0, "period": "month"}),
    ("demo-daily-spend-cap", "spend_pct", 90, "gte", 60, "critical", {"budget_usd": 25.0, "period": "day"}),
    ("demo-error-rate-above-3pct", "error_rate", 3, "gt", 1440, "critical", {"min_requests": 20}),
    ("demo-p95-latency-over-500ms", "p95_latency", 500, "gt", 1440, "warning", {}),
    ("demo-provider-breaker-open", "breaker_open", 0, "gt", 60, "critical", {}),
    ("demo-denials-spike", "denials", 0, "gt", 1440, "info", {}),
    ("demo-resolved-example", "error_rate", 3, "gt", 1440, "info", {"min_requests": 20}),
]
LIMIT_POLICIES = [  # (name, scope, scope_id, body)
    ("demo-acme-tenant-fairness", "tenant", TENANT, {"calls_per_minute": 600, "spend_per_day_usd": 300.0,
                                                      "max_concurrent": 60, "user_calls_per_minute": 40}),
    ("demo-batch-runner-app-limits", "app", APP, {"calls_per_minute": 120, "calls_per_day": 10000,
                                                   "tokens_per_minute": 400000, "spend_per_day_usd": 40.0,
                                                   "max_input_tokens": 50000, "max_output_tokens": 4096,
                                                   "max_concurrent": 10, "loop_max_repeats": 6, "loop_window_s": 60,
                                                   "soft_limit_pct": 80}),
    ("demo-agent-key-run-breaker", "key", KEY_AGENT, {"max_calls_per_run": 3, "max_tool_iterations_per_run": 4,
                                                       "max_run_cost_usd": 0.5, "max_run_duration_s": 600,
                                                       "calls_per_minute": 100}),
    ("demo-flaky-key-consumer-breaker", "key", KEY_FLAKY, {"consumer_breaker_threshold": 3,
                                                            "consumer_breaker_window_s": 600,
                                                            "consumer_breaker_cooldown_s": 3600,
                                                            "calls_per_minute": 100}),
]
DEMO_TOOL = "demo_exchange_rates"


class GW:
    def __init__(self, base: str, tenant: str):
        self.base, self.tenant, self.token = base.rstrip("/"), tenant, ""

    def req(self, method: str, path: str, body=None, *, key: str | None = None, headers=None, raw: bytes | None = None,
            ctype: str = "application/json", ok=(200, 201, 202, 204), tenant: bool = True):
        h = {"Authorization": f"Bearer {key or self.token}"}
        if tenant and not key:
            h["X-Gateway-Tenant"] = self.tenant
        h.update(headers or {})
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
        if data is not None:
            h["Content-Type"] = ctype
        r = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                txt, code = resp.read().decode(), resp.status
        except urllib.error.HTTPError as e:
            txt, code = e.read().decode(), e.code
        try:
            js = json.loads(txt) if txt else None
        except ValueError:
            js = txt
        if ok and code not in ok:
            raise RuntimeError(f"{method} {path} -> {code} {str(js)[:300]}")
        return code, js

    def get(self, path, **kw):
        return self.req("GET", path, **kw)[1]

    def login(self, user, pw):
        c, js = self.req("POST", "/auth/token", {"username": user, "password": pw}, tenant=False, key="x")
        self.token = js["access_token"]


def chat(gw: GW, key: str, model: str, text: str, run: str | None = None, user: str | None = None):
    h = {"X-Gateway-Run-Id": run} if run else {}
    body = {"model": model, "messages": [{"role": "user", "content": text}]}
    if user:
        body["user"] = user
    code, js = gw.req("POST", "/v1/chat/completions", body, key=key, headers=h, ok=None)
    time.sleep(1.1)  # stay well under the 60 rpm app limit (errors would trip the consumer breaker)
    return code, js


STEPS: dict[str, callable] = {}


def step(name):
    def deco(fn):
        STEPS[name] = fn
        return fn
    return deco


def say(msg):
    print("  " + msg, flush=True)


# ------------------------------------------------------------------ shared: app + keys
def ensure_app_and_keys(gw: GW, ctx: dict) -> None:
    if ctx.get("keys"):
        return
    apps = gw.get(f"/admin/tenants/{TENANT}/applications")["items"]
    if not any(a["id"] == APP for a in apps):
        gw.req("POST", f"/admin/tenants/{TENANT}/applications",
               {"id": APP, "name": "Demo Batch Runner", "allowed_models": ["*"], "locked_models": False})
        say(f"created app {APP}")
    existing = {k["name"]: k for k in gw.get("/admin/api-keys")["items"]
                if k["tenant_id"] == TENANT and k["status"] == "active"}
    ctx["keys"], ctx["secrets"] = {}, {}
    for name in (KEY_AGENT, KEY_FLAKY):
        if name in existing:
            ctx["keys"][name] = existing[name]["id"]
        else:
            _, js = gw.req("POST", "/admin/api-keys", {"name": name, "application_id": APP, "tenant_id": TENANT,
                                                         "roles": ["app"]})
            ctx["keys"][name] = js["key"]["id"]
            ctx["secrets"][name] = js["secret"]
            say(f"created key {name}")


def secret_for(gw: GW, ctx: dict, name: str) -> str:
    if ctx["secrets"].get(name):
        return ctx["secrets"][name]
    _, js = gw.req("POST", f"/admin/api-keys/{ctx['keys'][name]}/rotate")
    ctx["secrets"][name] = js["secret"]
    ctx["keys"][name] = js["key"]["id"]
    return ctx["secrets"][name]


# ------------------------------------------------------------------ sections
@step("traffic")
def traffic(gw, ctx):
    """A handful of real chat calls (<= ~50) so logs/usage have fresh rows, with users, PII and feedback."""
    key = ctx["demo_key"]
    fb = gw.get("/admin/evals/feedback?tenant_id=%s&limit=200" % TENANT).get("items", [])
    if sum(1 for f in fb if not str(f["id"]).startswith("demo-fb-")) >= 8:
        say("traffic/feedback already present")
        return
    texts = ["Summarize our refund policy for a customer.", "Draft a polite reply about a late shipment.",
             "Explain what an SLA is in one paragraph.", "My email is jane.doe@example.com, can you update my address?",
             "Translate 'good morning' to French and Spanish.", "List three risks of storing card numbers like 4111 1111 1111 1111.",
             "Give me a SQL query for monthly revenue by region.", "What is our parental leave policy?",
             "Write a short note thanking a customer for their feedback.", "Write a haiku about on-call rotations."]
    ids = []
    for i in range(30):
        code, js = chat(gw, key, "mock-echo" if i % 5 else "mock-echo-b", texts[i % len(texts)] + f" (case {i})",
                        user=f"demo-user-{1000 + i % 6}")
        rid = (js or {}).get("gateway", {}).get("request_id") if isinstance(js, dict) else None
        rid = rid or ((js or {}).get("id") if isinstance(js, dict) else None)
        ids.append(rid)
    ctx["req_ids"] = [x for x in ids if x]
    say(f"sent 30 chat calls ({len(ctx['req_ids'])} request ids captured)")
    # feedback on real request ids from the logs
    logs = gw.get(f"/admin/logs?limit=40&tenant_id={TENANT}")["items"]
    rows = [r for r in logs if r.get("api_key_id") == "key_demo" and r["status"] == "success"][:14]
    for i, r in enumerate(rows):
        try:
            gw.req("POST", "/v1/feedback", {"request_id": r["request_id"], "rating": 1 if i % 4 else -1,
                                            "labels": ["helpful"] if i % 4 else ["wrong"],
                                            "comment": "Looks good." if i % 4 else "Missed the customer's question."},
                   key=key)
        except RuntimeError as e:
            say(f"feedback skipped: {e}")
            break
    say(f"feedback on {len(rows)} requests")


@step("alerts")
def alerts(gw, ctx):
    have = {r["name"]: r for r in gw.get(f"/admin/alerts/rules?tenant_id={TENANT}")["items"]}
    new = []
    for name, typ, thr, cmp_, win, sev, extra in ALERT_RULES:
        if name in have:
            continue
        body = {"name": name, "type": typ, "threshold": thr, "comparator": cmp_, "window_minutes": win,
                "severity": sev, "enabled": True, "cooldown_minutes": 15, "tenant_id": TENANT,
                "sink": {"kind": "slack" if "spend" in typ else "webhook", "url": HOOK}, **extra}
        _, js = gw.req("POST", "/admin/alerts/rules", body)
        new.append(js["id"])
        say(f"rule {name}")
    # the sink is unreachable on purpose (example.com): history records the delivery attempt as blocked/error
    _, ev = gw.req("POST", "/admin/alerts/evaluate")
    fired = [r["name"] for r in ev["results"] if r.get("action") == "firing"]
    say(f"evaluate: {ev['evaluated']} rules, firing now: {fired}")
    if "demo-resolved-example" in {r["name"] for r in gw.get(f"/admin/alerts/rules?tenant_id={TENANT}")["items"]}:
        rule = next(r for r in gw.get(f"/admin/alerts/rules?tenant_id={TENANT}")["items"]
                    if r["name"] == "demo-resolved-example")
        hist = gw.get(f"/admin/alerts/history?tenant_id={TENANT}&rule_id={rule['id']}")["items"]
        if hist and hist[0]["state"] == "firing":  # raise the threshold so the next evaluation resolves it
            gw.req("PUT", f"/admin/alerts/rules/{rule['id']}", {
                "name": rule["name"], "type": rule["type"], "threshold": 90, "comparator": "gt",
                "window_minutes": 1440, "severity": "info", "enabled": True, "cooldown_minutes": 15,
                "tenant_id": TENANT, "min_requests": 20})
            gw.req("POST", "/admin/alerts/evaluate")
            say("demo-resolved-example: fired then resolved")


@step("limits")
def limits(gw, ctx):
    ensure_app_and_keys(gw, ctx)
    # which trips are still missing? (decide first: getting a secret for an existing key rotates it)
    def items(path):
        js = gw.get(path) or []
        return js.get("items", js) if isinstance(js, dict) else js
    runs = items(f"/admin/limits/runs/tripped?tenant_id={TENANT}")
    cons = items(f"/admin/limits/consumers/tripped?tenant_id={TENANT}")
    need_run = not any(APP == r.get("application_id") for r in runs)
    need_flaky = not any(APP == c.get("application_id") for c in cons)
    # lift our own demo pause while generating trips (re-applied below)
    for pz in items(f"/admin/limits/pauses?tenant_id={TENANT}"):
        if pz.get("kind") == "app" and pz.get("target") in (APP, f"{TENANT}/{APP}") and (need_run or need_flaky):
            gw.req("POST", "/admin/limits/resume", {"kind": "app", "target": APP, "tenant_id": TENANT})
    if need_run:
        secret_for(gw, ctx, KEY_AGENT)
    if need_flaky:
        secret_for(gw, ctx, KEY_FLAKY)
    pols = {p["name"]: p for p in gw.get(f"/admin/limits/policies?tenant_id={TENANT}")["items"]}
    changed = False
    for name, scope, sid, body in LIMIT_POLICIES:
        sid = ctx["keys"].get(sid, sid)
        cur = pols.get(name)
        if cur is None:
            gw.req("POST", "/admin/limits/policies", {"name": name, "scope": scope, "scope_id": sid,
                                                      "tenant_id": TENANT, "enabled": True, **body},
                   headers={"X-Change-Reason": f"Demo: {name}"})
            say(f"limit policy {name} ({scope})")
            changed = True
        elif cur["scope_id"] != sid:  # key was rotated: re-point the key-scoped policy
            full = {k: cur.get(k) for k in cur if k not in ("id", "created_at", "updated_at")}
            gw.req("PUT", f"/admin/limits/policies/{cur['id']}", {**full, "scope_id": sid})
            changed = True
    if changed:
        time.sleep(8)  # the enforcer caches policy lookups for a few seconds
    if need_run:
        k = ctx["secrets"][KEY_AGENT]
        for i in range(5):
            code, _ = chat(gw, k, "mock-echo", f"Step {i} of the nightly reconciliation agent: fetch ledger page {i}.",
                           run="demo-run-nightly-reconcile-001")
            say(f"agent call {i} -> {code}")
    if need_flaky:
        k = ctx["secrets"][KEY_FLAKY]
        for i in range(6):
            code, _ = chat(gw, k, "mock-fail", f"Flaky integration call {i}")
            say(f"flaky call {i} -> {code}")
    # --- pauses: a short-lived one that is resumed (history in audit), plus one labelled app pause
    pauses = gw.get(f"/admin/limits/pauses?tenant_id={TENANT}")
    pl = pauses.get("items", pauses) if isinstance(pauses, dict) else pauses
    if not any(p.get("kind") == "app" and p.get("target") in (APP, f"{TENANT}/{APP}") for p in pl):
        gw.req("POST", "/admin/limits/pause", {"kind": "model", "target": "mock-eu", "tenant_id": TENANT,
                                               "reason": "DEMO: EU mock model paused during maintenance",
                                               "expires_in_s": 30})
        gw.req("POST", "/admin/limits/resume", {"kind": "model", "target": "mock-eu", "tenant_id": TENANT})
        gw.req("POST", "/admin/limits/pause", {"kind": "app", "target": APP, "tenant_id": TENANT,
                                               "reason": "DEMO: batch runner paused pending cost review (safe to resume)",
                                               "expires_in_s": 86400})
        say(f"paused app {APP} (demo only); model pause created+resumed")


@step("tools")
def tools(gw, ctx):
    q = f"?tenant_id={TENANT}"
    have = {t["name"] for t in gw.get("/admin/tools" + q)["items"]}
    if DEMO_TOOL not in have:
        gw.req("POST", "/admin/tools", {
            "tenant_id": TENANT, "name": DEMO_TOOL, "kind": "http",
            "description": "Fetch daily FX rates from the finance data API (allow-listed host only).",
            "input_schema": {"type": "object", "additionalProperties": False, "required": ["currency"],
                             "properties": {"currency": {"type": "string", "minLength": 3, "maxLength": 3}}},
            "config": {"url": "https://api.example.com/v1/rates/{currency}", "method": "GET",
                       "allowed_hosts": ["api.example.com"], "timeout_s": 5},
            "enabled": True, "allowed_roles": [], "allowed_apps": ["salesforce-crm", APP],
            "requires_approval": False, "rate_limit_per_min": 30, "risk_level": "medium"})
        say(f"tool {DEMO_TOOL}")
    key = ctx["demo_key"]

    def inv(name, args, token=None):
        body = {"arguments": args}
        if token:
            body["approval_token"] = token
        c, js = gw.req("POST", f"/v1/tools/{name}/invoke", body, key=key, ok=None)
        time.sleep(0.1)
        return js

    existing = gw.get(f"/admin/tools/invocations{q}&limit=200")["items"]
    if sum(1 for e in existing if e["status"] == "success") < 8:
        for e in ["1250.5*1.08", "(19.99*3)+4.5", "2**10/4", "100-17.25"]:
            inv("calculator", {"expression": e})
        for c in ["C-1001", "C-1002"]:
            inv("lookup_customer", {"customer_id": c})
        inv("get_invoice", {"invoice_id": "INV-9001"})
        inv("get_invoice", {"invoice_id": "INV-9002"})
        inv("get_weather", {"city": "San Francisco"})
        inv("search_knowledge_base", {"query": "refund policy"})
        inv(DEMO_TOOL, {"currency": "EUR"})   # blocked/error: example host does not resolve (offline demo)
        inv("calculator", {"expression": "import os"})  # invalid -> recorded as an error
        say("ran 12 tool invocations")
    # approvals: one approved + executed, one approved (unused), one denied, one pending (15 min TTL)
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    apr = gw.get(f"/admin/tools/approvals{q}")["items"]
    sts = {a["status"] for a in apr}
    live_pending = any(a["status"] == "pending" and a["expires_at"][:19] > now for a in apr)

    def ask(cid, subject, **extra):
        r = inv("create_support_case", {"customer_id": cid, "subject": subject, **extra})
        return r.get("approval_id")

    if not sts & {"consumed"}:
        aid = ask("C-1001", "Duplicate charge on invoice INV-9001")
        if aid:
            _, a = gw.req("POST", f"/v1/tools/approvals/{aid}/approve")
            tok = a.get("approval_token")
            if tok:
                inv("create_support_case", {"customer_id": "C-1001", "subject": "Duplicate charge on invoice INV-9001"}, tok)
    if "approved" not in sts:
        aid = ask("C-1002", "Update billing contact after company merger")
        if aid:
            gw.req("POST", f"/v1/tools/approvals/{aid}/approve")
    if "denied" not in sts:
        aid = ask("C-1002", "Close account and delete all data")
        if aid:
            gw.req("POST", f"/v1/tools/approvals/{aid}/deny")
    if not live_pending:
        ask("C-1001", "Upgrade to enterprise SLA - needs sign-off", priority="high")
    say("approvals: consumed/approved/denied/pending present (pending expires after 15 min; re-run to refresh)")


@step("rag")
def rag(gw, ctx):
    key = ctx["demo_key"]
    cols = {c["name"]: c for c in gw.req("GET", "/v1/rag/collections")[1]["data"]}
    for name, (desc, docs) in COLLECTIONS.items():
        if name not in cols:
            _, c = gw.req("POST", "/v1/rag/collections", {"name": name, "description": desc})
            cols[name] = c
            say(f"collection {name}")
        cid = cols[name]["id"]
        have = {d["title"] for d in gw.req("GET", f"/v1/rag/collections/{cid}/documents")[1]["data"]}
        for title, text in docs:
            if title not in have:
                _, d = gw.req("POST", f"/v1/rag/collections/{cid}/documents",
                              {"title": title, "text": text, "metadata": {"source": "demo", "team": name[5:]}})
                red = d.get("pii_redactions")
                say(f"  doc {title}" + (f" (PII redacted: {red})" if red else ""))
    for col, query in SEARCHES:
        gw.req("POST", "/v1/rag/search", {"collection": col, "query": query, "top_k": 3, "retriever": "bm25"}, ok=None)


@step("byok")
def byok(gw, ctx):
    js = gw.get(f"/admin/byok/keys?tenant_id={TENANT}")
    have = {k["provider"]: k for k in (js.get("items", []) if isinstance(js, dict) else js)}
    for prov, val in FAKE_BYOK.items():
        if prov not in have:
            gw.req("PUT", f"/admin/byok/keys/{prov}?tenant_id={TENANT}",
                   {"api_key": val, "label": f"demo-{prov}-prod (fake)", "extra": {}})
            say(f"byok {prov}")
    if "mistral" not in have:
        gw.req("PATCH", f"/admin/byok/keys/mistral?tenant_id={TENANT}", {"status": "disabled"}, ok=None)
    gw.req("POST", "/admin/secrets/test-resolve", {"ref": "env:OPENAI_API_KEY"}, ok=None)


@step("governance")
def governance(gw, ctx):
    q = f"?tenant_id={TENANT}"
    gw.req("PUT", "/admin/governance/policy" + q, {
        "retention_days": {"request_logs": 90, "audit_events": 365, "batch_jobs": 30, "eval_runs": 180,
                           "rag_docs": 365, "cache": 7},
        "legal_hold": False, "allowed_regions": ["us", "eu"], "allow_unknown_region": True, "encrypt_logs": False})
    _, p = gw.req("POST", "/admin/governance/purge", {"tenant_id": TENANT, "dry_run": True})
    say(f"dry-run purge: {json.dumps(p['results'][0].get('counts'))}")
    _, e = gw.req("POST", "/admin/governance/erasure", {"tenant_id": TENANT, "user_id": "demo-user-1003",
                                                         "mode": "anonymize", "dry_run": True})
    say(f"erasure dry-run receipt {e['receipt']['receipt_id']}")
    gw.req("POST", "/admin/governance/erasure", {"tenant_id": TENANT, "user_id": "demo-subject-erased-0001",
                                                  "mode": "anonymize", "dry_run": False})
    gw.get(f"/admin/governance/export{q}")


@step("config")
def config(gw, ctx):
    ensure_app_and_keys(gw, ctx)
    pols = {(p["application_id"], p["model_alias"]): p for p in gw.get(f"/admin/policies?tenant_id={TENANT}")["items"]}
    base = {"tenant_id": TENANT, "application_id": APP, "model_alias": "mock-echo-b", "allowed": True,
            "max_tokens": 1024, "rpm_limit": 60}
    h = lambda r: {"X-Change-Reason": r}  # noqa: E731
    cur = pols.get((APP, "mock-echo-b"))
    if cur is None:
        _, cur = gw.req("POST", "/admin/policies", base, headers=h("Initial rollout of batch runner model policy"))
        steps = [({"max_tokens": 2048, "rpm_limit": 90}, "Raise token cap after batch summarization timeouts"),
                 ({"daily_cost_budget_usd": 12.0}, "Add daily cost budget per FinOps review FIN-214"),
                 ({"rpm_limit": 120, "daily_token_budget": 2_000_000}, "Peak season: higher rpm and token budget")]
        for patch, why in steps:
            cur = {**{k: cur.get(k) for k in base}, **patch}
            pid = next(p["id"] for p in gw.get(f"/admin/policies?tenant_id={TENANT}")["items"]
                       if p["application_id"] == APP and p["model_alias"] == "mock-echo-b")
            gw.req("PUT", f"/admin/policies/{pid}", cur, headers=h(why))
        say("policy with 4 versions (v1..v4)")
    g = gw.get(f"/admin/tenants/{TENANT}/guardrails")
    if "demo-confidential-codename" not in g.get("blocked_terms", []):
        body = {k: v for k, v in g.items() if k not in ("tenant_id",)}
        body["blocked_terms"] = g.get("blocked_terms", []) + ["demo-confidential-codename"]
        gw.req("PUT", f"/admin/tenants/{TENANT}/guardrails", body, headers=h("Block leaked project codename in prompts"))
    # drafts: one staged rollout (50% of the batch runner), one plain draft left for review
    drafts = gw.get(f"/admin/config/drafts?tenant_id={TENANT}")["items"]
    if not any(d["status"] in ("staged", "draft") for d in drafts):
        pid = next(p["id"] for p in gw.get(f"/admin/policies?tenant_id={TENANT}")["items"]
                   if p["application_id"] == APP and p["model_alias"] == "mock-echo-b")
        _, d1 = gw.req("POST", "/admin/config/drafts", {"kind": "policy", "resource_id": pid, "tenant_id": TENANT,
                       "reason": "Canary: tighten max_tokens to 512 for the batch runner",
                       "content": {**base, "max_tokens": 512, "rpm_limit": 120, "daily_cost_budget_usd": 12.0}})
        gw.req("POST", f"/admin/config/drafts/{d1['id']}/publish", {"mode": "staged", "apps": [], "percent": 50,
                                                                   "reason": "Canary 50% of requests"})
        gw.req("POST", "/admin/config/drafts", {"kind": "policy", "tenant_id": TENANT,
               "reason": "Proposal: allow gpt-4o-mini for HR assistant",
               "content": {**base, "application_id": "demo-hr-assistant", "model_alias": "gpt-4o-mini", "max_tokens": 800}})
        say("drafts: 1 staged rollout + 1 draft")
    gw.get(f"/admin/config/export?tenant_id={TENANT}")


@step("billing")
def billing(gw, ctx):
    for app, tag, uc in [("salesforce-crm", "sales", "crm-assist"), ("demo-sales-copilot", "sales", "email-drafting"),
                         ("demo-hr-assistant", "people-ops", "hr-faq"), (APP, "platform", "batch-reconciliation")]:
        gw.req("PUT", "/admin/billing/cost-tags", {"application_id": app, "tag": tag, "use_case": uc, "tenant_id": TENANT},
               ok=(200, 201, 204, 404, 400))
    recs = gw.get(f"/admin/billing/reconciliations?tenant_id={TENANT}")["items"]
    if sum(1 for r in recs if r.get("tenant_id") == TENANT) >= 2:
        say("reconciliations already present")
        return
    # build an "invoice" CSV from gateway usage per (day, provider, model) with deliberate variances
    agg = defaultdict(lambda: [0, 0, 0.0])
    cursor = None
    for _ in range(6):
        js = gw.get(f"/admin/logs?limit=200&tenant_id={TENANT}" + (f"&cursor={cursor}" if cursor else ""))
        for r in js["items"]:
            if r.get("provider") in (None, "mock", "none"):
                continue
            a = agg[(r["created_at"][:10], r["provider"], r["provider_model"])]
            a[0] += r["input_tokens"] or 0
            a[1] += r["output_tokens"] or 0
            a[2] += r["cost_usd"] or 0.0
        cursor = js.get("next_cursor")
        if not cursor:
            break
    rows = sorted(agg.items())
    for prov in sorted({k[1] for k in agg})[:2]:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["date", "provider", "model", "input_tokens", "output_tokens", "cost_usd"])
        for i, ((day, p, m), (ti, to, cost)) in enumerate(x for x in rows if x[0][1] == prov):
            f = [1.0, 1.0, 1.012, 1.0, 1.18, 0.93, 1.0][i % 7]          # within 2% tolerance, over, under
            w.writerow([day, p, m, int(ti * f), int(to * f), f"{cost * f + (0.0004 if i % 5 == 3 else 0):.6f}"])
        w.writerow(["2026-12-20", prov, "demo-invoice-only-model", 120000, 40000, "1.95"])  # billed, never used
        c, js = gw.req("POST", f"/admin/billing/reconciliations?provider={prov}&tolerance_pct=2&tenant_id={TENANT}",
                       raw=buf.getvalue().encode(), ctype="text/csv", ok=None)
        say(f"reconciliation {prov}: {c} {str(js.get('counts') if isinstance(js, dict) else js)[:120]}")


@step("ops")
def ops(gw, ctx):
    if len(gw.get("/admin/ha/backups")["items"]) < 3:
        _, b = gw.req("POST", "/admin/ha/backup")
        gw.req("POST", "/admin/ha/verify", b if isinstance(b, dict) and "name" in b else None, ok=None)
        say("backup + verify")


@step("evals")
def evals(gw, ctx):
    q = f"?tenant_id={TENANT}"
    gw.req("POST", "/admin/evals/online/run" + q, {"limit": 200, "sample_rate": 1.0}, ok=None)
    gw.get(f"/admin/evals/online/summary{q}")


@step("batch")
def batch(gw, ctx):
    """Opt-in (--only batch): there is no list endpoint, so a re-run would add another job. API-only, no console page."""
    key = ctx["demo_key"]
    reqs = [{"custom_id": f"demo-batch-{i}", "body": {"model": "mock-echo", "messages": [
        {"role": "user", "content": f"Classify ticket #{4100 + i}: {t}"}]}}
        for i, t in enumerate(["refund not received", "cannot log in", "wants invoice copy", "shipping delay"])]
    _, js = gw.req("POST", "/v1/batch/jobs", {"requests": reqs, "concurrency": 2}, key=key, ok=None)
    if isinstance(js, dict) and js.get("id"):
        gw.req("POST", f"/v1/batch/jobs/{js['id']}/run", key=key, ok=None)
        say(f"batch job {js['id']}")


@step("prompts")
def prompts(gw, ctx):
    have = gw.get(f"/admin/prompt-templates?tenant_id={TENANT}")
    names = {t["name"] for t in (have.get("items", []) if isinstance(have, dict) else have)}
    for n, t in PROMPTS.items():
        if n not in names:
            gw.req("POST", "/admin/prompt-templates", {"name": n, "template": t, "tenant_id": TENANT}, ok=None)
            say(f"prompt {n}")


# ------------------------------------------------------------------ reset
def reset(gw: GW, ctx: dict) -> None:
    def tryit(label, fn):
        try:
            fn()
            say(f"removed {label}")
        except Exception as e:  # noqa: BLE001
            say(f"skip {label}: {str(e)[:100]}")

    pl = gw.get(f"/admin/limits/pauses?tenant_id={TENANT}")
    for p in (pl.get("items", pl) if isinstance(pl, dict) else pl):
        if str(p.get("reason", "")).startswith("DEMO:"):
            tryit(f"pause {p.get('kind')}:{p.get('target')}", lambda p=p: gw.req(
                "POST", "/admin/limits/resume", {"kind": p["kind"], "target": p["target"], "tenant_id": TENANT}))
    names = {r[0] for r in ALERT_RULES}
    for r in gw.get(f"/admin/alerts/rules?tenant_id={TENANT}")["items"]:
        if r["name"] in names:
            tryit(f"alert {r['name']}", lambda r=r: gw.req("DELETE", f"/admin/alerts/rules/{r['id']}"))
    for p in gw.get(f"/admin/limits/policies?tenant_id={TENANT}")["items"]:
        if p["name"] in {x[0] for x in LIMIT_POLICIES}:
            tryit(f"limit policy {p['name']}", lambda p=p: gw.req("DELETE", f"/admin/limits/policies/{p['id']}"))
    tryit("tool " + DEMO_TOOL, lambda: gw.req("DELETE", f"/admin/tools/{DEMO_TOOL}?tenant_id={TENANT}"))
    cols = gw.req("GET", "/v1/rag/collections")[1]["data"]
    for c in cols:
        if c["name"] in COLLECTIONS:
            tryit(f"rag {c['name']}", lambda c=c: gw.req("DELETE", f"/v1/rag/collections/{c['id']}"))
    for prov in FAKE_BYOK:
        tryit(f"byok {prov}", lambda prov=prov: gw.req("DELETE", f"/admin/byok/keys/{prov}?tenant_id={TENANT}"))
    for p in gw.get(f"/admin/policies?tenant_id={TENANT}")["items"]:
        if p["application_id"] == APP:
            tryit(f"policy {p['id']}", lambda p=p: gw.req("DELETE", f"/admin/policies/{p['id']}",
                                                         headers={"X-Change-Reason": "demo reset"}))
    for d in gw.get(f"/admin/config/drafts?tenant_id={TENANT}")["items"]:
        if "Canary" in (d.get("reason") or "") or "Proposal: allow gpt-4o-mini" in (d.get("reason") or ""):
            if d["status"] == "staged":
                tryit("abort draft", lambda d=d: gw.req("POST", f"/admin/config/drafts/{d['id']}/abort"))
            tryit("draft " + d["id"], lambda d=d: gw.req("DELETE", f"/admin/config/drafts/{d['id']}"))
    for k in gw.get("/admin/api-keys")["items"]:
        if k["name"] in (KEY_AGENT, KEY_FLAKY) and k["status"] == "active":
            tryit(f"key {k['name']}", lambda k=k: gw.req("DELETE", f"/admin/api-keys/{k['id']}"))
    say("(request logs, audit events, backups, reconciliations and config versions are history and are kept)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default=os.environ.get("GATEWAY_URL", "http://127.0.0.1:8840"))
    ap.add_argument("--admin-user", default=os.environ.get("ADMIN_USERNAME", "admin"))
    ap.add_argument("--admin-password", default=os.environ.get("ADMIN_PASSWORD"))
    ap.add_argument("--demo-key", default=os.environ.get("DEMO_API_KEY", "sk-gw-ui-demo-key-0001"))
    ap.add_argument("--tenant", default=TENANT)
    ap.add_argument("--reset", action="store_true", help="delete only the demo- objects created by this script")
    ap.add_argument("--only", nargs="*", choices=list(STEPS), help="run only these sections")
    a = ap.parse_args()
    if not a.admin_password:
        ap.error("set ADMIN_PASSWORD or --admin-password")
    gw = GW(a.base_url, a.tenant)
    gw.login(a.admin_user, a.admin_password)
    ctx = {"demo_key": a.demo_key}
    if a.reset:
        print("reset:")
        reset(gw, ctx)
        return 0
    failed = 0
    for name, fn in STEPS.items():
        if (a.only and name not in a.only) or (not a.only and name == "batch"):
            continue
        print(f"[{name}]", flush=True)
        try:
            fn(gw, ctx)
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAILED: {e}", flush=True)
    print("done" if not failed else f"done with {failed} failed section(s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
