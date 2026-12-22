"""/admin/api-keys (C8). The secret is returned exactly once (create/rotate)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from ..auth.api_keys import generate_api_key, hash_api_key, key_prefix
from ..authz import ROLE_PERMISSIONS, require
from ..contracts.admin import (
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyOut,
    ApiKeyRecord,
    Page,
    UsageSummary,
)
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..core.ids import new_id
from ..storage.seed import PLATFORM_TENANT_ID
from .admin_common import (
    CursorQ,
    LimitQ,
    invalid,
    log_action,
    need_tenant,
    not_found,
    paged,
    scope,
    store_of,
)

router = APIRouter(tags=["admin:api-keys"])

KeysAdmin = Annotated[Identity, Depends(require("keys:manage"))]
UsageReader = Annotated[Identity, Depends(require("keys:manage"))]


def grantable_roles(identity: Identity) -> set[str]:
    """Roles the caller may put on a key: platform_admin any; others only roles whose
    permissions are a subset of their own (never platform_admin)."""
    if "platform_admin" in identity.roles:
        return set(ROLE_PERMISSIONS)
    mine: set[str] = set()
    for r in identity.roles:
        mine |= ROLE_PERMISSIONS.get(r, frozenset())
    return {r for r, perms in ROLE_PERMISSIONS.items()
            if r != "platform_admin" and perms <= mine}


def _mint(request: Request, *, name: str, tenant_id: str, application_id: str | None,
          roles: list[str], expires_at: datetime | None, created_by: str
          ) -> tuple[ApiKeyRecord, str]:
    raw = generate_api_key()
    pepper = request.app.state.settings.effective_pepper
    rec = ApiKeyRecord(
        id=new_id("key"), name=name, tenant_id=tenant_id, application_id=application_id,
        key_prefix=key_prefix(raw), roles=roles, status="active",
        created_at=datetime.now(UTC), expires_at=expires_at,
        key_hash=hash_api_key(raw, pepper), created_by=created_by)
    return rec, raw


@router.post("/api-keys", response_model=ApiKeyCreated, status_code=201)
async def create_key(body: ApiKeyCreate, request: Request, identity: KeysAdmin):
    if not body.name.strip():
        raise invalid("name is required")
    if body.expires_in_days is not None and not 1 <= body.expires_in_days <= 3650:
        raise invalid("expires_in_days must be between 1 and 3650")
    roles = list(dict.fromkeys(body.roles or ["app"]))
    unknown = [r for r in roles if r not in ROLE_PERMISSIONS]
    if unknown:
        raise invalid(f"unknown role(s): {', '.join(unknown)}")
    forbidden = [r for r in roles if r not in grantable_roles(identity)]
    if forbidden:
        raise GatewayError(
            "permission_denied", f"Cannot grant role(s) above your privileges: "
            f"{', '.join(forbidden)}")
    tid = await need_tenant(request, identity, body.tenant_id)
    if "platform_admin" in roles and tid != PLATFORM_TENANT_ID:
        raise invalid("platform_admin keys may only be bound to the 'platform' tenant")
    st = store_of(request)
    if await st.applications.get(body.application_id, tid) is None:
        raise not_found("Application")
    expires = (datetime.now(UTC) + timedelta(days=body.expires_in_days)
               if body.expires_in_days else None)
    rec, raw = _mint(request, name=body.name.strip(), tenant_id=tid,
                     application_id=body.application_id, roles=roles, expires_at=expires,
                     created_by=identity.subject)
    await st.api_keys.create(rec)
    await log_action(request, identity, "keys:create", f"api_key:{rec.id}")
    return ApiKeyCreated(key=rec.to_out(), secret=raw)


@router.get("/api-keys", response_model=Page[ApiKeyOut])
async def list_keys(
    request: Request, identity: KeysAdmin, tenant_id: str | None = None,
    status: Literal["active", "revoked", "expired"] | None = None,
    limit: LimitQ = 50, cursor: CursorQ = None,
):
    tid = await scope(request, identity, tenant_id)
    items, nxt = await paged(store_of(request).api_keys.list(tid, limit, cursor, status))
    return Page[ApiKeyOut](items=[k.to_out() for k in items], next_cursor=nxt)


def _require_may_manage(identity: Identity, rec: ApiKeyRecord) -> None:
    """A caller may rotate/revoke only keys whose roles they could grant themselves."""
    if not set(rec.roles) <= grantable_roles(identity):
        raise GatewayError(
            "permission_denied", "Cannot manage a key holding roles above your privileges")


async def _get_key(request: Request, identity: Identity, key_id: str) -> ApiKeyRecord:
    tid = await scope(request, identity, None)
    rec = await store_of(request).api_keys.get(key_id, tid)
    if rec is None:  # also covers other-tenant keys: indistinguishable from missing
        raise not_found("API key")
    return rec


@router.post("/api-keys/{key_id}/rotate", response_model=ApiKeyCreated)
async def rotate_key(key_id: str, request: Request, identity: KeysAdmin):
    old = await _get_key(request, identity, key_id)
    if old.status != "active" or old.revoked_at is not None:
        raise invalid("only an active key can be rotated")
    _require_may_manage(identity, old)
    st = store_of(request)
    rec, raw = _mint(request, name=old.name, tenant_id=old.tenant_id,
                     application_id=old.application_id, roles=list(old.roles),
                     expires_at=old.expires_at, created_by=identity.subject)
    await st.api_keys.create(rec)
    await st.api_keys.update_status(old.id, old.tenant_id, "revoked", datetime.now(UTC))
    await log_action(request, identity, "keys:rotate", f"api_key:{old.id}->{rec.id}")
    return ApiKeyCreated(key=rec.to_out(), secret=raw)


@router.delete("/api-keys/{key_id}", response_model=ApiKeyOut)
async def revoke_key(key_id: str, request: Request, identity: KeysAdmin):
    rec = await _get_key(request, identity, key_id)
    _require_may_manage(identity, rec)
    if rec.status != "revoked":
        rec = await store_of(request).api_keys.update_status(
            rec.id, rec.tenant_id, "revoked", datetime.now(UTC))
    await log_action(request, identity, "keys:revoke", f"api_key:{key_id}")
    return rec.to_out()


@router.get("/api-keys/{key_id}/usage", response_model=UsageSummary, response_model_by_alias=True)
async def key_usage(key_id: str, request: Request, identity: UsageReader,
                    days: Annotated[int, Query(ge=1, le=90)] = 7):
    rec = await _get_key(request, identity, key_id)
    end = datetime.now(UTC)
    return await store_of(request).logs.usage_summary(
        rec.tenant_id, end - timedelta(days=days), end, "day", api_key_id=rec.id)
