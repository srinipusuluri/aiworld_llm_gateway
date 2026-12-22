"""UC63: draft -> publish workflow, staged / scheduled activation helpers."""
from __future__ import annotations

from datetime import UTC, datetime

from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..contracts.policy import GuardrailPolicy, ModelPolicy, pii_mode_looser
from ..core.ids import new_id
from ..storage.sql.config_store import rollout_applies
from .core import apply_content, is_platform, record_version, snapshot

DRAFT_KINDS = ("policy", "guardrails", "limit")
STAGED_KINDS = ("policy",)  # lazily evaluated overlay exists for policies only


def _denied(msg: str) -> GatewayError:
    return GatewayError("permission_denied", msg)


async def validate_draft(store, identity: Identity, kind: str, tenant_id: str,
                         resource_id: str | None, content: dict) -> tuple[str, dict]:
    """Validate shape + lock/floor rules. Returns (resource_id, normalised content)."""
    platform = is_platform(identity)
    if kind == "policy":
        rid = resource_id or new_id("pol")
        _, cur = await snapshot(store, "policy", rid)
        if resource_id and cur is None:
            raise GatewayError("not_found", "Policy not found")
        if cur and cur["tenant_id"] != tenant_id:
            raise GatewayError("not_found", "Policy not found")
        if not platform:
            if cur and cur.get("locked"):
                raise _denied("Policy is locked by the platform and cannot be changed")
            if content.get("locked"):
                raise _denied("Only a platform admin can lock a policy")
        try:
            pol = ModelPolicy(**{**content, "id": rid, "tenant_id": tenant_id,
                                 "locked": bool(content.get("locked") or
                                                (cur and cur.get("locked")))})
        except Exception as exc:  # noqa: BLE001
            raise GatewayError("invalid_request", f"invalid policy content: {exc}") from exc
        if pol.application_id and \
                await store.applications.get(pol.application_id, tenant_id) is None:
            raise GatewayError("invalid_request",
                               f"application '{pol.application_id}' does not exist")
        return rid, pol.model_dump(mode="json")
    if kind == "guardrails":
        cur_g = await store.guardrails.get(tenant_id)
        floor = cur_g.min_pii_mode if cur_g else "off"
        data = {**content, "tenant_id": tenant_id}
        if not platform:
            data["min_pii_mode"] = floor
            if pii_mode_looser(data.get("pii_mode", "redact"), floor):
                raise _denied(f"pii_mode cannot be looser than the platform floor '{floor}'")
        try:
            return tenant_id, GuardrailPolicy(**data).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001
            raise GatewayError("invalid_request", f"invalid guardrails: {exc}") from exc
    if kind == "limit":
        from ..contracts.limits import LimitPolicy
        rid = resource_id or new_id("lim")
        _, cur = await snapshot(store, "limit", rid)
        if resource_id and cur is None:
            raise GatewayError("not_found", "Limit policy not found")
        if not platform and ((cur and cur.get("locked")) or content.get("locked")):
            raise _denied("Limit policy is locked by the platform")
        try:
            lp = LimitPolicy(**{**content, "id": rid, "tenant_id": tenant_id})
        except Exception as exc:  # noqa: BLE001
            raise GatewayError("invalid_request", f"invalid limit policy: {exc}") from exc
        out = lp.model_dump(mode="json")
        return rid, {k: v for k, v in out.items() if k not in ("created_at", "updated_at")}
    raise GatewayError("invalid_request", f"drafts support kinds {list(DRAFT_KINDS)}")


def parse_when(value) -> datetime:
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(
            str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise GatewayError("invalid_request", "activate_at must be an ISO-8601 time") from exc
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


async def materialize(store, identity: Identity, draft: dict, *, action: str, enforcer=None
                      ) -> dict | None:
    """Write the draft content as live config, record a version, mark the draft published."""
    new = await apply_content(store, identity, draft["kind"], draft["tenant_id"],
                              draft["resource_id"], draft["content"], enforcer=enforcer)
    ver = await record_version(
        store, identity, kind=draft["kind"], resource_id=draft["resource_id"],
        tenant_id=draft["tenant_id"], content=new, action=action,
        reason=draft.get("reason") or f"draft {draft['id']}")
    await store.config.update_draft(draft["id"], status="published",
                                    published_by=identity.subject,
                                    published_at=datetime.now(UTC))
    return ver


async def finalize_due(store, tenant_id: str | None, enforcer=None) -> int:
    """Lazily materialize scheduled rollouts whose time has passed (called from admin reads;
    enforcement itself never depends on this - the read-path overlay already applies them)."""
    now = datetime.now(UTC)
    drafts, _ = await store.config.list_drafts(tenant_id, "scheduled", 200, None)
    n = 0
    for d in drafts:
        if not rollout_applies("scheduled", d["rollout"], None, now):
            continue
        actor = Identity(subject=f"{d['published_by'] or d['created_by']} (scheduled)",
                         tenant_id=d["tenant_id"], roles=frozenset({"tenant_admin"}),
                         auth_method="jwt")
        try:
            await materialize(store, actor, d, action="publish", enforcer=enforcer)
            n += 1
        except GatewayError:
            continue  # stays live via the overlay; an admin can resolve the conflict
    return n
