"""UC67: GET /metrics in Prometheus text format.

Auth: `Authorization: Bearer $METRICS_TOKEN` (or `X-Metrics-Token`), or a platform_admin
credential. With METRICS_TOKEN unset only platform_admin can scrape.
"""
from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse

from ..analytics import metrics as m
from ..analytics.alerts import breaker_states
from ..auth.dependencies import get_current_identity
from ..contracts.errors import GatewayError
from ..deps import require_ready

router = APIRouter(tags=["metrics"], dependencies=[Depends(require_ready)])


async def _authorize(request: Request) -> None:
    h = request.headers
    auth = h.get("authorization", "")
    bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else None
    if m.token_ok(bearer) or m.token_ok(h.get("x-metrics-token")):
        return
    ident = await get_current_identity(request)  # 401 when absent/invalid
    if "platform_admin" not in ident.roles:
        raise GatewayError("permission_denied", "metrics require METRICS_TOKEN or platform_admin")


@router.get("/metrics", response_class=PlainTextResponse, include_in_schema=False)
async def metrics(request: Request) -> PlainTextResponse:
    await _authorize(request)
    st = request.app.state
    snap = await st.store.analytics.metrics_snapshot()
    breakers = await breaker_states(st)
    pauses = Counter(p.kind for p in await st.store.limits.list_pauses(None))
    trips: Counter = Counter()
    for kind in ("run", "consumer"):
        trips[kind] = len(await st.store.limits.active_trips(kind, None))
    body = m.render(snap, breakers, dict(pauses), dict(trips))
    return PlainTextResponse(body, media_type=m.CONTENT_TYPE,
                             headers={"Cache-Control": "no-store"})
