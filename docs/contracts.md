# Contracts

Authoritative frozen contracts C1-C8 are in `docs/PLAN.md`. Code lives in `apps/gateway/gateway/contracts/*`
(identity, chat, provider, registry, policy, admin, errors) and `apps/console/src/lib/types.ts` (TS mirror).
Changes require Opus sign-off.

## Route table
| Method | Path | Notes |
|---|---|---|
| GET | /health, /ready, /version | public |
| POST | /auth/token | {username,password} -> token |
| GET | /auth/me | identity |
| POST | /v1/chat/completions | OpenAI-compatible (+ `gateway` object, SSE) |
| GET | /v1/models | filtered to caller |
| POST | /v1/gateway/chat | SimpleChatResponse |
| POST | /chat | LegacyChatRequest |
| GET/POST/PATCH | /admin/tenants[/{id}] | platform admin |
| GET/POST | /admin/tenants/{id}/applications | |
| PATCH | /admin/applications/{id} | |
| GET/POST | /admin/api-keys | secret only on create |
| POST | /admin/api-keys/{id}/rotate | |
| DELETE | /admin/api-keys/{id} | revoke |
| GET | /admin/api-keys/{id}/usage | |
| GET/POST/PUT/DELETE | /admin/models[/{alias}] | |
| GET/PUT/DELETE | /admin/routes[/{alias}] | |
| GET | /admin/providers | |
| GET/POST/PUT/DELETE | /admin/policies[/{id}] | |
| GET | /admin/policies/effective | |
| GET/PUT | /admin/tenants/{id}/guardrails | |
| POST | /admin/guardrails/test | |
| GET/POST | /admin/prompt-templates, GET /{name} | |
| GET | /admin/logs, /admin/logs/{request_id} | |
| GET | /admin/usage/summary | |
| GET | /admin/audit | |

Errors: `{"error":{message,type,code,param,request_id}}` (C3).

## Serialization notes

- Models with a field named `from_` (`LogFilters`, `UsageSummary`) use the alias `from` on the
  wire. Responses MUST be produced with `by_alias=True` (or FastAPI `response_model` with
  `response_model_by_alias=True`, the default), never a bare `model_dump()`.
- `ChatMessage.role` accepts `developer` and normalizes it to `system`.
- `/ready` returns `{status: "ok" | "degraded" | "not_ready"}` to anonymous callers (HTTP 503 only for
  `not_ready`: DB down, core schema missing, or draining; G6). Admins also get `checks` with per-dependency
  `ok`/`latency_ms`, and `?deep=1` adds a provider reachability check. With a platform_admin or
  tenant_admin credential it also returns `db: "ok" | "error"`, `kv`, `kv_ok`, `storage`,
  `providers`, `ephemeral`, `mock_fallback_active`.
- Storage single-item get/update/delete take `tenant_id: str | None`; `None` is unscoped and
  reserved for platform admins.

## Route table: endpoints added for UC22-UC70
The full machine-readable list is `docs/openapi.json` (regenerate with `apps/gateway/.venv/bin/python apps/gateway/scripts/export_openapi.py`).

| Method | Path | Notes |
|---|---|---|
| POST | /v1/messages, /v1/messages/count_tokens | Anthropic-compatible |
| POST | /v1/embeddings | OpenAI-compatible |
| POST | /v1/batch/chat, /v1/batch/jobs; GET /v1/batch/jobs/{id}; POST /v1/batch/jobs/{id}/run | bulk |
| GET/POST | /v1/tools[/{name}/invoke], /v1/tools/execute-batch, /v1/tools/approvals/{id}/approve\|deny | tool gateway |
| POST | /mcp | MCP JSON-RPC |
| GET/POST/DELETE | /v1/rag/collections[...], POST /v1/rag/search | RAG |
| GET | /v1/runs/{id} | run state |
| POST | /v1/feedback | request feedback |
| * | /admin/tools, /admin/limits/*, /admin/evals/* | admin |
| * | /admin/governance/*, /admin/config/*, /admin/secrets/*, /admin/byok/* | governance, change mgmt, secrets |
| * | /admin/billing/*, /admin/alerts/* | cost analytics, alerts |
| POST/GET | /admin/ha/backup, /backups, /verify, /status | HA/DR |
| GET | /metrics | Prometheus text; `METRICS_TOKEN` or platform_admin |
| GET/POST | /cron/purge, /cron/alerts | `CRON_SECRET` bearer; 404 when unset |
