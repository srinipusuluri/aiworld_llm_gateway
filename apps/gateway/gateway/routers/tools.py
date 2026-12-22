"""Tool Gateway: governed tool registry + invoke/approve/batch/MCP endpoints + admin CRUD.

The chat pipeline NEVER executes tools. A trusted client/agent calls these endpoints on
purpose, with its own credentials, after the model returned `tool_calls`.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ..auth.dependencies import get_current_identity
from ..authz import require
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..deps import require_ready
from ..limits.errors import LimitError
from ..tools import builtin
from ..tools.service import (
    ToolService,
    caller_allowed,
    check_secret_binding,
    public_record,
    secret_header_envs,
    to_openai,
    validate_definition,
)
from .admin_common import conflict, invalid, log_action, need_tenant, not_found, rid, store_of

router = APIRouter(tags=["tools"], dependencies=[Depends(require_ready)])

Reader = Annotated[Identity, Depends(require("tools:read"))]
Invoker = Annotated[Identity, Depends(require("tools:invoke"))]
Approver = Annotated[Identity, Depends(require("tools:approve"))]
Manager = Annotated[Identity, Depends(require("tools:manage"))]

MAX_BATCH = 16
ROLES = {"platform_admin", "tenant_admin", "developer", "app", "viewer"}


def _svc(request: Request) -> ToolService:
    return ToolService(request.app)


def _ser(d: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in d.items()}


# ================================================================== data plane
@router.get("/v1/tools")
async def list_tools(request: Request, identity: Reader):
    recs = await store_of(request).tools.list(identity.effective_tenant_id, enabled_only=True)
    return {"object": "list",
            "data": [to_openai(r) for r in recs if caller_allowed(identity, r)[0]]}


@router.get("/v1/tools/{name}")
async def get_tool(name: str, request: Request, identity: Reader):
    rec = await store_of(request).tools.get(identity.effective_tenant_id, name)
    if rec is None or not caller_allowed(identity, rec)[0]:
        raise not_found("Tool")
    return to_openai(rec)


class InvokeIn(BaseModel):
    arguments: Any = Field(default_factory=dict)
    approval_token: str | None = None


@router.post("/v1/tools/{name}/invoke")
async def invoke_tool(name: str, body: InvokeIn, request: Request, identity: Invoker):
    out = await _svc(request).invoke(identity, name, body.arguments, body.approval_token,
                                     rid(request))
    return JSONResponse(out["body"], status_code=out["http_status"])


class BatchIn(BaseModel):
    tool_calls: list[dict[str, Any]] = Field(min_length=1)
    approval_tokens: dict[str, str] = Field(default_factory=dict)  # tool_call_id -> token


async def _run_call(svc: ToolService, identity: Identity, call: dict, tokens: dict[str, str],
                    request_id: str | None) -> dict:
    cid = str(call.get("id", ""))
    fn = call.get("function") or {}
    name = str(fn.get("name", ""))
    result: dict[str, Any]
    try:
        raw = fn.get("arguments", "{}")
        try:
            args = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            raise GatewayError("invalid_request", "Tool arguments are not valid JSON") from None
        out = await svc.invoke(identity, name, args, tokens.get(cid), request_id)
        body = out["body"]
        if out["http_status"] == 202:
            result = {"status": "approval_required", "approval_id": body["approval_id"]}
            content = {"status": "approval_required", "approval_id": body["approval_id"],
                       "message": "Awaiting human approval; do not assume the action happened."}
        else:
            result = {"status": "ok", "truncated": body["truncated"],
                      "pii_redactions": body["pii_redactions"]}
            content = body["output"]
    except GatewayError as exc:
        result = {"status": "error", "error": {"code": exc.code, "message": exc.message,
                                               "http_status": exc.status}}
        content = {"error": {"code": exc.code, "message": exc.message}}
    return {"tool_call_id": cid, "name": name, **result,
            "message": {"role": "tool", "tool_call_id": cid,
                        "content": json.dumps(content, default=str)}}


@router.post("/v1/tools/execute-batch")
async def execute_batch(body: BatchIn, request: Request, identity: Invoker):
    if len(body.tool_calls) > MAX_BATCH:
        raise invalid(f"at most {MAX_BATCH} tool_calls per batch")
    svc, request_id = _svc(request), rid(request)
    results = [await _run_call(svc, identity, c, body.approval_tokens, request_id)
               for c in body.tool_calls]
    return {"object": "tool_results", "results": results,
            "messages": [r["message"] for r in results]}


@router.post("/v1/tools/approvals/{approval_id}/approve")
async def approve(approval_id: str, request: Request, identity: Approver):
    return await _svc(request).decide(identity, approval_id, True, rid(request))


@router.post("/v1/tools/approvals/{approval_id}/deny")
async def deny(approval_id: str, request: Request, identity: Approver):
    return await _svc(request).decide(identity, approval_id, False, rid(request))


# ================================================================== MCP (JSON-RPC over HTTP)
MCP_PROTOCOL = "2025-03-26"


def _rpc_err(id_: Any, code: int, msg: str) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": msg}}


@router.post("/mcp")
async def mcp_endpoint(request: Request,
                       identity: Annotated[Identity, Depends(get_current_identity)]):
    try:
        msg = await request.json()
    except ValueError:
        return JSONResponse(_rpc_err(None, -32700, "Parse error"))
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
        return JSONResponse(_rpc_err(None, -32600, "Invalid Request"))
    id_, method = msg.get("id"), msg["method"]
    params = msg.get("params") or {}
    if "id" not in msg:  # notification
        return Response(status_code=202)
    engine = request.app.state.engine
    if method == "initialize":
        return JSONResponse({"jsonrpc": "2.0", "id": id_, "result": {
            "protocolVersion": MCP_PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "llm-gateway-tools", "version": "1.0"}}})
    if method == "ping":
        return JSONResponse({"jsonrpc": "2.0", "id": id_, "result": {}})
    if method == "tools/list":
        d = engine.check_permission(identity, "tools:read")
        if not d.allowed:
            raise GatewayError("permission_denied", "Permission 'tools:read' required")
        recs = await store_of(request).tools.list(identity.effective_tenant_id,
                                                  enabled_only=True)
        tools = [{"name": r["name"], "description": r["description"],
                  "inputSchema": r["input_schema"] or {"type": "object"}}
                 for r in recs if caller_allowed(identity, r)[0]]
        return JSONResponse({"jsonrpc": "2.0", "id": id_, "result": {"tools": tools}})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if not isinstance(name, str):
            return JSONResponse(_rpc_err(id_, -32602, "params.name is required"))
        token = (params.get("_meta") or {}).get("approval_token")
        try:
            out = await _svc(request).invoke(identity, name, args, token, rid(request))
            body = out["body"]
            is_error = out["http_status"] == 202
            text = json.dumps(body if is_error else body["output"], default=str)
            result = {"content": [{"type": "text", "text": text}], "isError": is_error}
        except GatewayError as exc:
            if (exc.code in ("rate_limit_exceeded",) or exc.status in (401,)
                    or isinstance(exc, LimitError)):
                raise
            result = {"content": [{"type": "text", "text": json.dumps(
                {"error": {"code": exc.code, "message": exc.message}})}], "isError": True}
        return JSONResponse({"jsonrpc": "2.0", "id": id_, "result": result})
    return JSONResponse(_rpc_err(id_, -32601, f"Method not found: {method}"))


# ================================================================== admin
class ToolIn(BaseModel):
    tenant_id: str | None = None
    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    kind: str = "builtin"
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    allowed_roles: list[str] = Field(default_factory=list)
    allowed_apps: list[str] = Field(default_factory=list)
    requires_approval: bool = False
    rate_limit_per_min: int = 60
    risk_level: str = "low"


class ToolPatch(BaseModel):
    description: str | None = None
    input_schema: dict[str, Any] | None = None
    config: dict[str, Any] | None = None
    enabled: bool | None = None
    allowed_roles: list[str] | None = None
    allowed_apps: list[str] | None = None
    requires_approval: bool | None = None
    rate_limit_per_min: int | None = None
    risk_level: str | None = None


class AllowListIn(BaseModel):
    allowed_roles: list[str] = Field(default_factory=list)
    allowed_apps: list[str] = Field(default_factory=list)


def _guard_secrets(identity: Identity, tid: str, merged: dict, existing: dict | None,
                   config_changed: bool) -> None:
    """Header secret references are platform_admin-only and bound to the tenant namespace."""
    touches = bool(secret_header_envs(merged.get("config"))) or \
        (existing is not None and config_changed and
         bool(secret_header_envs(existing.get("config"))))
    if touches and config_changed and "platform_admin" not in identity.roles:
        raise GatewayError("permission_denied",
                           "Only platform_admin may create or change tools with secret headers")
    check_secret_binding(tid, merged.get("config"))


def _check_roles(roles: list[str]) -> None:
    if set(roles) - ROLES:
        raise invalid(f"unknown role(s): {sorted(set(roles) - ROLES)}")


# static paths first so they are never shadowed by /{name}
@router.get("/admin/tools/approvals")
async def admin_approvals(request: Request, identity: Manager, tenant_id: str | None = None,
                          status: str | None = None, limit: int = 100):
    from .admin_common import scope
    tid = await scope(request, identity, tenant_id)
    rows = await store_of(request).tools.list_approvals(tid, status, limit)
    return {"items": [_ser({k: v for k, v in r.items() if k != "token_hash"}) for r in rows]}


@router.get("/admin/tools/invocations")
async def admin_invocations(request: Request, identity: Manager, tenant_id: str | None = None,
                            tool: str | None = None, status: str | None = None,
                            limit: int = 100):
    from .admin_common import scope
    tid = await scope(request, identity, tenant_id)
    rows = await store_of(request).tools.list_invocations(tid, tool, status, limit)
    return {"items": [_ser(r) for r in rows]}


@router.get("/admin/tools")
async def admin_list(request: Request, identity: Manager, tenant_id: str | None = None):
    tid = await need_tenant(request, identity, tenant_id)
    return {"items": [public_record(r) for r in await store_of(request).tools.list(tid)]}


@router.post("/admin/tools", status_code=201)
async def admin_create(body: ToolIn, request: Request, identity: Manager):
    tid = await need_tenant(request, identity, body.tenant_id)
    store = store_of(request)
    if await store.tenants.get(tid) is None:
        raise not_found("Tenant")
    if await store.tools.get(tid, body.name) is not None:
        raise conflict("Tool")
    now = datetime.now(UTC)
    rec = body.model_dump(exclude={"tenant_id"})
    spec = builtin.DEFAULT_SPECS.get(body.name)
    if body.kind == "builtin" and spec and not rec["input_schema"]:
        rec["input_schema"] = spec["schema"]
    _check_roles(rec["allowed_roles"])
    validate_definition(rec)
    _guard_secrets(identity, tid, rec, None, True)
    rec.update(tenant_id=tid, created_at=now, updated_at=now)
    await store.tools.create(rec)
    await log_action(request, identity, "tools:manage", f"tool:{tid}/{body.name}:create")
    return public_record(rec)


@router.get("/admin/tools/{name}")
async def admin_get(name: str, request: Request, identity: Manager,
                    tenant_id: str | None = None):
    tid = await need_tenant(request, identity, tenant_id)
    rec = await store_of(request).tools.get(tid, name)
    if rec is None:
        raise not_found("Tool")
    return public_record(rec)


@router.patch("/admin/tools/{name}")
async def admin_patch(name: str, body: ToolPatch, request: Request, identity: Manager,
                      tenant_id: str | None = None):
    tid = await need_tenant(request, identity, tenant_id)
    store = store_of(request)
    rec = await store.tools.get(tid, name)
    if rec is None:
        raise not_found("Tool")
    fields = body.model_dump(exclude_none=True)
    merged = {**rec, **fields}
    _check_roles(merged["allowed_roles"])
    validate_definition(merged)
    _guard_secrets(identity, tid, merged, rec, "config" in fields)
    out = await store.tools.update(tid, name, **fields)
    await log_action(request, identity, "tools:manage", f"tool:{tid}/{name}:update")
    return public_record(out)


@router.post("/admin/tools/{name}/enable")
async def admin_enable(name: str, request: Request, identity: Manager,
                       tenant_id: str | None = None):
    return await _set_enabled(name, True, request, identity, tenant_id)


@router.post("/admin/tools/{name}/disable")
async def admin_disable(name: str, request: Request, identity: Manager,
                        tenant_id: str | None = None):
    return await _set_enabled(name, False, request, identity, tenant_id)


async def _set_enabled(name, enabled, request, identity, tenant_id):
    tid = await need_tenant(request, identity, tenant_id)
    store = store_of(request)
    if await store.tools.get(tid, name) is None:
        raise not_found("Tool")
    out = await store.tools.update(tid, name, enabled=enabled)
    await log_action(request, identity, "tools:manage",
                     f"tool:{tid}/{name}:{'enable' if enabled else 'disable'}")
    return public_record(out)


@router.put("/admin/tools/{name}/allow-list")
async def admin_allow_list(name: str, body: AllowListIn, request: Request, identity: Manager,
                           tenant_id: str | None = None):
    tid = await need_tenant(request, identity, tenant_id)
    store = store_of(request)
    if await store.tools.get(tid, name) is None:
        raise not_found("Tool")
    _check_roles(body.allowed_roles)
    out = await store.tools.update(tid, name, allowed_roles=body.allowed_roles,
                                   allowed_apps=body.allowed_apps)
    await log_action(request, identity, "tools:manage", f"tool:{tid}/{name}:allow-list")
    return public_record(out)


@router.delete("/admin/tools/{name}")
async def admin_delete(name: str, request: Request, identity: Manager,
                       tenant_id: str | None = None):
    tid = await need_tenant(request, identity, tenant_id)
    if not await store_of(request).tools.delete(tid, name):
        raise not_found("Tool")
    await log_action(request, identity, "tools:manage", f"tool:{tid}/{name}:delete")
    return {"ok": True}
