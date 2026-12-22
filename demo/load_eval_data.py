#!/usr/bin/env python
"""Load 14 days of historical EVAL data for tenant acme (offline runs, online scores, feedback).

  apps/gateway/.venv/bin/python demo/load_eval_data.py [--days 14] [--seed 42] [--db-url ...] [--reset-demo]

Writes through the project's own SqlStore / evals repo. Everything it creates is tagged with the
prefix "demo-" so a re-run (or --reset-demo) removes only its own rows:
  * eval `demo-prompt-versions` (id demo-eval-prompts) + runs `demo-run-*` and their results
    - improvement: `prompt v2` pass rate climbs ~0.55 -> ~0.85 over the window
    - regression: `prompt v3` collapses on day ~9 (pass rate -30 points) and stays down
    - cost jump: both targets cost ~3x on day ~11 (a model switch)
  * runs `demo-run-qa-*` for the seeded `support-qa-regression` eval (steady, slightly improving)
  * online scores for loader-created request logs (request_id `demo-*`, see load_demo_data.py),
    scored with the real online scorers => natural score trend
  * feedback rows `demo-fb-*` on a sample of those requests (thumbs + labels, trending up)
Run load_demo_data.py first for the request logs (online scores are skipped without them).
Safe on demo databases only.
"""
from __future__ import annotations

import argparse
import asyncio
import math
import os
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "apps" / "gateway"))

DEFAULT_DB = "sqlite+aiosqlite:///./gateway-demo.db"  # override with --db-url / DATABASE_URL
DEFAULT_PEPPER = "ui-demo-pepper-not-secret"
TENANT = "acme"
P = "demo-"
EVAL_ID = "demo-eval-prompts"
LABELS = {"up": ["helpful", "accurate", "fast", "well-formatted"],
          "down": ["wrong", "too-long", "off-topic", "slow", "unsafe"]}


def lognorm(rng: random.Random, p50: float, p95: float) -> float:
    mu, sigma = math.log(p50), max(0.05, (math.log(p95) - math.log(p50)) / 1.645)
    return math.exp(rng.gauss(mu, sigma))


async def purge(store) -> dict[str, int]:
    import sqlalchemy as sa

    from gateway.storage.sql import evals_store as es
    out = {}
    async with store.engine.begin() as c:
        out["results"] = (await c.execute(sa.delete(es.eval_results).where(
            es.eval_results.c.run_id.like(f"{P}%")))).rowcount
        out["runs"] = (await c.execute(sa.delete(es.eval_runs).where(
            es.eval_runs.c.id.like(f"{P}%")))).rowcount
        out["evals"] = (await c.execute(sa.delete(es.eval_defs).where(
            es.eval_defs.c.id.like(f"{P}%")))).rowcount
        out["feedback"] = (await c.execute(sa.delete(es.request_feedback).where(
            es.request_feedback.c.id.like(f"{P}fb-%")))).rowcount
        out["online_scores"] = (await c.execute(sa.delete(es.online_eval_scores).where(
            es.online_eval_scores.c.request_id.like(f"{P}%")))).rowcount
    return out


def synth_run(rng, run, items, targets_curve, day_idx, n_days):
    """Build synthetic Results for every (item, target). targets_curve: per target dict(
    pass_p, cost_mult, lat_p50)."""
    from gateway.evals.models import Result, ScorerResult
    res = []
    for ti, curve in enumerate(targets_curve):
        for it in items:
            ok = rng.random() < curve["pass_p"]
            lat = int(lognorm(rng, curve["lat_p50"], curve["lat_p50"] * 2.4))
            cost = round(curve["cost_base"] * curve["cost_mult"] * rng.uniform(0.8, 1.25), 6)
            sc = round(rng.uniform(0.85, 1.0) if ok else rng.uniform(0.1, 0.6), 3)
            scores = [
                ScorerResult(name="contains", type="contains", score=1.0 if ok else 0.0,
                             passed=ok),
                ScorerResult(name="llm_judge", type="llm_judge", score=sc, passed=sc >= 0.7,
                             details={"mode": "demo"}),
                ScorerResult(name="latency_ms", type="latency_ms",
                             score=1.0 if lat <= 1800 else 0.5, passed=lat <= 1800)]
            passed = all(s.passed for s in scores)
            res.append(Result(
                id=f"{run.id}:{ti}:{it.id}", tenant_id=TENANT, run_id=run.id, item_id=str(it.id),
                target_idx=ti, target_label=run.targets[ti].display(), status="ok",
                output=f"Echo: {it.input if isinstance(it.input, str) else 'demo'}"[:400],
                scores=scores, passed=passed, score=round(sum(s.score for s in scores) / 3, 4),
                latency_ms=lat, input_tokens=rng.randint(60, 220),
                output_tokens=rng.randint(40, 260), cost_usd=cost, provider="demo",
                fallback_used=rng.random() < 0.02, created_at=run.created_at))
    return res


async def load_runs(store, rng, now, days) -> dict[str, int]:
    from gateway.evals import metrics
    from gateway.evals.models import EvalDef, Run, ScorerConfig, Target
    from gateway.storage.seed_evals import seed_evals
    repo = store.evals
    await seed_evals(store, None)
    qa = await repo.get_dataset(TENANT, "support-qa-basic")
    qa_eval = await repo.get_def(TENANT, "support-qa-regression")
    if qa is None or qa_eval is None:
        raise SystemExit("acme eval seed data missing (start the new gateway once to seed it)")
    scorers = [ScorerConfig(type="contains"),
               ScorerConfig(type="llm_judge", judge_model="mock-echo", pass_threshold=0.7),
               ScorerConfig(type="latency_ms", max_ms=1800)]
    ab = EvalDef(id=EVAL_ID, tenant_id=TENANT, name="demo-prompt-versions",
                 description="A/B of prompt v2 vs prompt v3 on support-qa-basic (demo data)",
                 dataset_id=qa.id, created_by="demo-loader",
                 targets=[Target(label="prompt v2", model="fast", prompt_template="support@2"),
                          Target(label="prompt v3", model="fast", prompt_template="support@3")],
                 scorers=scorers)
    await repo.create_def(ab)
    n_runs = n_res = 0
    for d in range(days):  # d = 0 is the oldest day
        ts = (now - timedelta(days=days - 1 - d)).replace(hour=3, minute=0, second=0,
                                                         microsecond=0)
        frac = d / max(1, days - 1)
        # --- prompt A/B eval (every day)
        v2 = 0.55 + 0.30 * frac
        v3 = 0.62 + 0.25 * frac - (0.32 if d >= 9 else 0.0)  # regression from day 9
        mult = 3.1 if d == 11 else 1.0  # cost jump
        curves = [dict(pass_p=v2, cost_mult=mult, lat_p50=620, cost_base=0.0021),
                  dict(pass_p=v3, cost_mult=mult, lat_p50=700, cost_base=0.0026)]
        run = Run(id=f"{P}run-ab-{d:02d}", tenant_id=TENANT, eval_id=EVAL_ID,
                  name=f"nightly {ts:%Y-%m-%d}", status="completed", dataset_id=qa.id,
                  dataset_version=qa.version, targets=ab.targets, scorers=scorers,
                  concurrency=4, item_count=len(qa.items),
                  total_units=len(qa.items) * 2, done_units=len(qa.items) * 2,
                  created_by="demo-loader", created_at=ts, started_at=ts,
                  finished_at=ts + timedelta(minutes=2))
        results = synth_run(rng, run, qa.items, curves, d, days)
        run.aggregates = metrics.aggregate_run(run, results)
        await repo.create_run(run, qa.items)
        for r in results:
            await repo.insert_result(r)
        n_runs, n_res = n_runs + 1, n_res + len(results)
        # --- seeded eval (steady, slightly improving), every 2nd day
        if d % 2 == 0:
            qrun = Run(id=f"{P}run-qa-{d:02d}", tenant_id=TENANT, eval_id=qa_eval.id,
                       name=f"qa {ts:%Y-%m-%d}", status="completed", dataset_id=qa.id,
                       dataset_version=qa.version, targets=qa_eval.targets,
                       scorers=qa_eval.scorers, concurrency=4, item_count=len(qa.items),
                       total_units=len(qa.items), done_units=len(qa.items),
                       created_by="demo-loader", created_at=ts + timedelta(hours=1),
                       started_at=ts, finished_at=ts + timedelta(minutes=1))
            qres = synth_run(rng, qrun, qa.items,
                             [dict(pass_p=0.58 + 0.06 * frac, cost_mult=1.0, lat_p50=8,
                                   cost_base=0.0)], d, days)
            qrun.aggregates = metrics.aggregate_run(qrun, qres)
            await repo.create_run(qrun, qa.items)
            for r in qres:
                await repo.insert_result(r)
            n_runs, n_res = n_runs + 1, n_res + len(qres)
    return {"runs": n_runs, "results": n_res}


async def load_online(store, rng, days) -> dict[str, int]:
    import sqlalchemy as sa

    from gateway.evals import online
    from gateway.evals.models import Feedback
    from gateway.storage.sql import tables as t
    repo = store.evals
    since = datetime.now(UTC) - timedelta(days=days + 1)
    rl = t.request_logs.c
    async with store.engine.connect() as c:
        rows = list((await c.execute(sa.select(t.request_logs).where(
            rl.tenant_id == TENANT, rl.request_id.like(f"{P}%"), rl.created_at >= since)
            .order_by(rl.created_at).limit(8000))).mappings().all())
    if not rows:
        print("  (no demo-* request logs for acme: run demo/load_demo_data.py first)")
        return {"online_scores": 0, "feedback": 0}
    scores = [online.score_log(r) for r in rows]
    n_scores = await repo.insert_online_scores(scores)
    n_fb = 0
    for r, s in zip(rows, scores, strict=True):
        day_frac = (r["created_at"] - since).total_seconds() / (days * 86400)
        if rng.random() > 0.06 or r["status"] == "error" and rng.random() < 0.5:
            continue
        up_p = min(0.95, max(0.2, 0.55 + 0.3 * day_frac + (s.score - 0.8)))
        up = rng.random() < up_p
        labels = rng.sample(LABELS["up" if up else "down"], rng.randint(0, 2))
        await repo.upsert_feedback(Feedback(
            id=f"{P}fb-{n_fb:05d}", tenant_id=TENANT, request_id=r["request_id"],
            application_id=r["application_id"], api_key_id=r["api_key_id"],
            rating=1 if up else -1, score=None, value=1.0 if up else 0.0, labels=labels,
            comment=None, created_at=r["created_at"] + timedelta(seconds=rng.randint(5, 600))))
        n_fb += 1
    return {"online_scores": n_scores, "feedback": n_fb}


async def amain(a) -> int:
    os.environ["DATABASE_URL"] = a.db_url
    os.environ["API_KEY_PEPPER"] = a.pepper
    os.environ.setdefault("ENVIRONMENT", "local")
    import gateway.providers  # noqa: F401  (import order avoids a secrets/config cycle)
    from gateway.config import Settings
    from gateway.storage.factory import build_store
    settings = Settings()
    store = build_store(settings)
    await store.init()
    try:
        print("purged demo-tagged eval data:", await purge(store))
        if a.reset_demo:
            return 0
        if await store.tenants.get(TENANT) is None:
            print("tenant acme missing: start the gateway once to seed it", file=sys.stderr)
            return 2
        now = datetime.now(UTC)
        rng = random.Random(a.seed)
        print("offline:", await load_runs(store, rng, now, a.days))
        print("online :", await load_online(store, rng, a.days))
    finally:
        await store.dispose()
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--days", type=int, default=14)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--db-url", default=os.environ.get("DATABASE_URL", DEFAULT_DB))
    p.add_argument("--pepper", default=os.environ.get("API_KEY_PEPPER", DEFAULT_PEPPER))
    p.add_argument("--reset-demo", action="store_true",
                   help="delete only demo-tagged eval data, then exit")
    return asyncio.run(amain(p.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
