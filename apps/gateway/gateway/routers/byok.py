"""UC56 BYOK admin API (/admin/byok/*): per-tenant provider keys, encrypted at rest.

Keys are write-only: responses carry only provider, label, masked last4, key id and status.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from ..authz import require
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..core.ids import new_id
from ..providers.azure_openai import valid_resource
from ..security import byok as byok_rt
from ..security.crypto import CryptoError, get_keyring
from .admin_common import invalid, log_action, need_tenant, not_found, store_of

router = APIRouter(prefix="/admin/byok", tags=["admin:byok"])
Manager = Annotated[Identity, Depends(require("byok:manage"))]
TenantQ = Annotated[str | None, Query(alias="tenant_id")]


class KeyIn(BaseModel):
    api_key: str = Field(min_length=8, max_length=4096)  # write-only
    label: str = Field("", max_length=200)
    extra: dict[str, str] = Field(default_factory=dict,
                                  description="non-secret: azure_openai resource/api_version")


class KeyOut(BaseModel):
    tenant_id: str
    provider: str
    label: str
    masked: str
    key_id: str
    status: str
    extra: dict[str, Any] = {}
    created_at: datetime
    updated_at: datetime
    rotated_at: datetime | None = None


class StatusIn(BaseModel):
    status: str = Field(pattern="^(active|disabled)$")


def _out(row: dict[str, Any]) -> KeyOut:
    return KeyOut(
        tenant_id=row["tenant_id"], provider=row["provider"], label=row["label"] or "",
        masked=f"****{row['last4']}" if row["last4"] else "****", key_id=row["key_id"],
        status=row["status"], extra=row["extra"] or {}, created_at=row["created_at"],
        updated_at=row["updated_at"], rotated_at=row["rotated_at"])


def _ring():
    try:
        return get_keyring()
    except CryptoError:
        raise GatewayError("service_paused",
                           "BYOK is disabled: GATEWAY_MASTER_KEY is not configured") from None


def _check_provider(provider: str, extra: dict[str, str]) -> dict[str, str]:
    if provider not in byok_rt.BYOK_PROVIDERS:
        raise invalid(f"BYOK is supported for: {', '.join(byok_rt.BYOK_PROVIDERS)}")
    clean: dict[str, str] = {}
    if provider == "azure_openai":
        if not valid_resource(extra.get("resource")):
            raise invalid("azure_openai requires extra.resource (the Azure resource name)")
        clean["resource"] = extra["resource"]
        if extra.get("api_version"):
            v = extra["api_version"]
            if len(v) > 32 or not all(ch.isalnum() or ch in "-." for ch in v):
                raise invalid("invalid api_version")
            clean["api_version"] = v
    return clean


@router.get("/keys", response_model=list[KeyOut])
async def list_keys(request: Request, identity: Manager, tenant: TenantQ = None):
    tid = await need_tenant(request, identity, tenant)
    return [_out(r) for r in await store_of(request).byok.list(tid)]


@router.get("/keys/{provider}", response_model=KeyOut)
async def get_key(provider: str, request: Request, identity: Manager, tenant: TenantQ = None):
    tid = await need_tenant(request, identity, tenant)
    row = await store_of(request).byok.get(tid, provider)
    if row is None:
        raise not_found("Provider key")
    return _out(row)


@router.put("/keys/{provider}", response_model=KeyOut)
async def put_key(provider: str, body: KeyIn, request: Request, identity: Manager,
                  tenant: TenantQ = None):
    tid = await need_tenant(request, identity, tenant)
    extra = _check_provider(provider, body.extra)
    ring = _ring()
    token = ring.encrypt(body.api_key, byok_rt.aad_for(tid, provider))
    row = await store_of(request).byok.upsert(
        id=new_id("bk"), tenant_id=tid, provider=provider, label=body.label,
        ciphertext=token, key_id=ring.active, last4=body.api_key[-4:] if len(body.api_key) >= 12
        else "", extra=extra, created_by=identity.subject)
    byok_rt.invalidate(tid)
    await log_action(request, identity, "byok:put", f"byok:{tid}:{provider}")
    return _out(row)


@router.patch("/keys/{provider}", response_model=KeyOut)
async def set_status(provider: str, body: StatusIn, request: Request, identity: Manager,
                     tenant: TenantQ = None):
    tid = await need_tenant(request, identity, tenant)
    repo = store_of(request).byok
    if not await repo.set_status(tid, provider, body.status):
        raise not_found("Provider key")
    byok_rt.invalidate(tid)
    await log_action(request, identity, f"byok:{body.status}", f"byok:{tid}:{provider}")
    return _out(await repo.get(tid, provider))


@router.delete("/keys/{provider}", status_code=204)
async def delete_key(provider: str, request: Request, identity: Manager,
                     tenant: TenantQ = None):
    tid = await need_tenant(request, identity, tenant)
    if not await store_of(request).byok.delete(tid, provider):
        raise not_found("Provider key")
    byok_rt.invalidate(tid)
    await log_action(request, identity, "byok:delete", f"byok:{tid}:{provider}")


@router.post("/rotate-master")
async def rotate_master(request: Request, identity: Manager, tenant: TenantQ = None):
    """Re-seal stored keys under the active master key (after adding a new GATEWAY_MASTER_KEY
    and keeping the old one in GATEWAY_MASTER_KEYS_PREVIOUS). Platform admins may omit
    tenant_id to cover all tenants."""
    tid = await need_tenant(request, identity, tenant) if tenant or \
        "platform_admin" not in identity.roles else None
    ring = _ring()
    repo = store_of(request).byok
    done = skipped = failed = 0
    for r in await repo.list(tid):
        if not ring.needs_rotation(r["ciphertext"]):
            skipped += 1
            continue
        aad = byok_rt.aad_for(r["tenant_id"], r["provider"])
        try:
            new = ring.reencrypt(r["ciphertext"], aad)
        except CryptoError:
            failed += 1
            continue
        await repo.reseal(r["tenant_id"], r["provider"], new, ring.active)
        done += 1
    byok_rt.invalidate(tid)
    await log_action(request, identity, "byok:rotate-master", f"byok:{tid or '*'}")
    return {"rotated": done, "already_current": skipped, "failed": failed,
            "active_key_id": ring.active}
