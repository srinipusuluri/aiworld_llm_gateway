"""C4 provider adapter contracts."""
from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Literal, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, Field

from .chat import ChatMessage, ToolCall, ToolDef
from .errors import GatewayError

FinishReason = Literal["stop", "length", "tool_calls", "content_filter"]


class ProviderRequest(BaseModel):
    model_id: str
    messages: list[ChatMessage]
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    tools: list[ToolDef] | None = None
    tool_choice: str | dict[str, Any] | None = None
    response_format: dict[str, Any] | None = None
    stop: list[str] | None = None
    timeout_s: float = 25.0


class ProviderUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


class ProviderResponse(BaseModel):
    content: str | None = None
    tool_calls: list[ToolCall] | None = None
    usage: ProviderUsage = Field(default_factory=ProviderUsage)
    finish_reason: FinishReason = "stop"
    raw_model: str = ""


class ProviderStreamEvent(BaseModel):
    delta: str | None = None
    tool_call_deltas: list[dict[str, Any]] | None = None
    finish_reason: FinishReason | None = None
    usage: ProviderUsage | None = None


class ProviderError(Exception):
    def __init__(
        self,
        provider: str,
        *,
        message: str = "",
        status_code: int | None = None,
        retryable: bool = False,
        code: str = "provider_error",
    ) -> None:
        self.provider = provider
        self.status_code = status_code
        self.retryable = retryable
        self.code = code
        self.retry_after_s: float | None = None  # upstream Retry-After hint (UC54)
        super().__init__(message or f"{provider}: {code}")


class ProviderTimeout(ProviderError):
    def __init__(self, provider: str, message: str = "", status_code: int | None = None) -> None:
        super().__init__(provider, message=message, status_code=status_code, retryable=True,
                         code="upstream_timeout")


class ProviderRateLimited(ProviderError):
    def __init__(self, provider: str, message: str = "", status_code: int | None = 429) -> None:
        super().__init__(provider, message=message, status_code=status_code, retryable=True,
                         code="rate_limited")


class ProviderUnavailable(ProviderError):
    def __init__(self, provider: str, message: str = "", status_code: int | None = 503) -> None:
        super().__init__(provider, message=message, status_code=status_code, retryable=True,
                         code="provider_unavailable")


class ProviderBadRequest(ProviderError):
    def __init__(self, provider: str, message: str = "", status_code: int | None = 400) -> None:
        super().__init__(provider, message=message, status_code=status_code, retryable=False,
                         code="bad_request")


class ProviderNotConfigured(ProviderError):
    def __init__(self, provider: str, message: str = "") -> None:
        super().__init__(provider, message=message, retryable=False, code="not_configured")


class ProviderAuthError(ProviderError):
    """Upstream rejected our credentials (HTTP 401/403). Not retried against the same
    provider, but the router skips to the next candidate and records a breaker failure."""

    def __init__(self, provider: str, message: str = "", status_code: int | None = 401) -> None:
        super().__init__(provider, message=message, status_code=status_code, retryable=False,
                         code="provider_auth_error")


def to_gateway_error(e: ProviderError) -> GatewayError:
    """Map a provider failure to a client-safe GatewayError (never leaks upstream bodies)."""
    if isinstance(e, ProviderTimeout):
        return GatewayError("upstream_timeout", "The upstream provider timed out")
    if isinstance(e, ProviderNotConfigured):
        return GatewayError("all_providers_unavailable", "No provider is available")
    if isinstance(e, ProviderRateLimited | ProviderUnavailable):
        return GatewayError("provider_error", "The upstream provider is unavailable")
    if isinstance(e, ProviderBadRequest):
        return GatewayError("provider_error", "The upstream provider rejected the request")
    return GatewayError("provider_error", "Upstream provider error")


@runtime_checkable
class ProviderAdapter(Protocol):
    name: str

    def is_configured(self) -> bool: ...

    async def chat(self, req: ProviderRequest) -> ProviderResponse: ...

    def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderStreamEvent]: ...


class ProviderFactory(Protocol):
    """Constructed as ProviderFactory(settings, http: httpx.AsyncClient) by WP3."""

    def __init__(self, settings: Any, http: httpx.AsyncClient) -> None: ...

    def get(self, name: str) -> ProviderAdapter:  # raises ProviderNotConfigured
        ...

    def status(self) -> list[tuple[str, bool]]: ...
