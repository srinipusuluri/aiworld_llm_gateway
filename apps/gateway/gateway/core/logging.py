"""Structured JSON logging helpers.

Rules: never log request/response headers or bodies, prompts, completions or secrets. Only
pass small scalar metadata (ids, status, durations, counts). `log_event` additionally scrubs
any field whose name looks sensitive, as a safety net.
"""
from __future__ import annotations

import json
import logging
import sys
import time
from typing import Any

_SENSITIVE = ("authorization", "api_key", "apikey", "secret", "password", "token", "cookie",
              "header", "body", "prompt", "content", "message", "credential")
_MAX_VALUE = 300


def _clean(key: str, value: Any) -> Any:
    k = key.lower()
    if any(s in k for s in _SENSITIVE) and k not in ("input_tokens", "output_tokens",
                                                      "total_tokens", "max_tokens"):
        return "[redacted]"
    if isinstance(value, str) and len(value) > _MAX_VALUE:
        return value[:_MAX_VALUE] + "..."
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return str(value)[:_MAX_VALUE]


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + "Z",
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            out.update(fields)
        if record.exc_info and record.exc_info[0] is not None:
            out["exc_type"] = record.exc_info[0].__name__  # never the message/stack (leaks)
        return json.dumps(out, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Idempotently install the JSON handler on the 'gateway' logger namespace."""
    root = logging.getLogger("gateway")
    root.setLevel(level.upper())
    if not any(getattr(h, "_gw_json", False) for h in root.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonFormatter())
        handler._gw_json = True  # type: ignore[attr-defined]
        root.addHandler(handler)
        root.propagate = False


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields: Any) -> None:
    safe = {k: _clean(k, v) for k, v in fields.items()}
    logger.log(level, event, extra={"fields": safe})
