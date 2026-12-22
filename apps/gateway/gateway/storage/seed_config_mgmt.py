"""G4 baseline versions: every existing policy/guardrail/limit/model/route gets a v1 row so the
first real edit has a 'before' to diff against. Idempotent (skips resources that have versions)."""
from __future__ import annotations

from ..config_mgmt.core import record_version, snapshot
from ..contracts.identity import Identity
from .sql.config_store import PLATFORM_TENANT


async def _pages(fn):
    cursor = None
    while True:
        items, cursor = await fn(cursor)
        for i in items:
            yield i
        if not cursor:
            return


async def seed_config_mgmt(store, settings) -> dict[str, int]:
    system = Identity(subject="system", tenant_id="_platform", roles=frozenset({"platform_admin"}),
                      auth_method="jwt")
    n = 0

    async def base(kind: str, rid: str, tenant: str) -> None:
        nonlocal n
        if await store.config.latest(tenant, kind, rid) is not None:
            return
        _, content = await snapshot(store, kind, rid)
        if content is not None and await record_version(
                store, system, kind=kind, resource_id=rid, tenant_id=tenant, content=content,
                action="baseline", reason="initial snapshot"):
            n += 1

    tenants = [t async for t in _pages(lambda c: store.tenants.list(200, c))]
    for t in tenants:
        async for p in _pages(lambda c, t=t: store.policies.list(t.id, 200, c)):
            await base("policy", p.id, t.id)
        await base("guardrails", t.id, t.id)
        async for lp in _pages(lambda c, t=t: store.limits.list(t.id, None, 200, c)):
            await base("limit", lp.id, t.id)
    for m in await store.models.list():
        await base("model", m.alias, PLATFORM_TENANT)
    for r in await store.routes.list():
        await base("route", r.alias, PLATFORM_TENANT)
    return {"config_baselines": n}
