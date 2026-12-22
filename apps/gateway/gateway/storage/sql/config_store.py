"""G4 configuration management persistence: immutable version rows, drafts/rollouts, and the lazy
staged/scheduled policy overlay used on the policy read path (SQLAlchemy Core)."""
from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa

from ...core.ids import new_id
from . import tables as t
from .store import _Repo

_S = sa.String
PLATFORM_TENANT = "_platform"

config_versions = sa.Table(
    "config_versions", t.metadata,
    sa.Column("id", _S(64), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False),
    sa.Column("kind", _S(32), nullable=False),
    sa.Column("resource_id", _S(256), nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("action", _S(32), nullable=False),
    sa.Column("content", sa.JSON, nullable=True),  # None = resource deleted at this version
    sa.Column("content_hash", _S(64), nullable=False),
    sa.Column("diff", sa.JSON, nullable=False, default=list),
    sa.Column("actor", _S(256), nullable=False),
    sa.Column("reason", sa.Text, nullable=False, default=""),
    sa.Column("source_version", sa.Integer, nullable=True),  # rollback target
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.UniqueConstraint("tenant_id", "kind", "resource_id", "version",
                        name="uq_config_versions_resource"),
    sa.Index("ix_config_versions_lookup", "tenant_id", "kind", "resource_id"),
)

config_drafts = sa.Table(
    "config_drafts", t.metadata,
    sa.Column("id", _S(64), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("kind", _S(32), nullable=False),
    sa.Column("resource_id", _S(256), nullable=False),
    sa.Column("content", sa.JSON, nullable=False),
    # draft | staged | scheduled | published | discarded | aborted
    sa.Column("status", _S(16), nullable=False),
    sa.Column("rollout", sa.JSON, nullable=False, default=dict),
    sa.Column("reason", sa.Text, nullable=False, default=""),
    sa.Column("created_by", _S(256), nullable=False),
    sa.Column("published_by", _S(256), nullable=True),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.Column("updated_at", t.UTCDateTime, nullable=False),
    sa.Column("published_at", t.UTCDateTime, nullable=True),
)


def content_hash(content: Any) -> str:
    import json

    def canon(v: Any) -> Any:  # 50.0 and 50 must hash alike (JS round-trips drop the ".0")
        if isinstance(v, float) and v.is_integer():
            return int(v)
        if isinstance(v, dict):
            return {k: canon(x) for k, x in v.items()}
        if isinstance(v, list | tuple):
            return [canon(x) for x in v]
        return v

    raw = json.dumps(canon(content), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def app_bucket(application_id: str) -> int:
    """Stable 0..99 bucket for percentage rollouts."""
    return int(hashlib.sha256(application_id.encode()).hexdigest()[:8], 16) % 100


def _aware(dt):
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
    if dt is not None and dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def rollout_applies(status: str, rollout: dict, application_id: str | None,
                    now: datetime) -> bool:
    """Is a staged/scheduled draft in effect for this application right now (lazy)?"""
    if status == "scheduled":
        at = _aware(rollout.get("activate_at"))
        return at is not None and now >= at
    if status == "staged":
        if application_id is None:
            return False
        if application_id in (rollout.get("apps") or []):
            return True
        pct = rollout.get("percent")
        return pct is not None and app_bucket(application_id) < float(pct)
    return False


class SqlConfigRepo(_Repo):
    # ---- versions
    async def latest(self, tenant_id: str, kind: str, resource_id: str) -> dict | None:
        c = config_versions.c
        r = await self._one(sa.select(config_versions).where(
            c.tenant_id == tenant_id, c.kind == kind, c.resource_id == resource_id)
            .order_by(c.version.desc()).limit(1))
        return dict(r) if r else None

    async def latest_any_tenant(self, kind: str, resource_id: str) -> dict | None:
        c = config_versions.c
        r = await self._one(sa.select(config_versions).where(
            c.kind == kind, c.resource_id == resource_id).order_by(c.created_at.desc()).limit(1))
        return dict(r) if r else None

    async def add_version(self, row: dict) -> dict:
        """Append the next version for the resource (retries once on a version race)."""
        for attempt in range(3):
            prev = await self.latest(row["tenant_id"], row["kind"], row["resource_id"])
            values = {**row, "id": new_id("cfv"), "version": (prev["version"] + 1) if prev else 1,
                      "created_at": datetime.now(UTC)}
            try:
                await self._exec(sa.insert(config_versions).values(**values))
                return values
            except sa.exc.IntegrityError:
                if attempt == 2:
                    raise
        raise RuntimeError("unreachable")

    async def list_versions(self, tenant_id: str | None, kind: str | None,
                            resource_id: str | None, limit: int, cursor: str | None):
        c = config_versions.c
        where = []
        if tenant_id is not None:
            where.append(c.tenant_id == tenant_id)
        if kind:
            where.append(c.kind == kind)
        if resource_id:
            where.append(c.resource_id == resource_id)
        return await self._page(config_versions, where, c.created_at, c.id, limit, cursor,
                                True, dict)

    async def get_version(self, version_id: str, tenant_id: str | None) -> dict | None:
        c = config_versions.c
        where = [c.id == version_id] + ([c.tenant_id == tenant_id] if tenant_id else [])
        r = await self._one(sa.select(config_versions).where(*where))
        return dict(r) if r else None

    async def get_version_no(self, tenant_id: str, kind: str, resource_id: str, n: int
                             ) -> dict | None:
        c = config_versions.c
        r = await self._one(sa.select(config_versions).where(
            c.tenant_id == tenant_id, c.kind == kind, c.resource_id == resource_id,
            c.version == n))
        return dict(r) if r else None

    # ---- drafts / rollouts
    async def create_draft(self, row: dict) -> dict:
        now = datetime.now(UTC)
        values = {"id": new_id("drf"), "created_at": now, "updated_at": now,
                  "rollout": {}, **row}
        await self._exec(sa.insert(config_drafts).values(**values))
        return values

    async def get_draft(self, draft_id: str, tenant_id: str | None) -> dict | None:
        c = config_drafts.c
        where = [c.id == draft_id] + ([c.tenant_id == tenant_id] if tenant_id else [])
        r = await self._one(sa.select(config_drafts).where(*where))
        return dict(r) if r else None

    async def list_drafts(self, tenant_id: str | None, status: str | None, limit: int,
                          cursor: str | None):
        c = config_drafts.c
        where = []
        if tenant_id is not None:
            where.append(c.tenant_id == tenant_id)
        if status:
            where.append(c.status == status)
        return await self._page(config_drafts, where, c.created_at, c.id, limit, cursor,
                                True, dict)

    async def update_draft(self, draft_id: str, **fields) -> None:
        fields["updated_at"] = datetime.now(UTC)
        await self._exec(sa.update(config_drafts).where(config_drafts.c.id == draft_id)
                         .values(**fields))

    async def live_rollouts(self, tenant_id: str, kind: str | None = None) -> list[dict]:
        c = config_drafts.c
        where = [c.tenant_id == tenant_id, c.status.in_(["staged", "scheduled"])]
        if kind:
            where.append(c.kind == kind)
        return [dict(r) for r in await self._all(
            sa.select(config_drafts).where(*where).order_by(c.created_at, c.id))]


async def overlay_policies(engine, tenant_id: str, application_id: str | None, alias: str,
                           rows: list, now: datetime | None = None) -> list:
    """Lazily apply staged / due-scheduled policy drafts to `rows` (ModelPolicy list as returned
    by SqlPolicyRepo.find). Evaluated at read time: no background job is needed."""
    from ...contracts.policy import ModelPolicy
    live = await SqlConfigRepo(engine).live_rollouts(tenant_id, "policy")
    if not live:
        return rows
    now = now or datetime.now(UTC)
    out = {p.id: p for p in rows}
    order = [p.id for p in rows]
    for d in live:
        if not rollout_applies(d["status"], d["rollout"], application_id, now):
            continue
        try:
            pol = ModelPolicy(**d["content"])
        except Exception:  # noqa: BLE001  (a malformed draft must never break request serving)
            continue
        relevant = (pol.tenant_id == tenant_id
                    and (pol.application_id is None or pol.application_id == application_id)
                    and pol.model_alias in ("*", alias))
        if relevant:
            if pol.id not in out:
                order.append(pol.id)
            out[pol.id] = pol
        elif pol.id in out:
            del out[pol.id]  # the staged version no longer matches this scope
            order.remove(pol.id)
    return [out[i] for i in order if i in out]
