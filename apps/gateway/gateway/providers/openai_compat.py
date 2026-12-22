"""OpenAI-compatible adapter (openai, mistral, groq, together, ollama)."""
from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..contracts.chat import ToolCall
from ..contracts.provider import (
    ProviderNotConfigured,
    ProviderRequest,
    ProviderResponse,
    ProviderStreamEvent,
    ProviderUnavailable,
)
from .base import make_usage, open_stream, parse_json_chunk, post_json
from .sse import iter_sse

_FINISH = {
    "stop": "stop",
    "length": "length",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",
    "content_filter": "content_filter",
}


def map_finish(reason: str | None) -> str:
    return _FINISH.get(reason or "stop", "stop")


def _args_str(a: Any) -> str:
    return a if isinstance(a, str) else json.dumps(a if a is not None else {})


class OpenAICompatibleProvider:
    def __init__(
        self,
        name: str,
        base_url: str | None,
        api_key_env: str | None = None,
        http: httpx.AsyncClient | None = None,
        api_key: str | None = None,
        require_key: bool = True,
        use_max_completion_tokens: bool = False,
    ) -> None:
        self.name = name
        self.base_url = (base_url or "").rstrip("/")
        self.api_key_env = api_key_env
        self._api_key = api_key
        self.http = http
        self.require_key = require_key
        self._mct = use_max_completion_tokens

    def _key(self) -> str | None:
        k = self._api_key
        if callable(k):  # lazy secret reference (rotation-aware)
            k = k()
        return k or (os.environ.get(self.api_key_env) if self.api_key_env else None) or None

    def is_configured(self) -> bool:
        if not self.base_url:
            return False
        return bool(self._key()) if self.require_key else True

    def _client(self) -> httpx.AsyncClient:
        if self.http is None:
            raise ProviderNotConfigured(self.name, "no HTTP client available")
        return self.http

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        key = self._key()
        if key:
            h["Authorization"] = f"Bearer {key}"
        return h

    def build_payload(self, req: ProviderRequest, stream: bool) -> dict[str, Any]:
        p: dict[str, Any] = {
            "model": req.model_id,
            "messages": [m.model_dump(exclude_none=True) for m in req.messages],
        }
        if req.temperature is not None:
            p["temperature"] = req.temperature
        if req.top_p is not None:
            p["top_p"] = req.top_p
        if req.max_tokens is not None:
            p["max_completion_tokens" if self._mct else "max_tokens"] = req.max_tokens
        if req.tools:
            p["tools"] = [t.model_dump(exclude_none=True) for t in req.tools]
            if req.tool_choice is not None:
                p["tool_choice"] = req.tool_choice
        if req.response_format:
            p["response_format"] = req.response_format
        if req.stop:
            p["stop"] = req.stop
        if stream:
            p["stream"] = True
            p["stream_options"] = {"include_usage": True}
        return p

    def _chat_url(self, req: ProviderRequest) -> str:
        return f"{self.base_url}/chat/completions"

    def _require(self) -> None:
        if not self.is_configured():
            raise ProviderNotConfigured(self.name, f"{self.name} is not configured")

    async def chat(self, req: ProviderRequest) -> ProviderResponse:
        self._require()
        data = await post_json(
            self._client(), self.name, self._chat_url(req),
            self._headers(), self.build_payload(req, False), req.timeout_s,
        )
        choices = data.get("choices") or []
        if not choices:
            raise ProviderUnavailable(self.name, f"{self.name} returned no choices")
        ch = choices[0]
        msg = ch.get("message") or {}
        calls = [
            ToolCall(
                id=tc.get("id") or f"call_{i}",
                function={
                    "name": (tc.get("function") or {}).get("name", ""),
                    "arguments": _args_str((tc.get("function") or {}).get("arguments")),
                },
            )
            for i, tc in enumerate(msg.get("tool_calls") or [])
        ]
        u = data.get("usage") or {}
        return ProviderResponse(
            content=msg.get("content"),
            tool_calls=calls or None,
            usage=make_usage(u.get("prompt_tokens"), u.get("completion_tokens"), u.get("total_tokens")),
            finish_reason=map_finish(ch.get("finish_reason")),
            raw_model=data.get("model", req.model_id),
        )

    async def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderStreamEvent]:
        self._require()
        async with open_stream(
            self._client(), self.name, self._chat_url(req),
            self._headers(), self.build_payload(req, True), req.timeout_s,
        ) as resp:
            async for _event, data in iter_sse(resp.aiter_lines()):
                if data.strip() == "[DONE]":
                    break
                chunk = parse_json_chunk(self.name, data)
                if chunk.get("error"):
                    raise ProviderUnavailable(self.name, f"{self.name} stream error")
                usage = None
                if chunk.get("usage"):
                    u = chunk["usage"]
                    usage = make_usage(u.get("prompt_tokens"), u.get("completion_tokens"), u.get("total_tokens"))
                choices = chunk.get("choices") or []
                delta_text = finish = deltas = None
                if choices:
                    ch = choices[0]
                    d = ch.get("delta") or {}
                    delta_text = d.get("content") or None
                    if d.get("tool_calls"):
                        deltas = d["tool_calls"]
                    if ch.get("finish_reason"):
                        finish = map_finish(ch["finish_reason"])
                if delta_text or deltas or finish or usage:
                    yield ProviderStreamEvent(
                        delta=delta_text, tool_call_deltas=deltas, finish_reason=finish, usage=usage
                    )
