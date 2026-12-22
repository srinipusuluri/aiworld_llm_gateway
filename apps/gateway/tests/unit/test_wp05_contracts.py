from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from gateway.contracts.admin import ApiKeyOut, ApiKeyRecord, ModelList, ModelListEntry
from gateway.contracts.chat import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChoiceDelta,
    ChunkChoice,
    ToolCallDelta,
)
from gateway.contracts.errors import ERROR_CODES, GatewayError
from gateway.contracts.identity import Identity
from gateway.contracts.provider import (
    ProviderBadRequest,
    ProviderError,
    ProviderNotConfigured,
    ProviderRateLimited,
    ProviderResponse,
    ProviderStreamEvent,
    ProviderTimeout,
    ProviderUnavailable,
    to_gateway_error,
)
from gateway.core.context import Attempt, RequestContext, Span
from gateway.storage.kv import MemoryKV


def test_unknown_error_code_raises():
    with pytest.raises(ValueError):
        GatewayError("totally_made_up")
    assert ERROR_CODES["internal_error"] == (500, "api_error")


def test_identity_acting_tenant_requires_platform_admin():
    with pytest.raises(ValidationError):
        Identity(subject="s", tenant_id="a", roles=frozenset({"app"}), auth_method="jwt",
                 acting_tenant_id="b")
    i = Identity(subject="s", tenant_id="p", roles=frozenset({"platform_admin"}),
                 auth_method="jwt", acting_tenant_id="b")
    assert i.effective_tenant_id == "b"


def test_api_key_to_out_drops_hash():
    rec = ApiKeyRecord(id="k", name="n", tenant_id="t", key_prefix="sk-gw-abcdef",
                       created_at=datetime.now(UTC), key_hash="h", created_by="x")
    out = rec.to_out()
    assert type(out) is ApiKeyOut and "key_hash" not in out.model_dump()


def test_provider_error_kwargs_only_and_mapping():
    with pytest.raises(TypeError):
        ProviderError("p", "msg", 500)  # type: ignore[misc]
    body = "UPSTREAM SECRET BODY"
    cases = [
        (ProviderTimeout("p", body), "upstream_timeout", 504),
        (ProviderRateLimited("p", body), "provider_error", 502),
        (ProviderUnavailable("p", body), "provider_error", 502),
        (ProviderBadRequest("p", body), "provider_error", 502),
        (ProviderNotConfigured("p", body), "all_providers_unavailable", 503),
    ]
    for exc, code, status in cases:
        g = to_gateway_error(exc)
        assert (g.code, g.status) == (code, status) and body not in g.message


def test_finish_reason_literal():
    with pytest.raises(ValidationError):
        ProviderResponse(finish_reason="end_turn")
    with pytest.raises(ValidationError):
        ProviderStreamEvent(finish_reason="weird")
    assert ProviderStreamEvent(finish_reason="tool_calls").finish_reason == "tool_calls"


def test_developer_role_normalized():
    r = ChatCompletionRequest(model="m", messages=[{"role": "developer", "content": "x"}])
    assert r.messages[0].role == "system"


def test_chunk_and_model_list_types():
    c = ChatCompletionChunk(
        id="c", created=1, model="m",
        choices=[ChunkChoice(delta=ChoiceDelta(tool_calls=[
            ToolCallDelta(index=0, id="t", type="function",
                          function={"name": "f", "arguments": "{}"})]))])
    assert c.model_dump(exclude_none=True)["choices"][0]["delta"]["tool_calls"][0]["index"] == 0
    ml = ModelList(data=[ModelListEntry(id="fast", owned_by="mock")])
    assert ml.object == "list" and ml.data[0].object == "model"


def test_context_aliases_and_remaining():
    from gateway.contracts.admin import AttemptLog, SpanLog
    assert Span is SpanLog and Attempt is AttemptLog
    ctx = RequestContext(request_id="r")
    assert ctx.remaining_s() is None
    ctx.deadline = time.monotonic() + 5
    assert 0 < ctx.remaining_s() <= 5


async def test_memory_kv_ttl_validation_and_sweep():
    now = [1000.0]
    kv = MemoryKV(clock=lambda: now[0])
    for bad in (0, -1):
        with pytest.raises(ValueError):
            await kv.set("a", "1", ttl_s=bad)
    await kv.set("old", "1", ttl_s=1)
    now[0] += 10
    for i in range(MemoryKV.SWEEP_EVERY):
        await kv.set(f"k{i}", "1")
    assert "old" not in kv._data
