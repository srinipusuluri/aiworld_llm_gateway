"""UC22-UC28, UC36, UC46: routing strategies, Anthropic/embeddings/batch APIs, Bedrock, OTLP export.

Every scenario uses its own scratch tenant/app/key (via the admin API) so the shared demo key's locked
allow-list never gets in the way. Prompts are made unique per call (loop detection treats identical
repeated bodies as a runaway loop).
"""
from __future__ import annotations

import json
import math
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

from .common import Env, T, scenario


# ------------------------------------------------------------------ helpers
def scratch_route(env: Env, t: T, alias: str, strategy: str, targets: list[str], **extra) -> None:
    r = env.admin("PUT", f"/admin/routes/{alias}",
                  json={"alias": alias, "strategy": strategy, "targets": targets, **extra})
    assert r.status == 200, r.r.text
    t.defer(lambda: env.admin("DELETE", f"/admin/routes/{alias}"))


class Pool:
    """Rotating pool of keys of one sandbox app: the per-key RPM (60) would throttle bulk loops, the tenant RPM (600) will not.
    Retries a 429 rate_limit_exceeded after Retry-After (bounded)."""

    def __init__(self, env: Env, t: T, sb, n: int = 8):
        self.env, self.i = env, 0
        # the default policy limit (60 rpm per model) would throttle a 100-300 call loop; raise it for this scratch tenant
        env.make_policy(t, sb.tenant, model_alias="*", rpm_limit=5000)
        self.keys = [sb.key]
        for _ in range(n - 1):
            k = env.add_key(sb.tenant, sb.app, ("app",))
            t.defer(lambda k=k: env.revoke(k.key_id))
            self.keys.append(k.secret if hasattr(k, "secret") else k.key)

    def chat(self, model: str, content: str, **kw):
        for _ in range(3):
            self.i += 1
            r = self.env.chat(self.keys[self.i % len(self.keys)], model, content, **kw)
            if r.status == 429 and r.code == "rate_limit_exceeded":
                time.sleep(min(float(r.h.get("retry-after", 5)), 65) + 0.5)
                continue
            return r
        return r


def arm_of(env: Env, rid: str) -> str | None:
    att = env.log(rid).get("attempts") or []
    return att[-1].get("arm") if att else None


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    return dot / ((math.sqrt(sum(x * x for x in a)) or 1) * (math.sqrt(sum(y * y for y in b)) or 1))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ------------------------------------------------------------------ UC22
@scenario("UC22")
def uc22(env: Env, t: T):
    sb = env.sandbox(t, "UC22")
    t.defer(lambda: env.revoke(sb.key_id))
    pool = Pool(env, t, sb)
    n = 100
    t.sent(f"{n} calls to route 'ab-test' (weighted 70/30 mock-echo / mock-echo-b), distinct prompts")
    t.expected("both arms appear in log detail attempts[].arm ('weighted:<alias>') roughly per weights; arm matches the serving model")
    route = env.admin("GET", "/admin/routes/ab-test").json
    t.check("route ab-test is weighted 70/30", route.get("strategy") == "weighted" and route.get("weights") == {"mock-echo": 70.0, "mock-echo-b": 30.0}, route.get("weights"))
    arms, served, mismatch, statuses = Counter(), Counter(), 0, Counter()
    for i in range(n):
        r = pool.chat("ab-test", f"uc22 {env.run_id} call {i}")
        statuses[r.status] += 1
        if r.status != 200:
            continue
        arm = arm_of(env, r.rid)
        arms[arm] += 1
        served[r.gw["provider_model"]] += 1
        if arm != f"weighted:{r.gw['provider_model']}":
            mismatch += 1
    t.ev("arms (from log detail)", dict(arms))
    t.ev("served by", dict(served))
    t.check("all calls 200", statuses == {200: n}, dict(statuses))
    t.check("both arms present in the log", set(arms) == {"weighted:mock-echo", "weighted:mock-echo-b"}, dict(arms))
    pct_b = 100 * arms["weighted:mock-echo-b"] / n
    t.check("arm B share is roughly 30% (15%..45%)", 15 <= pct_b <= 45, f"{pct_b:.0f}%")
    t.check("logged arm always equals the model that served", mismatch == 0, mismatch)
    t.check("route span recorded in the request log", any(s["name"] == "route" for s in env.log(r.rid).get("spans", [])))


# ------------------------------------------------------------------ UC23
@scenario("UC23")
def uc23(env: Env, t: T):
    sb = env.sandbox(t, "UC23")
    t.defer(lambda: env.revoke(sb.key_id))
    pool = Pool(env, t, sb)
    n = 200
    t.sent(f"route 'canary-release' (10% canary): 6 calls for one user, then {n} calls for {n} distinct users")
    t.expected("same user -> always the same arm; about 10% of distinct users land on the canary (mock-echo-b)")
    route = env.admin("GET", "/admin/routes/canary-release").json
    t.check("route canary-release is canary at 10%", route.get("strategy") == "canary" and route.get("canary_percent") == 10, route.get("canary_percent"))
    for user in (f"sticky-{env.run_id}-a", f"sticky-{env.run_id}-b"):
        arms = []
        for i in range(6):
            r = pool.chat("canary-release", f"uc23 {user} turn {i}", user=user)
            arms.append(arm_of(env, r.rid))
        t.check(f"user {user[-1]}: 6 calls all on one arm", len(set(arms)) == 1 and arms[0] in ("canary", "stable"), arms)
    canary = 0
    ok = 0
    seen_arms = Counter()
    for i in range(n):
        r = pool.chat("canary-release", f"uc23 {env.run_id} hello", user=f"u-{env.run_id}-{i}")
        if r.status == 200:
            ok += 1
            canary += r.gw["provider_model"] == "mock-echo-b"
            seen_arms[r.gw["provider_model"]] += 1
    pct = 100 * canary / n
    t.ev("served by", dict(seen_arms))
    t.check("all calls 200", ok == n, ok)
    t.check("canary share is roughly 10% (3%..19%)", 3 <= pct <= 19, f"{pct:.1f}% ({canary}/{n})")
    # stickiness is stable across a second pass over some users
    users = [f"u-{env.run_id}-{i}" for i in range(0, 30)]
    first = {}
    for u in users:
        first[u] = pool.chat("canary-release", f"uc23 {env.run_id} again", user=u).gw.get("provider_model")
    second = {u: pool.chat("canary-release", f"uc23 {env.run_id} third", user=u).gw.get("provider_model") for u in users}
    t.check("30 users re-sent: every user gets the same model as before", first == second, sum(first[u] != second[u] for u in users))


# ------------------------------------------------------------------ UC24
@scenario("UC24")
def uc24(env: Env, t: T):
    sb = env.sandbox(t, "UC24")
    t.defer(lambda: env.revoke(sb.key_id))
    rr = f"uc24-rr-{env.run_id}"
    lat = f"uc24-lat-{env.run_id}"
    scratch_route(env, t, rr, "round_robin", ["mock-echo", "mock-echo-b"])
    scratch_route(env, t, lat, "latency", ["mock-echo-b", "mock-echo"])
    t.sent(f"scratch route {rr} (round_robin) x8 calls; scratch route {lat} (latency, slower model listed first) x12 calls; seeded route 'fastest' x1")
    t.expected("round_robin alternates the primary target; latency route first probes the unknown target then settles on the faster mock-echo")
    seq, arms = [], []
    for i in range(8):
        r = env.chat(sb.key, rr, f"uc24 rr {env.run_id} {i}")
        seq.append(r.gw["provider_model"])
        arms.append(arm_of(env, r.rid))
    t.ev("round_robin served by", seq)
    t.check("strictly alternates between the two targets", all(a != b for a, b in zip(seq, seq[1:])) and set(seq) == {"mock-echo", "mock-echo-b"}, seq)
    t.check("4 calls per target", Counter(seq) == {"mock-echo": 4, "mock-echo-b": 4}, dict(Counter(seq)))
    t.check("log arm is 'round_robin:<target>'", all(a and a.startswith("round_robin:") for a in arms), arms)
    seq2, arms2 = [], []
    for i in range(12):
        r = env.chat(sb.key, lat, f"uc24 lat {env.run_id} {i}")
        seq2.append(r.gw["provider_model"])
        arms2.append(arm_of(env, r.rid))
    t.ev("latency route served by", seq2)
    t.check("latency strategy logged as 'latency:<target>'", all(a and a.startswith("latency:") for a in arms2), arms2[:3])
    t.check("it learns: the last 6 calls all go to the faster mock-echo", set(seq2[-6:]) == {"mock-echo"}, seq2[-6:])
    r = env.chat(sb.key, "fastest", f"uc24 fastest {env.run_id}")
    t.check("seeded route 'fastest' serves a request with a latency arm", r.status == 200 and (arm_of(env, r.rid) or "").startswith("latency:"), (r.short(), arm_of(env, r.rid)))
    bad = env.admin("PUT", "/admin/routes/uc24-bad", json={"alias": "uc24-bad", "strategy": "weighted", "targets": ["mock-echo", "mock-echo-b"]})
    t.check("admin validation: weighted route without weights -> 400", bad.status == 400, bad.status)
    if bad.status in (200, 201):
        env.admin("DELETE", "/admin/routes/uc24-bad")


# ------------------------------------------------------------------ UC25
@scenario("UC25")
def uc25(env: Env, t: T):
    sb = env.sandbox(t, "UC25")
    t.defer(lambda: env.revoke(sb.key_id))
    h = {"x-api-key": sb.key, "anthropic-version": "2023-06-01"}
    tool = {"name": "get_weather", "description": "weather", "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}}}
    t.sent("POST /v1/messages (Anthropic wire format): plain, stream, tool_use + tool_result, bad requests; plus the official anthropic SDK if installed")
    t.expected("Anthropic-shaped message/stop_reason/usage; SSE order message_start..message_stop; tool_use block then tool_result round trip; errors as {type:error,error:{type}}")
    r = env.http.post("/v1/messages", headers=h, json={"model": "mock-echo", "max_tokens": 64, "system": "be brief",
                      "messages": [{"role": "user", "content": f"hello {env.run_id}"}]})
    j = r.json()
    t.check("200 message envelope", r.status_code == 200 and j.get("type") == "message" and j.get("role") == "assistant" and j["id"].startswith("msg_"), {k: j.get(k) for k in ("type", "role", "id")})
    t.check("content blocks + stop_reason + usage", j["content"] == [{"type": "text", "text": f"Echo: hello {env.run_id}"}] and j["stop_reason"] == "end_turn" and j["usage"]["input_tokens"] > 0, j["content"])
    t.check("gateway headers present", "x-gateway-provider" in r.headers and r.headers.get("request-id", "").startswith("req_"), dict(r.headers).get("x-gateway-provider"))
    # streaming event order
    names, text = [], ""
    with env.http.stream("POST", "/v1/messages", headers=h, json={"model": "mock-echo", "max_tokens": 64, "stream": True,
                         "messages": [{"role": "user", "content": f"a b c {env.run_id}"}]}) as sr:
        ctype = sr.headers.get("content-type", "")
        ev = None
        for line in sr.iter_lines():
            if line.startswith("event:"):
                ev = line[6:].strip()
                names.append(ev)
            elif line.startswith("data:") and ev == "content_block_delta":
                text += json.loads(line[5:])["delta"].get("text", "")
    t.ev("stream events", names[:3] + ["..."] + names[-3:])
    t.check("SSE event order", ctype.startswith("text/event-stream") and names[:2] == ["message_start", "content_block_start"] and names[-3:] == ["content_block_stop", "message_delta", "message_stop"] and set(names[2:-3]) == {"content_block_delta"}, names)
    t.check("streamed text equals the echo", text == f"Echo: a b c {env.run_id}", text)
    # tool_use round trip
    r = env.http.post("/v1/messages", headers=h, json={"model": "mock-echo", "max_tokens": 64, "tools": [tool],
                      "messages": [{"role": "user", "content": f"What is the weather in Paris? {env.run_id}"}]})
    j = r.json()
    blk = (j.get("content") or [{}])[0]
    t.check("tool_use block with stop_reason=tool_use", r.status_code == 200 and j.get("stop_reason") == "tool_use" and blk.get("type") == "tool_use" and blk.get("name") == "get_weather" and isinstance(blk.get("input"), dict), blk)
    r2 = env.http.post("/v1/messages", headers=h, json={"model": "mock-echo", "max_tokens": 64, "tools": [tool], "messages": [
        {"role": "user", "content": f"What is the weather in Paris? {env.run_id}"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": blk.get("id", "toolu_1"), "name": "get_weather", "input": blk.get("input", {})}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": blk.get("id", "toolu_1"), "content": "18C sunny"},
                                     {"type": "text", "text": "thanks, summarize"}]}]})
    t.check("tool_result turn accepted; final answer end_turn", r2.status_code == 200 and r2.json().get("stop_reason") == "end_turn", (r2.status_code, r2.text[:120]))
    # error shapes
    e1 = env.http.post("/v1/messages", json={"model": "mock-echo", "max_tokens": 5, "messages": [{"role": "user", "content": "x"}]})
    t.check("no key -> 401 authentication_error", e1.status_code == 401 and e1.json().get("type") == "error" and e1.json()["error"]["type"] == "authentication_error", e1.text[:100])
    e2 = env.http.post("/v1/messages", headers=h, json={"model": "nope-" + env.run_id, "max_tokens": 5, "messages": [{"role": "user", "content": "x"}]})
    t.check("unknown model -> 404 not_found_error", e2.status_code == 404 and e2.json()["error"]["type"] == "not_found_error", e2.text[:100])
    e3 = env.http.post("/v1/messages", headers=h, json={"model": "mock-echo"})
    t.check("missing messages -> 400 invalid_request_error", e3.status_code == 400 and e3.json()["error"]["type"] == "invalid_request_error", e3.text[:100])
    ct = env.http.post("/v1/messages/count_tokens", headers=h, json={"model": "mock-echo", "messages": [{"role": "user", "content": "hello world"}]})
    t.check("count_tokens returns input_tokens", ct.status_code == 200 and ct.json().get("input_tokens", 0) > 0, ct.text[:80])
    lg = env.log(env.http.post("/v1/messages", headers=h, json={"model": "mock-echo", "max_tokens": 8, "messages": [{"role": "user", "content": f"logged {env.run_id}"}]}).headers.get("x-request-id", ""))
    t.check("the call appears in the request log like any other", lg.get("status") == "success" and lg.get("model_alias") == "mock-echo", lg.get("status"))
    try:
        import anthropic
    except ImportError:
        t.ev("anthropic SDK", "not installed: SDK checks skipped (raw HTTP checks above cover the wire format)")
        return
    c = anthropic.Anthropic(base_url=env.base, api_key=sb.key, max_retries=0)
    m = c.messages.create(model="mock-echo", max_tokens=32, messages=[{"role": "user", "content": f"hello sdk {env.run_id}"}])
    t.check(f"anthropic SDK {anthropic.__version__}: messages.create", m.content[0].text == f"Echo: hello sdk {env.run_id}" and m.stop_reason == "end_turn", m.content[0].text)
    with c.messages.stream(model="mock-echo", max_tokens=32, messages=[{"role": "user", "content": f"x y z {env.run_id}"}]) as s:
        txt = "".join(s.text_stream)
    t.check("anthropic SDK: messages.stream text_stream", txt == f"Echo: x y z {env.run_id}", txt)
    m = c.messages.create(model="mock-echo", max_tokens=32, tools=[tool], messages=[{"role": "user", "content": f"weather? {env.run_id}"}])
    t.check("anthropic SDK: tool_use parsed", m.stop_reason == "tool_use" and m.content[0].type == "tool_use", m.stop_reason)
    try:
        c.messages.create(model="nope-" + env.run_id, max_tokens=5, messages=[{"role": "user", "content": "x"}])
        t.check("anthropic SDK: NotFoundError for unknown model", False, "no exception")
    except anthropic.NotFoundError as e:
        t.check("anthropic SDK: NotFoundError for unknown model", e.status_code == 404, e.status_code)


# ------------------------------------------------------------------ UC26
@scenario("UC26")
def uc26(env: Env, t: T):
    sb = env.sandbox(t, "UC26")
    gx = env.sandbox(t, "UC26B")
    for k in (sb, gx):
        t.defer(lambda k=k: env.revoke(k.key_id))
    rid = env.run_id

    def emb(key, inp, model="embed-mock", **kw):
        return env.as_key(key, "POST", "/v1/embeddings", json={"model": model, "input": inp, **kw})
    t.sent("POST /v1/embeddings: single/list/dimensions/base64; similar vs dissimilar sentences; email in the input twice; 2 tenants; capability mismatch both ways")
    t.expected("OpenAI-shaped list of 256-d unit vectors; cosine ranks the similar pair higher; PII redacted before provider and cache; X-Gateway-Cache miss->hit; 400 capability_not_supported both ways")
    r = emb(sb.key, f"hello world {rid}")
    j = r.json
    t.check("shape: object=list, 1 item, 256 dims, usage + gateway", r.status == 200 and j["object"] == "list" and len(j["data"]) == 1 and len(j["data"][0]["embedding"]) == 256 and j["usage"]["prompt_tokens"] > 0 and j["gateway"]["provider"] == "mock", r.short())
    norm = sum(x * x for x in j["data"][0]["embedding"])
    t.check("vector is L2-normalised", abs(norm - 1) < 1e-4, round(norm, 6))
    r = emb(sb.key, [f"a b {rid}", f"c d {rid}", f"e f {rid}"])
    t.check("list input keeps order (index 0,1,2)", [d["index"] for d in r.json["data"]] == [0, 1, 2], r.short())
    t.check("dimensions=64 honoured", len(emb(sb.key, f"dims {rid}", dimensions=64).json["data"][0]["embedding"]) == 64)
    b64 = emb(sb.key, f"b64 {rid}", encoding_format="base64").json["data"][0]["embedding"]
    t.check("encoding_format=base64 returns a string", isinstance(b64, str) and len(b64) > 100, type(b64).__name__)
    v = [d["embedding"] for d in emb(sb.key, ["the quick brown fox jumps over the lazy dog", "a quick brown fox jumped over a lazy dog", "quarterly revenue forecast for enterprise software"]).json["data"]]
    sim, dis = cosine(v[0], v[1]), cosine(v[0], v[2])
    t.check("cosine: similar pair clearly above the dissimilar pair", sim > dis + 0.2, f"{sim:.2f} vs {dis:.2f}")
    # cache
    text = [f"cache me {rid} alpha", f"cache me {rid} beta"]
    c1, c2 = emb(sb.key, text), emb(sb.key, text)
    t.check("X-Gateway-Cache: miss then hit", c1.h.get("x-gateway-cache") == "miss" and c2.h.get("x-gateway-cache") == "hit", (c1.h.get("x-gateway-cache"), c2.h.get("x-gateway-cache")))
    t.check("hit returns identical vectors and costs 0", c1.json["data"] == c2.json["data"] and c2.json["gateway"]["cost_usd"] == 0, c2.json["gateway"]["cost_usd"])
    c3 = emb(gx.key, text)
    t.check("cache is per tenant (other tenant misses)", c3.h.get("x-gateway-cache") == "miss", c3.h.get("x-gateway-cache"))
    # PII
    p1 = emb(sb.key, f"contact bob{rid}@example.com about case {rid}")
    p2 = emb(sb.key, f"contact alice{rid}@corp.org about case {rid}")
    t.check("email redacted before the provider (gateway reports EMAIL:1)", p1.status == 200 and p1.json.get("gateway", {}).get("pii_redactions") == {"EMAIL": 1}, p1.json.get("gateway", {}).get("pii_redactions"))
    t.check("different email, same redacted text -> cache hit (cache key is post-redaction)", p2.h.get("x-gateway-cache") == "hit", p2.h.get("x-gateway-cache"))
    ld = json.dumps(env.log(p1.rid))
    t.check("stored log row has no raw email", f"bob{rid}@example.com" not in ld)
    # capability mismatch both ways
    a = env.chat(sb.key, "embed-mock", "hi")
    b = emb(sb.key, "hi", model="mock-echo")
    t.check("chat on an embedding model -> 400 capability_not_supported", a.status == 400 and a.code == "capability_not_supported", a.short())
    t.check("embeddings on a chat model -> 400 capability_not_supported", b.status == 400 and b.code == "capability_not_supported", b.short())
    t.check("empty input -> 400", emb(sb.key, "").status == 400)
    t.check("257 inputs -> 400 (limit is 256)", emb(sb.key, ["x"] * 257).status == 400)
    t.check("unauthenticated -> 401", env.http.post("/v1/embeddings", json={"model": "embed-mock", "input": "x"}).status_code == 401)
    d = env.as_key(env.demo_key, "POST", "/v1/embeddings", json={"model": "embed-mock", "input": "x"})
    t.ev("demo key (locked allow-list) on embed-mock", d.short())
    f = emb(sb.key, f"fallback {rid}", model="embed-small")
    t.check("embed-small (OpenAI, no key configured) is served by the mock fallback", f.status == 200 and f.json["gateway"]["provider"] == "mock", f.short())


# ------------------------------------------------------------------ UC27
@scenario("UC27")
def uc27(env: Env, t: T):
    sb = env.sandbox(t, "UC27")
    t.defer(lambda: env.revoke(sb.key_id))
    rid = env.run_id

    def items(n, bad_at=None):
        out = [{"custom_id": f"item-{i}", "body": {"model": "mock-echo", "messages": [{"role": "user", "content": f"text {rid} {i}"}]}} for i in range(n)]
        if bad_at is not None:
            out[bad_at]["body"]["model"] = "no-such-model"
        return out
    t.sent("POST /v1/batch/chat: 6 items (item 3 uses an unknown model); stop_on_error variant; invalid batches")
    t.expected("200 with results in custom_id order, per-item status, totals succeeded=5 failed=1; stop_on_error skips the rest; duplicates / oversize -> 400")
    r = env.as_key(sb.key, "POST", "/v1/batch/chat", json={"requests": items(6, bad_at=3), "concurrency": 3})
    res = r.json.get("results", [])
    t.check("200 with 6 results in request order", r.status == 200 and [x["custom_id"] for x in res] == [f"item-{i}" for i in range(6)], r.short())
    t.check("good items carry the echo response", all(x["response"]["choices"][0]["message"]["content"] == f"Echo: text {rid} {i}" for i, x in enumerate(res) if i != 3), None)
    t.check("failed item has status=error with an error envelope, others success", res[3]["status"] == "error" and res[3]["http_status"] == 404 and res[3]["error"]["code"] == "model_not_found" and sum(x["status"] == "success" for x in res) == 5, (res[3]["status"], res[3]["http_status"]))
    tot = r.json["totals"]
    t.check("totals: total=6 succeeded=5 failed=1 skipped=0", (tot["total"], tot["succeeded"], tot["failed"], tot["skipped"]) == (6, 5, 1, 0), tot)
    t.check("totals: tokens add up (total = prompt + completion > 0)", tot["total_tokens"] == tot["prompt_tokens"] + tot["completion_tokens"] > 0, tot["total_tokens"])
    t.check("every success was logged individually (request ids resolve)", env.log(res[0]["response"]["gateway"]["request_id"]).get("status") == "success")
    r = env.as_key(sb.key, "POST", "/v1/batch/chat", json={"requests": items(5, bad_at=2), "concurrency": 1, "stop_on_error": True})
    st = [x["status"] for x in r.json.get("results", [])]
    t.ev("stop_on_error statuses", st)
    t.check("stop_on_error: items after the failure are skipped", st[:3] == ["success", "success", "error"] and all(s.startswith("skipped") for s in st[3:]), st)
    dup = items(2)
    dup[1]["custom_id"] = "item-0"
    t.check("duplicate custom_id -> 400", env.as_key(sb.key, "POST", "/v1/batch/chat", json={"requests": dup}).status == 400)
    t.check("51 items -> 400 (batch limit 50)", env.as_key(sb.key, "POST", "/v1/batch/chat", json={"requests": items(51)}).status == 400)
    t.check("empty batch -> 400/422", env.as_key(sb.key, "POST", "/v1/batch/chat", json={"requests": []}).status in (400, 422))
    pii = env.as_key(sb.key, "POST", "/v1/batch/chat", json={"requests": [{"custom_id": "p", "body": {"model": "mock-echo", "messages": [{"role": "user", "content": f"mail zed{rid}@example.com"}]}}]})
    t.check("guardrails apply per item: email redacted in the echo", f"zed{rid}@example.com" not in json.dumps(pii.json) and pii.json["results"][0]["status"] == "success", pii.short())


# ------------------------------------------------------------------ UC28
@scenario("UC28")
def uc28(env: Env, t: T):
    sb = env.sandbox(t, "UC28")
    other = env.sandbox(t, "UC28B")
    for k in (sb, other):
        t.defer(lambda k=k: env.revoke(k.key_id))
    rid = env.run_id
    reqs = [{"custom_id": f"j{i}", "body": {"model": "mock-echo", "messages": [{"role": "user", "content": f"job {rid} item {i}"}]}} for i in range(7)]
    reqs[4]["body"]["model"] = "no-such-model"
    reqs[5]["body"]["messages"][0]["content"] = f"mail yan{rid}@example.com"
    t.sent("POST /v1/batch/jobs (7 items, one bad model, one with an email), then POST .../run?limit=3 until completed; other tenant tries to read/run it")
    t.expected("status pending -> running -> completed; processed 3/3/1; counts add up; results in custom_id order; no raw PII persisted; other tenant gets 404")
    c = env.as_key(sb.key, "POST", "/v1/batch/jobs", json={"requests": reqs, "concurrency": 2})
    jid = c.json.get("id")
    t.check("201 created, status=pending, total=7", c.status == 201 and c.json["status"] == "pending" and c.json["total"] == 7, c.short())
    seen, processed = [c.json.get("status")], []
    for _ in range(6):
        r = env.as_key(sb.key, "POST", f"/v1/batch/jobs/{jid}/run", params={"limit": 3})
        seen.append(r.json.get("status"))
        processed.append(r.json.get("processed"))
        if r.json.get("status") == "completed":
            break
    t.ev("status transitions", seen)
    t.ev("processed per run", processed)
    t.check("status went pending -> running -> completed", seen[0] == "pending" and "running" in seen and seen[-1] == "completed", seen)
    t.check("slices processed 3, 3, 1", processed == [3, 3, 1], processed)
    g = env.as_key(sb.key, "GET", f"/v1/batch/jobs/{jid}")
    cn = g.json.get("counts", {})
    t.check("counts: succeeded=6 failed=1 pending=0", (cn.get("succeeded"), cn.get("failed"), cn.get("pending"), cn.get("running")) == (6, 1, 0, 0), cn)
    t.check("results in custom_id order", [x["custom_id"] for x in g.json.get("results", [])] == [f"j{i}" for i in range(7)], [x["custom_id"] for x in g.json.get("results", [])])
    t.check("the failing item recorded its error, the rest succeeded", [x["status"] for x in g.json["results"]].count("error") == 1 and g.json["results"][4]["status"] == "error", g.json["results"][4]["status"])
    t.check("raw email never persisted in the job store", f"yan{rid}@example.com" not in json.dumps(g.json))
    t.check("totals include tokens", g.json["totals"]["total_tokens"] > 0, g.json["totals"])
    again = env.as_key(sb.key, "POST", f"/v1/batch/jobs/{jid}/run", params={"limit": 3})
    t.check("re-running a completed job processes nothing", again.status == 200 and again.json.get("processed") == 0, again.json.get("processed"))
    t.check("tenant isolation: other tenant GET -> 404", env.as_key(other.key, "GET", f"/v1/batch/jobs/{jid}").status == 404)
    t.check("tenant isolation: other tenant run -> 404", env.as_key(other.key, "POST", f"/v1/batch/jobs/{jid}/run").status == 404)
    t.check("unknown job -> 404", env.as_key(sb.key, "GET", "/v1/batch/jobs/job_nope").status == 404)
    t.check("501 items -> 400 (job limit 500)", env.as_key(sb.key, "POST", "/v1/batch/jobs", json={"requests": [{"custom_id": f"x{i}", "body": {"model": "mock-echo", "messages": [{"role": "user", "content": "x"}]}} for i in range(501)]}).status == 400)


# ------------------------------------------------------------------ UC36
@scenario("UC36")
def uc36(env: Env, t: T):
    sb = env.sandbox(t, "UC36")
    t.defer(lambda: env.revoke(sb.key_id))
    t.sent("GET /admin/models, GET /admin/providers, then a chat call to 'bedrock-claude' with a scratch key")
    t.expected("REQUIRES AWS CREDENTIALS FOR A LIVE RUN (SigV4 Converse is covered by unit tests with a mocked transport). "
               "Without credentials the bedrock models exist but are disabled, and a request is refused cleanly (no 5xx crash, no leaked internals)")
    ms = {m["alias"]: m for m in env.admin("GET", "/admin/models").json}
    t.check("bedrock-claude and bedrock-llama are registered with provider=bedrock", all(a in ms and ms[a]["provider"] == "bedrock" for a in ("bedrock-claude", "bedrock-llama")), sorted(a for a in ms if a.startswith("bedrock")))
    creds = any(ms[a]["enabled"] for a in ("bedrock-claude", "bedrock-llama") if a in ms)
    t.ev("live mode", "AWS credentials ARE configured on this gateway: a live Bedrock call is possible" if creds else "no AWS credentials on this gateway: live Bedrock run NOT possible (requires AWS credentials)")
    if not creds:
        t.check("without credentials both bedrock models are disabled", all(not ms[a]["enabled"] for a in ("bedrock-claude", "bedrock-llama")), {a: ms[a]["enabled"] for a in ("bedrock-claude", "bedrock-llama")})
        r = env.chat(sb.key, "bedrock-claude", "hello bedrock")
        t.check("request to bedrock-claude is rejected cleanly (4xx/503 with an error code, never a 500)", r.status in (400, 403, 404, 422, 503) and bool(r.code) and r.code != "internal_error", r.short())
        t.check("the refusal leaks no AWS/internal detail", "aws" not in json.dumps(r.json).lower().replace("provider", "") or r.code in ("model_not_allowed", "all_providers_unavailable"), r.json.get("error", {}).get("message"))
        r2 = env.chat(sb.key, "mock-echo", f"still fine {env.run_id}")
        t.check("other models keep serving", r2.status == 200, r2.short())
    else:
        r = env.chat(sb.key, "bedrock-claude", "Say hello in one word.", max_tokens=16)
        t.check("live Bedrock call succeeds", r.status == 200 and r.gw.get("provider") == "bedrock", r.short())
    pv = {p["name"]: p for p in env.admin("GET", "/admin/providers").json}
    t.check("bedrock listed in /admin/providers with a configured flag", "bedrock" in pv and pv["bedrock"]["configured"] is creds, pv.get("bedrock", {}).get("configured"))


# ------------------------------------------------------------------ UC46 (self-starting gateway + collector)
@scenario("UC46")
def uc46(env: Env, t: T):
    received: list[dict] = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers.get("content-length", 0)))
            try:
                received.append({"path": self.path, "ctype": self.headers.get("content-type"), "json": json.loads(body)})
            except ValueError:
                received.append({"path": self.path, "json": None})
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    cport, gport = free_port(), free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", cport), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    t.defer(srv.shutdown)
    tmp = tempfile.TemporaryDirectory(prefix="uc46-")
    t.defer(tmp.cleanup)
    gw_dir = Path(__file__).resolve().parents[2] / "apps" / "gateway"
    sub_env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR")}
    sub_env.update(ENVIRONMENT="local", API_KEY_PEPPER="uc46-pepper-throwaway-0123456789",
                   JWT_SECRET="uc46-jwt-secret-throwaway-0123456789-abcdefghijklmnop",
                   DEMO_API_KEY="sk-gw-uc46-throwaway-0001", ADMIN_USERNAME="admin", ADMIN_PASSWORD="uc46-admin-pass",
                   DATABASE_URL=f"sqlite+aiosqlite:///{tmp.name}/uc46.db", AUTO_MIGRATE="true", SEED_DEMO_DATA="true",
                   OTEL_EXPORTER_OTLP_ENDPOINT=f"http://127.0.0.1:{cport}", OTEL_SERVICE_NAME="uc46-gateway")
    t.sent(f"start a private gateway (uvicorn :{gport}, temp sqlite, OTEL_EXPORTER_OTLP_ENDPOINT -> local collector :{cport}); send one chat request with a secret prompt")
    t.expected("collector receives POST /v1/traces with OTLP/JSON: resource service.name, a root span llm_gateway.request + child spans sharing the traceId; the prompt text/email never appear")
    log = open(os.path.join(tmp.name, "gateway.log"), "w")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "gateway.main:app", "--port", str(gport), "--host", "127.0.0.1", "--log-level", "warning"],
                            cwd=str(gw_dir), env=sub_env, stdout=log, stderr=subprocess.STDOUT)

    def stop():
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
        log.close()
    t.defer(stop)
    base = f"http://127.0.0.1:{gport}"
    for _ in range(120):
        if proc.poll() is not None:
            break
        try:
            if httpx.get(base + "/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    t.check("private gateway started", proc.poll() is None, f"pid {proc.pid} port {gport}")
    if proc.poll() is not None:
        return
    e2 = Env(base, "admin", "uc46-admin-pass", "sk-gw-uc46-throwaway-0001")
    sb = e2.sandbox(t, "UC46")
    secret = f"TOPSECRETPROMPT{env.run_id}"
    email = f"leak{env.run_id}@example.com"
    r = e2.chat(sb.key, "mock-echo", f"{secret} please mail {email}")
    t.check("request served by the private gateway", r.status == 200, r.short())
    for _ in range(40):
        if received:
            break
        time.sleep(0.25)
    t.check("collector received an OTLP export", len(received) >= 1, len(received))
    if not received:
        return
    got = next((x for x in received if sb.tenant in json.dumps(x["json"])), received[-1])
    t.check("POST /v1/traces with application/json", got["path"] == "/v1/traces" and "json" in (got["ctype"] or ""), (got["path"], got["ctype"]))
    p = got["json"] or {}
    rs = (p.get("resourceSpans") or [{}])[0]
    svc = {a["key"]: a["value"] for a in rs.get("resource", {}).get("attributes", [])}
    t.check("resource service.name = uc46-gateway (from OTEL_SERVICE_NAME)", svc.get("service.name") == {"stringValue": "uc46-gateway"}, svc)
    spans = (rs.get("scopeSpans") or [{}])[0].get("spans", [])
    root = spans[0] if spans else {}
    t.check("root span llm_gateway.request with 32-hex traceId / 16-hex spanId", root.get("name") == "llm_gateway.request" and len(root.get("traceId", "")) == 32 and len(root.get("spanId", "")) == 16 and "parentSpanId" not in root, {k: root.get(k) for k in ("name", "traceId", "spanId")})
    kids = spans[1:]
    t.check("child spans (pipeline stages + provider attempt) share the traceId and parent to the root", len(kids) >= 2 and all(k["traceId"] == root["traceId"] and k["parentSpanId"] == root["spanId"] for k in kids), [k["name"] for k in kids])
    t.check("a provider.attempt span is present", any(k["name"].startswith("provider.attempt") for k in kids), [k["name"] for k in kids])
    attrs = {a["key"]: next(iter(a["value"].values())) for a in root.get("attributes", [])}
    t.check("root attrs: tenant, http status, token usage", attrs.get("gateway.tenant_id") == sb.tenant and attrs.get("http.status_code") == "200" and "gen_ai.usage.input_tokens" in attrs, {k: attrs.get(k) for k in ("gateway.tenant_id", "http.status_code")})
    t.check("end >= start (nanosecond timestamps)", int(root["endTimeUnixNano"]) >= int(root["startTimeUnixNano"]) > 0)
    blob = json.dumps(received)
    t.check("the prompt text, the email and the response never appear in the exported payload", secret not in blob and email not in blob and "Echo:" not in blob, "clean" if secret not in blob else "LEAK")
    t.defer(lambda: print("   (private gateway on :%d and collector on :%d stopped)" % (gport, cport)))
