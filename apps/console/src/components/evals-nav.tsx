"use client";
import clsx from "clsx";
import Link from "next/link";
import { usePathname } from "next/navigation";

const TABS = [
  { href: "/evals", label: "Overview", exact: true },
  { href: "/evals/datasets", label: "Datasets" },
  { href: "/evals/runs", label: "Evals & runs" },
  { href: "/evals/online", label: "Online" },
];

export function EvalsNav() {
  const pathname = usePathname();
  return (
    <nav aria-label="Evals sections" className="mb-4 flex gap-1 border-b border-border">
      {TABS.map((t) => {
        const active = t.exact ? pathname === t.href : pathname === t.href || pathname.startsWith(t.href + "/");
        return (
          <Link key={t.href} href={t.href} aria-current={active ? "page" : undefined}
            className={clsx("-mb-px border-b-2 px-3 py-2 text-sm font-medium", active ? "border-brand text-fg" : "border-transparent text-subtle hover:text-fg")}>
            {t.label}
          </Link>
        );
      })}
    </nav>
  );
}

export const pct = (n: number | null | undefined) => (n === null || n === undefined ? "-" : `${(n * 100).toFixed(n >= 0.995 || n === 0 ? 0 : 1)}%`);
export const score = (n: number | null | undefined) => (n === null || n === undefined ? "-" : n.toFixed(2));

export const runTone = (s: string) => (s === "completed" ? "ok" : s === "failed" ? "bad" : "warn") as "ok" | "bad" | "warn";
