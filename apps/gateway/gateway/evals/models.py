"""Pydantic shapes shared by the evals store, runner and router."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_ITEMS = 1000
MAX_TARGETS = 4
MAX_SCORERS = 12
MAX_OUTPUT_CHARS = 4000
MAX_COMMENT_CHARS = 1000

SCORER_TYPES = (
    "exact_match", "contains", "not_contains", "regex", "json_valid", "json_schema",
    "numeric_tolerance", "semantic_similarity", "length_limits", "latency_ms", "cost",
    "llm_judge", "pii_leak", "injection_resistance", "refusal_expected",
    "refusal_not_expected", "toxicity")


def now() -> datetime:
    return datetime.now(UTC)


class DatasetItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str | None = Field(None, max_length=128)
    # str prompt, or {"prompt": str} / {"messages": [...]} plus optional "variables".
    input: str | dict[str, Any]
    expected: str | int | float | dict[str, Any] | list[Any] | None = None
    tags: list[str] = Field(default_factory=list, max_length=20)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("input")
    @classmethod
    def _input_shape(cls, v):
        if isinstance(v, str):
            if not v.strip():
                raise ValueError("input must not be empty")
            return v
        if not (isinstance(v.get("prompt"), str) or isinstance(v.get("messages"), list)):
            raise ValueError("input object needs 'prompt' (string) or 'messages' (list)")
        return v


class Dataset(BaseModel):
    id: str
    tenant_id: str
    name: str
    description: str | None = None
    version: int = 1
    item_count: int = 0
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)


class DatasetFull(Dataset):
    items: list[DatasetItem] = Field(default_factory=list)


class Target(BaseModel):
    model_config = ConfigDict(extra="ignore")
    label: str | None = Field(None, max_length=128)
    model: str = Field(min_length=1, max_length=128)  # model alias or route alias
    prompt_template: str | None = Field(None, max_length=160)  # "name" or "name@3"
    params: dict[str, Any] = Field(default_factory=dict)  # temperature, max_tokens, top_p
    gateway: dict[str, Any] = Field(default_factory=dict)  # cache, fallback, pii_mode

    @field_validator("params")
    @classmethod
    def _params(cls, v):
        allowed = {"temperature", "max_tokens", "top_p", "max_completion_tokens"}
        bad = set(v) - allowed
        if bad:
            raise ValueError(f"unsupported params: {sorted(bad)}")
        return v

    @field_validator("gateway")
    @classmethod
    def _gw(cls, v):
        allowed = {"cache", "fallback", "pii_mode"}
        bad = set(v) - allowed
        if bad:
            raise ValueError(f"unsupported gateway options: {sorted(bad)}")
        return v

    def display(self) -> str:
        return self.label or (self.model + (f"+{self.prompt_template}"
                                            if self.prompt_template else ""))


class ScorerConfig(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: Literal[SCORER_TYPES]  # type: ignore[valid-type]
    name: str | None = Field(None, max_length=64)
    # Per-type params (value, values, pattern, schema, tolerance, threshold, rubric,
    # judge_model, min_chars, max_chars, max_ms, max_usd, canary ...) live as extras.


class EvalSpec(BaseModel):
    """What to run: dataset (or inline items) x targets x scorers."""
    model_config = ConfigDict(extra="ignore")
    dataset_id: str | None = None
    items: list[DatasetItem] | None = Field(None, max_length=MAX_ITEMS)
    targets: list[Target] = Field(min_length=1, max_length=MAX_TARGETS)
    scorers: list[ScorerConfig] = Field(min_length=1, max_length=MAX_SCORERS)


class EvalDef(BaseModel):
    id: str
    tenant_id: str
    name: str
    description: str | None = None
    dataset_id: str
    targets: list[Target]
    scorers: list[ScorerConfig]
    created_by: str | None = None
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)


class ScorerResult(BaseModel):
    name: str
    type: str
    score: float  # 0..1
    passed: bool
    details: dict[str, Any] = Field(default_factory=dict)


class Run(BaseModel):
    id: str
    tenant_id: str
    eval_id: str | None = None
    name: str | None = None
    status: Literal["pending", "running", "completed", "failed"] = "pending"
    dataset_id: str | None = None
    dataset_version: int | None = None
    targets: list[Target]
    scorers: list[ScorerConfig]
    concurrency: int = 4
    item_count: int = 0
    total_units: int = 0
    done_units: int = 0
    aggregates: dict[str, Any] = Field(default_factory=dict)
    created_by: str | None = None
    created_at: datetime = Field(default_factory=now)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class Result(BaseModel):
    id: str
    tenant_id: str
    run_id: str
    item_id: str
    target_idx: int
    target_label: str
    status: Literal["claimed", "ok", "error"] = "claimed"
    output: str | None = None
    error_code: str | None = None
    scores: list[ScorerResult] = Field(default_factory=list)
    passed: bool = False
    score: float = 0.0
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    provider: str | None = None
    fallback_used: bool = False
    flags: list[str] = Field(default_factory=list)
    request_id: str | None = None
    created_at: datetime = Field(default_factory=now)


class Feedback(BaseModel):
    id: str
    tenant_id: str
    request_id: str
    application_id: str | None = None
    api_key_id: str | None = None
    rating: int | None = None
    score: float | None = None
    value: float  # normalised 0..1
    labels: list[str] = Field(default_factory=list)
    comment: str | None = None
    created_at: datetime = Field(default_factory=now)


class OnlineScore(BaseModel):
    request_id: str
    tenant_id: str
    request_created_at: datetime
    scored_at: datetime = Field(default_factory=now)
    model_alias: str = ""
    provider: str | None = None
    application_id: str | None = None
    status: str = "success"
    latency_ms: int = 0
    cost_usd: float = 0.0
    fallback_used: bool = False
    cache_hit: bool = False
    score: float = 1.0
    categories: list[str] = Field(default_factory=list)
    checks: dict[str, float] = Field(default_factory=dict)


class EvalCapturePolicy(BaseModel):
    """Per-tenant opt-in for sampled TEXT capture (redacted prompt/response previews)."""
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    sample_rate: float = Field(0.05, ge=0.0, le=1.0)
    max_chars: int = Field(1000, ge=50, le=4000)
    retention_days: int = Field(30, ge=1, le=365)


class Sample(BaseModel):
    id: str
    tenant_id: str
    request_id: str | None = None
    source: str = "manual"
    model_alias: str | None = None
    prompt_preview: str
    response_preview: str
    created_at: datetime = Field(default_factory=now)
    judge_score: float | None = None
    judge_rationale: str | None = None
    judge_model: str | None = None
    judged_at: datetime | None = None
