import { ApiError, buildHeaders, parseError } from "./api";
import type { ChatCompletionRequest, ChatCompletionResponse, GatewayMeta, Usage } from "./types";

export interface PlaygroundResult {
  content: string;
  meta: GatewayMeta | null;
  usage: Usage | null;
  finish_reason: string | null;
  headers: Record<string, string>;
  wallMs: number;
}

/** Sends a chat request via the BFF. Streams SSE when req.stream is true. */
export async function runChat(req: ChatCompletionRequest, tenant: string | null, onDelta: (text: string) => void, signal?: AbortSignal): Promise<PlaygroundResult> {
  const t0 = performance.now();
  const headers = buildHeaders({ body: req, tenant });
  if (req.stream) headers.set("accept", "text/event-stream");
  const res = await fetch("/api/gw/v1/chat/completions", { method: "POST", headers, body: JSON.stringify(req), signal, cache: "no-store" });
  if (!res.ok) throw await parseError(res);
  const hdr: Record<string, string> = {};
  res.headers.forEach((v, k) => { if (k.startsWith("x-gateway-") || k.startsWith("x-ratelimit-") || k === "x-request-id") hdr[k] = v; });

  if (!req.stream) {
    const j = (await res.json()) as ChatCompletionResponse;
    const m = j.choices[0]?.message.content;
    const content = typeof m === "string" ? m : JSON.stringify(m ?? "");
    return { content, meta: j.gateway ?? null, usage: j.usage ?? null, finish_reason: j.choices[0]?.finish_reason ?? null, headers: hdr, wallMs: performance.now() - t0 };
  }
  if (!res.body) throw new ApiError(502, "empty_stream", "No response body");
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "", content = "", meta: GatewayMeta | null = null, usage: Usage | null = null, finish: string | null = null;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let idx: number;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const frame = buf.slice(0, idx); buf = buf.slice(idx + 2);
      for (const line of frame.split("\n")) {
        if (!line.startsWith("data:")) continue;
        const data = line.slice(5).trim();
        if (!data || data === "[DONE]") continue;
        try {
          const j = JSON.parse(data);
          if (j.error) throw new ApiError(502, j.error.code ?? "stream_error", j.error.message ?? "Stream error");
          const d = j.choices?.[0]?.delta?.content;
          if (typeof d === "string" && d) { content += d; onDelta(content); }
          if (j.choices?.[0]?.finish_reason) finish = j.choices[0].finish_reason;
          if (j.usage) usage = j.usage;
          if (j.gateway) meta = j.gateway;
        } catch (e) { if (e instanceof ApiError) throw e; }
      }
    }
  }
  return { content, meta, usage, finish_reason: finish, headers: hdr, wallMs: performance.now() - t0 };
}

export function toCurl(baseUrl: string, req: ChatCompletionRequest): string {
  const body = JSON.stringify(req, null, 2).replace(/'/g, "'\\''");
  return `curl ${baseUrl}/v1/chat/completions \\\n  -H "Authorization: Bearer $GATEWAY_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d '${body}'`;
}
