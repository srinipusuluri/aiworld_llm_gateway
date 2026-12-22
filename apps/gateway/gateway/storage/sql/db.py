"""Engine construction. No connections are made at import or creation time."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool, StaticPool


def normalize_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def make_engine(url: str) -> AsyncEngine:
    url = normalize_url(url)
    if url.startswith("sqlite"):
        kwargs: dict = {"connect_args": {"check_same_thread": False}}
        if ":memory:" in url or url.endswith("///"):
            kwargs["poolclass"] = StaticPool  # one shared connection keeps the DB alive
        return create_async_engine(url, **kwargs)
    # Postgres (Neon/pgbouncer): no client pool (serverless), no prepared statements.
    return create_async_engine(
        url,
        poolclass=NullPool,
        connect_args={"prepare_threshold": None},
    )
