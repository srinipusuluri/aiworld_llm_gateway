"use client";
import { useMemo } from "react";
import { CostRequestsChart, HBarChart } from "@/components/charts";
import { Card, ErrorState, PageHeader, QueryBoundary, Skeleton, Stat } from "@/components/ui";
import { useApi } from "@/lib/api";
import { daysAgoIso, fmtCompact, fmtMs, fmtUsd } from "@/lib/format";
import type { UsageSummary } from "@/lib/types";

export default function DashboardPage() {
  const from = useMemo(() => daysAgoIso(14), []);
  const daily = useApi<UsageSummary>("/admin/usage/summary", { group_by: "day", from });
  const byModel = useApi<UsageSummary>("/admin/usage/summary", { group_by: "model", from });
  const t = daily.data?.totals;
  const rate = (n: number) => (t && t.requests ? `${((n / t.requests) * 100).toFixed(1)}%` : "0%");

  return (
    <>
      <PageHeader title="Dashboard" description="Last 14 days across the selected tenant scope." />
      {daily.error ? <Card><ErrorState error={daily.error} retry={() => void daily.refetch()} /></Card> : (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
          {daily.isLoading || !t ? Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-24" />) : (
            <>
              <Stat label="Requests" value={fmtCompact(t.requests)} hint={`${t.blocked} blocked`} />
              <Stat label="Cost" value={fmtUsd(t.cost_usd)} />
              <Stat label="Tokens" value={fmtCompact(t.input_tokens + t.output_tokens)} hint={`${fmtCompact(t.input_tokens)} in / ${fmtCompact(t.output_tokens)} out`} />
              <Stat label="Errors" value={t.errors} hint={`${rate(t.errors)} error rate`} />
              <Stat label="Cache hits" value={t.cache_hits} hint={`${rate(t.cache_hits)} hit rate`} />
              <Stat label="p95 latency" value={fmtMs(t.p95_latency_ms)} hint={`avg ${fmtMs(t.avg_latency_ms)}`} />
            </>
          )}
        </div>
      )}
      <div className="mt-4 grid gap-4 lg:grid-cols-3">
        <Card title="Requests and cost per day" className="lg:col-span-2">
          <QueryBoundary q={daily} isEmpty={(d) => d.series.length === 0} empty={<p className="py-10 text-center text-sm text-subtle">No traffic in this period.</p>}>
            {(d) => <CostRequestsChart series={d.series} />}
          </QueryBoundary>
        </Card>
        <Card title="Top models by requests">
          <QueryBoundary q={byModel} isEmpty={(d) => d.series.length === 0} empty={<p className="py-10 text-center text-sm text-subtle">No data.</p>}>
            {(d) => <HBarChart rows={d.series.slice(0, 8)} dataKey="requests" name="Requests" />}
          </QueryBoundary>
        </Card>
      </div>
    </>
  );
}
