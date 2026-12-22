"""F5 demo limit policies. Idempotent: never overwrites operator-edited rows."""
from __future__ import annotations

from ..contracts.limits import LimitPolicy


def _policies() -> list[LimitPolicy]:
    return [
        # acme: tenant-wide envelope
        LimitPolicy(
            id="lim_acme_tenant", tenant_id="acme", scope="tenant", scope_id="acme",
            name="Acme tenant envelope", calls_per_minute=300, calls_per_day=20_000,
            tokens_per_minute=1_000_000, spend_per_day_usd=200.0, spend_per_month_usd=3000.0,
            max_concurrent=40, max_bulk_items=500),
        # acme/salesforce-crm: tight demo limits so runs/loops/breakers trip quickly
        LimitPolicy(
            id="lim_acme_crm", tenant_id="acme", scope="app", scope_id="salesforce-crm",
            name="Salesforce CRM app limits", calls_per_minute=60, calls_per_day=5_000,
            tokens_per_minute=200_000, spend_per_day_usd=50.0, spend_per_month_usd=1000.0,
            max_concurrent=8, user_calls_per_minute=20, user_tokens_per_minute=50_000,
            max_input_tokens=100_000, max_output_tokens=8_192, max_messages=200,
            max_tools=32, max_images=8, max_calls_per_run=12,
            max_tool_iterations_per_run=6, max_run_cost_usd=2.0, max_run_duration_s=900,
            loop_max_repeats=5, loop_window_s=60, consumer_breaker_threshold=15,
            consumer_breaker_window_s=300, consumer_breaker_cooldown_s=60,
            max_provider_attempts=3, soft_limit_pct=80, anomaly_spike_factor=10.0,
            auto_throttle=True),
        # globex: stricter
        LimitPolicy(
            id="lim_globex_tenant", tenant_id="globex", scope="tenant", scope_id="globex",
            name="Globex tenant limits", calls_per_minute=120, calls_per_day=10_000,
            tokens_per_minute=150_000, spend_per_day_usd=25.0, spend_per_month_usd=400.0,
            max_concurrent=10, max_bulk_items=10, max_batch_items=10, max_rag_ingest_docs=10,
            max_embedding_inputs=10, max_output_tokens=4_096, max_calls_per_run=20,
            max_tool_iterations_per_run=10, max_run_cost_usd=1.0,
            consumer_breaker_threshold=15, user_calls_per_minute=10),
        # platform-locked floor on globex: tenant_admin cannot loosen or delete
        LimitPolicy(
            id="lim_platform_globex_locked", tenant_id="globex", scope="tenant",
            scope_id="globex", name="Platform floor (locked)", locked=True,
            spend_per_month_usd=500.0, max_input_tokens=200_000, max_calls_per_run=100),
    ]


async def seed_limits(store, settings) -> dict[str, int]:
    repo = getattr(store, "limits", None)
    if repo is None:
        return {}
    n = 0
    for p in _policies():
        if await repo.get(p.id, p.tenant_id) is None:
            await repo.create(p)
            n += 1
    return {"limit_policies": n}
