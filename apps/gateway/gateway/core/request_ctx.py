"""Per-request values that storage needs but handlers do not pass explicitly."""
from __future__ import annotations

from contextvars import ContextVar

# Caller-supplied X-Request-ID (validated). The internal request_id is always server-made.
client_request_id_var: ContextVar[str | None] = ContextVar("client_request_id", default=None)
