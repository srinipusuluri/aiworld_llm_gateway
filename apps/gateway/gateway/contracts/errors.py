"""C3 error envelope and GatewayError."""
from __future__ import annotations

from pydantic import BaseModel


class ErrorBody(BaseModel):
    message: str
    type: str
    code: str
    param: str | None = None
    request_id: str | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorBody


# code -> (status, type)
ERROR_CODES: dict[str, tuple[int, str]] = {
    "invalid_request": (400, "invalid_request_error"),
    "capability_not_supported": (400, "invalid_request_error"),
    "context_length_exceeded": (400, "invalid_request_error"),
    "content_policy_violation": (400, "invalid_request_error"),
    "pii_blocked": (400, "invalid_request_error"),
    "template_not_found": (400, "invalid_request_error"),
    "missing_credentials": (401, "authentication_error"),
    "invalid_api_key": (401, "authentication_error"),
    "key_revoked": (401, "authentication_error"),
    "key_expired": (401, "authentication_error"),
    "invalid_token": (401, "authentication_error"),
    "ambiguous_credentials": (401, "authentication_error"),
    "permission_denied": (403, "permission_error"),
    "model_not_allowed": (403, "permission_error"),
    "tenant_access_denied": (403, "permission_error"),
    "model_not_found": (404, "not_found_error"),
    "not_found": (404, "not_found_error"),
    "rate_limit_exceeded": (429, "rate_limit_error"),
    "quota_exceeded": (429, "rate_limit_error"),
    # F5 limits & safety controls
    "call_quota_exceeded": (429, "rate_limit_error"),
    "token_rate_exceeded": (429, "rate_limit_error"),
    "spend_cap_exceeded": (429, "rate_limit_error"),
    "concurrency_limit_exceeded": (429, "rate_limit_error"),
    "run_limit_exceeded": (429, "rate_limit_error"),
    "loop_detected": (429, "rate_limit_error"),
    "consumer_circuit_open": (429, "rate_limit_error"),
    "request_too_large": (400, "invalid_request_error"),
    "bulk_limit_exceeded": (400, "invalid_request_error"),
    "service_paused": (503, "api_error"),
    "provider_error": (502, "api_error"),
    "response_validation_failed": (502, "api_error"),
    "all_providers_unavailable": (503, "api_error"),
    "upstream_timeout": (504, "api_error"),
    "internal_error": (500, "api_error"),
    "tool_error": (502, "api_error"),
    "tool_timeout": (504, "api_error"),
    "approval_invalid": (403, "permission_error"),
    "ssrf_blocked": (403, "permission_error"),
}


class GatewayError(Exception):
    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        status: int | None = None,
        type: str | None = None,  # noqa: A002
        headers: dict[str, str] | None = None,
    ) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"unknown gateway error code: {code!r}")
        default_status, default_type = ERROR_CODES[code]
        self.code = code
        self.status = status if status is not None else default_status
        self.type = type or default_type
        self.message = message or code.replace("_", " ")
        self.headers = headers or {}
        super().__init__(self.message)

    def envelope(self, request_id: str | None = None) -> dict:
        return ErrorEnvelope(
            error=ErrorBody(
                message=self.message, type=self.type, code=self.code, request_id=request_id
            )
        ).model_dump()
