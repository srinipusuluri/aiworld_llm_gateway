"""Seed G5 analytics demo data: cost-tag mappings, platform/tenant alert rules and one SAMPLE
reconciliation run. Idempotent; never overwrites operator-edited rows. The sample run is
clearly synthetic (source 'seed-sample', both sides typed in here, not measured)."""
from __future__ import annotations

from datetime import UTC, datetime

from ..analytics import alerts as al
from ..config import Settings

_TAGS = (("acme", "salesforce-crm", "sales", "crm-assist"),
         ("globex", "support-bot", "support", "ticket-triage"))

_RULES = (
    ("alr_seed_breaker", None, al.RuleIn(
        name="Any provider circuit breaker open", type="breaker_open", threshold=0,
        severity="critical", cooldown_minutes=15)),
    ("alr_seed_acme_errors", "acme", al.RuleIn(
        name="acme error rate above 10% (15 min)", type="error_rate", threshold=10,
        window_minutes=15, severity="warning")),
    ("alr_seed_acme_denials", "acme", al.RuleIn(
        name="acme limit denials above 50 (15 min)", type="denials", threshold=50,
        window_minutes=15, severity="info")),
)

_SAMPLE_LINES = [
    {"date": "2026-01-01", "provider": "sample", "model": "sample-model", "invoice_cost_usd": 10.0,
     "gateway_cost_usd": 10.1, "invoice_tokens": 100000, "gateway_tokens": 100400,
     "gateway_requests": 40, "status": "match", "cost_variance_usd": 0.1,
     "cost_variance_pct": 1.0, "token_variance_pct": 0.4},
    {"date": "2026-01-02", "provider": "sample", "model": "sample-model", "invoice_cost_usd": 12.0,
     "gateway_cost_usd": 10.8, "invoice_tokens": 120000, "gateway_tokens": 108000,
     "gateway_requests": 44, "status": "variance", "cost_variance_usd": -1.2,
     "cost_variance_pct": -10.0, "token_variance_pct": -10.0},
    {"date": "2026-01-03", "provider": "sample", "model": "sample-small", "invoice_cost_usd": 2.0,
     "gateway_cost_usd": None, "invoice_tokens": 50000, "gateway_tokens": None,
     "gateway_requests": 0, "status": "missing_in_gateway", "cost_variance_usd": -2.0,
     "cost_variance_pct": -100.0, "token_variance_pct": -100.0},
]


async def seed_analytics(store, settings: Settings) -> dict[str, int]:
    created = {"cost_tags": 0, "alert_rules": 0, "recon_runs": 0}
    repo = store.analytics
    for tenant, app, tag, uc in _TAGS:
        if await store.applications.get(app, tenant) is None:
            continue
        if not any(x["application_id"] == app for x in await repo.list_tags(tenant)):
            await repo.set_tag(tenant, app, tag, uc)
            created["cost_tags"] += 1
    for rid, tenant, body in _RULES:
        if tenant and await store.tenants.get(tenant) is None:
            continue
        if await repo.get_rule(rid, None) is None:
            rec = al.new_rule_record(body, tenant)
            await repo.add_rule({**rec, "id": rid})
            created["alert_rules"] += 1
    if await repo.get_run("rec_seed_sample", None) is None:
        await repo.add_run({
            "id": "rec_seed_sample", "tenant_id": None, "provider": "sample",
            "source": "seed-sample", "tolerance_pct": 2.0, "period_from": "2026-01-01",
            "period_to": "2026-01-03",
            "summary": {"sample": True, "providers": ["sample"],
                        "note": "synthetic illustration, not measured data",
                        "totals": {"invoice_cost_usd": 24.0, "gateway_cost_usd": 20.9,
                                   "variance_usd": -3.1, "variance_pct": -12.9167,
                                   "within_tolerance": False},
                        "counts": {"match": 1, "variance": 1, "missing_in_gateway": 1,
                                   "missing_in_invoice": 0, "lines": 3}},
            "lines": _SAMPLE_LINES, "created_by": "seed",
            "created_at": datetime(2026, 1, 4, tzinfo=UTC)})
        created["recon_runs"] += 1
    return created
