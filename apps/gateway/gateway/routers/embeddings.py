"""POST /v1/embeddings (OpenAI-compatible)."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ..authz import require
from ..contracts.identity import Identity
from ..core.ids import request_id as new_request_id
from ..deps import require_ready
from ..providers.embeddings import EmbeddingService, encode_base64, validate_inputs

router = APIRouter(tags=["openai"], dependencies=[Depends(require_ready)])


class EmbeddingsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str
    input: str | list[str]
    encoding_format: str = "float"
    dimensions: int | None = None
    user: str | None = None


@router.post("/v1/embeddings")
async def create_embeddings(
    body: EmbeddingsRequest, request: Request,
    identity: Annotated[Identity, Depends(require("chat:invoke"))],
):
    from ..contracts.errors import GatewayError

    if body.encoding_format not in ("float", "base64"):
        raise GatewayError("invalid_request", "encoding_format must be 'float' or 'base64'")
    texts = validate_inputs(body.input)
    from ..limits import get_enforcer  # F5: policy max_embedding_inputs / max_bulk_items
    await get_enforcer(request.app.state).enforce_bulk(identity, "embeddings", len(texts))
    rid = getattr(request.state, "request_id", None) or new_request_id()
    out = await EmbeddingService(request.app.state).embed(
        identity, rid, body.model, texts, body.dimensions)
    data: list[dict[str, Any]] = [
        {"object": "embedding", "index": i,
         "embedding": encode_base64(v) if body.encoding_format == "base64" else v}
        for i, v in enumerate(out.vectors)]
    payload = {
        "object": "list", "data": data, "model": out.alias,
        "usage": {"prompt_tokens": out.prompt_tokens, "total_tokens": out.prompt_tokens},
        "gateway": {"request_id": rid, "alias": out.alias, "provider": out.provider,
                    "provider_model": out.provider_model, "cost_usd": out.cost_usd,
                    "cache_hits": out.cache_hits, "attempts": out.attempts,
                    "pii_redactions": out.pii_counts, "guardrail_flags": out.flags},
    }
    headers = {
        "X-Gateway-Provider": out.provider, "X-Gateway-Model": out.alias,
        "X-Gateway-Cost-USD": f"{out.cost_usd:.6f}",
        "X-Gateway-Cache": "hit" if out.cache_hits == len(out.vectors) else
        ("partial" if out.cache_hits else "miss"),
    }
    if out.rate_limit:
        headers.update({"X-RateLimit-Limit": str(out.rate_limit["limit"]),
                        "X-RateLimit-Remaining": str(out.rate_limit["remaining"]),
                        "X-RateLimit-Reset": str(out.rate_limit["reset_s"])})
    return JSONResponse(payload, headers=headers)
