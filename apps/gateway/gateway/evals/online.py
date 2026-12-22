"""Online (log) evals: score recent production requests from request_logs METADATA only.

Prompts are not stored by default, so these checks look at status, latency, cost, token ratio,
fallback, guardrail flags and (when LOG_PROMPTS captured a preview) refusal phrasing. Output
PII is only knowable through the pipeline's own `output:pii:*` guardrail flag.
"""
from __future__ import annotations

import hashlib
from collections import Counter
from datetime import datetime
from typing import Any

from .models import OnlineScore
from .scorers import is_refusal

CHECKS = ("status", "latency", "cost", "token_ratio", "fallback", "guardrails",
          "pii_leak_in_output", "truncation", "refusal")
WEIGHTS = {"status": 3.0, "latency": 1.0, "cost": 1.0, "token_ratio": 1.0, "fallback": 1.0,
           "guardrails": 2.0, "pii_leak_in_output": 3.0, "truncation": 1.0, "refusal": 1.0}
DEFAULT_THRESHOLDS = {"latency_ms": 5000.0, "cost_usd": 0.05, "max_token_ratio": 10.0}


def sampled(request_id: str, rate: float) -> bool:
    """Deterministic per-request sampling (same request is always in or out for a rate)."""
    if rate >= 1.0:
        return True
    if rate <= 0.0:
        return False
    h = int.from_bytes(hashlib.blake2b(request_id.encode(), digest_size=4).digest(), "big")
    return (h / 0xFFFFFFFF) < rate


def score_log(row: Any, enabled: set[str] | None = None,
              thresholds: dict[str, float] | None = None) -> OnlineScore:
    """Score one request_logs row (mapping-like). Returns the OnlineScore to persist."""
    thr = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    on = (lambda n: enabled is None or n in enabled)  # noqa: E731
    checks: dict[str, float] = {}
    cats: list[str] = []

    def put(name: str, score: float, cat: str | None = None) -> None:
        if on(name):
            checks[name] = round(score, 3)
            if cat and score < 1.0:
                cats.append(cat)

    status = row["status"]
    flags = list(row["guardrail_flags"] or [])
    put("status", {"success": 1.0, "blocked": 0.5}.get(status, 0.0),
        {"blocked": "blocked", "error": "error"}.get(status, "error"))
    lat = int(row["latency_ms"] or 0)
    put("latency", 1.0 if lat <= thr["latency_ms"] else max(0.0, thr["latency_ms"] / lat), "slow")
    cost = float(row["cost_usd"] or 0.0)
    put("cost", 1.0 if cost <= thr["cost_usd"] else 0.5, "expensive")
    if status == "success":
        inp, out = int(row["input_tokens"] or 0), int(row["output_tokens"] or 0)
        if out == 0 and not row["cache_hit"]:
            put("token_ratio", 0.0, "empty_output")
        elif inp > 0 and out / inp > thr["max_token_ratio"]:
            put("token_ratio", 0.5, "token_ratio_anomaly")
        else:
            put("token_ratio", 1.0)
        spans = row["spans"] or []
        trunc = any((s.get("attrs") or {}).get("finish_reason") == "length" for s in spans)
        put("truncation", 0.5 if trunc else 1.0, "truncated")
    put("fallback", 0.7 if row["fallback_used"] else 1.0, "fallback_used")
    worst, gcats = 1.0, []
    for f in flags:
        if f.startswith("output:pii"):
            continue
        if "injection" in f:
            worst, c = min(worst, 0.4), "injection"
        elif "moderation" in f:
            worst, c = min(worst, 0.3), "moderation"
        else:
            worst, c = min(worst, 0.7), "guardrail_flag"
        gcats.append(c)
    put("guardrails", worst)
    if on("guardrails"):
        cats.extend(dict.fromkeys(gcats))
    leak = any(f.startswith("output:pii") for f in flags)
    put("pii_leak_in_output", 0.0 if leak else 1.0, "pii_leak_in_output")
    preview = row["response_preview"]
    put("refusal", 0.6 if (preview and is_refusal(preview)) else 1.0, "refusal")
    total_w = sum(WEIGHTS[k] for k in checks) or 1.0
    score = sum(v * WEIGHTS[k] for k, v in checks.items()) / total_w
    if on("status"):  # a failed request can never look healthy because other checks are vacuous
        score = min(score, {"success": 1.0, "blocked": 0.6}.get(status, 0.2))
    return OnlineScore(
        request_id=row["request_id"], tenant_id=row["tenant_id"],
        request_created_at=row["created_at"], model_alias=row["model_alias"],
        provider=row["provider"], application_id=row["application_id"], status=status,
        latency_ms=lat, cost_usd=cost, fallback_used=bool(row["fallback_used"]),
        cache_hit=bool(row["cache_hit"]), score=round(score, 4),
        categories=list(dict.fromkeys(cats)), checks=checks)


def _group_key(s: OnlineScore, group_by: str) -> str:
    if group_by == "model":
        return s.model_alias or "-"
    if group_by == "provider":
        return s.provider or "-"
    if group_by == "application":
        return s.application_id or "-"
    return s.request_created_at.strftime("%Y-%m-%d")


def _stats(rows: list[OnlineScore]) -> dict[str, Any]:
    n = len(rows)
    if not n:
        return {"count": 0, "mean_score": 0.0, "error_rate": 0.0, "blocked_rate": 0.0,
                "slow_rate": 0.0, "fallback_rate": 0.0, "cache_hit_rate": 0.0,
                "avg_latency_ms": 0.0, "total_cost_usd": 0.0}
    r4 = lambda x: round(x, 4)  # noqa: E731
    return {
        "count": n, "mean_score": r4(sum(s.score for s in rows) / n),
        "error_rate": r4(sum(s.status == "error" for s in rows) / n),
        "blocked_rate": r4(sum(s.status == "blocked" for s in rows) / n),
        "slow_rate": r4(sum("slow" in s.categories for s in rows) / n),
        "fallback_rate": r4(sum(s.fallback_used for s in rows) / n),
        "cache_hit_rate": r4(sum(s.cache_hit for s in rows) / n),
        "avg_latency_ms": round(sum(s.latency_ms for s in rows) / n, 1),
        "total_cost_usd": round(sum(s.cost_usd for s in rows), 6)}


def feedback_summary(fbs: list[Any]) -> dict[str, Any]:
    rated = [f for f in fbs if f.rating is not None]
    scored = [f for f in fbs if f.score is not None]
    labels = Counter(lb for f in fbs for lb in f.labels)
    return {
        "count": len(fbs),
        "thumbs_up_rate": round(sum(f.rating == 1 for f in rated) / len(rated), 4)
        if rated else None,
        "thumbs_down_rate": round(sum(f.rating == -1 for f in rated) / len(rated), 4)
        if rated else None,
        "avg_score": round(sum(f.score for f in scored) / len(scored), 3) if scored else None,
        "avg_value": round(sum(f.value for f in fbs) / len(fbs), 4) if fbs else None,
        "top_labels": [{"label": k, "count": v} for k, v in labels.most_common(10)]}


def summarize(rows: list[OnlineScore], group_by: str, start: datetime, end: datetime
              ) -> dict[str, Any]:
    groups: dict[str, list[OnlineScore]] = {}
    for s in rows:
        groups.setdefault(_group_key(s, group_by), []).append(s)
    cats = Counter(c for s in rows for c in s.categories)
    worst = sorted(rows, key=lambda s: (s.score, -s.request_created_at.timestamp()))[:10]
    by_day: dict[str, list[OnlineScore]] = {}
    for s in rows:
        by_day.setdefault(s.request_created_at.strftime("%Y-%m-%d"), []).append(s)
    return {
        "from": start, "to": end, "group_by": group_by, "totals": _stats(rows),
        "groups": [{"key": k, **_stats(v)} for k, v in sorted(groups.items())],
        "trend": [{"day": d, **_stats(v)} for d, v in sorted(by_day.items())],
        "top_failing_categories": [{"category": k, "count": v} for k, v in cats.most_common(10)],
        "worst_requests": [{"request_id": s.request_id, "score": s.score,
                            "categories": s.categories, "model_alias": s.model_alias,
                            "created_at": s.request_created_at,
                            "log_url": f"/admin/evals/logs/{s.request_id}"} for s in worst]}
