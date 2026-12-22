"""C6/C8 admin shapes and storage records."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, Field

from .identity import Identity
from .registry import ModelConfig

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    next_cursor: str | None = None


class ApiKeyOut(BaseModel):
    id: str
    name: str
    tenant_id: str
    application_id: str | None = None
    key_prefix: str
    roles: list[str] = Field(default_factory=list)
    status: Literal["active", "revoked", "expired"] = "active"
    created_at: datetime
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None


class ApiKeyCreated(BaseModel):
    key: ApiKeyOut
    secret: str  # shown once


class ApiKeyCreate(BaseModel):
    name: str
    application_id: str
    tenant_id: str | None = None
    roles: list[str] = Field(default_factory=lambda: ["app"])
    expires_in_days: int | None = None


class ApiKeyRecord(ApiKeyOut):
    """Storage record: ApiKeyOut + hash. Never serialize to clients."""

    key_hash: str
    created_by: str | None = None

    def to_out(self) -> ApiKeyOut:
        """Client-safe view (drops key_hash / created_by)."""
        return ApiKeyOut(**{k: getattr(self, k) for k in ApiKeyOut.model_fields})


class RequestLog(BaseModel):
    request_id: str  # always server-generated
    client_request_id: str | None = None  # caller-supplied X-Request-ID (not unique)
    created_at: datetime
    tenant_id: str
    application_id: str | None = None
    api_key_id: str | None = None
    user_id: str | None = None
    model_alias: str
    provider: str | None = None
    provider_model: str | None = None
    status: Literal["success", "error", "blocked"]
    http_status: int
    error_code: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    cache_hit: bool = False
    fallback_used: bool = False
    stream: bool = False


class AttemptLog(BaseModel):
    provider: str
    model_id: str
    alias: str
    status: str
    error_code: str | None = None
    latency_ms: int = 0
    arm: str | None = None  # routing strategy arm, e.g. "canary" | "stable" | "weighted:<alias>"
    retry: int = 0  # UC54: 0 = first call to this provider, n = n-th same-provider retry
    backoff_ms: int | None = None  # UC54: wait applied before the NEXT retry (failed attempts)


class SpanLog(BaseModel):
    name: str
    start_ms: float
    duration_ms: float
    attrs: dict[str, Any] = Field(default_factory=dict)


class RequestLogDetail(RequestLog):
    attempts: list[AttemptLog] = Field(default_factory=list)
    spans: list[SpanLog] = Field(default_factory=list)
    pii_counts: dict[str, int] = Field(default_factory=dict)
    guardrail_flags: list[str] = Field(default_factory=list)
    prompt_preview: str | None = None
    response_preview: str | None = None


# Storage record alias (repo insert/get type)
RequestLogRecord = RequestLogDetail


class LogFilters(BaseModel):
    model: str | None = None
    provider: str | None = None
    status: str | None = None
    from_: datetime | None = Field(None, alias="from")
    to: datetime | None = None

    model_config = {"populate_by_name": True}


class UsageTotals(BaseModel):
    requests: int = 0
    errors: int = 0
    blocked: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cache_hits: int = 0
    avg_latency_ms: float = 0.0
    p95_latency_ms: float = 0.0


class UsageSeriesPoint(BaseModel):
    key: str
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    errors: int = 0
    avg_latency_ms: float = 0.0


class UsageSummary(BaseModel):
    from_: datetime = Field(alias="from")
    to: datetime
    group_by: Literal["day", "model", "application", "provider", "api_key"]
    totals: UsageTotals
    series: list[UsageSeriesPoint]

    model_config = {"populate_by_name": True}


class AuditEvent(BaseModel):
    id: str
    ts: datetime
    actor: str
    tenant_id: str | None = None
    action: str
    resource: str
    decision: Literal["allow", "deny"]
    reason: str = ""
    request_id: str | None = None


class PromptTemplate(BaseModel):
    id: str
    tenant_id: str
    name: str
    version: int
    template: str
    variables: list[str] = Field(default_factory=list)
    created_at: datetime


class ModelConfigOut(ModelConfig):
    provider_configured: bool = False
    circuit_state: Literal["closed", "open", "half_open"] = "closed"


class ProviderCircuit(BaseModel):
    state: Literal["closed", "open", "half_open"] = "closed"
    failures: int = 0
    open_until: float | None = None


class ProviderStatus(BaseModel):
    name: str
    configured: bool
    enabled: bool = True
    base_url: str | None = None
    circuit: ProviderCircuit = Field(default_factory=ProviderCircuit)


class GuardrailTestRequest(BaseModel):
    text: str
    tenant_id: str | None = None


class GuardrailTestResult(BaseModel):
    redacted_text: str
    findings: list[dict[str, Any]] = Field(default_factory=list)
    verdict: dict[str, Any] = Field(default_factory=dict)


class TokenRequest(BaseModel):
    username: str = Field(max_length=256)
    password: str = Field(max_length=1024)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    identity: Identity


class ModelListEntryMeta(BaseModel):
    capabilities: dict[str, bool] = Field(default_factory=dict)
    context_window: int = 0
    kind: Literal["model", "route"] = "model"


class ModelListEntry(BaseModel):
    id: str  # alias
    object: Literal["model"] = "model"
    owned_by: str
    gateway: ModelListEntryMeta = Field(default_factory=ModelListEntryMeta)


class ModelList(BaseModel):
    object: Literal["list"] = "list"
    data: list[ModelListEntry] = Field(default_factory=list)
