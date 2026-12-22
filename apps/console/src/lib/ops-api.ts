"use client";
// Zod-validated API helpers for the operations pages. Every response is parsed with its schema so contract
// drift surfaces as an explicit error instead of silently rendering garbage.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { z } from "zod";
import { api, ApiError, buildHeaders, buildUrl, parseError, useScope, type ApiOptions } from "./api";

export async function zcall<S extends z.ZodTypeAny>(path: string, schema: S, o: ApiOptions = {}): Promise<z.infer<S>> {
  const raw = await api<unknown>(path, o);
  const r = schema.safeParse(raw);
  if (!r.success) throw new ApiError(502, "contract_mismatch", `Unexpected response from ${path}: ${r.error.issues.slice(0, 2).map((i) => `${i.path.join(".")} ${i.message}`).join("; ")}`);
  return r.data;
}

export function useZ<S extends z.ZodTypeAny>(path: string, schema: S, query?: ApiOptions["query"], enabled = true) {
  const scope = useScope();
  return useQuery({ queryKey: ["z", path, query ?? {}, scope], queryFn: ({ signal }) => zcall(path, schema, { query, signal }), enabled });
}

/** Download an endpoint's raw body (CSV, zip, JSON bundle) through the BFF with the session cookie. */
export async function downloadFile(path: string, query: ApiOptions["query"], filename: string): Promise<void> {
  const res = await fetch(buildUrl(path, query), { headers: buildHeaders({}), cache: "no-store" });
  if (!res.ok) throw await parseError(res);
  const blob = await res.blob();
  saveBlob(blob, filename);
}
export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
export const saveJson = (data: unknown, filename: string) => saveBlob(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }), filename);

/** Parse a user-typed number field; empty -> null. */
export function numOrNull(s: string): number | null {
  const t = s.trim();
  if (!t) return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : null;
}

/** Mutation that refreshes every validated query on success. */
export function useAction<V, R>(fn: (v: V) => Promise<R>, onSuccess?: (r: R, v: V) => void) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSuccess: (r, v) => { void qc.invalidateQueries({ queryKey: ["z"] }); onSuccess?.(r, v); } });
}
