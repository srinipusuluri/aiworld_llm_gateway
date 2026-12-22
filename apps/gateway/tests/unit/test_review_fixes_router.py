"""Regression tests for review findings M1, L2, L3, H4 (router level)."""
from __future__ import annotations

import asyncio

import pytest

from gateway.contracts.errors import GatewayError
from gateway.contracts.provider import (
    ProviderAuthError,
    ProviderNotConfigured,
    ProviderResponse,
    ProviderStreamEvent,
    ProviderTimeout,
)
from gateway.contracts.registry import RouteAlias
from gateway.resilience.circuit_breaker import CircuitBreaker
from gateway.routing import ModelRegistry, ModelRouter
from tests.unit.test_routing_router import (
    FakeFactory,
    FakeStore,
    ScriptedAdapter,
    builder,
    mk_ctx,
    mk_model,
    mk_settings,
)


@pytest.fixture
def make_router(kv):
    def _make(models, routes=(), adapters=None, settings=None):
        st = settings or mk_settings()
        reg = ModelRegistry(FakeStore(models, routes), ttl_s=30)
        rt = ModelRouter(reg, FakeFactory(adapters), CircuitBreaker(kv), st)
        return rt, rt.breaker
    return _make


class Boom:
    """Adapter raising a non-ProviderError."""
    name = "boom"

    def is_configured(self):
        return True

    async def chat(self, req):
        raise RuntimeError("secret internals")

    async def stream(self, req):
        raise RuntimeError("secret internals")
        yield  # pragma: no cover


def _two(make_router, bad, good=None, **kw):
    models = [mk_model("a", provider="bad"), mk_model("b", provider="good")]
    routes = [RouteAlias(alias="r", targets=["a", "b"])]
    adapters = {"bad": bad, "good": good or ScriptedAdapter("good")}
    return make_router(models, routes, adapters=adapters, **kw)


async def test_m1_auth_401_falls_back_and_records_breaker_failure(make_router):
    bad = ScriptedAdapter("bad", error=ProviderAuthError("bad", "rejected", 401))
    r, breaker = _two(make_router, bad)
    ctx = mk_ctx()
    cands = await r.resolve("r")
    resp, model = await r.invoke(ctx, cands, builder)
    assert model.alias == "b" and ctx.fallback_used
    assert [a.status for a in ctx.attempts] == ["error", "success"]
    assert ctx.attempts[0].error_code == "provider_auth_error"
    assert (await breaker.state("bad:a"))["failures"] == 1
    assert bad.calls == 1  # not retried on the same provider


async def test_m1_auth_last_candidate_is_generic_502(make_router):
    bad = ScriptedAdapter("bad", error=ProviderAuthError("bad", "key sk-LEAK rejected", 403))
    r, _ = make_router([mk_model("a", provider="bad")], adapters={"bad": bad})
    with pytest.raises(GatewayError) as ei:
        await r.invoke(mk_ctx(), await r.resolve("a"), builder)
    assert ei.value.status == 502 and ei.value.code == "provider_error"
    assert "LEAK" not in ei.value.message


async def test_m1_auth_stream_falls_back(make_router):
    bad = ScriptedAdapter("bad", error=ProviderAuthError("bad", "rejected", 401))
    r, breaker = _two(make_router, bad)
    ctx = mk_ctx()
    it, model = await r.stream(ctx, await r.resolve("r"), builder)
    assert model.alias == "b"
    assert [e.delta async for e in it if e.delta] == ["a", "b"]
    assert (await breaker.state("bad:a"))["failures"] == 1


async def test_m1_not_configured_skipped_without_breaker_failure(make_router):
    bad = ScriptedAdapter("bad", error=ProviderNotConfigured("bad", "no key"))
    r, breaker = _two(make_router, bad)
    resp, model = await r.invoke(mk_ctx(), await r.resolve("r"), builder)
    assert model.alias == "b"
    assert (await breaker.state("bad:a"))["failures"] == 0


async def test_l2_single_candidate_timeout_is_504(make_router):
    bad = ScriptedAdapter("bad", error=ProviderTimeout("bad", "slow"))
    r, _ = make_router([mk_model("a", provider="bad")], adapters={"bad": bad})
    with pytest.raises(GatewayError) as ei:
        await r.invoke(mk_ctx(), await r.resolve("a"), builder)
    assert ei.value.status == 504 and ei.value.code == "upstream_timeout"
    with pytest.raises(GatewayError) as ei:
        await r.stream(mk_ctx(), await r.resolve("a"), builder)
    assert ei.value.status == 504


async def test_l3_non_provider_error_is_wrapped(make_router):
    r, breaker = _two(make_router, Boom())
    ctx = mk_ctx()
    resp, model = await r.invoke(ctx, await r.resolve("r"), builder)
    assert model.alias == "b"
    assert ctx.attempts[0].error_code == "provider_unavailable"
    assert (await breaker.state("bad:a"))["failures"] == 1
    ctx = mk_ctx()
    it, model = await r.stream(ctx, await r.resolve("r"), builder)  # first-event exception
    assert model.alias == "b"
    await it.aclose()
    # sole candidate: sanitized error, never a raw RuntimeError
    r2, _ = make_router([mk_model("a", provider="bad")], adapters={"bad": Boom()})
    with pytest.raises(GatewayError) as ei:
        await r2.invoke(mk_ctx(), await r2.resolve("a"), builder)
    assert ei.value.code == "all_providers_unavailable"


class SlowDrip:
    name = "drip"

    def __init__(self, gap):
        self.gap = gap
        self.closed = False

    def is_configured(self):
        return True

    async def chat(self, req):
        return ProviderResponse(content="x")

    async def stream(self, req):
        try:
            for _ in range(100):
                yield ProviderStreamEvent(delta="x")
                await asyncio.sleep(self.gap)
        finally:
            self.closed = True


async def test_h4_relay_enforces_deadline_after_first_event(make_router):
    drip = SlowDrip(0.05)
    r, breaker = make_router([mk_model("a", provider="drip")], adapters={"drip": drip},
                             settings=mk_settings(PROVIDER_TIMEOUT_S=5, REQUEST_DEADLINE_S=5))
    ctx = mk_ctx(deadline_in=0.3)
    it, _ = await r.stream(ctx, await r.resolve("a"), builder)
    got = 0
    with pytest.raises(ProviderTimeout):
        async for _ev in it:
            got += 1
    assert 1 <= got < 20
    assert drip.closed
    assert (await breaker.state("drip:a"))["failures"] == 1


async def test_h4_relay_enforces_per_event_provider_timeout(make_router):
    drip = SlowDrip(1.0)
    r, _ = make_router([mk_model("a", provider="drip")], adapters={"drip": drip},
                       settings=mk_settings(PROVIDER_TIMEOUT_S=0.2, REQUEST_DEADLINE_S=50))
    it, _ = await r.stream(mk_ctx(deadline_in=50), await r.resolve("a"), builder)
    with pytest.raises(ProviderTimeout):
        async for _ev in it:
            pass
