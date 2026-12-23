// Builds docs/deck/LLM-Gateway-Demo.pptx. Run: NODE_PATH=<dir with pptxgenjs+sharp> node build_deck.js
const path = require("path");
const fs = require("fs");
const pptxgen = require("pptxgenjs");
const sharp = require("sharp");
const SKILL = process.env.PPTX_SKILL_DIR || "";
const HERE = __dirname;
const SC = (n) => path.join(HERE, "screens", n + ".png");
const OUTFILE = path.join(HERE, "LLM-Gateway-Demo.pptx");

const THEME = {
  name: "LLM Gateway",
  headFontFace: "Calibri",
  bodyFontFace: "Calibri",
  colors: { dk1: "0F172A", lt1: "FFFFFF", dk2: "334155", lt2: "F1F5F9", accent1: "3B82F6", accent2: "F59E0B", accent3: "16A34A", accent4: "E11D48", accent5: "64748B", accent6: "1D4ED8", hlink: "1D4ED8", folHlink: "64748B" },
};
const C = { dk: "0F172A", sl7: "334155", sl5: "64748B", sl3: "CBD5E1", sl2: "E2E8F0", sl1: "F1F5F9", blue: "3B82F6", blueD: "1D4ED8", blueL: "DBEAFE", amber: "F59E0B", amberL: "FEF3C7", rose: "E11D48", green: "16A34A", greenL: "DCFCE7", white: "FFFFFF" };
const FOOT = "LLM Gateway · Built by Srini";
const W = 13.333, H = 7.5;

async function main() {
  const pres = new pptxgen();
  pres.layout = "LAYOUT_WIDE";
  pres.author = "Srini";
  pres.title = "LLM Gateway: product demo";
  pres.theme = { headFontFace: THEME.headFontFace, bodyFontFace: THEME.bodyFontFace };
  const SCH = pres.SchemeColor;

  pres.defineSlideMaster({
    title: "DARK", background: { color: C.dk },
    objects: [
      { text: { text: FOOT, options: { x: 0.6, y: 7.0, w: 6, h: 0.3, fontSize: 11, color: "94A3B8", margin: 0 } } },
    ],
    slideNumber: { x: 12.2, y: 7.0, w: 0.6, h: 0.3, fontSize: 11, color: "94A3B8", align: "right" },
  });
  pres.defineSlideMaster({
    title: "LIGHT", background: { color: C.white },
    objects: [
      { text: { text: FOOT, options: { x: 0.6, y: 7.0, w: 6, h: 0.3, fontSize: 11, color: C.sl5, margin: 0 } } },
      { placeholder: { options: { name: "title", type: "title", x: 0.6, y: 0.35, w: 12.1, h: 0.9, fontSize: 32, bold: true, color: C.dk, margin: 0, valign: "middle", align: "left", fontFace: "Calibri" }, text: "" } },
    ],
    slideNumber: { x: 12.2, y: 7.0, w: 0.6, h: 0.3, fontSize: 11, color: C.sl5, align: "right" },
  });

  pres.defineSlideMaster({
    title: "LIGHTUC", background: { color: C.white },
    objects: [
      { text: { text: FOOT, options: { x: 0.6, y: 7.0, w: 6, h: 0.3, fontSize: 11, color: C.sl5, margin: 0 } } },
      { placeholder: { options: { name: "title", type: "title", x: 0.6, y: 0.3, w: 12.1, h: 0.85, fontSize: 22, bold: true, color: C.dk, margin: 0, valign: "middle", align: "left", fontFace: "Calibri" }, text: "" } },
    ],
    slideNumber: { x: 12.2, y: 7.0, w: 0.6, h: 0.3, fontSize: 11, color: C.sl5, align: "right" },
  });

  const P = (sx, sy, H) => [(sx * 3.28 + 96) / 2720, (sy * 3.28 - 110) / (H * 1.1333)];
  const slides = [];
  const seen = new Set();
  const sec = (t) => { t = t || "Opening"; if (!seen.has(t)) { seen.add(t); pres.addSection({ title: t }); } return t; };
  function light(title, notes, section) {
    const s = pres.addSlide({ masterName: "LIGHT", sectionTitle: sec(section) });
    s.addText(title, { placeholder: "title", align: "left" });
    s.addNotes(notes);
    slides.push(s);
    return s;
  }
  function dark(notes, section) {
    const s = pres.addSlide({ masterName: "DARK", sectionTitle: sec(section) });
    s.addNotes(notes);
    slides.push(s);
    return s;
  }
  const T = (s, text, o) => s.addText(text, Object.assign({ isTextBox: true, margin: 0, fontFace: "Calibri", color: C.dk, fontSize: 18 }, o));
  const card = (s, x, y, w, h, o) => s.addShape(pres.shapes.ROUNDED_RECTANGLE, Object.assign({ x, y, w, h, rectRadius: 0.1, fill: { color: C.sl1 }, line: { color: C.sl2, width: 1 } }, o || {}));
  const badge = (s, text, x, y, w, color, fg) => {
    s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y, w, h: 0.32, rectRadius: 0.16, fill: { color: color || C.amber }, line: { color: color || C.amber, width: 0 } });
    T(s, text, { x, y, w, h: 0.32, fontSize: 12, bold: true, color: fg || C.dk, align: "center", valign: "middle" });
  };
  // screenshot with numbered callouts. cal = [[fx, fy], ...] fractions in image
  function shot(s, name, x, y, maxW, maxH, cal, start) {
    const dim = require("child_process").execFileSync("python3", ["-c", "import sys;from PIL import Image;im=Image.open(sys.argv[1]);print(im.width,im.height)", SC(name)]).toString().trim().split(" ").map(Number);
    let w = maxW, h = (w * dim[1]) / dim[0];
    if (h > maxH) { h = maxH; w = (h * dim[0]) / dim[1]; }
    const ox = x + (maxW - w) / 2;
    s.addShape(pres.shapes.RECTANGLE, { x: ox - 0.04, y: y - 0.04, w: w + 0.08, h: h + 0.08, fill: { color: C.white }, line: { color: C.sl3, width: 1 }, shadow: { type: "outer", color: "0F172A", opacity: 0.18, blur: 8, offset: 3, angle: 90 } });
    s.addImage({ path: SC(name), x: ox, y, w, h, altText: "Console screenshot: " + name });
    (cal || []).forEach((c, i) => {
      const d = 0.4;
      const cx = Math.min(Math.max(ox + c[0] * w - d / 2, ox - 0.1), ox + w - d + 0.1);
      const cy = Math.min(Math.max(y + c[1] * h - d / 2, y - 0.1), y + h - d + 0.1);
      s.addShape(pres.shapes.OVAL, { x: cx, y: cy, w: d, h: d, fill: { color: C.rose }, line: { color: C.white, width: 2 } });
      T(s, String(i + 1 + (start || 0)), { x: cx, y: cy, w: d, h: d, align: "center", valign: "middle", fontSize: 16, bold: true, color: C.white });
    });
    return { w, h, x: ox };
  }
  // left-hand numbered legend
  function legend(s, items, x, y, w, gap, size) {
    let yy = y;
    items.forEach((it, i) => {
      const hh = it.h || 0.95;
      s.addShape(pres.shapes.OVAL, { x, y: yy + 0.03, w: 0.4, h: 0.4, fill: { color: C.rose }, line: { color: C.rose, width: 0 } });
      T(s, String(i + 1), { x, y: yy + 0.03, w: 0.4, h: 0.4, align: "center", valign: "middle", fontSize: 16, bold: true, color: C.white });
      T(s, [{ text: it.t, options: { bold: true, breakLine: true, fontSize: size || 18 } }, { text: it.d, options: { fontSize: (size || 18) - 3, color: C.sl7 } }], { x: x + 0.58, y: yy, w: w - 0.58, h: hh, valign: "top" });
      yy += hh + gap;
    });
  }
  function codeBox(s, lines, x, y, w, h, size) {
    s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y, w, h, rectRadius: 0.08, fill: { color: C.dk }, line: { color: C.dk, width: 0 } });
    T(s, lines.map((l, i) => ({ text: l, options: { breakLine: i < lines.length - 1, color: l.startsWith("#") ? "94A3B8" : "E2E8F0" } })), { x: x + 0.25, y: y + 0.2, w: w - 0.5, h: h - 0.4, fontFace: "Courier New", fontSize: size || 13, valign: "top" });
  }

  // ---------- 1 Title
  {
    const s = dark(
      "TALK TRACK: Welcome. I am Srini. Today I will show you LLM Gateway: one governed, OpenAI-compatible API that sits in front of every model provider. In the next 25 to 30 minutes I will explain the problem, walk the architecture, then demo each capability live in the console and against the API. Everything you will see is running locally on my laptop with a mock upstream provider; nothing is deployed yet, and I will be explicit about what is done and what is not.\nSETUP BEFORE THE SESSION: gateway running (uvicorn gateway.main:app), console running (npm run start), demo data loaded (python demo/load_demo_data.py and python demo/load_eval_data.py). Log in as admin with tenant scope set to Company A (acme) so Evals pages load."
    );
    s.addShape(pres.shapes.RECTANGLE, { x: 0, y: 0, w: W, h: H, fill: { color: C.dk }, line: { color: C.dk, width: 0 } });
    const svg = fs.readFileSync(path.join(HERE, "..", "..", "apps", "console", "src", "app", "icon.svg"));
    const png = await sharp(svg, { density: 600 }).resize(512, 512).png().toBuffer();
    s.addImage({ data: "image/png;base64," + png.toString("base64"), x: 0.9, y: 2.0, w: 2.2, h: 2.2, altText: "LLM Gateway logo: arch with arrow" });
    T(s, "LLM Gateway", { x: 3.6, y: 1.9, w: 9, h: 1.1, fontSize: 60, bold: true, color: C.white, valign: "middle" });
    T(s, "One governed, OpenAI-compatible API in front of every model provider", { x: 3.6, y: 3.05, w: 8.8, h: 1.1, fontSize: 26, color: "CBD5E1", valign: "top" });
    badge(s, "PRODUCT DEMO", 3.6, 4.5, 1.9, C.blue, C.white);
    T(s, "Presented by Srini  ·  Platform engineering, security and product", { x: 3.6, y: 5.0, w: 9, h: 0.4, fontSize: 16, color: "94A3B8" });
  }

  // ---------- 2 Problem
  {
    const s = light("Every app calling every provider directly does not scale",
      "TALK TRACK: Today each team wires its own provider SDK. That gives you five recurring problems. Keys are scattered across repos and CI. Nobody controls what personal data leaves for a third party. Cost is invisible until the invoice arrives. When one provider has an outage, the app is down. And there is no single audit trail answering who sent what, to which model, at what cost. The gateway is one control point that fixes all five without asking app teams to rewrite anything.\nQUESTION TO ASK THE ROOM: which of these have you already been bitten by?", "Context");
    const items = [
      ["Keys everywhere", "Provider keys in every repo, pipeline and laptop; rotation is a project."],
      ["No PII control", "Emails, card numbers and secrets flow to third parties unfiltered."],
      ["No cost control", "No per-team budget or rate limit; runaway agents burn money."],
      ["No fallback", "One provider outage becomes your outage."],
      ["No audit", "No single record of who called which model, with what result."],
    ];
    items.forEach((it, i) => {
      const x = 0.6 + (i % 3) * 4.1, y = i < 3 ? 1.6 : 4.15, w = 3.85;
      card(s, x, y, w, 2.3);
      s.addShape(pres.shapes.OVAL, { x: x + 0.3, y: y + 0.3, w: 0.6, h: 0.6, fill: { color: C.rose }, line: { color: C.rose, width: 0 } });
      T(s, "!", { x: x + 0.3, y: y + 0.3, w: 0.6, h: 0.6, align: "center", valign: "middle", fontSize: 26, bold: true, color: C.white });
      T(s, it[0], { x: x + 1.1, y: y + 0.3, w: w - 1.3, h: 0.6, fontSize: 22, bold: true, valign: "middle" });
      T(s, it[1], { x: x + 0.3, y: y + 1.15, w: w - 0.6, h: 1.0, fontSize: 16, color: C.sl7, valign: "top" });
    });
    card(s, 8.8 + 0, 4.15, 3.85, 2.3, { fill: { color: C.blue }, line: { color: C.blue, width: 0 } });
    T(s, "One control point", { x: 9.1, y: 4.45, w: 3.3, h: 0.5, fontSize: 22, bold: true, color: C.white });
    T(s, "Apps keep their OpenAI SDK. The gateway enforces policy in between.", { x: 9.1, y: 5.1, w: 3.3, h: 1.1, fontSize: 16, color: C.white, valign: "top" });
  }

  // ---------- 3 What it is
  {
    const s = light("What it is: one API, every provider, policy in the middle",
      "TALK TRACK: The gateway is a FastAPI service that speaks the OpenAI chat-completions protocol, plus Anthropic Messages and embeddings. Your app changes one thing: the base URL. The gateway authenticates the caller, applies tenant policy, redacts PII, picks a model through aliases and routes, fails over between providers, and records cost and a trace. A Next.js admin console sits on top for operators. It is stateless per request, so the same code runs on Vercel, Docker or Kubernetes.\nKEY LINE: the tenant always comes from the credential, never from the request body.", "Context");
    codeBox(s, [
      "# Before",
      "client = OpenAI(api_key=PROVIDER_KEY)",
      "",
      "# After: one line changes",
      "client = OpenAI(",
      '    base_url="https://gateway.example/v1",',
      '    api_key="sk-gw-...")',
      "",
      "client.chat.completions.create(",
      '    model="fast",   # alias, not a vendor id',
      "    messages=[...])",
    ], 0.6, 1.6, 6.4, 4.9, 15);
    const pts = [
      ["OpenAI-compatible", "Chat, streaming, embeddings, batch, tools. Anthropic /v1/messages and an MCP server too."],
      ["Policy-driven", "Per tenant, app and key: PII, models, limits, budgets. Locks stop tenants loosening them."],
      ["Observable", "Request id, trace spans, provider attempts, cost on every call."],
    ];
    pts.forEach((p, i) => {
      const y = 1.6 + i * 1.7;
      card(s, 7.4, y, 5.3, 1.5);
      T(s, p[0], { x: 7.7, y: y + 0.15, w: 4.8, h: 0.45, fontSize: 21, bold: true, color: C.blueD });
      T(s, p[1], { x: 7.7, y: y + 0.65, w: 4.8, h: 0.8, fontSize: 15, color: C.sl7, valign: "top" });
    });
  }

  // ---------- 4 Architecture (native)
  {
    const s = light("Architecture: clients, edge, pipeline, providers",
      "TALK TRACK: Read left to right. Clients on the left: OpenAI SDK and LangChain apps, Anthropic SDK and agents, MCP clients, and our own console, which talks to the gateway through a backend-for-frontend proxy with the JWT in an httpOnly cookie. The edge validates the request id, authenticates with an API key, JWT or OIDC, then checks role permissions and tenant isolation. The pipeline is the heart: limits, guardrails, cache, router with fallback and circuit breaker, provider adapters, and finally cost and usage. Providers are OpenAI-compatible endpoints, Anthropic, Gemini, Bedrock, and a mock provider for demos. State lives in SQL (sqlite locally, Postgres in production) and a KV store (in-memory or Upstash).\nSOURCE: arch.html and docs/architecture.md. Design decisions to mention: no vendor SDKs (raw httpx adapters), storage behind protocols, tools are never executed by the chat path.", "Context");
    const cols = [
      { x: 0.6, w: 2.7, label: "CLIENTS", items: ["OpenAI SDK / LangChain", "Anthropic SDK / agents", "MCP clients", "Admin console (Next.js, BFF)"] },
      { x: 3.75, w: 2.7, label: "EDGE (FastAPI)", items: ["Request-ID middleware", "Auth: API key, JWT, OIDC", "Authz + tenant isolation"] },
      { x: 6.9, w: 3.0, label: "PIPELINE", items: ["Limits and rate limit", "Guardrails: PII, injection, moderation", "Cache (per tenant)", "Router, fallback, circuit breaker", "Provider adapters", "Cost, budget, usage"] },
      { x: 10.35, w: 2.4, label: "PROVIDERS", items: ["OpenAI-compatible", "Anthropic, Gemini, Bedrock", "Mock provider"] },
    ];
    cols.forEach((c, ci) => {
      T(s, c.label, { x: c.x, y: 1.35, w: c.w, h: 0.3, fontSize: 12, bold: true, color: C.sl5 });
      const n = c.items.length, avail = ci === 2 ? 4.5 : 4.5, step = avail / n, bh = Math.min(0.72, step - 0.12);
      c.items.forEach((t, i) => {
        const y = 1.75 + i * step;
        const hi = ci === 2;
        s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: c.x, y, w: c.w, h: bh, rectRadius: 0.08, fill: { color: hi ? C.blueL : C.sl1 }, line: { color: hi ? C.blue : C.sl3, width: 1 } });
        T(s, t, { x: c.x + 0.1, y, w: c.w - 0.2, h: bh, fontSize: 14, bold: hi, align: "center", valign: "middle", color: C.dk });
      });
    });
    [[3.3, 3.75], [6.45, 6.9], [9.9, 10.35]].forEach(([a, b]) => s.addShape(pres.shapes.LINE, { x: a, y: 4.0, w: b - a, h: 0, line: { color: C.blueD, width: 2.5, endArrowType: "triangle" } }));
    // storage
    card(s, 6.9, 6.1, 1.45, 0.65, { fill: { color: C.amberL }, line: { color: C.amber, width: 1 } });
    T(s, "SQL: sqlite / Postgres", { x: 6.9, y: 6.1, w: 1.45, h: 0.65, fontSize: 11, align: "center", valign: "middle" });
    card(s, 8.45, 6.1, 1.45, 0.65, { fill: { color: C.amberL }, line: { color: C.amber, width: 1 } });
    T(s, "KV: memory / Upstash", { x: 8.45, y: 6.1, w: 1.45, h: 0.65, fontSize: 11, align: "center", valign: "middle" });
    T(s, "Stateless per request: same code on Vercel, Docker or Kubernetes", { x: 0.6, y: 6.15, w: 6, h: 0.5, fontSize: 14, color: C.sl7, italic: true });
  }

  // ---------- 5 Pipeline
  {
    const s = light("Request pipeline: every call passes the same ordered checks",
      "TALK TRACK: These are the real spans you will see in the trace timeline of any request in the Logs page, in order. First RBAC: role permissions and the model allow-list. Then limits: kill switches, quotas, run and loop breakers. Rate limit per policy. Resolve turns an alias or route into concrete targets. Validate checks context window and capabilities. Budget checks the daily token and cost budget. Then input guardrails for injection and blocked terms, moderation categories, and the PII step which redacts, redact-and-restores, or blocks. Only then do we hit the cache, call a provider with fallback, apply output guardrails, and write cost and the log.\nSOURCE: trace spans observed on a real request in this build; ordering also in docs/architecture.md.", "Context");
    const steps = [
      ["rbac", "Role permissions and model allow-list"],
      ["limits", "Kill switches, quotas, run and loop breakers"],
      ["rate_limit", "Requests per minute per policy"],
      ["resolve", "Alias or route to concrete targets"],
      ["validate", "Context window and capability checks"],
      ["budget", "Daily token and cost budget"],
      ["guardrails_input", "Injection heuristics, blocked terms"],
      ["moderation_input", "Moderation categories"],
      ["pii", "Redact, redact-and-restore or block"],
      ["finish", "Cache, provider call with fallback, output checks, log"],
    ];
    steps.forEach((st, i) => {
      const col = i % 5, row = Math.floor(i / 5);
      const x = 0.6 + col * 2.46, y = 1.75 + row * 2.55, w = 2.26, h = 2.2;
      const last = i === 9;
      card(s, x, y, w, h, last ? { fill: { color: C.blueL }, line: { color: C.blue, width: 1.5 } } : {});
      s.addShape(pres.shapes.OVAL, { x: x + 0.2, y: y + 0.2, w: 0.45, h: 0.45, fill: { color: C.blue }, line: { color: C.blue, width: 0 } });
      T(s, String(i + 1), { x: x + 0.2, y: y + 0.2, w: 0.45, h: 0.45, align: "center", valign: "middle", fontSize: 16, bold: true, color: C.white });
      T(s, st[0], { x: x + 0.2, y: y + 0.8, w: w - 0.4, h: 0.5, fontSize: st[0].length > 12 ? 13 : 16, bold: true, fontFace: "Courier New", valign: "top" });
      T(s, st[1], { x: x + 0.2, y: y + 1.35, w: w - 0.4, h: 0.8, fontSize: 14, color: C.sl7, valign: "top" });
    });
  }

  // ---------- 6 Feature map
  {
    const s = light("Feature map: 70 use cases in 10 types",
      "TALK TRACK: We organise everything as use cases named UCnn, Type, Subtype, Name. Source of truth is docs/use-case-taxonomy.md; the counts on this slide are computed from that file: Cost and Capacity Control 15, Core LLM Access 13, Agents and Tools 8, then Data Protection and Safety, Reliability, and Quality and Evaluation at 6 each, Access and Governance and Observability at 5 each, and Data Governance and Configuration Management at 3 each. That is 70 in total, and the taxonomy marks all 70 as built. In the real run for this deck the runnable suite executed all 70 scenarios: 68 passed outright, UC13 flaked once in the full run and passed on isolated rerun, and UC60 was skipped because it needs LOG_PROMPTS=true. Amber badges mark types that gained use cases recently (UC22 onward).", "Context");
    const types = [
      ["Core LLM Access", 13, "Chat, streaming, aliases, A/B and canary, Anthropic API, embeddings, batch, Bedrock, Azure", null],
      ["Cost & Capacity Control", 15, "Rate limits, budgets, quotas, run breakers, kill switches, billing, forecasts", "new"],
      ["Agents & Tools", 8, "Tool calls, governed tool gateway, approvals, MCP, RAG, prompt templates", null],
      ["Data Protection & Safety", 6, "PII redact or block, injection, moderation, validation, JSON-schema output checks", "new"],
      ["Reliability & Resilience", 6, "Fallback, circuit breaker, cache, retry with backoff, HA failover, backup and restore", "new"],
      ["Quality & Evaluation", 6, "Dataset evals, regression gate, LLM judge, safety evals, online scoring, feedback", null],
      ["Access & Governance", 5, "RBAC and locked policies, tenant isolation, key lifecycle, secret refs, BYOK", "new"],
      ["Observability & Operations", 5, "Request traces, OTLP export, error envelope, Prometheus metrics, alert rules", "new"],
      ["Data Governance", 3, "Retention and purge, erasure and export, residency and encryption at rest", "new"],
      ["Configuration & Change Mgmt", 3, "Versions, diff and rollback, bundles and simulator, staged rollout", "new"],
    ];
    types.forEach((t, i) => {
      const col = i % 5, row = Math.floor(i / 5);
      const x = 0.6 + col * 2.45, y = 1.6 + row * 2.75, w = 2.3, h = 2.55;
      card(s, x, y, w, h);
      T(s, String(t[1]), { x: x + 0.2, y: y + 0.12, w: 1.1, h: 0.8, fontSize: 40, bold: true, color: C.blueD, valign: "middle" });
      if (t[3]) badge(s, "new", x + w - 0.8, y + 0.3, 0.65, C.amber);
      T(s, t[0], { x: x + 0.2, y: y + 0.95, w: w - 0.4, h: 0.55, fontSize: 15, bold: true, valign: "top" });
      T(s, t[2], { x: x + 0.2, y: y + 1.5, w: w - 0.4, h: 1.0, fontSize: 11, color: C.sl7, valign: "top" });
    });
  }

  // ---------- 7 Drop-in
  {
    const s = light("Demo 1 · Drop-in compatibility: change the base URL",
      "WHAT TO SHOW: UC01, UC20, UC25, UC26, UC27 and the provider-coverage cases UC36 (Bedrock) and UC57 (Azure OpenAI) (Core LLM Access).\nCLICK-PATH: 1) Open the console, Models page: the registry of aliases (fast, economical, sonnet, mock-echo...) with context window and capabilities. 2) In a terminal run the OpenAI SDK snippet on the left with base_url pointing at the gateway and a demo key; point out that the model is an alias. 3) Show the Anthropic client calling /v1/messages, and /v1/embeddings.\nCOMMANDS: python demo/run_usecases.py --only UC01 UC20 UC25 UC26 UC27\nEXPECTED RESULT (from the real run for this deck): UC01 7/7 checks, UC20 8/8, UC25 16/16, UC26 18/18, UC27 11/11, UC36 6/6, UC57 3/3, all PASS (Bedrock and Azure ran without cloud credentials, so only the adapter and refusal paths were exercised). UC20 uses the real openai Python package against the gateway.\nTALK TRACK: There is no gateway SDK to adopt. Anything that speaks OpenAI or Anthropic works: LangChain, LlamaIndex, plain curl. Batch lets you send many chats in one request; sliced batch jobs are cron-driven.", "Demo");
    codeBox(s, [
      "from openai import OpenAI",
      "c = OpenAI(base_url=GATEWAY + '/v1',",
      "           api_key=GW_KEY)",
      "r = c.chat.completions.create(",
      "    model='fast',",
      "    messages=[{'role':'user',",
      "               'content':'Hello'}])",
      "",
      "# Anthropic wire format",
      "POST /v1/messages",
      "# Embeddings, batch",
      "POST /v1/embeddings",
      "POST /v1/batch",
    ], 0.6, 1.5, 5.6, 4.75, 14);
    T(s, "Suite: UC01, UC20, UC25-27 PASS; Bedrock UC36 and Azure UC57 adapters present", { x: 0.6, y: 6.4, w: 5.6, h: 0.4, fontSize: 14, bold: true, color: C.green });
    shot(s, "models", 6.5, 1.5, 6.3, 5.0, [[0.10,0.30],[0.62,0.30],[0.84,0.30]]);
    T(s, "1 aliases    2 provider and price    3 capabilities", { x: 6.5, y: 6.55, w: 6.3, h: 0.3, fontSize: 12, color: C.sl5, align: "center" });
  }

  // ---------- 8 PII playground
  {
    const s = light("Demo 2 · PII never reaches the provider",
      "WHAT TO SHOW: UC03 and UC04 (Data Protection and Safety).\nCLICK-PATH: Console, Playground. Leave model as is. In User prompt type: Draft a reply to jane.doe@example.com about card 4111 1111 1111 1111 please. Click Send. Scroll to What the provider saw. Then point at Gateway metadata.\nEXPECTED RESULT: Response reads 'Echo: Draft a reply to [EMAIL_1] about card [CREDIT_CARD_1] please.' The left box shows the original with the personal data highlighted; the right box shows what was sent to the provider with placeholders. Metadata shows PII redactions EMAIL x1, CREDIT_CARD x1, a request id, cost, latency.\nCOMMANDS: python demo/run_usecases.py --only UC03 UC04 (UC03 10/10, UC04 7/7 PASS in the real run).\nTALK TRACK: Redaction happens before the cache, the log and the provider, so personal data is never stored or sent. Modes: redact, redact_restore (the caller gets originals back, the provider and log never see them), and block (HTTP 400 pii_blocked). A request can tighten the tenant mode but never loosen it.", "Demo");
    legend(s, [
      { t: "Original prompt", d: "Email and card number highlighted.", h: 0.95 },
      { t: "Sent to provider", d: "[EMAIL_1] and [CREDIT_CARD_1] only.", h: 0.95 },
      { t: "Response", d: "Provider answer carries placeholders (or restored text in redact_restore).", h: 1.25 },
      { t: "Gateway metadata", d: "Counts per PII type, cost, latency, request id.", h: 1.0 },
    ], 0.6, 1.6, 4.3, 0.2, 19);
    shot(s, "playground", 5.2, 1.4, 7.6, 5.5, [[0.02,0.86],[0.505,0.86],[0.70,0.16],[0.68,0.49]]);
  }

  // ---------- 9 Guardrail policy
  {
    const s = light("Demo 2b · Guardrails are policy: modes, floors, live test",
      "WHAT TO SHOW: UC03, UC04, UC05, UC09 (policy lock) and UC53 (JSON-schema response validation with auto-repair, a Data Protection and Safety use case).\nCLICK-PATH: Console, Tenants, open Company A. Scroll to Guardrails. Show PII mode (redact), Minimum PII mode (floor), PII types, blocked terms, injection detection and output redaction. In Live test the sample text contains an email, phone, SSN and an injection phrase; click Run test.\nEXPECTED RESULT: the test returns the text with placeholders and flags the injection phrase. Setting the floor to 'redact' (platform admin only) means the effective mode can never be looser, even if the tenant or request asks for off.\nCOMMANDS: python demo/run_usecases.py --only UC05 UC34 UC53 (injection and blocked terms; moderation categories; output validation, UC53 14/14 PASS in the real run).\nTALK TRACK: Security sets the floor once; tenants can tighten but not loosen. The platform admin controls the floor and model locks; a tenant admin cannot override them.", "Demo");
    legend(s, [
      { t: "PII mode and floor", d: "Tenant mode can be stricter than the platform floor, never looser.", h: 1.35 },
      { t: "Types and blocked terms", d: "Choose which entity types and phrases to act on.", h: 1.2 },
      { t: "Live test", d: "Run sample text through the saved policy before rollout.", h: 1.2 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "tenant-guardrails", 4.9, 1.6, 7.9, 5.1, [[0.20,0.10],[0.52,0.47],[0.66,0.43]]);
  }

  // ---------- 10 Routing
  {
    const s = light("Demo 3 · Routing, retry, fallback and a trace you can read",
      "WHAT TO SHOW: UC06 (fallback), UC35 (circuit breaker), UC54 (retry with backoff, jitter and Retry-After), UC22 to UC24 (A/B, canary, latency routing).\nCOMMAND: curl -s $GW/v1/chat/completions -H 'X-API-Key: $KEY' -H 'Content-Type: application/json' -d '{\"model\":\"demo-fallback\",\"messages\":[{\"role\":\"user\",\"content\":\"hello from fallback demo\"}]}'. The route demo-fallback is [mock-fail, mock-echo].\nEXPECTED RESULT: HTTP 200 with gateway.fallback_used=true, gateway.attempts=2.\nCLICK-PATH: Console, Logs, click the request id (row with the amber 'fallback' flag). Walk the Summary, then the Trace timeline (each pipeline span and its duration), then Provider attempts: attempt 1 mock-fail error provider_unavailable, attempt 2 mock-echo success.\nSUITE: python demo/run_usecases.py --only UC06 UC22 UC23 UC24 UC35 UC54 (all PASS in the real run; UC54 11/11). UC22 A/B uses weights 70/30; UC23 canary routes 10 percent of users stickily to the new target.\nTALK TRACK: The caller sees one successful answer. Operators see exactly what happened. A circuit breaker stops hammering a failing provider; A/B and canary routes let you shift traffic between models safely.", "Demo");
    legend(s, [
      { t: "Flag: fallback", d: "200 to the caller despite a failed primary.", h: 0.95 },
      { t: "Trace timeline", d: "Each pipeline span with its duration.", h: 0.95 },
      { t: "Attempt 1: error", d: "mock-fail returns provider_unavailable.", h: 0.95 },
      { t: "Attempt 2: success", d: "mock-echo answers; attempts = 2.", h: 0.95 },
    ], 0.6, 1.6, 4.3, 0.2, 19);
    shot(s, "log-fallback", 5.2, 1.4, 7.6, 5.5, [[0.58, 0.28], [0.84, 0.53], [0.58, 0.915], [0.58, 0.975]]);
  }

  // ---------- 11 Limits
  {
    const s = light("Demo 4 · Limits and runaway protection return clean 429s",
      "WHAT TO SHOW: UC08 (rate limit), UC12 (budgets); limits API for run breaker, call quota and kill switch (UC37 to UC45).\nCOMMANDS (what I ran to produce the real values on this slide, against acme / app deck-agents): 1) POST /admin/limits/policies with scope=key, max_calls_per_run=3, calls_per_minute=9. 2) Send 5 chats with header X-Gateway-Run-Id: agent-run-42. 3) Send 8 more distinct chats. 4) POST /admin/limits/pause {kind:model,target:mock-echo,reason:...} then one chat, then POST /admin/limits/resume.\nEXPECTED RESULT (real, recorded): calls 1-3 of the run are 200; call 4 returns 429 run_limit_exceeded 'Run agent-run-42 tripped: max_calls_per_run (4 > 3). The run is terminal; start a new run_id.' with Retry-After 86400. The 10th call in the minute returns 429 call_quota_exceeded 'Call quota exceeded for key (minute window): 10 > 9' with Retry-After 60. A paused model returns 503 service_paused 'Service paused (model): deck demo kill switch' with Retry-After 30.\nCONSOLE: Logs, filter Status = error shows the 429 and 503 rows (right).\nCONSOLE: Limits and safety page, tab Tripped, shows agent-run-42 with the reason and a Reset button. The UC37 to UC45 scenarios now exist and passed in the full run for this deck. LOOP GUARD OBSERVATION: seven identical prompts on my policy-scoped key did not trip loop_detected, while on the plain demo key the 6th identical call did (HTTP 429); worth a follow-up.", "Demo");
    codeBox(s, [
      "run agent-run-42  call 3   200",
      "run agent-run-42  call 4   429 run_limit_exceeded",
      "  max_calls_per_run (4 > 3), terminal run",
      "  Retry-After: 86400",
      "",
      "key calls_per_minute=9   call 10",
      "  429 call_quota_exceeded  Retry-After: 60",
      "",
      "kill switch: pause model mock-echo",
      "  503 service_paused       Retry-After: 30",
    ], 0.6, 1.5, 6.0, 3.6, 13);
    T(s, "Values recorded from a real local run for this deck (acme, app deck-agents).", { x: 0.6, y: 5.2, w: 6.0, h: 0.4, fontSize: 12, color: C.sl5, italic: true });
    badge(s, "UC37-UC45: PASS in the real suite run", 0.6, 5.75, 4.4, C.greenL, C.green);
    shot(s, "limits-tripped", 6.9, 1.55, 5.9, 4.6, [[0.115,0.425],[0.34,0.425],[0.86,0.52]]);
    T(s, "Console, Limits and safety, Tripped: 1 run  2 reason  3 reset", { x: 6.9, y: 6.55, w: 5.9, h: 0.3, fontSize: 12, color: C.sl5, align: "center" });
  }

  // ---------- 11b
  {
    const s = light("Demo 4b \u00b7 Limits console: policies, live meters, kill switch",
      "WHAT TO SHOW: UC37 to UC45 (quotas, TPM and spend caps, concurrency, per-request size limits, run breaker, loop and duplicate detection, consumer breaker, kill switches, anomaly throttle).\nCLICK-PATH: set Tenant scope to Company A. Console, Limits and safety. Tab Policies: the Acme tenant envelope (300 calls per minute, 20,000 per day, 1,000,000 tokens per minute), the Salesforce CRM app limits and the deck-run-breaker key policy I created (9 calls per minute, 3 calls per run). Tab Usage meters: live counters against each limit with reset times. Tab Pauses and kill switch: Pause all traffic (global kill switch) and New pause for a tenant, app, key, model or provider.\nEXPECTED RESULT: meters show the real consumption of the run (36 of 20,000 calls per day etc.); with no pause active the page says Nothing is paused. Do not click Pause all traffic in a live demo unless you intend to.\nCOMMANDS: python demo/run_usecases.py --type 'Cost' (UC37 to UC45 PASS in the real run).\nTALK TRACK: The strictest value across tenant, app and key wins; locked policies cannot be loosened by tenant admins.", "Demo");
    legend(s, [
      { t: "Policy layers", d: "Tenant, app and key limits merge; strictest wins.", h: 1.1 },
      { t: "Run-breaker policy", d: "Key-scope policy: 9 calls per minute, 3 calls per run.", h: 1.1 },
      { t: "Live meters", d: "Counters against each limit. Kill switch: Pauses tab.", h: 1.3 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "limits-policies", 4.9, 1.45, 7.9, 2.5, [[0.235,0.565],[0.64,0.885]]);
    shot(s, "limits-meters", 4.9, 4.15, 7.9, 2.7, [[0.28,0.55]], 2);
  }
  // ---------- 14
  {
    const s = light("Demo 6 \u00b7 Governed tools and MCP: registry, approvals, audit",
      "WHAT TO SHOW: UC29 (authorized tool invocation), UC30 (human approval for write tools), UC31 (MCP server at /mcp), UC15 (prompt templates).\nCLICK-PATH: Tenant scope Company A. Console, Tools and MCP. Registry tab: calculator, create_support_case, export_customers, get_invoice, get_weather, lookup_customer, search_knowledge_base, each with kind, risk level, approval toggle, allow-list, rate per minute and an enable switch. export_customers is disabled by default and flagged high risk. Approvals queue tab: pending create_support_case requests; Approve or Deny (a requester cannot approve its own call, four-eyes is enforced by the backend). Invocations tab: every execution with caller, status, latency, output size and request id.\nCOMMANDS: python demo/run_usecases.py --only UC29 UC30 UC31 (21/21, 16/16, 15/15 PASS in the real run). To create a pending approval yourself: POST /v1/tools/create_support_case/invoke with {\"arguments\":{\"customer_id\":\"C-1001\",\"subject\":\"Refund request\"}} using an app key; expect HTTP 202 approval_required with an approval_id.\nEXPECTED RESULT: the 202 call appears as pending in the Approvals queue; a calculator or get_weather call appears as success in Invocations.\nTALK TRACK: The chat path never executes tools. Execution is an explicit, audited call with allow-lists, rate limits, argument schema validation, PII redaction of output and, for write tools, a single-use approval token bound to the arguments. The same registry is exposed over MCP at /mcp.", "Demo");
    legend(s, [
      { t: "Risk and approval", d: "High-risk write tools require human approval.", h: 1.2 },
      { t: "Per-tool controls", d: "Allow-list, rate per minute, enable switch.", h: 1.1 },
      { t: "Approvals queue", d: "Approve or deny; no self-approval.", h: 1.1 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "tools", 5.3, 1.55, 7.5, 3.2, [[0.385,0.35],[0.83,0.35]]);
    shot(s, "tools-approvals", 5.3, 4.85, 7.5, 2.0, [[0.85,0.535]], 2);
  }
  // ---------- 14b
  {
    const s = light("Demo 6b \u00b7 RAG with citations and tenant isolation",
      "WHAT TO SHOW: UC32 (grounded answers with citations), UC33 (tenant isolation and injection-in-document defense).\nCLICK-PATH: Tenant scope Company A. Console, RAG. Collections and documents: acme-handbook (8 documents) and acme-vendor-notes (2 documents, one deliberately poisoned). Click acme-handbook to list its documents. Tab Search tester: collection acme-handbook, query 'How long is the refund window?', Top K 4, retriever bm25, click Search.\nEXPECTED RESULT: result #1 is Refund Policy with a score (3.301 in my run), result #2 Service Level Agreement; each result shows the text chunk and the document id with chunk number.\nCOMMANDS: python demo/run_usecases.py --only UC32 UC33 (15/15 and 14/14 PASS in the real run). In chat, pass gateway.rag={collection, top_k} to get gateway.rag_sources citations (ref, title, score).\nTALK TRACK: Documents are PII-redacted by the tenant guardrail policy before they are stored. Another tenant's collection is a 404, indistinguishable from a missing one. In UC33 the poisoned document is dropped with a rag_injection flag while the clean one is still cited, and the injection text never reaches the stored log.", "Demo");
    legend(s, [
      { t: "Collections", d: "Tenant-scoped; PII redacted at ingest.", h: 1.0 },
      { t: "Search tester", d: "Rank chunks with bm25 or embeddings.", h: 1.0 },
      { t: "Citations", d: "Chunk text plus document id and score.", h: 1.0 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "rag", 5.3, 1.55, 7.5, 2.6, [[0.29,0.385]]);
    shot(s, "rag-search", 5.3, 4.25, 7.5, 2.6, [[0.62,0.40],[0.26,0.52]], 1);
  }
  // ---------- 12 Governance keys
  {
    const s = light("Demo 5 · API key lifecycle: secret shown once, hash stored",
      "WHAT TO SHOW: UC11 (create, rotate, revoke).\nCLICK-PATH: Console, API keys, Create key, give it a name, choose an application, Create key. The 'Save your API key' modal appears with the full secret and a warning. Click I have saved it. Reload the page: the secret is gone; only the prefix remains in the table. Show the Rotate and Revoke icons per row.\nEXPECTED RESULT: secret visible once; afterwards only the masked prefix (sk-gw-XXXXXX...). (On this slide the secret is masked in the screenshot; throwaway demo credentials only.)\nCOMMANDS: python demo/run_usecases.py --only UC11 (11/11 PASS in the real run).\nTALK TRACK: Keys are stored as a peppered hash, so we cannot show them again. Rotation returns a new secret and revokes the old one; revocation is immediate and audited.", "Demo");
    legend(s, [
      { t: "One-time secret", d: "Full key shown once at creation or rotation.", h: 1.1 },
      { t: "Copy and confirm", d: "Operator must acknowledge before it disappears.", h: 1.1 },
      { t: "Key table", d: "Masked prefix, tenant and app, roles, status. Rotate or revoke per row.", h: 1.4 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "keys-secret", 4.9, 1.5, 7.9, 5.3, [[0.60,0.52],[0.665,0.65],[0.74,0.305]]);
  }

  // ---------- 15b
  {
    const s = light("Demo 5c \u00b7 Secrets and BYOK: write-only, encrypted, rotatable",
      "WHAT TO SHOW: UC55 (secret references: env, file, Vault, AWS Secrets Manager), UC56 (per-tenant provider keys, BYOK, encrypted at rest).\nCLICK-PATH: Tenant scope Company A. Console, Keys and secrets. Provider keys (BYOK) tab: one openai key labelled 'deck demo (throwaway)' that I added through PUT /admin/byok/keys/openai; only the last four characters (****abcd) are kept for display. Click Rotate to write a new value; Disable to stop using it. Secret references tab (platform admin): references such as env:OPENAI_API_KEY are listed masked and Test resolve reports only ok or a stable error code.\nEXPECTED RESULT: after saving a key the secret never appears again anywhere in the console or API. The key shown is a throwaway string, not a real provider key.\nCOMMANDS: python demo/run_usecases.py --only UC55 UC56 (7/7 and 9/9 PASS in the real run).\nHONESTY: this run had no Vault or AWS Secrets Manager endpoint configured, so only env and file reference schemes were exercised; the Vault and AWS backends were not verified here.", "Demo");
    legend(s, [
      { t: "Write-only", d: "Only the last four characters are kept for display.", h: 1.2 },
      { t: "Rotate and disable", d: "Replace or switch off a key without downtime.", h: 1.2 },
      { t: "Write-only rule", d: "Keys can be replaced but never read back.", h: 1.2 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "secrets", 4.9, 1.55, 7.9, 2.0, [[0.37,0.87],[0.76,0.79],[0.96,0.48]]);
  }
  // ---------- 13 Governance policies
  {
    const s = light("Demo 5b · Tenants, RBAC and locked policies",
      "WHAT TO SHOW: UC09 (RBAC, policies, locked controls), UC10 (tenant isolation and impersonation).\nCLICK-PATH: Console, Policies. Show rows per tenant and app with decision allow or deny, max tokens, requests per minute, daily tokens. The amber 'locked' badge on the acme rows means a tenant admin cannot edit them. Then scroll to Effective policy checker: tenant acme, model fast, click Check. Optionally open Audit to show impersonate and policy edits.\nEXPECTED RESULT: the checker returns the effective decision with the minimum of numeric limits (deny wins; numeric limits take the minimum).\nCOMMANDS: python demo/run_usecases.py --only UC09 UC10 (UC09 15/15, UC10 10/10 PASS in the real run).\nTALK TRACK: Tenant comes from the credential, never the body. Platform admins can impersonate a tenant with an audited header; tenant admins can tighten but not loosen locked rules.", "Demo");
    legend(s, [
      { t: "Locked badge", d: "Platform-set rule that tenant admins cannot edit.", h: 1.2 },
      { t: "Deny and limits", d: "Deny wins; numeric limits take the minimum.", h: 1.2 },
      { t: "Effective policy checker", d: "Ask what applies to tenant, app and model.", h: 1.2 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "policies", 4.9, 1.6, 7.9, 5.1, [[0.17,0.215],[0.51,0.37],[0.27,0.785]]);
  }

  // ---------- 17b
  {
    const s = light("Demo 9 \u00b7 Data governance: retention, erasure, residency",
      "WHAT TO SHOW: UC58 (retention policies and scheduled purge), UC59 (erasure by subject and tenant offboarding export), UC60 (region-pinned routing and encrypted stored text).\nCLICK-PATH: Tenant scope Company A. Console, Data governance. Policy tab: retention in days per data class (request_logs, audit_events, batch_jobs, eval_runs, rag_docs, cache; blank means keep forever; audit has a 30-day minimum), Legal hold (freezes purge and erasure), Encrypt log text at rest, Allowed regions, Allow models with unknown region. Retention purge tab: Dry run counts what would be deleted without changing anything; Run purge is destructive and needs confirmation. Subject erasure and Export and offboard tabs. Regions tab: every model with its region and whether it is routable for the tenant.\nEXPECTED RESULT: Regions tab lists all models; most show region 'unknown' (demo models have no region metadata) and 'yes' routable because the tenant allows any region.\nCOMMANDS: python demo/run_usecases.py --only UC58 UC59 UC60. In the real run UC58 11/11 and UC59 11/11 PASS; UC60 was SKIPPED because the server ran with LOG_PROMPTS=false, so there was no stored text to encrypt. Rerun with LOG_PROMPTS=true to exercise it.\nTALK TRACK: Retention and erasure are policy, not scripts; destructive actions dry-run first and produce receipts.", "Demo");
    legend(s, [
      { t: "Retention per data class", d: "Days to keep; audit has a 30-day floor.", h: 1.2 },
      { t: "Legal hold", d: "Freezes purge and erasure.", h: 1.0 },
      { t: "Residency", d: "Allowed regions; models outside are not routed.", h: 1.2 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "gov", 4.9, 1.55, 7.9, 5.2, [[0.37,0.285],[0.03,0.675],[0.62,0.755]]);
  }
  // ---------- 17c
  {
    const s = light("Demo 10 \u00b7 Config management: versions, rollback, simulator",
      "WHAT TO SHOW: UC61 (policy versions, diff and rollback), UC62 (export and import bundles, what-if simulator), UC63 (draft, publish and staged activation).\nCLICK-PATH: Tenant scope Company A. Console, Config. Versions and rollback tab: every policy, guardrail, limit, model and route change is versioned (kind, version, action, actor, reason, when) with Diff and Roll back per row. Drafts and rollout tab: publish immediately, staged or scheduled. Simulator tab: paste a draft set and sample requests, click Simulate; it never calls a provider and never writes anything. Export and import tab: bundles with a dry run.\nEXPECTED RESULT: the history includes the baseline snapshots taken at startup plus the deck-run-breaker limit policy I created (action 'create', version v1). In the Simulator, the sample draft sets block-mode PII and a 256 max_tokens cap; Simulate reports the effect per sample request.\nCOMMANDS: python demo/run_usecases.py --only UC61 UC62 UC63 (8/8, 9/9, 9/9 PASS in the real run).\nTALK TRACK: Changing policy is a controlled release: diff it, simulate it against sample traffic, publish it staged, roll it back with a recorded reason.", "Demo");
    legend(s, [
      { t: "Version history", d: "Who changed what, when, with a reason.", h: 1.2 },
      { t: "Diff and roll back", d: "Compare versions or restore one.", h: 1.1 },
      { t: "Simulator", d: "Test a draft against sample requests; no provider calls.", h: 1.3 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "config", 5.3, 1.55, 7.5, 2.9, [[0.385,0.50],[0.85,0.50]]);
    shot(s, "config-sim", 5.3, 4.55, 7.5, 2.3, [[0.30,0.62]], 2);
  }
  // ---------- 15 Observability dashboard
  {
    const s = light("Demo 7 · Observability: dashboard and usage",
      "WHAT TO SHOW: UC16 (cost tracking and usage), UC17 (logs and tracing).\nCLICK-PATH: Console, Dashboard (tenant scope: All tenants). Point at the KPI cards then the requests-and-cost-per-day chart, then Top models. Then Usage for aggregated views by day.\nEXPECTED RESULT: 14 days of data. IMPORTANT: this history was generated by demo/load_demo_data.py (about 6,000 synthetic rows, seed 42), not real production traffic, plus the live scenarios I ran. The numbers on screen (6.6K requests, $20.18, 9.2M tokens, 5.8 percent error rate, 11.8 percent cache hit rate) describe that synthetic dataset and are shown to demonstrate the product, not as performance claims.\nCOMMANDS: python demo/run_usecases.py --only UC16 UC17 (8/8 and 9/9 PASS in the real run).", "Demo");
    legend(s, [
      { t: "KPI cards", d: "Requests, cost, tokens, errors, cache hits, p95 latency.", h: 1.2 },
      { t: "Requests and cost per day", d: "Spot incidents: the outage and the runaway job in the seed data.", h: 1.4 },
      { t: "Top models", d: "Which aliases carry the traffic.", h: 1.0 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "dashboard", 4.9, 1.5, 7.9, 5.0, [[0.32, 0.20], [0.50, 0.42], [0.88, 0.40]]);
    T(s, "Seeded demo data (synthetic), not production traffic", { x: 5.3, y: 6.5, w: 7.5, h: 0.3, fontSize: 12, color: C.sl5, italic: true, align: "center" });
  }

  // ---------- 16
  {
    const s = light("Demo 7b \u00b7 Traces, metrics, alerts and audit",
      "WHAT TO SHOW: UC17 (request ids and spans), UC46 (OTLP export), UC19 (uniform error envelope), UC67 (Prometheus metrics endpoint), UC68 (threshold alert rules evaluated by cron), plus the audit log.\nCLICK-PATH: Console, Audit. Show decisions (allow or deny), actor, tenant, action and resource. In my run the visible rows are impersonate, tenants:manage and usage:read actions (console reads by the platform admin are audited too); earlier rows include the limits:pause and limits:resume I executed. Then Billing and analytics, tab Alert rules, shows alert rules; the Prometheus /metrics button opens the metrics endpoint.\nEXPECTED RESULT: audit rows with allow decisions and resources such as pause:model:mock-echo. POST /admin/alerts/evaluate returned evaluated=3 and the seeded rule 'acme error rate above 10 percent (15 min)' was firing at 33.3 percent because of my deliberate 429 and 503 test traffic.\nCOMMANDS: python demo/run_usecases.py --only UC46 UC19 UC67 UC68 (11/11, 10/10, 9/9, 10/10 PASS in the real run; UC46 starts its own gateway subprocess and a local OTLP collector).\nTALK TRACK: Logs hold metadata only: ids, counts, hashes, never prompts. Spans export over OTLP to your tracing stack; /metrics feeds Prometheus; alert rules fire on thresholds.", "Demo");
    legend(s, [
      { t: "Audit decisions", d: "Allow and deny per action, with actor and tenant.", h: 1.2 },
      { t: "Admin actions", d: "Policy edits, impersonation, pauses are recorded.", h: 1.3 },
      { t: "Resource", d: "What was touched: tenant, key, pause or policy.", h: 1.2 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "audit", 4.9, 1.5, 7.9, 5.3, [[0.635,0.17],[0.355,0.17],[0.54,0.17]]);
  }
  // ---------- 20b
  {
    const s = light("Demo 11 \u00b7 Billing and analytics: showback, forecast, alerts",
      "WHAT TO SHOW: UC64 (usage reconciliation against provider invoices), UC65 (showback and chargeback reports, CSV export), UC66 (cost trends and forecast), UC68 (alert rules).\nCLICK-PATH: Tenant scope Company A. Console, Billing and analytics. Showback tab: Period 2026-12, Group by application, Markup percent 0; click Download CSV or JSON. Cost tags map applications to teams and use cases. Other tabs: Trends and forecast, Reconciliation (upload provider invoice lines or CSV to compare with gateway-recorded cost), Alert rules. The button Prometheus /metrics opens the metrics endpoint.\nEXPECTED RESULT: for the period, requests 1,895, tokens 1,782,653, cost $2.61 and charge $2.61 at 0 percent markup, with a per-application table. IMPORTANT: these figures come from the synthetic seed data (demo/load_demo_data.py) for tenant acme plus the live suite traffic; they illustrate the report and are not real spend. The page itself states that costs are gateway-recorded estimates, not a substitute for the provider invoice.\nCOMMANDS: python demo/run_usecases.py --only UC64 UC65 UC66 (8/8, 8/8, 7/7 PASS in the real run). Reconciliation needs a body with a lines array or csv string; I did not run a reconciliation for the screenshot.", "Demo");
    legend(s, [
      { t: "Showback", d: "Cost by application, team or use case, with markup.", h: 1.2 },
      { t: "Chargeback export", d: "CSV or JSON for finance.", h: 1.0 },
      { t: "Cost tags", d: "Map apps to teams and use cases.", h: 1.0 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "billing", 4.9, 1.4, 7.9, 5.2, [[0.68,0.245],[0.80,0.21],[0.45,0.755]]);
    T(s, "Synthetic seed data plus suite traffic, not real spend", { x: 5.3, y: 6.85, w: 7.5, h: 0.3, fontSize: 12, color: C.sl5, italic: true, align: "center" });
  }
  // ---------- 17 Evals overview
  {
    const s = light("Demo 8 · Evals: offline runs, regression gate, online scoring",
      "WHAT TO SHOW: UC47 to UC52 (Quality and Evaluation). The console Evals pages exist in this build and were captured live.\nCLICK-PATH: set Tenant scope to Company A (acme). Console, Evals, Overview. Then Datasets, Evals and runs (click Run now to start one), Online (Score recent requests).\nEXPECTED RESULT: Overview cards (3 datasets, 21 runs, latest pass rate 63.7 percent, online score 0.95 over 14 days, thumbs-up 84.0 percent over 100 feedback items, 0 regressions) and charts of pass rate per run and online score trend. These come from demo/load_eval_data.py synthetic history (it includes a planted prompt v3 regression and a cost jump) plus the live UC47-UC52 runs; they illustrate the feature, they are not model-quality claims.\nCOMMANDS: python demo/run_usecases.py --only UC47 UC48 UC49 UC50 UC51 UC52 (8/8, 4/4, 4/4, 4/4, 5/5, 6/6 PASS in the real run).\nKNOWN ISSUE I HIT: with Tenant scope = All tenants, the Evals pages show 'tenant_id is required'. Pick a tenant first.", "Demo");
    legend(s, [
      { t: "Pass rate per run", d: "Compare prompt v2 and v3 over time; regressions gate releases.", h: 1.3 },
      { t: "Online score", d: "Production requests scored from log metadata.", h: 1.1 },
      { t: "User feedback", d: "Thumbs and labels attached to request logs.", h: 1.1 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "evals", 4.9, 1.5, 7.9, 5.1, [[0.40,0.385],[0.90,0.385],[0.20,0.765]]);
    T(s, "Seeded demo data (synthetic)", { x: 5.3, y: 6.55, w: 7.5, h: 0.3, fontSize: 12, color: C.sl5, italic: true, align: "center" });
  }

  // ---------- 18 Evals runs & online
  {
    const s = light("Demo 8b · Run an eval, then score live traffic",
      "WHAT TO SHOW: UC47 (dataset eval run against a model alias), UC48 (comparison and regression gate), UC49 (LLM-as-judge through the gateway), UC50 (safety evals), UC51 (online scoring), UC52 (feedback).\nCLICK-PATH: Evals, Evals and runs: three evals (demo-prompt-versions compares prompt v2 vs v3; pii-safety-check; support-qa-regression) with scorers such as contains, llm_judge, latency_ms. Click Run now on one. Runs table shows pass rate per target. Then Evals, Online: click Score recent requests; show by-model table and top failing categories.\nEXPECTED RESULT: run completes with progress 40/40 and a pass rate per target; Online shows requests scored, mean quality score, error rate and slow/fallback rate.\nTALK TRACK: Eval runs go through the real gateway pipeline with your identity, so policies, budgets and logs apply. Online scoring uses request-log metadata only (no prompts) unless sampled text capture is switched on, which is off by default.", "Demo");
    shot(s, "evals-runs", 0.6, 1.5, 6.1, 4.9, [[0.50,0.37],[0.66,0.81]]);
    shot(s, "evals-online", 6.95, 1.5, 5.8, 4.9, [[0.39,0.36],[0.20,0.90]]);
    T(s, "1 eval definitions with scorers    2 run history, pass rate per target", { x: 0.6, y: 6.5, w: 6.1, h: 0.3, fontSize: 12, color: C.sl5, align: "center" });
    T(s, "1 online score cards    2 by-model quality, top failing categories", { x: 6.95, y: 6.5, w: 5.8, h: 0.3, fontSize: 12, color: C.sl5, align: "center" });
  }

  // ---------- 22b
  {
    const s = light("Demo 12 \u00b7 Operations and HA: readiness, failover, backup",
      "WHAT TO SHOW: UC69 (replica failover drill), UC70 (backup, restore and verification), plus /health and /ready.\nCLICK-PATH: Tenant scope Company A (platform admin required). Console, Operations and HA. Ready checks tab: Overall ok, Storage sqlite, KV memory, Draining No; checks for config, db, kv and migrations each with latency; Providers chips (openai: no key ... mock: configured). Click Re-run checks. Backups tab: create a backup and verify it. HA status tab: failover state.\nEXPECTED RESULT: all four checks ok in single-digit milliseconds. I also called POST /admin/ha/backup (201, a zip of about 1.2 MB, 12,334 rows) and POST /admin/ha/verify (ok=true, integrity_ok=true, no problems).\nCOMMANDS: python demo/run_usecases.py --only UC69 UC70 (12/12 each PASS in the real run; the UC69 failover drill took about 23 seconds).\nHONESTY: this is a local SQLite plus in-memory KV deployment. The drills prove the mechanisms; they are not evidence of production multi-region availability, and nothing is deployed yet.", "Demo");
    legend(s, [
      { t: "Ready checks", d: "Config, database, KV and migrations with latency.", h: 1.3 },
      { t: "Providers", d: "Which providers have credentials configured.", h: 1.2 },
      { t: "Backups", d: "Create and verify with integrity checks.", h: 1.2 },
    ], 0.6, 1.7, 4.0, 0.25, 18);
    shot(s, "ops", 4.9, 1.5, 7.9, 5.3, [[0.14,0.32],[0.40,0.50],[0.90,0.86]]);
  }
  // ---------- 19 Deployment
  {
    const s = light("Deployment: two Vercel projects or Docker, nothing deployed yet",
      "TALK TRACK: Be honest here: nothing is deployed. Everything in this demo runs on my laptop. The design supports two targets. On Vercel there are two projects: llm-gateway-api (the Python FastAPI function, stateless) and llm-gateway-console (the Next.js app with a server-side proxy so the gateway URL and JWT never reach the browser), backed by Neon Postgres and Upstash Redis. Alternatively a Docker or Kubernetes deployment with Postgres and Redis, using the compose file in the repo. See docs/deployment-vercel.md.\nWHAT IS NOT DONE: no production hosting, no real-provider traffic tested at scale, no load test. The 'Mock fallback active' banner in the console reminds us the demo answers come from a mock provider.", "Platform");
    const col = (x, title, items, tag) => {
      card(s, x, 1.55, 5.9, 3.9);
      T(s, title, { x: x + 0.3, y: 1.75, w: 5.3, h: 0.5, fontSize: 22, bold: true, color: C.blueD });
      T(s, items.map((t, j) => ({ text: t, options: { bullet: true, breakLine: j < items.length - 1 } })), { x: x + 0.3, y: 2.4, w: 5.3, h: 2.8, fontSize: 16, color: C.sl7, valign: "top", paraSpaceAfter: 8 });
    };
    col(0.6, "Option A · Vercel (two projects)", ["llm-gateway-api: FastAPI function, stateless", "llm-gateway-console: Next.js with BFF proxy", "Neon Postgres for SQL, Upstash for KV", "Configured in docs/deployment-vercel.md"]);
    col(6.85, "Option B · Docker / Kubernetes", ["Container image for gateway and console", "docker-compose.yml with Postgres and Redis profile", "Same code, no background workers", "Manifests are stubs"]);
    card(s, 0.6, 5.7, 12.15, 0.95, { fill: { color: C.amberL }, line: { color: C.amber, width: 1.5 } });
    T(s, "Honest status: nothing is deployed yet. Every screenshot in this deck is from a local run with a mock upstream provider.", { x: 0.9, y: 5.7, w: 11.6, h: 0.95, fontSize: 18, bold: true, valign: "middle" });
  }

  // ---------- 20 Security
  {
    const s = light("Security posture: designed in, verified by tests",
      "TALK TRACK: Five design properties. Tenant identity comes from the credential record or token claim, never from the request body. API keys are stored hash-only with a server-side pepper; the secret is shown once. PII is redacted before the cache, the log and the provider, so there is no unredacted copy anywhere downstream. The tool gateway has an SSRF guard for outbound tool calls, argument schema validation and approval for write tools. And all of this is covered by tests: a full pytest run of the gateway in this repo, started with a clean environment, gave 1,059 passed, 0 failed in about 161 seconds, including a security suite (tests/security: auth, authz, hardening). NOTE: when I first ran pytest in a shell that had my demo environment variables exported (ENVIRONMENT=local, DATABASE_URL, SEED_DEMO_DATA and so on) 8 settings and hardening tests failed (for example test_dev_fallback_only_in_dev_envs, test_prod_settings_refuse_missing_secrets); they assume a clean environment. Run tests with env -i or unset those variables.", "Platform");
    const rows = [
      ["Tenant from credential", "Key record or token claim decides the tenant; the body is never trusted."],
      ["Hash-only API keys", "Peppered hash stored; secret shown once; rotate and revoke audited."],
      ["PII before cache, log, provider", "Redaction runs first, so nothing downstream holds raw data."],
      ["Tool gateway guard", "SSRF guard, schema validation, single-use approval tokens for writes."],
      ["Tested", "1,059 gateway tests pass, incl. a security suite (auth, authz, hardening)."],
    ];
    rows.forEach((r, i) => {
      const y = 1.55 + i * 1.02;
      card(s, 0.6, y, 12.15, 0.9);
      s.addShape(pres.shapes.OVAL, { x: 0.85, y: y + 0.17, w: 0.55, h: 0.55, fill: { color: C.green }, line: { color: C.green, width: 0 } });
      T(s, "\u2713", { x: 0.85, y: y + 0.17, w: 0.55, h: 0.55, align: "center", valign: "middle", fontSize: 22, bold: true, color: C.white });
      T(s, r[0], { x: 1.7, y, w: 4.1, h: 0.9, fontSize: 19, bold: true, valign: "middle" });
      T(s, r[1], { x: 5.9, y, w: 6.65, h: 0.9, fontSize: 15, color: C.sl7, valign: "middle" });
    });
  }

  // ---------- 21 Results
  {
    const s = light("Results: what we can source today",
      "TALK TRACK: Only numbers I can reproduce. 1,059 automated gateway tests pass in a full run started from a clean environment (about 161 seconds). The use-case suite, run against a fresh local gateway with a mock upstream: all 70 scenarios executed; 68 passed in the full run, UC13 (SSE streaming with PII hold buffer) failed one check in the full run (the stored log should contain no raw card after redact-and-restore) but passed 9 of 9 when rerun alone, so it looks flaky and needs a follow-up; UC60 was skipped because it needs LOG_PROMPTS=true. The checks total 669 across the 69 scenarios that ran to a verdict. The API surface is 179 operations across 137 paths and the committed docs/openapi.json matches the live app. PERFORMANCE: bench/results contains only quick, preliminary files (E1 to E12 quick), no completed full run, so I am deliberately not quoting any latency or throughput numbers. Benchmarks: see white paper (in preparation).\nHOW TO REPRODUCE: pytest from apps/gateway (clean environment); python demo/run_usecases.py --json out.json against a fresh gateway (see demo/README.md).", "Wrap-up");
    const stats = [
      ["1,059", "gateway tests passed", "pytest, full run, clean environment, 161 s"],
      ["69 / 70", "use-case scenarios pass", "669 checks; UC13 flaked once, passed on rerun; UC60 skipped"],
      ["179", "API operations", "137 paths; docs/openapi.json matches the live app"],
      ["70", "use cases in 10 types", "docs/use-case-taxonomy.md, all marked built"],
    ];
    stats.forEach((st, i) => {
      const x = 0.6 + i * 3.07;
      card(s, x, 1.65, 2.87, 3.4);
      T(s, st[0], { x: x + 0.15, y: 1.9, w: 2.57, h: 1.1, fontSize: 44, bold: true, color: C.blueD, align: "center", valign: "middle" });
      T(s, st[1], { x: x + 0.2, y: 3.05, w: 2.47, h: 0.7, fontSize: 17, bold: true, align: "center", valign: "top" });
      T(s, st[2], { x: x + 0.2, y: 3.8, w: 2.47, h: 1.1, fontSize: 13, color: C.sl7, align: "center", valign: "top" });
    });
    card(s, 0.6, 5.35, 12.15, 1.3, { fill: { color: C.amberL }, line: { color: C.amber, width: 1.5 } });
    T(s, [{ text: "Performance benchmarks: see white paper (in preparation).", options: { bold: true, breakLine: true, fontSize: 19 } }, { text: "No completed benchmark run exists yet, so no latency or throughput numbers are quoted here.", options: { fontSize: 15, color: C.sl7 } }], { x: 0.9, y: 5.35, w: 11.6, h: 1.3, valign: "middle" });
  }

  // ---------- 22 Roadmap
  {
    const s = light("What is still open",
      "TALK TRACK: The feature list is now complete in the repo: secrets management, response validation, data governance and retention, configuration versioning, billing and analytics, and HA and DR are all built and covered by passing scenarios. What is open is the evidence around them. Everything ran against a mock upstream, so real-provider testing, including Bedrock and Azure with real credentials, is still to do. An independent security review (an Opus-driven one) is pending. Benchmarks exist only as quick preliminary runs, hence no numbers in this deck. Nothing is deployed. Vault and AWS Secrets Manager reference backends were not exercised here, UC60 needs LOG_PROMPTS=true to run, and there are two quality follow-ups I found while preparing the deck: UC13 flaked once in the full run, and the loop guard did not trip on a key that had a custom limit policy. No claims of certification or compliance are made anywhere in this deck.", "Wrap-up");
    const items = [
      ["Real-provider testing", "Everything ran on a mock upstream; Bedrock and Azure had no credentials"],
      ["Independent security review", "Opus-driven review is still pending"],
      ["Benchmarks and white paper", "Only quick preliminary runs exist; no numbers quoted"],
      ["Deployment", "Nothing is hosted yet; Vercel and Docker paths are documented"],
      ["Live secret backends", "Vault and AWS Secrets Manager not verified in this run"],
      ["Residency and encryption path", "UC60 skipped: needs LOG_PROMPTS=true"],
      ["Test hygiene", "UC13 flaked once; 8 settings tests fail if env vars are exported"],
      ["Loop-guard follow-up", "Identical prompts did not trip on a policy-scoped key"],
    ];
    items.forEach((it, i) => {
      const col = i % 2, row = Math.floor(i / 2);
      const x = 0.6 + col * 6.15, y = 1.55 + row * 1.3, w = 6.0;
      card(s, x, y, w, 1.15);
      badge(s, "OPEN", x + 0.2, y + 0.4, 0.8, C.amber);
      T(s, it[0], { x: x + 1.2, y: y + 0.12, w: w - 1.4, h: 0.5, fontSize: 19, bold: true, valign: "middle" });
      T(s, it[1], { x: x + 1.2, y: y + 0.62, w: w - 1.4, h: 0.45, fontSize: 14, color: C.sl7, valign: "top" });
    });
  }

  // ---------- 23 Live demo script
  {
    const s = light("Live demo script: 10 minutes, mapped to use cases",
      "RUN ORDER (10 minutes): 0:00 Drop-in (UC01, UC20): SDK base_url swap. 1:00 PII (UC03, UC04): Playground with an email and card. 2:30 Fallback and trace (UC06, UC17): demo-fallback route, Logs detail. 4:00 Limits (UC08, UC41, UC44): 429s, the run breaker and the kill switch in the Limits and safety page (do not click Pause all traffic live). 5:30 Keys and BYOK (UC11, UC56): create a key, one-time secret, Keys and secrets page. 6:30 Tools, approvals, RAG (UC30, UC32): Tools and MCP approvals queue, RAG search tester. 7:45 Governance and change (UC58, UC61): Data governance dry run, Config roll back. 8:45 Billing and evals (UC65, UC47): showback CSV, Evals overview. 9:30 Backup and verify (UC70). 10:00 Q&A. UC69 (failover drill) takes about 23 seconds, so show its result rather than run it live.\nPRE-FLIGHT: start gateway and console, run demo/load_demo_data.py and demo/load_eval_data.py, set tenant scope to Company A before Evals. Scenarios use their own sandbox tenants and are re-runnable. Wait a minute between runs that share the demo key (60 requests per minute).\nONE-LINER FOR EACH: python demo/run_usecases.py --only UCnn. Full suite: python demo/run_usecases.py. List: --list.", "Wrap-up");
    const rows = [
      ["0:00", "Drop-in SDK swap", "UC01 UC20", "--only UC01 UC20"],
      ["1:00", "PII in the Playground", "UC03 UC04", "--only UC03 UC04"],
      ["2:30", "Fallback and trace", "UC06 UC17", "--only UC06 UC17"],
      ["4:00", "429s, run breaker, kill switch", "UC08 UC41 UC44", "--only UC08 UC41 UC44"],
      ["5:30", "Keys and BYOK secrets", "UC11 UC56", "--only UC11 UC56"],
      ["6:30", "Tools, approvals, RAG", "UC30 UC32", "--only UC30 UC32"],
      ["7:45", "Retention and config rollback", "UC58 UC61", "--only UC58 UC61"],
      ["8:45", "Showback and evals", "UC65 UC47", "--only UC65 UC47"],
      ["9:30", "Backup and verify", "UC70", "--only UC70"],
    ];
    const hdr = (t, o) => ({ text: t, options: Object.assign({ bold: true, color: C.white, fill: { color: C.dk }, fontSize: 14 }, o || {}) });
    const body = rows.map((r, i) => r.map((c, j) => ({ text: j === 3 ? "python demo/run_usecases.py " + c : c, options: { fontSize: j === 3 ? 12 : 15, fontFace: j === 3 ? "Courier New" : "Calibri", bold: j === 0, color: C.dk, fill: { color: i % 2 ? C.sl1 : C.white }, valign: "middle" } })));
    s.addTable([[hdr("Time"), hdr("Step"), hdr("Use cases"), hdr("Command")]].concat(body), { x: 0.6, y: 1.55, w: 12.15, colW: [0.9, 3.3, 2.2, 5.75], rowH: 0.5, border: { type: "solid", color: C.sl2, pt: 1 }, margin: 0.05 });
    T(s, "10:00  Q&A", { x: 0.6, y: 6.45, w: 6, h: 0.4, fontSize: 18, bold: true, color: C.blueD });
  }

  // ---------- 24 Q&A
  {
    const s = dark("TALK TRACK: Thank you. Questions? Likely ones: Can it front our existing OpenAI contracts (yes, via the OpenAI-compatible adapter). How do we add a provider (an adapter over raw httpx). What data is stored (metadata, ids, hashes and counts, not prompts). When will it be production ready (see the roadmap: secrets manager, retention, real-provider testing and the security review come first). Where are the benchmarks (white paper in preparation).\nREFERENCES: README.md, docs/architecture.md, docs/use-case-taxonomy.md, demo/README.md, docs/deck/README.md.", "Wrap-up");
    const svg = fs.readFileSync(path.join(HERE, "..", "..", "apps", "console", "src", "app", "icon.svg"));
    const png = await sharp(svg, { density: 300 }).resize(256, 256).png().toBuffer();
    s.addImage({ data: "image/png;base64," + png.toString("base64"), x: 0.9, y: 2.4, w: 1.4, h: 1.4, altText: "LLM Gateway logo" });
    T(s, "Questions?", { x: 2.8, y: 2.3, w: 9, h: 1.2, fontSize: 60, bold: true, color: C.white, valign: "middle" });
    T(s, "Run any scenario yourself:  python demo/run_usecases.py --only UCnn", { x: 2.8, y: 3.7, w: 9.5, h: 0.5, fontSize: 20, color: "93C5FD", fontFace: "Courier New" });
    T(s, "Docs: README.md · docs/architecture.md · docs/use-case-taxonomy.md · demo/README.md", { x: 2.8, y: 4.4, w: 9.5, h: 0.5, fontSize: 16, color: "94A3B8" });
  }

  // ---------- Appendix: use-case deep dive (generated from uc_data.json by uc/gen.py)
  {
    const UD = JSON.parse(fs.readFileSync(path.join(HERE, "uc_data.json"), "utf8"));
    const SECT = "Use-case deep dive";
    const first = slides.length + 1;
    const CHAINS = {
      req: ["Client", "Auth + RBAC", "Limits", "Validate", "Guard + PII", "Route + cache", "Provider", "Output checks", "Log + cost"],
      adm: ["Admin client", "AuthZ (RBAC)", "Admin API", "Policy / config store", "Audit log", "Console"],
      tool: ["Agent / MCP client", "Auth + RBAC", "Tool registry", "Argument check", "Approval", "Execute", "Redact + audit"],
      rag: ["Chat + gateway.rag", "Auth + tenant", "Retrieve top_k", "Injection scan", "Prompt + citations", "Provider"],
    };
    const short = (t) => ({ "Core LLM Access": "Core LLM Access", "Cost & Capacity Control": "Cost & Capacity", "Agents & Tools": "Agents & Tools", "Data Protection & Safety": "Protection & Safety", "Reliability & Resilience": "Reliability", "Quality & Evaluation": "Quality & Evals", "Access & Governance": "Access & Governance", "Observability & Operations": "Observability & Ops", "Data Governance": "Data Governance", "Configuration & Change Management": "Config & Change" }[t] || t);
    // index slides
    const groups = [[0, 1], [2, 3, 4, 5], [6, 7, 8, 9]];
    const typeUcs = (t) => UD.ucs.filter((u) => u.type === t);
    const idxSlides = groups.length;
    const total = 31 + idxSlides + UD.order.length + UD.ucs.length;
    groups.forEach((g, gi) => {
      const s = light(`Use-case index (${gi + 1} of ${idxSlides}): every use case, by type`,
        "TALK TRACK: This is the map of the deep dive. Each of the 70 use cases has one slide after the divider for its type, titled UCnn, Type, Subtype, Name. Every slide has the same layout: what it does, the pipeline stages involved, a real captured request and response, the knobs and console page, and one honest limit. Pick any use case from this index; the order inside a type follows docs/use-case-taxonomy.md.", SECT);
      const cols = g.length <= 2 ? 2 : 2;
      // distribute types over two columns balancing line count
      const items = g.map((ti) => ({ t: UD.order[ti], u: typeUcs(UD.order[ti]) }));
      const colsArr = [[], []]; const lens = [0, 0];
      items.forEach((it) => { const c = lens[0] <= lens[1] ? 0 : 1; colsArr[c].push(it); lens[c] += it.u.length + 1.4; });
      colsArr.forEach((col, ci) => {
        const runs = [];
        col.forEach((it) => {
          runs.push({ text: `${it.t} (${it.u.length})`, options: { bold: true, color: C.blueD, fontSize: 18, breakLine: true } });
          it.u.forEach((u) => { runs.push({ text: u.id + "  ", options: { bold: true, color: C.dk, fontSize: 15 } }); runs.push({ text: u.name, options: { color: C.sl7, fontSize: 15, breakLine: true } }); });
          runs.push({ text: " ", options: { fontSize: 6, breakLine: true } });
        });
        T(s, runs, { x: 0.6 + ci * 6.2, y: 1.4, w: 6.0, h: 5.5, valign: "top", paraSpaceAfter: 1 });
      });
    });
    // dividers + UC slides
    UD.order.forEach((tname, ti) => {
      const ucs = typeUcs(tname);
      const subs = []; ucs.forEach((u) => { let e = subs.find((x) => x.s === u.sub); if (!e) { e = { s: u.sub, ids: [] }; subs.push(e); } e.ids.push(u.id); });
      const s = dark(`TALK TRACK: This section covers ${tname}: ${UD.prob[tname]} It has ${ucs.length} use cases, from ${ucs[0].id} to ${ucs[ucs.length - 1].id} in taxonomy order. The next ${ucs.length} slides each explain one of them with a real captured example.`, SECT);
      T(s, `${ti + 1} of ${UD.order.length}`, { x: 0.8, y: 0.7, w: 4, h: 0.4, fontSize: 16, color: "93C5FD", bold: true });
      T(s, tname, { x: 0.8, y: 1.2, w: 5.6, h: 2.4, fontSize: 44, bold: true, color: C.white, valign: "top" });
      T(s, UD.prob[tname], { x: 0.8, y: 3.7, w: 5.4, h: 1.8, fontSize: 18, color: "CBD5E1", valign: "top" });
      T(s, `${ucs.length} use cases`, { x: 0.8, y: 5.8, w: 5, h: 0.5, fontSize: 20, bold: true, color: C.amber });
      s.addShape(pres.shapes.RECTANGLE, { x: 6.6, y: 0.9, w: 0.03, h: 5.8, fill: { color: "334155" }, line: { color: "334155", width: 0 } });
      const runs = [];
      subs.forEach((e) => { runs.push({ text: e.s, options: { bold: true, color: "93C5FD", fontSize: 18, breakLine: true } }); ucs.filter((u) => u.sub === e.s).forEach((u) => { runs.push({ text: u.id + "  ", options: { bold: true, color: C.white, fontSize: 14 } }); runs.push({ text: u.name, options: { color: "CBD5E1", fontSize: 14, breakLine: true } }); }); });
      T(s, runs, { x: 6.9, y: 0.8, w: 5.9, h: 6.0, valign: "top", paraSpaceAfter: 2 });

      ucs.forEach((u) => {
        const title = `${u.id} · ${u.type} › ${u.sub} › ${u.name}`;
        const sl = pres.addSlide({ masterName: "LIGHTUC", sectionTitle: sec(SECT) });
        sl.addText(title, { placeholder: "title", align: "left" });
        sl.addNotes(`TALK TRACK: ${u.notes}`);
        slides.push(sl);
        const lab = (t, x, y, w) => T(sl, t, { x, y, w, h: 0.26, fontSize: 12, bold: true, color: C.blueD, charSpacing: 1 });
        lab("WHAT IT DOES", 0.6, 1.22, 6);
        T(sl, u.what, { x: 0.6, y: 1.48, w: 12.1, h: 0.62, fontSize: 15, color: C.dk, valign: "top" });
        // flow diagram
        const stages = CHAINS[u.chain]; const n = stages.length;
        lab("PIPELINE STAGES INVOLVED (highlighted)", 0.6, 2.2, 8);
        const gap = 0.16, cw = (12.1 - gap * (n - 1)) / n, cy = 2.5, ch = 0.52;
        stages.forEach((st, i) => {
          const on = u.hl.includes(i); const cx = 0.6 + i * (cw + gap);
          sl.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: cx, y: cy, w: cw, h: ch, rectRadius: 0.08, fill: { color: on ? C.blue : C.sl1 }, line: { color: on ? C.blueD : C.sl3, width: on ? 1.5 : 1 } });
          T(sl, st, { x: cx + 0.03, y: cy, w: cw - 0.06, h: ch, fontSize: 12, bold: on, color: on ? C.white : C.sl5, align: "center", valign: "middle" });
          if (i < n - 1) sl.addShape(pres.shapes.LINE, { x: cx + cw + 0.01, y: cy + ch / 2, w: gap - 0.02, h: 0, line: { color: C.sl5, width: 1.25, endArrowType: "triangle" } });
        });
        // try it
        let lbl = u.kind === "captured" ? `TRY IT · ${u.label} (captured, abridged)` : `TRY IT · ${u.label}`;
        if (lbl.length > 62) lbl = `TRY IT · ${u.label} (abridged)`;
        lab(lbl, 0.6, 3.2, 6.4);
        const cb = (lines, y, h, hdrc) => {
          sl.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: 0.6, y, w: 6.3, h, rectRadius: 0.06, fill: { color: C.dk }, line: { color: C.dk, width: 0 } });
          T(sl, lines.map((l, i) => ({ text: l, options: { breakLine: i < lines.length - 1, color: i === 0 && hdrc ? "93C5FD" : "E2E8F0" } })), { x: 0.75, y: y + 0.1, w: 6.0, h: h - 0.2, fontFace: "Courier New", fontSize: 12, valign: "top", paraSpaceAfter: 0 });
        };
        const rq = u.req.slice(0, 5), rs = u.res.slice(0, 8);
        const rqh = 0.2 * rq.length + 0.25, rsh = 0.2 * rs.length + 0.25;
        cb(rq, 3.48, rqh, u.kind === "captured");
        cb(rs, 3.48 + rqh + 0.12, rsh, u.kind === "captured");
        // right column
        lab("KNOBS", 7.2, 3.2, 3);
        T(sl, u.knobs.map((k, i) => ({ text: k, options: { bullet: { indent: 14 }, breakLine: i < u.knobs.length - 1 } })), { x: 7.2, y: 3.48, w: 5.55, h: 1.5, fontSize: 13, color: C.dk, valign: "top", paraSpaceAfter: 4 });
        lab("SEE IT IN THE CONSOLE", 7.2, 5.0, 5);
        T(sl, u.console, { x: 7.2, y: 5.26, w: 5.55, h: 0.4, fontSize: 13, color: C.dk, valign: "top" });
        sl.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: 7.2, y: 5.75, w: 5.55, h: 1.1, rectRadius: 0.08, fill: { color: C.amberL }, line: { color: C.amber, width: 1 } });
        T(sl, [{ text: "GOTCHA / LIMIT  ", options: { bold: true, fontSize: 12, color: "92400E", breakLine: true } }, { text: u.gotcha, options: { fontSize: 13, color: C.dk } }], { x: 7.35, y: 5.82, w: 5.25, h: 0.96, valign: "top" });
      });
    });
    T(slides[5], `Deep dive: one slide per use case, slides ${first}-${slides.length}`, { x: 7.0, y: 0.55, w: 5.7, h: 0.35, align: "right", fontSize: 14, bold: true, color: C.blueD });
    T(slides[30], `Appendix: all 70 use cases explained, slides ${first}-${slides.length} (index on slides ${first}-${first + idxSlides - 1})`, { x: 2.8, y: 5.0, w: 9.5, h: 0.5, fontSize: 16, color: "93C5FD" });
    console.log("deep dive slides", first, "to", slides.length);
  }

  await pres.writeFile({ fileName: OUTFILE });
  if (SKILL) {
    const { applyTheme } = require(path.join(SKILL, "scripts", "apply_theme.js"));
    await applyTheme(OUTFILE, THEME);
  }
  console.log("wrote", OUTFILE, slides.length, "slides");
}
main().catch((e) => { console.error(e); process.exit(1); });
