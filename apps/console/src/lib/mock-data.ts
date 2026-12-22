// Realistic fake data for DEMO MODE (GATEWAY_URL unset). Deterministic (seeded PRNG).
import type {
  ApiKeyOut, AuditEvent, ModelConfigOut, PromptTemplate, ReadyStatus, RequestLogDetail,
} from "./types";
import type {
  Application, GuardrailPolicy, ModelPolicy, ProviderStatus, RouteAlias, Tenant,
} from "./types";

let seed = 20260101;
function rnd(): number {
  seed = (seed * 1664525 + 1013904223) % 4294967296;
  return seed / 4294967296;
}
const pick = <T,>(a: T[]): T => a[Math.floor(rnd() * a.length)];
const iso = (d: Date) => d.toISOString();
const NOW = Date.now();
const ago = (ms: number) => iso(new Date(NOW - ms));
const MIN = 60_000, HOUR = 3_600_000, DAY = 86_400_000;

export const ready: ReadyStatus = {
  status: "ok", mock_fallback_active: true, db: "ok", kv: "memory", kv_ok: true, ephemeral: true, storage: "sqlite-ephemeral",
  providers: { mock: true, openai: false, anthropic: false, gemini: false, groq: false, ollama: false },
};

export const tenants: Tenant[] = [
  { id: "acme", name: "Company A", status: "active", settings: { allow_external_providers: true, data_region: "us" }, created_at: ago(90 * DAY) },
  { id: "globex", name: "Globex Corp", status: "active", settings: { allow_external_providers: false, data_region: "eu" }, created_at: ago(60 * DAY) },
];

export const applications: Application[] = [
  { id: "salesforce-crm", tenant_id: "acme", name: "Salesforce CRM assistant", allowed_models: ["fast", "economical", "sonnet", "mock-echo", "demo-fallback"], status: "active", locked_models: true, created_at: ago(80 * DAY) },
  { id: "acme-docs", tenant_id: "acme", name: "Docs summarizer", allowed_models: ["*"], status: "active", locked_models: false, created_at: ago(40 * DAY) },
  { id: "support-bot", tenant_id: "globex", name: "Support bot", allowed_models: ["private", "llama-local", "mock-echo"], status: "active", locked_models: false, created_at: ago(50 * DAY) },
];

export const keys: ApiKeyOut[] = [
  { id: "key_01", name: "salesforce prod", tenant_id: "acme", application_id: "salesforce-crm", key_prefix: "sk-gw-Ab3xQ9", roles: ["app"], status: "active", created_at: ago(70 * DAY), expires_at: null, revoked_at: null, last_used_at: ago(2 * MIN) },
  { id: "key_02", name: "docs staging", tenant_id: "acme", application_id: "acme-docs", key_prefix: "sk-gw-Zk81Lm", roles: ["app", "developer"], status: "active", created_at: ago(20 * DAY), expires_at: iso(new Date(NOW + 70 * DAY)), revoked_at: null, last_used_at: ago(5 * HOUR) },
  { id: "key_03", name: "old pilot", tenant_id: "acme", application_id: "salesforce-crm", key_prefix: "sk-gw-Qq77Pw", roles: ["app"], status: "revoked", created_at: ago(120 * DAY), expires_at: null, revoked_at: ago(30 * DAY), last_used_at: ago(31 * DAY) },
  { id: "key_04", name: "support bot", tenant_id: "globex", application_id: "support-bot", key_prefix: "sk-gw-Hn20Vd", roles: ["app"], status: "active", created_at: ago(45 * DAY), expires_at: null, revoked_at: null, last_used_at: ago(12 * MIN) },
  { id: "key_05", name: "contractor trial", tenant_id: "globex", application_id: "support-bot", key_prefix: "sk-gw-Tt55Ke", roles: ["app"], status: "expired", created_at: ago(100 * DAY), expires_at: ago(10 * DAY), revoked_at: null, last_used_at: ago(11 * DAY) },
];

const caps = (o: Partial<ModelConfigOut["capabilities"]> = {}) => ({ text: true, vision: false, audio: false, tools: true, streaming: true, json_mode: true, ...o });
const M = (alias: string, provider: string, model_id: string, cw: number, ic: number, oc: number, extra: Partial<ModelConfigOut> = {}): ModelConfigOut => ({
  alias, provider, model_id, context_window: cw, max_output_tokens: 4096, capabilities: caps(), enabled: true,
  input_cost_per_1k: ic, output_cost_per_1k: oc, fallbacks: [], tags: ["external"], description: null,
  provider_configured: provider === "mock", circuit_state: "closed", ...extra,
});
export const models: ModelConfigOut[] = [
  M("gpt-4o", "openai", "gpt-4o", 128000, 0.0025, 0.01, { capabilities: caps({ vision: true }), fallbacks: ["gpt-4o-mini"], description: "OpenAI flagship multimodal" }),
  M("gpt-4o-mini", "openai", "gpt-4o-mini", 128000, 0.00015, 0.0006, { capabilities: caps({ vision: true }) }),
  M("sonnet", "anthropic", "claude-sonnet", 200000, 0.003, 0.015, { capabilities: caps({ vision: true }), fallbacks: ["gpt-4o"], description: "Anthropic balanced model" }),
  M("haiku", "anthropic", "claude-haiku", 200000, 0.0008, 0.004),
  M("gemini-flash", "gemini", "gemini-flash", 1000000, 0.0001, 0.0004, { capabilities: caps({ vision: true, audio: true }) }),
  M("mistral-small", "mistral", "mistral-small-latest", 32000, 0.0002, 0.0006),
  M("llama-70b", "groq", "llama-3.3-70b", 128000, 0.00059, 0.00079),
  M("llama-local", "ollama", "llama3.1", 8000, 0, 0, { tags: ["private"], description: "Self-hosted, never leaves the network" }),
  M("mock-echo", "mock", "mock-echo", 8000, 0.0001, 0.0002, { description: "Echo provider for demos" }),
  M("mock-fail", "mock", "mock-fail", 8000, 0.0001, 0.0002, { circuit_state: "open", description: "Always fails (fallback demo)" }),
];
export const routes: RouteAlias[] = [
  { alias: "fast", targets: ["gpt-4o-mini", "haiku", "gemini-flash"], strategy: "priority", description: "Low latency general use" },
  { alias: "reasoning", targets: ["sonnet", "gpt-4o"], strategy: "priority", description: "Complex reasoning" },
  { alias: "economical", targets: ["gemini-flash", "gpt-4o-mini", "llama-70b"], strategy: "cheapest", description: "Lowest cost wins" },
  { alias: "premium", targets: ["sonnet", "gpt-4o"], strategy: "priority", description: null },
  { alias: "private", targets: ["llama-local"], strategy: "priority", description: "Private models only" },
  { alias: "multimodal", targets: ["gpt-4o", "gemini-flash"], strategy: "priority", description: "Vision and audio" },
  { alias: "demo-fallback", targets: ["mock-fail", "mock-echo"], strategy: "priority", description: "Shows fallback: first fails, second answers" },
];
export const providers: ProviderStatus[] = [
  { name: "mock", configured: true, enabled: true, base_url: null, circuit: { state: "closed", failures: 0, open_until: null } },
  { name: "openai", configured: false, enabled: true, base_url: "https://api.openai.com/v1", circuit: { state: "closed", failures: 0, open_until: null } },
  { name: "anthropic", configured: false, enabled: true, base_url: "https://api.anthropic.com", circuit: { state: "closed", failures: 0, open_until: null } },
  { name: "gemini", configured: false, enabled: true, base_url: null, circuit: { state: "half_open", failures: 5, open_until: null } },
  { name: "groq", configured: false, enabled: true, base_url: "https://api.groq.com/openai/v1", circuit: { state: "closed", failures: 0, open_until: null } },
  { name: "ollama", configured: false, enabled: true, base_url: "http://localhost:11434/v1", circuit: { state: "open", failures: 7, open_until: (NOW + 20_000) / 1000 } },
];

export const policies: ModelPolicy[] = [
  { id: "pol_1", tenant_id: "acme", application_id: null, model_alias: "*", allowed: true, max_tokens: 4096, daily_token_budget: 2_000_000, daily_cost_budget_usd: 50, rpm_limit: 600, locked: false },
  { id: "pol_2", tenant_id: "acme", application_id: "salesforce-crm", model_alias: "*", allowed: true, max_tokens: 2048, daily_token_budget: 200_000, daily_cost_budget_usd: 10, rpm_limit: 120, locked: true },
  { id: "pol_3", tenant_id: "acme", application_id: "salesforce-crm", model_alias: "premium", allowed: false, max_tokens: null, daily_token_budget: null, daily_cost_budget_usd: null, rpm_limit: null, locked: true },
  { id: "pol_4", tenant_id: "globex", application_id: null, model_alias: "*", allowed: true, max_tokens: 4096, daily_token_budget: 500_000, daily_cost_budget_usd: 20, rpm_limit: 300, locked: false },
];
export const guardrails: Record<string, GuardrailPolicy> = {
  acme: { tenant_id: "acme", pii_mode: "redact", pii_types: [], blocked_terms: ["project-nightfall"], injection_detection: true, max_input_chars: 100000, output_pii_redaction: true, min_pii_mode: "off" },
  globex: { tenant_id: "globex", pii_mode: "block", pii_types: ["SSN", "CREDIT_CARD", "IBAN"], blocked_terms: [], injection_detection: true, max_input_chars: 50000, output_pii_redaction: true, min_pii_mode: "redact" },
};
export const templates: PromptTemplate[] = [
  { id: "tpl_1", tenant_id: "acme", name: "summarize", version: 2, template: "Summarize the following for {{audience}}:\n{{text}}", variables: ["audience", "text"], created_at: ago(14 * DAY) },
];

// ---- logs ----
const aliases = ["fast", "fast", "fast", "economical", "sonnet", "reasoning", "demo-fallback", "mock-echo", "gpt-4o"];
const resolved: Record<string, [string, string]> = {
  fast: ["openai", "gpt-4o-mini"], economical: ["gemini", "gemini-flash"], sonnet: ["anthropic", "claude-sonnet"],
  reasoning: ["anthropic", "claude-sonnet"], "demo-fallback": ["mock", "mock-echo"], "mock-echo": ["mock", "mock-echo"], "gpt-4o": ["openai", "gpt-4o"],
};
const price: Record<string, [number, number]> = { "gpt-4o-mini": [0.00015, 0.0006], "gemini-flash": [0.0001, 0.0004], "claude-sonnet": [0.003, 0.015], "mock-echo": [0.0001, 0.0002], "gpt-4o": [0.0025, 0.01] };
const hex = (n: number) => Array.from({ length: n }, () => Math.floor(rnd() * 16).toString(16)).join("");

export const logs: RequestLogDetail[] = Array.from({ length: 160 }, (_, i) => {
  const alias = pick(aliases);
  const [provider, pm] = resolved[alias];
  const tenant = rnd() < 0.72 ? "acme" : "globex";
  const app = tenant === "acme" ? (rnd() < 0.7 ? "salesforce-crm" : "acme-docs") : "support-bot";
  const apiKey = app === "salesforce-crm" ? "key_01" : app === "acme-docs" ? "key_02" : "key_04";
  const r = rnd();
  const status: RequestLogDetail["status"] = r < 0.07 ? "error" : r < 0.11 ? "blocked" : "success";
  const inTok = status === "blocked" ? 0 : 80 + Math.floor(rnd() * 1800);
  const outTok = status === "success" ? 40 + Math.floor(rnd() * 900) : 0;
  const [pi, po] = price[pm] ?? [0.0001, 0.0002];
  const cost = +(((inTok * pi) + (outTok * po)) / 1000).toFixed(6);
  const fallback = alias === "demo-fallback" || (status === "success" && rnd() < 0.05);
  const latency = Math.round(status === "blocked" ? 18 + rnd() * 20 : 250 + rnd() * 1600 + (fallback ? 400 : 0));
  const pii: Record<string, number> = rnd() < 0.3 ? { EMAIL: 1 + Math.floor(rnd() * 2), ...(rnd() < 0.4 ? { PHONE: 1 } : {}) } : {};
  const created = NOW - (i * (14 * DAY / 160)) - Math.floor(rnd() * 3 * MIN);
  const attempts = fallback
    ? [{ provider: "mock", model_id: "mock-fail", alias: "mock-fail", status: "error", error_code: "provider_error", latency_ms: 40 }, { provider, model_id: pm, alias: "mock-echo", status: "success", latency_ms: latency - 40, error_code: null }]
    : [{ provider, model_id: pm, alias, status: status === "error" ? "error" : "success", error_code: status === "error" ? "upstream_timeout" : null, latency_ms: latency }];
  const rl = hex(12);
  return {
    request_id: `req_${rl}`, client_request_id: rnd() < 0.4 ? `client-${hex(8)}` : null, created_at: iso(new Date(created)), tenant_id: tenant, application_id: app, api_key_id: apiKey, user_id: rnd() < 0.5 ? `user_${Math.floor(rnd() * 90 + 10)}` : null,
    model_alias: alias, provider: status === "blocked" ? null : provider, provider_model: status === "blocked" ? null : pm, status,
    http_status: status === "success" ? 200 : status === "blocked" ? 400 : 504,
    error_code: status === "error" ? "upstream_timeout" : status === "blocked" ? "pii_blocked" : null,
    input_tokens: inTok, output_tokens: outTok, cost_usd: cost, latency_ms: latency, cache_hit: status === "success" && rnd() < 0.14, fallback_used: fallback, stream: rnd() < 0.4,
    attempts, pii_counts: pii, guardrail_flags: rnd() < 0.06 ? ["injection_suspected"] : [],
    spans: [
      { name: "authn", start_ms: 0, duration_ms: 2, attrs: { method: "api_key" } },
      { name: "authz", start_ms: 2, duration_ms: 1, attrs: { permission: "chat:invoke" } },
      { name: "rate_limit", start_ms: 3, duration_ms: 1, attrs: {} },
      { name: "policy", start_ms: 4, duration_ms: 3, attrs: { alias } },
      { name: "guardrails", start_ms: 7, duration_ms: 4, attrs: { pii: Object.values(pii).reduce((a, b) => a + b, 0) } },
      { name: "cache_lookup", start_ms: 11, duration_ms: 1, attrs: {} },
      ...attempts.map((a, k) => ({ name: `provider:${a.provider}`, start_ms: 12 + k * 45, duration_ms: a.latency_ms, attrs: { model: a.model_id, status: a.status } })),
      { name: "output_guardrails", start_ms: latency - 3, duration_ms: 3, attrs: {} },
    ].slice(0, status === "blocked" ? 5 : 99),
    prompt_preview: null, response_preview: null,
  };
}).sort((a, b) => b.created_at.localeCompare(a.created_at));

const actions: Array<[string, string, "allow" | "deny", string]> = [
  ["api_key.create", "api_key:key_02", "allow", "tenant_admin permitted"],
  ["api_key.revoke", "api_key:key_03", "allow", "tenant_admin permitted"],
  ["chat.invoke", "model:premium", "deny", "policy pol_3 denies alias premium"],
  ["tenant.impersonate", "tenant:acme", "allow", "platform_admin via X-Gateway-Tenant"],
  ["admin.models.write", "model:gpt-4o", "deny", "role developer lacks models:manage"],
  ["guardrails.update", "tenant:globex", "allow", "tenant_admin permitted"],
  ["policy.create", "policy:pol_2", "allow", "tenant_admin permitted"],
];
export const audit: AuditEvent[] = Array.from({ length: 60 }, (_, i) => {
  const [action, resource, decision, reason] = pick(actions);
  return { id: `aud_${hex(8)}`, ts: ago(i * 3.4 * HOUR + rnd() * HOUR), actor: pick(["admin", "alice@acme.test", "bob@globex.test", "svc:salesforce-crm"]), tenant_id: pick(["acme", "globex", "acme"]), action, resource, decision, reason, request_id: rnd() < 0.5 ? `req_${hex(12)}` : null };
});
