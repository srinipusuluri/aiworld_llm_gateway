"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState, type FormEvent } from "react";
import { Network } from "lucide-react";
import { Button, Field, Input } from "@/components/ui";
import { useSession } from "@/lib/api";
import { SiteFooter } from "@/components/site-footer";

function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const session = useSession();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    setBusy(true); setError(null);
    try {
      const res = await fetch("/api/session", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ username: fd.get("username"), password: fd.get("password") }) });
      if (!res.ok) { setError((await res.json().catch(() => null))?.error?.message ?? "Sign in failed"); return; }
      const next = params.get("next");
      router.replace(next && next.startsWith("/") && !next.startsWith("//") ? next : "/dashboard");
      router.refresh();
    } catch { setError("Network error"); } finally { setBusy(false); }
  }

  return (
    <div className="flex min-h-screen flex-col">
    <main className="flex flex-1 items-center justify-center p-4">
      <div className="w-full max-w-sm rounded-xl border border-border bg-surface p-6 shadow-sm">
        <div className="mb-6 flex items-center gap-2"><Network className="h-6 w-6 text-brand" aria-hidden /><span className="text-lg font-semibold">LLM Gateway</span></div>
        {session.data?.demo && <p className="mb-4 rounded-md bg-brand/10 p-2 text-xs text-brand">Demo mode: no gateway is configured. Any non-empty username and password will sign you in.</p>}
        <form onSubmit={submit} className="space-y-4">
          <Field label="Username">{(id) => <Input id={id} name="username" autoComplete="username" required autoFocus defaultValue={session.data?.demo ? "admin" : ""} />}</Field>
          <Field label="Password">{(id) => <Input id={id} name="password" type="password" autoComplete="current-password" required defaultValue={session.data?.demo ? "demo" : ""} />}</Field>
          {error && <p role="alert" className="text-sm text-bad">{error}</p>}
          <Button type="submit" variant="primary" loading={busy} className="w-full">Sign in</Button>
        </form>
      </div>
    </main>
    <SiteFooter variant="public" />
    </div>
  );
}
export default function LoginPage() { return <Suspense><LoginForm /></Suspense>; }
