"""Seed embedding models (idempotent; never overwrites operator edits)."""
from __future__ import annotations

from ..contracts.registry import ModelCapabilities, ModelConfig

EMBEDDING_MODELS = [
    ModelConfig(
        alias="embed-small", provider="openai", model_id="text-embedding-3-small",
        context_window=8191, max_output_tokens=1,
        capabilities=ModelCapabilities(text=False, tools=False, streaming=False,
                                       json_mode=False, embeddings=True),
        input_cost_per_1k=0.00002, tags=["external"], fallbacks=["embed-mock"],
        description="OpenAI text-embedding-3-small (falls back to the mock embedder)"),
    ModelConfig(
        alias="embed-mock", provider="mock", model_id="mock-embed",
        context_window=8191, max_output_tokens=1,
        capabilities=ModelCapabilities(text=False, tools=False, streaming=False,
                                       json_mode=False, embeddings=True),
        tags=["private"],
        description="Mock embedder: deterministic hashed bag-of-words, 256 dims, L2-normalised"),
]


async def seed_embeddings(store, settings) -> dict[str, int]:
    n = 0
    for m in EMBEDDING_MODELS:
        if await store.models.get(m.alias) is None:
            await store.models.upsert(m)
            n += 1
    return {"embedding_models": n}
