"use client";
import { useMutation } from "@tanstack/react-query";
import { Eye, Play, Square } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { Badge, Button, Card, CopyButton, ErrorState, Field, PageHeader, Select, Switch, Textarea, Input } from "@/components/ui";
import { api, isPlatformAdmin, useApi, useMe, useScope } from "@/lib/api";
import { fmtMs, fmtUsd } from "@/lib/format";
import { runChat, toCurl, type PlaygroundResult } from "@/lib/playground";
import type { ChatCompletionRequest, ChatMessage, GatewayOptions, Page } from "@/lib/types";
import type { GuardrailTestResult, ModelListEntry, Tenant } from "@/lib/types";

const PUBLIC_URL = process.env.NEXT_PUBLIC_GATEWAY_PUBLIC_URL || "https://your-gateway.vercel.app";

interface Seen { role: string; original: string; res: GuardrailTestResult }

function Highlighted({ text, res }: { text: string; res: GuardrailTestResult }) {
  const parts: React.ReactNode[] = [];
  let cur = 0;
  [...res.findings].sort((a, b) => a.start - b.start).forEach((f, i) => {
    parts.push(text.slice(cur, f.start));
    parts.push(<mark key={i} title={f.type} className="rounded bg-bad/20 px-0.5 text-fg">{text.slice(f.start, f.end)}</mark>);
    cur = f.end;
  });
  parts.push(text.slice(cur));
  return <>{parts}</>;
}

export default function PlaygroundPage() {
  const me = useMe();
  const scope = useScope();
  const platform = isPlatformAdmin(me.data);
  const [tenant, setTenant] = useState<string>("");
  const effectiveTenant = tenant || scope || null;
  const tenants = useApi<Page<Tenant>>("/admin/tenants", { limit: 100 }, platform);
  const models = useApi<{ data: ModelListEntry[] }>("/v1/models");

  const [model, setModel] = useState("");
  const [system, setSystem] = useState("You are a helpful assistant.");
  const [prompt, setPrompt] = useState("Draft a reply to jane.doe@example.com and mention her number 415-555-0199.");
  const [stream, setStream] = useState(true);
  const [piiMode, setPiiMode] = useState<NonNullable<GatewayOptions["pii_mode"]> | "default">("default");
  const [cache, setCache] = useState(false);
  const [fallback, setFallback] = useState(true);
  const [temperature, setTemperature] = useState("0.2");
  const [maxTokens, setMaxTokens] = useState("512");
  const [output, setOutput] = useState("");
  const [result, setResult] = useState<PlaygroundResult | null>(null);
  const [seen, setSeen] = useState<Seen[]>([]);
  const abort = useRef<AbortController | null>(null);

  const list = models.data?.data ?? [];
  const selected = model || list.find((m) => m.gateway?.kind === "route")?.id || list[0]?.id || "";

  const request = useMemo((): ChatCompletionRequest => {
    const messages: ChatMessage[] = [];
    if (system.trim()) messages.push({ role: "system", content: system });
    messages.push({ role: "user", content: prompt });
    const gw: GatewayOptions = { cache, fallback };
    if (piiMode !== "default") gw.pii_mode = piiMode;
    const r: ChatCompletionRequest = { model: selected, messages, stream, gateway: gw };
    const t = Number(temperature); if (temperature !== "" && !Number.isNaN(t)) r.temperature = t;
    const mt = Number(maxTokens); if (mt > 0) r.max_tokens = mt;
    return r;
  }, [system, prompt, selected, stream, cache, fallback, piiMode, temperature, maxTokens]);

  const send = useMutation({
    mutationFn: async () => {
      setOutput(""); setResult(null); setSeen([]);
      abort.current = new AbortController();
      const res = await runChat(request, effectiveTenant, setOutput, abort.current.signal);
      setOutput(res.content); setResult(res);
      if (piiMode !== "off") {
        const texts = request.messages.map((m) => ({ role: m.role, original: String(m.content ?? "") }));
        const checked = await Promise.all(texts.map(async (t) => ({ ...t, res: await api<GuardrailTestResult>("/admin/guardrails/test", { method: "POST", body: { text: t.original, tenant_id: effectiveTenant ?? undefined }, tenant: effectiveTenant }) }))).catch(() => []);
        setSeen(checked);
      }
      return res;
    },
  });

  const meta = result?.meta;
  const piiTotal = meta ? Object.values(meta.pii_redactions).reduce((a, b) => a + b, 0) : 0;

  return (
    <>
      <PageHeader title="Playground" description="Send a request through the full pipeline and inspect routing, redaction and cost."
        actions={<CopyButton text={toCurl(PUBLIC_URL, request)} label="Copy as curl" size="md" />} />
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="space-y-4">
          <Card title="Request">
            <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); send.mutate(); }}>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Model or route">{(id) => (
                  <Select id={id} value={selected} onChange={(e) => setModel(e.target.value)} disabled={models.isLoading}>
                    <optgroup label="Routes">{list.filter((m) => m.gateway?.kind === "route").map((m) => <option key={m.id}>{m.id}</option>)}</optgroup>
                    <optgroup label="Models">{list.filter((m) => m.gateway?.kind !== "route").map((m) => <option key={m.id} value={m.id}>{m.id} ({m.owned_by})</option>)}</optgroup>
                  </Select>)}
                </Field>
                {platform && (
                  <Field label="Act as tenant" hint="Sends X-Gateway-Tenant (audited)">{(id) => (
                    <Select id={id} value={tenant} onChange={(e) => setTenant(e.target.value)}>
                      <option value="">{scope ? `Scope: ${scope}` : "Default"}</option>
                      {tenants.data?.items.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                    </Select>)}
                  </Field>
                )}
              </div>
              {models.error && <p className="text-xs text-bad">Could not load models: {String((models.error as Error).message)}</p>}
              <Field label="System prompt">{(id) => <Textarea id={id} rows={2} value={system} onChange={(e) => setSystem(e.target.value)} />}</Field>
              <Field label="User prompt">{(id) => <Textarea id={id} rows={5} value={prompt} onChange={(e) => setPrompt(e.target.value)} required />}</Field>
              <div className="grid gap-3 sm:grid-cols-3">
                <Field label="PII mode">{(id) => (
                  <Select id={id} value={piiMode} onChange={(e) => setPiiMode(e.target.value as typeof piiMode)}>
                    <option value="default">Tenant default</option><option value="off">off</option><option value="redact">redact</option><option value="redact_restore">redact_restore</option><option value="block">block</option>
                  </Select>)}
                </Field>
                <Field label="Temperature">{(id) => <Input id={id} type="number" step="0.1" min="0" max="2" value={temperature} onChange={(e) => setTemperature(e.target.value)} />}</Field>
                <Field label="Max tokens">{(id) => <Input id={id} type="number" min="1" value={maxTokens} onChange={(e) => setMaxTokens(e.target.value)} />}</Field>
              </div>
              <div className="flex flex-wrap gap-x-6 gap-y-2">
                <Switch checked={stream} onChange={setStream} label="Streaming" />
                <Switch checked={cache} onChange={setCache} label="Cache" />
                <Switch checked={fallback} onChange={setFallback} label="Fallback" />
              </div>
              <div className="flex gap-2">
                <Button type="submit" variant="primary" loading={send.isPending} disabled={!selected || !prompt.trim()}><Play className="h-4 w-4" aria-hidden />Send</Button>
                {send.isPending && <Button type="button" onClick={() => abort.current?.abort()}><Square className="h-4 w-4" aria-hidden />Stop</Button>}
              </div>
            </form>
          </Card>
          {seen.length > 0 && (
            <Card title={<span className="inline-flex items-center gap-2"><Eye className="h-4 w-4" aria-hidden />What the provider saw</span>}>
              <div className="space-y-4">
                {seen.map((s, i) => (
                  <div key={i} className="grid gap-2 sm:grid-cols-2">
                    <div><p className="mb-1 text-xs font-medium text-subtle">Original ({s.role})</p><pre className="whitespace-pre-wrap rounded-md border border-border bg-muted p-2 font-mono text-xs"><Highlighted text={s.original} res={s.res} /></pre></div>
                    <div><p className="mb-1 text-xs font-medium text-subtle">Sent to provider</p><pre className="whitespace-pre-wrap rounded-md border border-border bg-muted p-2 font-mono text-xs">{s.res.redacted_text}</pre></div>
                  </div>
                ))}
                {seen.every((s) => s.res.findings.length === 0) && <p className="text-xs text-subtle">No PII detected in this request.</p>}
              </div>
            </Card>
          )}
        </div>

        <div className="space-y-4">
          <Card title="Response" actions={send.isPending ? <Badge tone="brand">{stream ? "streaming" : "waiting"}</Badge> : result ? <Badge tone="ok">done</Badge> : null}>
            {send.error ? <ErrorState error={send.error} /> : output ? <p className="whitespace-pre-wrap text-sm" aria-live="polite">{output}</p> : <p className="text-sm text-subtle">{send.isPending ? "Waiting for response..." : "Send a request to see the response."}</p>}
          </Card>
          {meta && (
            <Card title="Gateway metadata">
              <dl className="grid grid-cols-2 gap-x-4 gap-y-3 text-sm">
                {([
                  ["Alias", meta.alias], ["Provider", meta.provider], ["Provider model", meta.provider_model],
                  ["Attempts", String(meta.attempts)], ["Cost", fmtUsd(meta.cost_usd)], ["Latency", fmtMs(meta.latency_ms)],
                ] as const).map(([k, v]) => <div key={k}><dt className="text-xs text-subtle">{k}</dt><dd className="font-mono text-[13px]">{v}</dd></div>)}
                <div><dt className="text-xs text-subtle">Fallback used</dt><dd><Badge tone={meta.fallback_used ? "warn" : "neutral"}>{String(meta.fallback_used)}</Badge></dd></div>
                <div><dt className="text-xs text-subtle">Cache hit</dt><dd><Badge tone={meta.cache_hit ? "ok" : "neutral"}>{String(meta.cache_hit)}</Badge></dd></div>
                <div><dt className="text-xs text-subtle">PII redactions ({piiTotal})</dt><dd className="flex flex-wrap gap-1">{Object.entries(meta.pii_redactions).map(([k, v]) => <Badge key={k} tone="brand">{k} x{v}</Badge>)}{piiTotal === 0 && <span className="text-subtle">none</span>}</dd></div>
                <div><dt className="text-xs text-subtle">Guardrail flags</dt><dd className="flex flex-wrap gap-1">{meta.guardrail_flags.map((f) => <Badge key={f} tone="warn">{f}</Badge>)}{meta.guardrail_flags.length === 0 && <span className="text-subtle">none</span>}</dd></div>
                <div className="col-span-2"><dt className="text-xs text-subtle">Request ID</dt><dd className="font-mono text-[13px]">{meta.request_id}</dd></div>
                {result?.usage && <div className="col-span-2"><dt className="text-xs text-subtle">Tokens</dt><dd className="font-mono text-[13px]">{result.usage.prompt_tokens} in + {result.usage.completion_tokens} out = {result.usage.total_tokens}; round trip {fmtMs(result.wallMs)}</dd></div>}
              </dl>
            </Card>
          )}
        </div>
      </div>
    </>
  );
}
