"use client";
import { FileText, Plus, Search, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Badge, Button, Card, DataTable, EmptyState, Field, Input, Modal, PageHeader, QueryBoundary, Select, Tabs, Td, Textarea } from "@/components/ui";
import { ConfirmDialog, Notice, TenantGate } from "@/components/ops-ui";
import { errMsg, fmtDate } from "@/lib/format";
import { useAction, useZ, zcall } from "@/lib/ops-api";
import * as S from "@/lib/schemas-ops";
import { z } from "zod";

type Tab = "collections" | "search";
const Deleted = z.object({ id: z.string(), deleted: z.boolean() });

export default function RagPage() {
  const [tab, setTab] = useState<Tab>("collections");
  const [sel, setSel] = useState<string | null>(null);
  return (
    <>
      <PageHeader title="RAG" description="Tenant-scoped document collections with BM25 or embedding retrieval. Text is PII-redacted per the tenant guardrail policy before it is stored." />
      <TenantGate>
        <Tabs<Tab> value={tab} onChange={setTab} tabs={[{ id: "collections", label: "Collections and documents" }, { id: "search", label: "Search tester" }]} />
        {tab === "collections" ? <Collections sel={sel} setSel={setSel} /> : <Tester defaultCollection={sel} />}
      </TenantGate>
    </>
  );
}

function Collections({ sel, setSel }: { sel: string | null; setSel: (s: string | null) => void }) {
  const cols = useZ("/v1/rag/collections", S.RagCollections);
  const first = cols.data?.data[0]?.id ?? null;
  useEffect(() => { if (!sel && first) setSel(first); }, [sel, first, setSel]); // show documents straight away
  const [create, setCreate] = useState(false);
  const [del, setDel] = useState<z.infer<typeof S.RagCollection> | null>(null);
  const remove = useAction((c: z.infer<typeof S.RagCollection>) => zcall(`/v1/rag/collections/${c.id}`, Deleted, { method: "DELETE" }), (_r, c) => { setDel(null); if (sel === c.id) setSel(null); });
  return (
    <div className="grid gap-4 lg:grid-cols-[320px_1fr]">
      <Card title="Collections" actions={<Button size="sm" variant="primary" onClick={() => setCreate(true)}><Plus className="h-3.5 w-3.5" aria-hidden />New</Button>} className="[&>div]:p-0">
        <QueryBoundary q={cols} isEmpty={(d) => d.data.length === 0} empty={<EmptyState title="No collections" hint="Create a collection, then add documents." />}>
          {(d) => (
            <ul className="divide-y divide-border">
              {d.data.map((c) => (
                <li key={c.id} className={sel === c.id ? "bg-brand/10" : ""}>
                  <div className="flex items-center justify-between gap-2 px-4 py-3">
                    <button className="min-w-0 flex-1 text-left" onClick={() => setSel(c.id)} aria-pressed={sel === c.id}>
                      <p className="truncate text-sm font-medium">{c.name}</p>
                      <p className="truncate text-xs text-subtle">{c.document_count ?? 0} docs{c.description ? ` - ${c.description}` : ""}</p>
                    </button>
                    <Button size="sm" variant="danger" aria-label={`Delete ${c.name}`} onClick={() => setDel(c)}><Trash2 className="h-3.5 w-3.5" aria-hidden /></Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </QueryBoundary>
      </Card>
      {sel ? <Documents id={sel} name={cols.data?.data.find((c) => c.id === sel)?.name ?? sel} /> : <Card><EmptyState title="Select a collection" hint="Documents of the selected collection are listed here." /></Card>}
      {create && <CreateCollection onClose={() => setCreate(false)} onCreated={(id) => setSel(id)} />}
      <ConfirmDialog open={!!del} danger phrase={del?.name} title="Delete collection" confirmLabel="Delete collection" busy={remove.isPending} error={remove.error ? errMsg(remove.error) : null}
        body={<>Deleting <b>{del?.name}</b> permanently removes all of its documents and chunks.</>} onConfirm={() => del && remove.mutate(del)} onClose={() => { setDel(null); remove.reset(); }} />
    </div>
  );
}

function CreateCollection({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string) => void }) {
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const save = useAction(() => zcall("/v1/rag/collections", S.RagCollection, { method: "POST", body: { name, description: desc || null } }), (c) => { onCreated(c.id); onClose(); });
  return (
    <Modal open onClose={onClose} title="New collection" footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!name} loading={save.isPending} onClick={() => save.mutate(undefined)}>Create</Button></>}>
      <Field label="Name" hint="Letters, digits, dot, dash, underscore. Must start with a letter or digit.">{(id) => <Input id={id} value={name} maxLength={128} onChange={(e) => setName(e.target.value)} />}</Field>
      <Field label="Description">{(id) => <Input id={id} value={desc} maxLength={1000} onChange={(e) => setDesc(e.target.value)} />}</Field>
      {save.error && <p role="alert" className="text-sm text-bad">{errMsg(save.error)}</p>}
    </Modal>
  );
}

function Documents({ id, name }: { id: string; name: string }) {
  const q = useZ(`/v1/rag/collections/${id}/documents`, S.RagDocuments);
  const [add, setAdd] = useState(false);
  const [report, setReport] = useState<Record<string, number> | null>(null);
  const remove = useAction((docId: string) => zcall(`/v1/rag/collections/${id}/documents/${docId}`, Deleted, { method: "DELETE" }));
  return (
    <Card title={`Documents in ${name}`} actions={<Button size="sm" variant="primary" onClick={() => setAdd(true)}><FileText className="h-3.5 w-3.5" aria-hidden />Add document</Button>} className="[&>div]:p-0">
      {report && Object.keys(report).length > 0 && <div className="p-3"><Notice tone="warn">PII redacted before storage: {Object.entries(report).map(([k, v]) => `${k} x${v}`).join(", ")}</Notice></div>}
      {remove.error && <p role="alert" className="p-3 text-sm text-bad">{errMsg(remove.error)}</p>}
      <QueryBoundary q={q} isEmpty={(d) => d.data.length === 0} empty={<EmptyState title="No documents" hint="Add text to make it searchable." />}>
        {(d) => (
          <DataTable head={["Title", "Chunks", "Chars", "Source", "Added", ""]}>
            {d.data.map((x) => (
              <tr key={x.id}>
                <Td className="font-medium">{x.title}</Td><Td className="tabular-nums">{x.chunk_count}</Td><Td className="tabular-nums">{x.char_count}</Td>
                <Td><Badge>{String(x.metadata.source ?? "manual")}</Badge></Td><Td>{fmtDate(x.created_at)}</Td>
                <Td><Button size="sm" variant="danger" aria-label={`Delete ${x.title}`} loading={remove.isPending && remove.variables === x.id} onClick={() => remove.mutate(x.id)}><Trash2 className="h-3.5 w-3.5" aria-hidden /></Button></Td>
              </tr>
            ))}
          </DataTable>
        )}
      </QueryBoundary>
      {add && <AddDocument collection={id} onClose={() => setAdd(false)} onDone={setReport} />}
    </Card>
  );
}

function AddDocument({ collection, onClose, onDone }: { collection: string; onClose: () => void; onDone: (r: Record<string, number>) => void }) {
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const save = useAction(() => zcall(`/v1/rag/collections/${collection}/documents`, S.RagDocument, { method: "POST", body: { title, text } }), (d) => { onDone(d.pii_redactions ?? {}); onClose(); });
  return (
    <Modal open wide onClose={onClose} title="Add document" footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!title || !text} loading={save.isPending} onClick={() => save.mutate(undefined)}>Ingest</Button></>}>
      <Field label="Title">{(id) => <Input id={id} maxLength={256} value={title} onChange={(e) => setTitle(e.target.value)} />}</Field>
      <Field label="Text" hint="Up to 500,000 characters. Chunked automatically.">{(id) => <Textarea id={id} rows={10} value={text} onChange={(e) => setText(e.target.value)} />}</Field>
      {save.error && <p role="alert" className="text-sm text-bad">{errMsg(save.error)}</p>}
    </Modal>
  );
}

function Tester({ defaultCollection }: { defaultCollection: string | null }) {
  const cols = useZ("/v1/rag/collections", S.RagCollections);
  const [collection, setCollection] = useState(defaultCollection ?? "");
  const [query, setQuery] = useState("How long is the refund window?");
  const [topK, setTopK] = useState("4");
  const [retriever, setRetriever] = useState("bm25");
  const run = useAction(() => zcall("/v1/rag/search", S.RagSearch, { method: "POST", body: { collection: collection || cols.data?.data[0]?.id, query, top_k: Number(topK) || 4, retriever } }));
  const auto = useRef(false);
  const ready = !!(collection || cols.data?.data[0]?.id);
  useEffect(() => { if (ready && !auto.current) { auto.current = true; run.mutate(undefined); } }, [ready, run]); // run the example query once
  return (
    <div className="space-y-4">
      <Card title="Search tester">
        <form className="grid gap-3 md:grid-cols-[1fr_2fr_90px_130px_auto] md:items-end" onSubmit={(e) => { e.preventDefault(); run.mutate(undefined); }}>
          <Field label="Collection">{(id) => <Select id={id} value={collection || cols.data?.data[0]?.id || ""} onChange={(e) => setCollection(e.target.value)}>{cols.data?.data.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</Select>}</Field>
          <Field label="Query">{(id) => <Input id={id} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="How long is the refund window?" />}</Field>
          <Field label="Top K">{(id) => <Input id={id} inputMode="numeric" value={topK} onChange={(e) => setTopK(e.target.value)} />}</Field>
          <Field label="Retriever">{(id) => <Select id={id} value={retriever} onChange={(e) => setRetriever(e.target.value)}><option value="bm25">bm25</option><option value="embedding">embedding</option></Select>}</Field>
          <Button type="submit" variant="primary" disabled={!query.trim()} loading={run.isPending}><Search className="h-4 w-4" aria-hidden />Search</Button>
        </form>
      </Card>
      {run.error && <p role="alert" className="text-sm text-bad">{errMsg(run.error)}</p>}
      {run.data && (run.data.data.length === 0 ? <EmptyState title="No matching chunks" hint="Try different words; BM25 matches on terms." /> : (
        <div className="space-y-3">
          {run.data.data.map((h, i) => (
            <Card key={`${h.id}-${h.chunk}`} title={<span className="flex items-center gap-2"><span className="text-subtle">#{i + 1}</span>{h.title}<Badge tone="brand">score {h.score.toFixed(3)}</Badge></span>}>
              <p className="whitespace-pre-wrap text-sm">{h.text}</p>
              <p className="mt-2 font-mono text-xs text-subtle">{h.id} / chunk {h.chunk}</p>
            </Card>
          ))}
        </div>
      ))}
    </div>
  );
}
