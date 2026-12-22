# @llm-gateway/mcp-server

Stdio MCP server exposing the LLM Gateway to Claude Desktop / Claude Code.

Tools: `gateway_chat`, `gateway_list_models`, `gateway_redact_preview` (needs a key allowed to call `/admin/guardrails/test`).

Env: `GATEWAY_URL` (e.g. `https://your-gateway.vercel.app`), `GATEWAY_API_KEY` (`sk-gw-...`). The key is never printed or logged.

Build: `npm install && npm run build`

## Claude Desktop (`claude_desktop_config.json`)
```json
{ "mcpServers": { "llm-gateway": {
  "command": "node", "args": ["/abs/path/packages/mcp-server/dist/index.js"],
  "env": { "GATEWAY_URL": "https://your-gateway.vercel.app", "GATEWAY_API_KEY": "sk-gw-..." } } } }
```

## Claude Code
```bash
claude mcp add llm-gateway -e GATEWAY_URL=https://your-gateway.vercel.app -e GATEWAY_API_KEY=sk-gw-... -- node /abs/path/packages/mcp-server/dist/index.js
```
