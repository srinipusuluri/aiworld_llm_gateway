"""Seed the Tool Gateway registry (idempotent; never overwrites operator edits)."""
from __future__ import annotations

from datetime import UTC, datetime

from ..config import Settings
from ..tools.builtin import DEFAULT_SPECS

# tenant -> tool names registered DISABLED (globex disallows these two; export is off everywhere)
_DISABLED = {"acme": {"export_customers"},
             "globex": {"create_support_case", "lookup_customer", "export_customers"}}


async def seed_tools(store, settings: Settings) -> dict[str, int]:
    created = 0
    now = datetime.now(UTC)
    for tenant in ("acme", "globex"):
        if await store.tenants.get(tenant) is None:
            continue
        for name, spec in DEFAULT_SPECS.items():
            if await store.tools.get(tenant, name) is not None:
                continue
            await store.tools.create({
                "tenant_id": tenant, "name": name, "description": spec["description"],
                "input_schema": spec["schema"], "kind": "builtin", "config": {"impl": name},
                "enabled": name not in _DISABLED[tenant], "allowed_roles": [],
                "allowed_apps": [], "requires_approval": spec["requires_approval"],
                "rate_limit_per_min": spec["rate"], "risk_level": spec["risk"],
                "created_at": now, "updated_at": now})
            created += 1
    return {"tools": created}
