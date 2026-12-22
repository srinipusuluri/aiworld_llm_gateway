"""Request context (C7 core)."""
from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..contracts.admin import AttemptLog, SpanLog
from ..contracts.chat import ChatCompletionRequest, Usage
from ..contracts.identity import Identity
from ..contracts.policy import EffectivePolicy, GuardrailPolicy, RetryPolicy

# Span/Attempt are the same shapes as the admin log records.
Span = SpanLog
Attempt = AttemptLog


class RequestContext(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    request_id: str
    identity: Identity | None = None
    request: ChatCompletionRequest | None = None
    started: float = Field(default_factory=time.monotonic)
    # Absolute time.monotonic() timestamp by which the request must finish (None = no limit).
    deadline: float | None = None
    policy: EffectivePolicy | None = None
    guardrail: GuardrailPolicy | None = None
    pii_counts: dict[str, int] = Field(default_factory=dict)
    pii_mapping: dict[str, str] = Field(default_factory=dict)
    # highest input placeholder number per type (any pii mode): output placeholders continue it
    pii_seed: dict[str, int] = Field(default_factory=dict)
    flags: list[str] = Field(default_factory=list)
    attempts: list[Attempt] = Field(default_factory=list)
    spans: list[Span] = Field(default_factory=list)
    cache_hit: bool = False
    model: str | None = None  # resolved ModelConfig alias that served the request
    provider: str | None = None
    fallback_used: bool = False
    stream: bool = False
    limit_headers: dict[str, str] = Field(default_factory=dict)  # F5 X-Limit-* headers
    max_provider_attempts: int | None = None  # F5 retry budget (router: stop when reached)
    retry: RetryPolicy | None = None  # UC54: same-provider retry policy (None = no retry)
    validation: dict[str, Any] | None = None  # UC53 outcome (also in gateway meta + a span)
    rate_limit: dict[str, Any] | None = None  # {limit, remaining, reset_s} for headers
    cost_usd: float = 0.0
    usage: Usage | None = None

    def remaining_s(self) -> float | None:
        """Seconds left before `deadline` (may be negative); None when no deadline."""
        return None if self.deadline is None else self.deadline - time.monotonic()

    @contextmanager
    def span(self, name: str, **attrs: Any) -> Iterator[Span]:
        t0 = time.monotonic()
        sp = Span(name=name, start_ms=(t0 - self.started) * 1000, duration_ms=0.0,
                  attrs=dict(attrs))
        self.spans.append(sp)
        try:
            yield sp
        finally:
            sp.duration_ms = (time.monotonic() - t0) * 1000
