"""UC56 BYOK storage: per-tenant provider API keys, ciphertext only (AES-GCM, see
gateway.security.crypto). Own table on the shared metadata (created by SqlStore.init)."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from . import tables as t

_S = sa.String

tenant_provider_keys = sa.Table(
    "tenant_provider_keys", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("provider", _S(64), nullable=False),
    sa.Column("label", _S(200), nullable=False, default=""),
    sa.Column("ciphertext", sa.Text, nullable=False),
    sa.Column("key_id", _S(32), nullable=False),  # master key id that sealed the ciphertext
    sa.Column("last4", _S(8), nullable=False, default=""),
    sa.Column("extra", sa.JSON, nullable=False, default=dict),  # non-secret (resource, api_version)
    sa.Column("status", _S(16), nullable=False, default="active"),
    sa.Column("created_by", _S(256), nullable=True),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.Column("updated_at", t.UTCDateTime, nullable=False),
    sa.Column("rotated_at", t.UTCDateTime, nullable=True),
    sa.UniqueConstraint("tenant_id", "provider", name="uq_tenant_provider_key"),
)


class SqlByokRepo:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def _all(self, stmt) -> list[Any]:
        async with self.engine.connect() as conn:
            return list((await conn.execute(stmt)).mappings().all())

    async def get(self, tenant_id: str, provider: str) -> dict[str, Any] | None:
        c = tenant_provider_keys.c
        rows = await self._all(sa.select(tenant_provider_keys).where(
            c.tenant_id == tenant_id, c.provider == provider))
        return dict(rows[0]) if rows else None

    async def list(self, tenant_id: str | None) -> list[dict[str, Any]]:
        c = tenant_provider_keys.c
        stmt = sa.select(tenant_provider_keys).order_by(c.tenant_id, c.provider)
        if tenant_id:
            stmt = stmt.where(c.tenant_id == tenant_id)
        return [dict(r) for r in await self._all(stmt)]

    async def upsert(self, *, id: str, tenant_id: str, provider: str, label: str,
                     ciphertext: str, key_id: str, last4: str, extra: dict[str, Any],
                     created_by: str | None) -> dict[str, Any]:
        now = datetime.now(UTC)
        c = tenant_provider_keys.c
        async with self.engine.begin() as conn:
            res = await conn.execute(sa.update(tenant_provider_keys).where(
                c.tenant_id == tenant_id, c.provider == provider).values(
                label=label, ciphertext=ciphertext, key_id=key_id, last4=last4, extra=extra,
                status="active", updated_at=now, rotated_at=now))
            if res.rowcount == 0:
                await conn.execute(sa.insert(tenant_provider_keys).values(
                    id=id, tenant_id=tenant_id, provider=provider, label=label,
                    ciphertext=ciphertext, key_id=key_id, last4=last4, extra=extra,
                    status="active", created_by=created_by, created_at=now, updated_at=now))
        return (await self.get(tenant_id, provider)) or {}

    async def set_status(self, tenant_id: str, provider: str, status: str) -> bool:
        c = tenant_provider_keys.c
        async with self.engine.begin() as conn:
            res = await conn.execute(sa.update(tenant_provider_keys).where(
                c.tenant_id == tenant_id, c.provider == provider).values(
                status=status, updated_at=datetime.now(UTC)))
            return res.rowcount > 0

    async def reseal(self, tenant_id: str, provider: str, ciphertext: str, key_id: str) -> None:
        c = tenant_provider_keys.c
        async with self.engine.begin() as conn:
            await conn.execute(sa.update(tenant_provider_keys).where(
                c.tenant_id == tenant_id, c.provider == provider).values(
                ciphertext=ciphertext, key_id=key_id, updated_at=datetime.now(UTC)))

    async def delete(self, tenant_id: str, provider: str) -> bool:
        c = tenant_provider_keys.c
        async with self.engine.begin() as conn:
            res = await conn.execute(sa.delete(tenant_provider_keys).where(
                c.tenant_id == tenant_id, c.provider == provider))
            return res.rowcount > 0
