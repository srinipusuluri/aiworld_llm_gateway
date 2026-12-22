"""Merge LimitPolicy rows into an EffectiveLimits view (most restrictive wins)."""
from __future__ import annotations

from ..contracts.limits import FLAT_FIELDS, QUOTA_FIELDS, EffectiveLimits, LimitFields, LimitPolicy


def defaults_from_settings(settings) -> LimitFields:
    g = lambda n, d=None: getattr(settings, n, d)  # noqa: E731
    return LimitFields(
        max_calls_per_run=g("limits_default_max_calls_per_run", 50),
        max_tool_iterations_per_run=g("limits_default_max_tool_iterations", 25),
        max_run_duration_s=g("limits_default_max_run_duration_s", 3600),
        loop_max_repeats=g("limits_loop_max_repeats", 5),
        loop_window_s=g("limits_loop_window_s", 60),
        loop_max_tool_repeats=g("limits_loop_max_tool_repeats", 4),
        consumer_breaker_threshold=g("limits_consumer_threshold", 20),
        consumer_breaker_window_s=g("limits_consumer_window_s", 300),
        consumer_breaker_cooldown_s=g("limits_consumer_cooldown_s", 60),
        consumer_error_rate_min_calls=10,
        max_provider_attempts=g("limits_max_provider_attempts", 3),
        soft_limit_pct=g("limits_soft_limit_pct", 80),
        anomaly_spike_factor=g("limits_anomaly_spike_factor", 10.0),
        auto_throttle_s=300,
        max_embedding_inputs=g("limits_max_embedding_inputs", 2048),
    )


def _tighter(a, b):
    if a is None:
        return b
    if b is None:
        return a
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a or b)
    return min(a, b)


def _fold(rows: list[LimitPolicy], fields: tuple[str, ...]) -> dict:
    out: dict = {}
    for f in fields:
        v = None
        for r in rows:
            v = _tighter(v, getattr(r, f))
        if v is not None:
            out[f] = v
    return out


def merge_limit_policies(rows: list[LimitPolicy], defaults: LimitFields | None = None,
                         key_default_concurrency: int | None = None) -> EffectiveLimits:
    """Quota fields: min within each scope layer (they bind that layer's counters).
    Flat fields: min across all layers. Defaults only fill flat fields left unset."""
    rows = [r for r in rows if r.enabled]
    scopes: dict[str, LimitFields] = {}
    for sc in ("tenant", "app", "key"):
        layer = [r for r in rows if r.scope == sc]
        if layer:
            scopes[sc] = LimitFields(**_fold(layer, QUOTA_FIELDS))
    flat = _fold(rows, FLAT_FIELDS)
    applied: list[str] = []
    for f, v in ((defaults or LimitFields()).model_dump(exclude_none=True)).items():
        if f in FLAT_FIELDS and f not in flat:
            flat[f] = v
            applied.append(f)
    if key_default_concurrency and (scopes.get("key") is None
                                    or scopes["key"].max_concurrent is None):
        base = scopes.get("key") or LimitFields()
        scopes["key"] = base.model_copy(update={"max_concurrent": key_default_concurrency})
        applied.append("key.max_concurrent")
    return EffectiveLimits(
        scopes=scopes, flat=LimitFields(**flat), sources=[r.id for r in rows],
        locked_sources=[r.id for r in rows if r.locked], defaults_applied=applied)
