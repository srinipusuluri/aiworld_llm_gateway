"use client";
import { Check, Plus, ShieldCheck, Trash2, X } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, DataTable, EmptyState, Field, Input, Modal, PageHeader, QueryBoundary, Select, Switch, Tabs, Td, Textarea } from "@/components/ui";
import { ConfirmDialog, Json, Notice, TenantGate, tryJson } from "@/components/ops-ui";
import { errMsg, fmtAgo, fmtDate } from "@/lib/format";
import { useAction, useZ, zcall } from "@/lib/ops-api";
import * as S from "@/lib/schemas-ops";
import { z } from "zod";

const ROLES = ["platform_admin", "tenant_admin", "developer", "app", "viewer"];
const riskTone = (r: string) => (r === "high" ? "bad" : r === "medium" ? "warn" : "ok") as "bad" | "warn" | "ok";
const statusTone = (s: string) => (["success", "approved"].includes(s) ? "ok" : ["error", "denied", "failed"].includes(s) ? "bad" : s === "pending" || s === "approval_required" ? "warn" : "neutral") as "ok" | "bad" | "warn" | "neutral";
type Tab = "registry" | "approvals" | "invocations";

export default function ToolsPage() {
  const [tab, setTab] = useState<Tab>("registry");
  return (
    <>
      <PageHeader title="Tools and MCP" description="Governed tool registry. Models never execute tools; a trusted client invokes them through the gateway with allow-lists, rate limits, PII redaction and optional human approval. Also exposed as an MCP endpoint at /mcp." />
      <TenantGate>
        <Tabs<Tab> value={tab} onChange={setTab} tabs={[{ id: "registry", label: "Registry" }, { id: "approvals", label: "Approvals queue" }, { id: "invocations", label: "Invocations" }]} />
        {tab === "registry" && <Registry />}
        {tab === "approvals" && <Approvals />}
        {tab === "invocations" && <Invocations />}
      </TenantGate>
    </>
  );
}

const Items = <T extends z.ZodTypeAny>(s: T) => z.object({ items: z.array(s) });

function Registry() {
  const q = useZ("/admin/tools", Items(S.ToolRecord));
  const [create, setCreate] = useState(false);
  const [allow, setAllow] = useState<S.TTool | null>(null);
  const [view, setView] = useState<S.TTool | null>(null);
  const [del, setDel] = useState<S.TTool | null>(null);
  const toggle = useAction((t: S.TTool) => zcall(`/admin/tools/${t.name}/${t.enabled ? "disable" : "enable"}`, S.ToolRecord, { method: "POST" }));
  const remove = useAction((t: S.TTool) => zcall(`/admin/tools/${t.name}`, S.ok, { method: "DELETE" }), () => setDel(null));
  const patch = useAction((v: { name: string; body: Record<string, unknown> }) => zcall(`/admin/tools/${v.name}`, S.ToolRecord, { method: "PATCH", body: v.body }));
  return (
    <>
      {toggle.error && <p role="alert" className="mb-2 text-sm text-bad">{errMsg(toggle.error)}</p>}
      {patch.error && <p role="alert" className="mb-2 text-sm text-bad">{errMsg(patch.error)}</p>}
      <Card title="Tool registry" actions={<Button size="sm" variant="primary" onClick={() => setCreate(true)}><Plus className="h-3.5 w-3.5" aria-hidden />Register tool</Button>} className="[&>div]:p-0">
        <QueryBoundary q={q} isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No tools registered" hint="Register a builtin or HTTP tool to make it available to agents." />}>
          {(d) => (
            <DataTable head={["Tool", "Kind", "Risk", "Approval", "Allow-list", "Rate / min", "Enabled", ""]}>
              {d.items.map((t) => (
                <tr key={t.name}>
                  <Td><button className="font-medium text-brand hover:underline" onClick={() => setView(t)}>{t.name}</button><p className="max-w-xs truncate text-xs text-subtle">{t.description}</p></Td>
                  <Td><Badge>{t.kind}</Badge></Td><Td><Badge tone={riskTone(t.risk_level)}>{t.risk_level}</Badge></Td>
                  <Td><Switch checked={t.requires_approval} label={`Require approval for ${t.name}`} onChange={(v) => patch.mutate({ name: t.name, body: { requires_approval: v } })} /></Td>
                  <Td className="text-xs">{t.allowed_roles.length || t.allowed_apps.length ? `${t.allowed_roles.length} roles, ${t.allowed_apps.length} apps` : "everyone"}</Td>
                  <Td className="tabular-nums">{t.rate_limit_per_min}</Td>
                  <Td><Switch checked={t.enabled} label={`${t.enabled ? "Disable" : "Enable"} ${t.name}`} onChange={() => toggle.mutate(t)} /></Td>
                  <Td><span className="flex gap-1.5"><Button size="sm" onClick={() => setAllow(t)}><ShieldCheck className="h-3.5 w-3.5" aria-hidden />Allow-list</Button><Button size="sm" variant="danger" aria-label={`Delete ${t.name}`} onClick={() => setDel(t)}><Trash2 className="h-3.5 w-3.5" aria-hidden /></Button></span></Td>
                </tr>
              ))}
            </DataTable>
          )}
        </QueryBoundary>
      </Card>
      {create && <CreateTool onClose={() => setCreate(false)} />}
      {allow && <AllowList tool={allow} onClose={() => setAllow(null)} />}
      <Modal open={!!view} onClose={() => setView(null)} title={view?.name ?? ""} wide>
        {view && <><p className="text-sm text-subtle">{view.description}</p><p className="text-xs font-medium text-subtle">Input schema</p><Json data={view.input_schema} /><p className="text-xs font-medium text-subtle">Config</p><Json data={view.config} /></>}
      </Modal>
      <ConfirmDialog open={!!del} danger title="Delete tool" confirmLabel="Delete tool" busy={remove.isPending} error={remove.error ? errMsg(remove.error) : null}
        body={<>Delete <b>{del?.name}</b> from the registry? Agents calling it will receive not_found.</>} onConfirm={() => del && remove.mutate(del)} onClose={() => { setDel(null); remove.reset(); }} />
    </>
  );
}

function CreateTool({ onClose }: { onClose: () => void }) {
  const [f, setF] = useState({ name: "", description: "", kind: "builtin", risk_level: "low", rate: "60", approval: false });
  const [schema, setSchema] = useState("{}");
  const [config, setConfig] = useState("{}");
  const [bad, setBad] = useState<string | null>(null);
  const save = useAction((body: Record<string, unknown>) => zcall("/admin/tools", S.ToolRecord, { method: "POST", body }), onClose);
  function submit() {
    const sc = tryJson(schema), cf = tryJson(config);
    if (!sc.ok) return setBad(`Input schema: ${sc.error}`);
    if (!cf.ok) return setBad(`Config: ${cf.error}`);
    setBad(null);
    save.mutate({ name: f.name.trim(), description: f.description, kind: f.kind, risk_level: f.risk_level, rate_limit_per_min: Number(f.rate) || 60, requires_approval: f.approval, input_schema: sc.value, config: cf.value });
  }
  return (
    <Modal open wide onClose={onClose} title="Register tool" footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} disabled={!f.name.trim()} onClick={submit}>Register</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name" hint="Builtins: calculator, lookup_customer, create_support_case, ...">{(id) => <Input id={id} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />}</Field>
        <Field label="Kind">{(id) => <Select id={id} value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}><option value="builtin">builtin</option><option value="http">http</option></Select>}</Field>
        <Field label="Risk level">{(id) => <Select id={id} value={f.risk_level} onChange={(e) => setF({ ...f, risk_level: e.target.value })}><option>low</option><option>medium</option><option>high</option></Select>}</Field>
        <Field label="Rate limit per minute">{(id) => <Input id={id} inputMode="numeric" value={f.rate} onChange={(e) => setF({ ...f, rate: e.target.value })} />}</Field>
      </div>
      <Field label="Description">{(id) => <Input id={id} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} />}</Field>
      <Switch checked={f.approval} onChange={(v) => setF({ ...f, approval: v })} label="Requires human approval" />
      <Field label="Input schema (JSON Schema)">{(id) => <Textarea id={id} rows={5} value={schema} onChange={(e) => setSchema(e.target.value)} />}</Field>
      <Field label="Config (JSON)" hint="builtin: {impl}. http: {url, method, ...} subject to the SSRF guard.">{(id) => <Textarea id={id} rows={3} value={config} onChange={(e) => setConfig(e.target.value)} />}</Field>
      {(bad || save.error) && <p role="alert" className="text-sm text-bad">{bad ?? errMsg(save.error)}</p>}
    </Modal>
  );
}

function AllowList({ tool, onClose }: { tool: S.TTool; onClose: () => void }) {
  const [roles, setRoles] = useState<string[]>(tool.allowed_roles);
  const [apps, setApps] = useState(tool.allowed_apps.join(", "));
  const save = useAction(() => zcall(`/admin/tools/${tool.name}/allow-list`, S.ToolRecord, { method: "PUT", body: { allowed_roles: roles, allowed_apps: apps.split(",").map((a) => a.trim()).filter(Boolean) } }), onClose);
  return (
    <Modal open onClose={onClose} title={`Allow-list: ${tool.name}`} footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} onClick={() => save.mutate(undefined)}>Save</Button></>}>
      <Notice>Empty lists mean no restriction. A caller must match the roles list (if set) and the apps list (if set).</Notice>
      <fieldset className="space-y-1"><legend className="text-xs font-medium text-subtle">Allowed roles</legend>
        {ROLES.map((r) => <label key={r} className="mr-4 inline-flex items-center gap-1.5 text-sm"><input type="checkbox" checked={roles.includes(r)} onChange={(e) => setRoles(e.target.checked ? [...roles, r] : roles.filter((x) => x !== r))} />{r}</label>)}
      </fieldset>
      <Field label="Allowed application ids (comma separated)">{(id) => <Input id={id} value={apps} onChange={(e) => setApps(e.target.value)} />}</Field>
      {save.error && <p role="alert" className="text-sm text-bad">{errMsg(save.error)}</p>}
    </Modal>
  );
}

function Approvals() {
  const [status, setStatus] = useState("pending");
  const q = useZ("/admin/tools/approvals", Items(S.Approval), { status });
  const [token, setToken] = useState<{ id: string; token: string } | null>(null);
  const decide = useAction((v: { id: string; approve: boolean }) => zcall(`/v1/tools/approvals/${v.id}/${v.approve ? "approve" : "deny"}`, S.ApprovalDecision, { method: "POST" }),
    (r, v) => setToken(v.approve && r.approval_token ? { id: v.id, token: r.approval_token } : null));
  return (
    <div className="space-y-3">
      <div className="flex items-end gap-3"><Field label="Status">{(id) => <Select id={id} className="w-40" value={status} onChange={(e) => setStatus(e.target.value)}><option value="pending">pending</option><option value="approved">approved</option><option value="denied">denied</option><option value="">all</option></Select>}</Field></div>
      {decide.error && <p role="alert" className="text-sm text-bad">{errMsg(decide.error)}</p>}
      {token && <Notice tone="warn">Approved {token.id}. One-time approval token (shown once, hand it to the requester so they can retry the invocation): <code className="break-all font-mono">{token.token}</code></Notice>}
      <Card title="Approvals" className="[&>div]:p-0">
        <QueryBoundary q={q} isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No approvals" hint="Calls to tools flagged requires approval wait here for a human decision." />}>
          {(d) => (
            <DataTable head={["Tool", "Requested by", "App", "Args hash", "Status", "Requested", "Expires", ""]}>
              {d.items.map((a) => (
                <tr key={a.id}>
                  <Td className="font-medium">{a.tool_name}</Td><Td>{a.requested_by}</Td><Td>{a.application_id ?? "-"}</Td><Td className="font-mono text-xs">{a.args_hash.slice(0, 12)}</Td>
                  <Td><Badge tone={statusTone(a.status)}>{a.status}</Badge></Td><Td>{fmtAgo(a.created_at)}</Td><Td>{fmtDate(a.expires_at)}</Td>
                  <Td>{a.status === "pending" && <span className="flex gap-1.5">
                    <Button size="sm" variant="primary" loading={decide.isPending && decide.variables?.id === a.id && decide.variables.approve} onClick={() => decide.mutate({ id: a.id, approve: true })}><Check className="h-3.5 w-3.5" aria-hidden />Approve</Button>
                    <Button size="sm" variant="danger" loading={decide.isPending && decide.variables?.id === a.id && !decide.variables.approve} onClick={() => decide.mutate({ id: a.id, approve: false })}><X className="h-3.5 w-3.5" aria-hidden />Deny</Button></span>}</Td>
                </tr>
              ))}
            </DataTable>
          )}
        </QueryBoundary>
      </Card>
      <p className="text-xs text-subtle">A requester cannot approve their own call; the backend enforces four-eyes.</p>
    </div>
  );
}

function Invocations() {
  const [tool, setTool] = useState("");
  const [status, setStatus] = useState("");
  const q = useZ("/admin/tools/invocations", Items(S.Invocation), { tool, status, limit: 100 });
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Tool">{(id) => <Input id={id} className="w-48" value={tool} onChange={(e) => setTool(e.target.value)} placeholder="any" />}</Field>
        <Field label="Status">{(id) => <Select id={id} className="w-44" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">any</option><option>success</option><option>error</option><option>approval_required</option><option>denied</option></Select>}</Field>
      </div>
      <Card title="Recent invocations" className="[&>div]:p-0">
        <QueryBoundary q={q} isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No invocations" hint="Invocations are recorded with an args hash only; arguments and outputs are never stored." />}>
          {(d) => (
            <DataTable head={["When", "Tool", "Caller", "Status", "Latency", "Output", "Request"]}>
              {d.items.map((i) => (
                <tr key={i.id}>
                  <Td>{fmtDate(i.created_at)}</Td><Td className="font-medium">{i.tool_name}</Td><Td>{i.subject}</Td>
                  <Td><Badge tone={statusTone(i.status)}>{i.status}</Badge>{i.error_code && <span className="ml-1 text-xs text-subtle">{i.error_code}</span>}</Td>
                  <Td className="tabular-nums">{i.latency_ms ?? "-"} ms</Td><Td className="tabular-nums">{i.output_bytes ?? 0} B</Td><Td className="font-mono text-xs">{i.request_id ?? "-"}</Td>
                </tr>
              ))}
            </DataTable>
          )}
        </QueryBoundary>
      </Card>
    </div>
  );
}
