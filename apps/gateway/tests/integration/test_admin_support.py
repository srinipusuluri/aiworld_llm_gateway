"""Shared fixtures for admin API tests (import into test modules)."""
from __future__ import annotations

import httpx
import pytest
import pytest_asyncio

from gateway.routers import admin as admin_router
from gateway.storage.seed import create_api_key


@pytest.fixture
def admin_app(app):
    """The shared `app` with the admin router attached (idempotent if main.py has it)."""
    if not any(getattr(r, "path", "").startswith("/admin") for r in app.routes):
        app.include_router(admin_router.router)
    return app


@pytest_asyncio.fixture
async def ac(admin_app):
    transport = httpx.ASGITransport(app=admin_app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest_asyncio.fixture
async def admin_h(ac, admin_token):
    return {"Authorization": f"Bearer {admin_token}"}


async def _key_headers(store, settings, tenant, app_id, roles):
    _, raw = await create_api_key(store, settings, tenant_id=tenant, application_id=app_id,
                                  name=f"t-{'-'.join(roles)}", roles=roles)
    return {"X-API-Key": raw}


@pytest_asyncio.fixture
async def acme_admin_h(store, settings):
    return await _key_headers(store, settings, "acme", "salesforce-crm", ["tenant_admin"])


@pytest_asyncio.fixture
async def globex_admin_h(store, settings):
    return await _key_headers(store, settings, "globex", "support-bot", ["tenant_admin"])


@pytest_asyncio.fixture
async def viewer_h(store, settings):
    return await _key_headers(store, settings, "acme", "salesforce-crm", ["viewer"])


@pytest_asyncio.fixture
async def app_role_h(demo_api_key):
    return {"X-API-Key": demo_api_key}
