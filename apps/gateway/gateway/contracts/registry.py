"""C5 registry contracts."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ModelCapabilities(BaseModel):
    text: bool = True
    vision: bool = False
    audio: bool = False
    tools: bool = False
    streaming: bool = True
    json_mode: bool = False
    embeddings: bool = False


class ModelConfig(BaseModel):
    alias: str
    provider: str
    model_id: str
    context_window: int
    max_output_tokens: int = 4096
    capabilities: ModelCapabilities = Field(default_factory=ModelCapabilities)
    enabled: bool = True
    input_cost_per_1k: float = 0.0
    output_cost_per_1k: float = 0.0
    fallbacks: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)  # "private", "external"
    description: str | None = None


class RouteAlias(BaseModel):
    alias: str
    targets: list[str]
    strategy: Literal["priority", "cheapest", "weighted", "canary", "latency",
                      "round_robin"] = "priority"
    # weighted: target alias -> non-negative weight (targets without a weight are fallbacks).
    weights: dict[str, float] | None = None
    # canary: percent (0..100) of traffic sent to targets[1]; targets[0] is the stable arm.
    canary_percent: float | None = None
    description: str | None = None


class TenantSettings(BaseModel):
    allow_external_providers: bool = True
    data_region: str | None = None


class Tenant(BaseModel):
    id: str
    name: str
    status: Literal["active", "suspended"] = "active"
    settings: TenantSettings = Field(default_factory=TenantSettings)
    created_at: datetime


class Application(BaseModel):
    id: str
    tenant_id: str
    name: str
    allowed_models: list[str] = Field(default_factory=lambda: ["*"])
    status: str = "active"
    # Platform-imposed allow-list: tenant admins may not change allowed_models when true.
    locked_models: bool = False
    created_at: datetime
