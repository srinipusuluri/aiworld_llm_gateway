"""F5 LimitsEnforcer unit tests: fake clock + MemoryKV + real (sqlite) store."""
from __future__ import annotations

import json

import pytest
import pytest_asyncio

from gateway.contracts.chat import ChatCompletionRequest, ChatMessage, ToolCall, Usage
from gateway.contracts.identity import Identity
from gateway.contracts.limits import LimitPolicy, PauseRecord
from gateway.core.context import RequestContext
from gateway.limits import LimitError, LimitsEnforcer, apply_run_header
from gateway.limits.policy import merge_limit_policies
from gateway.storage.kv import MemoryKV

T0 = 1_800_000_000.0  # 2027-01-15 aligned-ish


class Clock:
    def __init__(self, t: float = T0 - (T0 % 86400) + 100) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest_asyncio.fixture
async def enf(store, settings, clock):
    kv = MemoryKV(clock=clock)
    return LimitsEnforcer(kv, store, settings, clock=clock)


IDENT = Identity(subject="k", tenant_id="t1", application_id="a1", api_key_id="k1",
                 roles=frozenset({"app"}), auth_method="api_key")
_n = 0


def ctx_for(text="hi", *, ident=IDENT, run_id=None, user=None, messages=None, **req):
    global _n
    _n += 1
    gw = {"run_id": run_id} if run_id else None
    r = ChatCompletionRequest(model="fast", messages=messages or [
        {"role": "user", "content": text}], user=user, gateway=gw, **req)
    return RequestContext(request_id=f"req_{_n}", identity=ident, request=r)


async def policy(store, enf, scope="tenant", **f):
    sid = {"tenant": "t1", "app": "a1", "key": "k1"}[scope]
    pid = f"p_{scope}_{len(f)}_{sorted(f)[0]}"
    await store.limits.create(LimitPolicy(id=pid, tenant_id="t1", scope=scope, scope_id=sid, **f))
    enf.invalidate()


async def call(enf, text="x", *, status="ok", tokens=10, cost=0.0, **kw):
    c = ctx_for(text, **kw)
    d = await enf.enforce_pre(c, 0)
    await enf.record_post(c, Usage(total_tokens=tokens), cost, status)
    return d


async def code_of(coro) -> LimitError:
    with pytest.raises(LimitError) as ei:
        await coro
    return ei.value


# ------------------------------------------------------------------ merge
def test_merge_min_wins_and_defaults():
    rows = [LimitPolicy(id="a", tenant_id="t", scope="tenant", scope_id="t",
                        calls_per_minute=100, max_calls_per_run=40, locked=True),
            LimitPolicy(id="b", tenant_id="t", scope="tenant", scope_id="t",
                        calls_per_minute=50, max_calls_per_run=90),
            LimitPolicy(id="c", tenant_id="t", scope="app", scope_id="x", calls_per_minute=7),
            LimitPolicy(id="d", tenant_id="t", scope="key", scope_id="k", enabled=False,
                        calls_per_minute=1)]
    eff = merge_limit_policies(rows)
    assert eff.scopes["tenant"].calls_per_minute == 50
    assert eff.scopes["app"].calls_per_minute == 7
    assert "key" not in eff.scopes
    assert eff.flat.max_calls_per_run == 40
    assert eff.locked_sources == ["a"] and eff.sources == ["a", "b", "c"]


# ------------------------------------------------------------------ 1 call quotas
async def test_call_quota_and_headers(enf, store, clock):
    await policy(store, enf, calls_per_minute=3)
    for i in range(3):
        d = await call(enf, f"m{i}")
    assert d.headers["X-Limit-Calls-Tenant-Remaining"] == "0"
    assert "X-Limit-Calls-Tenant-Reset" in d.headers
    e = await code_of(enf.enforce_pre(ctx_for("m9"), 0))
    assert e.code == "call_quota_exceeded" and e.status == 429
    assert int(e.headers["Retry-After"]) >= 1 and e.headers["X-Limit-Scope"] == "tenant"
    assert e.envelope("r")["error"]["details"]["window"] == "minute"
    clock.t += 61
    await call(enf, "again")


async def test_rejected_call_does_not_consume_quota(enf, store):
    await policy(store, enf, scope="app", calls_per_minute=2)
    await call(enf, "a")
    await call(enf, "b")
    for _ in range(3):
        await code_of(enf.enforce_pre(ctx_for("c"), 0))
    m = {(x.control, x.scope, x.window): x for x in await enf.meters("t1", "a1", "k1")}
    assert m[("calls", "app", "minute")].used == 2


async def test_daily_and_monthly_windows(enf, store, clock):
    await policy(store, enf, calls_per_day=2, calls_per_month=3)
    await call(enf, "a")
    await call(enf, "b")
    assert (await code_of(enf.enforce_pre(ctx_for("c"), 0))).details["window"] == "day"
    clock.t += 86400
    await call(enf, "d")
    assert (await code_of(enf.enforce_pre(ctx_for("e"), 0))).details["window"] == "month"


# ------------------------------------------------------------------ 2 TPM, spend
async def test_tpm_reserve_and_true_up(enf, store):
    await policy(store, enf, tokens_per_minute=1000)
    c1 = ctx_for("a")
    await enf.enforce_pre(c1, 600)
    e = await code_of(enf.enforce_pre(ctx_for("b"), 600))
    assert e.code == "token_rate_exceeded"
    await enf.record_post(c1, Usage(total_tokens=100), 0.0, "ok")  # true-up 600 -> 100
    c3 = ctx_for("c")
    await enf.enforce_pre(c3, 600)
    await enf.record_post(c3, None, 0.0, "provider_error")  # error: full refund
    m = [x for x in await enf.meters("t1") if x.control == "tokens"][0]
    assert m.used == 100


async def test_spend_cap_soft_and_hard(enf, store):
    await policy(store, enf, spend_per_day_usd=1.0)
    await call(enf, "a", cost=0.85)
    d = await call(enf, "b", cost=0.1)
    assert "spend:tenant:day" in d.headers["X-Limit-Warning"]
    acts = [a.action for a in (await store.audit.list("t1"))[0]]
    assert "limit_warning" in acts
    await call(enf, "c", cost=0.2)
    e = await code_of(enf.enforce_pre(ctx_for("d"), 0))
    assert e.code == "spend_cap_exceeded"
    assert any(m.state == "exceeded" for m in await enf.meters("t1"))


async def test_soft_limit_warning_on_calls(enf, store):
    await policy(store, enf, calls_per_minute=10)
    for i in range(7):
        await call(enf, f"w{i}")
    d = await call(enf, "w8")
    assert d.warnings and d.headers["X-Limit-Warning"].startswith("calls:tenant:minute=80")


# ------------------------------------------------------------------ 3 concurrency
async def test_concurrency_lease_release_and_ttl(enf, store, clock):
    await policy(store, enf, scope="key", max_concurrent=2)
    c1, c2, c3 = ctx_for("1"), ctx_for("2"), ctx_for("3")
    await enf.enforce_pre(c1, 0)
    await enf.enforce_pre(c2, 0)
    e = await code_of(enf.enforce_pre(c3, 0))
    assert e.code == "concurrency_limit_exceeded" and e.headers["Retry-After"] == "1"
    await enf.record_post(c1, None, 0, "ok")
    await enf.enforce_pre(ctx_for("4"), 0)
    # crashed instance: c2/c4 never released -> leases expire by TTL (deadline + margin)
    clock.t += 600
    await enf.enforce_pre(ctx_for("5"), 0)
    await enf.enforce_pre(ctx_for("6"), 0)


async def test_failed_later_check_releases_lease(enf, store):
    await policy(store, enf, scope="key", max_concurrent=1)
    await policy(store, enf, spend_per_day_usd=0.01)
    await call(enf, "spend", cost=0.5)
    await code_of(enf.enforce_pre(ctx_for("x"), 0))  # spend cap rejects before lease
    await policy(store, enf, scope="app", calls_per_minute=1)
    # the lease slot must be free after rejections
    m = [x for x in await enf.meters("t1", "a1", "k1") if x.control == "concurrency"][0]
    assert m.used == 0


# ------------------------------------------------------------------ 4 per-request caps
async def test_request_caps(enf, store):
    await policy(store, enf, max_messages=2, max_tools=1, max_output_tokens=100,
                 max_input_tokens=50, max_images=1)
    big = [{"role": "user", "content": "x"}] * 3
    assert (await code_of(enf.enforce_pre(ctx_for(messages=big), 0))).details["limit"] == \
        "max_messages"
    assert (await code_of(enf.enforce_pre(ctx_for("a", max_tokens=500), 0))).details["limit"] \
        == "max_output_tokens"
    e = await code_of(enf.enforce_pre(ctx_for("y" * 1000), 0))
    assert e.code == "request_too_large" and e.status == 400
    imgs = [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "u"}}] * 2}]
    assert (await code_of(enf.enforce_pre(ctx_for(messages=imgs), 0))).details["limit"] == \
        "max_images"
    tool = {"type": "function", "function": {"name": "f"}}
    assert (await code_of(enf.enforce_pre(ctx_for("a", tools=[tool, tool]), 0))).details[
        "limit"] == "max_tools"


async def test_enforce_bulk(enf, store):
    await policy(store, enf, max_bulk_items=10, max_batch_items=5)
    assert await enf.enforce_bulk(IDENT, "embeddings", 10) == 10
    e = await code_of(enf.enforce_bulk(IDENT, "batch", 6))
    assert e.code == "bulk_limit_exceeded" and e.status == 400 and e.details["max"] == 5
    await code_of(enf.enforce_bulk(IDENT, "rag_ingest", 11))


# ------------------------------------------------------------------ 5 run breaker
async def test_run_breaker_trips_and_is_terminal(enf, store, clock):
    await policy(store, enf, max_calls_per_run=3, loop_max_repeats=100)
    for i in range(3):
        d = await call(enf, f"r{i}", run_id="run-1")
    assert d.headers["X-Limit-Run-Calls-Remaining"] == "0"
    e = await code_of(enf.enforce_pre(ctx_for("r4", run_id="run-1"), 0))
    assert e.code == "run_limit_exceeded" and e.status == 429
    assert e.details["limit"] == "max_calls_per_run" and "run_tripped_until" in e.details
    clock.t += 3000
    assert (await code_of(enf.enforce_pre(ctx_for("r5", run_id="run-1"), 0))).code == \
        "run_limit_exceeded"
    await call(enf, "other run", run_id="run-2")  # other runs unaffected
    trips = await store.limits.active_trips("run", "t1")
    assert [t.subject for t in trips] == ["run-1"]
    stats = await enf.run_stats("t1", "a1", "run-1")
    assert stats.tripped and stats.calls >= 4
    assert await enf.reset_run("t1", "a1", "run-1")
    assert not await store.limits.active_trips("run", "t1")
    await call(enf, "fresh", run_id="run-1")


async def test_run_tool_iterations_cost_and_duration(enf, store, clock):
    await policy(store, enf, max_tool_iterations_per_run=2, max_run_cost_usd=1.0,
                 max_run_duration_s=100, loop_max_tool_repeats=50)

    def tool_msgs(n):
        out = [{"role": "user", "content": "go"}]
        for i in range(n):
            out.append(ChatMessage(role="assistant", tool_calls=[ToolCall(
                id=f"c{i}", function={"name": "f", "arguments": json.dumps({"i": i})})]))
            out.append({"role": "tool", "tool_call_id": f"c{i}", "content": "ok"})
        return out
    await call(enf, run_id="t", messages=tool_msgs(2))
    e = await code_of(enf.enforce_pre(ctx_for(run_id="t", messages=tool_msgs(3)), 0))
    assert e.details["limit"] == "max_tool_iterations_per_run"
    await call(enf, "c", run_id="c", cost=1.5)  # cost trips at post, enforced next call
    assert (await code_of(enf.enforce_pre(ctx_for("c2", run_id="c"), 0))).details[
        "limit"] == "max_run_cost_usd"
    await call(enf, "d1", run_id="d")
    clock.t += 101
    assert (await code_of(enf.enforce_pre(ctx_for("d2", run_id="d"), 0))).details[
        "limit"] == "max_run_duration_s"


def test_run_header_helper():
    r = ChatCompletionRequest(model="m", messages=[{"role": "user", "content": "x"}])
    apply_run_header(r, "abc-1")
    assert r.gateway.run_id == "abc-1"
    r2 = ChatCompletionRequest(model="m", messages=[{"role": "user", "content": "x"}],
                               gateway={"run_id": "body"})
    apply_run_header(r2, "hdr")
    assert r2.gateway.run_id == "body"
    r3 = ChatCompletionRequest(model="m", messages=[{"role": "user", "content": "x"}])
    with pytest.raises(LimitError) as ei:
        apply_run_header(r3, "bad id!")
    assert ei.value.status == 400


# ------------------------------------------------------------------ 6 loop guard
async def test_duplicate_request_guard(enf, store, clock):
    await policy(store, enf, loop_max_repeats=3, loop_window_s=60)
    for _ in range(3):
        await call(enf, "same")
    e = await code_of(enf.enforce_pre(ctx_for("same"), 0))
    assert e.code == "loop_detected" and e.details["kind"] == "duplicate_request"
    await call(enf, "different")
    clock.t += 61
    await call(enf, "same")


async def test_tool_ping_pong(enf, store):
    await policy(store, enf, loop_max_tool_repeats=3)
    msgs = [{"role": "user", "content": "go"}]
    for i in range(3):
        msgs.append(ChatMessage(role="assistant", tool_calls=[ToolCall(
            id=f"c{i}", function={"name": "search", "arguments": '{"q": "a",  "n": 1}'})]))
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "none"})
    e = await code_of(enf.enforce_pre(ctx_for(messages=msgs), 0))
    assert e.code == "loop_detected" and e.details["kind"] == "tool_repeat"


# ------------------------------------------------------------------ 7 consumer breaker
async def test_consumer_breaker_trip_half_open_recover(enf, store, clock):
    await policy(store, enf, consumer_breaker_threshold=3, consumer_breaker_cooldown_s=30,
                 loop_max_repeats=100)
    for i in range(3):
        await call(enf, f"bad{i}", status="content_policy_violation")
    e = await code_of(enf.enforce_pre(ctx_for("x"), 0))
    assert e.code == "consumer_circuit_open" and 1 <= int(e.headers["Retry-After"]) <= 30
    assert [t.kind for t in await store.limits.active_trips("consumer", "t1")] == ["consumer"]
    clock.t += 31  # half-open: exactly one probe
    probe = ctx_for("probe")
    d = await enf.enforce_pre(probe, 0)
    assert d.probe
    assert (await code_of(enf.enforce_pre(ctx_for("p2"), 0))).code == "consumer_circuit_open"
    await enf.record_post(probe, None, 0, "ok")
    await call(enf, "after")  # closed again


async def test_consumer_breaker_failed_probe_reopens_and_reset(enf, store, clock):
    await policy(store, enf, consumer_breaker_threshold=2, consumer_breaker_cooldown_s=30)
    for i in range(2):
        await call(enf, f"b{i}", status="error")
    clock.t += 31
    probe = ctx_for("pr")
    await enf.enforce_pre(probe, 0)
    await enf.record_post(probe, None, 0, "error")
    assert (await code_of(enf.enforce_pre(ctx_for("z"), 0))).code == "consumer_circuit_open"
    await enf.reset_consumer("t1", "a1", "k1")
    await call(enf, "ok-now")


async def test_consumer_error_rate_breaker(enf, store):
    await policy(store, enf, consumer_error_rate_pct=50, consumer_error_rate_min_calls=4,
                 consumer_breaker_threshold=1000)
    await call(enf, "a")
    await call(enf, "b", status="error")
    await call(enf, "c", status="error")
    await call(enf, "d", status="error")
    assert (await code_of(enf.enforce_pre(ctx_for("e"), 0))).code == "consumer_circuit_open"


async def test_rejections_feed_breaker_but_neutral_do_not(enf, store):
    await policy(store, enf, calls_per_minute=1, consumer_breaker_threshold=3,
                 loop_max_repeats=100)
    await call(enf, "ok")
    for i in range(3):  # 429s count as bad events
        c = ctx_for(f"q{i}")
        e = await code_of(enf.enforce_pre(c, 0))
        assert e.code == "call_quota_exceeded"
        await enf.record_post(c, None, 0, e.code)
    assert (await code_of(enf.enforce_pre(ctx_for("n"), 0))).code == "consumer_circuit_open"


# ------------------------------------------------------------------ 8 kill switches
async def test_pause_scopes_and_resume(enf, store, clock):
    now = __import__("datetime").datetime.fromtimestamp(clock.t, __import__("datetime").UTC)

    async def pause(kind, target, **kw):
        await enf.pause(PauseRecord(id=f"{kind}:{target}", kind=kind, target=target,
                                    reason="incident", created_at=now, **kw))
    for kind, target in (("global", "*"), ("tenant", "t1"), ("app", "t1/a1"),
                         ("key", "k1"), ("model", "fast")):
        await pause(kind, target)
        e = await code_of(enf.enforce_pre(ctx_for("p"), 0))
        assert e.code == "service_paused" and e.status == 503 and e.details["kind"] == kind
        assert "incident" in e.message
        await enf.resume(kind, target)
        await call(enf, f"ok-{kind}")
    assert await enf.is_provider_paused("openai") is None
    await pause("provider", "openai")
    assert await enf.is_provider_paused("openai")
    other = Identity(subject="o", tenant_id="t2", roles=frozenset({"app"}),
                     auth_method="api_key")
    await pause("tenant", "t1")
    await enf.enforce_pre(ctx_for("fine", ident=other), 0)  # other tenants unaffected


async def test_pause_cache_ttl_and_expiry(enf, store, clock):
    import datetime as dt
    now = dt.datetime.fromtimestamp(clock.t, dt.UTC)
    await call(enf, "prime")
    await store.limits.upsert_pause(PauseRecord(
        id="global:*", kind="global", target="*", created_at=now,
        expires_at=now + dt.timedelta(seconds=60)))
    from gateway.limits import rebuild_pause_index
    await rebuild_pause_index(store, enf.kv)
    await call(enf, "still-cached")  # <5s cache: not yet visible
    clock.t += 6
    await code_of(enf.enforce_pre(ctx_for("paused"), 0))
    clock.t += 70  # expired
    await call(enf, "recovered")


# ------------------------------------------------------------------ 10 anomaly
async def test_anomaly_spike_audit_and_auto_throttle(enf, store):
    await policy(store, enf, anomaly_spike_factor=3.0, auto_throttle=True,
                 loop_max_repeats=1000)
    for i in range(20):
        await call(enf, f"s{i}")
    acts = [a.action for a in (await store.audit.list("t1", limit=100))[0]]
    assert "anomaly_detected" in acts
    assert await enf.is_throttled("t1", "a1")
    # throttle is min 5/min: the next calls are capped
    got = 0
    for i in range(30):
        try:
            await call(enf, f"t{i}")
            got += 1
        except LimitError as e:
            assert e.code == "call_quota_exceeded" and e.details["kind"] == "auto_throttle"
            break
    assert 0 < got <= 6


# ------------------------------------------------------------------ 11 per-user
async def test_per_user_fairness(enf, store):
    await policy(store, enf, scope="app", user_calls_per_minute=2, user_tokens_per_minute=500)
    await call(enf, "a", user="alice")
    await call(enf, "b", user="alice")
    e = await code_of(enf.enforce_pre(ctx_for("c", user="alice"), 0))
    assert e.code == "call_quota_exceeded" and e.details["scope"] == "user"
    await call(enf, "d", user="bob")
    e = await code_of(enf.enforce_pre(ctx_for("t", user="bob"), 900))
    assert e.code == "token_rate_exceeded"
    ms = await enf.meters("t1", "a1", "k1", user="alice")
    assert any(m.control == "user_calls" and m.used == 2 for m in ms)


# ------------------------------------------------------------------ 9 retry budget, misc
async def test_provider_attempt_budget(enf, store):
    d = await enf.enforce_pre(ctx_for("x"), 0)
    assert d.max_provider_attempts == 3
    assert not d.provider_attempts_exhausted(2) and d.provider_attempts_exhausted(3)
    await policy(store, enf, max_provider_attempts=1)
    assert await enf.max_provider_attempts(IDENT) == 1


async def test_fail_open_and_disabled(store, settings, clock):
    class BoomKV(MemoryKV):
        async def incr(self, *a, **k):
            raise RuntimeError("kv down")
    e = LimitsEnforcer(BoomKV(clock=clock), store, settings, clock=clock)
    await e.enforce_pre(ctx_for("x"), 0)  # fail-open
    settings.limits_fail_open = False
    e2 = LimitsEnforcer(BoomKV(clock=clock), store, settings, clock=clock)
    with pytest.raises(RuntimeError):
        await e2.enforce_pre(ctx_for("y"), 0)
    settings.limits_enabled = False
    d = await e2.enforce_pre(ctx_for("z"), 0)
    assert d.headers == {}


async def test_record_post_idempotent_and_unknown(enf, store):
    c = ctx_for("x")
    await enf.enforce_pre(c, 0)
    await enf.record_post(c, Usage(total_tokens=5), 0.0, "ok")
    await enf.record_post(c, Usage(total_tokens=5), 0.0, "ok")
    await enf.record_post(ctx_for("never-pre"), None, 0.0, "error")
