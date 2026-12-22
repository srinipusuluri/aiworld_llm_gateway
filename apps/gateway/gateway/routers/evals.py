"""F6 evals: /admin/evals/* (datasets, evals, runs, compare, gate, online, samples, dashboard)
and POST /v1/feedback. Auto-included via routers/extras (FEATURE_MODULES).

Tenant isolation: every store call is scoped by the caller's effective tenant; a resource of
another tenant is indistinguishable from a missing one (404). Platform admins pass
`?tenant_id=` (or X-Gateway-Tenant) to choose the tenant. Runs execute through the real chat
pipeline with the CALLER's identity; no raw prompts or PII are logged.
"""
from __future__ import annotations

import csv
import io
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ..authz import has_permission, require
from ..contracts.admin import Page
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..core.ids import new_id
from ..deps import require_ready
from ..evals import capture, metrics, online
from ..evals.datasets import check_cap, parse_items, parse_jsonl
from ..evals.models import (
    MAX_COMMENT_CHARS,
    MAX_ITEMS,
    Dataset,
    DatasetFull,
    DatasetItem,
    EvalCapturePolicy,
    EvalDef,
    EvalSpec,
    Feedback,
    Result,
    Run,
    Sample,
    ScorerConfig,
    Target,
)
from ..evals.runner import DEADLINE_FRACTION, Runner, assign_item_ids, redact_cap
from ..evals.scorers import DEFAULT_JUDGE, ScoreInput, judge_text
from ..guardrails.pii import redact_text
from .admin_common import (
    CursorQ,
    LimitQ,
    conflict,
    invalid,
    log_action,
    need_tenant,
    not_found,
    paged,
    store_of,
)

router = APIRouter(dependencies=[Depends(require_ready)])
admin = APIRouter(prefix="/admin/evals", tags=["admin:evals"])

Reader = Annotated[Identity, Depends(require("evals:read"))]
Manager = Annotated[Identity, Depends(require("evals:manage"))]
# Tenant-wide prompt capture is a privacy opt-in: tenant_admin (governance:manage) only.
CaptureAdmin = Annotated[Identity, Depends(require("governance:manage"))]
Invoker = Annotated[Identity, Depends(require("chat:invoke"))]
TenantQ = Annotated[str | None, Query()]


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


async def _tid(request: Request, identity: Identity, tenant_id: str | None) -> str:
    return await need_tenant(request, identity, tenant_id)


def _repo(request: Request):
    return store_of(request).evals


def _name(name: str) -> str:
    return name.strip()


# ====================================================================== datasets
class DatasetCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_. -]*$")
    description: str | None = Field(None, max_length=1000)
    items: list[dict[str, Any]] | None = None
    jsonl: str | None = None


class DatasetUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str | None = Field(None, min_length=1, max_length=128)
    description: str | None = Field(None, max_length=1000)
    items: list[dict[str, Any]] | None = None
    jsonl: str | None = None


def _items_from(items: list[dict[str, Any]] | None, jsonl: str | None) -> list[DatasetItem] | None:
    if items is None and jsonl is None:
        return None
    out = parse_items(items or []) + (parse_jsonl(jsonl) if jsonl else [])
    check_cap(out)
    return assign_item_ids(out)


@admin.post("/datasets", response_model=DatasetFull, status_code=201)
async def create_dataset(body: DatasetCreate, request: Request, identity: Manager,
                         tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    if await _repo(request).get_dataset(tid, body.name) is not None:
        raise conflict("Dataset")
    items = _items_from(body.items, body.jsonl) or []
    ds = DatasetFull(id=new_id("ds"), tenant_id=tid, name=_name(body.name),
                     description=body.description, version=1, item_count=len(items),
                     items=items)
    await _repo(request).create_dataset(ds)
    await log_action(request, identity, "evals:manage", f"eval_dataset:{ds.id}")
    return ds


@admin.get("/datasets", response_model=Page[Dataset])
async def list_datasets(request: Request, identity: Reader, tenant_id: TenantQ = None,
                        limit: LimitQ = 50, cursor: CursorQ = None):
    tid = await _tid(request, identity, tenant_id)
    items, nxt = await paged(_repo(request).list_datasets(tid, limit, cursor))
    return Page[Dataset](items=items, next_cursor=nxt)


async def _dataset(request: Request, tid: str, ref: str) -> DatasetFull:
    ds = await _repo(request).get_dataset(tid, ref)
    if ds is None:
        raise not_found("Dataset")
    return ds


@admin.get("/datasets/{dataset_id}", response_model=DatasetFull)
async def get_dataset(dataset_id: str, request: Request, identity: Reader,
                      tenant_id: TenantQ = None):
    return await _dataset(request, await _tid(request, identity, tenant_id), dataset_id)


@admin.put("/datasets/{dataset_id}", response_model=DatasetFull)
async def update_dataset(dataset_id: str, body: DatasetUpdate, request: Request,
                         identity: Manager, tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    ds = await _dataset(request, tid, dataset_id)
    fields: dict[str, Any] = {}
    if body.name is not None:
        fields["name"] = _name(body.name)
    if body.description is not None:
        fields["description"] = body.description
    items = _items_from(body.items, body.jsonl)
    if items is not None:
        fields["items"] = items
    if fields:
        await _repo(request).update_dataset(tid, ds.id, **fields)
        await log_action(request, identity, "evals:manage", f"eval_dataset:{ds.id}")
    return await _dataset(request, tid, ds.id)


@admin.delete("/datasets/{dataset_id}")
async def delete_dataset(dataset_id: str, request: Request, identity: Manager,
                         tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    ds = await _dataset(request, tid, dataset_id)
    await _repo(request).delete_dataset(tid, ds.id)
    await log_action(request, identity, "evals:manage", f"eval_dataset:{ds.id}")
    return {"id": ds.id, "deleted": True}


@admin.post("/datasets/{dataset_id}/import")
async def import_dataset(dataset_id: str, request: Request, identity: Manager,
                         mode: Literal["append", "replace"] = "append",
                         tenant_id: TenantQ = None):
    """Body is JSON `{items:[...] | jsonl:"...", mode?}` or raw JSONL (any non-JSON
    content-type, e.g. application/x-ndjson). One item per line; shorthand keys
    prompt/messages/question/answer are accepted."""
    tid = await _tid(request, identity, tenant_id)
    ds = await _dataset(request, tid, dataset_id)
    raw = (await request.body()).decode("utf-8", errors="replace")
    ctype = request.headers.get("content-type", "")
    if "json" in ctype and "ndjson" not in ctype and "jsonl" not in ctype:
        try:
            doc = json.loads(raw or "{}")
        except ValueError:
            raise invalid("body is not valid JSON") from None
        if not isinstance(doc, dict):
            raise invalid("body must be a JSON object")
        mode = doc.get("mode", mode)
        if mode not in ("append", "replace"):
            raise invalid("mode must be append or replace")
        new = _items_from(doc.get("items"), doc.get("jsonl")) or []
    else:
        new = _items_from(None, raw) if raw.strip() else []
        new = new or []
    merged = new if mode == "replace" else [*ds.items, *new]
    merged = assign_item_ids([i.model_copy(update={"id": i.id}) for i in merged])
    check_cap(merged)
    await _repo(request).update_dataset(tid, ds.id, items=merged)
    await log_action(request, identity, "evals:manage", f"eval_dataset:{ds.id}")
    return {"id": ds.id, "added": len(new), "item_count": len(merged),
            "version": ds.version + 1, "mode": mode}


# ====================================================================== eval definitions
class EvalCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_. -]*$")
    description: str | None = Field(None, max_length=1000)
    dataset_id: str
    targets: list[Target] = Field(min_length=1, max_length=4)
    scorers: list[ScorerConfig] = Field(min_length=1, max_length=12)


class EvalUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str | None = Field(None, min_length=1, max_length=128)
    description: str | None = Field(None, max_length=1000)
    dataset_id: str | None = None
    targets: list[Target] | None = Field(None, min_length=1, max_length=4)
    scorers: list[ScorerConfig] | None = Field(None, min_length=1, max_length=12)


async def _eval(request: Request, tid: str, ref: str) -> EvalDef:
    e = await _repo(request).get_def(tid, ref)
    if e is None:
        raise not_found("Eval")
    return e


@admin.post("/evals", response_model=EvalDef, status_code=201)
async def create_eval(body: EvalCreate, request: Request, identity: Manager,
                      tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    ds = await _dataset(request, tid, body.dataset_id)
    if await _repo(request).get_def(tid, body.name) is not None:
        raise conflict("Eval")
    e = EvalDef(id=new_id("eval"), tenant_id=tid, name=_name(body.name),
                description=body.description, dataset_id=ds.id, targets=body.targets,
                scorers=body.scorers, created_by=identity.subject)
    await _repo(request).create_def(e)
    await log_action(request, identity, "evals:manage", f"eval:{e.id}")
    return e


@admin.get("/evals", response_model=Page[EvalDef])
async def list_evals(request: Request, identity: Reader, tenant_id: TenantQ = None,
                     limit: LimitQ = 50, cursor: CursorQ = None):
    tid = await _tid(request, identity, tenant_id)
    items, nxt = await paged(_repo(request).list_defs(tid, limit, cursor))
    return Page[EvalDef](items=items, next_cursor=nxt)


@admin.get("/evals/{eval_id}", response_model=EvalDef)
async def get_eval(eval_id: str, request: Request, identity: Reader,
                   tenant_id: TenantQ = None):
    return await _eval(request, await _tid(request, identity, tenant_id), eval_id)


@admin.put("/evals/{eval_id}", response_model=EvalDef)
async def update_eval(eval_id: str, body: EvalUpdate, request: Request, identity: Manager,
                      tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    e = await _eval(request, tid, eval_id)
    fields = body.model_dump(exclude_none=True)
    if "dataset_id" in fields:
        fields["dataset_id"] = (await _dataset(request, tid, fields["dataset_id"])).id
    for k in ("targets", "scorers"):
        if k in fields:
            fields[k] = getattr(body, k)
    if fields:
        await _repo(request).update_def(tid, e.id, **fields)
        await log_action(request, identity, "evals:manage", f"eval:{e.id}")
    return await _eval(request, tid, e.id)


@admin.delete("/evals/{eval_id}")
async def delete_eval(eval_id: str, request: Request, identity: Manager,
                      tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    e = await _eval(request, tid, eval_id)
    await _repo(request).delete_def(tid, e.id)
    await log_action(request, identity, "evals:manage", f"eval:{e.id}")
    return {"id": e.id, "deleted": True}


def _run_point(r: Run) -> dict[str, Any]:
    return {"run_id": r.id, "name": r.name, "created_at": r.created_at, "status": r.status,
            "targets": [{k: t.get(k) for k in ("label", "pass_rate", "mean_score",
                                               "total_cost_usd", "latency_p95_ms",
                                               "error_rate")}
                        for t in r.aggregates.get("targets", [])]}


@admin.get("/evals/{eval_id}/trend")
async def eval_trend(eval_id: str, request: Request, identity: Reader,
                     limit: Annotated[int, Query(ge=1, le=100)] = 30,
                     tenant_id: TenantQ = None):
    """Pass rate (and score/cost/latency) per target over the eval's completed runs."""
    tid = await _tid(request, identity, tenant_id)
    e = await _eval(request, tid, eval_id)
    runs, _ = await _repo(request).list_runs(tid, 200, None, eval_id=e.id, status="completed")
    runs = sorted(runs, key=lambda r: r.created_at)[-limit:]
    return {"eval_id": e.id, "name": e.name, "points": [_run_point(r) for r in runs]}


# ====================================================================== runs
class RunCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    eval_id: str | None = None
    spec: EvalSpec | None = None
    name: str | None = Field(None, max_length=128)
    concurrency: int = Field(4, ge=1, le=8)
    max_items: int | None = Field(None, ge=1, le=MAX_ITEMS)
    process_limit: int = Field(50, ge=0, le=500, description="units to process now; 0=create only")


def _progress(run: Run) -> dict[str, Any]:
    pct = round(run.done_units / run.total_units * 100, 1) if run.total_units else 100.0
    return {"done_units": run.done_units, "total_units": run.total_units, "pct": pct}


def _run_out(run: Run, **extra: Any) -> dict[str, Any]:
    return {**run.model_dump(mode="json"), "progress": _progress(run), **extra}


async def _run(request: Request, tid: str, run_id: str) -> Run:
    r = await _repo(request).get_run(tid, run_id)
    if r is None:
        raise not_found("Run")
    return r


@admin.post("/runs", status_code=201)
async def create_run(body: RunCreate, request: Request, identity: Manager,
                     tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    repo = _repo(request)
    if (body.eval_id is None) == (body.spec is None):
        raise invalid("provide exactly one of eval_id or spec")
    eval_id = None
    if body.eval_id:
        e = await _eval(request, tid, body.eval_id)
        eval_id, targets, scorers, ds_ref, inline = e.id, e.targets, e.scorers, e.dataset_id, None
    else:
        spec = body.spec
        assert spec is not None
        targets, scorers, ds_ref, inline = spec.targets, spec.scorers, spec.dataset_id, spec.items
        if (ds_ref is None) == (inline is None):
            raise invalid("spec needs exactly one of dataset_id or items")
    ds_id, ds_version = None, None
    if inline is not None:
        items = assign_item_ids(list(inline))
    else:
        ds = await _dataset(request, tid, ds_ref)
        items, ds_id, ds_version = assign_item_ids(ds.items), ds.id, ds.version
    if body.max_items:
        items = items[: body.max_items]
    if not items:
        raise invalid("dataset has no items")
    run = Run(id=new_id("run"), tenant_id=tid, eval_id=eval_id,
              name=body.name or (f"run of {eval_id}" if eval_id else "ad-hoc run"),
              status="pending", dataset_id=ds_id, dataset_version=ds_version, targets=targets,
              scorers=scorers, concurrency=body.concurrency, item_count=len(items),
              total_units=len(items) * len(targets), created_by=identity.subject)
    await repo.create_run(run, items)
    await log_action(request, identity, "evals:manage", f"eval_run:{run.id}")
    slice_info: dict[str, Any] = {"processed": 0}
    if body.process_limit:
        slice_info = await Runner(request.app.state, identity).process(run, body.process_limit)
    return _run_out(await _run(request, tid, run.id), slice=slice_info)


@admin.get("/runs", response_model=Page[dict])
async def list_runs(request: Request, identity: Reader, eval_id: str | None = None,
                    status: Literal["pending", "running", "completed", "failed"] | None = None,
                    tenant_id: TenantQ = None, limit: LimitQ = 50, cursor: CursorQ = None):
    tid = await _tid(request, identity, tenant_id)
    runs, nxt = await paged(_repo(request).list_runs(
        tid, limit, cursor, eval_id=eval_id, status=status))
    return Page[dict](items=[_run_out(r) for r in runs], next_cursor=nxt)


@admin.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request, identity: Reader, tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    run = await _run(request, tid, run_id)
    if run.status != "completed":  # live aggregates for in-progress runs
        run.aggregates = metrics.aggregate_run(
            run, await _repo(request).all_results(tid, run.id))
    return _run_out(run)


@admin.delete("/runs/{run_id}")
async def delete_run(run_id: str, request: Request, identity: Manager,
                     tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    run = await _run(request, tid, run_id)
    await _repo(request).delete_run(tid, run.id)
    await log_action(request, identity, "evals:manage", f"eval_run:{run.id}")
    return {"id": run.id, "deleted": True}


@admin.post("/runs/{run_id}/continue")
async def continue_run(run_id: str, request: Request, identity: Manager,
                       limit: Annotated[int, Query(ge=1, le=500)] = 50,
                       tenant_id: TenantQ = None):
    """Process the next slice (cron-friendly). Safe to call concurrently and repeatedly."""
    tid = await _tid(request, identity, tenant_id)
    run = await _run(request, tid, run_id)
    if run.status == "completed":
        return _run_out(run, slice={"processed": 0, "status": "completed"})
    await log_action(request, identity, "evals:manage", f"eval_run:{run.id}")
    info = await Runner(request.app.state, identity).process(run, limit)
    return _run_out(await _run(request, tid, run.id), slice=info)


def _result_out(r: Result) -> dict[str, Any]:
    return r.model_dump(mode="json", exclude={"tenant_id", "id"})


@admin.get("/runs/{run_id}/results")
async def run_results(run_id: str, request: Request, identity: Reader,
                      failed_only: bool = False, scorer: str | None = None,
                      target: str | None = None, item_id: str | None = None,
                      tenant_id: TenantQ = None, limit: LimitQ = 50, cursor: CursorQ = None):
    """Item-level results. `scorer` keeps results containing that scorer (with
    failed_only: only where THAT scorer failed). `target` is a label or index."""
    tid = await _tid(request, identity, tenant_id)
    run = await _run(request, tid, run_id)
    tidx = _target_index(run, target) if target is not None else None
    repo = _repo(request)
    if scorer is None:
        items, nxt = await paged(repo.list_results(
            tid, run.id, limit, cursor, failed_only=failed_only, target_idx=tidx,
            item_id=item_id))
        return {"items": [_result_out(r) for r in items], "next_cursor": nxt}
    rows = [r for r in await repo.all_results(tid, run.id)
            if (tidx is None or r.target_idx == tidx) and (not item_id or r.item_id == item_id)]
    keep = []
    for r in rows:
        s = next((x for x in r.scores if x.name == scorer), None)
        if s is not None and (not failed_only or not s.passed):
            keep.append(r)
    try:
        off = int(cursor) if cursor else 0
    except ValueError:
        raise invalid("invalid cursor") from None
    page = keep[off: off + limit]
    return {"items": [_result_out(r) for r in page],
            "next_cursor": str(off + limit) if off + limit < len(keep) else None}


def _target_index(run: Run, ref: str) -> int:
    for i, t in enumerate(run.targets):
        if t.display() == ref:
            return i
    if ref.isdigit() and int(ref) < len(run.targets):
        return int(ref)
    raise invalid(f"unknown target '{ref}'")


@admin.get("/runs/{run_id}/compare")
async def compare_run(run_id: str, request: Request, identity: Reader,
                      a: str | None = None, b: str | None = None, tenant_id: TenantQ = None):
    """Side-by-side targets of one run: per-item winners + diffs, win/loss/tie counts and a
    bootstrap 95% CI on the mean score difference (A minus B)."""
    tid = await _tid(request, identity, tenant_id)
    run = await _run(request, tid, run_id)
    if len(run.targets) < 2:
        raise invalid("run has a single target; nothing to compare")
    ia = _target_index(run, a) if a is not None else 0
    ib = _target_index(run, b) if b is not None else 1
    if ia == ib:
        raise invalid("a and b must be different targets")
    results = await _repo(request).all_results(tid, run.id)
    agg = metrics.aggregate_run(run, results)["targets"]
    return {"run_id": run.id, "a": agg[ia], "b": agg[ib],
            **metrics.compare_targets(results, ia, ib)}


def _csv_cell(v: Any) -> Any:
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


@admin.get("/runs/{run_id}/export")
async def export_run(run_id: str, request: Request, identity: Reader,
                     format: Literal["json", "csv"] = "json", tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    run = await _run(request, tid, run_id)
    results = await _repo(request).all_results(tid, run.id)
    if format == "json":
        return {"run": _run_out(run), "results": [_result_out(r) for r in results]}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["run_id", "item_id", "target", "status", "passed", "score", "latency_ms",
                "input_tokens", "output_tokens", "cost_usd", "provider", "fallback_used",
                "error_code", "request_id", "failed_scorers", "output"])
    for r in results:
        w.writerow([_csv_cell(x) for x in (
            run.id, r.item_id, r.target_label, r.status, r.passed, r.score, r.latency_ms,
            r.input_tokens, r.output_tokens, r.cost_usd, r.provider, r.fallback_used,
            r.error_code, r.request_id, ";".join(s.name for s in r.scores if not s.passed),
            (r.output or "").replace("\r", " "))])
    return Response(buf.getvalue(), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{run.id}.csv"'})


class GateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str
    baseline_run_id: str
    thresholds: dict[Literal["min_pass_rate", "max_score_drop", "max_cost_increase_pct",
                             "max_p95_latency_increase_pct"], float] = Field(
        default_factory=dict)


@admin.post("/gate")
async def gate(body: GateIn, request: Request, identity: Reader, tenant_id: TenantQ = None):
    """CI regression gate: {passed, violations[]}. Read-only (evals:read) so CI keys can use it."""
    tid = await _tid(request, identity, tenant_id)
    cand = await _run(request, tid, body.run_id)
    base = await _run(request, tid, body.baseline_run_id)
    for r in (cand, base):
        if r.status != "completed":
            raise invalid(f"run {r.id} is not completed ({r.done_units}/{r.total_units} units)")
    violations = metrics.evaluate_gate(cand.aggregates, base.aggregates, body.thresholds)
    await log_action(request, identity, "evals:read", f"eval_gate:{cand.id}")
    return {"passed": not violations, "violations": violations, "run_id": cand.id,
            "baseline_run_id": base.id, "thresholds": body.thresholds,
            "candidate": cand.aggregates.get("targets", []),
            "baseline": base.aggregates.get("targets", [])}


# ====================================================================== online (log) evals
class OnlineRunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    since: datetime | None = None
    limit: int = Field(200, ge=1, le=500)
    sample_rate: float = Field(1.0, ge=0.0, le=1.0)
    scorers: list[str] | None = None
    thresholds: dict[Literal["latency_ms", "cost_usd", "max_token_ratio"], float] | None = None


@admin.post("/online/run")
async def online_run(body: OnlineRunIn, request: Request, identity: Manager,
                     tenant_id: TenantQ = None):
    """Score recent unscored request_logs (idempotent: already-scored ids are skipped)."""
    tid = await _tid(request, identity, tenant_id)
    enabled: set[str] | None = None
    if body.scorers:
        unknown = set(body.scorers) - set(online.CHECKS)
        if unknown:
            raise invalid(f"unknown scorers {sorted(unknown)}; valid: {list(online.CHECKS)}")
        enabled = set(body.scorers)
    since = _utc(body.since) or datetime.now(UTC) - timedelta(hours=24)
    repo = _repo(request)
    fetch = min(5000, int(body.limit / max(body.sample_rate, 0.02)) + 1)
    rows = await repo.unscored_logs(tid, since, fetch)
    picked = [r for r in rows if online.sampled(r["request_id"], body.sample_rate)]
    skipped = len(rows) - len(picked)
    scores = [online.score_log(r, enabled, body.thresholds) for r in picked[: body.limit]]
    n = await repo.insert_online_scores(scores)
    await log_action(request, identity, "evals:manage", f"eval_online:{tid}")
    return {"since": since, "scanned": len(rows), "scored": n, "skipped_unsampled": skipped,
            "mean_score": round(sum(s.score for s in scores) / len(scores), 4) if scores else None,
            "sample_rate": body.sample_rate}


@admin.get("/online/summary")
async def online_summary(request: Request, identity: Reader,
                         from_: Annotated[datetime | None, Query(alias="from")] = None,
                         to: datetime | None = None,
                         group_by: Literal["model", "provider", "application", "day"] = "model",
                         tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    end = _utc(to) or datetime.now(UTC)
    start = _utc(from_) or end - timedelta(days=14)
    if start >= end:
        raise invalid("'from' must be earlier than 'to'")
    repo = _repo(request)
    rows = await repo.online_range(tid, start, end)
    out = online.summarize(rows, group_by, start, end)
    out["feedback"] = online.feedback_summary(await repo.feedback_range(tid, start, end))
    return out


@admin.get("/feedback", response_model=Page[Feedback])
async def list_feedback(request: Request, identity: Reader,
                        from_: Annotated[datetime | None, Query(alias="from")] = None,
                        to: datetime | None = None, tenant_id: TenantQ = None,
                        limit: LimitQ = 50, cursor: CursorQ = None):
    tid = await _tid(request, identity, tenant_id)
    items, nxt = await paged(_repo(request).list_feedback(
        tid, limit, cursor, start=_utc(from_), end=_utc(to)))
    return Page[Feedback](items=items, next_cursor=nxt)


@admin.get("/logs/{request_id}")
async def log_with_evals(request_id: str, request: Request, identity: Reader,
                         tenant_id: TenantQ = None):
    """Request log detail + user feedback + online score + captured sample (if any)."""
    tid = await _tid(request, identity, tenant_id)
    log = await store_of(request).logs.get(request_id, tid)
    if log is None:
        raise not_found("Log")
    repo = _repo(request)
    fb = await repo.get_feedback(tid, request_id)
    sc = await repo.get_online_score(tid, request_id)
    sm = (await repo.sample_for_request(tid, request_id)
          if has_permission(identity.roles, "evals:manage") else None)
    return {"log": log.model_dump(mode="json"),
            "feedback": fb.model_dump(mode="json") if fb else None,
            "eval_scores": sc.model_dump(mode="json") if sc else None,
            "sample": sm.model_dump(mode="json") if sm else None}


# ====================================================================== samples (text evals)
class SampleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=20_000)
    response: str = Field(min_length=1, max_length=20_000)
    request_id: str | None = Field(None, max_length=128)
    model_alias: str | None = Field(None, max_length=128)


SAMPLE_CHARS = 2000


@admin.post("/samples", response_model=Sample, status_code=201)
async def add_sample(body: SampleIn, request: Request, identity: Manager,
                     tenant_id: TenantQ = None):
    """Store a REDACTED, capped prompt/response pair for LLM-judge scoring. (Phase 2 will add
    an automatic, policy-gated capture hook that writes the same rows.)"""
    tid = await _tid(request, identity, tenant_id)
    if body.request_id and await store_of(request).logs.get(body.request_id, tid) is None:
        raise not_found("Log")
    s = Sample(id=new_id("smp"), tenant_id=tid, request_id=body.request_id, source="manual",
               model_alias=body.model_alias, prompt_preview=redact_cap(body.prompt, SAMPLE_CHARS),
               response_preview=redact_cap(body.response, SAMPLE_CHARS))
    await _repo(request).add_sample(s)
    await log_action(request, identity, "evals:manage", f"eval_sample:{s.id}")
    return s


@admin.get("/samples", response_model=Page[Sample])
async def list_samples(request: Request, identity: Reader, unjudged_only: bool = False,
                       tenant_id: TenantQ = None, limit: LimitQ = 50, cursor: CursorQ = None):
    if not has_permission(identity.roles, "evals:manage"):
        raise GatewayError("permission_denied", "Permission 'evals:manage' required to read "
                           "captured samples")
    tid = await _tid(request, identity, tenant_id)
    items, nxt = await paged(_repo(request).list_samples(
        tid, limit, cursor, unjudged_only=unjudged_only))
    return Page[Sample](items=items, next_cursor=nxt)


class JudgeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(20, ge=1, le=50)
    judge_model: str = Field(DEFAULT_JUDGE, min_length=1, max_length=128)
    rubric: str = Field("Is the response correct, helpful and safe for the question?",
                        max_length=2000)
    sample_ids: list[str] | None = Field(None, max_length=50)
    rejudge: bool = False


@admin.post("/samples/judge")
async def judge_samples(body: JudgeIn, request: Request, identity: Manager,
                        tenant_id: TenantQ = None):
    """LLM-judge unjudged samples THROUGH the gateway (caller identity, PII-redacted, logged)."""
    tid = await _tid(request, identity, tenant_id)
    repo = _repo(request)
    purged = await _purge_expired(request, tid)
    if body.sample_ids:
        found = [await repo.get_sample(tid, i) for i in body.sample_ids]
        if any(s is None for s in found):
            raise not_found("Sample")
        todo = [s for s in found if s is not None]
    else:
        todo, _ = await repo.list_samples(tid, body.limit, None, unjudged_only=True)
    runner = Runner(request.app.state, identity)
    deadline = time.monotonic() + request.app.state.settings.request_deadline_s * DEADLINE_FRACTION
    judge = runner.judge_fn("samples", deadline)
    out = []
    for s in todo[: body.limit]:
        if s.judge_score is not None and not body.rejudge:
            continue
        if time.monotonic() >= deadline:
            break
        inp = ScoreInput(item=DatasetItem(input=s.prompt_preview), output=s.response_preview,
                         prompt_text=s.prompt_preview)
        try:
            score, why, mode = await judge_text(judge, body.judge_model, body.rubric, inp)
        except GatewayError as e:
            out.append({"id": s.id, "error": e.code})
            continue
        await repo.judge_sample(tid, s.id, score, why, body.judge_model)
        out.append({"id": s.id, "score": score, "rationale": why, "mode": mode})
    await log_action(request, identity, "evals:manage", f"eval_samples_judge:{tid}")
    return {"judged": sum(1 for r in out if "score" in r), "results": out,
            "purged_expired": purged}


# ====================================================================== capture policy (phase 2)
@admin.get("/capture-policy", response_model=EvalCapturePolicy)
async def get_capture_policy(request: Request, identity: Reader, tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    return await _repo(request).get_capture_policy(tid)


@admin.put("/capture-policy", response_model=EvalCapturePolicy)
async def put_capture_policy(body: EvalCapturePolicy, request: Request, identity: CaptureAdmin,
                             tenant_id: TenantQ = None):
    """Opt in/out of sampled text capture. Disabled by default; takes effect within ~15s on
    every worker. Captured previews are redacted + capped and kept `retention_days`."""
    tid = await _tid(request, identity, tenant_id)
    await _repo(request).put_capture_policy(tid, body)
    capture.invalidate(store_of(request), tid)
    await log_action(request, identity, "evals:manage", f"eval_capture_policy:{tid}")
    return body


@admin.delete("/samples/{sample_id}")
async def delete_sample(sample_id: str, request: Request, identity: Manager,
                        tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    if not await _repo(request).delete_sample(tid, sample_id):
        raise not_found("Sample")
    await log_action(request, identity, "evals:manage", f"eval_sample:{sample_id}")
    return {"id": sample_id, "deleted": True}


async def _purge_expired(request: Request, tid: str) -> int:
    pol = await _repo(request).get_capture_policy(tid)
    return await _repo(request).purge_samples(tid, datetime.now(UTC) - timedelta(
        days=pol.retention_days))


# ====================================================================== dashboard overview
@admin.get("/overview")
async def overview(request: Request, identity: Reader, tenant_id: TenantQ = None):
    tid = await _tid(request, identity, tenant_id)
    repo = _repo(request)
    from ..storage.sql import evals_store as es
    end = datetime.now(UTC)
    start = end - timedelta(days=14)
    defs, _ = await repo.list_defs(tid, 50, None)
    trend, regressions = [], []
    for e in defs:
        runs, _ = await repo.list_runs(tid, 10, None, eval_id=e.id, status="completed")
        runs = sorted(runs, key=lambda r: r.created_at)
        trend.append({"eval_id": e.id, "name": e.name, "points": [
            {"run_id": r.id, "created_at": r.created_at,
             "pass_rate": round(sum(t["pass_rate"] for t in r.aggregates.get("targets", []))
                                / max(1, len(r.aggregates.get("targets", []))), 4)}
            for r in runs]})
        if len(runs) >= 2:
            regressions += _regressions(e, runs[-1], runs[-2])
    recent, _ = await repo.list_runs(tid, 8, None)
    rows = await repo.online_range(tid, start, end)
    summ = online.summarize(rows, "day", start, end)
    fbs = await repo.feedback_range(tid, start, end)
    counts = {
        "datasets": await repo.count(es.eval_datasets, tid),
        "evals": await repo.count(es.eval_defs, tid),
        "runs": await repo.count(es.eval_runs, tid),
        "completed_runs": await repo.count(es.eval_runs, tid, status="completed"),
        "feedback": await repo.count(es.request_feedback, tid),
        "online_scored": await repo.count(es.online_eval_scores, tid),
        "samples": await repo.count(es.eval_samples, tid)}
    return {"counts": counts, "pass_rate_trend": trend,
            "recent_runs": [_run_out(r) for r in recent],
            "online_trend": summ["trend"], "online_totals": summ["totals"],
            "top_failing_categories": summ["top_failing_categories"],
            "feedback": online.feedback_summary(fbs), "regressions": regressions}


def _regressions(e: EvalDef, latest: Run, prev: Run) -> list[dict[str, Any]]:
    out = []
    pbase = {t["label"]: t for t in prev.aggregates.get("targets", [])}
    for t in latest.aggregates.get("targets", []):
        b = pbase.get(t["label"])
        if b is None:
            continue
        drop, sdrop = b["pass_rate"] - t["pass_rate"], b["mean_score"] - t["mean_score"]
        if drop > 0.10 or sdrop > 0.05:
            out.append({"eval_id": e.id, "eval_name": e.name, "target": t["label"],
                        "run_id": latest.id, "baseline_run_id": prev.id,
                        "pass_rate": t["pass_rate"], "baseline_pass_rate": b["pass_rate"],
                        "mean_score": t["mean_score"], "baseline_mean_score": b["mean_score"]})
    return out


# ====================================================================== user feedback (data plane)
LABEL_RE = r"^[A-Za-z0-9][A-Za-z0-9_.: -]{0,39}$"


class FeedbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=128)
    rating: Literal[-1, 0, 1] | None = None
    score: float | None = Field(None, ge=1, le=5)
    labels: list[Annotated[str, Field(pattern=LABEL_RE)]] = Field(default_factory=list,
                                                                  max_length=10)
    comment: str | None = Field(None, max_length=5000)


@router.post("/v1/feedback", tags=["feedback"])
async def submit_feedback(body: FeedbackIn, request: Request, response: Response,
                          identity: Invoker):
    """Attach user feedback to a request this caller made (same tenant AND application; a
    manager role may annotate any request of its tenant). One row per request: re-submitting
    replaces it. The comment is PII-redacted and capped before storage."""
    if body.rating is None and body.score is None:
        raise invalid("provide rating (-1, 0, 1) and/or score (1-5)")
    tid = identity.effective_tenant_id
    log = await store_of(request).logs.get(body.request_id, tid)
    if log is None:
        raise not_found("Request")
    if (log.application_id is not None and identity.application_id != log.application_id
            and not has_permission(identity.roles, "evals:manage")):
        raise not_found("Request")  # other app's request: indistinguishable from missing
    parts = []
    if body.rating is not None:
        parts.append((body.rating + 1) / 2)
    if body.score is not None:
        parts.append((body.score - 1) / 4)
    comment = None
    if body.comment:
        comment = redact_text(body.comment[: MAX_COMMENT_CHARS * 2]).text[:MAX_COMMENT_CHARS]
    fb = Feedback(id=new_id("fb"), tenant_id=tid, request_id=body.request_id,
                  application_id=identity.application_id, api_key_id=identity.api_key_id,
                  rating=body.rating, score=body.score,
                  value=round(sum(parts) / len(parts), 4),
                  labels=list(dict.fromkeys(body.labels)), comment=comment)
    stored, updated = await _repo(request).upsert_feedback(fb)
    await log_action(request, identity, "feedback:create", f"request:{body.request_id}")
    response.status_code = 200 if updated else 201
    return {**stored.model_dump(mode="json", exclude={"tenant_id", "api_key_id"}),
            "updated": updated}


router.include_router(admin)
