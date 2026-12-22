from __future__ import annotations

import json

import httpx
import pytest
import respx

from gateway.config import Settings
from gateway.storage.factory import build_kv, build_store
from gateway.storage.kv import MemoryKV, UpstashKV

URL = "https://example.upstash.io"


@pytest.fixture
def kv():
    return UpstashKV(URL, "tok")


@respx.mock
async def test_get_set_delete(kv):
    route = respx.post(URL).mock(side_effect=[
        httpx.Response(200, json={"result": "OK"}),
        httpx.Response(200, json={"result": "v"}),
        httpx.Response(200, json={"result": None}),
        httpx.Response(200, json={"result": 1}),
    ])
    await kv.set("k", "v", ttl_s=30)
    assert await kv.get("k") == "v"
    assert await kv.get("missing") is None
    await kv.delete("k")
    bodies = [json.loads(c.request.content) for c in route.calls]
    assert bodies[0] == ["SET", "k", "v", "EX", "30"]
    assert bodies[1] == ["GET", "k"]
    assert bodies[3] == ["DEL", "k"]
    assert route.calls[0].request.headers["authorization"] == "Bearer tok"


@respx.mock
async def test_set_without_ttl_and_nx(kv):
    route = respx.post(URL).mock(side_effect=[
        httpx.Response(200, json={"result": "OK"}),
        httpx.Response(200, json={"result": "OK"}),
        httpx.Response(200, json={"result": None}),
    ])
    await kv.set("a", "1")
    assert await kv.set_nx("b", "1", ttl_s=5) is True
    assert await kv.set_nx("b", "2") is False
    assert json.loads(route.calls[0].request.content) == ["SET", "a", "1"]
    assert json.loads(route.calls[1].request.content) == ["SET", "b", "1", "NX", "EX", "5"]
    assert json.loads(route.calls[2].request.content) == ["SET", "b", "2", "NX"]


@respx.mock
async def test_incr_pipeline_and_plain(kv):
    pipe = respx.post(f"{URL}/pipeline").mock(
        return_value=httpx.Response(200, json=[{"result": 3}, {"result": 1}]))
    plain = respx.post(URL).mock(return_value=httpx.Response(200, json={"result": 7}))
    assert await kv.incr("c", 3, ttl_s=60) == 3
    assert json.loads(pipe.calls[0].request.content) == [
        ["INCRBY", "c", "3"], ["EXPIRE", "c", "60", "NX"]]
    assert await kv.incr("c") == 7
    assert json.loads(plain.calls[0].request.content) == ["INCRBY", "c", "1"]


@respx.mock
async def test_ping_and_errors(kv):
    respx.post(URL).mock(side_effect=[
        httpx.Response(200, json={"result": "PONG"}),
        httpx.Response(401, json={"error": "WRONGPASS"}),
        httpx.Response(200, json={"error": "ERR bad"}),
        httpx.ConnectError("down"),
    ])
    assert await kv.ping() is True
    assert await kv.ping() is False
    with pytest.raises(RuntimeError):
        await kv.get("x")
    assert await kv.ping() is False


@respx.mock
async def test_pipeline_error(kv):
    respx.post(f"{URL}/pipeline").mock(
        return_value=httpx.Response(200, json=[{"error": "ERR"}, {"result": 0}]))
    with pytest.raises(RuntimeError):
        await kv.incr("c", ttl_s=1)


@respx.mock
async def test_injected_client_and_trailing_slash():
    route = respx.post(URL).mock(return_value=httpx.Response(200, json={"result": "x"}))
    async with httpx.AsyncClient() as http:
        kv = UpstashKV(URL + "/", "t", http=http)
        assert await kv.get("k") == "x"
    assert route.called


def test_build_kv_selection():
    base = dict(_env_file=None, ENVIRONMENT="test")
    assert isinstance(build_kv(Settings(**base)), MemoryKV)
    s = Settings(**base, UPSTASH_REDIS_REST_URL=URL, UPSTASH_REDIS_REST_TOKEN="t")
    assert isinstance(build_kv(s), UpstashKV)
    s = Settings(**base, KV_REST_API_URL=URL, KV_REST_API_TOKEN="t")
    assert isinstance(build_kv(s), UpstashKV)


def test_build_store_no_connection_and_url_conversion(monkeypatch):
    from gateway.storage.sql.db import normalize_url
    assert normalize_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    s = Settings(_env_file=None, ENVIRONMENT="test",
                 DATABASE_URL="postgresql://u:p@localhost:1/db")
    store = build_store(s)  # must not connect
    assert store.engine.url.drivername == "postgresql+psycopg"
    assert type(store.engine.pool).__name__ == "NullPool"
    monkeypatch.setenv("VERCEL", "1")
    v = build_store(Settings(_env_file=None, ENVIRONMENT="test", API_KEY_PEPPER="pp",
                             JWT_SECRET="j" * 40))
    assert str(v.engine.url).endswith("/tmp/gateway.db")
