"""Data governance API: retention/purge (UC58), erasure + offboarding (UC59), residency and
encrypted log text (UC60). Admin routes need `governance:manage`; /cron/purge needs CRON_SECRET."""
from __future__ import annotations

import hmac
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import deps
from ..authz import require
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..governance import service as svc
from ..governance.logcrypto import open_text
from ..governance.policy import (
    MIN_AUDIT_RETENTION_DAYS,
    GovernancePolicy,
    get_policy,
    list_policy_tenants,
    put_policy,
)
from ..governance.residency import model_region
from ..security.crypto import CryptoError
from .admin_common import ensure_tenant, invalid, log_action, need_tenant, not_found, rid, scope
from .admin_common import store_of as _store

router = APIRouter(tags=["governance"], dependencies=[Depends(deps.require_ready)])
Gov = Annotated[Identity, Depends(require("governance:manage"))]


def _conflict(msg: str) -> GatewayError:
    return GatewayError("invalid_request", msg, status=409)


def _platform(identity: Identity) -> bool:
    return "platform_admin" in identity.roles


class PurgeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str | None = None  # platform_admin without tenant_id = every tenant
    dry_run: bool = False
    # Evaluate retention as of this instant (simulation / what-if; platform_admin only).
    as_of: datetime | None = None


class ErasureIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str | None = None
    user_id: str | None = Field(None, min_length=1, max_length=256)  # the request `user` field
    request_ids: list[str] = Field(default_factory=list, max_length=1000)
    mode: Literal["delete", "anonymize"] = "anonymize"
    dry_run: bool = False


class OffboardIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str
    export: bool = True
    erase: bool = False
    confirm: str | None = None  # must equal tenant_id when erase=true
    format: Literal["json", "ndjson"] = "json"


# ---- policy
@router.get("/admin/governance/policy")
async def get_pol(request: Request, identity: Gov, tenant_id: str | None = None) -> dict:
    tid = await need_tenant(request, identity, tenant_id)
    await ensure_tenant(request, tid)
    pol = await get_policy(_store(request).engine, tid, fresh=True) or GovernancePolicy()
    return {"tenant_id": tid, **pol.model_dump()}


@router.put("/admin/governance/policy")
async def put_pol(request: Request, identity: Gov, body: GovernancePolicy,
                  tenant_id: str | None = None) -> dict:
    tid = await need_tenant(request, identity, tenant_id)
    await ensure_tenant(request, tid)
    try:
        body.validated()
    except ValueError as e:
        raise invalid(str(e)) from None
    cur = await get_policy(_store(request).engine, tid, fresh=True) or GovernancePolicy()
    if not _platform(identity):
        if cur.legal_hold:
            raise GatewayError("permission_denied",
                               "Frozen by a legal hold; only platform_admin may change it")
        if body.legal_hold != cur.legal_hold:
            raise GatewayError("permission_denied", "Only platform_admin may change legal_hold")
        floor = max(deps.get_settings(request).governance_audit_floor_days,
                    MIN_AUDIT_RETENTION_DAYS, cur.retention_days.get("audit_events") or 0)
        new_audit = body.retention_days.get("audit_events")
        if new_audit is not None and new_audit < floor:
            raise GatewayError("permission_denied",
                               f"audit_events retention below {floor} days requires platform_admin")
    await put_policy(_store(request).engine, tid, body)
    if body.legal_hold != cur.legal_hold:
        await log_action(request, identity, "governance.legal_hold",
                         f"tenant:{tid}:{'on' if body.legal_hold else 'off'}")
    await log_action(request, identity, "governance.policy_update", f"tenant:{tid}")
    return {"tenant_id": tid, **body.model_dump()}


# ---- purge
async def _purge_one(store, tid: str, dry_run: bool, actor: str, request_id: str | None,
                     now: datetime | None = None):
    res = await svc.purge_tenant(store, tid, dry_run=dry_run, now=now)
    blocked = res.get("blocked")
    await svc.audit_event(
        store, actor=actor, tenant_id=tid, action="governance.purge", resource=f"tenant:{tid}",
        decision="deny" if blocked else "allow", request_id=request_id,
        reason=f"dry_run={dry_run} blocked={blocked} counts={res['counts']}")
    return res


@router.post("/admin/governance/purge")
async def purge(request: Request, identity: Gov, body: PurgeIn | None = None) -> dict:
    body = body or PurgeIn()
    st = _store(request)
    if body.as_of is not None and not _platform(identity):
        raise GatewayError("permission_denied", "as_of requires platform_admin")
    tid = await scope(request, identity, body.tenant_id)
    tids = [tid] if tid else await list_policy_tenants(st.engine)
    results = [await _purge_one(st, x, body.dry_run, identity.subject, rid(request), body.as_of)
               for x in tids]
    return {"dry_run": body.dry_run, "tenants": len(results), "results": results}


def _cron_ok(request: Request) -> None:
    secret = deps.get_settings(request).cron_secret
    if not secret:
        raise GatewayError("not_found", "cron endpoint disabled (CRON_SECRET not set)")
    supplied = request.headers.get("x-cron-secret") or ""
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        supplied = supplied or auth[7:].strip()
    if not supplied or not hmac.compare_digest(supplied.encode(), secret.encode()):
        raise GatewayError("invalid_token", "invalid cron credentials")


@router.get("/cron/purge", operation_id="cron_purge_get")
@router.post("/cron/purge", operation_id="cron_purge_post")
async def cron_purge(request: Request, dry_run: bool = False) -> dict:
    _cron_ok(request)
    st = _store(request)
    results = [await _purge_one(st, x, dry_run, "cron", rid(request))
               for x in await list_policy_tenants(st.engine)]
    return {"dry_run": dry_run, "tenants": len(results), "results": results}


# ---- erasure / export / offboarding
async def _guard_hold(st, tid: str) -> None:
    pol = await get_policy(st.engine, tid, fresh=True)
    if pol and pol.legal_hold:
        raise _conflict("tenant is under legal hold; erasure and purge are frozen")


@router.post("/admin/governance/erasure")
async def erasure(request: Request, identity: Gov, body: ErasureIn) -> dict:
    if not body.user_id and not body.request_ids:
        raise invalid("user_id or request_ids is required")
    st = _store(request)
    tid = await need_tenant(request, identity, body.tenant_id)
    await _guard_hold(st, tid)
    res = await svc.erase_subject(st, tid, user_id=body.user_id, request_ids=body.request_ids,
                                  mode=body.mode, dry_run=body.dry_run,
                                  pepper=deps.get_settings(request).effective_pepper)
    subject = body.user_id or ",".join(sorted(body.request_ids))
    receipt = svc.make_receipt(tid, subject, "subject_erasure", body.mode, res["counts"],
                               {"dry_run": body.dry_run})
    if not body.dry_run:
        await svc.audit_event(
            st, actor=identity.subject, tenant_id=tid, action="governance.erasure",
            resource=f"subject:{receipt['subject_hash']}", request_id=rid(request),
            reason=f"receipt={receipt['receipt_id']} hash={receipt['receipt_hash']} "
                   f"mode={body.mode} counts={res['counts']}")
    return {"receipt": receipt, "total": res["total"]}


@router.get("/admin/governance/export")
async def export(request: Request, identity: Gov, tenant_id: str | None = None,
                 format: Literal["json", "ndjson"] = "json"):
    st = _store(request)
    tid = await need_tenant(request, identity, tenant_id)
    await ensure_tenant(request, tid)
    data = await svc.collect_tenant(st, tid)
    manifest, bundle = svc.build_bundle(tid, data, format)
    await svc.audit_event(st, actor=identity.subject, tenant_id=tid, action="governance.export",
                          resource=f"tenant:{tid}", request_id=rid(request),
                          reason=f"sha256={manifest['sha256']} counts={manifest['counts']}")
    if format == "ndjson":
        return PlainTextResponse(bundle, media_type="application/x-ndjson",
                                 headers={"X-Bundle-SHA256": manifest["sha256"]})
    return bundle


@router.post("/admin/governance/offboard")
async def offboard(request: Request, identity: Gov, body: OffboardIn) -> dict:
    st = _store(request)
    tid = await need_tenant(request, identity, body.tenant_id)
    await ensure_tenant(request, tid)
    if body.erase:
        if not _platform(identity):
            raise GatewayError("permission_denied", "tenant erasure requires platform_admin")
        if body.confirm != tid:
            raise invalid("confirm must equal tenant_id to erase a tenant")
        if not body.export:
            raise invalid("erase requires export=true so the data can be handed over first")
        await _guard_hold(st, tid)
    out: dict[str, Any] = {"tenant_id": tid}
    manifest = None
    if body.export:
        data = await svc.collect_tenant(st, tid)
        manifest, bundle = svc.build_bundle(tid, data, body.format)
        out["manifest"] = manifest
        out["bundle"] = bundle
        await svc.audit_event(st, actor=identity.subject, tenant_id=tid,
                              action="governance.export", resource=f"tenant:{tid}",
                              request_id=rid(request), reason=f"sha256={manifest['sha256']}")
    if body.erase:
        counts = await svc.erase_tenant(st, tid)
        receipt = svc.make_receipt(tid, None, "tenant_offboarding", "delete", counts,
                                   {"export_sha256": manifest["sha256"] if manifest else None})
        await svc.audit_event(
            st, actor=identity.subject, tenant_id=tid, action="governance.offboard_erase",
            resource=f"tenant:{tid}", request_id=rid(request),
            reason=f"receipt={receipt['receipt_id']} hash={receipt['receipt_hash']} "
                   f"counts={counts}")
        out["receipt"] = receipt
    return out


# ---- residency + encrypted log text
@router.get("/admin/governance/regions")
async def regions(request: Request, identity: Gov) -> dict:
    from ..governance.residency import _provider_regions

    st = _store(request)
    pr = await _provider_regions(st.engine)
    models = await st.models.list()
    return {"models": [{"alias": m.alias, "provider": m.provider,
                        "region": model_region(m, pr)} for m in models]}


@router.get("/admin/governance/logs/{request_id}")
async def read_log(request: Request, identity: Gov, request_id: str,
                   decrypt: bool = Query(False)) -> dict:
    st = _store(request)
    scope_tid = await scope(request, identity, None)
    rec = await st.logs.get(request_id, scope_tid)
    if rec is None:
        raise not_found("Log")
    d = rec.model_dump(mode="json")
    d["encrypted"] = bool(str(d.get("prompt_preview") or "").startswith("gwe1.")
                          or str(d.get("response_preview") or "").startswith("gwe1."))
    if decrypt:
        try:
            for f in ("prompt_preview", "response_preview"):
                d[f] = open_text(rec.tenant_id, request_id, d[f])
        except CryptoError:
            raise GatewayError("internal_error", "log text could not be decrypted") from None
        await svc.audit_event(st, actor=identity.subject, tenant_id=rec.tenant_id,
                              action="governance.log_decrypt", resource=f"log:{request_id}",
                              request_id=rid(request))
    return d
