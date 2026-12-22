# Pointing agents and tools at the gateway

The gateway speaks the OpenAI chat-completions protocol, so anything that accepts a custom base URL works.

## Environment variables (most OpenAI-compatible tools)
```bash
export OPENAI_BASE_URL="$GATEWAY_URL/v1"
export OPENAI_API_KEY="$GATEWAY_API_KEY"   # sk-gw-...
```

## Agent frameworks
- OpenAI Agents SDK / LangChain / LlamaIndex / Vercel AI SDK: set `base_url`/`baseURL` to `<gateway>/v1` and the key to your `sk-gw-` key; use a gateway alias as `model`.
- Tool calling: send `tools` as usual. The gateway returns `tool_calls` and never executes them; your agent runs the tools and sends results back as `role: "tool"` messages.
- Per-request gateway options go in `extra_body={"gateway": {...}}` (Python) or a top-level `gateway` field.

## Claude Desktop / Claude Code via MCP
Use `packages/mcp-server` (see its README) to give Claude the tools `gateway_chat`, `gateway_list_models`, `gateway_redact_preview`:
```bash
claude mcp add llm-gateway -e GATEWAY_URL=$GATEWAY_URL -e GATEWAY_API_KEY=$GATEWAY_API_KEY -- node packages/mcp-server/dist/index.js
```

## Tips
- Keep keys in env vars or a secret manager, never in prompts or repos.
- Use `X-Request-ID` from responses when reporting issues.
- Handle 429 by honoring `Retry-After`.
