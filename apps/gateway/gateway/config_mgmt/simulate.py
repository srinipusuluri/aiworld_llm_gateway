"""UC62: what-if simulator. Evaluates a draft policy set against sample requests without any
upstream provider call or any write."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from ..authz.engine import merge_policies
from ..contracts.admin import LogFilters
from ..contracts.policy import GuardrailPolicy, ModelPolicy
from ..guardrails.content import check_input
from ..guardrails.pii import redact_text

MAX_REQUESTS = 200


class DraftPolicy(BaseModel):
    application_id: str | None = None
    model_alias: str = "*"
    allowed: bool = True
    max_tokens: int | None = Field(None, ge=1)
    daily_token_budget: int | None = Field(None, ge=0)
    daily_cost_budget_usd: float | None = Field(None, ge=0)
    rpm_limit: int | None = Field(None, ge=1)
    locked: bool = False


class DraftSet(BaseModel):
    policies: list[DraftPolicy] = Field(default_factory=list)
    remove_policies: list[str] = Field(default_factory=list)  # policy ids to drop
    guardrails: dict[str, Any] | None = None  # partial overrides of the guardrail policy


class SimRequest(BaseModel):
    model: str
    application_id: str | None = None
    text: str | None = None
    max_tokens: int | None = None
    pii_counts: dict[str, int] | None = None  # when only counts are known (logged requests)
    ref: str | None = None


class FromLogs(BaseModel):
    limit: int = Field(50, ge=1, le=100)
    application_id: str | None = None
    model: str | None = None


class SimulateIn(BaseModel):
    tenant_id: str | None = None
    draft: DraftSet
    requests: list[SimRequest] = Field(default_factory=list)
    from_logs: FromLogs | None = None


def _pii_outcome(policy: GuardrailPolicy, req: SimRequest) -> dict:
    n = 0
    if req.text:
        n = len(redact_text(req.text, policy.pii_types or None).findings)
    elif req.pii_counts:
        types = set(policy.pii_types or [])
        n = sum(v for k, v in req.pii_counts.items() if not types or k in types)
    mode = policy.pii_mode
    if mode == "off":
        outcome = "unprotected" if n else "pass"
    elif mode == "block":
        outcome = "blocked" if n else "pass"
    else:
        outcome = "redacted" if n else "pass"
    if req.text and outcome != "blocked":
        verdict = check_input([{"role": "user", "content": req.text}], policy)
        if verdict.action == "block":
            outcome = "blocked"
    return {"mode": mode, "findings": n, "outcome": outcome}


def _eff_view(eff) -> dict:
    return {"allowed": eff.allowed, "max_tokens": eff.max_tokens, "rpm_limit": eff.rpm_limit,
            "daily_token_budget": eff.daily_token_budget,
            "daily_cost_budget_usd": eff.daily_cost_budget_usd}


def _scope_match(p: ModelPolicy, app: str | None, alias: str) -> bool:
    return (p.application_id is None or p.application_id == app) and p.model_alias in ("*", alias)


async def _load_logged(store, tenant_id: str, spec: FromLogs) -> list[SimRequest]:
    items, _ = await store.logs.list(tenant_id, LogFilters(model=spec.model), spec.limit, None)
    out: list[SimRequest] = []
    for r in items:
        if spec.application_id and r.application_id != spec.application_id:
            continue
        detail = await store.logs.get(r.request_id, tenant_id)
        counts = dict(getattr(detail, "pii_counts", None) or {}) if detail else {}
        out.append(SimRequest(model=r.model_alias, application_id=r.application_id,
                              max_tokens=r.output_tokens or None, ref=r.request_id,
                              pii_counts=counts,
                              text=getattr(detail, "prompt_preview", None) if detail else None))
    return out


async def simulate(store, settings, tenant_id: str, body: SimulateIn, can_override_locks: bool
                   ) -> dict:
    default_rpm = int(getattr(settings, "default_key_rpm", 60))
    reqs = list(body.requests)
    if body.from_logs:
        reqs.extend(await _load_logged(store, tenant_id, body.from_logs))
    reqs = reqs[:MAX_REQUESTS]

    cur_g = await store.guardrails.get(tenant_id) or GuardrailPolicy(tenant_id=tenant_id)
    new_g = cur_g
    warnings: list[str] = []
    if body.draft.guardrails:
        merged = {**cur_g.model_dump(), **body.draft.guardrails, "tenant_id": tenant_id,
                  "min_pii_mode": cur_g.min_pii_mode}
        new_g = GuardrailPolicy(**merged)  # validator clamps to the platform floor
        if new_g.pii_mode != body.draft.guardrails.get("pii_mode", new_g.pii_mode):
            warnings.append(f"draft pii_mode is looser than the platform floor "
                            f"'{cur_g.min_pii_mode}'; floor applied")

    # draft policies that collide with locked rows would be rejected at publish time
    all_cur: list[ModelPolicy] = []
    cursor = None
    while True:
        page, cursor = await store.policies.list(tenant_id, 200, cursor)
        all_cur.extend(page)
        if not cursor:
            break
    locked_keys = {(p.application_id, p.model_alias) for p in all_cur if p.locked}
    for dp in body.draft.policies:
        if (dp.application_id, dp.model_alias) in locked_keys and not can_override_locks:
            warnings.append(f"draft policy {dp.application_id or '*'}/{dp.model_alias} targets "
                            f"a locked policy and would be rejected for a tenant admin")
    draft_rows = [ModelPolicy(id=f"draft_{i}", tenant_id=tenant_id, **dp.model_dump())
                  for i, dp in enumerate(body.draft.policies)]
    draft_keys = {(p.application_id, p.model_alias) for p in draft_rows}

    results: list[dict] = []
    tally = {"allowed_both": 0, "denied_both": 0, "newly_denied": 0, "newly_allowed": 0,
             "limits_changed": 0, "pii_changed": 0, "unchanged": 0}
    for i, rq in enumerate(reqs):
        rows = await store.policies.find(tenant_id, rq.application_id, rq.model)
        proposed = [p for p in rows if p.id not in body.draft.remove_policies
                    and (p.application_id, p.model_alias) not in draft_keys]
        proposed += [p for p in draft_rows if _scope_match(p, rq.application_id, rq.model)]
        cur = merge_policies(rows, default_rpm)
        new = merge_policies(proposed, default_rpm)
        if rq.application_id:
            app = await store.applications.get(rq.application_id, tenant_id)
            if app is None or app.status != "active" or (
                    "*" not in app.allowed_models and rq.model not in app.allowed_models):
                cur.allowed = new.allowed = False
        pii_cur, pii_new = _pii_outcome(cur_g, rq), _pii_outcome(new_g, rq)
        changes: list[str] = []
        if cur.allowed and not new.allowed:
            verdict = "newly_denied"
        elif not cur.allowed and new.allowed:
            verdict = "newly_allowed"
        else:
            verdict = "allowed_both" if cur.allowed else "denied_both"
        for f in ("max_tokens", "rpm_limit", "daily_token_budget", "daily_cost_budget_usd"):
            if getattr(cur, f) != getattr(new, f):
                changes.append(f)
        if pii_cur["outcome"] != pii_new["outcome"] or pii_cur["mode"] != pii_new["mode"]:
            changes.append("pii")
        clamp = None
        if rq.max_tokens and new.max_tokens and rq.max_tokens > new.max_tokens:
            clamp = {"requested": rq.max_tokens, "would_be_clamped_to": new.max_tokens}
        if verdict == "newly_denied":
            tally["newly_denied"] += 1
        elif verdict == "newly_allowed":
            tally["newly_allowed"] += 1
        else:
            tally[verdict] += 1
        if verdict in ("allowed_both",) and any(c != "pii" for c in changes):
            tally["limits_changed"] += 1
        if "pii" in changes:
            tally["pii_changed"] += 1
        if verdict in ("allowed_both", "denied_both") and not changes:
            tally["unchanged"] += 1
        results.append({
            "index": i, "ref": rq.ref, "model": rq.model, "application_id": rq.application_id,
            "verdict": verdict, "changes": changes, "current": _eff_view(cur),
            "draft": _eff_view(new), "pii": {"current": pii_cur, "draft": pii_new},
            "clamp": clamp,
            "reasons_draft": new.reasons})
    return {"tenant_id": tenant_id, "evaluated": len(results), "upstream_calls": 0,
            "summary": tally, "warnings": warnings, "results": results}
