"use client";
import clsx from "clsx";
import { Activity, BarChart3, Boxes, Building2, FlaskConical, KeyRound, LayoutDashboard, LogOut, Menu, Moon, ScrollText, Settings, ShieldCheck, Sun, Network, Layers, ListChecks, BookOpen, Code2, FileInput, FileText, ClipboardCheck, Gauge, Wrench, Database, Lock, Scale, GitBranch, Receipt, Server } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { Banner, Select } from "@/components/ui";
import { SiteFooter } from "@/components/site-footer";
import docsIndex from "@/generated/docs.json";
import { isPlatformAdmin, setScope, useApi, useMe, useReady, useScope, useSession } from "@/lib/api";
import type { Page } from "@/lib/types";
import type { Tenant } from "@/lib/types";
import { useQueryClient } from "@tanstack/react-query";

const NAV = [
  { href: "/dashboard", label: "Dashboard", icon: LayoutDashboard },
  { href: "/playground", label: "Playground", icon: FlaskConical },
  { href: "/keys", label: "API keys", icon: KeyRound },
  { href: "/models", label: "Models", icon: Boxes },
  { href: "/tenants", label: "Tenants", icon: Building2 },
  { href: "/policies", label: "Policies", icon: ShieldCheck },
  { href: "/logs", label: "Logs", icon: ScrollText },
  { href: "/evals", label: "Evals", icon: ClipboardCheck },
  { href: "/usage", label: "Usage", icon: BarChart3 },
  { href: "/audit", label: "Audit", icon: Activity },
  { href: "/settings", label: "Settings", icon: Settings },
];

const NAV_GROUPS = [
  { title: "Safety and tools", items: [
    { href: "/limits", label: "Limits and safety", icon: Gauge },
    { href: "/tools", label: "Tools and MCP", icon: Wrench },
    { href: "/rag", label: "RAG", icon: Database },
  ] },
  { title: "Governance", items: [
    { href: "/secrets", label: "Keys and secrets", icon: Lock },
    { href: "/governance", label: "Data governance", icon: Scale },
    { href: "/config", label: "Config", icon: GitBranch },
  ] },
  { title: "Finance and ops", items: [
    { href: "/billing", label: "Billing and analytics", icon: Receipt },
    { href: "/operations", label: "Operations and HA", icon: Server },
  ] },
];

const hasDoc = (f: string) => (docsIndex as Array<{ file: string }>).some((d) => d.file === f);
const DOCS_NAV = [
  { href: "/architecture", label: "Architecture", icon: Layers },
  { href: "/use-cases", label: "Use cases", icon: ListChecks },
  { href: "/guide", label: "Guide & FAQ", icon: BookOpen },
  ...(hasDoc("use-case-code-walkthrough.html") ? [{ href: "/docs/use-case-code-walkthrough.html", label: "Code walkthrough", icon: Code2, external: true }] : []),
  ...(hasDoc("use-case-io.html") ? [{ href: "/docs/use-case-io.html", label: "Use case inputs/outputs", icon: FileInput, external: true }] : []),
  { href: "/docs", label: "All documents", icon: FileText },
];

function ThemeToggle() {
  const [dark, setDark] = useState(false);
  useEffect(() => setDark(document.documentElement.classList.contains("dark")), []);
  return (
    <button aria-label={dark ? "Switch to light theme" : "Switch to dark theme"} className="rounded-md p-2 hover:bg-muted"
      onClick={() => { const n = !dark; setDark(n); document.documentElement.classList.toggle("dark", n); localStorage.setItem("gw.theme", n ? "dark" : "light"); }}>
      {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
    </button>
  );
}

function ScopeSelect() {
  const scope = useScope();
  const qc = useQueryClient();
  const tenants = useApi<Page<Tenant>>("/admin/tenants", { limit: 100 });
  return (
    <label className="flex items-center gap-2 text-xs text-subtle">
      <span className="hidden sm:inline">Tenant scope</span>
      <Select aria-label="Tenant scope" className="h-8 w-40 text-xs" value={scope ?? ""} onChange={(e) => { setScope(e.target.value || null); void qc.invalidateQueries(); }}>
        <option value="">All tenants</option>
        {tenants.data?.items.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
      </Select>
    </label>
  );
}

export default function ConsoleLayout({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const session = useSession();
  const me = useMe();
  const ready = useReady();
  useEffect(() => setOpen(false), [pathname]);

  async function logout() {
    await fetch("/api/session", { method: "DELETE" });
    qc.clear(); setScope(null);
    router.replace("/login"); router.refresh();
  }

  return (
    <div className="min-h-screen lg:flex">
      <aside className={clsx("fixed inset-y-0 left-0 z-40 w-60 overflow-y-auto border-r border-border bg-surface transition-transform lg:static lg:translate-x-0", open ? "translate-x-0" : "-translate-x-full")}>
        <div className="flex h-14 items-center gap-2 border-b border-border px-4"><Network className="h-5 w-5 text-brand" aria-hidden /><span className="font-semibold">LLM Gateway</span></div>
        <nav aria-label="Main" className="space-y-0.5 p-2">
          {NAV.map(({ href, label, icon: Icon }) => {
            const active = pathname === href || pathname.startsWith(href + "/");
            return (
              <Link key={href} href={href} aria-current={active ? "page" : undefined}
                className={clsx("flex items-center gap-2.5 rounded-md px-3 py-2 text-sm", active ? "bg-brand/10 font-medium text-brand" : "text-subtle hover:bg-muted hover:text-fg")}>
                <Icon className="h-4 w-4" aria-hidden />{label}
              </Link>
            );
          })}
        </nav>
        {NAV_GROUPS.map((g) => (
          <div key={g.title}>
            <p className="px-5 pb-1 pt-3 text-[11px] font-semibold uppercase tracking-wide text-subtle">{g.title}</p>
            <nav aria-label={g.title} className="space-y-0.5 px-2">
              {g.items.map(({ href, label, icon: Icon }) => {
                const active = pathname === href || pathname.startsWith(href + "/");
                return (
                  <Link key={href} href={href} aria-current={active ? "page" : undefined}
                    className={clsx("flex items-center gap-2.5 rounded-md px-3 py-2 text-sm", active ? "bg-brand/10 font-medium text-brand" : "text-subtle hover:bg-muted hover:text-fg")}>
                    <Icon className="h-4 w-4" aria-hidden />{label}
                  </Link>
                );
              })}
            </nav>
          </div>
        ))}
        <p className="px-5 pb-1 pt-3 text-[11px] font-semibold uppercase tracking-wide text-subtle">Docs</p>
        <nav aria-label="Docs" className="space-y-0.5 px-2 pb-4">
          {DOCS_NAV.map(({ href, label, icon: Icon, ...rest }) => {
            const external = "external" in rest;
            const active = !external && (pathname === href || (href !== "/docs" && pathname.startsWith(href + "/")));
            const cls = clsx("flex items-center gap-2.5 rounded-md px-3 py-2 text-sm", active ? "bg-brand/10 font-medium text-brand" : "text-subtle hover:bg-muted hover:text-fg");
            return external
              ? <a key={href} href={href} target="_blank" rel="noreferrer" className={cls}><Icon className="h-4 w-4" aria-hidden />{label}</a>
              : <Link key={href} href={href} aria-current={active ? "page" : undefined} className={cls}><Icon className="h-4 w-4" aria-hidden />{label}</Link>;
          })}
        </nav>
      </aside>
      {open && <div className="fixed inset-0 z-30 bg-black/40 lg:hidden" onClick={() => setOpen(false)} aria-hidden />}
      <div className="flex min-w-0 flex-1 flex-col">
        {session.data?.demo && <Banner tone="info">Demo mode: GATEWAY_URL is not set, so this console runs on built-in mock data. Changes are in-memory only.</Banner>}
        {ready.data?.mock_fallback_active && <Banner tone="warn">Mock fallback active: requests may be answered by the mock provider when real providers are unavailable or unconfigured.</Banner>}
        {ready.data?.storage === "sqlite-ephemeral" && <Banner tone="warn">Ephemeral storage: the gateway is using a temporary SQLite database that resets on cold start. Configure DATABASE_URL for persistence.</Banner>}
        <header className="sticky top-0 z-20 flex h-14 items-center justify-between gap-3 border-b border-border bg-bg/90 px-4 backdrop-blur">
          <button className="rounded-md p-2 hover:bg-muted lg:hidden" aria-label="Open navigation" onClick={() => setOpen(true)}><Menu className="h-5 w-5" /></button>
          <div className="ml-auto flex items-center gap-3">
            {isPlatformAdmin(me.data) && <ScopeSelect />}
            <span className="hidden text-xs text-subtle sm:inline">{me.data ? `${me.data.subject} (${me.data.roles.join(", ")})` : ""}</span>
            <ThemeToggle />
            <button aria-label="Sign out" onClick={() => void logout()} className="rounded-md p-2 hover:bg-muted"><LogOut className="h-4 w-4" /></button>
          </div>
        </header>
        <main className="mx-auto w-full max-w-7xl flex-1 p-4 sm:p-6">{children}</main>
        <SiteFooter />
      </div>
    </div>
  );
}
