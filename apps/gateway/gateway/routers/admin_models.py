"""/admin/models, /admin/routes, /admin/providers (C8)."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from ..authz import require
from ..contracts.admin import ModelConfigOut, ProviderStatus
from ..contracts.identity import Identity
from ..contracts.registry import ModelConfig, RouteAlias
from .admin_common import (
    conflict,
    get_registry,
    get_router,
    invalid,
    log_action,
    not_found,
    store_of,
)

router = APIRouter(tags=["admin:models"])

Reader = Annotated[Identity, Depends(require("models:read"))]
Manager = Annotated[Identity, Depends(require("models:manage"))]
ProviderReader = Annotated[Identity, Depends(require("providers:read"))]


class Ok(BaseModel):
    ok: bool = True


async def _out(request: Request, m: ModelConfig) -> ModelConfigOut:
    router_ = get_router(request)
    configured = dict(request.app.state.providers.status()).get(m.provider, False)
    circuit = await router_.circuit_state(m.alias)
    return ModelConfigOut(**m.model_dump(), provider_configured=configured,
                          circuit_state=circuit.state)


def _check_model(m: ModelConfig) -> None:
    if m.alias in m.fallbacks:
        raise invalid("a model cannot list itself as a fallback")


# ---- models
@router.get("/models", response_model=list[ModelConfigOut])
async def list_models(request: Request, _: Reader):
    models = await store_of(request).models.list()
    return [await _out(request, m) for m in models]


@router.post("/models", response_model=ModelConfigOut, status_code=201)
async def create_model(body: ModelConfig, request: Request, identity: Manager):
    st = store_of(request)
    _check_model(body)
    if await st.models.get(body.alias) is not None:
        raise conflict("Model")
    if await st.routes.get(body.alias) is not None:
        raise invalid(f"'{body.alias}' is already a route alias")
    m = await st.models.upsert(body)
    get_registry(request).invalidate()
    await log_action(request, identity, "models:create", f"model:{m.alias}")
    return await _out(request, m)


@router.put("/models/{alias}", response_model=ModelConfigOut)
async def put_model(alias: str, body: ModelConfig, request: Request, identity: Manager):
    st = store_of(request)
    body = body.model_copy(update={"alias": alias})
    _check_model(body)
    if await st.routes.get(alias) is not None:
        raise invalid(f"'{alias}' is already a route alias")
    m = await st.models.upsert(body)
    get_registry(request).invalidate()
    await log_action(request, identity, "models:update", f"model:{alias}")
    return await _out(request, m)


@router.delete("/models/{alias}", response_model=Ok)
async def delete_model(alias: str, request: Request, identity: Manager):
    if not await store_of(request).models.delete(alias):
        raise not_found("Model")
    get_registry(request).invalidate()
    await log_action(request, identity, "models:delete", f"model:{alias}")
    return Ok()


# ---- routes
def _check_route_strategy(body: RouteAlias) -> None:
    if body.strategy == "weighted":
        if not body.weights:
            raise invalid("weighted strategy requires weights")
        if any(w < 0 for w in body.weights.values()):
            raise invalid("weights must be non-negative")
        unknown = [k for k in body.weights if k not in body.targets]
        if unknown:
            raise invalid(f"weights reference non-targets: {', '.join(sorted(unknown))}")
        if sum(body.weights.values()) <= 0:
            raise invalid("at least one weight must be positive")
    elif body.weights:
        raise invalid("weights are only valid with the weighted strategy")
    if body.strategy == "canary":
        if len(body.targets) < 2:
            raise invalid("canary strategy needs targets [stable, canary]")
        if body.canary_percent is None or not 0 <= body.canary_percent <= 100:
            raise invalid("canary_percent must be between 0 and 100")
    elif body.canary_percent is not None:
        raise invalid("canary_percent is only valid with the canary strategy")


@router.get("/routes", response_model=list[RouteAlias])
async def list_routes(request: Request, _: Reader):
    return await store_of(request).routes.list()


@router.get("/routes/{alias}", response_model=RouteAlias)
async def get_route(alias: str, request: Request, _: Reader):
    r = await store_of(request).routes.get(alias)
    if r is None:
        raise not_found("Route")
    return r


@router.put("/routes/{alias}", response_model=RouteAlias)
async def put_route(alias: str, body: RouteAlias, request: Request, identity: Manager):
    st = store_of(request)
    if not body.targets:
        raise invalid("targets must not be empty")
    if alias in body.targets:
        raise invalid("a route cannot target itself")
    if await st.models.get(alias) is not None:
        raise invalid(f"'{alias}' is already a model alias")
    _check_route_strategy(body)
    r = await st.routes.upsert(body.model_copy(update={"alias": alias}))
    get_registry(request).invalidate()
    await log_action(request, identity, "routes:update", f"route:{alias}")
    return r


@router.delete("/routes/{alias}", response_model=Ok)
async def delete_route(alias: str, request: Request, identity: Manager):
    if not await store_of(request).routes.delete(alias):
        raise not_found("Route")
    get_registry(request).invalidate()
    await log_action(request, identity, "routes:delete", f"route:{alias}")
    return Ok()


# ---- providers
@router.get("/providers", response_model=list[ProviderStatus])
async def list_providers(request: Request, _: ProviderReader):
    return await get_router(request).provider_statuses()
