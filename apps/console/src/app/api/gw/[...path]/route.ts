import { NextRequest } from "next/server";
import { ALLOWED_PREFIXES, COOKIE_NAME, DEMO_MODE, GATEWAY_URL, isAllowedPath } from "@/lib/server-config";
import { mockHandle } from "@/lib/mock-api";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 60;

const FORWARD_REQ_HEADERS = ["content-type", "accept", "x-gateway-tenant", "x-request-id", "idempotency-key"];
const DROP_RES_HEADERS = new Set(["content-encoding", "content-length", "transfer-encoding", "connection", "set-cookie", "keep-alive"]);

function deny(status: number, code: string, message: string) {
  return Response.json({ error: { message, type: "invalid_request_error", code, param: null, request_id: null } }, { status });
}

async function handle(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }): Promise<Response> {
  const { path: segs } = await ctx.params;
  const path = "/" + segs.map((s) => decodeURIComponent(s)).join("/");
  if (!isAllowedPath(path)) return deny(403, "path_not_allowed", `Path not allow-listed (${ALLOWED_PREFIXES.join(", ")})`);

  const token = req.cookies.get(COOKIE_NAME)?.value;
  if (!token && path !== "/health" && path !== "/ready") return deny(401, "missing_credentials", "Not signed in");

  const hasBody = !["GET", "HEAD"].includes(req.method);
  if (DEMO_MODE) {
    let body: unknown = undefined;
    if (hasBody) { try { body = await req.json(); } catch { body = undefined; } }
    return mockHandle({ method: req.method, path, query: req.nextUrl.searchParams, body, headers: req.headers });
  }

  const headers = new Headers();
  for (const h of FORWARD_REQ_HEADERS) { const v = req.headers.get(h); if (v) headers.set(h, v); }
  if (token) headers.set("authorization", `Bearer ${token}`);
  const init: RequestInit & { duplex?: "half" } = { method: req.method, headers, redirect: "manual", signal: req.signal };
  if (hasBody) { init.body = req.body; init.duplex = "half"; }

  let upstream: Response;
  try {
    upstream = await fetch(`${GATEWAY_URL}${path}${req.nextUrl.search}`, init);
  } catch {
    return deny(502, "gateway_unreachable", "Could not reach the gateway");
  }
  const out = new Headers();
  upstream.headers.forEach((v, k) => { if (!DROP_RES_HEADERS.has(k.toLowerCase())) out.set(k, v); });
  out.set("cache-control", "no-store");
  if ((upstream.headers.get("content-type") ?? "").includes("text/event-stream")) out.set("x-accel-buffering", "no");
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export { handle as GET, handle as POST, handle as PUT, handle as PATCH, handle as DELETE };
