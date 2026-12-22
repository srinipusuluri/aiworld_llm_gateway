"""Batch chat: synchronous in-request batches and a sliceable persisted job store.

Everything runs through the normal ChatPipeline with the CALLER's identity, so rate limits,
budgets, guardrails, PII, routing and request logging apply per item.

Cron driving: POST /v1/batch/jobs creates a job; call POST /v1/batch/jobs/{id}/run?limit=N
repeatedly (e.g. from a scheduler hitting it every minute with an API key of the same
tenant) until GET /v1/batch/jobs/{id} reports status `completed`. Each run claims the next N
pending items atomically, so overlapping runs never process an item twice. Note Vercel Cron
issues GET requests; use an external scheduler (or a tiny cron function) that POSTs.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..authz import require
from ..contracts.chat import ChatCompletionRequest
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..contracts.policy import GuardrailPolicy
from ..core.context import RequestContext
from ..core.ids import new_id
from ..core.ids import request_id as new_request_id
from ..deps import require_ready
from ..guardrails import redact_request
from ..storage.sql.batch_store import BatchStore

log = logging.getLogger("gateway.batch")
router = APIRouter(tags=["batch"], dependencies=[Depends(require_ready)])

MAX_BATCH = 50
MAX_JOB_ITEMS = 500
MAX_CONCURRENCY = 8
_DEADLINE_MARGIN_S = 0.0


class BatchItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    custom_id: str = Field(min_length=1, max_length=256)
    body: dict[str, Any]


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    requests: list[BatchItem] = Field(min_length=1)
    concurrency: int = Field(4, ge=1, le=MAX_CONCURRENCY)
    stop_on_error: bool = False


def _validate_items(items: list[BatchItem], limit: int) -> list[ChatCompletionRequest]:
    if len(items) > limit:
        raise GatewayError("invalid_request", f"requests: at most {limit} items allowed")
    seen: set[str] = set()
    out: list[ChatCompletionRequest] = []
    for i, it in enumerate(items):
        if it.custom_id in seen:
            raise GatewayError("invalid_request", f"duplicate custom_id '{it.custom_id}'")
        seen.add(it.custom_id)
        try:
            req = ChatCompletionRequest.model_validate(it.body)
        except ValidationError as e:
            first = e.errors()[0]
            loc = ".".join(str(p) for p in first.get("loc", ()))
            raise GatewayError(
                "invalid_request", f"requests[{i}].body.{loc}: {first.get('msg')}") from None
        out.append(req.model_copy(update={"stream": False, "stream_options": None}))
    return out


async def _run_one(st: Any, identity: Identity, req: ChatCompletionRequest,
                   deadline: float | None) -> dict[str, Any]:
    rid = new_request_id()
    ctx = RequestContext(request_id=rid, identity=identity, request=req, deadline=deadline)
    try:
        res = await st.pipeline.run(ctx)
    except GatewayError as e:
        return {"status": "error", "http_status": e.status, "error": e.envelope(rid)["error"],
                "response": None, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}
    except Exception:  # noqa: BLE001
        log.exception("batch item failure request_id=%s", rid)
        e = GatewayError("internal_error", "Internal server error")
        return {"status": "error", "http_status": 500, "error": e.envelope(rid)["error"],
                "response": None, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}
    r = res.response
    return {"status": "success", "http_status": 200, "error": None,
            "response": r.model_dump(mode="json"), "prompt_tokens": r.usage.prompt_tokens,
            "completion_tokens": r.usage.completion_tokens, "cost_usd": r.gateway.cost_usd}


async def _execute(st: Any, identity: Identity, reqs: list[ChatCompletionRequest],
                   concurrency: int, stop_on_error: bool, deadline: float | None,
                   on_start=None) -> tuple[list[dict[str, Any] | None], bool]:
    """Run reqs with bounded concurrency; results align with input order. An entry stays
    None when the item was not started because of the deadline or stop_on_error (the caller
    distinguishes via the returned `state`)."""
    results: list[dict[str, Any] | None] = [None] * len(reqs)
    state = {"next": 0, "stop": False}

    async def worker() -> None:
        while True:
            if state["stop"]:
                return
            if deadline is not None and time.monotonic() >= deadline - _DEADLINE_MARGIN_S:
                return
            i = state["next"]
            if i >= len(reqs):
                return
            state["next"] = i + 1
            results[i] = await _run_one(st, identity, reqs[i], deadline)
            if on_start is not None:
                await on_start(i, results[i])
            if stop_on_error and results[i]["status"] == "error":
                state["stop"] = True

    await asyncio.gather(*[worker() for _ in range(min(concurrency, len(reqs)))])
    return results, bool(state["stop"])


def _totals(entries: list[dict[str, Any]]) -> dict[str, Any]:
    n = lambda s: sum(1 for e in entries if e["status"] == s)  # noqa: E731
    pt = sum((e.get("usage") or {}).get("prompt_tokens", 0) for e in entries)
    ct = sum((e.get("usage") or {}).get("completion_tokens", 0) for e in entries)
    return {"total": len(entries), "succeeded": n("success"), "failed": n("error"),
            "skipped": sum(1 for e in entries if e["status"].startswith("skipped")),
            "prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct,
            "cost_usd": round(sum(e.get("cost_usd", 0.0) for e in entries), 6)}


def _entry(custom_id: str, r: dict[str, Any] | None, skip_status: str) -> dict[str, Any]:
    if r is None:
        return {"custom_id": custom_id, "status": skip_status, "response": None, "error": None}
    out = {"custom_id": custom_id, "status": r["status"], "http_status": r["http_status"],
           "response": r["response"], "error": r["error"]}
    if r["response"]:
        out["usage"] = {"prompt_tokens": r["prompt_tokens"],
                        "completion_tokens": r["completion_tokens"]}
        out["cost_usd"] = r["cost_usd"]
    return out


async def _bulk_cap(st: Any, identity: Identity, n: int) -> None:
    from ..limits import get_enforcer  # F5: policy max_batch_items / max_bulk_items
    await get_enforcer(st).enforce_bulk(identity, "batch", n)


@router.post("/v1/batch/chat")
async def batch_chat(body: BatchRequest, request: Request,
                     identity: Annotated[Identity, Depends(require("chat:invoke"))]):
    st = request.app.state
    await _bulk_cap(st, identity, len(body.requests))
    reqs = _validate_items(body.requests, MAX_BATCH)
    t0 = time.monotonic()
    deadline = t0 + float(st.settings.request_deadline_s) if st.settings.request_deadline_s \
        else None
    results, stopped = await _execute(st, identity, reqs, body.concurrency,
                                      body.stop_on_error, deadline)
    skip = "skipped_error" if stopped else "skipped_deadline"
    entries = [_entry(it.custom_id, r, skip)
               for it, r in zip(body.requests, results, strict=True)]
    return {"object": "batch", "results": entries, "totals": _totals(entries),
            "elapsed_ms": int((time.monotonic() - t0) * 1000)}


# --------------------------------------------------------------------------- jobs
async def _guard(st: Any, tenant_id: str) -> GuardrailPolicy:
    return await st.store.guardrails.get(tenant_id) or GuardrailPolicy(tenant_id=tenant_id)


@router.post("/v1/batch/jobs", status_code=201)
async def create_job(body: BatchRequest, request: Request,
                     identity: Annotated[Identity, Depends(require("chat:invoke"))]):
    st = request.app.state
    await _bulk_cap(st, identity, len(body.requests))
    reqs = _validate_items(body.requests, MAX_JOB_ITEMS)
    tenant_id = identity.effective_tenant_id
    guard = await _guard(st, tenant_id)
    stored: list[tuple[str, dict[str, Any]]] = []
    for it, req in zip(body.requests, reqs, strict=True):
        if guard.pii_mode != "off":  # never persist raw PII; block mode rejects the job
            msgs, tools, rf, _c, _m = redact_request(
                req.messages, guard.pii_mode, guard.pii_types or None, req.tools,
                req.response_format)
            req = req.model_copy(update={"messages": msgs, "tools": tools, "response_format": rf})
        stored.append((it.custom_id, req.model_dump(mode="json", exclude_none=True)))
    job_id = new_id("job")
    await BatchStore(st.store.engine).create_job(
        job_id, tenant_id, identity.application_id, identity.subject, body.concurrency,
        body.stop_on_error, stored)
    return {"id": job_id, "object": "batch.job", "status": "pending", "total": len(stored),
            "concurrency": body.concurrency, "stop_on_error": body.stop_on_error}


async def _job_or_404(st: Any, job_id: str, identity: Identity) -> dict[str, Any]:
    job = await BatchStore(st.store.engine).get_job(job_id, identity.effective_tenant_id)
    if job is None:
        raise GatewayError("not_found", "Batch job not found")
    # Jobs belong to the creating application; other apps in the tenant get 404 unless the
    # caller is a tenant-wide manager.
    if (job.get("application_id") != identity.application_id
            and not identity.roles & {"tenant_admin", "platform_admin"}):
        raise GatewayError("not_found", "Batch job not found")
    return job


def _job_status(total: int, by: dict[str, int]) -> str:
    open_ = by.get("pending", 0) + by.get("running", 0)
    if open_ == 0:
        return "completed"
    return "pending" if by.get("pending", 0) == total else "running"


async def _summary(bs: BatchStore, job: dict[str, Any]) -> dict[str, Any]:
    c = await bs.counts(job["id"])
    by = c["by_status"]
    return {
        "id": job["id"], "object": "batch.job", "status": _job_status(job["total"], by),
        "total": job["total"], "concurrency": job["concurrency"],
        "stop_on_error": job["stop_on_error"], "created_at": job["created_at"].isoformat(),
        "counts": {"pending": by.get("pending", 0), "running": by.get("running", 0),
                   "succeeded": by.get("success", 0), "failed": by.get("error", 0),
                   "skipped": by.get("skipped_error", 0)},
        "totals": {"prompt_tokens": c["prompt_tokens"],
                   "completion_tokens": c["completion_tokens"],
                   "total_tokens": c["prompt_tokens"] + c["completion_tokens"],
                   "cost_usd": c["cost_usd"]},
    }


@router.post("/v1/batch/jobs/{job_id}/run")
async def run_job(job_id: str, request: Request,
                  identity: Annotated[Identity, Depends(require("chat:invoke"))],
                  limit: Annotated[int, Query(ge=1, le=MAX_BATCH)] = 10):
    st = request.app.state
    job = await _job_or_404(st, job_id, identity)
    bs = BatchStore(st.store.engine)
    claimed = await bs.claim(job_id, limit)
    reqs: list[ChatCompletionRequest] = []
    for row in claimed:
        reqs.append(ChatCompletionRequest.model_validate(row["body"]))
    deadline = (time.monotonic() + float(st.settings.request_deadline_s)
                if st.settings.request_deadline_s else None)

    async def persist(i: int, r: dict[str, Any]) -> None:
        await bs.finish(job_id, claimed[i]["idx"], status=r["status"],
                        http_status=r["http_status"], response=r["response"],
                        error=r["error"], prompt_tokens=r["prompt_tokens"],
                        completion_tokens=r["completion_tokens"], cost_usd=r["cost_usd"])

    results, _stopped = await _execute(st, identity, reqs, job["concurrency"], job["stop_on_error"],
                                     deadline, on_start=persist)
    for row, r in zip(claimed, results, strict=True):
        if r is None:  # not started (deadline / stop_on_error): hand back
            await bs.release(job_id, row["idx"])
    processed = sum(1 for r in results if r is not None)
    if job["stop_on_error"] and any(r and r["status"] == "error" for r in results):
        await bs.skip_pending(job_id)
    out = await _summary(bs, job)
    out["processed"] = processed
    return out


@router.get("/v1/batch/jobs/{job_id}")
async def get_job(job_id: str, request: Request,
                  identity: Annotated[Identity, Depends(require("chat:invoke"))],
                  results: bool = True):
    st = request.app.state
    job = await _job_or_404(st, job_id, identity)
    bs = BatchStore(st.store.engine)
    out = await _summary(bs, job)
    if results:
        out["results"] = [
            {"custom_id": r["custom_id"], "status": r["status"], "http_status": r["http_status"],
             "response": r["response"], "error": r["error"]} for r in await bs.items(job_id)]
    return out
