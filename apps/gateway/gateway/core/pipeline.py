"""ChatPipeline (C7): the single orchestration path for every chat request.

Order (do not reorder; tests and the review checklist depend on it):
  request_id -> authn (dependency) -> RBAC chat:invoke -> rate limits (key, tenant, policy)
  -> prompt template -> resolve alias (404) -> ABAC filter (403, clamp max_tokens) ->
  capability+context filter (400) -> budget (429) -> input guardrails (on ORIGINAL text) ->
  PII redaction -> cache lookup (key on REDACTED request) -> provider invoke w/ breaker+fallback
  -> output guardrails/PII/restore -> cost, budget record, request log, audit -> headers.

PII policy: the tenant GuardrailPolicy.pii_mode is the floor. A request-level
`gateway.pii_mode` may only TIGHTEN it. Strictness: off(0) < redact(1) == redact_restore(1) <
block(2). Equal strictness keeps the tenant policy (so a client cannot opt into restore).

Errors are logged (status `error` or `blocked`) and re-raised; a failing log write never masks
the original error. The gateway never executes tool calls: they are passed through.
"""
from __future__ import annotations

import json
import logging
import math
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import anyio

from ..authz import audit
from ..billing.pricing import compute_cost
from ..contracts.admin import RequestLogDetail
from ..contracts.chat import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Choice,
    ChoiceDelta,
    ChunkChoice,
    GatewayMeta,
    RagOptions,
    RagSource,
    ToolCall,
    ToolCallDelta,
    ToolCallDeltaFunction,
    Usage,
)
from ..contracts.errors import GatewayError
from ..contracts.policy import GuardrailPolicy
from ..contracts.provider import ProviderError, ProviderRequest, to_gateway_error
from ..contracts.registry import ModelConfig
from ..evals.capture import capture_sample
from ..guardrails import (
    PiiBlocked,
    check_input,
    check_output,
    estimate_tokens,
    find_pii_spans,
    redact_request,
    redact_text,
    restore_pii,
    validate_capabilities,
    validate_context,
)
from ..guardrails.injection import detect_injection
from ..guardrails.moderation import local_block_categories, moderate_text
from ..guardrails.tokens import message_text
from ..integrations.rag import build_context_block, get_retriever
from ..prompts.templates import apply_prompt_template
from ..resilience.cache import is_cacheable
from ..validation.response import ValidationSpec, check_schema_output, resolve_spec
from ..validation.runner import ValidationFailed, invoke_validated
from .context import RequestContext
from .ids import completion_id
from .logging import log_event
from .tracing import export_spans
from .userref import user_ref

log = logging.getLogger("gateway.pipeline")

BLOCKED_CODES = {"content_policy_violation", "pii_blocked"}
_PREVIEW_CHARS = 500
_STRICT = {"off": 0, "redact": 1, "redact_restore": 1, "block": 2}
_PH_PARTS = re.compile(r"\[([A-Z_]+)_(\d+)\]")
_HOLD_CHARS = 128  # fixed tail window held back while streaming (partial placeholders/PII)


@dataclass
class ChatResult:
    response: ChatCompletionResponse
    headers: dict[str, str]


@dataclass
class StreamResult:
    chunks: AsyncIterator[str]
    headers: dict[str, str]


@dataclass
class _Prepared:
    candidates: list[ModelConfig]
    req: ChatCompletionRequest  # redacted + clamped (the only request that may reach logs)
    guard: GuardrailPolicy
    pii_mode: str
    max_tokens: int | None
    est_input: int
    tenant_id: str
    cache_key: str | None = None
    rag_sources: list[RagSource] | None = None
    rag_ctx_hash: str | None = None
    validation: ValidationSpec | None = None  # UC53 (None = no output validation)


@dataclass
class _Run:
    prep: _Prepared | None = None
    provider_model: str | None = None
    logged: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


def _effective_pii_mode(policy_mode: str, requested: str | None) -> str:
    if requested is None:
        return policy_mode
    return requested if _STRICT[requested] > _STRICT[policy_mode] else policy_mode


def _placeholder_seed(*parts: Any) -> dict[str, int]:
    """Highest placeholder index per type found anywhere in the (redacted) request parts."""
    seed: dict[str, int] = {}
    for part in parts:
        if part is None:
            continue
        if isinstance(part, list):
            text = " ".join(x.model_dump_json() if hasattr(x, "model_dump_json")
                            else json.dumps(x, default=str) for x in part)
        else:
            text = json.dumps(part, default=str)
        for m in _PH_PARTS.finditer(text):
            seed[m.group(1)] = max(seed.get(m.group(1), 0), int(m.group(2)))
    return seed


def _seeded_state(mapping: dict[str, str], seed: dict[str, int] | None = None
                  ) -> dict[str, Any]:
    """PII state whose counters continue after the input placeholders, so placeholders the
    model-output redaction creates can never collide with (and be 'restored' to) input PII."""
    counters: dict[str, int] = dict(seed or {})
    for ph in mapping:
        m = _PH_PARTS.fullmatch(ph)
        if m:
            counters[m.group(1)] = max(counters.get(m.group(1), 0), int(m.group(2)))
    return {"counters": counters, "values": {}, "mapping": {}}


def _restore_tool_calls(calls: list[ToolCall] | None, mapping: dict[str, str]):
    if not calls or not mapping:
        return calls
    out = []
    for c in calls:
        fn = dict(c.function)
        if isinstance(fn.get("arguments"), str):
            fn["arguments"] = restore_pii(fn["arguments"], mapping)
        out.append(c.model_copy(update={"function": fn}))
    return out


def _restore_tool_deltas(deltas: list[ToolCallDelta], mapping: dict[str, str],
                         bufs: dict[int, str]) -> list[ToolCallDelta]:
    """Restore input PII in streamed tool-call arguments. A partial placeholder at the end of a
    fragment (an unclosed '[') is held back and joined with the next fragment."""
    out = []
    for d in deltas:
        frag = d.function.arguments
        if frag is None:
            out.append(d)
            continue
        text = bufs.get(d.index, "") + frag
        cut = len(text)
        i = text.rfind("[")
        if i != -1 and "]" not in text[i:] and len(text) - i <= 40:
            cut = i
        bufs[d.index] = text[cut:]
        out.append(d.model_copy(update={"function": d.function.model_copy(
            update={"arguments": restore_pii(text[:cut], mapping)})}))
    return out


def _sse(chunk: ChatCompletionChunk) -> str:
    return "data: " + chunk.model_dump_json(exclude_none=True) + "\n\n"


_KW_LOOKBACK = 40
_CTX_KEYWORDS = re.compile(
    r"(?i)(?<!\w)(?:dob|d\.o\.b\.?|date\s+of\s+birth|birth\s?date|born(?:\s+on)?)(?!\w)")


class _StreamText:
    """Incremental output redaction/restoration with a safe holdback buffer.

    A fixed tail window (>= _HOLD_CHARS, regardless of whitespace) is always held back. On each
    feed the held buffer is scanned for PII/placeholders and the emit point is moved back to the
    start of any match that straddles it, so values containing whitespace (spaced cards, phone
    numbers, IBANs) or long tokens split across deltas are never emitted raw. Blocked terms are
    checked on the held buffer BEFORE anything is emitted (GatewayError content_policy_violation).
    Returns (redacted_text, final_text); `final` additionally has input PII restored.
    """

    def __init__(self, guard: GuardrailPolicy, redact_out: bool, mapping: dict[str, str],
                 counts: dict[str, int], seed: dict[str, int] | None = None) -> None:
        self.guard, self.redact_out = guard, redact_out
        self.mapping, self.counts = mapping, counts
        self.terms = [t.lower() for t in guard.blocked_terms if t]
        self.mod = guard.moderation
        self.mod_blocks = self.mod.enabled and bool(self.mod.block_categories)
        self.block_flag: str | None = None
        self.active = redact_out or bool(mapping) or bool(self.terms) or self.mod_blocks
        self.hold = max(_HOLD_CHARS, max((len(t) for t in self.terms), default=0))
        self.state = _seeded_state(mapping, seed)
        self.buf = ""

    def _spans(self, text: str) -> list[tuple[int, int]]:
        spans = [(m.start(), m.end()) for m in _PH_PARTS.finditer(text)]
        if self.redact_out:
            spans += [(s, e) for s, e, _t in find_pii_spans(text, self.guard.pii_types or None)]
        return spans

    def _cut(self) -> int:
        if not self.active:
            return len(self.buf)
        cut = max(0, len(self.buf) - self.hold)
        if cut == 0:
            return 0
        full = self._spans(self.buf)
        for _ in range(8):  # move back to the start of any match straddling the cut
            moved = False
            for s, e in full:
                if s < cut < e:
                    cut, moved = s, True
            head = self._spans(self.buf[:cut])  # context-dependent matches at the boundary
            bad = [s for s, e in head if (s, e) not in set(full)]
            if bad:
                cut, moved = min(bad), True
            if not moved:
                break
        # A context keyword (e.g. "DOB:") must never be emitted while its value is still
        # incomplete in the hold buffer, otherwise the value later loses its context.
        if self.redact_out and cut > 0:
            lo = max(0, cut - _KW_LOOKBACK)
            for m in _CTX_KEYWORDS.finditer(self.buf, lo, len(self.buf)):
                if m.start() < cut:
                    cut = m.start()
                    break
        return cut

    def _check_terms(self) -> None:
        if self.mod_blocks:
            cats = local_block_categories(self.buf, self.mod)
            if cats:
                self.block_flag = f"output:moderation:{cats[0]}"
                raise GatewayError("content_policy_violation",
                                   "Response blocked by content policy")
        if self.terms:
            low = self.buf.lower()
            if any(t in low for t in self.terms):
                raise GatewayError("content_policy_violation",
                                   "Response blocked by content policy")

    def _process(self, text: str) -> tuple[str, str]:
        if not text:
            return "", ""
        red = text
        if self.redact_out:
            res = redact_text(text, self.guard.pii_types or None, self.state)
            for f in res.findings:
                self.counts[f.type] = self.counts.get(f.type, 0) + 1
            red = res.text
        return red, restore_pii(red, self.mapping) if self.mapping else red

    def feed(self, delta: str) -> tuple[str, str]:
        self.buf += delta
        self._check_terms()
        cut = self._cut()
        text, self.buf = self.buf[:cut], self.buf[cut:]
        return self._process(text)

    def flush(self) -> tuple[str, str]:
        self._check_terms()
        text, self.buf = self.buf, ""
        return self._process(text)


class ChatPipeline:
    def __init__(self, *, settings, store, router, engine, rate_limiter, cache, budgets,
                 limits=None) -> None:
        self.settings = settings
        self.limits = limits  # F5 LimitsEnforcer (None = built lazily from the rate limiter KV)
        self.store = store
        self.router = router
        self.engine = engine
        self.rate_limiter = rate_limiter
        self.cache = cache
        self.budgets = budgets

    # ------------------------------------------------------------------ public API
    async def run(self, ctx: RequestContext) -> ChatResult:
        self._init(ctx)
        st = _Run()
        try:
            prep = await self._preflight(ctx, st)
            hit = await self._cache_lookup(ctx, st, prep)
            if hit is not None:
                return hit
            resp, model = await self._invoke(ctx, st, prep)
            return await self._complete(ctx, st, prep, resp, model)
        except Exception as e:
            await self._log_failure(ctx, st, e)
            raise

    async def run_stream(self, ctx: RequestContext) -> StreamResult:
        self._init(ctx)
        ctx.stream = True
        st = _Run()
        try:
            prep = await self._preflight(ctx, st)
            if prep.validation is not None and self.settings.streaming_mode != "buffered":
                # UC53: output cannot be validated or repaired once bytes are streaming.
                gw = ctx.request.gateway if ctx.request else None
                if gw is not None and gw.response_schema is not None:
                    raise GatewayError(
                        "invalid_request",
                        "gateway.response_schema is not supported with stream=true "
                        "(responses are validated only when not streaming)")
                ctx.flags.append("validation:skipped_stream")
                prep.validation = None
            if self.settings.streaming_mode == "buffered":
                result = await self._buffered(ctx, st, prep)
                return StreamResult(self._buffered_chunks(ctx, result.response), result.headers)
            events, model = await self.router.stream(ctx, prep.candidates, self._builder(prep))
        except Exception as e:
            await self._log_failure(ctx, st, e)
            raise
        st.provider_model = model.model_id
        headers = {
            "X-Gateway-Provider": ctx.provider or model.provider,
            "X-Gateway-Model": ctx.model or model.alias,
            "X-Gateway-Cache": "miss",
            **self._rl_headers(ctx),
        }
        return StreamResult(self._stream_body(ctx, st, prep, events, model), headers)

    # ------------------------------------------------------------------ setup helpers
    def _limits(self):
        if self.limits is None:
            from ..limits import LimitsEnforcer
            self.limits = LimitsEnforcer(self.rate_limiter.kv, self.store, self.settings)
        return self.limits

    def _init(self, ctx: RequestContext) -> None:
        if ctx.request is None or ctx.identity is None:
            raise GatewayError("internal_error", "pipeline requires identity and request")
        if ctx.deadline is None and self.settings.request_deadline_s:
            ctx.deadline = ctx.started + float(self.settings.request_deadline_s)

    @staticmethod
    def _rl_headers(ctx: RequestContext) -> dict[str, str]:
        rl = ctx.rate_limit
        if not rl:
            return dict(ctx.limit_headers)
        return {**ctx.limit_headers, "X-RateLimit-Limit": str(rl["limit"]),
                "X-RateLimit-Remaining": str(rl["remaining"]),
                "X-RateLimit-Reset": str(rl["reset_s"])}

    async def _invoke(self, ctx: RequestContext, st: _Run, prep: _Prepared):
        """Router call; with an active UC53 spec the output is validated/repaired too."""
        if prep.validation is None:
            return await self.router.invoke(ctx, prep.candidates, self._builder(prep))
        try:
            return await invoke_validated(ctx, self.router, prep.candidates,
                                          self._builder(prep), prep.validation)
        except ValidationFailed as vf:  # the model calls were still paid for
            u = vf.resp.usage
            usage = Usage(prompt_tokens=u.input_tokens, completion_tokens=u.output_tokens,
                          total_tokens=u.total_tokens or u.input_tokens + u.output_tokens)
            ctx.usage, ctx.cost_usd = usage, compute_cost(vf.model, usage)
            st.provider_model = vf.model.model_id
            ctx.model, ctx.provider = vf.model.alias, ctx.provider or vf.model.provider
            assert ctx.identity is not None
            await self._safe(self.budgets.record(
                prep.tenant_id, ctx.identity.application_id, usage.total_tokens, ctx.cost_usd,
                self._budget_aliases(prep, vf.model)))
            raise

    @staticmethod
    def _builder(prep: _Prepared):
        req = prep.req
        stop = [req.stop] if isinstance(req.stop, str) else req.stop

        def build(model: ModelConfig) -> ProviderRequest:
            mt = prep.max_tokens
            if mt is not None:
                mt = min(mt, model.max_output_tokens)
            return ProviderRequest(
                model_id=model.model_id, messages=req.messages, temperature=req.temperature,
                top_p=req.top_p, max_tokens=mt, tools=req.tools, tool_choice=req.tool_choice,
                response_format=req.response_format, stop=stop)
        return build

    # ------------------------------------------------------------------ pre-flight
    async def _preflight(self, ctx: RequestContext, st: _Run) -> _Prepared:
        identity = ctx.identity
        req = ctx.request
        assert identity is not None and req is not None
        tenant_id = identity.effective_tenant_id
        alias = req.model

        # RBAC
        with ctx.span("rbac"):
            decision = self.engine.check_permission(identity, "chat:invoke")
            if not decision.allowed:
                await self._safe(audit(self.store, identity, "chat:invoke", f"model:{alias}",
                                       decision, ctx.request_id))
                raise GatewayError("permission_denied", "Permission 'chat:invoke' required")

        # F5 limits & safety: kill switch, consumer/run breakers, loop guard, quotas, TPM,
        # spend caps, concurrency lease. record_post runs from _write_log (exactly once).
        with ctx.span("limits"):
            dec = await self._limits().enforce_pre(ctx, 0)
            ctx.limit_headers = dec.headers
            ctx.max_provider_attempts = dec.max_provider_attempts

        # rate limits: key, tenant, policy
        with ctx.span("rate_limit"):
            await self._rate_limit(ctx, alias)

        # prompt template
        messages = list(req.messages)
        gw = req.gateway
        if gw and gw.prompt_template:
            with ctx.span("template", template=gw.prompt_template):
                messages = await apply_prompt_template(
                    self.store, tenant_id, gw.prompt_template, gw.variables, messages)

        # route resolution + ABAC
        with ctx.span("resolve", alias=alias):
            candidates = await self.router.resolve(alias)
            candidates, eff = await self.engine.filter_candidates(identity, alias, candidates)
        ctx.policy = eff
        if not candidates or not eff.allowed:
            raise GatewayError("model_not_allowed",
                               f"Model '{alias}' is not allowed for this caller")
        max_tokens = req.max_tokens or req.max_completion_tokens
        if eff.max_tokens:
            max_tokens = min(max_tokens, eff.max_tokens) if max_tokens else eff.max_tokens

        # capability + context filtering
        work = req.model_copy(update={"messages": messages, "max_tokens": max_tokens,
                                      "max_completion_tokens": None})
        est = estimate_tokens(messages, work.tools)
        with ctx.span("validate"):
            kept: list[ModelConfig] = []
            errors: list[GatewayError] = []
            for m in candidates:
                try:
                    validate_capabilities(work, m)
                    validate_context(est, max_tokens, m)
                    kept.append(m)
                except GatewayError as e:
                    errors.append(e)
            if not kept:
                raise errors[0]

        # budget
        with ctx.span("budget"):
            reserved = max_tokens or 0  # clamped output reservation
            if reserved:
                reserved = min(reserved, max(m.max_output_tokens for m in kept))
            await self.budgets.check(tenant_id, eff, est + reserved)

        # input guardrails on the ORIGINAL (post-template) text
        guard = await self.store.guardrails.get(tenant_id) or GuardrailPolicy(tenant_id=tenant_id)
        with ctx.span("guardrails_input"):
            verdict = check_input(messages, guard)
        if verdict.action == "block":
            ctx.flags.extend(f"input:{r}" for r in verdict.reasons)
            raise GatewayError("content_policy_violation", "Request blocked by content policy")
        ctx.flags.extend(f"input:{r}" for r in verdict.reasons)
        if guard.moderation.enabled:
            with ctx.span("moderation_input"):
                m_block, m_flag = await moderate_text(
                    "\n".join(message_text(m) for m in messages if m.role in ("user", "tool")),
                    guard.moderation, self.settings)
            ctx.flags.extend(f"input:moderation:{c}" for c in (*m_block, *m_flag))
            if m_block:
                raise GatewayError("content_policy_violation",
                                   "Request blocked by content policy")

        # PII redaction (before cache key, provider call and any log write)
        mode = _effective_pii_mode(guard.pii_mode, gw.pii_mode if gw else None)
        with ctx.span("pii", mode=mode):
            try:
                red_msgs, red_tools, red_rf, counts, mapping = redact_request(
                    messages, mode, guard.pii_types or None, work.tools, work.response_format)
            except PiiBlocked as e:
                ctx.pii_counts = {t: 1 for t in e.types}
                raise
        ctx.pii_counts = dict(counts)
        ctx.pii_mapping = dict(mapping)
        ctx.pii_seed = _placeholder_seed(red_msgs, red_tools, red_rf)

        # RAG: retrieve (query is already redacted), redact + injection-filter chunks, inject
        rag_sources: list[RagSource] | None = None
        rag_hash: str | None = None
        if gw and gw.rag:
            with ctx.span("rag", collection=gw.rag.collection, top_k=gw.rag.top_k,
                          retriever=gw.rag.retriever) as sp:
                red_msgs, rag_sources, rag_hash = await self._apply_rag(
                    ctx, identity, tenant_id, gw.rag, red_msgs, guard, mode, mapping)
                sp.attrs.update(doc_ids=[x.id for x in rag_sources], chunks=len(rag_sources),
                                context_hash=rag_hash)
            est = estimate_tokens(red_msgs, work.tools)
            with ctx.span("validate_rag"):
                ok: list[ModelConfig] = []
                errs: list[GatewayError] = []
                for m in kept:
                    try:
                        validate_context(est, max_tokens, m)
                        ok.append(m)
                    except GatewayError as e:
                        errs.append(e)
                if not ok:
                    raise errs[0]
                kept = ok
            await self.budgets.check(tenant_id, eff, est + reserved)
        redacted = work.model_copy(update={"messages": red_msgs, "tools": red_tools,
                                           "response_format": red_rf})
        ctx.request = redacted  # from here on ctx.request is safe to log

        ctx.retry = guard.retry if guard.retry.max_attempts > 1 else None  # UC54
        prep = _Prepared(candidates=kept, req=redacted, guard=guard, pii_mode=mode,
                         max_tokens=max_tokens, est_input=est, tenant_id=tenant_id,
                         rag_sources=rag_sources, rag_ctx_hash=rag_hash,
                         validation=resolve_spec(req, guard.response_validation))
        if is_cacheable(redacted):
            prep.cache_key = self.cache.make_key(tenant_id, redacted, alias)
        st.prep = prep
        return prep

    async def _apply_rag(self, ctx: RequestContext, identity, tenant_id: str, opts: RagOptions,
                         msgs: list[ChatMessage], guard: GuardrailPolicy, pii_mode: str,
                         mapping: dict[str, str]
                         ) -> tuple[list[ChatMessage], list[RagSource], str]:
        decision = self.engine.check_permission(identity, "rag:read")
        if not decision.allowed:
            raise GatewayError("permission_denied", "Permission 'rag:read' required")
        col = await self.store.rag.get_collection(tenant_id, opts.collection)
        if col is None:  # also the answer for another tenant's collection
            raise GatewayError("not_found", f"RAG collection '{opts.collection}' not found")
        query = ""
        for m in reversed(msgs):
            if m.role == "user":
                query = _PH_PARTS.sub(" ", message_text(m))
                break
        chunks = await self.store.rag.chunks(tenant_id, col.id)
        pool = await get_retriever(opts.retriever).retrieve(
            query, chunks, min(opts.top_k * 3, 60))
        hits = []
        flagged: set[str] = set()
        for h in pool:  # retrieved text is untrusted: drop chunks that look like injections
            if detect_injection(h.chunk.title + "\n" + h.chunk.text):
                if h.chunk.document_id not in flagged:
                    flagged.add(h.chunk.document_id)
                    ctx.flags.append(f"rag_injection:{h.chunk.document_id}")
            elif len(hits) < opts.top_k:
                hits.append(h)
        if pii_mode != "off":  # redact again at retrieval time (policy may have changed)
            state = _seeded_state(mapping)
            for h in hits:
                res = redact_text(h.chunk.text, guard.pii_types or None, state)
                for f in res.findings:
                    ctx.pii_counts[f.type] = ctx.pii_counts.get(f.type, 0) + 1
                h.chunk = h.chunk.model_copy(update={"text": res.text})
        text, digest = build_context_block(hits, opts.mode)
        idx = next((i for i, m in enumerate(msgs) if m.role != "system"), len(msgs))
        out = [*msgs[:idx], ChatMessage(role="system", content=text), *msgs[idx:]]
        sources = [RagSource(id=h.chunk.document_id, title=h.chunk.title, score=h.score,
                             ref=i, chunk=h.chunk.ord) for i, h in enumerate(hits, 1)]
        return out, sources, digest

    async def _rate_limit(self, ctx: RequestContext, alias: str) -> None:
        identity = ctx.identity
        assert identity is not None
        tenant_id = identity.effective_tenant_id
        s = self.settings
        pol = await self.engine.effective_model_policy(identity, alias)
        checks = [
            ("key", identity.api_key_id or identity.subject, s.default_key_rpm),
            ("tenant", tenant_id, s.default_tenant_rpm),
            ("policy", f"{tenant_id}:{identity.application_id or '-'}:{alias}", pol.rpm_limit),
        ]
        for scope, ident, limit in checks:
            r = await self.rate_limiter.hit(scope, ident, limit)
            cur = ctx.rate_limit
            if cur is None or r.remaining < cur["remaining"]:
                ctx.rate_limit = {"limit": r.limit, "remaining": r.remaining, "reset_s": r.reset_s}
            if not r.allowed:
                raise GatewayError(
                    "rate_limit_exceeded", f"Rate limit exceeded ({scope})",
                    headers={"Retry-After": str(r.reset_s), **r.headers()})

    # ------------------------------------------------------------------ cache
    async def _cache_lookup(self, ctx: RequestContext, st: _Run, prep: _Prepared
                            ) -> ChatResult | None:
        if not prep.cache_key:
            return None
        with ctx.span("cache_lookup"):
            cached = await self._safe(self.cache.get(prep.cache_key))
        if cached is None:
            return None
        if prep.validation is not None and not cached.choices[0].message.tool_calls:
            errs, _norm = check_schema_output(cached.choices[0].message.content
                                       if isinstance(cached.choices[0].message.content, str)
                                       else None, prep.validation.schema)
            if errs:  # a hit that fails THIS request's schema is a miss
                return None
            ctx.validation = {"outcome": "valid", "repairs": 0, "errors": [],
                              "source": prep.validation.source, "cached": True}
            ctx.flags.append("validation:valid")
        ctx.cache_hit = True
        ctx.model, ctx.provider = cached.gateway.alias, cached.gateway.provider
        ctx.fallback_used = False
        st.provider_model = cached.gateway.provider_model
        ctx.usage, ctx.cost_usd = cached.usage, 0.0
        resp = self._finalize_response(ctx, prep, cached, cached.gateway.provider,
                                       cached.gateway.provider_model, cost=0.0, attempts=0)
        stored = cached.choices[0].message.content  # un-restored form: safe to log
        await self._log_success(ctx, st, prep, resp,
                                response_text=stored if isinstance(stored, str) else "")
        return ChatResult(resp, self._headers(ctx, resp, "hit"))

    @staticmethod
    def _budget_aliases(prep: _Prepared, model: ModelConfig) -> list[str]:
        return [prep.req.model, model.alias]

    # ------------------------------------------------------------------ completion
    def _output_text_processing(self, prep: _Prepared, text: str, ctx: RequestContext) -> str:
        """Output PII redaction (never restores). Counts merged into ctx.pii_counts."""
        if not (prep.guard.output_pii_redaction and prep.pii_mode != "off") or not text:
            return text
        res = redact_text(text, prep.guard.pii_types or None,
                          _seeded_state(ctx.pii_mapping, ctx.pii_seed))
        for f in res.findings:
            ctx.pii_counts[f.type] = ctx.pii_counts.get(f.type, 0) + 1
        return res.text

    async def _complete(self, ctx, st: _Run, prep: _Prepared, resp, model: ModelConfig
                        ) -> ChatResult:
        u = resp.usage
        usage = Usage(prompt_tokens=u.input_tokens, completion_tokens=u.output_tokens,
                      total_tokens=u.total_tokens or u.input_tokens + u.output_tokens)
        cost = compute_cost(model, usage)
        ctx.usage, ctx.cost_usd = usage, cost
        st.provider_model = model.model_id
        identity = ctx.identity
        assert identity is not None
        # Spend is recorded before output guardrails: a blocked response was still paid for.
        await self._safe(self.budgets.record(prep.tenant_id, identity.application_id,
                                             usage.total_tokens, cost,
                                             self._budget_aliases(prep, model)))
        raw = resp.content or ""
        with ctx.span("guardrails_output"):
            verdict = check_output(raw, prep.guard)
            ctx.flags.extend(f"output:{r}" for r in verdict.reasons)
            if verdict.action == "block":
                raise GatewayError("content_policy_violation", "Response blocked by content policy")
            if prep.guard.moderation.enabled and raw:
                m_block, m_flag = await moderate_text(raw, prep.guard.moderation, self.settings)
                ctx.flags.extend(f"output:moderation:{c}" for c in (*m_block, *m_flag))
                if m_block:
                    raise GatewayError("content_policy_violation",
                                       "Response blocked by content policy")
            redacted_text = self._output_text_processing(prep, raw, ctx)
        message = ChatMessage(role="assistant", content=redacted_text if resp.content is not None
                              else None, tool_calls=resp.tool_calls)
        attempts = max(1, len(ctx.attempts))
        base = ChatCompletionResponse(
            id=completion_id(), created=int(time.time()), model=prep.req.model,
            choices=[Choice(index=0, message=message, finish_reason=resp.finish_reason)],
            usage=usage,
            gateway=GatewayMeta(
                request_id=ctx.request_id, alias=ctx.model or model.alias,
                provider=ctx.provider or model.provider, provider_model=model.model_id,
                cost_usd=cost, cache_hit=False, fallback_used=ctx.fallback_used,
                attempts=attempts, latency_ms=0, rag_sources=prep.rag_sources,
                validation=ctx.validation))
        failed_passed = (ctx.validation or {}).get("outcome") == "failed_passed"
        if prep.cache_key and resp.finish_reason != "content_filter" and not failed_passed:
            # cache the UN-restored form: restoration is per-request (mapping differs per caller)
            await self._safe(self.cache.set(prep.cache_key, base, self.settings.cache_ttl_s))
        final = self._finalize_response(ctx, prep, base, base.gateway.provider, model.model_id,
                                        cost=cost, attempts=attempts)
        await self._log_success(ctx, st, prep, final, response_text=redacted_text)
        return ChatResult(final, self._headers(ctx, final, "miss"))

    def _finalize_response(self, ctx, prep: _Prepared, resp: ChatCompletionResponse, provider: str,
                           provider_model: str, *, cost: float, attempts: int
                           ) -> ChatCompletionResponse:
        """Fresh ids/meta + per-request PII restoration (only in redact_restore mode)."""
        out = resp.model_copy(deep=True)
        mapping = ctx.pii_mapping if prep.pii_mode == "redact_restore" else {}
        msg = out.choices[0].message
        if mapping:
            if isinstance(msg.content, str):
                msg.content = restore_pii(msg.content, mapping)
            msg.tool_calls = _restore_tool_calls(msg.tool_calls, mapping)
        out.id = completion_id()
        out.created = int(time.time())
        out.model = prep.req.model
        out.gateway = out.gateway.model_copy(update={
            "request_id": ctx.request_id, "provider": provider, "provider_model": provider_model,
            "cost_usd": cost, "cache_hit": ctx.cache_hit, "fallback_used": ctx.fallback_used,
            "attempts": attempts, "latency_ms": int((time.monotonic() - ctx.started) * 1000),
            "pii_redactions": dict(ctx.pii_counts), "guardrail_flags": list(ctx.flags),
            "rag_sources": prep.rag_sources, "validation": ctx.validation})
        return out

    def _headers(self, ctx: RequestContext, resp: ChatCompletionResponse, cache: str
                 ) -> dict[str, str]:
        g = resp.gateway
        return {
            "X-Request-ID": ctx.request_id, "X-Gateway-Provider": g.provider,
            "X-Gateway-Model": g.alias, "X-Gateway-Cost-USD": f"{g.cost_usd:.6f}",
            "X-Gateway-Cache": cache, **self._rl_headers(ctx),
        }

    # ------------------------------------------------------------------ buffered streaming
    async def _buffered(self, ctx, st: _Run, prep: _Prepared) -> ChatResult:
        resp, model = await self._invoke(ctx, st, prep)
        return await self._complete(ctx, st, prep, resp, model)

    async def _buffered_chunks(self, ctx: RequestContext, resp: ChatCompletionResponse
                               ) -> AsyncIterator[str]:
        msg = resp.choices[0].message
        base = dict(id=resp.id, created=resp.created, model=resp.model)
        yield _sse(ChatCompletionChunk(**base, choices=[ChunkChoice(
            delta=ChoiceDelta(role="assistant", content=""))]))
        if isinstance(msg.content, str) and msg.content:
            yield _sse(ChatCompletionChunk(**base, choices=[ChunkChoice(
                delta=ChoiceDelta(content=msg.content))]))
        if msg.tool_calls:
            deltas = [ToolCallDelta(index=i, id=c.id, type="function", function=c.function)
                      for i, c in enumerate(msg.tool_calls)]
            yield _sse(ChatCompletionChunk(**base, choices=[ChunkChoice(
                delta=ChoiceDelta(tool_calls=deltas))]))
        yield _sse(ChatCompletionChunk(
            **base, choices=[ChunkChoice(delta=ChoiceDelta(),
                                         finish_reason=resp.choices[0].finish_reason)],
            usage=resp.usage, gateway=resp.gateway))
        yield "data: [DONE]\n\n"

    # ------------------------------------------------------------------ true streaming
    async def _stream_body(self, ctx: RequestContext, st: _Run, prep: _Prepared,
                           events: AsyncIterator, model: ModelConfig) -> AsyncIterator[str]:
        identity = ctx.identity
        assert identity is not None
        cid, created, alias = completion_id(), int(time.time()), prep.req.model
        base = dict(id=cid, created=created, model=alias)
        proc = _StreamText(prep.guard, prep.guard.output_pii_redaction and prep.pii_mode != "off",
                           ctx.pii_mapping if prep.pii_mode == "redact_restore" else {},
                           ctx.pii_counts, ctx.pii_seed)
        tool_bufs: dict[int, str] = {}
        redacted_parts: list[str] = []
        raw_parts: list[str] = []
        usage_ev = None
        finish: str | None = None
        saw_tools = False
        error: GatewayError | None = None
        completed = False
        usage: Usage | None = None
        cost = 0.0
        try:
            try:
                yield _sse(ChatCompletionChunk(**base, choices=[ChunkChoice(
                    delta=ChoiceDelta(role="assistant", content=""))]))
                async for ev in events:
                    if ev.delta:
                        raw_parts.append(ev.delta)
                        red, final = proc.feed(ev.delta)
                        if red:
                            redacted_parts.append(red)
                        if final:
                            yield _sse(ChatCompletionChunk(**base, choices=[ChunkChoice(
                                delta=ChoiceDelta(content=final))]))
                    if ev.tool_call_deltas:
                        saw_tools = True
                        deltas = [ToolCallDelta.model_validate(d) for d in ev.tool_call_deltas]
                        if proc.mapping:
                            deltas = _restore_tool_deltas(deltas, proc.mapping, tool_bufs)
                        yield _sse(ChatCompletionChunk(**base, choices=[ChunkChoice(
                            delta=ChoiceDelta(tool_calls=deltas))]))
                    if ev.finish_reason:
                        finish = ev.finish_reason
                    if ev.usage:
                        usage_ev = ev.usage
                if proc.mapping and any(tool_bufs.values()):
                    tail = [ToolCallDelta(index=i, function=ToolCallDeltaFunction(
                        arguments=restore_pii(b, proc.mapping)))
                        for i, b in sorted(tool_bufs.items()) if b]
                    tool_bufs.clear()
                    yield _sse(ChatCompletionChunk(**base, choices=[ChunkChoice(
                        delta=ChoiceDelta(tool_calls=tail))]))
                red, final = proc.flush()
                if red:
                    redacted_parts.append(red)
                if final:
                    yield _sse(ChatCompletionChunk(**base, choices=[ChunkChoice(
                        delta=ChoiceDelta(content=final))]))
                completed = True
            except ProviderError as e:
                error = to_gateway_error(e)
            except GatewayError as e:
                error = e
                if e.code == "content_policy_violation":
                    ctx.flags.append(proc.block_flag or "output:blocked_term")
            except Exception:  # noqa: BLE001
                log.exception("stream failure request_id=%s", ctx.request_id)
                error = GatewayError("internal_error", "Internal server error")

            raw_text = "".join(raw_parts)
            if error is None:
                usage = self._stream_usage(prep, usage_ev, raw_text)
                cost = compute_cost(model, usage)
                ctx.usage, ctx.cost_usd = usage, cost
                verdict = check_output(raw_text, prep.guard)
                ctx.flags.extend(f"output:{r}" for r in verdict.reasons)
                if prep.guard.moderation.enabled and raw_text:
                    m_block, m_flag = await moderate_text(
                        raw_text, prep.guard.moderation, self.settings)
                    ctx.flags.extend(f"output:moderation:{c}" for c in (*m_block, *m_flag))
                    if m_block:
                        verdict = verdict.model_copy(update={"action": "block"})
                reason = finish or ("tool_calls" if saw_tools else "stop")
                if verdict.action == "block":
                    reason = "content_filter"
                    st.extra["output_blocked"] = True
                meta = GatewayMeta(
                    request_id=ctx.request_id, alias=ctx.model or model.alias,
                    provider=ctx.provider or model.provider, provider_model=model.model_id,
                    cost_usd=cost, cache_hit=False, fallback_used=ctx.fallback_used,
                    attempts=max(1, len(ctx.attempts)),
                    latency_ms=int((time.monotonic() - ctx.started) * 1000),
                    pii_redactions=dict(ctx.pii_counts), guardrail_flags=list(ctx.flags),
                    rag_sources=prep.rag_sources)
                yield _sse(ChatCompletionChunk(
                    **base, choices=[ChunkChoice(delta=ChoiceDelta(), finish_reason=reason)],
                    usage=usage, gateway=meta))
            else:
                body = json.dumps(error.envelope(ctx.request_id))
                yield f"data: {body}\n\n"
            yield "data: [DONE]\n\n"
        finally:
            with anyio.CancelScope(shield=True):
                await self._finish_stream(ctx, st, prep, model, events, error, completed,
                                          usage, cost, "".join(redacted_parts), "".join(raw_parts))

    @staticmethod
    def _stream_usage(prep: _Prepared, ev, text: str) -> Usage:
        if ev is not None and (ev.total_tokens or ev.input_tokens or ev.output_tokens):
            return Usage(prompt_tokens=ev.input_tokens, completion_tokens=ev.output_tokens,
                         total_tokens=ev.total_tokens or ev.input_tokens + ev.output_tokens)
        out = math.ceil(len(text) / 4)
        return Usage(prompt_tokens=prep.est_input, completion_tokens=out,
                     total_tokens=prep.est_input + out)

    async def _finish_stream(self, ctx, st, prep, model, events, error, completed, usage, cost,
                             redacted_text: str, raw_text: str) -> None:
        try:
            close = getattr(events, "aclose", None)
            if close is not None:
                await close()
        except Exception:  # noqa: BLE001
            pass
        identity = ctx.identity
        assert identity is not None
        if usage is None and raw_text:  # partial output (error / disconnect): bill an estimate
            usage = self._stream_usage(prep, None, raw_text)
            cost = compute_cost(model, usage)
            ctx.usage, ctx.cost_usd = usage, cost
        if usage is not None:
            await self._safe(self.budgets.record(prep.tenant_id, identity.application_id,
                                                 usage.total_tokens, cost,
                                                 self._budget_aliases(prep, model)))
        if error is not None:
            status = "blocked" if error.code in BLOCKED_CODES else "error"
            await self._write_log(ctx, st, status, error.status, error.code, redacted_text)
        elif not completed:
            await self._write_log(ctx, st, "error", 499, "client_disconnected", redacted_text)
        elif st.extra.get("output_blocked"):
            await self._write_log(ctx, st, "blocked", 200, "content_policy_violation",
                                  redacted_text)
        else:
            await self._write_log(ctx, st, "success", 200, None, redacted_text)
            await self._audit_allow(ctx)

    # ------------------------------------------------------------------ logging
    async def _safe(self, coro):
        """Await a best-effort side effect; failures are logged, never raised."""
        try:
            return await coro
        except Exception:  # noqa: BLE001
            log.exception("non-critical pipeline side effect failed")
            return None

    async def _audit_allow(self, ctx: RequestContext) -> None:
        assert ctx.identity is not None and ctx.request is not None
        await self._safe(audit(self.store, ctx.identity, "chat:invoke",
                               f"model:{ctx.request.model}", "allow", ctx.request_id))

    async def _log_success(self, ctx, st: _Run, prep: _Prepared, resp: ChatCompletionResponse,
                           response_text: str | None = None) -> None:
        await self._write_log(ctx, st, "success", 200, None, response_text)
        await self._audit_allow(ctx)

    async def _log_failure(self, ctx: RequestContext, st: _Run, exc: Exception) -> None:
        if isinstance(exc, GatewayError):
            code, http = exc.code, exc.status
        else:
            code, http = "internal_error", 500
        status = "blocked" if code in BLOCKED_CODES else "error"
        await self._write_log(ctx, st, status, http, code, None)

    def _preview(self, ctx: RequestContext, st: _Run, response_text: str | None
                 ) -> tuple[str | None, str | None]:
        if not self.settings.log_prompts or st.prep is None or ctx.request is None:
            return None, None  # off by default; also never preview pre-redaction text
        prompt = "\n".join(message_text(m) for m in ctx.request.messages)[:_PREVIEW_CHARS]
        resp = response_text[:_PREVIEW_CHARS] if response_text else None
        if resp and st.prep.pii_mode != "off":  # defence in depth: previews are always redacted
            resp = redact_text(resp, st.prep.guard.pii_types or None).text
        return prompt, resp

    async def _write_log(self, ctx: RequestContext, st: _Run, status: str, http_status: int,
                         error_code: str | None, response_text: str | None) -> None:
        if st.logged or ctx.identity is None or ctx.request is None:
            return
        st.logged = True
        await self._safe(self._limits().record_post(
            ctx, None if ctx.cache_hit else ctx.usage, ctx.cost_usd,
            "ok" if status == "success" else (error_code or "error")))
        try:
            prompt_preview, response_preview = self._preview(ctx, st, response_text)
            usage = ctx.usage or Usage()
            ident = ctx.identity
            user = user_ref(self.settings.effective_pepper, ident.effective_tenant_id,
                            ident.user_id or ctx.request.user)
            rec = RequestLogDetail(
                request_id=ctx.request_id, created_at=datetime.now(UTC),
                tenant_id=ident.effective_tenant_id, application_id=ident.application_id,
                api_key_id=ident.api_key_id, user_id=user,
                model_alias=ctx.request.model, provider=ctx.provider,
                provider_model=st.provider_model, status=status, http_status=http_status,
                error_code=error_code, input_tokens=usage.prompt_tokens,
                output_tokens=usage.completion_tokens, cost_usd=ctx.cost_usd,
                latency_ms=int((time.monotonic() - ctx.started) * 1000),
                cache_hit=ctx.cache_hit, fallback_used=ctx.fallback_used, stream=ctx.stream,
                attempts=list(ctx.attempts), spans=list(ctx.spans),
                pii_counts=dict(ctx.pii_counts), guardrail_flags=list(ctx.flags),
                prompt_preview=prompt_preview, response_preview=response_preview)
            await self.store.logs.insert(rec)
        except Exception:  # noqa: BLE001 - must never mask the original error
            log.exception("request log write failed request_id=%s", ctx.request_id)
        if status == "success":  # F6 phase 2: policy-gated, sampled, redacted eval capture
            await self._safe(capture_sample(self.store, ctx, response_text))
        log_event(log, "chat.request", request_id=ctx.request_id,
                  tenant=ctx.identity.effective_tenant_id,
                  alias=ctx.request.model, status=status, http_status=http_status,
                  error_code=error_code, provider=ctx.provider, cache_hit=ctx.cache_hit,
                  latency_ms=int((time.monotonic() - ctx.started) * 1000),
                  input_tokens=(ctx.usage.prompt_tokens if ctx.usage else 0),
                  output_tokens=(ctx.usage.completion_tokens if ctx.usage else 0))
        try:
            export_spans(ctx)
        except Exception:  # noqa: BLE001
            pass


__all__ = ["ChatPipeline", "ChatResult", "StreamResult", "BLOCKED_CODES"]
