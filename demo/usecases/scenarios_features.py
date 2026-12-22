"""UC13-UC17, UC20, UC21: streaming, tools, templates, cost analytics, observability, SDK, agents."""
from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta

import httpx

from .common import Env, T, scenario
from .scenarios_resilience import MOCK_MODEL

WEATHER_TOOL = {"type": "function", "function": {
    "name": "get_weather", "description": "Current weather for a city",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}


def sse(env: Env, key: str, body: dict):
    """POST a streaming request; return (status, headers, parsed chunks, raw 'data:' lines, arrival times)."""
    chunks, raw, times = [], [], []
    t0 = time.monotonic()
    with env.http.stream("POST", "/v1/chat/completions", json={**body, "stream": True}, headers={"X-API-Key": key}) as r:
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            raw.append(payload)
            times.append(time.monotonic() - t0)
            if payload != "[DONE]":
                chunks.append(json.loads(payload))
        return r.status_code, r.headers, chunks, raw, times


def delta_text(chunks: list[dict]) -> str:
    return "".join((c["choices"][0]["delta"].get("content") or "") for c in chunks if c.get("choices"))


@scenario("UC13", "Streaming (SSE): incremental chunks, final usage + gateway meta, streamed PII handling")
def uc13(env: Env, t: T):
    sb = env.sandbox(t, "UC13")
    rr = env.sandbox(t, "UC13B", pii_mode="redact_restore")
    for k in (sb, rr):
        t.defer(lambda k=k: env.revoke(k.key_id))
    # The pipeline holds back a 128-char tail while streaming (so PII/blocked terms spanning chunks are
    # never emitted raw); outputs shorter than that arrive as a single chunk. Use a longer echo.
    prompt = ("Explain how an LLM gateway routes requests between providers, applies guardrails, tracks cost, "
              "enforces budgets and rate limits, caches answers and falls back when a provider is down. " * 2)
    t.sent(f"stream=true to mock-echo: a {len(prompt)}-char prompt; then a card number through a redact tenant and a redact_restore tenant")
    t.expected("many small delta chunks, last chunk has usage + gateway, then [DONE]; card redacted in-stream (restored only for redact_restore)")
    st, h, chunks, raw, _ = sse(env, sb.key, {"model": "mock-echo", "messages": [{"role": "user", "content": prompt}]})
    t.check("200 text/event-stream with gateway headers", st == 200 and "text/event-stream" in h["content-type"] and "x-gateway-provider" in h, (st, h.get("content-type")))
    deltas = [c for c in chunks if c.get("choices") and c["choices"][0]["delta"].get("content")]
    t.check("content arrives incrementally (>=5 chunks)", len(deltas) >= 5, len(deltas))
    t.check("streamed text equals the echo", delta_text(chunks) == f"Echo: {prompt}", delta_text(chunks))
    last = chunks[-1]
    t.check("final chunk carries usage + gateway meta + finish_reason", last.get("usage") and last.get("gateway") and last["choices"][0]["finish_reason"] == "stop", {k: last.get(k) for k in ("usage",)})
    t.check("stream terminated with [DONE]", raw[-1] == "[DONE]")
    t.check("log row marked stream=true", env.log(last["gateway"]["request_id"]).get("stream") is True)
    card = "My card is 4111 1111 1111 1111 please remember it"
    _, _, c1, _, _ = sse(env, sb.key, {"model": "mock-echo", "messages": [{"role": "user", "content": card}]})
    t.check("redact tenant: stream shows [CREDIT_CARD_1], never the number", "[CREDIT_CARD_1]" in delta_text(c1) and "4111" not in delta_text(c1), delta_text(c1))
    _, _, c2, _, _ = sse(env, rr.key, {"model": "mock-echo", "messages": [{"role": "user", "content": card}]})
    t.check("redact_restore tenant: card restored for the caller only", "4111 1111 1111 1111" in delta_text(c2), delta_text(c2))
    t.check("...and the stored log has no raw card", "4111" not in json.dumps(env.log(c2[-1]["gateway"]["request_id"])))


@scenario("UC14", "Tool/function calling passthrough: tool_calls returned, never executed")
def uc14(env: Env, t: T):
    sb = env.sandbox(t, "UC14")
    t.defer(lambda: env.revoke(sb.key_id))
    alias = f"uc14-notools-{env.run_id}"
    r = env.admin("POST", "/admin/models", json={"alias": alias, "context_window": 8000, **MOCK_MODEL, "capabilities": {"text": True, "tools": False}})
    assert r.status == 201, r.r.text
    t.defer(lambda: env.admin("DELETE", f"/admin/models/{alias}"))
    t.sent("prompt 'What is the weather in Paris?' + get_weather tool; same to a model without tool support; streamed variant")
    t.expected("finish_reason=tool_calls + tool_calls[0].function.name=get_weather, content null; 400 capability_not_supported on the non-tool model")
    r = env.chat(sb.key, "mock-echo", "What is the weather in Paris?", tools=[WEATHER_TOOL])
    msg = r.json["choices"][0]["message"] if r.status == 200 else {}
    tc = (msg.get("tool_calls") or [{}])[0]
    t.check("finish_reason=tool_calls", r.json["choices"][0]["finish_reason"] == "tool_calls", r.short())
    t.check("tool call returned to the caller", tc.get("function", {}).get("name") == "get_weather", tc)
    t.check("arguments are a JSON string", isinstance(json.loads(tc["function"]["arguments"]), dict), tc.get("function", {}).get("arguments"))
    t.check("no assistant text, nothing executed by the gateway (single provider attempt)", msg.get("content") in (None, "") and r.gw["attempts"] == 1, r.gw)
    _, _, ch, raw, _ = sse(env, sb.key, {"model": "mock-echo", "messages": [{"role": "user", "content": "weather in Rome?"}], "tools": [WEATHER_TOOL]})
    t.check("streamed tool_calls deltas + finish_reason=tool_calls", any(c["choices"] and c["choices"][0]["delta"].get("tool_calls") for c in ch) and ch[-1]["choices"][0]["finish_reason"] == "tool_calls")
    r = env.chat(sb.key, alias, "What is the weather in Paris?", tools=[WEATHER_TOOL])
    t.check("model without tool support -> 400 capability_not_supported", r.status == 400 and r.code == "capability_not_supported", r.short())
    r = env.chat(sb.key, "mock-echo", "no tools needed here", tools=[WEATHER_TOOL])
    t.check("tools offered but not triggered -> normal text answer", r.status == 200 and r.text.startswith("Echo:"), r.text)


@scenario("UC15", "Prompt templates: {{variables}}, versions, validation")
def uc15(env: Env, t: T):
    sb = env.sandbox(t, "UC15")
    t.defer(lambda: env.revoke(sb.key_id))
    name = "uc15-support-reply"
    v = lambda tpl: env.admin("POST", "/admin/prompt-templates", json={"name": name, "template": tpl, "tenant_id": sb.tenant})
    t1 = v("You are a {{tone}} support agent for {{company}}.").json
    t2 = v("You are a {{tone}} support agent for {{company}}. Always answer about {{topic}} using at most three short bullet points and cite the policy.").json
    t.ev("versions", {"v_old": t1["version"], "v_new": t2["version"], "variables": t2["variables"]})
    t.check("new version auto-increments and variables are detected", t2["version"] == t1["version"] + 1 and t2["variables"] == ["tone", "company", "topic"])
    t.sent(f"gateway.prompt_template={name} with variables; pinned {name}@{t1['version']}; missing variable; unknown template")
    t.expected("200 with a template span + more prompt tokens than a bare call; 400 for missing variables; 400 template_not_found")
    vars_ = {"tone": "friendly", "company": "Acme", "topic": "refunds"}
    base = env.chat(sb.key, "mock-echo", "Where is my order?")
    cur = env.chat(sb.key, "mock-echo", "Where is my order?", gateway={"prompt_template": name, "variables": vars_})
    t.check("latest template applied", cur.status == 200 and cur.json["usage"]["prompt_tokens"] > base.json["usage"]["prompt_tokens"], (base.json["usage"]["prompt_tokens"], cur.json["usage"]["prompt_tokens"]))
    sp = [s for s in env.log(cur.rid)["spans"] if s["name"] == "template"]
    t.check("log detail has a 'template' span naming the template", bool(sp) and name in str(sp[0]["attrs"]), sp[0]["attrs"] if sp else None)
    old = env.chat(sb.key, "mock-echo", "Where is my order?", gateway={"prompt_template": f"{name}@{t1['version']}", "variables": vars_})
    t.check("pinned older version renders shorter than latest", old.status == 200 and old.json["usage"]["prompt_tokens"] < cur.json["usage"]["prompt_tokens"], (old.json["usage"]["prompt_tokens"], cur.json["usage"]["prompt_tokens"]))
    r = env.chat(sb.key, "mock-echo", "Where is my order?", gateway={"prompt_template": name, "variables": {"tone": "friendly"}})
    t.check("missing variables -> 400 listing them", r.status == 400 and "company" in r.json["error"]["message"], r.json.get("error", {}).get("message"))
    r = env.chat(sb.key, "mock-echo", "hi", gateway={"prompt_template": "does-not-exist"})
    t.check("unknown template -> 400 template_not_found", r.status == 400 and r.code == "template_not_found", r.short())


@scenario("UC16", "Cost tracking and usage analytics reconcile with registry prices")
def uc16(env: Env, t: T):
    sb = env.sandbox(t, "UC16")
    t.defer(lambda: env.revoke(sb.key_id))
    start = datetime.now(UTC) - timedelta(seconds=2)
    prices = {m["alias"]: m for m in env.admin("GET", "/admin/models").json}
    aliases = ["gpt-4o-mini", "haiku", "gemini-flash", "sonnet", "mock-echo"]
    t.sent(f"3 calls each to {aliases} (15 calls), then /admin/usage/summary group_by day/model/provider/application/api_key")
    t.expected("per-call cost == tokens x registry price; every group_by total equals the client-side sums")
    mine, bad = [], 0
    for i in range(3):
        for a in aliases:
            r = env.chat(sb.key, a, f"Cost probe {i}: summarise ticket #{1000 + i} for {a} " + "detail " * (i * 10))
            u, p = r.json["usage"], prices[a]
            exp = round(u["prompt_tokens"] / 1000 * p["input_cost_per_1k"] + u["completion_tokens"] / 1000 * p["output_cost_per_1k"], 6)
            bad += abs(exp - r.gw["cost_usd"]) > 1e-9 or abs(float(r.h["x-gateway-cost-usd"]) - exp) > 1e-9
            mine.append((a, u["prompt_tokens"], u["completion_tokens"], r.gw["cost_usd"]))
    t.check("every call's cost_usd matches registry pricing (and the X-Gateway-Cost-USD header)", bad == 0, f"{bad} mismatches")
    tot_cost, tot_in, tot_out = round(sum(m[3] for m in mine), 6), sum(m[1] for m in mine), sum(m[2] for m in mine)
    t.ev("client-side totals", {"cost_usd": tot_cost, "input": tot_in, "output": tot_out, "requests": len(mine)})
    for gb in ("day", "model", "provider", "application", "api_key"):
        s = env.admin("GET", "/admin/usage/summary", params={"tenant_id": sb.tenant, "from": start.isoformat(), "group_by": gb}).json
        ok = (s["totals"]["requests"] == len(mine) and s["totals"]["input_tokens"] == tot_in and s["totals"]["output_tokens"] == tot_out
              and abs(sum(p["cost_usd"] for p in s["series"]) - tot_cost) < 1e-6 and sum(p["requests"] for p in s["series"]) == len(mine))
        t.check(f"group_by={gb}: series sums == totals == client sums", ok, [(p["key"], p["requests"]) for p in s["series"]][:6])
    s = env.admin("GET", "/admin/usage/summary", params={"tenant_id": sb.tenant, "from": start.isoformat(), "group_by": "model"}).json
    by = {p["key"]: p for p in s["series"]}
    exp5 = {a: sum(m[3] for m in mine if m[0] == a) for a in aliases}
    t.check("per-model cost reconciles", all(abs(by[a]["cost_usd"] - exp5[a]) < 1e-6 for a in aliases), {a: by[a]["cost_usd"] for a in aliases})
    t.check("free mock model costs 0; sonnet is the most expensive", by["mock-echo"]["cost_usd"] == 0 and max(by, key=lambda k: by[k]["cost_usd"]) == "sonnet")


@scenario("UC17", "Observability: request ids, client correlation id, trace spans, attempts")
def uc17(env: Env, t: T):
    sb = env.sandbox(t, "UC17")
    t.defer(lambda: env.revoke(sb.key_id))
    cid = f"uc17-trace-{env.run_id}"
    t.sent(f"call with X-Request-ID: {cid} and user='alice@tenant-app'; a failing call; health endpoints")
    t.expected("server request id in X-Request-ID, client id echoed in X-Client-Request-ID and stored; spans cover each pipeline stage")
    r = env.chat(sb.key, "demo-fallback", "trace me", headers={"X-Request-ID": cid}, user="alice-app-user")
    t.check("gateway-issued X-Request-ID (req_*) equals gateway.request_id", r.rid.startswith("req_") and r.rid == r.gw["request_id"], r.rid)
    t.check("X-Client-Request-ID echoes the caller's id", r.h.get("x-client-request-id") == cid, r.h.get("x-client-request-id"))
    d = env.log(r.rid)
    t.check("log detail stores client_request_id and a keyed hash of user_id (never the raw value)", d.get("client_request_id") == cid and str(d.get("user_id", "")).startswith("u_") and "alice-app-user" not in str(d.get("user_id")), (d.get("client_request_id"), d.get("user_id")))
    names = [s["name"] for s in d["spans"]]
    t.ev("spans", [(s["name"], round(s["duration_ms"], 2)) for s in d["spans"]])
    need = {"rbac", "rate_limit", "resolve", "validate", "budget", "guardrails_input", "pii", "guardrails_output"}  # cache_lookup only when cacheable
    t.check("span waterfall covers the pipeline stages", need <= set(names), sorted(need - set(names)))
    t.check("spans ordered by start_ms with non-negative durations", [s["start_ms"] for s in d["spans"]] == sorted(s["start_ms"] for s in d["spans"]) and all(s["duration_ms"] >= 0 for s in d["spans"]))
    t.check("attempts list shows failed primary then success", len(d["attempts"]) in (1, 2) and d["attempts"][-1]["status"] == "success", [(a["alias"], a["status"]) for a in d["attempts"]])
    e = env.chat(sb.key, "no-such-model", "x", headers={"X-Request-ID": cid + "-err"})
    t.check("errors carry request_id in the envelope and are logged", e.status == 404 and e.json["error"]["request_id"] == e.rid and env.log(e.rid).get("error_code") == "model_not_found")
    t.check("/health /ready /version respond", all(env.http.get(p).status_code == 200 for p in ("/health", "/ready", "/version")))
    t.check("X-Request-ID is never trusted as the primary key (client id can repeat)", env.chat(sb.key, "mock-echo", "again", headers={"X-Request-ID": cid}).rid != r.rid)


@scenario("UC20", "OpenAI Python SDK as a drop-in plugin (base_url swap), incl. streaming")
def uc20(env: Env, t: T):
    import openai
    sb = env.sandbox(t, "UC20")
    t.defer(lambda: env.revoke(sb.key_id))
    t.sent("openai.OpenAI(base_url=<gateway>/v1, api_key=<gateway key>): models.list, create, stream, tools, error mapping")
    t.expected("no gateway-specific client code needed; extra gateway meta available via model_extra / headers")
    cl = openai.OpenAI(base_url=env.base + "/v1", api_key=sb.key, max_retries=0)
    ids = [m.id for m in cl.models.list().data]
    t.check("client.models.list()", "fast" in ids and "mock-echo" in ids, ids)
    raw = cl.chat.completions.with_raw_response.create(model="fast", messages=[{"role": "user", "content": "SDK hello"}], extra_body={"gateway": {"tags": {"team": "demo"}}})
    c = raw.parse()
    t.check("chat.completions.create -> typed response", c.choices[0].message.content == "Echo: SDK hello" and c.usage.total_tokens > 0, c.choices[0].message.content)
    t.check("gateway meta via model_extra + headers", c.model_extra["gateway"]["provider_model"] and raw.headers.get("x-gateway-model") == c.model_extra["gateway"]["alias"], c.model_extra["gateway"]["alias"])
    parts, final = [], None
    for ch in cl.chat.completions.create(model="mock-echo", messages=[{"role": "user", "content": "stream via sdk please " * 20}], stream=True, stream_options={"include_usage": True}):
        if ch.choices and ch.choices[0].delta.content:
            parts.append(ch.choices[0].delta.content)
        if ch.usage:
            final = ch
    t.check("streaming iterator yields deltas", len(parts) >= 3 and "".join(parts).strip() == ("Echo: " + "stream via sdk please " * 20).strip(), f"{len(parts)} deltas")
    t.check("final chunk has usage + gateway meta", final is not None and final.model_extra.get("gateway"))
    tc = cl.chat.completions.create(model="mock-echo", messages=[{"role": "user", "content": "weather in Oslo"}], tools=[WEATHER_TOOL])
    t.check("tool_calls parse as SDK objects", tc.choices[0].message.tool_calls[0].function.name == "get_weather")
    try:
        openai.OpenAI(base_url=env.base + "/v1", api_key="sk-gw-wrong", max_retries=0).models.list()
        t.check("bad key raises AuthenticationError", False)
    except openai.AuthenticationError as e:
        t.check("bad key raises openai.AuthenticationError", e.status_code == 401, e.status_code)
    try:
        cl.chat.completions.create(model="nope", messages=[{"role": "user", "content": "x"}])
        t.check("unknown model raises NotFoundError", False)
    except openai.NotFoundError as e:
        t.check("unknown model raises openai.NotFoundError", e.status_code == 404, e.status_code)


@scenario("UC21", "Agent-style multi-turn tool conversation (caller executes tools)")
def uc21(env: Env, t: T):
    sb = env.sandbox(t, "UC21")
    t.defer(lambda: env.revoke(sb.key_id))
    local_tools = {"get_weather": lambda a: {"city": a.get("city", "?"), "temp_c": 18, "sky": "sunny", "contact": "ops@weather.example"}}
    msgs = [{"role": "user", "content": "What is the weather in Paris?"}]
    t.sent("agent loop: user question -> model asks for get_weather -> CALLER runs it -> tool result message -> final answer")
    t.expected("turn 1 finish_reason=tool_calls; turn 2 (assistant tool_calls + tool message) finish_reason=stop with an answer; PII in the tool result is redacted")
    turns, last = 0, None
    for turns in range(1, 4):
        # mock provider quirk: it emits a tool call whenever the last user message mentions weather AND tools
        # are offered, so the follow-up turn omits `tools` (a real model would answer from the tool result).
        r = env.chat(sb.key, "mock-echo", messages=msgs, **({"tools": [WEATHER_TOOL]} if turns == 1 else {}))
        t.check(f"turn {turns}: 200", r.status == 200, r.short())
        ch = r.json["choices"][0]
        if ch["finish_reason"] != "tool_calls":
            last = r
            break
        msgs.append({"role": "assistant", "content": None, "tool_calls": ch["message"]["tool_calls"]})
        for call in ch["message"]["tool_calls"]:
            out = local_tools[call["function"]["name"]](json.loads(call["function"]["arguments"]))
            msgs.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(out)})
        t.ev(f"turn {turns} tool_calls", [c["function"] for c in ch["message"]["tool_calls"]])
    t.check("loop ended with a final text answer in 2 turns", last is not None and turns == 2 and last.text, f"turns={turns} text={last.text if last else None}")
    t.check("history (assistant tool_calls + tool result) accepted", [m["role"] for m in msgs] == ["user", "assistant", "tool"], [m["role"] for m in msgs])
    if last is not None:
        d = env.log(last.rid)
        t.check("PII inside the tool result was redacted (pii_counts.EMAIL)", d.get("pii_counts", {}).get("EMAIL", 0) >= 1, d.get("pii_counts"))
        t.check("no raw tool-result PII in the stored log", "ops@weather.example" not in json.dumps(d))
