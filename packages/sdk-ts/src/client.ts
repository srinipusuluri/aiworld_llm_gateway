import { GatewayError, errorFromResponse } from "./errors.js";
import type {
  ChatCompletionRequest, ChatCompletionResponse, ChatCompletionChunk, ModelList,
  SimpleChatRequest, SimpleChatResponse, Usage, GatewayMeta, GuardrailTestResult,
} from "./types.js";

export interface ClientOptions { baseUrl: string; apiKey: string; fetch?: typeof fetch; timeoutMs?: number }
export interface RequestOptions { timeoutMs?: number; signal?: AbortSignal; headers?: Record<string, string> }
export interface ChatResult { data: ChatCompletionResponse; requestId: string | null }
export interface StreamFinal { usage?: Usage; gateway?: GatewayMeta; requestId: string | null }

export class GatewayClient {
  private readonly baseUrl: string;
  private readonly apiKey: string;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;
  lastRequestId: string | null = null;

  constructor(opts: ClientOptions) {
    if (!opts.baseUrl) throw new Error("baseUrl is required");
    if (!opts.apiKey) throw new Error("apiKey is required");
    this.baseUrl = opts.baseUrl.replace(/\/+$/, "");
    this.apiKey = opts.apiKey;
    this.fetchImpl = opts.fetch ?? ((i, n) => globalThis.fetch(i, n));
    this.timeoutMs = opts.timeoutMs ?? 60_000;
  }

  private async send(path: string, init: { method: string; body?: unknown }, o: RequestOptions = {}) {
    const ctrl = new AbortController();
    const ms = o.timeoutMs ?? this.timeoutMs;
    const timer = setTimeout(() => ctrl.abort(new Error("timeout")), ms);
    if (o.signal) {
      if (o.signal.aborted) ctrl.abort(o.signal.reason);
      else o.signal.addEventListener("abort", () => ctrl.abort(o.signal!.reason), { once: true });
    }
    try {
      const res = await this.fetchImpl(this.baseUrl + path, {
        method: init.method,
        headers: {
          "X-API-Key": this.apiKey, Accept: "application/json",
          ...(init.body !== undefined ? { "Content-Type": "application/json" } : {}),
          ...o.headers,
        },
        body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
        signal: ctrl.signal,
      });
      this.lastRequestId = res.headers.get("x-request-id") ?? this.lastRequestId;
      if (!res.ok) { clearTimeout(timer); throw await errorFromResponse(res); }
      return { res, timer };
    } catch (e) {
      clearTimeout(timer);
      if (e instanceof GatewayError) throw e;
      if (ctrl.signal.aborted && !o.signal?.aborted) {
        throw new GatewayError({ status: 0, code: "client_timeout", type: "client_error", message: `Request timed out after ${ms}ms` });
      }
      throw e;
    }
  }

  private async json<T>(path: string, method: string, body?: unknown, o?: RequestOptions): Promise<{ data: T; requestId: string | null }> {
    const { res, timer } = await this.send(path, { method, body }, o);
    try { return { data: (await res.json()) as T, requestId: res.headers.get("x-request-id") }; }
    finally { clearTimeout(timer); }
  }

  async chat(req: ChatCompletionRequest, o?: RequestOptions): Promise<ChatCompletionResponse> {
    return (await this.chatWithMeta(req, o)).data;
  }
  async chatWithMeta(req: ChatCompletionRequest, o?: RequestOptions): Promise<ChatResult> {
    return this.json<ChatCompletionResponse>("/v1/chat/completions", "POST", { ...req, stream: false }, o);
  }
  async models(o?: RequestOptions): Promise<ModelList> {
    return (await this.json<ModelList>("/v1/models", "GET", undefined, o)).data;
  }
  async simple(req: SimpleChatRequest, o?: RequestOptions): Promise<SimpleChatResponse> {
    return (await this.json<SimpleChatResponse>("/v1/gateway/chat", "POST", req, o)).data;
  }
  async guardrailTest(text: string, o?: RequestOptions): Promise<GuardrailTestResult> {
    return (await this.json<GuardrailTestResult>("/admin/guardrails/test", "POST", { text }, o)).data;
  }

  /** Async iterator over SSE chunks; the generator's return value carries final usage/gateway meta. */
  async *stream(req: ChatCompletionRequest, o?: RequestOptions): AsyncGenerator<ChatCompletionChunk, StreamFinal, void> {
    const { res, timer } = await this.send("/v1/chat/completions", { method: "POST", body: { ...req, stream: true } },
      { ...o, headers: { Accept: "text/event-stream", ...o?.headers } });
    const final: StreamFinal = { requestId: res.headers.get("x-request-id") };
    try {
      if (!res.body) throw new GatewayError({ status: res.status, code: "empty_body", type: "client_error", message: "No response body" });
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      let done = false;
      while (!done) {
        const r = await reader.read();
        if (r.done) { buf += dec.decode(); done = true; } else buf += dec.decode(r.value, { stream: true });
        let idx: number;
        while ((idx = buf.search(/\r?\n\r?\n/)) >= 0) {
          const m = buf.slice(idx).match(/^\r?\n\r?\n/)!;
          const block = buf.slice(0, idx);
          buf = buf.slice(idx + m[0].length);
          const data = block.split(/\r?\n/).filter((l) => l.startsWith("data:")).map((l) => l.slice(5).replace(/^ /, "")).join("\n");
          if (!data) continue;
          if (data.trim() === "[DONE]") return final;
          const chunk = JSON.parse(data) as ChatCompletionChunk | { error: { message: string; type: string; code: string; request_id?: string } };
          if ("error" in chunk && chunk.error) {
            throw new GatewayError({ status: 502, code: chunk.error.code, type: chunk.error.type, message: chunk.error.message, requestId: chunk.error.request_id ?? final.requestId });
          }
          const c = chunk as ChatCompletionChunk;
          if (c.usage) final.usage = c.usage;
          if (c.gateway) { final.gateway = c.gateway; final.requestId = c.gateway.request_id ?? final.requestId; }
          yield c;
        }
      }
      return final;
    } finally { clearTimeout(timer); }
  }
}
