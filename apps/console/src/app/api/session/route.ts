import { NextRequest } from "next/server";
import { z } from "zod";
import { COOKIE_NAME, DEMO_MODE, DEMO_TOKEN, GATEWAY_URL, SESSION_MAX_AGE_S } from "@/lib/server-config";
import type { TokenResponse } from "@/lib/types";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const Body = z.object({ username: z.string().min(1).max(200), password: z.string().min(1).max(500) });

function cookieOpts(maxAge: number, https = true) {
  // Secure in production; skipped only for plain-http local runs (e.g. `next start` on localhost).
  return { httpOnly: true, sameSite: "lax" as const, secure: process.env.NODE_ENV === "production" && https, path: "/", maxAge };
}

export async function GET(req: NextRequest) {
  return Response.json({ authenticated: Boolean(req.cookies.get(COOKIE_NAME)?.value), demo: DEMO_MODE });
}

export async function POST(req: NextRequest) {
  const parsed = Body.safeParse(await req.json().catch(() => null));
  if (!parsed.success) return Response.json({ error: { message: "Username and password are required", code: "invalid_request" } }, { status: 400 });
  const { username, password } = parsed.data;

  let token = DEMO_TOKEN, maxAge = SESSION_MAX_AGE_S, identity: unknown = { subject: username, roles: ["platform_admin"] };
  if (!DEMO_MODE) {
    let res: Response;
    try {
      res = await fetch(`${GATEWAY_URL}/auth/token`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ username, password }) });
    } catch {
      return Response.json({ error: { message: "Gateway unreachable", code: "gateway_unreachable" } }, { status: 502 });
    }
    if (!res.ok) {
      const status = res.status === 401 || res.status === 403 ? 401 : 502;
      return Response.json({ error: { message: status === 401 ? "Invalid username or password" : "Gateway error", code: status === 401 ? "invalid_credentials" : "gateway_error" } }, { status });
    }
    const data = (await res.json()) as TokenResponse;
    token = data.access_token;
    maxAge = Math.min(data.expires_in || SESSION_MAX_AGE_S, SESSION_MAX_AGE_S);
    identity = data.identity; // identity is not secret; the token never leaves the server
  }
  const out = Response.json({ ok: true, demo: DEMO_MODE, identity });
  const https = (req.headers.get("x-forwarded-proto") ?? req.nextUrl.protocol.replace(":", "")) === "https";
  out.headers.append("set-cookie", serialize(COOKIE_NAME, token, cookieOpts(maxAge, https)));
  return out;
}

export async function DELETE() {
  const out = Response.json({ ok: true });
  out.headers.append("set-cookie", serialize(COOKIE_NAME, "", cookieOpts(0)));
  return out;
}

function serialize(name: string, value: string, o: ReturnType<typeof cookieOpts>): string {
  return [`${name}=${encodeURIComponent(value)}`, `Path=${o.path}`, `Max-Age=${o.maxAge}`, "HttpOnly", "SameSite=Lax", o.secure ? "Secure" : ""].filter(Boolean).join("; ");
}
