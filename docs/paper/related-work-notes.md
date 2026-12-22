# Related-work positioning notes

Cite keys refer to `refs.bib`. Tone is neutral. Statements about other gateways are limited to what their
official documentation pages state (fetched December 2026); absence from a page is not evidence that a
product lacks a feature.

## 1. Standards, regulation and threat catalogues
Keys: nist_ai_rmf, nist_ai_600_1, iso_42001, iso_23894, iso_27001, eu_ai_act, gdpr, owasp_llm_2026,
owasp_llm_2025, owasp_api_2023, mitre_atlas.

The NIST AI RMF organises risk work into Govern, Map, Measure and Manage [nist_ai_rmf], and its Generative
AI Profile enumerates twelve GenAI-specific risks [nist_ai_600_1]. ISO/IEC 42001 and 23894 give
management-system and risk-guidance framings [iso_42001, iso_23894], and ISO/IEC 27001 covers information
security management [iso_27001]. These are organisational frameworks; a gateway can supply technical
evidence (logs, enforced limits, access control) but cannot by itself satisfy them. The paper should say so
and use the mapping tables in `standards-mapping.md` as informative alignment, not a conformity claim.

OWASP's LLM Top 10 has a 2026 edition (published 4 August 2026 per the project README) that renumbers
earlier categories [owasp_llm_2026]; the 2025 edition [owasp_llm_2025] remains widely cited. The paper
should name the edition it maps to. OWASP API Security 2023 [owasp_api_2023] is relevant because the
gateway is first an API. MITRE ATLAS [mitre_atlas] is useful as a vocabulary for adversary techniques when
describing the threat model. The EU AI Act and GDPR [eu_ai_act, gdpr] set context for data minimisation and
record keeping; the gateway implements redaction before provider calls but not retention or erasure.

## 2. Web, identity and telemetry standards
Keys: rfc7519, rfc8725, rfc6749, rfc7517, rfc8259, rfc9110, rfc6585, rfc2104, oidc_core, w3c_trace_context,
otlp_spec, whatwg_sse, aws_sigv4, json_schema_2020_12, mcp_spec_2025_03_26, mcp_spec_2026_07_28,
openai_chat_api, anthropic_messages_api, vercel_limits.

Authentication uses HMAC-hashed API keys [rfc2104], JWTs [rfc7519] with best-current-practice algorithm
pinning [rfc8725], and OIDC discovery/JWKS [oidc_core, rfc7517]. Rate-limit responses use HTTP 429
[rfc6585, rfc9110]. Streaming follows the server-sent events format [whatwg_sse] as used by the OpenAI Chat
Completions API [openai_chat_api]; an Anthropic-compatible Messages endpoint is provided [anthropic_messages_api].
Bedrock requests are signed with SigV4 [aws_sigv4]. Telemetry is emitted in OTLP form [otlp_spec]; the
gateway derives deterministic trace/span ids from request ids, and W3C Trace Context [w3c_trace_context]
header propagation should be checked in code before the paper claims it (not verified in this research).
The gateway's MCP endpoint reports revision 2025-03-26 [mcp_spec_2025_03_26]; the latest revision at access
time is 2026-07-28 [mcp_spec_2026_07_28], so the paper should state which revision is implemented and
that it lags the latest. Vercel's documented function limits [vercel_limits] now list 300 s default and
800 s maximum duration on Pro/Enterprise with Fluid compute, and 4.5 MB request/response bodies; this
differs from the repository README's "60 s cap" and `vercel.json` `maxDuration: 60`, which should be
reconciled (the repo setting may be a deliberate choice, not a platform limit).

## 3. Prompt injection and LLM application security
Keys: greshake2023indirect, perez2022ignore, debenedetti2024agentdojo, inan2023llamaguard.

Perez and Ribeiro catalogue direct goal-hijacking and prompt-leaking attacks [perez2022ignore]; Greshake et
al. show indirect injection through retrieved or tool-supplied content in LLM-integrated applications
[greshake2023indirect]; AgentDojo provides an environment for measuring injection attacks and defences on
tool-using agents [debenedetti2024agentdojo]. Llama Guard is a model-based input/output safeguard
[inan2023llamaguard]. The gateway's detector is a set of regex heuristics, a lower-recall, lower-cost
approach than a classifier; the paper should evaluate it as such (flag/block rates on a labelled set) and
not claim defence against adaptive attacks. Any detection-rate numbers must come from the repository's own
eval runs, which this research did not execute.

## 4. Routing, cascading and cost control
Keys: chen2023frugalgpt, ong2024routellm, ding2024hybridllm.

FrugalGPT studies LLM cascades, adaptation and approximation to cut cost [chen2023frugalgpt]; RouteLLM
learns routers from preference data [ong2024routellm]; Hybrid LLM routes queries by predicted difficulty
[ding2024hybridllm]. These are learned or quality-aware routers. The gateway's strategies (priority,
cheapest, weighted A/B, sticky canary, latency EWMA, round robin) are rule-based and operator-configured;
there is no learned quality predictor. The comparison should be framed as complementary: a learned router
could be a strategy plugin. (LLM-Blender, arXiv:2306.02561, was verified but not cited since the gateway
does not ensemble outputs.)

## 5. Caching
Keys: gill2024meancache, gptcache.

GPTCache is a software project offering semantic caching [gptcache], and MeanCache studies user-centric
semantic caching [gill2024meancache]. The gateway cache is exact-match, keyed per tenant and model, and
limited to non-streaming, tool-free requests that are deterministic (temperature 0) or opted in. This avoids
cross-tenant leakage risk but gives lower hit rates than semantic approaches. Hit-rate claims need
measured workloads.

## 6. Serving systems, RAG and RAG security
Keys: kwon2023vllm, yu2022orca, lewis2020rag, zou2024poisonedrag.

vLLM/PagedAttention and Orca address inference-server throughput and scheduling [kwon2023vllm, yu2022orca];
the gateway sits above such servers and does not manage GPU memory, so these works frame the
layer boundary rather than compete. RAG originates with Lewis et al. [lewis2020rag]; PoisonedRAG shows
knowledge-corruption attacks on retrieval corpora [zou2024poisonedrag]. The gateway's RAG integration is
tenant-scoped with ingestion-time redaction, but has no poisoning detection (see OWASP LLM05 row).

## 7. PII leakage and detection
Keys: lukas2023pii, presidio.

Lukas et al. analyse how PII leaks from language models and evaluate scrubbing defences
[lukas2023pii]; Presidio is an open-source detection/anonymisation framework [presidio]. The gateway's
detector is regex plus validators (Luhn, IBAN, phone, IP), so recall on names and free-form identifiers is
expected to be low compared with NER-based tools; measure and report precision/recall on a labelled set.

## 8. Evaluation
Keys: liang2022helm, zheng2023judge, liu2023geval.

HELM argues for broad, multi-metric evaluation [liang2022helm]; MT-Bench and Chatbot Arena examine
LLM-as-a-judge agreement and biases [zheng2023judge]; G-Eval uses GPT-4 with form-filling for NLG
evaluation [liu2023geval]. The gateway offers deterministic scorers, an LLM-judge scorer with a heuristic
fallback, and metadata-only online scoring of logged traffic. It is an evaluation harness at the gateway,
not a benchmark; claims about judge reliability should cite the literature rather than the gateway.

## 9. Resilience, rate limiting, multi-tenancy
Keys: nygard2018release, fowler2014circuitbreaker, tarjan2017ratelimiters, cuervo2017overload, bezemer2010multitenant.

The circuit breaker pattern is popularised in Nygard's book [nygard2018release] and summarised by Fowler
[fowler2014circuitbreaker]; the gateway's provider breaker follows closed/open/half-open with 5 failures in
60 s opening for 30 s (from code). Stripe describes request-rate, concurrency and load-shedding limiters
[tarjan2017ratelimiters], and the Google SRE chapter covers per-customer quotas, retry budgets and
client-side throttling [cuervo2017overload]; the gateway implements fixed-window quotas, concurrency
leases and a retry-attempt budget. Multi-tenancy trade-offs are discussed by Bezemer and Zaidman
[bezemer2010multitenant]; the gateway uses shared-schema tenancy with a mandatory `tenant_id` on repository
calls, which is a logical, not physical, isolation.

## 10. Existing gateways (official docs only)
Keys: litellm_docs, portkey_docs, kong_ai_gateway, cloudflare_ai_gateway, azure_apim_ai_gateway,
bedrock_guardrails, openrouter_docs, helicone_docs.

- LiteLLM Proxy: self-hosted OpenAI-compatible endpoint for 100+ providers; its page lists virtual keys with
  budgets and rate limits, spend tracking, load balancing/fallbacks/retries, guardrails (content filters, PII
  masking), logging integrations (including OpenTelemetry), an admin UI, SSO, and MCP/A2A access [litellm_docs].
- Portkey: page lists guardrails, routing, simple and semantic caching, MCP support, fallbacks, conditional
  routing, retries, circuit breaker, load balancing, canary testing, budget and rate limits [portkey_docs].
- Kong AI Gateway: page lists multi-LLM access, load balancing and failover, semantic cache, prompt
  guarding, PII sanitisation, response guarding, cloud guardrail integrations, cost management, rate
  limiting, MCP/A2A, auth strategies, analytics and OpenTelemetry support, and managed or self-hosted
  deployment [kong_ai_gateway].
- Cloudflare AI Gateway: page lists analytics, logging, caching, rate limiting, retries, model fallback and
  routing across multiple providers [cloudflare_ai_gateway].
- Azure API Management AI gateway: page lists token limit/quota policies, semantic caching, managed
  identity and OAuth, Azure AI Content Safety moderation, load balancing (round-robin, weighted,
  priority, session-aware), backend circuit breaker honouring Retry-After, token metrics and logging, MCP
  server exposure [azure_apim_ai_gateway].
- Amazon Bedrock Guardrails: a safeguard service rather than a gateway: content filters, denied topics,
  word filters, sensitive-information filters, contextual grounding checks, automated reasoning checks,
  guardrail versions, and a standalone ApplyGuardrail API [bedrock_guardrails].
- OpenRouter: unified OpenAI-compatible API to many models with automatic fallbacks and cost-aware routing
  [openrouter_docs].
- Helicone: page describes an OpenAI-compatible gateway with logging/observability and fallbacks
  [helicone_docs].

## Candid gaps versus existing gateways
Comparison is against capabilities the cited pages state; this project is a research/reference implementation.

1. Maturity: not load-tested, not independently security-audited, not deployed to Vercel at time of writing
   (README). Established products have production track records this project lacks.
2. Semantic caching: absent (exact-match only), while Portkey, Kong and Azure APIM pages list it.
3. Provider breadth: a handful of adapters (OpenAI-compatible, Anthropic, Gemini, Bedrock, mock) versus
   the 100+ providers LiteLLM states.
4. Guardrail depth: regex PII and injection heuristics and keyword moderation; no classifier or managed
   guardrail service in the default path (an optional external moderation call exists). Bedrock Guardrails,
   Kong and Azure list model-based or managed checks.
5. Secrets management: provider keys come from environment variables; no Vault/Secrets Manager integration.
6. Retention, erasure, data residency and policy versioning: not implemented (see standards mapping).
7. Response validation: no schema validation of model output in the serving path.
8. Distribution: no SSO beyond OIDC bearer verification noted in code; no managed control plane or HA
   reference deployment (k8s manifests are untested stubs).
9. Rate limiting is fixed-window over a KV store, which permits bursts at window edges, unlike
   token-bucket or sliding-window designs.
10. Native strengths to claim carefully (only after measurement): per-run circuit breakers and loop guards
    for agent workloads, locked tenant policies, deterministic sticky canary routing, human-approval tool
    gateway, and a metadata-only online eval path. Whether competitors offer equivalents was not exhaustively
    checked; do not state they lack them.
