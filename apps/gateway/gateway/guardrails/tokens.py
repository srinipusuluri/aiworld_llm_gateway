"""Cheap token estimation (no tokenizer dependency)."""
from __future__ import annotations

import json
import math
from typing import Any

_IMAGE_TOKENS = 85


def _get(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def _dump(obj: Any) -> Any:
    return obj.model_dump(exclude_none=True) if hasattr(obj, "model_dump") else obj


def message_text(msg: Any) -> str:
    """Concatenated text content of one message (str or text parts)."""
    content = _get(msg, "content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [_get(p, "text") for p in content if _get(p, "type") == "text"]
        return "\n".join(t for t in texts if isinstance(t, str))
    return ""


def estimate_tokens(msgs: list[Any], tools: list[Any] | None = None) -> int:
    total = 0
    for m in msgs:
        chars = len(message_text(m))
        content = _get(m, "content")
        extra = 0
        if isinstance(content, list):
            extra = sum(_IMAGE_TOKENS for p in content if _get(p, "type") == "image_url")
        for tc in _get(m, "tool_calls") or []:
            chars += len(json.dumps(_dump(tc), default=str))
        total += math.ceil(chars / 4) + 4 + extra
    if tools:
        total += math.ceil(len(json.dumps([_dump(t) for t in tools], default=str)) / 4)
    return total
