"""Embedding adapters (OpenAI-compatible, Gemini, mock) and the embedding service.

`EmbeddingService.embed` is the full data-plane path used by POST /v1/embeddings (authz,
rate limit, budget, PII, cache, provider, cost, request log). `embed_texts` is the light
helper for in-process callers (e.g. RAG): no identity/authz, but PII redaction, cache and
provider fallback still apply.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import re
import struct
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from ..billing.pricing import compute_cost
from ..contracts.admin import RequestLogDetail
from ..contracts.chat import Usage
from ..contracts.errors import GatewayError
from ..contracts.identity import Identity
from ..contracts.policy import GuardrailPolicy
from ..contracts.provider import (
    ProviderError,
    ProviderNotConfigured,
    ProviderUnavailable,
    to_gateway_error,
)
from ..contracts.registry import ModelConfig
from ..core.userref import user_ref
from ..guardrails import PiiBlocked, check_input, redact_text
from ..limits.errors import LimitError
from .base import post_json

log = logging.getLogger("gateway.embeddings")

MAX_INPUTS = 256
MAX_CHARS_PER_INPUT = 100_000
MAX_TOTAL_CHARS = 500_000
MOCK_DIM = 256
MAX_DIM = 4096
CACHE_TTL_S = 24 * 3600

_WORD = re.compile(r"\w+", re.UNICODE)


def estimate_text_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / 4)) if text else 0


# --------------------------------------------------------------------------- vectors
def mock_vector(text: str, dim: int = MOCK_DIM) -> list[float]:
    """Deterministic hashed bag-of-words vector, L2-normalised."""
    vec = [0.0] * dim
    words = _WORD.findall(text.lower())
    if not words:
        vec[0] = 1.0
        return vec
    for w in words:
        h = hashlib.blake2b(w.encode(), digest_size=8).digest()
        n = int.from_bytes(h, "big")
        idx = n % dim
        sign = 1.0 if (n >> 40) & 1 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 8) for v in vec]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def encode_base64(vec: list[float]) -> str:
    return base64.b64encode(struct.pack(f"<{len(vec)}f", *vec)).decode()


# --------------------------------------------------------------------------- adapters
@dataclass
class EmbedResult:
    vectors: list[list[float]]
    input_tokens: int = 0


class Embedder(Protocol):
    name: str

    async def embed(self, model_id: str, texts: list[str], dimensions: int | None,
                    timeout_s: float) -> EmbedResult: ...


class MockEmbedder:
    name = "mock"

    async def embed(self, model_id, texts, dimensions, timeout_s) -> EmbedResult:
        if model_id == "mock-embed-fail":
            raise ProviderUnavailable("mock", "mock-embed-fail: simulated outage", 503)
        dim = dimensions or MOCK_DIM
        return EmbedResult([mock_vector(t, dim) for t in texts],
                           sum(estimate_text_tokens(t) for t in texts))


class OpenAIEmbedder:
    """POST {base_url}/embeddings (OpenAI, Mistral, Together, Ollama /v1 ...)."""

    def __init__(self, provider) -> None:
        self.p = provider
        self.name = provider.name

    async def embed(self, model_id, texts, dimensions, timeout_s) -> EmbedResult:
        payload: dict[str, Any] = {"model": model_id, "input": texts, "encoding_format": "float"}
        if dimensions:
            payload["dimensions"] = dimensions
        headers = {"content-type": "application/json"}
        key = self.p._key()
        if key:
            headers["authorization"] = f"Bearer {key}"
        data = await post_json(self.p._client(), self.name, f"{self.p.base_url}/embeddings",
                               headers, payload, timeout_s)
        rows = sorted(data.get("data") or [], key=lambda r: r.get("index", 0))
        vecs = [list(map(float, r.get("embedding") or [])) for r in rows]
        if len(vecs) != len(texts):
            raise ProviderUnavailable(self.name, "embedding count mismatch", 200)
        usage = data.get("usage") or {}
        toks = int(usage.get("prompt_tokens") or usage.get("total_tokens")
                   or sum(estimate_text_tokens(t) for t in texts))
        return EmbedResult(vecs, toks)


class GeminiEmbedder:
    """POST {base}/models/{model}:batchEmbedContents."""

    def __init__(self, provider) -> None:
        self.p = provider
        self.name = provider.name

    async def embed(self, model_id, texts, dimensions, timeout_s) -> EmbedResult:
        model = model_id if model_id.startswith("models/") else f"models/{model_id}"
        reqs = []
        for t in texts:
            r: dict[str, Any] = {"model": model, "content": {"parts": [{"text": t}]}}
            if dimensions:
                r["outputDimensionality"] = dimensions
            reqs.append(r)
        url = f"{self.p.base_url}/{model}:batchEmbedContents"
        data = await post_json(self.p._check(), self.name, url, self.p._headers(),
                               {"requests": reqs}, timeout_s)
        vecs = [list(map(float, e.get("values") or [])) for e in data.get("embeddings") or []]
        if len(vecs) != len(texts):
            raise ProviderUnavailable(self.name, "embedding count mismatch", 200)
        return EmbedResult(vecs, sum(estimate_text_tokens(t) for t in texts))


def get_embedder(providers: Any, settings: Any, model: ModelConfig) -> Embedder | None:
    """Embedder for the model's provider; mock substitutes when unconfigured and allowed."""
    name = model.provider
    if name == "mock":
        return MockEmbedder()
    try:
        adapter = providers.get(name)
    except ProviderNotConfigured:
        return MockEmbedder() if settings.effective_mock_fallback else None
    if name == "gemini":
        return GeminiEmbedder(adapter)
    if hasattr(adapter, "make_embedder"):  # adapters with a non-standard embeddings URL
        return adapter.make_embedder()
    if hasattr(adapter, "base_url") and hasattr(adapter, "_client"):
        return OpenAIEmbedder(adapter)
    return None  # e.g. anthropic / bedrock have no embeddings endpoint wired


# --------------------------------------------------------------------------- service
@dataclass
class EmbedOutcome:
    vectors: list[list[float]]
    prompt_tokens: int
    billed_tokens: int
    cost_usd: float
    alias: str
    provider: str
    provider_model: str
    cache_hits: int
    pii_counts: dict[str, int] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)
    attempts: int = 1
    rate_limit: dict[str, Any] | None = None


def validate_inputs(texts: Any) -> list[str]:
    if isinstance(texts, str):
        texts = [texts]
    if not isinstance(texts, list) or not texts:
        raise GatewayError("invalid_request", "input must be a non-empty string or list of strings")
    if len(texts) > MAX_INPUTS:
        raise GatewayError("invalid_request", f"input may contain at most {MAX_INPUTS} items")
    total = 0
    for i, t in enumerate(texts):
        if not isinstance(t, str):
            raise GatewayError("invalid_request", f"input[{i}] must be a string")
        if not t.strip():
            raise GatewayError("invalid_request", f"input[{i}] must not be empty")
        if len(t) > MAX_CHARS_PER_INPUT:
            raise GatewayError("invalid_request",
                               f"input[{i}] exceeds {MAX_CHARS_PER_INPUT} characters")
        total += len(t)
    if total > MAX_TOTAL_CHARS:
        raise GatewayError("invalid_request", f"total input exceeds {MAX_TOTAL_CHARS} characters")
    return texts


def _cache_key(tenant_id: str, model: ModelConfig, dims: int | None, text: str) -> str:
    raw = json.dumps([tenant_id, model.provider, model.model_id, dims, text],
                     ensure_ascii=False, separators=(",", ":"))
    return "emb:" + hashlib.sha256(raw.encode()).hexdigest()


class EmbeddingService:
    def __init__(self, st: Any) -> None:  # st = app.state
        self.st = st

    # -- shared core ----------------------------------------------------------------
    async def _guard(self, tenant_id: str) -> GuardrailPolicy:
        g = await self.st.store.guardrails.get(tenant_id)
        return g or GuardrailPolicy(tenant_id=tenant_id)

    @staticmethod
    def _redact(texts: list[str], guard: GuardrailPolicy, counts: dict[str, int],
                flags: list[str]) -> list[str]:
        verdict = check_input([{"role": "user", "content": t} for t in texts], guard)
        flags.extend(f"input:{r}" for r in verdict.reasons)
        if verdict.action == "block":
            raise GatewayError("content_policy_violation", "Request blocked by content policy")
        if guard.pii_mode == "off":
            return list(texts)
        out = []
        for t in texts:
            res = redact_text(t, guard.pii_types or None)
            for f in res.findings:
                counts[f.type] = counts.get(f.type, 0) + 1
            out.append(res.text)
        if guard.pii_mode == "block" and counts:
            raise PiiBlocked(list(counts))
        return out

    async def _vectors(self, tenant_id: str, candidates: list[ModelConfig], texts: list[str],
                       dims: int | None) -> tuple[list[list[float]], int, ModelConfig, set[int], int, str]:
        """-> (vectors, billed_tokens, model, cache-hit indices, attempts, provider name). `texts` already redacted."""
        st = self.st
        timeout = float(st.settings.provider_timeout_s)
        last: ProviderError | None = None
        attempts = 0
        for model in candidates:
            name = f"{model.provider}:{model.model_id}"
            if not await st.breaker.allow(name):
                continue
            embedder = get_embedder(st.providers, st.settings, model)
            if embedder is None:
                continue
            keys = [_cache_key(tenant_id, model, dims, t) for t in texts]
            vecs: list[list[float] | None] = [None] * len(texts)
            hit_idx: set[int] = set()
            for i, k in enumerate(keys):
                raw = await st.kv.get(k)
                if raw:
                    try:
                        vecs[i] = json.loads(raw)
                        hit_idx.add(i)
                    except ValueError:
                        pass
            miss = [i for i, v in enumerate(vecs) if v is None]
            billed = 0
            if miss:
                attempts += 1
                try:
                    res = await embedder.embed(model.model_id, [texts[i] for i in miss], dims,
                                               timeout)
                except ProviderError as e:
                    last = e
                    if e.retryable:
                        await st.breaker.record_failure(name)
                    continue
                await st.breaker.record_success(name)
                billed = res.input_tokens
                for j, i in enumerate(miss):
                    vecs[i] = res.vectors[j]
                    await st.kv.set(keys[i], json.dumps(res.vectors[j]), ttl_s=CACHE_TTL_S)
            return [v or [] for v in vecs], billed, model, hit_idx, attempts, embedder.name
        if last is not None:
            raise to_gateway_error(last)
        raise GatewayError("all_providers_unavailable", "No provider is available")

    @staticmethod
    def _embedding_candidates(cands: list[ModelConfig], alias: str) -> list[ModelConfig]:
        ok = [m for m in cands if m.capabilities.embeddings]
        if not ok:
            raise GatewayError("capability_not_supported",
                               f"Model '{alias}' is not an embedding model; use "
                               "/v1/chat/completions")
        return ok

    # -- full data-plane path -------------------------------------------------------
    async def embed(self, identity: Identity, request_id: str, alias: str, texts: list[str],
                    dimensions: int | None = None) -> EmbedOutcome:
        started = time.monotonic()
        tenant_id = identity.effective_tenant_id
        out_state: dict[str, Any] = {"counts": {}, "flags": [], "model": None, "usage": None,
                                     "cost": 0.0, "hits": 0, "attempts": 0}
        try:
            out = await self._embed_inner(identity, request_id, alias, texts, dimensions,
                                          tenant_id, started, out_state)
            await self._limits_post(out_state, "ok")
            return out
        except Exception as e:
            code = e.code if isinstance(e, GatewayError) else "internal_error"
            http = e.status if isinstance(e, GatewayError) else 500
            await self._limits_post(out_state, code)
            await self._log(identity, request_id, alias, started, out_state,
                            "blocked" if code in ("content_policy_violation", "pii_blocked")
                            else "error", http, code)
            raise

    async def _limits_post(self, s: dict[str, Any], status: str) -> None:
        lctx = s.pop("lctx", None)
        if lctx is not None:
            await self._limits().record_post(lctx, s.get("usage") or Usage(),
                                             s.get("cost", 0.0), status)

    def _limits(self):
        from ..limits import get_enforcer
        return get_enforcer(self.st)

    async def _embed_inner(self, identity, request_id, alias, texts, dimensions, tenant_id,
                           started, s) -> EmbedOutcome:
        st = self.st
        engine = st.engine
        d = engine.check_permission(identity, "chat:invoke")
        if not d.allowed:
            raise GatewayError("permission_denied", "Permission 'chat:invoke' required")
        if dimensions is not None and not (1 <= dimensions <= MAX_DIM):
            raise GatewayError("invalid_request", f"dimensions must be between 1 and {MAX_DIM}")

        # rate limits: key, tenant, policy (same scopes/identities as the chat pipeline)
        pol = await engine.effective_model_policy(identity, alias)
        rl: dict[str, Any] | None = None
        for scope, ident, limit in (
            ("key", identity.api_key_id or identity.subject, st.settings.default_key_rpm),
            ("tenant", tenant_id, st.settings.default_tenant_rpm),
            ("policy", f"{tenant_id}:{identity.application_id or '-'}:{alias}", pol.rpm_limit),
        ):
            r = await st.rate_limiter.hit(scope, ident, limit)
            if rl is None or r.remaining < rl["remaining"]:
                rl = {"limit": r.limit, "remaining": r.remaining, "reset_s": r.reset_s}
            if not r.allowed:
                raise GatewayError("rate_limit_exceeded", f"Rate limit exceeded ({scope})",
                                   headers={"Retry-After": str(r.reset_s), **r.headers()})

        cands = await st.router.resolve(alias)
        cands, eff = await engine.filter_candidates(identity, alias, cands)
        if not cands or not eff.allowed:
            raise GatewayError("model_not_allowed",
                               f"Model '{alias}' is not allowed for this caller")
        cands = self._embedding_candidates(cands, alias)

        est = sum(estimate_text_tokens(t) for t in texts)
        for m in cands:
            if est > m.context_window * len(texts):
                raise GatewayError("context_length_exceeded", "Input too long for model")
        await st.budgets.check(tenant_id, eff, est)  # input tokens only
        # F5 limits: pauses, consumer breaker, quotas, TPM, spend caps, concurrency (like chat)
        from ..limits.enforcer import LightCtx
        lim = self._limits()
        keep = []
        for m in cands:
            if not await lim.is_provider_paused(m.provider):
                keep.append(m)
        s["lctx"] = LightCtx(identity, request_id, alias)
        await lim.enforce_pre(s["lctx"], est)
        if not keep:
            raise LimitError("service_paused", "All providers for this model are paused",
                             details={"kind": "provider"}, retry_after=30)
        cands = keep

        guard = await self._guard(tenant_id)
        counts: dict[str, int] = s["counts"]
        try:
            red = self._redact(texts, guard, counts, s["flags"])
        except PiiBlocked as e:
            s["counts"] = {t: 1 for t in e.types}
            raise
        vecs, billed, model, hit_idx, attempts, pname = await self._vectors(
            tenant_id, cands, red, dimensions)
        hits = len(hit_idx)
        s["model"], s["hits"], s["attempts"], s["provider"] = model, hits, attempts, pname
        cost = compute_cost(model, Usage(prompt_tokens=billed, total_tokens=billed))
        # tokens served from cache are reported (estimated) but not billed
        prompt_tokens = billed + sum(estimate_text_tokens(t) for i, t in enumerate(red)
                                     if i in hit_idx)
        s["usage"], s["cost"] = Usage(prompt_tokens=billed, total_tokens=billed), cost
        await self._safe(st.budgets.record(tenant_id, identity.application_id, billed, cost,
                                           [alias, model.alias]))
        out = EmbedOutcome(
            vectors=vecs, prompt_tokens=prompt_tokens, billed_tokens=billed, cost_usd=cost,
            alias=alias, provider=pname, provider_model=model.model_id,
            cache_hits=hits, pii_counts=dict(counts), flags=list(s["flags"]),
            attempts=attempts, rate_limit=rl)
        await self._log(identity, request_id, alias, started, s, "success", 200, None)
        return out

    async def _log(self, identity, request_id, alias, started, s, status, http, code) -> None:
        st = self.st
        model: ModelConfig | None = s.get("model")
        usage: Usage = s.get("usage") or Usage()
        try:
            rec = RequestLogDetail(
                request_id=request_id, created_at=datetime.now(UTC),
                tenant_id=identity.effective_tenant_id, application_id=identity.application_id,
                api_key_id=identity.api_key_id, user_id=user_ref(st.settings.effective_pepper, identity.effective_tenant_id, identity.user_id),
                model_alias=alias, provider=s.get("provider"),
                provider_model=model.model_id if model else None, status=status,
                http_status=http, error_code=code, input_tokens=usage.prompt_tokens,
                output_tokens=0, cost_usd=s.get("cost", 0.0),
                latency_ms=int((time.monotonic() - started) * 1000),
                cache_hit=bool(s.get("hits")) and s.get("attempts", 0) == 0,
                fallback_used=False, stream=False, attempts=[], spans=[],
                pii_counts=dict(s["counts"]), guardrail_flags=list(s["flags"]))
            await st.store.logs.insert(rec)
        except Exception:  # noqa: BLE001
            log.exception("embedding log write failed request_id=%s", request_id)

    @staticmethod
    async def _safe(coro):
        try:
            return await coro
        except Exception:  # noqa: BLE001
            log.exception("non-critical embedding side effect failed")


async def embed_texts(app_state: Any, tenant_id: str, model: str, texts: list[str],
                      dimensions: int | None = None) -> list[list[float]]:
    """In-process helper (e.g. for RAG). No authz/rate limit/budget; PII redaction (tenant
    policy), per-tenant cache and provider fallback still apply. `model` is an alias."""
    texts = validate_inputs(texts)
    svc = EmbeddingService(app_state)
    cands = await app_state.router.resolve(model)
    cands = svc._embedding_candidates(cands, model)
    guard = await svc._guard(tenant_id)
    red = svc._redact(texts, guard, {}, [])
    vecs, *_ = await svc._vectors(tenant_id, cands, red, dimensions)
    return vecs


__all__ = ["EmbeddingService", "embed_texts", "mock_vector", "cosine"]
