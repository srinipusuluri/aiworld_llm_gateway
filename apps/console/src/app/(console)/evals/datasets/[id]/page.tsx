"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Upload } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Badge, Button, Card, DataTable, ErrorState, Modal, PageHeader, Select, TableSkeleton, Td } from "@/components/ui";
import { EvalsNav } from "@/components/evals-nav";
import { ImportBox } from "@/components/import-box";
import { api, useApi } from "@/lib/api";
import { errMsg, fmtDate } from "@/lib/format";
import type { EvalDatasetFull } from "@/lib/types";

export default function DatasetDetailPage() {
  const { id } = useParams<{ id: string }>();
  const q = useApi<EvalDatasetFull>(`/admin/evals/datasets/${id}`);
  const qc = useQueryClient();
  const [open, setOpen] = useState(false), [jsonl, setJsonl] = useState(""), [mode, setMode] = useState("append");
  const imp = useMutation({
    mutationFn: () => api<{ added: number }>(`/admin/evals/datasets/${id}/import`, { method: "POST", body: { jsonl, mode } }),
    onSuccess: () => { void qc.invalidateQueries(); setOpen(false); setJsonl(""); },
  });
  const d = q.data;
  return (
    <>
      <Link href="/evals/datasets" className="mb-3 inline-flex items-center gap-1 text-xs text-subtle hover:text-fg"><ArrowLeft className="h-3 w-3" aria-hidden />Datasets</Link>
      <PageHeader title={d?.name ?? "Dataset"} description={d ? `${d.item_count} items, version ${d.version}, updated ${fmtDate(d.updated_at)}. ${d.description ?? ""}` : undefined}
        actions={<Button variant="primary" onClick={() => setOpen(true)}><Upload className="h-4 w-4" aria-hidden />Import JSONL</Button>} />
      <EvalsNav />
      <Card className="[&>div]:p-0">
        {q.isLoading ? <TableSkeleton rows={8} /> : q.error ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : d && (
          <DataTable head={["ID", "Input", "Expected", "Tags"]}>
            {d.items.map((it) => (
              <tr key={it.id}>
                <Td><code className="font-mono text-xs">{it.id}</code></Td>
                <Td className="max-w-md truncate" >{typeof it.input === "string" ? it.input : it.input.prompt ?? JSON.stringify(it.input.messages)}</Td>
                <Td className="max-w-xs truncate font-mono text-xs">{it.expected === undefined || it.expected === null ? "-" : typeof it.expected === "string" ? it.expected : JSON.stringify(it.expected)}</Td>
                <Td>{it.tags.map((t) => <Badge key={t}>{t}</Badge>)}</Td>
              </tr>
            ))}
          </DataTable>
        )}
      </Card>
      <Modal open={open} onClose={() => setOpen(false)} title="Import JSONL" wide
        footer={<><Button onClick={() => setOpen(false)}>Cancel</Button><Button variant="primary" loading={imp.isPending} disabled={!jsonl.trim()} onClick={() => imp.mutate()}>Import</Button></>}>
        <div className="space-y-3">
          <Select aria-label="Import mode" value={mode} onChange={(e) => setMode(e.target.value)}><option value="append">Append to existing items</option><option value="replace">Replace all items</option></Select>
          <ImportBox value={jsonl} onChange={setJsonl} />
          {imp.error && <p role="alert" className="text-sm text-bad">{errMsg(imp.error)}</p>}
        </div>
      </Modal>
    </>
  );
}
