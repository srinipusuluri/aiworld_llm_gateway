# LLM Gateway

One OpenAI-compatible endpoint in front of many LLM providers, with the controls an organisation
needs around it: authentication and multi-tenancy, policies, PII and content guardrails, routing with
retry and fallback, caching, quotas and runaway protection, cost analytics, governance, evals and an
admin console. It works out of the box with **no provider keys** (a built-in mock provider answers) and
is a drop-in `base_url` plugin for OpenAI clients; Anthropic-style clients and MCP clients are supported too.

- Gateway: FastAPI, Python 3.12+ (`apps/gateway`)
- Console: Next.js + TypeScript (`apps/console`)
- Clients: TypeScript SDK and MCP server (`packages/`)
- 70 use cases (UC01-UC70), each with a runnable scenario: `docs/use-case-taxonomy.md`

## Architecture
Interactive diagram: `arch.html` (also served in the console under Docs). Text version: `docs/architecture.md`.
```mermaid
flowchart LR
  Client[OpenAI SDK / Anthropic SDK / curl / MCP] --> GW
  Console[Next.js console\nserver-side proxy] --> GW
  subgraph GW[Gateway - FastAPI]
    A[Auth + Authz] --> P[Pipeline: limits, guardrails,\nresidency, cache, routing,\nretry, fallback, validation]
  end
  P --> Prov[Providers: OpenAI-compat, Anthropic,\nGemini, Bedrock, Azure OpenAI, mock]
  P --> DB[(SQLite / Postgres)]
  P --> KV[(Memory / Upstash KV)]
```

## Features by type
Names follow `UCnn - Type > Subtype > Name`; the full list with status is `docs/use-case-taxonomy.md`, with
business scenarios in `docs/use-cases.md`.

| Type | What it covers | Use cases |
|---|---|---|
| Core LLM Access | OpenAI-compatible chat, SSE streaming, aliases and routes, weighted A/B, sticky canary, latency and round-robin routing, Anthropic `/v1/messages`, embeddings, batch (sync and sliced jobs), Bedrock and Azure OpenAI adapters | UC01, 02, 13, 20, 22-28, 36, 57 |
| Agents & Tools | tool-call passthrough, agent loops, governed tool gateway with allow-lists and human approval, MCP server (`/mcp`), RAG with citations and tenant isolation, versioned prompt templates | UC14, 15, 21, 29-33 |
| Data Protection & Safety | PII redaction / restore / block, prompt-injection and blocked terms, moderation, context and capability checks, JSON Schema output validation with auto-repair | UC03-05, 18, 34, 53 |
| Reliability & Resilience | fallback chain, circuit breaker, response cache, retry with backoff and Retry-After, replica failover drill, backup / restore | UC06, 07, 35, 54, 69, 70 |
| Cost & Capacity Control | rate limits, budgets, call quotas, TPM and spend caps, concurrency and size limits, run / loop / consumer breakers, kill switches, anomaly auto-throttle, cost tracking, reconciliation, showback, trends and forecast | UC08, 12, 16, 37-45, 64-66 |
| Access & Governance | RBAC and locked policies, tenant isolation and impersonation, key lifecycle, secret references (env / file / Vault / AWS SM), per-tenant provider keys (BYOK) | UC09-11, 55, 56 |
| Data Governance | retention and scheduled purge, erasure by subject and offboarding export, region-pinned routing, encrypted stored text | UC58-60 |
| Configuration & Change Management | policy versions, diff and rollback, export/import bundles and what-if simulator, drafts and staged rollout | UC61-63 |
| Observability & Operations | request ids, spans and attempts, uniform error envelope, OTLP export, Prometheus `/metrics`, threshold alerts | UC17, 19, 46, 67, 68 |
| Quality & Evaluation | dataset evals, comparison and regression gate, LLM-as-judge, safety evals, online log scoring, user feedback | UC47-52 |

## Quick start (local)
```bash
cp .env.example .env          # placeholders only; set real secrets for anything but local use
make install
make test
make run                      # http://localhost:8000/health
make console                  # Next.js console (needs npm install at the repo root)
```
Seed data and a demo key come from `DEMO_API_KEY` in `.env`. Smoke test a running server:
`scripts/smoke.sh http://localhost:8000 "$DEMO_API_KEY"`.

## Quick start (Docker)
```bash
cp .env.example .env
docker compose up --build                      # gateway on :8000, sqlite volume
docker compose --profile postgres up --build   # also start postgres:16 (set DATABASE_URL)
```
`docker-compose.ha.yml` is an HA experiment (see `docs/runbooks/ha-dr.md`). The Docker image build was not verified in CI here.

## Use-case demo runner
Every use case has a scenario that creates its own sandbox tenant, calls the gateway over HTTP, prints the
checks and cleans up. Details in `demo/README.md`.
```bash
PY=apps/gateway/.venv/bin/python
$PY demo/run_usecases.py --list
$PY demo/run_usecases.py --only UC03 UC07 --json out.json
$PY demo/run_usecases.py                       # everything
```
Use a private gateway with a temp database (see `demo/README.md`) rather than a shared instance. Real
request/response pairs for all 70 use cases, captured from the runner, are in
`apps/console/docs-src/use-case-io.html`.

## Console
Dashboard, usage, logs and traces, audit, keys, tenants, policies, models and routes, evals, playground,
use-case catalogue and documents. It talks to the gateway through a server-side proxy (JWT in an httpOnly
cookie), so the browser never sees gateway credentials. Without a gateway it runs in a clearly marked demo mode.

## Using it as a plugin
```python
# OpenAI SDK: change base_url only
from openai import OpenAI
client = OpenAI(base_url="http://localhost:8000/v1", api_key="sk-gw-...")
client.chat.completions.create(model="fast", messages=[{"role": "user", "content": "hello"}])
```
```python
# Anthropic SDK: point base_url at the gateway (it calls /v1/messages)
import anthropic
c = anthropic.Anthropic(base_url="http://localhost:8000", api_key="sk-gw-...")
c.messages.create(model="fast", max_tokens=64, messages=[{"role": "user", "content": "hello"}])
```
MCP: `POST /mcp` (JSON-RPC over HTTP, `initialize` / `tools/list` / `tools/call`) with your API key; an
MCP server package is in `packages/mcp-server`. `model` is a gateway alias (`GET /v1/models`). Responses carry an extra
`gateway` object (cost, provider, cache hit, PII redactions). More: `docs/plugin-usage.md`, `examples/`.

## Documentation
| Doc | What |
|---|---|
| `arch.html` | layered architecture diagram |
| `docs/architecture.md`, `docs/contracts.md` | text architecture and route table |
| `docs/openapi.json` | OpenAPI (regenerate: `make openapi`) |
| `docs/use-case-taxonomy.md`, `docs/use-cases.md` | the 70 use cases |
| `docs/use-case-code-walkthrough.md` | code-level walkthrough with verified snippets |
| `apps/console/docs-src/use-case-io.html` | request in, response out for every use case |
| `apps/console/docs-src/guide.html` | user guide and FAQ |
| `docs/deployment-vercel.md`, `docs/plugin-usage.md` | hosting and client usage |
| `docs/runbooks/` | HA/DR, restore, incident response |
| `docs/paper/` | white-paper support: standards mapping, related work, references |
| `bench/` | benchmark harness (see limitations) |

## Testing
`make test` runs the gateway pytest suite; `make lint` runs ruff; CI (template at `docs/ci.yml.example`; copy to `.github/workflows/ci.yml` — not included in the first push because the pushing token lacked the `workflow` scope) also builds the
console, runs package tests and checks OpenAPI drift. The use-case suite (`demo/run_usecases.py`) is a separate,
end-to-end check against a running gateway.

## Deployment
- **Vercel** (two projects, Neon + Upstash): `docs/deployment-vercel.md`. **Not deployed by default**; it needs the
  owner's Vercel login. `maxDuration: 60` in `apps/gateway/vercel.json` is our own setting, not a platform
  ceiling; limits are higher on paid plans. Cron endpoints (`/cron/purge`, `/cron/alerts`) need `CRON_SECRET`;
  Vercel Cron issues GET, and the batch `/run` endpoint is POST so it needs an external scheduler (explained there).
- **Docker**: `apps/gateway/Dockerfile`, `docker-compose.yml`. **Kubernetes / queue**: untested stubs in `infra/`.

## Security notes
- API keys are stored as peppered HMAC hashes; plaintext is shown once. Tenant comes from the credential, never the request body.
- Prompts and responses are not logged unless `LOG_PROMPTS=true`; optional application-layer encryption of stored text.
- Secrets can be references (`env:`, `file:`, `vault:`, `awssm:`); per-tenant provider keys are sealed with `GATEWAY_MASTER_KEY` and never returned.
- Production and Vercel refuse to start without a real `API_KEY_PEPPER` and `JWT_SECRET`.
- Tools requested by models are never executed by the chat path; the separate tool gateway needs permission, allow-list, SSRF guard and, for writes, approval.
- `/metrics` needs `METRICS_TOKEN` or a platform admin; cron endpoints need `CRON_SECRET`.
- `.env.example` has placeholders only. Never commit real secrets. Admin JWTs cannot be revoked within their TTL.

## High availability and disaster recovery
Deep `/ready` (per-dependency latency for admins), `/admin/ha/status`, optional read replica and KV fallback,
graceful drain, checksummed backups with verify and `gateway restore`, and a failover drill
(`scripts/failover_drill.py`). Runbooks: `docs/runbooks/`. Verified with fakes (fake KV, temp SQLite), not with real Postgres or Redis failures.

## Evals
Datasets, runs (sliceable), scorers (contains, length, JSON, LLM-judge, PII leak, injection, refusal), comparison with
bootstrap confidence intervals, a regression gate, online scoring of production logs and user feedback.
With the mock provider the judge is a deterministic heuristic, so scores demonstrate the mechanics, not model quality.

## Limits and runaway protection
Per-key / tenant / policy rate limits, call-count quotas, TPM and spend caps with a warning at 80%, concurrency caps,
size caps, run-level call and tool-iteration breakers, loop and duplicate detection, consumer abuse breaker,
kill switches (global, tenant, app, key, model, provider) and anomaly auto-throttle. Configure with `/admin/limits/*`
and the `LIMITS_*` variables in `.env.example`.

## Limitations (honest)
- Real provider adapters (OpenAI-compatible, Anthropic, Gemini, Bedrock, Azure OpenAI) are tested against fakes only. **Bedrock and Azure have never been run against the live services**; Vault and AWS Secrets Manager were only tested with fakes.
- Postgres code paths are untested here (tests and demos use SQLite); the HA drills use fakes.
- Benchmarks in `bench/` use the mock provider, so latency and cost numbers say nothing about real providers.
- Without Neon/Upstash, Vercel is a demo: SQLite in `/tmp` is ephemeral and limits, caches and breakers are per instance.
- Serverless has a request-time cap and no background work; streaming may need `STREAMING_MODE=buffered`.
- Token counts and costs are estimates (about chars/4) unless the provider reports usage.
- PII detection is regex plus validators and injection checks are heuristics; neither is a compliance guarantee.
- JSON output validation does not work with streaming; erasure depends on the caller sending a `user` id.
- Not load-tested or independently security-audited. `infra/k8s` and `infra/queue` are stubs.
- Known issues: `tests/integration/test_batch.py::test_concurrent_runs_do_not_double_process` is flaky under full-suite load (passes alone); the loop guard may not apply on keys that have their own limit policy (observed, unconfirmed); console Evals pages need a tenant selected (not "All tenants"); spend caps fail open if the KV store is down (pauses and kill switches fail closed); latency routing does not re-probe a formerly slow target; streaming with output guardrails adds time-to-first-token (128-char hold-back); a response with no provider usage is billed at $0.
- Independent review (`docs/review/opus-review.md`) found one high, five medium and several low issues; fixes and regression tests are listed in its Remediation section. It was model-assisted, not a third-party audit.
- Run pytest in a clean environment (`env -i HOME=$HOME PATH=$PATH ...`): exported demo variables (ENVIRONMENT, DATABASE_URL, SEED_DEMO_DATA) make a few tests fail.
- Standards mapping (`docs/paper/standards-mapping.md`) is informative: features are mapped to or aligned with frameworks, not certified.

## Repo tree
```
apps/gateway/    FastAPI gateway (gateway/, tests/, api/index.py, Dockerfile, vercel.json)
apps/console/    Next.js admin console (docs-src/ holds authored docs)
packages/        sdk-ts, mcp-server
demo/            use-case runner and demo data loaders
docs/            architecture, contracts, use cases, walkthrough, deployment, runbooks, paper, openapi.json
bench/           benchmark harness
examples/        OpenAI Python/Node, curl, LangChain, Claude agents
infra/           k8s and queue stubs
scripts/         smoke.sh, failover_drill.py
```

## License
No license chosen yet: all rights reserved until the owner picks one.

## Credits
Built by Srini, with AI assistance (Claude) for code, tests and documentation. Review everything before relying on it.
