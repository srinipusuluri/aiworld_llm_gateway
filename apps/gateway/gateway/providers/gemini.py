"""Google Gemini (generativelanguage) adapter."""
from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..contracts.provider import (
    ProviderNotConfigured,
    ProviderRequest,
    ProviderResponse,
    ProviderStreamEvent,
)
from .base import make_usage, open_stream, parse_json_chunk, post_json
from .sse import iter_sse
from .tools import (
    _dump_args,
    gemini_parts_to_openai,
    messages_to_gemini,
    openai_tools_to_gemini,
    tool_choice_to_gemini,
)

_FINISH = {
    "STOP": "stop",
    "MAX_TOKENS": "length",
    "SAFETY": "content_filter",
    "RECITATION": "content_filter",
    "BLOCKLIST": "content_filter",
    "PROHIBITED_CONTENT": "content_filter",
    "SPII": "content_filter",
    "IMAGE_SAFETY": "content_filter",
}


def map_finish(reason: str | None, has_tool_calls: bool = False) -> str:
    if has_tool_calls:
        return "tool_calls"
    return _FINISH.get(reason or "STOP", "stop")


def _usage(meta: dict[str, Any]):
    out = (meta.get("candidatesTokenCount") or 0) + (meta.get("thoughtsTokenCount") or 0)
    return make_usage(meta.get("promptTokenCount"), out, meta.get("totalTokenCount"))


class GeminiProvider:
    name = "gemini"

    def __init__(
        self,
        http: httpx.AsyncClient | None = None,
        api_key: str | None = None,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
    ) -> None:
        self.http = http
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")

    def _key(self) -> str | None:
        k = self._api_key
        if callable(k):  # lazy secret reference (rotation-aware)
            k = k()
        return k or os.environ.get("GEMINI_API_KEY") or None

    def is_configured(self) -> bool:
        return bool(self._key())

    def _headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self._key() or "", "content-type": "application/json"}

    def build_payload(self, req: ProviderRequest) -> dict[str, Any]:
        system, contents = messages_to_gemini(req.messages)
        p: dict[str, Any] = {"contents": contents}
        if system:
            p["systemInstruction"] = system
        gen: dict[str, Any] = {}
        if req.temperature is not None:
            gen["temperature"] = req.temperature
        if req.top_p is not None:
            gen["topP"] = req.top_p
        if req.max_tokens is not None:
            gen["maxOutputTokens"] = req.max_tokens
        if req.stop:
            gen["stopSequences"] = req.stop
        rf = req.response_format or {}
        if rf.get("type") in ("json_object", "json_schema"):
            gen["responseMimeType"] = "application/json"
        if gen:
            p["generationConfig"] = gen
        tools = openai_tools_to_gemini(req.tools)
        if tools:
            p["tools"] = tools
            tc = tool_choice_to_gemini(req.tool_choice)
            if tc:
                p["toolConfig"] = tc
        return p

    def _check(self) -> httpx.AsyncClient:
        if not self.is_configured() or self.http is None:
            raise ProviderNotConfigured(self.name, "gemini is not configured (GEMINI_API_KEY)")
        return self.http

    async def chat(self, req: ProviderRequest) -> ProviderResponse:
        http = self._check()
        data = await post_json(
            http, self.name, f"{self.base_url}/models/{req.model_id}:generateContent",
            self._headers(), self.build_payload(req), req.timeout_s,
        )
        cands = data.get("candidates") or [{}]
        cand = cands[0]
        content, calls = gemini_parts_to_openai((cand.get("content") or {}).get("parts") or [])
        return ProviderResponse(
            content=content,
            tool_calls=calls,
            usage=_usage(data.get("usageMetadata") or {}),
            finish_reason=map_finish(cand.get("finishReason"), bool(calls)),
            raw_model=data.get("modelVersion", req.model_id),
        )

    async def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderStreamEvent]:
        http = self._check()
        url = f"{self.base_url}/models/{req.model_id}:streamGenerateContent?alt=sse"
        n_calls = 0
        usage = None
        pending_finish: str | None = None
        async with open_stream(http, self.name, url, self._headers(), self.build_payload(req), req.timeout_s) as resp:
            async for _event, data in iter_sse(resp.aiter_lines()):
                obj = parse_json_chunk(self.name, data)
                if obj.get("usageMetadata"):
                    usage = _usage(obj["usageMetadata"])
                cand = (obj.get("candidates") or [{}])[0]
                for part in (cand.get("content") or {}).get("parts") or []:
                    if "functionCall" in part:
                        fc = part["functionCall"]
                        yield ProviderStreamEvent(
                            tool_call_deltas=[
                                {
                                    "index": n_calls,
                                    "id": f"call_{n_calls}",
                                    "type": "function",
                                    "function": {"name": fc.get("name", ""), "arguments": _dump_args(fc.get("args"))},
                                }
                            ]
                        )
                        n_calls += 1
                    elif part.get("text") and not part.get("thought"):
                        yield ProviderStreamEvent(delta=part["text"])
                if cand.get("finishReason"):
                    pending_finish = cand["finishReason"]
        yield ProviderStreamEvent(finish_reason=map_finish(pending_finish, n_calls > 0), usage=usage)
