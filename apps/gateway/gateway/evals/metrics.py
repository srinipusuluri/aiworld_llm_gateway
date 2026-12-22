"""Aggregates, run comparison (win/loss/tie + bootstrap CI) and the regression gate."""
from __future__ import annotations

import math
import random
from typing import Any

from .models import Result, Run


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] if lo == hi else s[lo] + (s[hi] - s[lo]) * (k - lo)


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def aggregate_target(results: list[Result]) -> dict[str, Any]:
    done = [r for r in results if r.status != "claimed"]
    n = len(done)
    errors = [r for r in done if r.status == "error"]
    lat = [float(r.latency_ms) for r in done if r.status == "ok"]
    per: dict[str, list[tuple[float, bool]]] = {}
    for r in done:
        for s in r.scores:
            per.setdefault(s.name, []).append((s.score, s.passed))
    flags: dict[str, int] = {}
    for r in done:
        for f in r.flags:
            flags[f] = flags.get(f, 0) + 1
    passed = sum(1 for r in done if r.passed)
    return {
        "n": n,
        "passed": passed,
        "pass_rate": round(passed / n, 4) if n else 0.0,
        "mean_score": round(_mean([r.score for r in done]), 4),
        "scorers": {k: {"mean_score": round(_mean([a for a, _ in v]), 4),
                        "pass_rate": round(sum(1 for _, p in v if p) / len(v), 4)}
                    for k, v in per.items()},
        "latency_p50_ms": round(percentile(lat, 0.5), 1),
        "latency_p95_ms": round(percentile(lat, 0.95), 1),
        "total_cost_usd": round(sum(r.cost_usd for r in done), 6),
        "input_tokens": sum(r.input_tokens for r in done),
        "output_tokens": sum(r.output_tokens for r in done),
        "error_rate": round(len(errors) / n, 4) if n else 0.0,
        "fallback_rate": round(sum(1 for r in done if r.fallback_used) / n, 4) if n else 0.0,
        "flags": flags,
    }


def aggregate_run(run: Run, results: list[Result]) -> dict[str, Any]:
    by: dict[int, list[Result]] = {}
    for r in results:
        by.setdefault(r.target_idx, []).append(r)
    targets = []
    for idx, tgt in enumerate(run.targets):
        agg = aggregate_target(by.get(idx, []))
        agg.update({"target_idx": idx, "label": tgt.display(), "model": tgt.model})
        targets.append(agg)
    return {"targets": targets}


def bootstrap_ci(diffs: list[float], iters: int = 1000, seed: int = 7) -> dict[str, float]:
    """95% percentile bootstrap CI for the mean of paired score differences (deterministic)."""
    if not diffs:
        return {"mean": 0.0, "low": 0.0, "high": 0.0}
    rng = random.Random(seed)
    n = len(diffs)
    means = sorted(sum(diffs[rng.randrange(n)] for _ in range(n)) / n for _ in range(iters))
    return {"mean": round(_mean(diffs), 4), "low": round(means[int(0.025 * iters)], 4),
            "high": round(means[int(0.975 * iters) - 1], 4)}


def compare_targets(results: list[Result], a: int, b: int, max_diffs: int = 200) -> dict[str, Any]:
    ra = {r.item_id: r for r in results if r.target_idx == a and r.status != "claimed"}
    rb = {r.item_id: r for r in results if r.target_idx == b and r.status != "claimed"}
    wins = losses = ties = 0
    diffs: list[float] = []
    items: list[dict[str, Any]] = []
    for item_id in sorted(set(ra) & set(rb)):
        x, y = ra[item_id], rb[item_id]
        d = x.score - y.score
        diffs.append(d)
        if abs(d) < 1e-9:
            winner = "tie"
            ties += 1
        elif d > 0:
            winner = "a"
            wins += 1
        else:
            winner = "b"
            losses += 1
        if winner != "tie" or x.passed != y.passed or (x.output or "") != (y.output or ""):
            items.append({"item_id": item_id, "winner": winner, "a_score": x.score,
                          "b_score": y.score, "a_passed": x.passed, "b_passed": y.passed,
                          "a_output": x.output, "b_output": y.output,
                          "a_request_id": x.request_id, "b_request_id": y.request_id})
    ci = bootstrap_ci(diffs)
    significant = ci["low"] > 0 or ci["high"] < 0
    note = (f"A wins {wins}, B wins {losses}, ties {ties}; mean score diff (A-B) "
            f"{ci['mean']:+.3f} (95% bootstrap CI {ci['low']:+.3f}..{ci['high']:+.3f}) - "
            + ("CI excludes 0" if significant else "not statistically distinguishable")
            + f" on n={len(diffs)} paired items.")
    return {"n_paired": len(diffs), "a_wins": wins, "b_wins": losses, "ties": ties,
            "mean_diff": ci, "significant": significant, "note": note,
            "items": items[:max_diffs]}


def _pct_increase(base: float, cand: float) -> float:
    if base <= 0:
        return 0.0 if cand <= 0 else 100.0
    return (cand - base) / base * 100.0


def evaluate_gate(candidate: dict[str, Any], baseline: dict[str, Any],
                  thresholds: dict[str, float]) -> list[dict[str, Any]]:
    """Compare per-target aggregates (matched by label, else by index). Returns violations."""
    base_by_label = {t["label"]: t for t in baseline.get("targets", [])}
    violations: list[dict[str, Any]] = []

    def add(target: str, metric: str, base: float, cand: float, thr: float, msg: str) -> None:
        violations.append({"target": target, "metric": metric, "baseline": round(base, 4),
                           "candidate": round(cand, 4), "threshold": thr, "message": msg})

    for i, c in enumerate(candidate.get("targets", [])):
        b = base_by_label.get(c["label"])
        if b is None and i < len(baseline.get("targets", [])):
            b = baseline["targets"][i]
        label = c["label"]
        mp = thresholds.get("min_pass_rate")
        if mp is not None and c["pass_rate"] < mp:
            add(label, "pass_rate", b["pass_rate"] if b else 0.0, c["pass_rate"], mp,
                f"pass rate {c['pass_rate']:.2%} is below the minimum {mp:.2%}")
        if b is None:
            continue
        ms = thresholds.get("max_score_drop")
        drop = b["mean_score"] - c["mean_score"]
        if ms is not None and drop > ms + 1e-12:
            add(label, "mean_score", b["mean_score"], c["mean_score"], ms,
                f"mean score dropped by {drop:.3f} (allowed {ms:.3f})")
        mc = thresholds.get("max_cost_increase_pct")
        inc = _pct_increase(b["total_cost_usd"], c["total_cost_usd"])
        if mc is not None and inc > mc + 1e-9:
            add(label, "total_cost_usd", b["total_cost_usd"], c["total_cost_usd"], mc,
                f"cost increased {inc:.1f}% (allowed {mc:.1f}%)")
        ml = thresholds.get("max_p95_latency_increase_pct")
        linc = _pct_increase(b["latency_p95_ms"], c["latency_p95_ms"])
        if ml is not None and linc > ml + 1e-9:
            add(label, "latency_p95_ms", b["latency_p95_ms"], c["latency_p95_ms"], ml,
                f"p95 latency increased {linc:.1f}% (allowed {ml:.1f}%)")
    return violations
