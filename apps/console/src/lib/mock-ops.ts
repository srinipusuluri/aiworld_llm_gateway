// Demo-mode (no GATEWAY_URL) fake of the limits / tools / RAG / secrets / governance / config / billing / alerts / HA admin APIs.
// Deterministic seed data, in-memory mutations. Shapes match src/lib/schemas-ops.ts (and the real backend).
import * as D from "./mock-data";

const json = (data: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json", ...headers } });
const err = (status: number, code: string, message: string) =>
  json({ error: { message, type: "invalid_request_error", code, param: null, request_id: null } }, status);
const NOW = Date.now();
const DAY = 86_400_000;
const iso = (ms: number) => new Date(ms).toISOString();
const rid = (p: string) => `${p}_${Math.random().toString(36).slice(2, 10)}`;
type Rec = Record<string, unknown>;
const N = (x: unknown) => (typeof x === "number" ? x : null);

// ------------------------------------------------------------------ limits
const LIMIT_KEYS = ["calls_per_minute", "calls_per_hour", "calls_per_day", "calls_per_month", "tokens_per_minute", "spend_per_hour_usd", "spend_per_day_usd", "spend_per_month_usd", "max_concurrent", "user_calls_per_minute", "user_calls_per_day", "user_tokens_per_minute", "max_input_tokens", "max_output_tokens", "max_messages", "max_tools", "max_images", "max_bulk_items", "max_batch_items", "max_rag_ingest_docs", "max_embedding_inputs", "max_calls_per_run", "max_tool_iterations_per_run", "max_run_cost_usd", "max_run_tokens", "max_run_duration_s", "loop_max_repeats", "loop_window_s", "loop_max_tool_repeats", "consumer_breaker_threshold", "consumer_breaker_window_s", "consumer_breaker_cooldown_s", "consumer_error_rate_pct", "consumer_error_rate_min_calls", "max_provider_attempts", "soft_limit_pct", "anomaly_spike_factor", "auto_throttle", "auto_throttle_s"];
const blankLimits = (): Rec => Object.fromEntries(LIMIT_KEYS.map((k) => [k, null]));
const limitPolicies: Rec[] = [
  { id: "lim_acme_tenant", tenant_id: "acme", scope: "tenant", scope_id: "acme", name: "Acme tenant ceiling", enabled: true, locked: true, created_at: iso(NOW - 60 * DAY), updated_at: iso(NOW - 10 * DAY), ...blankLimits(), calls_per_minute: 300, calls_per_day: 20000, tokens_per_minute: 1_000_000, spend_per_day_usd: 200, spend_per_month_usd: 3000, max_concurrent: 40, max_bulk_items: 500 },
  { id: "lim_acme_crm", tenant_id: "acme", scope: "app", scope_id: "salesforce-crm", name: "CRM assistant", enabled: true, locked: false, created_at: iso(NOW - 50 * DAY), updated_at: iso(NOW - 5 * DAY), ...blankLimits(), calls_per_minute: 60, calls_per_day: 5000, spend_per_day_usd: 50, max_concurrent: 8, max_calls_per_run: 12, max_tool_iterations_per_run: 6, max_run_cost_usd: 2, max_run_duration_s: 900, soft_limit_pct: 80 },
  { id: "lim_globex_tenant", tenant_id: "globex", scope: "tenant", scope_id: "globex", name: "Globex tenant ceiling", enabled: true, locked: false, created_at: iso(NOW - 40 * DAY), updated_at: iso(NOW - 40 * DAY), ...blankLimits(), calls_per_minute: 120, spend_per_day_usd: 80 },
];
const pauses: Rec[] = [
  { id: "provider:groq", kind: "provider", target: "groq", tenant_id: null, reason: "Vendor incident INC-4412", created_by: "admin", locked: true, created_at: iso(NOW - 3 * 3600_000), expires_at: iso(NOW + 5 * 3600_000) },
];
const trips: Rec[] = [
  { id: "trip_run_1", kind: "run", tenant_id: "acme", application_id: "salesforce-crm", subject: "run_7f3a91", details: { reason: "max_calls_per_run", calls: 12, limit: 12 }, tripped_at: iso(NOW - 25 * 60_000), expires_at: iso(NOW + 35 * 60_000), cleared_at: null, cleared_by: null },
  { id: "trip_con_1", kind: "consumer", tenant_id: "acme", application_id: "acme-docs", subject: "acme-docs/key_02", details: { reason: "error_rate", error_rate_pct: 62, window_s: 60 }, tripped_at: iso(NOW - 8 * 60_000), expires_at: iso(NOW + 22 * 60_000), cleared_at: null, cleared_by: null },
];
const stripLim = (p: Rec) => Object.fromEntries(LIMIT_KEYS.map((k) => [k, p[k] ?? null]));

function meters(tid: string): Rec[] {
  const rows: Array<[string, string, string, number, number, number]> = [
    ["calls", "tenant", "minute", 74, 300, 41], ["calls", "tenant", "day", 16890, 20000, 20000 - 16890 > 0 ? 25000 : 0],
    ["tokens", "tenant", "minute", 412000, 1_000_000, 41], ["spend_usd", "tenant", "day", 171.4, 200, 25000], ["spend_usd", "tenant", "month", 1204.5, 3000, 800000], ["concurrency", "tenant", "inflight", 31, 40, 0],
  ];
  if (tid === "globex") rows.length = 2;
  return rows.map(([control, scope, window, used, limit, reset]) => {
    const pct = +((used / limit) * 100).toFixed(1);
    return { control, scope, window, used, limit, pct, remaining: +(limit - used).toFixed(2), resets_in_s: reset || null, state: pct >= 100 ? "exceeded" : pct >= 80 ? "warning" : "ok" };
  });
}

function mockLimits(method: string, p: string, q: URLSearchParams, body: Rec, tid: string | null): Response | null {
  const is = (m: string, pat: string) => method === m && new RegExp("^" + pat.replace(/\*/g, "[^/]+") + "$").test(p);
  const t = tid ?? q.get("tenant_id") ?? "acme";
  if (is("GET", "/admin/limits/policies")) { const sc = q.get("scope"); const items = limitPolicies.filter((x) => (!tid || x.tenant_id === tid) && (!sc || x.scope === sc)); return json({ items, next_cursor: null }); }
  if (is("POST", "/admin/limits/policies")) {
    const pol = { ...blankLimits(), ...body, id: rid("lim"), tenant_id: String(body.tenant_id ?? t), scope: body.scope ?? "tenant", scope_id: String(body.scope_id ?? body.tenant_id ?? t), name: String(body.name ?? ""), enabled: body.enabled !== false, locked: Boolean(body.locked), created_at: iso(Date.now()), updated_at: iso(Date.now()) };
    limitPolicies.push(pol); return json(pol, 201);
  }
  if (is("PUT", "/admin/limits/policies/*")) {
    const i = limitPolicies.findIndex((x) => x.id === p.split("/")[4]);
    if (i < 0) return err(404, "not_found", "Limit policy not found");
    if (limitPolicies[i].locked) return err(403, "permission_denied", "Limit policy is locked by the platform and cannot be changed by a tenant admin");
    limitPolicies[i] = { ...limitPolicies[i], ...blankLimits(), ...body, id: limitPolicies[i].id, tenant_id: limitPolicies[i].tenant_id, locked: limitPolicies[i].locked, updated_at: iso(Date.now()) }; return json(limitPolicies[i]);
  }
  if (is("DELETE", "/admin/limits/policies/*")) {
    const i = limitPolicies.findIndex((x) => x.id === p.split("/")[4]);
    if (i < 0) return err(404, "not_found", "Limit policy not found");
    if (limitPolicies[i].locked) return err(403, "permission_denied", "Limit policy is locked by the platform and cannot be changed by a tenant admin");
    limitPolicies.splice(i, 1); return json({ ok: true });
  }
  if (is("GET", "/admin/limits/effective")) {
    const rows = limitPolicies.filter((x) => x.tenant_id === t && x.enabled);
    const scopes: Record<string, Rec> = {};
    const appId = q.get("application_id");
    for (const r of rows) { if (r.scope === "tenant") scopes.tenant = stripLim(r); if (r.scope === "app" && (!appId || r.scope_id === appId)) scopes.app = stripLim(r); }
    const flat = blankLimits();
    for (const k of LIMIT_KEYS) { const vals = rows.map((r) => r[k]).filter((v): v is number => typeof v === "number"); if (vals.length) flat[k] = Math.min(...vals); }
    flat.max_provider_attempts = flat.max_provider_attempts ?? 3;
    return json({ scopes, flat, sources: rows.map((r) => r.id), locked_sources: rows.filter((r) => r.locked).map((r) => r.id), defaults_applied: ["max_provider_attempts"] });
  }
  if (is("GET", "/admin/limits/usage")) return json({ tenant_id: t, application_id: q.get("application_id"), api_key_id: q.get("api_key_id"), user: q.get("user"), meters: meters(t), paused: pauses.filter((x) => !x.tenant_id || x.tenant_id === t), throttled: false });
  if (is("GET", "/admin/limits/pauses")) return json(pauses.filter((x) => !tid || !x.tenant_id || x.tenant_id === tid));
  if (is("POST", "/admin/limits/pause")) {
    const kind = String(body.kind), target = String(body.target ?? "*");
    const stored = kind === "global" ? "*" : kind === "app" ? `${t}/${target}` : target;
    const exp = N(body.expires_in_s);
    const rec = { id: `${kind}:${stored}`, kind, target: stored, tenant_id: ["global", "model", "provider"].includes(kind) ? null : t, reason: String(body.reason ?? ""), created_by: "admin", locked: true, created_at: iso(Date.now()), expires_at: exp ? iso(Date.now() + exp * 1000) : null };
    const i = pauses.findIndex((x) => x.id === rec.id); if (i >= 0) pauses[i] = rec; else pauses.push(rec);
    return json(rec, 201);
  }
  if (is("POST", "/admin/limits/resume")) {
    const kind = String(body.kind), target = String(body.target ?? "*");
    const stored = kind === "global" ? "*" : kind === "app" ? `${t}/${target}` : target;
    const i = pauses.findIndex((x) => x.id === `${kind}:${stored}`);
    if (i < 0) return err(404, "not_found", "Pause not found");
    pauses.splice(i, 1); return json({ ok: true });
  }
  if (is("GET", "/admin/limits/runs/tripped")) return json(trips.filter((x) => x.kind === "run" && !x.cleared_at && (!tid || x.tenant_id === tid)));
  if (is("GET", "/admin/limits/consumers/tripped")) return json(trips.filter((x) => x.kind === "consumer" && !x.cleared_at && (!tid || x.tenant_id === tid)));
  if (is("POST", "/admin/limits/runs/*/reset")) { const i = trips.findIndex((x) => x.kind === "run" && x.subject === p.split("/")[4] && !x.cleared_at); if (i < 0) return err(404, "not_found", "Run not found"); trips[i].cleared_at = iso(Date.now()); return json({ ok: true }); }
  if (is("POST", "/admin/limits/consumers/reset")) { const i = trips.findIndex((x) => x.kind === "consumer" && String(x.subject).endsWith(String(body.api_key_id)) && !x.cleared_at); if (i >= 0) trips[i].cleared_at = iso(Date.now()); return json({ ok: true }); }
  if (is("GET", "/admin/limits/status")) {
    return json({
      pauses: pauses.filter((x) => !tid || !x.tenant_id || x.tenant_id === tid), tripped_runs: trips.filter((x) => x.kind === "run" && !x.cleared_at), tripped_consumers: trips.filter((x) => x.kind === "consumer" && !x.cleared_at),
      top_consumers_today: [{ key: "key_01", requests: 1840, errors: 12, cost_usd: 61.2 }, { key: "key_02", requests: 612, errors: 380, cost_usd: 9.8 }], generated_at: iso(Date.now()),
    });
  }
  return null;
}

// ------------------------------------------------------------------ tools
const tools: Rec[] = [
  { tenant_id: "acme", name: "calculator", description: "Evaluate an arithmetic expression.", input_schema: { type: "object", required: ["expression"], properties: { expression: { type: "string" } } }, kind: "builtin", config: { impl: "calculator" }, enabled: true, allowed_roles: [], allowed_apps: [], requires_approval: false, rate_limit_per_min: 120, risk_level: "low", created_at: iso(NOW - 30 * DAY), updated_at: iso(NOW - 30 * DAY) },
  { tenant_id: "acme", name: "lookup_customer", description: "Read-only customer lookup by id.", input_schema: { type: "object", required: ["customer_id"], properties: { customer_id: { type: "string" } } }, kind: "builtin", config: { impl: "lookup_customer" }, enabled: true, allowed_roles: ["developer", "app"], allowed_apps: ["salesforce-crm"], requires_approval: false, rate_limit_per_min: 60, risk_level: "low", created_at: iso(NOW - 30 * DAY), updated_at: iso(NOW - 12 * DAY) },
  { tenant_id: "acme", name: "create_support_case", description: "Open a support case (write action; needs approval).", input_schema: { type: "object", required: ["customer_id", "subject"], properties: { customer_id: { type: "string" }, subject: { type: "string" } } }, kind: "builtin", config: { impl: "create_support_case" }, enabled: true, allowed_roles: [], allowed_apps: [], requires_approval: true, rate_limit_per_min: 10, risk_level: "high", created_at: iso(NOW - 30 * DAY), updated_at: iso(NOW - 30 * DAY) },
  { tenant_id: "acme", name: "web_fetch", description: "Fetch a public URL (SSRF guarded).", input_schema: { type: "object", required: ["url"], properties: { url: { type: "string" } } }, kind: "http", config: { url: "https://example.com" }, enabled: false, allowed_roles: ["developer"], allowed_apps: [], requires_approval: true, rate_limit_per_min: 20, risk_level: "medium", created_at: iso(NOW - 20 * DAY), updated_at: iso(NOW - 2 * DAY) },
];
const approvals: Rec[] = [
  { id: "apr_demo_1", tenant_id: "acme", tool_name: "create_support_case", args_hash: "25991bd8034759f66e6e53bf921a271f215103329ff53b20f8d124b630fc46bd", requested_by: "svc-agent", application_id: "salesforce-crm", status: "pending", approved_by: null, created_at: iso(NOW - 4 * 60_000), expires_at: iso(NOW + 11 * 60_000) },
  { id: "apr_demo_0", tenant_id: "acme", tool_name: "create_support_case", args_hash: "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2", requested_by: "svc-agent", application_id: "salesforce-crm", status: "approved", approved_by: "admin", created_at: iso(NOW - 3 * 3600_000), expires_at: iso(NOW - 3 * 3600_000 + 900_000) },
];
const invocations: Rec[] = Array.from({ length: 12 }, (_, i) => ({
  id: `tinv_demo_${i}`, created_at: iso(NOW - (i + 1) * 17 * 60_000), tenant_id: "acme", application_id: "salesforce-crm", subject: "svc-agent", tool_name: ["calculator", "lookup_customer", "create_support_case"][i % 3],
  args_hash: `${i}`.repeat(64).slice(0, 64), status: i % 3 === 2 ? "approval_required" : i === 5 ? "error" : "success", error_code: i === 5 ? "tool_timeout" : null, latency_ms: 4 + i * 3, output_bytes: i % 3 === 2 ? 0 : 40 + i, pii_redactions: {}, request_id: `req_demo_${i}`,
}));

function mockTools(method: string, p: string, q: URLSearchParams, body: Rec, tid: string | null): Response | null {
  const is = (m: string, pat: string) => method === m && new RegExp("^" + pat.replace(/\*/g, "[^/]+") + "$").test(p);
  const seg = p.split("/");
  if (is("GET", "/admin/tools/approvals")) { const st = q.get("status"); return json({ items: approvals.filter((a) => !st || a.status === st) }); }
  if (is("GET", "/admin/tools/invocations")) { const t = q.get("tool"), st = q.get("status"); return json({ items: invocations.filter((a) => (!t || a.tool_name === t) && (!st || a.status === st)) }); }
  if (is("GET", "/admin/tools")) return json({ items: tools });
  if (is("POST", "/admin/tools")) {
    if (tools.some((x) => x.name === body.name)) return err(409, "conflict", "Tool already exists");
    const t = { tenant_id: tid ?? "acme", name: String(body.name), description: String(body.description ?? ""), input_schema: (body.input_schema as Rec) ?? {}, kind: String(body.kind ?? "builtin"), config: (body.config as Rec) ?? {}, enabled: body.enabled !== false, allowed_roles: (body.allowed_roles as string[]) ?? [], allowed_apps: (body.allowed_apps as string[]) ?? [], requires_approval: Boolean(body.requires_approval), rate_limit_per_min: N(body.rate_limit_per_min) ?? 60, risk_level: String(body.risk_level ?? "low"), created_at: iso(Date.now()), updated_at: iso(Date.now()) };
    tools.push(t); return json(t, 201);
  }
  const name = seg[3];
  const t = tools.find((x) => x.name === name);
  if (seg.length >= 4 && seg[2] === "tools" && name !== "approvals" && name !== "invocations") {
    if (!t) return err(404, "not_found", "Tool not found");
    if (is("GET", "/admin/tools/*")) return json(t);
    if (is("PATCH", "/admin/tools/*")) { Object.assign(t, body, { updated_at: iso(Date.now()) }); return json(t); }
    if (is("POST", "/admin/tools/*/enable")) { t.enabled = true; return json(t); }
    if (is("POST", "/admin/tools/*/disable")) { t.enabled = false; return json(t); }
    if (is("PUT", "/admin/tools/*/allow-list")) { t.allowed_roles = (body.allowed_roles as string[]) ?? []; t.allowed_apps = (body.allowed_apps as string[]) ?? []; return json(t); }
    if (is("DELETE", "/admin/tools/*")) { tools.splice(tools.indexOf(t), 1); return json({ ok: true }); }
  }
  if (is("POST", "/v1/tools/approvals/*/approve") || is("POST", "/v1/tools/approvals/*/deny")) {
    const a = approvals.find((x) => x.id === seg[4]);
    if (!a) return err(404, "not_found", "Approval not found");
    if (a.status !== "pending") return err(409, "approval_invalid", "Approval is not pending or has expired");
    if (a.requested_by === "admin") return err(403, "permission_denied", "Requester cannot approve their own call");
    const approve = seg[5] === "approve";
    a.status = approve ? "approved" : "denied"; a.approved_by = "admin";
    return json(approve ? { approval_id: a.id, status: "approved", approval_token: "tat_" + Math.random().toString(36).slice(2), expires_at: iso(Date.now() + 600_000), tool: a.tool_name } : { approval_id: a.id, status: "denied" });
  }
  return null;
}

// ------------------------------------------------------------------ RAG
const cols: Rec[] = [
  { id: "col_acme_handbook", tenant_id: "acme", name: "acme-handbook", description: "Acme company handbook (demo)", created_at: iso(NOW - 30 * DAY) },
  { id: "col_acme_vendor_notes", tenant_id: "acme", name: "acme-vendor-notes", description: "Vendor notes", created_at: iso(NOW - 20 * DAY) },
];
const docs: Rec[] = [
  ["Refund Policy", "Customers may request a full refund within 30 days of purchase. After 30 days, refunds are prorated for annual plans only. Refunds are issued to the original payment method within 5 to 7 business days."],
  ["Service Level Agreement (SLA)", "Enterprise customers receive a 99.95% monthly uptime SLA. Sev 1 incidents get a 30 minute response time."],
  ["Security Policy", "Data is encrypted at rest with AES-256 and in transit with TLS 1.2+. Acme is audited against SOC 2 Type II."],
  ["Employee Onboarding", "New hires receive laptop, SSO access and security training in the first week."],
].map(([title, text], i) => ({ id: `doc_demo_${i}`, tenant_id: "acme", collection_id: "col_acme_handbook", title, metadata: { source: "seed" }, chunk_count: 1, char_count: (text as string).length, created_at: iso(NOW - 30 * DAY), _text: text }));
docs.push({ id: "doc_demo_v1", tenant_id: "acme", collection_id: "col_acme_vendor_notes", title: "Vendor Notes: Initech", metadata: {}, chunk_count: 1, char_count: 90, created_at: iso(NOW - 20 * DAY), _text: "Initech renews in March. Contact the vendor manager for pricing questions." });
const pub = (d: Rec) => { const { _text, ...rest } = d; void _text; return rest; };

function mockRag(method: string, p: string, body: Rec): Response | null {
  const is = (m: string, pat: string) => method === m && new RegExp("^" + pat.replace(/\*/g, "[^/]+") + "$").test(p);
  const seg = p.split("/");
  if (is("GET", "/v1/rag/collections")) return json({ object: "list", data: cols.map((c) => ({ ...c, document_count: docs.filter((d) => d.collection_id === c.id).length })) });
  if (is("POST", "/v1/rag/collections")) {
    if (cols.some((c) => c.name === body.name)) return err(409, "conflict", "RAG collection already exists");
    if (!/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(String(body.name ?? ""))) return err(422, "invalid_request", "name must match ^[A-Za-z0-9][A-Za-z0-9_.-]*$");
    const c = { id: rid("col"), tenant_id: "acme", name: String(body.name), description: (body.description as string) ?? null, created_at: iso(Date.now()) }; cols.push(c); return json(c, 201);
  }
  if (is("DELETE", "/v1/rag/collections/*")) { const i = cols.findIndex((c) => c.id === seg[4]); if (i < 0) return err(404, "not_found", "RAG collection not found"); cols.splice(i, 1); for (let k = docs.length - 1; k >= 0; k--) if (docs[k].collection_id === seg[4]) docs.splice(k, 1); return json({ id: seg[4], deleted: true }); }
  if (is("GET", "/v1/rag/collections/*/documents")) return json({ object: "list", collection: seg[4], data: docs.filter((d) => d.collection_id === seg[4]).map(pub) });
  if (is("POST", "/v1/rag/collections/*/documents")) {
    if (!cols.some((c) => c.id === seg[4])) return err(404, "not_found", "RAG collection not found");
    const text = String(body.text ?? "");
    const emails = text.match(/[\w.+-]+@[\w-]+\.[\w.]+/g)?.length ?? 0;
    const d = { id: rid("doc"), tenant_id: "acme", collection_id: seg[4], title: String(body.title), metadata: (body.metadata as Rec) ?? {}, chunk_count: Math.max(1, Math.ceil(text.length / 800)), char_count: text.length, created_at: iso(Date.now()), _text: text.replace(/[\w.+-]+@[\w-]+\.[\w.]+/g, "[EMAIL_1]") };
    docs.push(d); return json({ ...pub(d), pii_redactions: emails ? { EMAIL: emails } : {} }, 201);
  }
  if (is("DELETE", "/v1/rag/collections/*/documents/*")) { const i = docs.findIndex((d) => d.id === seg[6]); if (i < 0) return err(404, "not_found", "RAG document not found"); docs.splice(i, 1); return json({ id: seg[6], deleted: true }); }
  if (is("POST", "/v1/rag/search")) {
    const c = cols.find((x) => x.id === body.collection || x.name === body.collection);
    if (!c) return err(404, "not_found", "RAG collection not found");
    const terms = String(body.query ?? "").toLowerCase().split(/\W+/).filter((w) => w.length > 2);
    const hits = docs.filter((d) => d.collection_id === c.id).map((d) => {
      const t = String(d._text).toLowerCase(); const score = terms.reduce((s, w) => s + (t.includes(w) ? 1 + (t.split(w).length - 2) * 0.3 : 0) + (String(d.title).toLowerCase().includes(w) ? 0.8 : 0), 0);
      return { id: d.id, chunk: 0, title: d.title, text: d._text, score: +score.toFixed(4) };
    }).filter((h) => h.score > 0).sort((a, b) => b.score - a.score).slice(0, N(body.top_k) ?? 4);
    return json({ collection: c.id, data: hits });
  }
  return null;
}

// ------------------------------------------------------------------ byok / secrets
const byok: Rec[] = [
  { tenant_id: "acme", provider: "openai", label: "prod key", masked: "****f3a9", key_id: "k1", status: "active", extra: {}, created_at: iso(NOW - 20 * DAY), updated_at: iso(NOW - 20 * DAY), rotated_at: null },
  { tenant_id: "acme", provider: "azure_openai", label: "eu resource", masked: "****77be", key_id: "k1", status: "disabled", extra: { resource: "acme-eu", api_version: "2024-06-01" }, created_at: iso(NOW - 12 * DAY), updated_at: iso(NOW - 2 * DAY), rotated_at: iso(NOW - 2 * DAY) },
];
const secretRefs = [
  { name: "jwt_secret", scheme: "env", reference: "env:JW***ET", cached: true, age_s: 412, version: 1 },
  { name: "database_url", scheme: "aws-sm", reference: "aws-sm:pr***/db", cached: true, age_s: 3600, version: 3 },
  { name: "openai_api_key", scheme: "file", reference: "file:/run/secrets/op***", cached: false, age_s: null, version: 0 },
];
function mockSecrets(method: string, p: string, body: Rec, tid: string | null): Response | null {
  const is = (m: string, pat: string) => method === m && new RegExp("^" + pat.replace(/\*/g, "[^/]+") + "$").test(p);
  const seg = p.split("/");
  if (is("GET", "/admin/byok/keys")) return json(byok.filter((k) => !tid || k.tenant_id === tid));
  if (is("PUT", "/admin/byok/keys/*")) {
    const key = String(body.api_key ?? ""); if (key.length < 8) return err(422, "invalid_request", "api_key must be at least 8 characters");
    if (seg[4] === "azure_openai" && !(body.extra as Rec | undefined)?.resource) return err(400, "invalid_request", "azure_openai requires extra.resource (the Azure resource name)");
    const rec = { tenant_id: tid ?? "acme", provider: seg[4], label: String(body.label ?? ""), masked: key.length >= 12 ? `****${key.slice(-4)}` : "****", key_id: "k1", status: "active", extra: (body.extra as Rec) ?? {}, created_at: iso(Date.now()), updated_at: iso(Date.now()), rotated_at: null };
    const i = byok.findIndex((k) => k.provider === seg[4] && k.tenant_id === rec.tenant_id); if (i >= 0) byok[i] = { ...rec, created_at: byok[i].created_at, rotated_at: iso(Date.now()) }; else byok.push(rec);
    return json(i >= 0 ? byok[i] : rec);
  }
  if (is("PATCH", "/admin/byok/keys/*")) { const k = byok.find((x) => x.provider === seg[4]); if (!k) return err(404, "not_found", "Provider key not found"); k.status = String(body.status); k.updated_at = iso(Date.now()); return json(k); }
  if (is("DELETE", "/admin/byok/keys/*")) { const i = byok.findIndex((x) => x.provider === seg[4]); if (i < 0) return err(404, "not_found", "Provider key not found"); byok.splice(i, 1); return new Response(null, { status: 204 }); }
  if (is("POST", "/admin/byok/rotate-master")) return json({ rotated: 0, already_current: byok.length, failed: 0, active_key_id: "k1" });
  if (is("GET", "/admin/secrets/references")) return json(secretRefs);
  if (is("POST", "/admin/secrets/test-resolve") || is("POST", "/admin/secrets/rotate")) {
    const ref = secretRefs.find((r) => r.name === body.name);
    if (body.name && !ref) return err(404, "not_found", "Secret reference not found");
    if (!body.name && !/^(env|file|aws-sm|vault|gcp-sm):/.test(String(body.ref ?? ""))) return err(400, "invalid_request", "provide 'name' or a 'ref' using one of: env, file, aws-sm, vault, gcp-sm");
    const bad = ref?.name === "openai_api_key";
    return json({ ok: !bad, scheme: ref?.scheme ?? String(body.ref).split(":")[0], reference: ref?.reference ?? String(body.ref).replace(/^(\w+:.{2}).*$/, "$1***"), error: bad ? "not_found" : null, version: bad ? null : (ref?.version ?? 1) });
  }
  return null;
}

// ------------------------------------------------------------------ governance
const gov: Record<string, Rec> = {};
const govOf = (t: string): Rec => (gov[t] ??= { tenant_id: t, retention_days: { request_logs: 90, audit_events: 365 }, legal_hold: false, allowed_regions: t === "globex" ? ["eu"] : [], allow_unknown_region: false, encrypt_logs: false });
function receipt(t: string, kind: string, mode: string, counts: Rec, dry: boolean) {
  return { receipt_id: rid("rcpt"), kind, tenant_id: t, subject_hash: kind === "tenant_offboarding" ? null : "90be11f92d6c7b7b3ff5719f4ec2f686", mode, counts, timestamp: iso(Date.now()), dry_run: dry, receipt_hash: Array.from({ length: 64 }, () => "0123456789abcdef"[Math.floor(Math.random() * 16)]).join("") };
}
function mockGov(method: string, p: string, q: URLSearchParams, body: Rec, tid: string | null): Response | null {
  const is = (m: string, pat: string) => method === m && new RegExp("^" + pat.replace(/\*/g, "[^/]+") + "$").test(p);
  if (!p.startsWith("/admin/governance")) return null;
  const t = tid ?? q.get("tenant_id") ?? String(body.tenant_id ?? "") ?? "";
  if (is("GET", "/admin/governance/policy")) return t ? json(govOf(t)) : err(400, "invalid_request", "tenant_id is required");
  if (is("PUT", "/admin/governance/policy")) {
    if (!t) return err(400, "invalid_request", "tenant_id is required");
    const rd = (body.retention_days as Record<string, number | null>) ?? {};
    for (const [k, v] of Object.entries(rd)) { if (v !== null && v < 1) return err(400, "invalid_request", `retention_days.${k} must be >= 1`); if (k === "audit_events" && v !== null && v < 30) return err(400, "invalid_request", "retention_days.audit_events must be >= 30"); }
    gov[t] = { tenant_id: t, retention_days: rd, legal_hold: Boolean(body.legal_hold), allowed_regions: ((body.allowed_regions as string[]) ?? []).map((r) => r.trim().toLowerCase()).filter(Boolean), allow_unknown_region: Boolean(body.allow_unknown_region), encrypt_logs: Boolean(body.encrypt_logs) };
    return json(gov[t]);
  }
  if (is("POST", "/admin/governance/purge")) {
    const ts = body.tenant_id ? [String(body.tenant_id)] : tid ? [tid] : ["acme", "globex"];
    return json({ dry_run: Boolean(body.dry_run), tenants: ts.length, results: ts.map((x) => ({ tenant_id: x, dry_run: Boolean(body.dry_run), legal_hold: Boolean(govOf(x).legal_hold), blocked: govOf(x).legal_hold ? "legal_hold" : null, counts: govOf(x).legal_hold ? { request_logs: 0, audit_events: 0, batch_jobs: 0, eval_runs: 0, rag_docs: 0 } : { request_logs: 41, audit_events: 0, batch_jobs: 2, eval_runs: 1, rag_docs: 0 }, cutoffs: { request_logs: iso(NOW - 90 * DAY) }, skipped: {}, ran_at: iso(Date.now()) })) });
  }
  if (is("POST", "/admin/governance/erasure")) {
    if (!body.user_id && !(body.request_ids as string[] | undefined)?.length) return err(400, "invalid_request", "user_id or request_ids is required");
    if (govOf(t || "acme").legal_hold) return err(409, "invalid_request", "tenant is under legal hold; erasure and purge are frozen");
    const counts = { request_logs: 7, eval_results: 0, eval_samples: 0, request_feedback: 1, online_eval_scores: 2, batch_job_items: 0, rag_documents: 0, rag_chunks: 0 };
    return json({ receipt: receipt(t || "acme", "subject_erasure", String(body.mode ?? "anonymize"), counts, Boolean(body.dry_run)), total: 10 });
  }
  if (is("GET", "/admin/governance/export")) return json({ manifest: { tenant_id: t, sha256: "demo", counts: { applications: 2, policies: 3 } }, data: { applications: [], policies: [] } });
  if (is("POST", "/admin/governance/offboard")) {
    if (body.erase && body.confirm !== body.tenant_id) return err(400, "invalid_request", "confirm must equal tenant_id to erase a tenant");
    if (body.erase && !body.export) return err(400, "invalid_request", "erase requires export=true so the data can be handed over first");
    const out: Rec = { tenant_id: body.tenant_id };
    if (body.export !== false) { out.manifest = { tenant_id: body.tenant_id, sha256: "demo-sha", counts: { applications: 2, api_keys: 3, request_logs: 160 } }; out.bundle = { demo: true }; }
    if (body.erase) out.receipt = receipt(String(body.tenant_id), "tenant_offboarding", "delete", { applications: 2, api_keys: 3, request_logs: 160 }, false);
    return json(out);
  }
  if (is("GET", "/admin/governance/regions")) return json({ models: D.models.map((m) => ({ alias: m.alias, provider: m.provider, region: m.provider === "mock" ? null : m.provider === "bedrock" ? "us" : m.tags.includes("private") ? "eu" : "us" })) });
  return null;
}

// ------------------------------------------------------------------ config management
interface Ver { id: string; tenant_id: string; kind: string; resource_id: string; version: number; action: string; content_hash: string; diff: Rec[]; actor: string; reason: string | null; source_version: number | null; created_at: string; content: Rec }
const versions: Ver[] = [];
const mkV = (kind: string, resource_id: string, version: number, action: string, content: Rec, ago: number, reason: string | null = null, source: number | null = null, tenant = "acme"): Ver => ({ id: `cfv_${kind}_${resource_id}_${version}`, tenant_id: tenant, kind, resource_id, version, action, content_hash: (`${kind}${resource_id}${version}` + "0".repeat(64)).slice(0, 64), diff: [], actor: "admin", reason, source_version: source, created_at: iso(NOW - ago), content });
versions.push(
  mkV("guardrails", "acme", 1, "baseline", { pii_mode: "redact", blocked_terms: [], max_input_chars: 100000, injection_detection: true }, 30 * DAY),
  mkV("guardrails", "acme", 2, "update", { pii_mode: "redact", blocked_terms: ["project-nightfall"], max_input_chars: 100000, injection_detection: true }, 14 * DAY, "block codename"),
  mkV("guardrails", "acme", 3, "update", { pii_mode: "block", blocked_terms: ["project-nightfall"], max_input_chars: 50000, injection_detection: true }, 2 * DAY, "tighten PII"),
  mkV("policy", "pol_2", 1, "baseline", { model_alias: "*", allowed: true, max_tokens: 4096, rpm_limit: 120 }, 30 * DAY),
  mkV("policy", "pol_2", 2, "update", { model_alias: "*", allowed: true, max_tokens: 2048, rpm_limit: 120 }, 5 * DAY, "cost control"),
  mkV("limit", "lim_acme_crm", 1, "baseline", { calls_per_minute: 60, calls_per_day: 5000, max_concurrent: 8 }, 30 * DAY),
);
const flatten = (o: unknown, pre = ""): Record<string, unknown> => (o && typeof o === "object" && !Array.isArray(o) ? Object.entries(o as Rec).reduce<Record<string, unknown>>((a, [k, v]) => Object.assign(a, flatten(v, `${pre}/${k}`)), {}) : { [pre || "/"]: o });
function diffDocs(a: Rec | null, b: Rec): Array<{ op: string; path: string; text: string; before?: unknown; after?: unknown }> {
  const fa = a ? flatten(a) : {}, fb = flatten(b), ops: Array<{ op: string; path: string; text: string; before?: unknown; after?: unknown }> = [];
  for (const k of Object.keys(fb)) { if (!(k in fa)) ops.push({ op: "add", path: k, text: `add ${k} = ${JSON.stringify(fb[k])}`, after: fb[k] }); else if (JSON.stringify(fa[k]) !== JSON.stringify(fb[k])) ops.push({ op: "change", path: k, text: `change ${k}: ${JSON.stringify(fa[k])} -> ${JSON.stringify(fb[k])}`, before: fa[k], after: fb[k] }); }
  for (const k of Object.keys(fa)) if (!(k in fb)) ops.push({ op: "remove", path: k, text: `remove ${k}`, before: fa[k] });
  return ops;
}
const drafts: Rec[] = [
  { id: "drf_demo_1", tenant_id: "acme", kind: "policy", resource_id: "pol_2", content: { model_alias: "*", allowed: true, max_tokens: 1024, rpm_limit: 90 }, status: "draft", rollout: null, reason: "Reduce CRM token ceiling", created_by: "admin", published_by: null, created_at: iso(NOW - 3600_000), updated_at: iso(NOW - 3600_000), published_at: null },
];
const latestOf = (k: string, r: string) => versions.filter((v) => v.kind === k && v.resource_id === r).sort((a, b) => b.version - a.version)[0];
const outV = (v: Ver, withContent = true) => { const { content, ...rest } = v; return withContent ? { ...rest, content } : rest; };

function mockConfig(method: string, p: string, q: URLSearchParams, body: Rec, tid: string | null): Response | null {
  const is = (m: string, pat: string) => method === m && new RegExp("^" + pat.replace(/\*/g, "[^/]+") + "$").test(p);
  if (!p.startsWith("/admin/config")) return null;
  const seg = p.split("/");
  const t = tid ?? q.get("tenant_id") ?? "acme";
  if (is("GET", "/admin/config/versions")) {
    const k = q.get("kind"), r = q.get("resource_id");
    return json({ items: versions.filter((v) => (!k || v.kind === k) && (!r || v.resource_id === r)).sort((a, b) => b.created_at.localeCompare(a.created_at)).map((v) => outV(v, false)), next_cursor: null });
  }
  if (is("GET", "/admin/config/versions/*")) { const v = versions.find((x) => x.id === seg[4]); return v ? json(outV(v)) : err(404, "not_found", "Version not found"); }
  if (is("GET", "/admin/config/diff")) {
    const k = q.get("kind") ?? "", r = q.get("resource_id") ?? ""; const latest = latestOf(k, r);
    if (!latest) return err(404, "not_found", "Resource versions not found");
    const b = Number(q.get("to")) || latest.version, a = Number(q.get("from")) || b - 1;
    const vb = versions.find((v) => v.kind === k && v.resource_id === r && v.version === b), va = a >= 1 ? versions.find((v) => v.kind === k && v.resource_id === r && v.version === a) : null;
    if (!vb || (a >= 1 && !va)) return err(404, "not_found", "Version not found");
    const changes = diffDocs(va?.content ?? null, vb.content);
    return json({ kind: k, resource_id: r, tenant_id: t, from: va ? a : null, to: b, changes, readable: changes.map((c) => c.text).join("\n") || "(no changes)" });
  }
  if (is("POST", "/admin/config/rollback")) {
    const k = String(body.kind), r = String(body.resource_id), target = versions.find((v) => v.kind === k && v.resource_id === r && v.version === body.version);
    if (!target) return err(404, "not_found", "Version not found");
    if (!String(body.reason ?? "").trim()) return err(422, "invalid_request", "reason is required");
    const before = latestOf(k, r);
    const nv = mkV(k, r, before.version + 1, "rollback", { ...target.content }, 0, String(body.reason), target.version, target.tenant_id); versions.push(nv);
    return json({ rolled_back_to: target.version, new_version: outV(nv), changes: diffDocs(before.content, nv.content) });
  }
  if (is("GET", "/admin/config/export")) {
    const inc = q.get("include")?.split(",");
    const all: Rec = { policies: D.policies.filter((x) => x.tenant_id === t).map(({ id, tenant_id, ...rest }) => { void id; void tenant_id; return rest; }), guardrails: D.guardrails[t] ?? null, limits: limitPolicies.filter((x) => x.tenant_id === t).map((x) => ({ scope: x.scope, scope_id: x.scope_id, name: x.name, calls_per_minute: x.calls_per_minute, spend_per_day_usd: x.spend_per_day_usd })) };
    const contents = inc ? Object.fromEntries(Object.entries(all).filter(([k]) => inc.includes(k))) : all;
    return json({ schema: "llm-gateway-config", schema_version: 1, exported_at: iso(Date.now()), exported_by: "admin", source_tenant: t, secrets_included: false, notes: [], contents });
  }
  if (is("POST", "/admin/config/import")) {
    const b = body.bundle as Rec | undefined;
    if (!b || b.schema !== "llm-gateway-config") return err(400, "invalid_request", "not a 'llm-gateway-config' bundle");
    if (!body.dry_run && !String(body.reason ?? "").trim()) return err(400, "invalid_request", "reason is required when applying an import");
    const c = (b.contents as Rec) ?? {};
    const items = Object.keys(c).map((k, i) => ({ kind: k, resource_id: k, action: i % 3 === 0 ? "update" : i % 3 === 1 ? "unchanged" : "create" }));
    const summary = { create: 0, update: 0, unchanged: 0, conflict: 0 }; items.forEach((i) => { summary[i.action as keyof typeof summary]++; });
    return json({ dry_run: body.dry_run !== false, target_tenant: String(body.tenant_id ?? t), valid: true, summary, applied: body.dry_run === false ? summary.create + summary.update : 0, warnings: [], conflicts: [], items, source_tenant: b.source_tenant ?? null });
  }
  if (is("POST", "/admin/config/simulate")) {
    const draft = (body.draft as Rec) ?? {}; const reqs = ((body.requests as Rec[]) ?? []);
    const pols = ((draft.policies as Rec[]) ?? []); const gr = (draft.guardrails as Rec | null) ?? null;
    const results = reqs.map((r, index) => {
      const text = String(r.text ?? ""); const pii = /[\w.+-]+@[\w-]+\.[\w.]+|\b\d{3}-\d{2}-\d{4}\b/.test(text) ? 1 : 0;
      const dp = pols.find((x) => x.model_alias === "*" || x.model_alias === r.model);
      const denied = dp && dp.allowed === false; const cur = { allowed: true, max_tokens: null, rpm_limit: 60 }; const dr = { allowed: !denied, max_tokens: N(dp?.max_tokens), rpm_limit: N(dp?.rpm_limit) ?? 60 };
      const draftMode = String(gr?.pii_mode ?? "redact");
      return { index, ref: r.ref ?? null, model: String(r.model), application_id: r.application_id ?? null, verdict: denied ? "newly_denied" : "allowed_both", changes: [...(dr.max_tokens !== cur.max_tokens ? ["max_tokens"] : []), ...(pii && draftMode !== "redact" ? ["pii"] : [])], current: cur, draft: dr, pii: { current: { mode: "redact", findings: pii, outcome: pii ? "redacted" : "pass" }, draft: { mode: draftMode, findings: pii, outcome: pii ? (draftMode === "block" ? "blocked" : draftMode === "off" ? "unprotected" : "redacted") : "pass" } }, reasons_draft: denied ? ["model not allowed by draft policy"] : [] };
    });
    const summary = { allowed_both: 0, denied_both: 0, newly_denied: 0, newly_allowed: 0, limits_changed: results.filter((x) => x.changes.includes("max_tokens")).length, pii_changed: results.filter((x) => x.changes.includes("pii")).length, unchanged: results.filter((x) => !x.changes.length).length };
    results.forEach((x) => { if (x.verdict in summary) summary[x.verdict as keyof typeof summary]++; });
    return json({ tenant_id: t, evaluated: results.length, upstream_calls: 0, summary, warnings: [], results });
  }
  if (is("POST", "/admin/config/drafts")) {
    const d = { id: rid("drf"), tenant_id: t, kind: String(body.kind), resource_id: (body.resource_id as string) ?? rid("new"), content: body.content, status: "draft", rollout: null, reason: String(body.reason ?? ""), created_by: "admin", published_by: null, created_at: iso(Date.now()), updated_at: iso(Date.now()), published_at: null };
    drafts.unshift(d); return json(d, 201);
  }
  if (is("GET", "/admin/config/drafts")) { const st = q.get("status"); return json({ items: drafts.filter((d) => !st || d.status === st), next_cursor: null }); }
  if (is("GET", "/admin/config/drafts/*")) {
    const d = drafts.find((x) => x.id === seg[4]); if (!d) return err(404, "not_found", "Draft not found");
    const live = latestOf(String(d.kind), String(d.resource_id))?.content ?? null;
    return json({ ...d, diff_vs_live: diffDocs(live, d.content as Rec) });
  }
  if (is("POST", "/admin/config/drafts/*/publish")) {
    const d = drafts.find((x) => x.id === seg[4]); if (!d) return err(404, "not_found", "Draft not found");
    if (d.status !== "draft") return err(400, "invalid_request", `draft is ${d.status}, only a 'draft' can be published`);
    const mode = String(body.mode ?? "immediate");
    if (mode === "immediate") {
      const prev = latestOf(String(d.kind), String(d.resource_id)); const nv = mkV(String(d.kind), String(d.resource_id), (prev?.version ?? 0) + 1, "publish", d.content as Rec, 0, String(body.reason || d.reason || ""));
      versions.push(nv); d.status = "published"; d.published_at = iso(Date.now()); d.published_by = "admin";
      return json({ status: "published", draft_id: d.id, version: outV(nv) });
    }
    if (d.kind !== "policy") return err(400, "invalid_request", "staged / scheduled activation is supported for policies only");
    if (mode === "staged") { if (!(body.apps as string[] | undefined)?.length && body.percent == null) return err(400, "invalid_request", "staged rollout needs 'apps' and/or 'percent'"); d.rollout = { mode: "staged", apps: body.apps ?? [], percent: body.percent ?? null }; d.status = "staged"; }
    else { if (!body.activate_at) return err(400, "invalid_request", "scheduled rollout needs 'activate_at'"); d.rollout = { mode: "scheduled", activate_at: body.activate_at }; d.status = "scheduled"; }
    d.published_by = "admin"; return json(d);
  }
  if (is("POST", "/admin/config/drafts/*/promote")) {
    const d = drafts.find((x) => x.id === seg[4]); if (!d) return err(404, "not_found", "Draft not found");
    if (!["staged", "scheduled"].includes(String(d.status))) return err(400, "invalid_request", `draft is ${d.status}; only staged/scheduled rollouts can be promoted`);
    const prev = latestOf(String(d.kind), String(d.resource_id)); const nv = mkV(String(d.kind), String(d.resource_id), (prev?.version ?? 0) + 1, "promote", d.content as Rec, 0); versions.push(nv); d.status = "published";
    return json({ status: "published", draft_id: d.id, version: outV(nv) });
  }
  if (is("POST", "/admin/config/drafts/*/abort")) { const d = drafts.find((x) => x.id === seg[4]); if (!d) return err(404, "not_found", "Draft not found"); if (!["staged", "scheduled"].includes(String(d.status))) return err(400, "invalid_request", `draft is ${d.status}; nothing to abort`); d.status = "aborted"; return json({ status: "aborted", draft_id: d.id }); }
  if (is("DELETE", "/admin/config/drafts/*")) { const d = drafts.find((x) => x.id === seg[4]); if (!d) return err(404, "not_found", "Draft not found"); if (d.status !== "draft") return err(400, "invalid_request", "only unpublished drafts can be discarded (use abort for rollouts)"); d.status = "discarded"; return json({ ok: true }); }
  return null;
}

// ------------------------------------------------------------------ billing + alerts
const costTags: Rec[] = [{ id: "acme:salesforce-crm", tenant_id: "acme", application_id: "salesforce-crm", tag: "sales", use_case: "crm-assist", updated_at: iso(NOW - 9 * DAY) }];
const reconRuns: Rec[] = [];
const rules: Rec[] = [
  { id: "alr_demo_err", tenant_id: "acme", name: "acme error rate above 10% (15 min)", enabled: true, type: "error_rate", threshold: 10, comparator: "gt", window_minutes: 15, severity: "warning", cooldown_minutes: 60, budget_usd: null, period: "day", min_requests: 5, sink: null, unit: "%", created_at: iso(NOW - 30 * DAY), updated_at: iso(NOW - 30 * DAY) },
  { id: "alr_demo_spend", tenant_id: "acme", name: "acme daily spend above 80% of budget", enabled: true, type: "spend_pct", threshold: 80, comparator: "gt", window_minutes: 60, severity: "critical", cooldown_minutes: 120, budget_usd: 200, period: "day", min_requests: 5, sink: { kind: "slack", url: "https://hooks.slack.com/…" }, unit: "%", created_at: iso(NOW - 20 * DAY), updated_at: iso(NOW - 20 * DAY) },
];
const alertEvents: Rec[] = [
  { id: "ale_1", rule_id: "alr_demo_spend", rule_name: "acme daily spend above 80% of budget", tenant_id: "acme", state: "firing", value: 85.7, threshold: 80, severity: "critical", fired_at: iso(NOW - 2 * 3600_000), delivered: true },
  { id: "ale_2", rule_id: "alr_demo_spend", rule_name: "acme daily spend above 80% of budget", tenant_id: "acme", state: "resolved", value: 41.2, threshold: 80, severity: "critical", fired_at: iso(NOW - DAY), delivered: true },
];
function dailyCost(i: number) { return +(18 + Math.sin(i / 2.2) * 5 + i * 0.55).toFixed(4); }
function mockBilling(method: string, p: string, q: URLSearchParams, body: Rec, tid: string | null, raw: unknown): Response | null {
  const is = (m: string, pat: string) => method === m && new RegExp("^" + pat.replace(/\*/g, "[^/]+") + "$").test(p);
  const seg = p.split("/");
  const t = tid ?? q.get("tenant_id") ?? null;
  const period = q.get("period") ?? new Date().toISOString().slice(0, 7);
  const showback = () => {
    const gb = q.get("group_by") ?? "application", mk = Number(q.get("markup_pct") ?? 0);
    const rows = D.logs.filter((l) => !t || l.tenant_id === t).reduce<Map<string, { requests: number; input_tokens: number; output_tokens: number; cost_usd: number }>>((m, l) => {
      const key = gb === "tenant" ? l.tenant_id : gb === "model" ? l.model_alias : gb === "provider" ? (l.provider ?? "none") : gb === "api_key" ? (l.api_key_id ?? "none") : gb === "tag" ? (costTags.find((c) => c.application_id === l.application_id)?.tag as string ?? "untagged") : gb === "use_case" ? (costTags.find((c) => c.application_id === l.application_id)?.use_case as string ?? "untagged") : `${l.tenant_id}/${l.application_id ?? "none"}`;
      const a = m.get(key) ?? { requests: 0, input_tokens: 0, output_tokens: 0, cost_usd: 0 }; a.requests++; a.input_tokens += l.input_tokens; a.output_tokens += l.output_tokens; a.cost_usd += l.cost_usd; m.set(key, a); return m;
    }, new Map());
    const total = [...rows.values()].reduce((s, r) => s + r.cost_usd, 0);
    const list = [...rows.entries()].sort((a, b) => b[1].cost_usd - a[1].cost_usd).map(([key, a]) => ({ key, ...a, cost_usd: +a.cost_usd.toFixed(6), markup_pct: mk, charge_usd: +(a.cost_usd * (1 + mk / 100)).toFixed(6), share_pct: total ? +((a.cost_usd / total) * 100).toFixed(2) : 0 }));
    const sum = (f: (r: (typeof list)[number]) => number) => list.reduce((s, r) => s + f(r), 0);
    return { period, tenant_id: t, group_by: gb, markup_pct: mk, totals: { requests: sum((r) => r.requests), input_tokens: sum((r) => r.input_tokens), output_tokens: sum((r) => r.output_tokens), cost_usd: +total.toFixed(6), charge_usd: +(total * (1 + mk / 100)).toFixed(6) }, rows: list, note: "cost_usd is gateway-recorded cost; charge_usd = cost_usd * (1 + markup_pct/100)." };
  };
  if (is("GET", "/admin/billing/showback")) return json(showback());
  if (is("GET", "/admin/billing/showback/export")) {
    const r = showback(); const fmt = q.get("format") ?? "csv";
    if (fmt === "json") return json(r, 200, { "content-disposition": `attachment; filename="showback-${period}.json"` });
    const csv = ["key,requests,input_tokens,output_tokens,cost_usd,markup_pct,charge_usd,share_pct", ...r.rows.map((x) => [x.key, x.requests, x.input_tokens, x.output_tokens, x.cost_usd, x.markup_pct, x.charge_usd, x.share_pct].join(","))].join("\n");
    return new Response(csv, { status: 200, headers: { "content-type": "text/csv; charset=utf-8", "content-disposition": `attachment; filename="showback-${period}-${r.group_by}.csv"` } });
  }
  if (is("GET", "/admin/billing/cost-tags")) return json({ items: costTags.filter((c) => !t || c.tenant_id === t) });
  if (is("PUT", "/admin/billing/cost-tags")) {
    if (!body.tag && !body.use_case) return err(400, "invalid_request", "tag or use_case is required");
    const row = { id: `${t ?? "acme"}:${body.application_id}`, tenant_id: t ?? "acme", application_id: String(body.application_id), tag: (body.tag as string) ?? null, use_case: (body.use_case as string) ?? null, updated_at: iso(Date.now()) };
    const i = costTags.findIndex((c) => c.id === row.id); if (i >= 0) costTags[i] = row; else costTags.push(row); return json(row);
  }
  if (is("DELETE", "/admin/billing/cost-tags/*")) { const i = costTags.findIndex((c) => c.application_id === seg[4]); if (i < 0) return err(404, "not_found", "Cost tag not found"); costTags.splice(i, 1); return json({ ok: true }); }
  if (is("GET", "/admin/billing/trends")) {
    const days = Number(q.get("days") ?? 30); const today = new Date();
    const series = Array.from({ length: days }, (_, i) => ({ key: new Date(today.getTime() - (days - 1 - i) * DAY).toISOString().slice(0, 10), cost_usd: dailyCost(i), requests: 300 + i * 9 }));
    const mtd = +series.filter((s) => s.key.startsWith(today.toISOString().slice(0, 7))).reduce((a, s) => a + s.cost_usd, 0).toFixed(4);
    const dim = new Date(today.getFullYear(), today.getMonth() + 1, 0).getDate(), rem = dim - today.getDate() + 1; const avg = series.slice(-7).reduce((a, s) => a + s.cost_usd, 0) / 7;
    const proj = +(mtd + avg * rem).toFixed(4); const budget = Number(q.get("monthly_budget_usd")) || 6200;
    return json({
      as_of: today.toISOString().slice(0, 10), tenant_id: t, granularity: q.get("granularity") ?? "day", series, total_usd: +series.reduce((a, s) => a + s.cost_usd, 0).toFixed(4),
      movers: { window_days: 7, by_application: [{ key: "salesforce-crm", current_usd: 98.2, previous_usd: 71.9, delta_usd: 26.3, delta_pct: 36.58, note: "" }, { key: "acme-docs", current_usd: 22.1, previous_usd: 27.4, delta_usd: -5.3, delta_pct: -19.34, note: "" }], by_model: [{ key: "sonnet", current_usd: 81.5, previous_usd: 60.2, delta_usd: 21.3, delta_pct: 35.38, note: "" }, { key: "fast", current_usd: 38.8, previous_usd: 39.1, delta_usd: -0.3, delta_pct: -0.77, note: "" }] },
      forecast: { status: "ok", estimate: true, method: q.get("method") ?? "linear", label: "ESTIMATE: simple trailing-trend projection; not a billing figure", month: today.toISOString().slice(0, 7), spent_month_to_date_usd: mtd, days_in_month: dim, days_remaining_incl_today: rem, fit_days: 14, projected_month_end_usd: proj, low_usd: +(proj * 0.9).toFixed(4), high_usd: +(proj * 1.12).toFixed(4), band: "approx. 95% interval from residual std dev (independence assumed)", daily_avg_trailing_usd: +avg.toFixed(4) },
      budget_burn: { budget_usd: budget, spent_usd: mtd, pct_used: +((mtd / budget) * 100).toFixed(2), will_exceed_budget: proj > budget, label: "burn projection from the trailing 7-day average (estimate)" },
    });
  }
  if (is("POST", "/admin/billing/reconciliations")) {
    const b = body as Rec; let lines = (b.lines as Rec[] | undefined) ?? [];
    if (!lines.length && typeof b.csv === "string") lines = String(b.csv).trim().split("\n").slice(1).map((ln) => { const [date, provider, model, input_tokens, output_tokens, cost_usd] = ln.split(","); return { date, provider, model, input_tokens: Number(input_tokens), output_tokens: Number(output_tokens), cost_usd: Number(cost_usd) }; });
    if (!lines.length && typeof raw === "string") lines = raw.trim().split("\n").slice(1).map((ln) => { const [date, provider, model, input_tokens, output_tokens, cost_usd] = ln.split(","); return { date, provider, model, input_tokens: Number(input_tokens), output_tokens: Number(output_tokens), cost_usd: Number(cost_usd) }; });
    if (!lines.length) return err(400, "invalid_request", "JSON body needs a 'lines' array (or a 'csv' string)");
    const tol = Number(b.tolerance_pct ?? 2);
    const out = lines.map((l, i) => { const inv = Number(l.cost_usd); const gw = +(inv * (i % 3 === 1 ? 1.08 : i % 4 === 3 ? 0 : 1.005)).toFixed(6); const missing = i % 4 === 3; const cp = inv ? +(((gw - inv) / inv) * 100).toFixed(2) : null; return { date: String(l.date), provider: String(l.provider), model: String(l.model), invoice_cost_usd: inv, gateway_cost_usd: missing ? null : gw, invoice_tokens: Number(l.input_tokens) + Number(l.output_tokens), gateway_tokens: missing ? null : Number(l.input_tokens) + Number(l.output_tokens), gateway_requests: missing ? 0 : 20 + i, status: missing ? "missing_in_gateway" : Math.abs(cp ?? 0) <= tol ? "match" : "variance", cost_variance_usd: missing ? -inv : +(gw - inv).toFixed(6), cost_variance_pct: missing ? -100 : cp, token_variance_pct: missing ? -100 : 0 }; });
    const invT = +out.reduce((s, l) => s + (l.invoice_cost_usd ?? 0), 0).toFixed(6), gwT = +out.reduce((s, l) => s + (l.gateway_cost_usd ?? 0), 0).toFixed(6), v = +(gwT - invT).toFixed(6), vp = invT ? +((v / invT) * 100).toFixed(2) : null;
    const counts = { match: 0, variance: 0, missing_in_gateway: 0, missing_in_invoice: 0, lines: out.length } as Record<string, number>; out.forEach((l) => { counts[l.status]++; });
    const run = { id: rid("rec"), tenant_id: t, providers: [...new Set(out.map((l) => l.provider))], source: "json", period: { from: out[0].date, to: out[out.length - 1].date }, created_at: iso(Date.now()), variance_convention: "gateway minus invoice (negative = gateway recorded less)", tolerance_pct: tol, totals: { invoice_cost_usd: invT, gateway_cost_usd: gwT, variance_usd: v, variance_pct: vp, within_tolerance: vp === null ? gwT === 0 : Math.abs(vp) <= tol }, counts, lines: out };
    reconRuns.unshift(run); return json(run, 201);
  }
  if (is("GET", "/admin/billing/reconciliations")) return json({ items: reconRuns.map((r) => ({ id: r.id, created_at: r.created_at, provider: (r.providers as string[]).join(","), summary: r.totals })) });
  if (is("GET", "/admin/billing/reconciliations/*")) { const r = reconRuns.find((x) => x.id === seg[4]); return r ? json(r) : err(404, "not_found", "Reconciliation run not found"); }
  // alerts
  if (is("GET", "/admin/alerts/rules")) return json({ items: rules });
  if (is("POST", "/admin/alerts/rules")) {
    if (!body.name || !body.type || typeof body.threshold !== "number") return err(422, "invalid_request", "name, type and threshold are required");
    const sink = body.sink as { kind: string; url: string } | null | undefined;
    const r = { id: rid("alr"), tenant_id: t ?? "acme", name: String(body.name), enabled: body.enabled !== false, type: body.type, threshold: body.threshold, comparator: body.comparator ?? "gt", window_minutes: N(body.window_minutes) ?? 60, severity: body.severity ?? "warning", cooldown_minutes: N(body.cooldown_minutes) ?? 60, budget_usd: N(body.budget_usd), period: body.period ?? "day", min_requests: N(body.min_requests) ?? 5, sink: sink ? { kind: sink.kind, url: sink.url.replace(/^(https?:\/\/[^/]+).*$/, "$1/…") } : null, unit: { spend_pct: "%", error_rate: "%", p95_latency: "ms", breaker_open: "targets", denials: "requests" }[String(body.type)] ?? "", created_at: iso(Date.now()), updated_at: iso(Date.now()) };
    rules.push(r); return json(r, 201);
  }
  if (is("PUT", "/admin/alerts/rules/*")) { const i = rules.findIndex((r) => r.id === seg[4]); if (i < 0) return err(404, "not_found", "Alert rule not found"); rules[i] = { ...rules[i], ...body, sink: body.sink ? { kind: (body.sink as Rec).kind, url: String((body.sink as Rec).url).replace(/^(https?:\/\/[^/]+).*$/, "$1/…") } : null, updated_at: iso(Date.now()) }; return json(rules[i]); }
  if (is("DELETE", "/admin/alerts/rules/*")) { const i = rules.findIndex((r) => r.id === seg[4]); if (i < 0) return err(404, "not_found", "Alert rule not found"); rules.splice(i, 1); return json({ ok: true }); }
  if (is("GET", "/admin/alerts/history")) { const rr = q.get("rule_id"); return json({ items: alertEvents.filter((e) => !rr || e.rule_id === rr) }); }
  if (is("POST", "/admin/alerts/evaluate")) return json({ evaluated: rules.filter((r) => r.enabled).length, results: rules.filter((r) => r.enabled).map((r) => ({ rule_id: r.id, action: "ok", value: 3.2 })) });
  return null;
}

// ------------------------------------------------------------------ ops / HA
const backups: Rec[] = [{ name: "gateway-20261220T030000Z.zip", bytes: 482113, modified: iso(NOW - 2 * DAY) }, { name: "gateway-20261219T030000Z.zip", bytes: 479820, modified: iso(NOW - 3 * DAY) }];
const TABLES = ["admin_users", "applications", "api_keys", "audit_logs", "config_versions", "guardrail_policies", "limit_policies", "model_policies", "request_logs", "tenants"];
function verification() {
  const tables = Object.fromEntries(TABLES.map((t, i) => [t, { rows: i * 17 + 3, expected_rows: i * 17 + 3, checksum_ok: true }]));
  return { ok: true, archive_sha256: "ff7b900e6092d17f64a9576be048b8f16b8bb2d35a2e4a4f7a8a6f5cbdf01a61", integrity_ok: true, problems: [], total_rows: Object.values(tables).reduce((s, x) => s + (x.rows ?? 0), 0), tables, restore_test: { ok: true, dialect: "sqlite", restored_tables: TABLES.length }, live_vs_archive_rows: {} };
}
function mockHa(method: string, p: string): Response | null {
  const is = (m: string, pat: string) => method === m && new RegExp("^" + pat.replace(/\*/g, "[^/]+") + "$").test(p);
  if (is("GET", "/admin/ha/status")) return json({ draining: false, kv: { mode: "primary", degraded: false, fallback_enabled: false }, replica: { configured: false } });
  if (is("GET", "/admin/ha/backups")) return json({ items: backups });
  if (is("POST", "/admin/ha/backup")) {
    const name = `gateway-${new Date().toISOString().replace(/[-:]/g, "").slice(0, 15)}Z.zip`; backups.unshift({ name, bytes: 484002, modified: iso(Date.now()) });
    return json({ name, path: `/tmp/gateway-backups/${name}`, bytes: 484002, archive_sha256: "13279ee68bf301c259bc0c55b81972f21c60f5bf63555a7f64aed3f2a3ab5681", dialect: "sqlite", rows: Object.fromEntries(TABLES.map((t, i) => [t, i * 17 + 3])), verification: verification(), note: "Archive holds hashed/encrypted secrets as stored. On serverless hosts the backup dir is ephemeral: download it immediately." }, 201);
  }
  if (is("POST", "/admin/ha/verify")) return json(verification());
  if (is("GET", "/admin/ha/backups/*/download")) return new Response("PK demo archive (demo mode)", { status: 200, headers: { "content-type": "application/zip", "x-archive-sha256": "demo" } });
  return null;
}

export function mockOps(method: string, p: string, q: URLSearchParams, body: Rec, scope: string | null, rawText?: string): Response | null {
  const tid = scope;
  if (p === "/metrics") return new Response("# HELP gateway_requests_total Total requests (demo mode)\n# TYPE gateway_requests_total counter\ngateway_requests_total{status=\"success\"} 1840\n", { status: 200, headers: { "content-type": "text/plain; version=0.0.4" } });
  if (p.startsWith("/admin/limits")) return mockLimits(method, p, q, body, tid);
  if (p.startsWith("/admin/tools") || p.startsWith("/v1/tools/approvals")) return mockTools(method, p, q, body, tid);
  if (p.startsWith("/v1/rag")) return mockRag(method, p, body);
  if (p.startsWith("/admin/byok") || p.startsWith("/admin/secrets")) return mockSecrets(method, p, body, tid);
  if (p.startsWith("/admin/governance")) return mockGov(method, p, q, body, tid);
  if (p.startsWith("/admin/config")) return mockConfig(method, p, q, body, tid);
  if (p.startsWith("/admin/billing") || p.startsWith("/admin/alerts")) return mockBilling(method, p, q, body, tid, rawText);
  if (p.startsWith("/admin/ha")) return mockHa(method, p);
  return null;
}
