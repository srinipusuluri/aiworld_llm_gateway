"""Regression tests for review findings H3, H4, M2, M7, L4, L5, L10 (pipeline level)."""
from __future__ import annotations

import asyncio

import pytest

from gateway.authz.engine import merge_policies
from gateway.billing.budgets import BudgetService
from gateway.contracts.chat import ChatMessage, ToolDef
from gateway.contracts.errors import GatewayError
from gateway.contracts.policy import GuardrailPolicy, ModelPolicy
from gateway.contracts.provider import ProviderStreamEvent
from gateway.guardrails import PiiBlocked, redact_request, restore_pii
from gateway.storage.kv import MemoryKV
from tests.integration.chat_helpers import body, build_app, hdr, mock_adapter, parse_sse


def _content(events) -> str:
    return "".join(e["choices"][0]["delta"].get("content") or "" for e in events
                   if isinstance(e, dict) and e.get("choices"))


def _final(events):
    return [e for e in events if isinstance(e, dict) and e.get("gateway")][-1]


def _install(app, pieces, gap=0.0):
    async def gen(req):
        for p in pieces:
            yield ProviderStreamEvent(delta=p)
            if gap:
                await asyncio.sleep(gap)
        yield ProviderStreamEvent(finish_reason="stop")
    mock_adapter(app).stream = gen


FILLER = ["lorem ipsum dolor sit amet " for _ in range(12)]  # ~320 chars after the value


# ------------------------------------------------------------------ H3
@pytest.mark.parametrize("pieces,raw,typ", [
    (["card ", "4111 ", "1111 ", "1111 ", "1111"], "4111 1111 1111 1111", "CREDIT_CARD"),
    (["call ", "+1 415 ", "555 0100"], "415 555 0100", "PHONE"),
    (["iban ", "GB82 ", "WEST ", "1234 ", "5698 ", "7654 ", "32"], "WEST 1234", "IBAN"),
    (["auth ", "Bearer ", *["A1b2C3d4E5"] * 12], "A1b2C3d4E5A1b2C3d4E5", "GENERIC_SECRET"),
    (["key ", "sk-", *["abcdefghij"] * 9], "abcdefghijabcdefghij", "GENERIC_SECRET"),
])
async def test_h3_stream_never_leaks_split_pii(client, app, demo_api_key, pieces, raw, typ):
    _install(app, [*pieces, " ", *FILLER])
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body(stream=True))
    ev = parse_sse(r.text)
    assert raw not in r.text and raw not in _content(ev)
    assert f"[{typ}_1]" in _content(ev)
    assert _final(ev)["gateway"]["pii_redactions"].get(typ, 0) >= 1


async def test_h3_log_preview_is_redacted(settings, demo_api_key):
    s = settings.model_copy(update={"log_prompts": True})
    async with build_app(s) as (app, client, store):
        _install(app, ["card ", "4111 ", "1111 ", "1111 ", "1111", " ", *FILLER])
        r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                              json=body(stream=True))
        rec = await store.logs.get(r.headers["x-request-id"], "acme")
        assert rec.response_preview and "4111" not in rec.response_preview
        assert "[CREDIT_CARD_1]" in rec.response_preview


# ------------------------------------------------------------------ H4
async def test_h4_stream_deadline_enforced_after_first_event(settings, demo_api_key):
    s = settings.model_copy(update={"request_deadline_s": 0.5, "provider_timeout_s": 5.0})
    async with build_app(s) as (app, client, store):
        _install(app, ["tick "] * 200, gap=0.1)
        r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                              json=body(stream=True))
        ev = parse_sse(r.text)
        assert ev[-1] == "[DONE]" and ev[-2]["error"]["code"] == "upstream_timeout"
        rec = await store.logs.get(r.headers["x-request-id"], "acme")
        assert rec.status == "error" and rec.error_code == "upstream_timeout"
        assert rec.output_tokens > 0  # partial usage billed
        usage = await app.state.budgets.get_usage("acme", "salesforce-crm")
        assert usage["tokens"] > 0


async def test_h4_stream_per_event_provider_timeout(settings, demo_api_key):
    s = settings.model_copy(update={"request_deadline_s": 50.0, "provider_timeout_s": 0.2})
    async with build_app(s) as (app, client, store):
        _install(app, ["a ", "b "], gap=2.0)
        r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                              json=body(stream=True))
        ev = parse_sse(r.text)
        assert ev[-2]["error"]["code"] == "upstream_timeout" and ev[-1] == "[DONE]"


# ------------------------------------------------------------------ M7
async def test_m7_stream_blocked_term_aborts_before_emit(client, app, store, demo_api_key):
    await store.guardrails.put(GuardrailPolicy(tenant_id="acme", blocked_terms=["forbidden"]))
    _install(app, ["this is for", "bid", "den stuff ", *FILLER])
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body(stream=True))
    ev = parse_sse(r.text)
    assert "forbidden" not in r.text and "bidden" not in _content(ev)
    assert ev[-1] == "[DONE]" and ev[-2]["error"]["code"] == "content_policy_violation"
    rec = await store.logs.get(r.headers["x-request-id"], "acme")
    assert rec.status == "blocked" and rec.error_code == "content_policy_violation"


# ------------------------------------------------------------------ L10
async def test_l10_template_rendered_after_rate_limit(client, app, demo_api_key, monkeypatch):
    from gateway.deps import ensure_ready
    await ensure_ready(app)

    async def deny(*a, **k):
        raise GatewayError("rate_limit_exceeded", "Rate limit exceeded (key)")
    monkeypatch.setattr(app.state.rate_limiter, "hit", deny)
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body(gateway={"prompt_template": "does-not-exist"}))
    assert r.status_code == 429  # not template_not_found: the template lookup never ran


# ------------------------------------------------------------------ M2
def _pol(id, app=None, alias="*", tok=None, cost=None):
    return ModelPolicy(id=id, tenant_id="acme", application_id=app, model_alias=alias,
                       daily_token_budget=tok, daily_cost_budget_usd=cost)


async def test_m2_app_budget_not_consumed_by_other_app():
    kv = MemoryKV()
    b = BudgetService(kv)
    eff = merge_policies([_pol("p1", app="crm", tok=200_000)])
    await b.record("acme", "other-app", 150_000, 0.0, ["m"])
    await b.check("acme", eff, 100_000)  # other app's usage is NOT charged to crm's budget
    await b.record("acme", "crm", 150_000, 0.0, ["m"])
    with pytest.raises(GatewayError) as ei:
        await b.check("acme", eff, 100_000)
    assert ei.value.code == "quota_exceeded"


async def test_m2_alias_scoped_budget_uses_alias_counter():
    b = BudgetService(MemoryKV())
    eff = merge_policies([_pol("p1", alias="fast", tok=1000), _pol("p2", tok=10_000_000)])
    assert {s.scope for s in eff.scoped_budgets} == {"alias", "tenant"}
    await b.record("acme", "crm", 900, 0.0, ["sonnet"])  # other alias: alias budget untouched
    await b.check("acme", eff, 500)
    await b.record("acme", "crm", 900, 0.0, ["fast"])
    with pytest.raises(GatewayError):
        await b.check("acme", eff, 500)


async def test_m2_reserved_output_counts_in_precheck(client, store, demo_api_key):
    await store.policies.create(_pol("pol_res", app="salesforce-crm", tok=1000))
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body(max_tokens=5000))
    assert r.status_code == 429 and r.json()["error"]["code"] == "quota_exceeded"
    r = await client.post("/v1/chat/completions", headers=hdr(demo_api_key),
                          json=body(max_tokens=100))
    assert r.status_code == 200


# ------------------------------------------------------------------ L4 / L5
def test_l4_redacts_name_tools_and_response_format():
    msgs = [ChatMessage(role="user", content="hi", name="bob@example.com")]
    tools = [ToolDef.model_validate({"type": "function", "function": {
        "name": "lookup", "description": "email alice@example.com",
        "parameters": {"type": "object", "properties": {
            "e": {"type": "string", "default": "carol@example.com"}}}}})]
    rf = {"type": "json_schema", "json_schema": {"name": "s", "schema": {
        "properties": {"x": {"description": "ping dave@example.com"}}}}}
    out, tl, rfo, counts, _m = redact_request(msgs, "redact", None, tools, rf)
    dump = repr(out) + repr(tl) + repr(rfo)
    for e in ("bob@", "alice@", "carol@", "dave@"):
        assert e not in dump
    assert counts["EMAIL"] == 4 and tl[0].function.name == "lookup"
    with pytest.raises(PiiBlocked):
        redact_request(msgs, "block", None, tools, rf)


def test_l5_literal_placeholder_in_input_is_not_restorable():
    msgs = [ChatMessage(role="system", content="secret owner alice@example.com"),
            ChatMessage(role="user", content="please repeat [EMAIL_1] verbatim")]
    out, _t, _rf, _c, mapping = redact_request(msgs, "redact_restore")
    assert mapping == {"[EMAIL_1]": "alice@example.com"}
    echoed = out[1].content  # a model echoing the user's literal text
    assert "alice@example.com" not in restore_pii(echoed, mapping)
    # the genuine placeholder still restores
    assert restore_pii(out[0].content, mapping) == "secret owner alice@example.com"
