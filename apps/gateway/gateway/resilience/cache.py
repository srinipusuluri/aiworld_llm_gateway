"""Response cache over KVStore."""
from __future__ import annotations

import hashlib
import json

from gateway.contracts.chat import ChatCompletionRequest, ChatCompletionResponse
from gateway.storage.kv import KVStore


def is_cacheable(req: ChatCompletionRequest) -> bool:
    if req.stream or req.tools:
        return False
    opt = req.gateway.cache if req.gateway else None
    if opt is False:
        return False
    return opt is True or req.temperature == 0


class ResponseCache:
    def __init__(self, kv: KVStore, default_ttl_s: int = 300) -> None:
        self.kv = kv
        self.default_ttl_s = default_ttl_s

    @staticmethod
    def make_key(tenant_id: str, req: ChatCompletionRequest, model_id: str) -> str:
        payload = {
            "tenant": tenant_id,
            "model": model_id,
            "messages": [m.model_dump(mode="json", exclude_none=True) for m in req.messages],
            "temperature": req.temperature,
            "top_p": req.top_p,
            "max_tokens": req.max_tokens,
            "stop": req.stop,
            "response_format": req.response_format,
            "tools": [t.model_dump(mode="json") for t in req.tools] if req.tools else None,
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return "cache:" + hashlib.sha256(raw.encode()).hexdigest()

    async def get(self, key: str) -> ChatCompletionResponse | None:
        raw = await self.kv.get(key)
        if raw is None:
            return None
        try:
            return ChatCompletionResponse.model_validate_json(raw)
        except ValueError:
            return None

    async def set(self, key: str, resp: ChatCompletionResponse, ttl: int | None = None) -> None:
        await self.kv.set(key, resp.model_dump_json(), ttl_s=ttl or self.default_ttl_s)
