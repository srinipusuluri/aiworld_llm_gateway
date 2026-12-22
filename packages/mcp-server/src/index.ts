#!/usr/bin/env node
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { z } from "zod";
import { GatewayTools } from "./handlers.js";

const baseUrl = process.env.GATEWAY_URL;
const apiKey = process.env.GATEWAY_API_KEY;
if (!baseUrl || !apiKey) {
  // stdout is the MCP channel; log to stderr, never print the key.
  console.error("llm-gateway-mcp: GATEWAY_URL and GATEWAY_API_KEY must be set");
  process.exit(1);
}
const tools = new GatewayTools({ baseUrl, apiKey });
const server = new McpServer({ name: "llm-gateway", version: "0.1.0" });

server.tool("gateway_chat", "Send a chat completion through the LLM gateway (tools are never executed by the gateway).", {
  model: z.string().describe("Model alias or route"),
  prompt: z.string().optional(),
  messages: z.array(z.object({ role: z.enum(["system", "user", "assistant", "tool"]), content: z.string() })).optional(),
  temperature: z.number().min(0).max(2).optional(),
  max_tokens: z.number().int().positive().optional(),
  pii_mode: z.enum(["off", "redact", "redact_restore", "block"]).optional(),
}, async (a) => tools.chat(a));

server.tool("gateway_list_models", "List models/routes available to this API key.", {}, async () => tools.listModels());

server.tool("gateway_redact_preview", "Preview PII redaction and guardrail verdict for text (requires admin-capable key).",
  { text: z.string() }, async (a) => tools.redactPreview(a));

await server.connect(new StdioServerTransport());
