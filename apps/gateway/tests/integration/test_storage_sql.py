from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from gateway.contracts.admin import (
    ApiKeyRecord,
    AuditEvent,
    LogFilters,
    PromptTemplate,
    RequestLogDetail,
)
from gateway.contracts.policy import GuardrailPolicy, ModelPolicy
from gateway.contracts.registry import Application, ModelConfig, RouteAlias, Tenant
from gateway.storage.kv import MemoryKV
from gateway.storage.sql.db import make_engine
from gateway.storage.sql.store import SqlStore

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)


@pytest_asyncio.fixture
async def store():
    s = SqlStore(make_engine("sqlite+aiosqlite:///:memory:"), MemoryKV())
    await s.init()
    yield s
    await s.dispose()


def mk_key(id_, tenant, h=None, **kw) -> ApiKeyRecord:
    return ApiKeyRecord(id=id_, name=id_, tenant_id=tenant, application_id="app1",
                        key_prefix="sk-gw-abcdef", roles=["app"], created_at=NOW,
                        key_hash=h or f"hash-{id_}", **kw)


def mk_log(rid, tenant="a", *, ts=NOW, model="m1", provider="mock", status="success",
           app="app1", key="k1", lat=100, inp=10, out=5, cost=0.01, cache=False, **kw):
    return RequestLogDetail(
        request_id=rid, created_at=ts, tenant_id=tenant, application_id=app, api_key_id=key,
        model_alias=model, provider=provider, status=status,
        http_status=200 if status == "success" else 500, input_tokens=inp, output_tokens=out,
        cost_usd=cost, latency_ms=lat, cache_hit=cache, **kw)


async def test_ping_and_init_idempotent(store):
    assert await store.ping()
    await store.init()


async def test_tenant_crud_and_pagination(store):
    for i in range(5):
        await store.tenants.create(Tenant(id=f"t{i}", name=f"T{i}",
                                          created_at=NOW + timedelta(seconds=i)))
    assert (await store.tenants.get("t1")).name == "T1"
    assert await store.tenants.get("nope") is None
    page1, cur = await store.tenants.list(limit=2)
    page2, cur2 = await store.tenants.list(limit=2, cursor=cur)
    page3, cur3 = await store.tenants.list(limit=2, cursor=cur2)
    assert [t.id for t in page1 + page2 + page3] == ["t0", "t1", "t2", "t3", "t4"]
    assert cur3 is None and cur is not None
    upd = await store.tenants.update("t1", name="Renamed", status="suspended",
                                     settings={"allow_external_providers": False})
    assert upd.name == "Renamed" and upd.status == "suspended"
    assert upd.settings.allow_external_providers is False
    assert upd.created_at.tzinfo is not None
    assert await store.tenants.update("ghost", name="x") is None


async def test_application_crud_and_isolation(store):
    a = Application(id="app-a", tenant_id="a", name="A", created_at=NOW)
    await store.applications.create(a)
    assert (await store.applications.get("app-a", "a")).name == "A"
    assert await store.applications.get("app-a", "b") is None
    assert await store.applications.update("app-a", "b", name="hax") is None
    assert (await store.applications.get("app-a", "a")).name == "A"
    up = await store.applications.update("app-a", "a", allowed_models=["fast"], name="A2")
    assert up.allowed_models == ["fast"] and up.name == "A2"
    items, _ = await store.applications.list("b")
    assert items == []
    items, _ = await store.applications.list("a")
    assert [i.id for i in items] == ["app-a"]


async def test_api_keys_crud_isolation_touch(store):
    await store.api_keys.create(mk_key("k1", "a"))
    await store.api_keys.create(mk_key("k2", "b"))
    assert (await store.api_keys.get_by_hash("hash-k1")).id == "k1"
    assert await store.api_keys.get_by_hash("zzz") is None
    assert await store.api_keys.get("k1", "b") is None  # cross-tenant
    assert (await store.api_keys.get("k1", "a")).key_hash == "hash-k1"
    items, _ = await store.api_keys.list("a")
    assert [k.id for k in items] == ["k1"]
    allk, _ = await store.api_keys.list(None)
    assert {k.id for k in allk} == {"k1", "k2"}
    # cross-tenant revoke is a no-op
    assert await store.api_keys.update_status("k1", "b", "revoked", NOW) is None
    assert (await store.api_keys.get("k1", "a")).status == "active"
    r = await store.api_keys.update_status("k1", "a", "revoked", NOW)
    assert r.status == "revoked" and r.revoked_at == NOW
    rev, _ = await store.api_keys.list("a", status="revoked")
    assert len(rev) == 1
    act, _ = await store.api_keys.list("a", status="active")
    assert act == []
    # touch throttle
    await store.api_keys.touch("k2", NOW)
    assert (await store.api_keys.get("k2", "b")).last_used_at == NOW
    await store.api_keys.touch("k2", NOW + timedelta(seconds=5))
    assert (await store.api_keys.get("k2", "b")).last_used_at == NOW  # throttled


async def test_api_key_unique_hash(store):
    await store.api_keys.create(mk_key("k1", "a", h="same"))
    with pytest.raises(Exception):  # noqa: B017
        await store.api_keys.create(mk_key("k2", "a", h="same"))


async def test_api_key_pagination(store):
    for i in range(5):
        k = mk_key(f"k{i}", "a")
        k.created_at = NOW + timedelta(seconds=i)
        await store.api_keys.create(k)
    p1, c = await store.api_keys.list("a", limit=3)
    p2, c2 = await store.api_keys.list("a", limit=3, cursor=c)
    assert len(p1) == 3 and len(p2) == 2 and c2 is None
    assert len({k.id for k in p1 + p2}) == 5


async def test_models_and_routes_crud(store):
    m = ModelConfig(alias="m", provider="mock", model_id="mock-echo", context_window=1000,
                    fallbacks=["x"], tags=["private"])
    await store.models.upsert(m)
    m2 = m.model_copy(update={"enabled": False, "context_window": 2000})
    await store.models.upsert(m2)
    got = await store.models.get("m")
    assert got.context_window == 2000 and got.enabled is False and got.fallbacks == ["x"]
    assert len(await store.models.list()) == 1
    assert await store.models.delete("m") is True
    assert await store.models.delete("m") is False

    r = RouteAlias(alias="fast", targets=["a", "b"])
    await store.routes.upsert(r)
    await store.routes.upsert(RouteAlias(alias="fast", targets=["c"], strategy="cheapest"))
    got = await store.routes.get("fast")
    assert got.targets == ["c"] and got.strategy == "cheapest"
    assert len(await store.routes.list()) == 1
    assert await store.routes.delete("fast") and not await store.routes.delete("fast")


async def test_policies_crud_find_isolation(store):
    P = ModelPolicy
    await store.policies.create(P(id="p1", tenant_id="a", model_alias="*"))
    await store.policies.create(P(id="p2", tenant_id="a", application_id="app1",
                                  model_alias="fast", allowed=False))
    await store.policies.create(P(id="p3", tenant_id="a", application_id="app2",
                                  model_alias="fast"))
    await store.policies.create(P(id="p4", tenant_id="a", model_alias="other"))
    await store.policies.create(P(id="pb", tenant_id="b", model_alias="*"))
    found = await store.policies.find("a", "app1", "fast")
    assert {p.id for p in found} == {"p1", "p2"}
    found = await store.policies.find("a", None, "fast")
    assert {p.id for p in found} == {"p1"}
    assert {p.id for p in await store.policies.find("b", "app1", "fast")} == {"pb"}
    # isolation
    assert await store.policies.get("p1", "b") is None
    assert not await store.policies.delete("p1", "b")
    assert await store.policies.update(P(id="p1", tenant_id="b", rpm_limit=1)) is None
    assert (await store.policies.get("p1", "a")).rpm_limit is None
    up = await store.policies.update(P(id="p1", tenant_id="a", rpm_limit=5, max_tokens=10))
    assert up.rpm_limit == 5
    assert (await store.policies.get("p1", "a")).max_tokens == 10
    items, _ = await store.policies.list("b")
    assert [p.id for p in items] == ["pb"]
    allp, _ = await store.policies.list(None)
    assert len(allp) == 5
    assert await store.policies.delete("p1", "a")


async def test_guardrails_put_get_isolation(store):
    assert await store.guardrails.get("a") is None
    await store.guardrails.put(GuardrailPolicy(tenant_id="a", pii_mode="block",
                                               blocked_terms=["x"]))
    await store.guardrails.put(GuardrailPolicy(tenant_id="a", pii_mode="redact_restore"))
    g = await store.guardrails.get("a")
    assert g.pii_mode == "redact_restore" and g.blocked_terms == []
    assert await store.guardrails.get("b") is None


async def test_templates_versions_and_isolation(store):
    def T(id_, tenant, name, v):
        return PromptTemplate(id=id_, tenant_id=tenant, name=name, version=v,
                              template=f"hi {{{{x}}}} v{v}", variables=["x"],
                              created_at=NOW + timedelta(seconds=v))
    await store.templates.create(T("t1", "a", "greet", 1))
    await store.templates.create(T("t2", "a", "greet", 2))
    await store.templates.create(T("t3", "b", "greet", 1))
    assert (await store.templates.get("a", "greet")).version == 2
    assert (await store.templates.get("a", "greet", 1)).template.endswith("v1")
    assert await store.templates.get("a", "greet", 3) is None
    assert (await store.templates.get("b", "greet")).id == "t3"
    assert await store.templates.get("c", "greet") is None
    items, _ = await store.templates.list("a")
    assert {i.id for i in items} == {"t1", "t2"}
    with pytest.raises(Exception):  # noqa: B017
        await store.templates.create(T("t9", "a", "greet", 1))


async def test_logs_isolation_filters_pagination(store):
    for i in range(5):
        await store.logs.insert(mk_log(f"ra{i}", "a", ts=NOW + timedelta(minutes=i),
                                       model="m1" if i % 2 else "m2"))
    await store.logs.insert(mk_log("rb0", "b", model="m1", status="error", provider="openai"))
    # isolation
    assert await store.logs.get("rb0", "a") is None
    assert (await store.logs.get("rb0", "b")).request_id == "rb0"
    assert await store.logs.get("ra0", "b") is None
    items, _ = await store.logs.list("a", LogFilters(), limit=50)
    assert all(i.tenant_id == "a" for i in items) and len(items) == 5
    # newest first + pagination
    p1, c = await store.logs.list("a", LogFilters(), limit=2)
    p2, c2 = await store.logs.list("a", LogFilters(), limit=2, cursor=c)
    p3, c3 = await store.logs.list("a", LogFilters(), limit=2, cursor=c2)
    assert [x.request_id for x in p1 + p2 + p3] == ["ra4", "ra3", "ra2", "ra1", "ra0"]
    assert c3 is None
    # filters
    f, _ = await store.logs.list("a", LogFilters(model="m1"))
    assert {x.request_id for x in f} == {"ra1", "ra3"}
    f, _ = await store.logs.list(None, LogFilters(status="error"))
    assert [x.request_id for x in f] == ["rb0"]
    f, _ = await store.logs.list(None, LogFilters(provider="openai"))
    assert len(f) == 1
    f, _ = await store.logs.list("a", LogFilters(**{"from": NOW + timedelta(minutes=2),
                                                    "to": NOW + timedelta(minutes=3)}))
    assert {x.request_id for x in f} == {"ra2", "ra3"}
    allr, _ = await store.logs.list(None, LogFilters())
    assert len(allr) == 6


async def test_log_detail_roundtrip(store):
    rec = mk_log("rx", attempts=[{"provider": "mock", "model_id": "mock-echo", "alias": "m1",
                                  "status": "ok", "latency_ms": 3}],
                 spans=[{"name": "pii", "start_ms": 0.5, "duration_ms": 1.2, "attrs": {"n": 2}}],
                 pii_counts={"EMAIL": 2}, guardrail_flags=["injection"],
                 prompt_preview="hello [EMAIL_1]", response_preview="ok")
    await store.logs.insert(rec)
    got = await store.logs.get("rx", "a")
    assert got == rec


async def _seed_usage(store):
    rows = [
        mk_log("u1", "a", ts=NOW, model="m1", provider="mock", app="app1", key="k1",
               lat=100, inp=10, out=5, cost=0.01),
        mk_log("u2", "a", ts=NOW + timedelta(hours=1), model="m1", provider="mock", app="app1",
               key="k1", lat=200, inp=20, out=10, cost=0.02, cache=True),
        mk_log("u3", "a", ts=NOW + timedelta(days=1), model="m2", provider="openai", app="app2",
               key="k2", lat=300, inp=30, out=15, cost=0.03, status="error"),
        mk_log("u4", "a", ts=NOW + timedelta(days=1), model="m2", provider=None, app=None,
               key=None, lat=400, inp=0, out=0, cost=0.0, status="blocked"),
        mk_log("ub", "b", ts=NOW, model="m1", lat=999, inp=999),
    ]
    for r in rows:
        await store.logs.insert(r)


START, END = NOW - timedelta(hours=1), NOW + timedelta(days=2)


async def test_usage_totals_and_p95(store):
    await _seed_usage(store)
    s = await store.logs.usage_summary("a", START, END, "model")
    t = s.totals
    assert (t.requests, t.errors, t.blocked, t.cache_hits) == (4, 1, 1, 1)
    assert (t.input_tokens, t.output_tokens) == (60, 30)
    assert t.cost_usd == pytest.approx(0.06)
    assert t.avg_latency_ms == 250.0 and t.p95_latency_ms == 400.0
    assert s.group_by == "model"


@pytest.mark.parametrize("group_by,expected", [
    ("day", {"2026-03-10": 2, "2026-03-11": 2}),
    ("model", {"m1": 2, "m2": 2}),
    ("application", {"app1": 2, "app2": 1, "none": 1}),
    ("provider", {"mock": 2, "openai": 1, "none": 1}),
    ("api_key", {"k1": 2, "k2": 1, "none": 1}),
])
async def test_usage_group_by(store, group_by, expected):
    await _seed_usage(store)
    s = await store.logs.usage_summary("a", START, END, group_by)
    assert {p.key: p.requests for p in s.series} == expected
    assert sum(p.requests for p in s.series) == s.totals.requests == 4


async def test_usage_series_values_and_filters(store):
    await _seed_usage(store)
    s = await store.logs.usage_summary("a", START, END, "model")
    m1 = next(p for p in s.series if p.key == "m1")
    assert (m1.input_tokens, m1.output_tokens, m1.errors) == (30, 15, 0)
    assert m1.avg_latency_ms == 150.0 and m1.cost_usd == pytest.approx(0.03)
    m2 = next(p for p in s.series if p.key == "m2")
    assert m2.errors == 1
    s = await store.logs.usage_summary("a", START, END, "day", api_key_id="k1")
    assert s.totals.requests == 2
    s = await store.logs.usage_summary("a", START, END, "day", application_id="app2")
    assert s.totals.requests == 1
    # platform-wide includes tenant b; tenant a excludes it
    assert (await store.logs.usage_summary(None, START, END, "day")).totals.requests == 5
    assert (await store.logs.usage_summary("b", START, END, "day")).totals.requests == 1
    # range
    s = await store.logs.usage_summary("a", START, NOW + timedelta(minutes=1), "day")
    assert s.totals.requests == 1
    empty = await store.logs.usage_summary("zzz", START, END, "day")
    assert empty.totals.requests == 0 and empty.series == []
    with pytest.raises(ValueError):
        await store.logs.usage_summary("a", START, END, "bogus")


async def test_audit_insert_list_isolation(store):
    for i in range(4):
        await store.audit.insert(AuditEvent(
            id=f"e{i}", ts=NOW + timedelta(seconds=i), actor="u",
            tenant_id="a" if i < 3 else "b", action="x", resource="r",
            decision="deny" if i == 1 else "allow", reason="why"))
    items, _ = await store.audit.list("a")
    assert [e.id for e in items] == ["e2", "e1", "e0"]
    items, _ = await store.audit.list("b")
    assert [e.id for e in items] == ["e3"]
    items, _ = await store.audit.list(None, decision="deny")
    assert [e.id for e in items] == ["e1"]
    items, _ = await store.audit.list(None, start=NOW + timedelta(seconds=1),
                                      end=NOW + timedelta(seconds=2))
    assert {e.id for e in items} == {"e1", "e2"}
    p1, c = await store.audit.list(None, limit=3)
    p2, c2 = await store.audit.list(None, limit=3, cursor=c)
    assert len(p1) == 3 and len(p2) == 1 and c2 is None


async def test_bad_cursor(store):
    with pytest.raises(ValueError):
        await store.tenants.list(cursor="!!notbase64")
