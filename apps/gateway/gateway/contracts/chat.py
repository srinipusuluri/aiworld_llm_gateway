"""C2 OpenAI-compatible chat contracts."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_MESSAGES = 2048
MAX_STOP = 4
MAX_TOOLS = 128
MAX_METADATA_KEYS = 16
MAX_CONTENT_CHARS = 1_000_000


class ToolFunction(BaseModel):
    name: str
    description: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)


class ToolDef(BaseModel):
    type: Literal["function"] = "function"
    function: ToolFunction


class ToolCall(BaseModel):
    id: str
    type: Literal["function"] = "function"
    function: dict[str, str]  # {name, arguments(json str)}


class ContentPart(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: Literal["text", "image_url", "input_audio"]
    text: str | None = Field(None, max_length=MAX_CONTENT_CHARS)
    image_url: dict[str, Any] | None = None


class ChatMessage(BaseModel):
    # "developer" (newer OpenAI role) is accepted and normalized to "system".
    role: Literal["system", "user", "assistant", "tool"]
    content: str | Annotated[list[ContentPart], Field(max_length=MAX_MESSAGES)] | None = None
    name: str | None = None
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None

    @field_validator("content")
    @classmethod
    def _content_size(cls, v):
        if isinstance(v, str) and len(v) > MAX_CONTENT_CHARS:
            raise ValueError(f"content must be at most {MAX_CONTENT_CHARS} characters")
        return v

    @field_validator("role", mode="before")
    @classmethod
    def _normalize_role(cls, v):
        return "system" if v == "developer" else v


class RagOptions(BaseModel):
    """`gateway.rag`: retrieve tenant documents and inject them as a delimited system context."""

    collection: str = Field(min_length=1, max_length=256)  # collection id or name
    top_k: int = Field(4, ge=1, le=20)
    mode: Literal["context", "cite"] = "context"
    retriever: Literal["bm25", "embedding"] = "bm25"


class RagSource(BaseModel):
    id: str  # document id
    title: str = ""
    score: float = 0.0
    ref: int | None = None  # the [n] marker used in the injected context block
    chunk: int | None = None  # chunk ordinal within the document


class GatewayOptions(BaseModel):
    cache: bool | None = None
    fallback: bool = True
    pii_mode: Literal["off", "redact", "redact_restore", "block"] | None = None
    prompt_template: str | None = None  # "name" or "name@3"
    variables: dict[str, str] = Field(default_factory=dict)
    tags: dict[str, str] = Field(default_factory=dict)
    rag: RagOptions | None = None
    # F5: caller-supplied agent-run id for run-level circuit breaking (also X-Gateway-Run-Id)
    run_id: str | None = Field(None, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    # UC53: JSON Schema the (non-stream) response must satisfy; wins over response_format and
    # the tenant policy schema. `max_repairs` re-asks the model; `on_validation_fail` picks the
    # outcome once repairs are exhausted.
    response_schema: dict[str, Any] | None = None
    max_repairs: int | None = Field(None, ge=0, le=5)
    on_validation_fail: Literal["error", "pass"] | None = None


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str
    messages: list[ChatMessage] = Field(min_length=1, max_length=MAX_MESSAGES)
    temperature: float | None = Field(None, ge=0, le=2)
    top_p: float | None = Field(None, gt=0, le=1)
    max_tokens: int | None = Field(None, gt=0)
    max_completion_tokens: int | None = Field(None, gt=0)
    stream: bool = False
    stream_options: dict[str, Any] | None = None
    tools: list[ToolDef] | None = Field(None, max_length=MAX_TOOLS)
    tool_choice: str | dict[str, Any] | None = None
    response_format: dict[str, Any] | None = None
    stop: str | Annotated[list[str], Field(max_length=MAX_STOP)] | None = None
    user: str | None = None
    metadata: dict[str, Any] | None = None
    gateway: GatewayOptions | None = None

    @field_validator("metadata")
    @classmethod
    def _metadata_size(cls, v):
        if v is not None and len(v) > MAX_METADATA_KEYS:
            raise ValueError(f"metadata may have at most {MAX_METADATA_KEYS} keys")
        return v


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class Choice(BaseModel):
    index: int = 0
    message: ChatMessage
    finish_reason: Literal["stop", "length", "tool_calls", "content_filter"] | None = "stop"


class GatewayMeta(BaseModel):
    request_id: str
    alias: str
    provider: str
    provider_model: str
    cost_usd: float = 0.0
    cache_hit: bool = False
    fallback_used: bool = False
    attempts: int = 1
    latency_ms: int = 0
    pii_redactions: dict[str, int] = Field(default_factory=dict)
    guardrail_flags: list[str] = Field(default_factory=list)
    rag_sources: list[RagSource] | None = None
    # UC53: {"outcome": "valid|repaired|failed_passed", "repairs": n, "errors": [...]}
    validation: dict[str, Any] | None = None


class ChatCompletionResponse(BaseModel):
    id: str  # "chatcmpl-gw-<ulid>"
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str  # alias
    choices: list[Choice]
    usage: Usage
    gateway: GatewayMeta


class SimpleUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


class SimpleChatResponse(BaseModel):
    id: str
    model: str
    provider: str
    content: str | None = None
    tool_calls: list[ToolCall] | None = None
    usage: SimpleUsage
    finish_reason: str
    cost_usd: float = 0.0
    request_id: str


class LegacyChatRequest(BaseModel):
    model: str = "gpt-4o"
    message: str
    user_id: str | None = None


class ToolCallDeltaFunction(BaseModel):
    name: str | None = None
    arguments: str | None = None


class ToolCallDelta(BaseModel):
    index: int
    id: str | None = None
    type: Literal["function"] | None = None
    function: ToolCallDeltaFunction = Field(default_factory=ToolCallDeltaFunction)


class ChoiceDelta(BaseModel):
    role: Literal["assistant"] | None = None
    content: str | None = None
    tool_calls: list[ToolCallDelta] | None = None


class ChunkChoice(BaseModel):
    index: int = 0
    delta: ChoiceDelta = Field(default_factory=ChoiceDelta)
    finish_reason: Literal["stop", "length", "tool_calls", "content_filter"] | None = None


class ChatCompletionChunk(BaseModel):
    """SSE chunk. The final chunk carries `usage` and `gateway` (then `data: [DONE]`)."""

    id: str
    object: Literal["chat.completion.chunk"] = "chat.completion.chunk"
    created: int
    model: str
    choices: list[ChunkChoice] = Field(default_factory=list)
    usage: Usage | None = None
    gateway: GatewayMeta | None = None
