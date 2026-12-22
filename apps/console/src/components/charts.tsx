"use client";
import { Bar, CartesianGrid, ComposedChart, Legend, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { UsageSummary } from "@/lib/types";
import { fmtCompact, fmtUsd } from "@/lib/format";

const C = { brand: "hsl(var(--brand))", warn: "hsl(var(--warn))", grid: "hsl(var(--border))", text: "hsl(var(--subtle))" };

export function CostRequestsChart({ series, height = 260 }: { series: UsageSummary["series"]; height?: number }) {
  return (
    <div role="img" aria-label="Requests and cost chart" style={{ height }}>
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={series} margin={{ top: 8, right: 8, left: -8, bottom: 0 }}>
          <CartesianGrid stroke={C.grid} strokeDasharray="3 3" vertical={false} />
          <XAxis dataKey="key" tick={{ fill: C.text, fontSize: 11 }} tickFormatter={(v: string) => (/^\d{4}-\d\d-\d\d$/.test(v) ? v.slice(5) : v)} />
          <YAxis yAxisId="l" tick={{ fill: C.text, fontSize: 11 }} tickFormatter={fmtCompact} />
          <YAxis yAxisId="r" orientation="right" tick={{ fill: C.text, fontSize: 11 }} tickFormatter={(v: number) => `$${v}`} />
          <Tooltip contentStyle={{ background: "hsl(var(--surface))", border: "1px solid hsl(var(--border))", borderRadius: 8, fontSize: 12 }}
            formatter={(v: number, n: string) => (n === "Cost" ? fmtUsd(v) : v.toLocaleString())} />
          <Legend wrapperStyle={{ fontSize: 12 }} />
          <Bar yAxisId="l" dataKey="requests" name="Requests" fill={C.brand} radius={[3, 3, 0, 0]} />
          <Line yAxisId="r" dataKey="cost_usd" name="Cost" stroke={C.warn} strokeWidth={2} dot={false} />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}

export function HBarChart({ rows, dataKey, name, format = fmtCompact }: { rows: Array<{ key: string } & Record<string, number | string>>; dataKey: string; name: string; format?: (n: number) => string }) {
  return (
    <div role="img" aria-label={`${name} by group`} style={{ height: Math.max(160, rows.length * 34 + 30) }}>
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={rows} layout="vertical" margin={{ top: 4, right: 16, left: 8, bottom: 0 }}>
          <CartesianGrid stroke={C.grid} strokeDasharray="3 3" horizontal={false} />
          <XAxis type="number" tick={{ fill: C.text, fontSize: 11 }} tickFormatter={format} />
          <YAxis type="category" dataKey="key" width={110} tick={{ fill: C.text, fontSize: 11 }} />
          <Tooltip contentStyle={{ background: "hsl(var(--surface))", border: "1px solid hsl(var(--border))", borderRadius: 8, fontSize: 12 }} formatter={(v: number) => format(v)} />
          <Bar dataKey={dataKey} name={name} fill={C.brand} radius={[0, 3, 3, 0]} />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}

export interface TrendSeries { key: string; name: string; color?: string }
/** Multi-series line chart over rows keyed by `x`. Values in 0..1 render as percentages when `pct`. */
export function TrendChart({ rows, x, series, pct = true, height = 220, label }: { rows: Array<Record<string, number | string | null>>; x: string; series: TrendSeries[]; pct?: boolean; height?: number; label: string }) {
  const palette = [C.brand, C.warn, "hsl(var(--ok))", "hsl(var(--bad))"];
  const fmt = (v: number) => (pct ? `${Math.round(v * 100)}%` : String(v));
  return (
    <div role="img" aria-label={label} style={{ height }}>
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={rows} margin={{ top: 8, right: 8, left: -8, bottom: 0 }}>
          <CartesianGrid stroke={C.grid} strokeDasharray="3 3" vertical={false} />
          <XAxis dataKey={x} tick={{ fill: C.text, fontSize: 11 }} tickFormatter={(v: string) => (/^\d{4}-\d\d-\d\d/.test(v) ? v.slice(5, 10) : v)} />
          <YAxis tick={{ fill: C.text, fontSize: 11 }} domain={pct ? [0, 1] : ["auto", "auto"]} tickFormatter={fmt} />
          <Tooltip contentStyle={{ background: "hsl(var(--surface))", border: "1px solid hsl(var(--border))", borderRadius: 8, fontSize: 12 }} formatter={(v: number) => fmt(v)} />
          <Legend wrapperStyle={{ fontSize: 12 }} />
          {series.map((s, i) => <Line key={s.key} dataKey={s.key} name={s.name} stroke={s.color ?? palette[i % palette.length]} strokeWidth={2} dot={{ r: 2 }} connectNulls />)}
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}
