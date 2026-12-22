"""C5/C7 policy engine: RBAC checks, tenant scoping, ABAC model-policy merge."""
from __future__ import annotations

from dataclasses import dataclass

from ..billing.budgets import budget_ident
from ..contracts.identity import Identity
from ..contracts.policy import EffectivePolicy, ModelPolicy, ScopedBudget
from ..contracts.registry import ModelConfig
from .permissions import has_permission

DEFAULT_RPM = 60


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""
    policy_id: str | None = None


def _min(values: list) -> int | float | None:
    vals = [v for v in values if v is not None]
    return min(vals) if vals else None


def merge_policies(rows: list[ModelPolicy], default_rpm: int = DEFAULT_RPM
                   ) -> EffectivePolicy:
    """Merge unmerged layers. Deny wins; numeric limits take the minimum."""
    reasons: list[str] = []
    allowed = True
    for p in rows:
        if not p.allowed:
            allowed = False
            reasons.append(f"denied by policy {p.id} (alias '{p.model_alias}')")
    rpm = _min([p.rpm_limit for p in rows])
    scoped: list[ScopedBudget] = []
    for p in rows:
        if p.daily_token_budget is None and p.daily_cost_budget_usd is None:
            continue
        if p.application_id and p.model_alias != "*":
            scope = "alias"
        elif p.application_id:
            scope = "app"
        elif p.model_alias != "*":
            scope = "alias"
        else:
            scope = "tenant"
        scoped.append(ScopedBudget(
            scope=scope, key=budget_ident(scope, p.tenant_id, p.application_id, p.model_alias),
            daily_token_budget=p.daily_token_budget,
            daily_cost_budget_usd=p.daily_cost_budget_usd))
    return EffectivePolicy(
        scoped_budgets=scoped,
        allowed=allowed,
        max_tokens=_min([p.max_tokens for p in rows]),
        daily_token_budget=_min([p.daily_token_budget for p in rows]),
        daily_cost_budget_usd=_min([p.daily_cost_budget_usd for p in rows]),
        rpm_limit=int(rpm) if rpm is not None else default_rpm,
        reasons=reasons,
    )


def _tighter(a, b):
    return _min([a, b])


class PolicyEngine:
    def __init__(self, store, settings=None) -> None:
        self.store = store
        self.default_rpm = int(getattr(settings, "default_key_rpm", DEFAULT_RPM))

    # ---- RBAC / tenancy
    def check_permission(self, identity: Identity, permission: str) -> Decision:
        if has_permission(identity.roles, permission):
            return Decision(True)
        return Decision(False, f"missing permission '{permission}'")

    def check_tenant_access(self, identity: Identity, tenant_id: str) -> Decision:
        if "platform_admin" in identity.roles:
            return Decision(True)
        if tenant_id == identity.tenant_id:
            return Decision(True)
        return Decision(False, "cross-tenant access denied")

    # ---- ABAC
    async def _deny(self, reason: str) -> EffectivePolicy:
        return EffectivePolicy(allowed=False, rpm_limit=self.default_rpm, reasons=[reason])

    async def _tenant_gate(self, identity: Identity):
        """Returns (tenant, deny_reason|None)."""
        tenant = await self.store.tenants.get(identity.effective_tenant_id)
        if tenant is None:
            return None, "tenant not found"
        if tenant.status == "suspended":
            return tenant, "tenant is suspended"
        return tenant, None

    async def _merged(self, identity: Identity, alias: str) -> EffectivePolicy:
        rows = await self.store.policies.find(
            identity.effective_tenant_id, identity.application_id, alias)
        return merge_policies(rows, self.default_rpm)

    async def effective_model_policy(self, identity: Identity, alias: str
                                     ) -> EffectivePolicy:
        tenant, bad = await self._tenant_gate(identity)
        if bad:
            return await self._deny(bad)
        eff = await self._merged(identity, alias)
        if identity.application_id:
            app = await self.store.applications.get(
                identity.application_id, identity.effective_tenant_id)
            if app is None:
                eff.allowed = False
                eff.reasons.append("application not found")
            elif app.status != "active":
                eff.allowed = False
                eff.reasons.append(f"application is {app.status}")
            elif "*" not in app.allowed_models and alias not in app.allowed_models:
                eff.allowed = False
                eff.reasons.append(
                    f"model '{alias}' not in application allowed_models")
        return eff

    async def filter_candidates(self, identity: Identity, alias: str,
                                candidates: list[ModelConfig]
                                ) -> tuple[list[ModelConfig], EffectivePolicy]:
        """Policy is checked against the requested alias and each candidate's alias.
        The returned EffectivePolicy is the requested-alias policy tightened (min) with
        the limits of surviving candidates; denial reasons are accumulated."""
        base = await self.effective_model_policy(identity, alias)
        if not base.allowed:
            return [], base
        tenant, _ = await self._tenant_gate(identity)
        external_ok = tenant.settings.allow_external_providers if tenant else True

        from ..governance.residency import region_drops  # UC60 data-residency filter

        region_blocked = await region_drops(self.store, identity.effective_tenant_id, candidates)
        kept: list[ModelConfig] = []
        reasons = list(base.reasons)
        eff = base.model_copy(deep=True)
        for c in candidates:
            if not external_ok and "private" not in c.tags:
                reasons.append(
                    f"candidate '{c.alias}' dropped: external providers not allowed")
                continue
            if c.alias in region_blocked:
                reasons.append(f"candidate '{c.alias}' dropped: {region_blocked[c.alias]}")
                continue
            if c.alias != alias:
                cp = await self._merged(identity, c.alias)
                if not cp.allowed:
                    reasons.extend(f"candidate '{c.alias}' {r}" for r in cp.reasons)
                    continue
                eff.max_tokens = _tighter(eff.max_tokens, cp.max_tokens)
                eff.daily_token_budget = _tighter(
                    eff.daily_token_budget, cp.daily_token_budget)
                eff.daily_cost_budget_usd = _tighter(
                    eff.daily_cost_budget_usd, cp.daily_cost_budget_usd)
                known = {(b.scope, b.key) for b in eff.scoped_budgets}
                eff.scoped_budgets.extend(
                    b for b in cp.scoped_budgets if (b.scope, b.key) not in known)
                if cp.rpm_limit < eff.rpm_limit:
                    eff.rpm_limit = cp.rpm_limit
            kept.append(c)
        if not kept:
            eff.allowed = False
            reasons.append("no candidate models permitted by policy")
        eff.reasons = reasons
        return kept, eff
