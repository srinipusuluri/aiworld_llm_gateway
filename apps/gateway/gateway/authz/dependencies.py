"""FastAPI authorization dependencies."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request

from ..auth.dependencies import get_current_identity
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from .audit import audit
from .engine import Decision, PolicyEngine


def _rid(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def get_engine(request: Request) -> PolicyEngine:
    st = request.app.state
    return PolicyEngine(st.store, getattr(st, "settings", None))


def require(permission: str) -> Callable[..., Awaitable[Identity]]:
    async def _dep(request: Request,
                   identity: Annotated[Identity, Depends(get_current_identity)]) -> Identity:
        engine = get_engine(request)
        d = engine.check_permission(identity, permission)
        if not d.allowed:
            await audit(request.app.state.store, identity, permission,
                        request.url.path, d, _rid(request))
            raise GatewayError("permission_denied", f"Permission '{permission}' required")
        if identity.acting_tenant_id:  # impersonation is always audited
            await audit(request.app.state.store, identity, permission,
                        request.url.path, d, _rid(request))
        return identity
    return _dep


async def resolve_tenant(identity: Identity, requested_tenant_id: str | None, *,
                         store=None, request_id: str | None = None) -> str | None:
    """C8 tenant scoping. Non-platform-admin: own tenant (cross-tenant => 403
    tenant_access_denied, audited when `store` is given). platform_admin: any tenant id,
    or None meaning all tenants (unless impersonating via X-Gateway-Tenant)."""
    if "platform_admin" in identity.roles:
        if requested_tenant_id is not None:
            return requested_tenant_id
        return identity.acting_tenant_id  # None => all tenants
    own = identity.effective_tenant_id
    if requested_tenant_id is None or requested_tenant_id == own:
        return own
    if store is not None:
        d = Decision(False, f"cross-tenant access to '{requested_tenant_id}' denied")
        await audit(store, identity, "tenant:access", f"tenant:{requested_tenant_id}",
                    d, request_id)
    raise GatewayError("tenant_access_denied", "Access to another tenant is not allowed")
