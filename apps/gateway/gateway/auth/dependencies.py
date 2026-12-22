"""FastAPI auth dependencies implementing C1 credential resolution."""
from __future__ import annotations

import hmac
from typing import Protocol

import httpx
from fastapi import Request

from ..config import Settings
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..deps import ensure_ready
from ..storage.seed import verify_admin_password
from .api_keys import KEY_PREFIX, verify_api_key
from .jwt_tokens import claims_to_identity, decode_token
from .oidc import OIDCVerifier


class AdminCredentialVerifier(Protocol):
    """Satisfied by WP1's seed `verify_admin_password` (wrapped) or a fake in tests."""

    async def verify(self, username: str, password: str) -> bool: ...


class SettingsAdminVerifier:
    """Fallback: compare against ADMIN_USERNAME / ADMIN_PASSWORD settings."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def verify(self, username: str, password: str) -> bool:
        u, p = self.settings.admin_username, self.settings.admin_password
        if not u or not p:
            return False
        ok_u = hmac.compare_digest(username.encode(), u.encode())
        ok_p = hmac.compare_digest(password.encode(), p.encode())
        return ok_u and ok_p


class StoreAdminVerifier:
    """Verifies bootstrapped admins in the Store; falls back to env settings only when the
    store has no admin_users repo."""

    def __init__(self, store, fallback: AdminCredentialVerifier) -> None:
        self.store = store
        self.fallback = fallback

    async def verify(self, username: str, password: str) -> bool:
        if getattr(self.store, "admin_users", None) is None:
            return await self.fallback.verify(username, password)
        return await verify_admin_password(self.store, username, password)


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def get_store(request: Request):
    return request.app.state.store


def admin_authenticator(request: Request) -> AdminCredentialVerifier:
    """Override via app.state.admin_verifier or dependency_overrides."""
    v = getattr(request.app.state, "admin_verifier", None)
    return v or SettingsAdminVerifier(request.app.state.settings)


def _oidc(request: Request) -> OIDCVerifier:
    v = getattr(request.app.state, "oidc_verifier", None)
    if v is None:
        http: httpx.AsyncClient | None = getattr(request.app.state, "http", None)
        v = OIDCVerifier(request.app.state.settings, http)
        request.app.state.oidc_verifier = v
    return v


def _bearer(request: Request) -> str | None:
    h = request.headers.get("authorization")
    if not h:
        return None
    scheme, _, value = h.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        raise GatewayError("invalid_token", "Malformed Authorization header")
    return value.strip()


async def get_current_identity(request: Request) -> Identity:
    await ensure_ready(request.app)
    settings: Settings = request.app.state.settings
    api_key = request.headers.get("x-api-key")
    bearer = _bearer(request)
    if api_key and bearer and not bearer.startswith(KEY_PREFIX):
        raise GatewayError("ambiguous_credentials", "Multiple credentials supplied")
    raw = api_key or (bearer if bearer and bearer.startswith(KEY_PREFIX) else None)

    if raw:
        rec = await verify_api_key(
            raw, request.app.state.store, settings.effective_pepper,
            kv=getattr(request.app.state, "kv", None),
        )
        identity = Identity(
            subject=f"apikey:{rec.id}", tenant_id=rec.tenant_id,
            application_id=rec.application_id, api_key_id=rec.id,
            roles=frozenset(rec.roles), auth_method="api_key",
        )
    elif bearer:
        identity = None
        jwt_err: GatewayError | None = None
        try:
            identity = claims_to_identity(decode_token(bearer, settings), "jwt")
        except GatewayError as e:
            jwt_err = e
        oidc = _oidc(request)
        if identity is None and oidc.enabled:
            identity = await oidc.verify(bearer)
        if identity is None:
            raise jwt_err or GatewayError("invalid_token", "Invalid or expired token")
    else:
        raise GatewayError("missing_credentials", "Missing credentials")

    acting = (request.headers.get("x-gateway-tenant") or "").strip()
    if acting and "platform_admin" in identity.roles and acting != identity.tenant_id:
        store = getattr(request.app.state, "store", None)
        tenants = getattr(store, "tenants", None)
        if tenants is not None and await tenants.get(acting) is None:
            raise GatewayError("invalid_request", "Unknown tenant in X-Gateway-Tenant")
        identity = identity.model_copy(update={"acting_tenant_id": acting})
    from ..security.byok import bind_tenant_keys  # UC56: tenant provider keys for this request
    await bind_tenant_keys(request, identity)
    return identity
