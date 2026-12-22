"use client";
import clsx from "clsx";
import { useState, type ReactNode } from "react";
import { Button, EmptyState, Input, Modal } from "@/components/ui";
import { isPlatformAdmin, useMe, useScope } from "@/lib/api";

/** Tenant-scoped pages need a tenant: a platform admin must pick one in the header scope selector. */
export function TenantGate({ children }: { children: ReactNode }) {
  const me = useMe();
  const scope = useScope();
  if (me.isLoading) return null;
  if (isPlatformAdmin(me.data) && !scope) {
    return <EmptyState title="Select a tenant" hint="This page acts on one tenant. Choose a tenant in the Tenant scope selector in the header." />;
  }
  return <>{children}</>;
}

/** Modal confirmation. With `phrase`, the user must type it exactly before the action enables. */
export function ConfirmDialog({ open, title, body, confirmLabel = "Confirm", phrase, danger, busy, error, onConfirm, onClose }: {
  open: boolean; title: string; body: ReactNode; confirmLabel?: string; phrase?: string; danger?: boolean; busy?: boolean; error?: string | null;
  onConfirm: () => void; onClose: () => void;
}) {
  const [typed, setTyped] = useState("");
  const okToGo = !phrase || typed === phrase;
  return (
    <Modal open={open} onClose={() => { setTyped(""); onClose(); }} title={title}
      footer={<>
        <Button onClick={() => { setTyped(""); onClose(); }}>Cancel</Button>
        <Button variant={danger ? "danger" : "primary"} disabled={!okToGo} loading={busy} onClick={onConfirm}>{confirmLabel}</Button>
      </>}>
      <div className="text-sm">{body}</div>
      {phrase && (
        <div className="space-y-1">
          <label className="text-xs font-medium text-subtle" htmlFor="confirm-phrase">Type <code className="rounded bg-muted px-1">{phrase}</code> to confirm</label>
          <Input id="confirm-phrase" autoComplete="off" value={typed} onChange={(e) => setTyped(e.target.value)} />
        </div>
      )}
      {error && <p role="alert" className="text-sm text-bad">{error}</p>}
    </Modal>
  );
}

export function Json({ data, className }: { data: unknown; className?: string }) {
  return <pre className={clsx("max-h-80 overflow-auto rounded-md border border-border bg-muted/40 p-3 font-mono text-xs leading-relaxed", className)}>{JSON.stringify(data, null, 2)}</pre>;
}

export function Notice({ tone = "info", children }: { tone?: "info" | "warn" | "bad"; children: ReactNode }) {
  return <p role="note" className={clsx("rounded-md border px-3 py-2 text-xs", tone === "warn" ? "border-warn/30 bg-warn/10 text-warn" : tone === "bad" ? "border-bad/30 bg-bad/10 text-bad" : "border-brand/30 bg-brand/10 text-brand")}>{children}</p>;
}

export function Meterbar({ pct, state }: { pct: number; state: string }) {
  const w = Math.max(0, Math.min(100, pct));
  return (
    <div className="h-2 w-full overflow-hidden rounded-full bg-muted" role="progressbar" aria-valuenow={Math.round(w)} aria-valuemin={0} aria-valuemax={100}>
      <div className={clsx("h-full", state === "exceeded" ? "bg-bad" : state === "warning" ? "bg-warn" : "bg-ok")} style={{ width: `${w}%` }} />
    </div>
  );
}

export const fmtNum = (n: number | null | undefined) => (n === null || n === undefined ? "-" : new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 }).format(n));
export const usd = (n: number | null | undefined) => (n === null || n === undefined ? "-" : `$${n.toFixed(Math.abs(n) < 1 && n !== 0 ? 4 : 2)}`);
export const tryJson = (s: string): { ok: true; value: unknown } | { ok: false; error: string } => {
  try { return { ok: true, value: JSON.parse(s) }; } catch (e) { return { ok: false, error: e instanceof Error ? e.message : "invalid JSON" }; }
};
