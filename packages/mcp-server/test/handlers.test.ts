import { describe, it, expect, vi } from "vitest";
import { GatewayTools } from "../src/handlers.js";

const json = (b: unknown, s = 200) => new Response(JSON.stringify(b), { status: s });
const mk = (f: any) => new GatewayTools({ baseUrl: "http://gw/", apiKey: "sk-gw-SECRET", fetch: f });

describe("GatewayTools", () => {
  it("chat builds request from prompt and formats output", async () => {
    const f = vi.fn(async () => json({ choices: [{ message: { content: "hello" } }], usage: { total_tokens: 5 },
      gateway: { provider: "openai", provider_model: "gpt", cost_usd: 0.001, request_id: "r1", pii_redactions: { EMAIL: 1 } } }));
    const r = await mk(f).chat({ model: "fast", prompt: "hi", pii_mode: "redact", max_tokens: 10 });
    const [url, init] = f.mock.calls[0] as any;
    expect(url).toBe("http://gw/v1/chat/completions");
    expect(init.headers["X-API-Key"]).toBe("sk-gw-SECRET");
    const body = JSON.parse(init.body);
    expect(body.messages).toEqual([{ role: "user", content: "hi" }]);
    expect(body.gateway).toEqual({ pii_mode: "redact" });
    expect(r.isError).toBeUndefined();
    expect(r.content[0].text).toContain("hello");
    expect(r.content[0].text).toContain("request_id=r1");
  });
  it("chat requires prompt or messages", async () => {
    const r = await mk(vi.fn()).chat({ model: "fast" });
    expect(r.isError).toBe(true);
  });
  it("lists models", async () => {
    const f = vi.fn(async () => json({ data: [{ id: "fast", owned_by: "openai", gateway: { kind: "model", context_window: 8000, capabilities: ["chat"] } }] }));
    const r = await mk(f).listModels();
    expect(r.content[0].text).toContain("fast (openai");
  });
  it("redact preview posts to admin endpoint", async () => {
    const f = vi.fn(async () => json({ redacted_text: "[EMAIL_1]", findings: [], verdict: { action: "allow", reasons: [] } }));
    const r = await mk(f).redactPreview({ text: "a@b.com" });
    expect((f.mock.calls[0] as any)[0]).toBe("http://gw/admin/guardrails/test");
    expect(r.content[0].text).toContain("[EMAIL_1]");
  });
  it("surfaces error envelope without leaking key", async () => {
    const f = vi.fn(async () => json({ error: { message: "bad key sk-gw-SECRET", code: "invalid_api_key", request_id: "r9" } }, 401));
    const r = await mk(f).listModels();
    expect(r.isError).toBe(true);
    expect(r.content[0].text).toContain("invalid_api_key");
    expect(r.content[0].text).not.toContain("sk-gw-SECRET");
  });
});
