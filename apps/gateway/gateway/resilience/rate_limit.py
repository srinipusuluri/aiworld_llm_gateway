"""Fixed-window rate limiter over KVStore."""
from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass

from gateway.storage.kv import KVStore


@dataclass
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    reset_s: int

    def headers(self) -> dict[str, str]:
        return {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(self.remaining),
            "X-RateLimit-Reset": str(self.reset_s),
        }


class RateLimiter:
    def __init__(self, kv: KVStore, clock: Callable[[], float] = time.time) -> None:
        self.kv = kv
        self.clock = clock

    async def hit(self, scope: str, ident: str, limit: int, window_s: int = 60) -> RateLimitResult:
        now = self.clock()
        window = int(now // window_s)
        reset_s = max(1, math.ceil((window + 1) * window_s - now))
        key = f"rl:{scope}:{ident}:{window_s}:{window}"
        count = await self.kv.incr(key, 1, ttl_s=window_s + 1)
        return RateLimitResult(
            allowed=count <= limit,
            limit=limit,
            remaining=max(0, limit - count),
            reset_s=reset_s,
        )
