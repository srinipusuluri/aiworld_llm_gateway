"""C6 KVStore protocol + MemoryKV + UpstashKV stub (WP1)."""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

import httpx


class KVStore(Protocol):
    """Minimal KV. ttl_s must be > 0 (or None for no expiry).

    Fixed-window counters: callers embed the window id in the key, e.g.
    ``rl:{scope}:{ident}:{int(now // window_s)}`` and call ``incr(key, 1, ttl_s=window_s)``;
    the TTL is applied only when the key is created, so each window expires on its own.
    """

    async def get(self, key: str) -> str | None: ...
    async def set(self, key: str, value: str, ttl_s: int | None = None) -> None: ...
    async def set_nx(self, key: str, value: str, ttl_s: int | None = None) -> bool: ...
    async def incr(self, key: str, amount: int = 1, ttl_s: int | None = None) -> int: ...
    async def delete(self, key: str) -> None: ...
    async def ping(self) -> bool: ...


class MemoryKV:
    """In-process KV with TTL. `clock` is injectable for frozen-time tests."""

    SWEEP_EVERY = 256  # purge expired keys every N writes to bound memory

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._data: dict[str, tuple[str, float | None]] = {}
        self._writes = 0

    def _after_write(self) -> None:
        self._writes += 1
        if self._writes % self.SWEEP_EVERY == 0:
            now = self._clock()
            for k in [k for k, (_, exp) in self._data.items() if exp is not None and exp <= now]:
                del self._data[k]

    def _live(self, key: str) -> tuple[str, float | None] | None:
        item = self._data.get(key)
        if item is None:
            return None
        if item[1] is not None and item[1] <= self._clock():
            del self._data[key]
            return None
        return item

    def _exp(self, ttl_s: int | None) -> float | None:
        if ttl_s is None:
            return None
        if ttl_s <= 0:
            raise ValueError("ttl_s must be > 0")
        return self._clock() + ttl_s

    async def get(self, key: str) -> str | None:
        item = self._live(key)
        return item[0] if item else None

    async def set(self, key: str, value: str, ttl_s: int | None = None) -> None:
        self._data[key] = (value, self._exp(ttl_s))
        self._after_write()

    async def set_nx(self, key: str, value: str, ttl_s: int | None = None) -> bool:
        if self._live(key) is not None:
            return False
        self._data[key] = (value, self._exp(ttl_s))
        self._after_write()
        return True

    async def incr(self, key: str, amount: int = 1, ttl_s: int | None = None) -> int:
        item = self._live(key)
        if item is None:
            self._data[key] = (str(amount), self._exp(ttl_s))  # ttl set on create only
            self._after_write()
            return amount
        new = int(item[0]) + amount
        self._data[key] = (str(new), item[1])
        self._after_write()
        return new

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)

    async def ping(self) -> bool:
        return True


class UpstashKV:
    """Upstash Redis REST KV. Same semantics as MemoryKV; no import-time connections."""

    def __init__(self, url: str, token: str, http: httpx.AsyncClient | None = None,
                 timeout_s: float = 3.0) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.http = http
        self._timeout = timeout_s

    def _client(self) -> httpx.AsyncClient:
        if self.http is None:  # lazy, shared
            self.http = httpx.AsyncClient(timeout=self._timeout)
        return self.http

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    async def _cmd(self, *args: object) -> object:
        resp = await self._client().post(self.url, json=[str(a) for a in args],
                                         headers=self._headers)
        data = resp.json()
        if resp.status_code >= 400 or "error" in data:
            raise RuntimeError(f"upstash error: {data.get('error', resp.status_code)}")
        return data.get("result")

    async def _pipeline(self, *cmds: tuple[object, ...]) -> list[object]:
        resp = await self._client().post(
            f"{self.url}/pipeline", json=[[str(a) for a in c] for c in cmds],
            headers=self._headers)
        data = resp.json()
        if resp.status_code >= 400 or not isinstance(data, list):
            raise RuntimeError("upstash pipeline error")
        out = []
        for item in data:
            if "error" in item:
                raise RuntimeError(f"upstash error: {item['error']}")
            out.append(item.get("result"))
        return out

    async def get(self, key: str) -> str | None:
        res = await self._cmd("GET", key)
        return None if res is None else str(res)

    async def set(self, key: str, value: str, ttl_s: int | None = None) -> None:
        if ttl_s is None:
            await self._cmd("SET", key, value)
        else:
            await self._cmd("SET", key, value, "EX", ttl_s)

    async def set_nx(self, key: str, value: str, ttl_s: int | None = None) -> bool:
        args: list[object] = ["SET", key, value, "NX"]
        if ttl_s is not None:
            args += ["EX", ttl_s]
        return (await self._cmd(*args)) == "OK"

    async def incr(self, key: str, amount: int = 1, ttl_s: int | None = None) -> int:
        if ttl_s is None:
            return int(await self._cmd("INCRBY", key, amount))  # type: ignore[arg-type]
        # One round trip; EXPIRE NX only sets a ttl when none exists (i.e. on create).
        res = await self._pipeline(("INCRBY", key, amount), ("EXPIRE", key, ttl_s, "NX"))
        return int(res[0])  # type: ignore[arg-type]

    async def delete(self, key: str) -> None:
        await self._cmd("DEL", key)

    async def ping(self) -> bool:
        try:
            return (await self._cmd("PING")) == "PONG"
        except Exception:  # noqa: BLE001
            return False
