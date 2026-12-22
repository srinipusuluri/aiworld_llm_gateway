"""UC67: Prometheus text exposition (v0.0.4).

Counters/histogram come from SQL aggregates over request_logs (correct across serverless
instances; they reset only if rows are purged by retention). Breaker state, kill switches and
limit trips come from the KV / limits tables. Labels are low-cardinality by design: status,
provider, error code (top 40), model-breaker name (provider:model_id of configured models),
pause kind. No tenant, user, key or application labels.
"""
from __future__ import annotations

import hmac
import os
from typing import Any

from ..storage.sql.analytics_store import LATENCY_BUCKETS_MS

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
DENIAL_CODES = frozenset({
    "rate_limit_exceeded", "quota_exceeded", "call_quota_exceeded", "token_rate_exceeded",
    "spend_cap_exceeded", "concurrency_limit_exceeded", "run_limit_exceeded", "loop_detected",
    "consumer_circuit_open", "service_paused"})
VALIDATION_CODES = frozenset({
    "invalid_request", "capability_not_supported", "context_length_exceeded",
    "content_policy_violation", "pii_blocked", "request_too_large", "bulk_limit_exceeded",
    "template_not_found"})
_STATE_NUM = {"closed": 0, "half_open": 1, "open": 2}


def esc(v: Any) -> str:
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def metrics_token() -> str | None:
    return os.environ.get("METRICS_TOKEN") or None


def token_ok(presented: str | None) -> bool:
    expected = metrics_token()
    return bool(expected and presented
                and hmac.compare_digest(presented.encode(), expected.encode()))


class Exposition:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def family(self, name: str, kind: str, help_: str) -> None:
        self.lines.append(f"# HELP {name} {help_}")
        self.lines.append(f"# TYPE {name} {kind}")

    def sample(self, name: str, value: float | int, **labels: Any) -> None:
        lab = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
        self.lines.append(f"{name}{{{lab}}} {value}" if lab else f"{name} {value}")

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def render(snap: dict[str, Any], breakers: dict[str, str], pauses: dict[str, int],
           active_trips: dict[str, int]) -> str:
    x = Exposition()
    by = snap["by_status"]
    x.family("gateway_requests_total", "counter", "Chat requests by outcome and provider.")
    for r in sorted(by, key=lambda r: (r["status"], r["provider"] or "")):
        x.sample("gateway_requests_total", int(r["n"]), status=r["status"],
                 provider=r["provider"] or "none")
    x.family("gateway_errors_total", "counter", "Failed requests by gateway error code.")
    for code, n in sorted(snap["error_codes"].items()):
        x.sample("gateway_errors_total", n, code=code)
    codes = snap["error_codes"]
    x.family("gateway_denials_total", "counter",
             "Requests denied by rate limits, quotas, spend caps or kill switches.")
    x.sample("gateway_denials_total", sum(n for c, n in codes.items() if c in DENIAL_CODES))
    x.family("gateway_validation_failures_total", "counter",
             "Requests rejected by request validation (size, capability, content, PII).")
    x.sample("gateway_validation_failures_total",
             sum(n for c, n in codes.items() if c in VALIDATION_CODES))
    x.family("gateway_tokens_total", "counter", "Tokens processed.")
    x.sample("gateway_tokens_total", sum(int(r["i"]) for r in by), type="input")
    x.sample("gateway_tokens_total", sum(int(r["o"]) for r in by), type="output")
    x.family("gateway_cost_usd_total", "counter", "Recorded cost in USD.")
    x.sample("gateway_cost_usd_total", round(sum(float(r["c"]) for r in by), 6))
    x.family("gateway_cache_hits_total", "counter", "Responses served from the response cache.")
    x.sample("gateway_cache_hits_total", sum(int(r["hits"]) for r in by))
    x.family("gateway_fallbacks_total", "counter", "Requests answered by a fallback target.")
    x.sample("gateway_fallbacks_total", sum(int(r["fb"]) for r in by))

    lat = snap.get("latency") or {}
    x.family("gateway_request_duration_ms", "histogram", "Request latency in milliseconds.")
    for b in LATENCY_BUCKETS_MS:
        x.sample("gateway_request_duration_ms_bucket", int(lat.get(f"b{b}", 0)), le=b)
    n = int(lat.get("n", 0))
    x.sample("gateway_request_duration_ms_bucket", n, le="+Inf")
    x.sample("gateway_request_duration_ms_sum", int(lat.get("sum", 0)))
    x.sample("gateway_request_duration_ms_count", n)

    x.family("gateway_circuit_breaker_state", "gauge",
             "Circuit breaker state per configured model target: 0 closed, 1 half-open, 2 open.")
    for name, st in sorted(breakers.items()):
        x.sample("gateway_circuit_breaker_state", _STATE_NUM.get(st, 0), target=name)
    x.family("gateway_kill_switches_active", "gauge", "Active kill switches by kind.")
    for kind in ("global", "tenant", "app", "key", "model", "provider"):
        x.sample("gateway_kill_switches_active", pauses.get(kind, 0), kind=kind)
    x.family("gateway_limit_trips_active", "gauge", "Active automatic limit trips by kind.")
    for kind, k in sorted(active_trips.items()):
        x.sample("gateway_limit_trips_active", k, kind=kind)
    return x.text()
