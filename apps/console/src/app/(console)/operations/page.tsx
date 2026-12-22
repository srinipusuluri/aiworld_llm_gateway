"use client";
import { CheckCircle2, DatabaseBackup, Download, ShieldCheck, XCircle } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, DataTable, EmptyState, PageHeader, QueryBoundary, Stat, Tabs, Td } from "@/components/ui";
import { Json, Notice } from "@/components/ops-ui";
import { fmtAgo, fmtDate, errMsg } from "@/lib/format";
import { downloadFile, useAction, useZ, zcall } from "@/lib/ops-api";
import * as S from "@/lib/schemas-ops";

type Tab = "ready" | "backups" | "status";
const kb = (n: number) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

export default function OperationsPage() {
  const [tab, setTab] = useState<Tab>("ready");
  return (
    <>
      <PageHeader title="Operations and HA" description="Dependency readiness, failover state, and backups with restore verification. Backups and failover status are platform-admin only." />
      <Tabs<Tab> value={tab} onChange={setTab} tabs={[{ id: "ready", label: "Ready checks" }, { id: "backups", label: "Backups" }, { id: "status", label: "HA status" }]} />
      {tab === "ready" && <Ready />}
      {tab === "backups" && <Backups />}
      {tab === "status" && <HaStatus />}
    </>
  );
}

function Ready() {
  const q = useZ("/ready", S.ReadyDetail);
  return (
    <QueryBoundary q={q}>
      {(d) => (
        <div className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-4">
            <Stat label="Overall" value={<Badge tone={d.status === "ok" ? "ok" : d.status === "degraded" ? "warn" : "bad"}>{d.status}</Badge>} />
            <Stat label="Storage" value={d.storage ?? "-"} hint={d.ephemeral ? "ephemeral" : undefined} /><Stat label="KV" value={d.kv ?? "-"} hint={d.kv_degraded ? "degraded" : undefined} />
            <Stat label="Draining" value={d.draining ? "Yes" : "No"} />
          </div>
          {(d.failed_critical?.length || d.impaired?.length) ? <Notice tone="bad">{d.failed_critical?.length ? `Critical failures: ${d.failed_critical.join(", ")}. ` : ""}{d.impaired?.length ? `Impaired: ${d.impaired.join(", ")}.` : ""}</Notice> : null}
          {d.checks && (
            <Card title="Checks" className="[&>div]:p-0">
              <DataTable head={["Check", "Result", "Latency", "Detail"]}>
                {Object.entries(d.checks).map(([name, c]) => (
                  <tr key={name}>
                    <Td className="font-medium">{name}</Td>
                    <Td>{c.ok ? <span className="inline-flex items-center gap-1 text-ok"><CheckCircle2 className="h-4 w-4" aria-hidden />ok</span> : <span className="inline-flex items-center gap-1 text-bad"><XCircle className="h-4 w-4" aria-hidden />failing</span>}{c.degraded ? <Badge tone="warn">degraded</Badge> : null}</Td>
                    <Td className="tabular-nums">{typeof c.latency_ms === "number" ? `${c.latency_ms.toFixed(1)} ms` : "-"}</Td>
                    <Td className="max-w-md truncate text-xs text-subtle">{Object.entries(c).filter(([k]) => !["ok", "latency_ms", "degraded"].includes(k)).map(([k, v]) => `${k}=${String(v)}`).join(" ") || "-"}</Td>
                  </tr>
                ))}
              </DataTable>
            </Card>
          )}
          {d.providers && <Card title="Providers"><div className="flex flex-wrap gap-1.5">{Object.entries(d.providers).map(([k, v]) => <Badge key={k} tone={v ? "ok" : "neutral"}>{k}: {v ? "configured" : "no key"}</Badge>)}</div></Card>}
          <Button onClick={() => void q.refetch()}>Re-run checks</Button>
        </div>
      )}
    </QueryBoundary>
  );
}

function Backups() {
  const q = useZ("/admin/ha/backups", S.Backups);
  const mk = useAction(() => zcall("/admin/ha/backup", S.BackupCreated, { method: "POST" }));
  const verify = useAction(() => zcall("/admin/ha/verify", S.Verification, { method: "POST" }));
  const dl = useAction((name: string) => downloadFile(`/admin/ha/backups/${name}/download`, {}, name));
  const v = verify.data ?? mk.data?.verification;
  return (
    <div className="space-y-4">
      <Notice>Archives contain hashed and encrypted secrets exactly as stored. On serverless hosts the backup directory is ephemeral, so download new backups immediately.</Notice>
      <div className="flex flex-wrap gap-2">
        <Button variant="primary" loading={mk.isPending} onClick={() => mk.mutate(undefined)}><DatabaseBackup className="h-4 w-4" aria-hidden />Create backup</Button>
        <Button loading={verify.isPending} onClick={() => verify.mutate(undefined)}><ShieldCheck className="h-4 w-4" aria-hidden />Verify live database</Button>
      </div>
      {(mk.error || verify.error || dl.error) && <p role="alert" className="text-sm text-bad">{errMsg(mk.error ?? verify.error ?? dl.error)}</p>}
      {mk.data && <p role="status" className="text-sm">Created <b>{mk.data.name}</b> ({kb(mk.data.bytes)}, sha256 <span className="font-mono text-xs">{mk.data.archive_sha256.slice(0, 16)}</span>).</p>}
      <Card title="Backups" className="[&>div]:p-0">
        <QueryBoundary q={q} isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No backups yet" hint="Create one now, then verify it restores." />}>
          {(d) => <DataTable head={["Archive", "Size", "Created", ""]}>{d.items.map((b) => <tr key={b.name}><Td className="font-mono text-xs">{b.name}</Td><Td>{kb(b.bytes)}</Td><Td>{fmtDate(b.modified)} ({fmtAgo(b.modified)})</Td><Td><Button size="sm" loading={dl.isPending && dl.variables === b.name} onClick={() => dl.mutate(b.name)}><Download className="h-3.5 w-3.5" aria-hidden />Download</Button></Td></tr>)}</DataTable>}
        </QueryBoundary>
      </Card>
      {v && (
        <Card title={<span className="flex items-center gap-2">Verification <Badge tone={v.ok ? "ok" : "bad"}>{v.ok ? "passed" : "failed"}</Badge></span>}>
          <div className="mb-3 grid gap-3 sm:grid-cols-3"><Stat label="Integrity" value={v.integrity_ok ? "OK" : "Problems"} /><Stat label="Total rows" value={v.total_rows ?? "-"} /><Stat label="Restore test" value={typeof v.restore_test === "object" && v.restore_test && "ok" in v.restore_test ? (v.restore_test.ok ? "OK" : "Failed") : "-"} /></div>
          {v.problems.length > 0 && <Json data={v.problems} />}
          <DataTable head={["Table", "Rows", "Expected", "Checksum"]}>
            {Object.entries(v.tables).map(([t, r]) => <tr key={t}><Td className="font-mono text-xs">{t}</Td><Td className="tabular-nums">{r.rows ?? "-"}</Td><Td className="tabular-nums">{r.expected_rows ?? "-"}</Td><Td><Badge tone={r.checksum_ok === false ? "bad" : "ok"}>{r.checksum_ok === false ? "mismatch" : "ok"}</Badge></Td></tr>)}
          </DataTable>
        </Card>
      )}
    </div>
  );
}

function HaStatus() {
  const q = useZ("/admin/ha/status", S.HaStatus);
  return (
    <QueryBoundary q={q}>
      {(d) => (
        <div className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-3">
            <Stat label="Draining" value={d.draining ? "Yes" : "No"} hint={d.draining ? "Refusing new work for shutdown" : "Accepting traffic"} />
            <Stat label="KV mode" value={String(d.kv.mode ?? "-")} hint={d.kv.degraded ? "degraded, using fallback" : "healthy"} />
            <Stat label="Read replica" value={d.replica.configured ? "Configured" : "None"} />
          </div>
          <Card title="KV failover"><Json data={d.kv} /></Card>
          <Card title="Replica"><Json data={d.replica} /></Card>
        </div>
      )}
    </QueryBoundary>
  );
}
