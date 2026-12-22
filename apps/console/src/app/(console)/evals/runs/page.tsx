"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Play } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Badge, Button, Card, DataTable, EmptyState, ErrorState, LoadMore, PageHeader, TableSkeleton, Td } from "@/components/ui";
import { EvalsNav, pct, runTone } from "@/components/evals-nav";
import { api, usePaged } from "@/lib/api";
import { errMsg, fmtDate } from "@/lib/format";
import type { EvalDef, EvalRun } from "@/lib/types";

export default function RunsPage() {
  const evals = usePaged<EvalDef>("/admin/evals/evals", { limit: 100 });
  const runs = usePaged<EvalRun>("/admin/evals/runs", { limit: 30 });
  const qc = useQueryClient();
  const router = useRouter();
  const start = useMutation({
    mutationFn: (id: string) => api<EvalRun>("/admin/evals/runs", { method: "POST", body: { eval_id: id, process_limit: 50 } }),
    onSuccess: (r) => { void qc.invalidateQueries(); router.push(`/evals/runs/${r.id}`); },
  });
  const ev = evals.data?.pages.flatMap((p) => p.items) ?? [];
  const rs = runs.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <>
      <PageHeader title="Evals & runs" description="An eval = dataset x targets (model/route, prompt template) x scorers. Runs go through the real gateway pipeline with your identity." />
      <EvalsNav />
      <div className="space-y-4">
        {start.error && <p role="alert" className="text-sm text-bad">{errMsg(start.error)}</p>}
        <Card title="Evals" className="[&>div]:p-0">
          {evals.isLoading ? <TableSkeleton /> : evals.error ? <ErrorState error={evals.error} retry={() => void evals.refetch()} /> : ev.length === 0 ? <EmptyState title="No evals defined" hint="Create one with POST /admin/evals/evals." /> : (
            <DataTable head={["Name", "Targets", "Scorers", "Description", ""]}>
              {ev.map((e) => (
                <tr key={e.id}>
                  <Td className="font-medium">{e.name}</Td>
                  <Td>{e.targets.map((t) => <Badge key={t.label ?? t.model} tone="brand">{t.label ?? t.model}</Badge>)}</Td>
                  <Td className="max-w-xs truncate font-mono text-xs">{e.scorers.map((s) => s.type).join(", ")}</Td>
                  <Td className="max-w-xs truncate text-subtle">{e.description ?? "-"}</Td>
                  <Td><Button size="sm" variant="primary" loading={start.isPending && start.variables === e.id} onClick={() => start.mutate(e.id)}><Play className="h-3.5 w-3.5" aria-hidden />Run now</Button></Td>
                </tr>
              ))}
            </DataTable>
          )}
        </Card>
        <Card title="Runs" className="[&>div]:p-0">
          {runs.isLoading ? <TableSkeleton /> : runs.error ? <ErrorState error={runs.error} retry={() => void runs.refetch()} /> : rs.length === 0 ? <EmptyState title="No runs yet" /> : (
            <>
              <DataTable head={["Run", "Status", "Progress", "Pass rate per target", "Created"]}>
                {rs.map((r) => (
                  <tr key={r.id}>
                    <Td><Link className="text-brand hover:underline" href={`/evals/runs/${r.id}`}>{r.name ?? r.id}</Link></Td>
                    <Td><Badge tone={runTone(r.status)}>{r.status}</Badge></Td>
                    <Td className="tabular-nums">{r.progress.done_units}/{r.progress.total_units} ({r.progress.pct}%)</Td>
                    <Td className="text-xs">{(r.aggregates.targets ?? []).map((t) => `${t.label} ${pct(t.pass_rate)}`).join("  |  ") || "-"}</Td>
                    <Td>{fmtDate(r.created_at)}</Td>
                  </tr>
                ))}
              </DataTable>
              <LoadMore q={runs} />
            </>
          )}
        </Card>
      </div>
    </>
  );
}
