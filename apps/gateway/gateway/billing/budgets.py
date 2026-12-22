"""Daily token/cost budgets over KVStore (UTC day keys, micro-USD ints)."""
from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from gateway.contracts.errors import GatewayError
from gateway.contracts.policy import EffectivePolicy, ModelPolicy, ScopedBudget
from gateway.storage.kv import KVStore

TTL_S = 2 * 86400


def budget_ident(scope: str, tenant_id: str, application_id: str | None, alias: str | None) -> str:
    """Counter identity for a budget scope (shared by the policy engine and BudgetService)."""
    if scope == "tenant":
        return tenant_id
    if scope == "app":
        return f"{tenant_id}:{application_id}"
    return f"{tenant_id}:{application_id or '-'}:{alias}"


class BudgetService:
    def __init__(self, kv: KVStore, clock: Callable[[], float] = time.time) -> None:
        self.kv = kv
        self.clock = clock

    def _day(self) -> str:
        return datetime.fromtimestamp(self.clock(), UTC).strftime("%Y-%m-%d")

    def _key(self, scope: str, ident: str, metric: str, day: str) -> str:
        return f"budget:{scope}:{ident}:{day}:{metric}"

    async def _int(self, key: str) -> int:
        raw = await self.kv.get(key)
        return int(raw) if raw else 0

    async def get_usage(
        self, tenant_id: str, application_id: str | None = None, day: str | None = None
    ) -> dict[str, Any]:
        day = day or self._day()
        scope, ident = ("app", application_id) if application_id else ("tenant", tenant_id)
        if application_id:
            ident = f"{tenant_id}:{application_id}"
        tokens = await self._int(self._key(scope, ident, "tokens", day))
        micro = await self._int(self._key(scope, ident, "cost", day))
        return {"date": day, "tokens": tokens, "cost_usd": micro / 1_000_000}

    async def check(
        self, tenant_id: str, policy: EffectivePolicy | ModelPolicy, est_tokens: int
    ) -> None:
        """`est_tokens` should include the reserved output (clamped max_tokens).

        Each scoped budget is compared with its OWN counter; a policy without scoped budgets
        falls back to the flat fields against tenant-wide usage."""
        scoped = list(getattr(policy, "scoped_budgets", None) or [])
        if not scoped:
            scoped = [ScopedBudget(
                scope="tenant", key=tenant_id, daily_token_budget=policy.daily_token_budget,
                daily_cost_budget_usd=policy.daily_cost_budget_usd)]
        day = self._day()
        for b in scoped:
            if b.daily_token_budget is None and b.daily_cost_budget_usd is None:
                continue
            tokens = await self._int(self._key(b.scope, b.key, "tokens", day))
            micro = await self._int(self._key(b.scope, b.key, "cost", day))
            if b.daily_token_budget is not None and tokens + est_tokens > b.daily_token_budget:
                raise GatewayError(
                    "quota_exceeded",
                    "Daily token budget exceeded",
                    headers={"Retry-After": self._retry()},
                )
            cb = b.daily_cost_budget_usd
            if cb is not None and micro >= round(cb * 1_000_000):
                raise GatewayError(
                    "quota_exceeded",
                    "Daily cost budget exceeded",
                    headers={"Retry-After": self._retry()},
                )

    def _retry(self) -> str:
        now = self.clock()
        return str(int(86400 - now % 86400))

    async def record(
        self, tenant_id: str, application_id: str | None, tokens: int, cost_usd: float,
        aliases: list[str] | tuple[str, ...] = (),
    ) -> None:
        """Increment the tenant, app and (for each alias) alias-scope counters."""
        day = self._day()
        micro = round(cost_usd * 1_000_000)
        scopes = [("tenant", budget_ident("tenant", tenant_id, None, None))]
        if application_id:
            scopes.append(("app", budget_ident("app", tenant_id, application_id, None)))
        for alias in dict.fromkeys(a for a in aliases if a):
            scopes.append(("alias", budget_ident("alias", tenant_id, None, alias)))
            if application_id:
                scopes.append(("alias", budget_ident("alias", tenant_id, application_id, alias)))
        for scope, ident in scopes:
            await self.kv.incr(self._key(scope, ident, "tokens", day), tokens, ttl_s=TTL_S)
            await self.kv.incr(self._key(scope, ident, "cost", day), micro, ttl_s=TTL_S)
