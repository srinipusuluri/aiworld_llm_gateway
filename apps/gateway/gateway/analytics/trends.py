"""UC66: cost series, top movers and a SIMPLE month-end forecast.

Honesty notes: forecasts are statistical estimates from trailing daily spend only. They do not
know about launches, price changes or seasonality. The band is a rough 95% interval assuming
independent daily errors; treat it as indicative.
"""
from __future__ import annotations

import math
from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

MIN_FORECAST_DAYS = 5
LABEL_LINEAR = "simple linear projection (OLS on trailing daily spend; estimate, not a guarantee)"
LABEL_EWMA = "simple EWMA flat projection (alpha=0.3 level held constant; estimate)"


def daily_totals(rows: list[dict[str, Any]], start: date, end: date) -> list[dict[str, Any]]:
    """Zero-filled daily series for [start, end] inclusive."""
    by: dict[str, dict[str, float]] = defaultdict(lambda: {"cost_usd": 0.0, "requests": 0})
    for r in rows:
        by[r["date"]]["cost_usd"] += r["cost_usd"]
        by[r["date"]]["requests"] += r["requests"]
    out, d = [], start
    while d <= end:
        v = by.get(d.isoformat(), {"cost_usd": 0.0, "requests": 0})
        out.append({"key": d.isoformat(), "cost_usd": round(v["cost_usd"], 6),
                    "requests": int(v["requests"])})
        d += timedelta(days=1)
    return out


def weekly(series: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group a daily series into ISO weeks keyed by their Monday."""
    acc: dict[str, dict[str, float]] = {}
    for p in series:
        d = date.fromisoformat(p["key"])
        k = (d - timedelta(days=d.weekday())).isoformat()
        a = acc.setdefault(k, {"cost_usd": 0.0, "requests": 0, "days": 0})
        a["cost_usd"] += p["cost_usd"]
        a["requests"] += p["requests"]
        a["days"] += 1
    return [{"key": k, "cost_usd": round(v["cost_usd"], 6), "requests": int(v["requests"]),
             "days_covered": int(v["days"])} for k, v in sorted(acc.items())]


def movers(rows: list[dict[str, Any]], dim: str, cur: tuple[date, date],
           prev: tuple[date, date], top: int = 5) -> list[dict[str, Any]]:
    c: dict[str, float] = defaultdict(float)
    p: dict[str, float] = defaultdict(float)
    for r in rows:
        d = date.fromisoformat(r["date"])
        if cur[0] <= d <= cur[1]:
            c[r[dim]] += r["cost_usd"]
        elif prev[0] <= d <= prev[1]:
            p[r[dim]] += r["cost_usd"]
    out = []
    for k in set(c) | set(p):
        delta = c[k] - p[k]
        out.append({"key": k, "current_usd": round(c[k], 6), "previous_usd": round(p[k], 6),
                    "delta_usd": round(delta, 6),
                    "delta_pct": round(delta / p[k] * 100, 2) if p[k] else None,
                    "note": "new (no spend in previous window)" if not p[k] and c[k] else ""})
    out.sort(key=lambda x: -abs(x["delta_usd"]))
    return out[:top]


def _ols(ys: list[float]) -> tuple[float, float, float]:
    n = len(ys)
    xs = list(range(n))
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx if sxx else 0.0
    icpt = my - slope * mx
    resid = [y - (icpt + slope * x) for x, y in zip(xs, ys, strict=True)]
    s = math.sqrt(sum(r * r for r in resid) / max(1, n - 2))
    return slope, icpt, s


def _ewma(ys: list[float], alpha: float = 0.3) -> tuple[float, float]:
    level, errs = ys[0], []
    for y in ys[1:]:
        errs.append(y - level)
        level = alpha * y + (1 - alpha) * level
    s = math.sqrt(sum(e * e for e in errs) / max(1, len(errs)))
    return level, s


def forecast_month(rows: list[dict[str, Any]], as_of: date, method: str = "linear",
                   history_days: int = 30) -> dict[str, Any]:
    """Project month-end spend. Uses complete trailing days (< as_of) as the fit window; today's
    partial spend is kept as a floor. `rows` must cover at least the fit window and the month."""
    first = as_of.replace(day=1)
    last = as_of.replace(day=monthrange(as_of.year, as_of.month)[1])
    fit_start = max(as_of - timedelta(days=history_days), min(
        (date.fromisoformat(r["date"]) for r in rows), default=as_of))
    series = daily_totals(rows, fit_start, as_of - timedelta(days=1)) if fit_start < as_of else []
    # drop leading zero-days before the first observed spend (data simply did not exist yet)
    while series and series[0]["cost_usd"] == 0:
        series.pop(0)
    ys = [p["cost_usd"] for p in series]
    spent_today = sum(r["cost_usd"] for r in rows if r["date"] == as_of.isoformat())
    spent_mtd = sum(r["cost_usd"] for r in rows
                    if first.isoformat() <= r["date"] <= as_of.isoformat())
    remaining_days = (last - as_of).days + 1  # today (partial) .. month end
    base = {"as_of": as_of.isoformat(), "month": as_of.strftime("%Y-%m"),
            "spent_month_to_date_usd": round(spent_mtd, 6), "days_in_month": last.day,
            "days_remaining_incl_today": remaining_days, "fit_days": len(ys),
            "estimate": True}
    if len(ys) < MIN_FORECAST_DAYS:
        return {**base, "status": "insufficient_data",
                "label": f"need at least {MIN_FORECAST_DAYS} complete days of spend; have "
                         f"{len(ys)}. No forecast produced.",
                "projected_month_end_usd": None, "low_usd": None, "high_usd": None}
    n = len(ys)
    if method == "ewma":
        level, s = _ewma(ys)
        preds = [level] * remaining_days
        label = LABEL_EWMA
    else:
        slope, icpt, s = _ols(ys)
        preds = [max(0.0, icpt + slope * (n + k)) for k in range(remaining_days)]
        label = LABEL_LINEAR
    preds[0] = max(preds[0], spent_today)  # today cannot end below what was already spent
    before_today = spent_mtd - spent_today
    proj = before_today + sum(preds)
    half = 1.96 * s * math.sqrt(remaining_days)
    return {**base, "status": "ok", "method": "ewma" if method == "ewma" else "linear",
            "label": label,
            "projected_month_end_usd": round(proj, 6),
            "low_usd": round(max(spent_mtd, proj - half), 6),
            "high_usd": round(proj + half, 6),
            "band": "approx. 95% interval from residual std dev (independence assumed)",
            "daily_avg_trailing_usd": round(sum(ys) / n, 6)}


def budget_burn(rows: list[dict[str, Any]], as_of: date, budget_usd: float,
                projected: float | None) -> dict[str, Any]:
    first = as_of.replace(day=1)
    last = as_of.replace(day=monthrange(as_of.year, as_of.month)[1])
    spent = sum(r["cost_usd"] for r in rows if first.isoformat() <= r["date"] <= as_of.isoformat())
    recent = daily_totals(rows, as_of - timedelta(days=7), as_of - timedelta(days=1))
    rate = sum(p["cost_usd"] for p in recent) / 7
    left = budget_usd - spent
    out: dict[str, Any] = {
        "budget_usd": budget_usd, "spent_usd": round(spent, 6),
        "pct_used": round(spent / budget_usd * 100, 2) if budget_usd else None,
        "run_rate_usd_per_day_7d": round(rate, 6),
        "projected_month_end_usd": projected,
        "projected_pct_of_budget": (round(projected / budget_usd * 100, 2)
                                    if projected is not None and budget_usd else None),
        "will_exceed_budget": (projected > budget_usd) if projected is not None else None,
        "exhaustion_date": None,
        "label": "burn projection from the trailing 7-day average (estimate)",
    }
    if left <= 0:
        out["exhaustion_date"] = "already_exceeded"
    elif rate > 0:
        days = left / rate
        d = as_of + timedelta(days=math.ceil(days))
        out["exhaustion_date"] = d.isoformat() if d <= last else None
        out["days_until_exhausted"] = round(days, 1)
    return out
