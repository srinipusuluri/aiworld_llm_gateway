// Runtime (zod) mirrors of the C8 shapes in types.ts. Used by scripts/contract-check.mjs to
// validate the real gateway's responses. Keep dependency-free (only zod) so Node can import it directly.
import { z } from "zod";

const nstr = z.string().nullable();
export const page = <T extends z.ZodTypeAny>(item: T) => z.object({ items: z.array(item), next_cursor: nstr });

export const ApiKeyOut = z.object({
  id: z.string(), name: z.string(), tenant_id: z.string(), application_id: nstr, key_prefix: z.string(),
  roles: z.array(z.string()), status: z.enum(["active", "revoked", "expired"]), created_at: z.string(),
  expires_at: nstr, revoked_at: nstr, last_used_at: nstr,
});
export const ApiKeyCreated = z.object({ key: ApiKeyOut, secret: z.string().min(10) });

export const RequestLog = z.object({
  request_id: z.string(), client_request_id: nstr, created_at: z.string(), tenant_id: z.string(), application_id: nstr, api_key_id: nstr,
  user_id: nstr, model_alias: z.string(), provider: nstr, provider_model: nstr,
  status: z.enum(["success", "error", "blocked"]), http_status: z.number(), error_code: nstr,
  input_tokens: z.number(), output_tokens: z.number(), cost_usd: z.number(), latency_ms: z.number(),
  cache_hit: z.boolean(), fallback_used: z.boolean(), stream: z.boolean(),
});
export const RequestLogDetail = RequestLog.extend({
  attempts: z.array(z.object({ provider: z.string(), model_id: z.string(), alias: z.string(), status: z.string(), error_code: nstr, latency_ms: z.number() })),
  spans: z.array(z.object({ name: z.string(), start_ms: z.number(), duration_ms: z.number(), attrs: z.record(z.unknown()) })),
  pii_counts: z.record(z.number()), guardrail_flags: z.array(z.string()),
  prompt_preview: nstr, response_preview: nstr,
});
export const UsageSummary = z.object({
  from: z.string(), to: z.string(), group_by: z.enum(["day", "model", "application", "provider", "api_key"]),
  totals: z.object({
    requests: z.number(), errors: z.number(), blocked: z.number(), input_tokens: z.number(), output_tokens: z.number(),
    cost_usd: z.number(), cache_hits: z.number(), avg_latency_ms: z.number(), p95_latency_ms: z.number(),
  }),
  series: z.array(z.object({ key: z.string(), requests: z.number(), input_tokens: z.number(), output_tokens: z.number(), cost_usd: z.number(), errors: z.number(), avg_latency_ms: z.number() })),
});
export const AuditEvent = z.object({
  id: z.string(), ts: z.string(), actor: z.string(), tenant_id: nstr, action: z.string(), resource: z.string(),
  decision: z.enum(["allow", "deny"]), reason: z.string(), request_id: nstr,
});
export const Identity = z.object({
  subject: z.string(), user_id: nstr, tenant_id: z.string(), application_id: nstr, api_key_id: nstr,
  roles: z.array(z.string()), auth_method: z.enum(["api_key", "jwt", "oidc"]), acting_tenant_id: nstr,
});
export const TokenResponse = z.object({ access_token: z.string(), token_type: z.string(), expires_in: z.number(), identity: Identity });
// Anonymous form is {status}; the authenticated admin form adds the detail fields.
export const ReadyStatus = z.object({
  status: z.enum(["ok", "degraded", "not_ready"]),
  db: z.enum(["ok", "error"]).optional(), kv: z.enum(["memory", "upstash"]).optional(), kv_ok: z.boolean().optional(),
  storage: z.enum(["sqlite-ephemeral", "sqlite", "postgres"]).optional(), providers: z.record(z.boolean()).optional(),
  ephemeral: z.boolean().optional(), mock_fallback_active: z.boolean().optional(),
});
// Authenticated /ready (what the console sees through the proxy): detail fields are all present.
export const ReadyStatusAdmin = ReadyStatus.required({ db: true, kv: true, kv_ok: true, storage: true, providers: true, ephemeral: true, mock_fallback_active: true });
const circuitState = z.enum(["closed", "open", "half_open"]);
export const ModelConfigOut = z.object({
  alias: z.string(), provider: z.string(), model_id: z.string(), context_window: z.number(), max_output_tokens: z.number(),
  capabilities: z.object({ text: z.boolean(), vision: z.boolean(), audio: z.boolean(), tools: z.boolean(), streaming: z.boolean(), json_mode: z.boolean() }),
  enabled: z.boolean(), input_cost_per_1k: z.number(), output_cost_per_1k: z.number(), fallbacks: z.array(z.string()),
  tags: z.array(z.string()), description: nstr, provider_configured: z.boolean(), circuit_state: circuitState,
});
export const RouteAlias = z.object({ alias: z.string(), targets: z.array(z.string()), strategy: z.enum(["priority", "cheapest", "weighted", "canary", "latency", "round_robin"]), description: nstr });
export const ProviderStatus = z.object({
  name: z.string(), configured: z.boolean(), enabled: z.boolean(), base_url: nstr,
  circuit: z.object({ state: circuitState, failures: z.number(), open_until: z.number().nullable() }),
});
export const Tenant = z.object({
  id: z.string(), name: z.string(), status: z.enum(["active", "suspended"]),
  settings: z.object({ allow_external_providers: z.boolean(), data_region: nstr }), created_at: z.string(),
});
export const Application = z.object({ id: z.string(), tenant_id: z.string(), name: z.string(), allowed_models: z.array(z.string()), status: z.string(), locked_models: z.boolean(), created_at: z.string() });
export const ModelPolicy = z.object({
  id: z.string(), tenant_id: z.string(), application_id: nstr, model_alias: z.string(), allowed: z.boolean(),
  max_tokens: z.number().nullable(), daily_token_budget: z.number().nullable(), daily_cost_budget_usd: z.number().nullable(), rpm_limit: z.number().nullable(), locked: z.boolean(),
});
export const EffectivePolicy = z.object({
  allowed: z.boolean(), max_tokens: z.number().nullable(), daily_token_budget: z.number().nullable(),
  daily_cost_budget_usd: z.number().nullable(), rpm_limit: z.number(), reasons: z.array(z.string()),
});
export const GuardrailPolicy = z.object({
  tenant_id: z.string(), pii_mode: z.enum(["off", "redact", "redact_restore", "block"]), pii_types: z.array(z.string()),
  blocked_terms: z.array(z.string()), injection_detection: z.boolean(), max_input_chars: z.number(), output_pii_redaction: z.boolean(),
  min_pii_mode: z.enum(["off", "redact", "redact_restore", "block"]),
});
export const GuardrailTestResult = z.object({
  redacted_text: z.string(),
  findings: z.array(z.object({ type: z.string(), start: z.number(), end: z.number(), placeholder: z.string() })),
  verdict: z.object({ action: z.enum(["allow", "flag", "block"]), reasons: z.array(z.string()) }),
});
export const GatewayMeta = z.object({
  request_id: z.string(), alias: z.string(), provider: z.string(), provider_model: z.string(), cost_usd: z.number(),
  cache_hit: z.boolean(), fallback_used: z.boolean(), attempts: z.number(), latency_ms: z.number(),
  pii_redactions: z.record(z.number()), guardrail_flags: z.array(z.string()),
});
const Usage = z.object({ prompt_tokens: z.number(), completion_tokens: z.number(), total_tokens: z.number() });
export const ChatCompletionResponse = z.object({
  id: z.string(), object: z.literal("chat.completion"), created: z.number(), model: z.string(),
  choices: z.array(z.object({ index: z.number(), message: z.object({ role: z.string(), content: z.string().nullable() }).passthrough(), finish_reason: z.string().nullable() })),
  usage: Usage, gateway: GatewayMeta,
});
export const ModelList = z.object({
  object: z.literal("list"),
  data: z.array(z.object({ id: z.string(), object: z.literal("model"), owned_by: z.string(), gateway: z.object({ capabilities: z.record(z.boolean()), context_window: z.number(), kind: z.enum(["model", "route"]) }) })),
});
export const ErrorEnvelope = z.object({ error: z.object({ message: z.string(), type: z.string(), code: z.string(), param: nstr, request_id: nstr }) });

// ---- F6 evals ----
const nnum = z.number().nullable();
export const EvalDataset = z.object({ id: z.string(), tenant_id: z.string(), name: z.string(), description: nstr, version: z.number(), item_count: z.number(), created_at: z.string(), updated_at: z.string() });
export const EvalDef = z.object({ id: z.string(), tenant_id: z.string(), name: z.string(), description: nstr, dataset_id: z.string(), targets: z.array(z.object({ model: z.string() }).passthrough()), scorers: z.array(z.object({ type: z.string() }).passthrough()), created_by: nstr, created_at: z.string(), updated_at: z.string() });
export const EvalTargetAgg = z.object({
  target_idx: z.number(), label: z.string(), model: z.string(), n: z.number(), passed: z.number(), pass_rate: z.number(), mean_score: z.number(),
  scorers: z.record(z.object({ mean_score: z.number(), pass_rate: z.number() })), latency_p50_ms: z.number(), latency_p95_ms: z.number(),
  total_cost_usd: z.number(), input_tokens: z.number(), output_tokens: z.number(), error_rate: z.number(), fallback_rate: z.number(), flags: z.record(z.number()),
});
export const EvalRun = z.object({
  id: z.string(), tenant_id: z.string(), eval_id: nstr, name: nstr, status: z.enum(["pending", "running", "completed", "failed"]), dataset_id: nstr, dataset_version: nnum,
  item_count: z.number(), total_units: z.number(), done_units: z.number(), aggregates: z.object({ targets: z.array(EvalTargetAgg).optional() }),
  created_at: z.string(), progress: z.object({ done_units: z.number(), total_units: z.number(), pct: z.number() }),
});
export const EvalResult = z.object({
  run_id: z.string(), item_id: z.string(), target_idx: z.number(), target_label: z.string(), status: z.enum(["ok", "error"]), output: nstr, error_code: nstr,
  scores: z.array(z.object({ name: z.string(), type: z.string(), score: z.number(), passed: z.boolean() }).passthrough()), passed: z.boolean(), score: z.number(),
  latency_ms: z.number(), cost_usd: z.number(), request_id: nstr,
}).passthrough();
const OnlineStats = z.object({ count: z.number(), mean_score: z.number(), error_rate: z.number(), slow_rate: z.number(), fallback_rate: z.number() }).passthrough();
const FeedbackSummary = z.object({ count: z.number(), thumbs_up_rate: nnum, avg_score: nnum, top_labels: z.array(z.object({ label: z.string(), count: z.number() })) }).passthrough();
export const EvalOverview = z.object({
  counts: z.object({ datasets: z.number(), evals: z.number(), runs: z.number(), completed_runs: z.number(), feedback: z.number(), online_scored: z.number() }).passthrough(),
  pass_rate_trend: z.array(z.object({ eval_id: z.string(), name: z.string(), points: z.array(z.object({ run_id: z.string(), created_at: z.string(), pass_rate: z.number() })) })),
  recent_runs: z.array(EvalRun), online_trend: z.array(OnlineStats.extend({ day: z.string() })), feedback: FeedbackSummary,
  regressions: z.array(z.object({ eval_id: z.string(), eval_name: z.string(), target: z.string(), pass_rate: z.number(), baseline_pass_rate: z.number() }).passthrough()),
}).passthrough();
export const EvalOnlineSummary = z.object({
  totals: OnlineStats, groups: z.array(OnlineStats.extend({ key: z.string() })), trend: z.array(OnlineStats.extend({ day: z.string() })),
  top_failing_categories: z.array(z.object({ category: z.string(), count: z.number() })),
  worst_requests: z.array(z.object({ request_id: z.string(), score: z.number(), categories: z.array(z.string()), log_url: z.string() }).passthrough()), feedback: FeedbackSummary,
}).passthrough();
export const EvalLogDetail = z.object({ log: z.object({ request_id: z.string() }).passthrough(), feedback: z.object({ rating: z.number().nullable(), labels: z.array(z.string()) }).passthrough().nullable(), eval_scores: z.object({ score: z.number(), categories: z.array(z.string()) }).passthrough().nullable(), sample: z.unknown().nullable() });
export const EvalCapturePolicy = z.object({ enabled: z.boolean(), sample_rate: z.number(), max_chars: z.number(), retention_days: z.number() });
export const EvalGateResult = z.object({ passed: z.boolean(), violations: z.array(z.object({ target: z.string(), metric: z.string(), message: z.string() }).passthrough()) }).passthrough();
