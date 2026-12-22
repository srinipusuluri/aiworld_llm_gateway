"""Seed governance demo models: region-tagged mock models (UC60). Idempotent, non-destructive."""
from __future__ import annotations

from ..config import Settings
from ..contracts.registry import ModelCapabilities, ModelConfig, RouteAlias


def region_models() -> list[ModelConfig]:
    caps = ModelCapabilities(text=True, tools=True, streaming=True, json_mode=True)
    return [
        ModelConfig(alias=f"mock-{r}", provider="mock", model_id=f"mock-{r}", context_window=128000,
                    capabilities=caps, tags=["private", f"region:{reg}"],
                    description=f"Mock model pinned to region {reg} (residency demos)")
        for r, reg in (("eu", "eu-west-1"), ("us", "us-east-1"))
    ]


async def seed_governance(store, settings: Settings) -> dict[str, int]:
    created = {"models": 0, "routes": 0}
    for m in region_models():
        if await store.models.get(m.alias) is None:
            await store.models.upsert(m)
            created["models"] += 1
    if await store.routes.get("regional") is None:
        await store.routes.upsert(RouteAlias(
            alias="regional", targets=["mock-us", "mock-eu"], strategy="priority",
            description="US-first with an EU fallback; tenant allowed_regions prunes targets"))
        created["routes"] += 1
    return created
