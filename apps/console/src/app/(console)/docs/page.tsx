import type { Metadata } from "next";
import Link from "next/link";
import { FileText } from "lucide-react";
import { Card, PageHeader } from "@/components/ui";
import docs from "@/generated/docs.json";

export const metadata: Metadata = { title: "Documents" };
const ROUTES: Record<string, string> = { "arch.html": "/architecture", "guide.html": "/guide" };

export default function DocsIndexPage() {
  return (
    <div>
      <PageHeader title="Documents" description="Product documentation shipped with the console. Open in-app, or use the static file link to share." />
      <ul className="grid gap-4 sm:grid-cols-2">
        <li>
          <Card title={<Link href="/use-cases" className="hover:underline">Use cases</Link>}>
            <p className="text-sm text-subtle">The use-case taxonomy by Type, Subtype and Name, with status, run commands and links to the code walkthrough.</p>
            <p className="mt-3 text-xs"><Link href="/use-cases" className="text-brand hover:underline">Open in console</Link></p>
          </Card>
        </li>
        {docs.map((d) => (
          <li key={d.file}>
            <Card title={<span className="inline-flex items-center gap-2"><FileText className="h-4 w-4 text-brand" aria-hidden />{d.title}</span>}>
              <p className="text-sm text-subtle">{d.description || "Static document."}</p>
              <p className="mt-3 flex gap-4 text-xs">
                {ROUTES[d.file] && <Link href={ROUTES[d.file]} className="text-brand hover:underline">Open in console</Link>}
                <a href={`/docs/${d.file}`} target="_blank" rel="noreferrer" className="text-brand hover:underline">Open static file</a>
                <span className="font-mono text-subtle">/docs/{d.file}</span>
              </p>
            </Card>
          </li>
        ))}
      </ul>
    </div>
  );
}
