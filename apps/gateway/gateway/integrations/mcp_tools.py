"""MCP / tool-calling integration notes (stub).

The gateway NEVER executes tool calls. `tools` and `tool_choice` are validated against model
capabilities and passed to the provider; any `tool_calls` the model returns are passed back to
the client unchanged, and the client (or an agent runtime / MCP host) executes them and sends
`role=tool` messages in the next request.

To use the gateway FROM an MCP host, see packages/mcp-server (tools: gateway_chat,
gateway_list_models, gateway_redact_preview).
"""
from __future__ import annotations

EXECUTES_TOOLS = False  # invariant asserted by tests
