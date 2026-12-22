"""F5 limits & safety admin API (/admin/limits/*) and caller run stats (/v1/runs/{id})."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from ..authz import require
from ..contracts.admin import Page
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..contracts.limits import (
    ConsumerResetIn,
    EffectiveLimits,
    LimitPolicy,
    LimitPolicyIn,
    LimitStatus,
    PauseIn,
    PauseRecord,
    ResumeIn,
    RunStats,
    TopConsumer,
    TripRecord,
    UsageMeters,
)
from ..core.ids import new_id
from ..limits import get_enforcer
from .admin_common import (
    CursorQ,
    LimitQ,
    invalid,
    log_action,
    need_tenant,
    not_found,
    paged,
    scope,
    store_of,
)
from .admin_models import Ok

router = APIRouter(tags=["limits"])

LimitsRead = Annotated[Identity, Depends(require("limits:read"))]
LimitsManage = Annotated[Identity, Depends(require("limits:manage"))]
Caller = Annotated[Identity, Depends(require("chat:invoke"))]

_PLATFORM_PAUSE_KINDS = {"global", "model", "provider"}


def _is_platform(identity: Identity) -> bool:
    return "platform_admin" in identity.roles


def _enf(request: Request):
    return get_enforcer(request.app.state)


def _locked_denied(what: str) -> GatewayError:
    return GatewayError("permission_denied",
                        f"{what} is locked by the platform and cannot be changed by a tenant admin")


async def _resolve_scope_id(request: Request, tid: str, body: LimitPolicyIn) -> str:
    st = store_of(request)
    if body.scope == "tenant":
        if body.scope_id not in (None, tid):
            raise invalid("scope_id must equal tenant_id for scope 'tenant'")
        return tid
    if not body.scope_id:
        raise invalid("scope_id is required for scope 'app' and 'key'")
    if body.scope == "app":
        if await st.applications.get(body.scope_id, tid) is None:
            raise not_found("Application")
    elif await st.api_keys.get(body.scope_id, tid) is None:
        raise not_found("API key")
    return body.scope_id


def _fields(body: LimitPolicyIn) -> dict:
    return body.model_dump(exclude={"tenant_id", "scope", "scope_id", "name", "enabled", "locked"})


# ----------------------------------------------------------------------------- policies
@router.get("/admin/limits/policies", response_model=Page[LimitPolicy])
async def list_policies(request: Request, identity: LimitsRead, tenant_id: str | None = None,
                        scope_: Annotated[str | None, Query(alias="scope")] = None,
                        limit: LimitQ = 50, cursor: CursorQ = None):
    tid = await scope(request, identity, tenant_id)
    items, nxt = await paged(store_of(request).limits.list(tid, scope_, limit, cursor))
    return Page[LimitPolicy](items=items, next_cursor=nxt)


@router.post("/admin/limits/policies", response_model=LimitPolicy, status_code=201)
async def create_policy(body: LimitPolicyIn, request: Request, identity: LimitsManage):
    tid = await need_tenant(request, identity, body.tenant_id)
    if body.locked and not _is_platform(identity):
        raise GatewayError("permission_denied", "Only a platform admin can lock a policy")
    sid = await _resolve_scope_id(request, tid, body)
    pol = LimitPolicy(id=new_id("lim"), tenant_id=tid, scope=body.scope, scope_id=sid,
                      name=body.name, enabled=body.enabled, locked=bool(body.locked),
                      **_fields(body))
    pol = await store_of(request).limits.create(pol)
    _enf(request).invalidate()
    await log_action(request, identity, "limits:create", f"limit_policy:{pol.id}")
    return pol


@router.get("/admin/limits/policies/{policy_id}", response_model=LimitPolicy)
async def get_policy(policy_id: str, request: Request, identity: LimitsRead):
    tid = await scope(request, identity, None)
    pol = await store_of(request).limits.get(policy_id, tid)
    if pol is None:
        raise not_found("Limit policy")
    return pol


@router.put("/admin/limits/policies/{policy_id}", response_model=LimitPolicy)
async def update_policy(policy_id: str, body: LimitPolicyIn, request: Request,
                        identity: LimitsManage):
    st = store_of(request)
    existing = await st.limits.get(policy_id, await scope(request, identity, None))
    if existing is None:
        raise not_found("Limit policy")
    if not _is_platform(identity):
        if existing.locked:
            raise _locked_denied("Limit policy")
        if body.locked:
            raise GatewayError("permission_denied", "Only a platform admin can lock a policy")
    body = body.model_copy(update={"tenant_id": existing.tenant_id})
    sid = await _resolve_scope_id(request, existing.tenant_id, body)
    locked = existing.locked if body.locked is None else body.locked
    pol = LimitPolicy(id=existing.id, tenant_id=existing.tenant_id, scope=body.scope,
                      scope_id=sid, name=body.name, enabled=body.enabled, locked=locked,
                      created_at=existing.created_at, **_fields(body))
    out = await st.limits.update(pol)
    _enf(request).invalidate()
    await log_action(request, identity, "limits:update", f"limit_policy:{policy_id}")
    return out


@router.delete("/admin/limits/policies/{policy_id}", response_model=Ok)
async def delete_policy(policy_id: str, request: Request, identity: LimitsManage):
    tid = await scope(request, identity, None)
    st = store_of(request)
    existing = await st.limits.get(policy_id, tid)
    if existing is None:
        raise not_found("Limit policy")
    if existing.locked and not _is_platform(identity):
        raise _locked_denied("Limit policy")
    await st.limits.delete(policy_id, tid)
    _enf(request).invalidate()
    await log_action(request, identity, "limits:delete", f"limit_policy:{policy_id}")
    return Ok()


@router.get("/admin/limits/effective", response_model=EffectiveLimits)
async def effective(request: Request, identity: LimitsRead, tenant_id: str | None = None,
                    application_id: str | None = None, api_key_id: str | None = None):
    tid = await need_tenant(request, identity, tenant_id)
    enf = _enf(request)
    enf.invalidate()
    return await enf.load_limits(tid, application_id, api_key_id)


@router.get("/admin/limits/usage", response_model=UsageMeters)
async def usage(request: Request, identity: LimitsRead, tenant_id: str | None = None,
                application_id: str | None = None, api_key_id: str | None = None,
                user: str | None = None):
    tid = await need_tenant(request, identity, tenant_id)
    enf = _enf(request)
    meters = await enf.meters(tid, application_id, api_key_id, user)
    pauses = [p.model_dump(mode="json")
              for p in await store_of(request).limits.list_pauses(tid)]
    return UsageMeters(tenant_id=tid, application_id=application_id, api_key_id=api_key_id,
                       user=user, meters=meters, paused=pauses,
                       throttled=await enf.is_throttled(tid, application_id))


# ----------------------------------------------------------------------------- pauses
async def _pause_target(request: Request, identity: Identity, kind: str, target: str,
                        tenant_id: str | None) -> tuple[str, str | None]:
    """Returns (stored target, tenant_id of the record)."""
    if kind in _PLATFORM_PAUSE_KINDS:
        if not _is_platform(identity):
            raise GatewayError("permission_denied",
                               f"Only a platform admin can pause kind '{kind}'")
        return ("*" if kind == "global" else target), None
    if kind == "tenant":
        tid = await need_tenant(request, identity, tenant_id or (
            target if target != "*" else None))
        if await store_of(request).tenants.get(tid) is None:
            raise not_found("Tenant")
        return tid, tid
    tid = await need_tenant(request, identity, tenant_id)
    if kind == "app":
        if await store_of(request).applications.get(target, tid) is None:
            raise not_found("Application")
        return f"{tid}/{target}", tid
    if await store_of(request).api_keys.get(target, tid) is None:  # key
        raise not_found("API key")
    return target, tid


@router.get("/admin/limits/pauses", response_model=list[PauseRecord])
async def list_pauses(request: Request, identity: LimitsRead, tenant_id: str | None = None):
    tid = await scope(request, identity, tenant_id)
    return await store_of(request).limits.list_pauses(tid)


@router.post("/admin/limits/pause", response_model=PauseRecord, status_code=201)
async def pause(body: PauseIn, request: Request, identity: LimitsManage):
    target, tid = await _pause_target(request, identity, body.kind, body.target,
                                      body.tenant_id)
    now = datetime.now(UTC)
    rec = PauseRecord(
        id=f"{body.kind}:{target}", kind=body.kind, target=target, tenant_id=tid,
        reason=body.reason, created_by=identity.subject, locked=_is_platform(identity),
        created_at=now,
        expires_at=now + timedelta(seconds=body.expires_in_s) if body.expires_in_s else None)
    existing = await store_of(request).limits.get_pause(body.kind, target)
    if existing and existing.locked and not _is_platform(identity):
        raise _locked_denied("Pause")
    await _enf(request).pause(rec)
    await log_action(request, identity, "limits:pause", f"pause:{rec.id}")
    return rec


@router.post("/admin/limits/resume", response_model=Ok)
async def resume(body: ResumeIn, request: Request, identity: LimitsManage):
    target, tid = await _pause_target(request, identity, body.kind, body.target,
                                      body.tenant_id)
    existing = await store_of(request).limits.get_pause(body.kind, target)
    if existing is None:
        raise not_found("Pause")
    if existing.locked and not _is_platform(identity):
        raise _locked_denied("Pause")
    await _enf(request).resume(body.kind, target, tid)
    await log_action(request, identity, "limits:resume", f"pause:{body.kind}:{target}")
    return Ok()


# ----------------------------------------------------------------------------- runs
@router.get("/v1/runs/{run_id}", response_model=RunStats, tags=["runs"])
async def get_run(run_id: str, request: Request, identity: Caller):
    stats = await _enf(request).run_stats(identity.effective_tenant_id,
                                          identity.application_id, run_id)
    if stats is None:
        raise not_found("Run")
    return stats


@router.get("/admin/limits/runs/tripped", response_model=list[TripRecord])
async def tripped_runs(request: Request, identity: LimitsRead, tenant_id: str | None = None):
    tid = await scope(request, identity, tenant_id)
    return await store_of(request).limits.active_trips("run", tid)


@router.post("/admin/limits/runs/{run_id}/reset", response_model=Ok)
async def reset_run(run_id: str, request: Request, identity: LimitsManage,
                    tenant_id: str | None = None, application_id: str | None = None):
    tid = await need_tenant(request, identity, tenant_id)
    st = store_of(request)
    if application_id is None:  # infer from the trip record
        for t in await st.limits.active_trips("run", tid):
            if t.subject == run_id:
                application_id = t.application_id
                break
    existed = await _enf(request).reset_run(tid, application_id, run_id, identity.subject)
    if not existed:
        raise not_found("Run")
    await log_action(request, identity, "limits:run_reset", f"run:{tid}/{run_id}")
    return Ok()


# ----------------------------------------------------------------------------- consumers
@router.get("/admin/limits/consumers/tripped", response_model=list[TripRecord])
async def tripped_consumers(request: Request, identity: LimitsRead,
                            tenant_id: str | None = None):
    tid = await scope(request, identity, tenant_id)
    return await store_of(request).limits.active_trips("consumer", tid)


@router.post("/admin/limits/consumers/reset", response_model=Ok)
async def reset_consumer(body: ConsumerResetIn, request: Request, identity: LimitsManage):
    tid = await need_tenant(request, identity, body.tenant_id)
    await _enf(request).reset_consumer(tid, body.application_id, body.api_key_id,
                                       identity.subject)
    await log_action(request, identity, "limits:consumer_reset",
                     f"consumer:{tid}/{body.api_key_id}")
    return Ok()


# ----------------------------------------------------------------------------- status
@router.get("/admin/limits/status", response_model=LimitStatus)
async def status(request: Request, identity: LimitsRead, tenant_id: str | None = None):
    tid = await scope(request, identity, tenant_id)
    st = store_of(request)
    now = datetime.now(UTC)
    top: list[TopConsumer] = []
    try:
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        summ = await st.logs.usage_summary(tid, day0, now, "api_key")
        top = sorted((TopConsumer(key=p.key, requests=p.requests, errors=p.errors,
                                  cost_usd=p.cost_usd) for p in summ.series),
                     key=lambda c: -c.requests)[:10]
    except Exception:  # noqa: BLE001  (logs backend optional)
        top = []
    return LimitStatus(
        pauses=await st.limits.list_pauses(tid), tripped_runs=await st.limits.active_trips(
            "run", tid), tripped_consumers=await st.limits.active_trips("consumer", tid),
        top_consumers_today=top, generated_at=now)
