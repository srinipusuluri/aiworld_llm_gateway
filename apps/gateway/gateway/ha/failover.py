"""UC69: KV fallback to MemoryKV and read-replica fallback to the primary database.

Both wrappers are fail-open for availability and say so: `FailoverKV.degraded` and
`ReplicaState.degraded` are surfaced in /ready. Memory fallback means counters (rate limits,
budgets, breaker state, cache) become per-process while degraded; they are NOT shared
across replicas until the primary KV recovers.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from ..storage.kv import KVStore, MemoryKV

log = logging.getLogger("gateway.ha")


class FailoverKV:
    """Wraps a remote KV (e.g. Upstash). On any exception the operation is served by an
    in-process MemoryKV and the wrapper stays degraded for `retry_s`, after which the next
    call probes the primary again. State written to memory while degraded is not copied back."""

    def __init__(self, primary: KVStore, fallback: KVStore | None = None, retry_s: float = 10.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.primary = primary
        self.fallback: KVStore = fallback or MemoryKV()
        self.retry_s = retry_s
        self._clock = clock
        self.degraded = False
        self.degraded_since: float | None = None
        self.last_error: str | None = None
        self.failovers = 0
        self.recoveries = 0
        self._retry_at = 0.0

    def status(self) -> dict[str, Any]:
        return {"degraded": self.degraded, "failovers": self.failovers,
                "recoveries": self.recoveries, "last_error": self.last_error,
                "mode": "memory-fallback" if self.degraded else "primary"}

    def _trip(self, exc: BaseException) -> None:
        if not self.degraded:
            self.failovers += 1
            self.degraded_since = self._clock()
            log.warning("KV primary failed (%s); falling back to in-memory KV (per-process "
                        "counters until recovery)", type(exc).__name__)
        self.degraded = True
        self.last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
        self._retry_at = self._clock() + self.retry_s

    def _recovered(self) -> None:
        if self.degraded:
            self.recoveries += 1
            log.info("KV primary recovered")
        self.degraded = False
        self.degraded_since = None

    async def _call(self, name: str, *args, **kw):
        if self.degraded and self._clock() < self._retry_at:
            return await getattr(self.fallback, name)(*args, **kw)
        try:
            res = await getattr(self.primary, name)(*args, **kw)
        except Exception as exc:  # noqa: BLE001
            self._trip(exc)
            return await getattr(self.fallback, name)(*args, **kw)
        self._recovered()
        return res

    async def get(self, key: str) -> str | None:
        return await self._call("get", key)

    async def set(self, key: str, value: str, ttl_s: int | None = None) -> None:
        await self._call("set", key, value, ttl_s)

    async def set_nx(self, key: str, value: str, ttl_s: int | None = None) -> bool:
        return await self._call("set_nx", key, value, ttl_s)

    async def incr(self, key: str, amount: int = 1, ttl_s: int | None = None) -> int:
        return await self._call("incr", key, amount, ttl_s)

    async def delete(self, key: str) -> None:
        await self._call("delete", key)

    async def ping(self) -> bool:
        """True when the active backend answers. While degraded this still probes the primary
        (ignoring the retry window) so /ready reports recovery promptly."""
        try:
            ok = bool(await self.primary.ping())
        except Exception as exc:  # noqa: BLE001
            ok = False
            self.last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
        if ok:
            self._recovered()
            return True
        self._trip(RuntimeError("primary KV ping failed"))
        return bool(await self.fallback.ping())


class ReplicaState:
    """Health bookkeeping for the optional read replica."""

    def __init__(self, retry_s: float = 15.0, clock: Callable[[], float] = time.monotonic):
        self.retry_s = retry_s
        self._clock = clock
        self.degraded = False
        self.last_error: str | None = None
        self.fallbacks = 0
        self.replica_reads = 0
        self._retry_at = 0.0

    def usable(self) -> bool:
        return not self.degraded or self._clock() >= self._retry_at

    def ok(self) -> None:
        self.replica_reads += 1
        self.degraded = False

    def fail(self, exc: BaseException) -> None:
        if not self.degraded:
            log.warning("read replica failed (%s); reads fall back to primary",
                        type(exc).__name__)
        self.degraded = True
        self.fallbacks += 1
        self.last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
        self._retry_at = self._clock() + self.retry_s

    def status(self) -> dict[str, Any]:
        return {"configured": True, "degraded": self.degraded, "replica_reads": self.replica_reads,
                "fallbacks_to_primary": self.fallbacks, "last_error": self.last_error}


class ReadReplicaRepo:
    """Routes the named read-heavy methods to a replica repo, falling back to the primary repo
    on any replica error. Everything else (writes, read-your-writes lookups) hits the primary.
    Replica reads may lag the primary; they are used only for list/analytics queries."""

    def __init__(self, primary: Any, replica: Any, state: ReplicaState,
                 read_methods: frozenset[str]) -> None:
        self._primary = primary
        self._replica = replica
        self._state = state
        self._read = read_methods

    def __getattr__(self, name: str):
        if name not in self._read:
            return getattr(self._primary, name)
        primary_fn = getattr(self._primary, name)
        replica_fn = getattr(self._replica, name)

        async def call(*args, **kw):
            if self._state.usable():
                try:
                    res = await replica_fn(*args, **kw)
                    self._state.ok()
                    return res
                except Exception as exc:  # noqa: BLE001
                    self._state.fail(exc)
            return await primary_fn(*args, **kw)

        return call
