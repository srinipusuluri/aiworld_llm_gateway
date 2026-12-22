"""Aggregated admin control-plane router: `app.include_router(admin.router)`."""
from __future__ import annotations

from fastapi import APIRouter

from . import admin_keys, admin_models, admin_observability, admin_policies, admin_tenants

router = APIRouter(prefix="/admin")
for _r in (admin_tenants.router, admin_keys.router, admin_models.router,
           admin_policies.router, admin_observability.router):
    router.include_router(_r)
