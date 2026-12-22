"""Simple (non-streaming) chat endpoints: POST /v1/gateway/chat and legacy POST /chat."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ..authz import require
from ..contracts.chat import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    LegacyChatRequest,
    SimpleChatResponse,
    SimpleUsage,
)
from ..contracts.identity import Identity
from ..deps import get_pipeline, require_ready
from .openai_compat import make_context

router = APIRouter(tags=["simple-chat"], dependencies=[Depends(require_ready)])


def to_simple(resp: ChatCompletionResponse) -> SimpleChatResponse:
    msg = resp.choices[0].message
    return SimpleChatResponse(
        id=resp.id, model=resp.model, provider=resp.gateway.provider,
        content=msg.content if isinstance(msg.content, str) else None,
        tool_calls=msg.tool_calls,
        usage=SimpleUsage(input_tokens=resp.usage.prompt_tokens,
                          output_tokens=resp.usage.completion_tokens,
                          total_tokens=resp.usage.total_tokens),
        finish_reason=resp.choices[0].finish_reason or "stop", cost_usd=resp.gateway.cost_usd,
        request_id=resp.gateway.request_id)


async def _run(request: Request, identity: Identity, body: ChatCompletionRequest, pipeline):
    body = body.model_copy(update={"stream": False})
    result = await pipeline.run(make_context(request, identity, body))
    return JSONResponse(to_simple(result.response).model_dump(mode="json"),
                        headers=result.headers)


@router.post("/v1/gateway/chat", response_model=SimpleChatResponse)
async def gateway_chat(
    body: ChatCompletionRequest, request: Request,
    identity: Annotated[Identity, Depends(require("chat:invoke"))],
    pipeline: Annotated[Any, Depends(get_pipeline)],
):
    return await _run(request, identity, body, pipeline)


@router.post("/chat", response_model=SimpleChatResponse)
async def legacy_chat(
    body: LegacyChatRequest, request: Request,
    identity: Annotated[Identity, Depends(require("chat:invoke"))],
    pipeline: Annotated[Any, Depends(get_pipeline)],
):
    req = ChatCompletionRequest(
        model=body.model, messages=[ChatMessage(role="user", content=body.message)],
        user=body.user_id)
    return await _run(request, identity, req, pipeline)
