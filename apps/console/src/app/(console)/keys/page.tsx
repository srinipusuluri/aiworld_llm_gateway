"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, BarChart3, Plus, RotateCw, Ban } from "lucide-react";
import { useState } from "react";
import { CostRequestsChart } from "@/components/charts";
import { Badge, Button, Card, CopyButton, DataTable, EmptyState, ErrorState, Field, Input, LoadMore, Modal, PageHeader, Select, Stat, statusTone, TableSkeleton, Td } from "@/components/ui";
import { api, isPlatformAdmin, useApi, useMe, usePaged, useScope } from "@/lib/api";
import { errMsg, fmtAgo, fmtCompact, fmtDate, fmtUsd } from "@/lib/format";
import type { ApiKeyCreated, ApiKeyOut, Page, UsageSummary } from "@/lib/types";
import type { Application, Tenant } from "@/lib/types";

function SecretModal({ created, onClose }: { created: ApiKeyCreated | null; onClose: () => void }) {
  return (
    <Modal open={!!created} onClose={onClose} title="Save your API key" footer={<Button variant="primary" onClick={onClose}>I have saved it</Button>}>
      <div role="alert" className="flex gap-2 rounded-md border border-warn/40 bg-warn/10 p-3 text-xs text-warn">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
        <p>This is the only time the full secret is shown. Store it in a secrets manager now; it cannot be retrieved later, only rotated.</p>
      </div>
      <div>
        <p className="mb-1 text-xs font-medium text-subtle">{created?.key.name}</p>
        <code className="block break-all rounded-md border border-border bg-muted p-3 font-mono text-xs" data-testid="secret">{created?.secret}</code>
      </div>
      {created && <CopyButton text={created.secret} label="Copy secret" size="md" />}
    </Modal>
  );
}

function CreateModal({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (c: ApiKeyCreated) => void }) {
  const me = useMe();
  const platform = isPlatformAdmin(me.data);
  const scope = useScope();
  const tenants = useApi<Page<Tenant>>("/admin/tenants", { limit: 100 }, platform && open);
  const [tenantSel, setTenantSel] = useState("");
  const tenantId = platform ? (tenantSel || scope || tenants.data?.items[0]?.id || "") : (me.data?.tenant_id ?? "");
  const apps = useApi<Page<Application>>(`/admin/tenants/${tenantId}/applications`, { limit: 100 }, open && !!tenantId);
  const [name, setName] = useState("");
  const [app, setApp] = useState("");
  const [role, setRole] = useState("app");
  const [days, setDays] = useState("");
  const qc = useQueryClient();
  const create = useMutation({
    mutationFn: () => api<ApiKeyCreated>("/admin/api-keys", { method: "POST", body: { name, application_id: app || apps.data?.items[0]?.id, tenant_id: tenantId || undefined, roles: [role], expires_in_days: days ? Number(days) : undefined } }),
    onSuccess: (c) => { void qc.invalidateQueries({ queryKey: ["paged"] }); setName(""); setDays(""); onCreated(c); },
  });
  return (
    <Modal open={open} onClose={onClose} title="Create API key" footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={create.isPending} disabled={!name.trim()} onClick={() => create.mutate()}>Create key</Button></>}>
      {platform && <Field label="Tenant">{(id) => <Select id={id} value={tenantId} onChange={(e) => { setTenantSel(e.target.value); setApp(""); }}>{tenants.data?.items.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</Select>}</Field>}
      <Field label="Name">{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. crm production" />}</Field>
      <Field label="Application">{(id) => <Select id={id} value={app || apps.data?.items[0]?.id || ""} onChange={(e) => setApp(e.target.value)}>{apps.data?.items.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</Select>}</Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Role">{(id) => <Select id={id} value={role} onChange={(e) => setRole(e.target.value)}><option value="app">app</option><option value="developer">developer</option><option value="viewer">viewer</option></Select>}</Field>
        <Field label="Expires in (days)" hint="Blank = never">{(id) => <Input id={id} type="number" min="1" value={days} onChange={(e) => setDays(e.target.value)} />}</Field>
      </div>
      {create.error && <p role="alert" className="text-sm text-bad">{errMsg(create.error)}</p>}
    </Modal>
  );
}

function UsageModal({ k, onClose }: { k: ApiKeyOut | null; onClose: () => void }) {
  const q = useApi<UsageSummary>(`/admin/api-keys/${k?.id}/usage`, { days: 7 }, !!k);
  return (
    <Modal open={!!k} onClose={onClose} title={`Usage: ${k?.name ?? ""} (7 days)`} wide>
      {q.isLoading ? <TableSkeleton rows={3} /> : q.error ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : q.data && (
        <>
          <div className="grid grid-cols-3 gap-3"><Stat label="Requests" value={fmtCompact(q.data.totals.requests)} /><Stat label="Tokens" value={fmtCompact(q.data.totals.input_tokens + q.data.totals.output_tokens)} /><Stat label="Cost" value={fmtUsd(q.data.totals.cost_usd)} /></div>
          {q.data.series.length ? <CostRequestsChart series={q.data.series} height={200} /> : <p className="text-sm text-subtle">No usage in this period.</p>}
        </>
      )}
    </Modal>
  );
}

export default function KeysPage() {
  const [status, setStatus] = useState("");
  const q = usePaged<ApiKeyOut>("/admin/api-keys", { status });
  const qc = useQueryClient();
  const [creating, setCreating] = useState(false);
  const [secret, setSecret] = useState<ApiKeyCreated | null>(null);
  const [confirm, setConfirm] = useState<{ k: ApiKeyOut; action: "rotate" | "revoke" } | null>(null);
  const [usageFor, setUsageFor] = useState<ApiKeyOut | null>(null);
  const act = useMutation({
    mutationFn: async ({ k, action }: { k: ApiKeyOut; action: "rotate" | "revoke" }) =>
      action === "rotate" ? api<ApiKeyCreated>(`/admin/api-keys/${k.id}/rotate`, { method: "POST" }) : api<ApiKeyOut>(`/admin/api-keys/${k.id}`, { method: "DELETE" }),
    onSuccess: (r, v) => { void qc.invalidateQueries({ queryKey: ["paged"] }); setConfirm(null); if (v.action === "rotate") setSecret(r as ApiKeyCreated); },
  });
  const items = q.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <>
      <PageHeader title="API keys" description="Keys authenticate applications. Secrets are shown once at creation or rotation."
        actions={<><Select aria-label="Filter by status" className="w-36" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">All statuses</option><option value="active">Active</option><option value="revoked">Revoked</option><option value="expired">Expired</option></Select><Button variant="primary" onClick={() => setCreating(true)}><Plus className="h-4 w-4" aria-hidden />Create key</Button></>} />
      <Card className="[&>div]:p-0">
        {q.isLoading ? <TableSkeleton /> : q.error ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : items.length === 0 ? <EmptyState title="No API keys" hint="Create a key to let an application call the gateway." /> : (
          <>
            <DataTable head={["Name", "Prefix", "Tenant / app", "Roles", "Status", "Last used", "Expires", ""]}>
              {items.map((k) => (
                <tr key={k.id}>
                  <Td className="font-medium">{k.name}</Td>
                  <Td><code className="font-mono text-xs">{k.key_prefix}...</code></Td>
                  <Td><span className="text-subtle">{k.tenant_id} / {k.application_id ?? "-"}</span></Td>
                  <Td>{k.roles.join(", ")}</Td>
                  <Td><Badge tone={statusTone(k.status)}>{k.status}</Badge></Td>
                  <Td>{fmtAgo(k.last_used_at)}</Td>
                  <Td>{fmtDate(k.expires_at)}</Td>
                  <Td className="text-right">
                    <div className="flex justify-end gap-1">
                      <Button size="sm" variant="ghost" aria-label={`Usage for ${k.name}`} onClick={() => setUsageFor(k)}><BarChart3 className="h-3.5 w-3.5" /></Button>
                      <Button size="sm" variant="ghost" aria-label={`Rotate ${k.name}`} onClick={() => setConfirm({ k, action: "rotate" })}><RotateCw className="h-3.5 w-3.5" /></Button>
                      <Button size="sm" variant="ghost" aria-label={`Revoke ${k.name}`} disabled={k.status === "revoked"} onClick={() => setConfirm({ k, action: "revoke" })}><Ban className="h-3.5 w-3.5 text-bad" /></Button>
                    </div>
                  </Td>
                </tr>
              ))}
            </DataTable>
            <LoadMore q={q} />
          </>
        )}
      </Card>
      <CreateModal open={creating} onClose={() => setCreating(false)} onCreated={(c) => { setCreating(false); setSecret(c); }} />
      <SecretModal created={secret} onClose={() => setSecret(null)} />
      <UsageModal k={usageFor} onClose={() => setUsageFor(null)} />
      <Modal open={!!confirm} onClose={() => setConfirm(null)} title={confirm?.action === "rotate" ? "Rotate key?" : "Revoke key?"}
        footer={<><Button onClick={() => setConfirm(null)}>Cancel</Button><Button variant={confirm?.action === "revoke" ? "danger" : "primary"} loading={act.isPending} onClick={() => confirm && act.mutate(confirm)}>{confirm?.action === "rotate" ? "Rotate" : "Revoke"}</Button></>}>
        <p className="text-sm">{confirm?.action === "rotate" ? `Rotating "${confirm?.k.name}" issues a new secret and invalidates the old one immediately.` : `Revoking "${confirm?.k.name}" stops all requests using it immediately. This cannot be undone.`}</p>
        {act.error && <p role="alert" className="text-sm text-bad">{errMsg(act.error)}</p>}
      </Modal>
    </>
  );
}
