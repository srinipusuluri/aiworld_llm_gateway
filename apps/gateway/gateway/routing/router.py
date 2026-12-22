"""ModelRouter: alias resolution plus invoke/stream with circuit breaking and fallback."""
from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from ..contracts.admin import ProviderCircuit, ProviderStatus
from ..contracts.errors import GatewayError
from ..contracts.provider import (
    ProviderAdapter,
    ProviderAuthError,
    ProviderError,
    ProviderNotConfigured,
    ProviderRequest,
    ProviderResponse,
    ProviderStreamEvent,
    ProviderTimeout,
    ProviderUnavailable,
    to_gateway_error,
)
from ..contracts.registry import ModelConfig
from ..core.context import Attempt, RequestContext
from ..resilience.retry import plan_retry
from .registry import ModelRegistry
from .strategies import (
    LATENCY_TTL_S,
    ewma,
    is_canary,
    latency_key,
    pick_weighted,
)

MIN_FALLBACK_S = 5.0
_GRACE_S = 0.25  # hard asyncio timeout sits slightly above the adapter's own timeout
_RANK = {"closed": 0, "half_open": 1, "open": 2}

PreqBuilder = Callable[[ModelConfig], ProviderRequest]


def _cb_name(m: ModelConfig) -> str:
    return f"{m.provider}:{m.model_id}"


class ModelRouter:
    def __init__(
        self, registry: ModelRegistry, providers: Any, breaker: Any, settings: Any,
        kv: Any = None,
    ) -> None:
        self.registry = registry
        self.providers = providers
        self.breaker = breaker
        self.settings = settings
        self.kv = kv if kv is not None else getattr(breaker, "kv", None)
        self._rr_local: dict[str, int] = {}  # used only when no KV is available
        self.sleep = asyncio.sleep  # UC54 backoff sleeper (tests inject a fake)

    # ---- resolution -------------------------------------------------------------------
    async def resolve(self, alias: str) -> list[ModelConfig]:
        route = await self.registry.get_route(alias)
        model = await self.registry.get_model(alias)
        if route is None and model is None:
            raise GatewayError("model_not_found", f"Model '{alias}' not found")
        out: list[ModelConfig] = []
        seen: set[str] = set()
        await self._expand(alias, out, seen, frozenset())
        if route is not None and route.strategy == "cheapest":
            out.sort(key=lambda m: m.input_cost_per_1k + m.output_cost_per_1k)  # stable
        return out

    async def _expand(self, name: str, out: list[ModelConfig], seen: set[str],
                      path: frozenset[str]) -> None:
        if name in path:  # cycle
            return
        path = path | {name}
        route = await self.registry.get_route(name)
        if route is not None:
            for t in route.targets:
                await self._expand(t, out, seen, path)
            return
        model = await self.registry.get_model(name)
        if model is None:
            return
        if model.enabled and model.alias not in seen:
            seen.add(model.alias)
            out.append(model)
        for fb in model.fallbacks:
            await self._expand(fb, out, seen, path)

    # ---- strategies (weighted / canary / latency / round_robin) ----------------------
    async def _arrange(self, ctx: RequestContext,
                       candidates: list[ModelConfig]) -> tuple[list[ModelConfig], str | None, str]:
        """Reorder `candidates` per the route's strategy. Returns (candidates, arm, strategy).
        Works on the (possibly policy-filtered) list so ABAC filtering is never bypassed."""
        alias = ctx.request.model if ctx.request else None
        route = await self.registry.get_route(alias) if alias else None
        if route is None or route.strategy in ("priority", "cheapest") or not candidates:
            return candidates, None, "priority"
        by_alias = {m.alias: m for m in candidates}
        groups: list[list[str]] = []
        for target in route.targets:
            out: list[ModelConfig] = []
            await self._expand(target, out, set(), frozenset({alias}))
            groups.append([m.alias for m in out if m.alias in by_alias])
        n = len(route.targets)
        order = list(range(n))
        arm: str | None = None
        key = ctx.request_id
        ident = ctx.identity
        if route.strategy == "weighted":
            i = pick_weighted(route.targets, route.weights or {}, key, alias)
            order = [i] + [j for j in order if j != i]
            arm = f"weighted:{route.targets[i]}"
        elif route.strategy == "canary":
            tenant = ident.effective_tenant_id if ident else ""
            user = ((ctx.request.user if ctx.request else None)
                    or (ident.user_id if ident else None)
                    or (ident.api_key_id if ident else None) or ctx.request_id)
            canary = n >= 2 and is_canary(route.canary_percent or 0.0, alias, tenant, user)
            if canary:
                order = [1, 0] + [j for j in order if j > 1]
            arm = "canary" if canary else "stable"
        elif route.strategy == "latency":
            scored: list[tuple[float, int]] = []
            for i, g in enumerate(groups):
                score = 0.0  # unknown latency sorts first so every target gets measured
                if g and self.kv is not None:
                    m = by_alias[g[0]]
                    raw = await self.kv.get(latency_key(m.provider, m.model_id))
                    if raw:
                        try:
                            score = float(raw)
                        except ValueError:
                            score = 0.0
                scored.append((score, i))
            order = [i for _, i in sorted(scored)]
            arm = f"latency:{route.targets[order[0]]}"
        elif route.strategy == "round_robin":
            rr_key = f"rr:{alias}"
            if self.kv is not None:
                c = await self.kv.incr(rr_key)
            else:
                c = self._rr_local[rr_key] = self._rr_local.get(rr_key, 0) + 1
            start = (c - 1) % n
            order = order[start:] + order[:start]
            arm = f"round_robin:{route.targets[order[0]]}"
        rank: dict[str, int] = {}
        for r, gi in enumerate(order):
            for a in groups[gi]:
                rank.setdefault(a, r)
        arranged = sorted(candidates, key=lambda m: rank.get(m.alias, n))  # stable
        with ctx.span("route", strategy=route.strategy, arm=arm):
            pass
        return arranged, arm, route.strategy

    async def _observe_latency(self, model: ModelConfig, strategy: str, ms: float) -> None:
        if strategy != "latency" or self.kv is None:
            return
        k = latency_key(model.provider, model.model_id)
        try:
            raw = await self.kv.get(k)
            old = float(raw) if raw else None
            await self.kv.set(k, f"{ewma(old, ms):.3f}", ttl_s=LATENCY_TTL_S)
        except Exception:  # noqa: BLE001 - metrics must never fail a request
            pass

    # ---- adapter selection ------------------------------------------------------------
    def _adapter(self, model: ModelConfig) -> ProviderAdapter | None:
        try:
            return self.providers.get(model.provider)
        except ProviderNotConfigured:
            if self.settings.effective_mock_fallback:
                return self.providers.get("mock")
            return None

    def _fallback_allowed(self, ctx: RequestContext) -> bool:
        gw = ctx.request.gateway if ctx.request else None
        return not (gw is not None and gw.fallback is False)

    def _timeout(self, ctx: RequestContext) -> float:
        t = float(self.settings.provider_timeout_s)
        rem = ctx.remaining_s()
        return t if rem is None else max(0.001, min(t, rem))

    def _record(self, ctx: RequestContext, adapter: ProviderAdapter, model: ModelConfig,
                status: str, code: str | None, t0: float, arm: str | None = None,
                retry: int = 0, backoff_ms: int | None = None) -> None:
        ms = int((time.monotonic() - t0) * 1000)
        ctx.attempts.append(Attempt(
            provider=adapter.name, model_id=model.model_id, alias=model.alias,
            status=status, error_code=code, latency_ms=ms, arm=arm, retry=retry,
            backoff_ms=backoff_ms))

    async def _maybe_retry(self, ctx: RequestContext, adapter: ProviderAdapter,
                           model: ModelConfig, err: ProviderError, t0: float,
                           arm: str | None, retry_no: int, has_next: bool = False) -> bool:
        """UC54: decide whether to retry the SAME provider. On yes: account for the failed
        attempt (breaker + log with the backoff used), sleep, and return True."""
        cap = ctx.max_provider_attempts
        if cap and has_next and self._fallback_allowed(ctx):
            cap = max(1, cap - 1)  # keep one provider attempt in reserve for the fallback
        wait = plan_retry(
            ctx.retry, err, retry_no + 1, attempts_used=len(ctx.attempts) + 1,
            attempt_cap=cap, remaining_s=ctx.remaining_s())
        if wait is None or not await self.breaker.allow(_cb_name(model)):
            return False
        await self.breaker.record_failure(_cb_name(model))
        self._record(ctx, adapter, model, "error", err.code, t0, arm, retry=retry_no,
                     backoff_ms=int(wait * 1000))
        with ctx.span("retry_backoff", provider=adapter.name, model=model.alias,
                      retry=retry_no + 1, wait_ms=int(wait * 1000), error=err.code):
            await self.sleep(wait)
        return True

    def _finish_error(self, ctx: RequestContext, last: ProviderError | None, tried: int,
                      deadline_hit: bool) -> GatewayError:
        if isinstance(last, ProviderTimeout):
            return GatewayError("upstream_timeout", "The upstream provider timed out")
        if isinstance(last, ProviderAuthError):  # generic 502; never the upstream body
            return to_gateway_error(last)
        return GatewayError("all_providers_unavailable", "No provider is available")

    @staticmethod
    def _wrap(adapter: ProviderAdapter, exc: BaseException) -> ProviderError:
        """Normalise anything an adapter may raise into a ProviderError."""
        if isinstance(exc, ProviderError):
            return exc
        if isinstance(exc, TimeoutError):
            return ProviderTimeout(adapter.name, "provider call timed out")
        return ProviderUnavailable(
            adapter.name, f"{adapter.name} error: {type(exc).__name__}", None)

    async def _on_error(self, ctx: RequestContext, adapter: ProviderAdapter, model: ModelConfig,
                        err: ProviderError, t0: float, arm: str | None = None,
                        retry: int = 0) -> None:
        """Account for a failed attempt. Returns to let the caller try the next candidate;
        raises the client-safe GatewayError when the request must not fall back."""
        if isinstance(err, ProviderNotConfigured):
            pass  # genuinely unconfigured: skip without penalising the breaker
        elif err.retryable or isinstance(err, ProviderAuthError):
            await self.breaker.record_failure(_cb_name(model))
        self._record(ctx, adapter, model, "error", err.code, t0, arm, retry=retry)
        skippable = (err.retryable or isinstance(err, ProviderAuthError | ProviderNotConfigured))
        if not skippable or not self._fallback_allowed(ctx):
            raise to_gateway_error(err)

    def _mark_success(self, ctx: RequestContext, adapter: ProviderAdapter, model: ModelConfig,
                      first: bool) -> None:
        ctx.model = model.alias
        ctx.provider = adapter.name
        ctx.fallback_used = not first

    async def _candidates(self, ctx: RequestContext, candidates: list[ModelConfig]):
        """Yield (index, model, adapter) for candidates that may be tried right now."""
        for i, model in enumerate(candidates):
            if i > 0 or ctx.attempts:
                rem = ctx.remaining_s()
                if rem is not None and rem < MIN_FALLBACK_S:
                    return
            cap = ctx.max_provider_attempts
            if cap and len(ctx.attempts) >= cap:
                return  # retry budget (limits policy) exhausted
            pause_check = getattr(self, "pause_check", None)
            if pause_check is not None and await pause_check(model.provider):
                continue  # provider paused by an operator (kill switch)
            if not await self.breaker.allow(_cb_name(model)):
                continue
            adapter = self._adapter(model)
            if adapter is None:
                continue
            yield i, model, adapter

    # ---- invoke -----------------------------------------------------------------------
    async def invoke(self, ctx: RequestContext, candidates: list[ModelConfig],
                     preq_builder: PreqBuilder) -> tuple[ProviderResponse, ModelConfig]:
        last: ProviderError | None = None
        tried = 0
        candidates, arm, strategy = await self._arrange(ctx, candidates)
        first_idx = candidates[0].alias if candidates else None
        async for _i, model, adapter in self._candidates(ctx, candidates):
            tried += 1
            retry_no = 0
            while True:
                timeout = self._timeout(ctx)
                preq = preq_builder(model)
                preq.timeout_s = timeout
                t0 = time.monotonic()
                try:
                    resp = await asyncio.wait_for(adapter.chat(preq), timeout + _GRACE_S)
                    break
                except Exception as e:  # noqa: BLE001 - adapters may raise anything
                    last = self._wrap(adapter, e)
                    if await self._maybe_retry(ctx, adapter, model, last, t0, arm, retry_no,
                                               _i < len(candidates) - 1):
                        retry_no += 1
                        continue
                    await self._on_error(ctx, adapter, model, last, t0, arm, retry_no)
                    resp = None
                    break
            if resp is None:
                continue
            await self.breaker.record_success(_cb_name(model))
            self._record(ctx, adapter, model, "success", None, t0, arm, retry=retry_no)
            await self._observe_latency(model, strategy, (time.monotonic() - t0) * 1000)
            self._mark_success(ctx, adapter, model, model.alias == first_idx)
            return resp, model
        rem = ctx.remaining_s()
        raise self._finish_error(ctx, last, tried, rem is not None and rem < MIN_FALLBACK_S)

    # ---- stream -----------------------------------------------------------------------
    async def stream(
        self, ctx: RequestContext, candidates: list[ModelConfig], preq_builder: PreqBuilder
    ) -> tuple[AsyncIterator[ProviderStreamEvent], ModelConfig]:
        last: ProviderError | None = None
        tried = 0
        candidates, arm, strategy = await self._arrange(ctx, candidates)
        first_alias = candidates[0].alias if candidates else None
        async for _i, model, adapter in self._candidates(ctx, candidates):
            tried += 1
            retry_no = 0
            failed = False
            while True:  # UC54: retries only happen before the first event reaches the client
                timeout = self._timeout(ctx)
                preq = preq_builder(model)
                preq.timeout_s = timeout
                t0 = time.monotonic()
                it = None
                try:
                    it = adapter.stream(preq).__aiter__()
                    try:
                        first = await asyncio.wait_for(it.__anext__(), timeout + _GRACE_S)
                    except StopAsyncIteration:
                        first = None
                    break
                except Exception as e:  # noqa: BLE001 - adapters may raise anything
                    last = self._wrap(adapter, e)
                    if it is not None:
                        await _aclose(it)
                    if await self._maybe_retry(ctx, adapter, model, last, t0, arm, retry_no,
                                               _i < len(candidates) - 1):
                        retry_no += 1
                        continue
                    await self._on_error(ctx, adapter, model, last, t0, arm, retry_no)
                    failed = True
                    break
            if failed:
                continue
            self._record(ctx, adapter, model, "success", None, t0, arm, retry=retry_no)
            await self._observe_latency(model, strategy, (time.monotonic() - t0) * 1000)
            self._mark_success(ctx, adapter, model, model.alias == first_alias)
            return self._relay(ctx, adapter, model, it, first, t0), model
        rem = ctx.remaining_s()
        raise self._finish_error(ctx, last, tried, rem is not None and rem < MIN_FALLBACK_S)

    async def _relay(self, ctx: RequestContext, adapter: ProviderAdapter, model: ModelConfig,
                     it: AsyncIterator[ProviderStreamEvent], first: ProviderStreamEvent | None,
                     t0: float) -> AsyncIterator[ProviderStreamEvent]:
        name = _cb_name(model)
        try:
            if first is not None:
                yield first
                while True:
                    # every event is bounded by the provider timeout AND the request deadline
                    rem = ctx.remaining_s()
                    if rem is not None and rem <= 0:
                        raise TimeoutError
                    wait = float(self.settings.provider_timeout_s)
                    if rem is not None:
                        wait = min(wait, rem)
                    try:
                        ev = await asyncio.wait_for(it.__anext__(), max(0.001, wait))
                    except StopAsyncIteration:
                        break
                    yield ev
        except Exception as e:  # noqa: BLE001
            err = self._wrap(adapter, e)
            if err.retryable:
                await self.breaker.record_failure(name)
            self._record(ctx, adapter, model, "error", err.code, t0)
            if err is e:
                raise
            raise err from None
        finally:
            await _aclose(it)
        await self.breaker.record_success(name)

    # ---- admin helpers ----------------------------------------------------------------
    async def circuit_state(self, alias: str) -> ProviderCircuit:
        """Worst circuit across the model (or, for a route, all of its candidates)."""
        try:
            models = await self.resolve(alias)
        except GatewayError:
            return ProviderCircuit()
        return await self._worst(models)

    async def _worst(self, models: list[ModelConfig]) -> ProviderCircuit:
        worst = ProviderCircuit()
        for m in models:
            st = await self.breaker.state(_cb_name(m))
            if _RANK[st["state"]] > _RANK[worst.state] or (
                    st["state"] == worst.state and st["failures"] > worst.failures):
                worst = ProviderCircuit(**st)
        return worst

    async def provider_statuses(self) -> list[ProviderStatus]:
        models = await self.registry.list_models()
        out: list[ProviderStatus] = []
        for name, configured in self.providers.status():
            circuit = await self._worst([m for m in models if m.provider == name])
            base = getattr(self.settings, f"{name}_base_url", None)
            out.append(ProviderStatus(
                name=name, configured=configured, base_url=base, circuit=circuit))
        return out


async def _aclose(it: Any) -> None:
    close = getattr(it, "aclose", None)
    if close is not None:
        try:
            await close()
        except Exception:  # noqa: BLE001
            pass
