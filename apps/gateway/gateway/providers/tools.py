"""Tool/message translation between OpenAI, Anthropic and Gemini formats.

The gateway never executes tools; it only translates definitions, calls and results.
"""
from __future__ import annotations

import json
import re
from typing import Any

from ..contracts.chat import ChatMessage, ContentPart, ToolCall, ToolDef, ToolFunction
from .base import text_of

# --------------------------------------------------------------------------- helpers


def _parse_args(arguments: str | dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(arguments, dict):
        return arguments
    if not arguments:
        return {}
    try:
        val = json.loads(arguments)
    except ValueError:
        return {"_raw": arguments}
    return val if isinstance(val, dict) else {"value": val}


def _dump_args(args: Any) -> str:
    return json.dumps(args if args is not None else {}, separators=(",", ":"))


def _parts(content: str | list[ContentPart] | None) -> list[ContentPart]:
    if content is None:
        return []
    if isinstance(content, str):
        return [ContentPart(type="text", text=content)] if content else []
    return list(content)


_DATA_URL = re.compile(r"^data:([^;,]+);base64,(.*)$", re.S)


def _image_url(part: ContentPart) -> str:
    iu = part.image_url or {}
    return str(iu.get("url", ""))


# --------------------------------------------------------------------------- Anthropic


def openai_tools_to_anthropic(tools: list[ToolDef] | None) -> list[dict[str, Any]] | None:
    if not tools:
        return None
    return [
        {
            "name": t.function.name,
            "description": t.function.description or "",
            "input_schema": t.function.parameters or {"type": "object", "properties": {}},
        }
        for t in tools
    ]


def anthropic_tools_to_openai(tools: list[dict[str, Any]]) -> list[ToolDef]:
    return [
        ToolDef(
            function=ToolFunction(
                name=t["name"], description=t.get("description"), parameters=t.get("input_schema", {})
            )
        )
        for t in tools
    ]


def tool_choice_to_anthropic(choice: str | dict[str, Any] | None) -> dict[str, Any] | None:
    if choice is None:
        return None
    if isinstance(choice, str):
        return {"auto": {"type": "auto"}, "required": {"type": "any"}, "none": {"type": "none"}}.get(choice)
    name = (choice.get("function") or {}).get("name") or choice.get("name")
    return {"type": "tool", "name": name} if name else {"type": "auto"}


def _anthropic_user_blocks(content: str | list[ContentPart] | None) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for p in _parts(content):
        if p.type == "text" and p.text:
            blocks.append({"type": "text", "text": p.text})
        elif p.type == "image_url":
            url = _image_url(p)
            m = _DATA_URL.match(url)
            if m:
                src = {"type": "base64", "media_type": m.group(1), "data": m.group(2)}
            else:
                src = {"type": "url", "url": url}
            blocks.append({"type": "image", "source": src})
    return blocks


def messages_to_anthropic(messages: list[ChatMessage]) -> tuple[str | None, list[dict[str, Any]]]:
    system_parts: list[str] = []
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
            if t:
                system_parts.append(t)
        elif m.role == "user":
            push("user", _anthropic_user_blocks(m.content))
        elif m.role == "assistant":
            blocks = _anthropic_user_blocks(m.content)
            for tc in m.tool_calls or []:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": tc.id,
                        "name": tc.function.get("name", ""),
                        "input": _parse_args(tc.function.get("arguments")),
                    }
                )
            push("assistant", blocks)
        elif m.role == "tool":
            push(
                "user",
                [{"type": "tool_result", "tool_use_id": m.tool_call_id or "", "content": text_of(m.content)}],
            )
    return ("\n\n".join(system_parts) or None), out


def anthropic_content_to_openai(blocks: list[dict[str, Any]]) -> tuple[str | None, list[ToolCall] | None]:
    texts: list[str] = []
    calls: list[ToolCall] = []
    for b in blocks or []:
        if b.get("type") == "text":
            texts.append(b.get("text", ""))
        elif b.get("type") == "tool_use":
            calls.append(
                ToolCall(id=b["id"], function={"name": b["name"], "arguments": _dump_args(b.get("input"))})
            )
    return ("".join(texts) if texts else None), (calls or None)


# --------------------------------------------------------------------------- Gemini

_GEMINI_DROP = {"$schema", "additionalProperties", "$id", "$ref", "$defs", "definitions", "title", "default"}


def clean_gemini_schema(schema: Any) -> Any:
    if isinstance(schema, dict):
        out = {}
        for k, v in schema.items():
            if k in _GEMINI_DROP:
                continue
            if k == "properties" and isinstance(v, dict):
                out[k] = {pk: clean_gemini_schema(pv) for pk, pv in v.items()}
            else:
                out[k] = clean_gemini_schema(v)
        return out
    if isinstance(schema, list):
        return [clean_gemini_schema(v) for v in schema]
    return schema


def openai_tools_to_gemini(tools: list[ToolDef] | None) -> list[dict[str, Any]] | None:
    if not tools:
        return None
    decls = []
    for t in tools:
        d: dict[str, Any] = {"name": t.function.name, "description": t.function.description or ""}
        params = clean_gemini_schema(t.function.parameters or {})
        if params and params.get("properties"):
            d["parameters"] = params
        decls.append(d)
    return [{"functionDeclarations": decls}]


def gemini_tools_to_openai(tools: list[dict[str, Any]]) -> list[ToolDef]:
    out: list[ToolDef] = []
    for group in tools:
        for d in group.get("functionDeclarations", []):
            out.append(
                ToolDef(
                    function=ToolFunction(
                        name=d["name"],
                        description=d.get("description"),
                        parameters=d.get("parameters", {"type": "object", "properties": {}}),
                    )
                )
            )
    return out


def tool_choice_to_gemini(choice: str | dict[str, Any] | None) -> dict[str, Any] | None:
    if choice is None:
        return None
    if isinstance(choice, str):
        mode = {"auto": "AUTO", "required": "ANY", "none": "NONE"}.get(choice)
        return {"functionCallingConfig": {"mode": mode}} if mode else None
    name = (choice.get("function") or {}).get("name") or choice.get("name")
    if name:
        return {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": [name]}}
    return None


def _gemini_user_parts(content: str | list[ContentPart] | None) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for p in _parts(content):
        if p.type == "text" and p.text:
            parts.append({"text": p.text})
        elif p.type == "image_url":
            url = _image_url(p)
            m = _DATA_URL.match(url)
            if m:
                parts.append({"inlineData": {"mimeType": m.group(1), "data": m.group(2)}})
            else:
                parts.append({"fileData": {"fileUri": url, "mimeType": "image/*"}})
    return parts


def messages_to_gemini(
    messages: list[ChatMessage],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    system_parts: list[str] = []
    contents: list[dict[str, Any]] = []
    call_names: dict[str, str] = {}

    def push(role: str, parts: list[dict[str, Any]]) -> None:
        if not parts:
            return
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": role, "parts": list(parts)})

    for m in messages:
        if m.role == "system":
            t = text_of(m.content)
            if t:
                system_parts.append(t)
        elif m.role == "user":
            push("user", _gemini_user_parts(m.content))
        elif m.role == "assistant":
            parts = _gemini_user_parts(m.content)
            for tc in m.tool_calls or []:
                name = tc.function.get("name", "")
                call_names[tc.id] = name
                parts.append({"functionCall": {"name": name, "args": _parse_args(tc.function.get("arguments"))}})
            push("model", parts)
        elif m.role == "tool":
            name = m.name or call_names.get(m.tool_call_id or "", "") or "tool"
            raw = text_of(m.content)
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = raw
            response = parsed if isinstance(parsed, dict) else {"result": parsed}
            push("user", [{"functionResponse": {"name": name, "response": response}}])
    system = {"parts": [{"text": "\n\n".join(system_parts)}]} if system_parts else None
    return system, contents


def gemini_parts_to_openai(parts: list[dict[str, Any]], id_prefix: str = "call_") -> tuple[str | None, list[ToolCall] | None]:
    texts: list[str] = []
    calls: list[ToolCall] = []
    for p in parts or []:
        if "text" in p and not p.get("thought"):
            texts.append(p["text"])
        elif "functionCall" in p:
            fc = p["functionCall"]
            calls.append(
                ToolCall(
                    id=f"{id_prefix}{len(calls)}",
                    function={"name": fc.get("name", ""), "arguments": _dump_args(fc.get("args"))},
                )
            )
    return ("".join(texts) if texts else None), (calls or None)
