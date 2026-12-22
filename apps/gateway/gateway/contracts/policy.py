"""C5 policy contracts."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

PiiMode = Literal["off", "redact", "redact_restore", "block"]
_PII_RANK = {"off": 0, "redact": 1, "redact_restore": 1, "block": 2}


def pii_mode_looser(candidate: str, floor: str) -> bool:
    """True when `candidate` protects less than `floor`."""
    return _PII_RANK[candidate] < _PII_RANK[floor]


class ModelPolicy(BaseModel):
    id: str
    tenant_id: str
    application_id: str | None = None
    model_alias: str = "*"
    allowed: bool = True
    max_tokens: int | None = None
    daily_token_budget: int | None = None
    daily_cost_budget_usd: float | None = None
    rpm_limit: int | None = None
    # Platform-imposed: tenant admins may not modify or delete a locked policy.
    locked: bool = False


class ScopedBudget(BaseModel):
    """One budget row checked against its OWN counter (scope 'tenant' | 'app' | 'alias')."""

    scope: Literal["tenant", "app", "alias"]
    key: str  # counter identity (see billing.budgets.budget_ident)
    daily_token_budget: int | None = None
    daily_cost_budget_usd: float | None = None


class EffectivePolicy(BaseModel):
    allowed: bool = True
    max_tokens: int | None = None
    daily_token_budget: int | None = None
    daily_cost_budget_usd: float | None = None
    scoped_budgets: list[ScopedBudget] = Field(default_factory=list)
    rpm_limit: int = 60
    reasons: list[str] = Field(default_factory=list)


MODERATION_CATEGORIES = ("self_harm", "violence", "hate", "sexual", "illegal_activity",
                         "credential_theft")


class ModerationPolicy(BaseModel):
    """Per-tenant content moderation. Off by default.

    block_categories -> request/response rejected (400 content_policy_violation).
    flag_categories  -> verdict flag `moderation:<cat>` only. When empty, every category not
    in block_categories is flagged.
    """

    enabled: bool = False
    block_categories: list[str] = Field(default_factory=list)
    flag_categories: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _known_categories(self) -> ModerationPolicy:
        for c in (*self.block_categories, *self.flag_categories):
            if c not in MODERATION_CATEGORIES:
                raise ValueError(f"unknown moderation category '{c}'")
        return self


class ResponseValidationPolicy(BaseModel):
    """UC53: policy-level JSON Schema validation of model output (non-stream only).

    `json_schema` None with enabled=True only requires the output to be valid JSON. A request's
    own schema (`gateway.response_schema` / `response_format` json_schema) wins over this one.
    """

    enabled: bool = False
    json_schema: dict | None = None
    max_repairs: int = Field(1, ge=0, le=5)  # re-asks of the model after a failed validation
    on_fail: Literal["error", "pass"] = "error"


class RetryPolicy(BaseModel):
    """UC54: same-provider retry with exponential backoff before falling back.

    `max_attempts` is the TOTAL number of calls per provider (1 = no retry, the default).
    """

    max_attempts: int = Field(1, ge=1, le=6)
    base_ms: int = Field(200, ge=1, le=60_000)
    max_ms: int = Field(5000, ge=1, le=60_000)
    jitter: bool = True
    retry_after_cap_s: float = Field(30.0, ge=0, le=300)  # longer Retry-After -> fall back


class GuardrailPolicy(BaseModel):
    tenant_id: str
    pii_mode: Literal["off", "redact", "redact_restore", "block"] = "redact"
    pii_types: list[str] = Field(default_factory=list)  # empty = all
    blocked_terms: list[str] = Field(default_factory=list)
    injection_detection: bool = True
    max_input_chars: int = 100000
    output_pii_redaction: bool = True
    # Platform-set floor ('off' = no floor). The effective pii_mode is never looser.
    min_pii_mode: PiiMode = "off"
    moderation: ModerationPolicy = Field(default_factory=ModerationPolicy)
    response_validation: ResponseValidationPolicy = Field(
        default_factory=ResponseValidationPolicy)
    retry: RetryPolicy = Field(default_factory=RetryPolicy)

    @model_validator(mode="after")
    def _enforce_floor(self) -> GuardrailPolicy:
        if pii_mode_looser(self.pii_mode, self.min_pii_mode):
            self.pii_mode = self.min_pii_mode
        return self
