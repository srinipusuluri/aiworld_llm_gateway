"""G5 billing analytics: reconciliation (UC64), showback/chargeback (UC65), trends (UC66).

Permissions reuse the existing role matrix (no new permission strings):
  * reconciliation: `providers:read` (platform_admin only: provider invoices span tenants)
  * showback / trends / cost-tag read: `usage:read`; cost-tag write: `applications:manage`
"""
from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ..analytics import reconcile, showback, trends
from ..authz import require
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..core.ids import new_id
from ..deps import require_ready
from .admin_common import invalid, log_action, need_tenant, not_found, scope, store_of

router = APIRouter(prefix="/admin/billing", tags=["billing"],
                   dependencies=[Depends(require_ready)])

Recon = Annotated[Identity, Depends(require("providers:read"))]
Usage = Annotated[Identity, Depends(require("usage:read"))]
TagManage = Annotated[Identity, Depends(require("applications:manage"))]


def _repo(request: Request):
    return store_of(request).analytics


# ------------------------------------------------------------------ UC64 reconciliation
async def _body(request: Request) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    raw = await request.body()
    if ctype in ("text/csv", "application/csv", "text/plain"):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise invalid("CSV must be UTF-8") from None
        q = request.query_params
        meta = {k: q.get(k) for k in ("provider", "tolerance_pct", "tenant_id") if q.get(k)}
        return meta, reconcile.parse_csv(text), "csv"
    try:
        doc = json.loads(raw or b"null")
    except ValueError:
        raise invalid("body must be JSON or text/csv") from None
    if not isinstance(doc, dict):
        raise invalid("JSON body must be an object")
    if isinstance(doc.get("csv"), str):
        return doc, reconcile.parse_csv(doc["csv"]), "csv"
    lines = doc.get("lines")
    if not isinstance(lines, list):
        raise invalid("JSON body needs a 'lines' array (or a 'csv' string)")
    return doc, lines, "json"


@router.post("/reconciliations", status_code=201)
async def run_reconciliation(request: Request, identity: Recon):
    """Import provider invoice/usage lines and compare them with gateway-recorded usage.

    JSON: {"provider"?, "tolerance_pct"?, "tenant_id"?, "lines":[{date, provider, model,
    input_tokens, output_tokens, cost_usd}]} or {"csv": "..."}; or a text/csv body with
    ?provider=&tolerance_pct= query params. Variance = gateway minus invoice."""
    meta, raw, source = await _body(request)
    try:
        tol = float(meta.get("tolerance_pct", reconcile.DEFAULT_TOLERANCE_PCT))
    except (TypeError, ValueError):
        raise invalid("tolerance_pct must be a number") from None
    if not 0 <= tol <= 100:
        raise invalid("tolerance_pct must be between 0 and 100")
    default_provider = meta.get("provider")
    lines = reconcile.normalize_lines(raw, default_provider if isinstance(
        default_provider, str) else None)
    tenant = await scope(request, identity, meta.get("tenant_id"))
    lo, hi, start, end = reconcile.period_of(lines)
    providers = sorted({x["provider"] for x in lines})
    gw = await _repo(request).usage_by_day_model(tenant, start, end, providers)
    result = reconcile.compare(lines, gw, tol)
    rec = await _repo(request).add_run({
        "id": new_id("rec"), "tenant_id": tenant, "provider": ",".join(providers)[:64],
        "source": source, "tolerance_pct": tol, "period_from": lo, "period_to": hi,
        "summary": {"totals": result["totals"], "counts": result["counts"],
                    "providers": providers},
        "lines": result["lines"], "created_by": identity.subject})
    await log_action(request, identity, "billing:reconcile", f"reconciliation:{rec['id']}")
    return {"id": rec["id"], "tenant_id": tenant, "providers": providers, "source": source,
            "period": {"from": lo, "to": hi}, "created_at": rec["created_at"],
            "variance_convention": "gateway minus invoice (negative = gateway recorded less)",
            **result}


@router.get("/reconciliations")
async def list_reconciliations(request: Request, identity: Recon, tenant_id: str | None = None,
                               limit: Annotated[int, Query(ge=1, le=200)] = 50):
    tid = await scope(request, identity, tenant_id)
    return {"items": await _repo(request).list_runs(tid, limit)}


@router.get("/reconciliations/{run_id}")
async def get_reconciliation(run_id: str, request: Request, identity: Recon):
    rec = await _repo(request).get_run(run_id, await scope(request, identity, None))
    if rec is None:
        raise not_found("Reconciliation run")
    return rec


# ------------------------------------------------------------------ UC65 showback
def _period(period: str | None) -> str:
    return period or datetime.now(UTC).strftime("%Y-%m")


async def _showback(request: Request, identity: Identity, period: str | None, group_by: str,
                    markup_pct: float, tenant_id: str | None) -> dict[str, Any]:
    tid = await scope(request, identity, tenant_id)
    per = _period(period)
    start, end = showback.month_range(per)
    repo = _repo(request)
    rollup = await repo.cost_rollup(tid, start, end)
    tags = await repo.list_tags(tid)
    rep = showback.allocate(rollup, tags, group_by, markup_pct)
    return {"period": per, "tenant_id": tid, "range": {"from": start, "to": end}, **rep,
            "note": "cost_usd is gateway-recorded cost; "
                    "charge_usd = cost_usd * (1 + markup_pct/100). "
                    "tag/use_case come from /admin/billing/cost-tags (application mapping); "
                    "unmapped applications show as 'untagged'."}


MarkupQ = Annotated[float, Query(ge=-100, le=1000)]


@router.get("/showback")
async def showback_report(request: Request, identity: Usage, period: str | None = None,
                          group_by: str = "application", markup_pct: MarkupQ = 0.0,
                          tenant_id: str | None = None):
    return await _showback(request, identity, period, group_by, markup_pct, tenant_id)


@router.get("/showback/export")
async def showback_export(request: Request, identity: Usage, period: str | None = None,
                          group_by: str = "application", markup_pct: MarkupQ = 0.0,
                          tenant_id: str | None = None,
                          format: Annotated[str, Query(pattern="^(csv|json)$")] = "csv"):  # noqa: A002
    rep = await _showback(request, identity, period, group_by, markup_pct, tenant_id)
    await log_action(request, identity, "billing:export", f"showback:{rep['period']}:{group_by}")
    name = f"showback-{rep['period']}-{group_by}.{format}"
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    if format == "json":
        return JSONResponse(json.loads(json.dumps(rep, default=str)), headers=headers)
    return Response(showback.to_csv(rep), media_type="text/csv; charset=utf-8", headers=headers)


class CostTagIn(BaseModel):
    application_id: str = Field(min_length=1, max_length=128)
    tag: str | None = Field(None, max_length=128)
    use_case: str | None = Field(None, max_length=128)
    tenant_id: str | None = None


@router.get("/cost-tags")
async def list_cost_tags(request: Request, identity: Usage, tenant_id: str | None = None):
    return {"items": await _repo(request).list_tags(await scope(request, identity, tenant_id))}


@router.put("/cost-tags")
async def put_cost_tag(body: CostTagIn, request: Request, identity: TagManage):
    tid = await need_tenant(request, identity, body.tenant_id)
    if await store_of(request).applications.get(body.application_id, tid) is None:
        raise not_found("Application")
    if not body.tag and not body.use_case:
        raise invalid("tag or use_case is required")
    row = await _repo(request).set_tag(tid, body.application_id, body.tag, body.use_case)
    await log_action(request, identity, "billing:cost-tag", f"application:{body.application_id}")
    return row


@router.delete("/cost-tags/{application_id}")
async def delete_cost_tag(application_id: str, request: Request, identity: TagManage,
                          tenant_id: str | None = None):
    tid = await need_tenant(request, identity, tenant_id)
    if not await _repo(request).delete_tag(tid, application_id):
        raise not_found("Cost tag")
    return {"ok": True}


# ------------------------------------------------------------------ UC66 trends + forecast
@router.get("/trends")
async def cost_trends(request: Request, identity: Usage,
                      days: Annotated[int, Query(ge=2, le=180)] = 30,
                      granularity: Annotated[str, Query(pattern="^(day|week)$")] = "day",
                      method: Annotated[str, Query(pattern="^(linear|ewma)$")] = "linear",
                      window_days: Annotated[int, Query(ge=1, le=60)] = 7,
                      monthly_budget_usd: Annotated[float | None, Query(gt=0)] = None,
                      as_of: str | None = None, tenant_id: str | None = None):
    """Daily/weekly cost series, top movers (last window vs previous window), a SIMPLE
    month-end projection with an approximate band, and budget burn. All forecasts are
    estimates from trailing daily spend only."""
    tid = await scope(request, identity, tenant_id)
    try:
        today = date.fromisoformat(as_of) if as_of else datetime.now(UTC).date()
    except ValueError:
        raise invalid("as_of must be YYYY-MM-DD") from None
    span = max(days, 2 * window_days, 30, today.day)
    lo = today - timedelta(days=span)
    rows = await _repo(request).daily_dims(
        tid, datetime(lo.year, lo.month, lo.day, tzinfo=UTC),
        datetime(today.year, today.month, today.day, tzinfo=UTC) + timedelta(days=1))
    series = trends.daily_totals(rows, today - timedelta(days=days - 1), today)
    cur_end = today - timedelta(days=1)
    cur = (cur_end - timedelta(days=window_days - 1), cur_end)
    prev = (cur[0] - timedelta(days=window_days), cur[0] - timedelta(days=1))
    fc = trends.forecast_month(rows, today, method)
    budget, budget_src = monthly_budget_usd, "query parameter"
    if budget is None and tid:
        pols, _ = await store_of(request).policies.list(tid, 200)
        daily = next((p.daily_cost_budget_usd for p in pols if p.application_id is None
                      and p.model_alias == "*" and p.daily_cost_budget_usd), None)
        if daily:
            budget, budget_src = daily * fc["days_in_month"], \
                "tenant daily_cost_budget_usd policy x days in month"
    out: dict[str, Any] = {
        "as_of": today.isoformat(), "tenant_id": tid, "granularity": granularity,
        "series": series if granularity == "day" else trends.weekly(series),
        "total_usd": round(sum(p["cost_usd"] for p in series), 6),
        "movers": {
            "window_days": window_days,
            "current": {"from": cur[0].isoformat(), "to": cur[1].isoformat()},
            "previous": {"from": prev[0].isoformat(), "to": prev[1].isoformat()},
            "by_application": trends.movers(rows, "application_id", cur, prev),
            "by_model": trends.movers(rows, "model", cur, prev)},
        "forecast": fc,
        "budget_burn": None,
    }
    if budget:
        out["budget_burn"] = {**trends.budget_burn(rows, today, budget,
                                                   fc.get("projected_month_end_usd")),
                              "budget_source": budget_src}
    return out


__all__ = ["GatewayError", "router"]
