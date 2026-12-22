"""Shared helpers for chat integration tests (not collected as tests)."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager

import httpx

from gateway.main import create_app
from gateway.providers.factory import ProviderFactory
from gateway.storage.kv import MemoryKV
from gateway.storage.seed import seed
from gateway.storage.sql.db import make_engine
from gateway.storage.sql.store import SqlStore


@asynccontextmanager
async def build_app(settings):
    """Fresh app/store/kv from custom settings. Yields (app, client, store)."""
    kv = MemoryKV()
    store = SqlStore(make_engine("sqlite+aiosqlite:///:memory:"), kv)
    await store.init()
    await seed(store, settings)
    http = httpx.AsyncClient()
    app = create_app(settings, kv=kv, store=store, http=http,
                     providers=ProviderFactory(settings, http))
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield app, client, store
    await http.aclose()
    await store.dispose()


def hdr(key: str) -> dict[str, str]:
    return {"X-API-Key": key}


def body(model: str = "mock-echo", text: str = "hello", **extra) -> dict:
    return {"model": model, "messages": [{"role": "user", "content": text}], **extra}


def parse_sse(text: str) -> list[dict | str]:
    out: list[dict | str] = []
    for block in text.split("\n\n"):
        block = block.strip()
        if not block.startswith("data: "):
            continue
        payload = block[6:]
        out.append(payload if payload == "[DONE]" else json.loads(payload))
    return out


def mock_adapter(app):
    return app.state.providers.get("mock")
