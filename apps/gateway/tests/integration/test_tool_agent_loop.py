"""Tool Gateway end-to-end: governed agent loop, approvals, authz, SSRF, limits, audit."""
from __future__ import annotations

import json

import httpx
import pytest

from gateway.storage.seed import create_api_key
from gateway.tools import ssrf


def H(key: str) -> dict:
    return {"X-API-Key": key}


@pytest.fixture
async def admin_key(store, settings):
    _, raw = await create_api_key(store, settings, tenant_id="acme",
                                  application_id="salesforce-crm", name="ta",
                                  roles=["tenant_admin"])
    return raw


@pytest.fixture
async def globex_key(store, settings):
    _, raw = await create_api_key(store, settings, tenant_id="globex",
                                  application_id="support-bot", name="g", roles=["app"])
    return raw


def call(cid, name, args):
    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


async def test_governed_agent_loop(client, demo_api_key):
    # 1. discover tools in OpenAI format and hand them straight to chat
    r = await client.get("/v1/tools", headers=H(demo_api_key))
    assert r.status_code == 200
    tools = r.json()["data"]
    names = {t["function"]["name"] for t in tools}
    assert {"calculator", "get_weather", "create_support_case"} <= names
    assert "export_customers" not in names  # disabled tools are hidden
    weather = [t for t in tools if t["function"]["name"] == "get_weather"]

    # 2. model asks for a tool call (chat pipeline does not execute it)
    msgs = [{"role": "user", "content": "What is the weather in SF?"}]
    r = await client.post("/v1/chat/completions", headers=H(demo_api_key),
                          json={"model": "mock-echo", "messages": msgs, "tools": weather})
    assert r.status_code == 200, r.text
    choice = r.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    tool_calls = choice["message"]["tool_calls"]

    # 3. client executes them through the Tool Gateway
    r = await client.post("/v1/tools/execute-batch", headers=H(demo_api_key),
                          json={"tool_calls": tool_calls})
    assert r.status_code == 200, r.text
    res = r.json()["results"][0]
    assert res["status"] == "ok" and res["tool_call_id"] == tool_calls[0]["id"]
    tool_msg = r.json()["messages"][0]
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == tool_calls[0]["id"]
    assert "San Francisco" in tool_msg["content"]

    # 4. append tool messages, final chat call
    msgs += [choice["message"], tool_msg]
    r = await client.post("/v1/chat/completions", headers=H(demo_api_key),
                          json={"model": "mock-echo", "messages": msgs, "tools": weather})
    assert r.status_code == 200, r.text


async def test_chat_pipeline_never_executes_tools(client, demo_api_key, store):
    tools = (await client.get("/v1/tools", headers=H(demo_api_key))).json()["data"]
    await client.post("/v1/chat/completions", headers=H(demo_api_key), json={
        "model": "mock-echo", "tools": [t for t in tools if t["function"]["name"] == "get_weather"],
        "messages": [{"role": "user", "content": "weather please"}]})
    assert await store.tools.list_invocations("acme") == []


async def test_output_pii_redacted(client, demo_api_key):
    r = await client.post("/v1/tools/lookup_customer/invoke", headers=H(demo_api_key),
                          json={"arguments": {"customer_id": "C-1001"}})
    assert r.status_code == 200, r.text
    raw = json.dumps(r.json()["output"])
    for secret in ("jane.doe@example.com", "415-555-0132", "123-45-6789"):
        assert secret not in raw
    assert r.json()["pii_redactions"]
    r = await client.post("/v1/tools/get_invoice/invoke", headers=H(demo_api_key),
                          json={"arguments": {"invoice_id": "INV-9001"}})
    assert "4111 1111 1111 1111" not in r.text


async def test_schema_validation_400(client, demo_api_key):
    r = await client.post("/v1/tools/get_invoice/invoke", headers=H(demo_api_key),
                          json={"arguments": {"invoice_id": "bogus"}})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
    r = await client.post("/v1/tools/calculator/invoke", headers=H(demo_api_key),
                          json={"arguments": {"expression": "1+1", "extra": 1}})
    assert r.status_code == 400
    r = await client.post("/v1/tools/calculator/invoke", headers=H(demo_api_key),
                          json={"arguments": {"expression": "__import__('os')"}})
    assert r.status_code == 502 and r.json()["error"]["code"] == "tool_error"
    r = await client.post("/v1/tools/calculator/invoke", headers=H(demo_api_key),
                          json={"arguments": {"expression": "2*(3+4)"}})
    assert r.json()["output"]["result"] == 14


async def test_unknown_tool_404(client, demo_api_key):
    r = await client.post("/v1/tools/nope/invoke", headers=H(demo_api_key), json={})
    assert r.status_code == 404


async def test_approval_flow(client, demo_api_key, admin_key, store):
    args = {"customer_id": "C-1001", "subject": "Refund request"}
    r = await client.post("/v1/tools/create_support_case/invoke", headers=H(demo_api_key),
                          json={"arguments": args})
    assert r.status_code == 202, r.text
    aid = r.json()["approval_id"]
    assert r.json()["status"] == "approval_required"
    # repeat request reuses the pending approval
    r2 = await client.post("/v1/tools/create_support_case/invoke", headers=H(demo_api_key),
                           json={"arguments": args})
    assert r2.json()["approval_id"] == aid
    # the app role cannot approve; the requester cannot approve its own call
    r = await client.post(f"/v1/tools/approvals/{aid}/approve", headers=H(demo_api_key))
    assert r.status_code == 403
    # a tenant admin approves
    r = await client.post(f"/v1/tools/approvals/{aid}/approve", headers=H(admin_key))
    assert r.status_code == 200, r.text
    token = r.json()["approval_token"]
    # token bound to arguments
    r = await client.post("/v1/tools/create_support_case/invoke", headers=H(demo_api_key),
                          json={"arguments": {**args, "subject": "Something else"},
                                "approval_token": token})
    assert r.status_code == 403 and r.json()["error"]["code"] == "approval_invalid"
    # valid use succeeds exactly once
    r = await client.post("/v1/tools/create_support_case/invoke", headers=H(demo_api_key),
                          json={"arguments": args, "approval_token": token})
    assert r.status_code == 200, r.text
    assert r.json()["output"]["case_id"].startswith("CASE-")
    r = await client.post("/v1/tools/create_support_case/invoke", headers=H(demo_api_key),
                          json={"arguments": args, "approval_token": token})
    assert r.status_code == 403
    # bogus token
    r = await client.post("/v1/tools/create_support_case/invoke", headers=H(demo_api_key),
                          json={"arguments": args, "approval_token": "tat_fake"})
    assert r.status_code == 403
    rows = await store.tools.list_approvals("acme")
    assert rows[0]["status"] == "consumed"


async def test_approval_other_tenant_cannot_approve(client, demo_api_key, store, settings):
    r = await client.post("/v1/tools/create_support_case/invoke", headers=H(demo_api_key),
                          json={"arguments": {"customer_id": "C-1", "subject": "abc"}})
    aid = r.json()["approval_id"]
    _, other = await create_api_key(store, settings, tenant_id="globex",
                                    application_id="support-bot", name="x",
                                    roles=["tenant_admin"])
    r = await client.post(f"/v1/tools/approvals/{aid}/approve", headers=H(other))
    assert r.status_code == 404


async def test_approval_deny(client, demo_api_key, admin_key):
    r = await client.post("/v1/tools/create_support_case/invoke", headers=H(demo_api_key),
                          json={"arguments": {"customer_id": "C-1", "subject": "deny me"}})
    aid = r.json()["approval_id"]
    r = await client.post(f"/v1/tools/approvals/{aid}/deny", headers=H(admin_key))
    assert r.json()["status"] == "denied"
    r = await client.post(f"/v1/tools/approvals/{aid}/approve", headers=H(admin_key))
    assert r.status_code == 403


async def test_batch_with_approval_and_errors(client, demo_api_key):
    r = await client.post("/v1/tools/execute-batch", headers=H(demo_api_key), json={"tool_calls": [
        call("c1", "calculator", {"expression": "1+2"}),
        call("c2", "create_support_case", {"customer_id": "C-1", "subject": "batch case"}),
        call("c3", "get_invoice", {"invoice_id": "nope"}),
        call("c4", "missing_tool", {}),
        {"id": "c5", "type": "function", "function": {"name": "calculator",
                                                      "arguments": "{not json"}}]})
    assert r.status_code == 200
    by_id = {x["tool_call_id"]: x for x in r.json()["results"]}
    assert by_id["c1"]["status"] == "ok"
    assert by_id["c2"]["status"] == "approval_required" and by_id["c2"]["approval_id"]
    assert by_id["c3"]["error"]["code"] == "invalid_request"
    assert by_id["c4"]["error"]["http_status"] == 404
    assert by_id["c5"]["status"] == "error"
    assert [m["tool_call_id"] for m in r.json()["messages"]] == ["c1", "c2", "c3", "c4", "c5"]


async def test_denied_for_app_role_by_allow_list(client, demo_api_key, admin_key):
    r = await client.put("/admin/tools/lookup_customer/allow-list", headers=H(admin_key),
                         json={"allowed_roles": ["developer"], "allowed_apps": []})
    assert r.status_code == 200, r.text
    r = await client.post("/v1/tools/lookup_customer/invoke", headers=H(demo_api_key),
                          json={"arguments": {"customer_id": "C-1001"}})
    assert r.status_code == 403
    names = {t["function"]["name"] for t in
             (await client.get("/v1/tools", headers=H(demo_api_key))).json()["data"]}
    assert "lookup_customer" not in names
    assert (await client.get("/v1/tools/lookup_customer", headers=H(demo_api_key))
            ).status_code == 404
    # app allow-list
    await client.put("/admin/tools/get_weather/allow-list", headers=H(admin_key),
                     json={"allowed_roles": [], "allowed_apps": ["other-app"]})
    r = await client.post("/v1/tools/get_weather/invoke", headers=H(demo_api_key),
                          json={"arguments": {"city": "Paris"}})
    assert r.status_code == 403


async def test_viewer_cannot_invoke(client, store, settings):
    _, v = await create_api_key(store, settings, tenant_id="acme",
                                application_id="salesforce-crm", name="v", roles=["viewer"])
    assert (await client.get("/v1/tools", headers=H(v))).status_code == 200
    r = await client.post("/v1/tools/calculator/invoke", headers=H(v),
                          json={"arguments": {"expression": "1+1"}})
    assert r.status_code == 403


async def test_disabled_tool(client, demo_api_key, globex_key):
    r = await client.post("/v1/tools/export_customers/invoke", headers=H(demo_api_key), json={})
    assert r.status_code == 403
    # globex has create_support_case and lookup_customer disabled
    r = await client.post("/v1/tools/lookup_customer/invoke", headers=H(globex_key),
                          json={"arguments": {"customer_id": "G-2001"}})
    assert r.status_code == 403
    names = {t["function"]["name"] for t in
             (await client.get("/v1/tools", headers=H(globex_key))).json()["data"]}
    assert "create_support_case" not in names and "calculator" in names


async def test_tenant_isolation(client, demo_api_key, globex_key, admin_key):
    r = await client.post("/v1/tools/get_invoice/invoke", headers=H(globex_key),
                          json={"arguments": {"invoice_id": "INV-9001"}})  # acme invoice
    assert r.status_code == 502  # not found in globex dataset
    # registry changes in acme do not leak to globex
    await client.post("/admin/tools", headers=H(admin_key), json={
        "name": "acme_only", "kind": "builtin", "config": {"impl": "calculator"},
        "input_schema": {"type": "object"}})
    assert (await client.get("/v1/tools/acme_only", headers=H(demo_api_key))
            ).status_code == 200
    assert (await client.get("/v1/tools/acme_only", headers=H(globex_key))).status_code == 404
    # tenant admin cannot manage another tenant's registry
    r = await client.get("/admin/tools?tenant_id=globex", headers=H(admin_key))
    assert r.status_code == 403
    # approvals are tenant scoped
    assert all(a["tenant_id"] == "acme" for a in (await client.get(
        "/admin/tools/approvals", headers=H(admin_key))).json()["items"])


async def test_rate_limit(client, demo_api_key, admin_key):
    await client.patch("/admin/tools/calculator", headers=H(admin_key),
                       json={"rate_limit_per_min": 2})
    codes = []
    for _ in range(4):
        r = await client.post("/v1/tools/calculator/invoke", headers=H(demo_api_key),
                              json={"arguments": {"expression": "1+1"}})
        codes.append(r.status_code)
    assert codes == [200, 200, 429, 429]
    assert "retry-after" in {k.lower() for k in r.headers}


async def test_ssrf_blocked_for_http_tools(client, demo_api_key, admin_key):
    base = {"kind": "http", "input_schema": {"type": "object"}}
    for url in ("http://example.com/x", "https://127.0.0.1/", "https://169.254.169.254/",
                "https://localhost/"):
        r = await client.post("/admin/tools", headers=H(admin_key), json={
            **base, "name": "bad_tool", "config": {"url": url}})
        assert r.status_code == 400, url
    # DNS that resolves to a private IP is blocked at invoke time
    r = await client.post("/admin/tools", headers=H(admin_key), json={
        **base, "name": "rebind", "config": {"url": "https://rebind.example.com/{q}"},
        "input_schema": {"type": "object", "properties": {"q": {"type": "string"}}}})
    assert r.status_code == 201, r.text
    import gateway.tools.ssrf as s

    async def private(host):
        return ["10.0.0.7"]
    orig = s.resolve_host
    s.resolve_host = private
    try:
        r = await client.post("/v1/tools/rebind/invoke", headers=H(demo_api_key),
                              json={"arguments": {"q": "a"}})
    finally:
        s.resolve_host = orig
    assert r.status_code == 403 and r.json()["error"]["code"] == "ssrf_blocked"


async def test_http_tool_success_with_secret_and_literal_secret_rejected(
        client, app, demo_api_key, admin_key, admin_token, monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"owner": "ops", "mail": "boss@example.com"})

    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def public(host):
        return ["93.184.216.34"]
    monkeypatch.setattr(ssrf, "resolve_host", public)
    monkeypatch.setenv("TOOL_SECRET_ACME_DEMO", "s3cret")
    cfg = {"url": "https://api.example.com/v1/{item}", "method": "GET",
           "allowed_hosts": ["api.example.com"],
           "headers": {"Authorization": {"env": "TOOL_SECRET_ACME_DEMO", "prefix": "Bearer "}}}
    schema = {"type": "object", "required": ["item"], "properties": {"item": {"type": "string"}}}
    # secret-bearing tools are platform_admin-only (a tenant_admin gets 403)
    r = await client.post("/admin/tools", headers=H(admin_key), json={
        "name": "ext_api", "kind": "http", "config": cfg, "input_schema": schema})
    assert r.status_code == 403, r.text
    r = await client.post("/admin/tools?tenant_id=acme",
                          headers={"Authorization": f"Bearer {admin_token}"}, json={
        "name": "ext_api", "kind": "http", "config": cfg, "input_schema": schema,
        "tenant_id": "acme"})
    assert r.status_code == 201, r.text
    r = await client.post("/v1/tools/ext_api/invoke", headers=H(demo_api_key),
                          json={"arguments": {"item": "../a b"}})
    assert r.status_code == 200, r.text
    assert seen["auth"] == "Bearer s3cret"
    assert "..%2Fa%20b" in seen["url"]  # path param is percent-encoded
    assert "boss@example.com" not in r.text  # redacted
    assert "s3cret" not in json.dumps((await client.get(
        "/admin/tools/ext_api", headers=H(admin_key))).json())
    # secrets must be references, and only TOOL_SECRET_* env names
    for headers in ({"Authorization": "Bearer literal"},
                    {"Authorization": {"env": "JWT_SECRET"}}):
        r = await client.post("/admin/tools", headers=H(admin_key), json={
            "name": "leaky", "kind": "http", "input_schema": {"type": "object"},
            "config": {"url": "https://api.example.com/", "headers": headers}})
        assert r.status_code == 400


async def test_output_cap(client, demo_api_key, admin_key, app, monkeypatch):
    from gateway.tools import builtin

    async def big(args, ctx):
        return {"blob": "x" * 50_000}
    monkeypatch.setitem(builtin.IMPLS, "calculator", big)
    r = await client.post("/v1/tools/calculator/invoke", headers=H(demo_api_key),
                          json={"arguments": {"expression": "1"}})
    assert r.json()["truncated"] is True and len(r.text) < 20_000


async def test_audit_and_invocation_rows(client, demo_api_key, admin_key, store):
    await client.post("/v1/tools/calculator/invoke", headers=H(demo_api_key),
                      json={"arguments": {"expression": "6*7"}})
    await client.post("/v1/tools/calculator/invoke", headers=H(demo_api_key),
                      json={"arguments": {"expression": ""}})
    await client.post("/v1/tools/lookup_customer/invoke", headers=H(demo_api_key),
                      json={"arguments": {"customer_id": "C-1001"}})
    inv = (await client.get("/admin/tools/invocations?tool=calculator",
                            headers=H(admin_key))).json()["items"]
    assert {i["status"] for i in inv} == {"success", "invalid"}
    assert all(len(i["args_hash"]) == 64 and i["request_id"] for i in inv)
    assert "6*7" not in json.dumps(inv)  # raw arguments are never stored
    pii = (await client.get("/admin/tools/invocations?tool=lookup_customer",
                            headers=H(admin_key))).json()["items"][0]
    assert pii["pii_redactions"]
    page, _ = await store.audit.list("acme", limit=100)
    mine = [a for a in page if a.action == "tools:invoke"]
    assert len(mine) >= 3 and all("args_hash=" in a.reason for a in mine)
    assert "6*7" not in " ".join(a.reason + a.resource for a in page)
    assert {a.decision for a in mine} == {"allow", "deny"}


async def test_mcp_endpoint(client, demo_api_key):
    def rpc(method, params=None, id_=1):
        return client.post("/mcp", headers=H(demo_api_key),
                           json={"jsonrpc": "2.0", "id": id_, "method": method,
                                 "params": params or {}})
    r = await rpc("initialize", {"protocolVersion": "2025-03-26"})
    assert r.json()["result"]["serverInfo"]["name"]
    assert "tools" in r.json()["result"]["capabilities"]
    r = await rpc("tools/list")
    tools = {t["name"]: t for t in r.json()["result"]["tools"]}
    assert "calculator" in tools and "inputSchema" in tools["calculator"]
    r = await rpc("tools/call", {"name": "calculator", "arguments": {"expression": "2+2"}})
    res = r.json()["result"]
    assert res["isError"] is False and '"result": 4' in res["content"][0]["text"]
    r = await rpc("tools/call", {"name": "create_support_case",
                                 "arguments": {"customer_id": "C-1", "subject": "mcp case"}})
    assert r.json()["result"]["isError"] is True
    assert "approval_required" in r.json()["result"]["content"][0]["text"]
    r = await rpc("tools/call", {"name": "calculator", "arguments": {}})
    assert r.json()["result"]["isError"] is True
    assert (await rpc("nope")).json()["error"]["code"] == -32601
    r = await client.post("/mcp", headers=H(demo_api_key),
                          json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status_code == 202
    r = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401


async def test_admin_crud(client, admin_key, demo_api_key):
    r = await client.post("/admin/tools", headers=H(demo_api_key), json={"name": "x_tool"})
    assert r.status_code == 403  # app lacks tools:manage
    r = await client.post("/admin/tools", headers=H(admin_key), json={
        "name": "calc2", "description": "d", "kind": "builtin", "config": {"impl": "calculator"},
        "input_schema": {"type": "object", "properties": {"expression": {"type": "string"}}}})
    assert r.status_code == 201
    assert (await client.post("/admin/tools", headers=H(admin_key), json={
        "name": "calc2"})).status_code == 409
    assert (await client.post("/admin/tools", headers=H(admin_key), json={
        "name": "bad", "config": {"impl": "os_system"}})).status_code == 400
    assert (await client.post("/admin/tools", headers=H(admin_key), json={
        "name": "approvals"})).status_code == 400
    assert (await client.post("/admin/tools/calc2/disable", headers=H(admin_key))
            ).json()["enabled"] is False
    assert (await client.post("/admin/tools/calc2/enable", headers=H(admin_key))
            ).json()["enabled"] is True
    assert (await client.delete("/admin/tools/calc2", headers=H(admin_key))).status_code == 200
    assert (await client.get("/admin/tools/calc2", headers=H(admin_key))).status_code == 404


async def test_platform_admin_via_impersonation(client, admin_token):
    h = {"Authorization": f"Bearer {admin_token}", "X-Gateway-Tenant": "acme"}
    r = await client.get("/admin/tools", headers=h)
    assert r.status_code == 200 and len(r.json()["items"]) == 7
    r = await client.get("/admin/tools/invocations", headers={
        "Authorization": f"Bearer {admin_token}"})
    assert r.status_code == 200
