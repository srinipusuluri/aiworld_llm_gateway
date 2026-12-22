export interface HandlerConfig { baseUrl: string; apiKey: string; fetch?: typeof fetch; timeoutMs?: number }
export type ToolResult = { [k: string]: unknown; content: { type: "text"; text: string }[]; isError?: boolean };

const ok = (text: string): ToolResult => ({ content: [{ type: "text", text }] });
const fail = (text: string): ToolResult => ({ content: [{ type: "text", text }], isError: true });

export class GatewayTools {
  private base: string; private key: string; private f: typeof fetch; private timeout: number;
  constructor(c: HandlerConfig) {
    this.base = c.baseUrl.replace(/\/+$/, "");
    this.key = c.apiKey;
    this.f = c.fetch ?? ((i, n) => globalThis.fetch(i, n));
    this.timeout = c.timeoutMs ?? 60_000;
  }

  private async call(method: string, path: string, body?: unknown): Promise<any> {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), this.timeout);
    try {
      const res = await this.f(this.base + path, {
        method, signal: ctrl.signal,
        headers: { "X-API-Key": this.key, "Content-Type": "application/json", Accept: "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      const text = await res.text();
      let j: any; try { j = JSON.parse(text); } catch { j = undefined; }
      if (!res.ok) {
        const e = j?.error;
        throw new Error(`Gateway error ${res.status} ${e?.code ?? "unknown_error"}: ${e?.message ?? text.slice(0, 200)}` +
          (e?.request_id ? ` (request_id ${e.request_id})` : ""));
      }
      return j;
    } catch (e: any) {
      if (e?.name === "AbortError") throw new Error(`Gateway request timed out after ${this.timeout}ms`);
      throw e;
    } finally { clearTimeout(t); }
  }

  private wrap(fn: () => Promise<string>): Promise<ToolResult> {
    return fn().then(ok, (e) => fail(String(e?.message ?? e).split(this.key).join("***")));
  }

  chat(a: { model: string; prompt?: string; messages?: { role: string; content: string }[]; temperature?: number; max_tokens?: number; pii_mode?: string }) {
    return this.wrap(async () => {
      const messages = a.messages?.length ? a.messages : a.prompt ? [{ role: "user", content: a.prompt }] : null;
      if (!messages) throw new Error("Provide either 'prompt' or 'messages'");
      const req: Record<string, unknown> = { model: a.model, messages, stream: false };
      if (a.temperature !== undefined) req.temperature = a.temperature;
      if (a.max_tokens !== undefined) req.max_tokens = a.max_tokens;
      if (a.pii_mode) req.gateway = { pii_mode: a.pii_mode };
      const r = await this.call("POST", "/v1/chat/completions", req);
      const msg = r.choices?.[0]?.message;
      const g = r.gateway ?? {};
      let out = msg?.content ?? "";
      if (msg?.tool_calls?.length) out += `\n[tool_calls (not executed): ${JSON.stringify(msg.tool_calls)}]`;
      const pii = g.pii_redactions && Object.keys(g.pii_redactions).length ? ` pii=${JSON.stringify(g.pii_redactions)}` : "";
      return `${out}\n\n--\nprovider=${g.provider} model=${g.provider_model} cost_usd=${g.cost_usd} tokens=${r.usage?.total_tokens} request_id=${g.request_id}${pii}`;
    });
  }

  listModels() {
    return this.wrap(async () => {
      const r = await this.call("GET", "/v1/models");
      const rows = (r.data ?? []).map((m: any) =>
        `${m.id} (${m.owned_by}, ${m.gateway?.kind ?? "model"}, ctx ${m.gateway?.context_window ?? "?"}, caps: ${(m.gateway?.capabilities ?? []).join(",")})`);
      return rows.join("\n") || "No models available";
    });
  }

  redactPreview(a: { text: string }) {
    return this.wrap(async () => {
      const r = await this.call("POST", "/admin/guardrails/test", { text: a.text });
      return JSON.stringify({ redacted_text: r.redacted_text, findings: r.findings, verdict: r.verdict }, null, 2);
    });
  }
}
