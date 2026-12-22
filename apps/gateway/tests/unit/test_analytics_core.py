"""G5 pure-logic tests: reconciliation maths, forecast honesty, CSV safety, metrics format."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from gateway.analytics import metrics, reconcile, showback, trends
from gateway.contracts.errors import GatewayError


def test_compare_tolerance_boundary_and_zero_invoice():
    inv = reconcile.normalize_lines([
        {"date": "2026-01-01", "provider": "P", "model": "M", "cost_usd": 100},
        {"date": "2026-01-02", "provider": "p", "model": "m", "cost_usd": 100},
        {"date": "2026-01-03", "provider": "p", "model": "m", "cost_usd": 0}])
    gw = [{"date": "2026-01-01", "provider": "p", "model": "m", "input_tokens": 1,
           "output_tokens": 1, "cost_usd": 102.0, "requests": 1},
          {"date": "2026-01-02", "provider": "p", "model": "m", "input_tokens": 1,
           "output_tokens": 1, "cost_usd": 102.01, "requests": 1},
          {"date": "2026-01-03", "provider": "p", "model": "m", "input_tokens": 0,
           "output_tokens": 0, "cost_usd": 0.5, "requests": 1}]
    out = reconcile.compare(inv, gw, 2.0)
    st = [x["status"] for x in out["lines"]]
    assert st == ["match", "variance", "variance"]
    assert out["lines"][2]["cost_variance_pct"] is None  # division by zero is not hidden as 0
    assert out["totals"]["variance_usd"] == pytest.approx(4.51)


def test_duplicate_lines_aggregate_and_csv_aliases():
    rows = reconcile.parse_csv("Date,Vendor,SKU,Prompt_Tokens,Completion_Tokens,Amount\n"
                               "2026-02-01,OpenAI,GPT-4o,10,5,1.5\n2026-02-01,openai,gpt-4o,10,5,0.5\n")
    lines = reconcile.normalize_lines(rows)
    assert len(lines) == 1 and lines[0]["cost_usd"] == 2.0 and lines[0]["tokens"] == 30


def test_too_many_lines_rejected():
    with pytest.raises(GatewayError):
        reconcile.normalize_lines([{"date": "2026-01-01", "provider": "p", "model": "m"}]
                                  * (reconcile.MAX_LINES + 1))


def _rows(vals, start=date(2026, 3, 1)):
    return [{"date": (start + timedelta(days=i)).isoformat(), "application_id": "a",
             "model": "m", "requests": 1, "cost_usd": v} for i, v in enumerate(vals)]


def test_forecast_linear_exact_and_labels():
    rows = _rows([10 + i for i in range(10)])  # Mar 1..10, as_of Mar 11
    fc = trends.forecast_month(rows, date(2026, 3, 11))
    assert fc["status"] == "ok" and fc["estimate"] and "simple linear projection" in fc["label"]
    # days 11..31 predict 20..40 -> sum = 21 days avg 30 = 630; actual 10..19 = 145
    assert fc["projected_month_end_usd"] == pytest.approx(145 + 630)
    assert fc["low_usd"] == pytest.approx(fc["high_usd"], abs=1e-3)


def test_forecast_refuses_with_little_data():
    fc = trends.forecast_month(_rows([1, 2, 3]), date(2026, 3, 4))
    assert fc["status"] == "insufficient_data" and fc["projected_month_end_usd"] is None


def test_forecast_band_widens_with_noise():
    quiet = trends.forecast_month(_rows([10] * 10), date(2026, 3, 11), "ewma")
    noisy = trends.forecast_month(_rows([2, 18, 3, 17, 5, 15, 1, 19, 4, 16]), date(2026, 3, 11),
                                  "ewma")
    assert (noisy["high_usd"] - noisy["low_usd"]) > (quiet["high_usd"] - quiet["low_usd"])
    assert "EWMA" in noisy["label"]


def test_budget_burn_exceeded_and_exhaustion():
    rows = _rows([10] * 10)
    b = trends.budget_burn(rows, date(2026, 3, 11), 100.0, 310.0)
    assert b["exhaustion_date"] == "already_exceeded" and b["will_exceed_budget"] is True
    b2 = trends.budget_burn(rows, date(2026, 3, 11), 130.0, 310.0)
    assert b2["exhaustion_date"] == "2026-03-14" and b2["days_until_exhausted"] == 3.0


def test_movers_new_and_ordering():
    rows = [{"date": "2026-03-10", "application_id": "x", "model": "m", "cost_usd": 5.0},
            {"date": "2026-03-03", "application_id": "y", "model": "m", "cost_usd": 4.0},
            {"date": "2026-03-10", "application_id": "y", "model": "m", "cost_usd": 1.0}]
    out = trends.movers(rows, "application_id", (date(2026, 3, 8), date(2026, 3, 14)),
                        (date(2026, 3, 1), date(2026, 3, 7)))
    assert [o["key"] for o in out] == ["x", "y"]
    assert out[0]["delta_pct"] is None and "new" in out[0]["note"]
    assert out[1]["delta_pct"] == -75.0


def test_csv_formula_injection_and_month_range():
    rep = {"group_by": "tag", "markup_pct": 0, "period": "2026-03",
           "rows": [{"key": "@evil", "requests": 1, "input_tokens": 1, "output_tokens": 1,
                     "cost_usd": 1, "markup_pct": 0, "charge_usd": 1, "share_pct": 100}],
           "totals": {"requests": 1, "input_tokens": 1, "output_tokens": 1, "cost_usd": 1,
                      "charge_usd": 1}}
    assert "'@evil" in showback.to_csv(rep)
    s, e = showback.month_range("2026-12")
    assert e.year == 2027 and e.month == 1 and showback.days_in("2026-02") == 28
    with pytest.raises(GatewayError):
        showback.month_range("2026-1")


def test_exposition_escaping_and_histogram_shape():
    snap = {"by_status": [], "latency": {"n": 2, "sum": 30, **{f"b{b}": 2 for b in
            (50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000)}},
            "error_codes": {'we"ird\\': 1}}
    text = metrics.render(snap, {"p:m": "half_open"}, {"global": 1}, {"run": 2})
    assert 'code="we\\"ird\\\\"' in text
    assert 'gateway_circuit_breaker_state{target="p:m"} 1' in text
    assert 'gateway_request_duration_ms_bucket{le="+Inf"} 2' in text
    assert 'gateway_kill_switches_active{kind="global"} 1' in text
    assert text.endswith("\n")
