"""Architecture diagram, request-pipeline flow, and controls-vs-standards heatmap (matplotlib patches)."""
from __future__ import annotations

import re
from collections import Counter, OrderedDict

import numpy as np
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

from common import tex
from common.envinfo import ROOT
from figgen import style
from figgen.style import PAL

CAPTIONS = {
    "fig_architecture": "Architecture of the LLM Gateway. Clients (OpenAI-compatible SDKs, MCP tools and the management console BFF) reach a single FastAPI process; middleware assigns request context, identity is resolved from API key, JWT or OIDC, authorization enforces RBAC/ABAC with tenant isolation, and the chat pipeline orchestrates limits, guardrails, cache and routing with fallback before provider adapters. State is behind storage protocols (SQL and key-value).",
    "fig_pipeline_flow": "Chat request pipeline (ordering as implemented in core/pipeline.py). Boxes carry the span name recorded in the request log; red-outlined side labels give the typical rejection status. Dashed boxes are optional stages.",
    "fig_standards_heatmap": "Gateway controls versus public frameworks, from the status column of docs/paper/standards-mapping.md (combined statuses take the more conservative value). Left: per-item status by framework. Right: counts by status. Statuses were assigned by reading the code and are not an audit or a compliance claim.",
}

TINT = {"core": "#DCE9F5", "edge": "#F5E6C8", "store": "#E4E4E4", "prov": "#DDF0E6", "side": "#F3DDE9"}


def box(ax, x, y, w, h, text, kind="core", fs=6.5, hatch=None, ls="-", bold=False):
    p = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.06", fc=TINT[kind], ec="black", lw=0.7, hatch=hatch, ls=ls)
    ax.add_patch(p)
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=fs, fontweight="bold" if bold else "normal", wrap=True)
    return (x, y, w, h)


def arrow(ax, a, b, style_="-|>", ls="-", rad=0.0, lw=0.8):
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle=style_, mutation_scale=7, lw=lw, ls=ls, color="black", connectionstyle=f"arc3,rad={rad}"))


def fig_architecture(figdir, suffix):
    fig, ax = style.plt.subplots(figsize=(7.1, 5.0))
    ax.set_xlim(0, 14.2)
    ax.set_ylim(0, 10)
    ax.axis("off")
    ax.grid(False)
    # clients
    box(ax, 0.2, 7.9, 2.4, 0.9, "OpenAI SDK / HTTP\nclients", "edge")
    box(ax, 0.2, 6.7, 2.4, 0.9, "MCP tools /\nAnthropic-style API", "edge")
    box(ax, 0.2, 5.5, 2.4, 0.9, "Next.js console\n(BFF, httpOnly JWT)", "edge")
    # gateway frame
    ax.add_patch(FancyBboxPatch((3.1, 2.2), 7.7, 7.4, boxstyle="round,pad=0.02,rounding_size=0.1", fc="white", ec="black", lw=1.2, ls="--"))
    ax.text(3.3, 9.3, "Gateway process (FastAPI / uvicorn, stateless per request)", fontsize=7, fontweight="bold", va="center")
    box(ax, 3.4, 8.2, 3.5, 0.7, "Request-context middleware\n(X-Request-ID, body limit, CORS)", "core")
    box(ax, 7.2, 8.2, 3.3, 0.7, "Auth: API key (HMAC) /\nJWT / OIDC", "core")
    box(ax, 3.4, 7.2, 7.1, 0.7, "Authz: RBAC + ABAC model policies, tenant isolation, audit", "core")
    # pipeline
    ax.add_patch(FancyBboxPatch((3.4, 3.9), 7.1, 3.0, boxstyle="round,pad=0.02,rounding_size=0.06", fc="#F8FAFC", ec="black", lw=0.8))
    ax.text(3.55, 6.65, "Chat pipeline", fontsize=7, fontweight="bold", va="center")
    names = [("Limits &\nsafety", 3.55, 5.5), ("Rate\nlimit", 5.0, 5.5), ("Guardrails\n(PII, injection,\nmoderation)", 6.45, 5.5), ("Cache", 8.0, 5.5), ("Router +\nfallback +\nbreaker", 9.1, 5.5)]
    xs = [3.55, 4.85, 6.15, 7.85, 8.85]
    ws = [1.2, 1.2, 1.6, 0.9, 1.5]
    for (n, _, _), x, w in zip(names, xs, ws):
        box(ax, x, 5.4, w, 1.0, n, "core", fs=6)
    for i in range(len(xs) - 1):
        arrow(ax, (xs[i] + ws[i], 5.9), (xs[i + 1], 5.9))
    box(ax, 3.55, 4.1, 2.3, 0.85, "Cost, budget,\nusage metering", "core", fs=6)
    box(ax, 6.05, 4.1, 2.2, 0.85, "Request log, spans,\naudit, OTLP export", "core", fs=6)
    box(ax, 8.45, 4.1, 1.9, 0.85, "Evals (offline,\nonline)", "core", fs=6)
    arrow(ax, (9.6, 5.4), (9.6, 4.95), ls="--")
    # side modules
    box(ax, 3.4, 2.4, 3.4, 1.2, "Admin API: tenants, apps, keys,\nmodels, routes, policies, limits,\nRAG, tools, batch, config, secrets", "side", fs=5.6)
    box(ax, 7.0, 2.4, 3.5, 1.2, "Tool gateway (allow-lists, approvals,\nSSRF checks); tools never execute in\nthe chat path; RAG, analytics, HA", "side", fs=5.6)
    # providers
    ax.text(12.2, 9.3, "Upstream providers", fontsize=7, fontweight="bold", ha="center")
    for i, t in enumerate(["OpenAI-compat.\n(OpenAI, Mistral,\nGroq, Ollama)", "Anthropic", "Gemini", "Bedrock (SigV4)", "Mock provider"]):
        box(ax, 11.3, 8.3 - i * 1.0, 1.9, 0.8, t, "prov", fs=6)
    ax.text(12.25, 3.6, "via provider adapters\n(raw httpx, no vendor SDKs)", fontsize=6, ha="center", style="italic")
    # storage
    ax.add_patch(FancyBboxPatch((3.4, 0.3), 7.1, 1.4, boxstyle="round,pad=0.02,rounding_size=0.06", fc="white", ec="black", lw=0.8))
    ax.text(3.55, 1.45, "Storage behind protocols", fontsize=7, fontweight="bold", va="center")
    box(ax, 3.6, 0.45, 3.2, 0.7, "SQL store (SQLite / Postgres)\ntenants, keys, logs, audit, RAG", "store", fs=6)
    box(ax, 7.1, 0.45, 3.2, 0.7, "KV store (Memory / Upstash REST)\ncounters, cache, breakers, leases", "store", fs=6)
    # arrows
    for y in (8.35, 7.15, 5.95):
        arrow(ax, (2.6, y), (3.4, 8.55 if y > 8 else (7.55 if y > 7 else 7.2)))
    arrow(ax, (6.9, 8.55), (7.2, 8.55))
    arrow(ax, (8.85, 8.2), (8.85, 7.9))
    arrow(ax, (6.95, 7.2), (6.95, 6.9))
    ax.plot([11.1, 11.1], [4.45, 9.1], color="black", lw=0.8)
    arrow(ax, (10.35, 5.9), (11.1, 5.9))
    for yy in (8.7, 7.7, 6.7, 5.7, 4.7):
        ax.plot([11.1, 11.3], [yy, yy], color="black", lw=0.8)
    arrow(ax, (6.0, 2.4), (5.2, 1.7), style_="<|-|>")
    arrow(ax, (8.0, 2.4), (8.7, 1.7), style_="<|-|>")
    fig.tight_layout()
    return style.save(fig, figdir, "fig_architecture", suffix)


def fig_pipeline(figdir, suffix):
    stages = [
        ("1  rbac", "chat:invoke\nRBAC", "403", False), ("2  limits", "kill switch, breakers,\nloop guard, quotas,\nTPM, spend, leases", "429", False),
        ("3  rate_limit", "key / tenant /\npolicy RPM", "429", False), ("4  template", "prompt template\n(optional)", "400", True),
        ("5  resolve", "alias -> candidates,\nABAC filter", "404/403", False), ("6  validate", "capability +\ncontext window", "400", False),
        ("7  budget", "daily token / cost\nbudgets", "429", False), ("8  guardrails_input", "size, blocked terms,\ninjection heuristics", "400", False),
        ("9  moderation_input", "category moderation\n(optional)", "400", True), ("10 pii", "redact / restore /\nblock", "400", False),
        ("11 rag", "retrieve, redact,\ninjection-filter\n(optional)", "404", True), ("12 cache_lookup", "exact match,\ntenant-keyed", "", True),
        ("13 route", "breaker + fallback\n+ provider call", "502/503/504", False), ("14 guardrails_output", "terms, moderation,\noutput PII redaction", "400", False),
        ("15 log + audit", "cost, budget record,\nrequest log, limits\nrecord_post", "", False),
    ]
    fig, ax = style.plt.subplots(figsize=(7.1, 4.6))
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 7.0)
    ax.axis("off")
    ax.grid(False)
    cols = 5
    w, h, gx, gy = 1.72, 1.15, 0.2, 0.95
    pos = []
    for i, (n, d, rej, opt) in enumerate(stages):
        r, c = divmod(i, cols)
        x = 0.1 + c * (w + gx)
        y = 5.25 - r * (h + gy)
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.06", fc=TINT["core"] if not opt else "white", ec="black", lw=0.8, ls="--" if opt else "-"))
        ax.text(x + w / 2, y + h - 0.2, n, ha="center", va="center", fontsize=6.3, fontweight="bold")
        ax.text(x + w / 2, y + h / 2 - 0.15, d, ha="center", va="center", fontsize=5.3)
        if rej:
            ax.text(x + w - 0.05, y - 0.17, rej, ha="right", va="center", fontsize=5.5, color="#B00020", fontweight="bold")
        pos.append((x, y))
    for i in range(len(stages) - 1):
        (x0, y0), (x1, y1) = pos[i], pos[i + 1]
        if y0 == y1:
            arrow(ax, (x0 + w, y0 + h / 2), (x1, y1 + h / 2))
        else:
            ym = y0 - 0.62
            ax.plot([x0 + w / 2, x0 + w / 2, x1 + w / 2], [y0 - 0.02, ym, ym], color="black", lw=0.8)
            arrow(ax, (x1 + w / 2, ym), (x1 + w / 2, y1 + h + 0.02))
    ax.text(0.1, 6.75, "client request  ->  authn (API key / JWT / OIDC, tenant from credential)  ->  pipeline", fontsize=7, va="center")
    ax.text(9.9, 0.2, "response: OpenAI-shaped + gateway metadata;\nSSE ends with data: [DONE]", fontsize=6, ha="right", va="center", style="italic")
    fig.tight_layout()
    return style.save(fig, figdir, "fig_pipeline_flow", suffix)


STATUS_ORDER = ["implemented", "partial", "planned", "not addressed"]
STATUS_SHADE = {"implemented": "#2A6F4E", "partial": "#E8C26A", "planned": "#C9573C", "not addressed": "#BDBDBD"}
STATUS_LETTER = {"implemented": "I", "partial": "P", "planned": "L", "not addressed": "-"}
STATUS_HATCH = {"implemented": "", "partial": "//", "planned": "xx", "not addressed": ".."}


def classify(cell: str) -> str:
    s = cell.lower()
    if "planned" in s:
        return "planned"
    if "partial" in s:
        return "partial"
    if s.strip().startswith("implemented") or "implemented" in s:
        return "implemented"
    return "not addressed"


def parse_standards() -> "OrderedDict[str, list[tuple[str, str]]]":
    text = (ROOT / "docs" / "paper" / "standards-mapping.md").read_text()
    out: OrderedDict = OrderedDict()
    cur = None
    for line in text.splitlines():
        if line.startswith("## Table 1"):
            cur = "OWASP LLM Top 10"
        elif line.startswith("OWASP API Security Top 10"):
            cur = "OWASP API Top 10"
        elif line.startswith("## Table 2"):
            cur = "NIST AI RMF / 600-1"
        elif line.startswith("## Table 3"):
            cur = "ISO 27001/42001/23894"
        elif line.startswith("## Table 4"):
            cur = "GDPR"
        elif line.startswith("## ") and not line.startswith("## Table"):
            cur = None
        if cur and line.startswith("|") and not re.match(r"^\|[-| ]+\|$", line):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 4 and cells[-1].lower() != "status":
                out.setdefault(cur, []).append((re.sub(r"\*+", "", cells[0])[:34], classify(cells[-1])))
    return out


def fig_standards(figdir, tabdir, suffix):
    data = parse_standards()
    fw = list(data)
    maxn = max(len(v) for v in data.values())
    fig, (a1, a2) = style.plt.subplots(1, 2, figsize=(7.1, 3.0), gridspec_kw={"width_ratios": [2.6, 1.2]})
    for r, f in enumerate(fw):
        for c, (name, st) in enumerate(data[f]):
            a1.add_patch(FancyBboxPatch((c + 0.05, -r - 0.45), 0.9, 0.9, boxstyle="round,pad=0,rounding_size=0.08", fc=STATUS_SHADE[st], ec="black", lw=0.4, hatch=STATUS_HATCH[st]))
            a1.text(c + 0.5, -r, STATUS_LETTER[st], ha="center", va="center", fontsize=6, fontweight="bold", color="white" if st in ("implemented", "planned") else "black")
    a1.set_xlim(0, maxn)
    a1.set_ylim(-len(fw) + 0.4, 0.6)
    a1.set_yticks([-i for i in range(len(fw))])
    a1.set_yticklabels(fw, fontsize=6.5)
    a1.set_xticks([])
    a1.grid(False)
    a1.set_xlabel("controls (in document order)")
    for s in ("left", "bottom"):
        a1.spines[s].set_visible(False)
    mat = np.array([[sum(1 for _, st in data[f] if st == s) for s in STATUS_ORDER] for f in fw], float)
    im = a2.imshow(mat, cmap="Greys", vmin=0, vmax=max(1, mat.max()), aspect="auto")
    for i in range(mat.shape[0]):
        for j in range(mat.shape[1]):
            a2.text(j, i, int(mat[i, j]), ha="center", va="center", fontsize=7, color="white" if mat[i, j] > mat.max() / 2 else "black")
    a2.set_xticks(range(len(STATUS_ORDER)))
    a2.set_xticklabels(["impl.", "partial", "planned", "n/a"], fontsize=6.5)
    a2.set_yticks(range(len(fw)))
    a2.set_yticklabels([])
    a2.grid(False)
    from matplotlib.patches import Patch
    a1.legend(handles=[Patch(fc=STATUS_SHADE[s], ec="black", hatch=STATUS_HATCH[s], label=f"{STATUS_LETTER[s]} = {s}") for s in STATUS_ORDER],
              loc="upper center", bbox_to_anchor=(0.5, -0.12), ncol=4, fontsize=6)
    fig.tight_layout()
    names = style.save(fig, figdir, "fig_standards_heatmap", suffix)
    rows = [[f] + [int(x) for x in mat[i]] + [int(mat[i].sum())] for i, f in enumerate(fw)]
    tex.write_table(tabdir / f"tab_standards_status{suffix}.tex", ["Framework", "Implemented", "Partial", "Planned", "Not addressed", "Total"], rows,
                    "Control status counts per framework (from docs/paper/standards-mapping.md; informative, not a compliance claim).",
                    "tab:standards-status", colfmt="lrrrrr", size=r"\scriptsize")
    return names + [f"tab_standards_status{suffix}.tex"]


def make_all(figdir, tabdir, suffix):
    out = fig_architecture(figdir, suffix) + fig_pipeline(figdir, suffix) + fig_standards(figdir, tabdir, suffix)
    return out
