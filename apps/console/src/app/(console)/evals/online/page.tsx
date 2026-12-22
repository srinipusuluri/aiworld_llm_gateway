"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Gauge } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Badge, Button, Card, DataTable, EmptyState, ErrorState, Field, Input, PageHeader, Select, Stat, Switch, TableSkeleton, Td } from "@/components/ui";
import { TrendChart } from "@/components/charts";
import { EvalsNav, pct, score } from "@/components/evals-nav";
import { api, useApi } from "@/lib/api";
import { errMsg, fmtDate, fmtMs } from "@/lib/format";
import type { EvalCapturePolicy, EvalOnlineSummary } from "@/lib/types";

function CapturePolicy() {
  const q = useApi<EvalCapturePolicy>("/admin/evals/capture-policy");
  const qc = useQueryClient();
  const [draft, setDraft] = useState<Partial<EvalCapturePolicy>>({});
  const p = q.data ? { ...q.data, ...draft } : null;
  const save = useMutation({ mutationFn: () => api<EvalCapturePolicy>("/admin/evals/capture-policy", { method: "PUT", body: p }), onSuccess: () => { setDraft({}); void qc.invalidateQueries(); } });
  return (
    <Card title="Sampled text capture (for LLM-judge on production traffic)">
      {!p ? <TableSkeleton rows={2} /> : (
        <div className="space-y-3">
          <Switch checked={p.enabled} onChange={(v) => setDraft((d) => ({ ...d, enabled: v }))} label="Capture redacted prompt/response previews" />
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="Sample rate (0-1)">{(id) => <Input id={id} value={String(p.sample_rate)} onChange={(e) => setDraft((d) => ({ ...d, sample_rate: Number(e.target.value) }))} />}</Field>
            <Field label="Max chars per preview">{(id) => <Input id={id} value={String(p.max_chars)} onChange={(e) => setDraft((d) => ({ ...d, max_chars: Number(e.target.value) }))} />}</Field>
            <Field label="Retention (days)">{(id) => <Input id={id} value={String(p.retention_days)} onChange={(e) => setDraft((d) => ({ ...d, retention_days: Number(e.target.value) }))} />}</Field>
          </div>
          <p className="text-xs text-subtle">Disabled by default. Only sampled successful requests are stored, always PII-redacted and capped; eval traffic is never captured.</p>
          <Button variant="primary" loading={save.isPending} disabled={Object.keys(draft).length === 0} onClick={() => save.mutate()}>Save policy</Button>
          {save.error && <p role="alert" className="text-sm text-bad">{errMsg(save.error)}</p>}
        </div>
      )}
    </Card>
  );
}

export default function OnlinePage() {
  const [groupBy, setGroupBy] = useState("model");
  const q = useApi<EvalOnlineSummary>("/admin/evals/online/summary", { group_by: groupBy });
  const qc = useQueryClient();
  const score_ = useMutation({
    mutationFn: () => api<{ scored: number; scanned: number; mean_score: number | null }>("/admin/evals/online/run", { method: "POST", body: { limit: 200, sample_rate: 1 } }),
    onSuccess: () => void qc.invalidateQueries(),
  });
  const s = q.data;
  return (
    <>
      <PageHeader title="Online evals" description="Quality of production traffic, scored from request-log metadata (no prompts needed), plus user feedback."
        actions={<>
          <Select aria-label="Group by" className="w-40" value={groupBy} onChange={(e) => setGroupBy(e.target.value)}><option value="model">By model</option><option value="provider">By provider</option><option value="application">By application</option><option value="day">By day</option></Select>
          <Button variant="primary" loading={score_.isPending} onClick={() => score_.mutate()}><Gauge className="h-4 w-4" aria-hidden />Score recent requests</Button>
        </>} />
      <EvalsNav />
      {score_.data && <p role="status" className="mb-3 text-sm text-subtle">Scored {score_.data.scored} new request(s) of {score_.data.scanned} unscored{score_.data.mean_score !== null ? `; mean score ${score(score_.data.mean_score)}` : ""}. Already-scored requests are skipped.</p>}
      {score_.error && <p role="alert" className="mb-3 text-sm text-bad">{errMsg(score_.error)}</p>}
      {q.isLoading ? <Card><TableSkeleton rows={6} /></Card> : q.error ? <Card><ErrorState error={q.error} retry={() => void q.refetch()} /></Card> : s && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            <Stat label="Requests scored" value={s.totals.count.toLocaleString()} />
            <Stat label="Mean quality score" value={score(s.totals.mean_score)} />
            <Stat label="Error rate" value={pct(s.totals.error_rate)} hint={`blocked ${pct(s.totals.blocked_rate)}`} />
            <Stat label="Slow / fallback" value={`${pct(s.totals.slow_rate)} / ${pct(s.totals.fallback_rate)}`} />
            <Stat label="Thumbs up" value={pct(s.feedback.thumbs_up_rate)} hint={`${s.feedback.count} feedback`} />
          </div>
          <Card title="Score trend">
            {s.trend.length === 0 ? <EmptyState title="Nothing scored yet" hint="Press Score recent requests." /> :
              <TrendChart label="Online score trend" rows={s.trend as unknown as Array<Record<string, number | string>>} x="day" series={[{ key: "mean_score", name: "Mean score" }, { key: "error_rate", name: "Error rate" }, { key: "fallback_rate", name: "Fallback rate" }]} />}
          </Card>
          <Card title={`By ${groupBy}`} className="[&>div]:p-0">
            <DataTable head={[groupBy, "Requests", "Mean score", "Error", "Blocked", "Slow", "Fallback", "Avg latency"]}>
              {s.groups.map((g) => (
                <tr key={g.key}><Td className="font-medium">{g.key}</Td><Td className="tabular-nums">{g.count}</Td><Td className="tabular-nums">{score(g.mean_score)}</Td><Td className="tabular-nums">{pct(g.error_rate)}</Td><Td className="tabular-nums">{pct(g.blocked_rate)}</Td><Td className="tabular-nums">{pct(g.slow_rate)}</Td><Td className="tabular-nums">{pct(g.fallback_rate)}</Td><Td className="tabular-nums">{fmtMs(g.avg_latency_ms)}</Td></tr>
              ))}
            </DataTable>
          </Card>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Top failing categories">
              {s.top_failing_categories.length === 0 ? <p className="text-sm text-subtle">No failing categories.</p> :
                <ul className="space-y-1.5 text-sm">{s.top_failing_categories.map((c) => <li key={c.category} className="flex justify-between"><code className="font-mono text-xs">{c.category}</code><span className="tabular-nums text-subtle">{c.count}</span></li>)}</ul>}
            </Card>
            <Card title="Feedback">
              <dl className="grid grid-cols-3 gap-3 text-sm"><div><dt className="text-xs text-subtle">Thumbs up</dt><dd className="text-lg font-semibold">{pct(s.feedback.thumbs_up_rate)}</dd></div><div><dt className="text-xs text-subtle">Avg 1-5</dt><dd className="text-lg font-semibold">{s.feedback.avg_score ?? "-"}</dd></div><div><dt className="text-xs text-subtle">Total</dt><dd className="text-lg font-semibold">{s.feedback.count}</dd></div></dl>
              <div className="mt-3 flex flex-wrap gap-1.5">{s.feedback.top_labels.map((l) => <Badge key={l.label} tone="brand">{l.label} x{l.count}</Badge>)}</div>
            </Card>
          </div>
          <Card title="Worst requests" className="[&>div]:p-0">
            <DataTable head={["Request", "Model", "Score", "Categories", "When"]}>
              {s.worst_requests.map((r) => (
                <tr key={r.request_id}>
                  <Td><Link className="font-mono text-xs text-brand hover:underline" href={`/logs/${r.request_id}`}>{r.request_id.slice(0, 16)}</Link></Td><Td>{r.model_alias}</Td>
                  <Td className="tabular-nums">{score(r.score)}</Td><Td>{r.categories.map((c) => <Badge key={c} tone="warn">{c}</Badge>)}</Td><Td>{fmtDate(r.created_at)}</Td>
                </tr>
              ))}
            </DataTable>
          </Card>
          <CapturePolicy />
        </div>
      )}
    </>
  );
}
