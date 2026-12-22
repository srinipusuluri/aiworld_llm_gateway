"""Phase 2: policy-gated capture of REDACTED prompt/response previews for online text evals.

Called from the pipeline's request-log write (success only). Guarantees:
  * does nothing (no text is read) unless the tenant opted in via eval_capture {enabled: true};
  * only sampled requests (deterministic per request_id) are stored, in `eval_samples`;
  * text is taken from the already-redacted request/response and redacted AGAIN with every PII
    type, then capped at policy.max_chars; raw text never reaches logs, spans or other tables;
  * the evals' own traffic (gateway.tags eval_run) is never captured (no judge feedback loop).
"""
from __future__ import annotations

import time
from typing import Any

from ..core.ids import new_id
from ..guardrails.pii import redact_text
from ..guardrails.tokens import message_text
from .models import EvalCapturePolicy, Sample
from .online import sampled

POLICY_TTL_S = 15.0
_cache: dict[tuple[int, str], tuple[float, EvalCapturePolicy]] = {}


def invalidate(store: Any, tenant_id: str) -> None:
    _cache.pop((id(store), tenant_id), None)


async def get_policy(store: Any, tenant_id: str) -> EvalCapturePolicy:
    key = (id(store), tenant_id)
    hit = _cache.get(key)
    now = time.monotonic()
    if hit and hit[0] > now:
        return hit[1]
    pol = await store.evals.get_capture_policy(tenant_id)
    _cache[key] = (now + POLICY_TTL_S, pol)
    return pol


def _clean(text: str, limit: int) -> str:
    return redact_text(text[: limit * 2]).text[:limit]


async def capture_sample(store: Any, ctx: Any, response_text: str | None) -> bool:
    ident, req = ctx.identity, ctx.request
    if ident is None or req is None or not response_text or getattr(store, "evals", None) is None:
        return False
    tags = req.gateway.tags if req.gateway else {}
    if "eval_run" in tags:
        return False
    tenant = ident.effective_tenant_id
    pol = await get_policy(store, tenant)
    if not pol.enabled or pol.sample_rate <= 0 or not sampled(ctx.request_id, pol.sample_rate):
        return False
    convo = [m for m in req.messages if m.role in ("user", "assistant")][-3:]
    prompt = "\n".join(f"{m.role}: {message_text(m)}" for m in convo)
    await store.evals.add_sample(Sample(
        id=new_id("smp"), tenant_id=tenant, request_id=ctx.request_id, source="capture",
        model_alias=req.model, prompt_preview=_clean(prompt, pol.max_chars),
        response_preview=_clean(response_text, pol.max_chars)))
    return True
