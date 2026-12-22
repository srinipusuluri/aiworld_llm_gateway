"use client";
import { AlertTriangle } from "lucide-react";
import Link from "next/link";
import { Badge, Card, DataTable, EmptyState, ErrorState, PageHeader, Stat, TableSkeleton, Td } from "@/components/ui";
import { TrendChart } from "@/components/charts";
import { EvalsNav, pct, score } from "@/components/evals-nav";
import { useApi } from "@/lib/api";
import { fmtDate } from "@/lib/format";
import type { EvalOverview } from "@/lib/types";

export default function EvalsOverviewPage() {
  const q = useApi<EvalOverview>("/admin/evals/overview");
  const o = q.data;
  // merge per-eval points into one row per day
  const days = new Map<string, Record<string, number | string>>();
  o?.pass_rate_trend.forEach((e) => e.points.forEach((p) => {
    const d = p.created_at.slice(0, 10);
    days.set(d, { ...(days.get(d) ?? { day: d }), [e.name]: p.pass_rate });
  }));
  const passRows = [...days.values()].sort((a, b) => String(a.day).localeCompare(String(b.day)));
  const lastPass = o?.pass_rate_trend.map((e) => e.points.at(-1)?.pass_rate).filter((x): x is number => x !== undefined) ?? [];
  const avgPass = lastPass.length ? lastPass.reduce((a, b) => a + b, 0) / lastPass.length : null;
  return (
    <>
      <PageHeader title="Evals" description="Offline dataset evals, online scoring of production requests and user feedback." />
      <EvalsNav />
      {q.isLoading ? <Card><TableSkeleton rows={6} /></Card> : q.error ? <Card><ErrorState error={q.error} retry={() => void q.refetch()} /></Card> : o && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            <Stat label="Datasets" value={o.counts.datasets} hint={`${o.counts.evals} evals`} />
            <Stat label="Runs" value={o.counts.runs} hint={`${o.counts.completed_runs} completed`} />
            <Stat label="Latest pass rate" value={pct(avgPass)} hint="mean of each eval's last run" />
            <Stat label="Online score (14d)" value={score(o.online_totals.mean_score)} hint={`${o.counts.online_scored.toLocaleString()} scored`} />
            <Stat label="Thumbs-up rate" value={pct(o.feedback.thumbs_up_rate)} hint={`${o.feedback.count} feedback`} />
            <Stat label="Regressions" value={<span className={o.regressions.length ? "text-bad" : "text-ok"}>{o.regressions.length}</span>} hint="latest vs previous run" />
          </div>
          {o.regressions.length > 0 && (
            <Card title={<span className="inline-flex items-center gap-1.5 text-bad"><AlertTriangle className="h-4 w-4" aria-hidden />Regressions flagged</span>} className="[&>div]:p-0">
              <DataTable head={["Eval", "Target", "Pass rate", "Previous", "Score", "Run"]}>
                {o.regressions.map((r) => (
                  <tr key={`${r.run_id}-${r.target}`}>
                    <Td>{r.eval_name}</Td><Td><Badge tone="bad">{r.target}</Badge></Td>
                    <Td className="tabular-nums text-bad">{pct(r.pass_rate)}</Td><Td className="tabular-nums">{pct(r.baseline_pass_rate)}</Td>
                    <Td className="tabular-nums">{score(r.mean_score)} <span className="text-subtle">(was {score(r.baseline_mean_score)})</span></Td>
                    <Td><Link className="font-mono text-xs text-brand hover:underline" href={`/evals/runs/${r.run_id}`}>{r.run_id.slice(0, 18)}</Link></Td>
                  </tr>
                ))}
              </DataTable>
            </Card>
          )}
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Offline pass rate per eval, by run">
              {passRows.length === 0 ? <EmptyState title="No completed runs yet" hint="Open Evals & runs and press Run now." /> :
                <TrendChart label="Pass rate per eval across runs" rows={passRows} x="day" series={o.pass_rate_trend.map((e) => ({ key: e.name, name: e.name }))} />}
            </Card>
            <Card title="Online score and error rate (daily)">
              {o.online_trend.length === 0 ? <EmptyState title="No online scores yet" hint="Use Online > Score recent requests." /> :
                <TrendChart label="Online quality score trend" rows={o.online_trend as unknown as Array<Record<string, number | string>>} x="day"
                  series={[{ key: "mean_score", name: "Mean score" }, { key: "error_rate", name: "Error rate" }, { key: "slow_rate", name: "Slow rate" }]} />}
            </Card>
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="User feedback">
              <dl className="grid grid-cols-3 gap-3 text-sm">
                <div><dt className="text-xs text-subtle">Thumbs up</dt><dd className="text-lg font-semibold">{pct(o.feedback.thumbs_up_rate)}</dd></div>
                <div><dt className="text-xs text-subtle">Avg 1-5 score</dt><dd className="text-lg font-semibold">{o.feedback.avg_score ?? "-"}</dd></div>
                <div><dt className="text-xs text-subtle">Responses</dt><dd className="text-lg font-semibold">{o.feedback.count}</dd></div>
              </dl>
              <div className="mt-3 flex flex-wrap gap-1.5">{o.feedback.top_labels.map((l) => <Badge key={l.label} tone="brand">{l.label} x{l.count}</Badge>)}{o.feedback.top_labels.length === 0 && <span className="text-sm text-subtle">No labels yet</span>}</div>
            </Card>
            <Card title="Top failing categories (online)">
              {o.top_failing_categories.length === 0 ? <p className="text-sm text-subtle">None. Everything scored clean.</p> : (
                <ul className="space-y-1.5 text-sm">{o.top_failing_categories.map((c) => <li key={c.category} className="flex justify-between"><code className="font-mono text-xs">{c.category}</code><span className="tabular-nums text-subtle">{c.count}</span></li>)}</ul>
              )}
            </Card>
          </div>
          <Card title="Recent runs" className="[&>div]:p-0">
            <DataTable head={["Run", "Status", "Progress", "Best pass rate", "Created"]}>
              {o.recent_runs.map((r) => (
                <tr key={r.id}>
                  <Td><Link className="text-brand hover:underline" href={`/evals/runs/${r.id}`}>{r.name ?? r.id}</Link></Td>
                  <Td><Badge tone={r.status === "completed" ? "ok" : r.status === "failed" ? "bad" : "warn"}>{r.status}</Badge></Td>
                  <Td className="tabular-nums">{r.progress.done_units}/{r.progress.total_units}</Td>
                  <Td className="tabular-nums">{pct(Math.max(0, ...(r.aggregates.targets ?? []).map((t) => t.pass_rate)))}</Td>
                  <Td>{fmtDate(r.created_at)}</Td>
                </tr>
              ))}
            </DataTable>
          </Card>
        </div>
      )}
    </>
  );
}
