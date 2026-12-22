// In-process fake gateway used by the BFF in DEMO MODE. Mirrors C8/C2 shapes.
import * as D from "./mock-data";
import { mockEvals } from "./mock-evals";
import { mockOps } from "./mock-ops";
import type { ApiKeyOut, ChatCompletionRequest, ChatCompletionResponse, GatewayMeta, Identity, UsageSummary } from "./types";
import type { GuardrailPolicy, GuardrailTestResult, ModelPolicy, PiiFinding } from "./types";

const json = (data: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json", ...headers } });
const err = (status: number, code: string, message: string) =>
  json({ error: { message, type: status >= 500 ? "server_error" : "invalid_request_error", code, param: null, request_id: null } }, status);

const PII: Array<[string, RegExp]> = [
  ["EMAIL", /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g],
  ["SSN", /\b\d{3}-\d{2}-\d{4}\b/g],
  ["CREDIT_CARD", /\b(?:\d[ -]?){13,16}\b/g],
  ["PHONE", /(?:\+?\d{1,2}[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}\b/g],
  ["IP", /\b(?:\d{1,3}\.){3}\d{1,3}\b/g],
];
export function redact(text: string, types: string[] = []): { text: string; findings: PiiFinding[] } {
  const hits: Array<{ type: string; start: number; end: number }> = [];
  for (const [type, re] of PII) {
    if (types.length && !types.includes(type)) continue;
    for (const m of text.matchAll(re)) {
      const start = m.index ?? 0, end = start + m[0].length;
      if (!hits.some((h) => start < h.end && end > h.start)) hits.push({ type, start, end });
    }
  }
  hits.sort((a, b) => a.start - b.start);
  const counters: Record<string, number> = {};
  const findings: PiiFinding[] = hits.map((h) => {
    counters[h.type] = (counters[h.type] ?? 0) + 1;
    return { ...h, placeholder: `[${h.type}_${counters[h.type]}]` };
  });
  let out = "", cur = 0;
  for (const f of findings) { out += text.slice(cur, f.start) + f.placeholder; cur = f.end; }
  return { text: out + text.slice(cur), findings };
}

const adminIdentity: Identity = {
  subject: "admin", user_id: "admin", tenant_id: "platform", application_id: null, api_key_id: null,
  roles: ["platform_admin"], auth_method: "jwt", acting_tenant_id: null,
};

function page<T>(items: T[], q: URLSearchParams) {
  const limit = Math.min(Number(q.get("limit") ?? 50) || 50, 200);
  const start = Number(q.get("cursor") ?? 0) || 0;
  const slice = items.slice(start, start + limit);
  return { items: slice, next_cursor: start + limit < items.length ? String(start + limit) : null };
}

function usage(q: URLSearchParams): UsageSummary {
  const groupBy = (q.get("group_by") ?? "day") as UsageSummary["group_by"];
  const tenant = q.get("tenant_id");
  const app = q.get("application_id");
  const from = q.get("from") ? new Date(q.get("from")!) : new Date(Date.now() - 14 * 86400000);
  const to = q.get("to") ? new Date(q.get("to")!) : new Date();
  const rows = D.logs.filter((l) => {
    const t = new Date(l.created_at);
    return t >= from && t <= to && (!tenant || l.tenant_id === tenant) && (!app || l.application_id === app);
  });
  const keyOf = (l: (typeof rows)[number]) =>
    groupBy === "day" ? l.created_at.slice(0, 10) : groupBy === "model" ? l.model_alias : groupBy === "application" ? (l.application_id ?? "-") : groupBy === "provider" ? (l.provider ?? "-") : (l.api_key_id ?? "-");
  const groups = new Map<string, typeof rows>();
  for (const l of rows) groups.set(keyOf(l), [...(groups.get(keyOf(l)) ?? []), l]);
  const sum = (a: typeof rows, f: (l: (typeof rows)[number]) => number) => a.reduce((s, l) => s + f(l), 0);
  const series = [...groups.entries()].map(([key, a]) => ({
    key, requests: a.length, input_tokens: sum(a, (l) => l.input_tokens), output_tokens: sum(a, (l) => l.output_tokens),
    cost_usd: +sum(a, (l) => l.cost_usd).toFixed(6), errors: a.filter((l) => l.status === "error").length,
    avg_latency_ms: a.length ? Math.round(sum(a, (l) => l.latency_ms) / a.length) : 0,
  }));
  series.sort((a, b) => (groupBy === "day" ? a.key.localeCompare(b.key) : b.requests - a.requests));
  const lat = rows.map((l) => l.latency_ms).sort((a, b) => a - b);
  return {
    from: from.toISOString(), to: to.toISOString(), group_by: groupBy, series,
    totals: {
      requests: rows.length, errors: rows.filter((l) => l.status === "error").length, blocked: rows.filter((l) => l.status === "blocked").length,
      input_tokens: sum(rows, (l) => l.input_tokens), output_tokens: sum(rows, (l) => l.output_tokens),
      cost_usd: +sum(rows, (l) => l.cost_usd).toFixed(6), cache_hits: rows.filter((l) => l.cache_hit).length,
      avg_latency_ms: lat.length ? Math.round(lat.reduce((a, b) => a + b, 0) / lat.length) : 0,
      p95_latency_ms: lat.length ? lat[Math.min(lat.length - 1, Math.floor(lat.length * 0.95))] : 0,
    },
  };
}

function chatMeta(req: ChatCompletionRequest, text: string, findings: PiiFinding[]): { meta: GatewayMeta; content: string; inTok: number; outTok: number } {
  const alias = req.model;
  const route = D.routes.find((r) => r.alias === alias);
  const fellBack = alias === "demo-fallback";
  const target = route ? route.targets[fellBack ? 1 : 0] : alias;
  const m = D.models.find((x) => x.alias === target) ?? D.models[8];
  const pii: Record<string, number> = {};
  for (const f of findings) pii[f.type] = (pii[f.type] ?? 0) + 1;
  const mode = req.gateway?.pii_mode ?? "redact";
  const redacted = mode === "off" ? text : redact(text).text;
  const content = `[mock-echo] You said: ${redacted}${mode === "redact_restore" ? "" : ""}`;
  const inTok = Math.ceil(JSON.stringify(req.messages).length / 4) + 4 * req.messages.length;
  const outTok = Math.ceil(content.length / 4);
  const meta: GatewayMeta = {
    request_id: `req_${Math.random().toString(16).slice(2, 14)}`, alias, provider: "mock", provider_model: m.provider === "mock" ? m.model_id : "mock-echo",
    cost_usd: +((inTok * m.input_cost_per_1k + outTok * m.output_cost_per_1k) / 1000).toFixed(6),
    cache_hit: false, fallback_used: fellBack, attempts: fellBack ? 2 : 1, latency_ms: 120 + Math.floor(Math.random() * 200),
    pii_redactions: mode === "off" ? {} : pii, guardrail_flags: /ignore (all )?previous instructions/i.test(text) ? ["injection_suspected"] : [],
  };
  return { meta, content, inTok, outTok };
}

const lastUser = (req: ChatCompletionRequest) => {
  const m = [...req.messages].reverse().find((x) => x.role === "user");
  return typeof m?.content === "string" ? m.content : "";
};
const cache = new Set<string>();

function chat(req: ChatCompletionRequest): Response {
  if (!req.model || !Array.isArray(req.messages) || !req.messages.length) return err(400, "invalid_request", "model and messages are required");
  if (!D.models.some((m) => m.alias === req.model) && !D.routes.some((r) => r.alias === req.model)) return err(404, "model_not_found", `Unknown model ${req.model}`);
  const text = lastUser(req);
  const mode = req.gateway?.pii_mode ?? "redact";
  const findings = redact(text).findings;
  if (mode === "block" && findings.length) return err(400, "pii_blocked", "Request contains PII and pii_mode=block");
  const { meta, content, inTok, outTok } = chatMeta(req, text, findings);
  const ck = req.gateway?.cache ? `${req.model}:${text}` : null;
  if (ck) { if (cache.has(ck)) { meta.cache_hit = true; meta.cost_usd = 0; meta.latency_ms = 3; } else cache.add(ck); }
  const usageObj = { prompt_tokens: inTok, completion_tokens: outTok, total_tokens: inTok + outTok };
  const id = `chatcmpl-gw-${meta.request_id.slice(4)}`;
  const created = Math.floor(Date.now() / 1000);
  const hdr = { "x-request-id": meta.request_id, "x-gateway-provider": meta.provider, "x-gateway-model": meta.provider_model, "x-gateway-cost-usd": String(meta.cost_usd), "x-gateway-cache": meta.cache_hit ? "hit" : "miss" };
  if (!req.stream) {
    const body: ChatCompletionResponse = { id, object: "chat.completion", created, model: req.model, choices: [{ index: 0, message: { role: "assistant", content }, finish_reason: "stop" }], usage: usageObj, gateway: meta };
    return json(body, 200, hdr);
  }
  const enc = new TextEncoder();
  const words = content.split(/(\s+)/);
  const stream = new ReadableStream({
    async start(c) {
      const send = (o: unknown) => c.enqueue(enc.encode(`data: ${typeof o === "string" ? o : JSON.stringify(o)}\n\n`));
      const chunk = (delta: object, finish: string | null, extra: object = {}) => ({ id, object: "chat.completion.chunk", created, model: req.model, choices: [{ index: 0, delta, finish_reason: finish }], ...extra });
      send(chunk({ role: "assistant" }, null));
      for (const w of words) { if (w) { send(chunk({ content: w }, null)); await new Promise((r) => setTimeout(r, 25)); } }
      send(chunk({}, "stop", { usage: usageObj, gateway: meta }));
      send("[DONE]");
      c.close();
    },
  });
  return new Response(stream, { headers: { "content-type": "text/event-stream", "cache-control": "no-cache", ...hdr } });
}

function effective(q: URLSearchParams) {
  const tenant = q.get("tenant_id") ?? "", app = q.get("application_id"), alias = q.get("alias") ?? "*";
  const match = (p: ModelPolicy) => p.tenant_id === tenant && (p.model_alias === "*" || p.model_alias === alias) && (p.application_id === null || p.application_id === app);
  const ps = D.policies.filter(match);
  const min = (k: "max_tokens" | "daily_token_budget" | "daily_cost_budget_usd" | "rpm_limit") => {
    const v = ps.map((p) => p[k]).filter((x): x is number => x !== null);
    return v.length ? Math.min(...v) : null;
  };
  const denied = ps.filter((p) => !p.allowed);
  const a = app ? D.applications.find((x) => x.id === app) : null;
  const appOk = !a || a.allowed_models.includes("*") || a.allowed_models.includes(alias);
  const reasons = [...ps.map((p) => `policy ${p.id}: ${p.allowed ? "allow" : "deny"} ${p.model_alias}${p.application_id ? ` (app ${p.application_id})` : ""}`)];
  if (!appOk) reasons.push(`application allowed_models does not include ${alias}`);
  if (!ps.length) reasons.push("no matching policy; defaults apply");
  return { allowed: denied.length === 0 && appOk, max_tokens: min("max_tokens"), daily_token_budget: min("daily_token_budget"), daily_cost_budget_usd: min("daily_cost_budget_usd"), rpm_limit: min("rpm_limit") ?? 60, reasons };
}

const rid = (p: string) => `${p}_${Math.random().toString(36).slice(2, 10)}`;
const secret = () => "sk-gw-" + Array.from({ length: 43 }, () => "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"[Math.floor(Math.random() * 64)]).join("");

export interface MockReq { method: string; path: string; query: URLSearchParams; body: unknown; headers: Headers }

export async function mockHandle(r: MockReq): Promise<Response> {
  const { method, path: p, query: q } = r;
  const body = (r.body ?? {}) as Record<string, unknown>;
  const scope = r.headers.get("x-gateway-tenant") ?? q.get("tenant_id");
  const seg = p.split("/").filter(Boolean);
  const is = (m: string, pat: string) => method === m && (pat === p || (pat.includes("*") && new RegExp("^" + pat.replace(/\*/g, "[^/]+") + "$").test(p)));

  if (is("GET", "/health")) return json({ status: "ok" });
  if (is("GET", "/ready")) return json(D.ready);
  if (is("GET", "/auth/me")) return json({ ...adminIdentity, acting_tenant_id: r.headers.get("x-gateway-tenant") });
  if (is("GET", "/v1/models")) {
    const data = [
      ...D.routes.map((x) => ({ id: x.alias, object: "model", owned_by: "gateway", gateway: { capabilities: { text: true, tools: true, streaming: true }, context_window: 128000, kind: "route" } })),
      ...D.models.filter((m) => m.enabled).map((m) => ({ id: m.alias, object: "model", owned_by: m.provider, gateway: { capabilities: m.capabilities, context_window: m.context_window, kind: "model" } })),
    ];
    return json({ object: "list", data });
  }
  if (is("POST", "/v1/chat/completions")) return chat(body as unknown as ChatCompletionRequest);

  if (is("GET", "/admin/tenants")) return json(page(D.tenants, q));
  if (is("POST", "/admin/tenants")) {
    const t = { id: String(body.id ?? rid("t")), name: String(body.name ?? "New tenant"), status: "active" as const, settings: { allow_external_providers: true, data_region: null }, created_at: new Date().toISOString() };
    D.tenants.push(t); D.guardrails[t.id] = { ...D.guardrails.acme, tenant_id: t.id, min_pii_mode: "off" };
    return json(t, 201);
  }
  if (is("GET", "/admin/tenants/*") && seg.length === 3) { const t = D.tenants.find((x) => x.id === seg[2]); return t ? json(t) : err(404, "not_found", "Tenant not found"); }
  if (is("GET", "/admin/tenants/*/applications")) return json(page(D.applications.filter((a) => a.tenant_id === seg[2]), q));
  if (is("POST", "/admin/tenants/*/applications")) {
    const a = { id: String(body.id ?? rid("app")), tenant_id: seg[2], name: String(body.name ?? "New app"), allowed_models: (body.allowed_models as string[]) ?? ["*"], status: "active", locked_models: Boolean(body.locked_models), created_at: new Date().toISOString() };
    D.applications.push(a); return json(a, 201);
  }
  if (is("PATCH", "/admin/applications/*")) {
    const a = D.applications.find((x) => x.id === seg[2]); if (!a) return err(404, "not_found", "Application not found");
    if (typeof body.locked_models === "boolean") a.locked_models = body.locked_models;
    if (Array.isArray(body.allowed_models)) a.allowed_models = body.allowed_models as string[];
    if (typeof body.name === "string") a.name = body.name;
    return json(a);
  }
  if (is("GET", "/admin/tenants/*/guardrails")) return json(D.guardrails[seg[2]] ?? D.guardrails.acme);
  if (is("PUT", "/admin/tenants/*/guardrails")) { D.guardrails[seg[2]] = { ...(body as unknown as GuardrailPolicy), tenant_id: seg[2] }; return json(D.guardrails[seg[2]]); }
  if (is("POST", "/admin/guardrails/test")) {
    const text = String(body.text ?? "");
    const tid = String(body.tenant_id ?? scope ?? "acme");
    const g = D.guardrails[tid] ?? D.guardrails.acme;
    const { text: red, findings } = redact(text, g.pii_types);
    const reasons: string[] = [];
    const blocked = g.blocked_terms.filter((t) => text.toLowerCase().includes(t.toLowerCase()));
    if (blocked.length) reasons.push(`blocked term: ${blocked.join(", ")}`);
    if (g.injection_detection && /ignore (all )?previous instructions/i.test(text)) reasons.push("prompt injection heuristic");
    if (text.length > g.max_input_chars) reasons.push("input too long");
    let action: "allow" | "flag" | "block" = reasons.length ? (blocked.length ? "block" : "flag") : "allow";
    if (g.pii_mode === "block" && findings.length) { action = "block"; reasons.push("pii_mode=block and PII present"); }
    const out: GuardrailTestResult = { redacted_text: g.pii_mode === "off" ? text : red, findings: g.pii_mode === "off" ? [] : findings, verdict: { action, reasons } };
    return json(out);
  }

  if (is("GET", "/admin/api-keys")) {
    let items = D.keys.filter((k) => (!scope || k.tenant_id === scope) && (!q.get("status") || k.status === q.get("status")));
    items = [...items].sort((a, b) => b.created_at.localeCompare(a.created_at));
    return json(page(items, q));
  }
  if (is("POST", "/admin/api-keys")) {
    if (!body.name) return err(400, "invalid_request", "name is required");
    const app = D.applications.find((a) => a.id === body.application_id);
    const days = Number(body.expires_in_days ?? 0);
    const key: ApiKeyOut = { id: rid("key"), name: String(body.name), tenant_id: String(body.tenant_id ?? app?.tenant_id ?? "acme"), application_id: (body.application_id as string) ?? null, key_prefix: "", roles: (body.roles as string[]) ?? ["app"], status: "active", created_at: new Date().toISOString(), expires_at: days ? new Date(Date.now() + days * 86400000).toISOString() : null, revoked_at: null, last_used_at: null };
    const s = secret(); key.key_prefix = s.slice(0, 12); D.keys.unshift(key);
    return json({ key, secret: s }, 201);
  }
  if (is("POST", "/admin/api-keys/*/rotate")) {
    const k = D.keys.find((x) => x.id === seg[2]); if (!k) return err(404, "not_found", "Key not found");
    const s = secret(); k.key_prefix = s.slice(0, 12); k.status = "active"; k.revoked_at = null; return json({ key: k, secret: s });
  }
  if (is("GET", "/admin/api-keys/*/usage")) {
    const days = Number(q.get("days") ?? 7);
    const u = usage(new URLSearchParams({ group_by: "day", from: new Date(Date.now() - days * 86400000).toISOString() }));
    return json(u);
  }
  if (is("DELETE", "/admin/api-keys/*")) {
    const k = D.keys.find((x) => x.id === seg[2]); if (!k) return err(404, "not_found", "Key not found");
    k.status = "revoked"; k.revoked_at = new Date().toISOString(); return json(k);
  }

  if (is("GET", "/admin/models")) return json(D.models);
  if (is("GET", "/admin/routes")) return json(D.routes);
  if (is("GET", "/admin/providers")) return json(D.providers);
  if (is("GET", "/admin/policies/effective")) return json(effective(q));
  if (is("GET", "/admin/policies")) return json(page(D.policies.filter((x) => !scope || x.tenant_id === scope), q));
  if (is("POST", "/admin/policies")) { const pol = { ...(body as unknown as ModelPolicy), locked: Boolean(body.locked), id: rid("pol") }; D.policies.push(pol); return json(pol, 201); }
  if (is("PUT", "/admin/policies/*")) { const i = D.policies.findIndex((x) => x.id === seg[2]); if (i < 0) return err(404, "not_found", "Policy not found"); D.policies[i] = { ...(body as unknown as ModelPolicy), locked: typeof body.locked === "boolean" ? body.locked : D.policies[i].locked, id: seg[2] }; return json(D.policies[i]); }
  if (is("DELETE", "/admin/policies/*")) { const i = D.policies.findIndex((x) => x.id === seg[2]); if (i >= 0) D.policies.splice(i, 1); return json({ ok: true }); }
  if (is("GET", "/admin/prompt-templates")) return json(page(D.templates, q));

  if (is("GET", "/admin/logs")) {
    let items = D.logs.filter((l) => (!scope || l.tenant_id === scope) && (!q.get("model") || l.model_alias === q.get("model")) && (!q.get("provider") || l.provider === q.get("provider")) && (!q.get("status") || l.status === q.get("status")));
    if (q.get("from")) items = items.filter((l) => l.created_at >= q.get("from")!);
    if (q.get("to")) items = items.filter((l) => l.created_at <= q.get("to")!);
    const pg = page(items, q);
    return json({ ...pg, items: pg.items.map((l) => { const { attempts, spans, pii_counts, guardrail_flags, prompt_preview, response_preview, ...rest } = l; void attempts; void spans; void pii_counts; void guardrail_flags; void prompt_preview; void response_preview; return rest; }) });
  }
  if (is("GET", "/admin/logs/*")) { const l = D.logs.find((x) => x.request_id === seg[2]); return l ? json(l) : err(404, "not_found", "Log not found"); }
  if (is("GET", "/admin/usage/summary")) return json(usage(new URLSearchParams([...q.entries(), ...(scope && !q.get("tenant_id") ? [["tenant_id", scope]] : [])])));
  if (is("GET", "/admin/audit")) {
    const items = D.audit.filter((a) => (!q.get("decision") || a.decision === q.get("decision")) && (!scope || a.tenant_id === scope));
    return json(page(items, q));
  }
  const ev = mockEvals(method, p, q, body, scope);
  if (ev) return ev;
  const ops = mockOps(method, p, q, body, scope);
  if (ops) return ops;
  return err(404, "not_found", `Demo mode: no handler for ${method} ${p}`);
}
