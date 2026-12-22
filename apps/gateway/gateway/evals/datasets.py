"""Dataset import helpers (JSON items and JSONL)."""
from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from ..contracts.errors import GatewayError
from .models import MAX_ITEMS, DatasetItem

MAX_JSONL_BYTES = 4_000_000


def _bad(msg: str) -> GatewayError:
    return GatewayError("invalid_request", msg)


def _shape(obj: Any) -> Any:
    """Accept the shorthand {"prompt"|"messages"|"question": ..., "expected"|"answer": ...}."""
    if not isinstance(obj, dict) or "input" in obj:
        return obj
    out = dict(obj)
    for key in ("prompt", "question"):
        if key in out:
            out["input"] = out.pop(key)
            break
    else:
        if "messages" in out:
            out["input"] = {"messages": out.pop("messages")}
    if "answer" in out and "expected" not in out:
        out["expected"] = out.pop("answer")
    return out


def parse_items(raw: list[Any]) -> list[DatasetItem]:
    items = []
    for n, obj in enumerate(raw, 1):
        try:
            items.append(DatasetItem.model_validate(_shape(obj)))
        except ValidationError as e:
            first = e.errors()[0]
            raise _bad(f"items[{n - 1}]: {first['msg']}") from None
    return items


def parse_jsonl(text: str) -> list[DatasetItem]:
    if len(text.encode()) > MAX_JSONL_BYTES:
        raise _bad("jsonl too large")
    items: list[DatasetItem] = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            raise _bad(f"jsonl line {n}: invalid JSON") from None
        try:
            items.append(DatasetItem.model_validate(_shape(obj)))
        except ValidationError as e:
            raise _bad(f"jsonl line {n}: {e.errors()[0]['msg']}") from None
        if len(items) > MAX_ITEMS:
            raise _bad(f"at most {MAX_ITEMS} items per dataset")
    return items


def check_cap(items: list[DatasetItem]) -> None:
    if len(items) > MAX_ITEMS:
        raise _bad(f"at most {MAX_ITEMS} items per dataset")
    ids = [i.id for i in items if i.id]
    if len(ids) != len(set(ids)):
        raise _bad("duplicate item ids")
