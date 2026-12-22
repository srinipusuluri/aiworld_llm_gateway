# Standards mapping (informative)

Maps controls actually present in `apps/gateway/gateway/` (paths below are relative to that directory) to
public frameworks. Status values: **implemented** (code path exists and is exercised by tests),
**partial** (exists but best-effort or limited scope), **planned** (not in the code today).
Statuses were assigned by reading the code in December 2026 (updated after UC53-UC70 were built), not by an audit.

> **What this does not claim.** This is not a certification, attestation, conformity assessment or legal
> advice. The gateway is a software component; ISO/IEC 27001, ISO/IEC 42001, GDPR and the EU AI Act apply to
> organisations and their use of systems, not to a code base. Nothing here shows compliance with any
> standard. The project has not been load-tested or independently security-audited (README, "Limitations").
> PII detection is regex plus validators and will miss items. Injection checks are heuristics.
> Citations: see `refs.bib` (keys in brackets).

## Table 1. OWASP Top 10 for LLM Applications, 2026 edition [owasp_llm_2026]

Category names are as listed in the project README (verified). Only the names were verified; the
category descriptions were not read in full, so LLM08 in particular is mapped by name only. The previous
2025 edition [owasp_llm_2025] uses different numbering (for example Unbounded Consumption was LLM10:2025).

| OWASP 2026 category | Gateway control | Module path | Status |
|---|---|---|---|
| LLM01 Prompt Injection | Regex rule heuristics on input (ignore-instructions, system-prompt exfiltration, ...), flag or block per tenant policy; injection-in-document defence for RAG text; placeholder neutralisation so user text cannot forge `[EMAIL_1]` tokens | `guardrails/injection.py`, `guardrails/pii.py` (`neutralize_placeholders`), `integrations/rag.py` | partial (heuristics only; module docstring: "never a complete defence") |
| LLM02 Sensitive Information Disclosure | PII redaction before provider call, cache key and logs; redact-and-restore or block modes; prompts/responses not logged unless `LOG_PROMPTS=true`; per-tenant cache keys | `guardrails/pii.py`, `core/pipeline.py`, `config.py`, `resilience/cache.py` | implemented (regex + checksum validators; recall limited) |
| LLM03 Excessive Agency | Chat pipeline never executes model tool calls; separate governed tool gateway with role allow-lists, human-approval tokens for write tools, per-run tool-iteration cap | `tools/service.py`, `routers/tools.py`, `limits/enforcer.py` (`max_tool_iterations_per_run`) | implemented |
| LLM04 Supply Chain | Custom httpx adapters instead of vendor SDKs (small dependency surface); model registry with enable/disable and tags. No SBOM, artifact signing, or model provenance checks | `providers/`, `routing/registry.py` | partial |
| LLM05 Data and Model Poisoning | RAG corpus is tenant-scoped and PII-redacted at ingestion; ingestion size caps. No poisoning or anomaly detection on documents | `integrations/rag.py`, `storage/sql/rag_store.py`, `limits/` (`max_rag_ingest_docs`) | partial |
| LLM06 Unbounded Consumption | Per-key/tenant RPM, call-count quotas (min/hour/day/month), TPM, spend caps, daily budgets, concurrency leases, per-request caps, run-level breaker (calls, tool iterations, cost, tokens, duration), loop guard, consumer breaker, retry-attempt budget, pause switches | `resilience/rate_limit.py`, `limits/enforcer.py`, `contracts/limits.py`, `billing/budgets.py` | implemented (fixed-window counters; no load test) |
| LLM07 Misinformation | Offline dataset evals (exact/regex/JSON/semantic/LLM-judge scorers) and online log scoring; no grounding or citation verification in the serving path | `evals/` | partial |
| LLM08 Hidden Context Exposure | Exfiltration-phrase heuristic; tenant-scoped retrieval; PII redaction on output. No dedicated system-prompt confidentiality control | `guardrails/injection.py`, `guardrails/pii.py` | partial (name-only mapping) |
| LLM09 Vector and Embedding Weaknesses | Tenant-scoped chunk store and retrieval; embeddings via gateway providers. No embedding-inversion or access-pattern defences | `integrations/rag.py`, `storage/sql/rag_store.py`, `providers/embeddings.py` | partial |
| LLM10 Improper Output Handling | Output PII/blocked-term checks, including on streams with a hold buffer; capability checks on `response_format`. JSON Schema response validation with bounded auto-repair re-asks (UC53; not available when streaming) | `core/pipeline.py` (`_StreamText`), `validation/`, `guardrails/validators.py` | partial (schema checks structure, not truth; stream excluded) |

OWASP API Security Top 10 2023 [owasp_api_2023], additional informative rows:

| API risk | Gateway control | Module path | Status |
|---|---|---|---|
| API1 BOLA / API5 BFLA | Tenant id taken from key/token, never body; every repo call tenant-filtered; RBAC permission matrix; ABAC model policies (deny wins) | `auth/`, `authz/engine.py`, `authz/permissions.py`, `storage/sql/store.py` | implemented |
| API2 Broken Authentication | HMAC-SHA256 peppered key hashes with constant-time compare [rfc2104]; JWT HS256 pinned; OIDC/JWKS verification [rfc7519, rfc7517, rfc8725]; login throttle; prod refuses dev secrets | `auth/api_keys.py`, `auth/jwt_tokens.py`, `auth/oidc.py`, `routers/auth.py`, `config.py` | implemented |
| API4 Unrestricted Resource Consumption | See LLM06 row | `limits/`, `resilience/` | implemented |
| API7 SSRF | URL syntax and public-IP checks for tool endpoints with host allow-lists | `tools/ssrf.py` | implemented (DNS-rebinding resilience not assessed) |
| API8 Security Misconfiguration | Startup refusal without real pepper/JWT secret in production/Vercel | `config.py` | partial |

## Table 2. NIST AI RMF 1.0 functions and Generative AI Profile risks [nist_ai_rmf, nist_ai_600_1]

Risk names below were read from the NIST AI 600-1 text (section 2 list of twelve risks). Mappings are the
author's judgement and the gateway addresses at most a runtime slice of each risk.

| RMF function / GenAI risk | Requirement or risk | Gateway control | Module path | Status |
|---|---|---|---|---|
| Govern | Accountability, policy ownership | Role model, locked policies that tenants cannot loosen, audit trail of allow/deny and impersonation | `authz/`, `authz/audit.py`, `limits/policy.py` | implemented (audit log is not tamper-evident) |
| Govern | Documented use cases and taxonomy | Use-case taxonomy docs (Type > Subtype > Name) | `docs/use-case-taxonomy.md` | implemented (documentation only) |
| Map | Know the AI system context and capabilities | Model registry with capabilities, context window, tags, cost; per-tenant allow lists | `routing/registry.py`, `contracts/registry.py` | implemented |
| Measure | Track performance and risk metrics | Request logs with tokens, cost, latency, fallback; usage summaries; OTLP trace export [otlp_spec]; offline evals and online log evals | `core/tracing.py`, `routers/admin_observability.py`, `evals/` | implemented (OTLP export is JSON over HTTP built in-process; not validated against multiple collectors) |
| Manage | Respond to and contain risk | Guardrail block/flag, circuit breakers, fallback, pause switches (global/tenant/app/key/model/provider), run and consumer breakers | `guardrails/`, `resilience/circuit_breaker.py`, `routing/router.py`, `limits/enforcer.py` | implemented |
| Manage | Change control for policies | Immutable policy versions with diff and rollback, export/import bundles, what-if simulator, drafts with staged activation (UC61-63) | `config_mgmt/` | implemented (exercised against the mock provider and SQLite only) |
| GenAI: Data Privacy | Leakage / unauthorised disclosure of personal data | PII redaction, no-prompt-logging default, tenant isolation of cache and RAG | `guardrails/pii.py`, `config.py`, `resilience/cache.py` | implemented / partial (recall limits) |
| GenAI: Information Security | Offensive-cyber and attack-surface risk incl. prompt injection | Injection heuristics, SSRF checks, tool authorisation, auth hardening | `guardrails/injection.py`, `tools/ssrf.py`, `auth/` | partial |
| GenAI: Confabulation | Confidently stated false content | Evals only; no runtime grounding check | `evals/` | partial |
| GenAI: Dangerous, Violent, or Hateful Content; Obscene, Degrading, and/or Abusive Content | Harmful content | Local keyword/category moderation and optional external moderation call | `guardrails/moderation.py` | partial (local mode is lexical) |
| GenAI: Value Chain and Component Integration | Untraceable third-party components | Per-attempt provider/model recorded in request logs; no SBOM | `core/pipeline.py`, `storage/sql/store.py` | partial |
| GenAI: Human-AI Configuration | Over-reliance, automation of decisions | Human approval step for write tools | `tools/service.py` | partial |
| GenAI: Information Integrity | Content provenance, synthetic content | None | none | planned |
| GenAI: CBRN; Harmful Bias; Intellectual Property; Environmental | Outside gateway runtime scope except via moderation categories | n/a (environmental: cost/tokens are metered only) | n/a | not addressed |

## Table 3. ISO/IEC 27001:2022, ISO/IEC 42001:2023, ISO/IEC 23894:2023 (theme level)

Standard texts are paywalled; ISO pages returned HTTP 403 to automated fetch, so only edition, title and
scope statements from publisher listings were verified [iso_27001, iso_42001, iso_23894]. No Annex A control
numbers or clause numbers are cited. Themes are generic information-security / AI-management concepts.

| Standard / theme | Requirement or risk | Gateway control | Module path | Status |
|---|---|---|---|---|
| 27001 Annex A, access control and identity | Least privilege, credential lifecycle | RBAC/ABAC, API key issue/rotate/revoke/expire, JWT/OIDC | `authz/`, `auth/`, `routers/admin_keys.py` | implemented |
| 27001, cryptography and secrets | Protect credentials | Peppered HMAC key hashes; plaintext shown once. Secret references (`env:`/`file:`/`vault:`/`awssm:`, UC55; Vault and AWS only tested with fakes), per-tenant provider keys sealed with an AES-GCM keyring (UC56); no KMS integration | `auth/api_keys.py`, `secrets/`, `security/` | partial |
| 27001, logging and monitoring | Event logging, monitoring | Audit events, request logs, trace export | `authz/audit.py`, `core/logging.py`, `core/tracing.py` | implemented |
| 27001, operations / resilience | Availability, redundancy | Fallback, retry, circuit breaker, deep readiness, failover drill, checksummed backup and restore (UC54, UC69, UC70); clustering is a deployment concern, k8s manifests are untested stubs; failover verified with fakes, not real Postgres/Redis | `routing/router.py`, `resilience/`, `ha/`, `routers/health.py`, `infra/` | partial |
| 27001, secure development / testing | Security testing | Unit, integration, security tests (auth alg confusion, authz matrix, hardening); no pen-test, CI scanning not assessed | `apps/gateway/tests/security/` | partial |
| 27001, supplier relationships | Third-party providers | Provider allow-list by tenant policy (`allow_external_providers`, `private` tags) | `routing/registry.py`, `authz/engine.py` | partial |
| 42001, AI risk and impact management | Identify and treat AI risks at runtime | Guardrails, limits, evals, pause switches | `guardrails/`, `limits/`, `evals/` | partial |
| 42001, performance evaluation | Monitor and measure AI system performance | Offline and online evals, usage dashboards | `evals/`, `routers/admin_observability.py` | implemented |
| 42001, operation and lifecycle controls | Controlled change of models and prompts | Versioned prompt templates; model registry; policy version history, rollback and staged rollout (UC61-63); canary for model routing | `prompts/templates.py`, `routing/strategies.py`, `config_mgmt/` | implemented |
| 42001, documentation and transparency | Records of system behaviour | Per-request attempts, spans, guardrail flags; use-case docs | `core/context.py`, `docs/` | partial |
| 23894, risk assessment inputs | Risk sources and treatment | Informational; this table is a lightweight input, not a risk assessment | n/a | not addressed |

## Table 4. GDPR, Regulation (EU) 2016/679 [gdpr]

Article numbers are the widely known ones (Art. 5, 17, 25, 28, 32, Chapter V); the EUR-Lex page could not
be fetched, so article text was not re-read in this session. Whether any of this satisfies a controller's
obligations depends on deployment and legal context.

| GDPR provision | Requirement | Gateway control | Module path | Status |
|---|---|---|---|---|
| Art. 5(1)(c) data minimisation | Send only necessary personal data to providers | PII redaction/block before provider call; placeholders restored only on return | `guardrails/pii.py`, `core/pipeline.py` | implemented (detector recall limited) |
| Art. 5(1)(e) storage limitation | Time-bounded retention | Prompts not stored by default; cache has TTL (`CACHE_TTL_S`); run state has TTL. Per-tenant retention policy with a floor, legal hold and scheduled purge of logs and related tables (UC58); RAG corpora are not purged by it | `governance/`, `config.py`, `resilience/cache.py` | partial |
| Art. 17 erasure | Ability to delete a data subject's data | Erasure by subject (anonymize or delete, receipt with counts and hash) and tenant offboarding export (UC59); depends on the `user` field being sent; RAG documents only when their metadata names the subject | `governance/service.py` | partial |
| Art. 25 data protection by design and default | Default-private settings | Logging of prompts off by default; tenant from credentials; redaction before cache | `config.py`, `auth/dependencies.py` | implemented |
| Art. 28 processor | Processor terms, sub-processors | Gateway can restrict tenants to `private`-tagged models (no external providers); sub-processor list/DPAs are organisational | `routing/registry.py`, `authz/engine.py` | partial |
| Art. 32 security of processing | Appropriate technical measures | Hashed credentials, TLS termination at host, RBAC, audit, rate limiting. Optional application-layer sealing of stored log text and BYOK keys (UC56, UC60); the database itself is not encrypted by the gateway | see Table 3, `governance/logcrypto.py` | partial |
| Chapter V transfers | Restrict transfers outside the EEA | Only indirect: external-provider flag and private-model routing. Region-pinned routing per tenant (`allowed_regions`, fail closed for models without region metadata, UC60); controls where requests are sent, not where the database lives | `governance/residency.py`, `routing/registry.py` | partial |
| Art. 30 / 33 records and breach handling | Records of processing, notification | Audit trail and request metadata support records; no breach workflow | `authz/audit.py` | partial |

## EU AI Act note [eu_ai_act]

The gateway is general-purpose infrastructure; classification under the Act depends on the downstream use
case and role of the deploying organisation. A search result indicates the Act has been amended by
Regulation (EU) 2026/1744 (not read in full); use the consolidated text. No row above claims Act
compliance. Record keeping and human-oversight themes are loosely supported by request logs and
tool-approval flows, nothing more.

## Known unimplemented capabilities (stated explicitly)

Not covered even now: tamper-evident audit log; KMS-backed keys; Vault, AWS Secrets Manager, Bedrock and Azure against the real services (fakes only); Postgres paths; load testing;
distributed rate limiting beyond KV counters (fixed windows); semantic cache (cache is exact-match
per tenant); batch queue/async workers (README).
