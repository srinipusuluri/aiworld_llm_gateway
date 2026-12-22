"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Button, Card, DataTable, EmptyState, ErrorState, Field, Input, LoadMore, Modal, PageHeader, TableSkeleton, Td } from "@/components/ui";
import { EvalsNav } from "@/components/evals-nav";
import { ImportBox } from "@/components/import-box";
import { api, usePaged } from "@/lib/api";
import { errMsg, fmtDate } from "@/lib/format";
import type { EvalDataset } from "@/lib/types";

export default function DatasetsPage() {
  const q = usePaged<EvalDataset>("/admin/evals/datasets", { limit: 50 });
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(""), [desc, setDesc] = useState(""), [jsonl, setJsonl] = useState("");
  const create = useMutation({
    mutationFn: () => api("/admin/evals/datasets", { method: "POST", body: { name, description: desc || undefined, jsonl: jsonl || undefined } }),
    onSuccess: () => { void qc.invalidateQueries(); setOpen(false); setName(""); setDesc(""); setJsonl(""); },
  });
  const del = useMutation({ mutationFn: (id: string) => api(`/admin/evals/datasets/${id}`, { method: "DELETE" }), onSuccess: () => void qc.invalidateQueries() });
  const items = q.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <>
      <PageHeader title="Datasets" description="Versioned eval inputs with optional expected answers (max 1000 items each)."
        actions={<Button variant="primary" onClick={() => setOpen(true)}><Plus className="h-4 w-4" aria-hidden />New dataset</Button>} />
      <EvalsNav />
      {del.error && <p role="alert" className="mb-2 text-sm text-bad">{errMsg(del.error)}</p>}
      <Card className="[&>div]:p-0">
        {q.isLoading ? <TableSkeleton /> : q.error ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : items.length === 0 ? <EmptyState title="No datasets" hint="Create one and paste JSONL." /> : (
          <>
            <DataTable head={["Name", "Items", "Version", "Description", "Updated", ""]}>
              {items.map((d) => (
                <tr key={d.id}>
                  <Td><Link className="font-medium text-brand hover:underline" href={`/evals/datasets/${d.id}`}>{d.name}</Link></Td>
                  <Td className="tabular-nums">{d.item_count}</Td><Td>v{d.version}</Td><Td className="max-w-sm truncate text-subtle">{d.description ?? "-"}</Td><Td>{fmtDate(d.updated_at)}</Td>
                  <Td><Button size="sm" variant="danger" aria-label={`Delete ${d.name}`} onClick={() => { if (confirm(`Delete dataset ${d.name}?`)) del.mutate(d.id); }}><Trash2 className="h-3.5 w-3.5" aria-hidden /></Button></Td>
                </tr>
              ))}
            </DataTable>
            <LoadMore q={q} />
          </>
        )}
      </Card>
      <Modal open={open} onClose={() => setOpen(false)} title="New dataset" wide
        footer={<><Button onClick={() => setOpen(false)}>Cancel</Button><Button variant="primary" loading={create.isPending} disabled={!name.trim()} onClick={() => create.mutate()}>Create</Button></>}>
        <div className="space-y-3">
          <Field label="Name">{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} placeholder="support-qa" />}</Field>
          <Field label="Description">{(id) => <Input id={id} value={desc} onChange={(e) => setDesc(e.target.value)} />}</Field>
          <ImportBox value={jsonl} onChange={setJsonl} />
          {create.error && <p role="alert" className="text-sm text-bad">{errMsg(create.error)}</p>}
        </div>
      </Modal>
    </>
  );
}
