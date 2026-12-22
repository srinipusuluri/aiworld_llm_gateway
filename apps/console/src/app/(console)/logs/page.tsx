"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Button, Card, DataTable, EmptyState, ErrorState, Input, LoadMore, PageHeader, Select, statusTone, TableSkeleton, Td } from "@/components/ui";
import { usePaged } from "@/lib/api";
import { fmtDate, fmtMs, fmtUsd } from "@/lib/format";
import type { RequestLog } from "@/lib/types";

export default function LogsPage() {
  const [f, setF] = useState({ model: "", provider: "", status: "", from: "", to: "" });
  const [applied, setApplied] = useState(f);
  const q = usePaged<RequestLog>("/admin/logs", { ...applied, from: applied.from ? new Date(applied.from).toISOString() : "", to: applied.to ? new Date(applied.to).toISOString() : "", limit: 50 });
  const items = q.data?.pages.flatMap((p) => p.items) ?? [];
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  return (
    <>
      <PageHeader title="Request logs" description="Every request through the gateway, with trace detail." />
      <form className="mb-4 flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); setApplied(f); }}>
        <Input aria-label="Model alias" placeholder="Model alias" className="w-36" value={f.model} onChange={set("model")} />
        <Input aria-label="Provider" placeholder="Provider" className="w-32" value={f.provider} onChange={set("provider")} />
        <Select aria-label="Status" className="w-32" value={f.status} onChange={set("status")}><option value="">Any status</option><option value="success">success</option><option value="error">error</option><option value="blocked">blocked</option></Select>
        <Input aria-label="From" type="datetime-local" className="w-48" value={f.from} onChange={set("from")} />
        <Input aria-label="To" type="datetime-local" className="w-48" value={f.to} onChange={set("to")} />
        <Button type="submit" variant="primary">Apply</Button>
        <Button type="button" onClick={() => { const z = { model: "", provider: "", status: "", from: "", to: "" }; setF(z); setApplied(z); }}>Reset</Button>
      </form>
      <Card className="[&>div]:p-0">
        {q.isLoading ? <TableSkeleton rows={8} /> : q.error ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : items.length === 0 ? <EmptyState title="No matching requests" hint="Adjust the filters or send a request from the playground." /> : (
          <>
            <DataTable head={["Time", "Request", "Alias", "Provider", "Status", "Tokens", "Cost", "Latency", "Flags"]}>
              {items.map((l) => (
                <tr key={l.request_id} className="hover:bg-muted/50">
                  <Td>{fmtDate(l.created_at)}</Td>
                  <Td><Link className="font-mono text-xs text-brand hover:underline" href={`/logs/${l.request_id}`}>{l.request_id}</Link></Td>
                  <Td>{l.model_alias}</Td><Td>{l.provider ?? "-"}</Td>
                  <Td><Badge tone={statusTone(l.status)}>{l.status} {l.http_status}</Badge></Td>
                  <Td className="tabular-nums">{l.input_tokens + l.output_tokens}</Td><Td className="tabular-nums">{fmtUsd(l.cost_usd)}</Td><Td className="tabular-nums">{fmtMs(l.latency_ms)}</Td>
                  <Td><div className="flex gap-1">{l.cache_hit && <Badge tone="ok">cache</Badge>}{l.fallback_used && <Badge tone="warn">fallback</Badge>}{l.stream && <Badge>stream</Badge>}</div></Td>
                </tr>
              ))}
            </DataTable>
            <LoadMore q={q} />
          </>
        )}
      </Card>
    </>
  );
}
