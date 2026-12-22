"""Seed Azure OpenAI model aliases (UC57). model_id is the Azure *deployment name*.
Idempotent; never overwrites operator edits. Falls back to the mock models when Azure is not
configured, so the demo stays runnable offline."""
from __future__ import annotations

from ..contracts.registry import ModelCapabilities, ModelConfig

AZURE_MODELS = [
    ModelConfig(
        alias="azure-gpt-4o", provider="azure_openai", model_id="gpt-4o",
        context_window=128000, max_output_tokens=4096,
        capabilities=ModelCapabilities(tools=True, json_mode=True, vision=True),
        input_cost_per_1k=0.0025, output_cost_per_1k=0.01, tags=["external", "azure"],
        fallbacks=["mock-echo"],
        description="Azure OpenAI deployment 'gpt-4o' (platform key or tenant BYOK key)"),
    ModelConfig(
        alias="azure-embed", provider="azure_openai", model_id="text-embedding-3-small",
        context_window=8191, max_output_tokens=1,
        capabilities=ModelCapabilities(text=False, tools=False, streaming=False,
                                       json_mode=False, embeddings=True),
        input_cost_per_1k=0.00002, tags=["external", "azure"], fallbacks=["embed-mock"],
        description="Azure OpenAI embeddings deployment 'text-embedding-3-small'"),
]


async def seed_byok(store, settings) -> dict[str, int]:
    n = 0
    for m in AZURE_MODELS:
        if await store.models.get(m.alias) is None:
            await store.models.upsert(m)
            n += 1
    return {"azure_models": n}
