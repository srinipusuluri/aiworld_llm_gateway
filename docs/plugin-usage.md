# Using the gateway as a plugin

**Base URL:** `https://<your-gateway>.vercel.app` (OpenAI clients: `<base>/v1`).

**Auth headers:** `X-API-Key: sk-gw-...` or `Authorization: Bearer sk-gw-...`. Other Bearer tokens are treated as JWTs. Sending both an X-API-Key and a non-`sk-gw` Bearer gives 401 `ambiguous_credentials`.

**Endpoints:** `POST /v1/chat/completions` (OpenAI shape, plus `gateway` object in the response), `GET /v1/models`, `POST /v1/gateway/chat` (simplified), `POST /chat` (legacy).

**Model aliases:** `model` is a gateway alias or route (not a provider model id). List what your key may use with `GET /v1/models`.

**Gateway options** (request field `gateway`): `cache` (bool), `fallback` (default true), `pii_mode` (`off|redact|redact_restore|block`; can only tighten tenant policy), `prompt_template` (`name` or `name@3`), `variables`, `tags`.

**Response extras:** `gateway` = `{request_id, alias, provider, provider_model, cost_usd, cache_hit, fallback_used, attempts, latency_ms, pii_redactions, guardrail_flags}`. Headers: `X-Request-ID`, `X-Gateway-Provider/Model/Cost-USD/Cache`, `X-RateLimit-*`. Streaming: SSE chunks, final chunk carries `usage` and `gateway`, then `data: [DONE]`.

**Tools are never executed by the gateway.** It passes `tools` to the provider and returns `tool_calls`; the caller runs them.

**Errors:** `{"error":{message,type,code,param,request_id}}`.
- 400 `invalid_request`, `capability_not_supported`, `context_length_exceeded`, `content_policy_violation`, `pii_blocked`, `template_not_found`
- 401 `missing_credentials`, `invalid_api_key`, `key_revoked`, `key_expired`, `invalid_token`, `ambiguous_credentials`
- 403 `permission_denied`, `model_not_allowed`, `tenant_access_denied`
- 404 `model_not_found`, `not_found`
- 429 `rate_limit_exceeded` (see `Retry-After`), `quota_exceeded`
- 502 `provider_error`; 503 `all_providers_unavailable`; 504 `upstream_timeout`

**Clients:** TypeScript `packages/sdk-ts` (`@llm-gateway/sdk`), MCP `packages/mcp-server`, and `examples/` (OpenAI Python/Node, curl, LangChain).

## Other protocols and extra endpoints (UC22-UC70)

- **Anthropic SDK / Claude agents:** `base_url=<base>` (the SDK appends `/v1/messages`), `api_key=sk-gw-...`. Supports non-stream, SSE, `tool_use`/`tool_result` and `POST /v1/messages/count_tokens`. Errors use the Anthropic shape.
- **Embeddings:** `POST /v1/embeddings` (OpenAI shape; `encoding_format` float or base64).
- **Batch:** `POST /v1/batch/chat` (synchronous) or `POST /v1/batch/jobs` + `POST /v1/batch/jobs/{id}/run?limit=N` (sliced; needs a scheduler that POSTs).
- **MCP:** `POST /mcp` (JSON-RPC over HTTP: `initialize`, `tools/list`, `tools/call`) with your API key; tool REST API under `/v1/tools`, approvals under `/v1/tools/approvals/*`.
- **RAG:** collections and documents under `/v1/rag/*`; use `gateway.rag = {collection, top_k}` on a chat call for grounded answers with citations.
- **Structured output:** `gateway.response_schema` (+ `max_repairs`, `on_validation_fail`) or OpenAI `response_format`; failure after repairs is `502 response_validation_failed`. Not available with `stream=true`.
- **Agent run limits:** send `X-Gateway-Run-Id` so run-level call and tool-iteration caps apply; inspect with `GET /v1/runs/{id}`.
- **Feedback:** `POST /v1/feedback` attaches a thumbs/label to a request id of your tenant.
- **More gateway options:** `gateway.retry` is tenant policy, not per request; region pinning, retention and limits are admin policies.
- **More error codes:** `response_validation_failed` (502), `loop_detected`, `consumer_circuit_open`, `run_limit_exceeded` (429), `paused` (503), `approval_required` (202 on tool invoke), `approval_invalid`, `tenant_access_denied`.

Real request/response pairs for every use case: `apps/console/docs-src/use-case-io.html` (served at `/docs/use-case-io.html`).
