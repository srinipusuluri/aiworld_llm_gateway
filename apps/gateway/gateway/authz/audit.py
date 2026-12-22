"""Audit trail writer."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from ..contracts.admin import AuditEvent
from ..contracts.identity import Identity


def _event(identity: Identity, action: str, resource: str, decision: str, reason: str,
           request_id: str | None, tenant_id: str | None) -> AuditEvent:
    return AuditEvent(
        id=f"aud_{uuid.uuid4().hex[:20]}", ts=datetime.now(UTC), actor=identity.subject,
        tenant_id=tenant_id, action=action, resource=resource, decision=decision,
        reason=reason, request_id=request_id)


async def audit(store, identity: Identity, action: str, resource: str, decision,
                request_id: str | None = None) -> None:
    """Write an audit row. `decision` is a Decision-like object (allowed, reason) or a
    plain "allow"/"deny" string. Impersonation (acting_tenant_id) is audited separately."""
    if isinstance(decision, str):
        verdict, reason = decision, ""
    else:
        verdict, reason = ("allow" if decision.allowed else "deny"), decision.reason
    tenant = identity.effective_tenant_id
    await store.audit.insert(
        _event(identity, action, resource, verdict, reason, request_id, tenant))
    if identity.acting_tenant_id:
        await store.audit.insert(_event(
            identity, "impersonate", f"tenant:{identity.acting_tenant_id}", "allow",
            f"platform_admin acting as tenant (during {action} on {resource})",
            request_id, identity.acting_tenant_id))
