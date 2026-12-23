"use client";
import { Download, Eraser, Play, Save } from "lucide-react";
import { useEffect, useState } from "react";
import { Badge, Button, Card, DataTable, EmptyState, Field, Input, PageHeader, QueryBoundary, Select, Switch, Tabs, Td } from "@/components/ui";
import { ConfirmDialog, Json, Notice, TenantGate } from "@/components/ops-ui";
import { isPlatformAdmin, useMe, useScope } from "@/lib/api";
import { errMsg, fmtDate } from "@/lib/format";
import { downloadFile, numOrNull, saveJson, useAction, useZ, zcall } from "@/lib/ops-api";
import * as S from "@/lib/schemas-ops";

type Tab = "policy" | "purge" | "erasure" | "export" | "regions";

export default function GovernancePage() {
  const [tab, setTab] = useState<Tab>("policy");
  return (
    <>
      <PageHeader title="Data governance" description="Retention, legal hold, residency, subject erasure with receipts, tenant export and offboarding. Destructive actions support dry runs and require explicit confirmation." />
      <TenantGate>
        <Tabs<Tab> value={tab} onChange={setTab} tabs={[{ id: "policy", label: "Policy" }, { id: "purge", label: "Retention purge" }, { id: "erasure", label: "Subject erasure" }, { id: "export", label: "Export and offboard" }, { id: "regions", label: "Regions" }]} />
        {tab === "policy" && <PolicyTab />}
        {tab === "purge" && <PurgeTab />}
        {tab === "erasure" && <ErasureTab />}
        {tab === "export" && <ExportTab />}
        {tab === "regions" && <RegionsTab />}
      </TenantGate>
    </>
  );
}

function PolicyTab() {
  const q = useZ("/admin/governance/policy", S.GovPolicy);
  const [ret, setRet] = useState<Record<string, string>>({});
  const [hold, setHold] = useState(false), [encrypt, setEncrypt] = useState(false), [unknown_, setUnknown] = useState(false);
  const [regions, setRegions] = useState("");
  const [saved, setSaved] = useState(false);
  const d = q.data;
  useEffect(() => {
    if (!d) return;
    setRet(Object.fromEntries(S.RETENTION_KINDS.map((k) => [k, d.retention_days[k] != null ? String(d.retention_days[k]) : ""])));
    setHold(d.legal_hold); setEncrypt(d.encrypt_logs); setUnknown(d.allow_unknown_region); setRegions(d.allowed_regions.join(", "));
  }, [d]);
  const save = useAction(() => {
    const retention_days: Record<string, number | null> = {};
    for (const k of S.RETENTION_KINDS) { const raw = (ret[k] ?? "").trim(); if (raw) { const n = numOrNull(raw); if (n === null) throw new Error(`${k}: not a number`); retention_days[k] = n; } }
    return zcall("/admin/governance/policy", S.GovPolicy, { method: "PUT", body: { retention_days, legal_hold: hold, allowed_regions: regions.split(",").map((r) => r.trim()).filter(Boolean), allow_unknown_region: unknown_, encrypt_logs: encrypt } });
  }, () => { setSaved(true); setTimeout(() => setSaved(false), 2500); });
  return (
    <QueryBoundary q={q}>
      {() => (
        <div className="space-y-4">
          {hold && <Notice tone="warn">Legal hold is on: purge and erasure are frozen for this tenant until it is switched off.</Notice>}
          <Card title="Retention (days; blank = keep forever)">
            <div className="grid gap-3 sm:grid-cols-3">
              {S.RETENTION_KINDS.map((k) => <Field key={k} label={k} hint={k === "audit_events" ? "Minimum 30 days" : undefined}>{(id) => <Input id={id} inputMode="numeric" placeholder="forever" value={ret[k] ?? ""} onChange={(e) => setRet({ ...ret, [k]: e.target.value })} />}</Field>)}
            </div>
          </Card>
          <Card title="Protection and residency">
            <div className="space-y-4">
              <div className="flex flex-wrap gap-6"><Switch checked={hold} onChange={setHold} label="Legal hold (freeze purge and erasure)" /><Switch checked={encrypt} onChange={setEncrypt} label="Encrypt log text at rest" /></div>
              <Field label="Allowed regions (comma separated, blank = unrestricted)" hint="Models whose region is outside this list are excluded from routing for this tenant.">{(id) => <Input id={id} value={regions} onChange={(e) => setRegions(e.target.value)} placeholder="eu, us" />}</Field>
              <Switch checked={unknown_} onChange={setUnknown} label="Allow models with unknown region" />
            </div>
          </Card>
          {save.error && <p role="alert" className="text-sm text-bad">{errMsg(save.error)}</p>}
          <div className="flex items-center gap-3"><Button variant="primary" loading={save.isPending} onClick={() => save.mutate(undefined)}><Save className="h-4 w-4" aria-hidden />Save policy</Button>{saved && <span role="status" className="text-sm text-ok">Saved</span>}</div>
        </div>
      )}
    </QueryBoundary>
  );
}

function PurgeTab() {
  const scope = useScope();
  const me = useMe();
  const [confirm, setConfirm] = useState(false);
  const [asOf, setAsOf] = useState("");
  const run = useAction((dry: boolean) => zcall("/admin/governance/purge", S.PurgeResult, { method: "POST", body: { dry_run: dry, tenant_id: scope ?? undefined, as_of: dry && asOf ? new Date(asOf).toISOString() : undefined } }), () => setConfirm(false));
  useEffect(() => { run.mutate(true); }, []); // eslint-disable-line react-hooks/exhaustive-deps -- show a dry-run example on open (read-only)
  return (
    <div className="space-y-4">
      <Notice>Dry run counts what the retention policy would delete without changing anything. Run for real only after reviewing the counts.</Notice>
      <Card title="Retention purge">
        <div className="flex flex-wrap items-end gap-3">
          {isPlatformAdmin(me.data) && <Field label="Evaluate as of (dry run, optional)">{(id) => <Input id={id} type="datetime-local" value={asOf} onChange={(e) => setAsOf(e.target.value)} />}</Field>}
          <Button loading={run.isPending && run.variables === true} onClick={() => run.mutate(true)}><Play className="h-4 w-4" aria-hidden />Dry run</Button>
          <Button variant="danger" onClick={() => setConfirm(true)}>Run purge</Button>
        </div>
      </Card>
      {run.error && !confirm && <p role="alert" className="text-sm text-bad">{errMsg(run.error)}</p>}
      {run.data && (
        <Card title={run.data.dry_run ? "Dry run result (nothing deleted)" : "Purge executed"} className="[&>div]:p-0">
          {run.data.results.length === 0 ? <EmptyState title="No tenants have a governance policy" /> : (
            <DataTable head={["Tenant", "Status", ...Object.keys(run.data.results[0].counts)]}>
              {run.data.results.map((r) => (
                <tr key={r.tenant_id}>
                  <Td className="font-medium">{r.tenant_id}</Td><Td>{r.blocked ? <Badge tone="warn">blocked: {String(r.blocked)}</Badge> : <Badge tone="ok">{run.data!.dry_run ? "would delete" : "deleted"}</Badge>}</Td>
                  {Object.keys(run.data!.results[0].counts).map((k) => <Td key={k} className="tabular-nums">{r.counts[k] ?? 0}</Td>)}
                </tr>
              ))}
            </DataTable>
          )}
        </Card>
      )}
      <ConfirmDialog open={confirm} danger phrase="PURGE" title="Run retention purge" confirmLabel="Purge now" busy={run.isPending} error={run.error ? errMsg(run.error) : null}
        body={<>This permanently deletes data older than the configured retention for {scope ? <b>{scope}</b> : "every tenant with a policy"}. It cannot be undone. Review a dry run first.</>}
        onConfirm={() => run.mutate(false)} onClose={() => { setConfirm(false); run.reset(); }} />
    </div>
  );
}

function ErasureTab() {
  const [user, setUser] = useState("");
  const [ids, setIds] = useState("");
  const [mode, setMode] = useState("anonymize");
  const [confirm, setConfirm] = useState(false);
  const body = (dry: boolean) => ({ user_id: user.trim() || undefined, request_ids: ids.split(/[\s,]+/).filter(Boolean), mode, dry_run: dry });
  const run = useAction((dry: boolean) => zcall("/admin/governance/erasure", S.ErasureResult, { method: "POST", body: body(dry) }), (_r, dry) => { if (!dry) setConfirm(false); });
  const valid = !!user.trim() || !!ids.trim();
  return (
    <div className="space-y-4">
      <Card title="Erase or anonymize a data subject">
        <div className="grid gap-3 md:grid-cols-2">
          <Field label="End-user id" hint="The request user field used by the calling application.">{(id) => <Input id={id} value={user} onChange={(e) => setUser(e.target.value)} />}</Field>
          <Field label="Or request ids (comma or space separated)">{(id) => <Input id={id} value={ids} onChange={(e) => setIds(e.target.value)} />}</Field>
          <Field label="Mode" hint="anonymize keeps aggregate rows but strips identifiers; delete removes the rows.">{(id) => <Select id={id} value={mode} onChange={(e) => setMode(e.target.value)}><option value="anonymize">anonymize</option><option value="delete">delete</option></Select>}</Field>
        </div>
        <div className="mt-4 flex gap-2"><Button disabled={!valid} loading={run.isPending && run.variables === true} onClick={() => run.mutate(true)}>Dry run</Button><Button onClick={() => { setUser("demo-user-1003"); setMode("anonymize"); run.mutate(true); }}>Try example (dry run)</Button><Button variant="danger" disabled={!valid} onClick={() => setConfirm(true)}><Eraser className="h-4 w-4" aria-hidden />Erase</Button></div>
      </Card>
      {run.error && !confirm && <p role="alert" className="text-sm text-bad">{errMsg(run.error)}</p>}
      {run.data && <ReceiptCard r={run.data.receipt} total={run.data.total} />}
      <ConfirmDialog open={confirm} danger phrase={user.trim() || "ERASE"} title="Erase data subject" confirmLabel={mode === "delete" ? "Delete data" : "Anonymize data"} busy={run.isPending} error={run.error ? errMsg(run.error) : null}
        body={<>{mode === "delete" ? "Permanently deletes" : "Irreversibly anonymizes"} matching logs, feedback, evals, batch items and RAG records. A tamper-evident receipt is returned and an audit event is recorded.</>}
        onConfirm={() => run.mutate(false)} onClose={() => { setConfirm(false); run.reset(); }} />
    </div>
  );
}

function ReceiptCard({ r, total }: { r: z_Receipt; total?: number }) {
  return (
    <Card title={r.dry_run ? "Receipt (dry run, nothing changed)" : "Erasure receipt"} actions={<Button size="sm" onClick={() => saveJson(r, `${r.receipt_id}.json`)}><Download className="h-3.5 w-3.5" aria-hidden />Download</Button>}>
      <dl className="grid gap-2 text-sm sm:grid-cols-2"><div><dt className="text-xs text-subtle">Receipt id</dt><dd className="font-mono text-xs">{r.receipt_id}</dd></div><div><dt className="text-xs text-subtle">Hash</dt><dd className="break-all font-mono text-xs">{r.receipt_hash}</dd></div>{total !== undefined && <div><dt className="text-xs text-subtle">Records affected</dt><dd>{total}</dd></div>}<div><dt className="text-xs text-subtle">Timestamp</dt><dd>{fmtDate(r.timestamp)}</dd></div></dl>
      <div className="mt-3"><Json data={r.counts} /></div>
    </Card>
  );
}
type z_Receipt = ReturnType<typeof S.Receipt.parse>;

function ExportTab() {
  const me = useMe();
  const platform = isPlatformAdmin(me.data);
  const scope = useScope() ?? (platform ? null : me.data?.tenant_id ?? null);
  const [format, setFormat] = useState("json");
  const [eraseOpen, setEraseOpen] = useState(false);
  const dl = useAction(() => downloadFile("/admin/governance/export", { format }, `tenant-${scope ?? "export"}.${format === "ndjson" ? "ndjson" : "json"}`));
  const off = useAction((erase: boolean) => zcall("/admin/governance/offboard", S.OffboardResult, { method: "POST", body: { tenant_id: scope, export: true, erase, confirm: erase ? scope : undefined, format } }), (_r, erase) => { if (erase) setEraseOpen(false); });
  return (
    <div className="space-y-4">
      <Card title="Export tenant data">
        <p className="mb-3 text-sm text-subtle">Download a checksummed bundle of this tenant&apos;s configuration, applications, logs and eval data. Every export is audit-logged.</p>
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Format">{(id) => <Select id={id} className="w-36" value={format} onChange={(e) => setFormat(e.target.value)}><option value="json">json</option><option value="ndjson">ndjson</option></Select>}</Field>
          <Button variant="primary" loading={dl.isPending} onClick={() => dl.mutate(undefined)}><Download className="h-4 w-4" aria-hidden />Download export</Button>
        </div>
        {dl.error && <p role="alert" className="mt-2 text-sm text-bad">{errMsg(dl.error)}</p>}
      </Card>
      <Card title="Offboard tenant">
        <p className="mb-3 text-sm text-subtle">Export, then optionally erase every record of the tenant. Erasure requires a platform admin, a fresh export, and typing the tenant id.</p>
        <div className="flex flex-wrap gap-2">
          <Button loading={off.isPending && off.variables === false} onClick={() => off.mutate(false)}>Export manifest only</Button>
          <Button variant="danger" disabled={!platform || !scope} onClick={() => setEraseOpen(true)}>Export and erase tenant...</Button>
        </div>
        {!platform && <p className="mt-2 text-xs text-subtle">Tenant erasure is restricted to platform admins.</p>}
        {off.error && !eraseOpen && <p role="alert" className="mt-2 text-sm text-bad">{errMsg(off.error)}</p>}
      </Card>
      {off.data && (
        <Card title="Offboarding result" actions={off.data.bundle ? <Button size="sm" onClick={() => saveJson(off.data!.bundle, `offboard-${off.data!.tenant_id}.json`)}><Download className="h-3.5 w-3.5" aria-hidden />Download bundle</Button> : undefined}>
          {off.data.manifest && <Json data={off.data.manifest} />}
          {off.data.receipt && <div className="mt-3"><ReceiptCard r={off.data.receipt} /></div>}
        </Card>
      )}
      <ConfirmDialog open={eraseOpen} danger phrase={scope ?? ""} title="Permanently erase tenant" confirmLabel="Export and erase tenant" busy={off.isPending} error={off.error ? errMsg(off.error) : null}
        body={<><b>This deletes tenant {scope} and all of its data.</b> A final export is produced first and a receipt is issued. This cannot be undone. A legal hold on the tenant blocks the action.</>}
        onConfirm={() => off.mutate(true)} onClose={() => { setEraseOpen(false); off.reset(); }} />
    </div>
  );
}

function RegionsTab() {
  const q = useZ("/admin/governance/regions", S.GovRegions);
  const pol = useZ("/admin/governance/policy", S.GovPolicy);
  return (
    <Card title="Model regions" actions={pol.data && <span className="text-xs text-subtle">Tenant allows: {pol.data.allowed_regions.length ? pol.data.allowed_regions.join(", ") : "any region"}</span>} className="[&>div]:p-0">
      <QueryBoundary q={q} isEmpty={(d) => d.models.length === 0}>
        {(d) => (
          <DataTable head={["Model", "Provider", "Region", "Routable for tenant"]}>
            {d.models.map((m) => {
              const allowed = pol.data?.allowed_regions ?? [];
              const ok = !allowed.length || (m.region ? allowed.includes(m.region.toLowerCase()) : !!pol.data?.allow_unknown_region);
              return <tr key={m.alias}><Td className="font-medium">{m.alias}</Td><Td>{m.provider}</Td><Td>{m.region ? <Badge tone="brand">{m.region}</Badge> : <span className="text-subtle">unknown</span>}</Td><Td><Badge tone={ok ? "ok" : "bad"}>{ok ? "yes" : "excluded"}</Badge></Td></tr>;
            })}
          </DataTable>
        )}
      </QueryBoundary>
    </Card>
  );
}
