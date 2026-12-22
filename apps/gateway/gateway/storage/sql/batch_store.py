"""Batch job persistence (own tables on the shared SQLAlchemy metadata)."""
from __future__ import annotations

import weakref
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa

from . import tables as t
from .tables import UTCDateTime

STALE_CLAIM_S = 120
_READY: weakref.WeakSet = weakref.WeakSet()  # engines whose batch tables exist

batch_jobs = sa.Table(
    "batch_jobs", t.metadata,
    sa.Column("id", sa.String(128), primary_key=True),
    sa.Column("tenant_id", sa.String(128), nullable=False, index=True),
    sa.Column("application_id", sa.String(128), nullable=True),
    sa.Column("created_by", sa.String(256), nullable=True),
    sa.Column("concurrency", sa.Integer, nullable=False, default=4),
    sa.Column("stop_on_error", sa.Boolean, nullable=False, default=False),
    sa.Column("total", sa.Integer, nullable=False, default=0),
    sa.Column("created_at", UTCDateTime, nullable=False),
)

batch_job_items = sa.Table(
    "batch_job_items", t.metadata,
    sa.Column("job_id", sa.String(128), nullable=False),
    sa.Column("idx", sa.Integer, nullable=False),
    sa.Column("custom_id", sa.String(256), nullable=False),
    sa.Column("body", sa.JSON, nullable=False),
    # pending | running | success | error | skipped_error
    sa.Column("status", sa.String(24), nullable=False, default="pending"),
    sa.Column("http_status", sa.Integer, nullable=True),
    sa.Column("response", sa.JSON, nullable=True),
    sa.Column("error", sa.JSON, nullable=True),
    sa.Column("prompt_tokens", sa.Integer, nullable=False, default=0),
    sa.Column("completion_tokens", sa.Integer, nullable=False, default=0),
    sa.Column("cost_usd", sa.Float, nullable=False, default=0.0),
    sa.Column("claimed_at", UTCDateTime, nullable=True),
    sa.Column("finished_at", UTCDateTime, nullable=True),
    sa.PrimaryKeyConstraint("job_id", "idx"),
)


def _now() -> datetime:
    return datetime.now(UTC)


class BatchStore:
    def __init__(self, engine) -> None:
        self.engine = engine

    async def ensure(self) -> None:
        if self.engine.sync_engine in _READY:
            return
        async with self.engine.begin() as conn:
            await conn.run_sync(lambda c: t.metadata.create_all(
                c, tables=[batch_jobs, batch_job_items], checkfirst=True))
        _READY.add(self.engine.sync_engine)

    async def create_job(self, job_id: str, tenant_id: str, application_id: str | None,
                         created_by: str | None, concurrency: int, stop_on_error: bool,
                         items: list[tuple[str, dict[str, Any]]]) -> None:
        await self.ensure()
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(batch_jobs).values(
                id=job_id, tenant_id=tenant_id, application_id=application_id,
                created_by=created_by, concurrency=concurrency, stop_on_error=stop_on_error,
                total=len(items), created_at=_now()))
            await conn.execute(sa.insert(batch_job_items), [
                {"job_id": job_id, "idx": i, "custom_id": cid, "body": body,
                 "status": "pending"} for i, (cid, body) in enumerate(items)])

    async def get_job(self, job_id: str, tenant_id: str) -> dict[str, Any] | None:
        await self.ensure()
        async with self.engine.connect() as conn:
            row = (await conn.execute(sa.select(batch_jobs).where(
                batch_jobs.c.id == job_id, batch_jobs.c.tenant_id == tenant_id))
            ).mappings().first()
        return dict(row) if row else None

    async def claim(self, job_id: str, limit: int) -> list[dict[str, Any]]:
        """Atomically claim up to `limit` pending (or stale-running) items, in order."""
        await self.ensure()
        c = batch_job_items.c
        stale = _now() - timedelta(seconds=STALE_CLAIM_S)
        eligible = sa.or_(c.status == "pending",
                          sa.and_(c.status == "running", c.claimed_at < stale))
        async with self.engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(c.idx, c.custom_id, c.body, c.status).where(
                    c.job_id == job_id, eligible).order_by(c.idx).limit(limit))
            ).mappings().all()
        claimed: list[dict[str, Any]] = []
        for r in rows:
            async with self.engine.begin() as conn:
                res = await conn.execute(sa.update(batch_job_items).where(
                    c.job_id == job_id, c.idx == r["idx"], c.status == r["status"]).values(
                    status="running", claimed_at=_now()))
            if res.rowcount == 1:
                claimed.append(dict(r))
        return claimed

    async def release(self, job_id: str, idx: int) -> None:
        c = batch_job_items.c
        async with self.engine.begin() as conn:
            await conn.execute(sa.update(batch_job_items).where(
                c.job_id == job_id, c.idx == idx, c.status == "running").values(
                status="pending", claimed_at=None))

    async def finish(self, job_id: str, idx: int, *, status: str, http_status: int | None,
                     response: dict | None, error: dict | None, prompt_tokens: int = 0,
                     completion_tokens: int = 0, cost_usd: float = 0.0) -> None:
        c = batch_job_items.c
        async with self.engine.begin() as conn:
            await conn.execute(sa.update(batch_job_items).where(
                c.job_id == job_id, c.idx == idx).values(
                status=status, http_status=http_status, response=response, error=error,
                prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                cost_usd=cost_usd, finished_at=_now()))

    async def skip_pending(self, job_id: str) -> int:
        c = batch_job_items.c
        async with self.engine.begin() as conn:
            res = await conn.execute(sa.update(batch_job_items).where(
                c.job_id == job_id, c.status == "pending").values(
                status="skipped_error", finished_at=_now()))
        return res.rowcount

    async def counts(self, job_id: str) -> dict[str, Any]:
        c = batch_job_items.c
        async with self.engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(c.status, sa.func.count(), sa.func.sum(c.prompt_tokens),
                          sa.func.sum(c.completion_tokens), sa.func.sum(c.cost_usd))
                .where(c.job_id == job_id).group_by(c.status))).all()
        out: dict[str, Any] = {"by_status": {}, "prompt_tokens": 0, "completion_tokens": 0,
                               "cost_usd": 0.0}
        for status, n, pt, ct, cost in rows:
            out["by_status"][status] = n
            out["prompt_tokens"] += int(pt or 0)
            out["completion_tokens"] += int(ct or 0)
            out["cost_usd"] += float(cost or 0)
        out["cost_usd"] = round(out["cost_usd"], 6)
        return out

    async def items(self, job_id: str) -> list[dict[str, Any]]:
        c = batch_job_items.c
        async with self.engine.connect() as conn:
            rows = (await conn.execute(sa.select(
                c.idx, c.custom_id, c.status, c.http_status, c.response, c.error)
                .where(c.job_id == job_id).order_by(c.idx))).mappings().all()
        return [dict(r) for r in rows]


