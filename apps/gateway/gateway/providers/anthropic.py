"""Anthropic Messages API adapter."""
from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..contracts.provider import (
    ProviderNotConfigured,
    ProviderRateLimited,
    ProviderRequest,
    ProviderResponse,
    ProviderStreamEvent,
    ProviderUnavailable,
)
from .base import make_usage, open_stream, parse_json_chunk, post_json
from .sse import iter_sse
from .tools import (
    anthropic_content_to_openai,
    messages_to_anthropic,
    openai_tools_to_anthropic,
    tool_choice_to_anthropic,
)

ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MAX_TOKENS = 1024

_STOP = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}


def map_stop_reason(reason: str | None) -> str:
    return _STOP.get(reason or "end_turn", "stop")


def _usage(u: dict[str, Any]):
    inp = (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0) + (
        u.get("cache_read_input_tokens") or 0
    )
    return make_usage(inp, u.get("output_tokens"))


def _raise_error_event(name: str, err: dict[str, Any]):
    etype = err.get("type", "")
    msg = f"{name} stream error: {etype}"
    if etype == "rate_limit_error":
        raise ProviderRateLimited(name, msg)
    raise ProviderUnavailable(name, msg)


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self,
        http: httpx.AsyncClient | None = None,
        api_key: str | None = None,
        base_url: str = "https://api.anthropic.com/v1",
    ) -> None:
        self.http = http
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")

    def _key(self) -> str | None:
        k = self._api_key
        if callable(k):  # lazy secret reference (rotation-aware)
            k = k()
        return k or os.environ.get("ANTHROPIC_API_KEY") or None

    def is_configured(self) -> bool:
        return bool(self._key())

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self._key() or "",
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }

    def build_payload(self, req: ProviderRequest, stream: bool) -> dict[str, Any]:
        system, messages = messages_to_anthropic(req.messages)
        p: dict[str, Any] = {
            "model": req.model_id,
            "messages": messages,
            "max_tokens": req.max_tokens or DEFAULT_MAX_TOKENS,
        }
        if system:
            p["system"] = system
        if req.temperature is not None:
            p["temperature"] = min(req.temperature, 1.0)
        if req.top_p is not None:
            p["top_p"] = req.top_p
        if req.stop:
            p["stop_sequences"] = req.stop
        tools = openai_tools_to_anthropic(req.tools)
        if tools:
            p["tools"] = tools
            tc = tool_choice_to_anthropic(req.tool_choice)
            if tc:
                p["tool_choice"] = tc
        if stream:
            p["stream"] = True
        return p

    def _check(self) -> httpx.AsyncClient:
        if not self.is_configured() or self.http is None:
            raise ProviderNotConfigured(self.name, "anthropic is not configured (ANTHROPIC_API_KEY)")
        return self.http

    async def chat(self, req: ProviderRequest) -> ProviderResponse:
        http = self._check()
        data = await post_json(
            http, self.name, f"{self.base_url}/messages", self._headers(),
            self.build_payload(req, False), req.timeout_s,
        )
        content, calls = anthropic_content_to_openai(data.get("content") or [])
        return ProviderResponse(
            content=content,
            tool_calls=calls,
            usage=_usage(data.get("usage") or {}),
            finish_reason=map_stop_reason(data.get("stop_reason")),
            raw_model=data.get("model", req.model_id),
        )

    async def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderStreamEvent]:
        http = self._check()
        input_tokens = 0
        tool_index: dict[int, int] = {}
        async with open_stream(
            http, self.name, f"{self.base_url}/messages", self._headers(),
            self.build_payload(req, True), req.timeout_s,
        ) as resp:
            async for event, data in iter_sse(resp.aiter_lines()):
                if event == "ping":
                    continue
                obj = parse_json_chunk(self.name, data)
                etype = obj.get("type", event)
                if etype == "message_start":
                    input_tokens = _usage((obj.get("message") or {}).get("usage") or {}).input_tokens
                elif etype == "content_block_start":
                    block = obj.get("content_block") or {}
                    if block.get("type") == "tool_use":
                        idx = len(tool_index)
                        tool_index[obj.get("index", 0)] = idx
                        yield ProviderStreamEvent(
                            tool_call_deltas=[
                                {
                                    "index": idx,
                                    "id": block.get("id"),
                                    "type": "function",
                                    "function": {"name": block.get("name"), "arguments": ""},
                                }
                            ]
                        )
                elif etype == "content_block_delta":
                    d = obj.get("delta") or {}
                    if d.get("type") == "text_delta" and d.get("text"):
                        yield ProviderStreamEvent(delta=d["text"])
                    elif d.get("type") == "input_json_delta":
                        idx = tool_index.get(obj.get("index", 0), 0)
                        yield ProviderStreamEvent(
                            tool_call_deltas=[
                                {"index": idx, "function": {"arguments": d.get("partial_json", "")}}
                            ]
                        )
                elif etype == "message_delta":
                    d = obj.get("delta") or {}
                    out = (obj.get("usage") or {}).get("output_tokens", 0)
                    yield ProviderStreamEvent(
                        finish_reason=map_stop_reason(d.get("stop_reason")),
                        usage=make_usage(input_tokens, out),
                    )
                elif etype == "error":
                    _raise_error_event(self.name, obj.get("error") or {})
                elif etype == "message_stop":
                    break


__all__ = ["AnthropicProvider", "map_stop_reason", "ANTHROPIC_VERSION", "json"]
