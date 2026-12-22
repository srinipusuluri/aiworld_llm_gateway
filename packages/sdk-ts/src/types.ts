export type Role = "system" | "developer" | "user" | "assistant" | "tool";
export interface ContentPart { type: "text" | "image_url" | "input_audio"; text?: string; image_url?: { url: string }; [k: string]: unknown }
export interface ToolCall { id: string; type: "function"; function: Record<string, string> }
export interface ChatMessage { role: Role; content: string | ContentPart[] | null; name?: string; tool_calls?: ToolCall[]; tool_call_id?: string }
export interface ToolDef { type: "function"; function: { name: string; description?: string; parameters: Record<string, unknown> } }
export type PiiMode = "off" | "redact" | "redact_restore" | "block";
export interface GatewayOptions {
  cache?: boolean; fallback?: boolean; pii_mode?: PiiMode;
  prompt_template?: string; variables?: Record<string, string>; tags?: Record<string, string>;
}
export interface ChatCompletionRequest {
  model: string; messages: ChatMessage[];
  temperature?: number; top_p?: number; max_tokens?: number; max_completion_tokens?: number;
  stream?: boolean; stream_options?: Record<string, unknown>;
  tools?: ToolDef[]; tool_choice?: string | Record<string, unknown>; response_format?: Record<string, unknown>;
  stop?: string | string[]; user?: string; metadata?: Record<string, unknown>;
  gateway?: GatewayOptions;
}
export interface Usage { prompt_tokens: number; completion_tokens: number; total_tokens: number }
export interface GatewayMeta {
  request_id: string; alias: string; provider: string; provider_model: string; cost_usd: number;
  cache_hit: boolean; fallback_used: boolean; attempts: number; latency_ms: number;
  pii_redactions: Record<string, number>; guardrail_flags: string[];
}
export type FinishReason = "stop" | "length" | "tool_calls" | "content_filter";
export interface Choice { index: number; message: ChatMessage; finish_reason: FinishReason | null }
export interface ChatCompletionResponse {
  id: string; object: "chat.completion"; created: number; model: string;
  choices: Choice[]; usage: Usage; gateway: GatewayMeta;
}
export interface ToolCallDeltaFunction { name?: string | null; arguments?: string | null }
export interface ToolCallDelta { index: number; id?: string | null; type?: "function" | null; function: ToolCallDeltaFunction }
export interface ChoiceDelta { role?: "assistant" | null; content?: string | null; tool_calls?: ToolCallDelta[] | null }
export interface ChunkChoice { index: number; delta: ChoiceDelta; finish_reason: FinishReason | null }
/** SSE chunk. The final chunk carries `usage` and `gateway` (then `data: [DONE]`). */
export interface ChatCompletionChunk {
  id: string; object: "chat.completion.chunk"; created: number; model: string;
  choices: ChunkChoice[]; usage?: Usage | null; gateway?: GatewayMeta | null;
}
export interface ModelListEntryMeta { capabilities: Record<string, boolean>; context_window: number; kind: "model" | "route" }
export interface ModelListEntry { id: string; object: "model"; owned_by: string; gateway: ModelListEntryMeta }
export type ModelInfo = ModelListEntry;
export interface ModelList { object: "list"; data: ModelListEntry[] }
export interface SimpleChatRequest extends Omit<ChatCompletionRequest, "messages"> { messages?: ChatMessage[]; message?: string }
export interface SimpleChatResponse {
  id: string; model: string; provider: string; content?: string | null; tool_calls?: ToolCall[];
  usage: { input_tokens: number; output_tokens: number; total_tokens: number };
  finish_reason: string; cost_usd: number; request_id: string;
}
export interface GuardrailTestResult { redacted_text: string; findings: PiiFinding[]; verdict: GuardrailVerdict }
export interface PiiFinding { type: string; start: number; end: number; placeholder: string }
export interface GuardrailVerdict { action: "allow" | "flag" | "block"; reasons: string[] }
