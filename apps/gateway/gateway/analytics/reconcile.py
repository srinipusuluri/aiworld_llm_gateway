"""UC64: compare provider invoice lines with gateway-recorded usage (provider/model/day)."""
from __future__ import annotations

import csv
import io
import math
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ..contracts.errors import GatewayError

MAX_LINES = 5000
DEFAULT_TOLERANCE_PCT = 2.0
_ALIASES = {
    "date": ("date", "day", "usage_date"),
    "provider": ("provider", "vendor"),
    "model": ("model", "model_id", "sku"),
    "input_tokens": ("input_tokens", "prompt_tokens", "tokens_in"),
    "output_tokens": ("output_tokens", "completion_tokens", "tokens_out"),
    "tokens": ("tokens", "total_tokens"),
    "cost_usd": ("cost_usd", "cost", "amount_usd", "amount"),
}


def _bad(msg: str) -> GatewayError:
    return GatewayError("invalid_request", msg)


def parse_csv(text: str) -> list[dict[str, Any]]:
    if not text.strip():
        raise _bad("empty CSV")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    rows: list[dict[str, Any]] = []
    for i, row in enumerate(reader):
        if i >= MAX_LINES:
            raise _bad(f"at most {MAX_LINES} lines allowed")
        rows.append({(k or "").strip().lower(): (v or "").strip() for k, v in row.items()})
    return rows


def _pick(row: dict[str, Any], field: str) -> Any:
    for a in _ALIASES[field]:
        if a in row and row[a] not in (None, ""):
            return row[a]
    return None


def _num(v: Any, label: str, n: int, integer: bool = False) -> float:
    if v is None:
        return 0
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise _bad(f"line {n}: {label} is not a number") from None
    if not math.isfinite(f) or f < 0:
        raise _bad(f"line {n}: {label} must be a finite non-negative number")
    return int(f) if integer else f


def normalize_lines(raw: list[dict[str, Any]], default_provider: str | None = None
                    ) -> list[dict[str, Any]]:
    """Validate and aggregate duplicate (date, provider, model) keys."""
    if not raw:
        raise _bad("no invoice lines supplied")
    if len(raw) > MAX_LINES:
        raise _bad(f"at most {MAX_LINES} lines allowed")
    agg: dict[tuple[str, str, str], dict[str, Any]] = {}
    for n, row in enumerate(raw, start=1):
        if not isinstance(row, dict):
            raise _bad(f"line {n}: must be an object")
        row = {str(k).lower(): v for k, v in row.items()}
        d = _pick(row, "date")
        try:
            day = date.fromisoformat(str(d)[:10])
        except ValueError:
            raise _bad(f"line {n}: date must be YYYY-MM-DD") from None
        prov = str(_pick(row, "provider") or default_provider or "").strip().lower()
        model = str(_pick(row, "model") or "").strip().lower()
        if not prov or not model:
            raise _bad(f"line {n}: provider and model are required")
        if len(prov) > 64 or len(model) > 256:
            raise _bad(f"line {n}: provider/model too long")
        cost = _num(_pick(row, "cost_usd"), "cost_usd", n)
        tin = _num(_pick(row, "input_tokens"), "input_tokens", n, True)
        tout = _num(_pick(row, "output_tokens"), "output_tokens", n, True)
        total = _num(_pick(row, "tokens"), "tokens", n, True)
        if (tin or tout) and not total:
            total = tin + tout
        key = (day.isoformat(), prov, model)
        cur = agg.setdefault(key, {"date": key[0], "provider": prov, "model": model,
                                   "input_tokens": 0, "output_tokens": 0, "tokens": 0,
                                   "cost_usd": 0.0})
        cur["input_tokens"] += tin
        cur["output_tokens"] += tout
        cur["tokens"] += total
        cur["cost_usd"] += cost
    return sorted(agg.values(), key=lambda x: (x["date"], x["provider"], x["model"]))


def period_of(lines: list[dict[str, Any]]) -> tuple[str, str, datetime, datetime]:
    lo = min(x["date"] for x in lines)
    hi = max(x["date"] for x in lines)
    start = datetime.fromisoformat(lo).replace(tzinfo=UTC)
    end = datetime.fromisoformat(hi).replace(tzinfo=UTC) + timedelta(days=1)
    return lo, hi, start, end


def _pct(variance: float, base: float) -> float | None:
    if base == 0:
        return None
    return round(variance / base * 100, 4)


def compare(invoice: list[dict[str, Any]], gateway: list[dict[str, Any]],
            tolerance_pct: float) -> dict[str, Any]:
    """Variance is gateway minus invoice (negative = gateway recorded less than billed)."""
    inv = {(x["date"], x["provider"], x["model"]): x for x in invoice}
    gw: dict[tuple[str, str, str], dict[str, Any]] = {}
    for g in gateway:
        k = (g["date"], g["provider"].lower(), g["model"].lower())
        cur = gw.setdefault(k, {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
                                "requests": 0})
        for f in ("input_tokens", "output_tokens", "cost_usd", "requests"):
            cur[f] += g[f]
    lines: list[dict[str, Any]] = []
    for k in sorted(set(inv) | set(gw)):
        i, g = inv.get(k), gw.get(k)
        gcost = round(g["cost_usd"], 6) if g else 0.0
        gtok = (g["input_tokens"] + g["output_tokens"]) if g else 0
        line: dict[str, Any] = {
            "date": k[0], "provider": k[1], "model": k[2],
            "invoice_cost_usd": round(i["cost_usd"], 6) if i else None,
            "gateway_cost_usd": gcost if g else None,
            "invoice_tokens": i["tokens"] if i else None,
            "gateway_tokens": gtok if g else None,
            "gateway_requests": g["requests"] if g else 0,
        }
        if i is None:
            line.update(status="missing_in_invoice", cost_variance_usd=gcost,
                        cost_variance_pct=None, token_variance_pct=None)
        elif g is None:
            line.update(status="missing_in_gateway", cost_variance_usd=-round(i["cost_usd"], 6),
                        cost_variance_pct=-100.0 if i["cost_usd"] else None,
                        token_variance_pct=-100.0 if i["tokens"] else None)
        else:
            cv = round(gcost - i["cost_usd"], 6)
            cp = _pct(cv, i["cost_usd"])
            tp = _pct(gtok - i["tokens"], i["tokens"]) if i["tokens"] else None
            if i["cost_usd"] == 0:
                cost_ok = gcost == 0
            else:
                cost_ok = abs(cp) <= tolerance_pct
            tok_ok = tp is None or abs(tp) <= tolerance_pct
            line.update(status="match" if cost_ok and tok_ok else "variance",
                        cost_variance_usd=cv, cost_variance_pct=cp, token_variance_pct=tp)
        lines.append(line)
    inv_total = round(sum(x["cost_usd"] for x in invoice), 6)
    gw_total = round(sum(v["cost_usd"] for v in gw.values()), 6)
    var = round(gw_total - inv_total, 6)
    var_pct = _pct(var, inv_total)
    counts = {s: sum(1 for x in lines if x["status"] == s)
              for s in ("match", "variance", "missing_in_gateway", "missing_in_invoice")}
    return {
        "tolerance_pct": tolerance_pct,
        "totals": {"invoice_cost_usd": inv_total, "gateway_cost_usd": gw_total,
                   "variance_usd": var, "variance_pct": var_pct,
                   "within_tolerance": (abs(var_pct) <= tolerance_pct) if var_pct is not None
                   else gw_total == 0},
        "counts": {**counts, "lines": len(lines)},
        "lines": lines,
    }
