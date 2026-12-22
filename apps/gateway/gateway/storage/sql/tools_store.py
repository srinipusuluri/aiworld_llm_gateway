"""Tool Gateway persistence: tool registry, approvals, invocation log (SQLAlchemy Core)."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa

from . import tables as t
from .store import _Repo

_S = sa.String

tools = sa.Table(
    "tools", t.metadata,
    sa.Column("tenant_id", _S(128), primary_key=True),
    sa.Column("name", _S(64), primary_key=True),
    sa.Column("description", sa.Text, nullable=False, default=""),
    sa.Column("input_schema", sa.JSON, nullable=False, default=dict),
    sa.Column("kind", _S(16), nullable=False, default="builtin"),
    sa.Column("config", sa.JSON, nullable=False, default=dict),
    sa.Column("enabled", sa.Boolean, nullable=False, default=True),
    sa.Column("allowed_roles", sa.JSON, nullable=False, default=list),
    sa.Column("allowed_apps", sa.JSON, nullable=False, default=list),
    sa.Column("requires_approval", sa.Boolean, nullable=False, default=False),
    sa.Column("rate_limit_per_min", sa.Integer, nullable=False, default=60),
    sa.Column("risk_level", _S(16), nullable=False, default="low"),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.Column("updated_at", t.UTCDateTime, nullable=False),
)

tool_approvals = sa.Table(
    "tool_approvals", t.metadata,
    sa.Column("id", _S(64), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False),
    sa.Column("tool_name", _S(64), nullable=False),
    sa.Column("args_hash", _S(64), nullable=False),
    sa.Column("requested_by", _S(256), nullable=False),
    sa.Column("application_id", _S(128), nullable=True),
    sa.Column("status", _S(16), nullable=False),  # pending|approved|denied|consumed
    sa.Column("token_hash", _S(64), nullable=True),
    sa.Column("approved_by", _S(256), nullable=True),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.Column("expires_at", t.UTCDateTime, nullable=False),
    sa.Index("ix_tool_approvals_tenant", "tenant_id", "created_at"),
)

tool_invocations = sa.Table(
    "tool_invocations", t.metadata,
    sa.Column("id", _S(64), primary_key=True),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.Column("tenant_id", _S(128), nullable=False),
    sa.Column("application_id", _S(128), nullable=True),
    sa.Column("subject", _S(256), nullable=False),
    sa.Column("tool_name", _S(64), nullable=False),
    sa.Column("args_hash", _S(64), nullable=False),
    sa.Column("status", _S(24), nullable=False),
    sa.Column("error_code", _S(64), nullable=True),
    sa.Column("latency_ms", sa.Integer, nullable=False, default=0),
    sa.Column("output_bytes", sa.Integer, nullable=False, default=0),
    sa.Column("pii_redactions", sa.JSON, nullable=False, default=dict),
    sa.Column("request_id", _S(128), nullable=True),
    sa.Index("ix_tool_invocations_tenant", "tenant_id", "created_at"),
)


def _row(r) -> dict[str, Any]:
    return dict(r)


class ToolsRepo(_Repo):
    # ---- registry (every method is tenant scoped)
    async def get(self, tenant_id: str, name: str) -> dict | None:
        r = await self._one(sa.select(tools).where(
            tools.c.tenant_id == tenant_id, tools.c.name == name))
        return _row(r) if r else None

    async def list(self, tenant_id: str, enabled_only: bool = False) -> list[dict]:
        stmt = sa.select(tools).where(tools.c.tenant_id == tenant_id).order_by(tools.c.name)
        if enabled_only:
            stmt = stmt.where(tools.c.enabled.is_(True))
        return [_row(r) for r in await self._all(stmt)]

    async def create(self, rec: dict) -> None:
        await self._exec(sa.insert(tools).values(**rec))

    async def update(self, tenant_id: str, name: str, **fields) -> dict | None:
        fields["updated_at"] = datetime.now(UTC)
        await self._exec(sa.update(tools).where(
            tools.c.tenant_id == tenant_id, tools.c.name == name).values(**fields))
        return await self.get(tenant_id, name)

    async def delete(self, tenant_id: str, name: str) -> bool:
        return (await self._exec(sa.delete(tools).where(
            tools.c.tenant_id == tenant_id, tools.c.name == name))) > 0

    # ---- approvals
    async def create_approval(self, rec: dict) -> None:
        await self._exec(sa.insert(tool_approvals).values(**rec))

    async def get_approval(self, tenant_id: str, approval_id: str) -> dict | None:
        r = await self._one(sa.select(tool_approvals).where(
            tool_approvals.c.id == approval_id, tool_approvals.c.tenant_id == tenant_id))
        return _row(r) if r else None

    async def find_approval_by_token(self, tenant_id: str, token_hash: str) -> dict | None:
        r = await self._one(sa.select(tool_approvals).where(
            tool_approvals.c.token_hash == token_hash,
            tool_approvals.c.tenant_id == tenant_id))
        return _row(r) if r else None

    async def find_open_approval(self, tenant_id: str, tool: str, args_hash: str,
                                 requested_by: str, now: datetime) -> dict | None:
        c = tool_approvals.c
        r = await self._one(sa.select(tool_approvals).where(
            c.tenant_id == tenant_id, c.tool_name == tool, c.args_hash == args_hash,
            c.requested_by == requested_by, c.status == "pending", c.expires_at > now)
            .order_by(c.created_at.desc()).limit(1))
        return _row(r) if r else None

    async def transition_approval(self, tenant_id: str, approval_id: str, from_status: str,
                                  **values) -> bool:
        """Atomic compare-and-set on status; True if exactly one row changed."""
        c = tool_approvals.c
        n = await self._exec(sa.update(tool_approvals).where(
            c.id == approval_id, c.tenant_id == tenant_id, c.status == from_status)
            .values(**values))
        return n == 1

    async def list_approvals(self, tenant_id: str | None, status: str | None = None,
                             limit: int = 100) -> list[dict]:
        c = tool_approvals.c
        stmt = sa.select(tool_approvals).order_by(c.created_at.desc()).limit(min(limit, 500))
        if tenant_id is not None:
            stmt = stmt.where(c.tenant_id == tenant_id)
        if status:
            stmt = stmt.where(c.status == status)
        return [_row(r) for r in await self._all(stmt)]

    # ---- invocations
    async def log_invocation(self, rec: dict) -> None:
        await self._exec(sa.insert(tool_invocations).values(**rec))

    async def list_invocations(self, tenant_id: str | None, tool: str | None = None,
                               status: str | None = None, limit: int = 100) -> list[dict]:
        c = tool_invocations.c
        stmt = sa.select(tool_invocations).order_by(c.created_at.desc()).limit(min(limit, 500))
        if tenant_id is not None:
            stmt = stmt.where(c.tenant_id == tenant_id)
        if tool:
            stmt = stmt.where(c.tool_name == tool)
        if status:
            stmt = stmt.where(c.status == status)
        return [_row(r) for r in await self._all(stmt)]
