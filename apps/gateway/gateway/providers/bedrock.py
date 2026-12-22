"""AWS Bedrock adapter: Converse / ConverseStream over httpx with a self-written SigV4 signer.

Credentials come from settings or the standard AWS_* environment variables
(AWS_REGION, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, optional AWS_SESSION_TOKEN).
BEDROCK_BASE_URL overrides the endpoint (tests / VPC endpoints). Key material is never
logged, never included in error messages.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

import httpx

from ..contracts.chat import ChatMessage, ContentPart, ToolCall, ToolDef
from ..contracts.provider import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderError,
    ProviderNotConfigured,
    ProviderRateLimited,
    ProviderRequest,
    ProviderResponse,
    ProviderStreamEvent,
    ProviderTimeout,
    ProviderUnavailable,
)
from .aws_sigv4 import sign_request
from .base import classify_exception, classify_status, make_usage, text_of
from .eventstream import EventStreamError, EventStreamParser
from .tools import _dump_args, _parse_args

SERVICE = "bedrock"  # SigV4 signing name for the bedrock-runtime endpoint
DEFAULT_REGION = "us-east-1"

_STOP = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "content_filtered": "content_filter",
    "guardrail_intervened": "content_filter",
}


def map_stop_reason(reason: str | None) -> str:
    return _STOP.get(reason or "end_turn", "stop")


_DATA_URL = re.compile(r"^data:image/([a-zA-Z0-9.+-]+);base64,(.*)$", re.S)
_IMG_FMT = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "gif": "gif", "webp": "webp"}


def _content_blocks(content: str | list[ContentPart] | None) -> list[dict[str, Any]]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"text": content}] if content.strip() else []
    blocks: list[dict[str, Any]] = []
    for p in content:
        if p.type == "text" and p.text and p.text.strip():
            blocks.append({"text": p.text})
        elif p.type == "image_url":
            m = _DATA_URL.match(str((p.image_url or {}).get("url", "")))
            fmt = _IMG_FMT.get(m.group(1).lower()) if m else None
            if m and fmt:
                blocks.append({"image": {"format": fmt,
                                         "source": {"bytes": m.group(2)}}})  # base64 string
    return blocks


def messages_to_converse(messages: list[ChatMessage]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """OpenAI messages -> (system blocks, converse messages). Roles are merged so they
    alternate; tool results travel as toolResult blocks in a user message."""
    system: list[dict[str, Any]] = []
    out: list[dict[str, Any]] = []

    def push(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            return
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for m in messages:
        if m.role == "system":
            t = text_of(m.content)
            if t.strip():
                system.append({"text": t})
        elif m.role == "user":
            push("user", _content_blocks(m.content))
        elif m.role == "assistant":
            blocks = _content_blocks(m.content)
            for tc in m.tool_calls or []:
                blocks.append({"toolUse": {
                    "toolUseId": tc.id, "name": tc.function.get("name", ""),
                    "input": _parse_args(tc.function.get("arguments"))}})
            push("assistant", blocks)
        elif m.role == "tool":
            push("user", [{"toolResult": {
                "toolUseId": m.tool_call_id or "",
                "content": [{"text": text_of(m.content) or " "}]}}])
    return system, out


def tools_to_converse(tools: list[ToolDef] | None,
                      choice: str | dict[str, Any] | None) -> dict[str, Any] | None:
    if not tools or choice == "none":
        return None
    cfg: dict[str, Any] = {"tools": [{"toolSpec": {
        "name": t.function.name,
        "description": t.function.description or t.function.name,
        "inputSchema": {"json": t.function.parameters or {"type": "object", "properties": {}}},
    }} for t in tools]}
    if choice == "required":
        cfg["toolChoice"] = {"any": {}}
    elif isinstance(choice, dict):
        name = (choice.get("function") or {}).get("name") or choice.get("name")
        cfg["toolChoice"] = {"tool": {"name": name}} if name else {"auto": {}}
    elif choice == "auto":
        cfg["toolChoice"] = {"auto": {}}
    return cfg


def converse_content_to_openai(blocks: list[dict[str, Any]]) -> tuple[str | None, list[ToolCall] | None]:
    texts: list[str] = []
    calls: list[ToolCall] = []
    for b in blocks or []:
        if "text" in b:
            texts.append(b["text"])
        elif "toolUse" in b:
            tu = b["toolUse"]
            calls.append(ToolCall(id=tu.get("toolUseId", ""), function={
                "name": tu.get("name", ""), "arguments": _dump_args(tu.get("input"))}))
    return ("".join(texts) if texts else None), (calls or None)


# ---- error classification ----------------------------------------------------------
def classify_bedrock_error(error_type: str | None, status: int | None, message: str = "") -> ProviderError:
    et = (error_type or "").split(":")[0].split("#")[-1].strip().lower()
    msg = f"bedrock error {error_type or status}: {message[:200]}".strip()
    if et in ("throttlingexception", "servicequotaexceededexception", "toomanyrequestsexception"):
        return ProviderRateLimited("bedrock", msg, status or 429)
    if et in ("accessdeniedexception", "unrecognizedclientexception", "expiredtokenexception",
              "invalidsignatureexception", "missingauthenticationtoken",
              "invalidclienttokenid", "incompletesignature"):
        return ProviderAuthError("bedrock", "bedrock rejected credentials", status or 403)
    if et in ("modeltimeoutexception",):
        return ProviderTimeout("bedrock", msg, status or 408)
    if et in ("internalserverexception", "serviceunavailableexception", "modelnotreadyexception",
              "modelerrorexception", "modelstreamerrorexception"):
        return ProviderUnavailable("bedrock", msg, status or 503)
    if et in ("validationexception", "resourcenotfoundexception"):
        return ProviderBadRequest("bedrock", msg, status or 400)
    return classify_status("bedrock", status or 500, json.dumps({"message": message}))


def _error_from_response(status: int, headers: httpx.Headers, body: str) -> ProviderError:
    et = headers.get("x-amzn-errortype")
    message = ""
    try:
        data = json.loads(body)
        if isinstance(data, dict):
            message = str(data.get("message") or data.get("Message") or "")
            et = et or data.get("__type") or data.get("code")
    except ValueError:
        message = body[:200]
    return classify_bedrock_error(et, status, message)


class BedrockProvider:
    name = "bedrock"

    def __init__(
        self,
        http: httpx.AsyncClient | None = None,
        *,
        region: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        session_token: str | None = None,
        base_url: str | None = None,
    ) -> None:
        self.http = http
        self._region = region
        self._ak = access_key_id
        self._sk = secret_access_key
        self._token = session_token
        self._base = base_url

    # credentials are resolved lazily so env changes (tests, rotated creds) are honoured
    def _creds(self) -> tuple[str | None, str | None, str | None]:
        return (self._ak or os.environ.get("AWS_ACCESS_KEY_ID") or None,
                self._sk or os.environ.get("AWS_SECRET_ACCESS_KEY") or None,
                self._token or os.environ.get("AWS_SESSION_TOKEN") or None)

    @property
    def region(self) -> str:
        return (self._region or os.environ.get("AWS_REGION")
                or os.environ.get("AWS_DEFAULT_REGION") or DEFAULT_REGION)

    @property
    def base_url(self) -> str:
        b = self._base or os.environ.get("BEDROCK_BASE_URL")
        return (b or f"https://bedrock-runtime.{self.region}.amazonaws.com").rstrip("/")

    def is_configured(self) -> bool:
        ak, sk, _ = self._creds()
        return bool(ak and sk)

    def _check(self) -> httpx.AsyncClient:
        if not self.is_configured() or self.http is None:
            raise ProviderNotConfigured(
                self.name, "bedrock is not configured (AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY)")
        return self.http

    def build_payload(self, req: ProviderRequest) -> dict[str, Any]:
        system, messages = messages_to_converse(req.messages)
        p: dict[str, Any] = {"messages": messages}
        if system:
            p["system"] = system
        inf: dict[str, Any] = {}
        if req.max_tokens:
            inf["maxTokens"] = req.max_tokens
        if req.temperature is not None:
            inf["temperature"] = req.temperature
        if req.top_p is not None:
            inf["topP"] = req.top_p
        if req.stop:
            inf["stopSequences"] = req.stop
        if inf:
            p["inferenceConfig"] = inf
        tc = tools_to_converse(req.tools, req.tool_choice)
        if tc:
            p["toolConfig"] = tc
        return p

    def _url(self, model_id: str, op: str) -> str:
        return f"{self.base_url}/model/{quote(model_id, safe='')}/{op}"

    def _signed(self, url: str, body: bytes) -> dict[str, str]:
        ak, sk, tok = self._creds()
        assert ak and sk
        return sign_request(
            "POST", url, {"content-type": "application/json"}, body,
            access_key=ak, secret_key=sk, region=self.region, service=SERVICE, session_token=tok)

    async def chat(self, req: ProviderRequest) -> ProviderResponse:
        http = self._check()
        url = self._url(req.model_id, "converse")
        body = json.dumps(self.build_payload(req), separators=(",", ":")).encode()
        try:
            resp = await http.post(url, headers=self._signed(url, body), content=body,
                                   timeout=httpx.Timeout(req.timeout_s))
        except httpx.HTTPError as exc:
            raise classify_exception(self.name, exc) from None
        if resp.status_code >= 400:
            raise _error_from_response(resp.status_code, resp.headers, resp.text)
        try:
            data = resp.json()
        except ValueError:
            raise ProviderUnavailable(self.name, "bedrock returned invalid JSON",
                                      resp.status_code) from None
        msg = ((data.get("output") or {}).get("message") or {}) if isinstance(data, dict) else {}
        content, calls = converse_content_to_openai(msg.get("content") or [])
        u = data.get("usage") or {}
        return ProviderResponse(
            content=content, tool_calls=calls,
            usage=make_usage(u.get("inputTokens"), u.get("outputTokens"), u.get("totalTokens")),
            finish_reason=map_stop_reason(data.get("stopReason")),
            raw_model=req.model_id)

    async def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderStreamEvent]:
        http = self._check()
        url = self._url(req.model_id, "converse-stream")
        body = json.dumps(self.build_payload(req), separators=(",", ":")).encode()
        parser = EventStreamParser()
        tool_index: dict[int, int] = {}
        stop: str | None = None
        usage = None
        try:
            async with http.stream("POST", url, headers=self._signed(url, body), content=body,
                                   timeout=httpx.Timeout(req.timeout_s)) as resp:
                if resp.status_code >= 400:
                    text = (await resp.aread()).decode("utf-8", "replace")
                    raise _error_from_response(resp.status_code, resp.headers, text)
                async for chunk in resp.aiter_bytes():
                    try:
                        msgs = parser.feed(chunk)
                    except EventStreamError:
                        raise ProviderUnavailable(self.name, "bedrock sent a malformed event stream") from None
                    for m in msgs:
                        mtype = m.headers.get(":message-type", "event")
                        try:
                            obj = json.loads(m.payload) if m.payload else {}
                        except ValueError:
                            raise ProviderUnavailable(
                                self.name, "bedrock sent a malformed stream event") from None
                        if mtype == "exception" or mtype == "error":
                            etype = m.headers.get(":exception-type") or m.headers.get(":error-code")
                            raise classify_bedrock_error(
                                etype, None, str(obj.get("message", "")) if isinstance(obj, dict) else "")
                        et = m.headers.get(":event-type")
                        if et == "contentBlockStart":
                            tu = ((obj.get("start") or {}).get("toolUse"))
                            if tu:
                                idx = len(tool_index)
                                tool_index[obj.get("contentBlockIndex", 0)] = idx
                                yield ProviderStreamEvent(tool_call_deltas=[{
                                    "index": idx, "id": tu.get("toolUseId"), "type": "function",
                                    "function": {"name": tu.get("name"), "arguments": ""}}])
                        elif et == "contentBlockDelta":
                            d = obj.get("delta") or {}
                            if d.get("text"):
                                yield ProviderStreamEvent(delta=d["text"])
                            elif "toolUse" in d:
                                idx = tool_index.get(obj.get("contentBlockIndex", 0), 0)
                                yield ProviderStreamEvent(tool_call_deltas=[{
                                    "index": idx,
                                    "function": {"arguments": d["toolUse"].get("input", "")}}])
                        elif et == "messageStop":
                            stop = obj.get("stopReason")
                        elif et == "metadata":
                            u = obj.get("usage") or {}
                            usage = make_usage(u.get("inputTokens"), u.get("outputTokens"),
                                               u.get("totalTokens"))
                try:
                    parser.finish()
                except EventStreamError:
                    raise ProviderUnavailable(self.name, "bedrock stream truncated") from None
        except httpx.HTTPError as exc:
            raise classify_exception(self.name, exc) from None
        yield ProviderStreamEvent(finish_reason=map_stop_reason(stop), usage=usage)


__all__ = ["BedrockProvider", "map_stop_reason", "classify_bedrock_error"]
