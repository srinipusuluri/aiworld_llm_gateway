"""UC53-UC54: JSON Schema response validation with auto-repair, and same-provider retry with backoff.

Both use the deterministic mock provider through scratch model aliases created per run:
  mock-json   replies invalid output until the gateway has re-asked it enough times ([bad=N] in the prompt)
  mock-flaky  fails the first N calls for a prompt ([flaky=N], [status=429|408|400|503], [retry_after=S])
Prompts carry the run id so loop detection and the response cache never see two identical bodies.
"""
from __future__ import annotations

import json
import time

from .common import Env, T, scenario
from .scenarios_resilience import MOCK_MODEL

SCHEMA = {"type": "object", "required": ["name", "age"], "additionalProperties": False,
          "properties": {"name": {"type": "string", "minLength": 1},
                         "age": {"type": "integer", "minimum": 0}}}
PLACEHOLDER = "plain-model"


def _model(env: Env, t: T, tag: str, model_id: str) -> str:
    alias = f"{tag}-{model_id.removeprefix('mock-')}-{env.run_id}"
    r = env.admin("POST", "/admin/models", json={
        **MOCK_MODEL, "alias": alias, "model_id": model_id, "context_window": 8000,
        "capabilities": {"text": True, "streaming": True, "json_mode": True}})
    assert r.status == 201, r.r.text
    t.defer(lambda: env.admin("DELETE", f"/admin/models/{alias}"))
    return alias


def _put_guard(env: Env, sb, **fields) -> None:
    r = env.admin("PUT", f"/admin/tenants/{sb.tenant}/guardrails",
                  json={"pii_mode": "redact", **fields})
    assert r.status == 200, r.r.text


def _log_attempts(env: Env, rid: str) -> list[tuple]:
    d = env.log(rid)
    return [(a["alias"], a["status"], a["error_code"], a.get("retry"), a.get("backoff_ms"))
            for a in d.get("attempts", [])]


@scenario("UC53", "JSON Schema response validation with auto-repair")
def uc53(env: Env, t: T):
    sb = env.sandbox(t, "UC53")
    t.defer(lambda: env.revoke(sb.key_id))
    alias = _model(env, t, "uc53", "mock-json")
    tag = env.run_id
    gw = {"response_schema": SCHEMA, "max_repairs": 2}
    t.sent("mock-json replies with prose first, wrong-typed JSON second, valid JSON third; "
           "gateway.response_schema + max_repairs=2, then max_repairs=1 / on_validation_fail=pass / "
           "OpenAI response_format / tenant policy / stream=true")
    t.expected("repaired after the re-asks (attempts 2-3, outcome 'repaired'); 502 response_validation_failed when "
               "repairs run out; 'pass' returns raw output; policy schema applies with no per-request schema; "
               "explicit schema + stream is rejected 400")

    sample_req = {"model": alias, "messages": [{"role": "user", "content": f"Give me a person record [{tag}-a] [bad=1]"}],
                  "gateway": gw}
    r = env.as_key(sb.key, "POST", "/v1/chat/completions", json=sample_req)
    v = r.gw.get("validation") or {}
    t.check("200 with valid JSON after one re-ask", r.status == 200 and json.loads(r.text) == {"name": "Ada", "age": 36}, r.text)
    t.check("validation outcome 'repaired', 1 repair", v.get("outcome") == "repaired" and v.get("repairs") == 1, v)
    t.check("two model calls, usage summed", r.gw.get("attempts") == 2 and r.json["usage"]["total_tokens"] > 0, r.gw.get("attempts"))
    d = env.log(r.rid)
    t.check("log carries validation flag + span", "validation:repaired" in d["guardrail_flags"]
            and any(s["name"] == "validation" for s in d["spans"]), d["guardrail_flags"])
    t.ev("sample_request", sample_req)
    t.ev("sample_response", r.json)

    r = env.chat(sb.key, alias, f"person [{tag}-b] [bad=2]", gateway=gw)
    t.check("two repairs (prose -> wrong type -> valid)", r.status == 200 and r.gw["validation"]["repairs"] == 2, r.gw.get("validation"))

    r = env.chat(sb.key, alias, f"person [{tag}-c] [bad=3]", gateway={**gw, "max_repairs": 1})
    t.check("repairs exhausted -> 502 response_validation_failed envelope", r.status == 502 and r.code == "response_validation_failed", r.short())
    t.ev("failure envelope", r.json)
    t.check("envelope names the violated path", "$.age" in r.json["error"]["message"], r.json["error"]["message"])
    t.check("failure logged as error with validation:failed", env.log(r.rid)["error_code"] == "response_validation_failed"
            and "validation:failed" in env.log(r.rid)["guardrail_flags"])

    r = env.chat(sb.key, alias, f"person [{tag}-d] [bad=3]", gateway={**gw, "max_repairs": 0, "on_validation_fail": "pass"})
    t.check("on_validation_fail=pass returns the raw reply", r.status == 200 and r.gw["validation"]["outcome"] == "failed_passed"
            and r.text.startswith("Sure"), r.gw.get("validation"))

    rf = {"type": "json_schema", "json_schema": {"name": "person", "schema": SCHEMA, "strict": True}}
    r = env.chat(sb.key, alias, f"person [{tag}-e]", response_format=rf)
    t.check("OpenAI response_format json_schema is enforced + repaired (policy default 1 repair)",
            r.status == 200 and r.gw["validation"]["source"] == "response_format" and r.gw["validation"]["outcome"] == "repaired",
            r.gw.get("validation"))

    _put_guard(env, sb, response_validation={"enabled": True, "json_schema": SCHEMA, "max_repairs": 0})
    r = env.chat(sb.key, alias, f"person [{tag}-f]")
    t.check("tenant policy schema applies without any per-request schema (0 repairs -> 502)",
            r.status == 502 and r.code == "response_validation_failed", r.short())
    r = env.chat(sb.key, alias, f"person [{tag}-g]", gateway={"max_repairs": 1})
    t.check("request max_repairs overrides the policy", r.status == 200 and r.gw["validation"]["source"] == "policy", r.gw.get("validation"))

    r = env.chat(sb.key, alias, f"person [{tag}-h]", gateway=gw, stream=True)
    t.check("gateway.response_schema + stream=true is rejected 400 (validation is non-stream only)",
            r.status == 400 and r.code == "invalid_request", r.short())
    r = env.chat(sb.key, alias, f"person [{tag}-i]", stream=True)
    t.check("policy-level validation is skipped for streams and says so in the log",
            r.status == 200 and "validation:skipped_stream" in env.log(r.rid)["guardrail_flags"], r.short())


@scenario("UC54", "Retry with backoff, jitter and Retry-After")
def uc54(env: Env, t: T):
    retry = {"max_attempts": 3, "base_ms": 100, "max_ms": 400, "jitter": True}
    sb = env.sandbox(t, "UC54", extra_guard={"retry": retry})
    t.defer(lambda: env.revoke(sb.key_id))
    env.make_policy(t, sb.tenant, model_alias="*", rpm_limit=5000)
    flaky = _model(env, t, "uc54", "mock-flaky")
    tag = env.run_id
    t.sent(f"retry policy {retry}; mock-flaky fails [flaky=N] times with 503 / 429+Retry-After / 400")
    t.expected("same provider retried with growing backoff and success without fallback; Retry-After honored; "
               "400 never retried; fallback only after retries are used up; stream retried before first byte")

    sample_req = {"model": flaky, "messages": [{"role": "user", "content": f"hello [{tag}-a] [flaky=2]"}]}
    t0 = time.time()
    r = env.as_key(sb.key, "POST", "/v1/chat/completions", json=sample_req)
    dt = time.time() - t0
    t.check("served after 2 transient 503s without fallback", r.status == 200 and r.gw["fallback_used"] is False
            and r.gw["attempts"] == 3, r.gw)
    att = _log_attempts(env, r.rid)
    t.ev("attempts (alias, status, code, retry, backoff_ms)", att)
    t.check("log shows error, error, success on the same alias with retry 0,1,2",
            [a[1] for a in att] == ["error", "error", "success"] and [a[3] for a in att] == [0, 1, 2], att)
    bo = [a[4] for a in att[:2]]
    t.check("backoff grows (jittered within [base/2, base] then [base, 2*base])",
            50 <= bo[0] <= 100 and 100 <= bo[1] <= 200, bo)
    t.check("wall time includes the waits", dt >= (bo[0] + bo[1]) / 1000, f"{dt:.2f}s")
    t.ev("sample_request", sample_req)
    t.ev("sample_response", r.json)

    t0 = time.time()
    r = env.chat(sb.key, flaky, f"rate [{tag}-b] [flaky=1] [status=429] [retry_after=1]")
    dt = time.time() - t0
    att = _log_attempts(env, r.rid)
    t.check("429 retried after honoring Retry-After: 1", r.status == 200 and dt >= 1.0 and att[0][4] >= 1000, f"{dt:.2f}s {att}")

    r = env.chat(sb.key, flaky, f"bad [{tag}-c] [flaky=5] [status=400]")
    t.check("non-retryable 4xx is never retried (1 attempt)", r.status >= 400 and len(_log_attempts(env, r.rid)) == 1,
            (r.short(), _log_attempts(env, r.rid)))

    rid_route = f"uc54-route-{env.run_id}"
    rr = env.admin("PUT", f"/admin/routes/{rid_route}", json={"alias": rid_route, "targets": [flaky, "mock-echo"]})
    assert rr.status in (200, 201), rr.r.text
    t.defer(lambda: env.admin("DELETE", f"/admin/routes/{rid_route}"))
    r = env.chat(sb.key, rid_route, f"fb [{tag}-d] [flaky=9]")
    att = _log_attempts(env, r.rid)
    t.check("retries exhausted on the primary, THEN the fallback serves it", r.status == 200 and r.gw["fallback_used"] is True
            and att[-1][0] == "mock-echo" and sum(1 for a in att if a[0] == flaky) >= 2, att)
    t.ev("fallback attempts", att)
    r = env.chat(sb.key, flaky, f"fb2 [{tag}-e] [flaky=1]", gateway={"fallback": False})
    t.check("retry works even with gateway.fallback=false", r.status == 200, r.short())

    r = env.chat(sb.key, flaky, f"stream [{tag}-f] [flaky=1]", stream=True)
    att = _log_attempts(env, r.rid)
    t.check("stream: retried before the first byte, then streams", r.status == 200 and "[DONE]" in r.r.text
            and [a[1] for a in att] == ["error", "success"], att)

    r = env.chat(sb.key, flaky, f"exhaust [{tag}-g] [flaky=9]")
    t.check("a persistently failing provider surfaces 503 after max_attempts, bounded", r.status == 503
            and len(_log_attempts(env, r.rid)) <= 3, (r.short(), len(_log_attempts(env, r.rid))))

    env.admin("PUT", f"/admin/tenants/{sb.tenant}/guardrails", json={})
    r = env.chat(sb.key, flaky, f"noretry [{tag}-h] [flaky=1]")
    t.check("without a retry policy the first 503 is final (backward compatible)", r.status >= 500, r.short())
