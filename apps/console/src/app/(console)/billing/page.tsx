"use client";
import { Bell, Download, ExternalLink, Plus, Trash2, Upload } from "lucide-react";
import { useState } from "react";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { z } from "zod";
import { Badge, Button, Card, DataTable, EmptyState, Field, Input, Modal, PageHeader, QueryBoundary, Select, Stat, Switch, Tabs, Td, Textarea } from "@/components/ui";
import { ConfirmDialog, Notice, TenantGate, usd } from "@/components/ops-ui";
import { errMsg, fmtAgo, fmtDate, fmtInt } from "@/lib/format";
import { downloadFile, numOrNull, useAction, useZ, zcall } from "@/lib/ops-api";
import * as S from "@/lib/schemas-ops";

type Tab = "showback" | "trends" | "recon" | "alerts";

export default function BillingPage() {
  const [tab, setTab] = useState<Tab>("showback");
  return (
    <>
      <PageHeader title="Billing and analytics" description="Cost allocation, forecasts, invoice reconciliation and alert rules. All costs are gateway-recorded estimates and are not a substitute for the provider invoice."
        actions={<a className="inline-flex h-9 items-center gap-1.5 rounded-md border border-border bg-surface px-3 text-sm hover:bg-muted" href="/api/gw/metrics" target="_blank" rel="noreferrer"><ExternalLink className="h-4 w-4" aria-hidden />Prometheus /metrics</a>} />
      <TenantGate>
        <Tabs<Tab> value={tab} onChange={setTab} tabs={[{ id: "showback", label: "Showback" }, { id: "trends", label: "Trends and forecast" }, { id: "recon", label: "Reconciliation" }, { id: "alerts", label: "Alert rules" }]} />
        {tab === "showback" && <Showback />}
        {tab === "trends" && <Trends />}
        {tab === "recon" && <Recon />}
        {tab === "alerts" && <Alerts />}
      </TenantGate>
    </>
  );
}

const GROUPS = ["application", "tenant", "model", "provider", "api_key", "user", "tag", "use_case"];

function Showback() {
  const [period, setPeriod] = useState(new Date().toISOString().slice(0, 7));
  const [groupBy, setGroupBy] = useState("application");
  const [markup, setMarkup] = useState("0");
  const query = { period, group_by: groupBy, markup_pct: numOrNull(markup) ?? 0 };
  const q = useZ("/admin/billing/showback", S.Showback, query);
  const dl = useAction((format: string) => downloadFile("/admin/billing/showback/export", { ...query, format }, `showback-${period}-${groupBy}.${format}`));
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Period (YYYY-MM)">{(id) => <Input id={id} className="w-36" value={period} onChange={(e) => setPeriod(e.target.value)} pattern="\d{4}-\d{2}" />}</Field>
        <Field label="Group by">{(id) => <Select id={id} className="w-40" value={groupBy} onChange={(e) => setGroupBy(e.target.value)}>{GROUPS.map((g) => <option key={g}>{g}</option>)}</Select>}</Field>
        <Field label="Markup %">{(id) => <Input id={id} className="w-24" inputMode="decimal" value={markup} onChange={(e) => setMarkup(e.target.value)} />}</Field>
        <Button loading={dl.isPending && dl.variables === "csv"} onClick={() => dl.mutate("csv")}><Download className="h-4 w-4" aria-hidden />Download CSV</Button>
        <Button loading={dl.isPending && dl.variables === "json"} onClick={() => dl.mutate("json")}>JSON</Button>
      </div>
      {dl.error && <p role="alert" className="text-sm text-bad">{errMsg(dl.error)}</p>}
      <QueryBoundary q={q} isEmpty={(d) => d.rows.length === 0} empty={<EmptyState title="No spend in this period" hint="Pick another month or make some requests through the gateway." />}>
        {(d) => (
          <>
            <div className="grid gap-3 sm:grid-cols-4">
              <Stat label="Requests" value={fmtInt(d.totals.requests)} /><Stat label="Tokens" value={fmtInt(d.totals.input_tokens + d.totals.output_tokens)} />
              <Stat label="Cost" value={usd(d.totals.cost_usd)} /><Stat label="Charge" value={usd(d.totals.charge_usd)} hint={`markup ${d.markup_pct}%`} />
            </div>
            <Card title={`Cost by ${d.group_by} (${d.period})`} className="[&>div]:p-0">
              <DataTable head={[d.group_by, "Requests", "Input tokens", "Output tokens", "Cost", "Charge", "Share"]}>
                {d.rows.map((r) => <tr key={r.key}><Td className="font-medium">{r.key}</Td><Td className="tabular-nums">{fmtInt(r.requests)}</Td><Td className="tabular-nums">{fmtInt(r.input_tokens)}</Td><Td className="tabular-nums">{fmtInt(r.output_tokens)}</Td><Td className="tabular-nums">{usd(r.cost_usd)}</Td><Td className="tabular-nums">{usd(r.charge_usd)}</Td><Td className="tabular-nums">{r.share_pct}%</Td></tr>)}
              </DataTable>
            </Card>
          </>
        )}
      </QueryBoundary>
      <CostTags />
    </div>
  );
}

function CostTags() {
  const q = useZ("/admin/billing/cost-tags", S.CostTags);
  const [f, setF] = useState({ application_id: "", tag: "", use_case: "" });
  const save = useAction(() => zcall("/admin/billing/cost-tags", z.unknown(), { method: "PUT", body: { application_id: f.application_id.trim(), tag: f.tag || null, use_case: f.use_case || null } }), () => setF({ application_id: "", tag: "", use_case: "" }));
  const del = useAction((app: string) => zcall(`/admin/billing/cost-tags/${encodeURIComponent(app)}`, S.ok, { method: "DELETE" }));
  return (
    <Card title="Cost tags (map applications to teams and use cases)" className="[&>div]:p-0">
      <QueryBoundary q={q} isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No cost tags" hint="Unmapped applications show as untagged in tag and use_case groupings." />}>
        {(d) => <DataTable head={["Application", "Tag", "Use case", "Updated", ""]}>{d.items.map((t) => <tr key={t.application_id}><Td className="font-mono text-xs">{t.application_id}</Td><Td>{t.tag ?? "-"}</Td><Td>{t.use_case ?? "-"}</Td><Td>{fmtAgo(t.updated_at)}</Td><Td><Button size="sm" variant="danger" aria-label={`Remove tag for ${t.application_id}`} onClick={() => del.mutate(t.application_id)}><Trash2 className="h-3.5 w-3.5" aria-hidden /></Button></Td></tr>)}</DataTable>}
      </QueryBoundary>
      <form className="flex flex-wrap items-end gap-3 border-t border-border p-4" onSubmit={(e) => { e.preventDefault(); save.mutate(undefined); }}>
        <Field label="Application id">{(id) => <Input id={id} value={f.application_id} onChange={(e) => setF({ ...f, application_id: e.target.value })} />}</Field>
        <Field label="Tag">{(id) => <Input id={id} value={f.tag} onChange={(e) => setF({ ...f, tag: e.target.value })} />}</Field>
        <Field label="Use case">{(id) => <Input id={id} value={f.use_case} onChange={(e) => setF({ ...f, use_case: e.target.value })} />}</Field>
        <Button type="submit" variant="primary" loading={save.isPending} disabled={!f.application_id.trim() || (!f.tag && !f.use_case)}>Save tag</Button>
        {(save.error || del.error) && <p role="alert" className="text-sm text-bad">{errMsg(save.error ?? del.error)}</p>}
      </form>
    </Card>
  );
}

function Trends() {
  const [days, setDays] = useState("30");
  const [method, setMethod] = useState("linear");
  const [budget, setBudget] = useState("");
  const q = useZ("/admin/billing/trends", S.Trends, { days: Number(days), method, monthly_budget_usd: numOrNull(budget) ?? undefined });
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Window">{(id) => <Select id={id} className="w-32" value={days} onChange={(e) => setDays(e.target.value)}><option value="14">14 days</option><option value="30">30 days</option><option value="60">60 days</option><option value="90">90 days</option></Select>}</Field>
        <Field label="Method">{(id) => <Select id={id} className="w-32" value={method} onChange={(e) => setMethod(e.target.value)}><option value="linear">linear</option><option value="ewma">ewma</option></Select>}</Field>
        <Field label="Monthly budget USD (optional)">{(id) => <Input id={id} className="w-44" inputMode="decimal" value={budget} onChange={(e) => setBudget(e.target.value)} />}</Field>
      </div>
      <QueryBoundary q={q}>
        {(d) => (
          <>
            <Card title="Daily cost" actions={<span className="text-xs text-subtle">total {usd(d.total_usd)}</span>}>
              <div role="img" aria-label="Daily cost line chart" style={{ height: 240 }}>
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={d.series} margin={{ top: 8, right: 8, left: -8, bottom: 0 }}>
                    <CartesianGrid stroke="hsl(var(--border))" strokeDasharray="3 3" vertical={false} />
                    <XAxis dataKey="key" tick={{ fill: "hsl(var(--subtle))", fontSize: 11 }} tickFormatter={(v: string) => v.slice(5)} />
                    <YAxis tick={{ fill: "hsl(var(--subtle))", fontSize: 11 }} tickFormatter={(v: number) => `$${v}`} />
                    <Tooltip contentStyle={{ background: "hsl(var(--surface))", border: "1px solid hsl(var(--border))", borderRadius: 8, fontSize: 12 }} formatter={(v: number) => usd(v)} />
                    <Line dataKey="cost_usd" name="Cost" stroke="hsl(var(--brand))" strokeWidth={2} dot={false} />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </Card>
            <Card title={<span className="flex items-center gap-2">Month-end forecast <Badge tone="warn">estimate</Badge></span>}>
              {d.forecast.status === "ok" && d.forecast.projected_month_end_usd !== null ? (
                <div className="grid gap-3 sm:grid-cols-4">
                  <Stat label="Spent so far" value={usd(d.forecast.spent_month_to_date_usd)} hint={`${d.forecast.days_remaining_incl_today} days left`} />
                  <Stat label="Projected (estimate)" value={usd(d.forecast.projected_month_end_usd)} />
                  <Stat label="Low estimate" value={usd(d.forecast.low_usd)} /><Stat label="High estimate" value={usd(d.forecast.high_usd)} />
                </div>
              ) : <p className="text-sm text-subtle">{d.forecast.label}</p>}
              <p className="mt-3 text-xs text-subtle">{d.forecast.label}{d.forecast.band ? ` Band: ${d.forecast.band}.` : ""}</p>
              {d.budget_burn && <div className="mt-3"><Notice tone={d.budget_burn.will_exceed_budget ? "warn" : "info"}>Budget {usd(d.budget_burn.budget_usd)}: {d.budget_burn.pct_used ?? 0}% used. {d.budget_burn.will_exceed_budget ? "On track to exceed it. " : ""}{d.budget_burn.label}</Notice></div>}
            </Card>
            <div className="grid gap-4 lg:grid-cols-2">
              {([["Top movers by application", d.movers.by_application], ["Top movers by model", d.movers.by_model]] as const).map(([title, rows]) => (
                <Card key={title} title={`${title} (last ${d.movers.window_days}d vs previous)`} className="[&>div]:p-0">
                  {rows.length === 0 ? <EmptyState title="No movement" /> : <DataTable head={["Key", "Current", "Previous", "Change"]}>{rows.map((m) => <tr key={m.key}><Td className="font-medium">{m.key}</Td><Td className="tabular-nums">{usd(m.current_usd)}</Td><Td className="tabular-nums">{usd(m.previous_usd)}</Td><Td><Badge tone={m.delta_usd > 0 ? "warn" : "ok"}>{m.delta_usd > 0 ? "+" : ""}{usd(m.delta_usd)}{m.delta_pct !== null ? ` (${m.delta_pct}%)` : ""}</Badge></Td></tr>)}</DataTable>}
                </Card>
              ))}
            </div>
          </>
        )}
      </QueryBoundary>
    </div>
  );
}

const SAMPLE_CSV = "date,provider,model,input_tokens,output_tokens,cost_usd\n";
function Recon() {
  const [csv, setCsv] = useState(SAMPLE_CSV);
  const [tol, setTol] = useState("2");
  const [provider, setProvider] = useState("");
  const hist = useZ("/admin/billing/reconciliations", S.ReconRunList);
  const run = useAction(() => zcall("/admin/billing/reconciliations", S.Reconciliation, { method: "POST", body: { csv, tolerance_pct: Number(tol) || 2, provider: provider || undefined } }));
  const tone = (s: string) => (s === "match" ? "ok" : s === "variance" ? "warn" : "bad") as "ok" | "warn" | "bad";
  return (
    <div className="space-y-4">
      <Notice>Upload the provider&apos;s invoice or usage export. Lines are matched to gateway-recorded usage by date, provider and model. Variance = gateway minus invoice. Platform admin only.</Notice>
      <Card title="Reconcile an invoice">
        <div className="space-y-3">
          <label className="inline-flex cursor-pointer items-center gap-2 text-sm text-brand"><Upload className="h-4 w-4" aria-hidden />Load CSV file<input type="file" accept=".csv,text/csv" className="sr-only" onChange={(e) => { const f = e.target.files?.[0]; if (f) void f.text().then(setCsv); }} /></label>
          <Field label="CSV (date, provider, model, input_tokens, output_tokens, cost_usd)">{(id) => <Textarea id={id} rows={7} value={csv} onChange={(e) => setCsv(e.target.value)} />}</Field>
          <div className="flex flex-wrap items-end gap-3">
            <Field label="Tolerance %">{(id) => <Input id={id} className="w-24" inputMode="decimal" value={tol} onChange={(e) => setTol(e.target.value)} />}</Field>
            <Field label="Default provider (if column missing)">{(id) => <Input id={id} className="w-48" value={provider} onChange={(e) => setProvider(e.target.value)} />}</Field>
            <Button variant="primary" loading={run.isPending} disabled={csv.trim().split("\n").length < 2} onClick={() => run.mutate(undefined)}>Reconcile</Button>
          </div>
          {run.error && <p role="alert" className="text-sm text-bad">{errMsg(run.error)}</p>}
        </div>
      </Card>
      {run.data && (
        <>
          <div className="grid gap-3 sm:grid-cols-4">
            <Stat label="Invoice" value={usd(run.data.totals.invoice_cost_usd)} /><Stat label="Gateway" value={usd(run.data.totals.gateway_cost_usd)} />
            <Stat label="Variance" value={usd(run.data.totals.variance_usd)} hint={run.data.totals.variance_pct !== null ? `${run.data.totals.variance_pct}%` : undefined} />
            <Stat label="Within tolerance" value={run.data.totals.within_tolerance ? "Yes" : "No"} hint={`tolerance ${run.data.tolerance_pct}%`} />
          </div>
          <Card title="Variance by line" className="[&>div]:p-0">
            <DataTable head={["Date", "Provider", "Model", "Invoice", "Gateway", "Variance", "Variance %", "Status"]}>
              {run.data.lines.map((l, i) => <tr key={i}><Td>{l.date}</Td><Td>{l.provider}</Td><Td>{l.model}</Td><Td className="tabular-nums">{usd(l.invoice_cost_usd)}</Td><Td className="tabular-nums">{usd(l.gateway_cost_usd)}</Td><Td className="tabular-nums">{usd(l.cost_variance_usd)}</Td><Td className="tabular-nums">{l.cost_variance_pct ?? "-"}</Td><Td><Badge tone={tone(l.status)}>{l.status.replaceAll("_", " ")}</Badge></Td></tr>)}
            </DataTable>
          </Card>
        </>
      )}
      <Card title="Previous runs" className="[&>div]:p-0">
        <QueryBoundary q={hist} isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No reconciliation runs yet" />}>
          {(d) => <DataTable head={["Run", "When"]}>{d.items.map((r) => <tr key={r.id}><Td className="font-mono text-xs">{r.id}</Td><Td>{fmtDate(r.created_at)}</Td></tr>)}</DataTable>}
        </QueryBoundary>
      </Card>
    </div>
  );
}

type Rule = z.infer<typeof S.AlertRule>;
function Alerts() {
  const rules = useZ("/admin/alerts/rules", S.AlertRules);
  const hist = useZ("/admin/alerts/history", S.AlertEvents, { limit: 50 });
  const [edit, setEdit] = useState<Rule | "new" | null>(null);
  const [del, setDel] = useState<Rule | null>(null);
  const toggle = useAction((r: Rule) => zcall(`/admin/alerts/rules/${r.id}`, S.AlertRule, { method: "PUT", body: ruleBody(r, { enabled: !r.enabled }) }));
  const remove = useAction((r: Rule) => zcall(`/admin/alerts/rules/${r.id}`, S.ok, { method: "DELETE" }), () => setDel(null));
  const evalNow = useAction(() => zcall("/admin/alerts/evaluate", S.AlertEval, { method: "POST" }));
  return (
    <div className="space-y-4">
      <Card title="Alert rules" actions={<span className="flex gap-2"><Button size="sm" loading={evalNow.isPending} onClick={() => evalNow.mutate(undefined)}><Bell className="h-3.5 w-3.5" aria-hidden />Evaluate now</Button><Button size="sm" variant="primary" onClick={() => setEdit("new")}><Plus className="h-3.5 w-3.5" aria-hidden />New rule</Button></span>} className="[&>div]:p-0">
        {evalNow.data && <p role="status" className="px-4 py-2 text-xs text-subtle">Evaluated {evalNow.data.evaluated} rule(s).</p>}
        {(toggle.error || evalNow.error) && <p role="alert" className="px-4 py-2 text-sm text-bad">{errMsg(toggle.error ?? evalNow.error)}</p>}
        <QueryBoundary q={rules} isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No alert rules" hint="Create a rule for spend, error rate, latency, open breakers or limit denials." />}>
          {(d) => (
            <DataTable head={["Name", "Type", "Condition", "Window", "Severity", "Sink", "Enabled", ""]}>
              {d.items.map((r) => (
                <tr key={r.id}>
                  <Td className="font-medium">{r.name}</Td><Td><Badge tone="brand">{r.type}</Badge></Td><Td className="text-xs">{r.comparator === "gte" ? ">=" : ">"} {r.threshold}{r.unit}</Td><Td>{r.window_minutes}m</Td>
                  <Td><Badge tone={r.severity === "critical" ? "bad" : r.severity === "warning" ? "warn" : "neutral"}>{r.severity}</Badge></Td><Td className="text-xs">{r.sink ? `${r.sink.kind} ${r.sink.url}` : "history only"}</Td>
                  <Td><Switch checked={r.enabled} label={`${r.enabled ? "Disable" : "Enable"} ${r.name}`} onChange={() => toggle.mutate(r)} /></Td>
                  <Td><span className="flex gap-1.5"><Button size="sm" onClick={() => setEdit(r)}>Edit</Button><Button size="sm" variant="danger" aria-label={`Delete ${r.name}`} onClick={() => setDel(r)}><Trash2 className="h-3.5 w-3.5" aria-hidden /></Button></span></Td>
                </tr>
              ))}
            </DataTable>
          )}
        </QueryBoundary>
      </Card>
      <Card title="Alert history" className="[&>div]:p-0">
        <QueryBoundary q={hist} isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No alerts have fired" />}>
          {(d) => (
            <DataTable head={["When", "Rule", "State", "Value", "Threshold", "Severity"]}>
              {d.items.map((e, i) => {
                const x = e as Record<string, unknown>;
                return <tr key={String(x.id ?? i)}><Td>{fmtDate(String(x.fired_at ?? x.created_at ?? ""))}</Td><Td>{String(x.rule_name ?? x.rule_id ?? "-")}</Td><Td><Badge tone={x.state === "firing" ? "bad" : "ok"}>{String(x.state ?? x.action ?? "-")}</Badge></Td><Td className="tabular-nums">{String(x.value ?? "-")}</Td><Td className="tabular-nums">{String(x.threshold ?? "-")}</Td><Td>{String(x.severity ?? "-")}</Td></tr>;
              })}
            </DataTable>
          )}
        </QueryBoundary>
      </Card>
      {edit && <RuleModal rule={edit === "new" ? null : edit} onClose={() => setEdit(null)} />}
      <ConfirmDialog open={!!del} danger title="Delete alert rule" confirmLabel="Delete rule" busy={remove.isPending} error={remove.error ? errMsg(remove.error) : null}
        body={<>Delete <b>{del?.name}</b>? Its history is kept.</>} onConfirm={() => del && remove.mutate(del)} onClose={() => { setDel(null); remove.reset(); }} />
    </div>
  );
}

// The API masks sink URLs on read, so an existing sink is only sent back when the user retypes it.
function ruleBody(r: Rule, over: Record<string, unknown> = {}) {
  return { name: r.name, type: r.type, threshold: r.threshold, comparator: r.comparator, window_minutes: r.window_minutes, severity: r.severity, enabled: r.enabled, cooldown_minutes: r.cooldown_minutes, budget_usd: r.budget_usd ?? null, period: r.period ?? "day", min_requests: r.min_requests ?? 5, sink: null, ...over };
}

function RuleModal({ rule, onClose }: { rule: Rule | null; onClose: () => void }) {
  const [f, setF] = useState({ name: rule?.name ?? "", type: rule?.type ?? "error_rate", threshold: String(rule?.threshold ?? 10), comparator: rule?.comparator ?? "gt", window: String(rule?.window_minutes ?? 15), severity: rule?.severity ?? "warning", cooldown: String(rule?.cooldown_minutes ?? 60), budget: rule?.budget_usd ? String(rule.budget_usd) : "", period: rule?.period ?? "day", sinkKind: "webhook", sinkUrl: "" });
  const save = useAction(() => {
    const body = { name: f.name, type: f.type, threshold: Number(f.threshold), comparator: f.comparator, window_minutes: Number(f.window) || 60, severity: f.severity, cooldown_minutes: Number(f.cooldown) || 0, budget_usd: f.type === "spend_pct" ? numOrNull(f.budget) : null, period: f.period, enabled: rule?.enabled ?? true, sink: f.sinkUrl.trim() ? { kind: f.sinkKind, url: f.sinkUrl.trim() } : null };
    return zcall(rule ? `/admin/alerts/rules/${rule.id}` : "/admin/alerts/rules", S.AlertRule, { method: rule ? "PUT" : "POST", body });
  }, onClose);
  return (
    <Modal open wide onClose={onClose} title={rule ? "Edit alert rule" : "New alert rule"} footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} disabled={!f.name.trim() || !Number.isFinite(Number(f.threshold))} onClick={() => save.mutate(undefined)}>Save rule</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name">{(id) => <Input id={id} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />}</Field>
        <Field label="Type">{(id) => <Select id={id} value={f.type} onChange={(e) => setF({ ...f, type: e.target.value as typeof f.type })}>{S.ALERT_TYPES.map((t) => <option key={t}>{t}</option>)}</Select>}</Field>
        <Field label="Threshold" hint="spend_pct and error_rate are percentages; p95_latency is ms.">{(id) => <Input id={id} inputMode="decimal" value={f.threshold} onChange={(e) => setF({ ...f, threshold: e.target.value })} />}</Field>
        <Field label="Comparator">{(id) => <Select id={id} value={f.comparator} onChange={(e) => setF({ ...f, comparator: e.target.value })}><option value="gt">greater than</option><option value="gte">greater or equal</option></Select>}</Field>
        <Field label="Window (minutes)">{(id) => <Input id={id} inputMode="numeric" value={f.window} onChange={(e) => setF({ ...f, window: e.target.value })} />}</Field>
        <Field label="Cooldown (minutes)">{(id) => <Input id={id} inputMode="numeric" value={f.cooldown} onChange={(e) => setF({ ...f, cooldown: e.target.value })} />}</Field>
        <Field label="Severity">{(id) => <Select id={id} value={f.severity} onChange={(e) => setF({ ...f, severity: e.target.value })}><option>info</option><option>warning</option><option>critical</option></Select>}</Field>
        {f.type === "spend_pct" && <><Field label="Budget USD (blank = tenant policy)">{(id) => <Input id={id} inputMode="decimal" value={f.budget} onChange={(e) => setF({ ...f, budget: e.target.value })} />}</Field><Field label="Budget period">{(id) => <Select id={id} value={f.period} onChange={(e) => setF({ ...f, period: e.target.value })}><option>day</option><option>month</option></Select>}</Field></>}
        <Field label="Notification sink">{(id) => <Select id={id} value={f.sinkKind} onChange={(e) => setF({ ...f, sinkKind: e.target.value })}><option value="webhook">webhook</option><option value="slack">slack</option></Select>}</Field>
        <Field label="Sink URL (HTTPS, optional)" hint={rule?.sink ? `Currently ${rule.sink.url}. Leave blank to remove; retype to keep.` : "Blank = record in history only."}>{(id) => <Input id={id} value={f.sinkUrl} onChange={(e) => setF({ ...f, sinkUrl: e.target.value })} placeholder="https://hooks.example.com/..." />}</Field>
      </div>
      {save.error && <p role="alert" className="text-sm text-bad">{errMsg(save.error)}</p>}
    </Modal>
  );
}
