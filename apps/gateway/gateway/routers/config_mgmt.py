"""G4 configuration management (/admin/config/*): versions, diff, rollback (UC61); bundles and
what-if simulation (UC62); draft -> publish with staged / scheduled activation (UC63)."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from ..authz import audit, require
from ..config_mgmt import bundle as bnd
from ..config_mgmt import rollout as ro
from ..config_mgmt.core import (
    KINDS,
    PLATFORM_KINDS,
    apply_content,
    diff_docs,
    diff_versions,
    is_platform,
    record_version,
    snapshot,
)
from ..config_mgmt.simulate import SimulateIn, simulate
from ..contracts.admin import Page
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..limits import get_enforcer
from ..storage.sql.config_store import PLATFORM_TENANT
from .admin_common import (
    CursorQ,
    LimitQ,
    invalid,
    need_tenant,
    not_found,
    paged,
    rid,
    scope,
    store_of,
)
from .admin_models import Ok

router = APIRouter(prefix="/admin/config", tags=["config-management"])

CfgRead = Annotated[Identity, Depends(require("config:read"))]
CfgDraft = Annotated[Identity, Depends(require("config:draft"))]
CfgManage = Annotated[Identity, Depends(require("config:manage"))]
CfgPublish = Annotated[Identity, Depends(require("config:publish"))]

Kind = Literal["policy", "guardrails", "limit", "model", "route"]


async def _tenant(request: Request, identity: Identity, kind: str, tenant_id: str | None) -> str:
    """Owner tenant of a kind. model/route are platform-global."""
    if kind in PLATFORM_KINDS:
        if not is_platform(identity):
            raise GatewayError("permission_denied",
                               f"{kind} configuration is platform_admin only")
        return PLATFORM_TENANT
    return await need_tenant(request, identity, tenant_id)


def _out_version(v: dict, with_content: bool = True) -> dict:
    out = {k: v[k] for k in ("id", "tenant_id", "kind", "resource_id", "version", "action",
                             "content_hash", "diff", "actor", "reason", "source_version",
                             "created_at")}
    if with_content:
        out["content"] = v["content"]
    return out


def _enf(request: Request):
    return get_enforcer(request.app.state)


async def _audit(request, identity, action: str, resource: str) -> None:
    await audit(store_of(request), identity, action, resource, "allow", rid(request))


# =========================================================== UC61 versions / diff / rollback
@router.get("/versions", response_model=Page[dict])
async def list_versions(request: Request, identity: CfgRead, kind: Kind | None = None,
                        resource_id: str | None = None, tenant_id: str | None = None,
                        limit: LimitQ = 50, cursor: CursorQ = None):
    if kind in PLATFORM_KINDS:
        tid = await _tenant(request, identity, kind, None)
    else:
        tid = await scope(request, identity, tenant_id)
        if tid is None and not is_platform(identity):
            raise invalid("tenant_id is required")
    items, nxt = await paged(store_of(request).config.list_versions(
        tid, kind, resource_id, limit, cursor))
    return Page[dict](items=[_out_version(v, with_content=False) for v in items],
                      next_cursor=nxt)


@router.get("/versions/{version_id}")
async def get_version(version_id: str, request: Request, identity: CfgRead):
    tid = None if is_platform(identity) else await scope(request, identity, None)
    v = await store_of(request).config.get_version(version_id, tid)
    if v is None or (v["tenant_id"] == PLATFORM_TENANT and not is_platform(identity)):
        raise not_found("Version")
    return _out_version(v)


@router.get("/diff")
async def get_diff(request: Request, identity: CfgRead, kind: Kind, resource_id: str,
                   to: Annotated[int | None, Query(ge=1)] = None,
                   from_: Annotated[int | None, Query(alias="from", ge=1)] = None,
                   tenant_id: str | None = None):
    tid = await _tenant(request, identity, kind, tenant_id)
    cfg = store_of(request).config
    latest = await cfg.latest(tid, kind, resource_id)
    if latest is None:
        raise not_found("Resource versions")
    b = to or latest["version"]
    a = from_ or (b - 1)
    vb = await cfg.get_version_no(tid, kind, resource_id, b)
    if vb is None:
        raise not_found("Version")
    va = await cfg.get_version_no(tid, kind, resource_id, a) if a >= 1 else None
    if a >= 1 and va is None:
        raise not_found("Version")
    ops = diff_versions(va["content"] if va else None, vb["content"])
    return {"kind": kind, "resource_id": resource_id, "tenant_id": tid, "from": a if va else None,
            "to": b, "changes": ops,
            "readable": "\n".join(o["text"] for o in ops) or "(no changes)"}


class RollbackIn(BaseModel):
    kind: Kind
    resource_id: str
    version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=2000)
    tenant_id: str | None = None


@router.post("/rollback")
async def rollback(body: RollbackIn, request: Request, identity: CfgManage):
    st = store_of(request)
    tid = await _tenant(request, identity, body.kind, body.tenant_id)
    target = await st.config.get_version_no(tid, body.kind, body.resource_id, body.version)
    if target is None:
        raise not_found("Version")
    _, before = await snapshot(st, body.kind, body.resource_id)
    new = await apply_content(st, identity, body.kind, tid, body.resource_id,
                              target["content"], enforcer=_enf(request))
    if body.kind in PLATFORM_KINDS:
        from .admin_common import get_registry
        get_registry(request).invalidate()
    ver = await record_version(
        st, identity, kind=body.kind, resource_id=body.resource_id, tenant_id=tid,
        content=new, action="rollback", reason=body.reason, source_version=body.version)
    await _audit(request, identity, "config:rollback",
                 f"{body.kind}:{body.resource_id}@v{body.version}")
    return {"rolled_back_to": body.version, "new_version": _out_version(ver),
            "changes": diff_versions(before, new)}


# =========================================================== UC62 export / import / simulate
@router.get("/export")
async def export(request: Request, identity: CfgRead, tenant_id: str | None = None,
                 include: Annotated[str | None, Query(description="comma list")] = None):
    tid = await need_tenant(request, identity, tenant_id)
    sections = [s.strip() for s in include.split(",")] if include else None
    out = await bnd.export_bundle(store_of(request), identity, tid, sections)
    await _audit(request, identity, "config:export", f"tenant:{tid}")
    return out


class ImportIn(BaseModel):
    bundle: dict[str, Any]
    dry_run: bool = True
    tenant_id: str | None = None
    reason: str = Field("", max_length=2000)


@router.post("/import")
async def import_bundle(body: ImportIn, request: Request, identity: CfgManage):
    st = store_of(request)
    tid = await need_tenant(request, identity, body.tenant_id)
    if await st.tenants.get(tid) is None:
        raise not_found("Tenant")
    if not body.dry_run and not body.reason.strip():
        raise invalid("reason is required when applying an import")
    contents, warnings = bnd.validate_bundle(body.bundle)
    items = await bnd.plan_import(st, identity, tid, contents)
    summary: dict[str, int] = {"create": 0, "update": 0, "unchanged": 0, "conflict": 0}
    for it in items:
        summary[it["action"]] += 1
    applied = 0
    if not body.dry_run:
        applied = await bnd.apply_import(st, identity, tid, items, body.reason,
                                         enforcer=_enf(request))
        from .admin_common import get_registry
        get_registry(request).invalidate()
        await _audit(request, identity, "config:import", f"tenant:{tid} applied={applied}")
    public = [{k: v for k, v in it.items() if k != "content"} for it in items]
    return {"dry_run": body.dry_run, "target_tenant": tid, "valid": summary["conflict"] == 0,
            "summary": summary, "applied": applied, "warnings": warnings,
            "conflicts": [i for i in public if i["action"] == "conflict"], "items": public,
            "source_tenant": body.bundle.get("source_tenant")}


@router.post("/simulate")
async def run_simulation(body: SimulateIn, request: Request, identity: CfgDraft):
    tid = await need_tenant(request, identity, body.tenant_id)
    return await simulate(store_of(request), request.app.state.settings, tid, body,
                          can_override_locks=is_platform(identity))


# =========================================================== UC63 drafts / rollout
class DraftIn(BaseModel):
    kind: Literal["policy", "guardrails", "limit"]
    resource_id: str | None = None  # existing resource to modify; None = create new
    content: dict[str, Any]
    reason: str = Field("", max_length=2000)
    tenant_id: str | None = None


def _out_draft(d: dict) -> dict:
    return {k: d.get(k) for k in ("id", "tenant_id", "kind", "resource_id", "content", "status",
                                  "rollout", "reason", "created_by", "published_by",
                                  "created_at", "updated_at", "published_at")}


async def _get_draft(request: Request, identity: Identity, draft_id: str) -> dict:
    tid = None if is_platform(identity) else await scope(request, identity, None)
    d = await store_of(request).config.get_draft(draft_id, tid)
    if d is None:
        raise not_found("Draft")
    return d


@router.post("/drafts", status_code=201)
async def create_draft(body: DraftIn, request: Request, identity: CfgDraft):
    st = store_of(request)
    tid = await need_tenant(request, identity, body.tenant_id)
    res_id, content = await ro.validate_draft(st, identity, body.kind, tid, body.resource_id,
                                              body.content)
    d = await st.config.create_draft({
        "tenant_id": tid, "kind": body.kind, "resource_id": res_id, "content": content,
        "status": "draft", "reason": body.reason, "created_by": identity.subject})
    await _audit(request, identity, "config:draft", f"{body.kind}:{res_id}")
    return _out_draft(d)


@router.get("/drafts", response_model=Page[dict])
async def list_drafts(request: Request, identity: CfgRead, status: str | None = None,
                      tenant_id: str | None = None, limit: LimitQ = 50, cursor: CursorQ = None):
    tid = await scope(request, identity, tenant_id)
    await ro.finalize_due(store_of(request), tid, _enf(request))
    items, nxt = await paged(store_of(request).config.list_drafts(tid, status, limit, cursor))
    return Page[dict](items=[_out_draft(d) for d in items], next_cursor=nxt)


@router.get("/drafts/{draft_id}")
async def get_draft(draft_id: str, request: Request, identity: CfgRead):
    d = await _get_draft(request, identity, draft_id)
    await ro.finalize_due(store_of(request), d["tenant_id"], _enf(request))
    d = await _get_draft(request, identity, draft_id)
    _, live = await snapshot(store_of(request), d["kind"], d["resource_id"])
    out = _out_draft(d)
    out["diff_vs_live"] = diff_versions(live, d["content"]) if live else \
        diff_versions(None, d["content"])
    return out


class PublishIn(BaseModel):
    mode: Literal["immediate", "staged", "scheduled"] = "immediate"
    apps: list[str] = Field(default_factory=list)
    percent: float | None = Field(None, gt=0, le=100)
    activate_at: str | None = None
    reason: str = Field("", max_length=2000)


@router.post("/drafts/{draft_id}/publish")
async def publish_draft(draft_id: str, body: PublishIn, request: Request,
                        identity: CfgPublish):
    st = store_of(request)
    d = await _get_draft(request, identity, draft_id)
    if d["status"] != "draft":
        raise invalid(f"draft is {d['status']}, only a 'draft' can be published")
    # re-validate: locks/floors may have changed since the draft was written
    await ro.validate_draft(st, identity, d["kind"], d["tenant_id"],
                            d["resource_id"] if await _exists(st, d) else None, d["content"])
    if body.reason:
        await st.config.update_draft(d["id"], reason=body.reason)
        d["reason"] = body.reason
    if body.mode == "immediate":
        ver = await ro.materialize(st, identity, d, action="publish", enforcer=_enf(request))
        await _audit(request, identity, "config:publish", f"{d['kind']}:{d['resource_id']}")
        return {"status": "published", "draft_id": d["id"],
                "version": _out_version(ver) if ver else None}
    if d["kind"] not in ro.STAGED_KINDS:
        raise invalid("staged / scheduled activation is supported for policies only")
    if body.mode == "staged":
        if not body.apps and body.percent is None:
            raise invalid("staged rollout needs 'apps' and/or 'percent'")
        for a in body.apps:
            if await st.applications.get(a, d["tenant_id"]) is None:
                raise not_found(f"Application '{a}'")
        rollout = {"mode": "staged", "apps": body.apps, "percent": body.percent}
        status = "staged"
    else:
        if not body.activate_at:
            raise invalid("scheduled rollout needs 'activate_at'")
        rollout = {"mode": "scheduled",
                   "activate_at": ro.parse_when(body.activate_at).isoformat()}
        status = "scheduled"
    await st.config.update_draft(d["id"], status=status, rollout=rollout,
                                 published_by=identity.subject)
    await _audit(request, identity, f"config:{status}", f"{d['kind']}:{d['resource_id']}")
    return _out_draft(await st.config.get_draft(d["id"], None))


async def _exists(st, d: dict) -> bool:
    return (await snapshot(st, d["kind"], d["resource_id"]))[1] is not None


@router.post("/drafts/{draft_id}/promote")
async def promote_draft(draft_id: str, request: Request, identity: CfgPublish):
    st = store_of(request)
    d = await _get_draft(request, identity, draft_id)
    if d["status"] not in ("staged", "scheduled"):
        raise invalid(f"draft is {d['status']}; only staged/scheduled rollouts can be promoted")
    ver = await ro.materialize(st, identity, d, action="promote", enforcer=_enf(request))
    await _audit(request, identity, "config:promote", f"{d['kind']}:{d['resource_id']}")
    return {"status": "published", "draft_id": d["id"],
            "version": _out_version(ver) if ver else None}


@router.post("/drafts/{draft_id}/abort")
async def abort_rollout(draft_id: str, request: Request, identity: CfgPublish):
    d = await _get_draft(request, identity, draft_id)
    if d["status"] not in ("staged", "scheduled"):
        raise invalid(f"draft is {d['status']}; nothing to abort")
    await store_of(request).config.update_draft(d["id"], status="aborted")
    await _audit(request, identity, "config:abort", f"{d['kind']}:{d['resource_id']}")
    return {"status": "aborted", "draft_id": d["id"]}


@router.delete("/drafts/{draft_id}", response_model=Ok)
async def discard_draft(draft_id: str, request: Request, identity: CfgDraft):
    d = await _get_draft(request, identity, draft_id)
    if d["status"] != "draft":
        raise invalid("only unpublished drafts can be discarded (use abort for rollouts)")
    await store_of(request).config.update_draft(d["id"], status="discarded")
    await _audit(request, identity, "config:discard", f"{d['kind']}:{d['resource_id']}")
    return Ok()


__all__ = ["router", "KINDS", "diff_docs"]
