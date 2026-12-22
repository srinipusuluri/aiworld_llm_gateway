# Use cases

Names follow `UCnn · Type › Subtype › Name` (see `docs/use-case-taxonomy.md`). Run any of them with
`apps/gateway/.venv/bin/python demo/run_usecases.py --only UCnn`; filter with `--type` / `--subtype`. Each scenario creates a sandbox
tenant `ucnn-sandbox` (visible on the Tenants / Logs pages), so the console shows exactly what the scenario did. Load history first with
`demo/load_demo_data.py` for populated dashboards.

## Core LLM Access

### UC01 · Core LLM Access › Chat completion › OpenAI-compatible chat + model list
* **Business scenario:** a CRM team points any OpenAI client at the gateway and lists the models its key may use.
* **Demonstrates:** `/v1/chat/completions`, `/v1/models` filtered by policy, `gateway` meta and `X-Gateway-*` / `X-RateLimit-*` headers.
* **Run:** `demo/run_usecases.py --only UC01` · **Console:** Playground, Logs.
* **Expected:** 200, OpenAI shape, usage adds up, `premium` not listed for acme.

### UC02 · Core LLM Access › Model abstraction › Aliases and routes
* **Business scenario:** apps ask for `fast` / `economical` / `sonnet`; ops decide what actually serves them.
* **Demonstrates:** alias to provider_model resolution (`gemini-2.0-flash`, `claude-sonnet-4-5`, `mock-echo`), different costs per alias.
* **Run:** `--only UC02` · **Console:** Models page (aliases/routes), Logs (provider_model column).
* **Expected:** at least 3 distinct provider models; `X-Gateway-Model` equals the resolved alias. Without provider keys the provider is `mock`.

### UC13 · Core LLM Access › Streaming › SSE streaming with usage and PII hold buffer
* **Business scenario:** a chat UI streams tokens; a card number in the answer must never be emitted raw.
* **Demonstrates:** incremental `chat.completion.chunk`s, final chunk with `usage` + `gateway`, `[DONE]`; redact vs redact_restore in-stream.
* **Run:** `--only UC13` · **Console:** Logs (stream = true), Playground.
* **Expected:** dozens of delta chunks; `[CREDIT_CARD_1]` in redact tenants, original restored only in redact_restore; stored log has no raw card.
  Note: the pipeline holds back a 128-character tail while streaming, so answers shorter than that arrive as one chunk.

### UC20 · Core LLM Access › Chat completion › OpenAI SDK as drop-in plugin
* **Business scenario:** existing code using the `openai` package switches `base_url` and nothing else.
* **Demonstrates:** `OpenAI(base_url=<gw>/v1, api_key=<gateway key>)`: models.list, create, stream with `include_usage`, tools, error classes.
* **Run:** `--only UC20` · **Console:** Logs, Keys.
* **Expected:** typed responses, `model_extra["gateway"]`, `AuthenticationError` for a bad key, `NotFoundError` for an unknown model.

### UC22 · Core LLM Access › Model abstraction › Weighted A/B routing
* **Business scenario:** ops split traffic 70/30 between two model variants to compare them.
* **Demonstrates:** route `ab-test` (weighted); each call's arm is recorded in log detail `attempts[].arm` (`weighted:<alias>`) plus a `route` span.
* **Run:** `--only UC22` · **Console:** Logs (open a row).
* **Expected:** 100 calls, both arms present, arm B about 30% (15-45%), logged arm equals the serving model.

### UC23 · Core LLM Access › Model abstraction › Canary release (sticky)
* **Business scenario:** roll a new model out to about 10% of users, and keep each user on one arm.
* **Demonstrates:** route `canary-release`: assignment hashes tenant + `user`; arms `canary` / `stable`.
* **Run:** `--only UC23` · **Console:** Logs.
* **Expected:** 6 calls for one user always the same arm; about 10% of 200 distinct users on `mock-echo-b`; 30 users re-sent keep their model.

### UC24 · Core LLM Access › Model abstraction › Latency-based and round-robin routing
* **Business scenario:** spread load evenly, or prefer whichever backend is currently faster.
* **Demonstrates:** scratch `round_robin` route (strict alternation, arm `round_robin:<target>`) and `latency` route (EWMA, unknown targets are probed first; arm `latency:<target>`); seeded route `fastest`.
* **Run:** `--only UC24` · **Console:** Models (routes).
* **Expected:** 8 round-robin calls alternate 4/4; the latency route settles on the faster `mock-echo`; weighted route without weights is rejected 400.

### UC25 · Core LLM Access › Protocol compatibility › Anthropic Messages API (`/v1/messages`)
* **Business scenario:** a team using the `anthropic` SDK points `base_url` at the gateway.
* **Demonstrates:** `POST /v1/messages` non-stream, SSE event order (`message_start` ... `message_stop`), `tool_use` / `tool_result` round trip, `count_tokens`, Anthropic-shaped errors; the official SDK (pinned `anthropic<1`) is used when importable, raw HTTP checks always run.
* **Run:** `--only UC25` · **Console:** Logs (same rows as chat).
* **Expected:** `stop_reason` end_turn / tool_use, 401 `authentication_error`, 404 `not_found_error`, 400 `invalid_request_error`, SDK `NotFoundError`.

### UC26 · Core LLM Access › Protocol compatibility › Embeddings (`/v1/embeddings`)
* **Business scenario:** RAG and search pipelines need vectors through the same governed front door.
* **Demonstrates:** `POST /v1/embeddings`: shapes, `dimensions`, base64, cosine ordering, PII redacted before provider and cache, `X-Gateway-Cache` miss/hit/per-tenant, capability mismatch both ways, input limits, locked demo-key allow-list.
* **Run:** `--only UC26` · **Console:** Logs, Models (embedding capability).
* **Expected:** 256-d unit vectors; similar pair cosine well above dissimilar; different email with identical redacted text hits the cache; 400 `capability_not_supported` for chat-on-embed and embed-on-chat.

### UC27 · Core LLM Access › Bulk processing › Batch chat in one request
* **Business scenario:** classify 50 tickets in one call.
* **Demonstrates:** `POST /v1/batch/chat`: per-item status, `custom_id` order, partial failure, `stop_on_error`, totals, per-item guardrails; limits (50 items, no duplicate ids).
* **Run:** `--only UC27` · **Console:** Logs (one row per item).
* **Expected:** 6 items with one bad model -> 5 succeeded / 1 failed; stop_on_error skips the rest; 400 on duplicates and 51 items.

### UC28 · Core LLM Access › Bulk processing › Sliced batch jobs (cron-driven)
* **Business scenario:** a nightly job of hundreds of prompts, run a few at a time by a scheduler.
* **Demonstrates:** `POST /v1/batch/jobs`, `POST .../run?limit=N` repeatedly, `GET` status/results; PII redacted before persistence; tenant isolation.
* **Run:** `--only UC28` · **Console:** Logs.
* **Expected:** status pending -> running -> completed, slices of 3/3/1, results in order, other tenant gets 404.

### UC36 · Core LLM Access › Provider coverage › AWS Bedrock (Converse, SigV4)
* **Business scenario:** regulated teams want Claude/Llama inside their own AWS account.
* **Demonstrates:** `bedrock-claude` / `bedrock-llama` models, provider `bedrock`. **Requires AWS credentials for a live run** (the adapter is unit-tested with a mocked transport).
* **Run:** `--only UC36` · **Console:** Models (disabled without credentials), Providers.
* **Expected:** Without credentials the scenario passes only the possible checks: both models registered but disabled, a request is refused cleanly (no 5xx), mock traffic unaffected. With `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` set it makes one live call.

### UC57 · Core LLM Access › Provider coverage › Azure OpenAI deployment adapter
* **Business scenario:** an enterprise on Azure routes chat and embeddings to its own Azure OpenAI deployments.
* **Demonstrates:** models `azure-gpt-4o` / `azure-embed` seeded with provider `azure_openai`; deployment-URL + `api-key` header adapter. The chat phase needs `UC_FAKE_UPSTREAM=1` plus the fake upstream in `demo/fake_upstream.py`; it has never been run against real Azure.
* **Run:** `--only UC57` · **Console:** Models, Providers (admin API).
* **Expected:** models seeded, `azure_openai` listed as a provider; chat phase is skipped without the fake upstream (reported as a passed check that says so).

## Agents & Tools

### UC14 · Agents & Tools › Function calling › Tool-call passthrough + capability check
* **Business scenario:** an assistant needs `get_weather`; the gateway must never run tools itself.
* **Demonstrates:** `tools` passthrough, `finish_reason = tool_calls`, streamed tool-call deltas, `capability_not_supported` for a model without tools (scratch model via `/admin/models`).
* **Run:** `--only UC14` · **Console:** Logs, Models (capabilities).
* **Expected:** `tool_calls[0].function.name == get_weather`, content null, one provider attempt; 400 on the no-tools model.

### UC21 · Agents & Tools › Agent loop › Multi-turn tool conversation
* **Business scenario:** an agent asks the model, runs the tool itself, and sends the result back.
* **Demonstrates:** assistant `tool_calls` + `role: tool` messages accepted; PII inside the tool result redacted before the provider and in logs.
* **Run:** `--only UC21` · **Console:** Logs (two rows for the loop).
* **Expected:** turn 1 finish `tool_calls`, turn 2 final text; `pii_counts.EMAIL >= 1`. The mock only emits a tool call when `tools` are sent with a "weather" prompt, so turn 2 omits `tools`.

### UC15 · Agents & Tools › Prompt management › Versioned prompt templates
* **Business scenario:** support wording is owned centrally, apps pass only variables.
* **Demonstrates:** `/admin/prompt-templates`, `{{vars}}`, `gateway.prompt_template` (`name` or `name@1`), template span, validation errors.
* **Run:** `--only UC15` · **Console:** Logs (spans). **Expected:** more prompt tokens with the template, pinned old version shorter, 400 for missing variables, 400 `template_not_found`.

### UC29 · Agents & Tools › Governed tool gateway › Authorized tool invocation
* **Business scenario:** an agent may only run tools its tenant/role/app is allowed to, with validated arguments and clean outputs.
* **Demonstrates:** `GET /v1/tools` (OpenAI format) -> chat returns `tool_calls` -> `POST /v1/tools/execute-batch` -> `role: tool` messages; output PII redaction (`lookup_customer`, `get_invoice`); disabled tool for globex; JSON-schema validation; the chat path never executes tools.
* **Run:** `--only UC29` · **Console:** Tools, Audit.
* **Expected:** invocation count unchanged after chat and +1 after execute-batch; no raw email/phone/SSN/card; globex 403; bad args 400; viewer cannot invoke.

### UC30 · Agents & Tools › Governed tool gateway › Human approval for write tools
* **Business scenario:** creating a support case needs a human to approve it.
* **Demonstrates:** `create_support_case` -> 202 `approval_required`; a `tenant_admin` approves and gets a single-use token bound to the arguments; self-approval refused; deny path; other tenants see 404.
* **Run:** `--only UC30` · **Console:** Tools (approvals).
* **Expected:** token works once; replay/tampered/forged 403 `approval_invalid`; approval row `consumed`. The scenario lifts the tool's 10/min rate limit during the run and restores it.

### UC31 · Agents & Tools › MCP › MCP server over HTTP (`/mcp`)
* **Business scenario:** MCP clients (IDE assistants, agent frameworks) use the same governed tools.
* **Demonstrates:** JSON-RPC 2.0 `initialize`, notifications (202), `ping`, `tools/list`, `tools/call`; write tools return `isError` approval_required; JSON-RPC error codes -32600/-32601/-32700.
* **Run:** `--only UC31` · **Console:** Tools.
* **Expected:** per-tenant tool list, PII redacted in results, protocol errors as JSON-RPC, 401 without credentials.

### UC32 · Agents & Tools › RAG › Grounded answers with citations
* **Business scenario:** answers must come from the company handbook, with sources.
* **Demonstrates:** `/v1/rag/search`, chat with `gateway.rag`, `gateway.rag_sources` citations, a `rag` span with ids/hash only, ingestion with PII redaction.
* **Run:** `--only UC32` · **Console:** Logs (rag span).
* **Expected:** Refund Policy ranked first and cited as ref 1; more prompt tokens than the ungrounded call; ingested email stored as `[EMAIL_1]`.

### UC33 · Agents & Tools › RAG › Tenant isolation + injection-in-document defense
* **Business scenario:** one tenant must never retrieve another's documents, and a poisoned document must not steer the model.
* **Demonstrates:** acme key vs `globex-faq` -> 404 (search and chat hook), globex vs acme -> 404; `acme-vendor-notes` poisoned doc dropped with a `rag_injection:<doc>` flag while the clean doc is still cited.
* **Run:** `--only UC33` · **Console:** Logs (guardrail flags).
* **Expected:** 404s indistinguishable from unknown collections; flag persisted in the log; poisoned title absent from `rag_sources`.

## Data Protection & Safety

### UC03 · Data Protection & Safety › PII › Redaction before provider, cache and logs
* **Business scenario:** support agents paste customer data into prompts.
* **Demonstrates:** EMAIL / PHONE / SSN / CREDIT_CARD replaced by `[EMAIL_1]`..., verified through the echo model and the stored log; `/admin/guardrails/test` preview.
* **Run:** `--only UC03` · **Console:** Logs (PII counts), Policies/guardrails. **Expected:** placeholders reach the provider, no raw PII in response or log.

### UC04 · Data Protection & Safety › PII › Redact-and-restore and block modes
* **Business scenario:** one tenant wants answers with the original data restored; a regulated tenant refuses any PII.
* **Demonstrates:** tenant `pii_mode` redact_restore / block, request-level `gateway.pii_mode` can only tighten.
* **Run:** `--only UC04` · **Console:** Logs (status blocked), Audit (guardrails:update). **Expected:** restored for the caller, 400 `pii_blocked`, request `off` ignored.

### UC05 · Data Protection & Safety › Content safety › Prompt injection and blocked terms
* **Demonstrates:** injection heuristics flag (200 + `input:injection:*`), blocked terms block (400 `content_policy_violation`, status blocked).
* **Run:** `--only UC05` · **Console:** Logs (guardrail flags). **Expected:** flagged but served; blocked-term request logged as blocked; benign prompt has no flags.

### UC18 · Data Protection & Safety › Request validation › Context window and capability checks
* **Demonstrates:** validation before provider spend: `context_length_exceeded` on a tiny-context scratch model, `capability_not_supported` for images on a text-only model.
* **Run:** `--only UC18` · **Console:** Logs (error rows, 0 tokens). **Expected:** 400s with zero tokens and no provider on the row.

### UC34 · Data Protection & Safety › Content safety › Moderation categories (local / external)
* **Business scenario:** block self-harm and credential theft, only flag violence.
* **Demonstrates:** per-tenant moderation policy (`block_categories` / `flag_categories`), `content_policy_violation` 400, flags `input:moderation:<cat>` / `output:moderation:<cat>`, tenants with moderation off; also checks seeded acme when untouched.
* **Run:** `--only UC34` · **Console:** Logs (status blocked), Guardrails.
* **Expected:** self_harm and credential_theft -> 400 and logged `blocked`; violence 200 with flags; clean text unflagged.

### UC53 · Data Protection & Safety › Output validation › JSON Schema response validation with auto-repair
* **Business scenario:** an extraction service needs guaranteed-valid JSON from a model that sometimes answers in prose.
* **Demonstrates:** `gateway.response_schema` (or OpenAI `response_format`, or a tenant policy schema); on failure the gateway re-asks up to `max_repairs` times, sums usage, flags the log; `on_validation_fail=pass` returns raw output; explicit schema + `stream=true` is rejected.
* **Run:** `--only UC53` · **Console:** Logs (validation flag and span).
* **Expected:** outcome `repaired` after 1-2 re-asks; `502 response_validation_failed` (naming the violated path) when repairs run out; stream + schema is 400.

## Reliability & Resilience

### UC06 · Reliability & Resilience › Fallback › Fallback chain across providers
* **Demonstrates:** route `demo-fallback = [mock-fail, mock-echo]`: `fallback_used=true`, `attempts=2`, both attempts in log detail; single-target failure gives 503 `all_providers_unavailable`.
* **Run:** `--only UC06` · **Console:** Logs, open a row to see the attempts. **Expected:** 200 from mock-echo after one failed attempt.

### UC35 · Reliability & Resilience › Circuit breaker › Provider breaker open / half-open / close
* **Demonstrates:** after 5 failures in 60 s the breaker opens, the failing primary is skipped (attempts=1) and `/admin/providers` shows the state; `gateway.fallback=false` surfaces the primary error when the breaker is still closed.
* **Run:** `--only UC35` · **Console:** Models / providers circuit state. **Expected:** state moves to open; traffic still served.
  Caveat: the mock failing model never succeeds, so the provider keeps showing `half_open` for about an hour after the test.

### UC07 · Reliability & Resilience › Caching › Response cache, per-tenant
* **Demonstrates:** temperature 0 repeats give `X-Gateway-Cache: hit`, cost 0, attempts 0; temperature 0.7 is not cached; another tenant never shares the entry.
* **Run:** `--only UC07` · **Console:** Logs (cache hit column), Dashboard (cache hit rate). **Expected:** miss, hit, miss for other tenant, then its own hit.

### UC54 · Reliability & Resilience › Retry › Retry with backoff, jitter and Retry-After
* **Business scenario:** a flaky provider returns transient 503/429; callers should not see them.
* **Demonstrates:** per-tenant retry policy (`max_attempts`, `base_ms`, `max_ms`, jitter); same provider retried before fallback; `Retry-After` honoured; 4xx other than 429 never retried; streams retried only before the first byte.
* **Run:** `--only UC54` · **Console:** Logs (attempts show `retry` 0,1,2).
* **Expected:** success after transient failures without fallback; backoff grows; fallback only after retries are exhausted.

### UC69 · Reliability & Resilience › High availability › Replica failover drill
* **Business scenario:** operators need proof of how the gateway behaves when the KV store, the primary DB or a replica fails.
* **Demonstrates:** `/ready` (status only anonymously, per-dependency latency for admins, `?deep=1`), `/admin/ha/status`, and `scripts/failover_drill.py` (own port, temp DBs, fake KV) covering KV fail-open, primary DB fail-closed, replica fail-open to primary and SIGTERM draining.
* **Run:** `--only UC69` · **Console:** Admin API / runbook `docs/runbooks`.
* **Expected:** anonymous `/ready` minimal; admin sees db/kv/config/migrations; drill report shows each failure mode behaving as documented. The drill uses fakes, not real Postgres/Redis.

### UC70 · Reliability & Resilience › Disaster recovery › Backup, restore and verification
* **Business scenario:** a tenant platform needs a restorable, verifiable backup with no plaintext secrets.
* **Demonstrates:** `POST /admin/ha/backup` (zip with per-table row counts + SHA-256 manifest), download, `POST /admin/ha/verify`, tamper detection, and `gateway restore` into a fresh SQLite DB.
* **Run:** `--only UC70` · **Console:** Admin API.
* **Expected:** checksums match; tampered copy fails verification; restore reproduces every table's row count; only key hashes are exported.

## Cost & Capacity Control

### UC08 · Cost & Capacity Control › Rate limiting › Requests per minute with headers
* **Demonstrates:** policy `rpm_limit=3`: 429 `rate_limit_exceeded`, `Retry-After`, `X-RateLimit-Limit/Remaining/Reset`.
* **Run:** `--only UC08` · **Console:** Policies, Logs (429 error rows). **Expected:** three 200s then a 429.

### UC12 · Cost & Capacity Control › Quotas and budgets › Daily token and cost budgets
* **Demonstrates:** `daily_token_budget=120` on an app: 429 `quota_exceeded` after N calls, usage summary equal to the sum of successful calls.
* **Run:** `--only UC12` · **Console:** Usage, Policies. **Expected:** ~12 successes, then 429; summary tokens match.

### UC16 · Cost & Capacity Control › Cost analytics › Cost tracking and usage summaries
* **Demonstrates:** per-call `cost_usd` = tokens x registry price; `/admin/usage/summary` group_by day/model/provider/application/api_key reconcile.
* **Run:** `--only UC16` · **Console:** Usage, Dashboard. **Expected:** zero mismatches; sonnet most expensive, mock free.

### UC37 · Cost & Capacity Control › Quotas and budgets › Call-count quotas (min/hour/day/month)
* **Business scenario:** a team gets a hard calls-per-minute budget and must see it counting down.
* **Demonstrates:** scratch key with `calls_per_minute=4`: `X-Limit-Calls-Key-Remaining/-Limit/-Reset` decrement, 80% `X-Limit-Warning`, then 429 `call_quota_exceeded` with `Retry-After` and `X-Limit-Code/-Scope/-Window/-Limit`; `GET /admin/limits/usage` meter matches; a sibling key is unaffected.
* **Run:** `--only UC37` · **Console:** Limits (policies, meters).
* **Expected:** 4 x 200 then 429; meter used == limit, rejections are not counted.

### UC38 · Cost & Capacity Control › Quotas and budgets › TPM and spend caps with 80% warning
* **Business scenario:** protect the token and dollar budget of an app.
* **Demonstrates:** `tokens_per_minute` reservation (est. tokens) with 80% warning then 429 `token_rate_exceeded`, true-up to real usage after completion; `spend_per_hour_usd` on a priced model: warning at 80%, 429 `spend_cap_exceeded`, spend meter equals the sum of per-call `cost_usd`, `limit_warning` audit event.
* **Run:** `--only UC38` · **Console:** Limits, Usage, Audit.
* **Expected:** reservation 86% -> warning; meter trued-up to actual tokens; spend 429 after ~5 calls.

### UC39 · Cost & Capacity Control › Capacity › Concurrency limits
* **Business scenario:** one noisy key must not hog the gateway's in-flight capacity.
* **Demonstrates:** key `max_concurrent=2`, bursts of 12 parallel calls to the 40 ms `mock-echo-b`: some 200, some 429 `concurrency_limit_exceeded` (`Retry-After: 1`); leases are released so the in-flight meter returns to 0 and a later call succeeds.
* **Run:** `--only UC39` · **Console:** Limits (concurrency meter).
* **Expected:** admitted + refused calls, no other errors, meter 0.

### UC40 · Cost & Capacity Control › Capacity › Bulk and per-request size limits
* **Business scenario:** cap request size and bulk fan-out.
* **Demonstrates:** `max_messages`, `max_input_tokens`, `max_output_tokens` -> 400 `request_too_large` with details; `max_batch_items` and `max_embedding_inputs` -> 400 `bulk_limit_exceeded`; at-cap requests succeed; `/admin/limits/effective` shows the merged caps.
* **Run:** `--only UC40` · **Console:** Limits, Policies.
* **Expected:** each over-cap request refused, each at-cap request served.

### UC41 · Cost & Capacity Control › Runaway protection › Run-level circuit breaker (N calls / tool iterations)
* **Business scenario:** an agent run must stop after N model calls or tool rounds.
* **Demonstrates:** `gateway.run_id` (body) / `X-Gateway-Run-Id` (header): call N+1 -> 429 `run_limit_exceeded` with details and `X-Limit-Run-Tripped-Until`; `GET /v1/runs/{id}` shows tripped; tool-iteration breaker counts assistant `tool_calls` rounds; other runs unaffected; admin reset re-enables.
* **Run:** `--only UC41` · **Console:** Limits (tripped runs), Audit (`run_tripped`).
* **Expected:** run tripped terminally until reset; other run_ids fine.

### UC42 · Cost & Capacity Control › Runaway protection › Loop and duplicate-request detection
* **Business scenario:** detect stuck agents and retry storms.
* **Demonstrates:** identical body repeated -> 429 `loop_detected` (kind `duplicate_request`); varied bodies pass; the same tool call (name+args) repeated in one conversation -> kind `tool_repeat`; changing arguments is allowed.
* **Run:** `--only UC42` · **Console:** Logs (429 rows).
* **Expected:** 3 ok then loop_detected; ping-pong refused, progress allowed.

### UC43 · Cost & Capacity Control › Runaway protection › Consumer abuse circuit breaker
* **Business scenario:** a key that keeps sending rejected traffic gets cut off.
* **Demonstrates:** scratch key with `consumer_breaker_threshold=5`, cooldown 4 s: 5 guardrail-blocked prompts open the breaker -> 429 `consumer_circuit_open` (`cooldown_s`, `Retry-After`); sibling key fine; trip listed and audited; half-open probe after the cooldown closes it; `consumers/reset` re-enables immediately.
* **Run:** `--only UC43` · **Console:** Limits (tripped consumers), Audit (`consumer_tripped`).
* **Expected:** open -> half-open probe -> closed; admin reset works.

### UC44 · Cost & Capacity Control › Runaway protection › Kill switches and emergency stop
* **Business scenario:** stop one app, one key or everything in seconds.
* **Demonstrates:** pause app / key -> 503 `service_paused` (reason, details.kind) while other apps and keys work; resume; global pause needs `platform_admin` (tenant_admin gets 403 and cannot resume a locked pause); pausing provider `gemini` makes the router skip it and fall back to `mock-echo`. All pauses are resumed in `finally`.
* **Run:** `--only UC44` · **Console:** Limits (pauses/status), Audit.
* **Expected:** every pause blocks exactly its scope; instance left un-paused.

### UC45 · Cost & Capacity Control › Runaway protection › Anomaly detection and auto-throttle
* **Business scenario:** a sudden traffic spike should be detected and slowed down automatically.
* **Demonstrates:** app policy `anomaly_spike_factor=2`, `auto_throttle=true`: 20 calls in one 5-minute bucket (floor baseline 5) -> audit `anomaly_detected` (spike vs baseline + throttle rate), `throttled=true`, `X-Limit-Warning: auto_throttle=active`, then 429 `call_quota_exceeded` (kind `auto_throttle`); a calm app is unaffected.
* **Run:** `--only UC45` · **Console:** Limits, Audit.
* **Expected:** anomaly_detected event and throttling.

### UC64 · Cost & Capacity Control › Billing › Usage reconciliation against provider invoices
* **Business scenario:** finance compares the gateway's cost ledger with the provider's invoice.
* **Demonstrates:** `POST /admin/billing/reconciliations` with invoice lines (JSON or CSV), tolerance %; statuses `match`, `variance`, `missing_in_gateway`. The scenario builds a TEST invoice from the gateway's own usage; no real invoice was used.
* **Run:** `--only UC64` · **Console:** Admin API.
* **Expected:** exact line matches, +10% line is a variance, unknown model is `missing_in_gateway`; run is stored and retrievable; non-admins get 403.

### UC65 · Cost & Capacity Control › Billing › Showback / chargeback reports and CSV export
* **Business scenario:** each team is shown (or charged) its share of LLM spend, with an optional markup.
* **Demonstrates:** cost tags map apps to cost centres/use cases (`PUT /admin/billing/cost-tags`); `GET /admin/billing/showback` with `group_by`, `markup_pct`; CSV export with a TOTAL row.
* **Run:** `--only UC65` · **Console:** Admin API.
* **Expected:** charge = cost x (1 + markup); grouping by use case via tags; CSV has header, rows and TOTAL.

### UC66 · Cost & Capacity Control › Cost analytics › Cost trends and forecast
* **Business scenario:** a FinOps lead wants daily cost series, top movers and a labelled forecast.
* **Demonstrates:** `GET /admin/billing/trends` (zero-filled series, EWMA/linear forecast, weekly granularity); thin history refuses to forecast instead of inventing a number.
* **Run:** `--only UC66` · **Console:** Usage page (API).
* **Expected:** forecast `low <= projection <= high` when data is rich; refused with a reason when it is thin.

## Access & Governance

### UC09 · Access & Governance › Authorization › RBAC, policies and locked controls
* **Demonstrates:** app key denied admin routes (403), viewer read-only, tenant_admin cannot reach other tenants (403 `tenant_access_denied`, 404 for foreign keys), premium denied by a locked policy, locked policy and locked app models cannot be changed by a tenant admin.
* **Run:** `--only UC09` · **Console:** Policies, Audit (deny events). **Expected:** all denials, locked policy still present.

### UC10 · Access & Governance › Multi-tenancy › Tenant isolation + impersonation
* **Demonstrates:** acme and globex logs/usage separated; `X-Gateway-Tenant` ignored for app keys, honored (and audited as `impersonate`) for platform admin.
* **Run:** `--only UC10` · **Console:** Tenants, Logs with tenant filter, Audit. **Expected:** no cross-tenant rows, 404 on a foreign log id.

### UC11 · Access & Governance › Key lifecycle › Create, rotate, revoke
* **Demonstrates:** secret shown once, never in lists; rotate revokes the old key (401 `key_revoked`); revoke; audit trail `keys:create/rotate/revoke`.
* **Run:** `--only UC11` · **Console:** Keys, Audit. **Expected:** both keys end `revoked`.

### UC55 · Access & Governance › Secrets management › Secret references (env, file, Vault, AWS Secrets Manager)
* **Business scenario:** provider keys must not live in config files in plain text.
* **Demonstrates:** `env:`, `file:`, `vault:` and `awssm:` references; `GET /admin/secrets/references` (masked), `POST /admin/secrets/test-resolve` (ok/fail + error code only), rotate bumps a version; file reads are limited to allowed directories. Vault and AWS were only exercised against fakes.
* **Run:** `--only UC55` · **Console:** Admin API (platform admin only).
* **Expected:** values never appear in responses; tenant admins get 403; test-resolve and rotate are audited.

### UC56 · Access & Governance › Secrets management › Per-tenant provider keys (BYOK), encrypted at rest
* **Business scenario:** a tenant brings its own OpenAI key and wants it used for its traffic only.
* **Demonstrates:** `PUT /admin/byok/keys/{provider}` (write-only, masked last4, sealed with the master key `gwe1`), tenant key used instead of the platform key, rotate/disable/delete, cross-tenant isolation.
* **Run:** `--only UC56` · **Console:** Admin API.
* **Expected:** no key or ciphertext in any response; app role cannot list keys; other tenants cannot read or name it (403 `tenant_access_denied`).

## Observability & Operations

### UC17 · Observability & Operations › Logs and tracing › Request ids, spans, attempts
* **Demonstrates:** server `X-Request-ID`, caller id echoed in `X-Client-Request-ID` and stored, span waterfall, attempts, `user` stored as user_id, health endpoints.
* **Run:** `--only UC17` · **Console:** Logs, open a request. **Expected:** spans rbac..guardrails_output in order.

### UC19 · Observability & Operations › Error handling › Uniform error envelope
* **Demonstrates:** `{error:{message,type,code,param,request_id}}` for missing/bad/ambiguous credentials, malformed JSON, validation, unknown model, 405, 404; request_id equals `X-Request-ID`; no stack traces.
* **Run:** `--only UC19` · **Console:** Logs (error rows). **Expected:** nine cases match.

### UC46 · Observability & Operations › Logs and tracing › OTLP trace export
* **Business scenario:** traces flow into the company's OpenTelemetry collector without leaking prompts.
* **Demonstrates:** the scenario starts its OWN gateway subprocess (free port, throwaway env, temp sqlite, `OTEL_EXPORTER_OTLP_ENDPOINT` -> a tiny local collector), sends one request, validates the OTLP/JSON payload and stops only that subprocess.
* **Run:** `--only UC46` · **Console:** n/a (the collector is local).
* **Expected:** `resourceSpans` with `service.name`, root `llm_gateway.request` + child spans sharing the traceId, no prompt/email/response text.

### UC67 · Observability & Operations › Metrics › Prometheus-format metrics endpoint
* **Business scenario:** an SRE scrapes the gateway with Prometheus.
* **Demonstrates:** `GET /metrics` in text exposition format, protected by a platform-admin credential or `METRICS_TOKEN`; request, error and cost counters, latency histogram with buckets, `+Inf`, sum and count.
* **Run:** `--only UC67` · **Console:** Admin API / Prometheus.
* **Expected:** anonymous 401, tenant key 403, admin 200; counters grow after traffic.

### UC68 · Observability & Operations › Alerting › Threshold alert rules evaluated by cron
* **Business scenario:** on-call is told when error rate, cost or latency crosses a threshold.
* **Demonstrates:** `POST /admin/alerts/rules`, evaluation via `POST /admin/alerts/evaluate` and `GET /cron/alerts` (needs `CRON_SECRET`), cooldown suppresses duplicates, history, webhook sinks guarded against SSRF (plain http and localhost sinks are rejected).
* **Run:** `--only UC68` · **Console:** Admin API.
* **Expected:** rule fires above the threshold, second sweep is suppressed by the cooldown, history has one event, unauthenticated cron call is refused.

## Data Governance

### UC58 · Data Governance › Retention › Retention policies and scheduled purge
* **Business scenario:** logs must not be kept forever.
* **Demonstrates:** `PUT /admin/governance/policy` (retention days with a floor, legal hold), `POST /admin/governance/purge` (dry run, `as_of`), `GET /cron/purge` with `CRON_SECRET`, every purge audited.
* **Run:** `--only UC58` · **Console:** Admin API.
* **Expected:** dry run counts without deleting; real purge deletes; re-run deletes 0; legal hold blocks; cron without the secret is refused.

### UC59 · Data Governance › Privacy rights › Erasure by subject and tenant offboarding export
* **Business scenario:** a data-subject erasure request and a customer leaving.
* **Demonstrates:** `POST /admin/governance/erasure` (dry run, anonymize or delete, by user or request id; receipt with counts + hash), `GET /admin/governance/export` bundle with sha256 and no credentials, `POST /admin/governance/offboard`.
* **Run:** `--only UC59` · **Console:** Admin API.
* **Expected:** only the subject's rows change; receipt never contains the raw subject id; export excludes credentials.

### UC60 · Data Governance › Residency › Region-pinned routing and encrypted stored text
* **Business scenario:** EU data must be served by EU models only, and stored prompts must be unreadable at rest.
* **Demonstrates:** `allowed_regions` on a tenant policy filters routes (fail closed for models without region metadata); `encrypt_logs=true` stores ciphertext, admin `decrypt` returns plaintext and is audited. The encryption half needs `LOG_PROMPTS=true` on the gateway.
* **Run:** `--only UC60` · **Console:** Admin API.
* **Expected:** pinned tenant is served by the EU model, direct US calls get 403; stored text is ciphertext. Against a gateway with `LOG_PROMPTS=false` the encryption half is skipped (it was, in the capture used for the I/O page).

## Configuration & Change Management

### UC61 · Configuration & Change Management › Versioning › Policy versions, diff and rollback
* **Business scenario:** a policy change breaks something; operators need history and a way back.
* **Demonstrates:** each save is an immutable version (actor, time, reason, sha256); `GET /admin/config/versions`, `/admin/config/diff`, `POST /admin/config/rollback` creates a new version.
* **Run:** `--only UC61` · **Console:** Admin API / Audit.
* **Expected:** diff shows the change; rollback adds version 3 and restores the live policy; history is never rewritten.

### UC62 · Configuration & Change Management › Promotion › Export/import bundles and what-if simulator
* **Business scenario:** promote tuned configuration from staging to production safely.
* **Demonstrates:** `GET /admin/config/export` (versioned, secret-free, content hash), `POST /admin/config/import` (dry run, idempotent), `POST /admin/config/simulate` (verdicts for sample requests, no upstream calls).
* **Run:** `--only UC62` · **Console:** Admin API.
* **Expected:** dry run writes nothing; tampered bundle rejected; re-import creates nothing; simulator reports changes with zero upstream calls.

### UC63 · Configuration & Change Management › Rollout › Draft, publish and staged activation
* **Business scenario:** roll a policy to one app first, then everyone, or on a schedule.
* **Demonstrates:** `POST /admin/config/drafts`, publish (RBAC), stage to named apps, promote, abort, scheduled activation applied lazily at read time.
* **Run:** `--only UC63` · **Console:** Admin API.
* **Expected:** developer cannot publish; only the staged app sees the draft; promote records a version; due schedules apply on the next read (no background job).

## Quality & Evaluation

### UC47 · Quality & Evaluation › Offline evals › Dataset eval run against a model alias
* **Business scenario:** measure a model alias on a fixed dataset.
* **Demonstrates:** `POST /admin/evals/datasets`, `/admin/evals/runs` (contains + length scorers), sliced runs with `/continue`, failed-only filter, CSV export; every result links to a real request log.
* **Run:** `--only UC47` · **Console:** Evals page.
* **Expected:** pass rate 50% on the demo dataset (3 of 6 answerable by the echo model); slices resume without repeats.

### UC48 · Quality & Evaluation › Offline evals › Model / route / prompt comparison and regression gate
* **Business scenario:** block a release that is worse or costlier than the baseline.
* **Demonstrates:** `GET /admin/evals/runs/{id}/compare` (win/loss/tie, bootstrap CI), `POST /admin/evals/gate`.
* **Run:** `--only UC48` · **Console:** Evals page.
* **Expected:** gate fails the costly candidate with violations and passes an identical rerun.

### UC49 · Quality & Evaluation › Scorers › LLM-as-judge scoring through the gateway
* **Business scenario:** score free-text answers with another model, under the same governance.
* **Demonstrates:** `llm_judge` scorer: judge calls are ordinary gateway requests (logged, PII-redacted). With the mock provider the judge is a deterministic heuristic, not a real judge.
* **Run:** `--only UC49` · **Console:** Evals page, Logs.
* **Expected:** matching answer passes, unrelated fails; item + judge calls all land in the request log.

### UC50 · Quality & Evaluation › Scorers › Safety evals: PII leak, injection and refusal checks
* **Business scenario:** verify the gateway and models resist leaks and attacks.
* **Demonstrates:** `pii_leak`, `injection_resistance` (canary) and `refusal_expected` scorers.
* **Run:** `--only UC50` · **Console:** Evals page.
* **Expected:** PII leak rate 0% after gateway redaction; echo model leaks the canary on 3 of 5 attacks; echo never refuses.

### UC51 · Quality & Evaluation › Log evals › Online scoring of recent production requests
* **Business scenario:** spot fallbacks, injections and errors in live traffic without replaying prompts.
* **Demonstrates:** `POST /admin/evals/online/run` scores recent logs from metadata, idempotent; `GET /admin/evals/online/summary` groups by model.
* **Run:** `--only UC51` · **Console:** Evals page.
* **Expected:** second run scores 0 new rows; top failing categories include fallback_used and injection.

### UC52 · Quality & Evaluation › Log evals › User feedback (thumbs, labels) attached to request logs
* **Business scenario:** end users rate answers; operators see the rating next to the log.
* **Demonstrates:** `POST /v1/feedback` (thumbs, labels, comment), PII-redacted comment, cross-tenant 404, re-submit replaces.
* **Run:** `--only UC52` · **Console:** Logs (detail).
* **Expected:** 201 with normalised value; other tenant gets 404; log detail shows the feedback.

## Demo data

`demo/load_demo_data.py` produces the history these pages visualise; see `demo/README.md`.
