"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Badge, Button, Card, DataTable, EmptyState, ErrorState, Field, Input, LoadMore, Modal, PageHeader, statusTone, TableSkeleton, Td } from "@/components/ui";
import { api, isPlatformAdmin, useMe, usePaged } from "@/lib/api";
import { errMsg, fmtDate } from "@/lib/format";
import type { Tenant } from "@/lib/types";

export default function TenantsPage() {
  const me = useMe();
  const q = usePaged<Tenant>("/admin/tenants", { limit: 50 });
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [id, setId] = useState("");
  const create = useMutation({
    mutationFn: () => api<Tenant>("/admin/tenants", { method: "POST", body: { id: id || undefined, name } }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["paged"] }); void qc.invalidateQueries({ queryKey: ["/admin/tenants"] }); setOpen(false); setName(""); setId(""); },
  });
  const items = q.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <>
      <PageHeader title="Tenants" description="Isolated customers with their own applications, keys, policies and guardrails."
        actions={isPlatformAdmin(me.data) ? <Button variant="primary" onClick={() => setOpen(true)}><Plus className="h-4 w-4" aria-hidden />New tenant</Button> : null} />
      <Card className="[&>div]:p-0">
        {q.isLoading ? <TableSkeleton /> : q.error ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : items.length === 0 ? <EmptyState title="No tenants" /> : (
          <>
            <DataTable head={["Name", "ID", "Status", "External providers", "Region", "Created"]}>
              {items.map((t) => (
                <tr key={t.id}>
                  <Td className="font-medium"><Link className="text-brand hover:underline" href={`/tenants/${t.id}`}>{t.name}</Link></Td>
                  <Td><code className="font-mono text-xs">{t.id}</code></Td>
                  <Td><Badge tone={statusTone(t.status)}>{t.status}</Badge></Td>
                  <Td>{t.settings.allow_external_providers ? "allowed" : "private only"}</Td>
                  <Td>{t.settings.data_region ?? "-"}</Td>
                  <Td>{fmtDate(t.created_at)}</Td>
                </tr>
              ))}
            </DataTable>
            <LoadMore q={q} />
          </>
        )}
      </Card>
      <Modal open={open} onClose={() => setOpen(false)} title="New tenant" footer={<><Button onClick={() => setOpen(false)}>Cancel</Button><Button variant="primary" loading={create.isPending} disabled={!name.trim()} onClick={() => create.mutate()}>Create</Button></>}>
        <Field label="Name">{(i) => <Input id={i} value={name} onChange={(e) => setName(e.target.value)} />}</Field>
        <Field label="ID (optional)" hint="Lowercase slug; generated if blank">{(i) => <Input id={i} value={id} onChange={(e) => setId(e.target.value)} />}</Field>
        {create.error && <p role="alert" className="text-sm text-bad">{errMsg(create.error)}</p>}
      </Modal>
    </>
  );
}
