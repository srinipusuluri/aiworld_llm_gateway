"""LimitError: GatewayError carrying structured `details` (and limit headers)."""
from __future__ import annotations

from typing import Any

from ..contracts.errors import GatewayError


class LimitError(GatewayError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None,
                 retry_after: int | None = None, headers: dict[str, str] | None = None) -> None:
        h: dict[str, str] = {"X-Limit-Code": code}
        if retry_after is not None:
            h["Retry-After"] = str(max(1, int(retry_after)))
        for k, v in (details or {}).items():
            if k in ("scope", "window", "limit", "kind", "value", "max"):
                h[f"X-Limit-{k.title()}"] = str(v)
        h.update(headers or {})
        super().__init__(code, message, headers=h)
        self.details = details or {}

    def envelope(self, request_id: str | None = None) -> dict:
        env = super().envelope(request_id)
        if self.details:
            env["error"]["details"] = self.details
        return env
