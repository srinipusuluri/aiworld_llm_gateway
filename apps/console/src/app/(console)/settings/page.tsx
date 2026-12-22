"use client";
import { Card, CodeBlock, PageHeader } from "@/components/ui";
import { useReady, useSession } from "@/lib/api";
import { Badge } from "@/components/ui";

const BASE = (process.env.NEXT_PUBLIC_GATEWAY_PUBLIC_URL || "https://your-gateway.vercel.app").replace(/\/+$/, "");

const SNIPPETS = {
  python: `from openai import OpenAI

client = OpenAI(base_url="${BASE}/v1", api_key="sk-gw-...")
resp = client.chat.completions.create(
    model="fast",  # a route alias or model alias
    messages=[{"role": "user", "content": "Hello"}],
    extra_body={"gateway": {"pii_mode": "redact", "cache": True}},
)
print(resp.choices[0].message.content)
print(resp.model_extra["gateway"])  # provider, cost, fallback, pii_redactions...`,
  node: `import OpenAI from "openai";

const client = new OpenAI({ baseURL: "${BASE}/v1", apiKey: process.env.GATEWAY_API_KEY });
const resp = await client.chat.completions.create({
  model: "fast",
  messages: [{ role: "user", content: "Hello" }],
  // @ts-expect-error gateway extension
  gateway: { pii_mode: "redact" },
});
console.log(resp.choices[0].message.content);`,
  curl: `curl ${BASE}/v1/chat/completions \\
  -H "Authorization: Bearer $GATEWAY_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"fast","messages":[{"role":"user","content":"Hello"}],"gateway":{"pii_mode":"redact"}}'`,
  anthropic: `import anthropic

client = anthropic.Anthropic(base_url="${BASE}", api_key="sk-gw-...")  # native /v1/messages
msg = client.messages.create(model="fast", max_tokens=256,
                             messages=[{"role": "user", "content": "Hello"}])
print(msg.content[0].text)`,
  tools: `# Tool Gateway: governed tools (see Tools & MCP in the console)
curl ${BASE}/v1/tools -H "Authorization: Bearer $GATEWAY_API_KEY"
curl -X POST ${BASE}/v1/tools/calculator/invoke \\
  -H "Authorization: Bearer $GATEWAY_API_KEY" -H "Content-Type: application/json" \\
  -d '{"arguments":{"expression":"2+2"}}'
# tools flagged "requires approval" answer 202 approval_required; approve in Tools & MCP > Approvals,
# then retry the invoke with the returned approval_token.

# MCP (JSON-RPC over HTTP) at ${BASE}/mcp
curl -X POST ${BASE}/mcp -H "Authorization: Bearer $GATEWAY_API_KEY" -H "Content-Type: application/json" \\
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'`,
  mcp: `{
  "mcpServers": {
    "llm-gateway": {
      "type": "http",
      "url": "${BASE}/mcp",
      "headers": { "Authorization": "Bearer sk-gw-..." }
    }
  }
}`,
};

export default function SettingsPage() {
  const session = useSession();
  const ready = useReady();
  return (
    <>
      <PageHeader title="Settings and integration" description="Use the gateway as a drop-in OpenAI-compatible endpoint or as an MCP tool." />
      <div className="space-y-4">
        <Card title="Environment">
          <dl className="grid gap-3 text-sm sm:grid-cols-4">
            <div><dt className="text-xs text-subtle">Console mode</dt><dd><Badge tone={session.data?.demo ? "brand" : "ok"}>{session.data?.demo ? "demo (mock data)" : "connected"}</Badge></dd></div>
            <div><dt className="text-xs text-subtle">Public gateway URL</dt><dd className="break-all font-mono text-xs">{BASE}</dd></div>
            <div><dt className="text-xs text-subtle">Storage</dt><dd>{ready.data?.storage ?? "-"}</dd></div>
            <div><dt className="text-xs text-subtle">KV</dt><dd>{ready.data?.kv ?? "-"}</dd></div>
          </dl>
          {ready.data?.providers && <div className="mt-3 flex flex-wrap gap-1.5">{Object.entries(ready.data.providers).map(([k, v]) => <Badge key={k} tone={v ? "ok" : "neutral"}>{k}: {v ? "configured" : "no key"}</Badge>)}</div>}
        </Card>
        <Card title="OpenAI Python SDK"><CodeBlock title="python" code={SNIPPETS.python} /></Card>
        <Card title="OpenAI Node SDK"><CodeBlock title="typescript" code={SNIPPETS.node} /></Card>
        <Card title="curl"><CodeBlock title="bash" code={SNIPPETS.curl} /></Card>
        <Card title="Anthropic Messages API"><CodeBlock title="python" code={SNIPPETS.anthropic} /></Card>
        <Card title="Tool Gateway and MCP endpoint"><CodeBlock title="bash" code={SNIPPETS.tools} /></Card>
        <Card title="MCP client config"><CodeBlock title="claude_desktop_config.json / .mcp.json" code={SNIPPETS.mcp} /></Card>
        <Card title="Operations">
          <p className="text-sm text-subtle">Prometheus metrics are served at <a className="text-brand hover:underline" href="/api/gw/metrics" target="_blank" rel="noreferrer">/metrics</a> (platform admin session here, or <code className="font-mono text-xs">METRICS_TOKEN</code> when scraping the gateway directly). Limits, tools, RAG, keys, governance, config, billing and operations each have their own console page in the sidebar.</p>
        </Card>
      </div>
    </>
  );
}
