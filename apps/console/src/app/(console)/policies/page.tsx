"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Lock, Pencil, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, DataTable, EmptyState, ErrorState, Field, Input, LoadMore, Modal, PageHeader, Select, Switch, TableSkeleton, Td } from "@/components/ui";
import { api, isPlatformAdmin, useApi, useMe, usePaged, useScope } from "@/lib/api";
import { errMsg } from "@/lib/format";
import type { Page } from "@/lib/types";
import type { Application, EffectivePolicy, ModelPolicy } from "@/lib/types";

const numOrNull = (s: string) => (s.trim() === "" ? null : Number(s));
const show = (n: number | null) => (n === null ? "-" : n.toLocaleString());

function PolicyModal({ policy, onClose, defaultTenant, canLock }: { policy: Partial<ModelPolicy> | null; onClose: () => void; defaultTenant: string; canLock: boolean }) {
  const [f, setF] = useState<Record<string, string | boolean>>({});
  const qc = useQueryClient();
  const tenantId = (f.tenant_id as string) ?? policy?.tenant_id ?? defaultTenant;
  const apps = useApi<Page<Application>>(`/admin/tenants/${tenantId}/applications`, { limit: 100 }, !!policy && !!tenantId);
  const v = <K extends keyof ModelPolicy>(k: K, d: string) => (f[k] as string) ?? (policy?.[k] != null ? String(policy[k]) : d);
  const save = useMutation({
    mutationFn: () => {
      const body: Omit<ModelPolicy, "id" | "locked"> & { locked?: boolean } = {
        tenant_id: tenantId, application_id: v("application_id", "") || null, model_alias: v("model_alias", "*") || "*",
        allowed: (f.allowed as boolean) ?? policy?.allowed ?? true, max_tokens: numOrNull(v("max_tokens", "")),
        daily_token_budget: numOrNull(v("daily_token_budget", "")), daily_cost_budget_usd: numOrNull(v("daily_cost_budget_usd", "")), rpm_limit: numOrNull(v("rpm_limit", "")),
        ...(canLock ? { locked: (f.locked as boolean) ?? policy?.locked ?? false } : {}),
      };
      return policy?.id ? api<ModelPolicy>(`/admin/policies/${policy.id}`, { method: "PUT", body }) : api<ModelPolicy>("/admin/policies", { method: "POST", body });
    },
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["paged"] }); setF({}); onClose(); },
  });
  const set = (k: string, val: string | boolean) => setF((p) => ({ ...p, [k]: val }));
  return (
    <Modal open={!!policy} onClose={() => { setF({}); onClose(); }} title={policy?.id ? "Edit policy" : "New policy"} wide
      footer={<><Button onClick={() => { setF({}); onClose(); }}>Cancel</Button><Button variant="primary" loading={save.isPending} onClick={() => save.mutate()}>Save</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Tenant ID">{(i) => <Input id={i} value={tenantId} disabled={!!policy?.id} onChange={(e) => set("tenant_id", e.target.value)} />}</Field>
        <Field label="Application" hint="Blank = whole tenant">{(i) => <Select id={i} value={v("application_id", "")} onChange={(e) => set("application_id", e.target.value)}><option value="">All applications</option>{apps.data?.items.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</Select>}</Field>
        <Field label="Model alias" hint="* = all">{(i) => <Input id={i} value={v("model_alias", "*")} onChange={(e) => set("model_alias", e.target.value)} />}</Field>
        <Field label="Decision">{(i) => <Select id={i} value={String((f.allowed as boolean) ?? policy?.allowed ?? true)} onChange={(e) => set("allowed", e.target.value === "true")}><option value="true">Allow</option><option value="false">Deny (wins over allow)</option></Select>}</Field>
        <Field label="Max tokens">{(i) => <Input id={i} type="number" min="1" value={v("max_tokens", "")} onChange={(e) => set("max_tokens", e.target.value)} />}</Field>
        <Field label="RPM limit">{(i) => <Input id={i} type="number" min="1" value={v("rpm_limit", "")} onChange={(e) => set("rpm_limit", e.target.value)} />}</Field>
        <Field label="Daily token budget">{(i) => <Input id={i} type="number" min="1" value={v("daily_token_budget", "")} onChange={(e) => set("daily_token_budget", e.target.value)} />}</Field>
        <Field label="Daily cost budget (USD)">{(i) => <Input id={i} type="number" min="0" step="0.01" value={v("daily_cost_budget_usd", "")} onChange={(e) => set("daily_cost_budget_usd", e.target.value)} />}</Field>
      </div>
      {canLock && <div className="mt-3"><Switch checked={(f.locked as boolean) ?? policy?.locked ?? false} onChange={(val) => set("locked", val)} label="Locked (tenant admins cannot edit or delete)" /></div>}
      {save.error && <p role="alert" className="text-sm text-bad">{errMsg(save.error)}</p>}
    </Modal>
  );
}

function Effective({ defaultTenant }: { defaultTenant: string }) {
  const [tenant, setTenant] = useState("");
  const [app, setApp] = useState("");
  const [alias, setAlias] = useState("fast");
  const [run, setRun] = useState<{ tenant_id: string; application_id: string; alias: string } | null>(null);
  const t = tenant || defaultTenant;
  const apps = useApi<Page<Application>>(`/admin/tenants/${t}/applications`, { limit: 100 }, !!t);
  const eff = useApi<EffectivePolicy>("/admin/policies/effective", run ?? undefined, !!run);
  return (
    <Card title="Effective policy checker">
      <div className="grid gap-3 sm:grid-cols-4">
        <Field label="Tenant ID">{(i) => <Input id={i} value={t} onChange={(e) => setTenant(e.target.value)} />}</Field>
        <Field label="Application">{(i) => <Select id={i} value={app} onChange={(e) => setApp(e.target.value)}><option value="">(none)</option>{apps.data?.items.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</Select>}</Field>
        <Field label="Model alias">{(i) => <Input id={i} value={alias} onChange={(e) => setAlias(e.target.value)} />}</Field>
        <div className="flex items-end"><Button disabled={!t || !alias} onClick={() => setRun({ tenant_id: t, application_id: app, alias })}>Check</Button></div>
      </div>
      {run && (
        <div className="mt-4" aria-live="polite">
          {eff.isLoading ? <p className="text-sm text-subtle">Checking...</p> : eff.error ? <ErrorState error={eff.error} /> : eff.data && (
            <div className="space-y-2 text-sm">
              <p>Result: <Badge tone={eff.data.allowed ? "ok" : "bad"}>{eff.data.allowed ? "allowed" : "denied"}</Badge></p>
              <p className="text-subtle">Max tokens {show(eff.data.max_tokens)} - RPM {eff.data.rpm_limit} - daily tokens {show(eff.data.daily_token_budget)} - daily cost {eff.data.daily_cost_budget_usd ?? "-"}</p>
              <ul className="list-disc pl-5 text-xs text-subtle">{eff.data.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}

export default function PoliciesPage() {
  const me = useMe();
  const scope = useScope();
  const defaultTenant = scope ?? (isPlatformAdmin(me.data) ? "acme" : (me.data?.tenant_id ?? ""));
  const q = usePaged<ModelPolicy>("/admin/policies", scope ? { tenant_id: scope } : undefined);
  const qc = useQueryClient();
  const [edit, setEdit] = useState<Partial<ModelPolicy> | null>(null);
  const del = useMutation({ mutationFn: (id: string) => api(`/admin/policies/${id}`, { method: "DELETE" }), onSuccess: () => void qc.invalidateQueries({ queryKey: ["paged"] }) });
  const items = q.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <>
      <PageHeader title="Policies" description="ABAC rules per tenant, application and model alias. Deny wins; numeric limits take the minimum."
        actions={<Button variant="primary" onClick={() => setEdit({})}><Plus className="h-4 w-4" aria-hidden />New policy</Button>} />
      <div className="space-y-4">
        {del.error && <p role="alert" className="text-sm text-bad">{errMsg(del.error)}</p>}
        <Card className="[&>div]:p-0">
          {q.isLoading ? <TableSkeleton /> : q.error ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : items.length === 0 ? <EmptyState title="No policies" hint="Without policies, tenant defaults apply." /> : (
            <>
              <DataTable head={["Tenant", "Application", "Alias", "Decision", "Max tokens", "RPM", "Daily tokens", "Daily USD", ""]}>
                {items.map((p) => (
                  <tr key={p.id}>
                    <Td><span className="inline-flex items-center gap-1">{p.tenant_id}{p.locked && <Badge tone="warn"><Lock className="mr-0.5 inline h-3 w-3" aria-hidden />locked</Badge>}</span></Td><Td>{p.application_id ?? "all"}</Td><Td><code className="font-mono text-xs">{p.model_alias}</code></Td>
                    <Td><Badge tone={p.allowed ? "ok" : "bad"}>{p.allowed ? "allow" : "deny"}</Badge></Td>
                    <Td>{show(p.max_tokens)}</Td><Td>{show(p.rpm_limit)}</Td><Td>{show(p.daily_token_budget)}</Td><Td>{p.daily_cost_budget_usd ?? "-"}</Td>
                    <Td><div className="flex justify-end gap-1">
                      <Button size="sm" variant="ghost" aria-label="Edit policy" disabled={p.locked && !isPlatformAdmin(me.data)} title={p.locked && !isPlatformAdmin(me.data) ? "Locked by the platform" : undefined} onClick={() => setEdit(p)}><Pencil className="h-3.5 w-3.5" /></Button>
                      <Button size="sm" variant="ghost" aria-label="Delete policy" disabled={p.locked && !isPlatformAdmin(me.data)} title={p.locked && !isPlatformAdmin(me.data) ? "Locked by the platform" : undefined} loading={del.isPending && del.variables === p.id} onClick={() => del.mutate(p.id)}><Trash2 className="h-3.5 w-3.5 text-bad" /></Button>
                    </div></Td>
                  </tr>
                ))}
              </DataTable>
              <LoadMore q={q} />
            </>
          )}
        </Card>
        <Effective defaultTenant={defaultTenant} />
      </div>
      <PolicyModal policy={edit} onClose={() => setEdit(null)} defaultTenant={defaultTenant} canLock={isPlatformAdmin(me.data)} />
    </>
  );
}
