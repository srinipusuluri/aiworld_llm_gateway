"""Seed extras: Bedrock-backed models, a second mock variant and routing-strategy demo routes.

Idempotent and non-destructive (existing, operator-edited rows are never overwritten).
"""
from __future__ import annotations

from ..config import Settings
from ..contracts.registry import ModelCapabilities, ModelConfig, RouteAlias


def _bedrock_enabled(settings: Settings) -> bool:
    return bool(settings.aws_access_key_id and settings.aws_secret_access_key)


def extra_models(settings: Settings) -> list[ModelConfig]:
    enabled = _bedrock_enabled(settings)
    caps = ModelCapabilities(text=True, vision=False, tools=True, streaming=True, json_mode=False)
    return [
        ModelConfig(
            alias="bedrock-claude", provider="bedrock",
            # EDITABLE PLACEHOLDER: use a model id (or inference profile id) enabled in YOUR
            # AWS account/region (Bedrock console > Model access), via PUT /admin/models.
            model_id="anthropic.claude-3-5-haiku-20241022-v1:0",
            context_window=200000, max_output_tokens=4096, capabilities=caps, enabled=enabled,
            input_cost_per_1k=0.0008, output_cost_per_1k=0.004, tags=["external"],
            description="AWS Bedrock Claude (placeholder model id: edit to one enabled in your "
                        "account; disabled until AWS credentials are set)"),
        ModelConfig(
            alias="bedrock-llama", provider="bedrock",
            # EDITABLE PLACEHOLDER (see above).
            model_id="meta.llama3-1-70b-instruct-v1:0",
            context_window=128000, max_output_tokens=2048, capabilities=caps, enabled=enabled,
            input_cost_per_1k=0.00099, output_cost_per_1k=0.00099, tags=["external"],
            description="AWS Bedrock Llama (placeholder model id: edit to one enabled in your "
                        "account; disabled until AWS credentials are set)"),
        ModelConfig(
            alias="mock-echo-b", provider="mock", model_id="mock-echo-b", context_window=128000,
            capabilities=ModelCapabilities(text=True, tools=True, streaming=True, json_mode=True),
            input_cost_per_1k=0.0002, output_cost_per_1k=0.0004, tags=["private"],
            description="Mock variant B: priced and ~40ms slower than mock-echo (A/B demos)"),
    ]


EXTRA_ROUTES = [
    RouteAlias(alias="ab-test", strategy="weighted", targets=["mock-echo", "mock-echo-b"],
               weights={"mock-echo": 70, "mock-echo-b": 30},
               description="A/B test: 70% mock-echo, 30% mock-echo-b (deterministic per request)"),
    RouteAlias(alias="canary-release", strategy="canary", targets=["mock-echo", "mock-echo-b"],
               canary_percent=10.0,
               description="Canary: 10% of users (sticky by tenant+user) on mock-echo-b"),
    RouteAlias(alias="fastest", strategy="latency", targets=["mock-echo", "mock-echo-b"],
               description="Prefers the target with the lowest recent latency (EWMA)"),
]


async def seed_extras(store, settings: Settings) -> dict[str, int]:
    created = {"models": 0, "routes": 0}
    for m in extra_models(settings):
        if await store.models.get(m.alias) is None:
            await store.models.upsert(m)
            created["models"] += 1
    for r in EXTRA_ROUTES:
        if await store.routes.get(r.alias) is None:
            await store.routes.upsert(r)
            created["routes"] += 1
    return created
