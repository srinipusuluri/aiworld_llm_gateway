# Architecture

```mermaid
flowchart LR
  C[Client / OpenAI SDK / MCP] -->|X-API-Key or Bearer| MW[Request context middleware]
  UI[Next.js console] -->|BFF proxy, JWT in httpOnly cookie| MW
  MW --> AUTH[Auth: API key / JWT / OIDC]
  AUTH --> AZ[Authz + tenant isolation]
  AZ --> PIPE[Pipeline]
  subgraph PIPE_[Pipeline]
    direction TB
    RL[Rate limit] --> GR[Guardrails: PII, injection, content]
    GR --> CA[Cache]
    CA --> RT[Router + fallback + circuit breaker]
    RT --> PR[Provider adapters]
    PR --> BI[Cost + budget + usage]
  end
  PIPE --- PIPE_
  PR --> P1[(OpenAI-compatible)]
  PR --> P2[(Anthropic / Gemini / Bedrock)]
  PR --> P3[(Mock provider)]
  BI --> DB[(SQL: sqlite / Neon Postgres)]
  RL --> KV[(KV: Memory / Upstash)]
  CA --> KV
```

## Request lifecycle
1. Middleware assigns/validates `X-Request-ID`, strips the `/api/index` prefix (Vercel), logs metadata only.
2. Auth resolves an `Identity` (tenant always comes from the key record or token claim, never the body).
3. Authz checks role permissions and model allow-lists; platform admins may impersonate a tenant (audited).
4. The pipeline applies rate limits, guardrails (PII redact/block, injection heuristics), cache lookup, routing with fallback and circuit breaking, calls a provider adapter, then records cost and usage (awaited in-request).
5. Responses are strict OpenAI shape plus a `gateway` object; streaming ends with `data: [DONE]`.

## Key decisions
- Custom provider adapters over raw `httpx`: no vendor SDKs, small serverless bundle.
- Storage behind protocols: SQLAlchemy async (sqlite local, Postgres in prod) and `KVStore` (Memory or Upstash REST).
- Stateless per request; no background tasks, so the same code runs on Vercel, Docker and Kubernetes.
- Tools are never executed by the gateway; `tool_calls` are returned to the caller.

See `docs/PLAN.md` for frozen contracts and `docs/deployment-vercel.md` for hosting details.

## Modules added after the first build (UC22-UC70)
All live under `apps/gateway/gateway/`; each is reached from the same pipeline or from its own router in `routers/` (loaded via `routers/extras.py`).

| Module | Purpose | Use cases |
|---|---|---|
| `routing/strategies.py`, `routing/router.py` | weighted, canary, latency, round-robin; retry loop | UC22-24, UC54 |
| `resilience/retry.py` | backoff, jitter, Retry-After decisions | UC54 |
| `validation/` | JSON Schema check and auto-repair re-asks | UC53 |
| `providers/azure_openai.py`, `bedrock.py`, `aws_sigv4.py` | Azure OpenAI and Bedrock adapters (raw httpx) | UC36, UC57 |
| `tools/`, `integrations/` | governed tool gateway, approvals, MCP, RAG | UC29-33 |
| `limits/` | quotas, TPM, concurrency, run/loop/consumer breakers, kill switches | UC37-45 |
| `secrets/`, `security/` | secret references, keyring, per-tenant provider keys | UC55-56 |
| `governance/` | retention, erasure, export, residency, encrypted log text | UC58-60 |
| `config_mgmt/` | versions, diff, rollback, bundles, simulator, drafts | UC61-63 |
| `analytics/` | reconciliation, showback, trends, metrics, alerts | UC64-68 |
| `ha/` | readiness, failover, drain, backup/restore | UC69-70 |
| `evals/` | datasets, runs, scorers, gate, online scoring, feedback | UC47-52 |

Pipeline order is documented in `arch.html`. State that must be shared across instances (limits, breakers, caches) uses the KV store; without Upstash it is per instance.
