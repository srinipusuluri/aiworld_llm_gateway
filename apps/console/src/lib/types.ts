// TypeScript mirror of gateway contracts C8 (admin) and C2 (chat). Keep in sync with docs/PLAN.md.

export interface Page<T> {
  items: T[];
  next_cursor: string | null;
}

export type ApiKeyStatus = "active" | "revoked" | "expired";

export interface ApiKeyOut {
  id: string;
  name: string;
  tenant_id: string;
  application_id: string | null;
  key_prefix: string;
  roles: string[];
  status: ApiKeyStatus;
  created_at: string;
  expires_at: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
}

export interface ApiKeyCreate {
  name: string;
  application_id: string;
  tenant_id?: string | null;
  roles?: string[];
  expires_in_days?: number | null;
}

export interface ApiKeyCreated {
  key: ApiKeyOut;
  secret: string;
}

export interface RequestLog {
  request_id: string;
  /** Caller-supplied X-Request-ID (not unique). */
  client_request_id: string | null;
  created_at: string;
  tenant_id: string;
  application_id: string | null;
  api_key_id: string | null;
  user_id: string | null;
  model_alias: string;
  provider: string | null;
  provider_model: string | null;
  status: "success" | "error" | "blocked";
  http_status: number;
  error_code: string | null;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  latency_ms: number;
  cache_hit: boolean;
  fallback_used: boolean;
  stream: boolean;
}

export interface AttemptLog {
  provider: string;
  model_id: string;
  alias: string;
  status: string;
  error_code: string | null;
  latency_ms: number;
}

export interface SpanLog {
  name: string;
  start_ms: number;
  duration_ms: number;
  attrs: Record<string, unknown>;
}

export interface RequestLogDetail extends RequestLog {
  attempts: AttemptLog[];
  spans: SpanLog[];
  pii_counts: Record<string, number>;
  guardrail_flags: string[];
  prompt_preview: string | null;
  response_preview: string | null;
}

export type UsageGroupBy = "day" | "model" | "application" | "provider" | "api_key";

export interface UsageSummary {
  from: string;
  to: string;
  group_by: UsageGroupBy;
  totals: {
    requests: number;
    errors: number;
    blocked: number;
    input_tokens: number;
    output_tokens: number;
    cost_usd: number;
    cache_hits: number;
    avg_latency_ms: number;
    p95_latency_ms: number;
  };
  series: Array<{
    key: string;
    requests: number;
    input_tokens: number;
    output_tokens: number;
    cost_usd: number;
    errors: number;
    avg_latency_ms: number;
  }>;
}

export interface AuditEvent {
  id: string;
  ts: string;
  actor: string;
  tenant_id: string | null;
  action: string;
  resource: string;
  decision: "allow" | "deny";
  reason: string;
  request_id: string | null;
}

export interface PromptTemplate {
  id: string;
  tenant_id: string;
  name: string;
  version: number;
  template: string;
  variables: string[];
  created_at: string;
}

export interface ModelCapabilities {
  text: boolean;
  vision: boolean;
  audio: boolean;
  tools: boolean;
  streaming: boolean;
  json_mode: boolean;
}

export interface ModelConfig {
  alias: string;
  provider: string;
  model_id: string;
  context_window: number;
  max_output_tokens: number;
  capabilities: ModelCapabilities;
  enabled: boolean;
  input_cost_per_1k: number;
  output_cost_per_1k: number;
  fallbacks: string[];
  tags: string[];
  description: string | null;
}

export type CircuitState = "closed" | "open" | "half_open";

export interface ModelConfigOut extends ModelConfig {
  provider_configured: boolean;
  circuit_state: CircuitState;
}

export interface ErrorBody {
  message: string;
  type: string;
  code: string;
  param: string | null;
  request_id: string | null;
}

export interface ErrorEnvelope {
  error: ErrorBody;
}

/** Anonymous callers get only `status`; authenticated admins get the detail fields too. */
export interface ReadyStatus {
  status: "ok" | "degraded" | "not_ready";
  db?: "ok" | "error";
  kv?: "memory" | "upstash";
  kv_ok?: boolean;
  storage?: "sqlite-ephemeral" | "sqlite" | "postgres";
  providers?: Record<string, boolean>;
  ephemeral?: boolean;
  mock_fallback_active?: boolean;
}

export type IdentityRole = "platform_admin" | "tenant_admin" | "developer" | "app" | "viewer";

export interface Identity {
  subject: string;
  user_id: string | null;
  tenant_id: string;
  application_id: string | null;
  api_key_id: string | null;
  roles: string[]; // frozenset on the Python side, serialized as an array
  auth_method: "api_key" | "jwt" | "oidc";
  acting_tenant_id: string | null;
}

export interface TokenRequest {
  username: string; // max 256 chars
  password: string; // max 1024 chars
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  identity: Identity;
}

// ---- C2 chat types ----
export interface ToolFunction {
  name: string;
  description?: string | null;
  parameters: Record<string, unknown>;
}
export interface ToolDef {
  type: "function";
  function: ToolFunction;
}
export interface ToolCall {
  id: string;
  type: "function";
  function: Record<string, string>; // {name, arguments (JSON string)}
}
export interface ContentPart {
  type: "text" | "image_url" | "input_audio";
  text?: string | null;
  image_url?: Record<string, unknown> | null;
  [k: string]: unknown;
}
/** "developer" is accepted by the gateway and normalized to "system". */
export type ChatRole = "system" | "developer" | "user" | "assistant" | "tool";
export type PiiMode = "off" | "redact" | "redact_restore" | "block";
export type FinishReason = "stop" | "length" | "tool_calls" | "content_filter";

export interface ChatMessage {
  role: ChatRole;
  content: string | ContentPart[] | null;
  name?: string | null;
  tool_calls?: ToolCall[] | null;
  tool_call_id?: string | null;
}
export interface GatewayOptions {
  cache?: boolean;
  fallback?: boolean;
  pii_mode?: PiiMode | null;
  prompt_template?: string;
  variables?: Record<string, string>;
  tags?: Record<string, string>;
}
export interface ChatCompletionRequest {
  model: string;
  messages: ChatMessage[];
  temperature?: number;
  top_p?: number;
  max_tokens?: number;
  max_completion_tokens?: number;
  stream?: boolean;
  stream_options?: Record<string, unknown>;
  tools?: ToolDef[];
  tool_choice?: string | Record<string, unknown>;
  response_format?: Record<string, unknown>;
  stop?: string | string[];
  user?: string;
  metadata?: Record<string, unknown>;
  gateway?: GatewayOptions;
}
export interface Usage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}
export interface GatewayMeta {
  request_id: string;
  alias: string;
  provider: string;
  provider_model: string;
  cost_usd: number;
  cache_hit: boolean;
  fallback_used: boolean;
  attempts: number;
  latency_ms: number;
  pii_redactions: Record<string, number>;
  guardrail_flags: string[];
}
export interface ChatCompletionResponse {
  id: string;
  object: "chat.completion";
  created: number;
  model: string;
  choices: Choice[];
  usage: Usage;
  gateway: GatewayMeta;
}

export interface Choice {
  index: number;
  message: ChatMessage;
  finish_reason: FinishReason | null;
}

export interface ToolCallDeltaFunction {
  name?: string | null;
  arguments?: string | null;
}
export interface ToolCallDelta {
  index: number;
  id?: string | null;
  type?: "function" | null;
  function: ToolCallDeltaFunction;
}
export interface ChoiceDelta {
  role?: "assistant" | null;
  content?: string | null;
  tool_calls?: ToolCallDelta[] | null;
}
export interface ChunkChoice {
  index: number;
  delta: ChoiceDelta;
  finish_reason: FinishReason | null;
}
/** SSE chunk. The final chunk carries `usage` and `gateway` (then `data: [DONE]`). */
export interface ChatCompletionChunk {
  id: string;
  object: "chat.completion.chunk";
  created: number;
  model: string;
  choices: ChunkChoice[];
  usage?: Usage | null;
  gateway?: GatewayMeta | null;
}

export interface SimpleUsage {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
}
export interface SimpleChatResponse {
  id: string;
  model: string;
  provider: string;
  content: string | null;
  tool_calls: ToolCall[] | null;
  usage: SimpleUsage;
  finish_reason: string;
  cost_usd: number;
  request_id: string;
}

// ---- C5/C8 admin shapes ----
export interface TenantSettings {
  allow_external_providers: boolean;
  data_region: string | null;
}
export interface Tenant {
  id: string;
  name: string;
  status: "active" | "suspended";
  settings: TenantSettings;
  created_at: string;
}
export interface Application {
  id: string;
  tenant_id: string;
  name: string;
  allowed_models: string[];
  status: string;
  /** When true, only platform_admin may change allowed_models. */
  locked_models: boolean;
  created_at: string;
}
export interface RouteAlias {
  alias: string;
  targets: string[];
  strategy: "priority" | "cheapest" | "weighted" | "canary" | "latency" | "round_robin";
  description: string | null;
}
export interface ProviderCircuit {
  state: CircuitState;
  failures: number;
  /** epoch seconds (Python float) or null */
  open_until: number | null;
}
export interface ProviderStatus {
  name: string;
  configured: boolean;
  enabled: boolean;
  base_url: string | null;
  circuit: ProviderCircuit;
}
export interface ModelPolicy {
  id: string;
  tenant_id: string;
  application_id: string | null;
  model_alias: string;
  allowed: boolean;
  max_tokens: number | null;
  daily_token_budget: number | null;
  daily_cost_budget_usd: number | null;
  rpm_limit: number | null;
  /** Platform-imposed: tenant admins may not modify or delete it (create/update `locked` is platform_admin only). */
  locked: boolean;
}
export interface EffectivePolicy {
  allowed: boolean;
  max_tokens: number | null;
  daily_token_budget: number | null;
  daily_cost_budget_usd: number | null;
  rpm_limit: number;
  reasons: string[];
}
export interface GuardrailPolicy {
  tenant_id: string;
  pii_mode: PiiMode;
  pii_types: string[];
  blocked_terms: string[];
  injection_detection: boolean;
  max_input_chars: number;
  output_pii_redaction: boolean;
  /** Platform-set floor ('off' = none); the effective pii_mode is never looser. */
  min_pii_mode: PiiMode;
}
export interface PiiFinding {
  type: string;
  start: number;
  end: number;
  placeholder: string;
}
export interface GuardrailVerdict {
  action: "allow" | "flag" | "block";
  reasons: string[];
}
export interface GuardrailTestRequest {
  text: string;
  tenant_id?: string | null;
}
export interface GuardrailTestResult {
  redacted_text: string;
  findings: PiiFinding[];
  verdict: GuardrailVerdict;
}

export interface ModelListEntryMeta {
  capabilities: Record<string, boolean>;
  context_window: number;
  kind: "model" | "route";
}
export interface ModelListEntry {
  id: string; // alias
  object: "model";
  owned_by: string;
  gateway: ModelListEntryMeta;
}
export interface ModelList {
  object: "list";
  data: ModelListEntry[];
}

/** Console-only (BFF) shape, not a gateway contract. */
export interface SessionInfo {
  authenticated: boolean;
  demo: boolean;
}

// ---- F6 evals (mirrors gateway/evals/models.py + routers/evals.py) ----
export interface EvalDatasetItem { id: string | null; input: string | { prompt?: string; messages?: unknown[]; variables?: Record<string, string> }; expected?: unknown; tags: string[]; metadata: Record<string, unknown> }
export interface EvalDataset { id: string; tenant_id: string; name: string; description: string | null; version: number; item_count: number; created_at: string; updated_at: string }
export interface EvalDatasetFull extends EvalDataset { items: EvalDatasetItem[] }
export interface EvalTarget { label?: string | null; model: string; prompt_template?: string | null; params: Record<string, unknown>; gateway: Record<string, unknown> }
export interface EvalScorerConfig { type: string; name?: string | null; [k: string]: unknown }
export interface EvalDef { id: string; tenant_id: string; name: string; description: string | null; dataset_id: string; targets: EvalTarget[]; scorers: EvalScorerConfig[]; created_by: string | null; created_at: string; updated_at: string }
export interface EvalTargetAgg {
  target_idx: number; label: string; model: string; n: number; passed: number; pass_rate: number; mean_score: number;
  scorers: Record<string, { mean_score: number; pass_rate: number }>;
  latency_p50_ms: number; latency_p95_ms: number; total_cost_usd: number; input_tokens: number; output_tokens: number;
  error_rate: number; fallback_rate: number; flags: Record<string, number>;
}
export type EvalRunStatus = "pending" | "running" | "completed" | "failed";
export interface EvalRun {
  id: string; tenant_id: string; eval_id: string | null; name: string | null; status: EvalRunStatus; dataset_id: string | null; dataset_version: number | null;
  targets: EvalTarget[]; scorers: EvalScorerConfig[]; concurrency: number; item_count: number; total_units: number; done_units: number;
  aggregates: { targets?: EvalTargetAgg[] }; created_by: string | null; created_at: string; started_at: string | null; finished_at: string | null;
  progress: { done_units: number; total_units: number; pct: number };
  slice?: { processed: number; status?: string; throttled?: boolean; elapsed_s?: number; remaining_units?: number };
}
export interface EvalScorerResult { name: string; type: string; score: number; passed: boolean; details: Record<string, unknown> }
export interface EvalResult {
  run_id: string; item_id: string; target_idx: number; target_label: string; status: "ok" | "error"; output: string | null; error_code: string | null;
  scores: EvalScorerResult[]; passed: boolean; score: number; latency_ms: number; input_tokens: number; output_tokens: number; cost_usd: number;
  provider: string | null; fallback_used: boolean; flags: string[]; request_id: string | null; created_at: string;
}
export interface EvalCompare {
  run_id: string; a: EvalTargetAgg; b: EvalTargetAgg; n_paired: number; a_wins: number; b_wins: number; ties: number;
  mean_diff: { mean: number; low: number; high: number }; significant: boolean; note: string;
  items: Array<{ item_id: string; winner: "a" | "b" | "tie"; a_score: number; b_score: number; a_passed: boolean; b_passed: boolean; a_output: string | null; b_output: string | null; a_request_id: string | null; b_request_id: string | null }>;
}
export interface EvalGateResult {
  passed: boolean; run_id: string; baseline_run_id: string; thresholds: Record<string, number>;
  violations: Array<{ target: string; metric: string; baseline: number; candidate: number; threshold: number; message: string }>;
}
export interface OnlineStats { count: number; mean_score: number; error_rate: number; blocked_rate: number; slow_rate: number; fallback_rate: number; cache_hit_rate: number; avg_latency_ms: number; total_cost_usd: number }
export interface FeedbackSummary { count: number; thumbs_up_rate: number | null; thumbs_down_rate: number | null; avg_score: number | null; avg_value: number | null; top_labels: Array<{ label: string; count: number }> }
export interface EvalOnlineSummary {
  from: string; to: string; group_by: string; totals: OnlineStats; groups: Array<{ key: string } & OnlineStats>; trend: Array<{ day: string } & OnlineStats>;
  top_failing_categories: Array<{ category: string; count: number }>;
  worst_requests: Array<{ request_id: string; score: number; categories: string[]; model_alias: string; created_at: string; log_url: string }>;
  feedback: FeedbackSummary;
}
export interface EvalRegression { eval_id: string; eval_name: string; target: string; run_id: string; baseline_run_id: string; pass_rate: number; baseline_pass_rate: number; mean_score: number; baseline_mean_score: number }
export interface EvalOverview {
  counts: { datasets: number; evals: number; runs: number; completed_runs: number; feedback: number; online_scored: number; samples: number };
  pass_rate_trend: Array<{ eval_id: string; name: string; points: Array<{ run_id: string; created_at: string; pass_rate: number }> }>;
  recent_runs: EvalRun[]; online_trend: Array<{ day: string } & OnlineStats>; online_totals: OnlineStats;
  top_failing_categories: Array<{ category: string; count: number }>; feedback: FeedbackSummary; regressions: EvalRegression[];
}
export interface EvalFeedback { id: string; request_id: string; application_id: string | null; api_key_id: string | null; rating: number | null; score: number | null; value: number; labels: string[]; comment: string | null; created_at: string }
export interface EvalOnlineScore { request_id: string; score: number; categories: string[]; checks: Record<string, number>; scored_at: string; status: string }
export interface EvalLogDetail { log: RequestLogDetail; feedback: EvalFeedback | null; eval_scores: EvalOnlineScore | null; sample: { id: string; judge_score: number | null; prompt_preview: string; response_preview: string } | null }
export interface EvalCapturePolicy { enabled: boolean; sample_rate: number; max_chars: number; retention_days: number }
