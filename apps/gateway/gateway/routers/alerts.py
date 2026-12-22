"""UC68: alert rules (admin CRUD + history) and the cron-friendly evaluator.

Permissions reuse limits:read / limits:manage (tenant_admin manages, developer/viewer read).
Cron: GET or POST /cron/alerts with `Authorization: Bearer $CRON_SECRET` (Vercel Cron style)
or `X-Cron-Secret`. Without CRON_SECRET configured the endpoint is disabled (503).
"""
from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from ..analytics import alerts as al
from ..authz import require
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..deps import require_ready
from .admin_common import log_action, not_found, scope, store_of

router = APIRouter(tags=["alerts"], dependencies=[Depends(require_ready)])
Read = Annotated[Identity, Depends(require("limits:read"))]
Manage = Annotated[Identity, Depends(require("limits:manage"))]


def _repo(request: Request):
    return store_of(request).analytics


@router.get("/admin/alerts/rules")
async def list_rules(request: Request, identity: Read, tenant_id: str | None = None):
    tid = await scope(request, identity, tenant_id)
    return {"items": [al.rule_out(r) for r in await _repo(request).list_rules(tid)]}


@router.post("/admin/alerts/rules", status_code=201)
async def create_rule(body: al.RuleIn, request: Request, identity: Manage):
    tid = await scope(request, identity, body.tenant_id)
    al.validate_sink(body.sink)
    rec = al.new_rule_record(body, tid)
    await _repo(request).add_rule(rec)
    await log_action(request, identity, "alerts:create", f"alert_rule:{rec['id']}")
    return al.rule_out(rec)


@router.get("/admin/alerts/rules/{rule_id}")
async def get_rule(rule_id: str, request: Request, identity: Read):
    rec = await _repo(request).get_rule(rule_id, await scope(request, identity, None))
    if rec is None:
        raise not_found("Alert rule")
    return al.rule_out(rec)


@router.put("/admin/alerts/rules/{rule_id}")
async def update_rule(rule_id: str, body: al.RuleIn, request: Request, identity: Manage):
    tid = await scope(request, identity, None)
    existing = await _repo(request).get_rule(rule_id, tid)
    if existing is None:
        raise not_found("Alert rule")
    al.validate_sink(body.sink)
    rec = al.new_rule_record(body, existing["tenant_id"])
    if body.sink is None and (existing.get("data") or {}).get("sink"):
        rec["data"]["sink"] = existing["data"]["sink"]  # API returns it masked
    await _repo(request).update_rule(rule_id, tid, name=rec["name"], enabled=rec["enabled"],
                                     data=rec["data"])
    await log_action(request, identity, "alerts:update", f"alert_rule:{rule_id}")
    return al.rule_out(await _repo(request).get_rule(rule_id, tid))


@router.delete("/admin/alerts/rules/{rule_id}")
async def delete_rule(rule_id: str, request: Request, identity: Manage):
    if not await _repo(request).delete_rule(rule_id, await scope(request, identity, None)):
        raise not_found("Alert rule")
    await log_action(request, identity, "alerts:delete", f"alert_rule:{rule_id}")
    return {"ok": True}


@router.get("/admin/alerts/history")
async def history(request: Request, identity: Read, rule_id: str | None = None,
                  tenant_id: str | None = None,
                  limit: Annotated[int, Query(ge=1, le=500)] = 100):
    tid = await scope(request, identity, tenant_id)
    return {"items": await _repo(request).list_events(tid, rule_id, limit)}


@router.post("/admin/alerts/evaluate")
async def evaluate_now(request: Request, identity: Manage):
    """Evaluate the caller's visible rules immediately (same logic as the cron sweep)."""
    tid = await scope(request, identity, None)
    res = await al.evaluate_all(request.app.state, tid)
    await log_action(request, identity, "alerts:evaluate", f"tenant:{tid or '*'}")
    return {"evaluated": len(res), "results": res}


def _check_cron(request: Request) -> None:
    secret = al.cron_secret()
    if not secret:
        raise GatewayError("internal_error", "CRON_SECRET is not configured", status=503)
    h = request.headers
    auth = h.get("authorization", "")
    presented = auth[7:].strip() if auth.lower().startswith("bearer ") else h.get("x-cron-secret")
    if not presented:
        raise GatewayError("missing_credentials", "cron secret required")
    if not hmac.compare_digest(presented.encode(), secret.encode()):
        raise GatewayError("invalid_token", "invalid cron secret")


@router.api_route("/cron/alerts", methods=["GET", "POST"], include_in_schema=False)
async def cron_alerts(request: Request):
    _check_cron(request)
    res = await al.evaluate_all(request.app.state, None)
    return {"evaluated": len(res), "fired": sum(1 for r in res if r["action"] == "firing"),
            "resolved": sum(1 for r in res if r["action"] == "resolved"), "results": res}
