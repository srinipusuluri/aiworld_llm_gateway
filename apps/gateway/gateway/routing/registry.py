"""TTL-cached async view over the store's models and routes."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

from ..contracts.registry import ModelConfig, RouteAlias


class ModelRegistry:
    def __init__(
        self, store: Any, ttl_s: float = 30, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.store = store
        self.ttl_s = ttl_s
        self._clock = clock
        self._models: dict[str, ModelConfig] = {}
        self._routes: dict[str, RouteAlias] = {}
        self._loaded_at: float | None = None
        self._lock = asyncio.Lock()

    def invalidate(self) -> None:
        self._loaded_at = None

    def _fresh(self) -> bool:
        return self._loaded_at is not None and (self._clock() - self._loaded_at) < self.ttl_s

    async def _ensure(self) -> None:
        if self._fresh():
            return
        async with self._lock:
            if self._fresh():
                return
            models = await self.store.models.list()
            routes = await self.store.routes.list()
            self._models = {m.alias: m for m in models}
            self._routes = {r.alias: r for r in routes}
            self._loaded_at = self._clock()

    async def get_model(self, alias: str) -> ModelConfig | None:
        await self._ensure()
        return self._models.get(alias)

    async def get_route(self, alias: str) -> RouteAlias | None:
        await self._ensure()
        return self._routes.get(alias)

    async def list_models(self) -> list[ModelConfig]:
        await self._ensure()
        return list(self._models.values())

    async def list_routes(self) -> list[RouteAlias]:
        await self._ensure()
        return list(self._routes.values())
