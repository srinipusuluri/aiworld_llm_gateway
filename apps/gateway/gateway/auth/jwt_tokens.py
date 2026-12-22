"""Gateway-issued HS256 JWTs (C7)."""
from __future__ import annotations

import time
from typing import Any

import jwt

from ..config import Settings
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity

REQUIRED = ["exp", "iat", "iss", "aud", "sub", "tenant_id"]


def _secret(settings: Settings) -> str:
    try:
        return settings.effective_jwt_secret
    except Exception as e:  # ConfigError: no secret available
        raise GatewayError("invalid_token", "JWT not configured", status=401) from e


def issue_token(identity: Identity, settings: Settings) -> tuple[str, int]:
    now = int(time.time())
    expires_in = settings.jwt_ttl_minutes * 60
    claims: dict[str, Any] = {
        "sub": identity.subject,
        "tenant_id": identity.tenant_id,
        "roles": sorted(identity.roles),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": now,
        "exp": now + expires_in,
    }
    if identity.user_id:
        claims["user_id"] = identity.user_id
    if identity.application_id:
        claims["application_id"] = identity.application_id
    token = jwt.encode(claims, _secret(settings), algorithm="HS256")
    return token, expires_in


def decode_token(token: str, settings: Settings) -> dict[str, Any]:
    try:
        return jwt.decode(
            token, _secret(settings), algorithms=["HS256"],
            audience=settings.jwt_audience, issuer=settings.jwt_issuer,
            options={"require": REQUIRED},
        )
    except jwt.PyJWTError as e:
        raise GatewayError("invalid_token", "Invalid or expired token") from e


def claims_to_identity(claims: dict[str, Any], method: str = "jwt") -> Identity:
    roles = claims.get("roles") or []
    if isinstance(roles, str):
        roles = [roles]
    tenant = claims.get("tenant_id")
    if not tenant or not isinstance(tenant, str):
        raise GatewayError("invalid_token", "Token missing tenant_id")
    return Identity(
        subject=str(claims["sub"]),
        user_id=claims.get("user_id") or str(claims["sub"]),
        tenant_id=tenant,
        application_id=claims.get("application_id"),
        roles=frozenset(str(r) for r in roles),
        auth_method=method,  # type: ignore[arg-type]
    )
