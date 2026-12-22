from __future__ import annotations

import pytest_asyncio

from gateway import cli
from gateway.config import Settings
from gateway.storage.kv import MemoryKV
from gateway.storage.seed import (
    DEMO_KEY_ID,
    SEED_MODELS,
    SEED_ROUTES,
    check_password,
    hash_api_key,
    hash_password,
    seed,
    verify_admin_password,
)
from gateway.storage.sql.db import make_engine
from gateway.storage.sql.store import SqlStore

DEMO = "sk-gw-demo-key-for-tests-0123456789"


def mk_settings(**kw) -> Settings:
    base = dict(_env_file=None, ENVIRONMENT="test", API_KEY_PEPPER="pep", JWT_SECRET="j" * 40,
                DEMO_API_KEY=DEMO, ADMIN_USERNAME="root", ADMIN_PASSWORD="s3cret!")
    base.update(kw)
    return Settings(**base)


@pytest_asyncio.fixture
async def store():
    s = SqlStore(make_engine("sqlite+aiosqlite:///:memory:"), MemoryKV())
    await s.init()
    yield s
    await s.dispose()


async def test_seed_populates(store):
    st = mk_settings()
    created = await seed(store, st)
    assert created["models"] >= len(SEED_MODELS) and created["routes"] >= len(SEED_ROUTES)
    assert {m.alias for m in await store.models.list()} >= {
        "gpt-4o", "sonnet", "mock-echo", "mock-fail", "llama-local"}
    assert (await store.models.get("llama-local")).tags == ["private"]
    assert (await store.routes.get("demo-fallback")).targets == ["mock-fail", "mock-echo"]
    assert {t.id for t in (await store.tenants.list())[0]} == {"platform", "acme", "globex"}
    app = await store.applications.get("salesforce-crm", "acme")
    assert "sonnet" in app.allowed_models
    assert await store.applications.get("support-bot", "globex")
    pols = await store.policies.find("acme", "salesforce-crm", "fast")
    assert any(p.daily_token_budget == 200_000 for p in pols)
    assert await store.guardrails.get("acme") and await store.guardrails.get("globex")
    key = await store.api_keys.get_by_hash(hash_api_key(DEMO, "pep"))
    assert key.id == DEMO_KEY_ID and key.tenant_id == "acme"
    assert key.application_id == "salesforce-crm" and key.status == "active"
    assert DEMO not in key.key_hash


async def test_seed_idempotent_and_preserves_edits(store):
    st = mk_settings()
    await seed(store, st)
    m = await store.models.get("gpt-4o")
    await store.models.upsert(m.model_copy(update={"enabled": False}))
    again = await seed(store, st)
    assert all(v == 0 for v in again.values())
    assert (await store.models.get("gpt-4o")).enabled is False
    assert len((await store.tenants.list())[0]) == 3
    assert len((await store.api_keys.list(None))[0]) == 1


async def test_seed_rebinds_key_on_pepper_change(store):
    await seed(store, mk_settings())
    await seed(store, mk_settings(API_KEY_PEPPER="other"))
    assert await store.api_keys.get_by_hash(hash_api_key(DEMO, "other"))
    assert await store.api_keys.get_by_hash(hash_api_key(DEMO, "pep")) is None


async def test_no_demo_key_when_unset(store):
    await seed(store, mk_settings(DEMO_API_KEY=None))
    assert (await store.api_keys.list(None))[0] == []


async def test_admin_password(store):
    await seed(store, mk_settings())
    assert await verify_admin_password(store, "root", "s3cret!")
    assert not await verify_admin_password(store, "root", "wrong")
    assert not await verify_admin_password(store, "nobody", "s3cret!")
    await seed(store, mk_settings(ADMIN_PASSWORD="new-pass"))
    assert await verify_admin_password(store, "root", "new-pass")
    assert not await verify_admin_password(store, "root", "s3cret!")
    stored = await store.admin_users.get_hash("root")
    assert "new-pass" not in stored and stored.startswith("scrypt$")


def test_password_hash_helpers():
    h = hash_password("abc")
    assert check_password("abc", h) and not check_password("abd", h)
    assert h != hash_password("abc")  # salted
    assert not check_password("abc", "garbage")


async def test_cli_roundtrip(tmp_path, monkeypatch, capsys):
    db = tmp_path / "g.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db}")
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("DEMO_API_KEY", DEMO)
    monkeypatch.setenv("API_KEY_PEPPER", "pep")
    monkeypatch.chdir(tmp_path)
    import asyncio
    loop = asyncio.get_running_loop()
    run = lambda argv: loop.run_in_executor(None, cli.main, argv)  # noqa: E731
    assert await run(["init-db", "--seed"]) == 0
    assert await run(["seed"]) == 0
    assert await run(["create-key", "--tenant", "acme", "--application", "salesforce-crm",
                      "--name", "ci"]) == 0
    out = capsys.readouterr().out
    secret = next(line.split()[1] for line in out.splitlines() if line.startswith("secret:"))
    assert secret.startswith("sk-gw-")
    assert await run(["create-key", "--tenant", "nope"]) == 1
    assert await run(["create-key", "--tenant", "acme", "--application", "nope"]) == 1

    s = SqlStore(make_engine(f"sqlite+aiosqlite:///{db}"))
    try:
        rec = await s.api_keys.get_by_hash(hash_api_key(secret, "pep"))
        assert rec and rec.tenant_id == "acme" and rec.name == "ci"
    finally:
        await s.dispose()
