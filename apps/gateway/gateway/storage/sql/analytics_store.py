"""G5 analytics storage: reconciliation runs, cost tags, alert rules/events and read-only
aggregations over request_logs (SQL GROUP BY, no per-row Python loops on the hot path)."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from . import tables as t

_S = sa.String

recon_runs = sa.Table(
    "analytics_recon_runs", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=True, index=True),
    sa.Column("provider", _S(64), nullable=True),
    sa.Column("source", _S(16), nullable=False, default="json"),
    sa.Column("tolerance_pct", sa.Float, nullable=False),
    sa.Column("period_from", _S(10), nullable=True),
    sa.Column("period_to", _S(10), nullable=True),
    sa.Column("summary", sa.JSON, nullable=False, default=dict),
    sa.Column("lines", sa.JSON, nullable=False, default=list),
    sa.Column("created_by", _S(256), nullable=False, default=""),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
)

cost_tags = sa.Table(
    "analytics_cost_tags", t.metadata,
    sa.Column("id", _S(300), primary_key=True),  # f"{tenant_id}:{application_id}"
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("application_id", _S(128), nullable=False),
    sa.Column("tag", _S(128), nullable=True),
    sa.Column("use_case", _S(128), nullable=True),
    sa.Column("updated_at", t.UTCDateTime, nullable=False),
)

alert_rules = sa.Table(
    "analytics_alert_rules", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=True, index=True),
    sa.Column("name", _S(200), nullable=False),
    sa.Column("enabled", sa.Boolean, nullable=False, default=True),
    sa.Column("data", sa.JSON, nullable=False, default=dict),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.Column("updated_at", t.UTCDateTime, nullable=False),
)

alert_events = sa.Table(
    "analytics_alert_events", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("rule_id", _S(128), nullable=False, index=True),
    sa.Column("tenant_id", _S(128), nullable=True, index=True),
    sa.Column("ts", t.UTCDateTime, nullable=False),
    sa.Column("state", _S(16), nullable=False),  # firing | resolved
    sa.Column("value", sa.Float, nullable=False, default=0.0),
    sa.Column("threshold", sa.Float, nullable=False, default=0.0),
    sa.Column("message", sa.Text, nullable=False, default=""),
    sa.Column("sink", sa.JSON, nullable=False, default=dict),
)

_RL = t.request_logs.c
LATENCY_BUCKETS_MS = (50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000)


def _day(v: Any) -> str:
    return str(v)[:10]


class SqlAnalyticsRepo:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def _all(self, stmt) -> list[Any]:
        async with self.engine.connect() as conn:
            return list((await conn.execute(stmt)).mappings().all())

    async def _one(self, stmt) -> Any | None:
        async with self.engine.connect() as conn:
            return (await conn.execute(stmt)).mappings().first()

    async def _exec(self, stmt) -> int:
        async with self.engine.begin() as conn:
            return (await conn.execute(stmt)).rowcount

    # ------------------------------------------------------------ reconciliation runs
    async def add_run(self, rec: dict[str, Any]) -> dict[str, Any]:
        rec = {**rec, "created_at": rec.get("created_at") or datetime.now(UTC)}
        await self._exec(sa.insert(recon_runs).values(**rec))
        return rec

    async def get_run(self, run_id: str, tenant_id: str | None) -> dict[str, Any] | None:
        c = recon_runs.c
        where = [c.id == run_id] + ([c.tenant_id == tenant_id] if tenant_id else [])
        r = await self._one(sa.select(recon_runs).where(*where))
        return dict(r) if r else None

    async def list_runs(self, tenant_id: str | None, limit: int = 50) -> list[dict[str, Any]]:
        c = recon_runs.c
        where = [c.tenant_id == tenant_id] if tenant_id else []
        rows = await self._all(sa.select(
            c.id, c.tenant_id, c.provider, c.source, c.tolerance_pct, c.period_from,
            c.period_to, c.summary, c.created_by, c.created_at).where(*where)
            .order_by(c.created_at.desc()).limit(max(1, min(limit, 200))))
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ cost tags
    async def set_tag(self, tenant_id: str, application_id: str, tag: str | None,
                      use_case: str | None) -> dict[str, Any]:
        row = {"id": f"{tenant_id}:{application_id}", "tenant_id": tenant_id,
               "application_id": application_id, "tag": tag, "use_case": use_case,
               "updated_at": datetime.now(UTC)}
        await self._exec(sa.delete(cost_tags).where(cost_tags.c.id == row["id"]))
        await self._exec(sa.insert(cost_tags).values(**row))
        return row

    async def delete_tag(self, tenant_id: str, application_id: str) -> bool:
        return (await self._exec(sa.delete(cost_tags).where(
            cost_tags.c.id == f"{tenant_id}:{application_id}"))) > 0

    async def list_tags(self, tenant_id: str | None) -> list[dict[str, Any]]:
        c = cost_tags.c
        where = [c.tenant_id == tenant_id] if tenant_id else []
        return [dict(r) for r in await self._all(
            sa.select(cost_tags).where(*where).order_by(c.tenant_id, c.application_id))]

    # ------------------------------------------------------------ alert rules / events
    async def add_rule(self, rec: dict[str, Any]) -> None:
        await self._exec(sa.insert(alert_rules).values(**rec))

    async def get_rule(self, rule_id: str, tenant_id: str | None) -> dict[str, Any] | None:
        c = alert_rules.c
        where = [c.id == rule_id] + ([c.tenant_id == tenant_id] if tenant_id else [])
        r = await self._one(sa.select(alert_rules).where(*where))
        return dict(r) if r else None

    async def list_rules(self, tenant_id: str | None, enabled_only: bool = False
                         ) -> list[dict[str, Any]]:
        c = alert_rules.c
        where = ([c.tenant_id == tenant_id] if tenant_id else []) + \
            ([c.enabled.is_(True)] if enabled_only else [])
        return [dict(r) for r in await self._all(
            sa.select(alert_rules).where(*where).order_by(c.created_at, c.id))]

    async def update_rule(self, rule_id: str, tenant_id: str | None, **values: Any) -> bool:
        c = alert_rules.c
        where = [c.id == rule_id] + ([c.tenant_id == tenant_id] if tenant_id else [])
        return (await self._exec(sa.update(alert_rules).where(*where).values(
            updated_at=datetime.now(UTC), **values))) > 0

    async def delete_rule(self, rule_id: str, tenant_id: str | None) -> bool:
        c = alert_rules.c
        where = [c.id == rule_id] + ([c.tenant_id == tenant_id] if tenant_id else [])
        return (await self._exec(sa.delete(alert_rules).where(*where))) > 0

    async def add_event(self, rec: dict[str, Any]) -> None:
        await self._exec(sa.insert(alert_events).values(**rec))

    async def last_event(self, rule_id: str) -> dict[str, Any] | None:
        c = alert_events.c
        r = await self._one(sa.select(alert_events).where(c.rule_id == rule_id)
                            .order_by(c.ts.desc()).limit(1))
        return dict(r) if r else None

    async def list_events(self, tenant_id: str | None, rule_id: str | None = None,
                          limit: int = 100) -> list[dict[str, Any]]:
        c = alert_events.c
        where = ([c.tenant_id == tenant_id] if tenant_id else []) + \
            ([c.rule_id == rule_id] if rule_id else [])
        return [dict(r) for r in await self._all(
            sa.select(alert_events).where(*where).order_by(c.ts.desc())
            .limit(max(1, min(limit, 500))))]

    # ------------------------------------------------------------ request_logs aggregates
    @staticmethod
    def _rng(tenant_id: str | None, start: datetime, end: datetime) -> list:
        w = [_RL.created_at >= start, _RL.created_at < end]
        if tenant_id is not None:
            w.append(_RL.tenant_id == tenant_id)
        return w

    async def usage_by_day_model(self, tenant_id: str | None, start: datetime, end: datetime,
                                 providers: list[str] | None = None) -> list[dict[str, Any]]:
        """Gateway-recorded usage per (UTC day, provider, provider_model)."""
        day = sa.func.date(_RL.created_at).label("day")
        where = self._rng(tenant_id, start, end)
        if providers:
            where.append(_RL.provider.in_(providers))
        rows = await self._all(sa.select(
            day, _RL.provider, _RL.provider_model,
            sa.func.count().label("requests"),
            sa.func.coalesce(sa.func.sum(_RL.input_tokens), 0).label("input_tokens"),
            sa.func.coalesce(sa.func.sum(_RL.output_tokens), 0).label("output_tokens"),
            sa.func.coalesce(sa.func.sum(_RL.cost_usd), 0.0).label("cost_usd"),
        ).where(*where).group_by(day, _RL.provider, _RL.provider_model))
        return [{"date": _day(r["day"]), "provider": r["provider"] or "none",
                 "model": r["provider_model"] or "none", "requests": int(r["requests"]),
                 "input_tokens": int(r["input_tokens"]), "output_tokens": int(r["output_tokens"]),
                 "cost_usd": float(r["cost_usd"])} for r in rows]

    async def cost_rollup(self, tenant_id: str | None, start: datetime, end: datetime
                          ) -> list[dict[str, Any]]:
        rows = await self._all(sa.select(
            _RL.tenant_id, _RL.application_id, _RL.user_id, _RL.api_key_id, _RL.model_alias,
            _RL.provider,
            sa.func.count().label("requests"),
            sa.func.coalesce(sa.func.sum(_RL.input_tokens), 0).label("input_tokens"),
            sa.func.coalesce(sa.func.sum(_RL.output_tokens), 0).label("output_tokens"),
            sa.func.coalesce(sa.func.sum(_RL.cost_usd), 0.0).label("cost_usd"),
        ).where(*self._rng(tenant_id, start, end)).group_by(
            _RL.tenant_id, _RL.application_id, _RL.user_id, _RL.api_key_id, _RL.model_alias,
            _RL.provider))
        return [dict(r) for r in rows]

    async def daily_dims(self, tenant_id: str | None, start: datetime, end: datetime
                         ) -> list[dict[str, Any]]:
        """Per (UTC day, application, model_alias) cost + requests, for series and movers."""
        day = sa.func.date(_RL.created_at).label("day")
        rows = await self._all(sa.select(
            day, _RL.application_id, _RL.model_alias,
            sa.func.count().label("requests"),
            sa.func.coalesce(sa.func.sum(_RL.cost_usd), 0.0).label("cost_usd"),
        ).where(*self._rng(tenant_id, start, end)).group_by(
            day, _RL.application_id, _RL.model_alias))
        return [{"date": _day(r["day"]), "application_id": r["application_id"] or "none",
                 "model": r["model_alias"], "requests": int(r["requests"]),
                 "cost_usd": float(r["cost_usd"])} for r in rows]

    async def window_stats(self, tenant_id: str | None, start: datetime, end: datetime
                           ) -> dict[str, Any]:
        where = self._rng(tenant_id, start, end)
        agg = await self._one(sa.select(
            sa.func.count().label("n"),
            sa.func.coalesce(sa.func.sum(sa.case((_RL.status == "error", 1), else_=0)), 0)
            .label("errors"),
            sa.func.coalesce(sa.func.sum(_RL.cost_usd), 0.0).label("cost"),
        ).where(*where))
        lat = [r["latency_ms"] for r in (await self._all(sa.select(_RL.latency_ms).where(
            *where, _RL.status == "success").order_by(_RL.created_at.desc()).limit(20000)))]
        codes = await self._all(sa.select(
            _RL.error_code, sa.func.count().label("n")).where(
            *where, _RL.error_code.is_not(None)).group_by(_RL.error_code))
        return {"requests": int(agg["n"]), "errors": int(agg["errors"]),
                "cost_usd": float(agg["cost"]), "latencies_ms": sorted(lat),
                "error_codes": {r["error_code"]: int(r["n"]) for r in codes}}

    async def metrics_snapshot(self) -> dict[str, Any]:
        """All-time counters straight from request_logs (stateless-friendly, multi-instance
        correct). Counters reset only when rows are purged by a retention policy."""
        by_status = await self._all(sa.select(
            _RL.status, _RL.provider, sa.func.count().label("n"),
            sa.func.coalesce(sa.func.sum(_RL.input_tokens), 0).label("i"),
            sa.func.coalesce(sa.func.sum(_RL.output_tokens), 0).label("o"),
            sa.func.coalesce(sa.func.sum(_RL.cost_usd), 0.0).label("c"),
            sa.func.coalesce(sa.func.sum(sa.case((_RL.cache_hit.is_(True), 1), else_=0)), 0)
            .label("hits"),
            sa.func.coalesce(sa.func.sum(sa.case((_RL.fallback_used.is_(True), 1), else_=0)), 0)
            .label("fb"),
        ).group_by(_RL.status, _RL.provider))
        buckets = [sa.func.coalesce(sa.func.sum(sa.case((_RL.latency_ms <= b, 1), else_=0)), 0)
                   .label(f"b{b}") for b in LATENCY_BUCKETS_MS]
        lat = await self._one(sa.select(
            sa.func.count().label("n"),
            sa.func.coalesce(sa.func.sum(_RL.latency_ms), 0).label("sum"), *buckets))
        codes = await self._all(sa.select(
            _RL.error_code, sa.func.count().label("n")).where(_RL.error_code.is_not(None))
            .group_by(_RL.error_code).order_by(sa.func.count().desc()).limit(40))
        return {
            "by_status": [dict(r) for r in by_status],
            "latency": dict(lat) if lat else {},
            "error_codes": {r["error_code"]: int(r["n"]) for r in codes},
        }


def dumps(v: Any) -> str:
    return json.dumps(v, default=str)
