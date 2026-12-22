"""Per-provider circuit breaker over KVStore.

closed -> (5 failures in 60s) -> open (30s) -> half_open (one probe) -> closed | open.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from gateway.storage.kv import KVStore


class CircuitBreaker:
    def __init__(
        self,
        kv: KVStore,
        clock: Callable[[], float] = time.time,
        threshold: int = 5,
        failure_window_s: int = 60,
        open_s: int = 30,
    ) -> None:
        self.kv = kv
        self.clock = clock
        self.threshold = threshold
        self.failure_window_s = failure_window_s
        self.open_s = open_s

    def _k(self, name: str, suffix: str) -> str:
        return f"cb:{name}:{suffix}"

    async def _open_until(self, name: str) -> float | None:
        raw = await self.kv.get(self._k(name, "open"))
        return float(raw) if raw is not None else None

    async def _trip(self, name: str) -> None:
        await self.kv.set(
            self._k(name, "open"), str(self.clock() + self.open_s), ttl_s=self.open_s
        )
        await self.kv.set(self._k(name, "tripped"), "1", ttl_s=3600)
        await self.kv.delete(self._k(name, "probe"))
        await self.kv.delete(self._k(name, "fails"))

    async def _state(self, name: str) -> str:
        if await self._open_until(name) is not None:
            return "open"
        if await self.kv.get(self._k(name, "tripped")) is not None:
            return "half_open"
        return "closed"

    async def allow(self, name: str) -> bool:
        st = await self._state(name)
        if st == "closed":
            return True
        if st == "open":
            return False
        return await self.kv.set_nx(self._k(name, "probe"), "1", ttl_s=self.open_s)

    async def record_success(self, name: str) -> None:
        for s in ("fails", "open", "tripped", "probe"):
            await self.kv.delete(self._k(name, s))

    async def record_failure(self, name: str) -> None:
        st = await self._state(name)
        if st == "open":
            return
        if st == "half_open":
            await self._trip(name)
            return
        n = await self.kv.incr(self._k(name, "fails"), 1, ttl_s=self.failure_window_s)
        if n >= self.threshold:
            await self._trip(name)

    async def state(self, name: str) -> dict[str, Any]:
        st = await self._state(name)
        raw = await self.kv.get(self._k(name, "fails"))
        until = await self._open_until(name)
        return {
            "state": st,
            "failures": int(raw) if raw else 0,
            "open_until": until,
        }
