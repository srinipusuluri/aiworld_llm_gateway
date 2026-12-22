"use client";
import { Textarea } from "@/components/ui";

const SAMPLE = '{"input": "How do I request a refund?", "expected": "refund"}\n{"prompt": "What is the SLA?", "answer": "uptime"}';

export function ImportBox({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <div className="space-y-2">
      <Textarea aria-label="JSONL items" rows={8} placeholder={SAMPLE} value={value} onChange={(e) => onChange(e.target.value)} />
      <input type="file" aria-label="Load JSONL file" accept=".jsonl,.ndjson,.json,.txt" className="text-xs"
        onChange={(e) => { const f = e.target.files?.[0]; if (f) void f.text().then(onChange); }} />
      <p className="text-xs text-subtle">One JSON object per line: input (or prompt / messages / question), optional expected (or answer), tags, metadata. Max 1000 items.</p>
    </div>
  );
}

