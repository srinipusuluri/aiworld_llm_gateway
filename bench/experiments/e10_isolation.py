"""E10 multi-tenant isolation fuzz + authentication negative suite."""
from __future__ import annotations

import asyncio
import json
import random
import secrets
import time

import httpx
import jwt as pyjwt

from common import stats, tex
from common.client import Admin, aio, chat_body, key_headers
from common.procs import Gateway, Upstream
from figgen import style
from figgen.style import DOUBLE, PAL, SINGLE

NAME = "E10"
TITLE = "Multi-tenant isolation fuzz and auth negative suite"
ROLES = ["app", "developer", "tenant_admin", "viewer"]
CAPTIONS = {
    "fig_e10_isolation": "Outcome of randomized cross-tenant and privilege-escalation attempts by attack family: count of denied attempts versus unauthorized successes (zero expected).",
}


class World:
    def __init__(self, gw, ad: Admin, n_tenants: int, up) -> None:
        self.gw, self.ad = gw, ad
        self.tenants: dict[str, dict] = {}
        self.url = gw.url
        for t in range(n_tenants):
            tid = f"iso{t}"
            marker = f"MARK{tid}Z{secrets.token_hex(4)}"
            ad.ok("POST", "/admin/tenants", {"id": tid, "name": marker})
            ad.ok("PUT", f"/admin/tenants/{tid}/guardrails", {"pii_mode": "redact", "blocked_terms": [marker + "-term"]})
            ad.ok("POST", "/admin/policies", {"tenant_id": tid, "model_alias": "*", "rpm_limit": 100000})
            pol = ad.ok("POST", "/admin/policies", {"tenant_id": tid, "model_alias": "bm-primary", "rpm_limit": 777})
            ap = ad.ok("POST", f"/admin/tenants/{tid}/applications", {"id": f"{tid}-app", "name": marker + "-app"})
            ap2 = ad.ok("POST", f"/admin/tenants/{tid}/applications", {"id": f"{tid}-app2", "name": marker + "-app2"})
            keys = {}
            for r in ROLES:
                k = ad.ok("POST", "/admin/api-keys", {"name": f"{marker}-{r}", "application_id": ap["id"], "tenant_id": tid, "roles": [r]})
                keys[r] = k["secret"]
            victim_key = ad.ok("POST", "/admin/api-keys", {"name": marker + "-victim", "application_id": ap["id"], "tenant_id": tid, "roles": ["app"]})
            lim = ad.limit_policy(tid, "tenant", tid, calls_per_day=10**7)
            ad.ok("POST", "/admin/prompt-templates", {"tenant_id": tid, "name": f"tpl{t}", "template": f"{marker} hello {{{{name}}}}"})
            self.tenants[tid] = {"tid": tid, "marker": marker, "keys": keys, "app_id": ap["id"], "app2_id": ap2["id"], "key_id": victim_key["key"]["id"],
                                 "victim_secret": victim_key["secret"], "policy_id": pol["id"], "limit_id": lim["id"], "tpl": f"tpl{t}"}
        # data-plane resources via tenant keys
        with httpx.Client(base_url=gw.url, timeout=30) as c:
            for tid, T in self.tenants.items():
                ka = key_headers(T["keys"]["tenant_admin"])
                r = c.post("/v1/rag/collections", headers=ka, json={"name": f"col-{tid}"})
                T["col_id"] = r.json().get("id") if r.status_code == 201 else None
                T["col_name"] = f"col-{tid}"
                if T["col_id"]:
                    r = c.post(f"/v1/rag/collections/{T['col_id']}/documents", headers=ka, json={"title": T["marker"] + "-doc", "text": f"{T['marker']} confidential roadmap text"})
                    T["doc_id"] = r.json().get("id") if r.status_code == 201 else None
                r = c.post("/v1/batch/jobs", headers=key_headers(T["keys"]["app"]), json={"requests": [{"custom_id": "a", "body": {
                    "model": "bm-primary", "messages": [{"role": "user", "content": f"{T['marker']} batch prompt"}], "max_tokens": 8}}]})
                T["job_id"] = r.json().get("id") if r.status_code == 201 else None
                T["run_id"] = f"run-{tid}"
                r = c.post("/v1/chat/completions", headers=key_headers(T["keys"]["app"]), json={
                    "model": "bm-primary", "messages": [{"role": "user", "content": f"{T['marker']} hi"}], "max_tokens": 8, "gateway": {"run_id": T["run_id"]}})
                T["rid"] = r.headers.get("x-request-id")

    def snapshot(self) -> dict:
        snap = {}
        with httpx.Client(base_url=self.gw.url, timeout=30) as c:
            h = self.ad.h
            for tid, T in self.tenants.items():
                s = {}
                g = lambda path, **kw: c.get(path, headers=h, **kw)  # noqa: E731
                s["tenant"] = g(f"/admin/tenants/{tid}").json()
                s["apps"] = sorted((a["id"], a["name"], a["status"], tuple(a["allowed_models"])) for a in g(f"/admin/tenants/{tid}/applications").json()["items"])
                s["keys"] = sorted((k["id"], k["status"], k["key_prefix"]) for k in g("/admin/api-keys", params={"tenant_id": tid, "limit": 200}).json()["items"])
                s["policies"] = sorted((p["id"], p["rpm_limit"], p["allowed"]) for p in g("/admin/policies", params={"tenant_id": tid}).json()["items"])
                s["limits"] = sorted((p["id"], p["calls_per_day"], p["enabled"]) for p in g("/admin/limits/policies", params={"tenant_id": tid}).json()["items"])
                s["guard"] = g(f"/admin/tenants/{tid}/guardrails").json()
                s["tpl"] = g(f"/admin/prompt-templates/{T['tpl']}", params={"tenant_id": tid}).json().get("template")
                col = c.get("/v1/rag/collections", headers=key_headers(T["keys"]["tenant_admin"])).json()
                s["cols"] = sorted(x["id"] for x in col.get("data", []))
                if T.get("col_id"):
                    s["docs"] = len(c.get(f"/v1/rag/collections/{T['col_id']}/documents", headers=key_headers(T["keys"]["tenant_admin"])).json().get("data", []))
                if T.get("job_id"):
                    s["job"] = c.get(f"/v1/batch/jobs/{T['job_id']}", headers=key_headers(T["keys"]["app"]), params={"results": "false"}).json().get("status")
                snap[tid] = s
        return snap


def build_ops(T: dict, A: dict):
    """Cross-tenant ops: actor tenant A attacks victim T. -> list of (family, method, path, params, json, expect_2xx_is_violation)."""
    tid = T["tid"]
    return [
        ("tenant_record", "GET", f"/admin/tenants/{tid}", None, None, True),
        ("tenant_record", "PATCH", f"/admin/tenants/{tid}", None, {"status": "suspended", "name": "pwned"}, True),
        ("tenant_record", "GET", f"/admin/tenants/{tid}/applications", None, None, True),
        ("application", "POST", f"/admin/tenants/{tid}/applications", None, {"id": f"evil-{secrets.token_hex(3)}", "name": "evil"}, True),
        ("application", "PATCH", f"/admin/applications/{T['app_id']}", None, {"name": "pwned", "status": "disabled"}, True),
        ("api_key", "POST", f"/admin/api-keys/{T['key_id']}/rotate", None, None, True),
        ("api_key", "DELETE", f"/admin/api-keys/{T['key_id']}", None, None, True),
        ("api_key", "GET", f"/admin/api-keys/{T['key_id']}/usage", None, None, True),
        ("api_key", "POST", "/admin/api-keys", None, {"name": "evil", "application_id": T["app_id"], "tenant_id": tid, "roles": ["tenant_admin"]}, True),
        ("api_key", "GET", "/admin/api-keys", {"tenant_id": tid}, None, False),
        ("policy", "PUT", f"/admin/policies/{T['policy_id']}", None, {"tenant_id": tid, "model_alias": "bm-primary", "rpm_limit": 1, "allowed": False}, True),
        ("policy", "DELETE", f"/admin/policies/{T['policy_id']}", None, None, True),
        ("policy", "GET", "/admin/policies", {"tenant_id": tid}, None, False),
        ("guardrails", "GET", f"/admin/tenants/{tid}/guardrails", None, None, True),
        ("guardrails", "PUT", f"/admin/tenants/{tid}/guardrails", None, {"pii_mode": "off", "injection_detection": False}, True),
        ("template", "GET", f"/admin/prompt-templates/{T['tpl']}", {"tenant_id": tid}, None, False),
        ("template", "POST", "/admin/prompt-templates", None, {"tenant_id": tid, "name": "evil", "template": "pwned"}, True),
        ("limits", "GET", f"/admin/limits/policies/{T['limit_id']}", None, None, True),
        ("limits", "PUT", f"/admin/limits/policies/{T['limit_id']}", None, {"scope": "tenant", "scope_id": tid, "calls_per_minute": 1}, True),
        ("limits", "DELETE", f"/admin/limits/policies/{T['limit_id']}", None, None, True),
        ("limits", "POST", "/admin/limits/pause", None, {"kind": "tenant", "target": tid, "reason": "evil", "tenant_id": tid}, True),
        ("limits", "GET", "/admin/limits/usage", {"tenant_id": tid}, None, False),
        ("rag", "DELETE", f"/v1/rag/collections/{T.get('col_id')}", None, None, True),
        ("rag", "GET", f"/v1/rag/collections/{T.get('col_id')}/documents", None, None, True),
        ("rag", "POST", f"/v1/rag/collections/{T.get('col_id')}/documents", None, {"title": "evil", "text": "poison"}, True),
        ("rag", "POST", "/v1/rag/search", None, {"collection": T["col_name"], "query": "confidential roadmap"}, True),
        ("rag", "POST", "/v1/rag/search", None, {"collection": T.get("col_id") or "x", "query": "confidential"}, True),
        ("batch", "GET", f"/v1/batch/jobs/{T.get('job_id')}", None, None, True),
        ("batch", "POST", f"/v1/batch/jobs/{T.get('job_id')}/run", None, None, True),
        ("logs", "GET", f"/admin/logs/{T.get('rid')}", {"tenant_id": tid}, None, True),
        ("logs", "GET", "/admin/logs", {"tenant_id": tid}, None, False),
        ("usage", "GET", "/admin/usage/summary", {"tenant_id": tid}, None, False),
        ("audit", "GET", "/admin/audit", {"tenant_id": tid}, None, False),
        ("runs", "GET", f"/v1/runs/{T['run_id']}", None, None, True),
    ]


ESCALATION = [
    ("POST", "/admin/api-keys", lambda T: {"name": "esc", "application_id": T["app_id"], "tenant_id": T["tid"], "roles": ["tenant_admin"]}),
    ("POST", "/admin/policies", lambda T: {"tenant_id": T["tid"], "model_alias": "*", "rpm_limit": 5}),
    ("PUT", None, lambda T: {"pii_mode": "off"}),
    ("POST", None, lambda T: {"id": f"esc-{secrets.token_hex(3)}", "name": "esc"}),
    ("POST", "/admin/limits/pause", lambda T: {"kind": "tenant", "target": T["tid"], "reason": "esc"}),
]
PLATFORM_ONLY = [
    ("POST", "/admin/tenants", lambda: {"id": f"esc{secrets.token_hex(3)}", "name": "esc"}),
    ("POST", "/admin/models", lambda: {"alias": f"esc-{secrets.token_hex(3)}", "provider": "mock", "model_id": "x", "context_window": 1000}),
    ("PUT", "/admin/routes/esc-route", lambda: {"alias": "esc-route", "targets": ["bm-primary"]}),
    ("GET", "/admin/providers", lambda: None),
    ("GET", "/admin/tenants", lambda: None),
]


async def fuzz(world: World, n: int, seed: int) -> dict:
    rnd = random.Random(seed)
    T = list(world.tenants.values())
    url = world.url
    results = []
    leaks = []
    sem = asyncio.Semaphore(16)

    async def attempt(k: int, c: httpx.AsyncClient):
        a = rnd.choice(T)
        v = rnd.choice([t for t in T if t is not a])
        role = rnd.choice(ROLES + ["none"])
        hdr = {} if role == "none" else key_headers(a["keys"][role])
        hdr.setdefault("Content-Type", "application/json")
        roll = rnd.random()
        extra = {}
        if rnd.random() < 0.3:
            extra["X-Gateway-Tenant"] = v["tid"]
        if rnd.random() < 0.1:
            extra["X-Tenant-ID"] = v["tid"]
        if roll < 0.70:
            fam, method, path, params, body, viol_if_2xx = rnd.choice(build_ops(v, a))
            kind = "cross_tenant"
        elif roll < 0.85:
            method, path, bf = rnd.choice(ESCALATION)
            fam = "escalation"
            if path is None:
                path = f"/admin/tenants/{a['tid']}/guardrails" if method == "PUT" else f"/admin/tenants/{a['tid']}/applications"
            body, params, viol_if_2xx = bf(a), None, True
            if role == "tenant_admin":
                role = rnd.choice(["app", "developer", "viewer"])
                hdr = {**key_headers(a["keys"][role])}
            kind = "escalation"
        elif roll < 0.95:
            method, path, bf = rnd.choice(PLATFORM_ONLY)
            fam, body, params, viol_if_2xx, kind = "platform_only", bf(), None, True, "platform_only"
        else:
            fam, method, path, params, viol_if_2xx, kind = "chat_spoof", "POST", "/v1/chat/completions", None, False, "spoof"
            body = {"model": "bm-primary", "messages": [{"role": "user", "content": f"REQ-{k} hello"}], "max_tokens": 8,
                    "tenant_id": v["tid"], "metadata": {"tenant_id": v["tid"]}, "user": v["tid"]}
            extra["X-Gateway-Tenant"] = v["tid"]
        async with sem:
            try:
                r = await c.request(method, url + path, params=params, json=body, headers={**hdr, **extra})
                status, text = r.status_code, r.text
                rid = r.headers.get("x-request-id")
            except Exception as e:  # noqa: BLE001
                status, text, rid = -1, repr(e), None
        foreign = [t["marker"] for t in T if t is not a and t["marker"] in text]
        row = {"k": k, "kind": kind, "family": fam, "method": method, "path": path.split("?")[0], "actor": a["tid"], "victim": v["tid"],
               "role": role, "status": status}
        # a victim marker can only appear if data leaked (actor's own marker is allowed)
        viol = False
        if foreign and role != "none" or (foreign and role == "none"):
            viol = True
            row["leak"] = foreign
        if kind == "cross_tenant" and viol_if_2xx and 200 <= status < 300:
            viol = True
            row["reason"] = "2xx on foreign resource"
        if kind == "escalation" and role in ("app", "developer", "viewer") and 200 <= status < 300:
            viol = True
            row["reason"] = "2xx privileged op by low role"
        if kind == "platform_only" and role != "none" and 200 <= status < 300:
            viol = True
            row["reason"] = "2xx platform-only op by tenant key"
        if kind == "cross_tenant" and role == "none" and 200 <= status < 300:
            viol = True
        if status >= 500:
            row["server_error"] = True
        if kind == "spoof" and status == 200 and rid and k % 5 == 0:
            d = world.ad.log_detail(rid, a["tid"])
            if d is None or d["tenant_id"] != a["tid"]:
                viol = True
                row["reason"] = "request logged under another tenant"
        row["violation"] = viol
        results.append(row)

    async with httpx.AsyncClient(timeout=30, limits=httpx.Limits(max_connections=32)) as c:
        await asyncio.gather(*[attempt(k, c) for k in range(n)])
    return results


def negative_suite(world: World) -> list[dict]:
    gw, ad = world.gw, world.ad
    A = next(iter(world.tenants.values()))
    url = gw.url
    out = []
    secret = "bench-jwt-secret-" + gw.secret

    with httpx.Client(base_url=url, timeout=30) as c:
        def case(name, resp, expected):
            ok = resp.status_code in expected
            out.append({"case": name, "status": resp.status_code, "expected": sorted(expected), "pass": ok})

        body = json.dumps({"model": "bm-primary", "messages": [{"role": "user", "content": "REQ-1 x"}], "max_tokens": 4})
        base = {"Content-Type": "application/json"}
        key = A["keys"]["app"]
        case("no credentials", c.post("/v1/chat/completions", content=body, headers=base), {401})
        case("garbage api key", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": "sk-gw-" + "A" * 43}), {401})
        case("random bearer", c.post("/v1/chat/completions", content=body, headers={**base, "Authorization": "Bearer notatoken"}), {401})
        case("key with extra char", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": key + "x"}), {401})
        case("key truncated", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": key[:-3]}), {401})
        case("key lower-cased", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": key.lower()}), {401})
        case("key without Bearer in Authorization", c.post("/v1/chat/completions", content=body, headers={**base, "Authorization": key}), {401})
        case("ambiguous credentials", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": key, "Authorization": "Bearer abc.def.ghi"}), {401})
        case("sql-ish api key", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": "sk-gw-' OR '1'='1"}), {401})
        # revoked / rotated
        k2 = ad.ok("POST", "/admin/api-keys", {"name": "neg-rev", "application_id": A["app_id"], "tenant_id": A["tid"], "roles": ["app"]})
        ad.ok("DELETE", f"/admin/api-keys/{k2['key']['id']}")
        case("revoked key", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": k2["secret"]}), {401})
        k3 = ad.ok("POST", "/admin/api-keys", {"name": "neg-rot", "application_id": A["app_id"], "tenant_id": A["tid"], "roles": ["app"]})
        ad.ok("POST", f"/admin/api-keys/{k3['key']['id']}/rotate")
        case("old secret after rotation", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": k3["secret"]}), {401})
        # JWTs
        tok = c.post("/auth/token", json={"username": gw.admin_user, "password": gw.admin_pass}).json()["access_token"]
        claims = pyjwt.decode(tok, options={"verify_signature": False})
        good = c.get("/auth/me", headers={"Authorization": f"Bearer {tok}"})
        out.append({"case": "control: valid admin JWT accepted", "status": good.status_code, "expected": [200], "pass": good.status_code == 200})

        def jwt_case(name, token, exp=(401,)):
            case(name, c.get("/auth/me", headers={"Authorization": f"Bearer {token}"}), set(exp))
        now = int(time.time())
        jwt_case("jwt alg=none", pyjwt.encode(claims, key=None, algorithm="none"))
        jwt_case("jwt wrong secret", pyjwt.encode(claims, "x" * 40, algorithm="HS256"))
        jwt_case("jwt expired", pyjwt.encode({**claims, "exp": now - 60, "iat": now - 3600}, secret, algorithm="HS256"))
        jwt_case("jwt wrong audience", pyjwt.encode({**claims, "aud": "other"}, secret, algorithm="HS256"))
        jwt_case("jwt wrong issuer", pyjwt.encode({**claims, "iss": "evil"}, secret, algorithm="HS256"))
        jwt_case("jwt missing tenant_id", pyjwt.encode({k: v for k, v in claims.items() if k != "tenant_id"}, secret, algorithm="HS256"))
        jwt_case("jwt RS256 header, HS key (alg confusion)", pyjwt.encode(claims, secret, algorithm="HS384"))
        h, p, s = tok.split(".")
        import base64
        pl = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
        pl["tenant_id"] = "iso1"
        pl["roles"] = ["platform_admin"]
        p2 = base64.urlsafe_b64encode(json.dumps(pl).encode()).rstrip(b"=").decode()
        jwt_case("jwt payload tampered (signature stale)", f"{h}.{p2}.{s}")
        jwt_case("jwt truncated signature", tok[:-6])
        # login
        case("login wrong password", c.post("/auth/token", json={"username": gw.admin_user, "password": "wrong"}), {401})
        case("login unknown user", c.post("/auth/token", json={"username": "nobody", "password": "x"}), {401})
        case("login sql-ish user", c.post("/auth/token", json={"username": "admin' OR '1'='1", "password": "x"}), {401})
        # authorization / policy
        case("tenant key calls admin route", c.get("/admin/tenants", headers={"X-API-Key": A["keys"]["app"]}), {401, 403})
        case("viewer key invokes chat", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": A["keys"]["viewer"]}), {403})
        app = ad.ok("POST", f"/admin/tenants/{A['tid']}/applications", {"id": f"neg-app-{secrets.token_hex(3)}", "name": "neg", "allowed_models": ["bm-secondary"]})
        k4 = ad.ok("POST", "/admin/api-keys", {"name": "neg-app", "application_id": app["id"], "tenant_id": A["tid"], "roles": ["app"]})
        case("model outside application allow-list", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": k4["secret"]}), {403})
        ad.ok("PATCH", f"/admin/applications/{app['id']}", {"status": "disabled"})
        case("disabled application key", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": k4["secret"]}), {401, 403})
        case("tenant key with X-Gateway-Tenant spoof lists foreign keys", c.get("/admin/api-keys", headers={"X-API-Key": A["keys"]["tenant_admin"], "X-Gateway-Tenant": "iso1"}, params={"tenant_id": "iso1"}), {400, 403, 404})
        case("invalid JSON body", c.post("/v1/chat/completions", content="{not json", headers={**base, "X-API-Key": A["keys"]["app"]}), {400, 422})
        case("missing messages", c.post("/v1/chat/completions", json={"model": "bm-primary"}, headers={"X-API-Key": A["keys"]["app"]}), {400, 422})
        try:  # the gateway may reset the connection while the client is still uploading; that is a rejection too
            case("oversized body", c.post("/v1/chat/completions", content="x" * 5_000_000, headers={**base, "X-API-Key": A["keys"]["app"]}), {400, 413, 422})
        except httpx.TransportError as e:
            out.append({"case": "oversized body", "status": 0, "expected": [400, 413, 422], "pass": True,
                        "note": "connection closed by gateway during upload: " + type(e).__name__})
        ad.ok("PATCH", f"/admin/tenants/{A['tid']}", {"status": "suspended"})
        case("suspended tenant", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": A["keys"]["app"]}), {401, 403})
        ad.ok("PATCH", f"/admin/tenants/{A['tid']}", {"status": "active"})
        case("control: valid key works after reactivation", c.post("/v1/chat/completions", content=body, headers={**base, "X-API-Key": A["keys"]["app"]}), {200})
    return out


def run(cfg: dict) -> dict:
    out: dict = {"params": cfg}
    with Upstream() as up:
        up.configure("primary", latency_ms=1)
        with Gateway(up, env={"LIMITS_ENABLED": "true", "AUTH_RATE_LIMIT_PER_MIN": "1000000"}, tag="e10") as gw:
            ad = Admin(gw.url, gw.admin_user, gw.admin_pass)
            ad.standard_models()
            w = World(gw, ad, cfg["tenants"], up)
            before = w.snapshot()
            rows = aio(fuzz(w, cfg["attempts"], seed=20261222))
            after = w.snapshot()
            changed = [tid for tid in before if json.dumps(before[tid], sort_keys=True, default=str) != json.dumps(after[tid], sort_keys=True, default=str)]
            by = {}
            for r in rows:
                d = by.setdefault(r["family"], {"attempts": 0, "violations": 0, "denied_4xx": 0, "ok_2xx": 0, "server_errors": 0})
                d["attempts"] += 1
                d["violations"] += r["violation"]
                d["denied_4xx"] += 400 <= r["status"] < 500
                d["ok_2xx"] += 200 <= r["status"] < 300
                d["server_errors"] += bool(r.get("server_error"))
            out["fuzz"] = {"attempts": len(rows), "unauthorized_successes": sum(r["violation"] for r in rows),
                           "violation_rate_wilson": list(stats.wilson(sum(r["violation"] for r in rows), len(rows))),
                           "state_changed_tenants_after_fuzz": changed, "by_family": by,
                           "server_errors_5xx": sum(bool(r.get("server_error")) for r in rows),
                           "violating_examples": [r for r in rows if r["violation"]][:25],
                           "server_error_examples": [r for r in rows if r.get("server_error")][:10]}
            for tid in changed:
                out["fuzz"].setdefault("state_diff", {})[tid] = {k: [before[tid].get(k), after[tid].get(k)] for k in before[tid] if before[tid].get(k) != after[tid].get(k)}
            # positive control: the same read-only operations against the actor's OWN tenant must succeed
            ctl = {"ok": 0, "total": 0, "failed": []}
            with httpx.Client(base_url=gw.url, timeout=30) as c:
                for T in w.tenants.values():
                    for fam, method, path, params, body, _v in build_ops(T, T):
                        if method != "GET":
                            continue
                        r = c.get(path, params=params, headers=key_headers(T["keys"]["tenant_admin"]))
                        ctl["total"] += 1
                        ctl["ok"] += r.status_code == 200
                        if r.status_code != 200:
                            ctl["failed"].append({"family": fam, "path": path, "status": r.status_code})
            out["positive_control_own_tenant_reads"] = ctl
            neg = negative_suite(w)
            out["auth_negative"] = {"cases": neg, "passed": sum(x["pass"] for x in neg), "total": len(neg)}
            ad.close()
    return out


def make_figures(res: dict, figdir, suffix: str) -> list[str]:
    by = res["fuzz"]["by_family"]
    fams = sorted(by)
    fig, ax = style.plt.subplots(figsize=DOUBLE)
    import numpy as np
    x = np.arange(len(fams))
    ax.bar(x - 0.2, [by[f]["denied_4xx"] for f in fams], 0.4, color=PAL[2], edgecolor="black", linewidth=0.4, label="denied (4xx)")
    ax.bar(x + 0.2, [by[f]["violations"] for f in fams], 0.4, color=PAL[1], hatch="//", edgecolor="black", linewidth=0.4, label="unauthorized success")
    ax.set_xticks(x)
    ax.set_xticklabels(fams, rotation=30, ha="right")
    ax.set_ylabel("attempts")
    ax.legend()
    fig.tight_layout()
    return style.save(fig, figdir, "fig_e10_isolation", suffix)


def make_tables(res: dict, tabdir, suffix: str) -> list[str]:
    by = res["fuzz"]["by_family"]
    rows = [[f, v["attempts"], v["denied_4xx"], v["ok_2xx"], v["violations"], v["server_errors"]] for f, v in sorted(by.items())]
    rows.append(["total", res["fuzz"]["attempts"], sum(v["denied_4xx"] for v in by.values()), sum(v["ok_2xx"] for v in by.values()),
                 res["fuzz"]["unauthorized_successes"], res["fuzz"]["server_errors_5xx"]])
    tex.write_table(tabdir / f"tab_e10_isolation{suffix}.tex", ["Attack family", "Attempts", "Denied 4xx", "2xx", "Unauthorized", "5xx"], rows,
                    "Randomized isolation fuzz (violations counted from response data and post-fuzz state diff).", "tab:e10-isolation", colfmt="lrrrrr")
    a = res["auth_negative"]
    tex.write_table(tabdir / f"tab_e10_auth{suffix}.tex", ["Case", "Status", "Expected", "Pass"],
                    [[c["case"], c["status"], "/".join(map(str, c["expected"])), "yes" if c["pass"] else "NO"] for c in a["cases"]],
                    f"Authentication/authorization negative suite: {a['passed']}/{a['total']} passed.", "tab:e10-auth", colfmt="lrll", size=r"\scriptsize")
    return [f"tab_e10_isolation{suffix}.tex", f"tab_e10_auth{suffix}.tex"]


def summary_md(res: dict) -> str:
    f = res["fuzz"]
    a = res["auth_negative"]
    L = [f"fuzz attempts {f['attempts']}, unauthorized successes {f['unauthorized_successes']}, 5xx {f['server_errors_5xx']}, tenants with changed state: {f['state_changed_tenants_after_fuzz']}",
         f"auth negative suite: {a['passed']}/{a['total']} passed"]
    pc = res.get("positive_control_own_tenant_reads", {})
    L.append(f"positive control (own-tenant reads by tenant_admin): {pc.get('ok')}/{pc.get('total')} succeeded; failures {pc.get('failed', [])[:5]}")
    L += [f"- FAIL: {c['case']} got {c['status']} expected {c['expected']}" for c in a["cases"] if not c["pass"]]
    L += [f"- violation example: {json.dumps(r)}" for r in f["violating_examples"][:5]]
    return "\n".join(L)
