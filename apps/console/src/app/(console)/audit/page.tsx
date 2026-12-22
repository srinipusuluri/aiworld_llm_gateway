"use client";
import { useState } from "react";
import { Badge, Card, DataTable, EmptyState, ErrorState, LoadMore, PageHeader, Select, statusTone, TableSkeleton, Td } from "@/components/ui";
import { usePaged } from "@/lib/api";
import { fmtDate } from "@/lib/format";
import type { AuditEvent } from "@/lib/types";
import Link from "next/link";

export default function AuditPage() {
  const [decision, setDecision] = useState("");
  const q = usePaged<AuditEvent>("/admin/audit", { decision, limit: 50 });
  const items = q.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <>
      <PageHeader title="Audit log" description="Authorization decisions, impersonation and admin changes."
        actions={<Select aria-label="Decision" className="w-36" value={decision} onChange={(e) => setDecision(e.target.value)}><option value="">All decisions</option><option value="allow">Allow</option><option value="deny">Deny</option></Select>} />
      <Card className="[&>div]:p-0">
        {q.isLoading ? <TableSkeleton rows={8} /> : q.error ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : items.length === 0 ? <EmptyState title="No audit events" /> : (
          <>
            <DataTable head={["Time", "Actor", "Tenant", "Action", "Resource", "Decision", "Reason", "Request"]}>
              {items.map((a) => (
                <tr key={a.id}>
                  <Td>{fmtDate(a.ts)}</Td><Td>{a.actor}</Td><Td>{a.tenant_id ?? "-"}</Td><Td><code className="font-mono text-xs">{a.action}</code></Td><Td>{a.resource}</Td>
                  <Td><Badge tone={statusTone(a.decision)}>{a.decision}</Badge></Td><Td className="max-w-xs truncate text-subtle" >{a.reason}</Td>
                  <Td>{a.request_id ? <Link className="font-mono text-xs text-brand hover:underline" href={`/logs/${a.request_id}`}>{a.request_id.slice(0, 12)}</Link> : "-"}</Td>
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
