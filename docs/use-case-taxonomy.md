# Use case taxonomy (Type › Subtype › Name)

Naming convention for every scenario, doc heading and console label: **`UCnn · Type › Subtype › Name`**.
IDs UC01–UC21 are the original suite; UC22–UC70 were added later. All 70 are built and have a runnable scenario (`python demo/run_usecases.py --only UCnn`). Types are grouped in the table below; IDs are stable and not renumbered when a row is regrouped.

| ID | Type | Subtype | Name | Status |
|---|---|---|---|---|
| UC01 | Core LLM Access | Chat completion | OpenAI-compatible chat + model list | built |
| UC20 | Core LLM Access | Chat completion | OpenAI SDK as drop-in plugin | built |
| UC13 | Core LLM Access | Streaming | SSE streaming with usage and PII hold buffer | built |
| UC02 | Core LLM Access | Model abstraction | Aliases and routes | built |
| UC22 | Core LLM Access | Model abstraction | Weighted A/B routing | built |
| UC23 | Core LLM Access | Model abstraction | Canary release (sticky) | built |
| UC24 | Core LLM Access | Model abstraction | Latency-based and round-robin routing | built |
| UC25 | Core LLM Access | Protocol compatibility | Anthropic Messages API (`/v1/messages`) | built |
| UC26 | Core LLM Access | Protocol compatibility | Embeddings (`/v1/embeddings`) | built |
| UC27 | Core LLM Access | Bulk processing | Batch chat in one request | built |
| UC28 | Core LLM Access | Bulk processing | Sliced batch jobs (cron-driven) | built |
| UC36 | Core LLM Access | Provider coverage | AWS Bedrock (Converse, SigV4) | built |
| UC14 | Agents & Tools | Function calling | Tool-call passthrough + capability check | built |
| UC21 | Agents & Tools | Agent loop | Multi-turn tool conversation | built |
| UC29 | Agents & Tools | Governed tool gateway | Authorized tool invocation | built |
| UC30 | Agents & Tools | Governed tool gateway | Human approval for write tools | built |
| UC31 | Agents & Tools | MCP | MCP server over HTTP (`/mcp`) | built |
| UC32 | Agents & Tools | RAG | Grounded answers with citations | built |
| UC33 | Agents & Tools | RAG | Tenant isolation + injection-in-document defense | built |
| UC15 | Agents & Tools | Prompt management | Versioned prompt templates | built |
| UC03 | Data Protection & Safety | PII | Redaction before provider, cache and logs | built |
| UC04 | Data Protection & Safety | PII | Redact-and-restore and block modes | built |
| UC05 | Data Protection & Safety | Content safety | Prompt injection and blocked terms | built |
| UC34 | Data Protection & Safety | Content safety | Moderation categories (local / external) | built |
| UC18 | Data Protection & Safety | Request validation | Context window and capability checks | built |
| UC06 | Reliability & Resilience | Fallback | Fallback chain across providers | built |
| UC35 | Reliability & Resilience | Circuit breaker | Provider breaker open / half-open / close | built |
| UC07 | Reliability & Resilience | Caching | Response cache, per-tenant | built |
| UC08 | Cost & Capacity Control | Rate limiting | Requests per minute with headers | built |
| UC12 | Cost & Capacity Control | Quotas and budgets | Daily token and cost budgets | built |
| UC37 | Cost & Capacity Control | Quotas and budgets | Call-count quotas (min/hour/day/month) | built |
| UC38 | Cost & Capacity Control | Quotas and budgets | TPM and spend caps with 80% warning | built |
| UC39 | Cost & Capacity Control | Capacity | Concurrency limits | built |
| UC40 | Cost & Capacity Control | Capacity | Bulk and per-request size limits | built |
| UC41 | Cost & Capacity Control | Runaway protection | Run-level circuit breaker (N calls / tool iterations) | built |
| UC42 | Cost & Capacity Control | Runaway protection | Loop and duplicate-request detection | built |
| UC43 | Cost & Capacity Control | Runaway protection | Consumer abuse circuit breaker | built |
| UC44 | Cost & Capacity Control | Runaway protection | Kill switches and emergency stop | built |
| UC45 | Cost & Capacity Control | Runaway protection | Anomaly detection and auto-throttle | built |
| UC16 | Cost & Capacity Control | Cost analytics | Cost tracking and usage summaries | built |
| UC09 | Access & Governance | Authorization | RBAC, policies and locked controls | built |
| UC10 | Access & Governance | Multi-tenancy | Tenant isolation + impersonation | built |
| UC11 | Access & Governance | Key lifecycle | Create, rotate, revoke | built |
| UC17 | Observability & Operations | Logs and tracing | Request ids, spans, attempts | built |
| UC46 | Observability & Operations | Logs and tracing | OTLP trace export | built |
| UC19 | Observability & Operations | Error handling | Uniform error envelope | built |
| UC47 | Quality & Evaluation | Offline evals | Dataset eval run against a model alias | built |
| UC48 | Quality & Evaluation | Offline evals | Model / route / prompt comparison and regression gate | built |
| UC49 | Quality & Evaluation | Scorers | LLM-as-judge scoring through the gateway | built |
| UC50 | Quality & Evaluation | Scorers | Safety evals: PII leak, injection and refusal checks | built |
| UC51 | Quality & Evaluation | Log evals | Online scoring of recent production requests | built |
| UC52 | Quality & Evaluation | Log evals | User feedback (thumbs, labels) attached to request logs | built |
| UC53 | Data Protection & Safety | Output validation | JSON Schema response validation with auto-repair | built |
| UC54 | Reliability & Resilience | Retry | Retry with backoff, jitter and Retry-After | built |
| UC55 | Access & Governance | Secrets management | Secret references (env, file, Vault, AWS Secrets Manager) | built |
| UC56 | Access & Governance | Secrets management | Per-tenant provider keys (BYOK), encrypted at rest | built |
| UC57 | Core LLM Access | Provider coverage | Azure OpenAI deployment adapter | built |
| UC58 | Data Governance | Retention | Retention policies and scheduled purge | built |
| UC59 | Data Governance | Privacy rights | Erasure by subject and tenant offboarding export | built |
| UC60 | Data Governance | Residency | Region-pinned routing and encrypted stored text | built |
| UC61 | Configuration & Change Management | Versioning | Policy versions, diff and rollback | built |
| UC62 | Configuration & Change Management | Promotion | Export/import bundles and what-if simulator | built |
| UC63 | Configuration & Change Management | Rollout | Draft, publish and staged activation | built |
| UC64 | Cost & Capacity Control | Billing | Usage reconciliation against provider invoices | built |
| UC65 | Cost & Capacity Control | Billing | Showback / chargeback reports and CSV export | built |
| UC66 | Cost & Capacity Control | Cost analytics | Cost trends and forecast | built |
| UC67 | Observability & Operations | Metrics | Prometheus-format metrics endpoint | built |
| UC68 | Observability & Operations | Alerting | Threshold alert rules evaluated by cron | built |
| UC69 | Reliability & Resilience | High availability | Replica failover drill | built |
| UC70 | Reliability & Resilience | Disaster recovery | Backup, restore and verification | built |
