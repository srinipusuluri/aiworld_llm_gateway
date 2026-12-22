"""UC61-UC63 (G4): configuration management - versions/diff/rollback, bundles + what-if simulator,
draft -> publish with staged and scheduled activation."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .common import Env, T, scenario

C = "/admin/config"


def _tenant_admin(env: Env, t: T, uc: str, roles=("tenant_admin",)):
    sb = env.sandbox(t, uc, roles=roles, unique_app=True)
    t.defer(lambda: env.revoke(sb.key_id))
    return sb


def _policy(env: Env, t: T, key: str, reason: str = "", **fields) -> str:
    r = env.as_key(key, "POST", "/admin/policies", json={"model_alias": "mock-echo", **fields},
                   headers={"X-Change-Reason": reason} if reason else {})
    assert r.status == 201, r.r.text
    pid = r.json["id"]
    t.defer(lambda: env.admin("DELETE", f"/admin/policies/{pid}"))
    return pid


@scenario("UC61", "Policy versions, diff and rollback")
def uc61(env: Env, t: T):
    sb = _tenant_admin(env, t, "UC61")
    k = sb.key
    t.sent("create a policy (max_tokens 1000), tighten to 200 with a reason, diff, roll back to v1")
    t.expected("each save = immutable version (actor, time, reason, hash, diff); rollback = new audited version")
    pid = _policy(env, t, k, "initial", max_tokens=1000)
    r = env.as_key(k, "PUT", f"/admin/policies/{pid}", json={"model_alias": "mock-echo", "max_tokens": 200},
                   headers={"X-Change-Reason": "tighten for cost incident"})
    vs = env.as_key(k, "GET", f"{C}/versions", params={"kind": "policy", "resource_id": pid})
    items = vs.json["items"]
    t.ev("versions", [{x: v[x] for x in ("version", "action", "actor", "reason", "content_hash")} for v in items])
    t.check("two versions recorded, newest first", [v["version"] for v in items] == [2, 1], vs.short())
    t.check("reason + actor + sha256 captured", items[0]["reason"] == "tighten for cost incident"
            and bool(items[0]["actor"]) and len(items[0]["content_hash"]) == 64)
    d = env.as_key(k, "GET", f"{C}/diff", params={"kind": "policy", "resource_id": pid})
    t.ev("diff", d.json)
    t.check("diff shows max_tokens 1000 -> 200", "max_tokens" in d.json.get("readable", "")
            and "200" in d.json["readable"], d.json.get("readable"))
    rb = env.as_key(k, "POST", f"{C}/rollback", json={"kind": "policy", "resource_id": pid, "version": 1,
                                                       "reason": "revert, incident over"})
    t.ev("rollback", {"new_version": rb.json.get("new_version", {}).get("version"), "changes": rb.json.get("changes")})
    t.check("rollback creates version 3 (history never rewritten)",
            rb.status == 200 and rb.json["new_version"]["version"] == 3 and rb.json["new_version"]["action"] == "rollback",
            rb.short())
    live = env.as_key(k, "GET", "/admin/policies").json["items"]
    t.check("live policy is back to max_tokens=1000", [p for p in live if p["id"] == pid][0]["max_tokens"] == 1000)
    v1 = env.as_key(k, "GET", f"{C}/versions", params={"resource_id": pid}).json["items"][-1]
    t.check("v1 row unchanged after rollback", v1["version"] == 1 and v1["content_hash"] == items[-1]["content_hash"])
    aud = env.as_key(k, "GET", "/admin/audit").json["items"]
    t.check("rollback is in the audit trail", any(a["action"] == "config:rollback" for a in aud))
    v = env.as_key(sb.key, "GET", f"{C}/versions", params={"kind": "model"})
    t.check("model-registry versions are platform-only (tenant admin 403)", v.status == 403, v.short())


@scenario("UC62", "Export/import bundles and what-if simulator")
def uc62(env: Env, t: T):
    src = _tenant_admin(env, t, "UC62")
    k = src.key
    t.sent("export a tenant bundle, dry-run import into another tenant, apply it, then simulate a stricter draft "
           "against sample requests (no upstream calls)")
    t.expected("bundle is versioned + secret-free; dry-run reports conflicts without writing; simulator reports verdicts")
    _policy(env, t, k, max_tokens=2000)
    b = env.as_key(k, "GET", f"{C}/export").json
    t.ev("bundle_meta", {x: b.get(x) for x in ("schema", "schema_version", "secrets_included", "content_hash", "notes")})
    t.check("bundle has versioned schema and no secrets", b["schema"] == "llm-gateway-config"
            and b["schema_version"] == 1 and b["secrets_included"] is False and "sk-gw" not in str(b))
    dst = env.sandbox(t, "UC62B", roles=("tenant_admin",), unique_app=True)
    t.defer(lambda: env.revoke(dst.key_id))
    dry = env.as_key(dst.key, "POST", f"{C}/import", json={"bundle": b})
    t.ev("dry_run", {x: dry.json.get(x) for x in ("dry_run", "valid", "summary", "applied")})
    t.check("dry run writes nothing and plans creates", dry.json["dry_run"] and dry.json["applied"] == 0
            and dry.json["summary"]["create"] >= 1, dry.short())
    bad = dict(b)
    bad["contents"] = {"policies": [{"model_alias": "mock-echo", "application_id": "no-such-app"}]}
    from_hash = env.as_key(dst.key, "POST", f"{C}/import", json={"bundle": bad})
    t.check("tampered bundle rejected (content_hash)", from_hash.status == 400, from_hash.short())
    app = env.as_key(dst.key, "POST", f"{C}/import", json={"bundle": b, "dry_run": False, "reason": "promote staging->prod"})
    t.check("apply imports policies into target tenant", app.status == 200 and app.json["applied"] >= 1, app.short())
    again = env.as_key(dst.key, "POST", f"{C}/import", json={"bundle": b}).json
    t.check("re-import is idempotent (no creates)", again["summary"]["create"] == 0, again["summary"])
    mdl = env.as_key(dst.key, "POST", f"{C}/import", json={"bundle": env.admin("GET", f"{C}/export", tenant=src.tenant).json})
    t.check("platform sections (models/routes) conflict for a tenant admin",
            {"model", "route"} <= {c["kind"] for c in mdl.json["conflicts"]}, [c["kind"] for c in mdl.json["conflicts"]][:4])
    env.chat(src.key, "mock-echo", "seed a logged request")
    sim = env.as_key(k, "POST", f"{C}/simulate", json={
        "draft": {"policies": [{"model_alias": "mock-echo", "max_tokens": 50}], "guardrails": {"pii_mode": "block"}},
        "requests": [{"model": "mock-echo", "application_id": src.app, "max_tokens": 300, "text": "mail bob@example.com"},
                     {"model": "mock-echo", "application_id": src.app, "text": "hello"}],
        "from_logs": {"limit": 5}})
    j = sim.json
    t.ev("simulation", {"summary": j.get("summary"), "first": (j.get("results") or [{}])[0]})
    r0 = j["results"][0]
    t.check("simulator reports clamp + PII block change with zero upstream calls",
            j["upstream_calls"] == 0 and r0["clamp"]["would_be_clamped_to"] == 50
            and r0["pii"]["draft"]["outcome"] == "blocked" and r0["pii"]["current"]["outcome"] == "redacted", sim.short())
    t.check("recent logged requests are included", j["evaluated"] >= 3, j["evaluated"])
    live = env.as_key(k, "GET", "/admin/policies").json["items"]
    t.check("simulation changed nothing", all(p["max_tokens"] != 50 for p in live))


@scenario("UC63", "Draft, publish and staged activation")
def uc63(env: Env, t: T):
    sb = _tenant_admin(env, t, "UC63")
    k = sb.key
    dev = env.add_key(sb.tenant, sb.app, ("developer",))
    t.defer(lambda: env.revoke(dev.key_id))
    beta = f"uc63-beta-{env.run_id}"
    env.admin("POST", f"/admin/tenants/{sb.tenant}/applications", json={"id": beta, "name": "beta", "allowed_models": ["*"]})
    t.sent("developer drafts a policy; tenant_admin stages it to one app, checks effective policy per app, promotes; "
           "then a scheduled activation")
    t.expected("developer cannot publish; only the named app sees the draft until promote; scheduled applies lazily at read time")
    r = env.as_key(dev.key, "POST", f"{C}/drafts", json={"kind": "policy", "reason": "cap tokens",
                                                          "content": {"model_alias": "mock-echo", "max_tokens": 64}})
    did = r.json["id"]
    t.check("developer can create a draft", r.status == 201, r.short())
    t.check("developer cannot publish (RBAC 403)",
            env.as_key(dev.key, "POST", f"{C}/drafts/{did}/publish", json={}).status == 403)

    def eff(app, alias="mock-echo"):
        return env.as_key(k, "GET", "/admin/policies/effective", params={"alias": alias, "application_id": app}).json.get("max_tokens")

    pub = env.as_key(k, "POST", f"{C}/drafts/{did}/publish", json={"mode": "staged", "apps": [beta]})
    t.ev("staged", {x: pub.json.get(x) for x in ("status", "rollout")})
    t.check("staged to the named app only", pub.status == 200 and pub.json["status"] == "staged", pub.short())
    t.check("beta app sees max_tokens=64, other app does not", eff(beta) == 64 and eff(sb.app) is None, (eff(beta), eff(sb.app)))
    pr = env.as_key(k, "POST", f"{C}/drafts/{did}/promote")
    t.ev("promote", pr.json.get("version"))
    pid = env.as_key(k, "GET", f"{C}/drafts/{did}").json["resource_id"]
    t.defer(lambda: env.admin("DELETE", f"/admin/policies/{pid}"))
    t.check("promote activates for everyone and records a version", pr.status == 200 and eff(sb.app) == 64
            and pr.json["version"]["action"] == "promote", pr.short())
    d2 = env.as_key(k, "POST", f"{C}/drafts", json={"kind": "policy", "content": {"model_alias": "mock-fail", "max_tokens": 7}}).json["id"]
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    s1 = env.as_key(k, "POST", f"{C}/drafts/{d2}/publish", json={"mode": "scheduled", "activate_at": future})
    t.check("future schedule is not active yet", s1.json["status"] == "scheduled" and eff(sb.app, "mock-fail") is None)
    d3 = env.as_key(k, "POST", f"{C}/drafts", json={"kind": "policy", "content": {"model_alias": "mock-slow", "max_tokens": 9}}).json["id"]
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    env.as_key(k, "POST", f"{C}/drafts/{d3}/publish", json={"mode": "scheduled", "activate_at": past})
    t.check("due schedule applies lazily at read time (no background job)", eff(sb.app, "mock-slow") == 9, eff(sb.app, "mock-slow"))
    env.as_key(k, "POST", f"{C}/drafts/{d2}/abort")
    ab = env.as_key(k, "GET", f"{C}/drafts/{d2}").json
    t.check("aborted rollout never activates", ab["status"] == "aborted")
    for did_ in (d3,):
        rid_ = env.as_key(k, "GET", f"{C}/drafts/{did_}").json["resource_id"]
        t.defer(lambda rid_=rid_: env.admin("DELETE", f"/admin/policies/{rid_}"))
    lk = env.admin("POST", "/admin/policies", json={"tenant_id": sb.tenant, "model_alias": "mock-echo",
                                                     "application_id": sb.app, "max_tokens": 10, "locked": True})
    lpid = lk.json["id"]
    t.defer(lambda: env.admin("DELETE", f"/admin/policies/{lpid}"))
    bl = env.as_key(k, "POST", f"{C}/drafts", json={"kind": "policy", "resource_id": lpid, "content": {"max_tokens": 9999}})
    t.check("locked platform policy cannot be drafted by tenant admin", bl.status == 403, bl.short())
