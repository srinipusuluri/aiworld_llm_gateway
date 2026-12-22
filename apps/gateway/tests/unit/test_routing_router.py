from __future__ import annotations

import time

import httpx
import pytest
import pytest_asyncio

from gateway.config import Settings
from gateway.contracts.chat import ChatCompletionRequest, ChatMessage, GatewayOptions
from gateway.contracts.errors import GatewayError
from gateway.contracts.provider import (
    ProviderBadRequest,
    ProviderNotConfigured,
    ProviderRequest,
    ProviderResponse,
    ProviderStreamEvent,
    ProviderUnavailable,
)
from gateway.contracts.registry import ModelConfig, RouteAlias
from gateway.core.context import RequestContext
from gateway.providers.factory import ProviderFactory
from gateway.providers.mock import MockProvider
from gateway.resilience.circuit_breaker import CircuitBreaker
from gateway.routing import ModelRegistry, ModelRouter


def mk_settings(**kw) -> Settings:
    base = dict(_env_file=None, ENVIRONMENT="test", API_KEY_PEPPER="p", JWT_SECRET="j" * 40,
                DATABASE_URL="sqlite+aiosqlite:///:memory:")
    base.update(kw)
    return Settings(**base)


def mk_model(alias, provider="mock", model_id=None, cin=0.0, cout=0.0, **kw) -> ModelConfig:
    return ModelConfig(alias=alias, provider=provider, model_id=model_id or alias,
                       context_window=1000, input_cost_per_1k=cin, output_cost_per_1k=cout, **kw)


def mk_ctx(fallback=True, deadline_in=None) -> RequestContext:
    req = ChatCompletionRequest(model="x", messages=[ChatMessage(role="user", content="hi")],
                                gateway=GatewayOptions(fallback=fallback))
    dl = None if deadline_in is None else time.monotonic() + deadline_in
    return RequestContext(request_id="r1", request=req, deadline=dl)


def builder(model: ModelConfig) -> ProviderRequest:
    msgs = [ChatMessage(role="user", content="hello")]
    return ProviderRequest(model_id=model.model_id, messages=msgs)


class FakeStore:
    def __init__(self, models, routes=()):
        self.models = _Repo({m.alias: m for m in models})
        self.routes = _Repo({r.alias: r for r in routes})


class _Repo:
    def __init__(self, d):
        self.d = d
        self.calls = 0

    async def list(self):
        self.calls += 1
        return list(self.d.values())

    async def get(self, alias):
        return self.d.get(alias)


class FakeFactory:
    def __init__(self, adapters: dict):
        self.adapters = adapters

    def get(self, name):
        if name not in self.adapters:
            raise ProviderNotConfigured(name, "nope")
        return self.adapters[name]

    def status(self):
        return [(n, True) for n in self.adapters]


class ScriptedAdapter:
    def __init__(self, name, error=None, events=None, fail_after=None):
        self.name = name
        self.error = error
        self.events = events or [ProviderStreamEvent(delta="a"), ProviderStreamEvent(delta="b"),
                                 ProviderStreamEvent(finish_reason="stop")]
        self.fail_after = fail_after
        self.calls = 0

    def is_configured(self):
        return True

    async def chat(self, req):
        self.calls += 1
        if self.error:
            raise self.error
        return ProviderResponse(content="ok", raw_model=req.model_id)

    async def stream(self, req):
        self.calls += 1
        if self.error and self.fail_after is None:
            raise self.error
        for i, ev in enumerate(self.events):
            if self.fail_after is not None and i == self.fail_after:
                raise self.error
            yield ev


@pytest_asyncio.fixture
async def http():
    async with httpx.AsyncClient() as c:
        yield c


@pytest.fixture
def make_router(kv, http):
    def _make(models, routes=(), adapters=None, settings=None):
        st = settings or mk_settings()
        reg = ModelRegistry(FakeStore(models, routes), ttl_s=30)
        factory = FakeFactory(adapters) if adapters is not None else ProviderFactory(st, http)
        breaker = CircuitBreaker(kv)
        return ModelRouter(reg, factory, breaker, st), breaker
    return _make


# ---- resolve ---------------------------------------------------------------------------
async def test_resolve_unknown(make_router):
    r, _ = make_router([mk_model("a")])
    with pytest.raises(GatewayError) as ei:
        await r.resolve("nope")
    assert ei.value.code == "model_not_found" and ei.value.status == 404


async def test_resolve_route_dedupe_disabled_fallbacks(make_router):
    models = [mk_model("a", fallbacks=["b", "c"]), mk_model("b", enabled=False),
              mk_model("c"), mk_model("d")]
    routes = [RouteAlias(alias="r", targets=["a", "d", "c", "ghost"])]
    r, _ = make_router(models, routes)
    assert [m.alias for m in await r.resolve("r")] == ["a", "c", "d"]
    assert [m.alias for m in await r.resolve("a")] == ["a", "c"]
    assert await r.resolve("b") == []


async def test_resolve_cheapest(make_router):
    models = [mk_model("x", cin=1, cout=2), mk_model("y", cin=0.1, cout=0.1),
              mk_model("z", cin=0.5, cout=0.5)]
    routes = [RouteAlias(alias="cheap", targets=["x", "y", "z"], strategy="cheapest"),
              RouteAlias(alias="prio", targets=["x", "y", "z"])]
    r, _ = make_router(models, routes)
    assert [m.alias for m in await r.resolve("cheap")] == ["y", "z", "x"]
    assert [m.alias for m in await r.resolve("prio")] == ["x", "y", "z"]


async def test_resolve_fallback_chain_and_cycle(make_router):
    models = [mk_model("a", fallbacks=["b"]), mk_model("b", fallbacks=["c"]),
              mk_model("c", fallbacks=["a", "b"])]
    r, _ = make_router(models)
    assert [m.alias for m in await r.resolve("a")] == ["a", "b", "c"]
    assert [m.alias for m in await r.resolve("c")] == ["c", "a", "b"]


async def test_resolve_seeded_routes(store, kv, http):
    st = mk_settings()
    r = ModelRouter(ModelRegistry(store), ProviderFactory(st, http), CircuitBreaker(kv), st)
    assert [m.alias for m in await r.resolve("demo-fallback")] == ["mock-fail", "mock-echo"]
    assert (await r.resolve("fast"))[-1].alias == "mock-echo"
    assert (await r.resolve("sonnet"))[0].alias == "sonnet"


# ---- invoke ----------------------------------------------------------------------------
async def test_demo_fallback_route(store, kv, http):
    st = mk_settings()
    r = ModelRouter(ModelRegistry(store), ProviderFactory(st, http), CircuitBreaker(kv), st)
    ctx = mk_ctx()
    resp, model = await r.invoke(ctx, await r.resolve("demo-fallback"), builder)
    assert model.alias == "mock-echo" and resp.content == "Echo: hello"
    assert len(ctx.attempts) == 2
    assert ctx.attempts[0].status == "error"
    assert ctx.attempts[0].error_code == "provider_unavailable"
    assert ctx.attempts[1].status == "success"
    assert ctx.fallback_used is True and ctx.model == "mock-echo" and ctx.provider == "mock"


async def test_first_success_no_fallback_flag(make_router):
    r, br = make_router([mk_model("a", "p1")], adapters={"p1": ScriptedAdapter("p1")})
    ctx = mk_ctx()
    _, m = await r.invoke(ctx, await r.resolve("a"), builder)
    assert m.alias == "a" and ctx.fallback_used is False and ctx.provider == "p1"


async def test_bad_request_no_fallback(make_router):
    bad = ScriptedAdapter("p1", error=ProviderBadRequest("p1", "bad"))
    good = ScriptedAdapter("p2")
    r, _ = make_router([mk_model("a", "p1"), mk_model("b", "p2")],
                       [RouteAlias(alias="r", targets=["a", "b"])], {"p1": bad, "p2": good})
    ctx = mk_ctx()
    with pytest.raises(GatewayError) as ei:
        await r.invoke(ctx, await r.resolve("r"), builder)
    assert ei.value.code == "provider_error" and good.calls == 0


async def test_open_circuit_skips_and_state_transitions(make_router):
    a = ScriptedAdapter("p1", error=ProviderUnavailable("p1", "down"))
    b = ScriptedAdapter("p2")
    r, br = make_router([mk_model("a", "p1"), mk_model("b", "p2")],
                        [RouteAlias(alias="r", targets=["a", "b"])], {"p1": a, "p2": b})
    cands = await r.resolve("r")
    for _ in range(5):
        await r.invoke(mk_ctx(), cands, builder)
    assert a.calls == 5
    assert (await br.state("p1:a"))["state"] == "open"
    assert (await r.circuit_state("a")).state == "open"
    ctx = mk_ctx()
    await r.invoke(ctx, cands, builder)
    assert a.calls == 5  # skipped
    assert len(ctx.attempts) == 1 and ctx.fallback_used is True
    st = {s.name: s for s in await r.provider_statuses()}
    assert st["p1"].circuit.state == "open" and st["p2"].circuit.state == "closed"


async def test_success_resets_breaker(make_router):
    a = ScriptedAdapter("p1", error=ProviderUnavailable("p1", "down"))
    r, br = make_router([mk_model("a", "p1"), mk_model("b", "p2")],
                        [RouteAlias(alias="r", targets=["a", "b"])],
                        {"p1": a, "p2": ScriptedAdapter("p2")})
    await r.invoke(mk_ctx(), await r.resolve("r"), builder)
    assert (await br.state("p1:a"))["failures"] == 1
    a.error = None
    await r.invoke(mk_ctx(), await r.resolve("r"), builder)
    assert (await br.state("p1:a"))["failures"] == 0


async def test_all_down_503(make_router):
    e = ProviderUnavailable("p", "down")
    r, _ = make_router([mk_model("a", "p1"), mk_model("b", "p2")],
                       [RouteAlias(alias="r", targets=["a", "b"])],
                       {"p1": ScriptedAdapter("p1", error=e), "p2": ScriptedAdapter("p2", error=e)})
    ctx = mk_ctx()
    with pytest.raises(GatewayError) as ei:
        await r.invoke(ctx, await r.resolve("r"), builder)
    assert ei.value.code == "all_providers_unavailable" and ei.value.status == 503
    assert len(ctx.attempts) == 2


async def test_fallback_disabled(make_router):
    good = ScriptedAdapter("p2")
    r, _ = make_router([mk_model("a", "p1"), mk_model("b", "p2")],
                       [RouteAlias(alias="r", targets=["a", "b"])],
                       {"p1": ScriptedAdapter("p1", error=ProviderUnavailable("p1", "x")),
                        "p2": good})
    with pytest.raises(GatewayError) as ei:
        await r.invoke(mk_ctx(fallback=False), await r.resolve("r"), builder)
    assert ei.value.code == "provider_error" and good.calls == 0


async def test_mock_substitution_when_unconfigured(make_router):
    r, _ = make_router([mk_model("gpt", "openai", "gpt-4o")])  # real factory, no key
    ctx = mk_ctx()
    resp, m = await r.invoke(ctx, await r.resolve("gpt"), builder)
    assert resp.content == "Echo: hello" and ctx.provider == "mock" and ctx.model == "gpt"
    assert ctx.fallback_used is False


async def test_unconfigured_skipped_without_mock_fallback(make_router):
    st = mk_settings(MOCK_FALLBACK="false")
    r, _ = make_router([mk_model("gpt", "openai", "gpt-4o"), mk_model("e", "mock")],
                       [RouteAlias(alias="r", targets=["gpt", "e"])], settings=st)
    ctx = mk_ctx()
    _, m = await r.invoke(ctx, await r.resolve("r"), builder)
    assert m.alias == "e" and ctx.fallback_used is True
    r2, _ = make_router([mk_model("gpt", "openai", "gpt-4o")], settings=st)
    with pytest.raises(GatewayError) as ei:
        await r2.invoke(mk_ctx(), await r2.resolve("gpt"), builder)
    assert ei.value.code == "all_providers_unavailable"


async def test_deadline_timeout_504(make_router):
    st = mk_settings(PROVIDER_TIMEOUT_S="0.2")
    r, _ = make_router([mk_model("slow", "mock", "mock-slow"), mk_model("e", "mock")],
                       [RouteAlias(alias="r", targets=["slow", "e"])], settings=st)
    ctx = mk_ctx(deadline_in=1.0)  # < 5s remaining so fallback is never started
    t0 = time.monotonic()
    with pytest.raises(GatewayError) as ei:
        await r.invoke(ctx, await r.resolve("r"), builder)
    assert ei.value.code == "upstream_timeout" and ei.value.status == 504
    assert time.monotonic() - t0 < 1.5 and len(ctx.attempts) == 1


async def test_attempt_timeout_capped_by_deadline(make_router):
    st = mk_settings(PROVIDER_TIMEOUT_S="25")
    seen = []

    def b(m):
        p = builder(m)
        seen.append(p)
        return p

    r, _ = make_router([mk_model("a", "p1")], adapters={"p1": ScriptedAdapter("p1")}, settings=st)
    await r.invoke(mk_ctx(deadline_in=2.0), await r.resolve("a"), b)
    assert seen[0].timeout_s <= 2.0


async def test_slow_then_fallback_with_ample_deadline(make_router):
    st = mk_settings(PROVIDER_TIMEOUT_S="0.2")
    r, _ = make_router([mk_model("slow", "mock", "mock-slow"), mk_model("e", "mock")],
                       [RouteAlias(alias="r", targets=["slow", "e"])], settings=st)
    ctx = mk_ctx(deadline_in=60)
    _, m = await r.invoke(ctx, await r.resolve("r"), builder)
    assert m.alias == "e" and ctx.attempts[0].error_code == "upstream_timeout"


# ---- stream ----------------------------------------------------------------------------
async def collect(it):
    return [ev async for ev in it]


async def test_stream_fallback_before_first_event(make_router):
    bad = ScriptedAdapter("p1", error=ProviderUnavailable("p1", "x"))
    good = ScriptedAdapter("p2")
    r, br = make_router([mk_model("a", "p1"), mk_model("b", "p2")],
                        [RouteAlias(alias="r", targets=["a", "b"])], {"p1": bad, "p2": good})
    ctx = mk_ctx()
    it, m = await r.stream(ctx, await r.resolve("r"), builder)
    evs = await collect(it)
    assert m.alias == "b" and ctx.fallback_used is True
    assert [e.delta for e in evs] == ["a", "b", None]
    assert (await br.state("p1:a"))["failures"] == 1
    assert (await br.state("p2:b"))["failures"] == 0


async def test_stream_error_after_first_event_propagates(make_router):
    flaky = ScriptedAdapter("p1", error=ProviderUnavailable("p1", "cut"), fail_after=1)
    good = ScriptedAdapter("p2")
    r, br = make_router([mk_model("a", "p1"), mk_model("b", "p2")],
                        [RouteAlias(alias="r", targets=["a", "b"])], {"p1": flaky, "p2": good})
    ctx = mk_ctx()
    it, m = await r.stream(ctx, await r.resolve("r"), builder)
    got = []
    with pytest.raises(ProviderUnavailable):
        async for ev in it:
            got.append(ev)
    assert m.alias == "a" and len(got) == 1 and good.calls == 0
    assert (await br.state("p1:a"))["failures"] == 1


async def test_stream_success_records_on_completion_and_passthrough(make_router):
    a = ScriptedAdapter("p1")
    r, br = make_router([mk_model("a", "p1")], adapters={"p1": a})
    await br.record_failure("p1:a")
    it, _ = await r.stream(mk_ctx(), await r.resolve("a"), builder)
    assert (await br.state("p1:a"))["failures"] == 1
    evs = await collect(it)
    assert evs == a.events
    assert (await br.state("p1:a"))["failures"] == 0


async def test_stream_bad_request_no_fallback(make_router):
    good = ScriptedAdapter("p2")
    r, _ = make_router([mk_model("a", "p1"), mk_model("b", "p2")],
                       [RouteAlias(alias="r", targets=["a", "b"])],
                       {"p1": ScriptedAdapter("p1", error=ProviderBadRequest("p1", "bad")),
                        "p2": good})
    with pytest.raises(GatewayError):
        await r.stream(mk_ctx(), await r.resolve("r"), builder)
    assert good.calls == 0


async def test_stream_mock_demo_fallback(store, kv, http):
    st = mk_settings()
    r = ModelRouter(ModelRegistry(store), ProviderFactory(st, http), CircuitBreaker(kv), st)
    ctx = mk_ctx()
    it, m = await r.stream(ctx, await r.resolve("demo-fallback"), builder)
    text = "".join(e.delta or "" for e in await collect(it))
    assert m.alias == "mock-echo" and text == "Echo: hello" and len(ctx.attempts) == 2


def test_mockprovider_is_used():
    assert MockProvider().is_configured()
