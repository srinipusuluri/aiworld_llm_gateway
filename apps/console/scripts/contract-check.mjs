#!/usr/bin/env node
// Contract check: exercises every gateway endpoint the console uses and validates shapes with the zod
// schemas in src/lib/schemas.ts. Run with Node >= 22.6 (type stripping):
//   GATEWAY_URL=http://localhost:8770 ADMIN_USERNAME=admin ADMIN_PASSWORD=... \
//     node --experimental-strip-types scripts/contract-check.mjs
// If CONSOLE_URL is set, the flow additionally goes through the console BFF (/api/session + /api/gw/*).
import * as S from "../src/lib/schemas.ts";
import * as O from "../src/lib/schemas-ops.ts";
import { z } from "zod";

const GW = (process.env.GATEWAY_URL || "http://localhost:8770").replace(/\/+$/, "");
const CONSOLE = (process.env.CONSOLE_URL || "").replace(/\/+$/, "");
const USER = process.env.ADMIN_USERNAME || "admin";
const PASS = process.env.ADMIN_PASSWORD || "";
let failures = 0, checks = 0;

function ok(name, extra = "") { checks++; console.log(`  ok   ${name}${extra ? " " + extra : ""}`); }
function fail(name, why) { checks++; failures++; console.log(`  FAIL ${name}: ${why}`); }
function validate(name, schema, data) {
  const r = schema.safeParse(data);
  if (r.success) ok(name); else fail(name, JSON.stringify(r.error.issues.slice(0, 4)));
  return r.success;
}

let token = null, cookie = null;
async function call(method, path, { body, query, tenant, raw } = {}) {
  const qs = new URLSearchParams(Object.entries(query || {}).filter(([, v]) => v !== undefined && v !== null && v !== "")).toString();
  const headers = {};
  if (body !== undefined) headers["content-type"] = "application/json";
  if (tenant) headers["x-gateway-tenant"] = tenant;
  let url;
  if (CONSOLE) { url = `${CONSOLE}/api/gw${path}`; if (cookie) headers.cookie = cookie; }
  else { url = `${GW}${path}`; if (token) headers.authorization = `Bearer ${token}`; }
  const res = await fetch(url + (qs ? `?${qs}` : ""), { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined });
  if (raw) return res;
  const text = await res.text();
  let json = null; try { json = JSON.parse(text); } catch { /* not json */ }
  return { status: res.status, json, text, headers: res.headers };
}

async function login() {
  if (CONSOLE) {
    const r = await fetch(`${CONSOLE}/api/session`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ username: USER, password: PASS }) });
    const sc = r.headers.getSetCookie?.() ?? [];
    cookie = sc.map((c) => c.split(";")[0]).join("; ");
    const j = await r.json();
    if (r.status !== 200 || !cookie) throw new Error(`console login failed ${r.status} ${JSON.stringify(j)}`);
    if (!sc.join(";").toLowerCase().includes("httponly")) fail("session cookie httpOnly", sc.join(";"));
    else ok("console /api/session login (httpOnly cookie)");
    if (JSON.stringify(j).includes("eyJ")) fail("token not leaked to browser", "JWT in /api/session body"); else ok("token not in /api/session body");
    return;
  }
  const r = await call("POST", "/auth/token", { body: { username: USER, password: PASS } });
  if (r.status !== 200) throw new Error(`login failed ${r.status} ${r.text}`);
  validate("POST /auth/token", S.TokenResponse, r.json);
  token = r.json.access_token;
}

async function get(name, path, schema, opts) {
  const r = await call("GET", path, opts);
  if (r.status !== 200) { fail(name, `HTTP ${r.status} ${r.text.slice(0, 200)}`); return null; }
  validate(name, schema, r.json);
  return r.json;
}

async function main() {
  console.log(`gateway=${GW} console=${CONSOLE || "(direct)"}`);
  await login();

  // Authenticated /ready carries the detail fields incl. mock_fallback_active; anonymous form is just {status}.
  const ready = await get("GET /ready", "/ready", S.ReadyStatusAdmin);
  if (ready) typeof ready.mock_fallback_active === "boolean" ? ok("ready.mock_fallback_active is boolean") : fail("ready.mock_fallback_active", "missing");
  const anon = await fetch(`${CONSOLE || GW}${CONSOLE ? "/api/gw" : ""}/ready`);
  if (!CONSOLE) { const aj = await anon.json(); validate("GET /ready (anonymous)", S.ReadyStatus, aj); Object.keys(aj).length === 1 ? ok("anonymous /ready is {status} only") : fail("anonymous /ready", JSON.stringify(aj)); }
  await get("GET /auth/me", "/auth/me", S.Identity);
  const tenants = await get("GET /admin/tenants", "/admin/tenants", S.page(S.Tenant), { query: { limit: 100 } });
  const tid = tenants?.items[0]?.id;
  if (!tid) throw new Error("no tenants (SEED_DEMO_DATA?)");
  await get("GET /admin/tenants/{id}", `/admin/tenants/${tid}`, S.Tenant);
  const apps = await get("GET /admin/tenants/{id}/applications", `/admin/tenants/${tid}/applications`, S.page(S.Application), { query: { limit: 100 } });
  const appId = apps?.items[0]?.id;
  await get("GET /admin/tenants/{id}/guardrails", `/admin/tenants/${tid}/guardrails`, S.GuardrailPolicy);
  await get("GET /admin/models", "/admin/models", (await import("zod")).z.array(S.ModelConfigOut));
  await get("GET /admin/routes", "/admin/routes", (await import("zod")).z.array(S.RouteAlias));
  await get("GET /admin/providers", "/admin/providers", (await import("zod")).z.array(S.ProviderStatus));
  const models = await get("GET /v1/models", "/v1/models", S.ModelList);
  await get("GET /admin/policies", "/admin/policies", S.page(S.ModelPolicy));
  await get("GET /admin/policies/effective", "/admin/policies/effective", S.EffectivePolicy, { query: { tenant_id: tid, application_id: appId, alias: models?.data[0]?.id } });
  await get("GET /admin/usage/summary (day)", "/admin/usage/summary", S.UsageSummary, { query: { group_by: "day", from: new Date(Date.now() - 14 * 864e5).toISOString() } });
  await get("GET /admin/usage/summary (model)", "/admin/usage/summary", S.UsageSummary, { query: { group_by: "model" } });
  await get("GET /admin/audit", "/admin/audit", S.page(S.AuditEvent), { query: { limit: 50 } });
  await get("GET /admin/audit?decision=deny", "/admin/audit", S.page(S.AuditEvent), { query: { decision: "deny", limit: 5 } });
  await get("GET /admin/api-keys", "/admin/api-keys", S.page(S.ApiKeyOut), { query: { status: "active" } });

  // ---- create tenant (idempotent id) + application + key ----
  const suffix = Math.random().toString(36).slice(2, 8);
  let r = await call("POST", "/admin/tenants", { body: { id: `cc-${suffix}`, name: `Contract ${suffix}` } });
  if (r.status === 201) validate("POST /admin/tenants", S.Tenant, r.json); else fail("POST /admin/tenants", `${r.status} ${r.text.slice(0, 200)}`);
  const newTenant = r.json?.id ?? tid;
  r = await call("POST", `/admin/tenants/${newTenant}/applications`, { body: { name: "cc-app", allowed_models: [] }, tenant: newTenant });
  if (r.status === 201) validate("POST applications", S.Application, r.json); else fail("POST applications", `${r.status} ${r.text.slice(0, 200)}`);
  const newApp = r.json?.id;
  if (newApp) {
    r = await call("PATCH", `/admin/applications/${newApp}`, { body: { locked_models: true }, tenant: newTenant });
    r.status === 200 && r.json.locked_models === true ? validate("PATCH applications locked_models", S.Application, r.json) : fail("PATCH locked_models", `${r.status} ${r.text.slice(0, 200)}`);
  }
  r = await call("POST", "/admin/api-keys", { body: { name: "cc-key", application_id: newApp, tenant_id: newTenant, roles: ["app"], expires_in_days: 30 } });
  let keyId = null, secret = null;
  if (r.status === 201 && validate("POST /admin/api-keys", S.ApiKeyCreated, r.json)) { keyId = r.json.key.id; secret = r.json.secret; } else fail("POST /admin/api-keys", `${r.status} ${r.text.slice(0, 200)}`);
  const list = await call("GET", "/admin/api-keys", { tenant: newTenant, query: { tenant_id: newTenant } });
  if (JSON.stringify(list.json).includes(secret ?? "\u0000")) fail("secret only on create", "secret appears in list"); else ok("secret not present in key list");
  if (keyId) {
    await get("GET /admin/api-keys/{id}/usage", `/admin/api-keys/${keyId}/usage`, S.UsageSummary, { query: { days: 7 } });
    r = await call("POST", `/admin/api-keys/${keyId}/rotate`);
    if (r.status === 200) validate("POST rotate", S.ApiKeyCreated, r.json); else fail("POST rotate", `${r.status} ${r.text.slice(0, 200)}`);
    r = await call("DELETE", `/admin/api-keys/${keyId}`);
    if (r.status === 200) validate("DELETE api-key (revoke)", S.ApiKeyOut, r.json); else fail("DELETE api-key", `${r.status} ${r.text.slice(0, 200)}`);
  }

  // ---- policies CRUD (body shape from policies/page.tsx) ----
  for (const g of ["application", "provider", "api_key"]) await get(`GET usage group_by=${g}`, "/admin/usage/summary", S.UsageSummary, { query: { group_by: g } });
  const pbody = { tenant_id: newTenant, application_id: null, model_alias: "*", allowed: true, max_tokens: 256, daily_token_budget: null, daily_cost_budget_usd: null, rpm_limit: 30 };
  r = await call("POST", "/admin/policies", { body: pbody });
  if (r.status === 201 && validate("POST /admin/policies", S.ModelPolicy, r.json)) {
    const pid = r.json.id;
    r = await call("PUT", `/admin/policies/${pid}`, { body: { ...pbody, allowed: false } });
    r.status === 200 ? validate("PUT /admin/policies/{id}", S.ModelPolicy, r.json) : fail("PUT policy", `${r.status} ${r.text.slice(0, 200)}`);
    await get("GET /admin/policies?tenant_id", "/admin/policies", S.page(S.ModelPolicy), { query: { tenant_id: newTenant } });
    r = await call("DELETE", `/admin/policies/${pid}`);
    r.status === 200 ? ok("DELETE /admin/policies/{id}") : fail("DELETE policy", `${r.status} ${r.text.slice(0, 200)}`);
  } else fail("POST /admin/policies", `${r.status} ${r.text.slice(0, 200)}`);
  // locked policy: platform_admin may create one; floor field round-trips on guardrails
  r = await call("POST", "/admin/policies", { body: { ...pbody, model_alias: "locked-x", locked: true } });
  if (r.status === 201 && validate("POST /admin/policies (locked)", S.ModelPolicy, r.json) && r.json.locked === true) {
    ok("policy locked=true persisted"); await call("DELETE", `/admin/policies/${r.json.id}`);
  } else fail("POST locked policy", `${r.status} ${r.text.slice(0, 200)}`);
  // ---- guardrail policy PUT (body spread from GET, as the tenant page does) ----
  const gp = await call("GET", `/admin/tenants/${newTenant}/guardrails`, { tenant: newTenant });
  if (gp.status === 200) {
    r = await call("PUT", `/admin/tenants/${newTenant}/guardrails`, { body: { ...gp.json, blocked_terms: ["secretword"], min_pii_mode: "redact", pii_mode: "off" }, tenant: newTenant });
    if (r.status === 200 && validate("PUT guardrails", S.GuardrailPolicy, r.json)) {
      r.json.min_pii_mode === "redact" && r.json.pii_mode !== "off" ? ok("min_pii_mode floor enforced", `pii_mode=${r.json.pii_mode}`) : fail("min_pii_mode floor", JSON.stringify(r.json));
    } else fail("PUT guardrails", `${r.status} ${r.text.slice(0, 200)}`);
  } else fail("GET guardrails (new tenant)", `${gp.status} ${gp.text.slice(0, 200)}`);

  // ---- guardrails test ----
  r = await call("POST", "/admin/guardrails/test", { body: { text: "mail jane.doe@example.com", tenant_id: tid }, tenant: tid });
  if (r.status === 200 && validate("POST /admin/guardrails/test", S.GuardrailTestResult, r.json)) {
    if (r.json.findings.length < 1 || r.json.redacted_text.includes("jane.doe@example.com")) fail("guardrails redacts email", r.text);
    else ok("guardrails redacts email");
  } else if (r.status !== 200) fail("guardrails/test", `${r.status} ${r.text.slice(0, 200)}`);

  // ---- chat: non-stream ----
  const alias = models?.data.find((m) => m.gateway.kind === "route")?.id ?? models?.data[0]?.id;
  const prompt = "Draft a reply to jane.doe@example.com and mention her number 415-555-0199.";
  const chatBody = { model: alias, messages: [{ role: "system", content: "Be brief." }, { role: "user", content: prompt }], max_tokens: 64, gateway: { cache: false, fallback: true } };
  r = await call("POST", "/v1/chat/completions", { body: chatBody, tenant: tid });
  let chatRid = null;
  if (r.status === 200 && validate("POST /v1/chat/completions", S.ChatCompletionResponse, r.json)) {
    chatRid = r.json.gateway.request_id;
    const n = Object.values(r.json.gateway.pii_redactions).reduce((a, b) => a + b, 0);
    n > 0 ? ok("chat reports pii_redactions", JSON.stringify(r.json.gateway.pii_redactions)) : fail("chat reports pii_redactions", "none for email+phone prompt");
  } else if (r.status !== 200) fail("POST /v1/chat/completions", `${r.status} ${r.text.slice(0, 300)}`);

  // ---- chat: SSE (parser mirrors src/lib/playground.ts) ----
  const res = await call("POST", "/v1/chat/completions", { body: { ...chatBody, stream: true }, tenant: tid, raw: true });
  if (res.status !== 200) fail("SSE chat", `HTTP ${res.status} ${await res.text()}`);
  else {
    const ct = res.headers.get("content-type") || "";
    ct.includes("text/event-stream") ? ok("SSE content-type") : fail("SSE content-type", ct);
    const text = await res.text();
    let content = "", usage = null, gw = null, done = false, finish = null, err = null;
    for (const frame of text.split("\n\n")) for (const line of frame.split("\n")) {
      if (!line.startsWith("data:")) continue;
      const d = line.slice(5).trim(); if (!d) continue;
      if (d === "[DONE]") { done = true; continue; }
      const j = JSON.parse(d);
      if (j.error) err = j.error;
      const dc = j.choices?.[0]?.delta?.content; if (typeof dc === "string") content += dc;
      if (j.choices?.[0]?.finish_reason) finish = j.choices[0].finish_reason;
      if (j.usage) usage = j.usage; if (j.gateway) gw = j.gateway;
    }
    err ? fail("SSE no error event", JSON.stringify(err)) : ok("SSE no error event");
    content ? ok("SSE content deltas", `(${content.length} chars)`) : fail("SSE content deltas", "empty");
    done ? ok("SSE [DONE]") : fail("SSE [DONE]", "missing");
    finish ? ok("SSE finish_reason", finish) : fail("SSE finish_reason", "missing");
    usage ? ok("SSE final usage") : fail("SSE final usage", "missing");
    gw ? validate("SSE final gateway meta", S.GatewayMeta, gw) : fail("SSE final gateway meta", "missing");
  }

  // ---- logs ----
  const logs = await get("GET /admin/logs", "/admin/logs", S.page(S.RequestLog), { query: { limit: 50, tenant_id: tid } });
  await get("GET /admin/logs (filters)", "/admin/logs", S.page(S.RequestLog), { query: { status: "success", model: alias, from: new Date(Date.now() - 864e5).toISOString(), to: new Date(Date.now() + 60e3).toISOString(), limit: 5 } });
  if (chatRid) {
    if (logs?.items.some((l) => l.request_id === chatRid)) ok("chat request visible in logs");
    else fail("chat request visible in logs", `${chatRid} not in first page`);
    const d = await get("GET /admin/logs/{id}", `/admin/logs/${chatRid}`, S.RequestLogDetail, { tenant: tid });
    if (d) typeof d.client_request_id === "string" || d.client_request_id === null ? ok("log detail has client_request_id") : fail("client_request_id", "missing");
    if (d) (d.spans.length && d.attempts.length) ? ok("log detail has spans+attempts", `${d.spans.length}/${d.attempts.length}`) : fail("log detail has spans+attempts", "empty");
  }

  // ---- evals (F6) ----
  const evq = { tenant_id: tid };
  await get("GET /admin/evals/overview", "/admin/evals/overview", S.EvalOverview, { query: evq, tenant: tid });
  await get("GET /admin/evals/datasets", "/admin/evals/datasets", S.page(S.EvalDataset), { query: evq, tenant: tid });
  await get("GET /admin/evals/evals", "/admin/evals/evals", S.page(S.EvalDef), { query: evq, tenant: tid });
  const evRuns = await get("GET /admin/evals/runs", "/admin/evals/runs", S.page(S.EvalRun), { query: evq, tenant: tid });
  if (evRuns?.items.length) {
    const rid = evRuns.items[0].id;
    await get("GET /admin/evals/runs/{id}", `/admin/evals/runs/${rid}`, S.EvalRun, { tenant: tid });
    await get("GET /admin/evals/runs/{id}/results", `/admin/evals/runs/${rid}/results`, S.page(S.EvalResult), { query: { limit: 20 }, tenant: tid });
  }
  await get("GET /admin/evals/online/summary", "/admin/evals/online/summary", S.EvalOnlineSummary, { query: evq, tenant: tid });
  await get("GET /admin/evals/capture-policy", "/admin/evals/capture-policy", S.EvalCapturePolicy, { query: evq, tenant: tid });
  if (chatRid) await get("GET /admin/evals/logs/{id}", `/admin/evals/logs/${chatRid}`, S.EvalLogDetail, { tenant: tid });


  // ---- operations / governance endpoints (limits, tools, rag, byok, secrets, governance, config, billing, alerts, ha) ----
  const T = { tenant: tid };
  const getT = (name, path, schema, query) => get(name, path, schema, { query, tenant: tid });
  const callT = (m, path, body, query) => call(m, path, { body, query, tenant: tid });
  await getT("GET /admin/limits/policies", "/admin/limits/policies", z.object({ items: z.array(O.LimitPolicy) }));
  await getT("GET /admin/limits/effective", "/admin/limits/effective", O.EffectiveLimits);
  await getT("GET /admin/limits/usage", "/admin/limits/usage", O.UsageMeters);
  await getT("GET /admin/limits/pauses", "/admin/limits/pauses", z.array(O.PauseRecord));
  await getT("GET /admin/limits/status", "/admin/limits/status", O.LimitStatus);
  await getT("GET /admin/limits/runs/tripped", "/admin/limits/runs/tripped", z.array(O.TripRecord));
  await getT("GET /admin/limits/consumers/tripped", "/admin/limits/consumers/tripped", z.array(O.TripRecord));
  r = await call("POST", "/admin/limits/policies", { body: { tenant_id: newTenant, scope: "tenant", name: "cc limits", calls_per_minute: 999, soft_limit_pct: 80 } });
  if (r.status === 201 && validate("POST /admin/limits/policies", O.LimitPolicy, r.json)) {
    r = await call("PUT", `/admin/limits/policies/${r.json.id}`, { body: { tenant_id: newTenant, scope: "tenant", name: "cc limits 2", calls_per_minute: 500 } });
    r.status === 200 ? validate("PUT /admin/limits/policies/{id}", O.LimitPolicy, r.json) : fail("PUT limit policy", `${r.status} ${r.text.slice(0, 200)}`);
    const lp = await call("DELETE", `/admin/limits/policies/${r.json.id}`);
    lp.status === 200 ? validate("DELETE /admin/limits/policies/{id}", O.ok, lp.json) : fail("DELETE limit policy", `${lp.status}`);
  } else fail("POST /admin/limits/policies", `${r.status} ${r.text.slice(0, 200)}`);
  r = await callT("POST", "/admin/limits/pause", { kind: "tenant", target: tid, reason: "contract check" });
  if (r.status === 201) {
    validate("POST /admin/limits/pause", O.PauseRecord, r.json);
    r = await callT("POST", "/admin/limits/resume", { kind: "tenant", target: tid });
    r.status === 200 ? validate("POST /admin/limits/resume", O.ok, r.json) : fail("resume", `${r.status} ${r.text.slice(0, 200)}`);
  } else fail("POST /admin/limits/pause", `${r.status} ${r.text.slice(0, 200)}`);

  const Items = (s) => z.object({ items: z.array(s) });
  const tools = await getT("GET /admin/tools", "/admin/tools", Items(O.ToolRecord));
  await getT("GET /admin/tools/approvals", "/admin/tools/approvals", Items(O.Approval));
  await getT("GET /admin/tools/invocations", "/admin/tools/invocations", Items(O.Invocation));
  const tname = tools?.items.find((t) => t.name === "calculator")?.name ?? tools?.items[0]?.name;
  if (tname) {
    r = await callT("POST", `/admin/tools/${tname}/disable`);
    r.status === 200 ? validate("POST /admin/tools/{name}/disable", O.ToolRecord, r.json) : fail("tool disable", `${r.status} ${r.text.slice(0, 200)}`);
    r = await callT("POST", `/admin/tools/${tname}/enable`);
    r.status === 200 ? validate("POST /admin/tools/{name}/enable", O.ToolRecord, r.json) : fail("tool enable", `${r.status}`);
    r = await callT("PUT", `/admin/tools/${tname}/allow-list`, { allowed_roles: [], allowed_apps: [] });
    r.status === 200 ? validate("PUT /admin/tools/{name}/allow-list", O.ToolRecord, r.json) : fail("tool allow-list", `${r.status}`);
  }
  r = await callT("POST", "/v1/tools/create_support_case/invoke", { arguments: { customer_id: "c1", subject: "contract check" } });
  if (r.status === 202) {
    ok("approval-required tool returns 202");
    const ap = await call("GET", "/admin/tools/approvals", { query: { status: "pending" }, tenant: tid });
    const aid = ap.json?.items?.[0]?.id;
    if (aid) { r = await callT("POST", `/v1/tools/approvals/${aid}/deny`); [200, 403].includes(r.status) ? ok("approval deny endpoint reachable", String(r.status)) : fail("approval deny", `${r.status} ${r.text.slice(0, 200)}`); }
  } else fail("invoke approval tool", `${r.status} ${r.text.slice(0, 200)}`);

  const cols = await get("GET /v1/rag/collections", "/v1/rag/collections", O.RagCollections, { tenant: tid });
  r = await callT("POST", "/v1/rag/collections", { name: `cc-${suffix}`, description: "contract" });
  if (r.status === 201 && validate("POST /v1/rag/collections", O.RagCollection, r.json)) {
    const cid = r.json.id;
    r = await callT("POST", `/v1/rag/collections/${cid}/documents`, { title: "doc", text: "Refunds are issued within 30 days. Contact jane.doe@example.com." });
    r.status === 201 ? validate("POST rag document", O.RagDocument, r.json) : fail("POST rag document", `${r.status} ${r.text.slice(0, 200)}`);
    await get("GET rag documents", `/v1/rag/collections/${cid}/documents`, O.RagDocuments, { tenant: tid });
    r = await callT("POST", "/v1/rag/search", { collection: cid, query: "refunds", top_k: 2 });
    r.status === 200 ? validate("POST /v1/rag/search", O.RagSearch, r.json) : fail("rag search", `${r.status} ${r.text.slice(0, 200)}`);
    r = await callT("DELETE", `/v1/rag/collections/${cid}`);
    r.status === 200 ? ok("DELETE rag collection") : fail("DELETE rag collection", `${r.status}`);
  } else fail("POST /v1/rag/collections", `${r.status} ${r.text.slice(0, 200)}`);
  void cols;

  await getT("GET /admin/byok/keys", "/admin/byok/keys", z.array(O.ByokKey));
  r = await callT("PUT", "/admin/byok/keys/mistral", { api_key: "sk-contract-check-0123456789", label: "cc" });
  if (r.status === 200) {
    validate("PUT /admin/byok/keys/{provider}", O.ByokKey, r.json);
    JSON.stringify(r.json).includes("contract-check-0123") ? fail("byok write-only", "key echoed") : ok("byok key not echoed");
    r = await callT("PATCH", "/admin/byok/keys/mistral", { status: "disabled" });
    r.status === 200 ? validate("PATCH byok status", O.ByokKey, r.json) : fail("PATCH byok", `${r.status}`);
    r = await callT("DELETE", "/admin/byok/keys/mistral");
    r.status === 204 ? ok("DELETE byok key (204)") : fail("DELETE byok", `${r.status}`);
  } else if (r.status === 503) ok("BYOK disabled (GATEWAY_MASTER_KEY not set)", "skipped"); else fail("PUT byok", `${r.status} ${r.text.slice(0, 200)}`);
  await get("GET /admin/secrets/references", "/admin/secrets/references", z.array(O.SecretRef));
  r = await call("POST", "/admin/secrets/test-resolve", { body: { ref: "env:CONTRACT_CHECK_UNSET_VAR" } });
  r.status === 200 ? validate("POST /admin/secrets/test-resolve", O.ResolveResult, r.json) : fail("secrets test-resolve", `${r.status} ${r.text.slice(0, 200)}`);

  await getT("GET /admin/governance/policy", "/admin/governance/policy", O.GovPolicy);
  await get("GET /admin/governance/regions", "/admin/governance/regions", O.GovRegions);
  r = await callT("POST", "/admin/governance/purge", { dry_run: true });
  r.status === 200 ? validate("POST /admin/governance/purge (dry)", O.PurgeResult, r.json) : fail("purge dry run", `${r.status} ${r.text.slice(0, 200)}`);
  r = await callT("POST", "/admin/governance/erasure", { user_id: "cc-user", dry_run: true });
  r.status === 200 ? validate("POST /admin/governance/erasure (dry)", O.ErasureResult, r.json) : fail("erasure dry run", `${r.status} ${r.text.slice(0, 200)}`);
  r = await callT("POST", "/admin/governance/offboard", { tenant_id: tid, export: true, erase: true, confirm: "wrong" });
  r.status === 400 ? ok("offboard erase rejects wrong confirm") : fail("offboard confirm guard", `${r.status}`);
  r = await call("GET", "/admin/governance/export", { query: { format: "json" }, tenant: tid });
  r.status === 200 ? ok("GET /admin/governance/export") : fail("governance export", `${r.status}`);

  const vers = await getT("GET /admin/config/versions", "/admin/config/versions", z.object({ items: z.array(O.ConfigVersion) }), { limit: 50 });
  const v0 = vers?.items.find((v) => v.kind === "guardrails") ?? vers?.items[0];
  if (v0) {
    r = await call("GET", "/admin/config/diff", { query: { kind: v0.kind, resource_id: v0.resource_id }, tenant: tid });
    r.status === 200 ? validate("GET /admin/config/diff", O.ConfigDiff, r.json) : fail("config diff", `${r.status} ${r.text.slice(0, 200)}`);
    await get("GET /admin/config/versions/{id}", `/admin/config/versions/${v0.id}`, O.ConfigVersion, { tenant: tid });
  }
  const bundle = await getT("GET /admin/config/export", "/admin/config/export", O.ConfigBundle);
  if (bundle) {
    // JSON round-trips through JS change float formatting (200.0 -> 200), so the optional content_hash cannot verify; consoles drop it.
    const { content_hash: _h, ...bundleNoHash } = bundle; void _h;
    r = await callT("POST", "/admin/config/import", { bundle: bundleNoHash, dry_run: true });
    r.status === 200 ? validate("POST /admin/config/import (dry)", O.ImportResult, r.json) : fail("config import dry run", `${r.status} ${r.text.slice(0, 200)}`);
  }
  r = await callT("POST", "/admin/config/simulate", { draft: { policies: [{ model_alias: "*", max_tokens: 10 }], guardrails: { pii_mode: "block" } }, requests: [{ model: alias, text: "mail a@b.com", max_tokens: 50 }] });
  r.status === 200 ? validate("POST /admin/config/simulate", O.SimResult, r.json) : fail("simulate", `${r.status} ${r.text.slice(0, 200)}`);
  r = await callT("POST", "/admin/config/drafts", { kind: "guardrails", resource_id: tid, content: { ...(await call("GET", `/admin/tenants/${tid}/guardrails`, { tenant: tid })).json, blocked_terms: ["cc-draft"] }, reason: "contract" });
  if (r.status === 201 && validate("POST /admin/config/drafts", O.Draft, r.json)) {
    const did = r.json.id;
    await get("GET /admin/config/drafts/{id}", `/admin/config/drafts/${did}`, O.DraftDetail, { tenant: tid });
    await getT("GET /admin/config/drafts", "/admin/config/drafts", z.object({ items: z.array(O.Draft) }));
    r = await callT("DELETE", `/admin/config/drafts/${did}`);
    r.status === 200 ? ok("DELETE /admin/config/drafts/{id}") : fail("discard draft", `${r.status} ${r.text.slice(0, 200)}`);
  } else fail("POST /admin/config/drafts", `${r.status} ${r.text.slice(0, 200)}`);

  await getT("GET /admin/billing/showback", "/admin/billing/showback", O.Showback);
  r = await call("GET", "/admin/billing/showback/export", { query: { format: "csv" }, tenant: tid });
  r.status === 200 && (r.headers.get("content-type") || "").includes("text/csv") ? ok("GET showback/export csv") : fail("showback export", `${r.status}`);
  await getT("GET /admin/billing/cost-tags", "/admin/billing/cost-tags", O.CostTags);
  await getT("GET /admin/billing/trends", "/admin/billing/trends", O.Trends, { days: 30 });
  r = await callT("POST", "/admin/billing/reconciliations", { csv: "date,provider,model,input_tokens,output_tokens,cost_usd\n2026-01-01,mock,mock-echo,100,50,0.01\n", tolerance_pct: 2 });
  r.status === 201 ? validate("POST /admin/billing/reconciliations", O.Reconciliation, r.json) : fail("reconciliation", `${r.status} ${r.text.slice(0, 200)}`);
  await getT("GET /admin/billing/reconciliations", "/admin/billing/reconciliations", O.ReconRunList);
  await getT("GET /admin/alerts/rules", "/admin/alerts/rules", O.AlertRules);
  await getT("GET /admin/alerts/history", "/admin/alerts/history", O.AlertEvents);
  r = await call("POST", "/admin/alerts/rules", { body: { tenant_id: newTenant, name: "cc rule", type: "error_rate", threshold: 50 } });
  if (r.status === 201 && validate("POST /admin/alerts/rules", O.AlertRule, r.json)) {
    r = await call("DELETE", `/admin/alerts/rules/${r.json.id}`);
    r.status === 200 ? ok("DELETE /admin/alerts/rules/{id}") : fail("delete alert rule", `${r.status}`);
  } else fail("POST /admin/alerts/rules", `${r.status} ${r.text.slice(0, 200)}`);

  await get("GET /ready (detail)", "/ready", O.ReadyDetail);
  await get("GET /admin/ha/status", "/admin/ha/status", O.HaStatus);
  await get("GET /admin/ha/backups", "/admin/ha/backups", O.Backups);
  r = await call("POST", "/admin/ha/verify");
  r.status === 200 ? validate("POST /admin/ha/verify", O.Verification, r.json) : fail("ha verify", `${r.status} ${r.text.slice(0, 200)}`);
  r = await call("POST", "/admin/ha/backup");
  if (r.status === 201 && validate("POST /admin/ha/backup", O.BackupCreated, r.json)) {
    const dlr = await call("GET", `/admin/ha/backups/${r.json.name}/download`, { raw: true });
    dlr.status === 200 && (dlr.headers.get("content-type") || "").includes("zip") ? ok("GET backup download (zip)") : fail("backup download", String(dlr.status));
  } else fail("POST /admin/ha/backup", `${r.status} ${r.text.slice(0, 200)}`);
  const mt = await call("GET", "/metrics", { raw: true });
  mt.status === 200 && (await mt.text()).includes("# HELP") ? ok("GET /metrics (prometheus text)") : fail("GET /metrics", String(mt.status));
  void T;

  // ---- error envelope ----
  r = await call("GET", "/admin/logs/does-not-exist");
  r.status === 404 && S.ErrorEnvelope.safeParse(r.json).success ? ok("404 error envelope") : fail("404 error envelope", `${r.status} ${r.text.slice(0, 200)}`);
  r = await call("POST", "/admin/api-keys", { body: { name: "" } });
  [400, 422].includes(r.status) && (S.ErrorEnvelope.safeParse(r.json).success) ? ok("validation error envelope", String(r.status)) : fail("validation error envelope", `${r.status} ${r.text.slice(0, 200)}`);

  if (CONSOLE) {
    const bad = await fetch(`${CONSOLE}/api/gw/admin/tenants`);
    bad.status === 401 ? ok("BFF rejects unauthenticated") : fail("BFF rejects unauthenticated", String(bad.status));
    const deny = await call("GET", "/internal/secret");
    deny.status === 403 ? ok("BFF allow-list blocks /internal") : fail("BFF allow-list", String(deny.status));
  }
  console.log(`\n${checks - failures}/${checks} checks passed`);
  process.exit(failures ? 1 : 0);
}
main().catch((e) => { console.error("FATAL", e); process.exit(2); });
