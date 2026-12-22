// Build-time docs sync (built-in modules only). Run automatically before dev/build/typecheck.
//  - copies ../../arch.html (source of truth) -> public/docs/arch.html
//  - copies docs-src/*.html -> public/docs/ (authored docs live in docs-src so the owner token survives)
//  - renders ../../docs/use-case-code-walkthrough.md -> public/docs/use-case-code-walkthrough.html
//  - parses ../../docs/use-case-taxonomy.md -> src/generated/use-cases.json
//  - writes src/generated/docs.json (what documents exist) used by the sidebar and /docs
// Tokens replaced in HTML: __OWNER_NAME__, __YEAR__. Missing sources fall back to already-synced copies,
// so apps/console can be deployed on its own.
import { existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const repo = join(root, "..", "..");
const out = join(root, "public", "docs");
const gen = join(root, "src", "generated");
mkdirSync(out, { recursive: true });
mkdirSync(gen, { recursive: true });

function envVar(name) {
  if (process.env[name]) return process.env[name];
  for (const f of [".env.local", ".env.production", ".env"]) {
    const p = join(root, f);
    if (!existsSync(p)) continue;
    const m = readFileSync(p, "utf8").match(new RegExp(`^${name}=(.*)$`, "m"));
    if (m && m[1].trim()) return m[1].trim().replace(/^["']|["']$/g, "");
  }
  return "";
}
const OWNER = envVar("NEXT_PUBLIC_OWNER_NAME") || "Srini";
const YEAR = String(new Date().getFullYear());
const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const tokens = (s) => s.replaceAll("__OWNER_NAME__", esc(OWNER)).replaceAll("__YEAR__", YEAR);

const FAVICON = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='14' fill='%232563eb'/%3E%3Cg fill='none' stroke='%23fff' stroke-width='5' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M17 50V30a15 15 0 0 1 30 0v20'/%3E%3Cpath d='M9 40h38M39 32l8 8-8 8' stroke-width='4.5'/%3E%3C/g%3E%3C/svg%3E";

const docs = [];
const addDoc = (file, title, description) => docs.push({ file, title, description });

// 1. arch.html
const archSrc = join(repo, "arch.html");
if (existsSync(archSrc)) writeFileSync(join(out, "arch.html"), tokens(readFileSync(archSrc, "utf8")));
if (existsSync(join(out, "arch.html"))) addDoc("arch.html", "Architecture", "Layered architecture diagram: clients, hosting, gateway edge, API surface, pipeline, providers and storage.");

// 2. authored docs
const srcDir = join(root, "docs-src");
const meta = {
  "guide.html": ["User Guide & FAQ", "Quickstart, concepts, console tour, recipes, request/response reference, error codes, limits, security, troubleshooting and 30+ FAQs."],
  "use-case-io.html": ["Use case inputs and outputs", "For each use case: the request that goes in and the response that comes out."],
};
if (existsSync(srcDir)) for (const f of readdirSync(srcDir).filter((x) => x.endsWith(".html"))) {
  writeFileSync(join(out, f), tokens(readFileSync(join(srcDir, f), "utf8")));
}

// 3. walkthrough md -> html
function inline(s) {
  const codes = [];
  s = s.replace(/`([^`]+)`/g, (_, c) => { codes.push(c); return `\u0000${codes.length - 1}\u0000`; });
  s = esc(s)
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*\w])\*([^*\s][^*]*)\*(?!\w)/g, "$1<em>$2</em>")
    .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_, t, u) => `<a href="${u}">${t}</a>`);
  return s.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${esc(codes[+i])}</code>`);
}
const slug = (t) => t.toLowerCase().replace(/<[^>]+>/g, "").replace(/[^a-z0-9 _-]/g, "").trim().replace(/ /g, "-");
function mdToHtml(md) {
  const lines = md.split("\n"), body = [], toc = [];
  let i = 0, para = [], list = null;
  const flushP = () => { if (para.length) { body.push(`<p>${inline(para.join(" "))}</p>`); para = []; } };
  const flushL = () => { if (list) { body.push(`<${list.t}>${list.items.map((x) => `<li>${inline(x)}</li>`).join("")}</${list.t}>`); list = null; } };
  while (i < lines.length) {
    const l = lines[i];
    const fence = l.match(/^```(\w*)/);
    if (fence) {
      flushP(); flushL();
      const buf = []; i++;
      while (i < lines.length && !lines[i].startsWith("```")) buf.push(lines[i++]);
      i++;
      body.push(`<pre data-lang="${esc(fence[1])}"><code>${esc(buf.join("\n"))}</code></pre>`);
      continue;
    }
    const h = l.match(/^(#{1,4}) (.*)$/);
    if (h) {
      flushP(); flushL();
      const n = h[1].length, text = h[2];
      const uc = text.match(/^(UC\d+)\b/);
      const id = uc ? uc[1].toLowerCase() : slug(text);
      if (n >= 2 && n <= 3) toc.push({ n, id, text: text.replace(/`/g, "") });
      body.push(`<h${n} id="${id}">${inline(text)}</h${n}>`);
      i++; continue;
    }
    if (/^\|.*\|\s*$/.test(l) && /^\|[\s:|-]+\|\s*$/.test(lines[i + 1] || "")) {
      flushP(); flushL();
      const row = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const head = row(l); i += 2; const rows = [];
      while (i < lines.length && /^\|.*\|\s*$/.test(lines[i])) rows.push(row(lines[i++]));
      body.push(`<div class="tw"><table><thead><tr>${head.map((c) => `<th>${inline(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`);
      continue;
    }
    const li = l.match(/^\s*([-*]|\d+\.) (.*)$/);
    if (li) {
      flushP();
      const t = /\d/.test(li[1]) ? "ol" : "ul";
      if (!list || list.t !== t) { flushL(); list = { t, items: [] }; }
      list.items.push(li[2]); i++; continue;
    }
    if (list && /^\s{2,}\S/.test(l)) { list.items[list.items.length - 1] += " " + l.trim(); i++; continue; }
    if (/^---+$/.test(l)) { flushP(); flushL(); body.push("<hr>"); i++; continue; }
    if (l.trim() === "") { flushP(); flushL(); i++; continue; }
    flushL(); para.push(l.trim()); i++;
  }
  flushP(); flushL();
  return { html: body.join("\n"), toc };
}
const wtSrc = join(repo, "docs", "use-case-code-walkthrough.md");
const wtOut = join(out, "use-case-code-walkthrough.html");
if (existsSync(wtSrc)) {
  const { html, toc } = mdToHtml(readFileSync(wtSrc, "utf8"));
  const tocHtml = toc.map((t) => `<a class="l${t.n}" href="#${t.id}">${esc(t.text)}</a>`).join("");
  const page = `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>LLM Gateway - Use-case code walkthrough</title><link rel="icon" href="${FAVICON}">
<style>
:root{--bg:#fff;--fg:#0f172a;--mut:#64748b;--line:#e2e8f0;--code:#f1f5f9;--brand:#2563eb}
@media(prefers-color-scheme:dark){:root{--bg:#0b1220;--fg:#e6edf8;--mut:#93a4c3;--line:#26324d;--code:#111c33;--brand:#60a5fa}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.6 ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
.wrap{display:grid;grid-template-columns:280px minmax(0,1fr);max-width:1280px;margin:0 auto}
nav.toc{position:sticky;top:0;height:100vh;overflow:auto;padding:20px 14px;border-right:1px solid var(--line);font-size:13px}
nav.toc a{display:block;color:var(--mut);text-decoration:none;padding:3px 8px;border-radius:4px}nav.toc a:hover{color:var(--fg);background:var(--code)}nav.toc a.l3{padding-left:20px}
main{padding:24px 32px;min-width:0}h1,h2,h3,h4{line-height:1.25;scroll-margin-top:16px}h2{border-bottom:1px solid var(--line);padding-bottom:6px;margin-top:2.2em}h3{margin-top:2em}
a{color:var(--brand)}code{background:var(--code);padding:1px 5px;border-radius:4px;font:12.5px ui-monospace,Menlo,monospace}
pre{background:var(--code);border:1px solid var(--line);border-radius:8px;padding:12px;overflow:auto}pre code{background:none;padding:0;font-size:12.5px;line-height:1.5}
.tw{overflow:auto}table{border-collapse:collapse;font-size:13.5px}th,td{border:1px solid var(--line);padding:6px 10px;text-align:left;vertical-align:top}th{background:var(--code)}
footer{border-top:1px solid var(--line);margin-top:3em;padding:16px 0;color:var(--mut);font-size:12.5px}footer a{color:var(--mut);margin-right:14px}
@media(max-width:860px){.wrap{display:block}nav.toc{position:static;height:auto;max-height:240px;border-right:0;border-bottom:1px solid var(--line)}main{padding:16px}}
</style></head><body><div class="wrap"><nav class="toc" aria-label="Contents"><strong style="display:block;padding:3px 8px">Contents</strong>${tocHtml}</nav>
<main>${html}
<footer><span>&copy; __YEAR__ LLM Gateway &middot; Built by __OWNER_NAME__</span> &nbsp; <a href="arch.html">Architecture</a><a href="/use-cases" target="_top">Use cases</a><a href="guide.html">Guide &amp; FAQ</a><a href="guide.html#reference">API docs</a></footer></main></div></body></html>`;
  writeFileSync(wtOut, tokens(page));
}
if (existsSync(wtOut)) addDoc("use-case-code-walkthrough.html", "Use-case code walkthrough", "Code-level walkthrough of use cases UC01-UC70: what happens inside, with verified code snippets and file and line references.");
for (const f of ["guide.html", "use-case-io.html"]) if (existsSync(join(out, f))) addDoc(f, meta[f][0], meta[f][1]);
// other docs dropped into public/docs by others
for (const f of readdirSync(out).filter((x) => x.endsWith(".html") && !docs.some((d) => d.file === x))) {
  const t = readFileSync(join(out, f), "utf8").match(/<title>([^<]*)<\/title>/);
  addDoc(f, t ? t[1] : f, "");
}
writeFileSync(join(gen, "docs.json"), JSON.stringify(docs, null, 2) + "\n");

// 4. taxonomy
const taxSrc = join(repo, "docs", "use-case-taxonomy.md");
const wtIds = existsSync(wtSrc) ? new Set([...readFileSync(wtSrc, "utf8").matchAll(/^### (UC\d+)\b/gm)].map((m) => m[1])) : new Set();
// Console page where each use case is visible (only where known).
const PAGES = { UC01: "/playground", UC20: "/settings", UC13: "/playground", UC02: "/models", UC03: "/policies", UC04: "/playground", UC05: "/policies", UC06: "/models", UC07: "/logs", UC08: "/logs", UC09: "/policies", UC10: "/tenants", UC11: "/keys", UC12: "/usage", UC14: "/playground", UC15: "/playground", UC16: "/usage", UC17: "/logs", UC18: "/playground", UC19: "/logs", UC21: "/playground", UC35: "/models" };
if (existsSync(taxSrc)) {
  const items = [];
  for (const l of readFileSync(taxSrc, "utf8").split("\n")) {
    const m = l.match(/^\|\s*(UC\d+)\s*\|([^|]*)\|([^|]*)\|([^|]*)\|([^|]*)\|/);
    if (!m) continue;
    const status = m[5].trim();
    items.push({
      id: m[1], type: m[2].trim(), subtype: m[3].trim(), name: m[4].trim().replace(/`/g, ""),
      status: status === "built" ? "built" : "in_progress", statusLabel: status === "built" ? "built" : `in progress (${status.replace(/^feature\s*/i, "")})`,
      command: `python demo/run_usecases.py --only ${m[1]}`,
      walkthrough: wtIds.has(m[1]) ? `/docs/use-case-code-walkthrough.html#${m[1].toLowerCase()}` : null,
      page: PAGES[m[1]] ?? null,
    });
  }
  writeFileSync(join(gen, "use-cases.json"), JSON.stringify(items, null, 2) + "\n");
}
if (!existsSync(join(gen, "use-cases.json"))) writeFileSync(join(gen, "use-cases.json"), "[]\n");
console.log(`sync-docs: ${docs.length} docs, owner="${OWNER}"`);
