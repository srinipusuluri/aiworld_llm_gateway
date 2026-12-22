import Link from "next/link";
import { DOC_LINKS, OWNER_NAME, PRODUCT_NAME, currentYear } from "@/lib/site";

/** `public` = unauthenticated pages (login): link to the static docs instead of the authenticated routes. */
export function SiteFooter({ variant = "console" }: { variant?: "console" | "public" }) {
  const cls = "hover:text-fg hover:underline";
  return (
    <footer className="border-t border-border px-4 py-4 text-xs text-subtle sm:px-6">
      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-x-6 gap-y-2">
        <p>© {currentYear()} {PRODUCT_NAME} · Built by {OWNER_NAME}</p>
        <nav aria-label="Documentation" className="flex flex-wrap gap-x-4 gap-y-1">
          {DOC_LINKS.map((l) => {
            const inApp = variant === "console" && l.key !== "api";
            return inApp
              ? <Link key={l.key} href={l.route} className={cls}>{l.label}</Link>
              : <a key={l.key} href={l.file} target="_blank" rel="noreferrer" className={cls}>{l.label}</a>;
          })}
        </nav>
      </div>
    </footer>
  );
}
