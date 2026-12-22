"""UC58/UC59: purge, erasure by data subject, tenant export and offboarding.

All functions take the SqlStore (`store.engine` is used directly). Audit rows are written
by the callers through `audit_event`. Wording: these controls help an operator support
retention and erasure obligations; they do not by themselves make a deployment compliant.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa

from ..contracts.admin import AuditEvent
from ..core.userref import user_ref
from ..storage.sql import batch_store as bs
from ..storage.sql import evals_store as ev
from ..storage.sql import rag_store as rg
from ..storage.sql import tables as t
from .policy import RETENTION_KINDS, GovernancePolicy, get_policy

CACHE_NOTE = ("response cache is a TTL-bound KV store keyed by content hash (not enumerable "
              "per tenant); entries expire on their own (default 300s)")
EXPORT_ROW_CAP = 100_000


class LegalHold(Exception):
    pass


async def audit_event(store, *, actor: str, tenant_id: str | None, action: str, resource: str,
                      reason: str = "", decision: str = "allow",
                      request_id: str | None = None) -> str:
    ev_id = f"aud_{uuid.uuid4().hex[:20]}"
    await store.audit.insert(AuditEvent(
        id=ev_id, ts=datetime.now(UTC), actor=actor, tenant_id=tenant_id, action=action,
        resource=resource, decision=decision, reason=reason[:2000], request_id=request_id))
    return ev_id


def digest(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def subject_hash(tenant_id: str, subject: str) -> str:
    return hashlib.sha256(f"{tenant_id}\x00{subject}".encode()).hexdigest()[:32]


# ------------------------------------------------------------------------------- purge
def _specs(tid: str, cutoffs: dict[str, datetime]):
    """kind -> list of (table, id-subquery-or-None, where). Child rows go first."""
    out: dict[str, list[tuple[sa.Table, Any]]] = {}
    if "request_logs" in cutoffs:
        c = t.request_logs.c
        out["request_logs"] = [(t.request_logs, sa.and_(
            c.tenant_id == tid, c.created_at < cutoffs["request_logs"]))]
    if "audit_events" in cutoffs:
        c = t.audit_logs.c
        out["audit_events"] = [(t.audit_logs, sa.and_(
            c.tenant_id == tid, c.ts < cutoffs["audit_events"]))]
    if "batch_jobs" in cutoffs:
        j = bs.batch_jobs.c
        old = sa.select(j.id).where(j.tenant_id == tid, j.created_at < cutoffs["batch_jobs"])
        out["batch_jobs"] = [
            (bs.batch_job_items, bs.batch_job_items.c.job_id.in_(old)),
            (bs.batch_jobs, sa.and_(j.tenant_id == tid, j.created_at < cutoffs["batch_jobs"]))]
    if "eval_runs" in cutoffs:
        r = ev.eval_runs.c
        old = sa.select(r.id).where(r.tenant_id == tid, r.created_at < cutoffs["eval_runs"])
        out["eval_runs"] = [
            (ev.eval_results, ev.eval_results.c.run_id.in_(old)),
            (ev.eval_runs, sa.and_(r.tenant_id == tid, r.created_at < cutoffs["eval_runs"]))]
    if "rag_docs" in cutoffs:
        d = rg.rag_documents.c
        old = sa.select(d.id).where(d.tenant_id == tid, d.created_at < cutoffs["rag_docs"])
        out["rag_docs"] = [
            (rg.rag_chunks, rg.rag_chunks.c.document_id.in_(old)),
            (rg.rag_documents, sa.and_(d.tenant_id == tid, d.created_at < cutoffs["rag_docs"]))]
    return out


async def _count(conn, table, where) -> int:
    return (await conn.execute(sa.select(sa.func.count()).select_from(table).where(where))
            ).scalar_one()


async def purge_tenant(store, tenant_id: str, *, dry_run: bool = False,
                       now: datetime | None = None) -> dict[str, Any]:
    """Apply the tenant's retention policy. Idempotent: a re-run finds nothing left."""
    now = now or datetime.now(UTC)
    pol = await get_policy(store.engine, tenant_id, fresh=True) or GovernancePolicy()
    res: dict[str, Any] = {"tenant_id": tenant_id, "dry_run": dry_run, "legal_hold": pol.legal_hold,
                           "counts": {k: 0 for k in RETENTION_KINDS if k != "cache"},
                           "cutoffs": {}, "skipped": {}, "ran_at": now.isoformat()}
    if pol.legal_hold:
        res["blocked"] = "legal_hold"
        return res
    await bs.BatchStore(store.engine).ensure()
    cutoffs: dict[str, datetime] = {}
    for kind, days in pol.retention_days.items():
        if days is None:
            continue
        if kind == "cache":
            res["skipped"]["cache"] = CACHE_NOTE
            continue
        cutoffs[kind] = now - timedelta(days=days)
        res["cutoffs"][kind] = cutoffs[kind].isoformat()
    specs = _specs(tenant_id, cutoffs)
    async with store.engine.begin() as conn:
        for kind, steps in specs.items():
            total = 0
            for table, where in steps:
                if dry_run:
                    n = await _count(conn, table, where)
                else:
                    n = (await conn.execute(sa.delete(table).where(where))).rowcount or 0
                if table.name in ("request_logs", "audit_logs", "batch_jobs", "eval_runs",
                                  "rag_documents"):
                    total = n  # parent rows define the reported count
            res["counts"][kind] = total
    return res


# ------------------------------------------------------------------------------ export
def _jsonable(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, bytes):
        return v.hex()
    return v


def _tenant_tables() -> list[sa.Table]:
    skip = {"api_keys"}  # credential hashes are never exported
    return [tb for tb in t.metadata.sorted_tables
            if "tenant_id" in tb.c and tb.name not in skip]


async def collect_tenant(store, tenant_id: str) -> dict[str, list[dict[str, Any]]]:
    await bs.BatchStore(store.engine).ensure()
    data: dict[str, list[dict[str, Any]]] = {}
    async with store.engine.connect() as conn:
        tr = (await conn.execute(sa.select(t.tenants).where(t.tenants.c.id == tenant_id))
              ).mappings().all()
        data["tenants"] = [{k: _jsonable(v) for k, v in r.items()} for r in tr]
        for tb in _tenant_tables():
            rows = (await conn.execute(sa.select(tb).where(tb.c.tenant_id == tenant_id)
                                       .limit(EXPORT_ROW_CAP))).mappings().all()
            data[tb.name] = [{k: _jsonable(v) for k, v in r.items()} for r in rows]
        jobs = sa.select(bs.batch_jobs.c.id).where(bs.batch_jobs.c.tenant_id == tenant_id)
        rows = (await conn.execute(sa.select(bs.batch_job_items).where(
            bs.batch_job_items.c.job_id.in_(jobs)).limit(EXPORT_ROW_CAP))).mappings().all()
        data["batch_job_items"] = [{k: _jsonable(v) for k, v in r.items()} for r in rows]
    return {k: v for k, v in data.items() if v}


def build_bundle(tenant_id: str, data: dict[str, list[dict[str, Any]]], fmt: str
                 ) -> tuple[dict[str, Any], str | dict[str, Any]]:
    counts = {k: len(v) for k, v in data.items()}
    sha = digest(data)
    manifest = {"tenant_id": tenant_id, "exported_at": datetime.now(UTC).isoformat(),
                "counts": counts, "sha256": sha, "excluded": ["api_keys (credential hashes)"],
                "format": fmt}
    if fmt == "ndjson":
        lines = [json.dumps({"manifest": manifest}, default=str)]
        for table, rows in data.items():
            lines.extend(json.dumps({"table": table, "row": r}, default=str) for r in rows)
        return manifest, "\n".join(lines) + "\n"
    return manifest, {"manifest": manifest, "data": data}


async def erase_tenant(store, tenant_id: str) -> dict[str, int]:
    """Delete every tenant-scoped row (audit trail and governance policy are retained)."""
    await bs.BatchStore(store.engine).ensure()
    counts: dict[str, int] = {}
    keep = {"audit_logs", "governance_policies"}
    async with store.engine.begin() as conn:
        jobs = sa.select(bs.batch_jobs.c.id).where(bs.batch_jobs.c.tenant_id == tenant_id)
        r = await conn.execute(sa.delete(bs.batch_job_items).where(
            bs.batch_job_items.c.job_id.in_(jobs)))
        counts["batch_job_items"] = r.rowcount or 0
        for tb in reversed(_tenant_tables()):
            if tb.name in keep:
                continue
            r = await conn.execute(sa.delete(tb).where(tb.c.tenant_id == tenant_id))
            counts[tb.name] = r.rowcount or 0
        k = await conn.execute(sa.update(t.api_keys).where(
            t.api_keys.c.tenant_id == tenant_id, t.api_keys.c.status != "revoked").values(
            status="revoked", revoked_at=datetime.now(UTC)))
        counts["api_keys_revoked"] = k.rowcount or 0
        await conn.execute(sa.update(t.tenants).where(t.tenants.c.id == tenant_id).values(
            status="suspended"))
    return {k: v for k, v in counts.items() if v}


# ----------------------------------------------------------------------------- erasure
def _anon(tenant_id: str, subject: str) -> str:
    return "erased-" + subject_hash(tenant_id, subject)[:12]


async def erase_subject(store, tenant_id: str, *, user_id: str | None,
                        request_ids: list[str], mode: str = "anonymize",
                        dry_run: bool = False, pepper: str | None = None) -> dict[str, Any]:
    """Delete or anonymize one data subject's records. A subject is a request_logs.user_id
    (the OpenAI `user` field), explicit request ids, batch item bodies whose `user` matches,
    and RAG documents whose metadata `user_id`/`subject` matches."""
    await bs.BatchStore(store.engine).ensure()
    rl = t.request_logs.c
    counts = {"request_logs": 0, "eval_results": 0, "eval_samples": 0, "request_feedback": 0,
              "online_eval_scores": 0, "batch_job_items": 0, "rag_documents": 0, "rag_chunks": 0}
    # request_logs store a keyed hash of the `user` field; legacy rows hold the raw value
    user_keys = [user_id] if user_id else []
    if user_id and pepper:
        user_keys.append(user_ref(pepper, tenant_id, user_id))
    async with store.engine.begin() as conn:
        ids = set(request_ids)
        if user_id:
            rows = (await conn.execute(sa.select(rl.request_id).where(
                rl.tenant_id == tenant_id, rl.user_id.in_(user_keys)))).all()
            ids |= {r[0] for r in rows}
        if ids:  # restrict explicit ids to this tenant
            rows = (await conn.execute(sa.select(rl.request_id).where(
                rl.tenant_id == tenant_id, rl.request_id.in_(sorted(ids))))).all()
            ids = {r[0] for r in rows}
        idl = sorted(ids)
        if idl:
            counts["request_logs"] = len(idl)
            related = [
                ("eval_results", ev.eval_results, ev.eval_results.c.request_id),
                ("eval_samples", ev.eval_samples, ev.eval_samples.c.request_id),
                ("request_feedback", ev.request_feedback, ev.request_feedback.c.request_id),
                ("online_eval_scores", ev.online_eval_scores, ev.online_eval_scores.c.request_id),
            ]
            for name, tb, col in related:
                w = sa.and_(tb.c.tenant_id == tenant_id, col.in_(idl))
                counts[name] = await _count(conn, tb, w)
                if not dry_run:
                    await conn.execute(sa.delete(tb).where(w))
            if not dry_run:
                w = sa.and_(rl.tenant_id == tenant_id, rl.request_id.in_(idl))
                if mode == "delete":
                    await conn.execute(sa.delete(t.request_logs).where(w))
                else:
                    anon = _anon(tenant_id, user_id or "request-ids")
                    await conn.execute(sa.update(t.request_logs).where(w).values(
                        user_id=anon if user_id else rl.user_id, prompt_preview=None,
                        response_preview=None, pii_counts={}, guardrail_flags=[]))
        if user_id:
            jobs = sa.select(bs.batch_jobs.c.id).where(bs.batch_jobs.c.tenant_id == tenant_id)
            it = bs.batch_job_items
            rows = (await conn.execute(sa.select(it.c.job_id, it.c.idx, it.c.body).where(
                it.c.job_id.in_(jobs)))).all()
            for job_id, idx, body in rows:
                if isinstance(body, dict) and body.get("user") == user_id:
                    counts["batch_job_items"] += 1
                    if dry_run:
                        continue
                    w = sa.and_(it.c.job_id == job_id, it.c.idx == idx)
                    if mode == "delete":
                        await conn.execute(sa.delete(it).where(w))
                    else:
                        await conn.execute(sa.update(it).where(w).values(
                            body={"erased": True}, response=None, error=None))
            d = rg.rag_documents
            docs = (await conn.execute(sa.select(d.c.id, d.c.metadata).where(
                d.c.tenant_id == tenant_id))).all()
            doc_ids = [i for i, m in docs if isinstance(m, dict)
                       and user_id in (m.get("user_id"), m.get("subject"))]
            if doc_ids:
                counts["rag_documents"] = len(doc_ids)
                counts["rag_chunks"] = await _count(conn, rg.rag_chunks,
                                                    rg.rag_chunks.c.document_id.in_(doc_ids))
                if not dry_run:
                    await conn.execute(sa.delete(rg.rag_chunks).where(
                        rg.rag_chunks.c.document_id.in_(doc_ids)))
                    await conn.execute(sa.delete(d).where(d.c.id.in_(doc_ids)))
    return {"counts": counts, "total": sum(counts.values()), "mode": mode, "dry_run": dry_run}


def make_receipt(tenant_id: str, subject: str | None, kind: str, mode: str,
                 counts: dict[str, int], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    body = {"receipt_id": f"rcpt_{uuid.uuid4().hex[:16]}", "kind": kind, "tenant_id": tenant_id,
            "subject_hash": subject_hash(tenant_id, subject) if subject else None,
            "mode": mode, "counts": counts, "timestamp": datetime.now(UTC).isoformat(),
            **(extra or {})}
    body["receipt_hash"] = digest(body)
    return body
