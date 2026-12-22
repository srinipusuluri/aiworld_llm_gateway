"""Deep readiness: per-dependency pass/fail with latency.

Status semantics (see docs/runbooks/ha-dr.md):
  ok        every check passed
  degraded  serving, but a non-critical dependency is impaired (KV on memory fallback, replica
            down, provider unreachable, config warning). HTTP 200.
  not_ready a critical dependency failed (DB unreachable/timeout, schema incomplete,
            draining). HTTP 503 so load balancers / K8s stop routing here.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

import sqlalchemy as sa

from ..config import Settings

CRITICAL = ("db", "migrations")


async def _timed(name: str, coro: Awaitable[Any], timeout_s: float) -> dict[str, Any]:
    """Run a check with a hard deadline. A hung driver call (e.g. a locked SQLite file) can
    ignore cancellation for a long time, so on timeout the task is cancelled but NOT awaited:
    the probe answers on time and the straggler is reaped in the background."""
    t0 = time.perf_counter()
    res: dict[str, Any] = {"name": name}
    task = asyncio.ensure_future(coro)
    try:
        done, _ = await asyncio.wait({task}, timeout=timeout_s)
        if not done:
            task.cancel()
            task.add_done_callback(lambda f: f.cancelled() or f.exception())
            res.update(ok=False, error=f"timeout after {timeout_s:g}s")
        else:
            out = task.result()
            res.update(out if isinstance(out, dict) else {"ok": bool(out)})
            res.setdefault("ok", True)
    except Exception as exc:  # noqa: BLE001
        res.update(ok=False, error=f"{type(exc).__name__}: {str(exc)[:120]}")
    res["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return res


async def _db(store) -> dict[str, Any]:
    ok = bool(await store.ping())
    if not ok:
        return {"ok": False, "error": "ping failed"}
    # SELECT 1 can succeed while the database file/table is locked or unreadable, so also
    # read a real table.
    from ..storage.sql import tables as t

    async with store.engine.connect() as conn:
        await conn.execute(sa.select(t.tenants.c.id).limit(1))
    return {"ok": True}


def _schema_gaps(sync_conn) -> dict[str, list[str]]:
    from ..storage.sql import tables as t

    insp = sa.inspect(sync_conn)
    have = set(insp.get_table_names())
    gaps: dict[str, list[str]] = {}
    for table in t.metadata.sorted_tables:
        if table.name not in have:
            gaps[table.name] = ["<table missing>"]
            continue
        cols = {c["name"] for c in insp.get_columns(table.name)}
        missing = [c.name for c in table.columns if c.name not in cols]
        if missing:
            gaps[table.name] = missing
    return gaps


CORE_TABLES = frozenset({
    "tenants", "applications", "api_keys", "models", "route_aliases", "provider_configs",
    "model_policies", "guardrail_policies", "prompt_templates", "request_logs", "audit_logs",
    "admin_users"})


async def _migrations(store) -> dict[str, Any]:
    """Core schema gaps are fatal. Feature tables (batch, rag, analytics, ...) are created on
    demand by their modules, so a gap there is a warning, not a reason to leave rotation."""
    async with store.engine.connect() as conn:
        gaps = await conn.run_sync(_schema_gaps)
    core = {k: v for k, v in gaps.items() if k in CORE_TABLES}
    if core:
        return {"ok": False, "error": "schema behind code (run `gateway init-db`)",
                "missing": {k: v[:5] for k, v in list(core.items())[:10]}}
    if gaps:
        return {"ok": True, "degraded": True,
                "detail": "feature tables/columns missing (created on demand or by init-db)",
                "missing": {k: v[:5] for k, v in list(gaps.items())[:10]}}
    return {"ok": True}


async def _kv(kv, settings: Settings) -> dict[str, Any]:
    ok = bool(await kv.ping())
    out: dict[str, Any] = {"ok": ok, "backend": settings.kv_backend}
    status = getattr(kv, "status", None)
    if callable(status):
        st = status()
        out["mode"] = st["mode"]
        if st["degraded"]:
            out["degraded"] = True
            out["detail"] = ("primary KV unreachable; per-process in-memory fallback active "
                             "(rate limits/budgets not shared across replicas)")
            out["last_error"] = st["last_error"]
    if not ok:
        out["error"] = "ping failed"
    return out


async def _replica(store) -> dict[str, Any]:
    engine = store.replica_engine
    from ..storage.sql import tables as t

    async with engine.connect() as conn:
        await conn.execute(sa.select(t.tenants.c.id).limit(1))
    state = store.replica_state
    if state.degraded and state.usable():  # probe succeeded after the retry window: recovered
        state.degraded = False
    out: dict[str, Any] = {"ok": True, "state": state.status()}
    if state.degraded:  # reads are currently being served by the primary
        out.update(degraded=True, detail="recent replica read failed; reads use the primary "
                   f"(retry in <= {state.retry_s:g}s)")
    return out


def _config(settings: Settings) -> dict[str, Any]:
    warnings: list[str] = []
    if settings.ephemeral_storage:
        warnings.append("ephemeral storage: data is lost on cold start")
    if settings.mock_fallback_implicit_in_production:
        warnings.append("production with no provider keys: mock provider answers silently")
    if settings.is_production and settings.kv_backend == "memory":
        warnings.append("production with in-memory KV: rate limits/budgets are per-process")
    if settings.is_production and settings.effective_database_url.startswith("sqlite"):
        warnings.append("production on SQLite: single-writer, no replica/failover story")
    out: dict[str, Any] = {"ok": True, "environment": settings.environment}
    if warnings:
        out["warnings"] = warnings
        out["degraded"] = True
    return out


async def default_provider_probe(http, name: str, url: str, timeout_s: float
                                 ) -> tuple[bool, str]:
    """Reachability only: an unauthenticated GET of the base URL; ANY HTTP response counts as
    reachable. No credentials are sent and no completion is requested."""
    try:
        r = await http.get(url, timeout=timeout_s)
        return True, f"HTTP {r.status_code}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}"


async def _providers(app, settings: Settings, timeout_s: float) -> dict[str, Any]:
    st = app.state
    probe: Callable | None = getattr(st, "ready_probe", None)
    results: dict[str, Any] = {}
    for name, configured in list(st.providers.status()):
        if name == "mock":
            results[name] = {"ok": True, "skipped": "mock provider (no network)"}
            continue
        if not configured:
            results[name] = {"ok": True, "skipped": "not configured"}
            continue
        try:
            url = getattr(st.providers.get(name), "base_url", None)
        except Exception:  # noqa: BLE001
            url = None
        if not url:
            results[name] = {"ok": True, "skipped": "no base_url to probe"}
            continue
        t0 = time.perf_counter()
        if probe is not None:
            ok, detail = await probe(name, url)
        else:
            ok, detail = await default_provider_probe(st.http, name, str(url), timeout_s)
        results[name] = {"ok": ok, "detail": detail,
                         "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
    bad = [n for n, r in results.items() if not r["ok"]]
    out: dict[str, Any] = {"ok": not bad, "providers": results}
    if bad:
        out["error"] = f"unreachable: {bad}"
    return out


async def run_checks(app, *, deep: bool = False) -> dict[str, Any]:
    st = app.state
    settings: Settings = st.settings
    to = settings.ready_check_timeout_s
    names: list[str] = []
    jobs = []

    def add(name: str, coro) -> None:
        names.append(name)
        jobs.append(_timed(name, coro, to))

    async def _cfg() -> dict[str, Any]:
        return _config(settings)

    add("config", _cfg())
    add("db", _db(st.store))
    add("kv", _kv(st.kv, settings))
    if getattr(st.store, "replica_state", None) is not None:
        add("replica", _replica(st.store))
    results = {r["name"]: r for r in await asyncio.gather(*jobs)}
    # migrations only make sense (and only avoid piling on a hung pool) if the DB answered.
    if results["db"]["ok"]:
        results["migrations"] = await _timed("migrations", _migrations(st.store), to)
    else:
        results["migrations"] = {"name": "migrations", "ok": False, "skipped": True,
                                 "error": "skipped: db unavailable", "latency_ms": 0.0}
    if deep:
        results["providers"] = await _timed("providers", _providers(app, settings, to), to + 2)

    failed_critical = [n for n in CRITICAL if not results[n]["ok"]]
    impaired = [n for n, r in results.items()
                if (n not in CRITICAL and not r["ok"]) or r.get("degraded")]
    draining = bool(getattr(st, "draining", False))
    if failed_critical or draining:
        status = "not_ready"
    elif impaired:
        status = "degraded"
    else:
        status = "ok"
    for r in results.values():
        r.pop("name", None)
    return {"status": status, "http_status": 503 if status == "not_ready" else 200,
            "draining": draining, "failed_critical": failed_critical, "impaired": impaired,
            "checks": results}
