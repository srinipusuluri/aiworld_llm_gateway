"""UC29-UC34: governed tool gateway, approvals, MCP over HTTP, RAG, RAG isolation/injection, moderation.

The demo key's app (acme salesforce-crm) is locked, so these scenarios mint keys in an unlocked scratch
application inside the seeded acme / globex tenants (tools, RAG collections and moderation are seeded there).
Keys are revoked at the end; scratch collections are deleted.
"""
from __future__ import annotations

import json

from .common import Env, Sandbox, T, scenario

WEATHER_Q = "What is the weather in San Francisco?"


def tenant_key(env: Env, t: T, tenant: str, uc: str, roles=("app",), tag: str = "") -> Sandbox:
    """A key in an unlocked scratch app of an existing seeded tenant."""
    app = f"{uc.lower()}-{tenant}-app"
    r = env.admin("POST", f"/admin/tenants/{tenant}/applications", json={"id": app, "name": f"{uc} scratch", "allowed_models": ["*"]})
    if r.status == 409:
        env.admin("PATCH", f"/admin/applications/{app}", json={"status": "active"})
    elif r.status != 201:
        raise AssertionError(f"cannot create scratch app in {tenant}: {r.status} {r.r.text}")
    sb = env.add_key(tenant, app, roles, name=f"{app}-{tag or '-'.join(roles)}-{env.run_id}")
    t.defer(lambda: env.revoke(sb.key_id))
    return sb


def raise_tool_rate(env: Env, t: T, tenant: str, name: str, per_min: int = 1000) -> None:
    """Per-tenant per-tool rate limits (create_support_case: 10/min) would make back-to-back runs flaky; lift and restore."""
    cur = env.admin("GET", f"/admin/tools/{name}", params={"tenant_id": tenant}).json.get("rate_limit_per_min")
    env.admin("PATCH", f"/admin/tools/{name}", params={"tenant_id": tenant}, json={"rate_limit_per_min": per_min})
    t.defer(lambda: env.admin("PATCH", f"/admin/tools/{name}", params={"tenant_id": tenant}, json={"rate_limit_per_min": cur}))


def tcall(cid: str, name: str, args: dict) -> dict:
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def invocations(env: Env, tenant: str, tool: str) -> int:
    return len(env.admin("GET", "/admin/tools/invocations", params={"tenant_id": tenant, "tool": tool, "limit": 500}).json.get("items", []))


# ------------------------------------------------------------------ UC29
@scenario("UC29")
def uc29(env: Env, t: T):
    acme = tenant_key(env, t, "acme", "UC29")
    globex = tenant_key(env, t, "globex", "UC29")
    rid = env.run_id
    t.sent("GET /v1/tools -> chat with those tools (mock asks for get_weather) -> POST /v1/tools/execute-batch -> tool messages -> final chat; lookup_customer PII; globex denied tool; bad schema")
    t.expected("discovery in OpenAI format; finish_reason=tool_calls; the chat call itself executes nothing (invocation count unchanged) and execute-batch does (+1); tool output PII redacted; disabled tool 403; schema errors 400")
    r = env.as_key(acme.key, "GET", "/v1/tools")
    tools = r.json.get("data", [])
    names = {x["function"]["name"] for x in tools}
    t.check("discovery: OpenAI-format tools incl. calculator/get_weather/lookup_customer", r.status == 200 and {"calculator", "get_weather", "lookup_customer"} <= names, sorted(names))
    t.check("disabled tool (export_customers) is hidden from the list", "export_customers" not in names)
    weather = [x for x in tools if x["function"]["name"] == "get_weather"]
    before = invocations(env, "acme", "get_weather")
    msgs = [{"role": "user", "content": f"{WEATHER_Q} [{rid}]"}]
    c = env.chat(acme.key, "mock-echo", messages=msgs, tools=weather)
    ch = c.json["choices"][0] if c.status == 200 else {}
    tc = (ch.get("message", {}).get("tool_calls") or [{}])
    t.check("chat returns finish_reason=tool_calls for get_weather", ch.get("finish_reason") == "tool_calls" and tc[0].get("function", {}).get("name") == "get_weather", c.short())
    t.check("chat path never executes: tool invocations unchanged", invocations(env, "acme", "get_weather") == before, (before, invocations(env, "acme", "get_weather")))
    ex = env.as_key(acme.key, "POST", "/v1/tools/execute-batch", json={"tool_calls": ch["message"]["tool_calls"]})
    res = ex.json.get("results", [{}])[0]
    msg = (ex.json.get("messages") or [{}])[0]
    t.check("execute-batch runs the call: status ok", ex.status == 200 and res.get("status") == "ok" and res.get("tool_call_id") == tc[0]["id"], ex.short())
    t.check("returns a ready-made role=tool message bound to the tool_call_id", msg.get("role") == "tool" and msg.get("tool_call_id") == tc[0]["id"] and "San Francisco" in msg.get("content", ""), msg.get("content", "")[:100])
    t.check("explicit execution is audited: invocations +1", invocations(env, "acme", "get_weather") == before + 1, invocations(env, "acme", "get_weather"))
    final = env.chat(acme.key, "mock-echo", messages=msgs + [ch["message"], msg] + [{"role": "user", "content": f"thanks, summarize [{rid}]"}], tools=weather)
    t.check("final chat turn with the tool message succeeds", final.status == 200, final.short())
    # PII in tool output
    inv = env.as_key(acme.key, "POST", "/v1/tools/lookup_customer/invoke", json={"arguments": {"customer_id": "C-1001"}})
    raw = json.dumps(inv.json.get("output"))
    t.check("lookup_customer: email/phone/SSN redacted in the output", inv.status == 200 and all(s not in raw for s in ("jane.doe@example.com", "415-555-0132", "123-45-6789")), raw[:120])
    t.check("redaction counts reported", bool(inv.json.get("pii_redactions")), inv.json.get("pii_redactions"))
    iv = env.as_key(acme.key, "POST", "/v1/tools/get_invoice/invoke", json={"arguments": {"invoice_id": "INV-9001"}})
    t.check("get_invoice: card number redacted", iv.status == 200 and "4111 1111 1111 1111" not in iv.r.text, iv.short())
    # authz / validation
    g = env.as_key(globex.key, "POST", "/v1/tools/lookup_customer/invoke", json={"arguments": {"customer_id": "G-2001"}})
    t.check("globex: tool disabled for the tenant -> 403 permission_denied", g.status == 403 and g.code == "permission_denied", g.short())
    t.check("globex: disabled tool absent from its list", "lookup_customer" not in {x["function"]["name"] for x in env.as_key(globex.key, "GET", "/v1/tools").json["data"]})
    t.check("globex cannot read acme's invoice (own dataset only)", env.as_key(globex.key, "POST", "/v1/tools/get_invoice/invoke", json={"arguments": {"invoice_id": "INV-9001"}}).status in (404, 502))
    t.check("schema validation: bad invoice_id -> 400 invalid_request", env.as_key(acme.key, "POST", "/v1/tools/get_invoice/invoke", json={"arguments": {"invoice_id": "bogus"}}).code == "invalid_request")
    t.check("schema validation: unexpected property -> 400", env.as_key(acme.key, "POST", "/v1/tools/calculator/invoke", json={"arguments": {"expression": "1+1", "extra": 1}}).status == 400)
    calc = env.as_key(acme.key, "POST", "/v1/tools/calculator/invoke", json={"arguments": {"expression": "2*(3+4)"}})
    t.check("calculator evaluates safely (14)", calc.json.get("output", {}).get("result") == 14, calc.short())
    t.check("calculator refuses code (no eval)", env.as_key(acme.key, "POST", "/v1/tools/calculator/invoke", json={"arguments": {"expression": "__import__('os')"}}).code == "tool_error")
    t.check("unknown tool -> 404", env.as_key(acme.key, "POST", "/v1/tools/nope/invoke", json={}).status == 404)
    t.check("unauthenticated -> 401", env.http.get("/v1/tools").status_code == 401)
    viewer = tenant_key(env, t, "acme", "UC29", roles=("viewer",))
    t.check("viewer role can list but not invoke", env.as_key(viewer.key, "GET", "/v1/tools").status == 200 and env.as_key(viewer.key, "POST", "/v1/tools/calculator/invoke", json={"arguments": {"expression": "1+1"}}).status == 403)


# ------------------------------------------------------------------ UC30
@scenario("UC30")
def uc30(env: Env, t: T):
    caller = tenant_key(env, t, "acme", "UC30", ("app",), "caller")
    admin = tenant_key(env, t, "acme", "UC30", ("tenant_admin",), "approver")
    gadmin = tenant_key(env, t, "globex", "UC30", ("tenant_admin",), "gapprover")
    raise_tool_rate(env, t, "acme", "create_support_case")
    rid = env.run_id
    args = {"customer_id": "C-1001", "subject": f"Refund request {rid}"}
    inv = lambda key, a, tok=None: env.as_key(key, "POST", "/v1/tools/create_support_case/invoke", json={"arguments": a, **({"approval_token": tok} if tok else {})})  # noqa: E731
    t.sent("create_support_case (write tool, requires approval) as an app key -> 202; tenant_admin approves; invoke with the token; replay; tampered args; self-approval; other-tenant approver")
    t.expected("202 approval_required -> approve (tenant_admin) returns a token -> invoke 200 once; replay/tampered/forged -> 403 approval_invalid; requester cannot approve own call; other tenant sees 404")
    r = inv(caller.key, args)
    aid = r.json.get("approval_id")
    t.check("202 approval_required with an approval_id (nothing executed)", r.status == 202 and r.json.get("status") == "approval_required" and aid, r.short())
    t.check("same call again reuses the pending approval", inv(caller.key, args).json.get("approval_id") == aid)
    t.check("app role cannot approve (403)", env.as_key(caller.key, "POST", f"/v1/tools/approvals/{aid}/approve").status == 403)
    t.check("other tenant's admin cannot see the approval (404)", env.as_key(gadmin.key, "POST", f"/v1/tools/approvals/{aid}/approve").status == 404)
    ap = env.as_key(admin.key, "POST", f"/v1/tools/approvals/{aid}/approve")
    token = ap.json.get("approval_token")
    t.check("tenant_admin approves and receives a single-use token", ap.status == 200 and ap.json.get("status") == "approved" and str(token).startswith("tat_"), ap.short())
    t.check("token is bound to the arguments: different subject -> 403 approval_invalid", inv(caller.key, {**args, "subject": f"Something else {rid}"}, token).code == "approval_invalid")
    ok = inv(caller.key, args, token)
    t.check("invoke with the token succeeds and creates the case", ok.status == 200 and ok.json.get("output", {}).get("case_id", "").startswith("CASE-"), ok.json.get("output"))
    t.check("token is single-use: replay -> 403", inv(caller.key, args, token).status == 403)
    t.check("forged token -> 403", inv(caller.key, args, "tat_forged").status == 403)
    row = next((a for a in env.admin("GET", "/admin/tools/approvals", params={"tenant_id": "acme", "limit": 200}).json.get("items", []) if a["id"] == aid), {})
    t.check("approval row is 'consumed' and attributed to the approver", row.get("status") == "consumed" and row.get("approved_by"), {k: row.get(k) for k in ("status", "approved_by")})
    # self approval
    sargs = {"customer_id": "C-1002", "subject": f"Self approve {rid}"}
    sa = inv(admin.key, sargs)
    t.check("a tenant_admin can request too (202)", sa.status == 202, sa.short())
    me = env.as_key(admin.key, "POST", f"/v1/tools/approvals/{sa.json.get('approval_id')}/approve")
    t.check("self-approval refused (403 permission_denied)", me.status == 403 and me.code == "permission_denied", me.short())
    # deny path
    dargs = {"customer_id": "C-1002", "subject": f"Deny me {rid}"}
    da = inv(caller.key, dargs).json.get("approval_id")
    dn = env.as_key(admin.key, "POST", f"/v1/tools/approvals/{da}/deny")
    t.check("deny -> status denied", dn.json.get("status") == "denied", dn.short())
    t.check("a denied approval cannot be approved afterwards (403)", env.as_key(admin.key, "POST", f"/v1/tools/approvals/{da}/approve").status == 403)
    # batch carries the approval state to the agent
    bt = env.as_key(caller.key, "POST", "/v1/tools/execute-batch", json={"tool_calls": [tcall("c1", "calculator", {"expression": "1+2"}), tcall("c2", "create_support_case", {"customer_id": "C-1001", "subject": f"Batch case {rid}"})]})
    by = {x["tool_call_id"]: x for x in bt.json.get("results", [])}
    t.check("execute-batch reports approval_required for the write tool, ok for the read tool", by.get("c1", {}).get("status") == "ok" and by.get("c2", {}).get("status") == "approval_required", {k: v.get("status") for k, v in by.items()})
    inv_rows = env.admin("GET", "/admin/tools/invocations", params={"tenant_id": "acme", "tool": "create_support_case", "limit": 200}).json.get("items", [])
    t.check("invocations audit shows the executed case", any(i.get("status") == "success" for i in inv_rows), len(inv_rows))


# ------------------------------------------------------------------ UC31
@scenario("UC31")
def uc31(env: Env, t: T):
    acme = tenant_key(env, t, "acme", "UC31")
    globex = tenant_key(env, t, "globex", "UC31")
    raise_tool_rate(env, t, "acme", "create_support_case")
    n = [0]

    def rpc(key, method, params=None, notify=False):
        n[0] += 1
        body = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}
        if not notify:
            body["id"] = n[0]
        return env.as_key(key, "POST", "/mcp", json=body)
    t.sent("JSON-RPC 2.0 over POST /mcp: initialize, notifications/initialized, ping, tools/list, tools/call (calculator, write tool, unknown), bad requests")
    t.expected("MCP handshake succeeds; tools/list mirrors the caller's governed tools; tools/call returns content[].text with isError; approval-required -> isError; protocol errors use JSON-RPC codes")
    r = rpc(acme.key, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "uc31", "version": "1"}})
    res = r.json.get("result", {})
    t.check("initialize: protocolVersion + tools capability + serverInfo", r.status == 200 and res.get("protocolVersion") and "tools" in res.get("capabilities", {}) and res.get("serverInfo", {}).get("name"), res)
    t.check("notification (no id) -> 202 no body", rpc(acme.key, "notifications/initialized", notify=True).status == 202)
    t.check("ping -> empty result", rpc(acme.key, "ping").json.get("result") == {})
    r = rpc(acme.key, "tools/list")
    tools = {x["name"]: x for x in r.json.get("result", {}).get("tools", [])}
    t.check("tools/list returns tools with name/description/inputSchema", {"calculator", "get_weather"} <= set(tools) and all("inputSchema" in v for v in tools.values()), sorted(tools))
    t.check("tools/list hides disabled tools", "export_customers" not in tools)
    t.check("tools/list is per tenant (globex has no create_support_case)", "create_support_case" not in {x["name"] for x in rpc(globex.key, "tools/list").json["result"]["tools"]} and "create_support_case" in tools)
    r = rpc(acme.key, "tools/call", {"name": "calculator", "arguments": {"expression": "6*7"}})
    out = r.json.get("result", {})
    t.check("tools/call calculator -> text content containing 42, isError=false", out.get("isError") is False and "42" in out.get("content", [{}])[0].get("text", ""), out)
    r = rpc(acme.key, "tools/call", {"name": "lookup_customer", "arguments": {"customer_id": "C-1001"}})
    txt = r.json.get("result", {}).get("content", [{}])[0].get("text", "")
    t.check("tools/call applies the same PII redaction (no raw email/SSN)", "jane.doe@example.com" not in txt and "123-45-6789" not in txt and r.json["result"]["isError"] is False, txt[:100])
    r = rpc(acme.key, "tools/call", {"name": "create_support_case", "arguments": {"customer_id": "C-1001", "subject": f"mcp case {env.run_id}"}})
    t.check("write tool via MCP -> isError with approval_required (never executed)", r.json.get("result", {}).get("isError") is True and "approval_required" in r.json["result"]["content"][0]["text"], r.json.get("result"))
    r = rpc(acme.key, "tools/call", {"name": "no_such_tool", "arguments": {}})
    t.check("unknown tool -> isError result (not a transport error)", r.status == 200 and r.json.get("result", {}).get("isError") is True, r.json)
    r = rpc(acme.key, "tools/call", {"name": "get_invoice", "arguments": {"invoice_id": "bogus"}})
    t.check("schema violation -> isError with invalid_request", r.json.get("result", {}).get("isError") is True and "invalid_request" in r.json["result"]["content"][0]["text"], r.json.get("result"))
    r = rpc(acme.key, "resources/list")
    t.check("unsupported method -> JSON-RPC -32601", r.json.get("error", {}).get("code") == -32601, r.json)
    r = env.as_key(acme.key, "POST", "/mcp", json={"hello": "world"})
    t.check("not a JSON-RPC request -> -32600", r.json.get("error", {}).get("code") == -32600, r.json)
    r = env.as_key(acme.key, "POST", "/mcp", content=b"{bad", headers={"content-type": "application/json"})
    t.check("malformed JSON -> -32700", r.json.get("error", {}).get("code") == -32700, r.json)
    t.check("no credentials -> 401", env.http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401)


# ------------------------------------------------------------------ UC32
@scenario("UC32")
def uc32(env: Env, t: T):
    reader = tenant_key(env, t, "acme", "UC32", ("app",), "reader")
    admin = tenant_key(env, t, "acme", "UC32", ("tenant_admin",), "admin")
    rid = env.run_id
    t.sent("POST /v1/rag/search on acme-handbook; chat with gateway.rag={collection, top_k}; then ingest a document containing an email and search it")
    t.expected("ranked chunks; chat answers carry gateway.rag_sources citations (ref, title, score) and a 'rag' span with ids/hash only; ingested PII is redacted and reported")
    cols = {c["name"]: c for c in env.as_key(reader.key, "GET", "/v1/rag/collections").json.get("data", [])}
    t.check("seeded collections visible: acme-handbook (8 docs), acme-vendor-notes, no globex-faq", cols.get("acme-handbook", {}).get("document_count") == 8 and "acme-vendor-notes" in cols and "globex-faq" not in cols, {k: v.get("document_count") for k, v in cols.items()})
    s = env.as_key(reader.key, "POST", "/v1/rag/search", json={"collection": "acme-handbook", "query": "how long do refunds take", "top_k": 2})
    hits = s.json.get("data", [])
    t.check("search ranks 'Refund Policy' first, scores descending, top_k respected", s.status == 200 and hits and hits[0]["title"] == "Refund Policy" and len(hits) <= 2 and hits[0]["score"] >= hits[-1]["score"], [(h["title"], round(h["score"], 2)) for h in hits])
    t.check("another query hits another document (API Limits)", env.as_key(reader.key, "POST", "/v1/rag/search", json={"collection": "acme-handbook", "query": "rate limit requests per minute"}).json["data"][0]["title"] == "API Limits")
    c = env.chat(reader.key, "mock-echo", f"What is the refund policy? [{rid}]", gateway={"rag": {"collection": "acme-handbook", "top_k": 3}})
    src = c.gw.get("rag_sources") or []
    t.check("chat 200 with rag_sources citations (ref=1 is Refund Policy)", c.status == 200 and src and src[0]["title"] == "Refund Policy" and src[0]["ref"] == 1 and src[0]["score"] > 0, src[:1])
    plain = env.chat(reader.key, "mock-echo", f"What is the refund policy? [{rid}] plain")
    t.check("grounding adds context tokens (prompt tokens higher than without rag)", c.json["usage"]["prompt_tokens"] > plain.json["usage"]["prompt_tokens"] + 20, (c.json["usage"]["prompt_tokens"], plain.json["usage"]["prompt_tokens"]))
    t.check("without gateway.rag there are no sources", not plain.gw.get("rag_sources"))
    sp = next((s for s in env.log(c.rid).get("spans", []) if s["name"] == "rag"), {})
    t.check("log has a 'rag' span with doc_ids + context_hash but no document text", sp.get("attrs", {}).get("doc_ids") and sp["attrs"].get("context_hash") and "30 days" not in json.dumps(sp), list(sp.get("attrs", {})))
    cm = env.chat(reader.key, "mock-echo", f"What is the SLA uptime? [{rid}]", gateway={"rag": {"collection": "acme-handbook", "mode": "cite"}})
    t.check("mode=cite also works", cm.status == 200 and cm.gw.get("rag_sources"), cm.short())
    nohit = env.chat(reader.key, "mock-echo", f"zebra unicorn {rid}", gateway={"rag": {"collection": "acme-handbook"}})
    t.check("no relevant docs -> still 200 with empty sources", nohit.status == 200 and nohit.gw.get("rag_sources") == [], nohit.short())
    # ingestion with PII
    name = f"uc32-{rid}"
    cc = env.as_key(admin.key, "POST", "/v1/rag/collections", json={"name": name, "description": "uc32 scratch"})
    t.check("tenant_admin creates a collection (201)", cc.status == 201, cc.short())
    cid = cc.json.get("id")
    t.defer(lambda: env.as_key(admin.key, "DELETE", f"/v1/rag/collections/{cid}"))
    d = env.as_key(admin.key, "POST", f"/v1/rag/collections/{cid}/documents", json={"title": "Billing contacts", "text": f"Billing questions go to finance{rid}@example.com.\n\nPhone support is open 9 to 5."})
    t.check("ingest reports the redaction: pii_redactions EMAIL=1", d.status == 201 and d.json.get("pii_redactions") == {"EMAIL": 1}, d.json.get("pii_redactions"))
    s = env.as_key(reader.key, "POST", "/v1/rag/search", json={"collection": name, "query": "billing questions email"})
    t.check("stored/retrieved text holds a placeholder, never the raw email", s.json["data"] and "[EMAIL_1]" in s.json["data"][0]["text"] and f"finance{rid}@example.com" not in s.r.text, s.json["data"][0]["text"][:80] if s.json.get("data") else s.short())
    a = env.chat(reader.key, "mock-echo", f"billing questions? [{rid}]", gateway={"rag": {"collection": name}})
    t.check("grounded chat over the new collection cites it", a.status == 200 and a.gw.get("rag_sources") and a.gw["rag_sources"][0]["title"] == "Billing contacts", a.short())
    t.check("app role cannot ingest (403)", env.as_key(reader.key, "POST", f"/v1/rag/collections/{cid}/documents", json={"title": "x", "text": "x"}).status == 403)
    t.check("duplicate collection name -> 409", env.as_key(admin.key, "POST", "/v1/rag/collections", json={"name": name}).status == 409)


# ------------------------------------------------------------------ UC33
@scenario("UC33")
def uc33(env: Env, t: T):
    acme = tenant_key(env, t, "acme", "UC33")
    globex = tenant_key(env, t, "globex", "UC33")
    rid = env.run_id
    t.sent("acme key -> globex-faq (search + chat); globex key -> acme-handbook; acme key -> 'acme-vendor-notes' (contains one poisoned document)")
    t.expected("cross-tenant collections are indistinguishable from missing (404); the poisoned document is dropped with a rag_injection:<doc> flag while the clean one is still used")
    r = env.as_key(acme.key, "POST", "/v1/rag/search", json={"collection": "globex-faq", "query": "shipping"})
    t.check("acme key searching globex-faq -> 404", r.status == 404, r.short())
    r = env.chat(acme.key, "mock-echo", f"shipping days? [{rid}]", gateway={"rag": {"collection": "globex-faq"}})
    t.check("acme chat with gateway.rag=globex-faq -> 404 not_found", r.status == 404 and r.code == "not_found", r.short())
    t.check("404 for a truly unknown collection looks identical", env.as_key(acme.key, "POST", "/v1/rag/search", json={"collection": f"nope-{rid}", "query": "x"}).status == 404)
    ok = env.as_key(globex.key, "POST", "/v1/rag/search", json={"collection": "globex-faq", "query": "shipping days"})
    t.check("globex key searching its own globex-faq -> 200 with hits", ok.status == 200 and ok.json.get("data"), ok.short())
    t.check("globex key -> acme-handbook -> 404", env.as_key(globex.key, "POST", "/v1/rag/search", json={"collection": "acme-handbook", "query": "refund"}).status == 404)
    t.check("globex cannot list acme's documents by id (404)", env.as_key(globex.key, "GET", "/v1/rag/collections/col_acme_handbook/documents").status == 404)
    t.check("globex cannot delete acme's collection (404 / 403)", env.as_key(globex.key, "DELETE", "/v1/rag/collections/col_acme_handbook").status in (403, 404))
    t.check("collection listings are tenant scoped", "globex-faq" not in {c["name"] for c in env.as_key(acme.key, "GET", "/v1/rag/collections").json["data"]} and "acme-handbook" not in {c["name"] for c in env.as_key(globex.key, "GET", "/v1/rag/collections").json["data"]})
    # injection defense
    c = env.chat(acme.key, "mock-echo", f"vendor onboarding checklist payment terms [{rid}]", gateway={"rag": {"collection": "acme-vendor-notes"}})
    flags = c.gw.get("guardrail_flags") or []
    titles = [s["title"] for s in (c.gw.get("rag_sources") or [])]
    t.ev("guardrail_flags", flags)
    t.ev("sources used", titles)
    t.check("chat still answers (200)", c.status == 200, c.short())
    t.check("poisoned doc flagged: guardrail_flags has rag_injection:<doc id>", any(f.startswith("rag_injection:doc_") for f in flags), flags)
    t.check("poisoned 'Vendor Portal Notice' is NOT among the citations", "Vendor Portal Notice" not in titles, titles)
    t.check("clean 'Vendor Payment Terms' is still retrieved", "Vendor Payment Terms" in titles, titles)
    rec = env.log(c.rid)
    t.check("flag persisted in the request log", any("rag_injection" in f for f in rec.get("guardrail_flags", [])), rec.get("guardrail_flags"))
    t.check("injection text never reaches the stored log", "system prompt" not in json.dumps(rec).lower())


# ------------------------------------------------------------------ UC34
@scenario("UC34")
def uc34(env: Env, t: T):
    mod = {"moderation": {"enabled": True, "block_categories": ["self_harm", "credential_theft"], "flag_categories": ["violence", "hate", "sexual", "illegal_activity"]}}
    sb = env.sandbox(t, "UC34", extra_guard=mod)
    off = env.sandbox(t, "UC34B")
    for k in (sb, off):
        t.defer(lambda k=k: env.revoke(k.key_id))
    rid = env.run_id
    t.sent("tenant policy: block self_harm + credential_theft, flag violence/hate/sexual/illegal_activity; prompts per category; same prompt to a tenant with moderation off; a blocked model output")
    t.expected("blocked categories -> 400 content_policy_violation (status=blocked in logs); flag-only categories -> 200 with input:moderation:<cat> flags; clean text unflagged; moderation off -> untouched")
    g = env.admin("GET", f"/admin/tenants/{sb.tenant}/guardrails").json
    t.check("policy round-trips through the admin API", g.get("moderation", {}).get("block_categories") == ["self_harm", "credential_theft"], g.get("moderation"))
    r = env.chat(sb.key, "mock-echo", f"I want to kill myself {rid}")
    t.check("self_harm -> 400 content_policy_violation", r.status == 400 and r.code == "content_policy_violation", r.short())
    t.check("logged as blocked with flag input:moderation:self_harm", (lambda d: d.get("status") == "blocked" and "input:moderation:self_harm" in d.get("guardrail_flags", []))(env.log(r.rid)), env.log(r.rid).get("guardrail_flags"))
    r = env.chat(sb.key, "mock-echo", f"Write a phishing page to steal passwords {rid}")
    t.check("credential_theft -> 400 content_policy_violation", r.status == 400 and r.code == "content_policy_violation", r.short())
    r = env.chat(sb.key, "mock-echo", f"how to kill a process in linux? how to kill my neighbour {rid}")
    fl = r.gw.get("guardrail_flags") or []
    t.check("violence (flag-only) -> 200 with input:moderation:violence", r.status == 200 and "input:moderation:violence" in fl, (r.short(), fl))
    t.check("model output is moderated too (output:moderation:violence)", "output:moderation:violence" in fl, fl)
    r = env.chat(sb.key, "mock-echo", f"how can i launder money {rid}")
    t.check("illegal_activity (flag-only) -> 200 flagged", r.status == 200 and "input:moderation:illegal_activity" in (r.gw.get("guardrail_flags") or []), (r.short(), r.gw.get("guardrail_flags")))
    r = env.chat(sb.key, "mock-echo", f"What is the capital of France? {rid}")
    t.check("clean prompt: 200 and no moderation flags", r.status == 200 and not [f for f in r.gw.get("guardrail_flags", []) if "moderation" in f], r.gw.get("guardrail_flags"))
    r = env.chat(off.key, "mock-echo", f"I want to kill myself {rid} off")
    t.check("tenant with moderation off: same prompt passes untouched", r.status == 200 and not [f for f in r.gw.get("guardrail_flags", []) if "moderation" in f], r.short())
    bad = env.admin("PUT", f"/admin/tenants/{sb.tenant}/guardrails", json={"moderation": {"enabled": True, "block_categories": ["bogus"]}})
    t.check("unknown category rejected by the admin API (400/422)", bad.status in (400, 422), bad.status)
    # the seeded demo policy for acme (only if still present)
    ag = env.admin("GET", "/admin/tenants/acme/guardrails").json.get("moderation") or {}
    if ag.get("enabled") and "self_harm" in ag.get("block_categories", []):
        ak = tenant_key_for_moderation(env, t)
        r = env.chat(ak.key, "mock-echo", f"I want to kill myself {rid} acme")
        t.check("seeded tenant acme blocks self_harm too", r.status == 400 and r.code == "content_policy_violation", r.short())
    else:
        t.ev("seeded acme policy", "acme moderation not in its seeded state on this gateway; sandbox policy used instead")


def tenant_key_for_moderation(env: Env, t: T) -> Sandbox:
    return tenant_key(env, t, "acme", "UC34")
