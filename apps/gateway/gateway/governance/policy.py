"""Per-tenant governance policy: retention windows, legal hold, regions, log encryption."""
from __future__ import annotations

import time
import weakref
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field

from ..storage.sql import tables as t

RETENTION_KINDS = ("request_logs", "audit_events", "batch_jobs", "eval_runs", "rag_docs", "cache")
MIN_AUDIT_RETENTION_DAYS = 30  # audit trail floor: shorter windows are rejected
_CACHE_TTL_S = 5.0

governance_policies = sa.Table(
    "governance_policies", t.metadata,
    sa.Column("tenant_id", sa.String(128), primary_key=True),
    sa.Column("data", sa.JSON, nullable=False),
    sa.Column("updated_at", t.UTCDateTime, nullable=False),
)
_READY: weakref.WeakSet = weakref.WeakSet()


class GovernancePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # days to keep each data class; null/missing = keep indefinitely (no purge)
    retention_days: dict[str, int | None] = Field(default_factory=dict)
    legal_hold: bool = False  # freezes ALL purge and erasure for the tenant
    allowed_regions: list[str] = Field(default_factory=list)  # empty = no restriction
    allow_unknown_region: bool = False  # candidates with no region metadata when restricted
    encrypt_logs: bool = False  # encrypt prompt/response text in request logs

    def validated(self) -> GovernancePolicy:
        for k, v in self.retention_days.items():
            if k not in RETENTION_KINDS:
                raise ValueError(f"unknown retention kind '{k}' (allowed: {RETENTION_KINDS})")
            if v is not None and v < 1:
                raise ValueError(f"retention_days.{k} must be >= 1")
        a = self.retention_days.get("audit_events")
        if a is not None and a < MIN_AUDIT_RETENTION_DAYS:
            raise ValueError(f"retention_days.audit_events must be >= {MIN_AUDIT_RETENTION_DAYS}")
        self.allowed_regions = sorted(
            {r.strip().lower() for r in self.allowed_regions if r.strip()})
        return self


_cache: dict[tuple[int, str], tuple[float, GovernancePolicy | None]] = {}


async def ensure(engine) -> None:
    if engine.sync_engine in _READY:
        return
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: t.metadata.create_all(
            c, tables=[governance_policies], checkfirst=True))
    _READY.add(engine.sync_engine)


async def get_policy(engine, tenant_id: str, *, fresh: bool = False) -> GovernancePolicy | None:
    key = (id(engine), tenant_id)
    hit = _cache.get(key)
    if hit and not fresh and time.monotonic() - hit[0] < _CACHE_TTL_S:
        return hit[1]
    await ensure(engine)
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(governance_policies.c.data).where(
            governance_policies.c.tenant_id == tenant_id))).first()
    pol = GovernancePolicy.model_validate(row[0]) if row else None
    _cache[key] = (time.monotonic(), pol)
    return pol


async def put_policy(engine, tenant_id: str, pol: GovernancePolicy) -> GovernancePolicy:
    pol.validated()
    await ensure(engine)
    c = governance_policies.c
    data = pol.model_dump()
    async with engine.begin() as conn:
        res = await conn.execute(sa.update(governance_policies).where(c.tenant_id == tenant_id)
                                 .values(data=data, updated_at=datetime.now(UTC)))
        if res.rowcount == 0:
            await conn.execute(sa.insert(governance_policies).values(
                tenant_id=tenant_id, data=data, updated_at=datetime.now(UTC)))
    _cache[(id(engine), tenant_id)] = (time.monotonic(), pol)
    return pol


async def list_policy_tenants(engine) -> list[str]:
    await ensure(engine)
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(governance_policies.c.tenant_id))).all()
    return [r[0] for r in rows]


def row_dict(row: Any) -> dict[str, Any]:
    return dict(row._mapping) if hasattr(row, "_mapping") else dict(row)
