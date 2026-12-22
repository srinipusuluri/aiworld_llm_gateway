"""/admin/logs, /admin/usage/summary, /admin/audit (C8)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from ..authz import require
from ..contracts.admin import (
    AuditEvent,
    LogFilters,
    Page,
    RequestLog,
    RequestLogDetail,
    UsageSummary,
)
from ..contracts.identity import Identity
from .admin_common import CursorQ, LimitQ, invalid, not_found, paged, scope, store_of

router = APIRouter(tags=["admin:observability"])

LogsReader = Annotated[Identity, Depends(require("logs:read"))]
UsageReader = Annotated[Identity, Depends(require("usage:read"))]
AuditReader = Annotated[Identity, Depends(require("audit:read"))]


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@router.get("/logs", response_model=Page[RequestLog])
async def list_logs(
    request: Request, identity: LogsReader, tenant_id: str | None = None,
    model: str | None = None, provider: str | None = None,
    status: Literal["success", "error", "blocked"] | None = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None, limit: LimitQ = 50, cursor: CursorQ = None,
):
    tid = await scope(request, identity, tenant_id)
    filters = LogFilters(model=model, provider=provider, status=status,
                         **{"from": _utc(from_)}, to=_utc(to))
    items, nxt = await paged(store_of(request).logs.list(tid, filters, limit, cursor))
    summary = [RequestLog(**{k: getattr(i, k) for k in RequestLog.model_fields})
               for i in items]
    return Page[RequestLog](items=summary, next_cursor=nxt)


@router.get("/logs/{request_id}", response_model=RequestLogDetail)
async def get_log(request_id: str, request: Request, identity: LogsReader):
    tid = await scope(request, identity, None)
    rec = await store_of(request).logs.get(request_id, tid)
    if rec is None:
        raise not_found("Log")
    return rec


@router.get("/usage/summary", response_model=UsageSummary, response_model_by_alias=True)
async def usage_summary(
    request: Request, identity: UsageReader,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    group_by: Literal["day", "model", "application", "provider", "api_key"] = "day",
    tenant_id: str | None = None, application_id: str | None = None,
):
    tid = await scope(request, identity, tenant_id)
    end = _utc(to) or datetime.now(UTC)
    start = _utc(from_) or end - timedelta(days=7)
    if start >= end:
        raise invalid("'from' must be earlier than 'to'")
    return await store_of(request).logs.usage_summary(
        tid, start, end, group_by, application_id=application_id)


@router.get("/audit", response_model=Page[AuditEvent])
async def list_audit(
    request: Request, identity: AuditReader, tenant_id: str | None = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None, decision: Literal["allow", "deny"] | None = None,
    limit: LimitQ = 50, cursor: CursorQ = None,
):
    tid = await scope(request, identity, tenant_id)
    items, nxt = await paged(store_of(request).audit.list(
        tid, _utc(from_), _utc(to), decision, limit, cursor))
    return Page[AuditEvent](items=items, next_cursor=nxt)
