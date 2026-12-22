import pytest

from gateway.contracts.chat import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Choice,
    GatewayMeta,
    GatewayOptions,
    ToolDef,
    ToolFunction,
    Usage,
)
from gateway.resilience.cache import ResponseCache, is_cacheable
from gateway.resilience.circuit_breaker import CircuitBreaker
from gateway.resilience.rate_limit import RateLimiter
from gateway.storage.kv import MemoryKV


class Clock:
    def __init__(self, t=1_000_040.0):
        self.t = t

    def __call__(self):
        return self.t


async def test_rate_limit_allows_n_rejects_n_plus_1_and_resets():
    c = Clock(1_000_040.0)  # 20s into a 60s window (starts 1_000_020)
    rl = RateLimiter(MemoryKV(c), c)
    results = [await rl.hit("key", "k1", 3) for _ in range(4)]
    assert [r.allowed for r in results] == [True, True, True, False]
    assert [r.remaining for r in results] == [2, 1, 0, 0]
    assert results[0].reset_s == 40
    assert results[0].headers()["X-RateLimit-Remaining"] == "2"
    other = await rl.hit("key", "k2", 3)
    assert other.allowed and other.remaining == 2
    c.t += 41  # next window
    r = await rl.hit("key", "k1", 3)
    assert r.allowed and r.remaining == 2 and r.reset_s == 59


async def test_breaker_lifecycle():
    c = Clock()
    cb = CircuitBreaker(MemoryKV(c), c)
    assert await cb.allow("p")
    for _ in range(4):
        await cb.record_failure("p")
    st = await cb.state("p")
    assert st["state"] == "closed" and st["failures"] == 4
    await cb.record_failure("p")
    st = await cb.state("p")
    assert st["state"] == "open" and st["open_until"] == c.t + 30
    assert not await cb.allow("p")
    c.t += 31
    assert (await cb.state("p"))["state"] == "half_open"
    assert await cb.allow("p")  # the one probe
    assert not await cb.allow("p")
    await cb.record_failure("p")  # probe fails -> reopen
    assert (await cb.state("p"))["state"] == "open"
    c.t += 31
    assert await cb.allow("p")
    await cb.record_success("p")
    assert (await cb.state("p"))["state"] == "closed"
    assert await cb.allow("p") and await cb.allow("p")


async def test_breaker_failures_expire_after_window():
    c = Clock()
    cb = CircuitBreaker(MemoryKV(c), c)
    for _ in range(4):
        await cb.record_failure("p")
    c.t += 61
    await cb.record_failure("p")
    assert (await cb.state("p"))["state"] == "closed"


def _req(**kw):
    base = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
    base.update(kw)
    return ChatCompletionRequest(**base)


def test_cache_key_variation():
    k = ResponseCache.make_key
    base = k("t1", _req(temperature=0), "gpt")
    assert base == k("t1", _req(temperature=0), "gpt")
    assert base != k("t2", _req(temperature=0), "gpt")
    assert base != k("t1", _req(temperature=0), "other")
    assert base != k("t1", _req(temperature=0.5), "gpt")
    assert base != k("t1", _req(temperature=0, max_tokens=5), "gpt")
    assert base != k("t1", _req(temperature=0, stop="x"), "gpt")
    assert base != k("t1", _req(temperature=0, top_p=0.5), "gpt")
    assert base != k("t1", _req(temperature=0, response_format={"type": "json_object"}), "gpt")
    tool = ToolDef(function=ToolFunction(name="f"))
    assert base != k("t1", _req(temperature=0, tools=[tool]), "gpt")
    assert base != k(
        "t1", _req(temperature=0, messages=[{"role": "user", "content": "yo"}]), "gpt"
    )


def test_is_cacheable_rules():
    assert is_cacheable(_req(temperature=0))
    assert not is_cacheable(_req())
    assert not is_cacheable(_req(temperature=0.7))
    assert is_cacheable(_req(gateway=GatewayOptions(cache=True)))
    assert not is_cacheable(_req(temperature=0, gateway=GatewayOptions(cache=False)))
    assert not is_cacheable(_req(temperature=0, stream=True))
    assert not is_cacheable(
        _req(gateway=GatewayOptions(cache=True), tools=[ToolDef(function=ToolFunction(name="f"))])
    )


async def test_cache_roundtrip_and_ttl():
    c = Clock()
    cache = ResponseCache(MemoryKV(c))
    resp = ChatCompletionResponse(
        id="x",
        created=1,
        model="m",
        choices=[Choice(message=ChatMessage(role="assistant", content="yo"))],
        usage=Usage(total_tokens=3),
        gateway=GatewayMeta(request_id="r", alias="m", provider="p", provider_model="pm"),
    )
    assert await cache.get("cache:k") is None
    await cache.set("cache:k", resp, ttl=10)
    got = await cache.get("cache:k")
    assert got == resp
    c.t += 11
    assert await cache.get("cache:k") is None


@pytest.mark.parametrize("n", [1])
def test_dummy(n):
    assert n
