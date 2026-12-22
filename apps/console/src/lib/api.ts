"use client";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import type { Identity, Page, ReadyStatus } from "./types";
import type { SessionInfo } from "./types";

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public requestId: string | null = null) {
    super(message);
  }
}

// ---- tenant scope (platform_admin acts on a tenant via X-Gateway-Tenant) ----
const SCOPE_KEY = "gw.scope";
const listeners = new Set<() => void>();
let scope: string | null = null;
if (typeof window !== "undefined") scope = window.localStorage.getItem(SCOPE_KEY) || null;
export function setScope(t: string | null) {
  scope = t;
  if (t) window.localStorage.setItem(SCOPE_KEY, t); else window.localStorage.removeItem(SCOPE_KEY);
  listeners.forEach((l) => l());
}
export function useScope(): string | null {
  return useSyncExternalStore((cb) => { listeners.add(cb); return () => { listeners.delete(cb); }; }, () => scope, () => null);
}

export interface ApiOptions {
  method?: string;
  body?: unknown;
  query?: Record<string, string | number | boolean | null | undefined>;
  tenant?: string | null; // explicit override; undefined = use global scope
  signal?: AbortSignal;
}

export function buildUrl(path: string, query?: ApiOptions["query"]): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(query ?? {})) if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
  const s = qs.toString();
  return `/api/gw${path}${s ? `?${s}` : ""}`;
}

export function buildHeaders(o: ApiOptions): Headers {
  const h = new Headers();
  if (o.body !== undefined) h.set("content-type", "application/json");
  const t = o.tenant === undefined ? scope : o.tenant;
  if (t) h.set("x-gateway-tenant", t);
  return h;
}

export async function parseError(res: Response): Promise<ApiError> {
  let code = "http_error", message = `Request failed (${res.status})`, rid: string | null = res.headers.get("x-request-id");
  try {
    const j = await res.json();
    if (j?.error) { code = j.error.code ?? code; message = j.error.message ?? message; rid = j.error.request_id ?? rid; }
    else if (j?.detail) message = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
  } catch { /* non-json */ }
  return new ApiError(res.status, code, message, rid);
}

export async function api<T>(path: string, o: ApiOptions = {}): Promise<T> {
  const res = await fetch(buildUrl(path, o.query), {
    method: o.method ?? "GET", headers: buildHeaders(o), signal: o.signal,
    body: o.body !== undefined ? JSON.stringify(o.body) : undefined, cache: "no-store",
  });
  if (res.status === 401 && typeof window !== "undefined" && !window.location.pathname.startsWith("/login")) {
    window.location.href = `/login?next=${encodeURIComponent(window.location.pathname)}`;
  }
  if (!res.ok) throw await parseError(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

// ---- hooks ----
export function useSession() {
  return useQuery({ queryKey: ["session"], queryFn: async (): Promise<SessionInfo> => (await fetch("/api/session", { cache: "no-store" })).json(), staleTime: 60_000 });
}
export function useMe() {
  return useQuery({ queryKey: ["me"], queryFn: () => api<Identity>("/auth/me", { tenant: null }), staleTime: 60_000 });
}
export function useReady() {
  return useQuery({ queryKey: ["ready"], queryFn: () => api<ReadyStatus>("/ready", { tenant: null }), staleTime: 30_000 });
}
export function useApi<T>(path: string, query?: ApiOptions["query"], enabled = true) {
  const s = useScope();
  return useQuery({ queryKey: [path, query ?? {}, s], queryFn: ({ signal }) => api<T>(path, { query, signal }), enabled });
}
export function usePaged<T>(path: string, query?: ApiOptions["query"], enabled = true) {
  const s = useScope();
  return useInfiniteQuery({
    queryKey: ["paged", path, query ?? {}, s],
    initialPageParam: "" as string,
    queryFn: ({ pageParam, signal }) => api<Page<T>>(path, { query: { ...query, cursor: pageParam || undefined }, signal }),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled,
  });
}
export function isPlatformAdmin(me?: Identity) {
  return Boolean(me?.roles.includes("platform_admin"));
}
