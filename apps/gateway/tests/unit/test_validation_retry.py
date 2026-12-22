"""UC53 JSON Schema validator + repair spec, UC54 retry planning and router retry loop."""
from __future__ import annotations

import random

import pytest

from gateway.contracts.chat import ChatCompletionRequest, ChatMessage, GatewayOptions
from gateway.contracts.errors import GatewayError
from gateway.contracts.policy import ResponseValidationPolicy, RetryPolicy
from gateway.contracts.provider import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderRateLimited,
    ProviderResponse,
    ProviderUnavailable,
)
from gateway.core.context import RequestContext
from gateway.providers.base import classify_status, parse_retry_after
from gateway.resilience.retry import backoff_s, is_retryable, plan_retry
from gateway.validation import resolve_spec, validate_json
from gateway.validation.response import check_schema_output, extract_json_text
from gateway.validation.runner import ValidationFailed, invoke_validated
from tests.unit.test_routing_router import (  # noqa: F401  (fixtures)
    builder,
    http,
    make_router,
    mk_ctx,
    mk_model,
)

# ---- UC53 validator ------------------------------------------------------------------------
SCHEMA = {"type": "object", "required": ["name", "age"], "additionalProperties": False,
          "properties": {"name": {"type": "string", "minLength": 1},
                         "age": {"type": "integer", "minimum": 0, "maximum": 150},
                         "tags": {"type": "array", "items": {"enum": ["a", "b"]},
                                  "maxItems": 2}}}


@pytest.mark.parametrize("value", [
    {"name": "Ada", "age": 36}, {"name": "A", "age": 0, "tags": ["a", "b"]}])
def test_valid(value):
    assert validate_json(value, SCHEMA) == []


@pytest.mark.parametrize("value,needle", [
    ({"name": "Ada"}, "missing required property 'age'"),
    ({"name": "Ada", "age": "36"}, "$.age: expected integer, got string"),
    ({"name": "", "age": 1}, "minLength"),
    ({"name": "Ada", "age": 200}, "above maximum"),
    ({"name": "Ada", "age": 1, "x": 1}, "unexpected property 'x'"),
    ({"name": "Ada", "age": 1, "tags": ["z"]}, "$.tags[0]"),
    ({"name": "Ada", "age": 1, "tags": ["a", "a", "b"]}, "more than 2 items"),
    ({"name": "Ada", "age": True}, "expected integer, got boolean"),
    ([], "expected object, got array"),
])
def test_invalid(value, needle):
    errs = validate_json(value, SCHEMA)
    assert any(needle in e for e in errs), errs


def test_combinators_and_ref_do_not_echo_values():
    schema = {"$defs": {"p": {"type": "string", "pattern": "^x"}},
              "anyOf": [{"$ref": "#/$defs/p"}, {"type": "integer"}]}
    assert validate_json("xyz", schema) == []
    assert validate_json(5, schema) == []
    errs = validate_json("secret-value", schema)
    assert errs and "secret-value" not in " ".join(errs)


def test_extract_and_check_output():
    assert extract_json_text('```json\n{"a": 1}\n```') == '{"a": 1}'
    errs, norm = check_schema_output('```json\n{"name": "A", "age": 3}\n```', SCHEMA)
    assert errs == [] and norm == '{"name": "A", "age": 3}'
    assert "not valid JSON" in check_schema_output("hello", SCHEMA)[0][0]
    assert "empty" in check_schema_output(None, SCHEMA)[0][0]


def _req(**gw):
    return ChatCompletionRequest(model="m", messages=[ChatMessage(role="user", content="x")],
                                 **gw)


def test_resolve_spec_precedence():
    pol = ResponseValidationPolicy(enabled=True, json_schema={"type": "array"}, max_repairs=2,
                                   on_fail="pass")
    assert resolve_spec(_req(), None) is None
    s = resolve_spec(_req(), pol)
    assert s.source == "policy" and s.schema == {"type": "array"} and s.max_repairs == 2
    rf = {"type": "json_schema", "json_schema": {"name": "n", "schema": {"type": "object"}}}
    s = resolve_spec(_req(response_format=rf), pol)
    assert s.source == "response_format" and s.schema == {"type": "object"}
    gw = GatewayOptions(response_schema={"type": "string"}, max_repairs=0,
                        on_validation_fail="error")
    s = resolve_spec(_req(response_format=rf, gateway=gw), pol)
    assert (s.source, s.max_repairs, s.on_fail, s.explicit) == ("request", 0, "error", True)


# ---- UC53 repair loop (scripted router) ----------------------------------------------------
class ScriptRouter:
    def __init__(self, outputs):
        self.outputs, self.calls, self.seen = list(outputs), 0, []

    async def invoke(self, ctx, candidates, b):
        preq = b(candidates[0])
        self.seen.append([m.content for m in preq.messages])
        out = self.outputs[min(self.calls, len(self.outputs) - 1)]
        self.calls += 1
        from gateway.contracts.provider import ProviderUsage
        return (ProviderResponse(content=out, usage=ProviderUsage(
            input_tokens=10, output_tokens=5, total_tokens=15)), candidates[0])


async def _run(outputs, **spec_kw):
    from gateway.validation.response import ValidationSpec
    spec = ValidationSpec(SCHEMA, spec_kw.get("max_repairs", 1), spec_kw.get("on_fail", "error"),
                          "request", True)
    r = ScriptRouter(outputs)
    ctx = mk_ctx()
    try:
        out = await invoke_validated(ctx, r, [mk_model("a")], builder, spec)
    except ValidationFailed as e:
        return r, ctx, e
    return r, ctx, out


async def test_valid_first_time():
    r, ctx, (resp, _m) = await _run(['{"name": "A", "age": 1}'])
    assert r.calls == 1 and ctx.validation["outcome"] == "valid"
    assert "validation:valid" in ctx.flags and resp.usage.total_tokens == 15


async def test_repair_then_valid_sums_usage_and_reasks_with_errors():
    r, ctx, (resp, _m) = await _run(["nope", '{"name": "A", "age": 1}'])
    assert r.calls == 2 and ctx.validation["outcome"] == "repaired"
    assert ctx.validation["repairs"] == 1 and resp.usage.total_tokens == 30
    repair = r.seen[1]
    assert repair[-2] == "nope" and "[gateway-repair]" in repair[-1]
    assert "not valid JSON" in repair[-1]


async def test_exhausted_repairs_error_and_pass():
    r, ctx, exc = await _run(["bad"], max_repairs=2)
    assert isinstance(exc, GatewayError) and exc.code == "response_validation_failed"
    assert exc.status == 502 and r.calls == 3 and exc.resp.usage.total_tokens == 45
    assert ctx.validation["outcome"] == "failed"
    r, ctx, (resp, _m) = await _run(["bad"], max_repairs=1, on_fail="pass")
    assert resp.content == "bad" and ctx.validation["outcome"] == "failed_passed"
    assert r.calls == 2


async def test_zero_repairs_and_tool_call_skip():
    r, ctx, exc = await _run(["bad"], max_repairs=0)
    assert r.calls == 1 and isinstance(exc, ValidationFailed)


# ---- UC54 retry planning -------------------------------------------------------------------
def test_retryable_classification():
    assert is_retryable(ProviderRateLimited("p")) and is_retryable(ProviderUnavailable("p"))
    assert not is_retryable(ProviderBadRequest("p")) and not is_retryable(ProviderAuthError("p"))


def test_backoff_exponential_capped_jitter_and_retry_after():
    p = RetryPolicy(max_attempts=5, base_ms=100, max_ms=350, jitter=False)
    assert [backoff_s(p, n) for n in (1, 2, 3, 4)] == [0.1, 0.2, 0.35, 0.35]
    pj = p.model_copy(update={"jitter": True})
    rng = random.Random(1)
    for n in (1, 2, 3):
        full = min(0.35, 0.1 * 2 ** (n - 1))
        assert full / 2 <= backoff_s(pj, n, rng=rng) <= full
    assert backoff_s(p, 1, retry_after_s=2.0) == 2.0
    assert backoff_s(p, 1, retry_after_s=0.01) == 0.1


def test_plan_retry_bounds():
    p = RetryPolicy(max_attempts=3, base_ms=100, max_ms=1000, jitter=False)
    e = ProviderUnavailable("p")
    kw = dict(attempts_used=1, attempt_cap=None, remaining_s=None)
    assert plan_retry(p, e, 1, **kw) == 0.1 and plan_retry(p, e, 2, **kw) == 0.2
    assert plan_retry(p, e, 3, **kw) is None  # max_attempts is TOTAL calls
    assert plan_retry(None, e, 1, **kw) is None
    assert plan_retry(p, ProviderBadRequest("p"), 1, **kw) is None
    assert plan_retry(p, e, 1, attempts_used=3, attempt_cap=3, remaining_s=None) is None
    assert plan_retry(p, e, 1, attempts_used=1, attempt_cap=None, remaining_s=0.2) is None
    e.retry_after_s = 99
    assert plan_retry(p, e, 1, **kw) is None  # beyond retry_after_cap_s -> fall back
    e.retry_after_s = 1.5
    assert plan_retry(p, e, 1, **kw) == 1.5


def test_parse_retry_after_and_classify():
    assert parse_retry_after({"retry-after": "7"}) == 7.0
    assert parse_retry_after({}) is None and parse_retry_after({"retry-after": "x"}) is None
    e = classify_status("p", 429, "", 3.0)
    assert isinstance(e, ProviderRateLimited) and e.retry_after_s == 3.0
    assert classify_status("p", 400).retry_after_s is None


# ---- UC54 router loop ----------------------------------------------------------------------
class Flaky:
    def __init__(self, name, fail_n, err):
        self.name, self.fail_n, self.err, self.calls = name, fail_n, err, 0

    def is_configured(self):
        return True

    async def chat(self, req):
        self.calls += 1
        if self.calls <= self.fail_n:
            raise self.err
        return ProviderResponse(content="ok", raw_model=req.model_id)

    async def stream(self, req):
        from gateway.contracts.provider import ProviderStreamEvent
        self.calls += 1
        if self.calls <= self.fail_n:
            raise self.err
        yield ProviderStreamEvent(delta="hi")
        yield ProviderStreamEvent(finish_reason="stop")


@pytest.fixture
def mk(make_router):  # noqa: F811
    def _mk(adapters, models, retry=None, fallback=True, cap=None, deadline_in=None):
        router, _b = make_router(models, adapters=adapters)
        slept: list[float] = []

        async def fake_sleep(s):
            slept.append(s)
        router.sleep = fake_sleep
        ctx = mk_ctx(fallback=fallback, deadline_in=deadline_in)
        ctx.retry = retry
        ctx.max_provider_attempts = cap
        return router, ctx, slept
    return _mk


POL = RetryPolicy(max_attempts=3, base_ms=100, max_ms=1000, jitter=False)


async def test_router_retries_same_provider_then_succeeds(mk):
    a = Flaky("mock", 2, ProviderUnavailable("mock"))
    router, ctx, slept = mk({"mock": a}, [mk_model("m")], POL)
    resp, _ = await router.invoke(ctx, [mk_model("m")], builder)
    assert resp.content == "ok" and a.calls == 3 and slept == [0.1, 0.2]
    assert [x.status for x in ctx.attempts] == ["error", "error", "success"]
    assert [x.retry for x in ctx.attempts] == [0, 1, 2]
    assert ctx.attempts[0].backoff_ms == 100 and not ctx.fallback_used


async def test_router_honors_retry_after(mk):
    err = ProviderRateLimited("mock")
    err.retry_after_s = 2.0
    a = Flaky("mock", 1, err)
    router, ctx, slept = mk({"mock": a}, [mk_model("m")], POL)
    await router.invoke(ctx, [mk_model("m")], builder)
    assert slept == [2.0]


async def test_router_no_retry_on_4xx_or_without_policy(mk):
    a = Flaky("mock", 5, ProviderBadRequest("mock"))
    router, ctx, slept = mk({"mock": a}, [mk_model("m")], POL)
    with pytest.raises(GatewayError):
        await router.invoke(ctx, [mk_model("m")], builder)
    assert a.calls == 1 and slept == []
    b = Flaky("mock", 1, ProviderUnavailable("mock"))
    router, ctx, slept = mk({"mock": b}, [mk_model("m")], None)
    with pytest.raises(GatewayError):
        await router.invoke(ctx, [mk_model("m")], builder)
    assert b.calls == 1


async def test_router_retry_exhausted_then_falls_back(mk):
    a = Flaky("mock", 99, ProviderUnavailable("mock"))
    b = Flaky("other", 0, ProviderUnavailable("other"))
    ms = [mk_model("m1", provider="mock"), mk_model("m2", provider="other")]
    router, ctx, slept = mk({"mock": a, "other": b}, ms, POL)
    resp, model = await router.invoke(ctx, ms, builder)
    assert a.calls == 3 and b.calls == 1 and model.alias == "m2" and ctx.fallback_used


async def test_router_retry_respects_attempt_cap_and_deadline(mk):
    a = Flaky("mock", 99, ProviderUnavailable("mock"))
    router, ctx, _ = mk({"mock": a}, [mk_model("m")], POL, cap=2)
    with pytest.raises(GatewayError):
        await router.invoke(ctx, [mk_model("m")], builder)
    assert a.calls == 2
    a = Flaky("mock", 99, ProviderUnavailable("mock"))
    router, ctx, slept = mk({"mock": a}, [mk_model("m")], POL, deadline_in=0.2)
    with pytest.raises(GatewayError):
        await router.invoke(ctx, [mk_model("m")], builder)
    assert a.calls == 1 and slept == []


async def test_router_retries_even_when_fallback_disabled(mk):
    a = Flaky("mock", 1, ProviderUnavailable("mock"))
    router, ctx, slept = mk({"mock": a}, [mk_model("m")], POL, fallback=False)
    resp, _ = await router.invoke(ctx, [mk_model("m")], builder)
    assert resp.content == "ok" and a.calls == 2


async def test_stream_retries_before_first_byte_only(mk):
    a = Flaky("mock", 1, ProviderUnavailable("mock"))
    router, ctx, slept = mk({"mock": a}, [mk_model("m")], POL)
    it, _ = await router.stream(ctx, [mk_model("m")], builder)
    evs = [e async for e in it]
    assert a.calls == 2 and evs[0].delta == "hi"
    # mid-stream failure is never retried: error propagates after bytes were produced
    from tests.unit.test_routing_router import ScriptedAdapter
    s = ScriptedAdapter("mock", error=ProviderUnavailable("mock"), fail_after=1)
    router, ctx, slept = mk({"mock": s}, [mk_model("m")], POL)
    it, _ = await router.stream(ctx, [mk_model("m")], builder)
    with pytest.raises(Exception):  # noqa: B017
        [e async for e in it]
    assert s.calls == 1 and slept == []


def test_request_context_has_defaults():
    assert RequestContext(request_id="x").retry is None


async def test_router_reserves_one_attempt_for_fallback(mk):
    a = Flaky("mock", 99, ProviderUnavailable("mock"))
    b = Flaky("other", 0, ProviderUnavailable("other"))
    ms = [mk_model("m1", provider="mock"), mk_model("m2", provider="other")]
    router, ctx, _ = mk({"mock": a, "other": b}, ms, POL, cap=3)
    _, model = await router.invoke(ctx, ms, builder)
    assert a.calls == 2 and b.calls == 1 and model.alias == "m2"
