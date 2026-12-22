"""/admin/tenants and applications (C8)."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from ..authz import require
from ..contracts.admin import Page
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..contracts.policy import GuardrailPolicy
from ..contracts.registry import Application, Tenant, TenantSettings
from .admin_common import (
    CursorQ,
    LimitQ,
    conflict,
    ensure_tenant,
    log_action,
    make_id,
    not_found,
    paged,
    scope,
    store_of,
)

router = APIRouter(tags=["admin:tenants"])

TenantsAdmin = Annotated[Identity, Depends(require("tenants:manage"))]
AppsAdmin = Annotated[Identity, Depends(require("applications:manage"))]


class TenantCreate(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    settings: TenantSettings = Field(default_factory=TenantSettings)


class TenantPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    status: Literal["active", "suspended"] | None = None
    settings: TenantSettings | None = None


class ApplicationCreate(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    allowed_models: list[str] = Field(default_factory=lambda: ["*"])
    locked_models: bool = False  # platform_admin only


class ApplicationPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    allowed_models: list[str] | None = None
    status: Literal["active", "disabled"] | None = None
    locked_models: bool | None = None  # platform_admin only


@router.get("/tenants", response_model=Page[Tenant])
async def list_tenants(request: Request, _: TenantsAdmin, limit: LimitQ = 50,
                       cursor: CursorQ = None):
    items, nxt = await paged(store_of(request).tenants.list(limit, cursor))
    return Page[Tenant](items=items, next_cursor=nxt)


@router.post("/tenants", response_model=Tenant, status_code=201)
async def create_tenant(body: TenantCreate, request: Request, identity: TenantsAdmin):
    st = store_of(request)
    tid = make_id("ten", body.id)
    if await st.tenants.get(tid) is not None:
        raise conflict("Tenant")
    tenant = await st.tenants.create(Tenant(
        id=tid, name=body.name, settings=body.settings, created_at=datetime.now(UTC)))
    await st.guardrails.put(GuardrailPolicy(tenant_id=tid))
    await log_action(request, identity, "tenants:create", f"tenant:{tid}")
    return tenant


@router.get("/tenants/{tenant_id}", response_model=Tenant)
async def get_tenant(tenant_id: str, request: Request, identity: AppsAdmin):
    tid = await scope(request, identity, tenant_id)
    return await ensure_tenant(request, tid or tenant_id)


@router.patch("/tenants/{tenant_id}", response_model=Tenant)
async def patch_tenant(tenant_id: str, body: TenantPatch, request: Request,
                       identity: TenantsAdmin):
    await ensure_tenant(request, tenant_id)
    fields = body.model_dump(exclude_none=True, exclude={"settings"})
    if body.settings is not None:
        fields["settings"] = body.settings
    updated = await store_of(request).tenants.update(tenant_id, **fields)
    await log_action(request, identity, "tenants:update", f"tenant:{tenant_id}")
    return updated


@router.get("/tenants/{tenant_id}/applications", response_model=Page[Application])
async def list_applications(tenant_id: str, request: Request, identity: AppsAdmin,
                            limit: LimitQ = 50, cursor: CursorQ = None):
    tid = await scope(request, identity, tenant_id) or tenant_id
    await ensure_tenant(request, tid)
    items, nxt = await paged(store_of(request).applications.list(tid, limit, cursor))
    return Page[Application](items=items, next_cursor=nxt)


@router.post("/tenants/{tenant_id}/applications", response_model=Application,
             status_code=201)
async def create_application(tenant_id: str, body: ApplicationCreate, request: Request,
                             identity: AppsAdmin):
    tid = await scope(request, identity, tenant_id) or tenant_id
    await ensure_tenant(request, tid)
    st = store_of(request)
    aid = make_id("app", body.id)
    if body.locked_models and "platform_admin" not in identity.roles:
        raise GatewayError("permission_denied", "Only a platform admin can lock allowed_models")
    if await st.applications.get(aid, None) is not None:
        raise conflict("Application")
    app = await st.applications.create(Application(
        id=aid, tenant_id=tid, name=body.name, allowed_models=body.allowed_models,
        locked_models=body.locked_models, created_at=datetime.now(UTC)))
    await log_action(request, identity, "applications:create", f"application:{aid}")
    return app


@router.patch("/applications/{application_id}", response_model=Application)
async def patch_application(application_id: str, body: ApplicationPatch, request: Request,
                            identity: AppsAdmin):
    tid = await scope(request, identity, None)
    st = store_of(request)
    existing = await st.applications.get(application_id, tid)
    if existing is None:
        raise not_found("Application")
    if "platform_admin" not in identity.roles:
        if body.locked_models is not None and body.locked_models != existing.locked_models:
            raise GatewayError("permission_denied",
                               "Only a platform admin can change locked_models")
        if existing.locked_models and body.allowed_models is not None \
                and body.allowed_models != existing.allowed_models:
            raise GatewayError(
                "permission_denied",
                "allowed_models is locked by the platform and cannot be changed by a tenant "
                "admin")
    updated = await st.applications.update(
        application_id, tid, **body.model_dump(exclude_none=True))
    await log_action(request, identity, "applications:update", f"application:{application_id}")
    return updated
