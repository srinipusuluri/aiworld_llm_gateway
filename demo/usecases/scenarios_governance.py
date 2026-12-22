"""UC58-UC60 (G3): retention + purge, erasure + offboarding export, residency + encrypted log text.

These controls help an operator support retention/erasure/residency obligations; the scenarios
show mechanics only and make no compliance claim.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .common import Env, Skip, T, scenario

G = "/admin/governance"


def _gov(env: Env, method: str, path: str, tenant: str, **kw):
    return env.admin(method, G + path, tenant=tenant, **kw)


def _reset(env: Env, t: T, tid: str):
    t.defer(lambda: _gov(env, "PUT", "/policy", tid, json={}))


@scenario("UC58", "Retention policy, dry-run, purge, legal hold and cron endpoint")
def uc58(env: Env, t: T):
    sb = env.sandbox(t, "UC58")
    t.defer(lambda: env.revoke(sb.key_id))
    _reset(env, t, sb.tenant)
    t.sent("5 chat calls, a 30-day request_logs retention policy, then purge simulated 45 days ahead (as_of)")
    t.expected("dry run counts rows without deleting; real purge removes them; re-run deletes 0; "
               "legal hold freezes purge; /cron/purge needs the secret; every purge audited")
    for i in range(5):
        env.chat(sb.key, "mock-echo", f"uc58 retention probe {i}")
    pol = _gov(env, "PUT", "/policy", sb.tenant, json={"retention_days": {"request_logs": 30, "cache": 1}})
    t.check("retention policy stored", pol.status == 200 and pol.json["retention_days"]["request_logs"] == 30, pol.short())
    short = _gov(env, "PUT", "/policy", sb.tenant, json={"retention_days": {"audit_events": 2}})
    t.check("audit retention below the 30-day floor rejected", short.status == 400, short.short())
    future = (datetime.now(timezone.utc) + timedelta(days=45)).isoformat()
    fresh = _gov(env, "POST", "/purge", sb.tenant, json={"tenant_id": sb.tenant})
    t.check("real purge today removes nothing (rows are fresh)", fresh.json["results"][0]["counts"]["request_logs"] == 0, fresh.short())
    dry = _gov(env, "POST", "/purge", sb.tenant, json={"tenant_id": sb.tenant, "dry_run": True, "as_of": future})
    n = dry.json["results"][0]["counts"]["request_logs"]
    t.check("dry run reports >= 5 rows that would be purged", dry.status == 200 and n >= 5, n)
    again = _gov(env, "POST", "/purge", sb.tenant, json={"tenant_id": sb.tenant, "dry_run": True, "as_of": future})
    t.check("dry run deleted nothing (same count)", again.json["results"][0]["counts"]["request_logs"] == n)
    _gov(env, "PUT", "/policy", sb.tenant, json={"retention_days": {"request_logs": 30, "cache": 1}, "legal_hold": True})
    held = _gov(env, "POST", "/purge", sb.tenant, json={"tenant_id": sb.tenant, "as_of": future})
    t.check("legal hold blocks the purge", held.json["results"][0].get("blocked") == "legal_hold", held.json["results"][0].get("blocked"))
    _gov(env, "PUT", "/policy", sb.tenant, json={"retention_days": {"request_logs": 30, "cache": 1}, "legal_hold": False})
    real = _gov(env, "POST", "/purge", sb.tenant, json={"tenant_id": sb.tenant, "as_of": future})
    t.check("real purge deletes the rows", real.json["results"][0]["counts"]["request_logs"] == n, real.json["results"][0]["counts"])
    rerun = _gov(env, "POST", "/purge", sb.tenant, json={"tenant_id": sb.tenant, "as_of": future})
    t.check("idempotent: second purge deletes 0", rerun.json["results"][0]["counts"]["request_logs"] == 0)
    t.check("cache retention reported as TTL-bound, not silently ignored", "cache" in real.json["results"][0]["skipped"])
    nocron = env.http.get("/cron/purge")
    t.check("/cron/purge without secret refused", nocron.status_code in (401, 404), nocron.status_code)
    audit = env.admin("GET", f"/admin/audit?tenant_id={sb.tenant}&limit=100", tenant=sb.tenant).json
    items = audit.get("items", []) if isinstance(audit, dict) else audit
    acts = [a for a in items if a.get("action") == "governance.purge"]
    t.check("purges recorded in audit (allow and legal-hold deny)", len(acts) >= 3 and any(a["decision"] == "deny" for a in acts), len(acts))
    t.ev("purge", {"dry_run_count": n, "real": real.json["results"][0]["counts"], "legal_hold": held.json["results"][0].get("blocked")})


@scenario("UC59", "Erasure by data subject, receipt, and tenant offboarding export")
def uc59(env: Env, t: T):
    sb = env.sandbox(t, "UC59")
    t.defer(lambda: env.revoke(sb.key_id))
    _reset(env, t, sb.tenant)
    t.sent("chat calls for users alice and bob, erase alice (dry-run, then anonymize), erase by request id, "
           "export the tenant bundle")
    t.expected("only alice's rows change; receipt carries counts + hash + timestamp and no raw user id; "
               "audited; export bundle has a sha256 and no credentials")
    ra = [env.chat(sb.key, "mock-echo", f"alice question {i}", user="alice-uc59") for i in range(2)]
    rb = env.chat(sb.key, "mock-echo", "bob question", user="bob-uc59")
    dry = _gov(env, "POST", "/erasure", sb.tenant, json={"tenant_id": sb.tenant, "user_id": "alice-uc59", "dry_run": True})
    t.check("dry run counts 2 request logs", dry.json["receipt"]["counts"]["request_logs"] == 2, dry.json["receipt"]["counts"])
    r = _gov(env, "POST", "/erasure", sb.tenant, json={"tenant_id": sb.tenant, "user_id": "alice-uc59", "mode": "anonymize"})
    rc = r.json["receipt"]
    t.check("anonymize erased 2 rows; receipt has hash+timestamp", r.status == 200 and rc["counts"]["request_logs"] == 2
            and len(rc["receipt_hash"]) == 64 and rc["timestamp"], rc["counts"])
    t.check("receipt never contains the raw subject id", "alice-uc59" not in str(rc))
    la = env.admin("GET", f"/admin/logs/{ra[0].rid}").json
    lb = env.admin("GET", f"/admin/logs/{rb.rid}").json
    t.check("alice's log is anonymized, bob's untouched (still a keyed hash, not erased-)", str(la.get("user_id", "")).startswith("erased-")
            and str(lb.get("user_id", "")).startswith("u_"), (la.get("user_id"), lb.get("user_id")))
    d = _gov(env, "POST", "/erasure", sb.tenant, json={"tenant_id": sb.tenant, "request_ids": [rb.rid], "mode": "delete"})
    t.check("delete mode by request id removes bob's row", d.json["receipt"]["counts"]["request_logs"] == 1
            and env.admin("GET", f"/admin/logs/{rb.rid}").status == 404)
    ex = _gov(env, "GET", "/export", sb.tenant, params={"tenant_id": sb.tenant})
    m = ex.json["manifest"]
    t.check("export bundle has manifest, counts and sha256", ex.status == 200 and len(m["sha256"]) == 64 and "request_logs" in m["counts"], m["counts"])
    t.check("export excludes credentials", "key_hash" not in ex.r.text and sb.key not in ex.r.text)
    nd = _gov(env, "GET", "/export", sb.tenant, params={"tenant_id": sb.tenant, "format": "ndjson"})
    t.check("NDJSON export streams a manifest line first", nd.r.text.splitlines()[0].startswith('{"manifest"'))
    audit = env.admin("GET", f"/admin/audit?tenant_id={sb.tenant}&limit=100", tenant=sb.tenant).json
    items = audit.get("items", []) if isinstance(audit, dict) else audit
    t.check("erasure + export audited", {"governance.erasure", "governance.export"} <= {a["action"] for a in items})
    off = _gov(env, "POST", "/offboard", sb.tenant, json={"tenant_id": sb.tenant, "erase": True, "confirm": "wrong"})
    t.check("offboard erase needs matching confirm", off.status == 400, off.short())
    off = _gov(env, "POST", "/offboard", sb.tenant, json={"tenant_id": sb.tenant, "erase": True, "confirm": sb.tenant})
    j = off.json
    t.check("offboarding exports then erases; receipt references export hash",
            off.status == 200 and j["receipt"]["export_sha256"] == j["manifest"]["sha256"], off.short())
    t.defer(lambda: env.admin("PATCH", f"/admin/tenants/{sb.tenant}", json={"status": "active"}))
    t.ev("receipt", {k: rc[k] for k in ("receipt_id", "counts", "receipt_hash", "timestamp")})
    t.ev("offboard_counts", j["receipt"]["counts"])


@scenario("UC60", "Region-pinned routing and encrypted stored log text")
def uc60(env: Env, t: T):
    sb = env.sandbox(t, "UC60")
    t.defer(lambda: env.revoke(sb.key_id))
    _reset(env, t, sb.tenant)
    regs = {m["alias"]: m["region"] for m in _gov(env, "GET", "/regions", sb.tenant).json["models"]}
    if regs.get("mock-eu") is None:
        raise Skip("region-tagged models mock-eu/mock-us not seeded on this server")
    t.sent("route 'regional' (US first, EU fallback) before/after allowed_regions=[eu-west-1]; "
           "then encrypt_logs=true and read the stored text with and without decrypt")
    t.expected("US model used until the tenant is pinned to EU, then EU only and direct US calls denied; "
               "stored text is ciphertext, admin decrypt returns plaintext and is audited")
    def served(r):
        return env.admin("GET", f"/admin/logs/{r.rid}").json.get("provider_model")
    r0 = env.chat(sb.key, "regional", "residency probe")
    t.check("unrestricted tenant is served by mock-us (priority)", r0.status == 200 and served(r0) == "mock-us", served(r0))
    _gov(env, "PUT", "/policy", sb.tenant, json={"allowed_regions": ["eu-west-1"]})
    r1 = env.chat(sb.key, "regional", "residency probe")
    t.check("pinned tenant is served by mock-eu via the fallback", r1.status == 200 and served(r1) == "mock-eu", served(r1))
    r2 = env.chat(sb.key, "mock-us", "direct us call")
    t.check("direct call to a US model is denied", r2.status == 403, r2.short())
    r3 = env.chat(sb.key, "mock-echo", "unknown region")
    t.check("model without region metadata denied (fail closed)", r3.status == 403, r3.short())
    _gov(env, "PUT", "/policy", sb.tenant, json={"allowed_regions": [], "encrypt_logs": True})
    r4 = env.chat(sb.key, "mock-echo", "highly sensitive launch plan")
    raw = env.admin("GET", f"/admin/logs/{r4.rid}").json
    if raw.get("prompt_preview") is None:
        raise Skip("server runs with LOG_PROMPTS=false so there is no stored text to encrypt")
    t.check("stored prompt text is ciphertext", str(raw["prompt_preview"]).startswith("gwe1.") and "sensitive" not in raw["prompt_preview"], raw["prompt_preview"][:30])
    dec = _gov(env, "GET", f"/logs/{r4.rid}", sb.tenant, params={"decrypt": "true"}).json
    t.check("admin decrypt returns plaintext", "highly sensitive launch plan" in (dec.get("prompt_preview") or ""))
    audit = env.admin("GET", f"/admin/audit?tenant_id={sb.tenant}&limit=100", tenant=sb.tenant).json
    items = audit.get("items", []) if isinstance(audit, dict) else audit
    t.check("decrypt is audited", any(a["action"] == "governance.log_decrypt" for a in items))
    t.ev("regions", {k: v for k, v in regs.items() if k.startswith("mock-")})
    t.ev("ciphertext_prefix", raw["prompt_preview"][:24])
