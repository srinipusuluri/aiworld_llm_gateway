"""UC65: showback / chargeback cost allocation."""
from __future__ import annotations

import csv
import io
import re
from calendar import monthrange
from datetime import UTC, datetime
from typing import Any

from ..contracts.errors import GatewayError

GROUP_BYS = ("tenant", "application", "user", "api_key", "model", "provider", "tag", "use_case")
_PERIOD = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def month_range(period: str) -> tuple[datetime, datetime]:
    m = _PERIOD.match(period or "")
    if not m:
        raise GatewayError("invalid_request", "period must be YYYY-MM")
    y, mo = int(m[1]), int(m[2])
    start = datetime(y, mo, 1, tzinfo=UTC)
    end = datetime(y + (mo == 12), 1 if mo == 12 else mo + 1, 1, tzinfo=UTC)
    return start, end


def days_in(period: str) -> int:
    m = _PERIOD.match(period)
    return monthrange(int(m[1]), int(m[2]))[1]


def allocate(rollup: list[dict[str, Any]], tags: list[dict[str, Any]], group_by: str,
             markup_pct: float) -> dict[str, Any]:
    if group_by not in GROUP_BYS:
        raise GatewayError("invalid_request", f"group_by must be one of {', '.join(GROUP_BYS)}")
    tagmap = {(x["tenant_id"], x["application_id"]): x for x in tags}

    def key(r: dict[str, Any]) -> str:
        if group_by == "tenant":
            return r["tenant_id"]
        if group_by == "application":
            return f"{r['tenant_id']}/{r['application_id'] or 'none'}"
        if group_by == "user":
            return r["user_id"] or "none"
        if group_by == "api_key":
            return r["api_key_id"] or "none"
        if group_by == "model":
            return r["model_alias"]
        if group_by == "provider":
            return r["provider"] or "none"
        tg = tagmap.get((r["tenant_id"], r["application_id"]))
        return (tg or {}).get("tag" if group_by == "tag" else "use_case") or "untagged"

    acc: dict[str, dict[str, Any]] = {}
    for r in rollup:
        a = acc.setdefault(key(r), {"requests": 0, "input_tokens": 0, "output_tokens": 0,
                                    "cost_usd": 0.0})
        a["requests"] += int(r["requests"])
        a["input_tokens"] += int(r["input_tokens"])
        a["output_tokens"] += int(r["output_tokens"])
        a["cost_usd"] += float(r["cost_usd"])
    total_cost = sum(a["cost_usd"] for a in acc.values())
    factor = 1 + markup_pct / 100
    rows = []
    for k, a in sorted(acc.items(), key=lambda kv: (-kv[1]["cost_usd"], kv[0])):
        rows.append({"key": k, **a, "cost_usd": round(a["cost_usd"], 6),
                     "markup_pct": markup_pct, "charge_usd": round(a["cost_usd"] * factor, 6),
                     "share_pct": (round(a["cost_usd"] / total_cost * 100, 2)
                                   if total_cost else 0.0)})
    return {"group_by": group_by, "markup_pct": markup_pct,
            "totals": {"requests": sum(r["requests"] for r in rows),
                       "input_tokens": sum(r["input_tokens"] for r in rows),
                       "output_tokens": sum(r["output_tokens"] for r in rows),
                       "cost_usd": round(total_cost, 6),
                       "charge_usd": round(total_cost * factor, 6)},
            "rows": rows}


def _cell(v: Any) -> Any:
    """Neutralise spreadsheet formula injection in CSV exports."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def to_csv(report: dict[str, Any]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["period", report.get("period", ""), "group_by", report["group_by"],
                "markup_pct", report["markup_pct"]])
    w.writerow([report["group_by"], "requests", "input_tokens", "output_tokens", "cost_usd",
                "markup_pct", "charge_usd", "share_pct"])
    for r in report["rows"]:
        w.writerow([_cell(r["key"]), r["requests"], r["input_tokens"], r["output_tokens"],
                    r["cost_usd"], r["markup_pct"], r["charge_usd"], r["share_pct"]])
    t = report["totals"]
    w.writerow(["TOTAL", t["requests"], t["input_tokens"], t["output_tokens"], t["cost_usd"],
                report["markup_pct"], t["charge_usd"], 100.0 if t["cost_usd"] else 0.0])
    return buf.getvalue()
