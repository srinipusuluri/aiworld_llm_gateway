"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, CheckCircle2, Download, FastForward, XCircle } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Badge, Button, Card, DataTable, EmptyState, ErrorState, Field, Input, LoadMore, PageHeader, Select, Switch, TableSkeleton, Td } from "@/components/ui";
import { EvalsNav, pct, runTone, score } from "@/components/evals-nav";
import { api, useApi, usePaged } from "@/lib/api";
import { errMsg, fmtMs, fmtUsd } from "@/lib/format";
import type { EvalCompare, EvalGateResult, EvalResult, EvalRun } from "@/lib/types";

function Aggregates({ run }: { run: EvalRun }) {
  const ts = run.aggregates.targets ?? [];
  const scorers = [...new Set(ts.flatMap((t) => Object.keys(t.scorers)))];
  if (!ts.length) return <p className="p-4 text-sm text-subtle">No results yet.</p>;
  return (
    <DataTable head={["Target", "Items", "Pass rate", "Mean score", ...scorers.map((s) => `${s} (pass)`), "p50 / p95", "Cost", "Errors", "Fallback"]}>
      {ts.map((t) => (
        <tr key={t.target_idx}>
          <Td className="font-medium">{t.label}</Td><Td className="tabular-nums">{t.n}</Td>
          <Td><Badge tone={t.pass_rate >= 0.8 ? "ok" : t.pass_rate >= 0.5 ? "warn" : "bad"}>{pct(t.pass_rate)}</Badge></Td>
          <Td className="tabular-nums">{score(t.mean_score)}</Td>
          {scorers.map((s) => <Td key={s} className="tabular-nums">{t.scorers[s] ? pct(t.scorers[s].pass_rate) : "-"}</Td>)}
          <Td className="tabular-nums">{fmtMs(t.latency_p50_ms)} / {fmtMs(t.latency_p95_ms)}</Td><Td className="tabular-nums">{fmtUsd(t.total_cost_usd)}</Td>
          <Td className="tabular-nums">{pct(t.error_rate)}</Td><Td className="tabular-nums">{pct(t.fallback_rate)}</Td>
        </tr>
      ))}
    </DataTable>
  );
}

function Results({ run }: { run: EvalRun }) {
  const [failed, setFailed] = useState(false), [target, setTarget] = useState("");
  const q = usePaged<EvalResult>(`/admin/evals/runs/${run.id}/results`, { failed_only: failed || undefined, target: target || undefined, limit: 50 });
  const rows = q.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <Card title="Item results" className="[&>div]:p-0"
      actions={<div className="flex items-center gap-3"><Switch checked={failed} onChange={setFailed} label="Failed only" />
        {run.targets.length > 1 && <Select aria-label="Target" className="h-8 w-40 text-xs" value={target} onChange={(e) => setTarget(e.target.value)}><option value="">All targets</option>{run.targets.map((t) => <option key={t.label ?? t.model} value={t.label ?? t.model}>{t.label ?? t.model}</option>)}</Select>}</div>}>
      {q.isLoading ? <TableSkeleton rows={6} /> : q.error ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : rows.length === 0 ? <EmptyState title={failed ? "No failures" : "No results yet"} /> : (
        <>
          <DataTable head={["Item", "Target", "Result", "Score", "Failed scorers", "Output", "Latency", "Request"]}>
            {rows.map((r) => (
              <tr key={`${r.target_idx}-${r.item_id}`}>
                <Td><code className="font-mono text-xs">{r.item_id}</code></Td><Td>{r.target_label}</Td>
                <Td>{r.status === "error" ? <Badge tone="bad">{r.error_code ?? "error"}</Badge> : <Badge tone={r.passed ? "ok" : "bad"}>{r.passed ? "pass" : "fail"}</Badge>}</Td>
                <Td className="tabular-nums">{score(r.score)}</Td>
                <Td className="text-xs">{r.scores.filter((s) => !s.passed).map((s) => s.name).join(", ") || "-"}</Td>
                <Td className="max-w-xs truncate font-mono text-xs"><span title={r.output ?? ""}>{r.output ?? "-"}</span></Td>
                <Td className="tabular-nums">{fmtMs(r.latency_ms)}</Td>
                <Td>{r.request_id ? <Link className="font-mono text-xs text-brand hover:underline" href={`/logs/${r.request_id}`}>{r.request_id.slice(0, 12)}</Link> : "-"}</Td>
              </tr>
            ))}
          </DataTable>
          <LoadMore q={q} />
        </>
      )}
    </Card>
  );
}

function Compare({ run }: { run: EvalRun }) {
  const q = useApi<EvalCompare>(`/admin/evals/runs/${run.id}/compare`, undefined, run.targets.length > 1 && run.done_units > 0);
  const c = q.data;
  return (
    <Card title="Side-by-side comparison" className="[&>div]:p-0">
      {q.isLoading ? <TableSkeleton rows={4} /> : q.error ? <ErrorState error={q.error} /> : c && (
        <div>
          <div className="grid grid-cols-4 gap-3 border-b border-border p-4 text-center text-sm">
            <div><p className="text-xs text-subtle">{c.a.label} wins</p><p className="text-xl font-semibold text-ok">{c.a_wins}</p></div>
            <div><p className="text-xs text-subtle">Ties</p><p className="text-xl font-semibold">{c.ties}</p></div>
            <div><p className="text-xs text-subtle">{c.b.label} wins</p><p className="text-xl font-semibold text-ok">{c.b_wins}</p></div>
            <div><p className="text-xs text-subtle">Mean diff (A-B), 95% CI</p><p className="text-sm font-semibold tabular-nums">{c.mean_diff.mean >= 0 ? "+" : ""}{c.mean_diff.mean.toFixed(3)} ({c.mean_diff.low.toFixed(3)}..{c.mean_diff.high.toFixed(3)})</p>{c.significant ? <Badge tone="brand">significant</Badge> : <Badge>not significant</Badge>}</div>
          </div>
          <p className="px-4 py-2 text-xs text-subtle">{c.note}</p>
          <DataTable head={["Item", "Winner", `${c.a.label} score`, `${c.b.label} score`, `${c.a.label} output`, `${c.b.label} output`]}>
            {c.items.slice(0, 30).map((i) => (
              <tr key={i.item_id}>
                <Td><code className="font-mono text-xs">{i.item_id}</code></Td><Td><Badge tone={i.winner === "tie" ? "neutral" : "brand"}>{i.winner === "a" ? c.a.label : i.winner === "b" ? c.b.label : "tie"}</Badge></Td>
                <Td className="tabular-nums">{score(i.a_score)}</Td><Td className="tabular-nums">{score(i.b_score)}</Td>
                <Td className="max-w-[14rem] truncate font-mono text-xs">{i.a_output}</Td><Td className="max-w-[14rem] truncate font-mono text-xs">{i.b_output}</Td>
              </tr>
            ))}
          </DataTable>
        </div>
      )}
    </Card>
  );
}

function Gate({ run }: { run: EvalRun }) {
  const peers = useApi<{ items: EvalRun[] }>("/admin/evals/runs", { eval_id: run.eval_id ?? undefined, status: "completed", limit: 50 }, !!run.eval_id);
  const [base, setBase] = useState(""), [minPass, setMinPass] = useState("0.7"), [drop, setDrop] = useState("0.05"), [cost, setCost] = useState("50"), [lat, setLat] = useState("50");
  const gate = useMutation({
    mutationFn: () => api<EvalGateResult>("/admin/evals/gate", { method: "POST", body: { run_id: run.id, baseline_run_id: base, thresholds: { min_pass_rate: Number(minPass), max_score_drop: Number(drop), max_cost_increase_pct: Number(cost), max_p95_latency_increase_pct: Number(lat) } } }),
  });
  const options = (peers.data?.items ?? []).filter((r) => r.id !== run.id);
  return (
    <Card title="Regression gate (CI)">
      <div className="grid gap-3 sm:grid-cols-5">
        <Field label="Baseline run">{(id) => <Select id={id} value={base} onChange={(e) => setBase(e.target.value)}><option value="">Select...</option>{options.map((r) => <option key={r.id} value={r.id}>{r.name ?? r.id}</option>)}</Select>}</Field>
        <Field label="Min pass rate">{(id) => <Input id={id} value={minPass} onChange={(e) => setMinPass(e.target.value)} />}</Field>
        <Field label="Max score drop">{(id) => <Input id={id} value={drop} onChange={(e) => setDrop(e.target.value)} />}</Field>
        <Field label="Max cost +%">{(id) => <Input id={id} value={cost} onChange={(e) => setCost(e.target.value)} />}</Field>
        <Field label="Max p95 latency +%">{(id) => <Input id={id} value={lat} onChange={(e) => setLat(e.target.value)} />}</Field>
      </div>
      <div className="mt-3 flex items-center gap-3">
        <Button variant="primary" disabled={!base || run.status !== "completed"} loading={gate.isPending} onClick={() => gate.mutate()}>Check gate</Button>
        {gate.data && (gate.data.passed
          ? <Badge tone="ok"><CheckCircle2 className="mr-1 h-3 w-3" aria-hidden />gate passed</Badge>
          : <Badge tone="bad"><XCircle className="mr-1 h-3 w-3" aria-hidden />gate failed ({gate.data.violations.length})</Badge>)}
        {gate.error && <span role="alert" className="text-sm text-bad">{errMsg(gate.error)}</span>}
      </div>
      {gate.data && gate.data.violations.length > 0 && <ul className="mt-3 space-y-1 text-sm">{gate.data.violations.map((v, i) => <li key={i} className="text-bad"><strong>{v.target}</strong> {v.message}</li>)}</ul>}
    </Card>
  );
}

export default function RunDetailPage() {
  const { id } = useParams<{ id: string }>();
  const q = useApi<EvalRun>(`/admin/evals/runs/${id}`);
  const qc = useQueryClient();
  const cont = useMutation({ mutationFn: () => api<EvalRun>(`/admin/evals/runs/${id}/continue`, { method: "POST", query: { limit: 50 } }), onSuccess: () => void qc.invalidateQueries() });
  const run = q.data;
  return (
    <>
      <Link href="/evals/runs" className="mb-3 inline-flex items-center gap-1 text-xs text-subtle hover:text-fg"><ArrowLeft className="h-3 w-3" aria-hidden />Evals & runs</Link>
      <PageHeader title={run?.name ?? "Run"} description={id}
        actions={run && <>
          <Badge tone={runTone(run.status)}>{run.status}</Badge>
          {run.status !== "completed" && <Button variant="primary" loading={cont.isPending} onClick={() => cont.mutate()}><FastForward className="h-4 w-4" aria-hidden />Continue</Button>}
          <a className="inline-flex h-9 items-center gap-1.5 rounded-md border border-border bg-surface px-3 text-sm hover:bg-muted" href={`/api/gw/admin/evals/runs/${id}/export?format=csv`}><Download className="h-4 w-4" aria-hidden />CSV</a>
        </>} />
      <EvalsNav />
      {q.isLoading ? <Card><TableSkeleton rows={6} /></Card> : q.error ? <Card><ErrorState error={q.error} retry={() => void q.refetch()} /></Card> : run && (
        <div className="space-y-4">
          {cont.error && <p role="alert" className="text-sm text-bad">{errMsg(cont.error)}</p>}
          {cont.data?.slice?.throttled && <p role="status" className="text-sm text-warn">Gateway limits throttled this slice; press Continue again shortly.</p>}
          <Card title="Progress">
            <div className="flex items-center gap-3">
              <div className="h-2 flex-1 overflow-hidden rounded bg-muted" role="progressbar" aria-valuenow={run.progress.pct} aria-valuemin={0} aria-valuemax={100} aria-label="Run progress"><div className="h-2 bg-brand" style={{ width: `${run.progress.pct}%` }} /></div>
              <span className="text-sm tabular-nums">{run.progress.done_units}/{run.progress.total_units} units ({run.progress.pct}%)</span>
            </div>
            <p className="mt-2 text-xs text-subtle">{run.item_count} items x {run.targets.length} target(s); dataset version {run.dataset_version ?? "inline"}; scorers: {run.scorers.map((s) => s.type).join(", ")}</p>
          </Card>
          <Card title="Per-target aggregates" className="[&>div]:p-0"><Aggregates run={run} /></Card>
          {run.targets.length > 1 && <Compare run={run} />}
          {run.eval_id && <Gate run={run} />}
          <Results run={run} />
        </div>
      )}
    </>
  );
}
