"""LimitsEnforcer: one cohesive runaway/abuse/cost protection layer (F5).

Pipeline contract (two calls):

    decision = await enforcer.enforce_pre(ctx, est_tokens)   # raises LimitError (GatewayError)
    ...                                                      # run the request
    await enforcer.record_post(ctx, usage, cost, status)     # ALWAYS, in `finally`

`enforce_pre` order (cheapest / most-global first, state-mutating checks last, every counter it
bumped is rolled back if a later check rejects):

  1 kill switches  2 consumer breaker  3 per-request caps  4 run breaker  5 loop guard
  6 call quotas (+anomaly auto-throttle)  7 TPM reserve (+per-user)  8 spend caps (read-only)
  9 concurrency leases  10 anomaly bookkeeping

All state lives in the KVStore (atomic ``incr`` / ``set_nx``), so it is serverless-safe.
Windows are FIXED windows aligned to UTC (minute/hour/day) or calendar month.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import random
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from ..contracts.admin import AuditEvent
from ..contracts.identity import Identity
from ..contracts.limits import (
    EffectiveLimits,
    LimitFields,
    Meter,
    PauseRecord,
    RunStats,
    TripRecord,
)
from ..guardrails.tokens import estimate_tokens, message_text
from ..resilience.circuit_breaker import CircuitBreaker
from ..storage.kv import KVStore
from .errors import LimitError
from .policy import defaults_from_settings, merge_limit_policies

log = logging.getLogger("gateway.limits")

CACHE_TTL_S = 5.0
LEASE_MARGIN_S = 10
# Outcomes that never count against a consumer's abuse breaker.
NEUTRAL_STATUSES = frozenset({"service_paused", "consumer_circuit_open",
                              "concurrency_limit_exceeded"})
_WINDOWS = {"minute": 60, "hour": 3600, "day": 86400}
_MICRO = 1_000_000
BULK_FIELDS = {"batch": "max_batch_items", "rag_ingest": "max_rag_ingest_docs",
               "embeddings": "max_embedding_inputs"}


# ----------------------------------------------------------------------------- helpers
def window_info(now: float, window: str) -> tuple[str, int, int]:
    """(bucket, seconds until reset, ttl) for a fixed window."""
    if window == "month":
        dt = datetime.fromtimestamp(now, UTC)
        nxt = datetime(dt.year + (dt.month == 12), dt.month % 12 + 1, 1, tzinfo=UTC)
        reset = max(1, math.ceil(nxt.timestamp() - now))
        return f"{dt.year}{dt.month:02d}", reset, reset + 3600
    w = _WINDOWS[window]
    bucket = int(now // w)
    return str(bucket), max(1, math.ceil((bucket + 1) * w - now)), w + 5


def sanitize_run_id(value: str | None) -> str | None:
    import re
    if value is None:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
        raise LimitError("invalid_request",
                         "Invalid run id (allowed: [A-Za-z0-9_.:-], <=128)")
    return value


def apply_run_header(req, header_value: str | None):
    """Router helper: map X-Gateway-Run-Id into req.gateway.run_id (body wins). Returns req."""
    if not header_value:
        return req
    from ..contracts.chat import GatewayOptions
    gw = req.gateway or GatewayOptions()
    if gw.run_id is None:
        req.gateway = gw.model_copy(update={"run_id": sanitize_run_id(header_value.strip())})
    return req


def count_tool_iterations(messages) -> int:
    n = 0
    for m in messages:
        tc = m.get("tool_calls") if isinstance(m, dict) else getattr(m, "tool_calls", None)
        role = m.get("role") if isinstance(m, dict) else getattr(m, "role", None)
        if role == "assistant" and tc:
            n += 1
    return n


def count_images(messages) -> int:
    n = 0
    for m in messages:
        c = m.get("content") if isinstance(m, dict) else getattr(m, "content", None)
        if isinstance(c, list):
            n += sum(1 for p in c if (p.get("type") if isinstance(p, dict)
                                      else getattr(p, "type", None)) == "image_url")
    return n


def _hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


def request_fingerprint(req) -> str:
    msgs = [(m.role, message_text(m), [(tc.function.get("name"), tc.function.get("arguments"))
                                       for tc in (m.tool_calls or [])]) for m in req.messages]
    return _hash([req.model, msgs])


def tool_call_hashes(messages) -> Counter:
    c: Counter = Counter()
    for m in messages:
        for tc in (getattr(m, "tool_calls", None) or []):
            fn = tc.function
            args = fn.get("arguments", "")
            try:
                args = json.dumps(json.loads(args), sort_keys=True)
            except (TypeError, ValueError):
                pass
            c[_hash([fn.get("name"), args])] += 1
    return c


class ConsumerBreaker(CircuitBreaker):
    """resilience.CircuitBreaker with per-policy params and public gate()/trip()."""

    async def gate(self, name: str) -> tuple[bool, str]:
        st = await self._state(name)
        return await self.allow(name), st

    async def trip(self, name: str) -> None:
        await self._trip(name)

    async def current(self, name: str) -> str:
        return await self._state(name)


@dataclass
class LimitDecision:
    headers: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    run_id: str | None = None
    max_provider_attempts: int = 3
    limits: EffectiveLimits | None = None
    probe: bool = False

    def provider_attempts_exhausted(self, attempts_made: int) -> bool:
        return attempts_made >= self.max_provider_attempts


@dataclass
class _Active:
    request_id: str
    created: float
    pol: EffectiveLimits | None = None
    undo: list[tuple[str, int]] = field(default_factory=list)
    reserved: list[tuple[str, int, int]] = field(default_factory=list)
    leases: list[tuple[str, str]] = field(default_factory=list)
    spend_scopes: list[tuple[str, str]] = field(default_factory=list)
    run_key: str | None = None
    probe: bool = False
    rejected: bool = False
    cb_name: str | None = None
    tid: str = ""
    app: str | None = None


class _LightReq:
    """Minimal request stand-in for non-chat operations (embeddings, tool calls)."""
    messages: list = []
    tools = None
    max_tokens = None
    max_completion_tokens = None
    gateway = None
    user = None

    def __init__(self, model: str) -> None:
        self.model = model


class LightCtx:
    """Context for non-chat operations: pauses, consumer breaker, quotas, TPM, spend caps and
    concurrency apply; per-request chat caps, run gates and the loop guard do not."""
    light = True
    provider = None

    def __init__(self, identity: Identity, request_id: str, model: str,
                 remaining: float | None = None) -> None:
        self.identity, self.request_id, self.model = identity, request_id, model
        self.request = _LightReq(model)
        self._remaining = remaining

    def remaining_s(self) -> float | None:
        return self._remaining


class LimitsEnforcer:
    def __init__(self, kv: KVStore, store, settings=None,
                 clock: Callable[[], float] = time.time) -> None:
        self.kv = kv
        self.store = store
        self.settings = settings
        self.clock = clock
        self._defaults = defaults_from_settings(settings)
        self._active: dict[str, _Active] = {}
        self._pol_cache: dict[tuple, tuple[float, EffectiveLimits]] = {}
        self._pause_cache: tuple[float, dict[str, dict]] | None = None

    # ------------------------------------------------------------------ config
    def _s(self, name: str, default):
        return getattr(self.settings, name, default)

    @property
    def enabled(self) -> bool:
        return bool(self._s("limits_enabled", True))

    def invalidate(self) -> None:
        self._pol_cache.clear()
        self._pause_cache = None

    async def load_limits(self, tenant_id: str, application_id: str | None,
                          api_key_id: str | None) -> EffectiveLimits:
        ck = (tenant_id, application_id, api_key_id)
        now = self.clock()
        hit = self._pol_cache.get(ck)
        if hit and now - hit[0] < CACHE_TTL_S:
            return hit[1]
        repo = getattr(self.store, "limits", None)
        rows = await repo.find(tenant_id, application_id, api_key_id) if repo else []
        eff = merge_limit_policies(rows, self._defaults,
                                   self._s("limits_key_max_concurrent", None))
        self._pol_cache[ck] = (now, eff)
        return eff

    # ------------------------------------------------------------------ public API
    async def enforce_pre(self, ctx, est_tokens: int = 0) -> LimitDecision:
        if not self.enabled or ctx.identity is None or ctx.request is None:
            return LimitDecision()
        ident: Identity = ctx.identity
        st = _Active(request_id=ctx.request_id, created=self.clock(),
                     tid=ident.effective_tenant_id, app=ident.application_id)
        try:
            dec = await self._enforce(ctx, ident, est_tokens, st)
        except LimitError as e:
            await self._rollback(st)
            st.rejected = True
            await self._on_rejected(ctx, st, e)
            self._remember(st)
            raise
        except Exception:  # noqa: BLE001  (infra failure: KV down, bad row, ...)
            await self._rollback(st)
            log.exception("limits enforce_pre failed")
            if self._s("limits_fail_open", True):
                return LimitDecision()
            raise
        self._remember(st)
        return dec

    async def record_post(self, ctx, usage, cost: float = 0.0, status: str = "ok") -> None:
        """Idempotent; never raises. `status`: "ok" or the GatewayError.code / "error"."""
        try:
            await self._record_post(ctx, usage, cost, status)
        except Exception:  # noqa: BLE001
            log.exception("limits record_post failed")

    async def enforce_bulk(self, identity: Identity, kind: str, n_items: int) -> int | None:
        """Cap items in a bulk operation. kind: batch | rag_ingest | embeddings."""
        if not self.enabled:
            return None
        pol = await self.load_limits(identity.effective_tenant_id, identity.application_id,
                                     identity.api_key_id)
        caps = [getattr(pol.flat, "max_bulk_items", None),
                getattr(pol.flat, BULK_FIELDS.get(kind, "max_bulk_items"), None)]
        cap = min((c for c in caps if c is not None), default=None)
        if cap is not None and n_items > cap:
            raise LimitError("bulk_limit_exceeded",
                             f"{kind} request has {n_items} items; the limit is {cap}",
                             details={"kind": kind, "value": n_items, "max": cap,
                                      "limit": BULK_FIELDS.get(kind, "max_bulk_items")})
        return cap

    async def is_provider_paused(self, provider: str) -> dict | None:
        try:
            return (await self._pauses()).get(f"provider:{provider}")
        except LimitError as e:  # pause state unreadable: fail closed
            return {"reason": e.message}

    async def max_provider_attempts(self, identity: Identity) -> int:
        pol = await self.load_limits(identity.effective_tenant_id, identity.application_id,
                                     identity.api_key_id)
        return int(pol.flat.max_provider_attempts or 3)

    # ------------------------------------------------------------------ enforce_pre body
    async def _enforce(self, ctx, ident: Identity, est_tokens: int, st: _Active
                       ) -> LimitDecision:
        req = ctx.request
        now = self.clock()
        pol = await self.load_limits(st.tid, ident.application_id, ident.api_key_id)
        st.pol = pol
        f = pol.flat
        dec = LimitDecision(limits=pol, max_provider_attempts=int(f.max_provider_attempts or 3))
        await self._check_pause(ctx, ident, st)
        await self._consumer_gate(ident, st, f, dec, now)
        if not getattr(ctx, "light", False):
            self._check_request_caps(req, f, est_tokens)
            await self._run_gate(req, st, f, dec, now)
            await self._loop_guard(req, ident, st, f, now)
        await self._quotas(ctx, ident, st, pol, dec, now, est_tokens)
        await self._spend_check(ident, st, pol, dec, now)
        await self._concurrency(ctx, ident, st, pol, dec)
        await self._anomaly_calls(st, f, now)
        if dec.warnings:
            dec.headers["X-Limit-Warning"] = ",".join(dec.warnings[:6])
        return dec

    # ---- 1. kill switches
    async def _pauses(self) -> dict[str, dict]:
        now = self.clock()
        if self._pause_cache and now - self._pause_cache[0] < CACHE_TTL_S:
            return self._pause_cache[1]
        try:
            raw = await self.kv.get("lim:pause:index")
            if raw is None:
                raw = await rebuild_pause_index(self.store, self.kv)
            data = json.loads(raw)
        except Exception:  # noqa: BLE001
            # Kill switches FAIL CLOSED (independent of LIMITS_FAIL_OPEN): use the last known
            # pause set if we have one, otherwise refuse until the index is readable again.
            log.exception("pause index unreadable")
            if self._pause_cache:
                return self._pause_cache[1]
            raise LimitError("service_paused",
                             "Service paused: pause state is unavailable (failing closed)",
                             details={"kind": "global", "target": "*"}, retry_after=5) from None
        data = {k: v for k, v in data.items()
                if not v.get("expires_at") or v["expires_at"] > now}
        self._pause_cache = (now, data)
        return data

    async def _check_pause(self, ctx, ident: Identity, st: _Active) -> None:
        pauses = await self._pauses()
        if not pauses:
            return
        tid = st.tid
        cands = [("global", "*"), ("tenant", tid), ("model", ctx.request.model)]
        if ident.application_id:
            cands.append(("app", f"{tid}/{ident.application_id}"))
        if ident.api_key_id:
            cands.append(("key", ident.api_key_id))
        if getattr(ctx, "model", None):
            cands.append(("model", ctx.model))
        if getattr(ctx, "provider", None):
            cands.append(("provider", ctx.provider))
        for kind, target in cands:
            p = pauses.get(f"{kind}:{target}")
            if p:
                raise LimitError(
                    "service_paused",
                    f"Service paused ({kind}): {p.get('reason') or 'no reason given'}",
                    details={"kind": kind, "target": target, "reason": p.get("reason", "")},
                    retry_after=30)

    # ---- 2. consumer breaker
    def _cb(self, f: LimitFields) -> ConsumerBreaker:
        return ConsumerBreaker(
            self.kv, self.clock, threshold=int(f.consumer_breaker_threshold or 20),
            failure_window_s=int(f.consumer_breaker_window_s or 300),
            open_s=int(f.consumer_breaker_cooldown_s or 60))

    @staticmethod
    def _cb_name(ident: Identity, tid: str) -> str:
        return f"consumer:{tid}:{ident.application_id or '-'}:{ident.api_key_id or ident.subject}"

    async def _consumer_gate(self, ident, st, f, dec, now) -> None:
        st.cb_name = self._cb_name(ident, st.tid)
        if not (f.consumer_breaker_threshold or f.consumer_error_rate_pct):
            return
        cb = self._cb(f)
        allowed, state = await cb.gate(st.cb_name)
        if not allowed:
            until = await cb._open_until(st.cb_name)
            wait = max(1, math.ceil((until or now) - now)) if until else \
                int(f.consumer_breaker_cooldown_s or 60)
            raise LimitError(
                "consumer_circuit_open",
                "Too many rejected/failed requests from this consumer; circuit breaker "
                f"is {'half-open (probe in flight)' if state == 'half_open' else 'open'}",
                details={"state": state, "kind": "consumer", "cooldown_s": wait},
                retry_after=wait)
        if state == "half_open":
            st.probe = dec.probe = True

    # ---- 3. per-request caps
    def _check_request_caps(self, req, f: LimitFields, est_tokens: int) -> None:
        out = req.max_tokens or req.max_completion_tokens
        checks = [
            ("max_messages", len(req.messages), f.max_messages),
            ("max_tools", len(req.tools or []), f.max_tools),
            ("max_images", count_images(req.messages), f.max_images),
            ("max_output_tokens", out or 0, f.max_output_tokens),
        ]
        if f.max_input_tokens:
            checks.append(("max_input_tokens", estimate_tokens(req.messages, req.tools),
                           f.max_input_tokens))
        for name, value, cap in checks:
            if cap is not None and value > cap:
                raise LimitError(
                    "request_too_large", f"Request exceeds {name} ({value} > {cap})",
                    details={"limit": name, "value": value, "max": cap})

    # ---- 4. run-level breaker
    def _run_key(self, tid: str, app: str | None, run_id: str) -> str:
        return f"lim:run:{tid}/{app or '-'}/{run_id}"

    async def _trip_run(self, st: _Active, run_id: str, rk: str, limit: str, value, mx,
                        now: float) -> LimitError:
        ttl = int(self._s("limits_run_ttl_s", 86400))
        info = {"run_id": run_id, "limit": limit, "value": value, "max": mx,
                "tripped_at": now, "tripped_until": now + ttl}
        await self.kv.set(rk + ":tripped", json.dumps(info), ttl_s=ttl)
        await self._record_trip("run", st.tid, st.app, run_id, info, ttl)
        await self._audit("run_tripped", st.tid, f"run:{run_id}", f"{limit} {value}>{mx}",
                          "deny")
        return self._run_error(info, now)

    @staticmethod
    def _run_error(info: dict, now: float) -> LimitError:
        until = datetime.fromtimestamp(info["tripped_until"], UTC).isoformat()
        wait = max(1, int(info["tripped_until"] - now))
        return LimitError(
            "run_limit_exceeded",
            f"Run '{info['run_id']}' tripped: {info['limit']} ({info['value']} > "
            f"{info['max']}). The run is terminal; start a new run_id.",
            details={"run_id": info["run_id"], "limit": info["limit"], "value": info["value"],
                     "max": info["max"], "run_tripped_until": until, "scope": "run"},
            retry_after=wait, headers={"X-Limit-Run-Tripped-Until": until})

    async def _run_gate(self, req, st, f, dec, now) -> None:
        run_id = getattr(req.gateway, "run_id", None) if req.gateway else None
        if not run_id:
            return
        run_id = sanitize_run_id(run_id)
        rk = st.run_key = self._run_key(st.tid, st.app, run_id)
        dec.run_id = run_id
        ttl = int(self._s("limits_run_ttl_s", 86400))
        tripped = await self.kv.get(rk + ":tripped")
        if tripped:
            raise self._run_error(json.loads(tripped), now)
        await self.kv.set_nx(rk + ":t0", str(now), ttl_s=ttl)
        calls = await self.kv.incr(rk + ":calls", 1, ttl_s=ttl)
        iters = count_tool_iterations(req.messages)
        prev = int(await self.kv.get(rk + ":tools") or 0)
        if iters > prev:
            await self.kv.set(rk + ":tools", str(iters), ttl_s=ttl)
        else:
            iters = prev
        t0 = float(await self.kv.get(rk + ":t0") or now)
        cost = int(await self.kv.get(rk + ":cost") or 0) / _MICRO
        tokens = int(await self.kv.get(rk + ":tokens") or 0)
        for name, value, mx, strict in (
            ("max_calls_per_run", calls, f.max_calls_per_run, True),
            ("max_tool_iterations_per_run", iters, f.max_tool_iterations_per_run, True),
            ("max_run_duration_s", int(now - t0), f.max_run_duration_s, True),
            ("max_run_cost_usd", round(cost, 6), f.max_run_cost_usd, False),
            ("max_run_tokens", tokens, f.max_run_tokens, False),
        ):
            if mx is not None and (value > mx if strict else value >= mx):
                raise await self._trip_run(st, run_id, rk, name, value, mx, now)
        if f.max_calls_per_run:
            dec.headers["X-Limit-Run-Calls-Remaining"] = str(max(0, f.max_calls_per_run - calls))
        if f.max_tool_iterations_per_run:
            dec.headers["X-Limit-Run-Tool-Iterations-Remaining"] = str(
                max(0, f.max_tool_iterations_per_run - iters))
        if f.max_calls_per_run and calls >= (f.soft_limit_pct or 80) / 100 * f.max_calls_per_run:
            dec.warnings.append(f"run_calls={calls}/{f.max_calls_per_run}")

    # ---- 5. loop guard
    async def _loop_guard(self, req, ident, st, f, now) -> None:
        if f.loop_max_tool_repeats:
            c = tool_call_hashes(req.messages)
            if c and max(c.values()) >= f.loop_max_tool_repeats:
                n = max(c.values())
                raise LimitError(
                    "loop_detected",
                    f"The same tool call (name+arguments) appears {n} times in this "
                    "conversation: the agent looks stuck in a tool ping-pong loop. Change "
                    "the arguments, give the model new information, or stop the run.",
                    details={"kind": "tool_repeat", "value": n, "max": f.loop_max_tool_repeats},
                    retry_after=5)
        if not f.loop_max_repeats:
            return
        win = int(f.loop_window_s or 60)
        bucket = int(now // win)
        scope = f"{st.tid}/{st.app or '-'}/{ident.api_key_id or ident.subject}"
        user = getattr(req, "user", None)
        if user:
            scope += "/" + _hash(user)[:8]
        key = f"lim:loop:{scope}:{request_fingerprint(req)}:{bucket}"
        n = await self.kv.incr(key, 1, ttl_s=win + 2)
        if n > f.loop_max_repeats:
            wait = max(1, math.ceil((bucket + 1) * win - now))
            raise LimitError(
                "loop_detected",
                f"Identical request seen {n} times in {win}s (limit {f.loop_max_repeats}): "
                "likely a runaway agent or retry loop. Add backoff, vary the input, or "
                "enable caching on the client.",
                details={"kind": "duplicate_request", "value": n, "max": f.loop_max_repeats,
                         "window": f"{win}s"},
                retry_after=wait)

    # ---- 6/7. call quotas, TPM, per-user
    def _scope_idents(self, st: _Active, ident: Identity) -> list[tuple[str, str]]:
        out = [("tenant", st.tid)]
        if ident.application_id:
            out.append(("app", f"{st.tid}/{ident.application_id}"))
        if ident.api_key_id:
            out.append(("key", f"{st.tid}/{ident.api_key_id}"))
        return out

    async def _bump(self, st: _Active, key: str, amount: int, ttl: int) -> int:
        n = await self.kv.incr(key, amount, ttl_s=ttl)
        st.undo.append((key, amount))
        return n

    def _note(self, dec: LimitDecision, kind: str, scope: str, window: str, used: float,
              limit: float, reset: int, soft: int, remaining_hdr: bool = True) -> None:
        rem = max(0, limit - used)
        name = f"X-Limit-{kind}-{scope.title()}"
        cur = dec.headers.get(f"{name}-Remaining")
        if cur is None or rem < float(cur):
            dec.headers[f"{name}-Remaining"] = str(int(rem) if rem == int(rem) else rem)
            dec.headers[f"{name}-Reset"] = str(reset)
            dec.headers[f"{name}-Limit"] = str(limit)
        if limit and used / limit * 100 >= soft:
            dec.warnings.append(f"{kind.lower()}:{scope}:{window}={used / limit * 100:.0f}%")

    def _deny(self, code: str, what: str, scope: str, window: str, used: float, limit: float,
              reset: int) -> LimitError:
        return LimitError(
            code, f"{what} exceeded for {scope} ({window} window): {used:g} > {limit:g}",
            details={"scope": scope, "window": window, "limit": limit, "value": used},
            retry_after=reset, headers={"X-Limit-Remaining": "0", "X-Limit-Reset": str(reset)})

    async def _quotas(self, ctx, ident, st, pol, dec, now, est_tokens) -> None:
        soft = int(pol.flat.soft_limit_pct or 80)
        req = ctx.request
        user = getattr(req, "user", None)
        uh = _hash(user)[:12] if user else None
        est = int(est_tokens or 0)
        if est <= 0:
            est = estimate_tokens(req.messages, req.tools) + int(
                req.max_tokens or req.max_completion_tokens or 0)
        for scope, sid in self._scope_idents(st, ident):
            lim = pol.scopes.get(scope)
            if lim is None:
                continue
            for w in ("minute", "hour", "day", "month"):
                cap = getattr(lim, f"calls_per_{w}")
                if cap is None:
                    continue
                b, reset, ttl = window_info(now, w)
                n = await self._bump(st, f"lim:calls:{scope}:{sid}:{w}:{b}", 1, ttl)
                if n > cap:
                    raise self._deny("call_quota_exceeded", "Call quota", scope, w, n, cap, reset)
                self._note(dec, "Calls", scope, w, n, cap, reset, soft)
            if lim.tokens_per_minute:
                b, reset, ttl = window_info(now, "minute")
                key = f"lim:tpm:{scope}:{sid}:{b}"
                n = await self._bump(st, key, est, ttl)
                if n > lim.tokens_per_minute:
                    raise self._deny("token_rate_exceeded", "Token rate", scope, "minute", n,
                                     lim.tokens_per_minute, reset)
                st.reserved.append((key, est, ttl))
                self._note(dec, "Tokens", scope, "minute", n, lim.tokens_per_minute, reset, soft)
            if uh:
                await self._user_quotas(st, dec, scope, sid, uh, lim, now, est, soft)
        # anomaly auto-throttle (app scope, falls back to tenant)
        if pol.flat.auto_throttle:
            ak = f"{st.tid}/{st.app or '-'}"
            thr = await self.kv.get(f"lim:throttle:{ak}")
            if thr:
                b, reset, ttl = window_info(now, "minute")
                n = await self._bump(st, f"lim:thrcount:{ak}:{b}", 1, ttl)
                if n > int(thr):
                    raise LimitError(
                        "call_quota_exceeded",
                        f"Auto-throttled after anomaly detection: {n} > {thr} calls/min",
                        details={"scope": "app", "window": "minute", "limit": int(thr),
                                 "value": n, "kind": "auto_throttle"},
                        retry_after=reset)
                dec.warnings.append("auto_throttle=active")

    async def _user_quotas(self, st, dec, scope, sid, uh, lim, now, est, soft) -> None:
        for w, cap in (("minute", lim.user_calls_per_minute), ("day", lim.user_calls_per_day)):
            if cap:
                b, reset, ttl = window_info(now, w)
                n = await self._bump(st, f"lim:ucalls:{scope}:{sid}:{uh}:{w}:{b}", 1, ttl)
                if n > cap:
                    raise self._deny("call_quota_exceeded", "Per-user call quota", "user", w,
                                     n, cap, reset)
                self._note(dec, "Calls", "user", w, n, cap, reset, soft)
        if lim.user_tokens_per_minute:
            b, reset, ttl = window_info(now, "minute")
            key = f"lim:utpm:{scope}:{sid}:{uh}:{b}"
            n = await self._bump(st, key, est, ttl)
            if n > lim.user_tokens_per_minute:
                raise self._deny("token_rate_exceeded", "Per-user token rate", "user",
                                 "minute", n, lim.user_tokens_per_minute, reset)
            st.reserved.append((key, est, ttl))
            self._note(dec, "Tokens", "user", "minute", n, lim.user_tokens_per_minute,
                       reset, soft)

    # ---- 8. spend caps
    async def _spend_check(self, ident, st, pol, dec, now) -> None:
        soft = int(pol.flat.soft_limit_pct or 80)
        for scope, sid in self._scope_idents(st, ident):
            lim = pol.scopes.get(scope)
            if lim is None:
                continue
            caps = [(w, getattr(lim, f"spend_per_{w}_usd")) for w in ("hour", "day", "month")]
            caps = [(w, c) for w, c in caps if c]
            if caps:
                st.spend_scopes.append((scope, sid))
            for w, cap in caps:
                b, reset, _ = window_info(now, w)
                used = int(await self.kv.get(f"lim:spend:{scope}:{sid}:{w}:{b}") or 0) / _MICRO
                if used >= cap:
                    raise self._deny("spend_cap_exceeded", "Spend cap (USD)", scope, w,
                                     round(used, 4), cap, reset)
                self._note(dec, "Spend", scope, w, used, cap, reset, soft)

    # ---- 3 (concurrency)
    async def _concurrency(self, ctx, ident, st, pol, dec) -> None:
        rem = ctx.remaining_s() if hasattr(ctx, "remaining_s") else None
        if rem is None:
            rem = float(self._s("request_deadline_s", 50.0) or 50.0)
        ttl = int(max(30, rem + LEASE_MARGIN_S))
        for scope, sid in self._scope_idents(st, ident):
            lim = pol.scopes.get(scope)
            cap = lim.max_concurrent if lim else None
            if not cap:
                continue
            base = f"lim:lease:{scope}:{sid}:"
            start = random.randrange(cap)
            got = None
            for i in range(cap):
                k = f"{base}{(start + i) % cap}"
                if await self.kv.set_nx(k, st.request_id, ttl_s=ttl):
                    got = k
                    break
            if got is None:
                raise LimitError(
                    "concurrency_limit_exceeded",
                    f"Too many in-flight requests for {scope} (max {cap})",
                    details={"scope": scope, "limit": cap, "window": "inflight"}, retry_after=1)
            st.leases.append((got, st.request_id))
            free = cap - 1 - await self._count_leases(base, cap)
            dec.headers[f"X-Limit-Concurrency-{scope.title()}-Remaining"] = str(max(0, free))

    async def _count_leases(self, base: str, cap: int) -> int:
        n = 0
        for i in range(cap):
            if await self.kv.get(f"{base}{i}") is not None:
                n += 1
        return n

    # ---- 10. anomaly
    async def _anomaly_calls(self, st, f, now) -> None:
        factor = f.anomaly_spike_factor
        if not factor:
            return
        ak = f"{st.tid}/{st.app or '-'}"
        b = int(now // 300)
        n = await self.kv.incr(f"lim:anom:calls:{ak}:{b}", 1, ttl_s=3900)
        if n >= 20 and n % 5 == 0:
            await self._eval_spike(st, f, "calls", ak, b, n, 5.0, now)

    async def _eval_spike(self, st, f, kind, ak, b, current, floor, now) -> None:
        prev = [int(await self.kv.get(f"lim:anom:{kind}:{ak}:{b - i}") or 0)
                for i in range(1, 13)]
        baseline = sum(prev) / 12
        eff = max(baseline, floor)
        if current <= f.anomaly_spike_factor * eff:
            return
        if not await self.kv.set_nx(f"lim:anom:flag:{kind}:{ak}:{b}", "1", ttl_s=900):
            return
        extra = ""
        if f.auto_throttle:
            per_min = max(5, math.ceil(eff / 5 * 2))
            await self.kv.set(f"lim:throttle:{ak}", str(per_min),
                              ttl_s=int(f.auto_throttle_s or 300))
            extra = f"; auto-throttled to {per_min}/min for {f.auto_throttle_s or 300}s"
        await self._audit(
            "anomaly_detected", st.tid, f"app:{ak}",
            f"{kind} spike: {current:g} in 5m vs baseline {baseline:.1f} "
            f"(x{current / eff:.1f}){extra}", "deny")

    # ------------------------------------------------------------------ rejection + rollback
    async def _rollback(self, st: _Active) -> None:
        for key, amt in reversed(st.undo):
            try:
                await self.kv.incr(key, -amt, ttl_s=120)
            except Exception:  # noqa: BLE001
                log.exception("limits rollback failed")
        st.undo.clear()
        st.reserved.clear()
        await self._release(st)

    async def _release(self, st: _Active) -> None:
        for key, owner in st.leases:
            try:
                if await self.kv.get(key) == owner:
                    await self.kv.delete(key)
            except Exception:  # noqa: BLE001
                log.exception("limits lease release failed")
        st.leases.clear()

    def _remember(self, st: _Active) -> None:
        if len(self._active) > 2000:
            cutoff = self.clock() - 3600
            for k in [k for k, v in self._active.items() if v.created < cutoff]:
                self._active.pop(k, None)
        self._active[st.request_id] = st

    async def _on_rejected(self, ctx, st: _Active, err: LimitError) -> None:
        """A rejection counts toward the consumer breaker unless it is a neutral code."""
        await self._consumer_event(ctx.identity, st, st.pol.flat if st.pol else None, err.code)

    # ------------------------------------------------------------------ record_post
    async def _record_post(self, ctx, usage, cost: float, status: str) -> None:
        if not self.enabled or ctx.identity is None:
            return
        ident: Identity = ctx.identity
        st = self._active.pop(ctx.request_id, None)
        if st is None:  # enforce_pre never ran (or failed open): still feed breaker
            st = _Active(request_id=ctx.request_id, created=self.clock(),
                         tid=ident.effective_tenant_id, app=ident.application_id)
            st.pol = await self.load_limits(st.tid, ident.application_id, ident.api_key_id)
            if status != "ok":
                await self._consumer_event(ident, st, st.pol.flat, status)
            return
        await self._release(st)
        if st.rejected:
            return
        pol = st.pol or await self.load_limits(st.tid, ident.application_id, ident.api_key_id)
        f = pol.flat
        now = self.clock()
        actual = int(getattr(usage, "total_tokens", 0) or 0) if status == "ok" else 0
        for key, amt, ttl in st.reserved:  # TPM true-up (error => full refund)
            if actual - amt:
                await self.kv.incr(key, actual - amt, ttl_s=ttl)
        cost = float(cost or 0.0) if status == "ok" else 0.0
        micro = round(cost * _MICRO)
        if micro:
            await self._record_spend(st, pol, micro, now)
            if f.anomaly_spike_factor:
                ak = f"{st.tid}/{st.app or '-'}"
                b = int(now // 300)
                tot = await self.kv.incr(f"lim:anom:spend:{ak}:{b}", micro, ttl_s=3900)
                await self._eval_spike(st, f, "spend", ak, b, tot, 10_000, now)
        if st.run_key:
            ttl = int(self._s("limits_run_ttl_s", 86400))
            tok = await self.kv.incr(st.run_key + ":tokens", actual, ttl_s=ttl)
            cm = await self.kv.incr(st.run_key + ":cost", micro, ttl_s=ttl)
            rid = st.run_key.rsplit("/", 1)[-1]
            if await self.kv.get(st.run_key + ":tripped") is None:
                for name, v, mx in (("max_run_cost_usd", cm / _MICRO, f.max_run_cost_usd),
                                    ("max_run_tokens", tok, f.max_run_tokens)):
                    if mx is not None and v >= mx:
                        await self._trip_run(st, rid, st.run_key, name, round(v, 6), mx, now)
                        break
        await self._consumer_event(ident, st, f, status)

    async def _record_spend(self, st: _Active, pol: EffectiveLimits, micro: int,
                            now: float) -> None:
        soft = int(pol.flat.soft_limit_pct or 80)
        for scope, sid in st.spend_scopes:
            lim = pol.scopes.get(scope)
            if lim is None:
                continue
            for w in ("hour", "day", "month"):
                cap = getattr(lim, f"spend_per_{w}_usd")
                if not cap:
                    continue
                b, _, ttl = window_info(now, w)
                tot = await self.kv.incr(f"lim:spend:{scope}:{sid}:{w}:{b}", micro, ttl_s=ttl)
                used = tot / _MICRO
                if used / cap * 100 >= soft and await self.kv.set_nx(
                        f"lim:warn:spend:{scope}:{sid}:{w}:{b}", "1", ttl_s=ttl):
                    await self._audit(
                        "limit_warning", st.tid, f"{scope}:{sid}",
                        f"spend {used:.4f}/{cap} USD ({w}) >= {soft}%", "allow")

    # ---- consumer breaker events
    async def _consumer_event(self, ident, st: _Active, f: LimitFields | None,
                              status: str) -> None:
        if f is None or status in NEUTRAL_STATUSES:
            return
        if not (f.consumer_breaker_threshold or f.consumer_error_rate_pct):
            return
        name = st.cb_name or self._cb_name(ident, st.tid)
        cb = self._cb(f)
        bad = status != "ok"
        tripped = False
        if st.probe:
            if bad:
                await cb.record_failure(name)
                tripped = True
            else:
                await cb.record_success(name)
        elif bad and f.consumer_breaker_threshold:
            before = await cb.current(name)
            await cb.record_failure(name)
            tripped = before != "open" and await cb.current(name) == "open"
        if f.consumer_error_rate_pct and not st.probe:
            win = int(f.consumer_breaker_window_s or 300)
            b = int(self.clock() // win)
            tot = await self.kv.incr(f"lim:er:{name}:{b}:total", 1, ttl_s=win + 5)
            nbad = int(await self.kv.get(f"lim:er:{name}:{b}:bad") or 0)
            if bad:
                nbad = await self.kv.incr(f"lim:er:{name}:{b}:bad", 1, ttl_s=win + 5)
            if (tot >= int(f.consumer_error_rate_min_calls or 10)
                    and nbad * 100 / tot > f.consumer_error_rate_pct
                    and await cb.current(name) != "open"):
                await cb.trip(name)
                tripped = True
        if tripped:
            cool = int(f.consumer_breaker_cooldown_s or 60)
            info = {"reason": f"last status '{status}'", "cooldown_s": cool,
                    "threshold": f.consumer_breaker_threshold,
                    "error_rate_pct": f.consumer_error_rate_pct,
                    "api_key": ident.api_key_id or ident.subject}
            subj = f"{ident.application_id or '-'}/{ident.api_key_id or ident.subject}"
            await self._record_trip("consumer", st.tid, ident.application_id, subj, info, cool)
            await self._audit("consumer_tripped", st.tid, f"consumer:{subj}",
                              f"breaker opened for {cool}s ({status})", "deny")

    # ------------------------------------------------------------------ persistence helpers
    async def _record_trip(self, kind: str, tid: str, app: str | None, subject: str,
                           details: dict, ttl_s: int) -> None:
        repo = getattr(self.store, "limits", None)
        if repo is None:
            return
        now = datetime.fromtimestamp(self.clock(), UTC)
        try:
            await repo.add_trip(TripRecord(
                id=f"trip_{hashlib.sha1(f'{kind}{tid}{subject}{now.isoformat()}'.encode()).hexdigest()[:20]}",
                kind=kind, tenant_id=tid, application_id=app, subject=subject, details=details,
                tripped_at=now, expires_at=now + timedelta(seconds=ttl_s)))
        except Exception:  # noqa: BLE001
            log.exception("limits trip record failed")

    async def _audit(self, action: str, tid: str, resource: str, reason: str,
                     decision: str) -> None:
        audit = getattr(self.store, "audit", None)
        if audit is None:
            return
        try:
            await audit.insert(AuditEvent(
                id=f"aud_{hashlib.sha1(f'{action}{resource}{self.clock()}{random.random()}'.encode()).hexdigest()[:20]}",
                ts=datetime.fromtimestamp(self.clock(), UTC), actor="limits-enforcer",
                tenant_id=tid, action=action, resource=resource, decision=decision,
                reason=reason[:500]))
        except Exception:  # noqa: BLE001
            log.exception("limits audit failed")

    # ------------------------------------------------------------------ introspection
    async def run_stats(self, tenant_id: str, application_id: str | None, run_id: str
                        ) -> RunStats | None:
        rk = self._run_key(tenant_id, application_id, run_id)
        t0 = await self.kv.get(rk + ":t0")
        if t0 is None:
            return None
        now = self.clock()
        pol = await self.load_limits(tenant_id, application_id, None)
        f = pol.flat
        calls = int(await self.kv.get(rk + ":calls") or 0)
        iters = int(await self.kv.get(rk + ":tools") or 0)
        trip = await self.kv.get(rk + ":tripped")
        return RunStats(
            run_id=run_id, tenant_id=tenant_id, application_id=application_id, calls=calls,
            tool_iterations=iters, total_tokens=int(await self.kv.get(rk + ":tokens") or 0),
            cost_usd=int(await self.kv.get(rk + ":cost") or 0) / _MICRO,
            age_s=round(now - float(t0), 3), started_at=datetime.fromtimestamp(float(t0), UTC),
            tripped=trip is not None, trip=json.loads(trip) if trip else None,
            limits={"max_calls_per_run": f.max_calls_per_run,
                    "max_tool_iterations_per_run": f.max_tool_iterations_per_run,
                    "max_run_cost_usd": f.max_run_cost_usd, "max_run_tokens": f.max_run_tokens,
                    "max_run_duration_s": f.max_run_duration_s,
                    "calls_remaining": None if not f.max_calls_per_run
                    else max(0, f.max_calls_per_run - calls)})

    async def reset_run(self, tenant_id: str, application_id: str | None, run_id: str,
                        by: str = "admin") -> bool:
        rk = self._run_key(tenant_id, application_id, run_id)
        existed = await self.kv.get(rk + ":t0") is not None
        for s in ("tripped", "t0", "calls", "tools", "tokens", "cost"):
            await self.kv.delete(f"{rk}:{s}")
        repo = getattr(self.store, "limits", None)
        if repo:
            await repo.clear_trips("run", tenant_id, run_id, by, application_id or None)
        return existed

    async def reset_consumer(self, tenant_id: str, application_id: str | None, api_key_id: str,
                             by: str = "admin") -> None:
        name = f"consumer:{tenant_id}:{application_id or '-'}:{api_key_id}"
        await self._cb(LimitFields()).record_success(name)
        repo = getattr(self.store, "limits", None)
        if repo:
            await repo.clear_trips("consumer", tenant_id, f"{application_id or '-'}/{api_key_id}",
                                   by)

    async def consumer_state(self, tenant_id: str, application_id: str | None, key: str
                             ) -> dict[str, Any]:
        return await self._cb(LimitFields()).state(
            f"consumer:{tenant_id}:{application_id or '-'}:{key}")

    async def meters(self, tenant_id: str, application_id: str | None = None,
                     api_key_id: str | None = None, user: str | None = None) -> list[Meter]:
        """Live used-vs-limit per control (drives console meters). Read-only."""
        pol = await self.load_limits(tenant_id, application_id, api_key_id)
        soft = int(pol.flat.soft_limit_pct or 80)
        now = self.clock()
        out: list[Meter] = []

        def add(control, scope, window, used, limit, reset):
            pct = round(used / limit * 100, 1) if limit else 0.0
            state = "exceeded" if used >= limit else ("warning" if pct >= soft else "ok")
            out.append(Meter(control=control, scope=scope, window=window, used=used,
                             limit=limit, pct=pct, remaining=max(0, limit - used),
                             resets_in_s=reset, state=state))

        idents = [("tenant", tenant_id)]
        if application_id:
            idents.append(("app", f"{tenant_id}/{application_id}"))
        if api_key_id:
            idents.append(("key", f"{tenant_id}/{api_key_id}"))
        uh = _hash(user)[:12] if user else None
        for scope, sid in idents:
            lim = pol.scopes.get(scope)
            if lim is None:
                continue
            for w in ("minute", "hour", "day", "month"):
                cap = getattr(lim, f"calls_per_{w}")
                if cap:
                    b, reset, _ = window_info(now, w)
                    add("calls", scope, w,
                        int(await self.kv.get(f"lim:calls:{scope}:{sid}:{w}:{b}") or 0),
                        cap, reset)
            if lim.tokens_per_minute:
                b, reset, _ = window_info(now, "minute")
                add("tokens", scope, "minute",
                    int(await self.kv.get(f"lim:tpm:{scope}:{sid}:{b}") or 0),
                    lim.tokens_per_minute, reset)
            for w in ("hour", "day", "month"):
                cap = getattr(lim, f"spend_per_{w}_usd")
                if cap:
                    b, reset, _ = window_info(now, w)
                    add("spend_usd", scope, w,
                        int(await self.kv.get(f"lim:spend:{scope}:{sid}:{w}:{b}") or 0)
                        / _MICRO, cap, reset)
            if lim.max_concurrent:
                add("concurrency", scope, "inflight",
                    await self._count_leases(f"lim:lease:{scope}:{sid}:", lim.max_concurrent),
                    lim.max_concurrent, None)
            if uh:
                for w, cap in (("minute", lim.user_calls_per_minute),
                               ("day", lim.user_calls_per_day)):
                    if cap:
                        b, reset, _ = window_info(now, w)
                        add("user_calls", "user", w, int(await self.kv.get(
                            f"lim:ucalls:{scope}:{sid}:{uh}:{w}:{b}") or 0), cap, reset)
                if lim.user_tokens_per_minute:
                    b, reset, _ = window_info(now, "minute")
                    add("user_tokens", "user", "minute", int(await self.kv.get(
                        f"lim:utpm:{scope}:{sid}:{uh}:{b}") or 0),
                        lim.user_tokens_per_minute, reset)
        return out

    async def is_throttled(self, tenant_id: str, application_id: str | None) -> bool:
        return await self.kv.get(f"lim:throttle:{tenant_id}/{application_id or '-'}") is not None

    # ------------------------------------------------------------------ pauses (admin side)
    async def pause(self, rec: PauseRecord) -> None:
        await self.store.limits.upsert_pause(rec)
        await rebuild_pause_index(self.store, self.kv)
        self.invalidate()

    async def resume(self, kind: str, target: str, tenant_id: str | None = None) -> bool:
        ok = await self.store.limits.delete_pause(kind, target, tenant_id)
        await rebuild_pause_index(self.store, self.kv)
        self.invalidate()
        return ok


async def rebuild_pause_index(store, kv: KVStore) -> str:
    """KV index (source of truth is the DB) so request paths do one cached KV read."""
    repo = getattr(store, "limits", None)
    items = await repo.list_pauses() if repo else []
    data = {p.id: {"reason": p.reason, "kind": p.kind, "target": p.target,
                   "expires_at": p.expires_at.timestamp() if p.expires_at else None}
            for p in items}
    raw = json.dumps(data)
    await kv.set("lim:pause:index", raw)
    return raw
