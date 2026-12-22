"""SqlStore: implements every repo Protocol in storage/base.py (SQLAlchemy 2 Core, async)."""
from __future__ import annotations

import base64
import math
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ...contracts.admin import (
    ApiKeyRecord,
    AuditEvent,
    LogFilters,
    PromptTemplate,
    RequestLogDetail,
    RequestLogRecord,
    UsageSeriesPoint,
    UsageSummary,
    UsageTotals,
)
from ...contracts.policy import GuardrailPolicy, ModelPolicy
from ...contracts.registry import (
    Application,
    ModelCapabilities,
    ModelConfig,
    RouteAlias,
    Tenant,
    TenantSettings,
)
from ...core.request_ctx import client_request_id_var
from ..kv import KVStore, MemoryKV
from . import tables as t
from .limits_store import SqlLimitsRepo
from .rag_store import SqlRagRepo

TOUCH_THROTTLE_S = 60
MAX_LIMIT = 500


def _limit(limit: int) -> int:
    return max(1, min(int(limit), MAX_LIMIT))


def _enc(ts: datetime, id_: str) -> str:
    raw = f"{ts.astimezone(UTC).isoformat()}|{id_}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _dec(cursor: str) -> tuple[datetime, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        ts, _, id_ = raw.partition("|")
        return datetime.fromisoformat(ts), id_
    except Exception as exc:  # noqa: BLE001
        raise ValueError("invalid cursor") from exc


def _scope(col, tenant_id: str | None) -> list:
    """Tenant filter; tenant_id=None is the unscoped (platform admin only) case."""
    return [] if tenant_id is None else [col == tenant_id]


class _Repo:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def _all(self, stmt) -> list[Any]:
        async with self.engine.connect() as conn:
            return list((await conn.execute(stmt)).mappings().all())

    async def _one(self, stmt) -> Any | None:
        async with self.engine.connect() as conn:
            return (await conn.execute(stmt)).mappings().first()

    async def _exec(self, stmt) -> int:
        async with self.engine.begin() as conn:
            return (await conn.execute(stmt)).rowcount

    async def _page(self, table, where: list, ts_col, id_col, limit: int,
                    cursor: str | None, desc: bool, conv) -> tuple[list, str | None]:
        """Keyset pagination over (ts_col, id_col)."""
        limit = _limit(limit)
        conds = list(where)
        if cursor:
            c_ts, c_id = _dec(cursor)
            op = (lambda a, b: a < b) if desc else (lambda a, b: a > b)
            conds.append(sa.or_(op(ts_col, c_ts),
                                sa.and_(ts_col == c_ts, op(id_col, c_id))))
        order = (ts_col.desc(), id_col.desc()) if desc else (ts_col.asc(), id_col.asc())
        stmt = sa.select(table).where(*conds).order_by(*order).limit(limit + 1)
        rows = await self._all(stmt)
        next_cursor = None
        if len(rows) > limit:
            rows = rows[:limit]
            last = rows[-1]
            next_cursor = _enc(last[ts_col.key], last[id_col.key])
        return [conv(r) for r in rows], next_cursor


# --------------------------------------------------------------------------- tenants
def _tenant(r) -> Tenant:
    return Tenant(id=r["id"], name=r["name"], status=r["status"],
                  settings=TenantSettings(**(r["settings"] or {})), created_at=r["created_at"])


class SqlTenantRepo(_Repo):
    async def create(self, tenant: Tenant) -> Tenant:
        await self._exec(sa.insert(t.tenants).values(
            id=tenant.id, name=tenant.name, status=tenant.status,
            settings=tenant.settings.model_dump(), created_at=tenant.created_at))
        return tenant

    async def get(self, tenant_id: str) -> Tenant | None:
        r = await self._one(sa.select(t.tenants).where(t.tenants.c.id == tenant_id))
        return _tenant(r) if r else None

    async def list(self, limit: int = 50, cursor: str | None = None):
        return await self._page(t.tenants, [], t.tenants.c.created_at, t.tenants.c.id,
                                limit, cursor, False, _tenant)

    async def update(self, tenant_id: str, **fields) -> Tenant | None:
        values: dict[str, Any] = {}
        if "name" in fields:
            values["name"] = fields["name"]
        if "status" in fields:
            values["status"] = fields["status"]
        if "settings" in fields:
            s = fields["settings"]
            values["settings"] = s.model_dump() if hasattr(s, "model_dump") else dict(s)
        if values:
            await self._exec(sa.update(t.tenants).where(t.tenants.c.id == tenant_id)
                             .values(**values))
        return await self.get(tenant_id)


# --------------------------------------------------------------------------- applications
def _app(r) -> Application:
    return Application(id=r["id"], tenant_id=r["tenant_id"], name=r["name"],
                       allowed_models=r["allowed_models"] or [], status=r["status"],
                       locked_models=bool(r["locked_models"]), created_at=r["created_at"])


class SqlApplicationRepo(_Repo):
    async def create(self, app: Application) -> Application:
        await self._exec(sa.insert(t.applications).values(**app.model_dump()))
        return app

    async def get(self, application_id: str, tenant_id: str | None) -> Application | None:
        c = t.applications.c
        r = await self._one(sa.select(t.applications).where(
            c.id == application_id, *_scope(c.tenant_id, tenant_id)))
        return _app(r) if r else None

    async def list(self, tenant_id: str, limit: int = 50, cursor: str | None = None):
        c = t.applications.c
        return await self._page(t.applications, [c.tenant_id == tenant_id], c.created_at,
                                c.id, limit, cursor, False, _app)

    async def update(self, application_id: str, tenant_id: str | None, **fields
                     ) -> Application | None:
        allowed = ("name", "allowed_models", "status", "locked_models")
        values = {k: v for k, v in fields.items() if k in allowed}
        c = t.applications.c
        if values:
            await self._exec(sa.update(t.applications)
                             .where(c.id == application_id, *_scope(c.tenant_id, tenant_id))
                             .values(**values))
        return await self.get(application_id, tenant_id)


# --------------------------------------------------------------------------- api keys
def _key(r) -> ApiKeyRecord:
    return ApiKeyRecord(**{k: r[k] for k in (
        "id", "name", "tenant_id", "application_id", "key_prefix", "status", "created_at",
        "expires_at", "revoked_at", "last_used_at", "key_hash", "created_by")},
        roles=list(r["roles"] or []))


class SqlApiKeyRepo(_Repo):
    def __init__(self, engine: AsyncEngine, kv: KVStore) -> None:
        super().__init__(engine)
        self.kv = kv

    async def create(self, record: ApiKeyRecord) -> ApiKeyRecord:
        await self._exec(sa.insert(t.api_keys).values(**record.model_dump()))
        return record

    async def get_by_hash(self, key_hash: str) -> ApiKeyRecord | None:
        r = await self._one(sa.select(t.api_keys).where(t.api_keys.c.key_hash == key_hash))
        return _key(r) if r else None

    async def get(self, key_id: str, tenant_id: str | None) -> ApiKeyRecord | None:
        c = t.api_keys.c
        r = await self._one(sa.select(t.api_keys).where(
            c.id == key_id, *_scope(c.tenant_id, tenant_id)))
        return _key(r) if r else None

    async def list(self, tenant_id: str | None, limit: int = 50, cursor: str | None = None,
                   status: str | None = None):
        c = t.api_keys.c
        where = []
        if tenant_id is not None:
            where.append(c.tenant_id == tenant_id)
        if status:
            where.append(c.status == status)
        return await self._page(t.api_keys, where, c.created_at, c.id, limit, cursor,
                                True, _key)

    async def update_status(self, key_id: str, tenant_id: str | None, status: str,
                            revoked_at: datetime | None = None) -> ApiKeyRecord | None:
        c = t.api_keys.c
        values: dict[str, Any] = {"status": status}
        if revoked_at is not None:
            values["revoked_at"] = revoked_at
        await self._exec(sa.update(t.api_keys)
                         .where(c.id == key_id, *_scope(c.tenant_id, tenant_id))
                         .values(**values))
        return await self.get(key_id, tenant_id)

    async def set_hash(self, key_id: str, tenant_id: str | None, key_hash: str,
                       key_prefix: str) -> None:
        """Re-bind a key's hash (used by seed when the pepper changed)."""
        c = t.api_keys.c
        await self._exec(sa.update(t.api_keys)
                         .where(c.id == key_id, *_scope(c.tenant_id, tenant_id))
                         .values(key_hash=key_hash, key_prefix=key_prefix))

    async def touch(self, key_id: str, now: datetime) -> None:
        if not await self.kv.set_nx(f"apikey:touch:{key_id}", "1", TOUCH_THROTTLE_S):
            return
        await self._exec(sa.update(t.api_keys).where(t.api_keys.c.id == key_id)
                         .values(last_used_at=now))


# --------------------------------------------------------------------------- models/routes
def _model(r) -> ModelConfig:
    return ModelConfig(
        alias=r["alias"], provider=r["provider"], model_id=r["model_id"],
        context_window=r["context_window"], max_output_tokens=r["max_output_tokens"],
        capabilities=ModelCapabilities(**(r["capabilities"] or {})), enabled=r["enabled"],
        input_cost_per_1k=r["input_cost_per_1k"], output_cost_per_1k=r["output_cost_per_1k"],
        fallbacks=list(r["fallbacks"] or []), tags=list(r["tags"] or []),
        description=r["description"])


class SqlModelRepo(_Repo):
    async def list(self) -> list[ModelConfig]:
        return [_model(r) for r in await self._all(
            sa.select(t.models).order_by(t.models.c.alias))]

    async def get(self, alias: str) -> ModelConfig | None:
        r = await self._one(sa.select(t.models).where(t.models.c.alias == alias))
        return _model(r) if r else None

    async def upsert(self, model: ModelConfig) -> ModelConfig:
        values = model.model_dump()
        async with self.engine.begin() as conn:
            res = await conn.execute(sa.update(t.models)
                                     .where(t.models.c.alias == model.alias).values(**values))
            if res.rowcount == 0:
                await conn.execute(sa.insert(t.models).values(**values))
        return model

    async def delete(self, alias: str) -> bool:
        return (await self._exec(sa.delete(t.models).where(t.models.c.alias == alias))) > 0


def _route(r) -> RouteAlias:
    opts = r["options"] or {}
    return RouteAlias(alias=r["alias"], targets=list(r["targets"] or []),
                      strategy=r["strategy"], description=r["description"],
                      weights=opts.get("weights"), canary_percent=opts.get("canary_percent"))


def _route_values(route: RouteAlias) -> dict:
    return {"alias": route.alias, "targets": route.targets, "strategy": route.strategy,
            "description": route.description,
            "options": {"weights": route.weights, "canary_percent": route.canary_percent}}


class SqlRouteRepo(_Repo):
    async def list(self) -> list[RouteAlias]:
        return [_route(r) for r in await self._all(
            sa.select(t.route_aliases).order_by(t.route_aliases.c.alias))]

    async def get(self, alias: str) -> RouteAlias | None:
        r = await self._one(sa.select(t.route_aliases).where(t.route_aliases.c.alias == alias))
        return _route(r) if r else None

    async def upsert(self, route: RouteAlias) -> RouteAlias:
        values = _route_values(route)
        async with self.engine.begin() as conn:
            res = await conn.execute(sa.update(t.route_aliases)
                                     .where(t.route_aliases.c.alias == route.alias)
                                     .values(**values))
            if res.rowcount == 0:
                await conn.execute(sa.insert(t.route_aliases).values(**values))
        return route

    async def delete(self, alias: str) -> bool:
        return (await self._exec(
            sa.delete(t.route_aliases).where(t.route_aliases.c.alias == alias))) > 0


# --------------------------------------------------------------------------- policies
_POLICY_FIELDS = ("id", "tenant_id", "application_id", "model_alias", "allowed", "max_tokens",
                  "daily_token_budget", "daily_cost_budget_usd", "rpm_limit", "locked")


def _policy(r) -> ModelPolicy:
    return ModelPolicy(**{k: r[k] for k in _POLICY_FIELDS})


class SqlPolicyRepo(_Repo):
    async def create(self, policy: ModelPolicy) -> ModelPolicy:
        await self._exec(sa.insert(t.model_policies).values(
            **policy.model_dump(), created_at=datetime.now(UTC)))
        return policy

    async def get(self, policy_id: str, tenant_id: str | None) -> ModelPolicy | None:
        c = t.model_policies.c
        r = await self._one(sa.select(t.model_policies).where(
            c.id == policy_id, *_scope(c.tenant_id, tenant_id)))
        return _policy(r) if r else None

    async def list(self, tenant_id: str | None, limit: int = 50, cursor: str | None = None):
        c = t.model_policies.c
        where = [] if tenant_id is None else [c.tenant_id == tenant_id]
        return await self._page(t.model_policies, where, c.created_at, c.id, limit, cursor,
                                False, _policy)

    async def update(self, policy: ModelPolicy) -> ModelPolicy | None:
        c = t.model_policies.c
        values = policy.model_dump(exclude={"id", "tenant_id"})
        n = await self._exec(sa.update(t.model_policies)
                             .where(c.id == policy.id, c.tenant_id == policy.tenant_id)
                             .values(**values))
        return policy if n else None

    async def delete(self, policy_id: str, tenant_id: str | None) -> bool:
        c = t.model_policies.c
        return (await self._exec(sa.delete(t.model_policies).where(
            c.id == policy_id, *_scope(c.tenant_id, tenant_id)))) > 0

    async def find(self, tenant_id: str, application_id: str | None, alias: str
                   ) -> list[ModelPolicy]:
        c = t.model_policies.c
        app_cond = c.application_id.is_(None)
        if application_id is not None:
            app_cond = sa.or_(app_cond, c.application_id == application_id)
        rows = await self._all(sa.select(t.model_policies).where(
            c.tenant_id == tenant_id, app_cond, c.model_alias.in_(["*", alias]))
            .order_by(c.created_at, c.id))
        base = [_policy(r) for r in rows]
        from .config_store import overlay_policies  # G4: lazy staged/scheduled activation
        return await overlay_policies(self.engine, tenant_id, application_id, alias, base)


class SqlGuardrailRepo(_Repo):
    async def get(self, tenant_id: str) -> GuardrailPolicy | None:
        r = await self._one(sa.select(t.guardrail_policies).where(
            t.guardrail_policies.c.tenant_id == tenant_id))
        return GuardrailPolicy(**r["data"]) if r else None

    async def put(self, policy: GuardrailPolicy) -> GuardrailPolicy:
        data = policy.model_dump()
        c = t.guardrail_policies.c
        async with self.engine.begin() as conn:
            res = await conn.execute(sa.update(t.guardrail_policies)
                                     .where(c.tenant_id == policy.tenant_id).values(data=data))
            if res.rowcount == 0:
                await conn.execute(sa.insert(t.guardrail_policies)
                                   .values(tenant_id=policy.tenant_id, data=data))
        return policy


# --------------------------------------------------------------------------- templates
def _template(r) -> PromptTemplate:
    return PromptTemplate(id=r["id"], tenant_id=r["tenant_id"], name=r["name"],
                          version=r["version"], template=r["template"],
                          variables=list(r["variables"] or []), created_at=r["created_at"])


class SqlTemplateRepo(_Repo):
    async def create(self, template: PromptTemplate) -> PromptTemplate:
        await self._exec(sa.insert(t.prompt_templates).values(**template.model_dump()))
        return template

    async def get(self, tenant_id: str, name: str, version: int | None = None
                  ) -> PromptTemplate | None:
        c = t.prompt_templates.c
        stmt = sa.select(t.prompt_templates).where(c.tenant_id == tenant_id, c.name == name)
        if version is not None:
            stmt = stmt.where(c.version == version)
        r = await self._one(stmt.order_by(c.version.desc()).limit(1))
        return _template(r) if r else None

    async def list(self, tenant_id: str, limit: int = 50, cursor: str | None = None):
        c = t.prompt_templates.c
        return await self._page(t.prompt_templates, [c.tenant_id == tenant_id], c.created_at,
                                c.id, limit, cursor, True, _template)


# --------------------------------------------------------------------------- request logs
_LOG_SCALARS = ("request_id", "client_request_id", "created_at", "tenant_id",
                "application_id", "api_key_id", "user_id", "model_alias", "provider",
                "provider_model", "status", "http_status",
                "error_code", "input_tokens", "output_tokens", "cost_usd", "latency_ms",
                "cache_hit", "fallback_used", "stream", "attempts", "spans", "pii_counts",
                "guardrail_flags", "prompt_preview", "response_preview")


def _log(r) -> RequestLogDetail:
    return RequestLogDetail(**{k: r[k] for k in _LOG_SCALARS})


def _p95(values: list[int]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return float(s[max(0, math.ceil(0.95 * len(s)) - 1)])


class SqlRequestLogRepo(_Repo):
    async def insert(self, record: RequestLogRecord) -> None:
        if record.client_request_id is None:
            record = record.model_copy(update={"client_request_id": client_request_id_var.get()})
        d = record.model_dump(mode="json")
        d["created_at"] = record.created_at
        from ...governance.logcrypto import seal_log_row  # UC60 optional at-rest encryption

        await seal_log_row(self.engine, d)
        try:
            await self._exec(sa.insert(t.request_logs).values(**d))
        finally:
            # OTLP trace export (no-op unless OTEL_EXPORTER_OTLP_ENDPOINT is set): bounded
            # to 1.5s and never raises; serverless has no background tasks to defer to.
            from ...core.tracing import export_request_trace

            await export_request_trace(record)

    async def list(self, tenant_id: str | None, filters: LogFilters, limit: int = 50,
                   cursor: str | None = None):
        c = t.request_logs.c
        where = []
        if tenant_id is not None:
            where.append(c.tenant_id == tenant_id)
        if filters.model:
            where.append(c.model_alias == filters.model)
        if filters.provider:
            where.append(c.provider == filters.provider)
        if filters.status:
            where.append(c.status == filters.status)
        if filters.from_:
            where.append(c.created_at >= filters.from_)
        if filters.to:
            where.append(c.created_at <= filters.to)
        return await self._page(t.request_logs, where, c.created_at, c.request_id, limit,
                                cursor, True, _log)

    async def get(self, request_id: str, tenant_id: str | None) -> RequestLogDetail | None:
        c = t.request_logs.c
        r = await self._one(sa.select(t.request_logs).where(
            c.request_id == request_id, *_scope(c.tenant_id, tenant_id)))
        return _log(r) if r else None

    async def usage_summary(self, tenant_id: str | None, start: datetime, end: datetime,
                            group_by: str, api_key_id: str | None = None,
                            application_id: str | None = None) -> UsageSummary:
        if group_by not in ("day", "model", "application", "provider", "api_key"):
            raise ValueError(f"invalid group_by: {group_by}")
        c = t.request_logs.c
        where = [c.created_at >= start, c.created_at <= end]
        if tenant_id is not None:
            where.append(c.tenant_id == tenant_id)
        if api_key_id:
            where.append(c.api_key_id == api_key_id)
        if application_id:
            where.append(c.application_id == application_id)
        rows = await self._all(sa.select(
            c.created_at, c.model_alias, c.application_id, c.provider, c.api_key_id, c.status,
            c.input_tokens, c.output_tokens, c.cost_usd, c.latency_ms, c.cache_hit,
        ).where(*where))

        def key_of(r) -> str:
            if group_by == "day":
                return r["created_at"].date().isoformat()
            col = {"model": "model_alias", "application": "application_id",
                   "provider": "provider", "api_key": "api_key_id"}[group_by]
            return r[col] or "none"

        groups: dict[str, list] = defaultdict(list)
        for r in rows:
            groups[key_of(r)].append(r)

        def agg(rs: list) -> dict[str, Any]:
            lat = [r["latency_ms"] for r in rs]
            return {
                "requests": len(rs),
                "input_tokens": sum(r["input_tokens"] for r in rs),
                "output_tokens": sum(r["output_tokens"] for r in rs),
                "cost_usd": round(sum(r["cost_usd"] for r in rs), 6),
                "errors": sum(1 for r in rs if r["status"] == "error"),
                "avg_latency_ms": round(sum(lat) / len(lat), 2) if lat else 0.0,
                "_lat": lat,
            }

        series = []
        for k in sorted(groups):
            a = agg(groups[k])
            a.pop("_lat")
            series.append(UsageSeriesPoint(key=k, **a))
        tot = agg(rows)
        totals = UsageTotals(
            requests=tot["requests"], errors=tot["errors"],
            blocked=sum(1 for r in rows if r["status"] == "blocked"),
            input_tokens=tot["input_tokens"], output_tokens=tot["output_tokens"],
            cost_usd=tot["cost_usd"], cache_hits=sum(1 for r in rows if r["cache_hit"]),
            avg_latency_ms=tot["avg_latency_ms"], p95_latency_ms=_p95(tot["_lat"]))
        return UsageSummary(**{"from": start}, to=end, group_by=group_by,
                            totals=totals, series=series)


# --------------------------------------------------------------------------- audit
def _audit(r) -> AuditEvent:
    return AuditEvent(**{k: r[k] for k in (
        "id", "ts", "actor", "tenant_id", "action", "resource", "decision", "reason",
        "request_id")})


class SqlAuditRepo(_Repo):
    async def insert(self, event: AuditEvent) -> None:
        await self._exec(sa.insert(t.audit_logs).values(**event.model_dump()))

    async def list(self, tenant_id: str | None, start: datetime | None = None,
                   end: datetime | None = None, decision: str | None = None, limit: int = 50,
                   cursor: str | None = None):
        c = t.audit_logs.c
        where = []
        if tenant_id is not None:
            where.append(c.tenant_id == tenant_id)
        if start:
            where.append(c.ts >= start)
        if end:
            where.append(c.ts <= end)
        if decision:
            where.append(c.decision == decision)
        return await self._page(t.audit_logs, where, c.ts, c.id, limit, cursor, True, _audit)


# --------------------------------------------------------------------------- admin users
class SqlAdminUserRepo(_Repo):
    """Platform-admin bootstrap credentials (extension; not part of the C6 Store protocol)."""

    async def get_hash(self, username: str) -> str | None:
        r = await self._one(sa.select(t.admin_users.c.password_hash)
                            .where(t.admin_users.c.username == username))
        return r["password_hash"] if r else None

    async def put(self, username: str, password_hash: str) -> None:
        c = t.admin_users.c
        async with self.engine.begin() as conn:
            res = await conn.execute(sa.update(t.admin_users).where(c.username == username)
                                     .values(password_hash=password_hash))
            if res.rowcount == 0:
                await conn.execute(sa.insert(t.admin_users).values(
                    username=username, password_hash=password_hash,
                    created_at=datetime.now(UTC)))


# Columns added after the first release. create_all never alters existing tables, so
# these are added idempotently (also available via `python -m gateway.cli init-db`).
_ADDED_COLUMNS = (
    ("applications", "locked_models", "BOOLEAN NOT NULL DEFAULT {false}"),
    ("model_policies", "locked", "BOOLEAN NOT NULL DEFAULT {false}"),
    ("request_logs", "client_request_id", "VARCHAR(128)"),
    ("route_aliases", "options", "JSON"),
)


def _add_missing_columns(sync_conn) -> None:
    insp = sa.inspect(sync_conn)
    false = "0" if sync_conn.dialect.name == "sqlite" else "FALSE"
    for table, column, ddl in _ADDED_COLUMNS:
        if column not in {c["name"] for c in insp.get_columns(table)}:
            sync_conn.execute(sa.text(
                f"ALTER TABLE {table} ADD COLUMN {column} {ddl.format(false=false)}"))
    sync_conn.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_request_logs_client_request_id "
        "ON request_logs (client_request_id)"))


class SqlStore:
    def __init__(self, engine: AsyncEngine, kv: KVStore | None = None) -> None:
        self.engine = engine
        self.kv: KVStore = kv or MemoryKV()
        self.tenants = SqlTenantRepo(engine)
        self.applications = SqlApplicationRepo(engine)
        self.api_keys = SqlApiKeyRepo(engine, self.kv)
        self.models = SqlModelRepo(engine)
        self.routes = SqlRouteRepo(engine)
        self.policies = SqlPolicyRepo(engine)
        self.guardrails = SqlGuardrailRepo(engine)
        self.templates = SqlTemplateRepo(engine)
        self.logs = SqlRequestLogRepo(engine)
        self.audit = SqlAuditRepo(engine)
        self.admin_users = SqlAdminUserRepo(engine)
        self.limits = SqlLimitsRepo(engine)
        self.rag = SqlRagRepo(engine)
        from .tools_store import ToolsRepo  # also registers the tool tables on t.metadata
        self.tools = ToolsRepo(engine)
        from .evals_store import SqlEvalsRepo  # registers the F6 eval tables on t.metadata
        self.evals = SqlEvalsRepo(engine)
        from .analytics_store import SqlAnalyticsRepo  # G5 analytics tables
        self.analytics = SqlAnalyticsRepo(engine)
        from .byok_store import SqlByokRepo  # registers tenant_provider_keys on t.metadata
        self.byok = SqlByokRepo(engine)
        from .config_store import SqlConfigRepo  # G4 config versions/drafts tables
        self.config = SqlConfigRepo(engine)

    async def init(self, create_schema: bool = True) -> None:
        if create_schema:
            async with self.engine.begin() as conn:
                await conn.run_sync(t.metadata.create_all)
                await conn.run_sync(_add_missing_columns)

    async def ping(self) -> bool:
        try:
            async with self.engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1"))
            return True
        except Exception:  # noqa: BLE001
            return False

    async def dispose(self) -> None:
        replica = getattr(self, "replica_engine", None)
        if replica is not None:
            await replica.dispose()
        await self.engine.dispose()
