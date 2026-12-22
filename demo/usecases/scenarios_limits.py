"""UC37-UC45: limits & safety (quotas, TPM/spend, concurrency, size caps, run breaker, loop guard,
consumer breaker, kill switches, anomaly auto-throttle).

Every scenario uses its own scratch key (and scratch limit policies scoped to that key / app), so the
shared demo state is never touched. Prompts are unique per call (the loop guard treats identical bodies as a
runaway) and a permissive per-model rpm policy keeps the older rate limiter out of the way. Limit windows
are fixed UTC-aligned windows, so scenarios wait for a fresh minute / 5-minute bucket instead of straddling one.
"""
from __future__ import annotations

import json
import math
import threading
import time

import httpx

from .common import Env, R, T, scenario


# ------------------------------------------------------------------ helpers
def fresh_window(window_s: int, need_s: float, label: str = "window") -> None:
    """Sleep until at least `need_s` seconds remain in the current UTC-aligned window."""
    left = window_s - (time.time() % window_s)
    if left < need_s:
        print(f"   (waiting {left + 0.5:.0f}s for a fresh {label})")
        time.sleep(left + 0.5)


def open_rpm(env: Env, t: T, sb) -> None:
    """The seeded per-model rpm policy (60/min per tenant) is not what these scenarios exercise."""
    env.make_policy(t, sb.tenant, model_alias="*", rpm_limit=5000)


def limit_policy(env: Env, t: T, sb, scope: str = "key", **fields) -> dict:
    sid = {"key": sb.key_id, "app": sb.app, "tenant": sb.tenant}[scope]
    r = env.admin("POST", "/admin/limits/policies", json={
        "tenant_id": sb.tenant, "scope": scope, "scope_id": sid, "name": f"{sb.app} {scope}", **fields})
    assert r.status == 201, r.r.text
    pid = r.json["id"]
    t.defer(lambda: env.admin("DELETE", f"/admin/limits/policies/{pid}"))
    return r.json


def scratch_key(env: Env, t: T, uc: str, **sandbox_kw):
    sb = env.sandbox(t, uc, unique_app=True, **sandbox_kw)
    t.defer(lambda: env.revoke(sb.key_id))
    open_rpm(env, t, sb)
    return sb


def meters(env: Env, sb, user: str | None = None) -> dict:
    params = {"tenant_id": sb.tenant, "application_id": sb.app, "api_key_id": sb.key_id}
    if user:
        params["user"] = user
    j = env.admin("GET", "/admin/limits/usage", params=params).json
    return {(m["control"], m["scope"], m["window"]): m for m in j.get("meters", [])} | {"_raw": j}


def hdr(r: R, name: str):
    return r.h.get(name.lower())


def lim_details(r: R) -> dict:
    return (r.json.get("error") or {}).get("details") or {}


def msg(i, tag: str) -> str:
    return f"{tag} {i}"


def parallel(n: int, fn) -> list:
    """Run fn(i) on n threads started together; returns results in index order."""
    out: list = [None] * n
    gate = threading.Barrier(n)

    def run(i):
        gate.wait()
        try:
            out[i] = fn(i)
        except Exception as e:  # noqa: BLE001
            out[i] = e
    th = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    [x.start() for x in th]
    [x.join() for x in th]
    return out


def audit_events(env: Env, tenant: str | None, action: str, contains: str = "", limit: int = 100) -> list[dict]:
    items = env.admin("GET", "/admin/audit", params={**({"tenant_id": tenant} if tenant else {}), "limit": limit}).json.get("items", [])
    return [e for e in items if e["action"] == action and contains in (e.get("resource", "") + e.get("reason", ""))]


# ------------------------------------------------------------------ UC37
@scenario("UC37")
def uc37(env: Env, t: T):
    sb = scratch_key(env, t, "UC37")
    other = env.add_key(sb.tenant, sb.app, ("app",))
    t.defer(lambda: env.revoke(other.key_id))
    cap, rid = 4, env.run_id
    limit_policy(env, t, sb, "key", calls_per_minute=cap)
    t.sent(f"scratch key with calls_per_minute={cap}: {cap + 2} sequential calls, then the usage meter; a sibling key of the same app")
    t.expected(f"{cap} x 200 with X-Limit-Calls-Key-Remaining {cap - 1}..0; call {cap + 1} -> 429 call_quota_exceeded + Retry-After + X-Limit-* headers; "
               "meter used == limit; sibling key unaffected")
    fresh_window(60, 15, "minute")
    rs = [env.chat(sb.key, "mock-echo", msg(i, f"uc37 {rid} call")) for i in range(cap)]
    rem = [hdr(r, "x-limit-calls-key-remaining") for r in rs]
    t.ev("remaining header per call", rem)
    t.check(f"first {cap} calls succeed", all(r.status == 200 for r in rs), [r.status for r in rs])
    t.check("X-Limit-Calls-Key-Remaining decrements each call", rem == [str(cap - 1 - i) for i in range(cap)], rem)
    t.check("X-Limit-Calls-Key-Limit / -Reset present", float(hdr(rs[0], "x-limit-calls-key-limit") or 0) == cap
            and hdr(rs[0], "x-limit-calls-key-reset") is not None, (hdr(rs[0], "x-limit-calls-key-limit"), hdr(rs[0], "x-limit-calls-key-reset")))
    t.check("80% soft-limit warning once usage crosses 80%", "calls:key:minute" in (hdr(rs[-1], "x-limit-warning") or ""), hdr(rs[-1], "x-limit-warning"))
    over = [env.chat(sb.key, "mock-echo", msg(i, f"uc37 {rid} over")) for i in range(2)]
    r = over[0]
    t.check("next call -> 429 call_quota_exceeded", r.status == 429 and r.code == "call_quota_exceeded", r.short())
    t.check("Retry-After seconds >= 1", (hdr(r, "retry-after") or "0").isdigit() and int(hdr(r, "retry-after")) >= 1, hdr(r, "retry-after"))
    t.check("X-Limit-Code / -Scope / -Window / -Limit headers describe the cap",
            (hdr(r, "x-limit-code"), hdr(r, "x-limit-scope"), hdr(r, "x-limit-window")) == ("call_quota_exceeded", "key", "minute")
            and float(hdr(r, "x-limit-limit") or 0) == cap, dict(code=hdr(r, "x-limit-code"), scope=hdr(r, "x-limit-scope"), window=hdr(r, "x-limit-window"), limit=hdr(r, "x-limit-limit")))
    t.check("error envelope carries structured details (scope, window, limit)", lim_details(r).get("scope") == "key" and lim_details(r).get("window") == "minute", lim_details(r))
    t.check("repeated rejected calls stay 429", over[1].status == 429, over[1].short())
    m = meters(env, sb)
    mc = m.get(("calls", "key", "minute"), {})
    t.ev("usage meter calls/key/minute", mc)
    t.check("GET /admin/limits/usage: used == limit, remaining 0, state exceeded (rejections are rolled back, not counted)",
            mc.get("used") == cap and mc.get("limit") == cap and mc.get("remaining") == 0 and mc.get("state") == "exceeded", mc)
    t.check("meter has a reset countdown", 0 < (mc.get("resets_in_s") or 0) <= 60, mc.get("resets_in_s"))
    s = env.chat(other.secret if hasattr(other, "secret") else other.key, "mock-echo", f"uc37 {rid} sibling")
    t.check("a sibling key of the same app (no key policy) is unaffected", s.status == 200, s.short())
    d = env.log(rs[0].rid)
    t.check("accepted calls are logged normally", d.get("status") == "success", d.get("status"))


# ------------------------------------------------------------------ UC38
@scenario("UC38")
def uc38(env: Env, t: T):
    sb = scratch_key(env, t, "UC38")
    rid = env.run_id
    tpm = 500
    limit_policy(env, t, sb, "key", tokens_per_minute=tpm)
    t.sent(f"key tokens_per_minute={tpm}: a call reserving ~430 tokens (max_tokens=420), then one reserving >{tpm} (max_tokens=600); then a spend-capped key")
    t.expected("reservation >=80% -> 200 + X-Limit-Warning; over the cap -> 429 token_rate_exceeded (nothing counted); after completion the "
               "meter is trued-up to the real token usage; spend cap: warning at 80%, then 429 spend_cap_exceeded; spend meter == sum of call costs")
    fresh_window(60, 15, "minute")
    a = env.chat(sb.key, "mock-echo", f"uc38 {rid} tokens a", max_tokens=420)
    t.check("call reserving ~86% of the TPM cap succeeds", a.status == 200, a.short())
    t.check("X-Limit-Warning names the token meter (>=80%)", "tokens:key:minute" in (hdr(a, "x-limit-warning") or ""), hdr(a, "x-limit-warning"))
    t.check("X-Limit-Tokens-Key-Remaining shows the reservation", 0 <= int(hdr(a, "x-limit-tokens-key-remaining") or -1) < tpm * 0.2 + 1, hdr(a, "x-limit-tokens-key-remaining"))
    actual = a.json["usage"]["total_tokens"]
    m = meters(env, sb).get(("tokens", "key", "minute"), {})
    t.ev("tokens meter after call (true-up)", m)
    t.check("true-up: meter used == real usage.total_tokens, not the 420-token reservation", m.get("used") == actual, f"used={m.get('used')} actual={actual}")
    b = env.chat(sb.key, "mock-echo", f"uc38 {rid} tokens b", max_tokens=600)
    t.check("a request whose reservation exceeds the cap -> 429 token_rate_exceeded", b.status == 429 and b.code == "token_rate_exceeded", b.short())
    t.check("429 carries Retry-After and X-Limit-Code", bool(hdr(b, "retry-after")) and hdr(b, "x-limit-code") == "token_rate_exceeded", (hdr(b, "retry-after"), hdr(b, "x-limit-code")))
    t.check("rejection rolled back its reservation (meter unchanged)", meters(env, sb).get(("tokens", "key", "minute"), {}).get("used") == actual)
    c = env.chat(sb.key, "mock-echo", f"uc38 {rid} tokens c", max_tokens=50)
    t.check("a small call still fits afterwards", c.status == 200, c.short())

    # ---- spend cap (needs a priced model: 'sonnet' mock-served but costed at the registry price)
    sp = scratch_key(env, t, "UC38")
    probe = env.chat(sp.key, "sonnet", f"uc38 {rid} spend probe", max_tokens=200)
    unit = probe.gw.get("cost_usd", 0) if probe.status == 200 else 0
    t.ev("priced probe call", {"status": probe.status, "cost_usd": unit})
    t.check("priced model reports cost_usd > 0", unit > 0, unit)
    if unit <= 0:
        return
    cap = round(unit * 5.5, 6)  # ~5 calls fit; the 5th (>=80%) warns, the 6th is refused
    fresh_window(3600, 120, "hour")
    limit_policy(env, t, sp, "key", spend_per_hour_usd=cap)
    rs, costs = [], []
    for i in range(10):
        r = env.chat(sp.key, "sonnet", f"uc38 {rid} spend {i}", max_tokens=200)
        rs.append(r)
        if r.status == 200:
            costs.append(r.gw["cost_usd"])
        else:
            break
    t.ev("statuses", [r.status for r in rs])
    warned = [i for i, r in enumerate(rs) if "spend:key:hour" in (hdr(r, "x-limit-warning") or "")]
    t.check("soft warning X-Limit-Warning spend:key:hour appears before the cap", bool(warned) and rs[warned[0]].status == 200, warned)
    last = rs[-1]
    t.check("hard limit: 429 spend_cap_exceeded", last.status == 429 and last.code == "spend_cap_exceeded", last.short())
    t.check("429 details name scope key / window hour", lim_details(last).get("scope") == "key" and lim_details(last).get("window") == "hour", lim_details(last))
    sm = meters(env, sp).get(("spend_usd", "key", "hour"), {})
    t.ev("spend meter", sm)
    t.check("true-up: spend meter == sum of the per-call cost_usd (within micro-dollar rounding)",
            abs(sm.get("used", -1) - sum(costs)) <= 1e-6 * (len(costs) + 1), f"meter={sm.get('used')} calls={sum(costs):.6f}")
    t.check("spend meter state is exceeded/warning", sm.get("state") in ("exceeded", "warning"), sm.get("state"))
    t.check("soft-limit audit event limit_warning recorded", bool(audit_events(env, sp.tenant, "limit_warning", sp.key_id)), "audit")


# ------------------------------------------------------------------ UC39
@scenario("UC39")
def uc39(env: Env, t: T):
    sb = scratch_key(env, t, "UC39")
    rid, cap = env.run_id, 2
    limit_policy(env, t, sb, "key", max_concurrent=cap)
    t.sent(f"key max_concurrent={cap}; bursts of 12 parallel calls to the slower mock-echo-b model (40 ms), each with its own client")
    t.expected("some calls 200 and some 429 concurrency_limit_exceeded (Retry-After 1); in-flight meter back to 0; the next call succeeds")
    seen: list[R] = []
    for rnd in range(5):
        def one(i, rnd=rnd):
            with httpx.Client(base_url=env.base, timeout=60) as c:
                return R(c.post("/v1/chat/completions", headers={"X-API-Key": sb.key},
                                json={"model": "mock-echo-b", "messages": [{"role": "user", "content": f"uc39 {rid} r{rnd} p{i}"}]}))
        seen += [x for x in parallel(12, one) if isinstance(x, R)]
        if any(r.code == "concurrency_limit_exceeded" for r in seen):
            break
    oks = [r for r in seen if r.status == 200]
    rej = [r for r in seen if r.status == 429 and r.code == "concurrency_limit_exceeded"]
    t.ev("outcomes", {"requests": len(seen), "ok": len(oks), "concurrency_limit_exceeded": len(rej), "other": len(seen) - len(oks) - len(rej)})
    t.check("some parallel calls were admitted", len(oks) >= 1, len(oks))
    t.check("some parallel calls were refused with 429 concurrency_limit_exceeded", len(rej) >= 1, len(rej))
    t.check("no other failures (everything is 200 or the concurrency 429)", len(oks) + len(rej) == len(seen), [r.short() for r in seen if r not in oks + rej][:3])
    if rej:
        t.check("refusals carry Retry-After: 1 and details scope=key limit=2", hdr(rej[0], "retry-after") == "1" and lim_details(rej[0]).get("limit") == cap and lim_details(rej[0]).get("scope") == "key", (hdr(rej[0], "retry-after"), lim_details(rej[0])))
    t.check("admitted calls report X-Limit-Concurrency-Key-Remaining", all(hdr(r, "x-limit-concurrency-key-remaining") is not None for r in oks), hdr(oks[0], "x-limit-concurrency-key-remaining") if oks else None)
    m = meters(env, sb).get(("concurrency", "key", "inflight"), {})
    t.ev("in-flight meter", m)
    t.check("leases released: in-flight meter == 0 (limit 2)", m.get("used") == 0 and m.get("limit") == cap, m)
    later = env.chat(sb.key, "mock-echo-b", f"uc39 {rid} later")
    t.check("a later request succeeds", later.status == 200, later.short())
    t.check("rejected parallel calls did not consume call quota or breaker state (key still usable repeatedly)",
            all(env.chat(sb.key, "mock-echo", f"uc39 {rid} again {i}").status == 200 for i in range(3)))


# ------------------------------------------------------------------ UC40
@scenario("UC40")
def uc40(env: Env, t: T):
    sb = scratch_key(env, t, "UC40")
    rid = env.run_id
    limit_policy(env, t, sb, "key", max_messages=3, max_input_tokens=60, max_output_tokens=200,
                 max_batch_items=3, max_embedding_inputs=2)
    t.sent("key limits max_messages=3, max_input_tokens=60, max_output_tokens=200, max_batch_items=3, max_embedding_inputs=2; requests just under and over each")
    t.expected("chat over a cap -> 400 request_too_large (details.limit/value/max); batch over cap -> 400 bulk_limit_exceeded; embeddings inputs over cap -> 400 bulk_limit_exceeded; at-cap requests succeed")
    u = lambda c: {"role": "user", "content": c}  # noqa: E731
    a = {"role": "assistant", "content": "ok"}
    ok = env.chat(sb.key, "mock-echo", messages=[u(f"uc40 {rid} a"), a, u("b")])
    t.check("3 messages (== cap) -> 200", ok.status == 200, ok.short())
    r = env.chat(sb.key, "mock-echo", messages=[u(f"uc40 {rid} m1"), a, u("b"), a, u("c")])
    t.check("5 messages -> 400 request_too_large (max_messages)", r.status == 400 and r.code == "request_too_large" and lim_details(r).get("limit") == "max_messages", (r.short(), lim_details(r)))
    t.check("details give value 5 > max 3 and X-Limit-Code header", lim_details(r).get("value") == 5 and lim_details(r).get("max") == 3 and hdr(r, "x-limit-code") == "request_too_large", (lim_details(r), hdr(r, "x-limit-code")))
    r = env.chat(sb.key, "mock-echo", f"uc40 {rid} " + "lorem ipsum dolor sit amet " * 20)
    t.check("~140-token prompt -> 400 request_too_large (max_input_tokens=60)", r.status == 400 and r.code == "request_too_large" and lim_details(r).get("limit") == "max_input_tokens", (r.short(), lim_details(r)))
    r = env.chat(sb.key, "mock-echo", f"uc40 {rid} out", max_tokens=500)
    t.check("max_tokens=500 -> 400 request_too_large (max_output_tokens=200)", r.status == 400 and lim_details(r).get("limit") == "max_output_tokens", (r.short(), lim_details(r)))
    t.check("max_tokens=150 passes", env.chat(sb.key, "mock-echo", f"uc40 {rid} out ok", max_tokens=150).status == 200)

    def items(n, tag):
        return [{"custom_id": f"i{i}", "body": {"model": "mock-echo", "messages": [u(f"uc40 {rid} {tag} {i}")]}} for i in range(n)]
    r = env.as_key(sb.key, "POST", "/v1/batch/chat", json={"requests": items(4, "b4")})
    t.check("batch of 4 -> 400 bulk_limit_exceeded", r.status == 400 and r.code == "bulk_limit_exceeded", r.short())
    t.check("details: kind=batch value=4 max=3", (lim_details(r).get("kind"), lim_details(r).get("value"), lim_details(r).get("max")) == ("batch", 4, 3), lim_details(r))
    r = env.as_key(sb.key, "POST", "/v1/batch/chat", json={"requests": items(3, "b3")})
    t.check("batch of 3 (== cap) -> 200 with 3 results", r.status == 200 and len(r.json.get("results", [])) == 3, r.short())
    e3 = env.as_key(sb.key, "POST", "/v1/embeddings", json={"model": "embed-mock", "input": [f"uc40 {rid} e{i}" for i in range(3)]})
    t.check("3 embedding inputs -> 400 bulk_limit_exceeded", e3.status == 400 and e3.code == "bulk_limit_exceeded" and lim_details(e3).get("kind") == "embeddings", (e3.short(), lim_details(e3)))
    e2 = env.as_key(sb.key, "POST", "/v1/embeddings", json={"model": "embed-mock", "input": [f"uc40 {rid} f{i}" for i in range(2)]})
    t.check("2 embedding inputs (== cap) -> 200", e2.status == 200 and len(e2.json.get("data", [])) == 2, e2.short())
    eff = env.admin("GET", "/admin/limits/effective", params={"tenant_id": sb.tenant, "application_id": sb.app, "api_key_id": sb.key_id}).json
    t.check("GET /admin/limits/effective shows the merged per-request caps", eff.get("flat", {}).get("max_messages") == 3 and eff["flat"].get("max_batch_items") == 3, {k: eff.get("flat", {}).get(k) for k in ("max_messages", "max_input_tokens", "max_batch_items")})


# ------------------------------------------------------------------ UC41
def tool_msgs(n: int, tag: str, start: int = 0) -> list[dict]:
    out = [{"role": "user", "content": f"{tag} go"}]
    for i in range(start, start + n):
        out.append({"role": "assistant", "content": None, "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "lookup", "arguments": json.dumps({"i": i, "t": tag})}}]})
        out.append({"role": "tool", "tool_call_id": f"c{i}", "content": f"result {i}"})
    return out


@scenario("UC41")
def uc41(env: Env, t: T):
    sb = scratch_key(env, t, "UC41")
    rid = env.run_id
    limit_policy(env, t, sb, "key", max_calls_per_run=4, max_tool_iterations_per_run=3)
    run_a, run_b, run_c = f"uc41-a-{rid}", f"uc41-b-{rid}", f"uc41-c-{rid}"

    def reset(run):
        env.admin("POST", f"/admin/limits/runs/{run}/reset", params={"tenant_id": sb.tenant, "application_id": sb.app})
    for run in (run_a, run_b, run_c):
        t.defer(lambda run=run: reset(run))
    t.sent("key limits max_calls_per_run=4, max_tool_iterations_per_run=3; run A via gateway.run_id (body) for 5 calls, run B via X-Gateway-Run-Id, run C with growing tool-call history")
    t.expected("A: calls 1-4 ok (X-Limit-Run-Calls-Remaining 3..0), call 5 -> 429 run_limit_exceeded (details.limit/value/max, run is terminal); "
               "GET /v1/runs/{id} tripped; B unaffected; C trips on tool iterations; admin reset re-enables A")
    rs = [env.chat(sb.key, "mock-echo", msg(i, f"uc41 {rid} step"), gateway={"run_id": run_a}) for i in range(4)]
    rem = [hdr(r, "x-limit-run-calls-remaining") for r in rs]
    t.ev("run calls remaining", rem)
    t.check("calls 1-4 succeed and the run budget counts down 3,2,1,0", all(r.status == 200 for r in rs) and rem == ["3", "2", "1", "0"], rem)
    t.check("80% run warning shows up near the end", "run_calls=" in (hdr(rs[-1], "x-limit-warning") or ""), hdr(rs[-1], "x-limit-warning"))
    five = env.chat(sb.key, "mock-echo", f"uc41 {rid} step 5", gateway={"run_id": run_a})
    d = lim_details(five)
    t.check("call 5 -> 429 run_limit_exceeded", five.status == 429 and five.code == "run_limit_exceeded", five.short())
    t.check("details: limit=max_calls_per_run value=5 max=4 + run_tripped_until", d.get("limit") == "max_calls_per_run" and d.get("value") == 5 and d.get("max") == 4 and bool(d.get("run_tripped_until")), d)
    t.check("Retry-After + X-Limit-Run-Tripped-Until headers", bool(hdr(five, "retry-after")) and bool(hdr(five, "x-limit-run-tripped-until")), (hdr(five, "retry-after"), hdr(five, "x-limit-run-tripped-until")))
    again = env.chat(sb.key, "mock-echo", f"uc41 {rid} step 6", gateway={"run_id": run_a})
    t.check("a tripped run is terminal: the next call is refused too", again.status == 429 and again.code == "run_limit_exceeded", again.short())
    st = env.as_key(sb.key, "GET", f"/v1/runs/{run_a}")
    t.ev("GET /v1/runs/{id}", st.json)
    t.check("GET /v1/runs/{run_id}: tripped=true, calls counted, trip reason + limits block", st.status == 200 and st.json.get("tripped") is True and st.json.get("calls", 0) >= 5 and "max_calls_per_run" in st.json["limits"] and st.json["trip"]["limit"] == "max_calls_per_run", st.short())
    tr = env.admin("GET", "/admin/limits/runs/tripped", params={"tenant_id": sb.tenant}).json
    t.check("admin lists the tripped run (/admin/limits/runs/tripped)", any(x["subject"] == run_a for x in tr), [x["subject"] for x in tr][:5])
    t.check("audit event run_tripped recorded", bool(audit_events(env, sb.tenant, "run_tripped", run_a)), "audit")
    b = env.chat(sb.key, "mock-echo", f"uc41 {rid} b1", headers={"X-Gateway-Run-Id": run_b})
    t.check("a different run_id (set via X-Gateway-Run-Id) is unaffected", b.status == 200 and hdr(b, "x-limit-run-calls-remaining") == "3", (b.short(), hdr(b, "x-limit-run-calls-remaining")))
    t.check("calls without a run id are unaffected", env.chat(sb.key, "mock-echo", f"uc41 {rid} norun").status == 200)
    # tool-iteration breaker
    ok = env.chat(sb.key, "mock-echo", messages=tool_msgs(3, f"uc41 {rid} c3"), gateway={"run_id": run_c})
    t.check("3 tool iterations (== cap) -> 200 with iterations remaining 0", ok.status == 200 and hdr(ok, "x-limit-run-tool-iterations-remaining") == "0", (ok.short(), hdr(ok, "x-limit-run-tool-iterations-remaining")))
    over = env.chat(sb.key, "mock-echo", messages=tool_msgs(4, f"uc41 {rid} c4"), gateway={"run_id": run_c})
    t.check("4th tool round-trip (role 'tool' messages) -> 429 run_limit_exceeded limit=max_tool_iterations_per_run",
            over.status == 429 and over.code == "run_limit_exceeded" and lim_details(over).get("limit") == "max_tool_iterations_per_run", (over.short(), lim_details(over)))
    # reset
    rr = env.admin("POST", f"/admin/limits/runs/{run_a}/reset", params={"tenant_id": sb.tenant, "application_id": sb.app})
    t.check("admin reset of the run -> 200", rr.status == 200, rr.short())
    after = env.chat(sb.key, "mock-echo", f"uc41 {rid} after reset", gateway={"run_id": run_a})
    t.check("after reset the run_id works again with a fresh budget", after.status == 200 and hdr(after, "x-limit-run-calls-remaining") == "3", (after.short(), hdr(after, "x-limit-run-calls-remaining")))
    tr = env.admin("GET", "/admin/limits/runs/tripped", params={"tenant_id": sb.tenant}).json
    t.check("reset run no longer listed as tripped", all(x["subject"] != run_a for x in tr), [x["subject"] for x in tr][:5])


# ------------------------------------------------------------------ UC42
@scenario("UC42")
def uc42(env: Env, t: T):
    sb = scratch_key(env, t, "UC42")
    rid = env.run_id
    limit_policy(env, t, sb, "key", loop_max_repeats=3, loop_window_s=60, loop_max_tool_repeats=3)
    t.sent("key loop_max_repeats=3 / window 60s / loop_max_tool_repeats=3: the same body 5x, then 6 different bodies, then a tool-call ping-pong")
    t.expected("identical body: 3 ok then 429 loop_detected (kind=duplicate_request, Retry-After); varied bodies all 200; "
               "the same tool call (name+args) 3x in one conversation -> 429 loop_detected kind=tool_repeat; changed args pass")
    fresh_window(60, 15, "minute")
    same = [env.chat(sb.key, "mock-echo", f"uc42 {rid} same body") for _ in range(5)]
    t.ev("statuses of 5 identical requests", [r.status for r in same])
    t.check("first 3 identical requests succeed", all(r.status == 200 for r in same[:3]), [r.status for r in same[:3]])
    t.check("4th identical request -> 429 loop_detected", same[3].status == 429 and same[3].code == "loop_detected", same[3].short())
    d = lim_details(same[3])
    t.check("details: kind=duplicate_request, value 4 > max 3, window 60s", d.get("kind") == "duplicate_request" and d.get("value") == 4 and d.get("max") == 3 and d.get("window") == "60s", d)
    t.check("message explains the likely runaway; Retry-After set", "Identical request" in same[3].json["error"]["message"] and bool(hdr(same[3], "retry-after")), hdr(same[3], "retry-after"))
    t.check("still refused on the 5th repeat", same[4].status == 429 and same[4].code == "loop_detected", same[4].short())
    varied = [env.chat(sb.key, "mock-echo", f"uc42 {rid} varied {i} {'x' * i}") for i in range(6)]
    t.check("six varied bodies are all fine", all(r.status == 200 for r in varied), [r.status for r in varied])
    t.check("a different model with the same text is a different request (fingerprint includes the model)", env.chat(sb.key, "mock-echo-b", f"uc42 {rid} same body").status == 200)
    # tool ping-pong: same call (name + args) repeated inside one conversation
    def pingpong(n, vary=False):
        msgs = [{"role": "user", "content": f"uc42 {rid} pp{'v' if vary else ''}{n} fetch status"}]
        for i in range(n):
            args = json.dumps({"order": 77, "i": i} if vary else {"order": 77})
            msgs.append({"role": "assistant", "content": None, "tool_calls": [{"id": f"p{i}", "type": "function", "function": {"name": "get_order", "arguments": args}}]})
            msgs.append({"role": "tool", "tool_call_id": f"p{i}", "content": "pending"})
        return msgs
    ok = env.chat(sb.key, "mock-echo", messages=pingpong(2))
    t.check("same tool call twice in a conversation is tolerated", ok.status == 200, ok.short())
    pp = env.chat(sb.key, "mock-echo", messages=pingpong(3))
    t.check("same tool call 3x -> 429 loop_detected kind=tool_repeat", pp.status == 429 and pp.code == "loop_detected" and lim_details(pp).get("kind") == "tool_repeat", (pp.short(), lim_details(pp)))
    t.check("message tells the agent it is stuck in a ping-pong", "ping-pong" in pp.json["error"]["message"], pp.json["error"]["message"][:120])
    vy = env.chat(sb.key, "mock-echo", messages=pingpong(3, vary=True))
    t.check("the same tool with changing arguments (progress) is allowed", vy.status == 200, vy.short())
    log = env.log(same[0].rid)
    t.check("the first (accepted) request is logged as success", log.get("status") == "success", log.get("status"))


# ------------------------------------------------------------------ UC43
@scenario("UC43")
def uc43(env: Env, t: T):
    bad_word = f"uc43forbidden{env.run_id}"
    sb = scratch_key(env, t, "UC43", blocked_terms=[bad_word])
    good_other = env.add_key(sb.tenant, sb.app, ("app",))
    t.defer(lambda: env.revoke(good_other.key_id))
    rid, thr, cool = env.run_id, 5, 4
    limit_policy(env, t, sb, "key", consumer_breaker_threshold=thr, consumer_breaker_window_s=120, consumer_breaker_cooldown_s=cool)
    t.defer(lambda: env.admin("POST", "/admin/limits/consumers/reset", json={"tenant_id": sb.tenant, "application_id": sb.app, "api_key_id": sb.key_id}))
    t.sent(f"key consumer_breaker_threshold={thr}, cooldown {cool}s; {thr} guardrail-blocked prompts (blocked term), then a legitimate call; wait the cooldown; probe; trip again + admin reset")
    t.expected("blocked requests are rejected (4xx); after the threshold the legitimate call -> 429 consumer_circuit_open (Retry-After, cooldown_s); "
               "sibling key unaffected; admin lists the trip + audit event; after the cooldown one half-open probe succeeds and closes it; admin reset re-enables immediately")
    pre = env.chat(sb.key, "mock-echo", f"uc43 {rid} clean start")
    t.check("a clean call works before any abuse", pre.status == 200, pre.short())
    bad = [env.chat(sb.key, "mock-echo", f"uc43 {rid} please {bad_word} number {i}") for i in range(thr)]
    t.ev("statuses of blocked requests", [(r.status, r.code) for r in bad])
    t.check("abusive requests are rejected by the guardrail (4xx)", all(400 <= r.status < 500 for r in bad), [(r.status, r.code) for r in bad])
    r = env.chat(sb.key, "mock-echo", f"uc43 {rid} a perfectly legitimate request")
    t.check("legitimate call now -> 429 consumer_circuit_open", r.status == 429 and r.code == "consumer_circuit_open", r.short())
    d = lim_details(r)
    t.check("details: state=open, kind=consumer, cooldown_s; Retry-After header", d.get("state") == "open" and d.get("kind") == "consumer" and "cooldown_s" in d and bool(hdr(r, "retry-after")), (d, hdr(r, "retry-after")))
    s = env.chat(good_other.secret if hasattr(good_other, "secret") else good_other.key, "mock-echo", f"uc43 {rid} sibling is fine")
    t.check("a sibling key of the same app is unaffected (breaker is per consumer key)", s.status == 200, s.short())
    tr = env.admin("GET", "/admin/limits/consumers/tripped", params={"tenant_id": sb.tenant}).json
    t.check("GET /admin/limits/consumers/tripped lists the consumer", any(x["subject"] == f"{sb.app}/{sb.key_id}" for x in tr), [x["subject"] for x in tr][:3])
    t.check("audit event consumer_tripped recorded", bool(audit_events(env, sb.tenant, "consumer_tripped", sb.key_id)), "audit")
    # half-open probe after the cooldown
    time.sleep(cool + 1.5)
    probe = env.chat(sb.key, "mock-echo", f"uc43 {rid} probe after cooldown")
    t.check("after the cooldown a single probe request is let through and succeeds (half-open -> closed)", probe.status == 200, probe.short())
    t.check("breaker closed again: traffic flows", env.chat(sb.key, "mock-echo", f"uc43 {rid} after probe").status == 200)
    # trip again, admin reset
    for i in range(thr):
        env.chat(sb.key, "mock-echo", f"uc43 {rid} again {bad_word} {i}")
    r = env.chat(sb.key, "mock-echo", f"uc43 {rid} blocked again")
    t.check("tripping again reopens the circuit", r.status == 429 and r.code == "consumer_circuit_open", r.short())
    rr = env.admin("POST", "/admin/limits/consumers/reset", json={"tenant_id": sb.tenant, "application_id": sb.app, "api_key_id": sb.key_id})
    t.check("POST /admin/limits/consumers/reset -> 200", rr.status == 200, rr.short())
    t.check("after the admin reset the key works immediately (no waiting for the cooldown)", env.chat(sb.key, "mock-echo", f"uc43 {rid} reset ok").status == 200)
    t.check("reset trips are cleared from the active list", not [x for x in env.admin("GET", "/admin/limits/consumers/tripped", params={"tenant_id": sb.tenant}).json if x["subject"] == f"{sb.app}/{sb.key_id}"])


# ------------------------------------------------------------------ UC44
@scenario("UC44")
def uc44(env: Env, t: T):
    sb = scratch_key(env, t, "UC44")
    sib = env.add_key(sb.tenant, sb.app, ("app",))  # second key, same app
    t.defer(lambda: env.revoke(sib.key_id))
    sibkey = sib.secret if hasattr(sib, "secret") else sib.key
    app2 = f"uc44-other-{env.run_id}"
    env.admin("POST", f"/admin/tenants/{sb.tenant}/applications", json={"id": app2, "name": "uc44 other", "allowed_models": ["*"]})
    other = env.add_key(sb.tenant, app2, ("app",))
    t.defer(lambda: env.revoke(other.key_id))
    otherkey = other.secret if hasattr(other, "secret") else other.key
    adm = env.add_key(sb.tenant, sb.app, ("tenant_admin",))
    t.defer(lambda: env.revoke(adm.key_id))
    admkey = adm.secret if hasattr(adm, "secret") else adm.key
    rid = env.run_id

    def resume(kind, target, tenant=True):
        env.admin("POST", "/admin/limits/resume", json={"kind": kind, "target": target, **({"tenant_id": sb.tenant} if tenant else {})})
    for kind, target, ten in (("app", sb.app, True), ("app", app2, True), ("key", sb.key_id, True), ("global", "*", False), ("provider", "gemini", False)):
        t.defer(lambda k=kind, g=target, n=ten: resume(k, g, n))  # ALWAYS leave the instance un-paused
    t.sent("pause app -> resume; pause one key; global pause (platform admin only; tenant_admin refused) -> resume in finally; pause provider gemini on a route [gemini-flash, mock-echo]")
    t.expected("paused app/key -> 503 service_paused (Retry-After, details.kind/target/reason) while other apps/keys still work; resume restores; "
               "global pause needs platform_admin; paused provider is skipped and the router falls back; everything resumed at the end")

    def call(key, tag):
        return env.chat(key, "mock-echo", f"uc44 {rid} {tag}")
    t.check("baseline: both apps are served", call(sb.key, "base a").status == 200 and call(otherkey, "base b").status == 200)
    # app pause
    p = env.admin("POST", "/admin/limits/pause", json={"kind": "app", "target": sb.app, "tenant_id": sb.tenant, "reason": f"uc44 incident {rid}"})
    t.check("POST /admin/limits/pause kind=app -> 201", p.status == 201 and p.json["id"] == f"app:{sb.tenant}/{sb.app}", p.short())
    r = call(sb.key, "paused app")
    t.check("paused app -> 503 service_paused with the operator's reason", r.status == 503 and r.code == "service_paused" and f"uc44 incident {rid}" in r.json["error"]["message"], r.short())
    t.check("details kind=app + Retry-After header", lim_details(r).get("kind") == "app" and bool(hdr(r, "retry-after")), (lim_details(r), hdr(r, "retry-after")))
    t.check("every key of the paused app is blocked (sibling key too)", env.chat(sibkey, "mock-echo", f"uc44 {rid} sib paused").code == "service_paused")
    t.check("a different app in the same tenant still works", call(otherkey, "other during pause").status == 200)
    t.check("streaming requests get the same JSON 503 (not a hanging SSE)", env.chat(sb.key, "mock-echo", f"uc44 {rid} stream", stream=True).status == 503)
    st = env.admin("GET", "/admin/limits/status", params={"tenant_id": sb.tenant}).json
    t.check("GET /admin/limits/status lists the pause", any(x["id"] == f"app:{sb.tenant}/{sb.app}" for x in st["pauses"]), [x["id"] for x in st["pauses"]])
    rs = env.admin("POST", "/admin/limits/resume", json={"kind": "app", "target": sb.app, "tenant_id": sb.tenant})
    t.check("resume -> 200 and the app serves again", rs.status == 200 and call(sb.key, "resumed").status == 200, rs.short())
    # key pause
    env.admin("POST", "/admin/limits/pause", json={"kind": "key", "target": sb.key_id, "tenant_id": sb.tenant, "reason": "leaked key"})
    r = call(sb.key, "paused key")
    t.check("paused key -> 503 service_paused (details.kind=key)", r.status == 503 and lim_details(r).get("kind") == "key", (r.short(), lim_details(r)))
    t.check("the app's other key keeps working", env.chat(sibkey, "mock-echo", f"uc44 {rid} sib ok").status == 200)
    env.admin("POST", "/admin/limits/resume", json={"kind": "key", "target": sb.key_id, "tenant_id": sb.tenant})
    t.check("resume key -> serves again", call(sb.key, "key resumed").status == 200)
    # global pause: platform admin only
    r = env.as_key(admkey, "POST", "/admin/limits/pause", json={"kind": "global", "reason": "should not work"})
    t.check("tenant_admin cannot pause globally (403 permission_denied)", r.status == 403, r.short())
    try:
        g = env.admin("POST", "/admin/limits/pause", json={"kind": "global", "reason": f"uc44 emergency stop {rid}"})
        t.check("platform admin: global pause -> 201 and locked", g.status == 201 and g.json["locked"] is True, g.short())
        r = call(sb.key, "global")
        r2 = call(otherkey, "global other")
        t.check("global pause: every tenant/app/key -> 503 service_paused", r.code == "service_paused" and r2.code == "service_paused" and lim_details(r).get("kind") == "global", (r.short(), r2.short()))
        t.check("a tenant admin cannot resume a platform-locked pause (403)", env.as_key(admkey, "POST", "/admin/limits/resume", json={"kind": "global"}).status == 403)
    finally:
        rs = env.admin("POST", "/admin/limits/resume", json={"kind": "global", "target": "*"})
    t.check("platform admin resume -> 200, traffic restored", rs.status == 200 and call(sb.key, "post global").status == 200, rs.short())
    # provider pause -> router skips + falls back
    route = f"uc44-route-{rid}"
    rr = env.admin("PUT", f"/admin/routes/{route}", json={"alias": route, "strategy": "priority", "targets": ["gemini-flash", "mock-echo"]})
    t.defer(lambda: env.admin("DELETE", f"/admin/routes/{route}"))
    base = env.chat(sb.key, route, f"uc44 {rid} route before")
    t.ev("route before pause", {"status": base.status, "provider_model": base.gw.get("provider_model"), "attempts": base.gw.get("attempts")})
    t.check("route created and serves via its first target (gemini-flash)", rr.status == 200 and base.status == 200 and base.gw.get("alias") == "gemini-flash", base.gw)
    try:
        pp = env.admin("POST", "/admin/limits/pause", json={"kind": "provider", "target": "gemini", "reason": "uc44 provider outage"})
        t.check("platform admin pauses provider gemini -> 201", pp.status == 201, pp.short())
        r = env.chat(sb.key, route, f"uc44 {rid} route during")
        t.ev("route during provider pause", {"status": r.status, "gateway": r.gw})
        att = [(a["alias"], a["status"]) for a in env.log(r.rid).get("attempts", [])]
        t.check("request is still served - by the fallback target mock-echo", r.status == 200 and r.gw.get("provider_model") == "mock-echo", r.gw)
        t.check("the paused provider's model was skipped (no attempt on gemini-flash)", all(a[0] != "gemini-flash" for a in att) and att, att)
    finally:
        env.admin("POST", "/admin/limits/resume", json={"kind": "provider", "target": "gemini"})
    back = env.chat(sb.key, route, f"uc44 {rid} route after")
    t.check("after resume the primary target is used again", back.status == 200 and any(a["alias"] == "gemini-flash" for a in env.log(back.rid).get("attempts", [])), back.gw)
    left = env.admin("GET", "/admin/limits/pauses", params={"tenant_id": sb.tenant}).json
    allp = env.admin("GET", "/admin/limits/pauses").json
    t.check("nothing left paused: instance is clean", not [p for p in allp if p["target"] in (sb.app, app2, sb.key_id, "*", "gemini")] and not left, [p["id"] for p in allp][:5])
    t.check("pause/resume actions were audited (limits:pause / limits:resume)", bool(audit_events(env, None, "limits:pause", sb.app)) and bool(audit_events(env, None, "limits:resume", sb.app)), "audit")


# ------------------------------------------------------------------ UC45
@scenario("UC45")
def uc45(env: Env, t: T):
    sb = scratch_key(env, t, "UC45")
    rid = env.run_id
    limit_policy(env, t, sb, "app", anomaly_spike_factor=2, auto_throttle=True, auto_throttle_s=60)
    t.sent("app policy anomaly_spike_factor=2, auto_throttle=true (60 s); a fresh app (no baseline: floor of 5 calls/5 min) driven to 20+ calls in one 5-minute bucket")
    t.expected("spike detected (current > 2 x baseline) -> audit event anomaly_detected naming the app and the throttle; further calls carry X-Limit-Warning auto_throttle=active, "
               "usage shows throttled=true, and the burst beyond the throttle is refused 429 call_quota_exceeded (kind=auto_throttle)")
    fresh_window(300, 60, "5-minute bucket")
    pre = meters(env, sb)["_raw"]
    t.check("before the spike: not throttled", pre.get("throttled") is False, pre.get("throttled"))
    statuses, warns = [], []
    for i in range(20):
        r = env.chat(sb.key, "mock-echo", f"uc45 {rid} burst {i}")
        statuses.append(r.status)
        warns.append(hdr(r, "x-limit-warning") or "")
    t.ev("statuses of the first 20 burst calls", statuses)
    t.check("the spike itself is served (anomaly detection does not drop the triggering calls)", all(s == 200 for s in statuses), statuses)
    ev = audit_events(env, sb.tenant, "anomaly_detected", sb.app)
    t.ev("audit anomaly_detected", [(e["action"], e["reason"]) for e in ev][:1])
    t.check("audit event anomaly_detected recorded for the app", len(ev) >= 1 and sb.app in ev[0]["resource"], len(ev))
    t.check("event reason shows the spike vs baseline and the auto-throttle rate", bool(ev) and "calls spike" in ev[0]["reason"] and "auto-throttled to" in ev[0]["reason"], ev[0]["reason"] if ev else None)
    t.check("event decision is 'deny' and actor is the limits-enforcer", bool(ev) and ev[0]["decision"] == "deny" and ev[0]["actor"] == "limits-enforcer", (ev[0]["decision"], ev[0]["actor"]) if ev else None)
    u = meters(env, sb)["_raw"]
    t.check("GET /admin/limits/usage: throttled=true", u.get("throttled") is True, u.get("throttled"))
    after = []
    for i in range(14):
        r = env.chat(sb.key, "mock-echo", f"uc45 {rid} after {i}")
        after.append(r)
        if r.status == 429:
            break
    t.ev("statuses after detection", [r.status for r in after])
    t.check("served calls now carry X-Limit-Warning auto_throttle=active", any("auto_throttle=active" in (hdr(r, "x-limit-warning") or "") for r in after if r.status == 200), [hdr(r, "x-limit-warning") for r in after[:2]])
    th = [r for r in after if r.status == 429]
    t.check("burst beyond the throttle rate -> 429 call_quota_exceeded", bool(th) and th[0].code == "call_quota_exceeded", th[0].short() if th else [r.status for r in after])
    t.check("429 explains auto-throttle (details.kind=auto_throttle, Retry-After)", bool(th) and lim_details(th[0]).get("kind") == "auto_throttle" and bool(hdr(th[0], "retry-after")), lim_details(th[0]) if th else None)
    other = env.add_key(sb.tenant, "uc45-calm-" + rid, ("app",)) if env.admin("POST", f"/admin/tenants/{sb.tenant}/applications", json={"id": "uc45-calm-" + rid, "name": "calm", "allowed_models": ["*"]}).status == 201 else None
    if other:
        t.defer(lambda: env.revoke(other.key_id))
        c = env.chat(other.secret if hasattr(other, "secret") else other.key, "mock-echo", f"uc45 {rid} calm app")
        t.check("a calm app in the same tenant is not throttled", c.status == 200 and "auto_throttle" not in (hdr(c, "x-limit-warning") or ""), c.short())
