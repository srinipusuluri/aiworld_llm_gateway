from __future__ import annotations

import asyncio

from gateway.contracts.registry import RouteAlias
from gateway.routing import ModelRegistry
from tests.unit.test_routing_router import FakeStore, mk_model


async def test_cache_ttl_and_invalidate():
    now = [0.0]
    st = FakeStore([mk_model("a")], [RouteAlias(alias="r", targets=["a"])])
    reg = ModelRegistry(st, ttl_s=30, clock=lambda: now[0])
    assert (await reg.get_model("a")).alias == "a"
    assert (await reg.get_route("r")).targets == ["a"]
    st.models.d["b"] = mk_model("b")
    assert await reg.get_model("b") is None  # cached
    now[0] = 31
    assert await reg.get_model("b") is not None
    st.models.d["c"] = mk_model("c")
    reg.invalidate()
    assert {m.alias for m in await reg.list_models()} == {"a", "b", "c"}
    assert await reg.get_model("zzz") is None and await reg.get_route("zzz") is None


async def test_concurrent_access_loads_once():
    st = FakeStore([mk_model("a")])
    reg = ModelRegistry(st)
    await asyncio.gather(*(reg.get_model("a") for _ in range(20)))
    assert st.models.calls == 1
