"""F5 limits & safety contracts (policies, effective view, meters, pauses, trips)."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

LimitScope = Literal["tenant", "app", "key"]
PauseKind = Literal["global", "tenant", "app", "key", "model", "provider"]

# Quota-type fields count against the counters of the scope the policy row is attached to
# (a tenant row limits the tenant total, an app row the app total, a key row that key).
QUOTA_FIELDS: tuple[str, ...] = (
    "calls_per_minute", "calls_per_hour", "calls_per_day", "calls_per_month",
    "tokens_per_minute", "spend_per_hour_usd", "spend_per_day_usd", "spend_per_month_usd",
    "max_concurrent", "user_calls_per_minute", "user_calls_per_day", "user_tokens_per_minute",
)
# Flat fields are per-request / behavioural: the minimum across every matching row wins.
FLAT_FIELDS: tuple[str, ...] = (
    "max_input_tokens", "max_output_tokens", "max_messages", "max_tools", "max_images",
    "max_bulk_items", "max_batch_items", "max_rag_ingest_docs", "max_embedding_inputs",
    "max_calls_per_run", "max_tool_iterations_per_run", "max_run_cost_usd", "max_run_tokens",
    "max_run_duration_s", "loop_max_repeats", "loop_window_s", "loop_max_tool_repeats",
    "consumer_breaker_threshold", "consumer_breaker_window_s", "consumer_breaker_cooldown_s",
    "consumer_error_rate_pct", "consumer_error_rate_min_calls", "max_provider_attempts",
    "soft_limit_pct", "anomaly_spike_factor", "auto_throttle", "auto_throttle_s",
)


class LimitFields(BaseModel):
    """Every limit knob; None = not set at this layer."""

    # --- 1. call-count quotas (fixed windows, UTC-aligned)
    calls_per_minute: int | None = Field(None, ge=1)
    calls_per_hour: int | None = Field(None, ge=1)
    calls_per_day: int | None = Field(None, ge=1)
    calls_per_month: int | None = Field(None, ge=1)
    # --- 2. token rate and spend caps
    tokens_per_minute: int | None = Field(None, ge=1)
    spend_per_hour_usd: float | None = Field(None, gt=0)
    spend_per_day_usd: float | None = Field(None, gt=0)
    spend_per_month_usd: float | None = Field(None, gt=0)
    # --- 3. concurrency (<=256: leases are slot keys)
    max_concurrent: int | None = Field(None, ge=1, le=256)
    # --- 11. per end-user fairness (request `user`) within the scope
    user_calls_per_minute: int | None = Field(None, ge=1)
    user_calls_per_day: int | None = Field(None, ge=1)
    user_tokens_per_minute: int | None = Field(None, ge=1)

    # --- 4. per-request caps
    max_input_tokens: int | None = Field(None, ge=1)
    max_output_tokens: int | None = Field(None, ge=1)
    max_messages: int | None = Field(None, ge=1)
    max_tools: int | None = Field(None, ge=0)
    max_images: int | None = Field(None, ge=0)
    max_bulk_items: int | None = Field(None, ge=1)
    max_batch_items: int | None = Field(None, ge=1)
    max_rag_ingest_docs: int | None = Field(None, ge=1)
    max_embedding_inputs: int | None = Field(None, ge=1)
    # --- 5. run-level circuit breaker
    max_calls_per_run: int | None = Field(None, ge=1)
    max_tool_iterations_per_run: int | None = Field(None, ge=1)
    max_run_cost_usd: float | None = Field(None, gt=0)
    max_run_tokens: int | None = Field(None, ge=1)
    max_run_duration_s: int | None = Field(None, ge=1)
    # --- 6. loop / duplicate guard
    loop_max_repeats: int | None = Field(None, ge=1)
    loop_window_s: int | None = Field(None, ge=1, le=3600)
    loop_max_tool_repeats: int | None = Field(None, ge=2)
    # --- 7. consumer (abuse) breaker
    consumer_breaker_threshold: int | None = Field(None, ge=1)
    consumer_breaker_window_s: int | None = Field(None, ge=1)
    consumer_breaker_cooldown_s: int | None = Field(None, ge=1)
    consumer_error_rate_pct: float | None = Field(None, gt=0, le=100)
    consumer_error_rate_min_calls: int | None = Field(None, ge=1)
    # --- 9. retry budget
    max_provider_attempts: int | None = Field(None, ge=1)
    # --- 2/10. soft limit + anomaly
    soft_limit_pct: int | None = Field(None, ge=1, le=100)
    anomaly_spike_factor: float | None = Field(None, gt=1)
    auto_throttle: bool | None = None
    auto_throttle_s: int | None = Field(None, ge=10)


class LimitPolicyIn(LimitFields):
    tenant_id: str | None = None
    scope: LimitScope = "tenant"
    scope_id: str | None = None  # tenant id | application id | api key id (None = tenant)
    name: str = Field("", max_length=200)
    enabled: bool = True
    locked: bool | None = None  # platform_admin only; None = keep existing / unlocked


class LimitPolicy(LimitFields):
    id: str
    tenant_id: str
    scope: LimitScope
    scope_id: str
    name: str = ""
    enabled: bool = True
    locked: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None


class EffectiveLimits(BaseModel):
    scopes: dict[str, LimitFields] = Field(default_factory=dict)  # tenant/app/key quotas
    flat: LimitFields = Field(default_factory=LimitFields)  # min across rows + defaults
    sources: list[str] = Field(default_factory=list)  # policy ids merged
    locked_sources: list[str] = Field(default_factory=list)
    defaults_applied: list[str] = Field(default_factory=list)


class Meter(BaseModel):
    control: str  # calls | tokens | spend_usd | concurrency | user_calls | user_tokens
    scope: str  # tenant | app | key | user
    window: str  # minute | hour | day | month | inflight
    used: float
    limit: float
    pct: float
    remaining: float
    resets_in_s: int | None = None
    state: Literal["ok", "warning", "exceeded"] = "ok"


class UsageMeters(BaseModel):
    tenant_id: str
    application_id: str | None = None
    api_key_id: str | None = None
    user: str | None = None
    meters: list[Meter] = Field(default_factory=list)
    paused: list[dict[str, Any]] = Field(default_factory=list)
    throttled: bool = False


class RunStats(BaseModel):
    run_id: str
    tenant_id: str
    application_id: str | None = None
    calls: int = 0
    tool_iterations: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    age_s: float = 0.0
    started_at: datetime | None = None
    tripped: bool = False
    trip: dict[str, Any] | None = None
    limits: dict[str, Any] = Field(default_factory=dict)  # max_* and remaining


class PauseIn(BaseModel):
    kind: PauseKind
    target: str = Field("*", min_length=1, max_length=256)
    reason: str = Field("", max_length=500)
    expires_in_s: int | None = Field(None, ge=1)
    tenant_id: str | None = None  # needed for app/key pauses by a platform admin


class ResumeIn(BaseModel):
    kind: PauseKind
    target: str = Field("*", min_length=1, max_length=256)
    tenant_id: str | None = None


class PauseRecord(BaseModel):
    id: str  # "{kind}:{target}"
    kind: PauseKind
    target: str
    tenant_id: str | None = None
    reason: str = ""
    created_by: str = ""
    locked: bool = False  # set by platform_admin: a tenant admin cannot resume it
    created_at: datetime
    expires_at: datetime | None = None


class TripRecord(BaseModel):
    id: str
    kind: Literal["run", "consumer"]
    tenant_id: str
    application_id: str | None = None
    subject: str  # run id | "app/key"
    details: dict[str, Any] = Field(default_factory=dict)
    tripped_at: datetime
    expires_at: datetime
    cleared_at: datetime | None = None
    cleared_by: str | None = None


class ConsumerResetIn(BaseModel):
    tenant_id: str | None = None
    application_id: str | None = None
    api_key_id: str


class TopConsumer(BaseModel):
    key: str
    requests: int
    errors: int = 0
    cost_usd: float = 0.0


class LimitStatus(BaseModel):
    pauses: list[PauseRecord]
    tripped_runs: list[TripRecord]
    tripped_consumers: list[TripRecord]
    top_consumers_today: list[TopConsumer]
    generated_at: datetime
