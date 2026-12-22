"""Shared helpers for the admin control-plane routers (C8).

Tenant-scoping conventions (documented choice):
  * Routes that take a tenant in the *path or query/body* (``/tenants/{id}/...``,
    ``?tenant_id=``) resolve it with ``authz.resolve_tenant``: a non-platform-admin naming
    another tenant gets 403 ``tenant_access_denied`` (audited).
  * Single-item lookups by resource id (keys, applications, policies, logs, templates)
    are filtered by the caller's tenant in the store, so a resource owned by another
    tenant is indistinguishable from a missing one: 404 ``not_found`` (never leaks
    existence).
"""
from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import Query, Request

from .. import deps
from ..authz import audit, resolve_tenant
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..core.ids import new_id

LimitQ = Annotated[int, Query(ge=1, le=200)]
CursorQ = Annotated[str | None, Query()]

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")


def rid(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def store_of(request: Request):
    return request.app.state.store


def not_found(what: str) -> GatewayError:
    return GatewayError("not_found", f"{what} not found")


def conflict(what: str) -> GatewayError:
    return GatewayError("invalid_request", f"{what} already exists", status=409)


def invalid(msg: str) -> GatewayError:
    return GatewayError("invalid_request", msg)


async def scope(request: Request, identity: Identity, requested: str | None) -> str | None:
    """Tenant filter for the request (None = all tenants, platform_admin only)."""
    return await resolve_tenant(identity, requested, store=store_of(request),
                                request_id=rid(request))


async def need_tenant(request: Request, identity: Identity, requested: str | None) -> str:
    tid = await scope(request, identity, requested)
    if tid is None:
        raise invalid("tenant_id is required")
    return tid


async def ensure_tenant(request: Request, tenant_id: str):
    t = await store_of(request).tenants.get(tenant_id)
    if t is None:
        raise not_found("Tenant")
    return t


async def paged(coro) -> tuple[list[Any], str | None]:
    try:
        return await coro
    except ValueError as exc:  # malformed cursor from the store
        raise invalid("invalid cursor") from exc


async def log_action(request: Request, identity: Identity, action: str, resource: str) -> None:
    await audit(store_of(request), identity, action, resource, "allow", rid(request))
    try:  # G4: every policy/config save path creates an immutable version row
        from ..config_mgmt.core import on_admin_action
        await on_admin_action(request, identity, action, resource)
    except Exception:  # noqa: BLE001  (versioning must never break the save itself)
        import logging
        logging.getLogger("gateway.config_mgmt").exception("config versioning failed")


def make_id(prefix: str, supplied: str | None) -> str:
    if supplied is None:
        return new_id(prefix)
    if not _ID_RE.match(supplied):
        raise invalid("id must match ^[a-z0-9][a-z0-9_-]{1,62}$")
    return supplied


def _shared(request: Request, getter: str, attr: str, build):
    fn = getattr(deps, getter, None)
    if fn is not None:
        return fn(request)
    st = request.app.state
    obj = getattr(st, attr, None)
    if obj is None:
        obj = build(st)
        setattr(st, attr, obj)
    return obj


def get_registry(request: Request):
    from ..routing.registry import ModelRegistry
    return _shared(request, "get_registry", "registry", lambda st: ModelRegistry(st.store))


def get_breaker(request: Request):
    from ..resilience.circuit_breaker import CircuitBreaker
    return _shared(request, "get_breaker", "breaker", lambda st: CircuitBreaker(st.kv))


def get_router(request: Request):
    from ..routing.router import ModelRouter
    return _shared(
        request, "get_router", "router",
        lambda st: ModelRouter(get_registry(request), st.providers, get_breaker(request),
                               st.settings))
