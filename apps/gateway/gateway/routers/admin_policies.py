"""/admin/policies, guardrails, prompt templates (C8)."""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from ..authz import PolicyEngine, require
from ..contracts.admin import (
    GuardrailTestRequest,
    GuardrailTestResult,
    Page,
    PromptTemplate,
)
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..contracts.policy import (
    EffectivePolicy,
    GuardrailPolicy,
    ModelPolicy,
    ModerationPolicy,
    ResponseValidationPolicy,
    RetryPolicy,
    pii_mode_looser,
)
from ..core.ids import new_id
from ..guardrails.content import check_input
from ..guardrails.pii import redact_text
from .admin_common import (
    CursorQ,
    LimitQ,
    log_action,
    need_tenant,
    not_found,
    paged,
    scope,
    store_of,
)
from .admin_models import Ok

router = APIRouter(tags=["admin:policies"])

PoliciesAdmin = Annotated[Identity, Depends(require("policies:manage"))]
GuardrailsAdmin = Annotated[Identity, Depends(require("guardrails:manage"))]
TemplatesAdmin = Annotated[Identity, Depends(require("templates:manage"))]


class PolicyIn(BaseModel):
    tenant_id: str | None = None
    application_id: str | None = None
    model_alias: str = Field("*", min_length=1)
    allowed: bool = True
    max_tokens: int | None = Field(None, ge=1)
    daily_token_budget: int | None = Field(None, ge=0)
    daily_cost_budget_usd: float | None = Field(None, ge=0)
    rpm_limit: int | None = Field(None, ge=1)
    locked: bool | None = None  # platform_admin only; None = keep existing / unlocked


def _is_platform(identity: Identity) -> bool:
    return "platform_admin" in identity.roles


def _locked_denied(what: str) -> GatewayError:
    return GatewayError("permission_denied",
                        f"{what} is locked by the platform and cannot be changed by a tenant admin")


async def _check_app(request: Request, tenant_id: str, application_id: str | None) -> None:
    if application_id is not None and \
            await store_of(request).applications.get(application_id, tenant_id) is None:
        raise not_found("Application")


# ---- policies
@router.get("/policies/effective", response_model=EffectivePolicy)
async def effective_policy(
    request: Request, identity: PoliciesAdmin, alias: str, tenant_id: str | None = None,
    application_id: str | None = None,
):
    tid = await need_tenant(request, identity, tenant_id)
    await _check_app(request, tid, application_id)
    probe = Identity(subject="admin-preview", tenant_id=tid, application_id=application_id,
                     roles=frozenset({"app"}), auth_method="jwt")
    engine = PolicyEngine(store_of(request), request.app.state.settings)
    return await engine.effective_model_policy(probe, alias)


@router.get("/policies", response_model=Page[ModelPolicy])
async def list_policies(request: Request, identity: PoliciesAdmin, tenant_id: str | None = None,
                        limit: LimitQ = 50, cursor: CursorQ = None):
    tid = await scope(request, identity, tenant_id)
    items, nxt = await paged(store_of(request).policies.list(tid, limit, cursor))
    return Page[ModelPolicy](items=items, next_cursor=nxt)


@router.post("/policies", response_model=ModelPolicy, status_code=201)
async def create_policy(body: PolicyIn, request: Request, identity: PoliciesAdmin):
    tid = await need_tenant(request, identity, body.tenant_id)
    await _check_app(request, tid, body.application_id)
    if body.locked and not _is_platform(identity):
        raise GatewayError("permission_denied", "Only a platform admin can lock a policy")
    pol = ModelPolicy(id=new_id("pol"), **body.model_dump(exclude={"tenant_id", "locked"}),
                      locked=bool(body.locked), tenant_id=tid)
    await store_of(request).policies.create(pol)
    await log_action(request, identity, "policies:create", f"policy:{pol.id}")
    return pol


@router.put("/policies/{policy_id}", response_model=ModelPolicy)
async def update_policy(policy_id: str, body: PolicyIn, request: Request,
                        identity: PoliciesAdmin):
    st = store_of(request)
    existing = await st.policies.get(policy_id, await scope(request, identity, None))
    if existing is None:
        raise not_found("Policy")
    if not _is_platform(identity):
        if existing.locked:
            raise _locked_denied("Policy")
        if body.locked:
            raise GatewayError("permission_denied", "Only a platform admin can lock a policy")
    await _check_app(request, existing.tenant_id, body.application_id)
    locked = existing.locked if body.locked is None else body.locked
    pol = ModelPolicy(id=existing.id, tenant_id=existing.tenant_id, locked=locked,
                      **body.model_dump(exclude={"tenant_id", "locked"}))
    updated = await st.policies.update(pol)
    await log_action(request, identity, "policies:update", f"policy:{policy_id}")
    return updated


@router.delete("/policies/{policy_id}", response_model=Ok)
async def delete_policy(policy_id: str, request: Request, identity: PoliciesAdmin):
    tid = await scope(request, identity, None)
    st = store_of(request)
    existing = await st.policies.get(policy_id, tid)
    if existing is None:
        raise not_found("Policy")
    if existing.locked and not _is_platform(identity):
        raise _locked_denied("Policy")
    if not await st.policies.delete(policy_id, tid):
        raise not_found("Policy")
    await log_action(request, identity, "policies:delete", f"policy:{policy_id}")
    return Ok()


# ---- guardrails
class GuardrailPolicyIn(BaseModel):
    pii_mode: Literal["off", "redact", "redact_restore", "block"] = "redact"
    pii_types: list[str] = Field(default_factory=list)
    blocked_terms: list[str] = Field(default_factory=list)
    injection_detection: bool = True
    max_input_chars: int = Field(100000, ge=1)
    output_pii_redaction: bool = True
    moderation: ModerationPolicy = Field(default_factory=ModerationPolicy)
    response_validation: ResponseValidationPolicy = Field(
        default_factory=ResponseValidationPolicy)  # UC53
    retry: RetryPolicy = Field(default_factory=RetryPolicy)  # UC54
    # Platform floor for pii_mode. None = keep the existing floor. Only platform_admin may
    # change it; a tenant admin may not set pii_mode looser than the floor.
    min_pii_mode: Literal["off", "redact", "redact_restore", "block"] | None = None


async def _tenant_for_guardrails(request, identity, tenant_id) -> str:
    from .admin_common import ensure_tenant
    tid = await scope(request, identity, tenant_id) or tenant_id
    await ensure_tenant(request, tid)
    return tid


@router.get("/tenants/{tenant_id}/guardrails", response_model=GuardrailPolicy)
async def get_guardrails(tenant_id: str, request: Request, identity: GuardrailsAdmin):
    tid = await _tenant_for_guardrails(request, identity, tenant_id)
    return await store_of(request).guardrails.get(tid) or GuardrailPolicy(tenant_id=tid)


@router.put("/tenants/{tenant_id}/guardrails", response_model=GuardrailPolicy)
async def put_guardrails(tenant_id: str, body: GuardrailPolicyIn, request: Request,
                         identity: GuardrailsAdmin):
    tid = await _tenant_for_guardrails(request, identity, tenant_id)
    st = store_of(request)
    current = await st.guardrails.get(tid)
    floor = current.min_pii_mode if current else "off"
    data = body.model_dump(exclude={"min_pii_mode"})
    if _is_platform(identity):
        if body.min_pii_mode is not None:
            floor = body.min_pii_mode
    else:
        if body.min_pii_mode is not None and body.min_pii_mode != floor:
            raise GatewayError("permission_denied",
                               "Only a platform admin can change min_pii_mode")
        if pii_mode_looser(body.pii_mode, floor):
            raise GatewayError(
                "permission_denied",
                f"pii_mode cannot be looser than the platform floor '{floor}'")
    saved = await st.guardrails.put(
        GuardrailPolicy(tenant_id=tid, min_pii_mode=floor, **data))
    await log_action(request, identity, "guardrails:update", f"guardrails:{tid}")
    return saved


@router.post("/guardrails/test", response_model=GuardrailTestResult)
async def test_guardrails(body: GuardrailTestRequest, request: Request,
                          identity: GuardrailsAdmin):
    tid = await scope(request, identity, body.tenant_id)
    policy = (await store_of(request).guardrails.get(tid) if tid else None) \
        or GuardrailPolicy(tenant_id=tid or "")
    findings: list[dict] = []
    redacted = body.text
    if policy.pii_mode != "off":
        res = redact_text(body.text, policy.pii_types or None)
        redacted, findings = res.text, [f.model_dump() for f in res.findings]
    verdict = check_input([{"role": "user", "content": body.text}], policy).model_dump()
    if policy.pii_mode == "block" and findings:
        verdict = {"action": "block", "reasons": [*verdict["reasons"], "pii_blocked"]}
    return GuardrailTestResult(redacted_text=redacted, findings=findings, verdict=verdict)


# ---- prompt templates
_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][\w.]*)\s*\}\}")


class TemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    template: str = Field(min_length=1)
    tenant_id: str | None = None


@router.get("/prompt-templates", response_model=Page[PromptTemplate])
async def list_templates(request: Request, identity: TemplatesAdmin,
                         tenant_id: str | None = None, limit: LimitQ = 50,
                         cursor: CursorQ = None):
    tid = await need_tenant(request, identity, tenant_id)
    items, nxt = await paged(store_of(request).templates.list(tid, limit, cursor))
    return Page[PromptTemplate](items=items, next_cursor=nxt)


@router.post("/prompt-templates", response_model=PromptTemplate, status_code=201)
async def create_template(body: TemplateCreate, request: Request, identity: TemplatesAdmin):
    tid = await need_tenant(request, identity, body.tenant_id)
    st = store_of(request)
    latest = await st.templates.get(tid, body.name)
    tpl = PromptTemplate(
        id=new_id("tpl"), tenant_id=tid, name=body.name,
        version=(latest.version + 1) if latest else 1, template=body.template,
        variables=list(dict.fromkeys(_VAR_RE.findall(body.template))),
        created_at=datetime.now(UTC))
    await st.templates.create(tpl)
    await log_action(request, identity, "templates:create",
                     f"template:{tid}/{body.name}@{tpl.version}")
    return tpl


@router.get("/prompt-templates/{name}", response_model=PromptTemplate)
async def get_template(name: str, request: Request, identity: TemplatesAdmin,
                       version: Annotated[int | None, Query(ge=1)] = None,
                       tenant_id: str | None = None):
    tid = await need_tenant(request, identity, tenant_id)
    tpl = await store_of(request).templates.get(tid, name, version)
    if tpl is None:
        raise not_found("Template")
    return tpl

