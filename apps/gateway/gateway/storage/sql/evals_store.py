"""F6 evals tables + repository. Every query is tenant-scoped.

Tables share the gateway SQLAlchemy `metadata` (created by `SqlStore.init()` create_all):
eval_datasets, eval_defs, eval_runs, eval_results, request_feedback, online_eval_scores,
eval_samples. Cursors are opaque row offsets (ordering is stable: created_at, id).
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from ...evals.models import (
    Dataset,
    DatasetFull,
    DatasetItem,
    EvalCapturePolicy,
    EvalDef,
    Feedback,
    OnlineScore,
    Result,
    Run,
    Sample,
    ScorerConfig,
    ScorerResult,
    Target,
)
from . import tables as t

_S = sa.String
CLAIM_STALE_S = 120
MAX_SCAN = 20_000

eval_datasets = sa.Table(
    "eval_datasets", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("name", _S(256), nullable=False),
    sa.Column("description", sa.Text, nullable=True),
    sa.Column("version", sa.Integer, nullable=False, default=1),
    sa.Column("item_count", sa.Integer, nullable=False, default=0),
    sa.Column("items", sa.JSON, nullable=False, default=list),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.Column("updated_at", t.UTCDateTime, nullable=False),
    sa.UniqueConstraint("tenant_id", "name", name="uq_eval_dataset_name"),
)

eval_defs = sa.Table(
    "eval_defs", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("name", _S(256), nullable=False),
    sa.Column("description", sa.Text, nullable=True),
    sa.Column("dataset_id", _S(128), nullable=False),
    sa.Column("targets", sa.JSON, nullable=False, default=list),
    sa.Column("scorers", sa.JSON, nullable=False, default=list),
    sa.Column("created_by", _S(256), nullable=True),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.Column("updated_at", t.UTCDateTime, nullable=False),
    sa.UniqueConstraint("tenant_id", "name", name="uq_eval_def_name"),
)

eval_runs = sa.Table(
    "eval_runs", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("eval_id", _S(128), nullable=True, index=True),
    sa.Column("name", _S(256), nullable=True),
    sa.Column("status", _S(16), nullable=False, default="pending"),
    sa.Column("dataset_id", _S(128), nullable=True),
    sa.Column("dataset_version", sa.Integer, nullable=True),
    sa.Column("targets", sa.JSON, nullable=False, default=list),
    sa.Column("scorers", sa.JSON, nullable=False, default=list),
    sa.Column("items", sa.JSON, nullable=False, default=list),  # snapshot
    sa.Column("concurrency", sa.Integer, nullable=False, default=4),
    sa.Column("item_count", sa.Integer, nullable=False, default=0),
    sa.Column("total_units", sa.Integer, nullable=False, default=0),
    sa.Column("done_units", sa.Integer, nullable=False, default=0),
    sa.Column("aggregates", sa.JSON, nullable=False, default=dict),
    sa.Column("created_by", _S(256), nullable=True),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.Column("started_at", t.UTCDateTime, nullable=True),
    sa.Column("finished_at", t.UTCDateTime, nullable=True),
)

eval_results = sa.Table(
    "eval_results", t.metadata,
    sa.Column("id", _S(160), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("run_id", _S(128), nullable=False, index=True),
    sa.Column("item_id", _S(128), nullable=False),
    sa.Column("target_idx", sa.Integer, nullable=False),
    sa.Column("target_label", _S(256), nullable=False, default=""),
    sa.Column("status", _S(16), nullable=False, default="claimed"),
    sa.Column("output", sa.Text, nullable=True),
    sa.Column("error_code", _S(64), nullable=True),
    sa.Column("scores", sa.JSON, nullable=False, default=list),
    sa.Column("passed", sa.Boolean, nullable=False, default=False),
    sa.Column("score", sa.Float, nullable=False, default=0.0),
    sa.Column("latency_ms", sa.Integer, nullable=False, default=0),
    sa.Column("input_tokens", sa.Integer, nullable=False, default=0),
    sa.Column("output_tokens", sa.Integer, nullable=False, default=0),
    sa.Column("cost_usd", sa.Float, nullable=False, default=0.0),
    sa.Column("provider", _S(64), nullable=True),
    sa.Column("fallback_used", sa.Boolean, nullable=False, default=False),
    sa.Column("flags", sa.JSON, nullable=False, default=list),
    sa.Column("request_id", _S(128), nullable=True),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.UniqueConstraint("run_id", "item_id", "target_idx", name="uq_eval_result_unit"),
)

request_feedback = sa.Table(
    "request_feedback", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False),
    sa.Column("request_id", _S(128), nullable=False),
    sa.Column("application_id", _S(128), nullable=True),
    sa.Column("api_key_id", _S(128), nullable=True),
    sa.Column("rating", sa.Integer, nullable=True),
    sa.Column("score", sa.Float, nullable=True),
    sa.Column("value", sa.Float, nullable=False),
    sa.Column("labels", sa.JSON, nullable=False, default=list),
    sa.Column("comment", sa.Text, nullable=True),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.UniqueConstraint("tenant_id", "request_id", name="uq_feedback_request"),
    sa.Index("ix_feedback_tenant_created", "tenant_id", "created_at"),
)

online_eval_scores = sa.Table(
    "online_eval_scores", t.metadata,
    sa.Column("request_id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False),
    sa.Column("request_created_at", t.UTCDateTime, nullable=False),
    sa.Column("scored_at", t.UTCDateTime, nullable=False),
    sa.Column("model_alias", _S(128), nullable=False, default=""),
    sa.Column("provider", _S(64), nullable=True),
    sa.Column("application_id", _S(128), nullable=True),
    sa.Column("status", _S(16), nullable=False, default="success"),
    sa.Column("latency_ms", sa.Integer, nullable=False, default=0),
    sa.Column("cost_usd", sa.Float, nullable=False, default=0.0),
    sa.Column("fallback_used", sa.Boolean, nullable=False, default=False),
    sa.Column("cache_hit", sa.Boolean, nullable=False, default=False),
    sa.Column("score", sa.Float, nullable=False, default=1.0),
    sa.Column("categories", sa.JSON, nullable=False, default=list),
    sa.Column("checks", sa.JSON, nullable=False, default=dict),
    sa.Index("ix_online_scores_tenant_created", "tenant_id", "request_created_at"),
)

eval_samples = sa.Table(
    "eval_samples", t.metadata,
    sa.Column("id", _S(128), primary_key=True),
    sa.Column("tenant_id", _S(128), nullable=False, index=True),
    sa.Column("request_id", _S(128), nullable=True, index=True),
    sa.Column("source", _S(32), nullable=False, default="manual"),
    sa.Column("model_alias", _S(128), nullable=True),
    sa.Column("prompt_preview", sa.Text, nullable=False),
    sa.Column("response_preview", sa.Text, nullable=False),
    sa.Column("created_at", t.UTCDateTime, nullable=False),
    sa.Column("judge_score", sa.Float, nullable=True),
    sa.Column("judge_rationale", sa.Text, nullable=True),
    sa.Column("judge_model", _S(128), nullable=True),
    sa.Column("judged_at", t.UTCDateTime, nullable=True),
)


eval_capture_policies = sa.Table(
    "eval_capture_policies", t.metadata,
    sa.Column("tenant_id", _S(128), primary_key=True),
    sa.Column("enabled", sa.Boolean, nullable=False, default=False),
    sa.Column("sample_rate", sa.Float, nullable=False, default=0.05),
    sa.Column("max_chars", sa.Integer, nullable=False, default=1000),
    sa.Column("retention_days", sa.Integer, nullable=False, default=30),
    sa.Column("updated_at", t.UTCDateTime, nullable=False),
)


def _off(cursor: str | None) -> int:
    try:
        return max(0, int(cursor)) if cursor else 0
    except ValueError as exc:
        raise ValueError("invalid cursor") from exc


def _page(rows: list[Any], limit: int, offset: int) -> tuple[list[Any], str | None]:
    more = len(rows) > limit
    return rows[:limit], (str(offset + limit) if more else None)


def _lim(limit: int) -> int:
    return max(1, min(int(limit), 200))


class SqlEvalsRepo:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        # Serialises statements: tests/demos use a single shared in-memory SQLite connection
        # (StaticPool) on which interleaved transactions would lose writes.
        self._lock = asyncio.Lock()

    async def _all(self, stmt) -> list[Any]:
        async with self._lock, self.engine.connect() as conn:
            return list((await conn.execute(stmt)).mappings().all())

    async def _exec(self, stmt) -> int:
        async with self._lock, self.engine.begin() as conn:
            return (await conn.execute(stmt)).rowcount

    # ------------------------------------------------------------------ datasets
    @staticmethod
    def _ds(r, full: bool = False) -> Dataset | DatasetFull:
        base = {k: r[k] for k in Dataset.model_fields}
        if full:
            return DatasetFull(**base, items=[DatasetItem(**i) for i in r["items"] or []])
        return Dataset(**base)

    async def create_dataset(self, d: DatasetFull) -> DatasetFull:
        async with self._lock, self.engine.begin() as conn:
            await conn.execute(sa.insert(eval_datasets).values(
                id=d.id, tenant_id=d.tenant_id, name=d.name, description=d.description,
                version=d.version, item_count=len(d.items),
                items=[i.model_dump(mode="json") for i in d.items],
                created_at=d.created_at, updated_at=d.updated_at))
        return d

    async def get_dataset(self, tenant_id: str, ref: str) -> DatasetFull | None:
        c = eval_datasets.c
        rows = await self._all(sa.select(eval_datasets).where(
            c.tenant_id == tenant_id, sa.or_(c.id == ref, c.name == ref)))
        if not rows:
            return None
        return self._ds(next((r for r in rows if r["id"] == ref), rows[0]), True)

    async def list_datasets(self, tenant_id: str, limit: int, cursor: str | None):
        limit, off = _lim(limit), _off(cursor)
        cols = [c for c in eval_datasets.c if c.name != "items"]
        rows = await self._all(sa.select(*cols).where(eval_datasets.c.tenant_id == tenant_id)
                               .order_by(eval_datasets.c.created_at.desc(), eval_datasets.c.id)
                               .limit(limit + 1).offset(off))
        items, nxt = _page(rows, limit, off)
        return [self._ds(r) for r in items], nxt

    async def count(self, table: sa.Table, tenant_id: str, **where) -> int:
        stmt = sa.select(sa.func.count().label("n")).select_from(table).where(
            table.c.tenant_id == tenant_id)
        for k, v in where.items():
            stmt = stmt.where(table.c[k] == v)
        return int((await self._all(stmt))[0]["n"])

    async def update_dataset(self, tenant_id: str, dataset_id: str, **f: Any) -> bool:
        vals: dict[str, Any] = {"updated_at": datetime.now(UTC)}
        for k in ("name", "description"):
            if k in f:
                vals[k] = f[k]
        if "items" in f:
            vals["items"] = [i.model_dump(mode="json") for i in f["items"]]
            vals["item_count"] = len(f["items"])
            vals["version"] = eval_datasets.c.version + 1
        c = eval_datasets.c
        return await self._exec(sa.update(eval_datasets).where(
            c.tenant_id == tenant_id, c.id == dataset_id).values(**vals)) > 0

    async def delete_dataset(self, tenant_id: str, dataset_id: str) -> bool:
        c = eval_datasets.c
        return await self._exec(sa.delete(eval_datasets).where(
            c.tenant_id == tenant_id, c.id == dataset_id)) > 0

    # ------------------------------------------------------------------ eval defs
    @staticmethod
    def _def(r) -> EvalDef:
        return EvalDef(**{**{k: r[k] for k in EvalDef.model_fields if k not in
                             ("targets", "scorers")},
                          "targets": [Target(**x) for x in r["targets"]],
                          "scorers": [ScorerConfig(**x) for x in r["scorers"]]})

    async def create_def(self, e: EvalDef) -> EvalDef:
        async with self._lock, self.engine.begin() as conn:
            await conn.execute(sa.insert(eval_defs).values(
                id=e.id, tenant_id=e.tenant_id, name=e.name, description=e.description,
                dataset_id=e.dataset_id, targets=[x.model_dump(mode="json") for x in e.targets],
                scorers=[x.model_dump(mode="json") for x in e.scorers],
                created_by=e.created_by, created_at=e.created_at, updated_at=e.updated_at))
        return e

    async def get_def(self, tenant_id: str, ref: str) -> EvalDef | None:
        c = eval_defs.c
        rows = await self._all(sa.select(eval_defs).where(
            c.tenant_id == tenant_id, sa.or_(c.id == ref, c.name == ref)))
        if not rows:
            return None
        return self._def(next((r for r in rows if r["id"] == ref), rows[0]))

    async def list_defs(self, tenant_id: str, limit: int, cursor: str | None):
        limit, off = _lim(limit), _off(cursor)
        rows = await self._all(sa.select(eval_defs).where(eval_defs.c.tenant_id == tenant_id)
                               .order_by(eval_defs.c.created_at.desc(), eval_defs.c.id)
                               .limit(limit + 1).offset(off))
        items, nxt = _page(rows, limit, off)
        return [self._def(r) for r in items], nxt

    async def update_def(self, tenant_id: str, eval_id: str, **f: Any) -> bool:
        vals: dict[str, Any] = {"updated_at": datetime.now(UTC)}
        for k in ("name", "description", "dataset_id"):
            if k in f:
                vals[k] = f[k]
        for k in ("targets", "scorers"):
            if k in f:
                vals[k] = [x.model_dump(mode="json") for x in f[k]]
        c = eval_defs.c
        return await self._exec(sa.update(eval_defs).where(
            c.tenant_id == tenant_id, c.id == eval_id).values(**vals)) > 0

    async def delete_def(self, tenant_id: str, eval_id: str) -> bool:
        c = eval_defs.c
        return await self._exec(sa.delete(eval_defs).where(
            c.tenant_id == tenant_id, c.id == eval_id)) > 0

    # ------------------------------------------------------------------ runs
    @staticmethod
    def _run(r) -> Run:
        return Run(**{**{k: r[k] for k in Run.model_fields if k not in ("targets", "scorers")},
                      "targets": [Target(**x) for x in r["targets"]],
                      "scorers": [ScorerConfig(**x) for x in r["scorers"]]})

    async def create_run(self, run: Run, items: list[DatasetItem]) -> Run:
        async with self._lock, self.engine.begin() as conn:
            await conn.execute(sa.insert(eval_runs).values(
                id=run.id, tenant_id=run.tenant_id, eval_id=run.eval_id, name=run.name,
                status=run.status, dataset_id=run.dataset_id,
                dataset_version=run.dataset_version,
                targets=[x.model_dump(mode="json") for x in run.targets],
                scorers=[x.model_dump(mode="json") for x in run.scorers],
                items=[i.model_dump(mode="json") for i in items], concurrency=run.concurrency,
                item_count=run.item_count, total_units=run.total_units,
                done_units=run.done_units, aggregates=run.aggregates,
                created_by=run.created_by, created_at=run.created_at,
                started_at=run.started_at, finished_at=run.finished_at))
        return run

    async def get_run(self, tenant_id: str, run_id: str) -> Run | None:
        cols = [c for c in eval_runs.c if c.name != "items"]
        rows = await self._all(sa.select(*cols).where(
            eval_runs.c.tenant_id == tenant_id, eval_runs.c.id == run_id))
        return self._run(rows[0]) if rows else None

    async def run_items(self, tenant_id: str, run_id: str) -> list[DatasetItem]:
        rows = await self._all(sa.select(eval_runs.c["items"]).where(
            eval_runs.c.tenant_id == tenant_id, eval_runs.c.id == run_id))
        return [DatasetItem(**i) for i in (rows[0]["items"] if rows else [])]

    async def list_runs(self, tenant_id: str, limit: int, cursor: str | None, *,
                        eval_id: str | None = None, status: str | None = None,
                        since: datetime | None = None, ascending: bool = False):
        limit, off = _lim(limit), _off(cursor)
        c = eval_runs.c
        cols = [x for x in c if x.name != "items"]
        stmt = sa.select(*cols).where(c.tenant_id == tenant_id)
        if eval_id:
            stmt = stmt.where(c.eval_id == eval_id)
        if status:
            stmt = stmt.where(c.status == status)
        if since:
            stmt = stmt.where(c.created_at >= since)
        order = (c.created_at, c.id) if ascending else (c.created_at.desc(), c.id)
        rows = await self._all(stmt.order_by(*order).limit(limit + 1).offset(off))
        items, nxt = _page(rows, limit, off)
        return [self._run(r) for r in items], nxt

    async def update_run(self, tenant_id: str, run_id: str, **vals: Any) -> bool:
        c = eval_runs.c
        return await self._exec(sa.update(eval_runs).where(
            c.tenant_id == tenant_id, c.id == run_id).values(**vals)) > 0

    async def delete_run(self, tenant_id: str, run_id: str) -> bool:
        async with self._lock, self.engine.begin() as conn:
            await conn.execute(sa.delete(eval_results).where(
                eval_results.c.tenant_id == tenant_id, eval_results.c.run_id == run_id))
            res = await conn.execute(sa.delete(eval_runs).where(
                eval_runs.c.tenant_id == tenant_id, eval_runs.c.id == run_id))
            return res.rowcount > 0

    # ------------------------------------------------------------------ results
    @staticmethod
    def _result(r) -> Result:
        d = {k: r[k] for k in Result.model_fields if k != "scores"}
        d["scores"] = [ScorerResult(**s) for s in (r["scores"] or [])]
        return Result(**d)

    async def claim(self, tenant_id: str, run_id: str, item_id: str, idx: int,
                    label: str) -> bool:
        """Atomically claim one (item, target) unit. A claim older than CLAIM_STALE_S (a crashed
        worker) can be taken over."""
        now = datetime.now(UTC)
        try:
            async with self._lock, self.engine.begin() as conn:
                await conn.execute(sa.insert(eval_results).values(
                    id=f"{run_id}:{idx}:{item_id}", tenant_id=tenant_id, run_id=run_id,
                    item_id=item_id, target_idx=idx, target_label=label, status="claimed",
                    scores=[], flags=[], created_at=now))
            return True
        except IntegrityError:
            c = eval_results.c
            n = await self._exec(sa.update(eval_results).where(
                c.run_id == run_id, c.item_id == item_id, c.target_idx == idx,
                c.tenant_id == tenant_id, c.status == "claimed",
                c.created_at < now - timedelta(seconds=CLAIM_STALE_S)).values(created_at=now))
            return n == 1

    async def release_claim(self, tenant_id: str, run_id: str, item_id: str, idx: int) -> None:
        c = eval_results.c
        await self._exec(sa.delete(eval_results).where(
            c.tenant_id == tenant_id, c.run_id == run_id, c.item_id == item_id,
            c.target_idx == idx, c.status == "claimed"))

    async def finish_result(self, tenant_id: str, r: Result) -> None:
        c = eval_results.c
        await self._exec(sa.update(eval_results).where(
            c.run_id == r.run_id, c.item_id == r.item_id, c.target_idx == r.target_idx,
            c.tenant_id == tenant_id).values(
                status=r.status, output=r.output, error_code=r.error_code,
                scores=[s.model_dump(mode="json") for s in r.scores], passed=r.passed,
                score=r.score, latency_ms=r.latency_ms, input_tokens=r.input_tokens,
                output_tokens=r.output_tokens, cost_usd=r.cost_usd, provider=r.provider,
                fallback_used=r.fallback_used, flags=r.flags, request_id=r.request_id))

    async def insert_result(self, r: Result) -> None:
        """Direct insert of a finished result (demo loader / tests)."""
        async with self._lock, self.engine.begin() as conn:
            await conn.execute(sa.insert(eval_results).values(
                id=f"{r.run_id}:{r.target_idx}:{r.item_id}", tenant_id=r.tenant_id,
                run_id=r.run_id, item_id=r.item_id, target_idx=r.target_idx,
                target_label=r.target_label, status=r.status, output=r.output,
                error_code=r.error_code, scores=[s.model_dump(mode="json") for s in r.scores],
                passed=r.passed, score=r.score, latency_ms=r.latency_ms,
                input_tokens=r.input_tokens, output_tokens=r.output_tokens,
                cost_usd=r.cost_usd, provider=r.provider, fallback_used=r.fallback_used,
                flags=r.flags, request_id=r.request_id, created_at=r.created_at))

    async def unit_state(self, tenant_id: str, run_id: str) -> dict[tuple[str, int], str]:
        c = eval_results.c
        rows = await self._all(sa.select(c.item_id, c.target_idx, c.status).where(
            c.tenant_id == tenant_id, c.run_id == run_id))
        return {(r["item_id"], r["target_idx"]): r["status"] for r in rows}

    async def all_results(self, tenant_id: str, run_id: str) -> list[Result]:
        c = eval_results.c
        rows = await self._all(sa.select(eval_results).where(
            c.tenant_id == tenant_id, c.run_id == run_id, c.status != "claimed")
            .order_by(c.target_idx, c.item_id).limit(MAX_SCAN))
        return [self._result(r) for r in rows]

    async def list_results(self, tenant_id: str, run_id: str, limit: int, cursor: str | None, *,
                           failed_only: bool = False, target_idx: int | None = None,
                           item_id: str | None = None):
        limit, off = _lim(limit), _off(cursor)
        c = eval_results.c
        stmt = sa.select(eval_results).where(
            c.tenant_id == tenant_id, c.run_id == run_id, c.status != "claimed")
        if failed_only:
            stmt = stmt.where(c.passed.is_(False))
        if target_idx is not None:
            stmt = stmt.where(c.target_idx == target_idx)
        if item_id:
            stmt = stmt.where(c.item_id == item_id)
        rows = await self._all(stmt.order_by(c.target_idx, c.item_id)
                               .limit(limit + 1).offset(off))
        items, nxt = _page(rows, limit, off)
        return [self._result(r) for r in items], nxt

    # ------------------------------------------------------------------ feedback
    @staticmethod
    def _fb(r) -> Feedback:
        return Feedback(**{k: r[k] for k in Feedback.model_fields})

    async def upsert_feedback(self, f: Feedback) -> tuple[Feedback, bool]:
        """One feedback row per (tenant, request); a second submission replaces the first."""
        c = request_feedback.c
        vals = dict(application_id=f.application_id, api_key_id=f.api_key_id, rating=f.rating,
                    score=f.score, value=f.value, labels=f.labels, comment=f.comment)
        try:
            async with self._lock, self.engine.begin() as conn:
                await conn.execute(sa.insert(request_feedback).values(
                    id=f.id, tenant_id=f.tenant_id, request_id=f.request_id,
                    created_at=f.created_at, **vals))
            return f, False
        except IntegrityError:
            await self._exec(sa.update(request_feedback).where(
                c.tenant_id == f.tenant_id, c.request_id == f.request_id).values(
                    created_at=f.created_at, **vals))
            cur = await self.get_feedback(f.tenant_id, f.request_id)
            return cur or f, True

    async def get_feedback(self, tenant_id: str, request_id: str) -> Feedback | None:
        c = request_feedback.c
        rows = await self._all(sa.select(request_feedback).where(
            c.tenant_id == tenant_id, c.request_id == request_id))
        return self._fb(rows[0]) if rows else None

    async def list_feedback(self, tenant_id: str, limit: int, cursor: str | None, *,
                            start: datetime | None = None, end: datetime | None = None):
        limit, off = _lim(limit), _off(cursor)
        c = request_feedback.c
        stmt = sa.select(request_feedback).where(c.tenant_id == tenant_id)
        if start:
            stmt = stmt.where(c.created_at >= start)
        if end:
            stmt = stmt.where(c.created_at < end)
        rows = await self._all(stmt.order_by(c.created_at.desc(), c.id)
                               .limit(limit + 1).offset(off))
        items, nxt = _page(rows, limit, off)
        return [self._fb(r) for r in items], nxt

    async def feedback_range(self, tenant_id: str, start: datetime, end: datetime
                             ) -> list[Feedback]:
        c = request_feedback.c
        rows = await self._all(sa.select(request_feedback).where(
            c.tenant_id == tenant_id, c.created_at >= start, c.created_at < end).limit(MAX_SCAN))
        return [self._fb(r) for r in rows]

    async def delete_feedback_by_prefix(self, tenant_id: str, prefix: str) -> int:
        c = request_feedback.c
        return await self._exec(sa.delete(request_feedback).where(
            c.tenant_id == tenant_id, c.id.like(prefix + "%")))

    # ------------------------------------------------------------------ online scores
    @staticmethod
    def _os(r) -> OnlineScore:
        return OnlineScore(**{k: r[k] for k in OnlineScore.model_fields})

    async def unscored_logs(self, tenant_id: str, since: datetime, limit: int) -> list[Any]:
        """request_logs rows (newest first) with no online score yet."""
        rl, os_ = t.request_logs.c, online_eval_scores.c
        scored = sa.select(os_.request_id).where(os_.tenant_id == tenant_id)
        return await self._all(sa.select(t.request_logs).where(
            rl.tenant_id == tenant_id, rl.created_at >= since, rl.request_id.not_in(scored))
            .order_by(rl.created_at.desc(), rl.request_id).limit(limit))

    async def insert_online_scores(self, scores: list[OnlineScore]) -> int:
        n = 0
        for s in scores:  # per-row so a concurrent duplicate never aborts the batch
            try:
                async with self._lock, self.engine.begin() as conn:
                    await conn.execute(sa.insert(online_eval_scores).values(
                        **s.model_dump()))
                n += 1
            except IntegrityError:
                continue
        return n

    async def get_online_score(self, tenant_id: str, request_id: str) -> OnlineScore | None:
        c = online_eval_scores.c
        rows = await self._all(sa.select(online_eval_scores).where(
            c.tenant_id == tenant_id, c.request_id == request_id))
        return self._os(rows[0]) if rows else None

    async def online_range(self, tenant_id: str, start: datetime, end: datetime
                           ) -> list[OnlineScore]:
        c = online_eval_scores.c
        rows = await self._all(sa.select(online_eval_scores).where(
            c.tenant_id == tenant_id, c.request_created_at >= start,
            c.request_created_at < end).order_by(c.request_created_at).limit(MAX_SCAN))
        return [self._os(r) for r in rows]

    async def delete_online_by_prefix(self, tenant_id: str, prefix: str) -> int:
        c = online_eval_scores.c
        return await self._exec(sa.delete(online_eval_scores).where(
            c.tenant_id == tenant_id, c.request_id.like(prefix + "%")))

    # ------------------------------------------------------------------ samples
    @staticmethod
    def _sample(r) -> Sample:
        return Sample(**{k: r[k] for k in Sample.model_fields})

    async def add_sample(self, s: Sample) -> Sample:
        async with self._lock, self.engine.begin() as conn:
            await conn.execute(sa.insert(eval_samples).values(**s.model_dump()))
        return s

    async def get_sample(self, tenant_id: str, sample_id: str) -> Sample | None:
        c = eval_samples.c
        rows = await self._all(sa.select(eval_samples).where(
            c.tenant_id == tenant_id, c.id == sample_id))
        return self._sample(rows[0]) if rows else None

    async def sample_for_request(self, tenant_id: str, request_id: str) -> Sample | None:
        c = eval_samples.c
        rows = await self._all(sa.select(eval_samples).where(
            c.tenant_id == tenant_id, c.request_id == request_id).limit(1))
        return self._sample(rows[0]) if rows else None

    async def list_samples(self, tenant_id: str, limit: int, cursor: str | None, *,
                           unjudged_only: bool = False):
        limit, off = _lim(limit), _off(cursor)
        c = eval_samples.c
        stmt = sa.select(eval_samples).where(c.tenant_id == tenant_id)
        if unjudged_only:
            stmt = stmt.where(c.judge_score.is_(None))
        rows = await self._all(stmt.order_by(c.created_at.desc(), c.id)
                               .limit(limit + 1).offset(off))
        items, nxt = _page(rows, limit, off)
        return [self._sample(r) for r in items], nxt

    async def judge_sample(self, tenant_id: str, sample_id: str, score: float,
                           rationale: str, model: str) -> None:
        c = eval_samples.c
        await self._exec(sa.update(eval_samples).where(
            c.tenant_id == tenant_id, c.id == sample_id).values(
                judge_score=score, judge_rationale=rationale[:1000], judge_model=model,
                judged_at=datetime.now(UTC)))

    async def delete_samples_by_prefix(self, tenant_id: str, prefix: str) -> int:
        c = eval_samples.c
        return await self._exec(sa.delete(eval_samples).where(
            c.tenant_id == tenant_id, c.id.like(prefix + "%")))

    # ------------------------------------------------------------------ capture policy (phase 2)
    async def get_capture_policy(self, tenant_id: str) -> EvalCapturePolicy:
        rows = await self._all(sa.select(eval_capture_policies).where(
            eval_capture_policies.c.tenant_id == tenant_id))
        if not rows:
            return EvalCapturePolicy()  # disabled by default
        r = rows[0]
        return EvalCapturePolicy(enabled=r["enabled"], sample_rate=r["sample_rate"],
                                 max_chars=r["max_chars"], retention_days=r["retention_days"])

    async def put_capture_policy(self, tenant_id: str, p: EvalCapturePolicy) -> None:
        c = eval_capture_policies.c
        vals = dict(enabled=p.enabled, sample_rate=p.sample_rate, max_chars=p.max_chars,
                    retention_days=p.retention_days, updated_at=datetime.now(UTC))
        n = await self._exec(sa.update(eval_capture_policies).where(
            c.tenant_id == tenant_id).values(**vals))
        if n == 0:
            async with self._lock, self.engine.begin() as conn:
                await conn.execute(sa.insert(eval_capture_policies).values(
                    tenant_id=tenant_id, **vals))

    async def purge_samples(self, tenant_id: str, before: datetime) -> int:
        c = eval_samples.c
        return await self._exec(sa.delete(eval_samples).where(
            c.tenant_id == tenant_id, c.created_at < before))

    async def delete_sample(self, tenant_id: str, sample_id: str) -> bool:
        c = eval_samples.c
        return await self._exec(sa.delete(eval_samples).where(
            c.tenant_id == tenant_id, c.id == sample_id)) > 0
