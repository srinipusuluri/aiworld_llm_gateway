"""Deterministic mock provider (C4): no network, always configured."""
from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import AsyncIterator

from ..contracts.chat import ToolCall
from ..contracts.provider import (
    ProviderBadRequest,
    ProviderRateLimited,
    ProviderRequest,
    ProviderResponse,
    ProviderStreamEvent,
    ProviderTimeout,
    ProviderUnavailable,
)
from .base import make_usage, text_of

_FLAKY_RE = re.compile(r"\[flaky=(\d+)\]")
_STATUS_RE = re.compile(r"\[status=(\d{3})\]")
_RETRY_AFTER_RE = re.compile(r"\[retry_after=(\d+(?:\.\d+)?)\]")
_BAD_RE = re.compile(r"\[bad=(\d+)\]")
_REPAIR_MARKER = "[gateway-repair]"
JSON_VALID = '{"name": "Ada", "age": 36}'


def estimate_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / 4)) if text else 0


class MockProvider:
    name = "mock"

    def __init__(self) -> None:
        self.last_request: ProviderRequest | None = None
        self.flaky_calls: dict[str, int] = {}  # prompt -> calls seen (mock-flaky)

    def is_configured(self) -> bool:
        return True

    async def _gate(self, req: ProviderRequest) -> None:
        self.last_request = req
        if req.model_id == "mock-fail":
            raise ProviderUnavailable(self.name, "mock-fail: simulated upstream outage", 503)
        if req.model_id == "mock-flaky":
            self._flaky(req)
        if req.model_id == "mock-echo-b":  # visibly slower variant for A/B + latency demos
            await asyncio.sleep(0.04)
        if req.model_id == "mock-slow":
            try:
                await asyncio.wait_for(asyncio.sleep(req.timeout_s + 5), timeout=req.timeout_s)
            except TimeoutError:
                raise ProviderTimeout(self.name, "mock-slow: simulated timeout") from None

    def _flaky(self, req: ProviderRequest) -> None:
        """Deterministic transient failures (UC54). Prompt directives:
        [flaky=N] fail the first N calls for this exact prompt, then succeed;
        [status=NNN] HTTP status to simulate (default 503; 429 -> rate limited; 408 -> timeout;
        other 4xx -> non-retryable bad request); [retry_after=S] adds a Retry-After hint."""
        prompt = self._last_user(req)
        n = int(m.group(1)) if (m := _FLAKY_RE.search(prompt)) else 1
        seen = self.flaky_calls.get(prompt, 0)
        self.flaky_calls[prompt] = seen + 1
        if seen >= n:
            return
        status = int(m.group(1)) if (m := _STATUS_RE.search(prompt)) else 503
        ra = float(m.group(1)) if (m := _RETRY_AFTER_RE.search(prompt)) else None
        err: Exception
        if status == 429:
            err = ProviderRateLimited(self.name, "mock-flaky: simulated 429", 429)
        elif status == 408:
            err = ProviderTimeout(self.name, "mock-flaky: simulated timeout")
        elif 400 <= status < 500:
            err = ProviderBadRequest(self.name, f"mock-flaky: simulated {status}", status)
        else:
            err = ProviderUnavailable(self.name, f"mock-flaky: simulated {status}", status)
        err.retry_after_s = ra  # type: ignore[attr-defined]
        raise err

    @staticmethod
    def _last_user(req: ProviderRequest) -> str:
        for m in reversed(req.messages):
            if m.role == "user":
                return text_of(m.content)
        return ""

    def _plan(self, req: ProviderRequest) -> tuple[str | None, list[ToolCall] | None]:
        prompt = self._last_user(req)
        if req.tools and "weather" in prompt.lower():
            tool = req.tools[0].function
            args = {k: "San Francisco" if k in ("city", "location") else "mock"
                    for k in (tool.parameters.get("properties") or {"location": 1})}
            call = ToolCall(
                id="call_mock_1",
                function={"name": tool.name, "arguments": json.dumps(args)},
            )
            return None, [call]
        if req.model_id == "mock-json":
            return self._json_plan(req), None
        return f"Echo: {prompt}", None

    def _json_plan(self, req: ProviderRequest) -> str:
        """UC53: invalid output until enough repair re-asks were seen. `[bad=N]` (default 1)
        = number of invalid replies before a valid one. Phase 0 is prose, phase 1+ is JSON
        of the wrong shape, then `{"name": "Ada", "age": 36}`."""
        first = next((text_of(m.content) for m in req.messages if m.role == "user"), "")
        repairs = sum(1 for m in req.messages
                      if m.role == "user" and text_of(m.content).startswith(_REPAIR_MARKER))
        n = int(m.group(1)) if (m := _BAD_RE.search(first)) else 1
        if repairs >= n:
            return JSON_VALID
        if repairs == 0:
            return "Sure! Here is the data you asked for: name is Ada, age is 36."
        return '{"name": "Ada", "age": "thirty-six"}'

    def _usage(self, req: ProviderRequest, content: str | None, calls: list[ToolCall] | None):
        inp = sum(estimate_tokens(text_of(m.content)) for m in req.messages)
        out_text = content or "".join(c.function["name"] + c.function["arguments"] for c in calls or [])
        return make_usage(inp, estimate_tokens(out_text))

    async def chat(self, req: ProviderRequest) -> ProviderResponse:
        await self._gate(req)
        content, calls = self._plan(req)
        return ProviderResponse(
            content=content,
            tool_calls=calls,
            usage=self._usage(req, content, calls),
            finish_reason="tool_calls" if calls else "stop",
            raw_model=req.model_id,
        )

    async def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderStreamEvent]:
        await self._gate(req)
        content, calls = self._plan(req)
        if calls:
            c = calls[0]
            yield ProviderStreamEvent(
                tool_call_deltas=[
                    {
                        "index": 0,
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.function["name"], "arguments": c.function["arguments"]},
                    }
                ]
            )
        else:
            words = (content or "").split(" ")
            for i, w in enumerate(words):
                yield ProviderStreamEvent(delta=w if i == 0 else " " + w)
        yield ProviderStreamEvent(
            finish_reason="tool_calls" if calls else "stop", usage=self._usage(req, content, calls)
        )
