"""UC06-UC08, UC12, UC18: fallback + circuit breaker, caching, rate limits, budgets, validation."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .common import Env, T, scenario

MOCK_MODEL = {"provider": "mock", "model_id": "mock-echo", "input_cost_per_1k": 0.0,
              "output_cost_per_1k": 0.0, "enabled": True, "tags": ["private"]}


def mock_circuit(env: Env) -> dict:
    for p in env.admin("GET", "/admin/providers").json:
        if p["name"] == "mock":
            return p["circuit"]
    return {}


@scenario("UC06")
def uc06(env: Env, t: T):
    sb = env.sandbox(t, "UC06")
    t.defer(lambda: env.revoke(sb.key_id))
    before = mock_circuit(env)
    t.ev("circuit before", before)
    t.sent("route demo-fallback = [mock-fail, mock-echo]; then direct call to mock-fail")
    t.expected("fallback_used=true, attempts=2 (primary error, fallback success) with both attempts in the log; mock-fail alone -> 503")
    r = env.chat(sb.key, "demo-fallback", "uc06 hello")
    d = env.log(r.rid)
    t.check("200 served by the fallback model", r.status == 200 and r.gw["provider_model"] == "mock-echo", r.gw)
    t.check("fallback_used=true", r.gw.get("fallback_used") is True)
    closed = before.get("state") == "closed"
    t.check("attempts=2 (primary failed, fallback served)" if closed else "attempts is 1 (primary skipped by breaker) or 2 (half-open probe)",
            r.gw.get("attempts") == 2 if closed else r.gw.get("attempts") in (1, 2), r.gw.get("attempts"))
    t.ev("attempts in log", [(a["alias"], a["status"], a["error_code"]) for a in d.get("attempts", [])])
    t.check("log detail records failed + successful attempt", [a["status"] for a in d.get("attempts", [])][-1:] == ["success"] and (d["attempts"][0]["status"] == "error" or len(d["attempts"]) == 1))
    t.check("route still serves traffic afterwards", env.chat(sb.key, "demo-fallback", "uc06 again").status == 200)
    r = env.chat(sb.key, "mock-fail", "uc06 direct")
    t.check("a single-target alias with no fallback -> 503 all_providers_unavailable", r.status == 503 and r.code == "all_providers_unavailable", r.short())


@scenario("UC35")
def uc35(env: Env, t: T):
    sb = env.sandbox(t, "UC35")
    t.defer(lambda: env.revoke(sb.key_id))
    before = mock_circuit(env)
    t.ev("circuit before", before)
    t.sent("repeated calls to demo-fallback (primary mock-fail always errors); watch /admin/providers")
    t.expected("after 5 failures in 60s the breaker opens (primary skipped, attempts=1); state visible in /admin/providers; "
               "the tripped marker lingers ~1h as half_open until a probe succeeds")
    if before.get("state") == "closed":
        r = env.chat(sb.key, "demo-fallback", "uc35 nofallback", gateway={"fallback": False})
        t.check("gateway.fallback=false surfaces the primary's error (5xx) instead of falling back", r.status >= 500, r.short())
    else:
        t.ev("skipped fallback=false check", "breaker already open/half-open from an earlier run; re-run after ~1h")
    states, attempts = [], []
    for i in range(8):  # distinct prompts: identical repeats trip loop detection (UC42)
        r = env.chat(sb.key, "demo-fallback", f"uc35 more {i}")
        attempts.append(r.gw.get("attempts"))
        states.append(mock_circuit(env).get("state"))
    t.ev("circuit state after each call", states)
    t.ev("attempts per call", attempts)
    c = mock_circuit(env)
    t.check("circuit breaker opened after repeated failures", c.get("state") in ("open", "half_open") and "open" in states, c)
    t.check("once open the failing primary is skipped (attempts=1) yet traffic is still served", 1 in attempts[-3:], attempts)


@scenario("UC07")
def uc07(env: Env, t: T):
    sb = env.sandbox(t, "UC07")
    t.defer(lambda: env.revoke(sb.key_id))
    prompt = f"What is the capital of France? [uc07-{env.run_id}]"
    t.sent(f"3x identical temperature=0 call to 'fast' ({prompt!r}); 1 call at temperature 0.7; same body from tenant acme")
    t.expected("1st X-Gateway-Cache: miss (cost>0); 2nd: hit, cost 0, attempts 0; temp 0.7 not cached; other tenant miss")
    a = env.chat(sb.key, "fast", prompt, temperature=0)
    b = env.chat(sb.key, "fast", prompt, temperature=0)
    t.check("1st call is a miss with cost > 0", a.h.get("x-gateway-cache") == "miss" and a.gw["cost_usd"] > 0, (a.h.get("x-gateway-cache"), a.gw["cost_usd"]))
    t.check("2nd call X-Gateway-Cache: hit", b.h.get("x-gateway-cache") == "hit", b.h.get("x-gateway-cache"))
    t.check("hit: cost 0, cache_hit=true, attempts=0", b.gw["cost_usd"] == 0 and b.gw["cache_hit"] is True and b.gw["attempts"] == 0, b.gw)
    t.check("same content, different request id", a.text == b.text and a.rid != b.rid)
    t.check("hit is logged with cache_hit=true", env.log(b.rid).get("cache_hit") is True)
    c = env.chat(sb.key, "fast", prompt, temperature=0.7)
    t.check("temperature 0.7 is not cacheable", c.h.get("x-gateway-cache") == "miss")
    o = env.chat(env.demo_key, "fast", prompt, temperature=0)
    t.check("a different tenant never shares the entry (miss)", o.h.get("x-gateway-cache") == "miss", o.h.get("x-gateway-cache"))
    o2 = env.chat(env.demo_key, "fast", prompt, temperature=0)
    t.check("...but gets its own entry afterwards (hit)", o2.h.get("x-gateway-cache") == "hit")


@scenario("UC08")
def uc08(env: Env, t: T):
    sb = env.sandbox(t, "UC08", unique_app=True)
    t.defer(lambda: env.revoke(sb.key_id))
    env.make_policy(t, sb.tenant, model_alias="*", rpm_limit=3)
    t.sent("policy rpm_limit=3 on the sandbox tenant, then up to 10 rapid calls to mock-echo")
    t.expected("<=3 succeed, then 429 rate_limit_exceeded with Retry-After + X-RateLimit-Limit=3, Remaining=0")
    statuses, last_ok, limited = [], None, None
    for i in range(10):
        r = env.chat(sb.key, "mock-echo", f"ping {i}")
        statuses.append(r.status)
        if r.status == 200:
            last_ok = r
        else:
            limited = r
            break
    t.ev("statuses", statuses)
    t.check("a 429 was returned", limited is not None and limited.status == 429, statuses)
    t.check("at most 3 requests succeeded first", statuses.count(200) <= 3 and statuses.count(200) >= 1, statuses.count(200))
    if limited is not None:
        t.check("code rate_limit_exceeded", limited.code == "rate_limit_exceeded", limited.code)
        t.check("Retry-After header is a positive int", limited.h.get("retry-after", "0").isdigit() and int(limited.h["retry-after"]) > 0, limited.h.get("retry-after"))
        t.check("X-RateLimit-Limit=3 and Remaining=0", limited.h.get("x-ratelimit-limit") == "3" and limited.h.get("x-ratelimit-remaining") == "0", (limited.h.get("x-ratelimit-limit"), limited.h.get("x-ratelimit-remaining")))
        t.check("429 logged as error with error_code", env.log(limited.rid).get("error_code") == "rate_limit_exceeded")
    if last_ok is not None:
        t.ev("X-RateLimit on last success", {k: v for k, v in last_ok.h.items() if k.startswith("x-ratelimit")})


@scenario("UC12")
def uc12(env: Env, t: T):
    sb = env.sandbox(t, "UC12", unique_app=True)
    t.defer(lambda: env.revoke(sb.key_id))
    start = datetime.now(UTC) - timedelta(seconds=2)
    env.make_policy(t, sb.tenant, application_id=sb.app, model_alias="*", daily_token_budget=120)
    t.sent("policy daily_token_budget=120 for the app; calls with max_tokens=20 until the gateway refuses")
    t.expected("a handful succeed, then 429 quota_exceeded (+Retry-After); usage summary tokens == sum of successful calls")
    ok, tokens, refused = 0, 0, None
    for i in range(25):  # distinct prompts: identical repeats trip loop detection (UC42)
        r = env.chat(sb.key, "mock-echo", f"budget probe {i}", max_tokens=20)
        if r.status == 200:
            ok += 1
            tokens += r.json["usage"]["total_tokens"]
        else:
            refused = r
            break
    t.ev("successful calls / tokens", {"calls": ok, "tokens": tokens})
    t.check("quota_exceeded after N calls", refused is not None and refused.status == 429 and refused.code == "quota_exceeded", refused.short() if refused else "never refused")
    t.check("Retry-After present", bool(refused and refused.h.get("retry-after")))
    s = env.admin("GET", "/admin/usage/summary", params={"tenant_id": sb.tenant, "application_id": sb.app, "from": start.isoformat(), "group_by": "day"}).json
    tot = s["totals"]
    t.check("usage summary tokens == sum of successful calls", tot["input_tokens"] + tot["output_tokens"] == tokens, tot)
    t.check("usage summary counts the refused call as an error", tot["requests"] == ok + 1 and tot["errors"] == 1, (tot["requests"], tot["errors"]))
    eff = env.admin("GET", "/admin/policies/effective", params={"tenant_id": sb.tenant, "application_id": sb.app, "alias": "mock-echo"}).json
    t.check("effective policy exposes the budget", eff.get("daily_token_budget") == 120, eff.get("daily_token_budget"))


@scenario("UC18")
def uc18(env: Env, t: T):
    sb = env.sandbox(t, "UC18")
    t.defer(lambda: env.revoke(sb.key_id))
    alias = f"uc18-tiny-{env.run_id}"
    r = env.admin("POST", "/admin/models", json={"alias": alias, "context_window": 200, "max_output_tokens": 64, **MOCK_MODEL})
    assert r.status == 201, r.r.text
    t.defer(lambda: env.admin("DELETE", f"/admin/models/{alias}"))
    t.sent(f"scratch model {alias} (context_window=200): a 4000-char prompt, a short prompt, and an image part sent to a text-only model")
    t.expected("400 context_length_exceeded for the long prompt (no tokens spent); short prompt OK; image -> 400 capability_not_supported")
    r = env.chat(sb.key, alias, "lorem ipsum " * 350)
    t.check("oversized prompt -> 400 context_length_exceeded", r.status == 400 and r.code == "context_length_exceeded", r.short())
    d = env.log(r.rid)
    t.check("logged as error with zero tokens and no provider call", d.get("status") == "error" and d["input_tokens"] == 0 and d.get("provider") is None, (d.get("status"), d.get("input_tokens"), d.get("provider")))
    t.check("short prompt fits", env.chat(sb.key, alias, "hi").status == 200)
    r = env.chat(sb.key, "mock-echo", messages=[{"role": "user", "content": [
        {"type": "text", "text": "what is in this picture?"},
        {"type": "image_url", "image_url": {"url": "https://example.com/cat.png"}}]}])
    t.check("image to a text-only model -> 400 capability_not_supported", r.status == 400 and r.code == "capability_not_supported", r.short())
