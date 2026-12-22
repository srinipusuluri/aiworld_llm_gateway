"use client";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { LogEvalCard } from "@/components/log-eval-card";
import { Badge, Card, CopyButton, DataTable, ErrorState, PageHeader, statusTone, TableSkeleton, Td } from "@/components/ui";
import { useApi } from "@/lib/api";
import { fmtDate, fmtMs, fmtUsd } from "@/lib/format";
import type { RequestLogDetail } from "@/lib/types";

export default function LogDetailPage() {
  const { requestId } = useParams<{ requestId: string }>();
  const q = useApi<RequestLogDetail>(`/admin/logs/${requestId}`);
  const d = q.data;
  const total = d ? Math.max(d.latency_ms, ...d.spans.map((s) => s.start_ms + s.duration_ms), 1) : 1;
  return (
    <>
      <Link href="/logs" className="mb-3 inline-flex items-center gap-1 text-xs text-subtle hover:text-fg"><ArrowLeft className="h-3 w-3" aria-hidden />Logs</Link>
      <PageHeader title="Request detail" description={requestId} actions={<CopyButton text={requestId} label="Copy ID" />} />
      {q.isLoading ? <Card><TableSkeleton /></Card> : q.error ? <Card><ErrorState error={q.error} retry={() => void q.refetch()} /></Card> : d && (
        <div className="space-y-4">
          <Card title="Summary">
            <dl className="grid grid-cols-2 gap-x-4 gap-y-3 text-sm sm:grid-cols-4">
              {([["Time", fmtDate(d.created_at)], ["Client request ID", d.client_request_id ?? "-"], ["Tenant", d.tenant_id], ["Application", d.application_id ?? "-"], ["API key", d.api_key_id ?? "-"], ["User", d.user_id ?? "-"], ["Alias", d.model_alias], ["Provider", d.provider ?? "-"], ["Provider model", d.provider_model ?? "-"],
                ["Tokens in / out", `${d.input_tokens} / ${d.output_tokens}`], ["Cost", fmtUsd(d.cost_usd)], ["Latency", fmtMs(d.latency_ms)], ["HTTP", String(d.http_status)]] as const).map(([k, v]) => <div key={k}><dt className="text-xs text-subtle">{k}</dt><dd className="break-all font-mono text-[13px]">{v}</dd></div>)}
              <div><dt className="text-xs text-subtle">Status</dt><dd><Badge tone={statusTone(d.status)}>{d.status}</Badge>{d.error_code && <span className="ml-1 font-mono text-xs">{d.error_code}</span>}</dd></div>
              <div><dt className="text-xs text-subtle">Flags</dt><dd className="flex flex-wrap gap-1">{d.cache_hit && <Badge tone="ok">cache hit</Badge>}{d.fallback_used && <Badge tone="warn">fallback</Badge>}{d.stream && <Badge>stream</Badge>}{d.guardrail_flags.map((f) => <Badge key={f} tone="warn">{f}</Badge>)}</dd></div>
              <div><dt className="text-xs text-subtle">PII detected</dt><dd className="flex flex-wrap gap-1">{Object.entries(d.pii_counts).map(([k, v]) => <Badge key={k} tone="brand">{k} x{v}</Badge>)}{Object.keys(d.pii_counts).length === 0 && <span className="text-subtle">none</span>}</dd></div>
            </dl>
          </Card>
          <LogEvalCard requestId={requestId} tenantId={d.tenant_id} />
          <Card title="Trace timeline" className="[&>div]:p-0">
            {d.spans.length === 0 ? <p className="p-4 text-sm text-subtle">No spans recorded.</p> : (
              <ul className="divide-y divide-border" aria-label="Trace spans">
                {d.spans.map((s, i) => (
                  <li key={i} className="grid grid-cols-[9rem_1fr_5rem] items-center gap-3 px-4 py-2 text-sm">
                    <span className="truncate font-mono text-xs" title={s.name}>{s.name}</span>
                    <div className="relative h-4 rounded bg-muted" role="img" aria-label={`${s.name} starts at ${s.start_ms}ms lasts ${s.duration_ms}ms`}>
                      <div className="absolute top-0 h-4 rounded bg-brand/80" style={{ left: `${(s.start_ms / total) * 100}%`, width: `${Math.max((s.duration_ms / total) * 100, 0.8)}%` }} />
                    </div>
                    <span className="text-right text-xs tabular-nums text-subtle">{fmtMs(s.duration_ms)}</span>
                  </li>
                ))}
              </ul>
            )}
          </Card>
          <Card title="Provider attempts" className="[&>div]:p-0">
            <DataTable head={["#", "Provider", "Model ID", "Alias", "Status", "Error", "Latency"]}>
              {d.attempts.map((a, i) => (
                <tr key={i}><Td>{i + 1}</Td><Td>{a.provider}</Td><Td><code className="font-mono text-xs">{a.model_id}</code></Td><Td>{a.alias}</Td><Td><Badge tone={statusTone(a.status)}>{a.status}</Badge></Td><Td>{a.error_code ?? "-"}</Td><Td>{fmtMs(a.latency_ms)}</Td></tr>
              ))}
            </DataTable>
          </Card>
          {(d.prompt_preview || d.response_preview) && (
            <Card title="Previews (redacted)">
              <pre className="whitespace-pre-wrap font-mono text-xs">{d.prompt_preview}</pre>
              <pre className="mt-2 whitespace-pre-wrap font-mono text-xs">{d.response_preview}</pre>
            </Card>
          )}
        </div>
      )}
    </>
  );
}
