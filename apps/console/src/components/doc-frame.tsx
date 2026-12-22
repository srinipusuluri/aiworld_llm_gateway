import { ExternalLink } from "lucide-react";

export function DocFrame({ title, src, description }: { title: string; src: string; description?: string }) {
  return (
    <div className="flex h-[calc(100vh-11rem)] min-h-[480px] flex-col overflow-hidden rounded-lg border border-border bg-surface">
      <div className="flex items-center justify-between gap-3 border-b border-border px-4 py-2.5">
        <div className="min-w-0">
          <h1 className="truncate text-sm font-semibold">{title}</h1>
          {description && <p className="truncate text-xs text-subtle">{description}</p>}
        </div>
        <a href={src} target="_blank" rel="noreferrer" className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-border px-2.5 py-1.5 text-xs hover:bg-muted">
          Open in new tab <ExternalLink className="h-3.5 w-3.5" aria-hidden />
        </a>
      </div>
      <iframe title={title} src={src} className="w-full flex-1 bg-white" />
    </div>
  );
}
