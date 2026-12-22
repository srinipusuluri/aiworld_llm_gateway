// Server-only configuration. Never import from client components.
export const GATEWAY_URL = (process.env.GATEWAY_URL ?? "").replace(/\/+$/, "");
export const DEMO_MODE = GATEWAY_URL === "";
export const COOKIE_NAME = process.env.SESSION_COOKIE_NAME || "gw_session";
export const SESSION_MAX_AGE_S = Number(process.env.SESSION_MAX_AGE_S) || 3600;
export const DEMO_TOKEN = "demo-session";
export const ALLOWED_PREFIXES = ["/admin", "/auth/me", "/v1", "/ready", "/health", "/metrics"];

export function isAllowedPath(path: string): boolean {
  if (!path.startsWith("/") || path.includes("..") || path.includes("//") || path.includes("\\")) return false;
  return ALLOWED_PREFIXES.some((p) => path === p || path.startsWith(p + "/"));
}
