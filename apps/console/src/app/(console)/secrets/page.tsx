"use client";
import { CheckCircle2, KeyRound, Plus, RefreshCw, Trash2, XCircle } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, DataTable, EmptyState, Field, Input, Modal, PageHeader, QueryBoundary, Select, Tabs, Td } from "@/components/ui";
import { ConfirmDialog, Notice, TenantGate } from "@/components/ops-ui";
import { errMsg, fmtDate } from "@/lib/format";
import { useAction, useZ, zcall } from "@/lib/ops-api";
import * as S from "@/lib/schemas-ops";
import { z } from "zod";

type Tab = "byok" | "refs";

export default function SecretsPage() {
  const [tab, setTab] = useState<Tab>("byok");
  return (
    <>
      <PageHeader title="Keys and secrets" description="Tenant-owned provider keys (BYOK) and the gateway's own secret references. Secret values are write-only: they are encrypted at rest and never shown again." />
      <Tabs<Tab> value={tab} onChange={setTab} tabs={[{ id: "byok", label: "Provider keys (BYOK)" }, { id: "refs", label: "Secret references" }]} />
      {tab === "byok" ? <TenantGate><Byok /></TenantGate> : <Refs />}
    </>
  );
}

function Byok() {
  const q = useZ("/admin/byok/keys", z.array(S.ByokKey));
  const [edit, setEdit] = useState<{ provider?: string } | null>(null);
  const [del, setDel] = useState<z.infer<typeof S.ByokKey> | null>(null);
  const toggle = useAction((k: z.infer<typeof S.ByokKey>) => zcall(`/admin/byok/keys/${k.provider}`, S.ByokKey, { method: "PATCH", body: { status: k.status === "active" ? "disabled" : "active" } }));
  const remove = useAction((k: z.infer<typeof S.ByokKey>) => zcall(`/admin/byok/keys/${k.provider}`, z.undefined().or(z.null()).or(z.object({}).passthrough()), { method: "DELETE" }), () => setDel(null));
  return (
    <div className="space-y-4">
      <Notice>Keys are write-only. Only the last four characters are kept for display. To change a key, write a new one for the same provider (rotation).</Notice>
      {toggle.error && <p role="alert" className="text-sm text-bad">{errMsg(toggle.error)}</p>}
      <Card title="Provider keys" actions={<Button size="sm" variant="primary" onClick={() => setEdit({})}><Plus className="h-3.5 w-3.5" aria-hidden />Add key</Button>} className="[&>div]:p-0">
        <QueryBoundary q={q} isEmpty={(d) => d.length === 0} empty={<EmptyState title="No tenant keys" hint="Without a key here, requests use the platform's shared provider credentials." />}>
          {(d) => (
            <DataTable head={["Provider", "Label", "Key", "Status", "Extra", "Updated", "Rotated", ""]}>
              {d.map((k) => (
                <tr key={k.provider}>
                  <Td className="font-medium">{k.provider}</Td><Td>{k.label || "-"}</Td><Td className="font-mono text-xs">{k.masked}</Td>
                  <Td><Badge tone={k.status === "active" ? "ok" : "warn"}>{k.status}</Badge></Td>
                  <Td className="text-xs text-subtle">{Object.entries(k.extra).map(([a, b]) => `${a}=${String(b)}`).join(" ") || "-"}</Td>
                  <Td>{fmtDate(k.updated_at)}</Td><Td>{fmtDate(k.rotated_at)}</Td>
                  <Td><span className="flex gap-1.5">
                    <Button size="sm" onClick={() => setEdit({ provider: k.provider })}><RefreshCw className="h-3.5 w-3.5" aria-hidden />Rotate</Button>
                    <Button size="sm" loading={toggle.isPending && toggle.variables?.provider === k.provider} onClick={() => toggle.mutate(k)}>{k.status === "active" ? "Disable" : "Enable"}</Button>
                    <Button size="sm" variant="danger" aria-label={`Delete ${k.provider} key`} onClick={() => setDel(k)}><Trash2 className="h-3.5 w-3.5" aria-hidden /></Button></span></Td>
                </tr>
              ))}
            </DataTable>
          )}
        </QueryBoundary>
      </Card>
      {edit && <KeyModal initialProvider={edit.provider} onClose={() => setEdit(null)} />}
      <ConfirmDialog open={!!del} danger title="Delete provider key" confirmLabel="Delete key" busy={remove.isPending} error={remove.error ? errMsg(remove.error) : null}
        body={<>Delete the <b>{del?.provider}</b> key ({del?.masked})? Requests for this provider fall back to platform credentials, or fail if none exist.</>}
        onConfirm={() => del && remove.mutate(del)} onClose={() => { setDel(null); remove.reset(); }} />
    </div>
  );
}

function KeyModal({ initialProvider, onClose }: { initialProvider?: string; onClose: () => void }) {
  const [provider, setProvider] = useState(initialProvider ?? "openai");
  const [apiKey, setApiKey] = useState("");
  const [label, setLabel] = useState("");
  const [resource, setResource] = useState("");
  const [apiVersion, setApiVersion] = useState("");
  const save = useAction(() => zcall(`/admin/byok/keys/${provider}`, S.ByokKey, { method: "PUT", body: { api_key: apiKey, label, extra: provider === "azure_openai" ? { resource, ...(apiVersion ? { api_version: apiVersion } : {}) } : {} } }), onClose);
  return (
    <Modal open onClose={onClose} title={initialProvider ? `Rotate ${initialProvider} key` : "Add provider key"} footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={apiKey.length < 8} loading={save.isPending} onClick={() => save.mutate(undefined)}><KeyRound className="h-4 w-4" aria-hidden />Save key</Button></>}>
      <Field label="Provider">{(id) => <Select id={id} value={provider} disabled={!!initialProvider} onChange={(e) => setProvider(e.target.value)}>{S.BYOK_PROVIDERS.map((p) => <option key={p}>{p}</option>)}</Select>}</Field>
      <Field label="API key (write-only)" hint="Stored encrypted. You will not be able to read it again.">{(id) => <Input id={id} type="password" autoComplete="off" value={apiKey} onChange={(e) => setApiKey(e.target.value)} />}</Field>
      <Field label="Label">{(id) => <Input id={id} maxLength={200} value={label} onChange={(e) => setLabel(e.target.value)} />}</Field>
      {provider === "azure_openai" && <>
        <Field label="Azure resource name">{(id) => <Input id={id} value={resource} onChange={(e) => setResource(e.target.value)} />}</Field>
        <Field label="API version (optional)">{(id) => <Input id={id} value={apiVersion} onChange={(e) => setApiVersion(e.target.value)} placeholder="2024-06-01" />}</Field>
      </>}
      {save.error && <p role="alert" className="text-sm text-bad">{errMsg(save.error)}</p>}
    </Modal>
  );
}

function Refs() {
  const q = useZ("/admin/secrets/references", z.array(S.SecretRef));
  const [adhoc, setAdhoc] = useState("");
  const [result, setResult] = useState<{ label: string; r: z.infer<typeof S.ResolveResult> } | null>(null);
  const test = useAction((v: { label: string; body: Record<string, string>; rotate?: boolean }) => zcall(v.rotate ? "/admin/secrets/rotate" : "/admin/secrets/test-resolve", S.ResolveResult, { method: "POST", body: v.body }), (r, v) => setResult({ label: v.label, r }));
  return (
    <div className="space-y-4">
      <Notice>References are masked. Test-resolve reports only ok or a stable error code; the secret value never leaves the gateway. Platform admin only.</Notice>
      {test.error && <p role="alert" className="text-sm text-bad">{errMsg(test.error)}</p>}
      {result && (
        <div role="status" className="flex items-start gap-2 rounded-md border border-border bg-surface p-3 text-sm">
          {result.r.ok ? <CheckCircle2 className="mt-0.5 h-4 w-4 text-ok" aria-hidden /> : <XCircle className="mt-0.5 h-4 w-4 text-bad" aria-hidden />}
          <div><p className="font-medium">{result.label}: {result.r.ok ? "resolved" : "failed"}</p><p className="text-xs text-subtle">scheme {result.r.scheme}, reference {result.r.reference}{result.r.version != null ? `, version ${result.r.version}` : ""}{result.r.error ? `, error code ${result.r.error}` : ""}</p></div>
        </div>
      )}
      <Card title="Configured secret references" className="[&>div]:p-0">
        <QueryBoundary q={q} isEmpty={(d) => d.length === 0} empty={<EmptyState title="No secret references configured" hint="Set SECRET_REFS on the gateway (for example jwt_secret=env:JWT_SECRET) to manage settings through a secret backend." />}>
          {(d) => (
            <DataTable head={["Name", "Scheme", "Reference", "Cached", "Version", ""]}>
              {d.map((r) => (
                <tr key={r.name}>
                  <Td className="font-medium">{r.name}</Td><Td><Badge tone="brand">{r.scheme}</Badge></Td><Td className="font-mono text-xs">{r.reference}</Td>
                  <Td>{r.cached ? `yes${r.age_s != null ? ` (${Math.round(r.age_s)}s)` : ""}` : "no"}</Td><Td className="tabular-nums">{r.version}</Td>
                  <Td><span className="flex gap-1.5">
                    <Button size="sm" loading={test.isPending && test.variables?.label === r.name && !test.variables.rotate} onClick={() => test.mutate({ label: r.name, body: { name: r.name } })}>Test resolve</Button>
                    <Button size="sm" loading={test.isPending && test.variables?.label === r.name && !!test.variables.rotate} onClick={() => test.mutate({ label: r.name, body: { name: r.name }, rotate: true })}><RefreshCw className="h-3.5 w-3.5" aria-hidden />Refresh</Button></span></Td>
                </tr>
              ))}
            </DataTable>
          )}
        </QueryBoundary>
      </Card>
      <Card title="Test an ad-hoc reference">
        <form className="flex flex-wrap items-end gap-3" onSubmit={(e) => { e.preventDefault(); test.mutate({ label: "ad-hoc reference", body: { ref: adhoc.trim() } }); }}>
          <div className="min-w-[280px] flex-1"><Field label="Reference" hint="Schemes: env:NAME, file:/run/secrets/name, aws-sm:..., vault:..., gcp-sm:...">{(id) => <Input id={id} className="font-mono" value={adhoc} onChange={(e) => setAdhoc(e.target.value)} placeholder="env:OPENAI_API_KEY" />}</Field></div>
          <Button type="submit" variant="primary" disabled={!adhoc.trim()}>Test resolve</Button>
        </form>
      </Card>
    </div>
  );
}
