"""POST /auth/token, GET /auth/me (C8)."""
from __future__ import annotations

import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from ..auth.dependencies import AdminCredentialVerifier, admin_authenticator, get_current_identity
from ..auth.jwt_tokens import issue_token
from ..contracts.admin import TokenRequest, TokenResponse
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..storage.seed import PLATFORM_TENANT_ID

router = APIRouter(prefix="/auth", tags=["auth"])

ADMIN_TENANT = PLATFORM_TENANT_ID
IP_LIMIT_FACTOR = 3  # per-IP ceiling across usernames = factor x per-(IP, username) limit


def client_ip(request: Request) -> str:
    """Client address. X-Forwarded-For is trusted ONLY when TRUSTED_PROXY_HOPS > 0 (default 1
    on Vercel, 0 elsewhere) and then the Nth entry from the right is used, because every
    trusted proxy appends the address it saw; anything left of that is client-controlled."""
    hops = request.app.state.settings.effective_trusted_proxy_hops
    if hops > 0:
        parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",")
                 if p.strip()]
        if len(parts) >= hops:
            return parts[-hops]
    return request.client.host if request.client else "unknown"


async def _throttle(request: Request, username: str) -> None:
    st = request.app.state
    limit = st.settings.auth_rate_limit_per_min
    ip = client_ip(request)
    user_digest = hashlib.sha256(username.lower().encode()).hexdigest()[:32]
    for ident, lim in ((f"{ip}:{user_digest}", limit), (ip, limit * IP_LIMIT_FACTOR)):
        res = await st.rate_limiter.hit("auth_token", ident, lim, 60)
        if not res.allowed:
            raise GatewayError(
                "rate_limit_exceeded", "Too many login attempts; try again later",
                headers={"Retry-After": str(res.reset_s), **res.headers()})


@router.post("/token", response_model=TokenResponse)
async def token(
    body: TokenRequest, request: Request,
    verifier: Annotated[AdminCredentialVerifier, Depends(admin_authenticator)],
) -> TokenResponse:
    await _throttle(request, body.username)
    if not await verifier.verify(body.username, body.password):
        raise GatewayError("invalid_token", "Invalid username or password", status=401)
    identity = Identity(
        subject=body.username, user_id=body.username, tenant_id=ADMIN_TENANT,
        roles=frozenset({"platform_admin"}), auth_method="jwt",
    )
    tok, expires_in = issue_token(identity, request.app.state.settings)
    return TokenResponse(access_token=tok, expires_in=expires_in, identity=identity)


@router.get("/me", response_model=Identity)
async def me(identity: Annotated[Identity, Depends(get_current_identity)]) -> Identity:
    return identity
