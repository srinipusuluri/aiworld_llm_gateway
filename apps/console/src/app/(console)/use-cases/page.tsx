"use client";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Badge, CopyButton, Input, PageHeader, Select } from "@/components/ui";
import cases from "@/generated/use-cases.json";

type UC = { id: string; type: string; subtype: string; name: string; status: "built" | "in_progress"; statusLabel: string; command: string; walkthrough: string | null; page: string | null };
const ALL = cases as UC[];

export default function UseCasesPage() {
  const [q, setQ] = useState("");
  const [type, setType] = useState("");
  const [status, setStatus] = useState("");
  const types = useMemo(() => Array.from(new Set(ALL.map((c) => c.type))), []);
  const filtered = useMemo(() => {
    const n = q.trim().toLowerCase();
    return ALL.filter((c) => (!type || c.type === type) && (!status || c.status === status) && (!n || `${c.id} ${c.type} ${c.subtype} ${c.name}`.toLowerCase().includes(n)));
  }, [q, type, status]);
  const groups = useMemo(() => {
    const m = new Map<string, Map<string, UC[]>>();
    for (const c of filtered) {
      const sub = m.get(c.type) ?? new Map<string, UC[]>();
      sub.set(c.subtype, [...(sub.get(c.subtype) ?? []), c]);
      m.set(c.type, sub);
    }
    return Array.from(m.entries());
  }, [filtered]);
  const built = ALL.filter((c) => c.status === "built").length;

  return (
    <div>
      <PageHeader title="Use cases" description={`${ALL.length} use cases named Type › Subtype › Name. ${built} built, ${ALL.length - built} feature work in progress.`} />
      <div className="mb-5 flex flex-wrap gap-3">
        <Input aria-label="Search use cases" placeholder="Search id, type, name" value={q} onChange={(e) => setQ(e.target.value)} className="!w-64" />
        <Select aria-label="Filter by type" value={type} onChange={(e) => setType(e.target.value)} className="!w-60">
          <option value="">All types</option>
          {types.map((t) => <option key={t} value={t}>{t}</option>)}
        </Select>
        <Select aria-label="Filter by status" value={status} onChange={(e) => setStatus(e.target.value)} className="!w-44">
          <option value="">Any status</option>
          <option value="built">Built</option>
          <option value="in_progress">In progress</option>
        </Select>
        <span className="self-center text-xs text-subtle">{filtered.length} shown</span>
      </div>
      {groups.length === 0 && <p className="rounded-lg border border-border p-8 text-center text-sm text-subtle">No use cases match.</p>}
      <div className="space-y-6">
        {groups.map(([t, subs]) => (
          <section key={t} aria-labelledby={`t-${t}`}>
            <h2 id={`t-${t}`} className="mb-2 text-sm font-semibold uppercase tracking-wide text-subtle">{t}</h2>
            <div className="space-y-4">
              {Array.from(subs.entries()).map(([s, items]) => (
                <div key={s} className="overflow-hidden rounded-lg border border-border bg-surface">
                  <h3 className="border-b border-border bg-muted px-4 py-2 text-sm font-medium">{t} › {s}</h3>
                  <ul className="divide-y divide-border">
                    {items.map((c) => (
                      <li key={c.id} className="flex flex-col gap-2 px-4 py-3 lg:flex-row lg:items-center lg:justify-between">
                        <div className="min-w-0">
                          <p className="text-sm"><span className="mr-2 font-mono text-xs text-subtle">{c.id}</span><span className="font-medium">{c.name}</span> <Badge tone={c.status === "built" ? "ok" : "warn"}>{c.statusLabel}</Badge></p>
                          <p className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
                            {c.walkthrough && <a href={c.walkthrough} target="_blank" rel="noreferrer" className="text-brand hover:underline">Code walkthrough</a>}
                            {c.page && <Link href={c.page} className="text-brand hover:underline">See it in {c.page}</Link>}
                            {!c.walkthrough && !c.page && <span className="text-subtle">No walkthrough yet</span>}
                          </p>
                        </div>
                        <div className="flex shrink-0 items-center gap-2">
                          <code className="rounded bg-muted px-2 py-1 font-mono text-[11px]">{c.command}</code>
                          <CopyButton text={c.command} />
                        </div>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          </section>
        ))}
      </div>
    </div>
  );
}
