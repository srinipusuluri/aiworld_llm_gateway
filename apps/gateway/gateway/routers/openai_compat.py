"""POST /v1/chat/completions and GET /v1/models (OpenAI-compatible data plane)."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..authz import require
from ..contracts.chat import ChatCompletionRequest
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..core.context import RequestContext
from ..core.ids import request_id as new_request_id
from ..deps import get_engine, get_pipeline, get_registry, get_router, require_ready

router = APIRouter(tags=["openai"], dependencies=[Depends(require_ready)])

SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no",
               "Connection": "keep-alive"}


def make_context(request: Request, identity: Identity, body: ChatCompletionRequest
                 ) -> RequestContext:
    rid = getattr(request.state, "request_id", None) or new_request_id()
    from ..limits import apply_run_header
    apply_run_header(body, request.headers.get("X-Gateway-Run-Id"))
    return RequestContext(request_id=rid, identity=identity, request=body)


@router.post("/v1/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest, request: Request,
    identity: Annotated[Identity, Depends(require("chat:invoke"))],
    pipeline: Annotated[Any, Depends(get_pipeline)],
):
    ctx = make_context(request, identity, body)
    if body.stream:
        result = await pipeline.run_stream(ctx)  # pre-flight errors raise as JSON envelopes
        return StreamingResponse(result.chunks, media_type="text/event-stream",
                                 headers={**SSE_HEADERS, **result.headers})
    result = await pipeline.run(ctx)
    return JSONResponse(result.response.model_dump(mode="json"), headers=result.headers)


def _entry(alias: str, provider: str, caps: dict[str, Any], ctx_window: int, kind: str,
           description: str | None) -> dict[str, Any]:
    return {"id": alias, "object": "model", "created": 0, "owned_by": provider,
            "gateway": {"capabilities": caps, "context_window": ctx_window, "kind": kind,
                        "description": description}}


@router.get("/v1/models")
async def list_models(
    identity: Annotated[Identity, Depends(require("models:read"))],
    registry: Annotated[Any, Depends(get_registry)],
    gw_router: Annotated[Any, Depends(get_router)],
    engine: Annotated[Any, Depends(get_engine)],
):
    data: list[dict[str, Any]] = []
    for m in sorted(await registry.list_models(), key=lambda x: x.alias):
        if not m.enabled:
            continue
        cands, eff = await engine.filter_candidates(identity, m.alias, [m])
        if cands and eff.allowed:
            data.append(_entry(m.alias, m.provider, m.capabilities.model_dump(), m.context_window,
                               "model", m.description))
    for r in sorted(await registry.list_routes(), key=lambda x: x.alias):
        try:
            resolved = await gw_router.resolve(r.alias)
        except GatewayError:
            continue
        cands, eff = await engine.filter_candidates(identity, r.alias, resolved)
        if not cands or not eff.allowed:
            continue
        caps = {k: all(getattr(c.capabilities, k) for c in cands)
                for k in cands[0].capabilities.model_dump()}
        data.append(_entry(r.alias, "gateway", caps, min(c.context_window for c in cands),
                           "route", r.description))
    return {"object": "list", "data": data}
