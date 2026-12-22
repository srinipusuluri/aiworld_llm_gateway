"""Snapshots, diffs, version recording and appliers shared by the config-management features."""
from __future__ import annotations

import logging
import re
from typing import Any

from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..contracts.limits import LimitPolicy
from ..contracts.policy import GuardrailPolicy, ModelPolicy, pii_mode_looser
from ..contracts.registry import ModelConfig, RouteAlias
from ..storage.sql.config_store import PLATFORM_TENANT, content_hash

log = logging.getLogger("gateway.config_mgmt")

KINDS = ("policy", "guardrails", "limit", "model", "route")
PLATFORM_KINDS = ("model", "route")
_VOLATILE = {"created_at", "updated_at"}
_SECRET_KEY = re.compile(r"(secret|password|api_?key|credential|authorization|private_key)", re.I)

# log_action action -> (kind, resource prefix)
_ACTION_MAP = {
    "policies": ("policy", "policy:"), "guardrails": ("guardrails", "guardrails:"),
    "limits": ("limit", "limit_policy:"), "models": ("model", "model:"),
    "routes": ("route", "route:"),
}


def is_platform(identity: Identity) -> bool:
    return "platform_admin" in identity.roles


def strip_secrets(obj: Any) -> Any:
    """Drop anything credential-like (bundles and versions never carry secrets)."""
    if isinstance(obj, dict):
        return {k: strip_secrets(v) for k, v in obj.items() if not _SECRET_KEY.search(k)}
    if isinstance(obj, list):
        return [strip_secrets(v) for v in obj]
    return obj


def _dump(m) -> dict:
    return strip_secrets({k: v for k, v in m.model_dump(mode="json").items()
                          if k not in _VOLATILE})


async def snapshot(store, kind: str, resource_id: str) -> tuple[str | None, dict | None]:
    """Current stored content of a resource -> (tenant_id, content) or (None, None) if absent."""
    if kind == "policy":
        p = await store.policies.get(resource_id, None)
        return (p.tenant_id, _dump(p)) if p else (None, None)
    if kind == "guardrails":
        g = await store.guardrails.get(resource_id)
        return (resource_id, _dump(g)) if g else (None, None)
    if kind == "limit":
        lp = await store.limits.get(resource_id, None)
        return (lp.tenant_id, _dump(lp)) if lp else (None, None)
    if kind == "model":
        m = await store.models.get(resource_id)
        return (PLATFORM_TENANT, _dump(m)) if m else (None, None)
    if kind == "route":
        r = await store.routes.get(resource_id)
        return (PLATFORM_TENANT, _dump(r)) if r else (None, None)
    raise GatewayError("invalid_request", f"unknown config kind '{kind}'")


# ---------------------------------------------------------------- diff
def diff_docs(a: Any, b: Any, path: str = "") -> list[dict]:
    """JSON-patch style ops (add/remove/replace) with a readable `text` line each."""
    ops: list[dict] = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            p = f"{path}/{k}"
            if k not in a:
                ops.append({"op": "add", "path": p, "value": b[k]})
            elif k not in b:
                ops.append({"op": "remove", "path": p, "old": a[k]})
            else:
                ops.extend(diff_docs(a[k], b[k], p))
    elif a != b:
        ops.append({"op": "replace", "path": path or "/", "old": a, "value": b})
    for o in ops:
        if o["op"] == "add":
            o["text"] = f"+ {o['path']} = {o['value']!r}"
        elif o["op"] == "remove":
            o["text"] = f"- {o['path']} (was {o['old']!r})"
        else:
            o["text"] = f"~ {o['path']}: {o['old']!r} -> {o['value']!r}"
    return ops


def diff_versions(old: dict | None, new: dict | None) -> list[dict]:
    if old is None and new is None:
        return []
    if old is None:
        return [{"op": "create", "path": "/", "value": new, "text": "+ resource created"}]
    if new is None:
        return [{"op": "delete", "path": "/", "old": old, "text": "- resource deleted"}]
    return diff_docs(old, new)


# ---------------------------------------------------------------- recording
def _actor(identity: Identity) -> str:
    return identity.subject


async def record_version(store, identity: Identity, *, kind: str, resource_id: str,
                         tenant_id: str, content: dict | None, action: str, reason: str = "",
                         source_version: int | None = None) -> dict | None:
    """Append an immutable version row. Skips no-op saves (same hash as the latest version)."""
    prev = await store.config.latest(tenant_id, kind, resource_id)
    h = content_hash(content)
    if prev and prev["content_hash"] == h and action not in ("rollback", "import"):
        return None
    diff = diff_versions(prev["content"] if prev else None, content)
    return await store.config.add_version({
        "tenant_id": tenant_id, "kind": kind, "resource_id": resource_id, "action": action,
        "content": content, "content_hash": h, "diff": diff, "actor": _actor(identity),
        "reason": (reason or "")[:2000], "source_version": source_version})


async def on_admin_action(request, identity: Identity, action: str, resource: str) -> None:
    """Hook called from admin_common.log_action: version every policy/config save path."""
    ns, _, verb = action.partition(":")
    spec = _ACTION_MAP.get(ns)
    if spec is None or verb not in ("create", "update", "delete") or \
            not resource.startswith(spec[1]):
        return
    kind, prefix = spec
    rid = resource[len(prefix):]
    store = request.app.state.store
    tenant, content = await snapshot(store, kind, rid)
    if tenant is None:  # deleted: recover owner from the last recorded version
        last = await store.config.latest_any_tenant(kind, rid)
        tenant = last["tenant_id"] if last else (
            PLATFORM_TENANT if kind in PLATFORM_KINDS else identity.effective_tenant_id)
        if tenant is None:
            return
        if last and last["content"] is None:
            return
    reason = request.headers.get("x-change-reason", "")
    await record_version(store, identity, kind=kind, resource_id=rid, tenant_id=tenant,
                         content=content, action="delete" if content is None else verb,
                         reason=reason)


# ---------------------------------------------------------------- appliers
def _denied(msg: str) -> GatewayError:
    return GatewayError("permission_denied", msg)


async def apply_content(store, identity: Identity, kind: str, tenant_id: str, rid: str,
                        content: dict | None, *, enforcer=None) -> dict | None:
    """Write `content` as the live state of the resource (None deletes it). Enforces the same
    lock / floor / platform-only rules as the regular admin save paths. Returns new snapshot."""
    platform = is_platform(identity)
    if kind in PLATFORM_KINDS and not platform:
        raise _denied(f"{kind} configuration can only be changed by a platform admin")
    _, current = await snapshot(store, kind, rid)

    if kind == "policy":
        if not platform and current and current.get("locked"):
            raise _denied("Policy is locked by the platform and cannot be changed")
        if content is None:
            await store.policies.delete(rid, tenant_id)
        else:
            data = {**content, "id": rid, "tenant_id": tenant_id}
            if not platform:
                data["locked"] = bool(current and current.get("locked"))
                if content.get("locked") and not (current and current.get("locked")):
                    raise _denied("Only a platform admin can lock a policy")
            pol = ModelPolicy(**data)
            if pol.application_id and \
                    await store.applications.get(pol.application_id, tenant_id) is None:
                raise GatewayError("invalid_request",
                                   f"application '{pol.application_id}' does not exist")
            if current:
                await store.policies.update(pol)
            else:
                await store.policies.create(pol)
    elif kind == "guardrails":
        if content is None:
            raise GatewayError("invalid_request", "guardrails cannot be deleted")
        floor = (await store.guardrails.get(tenant_id))
        floor_mode = floor.min_pii_mode if floor else "off"
        data = {**content, "tenant_id": tenant_id}
        if not platform:
            data["min_pii_mode"] = floor_mode
            if pii_mode_looser(data.get("pii_mode", "redact"), floor_mode):
                raise _denied(f"pii_mode cannot be looser than the platform floor "
                              f"'{floor_mode}'")
        await store.guardrails.put(GuardrailPolicy(**data))
    elif kind == "limit":
        if not platform and current and current.get("locked"):
            raise _denied("Limit policy is locked by the platform and cannot be changed")
        if content is None:
            await store.limits.delete(rid, tenant_id)
        else:
            data = {**content, "id": rid, "tenant_id": tenant_id}
            if not platform:
                data["locked"] = bool(current and current.get("locked"))
                if content.get("locked") and not (current and current.get("locked")):
                    raise _denied("Only a platform admin can lock a policy")
            lp = LimitPolicy(**data)
            if current:
                await store.limits.update(lp)
            else:
                await store.limits.create(lp)
        if enforcer is not None:
            enforcer.invalidate()
    elif kind == "model":
        if content is None:
            await store.models.delete(rid)
        else:
            await store.models.upsert(ModelConfig(**{**content, "alias": rid}))
    elif kind == "route":
        if content is None:
            await store.routes.delete(rid)
        else:
            await store.routes.upsert(RouteAlias(**{**content, "alias": rid}))
    else:
        raise GatewayError("invalid_request", f"unknown config kind '{kind}'")
    return (await snapshot(store, kind, rid))[1]
