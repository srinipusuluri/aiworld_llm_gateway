from __future__ import annotations

from collections import Counter

import httpx
import pytest

from gateway.contracts.chat import ChatCompletionRequest, ChatMessage
from gateway.contracts.identity import Identity
from gateway.contracts.provider import ProviderRequest
from gateway.contracts.registry import RouteAlias
from gateway.core.context import RequestContext
from gateway.providers.factory import ProviderFactory
from gateway.resilience.circuit_breaker import CircuitBreaker
from gateway.routing import ModelRegistry, ModelRouter
from gateway.routing.strategies import ewma, is_canary, pick_weighted, unit_hash
from gateway.storage.kv import MemoryKV


def ctx_for(alias, rid="r1", tenant="acme", user=None):
    req = ChatCompletionRequest(model=alias, user=user,
                                messages=[ChatMessage(role="user", content="hi")])
    ident = Identity(subject="s", tenant_id=tenant, roles=frozenset({"app"}), auth_method="api_key")
    return RequestContext(request_id=rid, request=req, identity=ident)


def build(store, settings, kv=None):
    kv = kv or MemoryKV()
    http = httpx.AsyncClient()
    reg = ModelRegistry(store)
    router = ModelRouter(reg, ProviderFactory(settings, http), CircuitBreaker(kv), settings, kv=kv)
    return router, kv


def preq(m):
    return ProviderRequest(model_id=m.model_id, messages=[ChatMessage(role="user", content="hi")])


async def first(router, ctx):
    cands = await router.resolve(ctx.request.model)
    resp, model = await router.invoke(ctx, cands, preq)
    return model.alias


def test_hash_helpers_deterministic():
    assert unit_hash("a", "b") == unit_hash("a", "b") != unit_hash("a", "c")
    assert 0 <= unit_hash("x") < 1
    assert ewma(None, 100) == 100 and ewma(100, 200) == pytest.approx(130)


def test_pick_weighted_distribution_and_zero_weight():
    t = ["a", "b", "c"]
    c = Counter(t[pick_weighted(t, {"a": 70, "b": 30}, f"r{i}", "x")] for i in range(4000))
    assert 0.65 < c["a"] / 4000 < 0.75 and c["c"] == 0
    assert pick_weighted(t, {}, "k", "x") == 0


def test_canary_percent_bounds():
    assert not any(is_canary(0, "a", "t", f"u{i}") for i in range(200))
    assert all(is_canary(100, "a", "t", f"u{i}") for i in range(200))
    n = sum(is_canary(10, "a", "t", f"u{i}") for i in range(5000))
    assert 350 < n < 650


async def test_weighted_deterministic_and_arm_recorded(store, settings):
    router, _ = build(store, settings)
    ctx = ctx_for("ab-test", rid="req-fixed")
    a = await first(router, ctx)
    b = await first(router, ctx_for("ab-test", rid="req-fixed"))
    assert a == b
    assert ctx.attempts[0].arm == f"weighted:{a}"
    assert any(s.name == "route" and s.attrs["strategy"] == "weighted" for s in ctx.spans)
    seen = Counter([await first(router, ctx_for("ab-test", rid=f"id{i}")) for i in range(300)])
    assert seen["mock-echo"] > seen["mock-echo-b"] > 0


async def test_weighted_keeps_others_as_fallbacks(store, settings):
    await store.routes.upsert(RouteAlias(
        alias="wf", strategy="weighted", targets=["mock-fail", "mock-echo"],
        weights={"mock-fail": 1}))
    router, _ = build(store, settings)
    ctx = ctx_for("wf")
    assert await first(router, ctx) == "mock-echo"  # primary fails -> fallback target serves
    assert ctx.fallback_used and ctx.attempts[0].status == "error"
    assert ctx.attempts[0].arm == "weighted:mock-fail"


async def test_canary_sticky_per_user_and_ratio(store, settings):
    router, _ = build(store, settings)
    arms = {}
    for u in range(300):
        ctx = ctx_for("canary-release", rid=f"r{u}", user=f"user{u}")
        await first(router, ctx)
        arms[u] = ctx.attempts[0].arm
        ctx2 = ctx_for("canary-release", rid=f"other{u}", user=f"user{u}")  # new request id
        await first(router, ctx2)
        assert ctx2.attempts[0].arm == arms[u]  # sticky
    c = Counter(arms.values())
    assert set(c) <= {"canary", "stable"} and 5 < c["canary"] < 70


async def test_canary_selects_correct_target(store, settings):
    await store.routes.upsert(RouteAlias(alias="c100", strategy="canary", canary_percent=100,
                                         targets=["mock-echo", "mock-echo-b"]))
    await store.routes.upsert(RouteAlias(alias="c0", strategy="canary", canary_percent=0,
                                         targets=["mock-echo", "mock-echo-b"]))
    router, _ = build(store, settings)
    assert await first(router, ctx_for("c100", user="u")) == "mock-echo-b"
    assert await first(router, ctx_for("c0", user="u")) == "mock-echo"


async def test_round_robin_cycles(store, settings):
    await store.routes.upsert(RouteAlias(alias="rr", strategy="round_robin",
                                         targets=["mock-echo", "mock-echo-b"]))
    router, kv = build(store, settings)
    got = [await first(router, ctx_for("rr", rid=f"r{i}")) for i in range(4)]
    assert got == ["mock-echo", "mock-echo-b", "mock-echo", "mock-echo-b"]
    assert await kv.get("rr:rr") == "4"


async def test_latency_prefers_fastest_after_learning(store, settings):
    router, kv = build(store, settings)
    # unknown latency: both explored first (mock-echo at index 0, then mock-echo-b)
    served = [await first(router, ctx_for("fastest", rid=f"r{i}")) for i in range(2)]
    assert set(served) == {"mock-echo", "mock-echo-b"}
    assert await kv.get("lat:ewma:mock:mock-echo") is not None
    # force known latencies: b is slower -> mock-echo preferred
    await kv.set("lat:ewma:mock:mock-echo", "5.0")
    await kv.set("lat:ewma:mock:mock-echo-b", "50.0")
    assert await first(router, ctx_for("fastest")) == "mock-echo"
    await kv.set("lat:ewma:mock:mock-echo", "500.0")
    ctx = ctx_for("fastest")
    assert await first(router, ctx) == "mock-echo-b"
    assert ctx.attempts[0].arm == "latency:mock-echo-b"


async def test_stream_uses_strategy(store, settings):
    await store.routes.upsert(RouteAlias(alias="c100", strategy="canary", canary_percent=100,
                                         targets=["mock-echo", "mock-echo-b"]))
    router, _ = build(store, settings)
    ctx = ctx_for("c100", user="u")
    cands = await router.resolve("c100")
    events, model = await router.stream(ctx, cands, preq)
    _ = [e async for e in events]
    assert model.alias == "mock-echo-b" and ctx.attempts[0].arm == "canary"


async def test_priority_route_unchanged(store, settings):
    router, _ = build(store, settings)
    ctx = ctx_for("demo-fallback")
    assert await first(router, ctx) == "mock-echo"
    assert all(a.arm is None for a in ctx.attempts)
    assert not any(s.name == "route" for s in ctx.spans)
