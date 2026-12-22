"""UC68: threshold alert rules, evaluation and an SSRF-guarded webhook/Slack sink."""
from __future__ import annotations

import logging
import math
import os
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..contracts.errors import GatewayError
from ..core.ids import new_id
from ..tools import ssrf
from .metrics import DENIAL_CODES

log = logging.getLogger("gateway.alerts")
RuleType = Literal["spend_pct", "error_rate", "p95_latency", "breaker_open", "denials"]
UNITS = {"spend_pct": "%", "error_rate": "%", "p95_latency": "ms", "breaker_open": "targets",
         "denials": "requests"}
SINK_TIMEOUT_S = 5.0


def cron_secret() -> str | None:
    return os.environ.get("CRON_SECRET") or None


class Sink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["webhook", "slack"] = "webhook"
    url: str = Field(max_length=1000)


class RuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    type: RuleType
    threshold: float
    comparator: Literal["gt", "gte"] = "gt"
    window_minutes: int = Field(60, ge=1, le=7 * 24 * 60)
    severity: Literal["info", "warning", "critical"] = "warning"
    enabled: bool = True
    cooldown_minutes: int = Field(60, ge=0, le=7 * 24 * 60)
    tenant_id: str | None = None
    # spend_pct: budget_usd (else tenant daily_cost_budget_usd policy) + period day|month;
    # error_rate: min_requests (default 5) guards against tiny-sample noise.
    budget_usd: float | None = Field(None, gt=0)
    period: Literal["day", "month"] = "day"
    min_requests: int = Field(5, ge=1)
    sink: Sink | None = None

    @model_validator(mode="after")
    def _check(self):
        if not math.isfinite(self.threshold):
            raise ValueError("threshold must be finite")
        if self.type in ("spend_pct", "error_rate") and self.threshold < 0:
            raise ValueError("threshold must be >= 0")
        return self


def mask_url(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.hostname}/…" if p.hostname else "invalid"


def rule_out(rec: dict[str, Any]) -> dict[str, Any]:
    d = dict(rec["data"])
    if d.get("sink"):
        d["sink"] = {"kind": d["sink"]["kind"], "url": mask_url(d["sink"]["url"])}
    return {"id": rec["id"], "tenant_id": rec["tenant_id"], "name": rec["name"],
            "enabled": rec["enabled"], **{k: v for k, v in d.items() if k not in ("name",)},
            "unit": UNITS.get(d.get("type", ""), ""), "created_at": rec["created_at"],
            "updated_at": rec["updated_at"]}


def validate_sink(sink: Sink | None) -> None:
    if sink is not None:
        ssrf.check_url_syntax(sink.url)  # raises ssrf_blocked (403)


def new_rule_record(body: RuleIn, tenant_id: str | None) -> dict[str, Any]:
    now = datetime.now(UTC)
    data = body.model_dump(exclude={"tenant_id", "enabled", "name"})
    return {"id": new_id("alr"), "tenant_id": tenant_id, "name": body.name,
            "enabled": body.enabled, "data": data, "created_at": now, "updated_at": now}


def _p95(vals: list[int]) -> float:
    if not vals:
        return 0.0
    return float(vals[min(len(vals) - 1, math.ceil(0.95 * len(vals)) - 1)])


async def breaker_states(app_state) -> dict[str, str]:
    from ..resilience.circuit_breaker import CircuitBreaker
    br = getattr(app_state, "breaker", None) or CircuitBreaker(app_state.kv)
    out: dict[str, str] = {}
    for m in await app_state.store.models.list():
        name = f"{m.provider}:{m.model_id}"
        try:
            out[name] = (await br.state(name))["state"]
        except Exception:  # noqa: BLE001
            out[name] = "closed"
    return out


async def measure(app_state, rule: dict[str, Any], now: datetime) -> tuple[float, str]:
    """Current value of the rule's metric, plus a short human description."""
    d, repo, tid = rule["data"], app_state.store.analytics, rule["tenant_id"]
    typ = d["type"]
    if typ == "breaker_open":
        n = sum(1 for s in (await breaker_states(app_state)).values() if s == "open")
        return float(n), "open circuit breakers"
    if typ == "spend_pct":
        period = d.get("period", "day")
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if period == "month":
            start = start.replace(day=1)
        budget = d.get("budget_usd")
        if budget is None and period == "day" and tid:
            pols, _ = await app_state.store.policies.list(tid, 200)
            budget = next((p.daily_cost_budget_usd for p in pols
                           if p.application_id is None and p.model_alias == "*"
                           and p.daily_cost_budget_usd), None)
        if not budget:
            raise ValueError("no budget_usd on the rule and no tenant daily cost policy")
        st = await repo.window_stats(tid, start, now + timedelta(seconds=1))
        return round(st["cost_usd"] / budget * 100, 4), f"{period} spend vs ${budget:g} budget"
    start = now - timedelta(minutes=int(d.get("window_minutes", 60)))
    st = await repo.window_stats(tid, start, now + timedelta(seconds=1))
    if typ == "error_rate":
        if st["requests"] < int(d.get("min_requests", 5)):
            return 0.0, f"error rate (only {st['requests']} requests, below min_requests)"
        return round(st["errors"] / st["requests"] * 100, 4), "error rate"
    if typ == "p95_latency":
        return _p95(st["latencies_ms"]), "p95 latency of successful requests"
    n = sum(v for c, v in st["error_codes"].items() if c in DENIAL_CODES)
    return float(n), "limit/rate-limit denials"


def breached(value: float, d: dict[str, Any]) -> bool:
    return value >= d["threshold"] if d.get("comparator") == "gte" else value > d["threshold"]


async def send(http: httpx.AsyncClient, sink: dict[str, Any], payload: dict[str, Any]
               ) -> dict[str, Any]:
    """POST the alert. SSRF-guarded (https, public IPs only), no redirects, short timeout."""
    host = urlsplit(sink["url"]).hostname or ""
    try:
        await ssrf.check_url(sink["url"])
    except GatewayError as e:
        return {"status": "blocked", "host": host, "detail": e.message}
    body = ({"text": f"[{payload['severity'].upper()}] {payload['message']}"}
            if sink["kind"] == "slack" else payload)
    try:
        r = await http.post(sink["url"], json=body, timeout=SINK_TIMEOUT_S,
                            follow_redirects=False)
    except httpx.HTTPError as e:
        return {"status": "error", "host": host, "detail": type(e).__name__}
    ok = 200 <= r.status_code < 300
    return {"status": "sent" if ok else "error", "host": host, "http_status": r.status_code}


async def evaluate_rule(app_state, http: httpx.AsyncClient, rule: dict[str, Any],
                        now: datetime) -> dict[str, Any]:
    repo, d = app_state.store.analytics, rule["data"]
    res: dict[str, Any] = {"rule_id": rule["id"], "name": rule["name"], "action": "none"}
    try:
        value, what = await measure(app_state, rule, now)
    except ValueError as e:
        return {**res, "action": "error", "detail": str(e)}
    is_bad = breached(value, d)
    last = await repo.last_event(rule["id"])
    res.update(value=value, threshold=d["threshold"], breached=is_bad)
    state = None
    if is_bad:
        cool = timedelta(minutes=int(d.get("cooldown_minutes", 60)))
        if last is None or last["state"] == "resolved" or now - last["ts"] >= cool:
            state = "firing"
        else:
            res["action"] = "suppressed_cooldown"
    elif last is not None and last["state"] == "firing":
        state = "resolved"
    if state is None:
        return res
    op = ">=" if d.get("comparator") == "gte" else ">"
    msg = (f"Alert '{rule['name']}' {state}: {what} = {value:g}{UNITS[d['type']]} "
           f"(rule: {op} {d['threshold']:g}, severity {d['severity']})")
    sink_res: dict[str, Any] = {"status": "none"}
    if d.get("sink"):
        sink_res = await send(http, d["sink"], {
            "rule_id": rule["id"], "rule": rule["name"], "state": state, "type": d["type"],
            "value": value, "threshold": d["threshold"], "severity": d["severity"],
            "tenant_id": rule["tenant_id"], "message": msg, "ts": now.isoformat()})
    await repo.add_event({"id": new_id("ale"), "rule_id": rule["id"],
                          "tenant_id": rule["tenant_id"], "ts": now, "state": state,
                          "value": value, "threshold": d["threshold"], "message": msg,
                          "sink": sink_res})
    return {**res, "action": state, "sink": sink_res}


async def evaluate_all(app_state, tenant_id: str | None = None,
                       now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or datetime.now(UTC)
    http = (getattr(app_state, "alerts_http", None) or getattr(app_state, "egress_http", None)
            or app_state.http)
    out = []
    for rule in await app_state.store.analytics.list_rules(tenant_id, enabled_only=True):
        try:
            out.append(await evaluate_rule(app_state, http, rule, now))
        except Exception:  # noqa: BLE001 - one bad rule must not stop the sweep
            log.exception("alert rule evaluation failed rule=%s", rule["id"])
            out.append({"rule_id": rule["id"], "name": rule["name"], "action": "error",
                        "detail": "evaluation failed"})
    return out
