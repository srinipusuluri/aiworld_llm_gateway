"""Shared app state accessors and lazy initialization.

Nothing here runs at import time. `ensure_ready(app)` builds whatever is missing from
`app.state` (kv, store, http client, providers, admin verifier) exactly once. It is called
from the ASGI lifespan and, as a fallback, from a dependency on first request, so the app
also works under hosts that never run lifespan events (Vercel's ASGI adapter).
"""
from __future__ import annotations

import asyncio
import logging

import httpx
from fastapi import FastAPI, Request

from .config import Settings
from .providers.factory import ProviderFactory
from .storage.base import Store
from .storage.factory import build_kv, build_store
from .storage.kv import KVStore
from .storage.seed import seed

log = logging.getLogger("gateway")


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_kv(request: Request) -> KVStore:
    return request.app.state.kv


def get_store(request: Request) -> Store:
    return request.app.state.store


def get_http(request: Request) -> httpx.AsyncClient:
    return request.app.state.http


def get_providers(request: Request) -> ProviderFactory:
    return request.app.state.providers


def get_registry(request: Request):
    """Shared ModelRegistry (TTL cache). Admin writes should call `.invalidate()`."""
    return request.app.state.registry


def get_router(request: Request):
    return request.app.state.router


def get_breaker(request: Request):
    return request.app.state.breaker


def get_rate_limiter(request: Request):
    return request.app.state.rate_limiter


def get_cache(request: Request):
    return request.app.state.cache


def get_budgets(request: Request):
    return request.app.state.budgets


def get_engine(request: Request):
    return request.app.state.engine


def get_pipeline(request: Request):
    return request.app.state.pipeline


SERVICE_NAMES = ("registry", "router", "breaker", "rate_limiter", "cache", "budgets",
                 "engine", "pipeline")


def init_state(app: FastAPI, settings: Settings, *, kv=None, store=None, http=None,
               providers=None, services: dict | None = None) -> None:
    st = app.state
    st.settings = settings
    st.kv = kv
    st.store = store
    st.http = http
    st.egress_http = None  # pinned-IP client for untrusted URLs (only when we own http)
    st.providers = providers
    st.admin_verifier = None
    # Shared services (built lazily in _initialize unless injected via `services`).
    services = services or {}
    unknown = set(services) - set(SERVICE_NAMES)
    if unknown:
        raise ValueError(f"unknown services: {sorted(unknown)}")
    for name in SERVICE_NAMES:
        setattr(st, name, services.get(name))
    st.ready = False
    st.draining = False  # set on SIGTERM / shutdown; /ready then answers 503
    st.ready_lock = asyncio.Lock()
    # Resources the app created itself (and therefore must close) vs. injected ones.
    st.owned = set()


async def _initialize(app: FastAPI) -> None:
    from .auth.dependencies import SettingsAdminVerifier, StoreAdminVerifier

    st = app.state
    settings: Settings = st.settings
    owned: set[str] = st.owned

    if st.http is None:
        st.http = httpx.AsyncClient(timeout=settings.provider_timeout_s)
        owned.add("http")
        from .tools.ssrf import make_pinned_client
        st.egress_http = make_pinned_client(settings.provider_timeout_s)
    if st.kv is None:
        st.kv = build_kv(settings, st.http)
        if settings.kv_backend == "upstash" and settings.kv_fallback_memory:
            from .ha.failover import FailoverKV
            st.kv = FailoverKV(st.kv, retry_s=settings.kv_retry_s)  # UC69 degraded mode
        owned.add("kv")
    store_injected = st.store is not None
    if st.store is None:
        st.store = build_store(settings, st.kv)
        owned.add("store")
    from .secrets import install_log_redaction
    from .security.crypto import configure_from_settings

    install_log_redaction()  # scrub resolved secret values from any log record
    configure_from_settings(settings)  # BYOK master keyring (None => BYOK disabled)
    if st.providers is None:
        st.providers = ProviderFactory(settings, st.http)
    from .core.tracing import configure_otlp

    configure_otlp(settings, st.http)  # disabled unless OTEL_EXPORTER_OTLP_ENDPOINT is set

    if not store_injected:
        ephemeral = settings.ephemeral_storage
        if settings.auto_migrate or ephemeral:
            await st.store.init(create_schema=True)
        if settings.effective_seed_demo_data or ephemeral:
            await seed(st.store, settings)

    _build_services(st, settings)

    if st.admin_verifier is None:
        st.admin_verifier = StoreAdminVerifier(st.store, SettingsAdminVerifier(settings))


def _limits(st):
    from .limits import get_enforcer
    return get_enforcer(st)


def _build_services(st, settings: Settings) -> None:
    # Imported lazily: these modules import deps indirectly (auth/authz dependencies).
    from .authz.engine import PolicyEngine
    from .billing.budgets import BudgetService
    from .core.pipeline import ChatPipeline
    from .resilience.cache import ResponseCache
    from .resilience.circuit_breaker import CircuitBreaker
    from .resilience.rate_limit import RateLimiter
    from .routing import ModelRegistry, ModelRouter

    if st.registry is None:
        st.registry = ModelRegistry(st.store)
    if st.breaker is None:
        st.breaker = CircuitBreaker(st.kv)
    if st.router is None:
        st.router = ModelRouter(st.registry, st.providers, st.breaker, settings, kv=st.kv)
        # Operator kill switch for providers; resolved lazily so import order stays safe.
        async def _provider_paused(provider: str, _st=st):
            return await _limits(_st).is_provider_paused(provider)
        st.router.pause_check = _provider_paused
    if st.rate_limiter is None:
        st.rate_limiter = RateLimiter(st.kv)
    if st.cache is None:
        st.cache = ResponseCache(st.kv, settings.cache_ttl_s)
    if st.budgets is None:
        st.budgets = BudgetService(st.kv)
    if st.engine is None:
        st.engine = PolicyEngine(st.store, settings)
    if st.pipeline is None:
        st.pipeline = ChatPipeline(
            settings=settings, store=st.store, router=st.router, engine=st.engine,
            rate_limiter=st.rate_limiter, cache=st.cache, budgets=st.budgets,
            limits=_limits(st))


async def ensure_ready(app: FastAPI) -> None:
    st = app.state
    if st.ready:
        return
    async with st.ready_lock:
        if st.ready:
            return
        await _initialize(app)
        st.ready = True


async def require_ready(request: Request) -> None:
    """FastAPI dependency: lazy init when the lifespan did not run."""
    await ensure_ready(request.app)


async def shutdown(app: FastAPI) -> None:
    st = app.state
    owned: set[str] = st.owned
    st.draining = True
    try:
        if "store" in owned and hasattr(st.store, "dispose"):
            await st.store.dispose()
        if "http" in owned and st.http is not None:
            await st.http.aclose()
            if getattr(st, "egress_http", None) is not None:
                await st.egress_http.aclose()
    except Exception:  # noqa: BLE001
        log.exception("error during shutdown")
    finally:
        st.ready = False
