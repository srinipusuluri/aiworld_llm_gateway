"use client";
import { Download, FlaskConical, GitCompare, History, Play, RotateCcw, Rocket, Trash2, Upload } from "lucide-react";
import { useEffect, useState } from "react";
import { z } from "zod";
import { Badge, Button, Card, DataTable, EmptyState, Field, Input, Modal, PageHeader, QueryBoundary, Select, Tabs, Td, Textarea } from "@/components/ui";
import { ConfirmDialog, Json, Notice, TenantGate, tryJson } from "@/components/ops-ui";
import { useScope } from "@/lib/api";
import { errMsg, fmtAgo, fmtDate } from "@/lib/format";
import { saveJson, useAction, useZ, zcall } from "@/lib/ops-api";
import * as S from "@/lib/schemas-ops";

type Tab = "versions" | "drafts" | "simulate" | "bundle";
const Page = <T extends z.ZodTypeAny>(s: T) => z.object({ items: z.array(s), next_cursor: z.string().nullable().optional() });
const opTone = (op: string) => (op === "add" || op === "create" ? "ok" : op === "remove" || op === "delete" ? "bad" : "warn") as "ok" | "bad" | "warn";

export default function ConfigPage() {
  const [tab, setTab] = useState<Tab>("versions");
  return (
    <>
      <PageHeader title="Configuration management" description="Every policy, guardrail, limit, model and route change is versioned. Compare versions, roll back with a reason, export and import bundles with a dry run, simulate drafts against sample traffic, and publish drafts immediately, staged or scheduled." />
      <TenantGate>
        <Tabs<Tab> value={tab} onChange={setTab} tabs={[{ id: "versions", label: "Versions and rollback" }, { id: "drafts", label: "Drafts and rollout" }, { id: "simulate", label: "Simulator" }, { id: "bundle", label: "Export and import" }]} />
        {tab === "versions" && <Versions />}
        {tab === "drafts" && <Drafts />}
        {tab === "simulate" && <Simulator />}
        {tab === "bundle" && <Bundle />}
      </TenantGate>
    </>
  );
}

// ---------------------------------------------------------------- versions
type Ver = z.infer<typeof S.ConfigVersion>;
function Versions() {
  const [kind, setKind] = useState("");
  const [resource, setResource] = useState("");
  const q = useZ("/admin/config/versions", Page(S.ConfigVersion), { kind, resource_id: resource, limit: 100 });
  const [diffOf, setDiffOf] = useState<Ver | null>(null);
  const [rb, setRb] = useState<Ver | null>(null);
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Kind">{(id) => <Select id={id} className="w-40" value={kind} onChange={(e) => setKind(e.target.value)}><option value="">all</option>{S.ConfigKinds.map((k) => <option key={k}>{k}</option>)}</Select>}</Field>
        <Field label="Resource id">{(id) => <Input id={id} className="w-56" value={resource} onChange={(e) => setResource(e.target.value)} placeholder="any" />}</Field>
      </div>
      <Card title="Version history" className="[&>div]:p-0">
        <QueryBoundary q={q} isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No versions" hint="Versions are recorded whenever a policy, guardrail or limit changes." />}>
          {(d) => (
            <DataTable head={["Resource", "Kind", "Version", "Action", "Actor", "Reason", "When", ""]}>
              {d.items.map((v) => (
                <tr key={v.id}>
                  <Td className="font-mono text-xs">{v.resource_id}</Td><Td><Badge tone="brand">{v.kind}</Badge></Td><Td className="tabular-nums">v{v.version}</Td>
                  <Td><Badge tone={v.action === "rollback" ? "warn" : "neutral"}>{v.action}{v.source_version ? ` of v${v.source_version}` : ""}</Badge></Td>
                  <Td>{v.actor ?? "-"}</Td><Td className="max-w-xs truncate">{v.reason ?? "-"}</Td><Td>{fmtAgo(v.created_at)}</Td>
                  <Td><span className="flex gap-1.5"><Button size="sm" onClick={() => setDiffOf(v)}><GitCompare className="h-3.5 w-3.5" aria-hidden />Diff</Button><Button size="sm" onClick={() => setRb(v)}><RotateCcw className="h-3.5 w-3.5" aria-hidden />Roll back</Button></span></Td>
                </tr>
              ))}
            </DataTable>
          )}
        </QueryBoundary>
      </Card>
      {diffOf && <DiffModal v={diffOf} onClose={() => setDiffOf(null)} />}
      {rb && <RollbackModal v={rb} onClose={() => setRb(null)} />}
    </div>
  );
}

function DiffView({ changes, readable }: { changes: Array<z.infer<typeof S.DiffOp>>; readable?: string }) {
  if (changes.length === 0) return <p className="text-sm text-subtle">No changes.</p>;
  return (
    <ul className="space-y-1 font-mono text-xs">
      {changes.map((c, i) => <li key={i} className="flex gap-2"><Badge tone={opTone(c.op)}>{c.op}</Badge><span className="break-all">{c.text ?? c.path}</span></li>)}
      {readable === "" && null}
    </ul>
  );
}

function DiffModal({ v, onClose }: { v: Ver; onClose: () => void }) {
  const [from, setFrom] = useState(String(Math.max(1, v.version - 1)));
  const q = useZ("/admin/config/diff", S.ConfigDiff, { kind: v.kind, resource_id: v.resource_id, to: v.version, from: v.version > 1 ? Number(from) : undefined });
  return (
    <Modal open wide onClose={onClose} title={`${v.kind} ${v.resource_id}: diff to v${v.version}`}>
      {v.version > 1 && <Field label="Compare against version">{(id) => <Input id={id} className="w-28" inputMode="numeric" value={from} onChange={(e) => setFrom(e.target.value)} />}</Field>}
      <QueryBoundary q={q}>{(d) => <><p className="text-xs text-subtle">v{d.from ?? "none"} to v{d.to}</p><DiffView changes={d.changes} /></>}</QueryBoundary>
      <details><summary className="cursor-pointer text-xs text-subtle">Show full content of v{v.version}</summary><VersionContent id={v.id} /></details>
    </Modal>
  );
}
function VersionContent({ id }: { id: string }) {
  const q = useZ(`/admin/config/versions/${id}`, S.ConfigVersion);
  return <QueryBoundary q={q}>{(d) => <Json data={d.content} />}</QueryBoundary>;
}

function RollbackModal({ v, onClose }: { v: Ver; onClose: () => void }) {
  const [reason, setReason] = useState("");
  const [confirm, setConfirm] = useState(false);
  const run = useAction(() => zcall("/admin/config/rollback", S.RollbackResult, { method: "POST", body: { kind: v.kind, resource_id: v.resource_id, version: v.version, reason } }));
  if (run.data) return (
    <Modal open onClose={onClose} title="Rolled back" footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
      <p className="text-sm">{v.resource_id} now matches v{run.data.rolled_back_to} (recorded as v{run.data.new_version.version}).</p><DiffView changes={run.data.changes} />
    </Modal>
  );
  return (
    <>
      <Modal open={!confirm} onClose={onClose} title={`Roll back ${v.resource_id} to v${v.version}`} footer={<><Button onClick={onClose}>Cancel</Button><Button variant="danger" disabled={!reason.trim()} onClick={() => setConfirm(true)}>Review and roll back</Button></>}>
        <Notice tone="warn">Rolling back writes the old content as a new version and takes effect immediately. History is preserved.</Notice>
        <Field label="Reason (required, recorded in the audit trail)">{(id) => <Input id={id} maxLength={2000} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
      </Modal>
      <ConfirmDialog open={confirm} danger title="Confirm rollback" confirmLabel="Roll back now" busy={run.isPending} error={run.error ? errMsg(run.error) : null}
        body={<>Restore <b>{v.kind}/{v.resource_id}</b> to version {v.version}? Reason: {reason}</>} onConfirm={() => run.mutate(undefined)} onClose={() => { setConfirm(false); run.reset(); }} />
    </>
  );
}

// ---------------------------------------------------------------- drafts
type Draft = z.infer<typeof S.Draft>;
const draftTone = (s: string) => (s === "published" ? "ok" : ["aborted", "discarded"].includes(s) ? "neutral" : "warn") as "ok" | "neutral" | "warn";
function Drafts() {
  const [status, setStatus] = useState("");
  const q = useZ("/admin/config/drafts", Page(S.Draft), { status });
  const [create, setCreate] = useState(false);
  const [open, setOpen] = useState<Draft | null>(null);
  const del = useAction((d: Draft) => zcall(`/admin/config/drafts/${d.id}`, S.ok, { method: "DELETE" }));
  const move = useAction((v: { id: string; verb: "promote" | "abort" }) => zcall(`/admin/config/drafts/${v.id}/${v.verb}`, z.unknown(), { method: "POST" }));
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <Field label="Status">{(id) => <Select id={id} className="w-44" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">all</option>{["draft", "staged", "scheduled", "published", "aborted", "discarded"].map((s) => <option key={s}>{s}</option>)}</Select>}</Field>
        <Button variant="primary" onClick={() => setCreate(true)}>New draft</Button>
      </div>
      {(del.error || move.error) && <p role="alert" className="text-sm text-bad">{errMsg(del.error ?? move.error)}</p>}
      <Card title="Drafts" className="[&>div]:p-0">
        <QueryBoundary q={q} isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No drafts" hint="Draft a change, review its diff against live, then publish." />}>
          {(d) => (
            <DataTable head={["Resource", "Kind", "Status", "Rollout", "Reason", "By", "Updated", ""]}>
              {d.items.map((x) => (
                <tr key={x.id}>
                  <Td className="font-mono text-xs">{x.resource_id ?? "(new)"}</Td><Td><Badge tone="brand">{x.kind}</Badge></Td><Td><Badge tone={draftTone(x.status)}>{x.status}</Badge></Td>
                  <Td className="text-xs">{x.rollout && x.rollout.mode ? `${String(x.rollout.mode)}${x.rollout.percent ? ` ${String(x.rollout.percent)}%` : ""}${Array.isArray(x.rollout.apps) && x.rollout.apps.length ? ` apps: ${(x.rollout.apps as string[]).join(",")}` : ""}${x.rollout.activate_at ? ` at ${fmtDate(String(x.rollout.activate_at))}` : ""}` : "-"}</Td>
                  <Td className="max-w-xs truncate">{x.reason || "-"}</Td><Td>{x.created_by ?? "-"}</Td><Td>{fmtAgo(x.updated_at)}</Td>
                  <Td><span className="flex gap-1.5">
                    <Button size="sm" onClick={() => setOpen(x)}>{x.status === "draft" ? "Review and publish" : "View"}</Button>
                    {["staged", "scheduled"].includes(x.status) && <><Button size="sm" variant="primary" onClick={() => move.mutate({ id: x.id, verb: "promote" })}>Promote</Button><Button size="sm" variant="danger" onClick={() => move.mutate({ id: x.id, verb: "abort" })}>Abort</Button></>}
                    {x.status === "draft" && <Button size="sm" variant="danger" aria-label="Discard draft" onClick={() => del.mutate(x)}><Trash2 className="h-3.5 w-3.5" aria-hidden /></Button>}</span></Td>
                </tr>
              ))}
            </DataTable>
          )}
        </QueryBoundary>
      </Card>
      {create && <CreateDraft onClose={() => setCreate(false)} />}
      {open && <DraftModal draft={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

function CreateDraft({ onClose }: { onClose: () => void }) {
  const [kind, setKind] = useState("policy");
  const [resource, setResource] = useState("");
  const [content, setContent] = useState('{\n  "model_alias": "*",\n  "allowed": true,\n  "max_tokens": 2048\n}');
  const [reason, setReason] = useState("");
  const [bad, setBad] = useState<string | null>(null);
  const save = useAction((body: unknown) => zcall("/admin/config/drafts", S.Draft, { method: "POST", body }), onClose);
  return (
    <Modal open wide onClose={onClose} title="New draft" footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} onClick={() => { const c = tryJson(content); if (!c.ok) return setBad(c.error); setBad(null); save.mutate({ kind, resource_id: resource.trim() || null, content: c.value, reason }); }}>Create draft</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Kind">{(id) => <Select id={id} value={kind} onChange={(e) => setKind(e.target.value)}><option>policy</option><option>guardrails</option><option>limit</option></Select>}</Field>
        <Field label="Existing resource id (blank = create new)" hint="Policy id, tenant id for guardrails, or limit policy id.">{(id) => <Input id={id} value={resource} onChange={(e) => setResource(e.target.value)} />}</Field>
      </div>
      <Field label="Content (JSON)">{(id) => <Textarea id={id} rows={10} value={content} onChange={(e) => setContent(e.target.value)} />}</Field>
      <Field label="Reason">{(id) => <Input id={id} maxLength={2000} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
      {(bad || save.error) && <p role="alert" className="text-sm text-bad">{bad ?? errMsg(save.error)}</p>}
    </Modal>
  );
}

function DraftModal({ draft, onClose }: { draft: Draft; onClose: () => void }) {
  const q = useZ(`/admin/config/drafts/${draft.id}`, S.DraftDetail);
  const [mode, setMode] = useState("immediate");
  const [apps, setApps] = useState("");
  const [percent, setPercent] = useState("");
  const [at, setAt] = useState("");
  const [reason, setReason] = useState("");
  const pub = useAction(() => zcall(`/admin/config/drafts/${draft.id}/publish`, S.PublishResult, { method: "POST", body: { mode, apps: apps.split(",").map((a) => a.trim()).filter(Boolean), percent: percent ? Number(percent) : null, activate_at: at ? new Date(at).toISOString() : null, reason } }), onClose);
  const canPublish = draft.status === "draft";
  return (
    <Modal open wide onClose={onClose} title={`Draft ${draft.kind} ${draft.resource_id ?? ""}`}
      footer={canPublish ? <><Button onClick={onClose}>Close</Button><Button variant="primary" loading={pub.isPending} onClick={() => pub.mutate(undefined)}><Rocket className="h-4 w-4" aria-hidden />{mode === "immediate" ? "Publish now" : mode === "staged" ? "Start staged rollout" : "Schedule"}</Button></> : <Button onClick={onClose}>Close</Button>}>
      <QueryBoundary q={q}>{(d) => <><p className="text-xs font-medium text-subtle">Diff against live</p><DiffView changes={d.diff_vs_live ?? []} /><details><summary className="cursor-pointer text-xs text-subtle">Draft content</summary><Json data={d.content} /></details></>}</QueryBoundary>
      {canPublish && (
        <div className="space-y-3 border-t border-border pt-3">
          <Field label="Rollout mode" hint="Staged and scheduled activation are supported for policies only.">{(id) => <Select id={id} value={mode} onChange={(e) => setMode(e.target.value)}><option value="immediate">immediate</option><option value="staged">staged (apps / percent)</option><option value="scheduled">scheduled</option></Select>}</Field>
          {mode === "staged" && <div className="grid gap-3 sm:grid-cols-2"><Field label="Application ids (comma separated)">{(id) => <Input id={id} value={apps} onChange={(e) => setApps(e.target.value)} />}</Field><Field label="Percent of traffic (1-100)">{(id) => <Input id={id} inputMode="decimal" value={percent} onChange={(e) => setPercent(e.target.value)} />}</Field></div>}
          {mode === "scheduled" && <Field label="Activate at">{(id) => <Input id={id} type="datetime-local" value={at} onChange={(e) => setAt(e.target.value)} />}</Field>}
          <Field label="Publish note (optional)">{(id) => <Input id={id} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
        </div>
      )}
      {pub.error && <p role="alert" className="text-sm text-bad">{errMsg(pub.error)}</p>}
    </Modal>
  );
}

// ---------------------------------------------------------------- simulator
function Simulator() {
  const [draft, setDraft] = useState('{\n  "policies": [{ "model_alias": "*", "max_tokens": 256 }],\n  "guardrails": { "pii_mode": "block" }\n}');
  const [reqs, setReqs] = useState('[\n  { "model": "mock-echo", "text": "Email me at jane@example.com", "max_tokens": 1000 },\n  { "model": "fast", "text": "Summarize our refund policy" }\n]');
  const [bad, setBad] = useState<string | null>(null);
  const run = useAction((body: unknown) => zcall("/admin/config/simulate", S.SimResult, { method: "POST", body }));
  useEffect(() => { const d = tryJson(draft), r = tryJson(reqs); if (d.ok && r.ok) run.mutate({ draft: d.value, requests: r.value }); }, []); // eslint-disable-line react-hooks/exhaustive-deps -- run the prefilled example once (read-only)
  return (
    <div className="space-y-4">
      <Notice>The simulator evaluates a draft policy set against sample requests. It never calls a provider and never writes anything.</Notice>
      <div className="grid gap-4 lg:grid-cols-2">
        <Field label="Draft set (policies, remove_policies, guardrails)">{(id) => <Textarea id={id} rows={10} value={draft} onChange={(e) => setDraft(e.target.value)} />}</Field>
        <Field label="Sample requests (JSON array: model, text, application_id, max_tokens)">{(id) => <Textarea id={id} rows={10} value={reqs} onChange={(e) => setReqs(e.target.value)} />}</Field>
      </div>
      <div className="flex gap-2">
        <Button variant="primary" loading={run.isPending} onClick={() => { const d = tryJson(draft), r = tryJson(reqs); if (!d.ok) return setBad(`Draft: ${d.error}`); if (!r.ok) return setBad(`Requests: ${r.error}`); setBad(null); run.mutate({ draft: d.value, requests: r.value }); }}><FlaskConical className="h-4 w-4" aria-hidden />Simulate</Button>
        <Button loading={run.isPending} onClick={() => { const d = tryJson(draft); if (!d.ok) return setBad(`Draft: ${d.error}`); setBad(null); run.mutate({ draft: d.value, from_logs: { limit: 50 } }); }}><History className="h-4 w-4" aria-hidden />Replay recent logs</Button>
      </div>
      {(bad || run.error) && <p role="alert" className="text-sm text-bad">{bad ?? errMsg(run.error)}</p>}
      {run.data && (
        <>
          <div className="flex flex-wrap gap-2">{Object.entries(run.data.summary).map(([k, v]) => <Badge key={k} tone={(k === "newly_denied" || k === "pii_changed") && v > 0 ? "warn" : "neutral"}>{k.replaceAll("_", " ")}: {v}</Badge>)}<Badge tone="ok">{run.data.upstream_calls} provider calls</Badge></div>
          <Card title={`${run.data.evaluated} requests evaluated`} className="[&>div]:p-0">
            <DataTable head={["#", "Model", "Verdict", "Changes", "PII outcome (live to draft)", "Detail"]}>
              {run.data.results.map((r) => {
                const pii = (r as Record<string, unknown>).pii as { current: { outcome: string }; draft: { outcome: string } } | undefined;
                return (
                  <tr key={r.index}>
                    <Td>{r.index + 1}</Td><Td className="font-medium">{r.model}</Td><Td><Badge tone={r.verdict.includes("denied") ? "bad" : r.verdict.includes("allowed") ? "ok" : "neutral"}>{r.verdict}</Badge></Td>
                    <Td className="text-xs">{r.changes.join(", ") || "-"}</Td><Td className="text-xs">{pii ? `${pii.current.outcome} to ${pii.draft.outcome}` : "-"}</Td>
                    <Td className="max-w-xs truncate text-xs text-subtle">{JSON.stringify((r as Record<string, unknown>).clamp ?? (r as Record<string, unknown>).reasons_draft ?? "")}</Td>
                  </tr>
                );
              })}
            </DataTable>
          </Card>
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- export/import
function Bundle() {
  const scope = useScope();
  const [include, setInclude] = useState("");
  const [text, setText] = useState("");
  const [reason, setReason] = useState("");
  const [bad, setBad] = useState<string | null>(null);
  const [apply, setApply] = useState(false);
  const exp = useAction(async () => { const b = await zcall("/admin/config/export", S.ConfigBundle, { query: { include } }); saveJson(b, `config-${scope ?? "tenant"}.json`); return b; });
  const imp = useAction((v: { dry: boolean; bundle: unknown }) => zcall("/admin/config/import", S.ImportResult, { method: "POST", body: { bundle: v.bundle, dry_run: v.dry, reason } }), (_r, v) => { if (!v.dry) setApply(false); });
  const loadExample = useAction(async () => { const b = await zcall("/admin/config/export", S.ConfigBundle, { query: { include } }); setText(JSON.stringify(b, null, 2)); return b; }, (b) => imp.mutate({ dry: true, bundle: (() => { const { content_hash: _h, ...rest } = b as Record<string, unknown>; void _h; return rest; })() }));
  const parse = () => {
    const p = tryJson(text); if (!p.ok) { setBad(p.error); return null; } setBad(null);
    // The optional content_hash cannot survive a browser JSON round-trip (floats like 200.0 become 200), so it is not sent.
    if (p.value && typeof p.value === "object") { const { content_hash: _h, ...rest } = p.value as Record<string, unknown>; void _h; return rest; }
    return p.value;
  };
  return (
    <div className="space-y-4">
      <Card title="Export">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Sections (comma separated, blank = all)">{(id) => <Input id={id} className="w-72" value={include} onChange={(e) => setInclude(e.target.value)} placeholder="policies,guardrails,limits" />}</Field>
          <Button variant="primary" loading={exp.isPending} onClick={() => exp.mutate(undefined)}><Download className="h-4 w-4" aria-hidden />Export bundle</Button>
          <Button loading={loadExample.isPending} onClick={() => loadExample.mutate(undefined)}>Load current config as example</Button>
        </div>
        {exp.error && <p role="alert" className="mt-2 text-sm text-bad">{errMsg(exp.error)}</p>}
        <p className="mt-2 text-xs text-subtle">Bundles never include secrets. They can be imported into another tenant or environment.</p>
      </Card>
      <Card title="Import">
        <div className="space-y-3">
          <label className="inline-flex cursor-pointer items-center gap-2 text-sm text-brand"><Upload className="h-4 w-4" aria-hidden />Load bundle file<input type="file" accept="application/json,.json" className="sr-only" onChange={(e) => { const f = e.target.files?.[0]; if (f) void f.text().then(setText); }} /></label>
          <Field label="Bundle JSON">{(id) => <Textarea id={id} rows={8} value={text} onChange={(e) => setText(e.target.value)} placeholder='{"schema":"llm-gateway-config", ...}' />}</Field>
          <Field label="Reason (required to apply)">{(id) => <Input id={id} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
          <div className="flex gap-2">
            <Button loading={imp.isPending && imp.variables?.dry} disabled={!text.trim()} onClick={() => { const b = parse(); if (b) imp.mutate({ dry: true, bundle: b }); }}><Play className="h-4 w-4" aria-hidden />Dry run</Button>
            <Button variant="danger" disabled={!text.trim() || !reason.trim() || !imp.data?.dry_run || !imp.data.valid} onClick={() => setApply(true)}>Apply import</Button>
          </div>
          {!imp.data?.dry_run && <p className="text-xs text-subtle">Run a dry run first; applying is enabled only after a clean dry run.</p>}
          {(bad || (imp.error && !apply)) && <p role="alert" className="text-sm text-bad">{bad ?? errMsg(imp.error)}</p>}
        </div>
      </Card>
      {imp.data && (
        <Card title={imp.data.dry_run ? "Dry run result" : `Applied ${imp.data.applied} change(s)`} className="[&>div]:p-0">
          <div className="flex flex-wrap gap-2 p-4">{Object.entries(imp.data.summary).map(([k, v]) => <Badge key={k} tone={k === "conflict" && v > 0 ? "bad" : k === "create" || k === "update" ? "brand" : "neutral"}>{k}: {v}</Badge>)}{!imp.data.valid && <Badge tone="bad">has conflicts</Badge>}</div>
          {imp.data.items.length > 0 && <DataTable head={["Section", "Resource", "Action"]}>{imp.data.items.map((it, i) => <tr key={i}><Td>{String(it.kind ?? it.section ?? "-")}</Td><Td className="font-mono text-xs">{String(it.resource_id ?? it.key ?? "-")}</Td><Td><Badge tone={it.action === "conflict" ? "bad" : it.action === "unchanged" ? "neutral" : "ok"}>{String(it.action)}</Badge></Td></tr>)}</DataTable>}
        </Card>
      )}
      <ConfirmDialog open={apply} danger title="Apply configuration import" confirmLabel="Apply import" busy={imp.isPending} error={imp.error ? errMsg(imp.error) : null}
        body={<>Apply the bundle to {scope ? <b>{scope}</b> : "the current tenant"}? {imp.data ? `${imp.data.summary.create ?? 0} create, ${imp.data.summary.update ?? 0} update.` : ""} Each change is versioned and can be rolled back.</>}
        onConfirm={() => { const b = parse(); if (b) imp.mutate({ dry: false, bundle: b }); }} onClose={() => { setApply(false); imp.reset(); }} />
    </div>
  );
}
