"""F5 limits storage: policies, pauses (kill switches) and trip records.

Own tables on the shared metadata (created by SqlStore.init / metadata.create_all).
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ...contracts.limits import LimitPolicy, PauseRecord, TripRecord
from . import tables as t

_S = sa.String

limit_policies = sa.Table(
    "limit_policies", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("scope", _S(16), nullable=False),
    sa.Column("scope_id", _S(128), nullable=False),
    sa.Column("name", _S(200), nullable=False, default=""),
    sa.Column("enabled", sa.Boolean, nullable=False, default=True),
    sa.Column("locked", sa.Boolean, nullable=False, default=False),
    sa.Column("data", sa.JSON, nullable=False, default=dict),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.Column("updated_at", t.UTCDateTime, nullable=False),
)

limit_pauses = sa.Table(
    "limit_pauses", t.metadata,
    sa.Column("id", _S(300), primary_key=True),
    sa.Column("kind", _S(16), nullable=False),
    sa.Column("target", _S(256), nullable=False),
    sa.Column("tenant_id", _S(128), nullable=True, index=True),
    sa.Column("reason", _S(500), nullable=False, default=""),
    sa.Column("created_by", _S(256), nullable=False, default=""),
    sa.Column("locked", sa.Boolean, nullable=False, default=False, server_default=sa.false()),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.Column("expires_at", t.UTCDateTime, nullable=True),
)

limit_trips = sa.Table(
    "limit_trips", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("kind", _S(16), nullable=False, index=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("application_id", _S(128), nullable=True),
    sa.Column("subject", _S(300), nullable=False),
    sa.Column("details", sa.JSON, nullable=False, default=dict),
    sa.Column("tripped_at", t.UTCDateTime, nullable=False),
    sa.Column("expires_at", t.UTCDateTime, nullable=False),
    sa.Column("cleared_at", t.UTCDateTime, nullable=True),
    sa.Column("cleared_by", _S(256), nullable=True),
)

_META = ("id", "tenant_id", "scope", "scope_id", "name", "enabled", "locked", "created_at",
         "updated_at")


def _policy(r) -> LimitPolicy:
    return LimitPolicy(**{k: r[k] for k in _META}, **(r["data"] or {}))


def _data(p: LimitPolicy) -> dict[str, Any]:
    return p.model_dump(exclude=set(_META), exclude_none=True)


class SqlLimitsRepo:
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

    # ---- policies
    async def create(self, p: LimitPolicy) -> LimitPolicy:
        now = datetime.now(UTC)
        p = p.model_copy(update={"created_at": now, "updated_at": now})
        await self._exec(sa.insert(limit_policies).values(
            id=p.id, tenant_id=p.tenant_id, scope=p.scope, scope_id=p.scope_id, name=p.name,
            enabled=p.enabled, locked=p.locked, data=_data(p), created_at=now, updated_at=now))
        return p

    async def get(self, policy_id: str, tenant_id: str | None) -> LimitPolicy | None:
        c = limit_policies.c
        where = [c.id == policy_id] + ([c.tenant_id == tenant_id] if tenant_id else [])
        r = await self._one(sa.select(limit_policies).where(*where))
        return _policy(r) if r else None

    async def list(self, tenant_id: str | None, scope: str | None = None, limit: int = 50,
                   cursor: str | None = None) -> tuple[list[LimitPolicy], str | None]:
        c = limit_policies.c
        where = ([c.tenant_id == tenant_id] if tenant_id else []) + \
            ([c.scope == scope] if scope else [])
        try:
            offset = int(cursor) if cursor else 0
        except ValueError as exc:
            raise ValueError("invalid cursor") from exc
        limit = max(1, min(limit, 200))
        rows = await self._all(sa.select(limit_policies).where(*where)
                               .order_by(c.created_at, c.id).limit(limit + 1).offset(offset))
        nxt = str(offset + limit) if len(rows) > limit else None
        return [_policy(r) for r in rows[:limit]], nxt

    async def update(self, p: LimitPolicy) -> LimitPolicy | None:
        c = limit_policies.c
        now = datetime.now(UTC)
        n = await self._exec(sa.update(limit_policies)
                             .where(c.id == p.id, c.tenant_id == p.tenant_id)
                             .values(scope=p.scope, scope_id=p.scope_id, name=p.name,
                                     enabled=p.enabled, locked=p.locked, data=_data(p),
                                     updated_at=now))
        return p.model_copy(update={"updated_at": now}) if n else None

    async def delete(self, policy_id: str, tenant_id: str | None) -> bool:
        c = limit_policies.c
        where = [c.id == policy_id] + ([c.tenant_id == tenant_id] if tenant_id else [])
        return (await self._exec(sa.delete(limit_policies).where(*where))) > 0

    async def find(self, tenant_id: str, application_id: str | None, api_key_id: str | None
                   ) -> list[LimitPolicy]:
        """All enabled rows of the three layers, UNMERGED."""
        c = limit_policies.c
        conds = [sa.and_(c.scope == "tenant", c.scope_id == tenant_id)]
        if application_id:
            conds.append(sa.and_(c.scope == "app", c.scope_id == application_id))
        if api_key_id:
            conds.append(sa.and_(c.scope == "key", c.scope_id == api_key_id))
        rows = await self._all(sa.select(limit_policies).where(
            c.tenant_id == tenant_id, c.enabled.is_(True), sa.or_(*conds))
            .order_by(c.created_at, c.id))
        return [_policy(r) for r in rows]

    # ---- pauses
    async def upsert_pause(self, p: PauseRecord) -> PauseRecord:
        await self._exec(sa.delete(limit_pauses).where(limit_pauses.c.id == p.id))
        await self._exec(sa.insert(limit_pauses).values(**p.model_dump()))
        return p

    async def delete_pause(self, kind: str, target: str, tenant_id: str | None = None) -> bool:
        c = limit_pauses.c
        where = [c.id == f"{kind}:{target}"] + ([c.tenant_id == tenant_id] if tenant_id else [])
        return (await self._exec(sa.delete(limit_pauses).where(*where))) > 0

    async def get_pause(self, kind: str, target: str) -> PauseRecord | None:
        r = await self._one(sa.select(limit_pauses).where(
            limit_pauses.c.id == f"{kind}:{target}"))
        return PauseRecord(**r) if r else None

    async def list_pauses(self, tenant_id: str | None = None, include_global: bool = True
                          ) -> list[PauseRecord]:
        c = limit_pauses.c
        stmt = sa.select(limit_pauses).order_by(c.created_at, c.id)
        if tenant_id is not None:
            cond = c.tenant_id == tenant_id
            if include_global:
                cond = sa.or_(cond, c.tenant_id.is_(None))
            stmt = stmt.where(cond)
        now = datetime.now(UTC)
        return [p for p in (PauseRecord(**r) for r in await self._all(stmt))
                if p.expires_at is None or p.expires_at > now]

    # ---- trips
    async def add_trip(self, trip: TripRecord) -> None:
        await self._exec(sa.insert(limit_trips).values(**trip.model_dump()))

    async def active_trips(self, kind: str, tenant_id: str | None, limit: int = 200
                           ) -> list[TripRecord]:
        c = limit_trips.c
        where = [c.kind == kind, c.cleared_at.is_(None), c.expires_at > datetime.now(UTC)]
        if tenant_id:
            where.append(c.tenant_id == tenant_id)
        rows = await self._all(sa.select(limit_trips).where(*where)
                               .order_by(c.tripped_at.desc()).limit(limit))
        return [TripRecord(**r) for r in rows]

    async def clear_trips(self, kind: str, tenant_id: str, subject: str, by: str,
                          application_id: str | None = None) -> int:
        c = limit_trips.c
        where = [c.kind == kind, c.tenant_id == tenant_id, c.subject == subject,
                 c.cleared_at.is_(None)]
        if application_id is not None:
            where.append(c.application_id == application_id)
        return await self._exec(sa.update(limit_trips).where(*where).values(
            cleared_at=datetime.now(UTC), cleared_by=by))
