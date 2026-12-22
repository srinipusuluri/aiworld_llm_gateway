"""UC62: export/import config bundles (versioned schema, no secrets, dry-run + conflicts)."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..storage.sql.config_store import PLATFORM_TENANT, content_hash
from .core import (
    PLATFORM_KINDS,
    apply_content,
    diff_docs,
    is_platform,
    record_version,
    snapshot,
    strip_secrets,
)

SCHEMA = "llm-gateway-config"
SCHEMA_VERSION = 1
SECTIONS = ("policies", "guardrails", "limits", "models", "routes")
_ID_FIELDS = {"id", "tenant_id", "created_at", "updated_at"}


async def _all(page_fn) -> list:
    out, cursor = [], None
    while True:
        items, cursor = await page_fn(cursor)
        out.extend(items)
        if not cursor:
            return out


def _clean(d: dict, drop=_ID_FIELDS) -> dict:
    return {k: v for k, v in d.items() if k not in drop}


async def export_bundle(store, identity: Identity, tenant_id: str,
                        include: list[str] | None = None) -> dict:
    include = [s for s in (include or SECTIONS) if s in SECTIONS]
    notes: list[str] = []
    contents: dict[str, Any] = {}
    if "policies" in include:
        pols = await _all(lambda c: store.policies.list(tenant_id, 200, c))
        contents["policies"] = sorted(
            (_clean(p.model_dump(mode="json")) for p in pols),
            key=lambda x: (x.get("application_id") or "", x["model_alias"]))
    if "guardrails" in include:
        g = await store.guardrails.get(tenant_id)
        contents["guardrails"] = _clean(g.model_dump(mode="json")) if g else None
    if "limits" in include:
        lims = await _all(lambda c: store.limits.list(tenant_id, None, 200, c))
        contents["limits"] = sorted(
            (_clean(lp.model_dump(mode="json")) for lp in lims),
            key=lambda x: (x["scope"], x["scope_id"]))
    for sec, fn in (("models", store.models.list), ("routes", store.routes.list)):
        if sec in include:
            if is_platform(identity):
                contents[sec] = sorted((_clean(m.model_dump(mode="json"), {"x"})
                                        for m in await fn()), key=lambda x: x["alias"])
            else:
                notes.append(f"{sec} omitted: platform_admin only")
    contents = strip_secrets(contents)
    return {
        "schema": SCHEMA, "schema_version": SCHEMA_VERSION,
        "exported_at": datetime.now(UTC).isoformat(), "exported_by": identity.subject,
        "source_tenant": tenant_id, "secrets_included": False, "notes": notes,
        "contents": contents, "content_hash": content_hash(contents)}


def validate_bundle(bundle: dict) -> tuple[dict, list[str]]:
    """Returns (contents, warnings); raises 400 on a malformed / unsupported / tampered bundle."""
    if not isinstance(bundle, dict) or bundle.get("schema") != SCHEMA:
        raise GatewayError("invalid_request", f"not a '{SCHEMA}' bundle")
    ver = bundle.get("schema_version")
    if not isinstance(ver, int) or ver > SCHEMA_VERSION or ver < 1:
        raise GatewayError("invalid_request",
                           f"unsupported schema_version {ver!r} (this gateway reads <= "
                           f"{SCHEMA_VERSION})")
    contents = bundle.get("contents")
    if not isinstance(contents, dict):
        raise GatewayError("invalid_request", "bundle.contents missing")
    if bundle.get("content_hash") and bundle["content_hash"] != content_hash(contents):
        raise GatewayError("invalid_request", "bundle content_hash mismatch (modified?)")
    warnings = []
    clean = strip_secrets(contents)
    if clean != contents:
        warnings.append("secret-like fields were present in the bundle and were ignored")
    unknown = [k for k in clean if k not in SECTIONS]
    if unknown:
        warnings.append(f"unknown sections ignored: {unknown}")
    return {k: v for k, v in clean.items() if k in SECTIONS}, warnings


def _item(kind: str, key: str, action: str, reason: str = "", diff=None, **extra) -> dict:
    return {"kind": kind, "key": key, "action": action, "reason": reason,
            "diff": diff or [], **extra}


async def plan_import(store, identity: Identity, tenant_id: str, contents: dict) -> list[dict]:
    """Compare bundle to the target tenant; classify each item (no writes)."""
    from ..contracts.limits import LimitPolicy
    from ..contracts.policy import GuardrailPolicy, ModelPolicy, pii_mode_looser
    from ..contracts.registry import ModelConfig, RouteAlias
    platform = is_platform(identity)
    items: list[dict] = []

    existing_pols = await _all(lambda c: store.policies.list(tenant_id, 200, c))
    by_key = {(p.application_id, p.model_alias): p for p in existing_pols}
    for raw in contents.get("policies") or []:
        key = f"{raw.get('application_id') or '*'}/{raw.get('model_alias', '*')}"
        try:
            new = ModelPolicy(id="x", tenant_id=tenant_id, **_clean(raw))
        except Exception as exc:  # noqa: BLE001
            items.append(_item("policy", key, "conflict", f"invalid policy: {str(exc)[:120]}"))
            continue
        cur = by_key.get((new.application_id, new.model_alias))
        if new.application_id and await store.applications.get(
                new.application_id, tenant_id) is None:
            items.append(_item("policy", key, "conflict",
                               f"application '{new.application_id}' missing in target"))
        elif not platform and new.locked and not (cur and cur.locked):
            items.append(_item("policy", key, "conflict", "only a platform admin can lock"))
        elif not platform and cur and cur.locked:
            items.append(_item("policy", key, "conflict", "target policy is locked", rid=cur.id))
        else:
            rid = cur.id if cur else None
            body = _clean(new.model_dump(mode="json"))
            old = _clean(cur.model_dump(mode="json")) if cur else None
            if cur is None:
                items.append(_item("policy", key, "create", content=new.model_dump(mode="json")))
            elif body == old:
                items.append(_item("policy", key, "unchanged", rid=rid))
            else:
                items.append(_item("policy", key, "update", diff=diff_docs(old, body), rid=rid,
                                   content=new.model_dump(mode="json")))

    g = contents.get("guardrails")
    if g:
        cur = await store.guardrails.get(tenant_id)
        floor = cur.min_pii_mode if cur else "off"
        try:
            new_g = GuardrailPolicy(tenant_id=tenant_id, **_clean(g))
        except Exception as exc:  # noqa: BLE001
            items.append(_item("guardrails", tenant_id, "conflict", f"invalid: {str(exc)[:120]}"))
        else:
            if not platform and pii_mode_looser(g.get("pii_mode", "redact"), floor):
                items.append(_item("guardrails", tenant_id, "conflict",
                                   f"pii_mode looser than platform floor '{floor}'"))
            else:
                body = _clean(new_g.model_dump(mode="json"))
                if not platform:
                    body["min_pii_mode"] = floor
                old = _clean(cur.model_dump(mode="json")) if cur else None
                action = "create" if cur is None else ("unchanged" if body == old else "update")
                items.append(_item("guardrails", tenant_id, action,
                                   diff=diff_docs(old, body) if old else [], content=body))

    existing_lims = await _all(lambda c: store.limits.list(tenant_id, None, 200, c))
    lim_by = {(lp.scope, lp.scope_id): lp for lp in existing_lims}
    for raw in contents.get("limits") or []:
        key = f"{raw.get('scope')}/{raw.get('scope_id')}"
        try:
            sid = tenant_id if raw.get("scope") == "tenant" else raw.get("scope_id")
            new = LimitPolicy(id="x", tenant_id=tenant_id, **{**_clean(raw), "scope_id": sid})
        except Exception as exc:  # noqa: BLE001
            items.append(_item("limit", key, "conflict", f"invalid: {str(exc)[:120]}"))
            continue
        cur = lim_by.get((new.scope, new.scope_id))
        if new.scope == "app" and await store.applications.get(new.scope_id, tenant_id) is None:
            items.append(_item("limit", key, "conflict", f"application '{new.scope_id}' missing"))
        elif new.scope == "key" and await store.api_keys.get(new.scope_id, tenant_id) is None:
            items.append(_item("limit", key, "conflict",
                               f"api key '{new.scope_id}' missing (key ids are per-environment)"))
        elif not platform and (new.locked and not (cur and cur.locked) or (cur and cur.locked)):
            items.append(_item("limit", key, "conflict", "locked limit policy"))
        else:
            body = _clean(new.model_dump(mode="json"))
            old = _clean(cur.model_dump(mode="json")) if cur else None
            action = "create" if cur is None else ("unchanged" if body == old else "update")
            items.append(_item("limit", key, action, rid=cur.id if cur else None,
                               diff=diff_docs(old, body) if old else [],
                               content=new.model_dump(mode="json")))

    for sec, kind, model, getter in (
            ("models", "model", ModelConfig, store.models.get),
            ("routes", "route", RouteAlias, store.routes.get)):
        for raw in contents.get(sec) or []:
            key = str(raw.get("alias"))
            if not platform:
                items.append(_item(kind, key, "conflict", "requires platform_admin"))
                continue
            try:
                new = model(**raw)
            except Exception as exc:  # noqa: BLE001
                items.append(_item(kind, key, "conflict", f"invalid: {str(exc)[:120]}"))
                continue
            cur = await getter(key)
            body = new.model_dump(mode="json")
            old = cur.model_dump(mode="json") if cur else None
            action = "create" if cur is None else ("unchanged" if body == old else "update")
            items.append(_item(kind, key, action, diff=diff_docs(old, body) if old else [],
                               content=body))
    return items


async def apply_import(store, identity: Identity, tenant_id: str, items: list[dict],
                       reason: str, enforcer=None) -> int:
    from ..core.ids import new_id
    n = 0
    for it in items:
        if it["action"] not in ("create", "update"):
            continue
        kind = it["kind"]
        content = _clean(it["content"], {"created_at", "updated_at"})
        if kind in PLATFORM_KINDS:
            rid, owner = it["key"], PLATFORM_TENANT
        elif kind == "guardrails":
            rid, owner = tenant_id, tenant_id
        else:
            rid = it.get("rid") or new_id("pol" if kind == "policy" else "lim")
            owner = tenant_id
        new = await apply_content(store, identity, kind, owner, rid, content, enforcer=enforcer)
        await record_version(store, identity, kind=kind, resource_id=rid, tenant_id=owner,
                             content=new, action="import", reason=reason)
        it["resource_id"] = rid
        n += 1
    return n


__all__ = ["export_bundle", "validate_bundle", "plan_import", "apply_import", "snapshot"]
