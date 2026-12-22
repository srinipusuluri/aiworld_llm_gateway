"use client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ThumbsDown, ThumbsUp } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, Input, TableSkeleton } from "@/components/ui";
import { api } from "@/lib/api";
import { errMsg } from "@/lib/format";
import type { EvalLogDetail } from "@/lib/types";

const LABELS = ["helpful", "accurate", "fast", "wrong", "too-long", "off-topic", "unsafe"];

/** Online eval score + user feedback widget for the log detail page. */
export function LogEvalCard({ requestId, tenantId }: { requestId: string; tenantId: string }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["eval-log", requestId, tenantId], queryFn: () => api<EvalLogDetail>(`/admin/evals/logs/${requestId}`, { tenant: tenantId }), retry: false });
  const [rating, setRating] = useState<1 | -1 | null>(null), [labels, setLabels] = useState<string[]>([]), [comment, setComment] = useState("");
  const send = useMutation({
    mutationFn: () => api("/v1/feedback", { method: "POST", tenant: tenantId, body: { request_id: requestId, rating, labels, comment: comment || undefined } }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["eval-log", requestId] }); setComment(""); },
  });
  const d = q.data;
  const toggle = (l: string) => setLabels((x) => (x.includes(l) ? x.filter((y) => y !== l) : [...x, l]));
  return (
    <Card title="Evaluation and feedback">
      {q.isLoading ? <TableSkeleton rows={2} /> : q.error ? <p className="text-sm text-subtle">Evaluation data unavailable ({errMsg(q.error)}).</p> : (
        <div className="grid gap-4 md:grid-cols-2">
          <div>
            <h3 className="mb-1 text-xs font-medium text-subtle">Online quality score</h3>
            {d?.eval_scores ? (
              <>
                <p className="text-2xl font-semibold tabular-nums">{d.eval_scores.score.toFixed(2)}</p>
                <div className="mt-1 flex flex-wrap gap-1">{d.eval_scores.categories.length ? d.eval_scores.categories.map((c) => <Badge key={c} tone="warn">{c}</Badge>) : <Badge tone="ok">clean</Badge>}</div>
                <p className="mt-2 text-xs text-subtle">{Object.entries(d.eval_scores.checks).map(([k, v]) => `${k} ${v}`).join(" | ")}</p>
              </>
            ) : <p className="text-sm text-subtle">Not scored yet. Use Evals &gt; Online &gt; Score recent requests.</p>}
            {d?.sample && <p className="mt-2 text-xs text-subtle">Captured sample{d.sample.judge_score !== null ? `, judge score ${d.sample.judge_score.toFixed(2)}` : ", not judged yet"}.</p>}
          </div>
          <div>
            <h3 className="mb-1 text-xs font-medium text-subtle">User feedback</h3>
            {d?.feedback && <p className="mb-2 text-sm">Current: {d.feedback.rating === 1 ? "thumbs up" : d.feedback.rating === -1 ? "thumbs down" : d.feedback.score !== null ? `${d.feedback.score}/5` : "neutral"} {d.feedback.labels.map((l) => <Badge key={l} tone="brand">{l}</Badge>)}{d.feedback.comment && <span className="block text-xs text-subtle">&ldquo;{d.feedback.comment}&rdquo;</span>}</p>}
            <div className="flex items-center gap-2">
              <Button size="sm" aria-pressed={rating === 1} variant={rating === 1 ? "primary" : "default"} onClick={() => setRating(1)} aria-label="Thumbs up"><ThumbsUp className="h-3.5 w-3.5" aria-hidden /></Button>
              <Button size="sm" aria-pressed={rating === -1} variant={rating === -1 ? "danger" : "default"} onClick={() => setRating(-1)} aria-label="Thumbs down"><ThumbsDown className="h-3.5 w-3.5" aria-hidden /></Button>
            </div>
            <div className="mt-2 flex flex-wrap gap-1">{LABELS.map((l) => <button key={l} type="button" aria-pressed={labels.includes(l)} onClick={() => toggle(l)} className={`rounded-full border px-2 py-0.5 text-[11px] ${labels.includes(l) ? "border-brand bg-brand/10 text-brand" : "border-border text-subtle hover:bg-muted"}`}>{l}</button>)}</div>
            <Input aria-label="Feedback comment" className="mt-2" placeholder="Optional comment (PII is redacted)" value={comment} onChange={(e) => setComment(e.target.value)} />
            <Button size="sm" variant="primary" className="mt-2" disabled={rating === null} loading={send.isPending} onClick={() => send.mutate()}>Submit feedback</Button>
            {send.error && <p role="alert" className="mt-1 text-sm text-bad">{errMsg(send.error)}</p>}
            {send.isSuccess && <p role="status" className="mt-1 text-xs text-ok">Feedback saved.</p>}
          </div>
        </div>
      )}
    </Card>
  );
}
