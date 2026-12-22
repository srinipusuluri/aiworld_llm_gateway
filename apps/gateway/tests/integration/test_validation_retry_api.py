"""UC53 response validation + UC54 same-provider retry, end to end through the pipeline."""
from __future__ import annotations

import json

import pytest

from gateway.contracts.policy import GuardrailPolicy, ResponseValidationPolicy, RetryPolicy
from gateway.contracts.registry import ModelCapabilities, ModelConfig
from gateway.storage.seed import create_api_key
from tests.integration.chat_helpers import body, build_app, hdr

SCHEMA = {"type": "object", "required": ["name", "age"],
          "properties": {"name": {"type": "string"}, "age": {"type": "integer"}}}


async def _add_models(store):
    for alias in ("mock-json", "mock-flaky"):
        await store.models.upsert(ModelConfig(
            alias=alias, provider="mock", model_id=alias, context_window=8000,
            capabilities=ModelCapabilities(json_mode=True)))


@pytest.fixture
async def vclient(settings):
    async with build_app(settings) as (app, client, store):
        await _add_models(store)
        _, key = await create_api_key(store, settings, tenant_id="globex",
                                      application_id="support-bot", name="v")
        yield client, store, key


def gw(**kw):
    return {"response_schema": SCHEMA, **kw}


async def _post(client, key, text, model="mock-json", **extra):
    return await client.post("/v1/chat/completions", json=body(model, text, **extra),
                             headers=hdr(key))


async def test_repair_succeeds_after_one_reask(vclient):
    client, store, demo_api_key = vclient
    r = await _post(client, demo_api_key, "give person v1", gateway=gw(max_repairs=2))
    assert r.status_code == 200, r.text
    j = r.json()
    assert json.loads(j["choices"][0]["message"]["content"]) == {"name": "Ada", "age": 36}
    assert j["gateway"]["validation"]["outcome"] == "repaired"
    assert j["gateway"]["validation"]["repairs"] == 1
    assert "validation:repaired" in j["gateway"]["guardrail_flags"]
    assert j["gateway"]["attempts"] == 2
    rec = await store.logs.get(r.headers["x-request-id"], "globex")
    assert "validation:repaired" in rec.guardrail_flags
    assert any(s.name == "validation" and s.attrs["outcome"] == "repaired" for s in rec.spans)
    assert j["usage"]["total_tokens"] > 0


async def test_two_repairs_needed(vclient):
    client, _, demo_api_key = vclient
    r = await _post(client, demo_api_key, "person [bad=2]", gateway=gw(max_repairs=2))
    assert r.status_code == 200 and r.json()["gateway"]["validation"]["repairs"] == 2


async def test_failure_error_envelope_and_log(vclient):
    client, store, demo_api_key = vclient
    r = await _post(client, demo_api_key, "person [bad=3]", gateway=gw(max_repairs=1))
    assert r.status_code == 502
    err = r.json()["error"]
    assert err["code"] == "response_validation_failed"
    assert "after 1 repair" in err["message"] and "$.age" in err["message"]
    rec = await store.logs.get(r.headers["x-request-id"], "globex")
    assert rec.status == "error" and rec.error_code == "response_validation_failed"
    assert "validation:failed" in rec.guardrail_flags
    assert rec.input_tokens > 0  # the model calls were paid for and logged


async def test_on_fail_pass_returns_raw_output(vclient):
    client, _, demo_api_key = vclient
    r = await _post(client, demo_api_key, "person [bad=3]",
                    gateway=gw(max_repairs=0, on_validation_fail="pass"))
    assert r.status_code == 200
    assert r.json()["gateway"]["validation"]["outcome"] == "failed_passed"
    assert r.json()["choices"][0]["message"]["content"].startswith("Sure!")


async def test_openai_response_format_json_schema(vclient):
    client, _, demo_api_key = vclient
    rf = {"type": "json_schema", "json_schema": {"name": "p", "schema": SCHEMA}}
    r = await _post(client, demo_api_key, "person rf", response_format=rf)
    # policy default max_repairs=1 repairs the prose answer
    assert r.status_code == 200, r.text
    assert r.json()["gateway"]["validation"]["outcome"] == "repaired"


async def test_policy_level_validation(vclient):
    client, store, demo_api_key = vclient
    await store.guardrails.put(GuardrailPolicy(
        tenant_id="globex", response_validation=ResponseValidationPolicy(
            enabled=True, json_schema=SCHEMA, max_repairs=0)))
    r = await _post(client, demo_api_key, "person policy")
    assert r.status_code == 502 and r.json()["error"]["code"] == "response_validation_failed"
    # request-level schema and repairs override the policy
    r = await _post(client, demo_api_key, "person policy2", gateway=gw(max_repairs=1))
    assert r.status_code == 200
    # a model that does not emit JSON at all fails the policy's "any JSON" mode too
    await store.guardrails.put(GuardrailPolicy(
        tenant_id="globex", response_validation=ResponseValidationPolicy(
            enabled=True, max_repairs=0, on_fail="pass")))
    r = await _post(client, demo_api_key, "plain", model="mock-echo")
    assert r.status_code == 200
    assert r.json()["gateway"]["validation"]["outcome"] == "failed_passed"


async def test_no_validation_when_unconfigured(vclient):
    client, _, demo_api_key = vclient
    r = await _post(client, demo_api_key, "person")
    assert r.status_code == 200 and r.json()["gateway"]["validation"] is None


async def test_cache_never_serves_output_invalid_for_this_schema(vclient):
    client, _, demo_api_key = vclient
    kw = dict(temperature=0)
    a = await _post(client, demo_api_key, "cache me [bad=0]", gateway=gw(), **kw)
    assert a.status_code == 200 and a.headers["x-gateway-cache"] == "miss"
    b = await _post(client, demo_api_key, "cache me [bad=0]", gateway=gw(), **kw)
    assert b.headers["x-gateway-cache"] == "hit"
    assert b.json()["gateway"]["validation"]["cached"] is True
    other = {"response_schema": {"type": "object", "required": ["zzz"]}, "max_repairs": 0}
    c = await _post(client, demo_api_key, "cache me [bad=0]", gateway=other, **kw)
    assert c.status_code == 502  # cached reply lacks 'zzz': treated as a miss, then fails


async def test_stream_explicit_schema_rejected_policy_ignored(vclient):
    client, store, demo_api_key = vclient
    r = await _post(client, demo_api_key, "person", gateway=gw(), stream=True)
    assert r.status_code == 400
    assert "stream" in r.json()["error"]["message"]
    await store.guardrails.put(GuardrailPolicy(
        tenant_id="globex", response_validation=ResponseValidationPolicy(
            enabled=True, json_schema=SCHEMA)))
    r = await _post(client, demo_api_key, "person streamed", stream=True)
    assert r.status_code == 200
    rec = await store.logs.get(r.headers["x-request-id"], "globex")
    assert "validation:skipped_stream" in rec.guardrail_flags


async def test_admin_guardrail_plumbing(vclient, admin_token):
    client, _, demo_api_key = vclient
    payload = {"response_validation": {"enabled": True, "json_schema": SCHEMA, "max_repairs": 3,
                                       "on_fail": "pass"},
               "retry": {"max_attempts": 4, "base_ms": 10, "max_ms": 100, "jitter": False}}
    h = {"Authorization": f"Bearer {admin_token}"}
    r = await client.put("/admin/tenants/globex/guardrails", json=payload, headers=h)
    assert r.status_code == 200, r.text
    got = (await client.get("/admin/tenants/globex/guardrails", headers=h)).json()
    assert got["response_validation"]["max_repairs"] == 3 and got["retry"]["max_attempts"] == 4
    bad = {"retry": {"max_attempts": 0}}
    assert (await client.put("/admin/tenants/globex/guardrails", json=bad,
                             headers=h)).status_code == 400
    # old payloads (no new fields) still work and reset to defaults
    r = await client.put("/admin/tenants/globex/guardrails", json={}, headers=h)
    assert r.status_code == 200 and r.json()["retry"]["max_attempts"] == 1


# ---- UC54 ----------------------------------------------------------------------------------
def _retry(n=3):
    return GuardrailPolicy(tenant_id="globex", retry=RetryPolicy(
        max_attempts=n, base_ms=1, max_ms=2, jitter=False))


async def test_same_provider_retry_then_success(vclient):
    client, store, demo_api_key = vclient
    await store.guardrails.put(_retry())
    r = await _post(client, demo_api_key, "retry one [flaky=2]", model="mock-flaky")
    assert r.status_code == 200, r.text
    g = r.json()["gateway"]
    assert g["attempts"] == 3 and g["fallback_used"] is False
    rec = await store.logs.get(r.headers["x-request-id"], "globex")
    assert [a.status for a in rec.attempts] == ["error", "error", "success"]
    assert [a.retry for a in rec.attempts] == [0, 1, 2]
    assert any(s.name == "retry_backoff" for s in rec.spans)


async def test_default_policy_does_not_retry(vclient):
    client, _, demo_api_key = vclient
    r = await _post(client, demo_api_key, "no retry [flaky=1]", model="mock-flaky")
    assert r.status_code >= 500


async def test_429_with_retry_after_and_non_retryable_400(vclient):
    client, store, demo_api_key = vclient
    await store.guardrails.put(_retry())
    r = await _post(client, demo_api_key, "rl [flaky=1] [status=429] [retry_after=0]",
                    model="mock-flaky")
    assert r.status_code == 200
    r = await _post(client, demo_api_key, "bad [flaky=5] [status=400]", model="mock-flaky")
    assert r.status_code >= 400
    rec = await store.logs.get(r.headers["x-request-id"], "globex")
    assert len(rec.attempts) == 1  # 4xx is never retried


async def test_retry_exhausted_surfaces_error(vclient):
    client, store, demo_api_key = vclient
    await store.guardrails.put(_retry(2))
    r = await _post(client, demo_api_key, "always [flaky=9]", model="mock-flaky")
    assert r.status_code == 503
    rec = await store.logs.get(r.headers["x-request-id"], "globex")
    assert len(rec.attempts) == 2
    assert r.headers["x-request-id"]


async def test_streaming_retries_before_first_byte(vclient):
    client, store, demo_api_key = vclient
    await store.guardrails.put(_retry())
    r = await _post(client, demo_api_key, "stream retry [flaky=1]", model="mock-flaky",
                    stream=True)
    assert r.status_code == 200 and "[DONE]" in r.text
    rec = await store.logs.get(r.headers["x-request-id"], "globex")
    assert [a.status for a in rec.attempts] == ["error", "success"]
