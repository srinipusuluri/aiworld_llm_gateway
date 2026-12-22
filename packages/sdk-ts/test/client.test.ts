import { describe, it, expect, vi } from "vitest";
import { GatewayClient, GatewayError } from "../src/index.js";

const json = (body: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });

function sse(parts: string[]) {
  const enc = new TextEncoder();
  return new Response(new ReadableStream({ start(c) { parts.forEach((p) => c.enqueue(enc.encode(p))); c.close(); } }),
    { status: 200, headers: { "content-type": "text/event-stream", "x-request-id": "req_s" } });
}
const req = { model: "fast", messages: [{ role: "user" as const, content: "hi" }] };

describe("GatewayClient", () => {
  it("chat sends X-API-Key and captures request id", async () => {
    const f = vi.fn(async () => json({ id: "chatcmpl-gw-1", choices: [], usage: {}, gateway: {} }, 200, { "x-request-id": "req_1" }));
    const c = new GatewayClient({ baseUrl: "http://gw/", apiKey: "sk-gw-x", fetch: f as any });
    const r = await c.chatWithMeta(req);
    expect(r.requestId).toBe("req_1");
    expect(c.lastRequestId).toBe("req_1");
    const [url, init] = f.mock.calls[0] as any;
    expect(url).toBe("http://gw/v1/chat/completions");
    expect(init.headers["X-API-Key"]).toBe("sk-gw-x");
    expect(JSON.parse(init.body).stream).toBe(false);
  });

  it("parses error envelope", async () => {
    const f = vi.fn(async () => json({ error: { message: "slow down", type: "rate_limit_error", code: "rate_limit_exceeded", param: null, request_id: "req_e" } }, 429, { "retry-after": "7" }));
    const c = new GatewayClient({ baseUrl: "http://gw", apiKey: "k", fetch: f as any });
    const e = await c.chat(req).catch((x) => x);
    expect(e).toBeInstanceOf(GatewayError);
    expect(e).toMatchObject({ status: 429, code: "rate_limit_exceeded", requestId: "req_e", retryAfter: 7 });
  });

  it("handles non-JSON error", async () => {
    const f = vi.fn(async () => new Response("boom", { status: 500 }));
    const c = new GatewayClient({ baseUrl: "http://gw", apiKey: "k", fetch: f as any });
    await expect(c.models()).rejects.toMatchObject({ status: 500, code: "unknown_error" });
  });

  it("models and simple", async () => {
    const f = vi.fn(async (u: string) => json(u.endsWith("/v1/models") ? { object: "list", data: [] } : { content: "x" }));
    const c = new GatewayClient({ baseUrl: "http://gw", apiKey: "k", fetch: f as any });
    expect((await c.models()).object).toBe("list");
    expect((await c.simple({ model: "fast", message: "hi" })).content).toBe("x");
    expect((f.mock.calls[1] as any)[0]).toBe("http://gw/v1/gateway/chat");
  });

  it("streams chunks split across reads and returns final meta", async () => {
    const c1 = { id: "a", object: "chat.completion.chunk", created: 1, model: "fast", choices: [{ index: 0, delta: { content: "He" }, finish_reason: null }] };
    const c2 = { ...c1, choices: [{ index: 0, delta: {}, finish_reason: "stop" }], usage: { prompt_tokens: 1, completion_tokens: 2, total_tokens: 3 }, gateway: { request_id: "req_g" } };
    const raw = `data: ${JSON.stringify(c1)}\n\ndata: ${JSON.stringify(c2)}\n\ndata: [DONE]\n\n`;
    const cut = 20;
    const f = vi.fn(async () => sse([raw.slice(0, cut), raw.slice(cut, 90), raw.slice(90)]));
    const c = new GatewayClient({ baseUrl: "http://gw", apiKey: "k", fetch: f as any });
    const it = c.stream(req);
    const got: any[] = [];
    let n = await it.next();
    while (!n.done) { got.push(n.value); n = await it.next(); }
    expect(got).toHaveLength(2);
    expect(n.value.usage?.total_tokens).toBe(3);
    expect(n.value.requestId).toBe("req_g");
    expect(JSON.parse((f.mock.calls[0] as any)[1].body).stream).toBe(true);
  });

  it("stream error before body throws GatewayError", async () => {
    const f = vi.fn(async () => json({ error: { message: "no", type: "auth", code: "invalid_api_key", param: null } }, 401));
    const c = new GatewayClient({ baseUrl: "http://gw", apiKey: "k", fetch: f as any });
    await expect((async () => { for await (const _ of c.stream(req)) { /* */ } })()).rejects.toMatchObject({ code: "invalid_api_key" });
  });

  it("times out via AbortController", async () => {
    const f = vi.fn((_u: string, init: any) => new Promise<Response>((_, rej) => init.signal.addEventListener("abort", () => rej(new Error("aborted")))));
    const c = new GatewayClient({ baseUrl: "http://gw", apiKey: "k", fetch: f as any, timeoutMs: 20 });
    await expect(c.chat(req)).rejects.toMatchObject({ code: "client_timeout" });
  });
});
