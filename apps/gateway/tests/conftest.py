from __future__ import annotations

import httpx
import pytest
import pytest_asyncio

from gateway.config import Settings
from gateway.main import create_app
from gateway.providers.factory import ProviderFactory
from gateway.storage.kv import MemoryKV
from gateway.storage.seed import seed
from gateway.storage.sql.db import make_engine
from gateway.storage.sql.store import SqlStore

TEST_PEPPER = "test-pepper"
DEMO_KEY = "sk-gw-demo-key-for-tests-0123456789"
ADMIN_USER = "admin"
ADMIN_PASSWORD = "test-admin-password"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        ENVIRONMENT="test",
        API_KEY_PEPPER=TEST_PEPPER,
        JWT_SECRET="test-jwt-secret-0123456789abcdef0123456789",
        DATABASE_URL="sqlite+aiosqlite:///:memory:",
        DEMO_API_KEY=DEMO_KEY,
        ADMIN_USERNAME=ADMIN_USER,
        ADMIN_PASSWORD=ADMIN_PASSWORD,
    )


@pytest.fixture
def kv() -> MemoryKV:
    return MemoryKV()


@pytest.fixture
def demo_api_key() -> str:
    return DEMO_KEY


@pytest_asyncio.fixture
async def store(settings, kv):
    s = SqlStore(make_engine("sqlite+aiosqlite:///:memory:"), kv)
    await s.init()
    await seed(s, settings)
    yield s
    await s.dispose()


@pytest_asyncio.fixture
async def app(settings, kv, store):
    http = httpx.AsyncClient()
    application = create_app(
        settings, kv=kv, store=store, http=http, providers=ProviderFactory(settings, http))
    yield application
    await http.aclose()


@pytest_asyncio.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest_asyncio.fixture
async def admin_token(client) -> str:
    r = await client.post("/auth/token", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]
