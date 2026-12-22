"use client";
import { OctagonAlert, Pause, Play, Plus, RotateCcw, Trash2, Pencil, Lock } from "lucide-react";
import { useState } from "react";
import { z } from "zod";
import { Badge, Button, Card, DataTable, EmptyState, Field, Input, Modal, PageHeader, QueryBoundary, Select, Stat, Switch, Tabs, Td } from "@/components/ui";
import { ConfirmDialog, Meterbar, Notice, TenantGate, fmtNum } from "@/components/ops-ui";
import { isPlatformAdmin, useMe } from "@/lib/api";
import { errMsg, fmtAgo, fmtDate } from "@/lib/format";
import { numOrNull, useAction, useZ, zcall } from "@/lib/ops-api";
import * as S from "@/lib/schemas-ops";

const GROUPS: Array<{ title: string; fields: Array<[string, string, "int" | "usd" | "bool"]> }> = [
  { title: "Call and token quotas", fields: [["calls_per_minute", "Calls / minute", "int"], ["calls_per_hour", "Calls / hour", "int"], ["calls_per_day", "Calls / day", "int"], ["calls_per_month", "Calls / month", "int"], ["tokens_per_minute", "Tokens / minute", "int"]] },
  { title: "Spend caps (USD)", fields: [["spend_per_hour_usd", "Spend / hour", "usd"], ["spend_per_day_usd", "Spend / day", "usd"], ["spend_per_month_usd", "Spend / month", "usd"]] },
  { title: "Concurrency and per-user fairness", fields: [["max_concurrent", "Max concurrent (1-256)", "int"], ["user_calls_per_minute", "User calls / minute", "int"], ["user_calls_per_day", "User calls / day", "int"], ["user_tokens_per_minute", "User tokens / minute", "int"]] },
  { title: "Per-request caps", fields: [["max_input_tokens", "Max input tokens", "int"], ["max_output_tokens", "Max output tokens", "int"], ["max_messages", "Max messages", "int"], ["max_tools", "Max tools", "int"], ["max_images", "Max images", "int"], ["max_bulk_items", "Max bulk items", "int"], ["max_batch_items", "Max batch items", "int"], ["max_rag_ingest_docs", "Max RAG docs / collection", "int"], ["max_embedding_inputs", "Max embedding inputs", "int"]] },
  { title: "Run circuit breaker (agents)", fields: [["max_calls_per_run", "Max calls / run", "int"], ["max_tool_iterations_per_run", "Max tool iterations / run", "int"], ["max_run_cost_usd", "Max run cost (USD)", "usd"], ["max_run_tokens", "Max run tokens", "int"], ["max_run_duration_s", "Max run duration (s)", "int"]] },
  { title: "Loop guard", fields: [["loop_max_repeats", "Max identical repeats", "int"], ["loop_window_s", "Window (s, max 3600)", "int"], ["loop_max_tool_repeats", "Max tool repeats (>=2)", "int"]] },
  { title: "Consumer breaker", fields: [["consumer_breaker_threshold", "Error threshold", "int"], ["consumer_breaker_window_s", "Window (s)", "int"], ["consumer_breaker_cooldown_s", "Cooldown (s)", "int"], ["consumer_error_rate_pct", "Error rate % (0-100)", "usd"], ["consumer_error_rate_min_calls", "Min calls for rate", "int"]] },
  { title: "Retries, soft limit, anomaly", fields: [["max_provider_attempts", "Max provider attempts", "int"], ["soft_limit_pct", "Soft limit % (1-100)", "int"], ["anomaly_spike_factor", "Anomaly spike factor (>1)", "usd"], ["auto_throttle", "Auto-throttle on anomaly", "bool"], ["auto_throttle_s", "Auto-throttle seconds (>=10)", "int"]] },
];
const ALL_FIELDS = GROUPS.flatMap((g) => g.fields);
const headline = (p: Record<string, unknown>) => ALL_FIELDS.filter(([k]) => p[k] !== null && p[k] !== undefined && p[k] !== false).slice(0, 4).map(([k, l]) => `${l.split(" (")[0]}: ${fmtNum(typeof p[k] === "number" ? (p[k] as number) : 1)}`).join(", ") || "no limits set";

type Tab = "status" | "policies" | "effective" | "usage" | "pauses" | "tripped";

export default function LimitsPage() {
  const [tab, setTab] = useState<Tab>("status");
  return (
    <>
      <PageHeader title="Limits and safety" description="Rate and spend quotas, per-request caps, agent run breakers, kill switches and tripped consumers. Policies merge tenant, app and key scope; the strictest value wins." />
      <TenantGate>
        <Tabs<Tab> value={tab} onChange={setTab} tabs={[{ id: "status", label: "Status" }, { id: "policies", label: "Policies" }, { id: "effective", label: "Effective limits" }, { id: "usage", label: "Usage meters" }, { id: "pauses", label: "Pauses and kill switch" }, { id: "tripped", label: "Tripped" }]} />
        {tab === "status" && <StatusTab />}
        {tab === "policies" && <PoliciesTab />}
        {tab === "effective" && <EffectiveTab />}
        {tab === "usage" && <UsageTab />}
        {tab === "pauses" && <PausesTab />}
        {tab === "tripped" && <TrippedTab />}
      </TenantGate>
    </>
  );
}

// ---------------------------------------------------------------- status
function StatusTab() {
  const q = useZ("/admin/limits/status", S.LimitStatus);
  return (
    <QueryBoundary q={q}>
      {(d) => (
        <div className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-3">
            <Stat label="Active pauses" value={d.pauses.length} hint={d.pauses.length ? "Traffic is being blocked" : "All traffic flowing"} />
            <Stat label="Tripped runs" value={d.tripped_runs.length} hint="Agent runs stopped by a breaker" />
            <Stat label="Tripped consumers" value={d.tripped_consumers.length} hint="Keys cooling down after errors" />
          </div>
          <Card title="Top consumers today" actions={<span className="text-xs text-subtle">as of {fmtDate(d.generated_at)}</span>} className="[&>div]:p-0">
            {d.top_consumers_today.length === 0 ? <EmptyState title="No traffic recorded today" /> : (
              <DataTable head={["API key", "Requests", "Errors", "Cost"]}>
                {d.top_consumers_today.map((c) => <tr key={c.key}><Td className="font-mono text-xs">{c.key}</Td><Td className="tabular-nums">{fmtNum(c.requests)}</Td><Td className="tabular-nums">{fmtNum(c.errors)}</Td><Td className="tabular-nums">${c.cost_usd.toFixed(2)}</Td></tr>)}
              </DataTable>
            )}
          </Card>
          {d.pauses.length > 0 && <Notice tone="warn">{d.pauses.length} pause(s) active. Manage them under Pauses and kill switch.</Notice>}
        </div>
      )}
    </QueryBoundary>
  );
}

// ---------------------------------------------------------------- policies
function PoliciesTab() {
  const q = useZ("/admin/limits/policies", z.object({ items: z.array(S.LimitPolicy), next_cursor: z.string().nullable().optional() }), { limit: 100 });
  const [edit, setEdit] = useState<S.TLimitPolicy | "new" | null>(null);
  const [del, setDel] = useState<S.TLimitPolicy | null>(null);
  const remove = useAction((id: string) => zcall(`/admin/limits/policies/${id}`, S.ok, { method: "DELETE" }), () => setDel(null));
  return (
    <>
      <Card title="Limit policies" actions={<Button size="sm" variant="primary" onClick={() => setEdit("new")}><Plus className="h-3.5 w-3.5" aria-hidden />New policy</Button>} className="[&>div]:p-0">
        <QueryBoundary q={q} isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No limit policies" hint="Defaults apply. Create a tenant, app or key policy to add quotas and breakers." />}>
          {(d) => (
            <DataTable head={["Name", "Scope", "Target", "Highlights", "State", ""]}>
              {d.items.map((p) => (
                <tr key={p.id}>
                  <Td className="font-medium">{p.name || p.id}</Td>
                  <Td><Badge tone="brand">{p.scope}</Badge></Td>
                  <Td className="font-mono text-xs">{p.scope_id}</Td>
                  <Td className="max-w-md truncate text-xs text-subtle">{headline(p)}</Td>
                  <Td><span className="flex gap-1">{p.enabled ? <Badge tone="ok">enabled</Badge> : <Badge>disabled</Badge>}{p.locked && <Badge tone="warn"><Lock className="mr-1 h-3 w-3" aria-hidden />locked</Badge>}</span></Td>
                  <Td><span className="flex gap-1.5"><Button size="sm" aria-label={`Edit ${p.name || p.id}`} onClick={() => setEdit(p)}><Pencil className="h-3.5 w-3.5" aria-hidden /></Button><Button size="sm" variant="danger" aria-label={`Delete ${p.name || p.id}`} onClick={() => setDel(p)}><Trash2 className="h-3.5 w-3.5" aria-hidden /></Button></span></Td>
                </tr>
              ))}
            </DataTable>
          )}
        </QueryBoundary>
      </Card>
      {edit && <PolicyModal initial={edit === "new" ? null : edit} onClose={() => setEdit(null)} />}
      <ConfirmDialog open={!!del} danger title="Delete limit policy" confirmLabel="Delete policy" busy={remove.isPending} error={remove.error ? errMsg(remove.error) : null}
        body={<>Delete <b>{del?.name || del?.id}</b>? Limits it enforced stop applying immediately.{del?.locked && " This policy is locked by the platform; only a platform admin can delete it."}</>}
        onConfirm={() => del && remove.mutate(del.id)} onClose={() => { setDel(null); remove.reset(); }} />
    </>
  );
}

function PolicyModal({ initial, onClose }: { initial: S.TLimitPolicy | null; onClose: () => void }) {
  const me = useMe();
  const [scope, setScope] = useState<string>(initial?.scope ?? "tenant");
  const [scopeId, setScopeId] = useState(initial && initial.scope !== "tenant" ? initial.scope_id : "");
  const [name, setName] = useState(initial?.name ?? "");
  const [enabled, setEnabled] = useState(initial?.enabled ?? true);
  const [locked, setLocked] = useState(initial?.locked ?? false);
  const [vals, setVals] = useState<Record<string, string>>(() => Object.fromEntries(ALL_FIELDS.map(([k, , t]) => [k, t === "bool" ? String(initial?.[k] === true) : initial?.[k] != null ? String(initial[k]) : ""])));
  const [bad, setBad] = useState<string | null>(null);
  const save = useAction(async () => {
    const body: Record<string, unknown> = { scope, scope_id: scope === "tenant" ? null : scopeId.trim() || null, name, enabled };
    if (isPlatformAdmin(me.data)) body.locked = locked;
    for (const [k, label, t] of ALL_FIELDS) {
      if (t === "bool") { body[k] = vals[k] === "true" ? true : null; continue; }
      const raw = vals[k].trim();
      if (raw && numOrNull(raw) === null) throw new Error(`${label}: not a number`);
      body[k] = numOrNull(raw);
    }
    return zcall(initial ? `/admin/limits/policies/${initial.id}` : "/admin/limits/policies", S.LimitPolicy, { method: initial ? "PUT" : "POST", body });
  }, onClose);
  return (
    <Modal open wide onClose={onClose} title={initial ? "Edit limit policy" : "New limit policy"}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} onClick={() => { setBad(null); save.mutate(undefined, { onError: (e) => setBad(errMsg(e)) }); }}>Save policy</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name">{(id) => <Input id={id} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />}</Field>
        <Field label="Scope" hint="Quota fields count against the scope's own counters.">{(id) => <Select id={id} value={scope} onChange={(e) => setScope(e.target.value)}><option value="tenant">tenant</option><option value="app">app</option><option value="key">api key</option></Select>}</Field>
        {scope !== "tenant" && <Field label={scope === "app" ? "Application id" : "API key id"}>{(id) => <Input id={id} value={scopeId} onChange={(e) => setScopeId(e.target.value)} />}</Field>}
        <div className="flex items-end gap-4"><Switch checked={enabled} onChange={setEnabled} label="Enabled" />{isPlatformAdmin(me.data) && <Switch checked={locked} onChange={setLocked} label="Locked" />}</div>
      </div>
      {GROUPS.map((g) => (
        <fieldset key={g.title} className="space-y-2">
          <legend className="text-xs font-semibold uppercase tracking-wide text-subtle">{g.title}</legend>
          <div className="grid gap-3 sm:grid-cols-3">
            {g.fields.map(([k, label, t]) => t === "bool"
              ? <div key={k} className="flex items-end pb-1.5"><Switch checked={vals[k] === "true"} onChange={(v) => setVals({ ...vals, [k]: String(v) })} label={label} /></div>
              : <Field key={k} label={label}>{(id) => <Input id={id} inputMode="decimal" placeholder="not set" value={vals[k]} onChange={(e) => setVals({ ...vals, [k]: e.target.value })} />}</Field>)}
          </div>
        </fieldset>
      ))}
      {(bad || save.error) && <p role="alert" className="text-sm text-bad">{bad ?? errMsg(save.error)}</p>}
    </Modal>
  );
}

// ---------------------------------------------------------------- effective + usage
function IdsForm({ onApply, withUser }: { onApply: (v: { application_id: string; api_key_id: string; user: string }) => void; withUser?: boolean }) {
  const [v, setV] = useState({ application_id: "", api_key_id: "", user: "" });
  return (
    <form className="mb-4 flex flex-wrap items-end gap-3" onSubmit={(e) => { e.preventDefault(); onApply(v); }}>
      <Field label="Application id (optional)">{(id) => <Input id={id} value={v.application_id} onChange={(e) => setV({ ...v, application_id: e.target.value })} />}</Field>
      <Field label="API key id (optional)">{(id) => <Input id={id} value={v.api_key_id} onChange={(e) => setV({ ...v, api_key_id: e.target.value })} />}</Field>
      {withUser && <Field label="End user (optional)">{(id) => <Input id={id} value={v.user} onChange={(e) => setV({ ...v, user: e.target.value })} />}</Field>}
      <Button type="submit" variant="primary">Apply</Button>
    </form>
  );
}
const setFields = (f: Record<string, unknown>) => Object.entries(f).filter(([, v]) => v !== null && v !== undefined);

function EffectiveTab() {
  const [ids, setIds] = useState({ application_id: "", api_key_id: "", user: "" });
  const q = useZ("/admin/limits/effective", S.EffectiveLimits, { application_id: ids.application_id, api_key_id: ids.api_key_id });
  return (
    <>
      <IdsForm onApply={setIds} />
      <QueryBoundary q={q}>
        {(d) => (
          <div className="space-y-4">
            <div className="flex flex-wrap gap-1.5 text-xs">
              <span className="text-subtle">Sources:</span>{d.sources.length ? d.sources.map((s) => <Badge key={s} tone={d.locked_sources.includes(s) ? "warn" : "brand"}>{s}{d.locked_sources.includes(s) ? " (locked)" : ""}</Badge>) : <span className="text-subtle">none (defaults only)</span>}
            </div>
            <Card title="Per-request and behavioural limits (minimum across matching policies)" className="[&>div]:p-0">
              {setFields(d.flat).length === 0 ? <EmptyState title="No flat limits set" /> : (
                <DataTable head={["Limit", "Value", "Origin"]}>
                  {setFields(d.flat).map(([k, v]) => <tr key={k}><Td className="font-mono text-xs">{k}</Td><Td className="tabular-nums">{String(v)}</Td><Td>{d.defaults_applied.includes(k) ? <Badge>default</Badge> : <Badge tone="brand">policy</Badge>}</Td></tr>)}
                </DataTable>
              )}
            </Card>
            {Object.entries(d.scopes).map(([sc, f]) => (
              <Card key={sc} title={`Quotas at ${sc} scope`} className="[&>div]:p-0">
                {setFields(f).length === 0 ? <EmptyState title="Nothing set at this scope" /> : (
                  <DataTable head={["Limit", "Value"]}>{setFields(f).map(([k, v]) => <tr key={k}><Td className="font-mono text-xs">{k}</Td><Td className="tabular-nums">{String(v)}</Td></tr>)}</DataTable>
                )}
              </Card>
            ))}
          </div>
        )}
      </QueryBoundary>
    </>
  );
}

function UsageTab() {
  const [ids, setIds] = useState({ application_id: "", api_key_id: "", user: "" });
  const q = useZ("/admin/limits/usage", S.UsageMeters, ids);
  return (
    <>
      <IdsForm onApply={setIds} withUser />
      <QueryBoundary q={q} isEmpty={(d) => d.meters.length === 0} empty={<EmptyState title="No quota meters" hint="Meters appear when a quota (calls, tokens, spend, concurrency) is configured for this scope." />}>
        {(d) => (
          <div className="space-y-3">
            {d.throttled && <Notice tone="warn">Auto-throttle is active for this consumer after an anomaly spike.</Notice>}
            {d.paused.length > 0 && <Notice tone="bad">{d.paused.length} pause(s) apply to this scope.</Notice>}
            <div className="grid gap-3 md:grid-cols-2">
              {d.meters.map((m) => (
                <div key={`${m.control}-${m.scope}-${m.window}`} className="rounded-lg border border-border bg-surface p-4">
                  <div className="mb-2 flex items-center justify-between text-sm"><span className="font-medium">{m.control} / {m.scope} / {m.window}</span><Badge tone={m.state === "ok" ? "ok" : m.state === "warning" ? "warn" : "bad"}>{m.state}</Badge></div>
                  <Meterbar pct={m.pct} state={m.state} />
                  <p className="mt-2 flex justify-between text-xs text-subtle"><span>{fmtNum(m.used)} of {fmtNum(m.limit)} ({m.pct}%)</span><span>{m.resets_in_s ? `resets in ${Math.round(m.resets_in_s / 60)}m` : "live"}</span></p>
                </div>
              ))}
            </div>
          </div>
        )}
      </QueryBoundary>
    </>
  );
}

// ---------------------------------------------------------------- pauses
function PausesTab() {
  const me = useMe();
  const platform = isPlatformAdmin(me.data);
  const q = useZ("/admin/limits/pauses", z.array(S.PauseRecord));
  const [open, setOpen] = useState(false);
  const [resume, setResume] = useState<S.TPause | null>(null);
  const [kill, setKill] = useState(false);
  const act = useAction((v: { path: string; body: unknown; schema: z.ZodTypeAny }) => zcall(v.path, v.schema, { method: "POST", body: v.body }), () => { setResume(null); setKill(false); setOpen(false); });
  const resumeBody = (p: S.TPause) => ({ kind: p.kind, target: p.kind === "app" ? p.target.split("/").slice(1).join("/") : p.target, tenant_id: p.tenant_id ?? undefined });
  return (
    <div className="space-y-4">
      {platform && (
        <Card title="Global kill switch">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="max-w-xl text-sm text-subtle">Immediately blocks every request through the gateway for all tenants until resumed. Use during an incident or runaway spend event.</p>
            <Button variant="danger" onClick={() => setKill(true)}><OctagonAlert className="h-4 w-4" aria-hidden />Pause all traffic</Button>
          </div>
        </Card>
      )}
      <Card title="Active pauses" actions={<Button size="sm" variant="primary" onClick={() => setOpen(true)}><Pause className="h-3.5 w-3.5" aria-hidden />New pause</Button>} className="[&>div]:p-0">
        <QueryBoundary q={q} isEmpty={(d) => d.length === 0} empty={<EmptyState title="Nothing is paused" hint="Pause a tenant, app, key, model or provider to block its traffic without deleting configuration." />}>
          {(d) => (
            <DataTable head={["Kind", "Target", "Reason", "By", "Created", "Expires", ""]}>
              {d.map((p) => (
                <tr key={p.id}>
                  <Td><Badge tone={p.kind === "global" ? "bad" : "warn"}>{p.kind}</Badge></Td><Td className="font-mono text-xs">{p.target}</Td>
                  <Td className="max-w-xs truncate">{p.reason || "-"}</Td><Td>{p.created_by}{p.locked && <Lock className="ml-1 inline h-3 w-3 text-warn" aria-label="locked by platform" />}</Td>
                  <Td>{fmtAgo(p.created_at)}</Td><Td>{p.expires_at ? fmtDate(p.expires_at) : "manual"}</Td>
                  <Td><Button size="sm" onClick={() => setResume(p)}><Play className="h-3.5 w-3.5" aria-hidden />Resume</Button></Td>
                </tr>
              ))}
            </DataTable>
          )}
        </QueryBoundary>
      </Card>
      {open && <PauseModal platform={platform} busy={act.isPending} error={act.error ? errMsg(act.error) : null} onClose={() => { setOpen(false); act.reset(); }} onSubmit={(body) => act.mutate({ path: "/admin/limits/pause", body, schema: S.PauseRecord })} />}
      <ConfirmDialog open={!!resume} title="Resume traffic" confirmLabel="Resume" busy={act.isPending} error={act.error ? errMsg(act.error) : null}
        body={<>Resume <b>{resume?.kind}</b> <code className="font-mono text-xs">{resume?.target}</code>? Requests start flowing again immediately.</>}
        onConfirm={() => resume && act.mutate({ path: "/admin/limits/resume", body: resumeBody(resume), schema: S.ok })} onClose={() => { setResume(null); act.reset(); }} />
      <ConfirmDialog open={kill} danger phrase="PAUSE ALL" title="Pause ALL gateway traffic" confirmLabel="Pause everything" busy={act.isPending} error={act.error ? errMsg(act.error) : null}
        body={<>This is a platform-wide kill switch. Every tenant will receive <code className="font-mono text-xs">service_paused</code> errors until you resume the global pause.</>}
        onConfirm={() => act.mutate({ path: "/admin/limits/pause", body: { kind: "global", target: "*", reason: "Global kill switch from console" }, schema: S.PauseRecord })} onClose={() => { setKill(false); act.reset(); }} />
    </div>
  );
}

function PauseModal({ platform, busy, error, onClose, onSubmit }: { platform: boolean; busy: boolean; error: string | null; onClose: () => void; onSubmit: (b: Record<string, unknown>) => void }) {
  const [kind, setKind] = useState<string>("app");
  const [target, setTarget] = useState("");
  const [reason, setReason] = useState("");
  const [mins, setMins] = useState("");
  const kinds = platform ? S.PAUSE_KINDS.filter((k) => k !== "global") : (["tenant", "app", "key"] as const);
  const hints: Record<string, string> = { tenant: "Tenant id (current scope if empty)", app: "Application id", key: "API key id", model: "Model alias", provider: "Provider name, e.g. openai" };
  return (
    <Modal open onClose={onClose} title="Pause traffic" footer={<><Button onClick={onClose}>Cancel</Button><Button variant="danger" loading={busy} disabled={kind !== "tenant" && !target.trim()} onClick={() => onSubmit({ kind, target: target.trim() || "*", reason, expires_in_s: mins ? Math.round(Number(mins) * 60) : null })}>Pause</Button></>}>
      <Field label="Kind">{(id) => <Select id={id} value={kind} onChange={(e) => setKind(e.target.value)}>{kinds.map((k) => <option key={k} value={k}>{k}</option>)}</Select>}</Field>
      <Field label="Target" hint={hints[kind]}>{(id) => <Input id={id} value={target} onChange={(e) => setTarget(e.target.value)} />}</Field>
      <Field label="Reason">{(id) => <Input id={id} value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />}</Field>
      <Field label="Auto-resume after (minutes, optional)">{(id) => <Input id={id} inputMode="numeric" value={mins} onChange={(e) => setMins(e.target.value)} />}</Field>
      {error && <p role="alert" className="text-sm text-bad">{error}</p>}
    </Modal>
  );
}

// ---------------------------------------------------------------- tripped
function TrippedTab() {
  const runs = useZ("/admin/limits/runs/tripped", z.array(S.TripRecord));
  const cons = useZ("/admin/limits/consumers/tripped", z.array(S.TripRecord));
  const [reset, setReset] = useState<S.TTrip | null>(null);
  const act = useAction((t: S.TTrip) => t.kind === "run"
    ? zcall(`/admin/limits/runs/${encodeURIComponent(t.subject)}/reset`, S.ok, { method: "POST", query: { application_id: t.application_id } })
    : zcall("/admin/limits/consumers/reset", S.ok, { method: "POST", body: { application_id: t.application_id, api_key_id: t.subject.split("/").pop() } }), () => setReset(null));
  const table = (q: typeof runs, label: string) => (
    <Card title={label} className="[&>div]:p-0">
      <QueryBoundary q={q} isEmpty={(d) => d.length === 0} empty={<EmptyState title="None tripped" />}>
        {(d) => (
          <DataTable head={["Subject", "App", "Why", "Tripped", "Cools down", ""]}>
            {d.map((t) => (
              <tr key={t.id}>
                <Td className="font-mono text-xs">{t.subject}</Td><Td>{t.application_id ?? "-"}</Td>
                <Td className="max-w-xs truncate text-xs">{Object.entries(t.details).map(([k, v]) => `${k}=${String(v)}`).join(" ")}</Td>
                <Td>{fmtAgo(t.tripped_at)}</Td><Td>{fmtDate(t.expires_at)}</Td>
                <Td><Button size="sm" onClick={() => setReset(t)}><RotateCcw className="h-3.5 w-3.5" aria-hidden />Reset</Button></Td>
              </tr>
            ))}
          </DataTable>
        )}
      </QueryBoundary>
    </Card>
  );
  return (
    <div className="space-y-4">
      {table(runs, "Tripped agent runs")}
      {table(cons, "Tripped consumers")}
      <ConfirmDialog open={!!reset} title={`Reset tripped ${reset?.kind ?? ""}`} confirmLabel="Reset" busy={act.isPending} error={act.error ? errMsg(act.error) : null}
        body={<>Clear the breaker for <code className="font-mono text-xs">{reset?.subject}</code>? The same limits still apply, so it may trip again if the cause persists.</>}
        onConfirm={() => reset && act.mutate(reset)} onClose={() => { setReset(null); act.reset(); }} />
    </div>
  );
}
