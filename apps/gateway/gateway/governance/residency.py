"""UC60: region metadata and region-pinned candidate filtering.

A model's region is `region:<name>` in its tags, else provider_configs.extra["region"].
A tenant with non-empty allowed_regions only keeps candidates whose region is in the list
(unknown region is dropped unless allow_unknown_region). Hooked from authz.engine.
"""
from __future__ import annotations

import sqlalchemy as sa

from ..contracts.registry import ModelConfig
from ..storage.sql import tables as t
from .policy import get_policy

REGION_TAG = "region:"


async def _provider_regions(engine) -> dict[str, str]:
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(t.provider_configs.c.name,
                                             t.provider_configs.c.extra))).all()
    out: dict[str, str] = {}
    for name, extra in rows:
        r = (extra or {}).get("region") if isinstance(extra, dict) else None
        if r:
            out[name] = str(r).lower()
    return out


def model_region(m: ModelConfig, provider_regions: dict[str, str]) -> str | None:
    for tag in m.tags:
        if tag.lower().startswith(REGION_TAG):
            return tag[len(REGION_TAG):].strip().lower() or None
    return provider_regions.get(m.provider)


async def region_drops(store, tenant_id: str, candidates: list[ModelConfig]) -> dict[str, str]:
    """alias -> reason for candidates the tenant's residency policy forbids."""
    engine = getattr(store, "engine", None)
    if engine is None:
        return {}
    pol = await get_policy(engine, tenant_id)
    if pol is None or not pol.allowed_regions:
        return {}
    provider_regions = await _provider_regions(engine)
    drops: dict[str, str] = {}
    for c in candidates:
        r = model_region(c, provider_regions)
        if r is None:
            if not pol.allow_unknown_region:
                drops[c.alias] = "region unknown and tenant restricts regions"
        elif r not in pol.allowed_regions:
            drops[c.alias] = f"region '{r}' not in tenant allowed_regions"
    return drops
