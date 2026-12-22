export interface ErrorEnvelope { error: { message: string; type: string; code: string; param: string | null; request_id?: string | null } }
export class GatewayError extends Error {
  readonly status: number; readonly code: string; readonly type: string;
  readonly requestId: string | null; readonly retryAfter: number | null;
  constructor(o: { status: number; code: string; type: string; message: string; requestId?: string | null; retryAfter?: number | null }) {
    super(o.message);
    this.name = "GatewayError";
    this.status = o.status; this.code = o.code; this.type = o.type;
    this.requestId = o.requestId ?? null; this.retryAfter = o.retryAfter ?? null;
  }
}
export async function errorFromResponse(res: Response): Promise<GatewayError> {
  const headerId = res.headers.get("x-request-id");
  const ra = res.headers.get("retry-after");
  const retryAfter = ra && !Number.isNaN(Number(ra)) ? Number(ra) : null;
  let text = "";
  try { text = await res.text(); } catch { /* ignore */ }
  try {
    const j = JSON.parse(text) as Partial<ErrorEnvelope>;
    if (j?.error && typeof j.error === "object") {
      return new GatewayError({
        status: res.status, code: j.error.code ?? "unknown_error", type: j.error.type ?? "error",
        message: j.error.message ?? res.statusText, requestId: j.error.request_id ?? headerId, retryAfter,
      });
    }
  } catch { /* not JSON */ }
  return new GatewayError({ status: res.status, code: "unknown_error", type: "error",
    message: text.slice(0, 200) || res.statusText || `HTTP ${res.status}`, requestId: headerId, retryAfter });
}
