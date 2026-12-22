"""UC53: pick the schema that applies to a request, check model output, build repair prompts."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from ..contracts.chat import ChatCompletionRequest, ChatMessage
from ..contracts.policy import ResponseValidationPolicy
from .jsonschema import validate_json

REPAIR_MARKER = "[gateway-repair]"
_FENCE = re.compile(r"^\s*```(?:json|JSON)?\s*\n?(.*?)\n?```\s*$", re.S)
_SUMMARY_ERRORS = 5


@dataclass(frozen=True)
class ValidationSpec:
    schema: dict[str, Any]  # {} = "any valid JSON"
    max_repairs: int
    on_fail: str  # "error" | "pass"
    source: str  # "request" | "response_format" | "policy"
    explicit: bool  # True when the caller asked for it (gateway.response_schema)


def resolve_spec(req: ChatCompletionRequest,
                 policy: ResponseValidationPolicy | None) -> ValidationSpec | None:
    """Precedence: gateway.response_schema > response_format json_schema > tenant policy."""
    gw = req.gateway
    pol = policy or ResponseValidationPolicy()
    schema: dict[str, Any] | None = None
    source = ""
    explicit = False
    if gw is not None and gw.response_schema is not None:
        schema, source, explicit = gw.response_schema, "request", True
    else:
        rf = req.response_format or {}
        if rf.get("type") == "json_schema":
            js = rf.get("json_schema") or {}
            sch = js.get("schema") if isinstance(js, dict) else None
            if isinstance(sch, dict):
                schema, source = sch, "response_format"
    if schema is None and pol.enabled:
        schema, source = (pol.json_schema or {}), "policy"
    if schema is None:
        return None
    repairs = pol.max_repairs
    if gw is not None and gw.max_repairs is not None:
        repairs = gw.max_repairs
    on_fail = pol.on_fail
    if gw is not None and gw.on_validation_fail is not None:
        on_fail = gw.on_validation_fail
    return ValidationSpec(schema, repairs, on_fail, source, explicit)


def extract_json_text(text: str) -> str:
    """Strip a surrounding markdown code fence (a very common model habit)."""
    m = _FENCE.match(text or "")
    return m.group(1).strip() if m else (text or "").strip()


def check_schema_output(text: str | None, schema: dict[str, Any]) -> tuple[list[str], str]:
    """Returns (errors, normalized_text). errors empty = valid."""
    if text is None or not text.strip():
        return ["$: response is empty (expected JSON)"], text or ""
    body = extract_json_text(text)
    try:
        value = json.loads(body)
    except ValueError as e:
        return [f"$: response is not valid JSON ({str(e)[:80]})"], text
    return validate_json(value, schema), body


def summarize(errors: list[str]) -> str:
    shown = errors[:_SUMMARY_ERRORS]
    more = len(errors) - len(shown)
    return "; ".join(shown) + (f"; (+{more} more)" if more > 0 else "")


def build_repair_messages(bad_output: str, errors: list[str],
                          schema: dict[str, Any]) -> list[ChatMessage]:
    prompt = (
        f"{REPAIR_MARKER} Your previous reply did not satisfy the required output format: "
        f"{summarize(errors)}. Reply again with ONLY a JSON document, no prose and no code "
        "fences" + (f", valid against this JSON Schema: {json.dumps(schema)[:4000]}"
                    if schema else "") + ".")
    return [ChatMessage(role="assistant", content=bad_output[:8000]),
            ChatMessage(role="user", content=prompt)]
