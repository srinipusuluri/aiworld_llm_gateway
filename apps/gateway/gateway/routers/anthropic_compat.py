"""Anthropic-compatible Messages API: POST /v1/messages (+ /v1/messages/count_tokens).

Requests are translated to ChatCompletionRequest and run through the SAME ChatPipeline
(guardrails, PII, routing, budgets, logging); results are translated back. Auth accepts
`x-api-key` (the gateway key) or Bearer, exactly like every other data-plane route.
"""
from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from ..auth.dependencies import get_current_identity
from ..authz import require
from ..contracts.chat import (
    ChatCompletionRequest,
    ChatMessage,
    ContentPart,
    ToolCall,
    ToolDef,
    ToolFunction,
)
from ..contracts.errors import GatewayError
from ..core.context import RequestContext
from ..core.ids import request_id as new_request_id
from ..core.ids import ulid
from ..deps import ensure_ready
from ..guardrails.tokens import estimate_tokens

log = logging.getLogger("gateway.anthropic")
router = APIRouter(tags=["anthropic"])

SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no",
               "Connection": "keep-alive"}
_require_chat = require("chat:invoke")

STOP_REASON = {"stop": "end_turn", "length": "max_tokens", "tool_calls": "tool_use",
               "content_filter": "refusal"}
_ERR_TYPE = {  # gateway error type -> Anthropic error type
    "invalid_request_error": "invalid_request_error",
    "authentication_error": "authentication_error",
    "permission_error": "permission_error",
    "not_found_error": "not_found_error",
    "rate_limit_error": "rate_limit_error",
    "api_error": "api_error",
}


class AnthropicRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str
    max_tokens: int
    messages: list[dict[str, Any]]
    system: str | list[dict[str, Any]] | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: dict[str, Any] | None = None
    temperature: float | None = None
    top_p: float | None = None
    stop_sequences: list[str] | None = None
    stream: bool = False
    metadata: dict[str, Any] | None = None


# --------------------------------------------------------------------------- errors
def error_body(err_type: str, message: str) -> dict[str, Any]:
    return {"type": "error", "error": {"type": err_type, "message": message}}


def _err_response(err: GatewayError, rid: str | None) -> JSONResponse:
    body = error_body(_ERR_TYPE.get(err.type, "api_error"), err.message)
    if rid:
        body["request_id"] = rid
    headers = {**err.headers}
    if rid:
        headers["request-id"] = rid
    return JSONResponse(body, status_code=err.status, headers=headers)


# --------------------------------------------------------------------------- request translation
def _text_of_blocks(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for b in content or []:
        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str):
            parts.append(b["text"])
    return "\n".join(parts)


def _image_part(block: dict[str, Any]) -> ContentPart:
    src = block.get("source") or {}
    if src.get("type") == "base64":
        url = f"data:{src.get('media_type', 'image/png')};base64,{src.get('data', '')}"
    elif src.get("type") == "url":
        url = str(src.get("url", ""))
    else:
        raise GatewayError("invalid_request", "unsupported image source")
    return ContentPart(type="image_url", image_url={"url": url})


def _tool_result_text(block: dict[str, Any]) -> str:
    content = block.get("content")
    text = _text_of_blocks(content) if content is not None else ""
    if block.get("is_error"):
        text = f"[tool error] {text}".strip()
    return text


def _convert_message(msg: dict[str, Any]) -> list[ChatMessage]:
    role = msg.get("role")
    content = msg.get("content")
    if role not in ("user", "assistant"):
        raise GatewayError("invalid_request", f"messages: invalid role '{role}'")
    if isinstance(content, str):
        return [ChatMessage(role=role, content=content)]
    if not isinstance(content, list):
        raise GatewayError("invalid_request", "messages: content must be a string or list")
    if role == "assistant":
        texts, calls = [], []
        for b in content:
            t = b.get("type") if isinstance(b, dict) else None
            if t == "text":
                texts.append(b.get("text", ""))
            elif t == "tool_use":
                calls.append(ToolCall(id=b.get("id", ""), function={
                    "name": b.get("name", ""),
                    "arguments": json.dumps(b.get("input") or {}, separators=(",", ":"))}))
            # thinking / redacted_thinking blocks are dropped
        return [ChatMessage(role="assistant", content="\n".join(texts) if texts else None,
                            tool_calls=calls or None)]
    # user: tool_result blocks become role=tool messages (must directly follow the assistant
    # tool_calls message), remaining text/image blocks stay a user message.
    tool_msgs: list[ChatMessage] = []
    parts: list[ContentPart] = []
    for b in content:
        t = b.get("type") if isinstance(b, dict) else None
        if t == "tool_result":
            tool_msgs.append(ChatMessage(role="tool", tool_call_id=b.get("tool_use_id", ""),
                                         content=_tool_result_text(b)))
        elif t == "text":
            parts.append(ContentPart(type="text", text=b.get("text", "")))
        elif t == "image":
            parts.append(_image_part(b))
    out = tool_msgs
    if parts:
        out.append(ChatMessage(role="user", content=parts))
    return out


def _convert_tool_choice(tc: dict[str, Any] | None) -> str | dict[str, Any] | None:
    if not tc:
        return None
    t = tc.get("type")
    if t == "auto":
        return "auto"
    if t == "any":
        return "required"
    if t == "none":
        return "none"
    if t == "tool":
        return {"type": "function", "function": {"name": tc.get("name", "")}}
    raise GatewayError("invalid_request", f"tool_choice: unsupported type '{t}'")


def to_chat_request(body: AnthropicRequest) -> ChatCompletionRequest:
    if body.max_tokens < 1:
        raise GatewayError("invalid_request", "max_tokens: must be greater than 0")
    if not body.messages:
        raise GatewayError("invalid_request", "messages: at least one message is required")
    messages: list[ChatMessage] = []
    if body.system:
        sys_text = _text_of_blocks(body.system)
        if sys_text:
            messages.append(ChatMessage(role="system", content=sys_text))
    for m in body.messages:
        messages.extend(_convert_message(m))
    tools = None
    if body.tools:
        tools = [ToolDef(function=ToolFunction(
            name=t.get("name", ""), description=t.get("description"),
            parameters=t.get("input_schema") or {"type": "object", "properties": {}}))
            for t in body.tools if isinstance(t, dict)]
    user = (body.metadata or {}).get("user_id")
    try:
        return ChatCompletionRequest(
            model=body.model, messages=messages, max_tokens=body.max_tokens,
            temperature=body.temperature, top_p=body.top_p, stream=body.stream,
            stop=body.stop_sequences or None, tools=tools,
            tool_choice=_convert_tool_choice(body.tool_choice),
            user=str(user)[:128] if user else None)
    except ValidationError as e:
        first = e.errors()[0]
        loc = ".".join(str(p) for p in first.get("loc", ()))
        raise GatewayError("invalid_request", f"{loc}: {first.get('msg')}") from None


# --------------------------------------------------------------------------- response translation
def _parse_args(s: str | None) -> Any:
    try:
        v = json.loads(s) if s else {}
    except ValueError:
        return {"_raw": s}
    return v if isinstance(v, dict) else {"value": v}


def to_anthropic_message(resp, msg_id: str) -> dict[str, Any]:
    choice = resp.choices[0]
    m = choice.message
    blocks: list[dict[str, Any]] = []
    if isinstance(m.content, str) and m.content:
        blocks.append({"type": "text", "text": m.content})
    for c in m.tool_calls or []:
        blocks.append({"type": "tool_use", "id": c.id, "name": c.function.get("name", ""),
                       "input": _parse_args(c.function.get("arguments"))})
    if not blocks:
        blocks.append({"type": "text", "text": ""})
    return {
        "id": msg_id, "type": "message", "role": "assistant", "model": resp.model,
        "content": blocks,
        "stop_reason": STOP_REASON.get(choice.finish_reason or "stop", "end_turn"),
        "stop_sequence": None,
        "usage": {"input_tokens": resp.usage.prompt_tokens,
                  "output_tokens": resp.usage.completion_tokens},
    }


def _ev(name: str, data: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


async def anthropic_stream(chunks: AsyncIterator[str], model: str, msg_id: str, rid: str
                           ) -> AsyncIterator[str]:
    async for piece in _translate(chunks, model, msg_id):
        if piece:
            yield piece


async def _translate(chunks: AsyncIterator[str], model: str, msg_id: str
                     ) -> AsyncIterator[str]:
    """Translate the pipeline's OpenAI-style SSE chunk stream into Anthropic SSE events."""
    yield _ev("message_start", {"type": "message_start", "message": {
        "id": msg_id, "type": "message", "role": "assistant", "model": model, "content": [],
        "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 0, "output_tokens": 0}}})
    idx = -1  # index of the currently open block (-1 none)
    kind: str | None = None  # "text" | "tool"
    tool_idx: int | None = None  # OpenAI tool_call index of the open tool block
    n_blocks = 0
    finished = False

    def close() -> str:
        nonlocal kind, tool_idx
        out = ""
        if kind is not None:
            out = _ev("content_block_stop", {"type": "content_block_stop", "index": idx})
        kind, tool_idx = None, None
        return out

    buf = ""
    async for raw in chunks:
        buf += raw
        while "\n\n" in buf:
            block, buf = buf.split("\n\n", 1)
            line = block.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except ValueError:
                continue
            if "error" in obj and "choices" not in obj:
                e = obj["error"]
                yield close()
                yield _ev("error", error_body(_ERR_TYPE.get(e.get("type", ""), "api_error"),
                                              e.get("message", "error")))
                return
            for ch in obj.get("choices") or []:
                d = ch.get("delta") or {}
                if d.get("content"):
                    if kind != "text":
                        yield close()
                        idx += 1
                        n_blocks += 1
                        kind = "text"
                        yield _ev("content_block_start", {
                            "type": "content_block_start", "index": idx,
                            "content_block": {"type": "text", "text": ""}})
                    yield _ev("content_block_delta", {
                        "type": "content_block_delta", "index": idx,
                        "delta": {"type": "text_delta", "text": d["content"]}})
                for tc in d.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    if tc.get("id") or kind != "tool" or tool_idx != tc.get("index"):
                        yield close()
                        idx += 1
                        n_blocks += 1
                        kind, tool_idx = "tool", tc.get("index")
                        yield _ev("content_block_start", {
                            "type": "content_block_start", "index": idx,
                            "content_block": {"type": "tool_use", "id": tc.get("id") or
                                              f"toolu_{ulid().lower()}",
                                              "name": fn.get("name") or "", "input": {}}})
                    if fn.get("arguments"):
                        yield _ev("content_block_delta", {
                            "type": "content_block_delta", "index": idx,
                            "delta": {"type": "input_json_delta",
                                      "partial_json": fn["arguments"]}})
                if ch.get("finish_reason"):
                    if n_blocks == 0:  # always emit at least one (empty) text block
                        idx += 1
                        kind = "text"
                        yield _ev("content_block_start", {
                            "type": "content_block_start", "index": idx,
                            "content_block": {"type": "text", "text": ""}})
                    yield close()
                    u = obj.get("usage") or {}
                    yield _ev("message_delta", {
                        "type": "message_delta",
                        "delta": {"stop_reason": STOP_REASON.get(ch["finish_reason"], "end_turn"),
                                  "stop_sequence": None},
                        "usage": {"input_tokens": u.get("prompt_tokens", 0),
                                  "output_tokens": u.get("completion_tokens", 0)}})
                    yield _ev("message_stop", {"type": "message_stop"})
                    finished = True
    if not finished:  # upstream ended abnormally without a final chunk
        yield close()
        yield _ev("error", error_body("api_error", "stream ended unexpectedly"))


# --------------------------------------------------------------------------- routes
async def _authenticate(request: Request):
    await ensure_ready(request.app)
    identity = await get_current_identity(request)
    return await _require_chat(request, identity)


async def _read_body(request: Request) -> AnthropicRequest:
    try:
        raw = await request.json()
    except ValueError:
        raise GatewayError("invalid_request", "Request body must be valid JSON") from None
    if not isinstance(raw, dict):
        raise GatewayError("invalid_request", "Request body must be a JSON object")
    try:
        return AnthropicRequest.model_validate(raw)
    except ValidationError as e:
        first = e.errors()[0]
        loc = ".".join(str(p) for p in first.get("loc", ()))
        raise GatewayError("invalid_request", f"{loc}: {first.get('msg')}") from None


@router.post("/v1/messages")
async def create_message(request: Request):
    rid = getattr(request.state, "request_id", None) or new_request_id()
    try:
        identity = await _authenticate(request)
        body = await _read_body(request)
        chat = to_chat_request(body)
        from ..limits import apply_run_header
        apply_run_header(chat, request.headers.get("X-Gateway-Run-Id"))
        pipeline = request.app.state.pipeline
        ctx = RequestContext(request_id=rid, identity=identity, request=chat)
        msg_id = f"msg_gw_{ulid().lower()}"
        if chat.stream:
            result = await pipeline.run_stream(ctx)
            return StreamingResponse(
                anthropic_stream(result.chunks, body.model, msg_id, rid),
                media_type="text/event-stream",
                headers={**SSE_HEADERS, **result.headers, "request-id": rid})
        result = await pipeline.run(ctx)
        return JSONResponse(to_anthropic_message(result.response, msg_id),
                            headers={**result.headers, "request-id": rid})
    except GatewayError as e:
        return _err_response(e, rid)
    except Exception:  # noqa: BLE001
        log.exception("anthropic route failure request_id=%s", rid)
        return _err_response(GatewayError("internal_error", "Internal server error"), rid)


@router.post("/v1/messages/count_tokens")
async def count_tokens(request: Request):
    rid = getattr(request.state, "request_id", None) or new_request_id()
    try:
        await _authenticate(request)
        raw = await request.json()
        body = AnthropicRequest.model_validate({"max_tokens": 1, **raw})
        chat = to_chat_request(body)
        return JSONResponse({"input_tokens": estimate_tokens(chat.messages, chat.tools)})
    except GatewayError as e:
        return _err_response(e, rid)
    except (ValidationError, ValueError, TypeError):
        return _err_response(GatewayError("invalid_request", "invalid request body"), rid)
