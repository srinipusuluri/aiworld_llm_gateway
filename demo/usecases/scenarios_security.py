"""UC09-UC11, UC19: RBAC/ABAC, tenant isolation, key lifecycle, error envelope."""
from __future__ import annotations

import json

import httpx

from .common import Env, T, scenario


@scenario("UC09", "Authorization: RBAC roles, tenant boundaries, locked policies")
def uc09(env: Env, t: T):
    a = env.sandbox(t, "UC09")
    b = env.sandbox(t, "UC09B")
    adm = env.add_key(a.tenant, a.app, ("tenant_admin",))
    view = env.add_key(a.tenant, a.app, ("viewer",))
    acme_adm = env.add_key("acme", "salesforce-crm", ("tenant_admin",), name=f"uc09-acme-admin-{env.run_id}")
    for k in (a, b, adm, view, acme_adm):
        t.defer(lambda k=k: env.revoke(k.key_id))
    t.sent("app / viewer / tenant_admin keys against admin routes, other tenant's data, premium alias, and a locked policy")
    t.expected("403s with permission_denied / tenant_access_denied / model_not_allowed; 404 for other tenants' keys; locked policy survives")
    r = env.as_key(a.key, "GET", "/admin/logs")
    t.check("app key -> /admin/logs 403 permission_denied", r.status == 403 and r.code == "permission_denied", r.short())
    r = env.as_key(a.key, "GET", "/admin/tenants")
    t.check("app key -> /admin/tenants 403", r.status == 403, r.short())
    r = env.as_key(view.key, "GET", "/admin/usage/summary")
    t.check("viewer can read usage", r.status == 200, r.short())
    r = env.as_key(view.key, "POST", "/admin/policies", json={"model_alias": "*", "rpm_limit": 5})
    t.check("viewer cannot write policies (403)", r.status == 403, r.short())
    r = env.chat(view.key, "mock-echo", "hi")
    t.check("viewer cannot invoke chat (403)", r.status == 403 and r.code == "permission_denied", r.short())
    r = env.as_key(adm.key, "GET", "/admin/logs")
    t.check("tenant_admin reads own tenant logs", r.status == 200, r.short())
    r = env.as_key(adm.key, "GET", "/admin/logs", params={"tenant_id": b.tenant})
    t.check("tenant_admin asking for another tenant -> 403 tenant_access_denied", r.status == 403 and r.code == "tenant_access_denied", r.short())
    r = env.as_key(adm.key, "POST", f"/admin/api-keys/{b.key_id}/rotate")
    t.check("tenant_admin cannot rotate another tenant's key (404, no existence leak)", r.status == 404, r.short())
    r = env.as_key(adm.key, "GET", "/admin/tenants")
    t.check("tenant_admin cannot list all tenants (platform only)", r.status == 403, r.short())
    r = env.as_key(adm.key, "POST", "/admin/api-keys", json={"name": "x", "application_id": a.app, "roles": ["platform_admin"]})
    t.check("tenant_admin cannot mint a platform_admin key", r.status in (400, 403), r.short())
    r = env.chat(env.demo_key, "premium", "hello")
    t.check("acme's app key denied the premium alias (403 model_not_allowed)", r.status == 403 and r.code == "model_not_allowed", r.short())
    eff = env.admin("GET", "/admin/policies/effective", params={"tenant_id": "acme", "alias": "premium"}).json
    t.check("effective policy explains the denial", eff.get("allowed") is False and "pol_acme_no_premium" in " ".join(eff.get("reasons", [])), eff.get("reasons"))
    r = env.as_key(acme_adm.key, "DELETE", "/admin/policies/pol_acme_no_premium")
    t.check("acme tenant_admin cannot delete the locked policy (403)", r.status == 403, r.short())
    pols = env.admin("GET", "/admin/policies", params={"tenant_id": "acme"}).json["items"]
    t.check("locked policy still present", any(p["id"] == "pol_acme_no_premium" for p in pols))
    r = env.as_key(acme_adm.key, "PATCH", "/admin/applications/salesforce-crm", json={"allowed_models": ["*"]})
    t.check("locked application allowed_models cannot be widened by tenant_admin (403)", r.status == 403, r.short())
    t.ev("denials recorded in audit", [e["action"] for e in env.admin("GET", "/admin/audit", params={"decision": "deny", "limit": 5}).json["items"]])


@scenario("UC10", "Multi-tenancy: acme and globex are isolated; impersonation is platform-admin only")
def uc10(env: Env, t: T):
    gx = env.add_key("globex", "support-bot", ("app",), name=f"uc10-globex-{env.run_id}")
    ax = env.add_key("acme", "salesforce-crm", ("tenant_admin",), name=f"uc10-acme-admin-{env.run_id}")
    t.defer(lambda: env.revoke(gx.key_id)); t.defer(lambda: env.revoke(ax.key_id))
    t.sent("one tagged call per tenant, then read logs/usage as platform admin, as acme tenant_admin, and with X-Gateway-Tenant")
    t.expected("each tenant sees only its own rows; acme's admin gets 404 for globex's log; header ignored for non-platform callers")
    ra = env.chat(env.demo_key, "mock-echo", f"acme-secret-{env.run_id}")
    rg = env.chat(gx.key, "mock-echo", f"globex-secret-{env.run_id}")
    t.check("both calls succeed", ra.status == 200 and rg.status == 200, (ra.short(), rg.short()))
    la = {i["request_id"]: i for i in env.admin("GET", "/admin/logs", params={"tenant_id": "acme", "limit": 100}).json["items"]}
    lg = {i["request_id"]: i for i in env.admin("GET", "/admin/logs", params={"tenant_id": "globex", "limit": 100}).json["items"]}
    t.check("acme log list has acme's call and not globex's", ra.rid in la and rg.rid not in la)
    t.check("globex log list has globex's call and not acme's", rg.rid in lg and ra.rid not in lg)
    t.check("rows carry their own tenant_id", la[ra.rid]["tenant_id"] == "acme" and lg[rg.rid]["tenant_id"] == "globex")
    mine = env.as_key(ax.key, "GET", "/admin/logs", params={"limit": 200}).json["items"]
    t.check("acme tenant_admin sees only acme rows", mine and {i["tenant_id"] for i in mine} == {"acme"}, {i["tenant_id"] for i in mine})
    r = env.as_key(ax.key, "GET", f"/admin/logs/{rg.rid}")
    t.check("acme tenant_admin cannot fetch globex's log detail (404)", r.status == 404, r.short())
    sa = env.admin("GET", "/admin/usage/summary", params={"tenant_id": "acme", "group_by": "application"}).json
    sg = env.admin("GET", "/admin/usage/summary", params={"tenant_id": "globex", "group_by": "application"}).json
    t.ev("usage apps", {"acme": [s["key"] for s in sa["series"]], "globex": [s["key"] for s in sg["series"]]})
    t.check("usage series never mix applications across tenants", all(s["key"] != "support-bot" for s in sa["series"]) and all(s["key"] != "salesforce-crm" for s in sg["series"]))
    r = env.chat(env.demo_key, "mock-echo", f"header-attack-{env.run_id}", headers={"X-Gateway-Tenant": "globex"})
    t.check("X-Gateway-Tenant ignored for an app key (call stays in acme)", r.status in (200,) and env.log(r.rid).get("tenant_id") == "acme", env.log(r.rid).get("tenant_id"))
    r = env.admin("GET", "/admin/logs", tenant="globex", params={"limit": 100})
    t.check("platform admin + X-Gateway-Tenant scopes to globex", r.status == 200 and {i["tenant_id"] for i in r.json["items"]} == {"globex"}, r.short())
    aud = env.admin("GET", "/admin/audit", params={"limit": 50}).json["items"]
    t.check("impersonation is audited", any(e["action"] == "impersonate" for e in aud), [e["action"] for e in aud][:6])


@scenario("UC11", "API key lifecycle: create -> secret once -> use -> rotate -> revoke")
def uc11(env: Env, t: T):
    sb = env.sandbox(t, "UC11")
    t.defer(lambda: env.revoke(sb.key_id))
    t.sent("POST /admin/api-keys, use it, POST .../rotate, use old + new, DELETE, use again")
    t.expected("secret only in create/rotate responses; old key 401 key_revoked after rotate; revoked key 401 key_revoked; audit trail")
    r = env.admin("POST", "/admin/api-keys", json={"name": f"uc11-{env.run_id}", "application_id": sb.app, "tenant_id": sb.tenant, "expires_in_days": 30})
    t.check("create -> 201 with one-time secret", r.status == 201 and r.json["secret"].startswith("sk-gw-"), r.short())
    k1, kid = r.json["secret"], r.json["key"]["id"]
    t.check("key expiry set", r.json["key"]["expires_at"] is not None, r.json["key"]["expires_at"])
    lst = env.admin("GET", "/admin/api-keys", params={"tenant_id": sb.tenant, "limit": 200})
    t.check("secret / hash never in list responses", k1 not in lst.r.text and "key_hash" not in lst.r.text)
    t.check("new key works", env.chat(k1, "mock-echo", "hello").status == 200)
    r = env.admin("POST", f"/admin/api-keys/{kid}/rotate")
    k2, kid2 = r.json["secret"], r.json["key"]["id"]
    t.check("rotate -> new secret", r.status == 200 and k2 != k1 and kid2 != kid, r.short())
    r = env.chat(k1, "mock-echo", "hello")
    t.check("old key -> 401 key_revoked", r.status == 401 and r.code == "key_revoked", r.short())
    t.check("rotated key works", env.chat(k2, "mock-echo", "hello").status == 200)
    t.check("revoke -> 200", env.admin("DELETE", f"/admin/api-keys/{kid2}").status == 200)
    r = env.chat(k2, "mock-echo", "hello")
    t.check("revoked key -> 401 key_revoked", r.status == 401 and r.code == "key_revoked", r.short())
    st = {k["id"]: k["status"] for k in env.admin("GET", "/admin/api-keys", params={"tenant_id": sb.tenant, "limit": 200}).json["items"]}
    t.check("both keys show status=revoked", st.get(kid) == "revoked" and st.get(kid2) == "revoked", {kid: st.get(kid), kid2: st.get(kid2)})
    aud = env.admin("GET", "/admin/audit", params={"limit": 200}).json["items"]
    seen = {e["action"] for e in aud if kid in e["resource"] or kid2 in e["resource"]}
    t.check("audit has keys:create / keys:rotate / keys:revoke for these keys", {"keys:create", "keys:rotate", "keys:revoke"} <= seen, sorted(seen))


@scenario("UC19", "Error handling: one consistent error envelope, no leaks")
def uc19(env: Env, t: T):
    t.sent("missing key, bad key, ambiguous creds, malformed JSON, missing messages, bad temperature, unknown model, wrong method, unknown path")
    t.expected("{error:{message,type,code,param,request_id}} with the right HTTP status and a request_id matching X-Request-ID")
    url, hdr = "/v1/chat/completions", {"X-API-Key": env.demo_key}
    good = {"model": "mock-echo", "messages": [{"role": "user", "content": "hi"}]}
    c = env.http
    cases = [
        ("missing credentials", c.post(url, json=good), 401, "missing_credentials"),
        ("bad api key", c.post(url, json=good, headers={"X-API-Key": "sk-gw-nope"}), 401, "invalid_api_key"),
        ("ambiguous creds", c.post(url, json=good, headers={**hdr, "Authorization": "Bearer abc.def.ghi"}), 401, "ambiguous_credentials"),
        ("malformed JSON", c.post(url, content=b"{not json", headers={**hdr, "Content-Type": "application/json"}), 400, "invalid_request"),
        ("missing messages", c.post(url, json={"model": "mock-echo"}, headers=hdr), 400, "invalid_request"),
        ("temperature out of range", c.post(url, json={**good, "temperature": 9}, headers=hdr), 400, "invalid_request"),
        ("unknown model", c.post(url, json={**good, "model": "no-such-model"}, headers=hdr), 404, "model_not_found"),
        ("wrong method", c.get(url, headers=hdr), 405, "invalid_request"),
        ("unknown path", c.get("/v1/nope", headers=hdr), 404, None),
    ]
    for label, resp, status, code in cases:
        j = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        e = j.get("error", {})
        ok = (resp.status_code == status and (code is None or e.get("code") == code)
              and {"message", "type", "code", "param", "request_id"} <= set(e)
              and e.get("request_id") == resp.headers.get("x-request-id"))
        t.check(f"{label}: {status} {code or ''}", ok, f"{resp.status_code} {e.get('code')} type={e.get('type')}")
    blob = " ".join(r.text for _, r, _, _ in cases)
    t.check("no stack traces or internals leak", "Traceback" not in blob and 'File "' not in blob)
