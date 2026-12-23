#!/usr/bin/env python3
"""Generate llm_gateway_portal.html (single self-contained page) from the repo's real docs.

Sources: docs/use-case-taxonomy.md, docs/use-cases.md, docs/openapi.json.
Usage: python3 scripts/build_portal.py   (writes ./llm_gateway_portal.html)
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def parse_taxonomy() -> list[dict]:
    rows = []
    for line in (ROOT / "docs/use-case-taxonomy.md").read_text().splitlines():
        m = re.match(r"\|\s*(UC\d+)\s*\|\s*([^|]+)\|\s*([^|]+)\|\s*([^|]+)\|\s*([^|]+)\|", line)
        if m:
            rows.append({"id": m[1], "type": m[2].strip(), "subtype": m[3].strip(),
                         "name": m[4].strip(), "status": m[5].strip()})
    return sorted(rows, key=lambda r: int(r["id"][2:]))


def parse_usecase_docs() -> dict[str, dict]:
    text = (ROOT / "docs/use-cases.md").read_text()
    out: dict[str, dict] = {}
    for block in re.split(r"\n(?=### UC\d+)", text):
        m = re.match(r"### (UC\d+) ", block)
        if not m:
            continue
        fields: dict[str, str] = {}
        for line in block.splitlines()[1:]:
            line = line.strip()
            if not line.startswith("*"):
                continue
            for lab in re.finditer(r"\*\*([^*]+?):\*\*\s*(.*?)(?=\s+\*\*[^*]+?:\*\*|$)", line):
                fields[lab[1].strip().lower()] = lab[2].strip().rstrip(".")
        out[m[1]] = fields
    return out


def api_groups() -> list[dict]:
    spec = json.loads((ROOT / "docs/openapi.json").read_text())
    groups: dict[str, list] = {}
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            if method not in {"get", "post", "put", "patch", "delete"}:
                continue
            tag = (op.get("tags") or ["other"])[0]
            groups.setdefault(tag, []).append(
                {"m": method.upper(), "p": path, "s": op.get("summary", "")})
    return [{"tag": t, "ops": sorted(o, key=lambda x: (x["p"], x["m"]))}
            for t, o in sorted(groups.items())]


def main() -> None:
    tax = parse_taxonomy()
    docs = parse_usecase_docs()
    for r in tax:
        d = docs.get(r["id"], {})
        r["scenario"] = d.get("business scenario", "")
        r["demo"] = d.get("demonstrates", "")
        r["console"] = d.get("console", "")
        r["expected"] = d.get("expected", "")
    api = api_groups()
    data = {
        "uc": tax, "api": api,
        "stats": {"uc": len(tax), "types": len({r["type"] for r in tax}),
                  "paths": len(json.loads((ROOT / "docs/openapi.json").read_text())["paths"]),
                  "ops": sum(len(g["ops"]) for g in api)},
    }
    html = TEMPLATE.replace("/*__DATA__*/null", json.dumps(data, ensure_ascii=False))
    (ROOT / "llm_gateway_portal.html").write_text(html)
    print(f"wrote llm_gateway_portal.html: {len(tax)} use cases, {data['stats']['ops']} operations")


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en" data-theme="midnight">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LLM Gateway Portal</title>
<meta name="description" content="Everything about the LLM Gateway in one page: architecture, 70 use cases, API reference, plug-in guides, console tour, security, FAQ.">
<link id="fav" rel="icon" type="image/svg+xml" href="">
<style>
:root{--r:16px}
[data-theme=midnight]{--bg:#0b0d17;--bg2:#10142a;--card:#151935;--line:#272c55;--tx:#e8eaff;--mut:#98a0cf;--a:#6d5efc;--b:#22d3ee;--ok:#34d399;--warn:#fbbf24;--bad:#fb7185;--code:#080a14}
[data-theme=daylight]{--bg:#f6f7fb;--bg2:#ffffff;--card:#ffffff;--line:#dfe3f1;--tx:#171a33;--mut:#5a6188;--a:#5b4bf0;--b:#0891b2;--ok:#059669;--warn:#b45309;--bad:#e11d48;--code:#f0f2fa}
[data-theme=aurora]{--bg:#06141a;--bg2:#0a1f28;--card:#0d2a35;--line:#17475a;--tx:#e4fbff;--mut:#8dc3d1;--a:#14b8a6;--b:#a3e635;--ok:#4ade80;--warn:#fcd34d;--bad:#fb7185;--code:#041016}
[data-theme=sunset]{--bg:#190d14;--bg2:#241019;--card:#2d1420;--line:#552439;--tx:#ffeef3;--mut:#d3a1b3;--a:#f43f5e;--b:#fb923c;--ok:#4ade80;--warn:#fde047;--bad:#fb7185;--code:#12070c}
[data-theme=forest]{--bg:#0c140e;--bg2:#111d14;--card:#16261a;--line:#2a4a30;--tx:#eaf7ec;--mut:#9cc3a3;--a:#22c55e;--b:#eab308;--ok:#4ade80;--warn:#fcd34d;--bad:#fb7185;--code:#09100b}
*{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:70px}
body{margin:0;background:var(--bg);color:var(--tx);font:15.5px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,sans-serif;transition:background .25s,color .25s}
a{color:var(--b);text-decoration:none}a:hover{text-decoration:underline}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
code{background:var(--code);padding:1px 6px;border-radius:6px;font-size:.88em}
pre{background:var(--code);border:1px solid var(--line);border-radius:12px;padding:14px 16px;overflow:auto;margin:0;font-size:12.8px;line-height:1.55;position:relative}
.top{position:sticky;top:0;z-index:50;background:color-mix(in srgb,var(--bg) 85%,transparent);backdrop-filter:blur(12px);border-bottom:1px solid var(--line)}
.top .in{max-width:1240px;margin:0 auto;padding:0 20px;height:58px;display:flex;align-items:center;gap:16px}
.brand{font-weight:800;letter-spacing:.2px;display:flex;align-items:center;gap:9px;color:var(--tx)}
.brand svg{width:26px;height:26px}
.sp{flex:1}
.search{background:var(--card);border:1px solid var(--line);color:var(--tx);border-radius:10px;padding:8px 12px;width:min(300px,34vw);font-size:14px}
.themes{display:flex;gap:6px}
.sw{width:22px;height:22px;border-radius:50%;border:2px solid var(--line);cursor:pointer;padding:0}
.sw.on{outline:2px solid var(--tx);outline-offset:2px}
.layout{max-width:1240px;margin:0 auto;padding:0 20px;display:grid;grid-template-columns:210px 1fr;gap:34px}
aside{position:sticky;top:76px;align-self:start;height:calc(100vh - 90px);overflow:auto;padding:22px 0}
aside a{display:block;color:var(--mut);padding:6px 10px;border-radius:8px;font-size:14px}
aside a:hover,aside a.on{background:var(--card);color:var(--tx);text-decoration:none}
aside h6{margin:14px 10px 4px;font-size:11px;letter-spacing:1px;text-transform:uppercase;color:var(--mut)}
main{min-width:0}
section{padding:46px 0 10px;border-bottom:1px solid var(--line)}
section:last-of-type{border:0}
h1{font-size:clamp(32px,5vw,52px);line-height:1.08;letter-spacing:-1.1px;margin:6px 0 14px}
h1 em{font-style:normal;background:linear-gradient(90deg,var(--b),var(--a));-webkit-background-clip:text;background-clip:text;color:transparent}
h2{font-size:27px;letter-spacing:-.4px;margin:0 0 6px}
h3{font-size:17px;margin:0 0 6px}
.sub{color:var(--mut);margin:0 0 22px;max-width:760px}
.pill{display:inline-block;font-size:11.5px;letter-spacing:.8px;text-transform:uppercase;color:var(--b);border:1px solid var(--line);padding:4px 11px;border-radius:99px;background:color-mix(in srgb,var(--b) 8%,transparent)}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:22px 0}
.stat{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px}
.stat b{font-size:28px;display:block;line-height:1.1}.stat span{font-size:12.5px;color:var(--mut)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(290px,1fr));gap:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:16px 18px;transition:.18s}
.card:hover{border-color:var(--a);transform:translateY(-2px)}
.card p{margin:0;color:var(--mut);font-size:14px}
.tag{display:inline-block;font-size:11.5px;padding:2px 9px;border-radius:99px;background:color-mix(in srgb,var(--a) 18%,transparent);color:var(--tx);margin:6px 5px 0 0}
.btn{display:inline-block;padding:9px 16px;border-radius:10px;font-weight:600;font-size:13.5px;border:1px solid var(--line);color:var(--tx);background:var(--card);cursor:pointer}
.btn.p{background:linear-gradient(135deg,var(--a),var(--b));border:0;color:#fff}
.btn:hover{text-decoration:none;filter:brightness(1.1)}
.flow{display:flex;flex-wrap:wrap;gap:7px;align-items:center}
.n{background:var(--card);border:1px solid var(--line);border-radius:9px;padding:6px 10px;font-size:12.5px}
.n.k{border-color:var(--a);background:color-mix(in srgb,var(--a) 16%,var(--card))}.ar{color:var(--mut)}
.chips{display:flex;flex-wrap:wrap;gap:7px;margin:10px 0 14px}
.chip{border:1px solid var(--line);background:var(--card);color:var(--mut);border-radius:99px;padding:5px 12px;font-size:12.5px;cursor:pointer}
.chip.on{background:var(--a);border-color:var(--a);color:#fff}
.uc{background:var(--card);border:1px solid var(--line);border-radius:14px;margin:9px 0;overflow:hidden}
.uc summary{cursor:pointer;list-style:none;padding:12px 16px;display:flex;gap:12px;align-items:center}
.uc summary::-webkit-details-marker{display:none}
.uc .id{font:700 12.5px ui-monospace,monospace;color:#fff;background:var(--a);border-radius:7px;padding:2px 8px}
.uc .nm{font-weight:600}.uc .st{color:var(--mut);font-size:12.5px;margin-left:auto;text-align:right}
.uc .bd{padding:2px 18px 16px;border-top:1px solid var(--line);color:var(--mut);font-size:14px}
.uc .bd b{color:var(--tx)}.uc .bd p{margin:9px 0}
.uc[open]{border-color:var(--a)}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:9px 11px;border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--mut);font-weight:600}
.m{font:700 11px ui-monospace,monospace;padding:2px 7px;border-radius:6px;color:#fff}
.GET{background:#0ea5e9}.POST{background:#10b981}.PUT{background:#f59e0b}.PATCH{background:#a855f7}.DELETE{background:#ef4444}
.apig{margin:8px 0;background:var(--card);border:1px solid var(--line);border-radius:12px}
.apig summary{cursor:pointer;padding:10px 14px;font-weight:600;list-style:none;display:flex;justify-content:space-between}
.apig summary::-webkit-details-marker{display:none}
.apig .l{padding:2px 14px 12px;font-size:13px}
.apig .l div{display:flex;gap:9px;align-items:center;padding:3px 0;border-bottom:1px dashed var(--line)}
.apig .l code{background:none;padding:0}
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:14px}
.cap{font-size:11.5px;color:var(--mut);margin:0 0 5px;text-transform:uppercase;letter-spacing:.7px}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px}
.tabs button{background:var(--card);border:1px solid var(--line);color:var(--mut);border-radius:9px;padding:6px 12px;font-size:13px;cursor:pointer}
.tabs button.on{background:var(--a);color:#fff;border-color:var(--a)}
.honest{background:color-mix(in srgb,var(--warn) 9%,transparent);border:1px solid color-mix(in srgb,var(--warn) 45%,transparent);border-radius:14px;padding:14px 18px;font-size:14px}
.honest ul{margin:6px 0 0;padding-left:20px}
details.faq{background:var(--card);border:1px solid var(--line);border-radius:12px;margin:8px 0;padding:11px 16px}
details.faq summary{cursor:pointer;font-weight:600}details.faq p{margin:8px 0 2px;color:var(--mut)}
.copy{position:absolute;top:8px;right:8px;font-size:11px;padding:3px 8px;border-radius:7px;border:1px solid var(--line);background:var(--card);color:var(--mut);cursor:pointer}
.arch{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:12px;overflow:auto}
.arch text{fill:var(--tx);font:12px -apple-system,Segoe UI,sans-serif}.arch .bx{fill:var(--bg2);stroke:var(--line)}.arch .hi{fill:color-mix(in srgb,var(--a) 20%,var(--bg2));stroke:var(--a)}.arch .ln{stroke:var(--mut);fill:none}
footer{border-top:1px solid var(--line);padding:28px 20px;color:var(--mut);font-size:13.5px;text-align:center}
.hide{display:none!important}
#top{position:fixed;right:18px;bottom:18px;z-index:40}
@media(max-width:900px){.layout{grid-template-columns:1fr}aside{display:none}.two{grid-template-columns:1fr}.search{width:130px}}
</style>
</head>
<body>
<div class="top"><div class="in">
 <a class="brand" href="#home"><svg id="logo" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="var(--a)"/><path d="M8 22V10l8 6 8-6v12" fill="none" stroke="#fff" stroke-width="3" stroke-linejoin="round"/></svg>LLM Gateway Portal</a>
 <span class="sp"></span>
 <input id="gs" class="search" placeholder="Search use cases &amp; API…  ( / )" aria-label="search">
 <div class="themes" id="themes" title="Theme"></div>
</div></div>

<div class="layout">
<aside id="nav"></aside>
<main>

<section id="home">
 <span class="pill">Enterprise LLM control plane</span>
 <h1>One governed endpoint for <em>every</em> model.</h1>
 <p class="sub">OpenAI- and Anthropic-compatible gateway: authentication, RBAC/ABAC, PII redaction, guardrails, routing with retry and circuit breakers, limits and kill switches, caching, evals, billing, governance and an MCP tool gateway — FastAPI backend, Next.js admin console.</p>
 <div class="stats" id="stats"></div>
 <a class="btn p" href="#usecases">Explore the use cases</a> <a class="btn" href="#plug">Plug it in</a> <a class="btn" href="#api">API reference</a> <a class="btn" href="arch.html">Architecture page</a>
</section>

<section id="arch">
 <h2>Architecture</h2>
 <p class="sub">Clients talk to one endpoint. A fixed pipeline applies identity, policy and protection, then routes to a provider and records everything.</p>
 <div class="arch"><svg viewBox="0 0 1100 330" width="100%" role="img" aria-label="Architecture">
  <defs><marker id="ah" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0 0L8 4L0 8z" fill="var(--mut)"/></marker></defs>
  <rect class="bx" x="10" y="20" width="150" height="110" rx="12"/><text x="85" y="46" text-anchor="middle" font-weight="700">Clients</text>
  <text x="85" y="70" text-anchor="middle">OpenAI SDK</text><text x="85" y="88" text-anchor="middle">Anthropic SDK</text><text x="85" y="106" text-anchor="middle">MCP · curl · Console</text>
  <rect class="hi" x="210" y="10" width="560" height="310" rx="14"/><text x="490" y="34" text-anchor="middle" font-weight="700">Gateway (FastAPI)</text>
  <g><rect class="bx" x="228" y="50" width="120" height="58" rx="9"/><text x="288" y="75" text-anchor="middle">AuthN · RBAC</text><text x="288" y="93" text-anchor="middle">keys · JWT · OIDC</text>
  <rect class="bx" x="360" y="50" width="120" height="58" rx="9"/><text x="420" y="75" text-anchor="middle">Limits · Safety</text><text x="420" y="93" text-anchor="middle">quotas · kill switch</text>
  <rect class="bx" x="492" y="50" width="120" height="58" rx="9"/><text x="552" y="75" text-anchor="middle">Guardrails</text><text x="552" y="93" text-anchor="middle">PII · injection · mod</text>
  <rect class="bx" x="624" y="50" width="128" height="58" rx="9"/><text x="688" y="75" text-anchor="middle">RAG · Cache</text><text x="688" y="93" text-anchor="middle">templates · aliases</text></g>
  <g><rect class="bx" x="228" y="130" width="262" height="62" rx="9"/><text x="359" y="156" text-anchor="middle" font-weight="700">Router</text><text x="359" y="176" text-anchor="middle">priority · cheapest · weighted · canary · latency</text>
  <rect class="bx" x="502" y="130" width="250" height="62" rx="9"/><text x="627" y="156" text-anchor="middle" font-weight="700">Resilience</text><text x="627" y="176" text-anchor="middle">retry · circuit breaker · fallback</text></g>
  <g><rect class="bx" x="228" y="212" width="160" height="94" rx="9"/><text x="308" y="236" text-anchor="middle" font-weight="700">Control plane</text><text x="308" y="256" text-anchor="middle">policies · versions</text><text x="308" y="274" text-anchor="middle">secrets · BYOK</text><text x="308" y="292" text-anchor="middle">governance</text>
  <rect class="bx" x="400" y="212" width="170" height="94" rx="9"/><text x="485" y="236" text-anchor="middle" font-weight="700">Tool gateway</text><text x="485" y="256" text-anchor="middle">MCP · approvals</text><text x="485" y="274" text-anchor="middle">SSRF-guarded HTTP</text><text x="485" y="292" text-anchor="middle">calculator</text>
  <rect class="bx" x="582" y="212" width="170" height="94" rx="9"/><text x="667" y="236" text-anchor="middle" font-weight="700">Observe &amp; bill</text><text x="667" y="256" text-anchor="middle">logs · audit · OTLP</text><text x="667" y="274" text-anchor="middle">/metrics · alerts</text><text x="667" y="292" text-anchor="middle">cost · evals</text></g>
  <rect class="bx" x="830" y="20" width="260" height="170" rx="12"/><text x="960" y="46" text-anchor="middle" font-weight="700">Providers</text>
  <text x="960" y="72" text-anchor="middle">OpenAI-compatible (OpenAI, Mistral, Groq, Together)</text><text x="960" y="92" text-anchor="middle">Anthropic · Gemini</text><text x="960" y="112" text-anchor="middle">AWS Bedrock · Azure OpenAI</text><text x="960" y="132" text-anchor="middle">Mock (built-in, no keys)</text><text x="960" y="170" text-anchor="middle" fill="var(--mut)">adapters over raw httpx</text>
  <rect class="bx" x="830" y="212" width="260" height="94" rx="12"/><text x="960" y="238" text-anchor="middle" font-weight="700">State</text><text x="960" y="260" text-anchor="middle">SQL: SQLite · Postgres (Neon)</text><text x="960" y="280" text-anchor="middle">KV: memory · Upstash REST</text><text x="960" y="298" text-anchor="middle">optional read replica</text>
  <path class="ln" d="M160 75H208" marker-end="url(#ah)"/><path class="ln" d="M770 100H828" marker-end="url(#ah)"/><path class="ln" d="M770 260H828" marker-end="url(#ah)"/>
 </svg></div>
 <h3 style="margin-top:20px">Request pipeline</h3>
 <div class="flow" id="pipeline"></div>
</section>

<section id="features">
 <h2>Capabilities</h2>
 <p class="sub">The ten capability types used across the docs, demo runner and console.</p>
 <div class="grid" id="types"></div>
</section>

<section id="usecases">
 <h2>All use cases</h2>
 <p class="sub">Every use case has a runnable scenario: <code>python demo/run_usecases.py --only UCnn</code>. Click one to see the scenario, what it demonstrates, where to see it in the console and the expected outcome.</p>
 <div class="chips" id="chips"></div>
 <div id="ucs"></div><p id="ucn" class="sub"></p>
</section>

<section id="plug">
 <h2>Plug it in</h2>
 <p class="sub">Applications hold only gateway keys. Provider keys stay on the server (or encrypted per-tenant with BYOK).</p>
 <div class="tabs" id="ptabs"></div><div id="ppane"></div>
</section>

<section id="api">
 <h2>API reference</h2>
 <p class="sub">Generated from <code>docs/openapi.json</code>: <span id="apic"></span>. Auth: <code>Authorization: Bearer sk-gw-…</code> (apps) or an admin JWT.</p>
 <div id="apis"></div>
</section>

<section id="console">
 <h2>Console tour</h2>
 <p class="sub">Next.js admin console (JWT in an httpOnly cookie via a server-side proxy). Each page shows live data from the gateway.</p>
 <div class="grid" id="tour"></div>
</section>

<section id="safety">
 <h2>Limits &amp; safety</h2>
 <div class="two">
  <div class="card"><h3>Stop runaway usage</h3><p>Call-count quotas (minute/hour/day/month), tokens-per-minute, spend caps with an 80% warning, concurrency leases, per-request caps and bulk limits.</p><span class="tag">429 call_quota_exceeded</span><span class="tag">spend_cap_exceeded</span><span class="tag">concurrency_limit_exceeded</span></div>
  <div class="card"><h3>Stop runaway agents</h3><p>Send <code>gateway.run_id</code> or <code>X-Gateway-Run-Id</code>: the run breaker trips after N calls or tool iterations; loop and duplicate detection; consumer abuse breaker; anomaly auto-throttle.</p><span class="tag">run_limit_exceeded</span><span class="tag">loop_detected</span><span class="tag">consumer_circuit_open</span></div>
  <div class="card"><h3>Kill switches</h3><p>Pause global, tenant, application, key, model or provider instantly. Pauses and kill switches fail closed if the pause index is unreadable.</p><span class="tag">503 service_paused</span></div>
  <div class="card"><h3>Protect data</h3><p>PII redacted before cache key, provider call and logs; streaming hold buffer prevents split-value leaks; moderation, injection heuristics, JSON-Schema output validation with auto-repair.</p><span class="tag">pii_mode: redact_restore</span></div>
 </div>
</section>

<section id="status">
 <h2>Honest status</h2>
 <div class="honest"><b>Verified:</b> unit, integration, security and contract tests plus 70 end-to-end scenarios against the built-in mock provider and local fakes. An independent, model-assisted security review found 12 issues; 11 fixed, one partially (spend caps fail open if the KV store is down).
 <ul>
  <li>Real provider adapters are tested against fakes, not live accounts. Bedrock, Azure, Vault, AWS Secrets Manager were never run live; Postgres, Kubernetes and Compose HA paths are untested.</li>
  <li>Benchmarks use a mock upstream on one machine and measure gateway overhead only (see the white paper in <code>docs/paper/</code>).</li>
  <li>Standards references describe alignment of controls, not certification. Nothing is deployed by default; no license has been chosen.</li>
 </ul></div>
</section>

<section id="faq">
 <h2>FAQ</h2><div id="faqs"></div>
</section>

<section id="docs">
 <h2>Documentation map</h2>
 <table><tr><th>File</th><th>What</th></tr>
 <tr><td><a href="README.md">README.md</a></td><td>Overview, quick start, limitations</td></tr>
 <tr><td><a href="arch.html">arch.html</a></td><td>Architecture diagrams</td></tr>
 <tr><td><a href="docs/use-cases.md">docs/use-cases.md</a></td><td>All 70 use cases</td></tr>
 <tr><td><a href="docs/use-case-code-walkthrough.md">docs/use-case-code-walkthrough.md</a></td><td>How each use case is handled, with source snippets</td></tr>
 <tr><td><a href="docs/openapi.json">docs/openapi.json</a></td><td>OpenAPI spec</td></tr>
 <tr><td><a href="docs/runbooks/ha-dr.md">docs/runbooks/</a></td><td>HA/DR, incident response, restore</td></tr>
 <tr><td><a href="docs/review/opus-review.md">docs/review/opus-review.md</a></td><td>Security review and remediation</td></tr>
 <tr><td><a href="docs/paper/main.pdf">docs/paper/main.pdf</a></td><td>White paper (preliminary results)</td></tr>
 <tr><td><a href="docs/deck/LLM-Gateway-Demo.pptx">docs/deck/</a></td><td>Demo deck</td></tr></table>
</section>
</main></div>
<footer>© 2026 LLM Gateway · Built by Srini · developed with AI assistance · <a href="#home">back to top</a></footer>
<button class="btn" id="top" onclick="scrollTo({top:0})" aria-label="Top">↑</button>

<script>
const D=/*__DATA__*/null;
const $=s=>document.querySelector(s),esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const md=s=>esc(s).replace(/`([^`]+)`/g,'<code>$1</code>');
/* themes + favicon */
const THEMES={midnight:['#6d5efc','#0b0d17'],daylight:['#5b4bf0','#f6f7fb'],aurora:['#14b8a6','#06141a'],sunset:['#f43f5e','#190d14'],forest:['#22c55e','#0c140e']};
function setFav(t){const c=THEMES[t][0];const svg=`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="${c}"/><path d="M8 22V10l8 6 8-6v12" fill="none" stroke="white" stroke-width="3" stroke-linejoin="round"/></svg>`;$('#fav').href='data:image/svg+xml,'+encodeURIComponent(svg)}
function setTheme(t){document.documentElement.dataset.theme=t;localStorage.setItem('gwTheme',t);setFav(t);document.querySelectorAll('.sw').forEach(b=>b.classList.toggle('on',b.dataset.t===t))}
$('#themes').innerHTML=Object.entries(THEMES).map(([k,[a,b]])=>`<button class="sw" data-t="${k}" title="${k}" style="background:linear-gradient(135deg,${a} 50%,${b} 50%)"></button>`).join('');
$('#themes').onclick=e=>{if(e.target.dataset.t)setTheme(e.target.dataset.t)};
setTheme(localStorage.getItem('gwTheme')||(matchMedia('(prefers-color-scheme: light)').matches?'daylight':'midnight'));
/* stats */
$('#stats').innerHTML=[[D.stats.uc,'use cases, each runnable'],[D.stats.types,'capability types'],[D.stats.paths,'API paths'],[D.stats.ops,'API operations'],['1,000+','automated tests'],['6','provider adapter families']].map(([n,l])=>`<div class="stat"><b>${n}</b><span>${l}</span></div>`).join('');
/* pipeline */
const PL=['Request ID','AuthN','RBAC','Limits & kill switch','Rate limit','Template','Alias → ABAC','Budget','Input guardrails','PII redaction','RAG','Cache','Router · retry · breaker · fallback','Output guardrails · validation','PII restore','Cost · log · audit · metrics'];
const KEY=new Set(['AuthN','Limits & kill switch','Input guardrails','PII redaction','Router · retry · breaker · fallback','Output guardrails · validation']);
$('#pipeline').innerHTML=PL.map(p=>`<span class="n ${KEY.has(p)?'k':''}">${esc(p)}</span>`).join('<span class="ar">→</span>');
/* types */
const TYPEINFO={'Core LLM Access':['🔌','Chat, streaming, Anthropic Messages, embeddings, batch, templates, aliases and provider coverage.'],'Data Protection & Safety':['🛡️','PII redaction, injection and content guardrails, moderation, validation and output schema checks.'],'Access & Governance':['🔐','API keys, JWT/OIDC, RBAC/ABAC, locked policies, secret references and per-tenant provider keys.'],'Reliability & Resilience':['🔀','Routing strategies, circuit breakers, retry/backoff, failover, HA and disaster recovery.'],'Cost & Capacity Control':['💸','Quotas, spend caps, run breakers, kill switches, showback, reconciliation and forecasts.'],'Agents & Tools':['🧰','Governed tool gateway, approvals, MCP over HTTP and RAG.'],'Quality & Evaluation':['🧪','Datasets, eval runs, scorers, regression gates, online scoring and feedback.'],'Observability & Operations':['📊','Logs, spans, OTLP, Prometheus metrics, alert rules, readiness and audit.'],'Data Governance':['🗂️','Retention and purge, erasure, offboarding export, residency and encrypted stored text.'],'Configuration & Change Management':['🧭','Versions, diff, rollback, bundles, what-if simulator and staged rollout.']};
const types=[...new Set(D.uc.map(u=>u.type))];
$('#types').innerHTML=types.map(t=>{const n=D.uc.filter(u=>u.type===t).length,i=TYPEINFO[t]||['•',''];return `<div class="card" style="cursor:pointer" data-t="${esc(t)}"><div style="font-size:24px">${i[0]}</div><h3>${esc(t)}</h3><p>${i[1]}</p><span class="tag">${n} use cases</span></div>`}).join('');
$('#types').onclick=e=>{const c=e.target.closest('.card');if(c){curType=c.dataset.t;renderUC();$('#usecases').scrollIntoView()}};
/* use cases */
let curType='All',q='';
$('#chips').innerHTML=['All',...types].map(t=>`<button class="chip" data-t="${esc(t)}">${esc(t)}</button>`).join('');
$('#chips').onclick=e=>{if(e.target.dataset.t){curType=e.target.dataset.t;renderUC()}};
function renderUC(){document.querySelectorAll('.chip').forEach(c=>c.classList.toggle('on',c.dataset.t===curType));
 const L=D.uc.filter(u=>(curType==='All'||u.type===curType)&&(!q||(u.id+u.type+u.subtype+u.name+u.scenario+u.demo).toLowerCase().includes(q)));
 $('#ucs').innerHTML=L.map(u=>`<details class="uc" id="${u.id}"><summary><span class="id">${u.id}</span><span class="nm">${esc(u.name)}</span><span class="st">${esc(u.type)} › ${esc(u.subtype)}</span></summary><div class="bd">
 ${u.scenario?`<p><b>Business scenario.</b> ${md(u.scenario)}</p>`:''}${u.demo?`<p><b>Demonstrates.</b> ${md(u.demo)}</p>`:''}${u.expected?`<p><b>Expected.</b> ${md(u.expected)}</p>`:''}${u.console?`<p><b>See it in the console.</b> ${md(u.console)}</p>`:''}
 <pre>python demo/run_usecases.py --only ${u.id}<button class="copy" data-c="python demo/run_usecases.py --only ${u.id}">copy</button></pre>
 <p style="margin-bottom:0"><span class="tag">${esc(u.status)}</span><a class="tag" href="docs/samples/${u.id}.json">sample I/O (if captured)</a></p></div></details>`).join('');
 $('#ucn').textContent=L.length+' of '+D.uc.length+' use cases shown';}
renderUC();
/* plug */
const PLUG={
'OpenAI SDK':`from openai import OpenAI\nclient = OpenAI(base_url="https://YOUR-GATEWAY/v1", api_key="sk-gw-…")\nr = client.chat.completions.create(\n    model="fast",  # a gateway alias, not a provider model id\n    messages=[{"role":"user","content":"Hello"}],\n    extra_body={"gateway":{"cache":True,"pii_mode":"redact_restore"}})\nprint(r.choices[0].message.content, r.model_extra["gateway"]["cost_usd"])`,
'Anthropic SDK':`import anthropic\nclient = anthropic.Anthropic(base_url="https://YOUR-GATEWAY", api_key="sk-gw-…")\nm = client.messages.create(model="sonnet", max_tokens=256,\n    messages=[{"role":"user","content":"Hello"}])`,
'curl':`curl https://YOUR-GATEWAY/v1/chat/completions \\\n  -H "Authorization: Bearer sk-gw-…" -H "Content-Type: application/json" \\\n  -H "X-Gateway-Run-Id: run-42" \\\n  -d '{"model":"fast","messages":[{"role":"user","content":"Hi"}],"gateway":{"tags":["demo"]}}'`,
'MCP (HTTP)':`# list governed tools your key may call\ncurl -X POST https://YOUR-GATEWAY/mcp -H "Authorization: Bearer sk-gw-…" \\\n  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'`,
'Embeddings & batch':`curl https://YOUR-GATEWAY/v1/embeddings -H "Authorization: Bearer sk-gw-…" \\\n  -d '{"model":"embed","input":["hello","world"]}'\n\ncurl https://YOUR-GATEWAY/v1/batch/chat -H "Authorization: Bearer sk-gw-…" -d '{"requests":[…]}'`,
'Run locally':`cp .env.example .env     # placeholders only\nmake install\nmake run                 # http://localhost:8000/health\nmake console             # Next.js admin console\napps/gateway/.venv/bin/python demo/run_usecases.py --list`};
$('#ptabs').innerHTML=Object.keys(PLUG).map((k,i)=>`<button data-k="${k}" class="${i?'':'on'}">${k}</button>`).join('');
function showP(k){document.querySelectorAll('#ptabs button').forEach(b=>b.classList.toggle('on',b.dataset.k===k));$('#ppane').innerHTML=`<pre>${esc(PLUG[k])}<button class="copy" data-c="${esc(PLUG[k]).replace(/"/g,'&quot;')}">copy</button></pre>`}
$('#ptabs').onclick=e=>{if(e.target.dataset.k)showP(e.target.dataset.k)};showP('OpenAI SDK');
/* copy */
document.addEventListener('click',e=>{const b=e.target.closest('.copy');if(!b)return;const t=b.dataset.c.replace(/&quot;/g,'"').replace(/&lt;/g,'<').replace(/&gt;/g,'>').replace(/&amp;/g,'&');navigator.clipboard?.writeText(t);b.textContent='copied';setTimeout(()=>b.textContent='copy',1200)});
/* api */
$('#apic').textContent=D.stats.ops+' operations over '+D.stats.paths+' paths';
function renderAPI(){const f=q;$('#apis').innerHTML=D.api.map(g=>{const ops=g.ops.filter(o=>!f||(o.p+o.m+o.s+g.tag).toLowerCase().includes(f));if(!ops.length)return'';return `<details class="apig" ${f?'open':''}><summary><span>${esc(g.tag)}</span><span style="color:var(--mut);font-weight:400">${ops.length}</span></summary><div class="l">${ops.map(o=>`<div><span class="m ${o.m}">${o.m}</span><code>${esc(o.p)}</code><span style="color:var(--mut)">${esc(o.s)}</span></div>`).join('')}</div></details>`}).join('')}
renderAPI();
/* tour */
const TOUR=[['Dashboard','Traffic, cost, latency, error and cache KPIs with trends.'],['Playground','Send test chats; see PII redaction, cost and the routing trace.'],['Keys · Models · Tenants · Policies','Lifecycle, aliases and routes, RBAC/ABAC policies with an effective-policy checker.'],['Logs · Usage · Audit','Every request with spans, flags and feedback; usage by dimension; admin audit trail.'],['Limits','Quotas, caps, pauses, tripped run and consumer breakers.'],['Tools · RAG','Governed tools and approvals; collections, documents and search tester.'],['Secrets','Per-tenant provider keys (write-only) and secret references with test-resolve.'],['Governance','Retention, purge dry-run, erasure receipts, export/offboarding, regions.'],['Config','Versions, diff, rollback, drafts with staged rollout, simulator, export/import.'],['Billing','Showback and CSV, trends and forecast, reconciliation, alert rules and history.'],['Evals','Datasets, runs, comparisons, regression gate, online scoring, feedback.'],['Operations','Readiness checks, backups with verify, HA status.']];
$('#tour').innerHTML=TOUR.map(([t,d])=>`<div class="card"><h3>${t}</h3><p>${d}</p></div>`).join('');
/* faq */
const FAQ=[['Do I need the console?','No. The gateway is a plain HTTP API; everything is available under /admin. The console is optional.'],['Where do provider keys go?','Into environment variables or secret references (env, file, Vault, AWS Secrets Manager) on the gateway, or encrypted per tenant (BYOK). Applications only hold gateway keys.'],['What happens in a provider outage?','Retry with backoff on the same provider, then fallback along the route; after repeated failures the circuit breaker opens and traffic skips that provider; if all fail you get 503 all_providers_unavailable.'],['Is PII ever sent to the provider?','Redaction runs before the cache key, provider call and logs. In redact_restore mode values are restored in the reply. Detection is regex plus validators: it is not a compliance guarantee.'],['Can I stop a runaway agent?','Yes: run-level breaker via X-Gateway-Run-Id, loop detection, consumer breaker, anomaly auto-throttle and instant pauses.'],['Is it deployed anywhere?','No. The repo ships Vercel/Docker/Kubernetes configs; nothing has been deployed by default.'],['What license?','None chosen yet — all rights reserved until the owner picks one.']];
$('#faqs').innerHTML=FAQ.map(([a,b])=>`<details class="faq"><summary>${a}</summary><p>${b}</p></details>`).join('');
/* nav + search + scrollspy */
const SECS=[['home','Overview'],['arch','Architecture'],['features','Capabilities'],['usecases','Use cases'],['plug','Plug it in'],['api','API reference'],['console','Console tour'],['safety','Limits & safety'],['status','Honest status'],['faq','FAQ'],['docs','Docs map']];
$('#nav').innerHTML='<h6>Contents</h6>'+SECS.map(([i,l])=>`<a href="#${i}" data-s="${i}">${l}</a>`).join('');
const io=new IntersectionObserver(es=>es.forEach(e=>{if(e.isIntersecting)document.querySelectorAll('#nav a').forEach(a=>a.classList.toggle('on',a.dataset.s===e.target.id))}),{rootMargin:'-30% 0px -60% 0px'});
SECS.forEach(([i])=>io.observe(document.getElementById(i)));
$('#gs').oninput=e=>{q=e.target.value.trim().toLowerCase();curType='All';renderUC();renderAPI();if(q)$('#usecases').scrollIntoView()};
addEventListener('keydown',e=>{if(e.key==='/'&&document.activeElement.tagName!=='INPUT'){e.preventDefault();$('#gs').focus()}});
if(location.hash&&document.querySelector(location.hash+'.uc'))document.querySelector(location.hash).open=true;
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
