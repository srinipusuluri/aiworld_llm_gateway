import { NextRequest, NextResponse } from "next/server";

const COOKIE = process.env.SESSION_COOKIE_NAME || "gw_session";
const PUBLIC = ["/login", "/api/session"];

export function middleware(req: NextRequest) {
  const { pathname } = req.nextUrl;
  const authed = Boolean(req.cookies.get(COOKIE)?.value);
  if (PUBLIC.some((p) => pathname === p || pathname.startsWith(p + "/"))) {
    if (pathname === "/login" && authed) return NextResponse.redirect(new URL("/dashboard", req.url));
    return NextResponse.next();
  }
  if (authed) return NextResponse.next();
  if (pathname.startsWith("/api/")) {
    return NextResponse.json({ error: { message: "Not signed in", code: "missing_credentials" } }, { status: 401 });
  }
  const url = new URL("/login", req.url);
  if (pathname !== "/") url.searchParams.set("next", pathname);
  return NextResponse.redirect(url);
}

export const config = { matcher: ["/((?!_next/static|_next/image|favicon.ico|icon.svg|apple-icon.png|docs/[^/]+\\.html$).*)"] };
