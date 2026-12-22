"use client";
import { useMemo, useState } from "react";
import { CostRequestsChart, HBarChart } from "@/components/charts";
import { Card, DataTable, PageHeader, QueryBoundary, Select, Stat, Td } from "@/components/ui";
import { useApi } from "@/lib/api";
import { daysAgoIso, fmtCompact, fmtMs, fmtUsd } from "@/lib/format";
import type { UsageGroupBy, UsageSummary } from "@/lib/types";

export default function UsagePage() {
  const [groupBy, setGroupBy] = useState<UsageGroupBy>("day");
  const [days, setDays] = useState(14);
  const from = useMemo(() => daysAgoIso(days), [days]);
  const q = useApi<UsageSummary>("/admin/usage/summary", { group_by: groupBy, from });
  return (
    <>
      <PageHeader title="Usage" description="Aggregated from request logs."
        actions={<>
          <Select aria-label="Group by" className="w-40" value={groupBy} onChange={(e) => setGroupBy(e.target.value as UsageGroupBy)}>
            {(["day", "model", "application", "provider", "api_key"] as const).map((g) => <option key={g} value={g}>By {g.replace("_", " ")}</option>)}
          </Select>
          <Select aria-label="Period" className="w-36" value={days} onChange={(e) => setDays(Number(e.target.value))}><option value={7}>Last 7 days</option><option value={14}>Last 14 days</option><option value={30}>Last 30 days</option></Select>
        </>} />
      <QueryBoundary q={q} isEmpty={(d) => d.series.length === 0} empty={<Card><p className="py-10 text-center text-sm text-subtle">No usage in this period.</p></Card>}>
        {(d) => (
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              <Stat label="Requests" value={fmtCompact(d.totals.requests)} /><Stat label="Cost" value={fmtUsd(d.totals.cost_usd)} />
              <Stat label="Tokens" value={fmtCompact(d.totals.input_tokens + d.totals.output_tokens)} /><Stat label="p95 latency" value={fmtMs(d.totals.p95_latency_ms)} />
            </div>
            <div className="grid gap-4 lg:grid-cols-2">
              <Card title="Requests and cost">{groupBy === "day" ? <CostRequestsChart series={d.series} /> : <HBarChart rows={d.series} dataKey="requests" name="Requests" />}</Card>
              <Card title="Cost (USD)"><HBarChart rows={d.series} dataKey="cost_usd" name="Cost" format={fmtUsd} /></Card>
            </div>
            <Card title="Breakdown" className="[&>div]:p-0">
              <DataTable head={[groupBy.replace("_", " "), "Requests", "Input tokens", "Output tokens", "Cost", "Errors", "Avg latency"]}>
                {d.series.map((s) => (
                  <tr key={s.key}><Td className="font-medium">{s.key}</Td><Td className="tabular-nums">{s.requests}</Td><Td className="tabular-nums">{s.input_tokens.toLocaleString()}</Td><Td className="tabular-nums">{s.output_tokens.toLocaleString()}</Td><Td className="tabular-nums">{fmtUsd(s.cost_usd)}</Td><Td className="tabular-nums">{s.errors}</Td><Td className="tabular-nums">{fmtMs(s.avg_latency_ms)}</Td></tr>
                ))}
              </DataTable>
            </Card>
          </div>
        )}
      </QueryBoundary>
    </>
  );
}
